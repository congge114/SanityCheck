from __future__ import annotations

import secrets
import struct
import zlib
from pathlib import Path

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_WIDTH, _HEIGHT = 160, 64
_BACKGROUND = bytes((247, 248, 244))
_INK = bytes((33, 44, 48))
_NOISE = (bytes((204, 215, 207)), bytes((217, 208, 199)), bytes((204, 212, 223)))

# Each number encodes one row of a 5×7 glyph, with the leftmost dot in bit 4.
_GLYPHS = {
    "A": (14, 17, 17, 31, 17, 17, 17),
    "B": (30, 17, 17, 30, 17, 17, 30),
    "C": (14, 17, 16, 16, 16, 17, 14),
    "D": (30, 17, 17, 17, 17, 17, 30),
    "E": (31, 16, 16, 30, 16, 16, 31),
    "F": (31, 16, 16, 30, 16, 16, 16),
    "G": (14, 17, 16, 23, 17, 17, 15),
    "H": (17, 17, 17, 31, 17, 17, 17),
    "J": (7, 2, 2, 2, 18, 18, 12),
    "K": (17, 18, 20, 24, 20, 18, 17),
    "L": (16, 16, 16, 16, 16, 16, 31),
    "M": (17, 27, 21, 21, 17, 17, 17),
    "N": (17, 25, 21, 19, 17, 17, 17),
    "P": (30, 17, 17, 30, 16, 16, 16),
    "Q": (14, 17, 17, 17, 21, 18, 13),
    "R": (30, 17, 17, 30, 20, 18, 17),
    "S": (15, 16, 16, 14, 1, 1, 30),
    "T": (31, 4, 4, 4, 4, 4, 4),
    "U": (17, 17, 17, 17, 17, 17, 14),
    "V": (17, 17, 17, 17, 17, 10, 4),
    "W": (17, 17, 17, 21, 21, 27, 17),
    "X": (17, 17, 10, 4, 10, 17, 17),
    "Y": (17, 17, 10, 4, 4, 4, 4),
    "Z": (31, 1, 2, 4, 8, 16, 31),
    "2": (14, 17, 1, 2, 4, 8, 31),
    "3": (30, 1, 1, 14, 1, 1, 30),
    "4": (2, 6, 10, 18, 31, 2, 2),
    "5": (31, 16, 16, 30, 1, 1, 30),
    "6": (14, 16, 16, 30, 17, 17, 14),
    "7": (31, 1, 2, 4, 8, 8, 8),
    "8": (14, 17, 17, 14, 17, 17, 14),
    "9": (14, 17, 17, 15, 1, 1, 14),
}


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def generate_captcha_png(length: int = 4, noise_lines: int = 3) -> tuple[str, bytes]:
    if not 4 <= length <= 8 or not 0 <= noise_lines <= 8:
        raise ValueError("Captcha length must be 4–8 and noise_lines must be 0–8")
    code = "".join(secrets.choice(ALPHABET) for _ in range(length))
    stride = _WIDTH * 3
    pixels = bytearray(_BACKGROUND * (_WIDTH * _HEIGHT))
    for line in range(noise_lines):
        left, right = secrets.randbelow(_HEIGHT), secrets.randbelow(_HEIGHT)
        for x in range(_WIDTH):
            y = (left * (_WIDTH - 1 - x) + right * x) // (_WIDTH - 1)
            start = y * stride + x * 3
            pixels[start:start + 3] = _NOISE[line % len(_NOISE)]

    # Keep the default 5× glyphs and fit longer codes on the same canvas.
    scale = min(5, (_WIDTH - 8) // (6 * length - 1))
    left = (_WIDTH - (6 * length - 1) * scale) // 2
    top = (_HEIGHT - 7 * scale) // 2
    for index, letter in enumerate(code):
        for row, mask in enumerate(_GLYPHS[letter]):
            for col in range(5):
                if mask & (1 << (4 - col)):
                    x = left + (6 * index + col) * scale
                    y = top + row * scale
                    for offset in range(scale):
                        start = (y + offset) * stride + x * 3
                        pixels[start:start + scale * 3] = _INK * scale

    # PNG Sub filtering keeps the high-contrast, mostly flat RGB rows compact.
    scanlines = bytearray()
    for start in range(0, len(pixels), stride):
        row = pixels[start:start + stride]
        scanlines.extend(b"\x01" + row[:3])
        scanlines.extend((row[i] - row[i - 3]) & 255 for i in range(3, stride))
    png = (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", struct.pack(">IIBBBBB", _WIDTH, _HEIGHT, 8, 2, 0, 0, 0))
        + _chunk(b"IDAT", zlib.compress(scanlines, 9))
        + _chunk(b"IEND", b"")
    )
    return code, png


def write_captcha_png(path: Path, length: int = 4, noise_lines: int = 3) -> str:
    code, png = generate_captcha_png(length, noise_lines)
    with path.open("xb") as stream:
        stream.write(png)
    return code
