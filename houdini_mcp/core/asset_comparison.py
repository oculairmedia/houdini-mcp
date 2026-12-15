"""Compare two retained, complete SOP census rows without recooking the scene."""

import hashlib
import json


def compare_counts(before, after, attribute):
    snapshots = []
    for row in (before, after):
        if not isinstance(row, dict) or row.get("status") != "success":
            raise ValueError("Expected successful census rows")
        path = row.get("node_path")
        if not isinstance(path, str) or not path.startswith("/") or len(path) > 512:
            raise ValueError("Missing or invalid SOP path")
        histograms = row.get("counts_by_prim_attribute")
        counts = histograms.get(attribute) if isinstance(histograms, dict) else None
        total = row.get("primitive_count")
        if (
            not isinstance(counts, dict)
            or len(counts) > 128
            or type(total) is not int
            or not 0 <= total <= 1000000
            or any(
                not isinstance(k, str) or len(k) > 512 or type(v) is not int or v <= 0
                for k, v in counts.items()
            )
            or sum(counts.values()) != total
        ):
            raise ValueError("Missing or inconsistent primitive histogram")
        snapshots.append(
            {"node_path": path, "primitive_count": total, "attribute": attribute, "counts": counts}
        )

    old, new = (s["counts"] for s in snapshots)
    changes = []
    for label in sorted(old.keys() | new.keys()):
        a, b = old.get(label, 0), new.get(label, 0)
        if a != b:
            changes.append({"label": label, "before": a, "after": b, "delta": b - a})
    changes.sort(key=lambda item: item["delta"])
    return {
        "status": "changed" if changes else "unchanged",
        "basis": "primitive_histogram",
        "attribute": attribute,
        "primitive_delta": after["primitive_count"] - before["primitive_count"],
        "snapshots": [
            {
                "node_path": s["node_path"],
                "census_sha256": hashlib.sha256(json.dumps(s, sort_keys=True).encode()).hexdigest(),
            }
            for s in snapshots
        ],
        "change_count": len(changes),
        "items": changes,
    }
