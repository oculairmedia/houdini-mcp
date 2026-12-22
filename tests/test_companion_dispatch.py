"""Offline request lifecycle contracts. No HTTP server or Houdini session."""

import json
from unittest.mock import Mock

import pytest

from houdini_companion.errors import CompanionError
from houdini_companion.runtime import Runtime
from tests.test_companion_core import request


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("HOUDINI_COMPANION_HOME", str(tmp_path))
    monkeypatch.delenv("HOUDINI_COMPANION_PLUGINS", raising=False)
    hou = Mock()
    hou.applicationVersionString.return_value = "fixture"
    hou.isUIAvailable.return_value = False
    hou.ropNodeTypeCategory.return_value.nodeTypes.return_value = {}
    return Runtime(hou, 0)


def submit_range(runtime, operation="simulate_range", **extra):
    params = {"path": "/obj/cloth", "start": 1, "end": 3, **extra}
    return runtime.ledger.submit(request(runtime.ledger, operation=operation, params=params))[
        "job_id"
    ]


def test_range_progress_and_cancel(runtime):
    h = runtime.hou
    h.SopNode = Mock
    node = h.node.return_value
    node.errors.return_value = ()
    jid = submit_range(runtime)
    runtime.tick()
    assert runtime.ledger.get(jid)["progress"]["completed"] == 1
    assert submit_range(runtime) == jid
    assert runtime.ledger.cancel(jid)["state"] == "running"
    runtime.tick()
    assert runtime.ledger.get(jid)["state"] == "cancelled"
    node.geometryAtFrame.assert_called_once_with(1)


def test_simulation_pulls_each_frame(runtime):
    runtime.hou.SopNode = Mock
    node = runtime.hou.node.return_value
    node.errors.return_value = ()
    jid = submit_range(runtime)
    for _ in range(3):
        runtime.tick()
    assert runtime.ledger.get(jid)["state"] == "succeeded"
    assert [c.args for c in node.geometryAtFrame.call_args_list] == [(1,), (2,), (3,)]


def test_no_implicit_simulation_resume(runtime):
    with pytest.raises(CompanionError):
        submit_range(runtime, resume=True)


def test_render_continuation_refuses_replaced_scene(runtime):
    runtime.operations.call = Mock(
        side_effect=[{}, {"completed": 1, "rendered_frame": 1, "manifest": "manifest"}]
    )
    jid = submit_range(runtime, "render_range", cameras=["/obj/cam"])
    runtime.tick()
    assert runtime.ledger.get(jid)["progress"]["render_id"] == jid
    runtime.ledger.new_scene()
    runtime.tick()
    assert runtime.ledger.get(jid)["error"]["code"] == "STALE_SCENE"
    assert runtime.operations.call.call_count == 2


@pytest.mark.parametrize("seconds", [True, -1, 1.01, float("nan"), "1"])
def test_invalid_wait_never_submits(runtime, seconds):
    with pytest.raises(CompanionError, match="wait_seconds"):
        runtime.handle(
            {"action": "submit_wait", "request": request(runtime.ledger), "wait_seconds": seconds}
        )
    assert runtime.handle({"action": "jobs"}) == []


def test_wait_failure_does_not_leak_capacity_or_duplicate_job(runtime, monkeypatch):
    payload = {"action": "submit_wait", "request": request(runtime.ledger), "wait_seconds": 1}
    wait = Mock(side_effect=TimeoutError("late"))
    monkeypatch.setattr(runtime.ledger, "wait", wait)
    for _ in range(3):
        with pytest.raises(TimeoutError):
            runtime.handle(payload)
    jobs = runtime.handle({"action": "jobs"})
    assert len(jobs) == 1
    jid = jobs[0]["job_id"]
    assert runtime.handle({"action": "cancel", "job_id": jid})["state"] == "cancelled"
    assert runtime.ledger.take() is None


@pytest.mark.parametrize("state", ["queued", "running"])
def test_archived_work_is_interrupted_not_replayed(runtime, state):
    jid = "a" * 32
    folder = runtime.ledger.root.parent / "previous" / jid
    folder.mkdir(parents=True)
    (folder / "job.json").write_text(
        json.dumps({"job_id": jid, "state": state, "result": {"value": 1}})
    )
    job = runtime.handle({"action": "wait_job", "job_id": jid, "wait_seconds": 1})
    assert job["archived"] and job["result"]["stale"]
    assert job["state"] == "interrupted" and job["error"]["code"] == "SESSION_ENDED"
    assert runtime.ledger.take() is None


def test_stop_refuses_active_job_then_blocks_submissions(runtime):
    runtime.handle({"action": "submit", "request": request(runtime.ledger)})
    job = runtime.ledger.take()
    with pytest.raises(CompanionError, match="active operation"):
        runtime.handle({"action": "stop"})
    assert not runtime.stopping
    runtime.ledger.finish(job["job_id"], result={})
    assert runtime.handle({"action": "stop"}) == {"stopping": True}
    with pytest.raises(CompanionError):
        runtime.handle({"action": "submit", "request": request(runtime.ledger, "next")})
