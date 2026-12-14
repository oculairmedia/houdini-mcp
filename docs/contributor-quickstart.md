# Contributor quickstart

This Linux walkthrough starts with offline help, not a running Houdini session. See [CONTRIBUTING.md](../CONTRIBUTING.md) for the full contribution and review process. Python 3.11+ and Git are prerequisites; Houdini is needed only for live integration. From the repository root, with development dependencies already available:

```bash
python3 -m pytest tests/test_local_help.py -q -p no:cacheprovider
python3 -m houdini_mcp.local_help --help
```

If dependencies are missing, create a virtual environment (`python3 -m venv .venv`, then `source .venv/bin/activate`) and install `pip install -e '.[dev]'` when package access is available. Installation is not an offline guarantee. Read the focused test, make a small change, rerun it, and include reproduction steps and test results in your PR. Do not assume the example scripts are offline: they require running services and modify a scene.

## Three first-issue proposals

These are scoped proposals, not claims that issues already exist:

1. **Pagination boundaries:** add parameterized tests for exact 3000-character pages and final offsets in `tests/test_local_help.py`. Acceptance: assert returned text and `next_offset`, including the exact boundary, without Houdini.
2. **Search validation:** test whitespace-only and over-256-character queries and negative offsets. Acceptance: each returns an error against a temporary valid index; existing tests still pass.
3. **Runtime lookup errors:** add mocked `describe`/`lookup` tests for unknown category and unknown node type. Acceptance: assert error payloads and offline result preservation without connecting to RPC.

## Reproducible creative workflows

### Research a procedural shape offline

Create three tiny help archives and query a disposable index. This fixture is synthetic, not SideFX documentation; SQLite must support FTS5. It writes only inside a temporary directory and cleans it up.

```bash
python3 - <<'PY'
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile
from houdini_mcp.local_help import build, search

with TemporaryDirectory() as d:
    root = Path(d)
    for group in ('nodes', 'hom', 'vex'):
        with ZipFile(root / (group + '.zip'), 'w') as archive:
            archive.writestr('sop/box.txt', 'Box procedural shape')
    index = root / 'help.sqlite'
    print('documents:', build(root, 'fixture', index))
    print('search:', search('box', index=index))
    print('page:', search('nodes/sop/box', index=index))
PY
```

Expected: three documents, search results and a page tagged `fixture`. Cost: local disk and indexing time scale with archive size; search returns at most five results, exact paths return pages of up to 3000 characters. For real local help, `python3 -m houdini_mcp.local_help --build HELP_DIR --version VERSION` expects `nodes.zip`, `hom.zip`, and `vex.zip`, and writes the default cache under `~/.cache/houdini-mcp/`. Match the version label to the installed archives; do not treat the label as automatic compatibility detection.

### Plan a scene, then gate execution

Use the offline lookup to plan a sphere -> transform -> color network, recording node paths, parameters and intended visual result. For a live implementation, the corresponding examples are `examples/build_from_scratch.py` and `examples/parameter_workflow.py`; read them first. They require Houdini, an RPC listener and an MCP server, and create or change scene content. Cooking and geometry size can consume significant time and memory; start small and save a separate scene. Node names and parameters may vary by Houdini version: inspect the actual schema and errors before applying changes. `direct.lookup` can compare indexed and runtime versions when given a live `hou` proxy, but a match does not prove a network will work.

**Manual gate:** only with explicit permission, a trusted isolated listener and a disposable scene should someone run live examples. Verify the resulting network, cook errors, geometry and visual appearance in Houdini; offline tests do not validate those outcomes. Classic RPC exposes powerful remote execution, so never expose it to an untrusted network. No live execution is required for the offline proposals above.
