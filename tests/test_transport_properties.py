"""Bounded properties of real pagination, transport, and wire helpers."""

from hypothesis import given, settings
from hypothesis import strategies as st

from houdini_mcp.core.responses import paginate_list
from houdini_mcp.tools.nodes import _input_wires
from tests.conftest import MockHouNode
from tests.test_ws_client import (
    CANCEL,
    COMMAND,
    WSClientCore,
    connect_core,
    make_config,
    sent_frames,
)


@settings(max_examples=40, derandomize=True, deadline=None)
@given(st.lists(st.integers(), max_size=60), st.integers(-5, 20))
def test_pagination_reconstructs_without_repeating_cursor(items, limit):
    cursor = None
    collected = []
    for _ in range(len(items) + 1):
        page = paginate_list(items, limit=limit, cursor=cursor)
        assert page["total"] == len(items)
        assert page["returned"] == len(page["items"])
        assert page["returned"] <= max(1, limit)
        collected.extend(page["items"])
        if not page["has_more"]:
            assert "cursor" not in page
            break
        assert page["cursor"] > (cursor or 0)
        cursor = page["cursor"]
    else:
        raise AssertionError("pagination did not terminate")
    assert collected == items


@settings(max_examples=30, derandomize=True, deadline=None)
@given(st.integers(1, 4), st.integers(0, 3))
def test_cancelled_queue_stays_cancelled_after_reconnect(count, selection):
    core = WSClientCore(make_config())
    ids = [core.send_command({"op": "test", "index": i}) for i in range(count)]
    cancelled = ids[selection % count]
    core.cancel_command(cancelled)
    frames = sent_frames(connect_core(core, session_id="first"))
    assert {f["request_id"] for f in frames if f["type"] == COMMAND} == set(ids) - {cancelled}
    core.on_socket_closed()
    core.on_backoff_elapsed()
    frames = sent_frames(connect_core(core, session_id="second"))
    assert cancelled not in {f["request_id"] for f in frames if f["type"] == COMMAND}
    fresh = core.send_command({"op": "fresh"})
    assert fresh > max(ids)
    core.drain()
    cancels = [f for f in sent_frames(core.cancel_command(fresh)) if f["type"] == CANCEL]
    assert [(f["request_id"], f["session_id"]) for f in cancels] == [(fresh, "second")]


@settings(max_examples=40, derandomize=True, deadline=None)
@given(st.dictionaries(st.integers(0, 12), st.integers(0, 8), max_size=10))
def test_input_wires_preserves_sparse_slots_and_source_output_indexes(wires):
    source = MockHouNode(path="/obj/source")
    target = MockHouNode(path="/obj/target")
    for slot, output in wires.items():
        target.setInput(slot, source, output)
    assert _input_wires(target) == [
        {"input_index": slot, "source_node": source.path(), "source_output_index": output}
        for slot, output in sorted(wires.items())
    ]
    for slot in wires:
        target.setInput(slot, None)
    assert _input_wires(target) == []
