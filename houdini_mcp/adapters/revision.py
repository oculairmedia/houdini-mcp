"""Conflict signature shared by local and remote Houdini sessions."""


def scene_revision(hou):
    import hashlib
    import json

    rows = []
    for path in ("/obj", "/mat", "/shop", "/stage", "/out"):
        root = hou.node(path)
        if root is None:
            continue
        stack = [root]
        while stack:
            node = stack.pop()
            stack.extend(node.children())
            parms = {}
            for parm in node.parms():
                try:
                    parms[parm.name()] = parm.rawValue()
                except hou.OperationFailed:
                    parms[parm.name()] = {"unread": True}
            flags = [
                getattr(node, flag, lambda: None)()
                for flag in ("isDisplayFlagSet", "isRenderFlagSet", "isBypassed")
            ]
            inputs = [item.path() if item is not None else None for item in node.inputs()]
            rows.append((node.path(), node.type().name(), parms, inputs, flags))
    payload = json.dumps(sorted(rows), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()
