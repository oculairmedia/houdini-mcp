import json

import pytest
from fastmcp import Client

from houdini_mcp import server


@pytest.mark.asyncio
async def test_search_profile_discovers_and_calls_tools():
    async with Client(server.mcp) as client:
        assert {t.name for t in await client.list_tools()} == {
            "search_houdini_docs",
            "search_tools",
            "call_tool",
        }
        matches = await client.call_tool("search_tools", {"query": "create node"})
        assert "### create_node" in matches.content[0].text
        result = await client.call_tool(
            "call_tool", {"name": "get_summarization_status", "arguments": {}}
        )
        assert "enabled" in json.loads(result.content[0].text)
        status = await client.read_resource("houdini://docs/index")
        assert "status" in json.loads(status[0].text)


def test_invalid_settings_fail_closed():
    with pytest.raises(ValueError, match="MCP_TOOL_PROFILE"):
        server._new_server("invalid")
    with pytest.raises(ValueError, match="Streamable HTTP"):
        server.run_server(transport="sse")
