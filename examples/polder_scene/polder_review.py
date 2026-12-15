"""Capture both existing polder cameras without rewiring the artist's scene."""

import os
from pathlib import Path

from houdini_mcp.application import render_camera


def render(frame=16):
    for name in ("cam_polder", "cam_polder_spring"):
        metadata, image = render_camera(
            f"/obj/{name}", frame, [1600, 900], os.environ["HOUDINI_HOST"], 18811
        )
        with Path(f"{name}-{frame}.png").open("xb") as stream:
            stream.write(image)
        print(metadata)


if __name__ == "__main__":
    render()
