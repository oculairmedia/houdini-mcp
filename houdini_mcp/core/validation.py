"""Pure validation rules shared by every tool boundary."""

from __future__ import annotations

import inspect
import math
from collections.abc import Callable


def non_finite_argument(func: Callable, args: tuple, kwargs: dict) -> str | None:
    """Name the first float/int argument that is NaN or ±Infinity, if any.

    Every tool passes through ``handle_connection_errors``, so this is the
    single place numeric arguments are checked before any ``hou`` call. ``bool``
    is an ``int`` subclass and always finite, so it is skipped. Values that are
    not numbers (strings, lists, None) are left to the tool's own validation.
    """
    try:
        bound = inspect.signature(func).bind(*args, **kwargs)
    except (TypeError, ValueError):
        return None  # signature mismatch is the tool's own error to report
    bound.apply_defaults()
    for name, value in bound.arguments.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if isinstance(value, float) and not math.isfinite(value):
            return name
    return None
