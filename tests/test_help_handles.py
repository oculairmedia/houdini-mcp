import json
import zipfile

import pytest
from fastmcp import Client

from houdini_mcp import local_help, server


@pytest.mark.asyncio
async def test_same_version_rebuild_invalidates_changed_page(tmp_path, monkeypatch):
    index = tmp_path / "index"
    monkeypatch.setattr(local_help, "INDEX", index)

    def publish(text):
        for name in local_help.ARCHIVES:
            with zipfile.ZipFile(tmp_path / (name + ".zip"), "w") as archive:
                archive.writestr("sop/box.txt", text)
        local_help.build(tmp_path, "fixture", index)

    publish("x" * 1500 + "end")
    uri = local_help.search("nodes/sop/box", index=index)["uri"]
    async with Client(server.mcp) as client:
        page = json.loads((await client.read_resource(uri))[0].text)
        assert page["text"] == "x" * 1500
        assert json.loads((await client.read_resource(page["next_uri"]))[0].text)["text"] == "end"
        publish("replacement")
        with pytest.raises(Exception, match="Stale documentation reference"):
            await client.read_resource(uri)
