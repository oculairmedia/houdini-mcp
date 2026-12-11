"""Node type cache must never present a failed load as a valid empty answer.

Regression for houdini-mcp-2xu (fork brandon-fryslie/houdini-mcp#51): a
populate exception used to be caught, logged, and the cache marked valid with
zero entries, so ``list_node_types`` reported "no node types" as a success for
the whole TTL window and hid a transient Houdini failure.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from houdini_mcp.tools import cache as cache_module
from houdini_mcp.tools.cache import node_type_cache


@pytest.fixture
def fresh_cache() -> None:
    """Give each test an empty, invalid node type cache."""
    with node_type_cache._lock:
        node_type_cache._all_types = []
        node_type_cache._by_category = {}
        node_type_cache._categories = []
        node_type_cache._valid = False
        node_type_cache._needs_refresh = False
        node_type_cache._last_refresh_error = None
    yield
    with node_type_cache._lock:
        node_type_cache._all_types = []
        node_type_cache._by_category = {}
        node_type_cache._categories = []
        node_type_cache._valid = False
        node_type_cache._needs_refresh = False
        node_type_cache._last_refresh_error = None


def _failing_populate(exc: Exception):
    def _fail(self, hou):
        raise exc

    return _fail


def _fake_populate(types: list[dict[str, str]]):
    def _ok(self, hou):
        self._all_types = types
        self._by_category = {t["category"]: [t] for t in types}
        self._categories = sorted({t["category"] for t in types})
        self._valid = True
        self._needs_refresh = False
        self._last_refresh_error = None
        self._stats.entry_count = len(types)

    return _ok


SPHERE = {"category": "Sop", "name": "sphere", "description": "Sphere"}


class TestFailedLoadIsNotCached:
    def test_first_load_failure_raises_and_leaves_cache_invalid(self, fresh_cache):
        with (
            patch.object(
                cache_module.NodeTypeCache, "_populate", _failing_populate(RuntimeError("rpc down"))
            ),
            pytest.raises(RuntimeError, match="rpc down"),
        ):
            node_type_cache.get_all_types(hou=None)

        assert node_type_cache.is_valid() is False
        assert node_type_cache._all_types == []

    def test_next_call_retries_after_failure(self, fresh_cache):
        # First attempt fails, second succeeds: the failure must not be sticky.
        with (
            patch.object(
                cache_module.NodeTypeCache, "_populate", _failing_populate(RuntimeError("rpc down"))
            ),
            pytest.raises(RuntimeError),
        ):
            node_type_cache.get_all_types(hou=None)

        with patch.object(cache_module.NodeTypeCache, "_populate", _fake_populate([SPHERE])):
            result = node_type_cache.get_all_types(hou=None)

        assert result == [SPHERE]
        assert node_type_cache.is_valid() is True

    def test_invalidated_cache_retries_refresh_on_every_call_until_it_succeeds(self, fresh_cache):
        with patch.object(cache_module.NodeTypeCache, "_populate", _fake_populate([SPHERE])):
            node_type_cache.get_all_types(hou=None)

        node_type_cache.invalidate()
        calls = {"n": 0}
        failing = _failing_populate(RuntimeError("rpc down"))

        def counting_fail(self, hou):
            calls["n"] += 1
            failing(self, hou)

        with patch.object(cache_module.NodeTypeCache, "_populate", counting_fail):
            assert node_type_cache.get_all_types(hou=None) == [SPHERE]
            assert node_type_cache.get_all_types(hou=None) == [SPHERE]
        assert calls["n"] == 2
        assert node_type_cache.is_stale() is True

        box = {"category": "Sop", "name": "box", "description": "Box"}
        ok = _fake_populate([SPHERE, box])

        def counting_ok(self, hou):
            calls["n"] += 1
            ok(self, hou)

        with patch.object(cache_module.NodeTypeCache, "_populate", counting_ok):
            assert node_type_cache.get_all_types(hou=None) == [SPHERE, box]
        assert calls["n"] == 3
        assert node_type_cache.is_stale() is False
        assert node_type_cache.last_refresh_error is None

        # Fresh again: a further call is a plain hit with no refresh.
        with patch.object(cache_module.NodeTypeCache, "_populate", counting_ok):
            node_type_cache.get_all_types(hou=None)
        assert calls["n"] == 3

    def test_filter_types_still_returns_stale_entries_while_stale(self, fresh_cache):
        with patch.object(cache_module.NodeTypeCache, "_populate", _fake_populate([SPHERE])):
            node_type_cache.get_all_types(hou=None)

        node_type_cache.invalidate()
        with patch.object(
            cache_module.NodeTypeCache, "_populate", _failing_populate(RuntimeError("rpc down"))
        ):
            node_type_cache.get_all_types(hou=None)

        assert node_type_cache.is_stale() is True
        types, total, has_more = node_type_cache.filter_types()
        assert types == [SPHERE]
        assert total == 1
        assert has_more is False


class TestStaleTableIsServedOnRefreshFailure:
    def test_prior_valid_table_survives_a_failed_refresh(self, fresh_cache):
        with patch.object(cache_module.NodeTypeCache, "_populate", _fake_populate([SPHERE])):
            node_type_cache.get_all_types(hou=None)

        # Expire the cache so the next call attempts a refresh, which fails.
        node_type_cache._valid = False
        with patch.object(
            cache_module.NodeTypeCache, "_populate", _failing_populate(RuntimeError("rpc down"))
        ):
            result = node_type_cache.get_all_types(hou=None)  # must not raise

        assert result == [SPHERE]
        assert node_type_cache.is_valid() is True
        assert node_type_cache.is_stale() is True
        assert node_type_cache.last_refresh_error == "rpc down"


class TestListNodeTypesSurfacesFailure:
    def test_list_node_types_reports_error_when_no_table_available(self, fresh_cache):
        from houdini_mcp.tools import list_node_types

        with (
            patch.object(
                cache_module.NodeTypeCache, "_populate", _failing_populate(RuntimeError("rpc down"))
            ),
            patch("houdini_mcp.tools.nodes.ensure_connected", return_value=object()),
        ):
            result = list_node_types(None, host="localhost", port=18811)

        assert result["status"] == "error"
        assert "rpc down" in result["error"]
        assert "node_types" not in result

    def test_list_node_types_succeeds_on_stale_table(self, fresh_cache):
        from houdini_mcp.tools import list_node_types

        with patch.object(cache_module.NodeTypeCache, "_populate", _fake_populate([SPHERE])):
            node_type_cache.get_all_types(hou=None)
        node_type_cache._valid = False

        with (
            patch.object(
                cache_module.NodeTypeCache, "_populate", _failing_populate(RuntimeError("rpc down"))
            ),
            patch("houdini_mcp.tools.nodes.ensure_connected", return_value=object()),
        ):
            result = list_node_types(None, host="localhost", port=18811)

        assert result["status"] == "success"
        assert result["count"] == 1
        assert result["node_types"][0]["name"] == "sphere"


class _FakeType:
    def __init__(self, description: str | Exception):
        self._description = description

    def description(self) -> str:
        if isinstance(self._description, Exception):
            raise self._description
        return self._description


class _FakeCategory:
    def __init__(self, types: dict[str, _FakeType] | Exception):
        self._types = types

    def nodeTypes(self) -> dict[str, _FakeType]:  # noqa: N802 - mirrors hou API
        if isinstance(self._types, Exception):
            raise self._types
        return self._types


class _FakeHou:
    def __init__(self, categories: dict[str, _FakeCategory]):
        self._categories = categories

    def nodeTypeCategories(self) -> dict[str, _FakeCategory]:  # noqa: N802 - mirrors hou API
        return self._categories


def _partial_failure_hou() -> _FakeHou:
    return _FakeHou(
        {
            "Object": _FakeCategory({"geo": _FakeType("Geometry")}),
            "Sop": _FakeCategory(RuntimeError("rpc lost")),
        }
    )


class TestPartialStandardPopulationIsAFailedRefresh:
    def test_partial_load_keeps_the_previous_table_and_stays_stale(self, fresh_cache):
        with patch.object(cache_module.NodeTypeCache, "_populate", _fake_populate([SPHERE])):
            node_type_cache.get_all_types(hou=None)
        node_type_cache.invalidate()

        with patch.object(cache_module.NodeTypeCache, "_populate_fast", return_value=([], {}, [])):
            result = node_type_cache.get_all_types(hou=_partial_failure_hou())

        assert result == [SPHERE]
        assert node_type_cache.is_stale() is True
        assert "rpc lost" in (node_type_cache.last_refresh_error or "")
        assert node_type_cache._all_types == [SPHERE]

    def test_partial_load_with_no_previous_table_raises(self, fresh_cache):
        with (
            patch.object(cache_module.NodeTypeCache, "_populate_fast", return_value=([], {}, [])),
            pytest.raises(RuntimeError, match="rpc lost"),
        ):
            node_type_cache.get_all_types(hou=_partial_failure_hou())

        assert node_type_cache.is_valid() is False

    def test_missing_description_is_tolerated(self, fresh_cache):
        hou = _FakeHou(
            {
                "Sop": _FakeCategory(
                    {
                        "sphere": _FakeType(RuntimeError("no description")),
                        "box": _FakeType("Box"),
                    }
                )
            }
        )

        with patch.object(cache_module.NodeTypeCache, "_populate_fast", return_value=([], {}, [])):
            result = node_type_cache.get_all_types(hou=hou)

        assert {"category": "Sop", "name": "sphere", "description": ""} in result
        assert {"category": "Sop", "name": "box", "description": "Box"} in result
        assert node_type_cache.is_valid() is True
        assert node_type_cache.is_stale() is False


class TestCacheStatsAndInvalidation:
    def test_stats_report_only_the_node_type_cache(self):
        assert set(cache_module.get_cache_stats()) == {"node_types"}

    def test_invalidate_all_caches_invalidates_the_node_type_cache(self, fresh_cache):
        with patch.object(cache_module.NodeTypeCache, "_populate", _fake_populate([SPHERE])):
            node_type_cache.get_all_types(hou=None)
        assert node_type_cache.is_valid() is True

        cache_module.invalidate_all_caches()

        assert node_type_cache.is_valid() is False
