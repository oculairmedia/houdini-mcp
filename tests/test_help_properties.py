"""Bounded, repeatable coverage for agent-facing help pages."""

import json
import tempfile
import zipfile
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

from houdini_mcp.direct import compact
from houdini_mcp.local_help import ARCHIVES, build, search


@settings(max_examples=32, derandomize=True, deadline=None)
@given(
    fragment=st.text(alphabet='abc\n\t\0"\\\u00e9\U0001f600', min_size=1, max_size=40),
    budget=st.integers(512, 8192),
    read=st.booleans(),
)
def test_help_pages_reconstruct_original_within_budget(fragment, budget, read):
    text = fragment * 100
    with tempfile.TemporaryDirectory() as directory:
        folder = Path(directory)
        index = folder / "index.sqlite"
        for group in ARCHIVES:
            with zipfile.ZipFile(folder / f"{group}.zip", "w") as archive:
                archive.writestr("sop/box.txt", text)
        build(folder, "test", index)
        offset = 0
        while offset < len(text):
            page = search("nodes/sop/box", offset, index=index)
            result = compact(page, offset, budget, read)
            assert len(json.dumps(result, ensure_ascii=False, indent=2).encode()) <= budget
            chunk = result["text"]
            assert chunk and text.startswith(chunk, offset)
            offset += len(chunk)
            assert result["next_offset"] == (offset if offset < len(text) else None)


NAME = st.text(alphabet='abc\n\t\0"\\\u00e9\U0001f600', min_size=1, max_size=40)


def assert_pretty_budget(result, budget):
    assert len(json.dumps(result, ensure_ascii=False, indent=2).encode()) <= budget


@settings(max_examples=40, derandomize=True, deadline=None)
@given(names=st.lists(NAME, min_size=2, max_size=12), budget=st.integers(512, 8192))
def test_multi_result_budget_preserves_prefix(names, budget):
    rows = [{"path": "nodes/sop/" + name, "excerpt": name * 8} for name in names]
    original = rows.copy()
    result = compact({"version": "20.5", "results": rows}, 0, budget, False)
    assert_pretty_budget(result, budget)
    if "error" not in result:
        assert result["results"]
        assert result["results"] == original[: len(result["results"])]


@settings(max_examples=40, derandomize=True, deadline=None)
@given(
    names=st.lists(NAME, min_size=1, max_size=80),
    budget=st.integers(512, 8192),
    read=st.booleans(),
)
def test_live_parameter_budget_count_and_prefix(names, budget, read):
    original = names.copy()
    result = compact(
        {"text": "help" * 200, "runtime": {"name": "box", "parameters": names}},
        17,
        budget,
        read,
    )
    assert_pretty_budget(result, budget)
    assert "error" not in result
    runtime = result["runtime"]
    assert runtime["parameter_count"] == len(original)
    assert len(runtime["parameters"]) <= 24
    assert runtime["parameters"] == original[: len(runtime["parameters"])]
