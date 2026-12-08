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


@handle_connection_errors("load_scene")
def _backup_if_unsaved(hou: Any, reason: str) -> dict[str, Any] | None:
    """Write a backup of the open scene before it is replaced or cleared.

    Returns a ``{"backup": path}`` dict when a backup was written, an empty
    dict when the scene had no unsaved changes, or ``None`` when a backup was
    needed but failed (the caller must abort). A hipFile that cannot report
    unsaved changes is treated as having none, so older hosts keep working.
    """
    try:
        has_unsaved = bool(hou.hipFile.hasUnsavedChanges())
    except Exception as e:  # noqa: BLE001 - no method on this host means nothing to save
        logger.debug(f"hasUnsavedChanges unavailable ({e}); skipping backup")
        return {}

    if not has_unsaved:
        return {}

    current = hou.hipFile.path() or "untitled"
    stem = current.rsplit("/", 1)[-1].rsplit("\\", 1)[-1] or "untitled"
    if stem.lower().endswith((".hip", ".hiplc", ".hipnc")):
        stem = stem.rsplit(".", 1)[0]
    backup_dir = os.getenv("HOUDINI_MCP_BACKUP_DIR", "").strip()
    if backup_dir:
        Path(backup_dir).expanduser().mkdir(parents=True, exist_ok=True)
        backup_path = str(
            Path(backup_dir).expanduser()
            / f"{stem}.pre-{reason}-{time.strftime('%Y%m%d-%H%M%S')}.hip"
        )
    else:
        backup_path = f"{current}.pre-{reason}-{time.strftime('%Y%m%d-%H%M%S')}.hip"

    try:
        hou.hipFile.save(backup_path)
    except Exception as e:
        logger.error(f"Backup before {reason} failed: {e}")
        return None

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

    warnings = hou.hipFile.load(file_path)

    # Invalidate caches since scene context changed
    invalidate_all_caches()

    result: dict[str, Any] = {
        "status": "success",
        "message": "Scene loaded",
        "file_path": file_path,
        **backup,
    }
    if warnings:
        result["warnings"] = [str(w) for w in warnings]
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
