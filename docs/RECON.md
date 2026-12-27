# UniFi Cloud Key Gen 2 Plus — Headless Server Reconnaissance

*Generated non-destructively on 2026-12-21. No services, packages, or system configs were modified.*

---

## 1. Executive Summary & Critical Gotchas

This UCK-G2-Plus is running **Debian 13 (trixie) 13.8** on Ubiquiti's firmware **`UCKP.apq8053.v6.1.7.2e6c319.261125.1938`**, paired with a heavily customized vendor kernel **`3.18.44-ui-qcom`**. It makes a capable low-power headless ARM64 server (8× Cortex-A53, 3 GB RAM, GbE, USB3-to-SATA, internal battery, microSD, OLED display, LEDs, hardware buttons), **provided you account for four Ubiquiti-specific gotchas**:

1. **OverlayFS root filesystem**: Root mounts combine a read-only lower layer (`/mnt/.rofs`) with a writable upper layer (`/mnt/.rwfs/data`). Removing preinstalled packages in `/usr` frees **RAM**, not lowerdir flash space (deletions create whiteouts in `/mnt/.rwfs/data`). You still get plenty of writable space on the 6 GB overlay and 19.1 GB `/data` (`mmcblk0p47`) plus SATA and microSD.
2. **UniFi dpkg hooks**: `/etc/default/ubnt-dpkg-cache` sets `DPKG_CACHE_APT_REMOVE_AS_PURGE=yes`, meaning `apt remove` on UniFi-managed packages automatically purges configs/state. Also, `ubnt-dpkg-restore.service` (triggered when `/boot/.fwupdate` exists) and `/etc/fwupdate/post.d/020-ubnt-dpkg-restore` reinstall cached UniFi packages after firmware updates.
3. **Old vendor kernel (`3.18.44`)**: No `nf_tables`, no `btrfs`, no `fuse`, no `dm-crypt`, no `watchdog`, no in-kernel WireGuard, and **cgroups v1 only** (no cgroups v2). Modern container/VPN/firewall stacks require legacy/userspace modes (note `iptables` is already configured as `v1.8.11 (legacy)`).
4. **Reset-button / disk-wipe hooks**: `infctld.service` listens to the reset button and `uscsi-reset-wipe.service` runs early at boot (`local-fs-pre.target`) to wipe disks on a factory reset. Review and disable/neutralize these before storing important data on a SATA drive!

> **Note on inspection scope:** Reconnaissance ran in a read-only/sandboxed namespace, so live `systemctl status` runtime states, listening sockets on the host network namespace, and mounted `/mnt/.rofs` / `/mnt/.rwfs` / `/data` contents were inspected via unit files, configs, `/proc`, `/sys`, and `dpkg-query` rather than live PID/socket tables.

---

## 2. System Overview

| Property | Value |
| --- | --- |
| Firmware | `UCKP.apq8053.v6.1.7.2e6c319.261125.1938` |
| OS | Debian GNU/Linux 13 (trixie) 13.8 (`aarch64`) |
| Kernel | `3.18.44-ui-qcom` (#1 SMP, gcc 14.2.0) |
| CPU | 8× ARM Cortex-A53 (2 clusters × 4), 652.8–2016 MHz, AES/PMULL/SHA1/SHA2/CRC32 crypto extensions |
| RAM | 2.9 GiB total (~1.6 GiB used with UniFi running, ~1.3 GiB available) |
| Swap | 1.5 GiB `zram0` (via `ubnt-zram-swap.service`, 50% of RAM) + `zswap` (`lz4`, 4% pool) |
| Default systemd target | `sysready.target` (requires `multi-user.target`, adds `bootup-bottom-invoke` + `ubnt-dpkg-daemon`) |
| Internal eMMC | `mmcblk0` — 29.1 GiB (`mmc-GX6BAB`), 47 partitions |
| OverlayFS root | 5.9 GiB (`lowerdir=/mnt/.rofs`, `upperdir=/mnt/.rwfs/data`) — 643 MiB used (11%) |
| Data partition | `/dev/mmcblk0p47` (19.1 GiB, `PARTLABEL=appdata`) mounted at `/data` (`noatime,errors=panic`) |
| Persistent partition | `/dev/disk/by-label/persist` mounted at `/persistent` (`noatime,errors=panic`) |
| Boot cmdline | `sched_enable_hmp=1 sched_enable_power_aware=1 no_console_suspend zswap.enabled=1 zswap.compressor=lz4 zswap.max_pool_percent=4 console=ttyHSL0,115200n8 net.ifnames=0 net.naming_scheme=v247 quiet` |
| Installed runtimes/tools | Python 3.13.5 (`psutil` installed; `PIL`/`evdev` not installed), `make`, `curl`, `smartctl`, `hdparm`, `lsblk`, `parted`, `htop`, `iptables-legacy` |

### APT Pinning & Sources
`/etc/apt/sources.list` points to standard Debian `trixie`, `trixie-updates`, `trixie-backports`, and `trixie-security`.
Check `/etc/apt/preferences.d/` before upgrading:
- `10-dont-update`: pins `hostapd` to `-10`
- `10-unsupport`: pins `unifi-native`, `fabric-agent`, `unifi-drive`, `unifi-drive-config`, `unifi-credential-server` to `-10`
- `earlyoom`: pins `earlyoom` to `-10` (Ubiquiti ships a custom build)
- `util-linux`: pins `util-linux`, `libmount1`, `mount` to `-10` (**do not override blindly** — likely pinned for kernel 3.18 compatibility)

Note `/etc/dpkg/dpkg.cfg.d/010-nodocs` excludes manpages, docs, info, and non-English locales.

---

## 3. Hardware & Peripheral Inventory

### USB Topology & Networking / SATA
```text
Bus 001 (USB 2.0, 480M) — xHCI root hub
└── Port 1: 0451:8442 Texas Instruments hub (6 ports)
    └── Port 5: 0451:82ff TI HID device (/dev/hidraw0)

Bus 002 (USB 3.0, 5000M) — xHCI root hub
└── Port 1: 0451:8440 Texas Instruments hub (4 ports)
    ├── Port 1: 0b95:1790 ASIX AX88179 Gigabit Ethernet (eth0, driver: ax88179_178a)
    └── Port 2: 174c:1153 ASMedia ASM1153 SATA 3Gb/s bridge (driver: usb-storage)
```
- **Ethernet (`eth0`)**: Runs over USB 3.0 via `ax88179_178a` (`net.ifnames=0`, `99-default.link -> /dev/null`). Default config in `/lib/systemd/network/eth0.network` uses DHCP with fallback `192.168.1.30/24`.
- **SATA slot**: Connected via the ASM1153 USB 3.0-to-SATA bridge (`usb-storage`, kernel also has `CONFIG_USB_UAS=y`). No disk is currently inserted (`/dev/sd*` absent). `device-poweroff` automatically runs `hdparm -f -F /dev/sda` on shutdown. Note: `cloudkey-plus-apq8053-base-files` / initramfs expect optional UniFi labels (`55424e5400.data`), so formatting your own ext4/xfs partition works normally once `uscsi-reset-wipe` is addressed.
- **USB-C ports**: `power_supply/typec` (`TYPEC_DFP`) and `power_supply/usb` (`USB_HVDCP`) are exposed.

### Storage — microSD Slot
- **MMC hosts**: `mmc0` (`7824900.sdhci`, internal eMMC) and `mmc1` (`7864900.sdhci`, external microSD card slot; currently empty).
- **Udev automation**: `/lib/udev/rules.d/65-unifi-sdcard.rules` triggers `unifi-sdcard-init@mmcblk1` on insertion and `/lib/systemd/unifi-sdcard umount %k` on removal. Post-mount hooks in `/etc/unifi-sdcard/post-mount.d/` create `unifi`/`unifi-protect` directories — harmless if those users are absent, or replace/mask the udev rule & unit for normal automounting (e.g., via `/etc/fstab` with `nofail`).

### OLED Display (`/dev/fb0`)
- **Controller / Driver**: Visionox SP8110 (`visionox,sp8110`) on SPI bus `/soc/spi@78b7000/sp8110@0`, driver `fb_sp8110`.
- **Device node**: `/dev/fb0` (standard Linux framebuffer, **no DRM/KMS**).
- **Geometry**: **160 × 60** pixels, virtual `160 × 60`, stride **320 bytes/row** (`19,200` bytes/frame).
- **Pixel format**: **16 bpp RGB565** — Red `(offset 11, len 5)`, Green `(offset 5, len 6)`, Blue `(offset 0, len 5)`, `nonstd=1`.
- **Rotation**: `/sys/class/graphics/fb0/rotate` reports **`180`** (while `FBIOGET_VSCREENINFO` reports `rotate=0`, meaning rotation is handled by the driver/sysfs — test orientation on first draw).
- **Backlight / Brightness**: `/sys/class/backlight/fb_sp8110/brightness` (`0`–`15`, currently `12`), `bl_power` (`0` = on).
- **Existing display software**:
  - `ck-ui.service` (alias `ulcmd.service`) runs `/usr/bin/ck-ui` (Qt5 app) and ships `/usr/bin/lcm-control` (`--command`, `--parameter`, `--sender`).
  - `ck-splash` (`/sbin/ck-splash`) can render arbitrary PNGs directly to `/dev/fb0` with `/sbin/ck-splash -f <file.png>` (built-in screens: `black`, `white`, `splash`, `reboot`, `shutdown`, `reset`, `fwupdate`, etc.).
- **Installed fonts**: `/usr/share/fonts/truetype/dejavu/DejaVuSans{,-Bold}.ttf`, `DejaVuSansMono{,-Bold}.ttf`, `DejaVuSerif{,-Bold}.ttf`.

### Buttons (Input Events)
| Device | Name | Key Codes | Physical Role |
| --- | --- | --- | --- |
| `/dev/input/event0` | `qpnp_pon` (`TAG+="power-switch"`) | `114` (`KEY_VOLUMEDOWN`), `116` (`KEY_POWER`) | Power button |
| `/dev/input/event1` | `gpio-keys` | `256` (`BTN_0`) | Reset button |

Because `qpnp_pon` is tagged `power-switch` (`/lib/udev/rules.d/70-power-switch-apq8053.rules`), `systemd-logind` can handle short/long power presses cleanly. You can also read both `event0` and `event1` in a custom daemon (e.g., short press cycles OLED pages!).

### LEDs
| Sysfs Path | Controller | Current State / Triggers |
| --- | --- | --- |
| `/sys/class/leds/blue` | `lp5562` (I2C `5-0030`) | `255/255`, trigger `[external0]` |
| `/sys/class/leds/white` | `lp5562` (I2C `5-0030`) | `0/255`, trigger `[external1]` |
| `/sys/class/leds/ulogo_ctrl` | `leds_ulogo` | `0/255`, trigger `[none]` (supports `pattern`, `binary`, `constant`) |

Both `blue` and `white` support standard Linux triggers (`none`, `mmc0`, `mmc1`, `usb-online`, `battery-charging`, `battery-full`, etc.) and `led_current`. Ubiquiti also includes `/usr/bin/uled-ctrl` and a cron job (`/etc/cron.d/led-night-mode-update`).

### Power Supply & Built-in Battery (Mini-UPS!)
- Exposed under `/sys/class/power_supply/`: `battery` (Li-ion, `present=1`, `capacity`, `health`, `temp`, `status`), `ext_battery`, `mains` (`online=1`), `typec`, `usb`.
- **`device-powerloss.service`** (bound to `sigpwr.target`) triggers on mains loss, offlines CPUs 4–7 to save power, waits **15 seconds**, and executes `systemctl --no-block poweroff` if AC power has not returned. **Keep this!** It gives you automatic graceful shutdown on power loss.
- **`device-poweroff.service`** (bound to `reboot`/`halt`/`poweroff` targets) calls `rfkill block all`, flushes `/dev/sda` via `hdparm -f -F /dev/sda`, offlines CPUs 1–7, and sets `powersave`. **Keep this!**

### Other Hardware / Sensors
- **Serial console**: `/dev/ttyHSL0` at `115200n8` (`serial-getty@ttyHSL0.service` enabled).
- **RTC**: `/dev/rtc0` (`/dev/rtc`).
- **Thermal zones**: 20 zones under `/sys/class/thermal/thermal_zone*` (`xo_therm`, `tsens_tz_sensor0..15`, `pm8953_tz`, `battery`). Note units vary: `tsens_tz_sensor*` appear in deci-°C (e.g., `374` ≈ `37.4°C`), `pm8953_tz`/`battery` in milli-°C (e.g., `31394` ≈ `31.4°C`).
- **Other I2C devices**: `2-000f`/`2-0045` (`wsa881x-i2c-codec`), `2-0039` (`adv7533`), `7-0051` (`ck-rackmount-ctrl` for Ubiquiti's rackmount kit; MCU updater in `uck-tools`: `/sbin/ht32f-updater`).
- **Wi-Fi / Bluetooth**: Kernel has `CONFIG_WLAN=y`, `CONFIG_BT=y`, and `firmware-qcom-wcnss` is installed with `wcnss.service` / `wcnss-bluetooth.service`, but neither `hci0` nor any `wlan*` interface is currently present/active (`rfkill` and `/sys/class/bluetooth` are empty; `bluetoothctl` aborts). Treat this device as Ethernet-only unless you verify/enable WCNSS or add a USB adapter.

---

## 4. Kernel `3.18.44-ui-qcom` Feature Matrix

| Available (`y` or `m`) | Missing (`not set`) |
| --- | --- |
| `EXT4_FS=y` (ACL + xattr), `XFS_FS=m` | `BTRFS_FS` |
| `OVERLAY_FS=y`, `CGROUPS=y` (v1 only) | cgroups v2 (kernel 3.18 predates it) |
| `USER_NS=y`, `SECCOMP=y`, `SECCOMP_FILTER=y` | `NF_TABLES` (use `iptables-legacy`) |
| `TUN=m`, `BRIDGE=y`, `VETH=m`, `MACVLAN=m`, `VLAN_8021Q=y` | In-kernel WireGuard (use userspace `boringtun`/Tailscale userspace) |
| `IP_NF_IPTABLES=m`, `NETFILTER_XT_MATCH_CONNTRACK/BPF/CGROUP/STATE=m`, `XT_NAT=m` | `NETFILTER_XT_TARGET_LOG`, `TCPMSS`, `TPROXY`, `BRIDGE_NF_EBTABLES` |
| `IPV6=y`, `CRYPTO_AES_ARM64_CE=y` (hardware AES) | `DM_CRYPT` (no LUKS encryption!) |
| `USB_STORAGE=y`, `USB_UAS=y`, `MMC_BLOCK=y`, `MD_RAID1=y` | `MD_RAID0`, `MD_RAID10`, `MD_RAID456` |
| `NFS_FS=m` (`FSCACHE=y`), `CIFS=m` (`SMB2=y`) | `FUSE_FS` (no sshfs/rclone mount/AppImage) |
| `ZRAM=y` (`LZ4`), `BLK_DEV_LOOP=y`, `BLK_DEV_DM=y` | `WATCHDOG` (no `/dev/watchdog`) |

---

## 5. Service & Package Audit

### A. Keep (Hardware / Base OS / Power / Recovery)
| Unit | Purpose |
| --- | --- |
| `ssh.service` | Remote SSH access |
| `systemd-networkd.service`, `systemd-resolved.service`, `systemd-timesyncd.service` | Networking, DNS, NTP |
| `ubnt-zram-swap.service` | 1.5 GB compressed zram swap |
| `device-powerloss.service` | Battery-backed graceful shutdown on AC loss (`sigpwr.target`) |
| `device-poweroff.service` | Flush `/dev/sda` and cleanly power off CPUs |
| `device-autofix.service` | Emergency/rescue auto-repair |
| `serial-getty@ttyHSL0.service` | Serial console access |
| `cron.service`, `dbus.service`, `syslog-ng.service`, `sysstat.service` | Standard OS services (prune UniFi cron jobs below) |
| `earlyoom.service` | OOM protection (helpful on 3 GB RAM) |
| `ck-splash-reboot.service`, `ck-splash-shutdown.service` | Optional splash on reboot/poweroff (calls `lcm-control`) |
| `uscsi-disk-ready.service`, `uscsi-rescan.service` | USB/SATA disk readiness at boot (keep if you want Ubiquiti disk bring-up; verify before disabling) |

### B. Disable (UniFi Application Stack & Telemetry)
These consume the bulk of RAM/CPU (Java JVM up to `-Xmx640M`, Node 24 `unifi-core` up to `1536M` limit, MongoDB 3.6, PostgreSQL 14, Fluent Bit, etc.):

| Unit | Notes |
| --- | --- |
| `unifi.service` | UniFi Network Controller (Java `temurin-25-jre`, 249 MB pkg + 194 MB JRE) |
| `ubnt-unifi-setup.service` | Setup helper (`PartOf=unifi.service`) |
| `unifi-mongodb.service` | MongoDB 3.6.23 (`mongodb-server-core` 44 MB + clients 24 MB) |
| `unifi-core.service` | UniFi Core (Node 24, `MemoryMax=1536M`, `OOMScoreAdjust=-900`) |
| `ulp-go.service` | UniFi Identity / User Login Portal (`ulp.service` alias) |
| `unifi-directory.service` | UniFi Directory Service (`directory.service` alias) |
| `unifi-identity-update.service` | Identity updater |
| `uos-agent.service` | UniFi OS Agent (11 MB) |
| `uos-discovery-client.service` | UniFi OS LAN discovery |
| `ucore-setup-listener.service` | UniFi Core setup listener |
| `unifi-audit-protect.service` | Reapplies `chattr +a /data/audit` |
| `unifi-audit-cleanup.timer` / `.service` | Audit log retention cleanup |
| `fluent-bit-audit.service` | Fluent Bit shipper to `unifi-core` |
| `ubnt-dpkg-restore.service` | Restores UniFi packages if `/boot/.fwupdate` exists |
| `ubnt-dpkg-daemon.service` | UniFi dpkg daemon (started by `sysready.target`) |
| `ubnt-systemhub.service` | Ubiquiti SystemHub daemon |
| `ustated.service` | `ustate-exporter` daemon (13 MB) |
| `uhwd.service`, `usd.service`, `usdbd.service`, `ufcd.service` | Ubiquiti hardware/storage/status-DB/fan daemons (`local-fs.target.wants`). Test disabling carefully — UCK-G2-Plus is fanless so `ufcd` is unused; `usd`/`uhwd`/`usdbd` manage UniFi storage/UI status DB. |
| `nginx.service` | Reverse proxy used by `unifi-core` (disable unless reusing nginx for your own apps) |
| `postgresql.service`, `postgresql@14-main.service` | PostgreSQL 14 cluster (disable unless reusing Postgres; `postgresql-16` is also installed) |
| `ble-http-transport.service` | Bluetooth HTTP provisioning proxy (already disabled) |
| `ucs-agent.service`, `uid-agent.service` | UniFi credential/ID agents (already disabled) |

### C. Review Carefully Before Disabling
| Unit | Why It Matters |
| --- | --- |
| `uscsi-reset-wipe.service` | Runs at `local-fs-pre.target` to wipe disks on factory reset. **Mask this** once converted to a server so you cannot accidentally wipe your SATA drive! |
| `infctld.service` | Ubiquiti control daemon handling factory-reset button press (started via `basic.target.wants`). Check if you want to disable/mask it so holding Reset won't trigger a wipe/reset! |
| `ck-ui.service` (`ulcmd.service`) | Stock OLED UI. **Disable/mask this** before running your own `/dev/fb0` status script so they don't fight over the screen. |
| `gw-ip-monitor.service` | Runs `/usr/sbin/monitor-gw-ip.py` to monitor gateway IP and trigger DHCP fallback (`192.168.1.30`). Disable if using a static IP. |
| `fallbacker-trigger.service` | Touches `/run/systemd/netif/links/fallbacker-trigger` for `systemd-networkd-fallbacker@`. |
| `rescue-srv-owner.service` | Fixes `/srv` ownership after fwupdate. |
| `avahi-daemon.service` | mDNS (`.local`). Keep if convenient, disable if unwanted. |
| `wcnss.service`, `wcnss-bluetooth.service` | Only relevant if using internal Qualcomm Wi-Fi/BT (currently inactive). |
| `unifi-sdcard@.service` / `65-unifi-sdcard.rules` | MicroSD hooks; replace/override if you want plain `/etc/fstab` mounting. |
| `uled-bootup-check.service` | Sets LED state via `uled-ctrl`. Disable if you want full manual control of `/sys/class/leds/*`. |

### D. UniFi Cron Jobs to Remove/Comment Out
Check `/etc/cron.d/`:
- `ubnt-report` — hourly `/usr/bin/ubnt_report_upload` telemetry upload
- `uos` — weekly `/usr/bin/uos system prune`
- `uos-agent` — hourly `curl` to `http://127.0.0.1:11010/api/v1/alarms/cleanup`
- `led-night-mode-update` — runs `/usr/bin/uled-ctrl fw idle` at 22:00 and 08:00
- *(Keep `vm-compact`, `e2scrub_all`, `logrotate`, `sysstat` if desired.)*

### Largest UniFi-Related Installed Packages (approx. MB)
- `unifi` (~249 MB)
- `temurin-25-jre` (~194 MB)
- `postgresql-16` (~60 MB) + `postgresql-client-16` (~11 MB)
- `postgresql-14` (~53 MB)
- `mongodb-server-core` (~44 MB) + `mongodb-clients` (~24 MB)
- `analytic-report-go` (~23 MB)
- `ustd` (~21 MB)
- `ustate-exporter` (~13 MB)
- `uos-agent` (~11 MB)
- `unifi-core`, `ulp-go`, `unifi-directory`, `unifi-identity-update`, `ucs-agent`, `uid-agent`, `uos`, `uos-discovery-client`, `ubnt-systemhub`, `fluent-bit`, `node24`, `ck-ui`, `ck-splash`

---

## 6. Instructions: Disable and/or Remove UniFi Software

### Before You Start
1. Confirm you have **working SSH access** and know your IP / console recovery (`ttyHSL0` @ `115200n8`).
2. Save a snapshot of currently enabled units and configs:
   ```bash
   systemctl list-unit-files --state=enabled > /root/enabled-units-before.txt
   cp -a /etc/cron.d /root/cron.d-backup
   ```

### Option 1 — Disable & Mask (Recommended First Step, Fully Reversible)
This stops all UniFi services from consuming RAM/CPU while keeping the packages intact in case you ever want to re-enable anything or avoid overlayfs whiteout clutter.

```bash
# 1. Stop and disable the UniFi application stack
UNIFI_SERVICES=(
  unifi.service
  ubnt-unifi-setup.service
  unifi-mongodb.service
  unifi-core.service
  ulp-go.service
  unifi-directory.service
  unifi-identity-update.service
  uos-agent.service
  uos-discovery-client.service
  ucore-setup-listener.service
  unifi-audit-protect.service
  unifi-audit-cleanup.service
  unifi-audit-cleanup.timer
  fluent-bit-audit.service
  ubnt-dpkg-restore.service
  ubnt-dpkg-daemon.service
  ubnt-systemhub.service
  ustated.service
  ble-http-transport.service
  ucs-agent.service
  uid-agent.service
  nginx.service
  postgresql.service
  postgresql@14-main.service
)

systemctl disable --now "${UNIFI_SERVICES[@]}"
```

```bash
# 2. Protect your SATA disk & prevent accidental factory reset via button
systemctl mask uscsi-reset-wipe.service
systemctl disable --now infctld.service
systemctl mask infctld.service

# 3. Free the OLED display and LEDs for your own scripts
systemctl disable --now ck-ui.service
systemctl mask ck-ui.service ulcmd.service
# Optional: disable stock LED state script
systemctl disable uled-bootup-check.service
```

```bash
# 4. Disable UniFi cron jobs (move out of /etc/cron.d)
mkdir -p /root/disabled-cron.d
mv /etc/cron.d/{ubnt-report,uos,uos-agent,led-night-mode-update} /root/disabled-cron.d/
```

```bash
# 5. Optional: disable remaining Ubiquiti status/storage daemons
# Test first and reboot to verify SSH, network, SATA, and battery shutdown still work!
# (ufcd is fan control; UCK-G2-Plus is fanless.)
systemctl disable --now ufcd.service
# Only disable these if you have confirmed nothing you need depends on them:
# systemctl disable --now uhwd.service usd.service usdbd.service
```

Reboot and verify memory usage (`free -h`), network (`ip a`), SSH, and that `device-powerloss.service` / `ubnt-zram-swap.service` remain enabled.

### Option 2 — Remove UniFi Packages (Optional, Less Necessary on OverlayFS)
Remember:
- Because `/` is an `overlayfs` over a read-only `/mnt/.rofs`, removing preinstalled packages **does NOT shrink `/mnt/.rofs`** — it creates whiteout files on `/mnt/.rwfs/data`. Only packages installed into the upper layer actually free disk space.
- Because `/etc/default/ubnt-dpkg-cache` has `DPKG_CACHE_APT_REMOVE_AS_PURGE=yes`, `apt remove` **will purge** configs and package state.

If you still want them removed (e.g., to speed up `dpkg` / `apt` and prevent accidental restarts):

```bash
# First disable Ubiquiti's dpkg restore hook so updates don't put them back
chmod -x /etc/fwupdate/post.d/020-ubnt-dpkg-restore 2>/dev/null || true
systemctl mask ubnt-dpkg-restore.service

# Back up any data/configs you care about under /data and /etc first!
# Then purge the main UniFi stack (do a --dry-run FIRST to inspect dependencies!):
apt-get purge --dry-run \
  unifi unifi-core ulp-go unifi-directory unifi-identity-update \
  ucs-agent uid-agent uos uos-agent uos-discovery-client \
  mongodb-server mongodb-server-core mongodb-clients \
  temurin-25-jre fluent-bit analytic-report-go

# If the dry-run list looks safe (NO base-files, kernel, ssh, systemd, networkd, etc.!),
# re-run without --dry-run.
# Optional afterwards:
# apt-get autoremove --dry-run
```

**DO NOT remove:**
- `cloudkey-plus-apq8053-base-files` (boot/udev/poweroff/network/sysctl/apt-pin configs)
- `cloudkey-apq8053-initramfs` (eMMC boot scripts)
- `linux-image-3.18.44-ui-qcom`
- `ubnt-zram-swap`, `ck-splash` (optional, harmless, useful for PNG rendering)
- `earlyoom` (or replace deliberately)
- `util-linux`, `libmount1`, `mount`

### Networking Tip (Static IP)
Create `/etc/systemd/network/eth0.network` (overrides `/lib/systemd/network/eth0.network`):
```ini
[Match]
Name=eth0

[Network]
Address=192.168.1.50/24
Gateway=192.168.1.1
DNS=1.1.1.1 9.9.9.9
```
If using a static IP, also disable `gw-ip-monitor.service` and `fallbacker-trigger.service`.

---

## 7. Using the OLED Display for System Status

Because `/dev/fb0` is a standard **160 × 60 RGB565** Linux framebuffer (`fb_sp8110`), driving it is straightforward once `ck-ui.service` is disabled/masked.

### Quick Sanity Checks (after disabling `ck-ui`)
```bash
# Control brightness (0-15)
echo 8 > /sys/class/backlight/fb_sp8110/brightness

# Blank screen
cat /dev/zero > /dev/fb0 2>/dev/null || true

# Or display any 160x60 PNG using Ubiquiti's built-in helper
/sbin/ck-splash -f /path/to/status.png
```

### Recommended Python Status Daemon Approach
`psutil` and DejaVu TrueType fonts (`/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf`) are **already installed**. Install Pillow (`apt-get install python3-pil`) — and optionally `python3-evdev` if you want buttons to cycle pages/wake the display.

Key implementation details for `/dev/fb0`:
- Canvas size: `160 × 60` (`RGB` image in Pillow).
- Rotation: Check whether text appears upside-down. `/sys/class/graphics/fb0/rotate` is `180`, so the driver may already rotate it, or you may need `img.rotate(180)`.
- RGB565 packing (little-endian `uint16`):
  ```python
  r = (pixel_r >> 3) & 0x1F
  g = (pixel_g >> 2) & 0x3F
  b = (pixel_b >> 3) & 0x1F
  rgb565 = (r << 11) | (g << 5) | b
  ```
- Frame size: `160 * 60 * 2 = 19,200` bytes written at offset `0` to `/dev/fb0`.
- Suggested metrics to render (1–2 compact pages or rotating every 5 s):
  - **Page 1 (Overview)**: Hostname / IPv4 (`eth0`), Uptime, CPU %, RAM used/total, Load avg
  - **Page 2 (Network & Storage)**: `eth0` Rx/Tx KB/s or MB/s, `/data` & SATA disk free %, SoC temp (`tsens_tz_sensor*` ÷ 10 °C)
  - **Page 3 (Power)**: AC online (`/sys/class/power_supply/mains/online`), Battery % (`/sys/class/power_supply/battery/capacity`), Battery temp (`÷ 10` °C)
- OLED burn-in protection: Keep brightness modest (`4`–`8`), invert or shift pixels slightly periodically, or blank after inactivity and wake on `/dev/input/event1` (reset button) or `/dev/input/event0` (power button).
- Deploy as a lightweight systemd service (`oled-status.service`, `Restart=always`, `After=network-online.target`).

---

## 8. Suggested Next Steps

1. Decide whether you want **Option 1 (disable/mask)** or **Option 2 (purge)** — Option 1 is strongly recommended first.
2. Disable `uscsi-reset-wipe.service` and `infctld.service` before installing a SATA drive with real data.
3. Configure your static IP / SSH hardening / firewall (`iptables-legacy`, since `nftables` is not in kernel `3.18.44`).
4. Install `python3-pil` (and optionally `python3-evdev`) and build the `/dev/fb0` status daemon + button handler (`oled-status.service`).
5. Repurpose `/sys/class/leds/{blue,white,ulogo_ctrl}` — e.g., `mmc1` activity on white LED, steady dim blue when healthy, blink on high temp or power loss.

---

## 9. Post-Recon Discoveries (Confirmed on Hardware)

1. **Battery `50%` is a dummy reading:** `/sys/module/qpnp_fg/parameters/` shows `batt_valid_ocv=N`, `battery_type=(null)`, `sense_type=-22`. `/sys/class/power_supply/battery/` reports static fallback values (`capacity=50`, `temp=200`, `voltage_now=0`, `current_now=0`, `charge_full=0`). The real backup battery is exposed as `/sys/class/power_supply/ext_battery` (`gpio-battery`, binary `online=1` only; `booster=0` when AC is online). There is no software charge-percentage cap to adjust.
2. **Boot-time SATA auto-formatting is `usd.service`:** On first boot with a blank disk, `usd.service` automatically partitions it into UniFi OS's `USTD:0x0` layout (`512M` + `2G` `linux_raid_member` `md0` + `1G` + `923.5G`). Disable and mask `usd.service` alongside `uscsi-reset-wipe.service` before installing a drive with data. (Initramfs `datadisk_init` only runs during a factory reset.)
3. **ASM1153E `uas` resets rename `sda` ↔ `sdb`:** `dmesg` showed `data cmplt err -108` / `uas_zap_pending` on `174c:1153`, causing re-enumeration from `/dev/sda` to `/dev/sdb`. Always mount by `UUID=` with `nofail`, and consider `usb-storage.quirks=174c:1153:u` if disconnects persist under load.
4. **`/etc/fstab` is overwritten on every boot:** Initramfs calls `create_fstab /etc/fstab /mnt/.rofs/etc/fstab /tmp/fstab /etc/fstab.extra /etc/fstab.custom` (see `/usr/share/initramfs-tools/scripts/ubnt-init/apq8053/boot-emmc`). Direct edits to `/etc/fstab` vanish after reboot — use a systemd `.mount` unit (e.g., `/etc/systemd/system/mnt-sata.mount`) or `/etc/fstab.custom`.

