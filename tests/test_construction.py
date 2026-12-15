from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from houdini_mcp import application, server
from houdini_mcp.core.construction import check_sites, expected_sites


@pytest.fixture
def scene(monkeypatch):
    node = SimpleNamespace(geometryAtFrame=Mock(), errors=Mock(return_value=()))
    hou = SimpleNamespace(frame=Mock(return_value=16), node=lambda _: node, SopNode=SimpleNamespace)
    node.path = lambda: "/obj/markers"
    geo = node.geometryAtFrame.return_value.freeze.return_value
    geo.intrinsicValue.return_value = 3
    geo.pointFloatAttribValues.return_value = (0, 0, 0, 1, 0, 0, 2, 0, 0)
    monkeypatch.setattr(application, "ensure_connected", lambda *_: hou)
    return hou, node, geo


def inspect_markers():
    return server.analyze_construction("/obj/markers", [0, 0, 0], [1, 0, 0], 3, 0.01)


def test_defect_and_repair(scene):
    _, _, geo = scene
    good = inspect_markers()
    assert good["status"] == "pass"
    geo.pointFloatAttribValues.return_value = (0, 0, 0, 0, 0, 0, 2, 0.02, 0)
    bad = inspect_markers()
    assert bad["status"] == "fail"
    assert [i["kind"] for i in bad["issues"]] == ["duplicate", "misplaced", "missing", "missing"]
    assert good["positions_sha256"] != bad["positions_sha256"]
    geo.pointFloatAttribValues.return_value = (2, 0, 0, 1, 0.01, 0, 0, 0, 0)
    assert inspect_markers()["status"] == "pass"


@pytest.mark.parametrize("case", ["missing", "cook", "budget", "short", "nan", "frame"])
def test_unavailable(scene, case):
    hou, node, geo = scene
    if case == "missing":
        hou.node = lambda _: None
    elif case == "cook":
        node.errors.return_value = ("failed",)
    elif case == "budget":
        geo.intrinsicValue.return_value = 10001
    elif case == "short":
        geo.pointFloatAttribValues.return_value = ()
    elif case == "nan":
        geo.pointFloatAttribValues.return_value = (float("nan"),) * 9
    else:
        hou.frame.side_effect = [16, 17]
    assert inspect_markers()["status"] == "unknown"


def test_snapshot_pinned_to_reported_frame(scene):
    hou, node, _ = scene
    hou.frame.return_value = 16.5
    result = inspect_markers()
    assert result["status"] == "pass" and result["frame"] == 16.5
    node.geometryAtFrame.assert_called_once_with(16.5)


@pytest.mark.parametrize("stage", ["frame", "lookup", "cook", "freeze", "positions"])
def test_read_exception_is_unknown(scene, stage):
    hou, node, geo = scene
    hou.node = Mock(return_value=node)
    reads = {
        "frame": hou.frame,
        "lookup": hou.node,
        "cook": node.geometryAtFrame,
        "freeze": node.geometryAtFrame.return_value.freeze,
        "positions": geo.pointFloatAttribValues,
    }
    reads[stage].side_effect = RuntimeError("snapshot unavailable")
    result = inspect_markers()
    assert result["status"] == "unknown" and "snapshot failed" in result["reason"]
    assert result["node_path"] == "/obj/markers" and result["space"] == "SOP-local"
    assert result["frame"] == (None if stage == "frame" else 16)
    assert "positions_sha256" not in result


def test_relative_marker_path_rejected_before_rpc(monkeypatch):
    connect = Mock()
    monkeypatch.setattr(application, "ensure_connected", connect)
    with pytest.raises(ValueError, match="absolute marker SOP path"):
        server.analyze_construction("markers", [0, 0, 0], [1, 0, 0], 3, 0.01)
    connect.assert_not_called()


def test_invalid_patterns_and_limit():
    for step in ([0, 0, 0], [1, 0], [float("nan"), 0, 0], [1e308, 0, 0]):
        with pytest.raises(ValueError):
            expected_sites([0, 0, 0], step, 3, 0.01)
    with pytest.raises(ValueError):
        expected_sites([1e20, 0, 0], [1, 0, 0], 3, 0.01)
    result = check_sites(expected_sites([0, 0, 0], [1, 1, 1], 20, 0.01), [], 0.01)
    assert result["truncated"] and len(result["issues"]) == 16 and result["issue_count"] == 20
