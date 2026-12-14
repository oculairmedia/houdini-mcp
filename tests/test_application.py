"""Application-service orchestration used by MCP transports."""

from __future__ import annotations

from unittest.mock import AsyncMock, PropertyMock, patch

import pytest

from houdini_mcp import application


def test_execute_code_passes_settings_and_caps_response():
    raw = {"status": "success", "stdout": "x"}
    with (
        patch("houdini_mcp.application.tools.execute_code", return_value=raw) as execute,
        patch("houdini_mcp.application.apply_response_cap", return_value={"capped": True}) as cap,
    ):
        result = application.execute_code(
            "print(1)", True, 10, 20, 30, 40, False, True, "read-only", "h", 1
        )

    assert result == {"capped": True}
    execute.assert_called_once_with(
        code="print(1)",
        capture_diff=True,
        max_stdout_size=10,
        max_stderr_size=20,
        max_diff_nodes=30,
        timeout=40,
        allow_dangerous=False,
        allow_heavy_geometry=True,
        policy="read-only",
        host="h",
        port=1,
    )
    cap.assert_called_once_with(raw)


@pytest.mark.asyncio
async def test_geometry_summary_is_summarized_before_capping():
    raw = {"status": "success", "point_count": 1}
    summarized = {**raw, "ai_summary": "small"}
    with (
        patch("houdini_mcp.application.tools.get_geo_summary", return_value=raw) as read,
        patch("houdini_mcp.application.tools.should_summarize", return_value=False),
        patch(
            "houdini_mcp.application.tools.summarize_geometry",
            new=AsyncMock(return_value=summarized),
        ) as summarize,
        patch("houdini_mcp.application.apply_response_cap", side_effect=lambda value: value) as cap,
    ):
        result = await application.get_geo_summary("/obj/geo/sphere", 4, True, False, True, "h", 1)

    assert result == summarized
    read.assert_called_once_with("/obj/geo/sphere", 4, True, False, "h", 1, _defer_cap=True)
    summarize.assert_awaited_once_with(raw)
    cap.assert_called_once_with(summarized)


@pytest.mark.parametrize(
    "state,count,expected",
    [
        ("cooked", 0, "fail"),
        ("cooked", 1, "pass"),
        ("dirty", 2, "unknown"),
        ("cooked", None, "unknown"),
    ],
)
@pytest.mark.asyncio
async def test_geometry_expectations_survive_summary_and_cap(state, count, expected):
    raw = {"status": "success", "cook_state": state, "point_count": count, "primitive_count": 0}
    with (
        patch.object(application.tools, "get_geo_summary", return_value=raw),
        patch.object(
            application.tools,
            "summarize_geometry",
            new=AsyncMock(return_value={"status": "success", "message": "x" * 50000}),
        ),
    ):
        result = await application.get_geo_summary(
            "/obj/geo/out", 0, False, False, True, "h", 1, 1, 0
        )
    assert result["geometry_checks"]["point_count"]["state"] == expected
    assert result["geometry_checks"]["primitive_count"]["state"] == (
        "pass" if state == "cooked" else "unknown"
    )


@pytest.mark.parametrize(
    "size,state",
    [
        ([3, 4, 0], "fail"),
        ([3, 4, 0.1], "pass"),
        (None, "unknown"),
        ([3, 4, float("nan")], "unknown"),
    ],
)
@pytest.mark.asyncio
async def test_geometry_extent(size, state):
    raw = {
        "status": "success",
        "cook_state": "cooked",
        "point_count": 500,
        "bounding_box": {"size": size},
    }
    with patch.object(application.tools, "get_geo_summary", return_value=raw):
        result = await application.get_geo_summary(
            "/obj/g/out", 0, False, False, False, "h", 1, min_points=1, min_extent={"z": 0.1}
        )
    checks = result["geometry_checks"]
    assert set(checks) == {"point_count", "extent_z"}
    assert checks["point_count"]["state"] == "pass"
    assert checks["extent_z"]["state"] == state


@pytest.mark.asyncio
async def test_invalid_extents_never_read_geometry():
    with patch.object(application.tools, "get_geo_summary") as read:
        for constraint in ({"depth": 1}, {"x": -1}, {"z": float("inf")}):
            result = await application.get_geo_summary(
                "/obj/g/out", 0, False, False, False, "h", 1, min_extent=constraint
            )
            assert result["error"] == "invalid_input"
        read.assert_not_called()


@pytest.mark.asyncio
async def test_negative_minimum_refused_before_read():
    with patch.object(application.tools, "get_geo_summary") as read:
        result = await application.get_geo_summary(
            "/obj/geo/out", 0, False, False, False, "h", 1, -1
        )
    assert result["error"] == "invalid_input"
    read.assert_not_called()


@pytest.mark.asyncio
async def test_error_search_auto_summarizes_many_errors_before_capping():
    raw = {"status": "success", "error_count": 6}
    with (
        patch("houdini_mcp.application.tools.find_error_nodes", return_value=raw) as find,
        patch(
            "houdini_mcp.application.tools.summarize_errors",
            new=AsyncMock(return_value={**raw, "ai_summary": "triage"}),
        ) as summarize,
    ):
        result = await application.find_error_nodes("/obj", True, 20, False, "h", 1)

    assert result["ai_summary"] == "triage"
    find.assert_called_once_with("/obj", True, 20, "h", 1, _defer_cap=True)
    summarize.assert_awaited_once_with(raw)


def test_manage_cache_warmup_reports_failure_without_raising():
    with patch("houdini_mcp.application.ensure_connected", side_effect=RuntimeError("down")):
        result = application.manage_cache("warmup", "h", 1)

    assert result == {
        "status": "error",
        "action": "warmup",
        "message": "Failed to warm up caches: down",
    }


def test_manage_cache_warmup_reports_stale_table_as_error():
    node_cache = application.tools.node_type_cache
    with (
        patch("houdini_mcp.application.ensure_connected", return_value=object()),
        patch.object(node_cache, "get_all_types", return_value=[]),
        patch.object(node_cache, "is_stale", return_value=True),
        patch.object(
            type(node_cache), "last_refresh_error", new_callable=PropertyMock
        ) as last_error,
        patch.object(application.tools, "get_cache_stats", return_value={"node_types": {}}),
    ):
        last_error.return_value = "rpc down"
        result = application.manage_cache("warmup", "h", 1)

    assert result["status"] == "error"
    assert result["action"] == "warmup"
    assert result["stale"] is True
    assert "rpc down" in result["message"]
    assert "refresh failed" in result["message"]
    assert result["caches"] == {"node_types": {}}


def test_connection_status_reports_connection_failure():
    with (
        patch("houdini_mcp.application.is_connected", return_value=False),
        patch("houdini_mcp.application.ensure_connected", side_effect=RuntimeError("refused")),
    ):
        result = application.check_connection("h", 1)

    assert result == {"status": "disconnected", "host": "h", "port": 1, "error": "refused"}
