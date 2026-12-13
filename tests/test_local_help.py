import json
import zipfile
from unittest.mock import Mock

import pytest

from houdini_mcp.direct import compact, lookup
from houdini_mcp.local_help import build, search


def test_pretty_printed_search_fits_default_budget():
    rows = [{"path": f"nodes/sop/box{i}", "excerpt": "x" * 350} for i in range(5)]
    result = compact({"version": "20.5", "results": rows}, 0, 2048, False)
    assert len(json.dumps(result, indent=2).encode()) <= 2048


def test_budget():
    result = compact(
        {"text": "\0" * 3000, "runtime": {"parameters": ["size"] * 100}}, 10, 512, False
    )
    assert len(json.dumps(result).encode()) <= 512
    assert result["next_offset"] == 10 + len(result["text"])
    assert result["runtime"]["parameter_count"] == 100


def test_offline_lookup(tmp_path):
    index = tmp_path / "docs.sqlite"
    assert "error" in search("box", index=index)
    for group in ("nodes", "vex", "hom"):
        with zipfile.ZipFile(tmp_path / (group + ".zip"), "w") as z:
            z.writestr("sop/box.txt", "Box " + "a" * 3000)
    assert build(tmp_path, "20.5", index) == 3
    hou = Mock()
    category = Mock()
    hou.nodeTypeCategories.return_value = {"Sop": category}
    hou.applicationVersionString.return_value = "21.0"
    node = Mock()
    category.nodeTypes.return_value = {"box": node}
    node.parmTemplateGroup().entriesWithoutFolders.return_value = []
    combined = lookup("nodes/sop/box", hou=hou, index=index)
    assert combined["version_match"] is False
    assert combined["runtime"]["name"] == "box"
    path = search("box", index=index)["results"][0]["path"]
    page = search(path, index=index)
    assert page["version"] == "20.5"
    assert search(path, page["next_offset"], index=index)["text"] == "aaaa"
    assert "error" in search("***", index=index)
    with zipfile.ZipFile(tmp_path / "hom.zip", "w"):
        pass
    with pytest.raises(ValueError):
        build(tmp_path, "broken", index)
    assert search(path, index=index)["version"] == "20.5"
