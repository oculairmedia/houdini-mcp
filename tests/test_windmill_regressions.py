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


@pytest.mark.parametrize("message", ["ok", "x" * 5000])
def test_capped_undo_receipt(message):
    from houdini_mcp.core.responses import apply_response_cap

    safety = {
        "retry_safe": False,
        "undo_available": False,
        "undo_warning": "Inspect the scene before retrying.",
        "outcome": "no_undo_entry",
    }
    data = dict(status="success", stdout="x" * 5000, message=message, **safety)
    capped = apply_response_cap(data, 1024)
    assert capped["_truncated"]
    assert safety.items() <= capped.items()


def test_untracked_bulk_edit_blocks_older_undo(mock_connection, tmp_path, monkeypatch):
    monkeypatch.setenv("HOUDINI_MCP_TRANSACTION_AUDIT", str(tmp_path / "audit"))
    assert server.execute_code("hou.node('/obj').createNode('geo','first')")["status"] == "success"
    previous = list(mock_connection.undos.undoLabels())
    assert previous
    monkeypatch.setattr(mock_connection.undos, "undoLabels", lambda: previous)
    result = server.execute_code("hou.node('/obj').createNode('geo','second')")
    assert result["retry_safe"] is False and result["undo_available"] is False
    assert result["undo_warning"]
    assert server.undo_last_agent_action()["status"] == "conflict"
    assert mock_connection.undos.performed_undos == 0


def test_disabled_undo_blocks_bulk_before_execution(mock_connection, monkeypatch):
    monkeypatch.setattr(mock_connection.undos, "areEnabled", lambda: False, raising=False)
    root = mock_connection.node("/obj")
    before = list(root.children())
    result = server.execute_code("hou.node('/obj').createNode('geo','untracked')")
    assert result["status"] == "error"
    assert result["outcome"] == "not_applied"
    assert root.children() == before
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


def test_replaced_session_blocks_bulk(mock_connection):
    with (
        pytest.raises(runtime.TransactionConflict, match="Connection replaced"),
        runtime.bulk_execution("localhost", 18811, object(), {}),
    ):
        pytest.fail("ran on a different session")


def test_bulk_exception_is_not_retry_safe(mock_connection, tmp_path, monkeypatch):
    monkeypatch.setenv("HOUDINI_MCP_TRANSACTION_AUDIT", str(tmp_path / "audit"))
    result = server.execute_code("raise ValueError('fixture failure')")
    assert result["status"] == "error"
    assert result["retry_safe"] is False
    assert result["outcome"] == result["_transaction"]["transaction_result"]


@pytest.mark.parametrize("steps", [2, 3])
def test_budget_expires_during_traversal(monkeypatch, steps):
    hou = Mock()
    hou.node.return_value.children.return_value = []
    hou.node.return_value.parms.return_value = [Mock()]
    with monkeypatch.context() as patch:
        patch.setattr("time.monotonic", Mock(side_effect=[0] * steps + [1]))
        assert scene_revision(hou) == "incomplete:budget"
    hou.node.return_value.parms.return_value[0].rawValue.assert_not_called()


@pytest.mark.parametrize("failure", [None, RuntimeError("category unavailable")])
def test_unavailable_hints_preserve_validation_error(
    mock_connection, monkeypatch, tmp_path, failure
):
    monkeypatch.setenv("HOUDINI_MCP_TRANSACTION_AUDIT", str(tmp_path / "audit"))
    parent = mock_connection.node("/obj")
    parent.childTypeCategory = Mock(side_effect=failure)
    parent.childTypeCategory.return_value.nodeTypes.return_value = {}
    parent.createNode = Mock(side_effect=RuntimeError("Invalid node type name"))
    result = server.create_node("camra")
    assert result["outcome"] == "not_applied"
    assert "suggestions" not in result
    parent.createNode.assert_called_once()


@pytest.mark.parametrize("stage", ["creation", "hints", "permission"])
def test_creation_errors_are_not_type_suggestions(mock_connection, stage):
    from houdini_mcp.tools.nodes import create_node

    parent = mock_connection.node("/obj")
    failure = PermissionError("locked") if stage == "permission" else EOFError("disconnected")
    parent.createNode = Mock(
        side_effect=RuntimeError("Invalid node type") if stage == "hints" else failure
    )
    parent.childTypeCategory = Mock(side_effect=failure)
    with pytest.raises(type(failure)) as caught:
        create_node.__wrapped__("camra")
    assert caught.value is failure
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
    connection.connect(sync_timeout=12)
    connect.assert_called_with("localhost", 18811, 12)
