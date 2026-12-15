#!/usr/bin/env bash
# TESTER role: the observer matrix. Every rotation makes one board a Bluepad32 observer and the next two (in
# [matrix].boards order) gamepads; any further boards sit that rotation out. Each profile then runs two lanes:
#
#   BlueZ lane      gamepad A, observed by the Pi:   tester/test.sh (pytest suite) for minimal/maxbtn,
#                                                    tester/sinput_hil.py (hid-generic + sinput driver) for sinput,
#                                                    then tester/sdl3_compare.py (SDL3 HIDAPI vs evdev, report-only)
#   Bluepad32 lane  gamepad B, observed by the observer board: tester/bp32_hil.py --profile <p>
#
# Rotating the observer through every board means each board is observed by both BlueZ and Bluepad32, and each
# board runs Bluepad32 once (esp32: BR/EDR + BLE; esp32c3/esp32s3: BLE only). A board sitting a rotation out is
# reset first: it is the previous observer, and would otherwise keep its allow filter and bonds.
#
#   tester/test-matrix.sh                                   # all rotations, minimal maxfeat sinput
#   tester/test-matrix.sh --boards "esp32dev esp32c3 esp32s3 esp32dev2"   # default: [matrix].boards
#   tester/test-matrix.sh --rotations esp32c3 --profiles sinput
#   tester/test-matrix.sh --max-cells 1 --lanes serial      # ramp up: one cell, lanes one after the other
#   tester/test-matrix.sh --restore                         # finish with every board on its default bundle
#   HIL_SDL3=0 tester/test-matrix.sh ...                    # skip the sinput lane's SDL3 compare (below)
#
# Flash wear: a board is only written when it doesn't already hold the bundle (tester/flash.py verifies first),
# and boards are left on whatever they ran last unless --restore -- the next run (or CI's suite) flashes only
# what differs. A board's settings region (NVS: bonds) is wiped only when it changes firmware family (hil_runner
# <-> Bluepad32 observer, whose layouts differ) or on its first flash of the run -- not between hil_runner profiles,
# where it would drop a gamepad's bond the observer still holds.
#
# USB safety (the Pi 3B+'s one USB controller, shared with Ethernet, has wedged under parallel flashing):
# flashing is serialized (tester/flash.py's flash lock); the two lanes run one after the other by default
# (--lanes parallel overlaps them); and hil.usbhealth is checked before the run and after every flash and cell.
# On the first unhealthy check the run stops without restore-flashing -- reboot the host (bootstrap-watchdog.sh),
# then restore by hand or rerun.
#
# Bundles: the profile bundles <board>-<profile>-* (sinput ones under matrix/) and the observer bundles
# matrix/<board>-bp32obs-* (builder/build-observers.sh), the most recently built of each. Ends by dropping the
# HILpad BlueZ bonds, so the normal suite pairs fresh. Results go to results/matrix/ (one log per lane) and results/matrix-verdicts.md;
# each verdict line carries the lane's VERSIONS (kernel, sinput driver, firmware/library, Bluepad32 build).
set -u
cd "$(dirname "$0")/.." || exit 2
REPO=$(pwd)
# shellcheck source=tester/rig-lock.sh
source "$REPO/tester/rig-lock.sh"
rig_lock_acquire || exit $?

VENV=${HIL_VENV:-$HOME/.venvs/hil}
PY="$VENV/bin/python"
BUNDLE_DIR=${HIL_BUNDLE_DIR:-$HOME/hil-bundles}
BOARDS=()
ROTATIONS=()
PROFILES=(minimal maxfeat sinput)
LANES=serial
MAX_CELLS=0
RESTORE=0
while [[ $# -gt 0 ]]; do
  case $1 in
    --boards) read -r -a BOARDS <<<"$2"; shift 2 ;;
    --rotations) read -r -a ROTATIONS <<<"$2"; shift 2 ;;
    --profiles) read -r -a PROFILES <<<"$2"; shift 2 ;;
    --lanes) LANES=$2; shift 2 ;;
    --max-cells) MAX_CELLS=$2; shift 2 ;;
    --restore) RESTORE=1; shift ;;
    -h|--help) sed -n '2,36p' "$0"; exit 0 ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done

cfg() { python3 host/hil/config.py "$1"; }
port() { cfg "board.$1.port"; }
((${#BOARDS[@]})) || read -r -a BOARDS <<<"$(cfg matrix.boards)"
((${#BOARDS[@]})) || BOARDS=(esp32dev esp32c3 esp32s3)
((${#BOARDS[@]} >= 3)) || { echo "the matrix needs 3 or more boards, got: ${BOARDS[*]}" >&2; exit 2; }
((${#ROTATIONS[@]})) || ROTATIONS=("${BOARDS[@]}")
for r in "${ROTATIONS[@]}"; do
  [[ " ${BOARDS[*]} " == *" $r "* ]] || { echo "rotation $r is not one of the boards: ${BOARDS[*]}" >&2; exit 2; }
done
flash_port() { local p; p=$(cfg "board.$1.flash_port"); echo "${p:-$(port "$1")}"; }
# Most recently built (rsync keeps the build's mtime): names end in shas, so sorting them says nothing about age.
newest() {
  local d best=""
  for d in "$@"; do [[ -d $d && ( -z $best || $d -nt $best ) ]] && best=$d; done
  [[ -n $best ]] && echo "$best"
}
bundle() {  # <board> <profile>
  if [[ $2 == sinput || $2 == bp32obs ]]; then newest "$BUNDLE_DIR/matrix/$1-$2"-*; else newest "$BUNDLE_DIR/$1-$2"-*; fi
}
# Boards flashed over native USB (USB-Serial/JTAG) re-enumerate after the reset: give that time to settle (and
# any dwc_otg warnings it causes time to land) before the next health check counts them.
# flash.py skips a board that already holds the bundle. The settings region (NVS: BLE bonds) is wiped only when
# a board changes firmware family (hil_runner <-> Bluepad32 observer, whose layouts differ) or on its first flash of
# the run (state unknown) -- not between hil_runner profiles: wiping a gamepad's bond while the observer keeps its
# copy leaves the observer reconnecting with a stale key, and the gamepad never comes up.
# A failed flash stops the run: the next cell would test the old firmware.
# Multi-slot boards (tester/flash.py's default): an app already in a slot is switched to over the console (--console-port)
# -- no esptool, no native-USB reset; SLOT[<board>] keeps "<slot>:<action>" of its last flash for the verdict lines.
declare -A FAMILY=() SLOT=()
flash() {  # <board> <bundle>
  local out rc fam wipe=()
  fam=$([[ $2 == *-bp32obs-* ]] && echo observer || echo runner)
  [[ ${FAMILY[$1]:-} != "$fam" ]] && wipe=(--wipe-settings)
  out=$(HIL_FLASH_LOG="$OUT/flash-log.jsonl" \
    "$PY" tester/flash.py "$2" --port "$(flash_port "$1")" --console-port "$(port "$1")" "${wipe[@]}" 2>&1)
  rc=$?
  grep '^flash:' <<<"$out" | tail -1
  if ((rc != 0)); then
    tail -5 <<<"$out" >&2
    echo "ABORT at flash $1: tester/flash.py rc=$rc" | tee -a "$VERDICTS"
    printf '%s\n' "${summary[@]}"
    exit 3
  fi
  FAMILY[$1]=$fam
  read -r _ slot action _ < <(grep '^flash-slot:' <<<"$out" | tail -1)
  SLOT[$1]="${slot:--}:${action:-?}"
  # Every path resets the chip (esptool, or BOOT's restart after a console switch), so a native-USB port
  # re-enumerates: settle before the next health check.
  [[ -n $(cfg "board.$1.flash_port") ]] && sleep 5
  return 0
}
health() { PYTHONPATH=host python3 -m hil.usbhealth "${@:-check}"; }
# Restart a board, like bp32_hil.py resets the observer: through its native USB when it has one, else RTS -> EN on its
# console bridge. Used on a board a rotation doesn't use (the previous observer) and, at the end, on every board that ran
# as an observer: on boot the observer drops its allow filter and bonds, so it can't hold on to (or be reconnected by)
# a gamepad another lane -- or whatever runs after the matrix (a bench, the next CI suite) -- is using. A leftover
# observer still linked to its last gamepad doubled that gamepad's bench latency and can stop it advertising.
reset_board() {  # <board>
  local p
  p=$(cfg "board.$1.flash_port"); p=${p:-$(port "$1")}
  [[ -e $p ]] || { echo "$1: no port ($p), not reset" >&2; return 0; }
  "$PY" - "$p" <<'PY'
import sys, time
import serial
s = serial.Serial()
s.port, s.dtr, s.rts = sys.argv[1], False, True
s.open()
time.sleep(0.1)
try:
    s.rts = False
    s.close()
except (OSError, serial.SerialException):  # a native USB port re-enumerates as the chip resets
    pass
PY
}
# Stop at the first unhealthy check: more flashing on a wedged bus only makes it worse.
guard() {  # <where>
  local out
  # Re-baseline after every passing check, so a guard counts the dwc_otg warnings of *this* step: a wedge comes
  # as one burst (dozens), while a board's reset can leave a burst of 6-9 even through a UART bridge, and those
  # would add up past the threshold over a run.
  out=$(health check) && { health baseline >/dev/null; return 0; }
  echo "ABORT at $1: $out -- reboot the host, then restore the boards" | tee -a "$VERDICTS"
  printf '%s\n' "${summary[@]}"
  exit 3
}
unbond() {  # on the HIL_BT_ADAPTER controller, not just bluetoothd's default (host/hil/bluetooth.py)
  PYTHONPATH=host "$PY" -m hil.bluetooth remove-matching HILpad >/dev/null
}

OUT=results/matrix
mkdir -p "$OUT"
# The lanes write their own logs (above), so the caller -- CI streaming this over ssh -- saw nothing of a cell
# until both lanes had finished. One `tail -f` over the cell's lane logs streams them as they run, GNU tail's
# "==> file <==" headers telling the lanes apart (test-all.sh --by-board does the same; see there for why one
# plain tail and not a tail | sed per lane). Python's output to a file is block-buffered: unbuffer the lanes.
export PYTHONUNBUFFERED=1
LANE_TAIL=
LANE_HOLD=
start_lane_tail() {  # <log>...: truncated here, so the tail exists before the lanes write and shows only this cell
  local f
  for f in "$@"; do : > "$f"; done
  # GNU tail --pid: it follows until LANE_HOLD is gone, then reads what's left and exits, so stopping it after the
  # lanes drops none of their last lines. Neither keeps the rig lock's fd 9: an orphan must not hold the rig.
  sleep infinity 9>&- &
  LANE_HOLD=$!
  tail -n +1 -f --pid="$LANE_HOLD" "$@" 9>&- 2>/dev/null &
  LANE_TAIL=$!
}
stop_lane_tail() {  # after the lanes: the tail drains the logs and exits
  [[ -n $LANE_HOLD ]] && kill "$LANE_HOLD" 2>/dev/null
  [[ -n $LANE_TAIL ]] && wait "$LANE_TAIL" 2>/dev/null
  [[ -n $LANE_HOLD ]] && wait "$LANE_HOLD" 2>/dev/null
  LANE_TAIL='' LANE_HOLD=''
}
# An interrupted run (Ctrl-C, CI cancelling the job, a hangup) stops everything it started in the background and
# waits until it's gone before exiting: `exit` runs the rig lock's EXIT trap, which releases the lock, and nothing
# still driving the boards may outlive it. Whole trees (a lane is a subshell -> test.sh -> pytest, or timeout ->
# bp32_hil.py), and background jobs of a non-interactive script ignore SIGINT, so a Ctrl-C never reaches them on
# its own. The roots come from the job table, not from saved $! values, so a job started just before the signal
# (its PID not yet recorded) is caught too; the rig lock's health sampler is left to its own EXIT handling.
# shellcheck disable=SC2329  # called from on_signal, which only the traps below call
descendants() {  # <pid>: every process below it
  local c
  for c in $(pgrep -P "$1"); do
    echo "$c"
    descendants "$c"
  done
}
# shellcheck disable=SC2329  # called from on_signal
alive() {  # <pid>: running, and not a zombie waiting to be reaped
  local st
  st=$(ps -o stat= -p "$1" 2>/dev/null) && [[ $st != Z* ]]
}
# shellcheck disable=SC2329  # called from on_signal
settled() {  # <pid>: stopped (SIGSTOP delivered), a zombie, or gone
  local st
  st=$(ps -o stat= -p "$1" 2>/dev/null) || return 0
  [[ $st == T* || $st == Z* ]]
}
# shellcheck disable=SC2329  # only the traps below call it
on_signal() {  # <exit code>
  trap '' INT TERM HUP  # one cleanup, however many signals arrive
  local roots=() all=() tree=() kids=() new=() left=() p c deadline
  local -A seen=()
  for p in $(jobs -p); do [[ $p == "${_RL_HEALTH_PID:-}" ]] || roots+=("$p"); done
  # Freeze the trees before killing anything: a process can start a child while the tree is being listed (the
  # BlueZ lane's subshell starting the SDL3 compare), and once its parent is killed that child is reparented and
  # can't be found. SIGSTOP whatever is new, list again, until a pass finds nothing new -- a stopped process can't
  # start another (SIGSTOP is only queued by kill: wait until each one shows as stopped, up to 2 s, before listing
  # again). Then TERM all of it and CONT, so each one runs its own cleanup.
  while :; do
    tree=("${roots[@]}")
    for p in "${roots[@]}"; do
      mapfile -t kids < <(descendants "$p")
      tree+=("${kids[@]}")
    done
    new=()
    for p in "${tree[@]}"; do [[ -n ${seen[$p]:-} ]] || { seen[$p]=1; new+=("$p"); }; done
    ((${#new[@]})) || break
    kill -STOP "${new[@]}" 2>/dev/null
    all+=("${new[@]}")
    deadline=$((SECONDS + 2))
    for p in "${new[@]}"; do
      until settled "$p" || ((SECONDS >= deadline)); do sleep 0.02; done
    done
  done
  if ((${#all[@]})); then
    kill -TERM "${all[@]}" 2>/dev/null
    kill -CONT "${all[@]}" 2>/dev/null
  fi
  # Every one of them, not just the roots: a lane's own cleanup still uses the rig (sdl3_compare.py restores the
  # sinput driver on SIGTERM), and may start processes of its own to do it (`sudo -n hil-sinput-driver`, which has
  # a 60 s timeout): those are picked up as they appear and waited for too. Up to 75 s, then SIGKILL.
  deadline=$((SECONDS + 75))
  while :; do
    left=()
    for p in "${all[@]}"; do
      alive "$p" || continue
      left+=("$p")
      mapfile -t kids < <(descendants "$p")
      for c in "${kids[@]}"; do [[ -n ${seen[$c]:-} ]] || { seen[$c]=1; all+=("$c"); left+=("$c"); }; done
    done
    ((${#left[@]})) || break
    if ((SECONDS >= deadline)); then
      kill -KILL "${left[@]}" 2>/dev/null
      break
    fi
    sleep 0.2
  done
  ((${#roots[@]})) && wait "${roots[@]}" 2>/dev/null
  exit "$1"
}
trap 'on_signal 130' INT
trap 'on_signal 143' TERM
trap 'on_signal 129' HUP
rm -f "$OUT/flash-log.jsonl"  # this run's flashes only (host/hil/matrixsummary.py totals them)
VERDICTS=results/matrix-verdicts.md
echo "## matrix $(date -u +%FT%TZ) rotations=${ROTATIONS[*]} profiles=${PROFILES[*]} lanes=$LANES" >> "$VERDICTS"
fail=0
cells=0
summary=()
# Before the run: is the bus usable now? (Warnings from an earlier burst it recovered from don't count; the
# fresh baseline below makes the in-run guards count only this run's.)
health check --ignore-dwc || { echo "USB unhealthy before the run: not starting" >&2; exit 3; }
health baseline
# The sinput BlueZ lane also runs tester/sdl3_compare.py (report-only): install or refresh the pinned sdl3probe first.
SDL3=0
if [[ " ${PROFILES[*]} " == *" sinput "* && ${HIL_SDL3:-1} != 0 ]]; then
  if tester/bootstrap-sdl3.sh; then SDL3=1; else echo "sdl3: no sdl3probe, SDL3 compare skipped" | tee -a "$VERDICTS"; fi
fi

for obs in "${ROTATIONS[@]}"; do
  # The next two boards, in a fixed cyclic order: the first is observed by BlueZ, the second by Bluepad32.
  n=${#BOARDS[@]}
  i=0; for b in "${BOARDS[@]}"; do [[ $b == "$obs" ]] && break; i=$((i + 1)); done
  bz=${BOARDS[$(((i + 1) % n))]}; bp=${BOARDS[$(((i + 2) % n))]}
  idle=()
  for b in "${BOARDS[@]}"; do [[ $b == "$obs" || $b == "$bz" || $b == "$bp" ]] || idle+=("$b"); done
  obs_bundle=$(bundle "$obs" bp32obs) || { echo "no observer bundle for $obs" >&2; fail=1; continue; }
  # bp32_hil.py resets the observer at the start of each lane; through its native USB when it has one, since a
  # console bridge may lack RTS -> EN.
  obs_rst=$(cfg "board.$obs.flash_port")
  echo; echo "==== rotation: observer=$obs  BlueZ<-$bz  Bluepad32<-$bp${idle[*]:+  idle: ${idle[*]}}"
  unbond
  for b in "${idle[@]}"; do reset_board "$b"; done
  # The previous rotation's observer plays a gamepad in this one, but it isn't reflashed until after the BlueZ
  # gamepad -- with 3 boards it's always the Bluepad32 gamepad, flashed second. Until then it still runs the
  # observer with its last lane's `allow <addr>` and autoconnect, and can take the BlueZ gamepad (its last
  # Bluepad32 gamepad) as that board boots: BlueZ never sees it advertise (2026-11-11 run 42984123196 and
  # 2026-11-13 run 43382407914, both observer=esp32c3 minimal bluez gamepad=esp32s3). A reset drops the filter.
  for b in "${BOARDS[@]}"; do
    [[ $b != "$obs" && ${FAMILY[$b]:-} == observer && " ${idle[*]} " != *" $b "* ]] && reset_board "$b"
  done
  flash "$obs" "$obs_bundle"
  guard "flash observer $obs"

  for p in "${PROFILES[@]}"; do
    if ((MAX_CELLS > 0 && cells >= MAX_CELLS)); then break; fi
    cells=$((cells + 1))
    bz_bundle=$(bundle "$bz" "$p"); bp_bundle=$(bundle "$bp" "$p")
    if [[ -z $bz_bundle || -z $bp_bundle ]]; then
      echo "SKIP $obs/$p: missing bundle (bluez=$bz_bundle bp32=$bp_bundle)" | tee -a "$VERDICTS"
      fail=1  # the run can't do what it was asked: don't let it pass
      continue
    fi
    echo "== $obs/$p: flashing $bz and $bp"
    # One at a time: on the Pi 3B+ every USB port and the Ethernet share one controller, and parallel flashing
    # plus BLE traffic has wedged it hard enough to need a power cycle (2026-09-11, 2026-10-04). test-all.sh
    # serializes flash+pair for the same reason; only the test lanes below run in parallel.
    flash "$bz" "$bz_bundle"
    guard "flash $bz"
    flash "$bp" "$bp_bundle"
    guard "flash $bp"
    sleep 3
    tag="obs-$obs-$p"
    lane_logs=("$OUT/$tag-bluez-$bz.log" "$OUT/$tag-bp32-$bp.log")
    [[ $p == sinput ]] && ((SDL3)) && lane_logs+=("$OUT/$tag-sdl3-$bz.log")
    echo "== $obs/$p: lanes running (BlueZ<-$bz, Bluepad32<-$bp), live:"
    start_lane_tail "${lane_logs[@]}"
    # SC2094: the subshell reads its own log (the SETUP OK grep) only after sinput_hil.py has exited.
    # shellcheck disable=SC2094
    (
      if [[ $p == sinput ]]; then
        PYTHONPATH=host "$PY" tester/sinput_hil.py "$(port "$bz")" "HILpad $bz" --cycles 3
        rc=$?
        # Report-only, after the lane's own checks (whose rc stays the lane's): SDL3 HIDAPI vs evdev on the same
        # board and link, under hid-generic and the sinput driver. Own log, and an INFO line below.
        # Only after sinput_hil.py printed SETUP OK (name confirmed, this host the only one allowed): if it stopped
        # (rc 3) or crashed before that, SDL3 would pair the same board by name without that setup, so it's skipped.
        # The lane's own log is this subshell's stdout: sinput_hil.py has exited, so this reads finished output.
        if ((SDL3)) && ! grep -aq '^SETUP OK' "$OUT/$tag-bluez-$bz.log"; then
          echo "SKIP sinput lane didn't finish board setup (rc $rc): SDL3 compare not run" > "$OUT/$tag-sdl3-$bz.log"
        elif ((SDL3)); then
          PYTHONPATH=host timeout 600 "$PY" tester/sdl3_compare.py "$(port "$bz")" "HILpad $bz" \
            --json "$OUT/sdl3-compare-$obs-$bz.json" > "$OUT/$tag-sdl3-$bz.log" 2>&1
        fi
        exit $rc
      else
        HIL_JUNIT_TAG="matrix-$obs" tester/test.sh "$bz_bundle" --no-flash
      fi
    ) > "$OUT/$tag-bluez-$bz.log" 2>&1 &
    bz_pid=$!
    if [[ $LANES == serial ]]; then wait $bz_pid; bz_rc=$?; fi
    PYTHONPATH=host timeout 900 "$PY" tester/bp32_hil.py --profile "$p" "$(port "$bp")" "$(port "$obs")" \
      ${obs_rst:+--bp32-reset-port "$obs_rst"} \
      --mcu-csv "results/mcu-bp32-$obs-$p.csv" --observer-board "$obs" --gamepad-board "$bp" \
      > "$OUT/$tag-bp32-$bp.log" 2>&1 &
    bp_pid=$!
    if [[ $LANES != serial ]]; then wait $bz_pid; bz_rc=$?; fi
    wait $bp_pid; bp_rc=$?
    stop_lane_tail
    echo  # the tail's last line may lack a newline
    for lane in "bluez:$bz:$bz_rc" "bp32:$bp:$bp_rc"; do
      IFS=: read -r name board rc <<<"$lane"
      log="$OUT/$tag-$name-$board.log"
      verdict=$([[ $rc == 0 ]] && echo PASS || echo FAIL)
      result=$(grep -aE "^(PASSED|FAILED)|passed|failed" "$log" | tail -1)
      gaps=$(grep -ac "^GAP " "$log")
      vers=$(grep -am1 "^VERSIONS " "$log" | cut -d' ' -f2-)
      # slots=: which OTA slot each board ran this cell from, and how it got there (switch / reboot / write / convert).
      slots="pad:${SLOT[$board]:--:?}"; [[ $name == bp32 ]] && slots+=",obs:${SLOT[$obs]:--:?}"
      line="$verdict observer=$obs profile=$p lane=$name gamepad=$board rc=$rc gaps=$gaps slots=$slots  $result${vers:+  [$vers]}"
      echo "$line" | tee -a "$VERDICTS"
      summary+=("$line")
      if [[ $rc != 0 ]]; then
        fail=1
        # Name what failed here, not just the count: the lane log is only in the hil-results-bp32 artifact. Same
        # pattern as host/hil/matrixsummary.py -- the HIL scripts' "FAIL <check>", pytest -ra's "FAILED/ERROR id",
        # and a crash's final "SomeError: message" (a lane that dies pairing has no FAIL line at all). -a on every
        # grep of a lane log: observer console noise (a NUL) makes grep call it binary and print no lines.
        while IFS= read -r why; do
          echo "    $why"
          summary+=("    $why")
        done < <(grep -aE '^(FAIL |(FAILED|ERROR) [^ ]+( - |$)|[A-Za-z_.]*(Error|Exception): )' "$log" | cut -c1-300 | head -10)
      fi
    done
    if [[ $p == sinput ]] && ((SDL3)); then
      res=$(grep -aE '^(SDL3 COMPARE|SKIP|ERROR) ' "$OUT/$tag-sdl3-$bz.log" | tail -1)
      line="INFO observer=$obs profile=$p lane=sdl3 gamepad=$bz  ${res:-no result: see $tag-sdl3-$bz.log}"
      echo "$line" | tee -a "$VERDICTS"
      summary+=("$line")
    fi
    # The two gamepad boards may have bonded with BlueZ; drop that before the next profile's descriptor.
    unbond
    guard "after cell $tag"
  done
done
# Leave no observer linked to a gamepad behind the run (--restore reflashes them anyway).
if ((!RESTORE)); then
  for b in "${BOARDS[@]}"; do [[ ${FAMILY[$b]:-} == observer ]] && reset_board "$b"; done
fi

if ((RESTORE)); then
  echo; echo "==== restore"
  for b in "${BOARDS[@]}"; do
    def_bundle=$(bundle "$b" default) || { echo "no default bundle for $b" >&2; continue; }
    flash "$b" "$def_bundle"
    guard "restore $b"
  done
fi
unbond

echo; echo "==== matrix summary"
printf '%s\n' "${summary[@]}"
exit $fail
