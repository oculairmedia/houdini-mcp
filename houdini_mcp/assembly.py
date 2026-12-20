"""Bounded assembly checks in a single SOP network's local space."""

import inspect
import json
import math

from .core.contact import surface_gap


def contract(contacts):
    if not 1 <= len(contacts) <= 32:
        raise ValueError("Expected 1-32 contact rules")
    for rule in contacts:
        mode = set(rule) - {"a", "b"}
        if mode not in ({"max_gap"}, {"min_clearance"}):
            raise ValueError("Use exactly one of max_gap or min_clearance")
        for key in ("a", "b"):
            path = rule.get(key)
            if not isinstance(path, str) or not path.startswith("/") or len(path) > 256:
                raise ValueError("Expected absolute SOP paths")
        if rule["a"] == rule["b"]:
            raise ValueError("Expected distinct SOPs")
        value = rule[next(iter(mode))]
        if type(value) not in (float, int) or not math.isfinite(value) or value < 0:
            raise ValueError("Expected a finite nonnegative distance")
    return {"contacts": contacts}


def inspect_contacts(hou, raw, distance):
    import hashlib
    import json
    import math

    start = hou.frame()
    cache = {}
    remaining = 20_000_000

    def triangles(path):
        if path in cache:
            return cache[path]
        node = hou.node(path)
        if not isinstance(node, hou.SopNode) or node.path() != path:
            raise ValueError("Missing or noncanonical SOP: " + path)
        geo = node.geometryAtFrame(start)
        if geo is None or node.errors():
            raise ValueError("Failed cook: " + path)
        if geo.intrinsicValue("vertexcount") > 60000 or geo.intrinsicValue("pointcount") > 60000:
            raise ValueError("Mesh exceeds inspection budget")
        tri = hou.Geometry()
        hou.sopNodeTypeCategory().nodeVerb("divide").execute(tri, [geo.freeze()])
        if not 0 < tri.intrinsicValue("primitivecount") <= 10000:
            raise ValueError("Expected 1-10000 triangles")
        faces = []
        for p in tri.prims():
            if not isinstance(p, hou.Polygon) or not p.isClosed() or len(p.points()) != 3:
                raise ValueError("Unsupported surface")
            faces.append([tuple(q.position()) for q in p.points()])
        cache[path] = faces
        return faces

    rows = []
    for rule in json.loads(raw):
        row = {**rule, "status": "unknown"}
        rows.append(row)
        try:
            if rule["a"].rsplit("/", 1)[0] != rule["b"].rsplit("/", 1)[0]:
                raise ValueError("SOPs must share one local network")
            a, b = triangles(rule["a"]), triangles(rule["b"])
            if len(a) * len(b) > remaining:
                raise ValueError(
                    f"Triangle pair budget exceeded: {len(a) * len(b)} pairs, "
                    f"{remaining} left of 20000000 for this call. Check fewer rules "
                    "per call or isolate the touching region into its own SOPs"
                )
            remaining -= len(a) * len(b)
            result = distance(a, b)
            gap = result["gap"]
            if not math.isfinite(gap):
                raise ValueError("Nonfinite measurement")
            ok = gap <= rule["max_gap"] if "max_gap" in rule else gap >= rule["min_clearance"]
            row.update(result, status="pass" if ok else "fail", surfaces_meet=gap == 0)
        except Exception as exc:
            row["reason"] = str(exc)[:160]
    if hou.frame() != start:
        raise ValueError("Frame changed during inspection")
    states = {r["status"] for r in rows}
    status = "fail" if "fail" in states else "unknown" if "unknown" in states else "pass"
    return json.dumps(
        {
            "status": status,
            "frame": start,
            "space": "SOP-local",
            "checks": rows,
            "geometry_sha256": hashlib.sha256(
                json.dumps(cache, sort_keys=True).encode()
            ).hexdigest(),
        },
        allow_nan=False,
    )


def contact_graph(rows):
    """Connected components of declared proximity rules, not load-bearing support."""
    links = {}
    unknown = []
    for index, row in enumerate(rows):
        if "max_gap" not in row:
            continue
        a, b = row["a"], row["b"]
        links.setdefault(a, set())
        links.setdefault(b, set())
        if row["status"] == "pass":
            links[a].add(b)
            links[b].add(a)
        elif row["status"] == "unknown":
            unknown.append(index)
    groups = []
    seen = set()
    for root in sorted(links):
        if root in seen:
            continue
        group = {root}
        stack = [root]
        while stack:
            new = links[stack.pop()] - group
            group.update(new)
            stack.extend(new)
        seen.update(group)
        groups.append(sorted(group))
    return {"confirmed_groups": groups, "unknown_rule_indices": unknown}


def validate(contacts, host, port):
    from .connection import ensure_connected, get_connection

    raw = json.dumps(contract(contacts)["contacts"], allow_nan=False)
    hou = ensure_connected(host, port)
    conn = get_connection()
    ns = conn.builtin.dict()
    conn.builtin.exec(
        inspect.getsource(surface_gap) + "\n" + inspect.getsource(inspect_contacts), ns
    )
    report = json.loads(ns["inspect_contacts"](hou, raw, ns["surface_gap"]))
    report["contact_graph"] = contact_graph(report["checks"])
    return report
