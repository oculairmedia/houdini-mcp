"""Bounded transaction properties against the Linux mock boundary."""

import json
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from houdini_mcp import transaction_runtime as runtime
from houdini_mcp.tools.transactions import TransactionManager


@settings(
    max_examples=20,
    derandomize=True,
    deadline=None,
    database=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(details=st.lists(st.text(alphabet="abc012", max_size=12), max_size=6))
def test_partial_results_abort_without_losing_details(mock_connection, monkeypatch, details):
    with TemporaryDirectory() as directory:
        runtime.reset_transaction_runtime()
        # Hypothesis reuses fixtures; isolate the mock's cumulative undo counters.
        monkeypatch.setattr(mock_connection, "undos", type(mock_connection.undos)())
        monkeypatch.setenv("HOUDINI_MCP_TRANSACTION_AUDIT", str(Path(directory) / "audit"))
        payload = {"status": "partial", "details": details}
        result = runtime.run_transactional(
            "create_node", lambda: payload.copy(), host="localhost", port=18811
        )
        assert result == {**payload, "transaction_aborted": True}
        manager = runtime.transaction_manager("localhost", 18811)
        assert manager.history[-1].result == "rolled_back"
        assert manager.active is None
        runtime.reset_transaction_runtime()


@settings(max_examples=30, derandomize=True, deadline=None, database=None)
@given(actions=st.lists(st.booleans(), min_size=1, max_size=16))
def test_noop_audit_entries_do_not_shadow_real_undo(actions):
    class Undos:
        def __init__(self):
            self.labels = []
            self.changed = False

        @contextmanager
        def group(self, label):
            self.changed = False
            yield
            if self.changed:
                self.labels.insert(0, label)

        def undoLabels(self):
            return self.labels

        def performUndo(self):
            self.labels.pop(0)

    from types import SimpleNamespace

    with TemporaryDirectory() as directory:
        undos = Undos()
        manager = TransactionManager(
            SimpleNamespace(undos=undos),
            lambda: "stable",
            checkpoint_dir=Path(directory),
            audit_path=Path(directory) / "audit",
        )
        expected = []
        for changed in actions:
            with manager.begin(["create_node"]) as transaction:
                undos.changed = changed
            assert transaction.record.result == ("committed" if changed else "no_undo_entry")
            if changed:
                expected.append(transaction.record.transaction_id)
            else:
                expected.clear()
        for transaction_id in reversed(expected):
            assert manager.undo_last_agent_action().transaction_id == transaction_id
        rows = [json.loads(line) for line in manager.audit_path.read_text().splitlines()]
        assert len(rows) == len(actions) + len(expected)
        assert [row["result"] for row in rows[: len(actions)]] == [
            "committed" if changed else "no_undo_entry" for changed in actions
        ]
        assert all(row["result"] == "undone" for row in rows[len(actions) :])
        assert len(undos.labels) == sum(actions) - len(expected)
