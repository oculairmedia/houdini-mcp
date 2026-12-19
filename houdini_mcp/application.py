"""Application services shared by MCP transports.

The MCP server should only expose schemas and pass configured connection
settings into this layer. Cross-tool orchestration such as optional
summarisation, cache maintenance, and connection reports lives here.
"""

from __future__ import annotations

import math
import time
from typing import Any

from . import tools
from .connection import ensure_connected, get_connection_info, is_connected, ping
from .core.responses import apply_response_cap


def execute_code(
    code: str,
    capture_diff: bool,
    max_stdout_size: int,
    max_stderr_size: int,
    max_diff_nodes: int,
    timeout: int,
    allow_dangerous: bool,
    allow_heavy_geometry: bool,
    policy: str,
    host: str,
    port: int,
) -> dict[str, Any]:
    """Run a Houdini program under policy and enforce the response bound."""
    return apply_response_cap(
        tools.execute_code(
            code=code,
            capture_diff=capture_diff,
            max_stdout_size=max_stdout_size,
            max_stderr_size=max_stderr_size,
            max_diff_nodes=max_diff_nodes,
            timeout=timeout,
            allow_dangerous=allow_dangerous,
            allow_heavy_geometry=allow_heavy_geometry,
            policy=policy,
            host=host,
            port=port,
        )
    )


async def serialize_scene(
    root_path: str,
    include_params: bool,
    summarize: bool,
    host: str,
    port: int,
) -> dict[str, Any]:
    """Serialize a scene and add an AI summary when requested or useful."""
    result = tools.serialize_scene(root_path, include_params, 10, host, port)
    if summarize or tools.should_summarize(result):
        result = await tools.summarize_scene(result)
    return result


async def find_error_nodes(
    root_path: str,
    include_warnings: bool,
    max_results: int,
    summarize: bool,
    host: str,
    port: int,
) -> dict[str, Any]:
    """Find node errors, optionally summarize them, then enforce response bounds."""
    result = tools.find_error_nodes(
        root_path, include_warnings, max_results, host, port, _defer_cap=True
    )
    if summarize or result.get("error_count", 0) > 5:
        result = await tools.summarize_errors(result)
    return apply_response_cap(result)


def construction_report(node_path, origin, step, count, tolerance, host, port):
    import hashlib
    import json

    from .core.construction import check_sites, expected_sites

    if not node_path.startswith("/"):
        raise ValueError("Expected absolute marker SOP path")
    sites = expected_sites(origin, step, count, tolerance)
    hou = ensure_connected(host, port)
    result = {"node_path": node_path, "frame": None, "space": "SOP-local", "tolerance": tolerance}
    try:
        frame = hou.frame()
        result["frame"] = frame
        node = hou.node(node_path)
        if not isinstance(node, hou.SopNode) or node.path() != node_path:
            return {**result, "status": "unknown", "reason": "Missing marker SOP"}
        source = node.geometryAtFrame(frame)
        if source is None or node.errors():
            return {**result, "status": "unknown", "reason": "Failed marker cook"}
        geo = source.freeze()
        size = geo.intrinsicValue("pointcount")
        if size > 10000 or size * count > 1000000:
            return {**result, "status": "unknown", "reason": "Marker comparison budget exceeded"}
        positions = tuple(geo.pointFloatAttribValues("P"))
        if len(positions) != size * 3 or hou.frame() != frame:
            return {**result, "status": "unknown", "reason": "Incomplete or stale marker data"}
    except Exception as exc:
        return {
            **result,
            "status": "unknown",
            "reason": f"Marker snapshot failed: {type(exc).__name__}",
        }
    try:
        report = check_sites(sites, positions, tolerance)
    except ValueError as exc:
        return {**result, "status": "unknown", "reason": str(exc)}
    result["positions_sha256"] = hashlib.sha256(json.dumps(positions).encode()).hexdigest()
    return {**result, **report}


def geometry_census(
    paths: list[str], attribute: str | None, host: str, port: int
) -> dict[str, Any]:
    from .adapters.census import census
    from .connection import get_connection

    if not 1 <= len(paths) <= 64 or any(not p.startswith("/") or len(p) > 512 for p in paths):
        raise ValueError("Provide 1-64 absolute SOP paths")
    if attribute is not None and (not attribute.strip() or len(attribute) > 128):
        raise ValueError("Expected a primitive attribute name")
    hou = ensure_connected(host, port)
    rows = census(hou, get_connection(), paths, attribute)
    successes = sum(row["status"] == "success" for row in rows)
    status = "success" if successes == len(paths) else "partial" if successes else "error"
    return apply_response_cap({"status": status, "nodes": rows})


def output_completeness(
    node_path: str, required: dict[str, int], attribute: str, host: str, port: int
) -> dict[str, Any]:
    if not 1 <= len(required) <= 64 or any(
        not name.strip() or len(name) > 128 or type(count) is not int or not 1 <= count <= 1000000
        for name, count in required.items()
    ):
        raise ValueError(
            "Expected 1-64 component labels with positive primitive minima up to one million"
        )
    report = geometry_census([node_path], attribute, host, port)
    result = {"node_path": node_path, "attribute": attribute, "basis": "primitive_label_counts"}
    rows = report.get("nodes", [])
    if len(rows) != 1 or report.get("nodes_truncated") or rows[0].get("status") != "success":
        reason = rows[0].get("message") if rows else None
        return {**result, "status": "unknown", "reason": reason or "Incomplete census"}
    row = rows[0]
    counts = row["counts_by_prim_attribute"][attribute]
    checks = [
        {
            "component": name,
            "minimum": minimum,
            "actual": counts.get(name, 0),
            "status": "pass" if counts.get(name, 0) >= minimum else "fail",
        }
        for name, minimum in required.items()
    ]
    # Keep missing components visible when the response cap retains only a prefix.
    checks.sort(key=lambda check: check["status"] != "fail")
    status = checks[0]["status"]
    return apply_response_cap(
        {**result, "status": status, "primitive_count": row["primitive_count"], "items": checks}
    )


async def get_geo_summary(
    node_path: str,
    max_sample_points: int,
    include_attributes: bool,
    include_groups: bool,
    summarize: bool,
    host: str,
    port: int,
    min_points: int | None = None,
    min_primitives: int | None = None,
    min_extent: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Read geometry metadata, optionally summarize it, then enforce bounds."""
    minima = {
        k: v
        for k, v in (("point_count", min_points), ("primitive_count", min_primitives))
        if v is not None
    }
    if any(type(v) is not int or v < 0 for v in minima.values()):
        return {
            "status": "error",
            "error": "invalid_input",
            "message": "Geometry minima must be nonnegative integers",
        }
    for axis, threshold in (min_extent or {}).items():
        if (
            axis not in ("x", "y", "z")
            or type(threshold) not in (int, float)
            or not 0 <= threshold < math.inf
        ):
            return {
                "status": "error",
                "error": "invalid_input",
                "message": "Use x, y or z with finite nonnegative minimum extents",
            }
    result = tools.get_geo_summary(
        node_path,
        max_sample_points,
        include_attributes,
        include_groups,
        host,
        port,
        _defer_cap=True,
    )
    # Evaluate raw evidence, never an AI summary or a missing count treated as zero.
    verdict = {}
    for key, minimum in minima.items():
        count = result.get(key)
        if (
            result.get("status") != "success"
            or result.get("cook_state") != "cooked"
            or type(count) is not int
            or count < 0
        ):
            verdict[key] = {"state": "unknown", "minimum": minimum}
        else:
            verdict[key] = {
                "state": "pass" if count >= minimum else "fail",
                "minimum": minimum,
                "actual": count,
            }
    bbox = result.get("bounding_box")
    size = bbox.get("size") if isinstance(bbox, dict) else None
    for axis, minimum in (min_extent or {}).items():
        extent = (
            size["xyz".index(axis)] if isinstance(size, (list, tuple)) and len(size) == 3 else None
        )
        key = f"extent_{axis}"
        check = {"minimum": minimum, "state": "unknown"}
        if (
            result.get("status") == "success"
            and result.get("cook_state") == "cooked"
            and type(extent) in (int, float)
            and 0 <= extent < math.inf
        ):
            check.update(state="pass" if extent >= minimum else "fail", actual=extent)
        verdict[key] = check
    health = result.get("geometry_health")
    if summarize or tools.should_summarize(result):
        result = await tools.summarize_geometry(result)
    if health is not None:
        result = {**result, "geometry_health": health}
    if verdict:
        result = {**result, "geometry_checks": verdict}
    return apply_response_cap(result)


def check_connection(host: str, port: int) -> dict[str, Any]:
    """Connect if needed and return detailed connection status."""
    try:
        if not is_connected():
            ensure_connected(host, port)
        info = get_connection_info(host, port)
        info["status"] = "connected" if info["connected"] else "disconnected"
        return info
    except Exception as e:
        return {"status": "disconnected", "host": host, "port": port, "error": str(e)}


def ping_houdini(host: str, port: int) -> dict[str, Any]:
    """Report whether Houdini's RPC port is reachable without changing state."""
    reachable = ping(host, port)
    return {
        "status": "success" if reachable else "error",
        "reachable": reachable,
        "host": host,
        "port": port,
    }


def manage_cache(action: str, host: str, port: int) -> dict[str, Any]:
    """Inspect, invalidate, or warm Houdini metadata caches."""
    if action == "stats":
        return {"status": "success", "action": "stats", "caches": tools.get_cache_stats()}

    if action == "invalidate":
        tools.invalidate_all_caches()
        return {
            "status": "success",
            "action": "invalidate",
            "message": "All caches invalidated. Data will be refreshed on next access.",
        }

    if action == "warmup":
        start = time.time()
        try:
            hou = ensure_connected(host, port)
            tools.node_type_cache.get_all_types(hou, host, port)
            if tools.node_type_cache.is_stale():
                error = tools.node_type_cache.last_refresh_error
                return {
                    "status": "error",
                    "action": "warmup",
                    "message": (
                        f"Node type refresh failed ({error}); serving the previously cached table"
                    ),
                    "stale": True,
                    "caches": tools.get_cache_stats(),
                }
            return {
                "status": "success",
                "action": "warmup",
                "message": "Caches warmed up successfully",
                "warmup_time_ms": round((time.time() - start) * 1000, 1),
                "caches": tools.get_cache_stats(),
            }
        except Exception as e:
            return {
                "status": "error",
                "action": "warmup",
                "message": f"Failed to warm up caches: {e}",
            }

    return {
        "status": "error",
        "action": action,
        "message": f"Unknown action: {action}. Valid actions: stats, invalidate, warmup",
    }


def render_camera(
    camera_path: str,
    frame: int,
    resolution: list[int],
    host: str,
    port: int,
    *,
    backfacecull: bool = True,
) -> tuple[dict[str, Any], bytes]:
    """Return verified camera evidence, without encoding it for a particular transport."""
    import hashlib

    from .adapters.camera import capture_camera
    from .connection import get_connection
    from .core.camera import validate_capture, validate_png

    validate_capture(camera_path, frame, resolution)
    if not isinstance(backfacecull, bool):
        raise ValueError("backfacecull must be a boolean")
    hou = ensure_connected(host, port)
    conn = get_connection()
    if conn is None:
        raise RuntimeError("Houdini disconnected")
    data = capture_camera(hou, conn.modules, camera_path, frame, resolution, backfacecull)
    validate_png(data, resolution)
    return {
        "camera_path": camera_path,
        "frame": frame,
        "resolution": resolution,
        "renderer": "opengl",
        "backfacecull": backfacecull,
        "format": "png",
        "sha256": hashlib.sha256(data).hexdigest(),
    }, data


def inspect_visual(
    camera_paths: list[str], frame: int, resolution: list[int], host: str, port: int
):
    from .core.camera import validate_capture

    if not 2 <= len(camera_paths) <= 4 or len(set(camera_paths)) != len(camera_paths):
        raise ValueError("Expected 2-4 distinct OBJ camera paths")
    for path in camera_paths:
        validate_capture(path, frame, resolution)
    if resolution[0] * resolution[1] * len(camera_paths) * 2 > 4_000_000:
        raise ValueError("Paired review exceeds four million pixels")

    hou = ensure_connected(host, port)
    scene = hou.hipFile.path()
    captures = []
    remaining = 12_000_000
    for path in camera_paths:
        for cull in (True, False):
            if ensure_connected(host, port) is not hou or hou.hipFile.path() != scene:
                raise RuntimeError("Session or HIP changed during visual review")
            metadata, data = render_camera(path, frame, resolution, host, port, backfacecull=cull)
            remaining -= len(data)
            if remaining < 0:
                raise ValueError("Paired PNGs exceed twelve million bytes")
            captures.append((metadata, data))
    if ensure_connected(host, port) is not hou or hou.hipFile.path() != scene:
        raise RuntimeError("Session or HIP changed during visual review")
    return captures


def prepare_line_patch(
    node_path: str, param_name: str, edits: list[dict[str, str]], host: str, port: int
):
    from .core.line_patch import patch_lines_counted

    hou = ensure_connected(host, port)
    node = hou.node(node_path)
    if node is None or not node_path.startswith("/") or node.path() != node_path:
        raise ValueError("Expected an existing absolute node path")
    parm = node.parm(param_name)
    if (
        parm is None
        or parm.name() != param_name
        or parm.parmTemplate().type() != hou.parmTemplateType.String
    ):
        raise ValueError("Expected a string parameter")
    if parm.keyframes() or parm.isLocked() or not hou.undos.areEnabled():
        raise ValueError("Expected an editable static parameter with undo enabled")
    original = parm.unexpandedString()
    patched, matched = patch_lines_counted(original, edits)

    def apply_patch():
        if (
            ensure_connected(host, port) is not hou
            or node.path() != node_path
            or parm.keyframes()
            or parm.isLocked()
            or not hou.undos.areEnabled()
            or parm.unexpandedString() != original
        ):
            return {
                "status": "error",
                "outcome": "not_applied",
                "message": "Parameter or session changed before patch",
            }
        parm.set(patched, follow_parm_reference=False)
        if parm.unexpandedString() != patched:
            return {"status": "error", "message": "Patch readback mismatch"}
        return {
            "status": "success",
            "node_path": node_path,
            "param_name": param_name,
            "matched_lines": matched,
            "edits": len(edits),
        }

    return apply_patch
