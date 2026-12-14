"""Startup requires an explicit environment opt-in; no Houdini needed."""

import runpy
import sys
import types
from pathlib import Path
from unittest.mock import Mock

import pytest


@pytest.mark.parametrize("value,expected", [(None, 0), ("0", 0), ("true", 0), ("1", 1)])
def test_uiready_autostart(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv("HOUDINI_COMPANION_AUTOSTART", raising=False)
    else:
        monkeypatch.setenv("HOUDINI_COMPANION_AUTOSTART", value)
    runtime = types.ModuleType("houdini_companion.runtime")
    runtime.start = Mock()
    monkeypatch.setitem(sys.modules, "houdini_companion.runtime", runtime)
    script = Path(__file__).resolve().parents[1] / "houdini_plugin/python3.11libs/uiready.py"
    runpy.run_path(str(script))
    assert runtime.start.call_count == expected
