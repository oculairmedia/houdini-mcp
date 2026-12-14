# Offline Doctor (Linux)

Run from the same Python environment used to start the MCP server:

```sh
python -m houdini_mcp.doctor
python -m houdini_mcp.doctor --expected-version 20.5.654
python -m houdini_mcp.doctor --index /path/to/help.sqlite
```

The command uses only the Python standard library. It never imports the MCP
server, loads dotenv files, imports hou/rpyc, opens sockets, or writes an index.
JSON reports Python and installed distribution versions, missing dependencies,
configuration validity, and index provenance. Exit status is 1 for a missing
package, invalid configuration, or missing/invalid/stale index; otherwise 0.
Host/port values, environment dumps and exception messages are not printed.
The index version is the build-time installation label, not independently
verified provenance. Without --expected-version, version_match is null: an
existing index is not proof that it matches a running Houdini installation.
Installed versions are reported, not dependency-range compatibility verified.

HOUDINI_HOST defaults to localhost and HOUDINI_PORT to 18811, matching server.py.
Only the process environment is inspected; ensure any server dotenv settings are
exported before running doctor. Direct sessions instead use explicit arguments.

For a missing index, build from local installation archives:

```sh
python -m houdini_mcp.local_help --build /opt/hfs20.5/houdini/help --version 20.5.654
```

Rebuild a stale index with the intended installation version. An invalid index
requires rebuilding too. Missing packages require using the project's installed
runtime environment. Doctor does not install or repair anything.

## Direct And MCP Usage

Offline direct lookup needs no connection:

```python
from houdini_mcp.direct import lookup
result = lookup("nodes/sop/box")
```

Optional live inspection is a separate, explicitly trusted operation, not part
of doctor:

```python
from houdini_mcp.direct import lookup, session
with session("localhost", 18811) as hou:
    result = lookup("nodes/sop/box", hou=hou)
```

For MCP, start the installed server with `houdini-mcp` and ask the client to call
`search_houdini_docs` with `query="nodes/sop/box"` and `live=false` to read
the server's offline index. The separate `get_houdini_help` tool fetches
SideFX web documentation (network required); doctor does not invoke it.
Classic RPC must remain restricted to trusted access. Doctor's offline success
says nothing about RPC reachability, authorization, or Houdini licensing.

Tests use temporary SQLite fixtures and a forbidden socket stub only; no live
Houdini or network connectivity test is performed.
