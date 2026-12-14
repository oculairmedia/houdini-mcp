"""Offline dispatch coverage: no Houdini or listener required."""

import sys
from types import SimpleNamespace

import pytest

from scripts import verify_companion as cli


def test_help_is_offline(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--help"])
    assert exc.value.code == 0
    assert "workflow" in capsys.readouterr().out


@pytest.mark.parametrize("suite", cli.SUITES)
def test_dispatch_preserves_arguments(monkeypatch, suite):
    seen = []
    module = SimpleNamespace(
        __file__="fixture.py",
        main=lambda: seen.append(list(sys.argv)),
        run=lambda directory: seen.append(directory),
    )
    monkeypatch.setattr(cli.importlib, "import_module", lambda _name: module)
    previous = sys.argv
    cli.main([suite, "evidence"])
    assert sys.argv is previous
    assert seen == (["evidence"] if suite == "review_regressions" else [["fixture.py", "evidence"]])


def test_ledger_receipt():
    finished = []
    ledger = SimpleNamespace(
        session_id="session",
        scene_id="scene",
        submit=lambda _request: {"job_id": "job"},
        take=lambda: {"job_id": "job"},
        finish=lambda job_id, **receipt: finished.append((job_id, receipt)),
    )
    assert cli.ledger_call(ledger, SimpleNamespace(execute=lambda _job: 42), "inspect") == 42
    assert finished == [("job", {"result": 42})]


def test_ledger_failure_records_error_before_propagating():
    finished = []
    ledger = SimpleNamespace(
        session_id="session",
        scene_id="scene",
        submit=lambda _request: {"job_id": "job"},
        take=lambda: {"job_id": "job"},
        finish=lambda job_id, **receipt: finished.append((job_id, receipt)),
    )

    def fail(_job):
        raise ValueError("fixture failure")

    with pytest.raises(ValueError, match="fixture failure"):
        cli.ledger_call(ledger, SimpleNamespace(execute=fail), "inspect")
    assert finished == [("job", {"error": {"code": "ValueError", "message": "fixture failure"}})]
