"""Conflict signature shared by local and remote Houdini sessions."""


def scene_revision(hou, paths=None):
    import hashlib
    import json
    import time

    deadline = time.monotonic() + 0.25 if paths is None else None

    def expired():
        return deadline is not None and time.monotonic() >= deadline

    rows = []
    roots = ("/obj", "/mat", "/shop", "/stage", "/out") if paths is None else paths
    for path in dict.fromkeys(roots):
        if expired():
            return "incomplete:budget"
        root = hou.node(path)
        if root is None:
            rows.append((path, None))
            continue
        stack = [root]
        while stack:
            if expired():
                return "incomplete:budget"
            node = stack.pop()
            if paths is None:
                stack.extend(node.children())
            parms = {}
            for parm in node.parms():
                if expired():
                    return "incomplete:budget"
                try:
                    parms[parm.name()] = parm.rawValue()
                except hou.OperationFailed:
                    parms[parm.name()] = {"unread": True}
            flags = [
                getattr(node, flag, lambda: None)()
                for flag in ("isDisplayFlagSet", "isRenderFlagSet", "isBypassed")
            ]
            inputs = []
            for wire in node.inputConnections():
                source = wire.inputNode()
                inputs.append(
                    (
                        wire.inputIndex(),
                        source.path() if source is not None else "",
                        wire.outputIndex(),
                    )
                )
            # Leaf SOPs expose networkBoxes() but raise OperationFailed on access.
            network = getattr(node, "isNetwork", None)
            boxes = [
                (box.name(), box.comment(), sorted(item.path() for item in box.nodes()))
                for box in (
                    getattr(node, "networkBoxes", lambda: ())()
                    if network is None or network()
                    else ()
                )
            ]
            rows.append(
                (node.path(), node.type().name(), parms, sorted(inputs), flags, sorted(boxes))
            )
    payload = json.dumps(sorted(rows), sort_keys=True, separators=(",", ":"))
    return "incomplete:budget" if expired() else hashlib.sha256(payload.encode()).hexdigest()
