#!/usr/bin/env python3
"""
oled_status.py — Headless Linux OLED status dashboard for UniFi Cloud Key Gen 2 Plus.

Targets /dev/fb0 (Visionox SP8110, 160x60, 16 bpp RGB565, monochrome/single-color OLED).
Zero heavy dependencies: uses Python stdlib + psutil (already installed on UCK-G2-Plus),
with optional numpy acceleration for RGB565 framebuffer packing.

Pages:
  0: SYS  — IP address, CPU %, 8-core bargraph, live CPU sparkline, CPU clock, load, RAM, uptime, clock
  1: NET  — Interface IP/speed, dual live RX/TX sparklines & rates, cumulative totals, TCP count
  2: DSK  — Storage usage bars for /, /data, SATA (/dev/sda), and microSD or zram swap
  3: INF  — Hardware specs (CPU/OS/kernel/procs), SoC/PMIC/board thermals, load avg, live CPU clock

Header (all pages):
  Rounded page badge, contextual subtitle, page dots, live heartbeat pulse, and SoC temperature.

Hardware button (optional):
  Reads /dev/input/event1 (gpio-keys reset button, BTN_0 = 256):
    - Short press (< 1.2s): wake display if sleeping, or cycle to next page
    - Long press  (>= 1.2s): cycle brightness level (0 -> 4 -> 8 -> 12 -> 15)
"""

from __future__ import annotations

import argparse
import collections
import datetime
import fcntl
import glob
import os
import select
import signal
import socket
import struct
import sys
import time
import zlib
from typing import Deque, Dict, List, Optional, Sequence, Tuple

try:
    import psutil
except ImportError:
    print("Error: python3-psutil is required.", file=sys.stderr)
    sys.exit(1)

try:
    import numpy as np  # type: ignore
except ImportError:
    np = None

# ---------------------------------------------------------------------------
# Display constants
# ---------------------------------------------------------------------------
FB_W = 160
FB_H = 60
FB_BYTES = FB_W * FB_H * 2  # 16 bpp RGB565
BACKLIGHT_PATH = "/sys/class/backlight/fb_sp8110/brightness"
RESET_EVENT_PATH = "/dev/input/event1"
RESET_KEY_CODE = 256  # BTN_0 (gpio-keys)
INPUT_EVENT_FMT = "QQHHI"
INPUT_EVENT_SIZE = struct.calcsize(INPUT_EVENT_FMT)

# Luminance palette (0..255). Converted to RGB565 gray, or thresholded with --mono.
COL_BG = 0
COL_DIM = 72
COL_MID = 152
COL_HI = 224
COL_FG = 255

# ---------------------------------------------------------------------------
# Crisp pixel-aligned bitmap fonts (no blurry scaling on 160x60 OLED)
# ---------------------------------------------------------------------------
# 5x7 font: each glyph is 7 strings of 5 chars ('#' = on, '.' = off)
FONT_5X7: Dict[str, Tuple[str, ...]] = {
    " ": (".....", ".....", ".....", ".....", ".....", ".....", "....."),
    "!": ("..#..", "..#..", "..#..", "..#..", "..#..", ".....", "..#.."),
    '"': (".#.#.", ".#.#.", ".....", ".....", ".....", ".....", "....."),
    "#": (".#.#.", ".#.#.", "#####", ".#.#.", "#####", ".#.#.", ".#.#."),
    "$": ("..#..", ".####", "#.#..", ".###.", "..#.#", "####.", "..#.."),
    "%": ("##..#", "##.#.", "..#..", "..#..", ".#...", ".#.##", "#..##"),
    "&": (".##..", "#..#.", "#.#..", ".#...", "#.#.#", "#..#.", ".##.#"),
    "'": ("..#..", "..#..", ".#...", ".....", ".....", ".....", "....."),
    "(": ("...#.", "..#..", ".#...", ".#...", ".#...", "..#..", "...#."),
    ")": (".#...", "..#..", "...#.", "...#.", "...#.", "..#..", ".#..."),
    "*": (".....", "#.#.#", ".###.", "#####", ".###.", "#.#.#", "....."),
    "+": (".....", "..#..", "..#..", "#####", "..#..", "..#..", "....."),
    ",": (".....", ".....", ".....", ".....", "..#..", "..#..", ".#..."),
    "-": (".....", ".....", ".....", "#####", ".....", ".....", "....."),
    ".": (".....", ".....", ".....", ".....", ".....", ".##..", ".##.."),
    "/": ("....#", "...#.", "...#.", "..#..", ".#...", ".#...", "#...."),
    "0": (".###.", "#...#", "#..##", "#.#.#", "##..#", "#...#", ".###."),
    "1": ("..#..", ".##..", "..#..", "..#..", "..#..", "..#..", ".###."),
    "2": (".###.", "#...#", "....#", "..##.", ".#...", "#....", "#####"),
    "3": ("####.", "....#", "....#", ".###.", "....#", "....#", "####."),
    "4": ("...#.", "..##.", ".#.#.", "#..#.", "#####", "...#.", "...#."),
    "5": ("#####", "#....", "####.", "....#", "....#", "#...#", ".###."),
    "6": (".###.", "#....", "####.", "#...#", "#...#", "#...#", ".###."),
    "7": ("#####", "....#", "...#.", "..#..", ".#...", ".#...", ".#..."),
    "8": (".###.", "#...#", "#...#", ".###.", "#...#", "#...#", ".###."),
    "9": (".###.", "#...#", "#...#", ".####", "....#", "....#", ".###."),
    ":": (".....", "..#..", "..#..", ".....", "..#..", "..#..", "....."),
    ";": (".....", "..#..", "..#..", ".....", "..#..", "..#..", ".#..."),
    "<": ("...#.", "..#..", ".#...", "#....", ".#...", "..#..", "...#."),
    "=": (".....", ".....", "#####", ".....", "#####", ".....", "....."),
    ">": (".#...", "..#..", "...#.", "....#", "...#.", "..#..", ".#..."),
    "?": (".###.", "#...#", "....#", "..##.", "..#..", ".....", "..#.."),
    "@": (".###.", "#...#", "#.###", "#.#.#", "#.###", "#....", ".###."),
    "A": (".###.", "#...#", "#...#", "#####", "#...#", "#...#", "#...#"),
    "B": ("####.", "#...#", "#...#", "####.", "#...#", "#...#", "####."),
    "C": (".####", "#....", "#....", "#....", "#....", "#....", ".####"),
    "D": ("####.", "#...#", "#...#", "#...#", "#...#", "#...#", "####."),
    "E": ("#####", "#....", "#....", "####.", "#....", "#....", "#####"),
    "F": ("#####", "#....", "#....", "####.", "#....", "#....", "#...."),
    "G": (".####", "#....", "#....", "#.###", "#...#", "#...#", ".###."),
    "H": ("#...#", "#...#", "#...#", "#####", "#...#", "#...#", "#...#"),
    "I": (".###.", "..#..", "..#..", "..#..", "..#..", "..#..", ".###."),
    "J": ("..###", "...#.", "...#.", "...#.", "#..#.", "#..#.", ".##.."),
    "K": ("#...#", "#..#.", "#.#..", "##...", "#.#..", "#..#.", "#...#"),
    "L": ("#....", "#....", "#....", "#....", "#....", "#....", "#####"),
    "M": ("#...#", "##.##", "#.#.#", "#.#.#", "#...#", "#...#", "#...#"),
    "N": ("#...#", "##..#", "#.#.#", "#..##", "#...#", "#...#", "#...#"),
    "O": (".###.", "#...#", "#...#", "#...#", "#...#", "#...#", ".###."),
    "P": ("####.", "#...#", "#...#", "####.", "#....", "#....", "#...."),
    "Q": (".###.", "#...#", "#...#", "#...#", "#.#.#", "#..#.", ".##.#"),
    "R": ("####.", "#...#", "#...#", "####.", "#.#..", "#..#.", "#...#"),
    "S": (".####", "#....", "#....", ".###.", "....#", "....#", "####."),
    "T": ("#####", "..#..", "..#..", "..#..", "..#..", "..#..", "..#.."),
    "U": ("#...#", "#...#", "#...#", "#...#", "#...#", "#...#", ".###."),
    "V": ("#...#", "#...#", "#...#", "#...#", ".#.#.", ".#.#.", "..#.."),
    "W": ("#...#", "#...#", "#...#", "#.#.#", "#.#.#", "##.##", "#...#"),
    "X": ("#...#", "#...#", ".#.#.", "..#..", ".#.#.", "#...#", "#...#"),
    "Y": ("#...#", "#...#", ".#.#.", "..#..", "..#..", "..#..", "..#.."),
    "Z": ("#####", "....#", "...#.", "..#..", ".#...", "#....", "#####"),
    "[": (".###.", ".#...", ".#...", ".#...", ".#...", ".#...", ".###."),
    "\\": ("#....", ".#...", ".#...", "..#..", "...#.", "...#.", "....#"),
    "]": (".###.", "...#.", "...#.", "...#.", "...#.", "...#.", ".###."),
    "^": ("..#..", ".#.#.", "#...#", ".....", ".....", ".....", "....."),
    "_": (".....", ".....", ".....", ".....", ".....", ".....", "#####"),
    "`": (".#...", "..#..", ".....", ".....", ".....", ".....", "....."),
    "a": (".....", ".....", ".###.", "....#", ".####", "#...#", ".####"),
    "b": ("#....", "#....", "####.", "#...#", "#...#", "#...#", "####."),
    "c": (".....", ".....", ".###.", "#....", "#....", "#....", ".###."),
    "d": ("....#", "....#", ".####", "#...#", "#...#", "#...#", ".####"),
    "e": (".....", ".....", ".###.", "#...#", "#####", "#....", ".###."),
    "f": ("..##.", ".#...", "####.", ".#...", ".#...", ".#...", ".#..."),
    "g": (".....", ".....", ".####", "#...#", ".####", "....#", ".###."),
    "h": ("#....", "#....", "####.", "#...#", "#...#", "#...#", "#...#"),
    "i": ("..#..", ".....", ".##..", "..#..", "..#..", "..#..", ".###."),
    "j": ("...#.", ".....", "..##.", "...#.", "...#.", "#..#.", ".##.."),
    "k": ("#....", "#....", "#..#.", "#.#..", "##...", "#.#..", "#..#."),
    "l": (".##..", "..#..", "..#..", "..#..", "..#..", "..#..", ".###."),
    "m": (".....", ".....", "##.#.", "#.#.#", "#.#.#", "#...#", "#...#"),
    "n": (".....", ".....", "####.", "#...#", "#...#", "#...#", "#...#"),
    "o": (".....", ".....", ".###.", "#...#", "#...#", "#...#", ".###."),
    "p": (".....", ".....", "####.", "#...#", "####.", "#....", "#...."),
    "q": (".....", ".....", ".####", "#...#", ".####", "....#", "....#"),
    "r": (".....", ".....", "#.##.", "##...", "#....", "#....", "#...."),
    "s": (".....", ".....", ".####", "#....", ".###.", "....#", "####."),
    "t": (".#...", ".#...", "####.", ".#...", ".#...", ".#..#", "..##."),
    "u": (".....", ".....", "#...#", "#...#", "#...#", "#..##", ".##.#"),
    "v": (".....", ".....", "#...#", "#...#", "#...#", ".#.#.", "..#.."),
    "w": (".....", ".....", "#...#", "#...#", "#.#.#", "#.#.#", ".#.#."),
    "x": (".....", ".....", "#...#", ".#.#.", "..#..", ".#.#.", "#...#"),
    "y": (".....", ".....", "#...#", "#...#", ".####", "....#", ".###."),
    "z": (".....", ".....", "#####", "...#.", "..#..", ".#...", "#####"),
    "|": ("..#..", "..#..", "..#..", "..#..", "..#..", "..#..", "..#.."),
    "~": (".....", ".#.#.", "#.#..", ".....", ".....", ".....", "....."),
    "°": (".##..", "#..#.", ".##..", ".....", ".....", ".....", "....."),
    "▼": (".....", "#####", ".###.", "..#..", ".....", ".....", "....."),
    "▲": (".....", "..#..", ".###.", "#####", ".....", ".....", "....."),
}

# 3x5 micro font (uppercase/digits/punctuation) for crisp compact labels
FONT_3X5: Dict[str, Tuple[str, ...]] = {
    " ": ("...", "...", "...", "...", "..."),
    "!": (".#.", ".#.", ".#.", "...", ".#."),
    "%": ("#.#", "..#", ".#.", "#..", "#.#"),
    "(": (".#.", "#..", "#..", "#..", ".#."),
    ")": (".#.", "..#", "..#", "..#", ".#."),
    "+": ("...", ".#.", "###", ".#.", "..."),
    "-": ("...", "...", "###", "...", "..."),
    ".": ("...", "...", "...", "...", ".#."),
    "/": ("..#", "..#", ".#.", "#..", "#.."),
    ":": ("...", ".#.", "...", ".#.", "..."),
    "_": ("...", "...", "...", "...", "###"),
    "0": ("###", "#.#", "#.#", "#.#", "###"),
    "1": (".#.", "##.", ".#.", ".#.", "###"),
    "2": ("###", "..#", "###", "#..", "###"),
    "3": ("###", "..#", ".##", "..#", "###"),
    "4": ("#.#", "#.#", "###", "..#", "..#"),
    "5": ("###", "#..", "###", "..#", "###"),
    "6": ("###", "#..", "###", "#.#", "###"),
    "7": ("###", "..#", ".#.", ".#.", ".#."),
    "8": ("###", "#.#", "###", "#.#", "###"),
    "9": ("###", "#.#", "###", "..#", "###"),
    "A": (".#.", "#.#", "###", "#.#", "#.#"),
    "B": ("##.", "#.#", "##.", "#.#", "##."),
    "C": (".##", "#..", "#..", "#..", ".##"),
    "D": ("##.", "#.#", "#.#", "#.#", "##."),
    "E": ("###", "#..", "##.", "#..", "###"),
    "F": ("###", "#..", "##.", "#..", "#.."),
    "G": (".##", "#..", "#.#", "#.#", ".##"),
    "H": ("#.#", "#.#", "###", "#.#", "#.#"),
    "I": ("###", ".#.", ".#.", ".#.", "###"),
    "J": ("..#", "..#", "..#", "#.#", "###"),
    "K": ("#.#", "#.#", "##.", "#.#", "#.#"),
    "L": ("#..", "#..", "#..", "#..", "###"),
    "M": ("#.#", "###", "#.#", "#.#", "#.#"),
    "N": ("##.", "#.#", "#.#", "#.#", "#.#"),
    "O": (".#.", "#.#", "#.#", "#.#", ".#."),
    "P": ("##.", "#.#", "##.", "#..", "#.."),
    "Q": (".#.", "#.#", "#.#", ".##", "..#"),
    "R": ("##.", "#.#", "##.", "#.#", "#.#"),
    "S": (".##", "#..", ".#.", "..#", "##."),
    "T": ("###", ".#.", ".#.", ".#.", ".#."),
    "U": ("#.#", "#.#", "#.#", "#.#", "###"),
    "V": ("#.#", "#.#", "#.#", "#.#", ".#."),
    "W": ("#.#", "#.#", "#.#", "###", "#.#"),
    "X": ("#.#", "#.#", ".#.", "#.#", "#.#"),
    "Y": ("#.#", "#.#", ".#.", ".#.", ".#."),
    "Z": ("###", "..#", ".#.", "#..", "###"),
    "°": (".#.", "#.#", ".#.", "...", "..."),
    "▼": ("...", "###", ".#.", "...", "..."),
    "▲": ("...", ".#.", "###", "...", "..."),
}

# Tiny 5x5 glyphs for custom icons
ICON_DOWN = (
    "..#..",
    "..#..",
    "#.#.#",
    ".###.",
    "..#..",
)
ICON_UP = (
    "..#..",
    ".###.",
    "#.#.#",
    "..#..",
    "..#..",
)


# ---------------------------------------------------------------------------
# Lightweight 8-bit grayscale Canvas
# ---------------------------------------------------------------------------
class Canvas:
    def __init__(self, width: int = FB_W, height: int = FB_H, bg: int = COL_BG):
        self.w = width
        self.h = height
        self.buf = bytearray([bg]) * (width * height)

    def clear(self, color: int = COL_BG) -> None:
        self.buf[:] = bytes([color]) * (self.w * self.h)

    def px(self, x: int, y: int, color: int = COL_FG) -> None:
        if 0 <= x < self.w and 0 <= y < self.h:
            self.buf[y * self.w + x] = color

    def hline(self, x: int, y: int, length: int, color: int = COL_FG) -> None:
        if y < 0 or y >= self.h or length <= 0:
            return
        x0 = max(0, x)
        x1 = min(self.w, x + length)
        if x1 > x0:
            start = y * self.w + x0
            self.buf[start : start + (x1 - x0)] = bytes([color]) * (x1 - x0)

    def vline(self, x: int, y: int, length: int, color: int = COL_FG) -> None:
        if x < 0 or x >= self.w or length <= 0:
            return
        y0 = max(0, y)
        y1 = min(self.h, y + length)
        w = self.w
        for yy in range(y0, y1):
            self.buf[yy * w + x] = color

    def rect(self, x: int, y: int, w: int, h: int, color: int = COL_FG) -> None:
        if w <= 0 or h <= 0:
            return
        self.hline(x, y, w, color)
        self.hline(x, y + h - 1, w, color)
        self.vline(x, y, h, color)
        self.vline(x + w - 1, y, h, color)

    def fill_rect(self, x: int, y: int, w: int, h: int, color: int = COL_FG) -> None:
        if w <= 0 or h <= 0:
            return
        x0 = max(0, x)
        x1 = min(self.w, x + w)
        if x1 <= x0:
            return
        span = bytes([color]) * (x1 - x0)
        y0 = max(0, y)
        y1 = min(self.h, y + h)
        cw = self.w
        for yy in range(y0, y1):
            idx = yy * cw + x0
            self.buf[idx : idx + (x1 - x0)] = span

    def pill(self, x: int, y: int, w: int, h: int, color: int = COL_FG) -> None:
        """Rounded-corner filled rectangle (1px corner cut)."""
        if w < 3 or h < 3:
            self.fill_rect(x, y, w, h, color)
            return
        self.fill_rect(x + 1, y, w - 2, h, color)
        self.fill_rect(x, y + 1, w, h - 2, color)

    def dashed_hline(self, x: int, y: int, length: int, color: int = COL_DIM, step: int = 3) -> None:
        for dx in range(0, length, step):
            self.px(x + dx, y, color)

    def icon(self, x: int, y: int, bitmap: Sequence[str], color: int = COL_FG) -> None:
        for r, row in enumerate(bitmap):
            for c, ch in enumerate(row):
                if ch == "#":
                    self.px(x + c, y + r, color)

    def text_width(self, s: str, font: str = "5x7", scale: int = 1) -> int:
        if not s:
            return 0
        gw, step = (3, 4) if font == "3x5" else (5, 6)
        return (len(s) * step - 1) * scale

    def text(
        self,
        x: int,
        y: int,
        s: str,
        color: int = COL_FG,
        font: str = "5x7",
        scale: int = 1,
        align: str = "left",
    ) -> int:
        if font == "3x5":
            table = FONT_3X5
            s_draw = s.upper()
            gw, step = 3, 4
        else:
            table = FONT_5X7
            s_draw = s
            gw, step = 5, 6

        tw = self.text_width(s_draw, font=font, scale=scale)
        if align == "right":
            x -= tw
        elif align == "center":
            x -= tw // 2

        cx = x
        for ch in s_draw:
            glyph = table.get(ch) or table.get(ch.upper()) or table[" "]
            if scale == 1:
                for ry, row in enumerate(glyph):
                    for rx, bit in enumerate(row):
                        if bit == "#":
                            self.px(cx + rx, y + ry, color)
            else:
                for ry, row in enumerate(glyph):
                    for rx, bit in enumerate(row):
                        if bit == "#":
                            self.fill_rect(cx + rx * scale, y + ry * scale, scale, scale, color)
            cx += step * scale
        return cx

    def progress_bar(
        self,
        x: int,
        y: int,
        w: int,
        h: int,
        pct: float,
        segmented: bool = True,
        border_col: int = COL_MID,
        fill_col: int = COL_FG,
    ) -> None:
        pct = max(0.0, min(100.0, pct))
        self.rect(x, y, w, h, border_col)
        inner_x = x + 2
        inner_y = y + 2
        inner_w = max(0, w - 4)
        inner_h = max(0, h - 4)
        fill_w = int(round(inner_w * pct / 100.0))
        if fill_w <= 0 or inner_h <= 0:
            return
        if segmented:
            # 3px filled block, 1px gap
            dx = 0
            while dx < fill_w:
                bw = min(3, fill_w - dx)
                self.fill_rect(inner_x + dx, inner_y, bw, inner_h, fill_col)
                dx += 4
        else:
            self.fill_rect(inner_x, inner_y, fill_w, inner_h, fill_col)

    def sparkline(
        self,
        x: int,
        y: int,
        w: int,
        h: int,
        samples: Sequence[float],
        max_val: float,
        border_col: int = COL_DIM,
        fill_col: int = COL_MID,
        peak_col: int = COL_FG,
    ) -> None:
        self.rect(x, y, w, h, border_col)
        inner_w = max(0, w - 2)
        inner_h = max(0, h - 2)
        if inner_w == 0 or inner_h == 0 or not samples:
            return
        scale_max = max(max_val, 1e-6)
        tail = list(samples)[-inner_w:]
        start_x = x + 1 + (inner_w - len(tail))
        bottom_y = y + h - 2
        for i, val in enumerate(tail):
            frac = max(0.0, min(1.0, val / scale_max))
            bar_h = int(round(frac * inner_h))
            if bar_h > 0:
                if bar_h > 1:
                    self.vline(start_x + i, bottom_y - bar_h + 1, bar_h - 1, fill_col)
                self.px(start_x + i, bottom_y - bar_h + 1, peak_col)

    def to_rgb565(self, rotate: int = 0, mono: bool = False) -> bytes:
        data = self.buf
        if mono:
            data = bytearray(255 if v >= 120 else 0 for v in data)
        if rotate == 180:
            data = data[::-1]
        if np is not None:
            arr = np.frombuffer(data, dtype=np.uint8)
            r = (arr >> 3).astype(np.uint16) << 11
            g = (arr >> 2).astype(np.uint16) << 5
            b = (arr >> 3).astype(np.uint16)
            return (r | g | b).astype("<u2").tobytes()
        # Pure Python fallback
        out = bytearray(len(data) * 2)
        pack_into = struct.pack_into
        for i, v in enumerate(data):
            rgb565 = ((v >> 3) << 11) | ((v >> 2) << 5) | (v >> 3)
            pack_into("<H", out, i * 2, rgb565)
        return bytes(out)

    def save_png(self, path: str, scale: int = 1, mono: bool = False, tint: Tuple[int, int, int] = (232, 245, 255)) -> None:
        """Minimal zero-dependency PNG writer (RGB truecolor) for layout previews."""
        sw = self.w * scale
        sh = self.h * scale
        tr, tg, tb = tint
        raw = bytearray()
        for y in range(self.h):
            row = bytearray([0])  # filter type 0
            base = y * self.w
            for x in range(self.w):
                v = self.buf[base + x]
                if mono:
                    v = 255 if v >= 120 else 0
                if v == 0:
                    px_bytes = b"\x08\x0a\x0d"  # deep OLED black
                else:
                    r = (tr * v) // 255
                    g = (tg * v) // 255
                    b = (tb * v) // 255
                    px_bytes = bytes((r, g, b))
                if scale == 1:
                    row.extend(px_bytes)
                else:
                    row.extend(px_bytes * scale)
            for _ in range(scale):
                raw.extend(row)

        def chunk(ctype: bytes, payload: bytes) -> bytes:
            crc = zlib.crc32(ctype + payload) & 0xFFFFFFFF
            return struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", crc)

        ihdr = struct.pack(">IIBBBBB", sw, sh, 8, 2, 0, 0, 0)
        png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b"")
        with open(path, "wb") as f:
            f.write(png)


# ---------------------------------------------------------------------------
# System metrics collector
# ---------------------------------------------------------------------------
def _read_text(path: str) -> Optional[str]:
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read().strip()
    except OSError:
        return None


def _read_int(path: str) -> Optional[int]:
    txt = _read_text(path)
    if txt is None:
        return None
    try:
        return int(txt)
    except ValueError:
        return None


def _read_thermal_c(tz_name_prefixes: Tuple[str, ...]) -> Optional[float]:
    temps: List[float] = []
    for path in glob.glob("/sys/class/thermal/thermal_zone*"):
        t_type = _read_text(os.path.join(path, "type")) or ""
        if any(t_type.startswith(p) for p in tz_name_prefixes):
            raw = _read_int(os.path.join(path, "temp"))
            if raw is None or raw <= -100:
                continue
            # APQ8053 quirk: pm8953_tz & battery are milli-C (> 1000), tsens_tz_sensor* are deci-C (~300..900)
            if raw > 1500:
                temps.append(raw / 1000.0)
            elif raw > 120:
                temps.append(raw / 10.0)
            else:
                temps.append(float(raw))
    return max(temps) if temps else None


def _read_os_short() -> str:
    txt = _read_text("/etc/os-release") or ""
    name = ""
    ver = ""
    for line in txt.splitlines():
        if line.startswith("ID="):
            name = line.split("=", 1)[1].strip().strip('"')
        elif line.startswith("VERSION_ID="):
            ver = line.split("=", 1)[1].strip().strip('"')
    short = {"debian": "DEB", "ubuntu": "UBU"}.get(name.lower(), name[:3].upper() or "LNX")
    return f"{short} {ver}" if ver else short


def fmt_freq(khz: Optional[int]) -> str:
    if khz is None or khz <= 0:
        return "--"
    if khz >= 1000000:
        return f"{khz / 1000000.0:.1f}G"
    return f"{khz / 1000.0:.0f}M"


def fmt_bytes(n: float, compact_m: bool = False) -> str:
    n = max(0.0, float(n))
    for unit in ("B", "K", "M", "G", "T"):
        if n < 1024.0 or unit == "T":
            if unit in ("B", "K") or (compact_m and unit == "M" and n >= 10):
                return f"{n:.0f}{unit}"
            return f"{n:.1f}{unit}"
        n /= 1024.0
    return f"{n:.1f}T"


def fmt_rate(bps: float) -> str:
    bps = max(0.0, float(bps))
    if bps < 1000:
        return f"{bps:.0f}B/s"
    if bps < 1000 * 1000:
        val = bps / 1024.0
        return f"{val:.0f}K/s" if val >= 10 else f"{val:.1f}K/s"
    val = bps / (1024.0 * 1024.0)
    return f"{val:.0f}M/s" if val >= 100 else f"{val:.1f}M/s"


def fmt_uptime(seconds: float) -> str:
    s = int(max(0, seconds))
    d, rem = divmod(s, 86400)
    h, rem = divmod(rem, 3600)
    m, _ = divmod(rem, 60)
    if d >= 100:
        return f"{d}d{h:02d}h"
    if d > 0:
        return f"{d}d{h:02d}h{m:02d}m"
    if h > 0:
        return f"{h}h{m:02d}m"
    return f"{m}m{s % 60:02d}s"


def find_mount_for_dev_prefix(prefix: str) -> Optional[str]:
    best_mnt: Optional[str] = None
    best_size = -1
    try:
        for part in psutil.disk_partitions(all=False):
            real_dev = os.path.realpath(part.device)
            if part.device.startswith(prefix) or real_dev.startswith(prefix):
                try:
                    sz = psutil.disk_usage(part.mountpoint).total
                except OSError:
                    sz = 0
                if sz > best_size:
                    best_size = sz
                    best_mnt = part.mountpoint
    except Exception:
        pass
    return best_mnt


def find_sata_disk() -> Tuple[Optional[str], int]:
    """Return (dev_name like 'sda'/'sdb', size_bytes) for the internal SATA bay, or (None, 0)."""
    candidates = sorted(glob.glob("/sys/block/sd*"))
    if not candidates:
        return (None, 0)

    def _info(sys_path: str) -> Tuple[str, int, bool]:
        name = os.path.basename(sys_path)
        sectors = _read_int(os.path.join(sys_path, "size")) or 0
        try:
            real = os.path.realpath(sys_path)
        except OSError:
            real = ""
        is_internal_bay = ("/2-1.2/" in real) or ("usb-0:1.2" in real)
        return (name, sectors * 512, is_internal_bay)

    infos = [_info(p) for p in candidates]
    # Prefer internal ASM1153E SATA bridge (USB port 2-1.2), then any non-empty sd* device
    for name, sz, is_bay in infos:
        if is_bay and sz > 0:
            return (name, sz)
    for name, sz, _ in infos:
        if sz > 0:
            return (name, sz)
    return (None, 0)


class Metrics:
    def __init__(self, iface: Optional[str] = None, history_len: int = 80):
        self.forced_iface = iface
        self.history_len = history_len
        self.cpu_hist: Deque[float] = collections.deque([0.0] * history_len, maxlen=history_len)
        self.rx_hist: Deque[float] = collections.deque([0.0] * history_len, maxlen=history_len)
        self.tx_hist: Deque[float] = collections.deque([0.0] * history_len, maxlen=history_len)
        self._last_net_t = time.monotonic()
        self._last_net_io: Dict[str, Tuple[int, int]] = {}
        # Prime psutil CPU counters
        psutil.cpu_percent(interval=None, percpu=True)

    def _pick_iface(self) -> Tuple[str, str, bool, int]:
        """Return (name, ipv4, is_up, speed_mbps)."""
        addrs = psutil.net_if_addrs()
        stats = psutil.net_if_stats()
        candidates: List[str] = []
        if self.forced_iface:
            candidates = [self.forced_iface]
        else:
            if "eth0" in addrs:
                candidates.append("eth0")
            for name in sorted(addrs.keys()):
                if name in ("lo", "sit0") or name in candidates:
                    continue
                if name.startswith(("veth", "docker", "br-")):
                    continue
                candidates.append(name)
            if not candidates:
                candidates = ["eth0"]

        best = (candidates[0], "NO IP", False, 0)
        for name in candidates:
            st = stats.get(name)
            is_up = bool(st.isup) if st else False
            speed = int(st.speed) if st else 0
            ipv4 = ""
            for a in addrs.get(name, []):
                if a.family == socket.AF_INET and a.address and not a.address.startswith("127."):
                    ipv4 = a.address
                    break
            if ipv4 and is_up:
                return (name, ipv4, True, speed)
            if ipv4:
                best = (name, ipv4, is_up, speed)
            elif name == candidates[0]:
                best = (name, "NO IP", is_up, speed)
        return best

    def sample(self) -> Dict:
        now = time.monotonic()
        cores = psutil.cpu_percent(interval=None, percpu=True)
        cpu = sum(cores) / len(cores) if cores else 0.0
        self.cpu_hist.append(cpu)

        vm = psutil.virtual_memory()
        sw = psutil.swap_memory()
        load1, load5, load15 = os.getloadavg()
        uptime_s = time.time() - psutil.boot_time()

        iface, ipv4, link_up, speed_mbps = self._pick_iface()
        net_all = psutil.net_io_counters(pernic=True)
        nio = net_all.get(iface)
        rx_bps = tx_bps = 0.0
        rx_tot = tx_tot = 0
        if nio:
            rx_tot, tx_tot = nio.bytes_recv, nio.bytes_sent
            prev = self._last_net_io.get(iface)
            dt = max(0.05, now - self._last_net_t)
            if prev is not None:
                rx_bps = max(0.0, (rx_tot - prev[0]) / dt)
                tx_bps = max(0.0, (tx_tot - prev[1]) / dt)
            self._last_net_io[iface] = (rx_tot, tx_tot)
        self._last_net_t = now
        self.rx_hist.append(rx_bps)
        self.tx_hist.append(tx_bps)

        try:
            tcp_count = len([c for c in psutil.net_connections(kind="tcp") if c.status == "ESTABLISHED"])
        except Exception:
            tcp_count = -1

        # Storage
        root_du = data_du = sata_du = sd_du = None
        try:
            root_du = psutil.disk_usage("/")
        except Exception:
            pass
        if os.path.ismount("/data"):
            try:
                data_du = psutil.disk_usage("/data")
            except Exception:
                pass
        sata_dev, sata_size = find_sata_disk()
        sata_present = sata_dev is not None
        sata_mnt = find_mount_for_dev_prefix(f"/dev/{sata_dev}") if sata_dev else None
        if sata_mnt:
            try:
                sata_du = psutil.disk_usage(sata_mnt)
            except Exception:
                pass
        sd_mnt = find_mount_for_dev_prefix("/dev/mmcblk1")
        if sd_mnt:
            try:
                sd_du = psutil.disk_usage(sd_mnt)
            except Exception:
                pass

        # Thermals (real hardware sensors only — skip dummy battery sensor)
        soc_c = _read_thermal_c(("tsens_tz_sensor",))
        pmic_c = _read_thermal_c(("pm8953_tz",))
        amb_c = _read_thermal_c(("xo_therm",))

        # CPU frequency & static hardware identity
        cpu_cur_khz = _read_int("/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq")
        cpu_max_khz = _read_int("/sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq")

        return {
            "hostname": os.uname().nodename,
            "os_short": _read_os_short(),
            "kernel": os.uname().release.split("-")[0],
            "clock": datetime.datetime.now().strftime("%H:%M"),
            "uptime_s": uptime_s,
            "cpu": cpu,
            "cpu_count": len(cores) or os.cpu_count() or 8,
            "cpu_cur_khz": cpu_cur_khz,
            "cpu_max_khz": cpu_max_khz,
            "cores": cores,
            "cpu_hist": list(self.cpu_hist),
            "mem_pct": vm.percent,
            "mem_used": vm.used,
            "mem_total": vm.total,
            "swap_pct": sw.percent,
            "swap_used": sw.used,
            "swap_total": sw.total,
            "load": (load1, load5, load15),
            "procs": len(psutil.pids()),
            "iface": iface,
            "ipv4": ipv4,
            "link_up": link_up,
            "speed_mbps": speed_mbps,
            "rx_bps": rx_bps,
            "tx_bps": tx_bps,
            "rx_tot": rx_tot,
            "tx_tot": tx_tot,
            "rx_hist": list(self.rx_hist),
            "tx_hist": list(self.tx_hist),
            "tcp_count": tcp_count,
            "root_du": root_du,
            "data_du": data_du,
            "sata_present": sata_present,
            "sata_dev": sata_dev,
            "sata_size": sata_size,
            "sata_mnt": sata_mnt,
            "sata_du": sata_du,
            "sd_mnt": sd_mnt,
            "sd_du": sd_du,
            "soc_c": soc_c,
            "pmic_c": pmic_c,
            "amb_c": amb_c,
        }


# ---------------------------------------------------------------------------
# Rendering — 4 crisp pages (SYS, NET, DSK, INF)
# ---------------------------------------------------------------------------
def draw_header(
    cv: Canvas,
    badge: str,
    subtitle: str,
    page_idx: int,
    page_cnt: int,
    m: Dict,
    cycle_frac: float,
    pulse_on: bool = True,
) -> None:
    # Left inverted rounded badge
    bw = cv.text_width(badge, font="3x5") + 6
    cv.pill(1, 1, bw, 9, COL_FG)
    cv.text(4, 3, badge, color=COL_BG, font="3x5")

    # Contextual subtitle (full IPv4 fits cleanly here on SYS page!)
    max_chars_5x7 = max(0, (116 - (bw + 4)) // 6)
    sub = subtitle[:max_chars_5x7]
    cv.text(bw + 4, 2, sub, color=COL_FG, font="5x7")

    # Page dots (4 pages -> 18px)
    dots_w = page_cnt * 3 + (page_cnt - 1) * 2
    dx = 138 - dots_w
    for i in range(page_cnt):
        if i == page_idx:
            cv.fill_rect(dx, 4, 3, 3, COL_FG)
        else:
            cv.px(dx + 1, 5, COL_MID)
        dx += 5

    # Top-right: live heartbeat pixel + SoC temperature
    soc_c = m["soc_c"]
    hot = soc_c is not None and soc_c >= 65.0
    hb_col = COL_FG if (hot or pulse_on) else COL_DIM
    cv.fill_rect(141, 4, 2, 2, hb_col)
    t_lbl = f"{soc_c:.0f}°" if soc_c is not None else "--°"
    cv.text(158, 3, t_lbl, color=COL_FG, font="3x5", align="right")

    # Divider line + subtle page-timer progress bar
    cv.hline(0, 11, FB_W, COL_DIM)
    prog_w = int(round(FB_W * max(0.0, min(1.0, cycle_frac))))
    if prog_w > 0:
        cv.hline(0, 11, prog_w, COL_HI)


def render_page_sys(cv: Canvas, m: Dict, page_idx: int, page_cnt: int, cycle_frac: float, pulse_on: bool = True) -> None:
    cv.clear(COL_BG)
    header_sub = m["ipv4"] if m["ipv4"] != "NO IP" else m["hostname"]
    draw_header(cv, "SYS", header_sub, page_idx, page_cnt, m, cycle_frac, pulse_on)

    # Row 1: CPU bar + percentage | Live CPU clock
    cv.text(2, 16, "CPU", color=COL_MID, font="3x5")
    cv.progress_bar(16, 15, 52, 7, m["cpu"], segmented=True)
    cv.text(94, 15, f"{m['cpu']:.0f}%", color=COL_FG, font="5x7", align="right")

    cv.vline(97, 15, 31, COL_DIM)
    cv.text(101, 16, "CLK", color=COL_MID, font="3x5")
    cv.text(158, 15, fmt_freq(m["cpu_cur_khz"]), color=COL_FG, font="5x7", align="right")

    # Row 2: 8-core mini equalizer + live CPU sparkline | Load
    cores = m["cores"] or [0.0] * 8
    eq_x, eq_bottom, eq_h = 2, 35, 10
    cv.hline(eq_x, eq_bottom, 39, COL_DIM)
    for i, cval in enumerate(cores[:8]):
        bh = max(1, int(round(eq_h * max(0.0, min(100.0, cval)) / 100.0)))
        col = COL_FG if cval >= 60 else COL_HI
        cv.fill_rect(eq_x + i * 5, eq_bottom - bh, 3, bh, col)
    cv.sparkline(44, 25, 50, 11, m["cpu_hist"], max_val=100.0)

    cv.text(101, 28, "LD", color=COL_MID, font="3x5")
    cv.text(158, 27, f"{m['load'][0]:.2f}", color=COL_FG, font="5x7", align="right")

    # Row 3: RAM bar + percentage | Used/Total
    cv.text(2, 40, "RAM", color=COL_MID, font="3x5")
    cv.progress_bar(16, 39, 52, 7, m["mem_pct"], segmented=True)
    cv.text(94, 39, f"{m['mem_pct']:.0f}%", color=COL_FG, font="5x7", align="right")

    used_g = m["mem_used"] / (1024.0 ** 3)
    tot_g = m["mem_total"] / (1024.0 ** 3)
    cv.text(158, 40, f"{used_g:.1f}/{tot_g:.1f}G", color=COL_FG, font="3x5", align="right")

    # Bottom status strip: Uptime + link speed / clock
    cv.hline(0, 48, FB_W, COL_DIM)
    cv.text(2, 52, "UP", color=COL_MID, font="3x5")
    cv.text(13, 51, fmt_uptime(m["uptime_s"]), color=COL_FG, font="5x7")

    if m["link_up"] and m["speed_mbps"] >= 1000:
        cv.pill(104, 51, 14, 7, COL_MID)
        cv.text(107, 52, "1G", color=COL_BG, font="3x5")
    elif not m["link_up"]:
        cv.pill(104, 51, 14, 7, COL_DIM)
        cv.text(107, 52, "DN", color=COL_BG, font="3x5")

    cv.text(158, 51, m["clock"], color=COL_FG, font="5x7", align="right")


def render_page_net(cv: Canvas, m: Dict, page_idx: int, page_cnt: int, cycle_frac: float, pulse_on: bool = True) -> None:
    cv.clear(COL_BG)
    spd = f"{m['speed_mbps']}M" if (m["link_up"] and m["speed_mbps"] > 0) else ("UP" if m["link_up"] else "DOWN")
    draw_header(cv, "NET", f"{m['iface']} {spd}", page_idx, page_cnt, m, cycle_frac, pulse_on)

    # IP address row
    cv.text(2, 16, "IP", color=COL_MID, font="3x5")
    cv.text(14, 14, m["ipv4"], color=COL_FG, font="5x7")
    status_lbl = "LINK" if m["link_up"] else "DOWN"
    cv.pill(136, 14, 22, 7, COL_FG if m["link_up"] else COL_DIM)
    cv.text(147, 15, status_lbl, color=COL_BG, font="3x5", align="center")

    # Dual live sparklines: RX (left) and TX (right)
    rx_max = max(max(m["rx_hist"], default=0.0), 1024.0 * 10.0) * 1.15
    tx_max = max(max(m["tx_hist"], default=0.0), 1024.0 * 10.0) * 1.15

    # Left: RX
    cv.icon(2, 24, ICON_DOWN, COL_FG)
    cv.text(9, 24, "RX", color=COL_MID, font="3x5")
    cv.text(77, 23, fmt_rate(m["rx_bps"]), color=COL_FG, font="5x7", align="right")
    cv.sparkline(2, 31, 76, 16, m["rx_hist"], max_val=rx_max)

    # Right: TX
    cv.icon(82, 24, ICON_UP, COL_FG)
    cv.text(89, 24, "TX", color=COL_MID, font="3x5")
    cv.text(157, 23, fmt_rate(m["tx_bps"]), color=COL_FG, font="5x7", align="right")
    cv.sparkline(82, 31, 76, 16, m["tx_hist"], max_val=tx_max)

    # Bottom totals & TCP connections
    cv.hline(0, 49, FB_W, COL_DIM)
    cv.text(2, 52, f"R:{fmt_bytes(m['rx_tot'])}", color=COL_HI, font="3x5")
    cv.text(46, 52, f"T:{fmt_bytes(m['tx_tot'])}", color=COL_HI, font="3x5")
    tcp_txt = f"TCP:{m['tcp_count']}" if m["tcp_count"] >= 0 else f"HOST:{m['hostname'][:8]}"
    cv.text(158, 52, tcp_txt, color=COL_FG, font="3x5", align="right")


def _draw_disk_row(cv: Canvas, y: int, label: str, du, empty_msg: str = "EMPTY", right_msg: str = "--") -> None:
    cv.text(2, y + 1, label, color=COL_MID, font="3x5")
    if du is None:
        cv.rect(24, y, 68, 7, COL_DIM)
        cv.text(58, y + 1, empty_msg, color=COL_MID, font="3x5", align="center")
        cv.text(158, y + 1, right_msg, color=COL_MID, font="3x5", align="right")
        return
    cv.progress_bar(24, y, 68, 7, du.percent, segmented=True)
    cv.text(114, y + 1, f"{du.percent:.0f}%", color=COL_FG, font="3x5", align="right")
    free_str = f"{fmt_bytes(du.free)} FR"
    cv.text(158, y + 1, free_str, color=COL_HI, font="3x5", align="right")


def render_page_dsk(cv: Canvas, m: Dict, page_idx: int, page_cnt: int, cycle_frac: float, pulse_on: bool = True) -> None:
    cv.clear(COL_BG)
    draw_header(cv, "DSK", "STORAGE & SWAP", page_idx, page_cnt, m, cycle_frac, pulse_on)

    _draw_disk_row(cv, 15, "ROOT", m["root_du"], "N/A")
    _draw_disk_row(cv, 26, "DATA", m["data_du"], "OFF")

    if m["sata_du"] is not None:
        _draw_disk_row(cv, 37, "SATA", m["sata_du"])
    elif m["sata_present"]:
        sz_lbl = fmt_bytes(m["sata_size"]) if m.get("sata_size") else "--"
        _draw_disk_row(cv, 37, "SATA", None, "READY", sz_lbl)
    else:
        _draw_disk_row(cv, 37, "SATA", None, "EMPTY")

    if m["sd_du"] is not None:
        _draw_disk_row(cv, 48, "SD", m["sd_du"])
    else:
        # Show zram swap cleanly when no microSD card is mounted
        cv.text(2, 49, "ZRAM", color=COL_MID, font="3x5")
        cv.progress_bar(24, 48, 68, 7, m["swap_pct"], segmented=True)
        cv.text(114, 49, f"{m['swap_pct']:.0f}%", color=COL_FG, font="3x5", align="right")
        used = fmt_bytes(m["swap_used"], compact_m=True)
        tot = fmt_bytes(m["swap_total"], compact_m=True)
        cv.text(158, 49, f"{used}/{tot}", color=COL_HI, font="3x5", align="right")


def _draw_temp_bar(cv: Canvas, x: int, y: int, label: str, temp_c: Optional[float], max_c: float = 85.0) -> None:
    cv.text(x, y + 1, label, color=COL_MID, font="3x5")
    if temp_c is None:
        cv.text(x + 68, y + 1, "--", color=COL_DIM, font="3x5", align="right")
        return
    pct = max(0.0, min(100.0, (temp_c / max_c) * 100.0))
    cv.progress_bar(x + 18, y, 36, 6, pct, segmented=False, border_col=COL_DIM)
    cv.text(x + 79, y + 1, f"{temp_c:.0f}°", color=COL_FG, font="3x5", align="right")


def render_page_inf(cv: Canvas, m: Dict, page_idx: int, page_cnt: int, cycle_frac: float, pulse_on: bool = True) -> None:
    cv.clear(COL_BG)
    draw_header(cv, "INF", "APQ8053 UCK-G2+", page_idx, page_cnt, m, cycle_frac, pulse_on)

    # Left: hardware & OS specs
    cv.text(2, 14, "SPECS", color=COL_HI, font="3x5")
    cv.text(2, 22, "CPU", color=COL_MID, font="3x5")
    cv.text(71, 22, f"{m['cpu_count']}XA53 {fmt_freq(m['cpu_max_khz'])}", color=COL_FG, font="3x5", align="right")
    cv.text(2, 31, "OS", color=COL_MID, font="3x5")
    cv.text(71, 31, m["os_short"], color=COL_FG, font="3x5", align="right")
    cv.text(2, 40, "KRN", color=COL_MID, font="3x5")
    cv.text(71, 40, m["kernel"], color=COL_FG, font="3x5", align="right")

    # Right: real live thermal sensors
    cv.vline(75, 15, 31, COL_DIM)
    cv.text(79, 14, "THERMALS", color=COL_HI, font="3x5")
    _draw_temp_bar(cv, 79, 22, "SOC", m["soc_c"], max_c=85.0)
    _draw_temp_bar(cv, 79, 31, "PMIC", m["pmic_c"], max_c=85.0)
    _draw_temp_bar(cv, 79, 40, "AMB", m["amb_c"], max_c=65.0)

    # Bottom strip: load averages, process count, live CPU clock
    cv.hline(0, 49, FB_W, COL_DIM)
    l1, l5, l15 = m["load"]
    cv.text(2, 52, f"LD {l1:.2f} {l5:.2f} {l15:.2f}", color=COL_HI, font="3x5")
    cv.text(158, 52, f"P:{m['procs']}  {fmt_freq(m['cpu_cur_khz'])}", color=COL_FG, font="3x5", align="right")


PAGES = [
    ("sys", render_page_sys),
    ("net", render_page_net),
    ("dsk", render_page_dsk),
    ("inf", render_page_inf),
]


# ---------------------------------------------------------------------------
# Hardware helpers (backlight, fb0, reset button)
# ---------------------------------------------------------------------------
def set_brightness(level: int) -> None:
    level = max(0, min(15, int(level)))
    try:
        with open(BACKLIGHT_PATH, "w", encoding="utf-8") as f:
            f.write(f"{level}\n")
    except OSError:
        pass


class ResetButton:
    """Non-blocking reader for /dev/input/event1 (gpio-keys reset button)."""

    def __init__(self, path: str = RESET_EVENT_PATH):
        self.fd: Optional[int] = None
        self.press_t: Optional[float] = None
        try:
            self.fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        except OSError:
            self.fd = None

    def poll(self) -> Optional[str]:
        """Returns 'short', 'long', or None."""
        if self.fd is None:
            return None
        action: Optional[str] = None
        while True:
            try:
                r, _, _ = select.select([self.fd], [], [], 0)
                if not r:
                    break
                data = os.read(self.fd, INPUT_EVENT_SIZE)
                if len(data) < INPUT_EVENT_SIZE:
                    break
                _, _, etype, code, value = struct.unpack(INPUT_EVENT_FMT, data)
                if etype == 1 and code == RESET_KEY_CODE:  # EV_KEY
                    if value == 1:
                        self.press_t = time.monotonic()
                    elif value == 0 and self.press_t is not None:
                        dur = time.monotonic() - self.press_t
                        self.press_t = None
                        action = "long" if dur >= 1.2 else "short"
            except BlockingIOError:
                break
            except OSError:
                break
        return action

    def close(self) -> None:
        if self.fd is not None:
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = None


def write_fb0(fb_path: str, payload: bytes) -> None:
    with open(fb_path, "r+b", buffering=0) as f:
        f.seek(0)
        f.write(payload)


def make_demo_metrics() -> Dict:
    """Realistic sample metrics for --preview-dir layout verification."""
    return {
        "hostname": "cloudkey",
        "os_short": "DEB 13",
        "kernel": "3.18.44",
        "clock": "21:30",
        "uptime_s": 2 * 86400 + 4 * 3600 + 12 * 60,
        "cpu": 24.5,
        "cpu_count": 8,
        "cpu_cur_khz": 2016000,
        "cpu_max_khz": 2016000,
        "cores": [48, 32, 18, 22, 12, 15, 36, 13],
        "cpu_hist": [
            12, 18, 22, 16, 15, 28, 42, 35, 24, 19,
            14, 18, 30, 56, 48, 33, 25, 21, 18, 26,
            34, 41, 29, 22, 17, 15, 20, 31, 44, 38,
            27, 19, 16, 22, 28, 24, 32, 46, 51, 36,
            29, 24, 21, 18, 26, 31, 28, 25, 24, 25,
        ],
        "mem_pct": 28.4,
        "mem_used": int(0.83 * 1024 ** 3),
        "mem_total": int(2.91 * 1024 ** 3),
        "swap_pct": 2.0,
        "swap_used": int(31 * 1024 ** 2),
        "swap_total": int(1.46 * 1024 ** 3),
        "load": (0.42, 0.36, 0.31),
        "procs": 118,
        "iface": "eth0",
        "ipv4": "192.168.1.50",
        "link_up": True,
        "speed_mbps": 1000,
        "rx_bps": 1.42 * 1024 * 1024,
        "tx_bps": 340 * 1024,
        "rx_tot": 4.2 * 1024 ** 3,
        "tx_tot": 1.1 * 1024 ** 3,
        "rx_hist": [
            120e3, 240e3, 380e3, 620e3, 1.1e6, 940e3, 520e3, 410e3, 890e3, 1.6e6,
            1.9e6, 1.4e6, 900e3, 650e3, 430e3, 720e3, 1.3e6, 1.8e6, 2.2e6, 1.5e6,
            1.1e6, 860e3, 510e3, 380e3, 640e3, 980e3, 1.2e6, 1.4e6, 1.7e6, 1.5e6,
            1.2e6, 960e3, 710e3, 540e3, 680e3, 820e3, 1.1e6, 1.3e6, 1.5e6, 1.42e6,
        ],
        "tx_hist": [
            40e3, 80e3, 110e3, 260e3, 420e3, 380e3, 190e3, 130e3, 240e3, 310e3,
            490e3, 620e3, 440e3, 280e3, 160e3, 210e3, 330e3, 480e3, 510e3, 390e3,
            260e3, 180e3, 120e3, 95e3, 150e3, 220e3, 290e3, 340e3, 410e3, 380e3,
            270e3, 190e3, 140e3, 180e3, 240e3, 280e3, 310e3, 350e3, 360e3, 340e3,
        ],
        "tcp_count": 14,
        "root_du": type("DU", (), {"percent": 11.0, "free": 5.2 * 1024 ** 3})(),
        "data_du": type("DU", (), {"percent": 18.0, "free": 15.6 * 1024 ** 3})(),
        "sata_present": False,
        "sata_dev": None,
        "sata_size": 0,
        "sata_mnt": None,
        "sata_du": None,
        "sd_mnt": None,
        "sd_du": None,
        "soc_c": 38.4,
        "pmic_c": 31.2,
        "amb_c": 30.0,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="UCK-G2-Plus /dev/fb0 OLED status daemon")
    ap.add_argument("--fb", default="/dev/fb0", help="Framebuffer device path (default: /dev/fb0)")
    ap.add_argument("--iface", default=None, help="Network interface to monitor (default: auto, prefers eth0)")
    ap.add_argument("--interval", type=float, default=1.0, help="Refresh interval in seconds (default: 1.0)")
    ap.add_argument("--cycle", type=float, default=6.0, help="Seconds per page; 0 disables auto-cycling (default: 6.0)")
    ap.add_argument("--page", type=int, default=0, help="Starting page index 0..3")
    ap.add_argument("--rotate", type=int, choices=(0, 180), default=0, help="Software rotation (0 or 180)")
    ap.add_argument("--mono", action="store_true", help="Strict 1-bit monochrome output (no gray levels)")
    ap.add_argument("--brightness", type=int, default=8, help="Initial OLED brightness 0..15 (default: 8)")
    ap.add_argument("--no-button", action="store_true", help="Disable gpio-keys reset button listener")
    ap.add_argument("--pixel-shift", action="store_true", help="Enable subtle 1px burn-in shift every 2 min")
    ap.add_argument("--once", action="store_true", help="Render one frame and exit")
    ap.add_argument("--preview-dir", default=None, help="Render PNG previews of all pages to DIR and exit")
    ap.add_argument("--demo", action="store_true", help="Use realistic sample data (with --preview-dir)")
    args = ap.parse_args()

    if args.preview_dir:
        os.makedirs(args.preview_dir, exist_ok=True)
        m = make_demo_metrics() if args.demo else Metrics(iface=args.iface).sample()
        cv = Canvas()
        for idx, (slug, renderer) in enumerate(PAGES):
            renderer(cv, m, idx, len(PAGES), 0.45, pulse_on=True)
            cv.save_png(os.path.join(args.preview_dir, f"page_{idx}_{slug}_1x.png"), scale=1, mono=args.mono)
            cv.save_png(os.path.join(args.preview_dir, f"page_{idx}_{slug}_4x.png"), scale=4, mono=args.mono)
        # Preview 1-bit mono mode of hero page
        render_page_sys(cv, m, 0, len(PAGES), 0.45, pulse_on=True)
        cv.save_png(os.path.join(args.preview_dir, "page_0_sys_mono_4x.png"), scale=4, mono=True)
        print(f"Wrote PNG previews to {args.preview_dir}")
        return 0

    stop = False

    def _handle_sig(_signum, _frame):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)

    brightness_steps = [0, 4, 8, 12, 15]
    brightness = max(0, min(15, args.brightness))
    set_brightness(brightness)

    metrics = Metrics(iface=args.iface)
    btn = None if args.no_button else ResetButton()
    cv = Canvas()

    page_idx = args.page % len(PAGES)
    last_cycle = time.monotonic()
    last_sample = 0.0
    m = metrics.sample()
    blink = False

    try:
        while not stop:
            now = time.monotonic()

            if btn is not None:
                ev = btn.poll()
                if ev == "short":
                    if brightness == 0:
                        brightness = 8
                        set_brightness(brightness)
                    else:
                        page_idx = (page_idx + 1) % len(PAGES)
                    last_cycle = now
                elif ev == "long":
                    cur = min(brightness_steps, key=lambda v: abs(v - brightness))
                    nxt = brightness_steps[(brightness_steps.index(cur) + 1) % len(brightness_steps)]
                    brightness = nxt
                    set_brightness(brightness)

            if args.cycle > 0 and (now - last_cycle) >= args.cycle:
                page_idx = (page_idx + 1) % len(PAGES)
                last_cycle = now

            if (now - last_sample) >= args.interval:
                m = metrics.sample()
                last_sample = now
                blink = not blink

            cycle_frac = ((now - last_cycle) / args.cycle) if args.cycle > 0 else 0.0
            PAGES[page_idx][1](cv, m, page_idx, len(PAGES), cycle_frac, pulse_on=blink)

            # Optional tiny 1px horizontal drift for OLED burn-in mitigation
            if args.pixel_shift and (int(now // 120) % 2 == 1):
                shifted = Canvas()
                for yy in range(FB_H):
                    src = yy * FB_W
                    shifted.buf[src + 1 : src + FB_W] = cv.buf[src : src + FB_W - 1]
                payload = shifted.to_rgb565(rotate=args.rotate, mono=args.mono)
            else:
                payload = cv.to_rgb565(rotate=args.rotate, mono=args.mono)

            write_fb0(args.fb, payload)

            if args.once:
                break
            time.sleep(0.2 if btn is not None else min(0.5, args.interval))
    finally:
        if btn is not None:
            btn.close()
        if not args.once:
            # Blank screen cleanly on service stop
            try:
                write_fb0(args.fb, bytes(FB_BYTES))
            except OSError:
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
