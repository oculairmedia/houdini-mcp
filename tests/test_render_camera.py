import base64
import builtins
import hashlib
import json
import os
import struct
import tempfile
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastmcp import Client

from houdini_mcp import application, connection, server
from houdini_mcp.adapters.camera import _capture
from houdini_mcp.core.camera import MAX_BYTES, validate_capture, validate_png

CAM = "/obj/cam_polder_spring"


def chunk(name, data):
    return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))


PNG = (
    b"\x89PNG\r\n\x1a\n"
    + chunk(b"IHDR", struct.pack(">IIBBBBB", 64, 64, 8, 0, 0, 0, 0))
    + chunk(b"IDAT", zlib.compress(bytes(65 * 64)))
    + chunk(b"IEND", b"")
)


@pytest.fixture
def scene(monkeypatch):
    hou = MagicMock()
    hou.frame.return_value = 3.5
    hou.setFrame.side_effect = lambda n: setattr(hou.frame, "return_value", n)
    cam = MagicMock()
    cam.path.return_value = CAM
    cam.type().name.return_value = "cam"
    cam.type().category.return_value = hou.objNodeTypeCategory()
    out = MagicMock()
    hou.node.side_effect = {CAM: cam, "/out": out}.get
    rop = out.createNode.return_value
    parms = {
        name: MagicMock()
        for name in ["camera", "picture", "res1", "res2", "tres", "trange", "backfacecull"]
    }
    rop.parm.side_effect = parms.get
    culling = parms["backfacecull"]
    culling.evalAsInt.side_effect = lambda: culling.set.call_args.args[0]
    parms["camera"].evalAsNode.return_value = cam
    picture = parms["picture"]
    picture.evalAsString.side_effect = lambda: picture.set.call_args.args[0]
    rop.render.side_effect = lambda **_k: Path(picture.evalAsString()).write_bytes(PNG)
    rop.errors.return_value = ()
    monkeypatch.setattr(application, "ensure_connected", lambda *_: hou)
    modules = SimpleNamespace(os=os, tempfile=tempfile, builtins=builtins)
    monkeypatch.setattr(connection, "get_connection", lambda: SimpleNamespace(modules=modules))
    yield hou, rop
    assert hou.frame() == 3.5
    hou.setFrame.assert_not_called()
    rop.destroy.assert_called_once()
    out.createNode.assert_called_once_with("opengl")
    cam.parm.assert_not_called()


def test_disconnect_before_capture(monkeypatch):
    monkeypatch.setattr(application, "ensure_connected", lambda *_: object())
    monkeypatch.setattr(connection, "get_connection", lambda: None)
    with pytest.raises(RuntimeError, match="disconnected"):
        application.render_camera(CAM, 16, [64, 64], "localhost", 18811)


@pytest.mark.parametrize("missing", [CAM, "/out"])
def test_missing_capture_context(missing):
    hou = MagicMock()
    cam = MagicMock()
    cam.path.return_value = CAM
    cam.type().name.return_value = "cam"
    cam.type().category.return_value = hou.objNodeTypeCategory()
    hou.node.side_effect = lambda path: None if path == missing else cam
    with pytest.raises(ValueError, match="OBJ camera|Missing /out"):
        _capture(hou, CAM, 16, 64, 64, MAX_BYTES)
    hou.undos.disabler.assert_not_called()


@pytest.mark.parametrize(
    "invalid",
    [
        b"not PNG",
        PNG[:-1] + b"\x00",
        PNG[:8] + PNG[33:],
        PNG[:8] + chunk(b"IHDR", struct.pack(">IIBBBBB", 64, 64, 8, 0, 0, 0, 1)) + PNG[33:],
        PNG[:-12] + chunk(b"tEXt", b"key\x00value") + PNG[33:],
        PNG + b"trailing bytes",
        PNG[:-12],
    ],
)
def test_reject_invalid_png_structure(invalid):
    with pytest.raises(ValueError, match="PNG"):
        validate_png(invalid, [64, 64])


def test_host_capture_cleanup(scene):
    hou, rop = scene
    assert _capture(hou, CAM, 16, 64, 64, MAX_BYTES) == PNG
    path = Path(rop.parm("picture").set.call_args.args[0])
    assert not path.parent.exists()
    rop.render.assert_called_once_with(frame_range=(16, 16), ignore_inputs=True)


@pytest.mark.parametrize("failure", ["binding", "picture", "errors"])
def test_host_capture_rejects_invalid_render(scene, failure):
    hou, rop = scene
    if failure == "binding":
        rop.parm("camera").evalAsNode.return_value = None
    elif failure == "picture":
        rop.parm("picture").evalAsString.side_effect = lambda: "wrong.png"
    else:
        rop.errors.return_value = ("render failed",)
    with pytest.raises((ValueError, RuntimeError)):
        _capture(hou, CAM, 16, 64, 64, MAX_BYTES)
    if failure != "errors":
        rop.render.assert_not_called()


@pytest.mark.parametrize(
    "pixels",
    [
        b"bad",
        zlib.compress(bytes(65)),
        zlib.compress(bytes(65 * 64 + 1)),
        zlib.compress(b"\x05" + bytes(65 * 64 - 1)),
    ],
)
def test_invalid_pixels_with_valid_chunk_checksums(pixels):
    with pytest.raises(ValueError, match="pixel data|scanline filter"):
        validate_png(PNG[:33] + chunk(b"IDAT", pixels) + PNG[-12:], [64, 64])


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", ["full", "search"])
@pytest.mark.parametrize("cull", [None, True, False])
async def test_native_capture(scene, profile, cull):
    _, rop = scene
    mcp = server._new_server(profile)
    mcp.tool(server.render_camera)
    args = {"camera_path": CAM, "frame": 16, "resolution": [64, 64]}
    if cull is not None:
        args["backfacecull"] = cull
    async with Client(mcp) as client:
        if profile == "search":
            found = await client.call_tool("search_tools", {"query": "render_camera"})
            assert "render_camera" in found.content[0].text
            result = await client.call_tool(
                "call_tool", {"name": "render_camera", "arguments": args}
            )
        else:
            result = await client.call_tool("render_camera", args)
        text, image = result.content
        assert json.loads(text.text) == {
            **args,
            "backfacecull": cull is not False,
            "renderer": "opengl",
            "format": "png",
            "sha256": hashlib.sha256(PNG).hexdigest(),
        }
        assert image.mimeType == "image/png" and base64.b64decode(image.data) == PNG
    rop.parm("camera").set.assert_called_once_with(CAM)
    rop.parm("backfacecull").set.assert_called_once_with(int(cull is not False))
    rop.render.assert_called_once_with(frame_range=(16, 16), ignore_inputs=True)


def test_culling_mismatch(scene):
    hou, rop = scene
    rop.parm("backfacecull").evalAsInt.side_effect = lambda: 0
    with pytest.raises(ValueError, match="culling mismatch"):
        _capture(hou, CAM, 16, 64, 64, MAX_BYTES)
    rop.render.assert_not_called()


def test_culling_rejects_strings():
    with pytest.raises(ValueError, match="boolean"):
        application.render_camera(CAM, 16, [64, 64], "localhost", 18811, backfacecull="false")


@pytest.mark.parametrize("failure", ["binding", "missing", "errors", "size", "exception"])
def test_failed_capture(scene, failure):
    _, rop = scene
    if failure == "binding":
        rop.parm("camera").evalAsNode.return_value = None
    if failure == "missing":
        rop.render.side_effect = None
    if failure == "errors":
        rop.errors.return_value = ("bad render",)
    if failure == "exception":
        rop.render.side_effect = RuntimeError("failed")
    with pytest.raises((ValueError, RuntimeError, FileNotFoundError)):
        application.render_camera(
            CAM, 16, [65 if failure == "size" else 64, 64], "localhost", 18811
        )


@pytest.mark.parametrize(
    "path,frame,size",
    [("/obj/../cam", 1, [64, 64]), (CAM, True, [64, 64]), (CAM, 16, [64]), (CAM, 16, [64, 4097])],
)
def test_invalid(path, frame, size):
    with pytest.raises(ValueError):
        validate_capture(path, frame, size)


@pytest.mark.parametrize("path", ["/obj/cam.main", "/obj/shot.v2/cam1"])
def test_dotted_camera_names(path):
    validate_capture(path, 16, [64, 64])


@pytest.mark.parametrize("path", ["/obj/./cam", "/obj/shot.v2/..", "/obj/shot/.", "/obj//cam"])
def test_noncanonical_camera_paths(path):
    with pytest.raises(ValueError):
        validate_capture(path, 16, [64, 64])
