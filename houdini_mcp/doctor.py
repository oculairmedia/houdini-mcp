"""Offline installation diagnostics. Only --geometry connects to Houdini."""

import argparse
import json
import os
import platform
import sqlite3
from contextlib import closing
from importlib import metadata
from pathlib import Path

from .local_help import INDEX

DEPENDENCIES = (
    "houdini-mcp",
    "rpyc",
    "fastmcp",
    "python-dotenv",
    "requests",
    "beautifulsoup4",
    "httpx",
    "starlette",
)


def diagnose(*, index: Path = INDEX, expected_version: str | None = None) -> dict:
    """Inspect metadata and the existing index without importing optional packages."""
    versions = {}
    for name in DEPENDENCIES:
        try:
            versions[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            versions[name] = None
    try:
        port = int(os.environ.get("HOUDINI_PORT", "18811"))
        valid_port = 1 <= port <= 65535
    except ValueError:
        valid_port = False
    provenance = {"status": "missing", "version_match": None}
    if index.exists():
        try:
            with closing(sqlite3.connect(index.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                rows = db.execute("SELECT version FROM installation").fetchall()
                count = db.execute("SELECT count(*) FROM docs").fetchone()[0]
            if len(rows) != 1 or not isinstance(rows[0][0], str) or not rows[0][0] or count < 1:
                raise ValueError("Invalid index")
            match = rows[0][0] == expected_version if expected_version else None
            provenance = {
                "status": "stale" if match is False else "ok",
                "version": rows[0][0],
                "documents": count,
                "version_match": match,
            }
        except (sqlite3.Error, OSError, ValueError):
            provenance = {"status": "invalid", "version_match": None}
    missing = [name for name, version in versions.items() if version is None]
    return {
        "python": platform.python_version(),
        "versions": versions,
        "missing_dependencies": missing,
        "config": {
            "host_source": "environment" if "HOUDINI_HOST" in os.environ else "default",
            "host_nonempty": bool(os.environ.get("HOUDINI_HOST", "localhost").strip()),
            "port_valid": valid_port,
        },
        "index": provenance,
        "connectivity": "not checked (offline only)",
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--geometry",
        action="store_true",
        help="Verify native winding and Y-up on the configured live Houdini",
    )
    parser.add_argument("--index", type=Path, default=INDEX)
    parser.add_argument("--expected-version", help="Expected Houdini version, e.g. 20.5.654")
    args = parser.parse_args(argv)
    report = diagnose(index=args.index, expected_version=args.expected_version)
    failed = False
    if args.geometry:
        from .geometry_health import validate

        try:
            calibration = validate(
                [], os.getenv("HOUDINI_HOST", "localhost"), int(os.getenv("HOUDINI_PORT", "18811"))
            )["calibration"]
            report["geometry"] = calibration
            report["connectivity"] = "connected for geometry calibration"
            failed = not calibration["verified"] or calibration["up"] != "Y"
        except Exception as exc:
            report["geometry"] = {"status": "unknown", "reason": str(exc)[:200]}
            report["connectivity"] = "geometry calibration unavailable"
            failed = True
    print(json.dumps(report, indent=2))
    return int(
        failed
        or bool(report["missing_dependencies"])
        or report["index"]["status"] != "ok"
        or not report["config"]["port_valid"]
        or not report["config"]["host_nonempty"]
    )


if __name__ == "__main__":
    raise SystemExit(main())
