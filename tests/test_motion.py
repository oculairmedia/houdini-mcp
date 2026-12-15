import builtins
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from houdini_mcp import connection, server
from houdini_mcp.motion import sample


@pytest.fixture
def scene(monkeypatch):
    node = SimpleNamespace(path=lambda: "/obj/markers", errors=lambda: (), geometryAtFrame=Mock())
    hou = SimpleNamespace(
        SopNode=SimpleNamespace, node=lambda _: node, attribData=SimpleNamespace(Int="Int")
    )
    snapshots = {}
    for frame in (1, 3, 5):
        geo = Mock()
        geo.freeze.return_value = geo
        geo.intrinsicValue.return_value = 2
        attr = geo.findPointAttrib.return_value
        attr.size.return_value = 1
        attr.isArrayType.return_value = False
        attr.dataType.return_value = "Int"
        geo.pointIntAttribValues.return_value = (2, 1) if frame == 3 else (1, 2)
        geo.pointFloatAttribValues.return_value = (
            (10, 0, 0, 2, 0, 0) if frame == 3 else (0, 0, 0, 10, 0, 0)
        )
        snapshots[frame] = geo
    node.geometryAtFrame.side_effect = snapshots.get
    monkeypatch.setattr(connection, "ensure_connected", lambda *_: hou)
    monkeypatch.setattr(connection, "get_connection", lambda: SimpleNamespace(builtin=builtins))
    return hou, snapshots


def test_motion_round_trip(scene):
    result = server.validate_motion("/obj/markers", [1, 3, 5], 1, 0)
    assert result["status"] == "pass" and result["peak_distance_per_frame"] == 1
    assert result["sampled_through"] == 5 and len(result["sampled_sha256"]) == 64


def test_open_motion_only_requires_closure_when_requested(scene):
    hou, _ = scene
    report = sample(hou, "/obj/markers", [1, 3], 1, None)
    assert report["status"] == "pass"
    assert report["peak_distance_per_frame"] == 1
    closed = sample(hou, "/obj/markers", [1, 3], 1, 0)
    assert closed["status"] == "fail" and closed["reason"] == "Loop does not close"


def test_defects_and_repair(scene):
    hou, snapshots = scene

    def check():
        return sample(hou, "/obj/markers", [1, 3, 5], 1, 0)

    assert check()["status"] == "pass"
    snapshots[5].pointFloatAttribValues.return_value = (1, 0, 0, 10, 0, 0)
    assert check()["reason"] == "Loop does not close"
    snapshots[5].pointFloatAttribValues.return_value = (8, 0, 0, 10, 0, 0)
    assert check()["reason"] == "Displacement exceeded"
    snapshots[5].pointFloatAttribValues.return_value = (0, 0, 0, 10, 0, 0)
    snapshots[3].pointIntAttribValues.return_value = (2, 3)
    assert check()["missing_ids"] == [1]
    snapshots[3].pointIntAttribValues.return_value = (2, 1)
    assert check()["status"] == "pass"


def test_unknown_samples(scene):
    hou, snapshots = scene

    def check():
        result = sample(hou, "/obj/markers", [1, 3], 1, None)
        assert result["status"] == "unknown" and result["unavailable_frame"] == 3

    geo = snapshots[3]
    geo.pointIntAttribValues.return_value = (2, 2)
    check()
    geo.findPointAttrib.return_value = None
    check()
    geo.intrinsicValue.return_value = 4097
    check()
    del snapshots[3]
    check()
    assert sample(hou, "/missing", [1, 3], 1, None)["status"] == "unknown"


@pytest.mark.parametrize(
    "frames,limit", [([2, 1], 1), ([1], 1), ([1, 2], -1), ([1, 2], float("nan"))]
)
def test_invalid_request(frames, limit):
    with pytest.raises(ValueError):
        server.validate_motion("/obj/markers", frames, limit)
