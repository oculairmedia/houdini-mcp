"""Tests for the Host/Origin guard middleware."""

import pytest
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from houdini_mcp.http_guard import HostOriginGuard, allowed_hosts_from_env

ALLOWED = frozenset({"localhost", "127.0.0.1", "::1"})


@pytest.fixture
def client():
    async def ok(request):
        return PlainTextResponse("ok")

    app = HostOriginGuard(Starlette(routes=[Route("/", ok)]), allowed_hosts=ALLOWED)
    return TestClient(app)


def test_localhost_with_port_allowed(client):
    assert client.get("/", headers={"host": "localhost:3055"}).status_code == 200


def test_loopback_ip_without_port_allowed(client):
    assert client.get("/", headers={"host": "127.0.0.1"}).status_code == 200


def test_ipv6_bracketed_with_port_allowed(client):
    assert client.get("/", headers={"host": "[::1]:3055"}).status_code == 200


def test_foreign_host_refused(client):
    r = client.get("/", headers={"host": "evil.example"})
    assert r.status_code == 403
    assert r.json()["error"] == "forbidden_host"


def test_allowed_origin_accepted(client):
    r = client.get("/", headers={"host": "localhost:3055", "origin": "http://localhost:3055"})
    assert r.status_code == 200


def test_foreign_origin_refused(client):
    r = client.get("/", headers={"host": "localhost:3055", "origin": "http://evil.example"})
    assert r.status_code == 403
    assert r.json()["error"] == "forbidden_host"


def test_null_origin_refused(client):
    r = client.get("/", headers={"host": "localhost:3055", "origin": "null"})
    assert r.status_code == 403


def test_missing_origin_accepted(client):
    assert client.get("/", headers={"host": "localhost:3055"}).status_code == 200


def test_wildcard_bind_not_allowed(monkeypatch):
    monkeypatch.delenv("MCP_ALLOWED_HOSTS", raising=False)
    assert "0.0.0.0" not in allowed_hosts_from_env("0.0.0.0")


def test_specific_bind_allowed(monkeypatch):
    monkeypatch.delenv("MCP_ALLOWED_HOSTS", raising=False)
    assert "10.0.0.5" in allowed_hosts_from_env("10.0.0.5")


def test_env_extra_hosts_normalised(monkeypatch):
    monkeypatch.setenv("MCP_ALLOWED_HOSTS", " Foo.local , ,192.168.50.90")
    hosts = allowed_hosts_from_env("0.0.0.0")
    assert {"foo.local", "192.168.50.90"} <= hosts
    assert "" not in hosts
