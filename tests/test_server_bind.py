"""Tests for the HTTP bind address resolution in run_server."""

from unittest.mock import MagicMock

import pytest


@pytest.fixture
def run_mock(monkeypatch):
    from houdini_mcp import server

    mock = MagicMock()
    monkeypatch.setattr(server.mcp, "run", mock)
    return mock


def test_default_binds_loopback(monkeypatch, run_mock):
    monkeypatch.delenv("MCP_HOST", raising=False)
    from houdini_mcp import server

    server.run_server()
    assert run_mock.call_args.kwargs["host"] == "127.0.0.1"


def test_env_var_sets_host(monkeypatch, run_mock):
    monkeypatch.setenv("MCP_HOST", "0.0.0.0")
    from houdini_mcp import server

    server.run_server()
    assert run_mock.call_args.kwargs["host"] == "0.0.0.0"


def test_whitespace_env_falls_back_to_loopback(monkeypatch, run_mock):
    monkeypatch.setenv("MCP_HOST", "  ")
    from houdini_mcp import server

    server.run_server()
    assert run_mock.call_args.kwargs["host"] == "127.0.0.1"


def test_explicit_host_beats_env(monkeypatch, run_mock):
    monkeypatch.setenv("MCP_HOST", "0.0.0.0")
    from houdini_mcp import server

    server.run_server(host="10.0.0.5")
    assert run_mock.call_args.kwargs["host"] == "10.0.0.5"


def test_stdio_passes_no_host(monkeypatch, run_mock):
    monkeypatch.setenv("MCP_HOST", "0.0.0.0")
    from houdini_mcp import server

    server.run_server(transport="stdio")
    assert run_mock.call_args.kwargs["transport"] == "stdio"
    assert "host" not in run_mock.call_args.kwargs
    assert "middleware" not in run_mock.call_args.kwargs


def test_http_passes_host_origin_guard(monkeypatch, run_mock):
    monkeypatch.setenv("MCP_HOST", "0.0.0.0")
    from houdini_mcp import server
    from houdini_mcp.http_guard import HostOriginGuard

    server.run_server()
    middleware = run_mock.call_args.kwargs["middleware"]
    assert run_mock.call_args.kwargs["host_origin_protection"] is False
    assert [m.cls for m in middleware] == [HostOriginGuard]


def test_run_server_configures_logging(monkeypatch, run_mock):
    from houdini_mcp import server

    configure = MagicMock(return_value="INFO")
    monkeypatch.setattr(server, "configure_logging", configure)
    server.run_server()
    configure.assert_called_once_with()
