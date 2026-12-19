"""Tests for the Houdini package descriptor, mirroring the documented install.

The README copies ``houdini_plugin`` to ``<prefs>/packages/houdini_mcp`` and
the descriptor to ``<prefs>/packages/``. Houdini expands
``$HOUDINI_PACKAGE_PATH`` to the folder containing the .json, so the
descriptor must resolve paths relative to that layout.
"""

import json
import re
import shutil
from pathlib import Path

import pytest

PLUGIN_SRC = Path(__file__).resolve().parents[2] / "houdini_plugin"
_VAR = re.compile(r"\$(?:\{(\w+)\}|(\w+))")


def _expand(value: str, env: dict[str, str]) -> str:
    return _VAR.sub(lambda m: env.get(m.group(1) or m.group(2), ""), value)


@pytest.fixture
def installed(tmp_path):
    """Install per the README; return (packages_dir, descriptor, resolved env)."""
    packages = tmp_path / "packages"
    packages.mkdir()
    shutil.copy(PLUGIN_SRC / "houdini_mcp.json", packages / "houdini_mcp.json")
    shutil.copytree(
        PLUGIN_SRC,
        packages / "houdini_mcp",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    descriptor = json.loads((packages / "houdini_mcp.json").read_text())

    env = {"HOUDINI_PACKAGE_PATH": str(packages)}
    for entry in descriptor["env"]:
        for name, spec in entry.items():
            raw = spec["value"] if isinstance(spec, dict) else spec
            env[name] = _expand(raw, env)
    hpath = Path(_expand(descriptor["hpath"], env))
    return packages, descriptor, env, hpath


def test_descriptor_is_valid_json_with_required_keys():
    data = json.loads((PLUGIN_SRC / "houdini_mcp.json").read_text())
    assert {"env", "hpath", "show"} <= set(data)


def test_hpath_is_installed_plugin_folder(installed):
    packages, _, _, hpath = installed
    assert hpath.is_dir()
    assert hpath.name == "houdini_mcp"
    assert hpath.parent == packages


def test_hpath_contains_shelf_file(installed):
    *_, hpath = installed
    shelf = PLUGIN_SRC / "toolbar" / "houdini_mcp.shelf"
    assert shelf.is_file()
    assert (hpath / "toolbar" / shelf.name).is_file()


def test_pythonpath_entry_finds_plugin_package(installed):
    _, descriptor, env, _ = installed
    spec = next(e["PYTHONPATH"] for e in descriptor["env"] if "PYTHONPATH" in e)
    entry = Path(env["PYTHONPATH"])
    assert spec["method"] == "prepend"
    assert entry.is_dir()
    assert (entry / "houdini_mcp_plugin" / "__init__.py").is_file()


def test_start_remote_warns_before_known_windows_crash():
    """houdini-mcp-f5p: never start the plugin listener without a warning."""
    import ast
    import re

    shelf = (PLUGIN_SRC / "toolbar" / "houdini_mcp.shelf").read_text(encoding="utf-8")
    tool = shelf[shelf.index('<tool name="hrpyc_start"') :]
    script = re.search(r"<!\[CDATA\[\nimport hou(.*?)\]\]></script>", tool, re.S).group(1)
    ast.parse("import hou" + script)
    # The warning text spans adjacent string literals in the shelf script.
    assert script.index("has crashed Houdini") < script.index(
        "status = start_hrpyc_server(port=port)"
    )
    assert "default_choice=1" in script and "hrpyc.start_server" in script
    assert "bypasses this plugin's loopback" in script and "Safer" not in script
