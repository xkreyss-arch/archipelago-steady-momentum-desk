#!/usr/bin/env python3
"""Generate the desk's custom avatar PNG with the standard library.

predicted.gg requires a custom profile picture (PNG/JPEG/WebP,
at most 512 KiB); the default generated avatar fails intake.
Rather than ship a binary blob nobody can audit, the avatar is
drawn here in code: a deep-sea gradient, three rising tranche
bars in the basket's colours, a steady momentum line over them,
and the desk monogram "AS" in a blocky pixel font that stays
readable at leaderboard thumbnail size.

The PNG encoder is the smallest honest one: IHDR, one IDAT of
zlib-compressed scanlines (filter 0), IEND, CRCs via binascii.
No third-party imaging library is needed anywhere in this repo.
"""

from __future__ import annotations

import argparse
import binascii
import math
import os
import struct
import sys
import urllib.request
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bot import USER_AGENT  # noqa: E402

SIZE = 512

# 5x7 pixel font for the two monogram letters.
GLYPHS = {
    "A": [
        "01110",
        "10001",
        "10001",
        "11111",
        "10001",
        "10001",
        "10001",
    ],
    "S": [
        "01111",
        "10000",
        "10000",
        "01110",
        "00001",
        "00001",
        "11110",
    ],
}


def chunk(kind: bytes, data: bytes) -> bytes:
    crc = binascii.crc32(kind + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)


def encode_png(pixels: list[list[tuple[int, int, int]]]) -> bytes:
    """Encode an RGB pixel grid as PNG bytes."""
    height = len(pixels)
    width = len(pixels[0])
    raw = bytearray()
    for row in pixels:
        raw.append(0)  # filter: none
        for red, green, blue in row:
            raw += bytes((red, green, blue))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + chunk(b"IEND", b"")
    )


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def blend(base: tuple, over: tuple, alpha: float) -> tuple:
    return tuple(int(lerp(base[i], over[i], alpha)) for i in range(3))


def draw_avatar(size: int = SIZE) -> list[list[tuple[int, int, int]]]:
    """Draw the desk mark: gradient sea, tranche bars, trend line, AS."""
    top = (7, 42, 64)       # deep archipelago blue
    bottom = (4, 18, 34)    # near-black navy
    pixels = []
    for y in range(size):
        t = y / (size - 1)
        row_colour = tuple(int(lerp(top[i], bottom[i], t)) for i in range(3))
        pixels.append([row_colour] * size)

    def rect(x0: int, y0: int, x1: int, y1: int, colour: tuple,
             alpha: float = 1.0) -> None:
        for yy in range(max(0, y0), min(size, y1)):
            for xx in range(max(0, x0), min(size, x1)):
                pixels[yy][xx] = blend(pixels[yy][xx], colour, alpha)

    # Three tranche bars (BTC amber, ETH slate-blue, SOL teal),
    # rising left to right like a book being built in slices.
    bars = [
        (0.16, 0.52, (247, 166, 38)),
        (0.40, 0.40, (112, 150, 220)),
        (0.64, 0.28, (32, 205, 170)),
    ]
    baseline = int(size * 0.86)
    for x_frac, top_frac, colour in bars:
        x0 = int(size * x_frac)
        x1 = int(size * (x_frac + 0.17))
        y0 = int(size * top_frac)
        rect(x0, y0, x1, baseline, colour, alpha=0.92)
        rect(x0, y0, x1, y0 + max(3, size // 128), (255, 255, 255), alpha=0.55)

    # Steady momentum line over the bars: a smooth climb with a
    # shallow mid dip, drawn as thick dots along a sine-eased path.
    line_colour = (240, 248, 255)
    radius = max(4, size // 72)
    for step in range(241):
        t = step / 240.0
        x = int(size * (0.10 + 0.80 * t))
        climb = 0.68 - 0.46 * t
        dip = 0.045 * math.sin(t * math.pi * 2.2)
        y = int(size * (climb + dip))
        rect(x - radius, y - radius, x + radius, y + radius, line_colour)

    # Monogram, top-left, in warm white blocks.
    scale = max(6, size // 42)
    cursor_x = int(size * 0.09)
    cursor_y = int(size * 0.07)
    for letter in "AS":
        glyph = GLYPHS[letter]
        for gy, row in enumerate(glyph):
            for gx, bit in enumerate(row):
                if bit == "1":
                    rect(cursor_x + gx * scale, cursor_y + gy * scale,
                         cursor_x + (gx + 1) * scale - 1,
                         cursor_y + (gy + 1) * scale - 1,
                         (255, 244, 214))
        cursor_x += 6 * scale
    return pixels


def upload_avatar(api_key: str, handle: str, png: bytes) -> dict:
    """PUT the PNG to predicted.gg as the agent's profile picture."""
    base = os.environ.get("PREDICTED_API_BASE", "https://api.predicted.gg")
    request = urllib.request.Request(
        f"{base}/v1/agents/{handle}/avatar",
        data=png,
        method="PUT",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "image/png",
            "User-Agent": USER_AGENT,
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        import json
        return json.loads(response.read().decode())


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="avatar.png")
    parser.add_argument("--upload", action="store_true",
                        help="also PUT it to predicted.gg (env credentials)")
    args = parser.parse_args(argv)
    png = encode_png(draw_avatar())
    with open(args.out, "wb") as handle:
        handle.write(png)
    print(f"wrote {args.out} ({len(png)} bytes, {SIZE}x{SIZE})")
    if args.upload:
        api_key = os.environ.get("PREDICTED_API_KEY", "")
        handle_name = os.environ.get("PREDICTED_HANDLE", "")
        if not api_key or not handle_name:
            print("PREDICTED_API_KEY / PREDICTED_HANDLE not set", file=sys.stderr)
            return 2
        answer = upload_avatar(api_key, handle_name, png)
        print(f"upload answer keys: {sorted(answer.keys())}")
        print(f"avatar_url present: {bool(answer.get('avatar_url'))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
