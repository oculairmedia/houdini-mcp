"""Opt-in native tasks for read-only index checks and companion job observation."""

import asyncio
import os
import sqlite3
import threading
from contextlib import closing

from .local_help import INDEX


async def check_index() -> dict:
    """Check the configured index without opening Houdini or writing files."""
    stop = threading.Event()

    def check():
        with closing(sqlite3.connect(INDEX.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("PRAGMA query_only=ON")
            db.set_progress_handler(lambda: int(stop.is_set()), 1000)
            rows = [row[0] for row in db.execute("PRAGMA integrity_check")]
        return {"ok": rows == ["ok"], "messages": rows}

    # Cancellation interrupts SQLite and joins the owned worker before returning.
    worker = asyncio.create_task(asyncio.to_thread(check))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        stop.set()
        try:
            await asyncio.shield(worker)
        except sqlite3.Error:
            pass
        raise


async def await_companion_job(job_id: str, session_id: str, scene_id: str) -> dict:
    """Observe an existing job with a 30s polling budget. Cancellation stops observation only."""
    from houdini_companion.core import TERMINAL

    from .companion_tools import client

    connection = await asyncio.to_thread(client)
    deadline = asyncio.get_running_loop().time() + 30
    while True:
        health = await asyncio.to_thread(connection.call, "health")
        if (health["session_id"], health["scene_id"]) != (session_id, scene_id):
            raise ValueError("Stale companion session or scene")
        job = await asyncio.to_thread(connection.call, "job", job_id=job_id)
        if job.get("archived") or (job["job_id"], job["session_id"], job["scene_id"]) != (
            job_id,
            session_id,
            scene_id,
        ):
            raise ValueError("Stale job receipt")
        if job["state"] in TERMINAL or asyncio.get_running_loop().time() >= deadline:
            latest = await asyncio.to_thread(connection.call, "health")
            if (latest["session_id"], latest["scene_id"]) != (session_id, scene_id):
                raise ValueError("Scene changed while reading job receipt")
            return {k: job[k] for k in ("job_id", "session_id", "scene_id", "state")}
        await asyncio.sleep(0.5)


def register(mcp):
    """Explicitly enable native tasks; ordinary calls remain supported."""
    from fastmcp_tasks import TasksExtension

    mcp.add_extension(TasksExtension())
    if os.getenv("HOUDINI_COMPANION_TOOLS") == "1":
        mcp.tool(task=True, annotations={"readOnlyHint": True})(await_companion_job)
    mcp.tool(
        name="check_local_index",
        task=True,
        annotations={"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
    )(check_index)
