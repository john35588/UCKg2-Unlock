#!/usr/bin/env python3
"""
oled_lite.py — Ultra-lightweight single-screen OLED status monitor for UCK-G2-Plus.

Targets /dev/fb0 (Visionox SP8110, 160x60, 16 bpp RGB565, single-color OLED).
Zero external dependencies: pure Python 3 stdlib only (no psutil, no numpy, no Pillow).
Designed for minimal CPU & RAM overhead:
  - Reads /proc, /sys, statvfs(), and SIOCGIFADDR directly
  - Single static layout (no page cycling, no sparkline history buffers, no evdev loop)
  - Precomputed 256-entry RGB565 lookup table
  - Default refresh interval: 3.0s

Layout (160x60):
  Header : Full IPv4 address + live SoC temperature (inverted corner badge + rule)
  Row 1  : CPU usage bar + %        | 1m load average
  Row 2  : RAM usage bar + %        | used/total GB
  Row 3  : Primary storage bar + %  | free space (prefers --mount, then /data, then /)
  Footer : Uptime                   | live RX/TX network rate
"""

from __future__ import annotations

import argparse
import fcntl
import glob
import os
import signal
import socket
import struct
import sys
import time
import zlib

FB_W = 160
FB_H = 60
FB_BYTES = FB_W * FB_H * 2
BACKLIGHT_PATH = "/sys/class/backlight/fb_sp8110/brightness"

COL_BG = 0
COL_DIM = 76
COL_MID = 156
COL_HI = 224
COL_FG = 255

# Precomputed RGB565 little-endian bytes for each grayscale value 0..255
_RGB565_LUT = [
    struct.pack("<H", ((v >> 3) << 11) | ((v >> 2) << 5) | (v >> 3))
    for v in range(256)
]
_RGB565_MONO_LUT = [
    _RGB565_LUT[255] if v >= 120 else _RGB565_LUT[0]
    for v in range(256)
]

# Crisp 5x7 font (minimal subset needed + full printable ASCII)
FONT_5X7 = {
    " ": (".....", ".....", ".....", ".....", ".....", ".....", "....."),
    "!": ("..#..", "..#..", "..#..", "..#..", "..#..", ".....", "..#.."),
    "%": ("##..#", "##.#.", "..#..", "..#..", ".#...", ".#.##", "#..##"),
    "-": (".....", ".....", ".....", "#####", ".....", ".....", "....."),
    ".": (".....", ".....", ".....", ".....", ".....", ".##..", ".##.."),
    "/": ("....#", "...#.", "...#.", "..#..", ".#...", ".#...", "#...."),
    ":": (".....", "..#..", "..#..", ".....", "..#..", "..#..", "....."),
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
    "d": ("....#", "....#", ".####", "#...#", "#...#", "#...#", ".####"),
    "h": ("#....", "#....", "####.", "#...#", "#...#", "#...#", "#...#"),
    "m": (".....", ".....", "##.#.", "#.#.#", "#.#.#", "#...#", "#...#"),
    "s": (".....", ".....", ".####", "#....", ".###.", "....#", "####."),
    "°": (".##..", "#..#.", ".##..", ".....", ".....", ".....", "....."),
    "↓": ("..#..", "..#..", "#.#.#", ".###.", "..#..", ".....", "....."),
    "↑": ("..#..", ".###.", "#.#.#", "..#..", "..#..", ".....", "....."),
}

FONT_3X5 = {
    " ": ("...", "...", "...", "...", "..."),
    "%": ("#.#", "..#", ".#.", "#..", "#.#"),
    "-": ("...", "...", "###", "...", "..."),
    ".": ("...", "...", "...", "...", ".#."),
    "/": ("..#", "..#", ".#.", "#..", "#.."),
    ":": ("...", ".#.", "...", ".#.", "..."),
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
    "K": ("#.#", "#.#", "##.", "#.#", "#.#"),
    "L": ("#..", "#..", "#..", "#..", "###"),
    "M": ("#.#", "###", "#.#", "#.#", "#.#"),
    "N": ("##.", "#.#", "#.#", "#.#", "#.#"),
    "O": (".#.", "#.#", "#.#", "#.#", ".#."),
    "P": ("##.", "#.#", "##.", "#..", "#.."),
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
    "↓": (".#.", ".#.", ".#.", "###", ".#."),
    "↑": (".#.", "###", ".#.", ".#.", ".#."),
}


class Canvas:
    __slots__ = ("w", "h", "buf")

    def __init__(self, w: int = FB_W, h: int = FB_H):
        self.w = w
        self.h = h
        self.buf = bytearray(w * h)

    def clear(self) -> None:
        self.buf[:] = b"\x00" * (self.w * self.h)

    def px(self, x: int, y: int, c: int = COL_FG) -> None:
        if 0 <= x < self.w and 0 <= y < self.h:
            self.buf[y * self.w + x] = c

    def hline(self, x: int, y: int, length: int, c: int = COL_FG) -> None:
        if 0 <= y < self.h and length > 0:
            x0, x1 = max(0, x), min(self.w, x + length)
            if x1 > x0:
                s = y * self.w + x0
                self.buf[s : s + (x1 - x0)] = bytes((c,)) * (x1 - x0)

    def vline(self, x: int, y: int, length: int, c: int = COL_FG) -> None:
        if 0 <= x < self.w and length > 0:
            for yy in range(max(0, y), min(self.h, y + length)):
                self.buf[yy * self.w + x] = c

    def rect(self, x: int, y: int, w: int, h: int, c: int = COL_FG) -> None:
        self.hline(x, y, w, c)
        self.hline(x, y + h - 1, w, c)
        self.vline(x, y, h, c)
        self.vline(x + w - 1, y, h, c)

    def fill_rect(self, x: int, y: int, w: int, h: int, c: int = COL_FG) -> None:
        x0, x1 = max(0, x), min(self.w, x + w)
        if x1 <= x0:
            return
        span = bytes((c,)) * (x1 - x0)
        for yy in range(max(0, y), min(self.h, y + h)):
            s = yy * self.w + x0
            self.buf[s : s + (x1 - x0)] = span

    def text(self, x: int, y: int, s: str, color: int = COL_FG, font: str = "5x7", align: str = "left") -> None:
        if font == "3x5":
            tbl, s_draw, step = FONT_3X5, s.upper(), 4
        else:
            tbl, s_draw, step = FONT_5X7, s, 6
        if not s_draw:
            return
        tw = len(s_draw) * step - 1
        if align == "right":
            x -= tw
        elif align == "center":
            x -= tw // 2
        for ch in s_draw:
            g = tbl.get(ch) or tbl.get(ch.upper()) or tbl[" "]
            for ry, row in enumerate(g):
                for rx, bit in enumerate(row):
                    if bit == "#":
                        self.px(x + rx, y + ry, color)
            x += step

    def bar(self, x: int, y: int, w: int, h: int, pct: float) -> None:
        self.rect(x, y, w, h, COL_MID)
        iw = max(0, w - 4)
        fw = int(round(iw * max(0.0, min(100.0, pct)) / 100.0))
        if fw > 0:
            self.fill_rect(x + 2, y + 2, fw, max(1, h - 4), COL_FG)

    def to_rgb565(self, rotate: int = 0, mono: bool = False) -> bytes:
        lut = _RGB565_MONO_LUT if mono else _RGB565_LUT
        data = self.buf[::-1] if rotate == 180 else self.buf
        return b"".join(lut[v] for v in data)

    def save_png(self, path: str, scale: int = 1, mono: bool = False) -> None:
        sw, sh = self.w * scale, self.h * scale
        raw = bytearray()
        for y in range(self.h):
            row = bytearray([0])
            base = y * self.w
            for x in range(self.w):
                v = self.buf[base + x]
                if mono:
                    v = 255 if v >= 120 else 0
                px = b"\x08\x0a\x0d" if v == 0 else bytes(((232 * v) // 255, (245 * v) // 255, v))
                row.extend(px if scale == 1 else px * scale)
            for _ in range(scale):
                raw.extend(row)

        def chunk(tag: bytes, payload: bytes) -> bytes:
            return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)

        ihdr = struct.pack(">IIBBBBB", sw, sh, 8, 2, 0, 0, 0)
        with open(path, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b""))


def _read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read().strip()
    except OSError:
        return ""


def _read_cpu_times():
    line = _read_text("/proc/stat").splitlines()
    if not line:
        return (0, 0)
    parts = line[0].split()[1:]
    vals = [int(p) for p in parts[:8]]
    idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
    total = sum(vals)
    return (idle, total)


def _read_mem():
    info = {}
    for line in _read_text("/proc/meminfo").splitlines():
        parts = line.split()
        if len(parts) >= 2:
            info[parts[0].rstrip(":")] = int(parts[1]) * 1024
    total = info.get("MemTotal", 1)
    avail = info.get("MemAvailable", info.get("MemFree", 0))
    used = max(0, total - avail)
    return used, total, (used * 100.0 / total)


def _read_uptime() -> float:
    txt = _read_text("/proc/uptime")
    return float(txt.split()[0]) if txt else 0.0


def _read_load1() -> float:
    txt = _read_text("/proc/loadavg")
    return float(txt.split()[0]) if txt else 0.0


def _get_ipv4(iface: str) -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        packed = fcntl.ioctl(s.fileno(), 0x8915, struct.pack("256s", iface[:15].encode()))
        return socket.inet_ntoa(packed[20:24])
    except OSError:
        return "NO IP"
    finally:
        s.close()


def _pick_iface(forced: str | None) -> str:
    if forced:
        return forced
    if os.path.exists("/sys/class/net/eth0"):
        return "eth0"
    for name in sorted(os.listdir("/sys/class/net")):
        if name not in ("lo", "sit0") and not name.startswith(("veth", "docker", "br-")):
            return name
    return "eth0"


def _read_net_bytes(iface: str):
    for line in _read_text("/proc/net/dev").splitlines()[2:]:
        if ":" not in line:
            continue
        name, rest = line.split(":", 1)
        if name.strip() == iface:
            cols = rest.split()
            return int(cols[0]), int(cols[8])
    return 0, 0


def _read_soc_temp() -> float | None:
    best = None
    for path in glob.glob("/sys/class/thermal/thermal_zone*"):
        if _read_text(os.path.join(path, "type")).startswith("tsens_tz_sensor"):
            raw = _read_text(os.path.join(path, "temp"))
            if not raw:
                continue
            try:
                val = int(raw)
            except ValueError:
                continue
            c = val / 1000.0 if val > 1500 else (val / 10.0 if val > 120 else float(val))
            best = c if best is None else max(best, c)
    return best


def _read_disk(preferred_mount: str):
    candidates = [
        (preferred_mount, "SAT"),
        ("/data", "DAT"),
        ("/", "ROT"),
    ]
    for path, label in candidates:
        if path == "/" or os.path.ismount(path):
            try:
                st = os.statvfs(path)
                total = st.f_blocks * st.f_frsize
                free = st.f_bavail * st.f_frsize
                if total > 0:
                    used_pct = (total - st.f_bfree * st.f_frsize) * 100.0 / total
                    return label, used_pct, free
            except OSError:
                continue
    return "DSK", 0.0, 0


def _fmt_bytes(n: float) -> str:
    n = max(0.0, float(n))
    for u in ("B", "K", "M", "G", "T"):
        if n < 1024.0 or u == "T":
            if u in ("B", "K") or n >= 100.0:
                return f"{n:.0f}{u}"
            return f"{n:.1f}{u}"
        n /= 1024.0
    return f"{n:.1f}T"


def _fmt_uptime(s: float) -> str:
    sec = int(max(0, s))
    d, rem = divmod(sec, 86400)
    h, rem = divmod(rem, 3600)
    m, _ = divmod(rem, 60)
    if d > 0:
        return f"{d}d{h:02d}h{m:02d}m"
    if h > 0:
        return f"{h}h{m:02d}m"
    return f"{m}m{sec % 60:02d}s"


def render(cv: Canvas, m: dict) -> None:
    cv.clear()

    # Header: IPv4 on left, SoC temp on right
    cv.fill_rect(0, 0, FB_W, 11, COL_FG)
    cv.text(3, 2, m["ip"], color=COL_BG, font="5x7")
    t_str = f"{m['temp']:.0f}°C" if m["temp"] is not None else "--°C"
    cv.text(157, 2, t_str, color=COL_BG, font="5x7", align="right")

    # Row 1: CPU bar + % | Load
    cv.text(2, 16, "CPU", color=COL_MID, font="3x5")
    cv.bar(17, 15, 56, 7, m["cpu"])
    cv.text(98, 15, f"{m['cpu']:.0f}%", color=COL_FG, font="5x7", align="right")
    cv.text(158, 16, f"LD {m['load1']:.2f}", color=COL_HI, font="3x5", align="right")

    # Row 2: RAM bar + % | used/total
    cv.text(2, 27, "RAM", color=COL_MID, font="3x5")
    cv.bar(17, 26, 56, 7, m["mem_pct"])
    cv.text(98, 26, f"{m['mem_pct']:.0f}%", color=COL_FG, font="5x7", align="right")
    u_g = m["mem_used"] / (1024.0 ** 3)
    t_g = m["mem_total"] / (1024.0 ** 3)
    cv.text(158, 27, f"{u_g:.1f}/{t_g:.1f}G", color=COL_HI, font="3x5", align="right")

    # Row 3: Primary disk bar + % | free space
    cv.text(2, 38, m["dsk_lbl"], color=COL_MID, font="3x5")
    cv.bar(17, 37, 56, 7, m["dsk_pct"])
    cv.text(98, 37, f"{m['dsk_pct']:.0f}%", color=COL_FG, font="5x7", align="right")
    cv.text(158, 38, f"{_fmt_bytes(m['dsk_free'])} FR", color=COL_HI, font="3x5", align="right")

    # Footer: Uptime | live RX/TX
    cv.hline(0, 48, FB_W, COL_DIM)
    cv.text(2, 51, _fmt_uptime(m["uptime"]), color=COL_FG, font="5x7")
    net_txt = f"↓{_fmt_bytes(m['rx_bps'])} ↑{_fmt_bytes(m['tx_bps'])}"
    cv.text(158, 52, net_txt, color=COL_HI, font="3x5", align="right")


def _demo_metrics() -> dict:
    return {
        "ip": "192.168.1.50",
        "temp": 38.0,
        "cpu": 18.0,
        "load1": 0.24,
        "mem_pct": 24.0,
        "mem_used": int(0.70 * 1024 ** 3),
        "mem_total": int(2.91 * 1024 ** 3),
        "dsk_lbl": "SAT",
        "dsk_pct": 5.0,
        "dsk_free": 870.0 * 1024 ** 3,
        "uptime": 2 * 86400 + 4 * 3600 + 12 * 60,
        "rx_bps": 128 * 1024,
        "tx_bps": 24 * 1024,
    }


def _set_brightness(level: int) -> None:
    try:
        with open(BACKLIGHT_PATH, "w", encoding="utf-8") as f:
            f.write(f"{max(0, min(15, level))}\n")
    except OSError:
        pass


def _write_fb(path: str, payload: bytes) -> None:
    with open(path, "r+b", buffering=0) as f:
        f.seek(0)
        f.write(payload)


def main() -> int:
    ap = argparse.ArgumentParser(description="Lightweight stdlib-only OLED monitor for UCK-G2-Plus")
    ap.add_argument("--fb", default="/dev/fb0", help="Framebuffer path (default: /dev/fb0)")
    ap.add_argument("--iface", default=None, help="Network interface (default: auto, prefers eth0)")
    ap.add_argument("--mount", default="/mnt/sata", help="Preferred disk mountpoint (default: /mnt/sata)")
    ap.add_argument("--interval", type=float, default=3.0, help="Refresh interval seconds (default: 3.0)")
    ap.add_argument("--rotate", type=int, choices=(0, 180), default=0, help="Software rotation (0 or 180)")
    ap.add_argument("--mono", action="store_true", help="Strict 1-bit monochrome output")
    ap.add_argument("--brightness", type=int, default=6, help="OLED brightness 0..15 (default: 6)")
    ap.add_argument("--once", action="store_true", help="Render one frame and exit")
    ap.add_argument("--preview", default=None, help="Write 4x PNG preview to PATH and exit")
    ap.add_argument("--demo", action="store_true", help="Use sample data (with --preview)")
    args = ap.parse_args()

    cv = Canvas()
    if args.preview:
        if args.demo:
            m = _demo_metrics()
        else:
            iface = _pick_iface(args.iface)
            u, t, mp = _read_mem()
            dl, dp, df = _read_disk(args.mount)
            m = {
                "ip": _get_ipv4(iface),
                "temp": _read_soc_temp(),
                "cpu": 0.0,
                "load1": _read_load1(),
                "mem_pct": mp,
                "mem_used": u,
                "mem_total": t,
                "dsk_lbl": dl,
                "dsk_pct": dp,
                "dsk_free": df,
                "uptime": _read_uptime(),
                "rx_bps": 0.0,
                "tx_bps": 0.0,
            }
        render(cv, m)
        cv.save_png(args.preview, scale=4, mono=args.mono)
        print(f"Wrote preview to {args.preview}")
        return 0

    stop = False

    def _sig(_s, _f):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, _sig)
    signal.signal(signal.SIGINT, _sig)

    _set_brightness(args.brightness)
    iface = _pick_iface(args.iface)
    prev_idle, prev_total = _read_cpu_times()
    prev_rx, prev_tx = _read_net_bytes(iface)
    prev_t = time.monotonic()

    if args.once:
        time.sleep(0.25)

    try:
        while not stop:
            now = time.monotonic()
            dt = max(0.1, now - prev_t)
            idle, total = _read_cpu_times()
            d_total = max(1, total - prev_total)
            cpu = max(0.0, min(100.0, (1.0 - (idle - prev_idle) / d_total) * 100.0))
            prev_idle, prev_total = idle, total

            rx, tx = _read_net_bytes(iface)
            rx_bps = max(0.0, (rx - prev_rx) / dt)
            tx_bps = max(0.0, (tx - prev_tx) / dt)
            prev_rx, prev_tx, prev_t = rx, tx, now

            mem_used, mem_total, mem_pct = _read_mem()
            dsk_lbl, dsk_pct, dsk_free = _read_disk(args.mount)
            m = {
                "ip": _get_ipv4(iface),
                "temp": _read_soc_temp(),
                "cpu": cpu,
                "load1": _read_load1(),
                "mem_pct": mem_pct,
                "mem_used": mem_used,
                "mem_total": mem_total,
                "dsk_lbl": dsk_lbl,
                "dsk_pct": dsk_pct,
                "dsk_free": dsk_free,
                "uptime": _read_uptime(),
                "rx_bps": rx_bps,
                "tx_bps": tx_bps,
            }
            render(cv, m)
            _write_fb(args.fb, cv.to_rgb565(rotate=args.rotate, mono=args.mono))
            if args.once:
                break
            time.sleep(max(0.5, args.interval))
    finally:
        if not args.once:
            try:
                _write_fb(args.fb, bytes(FB_BYTES))
            except OSError:
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
