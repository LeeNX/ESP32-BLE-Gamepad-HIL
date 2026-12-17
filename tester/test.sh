#!/usr/bin/env bash
# TESTER role: flash one firmware bundle and run the BLE HID suite against it.
# Needs only esptool + the pytest deps (tester/requirements.txt) -- no PlatformIO.
#
#   tester/test.sh bundles/esp32dev-default-4410936/
#   tester/test.sh <bundle> --no-flash -k buttons        # extra args pass to pytest
#   tester/test.sh <bundle> --bench                       # + latency/throughput sweep
#
# $HIL_TEST_PATH / $HIL_JUNIT_TAG: internal knobs test-all.sh --by-board uses to
# split one bundle into a serialized "phase 1" (flash+pair+test_connection.py)
# and a parallel "phase 2" (everything else, --no-flash --no-pair) -- see its
# phase1_turn(). Unset for a normal solo run; behavior is then unchanged.
set -euo pipefail
cd "$(dirname "$0")/.."
REPO=$(pwd)
VENV=${HIL_VENV:-$HOME/.venvs/hil}
# shellcheck source=tester/rig-lock.sh
source "$REPO/tester/rig-lock.sh"

BUNDLE=${1:?usage: tester/test.sh <bundle_dir> [pytest args]}
shift || true
BUNDLE=$(cd "$BUNDLE" && pwd)

read -r BOARD PROFILE < <(python3 -c "import json;m=json.load(open('$BUNDLE/manifest.json'));print(m['board'],m['profile'])")
PORT=$(python3 host/hil/config.py "board.$BOARD.port")
# flash_port defaults to port; esp32-c3 with an external UART bridge flashes on
# its native USB and talks on the bridge (docs/boards.md "ESP32-C3 serial bridge").
FLASH_PORT=$(python3 host/hil/config.py "board.$BOARD.flash_port")
[[ -n "$FLASH_PORT" ]] || FLASH_PORT=$PORT

ts() { date +%H:%M:%S; }
say() { echo "== [$(ts)] $*"; }
load_now() { cut -d' ' -f1-3 /proc/loadavg 2>/dev/null || echo "?"; }

# append_verdict <line> -- append to results/run-verdicts.md under a flock.
# --by-board runs multiple lanes (multiple test.sh processes) concurrently,
# all appending here; on its own that's fine (O_APPEND is atomic per write),
# but tester/test-all.sh's strip_stale_fail_verdicts does a read-filter-
# rewrite of the whole file on a passing retry, which is NOT safe against a
# concurrent append landing between its read and its write -- that append
# would be silently lost when the rewrite's stale copy overwrites it. Share
# this same lock with that function so the two can never interleave.
# Best-effort: a stuck lock still appends (falls back to plain >>) rather
# than hanging or (under this script's `set -e`) aborting the run.
append_verdict() {
  mkdir -p results
  ( flock -w 10 209 || true
    printf '%s\n' "- $1" >> results/run-verdicts.md
  ) 209>results/run-verdicts.md.lock
}

say "tester board=$BOARD profile=$PROFILE port=$PORT flash_port=$FLASH_PORT  load $(load_now)"
say "bundle $(basename "$BUNDLE")"

# Skip (not fail) a board this tester doesn't have wired / has disabled -- lets
# CI build the full matrix but run only what's attached. See host/hil/detect.py.
if ! why=$(PYTHONPATH=host python3 -m hil.detect --check "$BOARD" 2>&1); then
  line="SKIP  $BOARD/$PROFILE  ($why)"
  say "$line"
  append_verdict "$line"
  exit 0
fi

FLASH=1
BENCH=0
LOCK_ARGS=()
PYTEST_EXTRA=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --) shift; continue ;;              # tolerate a `-- <pytest args>` separator
    --wait) LOCK_ARGS=(--wait "$2"); shift 2; continue ;;
    --no-wait) LOCK_ARGS=(--no-wait); shift; continue ;;
    --no-flash) FLASH=0 ;;
    --bench) BENCH=1 ;;
  esac
  PYTEST_EXTRA+=("$1")
  shift
done

# one physical rig -- wait for any other run (CI or local) to finish first.
# No-op when already under a batch lock (tester/test-all.sh, CI). See rig-lock.sh.
what="test.sh $BOARD/$PROFILE"; [[ $BENCH == 1 ]] && what="$what --bench"
export HIL_RUN_WHAT="${HIL_RUN_WHAT:-$what}"
rig_lock_acquire "${LOCK_ARGS[@]}" || exit $?

mkdir -p results
# Every flash of the run -- this script's, conftest.py's (pytest flashes the bundle again), a retry's -- appended to one
# log for the summary's flash totals (hil.summarize).
export HIL_FLASH_LOG="${HIL_FLASH_LOG:-$PWD/results/flash-log.jsonl}"
flash_elapsed=0
if [[ $FLASH == 1 ]]; then
  say "flash (esptool)"
  flash_start=$(date +%s)
  # --console-port: a multi-slot board whose slots already hold this app switches over the console -- no esptool.
  # HIL_FLASH_RECORD: what flash.py did (slot, action, bytes written), for the run summary (hil.summarize).
  HIL_FLASH_RECORD="results/flash-${BOARD}-${PROFILE}.json" \
    "$VENV/bin/python" tester/flash.py "$BUNDLE" --port "$FLASH_PORT" --console-port "$PORT"
  flash_elapsed=$(( $(date +%s) - flash_start ))
fi
# Overwritten every attempt -- test-all.sh's retry_run reads these right after
# each attempt (this one and any retry) to fold flash + wasted-attempt pytest
# time into results/overhead-<board>-<profile>.txt, since neither ever lands
# in the final junit (summarize.py's "wall time" column; see its docstring).
echo "$flash_elapsed" > "results/flash-seconds-${BOARD}-${PROFILE}.txt"

STAMP=$(date +%Y%m%d-%H%M%S)
tag="${BOARD}-${PROFILE}-${STAMP}"
# junit is keyed by board/profile only (no stamp): a retry of the same bundle
# must *overwrite* the failed attempt so the CI report step (dorny/test-reporter,
# globs junit-*.xml, fail-on-error) sees one current result per profile, not a
# stale failure from attempt 1. log/summary stay stamped -- history, and they
# don't feed the reporter.
xml="results/junit-${BOARD}-${PROFILE}${HIL_JUNIT_TAG:+.$HIL_JUNIT_TAG}.xml"
log="results/log-${tag}.txt"
rc=0

say "pytest  (this streams; pairing takes ~20s, --bench adds several minutes)"
[[ $BENCH == 1 ]] && say "  bench sweep enabled -- latency + throughput, ~5-8 min"
start=$(date +%s)
since_iso=$(date -Iseconds)
PYTHONPATH=host "$VENV/bin/python" -m hil.sysinfo \
  > "results/health-before-${tag}.json" 2>/dev/null || true
# Pin rootdir/ini: --bundle is an absolute path outside the repo and pytest's
# first-pass arg parse treats it as a positional test path -> rootdir discovery
# would never find this pytest.ini and conftest.py would not load.
"$VENV/bin/pytest" -c "$REPO/pytest.ini" --rootdir "$REPO" "${HIL_TEST_PATH:-$REPO/host/tests}" \
  --bundle "$BUNDLE" --board "$BOARD" --profile "$PROFILE" \
  --junit-xml="$xml" "${PYTEST_EXTRA[@]}" 2>&1 | tee "$log" || rc=$?
elapsed=$(( $(date +%s) - start ))
echo "$elapsed" > "results/pytest-seconds-${BOARD}-${PROFILE}.txt"
PYTHONPATH=host "$VENV/bin/python" -m hil.sysinfo --dynamic-only \
  > "results/health-after-${tag}.json" 2>/dev/null || true
# best-effort: needs persistent journald storage + a readable journal (see
# hil-rig-usb-bus-crash-sep11 memory) -- silently empty otherwise, non-fatal.
journalctl --since "$since_iso" --no-pager 2>/dev/null \
  | grep -aiE 'dwc_otg|ftdi_sio|usb[0-9].*(reset|error)|bluetoothd|hci[0-9]' \
  > "results/usb-bt-${tag}.txt" || true

"$VENV/bin/python" host/hil/summarize.py "$xml" --out "results/summary-${tag}.md" >/dev/null || true
cp "results/summary-${tag}.md" results/summary.md 2>/dev/null || true

if ls results/bench-*.json >/dev/null 2>&1; then
  PYTHONPATH=host "$VENV/bin/python" -m hil.charts results/ || true
  [[ -f results/bench-table.md ]] && { echo; cat results/bench-table.md; } >> results/summary.md
fi

# one-line verdict, echoed and appended to a cumulative results/summary.md header
verdict=$(grep -oE '[0-9]+ (passed|failed|error|xfailed|skipped)[^,]*' "$log" | paste -sd', ' - || true)
mark=$([[ $rc == 0 ]] && echo "PASS" || echo "FAIL")
line="$mark  $BOARD/$PROFILE  ${verdict:-no summary}  (${elapsed}s, load $(load_now))"
say "$line"
append_verdict "$line"

exit $rc
