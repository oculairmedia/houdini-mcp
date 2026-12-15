import json

import pytest

from houdini_mcp import server


def snapshot(**counts):
    return {
        "node_path": "/obj/mill/OUT",
        "status": "success",
        "primitive_count": sum(counts.values()),
        "counts_by_prim_attribute": {"name": counts},
    }


def test_same_total_lost_canvas():
    before = snapshot(canvas=4, stock=8)
    after = snapshot(stock=12)
    report = server.compare_asset_versions(before, after)
    assert report["status"] == "changed" and report["primitive_delta"] == 0
    assert report["items"][0] == {"label": "canvas", "before": 4, "after": 0, "delta": -4}
    assert report["snapshots"][0] != report["snapshots"][1]
    repaired = server.compare_asset_versions(before, snapshot(stock=8, canvas=4))
    assert (
        repaired["status"] == "unchanged" and repaired["snapshots"][0] == repaired["snapshots"][1]
    )


@pytest.mark.parametrize(
    "bad",
    [
        {},
        dict(snapshot(), node_path="bad"),
        dict(snapshot(), primitive_count=1),
        snapshot(canvas=True),
        snapshot(stock=-1),
    ],
)
def test_invalid_evidence(bad):
    assert server.compare_asset_versions(snapshot(), bad)["status"] == "unknown"


def test_cap_and_attribute():
    with pytest.raises(ValueError):
        server.compare_asset_versions({}, {}, "")
    report = server.compare_asset_versions(
        snapshot(**{"a" * 400 + str(i): 1 for i in range(100)}), snapshot()
    )
    assert report["items_truncated"] and report["items_original_count"] == 100
    assert report["primitive_delta"] == -100 and len(report["snapshots"]) == 2
    assert len(json.dumps(report).encode()) <= 16384
