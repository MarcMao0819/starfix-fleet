#!/usr/bin/env python3
"""Rasterize the three-bar mark in icon/AppIcon.svg into an .icns file."""

import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

ACCENT = (0x25, 0x63, 0xEB, 255)
BACKGROUND = (0xF4, 0xF6, 0xFB, 255)
# Same proportion as the interface mark: widths 5, gap 2, heights 8 / 14 / 10.
BARS = (8, 14, 10)


def write_png(path, width, height, pixels):
    def chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xFFFFFFFF)

    raw = bytearray()
    stride = width * 4
    for y in range(height):
        raw.append(0)
        raw.extend(pixels[y * stride:(y + 1) * stride])
    png = b'\x89PNG\r\n\x1a\n'
    png += chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 6, 0, 0, 0))
    png += chunk(b'IDAT', zlib.compress(bytes(raw), 9))
    png += chunk(b'IEND', b'')
    path.write_bytes(png)


def render(size):
    pixels = bytearray(bytes(BACKGROUND) * (size * size))
    scale = size * 0.42 / 14
    bar_width = 5 * scale
    gap = 2 * scale
    heights = [value * scale for value in BARS]
    total_width = bar_width * 3 + gap * 2
    left = (size - total_width) / 2
    baseline = (size + max(heights)) / 2
    radius = bar_width / 2
    for index, height in enumerate(heights):
        x = left + index * (bar_width + gap)
        y = baseline - height
        fill_round_rect(pixels, size, x, y, bar_width, height, radius, ACCENT)
    return pixels


def fill_round_rect(pixels, size, x, y, width, height, radius, color):
    radius = min(radius, width / 2, height / 2)
    for py in range(size):
        for px in range(size):
            if inside(px + 0.5, py + 0.5, x, y, width, height, radius):
                offset = (py * size + px) * 4
                pixels[offset:offset + 4] = bytes(color)


def inside(px, py, x, y, width, height, radius):
    if px < x or py < y or px >= x + width or py >= y + height:
        return False
    dx = 0
    if px < x + radius:
        dx = x + radius - px
    elif px > x + width - radius:
        dx = px - (x + width - radius)
    dy = 0
    if py < y + radius:
        dy = y + radius - py
    elif py > y + height - radius:
        dy = py - (y + height - radius)
    return dx * dx + dy * dy <= radius * radius


def main(argv):
    if len(argv) != 2:
        sys.stderr.write('用法：make-icon.py <AppIcon.icns>\n')
        return 2
    destination = Path(argv[1])
    sizes = {
        'icon_16x16.png': 16,
        'icon_16x16@2x.png': 32,
        'icon_32x32.png': 32,
        'icon_32x32@2x.png': 64,
        'icon_128x128.png': 128,
        'icon_128x128@2x.png': 256,
        'icon_256x256.png': 256,
        'icon_256x256@2x.png': 512,
        'icon_512x512.png': 512,
        'icon_512x512@2x.png': 1024,
    }
    with tempfile.TemporaryDirectory(prefix='fleet-icon-') as tmp:
        iconset = Path(tmp) / 'AppIcon.iconset'
        iconset.mkdir()
        for name, size in sizes.items():
            write_png(iconset / name, size, size, render(size))
        destination.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(['iconutil', '-c', 'icns', str(iconset), '-o', str(destination)], check=True)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
