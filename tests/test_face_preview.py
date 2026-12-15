"""Exercise the same isolated function source sent to Houdini."""

import inspect
import json
import zlib
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from houdini_mcp.face_preview import draw, preview


@pytest.fixture
def scene():
    ns = {}
    exec(inspect.getsource(draw), ns)
    hou = Mock(SopNode=SimpleNamespace, Polygon=SimpleNamespace, Vector3=tuple)
    source = Mock()
    tri = hou.Geometry.return_value
    node = SimpleNamespace(geometry=Mock(return_value=source), errors=Mock(return_value=()))
    hou.node.return_value = node
    for geo in (source, tri):
        geo.counts = {"pointcount": 3, "vertexcount": 3, "primitivecount": 1}
        geo.intrinsicValue.side_effect = geo.counts.__getitem__
    points = [SimpleNamespace(number=Mock(return_value=i)) for i in range(3)]
    face = SimpleNamespace(
        points=lambda: points, isClosed=lambda: True, normal=Mock(), number=lambda: 0
    )
    face.normal.return_value.dot.return_value = 1
    source.freeze.return_value.prims.return_value = [face]
    tri.prims.return_value = [face]
    tri.pointFloatAttribValues.return_value = (0, 0, 0, 1, 0, 0, 0, 1, 0)
    return SimpleNamespace(
        hou=hou,
        node=node,
        source=source,
        tri=tri,
        face=face,
        render=lambda seed=None: ns["draw"](hou, "/obj/sop", seed, "front", False),
    )


@pytest.mark.parametrize(
    "kind,count",
    [
        ("point", 100001),
        ("vertex", 150001),
        ("primitive", 30001),
        ("point", 0),
        ("vertex", 0),
        ("primitive", 0),
    ],
)
def test_reject_before_copy_or_divide(scene, kind, count):
    scene.source.counts[kind + "count"] = count
    with pytest.raises(ValueError, match=kind):
        scene.render(0)
    scene.source.freeze.assert_not_called()
    scene.hou.sopNodeTypeCategory.assert_not_called()


def test_bad_node_and_cook(scene):
    scene.node.errors.return_value = ("failed",)
    with pytest.raises(ValueError, match="Cook"):
        scene.render()
    scene.source.freeze.assert_not_called()
    scene.hou.node.return_value = None
    with pytest.raises(ValueError, match="SOP"):
        scene.render()


@pytest.mark.parametrize(
    "kind,count", [("primitive", 0), ("primitive", 60001), ("point", 100001), ("vertex", 180001)]
)
def test_divide_output_limits(scene, kind, count):
    scene.tri.counts[kind + "count"] = count
    with pytest.raises(ValueError, match="triangles|budget"):
        scene.render()
    scene.tri.pointFloatAttribValues.assert_not_called()


def test_invalid_geometry(scene):
    with pytest.raises(ValueError, match="No polygon"):
        scene.render(1)
    scene.face.isClosed = lambda: False
    with pytest.raises(ValueError, match="triangulatable"):
        scene.render()
    scene.tri.prims.return_value = []
    with pytest.raises(ValueError, match="No referenced"):
        scene.render()
    scene.tri.pointFloatAttribValues.return_value = (float("nan"), 0, 0)
    with pytest.raises(ValueError, match="Nonfinite"):
        scene.render()


def test_overlap_charged_cumulatively(scene):
    scene.tri.counts.update(primitivecount=71, vertexcount=213)
    scene.tri.prims.return_value = [scene.face] * 71
    with pytest.raises(ValueError, match="raster pixel budget"):
        scene.render()


@pytest.mark.parametrize("seed", [None, 0])
def test_png(scene, seed):
    png = scene.render(seed)
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    pixels = zlib.decompress(png[png.index(b"IDAT") + 4 :])
    assert len(pixels) == 512 * (512 * 3 + 1)
    assert bytes((56, 210, 185)) in pixels


@pytest.mark.parametrize("path,view", [("relative", "iso"), ("/obj/sop", "bad")])
def test_invalid_request(path, view):
    with pytest.raises(ValueError, match="absolute SOP"):
        preview(path, None, view, False, None, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", ["full", "search"])
@pytest.mark.parametrize(
    "sign,cull,pct,verdict",
    [
        (1, False, 100, "toward_viewer"),
        (-1, False, 0, "away_from_viewer"),
        (-1, True, None, "no_visible_pixels"),
    ],
)
async def test_facing_report(scene, monkeypatch, profile, sign, cull, pct, verdict):
    import builtins

    from fastmcp import Client

    from houdini_mcp import connection, server

    scene.face.normal.return_value.dot.return_value = sign
    monkeypatch.setattr(connection, "ensure_connected", lambda *_: scene.hou)
    monkeypatch.setattr(connection, "get_connection", lambda: SimpleNamespace(builtin=builtins))
    mcp = server._new_server(profile)
    mcp.tool(server.render_face_diagnostic)
    args = {"isolate_node": "/obj/sop", "view": "front", "backfacecull": cull}
    async with Client(mcp) as client:
        if profile == "search":
            result = await client.call_tool(
                "call_tool", {"name": "render_face_diagnostic", "arguments": args}
            )
        else:
            result = await client.call_tool("render_face_diagnostic", args)
    image, text = result.content
    assert image.type == "image"
    report = json.loads(text.text)
    assert report["winding_assessed"] is False
    assert report["verdict"] == verdict and report["facing_pct"] == pct
    assert bool(report["visible_pixels"]) == (pct is not None)


@pytest.mark.parametrize("sign,cull", [(1, False), (-1, False), (-1, True)])
def test_report_matches_rendered_pixels(scene, sign, cull):
    scene.face.normal.return_value.dot.return_value = sign
    args = (scene.hou, "/obj/sop", None, "front", cull)
    text, png = draw(*args, report=True)
    assert draw(*args) == png
    pixels = zlib.decompress(png[png.index(b"IDAT") + 4 :])
    teal = pixels.count(bytes((56, 210, 185)))
    coral = pixels.count(bytes((255, 87, 68)))
    report = json.loads(text)
    assert report["visible_pixels"] == teal + coral
    assert report["facing_pixels"] == teal
    assert report["facing_pct"] == (100 * teal / (teal + coral) if teal + coral else None)


def test_report_counts_only_nearest_pixels(scene):
    points = [SimpleNamespace(number=lambda i=i: i) for i in range(3, 6)]
    near = SimpleNamespace(points=lambda: points, isClosed=lambda: True, normal=Mock())
    near.normal.return_value.dot.return_value = -1
    scene.tri.prims.return_value = [scene.face, near]
    scene.tri.pointFloatAttribValues.return_value += (0, 0, 1, 0.5, 0, 1, 0, 0.5, 1)
    text, _ = draw(scene.hou, "/obj/sop", None, "front", False, report=True)
    report = json.loads(text)
    assert report["verdict"] == "mixed"
    assert report["facing_pct"] == pytest.approx(75, abs=0.5)
