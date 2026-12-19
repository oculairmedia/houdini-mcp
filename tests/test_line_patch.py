from unittest.mock import Mock

import pytest

from houdini_mcp import application, server
from houdini_mcp.core import line_patch
from houdini_mcp.core.line_patch import patch_lines, patch_lines_counted

EDITS = [{"find": "a", "replace": "b"}, {"find": "b", "replace": "a"}]


@pytest.mark.parametrize("ending", "\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029")
def test_line_boundaries(ending):
    assert patch_lines(f"a{ending}b", EDITS) == f"b{ending}a"
    # A trailing break leaves an empty find line; only "\n" may join lines.
    with pytest.raises(ValueError, match="whole lines joined"):
        patch_lines(f"a{ending}b", [{**EDITS[0], "find": "a" + ending}])
    if ending != "\n":
        with pytest.raises(ValueError, match="whole lines joined"):
            patch_lines(f"a{ending}b", [{**EDITS[0], "replace": "a" + ending}])


def test_simultaneous_patch():
    assert patch_lines("a\r\n a\nb", EDITS) == "b\r\n a\na"


def test_multiline_statement_patch():
    """E10: replace one statement that spans two source lines in one edit."""
    vex = "int n = 4;\r\nfloat r = fit(@P.y,\r\n    0, 1, 0, n);\r\nv@N = 0;\r\n"
    edits = [
        {"find": "float r = fit(@P.y,\n    0, 1, 0, n);", "replace": "float r = 1.0;"},
        {"find": "int n = 4;", "replace": "int n = 4;\nint m = 2;"},
    ]
    assert patch_lines(vex, edits) == "int n = 4;\r\nint m = 2;\r\nfloat r = 1.0;\r\nv@N = 0;\r\n"


def test_matched_lines_counts_original_lines():
    """Review: one two-line edit matches two original lines, not one."""
    patched, matched = patch_lines_counted("a\nb\nc", [{"find": "a\nb", "replace": "x"}])
    assert patched == "x\nc" and matched == 2


def test_unterminated_last_line_keeps_crlf():
    """Review: expanding the final unterminated line must not mix endings."""
    assert patch_lines("a\r\nb", [{"find": "b", "replace": "x\ny"}]) == "a\r\nx\r\ny"
    assert patch_lines("b", [{"find": "b", "replace": "x\ny"}]) == "x\ny"


def test_line_limit_bounds_matching_work(monkeypatch):
    monkeypatch.setattr(line_patch, "MAX_LINES", 3)
    with pytest.raises(ValueError, match="at most 3 lines"):
        patch_lines("a\nb\nc\nd", EDITS)


def test_large_text_matches_from_first_line_index():
    text = "".join(f"line {i}\n" for i in range(50_000)) + "a\nb\n"
    assert patch_lines(text, [{"find": "a\nb", "replace": "x"}]).endswith("x\n")


def test_blank_lines_inside_a_run():
    """Review: a blank interior line is part of a valid whole-line block."""
    assert patch_lines("a\n\nb\nc", [{"find": "a\n\nb", "replace": "x"}]) == "x\nc"


def test_repeated_lines_match_in_linear_time():
    """Review: 40,000 identical lines must not make matching quadratic."""
    import time

    text = "a\n" * 40_000 + "b\n"
    began = time.perf_counter()
    patched = patch_lines(text, [{"find": "a\n" * 19_999 + "a\nb", "replace": "x"}])
    assert time.perf_counter() - began < 0.5
    assert patched == "a\n" * 20_000 + "x\n"


def test_overlapping_self_similar_runs_are_ambiguous():
    with pytest.raises(ValueError, match="Ambiguous"):
        patch_lines("a\na\na", [{"find": "a\na", "replace": "x"}])


def test_multiline_find_at_end_without_newline():
    assert patch_lines("a\nb\nc", [{"find": "b\nc", "replace": "x"}]) == "a\nx"


@pytest.mark.parametrize(
    "text,edits",
    [
        ("a", []),
        ("a", [{}]),
        ("a", EDITS),
        ("a\na\nb", EDITS),
        ("a\nb", EDITS * 2),
        ("a", [{"find": "a", "replace": "a"}]),
        ("a\nb\nc", [{"find": "a\nb", "replace": "x"}, {"find": "b\nc", "replace": "y"}]),
        ("a\nb\na\nb", [{"find": "a\nb", "replace": "x"}]),
        ("a\nb", [{"find": "a\n\nb", "replace": "x"}]),
        ("a\n\nb", [{"find": "\na", "replace": "x"}]),
        ("a\n\nb", [{"find": "a\n", "replace": "x"}]),
        ("a\nb", [{"find": "a\nc", "replace": "x"}]),
        ("a\nb", [{"find": "b\na", "replace": "x"}]),
        ("a", [{"find": "a", "replace": 1}]),
        ("a", [{"find": ["a"], "replace": "x"}]),
    ],
)
def test_invalid_patch(text, edits):
    """Missing, ambiguous, overlapping and non-adjacent runs are all rejected."""
    with pytest.raises(ValueError):
        patch_lines(text, edits)


@pytest.fixture
def parm(monkeypatch):
    hou = Mock()
    node = hou.node.return_value
    node.path.return_value = "/obj/a"
    p = node.parm.return_value
    p.name.return_value = "snippet"
    p.parmTemplate.return_value.type.return_value = hou.parmTemplateType.String
    p.keyframes.return_value = ()
    p.isLocked.return_value = False
    p.unexpandedString.return_value = "a\nb"
    monkeypatch.setattr(application, "ensure_connected", lambda *_: hou)
    return p


@pytest.mark.parametrize("case", ["locked", "missing_node", "missing_parm", "wrong_type"])
def test_reject_before_transaction(parm, case, monkeypatch):
    hou = application.ensure_connected("localhost", 18811)
    if case == "missing_node":
        hou.node.return_value = None
    elif case == "missing_parm":
        hou.node.return_value.parm.return_value = None
    elif case == "wrong_type":
        parm.parmTemplate.return_value.type.return_value = hou.parmTemplateType.Float
    else:
        parm.isLocked.return_value = True
    transaction = Mock()
    monkeypatch.setattr(server, "run_transactional", transaction)
    assert server.patch_parameter_lines("/obj/a", "snippet", EDITS)["outcome"] == "not_applied"
    transaction.assert_not_called()
    parm.set.assert_not_called()


@pytest.mark.parametrize("mode", ["stale", "ignored", "success"])
def test_verified_write(parm, mode):
    apply = application.prepare_line_patch("/obj/a", "snippet", EDITS, "localhost", 18811)
    if mode == "stale":
        parm.unexpandedString.return_value = "changed"
    if mode == "success":
        parm.unexpandedString.side_effect = ["a\nb", "b\na"]
    result = apply()
    assert result["status"] == ("success" if mode == "success" else "error")
    if mode == "stale":
        parm.set.assert_not_called()
    else:
        parm.set.assert_called_once_with("b\na", follow_parm_reference=False)


@pytest.mark.parametrize("mode", ["success", "stale", "ignored", "block"])
def test_patch_one_scoped_undo_group(mock_connection, tmp_path, monkeypatch, mode):
    from types import SimpleNamespace

    from houdini_mcp.transaction_runtime import reset_transaction_runtime
    from tests.conftest import MockHouNode

    reset_transaction_runtime()
    monkeypatch.setenv("HOUDINI_MCP_TRANSACTION_AUDIT", str(tmp_path / "audit"))
    node = MockHouNode(path="/obj/a", name="a", node_type="geo", params={"snippet": "a\nb"})
    mock_connection.add_node(node)
    mock_connection.undos.areEnabled = lambda: True
    mock_connection.parmTemplateType = SimpleNamespace(String="String")
    target = node.parm("snippet")
    target.parmTemplate.return_value.type.return_value = "String"
    target.keyframes.return_value = ()
    target.isLocked.return_value = False
    target.unexpandedString.side_effect = lambda: node._params["snippet"]

    def write(value, *, follow_parm_reference):
        assert not follow_parm_reference
        node._params["snippet"] = value

    target.set = Mock(side_effect=write)
    if mode == "stale":
        target.unexpandedString.side_effect = ["a\nb", "changed"]
        mock_connection.undos.undoLabels = lambda: ("artist edit",)
    elif mode == "ignored":
        target.set = Mock()
    edits = [{"find": "a\nb", "replace": "x"}] if mode == "block" else EDITS
    result = server.patch_parameter_lines("/obj/a", "snippet", edits)
    if mode == "stale":
        assert result["status"] == "error" and result["outcome"] == "not_applied"
        assert result["_transaction"]["transaction_result"] == "not_applied"
        assert "retry_safe" not in result
        target.set.assert_not_called()
        assert mock_connection.undos.performed_undos == 0
        return
    if mode == "ignored":
        assert result["transaction_aborted"]
        assert mock_connection.undos.performed_undos == 1
        return
    assert result["status"] == "success"
    # Two original lines match either as two edits or one multi-line edit.
    assert result["matched_lines"] == 2 and result["edits"] == len(edits)
    assert result["_transaction"]["affected_paths"] == ["/obj/a"]
    assert result["_transaction"]["transaction_result"] == "committed"
    assert len(mock_connection.undos.closed_groups) == 1
    expected = "x" if mode == "block" else "b\na"
    target.set.assert_called_once_with(expected, follow_parm_reference=False)
