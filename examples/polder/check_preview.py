"""Verify the two full-range canal previews against the approved RGB masters."""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
from loop_quality import decode

ROOT = Path(__file__).parent
MASTERS = {
    "cam_polder": "a2a492d7c97b1d7d160550c0f0f96db8f996a6eac9014766f04d93f8674fcde8",
    "cam_polder_spring": "a790954942b97d09b61f3bdc8808a99aa379f332a7717adab0702dc6d3d918dc",
}


def differences(reference, preview):
    if reference.shape != preview.shape:
        raise ValueError("Frame count or dimensions changed")
    return (np.flatnonzero(np.any(reference != preview, axis=(1, 2))) + 1).tolist()


def chroma(path, *, reference=False):
    # Match the delivery encoder's full-range conversion only on the RGB master.
    convert = ["-vf", "scale=out_range=full" if reference else "scale=in_range=full:out_range=full"]
    raw = subprocess.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            "-xerror",
            "-i",
            path,
            *convert,
            "-pix_fmt",
            "yuv420p",
            "-f",
            "rawvideo",
            "-",
        ]
    )
    return np.frombuffer(raw, np.uint8).reshape(30, 1350, 1600)[:, 900:]


def check(camera, path):
    master = ROOT / (camera + "-master.mp4")
    if hashlib.sha256(master.read_bytes()).hexdigest() != MASTERS[camera]:
        raise ValueError("Reference changed")
    probe = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v",
            "-show_entries",
            "stream=width,height,duration,pix_fmt,color_range,sample_aspect_ratio,display_aspect_ratio:stream_side_data=side_data_type",
            "-of",
            "json",
            path,
        ]
    )
    (stream,) = json.loads(probe)["streams"]
    if (
        stream.get("sample_aspect_ratio", "1:1") != "1:1"
        or stream.get("display_aspect_ratio", "16:9") != "16:9"
        or any(
            item.get("side_data_type") == "Display Matrix"
            for item in stream.get("side_data_list", [])
        )
    ):
        raise ValueError("Expected untransformed 16:9 display with square pixels")
    if (stream["width"], stream["height"], float(stream["duration"])) != (1600, 900, 1.25):
        raise ValueError("Expected 1600x900, 1.25 seconds")
    if stream.get("pix_fmt") not in {"yuv420p", "yuvj420p"} or stream.get("color_range") != "pc":
        raise ValueError("Expected full-range YUV420p")
    luma = differences(decode(master), decode(path))
    colour = differences(chroma(master, reference=True), chroma(path))
    return sorted(set(luma).union(colour))


if __name__ == "__main__":
    camera, filename = sys.argv[1:]
    failed = check(camera, Path(filename).resolve())
    print(json.dumps({"camera": camera, "yuv_mismatch_frames": failed}))
    sys.exit(bool(failed))
