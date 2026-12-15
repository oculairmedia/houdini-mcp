import builtins
import json
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from houdini_mcp import connection, server
from houdini_mcp.assembly import contact_graph, inspect_contacts
from houdini_mcp.core.contact import surface_gap

BASE = np.array([[[0.0, 0.0, 0.0], [2.0, 0.0, 0.0], [0.0, 2.0, 0.0]]])
RULE = {"a": "/mill/beam", "b": "/mill/cap", "max_gap": 0.005}


@pytest.mark.parametrize("offset", [0, 0.084, 1.5])
def test_surface_gap(offset):
    other = BASE * 0.2 + [0.2, 0.2, offset]
    for a, b in [(BASE, other), (other, BASE)]:
        result = surface_gap(a, b)
        assert result["gap"] == pytest.approx(offset)
        p, q = result["closest_points"]
        assert np.linalg.norm(np.subtract(p, q)) == pytest.approx(offset)


def test_crossing_and_disjoint():
    assert surface_gap(BASE, [[[0.1, 0.1, -1], [0.1, 0.1, 1], [1, 0.1, 1]]])["gap"] == 0
    assert surface_gap(BASE, BASE + [1.5, 1.5, 0])["gap"] == pytest.approx(2**-0.5)
    with pytest.raises(ValueError):
        surface_gap(BASE, BASE * 0)


@pytest.mark.parametrize(
    "rules",
    [
        [],
        [RULE] * 33,
        [{}],
        [dict(RULE, a=RULE["b"])],
        [dict(RULE, max_gap=-1)],
        [dict(RULE, b="relative")],
    ],
)
def test_invalid(rules):
    with pytest.raises(ValueError):
        server.define_assembly_contract(rules)


@pytest.fixture
def scene(monkeypatch):
    nodes = {}
    for name in ("beam", "cap"):
        node = Mock()
        path = "/mill/" + name
        nodes[path] = node
        node.path.return_value = path
        node.errors.return_value = ()
        node.geometryAtFrame.return_value.intrinsicValue.return_value = 3
        node.geometryAtFrame.return_value.freeze.return_value = BASE.copy()
    tri = Mock()
    tri.intrinsicValue.return_value = 1

    def divide(dst, src):
        points = [SimpleNamespace(position=lambda p=p: p) for p in src[0][0]]
        dst.prims.return_value = [SimpleNamespace(isClosed=lambda: True, points=lambda: points)]

    hou = Mock(SopNode=Mock, Polygon=SimpleNamespace)
    hou.frame.return_value = 16
    hou.node.side_effect = nodes.get
    hou.Geometry.return_value = tri
    hou.sopNodeTypeCategory.return_value.nodeVerb.return_value.execute.side_effect = divide
    monkeypatch.setattr(connection, "ensure_connected", lambda *_: hou)
    monkeypatch.setattr(connection, "get_connection", lambda: SimpleNamespace(builtin=builtins))
    return hou, nodes


def test_assembly_defect_and_repair(scene):
    _, nodes = scene
    cap = nodes[RULE["b"]].geometryAtFrame.return_value.freeze.return_value
    cap[:, :, 2] = 0.084
    broken = server.validate_assembly(**server.define_assembly_contract([RULE]))
    assert broken["status"] == "fail" and broken["checks"][0]["gap"] == pytest.approx(0.084)
    assert not broken["checks"][0]["surfaces_meet"]
    assert len(broken["contact_graph"]["confirmed_groups"]) == 2
    cap[:, :, 2] = 0
    fixed = server.analyze_contacts(RULE["a"], RULE["b"])
    assert fixed["status"] == "pass" and fixed["geometry_sha256"] != broken["geometry_sha256"]
    assert fixed["checks"][0]["surfaces_meet"]
    assert fixed["contact_graph"]["confirmed_groups"] == [[RULE["a"], RULE["b"]]]
    assert server.validate_assembly([dict(RULE, b="/mill/missing")])["status"] == "unknown"
    assert (
        server.validate_assembly([{"a": RULE["a"], "b": RULE["b"], "min_clearance": 0.1}])["status"]
        == "fail"
    )


def test_shared_geometry_and_unknown_inputs(scene):
    hou, nodes = scene
    rules = [RULE, RULE, dict(RULE, b="/other/cap"), dict(RULE, b="/mill/missing")]
    report = json.loads(inspect_contacts(hou, json.dumps(rules), surface_gap))
    assert report["status"] == "unknown"
    assert [r["status"] for r in report["checks"]] == ["pass", "pass", "unknown", "unknown"]
    for node in nodes.values():
        node.geometryAtFrame.assert_called_once_with(16)


@pytest.mark.parametrize(
    "failure", ["cook", "budget", "triangles", "surface", "nonfinite", "pairs"]
)
def test_failed_measurement_never_passes(scene, failure):
    hou, nodes = scene
    beam = nodes[RULE["a"]]
    tri = hou.Geometry.return_value
    distance = surface_gap
    if failure == "cook":
        beam.errors.return_value = ("failed",)
    elif failure == "budget":
        beam.geometryAtFrame.return_value.intrinsicValue.return_value = 60001
    elif failure == "triangles":
        tri.intrinsicValue.return_value = 10001
    elif failure == "surface":
        beam.geometryAtFrame.return_value.freeze.return_value = BASE[:, :2]
    elif failure == "pairs":
        tri.prims.side_effect = lambda: tri.prims.return_value * 1001
        tri.intrinsicValue.return_value = 1001
    else:
        distance = Mock(return_value={"gap": float("nan")})
    report = json.loads(inspect_contacts(hou, json.dumps([RULE]), distance))
    assert report["status"] == "unknown"
    assert report["checks"][0]["reason"]


def test_contact_graph_excludes_clearance_and_unverified_edges():
    rows = [
        dict(RULE, status="pass"),
        dict(RULE, a="/mill/hub", status="pass"),
        dict(RULE, b="/mill/post", status="unknown"),
        {"a": "/mill/post", "b": "/mill/hub", "min_clearance": 1, "status": "pass"},
    ]
    assert contact_graph(rows) == {
        "confirmed_groups": [["/mill/beam", "/mill/cap", "/mill/hub"], ["/mill/post"]],
        "unknown_rule_indices": [2],
    }


def test_frame_change_invalidates_report(scene):
    hou, _ = scene
    hou.frame.side_effect = [16, 17]
    with pytest.raises(ValueError, match="Frame changed"):
        inspect_contacts(hou, json.dumps([RULE]), surface_gap)


def test_invalid_mesh_and_pair_budget():
    with np.errstate(over="ignore"), pytest.raises(ValueError, match="No finite surface distance"):
        surface_gap(BASE, BASE + [0, 0, 1e200])
    with pytest.raises(ValueError, match="finite triangles"):
        surface_gap([], BASE)
    with pytest.raises(ValueError, match="pair budget"):
        surface_gap(np.repeat(BASE, 1001, axis=0), np.repeat(BASE, 1000, axis=0))
