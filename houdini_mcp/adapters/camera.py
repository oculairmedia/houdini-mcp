"""Capture an existing OBJ camera on the remote Houdini host."""

import inspect

from ..core.camera import MAX_BYTES


def capture_camera(hou, modules, camera_path, frame, resolution, backfacecull=True):
    # Keep cleanup on the host even when the requesting client disconnects.
    ns = modules.builtins.dict()
    modules.builtins.exec(inspect.getsource(_capture), ns)
    return ns["_capture"](hou, camera_path, frame, *resolution, MAX_BYTES, backfacecull)


def _capture(hou, camera_path, frame, width, height, limit, backfacecull=True):
    import os
    import tempfile

    camera = hou.node(camera_path)
    if (
        camera is None
        or camera.path() != camera_path
        or camera.type().name() != "cam"
        or camera.type().category() != hou.objNodeTypeCategory()
    ):
        raise ValueError(f"Expected an existing OBJ camera at {camera_path}")
    out = hou.node("/out")
    if out is None:
        raise ValueError("Missing /out context")
    with tempfile.TemporaryDirectory() as directory:
        path = os.path.join(directory, "capture.png").replace("\\", "/")
        with hou.undos.disabler():
            rop = out.createNode("opengl")
            try:
                rop.parm("trange").set(0)
                culling = rop.parm("backfacecull")
                culling.set(int(backfacecull))
                if culling.evalAsInt() != int(backfacecull):
                    raise ValueError("OpenGL backface culling mismatch")
                binding = rop.parm("camera")
                binding.set(camera_path)
                resolved = binding.evalAsNode()
                if resolved is None or resolved.path() != camera_path:
                    raise ValueError("OpenGL camera binding failed")
                rop.parm("picture").set(path)
                rop.parm("tres").set(True)
                rop.parm("res1").set(width)
                rop.parm("res2").set(height)
                if rop.parm("picture").evalAsString() != path:
                    raise ValueError("OpenGL output path mismatch")
                rop.render(frame_range=(frame, frame), ignore_inputs=True)
                errors = tuple(rop.errors())
                if errors:
                    raise RuntimeError("; ".join(errors))
                with open(path, "rb") as stream:
                    return stream.read(limit + 1)
            finally:
                rop.destroy()
