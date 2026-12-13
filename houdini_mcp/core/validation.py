"""Pure validation rules shared by every tool boundary."""

from __future__ import annotations

import inspect
import math
from collections.abc import Callable

_MAX_DEPTH = 8


def _first_non_finite(value: object, path: str, depth: int) -> str | None:
    """Return the path of the first NaN/±Infinity float inside ``value``, if any."""
    if depth > _MAX_DEPTH or isinstance(value, bool):
        return None  # bool is an int subclass and always finite
    if isinstance(value, float):
        return None if math.isfinite(value) else path
    if isinstance(value, (list, tuple)):
        for i, item in enumerate(value):
            found = _first_non_finite(item, f"{path}[{i}]", depth + 1)
            if found is not None:
                return found
    elif isinstance(value, dict):
        for key, item in value.items():
            found = _first_non_finite(item, f"{path}[{key!r}]", depth + 1)
            if found is not None:
                return found
    return None


def non_finite_argument(func: Callable, args: tuple, kwargs: dict) -> str | None:
    """Locate the first NaN or ±Infinity float in the call's arguments, if any.

    Every tool passes through ``handle_connection_errors``, so this is the
    single place numeric arguments are checked before any ``hou`` call. A bare
    argument is reported by name (``"x"``); a float inside a list, tuple or
    dict is reported by path (``"value[0]"``, ``"settings['spp']"``). Containers
    are inspected to a depth of 8; anything deeper is left alone. ``bool`` is an
    ``int`` subclass and always finite, so it is skipped. Other values (strings,
    None, objects) are left to the tool's own validation.
    """
    try:
        bound = inspect.signature(func).bind(*args, **kwargs)
    except (TypeError, ValueError):
        return None  # signature mismatch is the tool's own error to report
    bound.apply_defaults()
    for name, value in bound.arguments.items():
        found = _first_non_finite(value, name, 0)
        if found is not None:
            return found
    return None
