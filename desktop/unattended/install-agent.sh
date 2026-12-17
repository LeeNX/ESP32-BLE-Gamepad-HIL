#!/usr/bin/env bash
# Install, kick or remove the launchd agent that runs desktop/unattended.py on macOS.
#
#   unattended/install-agent.sh --port /dev/cu.usbmodem11101 [--every 15] [--idle 15] [--cooldown 4]
#                               [--unity-probe <UnityProbe.app>] [--markers "<pytest -m>"]
#                               [--copy-to <host:dir>] [--copy-key <ssh key>] [--host-id <name>] [--board <id>]
#   unattended/install-agent.sh --kick        # start a run now (unattended.py still checks idle / cooldown)
#   unattended/install-agent.sh --kick --now  # start a run now, skipping the idle and cooldown checks once
#   unattended/install-agent.sh --status      # launchctl's view, and the last run
#   unattended/install-agent.sh --uninstall
#
# A LaunchAgent (not a LaunchDaemon): it runs in your logged-in session, which Bluetooth HID and the privacy grants
# need. It starts the venv Python directly, so grant Bluetooth, Input Monitoring and (for pair-assist --auto)
# Accessibility to that Python, not to a shell -- see desktop/README.md "Unattended macOS runs".
#
# --copy-to / --copy-key / --host-id (default: $HIL_RESULTS_COPY_TO / _KEY / $HIL_RESULTS_HOST_ID) ship each run's
# results off the Mac (unattended.py, "Shipping"). They're kept in the agent's plist only, never in the repo.
# --board <id> gives a board its own agent (label and log suffixed with it), one per board and port; pass the same
# --board to --kick / --status / --uninstall. The agents share unattended.py's lock, so runs never overlap.
# --now leaves a one-shot marker for this agent's port that unattended.py consumes: the run happens even while the
# Mac is in use. No focus is needed (the board's input goes to whatever app is in front, as during a locked run).
set -euo pipefail

DESKTOP=$(cd "$(dirname "$0")/.." && pwd)
PY="$DESKTOP/.venv/bin/python"
LOGDIR="$HOME/Library/Logs/esp32-ble-gamepad-hil"
DOMAIN="gui/$(id -u)"

port=${HIL_PORT:-} every=15 idle=15 cooldown=4 unity=${HIL_UNITY_PROBE:-} markers="" action=install
copy_to=${HIL_RESULTS_COPY_TO:-} copy_key=${HIL_RESULTS_COPY_KEY:-} host_id=${HIL_RESULTS_HOST_ID:-} board="" now=0
while (($#)); do
  case $1 in
    --port) port=$2; shift 2 ;;
    --every) every=$2; shift 2 ;;
    --idle) idle=$2; shift 2 ;;
    --cooldown) cooldown=$2; shift 2 ;;
    --unity-probe) unity=$2; shift 2 ;;
    --markers) markers=$2; shift 2 ;;
    --copy-to) copy_to=$2; shift 2 ;;
    --copy-key) copy_key=$2; shift 2 ;;
    --host-id) host_id=$2; shift 2 ;;
    --board) board=$2; shift 2 ;;
    --kick) action=kick; shift ;;
    --now) now=1; shift ;;
    --status) action=status; shift ;;
    --uninstall) action=uninstall; shift ;;
    -h | --help) sed -n '2,21p' "$0"; exit 0 ;;
    *) echo "install-agent: unknown arg $1" >&2; exit 2 ;;
  esac
done
[[ -z $board || $board =~ ^[A-Za-z0-9_-]+$ ]] || { echo "install-agent: --board wants letters, digits, - or _" >&2; exit 2; }
LABEL=local.esp32-ble-gamepad-hil.desktop${board:+.$board}
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG="$LOGDIR/agent${board:+-$board}.log"
# Checked before the plist is rewritten: a bad value must not leave it half-written.
[[ $every =~ ^[1-9][0-9]*$ ]] || { echo "install-agent: --every wants whole minutes, got '$every'" >&2; exit 2; }

case $action in
  kick)
    if ((now)); then
      agent_port=$(/usr/libexec/PlistBuddy -c "Print :EnvironmentVariables:HIL_PORT" "$PLIST" 2>/dev/null || true)
      [[ -n $agent_port ]] || { echo "install-agent: no HIL_PORT in $PLIST (installed?)" >&2; exit 2; }
      mkdir -p "$DESKTOP/results/unattended"
      : >"$DESKTOP/results/unattended/.force-${agent_port##*/}"
    fi
    launchctl kickstart "$DOMAIN/$LABEL"
    echo "install-agent: started $LABEL; log: $LOG"
    exit 0 ;;
  status)
    launchctl print "$DOMAIN/$LABEL" 2>/dev/null | grep -E '^\s*(state|runs|last exit code|run interval) =' || echo "not loaded"
    # runs.jsonl holds every board's runs: show this agent's port's last one.
    agent_port=$(/usr/libexec/PlistBuddy -c "Print :EnvironmentVariables:HIL_PORT" "$PLIST" 2>/dev/null || true)
    { [[ -n $agent_port ]] && grep -F "\"port\": \"$agent_port\"" "$DESKTOP/results/unattended/runs.jsonl" 2>/dev/null | tail -n 1; } ||
      echo "no runs yet${agent_port:+ on $agent_port}"
    exit 0 ;;
  uninstall)
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    rm -f "$PLIST"
    echo "install-agent: removed $LABEL"
    exit 0 ;;
esac

[[ $(uname -s) == Darwin ]] || { echo "install-agent: macOS only" >&2; exit 2; }
[[ -x $PY ]] || { echo "install-agent: no $PY (make the desktop venv first)" >&2; exit 2; }
[[ -n $port ]] || { echo "install-agent: --port (or HIL_PORT) is required" >&2; exit 2; }
[[ -z $unity || -e $unity ]] || { echo "install-agent: no Unity probe at $unity" >&2; exit 2; }
mkdir -p "$LOGDIR" "$(dirname "$PLIST")"

xml() { sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g' <<<"$1"; }
env_entry() { [[ -n $2 ]] && printf '    <key>%s</key><string>%s</string>\n' "$1" "$(xml "$2")"; return 0; }

cat >"$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$(xml "$PY")</string>
    <string>$(xml "$DESKTOP/unattended.py")</string>
  </array>
  <key>WorkingDirectory</key><string>$(xml "$DESKTOP")</string>
  <key>StartInterval</key><integer>$((every * 60))</integer>
  <key>RunAtLoad</key><false/>
  <key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>$(xml "$LOG")</string>
  <key>StandardErrorPath</key><string>$(xml "$LOG")</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
$(env_entry HIL_PORT "$port")
$(env_entry HIL_UNATTENDED_IDLE_MIN "$idle")
$(env_entry HIL_UNATTENDED_COOLDOWN_H "$cooldown")
$(env_entry HIL_UNITY_PROBE "$unity")
$(env_entry HIL_UNATTENDED_MARKERS "$markers")
$(env_entry HIL_RESULTS_COPY_TO "$copy_to")
$(env_entry HIL_RESULTS_COPY_KEY "$copy_key")
$(env_entry HIL_RESULTS_HOST_ID "$host_id")
  </dict>
</dict>
</plist>
EOF
plutil -lint "$PLIST" >/dev/null

launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
launchctl bootstrap "$DOMAIN" "$PLIST"
echo "install-agent: loaded $LABEL: every $every min, runs after $idle min idle, at most every $cooldown h"
echo "  port $port${unity:+, Unity probe $unity}${markers:+, -m \"$markers\"}"
echo "  results ship to: ${copy_to:-nowhere (local only)}${copy_to:+/${host_id:-<short host name>}}"
echo "  log $LOG; results $DESKTOP/results/unattended/"
