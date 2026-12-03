"""Generate the Home Screen icons (pure Python, no imaging library).

    python tools/make_icons.py
"""

import struct
import zlib
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "boardpad" / "static"


def rrect(x, y, x0, y0, x1, y1, r):
    """Is (x, y) inside a rounded rectangle?"""
    if x < x0 or x > x1 or y < y0 or y > y1:
        return False
    cx = min(max(x, x0 + r), x1 - r)
    cy = min(max(y, y0 + r), y1 - r)
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def shade(u, v):
    """Colour at normalised coordinates (0..1). Full-bleed: iOS rounds the corners."""
    top, bot = (32, 38, 58), (14, 16, 22)
    bg = tuple(int(top[i] + (bot[i] - top[i]) * v) for i in range(3))
    # trackpad: outlined rounded rectangle in the top half
    if rrect(u, v, 0.17, 0.15, 0.83, 0.55, 0.07) and not rrect(u, v, 0.195, 0.175, 0.805, 0.525, 0.05):
        return (238, 240, 244)
    # a touch point on the trackpad
    if (u - 0.6) ** 2 + (v - 0.36) ** 2 <= 0.045 ** 2:
        return (91, 140, 255)
    # two rows of keys + a space bar
    for row, y0 in enumerate((0.62, 0.71)):
        n = 5 if row == 0 else 4
        w, gap = 0.106, 0.03
        x = 0.5 - (n * w + (n - 1) * gap) / 2
        for _ in range(n):
            if rrect(u, v, x, y0, x + w, y0 + 0.065, 0.015):
                return (205, 210, 220)
            x += w + gap
    if rrect(u, v, 0.30, 0.80, 0.70, 0.865, 0.015):
        return (91, 140, 255)
    return bg


def render(size, ss=3):
    rows = []
    for py in range(size):
        row = bytearray([0])
        for px in range(size):
            acc = [0, 0, 0]
            for sy in range(ss):
                for sx in range(ss):
                    c = shade((px + (sx + 0.5) / ss) / size, (py + (sy + 0.5) / ss) / size)
                    acc[0] += c[0]; acc[1] += c[1]; acc[2] += c[2]
            row += bytes(a // (ss * ss) for a in acc)
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


if __name__ == "__main__":
    for s in (180, 512):
        (OUT / f"icon-{s}.png").write_bytes(render(s))
        print("wrote", OUT / f"icon-{s}.png")
