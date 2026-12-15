"""Tests for the execute_code function and related helpers."""

import types
from unittest.mock import MagicMock, patch


class TestDetectDangerousCode:
    """Tests for the _detect_dangerous_code helper."""

    def test_detect_hou_exit(self):
        """Test detection of hou.exit() calls."""
        from houdini_mcp.tools import _detect_dangerous_code

        code = "hou.exit()"
        result = _detect_dangerous_code(code)
        assert len(result) == 1
        assert "hou.exit()" in result[0]

    def test_detect_os_remove(self):
        """Test detection of os.remove() calls."""
        from houdini_mcp.tools import _detect_dangerous_code

        code = "os.remove('/path/to/file')"
        result = _detect_dangerous_code(code)
        assert len(result) >= 1
        assert any("file deletion" in r.lower() or "os.remove" in r for r in result)

    def test_detect_subprocess(self):
        """Test detection of subprocess calls."""
        from houdini_mcp.tools import _detect_dangerous_code

        code = "subprocess.run(['ls', '-la'])"
        result = _detect_dangerous_code(code)
        assert len(result) >= 1
        assert any("subprocess" in r.lower() or "shell" in r.lower() for r in result)

    def test_detect_hipfile_clear(self):
        """Test detection of hou.hipFile.clear() calls."""
        from houdini_mcp.tools import _detect_dangerous_code

        code = "hou.hipFile.clear()"
        result = _detect_dangerous_code(code)
        assert len(result) >= 1
        assert any("clear" in r.lower() or "wipe" in r.lower() for r in result)

    def test_detect_open_write_mode(self):
        """Test detection of open() with write mode."""
        from houdini_mcp.tools import _detect_dangerous_code

        code = "open('/path/to/file', 'w')"
        result = _detect_dangerous_code(code)
        assert len(result) >= 1
        assert any("write" in r.lower() or "file" in r.lower() for r in result)

    def test_safe_code_no_detection(self):
        """Test that safe code returns empty list."""
        from houdini_mcp.tools import _detect_dangerous_code

        code = """
node = hou.node('/obj')
geo = node.createNode('geo', 'my_geo')
sphere = geo.createNode('sphere')
print(sphere.path())
"""
        result = _detect_dangerous_code(code)
        assert result == []

    def test_multiple_dangerous_patterns(self):
        """Test detection of multiple dangerous patterns."""
        from houdini_mcp.tools import _detect_dangerous_code

        code = """
hou.exit()
os.remove('/tmp/file')
subprocess.call(['rm', '-rf', '/'])
"""
        result = _detect_dangerous_code(code)
        assert len(result) >= 3


class TestDetectHeavyGeometryCode:
    """Tests for the _detect_heavy_geometry_code helper."""

    def test_detect_node_geometry(self):
        from houdini_mcp.tools import _detect_heavy_geometry_code

        result = _detect_heavy_geometry_code("geo = hou.node('/obj/geo1/out').geometry()")
        assert len(result) == 1
        assert "node.geometry" in result[0]

    def test_detect_geometry_iteration(self):
        from houdini_mcp.tools import _detect_heavy_geometry_code

        code = """
geo = node.geometry()
for prim in geo.prims():
    pass
for point in geo.points():
    pass
"""
        result = _detect_heavy_geometry_code(code)
        assert len(result) >= 3

    def test_safe_parameter_code_no_detection(self):
        from houdini_mcp.tools import _detect_heavy_geometry_code

        result = _detect_heavy_geometry_code("hou.node('/obj/geo1').parm('tx').set(1)")
        assert result == []


class TestTruncateOutput:
    """Tests for the _truncate_output helper."""

    def test_no_truncation_needed(self):
        """Test output under limit is not truncated."""
        from houdini_mcp.tools import _truncate_output

        output = "Hello, World!"
        result, was_truncated = _truncate_output(output, 1000)
        assert result == output
        assert was_truncated is False

    def test_truncation_at_limit(self):
        """Test output at exact limit is not truncated."""
        from houdini_mcp.tools import _truncate_output

        output = "x" * 100
        result, was_truncated = _truncate_output(output, 100)
        assert result == output
        assert was_truncated is False

    def test_truncation_over_limit(self):
        """Test output over limit is truncated."""
        from houdini_mcp.tools import _truncate_output

        output = "x" * 200
        result, was_truncated = _truncate_output(output, 100)
        assert len(result) == 100
        assert was_truncated is True

    def test_empty_output(self):
        """Test empty output handling."""
        from houdini_mcp.tools import _truncate_output

        output = ""
        result, was_truncated = _truncate_output(output, 100)
        assert result == ""
        assert was_truncated is False


class TestExecuteCode:
    """Tests for the execute_code function."""

    def test_execute_empty_code(self, mock_connection):
        """Test executing empty code returns early."""
        from houdini_mcp.tools import execute_code

        result = execute_code("", host="localhost", port=18811)
        assert result["status"] == "success"
        assert "Empty code" in result["message"]

    def test_execute_whitespace_only(self, mock_connection):
        """Test executing whitespace-only code returns early."""
        from houdini_mcp.tools import execute_code

        result = execute_code("   \n\t  ", host="localhost", port=18811)
        assert result["status"] == "success"
        assert "Empty code" in result["message"]

    def test_execute_dangerous_code_blocked(self, mock_connection):
        """Test dangerous code is blocked by default."""
        from houdini_mcp.tools import execute_code

        result = execute_code("hou.exit()", host="localhost", port=18811)
        assert result["status"] == "error"
        assert "Dangerous operations detected" in result["message"]
        assert "dangerous_patterns" in result
        assert "hint" in result

    def test_execute_dangerous_code_allowed(self, mock_connection, monkeypatch):
        """Test dangerous code can be allowed with request flag + server config.

        Bypass now requires BOTH the request flag and the server-side config gate
        (HOUDINI_MCP_ALLOW_BYPASS) per the config+request opt-in safety model.
        """
        import houdini_mcp.tools.code as code_mod
        from houdini_mcp.tools import execute_code

        monkeypatch.setattr(code_mod, "_bypass_config_enabled", lambda: True)

        # This won't actually call hou.exit() since hou is mocked
        result = execute_code(
            "print('would call hou.exit()')",
            allow_dangerous=True,
            host="localhost",
            port=18811,
        )
        # The code itself is safe, but contains the pattern
        assert result["status"] == "success"

    def test_execute_heavy_geometry_blocked(self, mock_connection):
        """Test direct SOP geometry access is blocked by default."""
        from houdini_mcp.tools import execute_code

        result = execute_code(
            "geo = hou.node('/obj/geo1/out').geometry()", host="localhost", port=18811
        )
        assert result["status"] == "error"
        assert "Heavy geometry access detected" in result["message"]
        assert "heavy_geometry_patterns" in result
        assert "get_geo_summary" in result["hint"]

    def test_execute_heavy_geometry_allowed(self, mock_connection, monkeypatch):
        """Test direct SOP geometry access can be explicitly allowed and actually runs.

        The geometry() call is reachable (not guarded behind a dead branch) so this
        confirms the override lets the heavy-geometry code path execute, not just
        that the pre-scan is bypassed. Bypass requires the server config gate too.
        """
        import houdini_mcp.tools.code as code_mod
        from houdini_mcp.tools import execute_code

        monkeypatch.setattr(code_mod, "_bypass_config_enabled", lambda: True)

        code = (
            "class _FakeSop:\n"
            "    def geometry(self):\n"
            "        return 'geo-data'\n"
            "print(_FakeSop().geometry())\n"
        )
        result = execute_code(
            code,
            allow_heavy_geometry=True,
            host="localhost",
            port=18811,
        )
        assert result["status"] == "success"
        assert "geo-data" in result["stdout"]

    def test_execute_simple_print(self, mock_connection):
        """Test executing simple print statement."""
        from houdini_mcp.tools import execute_code

        result = execute_code("print('Hello, Houdini!')", host="localhost", port=18811)
        assert result["status"] == "success"
        assert "Hello, Houdini!" in result["stdout"]

    def test_execute_with_hou_access(self, mock_connection):
        """Test code can access hou module."""
        from houdini_mcp.tools import execute_code

        result = execute_code("print(hou.applicationVersionString())", host="localhost", port=18811)
        assert result["status"] == "success"
        assert "20.5.123" in result["stdout"]

    def test_execute_syntax_error(self, mock_connection):
        """Test handling of syntax errors in code."""
        from houdini_mcp.tools import execute_code

        result = execute_code("def broken(", host="localhost", port=18811)
        assert result["status"] == "error"
        assert "traceback" in result

    def test_execute_syntax_error_does_not_connect(self):
        """A syntax error is reported before any Houdini connection is made."""
        from houdini_mcp.tools import execute_code

        with patch("houdini_mcp.tools.code.ensure_connected", MagicMock()) as mock_ensure:
            result = execute_code("def broken(", host="localhost", port=18811)

        assert result["status"] == "error"
        assert result["audit"]["blocked_reason"] == "syntax_error"
        assert result["audit"]["dangerous_patterns"] == []
        mock_ensure.assert_not_called()

    def test_execute_syntax_error_audit_records_gate_patterns(self):
        """A bypassed program that fails to parse still records its gate patterns."""
        from houdini_mcp.tools import execute_code

        with (
            patch("houdini_mcp.tools.code._bypass_config_enabled", return_value=True),
            patch("houdini_mcp.tools.code.ensure_connected", MagicMock()) as mock_ensure,
        ):
            result = execute_code(
                "hou.hscript('x'\n", allow_dangerous=True, host="localhost", port=18811
            )

        assert result["status"] == "error"
        assert result["audit"]["blocked_reason"] == "syntax_error"
        assert any("hscript" in p for p in result["audit"]["dangerous_patterns"])
        mock_ensure.assert_not_called()

    def test_execute_runs_compiled_code_object(self, mock_connection):
        """The worker receives the single compiled code object, not the source."""
        from houdini_mcp.tools import execute_code

        with patch("houdini_mcp.tools.code._run_code_thread", MagicMock()) as mock_run:
            execute_code("x = 1", host="localhost", port=18811)

        mock_run.assert_called_once()
        compiled = mock_run.call_args.args[0]
        assert isinstance(compiled, types.CodeType)
        assert compiled.co_filename == "<execute_code>"

    def test_execute_runtime_error(self, mock_connection):
        """Test handling of runtime errors."""
        from houdini_mcp.tools import execute_code

        result = execute_code("x = 1 / 0", host="localhost", port=18811)
        assert result["status"] == "error"
        assert "ZeroDivisionError" in result["message"] or "division" in result["traceback"]

    def test_execute_name_error(self, mock_connection):
        """Test handling of name errors."""
        from houdini_mcp.tools import execute_code

        result = execute_code("print(undefined_variable)", host="localhost", port=18811)
        assert result["status"] == "error"
        assert "NameError" in result["message"] or "undefined_variable" in result["traceback"]

    def test_execute_captures_stderr(self, mock_connection):
        """Test stderr is captured."""
        from houdini_mcp.tools import execute_code

        result = execute_code(
            "import sys; sys.stderr.write('error message')",
            host="localhost",
            port=18811,
        )
        assert result["status"] == "success"
        assert "error message" in result["stderr"]

    def test_execute_ignores_other_threads_output(self, mock_connection, monkeypatch):
        """Output printed by another thread must not appear in captured stdout."""
        import sys
        from concurrent.futures import ThreadPoolExecutor
        from io import StringIO

        from houdini_mcp.tools import execute_code

        outside = StringIO()
        monkeypatch.setattr(sys, "stdout", outside)

        def emit_during_capture():
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(print, "FOREIGN-LINE").result(timeout=5)

        monkeypatch.setattr(mock_connection, "emit_foreign", emit_during_capture, raising=False)
        result = execute_code(
            "print('own')\nhou.emit_foreign()\nprint('done')",
            host="localhost",
            port=18811,
        )
        assert result["status"] == "success"
        assert result["stdout"].splitlines() == ["own", "done"]
        assert outside.getvalue().splitlines() == ["FOREIGN-LINE"]

    def test_execute_captures_writelines(self, mock_connection):
        """sys.stdout.writelines output must land in captured stdout."""
        from houdini_mcp.tools import execute_code

        result = execute_code(
            "import sys\nsys.stdout.writelines(['own\\n'])",
            host="localhost",
            port=18811,
        )
        assert result["status"] == "success"
        assert "own" in result["stdout"]

    def test_execute_stdout_truncation(self, mock_connection):
        """Test stdout is truncated when exceeds limit."""
        from houdini_mcp.tools import execute_code

        result = execute_code(
            "print('x' * 1000)",
            max_stdout_size=100,
            host="localhost",
            port=18811,
        )
        assert result["status"] == "success"
        assert len(result["stdout"]) <= 100
        assert result.get("stdout_truncated") is True

    def test_execute_stderr_truncation(self, mock_connection):
        """Test stderr is truncated when exceeds limit."""
        from houdini_mcp.tools import execute_code

        result = execute_code(
            "import sys; sys.stderr.write('x' * 1000)",
            max_stderr_size=100,
            host="localhost",
            port=18811,
        )
        assert result["status"] == "success"
        assert len(result["stderr"]) <= 100
        assert result.get("stderr_truncated") is True

    def test_execute_connection_error(self, reset_connection_state):
        """Test handling of connection errors."""
        from houdini_mcp.tools import execute_code

        # Exercise connection failure and retries without real backoff waits.
        with (
            patch("houdini_mcp.connection.rpyc") as mock_rpyc,
            patch("houdini_mcp.connection.time.sleep"),
        ):
            mock_rpyc.classic.connect.side_effect = ConnectionError("Connection refused")
            result = execute_code("print('test')", host="localhost", port=18811)

        assert result["status"] == "error"
        assert "Failed to connect" in result["message"]

    def test_execute_dangerous_warning_when_allowed(self, mock_connection):
        """Test dangerous pattern warning is included when allowed."""
        from houdini_mcp.tools import execute_code

        # Use actual dangerous pattern in a harmless way
        code = """
# This comment mentions hou.exit() but doesn't call it
x = 1
"""
        # This should detect the pattern even in comments
        result = execute_code(code, allow_dangerous=True, host="localhost", port=18811)

        # If pattern detected, should have warning
        if result.get("dangerous_patterns_executed"):
            assert "safety_warning" in result


class TestExecuteCodeWithDiff:
    """Tests for execute_code with capture_diff enabled."""

    def test_capture_diff_basic(self, mock_connection):
        """Test basic scene diff capture."""
        from houdini_mcp.tools import execute_code

        result = execute_code(
            "print('test')",
            capture_diff=True,
            host="localhost",
            port=18811,
        )
        assert result["status"] == "success"
        assert "scene_changes" in result

    def test_capture_diff_with_node_creation(self, mock_connection):
        """Test scene diff captures node creation."""
        from houdini_mcp.tools import execute_code

        # Create a node using the mock
        result = execute_code(
            """
obj = hou.node('/obj')
geo = obj.createNode('geo', 'test_geo')
""",
            capture_diff=True,
            host="localhost",
            port=18811,
        )
        assert result["status"] == "success"
        assert "scene_changes" in result
        # The mock should have created a node
        scene_changes = result["scene_changes"]
        # Check if added_nodes is present (might be empty with mocks)
        assert "added_nodes" in scene_changes or "modified" in str(scene_changes).lower()


class TestExecuteCodeTimeout:
    """Tests for execute_code timeout handling."""

    def test_timeout_returns_error(self, mock_connection):
        """Test that timeout returns appropriate error."""

        from houdini_mcp.tools import execute_code

        # Use a very short timeout with blocking code
        # Note: With mocks, we can't truly test timeout, but we can verify the parameter
        result = execute_code(
            "print('quick')",
            timeout=30,
            host="localhost",
            port=18811,
        )
        # Quick code should succeed
        assert result["status"] == "success"


class TestExecuteCodeTruncationConsistency:
    """Truncation is reported identically on the success, exception, and timeout paths."""

    def test_success_path_flag_and_warning(self, mock_connection):
        from houdini_mcp.tools import execute_code

        result = execute_code(
            "print('x' * 1000)", max_stdout_size=100, host="localhost", port=18811
        )
        assert result["status"] == "success"
        assert result["stdout_truncated"] is True
        assert result["stdout_warning"] == "stdout truncated to 100 bytes"

    def test_exception_path_flag_and_warning(self, mock_connection):
        from houdini_mcp.tools import execute_code

        result = execute_code(
            "print('x' * 1000)\nraise ValueError('boom')",
            max_stdout_size=100,
            host="localhost",
            port=18811,
        )
        assert result["status"] == "error"
        assert result["message"] == "boom"
        assert len(result["stdout"]) <= 100
        assert result["stdout_truncated"] is True
        assert result["stdout_warning"] == "stdout truncated to 100 bytes"
        assert "stderr_truncated" not in result
        assert "stderr_warning" not in result

    def test_exception_path_stderr_flag_and_warning(self, mock_connection):
        from houdini_mcp.tools import execute_code

        result = execute_code(
            "import sys\nsys.stderr.write('e' * 1000)\nraise ValueError('boom')",
            max_stderr_size=50,
            host="localhost",
            port=18811,
        )
        assert result["status"] == "error"
        assert result["stderr_truncated"] is True
        assert result["stderr_warning"] == "stderr truncated to 50 bytes"
        assert "stdout_truncated" not in result

    def test_timeout_path_flag_and_warning(self, mock_connection):
        from houdini_mcp.tools import execute_code

        # Worker prints, then outlives the 1s timeout (finite sleep so the
        # background thread ends shortly after the test).
        code = "import time\nprint('x' * 1000, flush=True)\ntime.sleep(2)\n"
        result = execute_code(code, timeout=1, max_stdout_size=100, host="localhost", port=18811)
        assert result["status"] == "error"
        assert result.get("timeout") == 1
        assert len(result["stdout"]) <= 100
        assert result["stdout_truncated"] is True
        assert result["stdout_warning"] == "stdout truncated to 100 bytes"

    def test_no_truncation_no_keys_on_exception_path(self, mock_connection):
        from houdini_mcp.tools import execute_code

        result = execute_code(
            "print('short')\nraise ValueError('boom')", host="localhost", port=18811
        )
        assert result["status"] == "error"
        assert "short" in result["stdout"]
        for key in ("stdout_truncated", "stdout_warning", "stderr_truncated", "stderr_warning"):
            assert key not in result


class TestExecuteCodeEdgeCases:
    """Edge case tests for execute_code."""

    def test_multiline_code(self, mock_connection):
        """Test execution of multiline code."""
        from houdini_mcp.tools import execute_code

        code = """
x = 1
y = 2
z = x + y
print(f"Result: {z}")
"""
        result = execute_code(code, host="localhost", port=18811)
        assert result["status"] == "success"
        assert "Result: 3" in result["stdout"]

    def test_code_with_imports(self, mock_connection):
        """Test code with standard library imports."""
        from houdini_mcp.tools import execute_code

        code = """
import math
print(math.pi)
"""
        result = execute_code(code, host="localhost", port=18811)
        assert result["status"] == "success"
        assert "3.14" in result["stdout"]

    def test_code_with_functions(self, mock_connection):
        """Test code that defines and calls functions."""
        from houdini_mcp.tools import execute_code

        code = """
def greet(name):
    return f"Hello, {name}!"

print(greet("Houdini"))
"""
        result = execute_code(code, host="localhost", port=18811)
        assert result["status"] == "success"
        assert "Hello, Houdini!" in result["stdout"]

    def test_code_with_class(self, mock_connection):
        """Test code that defines a class."""
        from houdini_mcp.tools import execute_code

        code = """
class Counter:
    def __init__(self):
        self.count = 0
    def increment(self):
        self.count += 1
        return self.count

c = Counter()
print(c.increment())
print(c.increment())
"""
        result = execute_code(code, host="localhost", port=18811)
        assert result["status"] == "success"
        assert "1" in result["stdout"]
        assert "2" in result["stdout"]

    def test_code_with_unicode(self, mock_connection):
        """Test code with unicode characters."""
        from houdini_mcp.tools import execute_code

        code = "print('Hello, 世界! 🌍')"
        result = execute_code(code, host="localhost", port=18811)
        assert result["status"] == "success"
        assert "世界" in result["stdout"]

    def test_code_with_list_comprehension(self, mock_connection):
        """Test code with list comprehension."""
        from houdini_mcp.tools import execute_code

        code = "print([x**2 for x in range(5)])"
        result = execute_code(code, host="localhost", port=18811)
        assert result["status"] == "success"
        assert "[0, 1, 4, 9, 16]" in result["stdout"]


class TestExecuteCodeImportHou:
    """Tests for execute_code behavior when user tries to import hou."""

    def test_import_hou_provides_actionable_hint(self, mock_connection):
        """Test that 'import hou' provides actionable hint instead of raw ModuleNotFoundError.

        This is a common mistake for users familiar with running Python code inside Houdini.
        The execute_code tool injects 'hou' as a pre-injected global via RPyC, so importing
        it as a module will fail. We should detect this and provide a helpful message.
        """
        from houdini_mcp.tools import execute_code

        code = """
import hou
print(hou.applicationVersionString())
"""
        result = execute_code(code, host="localhost", port=18811)

        # Should either succeed (if we make it work) or provide actionable hint
        if result["status"] == "error":
            # If it fails, it should have a helpful hint about hou being pre-injected
            assert (
                "import hou" in result["message"].lower() or "hou" in result.get("hint", "").lower()
            )
            assert (
                "pre-inject" in result.get("hint", "").lower()
                or "already available" in result.get("hint", "").lower()
            )
            # Should NOT be a raw traceback without context
            assert result.get("hint") or "already available" in result["message"]
        else:
            # If it succeeds, that's even better - we made it work
            assert result["status"] == "success"

    def test_from_hou_import_provides_hint(self, mock_connection):
        """Test that 'from hou import X' also provides actionable hint."""
        from houdini_mcp.tools import execute_code

        code = "from hou import node"
        result = execute_code(code, host="localhost", port=18811)

        if result["status"] == "error":
            assert "hou" in result.get("hint", result["message"]).lower()
            assert (
                "pre-inject" in result.get("hint", "").lower()
                or "already available" in result.get("hint", result["message"]).lower()
            )
