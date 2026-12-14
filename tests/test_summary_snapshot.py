import builtins
from types import SimpleNamespace
from unittest.mock import Mock

from houdini_mcp import connection
from houdini_mcp.tools import code, get_geo_summary


def test_summary_single_snapshot(monkeypatch):
    hou = Mock(undos=None)
    node = hou.node.return_value
    node.needsToCook.return_value = False
    frozen = node.geometry.return_value.freeze.return_value
    frozen.intrinsicValue.return_value = 7
    monkeypatch.setattr(code, "ensure_connected", lambda *_: hou)
    snapshots = []

    def remote_exec(source, ns):
        exec(source, ns)
        inspect_geometry = ns["inspect_geometry"]

        def record(hou, paths, compact, snapshot):
            snapshots.append(snapshot)
            return inspect_geometry(hou, paths, compact, snapshot)

        ns["inspect_geometry"] = record

    remote = SimpleNamespace(builtin=SimpleNamespace(dict=builtins.dict, exec=remote_exec))
    monkeypatch.setattr(connection, "get_connection", lambda: remote)
    result = get_geo_summary("/obj/test/out", 0, False, False)
    assert result["status"] == "success", result
    assert result["point_count"] == 7
    assert result["geometry_health"]["whole_node_reverse"] == "do_not_reverse"
    assert snapshots == [frozen]
    hou.node.assert_called_once_with("/obj/test/out")
    node.geometry.assert_called_once_with()
    node.geometry.return_value.freeze.assert_called_once_with()
    node.cook.assert_not_called()
