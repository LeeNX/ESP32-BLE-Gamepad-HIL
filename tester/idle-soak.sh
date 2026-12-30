#!/usr/bin/env bash
# idle-soak.sh -- long-run test of one board on an idle rig (docs/TODO.md "Idle soak", host/hil/soak.py).
#
#   tester/idle-soak.sh --board BOARD [options] [-- extra pytest args]
#
#   --board B        board from hil_config(.local).toml
#   --bundle DIR     put this firmware bundle on the board first (tester/flash.py; --profile must match it). A board
#                    already running it is left alone, not restarted, so its uptime carries over from the last
#                    session. Without --bundle nothing is flashed: the board must already run the firmware to soak.
#                    Either way the session watches one image for as long as it runs.
#   --profile P      the profile it runs (default: the board's from the config)
#   --runs N         runs in this session (default 1)
#   --run-min M      minutes per run (default 15); after each run: summary.md, and the copy with --copy-to
#   --check-min C    longest gap between checks for a yield request, in minutes (default 5). A check also runs
#                    every few seconds of each cycle's idle wait, so the rig is usually free within a minute.
#   --cycle-s S      seconds per cycle: the work (~30 s), then the link sits idle (default 60)
#   --level L        how hard to work the board: light, medium, busy or peak (host/hil/soaklevels.py), which sets the
#                    cycle's length and its inputs. Not with --cycle-s. Default: neither, 60 s and 30 inputs a kind
#   --reconnect-every N   kept-bond reconnect every N cycles (default 5; 0 = never). Each one makes BlueZ rewrite
#                    the bond's files on the host's disk, so on an SD-card host fewer is kinder to the card
#   --root DIR       where sessions go (default $HIL_SOAK_ROOT, else /tmp/esp32-hil-soak: RAM on most hosts). A
#                    session runs in DIR/running/<id>/; once it ends it is filed into the day's records,
#                    DIR/YYYY/MM/YYYY-MM-DD.{csv,jsonl,md} (soak.py file), and DIR/report.md is written again
#   --ram-cache      keep the harness cache (rig lock, rig-status.json, state.json, yield request) under
#                    DIR/cache instead of ~/.cache: fewer SD-card writes (results/ logs and BlueZ's bond files
#                    still go to disk). The lock then only
#                    serialises runs that use the same cache: for a host whose boards nothing else drives (the
#                    Pi 4 with its own board), never for a shared rig.
#                    A yield request then has to go to that cache too: the session prints the command.
#   --copy-to DEST   rsync the session to DEST (user@host:dir/) after every run, into DEST/running/<id>/, and at
#                    the end the day's records into DEST/YYYY/MM/ (and DEST/running/<id>/ removed); best effort
#   --copy-key KEY   ssh key for that copy
#   --no-file        leave the session in DIR/running/<id>/ when it ends, and file no leftovers at the start: another
#                    host collects it and files it into its own root (tester/remote-soak.sh, on the rig, for a
#                    session run here from a remote BLE host)
#   --wait SECS | --no-wait   how long to wait for the rig lock (default: don't wait; an idle soak only starts on an
#                    idle rig)
#
# Exits 75 if the rig is busy or someone is waiting for it, otherwise with pytest's code: 0 when the session ran to
# the end or gave the rig up on request, 1 if the board restarted or a cycle failed outright.
# Ask a running soak to stop: python3 host/hil/soak.py yield   (it removes the request once it has stopped)
set -uo pipefail
cd "$(dirname "$0")/.." || exit 2
REPO=$(pwd)
PY=${HIL_PY:-${HIL_VENV:-$HOME/.venvs/hil}/bin/python}

board='' bundle='' profile='' runs=1 run_min=15 check_min=5 cycle_s=60 root=${HIL_SOAK_ROOT:-/tmp/esp32-hil-soak}
reconnect_every=${HIL_SOAK_RECONNECT_EVERY:-5} ram_cache=0 copy_to='' copy_key='' wait_args=(--no-wait) no_file=0
level='' own_cycle=0
while [ $# -gt 0 ]; do
  case $1 in
    --board) board=$2; shift 2 ;;
    --bundle) bundle=$2; shift 2 ;;
    --profile) profile=$2; shift 2 ;;
    --runs) runs=$2; shift 2 ;;
    --run-min) run_min=$2; shift 2 ;;
    --check-min) check_min=$2; shift 2 ;;
    --cycle-s) cycle_s=$2 own_cycle=1; shift 2 ;;
    --level) level=$2; shift 2 ;;
    --reconnect-every) reconnect_every=$2; shift 2 ;;
    --root) root=$2; shift 2 ;;
    --ram-cache) ram_cache=1; shift ;;
    --copy-to) copy_to=$2; shift 2 ;;
    --copy-key) copy_key=$2; shift 2 ;;
    --no-file) no_file=1; shift ;;
    --wait) wait_args=(--wait "$2"); shift 2 ;;
    --no-wait) wait_args=(--no-wait); shift ;;
    -h|--help) awk 'NR > 1 && !/^#/ { exit } NR > 1 { sub(/^# ?/, ""); print }' "$0"; exit 0 ;;
    --) shift; break ;;
    *) echo "idle-soak: unexpected argument: $1 (see --help)" >&2; exit 2 ;;
  esac
done
[ -n "$board" ] || { echo "idle-soak: --board is required" >&2; exit 2; }
[[ $reconnect_every =~ ^[0-9]+$ ]] || { echo "idle-soak: --reconnect-every must be 0 or more" >&2; exit 2; }
reconnect_every=$((10#$reconnect_every))
if [ -n "$level" ]; then
  [ "$own_cycle" = 0 ] || { echo "idle-soak: --level sets the cycle's length: not with --cycle-s" >&2; exit 2; }
  pace=$(python3 host/hil/soaklevels.py env "$level") || exit 2
  while IFS= read -r kv; do export "${kv?}"; done <<<"$pace"
  cycle_s=$HIL_SOAK_CYCLE_S
fi
[ -z "$bundle" ] || [ -f "$bundle/manifest.json" ] || { echo "idle-soak: no bundle at $bundle" >&2; exit 2; }
[ -x "$PY" ] || { echo "idle-soak: no python at $PY (set HIL_VENV or HIL_PY)" >&2; exit 2; }
# A local --copy-to is relative to the checkout, like --root: made absolute here, as the final copy runs from $root.
case $copy_to in ''|/*|*:*) ;; *) copy_to=$REPO/$copy_to ;; esac
for n in "$runs" "$run_min" "$check_min" "$cycle_s"; do
  [[ $n =~ ^[0-9]+$ && $((10#$n)) -gt 0 ]] || { echo "idle-soak: counts and times must be positive integers" >&2; exit 2; }
done
# Decimal from here on: bash would read 010 as octal 8, and refuse 08.
runs=$((10#$runs)) run_min=$((10#$run_min)) check_min=$((10#$check_min)) cycle_s=$((10#$cycle_s))
mkdir -p "$root" || exit 2
root=$(cd "$root" && pwd)

# Before rig-lock.sh is sourced: it picks the lock's directory from XDG_CACHE_HOME when it loads.
if [ "$ram_cache" = 1 ]; then
  real_cache=${XDG_CACHE_HOME:-$HOME/.cache}/esp32-hil
  export XDG_CACHE_HOME=$root/cache
  mkdir -p "$XDG_CACHE_HOME/esp32-hil"
  # The pairing record (which address is which board): carried in once, never written back.
  [ -f "$XDG_CACHE_HOME/esp32-hil/state.json" ] || cp "$real_cache/state.json" "$XDG_CACHE_HOME/esp32-hil/" 2>/dev/null
fi
fstype() { stat -f -c %T "$1" 2>/dev/null || echo '?'; }
for d in "$root" "$REPO"; do
  case $(fstype "$d") in
    tmpfs|ramfs) ;;
    *) echo "idle-soak: NOTE: $d is on $(fstype "$d"), not RAM: the soak writes there (results/, session files)" >&2 ;;
  esac
done

# Someone is waiting for the rig (CI's pending marker, or a yield request nobody has acted on): don't start.
if python3 host/hil/soak.py pending >/dev/null; then
  echo "idle-soak: someone is waiting for the rig ($(python3 host/hil/soak.py pending)); not starting" >&2
  exit 75
fi

export HIL_RUN_WHAT="idle soak: $board, ${runs}x${run_min} min" HIL_RUN_MODE=idle-soak HIL_RUN_PREEMPTIBLE=1
export HIL_RUN_BOARD=$board HIL_RUN_YIELD_ETA_S=$((cycle_s + 60))
# rig-lock.sh carries on unlocked without flock (a one-box dev run). A soak must not: it would overlap CI on the rig.
inherited_lock=${HIL_RIG_LOCK_HELD:-}
if [ -z "$inherited_lock" ] && ! command -v flock >/dev/null 2>&1; then
  echo "idle-soak: flock not found: an idle soak only runs holding the rig lock" >&2
  exit 2
fi
# shellcheck source=tester/rig-lock.sh
source "$REPO/tester/rig-lock.sh"
rig_lock_acquire "${wait_args[@]}" || exit $?
# The lock was free, but a waiter may have arrived while we took it.
if python3 host/hil/soak.py pending >/dev/null; then
  echo "idle-soak: someone started waiting for the rig as the soak took it; giving it up" >&2
  python3 host/hil/soak.py answered  # a yield request was for this soak; a waiter's pending marker stays its own
  exit 75
fi

# Sessions left unfiled (killed before they ended, or the old one-directory-per-session layout). One written to in
# the last 2 h is left alone: it may still be running in another lane, or filing itself after a yield.
# "<day> <id>" a line, for the final copy.
filed=''
if [ "$no_file" = 0 ]; then
  filed=$(python3 host/hil/soak.py tidy "$root") || echo "idle-soak: filing leftover sessions failed" >&2
fi
sid="$(hostname -s)-$board-$(date -u +%Y%m%dT%H%M%SZ)"
session="$root/running/$sid"
mkdir -p "$session" || { python3 host/hil/soak.py answered; exit 2; }
# The scheduler's count of this board's sessions (soak-scheduler.sh: every N-th is light).
if [ -n "${HIL_SOAK_COUNT_FILE:-}" ]; then
  ran=$(cat "$HIL_SOAK_COUNT_FILE" 2>/dev/null)
  [[ $ran =~ ^[0-9]+$ ]] || ran=0
  echo "$((10#$ran + 1))" >"$HIL_SOAK_COUNT_FILE" || echo "idle-soak: couldn't count this session" >&2
fi
disks_before=$(python3 host/hil/soak.py blockwrites)
python3 - "$session/session.json" "$disks_before" "$(git rev-parse --short HEAD 2>/dev/null)" "$board" <<'PY'
import datetime as dt, json, sys
path, before, commit, board = sys.argv[1], json.loads(sys.argv[2]), sys.argv[3], sys.argv[4]
start = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()
# board from the start: a session that fails before its first cycle still reports under it.
json.dump({"started": start, "commit": commit, "board": board, "disk_sectors_before": before}, open(path, "w"), indent=2)
PY

echo "== idle soak: $board, $runs run(s) of $run_min min${level:+, level $level}, yield check at least every $check_min min"
echo "== session: $session"
printf '== to stop it early: XDG_CACHE_HOME=%q python3 %q yield\n' "${XDG_CACHE_HOME:-$HOME/.cache}" "$REPO/host/hil/soak.py"
prof_args=()
[ -n "$profile" ] && prof_args=(--profile "$profile")
flash_args=(--no-flash)
[ -n "$bundle" ] && flash_args=(--bundle "$bundle")
HIL_SOAK_DIR=$session HIL_SOAK_RUNS=$runs HIL_SOAK_RUN_S=$((run_min * 60)) HIL_SOAK_CHECK_S=$((check_min * 60)) \
  HIL_SOAK_CYCLE_S=$cycle_s HIL_SOAK_RECONNECT_EVERY=$reconnect_every HIL_SOAK_COPY_TO=$copy_to HIL_SOAK_COPY_KEY=$copy_key \
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=host HIL_FLASH_KEEP_RUNNING=1 \
  "$PY" -m pytest -q -p no:cacheprovider -W ignore::DeprecationWarning host/soak/test_idle_soak.py \
  --board "$board" "${flash_args[@]}" "${prof_args[@]}" "$@"
rc=$?

# Whole-session card writes, from the host's counters (every writer, not only the soak), next to the per-cycle ones.
python3 - "$session/session.json" "$(python3 host/hil/soak.py blockwrites)" <<'PY'
import json, sys
path, after = sys.argv[1], json.loads(sys.argv[2])
meta = json.load(open(path))
before = meta.get("disk_sectors_before", {})
meta["disk_sectors_after"] = after
meta["disk_written_kb"] = {d: (after.get(d, 0) - n) // 2 for d, n in before.items()}
json.dump(meta, open(path, "w"), indent=2)
PY
python3 host/hil/soak.py answered  # the yield request it answered; a waiter's pending marker is the waiter's to remove
# After a yield the rig goes now, before the copy (up to 90 s) and the summary: the waiter needs it, they don't.
if [ -z "$inherited_lock" ] && python3 -c 'import json, sys
sys.exit(0 if str(json.load(open(sys.argv[1])).get("ended", "")).startswith("preempted") else 1)' \
  "$session/session.json" 2>/dev/null; then
  trap - EXIT
  _rl_on_exit "$rc"
  exec 9>&-
  echo "== rig released (yield)"
fi
[ -f "$session/summary.md" ] && cat "$session/summary.md"
disk_kb=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["disk_written_kb"])' "$session/session.json" 2>/dev/null)
# Into the day's records (YYYY/MM/YYYY-MM-DD.csv/.jsonl/.md): three files a day, not a directory per session.
if [ "$no_file" = 1 ]; then
  echo "== left unfiled, for the host that collects it: $session"
elif mine=$(python3 host/hil/soak.py file "$session" "$root"); then
  [ -n "$mine" ] && echo "== filed: $mine" && filed+=${filed:+$'\n'}$mine
else
  echo "idle-soak: filing $session failed; it stays there and the next session files it" >&2
fi
# The test's copies went to DEST/running/<id>/: now the records of every day filed into (this session's, and those
# of any leftovers tidied at the start), and those directories go. Best effort.
if [ -n "$copy_to" ] && [ -n "$filed" ]; then
  ssh_cmd="ssh -o BatchMode=yes -o ConnectTimeout=10"
  [ -n "$copy_key" ] && ssh_cmd="$ssh_cmd -o IdentitiesOnly=yes -i $copy_key"
  rel=() incl=()
  while read -r day id; do
    [[ $day =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || continue
    incl+=(--include="/$id/***")
    for ext in csv jsonl md; do
      f="${day:0:4}/${day:5:2}/$day.$ext"  # relative to $root, and kept as a path on DEST (--relative)
      [ -f "$root/$f" ] && [[ " ${rel[*]} " != *" $f "* ]] && rel+=("$f")
    done
  done <<<"$filed"
  if [ ${#rel[@]} -gt 0 ]; then
    empty=$(mktemp -d)
    # An empty source with only those ids included: --delete removes DEST/running/<id>/ for them, nothing else.
    { (cd "$root" && timeout 90 rsync -a --relative --timeout=30 -e "$ssh_cmd" "${rel[@]}" "$copy_to") &&
      timeout 60 rsync -r --delete --timeout=30 -e "$ssh_cmd" "${incl[@]}" --exclude='*' "$empty/" \
        "${copy_to%/}/running/"; } || echo "idle-soak: final copy to $copy_to failed" >&2
    rmdir "$empty"
  fi
fi
# Every session under this root, one row each and a line per board (soak.py report).
# Written aside and moved into place: a failed run leaves the last good report. After a yield the rig lock is gone
# by now, so the next soak may be writing its report too: each writes a temporary file of its own.
if tmp=$(mktemp "$root/report.md.XXXXXX") && python3 host/hil/soak.py report "$root" >"$tmp"; then
  chmod a+r "$tmp" && mv -f "$tmp" "$root/report.md" && echo "== all sessions: $root/report.md"
else
  [ -n "${tmp:-}" ] && rm -f "$tmp"
  echo "idle-soak: soak.py report failed; $root/report.md not updated" >&2
fi
echo "== disk writes over the session (KiB, whole host): ${disk_kb:-?}"
exit $rc
