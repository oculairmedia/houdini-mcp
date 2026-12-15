import builtins
import json
from types import SimpleNamespace

import pytest

from houdini_mcp import connection, geometry_health, server


class Sop:
    def __init__(self, path, kind, *sources):
        self.path = lambda: path
        self.type = lambda: SimpleNamespace(name=lambda: kind)
        self.inputs = lambda: sources
        self.inputConnections = lambda: [
            SimpleNamespace(
                inputIndex=lambda i=i: i, inputNode=lambda n=n: n, outputIndex=lambda: 0
            )
            for i, n in enumerate(self.inputs())
            if n is not None
        ]
        self.input = lambda slot: sources[slot] if sources else None
        self.isBypassed = lambda: False
        self.geometry = lambda: None


@pytest.fixture
def network(monkeypatch):
    # Reuse the native-box stand-in used for shell calibration.
    from tests.test_shell_calibration import Mesh

    def verb(name):
        return SimpleNamespace(
            setParms=lambda _: None, execute=lambda geo, _: geo.cube(reverse=name == "reverse")
        )

    nodes = {}
    hou = SimpleNamespace(
        Geometry=Mesh,
        Polygon=SimpleNamespace,
        SopNode=Sop,
        sopNodeTypeCategory=lambda: SimpleNamespace(nodeVerb=verb),
        isUIAvailable=lambda: False,
        node=nodes.get,
    )
    monkeypatch.setattr(connection, "ensure_connected", lambda *_: hou)
    monkeypatch.setattr(connection, "get_connection", lambda: SimpleNamespace(builtin=builtins))
    for path in ("/stock", "/canvas", "/OUT"):
        node = Sop(path, "box")
        mesh = Mesh()
        mesh.cube(reverse=path == "/canvas")
        node.geometry = lambda m=mesh: m
        node.errors = lambda: ()
        nodes[path] = node
    merge = Sop("/merge", "merge", nodes["/stock"], None, nodes["/canvas"], nodes["/stock"])
    nodes["/OUT"].type = lambda: SimpleNamespace(name=lambda: "null")
    nodes["/OUT"].input = lambda _slot: merge
    nodes["/merge"] = merge
    return nodes


def inspect_inputs(paths):
    hou = connection.ensure_connected("localhost", 18811)
    return json.loads(geometry_health.inspect_geometry(hou, paths, split_by_input=True))


@pytest.mark.parametrize(
    "inspect_parts",
    [inspect_inputs, lambda paths: server.validate_geometry(paths, split_by_input=True)],
)
def test_input_orientation(network, inspect_parts):
    report = inspect_parts(["/OUT"])
    assert report["merge_inputs"] == {
        "merge": "/merge",
        "output": "/OUT",
        "sources": [
            {"slot": 0, "node_path": "/stock"},
            {"slot": 2, "node_path": "/canvas"},
            {"slot": 3, "node_path": "/stock"},
        ],
    }
    assert list(report["parts"]) == ["/OUT", "/stock", "/canvas"]
    assert report["parts"]["/stock"]["orientation_counts"]["outward"] == 1
    assert report["parts"]["/canvas"]["orientation_counts"]["inward"] == 1


def test_split_exterior_gate(network):
    report = server.validate_geometry(["/OUT"], require_outward=True, split_by_input=True)
    assert report["status"] == "fail"
    assert report["offending_nodes"] == ["/canvas"]
    assert report["parts"]["/stock"]["status"] == "pass"


def test_secondary_output_rejected_before_inspection(network):
    merge = network["/merge"]
    wires = merge.inputConnections()
    # The first and last slots share a SOP but use different outputs.
    wires[-1].outputIndex = lambda: 1
    merge.inputConnections = lambda: wires[::-1]
    network["/stock"].geometry = lambda: pytest.fail("read the wrong output")
    with pytest.raises(ValueError, match="Merge input 3 requires source output 0"):
        inspect_inputs(["/OUT"])


def test_invalid_graphs(network):
    for paths in ([], ["/OUT", "/stock"], ["/stock"], ["/missing"]):
        with pytest.raises(ValueError):
            inspect_inputs(paths)
    network["/merge"].inputs = lambda: [network["/stock"]] * 64
    with pytest.raises(ValueError, match="63"):
        inspect_inputs(["/OUT"])
    network["/OUT"].input = lambda _slot: network["/OUT"]
    with pytest.raises(ValueError, match="chain"):
        inspect_inputs(["/OUT"])


@pytest.mark.parametrize("path", ["/merge", "/OUT"])
def test_bypassed_input_chain_rejected(network, path):
    network[path].isBypassed = lambda: True
    with pytest.raises(ValueError, match="chain"):
        inspect_inputs(["/OUT"])
