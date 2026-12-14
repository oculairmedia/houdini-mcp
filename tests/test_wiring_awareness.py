from unittest.mock import Mock

import pytest

from houdini_mcp.tools import connect_nodes, disconnect_node_input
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


@pytest.mark.parametrize("dirty", [True, False])
def test_pending_cook_is_not_fresh_evidence(mock_connection, dirty):
    src, dst, out = [MockHouNode(path=f"/obj/{n}", name=n) for n in ("src", "dst", "out")]
    for node in (src, dst, out):
        mock_connection.add_node(node)
    out.setInput(0, dst)
    out.needsToCook = lambda: dirty and src in dst.inputs()
    out.errors = Mock(side_effect=[[], ["cached error"]])
    out.cook = Mock()
    report = connect_nodes(src.path(), dst.path())["diagnostics"]
    if dirty:
        assert report == {"state": "unknown", "pending_cook": [out.path()]}
        out.errors.assert_called_once()
    else:
        assert report["state"] == "new_errors"
        assert report["findings"][0]["node"] == out.path()
    out.cook.assert_not_called()


@pytest.mark.parametrize("applied", [False, True])
def test_disconnect_during_wire_write_is_ambiguous(mock_connection, monkeypatch, applied):
    src = MockHouNode(path="/obj/src", name="src")
    dst = MockHouNode(path="/obj/dst", name="dst")
    for node in (src, dst):
        mock_connection.add_node(node)
    original = dst.setInput

    def lost_reply(*args):
        if applied:
            original(*args)
        raise TimeoutError("result expired")

    dst.setInput = Mock(side_effect=lost_reply)
    disconnect = Mock()
    monkeypatch.setattr("houdini_mcp.tools._common.disconnect", disconnect)
    result = connect_nodes(src.path(), dst.path())
    assert (src in dst.inputs()) is applied
    assert result["status"] == "error" and result["outcome"] == "unknown"
    assert result["phase"] == "wire_write" and result["retry_safe"] is False
    assert result["destination_node"] == dst.path() and result["destination_input_index"] == 0
    dst.setInput.assert_called_once()
    disconnect.assert_called_once()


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


@pytest.mark.parametrize("depth", [15, 18, 21, 26, 29])
@pytest.mark.parametrize("fault", [True, False])
def test_late_fork_keeps_display_output(mock_connection, depth, fault):
    src, *chain, side, display = [
        MockHouNode(path=f"/obj/f{i}", name=f"f{i}") for i in range(depth + 4)
    ]
    for node in [src, *chain, side, display]:
        node.setDisplayFlag(node is display)
        node.setRenderFlag(False)
        mock_connection.add_node(node)
    for i in range(1, len(chain)):
        chain[i].setInput(0, chain[i - 1])
    for node in (side, display):
        node.setInput(0, chain[-1])
    display.errors = Mock(side_effect=lambda: ["new"] if fault and src in chain[0].inputs() else [])
    report = connect_nodes(src.path(), chain[0].path())["diagnostics"]
    assert report["checked"] == 10 and report["truncated"]
    assert display.errors.call_count == 2
    if fault:
        assert report["findings"][0]["node"] == display.path()
    else:
        assert report["state"] == "unknown" and "findings" not in report


@pytest.mark.parametrize("failure", ["missing", "wrong_output", "unavailable", "clean"])
def test_connection_readback(mock_connection, failure):
    src = MockHouNode(path="/obj/src", name="src")
    dst = MockHouNode(path="/obj/dst", name="dst")
    for node in (src, dst):
        mock_connection.add_node(node)
    original = dst.setInput
    if failure == "missing":
        dst.setInput = Mock()
    elif failure == "wrong_output":
        dst.setInput = lambda slot, source, _output: original(slot, source, 1)
    elif failure == "unavailable":
        dst.inputConnections = Mock(side_effect=RuntimeError("unavailable"))
    result = connect_nodes(src.path(), dst.path())
    if failure in ("missing", "wrong_output"):
        assert result["status"] == "partial" and result["error"] == "wire_mismatch"
        assert result["retry_safe"] is False
    elif failure == "unavailable":
        assert result["diagnostics"]["wire"] == "unverified"
    else:
        assert result["status"] == "success" and "diagnostics" not in result


@pytest.mark.parametrize("case", ["negative", "empty", "indirect", "unavailable"])
def test_disconnect_preflight_never_writes_unverified_slots(mock_connection, case):
    node = MockHouNode(path="/obj/target", name="target")
    mock_connection.add_node(node)
    node.setInput(0, MockHouNode() if case == "negative" else None)
    node.setInput = Mock()
    if case == "indirect":
        wire = Mock()
        wire.inputIndex.return_value = 0
        node.inputConnections = Mock(return_value=[wire])
    elif case == "unavailable":
        node.inputConnections = Mock(side_effect=RuntimeError("stale"))
    result = disconnect_node_input(node.path(), -1 if case == "negative" else 0)
    node.setInput.assert_not_called()
    assert result["status"] == ("success" if case == "empty" else "error")


@pytest.mark.parametrize("case", ["ignored", "unavailable", "timeout", "clean"])
def test_disconnect_verifies_requested_slot(mock_connection, monkeypatch, case):
    node = MockHouNode(path="/obj/target", name="target")
    mock_connection.add_node(node)
    src = MockHouNode()
    node.setInput(0, src)
    node.setInput(2, src)
    node.setInput = Mock(wraps=None if case == "ignored" else node.setInput)
    disconnect = Mock()
    monkeypatch.setattr("houdini_mcp.tools._common.disconnect", disconnect)
    if case in ("timeout", "unavailable"):
        node.inputConnections = Mock(
            side_effect=TimeoutError() if case == "timeout" else RuntimeError()
        )
    result = disconnect_node_input(node.path(), 2)
    node.setInput.assert_called_once_with(2, None)
    assert node.inputs()[0] is src
    assert disconnect.call_count == int(case == "timeout")
    if case == "clean":
        assert result["status"] == "success" and node.inputs()[2] is None
    else:
        assert result["retry_safe"] is False
        assert result["status"] == ("partial" if case == "ignored" else "error")


def test_reorder_keeps_output_indexes_and_untouched_tail(mock_connection):
    from houdini_mcp.tools import reorder_inputs

    dst = MockHouNode(path="/obj/merge", name="merge", node_type="merge")
    mock_connection.add_node(dst)
    src = MockHouNode()
    for slot in range(3):
        dst.setInput(slot, src, slot + 1)
    dst.setInput = Mock(wraps=dst.setInput)
    for bad in ([0, 0], [2, 0]):
        assert reorder_inputs(dst.path(), bad)["status"] == "error"
    dst.setInput.assert_not_called()
    assert reorder_inputs(dst.path(), [1, 0])["status"] == "success"
    assert [wire.outputIndex() for wire in dst.inputConnections()] == [2, 1, 3]
    assert dst.setInput.call_count == 2


@pytest.mark.parametrize("fault,slot", [("ignored", 0), ("wrong_output", 1), ("tail", 2)])
def test_reorder_reports_first_mismatch(mock_connection, fault, slot):
    from houdini_mcp.tools import reorder_inputs

    dst = MockHouNode(path="/obj/merge", name="merge", node_type="merge")
    mock_connection.add_node(dst)
    src = MockHouNode()
    for i in range(3):
        dst.setInput(i, src, i + 1)
    original = dst.setInput

    def faulty(i, node, output):
        if fault == "ignored" and i == 0:
            return
        original(i, node, 0 if fault == "wrong_output" and i == 1 else output)
        if fault == "tail":
            original(2, None)

    dst.setInput = Mock(side_effect=faulty)
    result = reorder_inputs(dst.path(), [1, 0])
    assert result["status"] == "partial" and result["input_index"] == slot
    assert result["retry_safe"] is False
    assert dst.setInput.call_count == 2


@pytest.mark.parametrize("applied", [False, True])
def test_reorder_interrupted_second_write_is_not_replayed(mock_connection, monkeypatch, applied):
    from houdini_mcp.tools import reorder_inputs

    dst = MockHouNode(path="/obj/merge", name="merge", node_type="merge")
    mock_connection.add_node(dst)
    sources = [MockHouNode(path=f"/obj/source{i}") for i in range(3)]
    for i, src in enumerate(sources):
        dst.setInput(i, src)
    original = dst.setInput

    def write(slot, *args):
        if slot != 1 or applied:
            original(slot, *args)
        if slot == 1:
            raise TimeoutError("lost reply")

    dst.setInput = Mock(side_effect=write)
    disconnect = Mock()
    monkeypatch.setattr("houdini_mcp.tools._common.disconnect", disconnect)
    result = reorder_inputs(dst.path(), [1, 2, 0])
    assert result["phase"] == "reorder_write" and result["input_index"] == 1
    assert result["outcome"] == "unknown" and result["retry_safe"] is False
    assert dst.inputs()[1] is sources[2 if applied else 1]
    assert [call.args[0] for call in dst.setInput.call_args_list] == [0, 1]
    disconnect.assert_called_once()


def test_reorder_reads_each_wire_once_per_snapshot(mock_connection):
    from houdini_mcp.tools import reorder_inputs

    dst = MockHouNode(path="/obj/merge", name="merge", node_type="merge")
    mock_connection.add_node(dst)
    for slot in range(8):
        dst.setInput(slot, MockHouNode(path=f"/obj/src{slot}"), slot)
    read = dst.inputConnections
    snapshots = []

    def snapshot():
        wires = [Mock(wraps=w) for w in read()]
        snapshots.append(wires)
        return wires

    dst.inputConnections = snapshot
    result = reorder_inputs(dst.path(), list(reversed(range(8))))
    assert result["status"] == "success"
    assert len(snapshots) == 2
    for wires in snapshots:
        assert len(wires) == 8
        for wire in wires:
            wire.inputNode.assert_called_once()
            wire.outputIndex.assert_called_once()


@pytest.mark.parametrize("case", ["linked", "ignored", "unavailable", "clean"])
def test_flag_final_state(mock_connection, case):
    from houdini_mcp.tools import set_node_flags

    node = MockHouNode(path="/obj/output", name="output")
    mock_connection.add_node(node)
    node.setBypass(False)
    if case == "linked":
        render = node.setRenderFlag

        def linked(value):
            render(value)
            node.setDisplayFlag(value)

        node.setRenderFlag = linked
    elif case == "ignored":
        node.setBypass = Mock()
    elif case == "unavailable":
        node.isBypassed = Mock(side_effect=RuntimeError("unavailable"))
    result = set_node_flags(node.path(), display=True, render=False, bypass=True)
    if case == "clean":
        assert result["status"] == "success"
    else:
        assert result["status"] == "partial" and result["retry_safe"] is False
        assert result["flag"] == ("display" if case == "linked" else "bypass")
        assert result["error"] == ("flag_unverified" if case == "unavailable" else "flag_mismatch")


@pytest.mark.parametrize("missing", ["setDisplayFlag", "setRenderFlag", "setBypass"])
def test_unsupported_flag_blocks_entire_edit(mock_connection, missing):
    from houdini_mcp.tools import set_node_flags

    node = MockHouNode(path="/obj/output", name="output")
    mock_connection.add_node(node)
    setters = [Mock(), Mock(), Mock()]
    node.setDisplayFlag, node.setRenderFlag, node.setBypass = setters
    node.bypass = None
    setattr(node, missing, None)
    result = set_node_flags(node.path(), display=True, render=False, bypass=True)
    assert result["outcome"] == "not_applied" and result["flags_set"] == {}
    for setter in setters:
        setter.assert_not_called()


@pytest.mark.parametrize("applied", [False, True])
def test_flag_timeout_stops_following_writes(mock_connection, monkeypatch, applied):
    from houdini_mcp.tools import set_node_flags

    node = MockHouNode(path="/obj/output", name="output")
    mock_connection.add_node(node)
    original = node.setRenderFlag
    original(False)

    def lost_reply(value):
        if applied:
            original(value)
        raise TimeoutError("result expired")

    node.setRenderFlag = Mock(side_effect=lost_reply)
    node.bypass = Mock()
    monkeypatch.setattr("houdini_mcp.tools._common.disconnect", Mock())
    result = set_node_flags(node.path(), display=True, render=True, bypass=True)
    assert result["flag"] == "render" and result["phase"] == "flag_write"
    assert result["outcome"] == "unknown" and not result["retry_safe"]
    assert node.isRenderFlagSet() is applied
    node.setRenderFlag.assert_called_once()
    node.bypass.assert_not_called()


@pytest.mark.parametrize("failure", [TimeoutError("lost reply"), RuntimeError("stale wire")])
def test_remote_comparison_failure_after_reorder(mock_connection, monkeypatch, failure):
    from houdini_mcp.tools import reorder_inputs

    class RemoteSource:
        def __eq__(self, other):
            raise failure

    dst = MockHouNode(path="/obj/merge", name="merge", node_type="merge")
    mock_connection.add_node(dst)
    dst.setInput(0, MockHouNode(path="/obj/a"))
    dst.setInput(1, MockHouNode(path="/obj/b"))
    initial = dst.inputConnections()
    stale = Mock()
    stale.inputIndex.return_value = 0
    stale.inputNode.return_value = RemoteSource()
    stale.outputIndex.return_value = 0
    dst.inputConnections = Mock(side_effect=[initial, [stale]])
    disconnect = Mock()
    monkeypatch.setattr("houdini_mcp.tools._common.disconnect", disconnect)
    result = reorder_inputs(dst.path(), [1, 0])
    assert result["phase"] == "reorder_verification" and result["retry_safe"] is False
    assert result["outcome"] == "unknown"
    assert disconnect.call_count == int(isinstance(failure, TimeoutError))


def test_flag_verification_timeout_does_not_replay(mock_connection, monkeypatch):
    from houdini_mcp.tools import set_node_flags

    node = MockHouNode(path="/obj/output", name="output")
    mock_connection.add_node(node)
    node.bypass = Mock()
    node.isBypassed = Mock(side_effect=TimeoutError("lost reply"))
    disconnect = Mock()
    monkeypatch.setattr("houdini_mcp.tools._common.disconnect", disconnect)
    result = set_node_flags(node.path(), bypass=True)
    assert result["phase"] == "flag_verification" and result["retry_safe"] is False
    node.bypass.assert_called_once_with(True)
    disconnect.assert_called_once()


def test_native_bypass_api(mock_connection):
    from houdini_mcp.tools import set_node_flags

    node = MockHouNode(path="/obj/output", name="output")
    mock_connection.add_node(node)
    node.bypass = Mock(wraps=node.setBypass)
    node.setBypass = None
    for state in (True, False):
        assert set_node_flags(node.path(), bypass=state)["status"] == "success"
        assert node.isBypassed() is state
    node.bypass = None
    assert set_node_flags(node.path(), bypass=True)["status"] == "error"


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
