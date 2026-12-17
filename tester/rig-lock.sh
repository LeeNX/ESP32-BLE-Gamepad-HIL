#!/usr/bin/env bash
# One physical HIL rig -- serialise every run against it (CI *and* local), so a
# `git reset --hard` / flash / BLE session never lands on top of another.
#
# The lock is an flock on $XDG_CACHE_HOME/esp32-hil/rig.lock (auto-released when
# the holder dies -- no stale lockfile). host/hil/riglock.py keeps a sibling
# rig-status.json with who/what/where for `tester/rig-status.sh`.
#
# Wrapper (owns the whole lifecycle):
#   tester/rig-lock.sh [--wait SECS|--no-wait] -- <cmd...>
# Sourced (for scripts that can't be wrapped -- installs an EXIT trap):
#   source tester/rig-lock.sh; rig_lock_acquire || exit $?
# Re-entrant: a no-op when HIL_RIG_LOCK_HELD is already set (nested test.sh in a
# batch just inherits the parent's lock).

_RL_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
_RL_PY="$(cd "$_RL_DIR/.." && pwd)/host/hil/riglock.py"
_RL_CACHE="${XDG_CACHE_HOME:-$HOME/.cache}/esp32-hil"
_RL_LOCK="$_RL_CACHE/rig.lock"

# rig_lock_acquire [--wait SECS | --no-wait]
# 0 = held (ours, or just acquired); 75 = someone else has it.
rig_lock_acquire() {
  local wait=2700
  while [ $# -gt 0 ]; do
    case "$1" in
      --wait) wait="$2"; shift 2 ;;
      --no-wait) wait=0; shift ;;
      *) break ;;
    esac
  done
  if [ -n "${HIL_RIG_LOCK_HELD:-}" ]; then
    # Re-entrant (nested test.sh in a batch, or CI's remote wrapper --
    # hil.yml's "Flash + test on the tester" step takes its own raw flock and
    # pre-exports this var before calling us). We don't own the actual lock
    # here, but the health sampler is independent of that -- start it once
    # regardless, or CI never gets a health-timeline CSV at all (only the
    # per-test before/after snapshots), since CI never hits the fresh-acquire
    # branch below.
    _rl_health_start
    trap '_rl_health_stop' EXIT
    return 0
  fi

  if ! command -v flock >/dev/null 2>&1; then
    # no util-linux (e.g. a macOS one-box dev run) -- can't serialise, carry on.
    echo "rig-lock: flock not found -- running WITHOUT the rig lock" >&2
    return 0
  fi

  mkdir -p "$_RL_CACHE"
  exec 9>"$_RL_LOCK"
  if [ "$wait" -eq 0 ]; then
    flock -n 9 || { _rl_busy; return 75; }
  else
    # A run that waits says so, and asks an idle soak holding the rig to give it up (host/hil/soak.py): no soak
    # starts while the pending marker exists, and one that holds the rig stops within a minute of the yield request.
    # --no-wait (how a soak takes the lock) never asks: a soak must not stop itself.
    # While waiting, a Ctrl-C, kill or exit removes our markers too: a pending marker left behind would keep soaks
    # off an idle rig until it went stale. The caller's traps still run (see _rl_wait_signal), and come back as they
    # were once the wait is over.
    local saved_traps
    saved_traps=$(trap -p EXIT HUP INT TERM)
    _RL_PREV_EXIT=$(_rl_trap_cmd EXIT)
    trap '_rl_wait_exit' EXIT
    _rl_wait_trap HUP 129
    _rl_wait_trap INT 130
    _rl_wait_trap TERM 143
    _RL_WAIT=$wait
    _rl_mark "pending.rig-lock-$$"
    _rl_ask_yield
    if ! flock -w "$wait" 9; then
      _rl_unmark
      trap - EXIT HUP INT TERM; eval "$saved_traps"
      _rl_busy
      return 75
    fi
    _rl_unmark
    trap - EXIT HUP INT TERM; eval "$saved_traps"
  fi

  export HIL_RIG_LOCK_HELD=$$ HIL_RUN_PID=$$
  python3 "$_RL_PY" write busy || true
  _rl_health_start
  trap '_rl_on_exit "$?"' EXIT
  return 0
}

# The command of the trap set for <signal>, or nothing; "-" when the signal is ignored (`trap '' <signal>`).
_rl_trap_cmd() {  # <signal>
  local t
  t=$(trap -p "$1")
  [ -n "$t" ] || return 0
  eval "set -- $t"  # trap -- '<command>' <SIGNAL>
  printf '%s' "${3:--}"
}

# During the wait: a signal the caller ignores stays ignored; otherwise remove our markers, run the caller's own trap
# for it (which may exit), and exit 128+n. Either exit runs _rl_wait_exit, so the caller's EXIT trap runs too.
_rl_wait_trap() {  # <signal> <exit code>
  local prev
  prev=$(_rl_trap_cmd "$1")
  [ "$prev" = "-" ] && return 0
  printf -v "_RL_PREV_$1" '%s' "$prev"
  # shellcheck disable=SC2064  # expand now: the signal name and code are fixed for this trap
  trap "_rl_wait_signal $1 $2" "$1"
}

_rl_wait_signal() {  # <signal> <exit code>
  local var="_RL_PREV_$1"
  _rl_unmark
  [ -n "${!var:-}" ] && eval "${!var}"
  exit "$2"
}

_rl_wait_exit() {
  local rc=$?
  _rl_unmark
  if [ -n "${_RL_PREV_EXIT:-}" ] && [ "$_RL_PREV_EXIT" != "-" ]; then
    (exit "$rc")  # the caller's EXIT trap sees the exit status in $?, as it would have without us
    eval "$_RL_PREV_EXIT"
  fi
}

# Our pending marker and yield request (host/hil/soak.py reads them): {"run_id", "ts", "who", "wait_s"}, written
# atomically, each under a name of our own (pending.rig-lock-<pid>, yield-request.rig-lock-<pid>), so _rl_unmark
# removes only ours, never another waiter's. wait_s keeps a soak from taking a long --wait's marker for stale.
_rl_mark() {  # <file name>
  # json.dumps, not printf: HIL_RUN_WHO is free text, and a `"` or `\` in it made the marker invalid JSON.
  local tmp="$_RL_CACHE/$1.$$.tmp"
  # wait_s is 0 for a --wait that isn't a whole number: the `-eq` test above doesn't reject one (it errors, and
  # the run waits), and flock -w then fails it as busy. The marker is still written.
  if ! python3 -c 'import json, sys
w = sys.argv[4]
print(json.dumps({"run_id": "rig-lock-" + sys.argv[1], "ts": sys.argv[2], "who": sys.argv[3],
                  "wait_s": int(w) if w.isdigit() else 0}))' \
    "$$" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${HIL_RUN_WHO:-${USER:-?}@$(hostname -s)}" "${_RL_WAIT:-0}" >"$tmp"; then
    rm -f "$tmp"  # no half-written temp file left in the cache dir
    return 1
  fi
  mv -f "$tmp" "$_RL_CACHE/$1"
}

_rl_unmark() {
  rm -f "$_RL_CACHE/pending.rig-lock-$$" "$_RL_CACHE/yield-request.rig-lock-$$"
  return 0
}

# Ask the holder to yield when rig-status.json says it's a preemptible idle soak; any other holder is waited for.
_rl_ask_yield() {
  _rl_soak_holds "$_RL_CACHE/rig-status.json" || return 0
  _rl_mark "yield-request.rig-lock-$$"
  echo "rig-lock: the rig is held by an idle soak; asked it to yield, expect it free within a minute or two" >&2
}

# 0 if the status file's *current* holder ("run") is a preemptible idle soak. Not a grep: the previous holder, kept
# under "last", may be a soak while the current one isn't.
_rl_soak_holds() {  # <rig-status.json>
  python3 -c 'import json, sys
d = json.load(open(sys.argv[1]))
sys.exit(0 if d.get("state") == "busy" and (d.get("run") or {}).get("preemptible") else 1)' "$1" 2>/dev/null
}

_rl_busy() {
  echo "== HIL rig is busy -- current holder:" >&2
  python3 "$_RL_PY" status >&2 || true
}

# Background sampler for the lock's whole lifetime: temp/freq/under-voltage/
# load every $HIL_HEALTH_INTERVAL_SECS (default 15s), so a crash mid-run
# leaves a timeline behind instead of just a before/after snapshot. Linux-only
# (sysfs paths) -- silently a no-op elsewhere (e.g. a macOS one-box dev run).
# See hil-rig-usb-bus-crash-sep11 memory for why this exists.
_rl_health_start() {
  # Guards against every --by-board lane (each a nested, re-entrant
  # rig_lock_acquire) starting its own redundant sampler -- exported so
  # child processes see it, not just this one.
  [ -n "${HIL_HEALTH_STARTED:-}" ] && return 0
  export HIL_HEALTH_STARTED=1
  [ -d /sys/class/thermal ] || return 0
  local out
  out="results/health-timeline-$(date +%Y%m%d-%H%M%S)-$$.csv"
  mkdir -p results
  echo "ts,temp_c,freq_mhz,undervoltage,loadavg" > "$out"
  local uv_alarm="" h
  for h in /sys/class/hwmon/hwmon*/name; do
    [ "$(cat "$h" 2>/dev/null)" = "rpi_volt" ] || continue
    uv_alarm="$(dirname "$h")/in0_lcrit_alarm"
    break
  done
  # The sampler must never outlive (or out-hold) the shell that started it: a caller that replaces the EXIT trap
  # (or dies by SIGKILL) would otherwise leave it running forever. So it closes the lock fd -- inherited, it kept
  # the rig locked after the holder had gone -- and its stdio (an ssh session waits for every writer), and it stops
  # when that shell is gone. ($$ in a subshell is still the parent shell's pid.)
  local parent=$$
  (
    exec 9>&-
    while kill -0 "$parent" 2>/dev/null; do
      sleep "${HIL_HEALTH_INTERVAL_SECS:-15}"
      local temp freq uv load
      temp=$(($(cat /sys/class/thermal/thermal_zone0/temp 2>/dev/null || echo 0) / 1000))
      freq=$(($(cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq 2>/dev/null || echo 0) / 1000))
      uv=$([ -n "$uv_alarm" ] && cat "$uv_alarm" 2>/dev/null || echo "")
      load=$(cut -d' ' -f1-3 /proc/loadavg 2>/dev/null || echo "?")
      printf '%s,%s,%s,%s,%s\n' "$(date -Iseconds)" "$temp" "$freq" "$uv" "$load" >> "$out"
    done
  ) </dev/null >/dev/null 2>&1 &
  _RL_HEALTH_PID=$!
}

_rl_health_stop() {
  # Always return 0 -- this runs directly as an EXIT trap in the re-entrant
  # branch below (`trap '_rl_health_stop' EXIT`, no caller-side `|| true`).
  # Under `set -e`, a trap's own exit status replaces whatever `exit $rc`
  # intended, so a bare `[ -n ... ] && kill ...` silently turns every nested
  # test.sh call into a reported failure once there's nothing to kill (the
  # normal case -- the sampler is shared, started once by the batch's outer
  # holder, not per nested call). That corrupted every by-board/sequential
  # retry decision into "always retry" while leaving the junit-based CI gate
  # unaffected, which is how this stayed invisible for so long.
  [ -n "${_RL_HEALTH_PID:-}" ] && kill "$_RL_HEALTH_PID" 2>/dev/null
  return 0
}

_rl_on_exit() {
  local rc=$1
  _rl_health_stop
  python3 "$_RL_PY" write idle "$rc" || true
}

# Executed directly (not sourced): wrapper / --status-write passthrough.
if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  set -uo pipefail

  if [ "${1:-}" = "--status-write" ]; then
    shift
    exec python3 "$_RL_PY" write "$@"
  fi

  wait_args=()
  while [ $# -gt 0 ]; do
    case "$1" in
      --wait) wait_args=(--wait "$2"); shift 2 ;;
      --no-wait) wait_args=(--no-wait); shift ;;
      --) shift; break ;;
      *) break ;;
    esac
  done

  rig_lock_acquire "${wait_args[@]}" || exit $?
  [ $# -gt 0 ] || { echo "rig-lock.sh: nothing to run" >&2; exit 2; }
  "$@"                       # EXIT trap writes the idle/rc status
  exit $?
fi
