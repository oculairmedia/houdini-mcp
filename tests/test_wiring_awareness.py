from unittest.mock import Mock

import pytest

from houdini_mcp.tools import connect_nodes
from tests.conftest import MockHouNode


@pytest.mark.parametrize(
    "before,after,state",
    [
        ([], [], None),
        (["old"], ["old"], None),
        (["old"], [], None),
        (["old"], ["old", "broken input"], "new_errors"),
        (RuntimeError("unavailable"), [], "unknown"),
        ([], RuntimeError("unavailable"), "unknown"),
    ],
)
def test_destination_error_delta(mock_connection, before, after, state):
    src = MockHouNode(path="/obj/source", name="source")
    dst = MockHouNode(path="/obj/dest", name="dest")
    for node in (src, dst):
        mock_connection.add_node(node)
    dst.errors = Mock(side_effect=[before, after])
    dst.cook = Mock()
    result = connect_nodes(src.path(), dst.path())
    assert result["status"] == "success"
    assert dst.inputs()[0] is src
    assert result.get("diagnostics", {}).get("state") == state
    if state == "new_errors":
        assert result["diagnostics"]["findings"][0]["errors"] == ["broken input"]
    dst.cook.assert_not_called()


def test_downstream_change_in_diamond_with_cycle(mock_connection):
    src, dst, left, right, end = [
        MockHouNode(path="/obj/" + n, name=n) for n in ("src", "dst", "left", "right", "end")
    ]
    for node in (src, dst, left, right, end):
        mock_connection.add_node(node)
    left.setInput(0, dst)
    right.setInput(0, dst)
    end.setInput(0, left)
    end.setInput(1, right)
    left.setInput(1, end)
    end.errors = Mock(
        side_effect=lambda: ["old", "missing geometry"] if src in dst.inputs() else ["old"]
    )
    result = connect_nodes(src.path(), dst.path())
    assert result["diagnostics"]["findings"] == [
        {"node": end.path(), "count": 1, "errors": ["missing geometry"]}
    ]
    assert end.errors.call_count == 2


def test_post_write_disconnect_does_not_invite_retry(mock_connection, monkeypatch):
    src = MockHouNode(path="/obj/src", name="src")
    dst = MockHouNode(path="/obj/dst", name="dst")
    for node in (src, dst):
        mock_connection.add_node(node)
    dst.errors = Mock(side_effect=[[], TimeoutError("late")])
    disconnect = Mock()
    monkeypatch.setattr("houdini_mcp.tools._common.disconnect", disconnect)
    result = connect_nodes(src.path(), dst.path())
    assert dst.inputs()[0] is src
    assert result["retry_safe"] is False and result["outcome"] == "unknown"
    disconnect.assert_called_once()


def test_large_graph_reports_incomplete_inspection(mock_connection):
    src, *chain = [MockHouNode(path=f"/obj/n{i}", name=f"n{i}") for i in range(12)]
    for node in [src, *chain]:
        mock_connection.add_node(node)
    for i in range(1, len(chain)):
        chain[i].setInput(0, chain[i - 1])
    chain[9].errors = Mock()
    chain[-1].errors = Mock(side_effect=[[], ["output failed"]])
    diagnostics = connect_nodes(src.path(), chain[0].path())["diagnostics"]
    assert diagnostics["truncated"] and diagnostics["checked"] == 10
    assert diagnostics["findings"][0]["node"] == chain[-1].path()
    chain[9].errors.assert_not_called()


@pytest.mark.parametrize("depth", [17, 23, 31, 32, 50])
def test_long_chain_probes_are_bounded(mock_connection, depth):
    src, *chain = [MockHouNode(path=f"/obj/x{i}", name=f"x{i}") for i in range(depth + 2)]
    for node in [src, *chain]:
        mock_connection.add_node(node)
    for i in range(1, len(chain)):
        chain[i].setInput(0, chain[i - 1])
    end = chain[-1]
    end.errors = Mock(side_effect=[[], ["missing geometry"]])
    report = connect_nodes(src.path(), chain[0].path())["diagnostics"]
    assert report["checked"] == 10 and report["truncated"]
    if depth < 32:
        assert report["findings"][0]["node"] == end.path()
    else:
        assert report["state"] == "unknown"
        end.errors.assert_not_called()


@pytest.mark.parametrize("fault", ["split", "join", None])
def test_branch_interiors_are_checked_alongside_visible_outputs(mock_connection, fault):
    nodes = [MockHouNode(path=f"/obj/b{i}", name=f"b{i}") for i in range(16)]
    for node in nodes:
        node.setDisplayFlag(False)
        node.setRenderFlag(False)
        mock_connection.add_node(node)
    src, dst, *branches = nodes
    for node in branches[:7]:
        node.setInput(0, dst)
    split, left, right, join, display, render, other = branches[7:]
    split.setInput(0, branches[0])
    left.setInput(0, split)
    right.setInput(0, split)
    join.setInput(0, left)
    join.setInput(1, right)
    for node in (display, render, other):
        node.setInput(0, join)
    display.setDisplayFlag(True)
    render.setRenderFlag(True)
    for name, node in [("split", split), ("join", join), ("display", display), ("render", render)]:
        node.errors = Mock(side_effect=[["old"], ["old", "new"] if name == fault else ["old"]])
    report = connect_nodes(src.path(), dst.path())["diagnostics"]
    assert report["checked"] == 10 and report["truncated"]
    assert all(n.errors.call_count == 2 for n in (split, join, display, render))
    if fault:
        expected = split if fault == "split" else join
        assert report["findings"] == [{"node": expected.path(), "count": 1, "errors": ["new"]}]
    else:
        assert report["state"] == "unknown" and "findings" not in report


def test_flagged_outputs_win_over_other_branches():
    from houdini_mcp.tools.wiring import _downstream

    root = MockHouNode(path="/obj/root")
    children = [MockHouNode(path=f"/obj/out{i}") for i in range(14)]
    for child in children:
        child.setDisplayFlag(False)
        child.setRenderFlag(False)
        child.setInput(0, root)
    children[-1].setDisplayFlag(True)
    children[-2].setRenderFlag(True)
    selected, truncated = _downstream(root)
    assert truncated and len(selected) == 10
    assert all(child.path() in selected for child in children[-2:])
