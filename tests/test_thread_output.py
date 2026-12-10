"""Tests for per-thread stdout/stderr capture."""

import sys
import threading
from io import StringIO

import pytest

from houdini_mcp.tools._thread_output import capture_thread_output


@pytest.fixture
def saved_streams():
    return sys.stdout, sys.stderr


def test_foreign_thread_output_not_captured(saved_streams):
    """Another thread's prints must not land in this thread's buffer."""
    out, err = StringIO(), StringIO()
    in_capture = threading.Event()
    foreign_done = threading.Event()

    def foreign():
        in_capture.wait(5)
        # Sanity: the proxy is installed while we print.
        assert sys.stdout is not saved_streams[0]
        for _ in range(20):
            print("FOREIGN-LINE")
        foreign_done.set()

    t = threading.Thread(target=foreign)
    t.start()
    with capture_thread_output(out, err):
        in_capture.set()
        for _ in range(20):
            print("own-line")
            sys.stderr.write("own-err\n")
        assert foreign_done.wait(5)
    t.join(5)
    assert "FOREIGN-LINE" not in out.getvalue()
    assert "FOREIGN-LINE" not in err.getvalue()
    assert out.getvalue() == "own-line\n" * 20
    assert err.getvalue() == "own-err\n" * 20


def test_writelines_captured_to_right_buffers():
    out, err = StringIO(), StringIO()
    with capture_thread_output(out, err):
        sys.stdout.writelines(["a\n", "b\n"])
        sys.stderr.writelines(["err\n"])
    assert out.getvalue() == "a\nb\n"
    assert err.getvalue() == "err\n"


def test_writelines_accepts_generator():
    out, err = StringIO(), StringIO()
    with capture_thread_output(out, err):
        sys.stdout.writelines(f"{i}\n" for i in range(3))
    assert out.getvalue() == "0\n1\n2\n"
    assert err.getvalue() == ""


def test_foreign_thread_writelines_not_captured(saved_streams):
    """writelines from a thread without a capture must not reach another thread's buffer."""
    out, err = StringIO(), StringIO()
    in_capture = threading.Event()
    foreign_done = threading.Event()

    def foreign():
        in_capture.wait(5)
        assert sys.stdout is not saved_streams[0]
        for _ in range(20):
            sys.stdout.writelines(["FOREIGN-LINE\n"])
        foreign_done.set()

    t = threading.Thread(target=foreign)
    t.start()
    with capture_thread_output(out, err):
        in_capture.set()
        for _ in range(20):
            sys.stdout.writelines(["own-line\n"])
        assert foreign_done.wait(5)
    t.join(5)
    assert "FOREIGN-LINE" not in out.getvalue()
    assert out.getvalue() == "own-line\n" * 20


def test_direct_writes_captured_to_right_buffers():
    out, err = StringIO(), StringIO()
    with capture_thread_output(out, err):
        sys.stdout.write("to-out")
        sys.stderr.write("to-err")
        print("p-out")
        print("p-err", file=sys.stderr)
    assert out.getvalue() == "to-outp-out\n"
    assert err.getvalue() == "to-errp-err\n"


def test_streams_restored_after_exit(saved_streams):
    with capture_thread_output(StringIO(), StringIO()):
        assert sys.stdout is not saved_streams[0]
        assert sys.stderr is not saved_streams[1]
    assert sys.stdout is saved_streams[0]
    assert sys.stderr is saved_streams[1]


def test_nested_captures_restore(saved_streams):
    a_out, a_err, b_out, b_err = StringIO(), StringIO(), StringIO(), StringIO()
    with capture_thread_output(a_out, a_err):
        proxy = sys.stdout
        with capture_thread_output(b_out, b_err):
            assert sys.stdout is proxy
            print("inner")
        # Proxy stays installed and routing returns to the outer buffer.
        assert sys.stdout is proxy
        print("outer-again")
    assert a_out.getvalue() == "outer-again\n"
    assert sys.stdout is saved_streams[0]
    assert sys.stderr is saved_streams[1]
    assert b_out.getvalue() == "inner\n"


def test_concurrent_captures_share_proxy_and_restore(saved_streams):
    both_in = threading.Barrier(2, timeout=5)
    both_printed = threading.Barrier(2, timeout=5)
    results: dict[str, str] = {}
    errors: list[BaseException] = []

    def worker(name: str):
        out, err = StringIO(), StringIO()
        try:
            with capture_thread_output(out, err):
                both_in.wait()
                for _ in range(10):
                    print(name)
                both_printed.wait()
            results[name] = out.getvalue()
        except BaseException as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(n,)) for n in ("A", "B")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert not errors
    assert results == {"A": "A\n" * 10, "B": "B\n" * 10}
    assert sys.stdout is saved_streams[0]
    assert sys.stderr is saved_streams[1]


def test_exception_unregisters_and_restores(saved_streams):
    out, err = StringIO(), StringIO()
    with pytest.raises(RuntimeError, match="boom"), capture_thread_output(out, err):
        print("before")
        raise RuntimeError("boom")
    assert out.getvalue() == "before\n"
    assert sys.stdout is saved_streams[0]
    assert sys.stderr is saved_streams[1]
    # Writes after exit are no longer routed to the old buffer.
    print("after")
    assert "after" not in out.getvalue()


def test_proxy_delegates_attributes():
    with capture_thread_output(StringIO(), StringIO()):
        # StringIO original (pytest capture) or real stream: both expose isatty.
        assert isinstance(sys.stdout.isatty(), bool)
        sys.stdout.flush()


def test_capture_installs_when_stream_swapped_while_capture_outstanding(saved_streams):
    """A still-running capture (e.g. timed-out worker) must not stop a later one installing.

    pytest swaps sys.stdout between tests; model that by replacing the stream
    while an earlier capture is still active.
    """
    first_out, first_err = StringIO(), StringIO()
    late_out, late_err = StringIO(), StringIO()
    swapped_out, swapped_err = StringIO(), StringIO()
    with capture_thread_output(first_out, first_err):
        old_out, old_err = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = swapped_out, swapped_err
        try:
            with capture_thread_output(late_out, late_err):
                print("late")
            assert sys.stdout is swapped_out
            assert sys.stderr is swapped_err
        finally:
            sys.stdout, sys.stderr = old_out, old_err
    assert late_out.getvalue() == "late\n"
    assert swapped_out.getvalue() == ""
    assert sys.stdout is saved_streams[0]
    assert sys.stderr is saved_streams[1]
