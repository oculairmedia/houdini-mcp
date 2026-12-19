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
        # Two 5,000-triangle SOPs exceed the 20M per-call pair budget.
        tri.prims.side_effect = lambda: tri.prims.return_value * 5000
        tri.intrinsicValue.return_value = 5000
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
    with pytest.raises(ValueError, match=r"6 pairs, budget 5\. Isolate"):
        surface_gap(np.repeat(BASE, 3, axis=0), np.repeat(BASE, 2, axis=0), max_pairs=5)
    with pytest.raises(ValueError, match="Exact pair budget exceeded"):
        surface_gap(np.repeat(BASE, 3, axis=0), BASE, max_exact=0)


def test_exact_budget_caps_evaluations_and_allows_proven_answers():
    """Review: never exceed max_exact, but return when the evaluated pairs prove it."""
    proven = surface_gap(np.repeat(BASE, 3, axis=0), BASE, max_exact=1)
    assert proven["gap"] == 0 and proven["evaluated_pairs"] == 1
    # Boxes overlap but surfaces sit 1/sqrt(2) apart, so one check cannot prove it.
    corner = np.array([[[1.5, 1.5, 0], [3, 3, 0], [3, 1.5, 0]]])
    with pytest.raises(ValueError, match="1 nearest candidates of 3 could not prove"):
        surface_gap(np.repeat(BASE, 3, axis=0), corner, max_exact=1)
    full = surface_gap(np.repeat(BASE, 3, axis=0), corner, max_exact=3)
    assert full["gap"] == pytest.approx(2**-0.5) and full["evaluated_pairs"] <= 3


@pytest.mark.parametrize("x", [1000.2, 1e6 + 0.2])
def test_rounding_never_prunes_the_only_pair(x):
    """Review: far-from-origin parallel triangles were pruned by roundoff."""
    near = np.array([[[x, 0, 0], [x, 2, 0], [x, 0, 2]]])
    result = surface_gap(near, near + [0.003, 0, 0])
    assert result["gap"] == pytest.approx(0.003, rel=1e-6)
    assert result["evaluated_pairs"] == 1


def grid(count, z, scale=1.0):
    """count x count unit squares as triangles at height z."""
    cells = []
    for i in range(count):
        for j in range(count):
            x, y = i * scale, j * scale
            cells.append([[x, y, z], [x + scale, y, z], [x, y + scale, z]])
            cells.append([[x + scale, y, z], [x + scale, y + scale, z], [x, y + scale, z]])
    return np.array(cells)


def test_whole_part_contact_is_measured_not_unknown():
    """F3: a 1,200 x 952 triangle pairing is normal and must get an exact answer."""
    rotor, stage = grid(25, 0.003)[:1200], grid(22, 0.0)[:952]
    result = surface_gap(rotor, stage)
    assert result["gap"] == pytest.approx(0.003)
    assert result["pairs"] == 1200 * 952
    assert result["evaluated_pairs"] < result["pairs"]
    far = surface_gap(rotor + [0, 0, 5], stage)
    assert far["gap"] == pytest.approx(5.003)
    # Distant parts are mostly pruned: under 2% of all pairs get the exact test.
    assert far["evaluated_pairs"] < far["pairs"] // 50


def test_pruned_result_matches_exhaustive_search():
    rng = np.random.default_rng(7)
    left = rng.random((12, 3, 3)) * 4
    right = rng.random((10, 3, 3)) * 4 + [3, 0, 0]
    pruned = surface_gap(left, right)["gap"]
    exhaustive = min(surface_gap(a[None], b[None])["gap"] for a in left for b in right)
    assert pruned == pytest.approx(exhaustive)
