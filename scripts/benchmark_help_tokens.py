"""Offline search payload experiment. Run with python -m scripts.benchmark_help_tokens."""

import json

from houdini_mcp.direct import compact, lookup

QUERIES = {
    "sop attribute wrangle": "nodes/sop/attribwrangle",
    "hou.Node": "hom/hou/Node",
    "vex noise": "vex/functions/noise",
    "sop box": "nodes/sop/box",
    "sop scatter": "nodes/sop/scatter",
    "sop boolean": "nodes/sop/boolean",
    "sop transform": "nodes/sop/xform",
    "sop merge": "nodes/sop/merge",
    "sop grid": "nodes/sop/grid",
    "sop sphere": "nodes/sop/sphere",
}


def main():
    import tiktoken

    encoding = tiktoken.get_encoding("o200k_base")

    def tokens(data):
        return len(encoding.encode_ordinary(json.dumps(data, ensure_ascii=False, indent=2)))

    totals = {"current": 0, "short": 0, "top_one": 0}
    for query, expected in QUERIES.items():
        response = compact(lookup(query), 0, 2048, False)
        if not response.get("results"):
            raise RuntimeError(f"No results for {query}: check local help installation")
        totals["current"] += tokens(response)
        rows = response["results"]
        totals["top_one"] += int(rows[0]["path"] == expected)
        for row in rows:
            row["excerpt"] = row["excerpt"][:90]
        totals["short"] += tokens(response)
    print(json.dumps({**totals, "queries": len(QUERIES), "tokenizer": encoding.name}))


if __name__ == "__main__":
    main()
