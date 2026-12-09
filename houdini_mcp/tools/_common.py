"""Houdini/MCP adapter utilities used by tool modules.

Pure policy lives in :mod:`houdini_mcp.core`. This module keeps compatibility
re-exports while owning connection error translation and ``hou`` serialization.
"""

import logging
from typing import Any

from ..connection import (
    DEFAULT_OPERATION_TIMEOUT,
    HoudiniConnectionError,
    disconnect,
    ensure_connected,
    get_connection,
    is_connected,
    quick_health_check,
    safe_execute,
)
from ..core.code_policy import (
    DANGEROUS_PATTERNS,
    HEAVY_GEOMETRY_PATTERNS,
    MUTATION_PATTERNS,
    _detect_dangerous_code,
    _detect_heavy_geometry_code,
    _detect_import_hou,
    _detect_mutation_code,
)
from ..core.responses import (
    DEFAULT_RESPONSE_CAP_BYTES,
    RESPONSE_SIZE_LARGE_THRESHOLD,
    RESPONSE_SIZE_WARNING_THRESHOLD,
    _add_response_metadata,
    _estimate_response_size,
    _truncate_output,
    apply_response_cap,
    paginate_list,
)
from ..core.scene_diff import _get_scene_diff
from ..core.validation import non_finite_argument

# Re-export connection utilities for convenience
__all__ = [
    # Connection utilities
    "ensure_connected",
    "is_connected",
    "get_connection",
    "HoudiniConnectionError",
    "disconnect",
    "safe_execute",
    "quick_health_check",
    "DEFAULT_OPERATION_TIMEOUT",
    # Error handling
    "CONNECTION_ERRORS",
    "_handle_connection_error",
    "handle_connection_errors",  # Decorator for consistent error handling
    # Code safety
    "DANGEROUS_PATTERNS",
    "HEAVY_GEOMETRY_PATTERNS",
    "MUTATION_PATTERNS",
    "_detect_dangerous_code",
    "_detect_heavy_geometry_code",
    "_detect_import_hou",
    "_detect_mutation_code",
    # Output utilities
    "_truncate_output",
    # Response size utilities
    "RESPONSE_SIZE_WARNING_THRESHOLD",
    "RESPONSE_SIZE_LARGE_THRESHOLD",
    "_estimate_response_size",
    "_add_response_metadata",
    # Response pagination and bounds (HDMCP-52 / houdini-mcp-2t6)
    "paginate_list",
    "apply_response_cap",
    "DEFAULT_RESPONSE_CAP_BYTES",
    # Serialization utilities
    "_json_safe_hou_value",
    "_node_to_dict",
    "_serialize_scene_state",
    "_get_scene_diff",
    "_flatten_parm_templates",
    # Parallel execution utilities
    "SEMAPHORE_LIMIT",
    "semaphore_gather",
    "batch_items",
    "run_in_executor",
    # Exceptions
    "ExecutionTimeoutError",
    # Logging
    "logger",
    # Validation helpers
    "validate_resolution",
]

logger = logging.getLogger("houdini_mcp.tools")


# =============================================================================
# Error Handling Decorator
# =============================================================================

import functools
import traceback
from collections.abc import Callable


def handle_connection_errors(operation_name: str) -> Callable:
    """
    Decorator that wraps tool functions with consistent error handling.

    Handles the three-tier error pattern:
    1. HoudiniConnectionError - Returns simple error response
    2. CONNECTION_ERRORS - Calls _handle_connection_error for graceful recovery
    3. Generic Exception - Logs and returns error with traceback

    Args:
        operation_name: Name of the operation (used in error messages)

    Returns:
        Decorated function with error handling

    Example:
        @handle_connection_errors("get_scene_info")
        def get_scene_info(host: str = "localhost", port: int = 18811) -> Dict[str, Any]:
            hou = ensure_connected(host, port)
            # ... actual logic without try/except boilerplate
            return {"status": "success", ...}
    """

    def decorator(func: Callable) -> Callable:
        @functools.wraps(func)
        def wrapper(*args, **kwargs) -> dict[str, Any]:
            bad = non_finite_argument(func, args, kwargs)
            if bad is not None:
                return {
                    "status": "error",
                    "error": "invalid_input",
                    "message": (
                        f"{bad} must be a finite number; NaN and Infinity are refused "
                        "before they reach Houdini"
                    ),
                    "parameter": bad,
                }
            try:
                return func(*args, **kwargs)
            except HoudiniConnectionError as e:
                return {"status": "error", "message": str(e)}
            except CONNECTION_ERRORS as e:
                return _handle_connection_error(e, operation_name)
            except Exception as e:
                logger.error(f"Error during {operation_name}: {e}")
                return {
                    "status": "error",
                    "message": str(e),
                    "traceback": traceback.format_exc(),
                }

        wrapper._houdini_guarded = True  # type: ignore[attr-defined]
        return wrapper

    return decorator


# RPyC and connection-related exceptions that indicate broken/timed-out connections
# These should return graceful error responses, not crash the MCP server
CONNECTION_ERRORS = (
    EOFError,  # Connection closed unexpectedly
    BrokenPipeError,  # Pipe broken
    ConnectionResetError,  # Connection reset by peer
    ConnectionRefusedError,  # Connection refused
    ConnectionAbortedError,  # Connection aborted
    TimeoutError,  # Operation timed out
    OSError,  # Various OS-level connection errors
)


def _handle_connection_error(e: Exception, operation: str) -> dict[str, Any]:
    """
    Handle connection-related errors gracefully.

    Cleans up the broken connection and returns a proper error response.

    Args:
        e: The exception that occurred
        operation: Name of the operation that failed

    Returns:
        Error response dict
    """
    error_type = type(e).__name__
    error_msg = str(e)

    # Clean up the broken connection so next call can reconnect
    try:
        disconnect()
    except Exception:
        pass

    logger.error(f"Connection error during {operation}: {error_type}: {error_msg}")

    # Provide helpful messages based on error type
    if isinstance(e, TimeoutError):
        message = (
            f"Operation '{operation}' timed out. Houdini may be busy with a heavy computation. "
            "The connection has been reset - subsequent calls will reconnect automatically."
        )
    elif isinstance(e, EOFError):
        message = (
            f"Connection to Houdini closed unexpectedly during '{operation}'. "
            "Houdini may have crashed or the RPC server stopped. "
            "The connection has been reset - subsequent calls will attempt to reconnect."
        )
    elif isinstance(e, (BrokenPipeError, ConnectionResetError)):
        message = (
            f"Connection to Houdini was lost during '{operation}'. "
            "The connection has been reset - subsequent calls will reconnect automatically."
        )
    else:
        message = (
            f"Connection error during '{operation}': {error_type}: {error_msg}. "
            "The connection has been reset - subsequent calls will reconnect automatically."
        )

    return {
        "status": "error",
        "error_type": "connection_error",
        "exception": error_type,
        "message": message,
        "operation": operation,
        "recoverable": True,
    }


# =============================================================================
# Validation Helpers
# =============================================================================


def validate_resolution(
    resolution: list[int],
    min_size: int = 64,
    max_size: int = 4096,
) -> dict[str, Any] | None:
    """
    Validate render resolution dimensions.

    Returns an error dict if validation fails, None if valid.

    Args:
        resolution: [width, height] in pixels
        min_size: Minimum dimension size (default: 64)
        max_size: Maximum dimension size (default: 4096)

    Returns:
        None if valid, error dict if invalid

    Example:
        if error := validate_resolution(resolution):
            return error
        # Continue with valid resolution...
    """
    width, height = resolution[0], resolution[1]
    if width < min_size or height < min_size:
        return {"status": "error", "message": f"Resolution must be at least {min_size}x{min_size}"}
    if width > max_size or height > max_size:
        return {"status": "error", "message": f"Resolution cannot exceed {max_size}x{max_size}"}
    return None


def _json_safe_hou_value(
    hou: Any, value: Any, *, max_depth: int = 10, _seen: set[int] | None = None
) -> Any:
    """Convert Houdini (hou) values into JSON-serializable structures."""
    if max_depth <= 0:
        return str(value)

    if _seen is None:
        _seen = set()

    # Prevent infinite recursion
    try:
        value_id = id(value)
        if value_id in _seen:
            return "<recursion>"
        _seen.add(value_id)
    except Exception:
        pass

    if value is None or isinstance(value, (bool, int, float, str)):
        return value

    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except Exception:
            return value.decode("utf-8", errors="replace")

    if isinstance(value, (list, tuple, set)):
        return [_json_safe_hou_value(hou, v, max_depth=max_depth - 1, _seen=_seen) for v in value]

    if isinstance(value, dict):
        return {
            str(k): _json_safe_hou_value(hou, v, max_depth=max_depth - 1, _seen=_seen)
            for k, v in value.items()
        }

    # Common hou objects (Node, Parm, etc.)
    path_attr = getattr(value, "path", None)
    if callable(path_attr):
        try:
            path = path_attr()
            if isinstance(path, str):
                return path
        except Exception:
            pass

    # Ramp parameters are a common source of non-serializable values.
    try:
        if hasattr(hou, "Ramp") and isinstance(value, hou.Ramp):
            try:
                basis = list(value.basis())
            except Exception:
                basis = []

            try:
                keys = list(value.keys())
            except Exception:
                keys = []

            try:
                values = list(value.values())
            except Exception:
                values = []

            return {
                "type": "hou.Ramp",
                "basis": [
                    _json_safe_hou_value(hou, b, max_depth=max_depth - 1, _seen=_seen)
                    for b in basis
                ],
                "keys": [
                    _json_safe_hou_value(hou, k, max_depth=max_depth - 1, _seen=_seen) for k in keys
                ],
                "values": [
                    _json_safe_hou_value(hou, v, max_depth=max_depth - 1, _seen=_seen)
                    for v in values
                ],
            }
    except Exception:
        pass

    try:
        module_name = type(value).__module__
        type_name = type(value).__name__

        if module_name.startswith("hou"):
            if type_name in {"Vector2", "Vector3", "Vector4", "Color"}:
                try:
                    return [float(x) for x in value]
                except Exception:
                    pass

            if type_name == "EnumValue":
                try:
                    name = value.name()
                    if isinstance(name, str):
                        return name
                except Exception:
                    pass
    except Exception:
        pass

    # Fallback: represent as string instead of throwing
    try:
        return str(value)
    except Exception:
        return "<unserializable>"


class ExecutionTimeoutError(Exception):
    """Raised when code execution exceeds the timeout."""

    pass


def _node_to_dict(
    node: Any, include_params: bool = True, max_params: int = 100, hou: Any = None
) -> dict[str, Any]:
    """
    Serialize a node to a dictionary.

    Args:
        node: Houdini node object
        include_params: Whether to include parameter values
        max_params: Maximum number of parameters to include
        hou: The hou module (optional, for value conversion)

    Returns:
        Dict representation of the node
    """
    result: dict[str, Any] = {
        "path": node.path(),
        "type": node.type().name(),
        "name": node.name(),
    }

    if hou is None:
        hou = type("_HouSentinel", (), {})()

    if include_params:
        params: dict[str, Any] = {}
        for i, parm in enumerate(node.parms()):
            if i >= max_params:
                break
            try:
                params[parm.name()] = _json_safe_hou_value(hou, parm.eval())
            except Exception:
                params[parm.name()] = "<unevaluable>"
        result["parameters"] = params

    # Recursively serialize children
    result["children"] = [
        _node_to_dict(
            child, include_params=False, hou=hou
        )  # Don't include params for children to reduce size
        for child in node.children()
    ]

    return result


def _serialize_scene_state(hou: Any, root_path: str = "/obj") -> list[dict[str, Any]]:
    """
    Serialize the scene state for comparison.

    Uses hscript commands for fast path enumeration (800x faster than
    per-node RPC calls), falling back to the slow method for mocks.

    Args:
        hou: The hou module
        root_path: Root node path to serialize from

    Returns:
        List of node dictionaries with path, type, name, children
    """
    # Try fast hscript-based approach first (works with real Houdini)
    try:
        if hasattr(hou, "hscript"):
            return _serialize_scene_state_fast(hou, root_path)
    except Exception as e:
        logger.debug(f"Fast serialization failed, using fallback: {e}")

    # Fallback for mocks or if hscript fails
    obj = hou.node(root_path)
    if obj is None:
        return []
    return [_node_to_dict(child, hou=hou) for child in obj.children()]


def _serialize_scene_state_fast(hou: Any, root_path: str = "/obj") -> list[dict[str, Any]]:
    """
    Fast scene serialization using hscript commands.

    This avoids per-node RPC calls by using hscript to get all paths
    and types in bulk operations. ~800x faster than per-node RPC.

    Args:
        hou: The hou module (must have hscript method)
        root_path: Root node path to serialize from

    Returns:
        List of node dictionaries with path, name, type, children
    """
    # Use the dedicated hscript module for fast operations
    from .hscript import HscriptBatch

    batch = HscriptBatch(hou)
    return batch.get_scene_tree(root_path)


def _flatten_parm_templates(hou: Any, parm_templates: list[Any], max_depth: int = 20) -> list[Any]:
    """
    Flatten nested parameter templates into a single list.

    Args:
        hou: The hou module
        parm_templates: List of parameter templates to flatten
        max_depth: Maximum recursion depth

    Returns:
        Flattened list of parameter templates
    """
    flattened: list[Any] = []

    def walk(templates: list[Any], depth: int) -> None:
        if depth > max_depth:
            return

        for template in templates:
            try:
                template_type = template.type()
            except Exception:
                template_type = None

            is_folder_like = False
            try:
                is_folder_like = template_type in (
                    hou.parmTemplateType.Folder,
                    hou.parmTemplateType.FolderSet,
                )
            except Exception:
                is_folder_like = False

            is_multiparm = False
            try:
                is_multiparm = template_type in (
                    hou.parmTemplateType.MultiParmBlock,
                    hou.parmTemplateType.MultiParm,
                )
            except Exception:
                is_multiparm = False

            flattened.append(template)

            if (is_folder_like or is_multiparm) and hasattr(template, "parmTemplates"):
                try:
                    child_templates = list(template.parmTemplates())
                except Exception:
                    child_templates = []
                walk(child_templates, depth + 1)

    walk(parm_templates, 0)

    # De-dup while preserving order (folders can appear in multiple lists)
    seen_ids: set[int] = set()
    unique: list[Any] = []
    for template in flattened:
        template_id = id(template)
        if template_id in seen_ids:
            continue
        seen_ids.add(template_id)
        unique.append(template)

    return unique


# =============================================================================
# Parallel Execution Utilities
# =============================================================================

import asyncio
import os
from collections.abc import Coroutine
from typing import TypeVar

T = TypeVar("T")

# Default semaphore limit for bounded parallel execution
# Can be overridden via environment variable
SEMAPHORE_LIMIT = int(os.getenv("HOUDINI_MCP_SEMAPHORE_LIMIT", "10"))


async def semaphore_gather(
    *coroutines: Coroutine[Any, Any, T],
    max_concurrent: int | None = None,
    return_exceptions: bool = False,
) -> list[Any]:
    """
    Execute coroutines with bounded concurrency using a semaphore.

    Prevents overwhelming Houdini with too many concurrent operations.
    This is critical for batch operations like creating many nodes or
    setting many parameters simultaneously.

    Args:
        *coroutines: Variable number of coroutines to execute
        max_concurrent: Maximum concurrent executions (default: SEMAPHORE_LIMIT)
        return_exceptions: If True, exceptions are returned instead of raised

    Returns:
        List of results in the same order as input coroutines

    Example:
        # Create 100 nodes with max 10 concurrent operations
        results = await semaphore_gather(
            *[create_node_async(f"node_{i}") for i in range(100)],
            max_concurrent=10
        )
    """
    limit = max_concurrent or SEMAPHORE_LIMIT
    semaphore = asyncio.Semaphore(limit)

    async def _bounded_execute(coro: Coroutine[Any, Any, T]) -> T:
        async with semaphore:
            return await coro

    results = await asyncio.gather(
        *(_bounded_execute(c) for c in coroutines), return_exceptions=return_exceptions
    )
    return list(results)


def batch_items(items: list[Any], batch_size: int) -> list[list[Any]]:
    """
    Split a list into batches of specified size.

    Useful for breaking up large operations into manageable chunks
    that can be processed sequentially or in parallel.

    Args:
        items: List of items to batch
        batch_size: Maximum size of each batch

    Returns:
        List of batches (each batch is a list)

    Example:
        nodes = ["node1", "node2", "node3", "node4", "node5"]
        batches = batch_items(nodes, 2)
        # Returns: [["node1", "node2"], ["node3", "node4"], ["node5"]]
    """
    return [items[i : i + batch_size] for i in range(0, len(items), batch_size)]


async def run_in_executor(func: Any, *args: Any, **kwargs: Any) -> Any:
    """
    Run a synchronous function in a thread pool executor.

    Useful for wrapping blocking Houdini RPC calls in async context.

    Args:
        func: Synchronous function to execute
        *args: Positional arguments for the function
        **kwargs: Keyword arguments for the function

    Returns:
        Result of the function

    Example:
        result = await run_in_executor(sync_houdini_operation, param1, param2)
    """
    import functools

    loop = asyncio.get_event_loop()
    partial_func = functools.partial(func, *args, **kwargs)
    return await loop.run_in_executor(None, partial_func)
