from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from houdini_mcp import server
from houdini_mcp.transaction_runtime import reset_transaction_runtime
from tests.conftest import MockHouNode


@pytest.fixture
def batch(mock_connection, monkeypatch, tmp_path):
    reset_transaction_runtime()
    monkeypatch.setenv("HOUDINI_MCP_TRANSACTION_AUDIT", str(tmp_path / "audit"))
    hou = mock_connection
    hou.undos.areEnabled = lambda: True
    hou.parmTemplateType = SimpleNamespace(
        String="String", Int="Int", Toggle="Toggle", Float="Float"
    )
    node = MockHouNode(path="/obj/a", name="a", node_type="geo", params={"tx": 0.0, "ty": 0.0})
    hou.add_node(node)
    edits = []
    for key in ("tx", "ty"):
        p = node.parm(key)
        p.node.return_value = node
        p.parmTemplate.return_value.type.return_value = "Float"
        p.isLocked.return_value = False
        p.keyframes.return_value = ()
        p.eval.side_effect = lambda k=key: node._params[k]

        def write(value, *, follow_parm_reference, k=key):
            assert not follow_parm_reference
            node._params[k] = value

        p.set = Mock(side_effect=write)
        edits.append({"node_path": "/obj/a", "param_name": key, "value": 2.5})
    return hou, node, edits


def test_one_scoped_batch(batch):
    hou, node, edits = batch
    result = server.set_parameters(edits)
    assert result["status"] == "success", result
    assert result["verified"] == 2
    assert result["_transaction"]["affected_paths"] == ["/obj/a"]
    assert len(hou.undos.closed_groups) == 1
    for key in ("tx", "ty"):
        node.parm(key).set.assert_called_once_with(2.5, follow_parm_reference=False)


def test_reject_before_first_write(batch):
    hou, node, edits = batch
    for bad in ([], edits * 2, [*edits, {}], [edits[0], dict(edits[1], value=float("nan"))]):
        assert server.set_parameters(bad)["outcome"] == "not_applied"
    node.parm("ty").isLocked.return_value = True
    assert server.set_parameters(edits)["outcome"] == "not_applied"
    node.parm("tx").set.assert_not_called()
    assert not hou.undos.closed_groups


def test_relative_target_rejected_before_writes(batch):
    hou, node, edits = batch
    edits[1]["node_path"] = "relative"
    assert server.set_parameters(edits)["outcome"] == "not_applied"
    node.parm("tx").set.assert_not_called()
    assert not hou.undos.closed_groups


def test_callback_change_blocks_second_write(batch):
    hou, node, edits = batch
    first = node.parm("tx")
    write = first.set.side_effect

    def change_neighbor(*args, **kwargs):
        write(*args, **kwargs)
        node._params["ty"] = 9.0

    first.set.side_effect = change_neighbor
    result = server.set_parameters(edits)
    assert result["transaction_aborted"]
    node.parm("ty").set.assert_not_called()
    assert hou.undos.performed_undos == 1


def test_ignored_second_write_triggers_rollback(batch):
    hou, node, edits = batch
    node.parm("ty").set = Mock()
    result = server.set_parameters(edits)
    assert result["transaction_aborted"]
    assert hou.undos.performed_undos == 1
