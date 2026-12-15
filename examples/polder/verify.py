import hashlib
import json
from pathlib import Path

from PIL import Image, ImageChops

root = Path(__file__).parent
records = json.loads((root / "captures.json").read_text())
assert len(records) == 64
for camera in ("cam_polder", "cam_polder_spring"):
    seen = set()
    previous = None
    changes = []
    for frame in range(1, 33):
        p = root / f"{camera}-{frame:03}.png"
        (receipt,) = [
            r for r in records if r["camera_path"] == "/obj/" + camera and r["frame"] == frame
        ]
        digest = hashlib.sha256(p.read_bytes()).hexdigest()
        assert digest == receipt["sha256"]
        if frame <= 30:
            assert digest not in seen
        else:
            assert p.read_bytes() == (root / f"{camera}-{frame - 30:03}.png").read_bytes()
        seen.add(digest)
        image = Image.open(p).convert("RGB")
        if image.size != (1600, 900):
            raise ValueError(f"Expected 1600x900 frame: {p}")
        if previous is not None:
            diff = ImageChops.difference(previous, image)
            assert diff.crop((0, 720, 1600, 900)).getbbox() is None, p
            changes.append(diff.width * diff.height - diff.convert("L").histogram()[0])
        previous = image
    print(camera, len(seen), "verified; changing pixels:", min(changes), max(changes))
