"""Read-only visual evidence from an operator-selected review bundle."""

import hashlib
import json
import os
from pathlib import Path

from fastmcp.utilities.types import Image


def register(mcp):
    root = Path(os.environ["HOUDINI_ART_REVIEW"]).resolve(strict=True)

    def read(name, limit):
        path = root / name
        if path.is_symlink() or not path.is_file():
            raise ValueError("Missing review artifact")
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError("Review artifact too large")
        return data

    @mcp.resource("houdini://project/art-direction", mime_type="application/json")
    def art_direction() -> dict:
        """Operator-provided brief, target and references for this review."""
        brief = json.loads(read("brief.json", 16384))
        if not isinstance(brief, dict):
            raise ValueError("Expected a JSON object for the brief")
        return brief

    @mcp.tool
    def review_build():
        """Show paired renders and a brief for independent visual critique. Never implies acceptance."""
        brief = art_direction()
        images = [read(f"view{i}.png", 8_000_000) for i in range(2)]
        for image in images:
            if not image.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError("Invalid PNG")
        if images[0][16:24] != images[1][16:24]:
            raise ValueError("Mismatched render sizes")
        if [hashlib.sha256(i).hexdigest() for i in images] != brief["sha256"]:
            raise ValueError("Images changed since review capture")
        return [
            json.dumps(
                {
                    "brief": brief["brief"],
                    "criteria": brief["criteria"],
                    "decision": "awaiting_independent_review",
                }
            ),
            *(Image(data=i, format="png") for i in images),
        ]
