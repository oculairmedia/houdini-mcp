"""Compact geometry statistics computed on the Houdini host."""

import inspect
import json


def collect(hou, paths, attribute):
    import json
    from collections import Counter

    rows = []
    remaining = 1000000
    for path in paths:
        row = {"node_path": path, "status": "error"}
        rows.append(row)
        try:
            node = hou.node(path)
            if not isinstance(node, hou.SopNode):
                raise ValueError("Expected an existing SOP")
            source = node.geometry()
            if source is None or node.errors():
                raise ValueError("Geometry unavailable or cook failed")
            geo = source.freeze()
            counts = {
                kind + "_count": geo.intrinsicValue(kind + "count")
                for kind in ("point", "primitive", "vertex")
            }
            if attribute is not None:
                attr = geo.findPrimAttrib(attribute)
                if (
                    attr is None
                    or attr.size() != 1
                    or attr.dataType() != hou.attribData.String
                    or attr.isArrayType()
                ):
                    raise ValueError("Expected a scalar string primitive attribute")
                size = counts["primitive_count"]
                if size > remaining:
                    raise ValueError("Batch attribute scan exceeds one million primitives")
                remaining -= size
                values = Counter(geo.primStringAttribValues(attribute))
                if values.total() != size or len(values) > 128 or any(len(v) > 512 for v in values):
                    raise ValueError("Invalid or oversized attribute census")
                counts["counts_by_prim_attribute"] = {attribute: dict(values)}
            if len(json.dumps(counts)) > 8192:
                raise ValueError("Attribute census exceeds row limit")
            row.update(counts)
            row["status"] = "success"
        except Exception as exc:
            row["message"] = str(exc)[:160]
    return json.dumps(rows)


def census(hou, conn, paths, attribute):
    ns = conn.builtin.dict()
    conn.builtin.exec(inspect.getsource(collect), ns)
    return json.loads(ns["collect"](hou, tuple(paths), attribute))
