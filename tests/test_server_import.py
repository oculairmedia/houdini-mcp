"""Importing the server must not reconfigure the process root logger."""

import logging
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent

SCRIPT = (
    "import logging; root=logging.getLogger(); "
    "before=(root.level, len(root.handlers)); "
    "import houdini_mcp.server; "
    "after=(root.level, len(root.handlers)); "
    "print(before==after)"
)


def test_import_does_not_configure_root_logging():
    env = {k: v for k, v in os.environ.items() if k != "LOG_LEVEL"}
    result = subprocess.run(
        [sys.executable, "-c", SCRIPT],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.stdout.strip() == "True", result.stderr


@pytest.fixture
def basic_config(monkeypatch):
    mock = MagicMock()
    monkeypatch.setattr(logging, "basicConfig", mock)
    return mock


def test_explicit_level_is_uppercased(monkeypatch, basic_config):
    from houdini_mcp import server

    monkeypatch.delenv("LOG_LEVEL", raising=False)
    assert server.configure_logging("debug") == "DEBUG"
    assert basic_config.call_args.kwargs["level"] == logging.DEBUG


def test_invalid_level_falls_back_to_info(monkeypatch, basic_config):
    from houdini_mcp import server

    monkeypatch.delenv("LOG_LEVEL", raising=False)
    assert server.configure_logging("nonsense") == "INFO"
    assert basic_config.call_args.kwargs["level"] == logging.INFO


def test_env_level_used_without_argument(monkeypatch, basic_config):
    from houdini_mcp import server

    monkeypatch.setenv("LOG_LEVEL", "WARNING")
    assert server.configure_logging() == "WARNING"
    assert basic_config.call_args.kwargs["level"] == logging.WARNING
