"""Unified companion verification dispatch; help never connects to Houdini."""

import argparse
import importlib
import sys
import uuid
from pathlib import Path

SUITES = (
    "live",
    "iteration",
    "temporal",
    "plugins_live",
    "service",
    "workflow",
    "review_regressions",
)


def bootstrap():
    root = str(Path(__file__).resolve().parent.parent)
    if root not in sys.path:
        sys.path.insert(0, root)


def ledger_call(ledger, ctx, operation, **params):
    from houdini_companion.errors import CompanionError

    submitted = ledger.submit(
        {
            "version": 1,
            "session_id": ledger.session_id,
            "scene_id": ledger.scene_id,
            "request_id": uuid.uuid4().hex,
            "operation": operation,
            "params": params,
        }
    )
    job = ledger.take()
    assert job["job_id"] == submitted["job_id"]
    try:
        result = ctx.execute(job)
    except CompanionError as exc:
        ledger.finish(job["job_id"], error=exc.as_dict())
        raise
    except Exception as exc:
        ledger.finish(job["job_id"], error={"code": type(exc).__name__, "message": str(exc)})
        raise
    ledger.finish(job["job_id"], result=result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", choices=SUITES)
    args, remaining = parser.parse_known_args(argv)
    if args.suite == "review_regressions" and len(remaining) != 1:
        parser.error("review_regressions requires an evidence directory")
    bootstrap()
    module = importlib.import_module("scripts.verify_companion_" + args.suite)
    previous = sys.argv
    try:
        sys.argv = [module.__file__, *remaining]
        if args.suite == "review_regressions":
            return module.run(remaining[0])
        return module.main()
    finally:
        sys.argv = previous


if __name__ == "__main__":
    main()
