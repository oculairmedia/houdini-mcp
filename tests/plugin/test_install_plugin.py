"""Checkout-pinned plugin install (houdini-mcp-ueu)."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from houdini_mcp import install_plugin

ROOT = Path(__file__).resolve().parents[2] / "houdini_plugin"


def test_descriptor_uses_absolute_checkout_paths_without_expansion(tmp_path):
    report = install_plugin.install(tmp_path)
    data = json.loads(Path(report["package_file"]).read_text(encoding="utf-8"))
    hpath = Path(data["hpath"])
    pythonpath = Path(data["env"][0]["PYTHONPATH"]["value"])
    assert "$" not in json.dumps(data)
    assert hpath.is_absolute() and hpath == ROOT.resolve()
    assert (hpath / "toolbar" / "houdini_mcp.shelf").is_file()
    assert (pythonpath / "houdini_mcp_plugin" / "__init__.py").is_file()
    assert report["warnings"] == []


def test_installed_path_imports_the_checkout_plugin(tmp_path):
    """The descriptor's PYTHONPATH alone must make the plugin importable."""
    report = install_plugin.install(tmp_path)
    data = json.loads(Path(report["package_file"]).read_text(encoding="utf-8"))
    path = data["env"][0]["PYTHONPATH"]["value"]
    code = "import houdini_mcp_plugin, sys; print(houdini_mcp_plugin.__file__)"
    out = subprocess.run(
        [sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {path!r}); {code}"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert Path(out.strip()).resolve().is_relative_to(ROOT.resolve())


def test_warns_about_stale_copied_plugin(tmp_path):
    (tmp_path / "packages" / "houdini_mcp").mkdir(parents=True)
    report = install_plugin.install(tmp_path)
    assert "no longer used" in report["warnings"][0]


@pytest.mark.parametrize(
    "system,expected",
    [
        ("Windows", "Documents/houdini20.5"),
        ("Darwin", "Library/Preferences/houdini/20.5"),
        ("Linux", "houdini20.5"),
    ],
)
def test_default_prefs(tmp_path, system, expected):
    assert install_plugin.default_prefs("20.5", system, tmp_path) == tmp_path / expected
    override = str(tmp_path / "prefs__HVER__")
    assert (
        install_plugin.default_prefs("20.5", system, tmp_path, override) == tmp_path / "prefs20.5"
    )


def test_cli_honors_houdini_pref_dir(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("HOUDINI_USER_PREF_DIR", str(tmp_path / "prefs__HVER__"))
    assert install_plugin.main(["--houdini-version", "21.0"]) == 0
    assert (tmp_path / "prefs21.0" / "packages" / "houdini_mcp.json").is_file()
    capsys.readouterr()


def test_cli_reports_written_file_and_failure(tmp_path, capsys):
    (tmp_path / "packages" / "houdini_mcp").mkdir(parents=True)
    assert install_plugin.main(["--prefs", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "restart Houdini" in out and "Warning: Old copied plugin" in out
    blocker = tmp_path / "file"
    blocker.write_text("x")
    assert install_plugin.main(["--prefs", str(blocker)]) == 1
    assert "Install failed" in capsys.readouterr().err


def test_requires_source_checkout(tmp_path, monkeypatch):
    monkeypatch.setattr(install_plugin, "__file__", str(tmp_path / "pkg" / "install_plugin.py"))
    with pytest.raises(FileNotFoundError, match="source clone"):
        install_plugin.plugin_root()
