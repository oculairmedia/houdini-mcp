"""Architecture guards for the transport- and Houdini-independent core."""

from __future__ import annotations

import ast
from pathlib import Path

CORE = Path(__file__).resolve().parents[1] / "houdini_mcp" / "core"
FORBIDDEN_IMPORT_ROOTS = {"fastmcp", "hou", "rpyc", "starlette"}
FORBIDDEN_PACKAGE_PREFIXES = ("houdini_mcp.connection", "houdini_mcp.server", "houdini_mcp.tools")


def _imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                if node.module and node.module.split(".", 1)[0] in {
                    "connection",
                    "server",
                    "tools",
                }:
                    names.append(f"houdini_mcp.{node.module}")
            elif node.module:
                names.append(node.module)
    return names


def test_core_has_no_transport_or_houdini_dependencies():
    violations: list[str] = []
    for path in sorted(CORE.glob("*.py")):
        for name in _imports(path):
            root = name.split(".", 1)[0]
            if root in FORBIDDEN_IMPORT_ROOTS or name.startswith(FORBIDDEN_PACKAGE_PREFIXES):
                violations.append(f"{path.relative_to(CORE.parent)} imports {name}")
    assert violations == []


def test_adapters_do_not_depend_on_mcp_or_tool_modules():
    adapters = CORE.parent / "adapters"
    forbidden_roots = {"fastmcp", "starlette"}
    violations: list[str] = []
    for path in sorted(adapters.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level and node.module and node.module.startswith(("tools", "server")):
                    names = [f"houdini_mcp.{node.module}"]
                elif node.level:
                    names = []
                else:
                    names = [node.module or ""]
            else:
                continue
            for name in names:
                if name.split(".", 1)[0] in forbidden_roots or name.startswith(
                    ("houdini_mcp.server", "houdini_mcp.tools")
                ):
                    violations.append(f"{path.relative_to(adapters.parent)} imports {name}")
    assert violations == []


def test_core_modules_are_importable_without_tools_package():
    import houdini_mcp.core.code_policy as code_policy
    import houdini_mcp.core.responses as responses
    import houdini_mcp.core.scene_diff as scene_diff
    import houdini_mcp.core.validation as validation

    assert code_policy._detect_dangerous_code("hou.exit()")
    assert responses.paginate_list([1, 2], limit=1)["has_more"] is True
    assert scene_diff._get_scene_diff([], [{"path": "/obj/a"}])["added"] == ["/obj/a"]

    def tool(value: float) -> None:
        del value

    assert validation.non_finite_argument(tool, (float("nan"),), {}) == "value"
