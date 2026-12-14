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
