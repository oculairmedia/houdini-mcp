"""PR #60: run alone against a fresh, disposable Houdini GUI with undo enabled.

Run one case per fresh GUI: select with -k create or -k parameter.
Launch only that Houdini process with HOUDINI_WINDMILL_TOKEN set to a fresh UUID.
Give pytest the same token, HOUDINI_WINDMILL_HOST (literal IPv4 address),
HOUDINI_WINDMILL_PORT (non-default hrpyc port), and HOUDINI_WINDMILL_LIVE=1.
Discard the session afterwards: even fixture cleanup changes the undo history.
"""

import os
from ipaddress import IPv4Address
from uuid import UUID

import pytest


@pytest.mark.integration
@pytest.mark.skipif(os.getenv("HOUDINI_WINDMILL_LIVE") != "1", reason="disposable Houdini only")
@pytest.mark.parametrize("operation", ["create", "parameter"])
def test_live_windmill_undo(monkeypatch, tmp_path, operation):
    from houdini_mcp import connection, server, transaction_runtime

    host = str(IPv4Address(os.environ["HOUDINI_WINDMILL_HOST"]))
    port = int(os.environ["HOUDINI_WINDMILL_PORT"])
    token = os.environ["HOUDINI_WINDMILL_TOKEN"]
    if host == "100.81.139.20" or port == 18811 or not 1024 <= port <= 65535:
        pytest.fail("Refusing artist host or non-dedicated port")
    if UUID(token).version != 4 or connection.get_connection() is not None:
        pytest.fail("Require a fresh UUID4 and an isolated test process")

    monkeypatch.setattr(server, "HOUDINI_HOST", host)
    monkeypatch.setattr(server, "HOUDINI_PORT", port)
    monkeypatch.setenv("HOUDINI_MCP_TRANSACTION_AUDIT", str(tmp_path / "audit"))
    try:
        hou = connection.ensure_connected(host, port)
        if hou.getenv("HOUDINI_WINDMILL_TOKEN") != token:
            pytest.fail("Endpoint did not confirm disposable session")
        if not hou.isUIAvailable() or not hou.undos.areEnabled():
            pytest.fail("Require a disposable GUI with undo enabled")
        if not hou.hipFile.isNewFile() or hou.hipFile.hasUnsavedChanges():
            pytest.fail("Require a fresh, unchanged scene")
        for manager in hou.node("/").children():
            if manager.children():
                pytest.fail(f"Nonempty scene at {manager.path()}")

        fixture = hou.node("/obj").createNode("null", "windmill_undo_fixture")
        try:
            path = fixture.path()
            before = fixture.parm("tx").eval()
            labels = tuple(hou.undos.undoLabels())
            created_path = "/obj/windmill_undo_geo"
            assert hou.node(created_path) is None
            code = (
                "hou.node('/obj').createNode('geo', 'windmill_undo_geo')"
                if operation == "create"
                else f"hou.node({path!r}).parm('tx').set({before + 3.5})"
            )
            edited = server.execute_code(code)
            assert edited["status"] == "success", edited
            receipt = edited["_transaction"]
            assert receipt["transaction_result"] == "committed"
            transaction_id = receipt["transaction_id"]
            assert hou.undos.undoLabels()[0] == f"Houdini MCP {transaction_id}"
            if operation == "create":
                assert hou.node(created_path) is not None
            else:
                assert hou.node(path).parm("tx").eval() == before + 3.5

            undone = server.undo_last_agent_action()
            assert undone["status"] == "success", undone
            assert undone["_transaction"]["transaction_id"] == transaction_id
            assert undone["_transaction"]["transaction_result"] == "undone"
            assert hou.node(created_path) is None
            assert hou.node(path).parm("tx").eval() == before
            assert tuple(hou.undos.undoLabels()) == labels
        finally:
            fixture.destroy()
    finally:
        transaction_runtime.reset_transaction_runtime()
        connection.disconnect()
