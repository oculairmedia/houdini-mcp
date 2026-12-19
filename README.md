# Houdini MCP Server

Inspect scenes, edit procedural networks and search local SideFX documentation from an MCP client. Core tools use Houdini's built-in `hrpyc` listener. No plugin is required.

## Quick start

1. From this checkout, install with Python 3.11 or newer: `python -m pip install .`.
2. Run `python -m houdini_mcp` and connect your Streamable HTTP client to `http://127.0.0.1:3055/mcp`. The [offline help index](#offline-help-and-direct-python-access) works without a running Houdini session.
3. For scene access, run `import hrpyc; hrpyc.start_server(port=18811)` in Houdini's Python Shell if the listener isn't already running. Keep RPC on a trusted private connection: it permits Python execution.
4. Call `search_tools` with `{"query":"get scene info"}`, then `call_tool` with `{"name":"get_scene_info","arguments":{}}`. Verify the scene before making edits. `/health` checks the server, not the Houdini connection.

Upgrading to FastMCP 4.2.9 and MCP SDK 2.3.0? Replace SSE with Streamable HTTP or stdio, remove `HOUDINI_BACKEND=legacy`, and reconnect clients to refresh tool schemas. Use `MCP_TOOL_PROFILE=full` for clients that require per-tool approvals.

In a local `o200k_base` measurement, compact discovery reduced initial schema tokens from 8,793 to 468. This excludes subsequent searches and results.

## Architecture

```
+-----------------+      MCP (HTTP)       +------------------+      hrpyc:18811      +-------------+
|  Claude/Cursor  | <------------------> |   MCP Server     | <------------------> |   Houdini   |
|  Letta Agents   |                      |  (Python/FastMCP)|                      |   Session   |
+-----------------+                      +------------------+                      +-------------+
```

## Architecture Decisions

Architecture Decision Records (ADRs) live in [`docs/adr/`](docs/adr/):

- [ADR 0001: Language and Process Boundaries](docs/adr/0001-language-and-process-boundaries.md)
  — why the server stays Python for `hou` semantics and the FastMCP gateway, the
  module boundaries and allowed dependency direction, and the measured thresholds
  that would justify a future non-Python sidecar.

## Features

- **Compact discovery** - Three default entry points for 45 core tools, with optional [resources and tasks](#mcp-resources-and-tasks)
- **Full hou module access** - Execute any Houdini Python code remotely
- **Scene management** - Create, load, save scenes
- **Node operations** - Create, delete, modify nodes and parameters
- **Rendering** - Viewport renders, quad views, Karma GPU/CPU support
- **Pane screenshots** - Capture NetworkEditor, SceneViewer, and other panes
- **Scene serialization** - Diff scene states before/after operations
- **Connection management** - Auto-reconnect with exponential backoff + jitter
- **Error handling** - Consistent error responses with recovery hints
- **Response optimization** - Size limits, truncation, AI summarization
- **In-memory caching** - Node type cache with TTL for performance

## Prerequisites

1. **Houdini with RPC enabled** - Start Houdini's RPC server:
   - In Houdini: `Windows > Python Shell`, then run:
     ```python
     import hrpyc
     hrpyc.start_server(port=18811)
     ```
   - Or add to your `123.py` startup script for automatic startup

2. **Network access** - The MCP server must be able to reach Houdini's RPC port (default: 18811)

## Installation

For Codex Desktop on Windows, see the dedicated setup notes in
[`docs/codex-windows-setup.md`](docs/codex-windows-setup.md).

### Option 1: Houdini Plugin (stdio mode)

The Houdini plugin runs the MCP server directly inside Houdini, using stdio transport. This is the simplest setup with no network configuration required.

**Installation (recommended):** from a source clone, run

```bash
python -m houdini_mcp.install_plugin --houdini-version 20.5
```

This writes `houdini_mcp.json` to your Houdini `packages` folder with absolute
paths to this checkout's `houdini_plugin`. Nothing is copied, so `git pull`
updates the plugin and no `$HOUDINI_PACKAGE_PATH` expansion is needed. It
follows Houdini's preference rules (`HOUDINI_USER_PREF_DIR`, then `HOME` on
Windows, and an existing `~/houdiniX.Y` on macOS); pass `--prefs` to choose the
folder. An existing, different `houdini_mcp.json` is left untouched unless you
pass `--force`. Then install FastMCP (step 3
below) and restart Houdini.

**Manual installation (copied folder):**

1. Copy the `houdini_plugin` folder to your Houdini packages directory:
   ```bash
   # Windows
   copy houdini_plugin %USERPROFILE%\Documents\houdini20.5\packages\houdini_mcp
   
   # Linux/Mac
   cp -r houdini_plugin ~/houdini20.5/packages/houdini_mcp
   ```

2. Copy the package JSON:
   ```bash
   # Windows
   copy houdini_plugin\houdini_mcp.json %USERPROFILE%\Documents\houdini20.5\packages\
   
   # Linux/Mac
   cp houdini_plugin/houdini_mcp.json ~/houdini20.5/packages/
   ```

   The descriptor must sit next to the `houdini_mcp` folder (not inside it), because Houdini resolves `$HOUDINI_PACKAGE_PATH` to the folder containing the .json.
   On Windows, Houdini 20.5.278 was reported to leave `houdini_mcp_plugin`
   unimportable with this layout. If that happens, use the recommended
   installer. A copied folder also does not update when you pull the repo.

3. Install FastMCP in Houdini's Python:
   ```bash
   # Windows (from Houdini's Python)
   hython -m pip install fastmcp==4.2.9 mcp==2.3.0
   
   # Or from Houdini's Python Shell
   import subprocess
   subprocess.run(["pip", "install", "fastmcp==4.2.9", "mcp==2.3.0"], check=True)
   ```

4. Restart Houdini and find the "Houdini MCP" shelf

**Usage:**
- Click "Start MCP" on the shelf to start the server
- Configure your MCP client (Claude Desktop, Cursor, etc.) to use stdio transport
- Click "Stop MCP" to stop the server

**MCP Client Configuration (stdio mode):**
```json
{
  "mcpServers": {
    "houdini": {
      "command": "hython",
      "args": ["-c", "from houdini_mcp_plugin import start_server; start_server(use_thread=False)"]
    }
  }
}
```

### Option 2: Docker (Remote mode)

For production use or when Houdini runs on a different machine, use the Docker-based remote mode. This connects to Houdini via hrpyc/RPyC.

**Step 1: Start hrpyc in Houdini**

If you have the Houdini MCP plugin installed:
- Click **"Start Remote"** on the Houdini MCP shelf
- Use **"Remote Status"** / **"Remote Self-Test"** to confirm the actual bound
  endpoint, reachability, and firewall guidance
- By default the listener binds to `127.0.0.1` (loopback-only). To let a
  remote client (e.g. the Docker gateway on another host) connect, set
  `HOUDINI_RPC_BIND_HOST` **and** opt in with `HOUDINI_RPC_TRUSTED_NETWORK=1`
  or `HOUDINI_RPC_TOKEN`. See [docs/remote-listener.md](docs/remote-listener.md).

Or manually in Houdini's Python Shell (unchanged, still supported):
```python
import hrpyc
hrpyc.start_server(port=18811)
```

**Step 2: Run the Docker MCP server**

```bash
# Clone the repository
git clone https://github.com/oculairmedia/houdini-mcp.git
cd houdini-mcp

# Copy and configure environment
cp .env.example .env
# Edit .env with your Houdini host IP (from Step 1)

# Run with Docker Compose
docker compose up -d
```

**Step 3: Configure your MCP client**

```json
{
  "mcpServers": {
    "houdini": {
      "url": "http://localhost:3055/mcp"
    }
  }
}
```

**Benefits of Remote Mode:**
- Houdini can run on a different machine (e.g., render farm)
- MCP server runs in Docker for easy deployment
- Full tool set with advanced features
- Server-side processing capabilities

### Local Development

```bash
# Clone and install
git clone https://github.com/oculairmedia/houdini-mcp.git
cd houdini-mcp
pip install -r requirements.txt

# Run
HOUDINI_HOST=192.168.50.90 python -m houdini_mcp
```

## Offline help and direct Python access

Run as the same OS user as the MCP server. Build once per Houdini upgrade:
`python -m houdini_mcp.local_help --build "$HFS/houdini/help" --version 20.5.278`
(substitute the installed version). Alternatively, use an existing trusted classic
RPC listener from Python. Classic RPC grants code execution; keep it private.
This is a separate connection, not a sandbox or a transactional wrapper.

```python
from houdini_mcp.direct import describe, session, sync_help
from houdini_mcp.local_help import search

print(sync_help("localhost"))  # replace localhost with your Houdini host
with session("localhost") as hou:
    print(describe(hou, "Sop", "box"))
print(search("nodes/sop/box"))  # works after disconnect
```

SQLite FTS5 stores the latest index in `~/.cache/houdini-mcp/help.sqlite`.
Keep this cache private. Search with `python -m houdini_mcp.local_help 'vex noise'`
or MCP `search_houdini_docs`. Pass a result path back as the query to read it;
use `next_offset` as `offset` for subsequent chunks. For a node path like
`nodes/sop/box`, add `live=true` to include up to 24 installed parameter names and
compare versions. Python callers use `direct.lookup(query, hou=hou)`.
MCP defaults to a 350-character page preview and 2048-byte JSON budget. Use
`read=true` for longer pages and `budget_bytes` (512-8192) to adjust the budget.
Results contain raw SideFX
help markup, not rendered pages. Check the indexed version against the session.

## Optional companion

The core needs no plugin. For optional job tracking, install `pip install '.[companion]'`
and opt in with `HOUDINI_COMPANION_TOOLS=1` before starting MCP. The companion
does not autostart unless `HOUDINI_COMPANION_AUTOSTART=1` is explicitly set in Houdini.
The CLI and companion can execute unsandboxed Python with the artist's privileges;
MCP policy checks are not a CLI security boundary. See [workflow](docs/companion-workflow.md).

## Transaction coverage

Named undo groups cover `create_node`, `delete_node`, `set_parameter`,
`connect_nodes`, `disconnect_node_input`, `reorder_inputs`, `set_node_flags`,
`create_material`, `assign_material`, `layout_children`, `set_node_color`,
`set_node_position` and `create_network_box`. Undo requires both a matching
signature for the affected paths and the agent's group at the top of Houdini's undo stack.
Standard edits inspect the named nodes, not their entire descendant networks. This
does not detect unrecorded edits to unrelated nodes or descendants. If verification
fails after a tool returns success, inspect the scene before retrying: the edit may
already be present. New nodes use native placement, not a full network relayout.
The signature ignores position and color. Never retry an uncertain write blindly.

Outside this wrapper: `execute_code`, `load_scene`, `new_scene`, `save_scene`,
`create_render_node`, `set_render_settings`, `render_quad_view`, `render_viewport`,
`capture_multiple_panes` and `capture_pane_screenshot`. Do not assume these
operations or their filesystem effects can be undone through this API.

## MCP resources and tasks

Set `HOUDINI_ART_REVIEW` to a trusted read-only folder containing two matched
renders `view0.png`, `view1.png` and `brief.json` with `brief`, `criteria` and
an ordered `sha256` array of image digests. `houdini://project/art-direction`
exposes the brief. `review_build` returns the pair for an independent reviewer,
not an automatic approval. Use the same camera, lighting and frame for both.

Exact `search_houdini_docs` page results include a `uri`. Read it with
`client.read_resource(uri)` and follow `next_uri` for 1,500-character pages.
The server marks these pages private with a zero cache lifetime. A changed document invalidates
the handle even on same-version rebuilds; repeat the lookup to recover.
Handles identify content, not users or permissions. No scene access is needed.

With an index installed, this example reads a page without contacting Houdini:

```python
import asyncio
import json
from fastmcp import Client

async def read_box():
    async with Client("http://127.0.0.1:3055/mcp") as client:
        result = await client.call_tool("search_houdini_docs", {"query": "nodes/sop/box"})
        uri = json.loads(result.content[0].text)["uri"]
        page = json.loads((await client.read_resource(uri))[0].text)
        print(page["text"])

asyncio.run(read_box())
```

Use `client.listen(resource_subscriptions=["houdini://docs/index"])` as an
async context manager and refetch the index on notification or reconnect.
The server checks local index metadata once per second. Events can coalesce;
clients without subscriptions should poll the resource. This is not a scene watcher.

With `HOUDINI_COMPANION_TOOLS=1`, subscribe separately to `houdini://scene/changes`.
The gateway samples companion health once per second and notifies listeners when
the session, scene, event cursor or availability changes. Refetch the resource,
then call `companion_events` with your **previous** cursor. Refresh observations
on identity changes or gaps. `unavailable` means no current evidence. This is
not a complete edit history: only events the companion recorded are observable.

For read-only background checks install `pip install '.[tasks]'` and set
`MCP_INDEX_TASKS=1` in the server process. Clients with the extra installed:

```python
from fastmcp_tasks import call_tool_task

async def verify(client):
    task = await call_tool_task(client, "check_local_index")
    await task.wait(timeout=30)
    return await task.result()
```

Use `await task.cancel()` to request cancellation. The default worker is
process-local. With both options enabled, `await_companion_job` accepts the
`job_id`, `session_id` and `scene_id` of an existing render or other job.
It returns a compact receipt after completion or a 30-second polling budget.
If still running, observe the same ID again. Cancelling the observer never
cancels or restarts the original work; use `companion_cancel` explicitly.
The task queue is
process-local, not durable across restarts. Ordinary clients can call the tool
synchronously. This checks SQLite integrity only, not content or scene validity.
For the synthetic full vs search benchmark install `.[benchmark]` and run
`python scripts/benchmark_mcp_journey.py`. The benchmark searches a synthetic index,
reads a page and checks summarization status. One local run used 11,356 tokens in
three calls with `full` versus 1,599 in four calls with `search`. This counts
serialized schemas, requests and outputs, not model inference or protocol framing.

## Configuration

See the [offline doctor](docs/doctor.md), [contributor quickstart](docs/contributor-quickstart.md)
and [nightly property test replay guide](docs/property-testing.md).

Environment variables:

| Variable | Default | Description |
|----------|---------|-------------|
| `HOUDINI_HOST` | `localhost` | Houdini machine IP/hostname |
| `HOUDINI_PORT` | `18811` | hrpyc server port |
| `HOUDINI_ART_REVIEW` | unset | Trusted local folder for paired renders and the art direction brief |
| `HOUDINI_BACKEND` | `direct` | Full companion replacement is rejected until all routes are implemented |
| `HOUDINI_COMPANION_TOOLS` | `0` | Set to `1` to register separate companion tools |
| `HOUDINI_COMPANION_PID` | unset | Select the companion process explicitly |
| `HOUDINI_MCP_CHECKPOINT_DIR` | system temp / houdini-mcp-checkpoints | Checkpoint folder |
| `HOUDINI_MCP_TRANSACTION_AUDIT` | system temp / houdini-mcp-transactions.jsonl | Transaction audit file |
| `MCP_PORT` | `3055` | MCP server HTTP port |
| `MCP_INDEX_TASKS` | `0` | Set to `1` with the `tasks` extra to expose native offline index integrity checks |
| `MCP_TRANSPORT` | `http` | Streamable HTTP or stdio; SSE transport is removed |
| `MCP_TOOL_PROFILE` | `search` | Compact BM25 discovery or `full` for direct tools |
| `MCP_HOST` | unset (`127.0.0.1`) | Bind address for the HTTP server; Docker/Compose use `0.0.0.0` |
| `MCP_ALLOWED_HOSTS` | empty | Comma-separated extra Host/Origin names to accept (loopback and a non-wildcard `MCP_HOST` are always allowed) |
| `LOG_LEVEL` | `INFO` | Logging level |
| `HOUDINI_MCP_ALLOW_BYPASS` | `false` | Server-side half of the safety-rail bypass opt-in (`1`, `true`, `yes`, `on` enable); requests must also opt in |
| `HOUDINI_MCP_BACKUP_DIR` | empty (next to the scene) | Directory for scene backups; empty puts the backup beside the scene file |
| `CLAUDE_PROXY_URL` | `http://localhost:8082` | Claude proxy endpoint used for summarization |
| `SUMMARIZATION_MODEL` | `claude-3-5-haiku-latest` | Model used to summarize large results |
| `SUMMARIZATION_ENABLED` | `true` | Enable automatic summarization of large results |
| `AUTO_SUMMARIZE_THRESHOLD` | `5000` | Result size above which summarization triggers |
| `TARGET_SUMMARY_TOKENS` | `500` | Target length of generated summaries (tokens) |

Docker Compose forwards only the variables listed in compose.yaml; to enable HOUDINI_MCP_ALLOW_BYPASS or HOUDINI_MCP_BACKUP_DIR in a container, add them to its environment explicitly.

The Houdini plugin's `HOUDINI_RPC_*` settings are documented in [docs/remote-listener.md](docs/remote-listener.md).

## Tool discovery

Python 3.11+ is required with FastMCP 4.2.9 and MCP SDK 2.3.0. The default profile exposes
`search_tools`, `call_tool` and `search_houdini_docs`. Search returns up to
three Markdown matches. Call a match with `call_tool(name, arguments)`.
Discovery is not an access control: keep `full` for clients that must approve
each named tool separately. Read `houdini://docs/index` for offline help status.

## Tool Categories

Use `python -m houdini_mcp.doctor --geometry` to check the configured live
session with detached box and reverse SOP verbs. The expected signed volumes
are -8 and +8 for a two-unit cube; Y-up is checked separately.
`validate_geometry(node_paths=[...])` evaluates polygon shells on the Houdini
host. It reports shared-edge topology, not self-intersections or intent. Open
shells have unknown orientation. A negative total cannot prove every shell is
outward. Check individual shells before reversing anything; cavities may be intentional.

### Review exterior solids

For a closed part such as a sail stock, use the following checks together.
Replace the example paths with existing nodes. Keep the frame and geometry
unchanged while comparing results.

1. Call `validate_geometry(node_paths=["/obj/mill/stock"], require_outward=True)`.
   After successful calibration, negative signed volume means outward and positive
   means inward. The exterior check fails on inward shells. Treat `unknown` as
   inconclusive, not a pass. Do not use this requirement for intentional cavities.
2. If `parts["/obj/mill/stock"]["inspect_first_prim"]` contains `inward`, use its
   value as `shell_prim` in `render_face_diagnostic` on that same SOP. Revalidate
   after recooking; primitive numbers can change. Never flip a whole mixed node.
3. Compare `render_camera(camera_path="/obj/cam1", frame=16)` with the same call
   plus `backfacecull=False`. Camera capture defaults to culling on. Check the
   returned frame, camera path, resolution and culling setting before comparing
   PNGs. A solid-looking two-sided render does not establish correct winding.

`render_face_diagnostic(isolate_node="/obj/geo1/OUT", shell_prim=0, view="iso")`
returns a 512 px SOP-space preview followed by JSON. Omit `shell_prim` for the whole part, or pass
a shell's `first_prim` from the same cook. Teal faces the viewer, coral faces away.
Use `backfacecull=True` to omit back faces. This is a detached triangle preview,
not a material render or an inside/outside classification. Requires NumPy in Houdini.

Unlike `render_camera`, the diagnostic defaults to culling **off**. `facing_pct`
measures the percentage of visible surface pixels facing the viewer, not the
percentage of polygons. With culling on, any nonempty view scores 100% by
construction. An empty view returns `verdict="no_visible_pixels"` and a null
percentage. Neither result certifies a shell's orientation.

`hou` in `execute_code` is an RPyC proxy. A reported 5,878-primitive loop took
75 seconds. Prefer `pointFloatAttribValues("P")`, bulk attribute reads, or a VEX
cook over per-element RPC. The validator sends the analysis to Houdini instead.

The server is organized into 15 modular tool categories in `houdini_mcp/tools/`:

### Scene & Nodes (`scene.py`, `nodes.py`)
| Tool | Description |
|------|-------------|
| `get_scene_info` | Get current scene info (file, version, nodes) |
| `serialize_scene` | Serialize scene structure for diffs |
| `new_scene` | Create empty scene |
| `save_scene` | Save current scene |
| `load_scene` | Load a .hip file |
| `create_node` | Create a new node |
| `delete_node` | Delete a node by path |
| `get_node_info` | Get node details, parameters, connections, errors |
| `list_children` | List child nodes with connection details |
| `find_nodes` | Find nodes by name pattern or type |
| `list_node_types` | List available node types by category |

### Wiring & Layout (`wiring.py`, `layout.py`)
| Tool | Description |
|------|-------------|
| `connect_nodes` | Wire nodes together |
| `disconnect_node_input` | Break a connection |
| `reorder_inputs` | Reorder node inputs |
| `set_node_flags` | Set display/render/bypass flags |
| `layout_children` | Auto-layout child nodes |
| `set_node_position` | Set node position in network |
| `set_node_color` | Set node color |
| `create_network_box` | Create network box around nodes |

### Parameters (`parameters.py`)
| Tool | Description |
|------|-------------|
| `set_parameter` | Set a parameter value |
| `get_parameter_schema` | Get parameter metadata (types, ranges, menus) |

### Geometry & Materials (`geometry.py`, `materials.py`)
| Tool | Description |
|------|-------------|
| `get_geo_summary` | Get geometry statistics and metadata |
| `create_material` | Create a new material |
| `assign_material` | Assign material to geometry |
| `get_material_info` | Get material parameters and shaders |

### Rendering (`rendering.py`)
| Tool | Description |
|------|-------------|
| `render_camera` | Capture an existing OBJ camera at an exact frame (native PNG + provenance) |
| `render_viewport` | Render viewport with camera control |
| `render_quad_view` | Render Front/Left/Top/Perspective views |
| `list_render_nodes` | List all ROPs in /out |
| `get_render_settings` | Get ROP configuration |
| `set_render_settings` | Modify ROP settings |
| `create_render_node` | Create new ROP with settings |

### Pane Screenshots (`pane_screenshot.py`)
| Tool | Description |
|------|-------------|
| `capture_pane_screenshot` | Capture any Houdini pane as PNG |
| `list_visible_panes` | List capturable panes |
| `capture_multiple_panes` | Batch capture multiple panes |
| `render_node_network` | Navigate to node and capture network |

### Code Execution (`code.py`, `hscript.py`)
| Tool | Description |
|------|-------------|
| `execute_code` | Execute Python with `hou` available |
| `execute_hscript` | Execute HScript commands |

### Error Handling (`errors.py`)
| Tool | Description |
|------|-------------|
| `find_error_nodes` | Find all nodes with cook errors |

### Help & Summarization (`help.py`, `summarization.py`)
| Tool | Description |
|------|-------------|
| `get_houdini_help` | Fetch help from the SideFX website |
| `search_houdini_docs` | Search or read locally indexed node, HOM and VEX documentation |
| `summarize_response` | AI-summarize large responses |
| `estimate_tokens` | Estimate token count |
| `get_summarization_status` | Get summarization config |

### Infrastructure (`_common.py`, `cache.py`)
- **Error handling**: `@handle_connection_errors` decorator
- **Connection retry**: Exponential backoff with jitter
- **Response size**: Thresholds, truncation, metadata
- **Caching**: Node type cache with TTL
- **Parallel execution**: `semaphore_gather`, `batch_items`

## Common Patterns

### Creating SOP Chains

Build a complete SOP network from scratch:

```python
# 1. Create geo container
geo = create_node("geo", "/obj", "my_geo")

# 2. Create SOP nodes
sphere = create_node("sphere", geo["node_path"], "sphere1")
xform = create_node("xform", geo["node_path"], "xform1")
color = create_node("color", geo["node_path"], "color1")
out = create_node("null", geo["node_path"], "OUT")

# 3. Wire nodes together
connect_nodes(sphere["node_path"], xform["node_path"])
connect_nodes(xform["node_path"], color["node_path"])
connect_nodes(color["node_path"], out["node_path"])

# 4. Set display flag
set_node_flags(out["node_path"], display=True, render=True)
```

### Inserting Nodes Into Existing Chains

Insert a new node between existing connections:

```python
# 1. Discover existing network
children = list_children("/obj/geo1")
# Find grid and noise nodes from children

# 2. Get current connections
noise_info = get_node_info("/obj/geo1/noise1", include_input_details=True)
# See that noise is connected to grid

# 3. Create new node
mountain = create_node("mountain", "/obj/geo1", "mountain1")

# 4. Rewire: grid → mountain → noise
disconnect_node_input("/obj/geo1/noise1", 0)  # Break noise ← grid
connect_nodes("/obj/geo1/grid1", "/obj/geo1/mountain1")  # grid → mountain
connect_nodes("/obj/geo1/mountain1", "/obj/geo1/noise1")  # mountain → noise
```

### Setting Parameters Intelligently

Use parameter schema to set values correctly:

```python
# 1. Discover parameter metadata
schema = get_parameter_schema("/obj/geo1/sphere1", parm_name="rad")
param = schema["parameters"][0]

# 2. Check parameter type
if param["type"] == "vector":
    # Set vector parameter correctly
    set_parameter("/obj/geo1/sphere1", "rad", [3.0, 3.0, 3.0])
elif param["type"] == "menu":
    # Use menu items
    first_option = param["menu_items"][0]["value"]
    set_parameter("/obj/geo1/sphere1", "type", first_option)
```

### Verifying Results

Always verify geometry after operations:

```python
# Get comprehensive geometry summary
summary = get_geo_summary(
    "/obj/geo1/OUT",
    max_sample_points=10,
    include_attributes=True
)

# Check cook state
if summary["cook_state"] != "cooked":
    # Handle errors
    node_info = get_node_info("/obj/geo1/OUT", include_errors=True)
    errors = node_info["cook_info"]["errors"]
    # Fix errors...

# Verify geometry metrics
assert summary["point_count"] > 0
assert summary["primitive_count"] > 0

# Check bounding box
bbox = summary["bounding_box"]
# Verify expected size/position
```

## Error Handling Best Practices

### Check Cook State Before Reading Geometry

```python
# 1. Check cook state first
node_info = get_node_info(
    node_path,
    include_errors=True,
    force_cook=True
)

cook_state = node_info["cook_info"]["cook_state"]

# 2. Handle different states
if cook_state == "error":
    # Examine errors
    errors = node_info["cook_info"]["errors"]
    for err in errors:
        print(f"Error: {err['message']}")
    # Fix errors...
elif cook_state == "cooked":
    # Safe to access geometry
    geo = get_geo_summary(node_path)
```

### Validate Parameter Types

```python
# Always check parameter schema before setting
schema = get_parameter_schema(node_path, parm_name="rad")
param = schema["parameters"][0]

if param["type"] == "vector":
    # Use list/tuple for vector parameters
    set_parameter(node_path, "rad", [5.0, 5.0, 5.0])
else:
    # Use scalar for single parameters
    set_parameter(node_path, "rad", 5.0)
```

### Handle Connection Errors

```python
# Connection validation
result = connect_nodes(src_path, dst_path)

if result["status"] == "error":
    if "incompatible" in result["message"].lower():
        # Different node categories (e.g., SOP vs OBJ)
        print("Can't connect nodes of different types")
    elif "not found" in result["message"].lower():
        # Node doesn't exist
        print("Source or destination node not found")
```

### Debugging with Error Introspection

```python
# Use include_errors=True to diagnose issues
node_info = get_node_info(
    node_path,
    include_errors=True,
    force_cook=True
)

cook_info = node_info["cook_info"]

# Check for errors
if cook_info["errors"]:
    print(f"Node has {len(cook_info['errors'])} errors:")
    for error in cook_info["errors"]:
        print(f"  - {error['message']}")

# Check for warnings
if cook_info["warnings"]:
    print(f"Node has {len(cook_info['warnings'])} warnings:")
    for warning in cook_info["warnings"]:
        print(f"  - {warning['message']}")
```

## Example Workflows

Complete working examples are available in the `examples/` directory:

- **`build_from_scratch.py`** - Build sphere → xform → color → OUT from scratch
- **`augment_existing_scene.py`** - Insert mountain between grid → noise
- **`parameter_workflow.py`** - Discover → set → verify parameters
- **`error_handling.py`** - Detect → fix → verify errors

Run examples:

```bash
cd examples
python build_from_scratch.py
python augment_existing_scene.py
python parameter_workflow.py
python error_handling.py
```

## Usage Examples

### With Claude/Cursor

Add to your MCP client configuration:

```json
{
  "mcpServers": {
    "houdini": {
      "url": "http://localhost:3055/mcp"
    }
  }
}
```

### With Letta

Add as an MCP server in Letta's configuration to give agents Houdini control.

### Example Prompts

- "Create a sphere → transform → color → OUT network"
- "Insert a mountain node between the grid and noise"
- "Discover what parameters are available on the sphere node"
- "Check if the noise node has any cook errors"
- "Set the sphere radius to 3.0 using the parameter schema"

## Development

```bash
# Install dev dependencies
pip install -r requirements.txt pytest

# Run tests
pytest tests/

# Run server locally
python -m houdini_mcp
```

## Troubleshooting

### Connection refused
- Verify Houdini is running with hrpyc server started
- Check firewall allows port 18811
- Verify HOUDINI_HOST is correct

### Authentication errors
- hrpyc uses no authentication by default
- Ensure you're on a trusted network
- The plugin refuses to bind a non-loopback address unless you explicitly opt
  in (`HOUDINI_RPC_TRUSTED_NETWORK=1`) or set a shared secret
  (`HOUDINI_RPC_TOKEN`). See [docs/remote-listener.md](docs/remote-listener.md)
  for the full security model and its limitations.

## Project Structure

```
houdini_mcp/
├── server.py              # FastMCP tools, resources and discovery profiles
├── connection.py          # RPyC connection with retry/backoff
└── tools/                 # Modular tool implementations
    ├── _common.py         # Shared utilities, error handling
    ├── cache.py           # Node type caching with TTL
    ├── code.py            # Python/HScript execution
    ├── errors.py          # Error node detection
    ├── geometry.py        # Geometry introspection
    ├── help.py            # Houdini help access
    ├── hscript.py         # HScript command execution
    ├── layout.py          # Node layout tools
    ├── materials.py       # Material creation/assignment
    ├── nodes.py           # Node CRUD operations
    ├── pane_screenshot.py # Pane capture tools
    ├── parameters.py      # Parameter get/set
    ├── rendering.py       # Viewport/Karma rendering
    ├── scene.py           # Scene management
    ├── summarization.py   # AI response summarization
    └── wiring.py          # Node connection tools

houdini_plugin/            # Houdini plugin for stdio mode
├── python/houdini_mcp_plugin/
├── toolbar/               # Shelf tools
└── houdini_mcp.json       # Package descriptor

tests/                     # 418 tests (406 passing)
docs/                      # Implementation documentation
examples/                  # Working example scripts
```

## Credits

- Based on hrpyc integration patterns from [OpenWebUI Houdini Pipeline](https://github.com/oculairmedia/Houdinipipeline)
- Inspired by [capoomgit/houdini-mcp](https://github.com/capoomgit/houdini-mcp)

## License

MIT
