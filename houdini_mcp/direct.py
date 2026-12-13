"""Explicit, short-lived connections to a trusted Houdini classic RPC listener."""

import json
import tempfile
from contextlib import closing, contextmanager
from pathlib import Path

from .local_help import ARCHIVES, INDEX, build, search


@contextmanager
def session(host: str = "localhost", port: int = 18811):
    """Yield the native hou proxy. Do not retain it outside this context."""
    import rpyc

    with closing(rpyc.classic.connect(host, port)) as connection:
        yield connection.modules.hou


def describe(hou, category: str, name: str) -> dict:
    """Inspect a registered type without creating or cooking an instance."""
    categories = hou.nodeTypeCategories()
    key = next((k for k in categories if k.casefold() == category.casefold()), None)
    if key is None:
        return {"error": "Unknown category", "categories": sorted(categories)}
    node = categories[key].nodeTypes().get(name)
    if node is None:
        return {"error": "Unknown node type", "category": key, "name": name}
    return {
        "version": hou.applicationVersionString(),
        "category": key,
        "name": name,
        "label": node.description(),
        "parameters": [p.name() for p in node.parmTemplateGroup().entriesWithoutFolders()],
    }


def lookup(query: str, offset: int = 0, *, hou=None, index: Path = INDEX) -> dict:
    """Keep offline results available independently of live type registration."""
    result = search(query, offset, index=index)
    if hou is None:
        return result
    parts = result.get("path", query).split("/")
    if len(parts) != 3 or parts[0] != "nodes" or not all(parts):
        result["runtime"] = {"error": "Use a node path such as nodes/sop/box."}
        return result
    _, category, name = parts
    runtime = describe(hou, {"obj": "Object", "out": "Driver"}.get(category, category), name)
    result["runtime"] = runtime
    if "version" in result and "version" in runtime:
        result["version_match"] = result["version"] == runtime["version"]
    return result


def compact(result: dict, offset: int, budget: int, read: bool) -> dict:
    """Bound JSON bytes conservatively rather than assuming a particular tokenizer."""

    def fits():
        # FastMCP 2.10 pretty-prints dictionary text content.
        return len(json.dumps(result, ensure_ascii=False, indent=2).encode()) <= budget

    if "text" in result:
        text = result["text"]
        if not read and len(text) > 350:
            result.update(text=text[:350], next_offset=offset + 350)
    runtime = result.get("runtime", {})
    params = runtime.get("parameters", [])
    if params:
        runtime["parameter_count"] = len(params)
        runtime["parameters"] = params[:24]
    while not fits():
        if len(result.get("results", [])) > 1:
            result["results"].pop()
        elif runtime.get("parameters"):
            runtime["parameters"].pop()
        elif len(result.get("text", "")) > 1:
            n = len(result["text"]) // 2
            result.update(text=result["text"][:n], next_offset=offset + n)
        else:
            return {"error": "Increase budget_bytes or disable live inspection."}
    return result


def sync_help(host: str, port: int = 18811, *, index: Path = INDEX) -> dict:
    """Read just the three installation archives; publish locally after disconnect."""
    import rpyc

    with tempfile.TemporaryDirectory() as folder:
        with closing(rpyc.classic.connect(host, port)) as connection:
            hou = connection.modules.hou
            version = hou.applicationVersionString()
            for group in ARCHIVES:
                filename = group + ".zip"
                source = hou.expandString("$HFS/houdini/help/" + filename)
                with (
                    closing(connection.builtin.open(source, "rb")) as remote,
                    (Path(folder) / filename).open("wb") as local,
                ):
                    while chunk := remote.read(1024 * 1024):
                        local.write(chunk)
        return {"version": version, "documents": build(Path(folder), version, index)}
