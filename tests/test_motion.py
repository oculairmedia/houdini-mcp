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
    for frame in (1, 2, 3):
        geo = Mock()
        geo.freeze.return_value = geo
        geo.intrinsicValue.return_value = 2
        attr = geo.findPointAttrib.return_value
        attr.size.return_value = 1
        attr.isArrayType.return_value = False
        attr.dataType.return_value = "Int"
        geo.pointIntAttribValues.return_value = (2, 1) if frame == 2 else (1, 2)
        geo.pointFloatAttribValues.return_value = (
            (10, 0, 0, 2, 0, 0) if frame == 2 else (0, 0, 0, 10, 0, 0)
        )
        snapshots[frame] = geo
    node.geometryAtFrame.side_effect = snapshots.get
    monkeypatch.setattr(connection, "ensure_connected", lambda *_: hou)
    monkeypatch.setattr(connection, "get_connection", lambda: SimpleNamespace(builtin=builtins))
    return hou, snapshots


def test_motion_round_trip(scene):
    result = server.validate_motion("/obj/markers", [1, 2, 3], 2, 0)
    assert result["status"] == "pass" and result["peak_distance_per_frame"] == 2
    assert result["sampled_through"] == 3 and len(result["sampled_sha256"]) == 64


def test_open_motion_only_requires_closure_when_requested(scene):
    hou, _ = scene
    report = sample(hou, "/obj/markers", [1, 2], 2, None)
    assert report["status"] == "pass"
    assert report["peak_distance_per_frame"] == 2
    closed = sample(hou, "/obj/markers", [1, 2], 2, 0)
    assert closed["status"] == "fail" and closed["reason"] == "Loop does not close"


def test_defects_and_repair(scene):
    hou, snapshots = scene

    def check():
        return sample(hou, "/obj/markers", [1, 2, 3], 2, 0)

    assert check()["status"] == "pass"
    snapshots[3].pointFloatAttribValues.return_value = (1, 0, 0, 10, 0, 0)
    assert check()["reason"] == "Loop does not close"
    snapshots[3].pointFloatAttribValues.return_value = (8, 0, 0, 10, 0, 0)
    assert check()["reason"] == "Displacement exceeded"
    snapshots[3].pointFloatAttribValues.return_value = (0, 0, 0, 10, 0, 0)
    snapshots[2].pointIntAttribValues.return_value = (2, 3)
    assert check()["missing_ids"] == [1]
    snapshots[2].pointIntAttribValues.return_value = (2, 1)
    assert check()["status"] == "pass"


def test_unknown_samples(scene):
    hou, snapshots = scene

    def check():
        result = sample(hou, "/obj/markers", [1, 2], 2, None)
        assert result["status"] == "unknown" and result["unavailable_frame"] == 2

    geo = snapshots[2]
    geo.pointIntAttribValues.return_value = (2, 2)
    check()
    geo.findPointAttrib.return_value = None
    check()
    geo.intrinsicValue.return_value = 4097
    check()
    del snapshots[2]
    check()
    assert sample(hou, "/missing", [1, 2], 2, None)["status"] == "unknown"


@pytest.mark.parametrize(
    "frames,limit", [([2, 1], 1), ([1], 1), ([1, 2], -1), ([1, 2], float("nan"))]
)
def test_invalid_request(frames, limit):
    with pytest.raises(ValueError):
        server.validate_motion("/obj/markers", frames, limit)


def test_gapped_samples_never_pass_per_frame_limit(scene):
    """F2: a 60-frame chord divided by 60 understates rotor speed."""
    hou, snapshots = scene
    snapshots[61] = snapshots.pop(3)
    report = sample(hou, "/obj/markers", [1, 2, 61], 2, None)
    assert report["status"] == "unknown"
    assert "Non-consecutive" in report["reason"]
    assert report["peak_distance_per_frame"] == 2
    assert report["peak_mean_over_gap"] < 2
    snapshots[121] = snapshots.pop(2)
    sparse = sample(hou, "/obj/markers", [1, 61, 121], 2, None)
    assert sparse["status"] == "unknown" and sparse["peak_distance_per_frame"] is None
    snapshots[61].pointFloatAttribValues.return_value = (999, 0, 0, 10, 0, 0)
    assert sample(hou, "/obj/markers", [1, 61, 121], 2, None)["reason"] == "Displacement exceeded"


def test_mesh_without_marker_ids_explains_requirement(scene):
    hou, snapshots = scene
    snapshots[2].findPointAttrib.return_value = None
    report = sample(hou, "/obj/markers", [1, 2], 2, None)
    assert 'integer point attribute named "id"' in report["reason"]
