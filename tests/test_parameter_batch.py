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


@pytest.mark.parametrize(
    "case,reason", [("missing", "not found"), ("locked", "Locked"), ("keyed", "Keyed")]
)
def test_target_diagnostic(batch, case, reason):
    hou, node, edits = batch
    if case == "missing":
        edits[1]["param_name"] = "label"
    elif case == "locked":
        node.parm("ty").isLocked.return_value = True
    else:
        node.parm("ty").keyframes.return_value = (object(),)
    result = server.set_parameters(edits)
    assert reason in result["message"] and f"/obj/a/{edits[1]['param_name']}" in result["message"]
    assert not hou.undos.closed_groups
    node.parm("tx").set.assert_not_called()


def test_one_scoped_batch(batch):
    hou, node, edits = batch
    result = server.set_parameters(edits)
    assert result["status"] == "success", result
    assert result["verified"] == 2
    assert result["_transaction"]["affected_paths"] == ["/obj/a"]
    assert len(hou.undos.closed_groups) == 1
    for key in ("tx", "ty"):
        node.parm(key).set.assert_called_once_with(2.5, follow_parm_reference=False)


def test_four_sails_one_revision(batch, monkeypatch):
    from houdini_mcp.transaction_runtime import transaction_manager

    hou, _, _ = batch
    manager = transaction_manager(server.HOUDINI_HOST, server.HOUDINI_PORT)
    scoped = Mock(wraps=manager.scoped_revision)
    monkeypatch.setattr(manager, "scoped_revision", scoped)
    monkeypatch.setattr(manager, "revision", Mock(side_effect=AssertionError("full scene read")))
    paths = tuple(f"/obj/sail{i}" for i in range(4))
    edits = []
    for path in paths:
        params = dict.fromkeys(("tx", "ty", "tz", "rx", "ry", "rz"), 0.0)
        node = MockHouNode(path=path, name=path.split("/")[-1], node_type="geo", params=params)
        hou.add_node(node)
        for key in params:
            parm = node.parm(key)
            parm.node.return_value = node
            parm.parmTemplate.return_value.type.return_value = "Float"
            parm.keyframes.return_value = ()
            parm.isLocked.return_value = False
            parm.eval.side_effect = lambda n=node, k=key: n._params[k]

            def write(value, *, follow_parm_reference, n=node, k=key):
                assert not follow_parm_reference
                n._params[k] = value

            parm.set = Mock(side_effect=write)
            edits.append({"node_path": path, "param_name": key, "value": len(edits) + 1})

    result = server.set_parameters(edits)
    assert result["verified"] == 24
    assert result["_transaction"]["affected_paths"] == list(paths)
    scoped.assert_called_once_with(paths)
    assert len(hou.undos.closed_groups) == 1
    for edit in edits:
        assert hou.node(edit["node_path"]).parm(edit["param_name"]).eval() == edit["value"]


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
