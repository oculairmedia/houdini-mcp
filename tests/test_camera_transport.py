"""Native MCP images must survive the text cap that clips execute_code stdout."""

import base64
import hashlib
import json
import random
import struct
import zlib

import pytest
from fastmcp import Client

from houdini_mcp import application, connection, server


def _chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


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
