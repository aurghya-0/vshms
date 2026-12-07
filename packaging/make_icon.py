"""Draws the VSHMS icon, a white "H+" on a green rounded square, into packaging/vshms.ico.

Standard library only: each size is drawn from simple shapes with 4x4 supersampling for smooth
edges, stored as PNG images inside the .ico (Windows Vista and later read these).
Run: uv run python packaging/make_icon.py   (add --preview for a 256 px PNG to look at)
"""

import struct
import sys
import zlib
from pathlib import Path

GREEN = (18, 128, 74)  # #12804A
WHITE = (255, 255, 255)
SIZES = (16, 24, 32, 48, 64, 128, 256)
SAMPLES = 4  # per side, per pixel

# The design on a 256 x 256 grid: (left, top, right, bottom) rectangles.
CORNER = 52  # radius of the green square's corners
H = (
    (30, 68, 64, 192),  # left bar
    (108, 68, 142, 192),  # right bar
    (30, 112, 142, 146),  # cross bar
)
PLUS = (
    (180, 50, 204, 118),  # upright
    (158, 72, 226, 96),  # cross
)


def in_square(x: float, y: float) -> bool:
    """Inside the green square with rounded corners."""
    cx = min(max(x, CORNER), 256 - CORNER)
    cy = min(max(y, CORNER), 256 - CORNER)
    return (x - cx) ** 2 + (y - cy) ** 2 <= CORNER**2


def in_mark(x: float, y: float) -> bool:
    return any(x0 <= x < x1 and y0 <= y < y1 for x0, y0, x1, y1 in (*H, *PLUS))


def pixels(size: int) -> bytes:
    """RGBA rows, each starting with PNG filter byte 0."""
    scale = 256 / size
    rows = bytearray()
    for py in range(size):
        rows.append(0)
        for px in range(size):
            square = white = 0
            for sy in range(SAMPLES):
                for sx in range(SAMPLES):
                    x = (px + (sx + 0.5) / SAMPLES) * scale
                    y = (py + (sy + 0.5) / SAMPLES) * scale
                    if in_square(x, y):
                        square += 1
                        white += in_mark(x, y)
            n = SAMPLES * SAMPLES
            if square == 0:
                rows += bytes(4)
                continue
            share = white / square  # of the covered part, how much is white
            rgb = (round(g + (w - g) * share) for g, w in zip(GREEN, WHITE, strict=True))
            rows += bytes((*rgb, round(255 * square / n)))
    return bytes(rows)


def png(size: int) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)  # 8-bit RGBA
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(pixels(size), 9)) + chunk(b"IEND", b""))  # fmt: skip


def ico(sizes: tuple[int, ...] = SIZES) -> bytes:
    images = [png(size) for size in sizes]
    head = struct.pack("<HHH", 0, 1, len(images))
    offset = len(head) + 16 * len(images)
    entries = b""
    for size, image in zip(sizes, images, strict=True):
        side = size % 256  # 0 means 256
        entries += struct.pack("<BBBBHHII", side, side, 0, 0, 1, 32, len(image), offset)
        offset += len(image)
    return head + entries + b"".join(images)


if __name__ == "__main__":
    out = Path(__file__).with_name("vshms.ico")
    out.write_bytes(ico())
    if "--preview" in sys.argv:  # a PNG to look at; not kept in the repository
        (Path(__file__).with_name("vshms-256.png")).write_bytes(png(256))
    print(f"wrote {out}")
