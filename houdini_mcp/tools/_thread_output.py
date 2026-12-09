"""Per-thread stdout/stderr capture.

``contextlib.redirect_stdout`` swaps the process-wide ``sys.stdout``, so any
thread that prints while a capture is active has its output captured too.
This module installs a proxy stream once and routes each write to the buffer
registered for the *writing* thread, falling back to the original stream.
"""

import sys
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from io import StringIO
from typing import Any


class ThreadRoutedStream:
    """Text stream proxy that routes writes by calling thread."""

    def __init__(self, original: Any) -> None:
        self._original = original
        self._buffers: dict[int, StringIO] = {}
        self._refs = 0  # active captures sharing this proxy; guarded by _lock

    def register(self, buf: StringIO) -> StringIO | None:
        """Route this thread to ``buf``; return the previous buffer, if any."""
        ident = threading.get_ident()
        previous = self._buffers.get(ident)
        self._buffers[ident] = buf
        return previous

    def unregister(self, previous: StringIO | None = None) -> None:
        """Stop routing this thread, restoring ``previous`` when nested."""
        ident = threading.get_ident()
        if previous is None:
            self._buffers.pop(ident, None)
        else:
            self._buffers[ident] = previous

    def write(self, s: str) -> int:
        buf = self._buffers.get(threading.get_ident())
        if buf is not None:
            return buf.write(s)
        return self._original.write(s)

    def writelines(self, lines: Iterable[str]) -> None:
        # Must route through write(); otherwise __getattr__ would hand back the
        # original stream's writelines and bypass the per-thread buffer.
        for line in lines:
            self.write(line)

    def flush(self) -> None:
        self._original.flush()

    def __getattr__(self, name: str) -> Any:
        # Only called for attributes not found normally; delegate to original.
        return getattr(self._original, name)


_lock = threading.Lock()


def _acquire(stream_name: str, buf: StringIO) -> tuple[ThreadRoutedStream, StringIO | None]:
    """Ensure ``sys.<stream_name>`` is a proxy (caller holds ``_lock``) and register ``buf``."""
    current = getattr(sys, stream_name)
    if not isinstance(current, ThreadRoutedStream):
        current = ThreadRoutedStream(current)
        setattr(sys, stream_name, current)
    current._refs += 1
    return current, current.register(buf)


def _release(stream_name: str, proxy: ThreadRoutedStream, previous: StringIO | None) -> None:
    """Unregister and, if last out, restore the original stream (caller holds ``_lock``)."""
    proxy.unregister(previous)
    proxy._refs -= 1
    # Only restore if nobody replaced our proxy in the meantime.
    if proxy._refs == 0 and getattr(sys, stream_name) is proxy:
        setattr(sys, stream_name, proxy._original)


@contextmanager
def capture_thread_output(stdout_buf: StringIO, stderr_buf: StringIO) -> Iterator[None]:
    """Capture the calling thread's stdout/stderr into the given buffers.

    Concurrent captures share one proxy per stream; the last capture to exit
    restores the original stream. Sharing keys on whether ``sys.stdout`` is
    *currently* a proxy, so a stream swapped out by someone else (or a worker
    that outlived its caller) never leaves a later capture uninstalled.
    """
    with _lock:
        out_proxy, prev_out = _acquire("stdout", stdout_buf)
        err_proxy, prev_err = _acquire("stderr", stderr_buf)
    try:
        yield
    finally:
        with _lock:
            _release("stdout", out_proxy, prev_out)
            _release("stderr", err_proxy, prev_err)
