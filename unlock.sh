#!/usr/bin/env bash
# =============================================================================
# UCKG2-Unlock — Interactive UniFi Cloud Key Gen 2 Plus repurposing script
#
# Converts a UCK-G2-Plus into a clean, vanilla-like headless Debian server
# while retaining hardware features (Ethernet, USB3-to-SATA, microSD, battery
# power-loss shutdown, LEDs, buttons, serial console, and the 160x60 OLED).
#
# Opinionated defaults (minimal prompts):
#   - Automatically backs up unit states, /etc/fstab, /etc/cron.d, fwupdate perms
#   - Automatically disables/masks UniFi services, telemetry, reset-wipe hooks,
#     and usd.service (auto-format) — non-destructive (no package purge)
#   - Only prompts for the decisions that actually matter:
#       1. Proceed with conversion
#       2. Disable nginx / PostgreSQL (optional shared server software)
#       3. SATA drive action (mount / wipe+format / skip, or prep /mnt/sata)
#       4. OLED monitor choice (Full / Lite / Skip)
#       5. Reboot when finished
# =============================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DRY_RUN=0
BACKUP_DIR="/root/uckg2-unlock-backup-$(date +%Y%m%d-%H%M%S)"
OLED_INSTALL_DIR="/usr/local/lib/uckg2-oled"
SATA_MOUNT="/mnt/sata"

# -----------------------------------------------------------------------------
# Output helpers
# -----------------------------------------------------------------------------
if [[ -t 1 && -z "${NO_COLOR:-}" ]]; then
    C_RESET='\033[0m'
    C_BOLD='\033[1m'
    C_DIM='\033[2m'
    C_RED='\033[1;31m'
    C_GREEN='\033[1;32m'
    C_YELLOW='\033[1;33m'
    C_CYAN='\033[1;36m'
else
    C_RESET=''; C_BOLD=''; C_DIM=''; C_RED=''; C_GREEN=''; C_YELLOW=''; C_CYAN=''
fi

log_info()    { printf "${C_CYAN}[INFO]${C_RESET} %s\n" "$*"; }
log_ok()      { printf "${C_GREEN}[ OK ]${C_RESET} %s\n" "$*"; }
log_warn()    { printf "${C_YELLOW}[WARN]${C_RESET} %s\n" "$*"; }
log_err()     { printf "${C_RED}[ERR ]${C_RESET} %s\n" "$*" >&2; }
log_section() {
    printf "\n${C_BOLD}${C_CYAN}==> %s${C_RESET}\n" "$*"
    printf "${C_DIM}%s${C_RESET}\n" "------------------------------------------------------------------------"
}

run_cmd() {
    if [[ "$DRY_RUN" -eq 1 ]]; then
        printf "${C_YELLOW}[DRY-RUN]${C_RESET} %s\n" "$*"
        return 0
    fi
    "$@"
}

run_sh() {
    if [[ "$DRY_RUN" -eq 1 ]]; then
        printf "${C_YELLOW}[DRY-RUN]${C_RESET} sh -c %q\n" "$1"
        return 0
    fi
    sh -c "$1"
}

confirm() {
    local prompt="$1"
    local default="${2:-n}"
    local hint="[y/N]"
    [[ "$default" == "y" ]] && hint="[Y/n]"
    local reply=""
    if [[ ! -t 0 ]]; then
        [[ "$default" == "y" ]]
        return
    fi
    while true; do
        printf "${C_BOLD}%s %s: ${C_RESET}" "$prompt" "$hint"
        IFS= read -r reply || return 1
        reply="${reply,,}"
        if [[ -z "$reply" ]]; then
            [[ "$default" == "y" ]]
            return
        fi
        case "$reply" in
            y|yes) return 0 ;;
            n|no)  return 1 ;;
            *)     printf "Please answer y or n.\n" ;;
        esac
    done
}

prompt_value() {
    local prompt="$1"
    local default="$2"
    local reply=""
    if [[ ! -t 0 ]]; then
        printf '%s' "$default"
        return
    fi
    printf "${C_BOLD}%s [%s]: ${C_RESET}" "$prompt" "$default" >&2
    IFS= read -r reply || true
    printf '%s' "${reply:-$default}"
}

usage() {
    cat <<EOF
Usage: sudo ./unlock.sh [OPTIONS]

Converts a UniFi Cloud Key Gen 2 Plus into a clean headless Debian server.

Options:
  --dry-run       Show every command and file change without modifying anything
  -h, --help      Show this help message and exit
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --dry-run) DRY_RUN=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) log_err "Unknown option: $1"; usage; exit 1 ;;
    esac
done

# -----------------------------------------------------------------------------
# Systemd helpers
# -----------------------------------------------------------------------------
unit_exists() {
    local u="$1"
    [[ -e "/usr/lib/systemd/system/$u" || -e "/lib/systemd/system/$u" || -e "/etc/systemd/system/$u" ]] && return 0
    if [[ "$u" == *@*.service ]]; then
        compgen -G "/etc/systemd/system/*.wants/$u" >/dev/null && return 0
        systemctl list-units --all --no-legend --plain "$u" 2>/dev/null | grep -q "$u" && return 0
    fi
    return 1
}

unit_is_masked() {
    [[ "$(readlink "/etc/systemd/system/$1" 2>/dev/null || true)" == "/dev/null" ]]
}

disable_units() {
    local u
    for u in "$@"; do
        if unit_exists "$u"; then
            if unit_is_masked "$u"; then
                log_ok "$u (already masked)"
            else
                log_info "Disabling $u"
                run_cmd systemctl disable --now "$u" || log_warn "Could not disable $u (continuing)"
            fi
        fi
    done
}

mask_units() {
    local u
    for u in "$@"; do
        if unit_exists "$u"; then
            if unit_is_masked "$u"; then
                log_ok "$u (already masked)"
            else
                log_info "Masking $u"
                run_cmd systemctl disable --now "$u" 2>/dev/null || true
                run_cmd systemctl mask "$u" || log_warn "Could not mask $u (continuing)"
            fi
        fi
    done
}

# -----------------------------------------------------------------------------
# 1. Pre-flight & System Overview
# -----------------------------------------------------------------------------
preflight() {
    if [[ "$DRY_RUN" -eq 0 && "$EUID" -ne 0 ]]; then
        log_err "Run as root (sudo ./unlock.sh), or use --dry-run."
        exit 1
    fi

    local fw_ver="unknown" os_name="unknown" kern mem_line swap_line
    [[ -r /usr/lib/version ]] && fw_ver="$(tr -d '\r\n' < /usr/lib/version)"
    [[ -r /etc/os-release ]] && os_name="$(. /etc/os-release && printf '%s' "${PRETTY_NAME:-unknown}")"
    kern="$(uname -r)"
    mem_line="$(free -h | awk '/^Mem:/ {print $2 " total, " $3 " used, " $7 " available"}')"
    swap_line="$(free -h | awk '/^Swap:/ {print $2 " total, " $3 " used"}')"

    printf "${C_BOLD}"
    cat <<'BANNER'
 _   _  ____ _  ______ ____    _   _       _            _
| | | |/ ___| |/ / ___|___ \  | | | |_ __ | | ___   ___| | __
| | | | |   | ' / |  _  __) | | | | | '_ \| |/ _ \ / __| |/ /
| |_| | |___| . \ |_| |/ __/  | |_| | | | | | (_) | (__|   <
 \___/ \____|_|\_\____|_____|  \___/|_| |_|_|\___/ \___|_|\_\
BANNER
    printf "${C_RESET}"
    [[ "$DRY_RUN" -eq 1 ]] && printf "${C_YELLOW}*** DRY-RUN MODE: no system changes will be made ***${C_RESET}\n\n"

    log_section "System Overview"
    printf "  %-12s %s\n" "Firmware:" "$fw_ver"
    printf "  %-12s %s\n" "OS:"       "$os_name"
    printf "  %-12s %s\n" "Kernel:"   "$kern"
    printf "  %-12s %s\n" "Memory:"   "$mem_line"
    printf "  %-12s %s\n" "Swap:"     "$swap_line"
    printf "  %-12s %s\n" "Hostname:" "$(hostname)"

    if ! grep -qiE 'uckp|apq8053|cloudkey' <<< "$fw_ver $kern"; then
        log_warn "Does not look like a UCK-G2-Plus (APQ8053) firmware build."
        confirm "Continue anyway?" n || exit 0
    fi

    local missing=() t
    for t in systemctl systemd-escape lsblk blkid wipefs parted mkfs.ext4 mdadm findmnt mount umount python3; do
        command -v "$t" >/dev/null 2>&1 || missing+=("$t")
    done
    [[ ${#missing[@]} -gt 0 ]] && log_warn "Missing tools: ${missing[*]}"

    printf "\n${C_YELLOW}Platform Notes:${C_RESET}\n"
    cat <<'EOF'
  - OverlayFS root: '/' overlays read-only /mnt/.rofs with /mnt/.rwfs/data.
    Disabling/masking frees RAM cleanly; purging packages does NOT shrink /mnt/.rofs.
  - /etc/fstab is regenerated on EVERY boot by initramfs (from /mnt/.rofs/etc/fstab
    + /etc/fstab.custom). Persistent mounts use a systemd .mount unit instead.
  - Kernel 3.18: no nftables (use iptables-legacy), btrfs, fuse, dm-crypt, watchdog,
    in-kernel WireGuard, or cgroups v2. Keep APT pins in /etc/apt/preferences.d/.
EOF

    printf "\nThis will automatically:\n"
    cat <<EOF
  1. Back up unit states, /etc/fstab, /etc/cron.d, and fwupdate perms to:
     ${BACKUP_DIR}
  2. Disable UniFi apps, telemetry, UI/status/fan/WCNSS daemons & UniFi cron jobs
  3. Mask ubnt-dpkg-restore, infctld (reset button wipe), usd (SATA auto-format),
     and uscsi-reset-wipe; disable /etc/fwupdate/post.d/020-ubnt-dpkg-restore
  4. Keep core OS/hardware units (ssh, systemd-networkd, zram, device-powerloss,
     device-poweroff, earlyoom, serial-getty@ttyHSL0, cron, syslog-ng, sysstat)
EOF
    printf "\n"
    if ! confirm "Proceed with UniFi debloat and hardware protection?" y; then
        log_info "Aborted by user."
        exit 0
    fi
}

# -----------------------------------------------------------------------------
# 2. Backup + Vanilla Linux Debloat (automatic)
# -----------------------------------------------------------------------------
backup_and_debloat() {
    log_section "1. Backup & Disable UniFi Stack"

    run_cmd mkdir -p "$BACKUP_DIR"
    run_sh "systemctl list-unit-files --state=enabled --no-pager > '$BACKUP_DIR/enabled-units.txt'"
    run_sh "systemctl list-unit-files --state=masked --no-pager > '$BACKUP_DIR/masked-units.txt'"
    [[ -f /etc/fstab ]] && run_cmd cp -a /etc/fstab "$BACKUP_DIR/fstab.bak"
    [[ -d /etc/cron.d ]] && run_cmd cp -a /etc/cron.d "$BACKUP_DIR/cron.d.bak"
    [[ -d /etc/fwupdate/post.d ]] && run_sh "ls -la /etc/fwupdate/post.d > '$BACKUP_DIR/fwupdate-post.d.txt'"
    log_ok "Backup saved to $BACKUP_DIR"

    local disable_list=(
        # UniFi applications & telemetry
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
        ubnt-systemhub.service
        ustated.service
        ble-http-transport.service
        ucs-agent.service
        uid-agent.service
        # Ubiquiti hardware/storage/UI helpers not needed on vanilla Linux
        ufcd.service
        uhwd.service
        usdbd.service
        uscsi-disk-ready.service
        uscsi-rescan.service
        uled-bootup-check.service
        # Inactive Qualcomm Wi-Fi/BT
        wcnss.service
        wcnss-bluetooth.service
    )
    disable_units "${disable_list[@]}"

    # Mask dangerous, auto-restoring, and static/vendor-wanted units
    # (ubnt-dpkg-daemon is pulled in by /usr/lib/systemd/system/sysready.target.wants;
    #  analytic-report fails once /etc/cron.d/ubnt-report is removed)
    mask_units \
        ubnt-dpkg-restore.service \
        ubnt-dpkg-daemon.service \
        analytic-report.service \
        analytic-report-monitor.service \
        analytic-report-ramoops.service \
        anonid.service \
        infctld.service \
        usd.service \
        uscsi-reset-wipe.service

    # Disable post-fwupdate UniFi restore hook
    if [[ -x /etc/fwupdate/post.d/020-ubnt-dpkg-restore ]]; then
        run_cmd chmod -x /etc/fwupdate/post.d/020-ubnt-dpkg-restore
        log_ok "Disabled /etc/fwupdate/post.d/020-ubnt-dpkg-restore"
    fi

    # Quarantine UniFi cron jobs
    local cron_jobs=() cj
    for cj in ubnt-report uos uos-agent led-night-mode-update; do
        [[ -f "/etc/cron.d/$cj" ]] && cron_jobs+=("$cj")
    done
    if [[ ${#cron_jobs[@]} -gt 0 ]]; then
        run_cmd mkdir -p /root/disabled-cron.d
        for cj in "${cron_jobs[@]}"; do
            run_cmd mv "/etc/cron.d/$cj" "/root/disabled-cron.d/$cj"
        done
        log_ok "Moved UniFi cron jobs (${cron_jobs[*]}) to /root/disabled-cron.d/"
    fi

    # Prompt once for shared server services (nginx + PostgreSQL)
    local shared=()
    unit_exists nginx.service && shared+=(nginx.service)
    unit_exists postgresql.service && shared+=(postgresql.service)
    while IFS= read -r u; do
        [[ -n "$u" ]] && shared+=("$u")
    done < <(
        {
            find /etc/systemd/system -name 'postgresql@*.service' -printf '%f\n' 2>/dev/null || true
            systemctl list-units --all --no-legend --plain 'postgresql@*.service' 2>/dev/null | awk '{print $1}' || true
        } | sort -u
    )
    if [[ ${#shared[@]} -gt 0 ]]; then
        printf "\n"
        if confirm "Also disable nginx & PostgreSQL (${shared[*]})?" y; then
            disable_units "${shared[@]}"
        fi
    fi
}

# -----------------------------------------------------------------------------
# 3. SATA Detection & Provisioning
# -----------------------------------------------------------------------------
detect_sata_dev() {
    local candidates=() p
    for p in /sys/block/sd*; do
        [[ -e "$p" ]] && candidates+=("$p")
    done
    [[ ${#candidates[@]} -eq 0 ]] && return 1

    local name sectors real
    for p in "${candidates[@]}"; do
        name="$(basename "$p")"
        sectors="$(cat "$p/size" 2>/dev/null || echo 0)"
        real="$(readlink -f "$p" 2>/dev/null || true)"
        if [[ "$sectors" -gt 0 && ( "$real" == *"/2-1.2/"* || "$real" == *"usb-0:1.2"* ) ]]; then
            printf '%s' "$name"
            return 0
        fi
    done
    for p in "${candidates[@]}"; do
        name="$(basename "$p")"
        sectors="$(cat "$p/size" 2>/dev/null || echo 0)"
        if [[ "$sectors" -gt 0 ]]; then
            printf '%s' "$name"
            return 0
        fi
    done
    return 1
}

add_mount_unit() {
    local uuid="$1" mnt="$2" unit_name unit_path unit_content
    unit_name="$(systemd-escape -p --suffix=mount "$mnt")"
    unit_path="/etc/systemd/system/${unit_name}"

    run_cmd mkdir -p "$mnt"
    unit_content="[Unit]
Description=Persistent SATA mount (${mnt})
After=local-fs.target
ConditionPathExists=/dev/disk/by-uuid/${uuid}

[Mount]
What=/dev/disk/by-uuid/${uuid}
Where=${mnt}
Type=ext4
Options=defaults,noatime,nofail
TimeoutSec=15

[Install]
WantedBy=multi-user.target
"
    if [[ "$DRY_RUN" -eq 1 ]]; then
        printf "${C_YELLOW}[DRY-RUN]${C_RESET} write %s:\n%s" "$unit_path" "$unit_content"
    else
        printf '%s' "$unit_content" > "$unit_path"
    fi

    run_cmd systemctl daemon-reload
    run_cmd systemctl enable --now "$unit_name"
    [[ "$DRY_RUN" -eq 0 ]] && df -h "$mnt"
    SATA_MOUNT="$mnt"
    log_ok "Enabled and mounted ${unit_name} (UUID=${uuid} -> ${mnt})"
}

sata_mount_existing() {
    local dev="$1" parts=()
    while IFS= read -r p; do
        [[ -n "$p" ]] && parts+=("$p")
    done < <(lsblk -lnpo NAME,FSTYPE "/dev/$dev" | awk '$2=="ext4"{print $1}')

    if [[ ${#parts[@]} -eq 0 ]]; then
        log_warn "No ext4 partitions found on /dev/$dev."
        return 1
    fi

    local sel="${parts[0]}"
    if [[ ${#parts[@]} -gt 1 ]]; then
        printf "\next4 partitions on /dev/%s:\n" "$dev"
        local i=1
        for p in "${parts[@]}"; do
            printf "  %d) %s  (%s, label=%s)\n" "$i" "$p" \
                "$(lsblk -dno SIZE "$p" 2>/dev/null || echo "?")" \
                "$(blkid -s LABEL -o value "$p" 2>/dev/null || echo "-")"
            i=$((i + 1))
        done
        local choice
        choice="$(prompt_value "Select partition" "1")"
        [[ "$choice" =~ ^[0-9]+$ ]] && (( choice >= 1 && choice <= ${#parts[@]} )) || { log_err "Invalid selection."; return 1; }
        sel="${parts[$((choice - 1))]}"
    fi

    local uuid mnt
    uuid="$(blkid -s UUID -o value "$sel" 2>/dev/null || true)"
    [[ -n "$uuid" ]] || { log_err "Could not read UUID for $sel."; return 1; }
    mnt="$(prompt_value "Mount point" "/mnt/sata")"
    add_mount_unit "$uuid" "$mnt"
}

sata_wipe_format_mount() {
    local dev="$1" full="/dev/$1" sz model
    sz="$(lsblk -dno SIZE "$full" 2>/dev/null || echo "unknown")"
    model="$(lsblk -dno MODEL "$full" 2>/dev/null || echo "unknown")"

    printf "\n${C_RED}WARNING: PERMANENTLY ERASES ALL DATA ON %s (%s, %s)${C_RESET}\n" "$full" "$sz" "$model"
    if [[ "$DRY_RUN" -eq 0 ]]; then
        local typed
        typed="$(prompt_value "Type '${dev}' to confirm (anything else aborts)" "")"
        [[ "$typed" == "$dev" ]] || { log_info "Aborted wipe of $full."; return 0; }
    fi

    local label mnt mp part
    label="$(prompt_value "ext4 label" "data1tb")"
    mnt="$(prompt_value "Mount point" "/mnt/sata")"

    while IFS= read -r mp; do
        [[ -n "$mp" ]] && run_cmd umount "$mp"
    done < <(lsblk -lnpo MOUNTPOINT "$full" | awk 'NF')

    while IFS= read -r part; do
        if [[ -n "$part" ]] && blkid "$part" 2>/dev/null | grep -q 'linux_raid_member'; then
            log_info "Clearing mdadm RAID superblock on $part"
            run_sh "mdadm --zero-superblock '$part' 2>/dev/null || true"
        fi
    done < <(lsblk -lnpo NAME "$full" | tail -n +2)

    run_cmd wipefs -a "$full"
    run_cmd parted -s "$full" mklabel gpt mkpart primary ext4 0% 100%

    if [[ "$DRY_RUN" -eq 0 ]]; then
        partprobe "$full" 2>/dev/null || true
        udevadm settle 2>/dev/null || sleep 2
        local p1="${full}1"
        [[ -b "$p1" ]] || sleep 2
        [[ -b "$p1" ]] || { log_err "Partition $p1 did not appear."; return 1; }
        mkfs.ext4 -L "$label" "$p1"
        udevadm settle 2>/dev/null || true
        add_mount_unit "$(blkid -s UUID -o value "$p1")" "$mnt"
    else
        run_cmd mkfs.ext4 -L "$label" "${full}1"
        run_sh "# create persistent systemd .mount unit for $mnt using UUID of ${full}1"
        SATA_MOUNT="$mnt"
    fi
}

sata_setup() {
    log_section "2. SATA Hard Drive"

    if dmesg 2>/dev/null | grep -qE 'uas_zap_pending|data cmplt err'; then
        log_warn "Detected ASM1153E UAS reset(s) in dmesg (can rename sda <-> sdb)."
        log_info "Mounts use UUID= + nofail. If disconnects persist: usb-storage.quirks=174c:1153:u"
    fi

    local sata_dev=""
    if sata_dev="$(detect_sata_dev)"; then
        local sz model
        sz="$(lsblk -dno SIZE "/dev/$sata_dev" 2>/dev/null || echo "?")"
        model="$(lsblk -dno MODEL "/dev/$sata_dev" 2>/dev/null || echo "?")"
        log_ok "Detected /dev/${sata_dev} (${sz}, ${model})"
        lsblk -o NAME,SIZE,TYPE,FSTYPE,LABEL,UUID,MOUNTPOINT "/dev/$sata_dev"
        blkid "/dev/${sata_dev}"* 2>/dev/null | grep -q 'USTD:0x0' && \
            log_warn "Found UniFi USTD:0x0 RAID metadata (from usd.service before it was masked)."

        printf "\n  1) Mount existing ext4 partition (persistent systemd .mount unit)\n"
        printf "  2) Wipe, format as single GPT ext4 partition, and mount\n"
        printf "  3) Skip\n"
        case "$(prompt_value "SATA action" "3")" in
            1) sata_mount_existing "$sata_dev" || true ;;
            2) sata_wipe_format_mount "$sata_dev" || true ;;
            *) log_info "Skipped SATA configuration." ;;
        esac
    else
        log_info "No SATA drive detected (usd.service & uscsi-reset-wipe.service are already masked)."
        if confirm "Pre-create /mnt/sata for a future drive?" y; then
            run_cmd mkdir -p /mnt/sata
            log_ok "Created /mnt/sata"
        fi
        cat <<'EOF'
When you add a drive later:
  lsblk -o NAME,SIZE,MODEL,TRAN                                  # confirm sda/sdb
  parted -s /dev/sdX mklabel gpt mkpart primary ext4 0% 100%
  mkfs.ext4 -L data1tb /dev/sdX1 && blkid /dev/sdX1              # copy UUID
  # Add to /etc/fstab.custom (or re-run ./unlock.sh to create mnt-sata.mount):
  #   echo "UUID=<uuid> /mnt/sata ext4 defaults,noatime,nofail 0 2" >> /etc/fstab.custom
EOF
    fi
}

# -----------------------------------------------------------------------------
# 4. OLED Display Setup
# -----------------------------------------------------------------------------
setup_oled() {
    log_section "3. OLED Display (/dev/fb0, 160x60 SP8110)"
    if [[ ! -e /dev/fb0 ]]; then
        log_warn "/dev/fb0 not found — skipping."
        return
    fi

    printf "  1) Full  — oled_status.py (4 pages, sparklines, 8-core bars, reset button; ~48M cap)\n"
    printf "  2) Lite  — oled_lite.py   (single screen, pure stdlib, 3s refresh; ~24M cap)\n"
    printf "  3) Skip\n"
    local choice
    choice="$(prompt_value "OLED monitor" "1")"

    local script_name unit_name other_unit flags desc nice_val mem_max
    case "$choice" in
        1)
            script_name="oled_status.py"
            unit_name="oled-status.service"
            other_unit="oled-lite.service"
            flags="--interval 1.0 --cycle 6.0 --brightness 8"
            desc="Full"; nice_val="10"; mem_max="48M"
            if ! python3 -c "import psutil" >/dev/null 2>&1; then
                log_warn "python3-psutil is missing (required for Full mode; Lite needs no extras)."
            fi
            ;;
        2)
            script_name="oled_lite.py"
            unit_name="oled-lite.service"
            other_unit="oled-status.service"
            flags="--interval 3.0 --mount ${SATA_MOUNT} --brightness 6"
            desc="Lite"; nice_val="15"; mem_max="24M"
            ;;
        *)
            log_info "Skipped OLED setup."
            return
            ;;
    esac

    [[ -f "$SCRIPT_DIR/oled/$script_name" ]] || { log_err "Missing $SCRIPT_DIR/oled/$script_name"; return 1; }

    mask_units ck-ui.service ulcmd.service
    unit_exists "$other_unit" && disable_units "$other_unit"

    run_cmd mkdir -p "$OLED_INSTALL_DIR"
    run_cmd cp "$SCRIPT_DIR/oled/$script_name" "$OLED_INSTALL_DIR/$script_name"
    run_cmd chmod 755 "$OLED_INSTALL_DIR/$script_name"

    local unit_content
    unit_content="[Unit]
Description=UCK-G2-Plus OLED System Status (${desc})
After=network-online.target local-fs.target
Wants=network-online.target
Conflicts=ck-ui.service ${other_unit}

[Service]
Type=simple
ExecStart=/usr/bin/python3 ${OLED_INSTALL_DIR}/${script_name} ${flags}
Restart=always
RestartSec=3
Nice=${nice_val}
MemoryMax=${mem_max}

[Install]
WantedBy=multi-user.target
"
    if [[ "$DRY_RUN" -eq 1 ]]; then
        printf "${C_YELLOW}[DRY-RUN]${C_RESET} write /etc/systemd/system/%s:\n%s" "$unit_name" "$unit_content"
    else
        printf '%s' "$unit_content" > "/etc/systemd/system/$unit_name"
    fi

    run_cmd systemctl daemon-reload
    run_cmd systemctl enable --now "$unit_name"
    log_ok "Installed & started $unit_name"
    log_info "Tweak flags anytime in /etc/systemd/system/$unit_name"
}

cleanup_self() {
    # Safety guard: only ever remove a dedicated unlock directory containing unlock.sh + oled/
    if [[ -z "$SCRIPT_DIR" || "$SCRIPT_DIR" == "/" || "$SCRIPT_DIR" == "/root" || "$SCRIPT_DIR" == "/tmp" || "$SCRIPT_DIR" == "${HOME:-/root}" ]]; then
        log_warn "Refusing to auto-delete unsafe SCRIPT_DIR: $SCRIPT_DIR"
        return
    fi
    if [[ ! -f "$SCRIPT_DIR/unlock.sh" || ! -d "$SCRIPT_DIR/oled" ]]; then
        log_warn "Skipping self-cleanup (unexpected contents in $SCRIPT_DIR)."
        return
    fi

    # Protect local git working copies (e.g., when developing/testing the repo)
    if [[ -d "$SCRIPT_DIR/.git" ]]; then
        if ! confirm "Remove cloned repo directory '$SCRIPT_DIR'?" n; then
            log_info "Kept $SCRIPT_DIR (git repo detected)."
            return
        fi
    fi

    log_info "Cleaning up temporary files in $SCRIPT_DIR"
    cd / || true
    run_cmd rm -rf "$SCRIPT_DIR"
    log_ok "Removed $SCRIPT_DIR (installed OLED monitor lives in $OLED_INSTALL_DIR)"
}

# -----------------------------------------------------------------------------
# 5. Summary
# -----------------------------------------------------------------------------
summary() {
    log_section "Done"
    printf "  Memory: %s\n" "$(free -h | awk '/^Mem:/ {print $2 " total, " $3 " used, " $7 " available"}')"
    printf "  Backup: %s\n" "$BACKUP_DIR"
    printf "  Notes:  Use iptables-legacy (no nftables on 3.18); override /etc/systemd/network/eth0.network\n"
    printf "          for static IP (and disable gw-ip-monitor/fallbacker-trigger if desired).\n\n"
    cleanup_self
    printf "\n"
    if confirm "Reboot now to verify clean boot?" n; then
        run_cmd reboot
    fi
}

preflight
backup_and_debloat
sata_setup
setup_oled
summary
