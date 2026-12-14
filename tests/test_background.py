import asyncio
import sqlite3

from fastmcp import Client, FastMCP
from fastmcp_tasks import call_tool_task

from houdini_mcp import background


def test_native_tasks(tmp_path, monkeypatch):
    path = tmp_path / "index.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("create table docs (text)")
    monkeypatch.setattr(background, "INDEX", path)

    async def run():
        mcp = FastMCP("background-test")
        background.register(mcp)
        async with Client(mcp) as client:
            result = await client.call_tool("check_local_index")
            assert result.data["ok"]
            task = await call_tool_task(client, "check_local_index")
            assert (await task.wait(timeout=10)).status == "completed"
            assert (await task.result()).data["ok"]

    asyncio.run(run())


def test_native_observe_only(monkeypatch):
    from unittest.mock import Mock

    from houdini_mcp import companion_tools

    monkeypatch.setenv("HOUDINI_COMPANION_TOOLS", "1")
    identity = {"session_id": "s", "scene_id": "a"}
    args = {**identity, "job_id": "one"}
    connection = Mock()
    connection.call.side_effect = [
        identity,
        {**args, "state": "succeeded", "result": "large"},
        identity,
        identity,
        {**args, "state": "succeeded"},
        dict(identity, scene_id="b"),
    ]
    monkeypatch.setattr(companion_tools, "client", lambda: connection)

    async def run():
        mcp = FastMCP("observe")
        background.register(mcp)
        async with Client(mcp) as client:
            task = await call_tool_task(client, "await_companion_job", args)
            assert (await task.wait(timeout=10)).status == "completed"
            assert (await task.result()).data == {**args, "state": "succeeded"}
            stale = await client.call_tool("await_companion_job", args, raise_on_error=False)
            assert stale.is_error

    asyncio.run(run())
    assert [c.args[0] for c in connection.call.call_args_list] == ["health", "job", "health"] * 2


def test_native_cancel():
    async def run():
        mcp = FastMCP("cancel-test")
        background.register(mcp)

        @mcp.tool(task=True)
        async def slow():
            await asyncio.sleep(60)

        async with Client(mcp) as client:
            task = await call_tool_task(client, "slow")
            await task.cancel()
            assert (await task.wait(timeout=10)).status == "cancelled"

    asyncio.run(run())
