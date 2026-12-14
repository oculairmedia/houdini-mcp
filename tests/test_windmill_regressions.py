import json
from unittest.mock import Mock

import pytest

from houdini_mcp import connection, server
from houdini_mcp import transaction_runtime as runtime
from houdini_mcp.adapters.revision import scene_revision


@pytest.mark.parametrize("path", ["/obj", "/obj/missing"])
def test_rejected_parameter_skips_rollback(mock_connection, tmp_path, monkeypatch, path):
    monkeypatch.setenv("HOUDINI_MCP_TRANSACTION_AUDIT", str(tmp_path / "audit"))
    mock_connection.undos.undoLabels = Mock(return_value=["Artist edit"])
    result = server.set_parameter(path, "nonexistent", 3)
    assert result["outcome"] == "not_applied"
    assert result["_transaction"]["transaction_result"] == "not_applied"
    assert "rollback_error" not in result and "retry_safe" not in result
    assert mock_connection.undos.performed_undos == 0


def test_bulk_edit_uses_named_undo_and_audit(mock_connection, tmp_path, monkeypatch):
    audit = tmp_path / "audit"
    monkeypatch.setenv("HOUDINI_MCP_TRANSACTION_AUDIT", str(audit))
    root = mock_connection.node("/obj")
    previous = list(root.children())
    perform = mock_connection.undos.performUndo

    def undo():
        perform()
        root._children[:] = previous

    monkeypatch.setattr(mock_connection.undos, "performUndo", undo)
    result = server.execute_code("hou.node('/obj').createNode('geo','mill')")
    assert result["status"] == "success", result
    assert root.children()[-1].name() == "mill"
    assert result["_transaction"]["transaction_result"] == "committed"
    assert server.undo_last_agent_action()["status"] == "success"
    assert root.children() == previous
    assert [json.loads(line)["result"] for line in audit.read_text().splitlines()] == [
        "committed",
        "undone",
    ]


def test_budget_exhaustion_never_authorizes_undo(mock_connection, monkeypatch, tmp_path):
    monkeypatch.setenv("HOUDINI_MCP_TRANSACTION_AUDIT", str(tmp_path / "audit"))
    manager = runtime.transaction_manager("localhost", 18811)
    manager.revision = lambda: "incomplete:budget"
    with manager.begin(["create_node"]):
        pass
    assert runtime.undo_last_agent_action("localhost", 18811)["status"] == "conflict"
    assert not mock_connection.undos.performed_undos
    with monkeypatch.context() as patch:
        patch.setattr("time.monotonic", Mock(side_effect=[0, 1]))
        assert scene_revision(mock_connection) == "incomplete:budget"


def test_node_type_hints_never_retry_creation(mock_connection, monkeypatch, tmp_path):
    monkeypatch.setenv("HOUDINI_MCP_TRANSACTION_AUDIT", str(tmp_path / "audit"))
    parent = mock_connection.node("/obj")
    parent.childTypeCategory = Mock()
    parent.childTypeCategory.return_value.nodeTypes.return_value = {
        "camera": None,
        "cam": None,
        "geo": None,
    }
    parent.createNode = Mock(side_effect=RuntimeError("Invalid node type name"))
    result = server.create_node("camra")
    assert result["suggestions"][0] == "camera"
    parent.createNode.assert_called_once()


def test_rpc_timeout_override(monkeypatch):
    connect = Mock(return_value=(None, None))
    monkeypatch.setattr(connection, "_do_connect", connect)
    monkeypatch.setenv("HOUDINI_RPC_TIMEOUT", "45")
    connection.connect()
    connect.assert_called_once_with("localhost", 18811, 45)
    monkeypatch.setenv("HOUDINI_RPC_TIMEOUT", "nan")
    with pytest.raises(ValueError):
        connection.connect()
