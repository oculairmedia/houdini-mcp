"""Native MCP images must survive the text cap that clips execute_code stdout."""

import base64
import hashlib
import json
import random
import struct
import zlib
from unittest.mock import Mock

import pytest
from fastmcp import Client

from houdini_mcp import application, connection, server


def _chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", ["search", "full"])
async def test_visual_pairs(monkeypatch, profile):
    from houdini_mcp.adapters import camera

    hou = Mock()
    monkeypatch.setattr(application, "ensure_connected", lambda *_: hou)
    monkeypatch.setattr(connection, "get_connection", lambda: hou)
    paths = ["/obj/front", "/obj/side"]

    def capture(_hou, _modules, path, frame, resolution, cull):
        assert frame == 16 and resolution == [64, 64]
        shade = paths.index(path) * 2 + int(cull)
        return (
            b"\x89PNG\r\n\x1a\n"
            + _chunk(b"IHDR", struct.pack(">IIBBBBB", 64, 64, 8, 0, 0, 0, 0))
            + _chunk(b"IDAT", zlib.compress((b"\0" + bytes([shade]) * 64) * 64))
            + _chunk(b"IEND", b"")
        )

    monkeypatch.setattr(camera, "capture_camera", capture)
    mcp = server._new_server(profile)
    mcp.tool(server.inspect_visual)
    args = {"camera_paths": paths, "frame": 16, "resolution": [64, 64]}
    async with Client(mcp) as client:
        if profile == "search":
            result = await client.call_tool(
                "call_tool", {"name": "inspect_visual", "arguments": args}
            )
        else:
            result = await client.call_tool("inspect_visual", args)
    text, *images = result.content
    manifest = json.loads(text.text)
    assert manifest["status"] == "review_required"
    assert [(m["camera_path"], m["backfacecull"]) for m in manifest["captures"]] == [
        (p, c) for p in paths for c in (True, False)
    ]
    for image, meta in zip(images, manifest["captures"], strict=True):
        assert hashlib.sha256(base64.b64decode(image.data)).hexdigest() == meta["sha256"]


def test_review_rejects_invalid_capture_sets(monkeypatch):
    paths = ["/obj/front", "/obj/side"]
    hou = Mock()
    connect = Mock(return_value=hou)
    monkeypatch.setattr(application, "ensure_connected", connect)
    for cameras, size in [
        (paths * 2, [64, 64]),
        (paths, [4096, 4096]),
        (paths + ["bad"], [64, 64]),
    ]:
        with pytest.raises(ValueError):
            server.inspect_visual(cameras, 1, size)
    connect.assert_not_called()
    monkeypatch.setattr(application, "render_camera", lambda *_a, **_kw: ({}, b"x" * 3000001))
    with pytest.raises(ValueError, match="bytes"):
        server.inspect_visual(paths, 1)
    monkeypatch.setattr(application, "render_camera", lambda *_a, **_kw: ({}, b"x"))
    for i in (2, 5):
        hou.hipFile.path.side_effect = ["a"] * i + ["b"]
        with pytest.raises(RuntimeError, match="HIP changed"):
            server.inspect_visual(paths, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", ["search", "full"])
async def test_camera_image_exceeds_stdout_budget(monkeypatch, profile):
    from houdini_mcp.adapters import camera

    rng = random.Random(16)
    pixels = b"".join(b"\0" + rng.randbytes(1280) for _ in range(720))
    png = (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", struct.pack(">IIBBBBB", 1280, 720, 8, 0, 0, 0, 0))
        + _chunk(b"IDAT", zlib.compress(pixels))
        + _chunk(b"IEND", b"")
    )
    monkeypatch.setattr(application, "ensure_connected", lambda *_: object())
    monkeypatch.setattr(connection, "get_connection", lambda: connection)
    monkeypatch.setattr(connection, "modules", object(), raising=False)
    monkeypatch.setattr(camera, "capture_camera", lambda *_: png)
    mcp = server._new_server(profile)
    mcp.tool(server.render_camera)
    args = {"camera_path": "/obj/cam_polder_spring", "frame": 16}
    async with Client(mcp) as client:
        if profile == "search":
            result = await client.call_tool(
                "call_tool", {"name": "render_camera", "arguments": args}
            )
        else:
            result = await client.call_tool("render_camera", args)
    metadata, image = result.content
    assert base64.b64decode(image.data, validate=True) == png
    assert json.loads(metadata.text)["sha256"] == hashlib.sha256(png).hexdigest()
