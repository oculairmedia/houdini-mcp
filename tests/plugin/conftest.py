"""Fixtures and fakes for testing the Houdini MCP plugin's remote listener.

These tests never require a real Houdini or a real ``hrpyc`` module. Instead
they inject light-weight fakes that emulate the small surface area the plugin
depends on:

- ``hrpyc.ThreadedServer(...)`` -> object with ``.start()`` / ``.close()`` and
  a ``.logger`` attribute.
- ``hou`` module -> ``applicationVersionString()`` / ``applicationVersion()``.

The plugin package lives under ``houdini_plugin/python`` and is not installed,
so we add it to ``sys.path`` here.
"""

from __future__ import annotations

import errno
import socket
import sys
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

# Make the plugin package importable without installing it.
_PLUGIN_PATH = Path(__file__).resolve().parents[2] / "houdini_plugin" / "python"
if str(_PLUGIN_PATH) not in sys.path:
    sys.path.insert(0, str(_PLUGIN_PATH))


class FakeThreadedServer:
    """Emulates ``hrpyc.ThreadedServer`` / ``rpyc.ThreadedServer``.

    When started, it actually binds a real TCP socket so that the plugin's
    reachability probe (``socket.create_connection``) succeeds. This keeps the
    tests honest about the "listener is actually reachable" behaviour while
    remaining fully hermetic (no Houdini, no rpyc protocol).
    """

    def __init__(
        self,
        service: Any = None,
        *,
        hostname: str = "127.0.0.1",
        port: int = 18811,
        reuse_addr: bool = True,
        auto_register: bool = False,
        authenticator: Any = None,
        protocol_config: dict | None = None,
        fail_bind: bool = False,
        fail_errno: int = errno.EADDRINUSE,
        **kwargs: Any,
    ) -> None:
        self.service = service
        self.hostname = hostname
        self.requested_port = port
        self.reuse_addr = reuse_addr
        self.auto_register = auto_register
        self.authenticator = authenticator
        self.protocol_config = protocol_config or {}
        self.logger = _FakeLogger()

        self._fail_bind = fail_bind
        self._fail_errno = fail_errno
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._closed = False
        self.started = False
        self.bound_port = port

        if self._fail_bind:
            raise OSError(self._fail_errno, "Address already in use")

        # Bind eagerly (like ThreadedServer does in __init__) so that a
        # port-in-use collision surfaces before start().
        family = socket.AF_INET6 if ":" in hostname else socket.AF_INET
        self._sock = socket.socket(family, socket.SOCK_STREAM)
        if reuse_addr:
            self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind((hostname, port))
        self._sock.listen(5)
        # Support port 0 -> resolve the actual bound port.
        self.bound_port = self._sock.getsockname()[1]

    def start(self) -> None:
        self.started = True

        # Capture the socket once: close() may null self._sock at any moment.
        sock = self._sock

        def _serve() -> None:
            if sock is None:
                return
            while not self._closed:
                try:
                    sock.settimeout(0.1)
                    conn, _ = sock.accept()
                    conn.close()
                except (TimeoutError, OSError):
                    if self._closed:
                        return

        # Publish the thread only once it is running: close() may be called
        # from another thread and join() raises on an unstarted thread.
        thread = threading.Thread(target=_serve, daemon=True)
        thread.start()
        self._thread = thread

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._sock is not None:
            try:
                # Wake a thread blocked in accept() so join() returns promptly.
                self._sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self._sock.close()
            except OSError:
                pass
        # Stop the serving thread before releasing the socket reference.
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        self._sock = None


class _FakeLogger:
    def __init__(self) -> None:
        self.quiet = False


class FakeHrpycModule:
    """Emulates the ``hrpyc`` module surface the plugin depends on."""

    def __init__(
        self, fail_bind: bool = False, fail_errnos: Sequence[int] = ()
    ) -> None:
        self.SlaveService = object  # sentinel service class
        self._fail_bind = fail_bind
        self._fail_errnos = list(fail_errnos)
        self.servers: list[FakeThreadedServer] = []

    def ThreadedServer(self, *args: Any, **kwargs: Any) -> FakeThreadedServer:
        if self._fail_errnos:
            kwargs["fail_bind"] = True
            kwargs["fail_errno"] = self._fail_errnos.pop(0)
        else:
            kwargs.setdefault("fail_bind", self._fail_bind)
        server = FakeThreadedServer(*args, **kwargs)
        self.servers.append(server)
        return server


class FakeHouModule:
    """Minimal ``hou`` module for version/self-test reporting."""

    def __init__(
        self,
        version_string: str = "20.5.487",
        version_tuple: tuple[int, int, int] = (20, 5, 487),
    ) -> None:
        self._version_string = version_string
        self._version_tuple = version_tuple

    def applicationVersionString(self) -> str:
        return self._version_string

    def applicationVersion(self) -> tuple[int, int, int]:
        return self._version_tuple


@pytest.fixture
def fake_hrpyc() -> FakeHrpycModule:
    return FakeHrpycModule()


@pytest.fixture
def fake_hrpyc_bind_fail() -> FakeHrpycModule:
    return FakeHrpycModule(fail_bind=True)


@pytest.fixture
def fake_hrpyc_windows_denied() -> FakeHrpycModule:
    """First bind fails with WSAEACCES (10013); the retry on port 0 succeeds."""
    return FakeHrpycModule(fail_errnos=[10013])


@pytest.fixture
def fake_hou() -> FakeHouModule:
    return FakeHouModule()
