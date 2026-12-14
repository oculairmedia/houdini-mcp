"""Offline last-cook evidence benchmark. Run as a module from the checkout."""

import json
from unittest.mock import patch

from houdini_mcp.tools.wiring import connect_nodes
from tests.conftest import MockHouModule, MockHouNode


def trial(depth, fault):
    hou = MockHouModule()
    nodes = [MockHouNode(path=f"/obj/n{i}", name=f"n{i}") for i in range(depth + 2)]
    src, dst = nodes[:2]
    for node in nodes:
        hou.add_node(node)
    for i in range(2, len(nodes)):
        nodes[i].setInput(0, nodes[i - 1])
    end = nodes[-1]
    end.errors = lambda: ["old", "new"] if fault and src in dst.inputs() else ["old"]
    with patch("houdini_mcp.tools.wiring.ensure_connected", return_value=hou):
        result = connect_nodes(src.path(), dst.path())
    assert result["status"] == "success" and src in dst.inputs()
    return result, end.path()


def main():
    import tiktoken

    tokenizer = tiktoken.get_encoding("o200k_base")

    def tokens(data):
        return len(tokenizer.encode_ordinary(json.dumps(data, ensure_ascii=False, indent=2)))

    for fault in (False, True):
        found = unknown = baseline = total = 0
        for depth in range(10):
            response, target = trial(depth, fault)
            total += tokens(response)
            diagnostics = response.pop("diagnostics", {})
            baseline += tokens(response)
            found += any(item["node"] == target for item in diagnostics.get("findings", []))
            unknown += diagnostics.get("state") == "unknown"
        print(
            {
                "fault": fault,
                "cases": 10,
                "localized": found,
                "unknown": unknown,
                "base_tokens": baseline,
                "with_diagnostics": total,
            }
        )


if __name__ == "__main__":
    main()
