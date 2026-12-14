import base64
import hashlib
import json

import pytest
from fastmcp import Client, FastMCP

from houdini_mcp.art_review import register


@pytest.mark.asyncio
async def test_review_requires_bound_images(tmp_path, monkeypatch):
    monkeypatch.setenv("HOUDINI_ART_REVIEW", str(tmp_path))
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jR1kAAAAASUVORK5CYII="
    )
    for i in range(2):
        (tmp_path / f"view{i}.png").write_bytes(png)
    brief = {
        "brief": "polder",
        "criteria": ["silhouette"],
        "sha256": [hashlib.sha256(png).hexdigest()] * 2,
    }
    (tmp_path / "brief.json").write_text(json.dumps(brief))
    mcp = FastMCP("review")
    register(mcp)
    async with Client(mcp) as client:
        result = await client.call_tool("review_build", {})
        assert [item.type for item in result.content] == ["text", "image", "image"]
        assert "awaiting_independent_review" in result.content[0].text
        (tmp_path / "view1.png").write_bytes(png + b"changed")
        assert (await client.call_tool("review_build", {}, raise_on_error=False)).is_error
