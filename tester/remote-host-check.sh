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
# N rounds of a fresh pair (pytest -k connection --repair) followed by a strict reconnect with the kept bond
# (one connect, no pairing fallback, link must stay up). A round counts only if both pass. The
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

# $1 is the board's advertised name, as it reports it (NAME?): "HILpad <board>", or "HILdev <board>" with the
# local profile.
# Forget it on this host: the exact name, or it followed by a space (a kernel per-node name). Not
# `hil.bluetooth remove-matching`, a substring match that would also take "HILpad esp32dev2".
forget() {
  "$PY" -W ignore -c 'import sys
from hil import bluetooth as bt
want = sys.argv[1]
for mac, n in bt.known_devices().items():
    if n == want or n.startswith(want + " "):
        bt.remove(mac)' "$1" >/dev/null 2>&1
}

# CLEARBONDS on the board, after checking it answers and runs the expected profile; prints the board's
# advertised name. A full bond store makes a newly paired host's CCC write fail with Insufficient Encryption,
# which would look like a remote-host fault.
board_setup() {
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
name = next((ln[5:].strip() for ln in ask("NAME?").splitlines() if ln.startswith("NAME ")), "")
if not name:
    sys.exit(f"NAME? got no name from {url}")
if "OK" not in ask("CLEARBONDS"):
    sys.exit(f"CLEARBONDS got no OK from {url}")
print(name)
PY
}

# Does this host still know a device by the board's name (bonded or just cached)?
# 0 = yes, 1 = no (absence confirmed), 2 = couldn't tell (BlueZ listing failed).
known_here() {
  "$PY" -W ignore -c 'import sys
from hil import bluetooth as bt
try:
    devs = bt.known_devices()
except Exception as e:  # noqa: BLE001 -- any failure means absence is not confirmed
    print(f"device listing failed: {e}", file=sys.stderr)
    sys.exit(2)
want = sys.argv[1]
sys.exit(0 if any(n == want or n.startswith(want + " ") for n in devs.values()) else 1)' "$1"
}

# Reconnect with the bond the last pairing left, strictly: drop the link, then ONE connect with the stored
# keys -- no pairing, no retry (ensure_paired would fall back to both) -- and the link must still be up 5 s
# after GATT resolves (a failed encryption drops it within seconds). Prints "reconnect OK in Ns" or
# "reconnect FAIL ...".
reconnect() {
  timeout 150 "$PY" -W ignore - "$1" <<'PY'
import sys, time
from hil import bluetooth as bt
name = sys.argv[1]
mac = next((m for m, n in bt.known_devices().items() if n == name or n.startswith(name + " ")), None)
if mac is None or not bt.is_bonded(mac):
    sys.exit("reconnect FAIL: no bond left by the pairing")
with bt.BtCtl() as c:
    # BlueZ must not reconnect it by itself (a trusted bond auto-reconnects): this test does, explicitly
    bt.untrust(mac)
    if bt._device_prop(mac, "Trusted") != "false":
        sys.exit("reconnect FAIL: could not untrust the device, BlueZ may reconnect it by itself")
    c.send(f"disconnect {mac}")
    for _ in range(10):
        # explicit "false" only: is_connected() is also False when the query itself fails
        if bt._device_prop(mac, "Connected") == "false":
            break
        time.sleep(1)
    else:  # the old link would pass every check below without a reconnect
        sys.exit("reconnect FAIL: the old link never dropped")
    time.sleep(3)
    t = time.monotonic()
    c.connect(mac)
    why = None
    if not bt.is_connected(mac):
        why = "connect failed"
    elif not bt.wait_services_resolved(mac):
        why = "GATT services never resolved"
    else:
        took = time.monotonic() - t
        time.sleep(5)
        if not bt.is_connected(mac):
            why = "link dropped within 5 s of connecting"
        elif not bt.is_bonded(mac):
            why = "bond gone after the reconnect"
    if why:
        print(f"reconnect FAIL after {time.monotonic() - t:.1f}s: {why}")
    else:
        print(f"reconnect OK in {took:.1f}s")
    c.send(f"disconnect {mac}")
    time.sleep(2)
PY
}

# pytest SECS ARGS...: a quiet --no-flash run against the board, its failures and totals printed; returns pytest's rc.
pytest_q() {
  local secs=$1 out rc; shift
  out=$(timeout "$secs" "$PY" -m pytest -q -p no:cacheprovider -W ignore::DeprecationWarning \
    --board "$board" --no-flash --profile "$profile" --port "$url" --device-name "$name" "$@" 2>&1); rc=$?
  grep -E "^(FAILED|ERROR)|passed|failed|error" <<<"$out" | tail -6
  [ $rc -eq 124 ] && echo "timed out after ${secs}s"
  return $rc
}

failed=0 verdicts=()
for m in "${maps[@]}"; do
  board=${m%%=*} port=${m#*=}
  case $port in *://*) url=$port ;; *) url=rfc2217://localhost:$port ;; esac
  echo "== $board ($url, profile $profile)"
  if ! name=$(board_setup "$url"); then
    verdicts+=("FAIL  $board: console check failed"); failed=1; continue
  fi
  forget "$name"

  if [ "$profile" = sinput ]; then
    out=$(timeout 600 "$PY" -W ignore tester/sinput_hil.py "$url" "$name" --cycles 3 2>&1); rc=$?
    grep -E "GAPS|PASSED|FAILED|FAIL" <<<"$out" | tail -4
    forget "$name"
    if [ $rc -eq 0 ]; then verdicts+=("PASS  $board: sinput"); else verdicts+=("FAIL  $board: sinput rc=$rc"); failed=1; fi
    continue
  fi

  pytest_q 900
  suite_rc=$?
  forget "$name"
  ok=0
  for r in $(seq 1 "$rounds"); do
    # A round counts only if the old bond is really gone, the fresh pair passes, and the strict reconnect works.
    known_here "$name"; known=$?
    if [ $known -ne 1 ]; then
      if [ $known -eq 0 ]; then why="still known on this host after forgetting it"; else why="couldn't confirm the old bond is gone"; fi
      echo "   round $r: FAIL, $board $why"
      forget "$name"; continue
    fi
    pair_out=$(pytest_q 300 --repair -k connection); pair_rc=$?
    echo "   pair $r: $(tail -1 <<<"$pair_out")"
    if [ $pair_rc -ne 0 ]; then
      echo "   round $r: FAIL, fresh pair rc=$pair_rc"
      forget "$name"; continue
    fi
    res=$(reconnect "$name" 2>&1 | tail -1)
    echo "   $res"
    [[ $res == "reconnect OK"* ]] && ok=$((ok + 1))
    forget "$name"
  done
  v="suite rc=$suite_rc, reconnect $ok/$rounds"
  if [ $suite_rc -eq 0 ] && [ $ok -eq "$rounds" ]; then verdicts+=("PASS  $board: $v"); else verdicts+=("FAIL  $board: $v"); failed=1; fi
done

echo "== summary"
printf '%s\n' "${verdicts[@]}"
exit $failed
