import struct
import zlib

import pytest

from houdini_mcp.core.camera import validate_png


def chunk(kind, payload):
    return (
        struct.pack(">I", len(payload))
        + kind
        + payload
        + struct.pack(">I", zlib.crc32(kind + payload))
    )


def png(stream, height=64):
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 64, height, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", stream[:1])
        + chunk(b"IDAT", stream[1:])
        + chunk(b"IEND", b"")
    )


ROW = b"\x04" + b"\xff" * 256
STREAM = zlib.compress(ROW * 64)


def test_split_stream_and_unaligned_inflate_blocks():
    validate_png(png(zlib.compress(ROW * 2048), 2048), [64, 2048])


@pytest.mark.parametrize(
    "stream",
    [
        b"not zlib",
        STREAM[:-1],
        STREAM + b"junk",
        STREAM * 2,
        zlib.compress(ROW * 63),
        zlib.compress(ROW * 65),
        zlib.compress(bytes(4_000_000)),
        zlib.compress(ROW * 63 + b"\x05" + bytes(256)),
    ],
)
def test_crc_valid_bad_pixels(stream):
    with pytest.raises(ValueError, match="PNG"):
        validate_png(png(stream), [64, 64])
