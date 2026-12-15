"""Orthographic face diagnostic on detached SOP geometry, without a ROP or UI changes."""

import inspect


def draw(hou, path, seed, view, cull, report=False):
    import json
    import struct
    import zlib

    import numpy as np

    node = hou.node(path)
    if node is None or not isinstance(node, hou.SopNode):
        raise ValueError("Expected a SOP path")
    source = node.geometry()
    if source is None or node.errors():
        raise ValueError("Cook failed")
    for kind, limit in (("point", 100000), ("vertex", 150000), ("primitive", 30000)):
        if not 0 < source.intrinsicValue(kind + "count") <= limit:
            raise ValueError(f"Expected {kind} count in 1-{limit}")
    geo = source.freeze()
    if seed is not None:
        edges = {}
        links = {}
        for prim in geo.prims():
            if not isinstance(prim, hou.Polygon) or not prim.isClosed():
                continue
            ids = [p.number() for p in prim.points()]
            i = prim.number()
            links[i] = set()
            for u, v in zip(ids, ids[1:] + ids[:1], strict=False):
                j = edges.setdefault((min(u, v), max(u, v)), i)
                links[i].add(j)
                links[j].add(i)
        if seed not in links:
            raise ValueError("No polygon at that primitive number")
        keep = {seed}
        stack = [seed]
        while stack:
            more = links[stack.pop()] - keep
            stack.extend(more)
            keep.update(more)
        geo.deletePrims([p for p in geo.prims() if p.number() not in keep], True)
    tri = hou.Geometry()
    hou.sopNodeTypeCategory().nodeVerb("divide").execute(tri, [geo])
    if not 0 < tri.intrinsicValue("primitivecount") <= 60000:
        raise ValueError("Expected 1-60000 triangles")
    if tri.intrinsicValue("pointcount") > 100000 or tri.intrinsicValue("vertexcount") > 180000:
        raise ValueError("Triangulated geometry exceeds point or vertex budget")
    direction = np.array(
        {"front": [0, 0, 1], "back": [0, 0, -1], "side": [1, 0, 0], "iso": [1, 0.55, 1]}[view],
        dtype=float,
    )
    direction /= np.linalg.norm(direction)
    right = np.cross([0, 1, 0], direction)
    right /= np.linalg.norm(right)
    xyz = (
        np.array(tri.pointFloatAttribValues("P")).reshape(-1, 3)
        @ np.array([right, -np.cross(direction, right), direction]).T
    )
    if not np.isfinite(xyz).all():
        raise ValueError("Nonfinite position")
    # Loose points left over from isolation must not affect framing.
    used = list({q.number() for p in tri.prims() for q in p.points()})
    if not used:
        raise ValueError("No referenced points")
    bounds = xyz[used, :2]
    xyz[:, :2] -= (bounds.max(0) + bounds.min(0)) / 2
    xyz[:, :2] = 256 + xyz[:, :2] * 238 / max(abs(xyz[used, :2]).max(), 1e-12)
    depth = np.full((512, 512), -np.inf)
    front = np.zeros(depth.shape, dtype=bool)
    image = np.full((512, 512, 3), 22, dtype=np.uint8)
    remaining_pixels = 16_000_000
    for p in tri.prims():
        if not isinstance(p, hou.Polygon) or not p.isClosed() or len(p.points()) != 3:
            raise ValueError("Only triangulatable polygon surfaces are supported")
        facing = p.normal().dot(hou.Vector3(tuple(direction)))
        if cull and facing <= 0:
            continue
        pts = xyz[[q.number() for q in p.points()]]
        a, b, c = pts
        u, v = b - a, c - a
        det = u[0] * v[1] - u[1] * v[0]
        if abs(det) < 1e-9:
            continue
        x, y = pts[:, :2].min(0).astype(int)
        X, Y = pts[:, :2].max(0).astype(int) + 1
        # Charge the full working rectangle, including occluded and overlapping faces.
        remaining_pixels -= (X - x) * (Y - y)
        if remaining_pixels < 0:
            raise ValueError("Exceeded raster pixel budget")
        yy, xx = np.ogrid[y:Y, x:X]
        s = ((xx - a[0]) * v[1] - (yy - a[1]) * v[0]) / det
        t = ((yy - a[1]) * u[0] - (xx - a[0]) * u[1]) / det
        z = a[2] + s * u[2] + t * v[2]
        region = depth[y:Y, x:X]
        visible = (s >= 0) & (t >= 0) & (s + t <= 1) & (z > region)
        region[visible] = z[visible]
        front[y:Y, x:X][visible] = facing > 0
        color = np.array([56, 210, 185] if facing > 0 else [255, 87, 68])
        image[y:Y, x:X][visible] = color * (0.4 + 0.6 * min(1, abs(facing)))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    pixels = b"".join(b"\0" + line.tobytes() for line in image)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 512, 512, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(pixels))
        + chunk(b"IEND", b"")
    )
    if not report:
        return png
    total = int(np.isfinite(depth).sum())
    count = int(front.sum())
    verdict = "mixed"
    if not total:
        verdict = "no_visible_pixels"
    elif count == total:
        verdict = "toward_viewer"
    elif not count:
        verdict = "away_from_viewer"
    return json.dumps(
        {
            "isolate_node": path,
            "shell_prim": seed,
            "view": view,
            "backfacecull": cull,
            "visible_pixels": total,
            "facing_pixels": count,
            "facing_pct": 100 * count / total if total else None,
            "verdict": verdict,
            "basis": "visible_pixels_after_culling",
            "winding_assessed": False,
        }
    ), png


def preview(path, seed, view, cull, host, port, *, report=False):
    from .connection import ensure_connected, get_connection

    if not path.startswith("/") or view not in ("front", "back", "iso", "side"):
        raise ValueError("Use an absolute SOP path and front, back, iso or side")
    hou = ensure_connected(host, port)
    conn = get_connection()
    ns = conn.builtin.dict()
    conn.builtin.exec(inspect.getsource(draw), ns)
    return ns["draw"](hou, path, seed, view, cull, report)
