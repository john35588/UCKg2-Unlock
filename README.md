# UCKG2-Unlock

Interactive, non-destructive setup script and OLED monitors for repurposing a **UniFi Cloud Key Gen 2 Plus (UCK-G2-Plus / APQ8053)** as a headless Debian Linux server while keeping its hardware features intact.

Tested on firmware **`UCKP.apq8053.v6.1.7.2e6c319.261125.1938`** (Debian 13 trixie, kernel `3.18.44-ui-qcom`, `aarch64`).

You can expect to have about 400 MB of the 2.9 GB in use after running the script and rebooting. CPU usage should sit at or around 1%.

---

## Quick Start

Factory reset your device, then update. Make sure SSH is enabled.

### Option A: Download & Run with `curl` (no `git` required)

```bash
mkdir -p /tmp/uckg2-unlock && \
curl -fsSL https://github.com/john35588/UCKg2-Unlock/archive/HEAD.tar.gz \
  | tar -xz -C /tmp/uckg2-unlock --strip-components=1 && \
chmod +x /tmp/uckg2-unlock/unlock.sh && \
sudo /tmp/uckg2-unlock/unlock.sh
```

*(Using `archive/HEAD.tar.gz` with `--strip-components=1` pulls the default branch regardless of branch name. To preview every action first without changing anything, pass `--dry-run`.)*

When finished, `unlock.sh` automatically deletes `/tmp/uckg2-unlock` (the installed OLED script lives in `/usr/local/lib/uckg2-oled/`, and your backup stays in `/root/uckg2-unlock-backup-<timestamp>/`).

### Option B: Clone with `git`

```bash
git clone https://github.com/john35588/UCKg2-Unlock.git
cd UCKg2-Unlock
chmod +x unlock.sh

# Preview every action without modifying the system:
./unlock.sh --dry-run

# Run interactively as root:
sudo ./unlock.sh
```

*(When a `.git` directory is detected, the script asks before deleting the repo folder so it won't accidentally remove a working copy.)*

`unlock.sh` creates a timestamped backup under `/root/uckg2-unlock-backup-<timestamp>/`, explains each step, and asks only for the confirmations that matter.

---

## What `unlock.sh` Automates

1. **Confirm conversion** (shows firmware, OS, kernel, RAM/swap, and key platform notes).
2. **Automatic backup & vanilla-Linux debloat:**
   - Saves enabled/masked units, `/etc/fstab`, `/etc/cron.d/`, and `/etc/fwupdate/post.d/` perms to `/root/uckg2-unlock-backup-<timestamp>/`.
   - Disables UniFi apps, telemetry, `ufcd`, `uhwd`, `usdbd`, `uscsi-disk-ready`, `uscsi-rescan`, `uled-bootup-check`, `wcnss*`, and quarantines UniFi cron jobs to `/root/disabled-cron.d/`.
   - Masks `ubnt-dpkg-restore`, `ubnt-dpkg-daemon`, `analytic-report*`, `anonid`, `infctld` (reset button wipe), `usd` (SATA auto-format), and `uscsi-reset-wipe` (plus `chmod -x /etc/fwupdate/post.d/020-ubnt-dpkg-restore`).
   - Keeps core OS/hardware units (`ssh`, `systemd-networkd`, `ubnt-zram-swap`, `device-powerloss`, `device-poweroff`, `earlyoom`, `serial-getty@ttyHSL0`, `cron`, `syslog-ng`, `sysstat`).
   - Prompts once for **`nginx` & `postgresql` / `postgresql@*.service`**.
3. **SATA drive detection & setup:**
   - Dynamically locates the internal ASM1153E SATA drive (independent of `sda`/`sdb` naming) and warns about `USTD:0x0` signatures and `uas_zap_pending` resets.
   - **Drive present:** mount existing `ext4` by `UUID=` via a **persistent systemd `.mount` unit** (survives initramfs `/etc/fstab` regeneration!), **or** wipe (clearing `mdadm` superblocks), GPT-partition, format `ext4`, and mount (requires typing the exact device basename), **or** skip.
   - **No drive present:** offers to pre-create `/mnt/sata` (protection masks are already applied) and prints exact commands for later.
4. **OLED display setup (`/dev/fb0`, 160×60 Visionox SP8110):** masks `ck-ui`/`ulcmd` and prompts for **Full**, **Lite**, or **Skip** — using sensible defaults (`brightness=8, cycle=6.0` for Full; `brightness=6, interval=3.0` for Lite).
5. **Self-cleanup & optional reboot** — removes the temporary download directory (leaving `/usr/local/lib/uckg2-oled/` and `/root/uckg2-unlock-backup-<timestamp>/` intact; prompts first if `.git/` is present), then offers to reboot.

---

## OLED Monitor Options

Both drive `/dev/fb0` (160×60, 16 bpp RGB565) with custom pixel-aligned `5×7` and `3×5` bitmap fonts — no Pillow or Qt required.

### Option 1: Full Dashboard (`oled/oled_status.py`)
4 auto-cycling pages + live sparklines + hardware reset-button control (`psutil`, optional `numpy`, `~1s` refresh, `MemoryMax=48M`).
- **Header (all pages):** page badge, contextual subtitle, 4 page dots, live heartbeat pulse, and SoC temp.
- **`SYS`:** IPv4, CPU % + bar, 8-core equalizer, live CPU sparkline, live CPU clock, 1m load, RAM % + bar + used/total, uptime, `1G`/`DN` badge, clock.
- **`NET`:** interface/speed, IPv4, `LINK`/`DOWN`, dual live filled RX/TX sparklines + rates, totals, established TCP count.
- **`DSK`:** `ROOT`, `DATA`, `SATA` (dynamic `sd*` detection, shows `READY` + size when unmounted), and `SD` (or `ZRAM` swap).
- **`INF`:** `APQ8053 UCK-G2+` specs (`8XA53 2.0G`, `DEB 13`, kernel), real thermals (`SOC`, `PMIC`, `AMB` board thermistor), 1/5/15m load, process count, live CPU clock.
- **Reset button (`/dev/input/event1`):** short press wakes/cycles pages; long press (≥ 1.2 s) cycles brightness (`0 → 4 → 8 → 12 → 15`). Automatically disabled if `infctld.service` isn't masked.

| SYS | NET |
| --- | --- |
| ![SYS](previews/page_0_sys_4x.png) | ![NET](previews/page_1_net_4x.png) |
| **DSK** | **INF** |
| ![DSK](previews/page_2_dsk_4x.png) | ![INF](previews/page_3_inf_4x.png) |

### Option 2: Lite Monitor (`oled/oled_lite.py`)
Single static screen, **pure Python 3 stdlib only** (no `psutil`, no `numpy`, no evdev loop), `~3s` refresh, precomputed RGB565 lookup table, `MemoryMax=24M`.
- Shows **IPv4**, **SoC temp**, **CPU % + bar + load**, **RAM % + bar + used/total**, **primary disk bar + % + free space** (prefers `--mount /mnt/sata`, then `/data`, then `/`), **uptime**, and **live RX/TX rates**.

![Lite](previews/oled_lite_4x.png)

---

## Hardware Retained

- **Ethernet (`eth0`):** ASIX AX88179 USB 3.0 GbE (`0b95:1790`)
- **SATA slot:** ASMedia ASM1153E USB 3.0-to-SATA bridge (`174c:1153`)
- **microSD slot:** `mmc1`
- **Battery/power-loss protection:** `device-powerloss.service` (auto-shutdown on AC loss) & `device-poweroff.service` (`hdparm -f -F /dev/sda`)
- **ZRAM swap:** `ubnt-zram-swap.service` (1.5 GiB compressed swap)
- **Serial console:** `/dev/ttyHSL0` at `115200n8`
- **LEDs:** `/sys/class/leds/{blue,white,ulogo_ctrl}`
- **Buttons:** power (`/dev/input/event0`) & reset (`/dev/input/event1`)
- **OLED display:** `/dev/fb0` (`fb_sp8110`), brightness `0–15` at `/sys/class/backlight/fb_sp8110/brightness`

---

## Things to Know About the System

1. **OverlayFS root:** `/` overlays read-only `/mnt/.rofs` with writable `/mnt/.rwfs/data`. Disabling/masking services frees RAM without whiteout bloat; purging preinstalled packages does *not* shrink `/mnt/.rofs`.
2. **Ubiquiti dpkg hooks:** `/etc/default/ubnt-dpkg-cache` sets `DPKG_CACHE_APT_REMOVE_AS_PURGE=yes`, and `ubnt-dpkg-restore` reinstalls cached UniFi packages on firmware updates.
3. **SATA auto-formatting:** `usd.service` automatically partitions blank SATA drives into UniFi's `USTD:0x0` RAID layout on boot. Mask it (plus `uscsi-reset-wipe.service`) *before* installing a drive with data.
4. **ASM1153E UAS resets:** The internal USB-to-SATA bridge can reset under `uas` (`data cmplt err -108` / `uas_zap_pending`) and re-enumerate `/dev/sda` as `/dev/sdb`. Always mount by `UUID=` with `nofail`; if disconnects persist under load, try kernel argument `usb-storage.quirks=174c:1153:u`.
5. **Dummy battery percentage:** `qpnp_fg` has no battery profile (`batt_valid_ocv=N`, `battery_type=(null)`, `voltage_now=0`), so `/sys/class/power_supply/battery/capacity` is always a hardcoded `50%` placeholder (and `temp=200`). The real backup battery is exposed as binary `ext_battery/online` (`gpio-battery`).
6. **Kernel `3.18.44` limits:** No `nftables` (use `iptables-legacy`), `btrfs`, `fuse`, `dm-crypt`, `watchdog`, in-kernel WireGuard, or cgroups v2.
7. **`/etc/fstab` is regenerated on every boot:** Initramfs (`create_fstab` in `/usr/share/initramfs-tools/scripts/ubnt-init/apq8053/boot-emmc`) overwrites `/etc/fstab` from `/mnt/.rofs/etc/fstab` and appends `/etc/fstab.extra` and `/etc/fstab.custom`. Put persistent mounts in a systemd `.mount` unit (what `unlock.sh` creates) or `/etc/fstab.custom` — direct edits to `/etc/fstab` are lost on reboot!
8. **APT pins:** `/etc/apt/preferences.d/` pins `util-linux`, `libmount1`, `mount`, and `earlyoom` to `-10` — keep them pinned on kernel 3.18.

See [docs/device-info.md](docs/device-info.md) for hardware, kernel, and systemd notes.

---

## Repository Layout

```text
.
├── unlock.sh                    # Interactive setup script (supports --dry-run)
├── oled/
│   ├── oled_status.py           # Full 4-page OLED dashboard (psutil, optional numpy)
│   └── oled_lite.py             # Lightweight single-screen OLED monitor (stdlib only)
├── systemd/
│   ├── oled-status.service      # Reference systemd unit (Full)
│   └── oled-lite.service        # Reference systemd unit (Lite)
├── previews/                    # 4x PNG layout previews
└── docs/
    └── device-info.md                 # Device information
```
