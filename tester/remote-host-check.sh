#!/usr/bin/env bash
# remote-host-check.sh -- test the rig's boards from a second BLE host (docs/remote-ble-host.md).
#
# Runs on the remote host (the BLE central under test), from a checkout of this repo, while the rig serves the
# boards' consoles with tester/rfc2217_serve.py and an ssh tunnel forwards them to localhost here. The boards
# must already be flashed with --profile on the rig; nothing is flashed from here.
#
#   tester/remote-host-check.sh [--profile P] [--rounds N] [--results DIR] BOARD=PORT [BOARD=PORT ...]
#
#   BOARD=PORT    a board name and its forwarded TCP port (esp32dev=4001), or BOARD=rfc2217://host:port
#   --profile P   the profile the boards run (default maxfeat). With "sinput", runs tester/sinput_hil.py
#                 (needs the hid-sinput driver loaded) instead of the suite and the reconnect rounds.
#   --rounds N    fresh-pair + kept-bond-reconnect rounds per board (default 3; 0 skips them)
#   --results DIR also write DIR/junit-<board>-<profile>.xml (the suite, plus one test_reconnect case per round,
#                 or one test_sinput case) and append the verdict lines to DIR/remote-verdicts.md, for CI's report
#                 (tester/ci-arm64.sh). A board whose console check fails gets a one-case failing junit.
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

profile=maxfeat rounds=3 results='' maps=()
while [ $# -gt 0 ]; do
  case $1 in
    --profile) profile=$2; shift 2 ;;
    --rounds) rounds=$2; shift 2 ;;
    --results) results=$2; shift 2 ;;
    -h|--help) sed -n '2,22p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *=*) maps+=("$1"); shift ;;
    *) echo "remote-host-check: unexpected argument: $1" >&2; exit 2 ;;
  esac
done
[ ${#maps[@]} -gt 0 ] || { echo "remote-host-check: no BOARD=PORT given (see --help)" >&2; exit 2; }
[ -x "$PY" ] || { echo "remote-host-check: no python at $PY (set HIL_VENV or HIL_PY)" >&2; exit 2; }
if [ -n "$results" ]; then
  mkdir -p "$results" || exit 2
  results=$(cd "$results" && pwd)
fi

# junit CLASSNAME NAME [--failure MSG | --skipped MSG] [--time S]: one case into this board's junit (--results only).
junit() {
  [ -n "$results" ] || return 0
  "$PY" -m hil.junit_add "$results/junit-$board-$profile.xml" "$@" || echo "   (junit write failed)" >&2
}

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
# A name stored on the board (`NAME`, hil/identity.py) is cleared here, before reading it: the suite's setup clears it
# anyway (no ble_name on a remote host), which would leave the reconnect rounds pairing by a name nobody advertises.
if "stored=1" in ask("IDENT?"):
    ask("NAME -")
    time.sleep(3)
    s.reset_input_buffer()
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

# Reconnect with the bond the last pairing left, strictly: drop the link, then connect with the stored keys --
# no pairing (ensure_paired would fall back to it) -- and the link must still be up 5 s after GATT resolves (a
# failed encryption drops it within seconds). Prints "reconnect OK in Ns[, after N connect retries (...)]" or
# "reconnect FAIL ...", with bluetoothctl's error on a failed connect.
#
# A failed connect is retried up to CONNECT_RETRIES times. On the Pi 3B+ 17-20% of connections never get
# established (HCI 0x3e, with either adapter), so one attempt failed rounds on link setup alone; every host
# retries those. The retry can't be limited to 0x3e: the Pi's BlueZ 5.82 reports it and a dropped link alike
# (le-connection-abort-by-local) and has no Device1.Disconnected signal. A failure that repeats -- the
# encryption collision this test exists for (ESP32-BLE-Gamepad #362) -- still fails all attempts, and every
# retry and its error is in the verdict, so an occasional one stays visible. Everything after the link is up
# (GATT, the 5 s hold, the bond) gets no retry.
#
# The board's advertising RSSI on this host goes to results/rssi-<board>-<profile>.csv (hil/rssilog.py) before every
# connect attempt and after the disconnect, when --results is given.
reconnect() {
  timeout 150 "$PY" -W ignore - "$1" "${results:+$results/rssi-$board-$profile.csv}" "$board" "$profile" <<'PY'
import sys, time
from hil import bluetooth as bt
from hil.rssilog import RssiLog
CONNECT_RETRIES = 2
name, rssi_csv, board, profile = sys.argv[1:5]
mac = next((m for m, n in bt.known_devices().items() if n == name or n.startswith(name + " ")), None)
if mac is None or not bt.is_bonded(mac):
    sys.exit("reconnect FAIL: no bond left by the pairing")
if rssi_csv:
    bt.rssi_recorder = RssiLog(rssi_csv, board, profile, bt.adapter()[1])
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
    t = time.monotonic()
    c.note_rssi_after_disconnect(mac)
    time.sleep(max(0.0, 3 - (time.monotonic() - t)))  # the same 3 s settle as before the RSSI reading
    t = time.monotonic()
    rssi0 = c.rssi_secs  # each connect attempt's RSSI reading isn't reconnect time: left out of the figures below
    why, errs = None, []
    while True:
        err = c.connect_error(mac)
        if err is None and bt.is_connected(mac):
            break
        if err is None:  # bluetoothctl said it connected, but the link isn't up
            err = "not connected"
        else:
            err = err.removeprefix("Failed to connect: ").removeprefix("org.bluez.Error.Failed ")
            err = err or "no reply from bluetoothctl"
        if len(errs) < CONNECT_RETRIES:
            errs.append(err)
            time.sleep(2)
            continue
        why = f"connect failed ({err})"
        break
    if why is None:
        if not bt.wait_services_resolved(mac):
            why = "GATT services never resolved"
        else:
            took = time.monotonic() - t - (c.rssi_secs - rssi0)
            time.sleep(5)
            if not bt.is_connected(mac):
                why = "link dropped within 5 s of connecting"
            elif not bt.is_bonded(mac):
                why = "bond gone after the reconnect"
    note = f", after {len(errs)} connect retr{'y' if len(errs) == 1 else 'ies'} ({'; '.join(errs)})" if errs else ""
    if why:
        print(f"reconnect FAIL after {time.monotonic() - t - (c.rssi_secs - rssi0):.1f}s: {why}{note}")
    else:
        print(f"reconnect OK in {took:.1f}s{note}")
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
  [ -n "$results" ] && rm -f "$results/junit-$board-$profile.xml"
  if ! name=$(board_setup "$url"); then
    junit test_remote_host console --failure "console check failed at $url (no reply, wrong profile, or CLEARBONDS refused)"
    verdicts+=("FAIL  $board: console check failed"); failed=1; continue
  fi
  forget "$name"

  if [ "$profile" = sinput ]; then
    t0=$SECONDS
    out=$(timeout 600 "$PY" -W ignore tester/sinput_hil.py "$url" "$name" --cycles 3 2>&1); rc=$?
    grep -E "GAPS|PASSED|FAILED|FAIL" <<<"$out" | tail -4
    [ -n "$results" ] && printf '%s\n' "$out" > "$results/sinput-$board.log"
    forget "$name"
    if [ $rc -eq 0 ]; then
      junit test_sinput sinput_hil --time $((SECONDS - t0))
      verdicts+=("PASS  $board: sinput")
    else
      why=$(grep -E "^FAIL " <<<"$out" | head -3 | tr '\n' ' ')
      junit test_sinput sinput_hil --time $((SECONDS - t0)) --failure "sinput_hil.py rc=$rc${why:+: $why}"
      verdicts+=("FAIL  $board: sinput rc=$rc"); failed=1
    fi
    continue
  fi

  junit_args=()
  [ -n "$results" ] && junit_args=(--junit-xml="$results/junit-$board-$profile.xml")
  pytest_q 900 "${junit_args[@]}"
  suite_rc=$?
  # a suite that died before pytest wrote its junit (timeout, crash) still needs a red row
  if [ -n "$results" ] && [ $suite_rc -ne 0 ] && [ ! -s "$results/junit-$board-$profile.xml" ]; then
    junit test_remote_host suite --failure "pytest rc=$suite_rc and no junit (timed out or crashed)"
  fi
  forget "$name"
  ok=0
  for r in $(seq 1 "$rounds"); do
    # A round counts only if the old bond is really gone, the fresh pair passes, and the strict reconnect works.
    known_here "$name"; known=$?
    if [ $known -ne 1 ]; then
      if [ $known -eq 0 ]; then why="still known on this host after forgetting it"; else why="couldn't confirm the old bond is gone"; fi
      echo "   round $r: FAIL, $board $why"
      junit test_reconnect "round_$r" --failure "$why"
      forget "$name"; continue
    fi
    pair_out=$(pytest_q 300 --repair -k connection); pair_rc=$?
    echo "   pair $r: $(tail -1 <<<"$pair_out")"
    if [ $pair_rc -ne 0 ]; then
      echo "   round $r: FAIL, fresh pair rc=$pair_rc"
      junit test_reconnect "round_$r" --failure "fresh pair failed (pytest -k connection --repair rc=$pair_rc)"
      forget "$name"; continue
    fi
    res=$(reconnect "$name" 2>&1 | tail -1)
    echo "   $res"
    if [[ $res == "reconnect OK in "* ]]; then
      ok=$((ok + 1))
      took=${res#reconnect OK in }
      junit test_reconnect "round_$r" --time "${took%%s*}"
    else
      junit test_reconnect "round_$r" --failure "${res:-reconnect gave no verdict}"
    fi
    forget "$name"
  done
  v="suite rc=$suite_rc, reconnect $ok/$rounds"
  if [ $suite_rc -eq 0 ] && [ $ok -eq "$rounds" ]; then verdicts+=("PASS  $board: $v"); else verdicts+=("FAIL  $board: $v"); failed=1; fi
done

echo "== summary"
printf '%s\n' "${verdicts[@]}"
if [ -n "$results" ]; then
  { echo "## remote $(hostname) profile=$profile rounds=$rounds $(date -u +%FT%TZ)"; printf '%s\n' "${verdicts[@]}"; } \
    >> "$results/remote-verdicts.md"
fi
exit $failed
