"""Scene management tools for Houdini MCP.

This module provides tools for managing Houdini scenes:
- get_scene_info: Get current scene information
- save_scene: Save the current scene
- load_scene: Load a scene file
- new_scene: Create a new empty scene
- serialize_scene: Serialize scene structure for diffs/comparisons
"""

import logging
import os
import time
import traceback
import uuid
from pathlib import Path
from typing import Any

from ._common import (
    _handle_connection_error,
    _json_safe_hou_value,
    ensure_connected,
    handle_connection_errors,
    is_connection_error,
)
from .cache import invalidate_all_caches

logger = logging.getLogger("houdini_mcp.tools.scene")


@handle_connection_errors("get_scene_info")
def get_scene_info(host: str = "localhost", port: int = 18811) -> dict[str, Any]:
    """
    Get current Houdini scene information.

    Returns:
        Dict with scene information including file path, nodes, and Houdini version.
    """
    hou = ensure_connected(host, port)

    hip_file = hou.hipFile.path()
    obj_node = hou.node("/obj")

    nodes: list[dict[str, Any]] = []
    if obj_node:
        for child in obj_node.children():
            nodes.append({"path": child.path(), "type": child.type().name(), "name": child.name()})

    return {
        "status": "success",
        "hip_file": hip_file if hip_file else "untitled.hip",
        "houdini_version": hou.applicationVersionString(),
        "node_count": len(nodes),
        "nodes": nodes,
    }


@handle_connection_errors("save_scene")
def save_scene(
    file_path: str | None = None, host: str = "localhost", port: int = 18811
) -> dict[str, Any]:
    """
    Save the current Houdini scene.

    Args:
        file_path: Optional path to save to. If None, saves to current file.

    Returns:
        Dict with result.
    """
    hou = ensure_connected(host, port)

    if file_path:
        hou.hipFile.save(file_path)
        saved_path = file_path
    else:
        hou.hipFile.save()
        saved_path = hou.hipFile.path()

    return {"status": "success", "message": "Scene saved", "file_path": saved_path}


class BackupConnectionError(Exception):
    """The connection was lost while backing up or restoring the session name.

    Raised by ``_backup_if_unsaved`` so the caller can reset the link through the
    standard connection-error response instead of treating it as a plain abort.

    Attributes:
        original: The connection exception to report.
        backup_path: The backup path chosen, or ``None`` if none was chosen yet.
        session_path: The session's original path.
        restore_error: A connection exception from the name restore, if any.
        backup_written: ``True`` when the backup file was saved successfully.
        save_error: ``str`` of the save exception when the backup save failed
            (even if the reported ``original`` is the restore's connection error),
            otherwise ``None``.
    """

    def __init__(
        self,
        original: Exception,
        backup_path: str | None,
        session_path: Any,
        restore_error: Exception | None,
        backup_written: bool = False,
        save_error: str | None = None,
    ) -> None:
        super().__init__(str(original))
        self.original = original
        self.backup_path = backup_path
        self.session_path = session_path
        self.restore_error = restore_error
        self.backup_written = backup_written
        self.save_error = save_error


def _restore_session_name(hou: Any, session_path: Any) -> str | None:
    """Point the session back at ``session_path`` after a backup save.

    Saving to a new path acts like Save As, so a later ``save_scene()`` would
    otherwise write over the backup file. Returns an error message when the
    restore fails, or ``None`` on success or when there is no name to restore.
    A lost connection is re-raised so the caller can reset the link.
    """
    if not isinstance(session_path, str) or not session_path:
        return None
    try:
        hou.hipFile.setName(session_path)
    except Exception as e:  # noqa: BLE001 - reported to the caller
        if is_connection_error(e):
            raise
        return f"could not restore session name {session_path!r}: {e}"
    return None


def _connection_error_response(bce: BackupConnectionError, operation: str) -> dict[str, Any]:
    """Build the standard connection-error response for a ``BackupConnectionError``."""
    result = _handle_connection_error(bce.original, operation)
    if bce.backup_written:
        result["backup"] = bce.backup_path
    if bce.backup_path:
        result["attempted_backup_path"] = bce.backup_path
    if bce.session_path is not None:
        result["session_path"] = bce.session_path
    return result


def _backup_if_unsaved(hou: Any, reason: str) -> dict[str, Any] | None:
    """Write a backup of the open scene before it is replaced or cleared.

    Outcomes:

    * ``{}`` - the scene had no unsaved changes; nothing to back up.
    * ``{"backup": path}`` - a backup was written and the session name restored.
    * ``{"error": message, "backup": path}`` - the backup was written but the
      session name could not be restored, so the session now points at the
      backup; the caller must abort (the message names the original and backup
      paths).
    * ``{"error": message}`` (no ``"backup"`` key) - nothing was written and
      the caller must abort. Either the backup save failed *and* the session name
      could not be restored (the message names both failures and the path the
      session may now point at), or the host could not say whether there are
      unsaved changes (e.g. an RPyC timeout), so the scene must not be replaced.
    * ``None`` - a backup was needed but could not be written; the caller must
      abort. The session name restore succeeded.

    Raises ``BackupConnectionError`` when the save or the session-name restore
    loses the connection (the restore is still attempted after a failed save).

    Only a hipFile that has no ``hasUnsavedChanges`` method at all is treated as
    having nothing to save, so older hosts keep working.

    Deliberately not decorated with the tool error handler: that would turn a
    failure into a response dict, which callers would mistake for success.
    """
    try:
        check = getattr(hou.hipFile, "hasUnsavedChanges", None)
        if not callable(check):
            # Older host without the method: nothing we can detect or back up.
            logger.debug("hasUnsavedChanges unavailable; skipping backup")
            return {}
        has_unsaved = bool(check())
    except Exception as e:  # noqa: BLE001 - reported to the caller
        if is_connection_error(e):
            raise
        logger.error(f"Could not check for unsaved changes before {reason}: {e}")
        return {
            "error": (
                f"Could not determine whether the open scene has unsaved changes ({e}); "
                f"aborted before {reason} to avoid replacing unsaved work."
            )
        }

    if not has_unsaved:
        return {}

    session_path: Any = None
    backup_path: str | None = None
    try:
        session_path = hou.hipFile.path()
        current = session_path or "untitled"
        stem = current.rsplit("/", 1)[-1].rsplit("\\", 1)[-1] or "untitled"
        if stem.lower().endswith((".hip", ".hiplc", ".hipnc")):
            stem = stem.rsplit(".", 1)[0]
        backup_dir = os.getenv("HOUDINI_MCP_BACKUP_DIR", "").strip()
        stamp = time.strftime("%Y%m%d-%H%M%S")
        suffix = uuid.uuid4().hex[:8]
        # No mkdir here: this process may not be the Houdini host, and
        # hipFile.save creates the directory (or raises) on the Houdini side.
        if backup_dir:
            target_dir = Path(backup_dir).expanduser()
            backup_path = str(target_dir / f"{stem}.pre-{reason}-{stamp}-{suffix}.hip")
        else:
            backup_path = f"{current}.pre-{reason}-{stamp}-{suffix}.hip"

        hou.hipFile.save(backup_path)
    except Exception as e:
        logger.error(f"Backup before {reason} failed: {e}")
        # Save As may have renamed the session before the save failed. A
        # connection loss from the restore must not mask the original error.
        restore_conn_exc: Exception | None = None
        restore_error = None
        try:
            restore_error = _restore_session_name(hou, session_path)
        except Exception as restore_exc:  # noqa: BLE001 - classified below
            if not is_connection_error(restore_exc):
                raise
            restore_conn_exc = restore_exc
        if is_connection_error(e) or restore_conn_exc is not None:
            original = e if is_connection_error(e) else restore_conn_exc
            assert original is not None
            raise BackupConnectionError(
                original, backup_path, session_path, restore_conn_exc, save_error=str(e)
            ) from e
        if restore_error:
            logger.error(f"Also {restore_error} after the failed backup")
            if backup_path:
                message = (
                    f"Backup to {backup_path} failed ({e}) and {restore_error}; the session "
                    f"may now point at {backup_path} instead of {session_path}. "
                    f"Aborted before {reason}."
                )
            else:
                message = (
                    f"Backup failed before a path was chosen ({e}) and {restore_error}; "
                    f"the session name may no longer be {session_path}. "
                    f"Aborted before {reason}."
                )
            return {"error": message}
        return None

    try:
        restore_error = _restore_session_name(hou, session_path)
    except Exception as e:  # noqa: BLE001 - only connection errors are re-raised
        raise BackupConnectionError(e, backup_path, session_path, None, backup_written=True) from e
    if restore_error:
        logger.error(f"Backup before {reason} written to {backup_path} but {restore_error}")
        return {
            "backup": backup_path,
            "error": (
                f"Backup written to {backup_path}, but {restore_error}; the session "
                f"may now point at the backup instead of {session_path}. "
                f"Aborted before {reason}."
            ),
        }

    logger.info(f"Backed up unsaved scene to {backup_path} before {reason}")
    return {"backup": backup_path}


@handle_connection_errors("load_scene")
def load_scene(file_path: str, host: str = "localhost", port: int = 18811) -> dict[str, Any]:
    """
    Load a Houdini scene file.

    If the open scene has unsaved changes it is backed up first and the backup
    path is returned; a failed backup aborts the load so no work is lost.
    Warnings Houdini raises while loading are returned rather than dropped.

    Args:
        file_path: Path to the .hip file to load

    Returns:
        Dict with result.
    """
    hou = ensure_connected(host, port)

    try:
        backup = _backup_if_unsaved(hou, "load")
    except BackupConnectionError as bce:
        result = _connection_error_response(bce, "load_scene")
        if bce.save_error is not None:
            result["save_error"] = bce.save_error
        return result
    if backup is None:
        return {
            "status": "error",
            "message": "Open scene has unsaved changes and the backup failed; load aborted.",
            "file_path": file_path,
        }
    if "error" in backup:
        error_result: dict[str, Any] = {
            "status": "error",
            "message": backup["error"],
            "file_path": file_path,
        }
        if backup.get("backup"):
            error_result["backup"] = backup["backup"]
        return error_result

    # Houdini raises LoadWarning (it does not return a list) when a load
    # completes with warnings. Match by class name: over RPyC the class is not
    # reliably importable as an attribute.
    load_warnings: list[str] = []
    try:
        hou.hipFile.load(file_path)
    except Exception as e:
        name = type(e).__name__
        # Over RPyC an unknown remote exception is rebuilt as a generic class
        # named "hou.LoadWarning", with the remote traceback appended to str(e).
        if name == "LoadWarning" or name.endswith(".LoadWarning"):
            load_warnings = [str(e).split("\n\n========= Remote Traceback", 1)[0].strip()]
        elif is_connection_error(e):
            result = _handle_connection_error(e, "load_scene")
            result.update(backup)
            return result
        else:
            # Keep the backup path: the user's unsaved work is only there now.
            prefix = (
                "Load failed after backing up unsaved work"
                if backup.get("backup")
                else "Load failed"
            )
            return {
                "status": "error",
                "message": f"{prefix}: {e}",
                "file_path": file_path,
                "traceback": traceback.format_exc(),
                **backup,
            }

    # Invalidate caches since scene context changed
    invalidate_all_caches()

    result: dict[str, Any] = {
        "status": "success",
        "message": "Scene loaded",
        "file_path": file_path,
        **backup,
    }
    if load_warnings:
        result["warnings"] = load_warnings
    return result


@handle_connection_errors("new_scene")
def new_scene(host: str = "localhost", port: int = 18811) -> dict[str, Any]:
    """
    Create a new empty Houdini scene.

    Returns:
        Dict with result.
    """
    hou = ensure_connected(host, port)

    try:
        backup = _backup_if_unsaved(hou, "clear")
    except BackupConnectionError as bce:
        result = _connection_error_response(bce, "new_scene")
        if bce.save_error is not None:
            result["save_error"] = bce.save_error
        return result
    if backup is None:
        return {
            "status": "error",
            "message": "Open scene has unsaved changes and the backup failed; new scene aborted.",
        }
    if "error" in backup:
        error_result: dict[str, Any] = {"status": "error", "message": backup["error"]}
        if backup.get("backup"):
            error_result["backup"] = backup["backup"]
        return error_result

    try:
        hou.hipFile.clear()
    except Exception as e:
        if is_connection_error(e):
            result = _handle_connection_error(e, "new_scene")
            result.update(backup)
            return result
        # Keep the backup path: the user's unsaved work is only there now.
        prefix = (
            "New scene failed after backing up unsaved work"
            if backup.get("backup")
            else "New scene failed"
        )
        return {
            "status": "error",
            "message": f"{prefix}: {e}",
            "traceback": traceback.format_exc(),
            **backup,
        }

    # Invalidate caches since scene context changed
    invalidate_all_caches()

    return {"status": "success", "message": "New scene created", **backup}


@handle_connection_errors("serialize_scene")
def serialize_scene(
    root_path: str = "/obj",
    include_params: bool = False,
    max_depth: int = 10,
    host: str = "localhost",
    port: int = 18811,
) -> dict[str, Any]:
    """
    Serialize the scene structure to a dictionary (useful for diffs/comparisons).

    This is an enhanced version ported from the OpenWebUI pipeline.

    Args:
        root_path: Root node path to serialize from
        include_params: Whether to include parameter values (can be verbose)
        max_depth: Maximum recursion depth

    Returns:
        Dict with serialized scene structure.
    """
    hou = ensure_connected(host, port)

    def node_to_dict_recursive(node: Any, depth: int = 0) -> dict[str, Any]:
        if depth > max_depth:
            return {"path": node.path(), "truncated": True}

        result: dict[str, Any] = {
            "path": node.path(),
            "type": node.type().name(),
            "name": node.name(),
        }

        if include_params:
            params: dict[str, Any] = {}
            for parm in node.parms():
                try:
                    params[parm.name()] = _json_safe_hou_value(hou, parm.eval())
                except Exception:
                    params[parm.name()] = "<unevaluable>"
            result["parameters"] = params

        result["children"] = [node_to_dict_recursive(child, depth + 1) for child in node.children()]

        return result

    root = hou.node(root_path)
    if root is None:
        return {"status": "error", "message": f"Root node not found: {root_path}"}

    return {"status": "success", "root": root_path, "structure": node_to_dict_recursive(root)}
