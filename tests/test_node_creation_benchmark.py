from contextlib import contextmanager
from unittest.mock import Mock

import pytest

from scripts.benchmark_node_creation import benchmark


@pytest.mark.parametrize("failure", [None, "create", "destroy"])
def test_mode_changes_and_cleanup_are_inside_undo_guard(failure):
    hou = Mock()
    events = []

    @contextmanager
    def scoped():
        events.append("enter")
        try:
            yield
        finally:
            events.append("exit")

    hou.undos.disabler = scoped
    hou.undos.undoLabels.return_value = ("artist",)
    hou.undos.redoLabels.return_value = ()
    hou.updateModeSetting.return_value = "auto"
    hou.updateMode.Manual = "manual"
    hou.setUpdateMode.side_effect = events.append
    root = hou.node.return_value
    root.children.return_value = ()
    parent = root.createNode.return_value
    parent.children.return_value = (object(),)
    if failure == "create":
        parent.createNode.side_effect = RuntimeError(failure)
    if failure == "destroy":
        parent.destroy.side_effect = RuntimeError(failure)
    if failure:
        with pytest.raises(RuntimeError, match=failure):
            benchmark(hou, 1, "manual")
    else:
        benchmark(hou, 1, "manual")
    parent.destroy.assert_called_once()
    assert events == ["enter", "manual", "auto", "exit"]
