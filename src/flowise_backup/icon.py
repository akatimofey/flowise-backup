"""Application icon: a database with an export arrow, drawn with anti-aliased
signed distance functions. Pure Python, so the same artwork is used for the
.ico file (build time) and for the header image at the current DPI (run time).
"""
from __future__ import annotations

import math
import struct
import zlib
from functools import lru_cache

ICO_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
_TOP = (59, 130, 246)     # #3B82F6
_BOTTOM = (29, 78, 216)   # #1D4ED8
_WHITE = (255, 255, 255)


def _clamp(x: float) -> float:
    return 0.0 if x < 0.0 else 1.0 if x > 1.0 else x


def _round_box(px, py, cx, cy, hx, hy, r):
    qx = abs(px - cx) - hx + r
    qy = abs(py - cy) - hy + r
    return math.hypot(max(qx, 0.0), max(qy, 0.0)) + min(max(qx, qy), 0.0) - r


def _ellipse(px, py, cx, cy, rx, ry):
    x, y = (px - cx), (py - cy)
    k0 = math.hypot(x / rx, y / ry)
    k1 = math.hypot(x / (rx * rx), y / (ry * ry))
    if k1 == 0.0:
        return -min(rx, ry)
    return k0 * (k0 - 1.0) / k1


def _gradient(v: float):
    t = _clamp((v - 0.03) / 0.94)
    return tuple(a + (b - a) * t for a, b in zip(_TOP, _BOTTOM))


def _shapes(size: int):
    """Geometry in unit coordinates; a simpler, bolder variant for tiny sizes."""
    if size < 32:
        return dict(cx=0.5, top=0.27, bottom=0.73, rx=0.31, ry=0.11, arcs=(0.27, 0.5), stroke=max(0.065, 1.1 / size),
                    badge=None)
    return dict(cx=0.43, top=0.28, bottom=0.69, rx=0.245, ry=0.088, arcs=(0.28, 0.42, 0.56),
                stroke=max(0.034, 1.05 / size), badge=(0.70, 0.70, 0.205, 0.165))


def render_rgba(size: int) -> list[bytes]:
    """Return ``size`` rows of RGBA bytes."""
    g = _shapes(size)
    cx, top, bottom, rx, ry = g['cx'], g['top'], g['bottom'], g['rx'], g['ry']
    half = g['stroke'] / 2
    rows = []
    for j in range(size):
        v = (j + 0.5) / size
        row = bytearray()
        bg_rgb = _gradient(v)
        for i in range(size):
            u = (i + 0.5) / size
            layers = []
            d_bg = _round_box(u, v, 0.5, 0.5, 0.47, 0.47, 0.2)
            a_bg = _clamp(0.5 - d_bg * size)
            layers.append((bg_rgb, a_bg))
            if abs(u - cx) <= rx + 0.02 and top - ry - 0.02 <= v <= bottom + ry + 0.02:
                d_body = min(max(abs(u - cx) - rx, max(top - v, v - bottom)),
                             _ellipse(u, v, cx, top, rx, ry), _ellipse(u, v, cx, bottom, rx, ry))
                layers.append((_WHITE, _clamp(0.5 - d_body * size)))
                for cy in g['arcs']:
                    d_arc = max(abs(_ellipse(u, v, cx, cy, rx, ry)) - half, cy - v, d_body)
                    layers.append((bg_rgb, _clamp(0.5 - d_arc * size)))
            if g['badge']:
                bx, by, r_gap, r_badge = g['badge']
                d_gap = max(math.hypot(u - bx, v - by) - r_gap, d_bg)
                layers.append((bg_rgb, _clamp(0.5 - d_gap * size)))
                d_badge = math.hypot(u - bx, v - by) - r_badge
                layers.append((_WHITE, _clamp(0.5 - d_badge * size)))
                # Down arrow: rounded shaft plus a triangular head made of three half-planes.
                d_shaft = _round_box(u, v, bx, by - 0.036, 0.028, 0.06, 0.01)
                tip, base, hw = by + 0.097, by + 0.004, 0.085
                slope = hw / (tip - base)
                n = math.hypot(1.0, slope)
                d_head = max(base - v,                                    # above the base line
                             ((u - bx) + slope * (v - tip)) / n,          # right edge
                             (-(u - bx) + slope * (v - tip)) / n)         # left edge
                d_arrow = min(d_shaft, d_head)
                layers.append((bg_rgb, _clamp(0.5 - d_arrow * size)))
            r = gg = b = a = 0.0
            for (lr, lg, lb), la in layers:
                if la <= 0.0:
                    continue
                r = lr * la + r * (1 - la)
                gg = lg * la + gg * (1 - la)
                b = lb * la + b * (1 - la)
                a = la + a * (1 - la)
            if a > 0:
                row += bytes((round(r / a), round(gg / a), round(b / a), round(a * 255)))
            else:
                row += b'\x00\x00\x00\x00'
        rows.append(bytes(row))
    return rows


def _chunk(tag: bytes, data: bytes) -> bytes:
    return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xFFFFFFFF)


def encode_png(size: int, rows: list[bytes]) -> bytes:
    raw = b''.join(b'\x00' + row for row in rows)
    return (b'\x89PNG\r\n\x1a\n' + _chunk(b'IHDR', struct.pack('>IIBBBBB', size, size, 8, 6, 0, 0, 0))
            + _chunk(b'IDAT', zlib.compress(raw, 9)) + _chunk(b'IEND', b''))


def _encode_dib(size: int, rows: list[bytes]) -> bytes:
    """32-bit BMP (with AND mask) as stored inside .ico files."""
    xor = bytearray()
    mask = bytearray()
    stride = ((size + 31) // 32) * 4
    for row in reversed(rows):
        bits = bytearray(stride)
        for i in range(size):
            r, g, b, a = row[4 * i:4 * i + 4]
            xor += bytes((b, g, r, a))
            if a == 0:
                bits[i // 8] |= 0x80 >> (i % 8)
        mask += bits
    header = struct.pack('<IiiHHIIiiII', 40, size, size * 2, 1, 32, 0, len(xor) + len(mask), 0, 0, 0, 0)
    return header + bytes(xor) + bytes(mask)


@lru_cache(maxsize=16)
def icon_png(size: int) -> bytes:
    return encode_png(size, render_rgba(size))


def build_ico(sizes=ICO_SIZES) -> bytes:
    images = []
    for size in sizes:
        rows = render_rgba(size)
        images.append((size, encode_png(size, rows) if size >= 128 else _encode_dib(size, rows)))
    out = bytearray(struct.pack('<HHH', 0, 1, len(images)))
    offset = 6 + 16 * len(images)
    for size, data in images:
        dim = 0 if size >= 256 else size
        out += struct.pack('<BBBBHHII', dim, dim, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    for _, data in images:
        out += data
    return bytes(out)
