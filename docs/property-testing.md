# Property testing and replay

`Nightly Properties` runs on Linux (Python 3.11) nightly at 03:23 UTC and via
GitHub Actions **Run workflow**. It has no push or pull-request trigger, so it
adds no PR jobs. Scheduled workflows run the default branch; manual runs use
the selected ref. No Houdini installation, Windows runner, or live server is
required: the tests use pure logic and mocked Houdini interfaces.

The three jobs append lane 1, 2 or 3 to the workflow run number for fresh seeds with
fail-fast disabled. Each pytest process has a 600-second wall-clock limit and
each job a 15-minute limit including installation. Dependencies are installed
from `.[dev]`, matching the project's development dependency declarations.

## Local replay

Use the failing artifact's commit, Python version, and seed in a disposable
checkout and existing development environment (or install `.[dev]` in a venv):

```bash
python -m pip install -e '.[dev]'
timeout 600 python -m pytest tests/test_ws_client.py tests/test_execute_code_safety.py tests/test_help_properties.py tests/test_transport_properties.py --no-cov -q --hypothesis-seed=104729
```

Repeat the exact command to replay the generated sequence. Keep the Python,
Hypothesis, pytest and project versions identical for reliable replay; dependency
ranges are not a lockfile, so a later installation can change generation.
Use `python -m pip freeze` locally to record versions when investigating.
Hypothesis may print a `@reproduce_failure(...)` blob on failure; use it only
with the corresponding Hypothesis version, and remove temporary decorators
before submitting a fix. Reduce to a single failing node ID after reproduction.

The workflow deliberately does not claim an increased example count via an
environment variable or profile: explicit `@settings` in `test_ws_client.py`
(two 200-example properties and state-machine settings) and
`test_execute_code_safety.py` (75-example properties) take precedence over
profile defaults. Multiple seeds expand sampling without changing those limits.
The help properties exercise output budgets and prefixes with mocked readers.

## Failure evidence and privacy

Only failing jobs upload `property-replay-<seed>` for seven days. Its
`replay.txt` contains commit, Python version, seed and exit code; exit 124 means
the process hit the wall-clock timeout. Raw pytest output is redirected to an
ephemeral runner file, never printed or uploaded. Generated inputs, tracebacks,
environment dumps, Hypothesis databases and reproduction blobs are intentionally
excluded because they can contain sensitive content. This allowlist is stronger
than attempting to redact arbitrary generated strings. Install failures have
normal package-manager logs but no replay artifact. Reproduce locally to inspect
the failure, sanitize any excerpt before sharing it, and add a deterministic
regression test after fixing the defect.
