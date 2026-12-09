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
from pathlib import Path
from typing import Any

from ._common import (
    _json_safe_hou_value,
    ensure_connected,
    handle_connection_errors,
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


def _restore_session_name(hou: Any, session_path: Any) -> str | None:
    """Point the session back at ``session_path`` after a backup save.

    Saving to a new path acts like Save As, so a later ``save_scene()`` would
    otherwise write over the backup file. Returns an error message when the
    restore fails, or ``None`` on success or when there is no name to restore.
    """
    if not isinstance(session_path, str) or not session_path:
        return None
    try:
        hou.hipFile.setName(session_path)
    except Exception as e:  # noqa: BLE001 - reported to the caller
        return f"could not restore session name {session_path!r}: {e}"
    return None


def _backup_if_unsaved(hou: Any, reason: str) -> dict[str, Any] | None:
    """Write a backup of the open scene before it is replaced or cleared.

    Outcomes:

    * ``{}`` - the scene had no unsaved changes; nothing to back up.
    * ``{"backup": path}`` - a backup was written and the session name restored.
    * ``{"error": message, "backup": path}`` - the backup was written but the session name could
      not be restored, so the session now points at the backup; the caller must
      abort (the message names the original and backup paths).
    * ``None`` - a backup was needed but could not be written; the caller must
      abort. The session name restore was still attempted.

    A hipFile that cannot report unsaved changes is treated as having none, so
    older hosts keep working.

    Deliberately not decorated with the tool error handler: that would turn a
    failure into a response dict, which callers would mistake for success.
    """
    try:
        has_unsaved = bool(hou.hipFile.hasUnsavedChanges())
    except Exception as e:  # noqa: BLE001 - no method on this host means nothing to save
        logger.debug(f"hasUnsavedChanges unavailable ({e}); skipping backup")
        return {}

    if not has_unsaved:
        return {}

    session_path: Any = None
    try:
        session_path = hou.hipFile.path()
        current = session_path or "untitled"
        stem = current.rsplit("/", 1)[-1].rsplit("\\", 1)[-1] or "untitled"
        if stem.lower().endswith((".hip", ".hiplc", ".hipnc")):
            stem = stem.rsplit(".", 1)[0]
        backup_dir = os.getenv("HOUDINI_MCP_BACKUP_DIR", "").strip()
        stamp = time.strftime("%Y%m%d-%H%M%S")
        if backup_dir:
            target_dir = Path(backup_dir).expanduser()
            target_dir.mkdir(parents=True, exist_ok=True)
            backup_path = str(target_dir / f"{stem}.pre-{reason}-{stamp}.hip")
        else:
            backup_path = f"{current}.pre-{reason}-{stamp}.hip"

        hou.hipFile.save(backup_path)
    except Exception as e:
        logger.error(f"Backup before {reason} failed: {e}")
        # Save As may have renamed the session before the save failed.
        restore_error = _restore_session_name(hou, session_path)
        if restore_error:
            logger.error(f"Also {restore_error} after the failed backup")
        return None

    restore_error = _restore_session_name(hou, session_path)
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

    backup = _backup_if_unsaved(hou, "load")
    if backup is None:
        return {
            "status": "error",
            "message": "Open scene has unsaved changes and the backup failed; load aborted.",
            "file_path": file_path,
        }
    if "error" in backup:
        return {
            "status": "error",
            "message": backup["error"],
            "backup": backup["backup"],
            "file_path": file_path,
        }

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
        else:
            raise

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

    backup = _backup_if_unsaved(hou, "clear")
    if backup is None:
        return {
            "status": "error",
            "message": "Open scene has unsaved changes and the backup failed; new scene aborted.",
        }
    if "error" in backup:
        return {"status": "error", "message": backup["error"], "backup": backup["backup"]}

    hou.hipFile.clear()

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
