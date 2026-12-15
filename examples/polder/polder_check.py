"""Check the clear upper-right sky in the two polder camera compositions."""

import hashlib
import json
from pathlib import Path

from PIL import Image


def measure(path):
    with Image.open(path) as image:
        if image.size != (1600, 900):
            raise ValueError(path)
        sky = image.crop((1200, 70, 1550, 215)).convert("L")
        dark = sum(sky.histogram()[:80]) / (sky.width * sky.height)
    return {
        "file": path.name,
        "dark_fraction": dark,
        "black_sky": dark > 0.1,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }


if __name__ == "__main__":
    root = Path(__file__).parent
    for switch in ("00", "01", "10", "11"):
        record = measure(root / f"bed-verge-{switch}.png")
        if record["black_sky"] != (switch != "00"):
            raise ValueError(record)
    checks = [
        measure(root / f"{cam}-check-{frame}.png")
        for cam in ("cam_polder", "cam_polder_spring")
        for frame in (1, 8, 16)
    ]
    print(json.dumps(checks, indent=2))
    if any(r["black_sky"] for r in checks) or len({r["sha256"] for r in checks}) != 6:
        raise SystemExit("Review black sky or duplicate frames")
