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


def test_windows_honors_explicit_home(tmp_path):
    """Review: Houdini uses $HOME/houdiniX.Y on Windows when HOME is set."""
    prefs = install_plugin.default_prefs("20.5", "Windows", tmp_path, env_home="D:/studio/alice")
    assert prefs == Path("D:/studio/alice") / "houdini20.5"


def test_macos_prefers_existing_home_folder(tmp_path):
    """Review: an existing ~/houdiniX.Y wins over Library/Preferences on macOS."""
    (tmp_path / "houdini20.5").mkdir()
    assert install_plugin.default_prefs("20.5", "Darwin", tmp_path) == tmp_path / "houdini20.5"


def test_rejects_checkout_path_houdini_would_expand(tmp_path):
    root = tmp_path / "$HOME" / "houdini_plugin"
    with pytest.raises(ValueError, match="contains '\\$'"):
        install_plugin.install(tmp_path / "prefs", root=root)
    assert not (tmp_path / "prefs" / "packages" / "houdini_mcp.json").exists()


def test_refuses_to_replace_different_registration_without_force(tmp_path):
    target = tmp_path / "packages" / "houdini_mcp.json"
    target.parent.mkdir(parents=True)
    target.write_text("{not json", encoding="utf-8")
    with pytest.raises(FileExistsError, match="--force"):
        install_plugin.install(tmp_path)
    target.write_text('{"hpath": "C:/other/checkout"}', encoding="utf-8")
    with pytest.raises(FileExistsError, match="--force"):
        install_plugin.install(tmp_path)
    assert "other/checkout" in target.read_text(encoding="utf-8")
    install_plugin.install(tmp_path, force=True)
    assert json.loads(target.read_text(encoding="utf-8"))["hpath"] == ROOT.resolve().as_posix()
    # Reinstalling the same checkout is idempotent and needs no --force.
    install_plugin.install(tmp_path)


def test_failed_write_keeps_previous_descriptor(tmp_path, monkeypatch):
    install_plugin.install(tmp_path)
    target = tmp_path / "packages" / "houdini_mcp.json"
    before = target.read_text(encoding="utf-8")

    def fail(*_args):
        raise OSError("disk full")

    monkeypatch.setattr(install_plugin.os, "replace", fail)
    with pytest.raises(OSError):
        install_plugin.install(tmp_path, force=True)
    assert target.read_text(encoding="utf-8") == before
    assert not list(target.parent.glob(".houdini_mcp.json.*.tmp"))


def test_overlapping_installs_use_separate_temp_files(tmp_path, monkeypatch):
    """Review: a second run must not reuse or delete the first run's temp file."""
    seen = []
    real_replace = install_plugin.os.replace

    def record(src, dst):
        seen.append(Path(src).name)
        if len(seen) == 1:
            # Start an overlapping install before the first one swaps in.
            install_plugin.install(tmp_path, force=True)
        real_replace(src, dst)

    monkeypatch.setattr(install_plugin.os, "replace", record)
    install_plugin.install(tmp_path, force=True)
    assert len(seen) == 2 and seen[0] != seen[1]
    target = tmp_path / "packages" / "houdini_mcp.json"
    assert json.loads(target.read_text(encoding="utf-8"))["hpath"] == ROOT.resolve().as_posix()
    assert not list(target.parent.glob(".houdini_mcp.json.*.tmp"))


def test_cli_force_flag(tmp_path, capsys):
    target = tmp_path / "packages" / "houdini_mcp.json"
    target.parent.mkdir(parents=True)
    target.write_text("{}", encoding="utf-8")
    assert install_plugin.main(["--prefs", str(tmp_path)]) == 1
    assert "--force" in capsys.readouterr().err
    assert install_plugin.main(["--prefs", str(tmp_path), "--force"]) == 0
