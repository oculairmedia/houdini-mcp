from unittest.mock import Mock

import pytest

from houdini_mcp import application, server
from houdini_mcp.core.line_patch import patch_lines

EDITS = [{"find": "a", "replace": "b"}, {"find": "b", "replace": "a"}]


def test_simultaneous_patch():
    assert patch_lines("a\r\n a\nb", EDITS) == "b\r\n a\na"


@pytest.mark.parametrize(
    "text,edits",
    [
        ("a", []),
        ("a", [{}]),
        ("a", EDITS),
        ("a\na\nb", EDITS),
        ("a\nb", EDITS * 2),
        ("a", [{"find": "a", "replace": "a"}]),
        ("a", [{"find": "a", "replace": "x\ny"}]),
    ],
)
def test_invalid_patch(text, edits):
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


def test_reject_before_transaction(parm):
    parm.isLocked.return_value = True
    assert server.patch_parameter_lines("/obj/a", "snippet", EDITS)["outcome"] == "not_applied"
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
