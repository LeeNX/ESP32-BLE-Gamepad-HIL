#!/usr/bin/env bash
# TESTER role, PRIVILEGED: install a systemd timer that starts idle soaks on this rig when it has been idle long
# enough (tester/soak-scheduler.sh, docs/TODO.md "Idle soak"). Run once by a host admin; idempotent.
#
#   sudo tester/bootstrap-soak-timer.sh --user USER [--checkout DIR] [--config FILE]
#   sudo tester/bootstrap-soak-timer.sh --remove
#
#   --user USER      the rig's test user (the one CI's rig session logs in as): the soak runs as it, so it shares
#                    its rig lock, cache, venv (~/.venvs/hil) and BlueZ bonds
#   --checkout DIR   the soak's own checkout (default ~USER/hil-soak), cloned from this checkout's origin if missing.
#                    Not CI's: CI resets that one to whatever commit it tests
#   --config FILE    hil_config.local.toml to link into it (default ~USER/ESP32-BLE-Gamepad-HIL/hil_config.local.toml)
#
# What it installs:
#   /etc/default/hil-idle-soak                 settings (SOAK_*: boards, run length, cooldown...); kept when it exists.
#                                              Edit it and the next check applies it
#   /etc/systemd/system/hil-idle-soak.service  one check (and maybe one soak session), as USER
#   /etc/systemd/system/hil-idle-soak.timer    a check every 5 minutes; a session in progress is never doubled
#
# Watch it: journalctl -u hil-idle-soak -f      Stop soaks for now: SOAK_ENABLED=0 in /etc/default/hil-idle-soak
# A running session gives the rig up to any run that waits for it (tester/rig-lock.sh, CI's rig session).
set -euo pipefail

user='' checkout='' config=''
[[ $EUID -eq 0 ]] || { echo "run as root (sudo)" >&2; exit 1; }
case "${1:-}" in
  --remove)
    systemctl disable --now hil-idle-soak.timer 2>/dev/null || true
    rm -f /etc/systemd/system/hil-idle-soak.{service,timer}
    systemctl daemon-reload
    echo "removed (kept /etc/default/hil-idle-soak and the soak checkout)"
    exit 0 ;;
esac
while [ $# -gt 0 ]; do
  case $1 in
    --user) user=$2; shift 2 ;;
    --checkout) checkout=$2; shift 2 ;;
    --config) config=$2; shift 2 ;;
    *) sed -n '2,22p' "$0"; exit 2 ;;
  esac
done
[ -n "$user" ] || { echo "--user is required (the rig's test user)" >&2; exit 2; }
home=$(getent passwd "$user" | cut -d: -f6)
[ -n "$home" ] || { echo "no such user: $user" >&2; exit 2; }
checkout=${checkout:-$home/hil-soak}
config=${config:-$home/ESP32-BLE-Gamepad-HIL/hil_config.local.toml}

echo "== soak checkout: $checkout"
if [ ! -d "$checkout/.git" ]; then
  # As the owner of the checkout this runs from: root's git refuses another user's repository (safe.directory).
  src=$(cd "$(dirname "$0")/.." && pwd)
  origin=$(sudo -u "$(stat -c %U "$src")" git -C "$src" remote get-url origin)
  sudo -u "$user" git clone -q "$origin" "$checkout"
fi
sudo -u "$user" git -C "$checkout" log --oneline -1
[ -f "$config" ] || echo "NOTE: no $config yet: the soak checkout gets it linked once it exists" >&2

echo "== /etc/default/hil-idle-soak"
if [ ! -f /etc/default/hil-idle-soak ]; then
  cat >/etc/default/hil-idle-soak <<EOF
# hil-idle-soak settings (tester/bootstrap-soak-timer.sh, tester/soak-scheduler.sh). The next check applies them.
# systemd reads this file: comments only on lines of their own.
# 0 = start no new soaks
SOAK_ENABLED=1
# rotated: one board per session
SOAK_BOARDS="esp32dev esp32c3 esp32s3"
# BLE hosts taking turns on each board: local = this rig's adapter; a remote host's ssh destination (hil-arm64, CI's
# Pi) is soaked over RFC2217 by tester/remote-soak.sh
SOAK_HOSTS=local
# the bundle flashed at a session's start (left alone when the board already runs it)
SOAK_PROFILE=maxfeat
# one session: SOAK_RUNS runs of SOAK_RUN_MIN minutes
SOAK_RUN_MIN=60
SOAK_RUNS=1
# how hard this rig's own sessions work the board, from which hour (light, medium, busy, peak), or one level all day
SOAK_LEVELS="7=light,18=medium,23=peak,3=busy"
# idle minutes after the rig's last CI or local run before a soak starts
SOAK_COOLDOWN_MIN=5
# reset the soak checkout to origin/main before each session
SOAK_UPDATE=1
# where sessions go; blank = /tmp (emptied on reboot). On an SSD host, e.g. $home/soak-sessions; not on an SD card
SOAK_ROOT=
SOAK_CONFIG=$config
EOF
fi
grep -E '^SOAK_' /etc/default/hil-idle-soak || echo "(no SOAK_ settings: the scheduler's defaults apply)"

echo "== hil-idle-soak.service / .timer"
cat >/etc/systemd/system/hil-idle-soak.service <<EOF
[Unit]
Description=HIL idle soak: start one if the rig has been idle long enough (tester/soak-scheduler.sh)
Wants=network-online.target
After=network-online.target bluetooth.target

[Service]
Type=oneshot
User=$user
EnvironmentFile=-/etc/default/hil-idle-soak
WorkingDirectory=$checkout
ExecStart="$checkout/tester/soak-scheduler.sh"
# A session is as long as /etc/default/hil-idle-soak says: the scheduler bounds it (SOAK_RUNS x SOAK_RUN_MIN + 30 min).
TimeoutStartSec=infinity
SyslogIdentifier=hil-idle-soak
EOF
cat >/etc/systemd/system/hil-idle-soak.timer <<'EOF'
[Unit]
Description=HIL idle soak: check every 5 minutes

[Timer]
OnBootSec=10min
OnCalendar=*:0/5
AccuracySec=30s

[Install]
WantedBy=timers.target
EOF
systemctl daemon-reload
systemctl enable --now hil-idle-soak.timer
systemctl list-timers hil-idle-soak.timer --no-pager
echo "== the first check runs within 5 minutes; to run one now (it starts a soak if the rig is idle):"
echo "   sudo systemctl start --no-block hil-idle-soak; journalctl -u hil-idle-soak -f"
