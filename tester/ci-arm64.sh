#!/usr/bin/env bash
# RIG role, for CI's arm64 target: test the rig's boards from the remote BLE host (docs/remote-ble-host.md), the
# Raspberry Pi as an arm64 BLE central. Runs on the rig, under the rig lock CI already holds (HIL_RIG_LOCK_HELD).
#
#   tester/ci-arm64.sh [--profiles "maxfeat"] [--boards "esp32dev esp32c3 esp32s3"] [--rounds 3]
#
# Per profile: flash the wired boards here (tester/flash.py, from the slot cache when the bundle is already there),
# serve their consoles with tester/rfc2217_serve.py (--lock none: this run holds the lock; --unbond: this rig's
# BlueZ must not reconnect them), then ssh to the remote host with one reverse forward per board
# (-R 4001:127.0.0.1:4001 ...) and run tester/remote-host-check.sh there. The forwards, the server and the lock
# all end with this script; nothing listens on the LAN, and the remote host needs no key to the rig.
#
# The remote host: an ssh destination in the rig user's ~/.ssh/config (HIL_ARM64_HOST, default hil-arm64; the rig
# user's key in the remote test user's authorized_keys), with a checkout at HIL_ARM64_DIR (default
# ~/ESP32-BLE-Gamepad-HIL) set up per docs/remote-ble-host.md. Each session takes the remote host's own rig lock
# (a manual session there waits it out, up to 10 min), and the first one hard-resets that checkout to RIG_SHA
# (when set: CI's commit under test) and empties its results/.
#
# Results land in results/arm64/: the remote host's junit-<board>-<profile>.xml (the suite plus one test_reconnect
# case per round, or a test_sinput case), remote-verdicts.md, host-env.json, rig-health-{start,end}.json and its
# mcu-*.csv, plus this rig's flash records and server logs. At the end every served board gets CLEARBONDS, so
# the remote host's bond doesn't fill the board's bond store for the next run.
#
# Exit: 0 all passed, 1 a board failed, 3 the remote host or the setup failed (unreachable, flash, server).
set -u
cd "$(dirname "$0")/.." || exit 2
REPO=$(pwd)
# shellcheck source=tester/rig-lock.sh
source "$REPO/tester/rig-lock.sh"
rig_lock_acquire || exit $?

PY=${HIL_VENV:-$HOME/.venvs/hil}/bin/python
BUNDLE_DIR=${HIL_BUNDLE_DIR:-$HOME/hil-bundles}
HOST=${HIL_ARM64_HOST:-hil-arm64}
RDIR=${HIL_ARM64_DIR:-ESP32-BLE-Gamepad-HIL}  # relative to the remote user's home
BASE_PORT=${HIL_ARM64_BASE_PORT:-4001}
PROFILES=(maxfeat)
BOARDS=(esp32dev esp32c3 esp32s3)
ROUNDS=3
while [[ $# -gt 0 ]]; do
  case $1 in
    --profiles) read -r -a PROFILES <<<"$2"; shift 2 ;;
    --boards) read -r -a BOARDS <<<"$2"; shift 2 ;;
    --rounds) ROUNDS=$2; shift 2 ;;
    -h|--help) sed -n '2,25p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "ci-arm64: unknown arg: $1" >&2; exit 2 ;;
  esac
done
OUT=results/arm64
mkdir -p "$OUT"
export PYTHONPATH=host

cfg() { python3 host/hil/config.py "$1"; }
# Most recently built (rsync keeps the build's mtime), as tester/test-matrix.sh picks them.
newest() {
  local d best=""
  for d in "$@"; do [[ -d $d && ( -z $best || $d -nt $best ) ]] && best=$d; done
  [[ -n $best ]] && echo "$best"
}
bundle() {  # <board> <profile>
  if [[ $2 == sinput ]]; then newest "$BUNDLE_DIR/matrix/$1-$2"-*; else newest "$BUNDLE_DIR/$1-$2"-*; fi
}

# The wired boards: a configured console port that exists here (tester/test.sh skips the rest the same way).
wired=() maps=() fwd=()
declare -A PORT=() FPORT=()
n=0
for b in "${BOARDS[@]}"; do
  p=$(cfg "board.$b.port")
  if [[ -z $p || $p == *CHANGE-ME* || ! -e $p ]]; then echo "ci-arm64: $b not wired here (${p:-no port}), skipped"; continue; fi
  fp=$(cfg "board.$b.flash_port")
  PORT[$b]=$p FPORT[$b]=${fp:-$p}
  t=$((BASE_PORT + n)); n=$((n + 1))
  wired+=("$b") maps+=("$b=$t") fwd+=(-R "$t:127.0.0.1:$t")
done
((${#wired[@]})) || { echo "::error::ci-arm64: no wired boards among: ${BOARDS[*]}"; exit 3; }

SSH=(ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=15 -o ServerAliveCountMax=4)
if ! "${SSH[@]}" "$HOST" true; then
  echo "::error::ci-arm64: remote host '$HOST' unreachable over ssh from the rig (HIL_ARM64_HOST; see docs/remote-ble-host.md)"
  exit 3
fi

srv=""
stop_server() {
  [[ -n $srv ]] || return 0
  kill -TERM "$srv" 2>/dev/null
  for _ in 1 2 3 4 5 6 7 8 9 10; do kill -0 "$srv" 2>/dev/null || break; sleep 0.5; done
  kill -KILL "$srv" 2>/dev/null
  wait "$srv" 2>/dev/null
  srv=""
}
# CLEARBONDS on every served board, over its local console (the server is down by then).
clear_bonds() {
  local b
  for b in "${wired[@]}"; do
    "$PY" -W ignore - "${PORT[$b]}" <<'PY' || echo "ci-arm64: $b: CLEARBONDS failed (next run's pairing may hit a full bond store)" >&2
import sys, time
import serial
s = serial.Serial()
s.port, s.baudrate, s.timeout = sys.argv[1], 115200, 0.3
s.dtr = s.rts = False
s.open()
time.sleep(1.2)
s.reset_input_buffer()
s.write(b"CLEARBONDS\n")
time.sleep(0.8)
sys.exit(0 if b"OK" in s.read(2000) else 1)
PY
  done
}
# EXIT replaces rig_lock_acquire's own trap, so do its work here too: stop the health sampler (left running, it held
# the CI session's lock fd and ssh output open after this script ended -- the rig stayed locked, the job never
# finished) and, when this script took the lock itself (run by hand), mark the rig idle with the exit status. Under
# CI the enclosing session holds the lock and writes the idle status.
# shellcheck disable=SC2329  # run by the EXIT trap
on_exit() {
  local rc=$?
  stop_server
  if [[ ${HIL_RIG_LOCK_HELD:-} == "$$" ]]; then _rl_on_exit "$rc"; else _rl_health_stop; fi
}
trap on_exit EXIT
trap 'stop_server; exit 143' INT TERM

# The remote side of one session: assignment lines first (printf %q), then a literal body.
remote() {  # <profile> <first: 1|0>
  {
    printf 'RIG_SHA=%q SESSION=%q RDIR=%q PROFILE=%q FIRST=%q ROUNDS=%q\n' \
      "${RIG_SHA:-}" "$SESSION" "$RDIR" "$1" "$2" "$ROUNDS"
    printf 'MAPS=(%s)\n' "$(printf '%q ' "${maps[@]}")"
    cat <<'REMOTE'
set -u
cd "$HOME/$RDIR" || { echo "::error::remote host: no checkout at ~/$RDIR"; exit 3; }
CACHE="${XDG_CACHE_HOME:-$HOME/.cache}/esp32-hil"; mkdir -p "$CACHE"
exec 9>"$CACHE/rig.lock"
flock -w 600 9 || { echo "::error::remote host is busy (its rig lock):"; cat "$CACHE/rig-status.json" 2>/dev/null; exit 3; }
if [ "$FIRST" = 1 ]; then
  if [ -n "$RIG_SHA" ]; then
    git fetch --quiet --prune origin && git reset --quiet --hard "$RIG_SHA" \
      || { echo "::error::remote host: commit $RIG_SHA not reachable from its origin"; exit 3; }
    git clean --quiet -ffdx -e /hil_config.local.toml -e /.venv -e /.venvs
  fi
  rm -rf results && mkdir results || { echo "::error::remote host: can't reset results/"; exit 3; }
  # This run's mark: the rig copies the results back only when it's there, never an earlier run's.
  printf '%s\n' "$SESSION" > results/.ci-session
  PYTHONPATH=host python3 -m hil.sysinfo > results/host-env.json 2>/dev/null || true
  PYTHONPATH=host python3 -m hil.sysinfo --dynamic-only > results/rig-health-start.json 2>/dev/null || true
fi
rc=0
# </dev/null: this script arrives on stdin, and nothing below may eat the rest of it
tester/remote-host-check.sh --profile "$PROFILE" --rounds "$ROUNDS" --results results "${MAPS[@]}" </dev/null || rc=$?
PYTHONPATH=host python3 -m hil.sysinfo --dynamic-only > results/rig-health-end.json 2>/dev/null || true
exit $rc
REMOTE
  } | "${SSH[@]}" -o ExitOnForwardFailure=yes "${fwd[@]}" "$HOST" bash -s
}

# Names this run's results on the remote host (CI: the rig session's id).
SESSION=${RIG_SESSION:-manual-$(date +%Y%m%d-%H%M%S)-$$}
echo "ci-arm64: remote host $HOST, boards ${wired[*]}, profiles ${PROFILES[*]}, rounds $ROUNDS"
failed=0 infra=0 first=1 ran=0
declare -A WIPED=()
for prof in "${PROFILES[@]}"; do
  echo; echo "==== arm64 $prof"
  ok=1
  for b in "${wired[@]}"; do
    bdl=$(bundle "$b" "$prof") || { echo "::error::ci-arm64: no $prof bundle for $b in $BUNDLE_DIR"; ok=0; break; }
    # The first flash of each board wipes its settings (bonds): whatever ran before (an observer, another host) is
    # unknown. Not between profiles, as tester/test-matrix.sh.
    wipe=()
    [[ -z ${WIPED[$b]:-} ]] && wipe=(--wipe-settings)
    out=$(HIL_FLASH_LOG="$REPO/$OUT/flash-log.jsonl" HIL_FLASH_RECORD="$REPO/$OUT/flash-$b-$prof.json" \
      "$PY" tester/flash.py "$bdl" --port "${FPORT[$b]}" --console-port "${PORT[$b]}" "${wipe[@]}" 2>&1)
    frc=$?
    grep -E '^flash(-slot)?:' <<<"$out" | tail -2
    if ((frc != 0)); then
      tail -5 <<<"$out"
      echo "::error::ci-arm64: flashing $b with $prof failed (rc=$frc)"; ok=0; break
    fi
    WIPED[$b]=1
    # a native-USB port re-enumerates after the reset
    [[ ${FPORT[$b]} != "${PORT[$b]}" ]] && sleep 5
  done
  ((ok)) || { infra=1; break; }

  log="$OUT/rfc2217-$prof.log"
  "$PY" tester/rfc2217_serve.py --lock none --unbond "${maps[@]}" 2>"$log" &
  srv=$!
  up=0
  for _ in $(seq 1 60); do
    kill -0 "$srv" 2>/dev/null || break
    up=$(grep -c ' on 127\.0\.0\.1:' "$log")
    ((up >= ${#maps[@]})) && break
    sleep 0.5
  done
  if ((up < ${#maps[@]})); then
    cat "$log"; echo "::error::ci-arm64: rfc2217_serve didn't come up"; stop_server; infra=1; break
  fi

  rrc=0
  remote "$prof" "$first" || rrc=$?
  first=0 ran=1
  stop_server
  case $rrc in
    0) ;;
    1) failed=1 ;;
    # Not a verdict (the remote host's lock, its checkout, ssh): stop the sweep -- the next profile would start
    # from whatever state this one left (a first session that never reset the checkout or results/).
    *) echo "::error::ci-arm64: remote session for $prof ended with rc=$rrc (not a test verdict)"; infra=1; break ;;
  esac
done

# Pull the remote host's results when a session ran, whatever it concluded (a partial run still has its junit) --
# and only if they're this run's (results/.ci-session), never an earlier run's left there.
if ((ran)); then
  got=0
  for _ in 1 2 3; do
    # shellcheck disable=SC2016  # $HOME expands on the remote host
    if "${SSH[@]}" "$HOST" 'cd "$HOME/'"$RDIR"'/results" && [ "$(cat .ci-session 2>/dev/null)" = '"$(printf %q "$SESSION")"' ] && tar -cf - .' \
      | tar -xf - -C "$OUT"; then
      got=1; break
    fi
    sleep 5
  done
  if ((!got)); then
    echo "::error::ci-arm64: couldn't copy this run's results from the remote host (3 tries)"
    infra=1
  fi
  rm -f "$OUT/.ci-session"
  # A session ran, so the remote host bonded the boards: clear them for the next run's pairing.
  clear_bonds
fi
echo; cat "$OUT/remote-verdicts.md" 2>/dev/null
((infra)) && exit 3
exit $failed
