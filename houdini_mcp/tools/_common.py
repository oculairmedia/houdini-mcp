"""Houdini/MCP adapter utilities used by tool modules.

Pure policy lives in :mod:`houdini_mcp.core`. This module keeps compatibility
re-exports while owning connection error translation and ``hou`` serialization.
"""

import errno
import logging
import socket
from typing import Any

from ..adapters.hou_serialization import (
    _flatten_parm_templates,
    _json_safe_hou_value,
    _node_to_dict,
    _serialize_scene_state,
)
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
    "is_connection_error",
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
    2. Transport failures (is_connection_error) - Calls _handle_connection_error for graceful recovery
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
            except Exception as e:
                if is_connection_error(e):
                    return _handle_connection_error(e, operation_name)
                logger.error(f"Error during {operation_name}: {e}")
                return {
                    "status": "error",
                    "message": str(e),
                    "traceback": traceback.format_exc(),
                }

        wrapper._houdini_guarded = True  # type: ignore[attr-defined]
        return wrapper

    return decorator


# errno values that mean the network path to Houdini failed (as opposed to a local
# filesystem or permission problem, which also surfaces as OSError).
_NETWORK_ERRNOS = frozenset(
    {
        errno.ENETUNREACH,
        errno.EHOSTUNREACH,
        errno.ENETDOWN,
        errno.EHOSTDOWN,
        errno.ECONNREFUSED,
        errno.ETIMEDOUT,
        errno.ENOTCONN,
        errno.ESHUTDOWN,
        errno.ECONNRESET,
        errno.ECONNABORTED,
        errno.EPIPE,
    }
)

# Exception types that always indicate a broken/timed-out connection.
# NOTE: classification must go through is_connection_error(), because errno-based
# network OSErrors (e.g. ENETUNREACH) are not expressible as a tuple of types; bare
# OSError is deliberately excluded so local FileNotFoundError/PermissionError are
# not mistaken for connection loss.
CONNECTION_ERRORS = (
    EOFError,  # Connection closed unexpectedly
    ConnectionError,  # BrokenPipe/Reset/Refused/Aborted
    TimeoutError,  # Operation timed out
    socket.gaierror,  # Houdini host name could not be resolved
)


def is_connection_error(exc: BaseException) -> bool:
    """Return True if ``exc`` indicates loss of the Houdini connection.

    Other OSErrors (FileNotFoundError, PermissionError, IsADirectoryError, generic
    OSError without a network errno) are local problems and return False.
    """
    if isinstance(exc, (*CONNECTION_ERRORS, socket.timeout)):
        return True
    return isinstance(exc, OSError) and exc.errno in _NETWORK_ERRNOS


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
