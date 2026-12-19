"""MCP boundary integration tests for scene transactions."""

from __future__ import annotations

import pytest

from houdini_mcp import server
from houdini_mcp.transaction_runtime import reset_transaction_runtime, transaction_manager


def test_replaced_proxy_resets_manager_at_same_endpoint(monkeypatch):
    from houdini_mcp import transaction_runtime as runtime

    proxy = object()
    monkeypatch.setattr(runtime, "ensure_connected", lambda _host, _port: proxy)
    first = transaction_manager("localhost", 18811)
    assert transaction_manager("localhost", 18811) is first
    proxy = object()
    second = transaction_manager("localhost", 18811)
    assert second is not first and second.hou is proxy
    reset_transaction_runtime()


def test_revision_tracks_source_output_and_network_boxes(mock_connection):
    from unittest.mock import Mock

    from houdini_mcp.adapters.revision import scene_revision

    root = mock_connection.node("/obj")
    source = root.createNode("geo", "source")
    sink = root.createNode("geo", "sink")
    sink.setInput(0, source, 0)
    before = scene_revision(mock_connection)
    sink.setInput(0, source, 1)
    rewired = scene_revision(mock_connection)
    assert before != rewired
    box = Mock()
    box.name.return_value = "group"
    box.comment.return_value = "Group"
    box.nodes.return_value = [sink]
    root.networkBoxes = lambda: [box]
    assert rewired != scene_revision(mock_connection)


def test_leaf_sop_does_not_enumerate_network_boxes(mock_connection):
    from unittest.mock import Mock

    from houdini_mcp.adapters.revision import scene_revision

    leaf = mock_connection.node("/obj").createNode("geo", "fixture").createNode("null", "leaf")
    leaf.isNetwork = lambda: False
    leaf.networkBoxes = Mock(side_effect=RuntimeError("not a network"))
    assert scene_revision(mock_connection)
    leaf.networkBoxes.assert_not_called()


def test_layout_does_not_change_revision(mock_connection):
    from houdini_mcp.adapters.revision import scene_revision

    node = mock_connection.node("/obj")
    before = scene_revision(mock_connection)
    node.position = lambda: (30, 42)
    assert scene_revision(mock_connection) == before


def test_concurrent_writes_and_undo(mock_connection, monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from houdini_mcp import transaction_runtime as runtime

    monkeypatch.setenv("HOUDINI_MCP_TRANSACTION_AUDIT", str(tmp_path / "audit"))
    entered, release, waiting, second = (Event() for _ in range(4))

    def first():
        entered.set()
        assert release.wait(5)
        return {"status": "success"}

    def write(operation):
        return runtime.run_transactional("create_node", operation, host="localhost", port=18811)

    def other():
        waiting.set()
        return write(lambda: second.set() or {"status": "success"})

    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(write, first)
        try:
            assert entered.wait(3)
            b = pool.submit(other)
            assert waiting.wait(3)
            assert runtime.undo_last_agent_action("localhost", 18811)["status"] == "conflict"
            assert not second.wait(0.1)
        finally:
            release.set()
        assert a.result()["status"] == b.result()["status"] == "success"
    assert second.is_set()
    assert mock_connection.undos.performed_undos == 0


def test_classic_rpc_needs_no_plugin(mock_connection):
    import rpyc

    from houdini_mcp import transaction_runtime as runtime

    with rpyc.classic.connect_thread() as connection:
        reader = runtime._revision_reader(connection)
        assert reader(mock_connection) == runtime.scene_revision(mock_connection)


def test_missing_rpc_capabilities_block_operation(mock_connection, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from houdini_mcp import transaction_runtime as runtime

    connection = SimpleNamespace(execute=Mock(), modules={})
    monkeypatch.setattr(runtime, "get_connection", lambda: connection)
    operation = Mock()
    result = runtime.run_transactional("create_node", operation, host="localhost", port=18811)
    assert result["status"] == "error"
    assert "hrpyc" in result["message"]
    operation.assert_not_called()
    connection.execute.assert_not_called()


def test_transport_loss_resets_write_and_undo(monkeypatch):
    from unittest.mock import Mock

    from houdini_mcp import transaction_runtime as runtime

    disconnect = Mock()
    monkeypatch.setattr("houdini_mcp.tools._common.disconnect", disconnect)
    monkeypatch.setattr(runtime, "ensure_connected", Mock(side_effect=EOFError("lost")))
    operation = Mock()
    for result in (
        runtime.undo_last_agent_action("localhost", 18811),
        runtime.run_transactional("create_node", operation, host="localhost", port=18811),
    ):
        assert result["error_type"] == "connection_error"
        assert result["retry_safe"] is False
    assert disconnect.call_count == 2
    operation.assert_not_called()


def test_unreadable_parameter_differs_from_literal_value(mock_connection, monkeypatch):
    from unittest.mock import Mock

    from houdini_mcp.adapters.revision import scene_revision

    parm = Mock()
    parm.name.return_value = "value"
    monkeypatch.setattr(mock_connection.node("/obj"), "parms", lambda: [parm])
    monkeypatch.setattr(mock_connection, "OperationFailed", ValueError, raising=False)
    parm.rawValue.side_effect = ValueError("unreadable")
    unread = scene_revision(mock_connection)
    parm.rawValue.side_effect = None
    parm.rawValue.return_value = ""
    assert scene_revision(mock_connection) != unread


def test_nested_write_returns_conflict_without_running_operation():
    from unittest.mock import Mock

    from houdini_mcp import transaction_runtime as runtime

    operation = Mock()
    with runtime._exclusive(wait=True, operation="outer"):
        result = runtime.run_transactional("create_node", operation, host="localhost", port=18811)
    assert result["error"] == "transaction_conflict"
    operation.assert_not_called()


def test_failed_write_without_matching_undo_entry_preserves_error(
    mock_connection, monkeypatch, tmp_path
):
    from houdini_mcp import transaction_runtime as runtime

    monkeypatch.setenv("HOUDINI_MCP_TRANSACTION_AUDIT", str(tmp_path / "audit"))
    for labels in ([], ["Artist edit"]):
        monkeypatch.setattr(mock_connection.undos, "undoLabels", lambda labels=labels: labels)
        result = runtime.run_transactional(
            "create_node",
            lambda: {"status": "error", "message": "failed edit", "error": "tool_failure"},
            host="localhost",
            port=18811,
        )
        assert result["message"] == "failed edit" and result["error"] == "tool_failure"
        assert result["outcome"] == "unknown_consistency" and result["retry_safe"] is False
        assert result["transaction_aborted"] and result["rollback_error"]
        assert mock_connection.undos.performed_undos == 0


def call_tool(tool, *args, **kwargs):
    """Call through FastMCP's FunctionTool or the raw function used by tests.

    The randomized full suite imports server under both the real decorator and a
    monkeypatched identity decorator, so module-level wrappers legitimately have
    either shape depending on test order.
    """
    return getattr(tool, "fn", tool)(*args, **kwargs)


def tool_source(tool):
    import inspect

    return inspect.getsource(getattr(tool, "fn", tool))


def test_create_node_wrapper_returns_transaction_metadata(mock_connection, monkeypatch, tmp_path):
    reset_transaction_runtime()
    monkeypatch.setenv("HOUDINI_MCP_TRANSACTION_AUDIT", str(tmp_path / "audit.jsonl"))

    result = call_tool(server.create_node, "geo", name="transaction_geo")

    assert result["status"] == "success"
    assert result["node_path"] == "/obj/transaction_geo"
    metadata = result["_transaction"]
    assert metadata["transaction_id"]
    assert metadata["transaction_policy"] == "undoable"
    assert metadata["transaction_result"] == "committed"
    assert metadata["affected_paths"] == ["/obj", "/obj/transaction_geo"]
    assert metadata["scene_revision_before"] != metadata["scene_revision_after"]
    assert mock_connection.undos.closed_groups == [f"Houdini MCP {metadata['transaction_id']}"]


def test_parameter_wrapper_is_one_named_undo_action(mock_connection, monkeypatch, tmp_path):
    from tests.conftest import MockHouNode

    reset_transaction_runtime()
    monkeypatch.setenv("HOUDINI_MCP_TRANSACTION_AUDIT", str(tmp_path / "audit.jsonl"))
    node = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo", params={"tx": 0.0})
    mock_connection.add_node(node)

    result = call_tool(server.set_parameter, "/obj/geo1", "tx", 4.0)

    assert result["status"] == "success"
    assert node._params["tx"] == 4.0
    assert len(mock_connection.undos.closed_groups) == 1
    assert result["_transaction"]["affected_paths"] == ["/obj/geo1"]


def test_undo_wrapper_refuses_intervening_scene_edit(mock_connection, monkeypatch, tmp_path):
    reset_transaction_runtime()
    monkeypatch.setenv("HOUDINI_MCP_TRANSACTION_AUDIT", str(tmp_path / "audit.jsonl"))
    call_tool(server.create_node, "geo", name="agent_geo")
    # Simulate a human edit that changes both revision and undo stack top.
    mock_connection.node("/obj").createNode("geo", "human_geo")
    mock_connection.undos.closed_groups.append("Human edit")

    result = call_tool(server.undo_last_agent_action)

    assert result["status"] == "conflict"
    assert result["error"] == "transaction_conflict"
    assert mock_connection.undos.performed_undos == 0


def test_undo_wrapper_succeeds_when_agent_action_is_stack_top(
    mock_connection, monkeypatch, tmp_path
):
    reset_transaction_runtime()
    monkeypatch.setenv("HOUDINI_MCP_TRANSACTION_AUDIT", str(tmp_path / "audit.jsonl"))
    created = call_tool(server.create_node, "geo", name="agent_geo")

    result = call_tool(server.undo_last_agent_action)

    assert result["status"] == "success"
    assert result["_transaction"]["transaction_id"] == created["_transaction"]["transaction_id"]
    assert result["_transaction"]["transaction_result"] == "undone"
    assert mock_connection.undos.performed_undos == 1


def test_error_result_is_not_recorded_as_committed(mock_connection, monkeypatch, tmp_path):
    reset_transaction_runtime()
    monkeypatch.setenv("HOUDINI_MCP_TRANSACTION_AUDIT", str(tmp_path / "audit.jsonl"))

    result = call_tool(server.create_node, "geo", parent_path="/missing")

    # Missing parent is rejected before any write, so nothing is rolled back.
    assert result["status"] == "error" and result["outcome"] == "not_applied"
    manager = transaction_manager("localhost", 18811)
    assert manager.history[-1].result == "not_applied"
    assert mock_connection.undos.performed_undos == 0
    assert not any(record.result == "committed" for record in manager.history)

    failed = server_run_failed_write()
    assert failed["transaction_aborted"] is True
    assert manager.history[-1].result == "rolled_back"


def server_run_failed_write():
    from houdini_mcp import transaction_runtime as runtime

    return runtime.run_transactional(
        "create_node",
        lambda: {"status": "error", "message": "write failed"},
        host="localhost",
        port=18811,
    )


def test_material_parameter_change_affects_scene_revision(mock_connection, monkeypatch, tmp_path):
    from tests.conftest import MockHouNode

    reset_transaction_runtime()
    monkeypatch.setenv("HOUDINI_MCP_TRANSACTION_AUDIT", str(tmp_path / "audit.jsonl"))
    mat_context = MockHouNode(path="/mat", name="mat", node_type="matnet")
    mock_connection.add_node(mat_context)

    result = call_tool(
        server.create_material,
        "principledshader",
        "revision_mat",
        "/mat",
        {"metallic": 1.0},
    )

    assert result["status"] == "success"
    assert (
        result["_transaction"]["scene_revision_before"]
        != result["_transaction"]["scene_revision_after"]
    )


def test_checkpoint_entry_failure_releases_runtime_lock(mock_connection, monkeypatch, tmp_path):
    """A checkpoint failure must not deadlock the next MCP mutation."""
    import pytest

    from houdini_mcp.transaction_runtime import transaction_manager

    reset_transaction_runtime()
    monkeypatch.setenv("HOUDINI_MCP_TRANSACTION_AUDIT", str(tmp_path / "audit.jsonl"))
    manager = transaction_manager("localhost", 18811)
    mock_connection.hipFile.saveAndBackup.side_effect = RuntimeError("checkpoint failed")

    with pytest.raises(RuntimeError, match="checkpoint failed"), manager.begin(["new_scene"]):
        pass

    assert manager.active is None
    # If the transaction-wide lock leaked, this call blocks forever in CI.
    result = call_tool(server.create_node, "geo", name="after_checkpoint_failure")
    assert result["status"] == "success"


def test_core_mutating_wrappers_are_transactional():
    """Static gate: core undoable wrappers may not bypass the runtime helper."""
    from houdini_mcp.tools.transactions import MUTATING_TOOL_POLICIES

    excluded = {
        "capture_multiple_panes",
        "capture_pane_screenshot",
        "create_render_node",
        "execute_code",
        "load_scene",
        "new_scene",
        "render_quad_view",
        "render_viewport",
        "save_scene",
        "set_render_settings",
    }
    names = {
        "create_node",
        "delete_node",
        "set_parameter",
        "patch_parameter_lines",
        "connect_nodes",
        "disconnect_node_input",
        "set_node_flags",
        "reorder_inputs",
        "create_material",
        "assign_material",
        "layout_children",
        "set_node_color",
        "set_parameters",
        "set_node_position",
        "create_network_box",
    }
    assert not names & excluded
    assert names | excluded == set(MUTATING_TOOL_POLICIES)
    missing = {
        name for name in names if "run_transactional" not in tool_source(getattr(server, name))
    }
    assert not missing, f"Mutating wrappers bypass transaction runtime: {sorted(missing)}"


@pytest.mark.parametrize(
    "name,args",
    [
        ("set_parameter", ("/obj/missing", "tx", 1.0)),
        ("set_parameter", ("/obj/geo1", "missing", 1.0)),
        ("delete_node", ("/obj/missing",)),
        ("connect_nodes", ("/obj/missing", "/obj/geo1")),
    ],
)
def test_prewrite_validation_is_not_applied(mock_connection, monkeypatch, tmp_path, name, args):
    """A2: rejected requests must stay retry-safe even with an artist undo entry on top."""
    from tests.conftest import MockHouNode

    reset_transaction_runtime()
    monkeypatch.setenv("HOUDINI_MCP_TRANSACTION_AUDIT", str(tmp_path / "audit.jsonl"))
    mock_connection.add_node(
        MockHouNode(path="/obj/geo1", name="geo1", node_type="geo", params={"tx": 0.0})
    )
    monkeypatch.setattr(mock_connection.undos, "undoLabels", lambda: ["Artist edit"])
    result = call_tool(getattr(server, name), *args)
    assert result["status"] == "error" and result["outcome"] == "not_applied"
    assert "retry_safe" not in result and "rollback_error" not in result
    assert result["_transaction"]["transaction_result"] == "not_applied"
    assert mock_connection.undos.performed_undos == 0
