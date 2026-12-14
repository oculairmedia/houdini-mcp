"""Real FastMCP capability probe and filesystem polling coverage."""

import asyncio
from functools import partial
from unittest.mock import AsyncMock

import pytest
from fastmcp import Client, FastMCP

from houdini_mcp.subscriptions import INDEX_URI, index_notifications


@pytest.mark.asyncio
async def test_companion_signal_and_receipt(monkeypatch, tmp_path):
    import json
    from types import SimpleNamespace

    from houdini_companion.core import Ledger
    from houdini_mcp import companion_tools
    from houdini_mcp.subscriptions import SCENE_URI

    ledger = Ledger(tmp_path)
    monkeypatch.setenv("HOUDINI_COMPANION_TOOLS", "1")
    monkeypatch.setattr(
        companion_tools, "client", lambda: SimpleNamespace(identity=ledger.status())
    )
    server = FastMCP(lifespan=partial(index_notifications, interval=0.02))
    companion_tools.register(server)
    async with (
        Client(server) as client,
        client.listen(resource_subscriptions=[SCENE_URI]) as stream,
    ):
        before = json.loads((await client.read_resource(SCENE_URI))[0].text)
        ledger.new_scene()
        event = await asyncio.wait_for(anext(aiter(stream)), 3)
        assert str(event.uri) == SCENE_URI
        after = json.loads((await client.read_resource(SCENE_URI))[0].text)
        assert (
            after["scene_id"] != before["scene_id"]
            and after["event_cursor"] > before["event_cursor"]
        )


@pytest.mark.asyncio
async def test_modern_listener_receives_replacement(tmp_path):
    path = tmp_path / "index"
    path.write_text("before")
    server = FastMCP(lifespan=partial(index_notifications, path=path, interval=0.02))

    @server.resource(INDEX_URI)
    def index():
        return path.read_text()

    async with (
        Client(server) as client,
        client.listen(resource_subscriptions=[INDEX_URI]) as stream,
    ):
        assert INDEX_URI in stream.honored.resource_subscriptions
        replacement = tmp_path / "replacement"
        replacement.write_text("after")
        replacement.replace(path)
        event = await asyncio.wait_for(anext(aiter(stream)), timeout=3)
        assert str(event.uri) == INDEX_URI
        assert (await client.read_resource(INDEX_URI))[0].text == "after"


@pytest.mark.asyncio
async def test_real_client_capabilities_and_polling_fallback(tmp_path):
    path = tmp_path / "index"
    server = FastMCP(lifespan=partial(index_notifications, path=path, interval=0.01))

    @server.resource(INDEX_URI)
    def index():
        return path.read_text() if path.exists() else "missing"

    async with Client(server, mode="legacy") as client:
        caps = (await client.initialize()).capabilities.resources
        assert caps is not None
        assert caps.subscribe is False  # Legacy transport has no resource subscriptions.
        assert (await client.read_resource(INDEX_URI))[0].text == "missing"
        path.write_text("new")
        assert (await client.read_resource(INDEX_URI))[0].text == "new"


@pytest.mark.asyncio
async def test_poll_creation_replacement_deletion_and_shutdown(tmp_path):
    path = tmp_path / "index"
    server = FastMCP()
    server.notify_resource_updated = AsyncMock()

    async def wait_calls(count):
        async with asyncio.timeout(2):
            while server.notify_resource_updated.await_count < count:
                await asyncio.sleep(0.005)

    async with index_notifications(server, path=path, interval=0.01):
        assert server.notify_resource_updated.await_count == 0
        path.write_text("one")
        await wait_calls(1)
        replacement = tmp_path / "replacement"
        replacement.write_text("two")
        replacement.replace(path)
        await wait_calls(2)
        path.unlink()
        await wait_calls(3)
    server.notify_resource_updated.assert_awaited_with(INDEX_URI)
    count = server.notify_resource_updated.await_count
    path.write_text("after shutdown")
    await asyncio.sleep(0.03)
    assert server.notify_resource_updated.await_count == count
