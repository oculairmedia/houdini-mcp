"""Read-only, single-RPC polygon validation. Keep the remote function self-contained."""

import inspect
import json


def inspect_geometry(hou, paths, compact=False, snapshot=None, split_by_input=False):
    import json
    import math
    from collections import defaultdict

    def measure(geo):
        positions = [p.position() for p in geo.points()]
        edges = defaultdict(list)
        faces = {}
        neighbors = defaultdict(set)
        used = set()
        bad = set()
        unsupported = 0
        for prim in geo.prims():
            if not isinstance(prim, hou.Polygon) or not prim.isClosed():
                unsupported += 1
                continue
            i = prim.number()
            ids = [p.number() for p in prim.points()]
            used.update(ids)
            if len(set(ids)) < 3 or prim.intrinsicValue("measuredarea") <= 1e-12:
                bad.add(i)
            faces[i] = ids
            if not ids:
                continue
            for u, v in zip(ids, ids[1:] + ids[:1], strict=False):
                key = min(u, v), max(u, v)
                group = edges[key]
                if group:
                    other = group[0][0]
                    neighbors[i].add(other)
                    neighbors[other].add(i)
                group.append((i, u < v))
        counts = defaultdict(lambda: [0, 0, 0])
        for group in edges.values():
            stats = counts[group[0][0]]
            if len(group) == 1:
                stats[0] += 1
            elif len(group) > 2:
                stats[1] += 1
            elif group[0][1] == group[1][1]:
                stats[2] += 1
        shells = []
        remaining = set(faces)
        while remaining:
            stack = [remaining.pop()]
            component = []
            while stack:
                i = stack.pop()
                component.append(i)
                for j in neighbors[i]:
                    if j in remaining:
                        remaining.remove(j)
                        stack.append(j)
            boundary, nonmanifold, conflicts = [
                sum(counts[i][k] for i in component) for k in range(3)
            ]
            # A distant shell or loose point must not shift the volume origin.
            vertices = {idx for i in component for idx in faces[i]}
            volume = scale = 0.0
            if vertices:
                origin = positions[min(vertices)]
                local = {idx: positions[idx] - origin for idx in vertices}
                scale = max(math.sqrt(v.dot(v)) for v in local.values())
                volume = math.fsum(
                    local[ids[0]].dot(local[ids[j]].cross(local[ids[j + 1]])) / 6
                    for i in component
                    for ids in (faces[i],)
                    for j in range(1, len(ids) - 1)
                )
            closed = not (boundary or nonmanifold)
            degenerate = len(bad.intersection(component))
            known = closed and not conflicts and not degenerate and abs(volume) > 1e-12 * scale**3
            shells.append(
                {
                    "first_prim": min(component),
                    "watertight": closed,
                    "boundary_edges": boundary,
                    "nonmanifold_edges": nonmanifold,
                    "winding_conflicts": conflicts,
                    "degenerate": degenerate,
                    "signed_volume": volume if known else None,
                }
            )
        return {
            "shells": shells,
            "unsupported": unsupported,
            "duplicate_points": len(positions) - len({tuple(p) for p in positions}),
            "loose_points": len(positions) - len(used) if not unsupported else None,
        }

    # SOP verbs operate on detached geometry, never the artist's network.
    category = hou.sopNodeTypeCategory()
    box = hou.Geometry()
    verb = category.nodeVerb("box")
    verb.setParms({"size": (2.0, 2.0, 2.0)})
    verb.execute(box, [])
    reverse = hou.Geometry()
    category.nodeVerb("reverse").execute(reverse, [box])

    def outward(g):
        return all(
            p.normal().dot(p.boundingBox().center() - g.boundingBox().center()) > 0
            for p in g.prims()
        )

    ref = measure(box)["shells"][0]["signed_volume"]
    flipped = measure(reverse)["shells"][0]["signed_volume"]
    up = str(hou.ui.orientationUpAxis()).split(".")[-1] if hou.isUIAvailable() else None
    ok = (
        outward(box)
        and not outward(reverse)
        and ref is not None
        and flipped is not None
        and math.isclose(ref, -8, abs_tol=1e-6)
        and math.isclose(flipped, 8, abs_tol=1e-6)
    )
    report = {
        "calibration": {
            "box": ref,
            "reverse": flipped,
            "outward": outward(box),
            "up": up,
            "verified": ok,
        },
        "parts": {},
        "offending_nodes": [],
    }
    if split_by_input:
        if len(paths) != 1 or snapshot is not None:
            raise ValueError("Input inspection requires one output SOP")
        output = hou.node(paths[0])
        current = output
        visited = set()
        while isinstance(current, hou.SopNode) and current.type().name() == "null":
            if current.path() in visited or len(visited) >= 32 or current.isBypassed():
                raise ValueError("Unsupported output null chain")
            visited.add(current.path())
            current = current.input(0)
        if (
            not isinstance(current, hou.SopNode)
            or current.type().name() != "merge"
            or current.isBypassed()
        ):
            raise ValueError("Expected a non-bypassed Merge SOP or output null chain")
        sources = []
        for wire in sorted(current.inputConnections(), key=lambda w: w.inputIndex()):
            slot = wire.inputIndex()
            # geometry() reads output zero; a path cannot identify other outputs.
            if wire.outputIndex() != 0:
                raise ValueError(f"Merge input {slot} requires source output 0")
            sources.append({"slot": slot, "node_path": wire.inputNode().path()})
        if not 1 <= len(sources) <= 63:
            raise ValueError("Expected 1-63 connected merge inputs")
        report["merge_inputs"] = {
            "output": output.path(),
            "merge": current.path(),
            "sources": sources,
        }
        paths = list(dict.fromkeys([output.path(), *(row["node_path"] for row in sources)]))
    for path in paths:
        try:
            geo = snapshot
            if geo is None:
                node = hou.node(path)
                geo = node.geometry()
                if node.errors() or geo is None:
                    raise ValueError("Geometry unavailable or cook errors")
            if compact and (
                geo.intrinsicValue("primitivecount") > 10000
                or geo.intrinsicValue("pointcount") > 100000
                or geo.intrinsicValue("vertexcount") > 150000
            ):
                raise ValueError("Automatic inspection budget exceeded; use validate_geometry")
            part = measure(geo)
            state = "unknown" if part["unsupported"] or not part["shells"] else "pass"
            for shell in part["shells"]:
                volume = shell["signed_volume"]
                if not ok or volume is None:
                    shell["orientation"] = "unknown"
                    if state == "pass":
                        state = "unknown"
                else:
                    shell["orientation"] = "outward" if volume * ref > 0 else "inward"
                # Orientation is observable; cavity intent is not.
                if shell["orientation"] == "inward" and state == "pass":
                    state = "unknown"
                if shell["winding_conflicts"] or shell["nonmanifold_edges"] or shell["degenerate"]:
                    state = "fail"
            part["status"] = state
            if state == "fail":
                report["offending_nodes"].append(path)
            part["shell_count"] = len(part["shells"])
            part["orientation_counts"] = {
                direction: sum(shell["orientation"] == direction for shell in part["shells"])
                for direction in ("outward", "inward", "unknown")
            }
            part["totals"] = {
                key: sum(shell[key] for shell in part["shells"])
                for key in (
                    "boundary_edges",
                    "nonmanifold_edges",
                    "degenerate",
                    "winding_conflicts",
                )
            }
            part["truncated"] = part["shell_count"] > 16
            counts = part["orientation_counts"]
            if not ok or part["unsupported"] or not part["shells"]:
                action = "insufficient_evidence"
            elif (
                part["totals"]["winding_conflicts"]
                or part["totals"]["nonmanifold_edges"]
                or part["totals"]["degenerate"]
            ):
                action = "inspect_topology_first"
            elif counts["inward"] and counts["outward"]:
                action = "mixed_winding_isolate_shells"
            elif counts["unknown"]:
                action = "inspect_open_or_ambiguous_shells"
            elif counts["inward"]:
                action = "confirm_exterior_intent_before_reversing"
            else:
                action = "keep_winding"
            part["action"] = action
            part["whole_node_reverse"] = (
                "review_only"
                if action == "confirm_exterior_intent_before_reversing"
                else "do_not_reverse"
            )
            part["would_flip_outward_to_inward"] = counts["outward"]
            part["inspect_first_prim"] = {
                direction: next(
                    s["first_prim"] for s in part["shells"] if s["orientation"] == direction
                )
                for direction, total in counts.items()
                if total
            }
            part["shells"].sort(key=lambda s: s["orientation"] == "outward")
            part["shells"] = part["shells"][:16]
            if compact:
                del part["shells"]
        except Exception as exc:
            part = {
                "status": "unknown",
                "reason": str(exc)[:160],
                "whole_node_reverse": "do_not_reverse",
            }
        report["parts"][path] = part
    report["status"] = (
        "fail"
        if report["offending_nodes"]
        else "unknown"
        if not ok or any(p["status"] == "unknown" for p in report["parts"].values())
        else "pass"
    )
    return json.dumps(report, allow_nan=False)


def validate(
    paths: list[str],
    host: str,
    port: int,
    compact: bool = False,
    *,
    require_outward: bool = False,
    split_by_input: bool = False,
) -> dict:
    from .connection import ensure_connected, get_connection

    if len(paths) > 64 or any(not p.startswith("/") or len(p) > 512 for p in paths):
        raise ValueError("Provide up to 64 absolute SOP paths")
    hou = ensure_connected(host, port)
    conn = get_connection()
    ns = conn.builtin.dict()
    conn.builtin.exec(inspect.getsource(inspect_geometry), ns)
    report = json.loads(ns["inspect_geometry"](hou, tuple(paths), compact, None, split_by_input))
    if not isinstance(report, dict):
        raise ValueError("Invalid geometry report")
    if require_outward:
        for path, part in report["parts"].items():
            if part.get("orientation_counts", {}).get("inward", 0):
                part["status"] = report["status"] = "fail"
                if path not in report["offending_nodes"]:
                    report["offending_nodes"].append(path)
    return report
