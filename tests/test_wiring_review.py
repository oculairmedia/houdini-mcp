from unittest.mock import Mock

import pytest

from houdini_mcp.adapters.wiring_review import inspect_wiring


@pytest.fixture
def scene():
    hou = Mock(SopNode=Mock)
    node = hou.node.return_value
    node.type.return_value.name.return_value = "vellumsolver"
    labels = ("Vellum Geometry", "Constraint Geometry", "Collision Geometry")
    node.inputLabels.return_value = labels
    wires = []
    for i in range(2):
        wire = Mock()
        wire.inputIndex.return_value = i
        wire.outputIndex.return_value = i
        wire.inputNode.return_value.outputLabels.return_value = labels
        wire.inputNode.return_value.path.return_value = "/con"
        wires.append(wire)
    node.inputConnections.return_value = wires
    return hou, node, wires


def test_stream_mismatch(scene):
    hou, node, wires = scene
    assert inspect_wiring(hou, "/sim", None)["status"] == "pass"
    wires[1].outputIndex.return_value = 2
    result = inspect_wiring(hou, "/sim", None)
    assert result["status"] == "fail" and result["inputs"][1]["suggested_slot"] == 2
    wires.pop()
    assert inspect_wiring(hou, "/sim", None)["status"] == "fail"
    node.geometry.assert_not_called()


def test_optional_collision_and_unresolved_input(scene):
    hou, _, wires = scene
    assert inspect_wiring(hou, "/sim", ["/con", "/con"])["status"] == "pass"
    assert inspect_wiring(hou, "/sim", ["/wrong", "/con"])["status"] == "fail"
    with pytest.raises(ValueError, match="absolute"):
        inspect_wiring(hou, "/sim", ["con", "/con"])
    wires[0].inputNode.return_value = None
    assert inspect_wiring(hou, "/sim", None)["status"] == "unknown"


def test_copy_roles(scene):
    hou, node, wires = scene
    node.type.return_value.name.return_value = "copytopoints::2.0"
    wires[1].inputNode.return_value.path.return_value = "/points"
    assert inspect_wiring(hou, "/copy", None)["status"] == "unknown"
    assert inspect_wiring(hou, "/copy", ["/points", "/con"])["status"] == "fail"
    assert inspect_wiring(hou, "/copy", ["/con", "/points"])["status"] == "pass"
    with pytest.raises(ValueError):
        inspect_wiring(hou, "/copy", [])
    node.type.return_value.name.return_value = "box"
    with pytest.raises(ValueError):
        inspect_wiring(hou, "/box", None)
    hou.node.return_value = None
    with pytest.raises(ValueError):
        inspect_wiring(hou, "/missing", None)
