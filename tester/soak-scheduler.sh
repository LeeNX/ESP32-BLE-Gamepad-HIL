#!/usr/bin/env bash
# soak-scheduler.sh -- start an idle soak when the rig has been idle long enough (docs/TODO.md "Scheduling and
# rotation"). Run every few minutes by hil-idle-soak.timer (tester/bootstrap-soak-timer.sh) as the rig's test user,
# from a checkout of its own (CI resets the main checkout to whatever commit it tests).
#
#   tester/soak-scheduler.sh [--dry-run]    # --dry-run: say what it would do, start nothing
#
# Settings, from the environment (the timer reads /etc/default/hil-idle-soak):
#   SOAK_ENABLED=1                          0: start nothing
#   SOAK_BOARDS="esp32dev esp32c3 esp32s3"  rotated: each session soaks the board after the last one's
#   SOAK_PROFILE=maxfeat                    the bundle flashed at the start of a session (left alone when the board
#                                           already runs it)
#   SOAK_BUNDLES=~/hil-bundles              where CI leaves its bundles (<board>-<profile>-<hash>/)
#   SOAK_RUN_MIN=60  SOAK_RUNS=1            one session: RUNS runs of RUN_MIN minutes
#   SOAK_LEVELS="7=light,18=medium,23=peak,3=busy"   how hard this rig's own sessions work the board, from which hour,
#                                           local time; or one level all day, "light" being the old pace
#                                           (host/hil/soaklevels.py). A remote host's sessions don't use it
#   SOAK_LIGHT_EVERY=4                      every 4th of a board's sessions here is light, as a baseline (0: never)
#   SOAK_COOLDOWN_MIN=5                     minutes the rig must have been idle since its last run that wasn't a
#                                           soak (CI, a local test)
#   SOAK_UPDATE=1                           before starting, reset this checkout to origin/$SOAK_BRANCH (main)
#   SOAK_CONFIG=                            hil_config.local.toml to link into this checkout if it has none (the
#                                           CI checkout's: ~/ESP32-BLE-Gamepad-HIL/hil_config.local.toml)
#   SOAK_ROOT=                              where sessions go (idle-soak.sh --root; blank: its default, /tmp, which a
#                                           reboot empties). A host with an SSD can keep them, e.g. ~/soak-sessions
#   SOAK_HOSTS=local                        the BLE hosts that take turns: "local" is this rig's own adapter; any
#                                           other is a remote host's ssh destination (e.g. hil-arm64, CI's Pi), whose
#                                           sessions tester/remote-soak.sh runs over RFC2217. Each board is soaked by
#                                           each host in turn: (esp32dev, local), (esp32dev, hil-arm64), (esp32c3,...)
#   SOAK_RUNNER=tester/idle-soak.sh         what runs a local session (a test stand-in)
#   SOAK_REMOTE_RUNNER=tester/remote-soak.sh   what runs a remote host's session (a test stand-in)
#   SOAK_DESKTOP_RESULTS=/srv/hil-results  where desktop hosts ship their results (desktop/unattended.py): the soak
#                                           sessions among them are filed into the soak records on every start,
#                                           busy rig or not (soak.py import), so the report counts those hosts too.
#                                           Blank, or a directory that isn't there: none
#
# Exits 0 when it starts nothing (disabled, busy, someone waiting, cooling down): the usual case. Otherwise it
# becomes tester/idle-soak.sh (or tester/remote-soak.sh), and exits with its code (75: the rig was taken first).
set -uo pipefail
cd "$(dirname "$0")/.." || exit 2
REPO=$(pwd)

dry=0
[ "${1:-}" = "--dry-run" ] && dry=1

: "${SOAK_ENABLED:=1}" "${SOAK_BOARDS:=esp32dev esp32c3 esp32s3}" "${SOAK_PROFILE:=maxfeat}"
: "${SOAK_BUNDLES:=$HOME/hil-bundles}" "${SOAK_RUN_MIN:=60}" "${SOAK_RUNS:=1}" "${SOAK_COOLDOWN_MIN:=5}"
: "${SOAK_UPDATE:=1}" "${SOAK_BRANCH:=main}" "${SOAK_CONFIG:=}" "${SOAK_RUNNER:=$REPO/tester/idle-soak.sh}"
: "${SOAK_ROOT:=}" "${SOAK_HOSTS:=local}" "${SOAK_REMOTE_RUNNER:=$REPO/tester/remote-soak.sh}"
: "${SOAK_DESKTOP_RESULTS=/srv/hil-results}" "${SOAK_LEVELS:=7=light,18=medium,23=peak,3=busy}" "${SOAK_LIGHT_EVERY:=4}"
SOAK_ROOT=${SOAK_ROOT/#\~/$HOME}
root_args=()
[ -n "$SOAK_ROOT" ] && root_args=(--root "$SOAK_ROOT")
SOAK_BUNDLES=${SOAK_BUNDLES/#\~/$HOME}
CACHE=${XDG_CACHE_HOME:-$HOME/.cache}/esp32-hil
ROTATION=$CACHE/soak-last-board

say() { echo "soak-scheduler: $*"; }

[ "$SOAK_ENABLED" = 1 ] || { say "disabled (SOAK_ENABLED=$SOAK_ENABLED)"; exit 0; }

# The desktop hosts' soak sessions, as they arrive: filed here, then the report written again (as idle-soak.sh does
# after a session of its own). Needs no rig, so it runs whether a session starts or not. Best effort.
if [ -n "$SOAK_DESKTOP_RESULTS" ] && [ -d "$SOAK_DESKTOP_RESULTS" ] && [ "$dry" = 0 ]; then
  sroot=${SOAK_ROOT:-${HIL_SOAK_ROOT:-/tmp/esp32-hil-soak}}
  # A session that can't be filed fails the import (exit 1, its error on stderr) but not the others: what was filed
  # is still printed, and the report still written for it.
  got='' rc=0
  if mkdir -p "$sroot"; then
    got=$(python3 host/hil/soak.py import "$SOAK_DESKTOP_RESULTS" "$sroot") || rc=$?
  else
    rc=1
  fi
  [ "$rc" = 0 ] || say "filing desktop soak sessions from $SOAK_DESKTOP_RESULTS: not all filed (exit $rc)"
  [ -n "$got" ] && say "filed desktop soak sessions: ${got//$'\n'/, }"
  # The report, whenever a day's records are newer than it: just filed, or filed by an earlier start whose report
  # write failed (or was cut short), which this one then makes up for.
  if [ -f "$sroot/report.md" ]; then
    stale=$(find "$sroot" -path "$sroot/[0-9][0-9][0-9][0-9]/*" -name '*.jsonl' -newer "$sroot/report.md" \
      -print -quit 2>/dev/null)
  else
    stale=$(find "$sroot" -path "$sroot/[0-9][0-9][0-9][0-9]/*" -name '*.jsonl' -print -quit 2>/dev/null)
  fi
  if [ -n "$got" ] || [ -n "$stale" ]; then
    if tmp=$(mktemp "$sroot/report.md.XXXXXX") && python3 host/hil/soak.py report "$sroot" >"$tmp"; then
      chmod a+r "$tmp" && mv -f "$tmp" "$sroot/report.md"
    else
      [ -n "${tmp:-}" ] && rm -f "$tmp"
    fi
  fi
fi

# Busy, someone waiting, or cooling down after CI: nothing to do this time.
why=$(python3 host/hil/soak.py should-start --cooldown-min "$SOAK_COOLDOWN_MIN") || { say "not starting: $why"; exit 0; }

# The next lane (board, host) in the rotation whose board has a bundle to soak. The rotation file holds the last
# one: "<board>" for this rig's own adapter (as it always has), "<board> <host>" for a remote host.
read -r -a boards <<<"$SOAK_BOARDS"
[ ${#boards[@]} -gt 0 ] || { say "SOAK_BOARDS is empty"; exit 2; }
read -r -a hosts <<<"$SOAK_HOSTS"
[ ${#hosts[@]} -gt 0 ] || hosts=(local)
lanes=()
for b in "${boards[@]}"; do
  for h in "${hosts[@]}"; do lanes+=("$b $h"); done
done
read -r last_b last_h < "$ROTATION" 2>/dev/null || true
last="${last_b:-} ${last_h:-local}"
start=0
for i in "${!lanes[@]}"; do
  [ "${lanes[$i]}" = "$last" ] && start=$(((i + 1) % ${#lanes[@]}))
done
board='' bundle='' host=''
for ((k = 0; k < ${#lanes[@]}; k++)); do
  read -r b h <<<"${lanes[$(((start + k) % ${#lanes[@]}))]}"
  # Newest complete one: CI leaves one per board and profile, but a hand-copied or half-written one may sit beside it.
  # shellcheck disable=SC2012  # bundle dir names are <board>-<profile>-<hash>: plain words
  while read -r cand; do
    if [ -n "$cand" ] && [ -f "$cand/manifest.json" ]; then
      bundle=${cand%/}
      break
    fi
  done < <(ls -1dt "$SOAK_BUNDLES/$b-$SOAK_PROFILE-"*/ 2>/dev/null)
  if [ -n "$bundle" ]; then
    board=$b host=$h
    break
  fi
  say "no $SOAK_PROFILE bundle for $b in $SOAK_BUNDLES; skipping it"
done
[ -n "$board" ] || { say "no board has a $SOAK_PROFILE bundle in $SOAK_BUNDLES"; exit 0; }

# How hard to work it, on this rig's own adapter. `ran` counts the board's sessions that got the rig.
from='' level='' ran=0
if [ "$host" = local ]; then
  read -r ran 2>/dev/null < "$CACHE/soak-sessions-$board" || true
  [[ $ran =~ ^[0-9]+$ ]] || ran=0
  level=$(python3 host/hil/soaklevels.py pick "$SOAK_LEVELS" "$((10#$ran))" "$SOAK_LIGHT_EVERY") ||
    { say "SOAK_LEVELS / SOAK_LIGHT_EVERY: see above"; exit 2; }
else
  from=" from $host"
fi
say "starting: $board$from, $SOAK_RUNS x $SOAK_RUN_MIN min${level:+, level $level}, bundle $(basename "$bundle") ($why)"
if [ "$dry" = 1 ]; then
  say "dry run: not starting"
  exit 0
fi

if [ "$SOAK_UPDATE" = 1 ]; then
  # This checkout is the soak's own: anything local in it goes. A failed fetch soaks the code already here.
  if git fetch -q origin "$SOAK_BRANCH" && git reset -q --hard FETCH_HEAD; then
    say "checkout at $(git rev-parse --short HEAD) (origin/$SOAK_BRANCH)"
  else
    say "couldn't update the checkout; soaking $(git rev-parse --short HEAD) as it is"
  fi
fi
# The update took time: check again, so a run that came and went meanwhile still gets its cooldown.
why=$(python3 host/hil/soak.py should-start --cooldown-min "$SOAK_COOLDOWN_MIN") || { say "not starting: $why"; exit 0; }
if [ -n "$SOAK_CONFIG" ] && [ ! -e hil_config.local.toml ]; then
  ln -s "$SOAK_CONFIG" hil_config.local.toml || { say "can't link $SOAK_CONFIG"; exit 2; }
fi

if [ "$host" = local ]; then
  runner=("$SOAK_RUNNER" --level "$level")
  mkdir -p "$CACHE" && echo "$board" >"$ROTATION"
  # Counted by idle-soak.sh once it has the rig: a start the rig refused must not use up a light session.
  export HIL_SOAK_COUNT_FILE="$CACHE/soak-sessions-$board"
else
  runner=("$SOAK_REMOTE_RUNNER" --host "$host")
  mkdir -p "$CACHE" && echo "$board $host" >"$ROTATION"
fi
HIL_RUN_WHO="idle-soak timer@$(hostname -s)"
# Under systemd stdout is the journal, not a terminal: unbuffered, each cycle's line lands when it happens, not all
# at the end of the session.
export HIL_RUN_WHO PYTHONUNBUFFERED=1
# The unit has no start timeout (sessions are as long as the settings say): a session that hangs is stopped here, 30 min
# past its planned length.
limit_min=$((SOAK_RUNS * SOAK_RUN_MIN + 30))
exec timeout --kill-after=2m "${limit_min}m" "${runner[@]}" --board "$board" --bundle "$bundle" --profile "$SOAK_PROFILE" \
  --runs "$SOAK_RUNS" --run-min "$SOAK_RUN_MIN" "${root_args[@]}"
