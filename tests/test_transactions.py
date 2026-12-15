"""Transaction safety, policy coverage, checkpoints, conflicts, and audit tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from houdini_mcp.tools.transactions import (
    MUTATING_TOOL_POLICIES,
    TransactionConflict,
    TransactionManager,
    TransactionPolicy,
)

EXPECTED_MUTATING_TOOLS = {
    "assign_material",
    "capture_multiple_panes",
    "capture_pane_screenshot",
    "connect_nodes",
    "create_material",
    "create_network_box",
    "create_node",
    "create_render_node",
    "delete_node",
    "disconnect_node_input",
    "execute_code",
    "layout_children",
    "load_scene",
    "new_scene",
    "render_quad_view",
    "render_viewport",
    "reorder_inputs",
    "save_scene",
    "set_node_color",
    "set_node_flags",
    "set_node_position",
    "set_parameter",
    "set_render_settings",
}


def manager(mock_connection, tmp_path: Path, revision):
    return TransactionManager(
        mock_connection,
        revision,
        checkpoint_dir=tmp_path / "checkpoints",
        audit_path=tmp_path / "transactions.jsonl",
        checkpoint_retention=2,
    )


def test_every_mutating_tool_has_an_explicit_policy():
    assert set(MUTATING_TOOL_POLICIES) == EXPECTED_MUTATING_TOOLS
    assert all(isinstance(policy, TransactionPolicy) for policy in MUTATING_TOOL_POLICIES.values())


def test_revision_failure_releases_transaction_lock(mock_connection, tmp_path):
    def disconnected():
        raise ConnectionError("lost session")

    tx = manager(mock_connection, tmp_path, disconnected)
    with pytest.raises(ConnectionError), tx.begin(["create_node"]):
        pytest.fail("setup should have failed")
    assert tx.active is None
    assert not tx._transaction_lock.locked()


def test_failed_multistep_transaction_closes_group_then_undoes(mock_connection, tmp_path):
    revision = ["before"]
    tx_manager = manager(mock_connection, tmp_path, lambda: revision[0])

    with (
        pytest.raises(ValueError, match="step two"),
        tx_manager.begin(["create_node", "set_parameter"], affected_paths=["/obj/geo1"]),
    ):
        revision[0] = "mutated"
        raise ValueError("step two failed")

    assert mock_connection.undos.open_groups == []
    assert mock_connection.undos.performed_undos == 1
    assert tx_manager.history[-1].result == "rolled_back"
    assert tx_manager.active is None


def test_undo_refuses_intervening_human_edit(mock_connection, tmp_path):
    revision = ["before"]
    tx_manager = manager(mock_connection, tmp_path, lambda: revision[0])
    with tx_manager.begin(["set_parameter"], affected_paths=["/obj/geo1"]):
        revision[0] = "agent-after"

    revision[0] = "human-after"
    with pytest.raises(TransactionConflict, match="changed after"):
        tx_manager.undo_last_agent_action()
    assert mock_connection.undos.performed_undos == 0


def test_undo_last_agent_action_when_revision_matches(mock_connection, tmp_path):
    revision = ["before"]
    tx_manager = manager(mock_connection, tmp_path, lambda: revision[0])
    with tx_manager.begin(["set_node_position"], affected_paths=["/obj/geo1"]):
        revision[0] = "agent-after"

    record = tx_manager.undo_last_agent_action()
    assert record.result == "undone"
    assert mock_connection.undos.performed_undos == 1


def test_checkpoint_is_atomic_and_retention_bounded(mock_connection, tmp_path, monkeypatch):
    tx_manager = manager(mock_connection, tmp_path, lambda: "scene")

    def save_backup(path):
        Path(path).write_text("hip", encoding="utf-8")

    mock_connection.hipFile.saveAndBackup.side_effect = save_backup
    for index in range(5):
        with tx_manager.begin(
            ["load_scene"],
            policy=TransactionPolicy.CHECKPOINT_REQUIRED,
            affected_paths=[f"scene-{index}"],
        ):
            pass

    files = list((tmp_path / "checkpoints").glob("mcp-*.hip"))
    assert len(files) == 2
    assert not list((tmp_path / "checkpoints").glob("*.tmp"))


def test_external_side_effect_is_not_claimed_rolled_back(mock_connection, tmp_path):
    tx_manager = manager(mock_connection, tmp_path, lambda: "scene")
    with (
        pytest.raises(RuntimeError),
        tx_manager.begin(["save_scene"], affected_paths=["/tmp/output.hip"]) as tx,
    ):
        tx.add_external_side_effect("saved /tmp/output.hip")
        raise RuntimeError("post-render failure")

    record = tx_manager.history[-1]
    assert record.result == "failed"
    assert record.side_effects == ["saved /tmp/output.hip"]
    assert mock_connection.undos.performed_undos == 0


def test_audit_contains_attribution_paths_duration_and_result(mock_connection, tmp_path):
    tx_manager = manager(mock_connection, tmp_path, lambda: "rev")
    with tx_manager.begin(
        ["connect_nodes"],
        affected_paths=["/obj/a", "/obj/b"],
        caller="mcp-agent",
        session_id="session-42",
    ):
        pass

    row = json.loads((tmp_path / "transactions.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert row["transaction_id"]
    assert row["caller"] == "mcp-agent"
    assert row["session_id"] == "session-42"
    assert row["tools"] == ["connect_nodes"]
    assert row["affected_paths"] == ["/obj/a", "/obj/b"]
    assert row["duration_ms"] >= 0
    assert row["result"] == "committed"


def test_policy_uses_most_conservative_tool(mock_connection, tmp_path):
    tx_manager = manager(mock_connection, tmp_path, lambda: "rev")
    tx = tx_manager.begin(["create_node", "save_scene"])
    assert tx.record.policy == TransactionPolicy.EXTERNAL_SIDE_EFFECT


def test_rollback_failure_is_audited_as_unknown_consistency(mock_connection, tmp_path):
    tx_manager = manager(mock_connection, tmp_path, lambda: "rev")
    mock_connection.undos.performUndo = lambda: (_ for _ in ()).throw(RuntimeError("undo failed"))
    with pytest.raises(RuntimeError, match="undo failed"), tx_manager.begin(["create_node"]):
        raise ValueError("body failed")
    assert tx_manager.history[-1].result == "unknown_consistency"
    assert tx_manager.history[-1].rollback_error == "undo failed"


def test_undo_refuses_when_agent_label_is_not_stack_top(mock_connection, tmp_path):
    revision = ["before"]
    tx_manager = manager(mock_connection, tmp_path, lambda: revision[0])
    with tx_manager.begin(["set_parameter"]):
        revision[0] = "after"
    mock_connection.undos.closed_groups.append("Human edit")
    with pytest.raises(TransactionConflict, match="not the next undo"):
        tx_manager.undo_last_agent_action()
    assert mock_connection.undos.performed_undos == 0


def test_failed_tool_never_undoes_artist_edit(mock_connection, tmp_path, monkeypatch):
    tx = manager(mock_connection, tmp_path, lambda: "rev")
    monkeypatch.setattr(mock_connection.undos, "undoLabels", lambda: ["Artist edit"])
    with pytest.raises(TransactionConflict), tx.begin(["create_node"]):
        raise ValueError("no edit")
    assert mock_connection.undos.performed_undos == 0
    assert tx.history[-1].result == "unknown_consistency"


def test_failed_label_read_blocks_older_undo(mock_connection, tmp_path, monkeypatch):
    tx = manager(mock_connection, tmp_path, lambda: "scene")
    with tx.begin(["create_node"]) as first:
        pass

    def unavailable():
        raise TimeoutError("label read failed")

    monkeypatch.setattr(mock_connection.undos, "undoLabels", unavailable)
    with pytest.raises(TimeoutError), tx.begin(["create_node"]) as second:
        pass
    assert tx.history[-1] is second.record
    assert second.record.result == "unknown_consistency"
    monkeypatch.setattr(mock_connection.undos, "undoLabels", lambda: [first.record.undo_label])
    with pytest.raises(TransactionConflict, match="unverified"):
        tx.undo_last_agent_action()
    assert mock_connection.undos.performed_undos == 0


def test_missing_label_blocks_undo_of_previous_edit(mock_connection, tmp_path, monkeypatch):
    tx = manager(mock_connection, tmp_path, lambda: "scene")
    with tx.begin(["create_node"]) as edit:
        pass
    monkeypatch.setattr(mock_connection.undos, "undoLabels", lambda: [edit.record.undo_label])
    with tx.begin(["layout_children"]) as empty:
        pass
    assert empty.record.result == "no_undo_entry"
    with pytest.raises(TransactionConflict, match="unverified"):
        tx.undo_last_agent_action()
    assert mock_connection.undos.performed_undos == 0


def test_failed_group_close_releases_lock(mock_connection, tmp_path, monkeypatch):
    from unittest.mock import MagicMock

    tx = manager(mock_connection, tmp_path, lambda: "revision")
    group = MagicMock()
    group.__exit__.side_effect = RuntimeError("close failed")
    monkeypatch.setattr(mock_connection.undos, "group", lambda _label: group)
    with pytest.raises(RuntimeError, match="close failed"), tx.begin(["create_node"]):
        pass
    assert tx.history[-1].result == "unknown_consistency"
    assert not tx._transaction_lock.locked()
    assert tx.active is None


def test_undo_rejects_empty_history_and_external_actions(mock_connection, tmp_path):
    tx = manager(mock_connection, tmp_path, lambda: "revision")
    with pytest.raises(TransactionConflict, match="No committed"):
        tx.undo_last_agent_action()
    with tx.begin(["save_scene"]):
        pass
    with pytest.raises(TransactionConflict, match="not Houdini-undoable"):
        tx.undo_last_agent_action()
    assert mock_connection.undos.performed_undos == 0


def test_undo_never_runs_while_group_is_open(mock_connection, tmp_path):
    tx_manager = manager(mock_connection, tmp_path, lambda: "rev")
    with tx_manager.begin(["create_node"]), pytest.raises(TransactionConflict, match="active"):
        tx_manager.undo_last_agent_action()
    assert mock_connection.undos.performed_undos == 0
