"""Guard parity between environment variables read by the server and the docs.

Every variable read via ``os.getenv`` / ``os.environ`` in ``houdini_mcp`` must be
listed in the README Configuration table and in ``.env.example``, and every
variable ``compose.yaml`` sets must be one the server actually reads.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Variables owned by Houdini itself, read only by the one-shot plugin installer.
# They are not server configuration, so they stay out of the server docs table.
HOUDINI_OWNED = {"HOUDINI_USER_PREF_DIR", "HOME"}

_READ_RE = re.compile(
    r"""os\.(?:getenv\(|environ\.get\(|environ\[)\s*["']([A-Za-z_][A-Za-z0-9_]*)["']"""
)


def collect_code_vars(package_dir: Path | None = None) -> set[str]:
    package_dir = package_dir or ROOT / "houdini_mcp"
    names: set[str] = set()
    for path in package_dir.rglob("*.py"):
        names.update(_READ_RE.findall(path.read_text(encoding="utf-8")))
    return names - HOUDINI_OWNED


def readme_table_vars(text: str) -> set[str]:
    return set(re.findall(r"^\|\s*`([A-Za-z_][A-Za-z0-9_]*)`\s*\|", text, re.MULTILINE))


def env_example_vars(text: str) -> set[str]:
    return set(re.findall(r"^\s*(?:#\s*)?([A-Z][A-Z0-9_]*)=", text, re.MULTILINE))


def compose_env_vars(text: str) -> set[str]:
    return set(re.findall(r"^\s*-\s*([A-Z][A-Z0-9_]*)=", text, re.MULTILINE))


def _undocumented(code: set[str], documented: set[str]) -> list[str]:
    return sorted(code - documented)


def test_code_vars_found():
    # Sanity: the scan must actually find the known variables.
    assert {"HOUDINI_HOST", "MCP_PORT", "HOUDINI_MCP_ALLOW_BYPASS"} <= collect_code_vars()


def test_readme_documents_every_variable():
    documented = readme_table_vars((ROOT / "README.md").read_text(encoding="utf-8"))
    missing = _undocumented(collect_code_vars(), documented)
    assert not missing, f"Missing from README Configuration table: {missing}"


def test_env_example_lists_every_variable():
    documented = env_example_vars((ROOT / ".env.example").read_text(encoding="utf-8"))
    missing = _undocumented(collect_code_vars(), documented)
    assert not missing, f"Missing from .env.example: {missing}"


def test_compose_sets_only_variables_the_server_reads():
    compose = compose_env_vars((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    assert compose, "no environment entries parsed from compose.yaml"
    stale = sorted(compose - collect_code_vars())
    assert not stale, f"compose.yaml sets variables the server never reads: {stale}"


def test_compose_forwards_every_summarization_variable():
    # A .env file only feeds ${VAR} substitution, so each summarization setting
    # must be forwarded explicitly or changing it in .env has no effect.
    source = (ROOT / "houdini_mcp" / "tools" / "summarization.py").read_text(encoding="utf-8")
    summarization = set(_READ_RE.findall(source))
    assert summarization, "no environment reads found in summarization.py"
    compose = compose_env_vars((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    missing = sorted(summarization - compose)
    assert not missing, f"compose.yaml does not forward summarization variables: {missing}"


def test_scan_detects_new_undocumented_variable(tmp_path):
    # Proves the guard bites: a fresh os.getenv is collected and flagged.
    (tmp_path / "mod.py").write_text(
        'import os\nx = os.getenv("HOUDINI_MCP_FAKE")\n'
        'y = os.environ.get("HOUDINI_MCP_FAKE2", "")\n'
        'z = os.environ["HOUDINI_MCP_FAKE3"]\n'
    )
    found = collect_code_vars(tmp_path)
    assert found == {"HOUDINI_MCP_FAKE", "HOUDINI_MCP_FAKE2", "HOUDINI_MCP_FAKE3"}
    readme = readme_table_vars((ROOT / "README.md").read_text(encoding="utf-8"))
    env = env_example_vars((ROOT / ".env.example").read_text(encoding="utf-8"))
    assert _undocumented(found, readme) == sorted(found)
    assert _undocumented(found, env) == sorted(found)
