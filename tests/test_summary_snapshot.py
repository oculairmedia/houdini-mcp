import builtins
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from houdini_mcp import connection
from houdini_mcp.tools import code, get_geo_summary


def test_summary_single_snapshot(monkeypatch):
    hou = Mock(undos=None)
    node = hou.node.return_value
    node.needsToCook.return_value = False
    node.errors.return_value = ()
    frozen = node.geometry.return_value.freeze.return_value
    frozen.intrinsicValue.return_value = 7
    monkeypatch.setattr(code, "ensure_connected", lambda *_: hou)
    snapshots = []

    def remote_exec(source, ns):
        exec(source, ns)
        inspect_geometry = ns["inspect_geometry"]

        def record(hou, paths, compact, snapshot):
            snapshots.append(snapshot)
            assert callable(inspect_geometry)
            return (
                '{"parts":{"/obj/test/out":{"status":"pass","whole_node_reverse":"keep_winding"}}}'
            )

        ns["inspect_geometry"] = record

    remote = SimpleNamespace(builtin=SimpleNamespace(dict=builtins.dict, exec=remote_exec))
    monkeypatch.setattr(connection, "get_connection", lambda: remote)
    result = get_geo_summary("/obj/test/out", 0, False, False)
    assert result["status"] == "success", result
    assert result["point_count"] == 7
    assert result["geometry_health"]["status"] == "pass"
    assert snapshots == [frozen]
    hou.node.assert_called_once_with("/obj/test/out")
    node.geometry.assert_called_once_with()
    node.geometry.return_value.freeze.assert_called_once_with()
    node.cook.assert_not_called()


@pytest.mark.parametrize("raised", [True, False])
def test_failed_cook_never_certifies_cached_geometry(monkeypatch, raised):
    hou = Mock(undos=None)
    node = hou.node.return_value
    node.needsToCook.return_value = raised
    if raised:
        node.cook.side_effect = RuntimeError("cook failed")
    node.errors.return_value = () if raised else ("SOP error",)
    node.geometry.return_value.freeze.return_value.intrinsicValue.return_value = 7
    monkeypatch.setattr(code, "ensure_connected", lambda *_: hou)
    inspect_snapshot = Mock(return_value={"status": "pass"})
    monkeypatch.setattr("houdini_mcp.tools.geometry._snapshot_health", inspect_snapshot)
    result = get_geo_summary("/obj/test/out", 0, False, False)
    assert result["point_count"] == 7
    assert result["cook_state"] == "failed"
    assert result["geometry_health"]["status"] == "unknown"
    assert result["geometry_health"]["whole_node_reverse"] == "do_not_reverse"
    inspect_snapshot.assert_not_called()
