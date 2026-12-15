"""Transport-independent named camera request and PNG checks."""

import re
import struct
import zlib

MAX_BYTES = 16_000_000


def validate_capture(camera_path: str, frame: int, resolution: list[int]) -> None:
    if not isinstance(camera_path, str) or not re.fullmatch(
        r"/obj/[\w.-]+(?:/[\w.-]+)*", camera_path
    ):
        raise ValueError("Expected an absolute /obj camera path")
    if any(part in {".", ".."} for part in camera_path.split("/")):
        raise ValueError("Expected a canonical camera path")
    if type(frame) is not int or not -(2**31) <= frame < 2**31:
        raise ValueError("Expected a 32-bit integer frame")
    if (
        not isinstance(resolution, list)
        or len(resolution) != 2
        or any(type(n) is not int or not 64 <= n <= 4096 for n in resolution)
    ):
        raise ValueError("Expected resolution [width, height], each 64 to 4096")


def _validate_pixels(compressed: bytearray, stride: int, height: int) -> None:
    decoder = zlib.decompressobj()
    expected = stride * height
    decoded = 0
    # Bound both output and the unconsumed input zlib may copy per call.
    try:
        for offset in range(0, len(compressed), 65536):
            pending = bytes(compressed[offset : offset + 65536])
            while pending:
                block = decoder.decompress(pending, min(262144, expected - decoded + 1))
                if decoder.unused_data or decoded + len(block) > expected:
                    raise ValueError("Excess PNG pixel data")
                if any(f > 4 for f in block[-decoded % stride :: stride]):
                    raise ValueError("Invalid PNG scanline filter")
                decoded += len(block)
                pending = decoder.unconsumed_tail
    except zlib.error as exc:
        raise ValueError("Corrupt PNG pixel data") from exc
    if not decoder.eof or decoded != expected:
        raise ValueError("Incomplete PNG pixel data")


def validate_png(data: bytes, resolution: list[int]) -> None:
    if len(data) > MAX_BYTES or not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Invalid or oversized PNG")
    offset = 8
    compressed = bytearray()
    idat_finished = False
    while offset + 12 <= len(data):
        size, kind = struct.unpack_from(">I4s", data, offset)
        end = offset + 8 + size
        if (
            end + 4 > len(data)
            or zlib.crc32(data[offset + 4 : end]) != struct.unpack_from(">I", data, end)[0]
        ):
            raise ValueError("Corrupt PNG chunk")
        if offset == 8 or kind == b"IHDR":
            if offset != 8 or kind != b"IHDR" or size != 13:
                raise ValueError("Invalid PNG header")
            actual = struct.unpack_from(">II", data, offset + 8)
            if actual != tuple(resolution):
                raise ValueError(f"PNG resolution {actual} differs from requested {resolution}")
            depth, color, compression, filtering, interlace = data[offset + 16 : end]
            channels = {0: 1, 2: 3, 4: 2, 6: 4}.get(color)
            if (
                not all(1 <= n <= 4096 for n in actual)
                or depth not in (8, 16)
                or channels is None
                or compression
                or filtering
                or interlace
            ):
                raise ValueError("Unsupported camera PNG header")
            stride = 1 + actual[0] * channels * (depth // 8)
        if kind == b"IDAT":
            if idat_finished:
                raise ValueError("Nonconsecutive PNG pixel chunks")
            compressed.extend(data[offset + 8 : end])
        elif compressed:
            idat_finished = True
        if kind == b"IEND":
            if compressed and not size and end + 4 == len(data):
                _validate_pixels(compressed, stride, actual[1])
                return
            break
        offset = end + 4
    raise ValueError("Incomplete PNG")
