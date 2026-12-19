"""Register the Houdini plugin from this checkout with absolute paths.

The copied-folder install depends on ``$HOUDINI_PACKAGE_PATH`` expanding inside
package env values and leaves a second copy that drifts from the repository.
This writes one package descriptor whose paths point at the checkout, so a
``git pull`` is the update and nothing relies on variable expansion.

    python -m houdini_mcp.install_plugin --houdini-version 20.5
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import sys
from pathlib import Path

PACKAGE_FILE = "houdini_mcp.json"


def plugin_root() -> Path:
    root = Path(__file__).resolve().parents[1] / "houdini_plugin"
    if not (root / "python" / "houdini_mcp_plugin" / "__init__.py").is_file():
        raise FileNotFoundError(
            f"No houdini_plugin checkout at {root}; run from a source clone of houdini-mcp"
        )
    return root


def default_prefs(
    version: str,
    system: str | None = None,
    home: Path | None = None,
    override: str | None = None,
) -> Path:
    """Houdini's own preference folder; ``override`` mirrors HOUDINI_USER_PREF_DIR."""
    if override:
        return Path(override.replace("__HVER__", version))
    home = home or Path.home()
    system = system or platform.system()
    if system == "Windows":
        return home / "Documents" / f"houdini{version}"
    if system == "Darwin":
        return home / "Library" / "Preferences" / "houdini" / version
    return home / f"houdini{version}"


def descriptor(root: Path) -> dict:
    # Forward slashes are valid on Windows and avoid JSON escape mistakes.
    base = root.resolve().as_posix()
    return {
        "env": [{"PYTHONPATH": {"value": f"{base}/python", "method": "prepend"}}],
        "hpath": base,
        "show": True,
    }


def install(prefs: Path, root: Path | None = None) -> dict:
    root = root or plugin_root()
    packages = prefs / "packages"
    packages.mkdir(parents=True, exist_ok=True)
    target = packages / PACKAGE_FILE
    target.write_text(json.dumps(descriptor(root), indent=4) + "\n", encoding="utf-8")
    report = {"package_file": str(target), "plugin_root": str(root.resolve()), "warnings": []}
    stale = packages / "houdini_mcp"
    if stale.is_dir():
        report["warnings"].append(
            f"Old copied plugin at {stale} is no longer used; delete it to avoid confusion"
        )
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--houdini-version", default="20.5", help="e.g. 20.5 (default)")
    parser.add_argument("--prefs", type=Path, help="Houdini user preference folder")
    args = parser.parse_args(argv)
    try:
        # Houdini's own variable; the installer honors it, the server never reads it.
        houdini_prefs = os.environ.get("HOUDINI_USER_PREF_DIR")
        report = install(args.prefs or default_prefs(args.houdini_version, override=houdini_prefs))
    except (OSError, FileNotFoundError) as exc:
        print(f"Install failed: {exc}", file=sys.stderr)
        return 1
    print(f"Wrote {report['package_file']}")
    print(f"Plugin loads from {report['plugin_root']}; restart Houdini to apply.")
    for warning in report["warnings"]:
        print(f"Warning: {warning}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
