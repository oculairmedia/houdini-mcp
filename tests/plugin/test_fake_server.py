"""Regression tests for the FakeThreadedServer test double itself."""

from __future__ import annotations

import socket
import threading

import pytest

from tests.plugin.conftest import FakeThreadedServer


def _make() -> FakeThreadedServer:
    return FakeThreadedServer(None, hostname="127.0.0.1", port=0)


def test_start_close_cycles_leave_no_thread_exceptions() -> None:
    errors: list[threading.ExceptHookArgs] = []
    old_hook = threading.excepthook
    threading.excepthook = errors.append
    threads: list[threading.Thread] = []
    try:
        for _ in range(300):
            server = _make()
            server.start()
            assert server._thread is not None
            threads.append(server._thread)
            server.close()
    finally:
        threading.excepthook = old_hook

    assert errors == []
    assert not [t for t in threads if t.is_alive()]


def test_close_twice_is_safe() -> None:
    server = _make()
    server.start()
    server.close()
    server.close()


def test_close_without_start_is_safe() -> None:
    server = _make()
    server.close()
    server.close()


def test_port_can_be_rebound_after_close() -> None:
    server = _make()
    port = server.bound_port
    server.start()

    # While the server is live the port must be genuinely held. Bind without
    # SO_REUSEADDR so the live listener reliably blocks the probe.
    held = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        try:
            held.bind(("127.0.0.1", port))
        except OSError:
            pass
        else:
            pytest.fail(f"probe bound to port {port} while the server was still listening")
    finally:
        held.close()

    server.close()

    # After close() the port must be rebindable; a bind error is a failure.
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind(("127.0.0.1", port))
    finally:
        probe.close()


def test_close_closes_the_socket_descriptor() -> None:
    server = _make()
    server.start()
    sock = server._sock
    assert sock is not None
    assert sock.fileno() != -1

    server.close()

    # shutdown() alone can free the port while leaking the descriptor.
    assert sock.fileno() == -1
    assert server._sock is None
