"""Tests for the Houdini MCP tools."""

import errno
import re
import socket
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from tests.conftest import MockHouNode


class TestGetSceneInfo:
    """Tests for the get_scene_info function."""

    def test_get_scene_info_success(self, mock_connection):
        """Test getting scene info successfully."""
        from houdini_mcp.tools import get_scene_info

        result = get_scene_info("localhost", 18811)

        assert result["status"] == "success"
        assert result["hip_file"] == "/path/to/test.hip"
        assert result["houdini_version"] == "20.5.123"

    def test_get_scene_info_with_nodes(self, mock_connection):
        """Test getting scene info with nodes in /obj."""
        from houdini_mcp.tools import get_scene_info

        # Add some child nodes to /obj
        obj_node = mock_connection.node("/obj")
        geo1 = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo")
        cam1 = MockHouNode(path="/obj/cam1", name="cam1", node_type="cam")
        obj_node._children = [geo1, cam1]

        result = get_scene_info("localhost", 18811)

        assert result["status"] == "success"
        assert result["node_count"] == 2
        assert len(result["nodes"]) == 2
        assert result["nodes"][0]["name"] == "geo1"
        assert result["nodes"][1]["name"] == "cam1"

    def test_get_scene_info_empty_scene(self, mock_connection):
        """Test getting scene info with empty scene."""
        from houdini_mcp.tools import get_scene_info

        result = get_scene_info("localhost", 18811)

        assert result["status"] == "success"
        assert result["node_count"] == 0
        assert result["nodes"] == []

    def test_get_scene_info_connection_error(self, reset_connection_state):
        """Test get_scene_info handles connection errors."""
        from houdini_mcp.tools import get_scene_info

        # Exercise connection failure and retries without real backoff waits.
        with (
            patch("houdini_mcp.connection.rpyc") as mock_rpyc,
            patch("houdini_mcp.connection.time.sleep"),
        ):
            mock_rpyc.classic.connect.side_effect = ConnectionError("Connection refused")
            result = get_scene_info("localhost", 18811)

        assert result["status"] == "error"
        assert "Failed to connect" in result["message"]


class TestCreateNode:
    """Tests for the create_node function."""

    def test_create_node_success(self, mock_connection):
        """Test creating a node successfully."""
        from houdini_mcp.tools import create_node

        result = create_node("geo", "/obj", "my_geo", host="localhost", port=18811)

        assert result["status"] == "success"
        assert result["node_path"] == "/obj/my_geo"
        assert result["node_type"] == "geo"
        assert result["node_name"] == "my_geo"

    def test_create_node_auto_name(self, mock_connection):
        """Test creating a node with auto-generated name."""
        from houdini_mcp.tools import create_node

        result = create_node("sphere", "/obj", None, host="localhost", port=18811)

        assert result["status"] == "success"
        assert "sphere" in result["node_path"]

    def test_create_node_parent_not_found(self, mock_connection):
        """Test creating a node with non-existent parent."""
        from houdini_mcp.tools import create_node

        result = create_node("geo", "/obj/nonexistent", None, host="localhost", port=18811)

        assert result["status"] == "error"
        assert "Parent node not found" in result["message"]

    def test_create_node_different_types(self, mock_connection):
        """Test creating different node types."""
        from houdini_mcp.tools import create_node

        for node_type in ["geo", "cam", "null", "light"]:
            result = create_node(
                node_type, "/obj", f"test_{node_type}", host="localhost", port=18811
            )
            assert result["status"] == "success"
            assert result["node_type"] == node_type


class TestExecuteCode:
    """Tests for the execute_code function."""

    def test_execute_code_success(self, mock_connection):
        """Test executing code successfully."""
        from houdini_mcp.tools import execute_code

        result = execute_code("x = 1 + 1", host="localhost", port=18811, capture_diff=False)

        assert result["status"] == "success"
        assert "stdout" in result
        assert "stderr" in result

    def test_execute_code_with_print(self, mock_connection):
        """Test executing code that prints output."""
        from houdini_mcp.tools import execute_code

        result = execute_code(
            "print('hello world')", host="localhost", port=18811, capture_diff=False
        )

        assert result["status"] == "success"
        assert "hello world" in result["stdout"]

    def test_execute_code_with_error(self, mock_connection):
        """Test executing code that raises an error."""
        from houdini_mcp.tools import execute_code

        result = execute_code(
            "raise ValueError('test error')", host="localhost", port=18811, capture_diff=False
        )

        assert result["status"] == "error"
        assert "test error" in result["message"]
        assert "traceback" in result

    def test_execute_code_with_diff(self, mock_connection):
        """Test executing code with scene diff capture."""
        from houdini_mcp.tools import execute_code

        result = execute_code("x = 1", host="localhost", port=18811, capture_diff=True)

        assert result["status"] == "success"
        assert "scene_changes" in result

    def test_execute_code_syntax_error(self, mock_connection):
        """Test executing code with syntax error."""
        from houdini_mcp.tools import execute_code

        result = execute_code("def broken(", host="localhost", port=18811, capture_diff=False)

        assert result["status"] == "error"
        assert "traceback" in result

    def test_execute_code_has_hou_available(self, mock_connection):
        """Test that hou module is available in executed code."""
        from houdini_mcp.tools import execute_code

        # This should not raise - hou should be available
        result = execute_code(
            "version = hou.applicationVersionString()",
            host="localhost",
            port=18811,
            capture_diff=False,
        )

        assert result["status"] == "success"

    def test_execute_code_captures_stderr(self, mock_connection):
        """Test that stderr is captured."""
        from houdini_mcp.tools import execute_code

        result = execute_code(
            "import sys; sys.stderr.write('error output')",
            host="localhost",
            port=18811,
            capture_diff=False,
        )

        assert result["status"] == "success"
        assert "error output" in result["stderr"]


class TestExecuteCodeSafetyRails:
    """Tests for execute_code safety rails (HDMCP-11)."""

    # --- Dangerous Pattern Detection Tests ---

    def test_detects_hou_exit(self, mock_connection):
        """Test detection of hou.exit() pattern."""
        from houdini_mcp.tools import execute_code

        result = execute_code("hou.exit()", host="localhost", port=18811, capture_diff=False)

        assert result["status"] == "error"
        assert "Dangerous operations detected" in result["message"]
        assert "dangerous_patterns" in result
        assert any("hou.exit()" in p for p in result["dangerous_patterns"])
        assert "hint" in result
        assert "allow_dangerous" in result["hint"]

    def test_detects_os_remove(self, mock_connection):
        """Test detection of os.remove() pattern."""
        from houdini_mcp.tools import execute_code

        result = execute_code(
            "import os; os.remove('/tmp/file')", host="localhost", port=18811, capture_diff=False
        )

        assert result["status"] == "error"
        assert "dangerous_patterns" in result
        assert any("os.remove()" in p for p in result["dangerous_patterns"])

    def test_detects_os_unlink(self, mock_connection):
        """Test detection of os.unlink() pattern."""
        from houdini_mcp.tools import execute_code

        result = execute_code(
            "import os; os.unlink('/tmp/file')", host="localhost", port=18811, capture_diff=False
        )

        assert result["status"] == "error"
        assert any("os.unlink()" in p for p in result["dangerous_patterns"])

    def test_detects_shutil_rmtree(self, mock_connection):
        """Test detection of shutil.rmtree() pattern."""
        from houdini_mcp.tools import execute_code

        result = execute_code(
            "import shutil; shutil.rmtree('/tmp/dir')",
            host="localhost",
            port=18811,
            capture_diff=False,
        )

        assert result["status"] == "error"
        assert any("shutil.rmtree()" in p for p in result["dangerous_patterns"])

    def test_detects_subprocess(self, mock_connection):
        """Test detection of subprocess pattern."""
        from houdini_mcp.tools import execute_code

        result = execute_code(
            "import subprocess; subprocess.run(['ls'])",
            host="localhost",
            port=18811,
            capture_diff=False,
        )

        assert result["status"] == "error"
        assert any("subprocess" in p for p in result["dangerous_patterns"])

    def test_detects_os_system(self, mock_connection):
        """Test detection of os.system() pattern."""
        from houdini_mcp.tools import execute_code

        result = execute_code(
            "import os; os.system('ls')", host="localhost", port=18811, capture_diff=False
        )

        assert result["status"] == "error"
        assert any("os.system()" in p for p in result["dangerous_patterns"])

    def test_detects_open_write_mode(self, mock_connection):
        """Test detection of open() with write mode."""
        from houdini_mcp.tools import execute_code

        result = execute_code(
            "f = open('/tmp/file', 'w')", host="localhost", port=18811, capture_diff=False
        )

        assert result["status"] == "error"
        assert any("open()" in p for p in result["dangerous_patterns"])

    def test_detects_open_append_mode(self, mock_connection):
        """Test detection of open() with append mode."""
        from houdini_mcp.tools import execute_code

        result = execute_code(
            "f = open('/tmp/file', 'a')", host="localhost", port=18811, capture_diff=False
        )

        assert result["status"] == "error"
        assert any("open()" in p for p in result["dangerous_patterns"])

    def test_detects_hipfile_clear(self, mock_connection):
        """Test detection of hou.hipFile.clear() pattern."""
        from houdini_mcp.tools import execute_code

        result = execute_code(
            "hou.hipFile.clear()", host="localhost", port=18811, capture_diff=False
        )

        assert result["status"] == "error"
        assert any("hou.hipFile.clear()" in p for p in result["dangerous_patterns"])

    def test_detects_multiple_dangerous_patterns(self, mock_connection):
        """Test detection of multiple dangerous patterns in one code block."""
        from houdini_mcp.tools import execute_code

        code = """
import os
import subprocess
os.remove('/tmp/file')
subprocess.run(['ls'])
        """
        result = execute_code(code, host="localhost", port=18811, capture_diff=False)

        assert result["status"] == "error"
        assert len(result["dangerous_patterns"]) >= 2

    def test_allows_safe_code(self, mock_connection):
        """Test that safe code passes detection."""
        from houdini_mcp.tools import execute_code

        safe_code = """
node = hou.node('/obj')
print('Hello')
x = 1 + 2
        """
        result = execute_code(safe_code, host="localhost", port=18811, capture_diff=False)

        assert result["status"] == "success"

    def test_allow_dangerous_flag(self, mock_connection, monkeypatch):
        """Test that allow_dangerous=True + config gate allows dangerous code to execute."""
        import houdini_mcp.tools.code as code_mod
        from houdini_mcp.tools import execute_code

        monkeypatch.setattr(code_mod, "_bypass_config_enabled", lambda: True)

        # Use a pattern that would be detected but won't actually cause harm in mock
        result = execute_code(
            "x = 'hou.exit()'  # Just a string, not actual call",
            host="localhost",
            port=18811,
            capture_diff=False,
            allow_dangerous=True,
        )

        # Should succeed since code is actually safe (just contains pattern in string)
        assert result["status"] == "success"

    def test_allow_dangerous_includes_warnings(self, mock_connection, monkeypatch):
        """Test that an approved bypass includes safety warnings in response."""
        import houdini_mcp.tools.code as code_mod
        from houdini_mcp.tools import execute_code

        monkeypatch.setattr(code_mod, "_bypass_config_enabled", lambda: True)

        # This code contains a pattern but we allow it
        result = execute_code(
            "print('Would call hou.exit() but just printing')",
            host="localhost",
            port=18811,
            capture_diff=False,
            allow_dangerous=True,
        )

        # Code actually runs (pattern is in string), but warnings should be present
        assert result["status"] == "success"
        assert "dangerous_patterns_executed" in result
        assert "safety_warning" in result

    # --- Output Size Cap Tests ---

    def test_stdout_truncation(self, mock_connection):
        """Test that large stdout is truncated."""
        from houdini_mcp.tools import execute_code

        # Generate output larger than 100 bytes (using small size for test)
        code = "print('x' * 200)"
        result = execute_code(
            code, host="localhost", port=18811, capture_diff=False, max_stdout_size=100
        )

        assert result["status"] == "success"
        assert len(result["stdout"]) <= 100
        assert result["stdout_truncated"] is True
        assert "stdout_warning" in result

    def test_stderr_truncation(self, mock_connection):
        """Test that large stderr is truncated."""
        from houdini_mcp.tools import execute_code

        code = "import sys; sys.stderr.write('y' * 200)"
        result = execute_code(
            code, host="localhost", port=18811, capture_diff=False, max_stderr_size=100
        )

        assert result["status"] == "success"
        assert len(result["stderr"]) <= 100
        assert result["stderr_truncated"] is True
        assert "stderr_warning" in result

    def test_no_truncation_within_limits(self, mock_connection):
        """Test that output within limits is not truncated."""
        from houdini_mcp.tools import execute_code

        code = "print('hello')"
        result = execute_code(
            code, host="localhost", port=18811, capture_diff=False, max_stdout_size=100000
        )

        assert result["status"] == "success"
        assert "stdout_truncated" not in result
        assert "stderr_truncated" not in result

    def test_default_size_limits(self, mock_connection):
        """Test that default size limits are applied."""
        from houdini_mcp.tools import execute_code

        # Just verify the function works with defaults
        result = execute_code("print('test')", host="localhost", port=18811, capture_diff=False)

        assert result["status"] == "success"

    # --- Scene Diff Size Limit Tests ---

    def test_diff_truncation(self, mock_connection):
        """Test that scene diff is truncated when exceeding max_diff_nodes."""
        from houdini_mcp.tools import execute_code

        # Start with empty /obj
        obj_node = mock_connection.node("/obj")
        obj_node._children = []

        # Instead, let's directly test the truncation logic in the result building
        # by patching _serialize_scene_state to return different before/after states
        from unittest.mock import patch

        # Mock the before state (empty) and after state (many nodes)
        before_state = []
        after_state = [
            {"path": f"/obj/node{i}", "type": "geo", "name": f"node{i}", "children": []}
            for i in range(10)
        ]

        call_count = [0]

        def mock_serialize(hou):
            call_count[0] += 1
            if call_count[0] == 1:
                return before_state  # Before execution
            else:
                return after_state  # After execution

        with patch("houdini_mcp.tools.code._serialize_scene_state", side_effect=mock_serialize):
            result = execute_code(
                "pass", host="localhost", port=18811, capture_diff=True, max_diff_nodes=5
            )

        assert result["status"] == "success"
        assert "scene_changes" in result
        assert len(result["scene_changes"]["added_nodes"]) == 5  # Truncated to max_diff_nodes
        assert result["diff_truncated"] is True
        assert "diff_warning" in result

    def test_no_diff_truncation_within_limits(self, mock_connection):
        """Test that scene diff is not truncated when within limits."""
        import houdini_mcp.tools as tools_module
        from houdini_mcp.tools import execute_code

        # Small diff that shouldn't trigger truncation
        tools_module._before_scene = []
        tools_module._after_scene = [
            {"path": "/obj/node1", "type": "geo", "name": "node1", "children": []}
        ]

        result = execute_code(
            "x = 1", host="localhost", port=18811, capture_diff=True, max_diff_nodes=1000
        )

        assert result["status"] == "success"
        assert "diff_truncated" not in result

    # --- Timeout Tests ---

    def test_timeout_parameter_accepted(self, mock_connection):
        """Test that timeout parameter is accepted."""
        from houdini_mcp.tools import execute_code

        # Quick code that should complete before timeout
        result = execute_code("x = 1", host="localhost", port=18811, capture_diff=False, timeout=10)

        assert result["status"] == "success"

    def test_timeout_error_message(self, mock_connection):
        """Test timeout error message format (using mock to simulate)."""

        from houdini_mcp.tools import execute_code

        # We can't easily test actual timeout with mock, but we can verify
        # the code structure handles it. For a real timeout test, we'd need
        # an integration test with actual Houdini.

        # Just verify normal code completes within reasonable timeout
        result = execute_code(
            "print('fast')", host="localhost", port=18811, capture_diff=False, timeout=30
        )
        assert result["status"] == "success"

    # --- Empty Code Edge Case ---

    def test_empty_code_string(self, mock_connection):
        """Test handling of empty code string."""
        from houdini_mcp.tools import execute_code

        result = execute_code("", host="localhost", port=18811, capture_diff=False)

        assert result["status"] == "success"
        assert result["stdout"] == ""
        assert result["stderr"] == ""
        assert "Empty code" in result.get("message", "")

    def test_whitespace_only_code(self, mock_connection):
        """Test handling of whitespace-only code."""
        from houdini_mcp.tools import execute_code

        result = execute_code("   \n\t  ", host="localhost", port=18811, capture_diff=False)

        assert result["status"] == "success"
        assert "Empty code" in result.get("message", "")

    # --- Unicode Support ---

    def test_unicode_in_stdout(self, mock_connection):
        """Test that unicode in stdout is handled correctly."""
        from houdini_mcp.tools import execute_code

        result = execute_code(
            "print('Hello 世界 🌍')", host="localhost", port=18811, capture_diff=False
        )

        assert result["status"] == "success"
        assert "世界" in result["stdout"]
        assert "🌍" in result["stdout"]

    def test_unicode_in_stderr(self, mock_connection):
        """Test that unicode in stderr is handled correctly."""
        from houdini_mcp.tools import execute_code

        result = execute_code(
            "import sys; sys.stderr.write('错误 ⚠️')",
            host="localhost",
            port=18811,
            capture_diff=False,
        )

        assert result["status"] == "success"
        assert "错误" in result["stderr"]

    # --- Backward Compatibility ---

    def test_backward_compatible_signature(self, mock_connection):
        """Test that existing calls without new params still work."""
        from houdini_mcp.tools import execute_code

        # Call with keyword args
        result = execute_code("x = 1", host="localhost", port=18811)
        assert result["status"] == "success"

        # With capture_diff=True
        result = execute_code("x = 1", host="localhost", port=18811, capture_diff=True)
        assert result["status"] == "success"
        assert "scene_changes" in result

        # With capture_diff=False
        result = execute_code("x = 1", host="localhost", port=18811, capture_diff=False)
        assert result["status"] == "success"
        assert "scene_changes" not in result


class TestDangerousPatternDetection:
    """Unit tests for the _detect_dangerous_code helper function."""

    def test_detect_function_exists(self):
        """Test that _detect_dangerous_code function exists."""
        from houdini_mcp.tools import _detect_dangerous_code

        assert callable(_detect_dangerous_code)

    def test_detect_empty_code(self):
        """Test detection on empty code."""
        from houdini_mcp.tools import _detect_dangerous_code

        result = _detect_dangerous_code("")
        assert result == []

    def test_detect_safe_code(self):
        """Test detection on safe code."""
        from houdini_mcp.tools import _detect_dangerous_code

        result = _detect_dangerous_code("print('hello world')")
        assert result == []

    def test_detect_single_pattern(self):
        """Test detection of single dangerous pattern."""
        from houdini_mcp.tools import _detect_dangerous_code

        result = _detect_dangerous_code("hou.exit()")
        assert len(result) == 1
        assert "hou.exit()" in result[0]

    def test_detect_multiple_patterns(self):
        """Test detection of multiple dangerous patterns."""
        from houdini_mcp.tools import _detect_dangerous_code

        code = """
import os
import subprocess
os.remove('/file')
subprocess.call(['cmd'])
        """
        result = _detect_dangerous_code(code)
        assert len(result) >= 2

    def test_pattern_in_comment_still_detected(self):
        """Test that patterns in comments are still detected (conservative approach)."""
        from houdini_mcp.tools import _detect_dangerous_code

        # We intentionally detect patterns even in comments for safety
        result = _detect_dangerous_code("# hou.exit()")
        assert len(result) == 1

    def test_pattern_in_string_still_detected(self):
        """Test that patterns in strings are still detected (conservative approach)."""
        from houdini_mcp.tools import _detect_dangerous_code

        # We intentionally detect patterns even in strings for safety
        result = _detect_dangerous_code("x = 'hou.exit()'")
        assert len(result) == 1


class TestTruncateOutput:
    """Unit tests for the _truncate_output helper function."""

    def test_truncate_function_exists(self):
        """Test that _truncate_output function exists."""
        from houdini_mcp.tools import _truncate_output

        assert callable(_truncate_output)

    def test_no_truncation_needed(self):
        """Test when output is within limits."""
        from houdini_mcp.tools import _truncate_output

        output, truncated = _truncate_output("hello", 100)
        assert output == "hello"
        assert truncated is False

    def test_truncation_at_limit(self):
        """Test truncation exactly at limit."""
        from houdini_mcp.tools import _truncate_output

        output, truncated = _truncate_output("12345", 5)
        assert output == "12345"
        assert truncated is False

    def test_truncation_over_limit(self):
        """Test truncation when over limit."""
        from houdini_mcp.tools import _truncate_output

        output, truncated = _truncate_output("1234567890", 5)
        assert output == "12345"
        assert truncated is True

    def test_truncation_empty_string(self):
        """Test truncation with empty string."""
        from houdini_mcp.tools import _truncate_output

        output, truncated = _truncate_output("", 100)
        assert output == ""
        assert truncated is False

    def test_truncation_unicode(self):
        """Test truncation with unicode characters."""
        from houdini_mcp.tools import _truncate_output

        # Unicode characters may have different byte sizes
        output, truncated = _truncate_output("世界你好", 2)
        assert len(output) == 2
        assert truncated is True


class TestSetParameter:
    """Tests for the set_parameter function."""

    def test_set_parameter_success(self, mock_connection):
        """Test setting a parameter successfully."""
        from houdini_mcp.tools import set_parameter

        # Add a node with params
        geo1 = MockHouNode(
            path="/obj/geo1", name="geo1", node_type="geo", params={"tx": 0.0, "ty": 0.0, "tz": 0.0}
        )
        mock_connection.add_node(geo1)

        result = set_parameter("/obj/geo1", "tx", 5.0, host="localhost", port=18811)

        assert result["status"] == "success"
        assert result["node_path"] == "/obj/geo1"
        assert result["param_name"] == "tx"
        assert result["value"] == 5.0

    def test_set_parameter_node_not_found(self, mock_connection):
        """Test setting parameter on non-existent node."""
        from houdini_mcp.tools import set_parameter

        result = set_parameter("/obj/nonexistent", "tx", 5.0, host="localhost", port=18811)

        assert result["status"] == "error"
        assert "Node not found" in result["message"]

    def test_set_parameter_param_not_found(self, mock_connection):
        """Test setting non-existent parameter."""
        from houdini_mcp.tools import set_parameter

        geo1 = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo", params={"tx": 0.0})
        mock_connection.add_node(geo1)

        result = set_parameter("/obj/geo1", "nonexistent", 5.0, host="localhost", port=18811)

        assert result["status"] == "error"
        assert "Parameter not found" in result["message"]

    def test_set_parameter_vector_param(self, mock_connection):
        """Test setting a vector parameter."""
        from houdini_mcp.tools import set_parameter

        geo1 = MockHouNode(
            path="/obj/geo1",
            name="geo1",
            node_type="geo",
            params={"t": [0.0, 0.0, 0.0]},  # Vector param
        )
        mock_connection.add_node(geo1)

        result = set_parameter("/obj/geo1", "t", [1.0, 2.0, 3.0], host="localhost", port=18811)

        assert result["status"] == "success"


class TestGetNodeInfo:
    """Tests for the get_node_info function."""

    def test_get_node_info_success(self, mock_connection):
        """Test getting node info successfully."""
        from houdini_mcp.tools import get_node_info

        geo1 = MockHouNode(
            path="/obj/geo1",
            name="geo1",
            node_type="geo",
            type_description="Geometry Container",
            params={"tx": 1.0, "ty": 2.0, "tz": 3.0},
        )
        mock_connection.add_node(geo1)

        result = get_node_info("/obj/geo1", True, 50, True, host="localhost", port=18811)

        assert result["status"] == "success"
        assert result["path"] == "/obj/geo1"
        assert result["name"] == "geo1"
        assert result["type"] == "geo"
        assert "parameters" in result

    def test_get_node_info_no_params(self, mock_connection):
        """Test getting node info without parameters."""
        from houdini_mcp.tools import get_node_info

        geo1 = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo")
        mock_connection.add_node(geo1)

        result = get_node_info("/obj/geo1", False, 50, True, host="localhost", port=18811)

        assert result["status"] == "success"
        assert "parameters" not in result

    def test_get_node_info_not_found(self, mock_connection):
        """Test getting info for non-existent node."""
        from houdini_mcp.tools import get_node_info

        result = get_node_info("/obj/nonexistent", True, 50, True, host="localhost", port=18811)

        assert result["status"] == "error"
        assert "Node not found" in result["message"]

    def test_get_node_info_with_children(self, mock_connection):
        """Test getting node info includes children."""
        from houdini_mcp.tools import get_node_info

        child1 = MockHouNode(path="/obj/geo1/sphere1", name="sphere1", node_type="sphere")
        geo1 = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo", children=[child1])
        mock_connection.add_node(geo1)

        result = get_node_info("/obj/geo1", False, 50, True, host="localhost", port=18811)

        assert result["status"] == "success"
        assert "sphere1" in result["children"]

    def test_get_node_info_max_params(self, mock_connection):
        """Test max_params truncation."""
        from houdini_mcp.tools import get_node_info

        many_params = {f"param{i}": i for i in range(100)}
        geo1 = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo", params=many_params)
        mock_connection.add_node(geo1)

        result = get_node_info("/obj/geo1", True, 10, True, host="localhost", port=18811)

        assert result["status"] == "success"
        # Should have truncation indicator
        assert result["parameters"].get("_truncated") is True

    def test_get_node_info_compact_mode(self, mock_connection):
        """Test compact mode returns minimal info."""
        from houdini_mcp.tools import get_node_info

        child1 = MockHouNode(path="/obj/geo1/sphere1", name="sphere1", node_type="sphere")
        geo1 = MockHouNode(
            path="/obj/geo1",
            name="geo1",
            node_type="geo",
            children=[child1],
            params={"tx": 1.0, "ty": 2.0},
        )
        mock_connection.add_node(geo1)

        result = get_node_info("/obj/geo1", compact=True, host="localhost", port=18811)

        assert result["status"] == "success"
        assert result["path"] == "/obj/geo1"
        assert result["type"] == "geo"
        # Compact mode should have counts instead of full data
        assert "children_count" in result
        assert result["children_count"] == 1
        # Compact mode should NOT have full parameters
        assert "parameters" not in result
        assert "name" not in result  # Compact omits name
        assert "type_description" not in result


class TestDeleteNode:
    """Tests for the delete_node function."""

    def test_delete_node_success(self, mock_connection):
        """Test deleting a node successfully."""
        from houdini_mcp.tools import delete_node

        geo1 = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo")
        mock_connection.add_node(geo1)

        result = delete_node("/obj/geo1", host="localhost", port=18811)

        assert result["status"] == "success"
        assert result["deleted_path"] == "/obj/geo1"

    def test_delete_node_not_found(self, mock_connection):
        """Test deleting non-existent node."""
        from houdini_mcp.tools import delete_node

        result = delete_node("/obj/nonexistent", host="localhost", port=18811)

        assert result["status"] == "error"
        assert "Node not found" in result["message"]

    def test_delete_node_returns_name(self, mock_connection):
        """Test delete returns node name in message."""
        from houdini_mcp.tools import delete_node

        geo1 = MockHouNode(path="/obj/my_special_geo", name="my_special_geo", node_type="geo")
        mock_connection.add_node(geo1)

        result = delete_node("/obj/my_special_geo", host="localhost", port=18811)

        assert "my_special_geo" in result["message"]


class TestSceneOperations:
    """Tests for scene file operations."""

    def test_save_scene_success(self, mock_connection):
        """Test saving scene successfully."""
        from houdini_mcp.tools import save_scene

        result = save_scene(None, host="localhost", port=18811)

        assert result["status"] == "success"
        assert "Scene saved" in result["message"]
        mock_connection.hipFile.save.assert_called_once()

    def test_save_scene_with_path(self, mock_connection):
        """Test saving scene to specific path."""
        from houdini_mcp.tools import save_scene

        result = save_scene("/path/to/new.hip", host="localhost", port=18811)

        assert result["status"] == "success"
        assert result["file_path"] == "/path/to/new.hip"

    def test_load_scene_backs_up_unsaved_work_first(self, mock_connection, tmp_path, monkeypatch):
        """Unsaved changes are backed up before load and the path returned (houdini-mcp-onu)."""
        from houdini_mcp.tools import load_scene

        monkeypatch.setenv("HOUDINI_MCP_BACKUP_DIR", str(tmp_path))
        mock_connection.hipFile.hasUnsavedChanges.return_value = True
        mock_connection.hipFile.path.return_value = "/work/town.hip"

        result = load_scene("/work/other.hip", host="localhost", port=18811)

        assert result["status"] == "success"
        backup = Path(result["backup"])
        assert backup.parent == tmp_path
        assert backup.name.startswith("town.pre-load-") and backup.name.endswith(".hip")
        assert re.fullmatch(r"town\.pre-load-\d{8}-\d{6}-[0-9a-f]{8}\.hip", backup.name)
        mock_connection.hipFile.save.assert_called_once_with(str(backup))
        # Backup is written *before* the load replaces the scene.
        calls = [c[0] for c in mock_connection.hipFile.method_calls]
        assert calls.index("save") < calls.index("load")

    def test_load_scene_no_backup_when_clean(self, mock_connection):
        """A saved scene is not backed up."""
        from houdini_mcp.tools import load_scene

        result = load_scene("/work/other.hip", host="localhost", port=18811)
        assert result["status"] == "success"
        assert "backup" not in result
        mock_connection.hipFile.save.assert_not_called()

    def test_load_scene_aborts_when_backup_fails(self, mock_connection):
        """A failed backup aborts the load so no work is lost."""
        from houdini_mcp.tools import load_scene

        mock_connection.hipFile.hasUnsavedChanges.return_value = True
        mock_connection.hipFile.save.side_effect = Exception("Disk full")

        result = load_scene("/work/other.hip", host="localhost", port=18811)

        assert result["status"] == "error"
        assert "backup failed" in result["message"]
        mock_connection.hipFile.load.assert_not_called()

    def test_load_scene_reports_houdini_warnings(self, mock_connection):
        """hou.hipFile.load raises LoadWarning on a completed load with warnings."""
        from houdini_mcp.tools import load_scene

        class LoadWarning(Exception):
            pass

        mock_connection.hipFile.load.side_effect = LoadWarning("Missing file: /tex/a.exr")

        with patch("houdini_mcp.tools.scene.invalidate_all_caches") as invalidate:
            result = load_scene("/work/other.hip", host="localhost", port=18811)

        assert result["status"] == "success"
        assert result["warnings"] == ["Missing file: /tex/a.exr"]
        invalidate.assert_called_once()

    def test_load_scene_aborts_when_backup_dir_unusable(
        self, mock_connection, tmp_path, monkeypatch
    ):
        """A backup directory the host cannot write to aborts the load, not skips the backup."""
        from houdini_mcp.tools import load_scene

        monkeypatch.setenv("HOUDINI_MCP_BACKUP_DIR", str(tmp_path / "unwritable"))
        mock_connection.hipFile.hasUnsavedChanges.return_value = True
        mock_connection.hipFile.save.side_effect = OSError("Permission denied")

        result = load_scene("/work/other.hip", host="localhost", port=18811)

        assert result["status"] == "error"
        assert "backup failed" in result["message"]
        mock_connection.hipFile.load.assert_not_called()

    def test_new_scene_aborts_when_backup_dir_unusable(
        self, mock_connection, tmp_path, monkeypatch
    ):
        from houdini_mcp.tools import new_scene

        monkeypatch.setenv("HOUDINI_MCP_BACKUP_DIR", str(tmp_path / "unwritable"))
        mock_connection.hipFile.hasUnsavedChanges.return_value = True
        mock_connection.hipFile.save.side_effect = OSError("Permission denied")

        result = new_scene(host="localhost", port=18811)

        assert result["status"] == "error"
        assert "backup failed" in result["message"]
        mock_connection.hipFile.clear.assert_not_called()

    def test_backup_restores_session_name(self, mock_connection, tmp_path, monkeypatch):
        """Saving the backup must not leave the session pointing at the backup file."""
        from houdini_mcp.tools import load_scene

        monkeypatch.setenv("HOUDINI_MCP_BACKUP_DIR", str(tmp_path))
        mock_connection.hipFile.hasUnsavedChanges.return_value = True
        mock_connection.hipFile.path.return_value = "/work/town.hip"

        result = load_scene("/work/other.hip", host="localhost", port=18811)

        assert result["status"] == "success"
        mock_connection.hipFile.setName.assert_called_once_with("/work/town.hip")
        calls = [c[0] for c in mock_connection.hipFile.method_calls]
        assert calls.index("save") < calls.index("setName") < calls.index("load")

    def test_load_aborts_when_session_name_restore_fails(
        self, mock_connection, tmp_path, monkeypatch
    ):
        """If the name restore fails the session points at the backup: abort, do not load."""
        from houdini_mcp.tools import load_scene

        monkeypatch.setenv("HOUDINI_MCP_BACKUP_DIR", str(tmp_path))
        mock_connection.hipFile.hasUnsavedChanges.return_value = True
        mock_connection.hipFile.path.return_value = "/work/town.hip"
        mock_connection.hipFile.setName.side_effect = Exception("nope")

        result = load_scene("/work/other.hip", host="localhost", port=18811)

        assert result["status"] == "error"
        mock_connection.hipFile.load.assert_not_called()
        assert "backup" in result
        assert "/work/town.hip" in result["message"]
        assert result["backup"] in result["message"]

    def test_new_scene_aborts_when_session_name_restore_fails(
        self, mock_connection, tmp_path, monkeypatch
    ):
        from houdini_mcp.tools import new_scene

        monkeypatch.setenv("HOUDINI_MCP_BACKUP_DIR", str(tmp_path))
        mock_connection.hipFile.hasUnsavedChanges.return_value = True
        mock_connection.hipFile.path.return_value = "/work/town.hip"
        mock_connection.hipFile.setName.side_effect = Exception("nope")

        result = new_scene(host="localhost", port=18811)

        assert result["status"] == "error"
        mock_connection.hipFile.clear.assert_not_called()
        assert "backup" in result
        assert "/work/town.hip" in result["message"]
        assert result["backup"] in result["message"]

    def test_session_name_restored_when_backup_save_raises(
        self, mock_connection, tmp_path, monkeypatch
    ):
        """Save As may rename the session before failing; the name is restored anyway."""
        from houdini_mcp.tools import load_scene

        monkeypatch.setenv("HOUDINI_MCP_BACKUP_DIR", str(tmp_path))
        mock_connection.hipFile.hasUnsavedChanges.return_value = True
        mock_connection.hipFile.path.return_value = "/work/town.hip"
        mock_connection.hipFile.save.side_effect = Exception("Disk full")

        result = load_scene("/work/other.hip", host="localhost", port=18811)

        mock_connection.hipFile.setName.assert_called_once_with("/work/town.hip")
        assert result["status"] == "error"
        assert "backup failed" in result["message"]
        mock_connection.hipFile.load.assert_not_called()

    def test_load_scene_reports_load_warning_over_rpyc(self, mock_connection):
        """RPyC rebuilds a remote hou.LoadWarning as a generic 'hou.LoadWarning' exception."""
        import rpyc.core.vinegar as vinegar

        from houdini_mcp.tools import load_scene

        class LoadWarning(Exception):
            pass

        LoadWarning.__module__ = "hou"
        try:
            raise LoadWarning("Missing file: /tex/a.exr")
        except LoadWarning as e:
            dumped = vinegar.dump(
                type(e),
                e,
                e.__traceback__,
                include_local_traceback=False,
                include_local_version=False,
            )
        rebuilt = vinegar.load(
            dumped,
            import_custom_exceptions=False,
            instantiate_custom_exceptions=False,
            instantiate_oldstyle_exceptions=False,
        )
        assert type(rebuilt).__name__ == "hou.LoadWarning"  # documents the premise
        mock_connection.hipFile.load.side_effect = rebuilt

        with patch("houdini_mcp.tools.scene.invalidate_all_caches") as invalidate:
            result = load_scene("/work/other.hip", host="localhost", port=18811)

        assert result["status"] == "success"
        assert result["warnings"] == ["Missing file: /tex/a.exr"]
        assert "Remote Traceback" not in result["warnings"][0]
        invalidate.assert_called_once()

    def test_new_scene_backs_up_unsaved_work(self, mock_connection, tmp_path, monkeypatch):
        """new_scene also backs up unsaved work before clearing."""
        from houdini_mcp.tools import new_scene

        monkeypatch.setenv("HOUDINI_MCP_BACKUP_DIR", str(tmp_path))
        mock_connection.hipFile.hasUnsavedChanges.return_value = True
        mock_connection.hipFile.path.return_value = "/work/town.hip"

        result = new_scene("localhost", 18811)

        assert result["status"] == "success"
        assert Path(result["backup"]).name.startswith("town.pre-clear-")
        mock_connection.hipFile.clear.assert_called_once()

    def test_new_scene_aborts_when_backup_fails(self, mock_connection):
        from houdini_mcp.tools import new_scene

        mock_connection.hipFile.hasUnsavedChanges.return_value = True
        mock_connection.hipFile.save.side_effect = Exception("Disk full")

        result = new_scene(host="localhost", port=18811)

        assert result["status"] == "error"
        mock_connection.hipFile.clear.assert_not_called()

    def test_load_scene_reports_both_failures_when_save_and_restore_fail(
        self, mock_connection, tmp_path, monkeypatch
    ):
        """Save and name restore both failing must name the restore failure and attempted path."""
        from houdini_mcp.tools import load_scene

        monkeypatch.setenv("HOUDINI_MCP_BACKUP_DIR", str(tmp_path))
        mock_connection.hipFile.hasUnsavedChanges.return_value = True
        mock_connection.hipFile.path.return_value = "/work/town.hip"
        mock_connection.hipFile.save.side_effect = Exception("Disk full")
        mock_connection.hipFile.setName.side_effect = Exception("nope")

        result = load_scene("/work/other.hip", host="localhost", port=18811)

        assert result["status"] == "error"
        assert "backup" not in result
        assert "Disk full" in result["message"]
        assert "could not restore session name" in result["message"]
        assert str(tmp_path / "town.pre-load-") in result["message"]
        assert "/work/town.hip" in result["message"]
        mock_connection.hipFile.load.assert_not_called()

    def test_new_scene_reports_both_failures_when_save_and_restore_fail(
        self, mock_connection, tmp_path, monkeypatch
    ):
        from houdini_mcp.tools import new_scene

        monkeypatch.setenv("HOUDINI_MCP_BACKUP_DIR", str(tmp_path))
        mock_connection.hipFile.hasUnsavedChanges.return_value = True
        mock_connection.hipFile.path.return_value = "/work/town.hip"
        mock_connection.hipFile.save.side_effect = Exception("Disk full")
        mock_connection.hipFile.setName.side_effect = Exception("nope")

        result = new_scene(host="localhost", port=18811)

        assert result["status"] == "error"
        assert "backup" not in result
        assert "could not restore session name" in result["message"]
        assert str(tmp_path / "town.pre-clear-") in result["message"]
        mock_connection.hipFile.clear.assert_not_called()

    def test_path_failure_before_backup_path_chosen_aborts_plainly(self, mock_connection):
        """If path() itself fails there is no backup path and no name to restore."""
        from houdini_mcp.tools.scene import _backup_if_unsaved

        mock_connection.hipFile.hasUnsavedChanges.return_value = True
        mock_connection.hipFile.path.side_effect = Exception("rpc broke")

        assert _backup_if_unsaved(mock_connection, "load") is None

    def test_both_failures_before_backup_path_chosen_message_is_sensible(self, mock_connection):
        """Failure before the path exists plus a failed restore must not print 'None'."""
        from houdini_mcp.tools.scene import _backup_if_unsaved

        mock_connection.hipFile.hasUnsavedChanges.return_value = True
        mock_connection.hipFile.path.return_value = "/work/town.hip"
        mock_connection.hipFile.setName.side_effect = Exception("nope")

        with patch("houdini_mcp.tools.scene.time.strftime", side_effect=Exception("clock")):
            result = _backup_if_unsaved(mock_connection, "load")

        assert result is not None and "backup" not in result
        assert "None" not in result["error"]
        assert "clock" in result["error"]
        assert "could not restore session name" in result["error"]
        assert "/work/town.hip" in result["error"]
        mock_connection.hipFile.save.assert_not_called()

    def test_load_scene_missing_has_unsaved_method_is_clean(self, mock_connection):
        """A host without hasUnsavedChanges has nothing detectable to back up."""
        from houdini_mcp.tools import load_scene

        del mock_connection.hipFile.hasUnsavedChanges

        result = load_scene("/work/other.hip", host="localhost", port=18811)

        assert result["status"] == "success"
        assert "backup" not in result
        mock_connection.hipFile.save.assert_not_called()
        mock_connection.hipFile.load.assert_called_once()

    def test_load_scene_non_callable_has_unsaved_is_clean(self, mock_connection):
        from houdini_mcp.tools import load_scene

        mock_connection.hipFile.hasUnsavedChanges = None

        result = load_scene("/work/other.hip", host="localhost", port=18811)

        assert result["status"] == "success"
        mock_connection.hipFile.load.assert_called_once()

    def test_load_scene_unsaved_check_connection_failure_disconnects(self, mock_connection):
        """An RPyC timeout checking for unsaved changes is a connection failure."""
        from houdini_mcp.tools import load_scene

        mock_connection.hipFile.hasUnsavedChanges.side_effect = TimeoutError("timed out")

        with patch("houdini_mcp.tools._common.disconnect") as mock_disconnect:
            result = load_scene("/work/other.hip", host="localhost", port=18811)

        assert result["status"] == "error"
        assert result["error_type"] == "connection_error"
        mock_disconnect.assert_called_once()
        mock_connection.hipFile.load.assert_not_called()
        mock_connection.hipFile.save.assert_not_called()

    def test_new_scene_unsaved_check_connection_failure_disconnects(self, mock_connection):
        from houdini_mcp.tools import new_scene

        mock_connection.hipFile.hasUnsavedChanges.side_effect = TimeoutError("timed out")

        with patch("houdini_mcp.tools._common.disconnect") as mock_disconnect:
            result = new_scene(host="localhost", port=18811)

        assert result["status"] == "error"
        assert result["error_type"] == "connection_error"
        mock_disconnect.assert_called_once()
        mock_connection.hipFile.clear.assert_not_called()
        mock_connection.hipFile.save.assert_not_called()

    def test_load_scene_backup_save_connection_failure_disconnects(
        self, mock_connection, tmp_path, monkeypatch
    ):
        """A timeout during the backup save resets the link; the name restore is still tried."""
        from houdini_mcp.tools import load_scene

        monkeypatch.setenv("HOUDINI_MCP_BACKUP_DIR", str(tmp_path))
        mock_connection.hipFile.hasUnsavedChanges.return_value = True
        mock_connection.hipFile.path.return_value = "/work/town.hip"
        mock_connection.hipFile.save.side_effect = TimeoutError("timed out")

        with patch("houdini_mcp.tools._common.disconnect") as mock_disconnect:
            result = load_scene("/work/other.hip", host="localhost", port=18811)

        assert result["status"] == "error"
        assert result["error_type"] == "connection_error"
        mock_disconnect.assert_called_once()
        mock_connection.hipFile.setName.assert_called_once_with("/work/town.hip")
        mock_connection.hipFile.load.assert_not_called()
        assert result["session_path"] == "/work/town.hip"
        assert "attempted_backup_path" in result
        assert "backup" not in result
        assert "timed out" in result["save_error"]

    def test_new_scene_backup_save_connection_failure_disconnects(
        self, mock_connection, tmp_path, monkeypatch
    ):
        from houdini_mcp.tools import new_scene

        monkeypatch.setenv("HOUDINI_MCP_BACKUP_DIR", str(tmp_path))
        mock_connection.hipFile.hasUnsavedChanges.return_value = True
        mock_connection.hipFile.path.return_value = "/work/town.hip"
        mock_connection.hipFile.save.side_effect = TimeoutError("timed out")

        with patch("houdini_mcp.tools._common.disconnect") as mock_disconnect:
            result = new_scene(host="localhost", port=18811)

        assert result["status"] == "error"
        assert result["error_type"] == "connection_error"
        mock_disconnect.assert_called_once()
        mock_connection.hipFile.setName.assert_called_once_with("/work/town.hip")
        mock_connection.hipFile.clear.assert_not_called()
        assert "attempted_backup_path" in result
        assert "timed out" in result["save_error"]

    @pytest.mark.parametrize("tool_name", ["load_scene", "new_scene"])
    def test_save_error_reported_when_name_restore_times_out(
        self, mock_connection, tmp_path, monkeypatch, tool_name
    ):
        """A non-connection save failure followed by a restore timeout keeps the save error."""
        from houdini_mcp import tools

        monkeypatch.setenv("HOUDINI_MCP_BACKUP_DIR", str(tmp_path))
        mock_connection.hipFile.hasUnsavedChanges.return_value = True
        mock_connection.hipFile.path.return_value = "/work/town.hip"
        mock_connection.hipFile.save.side_effect = PermissionError("disk denied")
        mock_connection.hipFile.setName.side_effect = TimeoutError("timed out")

        with patch("houdini_mcp.tools._common.disconnect") as mock_disconnect:
            if tool_name == "load_scene":
                result = tools.load_scene("/work/other.hip", host="localhost", port=18811)
            else:
                result = tools.new_scene(host="localhost", port=18811)

        assert result["status"] == "error"
        assert result["error_type"] == "connection_error"
        assert "disk denied" in result["save_error"]
        mock_disconnect.assert_called_once()
        mock_connection.hipFile.load.assert_not_called()
        mock_connection.hipFile.clear.assert_not_called()

    def test_load_scene_name_restore_connection_failure_disconnects(
        self, mock_connection, tmp_path, monkeypatch
    ):
        """The backup was written but the name restore timed out: reset the link, keep the path."""
        from houdini_mcp.tools import load_scene

        monkeypatch.setenv("HOUDINI_MCP_BACKUP_DIR", str(tmp_path))
        mock_connection.hipFile.hasUnsavedChanges.return_value = True
        mock_connection.hipFile.path.return_value = "/work/town.hip"
        mock_connection.hipFile.setName.side_effect = TimeoutError("timed out")

        with patch("houdini_mcp.tools._common.disconnect") as mock_disconnect:
            result = load_scene("/work/other.hip", host="localhost", port=18811)

        assert result["status"] == "error"
        assert result["error_type"] == "connection_error"
        mock_disconnect.assert_called_once()
        assert result["backup"].endswith(".hip")
        assert result["session_path"] == "/work/town.hip"
        mock_connection.hipFile.load.assert_not_called()

    def test_load_scene_backup_filesystem_failure_is_still_a_plain_abort(
        self, mock_connection, tmp_path, monkeypatch
    ):
        """A non-connection save failure keeps its existing abort behaviour."""
        from houdini_mcp.tools import load_scene

        monkeypatch.setenv("HOUDINI_MCP_BACKUP_DIR", str(tmp_path))
        mock_connection.hipFile.hasUnsavedChanges.return_value = True
        mock_connection.hipFile.path.return_value = "/work/town.hip"
        mock_connection.hipFile.save.side_effect = OSError("Permission denied")

        with patch("houdini_mcp.tools._common.disconnect") as mock_disconnect:
            result = load_scene("/work/other.hip", host="localhost", port=18811)

        assert result["status"] == "error"
        assert "backup failed" in result["message"]
        assert "error_type" not in result
        mock_disconnect.assert_not_called()
        mock_connection.hipFile.load.assert_not_called()

    def test_load_scene_save_failure_then_restore_connection_failure_disconnects(
        self, mock_connection, tmp_path, monkeypatch
    ):
        """A filesystem save failure followed by a lost connection in the restore resets the link."""
        from houdini_mcp.tools import load_scene

        monkeypatch.setenv("HOUDINI_MCP_BACKUP_DIR", str(tmp_path))
        mock_connection.hipFile.hasUnsavedChanges.return_value = True
        mock_connection.hipFile.path.return_value = "/work/town.hip"
        mock_connection.hipFile.save.side_effect = OSError("Permission denied")
        mock_connection.hipFile.setName.side_effect = TimeoutError("timed out")

        with patch("houdini_mcp.tools._common.disconnect") as mock_disconnect:
            result = load_scene("/work/other.hip", host="localhost", port=18811)

        assert result["status"] == "error"
        assert result["error_type"] == "connection_error"
        mock_disconnect.assert_called_once()
        mock_connection.hipFile.load.assert_not_called()

    def test_load_scene_aborts_when_unsaved_check_fails(self, mock_connection):
        """A non-connection failure checking for unsaved changes must not be treated as clean."""
        from houdini_mcp.tools import load_scene

        mock_connection.hipFile.hasUnsavedChanges.side_effect = RuntimeError("boom")

        result = load_scene("/work/other.hip", host="localhost", port=18811)

        assert result["status"] == "error"
        assert "unsaved changes" in result["message"]
        assert "error_type" not in result
        mock_connection.hipFile.load.assert_not_called()
        mock_connection.hipFile.save.assert_not_called()

    def test_new_scene_aborts_when_unsaved_check_fails(self, mock_connection):
        from houdini_mcp.tools import new_scene

        mock_connection.hipFile.hasUnsavedChanges.side_effect = RuntimeError("boom")

        result = new_scene(host="localhost", port=18811)

        assert result["status"] == "error"
        assert "unsaved changes" in result["message"]
        assert "error_type" not in result
        mock_connection.hipFile.clear.assert_not_called()
        mock_connection.hipFile.save.assert_not_called()

    def test_backup_does_not_create_directory_in_gateway(
        self, mock_connection, tmp_path, monkeypatch
    ):
        """The gateway may not be the Houdini host; hipFile.save owns directory creation."""
        from houdini_mcp.tools import load_scene

        target = tmp_path / "new" / "dir"
        monkeypatch.setenv("HOUDINI_MCP_BACKUP_DIR", str(target))
        mock_connection.hipFile.hasUnsavedChanges.return_value = True
        mock_connection.hipFile.path.return_value = "/work/town.hip"

        result = load_scene("/work/other.hip", host="localhost", port=18811)

        assert result["status"] == "success"
        assert Path(result["backup"]).parent == target
        assert not target.exists()
        assert not (tmp_path / "new").exists()

    def test_backup_names_are_unique_within_one_second(
        self, mock_connection, tmp_path, monkeypatch
    ):
        from houdini_mcp.tools.scene import _backup_if_unsaved

        monkeypatch.setenv("HOUDINI_MCP_BACKUP_DIR", str(tmp_path))
        mock_connection.hipFile.hasUnsavedChanges.return_value = True
        mock_connection.hipFile.path.return_value = "/work/town.hip"

        with patch("houdini_mcp.tools.scene.time.strftime", return_value="20260101-000000"):
            first = _backup_if_unsaved(mock_connection, "load")
            second = _backup_if_unsaved(mock_connection, "load")

        assert first and second
        assert first["backup"] != second["backup"]
        saved = [c.args[0] for c in mock_connection.hipFile.save.call_args_list]
        assert saved == [first["backup"], second["backup"]]

    def test_backup_unique_without_backup_dir(self, mock_connection, monkeypatch):
        from houdini_mcp.tools.scene import _backup_if_unsaved

        monkeypatch.delenv("HOUDINI_MCP_BACKUP_DIR", raising=False)
        mock_connection.hipFile.hasUnsavedChanges.return_value = True
        mock_connection.hipFile.path.return_value = "/work/town.hip"

        first = _backup_if_unsaved(mock_connection, "load")
        second = _backup_if_unsaved(mock_connection, "load")

        assert first["backup"].startswith("/work/town.hip.pre-load-")
        assert first["backup"] != second["backup"]

    def test_load_scene_failure_after_backup_keeps_backup_path(
        self, mock_connection, tmp_path, monkeypatch
    ):
        from houdini_mcp.tools import load_scene

        monkeypatch.setenv("HOUDINI_MCP_BACKUP_DIR", str(tmp_path))
        mock_connection.hipFile.hasUnsavedChanges.return_value = True
        mock_connection.hipFile.path.return_value = "/work/town.hip"
        mock_connection.hipFile.load.side_effect = Exception("bad file")

        result = load_scene("/work/other.hip", host="localhost", port=18811)

        assert result["status"] == "error"
        assert "backup" in result
        assert Path(result["backup"]).parent == tmp_path
        assert "bad file" in result["message"]
        assert "backing up unsaved work" in result["message"]
        assert result["file_path"] == "/work/other.hip"
        assert "traceback" in result

    def test_new_scene_failure_after_backup_keeps_backup_path(
        self, mock_connection, tmp_path, monkeypatch
    ):
        from houdini_mcp.tools import new_scene

        monkeypatch.setenv("HOUDINI_MCP_BACKUP_DIR", str(tmp_path))
        mock_connection.hipFile.hasUnsavedChanges.return_value = True
        mock_connection.hipFile.path.return_value = "/work/town.hip"
        mock_connection.hipFile.clear.side_effect = Exception("bad clear")

        result = new_scene(host="localhost", port=18811)

        assert result["status"] == "error"
        assert "backup" in result
        assert "bad clear" in result["message"]
        assert "traceback" in result

    def test_load_scene_connection_error_after_backup_keeps_connection_handling(
        self, mock_connection, tmp_path, monkeypatch
    ):
        from houdini_mcp.tools import load_scene

        monkeypatch.setenv("HOUDINI_MCP_BACKUP_DIR", str(tmp_path))
        mock_connection.hipFile.hasUnsavedChanges.return_value = True
        mock_connection.hipFile.path.return_value = "/work/town.hip"
        mock_connection.hipFile.load.side_effect = ConnectionResetError("reset")

        with patch("houdini_mcp.tools._common.disconnect") as mock_disconnect:
            result = load_scene("/work/other.hip", host="localhost", port=18811)

        assert result["status"] == "error"
        assert result["error_type"] == "connection_error"
        assert result["backup"].endswith(".hip")
        mock_disconnect.assert_called_once()

    def test_new_scene_connection_error_after_backup_keeps_connection_handling(
        self, mock_connection, tmp_path, monkeypatch
    ):
        from houdini_mcp.tools import new_scene

        monkeypatch.setenv("HOUDINI_MCP_BACKUP_DIR", str(tmp_path))
        mock_connection.hipFile.hasUnsavedChanges.return_value = True
        mock_connection.hipFile.path.return_value = "/work/town.hip"
        mock_connection.hipFile.clear.side_effect = ConnectionResetError("reset")

        with patch("houdini_mcp.tools._common.disconnect") as mock_disconnect:
            result = new_scene(host="localhost", port=18811)

        assert result["status"] == "error"
        assert result["error_type"] == "connection_error"
        assert result["backup"].endswith(".hip")
        mock_disconnect.assert_called_once()

    def test_load_scene_connection_error_on_clean_scene_has_no_backup(self, mock_connection):
        from houdini_mcp.tools import load_scene

        mock_connection.hipFile.hasUnsavedChanges.return_value = False
        mock_connection.hipFile.load.side_effect = ConnectionResetError("reset")

        with patch("houdini_mcp.tools._common.disconnect"):
            result = load_scene("/work/other.hip", host="localhost", port=18811)

        assert result["status"] == "error"
        assert result["error_type"] == "connection_error"
        assert "backup" not in result

    def test_load_scene_success(self, mock_connection):
        """Test loading scene successfully."""
        from houdini_mcp.tools import load_scene

        result = load_scene("/path/to/scene.hip", host="localhost", port=18811)

        assert result["status"] == "success"
        mock_connection.hipFile.load.assert_called_once_with("/path/to/scene.hip")

    def test_new_scene_success(self, mock_connection):
        """Test creating new scene successfully."""
        from houdini_mcp.tools import new_scene

        result = new_scene("localhost", 18811)

        assert result["status"] == "success"
        mock_connection.hipFile.clear.assert_called_once()

    def test_save_scene_error_handling(self, mock_connection):
        """Test save_scene handles errors."""
        from houdini_mcp.tools import save_scene

        mock_connection.hipFile.save.side_effect = Exception("Disk full")

        result = save_scene(None, host="localhost", port=18811)

        assert result["status"] == "error"
        assert "Disk full" in result["message"]

    def test_load_scene_error_handling(self, mock_connection):
        """Test load_scene handles errors."""
        from houdini_mcp.tools import load_scene

        mock_connection.hipFile.load.side_effect = Exception("File not found")

        result = load_scene("/nonexistent.hip", host="localhost", port=18811)

        assert result["status"] == "error"
        assert "File not found" in result["message"]
        assert "backing up" not in result["message"]
        assert "backup" not in result

    def test_new_scene_error_handling(self, mock_connection):
        """Test new_scene handles errors."""
        from houdini_mcp.tools import new_scene

        mock_connection.hipFile.clear.side_effect = Exception("Cannot clear scene")

        result = new_scene(host="localhost", port=18811)

        assert result["status"] == "error"
        assert "Cannot clear scene" in result["message"]
        assert "backing up" not in result["message"]
        assert "backup" not in result


class TestSerializeScene:
    """Tests for scene serialization."""

    def test_serialize_scene_success(self, mock_connection):
        """Test serializing scene successfully."""
        from houdini_mcp.tools import serialize_scene

        result = serialize_scene("/obj", False, 10, host="localhost", port=18811)

        assert result["status"] == "success"
        assert result["root"] == "/obj"
        assert "structure" in result

    def test_serialize_scene_with_children(self, mock_connection):
        """Test serializing scene with child nodes."""
        from houdini_mcp.tools import serialize_scene

        # Add child nodes
        obj_node = mock_connection.node("/obj")
        geo1 = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo")
        obj_node._children = [geo1]

        result = serialize_scene("/obj", False, 10, host="localhost", port=18811)

        assert result["status"] == "success"
        assert len(result["structure"]["children"]) == 1

    def test_serialize_scene_not_found(self, mock_connection):
        """Test serializing from non-existent root."""
        from houdini_mcp.tools import serialize_scene

        result = serialize_scene("/nonexistent", False, 10, host="localhost", port=18811)

        assert result["status"] == "error"
        assert "Root node not found" in result["message"]

    def test_serialize_scene_with_params(self, mock_connection):
        """Test serializing scene includes params when requested."""
        from houdini_mcp.tools import serialize_scene

        obj_node = mock_connection.node("/obj")
        geo1 = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo", params={"tx": 1.0})
        obj_node._children = [geo1]
        mock_connection.add_node(geo1)

        result = serialize_scene("/obj", True, 10, host="localhost", port=18811)

        assert result["status"] == "success"

    def test_serialize_scene_respects_max_depth(self, mock_connection):
        """Test serialization respects max depth."""
        from houdini_mcp.tools import serialize_scene

        # Create deep hierarchy
        obj_node = mock_connection.node("/obj")
        level1 = MockHouNode(path="/obj/level1", name="level1", node_type="geo")
        level2 = MockHouNode(path="/obj/level1/level2", name="level2", node_type="null")
        level3 = MockHouNode(path="/obj/level1/level2/level3", name="level3", node_type="null")
        level1._children = [level2]
        level2._children = [level3]
        obj_node._children = [level1]

        result = serialize_scene("/obj", False, 1, host="localhost", port=18811)

        assert result["status"] == "success"


class TestSceneDiff:
    """Tests for scene diff functionality."""

    def test_get_last_scene_diff_no_diff(self):
        """Test getting scene diff when none available."""
        import houdini_mcp.tools.code as code_module
        from houdini_mcp.tools import get_last_scene_diff

        # Reset scene state (these globals live in code.py, not the re-export namespace)
        code_module._before_scene = []
        code_module._after_scene = []

        result = get_last_scene_diff()

        assert result["status"] == "warning"
        assert "No scene diff available" in result["message"]

    def test_get_last_scene_diff_with_changes(self):
        """Test getting scene diff with actual changes."""
        import houdini_mcp.tools.code as code_module
        from houdini_mcp.tools import get_last_scene_diff

        # Simulate before/after state (these globals live in code.py)
        code_module._before_scene = []
        code_module._after_scene = [
            {"path": "/obj/new_node", "type": "geo", "name": "new_node", "children": []}
        ]

        result = get_last_scene_diff()

        assert result["status"] == "success"
        assert result["diff"]["has_changes"] is True
        assert "/obj/new_node" in result["diff"]["added"]


class TestListNodeTypes:
    """Tests for list_node_types function."""

    def test_list_node_types_success(self, mock_connection):
        """Test listing node types successfully."""
        from houdini_mcp.tools import list_node_types

        result = list_node_types(None, host="localhost", port=18811)

        assert result["status"] == "success"
        assert "node_types" in result
        assert result["count"] > 0

    def test_list_node_types_with_category(self, mock_connection):
        """Test listing node types with category filter."""
        from houdini_mcp.tools import list_node_types

        result = list_node_types("Object", host="localhost", port=18811)

        assert result["status"] == "success"
        # All returned types should be from Object category
        for node_type in result["node_types"]:
            assert node_type["category"] == "Object"

    def test_list_node_types_nonexistent_category(self, mock_connection):
        """Test listing with non-existent category returns empty."""
        from houdini_mcp.tools import list_node_types

        result = list_node_types("NonExistentCategory", host="localhost", port=18811)

        assert result["status"] == "success"
        assert result["count"] == 0

    def test_list_node_types_max_results_default(self, mock_connection):
        """Test that default max_results limits output to 100."""
        from houdini_mcp.tools import list_node_types

        result = list_node_types(None, host="localhost", port=18811)

        assert result["status"] == "success"
        # Default limit should be 100
        assert result["count"] <= 100
        assert len(result["node_types"]) <= 100

    def test_list_node_types_max_results_custom(self, mock_connection):
        """Test custom max_results parameter."""
        from houdini_mcp.tools import list_node_types

        result = list_node_types(None, max_results=50, host="localhost", port=18811)

        assert result["status"] == "success"
        assert result["count"] <= 50
        assert len(result["node_types"]) <= 50

    def test_list_node_types_max_results_capped_at_500(self, mock_connection):
        """Test that max_results is capped at 500."""
        from houdini_mcp.tools import list_node_types

        # Request more than 500, should be capped
        result = list_node_types(None, max_results=1000, host="localhost", port=18811)

        assert result["status"] == "success"
        # Should be capped at 500
        assert result["count"] <= 500
        assert len(result["node_types"]) <= 500

    def test_list_node_types_max_results_minimum(self, mock_connection):
        """Test that invalid max_results (< 1) defaults to 100."""
        from houdini_mcp.tools import list_node_types

        result = list_node_types(None, max_results=0, host="localhost", port=18811)

        assert result["status"] == "success"
        # Should default to 100
        assert result["count"] <= 100

    def test_list_node_types_name_filter(self, mock_connection):
        """Test name_filter parameter filters by substring."""
        from houdini_mcp.tools import list_node_types

        # Filter for nodes containing "geo"
        result = list_node_types(None, name_filter="geo", host="localhost", port=18811)

        assert result["status"] == "success"
        # All returned types should contain "geo" in name (case insensitive)
        for node_type in result["node_types"]:
            assert "geo" in node_type["name"].lower()

    def test_list_node_types_name_filter_case_insensitive(self, mock_connection):
        """Test that name_filter is case insensitive."""
        from houdini_mcp.tools import list_node_types

        result_lower = list_node_types(None, name_filter="geo", host="localhost", port=18811)
        result_upper = list_node_types(None, name_filter="GEO", host="localhost", port=18811)

        assert result_lower["status"] == "success"
        assert result_upper["status"] == "success"
        # Should return same results regardless of case
        assert result_lower["count"] == result_upper["count"]

    def test_list_node_types_name_filter_no_matches(self, mock_connection):
        """Test name_filter with no matches returns empty list."""
        from houdini_mcp.tools import list_node_types

        result = list_node_types(
            None, name_filter="xyznonexistent123", host="localhost", port=18811
        )

        assert result["status"] == "success"
        assert result["count"] == 0
        assert len(result["node_types"]) == 0

    def test_list_node_types_category_and_name_filter_combined(self, mock_connection):
        """Test combining category and name_filter."""
        from houdini_mcp.tools import list_node_types

        result = list_node_types("Object", name_filter="geo", host="localhost", port=18811)

        assert result["status"] == "success"
        # All results should be from Object category AND contain "geo"
        for node_type in result["node_types"]:
            assert node_type["category"] == "Object"
            assert "geo" in node_type["name"].lower()

    def test_list_node_types_returns_category_info(self, mock_connection):
        """Test that category info is included in response."""
        from houdini_mcp.tools import list_node_types

        result = list_node_types("Object", host="localhost", port=18811)

        assert result["status"] == "success"
        # When filtering by category, the category is echoed back
        assert "category" in result
        assert result["category"] == "Object"

    def test_list_node_types_warning_when_limited(self, mock_connection):
        """Test that warning is included when results are limited."""
        from houdini_mcp.tools import list_node_types

        # Request with small max_results to trigger limit
        result = list_node_types(None, max_results=5, host="localhost", port=18811)

        assert result["status"] == "success"
        if result["count"] >= 5:
            # If we hit the limit, warning should be present
            assert "warning" in result
            assert "limited to 5" in result["warning"]
            # New cached implementation uses total_matched instead of total_scanned
            assert "total_matched" in result

    def test_list_node_types_early_termination(self, mock_connection):
        """Test that iteration stops early when max_results reached."""
        from houdini_mcp.tools import list_node_types

        # This test ensures early termination doesn't crash
        # by requesting a small number of results
        result = list_node_types(None, max_results=10, host="localhost", port=18811)

        assert result["status"] == "success"
        assert result["count"] <= 10
        # count should match length of node_types list
        assert result["count"] == len(result["node_types"])


class TestInternalHelpers:
    """Tests for internal helper functions."""

    def test_node_to_dict(self, mock_connection):
        """Test _node_to_dict helper."""
        from houdini_mcp.tools import _node_to_dict

        node = MockHouNode(path="/obj/test", name="test", node_type="geo", params={"tx": 1.0})

        result = _node_to_dict(node, include_params=True)

        assert result["path"] == "/obj/test"
        assert result["name"] == "test"
        assert result["type"] == "geo"
        assert "parameters" in result

    def test_get_scene_diff(self):
        """Test _get_scene_diff helper."""
        from houdini_mcp.tools import _get_scene_diff

        before = [{"path": "/obj/existing", "type": "geo", "name": "existing", "children": []}]
        after = [
            {"path": "/obj/existing", "type": "geo", "name": "existing", "children": []},
            {"path": "/obj/new", "type": "null", "name": "new", "children": []},
        ]

        diff = _get_scene_diff(before, after)

        assert "/obj/new" in diff["added"]
        assert len(diff["removed"]) == 0
        assert diff["has_changes"] is True


class TestValidateResolution:
    """Tests for validate_resolution helper."""

    def test_validate_resolution_valid(self):
        """Test valid resolutions pass validation."""
        from houdini_mcp.tools._common import validate_resolution

        assert validate_resolution([512, 512]) is None
        assert validate_resolution([64, 64]) is None
        assert validate_resolution([4096, 4096]) is None
        assert validate_resolution([1920, 1080]) is None

    def test_validate_resolution_too_small(self):
        """Test resolution below minimum fails."""
        from houdini_mcp.tools._common import validate_resolution

        result = validate_resolution([32, 512])
        assert result is not None
        assert result["status"] == "error"
        assert "at least 64x64" in result["message"]

        result = validate_resolution([512, 32])
        assert result is not None
        assert result["status"] == "error"

    def test_validate_resolution_too_large(self):
        """Test resolution above maximum fails."""
        from houdini_mcp.tools._common import validate_resolution

        result = validate_resolution([8192, 512])
        assert result is not None
        assert result["status"] == "error"
        assert "cannot exceed 4096x4096" in result["message"]

        result = validate_resolution([512, 8192])
        assert result is not None
        assert result["status"] == "error"

    def test_validate_resolution_custom_limits(self):
        """Test custom min/max limits."""
        from houdini_mcp.tools._common import validate_resolution

        # Custom minimum
        assert validate_resolution([128, 128], min_size=128) is None
        result = validate_resolution([64, 64], min_size=128)
        assert result is not None
        assert "at least 128x128" in result["message"]

        # Custom maximum
        assert validate_resolution([1024, 1024], max_size=1024) is None
        result = validate_resolution([2048, 2048], max_size=1024)
        assert result is not None
        assert "cannot exceed 1024x1024" in result["message"]


class TestListChildren:
    """Tests for list_children function (HDMCP-5)."""

    def test_list_children_basic(self, mock_connection):
        """Test listing children with basic info."""
        from houdini_mcp.tools import list_children

        # Create a parent with children
        grid = MockHouNode(path="/obj/geo1/grid1", name="grid1", node_type="grid")
        noise = MockHouNode(path="/obj/geo1/noise1", name="noise1", node_type="noise")

        # Set up connection: noise input 0 -> grid output 0
        noise._inputs = [grid]
        grid._outputs = [noise]

        geo1 = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo", children=[grid, noise])
        mock_connection.add_node(geo1)

        result = list_children("/obj/geo1", False, 10, 1000, host="localhost", port=18811)

        assert result["status"] == "success"
        assert result["node_path"] == "/obj/geo1"
        assert result["count"] == 2
        assert len(result["children"]) == 2

        # Check grid node (no inputs)
        grid_info = next(c for c in result["children"] if c["name"] == "grid1")
        assert grid_info["path"] == "/obj/geo1/grid1"
        assert grid_info["type"] == "grid"
        assert grid_info["inputs"] == []
        assert grid_info["outputs"] == ["/obj/geo1/noise1"]

        # Check noise node (has input from grid)
        noise_info = next(c for c in result["children"] if c["name"] == "noise1")
        assert noise_info["path"] == "/obj/geo1/noise1"
        assert noise_info["type"] == "noise"
        assert len(noise_info["inputs"]) == 1
        assert noise_info["inputs"][0]["index"] == 0
        assert noise_info["inputs"][0]["source_node"] == "/obj/geo1/grid1"
        assert noise_info["inputs"][0]["output_index"] == 0
        assert noise_info["outputs"] == []

    def test_list_children_recursive(self, mock_connection):
        """Test recursive traversal of children."""
        from houdini_mcp.tools import list_children

        # Create nested hierarchy: geo1 -> subnet1 -> sphere1
        sphere = MockHouNode(path="/obj/geo1/subnet1/sphere1", name="sphere1", node_type="sphere")
        subnet = MockHouNode(
            path="/obj/geo1/subnet1", name="subnet1", node_type="subnet", children=[sphere]
        )
        geo1 = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo", children=[subnet])
        mock_connection.add_node(geo1)

        result = list_children(
            "/obj/geo1", recursive=True, max_depth=10, max_nodes=1000, host="localhost", port=18811
        )

        assert result["status"] == "success"
        assert result["count"] == 2  # subnet and sphere

        paths = [c["path"] for c in result["children"]]
        assert "/obj/geo1/subnet1" in paths
        assert "/obj/geo1/subnet1/sphere1" in paths

    def test_list_children_max_depth(self, mock_connection):
        """Test max_depth limit is respected."""
        from houdini_mcp.tools import list_children

        # Create deep hierarchy
        level3 = MockHouNode(path="/obj/geo1/l1/l2/l3", name="l3", node_type="null")
        level2 = MockHouNode(path="/obj/geo1/l1/l2", name="l2", node_type="null", children=[level3])
        level1 = MockHouNode(path="/obj/geo1/l1", name="l1", node_type="null", children=[level2])
        geo1 = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo", children=[level1])
        mock_connection.add_node(geo1)

        result = list_children(
            "/obj/geo1", recursive=True, max_depth=1, max_nodes=1000, host="localhost", port=18811
        )

        assert result["status"] == "success"
        # Should only get level1 and level2 (depth 1)
        assert result["count"] <= 2

    def test_list_children_max_nodes(self, mock_connection):
        """Test max_nodes limit is respected."""
        from houdini_mcp.tools import list_children

        # Create many children
        children = [
            MockHouNode(path=f"/obj/geo1/node{i}", name=f"node{i}", node_type="null")
            for i in range(20)
        ]
        geo1 = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo", children=children)
        mock_connection.add_node(geo1)

        result = list_children(
            "/obj/geo1", recursive=False, max_depth=10, max_nodes=10, host="localhost", port=18811
        )

        assert result["status"] == "success"
        assert result["count"] == 10
        assert "warning" in result

    def test_list_children_node_not_found(self, mock_connection):
        """Test error when node not found."""
        from houdini_mcp.tools import list_children

        result = list_children("/obj/nonexistent", False, 10, 1000, host="localhost", port=18811)

        assert result["status"] == "error"
        assert "Node not found" in result["message"]

    def test_list_children_empty(self, mock_connection):
        """Test listing children of node with no children."""
        from houdini_mcp.tools import list_children

        geo1 = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo", children=[])
        mock_connection.add_node(geo1)

        result = list_children("/obj/geo1", False, 10, 1000, host="localhost", port=18811)

        assert result["status"] == "success"
        assert result["count"] == 0
        assert result["children"] == []

    def test_list_children_compact_mode(self, mock_connection):
        """Test compact mode returns minimal info without connections."""
        from houdini_mcp.tools import list_children

        # Create a parent with children
        grid = MockHouNode(path="/obj/geo1/grid1", name="grid1", node_type="grid")
        noise = MockHouNode(path="/obj/geo1/noise1", name="noise1", node_type="noise")
        noise._inputs = [grid]
        grid._outputs = [noise]

        geo1 = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo", children=[grid, noise])
        mock_connection.add_node(geo1)

        result = list_children(
            "/obj/geo1", False, 10, 1000, compact=True, host="localhost", port=18811
        )

        assert result["status"] == "success"
        assert result["count"] == 2

        # In compact mode, only path/name/type should be present
        for child in result["children"]:
            assert "path" in child
            assert "name" in child
            assert "type" in child
            assert set(child) == {"path", "name", "type", "flags"}
            assert len(child["flags"]) == 3
            assert set(child["flags"]) <= {"0", "1", "-"}
            assert "inputs" not in child
            assert "outputs" not in child

    def test_compact_flags_are_optional_per_node(self, mock_connection, monkeypatch):
        from houdini_mcp.tools import list_children

        child = MockHouNode(path="/obj/geo1/custom", name="custom", node_type="custom")
        monkeypatch.setattr(child, "isRenderFlagSet", None)
        mock_connection.add_node(
            MockHouNode(path="/obj/geo1", name="geo1", node_type="geo", children=[child])
        )
        result = list_children("/obj/geo1", compact=True, host="localhost", port=18811)
        assert result["returned"] == 1
        assert result["children"][0]["flags"][1] == "-"

    def test_list_children_compact_preserves_pagination_and_cap(self, mock_connection):
        from houdini_mcp.tools import list_children

        children = [
            MockHouNode(path=f"/obj/geo1/n{i}", name=f"n{i}", node_type="null") for i in range(50)
        ]
        mock_connection.add_node(
            MockHouNode(path="/obj/geo1", name="geo1", node_type="geo", children=children)
        )
        result = list_children(
            "/obj/geo1", compact=True, limit=10, cursor=10, host="localhost", port=18811
        )
        assert result["returned"] == 10
        assert result["total"] == result["count"] == 50
        assert result["cursor"] == result["next_offset"] == 20
        assert result["offset"] == 10

    def test_compact_payload_is_at_least_sixty_percent_smaller(self, mock_connection):
        import json

        from houdini_mcp.tools import list_children

        children = []
        # Stay below the shared 16KB response cap so this measures compact
        # representation savings rather than comparing two equally capped JSON blobs.
        for i in range(20):
            node = MockHouNode(path=f"/obj/geo1/node_{i}", name=f"node_{i}", node_type="null")
            node._inputs = [
                MockHouNode(path=f"/obj/source_{i}_{j}", name=f"source_{i}_{j}") for j in range(4)
            ]
            node._outputs = [
                MockHouNode(path=f"/obj/output_{i}_{j}", name=f"output_{i}_{j}") for j in range(4)
            ]
            children.append(node)
        mock_connection.add_node(
            MockHouNode(path="/obj/geo1", name="geo1", node_type="geo", children=children)
        )
        full = list_children("/obj/geo1", compact=False, limit=20, host="localhost", port=18811)
        compact = list_children("/obj/geo1", compact=True, limit=20, host="localhost", port=18811)
        full_size = len(json.dumps(full).encode())
        compact_size = len(json.dumps(compact).encode())
        assert compact_size <= full_size * 0.40


class TestFindNodes:
    """Tests for find_nodes function (HDMCP-5)."""

    def test_find_nodes_wildcard_pattern(self, mock_connection):
        """Test finding nodes with wildcard pattern."""
        from houdini_mcp.tools import find_nodes

        # Create nodes with various names
        obj_node = mock_connection.node("/obj")
        noise1 = MockHouNode(path="/obj/noise1", name="noise1", node_type="noise")
        noise2 = MockHouNode(path="/obj/noise2", name="noise2", node_type="noise")
        grid1 = MockHouNode(path="/obj/grid1", name="grid1", node_type="grid")
        obj_node._children = [noise1, noise2, grid1]

        result = find_nodes("/obj", "noise*", None, 100, host="localhost", port=18811)

        assert result["status"] == "success"
        assert result["count"] == 2
        assert result["pattern"] == "noise*"

        names = [m["name"] for m in result["matches"]]
        assert "noise1" in names
        assert "noise2" in names
        assert "grid1" not in names

    def test_find_nodes_substring_match(self, mock_connection):
        """Test finding nodes with substring matching (no wildcards)."""
        from houdini_mcp.tools import find_nodes

        obj_node = mock_connection.node("/obj")
        my_noise = MockHouNode(path="/obj/my_noise_node", name="my_noise_node", node_type="noise")
        other = MockHouNode(path="/obj/other", name="other", node_type="null")
        obj_node._children = [my_noise, other]

        result = find_nodes("/obj", "noise", None, 100, host="localhost", port=18811)

        assert result["status"] == "success"
        assert result["count"] == 1
        assert result["matches"][0]["name"] == "my_noise_node"

    def test_find_nodes_type_filter(self, mock_connection):
        """Test finding nodes with type filter."""
        from houdini_mcp.tools import find_nodes

        obj_node = mock_connection.node("/obj")
        sphere1 = MockHouNode(path="/obj/sphere1", name="sphere1", node_type="sphere")
        sphere2 = MockHouNode(path="/obj/sphere2", name="sphere2", node_type="sphere")
        box1 = MockHouNode(path="/obj/box1", name="box1", node_type="box")
        obj_node._children = [sphere1, sphere2, box1]

        result = find_nodes("/obj", "*", "sphere", 100, host="localhost", port=18811)

        assert result["status"] == "success"
        assert result["count"] == 2
        assert result["node_type_filter"] == "sphere"

        for match in result["matches"]:
            assert match["type"] == "sphere"

    def test_find_nodes_recursive(self, mock_connection):
        """Test finding nodes recursively in hierarchy."""
        from houdini_mcp.tools import find_nodes

        # Create nested structure
        deep_noise = MockHouNode(path="/obj/geo1/subnet1/noise1", name="noise1", node_type="noise")
        subnet = MockHouNode(
            path="/obj/geo1/subnet1", name="subnet1", node_type="subnet", children=[deep_noise]
        )
        geo1 = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo", children=[subnet])
        obj_node = mock_connection.node("/obj")
        obj_node._children = [geo1]

        result = find_nodes("/obj", "noise*", None, 100, host="localhost", port=18811)

        assert result["status"] == "success"
        assert result["count"] == 1
        assert result["matches"][0]["path"] == "/obj/geo1/subnet1/noise1"

    def test_find_nodes_max_results(self, mock_connection):
        """Test max_results limit."""
        from houdini_mcp.tools import find_nodes

        obj_node = mock_connection.node("/obj")
        many_nodes = [
            MockHouNode(path=f"/obj/node{i}", name=f"node{i}", node_type="null") for i in range(20)
        ]
        obj_node._children = many_nodes

        result = find_nodes("/obj", "*", None, 10, host="localhost", port=18811)

        assert result["status"] == "success"
        assert result["count"] == 10
        assert "warning" in result

    def test_find_nodes_root_not_found(self, mock_connection):
        """Test error when root not found."""
        from houdini_mcp.tools import find_nodes

        result = find_nodes("/obj/nonexistent", "*", None, 100, host="localhost", port=18811)

        assert result["status"] == "error"
        assert "Root node not found" in result["message"]

    def test_find_nodes_no_matches(self, mock_connection):
        """Test when no nodes match pattern."""
        from houdini_mcp.tools import find_nodes

        obj_node = mock_connection.node("/obj")
        grid = MockHouNode(path="/obj/grid1", name="grid1", node_type="grid")
        obj_node._children = [grid]

        result = find_nodes("/obj", "noise*", None, 100, host="localhost", port=18811)

        assert result["status"] == "success"
        assert result["count"] == 0
        assert result["matches"] == []

    def test_find_nodes_pagination_offset(self, mock_connection):
        """Test find_nodes with offset for pagination."""
        from houdini_mcp.tools import find_nodes

        obj_node = mock_connection.node("/obj")
        many_nodes = [
            MockHouNode(path=f"/obj/node{i}", name=f"node{i}", node_type="null") for i in range(20)
        ]
        obj_node._children = many_nodes

        # Get first page
        result1 = find_nodes("/obj", "*", None, 10, offset=0, host="localhost", port=18811)
        assert result1["status"] == "success"
        assert result1["count"] == 10
        # When max_results is hit, we have a warning about more results
        assert "warning" in result1

        # Get second page
        result2 = find_nodes("/obj", "*", None, 10, offset=10, host="localhost", port=18811)
        assert result2["status"] == "success"
        assert result2["count"] == 10
        assert result2.get("offset") == 10

        # Verify different nodes returned
        names1 = {m["name"] for m in result1["matches"]}
        names2 = {m["name"] for m in result2["matches"]}
        assert len(names1 & names2) == 0  # No overlap

    INJECTION_PAYLOADS = [
        'a\\";hou.applicationVersionString();#',
        '"); hou.applicationVersionString(); ("',
        "x\nhou.applicationVersionString()\n",
    ]

    @pytest.mark.parametrize("payload", INJECTION_PAYLOADS)
    def test_find_nodes_pattern_is_data_not_code(self, mock_connection, payload):
        """A hostile pattern must never execute inside the search program."""
        from houdini_mcp.tools import find_nodes

        calls: list[str] = []
        mock_connection.applicationVersionString = lambda: calls.append("INJECTED") or "20.5"
        mock_connection.node("/obj")._children = [
            MockHouNode(path="/obj/geo1", name="geo1", node_type="geo")
        ]

        result = find_nodes("/obj", payload, host="localhost", port=18811)

        assert calls == []
        assert result["status"] == "success"
        assert result["pattern"] == payload
        assert result["matches"] == []

    @pytest.mark.parametrize("payload", INJECTION_PAYLOADS)
    def test_find_nodes_root_path_is_data_not_code(self, mock_connection, payload):
        """A hostile root_path must never execute inside the search program."""
        from houdini_mcp.tools import find_nodes

        calls: list[str] = []
        mock_connection.applicationVersionString = lambda: calls.append("INJECTED") or "20.5"

        result = find_nodes(payload, "*", host="localhost", port=18811)

        assert calls == []
        assert result["status"] == "error"

    def test_find_nodes_pattern_with_quote_and_backslash_is_plain_text(self, mock_connection):
        """Quotes and backslashes in the pattern match literally as plain text."""
        from houdini_mcp.tools import find_nodes

        weird = 'a"b\\c'
        mock_connection.node("/obj")._children = [
            MockHouNode(path="/obj/weird", name=weird, node_type="null"),
            MockHouNode(path="/obj/plain", name="abc", node_type="null"),
        ]

        result = find_nodes("/obj", weird, host="localhost", port=18811)

        assert result["status"] == "success"
        assert [m["name"] for m in result["matches"]] == [weird]
        assert result["total"] == 1


class TestFindErrorNodes:
    """Tests for find_error_nodes function."""

    def test_find_error_nodes_with_errors(self, mock_connection):
        """Test finding nodes with errors."""
        from houdini_mcp.tools import find_error_nodes

        # Create nodes with and without errors
        good_node = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo")
        error_node = MockHouNode(path="/obj/geo2", name="geo2", node_type="geo")
        error_node._errors = ["Cook error: missing input"]

        obj_node = mock_connection.node("/obj")
        obj_node._children = [good_node, error_node]

        # Mock allSubChildren to return descendants
        def mock_all_sub_children():
            return [good_node, error_node]

        obj_node.allSubChildren = mock_all_sub_children

        result = find_error_nodes("/obj", include_warnings=False, host="localhost", port=18811)

        assert result["status"] == "success"
        assert result["error_count"] == 1
        assert len(result["error_nodes"]) == 1
        assert result["error_nodes"][0]["path"] == "/obj/geo2"
        assert "Cook error" in result["error_nodes"][0]["errors"][0]

    def test_find_error_nodes_with_warnings(self, mock_connection):
        """Test finding nodes with warnings."""
        from houdini_mcp.tools import find_error_nodes

        # Create node with warnings
        warn_node = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo")
        warn_node._warnings = ["Parameter 'tx' has expression error"]

        obj_node = mock_connection.node("/obj")
        obj_node._children = [warn_node]
        obj_node.allSubChildren = lambda: [warn_node]

        result = find_error_nodes("/obj", include_warnings=True, host="localhost", port=18811)

        assert result["status"] == "success"
        assert result["warning_count"] == 1
        assert len(result["warning_nodes"]) == 1
        assert "expression error" in result["warning_nodes"][0]["warnings"][0]

    def test_find_error_nodes_no_errors(self, mock_connection):
        """Test when no errors exist in scene."""
        from houdini_mcp.tools import find_error_nodes

        good_node = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo")
        obj_node = mock_connection.node("/obj")
        obj_node._children = [good_node]
        obj_node.allSubChildren = lambda: [good_node]

        result = find_error_nodes("/obj", host="localhost", port=18811)

        assert result["status"] == "success"
        assert result["error_count"] == 0
        assert result["error_nodes"] == []

    def test_find_error_nodes_root_not_found(self, mock_connection):
        """Test error when root not found."""
        from houdini_mcp.tools import find_error_nodes

        result = find_error_nodes("/nonexistent", host="localhost", port=18811)

        assert result["status"] == "error"
        assert "Root node not found" in result["message"]


class TestGetNodeInfoExtended:
    """Tests for get_node_info with input_details (HDMCP-5)."""

    def test_get_node_info_with_input_details(self, mock_connection):
        """Test get_node_info includes detailed input connections."""
        from houdini_mcp.tools import get_node_info

        # Create connected nodes
        grid = MockHouNode(path="/obj/geo1/grid1", name="grid1", node_type="grid")
        noise = MockHouNode(path="/obj/geo1/noise1", name="noise1", node_type="noise")

        # Connect: noise input 0 -> grid output 0
        noise._inputs = [grid]
        grid._outputs = [noise]

        mock_connection.add_node(grid)
        mock_connection.add_node(noise)

        result = get_node_info(
            "/obj/geo1/noise1",
            include_params=False,
            max_params=50,
            include_input_details=True,
            host="localhost",
            port=18811,
        )

        assert result["status"] == "success"
        assert result["path"] == "/obj/geo1/noise1"
        assert "input_connections" in result
        assert len(result["input_connections"]) == 1

        conn = result["input_connections"][0]
        assert conn["input_index"] == 0
        assert conn["source_node"] == "/obj/geo1/grid1"
        assert conn["source_output_index"] == 0

    def test_get_node_info_reports_true_source_output_index(self, mock_connection):
        """A wire from a multi-output SOP reports the real output index (houdini-mcp-6y7).

        inputConnectors() describes ports, not wires, and used to yield a wrong
        source_output_index whenever the source had more than one output.
        """
        from houdini_mcp.tools import get_node_info, list_children

        geo = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo")
        iso = MockHouNode(path="/obj/geo1/iso1", name="iso1", node_type="iso")
        # Noise takes its input from iso's *second* output.
        noise = MockHouNode(path="/obj/geo1/noise1", name="noise1", node_type="noise", num_inputs=1)
        noise.setInput(0, iso, output_index=1)
        geo._children = [iso, noise]
        mock_connection.add_node(geo)
        mock_connection.add_node(iso)
        mock_connection.add_node(noise)

        result = get_node_info("/obj/geo1/noise1", include_params=False, include_input_details=True)
        assert result["input_connections"] == [
            {"input_index": 0, "source_node": "/obj/geo1/iso1", "source_output_index": 1}
        ]

        listed = list_children("/obj/geo1", compact=False)
        noise_row = next(c for c in listed["children"] if c["path"] == "/obj/geo1/noise1")
        assert noise_row["inputs"] == [
            {"index": 0, "source_node": "/obj/geo1/iso1", "output_index": 1}
        ]

    def test_unresolved_indirect_input_skipped_not_whole_fallback(self, mock_connection):
        """One record with inputNode() None must not drop every wire to the fallback.

        The fallback reports output index 0, so a wire from a multi-output
        source would lose its real index (houdini-mcp-6y7, PR #42 review).
        """
        from houdini_mcp.tools import get_node_info, list_children

        geo = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo")
        iso = MockHouNode(path="/obj/geo1/iso1", name="iso1", node_type="iso")
        merge = MockHouNode(path="/obj/geo1/merge1", name="merge1", node_type="merge", num_inputs=3)
        merge.setInput(0, iso, output_index=0)
        merge.setInput(1, iso, output_index=1)
        geo._children = [iso, merge]
        for n in (geo, iso, merge):
            mock_connection.add_node(n)

        real_connections = merge.inputConnections()
        unresolved = MagicMock()
        unresolved.inputIndex.return_value = 2
        unresolved.outputIndex.return_value = 0
        unresolved.inputNode.return_value = None
        merge.inputConnections = lambda: [*real_connections, unresolved]

        result = get_node_info("/obj/geo1/merge1", include_params=False, include_input_details=True)
        assert result["input_connections"] == [
            {"input_index": 0, "source_node": "/obj/geo1/iso1", "source_output_index": 0},
            {"input_index": 1, "source_node": "/obj/geo1/iso1", "source_output_index": 1},
        ]

        listed = list_children("/obj/geo1", compact=False)
        row = next(c for c in listed["children"] if c["path"] == "/obj/geo1/merge1")
        assert row["inputs"] == [
            {"index": 0, "source_node": "/obj/geo1/iso1", "output_index": 0},
            {"index": 1, "source_node": "/obj/geo1/iso1", "output_index": 1},
        ]

    def test_get_node_info_without_input_details(self, mock_connection):
        """Test get_node_info without input details."""
        from houdini_mcp.tools import get_node_info

        grid = MockHouNode(path="/obj/geo1/grid1", name="grid1", node_type="grid")
        mock_connection.add_node(grid)

        result = get_node_info(
            "/obj/geo1/grid1",
            include_params=False,
            max_params=50,
            include_input_details=False,
            host="localhost",
            port=18811,
        )

        assert result["status"] == "success"
        assert "input_connections" not in result
        assert "inputs" in result  # Basic inputs still included

    def test_get_node_info_multiple_inputs(self, mock_connection):
        """Test node with multiple input connections."""
        from houdini_mcp.tools import get_node_info

        grid = MockHouNode(path="/obj/geo1/grid1", name="grid1", node_type="grid")
        sphere = MockHouNode(path="/obj/geo1/sphere1", name="sphere1", node_type="sphere")
        merge = MockHouNode(path="/obj/geo1/merge1", name="merge1", node_type="merge")

        # Connect: merge has two inputs
        merge._inputs = [grid, sphere]
        grid._outputs = [merge]
        sphere._outputs = [merge]

        mock_connection.add_node(grid)
        mock_connection.add_node(sphere)
        mock_connection.add_node(merge)

        result = get_node_info(
            "/obj/geo1/merge1",
            include_params=False,
            max_params=50,
            include_input_details=True,
            host="localhost",
            port=18811,
        )

        assert result["status"] == "success"
        assert len(result["input_connections"]) == 2

        # Check both connections
        sources = [conn["source_node"] for conn in result["input_connections"]]
        assert "/obj/geo1/grid1" in sources
        assert "/obj/geo1/sphere1" in sources

    def test_get_node_info_no_inputs(self, mock_connection):
        """Test node with no inputs."""
        from houdini_mcp.tools import get_node_info

        grid = MockHouNode(path="/obj/geo1/grid1", name="grid1", node_type="grid")
        grid._inputs = []
        mock_connection.add_node(grid)

        result = get_node_info(
            "/obj/geo1/grid1",
            include_params=False,
            max_params=50,
            include_input_details=True,
            host="localhost",
            port=18811,
        )

        assert result["status"] == "success"
        assert "input_connections" in result
        assert len(result["input_connections"]) == 0


class TestConnectNodes:
    """Tests for connect_nodes function (HDMCP-6)."""

    def test_connect_nodes_success(self, mock_connection):
        """Test connecting two nodes successfully."""
        from houdini_mcp.tools import connect_nodes

        grid = MockHouNode(path="/obj/geo1/grid1", name="grid1", node_type="grid")
        noise = MockHouNode(path="/obj/geo1/noise1", name="noise1", node_type="noise")

        mock_connection.add_node(grid)
        mock_connection.add_node(noise)

        result = connect_nodes(
            "/obj/geo1/grid1", "/obj/geo1/noise1", 0, 0, host="localhost", port=18811
        )

        assert result["status"] == "success"
        assert result["source_node"] == "/obj/geo1/grid1"
        assert result["destination_node"] == "/obj/geo1/noise1"
        assert result["source_output_index"] == 0
        assert result["destination_input_index"] == 0

        # Verify connection was made
        assert noise._inputs[0] == grid
        assert noise in grid._outputs

    def test_connect_nodes_incompatible_types(self, mock_connection):
        """Test connecting incompatible node types returns error."""
        from houdini_mcp.tools import connect_nodes

        # SOP node
        grid = MockHouNode(path="/obj/geo1/grid1", name="grid1", node_type="grid")
        # DOP node
        dopnet = MockHouNode(path="/obj/dopnet1", name="dopnet1", node_type="dopnet")

        mock_connection.add_node(grid)
        mock_connection.add_node(dopnet)

        result = connect_nodes(
            "/obj/geo1/grid1", "/obj/dopnet1", 0, 0, host="localhost", port=18811
        )

        assert result["status"] == "error"
        assert "Incompatible node types" in result["message"]
        assert "Sop" in result["message"]
        assert "Dop" in result["message"]

    def test_connect_nodes_source_not_found(self, mock_connection):
        """Test error when source node not found."""
        from houdini_mcp.tools import connect_nodes

        noise = MockHouNode(path="/obj/geo1/noise1", name="noise1", node_type="noise")
        mock_connection.add_node(noise)

        result = connect_nodes(
            "/obj/geo1/nonexistent", "/obj/geo1/noise1", 0, 0, host="localhost", port=18811
        )

        assert result["status"] == "error"
        assert "Source node not found" in result["message"]

    def test_connect_nodes_destination_not_found(self, mock_connection):
        """Test error when destination node not found."""
        from houdini_mcp.tools import connect_nodes

        grid = MockHouNode(path="/obj/geo1/grid1", name="grid1", node_type="grid")
        mock_connection.add_node(grid)

        result = connect_nodes(
            "/obj/geo1/grid1", "/obj/geo1/nonexistent", 0, 0, host="localhost", port=18811
        )

        assert result["status"] == "error"
        assert "Destination node not found" in result["message"]

    def test_connect_nodes_replaces_existing(self, mock_connection):
        """Test connecting auto-disconnects existing connection."""
        from houdini_mcp.tools import connect_nodes

        grid = MockHouNode(path="/obj/geo1/grid1", name="grid1", node_type="grid")
        sphere = MockHouNode(path="/obj/geo1/sphere1", name="sphere1", node_type="sphere")
        noise = MockHouNode(path="/obj/geo1/noise1", name="noise1", node_type="noise")

        mock_connection.add_node(grid)
        mock_connection.add_node(sphere)
        mock_connection.add_node(noise)

        # First connection: grid -> noise
        noise.setInput(0, grid)
        assert noise._inputs[0] == grid

        # Second connection: sphere -> noise (should replace)
        result = connect_nodes(
            "/obj/geo1/sphere1", "/obj/geo1/noise1", 0, 0, host="localhost", port=18811
        )

        assert result["status"] == "success"
        assert noise._inputs[0] == sphere
        assert noise in sphere._outputs
        assert noise not in grid._outputs

    def test_connect_nodes_multiple_inputs(self, mock_connection):
        """Test connecting to different input indices."""
        from houdini_mcp.tools import connect_nodes

        grid = MockHouNode(path="/obj/geo1/grid1", name="grid1", node_type="grid")
        sphere = MockHouNode(path="/obj/geo1/sphere1", name="sphere1", node_type="sphere")
        merge = MockHouNode(path="/obj/geo1/merge1", name="merge1", node_type="merge", num_inputs=2)

        mock_connection.add_node(grid)
        mock_connection.add_node(sphere)
        mock_connection.add_node(merge)

        # Connect grid to input 0
        result1 = connect_nodes(
            "/obj/geo1/grid1", "/obj/geo1/merge1", 0, 0, host="localhost", port=18811
        )
        assert result1["status"] == "success"

        # Connect sphere to input 1
        result2 = connect_nodes(
            "/obj/geo1/sphere1", "/obj/geo1/merge1", 1, 0, host="localhost", port=18811
        )
        assert result2["status"] == "success"

        assert merge._inputs[0] == grid
        assert merge._inputs[1] == sphere

    def test_connect_nodes_refuses_input_index_the_node_lacks(self, mock_connection):
        """An out-of-range dst_input_index is refused before setInput (houdini-mcp-n5n)."""
        from houdini_mcp.tools import connect_nodes

        grid = MockHouNode(path="/obj/geo1/grid1", name="grid1", node_type="grid")
        # A two-input SOP: index 2 does not exist.
        merge = MockHouNode(path="/obj/geo1/merge1", name="merge1", node_type="merge", num_inputs=2)
        mock_connection.add_node(grid)
        mock_connection.add_node(merge)

        result = connect_nodes(
            "/obj/geo1/grid1", "/obj/geo1/merge1", 2, 0, host="localhost", port=18811
        )

        assert result["status"] == "error"
        assert result["error"] == "invalid_input"
        assert result["node"] == "/obj/geo1/merge1"
        assert result["dst_input_index"] == 2
        assert result["available"] == 2
        assert "0..1" in result["message"]
        assert merge._inputs == [None, None], "setInput must not have run"

    def test_connect_nodes_refuses_negative_index(self, mock_connection):
        """Negative indices are refused on either side (houdini-mcp-n5n)."""
        from houdini_mcp.tools import connect_nodes

        grid = MockHouNode(path="/obj/geo1/grid1", name="grid1", node_type="grid")
        noise = MockHouNode(path="/obj/geo1/noise1", name="noise1", node_type="noise", num_inputs=1)
        mock_connection.add_node(grid)
        mock_connection.add_node(noise)

        bad_dst = connect_nodes(
            "/obj/geo1/grid1", "/obj/geo1/noise1", -1, 0, host="localhost", port=18811
        )
        assert bad_dst["status"] == "error"
        assert bad_dst["error"] == "invalid_input"
        assert "dst_input_index" in bad_dst["message"]

        bad_src = connect_nodes(
            "/obj/geo1/grid1", "/obj/geo1/noise1", 0, -1, host="localhost", port=18811
        )
        assert bad_src["status"] == "error"
        assert bad_src["error"] == "invalid_input"
        assert "src_output_index" in bad_src["message"]

    def test_connect_nodes_refuses_output_index_the_node_lacks(self, mock_connection):
        """src_output_index beyond the source's outputs is refused (houdini-mcp-n5n)."""
        from houdini_mcp.tools import connect_nodes

        grid = MockHouNode(path="/obj/geo1/grid1", name="grid1", node_type="grid")
        noise = MockHouNode(path="/obj/geo1/noise1", name="noise1", node_type="noise", num_inputs=1)
        mock_connection.add_node(grid)
        mock_connection.add_node(noise)

        result = connect_nodes(
            "/obj/geo1/grid1", "/obj/geo1/noise1", 0, 3, host="localhost", port=18811
        )
        assert result["status"] == "error"
        assert result["error"] == "invalid_input"
        assert result["src_output_index"] == 3
        assert noise._inputs == [None], "setInput must not have run"


class TestDisconnectNodeInput:
    """Tests for disconnect_node_input function (HDMCP-6)."""

    def test_disconnect_node_input_success(self, mock_connection):
        """Test disconnecting an input successfully."""
        from houdini_mcp.tools import disconnect_node_input

        grid = MockHouNode(path="/obj/geo1/grid1", name="grid1", node_type="grid")
        noise = MockHouNode(path="/obj/geo1/noise1", name="noise1", node_type="noise")

        mock_connection.add_node(grid)
        mock_connection.add_node(noise)

        # Connect first
        noise.setInput(0, grid)
        assert noise._inputs[0] == grid

        # Disconnect
        result = disconnect_node_input("/obj/geo1/noise1", 0, host="localhost", port=18811)

        assert result["status"] == "success"
        assert result["was_connected"] is True
        assert result["previous_source"] == "/obj/geo1/grid1"
        assert noise._inputs[0] is None

    def test_disconnect_node_input_already_disconnected(self, mock_connection):
        """Test disconnecting an already disconnected input."""
        from houdini_mcp.tools import disconnect_node_input

        noise = MockHouNode(path="/obj/geo1/noise1", name="noise1", node_type="noise")
        noise._inputs = [None]
        mock_connection.add_node(noise)

        result = disconnect_node_input("/obj/geo1/noise1", 0, host="localhost", port=18811)

        assert result["status"] == "success"
        assert result["was_connected"] is False
        assert "already disconnected" in result["message"]

    def test_disconnect_node_input_node_not_found(self, mock_connection):
        """Test error when node not found."""
        from houdini_mcp.tools import disconnect_node_input

        result = disconnect_node_input("/obj/geo1/nonexistent", 0, host="localhost", port=18811)

        assert result["status"] == "error"
        assert "Node not found" in result["message"]

    def test_disconnect_node_input_invalid_index(self, mock_connection):
        """Test error when input index out of range."""
        from houdini_mcp.tools import disconnect_node_input

        noise = MockHouNode(path="/obj/geo1/noise1", name="noise1", node_type="noise")
        noise._inputs = [None]
        mock_connection.add_node(noise)

        result = disconnect_node_input("/obj/geo1/noise1", 5, host="localhost", port=18811)

        assert result["status"] == "error"
        assert "out of range" in result["message"]


class TestSetNodeFlags:
    """Tests for set_node_flags function (HDMCP-6)."""

    def test_set_node_flags_display_and_render(self, mock_connection):
        """Test setting display and render flags."""
        from houdini_mcp.tools import set_node_flags

        sphere = MockHouNode(path="/obj/geo1/sphere1", name="sphere1", node_type="sphere")
        mock_connection.add_node(sphere)

        result = set_node_flags(
            "/obj/geo1/sphere1",
            display=True,
            render=True,
            bypass=None,
            host="localhost",
            port=18811,
        )

        assert result["status"] == "success"
        assert result["flags_set"]["display"] is True
        assert result["flags_set"]["render"] is True
        assert "bypass" not in result["flags_set"]
        assert sphere._display_flag is True
        assert sphere._render_flag is True

    def test_set_node_flags_bypass_only(self, mock_connection):
        """Test setting bypass flag only."""
        from houdini_mcp.tools import set_node_flags

        noise = MockHouNode(path="/obj/geo1/noise1", name="noise1", node_type="noise")
        mock_connection.add_node(noise)

        result = set_node_flags(
            "/obj/geo1/noise1", display=None, render=None, bypass=True, host="localhost", port=18811
        )

        assert result["status"] == "success"
        assert result["flags_set"]["bypass"] is True
        assert "display" not in result["flags_set"]
        assert "render" not in result["flags_set"]
        assert noise._bypass is True

    def test_set_node_flags_all_none(self, mock_connection):
        """Test setting no flags (all None)."""
        from houdini_mcp.tools import set_node_flags

        sphere = MockHouNode(path="/obj/geo1/sphere1", name="sphere1", node_type="sphere")
        mock_connection.add_node(sphere)

        result = set_node_flags(
            "/obj/geo1/sphere1",
            display=None,
            render=None,
            bypass=None,
            host="localhost",
            port=18811,
        )

        assert result["status"] == "success"
        assert len(result["flags_set"]) == 0
        assert "No flags were set" in result["message"]

    def test_set_node_flags_node_not_found(self, mock_connection):
        """Test error when node not found."""
        from houdini_mcp.tools import set_node_flags

        result = set_node_flags(
            "/obj/geo1/nonexistent",
            display=True,
            render=None,
            bypass=None,
            host="localhost",
            port=18811,
        )

        assert result["status"] == "error"
        assert "Node not found" in result["message"]

    def test_set_node_flags_mixed_values(self, mock_connection):
        """Test setting mixed flag values."""
        from houdini_mcp.tools import set_node_flags

        sphere = MockHouNode(path="/obj/geo1/sphere1", name="sphere1", node_type="sphere")
        sphere._display_flag = True
        sphere._render_flag = True
        mock_connection.add_node(sphere)

        # Turn off display, keep render on
        result = set_node_flags(
            "/obj/geo1/sphere1",
            display=False,
            render=None,
            bypass=None,
            host="localhost",
            port=18811,
        )

        assert result["status"] == "success"
        assert result["flags_set"]["display"] is False
        assert sphere._display_flag is False
        assert sphere._render_flag is True  # Unchanged


class TestReorderInputs:
    """Tests for reorder_inputs function (HDMCP-6)."""

    def test_reorder_inputs_swap_first_two(self, mock_connection):
        """Test swapping first two inputs on a merge node."""
        from houdini_mcp.tools import reorder_inputs

        grid = MockHouNode(path="/obj/geo1/grid1", name="grid1", node_type="grid")
        sphere = MockHouNode(path="/obj/geo1/sphere1", name="sphere1", node_type="sphere")
        box = MockHouNode(path="/obj/geo1/box1", name="box1", node_type="box")
        merge = MockHouNode(path="/obj/geo1/merge1", name="merge1", node_type="merge")

        mock_connection.add_node(grid)
        mock_connection.add_node(sphere)
        mock_connection.add_node(box)
        mock_connection.add_node(merge)

        # Connect: grid->0, sphere->1, box->2
        merge.setInput(0, grid)
        merge.setInput(1, sphere)
        merge.setInput(2, box)

        # Swap first two: [1, 0, 2]
        result = reorder_inputs("/obj/geo1/merge1", [1, 0, 2], host="localhost", port=18811)

        assert result["status"] == "success"
        assert result["reconnection_count"] == 3

        # Check new order: sphere->0, grid->1, box->2
        assert merge._inputs[0] == sphere
        assert merge._inputs[1] == grid
        assert merge._inputs[2] == box

    def test_reorder_inputs_reverse_three(self, mock_connection):
        """Test reversing three inputs."""
        from houdini_mcp.tools import reorder_inputs

        grid = MockHouNode(path="/obj/geo1/grid1", name="grid1", node_type="grid")
        sphere = MockHouNode(path="/obj/geo1/sphere1", name="sphere1", node_type="sphere")
        box = MockHouNode(path="/obj/geo1/box1", name="box1", node_type="box")
        merge = MockHouNode(path="/obj/geo1/merge1", name="merge1", node_type="merge")

        mock_connection.add_node(grid)
        mock_connection.add_node(sphere)
        mock_connection.add_node(box)
        mock_connection.add_node(merge)

        merge.setInput(0, grid)
        merge.setInput(1, sphere)
        merge.setInput(2, box)

        # Reverse: [2, 1, 0]
        result = reorder_inputs("/obj/geo1/merge1", [2, 1, 0], host="localhost", port=18811)

        assert result["status"] == "success"
        assert merge._inputs[0] == box
        assert merge._inputs[1] == sphere
        assert merge._inputs[2] == grid

    def test_reorder_inputs_node_not_found(self, mock_connection):
        """Test error when node not found."""
        from houdini_mcp.tools import reorder_inputs

        result = reorder_inputs("/obj/geo1/nonexistent", [1, 0], host="localhost", port=18811)

        assert result["status"] == "error"
        assert "Node not found" in result["message"]

    def test_reorder_inputs_invalid_order_length(self, mock_connection):
        """Test error when new_order length exceeds inputs."""
        from houdini_mcp.tools import reorder_inputs

        merge = MockHouNode(path="/obj/geo1/merge1", name="merge1", node_type="merge")
        merge._inputs = [None, None]  # Only 2 inputs
        mock_connection.add_node(merge)

        result = reorder_inputs("/obj/geo1/merge1", [0, 1, 2, 3, 4], host="localhost", port=18811)

        assert result["status"] == "error"
        assert "exceeds number of inputs" in result["message"]

    def test_reorder_inputs_invalid_indices(self, mock_connection):
        """Test error when indices are out of range."""
        from houdini_mcp.tools import reorder_inputs

        merge = MockHouNode(path="/obj/geo1/merge1", name="merge1", node_type="merge")
        merge._inputs = [None, None, None]
        mock_connection.add_node(merge)

        result = reorder_inputs("/obj/geo1/merge1", [0, 5, 2], host="localhost", port=18811)

        assert result["status"] == "error"
        assert "Invalid indices" in result["message"]

    def test_reorder_inputs_with_gaps(self, mock_connection):
        """Test reordering with some None inputs."""
        from houdini_mcp.tools import reorder_inputs

        grid = MockHouNode(path="/obj/geo1/grid1", name="grid1", node_type="grid")
        sphere = MockHouNode(path="/obj/geo1/sphere1", name="sphere1", node_type="sphere")
        merge = MockHouNode(path="/obj/geo1/merge1", name="merge1", node_type="merge")

        mock_connection.add_node(grid)
        mock_connection.add_node(sphere)
        mock_connection.add_node(merge)

        # Connect with gap: grid->0, None->1, sphere->2
        merge.setInput(0, grid)
        merge.setInput(2, sphere)

        # Swap: [2, 1, 0]
        result = reorder_inputs("/obj/geo1/merge1", [2, 1, 0], host="localhost", port=18811)

        assert result["status"] == "success"
        # sphere->0, None->1, grid->2
        assert merge._inputs[0] == sphere
        assert merge._inputs[1] is None
        assert merge._inputs[2] == grid


class TestGetHoudiniHelp:
    """Tests for get_houdini_help web scraping function."""

    def test_get_houdini_help_unsupported_type(self):
        """Test error for unsupported help type."""
        from houdini_mcp.tools import get_houdini_help

        result = get_houdini_help("invalid_type", "box")

        assert result["status"] == "error"
        assert "Unsupported help type" in result["message"]
        assert "sop" in result["message"]  # Should list valid types

    @patch("requests.get")
    def test_get_houdini_help_network_error(self, mock_get):
        """Test handling of network connection errors."""
        import requests

        from houdini_mcp.tools import get_houdini_help

        mock_get.side_effect = requests.exceptions.ConnectionError("Network unreachable")

        result = get_houdini_help("sop", "box")

        assert result["status"] == "error"
        assert "Network error" in result["message"]

    @patch("requests.get")
    def test_get_houdini_help_404_error(self, mock_get):
        """Test handling of 404 Not Found."""
        from houdini_mcp.tools import get_houdini_help

        mock_response = MagicMock()
        mock_response.status_code = 404
        mock_get.return_value = mock_response

        result = get_houdini_help("sop", "nonexistent_node_xyz")

        assert result["status"] == "error"
        assert "not found" in result["message"].lower()
        assert "url" in result

    @patch("requests.get")
    def test_get_houdini_help_server_error(self, mock_get):
        """Test handling of server errors."""
        from houdini_mcp.tools import get_houdini_help

        mock_response = MagicMock()
        mock_response.status_code = 500
        mock_get.return_value = mock_response

        result = get_houdini_help("sop", "box")

        assert result["status"] == "error"
        assert "500" in result["message"]

    @patch("requests.get")
    def test_get_houdini_help_timeout(self, mock_get):
        """Test handling of request timeout."""
        import requests

        from houdini_mcp.tools import get_houdini_help

        mock_get.side_effect = requests.exceptions.Timeout("Connection timed out")

        result = get_houdini_help("sop", "box", timeout=5)

        assert result["status"] == "error"
        assert "timed out" in result["message"].lower()

    @patch("requests.get")
    def test_get_houdini_help_success_sop(self, mock_get):
        """Test successful parsing of SOP node documentation."""
        from houdini_mcp.tools import get_houdini_help

        # Mock HTML response similar to real SideFX docs
        mock_html = """
        <html>
        <body>
            <h1 class="title">Box <span class="subtitle">SOP</span></h1>
            <p class="summary">Creates a box or cube shape.</p>
            <div class="parameter">
                <p class="label">Size</p>
                <div class="content">
                    <p>The size of the box in each axis.</p>
                </div>
            </div>
            <div class="parameter">
                <p class="label">Center</p>
                <div class="content">
                    <p>The center position of the box.</p>
                </div>
            </div>
            <div id="inputs-body">
                <div class="def">
                    <p class="label">Input 1</p>
                    <div class="content">Optional geometry input</div>
                </div>
            </div>
        </body>
        </html>
        """
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = mock_html
        mock_get.return_value = mock_response

        result = get_houdini_help("sop", "box")

        assert result["status"] == "success"
        assert "Box" in result["title"]
        assert "SOP" in result["title"]
        assert "box" in result["description"].lower() or "cube" in result["description"].lower()
        assert "parameters" in result
        assert len(result["parameters"]) == 2
        assert result["parameters"][0]["name"] == "Size"
        assert "inputs" in result
        assert len(result["inputs"]) == 1

    @patch("requests.get")
    def test_get_houdini_help_vex_function(self, mock_get):
        """Test parsing of VEX function documentation."""
        from houdini_mcp.tools import get_houdini_help

        mock_html = """
        <html>
        <body>
            <h1 class="title">noise <span class="subtitle">VEX function</span></h1>
            <p class="summary">Generates noise using various algorithms.</p>
            <div class="signature">float noise(vector pos)</div>
            <div id="returns-body">Returns a float value between 0 and 1.</div>
            <div class="parameter">
                <p class="label">pos</p>
                <div class="content">
                    <p>The position to sample noise at.</p>
                </div>
            </div>
        </body>
        </html>
        """
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = mock_html
        mock_get.return_value = mock_response

        result = get_houdini_help("vex_function", "noise")

        assert result["status"] == "success"
        assert "noise" in result["title"].lower()
        assert result["help_type"] == "vex_function"
        assert "vex_info" in result
        assert "float noise" in result["vex_info"]["signature"]

    @patch("requests.get")
    def test_get_houdini_help_parameter_with_options(self, mock_get):
        """Test parsing parameters with menu options."""
        from houdini_mcp.tools import get_houdini_help

        mock_html = """
        <html>
        <body>
            <h1 class="title">Copy to Points <span class="subtitle">SOP</span></h1>
            <p class="summary">Copies geometry to points.</p>
            <div class="parameter">
                <p class="label">Pack and Instance</p>
                <div class="content">
                    <p>How to handle the copied geometry.</p>
                    <div class="defs">
                        <div class="def">
                            <p class="label">Off</p>
                            <div class="content">Copy geometry directly.</div>
                        </div>
                        <div class="def">
                            <p class="label">Pack</p>
                            <div class="content">Pack geometry into packed primitives.</div>
                        </div>
                    </div>
                </div>
            </div>
        </body>
        </html>
        """
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = mock_html
        mock_get.return_value = mock_response

        result = get_houdini_help("sop", "copytopoints")

        assert result["status"] == "success"
        assert len(result["parameters"]) == 1
        param = result["parameters"][0]
        assert "options" in param
        assert len(param["options"]) == 2
        assert param["options"][0]["name"] == "Off"
        assert param["options"][1]["name"] == "Pack"

    @patch("requests.get")
    def test_get_houdini_help_url_mapping(self, mock_get):
        """Test that URL mapping covers all documented types."""
        from houdini_mcp.tools import get_houdini_help

        mock_response = MagicMock()
        mock_response.status_code = 404
        mock_get.return_value = mock_response

        # Just verify the function doesn't error on valid types
        valid_types = [
            "sop",
            "obj",
            "dop",
            "cop2",
            "chop",
            "vop",
            "lop",
            "top",
            "rop",
            "vex_function",
            "python_hou",
        ]

        for help_type in valid_types:
            result = get_houdini_help(help_type, "test_item")
            assert "Unsupported help type" not in result.get("message", "")


class TestMaterialTools:
    """Tests for material creation and assignment tools."""

    def test_create_material_parent_not_found(self, mock_connection):
        """Test error when parent context doesn't exist."""
        from houdini_mcp.tools import create_material

        # Remove /mat from the mock
        mock_connection._nodes.pop("/mat", None)

        result = create_material(
            parent_path="/nonexistent",
            host="localhost",
            port=18811,
        )

        assert result["status"] == "error"
        assert (
            "not found" in result["message"].lower() or "cannot find" in result["message"].lower()
        )

    def test_assign_material_geometry_not_found(self, mock_connection):
        """Test error when geometry node doesn't exist."""
        from houdini_mcp.tools import assign_material

        result = assign_material(
            geometry_path="/obj/nonexistent_geo",
            material_path="/mat/test_mat",
            host="localhost",
            port=18811,
        )

        assert result["status"] == "error"
        assert "not found" in result["message"].lower()

    def test_assign_material_material_not_found(self, mock_connection):
        """Test error when material node doesn't exist."""
        from houdini_mcp.tools import assign_material

        # Create a geo node (geo type is recognized as Object in MockHouNode)
        geo = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo")
        mock_connection.add_node(geo)

        result = assign_material(
            geometry_path="/obj/geo1",
            material_path="/mat/nonexistent_mat",
            host="localhost",
            port=18811,
        )

        assert result["status"] == "error"
        assert "not found" in result["message"].lower()

    def test_get_material_info_not_found(self, mock_connection):
        """Test error when material doesn't exist."""
        from houdini_mcp.tools import get_material_info

        result = get_material_info(
            material_path="/mat/nonexistent",
            host="localhost",
            port=18811,
        )

        assert result["status"] == "error"
        assert "not found" in result["message"].lower()

    def test_get_material_info_success(self, mock_connection):
        """Test successful material info retrieval."""
        from houdini_mcp.tools import get_material_info

        # Create a mock material node with params dict
        mat = MockHouNode(
            path="/mat/principledshader1",
            name="principledshader1",
            node_type="principledshader",
            params={
                "basecolor": [1.0, 0.0, 0.0],
                "rough": 0.5,
                "metallic": 0.0,
            },
        )
        mock_connection.add_node(mat)

        result = get_material_info(
            material_path="/mat/principledshader1",
            host="localhost",
            port=18811,
        )

        assert result["status"] == "success"
        assert result["material_name"] == "principledshader1"
        assert result["material_type"] == "principledshader"

    def test_create_material_success(self, mock_connection):
        """Test successful material creation."""
        from houdini_mcp.tools import create_material

        # Add /mat context to the mock
        mat_context = MockHouNode(path="/mat", name="mat", node_type="matnet")
        mock_connection.add_node(mat_context)
        mock_connection._nodes["/mat"] = mat_context

        result = create_material(
            material_type="principledshader",
            name="test_material",
            host="localhost",
            port=18811,
        )

        assert result["status"] == "success"
        assert "material_path" in result
        assert "test_material" in result["material_path"]
        assert result["material_type"] == "principledshader"

    def test_create_material_with_parameters(self, mock_connection):
        """Test material creation with custom parameters."""
        from houdini_mcp.tools import create_material

        mat_context = MockHouNode(path="/mat", name="mat", node_type="matnet")
        mock_connection.add_node(mat_context)
        mock_connection._nodes["/mat"] = mat_context

        result = create_material(
            material_type="principledshader",
            name="red_metal",
            parameters={"basecolor": [1, 0, 0], "metallic": 1.0},
            host="localhost",
            port=18811,
        )

        assert result["status"] == "success"
        assert "red_metal" in result["material_path"]
        # Side effects: parameters actually landed on the created node.
        assert sorted(result["parameters_set"]) == ["basecolor", "metallic"]
        created = mat_context._children[-1]
        assert created.name() == "red_metal"
        assert created._params["metallic"] == 1.0
        assert list(created._params["basecolor"]) == [1, 0, 0]

    def test_assign_material_success(self, mock_connection):
        """Test successful material assignment to geometry."""
        from houdini_mcp.tools import assign_material

        # Create geometry node with a child SOP (required for material assignment)
        geo = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo")
        sphere = MockHouNode(path="/obj/geo1/sphere1", name="sphere1", node_type="sphere")
        sphere._parent = geo
        sphere._display_flag = True
        geo._children = [sphere]
        mock_connection.add_node(geo)
        mock_connection.add_node(sphere)

        # Create material node
        mat = MockHouNode(path="/mat/test_mat", name="test_mat", node_type="principledshader")
        mock_connection.add_node(mat)

        result = assign_material(
            geometry_path="/obj/geo1",
            material_path="/mat/test_mat",
            host="localhost",
            port=18811,
        )

        assert result["status"] == "success"
        assert result["geometry_path"] == "/obj/geo1"
        assert result["material_path"] == "/mat/test_mat"
        # Side effects: a Material SOP was created inside the geo network and
        # points at the assigned material.
        assert result["method"] == "material_sop"
        mat_sop = next((c for c in geo._children if c.type().name() == "material"), None)
        assert mat_sop is not None, "expected a material SOP created inside /obj/geo1"
        assert result["material_sop_path"] == mat_sop.path()
        assert mat_sop._params.get("shop_materialpath1") == "/mat/test_mat"


class TestLayoutTools:
    """Tests for node layout and organization tools."""

    def test_layout_children_node_not_found(self, mock_connection):
        """Test error when parent node doesn't exist."""
        from houdini_mcp.tools import layout_children

        result = layout_children(
            node_path="/obj/nonexistent",
            host="localhost",
            port=18811,
        )

        assert result["status"] == "error"
        assert "not found" in result["message"].lower()

    def test_layout_children_empty(self, mock_connection):
        """Test layout with no children."""
        from houdini_mcp.tools import layout_children

        geo = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo")
        geo._children = []
        mock_connection.add_node(geo)

        result = layout_children(
            node_path="/obj/geo1",
            host="localhost",
            port=18811,
        )

        assert result["status"] == "success"
        assert result["child_count"] == 0

    def test_set_node_color_not_found(self, mock_connection):
        """Test error when node doesn't exist."""
        from houdini_mcp.tools import set_node_color

        result = set_node_color(
            node_path="/obj/nonexistent",
            color=[1, 0, 0],
            host="localhost",
            port=18811,
        )

        assert result["status"] == "error"
        assert "not found" in result["message"].lower()

    def test_set_node_color_invalid_color(self, mock_connection):
        """Test error with invalid color format."""
        from houdini_mcp.tools import set_node_color

        geo = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo")
        mock_connection.add_node(geo)

        result = set_node_color(
            node_path="/obj/geo1",
            color=[1, 0],  # Only 2 values instead of 3
            host="localhost",
            port=18811,
        )

        assert result["status"] == "error"
        assert "3 values" in result["message"]

    def test_set_node_position_not_found(self, mock_connection):
        """Test error when node doesn't exist."""
        from houdini_mcp.tools import set_node_position

        result = set_node_position(
            node_path="/obj/nonexistent",
            x=0,
            y=0,
            host="localhost",
            port=18811,
        )

        assert result["status"] == "error"
        assert "not found" in result["message"].lower()

    def test_create_network_box_parent_not_found(self, mock_connection):
        """Test error when parent doesn't exist."""
        from houdini_mcp.tools import create_network_box

        result = create_network_box(
            parent_path="/obj/nonexistent",
            node_paths=["/obj/nonexistent/sphere1"],
            host="localhost",
            port=18811,
        )

        assert result["status"] == "error"
        assert "not found" in result["message"].lower()

    def test_create_network_box_missing_member_not_applied(self, mock_connection):
        """A missing member is rejected before the box is created."""
        from houdini_mcp.tools import create_network_box

        geo = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo")
        mock_connection.add_node(geo)

        result = create_network_box(
            parent_path="/obj/geo1",
            node_paths=["/obj/geo1/missing"],
            host="localhost",
            port=18811,
        )

        assert result["status"] == "error" and result["outcome"] == "not_applied"
        assert result["message"] == "Node not found: /obj/geo1/missing"

    def test_create_network_box_empty_nodes(self, mock_connection):
        """Test error with no nodes specified."""
        from houdini_mcp.tools import create_network_box

        geo = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo")
        mock_connection.add_node(geo)

        result = create_network_box(
            parent_path="/obj/geo1",
            node_paths=[],
            host="localhost",
            port=18811,
        )

        assert result["status"] == "error"
        assert "no nodes" in result["message"].lower()

    def test_layout_children_success(self, mock_connection):
        """Test successful layout with children."""
        from houdini_mcp.tools import layout_children

        # Create parent with children
        geo = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo")
        sphere = MockHouNode(path="/obj/geo1/sphere1", name="sphere1", node_type="sphere")
        box = MockHouNode(path="/obj/geo1/box1", name="box1", node_type="box")
        geo._children = [sphere, box]
        mock_connection.add_node(geo)
        mock_connection.add_node(sphere)
        mock_connection.add_node(box)

        result = layout_children(
            node_path="/obj/geo1",
            host="localhost",
            port=18811,
        )

        assert result["status"] == "success"
        assert result["node_path"] == "/obj/geo1"
        assert result["child_count"] == 2
        # Side effect: Houdini's layoutChildren was invoked with the spacing.
        assert geo.layout_calls == [(2.0, 1.0)]

    def test_layout_children_custom_spacing_reaches_houdini(self, mock_connection):
        """Custom spacing parameters must be forwarded to layoutChildren."""
        from houdini_mcp.tools import layout_children

        geo = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo")
        child = MockHouNode(path="/obj/geo1/a", name="a", node_type="null")
        geo._children = [child]
        mock_connection.add_node(geo)

        result = layout_children(
            node_path="/obj/geo1",
            horizontal_spacing=3.5,
            vertical_spacing=2.25,
            host="localhost",
            port=18811,
        )

        assert result["status"] == "success"
        assert result["horizontal_spacing"] == 3.5
        assert result["vertical_spacing"] == 2.25
        assert geo.layout_calls == [(3.5, 2.25)]

    def test_layout_children_empty_does_not_invoke_houdini(self, mock_connection):
        """Zero children returns success without a layoutChildren call."""
        from houdini_mcp.tools import layout_children

        geo = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo", children=[])
        mock_connection.add_node(geo)

        result = layout_children(node_path="/obj/geo1", host="localhost", port=18811)

        assert result["status"] == "success"
        assert result["child_count"] == 0
        assert geo.layout_calls == []

    def test_set_node_color_success(self, mock_connection):
        """Test successfully setting node color."""
        from houdini_mcp.tools import set_node_color

        geo = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo")
        mock_connection.add_node(geo)

        result = set_node_color(
            node_path="/obj/geo1",
            color=[1.0, 0.0, 0.0],  # Red
            host="localhost",
            port=18811,
        )

        assert result["status"] == "success"
        assert result["node_path"] == "/obj/geo1"
        assert result["color"] == [1.0, 0.0, 0.0]
        # Side effect: the node's stored color changed.
        assert geo.color() is not None
        assert geo.color().rgb() == (1.0, 0.0, 0.0)

    def test_set_node_position_success(self, mock_connection):
        """Test successfully setting node position."""
        from houdini_mcp.tools import set_node_position

        geo = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo")
        mock_connection.add_node(geo)

        result = set_node_position(
            node_path="/obj/geo1",
            x=5.0,
            y=-3.0,
            host="localhost",
            port=18811,
        )

        assert result["status"] == "success"
        assert result["node_path"] == "/obj/geo1"
        assert result["position"] == [5.0, -3.0]
        # Side effect: the node's network-editor position moved.
        assert geo.position() == (5.0, -3.0)

    def test_create_network_box_success(self, mock_connection):
        """Test successful network box creation."""
        from houdini_mcp.tools import create_network_box

        # Create parent with children to box
        geo = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo")
        sphere = MockHouNode(path="/obj/geo1/sphere1", name="sphere1", node_type="sphere")
        box = MockHouNode(path="/obj/geo1/box1", name="box1", node_type="box")
        sphere._parent = geo
        box._parent = geo
        geo._children = [sphere, box]
        mock_connection.add_node(geo)
        mock_connection.add_node(sphere)
        mock_connection.add_node(box)

        result = create_network_box(
            parent_path="/obj/geo1",
            node_paths=["/obj/geo1/sphere1", "/obj/geo1/box1"],
            label="My Nodes",
            host="localhost",
            port=18811,
        )

        assert result["status"] == "success"
        assert "network_box_name" in result
        assert result["label"] == "My Nodes"
        # Result returns list of paths, not count
        assert len(result["nodes_contained"]) == 2
        # Side effects: a box exists on the parent, labeled, containing BOTH nodes.
        assert len(geo._network_boxes) == 1
        netbox = geo._network_boxes[0]
        assert netbox._label == "My Nodes"
        assert {n.path() for n in netbox._nodes} == {"/obj/geo1/sphere1", "/obj/geo1/box1"}

    def test_create_network_box_with_color_side_effect(self, mock_connection):
        """Network box color parameter reaches the created box."""
        from houdini_mcp.tools import create_network_box

        geo = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo")
        child = MockHouNode(path="/obj/geo1/a", name="a", node_type="null")
        child._parent = geo
        geo._children = [child]
        mock_connection.add_node(geo)
        mock_connection.add_node(child)

        result = create_network_box(
            parent_path="/obj/geo1",
            node_paths=["/obj/geo1/a"],
            label="Input",
            color=[0.2, 0.6, 0.2],
            host="localhost",
            port=18811,
        )

        assert result["status"] == "success"
        netbox = geo._network_boxes[0]
        assert netbox._color is not None
        assert netbox._color.rgb() == (0.2, 0.6, 0.2)


class TestResponseSizeMetadata:
    """Tests for response size warnings and metadata."""

    def test_add_response_metadata_small_response(self):
        """Test that small responses get size metadata added."""
        from houdini_mcp.tools import _add_response_metadata

        result = {"status": "success", "data": "small"}
        augmented = _add_response_metadata(result)

        assert "_response_size_bytes" in augmented
        assert augmented["_response_size_bytes"] > 0
        # Small response shouldn't have warnings
        assert "_response_size_warning" not in augmented

    def test_add_response_metadata_large_response(self):
        """Test that large responses get capped with truncation metadata."""
        from houdini_mcp.tools import RESPONSE_SIZE_LARGE_THRESHOLD, _add_response_metadata

        # Create a response larger than the threshold (will be capped at DEFAULT_RESPONSE_CAP_BYTES)
        large_data = "x" * (RESPONSE_SIZE_LARGE_THRESHOLD + 1000)
        result = {"status": "success", "data": large_data}
        augmented = _add_response_metadata(result)

        # Large responses are now capped, so they have truncation metadata
        assert "_truncated" in augmented
        assert augmented["_truncated"] is True
        assert "original_size_bytes" in augmented
        assert "truncated_size_bytes" in augmented

    def test_add_response_metadata_medium_response(self):
        """Test that medium responses (between warning and large) get capped."""
        from houdini_mcp.tools import (
            RESPONSE_SIZE_LARGE_THRESHOLD,
            RESPONSE_SIZE_WARNING_THRESHOLD,
            _add_response_metadata,
        )

        # Create a response between warning and large thresholds
        # This will still exceed DEFAULT_RESPONSE_CAP_BYTES (16KB) so it gets capped
        medium_size = (RESPONSE_SIZE_WARNING_THRESHOLD + RESPONSE_SIZE_LARGE_THRESHOLD) // 2
        medium_data = "x" * medium_size
        result = {"status": "success", "data": medium_data}
        augmented = _add_response_metadata(result)

        # Medium-large responses get capped at 16KB
        assert "_truncated" in augmented
        assert augmented["_truncated"] is True
        assert "original_size_bytes" in augmented

    def test_estimate_response_size(self):
        """Test response size estimation."""
        from houdini_mcp.tools import _estimate_response_size

        # Empty dict
        assert _estimate_response_size({}) == 2  # "{}"

        # Simple dict
        size = _estimate_response_size({"key": "value"})
        assert size > 0

        # List of items
        size = _estimate_response_size([1, 2, 3, 4, 5])
        assert size > 0

    def test_list_children_includes_response_size(self, mock_connection):
        """Test that list_children includes response size metadata."""
        from houdini_mcp.tools import list_children

        geo = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo")
        sphere = MockHouNode(path="/obj/geo1/sphere1", name="sphere1", node_type="sphere")
        geo._children = [sphere]
        mock_connection.add_node(geo)
        mock_connection.add_node(sphere)

        result = list_children("/obj/geo1", host="localhost", port=18811)

        assert result["status"] == "success"
        assert "_response_size_bytes" in result

    def test_find_nodes_includes_response_size(self, mock_connection):
        """Test that find_nodes includes response size metadata."""
        from houdini_mcp.tools import find_nodes

        geo = MockHouNode(path="/obj/geo1", name="geo1", node_type="geo")
        mock_connection.add_node(geo)

        result = find_nodes("/obj", "*", host="localhost", port=18811)

        assert result["status"] == "success"
        assert "_response_size_bytes" in result


class TestConnectionErrorHandling:
    """Tests for graceful connection error handling."""

    def test_handle_connection_error_timeout(self):
        """Test that TimeoutError produces a helpful error response."""
        from houdini_mcp.tools import _handle_connection_error

        error = TimeoutError("Connection timed out")
        result = _handle_connection_error(error, "render_viewport")

        assert result["status"] == "error"
        assert result["error_type"] == "connection_error"
        assert result["exception"] == "TimeoutError"
        assert "timed out" in result["message"]
        assert "render_viewport" in result["message"]
        assert result["recoverable"] is True

    def test_handle_connection_error_eof(self):
        """Test that EOFError produces a helpful error response."""
        from houdini_mcp.tools import _handle_connection_error

        error = EOFError("Connection closed")
        result = _handle_connection_error(error, "get_scene_info")

        assert result["status"] == "error"
        assert result["error_type"] == "connection_error"
        assert result["exception"] == "EOFError"
        assert "closed unexpectedly" in result["message"]
        assert result["recoverable"] is True

    def test_handle_connection_error_broken_pipe(self):
        """Test that BrokenPipeError produces a helpful error response."""
        from houdini_mcp.tools import _handle_connection_error

        error = BrokenPipeError("Broken pipe")
        result = _handle_connection_error(error, "create_node")

        assert result["status"] == "error"
        assert result["error_type"] == "connection_error"
        assert result["exception"] == "BrokenPipeError"
        assert "lost" in result["message"]
        assert result["recoverable"] is True

    def test_handle_connection_error_generic_os_error(self):
        """Test that generic OSError produces a helpful error response."""
        from houdini_mcp.tools import _handle_connection_error

        error = OSError("Network unreachable")
        result = _handle_connection_error(error, "set_parameter")

        assert result["status"] == "error"
        assert result["error_type"] == "connection_error"
        assert result["exception"] == "OSError"
        assert result["recoverable"] is True

    @patch("houdini_mcp.tools.scene.ensure_connected")
    def test_get_scene_info_handles_timeout(self, mock_ensure):
        """Test that get_scene_info handles TimeoutError gracefully."""
        from houdini_mcp.tools import get_scene_info

        mock_ensure.side_effect = TimeoutError("Request timed out")

        result = get_scene_info(host="localhost", port=18811)

        assert result["status"] == "error"
        assert result["error_type"] == "connection_error"
        assert "timed out" in result["message"]
        assert result["recoverable"] is True

    @patch("houdini_mcp.tools.nodes.ensure_connected")
    def test_create_node_handles_eof_error(self, mock_ensure):
        """Test that create_node handles EOFError gracefully."""
        from houdini_mcp.tools import create_node

        mock_ensure.side_effect = EOFError("Connection closed")

        result = create_node("geo", host="localhost", port=18811)

        assert result["status"] == "error"
        assert result["error_type"] == "connection_error"
        assert result["recoverable"] is True


class TestIsConnectionError:
    """Tests for the is_connection_error predicate."""

    @pytest.mark.parametrize(
        "exc",
        [
            EOFError(),
            BrokenPipeError(),
            ConnectionResetError(),
            ConnectionRefusedError(),
            TimeoutError(),
            socket.gaierror(),
            OSError(errno.ENETUNREACH, "x"),
            OSError(errno.EHOSTUNREACH, "x"),
        ],
    )
    def test_transport_failures_are_connection_errors(self, exc):
        from houdini_mcp.tools._common import is_connection_error

        assert is_connection_error(exc) is True

    @pytest.mark.parametrize(
        "exc",
        [
            FileNotFoundError(2, "x", "/nope"),
            PermissionError(13, "x"),
            IsADirectoryError(21, "x"),
            OSError("no errno"),
            ValueError("x"),
            KeyError("x"),
        ],
    )
    def test_local_errors_are_not_connection_errors(self, exc):
        from houdini_mcp.tools._common import is_connection_error

        assert is_connection_error(exc) is False


class TestHandleConnectionErrorsDecorator:
    """Tests for the @handle_connection_errors decorator."""

    def test_decorator_passes_through_success(self):
        """Test decorator passes through successful results."""
        from houdini_mcp.tools._common import handle_connection_errors

        @handle_connection_errors("test_operation")
        def successful_function():
            return {"status": "success", "data": "test"}

        result = successful_function()
        assert result["status"] == "success"
        assert result["data"] == "test"

    def test_decorator_handles_houdini_connection_error(self):
        """Test decorator handles HoudiniConnectionError."""
        from houdini_mcp.tools._common import HoudiniConnectionError, handle_connection_errors

        @handle_connection_errors("test_operation")
        def failing_function():
            raise HoudiniConnectionError("Connection failed")

        result = failing_function()
        assert result["status"] == "error"
        assert "Connection failed" in result["message"]

    def test_decorator_handles_connection_errors(self):
        """Test decorator handles CONNECTION_ERRORS (e.g., TimeoutError)."""
        from houdini_mcp.tools._common import handle_connection_errors

        @handle_connection_errors("test_operation")
        def timeout_function():
            raise TimeoutError("Operation timed out")

        with patch("houdini_mcp.tools._common.disconnect"):
            result = timeout_function()

        assert result["status"] == "error"
        assert result["error_type"] == "connection_error"
        assert result["recoverable"] is True
        assert "test_operation" in result["operation"]

    def test_decorator_handles_eof_error(self):
        """Test decorator handles EOFError (connection closed)."""
        from houdini_mcp.tools._common import handle_connection_errors

        @handle_connection_errors("test_operation")
        def eof_function():
            raise EOFError("Connection closed")

        with patch("houdini_mcp.tools._common.disconnect"):
            result = eof_function()

        assert result["status"] == "error"
        assert result["error_type"] == "connection_error"
        assert result["recoverable"] is True

    def test_decorator_local_os_error_is_not_connection_loss(self):
        """A local FileNotFoundError must not disconnect a healthy link."""
        from houdini_mcp.tools._common import handle_connection_errors

        @handle_connection_errors("test_operation")
        def local_failure():
            raise FileNotFoundError("/nope/out.png")

        with patch("houdini_mcp.tools._common.disconnect") as mock_disconnect:
            result = local_failure()

        assert result["status"] == "error"
        assert result.get("error_type") != "connection_error"
        mock_disconnect.assert_not_called()

    def test_decorator_network_errno_os_error_is_connection_loss(self):
        """An OSError with a network errno is still treated as connection loss."""
        from houdini_mcp.tools._common import handle_connection_errors

        @handle_connection_errors("test_operation")
        def network_failure():
            raise OSError(errno.ENETUNREACH, "Network unreachable")

        with patch("houdini_mcp.tools._common.disconnect") as mock_disconnect:
            result = network_failure()

        assert result["status"] == "error"
        assert result["error_type"] == "connection_error"
        mock_disconnect.assert_called_once()

    def test_decorator_handles_generic_exception(self):
        """Test decorator handles generic exceptions with traceback."""
        from houdini_mcp.tools._common import handle_connection_errors

        @handle_connection_errors("test_operation")
        def generic_error_function():
            raise ValueError("Something went wrong")

        result = generic_error_function()
        assert result["status"] == "error"
        assert "Something went wrong" in result["message"]
        assert "traceback" in result
        assert "ValueError" in result["traceback"]

    def test_decorator_preserves_function_metadata(self):
        """Test decorator preserves function name and docstring."""
        from houdini_mcp.tools._common import handle_connection_errors

        @handle_connection_errors("test_operation")
        def documented_function():
            """This is the docstring."""
            return {"status": "success"}

        assert documented_function.__name__ == "documented_function"
        assert documented_function.__doc__ == "This is the docstring."

    def test_decorator_passes_args_and_kwargs(self):
        """Test decorator passes arguments correctly."""
        from houdini_mcp.tools._common import handle_connection_errors

        @handle_connection_errors("test_operation")
        def function_with_args(a, b, c=10):
            return {"status": "success", "result": a + b + c}

        result = function_with_args(1, 2, c=5)
        assert result["status"] == "success"
        assert result["result"] == 8

    def test_decorator_uses_operation_name_in_logs(self):
        """Test decorator uses operation name in error handling."""
        from houdini_mcp.tools._common import handle_connection_errors

        @handle_connection_errors("custom_operation_name")
        def broken_pipe_function():
            raise BrokenPipeError("Pipe broken")

        with patch("houdini_mcp.tools._common.disconnect"):
            result = broken_pipe_function()

        assert result["operation"] == "custom_operation_name"
