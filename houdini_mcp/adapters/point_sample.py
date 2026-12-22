"""Read selected point values on the Houdini host."""

import inspect
import json
import math


def collect(hou, path, bbox, names, limit):
    import json

    import numpy as np

    frame = hou.frame()
    node = hou.node(path)
    if not isinstance(node, hou.SopNode):
        raise ValueError("Expected SOP")
    source = node.geometryAtFrame(frame)
    errors = node.errors()
    if source is None or errors:
        raise ValueError("Cook failed: " + "; ".join(errors)[:256])
    geo = source.freeze()
    size = geo.intrinsicValue("pointcount")
    if size > 2_000_000:
        raise ValueError("Isolate a SOP with at most two million points")
    positions = np.frombuffer(geo.pointFloatAttribValuesAsString("P"), dtype=np.float32).reshape(
        size, 3
    )
    if not np.isfinite(positions).all():
        raise ValueError("Nonfinite positions")
    mask = ((positions >= bbox[:3]) & (positions <= bbox[3:])).all(1)
    indices = np.flatnonzero(mask)
    selected = indices[np.linspace(0, len(indices) - 1, min(limit, len(indices)), dtype=int)]
    attributes = []
    for name in names:
        attr = geo.findPointAttrib(name)
        if (
            attr is None
            or attr.isArrayType()
            or attr.size() > 4
            or attr.dataType() not in (hou.attribData.Int, hou.attribData.Float)
        ):
            raise ValueError("Expected numeric point attribute with 1-4 components: " + name)
        attributes.append(attr)
    rows = []
    for i in selected:
        point = geo.point(int(i))
        rows.append(
            {
                "point_number": int(i),
                "values": {attr.name(): point.attribValue(attr) for attr in attributes},
            }
        )
    return json.dumps(
        {
            "status": "success",
            "node_path": path,
            "frame": frame,
            "space": "SOP-local",
            "point_count": size,
            "inside_count": len(indices),
            "items": rows,
            "sampled": len(indices) > len(rows),
        },
        allow_nan=False,
    )


def sample(hou, conn, path, bbox, names, limit):
    if (
        len(bbox) != 6
        or not all(map(math.isfinite, bbox))
        or any(bbox[i] > bbox[i + 3] for i in range(3))
    ):
        raise ValueError("Expected finite ordered XYZ bounds")
    if (
        not path.startswith("/")
        or not 1 <= limit <= 500
        or not 1 <= len(names) <= 8
        or any(not n or len(n) > 128 for n in names)
    ):
        raise ValueError("Expected absolute path, 1-500 samples and 1-8 point attributes")
    ns = conn.builtin.dict()
    conn.builtin.exec(inspect.getsource(collect), ns)
    return json.loads(ns["collect"](hou, path, tuple(bbox), tuple(names), limit))
