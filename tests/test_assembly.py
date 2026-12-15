import builtins
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from houdini_mcp import connection, server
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


def test_assembly_defect_and_repair(monkeypatch):
    nodes = {}
    for name in ("beam", "cap"):
        node = Mock()
        path = "/mill/" + name
        nodes[path] = node
        node.path.return_value = path
        node.errors.return_value = ()
        node.geometry.return_value.intrinsicValue.return_value = 3
        node.geometry.return_value.freeze.return_value = BASE.copy()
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
    cap = nodes[RULE["b"]].geometry.return_value.freeze.return_value
    cap[:, :, 2] = 0.084
    broken = server.validate_assembly(**server.define_assembly_contract([RULE]))
    assert broken["status"] == "fail" and broken["checks"][0]["gap"] == pytest.approx(0.084)
    cap[:, :, 2] = 0
    fixed = server.analyze_contacts(RULE["a"], RULE["b"])
    assert fixed["status"] == "pass" and fixed["geometry_sha256"] != broken["geometry_sha256"]
    assert server.validate_assembly([dict(RULE, b="/mill/missing")])["status"] == "unknown"
    assert (
        server.validate_assembly([{"a": RULE["a"], "b": RULE["b"], "min_clearance": 0.1}])["status"]
        == "fail"
    )
