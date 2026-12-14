"""Offline index change notifications using FastMCP's public subscription API.

Wire with ``FastMCP(..., lifespan=index_notifications)``. Clients must subscribe
explicitly to INDEX_URI; clients without subscriptions should periodically read
that resource instead. This process-local polling watcher detects replacement,
creation, deletion and metadata changes, not content-preserving stat changes.
No scene connection is made. Multiple workers each watch their own filesystem;
notifications are hints, not a durable event log. Changes between polls can
coalesce. The initial snapshot deliberately emits no notification.
"""

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastmcp import FastMCP

from houdini_mcp.local_help import INDEX

INDEX_URI = "houdini://docs/index"
SCENE_URI = "houdini://scene/changes"
logger = logging.getLogger(__name__)


def scene_snapshot() -> dict:
    from houdini_companion.errors import CompanionError

    from .companion_tools import client

    try:
        # Discovery already checked health and matched the descriptor identity.
        status = client().identity
        return {key: status[key] for key in ("session_id", "scene_id", "event_cursor")}
    except (CompanionError, KeyError, TypeError, ValueError, OSError):
        return {"status": "unavailable"}


async def _watch_scene(mcp, interval):
    previous = None
    while True:
        try:
            current = await asyncio.to_thread(scene_snapshot)
            if previous is not None and previous != current:
                await mcp.notify_resource_updated(SCENE_URI)
            previous = current
        except Exception:
            logger.exception("Companion change notification failed")
        await asyncio.sleep(interval)


def _signature(path: Path) -> tuple[int, int, int, int] | None:
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


@asynccontextmanager
async def index_notifications(mcp: FastMCP, *, path: Path = INDEX, interval: float = 1.0):
    """Run a bounded-rate polling fallback; cancel and join on shutdown."""
    if interval <= 0:
        raise ValueError("interval must be positive")
    previous = _signature(path)

    async def watch():
        nonlocal previous
        while True:
            await asyncio.sleep(interval)
            try:
                current = _signature(path)
                if current != previous:
                    await mcp.notify_resource_updated(INDEX_URI)
                    previous = current
            except Exception:
                # Keep polling after transient filesystem/transport failures.
                logger.exception("Offline help index notification failed")

    task = asyncio.create_task(watch(), name="offline-help-index-watch")
    tasks = [task]
    if os.getenv("HOUDINI_COMPANION_TOOLS") == "1":
        tasks.append(asyncio.create_task(_watch_scene(mcp, interval)))
    try:
        yield {}
    finally:
        for worker in tasks:
            worker.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
