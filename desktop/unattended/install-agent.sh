#!/usr/bin/env bash
# Install, kick or remove the launchd agent that runs desktop/unattended.py on macOS.
#
#   unattended/install-agent.sh --port /dev/cu.usbmodem11101 [--every 15] [--idle 15] [--cooldown 4]
#                               [--soak-min 30] [--soak-gap 30] [--soak-levels "7=light,21=busy,..."]
#                               [--unity-probe <UnityProbe.app>] [--markers "<pytest -m>"]
#                               [--copy-to <host:dir>] [--copy-key <ssh key>] [--host-id <name>] [--board <id>]
#                               [--no-relay]
#   unattended/install-agent.sh --kick        # start a run now (unattended.py still checks idle / cooldown)
#   unattended/install-agent.sh --kick --now  # start a run now, skipping the idle and cooldown checks once
#   unattended/install-agent.sh --status      # launchctl's view, and the last run
#   unattended/install-agent.sh --uninstall
#
# A LaunchAgent (not a LaunchDaemon): it runs in your logged-in session, which Bluetooth HID and the privacy grants
# need. It starts the venv Python directly, so grant Bluetooth, Input Monitoring and (for pair-assist --auto)
# Accessibility to that Python, not to a shell -- see docs/desktop/setup-macos.md "Host checklist".
#
# --copy-to / --copy-key / --host-id (default: $HIL_RESULTS_COPY_TO / _KEY / $HIL_RESULTS_HOST_ID) ship each run's
# results off the Mac (unattended.py, "Shipping"). They're kept in the agent's plist only, never in the repo.
# A remote --copy-to also gets a ship relay: macOS's Local Network privacy refuses the agent's Python, and all it
# starts, any connection to the LAN ("No route to host"), so a second agent (ship-relay.<id>, one per destination
# host and key, KeepAlive) runs only /usr/bin/ssh as a master connection there, and the agent's rsync goes through
# its socket (HIL_RESULTS_SSH_RELAY). --no-relay leaves it out (a destination off the LAN). A relay no agent ships
# through any more is removed.
# --soak-min / --soak-gap: between suite runs (--cooldown), an idle Mac runs soak sessions of --soak-min minutes
# (0: none), each port at most once every --soak-gap minutes after its last (unattended.py "A soak session").
# --soak-levels: how hard the soaks work the board by the hour, or one level for all day (default: soaklevels.py's).
# --board <id> gives a board its own agent (label and log suffixed with it), one per board and port; pass the same
# --board to --kick / --status / --uninstall. The agents share unattended.py's lock, so runs never overlap.
# --now leaves a one-shot marker for this agent's port that unattended.py consumes: the run happens even while the
# Mac is in use. No focus is needed (the board's input goes to whatever app is in front, as during a locked run).
set -euo pipefail

DESKTOP=$(cd "$(dirname "$0")/.." && pwd)
PY="$DESKTOP/.venv/bin/python"
LOGDIR="$HOME/Library/Logs/esp32-ble-gamepad-hil"
DOMAIN="gui/$(id -u)"

port=${HIL_PORT:-} every=15 idle=15 cooldown=4 soak_min=30 soak_gap=30 soak_levels=${HIL_SOAK_LEVELS:-} unity=${HIL_UNITY_PROBE:-} markers="" action=install
copy_to=${HIL_RESULTS_COPY_TO:-} copy_key=${HIL_RESULTS_COPY_KEY:-} host_id=${HIL_RESULTS_HOST_ID:-} board="" now=0
relay=1
while (($#)); do
  case $1 in
    --port) port=$2; shift 2 ;;
    --every) every=$2; shift 2 ;;
    --idle) idle=$2; shift 2 ;;
    --cooldown) cooldown=$2; shift 2 ;;
    --soak-min) soak_min=$2; shift 2 ;;
    --soak-gap) soak_gap=$2; shift 2 ;;
    --soak-levels) soak_levels=$2; shift 2 ;;
    --unity-probe) unity=$2; shift 2 ;;
    --markers) markers=$2; shift 2 ;;
    --copy-to) copy_to=$2; shift 2 ;;
    --copy-key) copy_key=$2; shift 2 ;;
    --host-id) host_id=$2; shift 2 ;;
    --board) board=$2; shift 2 ;;
    --no-relay) relay=0; shift ;;
    --kick) action=kick; shift ;;
    --now) now=1; shift ;;
    --status) action=status; shift ;;
    --uninstall) action=uninstall; shift ;;
    -h | --help) sed -n '2,31p' "$0"; exit 0 ;;
    *) echo "install-agent: unknown arg $1" >&2; exit 2 ;;
  esac
done
[[ -z $board || $board =~ ^[A-Za-z0-9_-]+$ ]] || { echo "install-agent: --board wants letters, digits, - or _" >&2; exit 2; }
[[ $board != ship-relay ]] || { echo "install-agent: --board ship-relay is the relay's own name" >&2; exit 2; }
LABEL=local.esp32-ble-gamepad-hil.desktop${board:+.$board}
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG="$LOGDIR/agent${board:+-$board}.log"
# Checked before the plist is rewritten: a bad value must not leave it half-written.
[[ $every =~ ^[1-9][0-9]*$ ]] || { echo "install-agent: --every wants whole minutes, got '$every'" >&2; exit 2; }
for v in "$soak_min" "$soak_gap"; do
  [[ $v =~ ^[0-9]+$ ]] || { echo "install-agent: --soak-min / --soak-gap want whole minutes, got '$v'" >&2; exit 2; }
done

AGENTS="$HOME/Library/LaunchAgents"
RELAY_PREFIX=local.esp32-ble-gamepad-hil.desktop.ship-relay
# bootout can return before launchd has let go of the job, and a bootstrap then fails with "5: Input/output error"
# (seen once installing a second board; not reproduced). unload waits for the job to go; load retries once.
unload() {
  local i
  launchctl bootout "$DOMAIN/$1" 2>/dev/null || true
  for ((i = 0; i < 50; i++)); do
    launchctl print "$DOMAIN/$1" >/dev/null 2>&1 || return 0
    sleep 0.2
  done
  echo "install-agent: $1 still loaded 10s after bootout" >&2
  return 1
}
load() {
  unload "$1" || return 1
  launchctl bootstrap "$DOMAIN" "$2" 2>/dev/null && return 0
  sleep 2
  unload "$1" || return 1
  launchctl bootstrap "$DOMAIN" "$2"
}

# A relay's socket is its ProgramArguments[3] (/bin/sh -c <script> <socket> ...): unload every relay no board
# agent's HIL_RESULTS_SSH_RELAY names.
gc_relays() {
  local used="" f r
  for f in "$AGENTS"/local.esp32-ble-gamepad-hil.desktop*.plist; do
    [[ -e $f && $(basename "$f") != "$RELAY_PREFIX".* ]] || continue
    used+=$(/usr/libexec/PlistBuddy -c "Print :EnvironmentVariables:HIL_RESULTS_SSH_RELAY" "$f" 2>/dev/null || true)$'\n'
  done
  for f in "$AGENTS/$RELAY_PREFIX".*.plist; do
    [[ -e $f ]] || continue
    r=$(/usr/libexec/PlistBuddy -c "Print :ProgramArguments:3" "$f" 2>/dev/null || true)
    [[ -n $r ]] && grep -qxF -- "$r" <<<"$used" && continue
    # A job launchd still runs keeps its plist and socket, so the next install's gc can try again.
    unload "$(basename "$f" .plist)" || continue
    rm -f "$f"
    [[ -z $r ]] || rm -f "$r"
    echo "install-agent: removed $(basename "$f" .plist) (no agent ships through it)"
  done
}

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
    sock=$(/usr/libexec/PlistBuddy -c "Print :EnvironmentVariables:HIL_RESULTS_SSH_RELAY" "$PLIST" 2>/dev/null || true)
    if [[ -n $sock ]]; then
      if [[ -S $sock ]]; then echo "ship relay: up ($sock)"; else echo "ship relay: down (no $sock; see $LOGDIR/ship-relay-*.log)"; fi
    fi
    # runs.jsonl holds every board's runs: show this agent's port's last one.
    agent_port=$(/usr/libexec/PlistBuddy -c "Print :EnvironmentVariables:HIL_PORT" "$PLIST" 2>/dev/null || true)
    { [[ -n $agent_port ]] && grep -F "\"port\": \"$agent_port\"" "$DESKTOP/results/unattended/runs.jsonl" 2>/dev/null | tail -n 1; } ||
      echo "no runs yet${agent_port:+ on $agent_port}"
    exit 0 ;;
  uninstall)
    unload "$LABEL" || exit 1
    rm -f "$PLIST"
    echo "install-agent: removed $LABEL"
    gc_relays
    exit 0 ;;
esac

[[ $(uname -s) == Darwin ]] || { echo "install-agent: macOS only" >&2; exit 2; }
[[ -x $PY ]] || { echo "install-agent: no $PY (make the desktop venv first)" >&2; exit 2; }
# Also before the plist: with a bad schedule every soak would refuse to start, and only the agent's log would say so.
if [[ -n $soak_levels ]]; then
  (cd "$DESKTOP" && "$PY" - "$soak_levels") <<'EOF' || exit 2
import sys

sys.path.insert(0, "../host")
from hil import soaklevels

try:
    soaklevels.parse(sys.argv[1])
except ValueError as e:
    sys.exit(f"install-agent: --soak-levels: {e}")
EOF
fi
[[ -n $port ]] || { echo "install-agent: --port (or HIL_PORT) is required" >&2; exit 2; }
[[ -z $unity || -e $unity ]] || { echo "install-agent: no Unity probe at $unity" >&2; exit 2; }
mkdir -p "$LOGDIR" "$(dirname "$PLIST")"

xml() { sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g' <<<"$1"; }
env_entry() { [[ -n $2 ]] && printf '    <key>%s</key><string>%s</string>\n' "$1" "$(xml "$2")"; return 0; }

# The ship relay, for a remote --copy-to (as rsync reads it: host:dir or user@host:dir, no "/" before the colon).
relay_host="" sock=""
if ((relay)) && [[ $copy_to == *:* ]]; then
  relay_host=${copy_to%%:*}
  [[ $relay_host != */* ]] || relay_host=""
fi
if [[ -n $relay_host ]]; then
  relay_key=${copy_key/#\~/$HOME}
  # One relay per host and key: the master signs in with the key, and a key pinned to rrsync picks the directory, so
  # two agents shipping to one host with different keys must not share a master.
  rid=$(printf '%s\n%s' "$relay_host" "$relay_key" | shasum | cut -c1-8)
  RELAY_LABEL=$RELAY_PREFIX.$rid
  RELAY_PLIST="$AGENTS/$RELAY_LABEL.plist"
  RELAY_LOG="$LOGDIR/ship-relay-$rid.log"
  sock="$HOME/Library/Caches/esp32-ble-gamepad-hil/ship-relay-$rid.sock"
  ((${#sock} < 100)) || { echo "install-agent: relay socket path too long for a unix socket: $sock" >&2; exit 2; }
  mkdir -p "$(dirname "$sock")" "$LOGDIR" "$AGENTS"
  # /bin/sh clears a socket a killed master left (ssh -M won't listen on one), then becomes ssh: only Apple's own
  # binaries in this job, which Local Network privacy lets through. ControlPersist=no keeps the master in the
  # foreground (a ~/.ssh/config ControlPersist would fork it, and launchd would start another).
  # shellcheck disable=SC2016 # expanded by the relay's own sh
  relay_script='rm -f "$0"; exec /usr/bin/ssh -N -M -S "$0" -o ControlPersist=no -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=30 -o ServerAliveCountMax=3 "$@"'
  relay_args=("$sock")
  [[ -z $relay_key ]] || relay_args+=(-i "$relay_key")
  relay_args+=("$relay_host")
  {
    cat <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$RELAY_LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/sh</string>
    <string>-c</string>
    <string>$(xml "$relay_script")</string>
EOF
    for a in "${relay_args[@]}"; do printf '    <string>%s</string>\n' "$(xml "$a")"; done
    cat <<EOF
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>60</integer>
  <key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>$(xml "$RELAY_LOG")</string>
  <key>StandardErrorPath</key><string>$(xml "$RELAY_LOG")</string>
</dict>
</plist>
EOF
  } >"$RELAY_PLIST.new"
  plutil -lint "$RELAY_PLIST.new" >/dev/null
  # Agents for other boards ship through this relay too: leave a running one alone when nothing changed.
  if cmp -s "$RELAY_PLIST.new" "$RELAY_PLIST" && launchctl print "$DOMAIN/$RELAY_LABEL" >/dev/null 2>&1; then
    rm -f "$RELAY_PLIST.new"
  else
    mv -f "$RELAY_PLIST.new" "$RELAY_PLIST"
    load "$RELAY_LABEL" "$RELAY_PLIST"
  fi
fi

# Interactive, not Background: macOS stretches a Background job's sleeps by ~100 ms (8 ms took 107 ms), and a soak
# sleeps after every input, so peak sent a quarter of its inputs. unattended.py waits for an idle Mac by itself.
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
  <key>ProcessType</key><string>Interactive</string>
  <key>StandardOutPath</key><string>$(xml "$LOG")</string>
  <key>StandardErrorPath</key><string>$(xml "$LOG")</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
$(env_entry HIL_PORT "$port")
$(env_entry HIL_UNATTENDED_IDLE_MIN "$idle")
$(env_entry HIL_UNATTENDED_COOLDOWN_H "$cooldown")
$(env_entry HIL_UNATTENDED_SOAK_MIN "$soak_min")
$(env_entry HIL_UNATTENDED_SOAK_GAP_MIN "$soak_gap")
$(env_entry HIL_SOAK_LEVELS "$soak_levels")
$(env_entry HIL_UNITY_PROBE "$unity")
$(env_entry HIL_UNATTENDED_MARKERS "$markers")
$(env_entry HIL_RESULTS_COPY_TO "$copy_to")
$(env_entry HIL_RESULTS_COPY_KEY "$copy_key")
$(env_entry HIL_RESULTS_HOST_ID "$host_id")
$(env_entry HIL_RESULTS_SSH_RELAY "$sock")
  </dict>
</dict>
</plist>
EOF
plutil -lint "$PLIST" >/dev/null

load "$LABEL" "$PLIST"
gc_relays
echo "install-agent: loaded $LABEL: every $every min, runs after $idle min idle, at most every $cooldown h"
echo "  port $port${unity:+, Unity probe $unity}${markers:+, -m \"$markers\"}"
echo "  results ship to: ${copy_to:-nowhere (local only)}${copy_to:+/${host_id:-<short host name>}}"
[[ -z $sock ]] || echo "  through ship relay $RELAY_LABEL (log $RELAY_LOG)"
echo "  log $LOG; results $DESKTOP/results/unattended/"
