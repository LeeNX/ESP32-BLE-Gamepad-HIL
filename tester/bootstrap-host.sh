#!/usr/bin/env bash
# TESTER role, PRIVILEGED half. Run once by a host admin (root / sudo). Does
# everything that needs root; the CI/test user then runs tester/bootstrap.sh
# (no sudo) for the venv + config. Idempotent -- safe to re-run.
#
#   sudo tester/bootstrap-host.sh --user hil
#   sudo HIL_USER=hil tester/bootstrap-host.sh
#   sudo tester/bootstrap-host.sh --user hil --bt-adapter 18:69:45:F3:4C:D3 --disable-usb-bt 8087:07da --no-tailscale
#
# What it does: apt deps, system locale, the bluetooth service + rfkill unblock,
# a sudo rule for `systemctl restart bluetooth` only, adds the target user to
# dialout/input/plugdev/bluetooth/systemd-journal, makes the kernel log readable
# (kernel.dmesg_restrict=0), and installs the DUT udev rule. Options:
#   --bt-adapter A        the Bluetooth controller the tests use (a BD address, recommended, or hciN), written as
#                         HIL_BT_ADAPTER to /etc/environment so CI's non-interactive ssh sessions see it too
#   --disable-usb-bt V:P  switch off a USB Bluetooth controller (vendor:product from lsusb) with a udev rule, so it
#                         can't keep its own bonds with the boards and win reconnects; repeatable; reboot to apply
#   --no-tailscale        skip installing Tailscale (a host CI doesn't reach directly, e.g. a second BLE host)
#
# What it does NOT do (unprivileged -- tester/bootstrap.sh) or manual (hardware
# / secrets): the pytest venv, hil_config.local.toml, attaching the ESP32 + BLE
# adapter, the CI ssh key in the user's ~/.ssh/authorized_keys. Optional extras, each its own script:
# tester/bootstrap-sinput.sh, tester/bootstrap-watchdog.sh, tester/bootstrap-pi-storage.sh,
# tester/bootstrap-remote-ssh.sh (a second BLE host). See docs/rig-setup.md.
set -euo pipefail
cd "$(dirname "$0")/.."

TARGET_USER=${HIL_USER:-}
BT_ADAPTER=""
DISABLE_USB_BT=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --user) TARGET_USER=$2; shift 2 ;;
    --bt-adapter) BT_ADAPTER=$2; shift 2 ;;
    --disable-usb-bt) DISABLE_USB_BT+=("$2"); shift 2 ;;
    --no-tailscale) NO_TAILSCALE=1; shift ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done

if [[ $EUID -ne 0 ]]; then
  echo "must run as root: sudo tester/bootstrap-host.sh --user <ci-user>" >&2
  exit 1
fi
TARGET_USER=${TARGET_USER:-${SUDO_USER:-}}
if [[ -z "$TARGET_USER" ]]; then
  echo "set the target (CI/test) user: --user <name> or HIL_USER=<name>" >&2
  exit 2
fi
id "$TARGET_USER" >/dev/null 2>&1 || { echo "no such user: $TARGET_USER" >&2; exit 2; }
if [[ -n $BT_ADAPTER && ! $BT_ADAPTER =~ ^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$|^hci[0-9]+$ ]]; then
  echo "--bt-adapter: a BD address (AA:BB:CC:DD:EE:FF) or hciN, not '$BT_ADAPTER'" >&2
  exit 2
fi
for d in "${DISABLE_USB_BT[@]}"; do
  [[ $d =~ ^[0-9A-Fa-f]{4}:[0-9A-Fa-f]{4}$ ]] || { echo "--disable-usb-bt: vendor:product as lsusb prints it (8087:07da), not '$d'" >&2; exit 2; }
done

echo "== apt deps"
apt-get update -qq
apt-get install -y --no-install-recommends \
  bluez rfkill upower \
  python3-venv python3-dev build-essential \
  git rsync openssh-client \
  locales locales-all
# upower: userland battery cross-check (test_battery.py). It reads BlueZ's
# org.bluez.Battery1 interface, which the tests also check directly via D-Bus.
# locales-all: sshd forwards the operator's LANG/LC_* (a Mac sends
# LC_ALL=en_US.UTF-8) and bash/python warn if that locale isn't built. Shipping
# every locale is simplest for a box many people ssh into; pin the node's own
# default too so cron/CI runs are deterministic regardless of client.
update-locale LANG=C.UTF-8

echo "== bluetooth service"
systemctl enable --now bluetooth
# rfkill lives in /usr/sbin; a fresh Pi image often ships BT soft-blocked, which
# makes `bluetoothctl power on` fail with org.bluez.Error.Failed. main.conf
# AutoEnable=true (Debian/RPi default) then powers it once unblocked.
RFKILL=$(command -v rfkill || echo /usr/sbin/rfkill)
"$RFKILL" unblock bluetooth || true
if "$RFKILL" list bluetooth 2>/dev/null | grep -q 'Soft blocked: yes'; then
  echo "   WARNING: bluetooth still soft-blocked -- pairing will not work"
fi

echo "== passwordless bluetooth restart for $TARGET_USER"
# hil.bluetooth.restart_adapter() recovers a wedged BlueZ/HCI stack (the
# "le-connection-abort-by-local" / stuck-pairing class of rig flake, see
# hil-rig-ble-flake-sep09) by restarting the service mid-test-run. Scoped to
# exactly this one command -- not a blanket NOPASSWD -- so a compromised CI
# job can bounce bluetoothd and nothing else.
SUDOERS_FILE=/etc/sudoers.d/hil-bluetooth-restart
echo "$TARGET_USER ALL=(root) NOPASSWD: /usr/bin/systemctl restart bluetooth" > "$SUDOERS_FILE.tmp"
visudo -cf "$SUDOERS_FILE.tmp" >/dev/null
chmod 0440 "$SUDOERS_FILE.tmp"
mv "$SUDOERS_FILE.tmp" "$SUDOERS_FILE"

echo "== groups for $TARGET_USER (serial / input / hidraw / bluetooth / journal)"
# 'input' is the one people miss: without it evdev.list_devices() returns [] for
# this user and every test times out finding the gamepad node. systemd-journal:
# the kernel log and bluetoothd's disconnect reasons from the journal (hil.sysinfo).
usermod -aG dialout,input,plugdev "$TARGET_USER"
for g in bluetooth systemd-journal; do
  if getent group "$g" >/dev/null; then usermod -aG "$g" "$TARGET_USER"; else echo "   (no '$g' group here, skipped)"; fi
done

echo "== kernel log readable (kernel.dmesg_restrict=0)"
# Preflight's USB check and sinput_hil.py read dmesg. Raspberry Pi OS already
# allows it; Ubuntu doesn't, and every run would stop at preflight. The cost: any
# local user can read the kernel log.
echo "kernel.dmesg_restrict = 0" > /etc/sysctl.d/90-hil-dmesg.conf
sysctl -q -p /etc/sysctl.d/90-hil-dmesg.conf

if [[ -n "$BT_ADAPTER" ]]; then
  echo "== HIL_BT_ADAPTER=$BT_ADAPTER in /etc/environment"
  # /etc/environment, not a profile: CI runs the suite over a non-interactive
  # ssh session, which reads this file (pam_env) but no shell profile.
  touch /etc/environment
  sed -i '/^HIL_BT_ADAPTER=/d' /etc/environment
  echo "HIL_BT_ADAPTER=$BT_ADAPTER" >> /etc/environment
fi

if [[ ${#DISABLE_USB_BT[@]} -gt 0 ]]; then
  echo "== switch off USB Bluetooth controllers: ${DISABLE_USB_BT[*]}"
  # De-authorized as they're added, so btusb never binds. A second powered
  # controller keeps its own bonds with the boards and can win reconnects.
  # Undo: delete the rule and reboot.
  rules=/etc/udev/rules.d/70-hil-bt-disable.rules
  echo "# tester/bootstrap-host.sh --disable-usb-bt: USB Bluetooth controllers kept off (delete + reboot to undo)" > "$rules.tmp"
  for d in "${DISABLE_USB_BT[@]}"; do
    v=${d%%:*} p=${d##*:}
    echo "ACTION==\"add\", SUBSYSTEM==\"usb\", ATTR{idVendor}==\"${v,,}\", ATTR{idProduct}==\"${p,,}\", ATTR{authorized}=\"0\"" >> "$rules.tmp"
  done
  mv "$rules.tmp" "$rules"
  udevadm control --reload-rules
  echo "   takes effect at the next reboot (or re-plug)"
fi

echo "== udev rule for the DUT hidraw node"
# VID:PID 1D34:8010 is the HIL firmware's HID identity (hil_profile.h). The
# rule makes /dev/hidraw* group-rw so a `plugdev` user can drive Feature /
# Output reports (test_feature_report.py / test_output_report.py) without root.
rule='SUBSYSTEM=="hidraw", KERNELS=="0005:1D34:8010.*", MODE="0660", GROUP="plugdev"'
echo "$rule" > /etc/udev/rules.d/99-esp32-gamepad.rules
udevadm control --reload-rules
udevadm trigger

# Tailscale -- so a GitHub-hosted CI runner can reach this tester over the
# tailnet (.github/workflows/hil.yml). Skip with NO_TAILSCALE=1.
if [[ -z "${NO_TAILSCALE:-}" ]] && ! command -v tailscale >/dev/null 2>&1; then
  echo "== tailscale"
  curl -fsSL https://tailscale.com/install.sh | sh
  echo "   run:  sudo tailscale up --ssh   (or with --authkey ...); then note"
  echo "         its MagicDNS name for the HIL_TESTER_HOST repo secret"
fi

cat <<EOF

== host setup done for '$TARGET_USER'. Next:
  1. $TARGET_USER logs out/in (or reboot) so the group adds (and /etc/environment) take effect
  2. as $TARGET_USER, no sudo:  tester/bootstrap.sh
  3. attach the ESP32(s) on a powered hub + a BLE adapter
  4. for CI: sudo tailscale up (tag it for the ACL), add the CI ssh key to
     $TARGET_USER's ~/.ssh/authorized_keys, and set the repo secrets
     (TS_OAUTH_* + HIL_TESTER_HOST/USER/SSH_KEY) -- see .github/workflows/hil.yml
EOF
