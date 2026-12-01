"""Generate Orion's application and tray icons.

The installer needs a PNG (electron-builder derives the .ico from a 1024px
image) and the tray needs a small one. Both are the same orb, drawn here with
the standard library so building the icons never depends on an image package.

    python build/generate-icons.py
"""

from __future__ import annotations

import math
import pathlib
import struct
import zlib

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent

ACCENT = (0.35, 0.84, 0.91)
CORE = (0.016, 0.035, 0.05)


def clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return low if value < low else high if value > high else value


def sample(x: float, y: float) -> tuple[int, int, int, int]:
    """Colour at normalised coordinates (-1..1 on both axes)."""
    radius = math.hypot(x, y)
    sphere = 1.0 - smoothstep(0.72, 0.76, radius)
    halo = (1.0 - smoothstep(0.74, 1.0, radius)) * 0.30

    if sphere <= 0.002 and halo <= 0.004:
        return (0, 0, 0, 0)

    normal_z = math.sqrt(max(0.0, 1.0 - radius * radius))
    diffuse = max(0.0, (x * -0.45) + (y * 0.72) + (normal_z * 0.55))
    rim = clamp(1.0 - normal_z) ** 2.1

    angle = math.atan2(y, x)
    swirl = math.sin((angle * 3.0) + (radius * 9.0)) * 0.5 + 0.5
    veins = smoothstep(0.58, 1.0, swirl) * (0.30 + 0.70 * rim)

    colour = [CORE[i] + (diffuse * 0.05) for i in range(3)]
    for i in range(3):
        colour[i] += rim * ACCENT[i] * 0.95
        colour[i] += veins * ACCENT[i] * 0.28

    alpha = (sphere * (0.72 + 0.28 * rim)) + halo
    total = clamp(alpha)
    if total <= 0:
        return (0, 0, 0, 0)

    # Composite the lit sphere over the accent halo.
    premultiplied = [(colour[i] * sphere * (0.72 + 0.28 * rim)) + (ACCENT[i] * halo) for i in range(3)]
    rgb = [int(clamp(premultiplied[i] / total) * 255) for i in range(3)]
    return (rgb[0], rgb[1], rgb[2], int(total * 255))


def smoothstep(edge0: float, edge1: float, value: float) -> float:
    if edge1 == edge0:
        return 0.0 if value < edge0 else 1.0
    t = clamp((value - edge0) / (edge1 - edge0))
    return t * t * (3.0 - 2.0 * t)


def write_png(path: pathlib.Path, size: int) -> None:
    rows = bytearray()
    for row in range(size):
        rows.append(0)  # filter type: none
        y = ((row + 0.5) / size) * 2.0 - 1.0
        for column in range(size):
            x = ((column + 0.5) / size) * 2.0 - 1.0
            rows.extend(sample(x, y))

    def chunk(kind: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + kind
            + payload
            + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
        )

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    data = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(bytes(rows), 9))
        + chunk(b"IEND", b"")
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    print(f"wrote {path.relative_to(ROOT)} ({size}x{size}, {len(data)} bytes)")


if __name__ == "__main__":
    write_png(HERE / "icon.png", 1024)
    write_png(ROOT / "assets" / "tray.png", 32)
