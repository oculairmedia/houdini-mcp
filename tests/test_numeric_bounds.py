"""No tool accepts NaN or Infinity for a numeric argument (houdini-mcp-kik).

Behavior ported from brandon-fryslie/houdini-mcp#102. The guard lives in
``handle_connection_errors``, which wraps every tool, so a single sweep over
the real tool functions proves the whole surface rather than one tool at a
time.
"""

from __future__ import annotations

import inspect
import math

import pytest


def _is_guarded_tool(func) -> bool:
    """True only for functions wrapped by handle_connection_errors.

    The guard is installed by that decorator, so only those functions carry
    the contract; helper classes and ensure_connected are out of scope.
    """
    return getattr(func, "_houdini_guarded", False) is True


def _numeric_tool_parameters():
    """(tool, parameter) for every int/float parameter every guarded tool declares."""
    import houdini_mcp.tools as tools

    seen = set()
    for name in dir(tools):
        func = getattr(tools, name)
        if not callable(func) or name.startswith("_") or id(func) in seen:
            continue
        if not _is_guarded_tool(func):
            continue
        seen.add(id(func))
        try:
            sig = inspect.signature(func)
        except (TypeError, ValueError):
            continue
        for pname, param in sig.parameters.items():
            if param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
                continue
            ann = param.annotation
            if ann in (int, float) or ann in ("int", "float"):
                # host/port are connection parameters, not user-facing numbers;
                # a NaN there is a connection error, not an input-contract one.
                if pname in ("host", "port"):
                    continue
                yield pytest.param(func, pname, id=f"{name}-{pname}")


@pytest.mark.parametrize("func,param", _numeric_tool_parameters())
@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf], ids=["nan", "inf", "-inf"])
def test_tool_refuses_non_finite_number(func, param, bad):
    """A NaN/inf value is refused before the tool body runs."""
    kwargs = {param: bad}
    # host/port are required positionally in some tools; give them a value
    # so the only invalid argument is the one under test.
    sig = inspect.signature(func)
    for required in sig.parameters.values():
        if required.name == param:
            continue
        if required.default is inspect.Parameter.empty and required.name not in kwargs:
            kwargs[required.name] = None if required.annotation not in (int, float) else 0

    result = func(**kwargs)

    assert result["status"] == "error"
    assert result["error"] == "invalid_input"
    assert result["parameter"] == param
    assert "finite" in result["message"]


def test_guard_ignores_bool_and_strings():
    """bool is an int subclass but always finite; strings are not numbers."""
    from houdini_mcp.tools._common import _non_finite_argument

    def tool(a: float, flag: bool = True, label: str = "x") -> dict:
        return {}

    assert _non_finite_argument(tool, (), {"a": 1.0, "flag": True, "label": "x"}) is None
    assert _non_finite_argument(tool, (), {"a": math.nan}) == "a"


def test_guard_reports_first_offender_only():
    from houdini_mcp.tools._common import _non_finite_argument

    def tool(x: float, y: float) -> dict:
        return {}

    assert _non_finite_argument(tool, (), {"x": math.inf, "y": math.nan}) == "x"


def test_guard_skips_signature_mismatch():
    """A TypeError from binding is the tool's own error, not a guard verdict."""
    from houdini_mcp.tools._common import _non_finite_argument

    def tool(a: float) -> dict:
        return {}

    assert _non_finite_argument(tool, (), {"nope": math.nan}) is None
