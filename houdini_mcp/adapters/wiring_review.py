"""Read actual connector labels without cooking a simulation."""


def inspect_wiring(hou, path, expected):
    node = hou.node(path)
    if not isinstance(node, hou.SopNode):
        raise ValueError("Expected a SOP")
    kind = node.type().name().split("::")[0]
    roles = ("Vellum Geometry", "Constraint Geometry", "Collision Geometry")
    labels = node.inputLabels()
    if kind == "vellumsolver":
        required = 2
        slots = 3
    elif kind == "copytopoints":
        required = slots = 2
    else:
        raise ValueError("Expected vellumsolver or copytopoints")
    if expected is not None and len(expected) != slots:
        raise ValueError(f"Expected {slots} source paths in connector order")
    wires = {w.inputIndex(): w for w in node.inputConnections()}
    checks = []
    for i in range(slots):
        wire = wires.get(i)
        if wire is None and i >= required and expected is None:
            continue
        row = {"slot": i, "role": labels[i], "status": "unknown"}
        checks.append(row)
        if wire is None:
            row.update(status="fail", reason="Missing input")
            continue
        source = wire.inputNode()
        index = wire.outputIndex()
        actual = source.outputLabels()[index]
        row.update(source=source.path(), output=index, output_label=actual)
        if expected is not None:
            row["expected_source"] = expected[i]
            row["status"] = "pass" if expected[i] == source.path() else "fail"
        if kind == "vellumsolver" and actual in roles and labels[i] in roles:
            if actual != labels[i]:
                row.update(
                    status="fail",
                    reason="Incompatible Vellum stream",
                    suggested_slot=labels.index(actual),
                )
            elif row["status"] != "fail":
                row["status"] = "pass"
    states = {r["status"] for r in checks}
    return {
        "node_path": path,
        "status": "fail" if "fail" in states else "unknown" if "unknown" in states else "pass",
        "inputs": checks,
    }
