"""Compare last-cook diagnostics to explicit full inspection on offline chains."""

import json
from time import perf_counter
from unittest.mock import patch

from houdini_mcp.tools.wiring import connect_nodes
from tests.conftest import MockHouModule, MockHouNode


def run(depth, fault, adaptive):
    hou = MockHouModule()
    src = MockHouNode(path="/obj/src", name="src")
    hou.add_node(src)
    chain = [MockHouNode(path=f"/obj/n{i}", name=f"n{i}") for i in range(depth + 1)]
    for i, node in enumerate(chain):
        hou.add_node(node)
        if i:
            node.setInput(0, chain[i - 1])
        node.setDisplayFlag(i == depth)
        node.setRenderFlag(False)
    dst = chain[0]
    target = chain[-1]
    target.errors = lambda: ["old", "new"] if fault and src in dst.inputs() else ["old"]
    start = perf_counter()
    if adaptive:
        with patch("houdini_mcp.tools.wiring.ensure_connected", return_value=hou):
            result = connect_nodes(src.path(), dst.path())
        assert result["status"] == "success"
        report = result.get("diagnostics", {})
        findings = report.get("findings", [])
        unknown = report.get("state") == "unknown"
    else:
        before = [set(node.errors()) for node in chain]
        dst.setInput(0, src, 0)
        findings = [
            {"node": node.path(), "errors": sorted(delta)}
            for node, old in zip(chain, before, strict=True)
            if (delta := set(node.errors()) - old)
        ]
        unknown = False
    assert src in dst.inputs()
    return {
        "localized": any(f["node"] == target.path() and "new" in f["errors"] for f in findings),
        "false_alarm": not fault and bool(findings),
        "unknown": unknown,
        "local_ms": round((perf_counter() - start) * 1000, 3),
    }


if __name__ == "__main__":
    for depth in (10, 12, 15, 16, 25):
        for fault in (True, False):
            print(
                json.dumps(
                    {
                        "depth": depth,
                        "fault": fault,
                        "full": run(depth, fault, False),
                        "adaptive": run(depth, fault, True),
                    }
                )
            )
