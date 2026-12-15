"""Check a linear pattern of construction markers in SOP space."""

import math


def expected_sites(origin, step, count, tolerance):
    if len(origin) != 3 or len(step) != 3 or not 2 <= count <= 4096:
        raise ValueError("Expected 3D origin and step and 2-4096 sites")
    if not all(math.isfinite(x) for x in [*origin, *step, tolerance]):
        raise ValueError("Nonfinite construction rule")
    pitch = math.hypot(*step)
    if not math.isfinite(pitch) or not 0 <= tolerance < pitch / 2:
        raise ValueError("Tolerance must be nonnegative and below half the pitch")
    sites = [[x + i * d for x, d in zip(origin, step, strict=True)] for i in range(count)]
    if not all(math.isfinite(x) for site in sites for x in site):
        raise ValueError("Nonfinite construction site")
    if any(math.dist(a, b) <= 2 * tolerance for a, b in zip(sites, sites[1:], strict=False)):
        raise ValueError("Indistinguishable construction sites")
    return sites


def check_sites(sites, positions, tolerance):
    if len(positions) % 3 or not all(math.isfinite(x) for x in positions):
        raise ValueError("Invalid position data")
    seen = set()
    issues = []
    for i in range(0, len(positions), 3):
        point = positions[i : i + 3]
        index = min(range(len(sites)), key=lambda k: math.dist(point, sites[k]))
        gap = math.dist(point, sites[index])
        if gap > tolerance or index in seen:
            issues.append(
                {
                    "kind": "misplaced" if gap > tolerance else "duplicate",
                    "point": i // 3,
                    "position": list(point),
                    "site": index,
                    "expected": sites[index],
                }
            )
        else:
            seen.add(index)
    for index, site in enumerate(sites):
        if index not in seen:
            issues.append({"kind": "missing", "site": index, "expected": site})
    return {
        "status": "fail" if issues else "pass",
        "matched": len(seen),
        "expected_count": len(sites),
        "issue_count": len(issues),
        "issues": issues[:16],
        "truncated": len(issues) > 16,
    }
