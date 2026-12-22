"""Tracked ranges: one frame per UI callback; keep the active slot between frames."""

from ..errors import CompanionError
from ..observation import require_node
from ..registry import OperationSpec, PluginSpec
from .introspection import PATH, object_schema


def advance(ctx, job, path, start, end, cameras=None, resolution=640):
    total = end - start + 1
    if not 1 <= total <= 300:
        raise CompanionError("FRAMES", "Expected 1-300 consecutive frames")
    jid = job["job_id"]
    done = ctx.ledger.get(jid).get("progress", {}).get("completed", 0)
    frame = start + done
    progress = {"total": total, "completed": done, "current_frame": frame}
    ctx.ledger.progress(jid, progress)
    ctx.ledger.phase(jid, f"frame_{done + 1}_of_{total}")
    if cameras is None:
        node = require_node(ctx.hou, path)
        if not isinstance(node, ctx.hou.SopNode):
            raise CompanionError("SOP_REQUIRED", path)
        geo = node.geometryAtFrame(frame)
        if geo is None or node.errors():
            raise CompanionError(
                "COOK_FAILED", "; ".join(node.errors()) or "No geometry", frame=frame
            )
    else:
        if not done:
            ctx.call(
                "render.start",
                job,
                path=path,
                frames=list(range(start, end + 1)),
                cameras=cameras,
                resolution=resolution,
            )
        result = ctx.call("render.step", job, render_id=jid)
        if result.get("rendered_frame") != frame or result["completed"] != done + 1:
            raise CompanionError("INCOMPLETE_REVIEW", "Sequence changed; inspect render.status")
        progress.update(render_id=jid, manifest=result["manifest"])
    if ctx.ledger.scene_id != job["scene_id"]:
        raise CompanionError("STALE_SCENE", "Scene replaced during frame")
    progress.update(completed=done + 1, complete=done + 1 == total)
    ctx.ledger.progress(jid, progress)
    return progress


def plugin():
    frame = {"type": "integer", "minimum": -1000000, "maximum": 1000000}
    props = {"path": PATH, "start": frame, "end": frame}
    render = {
        **props,
        "cameras": {"type": "array", "items": PATH, "minItems": 1, "maxItems": 3},
        "resolution": {"type": "integer", "minimum": 128, "maximum": 1280},
    }
    return PluginSpec(
        "ranges",
        "0.1.0",
        (
            OperationSpec(
                "simulate_range",
                "read",
                object_schema(props, list(props)),
                advance,
                "Pull consecutive SOP cooks. No disk cache or automatic restart.",
            ),
            OperationSpec(
                "render_range",
                "artifacts",
                object_schema(render, [*props, "cameras"]),
                advance,
                "Render a cached or deterministic SOP through pinned render.step jobs.",
            ),
        ),
        requires=("render_sequence",),
    )
