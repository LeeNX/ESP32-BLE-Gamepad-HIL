#!/usr/bin/env bash
# remote-host-check.sh -- test the rig's boards from a second BLE host (docs/remote-ble-host.md).
#
# Runs on the remote host (the BLE central under test), from a checkout of this repo, while the rig serves the
# boards' consoles with tester/rfc2217_serve.py and an ssh tunnel forwards them to localhost here. The boards
# must already be flashed with --profile on the rig; nothing is flashed from here.
#
#   tester/remote-host-check.sh [--profile P] [--rounds N] BOARD=PORT [BOARD=PORT ...]
#
#   BOARD=PORT   a board name and its forwarded TCP port (esp32dev=4001), or BOARD=rfc2217://host:port
#   --profile P  the profile the boards run (default maxfeat). With "sinput", runs tester/sinput_hil.py
#                (needs the hid-sinput driver loaded) instead of the suite and the reconnect rounds.
#   --rounds N   fresh-pair + kept-bond-reconnect rounds per board (default 3; 0 skips them)
#
# Per board: clear the board's bonds and forget it here, run the functional suite (pytest --no-flash), then
# N rounds of a fresh pair (pytest -k connection --repair) followed by a reconnect with the kept bond. The
# reconnect is what found the conn-param/encryption collision on a Raspberry Pi (ESP32-BLE-Gamepad #362).
# Prints one verdict line per board; exits 1 if anything failed.
set -u

cd "$(dirname "$0")/.." || exit 2
PY=${HIL_PY:-${HIL_VENV:-$HOME/.venvs/hil}/bin/python}
export PYTHONPATH=host

profile=maxfeat rounds=3 maps=()
while [ $# -gt 0 ]; do
  case $1 in
    --profile) profile=$2; shift 2 ;;
    --rounds) rounds=$2; shift 2 ;;
    -h|--help) sed -n '2,19p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *=*) maps+=("$1"); shift ;;
    *) echo "remote-host-check: unexpected argument: $1" >&2; exit 2 ;;
  esac
done
[ ${#maps[@]} -gt 0 ] || { echo "remote-host-check: no BOARD=PORT given (see --help)" >&2; exit 2; }
[ -x "$PY" ] || { echo "remote-host-check: no python at $PY (set HIL_VENV or HIL_PY)" >&2; exit 2; }

forget() { "$PY" -m hil.bluetooth remove-matching "HILpad $1" >/dev/null 2>&1; }

# CLEARBONDS on the board, after checking it answers and runs the expected profile. A full bond store makes a
# newly paired host's CCC write fail with Insufficient Encryption, which would look like a remote-host fault.
clear_bonds() {
  "$PY" -W ignore - "$1" "$profile" <<'PY'
import sys, time
import serial
url, profile = sys.argv[1], sys.argv[2]
s = serial.serial_for_url(url, do_not_open=True)
s.baudrate, s.timeout = 115200, 0.3
s.dtr = s.rts = False
s.open()
time.sleep(1.2)
s.reset_input_buffer()
def ask(c):
    s.write(c.encode() + b"\n"); time.sleep(0.8)
    return s.read(2000).decode(errors="replace")
cfg = ask("CONFIG?")
if f"profile={profile}" not in cfg:
    sys.exit(f"board at {url} is not running profile={profile}: {cfg.strip()[-120:] or 'no reply'}")
if "OK" not in ask("CLEARBONDS"):
    sys.exit(f"CLEARBONDS got no OK from {url}")
PY
}

# Reconnect with the bond the last pairing left; prints "reconnect OK in Ns" or "reconnect FAIL ...".
reconnect() {
  timeout 150 "$PY" -W ignore - "HILpad $1" <<'PY'
import sys, time
from hil import bluetooth as bt
name = sys.argv[1]
mac = next((m for m, n in bt.known_devices().items() if bt.name_matches(n, name)), None)
if mac is None:
    sys.exit("reconnect FAIL: no bonded device left by the pairing")
with bt.BtCtl() as c:
    t = time.monotonic()
    try:
        bt.ensure_paired(c, name, known_mac=mac)
        print(f"reconnect OK in {time.monotonic() - t:.1f}s")
    except RuntimeError as e:
        print(f"reconnect FAIL after {time.monotonic() - t:.1f}s: {str(e)[:70]}")
    c.send(f"untrust {mac}")
    c.send(f"disconnect {mac}")
    time.sleep(2)
PY
}

# pytest SECS ARGS...: a quiet --no-flash run against the board, its failures and totals printed; returns pytest's rc.
pytest_q() {
  local secs=$1 out rc; shift
  out=$(timeout "$secs" "$PY" -m pytest -q -p no:cacheprovider -W ignore::DeprecationWarning \
    --board "$board" --no-flash --profile "$profile" --port "$url" "$@" 2>&1); rc=$?
  grep -E "^(FAILED|ERROR)|passed|failed|error" <<<"$out" | tail -6
  [ $rc -eq 124 ] && echo "timed out after ${secs}s"
  return $rc
}

failed=0 verdicts=()
for m in "${maps[@]}"; do
  board=${m%%=*} port=${m#*=}
  case $port in *://*) url=$port ;; *) url=rfc2217://localhost:$port ;; esac
  echo "== $board ($url, profile $profile)"
  forget "$board"
  if ! clear_bonds "$url"; then
    verdicts+=("FAIL  $board: console check failed"); failed=1; continue
  fi

  if [ "$profile" = sinput ]; then
    out=$(timeout 600 "$PY" -W ignore tester/sinput_hil.py "$url" "HILpad $board" --cycles 3 2>&1); rc=$?
    grep -E "GAPS|PASSED|FAILED|FAIL" <<<"$out" | tail -4
    forget "$board"
    if [ $rc -eq 0 ]; then verdicts+=("PASS  $board: sinput"); else verdicts+=("FAIL  $board: sinput rc=$rc"); failed=1; fi
    continue
  fi

  pytest_q 900
  suite_rc=$?
  forget "$board"
  ok=0
  for r in $(seq 1 "$rounds"); do
    pytest_q 300 --repair -k connection | tail -1 | sed "s/^/   pair $r: /"
    res=$(reconnect "$board" 2>&1 | tail -1)
    echo "   $res"
    [[ $res == "reconnect OK"* ]] && ok=$((ok + 1))
    forget "$board"
  done
  v="suite rc=$suite_rc, reconnect $ok/$rounds"
  if [ $suite_rc -eq 0 ] && [ $ok -eq "$rounds" ]; then verdicts+=("PASS  $board: $v"); else verdicts+=("FAIL  $board: $v"); failed=1; fi
done

echo "== summary"
printf '%s\n' "${verdicts[@]}"
exit $failed
