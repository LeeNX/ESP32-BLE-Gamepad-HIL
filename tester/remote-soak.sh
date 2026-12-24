#!/usr/bin/env bash
# remote-soak.sh -- RIG role: an idle soak of one rig board from a remote BLE host (the arm64 Pi), the way CI's arm64
# target tests the boards from it (tester/ci-arm64.sh, docs/remote-ble-host.md). tester/soak-scheduler.sh runs it in
# turn with tester/idle-soak.sh, for the hosts in SOAK_HOSTS: the rig lock is one for all the boards, so the two
# take turns, never run side by side.
#
#   tester/remote-soak.sh --board BOARD [--host HOST] [options as tester/idle-soak.sh: --bundle --profile --runs
#                         --run-min --root]
#
#   --host H          the remote host: an ssh destination in this user's ~/.ssh/config (default $HIL_ARM64_HOST, else
#                     hil-arm64: CI's arm64 host and key)
#   --remote-dir D    the soak's own checkout there, relative to its home (default hil-soak; cloned from the CI
#                     checkout's origin if missing). Not CI's (~/ESP32-BLE-Gamepad-HIL): CI resets that one
#   --remote-config F hil_config.local.toml to link into it (default ESP32-BLE-Gamepad-HIL/hil_config.local.toml, CI's:
#                     it maps each board to the forwarded port, rfc2217://localhost:4001...)
#   --remote-root D   where the session runs there, an absolute path (default /tmp/esp32-hil-soak-remote: RAM, so the
#                     Pi's SD card isn't written; the checkout's results/ is linked into it too). Collected here
#                     as each session ends
#   HIL_SOAK_YIELD_WAIT_S  after a yield request, how long the remote soak has to stop before it's stopped (180)
#   HIL_SOAK_STOP_HOLD_S   how long the rig is held while the remote host can't confirm its soak stopped (600)
#   --root DIR        this rig's soak root, which the session is filed into (as tester/idle-soak.sh --root)
#
# Here: take the rig lock as a preemptible idle soak (CI's yield request reaches this script), flash the board with
# --bundle when it doesn't already run it (tester/flash.py --keep-running), serve its console with
# tester/rfc2217_serve.py (--lock none: this script holds the lock; --unbond: this rig's BlueZ must not reconnect
# it), and ssh to the remote host with a reverse forward of its port. There: reset the soak checkout to this one's
# commit and run tester/idle-soak.sh --no-file under the remote host's own rig lock (CI's arm64 session waits for it),
# then forget the board there, so the remote host's BlueZ doesn't reconnect it during the rig's own soak. Here again,
# the board's accept list goes back on this rig's adapter (the remote session put it on the remote host's).
#
# A yield request here (CI wants the rig) is passed on to the remote soak, which stops within a minute or so; the
# remote soak (its whole process group there) is stopped if it hasn't after YIELD_WAIT_S. However the session ends
# (done, yield, a dropped ssh link), the rig is kept until the remote host confirms its soak has stopped and the
# board is forgotten there: retried for up to STOP_HOLD_S, then given up with a warning. Then every ended session
# in the remote root's running/ (this one, and any an earlier run couldn't collect) is copied into this root's
# running/, filed into its day records (host/hil/soak.py file) and removed there, all while holding the remote
# host's rig lock, so nothing there is still writing one; the lane in each says which host ran it.
#
# Exits as tester/idle-soak.sh: 0 done (or gave the rig up on request, stopped or not), 1 the board restarted or a cycle failed,
# 75 the rig or the remote host was busy, 2 setup (no bundle, flash, server), 3 the remote host unreachable.
set -uo pipefail
cd "$(dirname "$0")/.." || exit 2
REPO=$(pwd)
PY=${HIL_PY:-${HIL_VENV:-$HOME/.venvs/hil}/bin/python}

board='' bundle='' profile='' runs=1 run_min=15 root=${HIL_SOAK_ROOT:-/tmp/esp32-hil-soak}
host=${HIL_ARM64_HOST:-hil-arm64} rdir=hil-soak rconfig=ESP32-BLE-Gamepad-HIL/hil_config.local.toml
rroot=/tmp/esp32-hil-soak-remote
YIELD_WAIT_S=${HIL_SOAK_YIELD_WAIT_S:-180}
STOP_HOLD_S=${HIL_SOAK_STOP_HOLD_S:-600}
while [ $# -gt 0 ]; do
  case $1 in
    --board) board=$2; shift 2 ;;
    --bundle) bundle=$2; shift 2 ;;
    --profile) profile=$2; shift 2 ;;
    --runs) runs=$2; shift 2 ;;
    --run-min) run_min=$2; shift 2 ;;
    --root) root=$2; shift 2 ;;
    --host) host=$2; shift 2 ;;
    --remote-dir) rdir=$2; shift 2 ;;
    --remote-config) rconfig=$2; shift 2 ;;
    --remote-root) rroot=$2; shift 2 ;;
    -h|--help) awk 'NR > 1 && !/^#/ { exit } NR > 1 { sub(/^# ?/, ""); print }' "$0"; exit 0 ;;
    *) echo "remote-soak: unexpected argument: $1 (see --help)" >&2; exit 2 ;;
  esac
done
[ -n "$board" ] || { echo "remote-soak: --board is required" >&2; exit 2; }
# Absolute: every step on the remote host (the soak, the stop, the collection) runs from a different directory.
[[ $rroot == /* ]] || { echo "remote-soak: --remote-root must be an absolute path (got $rroot)" >&2; exit 2; }
[ -z "$bundle" ] || [ -f "$bundle/manifest.json" ] || { echo "remote-soak: no bundle at $bundle" >&2; exit 2; }
[ -x "$PY" ] || { echo "remote-soak: no python at $PY (set HIL_VENV or HIL_PY)" >&2; exit 2; }
for n in "$runs" "$run_min"; do
  [[ $n =~ ^[0-9]+$ && $((10#$n)) -gt 0 ]] || { echo "remote-soak: counts and times must be positive integers" >&2; exit 2; }
done
runs=$((10#$runs)) run_min=$((10#$run_min))
mkdir -p "$root/running" || exit 2
root=$(cd "$root" && pwd)
export PYTHONPATH=host

cfg() { python3 host/hil/config.py "$1"; }
port=$(cfg "board.$board.port")
[[ -n $port && $port != *CHANGE-ME* && -e $port ]] || { echo "remote-soak: $board not wired here (${port:-no port})" >&2; exit 2; }
fport=$(cfg "board.$board.flash_port"); fport=${fport:-$port}

SSH=(ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=15 -o ServerAliveCountMax=4)
# rsh <script> [args...]: run a bash script on the remote host with its own positional args. ssh joins its arguments
# into one string for the remote shell, so the script and each arg are quoted for it here. -n: none of them reads
# stdin, and this script's own (a heredoc, say) isn't theirs to take.
rsh() {
  local script=$1
  shift
  "${SSH[@]}" -n "$host" "bash -c $(printf %q "$script") _$(printf ' %q' "$@")"
}
# The forwarded port: the one the remote config gives this board, so its checkout needs no config of ours.
# shellcheck disable=SC2016  # $HOME and $1 expand on the remote host
rport=$(rsh 'cd "$HOME" && exec python3 -c "$1" "$2" "$3" 2>/dev/null' "$(cat <<'PY'
import re, sys, tomllib
try:
    cfg = tomllib.load(open(sys.argv[1], "rb"))
except (OSError, ValueError):
    sys.exit(1)
m = re.fullmatch(r"rfc2217://(?:localhost|127\.0\.0\.1):(\d+)", str(cfg.get("board", {}).get(sys.argv[2], {}).get("port", "")))
if not m:
    sys.exit(1)
print(m.group(1))
PY
)" "$rconfig" "$board") || rport=''
if [ -z "$rport" ]; then
  if ! "${SSH[@]}" -n "$host" true 2>/dev/null; then
    echo "remote-soak: remote host '$host' unreachable over ssh (HIL_ARM64_HOST; docs/remote-ble-host.md)" >&2
    exit 3
  fi
  echo "remote-soak: ~/$rconfig on $host maps no rfc2217://localhost:<port> for $board" >&2
  exit 2
fi

# Someone is waiting for the rig: don't start (as tester/idle-soak.sh).
if python3 host/hil/soak.py pending >/dev/null; then
  echo "remote-soak: someone is waiting for the rig ($(python3 host/hil/soak.py pending)); not starting" >&2
  exit 75
fi
export HIL_RUN_WHAT="idle soak from $host: $board, ${runs}x${run_min} min" HIL_RUN_MODE=idle-soak HIL_RUN_PREEMPTIBLE=1
export HIL_RUN_BOARD=$board HIL_RUN_YIELD_ETA_S=$((60 + 60 + YIELD_WAIT_S))
command -v flock >/dev/null 2>&1 || { echo "remote-soak: flock not found: a soak only runs holding the rig lock" >&2; exit 2; }
# shellcheck source=tester/rig-lock.sh
source "$REPO/tester/rig-lock.sh"
rig_lock_acquire --no-wait || exit $?
if python3 host/hil/soak.py pending >/dev/null; then
  echo "remote-soak: someone started waiting for the rig as the soak took it; giving it up" >&2
  python3 host/hil/soak.py answered
  exit 75
fi

srv='' sshpid=''
stop_server() {
  [[ -n $srv ]] || return 0
  kill -TERM "$srv" 2>/dev/null
  for _ in 1 2 3 4 5 6 7 8 9 10; do kill -0 "$srv" 2>/dev/null || break; sleep 0.5; done
  kill -KILL "$srv" 2>/dev/null
  wait "$srv" 2>/dev/null
  srv=''
  restore_allow
}
# The remote soak put the board's accept list on the remote host (hil/identity.py, through the served console), and
# forgetting the board there leaves it so: on a host that no longer knows it. Put it back on this rig's adapter, as
# the rig's own runs set it (rig.ble_allow = false: any host), once the console is this script's again and the rig
# still is. Best effort: the next run here sets the list as it starts anyway.
RESTORE_ALLOW_PY=$(cat <<'PY'
import sys
from hil import identity
from hil.serialdev import SerialDev
port, board, open_to_all = sys.argv[1], sys.argv[2], sys.argv[3] == "False"
want = [] if open_to_all else identity.host_addresses()
if not want and not open_to_all:
    sys.exit(f"remote-soak: no adapter address here to put {board}'s accept list on; left as it is")
d = SerialDev(port)
d.wait_ready()
st = d.ident()
if st is not None and sorted(st["allow"]) != sorted(want):
    was = ",".join(st["allow"]) or "any"
    got = ",".join(d.set_allow(want)) or "any"
    print(f"== {board} accepts this rig's host again: {got} (was {was})")
d.close()
PY
)
restore_allow() {
  "$PY" -W ignore -c "$RESTORE_ALLOW_PY" "$port" "$board" "$(cfg rig.ble_allow)" 2>&1 ||
    echo "remote-soak: couldn't put $board's accept list back on this rig (the next run here sets it)" >&2
}
# Forget the board on the remote host, by its exact name (as remote-host-check.sh does), on the adapter the soak
# used (hil.bluetooth: HIL_BT_ADAPTER), not bluetoothctl's default: bonded and known, that host's BlueZ could take
# the board from the rig's own soak. Exits 1 if it's still known there. argv: the name. Run from the soak checkout.
FORGET_PY='import sys
from hil import bluetooth as bt
want = sys.argv[1]
mine = lambda: {m: n for m, n in bt.known_devices().items() if n == want or n.startswith(want + " ")}
for mac, n in mine().items():
    try:
        bt.remove(mac)
        print(f"remote: forgot {n} ({mac})")
    except RuntimeError as e:
        print(f"remote: could not forget {n} ({mac}): {e}")
left = mine()
if left:
    print("remote: still known here: " + ", ".join(f"{n} ({m})" for m, n in left.items()))
sys.exit(1 if left else 0)'
# stop_remote: make sure the remote soak is over and the board forgotten there. It leaves a stop flag (a soak still
# setting up checks it before it starts, and as it starts), ends the soak's process group (TERM, then KILL after
# 20 s), clears the yield request it may not have answered, and forgets the board. Ending ssh alone isn't enough:
# the remote shell and its pytest carry on without it. Exits 0 once all of that is confirmed. Cheap when the soak
# already ended (the usual case).
# shellcheck disable=SC2016  # expands on the remote host
stop_remote() {
  rsh 'R=$1 D=$2
    mkdir -p "$R" && : >"$R/.soak.stop" || exit 1
    g=$(cat "$R/.soak.pgid" 2>/dev/null)
    if [ -n "$g" ] && kill -0 -- "-$g" 2>/dev/null; then
      echo "remote: stopping the soak (process group $g)"
      kill -TERM -- "-$g" 2>/dev/null
      for _ in $(seq 1 20); do kill -0 -- "-$g" 2>/dev/null || break; sleep 1; done
      kill -KILL -- "-$g" 2>/dev/null && sleep 1
      if kill -0 -- "-$g" 2>/dev/null; then echo "remote: process group $g still running"; exit 1; fi
    fi
    rm -f "$R/.soak.pgid"
    cd "$HOME/$D" 2>/dev/null || exit 0  # no checkout: no soak ever ran here
    python3 host/hil/soak.py answered >/dev/null 2>&1
    PYTHONPATH=host "${HIL_VENV:-$HOME/.venvs/hil}/bin/python" -W ignore -c "$3" "HILpad $4" 2>&1' \
    "$rroot" "$rdir" "$FORGET_PY" "$board"
}
# stop_remote_sure: stop_remote until it's confirmed, holding the rig meanwhile (a soak there may still have the
# board's BLE link), for up to STOP_HOLD_S; then give up with a warning. 0 confirmed, 1 not.
stop_remote_sure() {
  local t0=$SECONDS
  until stop_remote; do
    if ((SECONDS - t0 >= STOP_HOLD_S)); then
      echo "remote-soak: WARNING: no confirmation from $host in ${STOP_HOLD_S}s that its soak stopped and $board is" \
        "forgotten there; giving the rig up anyway (check $host: tester/rig-status.sh, bluetoothctl devices)" >&2
      return 1
    fi
    echo "remote-soak: couldn't confirm $host's soak stopped and $board forgotten; holding the rig, retrying in 30 s" >&2
    sleep 30
  done
}
# shellcheck disable=SC2329  # run by the traps
on_exit() {
  local rc=$?
  if [[ -n $sshpid ]]; then
    kill -TERM "$sshpid" 2>/dev/null
    # One try, not stop_remote_sure: a service being stopped has a deadline.
    stop_remote >/dev/null 2>&1 || echo "remote-soak: couldn't confirm the soak on $host stopped" >&2
  fi
  stop_server
  _rl_on_exit "$rc"
}
trap on_exit EXIT
trap 'exit 143' INT TERM

if [ -n "$bundle" ]; then
  out=$("$PY" tester/flash.py "$bundle" --port "$fport" --console-port "$port" --keep-running 2>&1)
  frc=$?
  grep -E '^flash(-slot)?:' <<<"$out" | tail -2
  if ((frc != 0)); then
    tail -5 <<<"$out" >&2
    echo "remote-soak: flashing $board with $(basename "$bundle") failed (rc=$frc)" >&2
    exit 2
  fi
  [[ $fport != "$port" ]] && sleep 5  # a native-USB port re-enumerates after a reset
fi

log=$(mktemp "${TMPDIR:-/tmp}/remote-soak-rfc2217.XXXXXX")
"$PY" tester/rfc2217_serve.py --lock none --unbond "$board=$rport" 2>"$log" &
srv=$!
up=0
for _ in $(seq 1 60); do
  kill -0 "$srv" 2>/dev/null || break
  grep -q ' on 127\.0\.0\.1:' "$log" && { up=1; break; }
  sleep 0.5
done
if ((!up)); then
  cat "$log" >&2; rm -f "$log"
  echo "remote-soak: rfc2217_serve didn't come up" >&2
  exit 2
fi

sha=$(git rev-parse HEAD)
echo "== remote soak: $board from $host (port $rport), $runs run(s) of $run_min min, checkout ${sha:0:7}"
# The remote side: assignments first (printf %q), then a literal body. Its stdin is this script, so nothing in it may
# read stdin (</dev/null).
{
  printf 'SHA=%q RDIR=%q RCONFIG=%q RROOT=%q BOARD=%q RUNS=%q RUN_MIN=%q PROFILE=%q FORGET_PY=%q\n' \
    "$sha" "$rdir" "$rconfig" "$rroot" "$board" "$runs" "$run_min" "$profile" "$FORGET_PY"
  cat <<'REMOTE'
set -u
mkdir -p "$RROOT/results" || exit 3
rm -f "$RROOT/.soak.stop"  # a stop flag from an earlier session's end; this session's own is set from here on
cd "$HOME" || exit 3
if [ ! -d "$RDIR/.git" ]; then
  origin=$(git -C "$(dirname "$RCONFIG")" remote get-url origin 2>/dev/null) || { echo "remote: no checkout to clone from"; exit 3; }
  git clone -q "$origin" "$RDIR" || { echo "remote: can't clone $origin"; exit 3; }
fi
cd "$RDIR" || exit 3
git fetch -q origin && git reset -q --hard "$SHA" || { echo "remote: commit $SHA not reachable from its origin"; exit 3; }
[ -e hil_config.local.toml ] || ln -s "$HOME/$RCONFIG" hil_config.local.toml || exit 3
# results/ (pytest's logs, the rig lock's health timeline) in RAM with the session, not on the card. Scratch: the
# session itself goes to RROOT/running.
if [ ! -L results ]; then rm -rf results && ln -s "$RROOT/results" results || exit 3; fi
rc=0
prof=()
[ -n "$PROFILE" ] && prof=(--profile "$PROFILE")
# Each cycle's line as it happens (ssh's stdout isn't a terminal), as the scheduler does for a local soak's journal.
export PYTHONUNBUFFERED=1
if [ -e "$RROOT/.soak.stop" ]; then
  echo "remote: asked to stop during setup; not starting"
  rc=75
else
  # In its own process group (setsid, which doesn't fork here: a background job isn't a group leader), so the rig
  # can stop all of it (remote-soak.sh stop_remote). The stop flag is checked again once the group is recorded, so a
  # stop that read no group a moment ago still lands.
  setsid tester/idle-soak.sh --board "$BOARD" --runs "$RUNS" --run-min "$RUN_MIN" --root "$RROOT" --no-file \
    "${prof[@]}" </dev/null &
  pid=$!
  echo "$pid" >"$RROOT/.soak.pgid"
  [ -e "$RROOT/.soak.stop" ] && kill -TERM -- "-$pid" 2>/dev/null
  wait "$pid" || rc=$?
  rm -f "$RROOT/.soak.pgid"
fi
PYTHONPATH=host "${HIL_VENV:-$HOME/.venvs/hil}/bin/python" -W ignore -c "$FORGET_PY" "HILpad $BOARD" 2>&1 || true
exit $rc
REMOTE
} | "${SSH[@]}" -o ExitOnForwardFailure=yes -R "$rport:127.0.0.1:$rport" "$host" bash -s &
sshpid=$!

# Pass a yield request on to the remote soak, and stop it if it doesn't in time.
asked=0
while kill -0 "$sshpid" 2>/dev/null; do
  if ((!asked)) && python3 host/hil/soak.py pending >/dev/null; then
    asked=$(date +%s)
    echo "== yield requested here: asking $host's soak to stop"
    # shellcheck disable=SC2016
    rsh 'cd "$HOME/$1" && python3 host/hil/soak.py yield' "$rdir" ||
      echo "remote-soak: couldn't pass the yield on to $host" >&2
  fi
  if ((asked)) && (($(date +%s) - asked > YIELD_WAIT_S)); then
    echo "remote-soak: $host's soak didn't stop within ${YIELD_WAIT_S}s of the yield: stopping it" >&2
    stop_remote || true  # confirmed below
    # The remote shell goes on to forget the board, then ends the session.
    for _ in $(seq 1 30); do kill -0 "$sshpid" 2>/dev/null || break; sleep 1; done
    kill -TERM "$sshpid" 2>/dev/null
    break
  fi
  sleep 5
done
wait "$sshpid"
rc=$?
# However it ended (done, yield, timeout, the ssh link dropped): the rig stays this script's until the remote host
# confirms its soak is over and the board forgotten there.
stopped=1
stop_remote_sure || stopped=0
sshpid=''
# Asked to yield, the rig is given up whatever the remote side's ending: that's a 0, as for tester/idle-soak.sh.
((asked)) && [[ $rc != 1 ]] && rc=0
stop_server
rm -f "$log"
python3 host/hil/soak.py answered  # the yield request it answered, if any
# The rig is the waiter's after a yield: let it go now, before the collection (a few seconds) and the report.
if ((asked)); then
  trap - EXIT
  _rl_on_exit "$rc"
  exec 9>&-
  echo "== rig released (yield)"
fi

# Collect: every session in the remote root's running/, into this root's, then filed and removed there. The copy is
# made holding the remote host's rig lock (no wait), so no soak there is writing one: busy, the next run collects.
# A session is removed there only once it's filed here, so one whose copy failed is collected by the next run. An
# empty archive only when running/ isn't there; a tar that fails fails the copy.
collected=$(mktemp -d "$root/running/.collect.XXXXXX")
# shellcheck disable=SC2016
if ((!stopped)); then
  echo "remote-soak: not collecting from $host while its soak may still run (the next run collects it)" >&2
elif rsh 'if [ ! -d "$1/running" ]; then exec tar -cf - -T /dev/null; fi
    L=${XDG_CACHE_HOME:-$HOME/.cache}/esp32-hil/rig.lock
    mkdir -p "${L%/*}" && exec 9>>"$L" || exit 1
    flock -n 9 || { echo "remote: the rig lock here is held; not collecting this time" >&2; exit 75; }
    cd "$1/running" && tar -cf - .' "$rroot" | tar -xf - -C "$collected"; then
  for d in "$collected"/*/; do
    [ -d "$d" ] || continue
    id=$(basename "$d")
    rm -rf "${root:?}/running/$id"
    mv "$d" "$root/running/$id" || continue
    if day=$(python3 host/hil/soak.py file "$root/running/$id" "$root") && [ -n "$day" ]; then
      echo "== filed: $day"
      # shellcheck disable=SC2016
      rsh 'rm -rf "$1/running/$2"' "$rroot" "$id" ||
        echo "remote-soak: couldn't remove $id on $host (the next run files it again, and skips it)" >&2
    else
      echo "remote-soak: filing $id failed; it stays in $root/running and the next session here files it" >&2
    fi
  done
else
  echo "remote-soak: couldn't copy the sessions from $host:$rroot/running (the next run tries again)" >&2
fi
rm -rf "$collected"
if tmp=$(mktemp "$root/report.md.XXXXXX") && python3 host/hil/soak.py report "$root" >"$tmp"; then
  chmod a+r "$tmp" && mv -f "$tmp" "$root/report.md" && echo "== all sessions: $root/report.md"
else
  [ -n "${tmp:-}" ] && rm -f "$tmp"
fi
case $rc in
  0|1|75) exit "$rc" ;;
  255) echo "remote-soak: the ssh session to $host failed" >&2; exit 3 ;;
  *) exit "$rc" ;;
esac
