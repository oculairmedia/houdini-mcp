"""Preflight and verify a bounded batch of static scalar edits."""

import math


def prepare(hou, edits):
    if not 1 <= len(edits) <= 64 or not hou.undos.areEnabled():
        raise ValueError("Expected 1-64 edits with undo recording enabled")
    targets = {}
    kinds = hou.parmTemplateType
    for edit in edits:
        if set(edit) != {"node_path", "param_name", "value"}:
            raise ValueError("Expected node_path, param_name and value")
        path, name, value = edit["node_path"], edit["param_name"], edit["value"]
        if not isinstance(path, str) or not path.startswith("/") or not isinstance(name, str):
            raise ValueError("Expected an absolute node path and parameter name")
        node = hou.node(path)
        if node is None or node.path() != path or (path, name) in targets:
            raise ValueError("Missing, noncanonical or duplicate target")
        parm = node.parm(name)
        if parm is None or parm.name() != name:
            raise ValueError(f"Parameter not found: {path}/{name}")
        if parm.isLocked():
            raise ValueError(f"Locked parameter: {path}/{name}")
        if parm.keyframes():
            raise ValueError(f"Keyed parameter or expression: {path}/{name}")
        kind = parm.parmTemplate().type()
        if not (
            (kind == kinds.String and isinstance(value, str))
            or (kind == kinds.Int and type(value) is int)
            or (kind == kinds.Toggle and type(value) is bool)
            or (kind == kinds.Float and type(value) in (int, float) and math.isfinite(value))
        ):
            raise ValueError("Unsupported parameter type or mismatched scalar value")
        read = parm.unexpandedString if kind == kinds.String else parm.eval
        targets[path, name] = (parm, read, read(), value, kind == kinds.Float)
    return targets


def apply_batch(hou, targets):
    for (path, name), (parm, read, before, value, _) in targets.items():
        if (
            not hou.undos.areEnabled()
            or parm.node().path() != path
            or parm.name() != name
            or parm.keyframes()
            or parm.isLocked()
            or read() != before
        ):
            return {"status": "error", "message": "Target changed before write"}
        parm.set(value, follow_parm_reference=False)
    for (path, name), (parm, read, _, value, is_float) in targets.items():
        actual = read()
        matches = (
            math.isclose(actual, value, rel_tol=1e-6, abs_tol=1e-9) if is_float else actual == value
        )
        if not matches or parm.node().path() != path or parm.name() != name or parm.keyframes():
            return {"status": "error", "message": "Batch readback mismatch"}
    return {"status": "success", "verified": len(targets)}
