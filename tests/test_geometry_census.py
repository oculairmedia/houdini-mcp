import builtins
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastmcp import Client

from houdini_mcp import application, connection, server
from houdini_mcp.adapters.census import collect


@pytest.fixture
def geo(monkeypatch):
    frozen = Mock()
    frozen.intrinsicValue.side_effect = {
        "pointcount": 4,
        "primitivecount": 3,
        "vertexcount": 9,
    }.__getitem__
    attr = frozen.findPrimAttrib.return_value
    attr.size.return_value = 1
    attr.dataType.return_value = "String"
    attr.isArrayType.return_value = False
    frozen.primStringAttribValues.return_value = ("wood", "wood", "iron")
    source = Mock()
    source.freeze.return_value = frozen
    node = SimpleNamespace(geometry=lambda: source, errors=lambda: ())
    bad = SimpleNamespace(geometry=lambda: source, errors=lambda: ("failed",))
    hou = SimpleNamespace(
        SopNode=SimpleNamespace,
        attribData=SimpleNamespace(String="String"),
        node={"/a": node, "/bad": bad}.get,
    )
    monkeypatch.setattr(application, "ensure_connected", lambda *_: hou)
    monkeypatch.setattr(connection, "get_connection", lambda: SimpleNamespace(builtin=builtins))
    return frozen


def test_output_defect_and_repair(geo):
    required = {"stock": 2, "canvas": 1}
    geo.primStringAttribValues.return_value = ("stock", "stock", "stock")
    result = server.validate_output_completeness("/a", required)
    assert result["status"] == "fail"
    assert result["items"][0] == {
        "component": "canvas",
        "minimum": 1,
        "actual": 0,
        "status": "fail",
    }
    geo.primStringAttribValues.return_value = ("stock", "stock", "canvas")
    assert server.validate_output_completeness("/a", required)["status"] == "pass"
    assert server.validate_output_completeness("/a", {"stock": 3})["status"] == "fail"
    assert server.validate_output_completeness("/bad", required)["status"] == "unknown"
    geo.findPrimAttrib.return_value = None
    assert server.validate_output_completeness("/a", required)["status"] == "unknown"


@pytest.mark.parametrize("required", [{}, {"": 1}, {"stock": 0}, {"stock": True}])
def test_invalid_output_contract(required):
    with pytest.raises(ValueError):
        server.validate_output_completeness("/a", required)


def test_collect_order_and_failed_cooks(geo):
    hou = application.ensure_connected("localhost", 18811)
    paths = ("/missing", "/a", "/bad", "/a")
    rows = json.loads(collect(hou, paths, None))
    assert [row["node_path"] for row in rows] == list(paths)
    assert [row["status"] for row in rows] == ["error", "success", "error", "success"]
    geo.primStringAttribValues.assert_not_called()


def test_collect_shared_budget(geo):
    hou = application.ensure_connected("localhost", 18811)
    geo.intrinsicValue.side_effect = lambda key: 500001 if key == "primitivecount" else 1
    geo.primStringAttribValues.return_value = ("wood",) * 500001
    first, second = json.loads(collect(hou, ("/a", "/a"), "material"))
    assert first["counts_by_prim_attribute"] == {"material": {"wood": 500001}}
    assert "one million" in second["message"]
    geo.primStringAttribValues.assert_called_once_with("material")


@pytest.mark.parametrize(
    "values",
    [
        ("wood",),
        ("x" * 513,),
        tuple(map(str, range(129))),
        tuple(chr(i) * 500 for i in range(65, 85)),
    ],
)
def test_collect_rejects_invalid_census(geo, values):
    hou = application.ensure_connected("localhost", 18811)
    if values == ("wood",):
        geo.findPrimAttrib.return_value = None
    geo.intrinsicValue.side_effect = lambda _key: len(values)
    geo.primStringAttribValues.return_value = values
    (row,) = json.loads(collect(hou, ("/a",), "material"))
    assert row["status"] == "error"
    assert "counts_by_prim_attribute" not in row


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", ["full", "search"])
async def test_census_transport(geo, profile):
    mcp = server._new_server(profile)
    mcp.tool(server.get_geo_summary)
    args = {"node_paths": ["/a", "/bad", "/missing"], "counts_by_prim_attribute": "material"}
    async with Client(mcp) as client:
        if profile == "full":
            result = await client.call_tool("get_geo_summary", args)
        else:
            result = await client.call_tool(
                "call_tool", {"name": "get_geo_summary", "arguments": args}
            )

    report = json.loads(result.content[0].text)
    assert report["status"] == "partial"
    ok, bad, missing = report["nodes"]
    assert ok["counts_by_prim_attribute"] == {"material": {"wood": 2, "iron": 1}}
    assert ok["primitive_count"] == 3
    assert bad["status"] == missing["status"] == "error"
    geo.primStringAttribValues.assert_called_once_with("material")


@pytest.mark.asyncio
async def test_large_census_preserves_ordered_prefix(geo, monkeypatch):
    from houdini_mcp.core.responses import DEFAULT_RESPONSE_CAP_BYTES

    paths = [f"/obj/geo{i}" for i in range(64)]
    rows = [
        {
            "node_path": path,
            "status": "success",
            "counts_by_prim_attribute": {"mat": {"x" * 500: 3}},
        }
        for path in paths
    ]
    monkeypatch.setattr("houdini_mcp.adapters.census.census", lambda *_: rows)
    report = await server.get_geo_summary(node_paths=paths, counts_by_prim_attribute="mat")
    assert len(json.dumps(report).encode()) <= DEFAULT_RESPONSE_CAP_BYTES
    assert report["nodes_truncated"] is True
    assert report["nodes_original_count"] == len(paths)
    count = report["nodes_preserved_count"]
    assert 0 < count < len(paths)
    assert report["nodes"] == rows[:count]


@pytest.mark.asyncio
async def test_single_histogram_guidance():
    with pytest.raises(ValueError, match=r"node_paths=\[path\] instead of node_path"):
        await server.get_geo_summary(node_path="/a", counts_by_prim_attribute="material")


@pytest.mark.asyncio
async def test_census_limits(geo):
    assert (await server.get_geo_summary(node_paths=["/a"]))["status"] == "success"
    geo.primStringAttribValues.assert_not_called()
    for args in (
        {},
        {"node_paths": []},
        {"node_paths": ["/a"] * 65},
        {"node_paths": ["/a"], "summarize": True},
        {"node_paths": ["/a"], "counts_by_prim_attribute": " "},
    ):
        with pytest.raises(ValueError):
            await server.get_geo_summary(**args)
    geo.primStringAttribValues.return_value = ("incomplete",)
    result = await server.get_geo_summary(node_paths=["/a"], counts_by_prim_attribute="mat")
    assert result["status"] == "error"
