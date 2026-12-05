#!/usr/bin/env bash
# TESTER role, PRIVILEGED, optional, Raspberry Pi (any host on a microSD card): keep the host's own writes off the
# card. Run once by a host admin; idempotent. Installs the files in tester/pi-storage/ (docs/rig-setup.md
# "Raspberry Pi hosts: keep the writes off the microSD card"):
#   BlueZ state (/var/lib/bluetooth) in RAM, written back at shutdown  hil-bt-state-ram(.service)
#   UPower history on tmpfs                                            var-lib-upower.mount
#   swap on zram only (Raspberry Pi OS rpi-swap)                       10-zram-only.conf
#   apt doesn't keep downloaded .debs                                  99-no-keep-downloaded.conf
#
#   sudo tester/bootstrap-pi-storage.sh            # install; switches at the next boot
#   sudo tester/bootstrap-pi-storage.sh --now      # install and switch now: restarts bluetooth (drops BLE links)
#   sudo tester/bootstrap-pi-storage.sh --status
#   sudo tester/bootstrap-pi-storage.sh --remove   # write BlueZ state back, unmount, remove everything
#
# Run --now and --remove only with no test running (tester/rig-status.sh): restarting bluetooth drops every link.
set -euo pipefail
src="$(cd "$(dirname "$0")" && pwd)/pi-storage"
mode=install
case "${1:-}" in
  "") ;;
  --now) mode=now ;;
  --status) mode=status ;;
  --remove) mode=remove ;;
  *) echo "usage: $0 [--now|--status|--remove]" >&2; exit 2 ;;
esac
[[ $EUID -eq 0 ]] || { echo "must run as root: sudo $0 ${1:-}" >&2; exit 1; }

SCRIPT=/usr/local/sbin/hil-bt-state-ram
UNITS=(hil-bt-state-ram.service var-lib-upower.mount)
SWAP_DIR=/etc/rpi/swap.conf.d
APT_CONF=/etc/apt/apt.conf.d/99-no-keep-downloaded.conf

status() {
  for m in /var/lib/bluetooth /var/lib/upower; do
    if findmnt -n "$m" >/dev/null; then echo "$m: $(findmnt -n -o FSTYPE "$m")"; else echo "$m: on disk"; fi
  done
  local u en
  for u in "${UNITS[@]}"; do
    en=$(systemctl is-enabled "$u" 2>/dev/null) || true
    [[ -n $en && $en != not-found ]] || { echo "$u: not installed"; continue; }
    echo "$u: $en, $(systemctl is-active "$u" 2>/dev/null || true)"
  done
  if [[ -f $SWAP_DIR/10-zram-only.conf ]]; then echo "swap: zram only (from the next boot)"; else echo "swap: distro default"; fi
  swapon --show=NAME --noheadings 2>/dev/null | sed 's/^/  swap device: /'
  if [[ -f $APT_CONF ]]; then echo "apt: .debs not kept"; else echo "apt: .debs kept"; fi
}

if [[ $mode == status ]]; then status; exit 0; fi

if [[ $mode == remove ]]; then
  echo "== stopping bluetooth + upower, writing BlueZ state back to the card"
  systemctl stop bluetooth upower 2>/dev/null || true
  systemctl disable --now "${UNITS[@]}" 2>/dev/null || true
  rm -f "$SCRIPT" "${UNITS[@]/#//etc/systemd/system/}" "$SWAP_DIR/10-zram-only.conf" "$APT_CONF"
  systemctl daemon-reload
  systemctl start bluetooth upower 2>/dev/null || true
  status
  echo "removed; zram-only swap reverts at the next boot"
  exit 0
fi

echo "== packages"
command -v rsync >/dev/null || { apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends rsync >/dev/null; }

echo "== files"
install -m 0755 "$src/hil-bt-state-ram" "$SCRIPT"
install -m 0644 "$src/hil-bt-state-ram.service" "$src/var-lib-upower.mount" /etc/systemd/system/
install -m 0644 "$src/99-no-keep-downloaded.conf" "$APT_CONF"
if [[ -d $SWAP_DIR ]]; then
  install -m 0644 "$src/10-zram-only.conf" "$SWAP_DIR/"
else
  echo "   no $SWAP_DIR (not Raspberry Pi OS's rpi-swap): swap left as it is"
fi
if grep -q '^/var/lib/bluetooth/.*/cache$' < <(findmnt -n -t tmpfs -o TARGET); then
  echo "   NOTE: a tmpfs is mounted over a BlueZ cache/ directory (the older cache-only fix): remove whatever mounts it"
fi
systemctl daemon-reload
systemctl enable "${UNITS[@]}"

if [[ $mode == now ]]; then
  echo "== switching now (bluetooth restarts)"
  systemctl stop bluetooth upower
  systemctl start "${UNITS[@]}"
  systemctl start bluetooth upower
else
  echo "   switches at the next boot (or run again with --now)"
fi
status
echo "A power cut loses BlueZ changes since boot (a new bond is paired again on the next run). Before pulling the"
echo "plug: sudo $SCRIPT sync"
