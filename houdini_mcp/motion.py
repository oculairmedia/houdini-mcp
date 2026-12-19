"""Sample a marker SOP in one remote call without moving the playbar."""

import inspect
import json
import math


def sample(hou, path, frames, speed_limit, closure):
    import hashlib
    import json
    import math

    result = {
        "node_path": path,
        "space": "SOP-local",
        "frames": frames,
        "status": "unknown",
        "max_distance_per_frame": speed_limit,
        "loop_tolerance": closure,
    }
    digest = hashlib.sha256()
    first = previous = None
    peak = 0.0
    gap_peak = 0.0
    frame = None
    try:
        node = hou.node(path)
        if not isinstance(node, hou.SopNode) or node.path() != path:
            raise ValueError("Missing marker SOP")
        for index, frame in enumerate(frames):
            source = node.geometryAtFrame(frame)
            if source is None or node.errors():
                raise ValueError("Failed marker cook")
            geo = source.freeze()
            size = geo.intrinsicValue("pointcount")
            if not 0 < size <= 4096:
                raise ValueError("Expected 1-4096 marker points")
            attr = geo.findPointAttrib("id")
            if (
                attr is None
                or attr.size() != 1
                or attr.isArrayType()
                or attr.dataType() != hou.attribData.Int
            ):
                raise ValueError(
                    'Expected an integer point attribute named "id"; only points that '
                    "carry it are sampled, so add a marker SOP or id to a mesh"
                )
            ids = geo.pointIntAttribValues("id")
            xyz = geo.pointFloatAttribValues("P")
            if (
                len(ids) != size
                or len(set(ids)) != size
                or len(xyz) != size * 3
                or not all(map(math.isfinite, xyz))
            ):
                raise ValueError("Invalid or ambiguous marker data")
            points = {key: xyz[3 * i : 3 * i + 3] for i, key in enumerate(ids)}
            digest.update(json.dumps([frame, points], sort_keys=True).encode())
            result["sampled_sha256"] = digest.hexdigest()
            result["sampled_through"] = frame
            if first is None:
                first = points
            else:
                if first.keys() != points.keys():
                    return {
                        **result,
                        "status": "fail",
                        "reason": "Marker membership changed",
                        "missing_ids": sorted(first.keys() - points.keys())[:16],
                        "added_ids": sorted(points.keys() - first.keys())[:16],
                    }
                span = frame - frames[index - 1]
                for key, pos in points.items():
                    speed = math.dist(pos, previous[key]) / span
                    # A chord over a gap is only a lower bound on per-frame motion.
                    if span == 1:
                        peak = max(peak, speed)
                    else:
                        gap_peak = max(gap_peak, speed)
                    if speed > speed_limit:
                        return {
                            **result,
                            "status": "fail",
                            "reason": "Displacement exceeded",
                            "id": key,
                            "distance_per_frame": speed,
                            "frame_span": span,
                        }
            previous = points
        gapped = any(b - a != 1 for a, b in zip(frames, frames[1:], strict=False))
        result["peak_distance_per_frame"] = (
            None if all(b - a != 1 for a, b in zip(frames, frames[1:], strict=False)) else peak
        )
        if gapped:
            result["peak_mean_over_gap"] = gap_peak
        if closure is not None:
            for key, pos in points.items():
                gap = math.dist(pos, first[key])
                if gap > closure:
                    return {
                        **result,
                        "status": "fail",
                        "reason": "Loop does not close",
                        "id": key,
                        "gap": gap,
                    }
    except Exception as exc:
        return {
            **result,
            "reason": str(exc)[:160],
            "unavailable_frame": frame,
        }
    if gapped:
        return {
            **result,
            "reason": "Non-consecutive frames cannot bound per-frame displacement",
        }
    return {**result, "status": "pass"}


def validate(path, frames, speed_limit, closure, host, port):
    from .connection import ensure_connected, get_connection

    if (
        not path.startswith("/")
        or not 2 <= len(frames) <= 64
        or any(a >= b for a, b in zip(frames, frames[1:], strict=False))
    ):
        raise ValueError("Expected an absolute SOP path and 2-64 increasing frames")
    for value in [speed_limit] if closure is None else [speed_limit, closure]:
        if not math.isfinite(value) or value < 0:
            raise ValueError("Expected finite nonnegative tolerances")
    hou = ensure_connected(host, port)
    conn = get_connection()
    ns = conn.builtin.dict()
    conn.builtin.exec(
        inspect.getsource(sample)
        + "\nimport json\ndef run(*args):\n    return json.dumps(sample(*args), allow_nan=False)",
        ns,
    )
    return json.loads(ns["run"](hou, path, tuple(frames), speed_limit, closure))
