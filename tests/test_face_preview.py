"""Exercise the same isolated function source sent to Houdini."""

import inspect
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
