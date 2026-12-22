"""Houdini MCP Server - Main server entry point."""

import logging
import os
from typing import Any

from fastmcp import FastMCP
from fastmcp.resources import ResourceContent, ResourceResult
from pydantic import StrictBool, StrictInt
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from . import application, tools
from .http_guard import HostOriginGuard, allowed_hosts_from_env
from .subscriptions import index_notifications
from .transaction_runtime import run_transactional
from .transaction_runtime import undo_last_agent_action as undo_last_transaction

logger = logging.getLogger("houdini_mcp.server")


def configure_logging(level: str | None = None) -> str:
    """Configure root logging for a server process; returns the effective level name."""
    name = (level or os.getenv("LOG_LEVEL") or "INFO").upper()
    numeric = logging.getLevelName(name)
    if not isinstance(numeric, int):
        name, numeric = "INFO", logging.INFO
    logging.basicConfig(
        level=numeric,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )
    return name


# Environment configuration
HOUDINI_HOST = os.getenv("HOUDINI_HOST", "localhost")
HOUDINI_PORT = int(os.getenv("HOUDINI_PORT", "18811"))


# Create FastMCP instance
def _new_server(profile: str) -> FastMCP:
    if profile == "full":
        return FastMCP("Houdini MCP", lifespan=index_notifications)
    if profile != "search":
        raise ValueError("MCP_TOOL_PROFILE must be full or search")
    from fastmcp.server.transforms.search import (
        BM25SearchTransform,
        serialize_tools_for_output_markdown,
    )

    discovery = BM25SearchTransform(
        max_results=3,
        always_visible=["search_houdini_docs", "check_local_index", "await_companion_job"],
        search_result_serializer=serialize_tools_for_output_markdown,
    )
    return FastMCP("Houdini MCP", transforms=[discovery], lifespan=index_notifications)


mcp = _new_server(os.getenv("MCP_TOOL_PROFILE", "search"))

if os.getenv("HOUDINI_ART_REVIEW"):
    from .art_review import register as register_art_review

    register_art_review(mcp)

if os.getenv("MCP_INDEX_TASKS") == "1":
    from .background import register as register_tasks

    register_tasks(mcp)


@mcp.resource("houdini://docs/index", mime_type="application/json")
def help_index_status() -> dict[str, Any]:
    """Local documentation version and availability, without connecting to Houdini."""
    from .doctor import diagnose

    return diagnose()["index"]


@mcp.resource("houdini://docs/page/{handle}/{offset}", mime_type="application/json")
def help_page(handle: str, offset: int) -> ResourceResult:
    """Read a versioned local help URI returned by search_houdini_docs."""
    from .local_help import read_handle

    return ResourceResult(
        [ResourceContent(read_handle(handle, int(offset)))], ttl_ms=0, cache_scope="private"
    )


def _configure_companion() -> None:
    backend = os.getenv("HOUDINI_BACKEND", "direct")
    if backend not in {"direct", "companion"}:
        raise ValueError("Unknown HOUDINI_BACKEND")
    if backend == "direct" and os.getenv("HOUDINI_COMPANION_TOOLS") != "1":
        return
    from .companion_tools import ToolAdapter, register

    if backend == "companion":
        ToolAdapter.validate_coverage(tools.__all__)
        raise RuntimeError("Full companion routing is not enabled; use HOUDINI_COMPANION_TOOLS=1")
    register(mcp)


_configure_companion()


# Health check endpoint
@mcp.custom_route("/health", methods=["GET"])
async def health_check(request: Request) -> JSONResponse:
    """Health check endpoint for container orchestration."""
    return JSONResponse({"status": "healthy", "service": "houdini-mcp"})


@mcp.tool
def get_scene_info() -> dict[str, Any]:
    """
    Get current Houdini scene information.

    Returns information about the currently open scene including:
    - Hip file path
    - Houdini version
    - List of nodes in /obj
    """
    return tools.get_scene_info(HOUDINI_HOST, HOUDINI_PORT)


@mcp.tool
def create_node(
    node_type: str, parent_path: str = "/obj", name: str | None = None
) -> dict[str, Any]:
    """
    Create a new node in the Houdini scene.

    Args:
        node_type: The type of node to create (e.g., "geo", "null", "cam")
        parent_path: The parent node path (default: "/obj")
        name: Optional name for the new node

    Examples:
        - create_node("geo") -> Creates a geometry container at /obj
        - create_node("sphere", "/obj/geo1") -> Creates a sphere SOP inside geo1
        - create_node("cam", name="render_cam") -> Creates a camera named render_cam
    """
    return run_transactional(
        "create_node",
        lambda: tools.create_node(node_type, parent_path, name, HOUDINI_HOST, HOUDINI_PORT),
        host=HOUDINI_HOST,
        port=HOUDINI_PORT,
        affected_paths=[parent_path],
    )


@mcp.tool
def execute_code(
    code: str,
    capture_diff: bool = False,
    max_stdout_size: int = 100000,
    max_stderr_size: int = 100000,
    max_diff_nodes: int = 1000,
    timeout: int = 30,
    allow_dangerous: bool = False,
    allow_heavy_geometry: bool = False,
    policy: str = "normal",
) -> dict[str, Any]:
    """
    Execute Python code in Houdini with scene change tracking and safety rails.

    IMPORTANT: The 'hou' module is pre-injected as a global variable. Do NOT use
    'import hou' or 'from hou import ...' - just use 'hou' directly in your code.

    Use this for complex operations that aren't covered by other tools.

    SAFETY FEATURES:
    - Policy profiles: "read-only" (inspection only), "normal" (default),
      "privileged" (requires server config gate).
    - Dangerous operation detection: hou.exit(), os.remove(), subprocess,
      eval/exec, network egress (socket/urllib/requests), etc.
    - Heavy geometry guard: Blocks direct node.geometry()/geo.points()/geo.prims() access by default
    - Config+request bypass: allow_dangerous / allow_heavy_geometry are only
      honored when the server also sets HOUDINI_MCP_ALLOW_BYPASS=true.
    - Output size caps: Prevents massive output from overwhelming the response
    - Execution timeout with rollback: on timeout the run is rolled back via a
      named Houdini undo group when available, else it fails closed.
    - Scene diff limits: Caps the number of nodes returned in scene changes
    - Structured audit block returned on every call.

    Args:
        code: Python code to execute
        capture_diff: If True, captures before/after scene state and returns changes (default: False)
        max_stdout_size: Maximum stdout size in bytes (default: 100000 = 100KB)
        max_stderr_size: Maximum stderr size in bytes (default: 100000 = 100KB)
        max_diff_nodes: Maximum nodes in scene diff added_nodes list (default: 1000)
        timeout: Execution timeout in seconds (default: 30)
        allow_dangerous: Request-side opt-in to bypass dangerous-pattern blocking.
            Only honored when HOUDINI_MCP_ALLOW_BYPASS is enabled server-side.
        allow_heavy_geometry: Request-side opt-in to allow direct SOP geometry access.
            Only honored when HOUDINI_MCP_ALLOW_BYPASS is enabled. Prefer get_geo_summary().
        policy: Safety profile - "read-only", "normal" (default), or "privileged".

    Dangerous patterns detected:
        - hou.exit() - closes Houdini
        - os.remove(), os.unlink() - file deletion
        - shutil.rmtree() - directory deletion
        - subprocess, os.system() - shell execution
        - eval(), exec(), __import__() - dynamic execution
        - socket, urllib, requests, http - network egress
        - open() with write modes - file writing
        - hou.hipFile.clear() - scene wipe

    Example:
        execute_code('''
            obj = hou.node("/obj")
            geo = obj.createNode("geo", "my_geometry")
            sphere = geo.createNode("sphere")
            sphere.parm("radx").set(2.0)
            sphere.setDisplayFlag(True)
            sphere.setRenderFlag(True)
        ''')

    Returns:
        Dict with status, stdout, stderr, and scene_changes (if capture_diff=True).
        May include truncation flags (stdout_truncated, stderr_truncated, diff_truncated)
        if output exceeded size limits.
        If dangerous patterns detected and not allowed, returns error with detected patterns.
    """
    return application.execute_code(
        code,
        capture_diff,
        max_stdout_size,
        max_stderr_size,
        max_diff_nodes,
        timeout,
        allow_dangerous,
        allow_heavy_geometry,
        policy,
        HOUDINI_HOST,
        HOUDINI_PORT,
    )


@mcp.tool
def set_parameter(
    node_path: str,
    param_name: str,
    value: float | int | str | bool | list[float] | list[int] | list[str],
) -> dict[str, Any]:
    """
    Set a parameter value on a node.

    Args:
        node_path: Full path to the node (e.g., "/obj/geo1/sphere1")
        param_name: Name of the parameter (e.g., "radx", "tx", "scale")
        value: Value to set - can be:
               - float/int for numeric parameters
               - str for string/menu parameters
               - bool for toggle parameters
               - List[float]/List[int] for vector parameters (e.g., translate, rotate, scale)

    Examples:
        - set_parameter("/obj/geo1/sphere1", "radx", 2.5)
        - set_parameter("/obj/cam1", "tx", 10.0)
        - set_parameter("/obj/geo1", "t", [1.0, 2.0, 3.0])  # Vector param
    """
    return run_transactional(
        "set_parameter",
        lambda: tools.set_parameter(node_path, param_name, value, HOUDINI_HOST, HOUDINI_PORT),
        host=HOUDINI_HOST,
        port=HOUDINI_PORT,
        affected_paths=[node_path],
    )


@mcp.tool
def patch_parameter_lines(
    node_path: str, param_name: str, edits: list[dict[str, str]]
) -> dict[str, Any]:
    """Replace 1-64 exact whole lines in a static string parameter in one write.

    Each find is one or more whole lines joined by "\n", including indentation but
    excluding line endings. It must match one run of consecutive original lines
    exactly; ambiguous, missing or overlapping runs are rejected. replace may span
    lines and keeps the original line ending style. No regex or cascading edits.
    """
    from .application import prepare_line_patch

    try:
        apply_patch = prepare_line_patch(node_path, param_name, edits, HOUDINI_HOST, HOUDINI_PORT)
    except ValueError as exc:
        return {"status": "error", "outcome": "not_applied", "message": str(exc)}
    return run_transactional(
        "patch_parameter_lines",
        apply_patch,
        host=HOUDINI_HOST,
        port=HOUDINI_PORT,
        affected_paths=[node_path],
    )


@mcp.tool
def analyze_construction(
    node_path: str, origin: list[float], step: list[float], count: StrictInt, tolerance: float
) -> dict[str, Any]:
    """Check a linear pattern using a SOP with one point per construction marker.

    Site i is origin + i * step, starting at zero. Supply 2-4096 sites and a
    SOP-local tolerance below half the pitch. Reports up to 16 misplaced,
    duplicate or missing markers. Does not infer parts from mesh vertices.
    """
    return application.construction_report(
        node_path, origin, step, count, tolerance, HOUDINI_HOST, HOUDINI_PORT
    )


@mcp.tool
def get_node_info(
    node_path: str,
    include_params: bool = True,
    include_input_details: bool = True,
    include_errors: bool = False,
    force_cook: bool = False,
    compact: bool = False,
) -> dict[str, Any]:
    """
    Get detailed information about a node.

    Args:
        node_path: Full path to the node
        include_params: Whether to include parameter values (default: True)
        include_input_details: When True, expand input connections to show source node,
                              output index, and connection index details (default: True)
        include_errors: When True, include cook state and error/warning information (default: False)
        force_cook: When True, force cook the node before checking errors (default: False)
        compact: When True, return minimal info (path, type, counts only) for reduced payload (default: False)

    Returns:
        Node information including type, children, connections, flags, and parameters.
        When include_input_details=True, also includes detailed input_connections array
        showing source nodes and output indices for each connection.
        When include_errors=True, also includes cook_info with cook_state, errors, and warnings.
        When compact=True, returns only path, type, and child/input/output counts.

    Example:
        # Get node info with cook state and errors
        get_node_info("/obj/geo1/sphere1", include_errors=True)

        # Force cook and check for errors
        get_node_info("/obj/geo1/sphere1", include_errors=True, force_cook=True)

        # Get minimal info for reduced payload
        get_node_info("/obj/geo1/sphere1", compact=True)
    """
    return tools.get_node_info(
        node_path=node_path,
        include_params=include_params,
        max_params=50,
        include_input_details=include_input_details,
        include_errors=include_errors,
        force_cook=force_cook,
        compact=compact,
        host=HOUDINI_HOST,
        port=HOUDINI_PORT,
    )


@mcp.tool
def delete_node(node_path: str) -> dict[str, Any]:
    """
    Delete a node from the scene.

    Args:
        node_path: Full path to the node to delete

    Undo is available only while this action remains the latest eligible undo group.
    """
    return run_transactional(
        "delete_node",
        lambda: tools.delete_node(node_path, HOUDINI_HOST, HOUDINI_PORT),
        host=HOUDINI_HOST,
        port=HOUDINI_PORT,
        affected_paths=[node_path],
    )


@mcp.tool
def undo_last_agent_action() -> dict[str, Any]:
    """Undo the latest committed agent transaction if no human edit intervened.

    Returns a structured conflict instead of undoing when the scene revision or
    Houdini undo-stack top no longer matches the recorded agent transaction.
    """
    return undo_last_transaction(HOUDINI_HOST, HOUDINI_PORT)


@mcp.tool
def save_scene(file_path: str | None = None) -> dict[str, Any]:
    """
    Save the current Houdini scene.

    Args:
        file_path: Optional path to save to. If not provided, saves to current file.

    Example:
        - save_scene() -> Saves to current file
        - save_scene("/path/to/scene.hip") -> Saves to specified path
    """
    return tools.save_scene(file_path, HOUDINI_HOST, HOUDINI_PORT)


@mcp.tool
def load_scene(file_path: str) -> dict[str, Any]:
    """
    Load a Houdini scene file.

    Args:
        file_path: Path to the .hip file to load
    """
    return tools.load_scene(file_path, HOUDINI_HOST, HOUDINI_PORT)


@mcp.tool
def new_scene() -> dict[str, Any]:
    """
    Create a new empty Houdini scene.

    Warning: This will clear the current scene. Make sure to save first if needed.
    """
    return tools.new_scene(HOUDINI_HOST, HOUDINI_PORT)


@mcp.tool
async def serialize_scene(
    root_path: str = "/obj",
    include_params: bool = False,
    summarize: bool = False,
) -> dict[str, Any]:
    """
    Serialize the scene structure to a dictionary.

    Useful for comparing scene states before and after operations,
    or for understanding the scene hierarchy.

    Args:
        root_path: Root node path to serialize from (default: "/obj")
        include_params: Include parameter values (can be verbose, default: False)
        summarize: If True, use AI to analyze scene structure (default: False).
                  Identifies complexity hotspots and optimization opportunities.

    Returns:
        Dict with scene structure, optionally with ai_summary field containing
        insights about organization, complexity, and optimization opportunities.
    """
    return await application.serialize_scene(
        root_path, include_params, summarize, HOUDINI_HOST, HOUDINI_PORT
    )


@mcp.tool
def get_last_scene_diff() -> dict[str, Any]:
    """
    Get the scene diff from the last execute_code call.

    Shows what nodes were added, removed, or modified during the last
    code execution. Useful for understanding what changes were made.
    """
    return tools.get_last_scene_diff()


@mcp.tool
def list_node_types(
    category: str | None = None,
    max_results: int = 100,
    name_filter: str | None = None,
    offset: int = 0,
    limit: int | None = None,
    cursor: int | None = None,
) -> dict[str, Any]:
    """
    List available Houdini node types.

    Args:
        category: Optional category filter (e.g., "Object", "Sop", "Cop2", "Vop")
        max_results: Maximum number of results to return (default: 100, max: 500)
        name_filter: Optional substring filter for node type names (case-insensitive)
        offset: Number of results to skip for pagination (default: 0)

    Returns:
        List of node types with their categories and descriptions.
        Includes pagination info (has_more, next_offset) when applicable.

    Note:
        Large categories like "Sop" have thousands of node types.
        Use name_filter to narrow results (e.g., name_filter="noise" for noise-related SOPs).

    Examples:
        list_node_types(category="Object")  # List Object-level nodes
        list_node_types(category="Sop", name_filter="noise")  # Find noise SOPs
        list_node_types(category="Sop", name_filter="vdb", max_results=50)  # VDB SOPs
        list_node_types(category="Sop", offset=100)  # Get next page of SOPs
    """
    return tools.list_node_types(
        category=category,
        max_results=max_results,
        name_filter=name_filter,
        offset=offset,
        host=HOUDINI_HOST,
        port=HOUDINI_PORT,
        limit=limit,
        cursor=cursor,
    )


@mcp.tool
def list_children(
    node_path: str,
    recursive: bool = False,
    max_depth: int = 10,
    max_nodes: int = 1000,
    compact: bool = False,
    limit: int = 20,
    cursor: int | None = None,
) -> dict[str, Any]:
    """
    List child nodes with paths, types, and current input connections.

    This tool is essential for understanding node networks and helps agents
    insert nodes without breaking existing connections. Each child includes
    detailed input connection information showing which nodes are connected
    and at which indices.

    Args:
        node_path: Path to the parent node (e.g., "/obj/geo1")
        recursive: If True, recursively traverse all descendants (default: False)
        max_depth: Maximum recursion depth to prevent infinite loops (default: 10)
        max_nodes: Maximum number of nodes to return as safety limit (default: 1000)
        compact: When True, return only path/name/type without connection details (default: False)

    Returns:
        Dict with children array containing node info including:
        - path: Full node path
        - name: Node name
        - type: Node type
        - inputs: Array of input connections with source_node and output_index (omitted if compact=True)
        - outputs: Array of output node paths (omitted if compact=True)

    Example:
        list_children("/obj/geo1", recursive=True, max_depth=3)
        list_children("/obj/geo1", compact=True)  # Minimal payload
    """
    return tools.list_children(
        node_path=node_path,
        recursive=recursive,
        max_depth=max_depth,
        max_nodes=max_nodes,
        compact=compact,
        host=HOUDINI_HOST,
        port=HOUDINI_PORT,
        limit=limit,
        cursor=cursor,
    )


@mcp.tool
def find_nodes(
    root_path: str = "/obj",
    pattern: str = "*",
    node_type: str | None = None,
    max_results: int = 100,
    offset: int = 0,
    limit: int | None = None,
    cursor: int | None = None,
) -> dict[str, Any]:
    """
    Find nodes by name pattern or type using glob/substring matching.

    Supports wildcard patterns (* and ?) for flexible searching. When pattern
    contains no wildcards, also performs substring matching.

    Args:
        root_path: Root path to start search from (default: "/obj")
        pattern: Glob pattern or substring to match node names (default: "*")
                Examples: "noise*", "*grid*", "sphere"
        node_type: Optional node type filter (e.g., "sphere", "noise", "geo")
        max_results: Maximum number of results to return (default: 100)
        offset: Number of results to skip for pagination (default: 0)

    Returns:
        Dict with matches array containing matching nodes with path, name, and type.
        Includes pagination info (has_more, next_offset) when applicable.

    Examples:
        find_nodes("/obj", "noise*") - Find all nodes starting with "noise"
        find_nodes("/obj/geo1", "*", node_type="sphere") - Find all sphere nodes
        find_nodes("/obj", "grid") - Substring match for "grid"
        find_nodes("/obj", "*", offset=100) - Get next page of results
    """
    return tools.find_nodes(
        root_path=root_path,
        pattern=pattern,
        node_type=node_type,
        max_results=max_results,
        offset=offset,
        host=HOUDINI_HOST,
        port=HOUDINI_PORT,
        limit=limit,
        cursor=cursor,
    )


@mcp.tool
def render_camera(
    camera_path: str,
    frame: StrictInt,
    resolution: list[StrictInt] | None = None,
    backfacecull: StrictBool = True,
):
    """Capture an OBJ camera via OpenGL. Returns provenance and a PNG (default 1280x720).

    Backface culling defaults on. Compare with backfacecull=false to reveal missing
    front faces. Use validate_geometry for winding, not the camera view alone.
    """
    import json

    from fastmcp.utilities.types import Image

    metadata, data = application.render_camera(
        camera_path,
        frame,
        [1280, 720] if resolution is None else resolution,
        HOUDINI_HOST,
        HOUDINI_PORT,
        backfacecull=backfacecull,
    )
    return [json.dumps(metadata), Image(data=data, format="png")]


@mcp.tool
def inspect_visual(
    camera_paths: list[str], frame: StrictInt, resolution: list[StrictInt] | None = None
):
    """Review 2-4 existing OBJ cameras, culled then two-sided for each camera.

    Returns a JSON manifest and ordered PNGs. Default 800x450. Sequential captures
    are not an atomic snapshot. Inspect differences; they are not a winding verdict.
    """
    import json

    from fastmcp.utilities.types import Image

    captures = application.inspect_visual(
        camera_paths,
        frame,
        [800, 450] if resolution is None else resolution,
        HOUDINI_HOST,
        HOUDINI_PORT,
    )
    manifest = {"status": "review_required", "captures": [metadata for metadata, _ in captures]}
    return [json.dumps(manifest), *(Image(data=data, format="png") for _, data in captures)]


@mcp.tool
def render_viewport(
    camera_position: list[float] | None = None,
    camera_rotation: list[float] | None = None,
    look_at: str | None = None,
    resolution: list[int] | None = None,
    renderer: str = "opengl",
    output_format: str = "png",
    auto_frame: bool = True,
    orthographic: bool = False,
    karma_engine: str = "cpu",
) -> dict[str, Any]:
    """
    Render the viewport and return the image as base64.

    Creates a temporary camera, positions it to frame the scene geometry,
    renders the scene, and returns the rendered image encoded as base64.
    Useful for AI vision analysis of the current scene state.

    Args:
        camera_position: [x, y, z] world position for camera (default: auto-calculated)
        camera_rotation: [rx, ry, rz] rotation in degrees (default: [-30, 45, 0] isometric)
        look_at: Node path to look at (centers camera on this node's geometry)
        resolution: [width, height] in pixels (default: [512, 512])
        renderer: Render engine - "opengl" (fast) or "karma" (quality)
        output_format: Image format - "png", "jpg", or "exr"
        auto_frame: If True, automatically frame all visible geometry (default: True)
        orthographic: If True, use orthographic projection (default: False)
        karma_engine: Karma render engine - "cpu" (quality) or "gpu" (fast XPU). Only used when renderer="karma"

    Returns:
        Dict with:
        - image_base64: Base64-encoded image data
        - format: Image format used
        - resolution: [width, height]
        - camera_path: Path to the temporary camera used
        - bounding_box: Scene bounding box if auto_frame was used

    Examples:
        render_viewport()  # Auto-frame scene with isometric view
        render_viewport(camera_rotation=[0, 0, 0])  # Front view
        render_viewport(camera_rotation=[-90, 0, 0])  # Top view
        render_viewport(look_at="/obj/geo1", orthographic=True)
        render_viewport(renderer="karma", karma_engine="gpu")  # Fast GPU render
    """
    return tools.render_viewport(
        camera_position,
        camera_rotation,
        look_at,
        resolution,
        renderer,
        output_format,
        auto_frame,
        orthographic,
        karma_engine,
        HOUDINI_HOST,
        HOUDINI_PORT,
    )


@mcp.tool
def render_quad_view(
    resolution: list[int] | None = None,
    renderer: str = "opengl",
    output_format: str = "png",
    orthographic: bool = True,
    include_perspective: bool = True,
    karma_engine: str = "cpu",
) -> dict[str, Any]:
    """
    Render 4 canonical views (Front, Left, Top, Perspective) in one call.

    Creates a camera rig and renders standardized views for spatial understanding.
    Returns all 4 images as base64-encoded strings. This is more efficient than
    calling render_viewport 4 times as it reuses the camera rig and calculates
    the bounding box only once.

    Args:
        resolution: [width, height] in pixels (default: [512, 512])
        renderer: Render engine - "opengl" (fast) or "karma" (quality)
        output_format: Image format - "png", "jpg", or "exr"
        orthographic: If True, use orthographic projection for Front/Left/Top views (default: True)
        include_perspective: If True, include perspective view; if False, only orthographic views (default: True)
        karma_engine: Karma render engine - "cpu" (quality) or "gpu" (fast XPU). Only used when renderer="karma"

    Returns:
        Dict with:
        - status: "success" or "error"
        - views: List of view results, each containing:
            - name: View name (front, left, top, perspective)
            - rotation: [rx, ry, rz] camera rotation used
            - image_base64: Base64-encoded image data
            - format: Image format used
            - resolution: [width, height]
            - orthographic: Whether orthographic projection was used
        - bounding_box: Scene bounding box info
        - renderer: Render engine used
        - total_render_time_ms: Total time for all renders

    Examples:
        render_quad_view()  # All 4 views with orthographic projection
        render_quad_view(orthographic=False)  # All views with perspective
        render_quad_view(resolution=[1024, 1024], renderer="karma")  # Higher quality
        render_quad_view(include_perspective=False)  # Only 3 orthographic views
        render_quad_view(renderer="karma", karma_engine="gpu")  # Fast GPU renders
    """
    return tools.render_quad_view(
        resolution,
        renderer,
        output_format,
        orthographic,
        include_perspective,
        karma_engine,
        HOUDINI_HOST,
        HOUDINI_PORT,
    )


@mcp.tool
def list_render_nodes() -> dict[str, Any]:
    """
    List all render nodes (ROPs) in the /out context.

    Returns information about each render node including type, path,
    and basic configuration like camera and output path.

    Returns:
        Dict with:
        - status: "success" or "error"
        - count: Number of render nodes found
        - render_nodes: List of render node info with:
            - path: Full node path
            - name: Node name
            - type: ROP type (opengl, karma, ifd, etc.)
            - camera: Camera path if set
            - output: Output image path if set
            - bypassed: Whether the node is bypassed

    Examples:
        list_render_nodes()  # List all ROPs in /out
    """
    return tools.list_render_nodes(HOUDINI_HOST, HOUDINI_PORT)


@mcp.tool
def get_render_settings(rop_path: str) -> dict[str, Any]:
    """
    Get current render configuration for a ROP node.

    Returns all relevant render settings based on the ROP type (Karma, Mantra, OpenGL).

    Args:
        rop_path: Full path to the ROP node (e.g., "/out/karma1")

    Returns:
        Dict with:
        - status: "success" or "error"
        - rop_path: Path to the ROP
        - rop_type: Type of ROP (karma, ifd, opengl)
        - settings: Dict of parameter names to current values
        - schema: Dict describing available settings for this ROP type

    Examples:
        get_render_settings("/out/karma1")
        get_render_settings("/out/mantra1")
    """
    return tools.get_render_settings(rop_path, HOUDINI_HOST, HOUDINI_PORT)


@mcp.tool
def set_render_settings(
    rop_path: str,
    settings: dict[str, Any],
) -> dict[str, Any]:
    """
    Modify render settings on a ROP node.

    Args:
        rop_path: Full path to the ROP node (e.g., "/out/karma1")
        settings: Dict of parameter names to values to set

    Returns:
        Dict with:
        - status: "success" or "error"
        - rop_path: Path to the ROP
        - updated: List of parameters that were updated
        - failed: List of parameters that were not applied, each with a
          "name" and a "reason" (status is "error" if this is non-empty;
          settings that did apply stay applied)

    Examples:
        set_render_settings("/out/karma1", {"samplesperpixel": 64, "engine": "xpu"})
        set_render_settings("/out/mantra1", {"vm_samplesx": 6, "vm_samplesy": 6})
    """
    return tools.set_render_settings(rop_path, settings, HOUDINI_HOST, HOUDINI_PORT)


@mcp.tool
def create_render_node(
    rop_type: str,
    name: str | None = None,
    settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Create a new render node (ROP) with optional settings.

    Args:
        rop_type: Type of ROP to create. Common types:
            - "opengl": Fast viewport render (recommended for previews)
            - "karma": Karma renderer (CPU or GPU)
            - "ifd": Mantra renderer
        name: Optional name for the node (auto-generated if not provided)
        settings: Optional dict of parameter values to set on creation

    Returns:
        Dict with:
        - status: "success" or "error"
        - rop_path: Path to the created ROP
        - rop_type: Type of ROP created
        - settings_applied: List of settings that were applied

    Examples:
        create_render_node("karma", "hero_render", {"engine": "xpu", "samplesperpixel": 64})
        create_render_node("opengl", settings={"antialias": 8})
        create_render_node("ifd", "final_render")
    """
    return tools.create_render_node(rop_type, name, settings, HOUDINI_HOST, HOUDINI_PORT)


@mcp.tool
def sample_points(
    node_path: str, bbox: list[float], max_n: StrictInt = 64, attributes: list[str] | None = None
) -> dict[str, Any]:
    """Sample point numbers evenly within inclusive SOP-local [xmin,ymin,zmin,xmax,ymax,zmax].

    Returns up to 500 points with requested numeric attributes (default P).
    Sampled output is not a whole-mesh validation. Check items_truncated for response limits.
    """
    from .adapters.point_sample import sample
    from .connection import ensure_connected, get_connection
    from .core.responses import apply_response_cap

    hou = ensure_connected(HOUDINI_HOST, HOUDINI_PORT)
    return apply_response_cap(
        sample(
            hou,
            get_connection(),
            node_path,
            bbox,
            ["P"] if attributes is None else attributes,
            max_n,
        )
    )


@mcp.tool
async def find_error_nodes(
    root_path: str = "/",
    include_warnings: bool = True,
    max_results: int = 100,
    summarize: bool = False,
) -> dict[str, Any]:
    """
    Find all nodes with cook errors or warnings in the scene.

    Scans the entire node hierarchy starting from root_path and returns
    all nodes that have errors or warnings. Essential for debugging
    complex scenes where error locations are unknown.

    Args:
        root_path: Root path to start search from (default: "/" for entire scene)
        include_warnings: Whether to include nodes with warnings (default: True)
        max_results: Maximum number of results to return (default: 100)
        summarize: If True, use AI to triage and prioritize errors (default: False).
                  Provides actionable fix order and identifies root causes.

    Returns:
        Dict with error/warning nodes including:
        - error_nodes: List of nodes with errors (path, name, type, errors)
        - warning_nodes: List of nodes with warnings (if include_warnings=True)
        - error_count: Number of error nodes found
        - warning_count: Number of warning nodes found
        - total_scanned: Number of nodes scanned
        - ai_summary: (if summarize=True) AI-generated triage with prioritized fixes

    Examples:
        find_error_nodes()  # Find all errors in scene
        find_error_nodes("/obj/geo1")  # Find errors within a specific network
        find_error_nodes(include_warnings=False)  # Only errors, no warnings
        find_error_nodes(summarize=True)  # Get AI triage of errors
    """
    return await application.find_error_nodes(
        root_path, include_warnings, max_results, summarize, HOUDINI_HOST, HOUDINI_PORT
    )


@mcp.tool
def check_connection() -> dict[str, Any]:
    """
    Check Houdini connection status with detailed info.

    Returns connection status, Houdini version, build info, and current hip file.
    Attempts to connect if not already connected.
    """
    return application.check_connection(HOUDINI_HOST, HOUDINI_PORT)


@mcp.tool
def ping_houdini() -> dict[str, Any]:
    """
    Quick connectivity test to Houdini.

    Returns True if Houdini RPC server is reachable.
    Does not maintain a persistent connection.
    """
    return application.ping_houdini(HOUDINI_HOST, HOUDINI_PORT)


@mcp.tool
def validate_wiring(node_path: str, expected_sources: list[str] | None = None) -> dict[str, Any]:
    """Check Vellum solver stream labels or Copy to Points input order without cooking.

    Pass absolute expected_sources in slot order (source, targets for Copy to Points;
    geometry, constraints, optional collision for Vellum). Generic outputs without explicit
    expectations are unknown. Checks connections only, not cooked data.
    """
    from .adapters.wiring_review import inspect_wiring
    from .connection import ensure_connected

    return inspect_wiring(ensure_connected(HOUDINI_HOST, HOUDINI_PORT), node_path, expected_sources)


@mcp.tool
def connect_nodes(
    src_path: str, dst_path: str, dst_input_index: int = 0, src_output_index: int = 0
) -> dict[str, Any]:
    """
    Wire output of source node to input of destination node.

    Validates that node types are compatible (e.g., SOP→SOP, OBJ→OBJ) before connecting.
    Automatically disconnects existing connection if the destination input is already wired.

    Args:
        src_path: Path to source node (e.g., "/obj/geo1/grid1")
        dst_path: Path to destination node (e.g., "/obj/geo1/noise1")
        dst_input_index: Input index on destination node (default: 0)
        src_output_index: Output index on source node (default: 0)

    Returns:
        Dict with connection result including validation and connection details.

    Examples:
        connect_nodes("/obj/geo1/grid1", "/obj/geo1/noise1")
        connect_nodes("/obj/geo1/grid1", "/obj/geo1/merge1", dst_input_index=1)
    """
    return run_transactional(
        "connect_nodes",
        lambda: tools.connect_nodes(
            src_path, dst_path, dst_input_index, src_output_index, HOUDINI_HOST, HOUDINI_PORT
        ),
        host=HOUDINI_HOST,
        port=HOUDINI_PORT,
        affected_paths=[src_path, dst_path],
    )


@mcp.tool
def disconnect_node_input(node_path: str, input_index: int = 0) -> dict[str, Any]:
    """
    Break/disconnect an input connection on a node.

    Args:
        node_path: Path to the node (e.g., "/obj/geo1/noise1")
        input_index: Input index to disconnect (default: 0)

    Returns:
        Dict with disconnection result including previous connection info if applicable.

    Examples:
        disconnect_node_input("/obj/geo1/noise1")  # Disconnect first input
        disconnect_node_input("/obj/geo1/merge1", input_index=1)  # Disconnect second input
    """
    return run_transactional(
        "disconnect_node_input",
        lambda: tools.disconnect_node_input(node_path, input_index, HOUDINI_HOST, HOUDINI_PORT),
        host=HOUDINI_HOST,
        port=HOUDINI_PORT,
        affected_paths=[node_path],
    )


@mcp.tool
def set_node_flags(
    node_path: str,
    display: bool | None = None,
    render: bool | None = None,
    bypass: bool | None = None,
) -> dict[str, Any]:
    """
    Set display, render, and bypass flags on a node.

    Only non-None values are set, allowing partial flag updates.
    Checks for flag availability using hasattr() before setting.

    Args:
        node_path: Path to the node (e.g., "/obj/geo1/sphere1")
        display: Display flag value (True/False) or None to skip
        render: Render flag value (True/False) or None to skip
        bypass: Bypass flag value (True/False) or None to skip

    Returns:
        Dict with result and flags that were set.

    Examples:
        set_node_flags("/obj/geo1/sphere1", display=True, render=True)
        set_node_flags("/obj/geo1/noise1", bypass=True)
        set_node_flags("/obj/geo1/mountain1", display=True)  # Only set display
    """
    return run_transactional(
        "set_node_flags",
        lambda: tools.set_node_flags(
            node_path, display, render, bypass, HOUDINI_HOST, HOUDINI_PORT
        ),
        host=HOUDINI_HOST,
        port=HOUDINI_PORT,
        affected_paths=[node_path],
    )


@mcp.tool
def reorder_inputs(node_path: str, new_order: list[int]) -> dict[str, Any]:
    """
    Reorder inputs on a node (useful for merge nodes).

    Each entry selects the old slot for that destination. Use a permutation of
    0 through N-1; later slots are preserved. [1, 0] swaps the first two inputs.

    Args:
        node_path: Path to the node (e.g., "/obj/geo1/merge1")
        new_order: List specifying new input order (e.g., [1, 0, 2] to swap first two)

    Returns:
        Dict with reordering result including reconnection details.

    Examples:
        reorder_inputs("/obj/geo1/merge1", [1, 0, 2, 3])  # Swap first two inputs
        reorder_inputs("/obj/geo1/merge1", [2, 1, 0])  # Reverse three inputs
    """
    return run_transactional(
        "reorder_inputs",
        lambda: tools.reorder_inputs(node_path, new_order, HOUDINI_HOST, HOUDINI_PORT),
        host=HOUDINI_HOST,
        port=HOUDINI_PORT,
        affected_paths=[node_path],
    )


@mcp.tool
def compare_asset_versions(
    before: dict[str, Any], after: dict[str, Any], attribute: str = "name"
) -> dict[str, Any]:
    """Compare two saved get_geo_summary batch nodes rows with counts_by_prim_attribute.

    Use the same scalar string attribute in both captures. Shows primitive losses
    first. Unchanged counts do not establish geometric identity or asset quality.
    Hashes identify the supplied census evidence, not a live scene revision.
    """
    from .core.asset_comparison import compare_counts
    from .core.responses import apply_response_cap

    if not attribute.strip() or len(attribute) > 128:
        raise ValueError("Expected a primitive attribute name")
    try:
        return apply_response_cap(compare_counts(before, after, attribute))
    except ValueError as exc:
        return {"status": "unknown", "reason": str(exc)}


@mcp.tool
def validate_motion(
    node_path: str,
    frames: list[StrictInt],
    max_distance_per_frame: float,
    loop_tolerance: float | None = None,
) -> dict[str, Any]:
    """Check marker motion at 2-64 increasing frames in SOP-local space.

    Samples identified points, not primitives: the SOP needs 1-4096 points with an
    integer point attribute "id", usually a marker SOP. Per-frame limits are proven only by consecutive
    frames. Any gap returns unknown with peak_mean_over_gap, a lower bound, but a
    gap chord that already exceeds the limit fails. Optionally compare first and
    last positions; include the repeated endpoint for a loop. Not swept collision.
    """
    from .motion import validate

    return validate(
        node_path, frames, max_distance_per_frame, loop_tolerance, HOUDINI_HOST, HOUDINI_PORT
    )


@mcp.tool
def get_parameter_schema(
    node_path: str, parm_name: str | None = None, max_parms: int = 100
) -> dict[str, Any]:
    """
    Get parameter metadata/schema for intelligent parameter setting.

    Returns detailed parameter information including types, defaults, ranges,
    menu items, tuple sizes, and current values. Essential for understanding
    what parameters are available on a node and how to set them correctly.

    Args:
        node_path: Full path to the node (e.g., "/obj/geo1/sphere1")
        parm_name: Optional specific parameter name. If provided, returns only that parameter's schema.
                  If None, returns schema for all parameters (up to max_parms)
        max_parms: Maximum number of parameters to return when parm_name is None (default: 100)

    Returns:
        Dict containing parameter schemas with type information, defaults, ranges, and current values.

    Schema includes:
        - name: Parameter name
        - label: UI label
        - type: Parameter type (float, int, string, menu, toggle, vector, ramp, etc.)
        - default: Default value(s)
        - min/max: Numeric ranges (if applicable)
        - menu_items: List of {label, value} for menu parameters
        - tuple_size: Size for vector parameters
        - is_animatable: Whether parameter can be keyframed
        - current_value: Current parameter value

    Examples:
        # Get all parameters on a sphere
        get_parameter_schema("/obj/geo1/sphere1")

        # Get specific parameter info
        get_parameter_schema("/obj/geo1/sphere1", parm_name="radx")

        # Get info for translate parameter (vector)
        get_parameter_schema("/obj/geo1", parm_name="t")
    """
    return tools.get_parameter_schema(node_path, parm_name, max_parms, HOUDINI_HOST, HOUDINI_PORT)


@mcp.tool
def render_face_diagnostic(
    isolate_node: str, shell_prim: int | None = None, view: str = "iso", backfacecull: bool = False
):
    """Return a PNG and JSON for a SOP or shell by first_prim. Teal faces the viewer;
    coral faces away. SOP-space front (+Z), back, side (+X) or iso. facing_pct is
    the visible pixel percentage toward the viewer after culling, null if empty.
    Leave culling off to compare both sides. This verdict does not assess winding.
    """
    from fastmcp.utilities.types import Image

    from .face_preview import preview

    metadata, data = preview(
        isolate_node, shell_prim, view, backfacecull, HOUDINI_HOST, HOUDINI_PORT, report=True
    )
    return [Image(data=data, format="png"), metadata]


@mcp.tool
def define_assembly_contract(contacts: list[dict[str, Any]]) -> dict[str, Any]:
    """Validate and return reusable contact rules, not stored on the scene.

    Each rule specifies absolute SOP paths a and b and either max_gap for required
    contact or min_clearance for required separation, in shared SOP-local units.
    """
    from .assembly import contract

    return contract(contacts)


@mcp.tool
def validate_assembly(contacts: list[dict[str, Any]]) -> dict[str, Any]:
    """Check 1-32 contract rules on same-network polygon SOPs at the current frame.

    Measures minimum surface distance, not volume containment, load-bearing support
    or penetration depth. surfaces_meet means zero computed distance, including
    touching. confirmed_groups use passing max_gap rules only; unknown_rule_indices
    are zero-based. Unknown is not a pass. Box bounds prune distant triangles, so only
    nearby pairs get the exact test. Budgets per call: 20 million triangle pairs, one
    million exact evaluations per rule, 10,000 triangles per SOP. Reports pair counts.
    """
    from .assembly import validate

    return validate(contacts, HOUDINI_HOST, HOUDINI_PORT)


@mcp.tool
def analyze_contacts(a: str, b: str, max_gap: float = 0.0) -> dict[str, Any]:
    """Measure a pair's surface gap and closest points in shared SOP-local coordinates."""
    return validate_assembly([{"a": a, "b": b, "max_gap": max_gap}])


@mcp.tool
def validate_geometry(
    node_paths: list[str], require_outward: bool = False, split_by_input: bool = False
) -> dict[str, Any]:
    """Inspect up to 64 SOPs using shared point IDs. Returns up to 16 shells per part.

    With split_by_input=true, supply one Merge SOP or its output null. Inspect that
    output and up to 63 connected inputs. merge_inputs maps slots to parts by path.
    Only source output 0 is supported; other connections are rejected.
    Each first_prim is local to its SOP, not an index into the merged output.

    After native box calibration, negative signed volume means outward normals and
    positive means inward. Open shells and failed calibration give unknown orientation.
    Set require_outward=true for exterior solids such as sail stocks and canvas to
    fail on inward shells. Cavities may intentionally face inward. Never reverse a
    mixed node wholesale. Camera-facing colour is not a winding verdict.
    """
    from .geometry_health import validate

    return validate(
        node_paths,
        HOUDINI_HOST,
        HOUDINI_PORT,
        require_outward=require_outward,
        split_by_input=split_by_input,
    )


@mcp.tool
def validate_output_completeness(
    node_path: str, required: dict[str, StrictInt], attribute: str = "name"
) -> dict[str, Any]:
    """Check expected component labels on a final SOP, e.g. required={"stock": 8, "canvas": 1}.

    Values are minimum primitive counts, not instance counts. Use a scalar string
    primitive attribute that survives the merge. Missing labels fail; unavailable
    attributes or failed cooks are unknown. Does not establish physical attachment.
    """
    return application.output_completeness(
        node_path, required, attribute, HOUDINI_HOST, HOUDINI_PORT
    )


@mcp.tool
async def get_geo_summary(
    node_path: str | None = None,
    max_sample_points: int = 16,
    include_attributes: bool = True,
    include_groups: bool = True,
    summarize: bool = False,
    min_points: int | None = None,
    min_primitives: int | None = None,
    min_extent: dict[str, float] | None = None,
    node_paths: list[str] | None = None,
    counts_by_prim_attribute: str | None = None,
) -> dict[str, Any]:
    """
    Get geometry statistics and metadata for verification.

    Alternatively pass node_paths (1-64 SOPs) for a compact batch census. Returns
    ordered nodes with point, primitive and vertex counts or per-node errors.
    Set counts_by_prim_attribute="shop_materialpath" for a scalar string histogram
    (128 distinct values per node, one million primitives per batch). Do not mix
    batch mode with single-node sampling, summaries or expectations.

    Check geometry_health before any winding change. Never reverse a whole node
    when whole_node_reverse is do_not_reverse. Use inspect_first_prim with
    render_face_diagnostic to isolate shell examples from the same cook.

    Returns comprehensive geometry information including point/primitive counts,
    bounding box, attributes, groups, and optionally sample points. This tool is
    essential for agents to verify results after geometry operations.

    Args:
        node_path: Full path to the SOP node (e.g., "/obj/geo1/sphere1")
        min_points: Optional expected minimum. Use 1 if empty geometry is unexpected.
        min_extent: Minimum SOP-space bounding box sizes by axis, e.g. {"z": 0.1}. Omitted axes are not checked.
        min_primitives: Optional expected primitive minimum. Check geometry_checks for pass, fail or unknown independently of tool status.
        max_sample_points: Maximum number of sample points to return (default: 16, max: 10000).
                          Set to 0 to skip point sampling.
        include_attributes: Whether to include attribute metadata (default: True)
        include_groups: Whether to include group information (default: True)
        summarize: If True, use AI to generate a concise summary of the geometry (default: False).
                  Useful for large/complex geometry to reduce token usage.

    Returns:
        Dict with comprehensive geometry summary including:
        - point_count, primitive_count, vertex_count: Geometry topology stats
        - bounding_box: {min, max, size, center} vectors in SOP space
        - cook_state: Current cook state ("cooked", "dirty", "uncooked", "error")
        - attributes: Metadata for point/primitive/vertex/detail attributes
        - groups: Names of point and primitive groups
        - sample_points: Optional array of first N points with their attribute values
        - ai_summary: (if summarize=True) AI-generated insights about the geometry

    Edge Cases:
        - Uncooked geometry: Tool will attempt to cook the node first
        - Empty geometry: Returns zeros for counts, not an error
        - Massive geometry (>1M points): Automatically caps sampling with warning
        - No geometry/Not a SOP: Returns error status

    Examples:
        # Basic geometry summary with 50 sample points
        get_geo_summary("/obj/geo1/sphere1", max_sample_points=50)

        # Just get counts and bbox, skip attributes/groups/samples
        get_geo_summary("/obj/geo1/grid1", max_sample_points=0,
                       include_attributes=False, include_groups=False)

        # Full detail for verification with AI summary
        get_geo_summary("/obj/geo1/noise1", max_sample_points=200, summarize=True)
    """
    if node_paths is not None:
        if (
            node_path is not None
            or summarize
            or max_sample_points != 16
            or not include_attributes
            or not include_groups
            or any(x is not None for x in (min_points, min_primitives, min_extent))
        ):
            raise ValueError("Cannot combine node_paths with single-node options")
        return application.geometry_census(
            node_paths, counts_by_prim_attribute, HOUDINI_HOST, HOUDINI_PORT
        )
    if counts_by_prim_attribute is not None:
        raise ValueError(
            "counts_by_prim_attribute requires batch mode: use node_paths=[path] instead of node_path"
        )
    if node_path is None:
        raise ValueError("Provide node_path or node_paths")
    return await application.get_geo_summary(
        node_path,
        max_sample_points,
        include_attributes,
        include_groups,
        summarize,
        HOUDINI_HOST,
        HOUDINI_PORT,
        min_points,
        min_primitives,
        min_extent,
    )


@mcp.tool
def search_houdini_docs(
    query: str, offset: int = 0, live: bool = False, read: bool = False, budget_bytes: int = 2048
) -> dict[str, Any]:
    """Search installed Houdini docs offline by keywords (e.g. 'vex noise', 'hou.Node').

    Pass a returned path as query (e.g. 'nodes/sop/box') to read that page.
    Read its uri as an MCP resource or repeat with next_offset for more text.
    Default: short preview. Set read=True for longer pages, live=True for up to 24
    registered parameter names on node paths. JSON budget: 512-8192 UTF-8 bytes.
    """
    from .direct import compact, lookup

    if not 512 <= budget_bytes <= 8192:
        return {"error": "budget_bytes must be 512-8192"}
    if live:
        try:
            result = lookup(query, offset, hou=tools.ensure_connected(HOUDINI_HOST, HOUDINI_PORT))
        except Exception as exc:
            result = {**lookup(query, offset), "runtime": {"error": str(exc)[:160]}}
    else:
        result = lookup(query, offset)
    return compact(result, offset, budget_bytes, read)


@mcp.tool
def get_houdini_help(
    help_type: str,
    item_name: str,
    timeout: int = 10,
) -> dict[str, Any]:
    """
    Fetch Houdini documentation from SideFX website.

    Retrieves and parses help documentation for nodes, VEX functions,
    and Python API. Helps AI understand Houdini concepts without
    hallucinating parameter names or functionality.

    NOTE: This tool does NOT require a Houdini connection - it fetches
    documentation directly from the SideFX website.

    Args:
        help_type: Type of documentation to fetch. Supported types:
            - "sop": SOP nodes (e.g., "box", "scatter", "vdbfrompolygons")
            - "obj": Object nodes (e.g., "geo", "cam", "light")
            - "dop": DOP nodes (e.g., "pyrosolver", "rbdpackedobject")
            - "cop2": COP nodes (e.g., "mosaic", "blur")
            - "chop": CHOP nodes (e.g., "math", "wave")
            - "vop": VOP nodes (e.g., "bind", "noise")
            - "lop": LOP/Solaris nodes (e.g., "usdimport", "materiallibrary")
            - "top": TOP/PDG nodes (e.g., "pythonscript", "wedge")
            - "rop": ROP nodes (e.g., "geometry", "karma")
            - "vex_function": VEX functions (e.g., "noise", "lerp", "chramp")
            - "python_hou": Python hou module classes (e.g., "Node", "Geometry")
        item_name: Name of the node or function (e.g., "box", "noise", "Node")
        timeout: Request timeout in seconds (default: 10)

    Returns:
        Dict with:
        - status: "success" or "error"
        - title: Documentation title
        - url: Source URL
        - description: Summary description
        - parameters: List of parameters with names, descriptions, and options
        - inputs: List of input connections (for nodes)
        - outputs: List of output connections (for nodes)
        - vex_info: Signature and return type (for VEX functions)
        - methods: Class methods (for Python hou module)

    Examples:
        get_houdini_help("sop", "box")  # Get box SOP documentation
        get_houdini_help("vex_function", "noise")  # Get VEX noise function docs
        get_houdini_help("python_hou", "Node")  # Get hou.Node class docs
        get_houdini_help("obj", "cam")  # Get camera object docs
    """
    return tools.get_houdini_help(help_type, item_name, timeout)


@mcp.tool
def create_material(
    material_type: str = "principledshader",
    name: str | None = None,
    parent_path: str = "/mat",
    parameters: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Create a new material/shader node.

    Creates a material node in the specified context (typically /mat or /shop).
    Supports common material types like Principled Shader, MaterialX, and classic shaders.

    Args:
        material_type: Type of material to create. Common types:
            - "principledshader": Houdini's standard PBR shader (recommended)
            - "mtlxstandard_surface": MaterialX Standard Surface
            - "classicshader": Classic Mantra shader
        name: Optional name for the material. Auto-generated if not provided.
        parent_path: Parent context path (default: "/mat", alternative: "/shop")
        parameters: Optional dict of parameter values to set on the material.
            Common principledshader parameters:
            - basecolor: [r, g, b] base color
            - rough: float roughness (0-1)
            - metallic: float metallic (0-1)

    Returns:
        Dict with material_path, material_name, material_type, parameters_set

    Examples:
        create_material()  # Create default principled shader
        create_material("principledshader", "red_metal",
                       parameters={"basecolor": [1, 0, 0], "metallic": 1.0})
    """
    return run_transactional(
        "create_material",
        lambda: tools.create_material(
            material_type, name, parent_path, parameters, HOUDINI_HOST, HOUDINI_PORT
        ),
        host=HOUDINI_HOST,
        port=HOUDINI_PORT,
        affected_paths=[parent_path],
    )


@mcp.tool
def assign_material(
    geometry_path: str,
    material_path: str,
    group: str = "",
) -> dict[str, Any]:
    """
    Assign a material to geometry.

    Creates a Material SOP inside the geometry node to apply the material,
    or sets the shop_materialpath parameter directly.

    Args:
        geometry_path: Path to the geometry OBJ node (e.g., "/obj/geo1")
        material_path: Path to the material node (e.g., "/mat/principledshader1")
        group: Optional primitive group to apply material to (empty = all primitives)

    Returns:
        Dict with geometry_path, material_path, material_sop_path, method

    Examples:
        assign_material("/obj/geo1", "/mat/red_metal")
        assign_material("/obj/geo1", "/mat/gold", group="top_faces")
    """
    return run_transactional(
        "assign_material",
        lambda: tools.assign_material(
            geometry_path, material_path, group, HOUDINI_HOST, HOUDINI_PORT
        ),
        host=HOUDINI_HOST,
        port=HOUDINI_PORT,
        affected_paths=[geometry_path, material_path],
    )


@mcp.tool
def get_material_info(material_path: str) -> dict[str, Any]:
    """
    Get detailed information about a material node.

    Returns material type, parameters, and texture references.

    Args:
        material_path: Path to the material node (e.g., "/mat/principledshader1")

    Returns:
        Dict with:
        - material_path: Path to the material
        - material_name: Name of the material
        - material_type: Type of material (e.g., "principledshader")
        - parameters: Dict of parameter names to current values
        - textures: List of texture file references found

    Examples:
        get_material_info("/mat/principledshader1")
    """
    return tools.get_material_info(material_path, HOUDINI_HOST, HOUDINI_PORT)


@mcp.tool
def layout_children(
    node_path: str,
    horizontal_spacing: float = 2.0,
    vertical_spacing: float = 1.0,
) -> dict[str, Any]:
    """
    Auto-layout child nodes in a network.

    Calls Houdini's built-in layoutChildren() to automatically arrange
    child nodes in a clean, organized layout.

    Args:
        node_path: Path to the parent node (e.g., "/obj/geo1")
        horizontal_spacing: Horizontal spacing between nodes (default: 2.0)
        vertical_spacing: Vertical spacing between nodes (default: 1.0)

    Returns:
        Dict with node_path and child_count

    Examples:
        layout_children("/obj/geo1")
        layout_children("/obj/geo1", horizontal_spacing=3.0, vertical_spacing=2.0)
    """
    return run_transactional(
        "layout_children",
        lambda: tools.layout_children(
            node_path, horizontal_spacing, vertical_spacing, HOUDINI_HOST, HOUDINI_PORT
        ),
        host=HOUDINI_HOST,
        port=HOUDINI_PORT,
        affected_paths=[node_path],
    )


@mcp.tool
def set_parameters(edits: list[dict[str, Any]]) -> dict[str, Any]:
    """Set 1-64 static scalar parameters in one undo group and verify final values.

    Each edit has node_path, param_name and value (string, int, float or toggle).
    Use component names such as tx. Duplicate targets and keyed channels are rejected.
    Undo covers Houdini edits, not external callback side effects.
    """
    from .adapters.parameter_batch import apply_batch, prepare
    from .connection import ensure_connected

    hou = ensure_connected(HOUDINI_HOST, HOUDINI_PORT)
    try:
        targets = prepare(hou, edits)
    except ValueError as exc:
        return {"status": "error", "outcome": "not_applied", "message": str(exc)}

    def write():
        if ensure_connected(HOUDINI_HOST, HOUDINI_PORT) is not hou:
            return {"status": "error", "message": "Houdini session changed"}
        return apply_batch(hou, targets)

    return run_transactional(
        "set_parameters",
        write,
        host=HOUDINI_HOST,
        port=HOUDINI_PORT,
        affected_paths=list(dict.fromkeys(path for path, _ in targets)),
    )


@mcp.tool
def set_node_color(node_path: str, color: list[float]) -> dict[str, Any]:
    """
    Set the display color of a node in the network editor.

    Args:
        node_path: Path to the node (e.g., "/obj/geo1/sphere1")
        color: RGB color values as [r, g, b] where each value is 0.0-1.0

    Returns:
        Dict with node_path and color

    Examples:
        set_node_color("/obj/geo1/sphere1", [1, 0, 0])  # Red
        set_node_color("/obj/geo1/important", [1, 1, 0])  # Yellow
    """
    return run_transactional(
        "set_node_color",
        lambda: tools.set_node_color(node_path, color, HOUDINI_HOST, HOUDINI_PORT),
        host=HOUDINI_HOST,
        port=HOUDINI_PORT,
        affected_paths=[node_path],
    )


@mcp.tool
def set_node_position(node_path: str, x: float, y: float) -> dict[str, Any]:
    """
    Set the position of a node in the network editor.

    Args:
        node_path: Path to the node (e.g., "/obj/geo1/sphere1")
        x: X position in network editor units
        y: Y position in network editor units

    Returns:
        Dict with node_path and position

    Examples:
        set_node_position("/obj/geo1/sphere1", 0, 0)
        set_node_position("/obj/geo1/sphere1", 5.0, -3.0)
    """
    return run_transactional(
        "set_node_position",
        lambda: tools.set_node_position(node_path, x, y, HOUDINI_HOST, HOUDINI_PORT),
        host=HOUDINI_HOST,
        port=HOUDINI_PORT,
        affected_paths=[node_path],
    )


@mcp.tool
def create_network_box(
    parent_path: str,
    node_paths: list[str],
    label: str = "",
    color: list[float] | None = None,
) -> dict[str, Any]:
    """
    Create a network box around a group of nodes.

    Network boxes help organize and visually group related nodes.

    Args:
        parent_path: Path to the parent network (e.g., "/obj/geo1")
        node_paths: List of node paths to include in the box
        label: Optional label text for the network box
        color: Optional RGB color [r, g, b] for the box (0.0-1.0 each)

    Returns:
        Dict with network_box_name, nodes_contained, label

    Examples:
        create_network_box("/obj/geo1", ["/obj/geo1/sphere1", "/obj/geo1/noise1"], "Deform")
    """
    return run_transactional(
        "create_network_box",
        lambda: tools.create_network_box(
            parent_path, node_paths, label, color, HOUDINI_HOST, HOUDINI_PORT
        ),
        host=HOUDINI_HOST,
        port=HOUDINI_PORT,
        affected_paths=[parent_path, *node_paths],
    )


@mcp.tool
def manage_cache(action: str = "stats") -> dict[str, Any]:
    """
    Manage the Houdini MCP cache system.

    The cache stores frequently-accessed data like node types to improve
    performance. Node types are cached on first access and subsequent calls
    are instant.

    Args:
        action: Cache action to perform:
            - "stats": Get cache statistics (hits, misses, entry counts)
            - "invalidate": Clear all caches (forces refresh on next access)
            - "warmup": Pre-populate caches (may take a few seconds)

    Returns:
        Dict with cache information including:
        - action: The action that was performed
        - For "stats": Cache statistics for node_types
        - For "invalidate": Confirmation message
        - For "warmup": Warmup timing and entry counts

    Examples:
        manage_cache()  # Get cache stats (default)
        manage_cache("stats")  # Same as above
        manage_cache("invalidate")  # Clear caches
        manage_cache("warmup")  # Pre-populate caches
    """
    return application.manage_cache(action, HOUDINI_HOST, HOUDINI_PORT)


@mcp.tool
def get_summarization_status() -> dict[str, Any]:
    """
    Get AI summarization configuration and status.

    Returns current summarization settings including:
    - Whether summarization is enabled
    - Which model is being used
    - Proxy URL
    - Token thresholds for automatic summarization

    Use this to verify AI summarization is properly configured
    before using summarize=True on other tools.

    Returns:
        Dict with summarization configuration including:
        - enabled: Whether AI summarization is active
        - model: Claude model used for summarization
        - proxy_url: URL of the Claude API proxy
        - auto_threshold_tokens: Token count that triggers auto-summarization
        - target_summary_tokens: Target size for generated summaries
    """
    return tools.get_summarization_status()


@mcp.tool
def capture_pane_screenshot(
    pane_type_name: str = "NetworkEditor",
    save_path: str | None = None,
    fit_contents: bool = False,
) -> dict[str, Any]:
    """
    Capture a screenshot of a Houdini pane tab.

    Uses Qt screen grab to capture the specified pane type. Returns
    base64-encoded PNG or saves to disk if save_path provided.

    Args:
        pane_type_name: Pane type to capture (default: "NetworkEditor")
            Common types: NetworkEditor, SceneViewer, Parm, IPRViewer,
            CompositorViewer, ChannelEditor, PythonShell, Textport
        save_path: Optional path to save PNG file (returns base64 if not provided)
        fit_contents: If True, fit/frame all contents before capture (default: False).
            When False, captures the current view (what the user is looking at).
            Supported for: NetworkEditor, SceneViewer, CompositorViewer, ChannelEditor.

    Returns:
        Dict with status, geometry, and either image_base64 or file_path

    Note:
        Panes on inactive desktops cannot be captured (invalid geometry).
        Use list_visible_panes() to find capturable panes.
    """
    return tools.capture_pane_screenshot(
        pane_type_name, save_path, fit_contents, HOUDINI_HOST, HOUDINI_PORT
    )


@mcp.tool
def list_visible_panes() -> dict[str, Any]:
    """
    List all visible pane tabs in the current Houdini layout.

    Returns information about all panes across all desktops, including
    which ones are capturable (visible on current desktop with valid geometry).

    Returns:
        Dict with:
        - current_desktop: Name of active desktop
        - panes: List of pane info (name, type, desktop, is_visible, capturable)
        - capturable_count: Number of panes that can be captured
        - total_count: Total number of panes
        - available_types: List of all valid pane type names
    """
    return tools.list_visible_panes(HOUDINI_HOST, HOUDINI_PORT)


@mcp.tool
def capture_multiple_panes(
    pane_types: list[str],
    save_dir: str | None = None,
) -> dict[str, Any]:
    """
    Capture screenshots of multiple pane types in one call.

    More efficient than calling capture_pane_screenshot multiple times
    as it reuses Qt module references.

    Args:
        pane_types: List of pane type names to capture
            e.g., ["NetworkEditor", "SceneViewer", "Parm"]
        save_dir: Optional directory to save PNGs (returns base64 if not provided)

    Returns:
        Dict with:
        - status: "success" if any captures succeeded
        - success_count: Number of successful captures
        - total_requested: Number of pane types requested
        - results: Per-pane results with image_base64 or file_path
    """
    return tools.capture_multiple_panes(pane_types, save_dir, HOUDINI_HOST, HOUDINI_PORT)


@mcp.tool
def render_node_network(
    node_path: str = "/obj",
    fit_contents: bool = True,
) -> dict[str, Any]:
    """
    Capture a screenshot of a node's network showing its children.

    Navigates the NetworkEditor to the specified node and captures a screenshot.
    Useful for visualizing the network structure of any node context.

    Args:
        node_path: Path to the node whose network to capture (default: "/obj").
            The NetworkEditor will navigate into this node to show its children.
            Examples: "/obj", "/obj/geo1", "/stage", "/mat"
        fit_contents: If True, frame all children in view before capture (default: True).
            Set to False to capture the current zoom/pan state.

    Returns:
        Dict with:
        - status: "success" or "error"
        - node_path: The node path that was navigated to
        - child_count: Number of children in the network
        - geometry: x, y, width, height of the captured region
        - image_base64: Base64-encoded PNG image data

    Example:
        render_node_network("/obj")  # Capture /obj network
        render_node_network("/obj/geo1")  # Capture SOPs inside geo1
        render_node_network("/stage")  # Capture LOPs/Solaris network
    """
    return tools.render_node_network(node_path, fit_contents, HOUDINI_HOST, HOUDINI_PORT)


def run_server(transport: str = "http", port: int = 3055, host: str | None = None) -> None:
    """Run the MCP server.

    The HTTP bind address is `host` if given, else the MCP_HOST environment
    variable (read at call time) if set and non-empty, else loopback.
    """
    level = configure_logging()
    bind_host = host or os.environ.get("MCP_HOST", "").strip() or "127.0.0.1"
    logger.info(f"Starting Houdini MCP Server on {transport}://{bind_host}:{port}")
    logger.info(f"Houdini connection target: {HOUDINI_HOST}:{HOUDINI_PORT}")
    logger.info(f"Log level: {level}")

    if transport == "stdio":
        mcp.run(transport="stdio", show_banner=False)
    elif transport in ("http", "streamable-http"):
        allowed = allowed_hosts_from_env(bind_host)
        logger.info(f"Allowed Host/Origin names: {sorted(allowed)}")
        mcp.run(
            transport="http",
            host=bind_host,
            port=port,
            # The middleware below owns both checks, including proxy hostnames.
            host_origin_protection=False,
            middleware=[Middleware(HostOriginGuard, allowed_hosts=allowed)],
        )
    else:
        raise ValueError("Use stdio or Streamable HTTP (http)")


if __name__ == "__main__":
    run_server()
