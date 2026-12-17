#!/usr/bin/env bash
# TESTER role: flash + test every bundle in $HIL_BUNDLE_DIR (default ~/hil-bundles),
# retrying a failed bundle up to $HIL_RETRY_COUNT times (default 3; override
# with e.g. HIL_RETRY_COUNT=1). Each retry waits $HIL_RETRY_PAUSE seconds
# (default 15; override with e.g. HIL_RETRY_PAUSE=5) before trying again, and
# that pause doubles after every retry (15s, 30s, 60s, ... by default). Args
# here pass to tester/test.sh; $HIL_TEST_FILTER (if set) is added as a single
# `pytest -k <expr>` for a focused run.
#
#   tester/test-all.sh --bench
#   HIL_BUNDLE_DIR=/tmp/bundles tester/test-all.sh -k buttons
#   HIL_TEST_FILTER='battery or descriptor' tester/test-all.sh --bench   # focused (what CI does)
#   tester/test-all.sh --by-board          # one lane per board, in parallel (functional only)
#   HIL_RETRY_COUNT=0 tester/test-all.sh   # no retries -- fail on the first bad attempt
#
# $HIL_BUNDLE_STAGE: a dir the caller rsync'd bundles into. It is swapped into
# $HIL_BUNDLE_DIR *under the rig lock* -- an unlocked `rsync --delete` straight
# to ~/hil-bundles races a concurrent run (CI vs a local scripts/hil.sh) that
# does the same. Stage to a private dir, hand us the path, we swap atomically.
#
# --by-board runs the boards concurrently -- each lane loops its own profiles
# sequentially -- for ~3x on a 3-board rig. Timing-insensitive checks only: it
# refuses --bench, which must stay sequential + solo. Lane output goes to
# results/lane-<board>.log, tailed live (headered by file as lanes interleave)
# so a caller streaming this script's stdout (e.g. CI over ssh) isn't silent
# for the whole run, and replayed in full, in order, at the end.
#
# Pairing is adapter-global (one BT radio on the rig), so a lane mid-pairing
# can't share airtime with another lane's already-connected, actively-
# transmitting link -- a flock around just the `pair` call (conftest.py's
# pair.lock) isn't enough, since it doesn't stop an *already-paired* lane's
# traffic from starving a *different* lane's fresh pairing attempt (seen
# live: esp32s3 failed 51 tests mid-pair while esp32dev was mid-suite on the
# same adapter). So each bundle now runs in two phases: phase1_turn() takes
# the rig's BT radio one board at a time for flash+pair+test_connection.py
# (the quick "is this board alive" smoke check), and no lane starts its
# phase-2 (the rest of the suite, parallel as before) until every board has
# finished phase 1 for that profile round.
#
# Takes the rig lock once for the whole batch (no-op if the caller -- CI, or
# `tester/rig-lock.sh -- tester/test-all.sh` -- already holds it).
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
# shellcheck source=tester/rig-lock.sh
source tester/rig-lock.sh
rig_lock_acquire || exit $?
BATCH_START=$(date +%s)  # summarize_all() below turns this into results/run-seconds.txt

# swap staged bundles into place, now that we hold the lock
BUNDLE_DIR=${HIL_BUNDLE_DIR:-$HOME/hil-bundles}
if [ -n "${HIL_BUNDLE_STAGE:-}" ] && [ -d "$HIL_BUNDLE_STAGE" ] \
   && [ "$HIL_BUNDLE_STAGE" != "$BUNDLE_DIR" ]; then
  echo "== staging bundles: $HIL_BUNDLE_STAGE -> $BUNDLE_DIR"
  rm -rf "$BUNDLE_DIR"
  mv "$HIL_BUNDLE_STAGE" "$BUNDLE_DIR"
fi

BY_BOARD=0
rest=()
for a in "$@"; do
  case "$a" in
    --by-board) BY_BOARD=1 ;;
    *) rest+=("$a") ;;
  esac
done
set -- ${rest[@]+"${rest[@]}"}

kargs=()
[ -n "${HIL_TEST_FILTER:-}" ] && kargs=(-k "$HIL_TEST_FILTER")
trc=0
PY=$(command -v python3 || echo "${HIL_VENV:-$HOME/.venvs/hil}/bin/python")

# retry knobs, fixed for the whole run -- see the header comment for the
# defaults and how to override them. Validated as non-negative integers: a
# bad override (negative, empty, non-numeric) would otherwise reach `sleep`,
# `[ -lt ]`, or arithmetic below and fail confusingly (or, for a negative
# count, silently behave like 0 retries instead of erroring).
HIL_RETRY_COUNT=${HIL_RETRY_COUNT:-3}
HIL_RETRY_PAUSE=${HIL_RETRY_PAUSE:-15}
for _v in HIL_RETRY_COUNT HIL_RETRY_PAUSE; do
  case "${!_v}" in
    ''|*[!0-9]*)
      echo "test-all.sh: \$$_v must be a non-negative integer (got '${!_v}')" >&2
      exit 2
      ;;
  esac
done
unset _v

# pytest.exit()'s returncode for a firmware/bundle libsha MISMATCH (conftest.py
# dut fixture, --bench only) -- keep in sync with conftest.py's
# HIL_MISMATCH_EXIT. retry_run below checks for exactly this to stop
# immediately: a reflash retry can't fix "we're testing the wrong build", so
# retrying would just burn the full backoff budget for nothing.
HIL_MISMATCH_RC=90

# Total seconds retry_run will sleep across all of $HIL_RETRY_COUNT retries
# (the doubling-pause series: pause, pause*2, pause*4, ...) -- used below to
# budget --by-board's phase-1 barrier/mutex timeouts so they scale with these
# knobs instead of assuming a fixed retry count/pause.
HIL_RETRY_PAUSE_SUM=0
_p=$HIL_RETRY_PAUSE
_n=$HIL_RETRY_COUNT
while [ "$_n" -gt 0 ]; do
  HIL_RETRY_PAUSE_SUM=$((HIL_RETRY_PAUSE_SUM + _p))
  _p=$((_p * 2))
  _n=$((_n - 1))
done
unset _p _n

# Seconds one board's worst case (the initial attempt plus every retry) can
# take -- phase1_turn's per-board mutex-hold budget, as opposed to
# round_barrier's fleet-wide one below (which multiplies this by board
# count). 180s/attempt, not the ~85s a normal attempt takes: round_barrier's
# comment documents a *retried* phase1 attempt taking ~180s live, and every
# attempt but the first here is a retry.
HIL_RETRY_ATTEMPT_BUDGET=$(( 180 * (1 + HIL_RETRY_COUNT) + HIL_RETRY_PAUSE_SUM ))

ts() { date +%H:%M:%S; }

# Bundle dirs are <board>-<profile>-<sha>; board names carry no dash (all
# current ones: esp32c3/esp32dev/esp32s3), but profile names might (see
# summarize.py's _bundle(), which already accounts for a "signed-axes"-style
# profile) -- so bundle_profile strips the leading "<board>-" and the
# trailing "-<sha>" (a git short hash, itself always dash-free) rather than
# just taking the 2nd dash-separated field, which would silently truncate a
# dashed profile (and every consumer of $round below, junit filenames
# included) to its first component.
bundle_board() { basename "$1" | cut -d- -f1; }
bundle_profile() {
  local name
  name=$(basename "$1")
  name=${name#*-}
  printf '%s\n' "${name%-*}"
}

all_bundles() {
  local b
  for b in "$BUNDLE_DIR"/*/; do
    [ -f "$b/manifest.json" ] && printf '%s\n' "${b%/}"
  done
}

# record_retry <bundle> <n> -- note that <bundle> needed <n> extra attempt(s)
# this run, in results/retries-<board>-<profile>.txt (read by summarize.py's
# "retries" column). A board that's slower than its neighbors is often just a
# board that had to retry -- a flaky pairing or a dropped byte on the C3/S3
# UART bridge (docs/benchmarking.md "Rig note") -- and that's invisible in the final junit
# (a retry's failed first attempt isn't in it) unless something records it
# separately. Accumulates across phase1 and phase2 within one run; callers
# don't need to know the other phase's count.
record_retry() {
  local bundle=$1 n=$2
  [ "$n" -gt 0 ] || return 0
  local file
  file="results/retries-$(bundle_board "$bundle")-$(bundle_profile "$bundle").txt"
  local cur=0
  [ -f "$file" ] && cur=$(cat "$file" 2>/dev/null || echo 0)
  mkdir -p results
  echo $(( cur + n )) > "$file"
}

# record_overhead <bundle> <seconds> -- add <seconds> of rig time that will
# never show up in <bundle>'s final junit (flash, a failed attempt's pytest
# run, or a retry's backoff sleep) to results/overhead-<board>-<profile>.txt,
# read by summarize.py's "wall time" column (test time + this). Same
# accumulate-across-the-run shape as record_retry, and for the same reason:
# a bundle can pick up overhead from both phase1 and phase2 (--by-board) or
# multiple retries within one run, and callers don't track a running total.
record_overhead() {
  local bundle=$1 secs=${2:-0}
  case "$secs" in ''|*[!0-9]*) return 0 ;; esac
  [ "$secs" -gt 0 ] || return 0
  local file
  file="results/overhead-$(bundle_board "$bundle")-$(bundle_profile "$bundle").txt"
  local cur=0
  [ -f "$file" ] && cur=$(cat "$file" 2>/dev/null || echo 0)
  mkdir -p results
  echo $(( cur + secs )) > "$file"
}

# _attempt_seconds <file> -- read a just-written per-attempt sidecar
# (results/flash-seconds-*.txt / pytest-seconds-*.txt, written fresh by
# test.sh on every attempt) or print 0 if it's missing/unreadable (e.g. the
# attempt never got far enough to write one).
_attempt_seconds() {
  cat "$1" 2>/dev/null || echo 0
}

# strip_stale_fail_verdicts <bundle> -- drop this run's own earlier FAIL
# line(s) for <bundle>'s board/profile from results/run-verdicts.md. Called
# once a retry finally passes: test.sh (unlike its junit, which it overwrites
# on purpose -- see test.sh's "junit is keyed by board/profile only" comment)
# always *appends* its one-line verdict, so a bundle that failed once and
# then passed on retry would otherwise leave both a FAIL and a PASS line in
# the report CI prints (.github/workflows/hil.yml cats run-verdicts.md
# verbatim) -- a human skimming it sees "FAIL" and assumes the run is red
# even though the final state, and the exit code, say it passed. Safe to
# unconditionally drop every matching FAIL line here: by the time a retry of
# *this* bundle can succeed, any earlier FAIL line with the same board/profile
# in this run's file can only be this bundle's own prior attempt(s) -- phase1
# must have already passed before phase2 (test_bundle) ever runs for it, and
# phase1 itself only reaches its own retry-success path the same way.
strip_stale_fail_verdicts() {
  local bundle=$1 f=results/run-verdicts.md
  [ -f "$f" ] || return 0
  local key rc
  key="- FAIL  $(bundle_board "$bundle")/$(bundle_profile "$bundle")  "
  # Locked (same lock file as tester/test.sh's append_verdict): this is a
  # read-the-whole-file-then-replace-it operation, not an append, so without
  # the lock it can race a concurrent --by-board lane's test.sh appending its
  # own verdict here -- this read a snapshot before that append landed, so
  # the mv below would silently overwrite (lose) that sibling lane's line.
  # -w 30, not indefinite: a stuck lock should degrade to "left the stale
  # FAIL in place" (still correct, just noisier), never hang the retry.
  (
    flock -w 30 209 || exit 0
    # -e, not a bare "$key": the pattern itself starts with "-" (the
    # markdown bullet), which some greps -- ugrep among them -- parse as an
    # option rather than a literal pattern without -e, erroring out (rc 2)
    # rather than matching. Only mv the filtered copy over the original on
    # rc 0/1 (normal "removed some/no lines"); on any other rc, grep
    # errored, so leave the real file untouched rather than risk clobbering
    # it with a bad/empty tmp.
    grep -vF -e "$key" "$f" > "$f.tmp" 2>/dev/null
    rc=$?
    [ "$rc" -le 1 ] && mv "$f.tmp" "$f" 2>/dev/null
    rm -f "$f.tmp" 2>/dev/null
  ) 209>"$f.lock"
  return 0
}

# recover_adapter -- restart BlueZ (host/hil/bluetooth.py's restart_adapter())
# before a retry attempt. Only ever call this from a context that owns the
# rig's one BT radio exclusively right now: phase 1 (globally serialized by
# phase1_turn's flock -- see round_barrier's comment for why no phase 2
# traffic can be running during it) or a solo/sequential run. Never from
# --by-board's phase 2 (run_lane's test_bundle call): other lanes' boards are
# concurrently connected on that same shared adapter there, and restarting
# bluetoothd would drop every one of them -- the exact contention bug PR #34
# fixed. Best-effort: a failed restart here doesn't abort the retry -- the
# next attempt's own pairing (conftest.py's bt_mac) has its own one-shot
# restart-and-retry fallback if it hits a pairing RuntimeError.
recover_adapter() {
  echo "== [$(ts)] restarting bluetooth adapter before retry"
  PYTHONPATH=host "$PY" -m hil.bluetooth restart-adapter \
    || echo "== [$(ts)] adapter restart failed (continuing anyway)" >&2
}

# retry_run <bundle> [--recover] <cmd...> -- run <cmd...> (a test.sh
# invocation), retrying up to $HIL_RETRY_COUNT times (pausing
# $HIL_RETRY_PAUSE seconds, doubling each time) if it fails. Records each
# extra attempt via record_retry, and on an eventual pass, cleans up the
# stale FAIL verdict(s) it left behind. --recover also restarts the BT
# adapter before each retry (see recover_adapter) -- pass it only where doing
# so is safe (see recover_adapter's comment). A fresh MCU reboot on retry
# needs no separate step here: every <cmd...> this is ever called with
# reflashes (test.sh's default), and esptool resets the chip as part of that.
#
# $HIL_MISMATCH_RC (conftest.py's dut fixture, --bench only) short-circuits
# this immediately, before recording a retry, restarting the adapter, or
# sleeping: a libsha mismatch means this attempt tested the wrong firmware
# build, which a reflash-and-retry can't fix, so retrying would just burn the
# full backoff budget (up to $HIL_RETRY_PAUSE_SUM seconds of sleeping alone)
# for a result that was never going to change.
#
# Returns non-zero once every attempt (the first, plus all retries) has
# failed, or immediately on $HIL_MISMATCH_RC.
retry_run() {
  local bundle=$1; shift
  local recover=0
  if [ "${1:-}" = "--recover" ]; then recover=1; shift; fi
  # Sidecars test.sh overwrites fresh on every attempt -- read right after
  # each "$@" call below to fold that attempt's flash time (never in any
  # junit) and, for a failed attempt, its pytest time (only a *passing*
  # attempt's pytest time survives into the final junit) into this bundle's
  # overhead total. See record_overhead / test.sh's own comment.
  local flash_file pytest_file
  flash_file="results/flash-seconds-$(bundle_board "$bundle")-$(bundle_profile "$bundle").txt"
  pytest_file="results/pytest-seconds-$(bundle_board "$bundle")-$(bundle_profile "$bundle").txt"
  local rc=0
  "$@" || rc=$?
  record_overhead "$bundle" "$(_attempt_seconds "$flash_file")"
  [ "$rc" = 0 ] && return 0
  record_overhead "$bundle" "$(_attempt_seconds "$pytest_file")"
  if [ "$rc" = "$HIL_MISMATCH_RC" ]; then
    echo "== [$(ts)] $(basename "$bundle") firmware/bundle MISMATCH -- not retrying" >&2
    return "$rc"
  fi
  local max=$HIL_RETRY_COUNT pause=$HIL_RETRY_PAUSE n=0
  while [ "$n" -lt "$max" ]; do
    n=$((n + 1))
    record_retry "$bundle" 1
    echo "== [$(ts)] $(basename "$bundle") failed -- retry $n/$max in ${pause}s" >&2
    [ "$recover" = 1 ] && recover_adapter
    sleep "$pause"
    record_overhead "$bundle" "$pause"
    rc=0
    "$@" || rc=$?
    record_overhead "$bundle" "$(_attempt_seconds "$flash_file")"
    if [ "$rc" = 0 ]; then
      strip_stale_fail_verdicts "$bundle"
      return 0
    fi
    record_overhead "$bundle" "$(_attempt_seconds "$pytest_file")"
    if [ "$rc" = "$HIL_MISMATCH_RC" ]; then
      echo "== [$(ts)] $(basename "$bundle") firmware/bundle MISMATCH on retry -- not retrying further" >&2
      return "$rc"
    fi
    pause=$((pause * 2))
  done
  return 1
}

# one bundle, up to $HIL_RETRY_COUNT retries; returns non-zero once every
# attempt has failed. No adapter recovery -- also used for --by-board phase 2
# (run_lane), which must not touch the shared adapter (see recover_adapter).
test_bundle() {
  retry_run "$1" ./tester/test.sh "$1" "${@:2}" "${kargs[@]}"
}

# like test_bundle, but also restarts the BT adapter before each retry (see
# recover_adapter) -- only for callers that hold the adapter exclusively
# (the sequential/solo loop; never --by-board phase 2).
test_bundle_recoverable() {
  retry_run "$1" --recover ./tester/test.sh "$1" "${@:2}" "${kargs[@]}"
}

# roll every bundle's junit into results/summary.md and echo it (CI lifts this
# into the job summary; locally it's the at-a-glance board x profile matrix).
# Also drops results/run-seconds.txt -- this whole batch's own wall clock,
# from right after the rig lock to here -- so summarize.py can print it next
# to the bundles' own summed wall time (test + flash + retry overhead) as a
# sanity check. They won't match exactly: --by-board runs boards in parallel
# lanes, so the sum legitimately exceeds this batch total (see the flag
# summarize.py prints when it does); sequential mode should track closely.
summarize_all() {
  ls results/junit-*.xml >/dev/null 2>&1 || return 0
  echo $(( $(date +%s) - BATCH_START )) > results/run-seconds.txt
  echo
  "$PY" host/hil/summarize.py results/junit-*.xml --out results/summary.md \
    --run-seconds "$(cat results/run-seconds.txt)" 2>/dev/null || true
}

# --- by-board phase1: flash+pair+smoke, one board at a time, rig-wide ------
PHASE1_CACHE="${XDG_CACHE_HOME:-$HOME/.cache}/esp32-hil"
PHASE1_LOCK="$PHASE1_CACHE/byboard-phase1.lock"
PHASE1_ARRIVED="$PHASE1_CACHE/byboard-phase1-arrived"
CONN_TEST="$(pwd)/host/tests/test_connection.py"
HAVE_FLOCK=0
command -v flock >/dev/null 2>&1 && HAVE_FLOCK=1

# round_barrier <board> <key> -- record <board> as done with <key> (a
# "<round>.phase1" or "<round>.phase2" checkpoint), then block until every
# board in $sync_boards has reached the *same* key (or a timeout elapses).
# Record unconditionally, even from a board this tester doesn't have wired
# (its lane SKIPs every bundle instantly) -- but $sync_boards (unlike $boards)
# excludes those, so an unwired board's own barrier calls never have to
# out-wait real hardware; it just records and moves on. Without that split, a
# CHANGE-ME lane finishes phase1 near-instantly, sits waiting on the wired
# boards' real flash+pair, and gives up first -- failing the whole run on a
# timeout despite doing no actual test work (seen live: esp32c3 unwired,
# esp32dev/esp32s3's phase1 ran ~238s under the old 180s default).
#
# Both checkpoints matter: phase1's keeps any board from starting its heavy
# phase2 while another is still pairing; phase2's keeps a fast board from
# starting its *next* round's pairing while a slower board's phase2 is still
# generating live GATT traffic on the shared adapter -- without it, round
# N+1's phase1 could still overlap round N's phase2 on a different lane,
# which is the exact contention this whole scheme exists to remove.
#
# Returns 0 once every synced board has arrived, 1 on timeout -- callers must
# fail closed on 1 (skip phase 2 / stop the lane), not treat "gave up
# waiting" as "safe to proceed"; whoever we were waiting on may just be slow,
# not gone.
#
# The default timeout scales with ${#sync_boards[@]}, not a flat constant --
# phase1 is a one-board-at-a-time global mutex (see phase1_turn), so the
# longest any board waits for the round to clear grows with fleet size, and
# phase1_turn's own retries (retry_run: up to $HIL_RETRY_COUNT extra
# attempts, default 3, with a doubling $HIL_RETRY_PAUSE-second pause between
# them, default 15s) can push one board's turn well past a single normal
# attempt. A flat 300s (this scheme's original default) is only headroom for
# ~1-2 boards' worth of turns; seen live on a 3-board rig, back when a failed
# attempt got exactly one retry: esp32c3 (first to arrive) timed out at 300s
# just 5s before esp32dev's retried phase1 (~180s vs ~85s normal for the
# other boards) finished, failing the whole --by-board run despite 0 actual
# test failures across every board. So the per-board budget below folds in
# the worst case for *all* of this run's retries, not just one.
round_barrier() {
  local board=$1 key=$2
  local state="${PHASE1_ARRIVED}.${key}"
  ( flock -w 30 211 && printf '%s\n' "$board" >>"$state" ) 211>"${state}.lock" || true

  local default_timeout=$(( HIL_RETRY_ATTEMPT_BUDGET * ${#sync_boards[@]} ))
  [ "$default_timeout" -lt 300 ] && default_timeout=300
  local deadline=$((SECONDS + ${HIL_PHASE1_BARRIER_TIMEOUT:-$default_timeout}))
  while (( SECONDS < deadline )); do
    [ "$(sort -u "$state" 2>/dev/null | wc -l | tr -d ' ')" -ge "${#sync_boards[@]}" ] && return 0
    sleep 1
  done
  # Fail closed: a board that gave up waiting here must not be treated as
  # "clear to proceed" -- whoever we were waiting on may just be slow, not
  # gone, and could still be mid-pair (or mid-phase2 traffic) when the caller
  # acts on a zero return. Callers fold this into their own failure path.
  echo "== [$(ts)] barrier for $key timed out -- not clear to proceed" >&2
  return 1
}

# phase1_turn <board> <round> <bundle> -- flash+pair+test_connection.py for
# <bundle>, one board at a time across the whole rig (a flock, not just the
# conftest.py pair.lock -- see the --by-board header comment), retried like
# test_bundle (retry_run). Deliberately ignores $kargs/-k -- this smoke check
# always runs in full regardless of a focused run's filter. Note this sits
# inside the flock below, so its retries (pauses included) count against
# $HIL_PHASE1_MUTEX_TIMEOUT, not just $HIL_PHASE1_BARRIER_TIMEOUT -- its
# default is derived from $HIL_RETRY_COUNT/$HIL_RETRY_PAUSE
# ($HIL_RETRY_ATTEMPT_BUDGET, same per-board budget round_barrier uses) rather
# than a fixed number, so raising those doesn't silently make this timeout too
# small again -- see round_barrier's comment for the "seen live" failure this
# guards against.
phase1_turn() {
  local board=$1 round=$2 bundle=$3 rc=0
  mkdir -p "$PHASE1_CACHE"
  (
    flock -w "${HIL_PHASE1_MUTEX_TIMEOUT:-$HIL_RETRY_ATTEMPT_BUDGET}" 210 || exit 75
    # HIL_KEEP_LINK=1 -- phase 2 runs --no-pair (no BtCtl of its own, see the
    # --by-board header comment) and starts the moment this session ends, so
    # conftest.py's bt_mac must leave the link connected+trusted instead of
    # its normal end-of-session disconnect+untrust -- otherwise phase 2
    # inherits a dead link. (If the link drops anyway -- e.g. the adapter
    # resetting during another lane's pairing -- bt_mac's --no-pair path
    # reconnects the existing bond under pair.lock; it never re-pairs.)
    retry_run "$bundle" --recover env HIL_TEST_PATH="$CONN_TEST" HIL_JUNIT_TAG=phase1 \
      HIL_KEEP_LINK=1 ./tester/test.sh "$bundle"
  ) 210>"$PHASE1_LOCK" || rc=$?
  round_barrier "$board" "${round}.phase1" || rc=1
  return "$rc"
}

run_lane() {  # <board> <pytest-args...> ; loop its bundles. rc 1 on any failure.
  local board=$1 b lrc=0
  shift
  while IFS= read -r b; do
    [ "$(bundle_board "$b")" = "$board" ] || continue
    local round; round=$(bundle_profile "$b")
    local p1xml="results/junit-${board}-${round}.phase1.xml"
    local outxml="results/junit-${board}-${round}.xml"
    if phase1_turn "$board" "$round" "$b"; then
      test_bundle "$b" --no-flash --no-pair "--ignore=$CONN_TEST" "$@" || lrc=1
      "$PY" host/hil/junit_merge.py "$p1xml" "$outxml" "$outxml" 2>/dev/null || true
    else
      lrc=1
      cp -f "$p1xml" "$outxml" 2>/dev/null || true
    fi
    # the temp phase1 report is now folded into $outxml (or copied over it) --
    # drop it, or the junit-*.xml glob (summarize.py, dorny/test-reporter)
    # double-counts its cases as a spurious extra "<profile>.phase1" bundle.
    rm -f "$p1xml"
    # don't start the *next* round's phase1 (pairing) until every board has
    # also finished *this* round's phase2 -- see round_barrier's comment. A
    # timeout here means we can't be sure everyone's done generating traffic,
    # so stop this lane rather than risk this board's next pairing attempt
    # overlapping someone else's still-running phase 2.
    if ! round_barrier "$board" "${round}.phase2"; then
      lrc=1
      break
    fi
  done < <(all_bundles)
  return $lrc
}

# A prior --by-board run's temp phase-1 junit can outlive it (killed mid-run,
# or a bundle whose phase1_turn never got as far as test.sh -- e.g. the
# mutex itself timed out). run_lane's own rm -f only cleans up the bundle it
# just finished, so a stale one can (a) get `cp -f`'d in as if it were this
# run's result the next time that exact board/profile hits the same
# never-ran-test.sh path, or (b) just pollute summarize_all's junit-*.xml
# glob in ANY later run, by-board or sequential. Clear them unconditionally,
# before branching, so neither path inherits the other's leftovers. Same
# reasoning for the retries-*.txt sidecars record_retry writes -- a stale one
# would make this run's report claim a retry that actually happened last time.
mkdir -p results
rm -f results/junit-*.phase1.xml results/retries-*.txt \
      results/flash-seconds-*.txt results/pytest-seconds-*.txt results/overhead-*.txt \
      results/flash-*.json results/flash-log.jsonl

if [ "$BY_BOARD" = 1 ]; then
  for a in "$@"; do
    [ "$a" != "--bench" ] || {
      echo "test-all.sh: --by-board is functional-only; run --bench separately" >&2
      exit 2
    }
  done
  # Phase 1's one-board-at-a-time serialization (the whole point of this
  # scheme -- see round_barrier's comment) is a flock mutex; with no flock,
  # every lane would flash+pair concurrently, unprotected. Refuse rather than
  # silently run --by-board's multi-board case without its safety mechanism.
  [ "$HAVE_FLOCK" = 1 ] || {
    echo "test-all.sh: --by-board needs util-linux flock to serialize phase 1" \
      "(none found) -- install it, or run sequentially without --by-board" >&2
    exit 2
  }
  rm -f "$PHASE1_ARRIVED".* "$PHASE1_LOCK"  # stale barrier state from a previous run
  mapfile -t boards < <(all_bundles | while IFS= read -r b; do bundle_board "$b"; done | sort -u)
  [ "${#boards[@]}" -gt 0 ] || { echo "no bundles in $BUNDLE_DIR" >&2; exit 0; }
  # sync_boards: boards that are both bundled AND actually wired here -- the
  # set round_barrier waits for. A board with no port configured (CHANGE-ME)
  # still gets a lane (so its bundles report SKIP), but never makes the real
  # lanes wait on it, and never waits on them itself -- see round_barrier.
  mapfile -t present < <(PYTHONPATH=host "$PY" -m hil.detect --present | tr ' ' '\n')
  mapfile -t sync_boards < <(comm -12 <(printf '%s\n' "${boards[@]}" | sort -u) <(printf '%s\n' "${present[@]}" | sort -u))
  echo "== [$(ts)] by-board: ${boards[*]}  (one parallel lane each; syncing on: ${sync_boards[*]:-none})"
  pids=()
  lanefiles=()
  for board in "${boards[@]}"; do
    : > "results/lane-$board.log"  # exists before `tail -f` attaches below -- no race
    lanefiles+=("results/lane-$board.log")
  done
  # live-stream every lane as it runs -- otherwise a caller piping this
  # script's stdout straight through (CI over ssh) sees nothing for the whole
  # ~12 min run, only the final per-lane replay below. One `tail` watching
  # every lane file, not one `tail | sed` pipe per lane tagging its board:
  # tried that first, but a background pipeline's $! is only its *last*
  # stage, while bash still tracks the whole pipeline as a single job -- so
  # `wait`/`kill` on that PID blocks on (or leaves running) every other
  # stage too, and killing just `sed` left orphaned `tail -f`s running
  # forever. A single plain process sidesteps that; GNU tail already prints
  # a "==> file <==" header whenever it switches source, so lanes stay
  # distinguishable without sed.
  tail -n +1 -f "${lanefiles[@]}" 2>/dev/null &
  tailpid=$!
  # stop_lane_tail also has to run on an interrupted run (Ctrl-C locally, or
  # CI canceling the job), not just the normal post-wait cleanup below --
  # rig-lock.sh's EXIT trap (already installed by rig_lock_acquire, top of
  # this script) releases the rig lock and writes idle/rc status, but it
  # doesn't know about $tailpid, so an INT/TERM before we get there would
  # otherwise leave `tail -f` running as an orphan. `exit` at the end of
  # each handler below still runs that EXIT trap afterward, so lock cleanup
  # is unaffected.
  stop_lane_tail() { kill "$tailpid" 2>/dev/null || true; wait "$tailpid" 2>/dev/null || true; }
  trap 'stop_lane_tail; exit 130' INT
  trap 'stop_lane_tail; exit 143' TERM
  for board in "${boards[@]}"; do
    run_lane "$board" "$@" >> "results/lane-$board.log" 2>&1 &
    pids+=("$!")
  done
  for p in "${pids[@]}"; do
    wait "$p" || trc=1
  done
  # lanes are done -- nothing left to stream.
  stop_lane_tail
  for board in "${boards[@]}"; do
    echo "========== lane: $board =========="
    cat "results/lane-$board.log" 2>/dev/null || true
  done
  echo "== [$(ts)] by-board done (rc $trc)"
  summarize_all
  exit "$trc"
fi

while IFS= read -r b; do
  # retried up to $HIL_RETRY_COUNT times, restarting the BT adapter before
  # each retry (test_bundle_recoverable -- safe here: this loop is solo, no
  # concurrent lane shares the adapter, unlike --by-board's phase 2 above):
  # the C3/S3 external UART bridges drop a byte under load now and then
  # (docs/benchmarking.md "Rig note").
  test_bundle_recoverable "$b" "$@" || trc=$?
done < <(all_bundles)
summarize_all
exit "$trc"
