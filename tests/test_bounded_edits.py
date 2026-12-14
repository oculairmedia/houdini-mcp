from unittest.mock import Mock

import pytest

from houdini_mcp import transaction_runtime as runtime
from houdini_mcp.adapters.revision import scene_revision
from houdini_mcp.tools.nodes import create_node
from houdini_mcp.tools.rendering import _bind_camera
from tests.conftest import MockHouNode


def test_scoped_edit_skips_unrelated_nodes_and_detects_target_change(
    mock_connection, monkeypatch, tmp_path
):
    monkeypatch.setenv("HOUDINI_MCP_TRANSACTION_AUDIT", str(tmp_path / "audit"))
    root = mock_connection.node("/obj")
    target = root.createNode("geo", "target")
    mock_connection.add_node(target)
    root.children = Mock(side_effect=AssertionError("whole-scene traversal"))
    result = runtime.run_transactional(
        "set_parameter",
        lambda: {"status": "success"},
        host="localhost",
        port=18811,
        affected_paths=[target.path()],
    )
    assert result["_transaction"]["revision_scope"] == "affected_paths"
    target.parm("tx").set(5)
    assert runtime.undo_last_agent_action("localhost", 18811)["status"] == "conflict"
    assert mock_connection.undos.performed_undos == 0
    root.children.assert_not_called()


def test_deleted_path_reuse_changes_signature(mock_connection):
    paths = ("/obj/gone",)
    before = scene_revision(mock_connection, paths)
    mock_connection.add_node(MockHouNode(path=paths[0]))
    assert scene_revision(mock_connection, paths) != before


@pytest.mark.parametrize(
    "failure", [TimeoutError("result expired"), RuntimeError("verification failed")]
)
def test_failed_verification_never_replays_write(mock_connection, monkeypatch, tmp_path, failure):
    monkeypatch.setenv("HOUDINI_MCP_TRANSACTION_AUDIT", str(tmp_path / "audit"))
    manager = runtime.transaction_manager("localhost", 18811)
    manager.scoped_revision = Mock(side_effect=failure)
    write = Mock(return_value={"status": "success"})
    result = runtime.run_transactional(
        "create_node", write, host="localhost", port=18811, affected_paths=["/obj"]
    )
    assert result["retry_safe"] is False and result["phase"] == "post_write_verification"
    assert manager.history[-1].result == "unknown_consistency"
    write.assert_called_once()
    assert manager.active is None


def test_only_new_node_moves(mock_connection):
    root = mock_connection.node("/obj")
    root.createNode = Mock(return_value=MockHouNode())
    root.createNode.return_value.moveToGoodPosition = Mock()
    assert create_node("geo")["status"] == "success"
    root.createNode.return_value.moveToGoodPosition.assert_called_once_with(
        move_inputs=False, move_outputs=False
    )


def test_camera_must_resolve_to_requested_node():
    rop, camera = Mock(), Mock()
    camera.path.return_value = "/obj/cam_detail"
    parm = rop.parm.return_value
    parm.evalAsNode.return_value = None
    with pytest.raises(ValueError, match="render cancelled"):
        _bind_camera(rop, camera)
    parm.evalAsNode.return_value = camera
    _bind_camera(rop, camera)
