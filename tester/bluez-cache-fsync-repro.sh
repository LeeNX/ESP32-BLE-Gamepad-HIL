#!/usr/bin/env bash
# Reproduce BlueZ rewriting unchanged cache files (with fsync, on bluetoothd's main loop) when temporary
# devices expire after a scan, and measure how long that blocks bluetoothd. No gamepad or HIL rig needed:
# any Linux host with BlueZ, one adapter and some BLE advertisers nearby (phones, TVs, tags).
# See docs/bluez-cache-fsync.md.
#
#   sudo tester/bluez-cache-fsync-repro.sh                  # count the rewrites (any storage)
#   sudo tester/bluez-cache-fsync-repro.sh --slow-ms 500    # + emulate slow storage: every write to cache/
#                                                           #   waits 500 ms (dm-delay), shows the stall
# Options:
#   --adapter hciN|ADDR  adapter to scan with (default: BlueZ's first)
#   --scan SECS          how long to scan (default 15)
#   --wait SECS          how long to watch after the scan (default: TemporaryTimeout + 15)
#   --slow-ms MS         put cache/ on a dm-delay device (RAM-backed) for the run; removed afterwards
#   --out DIR            where the logs go (default /tmp/bluez-cache-fsync-<time>)
#
# What it does: attaches strace to bluetoothd (fsync/fdatasync/rename* only, with paths), pings bluetoothd
# over D-Bus (org.freedesktop.DBus.Peer.Ping, answered from its main loop) every ~50 ms, scans, then waits
# for the temporary devices to expire. Report: cache files rewritten with unchanged content (new inode,
# same bytes), their fsync times, and the worst D-Bus ping during the expiry. Nothing in /var/lib/bluetooth
# is changed by the script itself; with --slow-ms the run's cache writes land on the scratch device and are
# thrown away (the real cache/ is underneath the mount, untouched).
#
# Needs root, strace, busctl, bluetoothctl, python3; --slow-ms also dmsetup, losetup, mkfs.ext4, dm-delay.
# Don't run it on a rig while a test holds it: it scans and pings bluetoothd.
set -euo pipefail

adapter="" scan=15 wait="" slow_ms=0 out=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --adapter) adapter="${2:?}"; shift 2 ;;
    --scan) scan="${2:?}"; shift 2 ;;
    --wait) wait="${2:?}"; shift 2 ;;
    --slow-ms) slow_ms="${2:?}"; shift 2 ;;
    --out) out="${2:?}"; shift 2 ;;
    -h | --help) sed -n '2,25p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done
for n in "$scan" "$slow_ms" ${wait:+"$wait"}; do
  [[ "$n" =~ ^[0-9]+$ ]] || { echo "error: '$n' is not a whole number" >&2; exit 2; }
done

[[ $EUID -eq 0 ]] || { echo "error: run as root (strace attaches to bluetoothd)" >&2; exit 1; }
export PATH="$PATH:/usr/sbin:/sbin"
need=(strace busctl bluetoothctl python3)
((slow_ms > 0)) && need+=(dmsetup losetup mkfs.ext4 modprobe)
for c in "${need[@]}"; do command -v "$c" >/dev/null || { echo "error: $c not found" >&2; exit 1; }; done
pid=$(pidof bluetoothd || true)
[[ -n "$pid" && "$pid" != *" "* ]] || { echo "error: expected one bluetoothd, got '${pid:-none}'" >&2; exit 1; }
# The version of the bluetoothd that's running, not of whatever `bluetoothd` is on PATH: a patched build run by
# hand, or a package upgraded since it started, differs. /proc/<pid>/exe runs that binary even if it's been
# replaced on disk since (readlink then ends in " (deleted)").
exe=$(readlink "/proc/$pid/exe" 2>/dev/null || echo "?")
ver=$("/proc/$pid/exe" --version 2>/dev/null || echo "?")

# Adapter: object path + address. --adapter takes hciN or a BD address.
paths=$(busctl --list tree org.bluez | grep -E '^/org/bluez/hci[0-9]+$' || true)
[[ -n "$paths" ]] || { echo "error: no adapter in BlueZ" >&2; exit 1; }
apath="" aaddr=""
for p in $paths; do
  a=$(busctl get-property org.bluez "$p" org.bluez.Adapter1 Address | awk '{print $2}' | tr -d '"')
  if [[ -z "$adapter" || "$adapter" == "${p##*/}" || "${adapter^^}" == "$a" ]]; then apath=$p aaddr=$a; break; fi
done
[[ -n "$apath" ]] || { echo "error: adapter '$adapter' not found; have: $paths" >&2; exit 1; }
store="/var/lib/bluetooth/$aaddr"
cache="$store/cache"
[[ -d "$store" ]] || { echo "error: $store doesn't exist" >&2; exit 1; }

tt=$(awk -F= '/^[[:space:]]*TemporaryTimeout[[:space:]]*=/{gsub(/[[:space:]]/,"",$2); print $2}' \
  /etc/bluetooth/main.conf 2>/dev/null | tail -1)
tt=${tt:-30}
[[ -n "$wait" ]] || wait=$((tt + 15))
out=${out:-/tmp/bluez-cache-fsync-$(date +%Y%m%d-%H%M%S)}
mkdir -p "$out"

dm_name="bluez-cache-fsync-$$" img="" loopdev="" mounted=false stage="" made_cache=false spid="" ppid_=""
cleanup() {
  set +e
  [[ -n "$ppid_" ]] && kill "$ppid_" 2>/dev/null
  [[ -n "$spid" ]] && kill "$spid" 2>/dev/null && wait "$spid" 2>/dev/null
  if [[ -n "$stage" ]]; then mountpoint -q "$stage" && umount "$stage"; rmdir "$stage"; fi
  if $mounted; then umount "$cache" 2>/dev/null || umount -l "$cache"; fi
  $made_cache && rmdir "$cache" 2>/dev/null # only if bluetoothd hasn't put anything in it since
  if dmsetup info "$dm_name" >/dev/null 2>&1 && ! dmsetup remove "$dm_name"; then
    echo "warning: device-mapper device $dm_name is still in use; remove it by hand once $cache is" \
      "unmounted: dmsetup remove $dm_name; losetup -d $loopdev; rm -f $img" >&2
    return
  fi
  [[ -n "$loopdev" ]] && losetup -d "$loopdev"
  [[ -n "$img" ]] && rm -f "$img"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

if ((slow_ms > 0)); then
  # A RAM-backed image (in /dev/shm) behind dm-delay: reads immediate, writes and flushes wait slow_ms.
  # The cache's current files are copied in first, so devices already cached behave as before. Setup (mkfs, the copy)
  # runs on a plain linear table; the delay is switched on just before the mount, so it doesn't slow the setup.
  modprobe dm-delay
  img=$(mktemp /dev/shm/bluez-cache-fsync.XXXXXX)
  truncate -s 64M "$img"
  loopdev=$(losetup --find --show "$img")
  sectors=$(($(blockdev --getsz "$loopdev")))
  dmsetup create "$dm_name" --table "0 $sectors linear $loopdev 0"
  mkfs.ext4 -q -F "/dev/mapper/$dm_name"
  [[ -d "$cache" ]] || { mkdir "$cache" && chmod 0700 "$cache" && made_cache=true; } # the mount point
  stage=$(mktemp -d)
  mount "/dev/mapper/$dm_name" "$stage"
  cp -a "$cache/." "$stage/" || { echo "error: copying $cache to the scratch device failed; nothing mounted" >&2; exit 1; }
  chmod 0700 "$stage"
  umount "$stage" && rmdir "$stage"
  stage=""
  # Writes and flushes wait slow_ms (older dm-delay takes no separate flush group).
  dmsetup reload "$dm_name" --table "0 $sectors delay $loopdev 0 0 $loopdev 0 $slow_ms $loopdev 0 $slow_ms" \
    2>/dev/null || dmsetup reload "$dm_name" --table "0 $sectors delay $loopdev 0 0 $loopdev 0 $slow_ms"
  dmsetup resume "$dm_name"
  mount "/dev/mapper/$dm_name" "$cache"
  mounted=true
fi

snapshot() { # path inode sha256, one line per cache file; none if the adapter has no cache/ yet
  [[ -d "$cache" ]] || return 0
  find "$cache" -maxdepth 1 -type f ! -name '*.*' -printf '%p %i\n' 2>/dev/null |
    while read -r f i; do printf '%s %s %s\n' "${f##*/}" "$i" "$(sha256sum <"$f" | cut -c1-64)"; done
}
devices() { # BD addresses of the adapter's device objects, one per line
  busctl --list tree org.bluez | sed -n "s#^$apath/dev_\\([0-9A-F_]*\\)\$#\\1#p" | tr _ : | sort
}

{
  echo "bluetoothd $ver ($exe), pid $pid; adapter ${apath##*/} $aaddr; TemporaryTimeout $tt s"
  echo "kernel $(uname -r); cache $(findmnt -n -o FSTYPE,SOURCE --target "$cache" | tr -s ' ')"
  echo "scan ${scan}s, then watch ${wait}s; slow storage: $( ((slow_ms > 0)) && echo "dm-delay ${slow_ms} ms" || echo off)"
} | tee "$out/env.txt"

strace -f -ttt -T -y -e trace=fsync,fdatasync,rename,renameat,renameat2 -p "$pid" -o "$out/strace.txt" \
  2>"$out/strace.err" &
spid=$!
sleep 1
# No trace, no evidence: a verdict on an empty trace would read like "no fsync". (strace prints its "attached"
# lines to stderr once it has the process.)
if ! kill -0 "$spid" 2>/dev/null || ! grep -q "attached" "$out/strace.err"; then
  echo "error: strace couldn't attach to bluetoothd (pid $pid):" >&2
  cat "$out/strace.err" >&2
  exit 1
fi

# D-Bus ping loop: "<epoch seconds> <round trip ms>" per line. A blocked main loop answers late.
(
  while :; do
    t0=$(date +%s.%N)
    busctl --timeout=60 call org.bluez / org.freedesktop.DBus.Peer Ping >/dev/null 2>&1 || true
    t1=$(date +%s.%N)
    awk -v a="$t0" -v b="$t1" 'BEGIN{printf "%.3f %.1f\n", a, (b-a)*1000}'
    sleep 0.05
  done
) >"$out/ping.txt" &
ppid_=$!
sleep 3 # a baseline before the scan

n0=$(devices | wc -l)
t_scan=$(date +%s.%N)
echo "scanning ${scan}s ..."
# On the adapter being measured: bluetoothctl scans with its default controller unless told otherwise. The pauses
# give it time to list the controllers before "select", and to stop discovery before stdin closes.
{ sleep 1; echo "select $aaddr"; sleep 0.5; echo "scan on"; sleep "$scan"; echo "scan off"; sleep 1; } |
  bluetoothctl >"$out/scan.txt" 2>&1 || true
grep -q "Controller $aaddr" "$out/scan.txt" || echo "warning: bluetoothctl output names no controller $aaddr (see scan.txt)" >&2
t_stop=$(date +%s.%N)
devices >"$out/devices-after-scan.txt"
n1=$(wc -l <"$out/devices-after-scan.txt")
snapshot >"$out/cache-before.txt"
echo "scan stopped: $n0 -> $n1 device objects; watching ${wait}s for them to expire ..."
sleep "$wait"
# Let a rewrite still in progress finish (slow storage), at most 60 s more: wait until no cache fsync has completed
# for 5 s AND bluetoothd answers a D-Bus ping within 1 s. strace logs an fsync only once it returns, so one still
# blocked is invisible in the log -- but it holds bluetoothd's main loop, which then can't answer the ping.
for _ in $(seq 60); do
  last=$(grep -E 'f(data)?sync\([0-9]+<[^>]*/cache' "$out/strace.txt" 2>/dev/null | tail -1 |
    grep -oE '[0-9]{9,}\.[0-9]+' | head -1 || true)
  if [[ -z "$last" ]] || awk -v l="$last" -v n="$(date +%s.%N)" 'BEGIN{exit !(n - l >= 5)}'; then
    busctl --timeout=1 call org.bluez / org.freedesktop.DBus.Peer Ping >/dev/null 2>&1 && break
  fi
  sleep 1
done
t_end=$(date +%s.%N)
devices >"$out/devices-after-wait.txt"
n2=$(wc -l <"$out/devices-after-wait.txt")
snapshot >"$out/cache-after.txt"
kill "$ppid_" 2>/dev/null || true
ppid_=""
kill "$spid" 2>/dev/null || true
wait "$spid" 2>/dev/null || true
spid=""
echo "after: $n2 device objects"

python3 - "$out" "$cache" "$t_scan" "$t_stop" "$t_end" "$n1" "$n2" "$slow_ms" <<'PY' | tee "$out/report.txt"
import re, sys, statistics as st
out, cache, t_scan, t_stop, t_end, n1, n2, slow = sys.argv[1:]
t_scan, t_stop, t_end = float(t_scan), float(t_stop), float(t_end)

def snap(name):
    d = {}
    for ln in open(f"{out}/{name}"):
        f, ino, sha = ln.split()
        d[f] = (ino, sha)
    return d
before, after = snap("cache-before.txt"), snap("cache-after.txt")
unchanged_rewrites = sorted(f for f in before if f in after and after[f][1] == before[f][1] and after[f][0] != before[f][0])
changed = sorted(f for f in before if f in after and after[f][1] != before[f][1])
removed = sorted(f for f in before if f not in after)
def addrs(name): return {ln.strip() for ln in open(f"{out}/{name}") if ln.strip()}
expired_addrs = addrs("devices-after-scan.txt") - addrs("devices-after-wait.txt")
# Expired devices that had a cache file: the ones a buggy bluetoothd rewrites, a fixed one leaves alone.
candidates = sorted(a for a in expired_addrs if a in before)
rewritten = [a for a in candidates if a in unchanged_rewrites]

fs = []  # (epoch, secs, path); strace -ttt gives epoch seconds
for ln in open(f"{out}/strace.txt"):
    m = re.search(r"(\d+\.\d+) f(?:data)?sync\((\d+)<([^>]*)>\) = \S+ <([\d.]+)>", ln)
    if m and re.search(r"/cache(/|$)", m.group(3)):  # cache files and the cache directory itself
        fs.append((float(m.group(1)), float(m.group(4)), m.group(3)))
scan_fs = [x for x in fs if x[0] < t_stop]
exp_fs = [x for x in fs if x[0] >= t_stop]

pings = [tuple(map(float, ln.split())) for ln in open(f"{out}/ping.txt") if ln.strip()]
base = [ms for t, ms in pings if t < t_scan] or [ms for t, ms in pings]
exp_p = [(t, ms) for t, ms in pings if t >= t_stop]
med = st.median(base) if base else 0.0
worst = max(exp_p, key=lambda p: p[1]) if exp_p else (0.0, 0.0)

def ms(x): return f"{x * 1000:.0f} ms"
print()
print(f"device objects after the scan: {n1}, after the wait: {n2} ({len(expired_addrs)} expired)")
print(f"cache files after the scan: {len(before)}; rewritten with UNCHANGED content during the expiry: "
      f"{len(unchanged_rewrites)}; changed: {len(changed)}; removed: {len(removed)}")
print(f"fsync on cache/ during the scan: {len(scan_fs)}"
      + (f" (max {ms(max(s for _, s, _ in scan_fs))})" if scan_fs else ""))
print(f"fsync on cache/ after the scan (expiry): {len(exp_fs)}"
      + (f", total {ms(sum(s for _, s, _ in exp_fs))}, max {ms(max(s for _, s, _ in exp_fs))}" if exp_fs else ""))
print(f"D-Bus ping to bluetoothd: baseline median {med:.0f} ms; worst during expiry {worst[1]:.0f} ms"
      + (f" at +{worst[0] - t_stop:.1f} s after the scan" if exp_p else ""))
slow_pings = [(t, v) for t, v in exp_p if v > med + 100]
for t, v in slow_pings[:10]:
    near = [x for x in exp_fs if t - 1.0 <= x[0] <= t + v / 1000]
    tag = f"  <- {len(near)} cache fsync(s) in that window, longest {ms(max(s for _, s, _ in near))}" if near else ""
    print(f"  ping +{t - t_stop:6.1f} s  {v:6.0f} ms{tag}")
# The fsyncs that belong to the unchanged rewrites: GLib's temp file "<peer>.XXXXXX" for one of those files.
# Anything else in the window (a pairing, another client's write) is reported, but proves nothing.
rewrite_fs = [x for x in exp_fs if x[2].rsplit("/", 1)[-1].split(".")[0] in unchanged_rewrites]
dir_fs = [x for x in exp_fs if not re.search(r"/cache/", x[2])]  # the cache directory itself, after a rename
other_fs = [x for x in exp_fs if x not in rewrite_fs and x not in dir_fs]
print(f"  of those: {len(rewrite_fs)} for the unchanged rewrites, {len(dir_fs)} on the cache directory, "
      f"{len(other_fs)} for other cache files")
print()
expired = len(expired_addrs)
print(f"expired devices with a cache file: {len(candidates)}; of those rewritten unchanged: {len(rewritten)}")
if rewritten:
    print(f"REPRODUCED: {expired} temporary device(s) expired and bluetoothd rewrote {len(rewritten)} of their "
          f"unchanged cache files ({len(rewrite_fs)} file fsync(s)) on its main loop"
          + (f"; worst D-Bus ping {worst[1]:.0f} ms" if exp_p else "") + ".")
elif expired == 0:
    print("INCONCLUSIVE: no device expired (nothing advertising nearby, or another client kept discovery on).")
elif not candidates:
    print("INCONCLUSIVE: the devices that expired had no cache file (no name seen); run again, or scan longer.")
else:
    print(f"NOT REPRODUCED: {len(candidates)} expired device(s) had a cache file and none was rewritten with unchanged "
          "content -- what a fixed bluetoothd gives, though not proof of one.")
print(f"logs: {out}")
PY
