"""Run inside a disposable Houdini session only. May mark the HIP dirty."""


def benchmark(hou, count=48, strategy="create"):
    """Measure Null SOP construction and teardown; never clear history or save."""
    import time
    import uuid

    if strategy not in ("create", "manual", "copy") or not 1 <= count <= 2000:
        raise ValueError("Expected create/manual/copy and 1-2000 nodes")
    root = hou.node("/obj")
    if root.children() or hou.undos.redoLabels():
        raise RuntimeError("Use a disposable empty scene without redo history")
    mode = hou.updateModeSetting()
    history = tuple(hou.undos.undoLabels())
    manual = strategy == "manual" and mode != hou.updateMode.Manual
    parent = None
    with hou.undos.disabler():
        try:
            if manual:
                hou.setUpdateMode(hou.updateMode.Manual)
            parent = root.createNode("geo", "mcp_bench_" + uuid.uuid4().hex, run_init_scripts=False)
            start = time.perf_counter()
            if strategy == "copy":
                pool = [parent.createNode("null", run_init_scripts=False)]
                while len(pool) < count:
                    batch = tuple(pool[: count - len(pool)])
                    copies = parent.copyItems(batch)
                    if len(copies) != len(batch):
                        raise RuntimeError("Incomplete copy batch")
                    pool.extend(copies)
            else:
                for _ in range(count):
                    parent.createNode("null", run_init_scripts=False)
            elapsed = time.perf_counter() - start
            if len(parent.children()) != count:
                raise RuntimeError("Unexpected node count")
        finally:
            try:
                if parent is not None:
                    start = time.perf_counter()
                    parent.destroy()
                    cleanup = time.perf_counter() - start
            finally:
                if manual:
                    hou.setUpdateMode(mode)
    if root.children() or hou.updateModeSetting() != mode:
        raise RuntimeError("Scene cleanup or update mode restoration failed")
    if tuple(hou.undos.undoLabels()) != history or hou.undos.redoLabels():
        raise RuntimeError("Undo or redo history changed")
    return {
        "strategy": strategy,
        "nodes": count,
        "create_ms": elapsed * 1000,
        "destroy_ms": cleanup * 1000,
    }
