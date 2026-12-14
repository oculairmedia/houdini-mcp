"""Deterministic offline MCP journey; run with system Python (tiktoken required)."""

import argparse
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE = "nodes/sop/box"
TEXT = "Box benchmark documentation. Creates a benchmark box without a scene."


async def journey(profile):
    from fastmcp import Client

    from houdini_mcp import server

    events = []
    started = time.perf_counter()
    async with Client(server.mcp) as client:
        schemas = [tool.model_dump(mode="json") for tool in await client.list_tools()]

        async def call(name, arguments):
            before = time.perf_counter()
            result = await client.call_tool(name, arguments)
            output = {
                "content": [item.model_dump(mode="json") for item in result.content],
                "structuredContent": result.structured_content,
                "isError": result.is_error,
            }
            if result.is_error:
                raise RuntimeError(output)
            events.append(
                {
                    "request": {"name": name, "arguments": arguments},
                    "output": output,
                    "latency_ms": (time.perf_counter() - before) * 1000,
                }
            )
            return output

        found = await call("search_houdini_docs", {"query": "benchmark box"})
        assert PAGE in json.dumps(found), found
        page = await call("search_houdini_docs", {"query": PAGE, "read": True})
        assert TEXT in json.dumps(page), page
        if profile == "search":
            discovery = await call("search_tools", {"query": "get_summarization_status"})
            assert "get_summarization_status" in json.dumps(discovery), discovery
            status = await call("call_tool", {"name": "get_summarization_status", "arguments": {}})
        else:
            status = await call("get_summarization_status", {})
        assert "enabled" in json.dumps(status), status
    return {
        "profile": profile,
        "schemas": schemas,
        "events": events,
        "latency_ms": (time.perf_counter() - started) * 1000,
        "verified": True,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--worker", choices=("full", "search"), help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        print(json.dumps(asyncio.run(journey(args.worker))))
        return
    import tiktoken

    encoding = tiktoken.get_encoding("o200k_base")

    def tokens(value):
        return len(encoding.encode_ordinary(json.dumps(value, ensure_ascii=False, sort_keys=True)))

    results = []
    with tempfile.TemporaryDirectory(prefix="mcp-journey-") as temp:
        home = Path(temp)
        index = home / ".cache/houdini-mcp/help.sqlite"
        index.parent.mkdir(parents=True)
        with zipfile.ZipFile(home / "nodes.zip", "w") as archive:
            archive.writestr("sop/box.txt", TEXT)
        for group in ("hom", "vex"):
            with zipfile.ZipFile(home / (group + ".zip"), "w") as archive:
                archive.writestr("placeholder.txt", "Unrelated synthetic documentation.")
        env = {
            **os.environ,
            "HOME": temp,
            "PYTHONPATH": str(ROOT),
            "HOUDINI_BACKEND": "direct",
            "HOUDINI_COMPANION_TOOLS": "0",
        }
        subprocess.run(
            [
                args.python,
                "-c",
                "from pathlib import Path; from houdini_mcp.local_help import build; "
                f"build(Path({temp!r}), 'benchmark', Path({str(index)!r}))",
            ],
            cwd=ROOT,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
        for profile in ("full", "search"):
            run = subprocess.run(
                [args.python, str(Path(__file__).resolve()), "--worker", profile],
                cwd=ROOT,
                env={**env, "MCP_TOOL_PROFILE": profile},
                check=False,
                capture_output=True,
                text=True,
                timeout=120,
            )
            if run.returncode:
                raise RuntimeError(run.stderr)
            result = json.loads(run.stdout)
            result["tokens"] = {
                "schemas": tokens(result["schemas"]),
                "calls": sum(tokens(e["request"]) for e in result["events"]),
                "outputs": sum(tokens(e["output"]) for e in result["events"]),
            }
            result["tokens"]["total"] = sum(result["tokens"].values())
            result["calls"] = len(result["events"])
            # Never print raw configuration, response content or local paths.
            del result["schemas"], result["events"]
            results.append(result)
    print(
        json.dumps(
            {
                "tokenizer": "o200k_base",
                "model_inference": False,
                "accounting": "JSON schemas, tool requests and outputs; excludes protocol framing",
                "results": results,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
