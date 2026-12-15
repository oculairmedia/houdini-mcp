import json
import subprocess as sp
import sys
from pathlib import Path

import numpy as np


def decode(path):
    pts = sp.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "frame=pts_time,width,height",
            "-of",
            "json",
            path,
        ]
    )
    frames = json.loads(pts)["frames"]
    if any((f["width"], f["height"]) != (1600, 900) for f in frames):
        raise ValueError(f"Expected 1600x900 frames: {path}")
    times = [float(f["pts_time"]) for f in frames]
    if len(times) != 30 or not np.allclose(times, np.arange(30) / 24, atol=1e-6, rtol=0):
        raise ValueError(f"Incorrect frame timing: {path}")
    raw = sp.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            "-noautorotate",
            "-i",
            path,
            "-map",
            "0:v:0",
            "-pix_fmt",
            "gray",
            "-f",
            "rawvideo",
            "-",
        ]
    )
    return np.frombuffer(raw, np.uint8).reshape(30, 900, 1600)


def measure(src, out):
    static = np.ptp(src, axis=0) == 0
    flicker = np.ptp(out, axis=0)[static]
    water = out[:, 770:880, 800:1240].astype(float)
    delta = np.abs(water - np.roll(water, 1, axis=0)).mean(axis=(1, 2))
    median = np.median(delta[1:])
    return {
        "static_pixels": int(static.sum()),
        "unstable_pixels": int((flicker > 1).sum()),
        "max_drift": int(flicker.max()) if flicker.size else None,
        "seam": float(delta[0] / median) if median else None,
        "water_frozen": not delta.any(),
        "luma_mae": float(np.abs(out.astype(np.int16) - src).mean()),
    }


if __name__ == "__main__":
    for camera in ("cam_polder", "cam_polder_spring"):
        src = decode(camera + "-master.mp4")
        for suffix in sys.argv[1:]:
            path = Path(camera + "-" + suffix + ".mp4")
            print(
                json.dumps(
                    dict(file=str(path), size=path.stat().st_size, **measure(src, decode(path)))
                )
            )
