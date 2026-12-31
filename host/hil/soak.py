"""Idle soak: long runs on an idle rig, for what minutes-long CI runs can't show (docs/TODO.md "Idle soak").

tester/idle-soak.sh takes the rig lock and runs host/soak/test_idle_soak.py, which repeats short cycles (paced input,
battery, a kept-bond reconnect) against one board for a number of runs, appends one row per cycle to
<session>/soak.csv, and checks for a yield request between cycles. This module is the part both of them share: the
yield-request file, the CSV, the host-side readings, and the summary.

    python3 host/hil/soak.py summary <session dir>     # Markdown: heap trend, latency, reconnects, card writes
    python3 host/hil/soak.py report [root] [--last N] [--since DATE]   # Markdown over every session under root
                                                        # (default $HIL_SOAK_ROOT, else /tmp/esp32-hil-soak): totals
                                                        # (time, cycles, input events), a row each, a line per board;
                                                        # --since the last release's date: what it had behind it
    python3 host/hil/soak.py file <session dir> [root]   # fold an ended session into root's day records
                                                        # (YYYY/MM/YYYY-MM-DD.csv/.jsonl/.md), remove its dir, print
                                                        # "<day> <id>"
    python3 host/hil/soak.py tidy [root] [--keep ID...] # file sessions left in root/running (killed: quiet for 2 h)
                                                        # or in the old root/sessions layout; "<day> <id>" a line
    python3 host/hil/soak.py import <results root> [root]   # file the sessions desktop hosts shipped
                                                        # (<results root>/*/<host>/<id>/, desktop/unattended.py) that
                                                        # ended with a cycle and aren't filed yet; "<day> <id>" a line
    python3 host/hil/soak.py yield [--run-id ID] [--pending] [--force]   # ask a running soak to give the rig
                                                        # up (exit 1 if no soak holds it here); --pending
                                                        # also marks a waiter (what CI does: it removes both later)
    python3 host/hil/soak.py pending                    # exit 0 if a yield request or pending marker exists
    python3 host/hil/soak.py should-start [--cooldown-min N]   # exit 0 if a soak may start now, else 1 and why
                                                        # (tester/soak-scheduler.sh)
    python3 host/hil/soak.py answered                   # the soak has stopped: remove the yield request it answered
    python3 host/hil/soak.py clear                      # remove the yield request and the pending marker
    python3 host/hil/soak.py blockwrites                # sectors written per block device, as JSON

Stdlib only and no `hil.*` imports, like riglock.py: the wrapper runs it by path before any venv is involved.

A **lane** is one host adapter driving one board: "<host>/<adapter>/<board>". Every file and row carries it, so lanes
on several hosts (or, later, several on one host) can be told apart and put side by side.
"""

import csv
import datetime as dt

# Windows: a desktop host's soak (soakcycle) reads no rig lock and files no records.
try:
    import fcntl
except ImportError:
    fcntl = None
import json
import os
import pathlib
import sys
import tempfile
import time

CACHE = (
    pathlib.Path(os.environ.get("XDG_CACHE_HOME") or (pathlib.Path.home() / ".cache")) / "esp32-hil"
)
# Written by whoever wants the rig (CI, a local test run, `soak.py yield`); a soak checks for it between cycles,
# stops cleanly and releases the lock. "pending" says someone is waiting for the lock: no soak starts or resumes
# while it exists. Both are JSON {"run_id", "ts", "who"}, plus "wait_s" when the writer waits longer than STALE_S.
YIELD_REQUEST = CACHE / "yield-request"
PENDING = CACHE / "pending"
# Each waiter that may share the rig with others writes its own yield-request.<id> and pending.<id>
# (tester/rig-lock.sh, CI's rig session), so one that gets the lock or gives up and removes its own files can't take
# another waiter's with them.


def _markers(base):
    """`base` and every `<base>.<id>`, not the writers' temp files or stale cleanup's."""
    out = [base]
    try:
        out += sorted(
            p for p in CACHE.glob(base.name + ".*") if not p.name.endswith((".tmp", ".stale"))
        )
    except OSError:
        pass
    return out


def _first_live(base):
    for path in _markers(base):
        r = _read_marker(path)
        if r is not None:
            return r
    return None


# Older than CI's lock wait (`flock -w 2700`): whoever wrote it is gone without cleaning up (runner lost, SIGKILL), so
# it is ignored and removed, or one killed job would stop soaks for good. A marker that says its writer waits longer
# ("wait_s", a local `rig-lock.sh --wait`) lives that long instead.
STALE_S = 2700

# Columns of <session>/soak.csv, one row per cycle. Board figures come from `STATS?` (hil/mcustats.py has the
# meanings); the latency columns are milliseconds from the serial write to the evdev event (hil/latency.py, "e2e").
FIELDS = (
    "wall",  # host time.time() at the end of the cycle
    "lane",
    "run",  # 1.. within the session
    "cycle",  # 1.. within the session
    "up_ms",
    "up_wall",  # host time.time() when up_ms was sampled (near the cycle's start): what restart checks compare
    "reset",
    "temp_c",
    "cpu0",
    "cpu1",
    "bt",
    "heap",
    "heap_min",
    "heap_big",
    "stack_loop",
    "stack_ble",
    "reports",
    "rssi",
    "links",  # connections since boot, as the board counts them
    "link_ms",  # age of the current connection when sampled (before this cycle's reconnect)
    "disc",  # the board's reason for the last disconnect
    "adv_rescue",  # times since boot the board restarted advertising that stopped by itself (blank: older firmware)
    "adv",  # 1 while the board's NimBLE host says it advertises (blank: older firmware)
    "peers",  # hosts on the board's server peer list
    "live",  # those peers that still have a link: below peers = stale entries
    "adv_refresh",  # advertising-data resends since boot (blank: older firmware)
    "adv_refresh_err",  # those resends the board's stack refused
    "usb_nudge",  # times since boot the board got its stuck USB console going (blank: UART console, older firmware)
    # The live connection's parameters (`PEERINFO?`), sampled with STATS?: the connection this cycle's latency is
    # measured on. A host can hand a board a long peripheral latency, which some controllers (the classic ESP32's)
    # wait out even with a report queued, so one connection's input lags for its whole life.
    "peer_interval_ms",
    "peer_latency",  # connection events the board may skip
    "peer_timeout_ms",
    "button_p50",
    "button_p99",
    "button_drop",
    "axis_p50",
    "axis_p99",
    "axis_drop",
    "hat_p50",
    "hat_p99",
    "hat_drop",
    "events",  # input events sent this cycle, all kinds (each one timed to evdev); the _drop columns are of these
    # Which control the timed input used, where they take turns (desktop hosts; blank: always the first ones).
    "button_id",
    "axis_id",
    "hat_id",
    # The play part (desktop/soakplay.py; blank: none): apart from the timed input, never in `events` or `_drop`.
    "play_inputs",
    "play_missed",  # inputs no report showed
    "play_extra",  # reports of a state nobody asked for
    "play_lag_p50",  # command to report, ms, with input streaming: not comparable with button_p50
    "play_lag_p99",
    "play_rest",  # 1: everything back at rest at the end
    "play_seed",  # the session's: with the cycle number, it gives the same play again
    "battery_ok",  # GATT read-back of the level just set (blank: not checked)
    "reports_ok",  # Output/Feature report round trip (blank: the profile has none)
    "reconnect_s",  # kept-bond reconnect time (blank: not attempted this cycle)
    "reconnect_err",  # why it failed ("" = OK)
    "reconnect_links",  # connections the board counted for that reconnect: 1, more if a link dropped on the way
    "link_drops",  # unplanned link losses seen this cycle (the evdev node vanished), at its start or mid-cycle
    "link_recover",  # 1: this cycle brought a dropped link back before its STATS? sample
    "bluetoothd_rss_kb",
    "disk_write_kb",  # written to the host's persistent block devices during this cycle (all writers, not just us)
    "serial_fail",  # cumulative SerialDev.failed_attempts
    "serial_junk",  # cumulative SerialDev.junk_bytes
    "cycle_s",
)


def _now():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


# --- yield request / pending marker -----------------------------------------------------------------------------
def _read_marker(path):
    """The marker's JSON (or {} for an empty/garbled one), None if absent or stale. A stale one is removed."""
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    try:
        body = json.loads(path.read_text() or "{}")
        if not isinstance(body, dict):
            body = {}
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        body = {}
    try:
        life = max(STALE_S, int(body.get("wait_s") or 0) + 60)
    except (TypeError, ValueError):
        life = STALE_S
    if time.time() - st.st_mtime > life:
        _remove_stale(path, st)
        return None
    return body


def _remove_stale(path, st):
    """Remove `path` only if it is still the stale file `st` describes. Writers replace markers atomically, so a fresh
    one can land between the stat() and an unlink(), which would then delete it. Moved aside first, checked, and put
    back (unless a newer one has arrived meanwhile) if it isn't the stale one."""
    aside = path.with_name(f"{path.name}.{os.getpid()}.stale")
    try:
        os.rename(path, aside)
    except OSError:
        return
    try:
        if os.stat(aside).st_ino != st.st_ino:
            try:
                os.link(aside, path)  # fails if a newer one is already there: that one wins
            except OSError:
                pass
    finally:
        try:
            os.unlink(aside)
        except OSError:
            pass


def yield_requested():
    """A live yield request, anyone's (dict, maybe empty), else None."""
    return _first_live(YIELD_REQUEST)


def pending():
    """A yield request or a pending marker, whichever is live (dict), else None."""
    r = _first_live(YIELD_REQUEST)
    return r if r is not None else _first_live(PENDING)


def request_yield(run_id="", who="", mark_pending=False):
    """Ask a soak to stop. mark_pending also says "I'm waiting for the lock" (no soak starts or resumes until the
    waiter removes it): CI does both and removes both once it holds the lock. The soak removes only the yield request
    (yield_done), so it can't take the rig straight back before the waiter gets it."""
    CACHE.mkdir(parents=True, exist_ok=True)
    body = {"run_id": run_id, "ts": _now(), "who": who or os.environ.get("USER", "?")}
    # pending first: a soak that answers the yield in between then still finds a waiter, and doesn't start again.
    for path in (PENDING, YIELD_REQUEST) if mark_pending else (YIELD_REQUEST,):
        # A temp file of its own, so two writers at once can't replace each other's.
        fd, tmp = tempfile.mkstemp(dir=CACHE, prefix=path.name + ".", suffix=".tmp")
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(body) + "\n")
        os.replace(tmp, path)


def soak_holding():
    """True if this cache's rig-status.json says a preemptible idle soak holds the rig: the soak that reads this
    cache's yield request. A --ram-cache soak (tester/idle-soak.sh) has its own cache; XDG_CACHE_HOME selects it.
    The status file outlives a holder killed with SIGKILL, so the lock itself must be held too."""
    try:
        st = json.loads((CACHE / "rig-status.json").read_text())
    except (OSError, ValueError):
        return False
    if not (st.get("state") == "busy" and bool((st.get("run") or {}).get("preemptible"))):
        return False
    return _lock_held()


def _lock_held():
    """True if someone holds rig.lock (tester/rig-lock.sh's flock): a non-blocking try that would get it says not."""
    if fcntl is None:  # no rig here
        return False
    try:
        fd = os.open(CACHE / "rig.lock", os.O_RDONLY)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except OSError:
        return True  # can't tell: trust the status file
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def _parse_ts(ts):
    try:
        t = dt.datetime.fromisoformat(str(ts))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def why_not_start(cooldown_s):
    """None if an idle soak may start now, else why not: someone holds the rig or waits for it, or the rig's last
    run that wasn't a soak (CI, a local test) finished less than `cooldown_s` ago. A soak that ended by itself needs
    no cooldown: the next can follow straight on."""
    if pending() is not None:
        return "someone is waiting for the rig"
    # The lock first, then the status: a holder writes its "idle" status before it releases the lock, so a status read
    # after a free lock is never older than the run that just ended.
    held = _lock_held()
    try:
        st = json.loads((CACHE / "rig-status.json").read_text())
    except (OSError, ValueError):
        st = {}
    if held:
        run = st.get("run") if st.get("state") == "busy" else None
        if not run:  # the holder takes the lock a moment before it writes its status
            return "the rig is busy (holder not recorded yet)"
        return (
            f"the rig is busy ({run.get('who', '?')}: {run.get('what') or run.get('mode') or '?'})"
        )
    last = st.get("last") or {}
    if last and last.get("mode") != "idle-soak":
        fin = _parse_ts(last.get("finished"))
        if fin is not None:
            age = (dt.datetime.now(dt.timezone.utc) - fin).total_seconds()
            if age < cooldown_s:
                return (
                    f"cooling down: {last.get('who', '?')} ({last.get('what') or '?'}) finished "
                    f"{int(age // 60)} min ago, a soak waits {int(cooldown_s // 60)}"
                )
    return None


def yield_done():
    """The soak has stopped: every yield request is answered. Waiters' pending markers stay theirs to remove."""
    for path in _markers(YIELD_REQUEST):
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def clear():
    for path in (*_markers(YIELD_REQUEST), *_markers(PENDING)):
        try:
            path.unlink()
        except FileNotFoundError:
            pass


# --- host-side readings -------------------------------------------------------------------------------------------
def bluetoothd_rss_kb():
    """bluetoothd's resident memory in KiB, or None. /proc/<pid>/status is readable for any user."""
    for p in pathlib.Path("/proc").glob("[0-9]*"):
        try:
            if (p / "comm").read_text().strip() != "bluetoothd":
                continue
            for line in (p / "status").read_text().splitlines():
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
        except (OSError, ValueError, IndexError):
            continue
    return None


def block_writes():
    """{device: sectors written} for the persistent block devices (SD card, SSD, USB disk), from /sys/block/*/stat.
    RAM-backed and virtual ones (zram, loop, ram, dm-*) are left out: writing to those is what a soak should do.
    Sectors are 512 bytes whatever the device's own sector size."""
    out = {}
    for dev in sorted(pathlib.Path("/sys/block").glob("*")):
        if dev.name.startswith(("zram", "loop", "ram", "dm-", "md", "sr")):
            continue
        try:
            fields = (dev / "stat").read_text().split()
            out[dev.name] = int(fields[6])  # field 7: sectors written
        except (OSError, ValueError, IndexError):
            continue
    return out


def writes_kb(before, after):
    """KiB written between two block_writes() readings, over all devices; "" (not measured) when there were none to
    read: a host with no /sys/block (macOS, Windows) writes nothing it can be held to, not 0 KiB."""
    if not before:
        return ""
    return sum(max(0, after.get(d, 0) - n) for d, n in before.items()) // 2


# --- the CSV --------------------------------------------------------------------------------------------------------
class SoakLog:
    def __init__(self, path):
        self.path = pathlib.Path(path)
        self.cols = None  # the file's header, once write() has checked it

    def _header(self):
        """The columns to write under. A file left by an older or newer FIELDS (an output directory reused across
        versions, as the Mac's manual command does) keeps its rows, under a header widened to FIELDS plus any column
        only it has, as _append_rows() does for the day files: appending under the old header would put the new
        columns' values under other names."""
        if self.cols is not None:
            return self.cols
        self.path.parent.mkdir(parents=True, exist_ok=True)
        old_cols, old = [], []
        if self.path.exists():
            with self.path.open(newline="") as f:
                r = csv.DictReader(f)
                old_cols, old = list(r.fieldnames or []), list(r)
        want = list(FIELDS) + [c for c in old_cols if c not in FIELDS]
        if old_cols != want:
            tmp = self.path.with_name(self.path.name + ".tmp")
            with tmp.open("w", newline="") as f:
                w = csv.DictWriter(f, fieldnames=want, restval="", extrasaction="ignore")
                w.writeheader()
                w.writerows(old)
            os.replace(tmp, self.path)
        self.cols = want
        return want

    def write(self, row):
        cols = self._header()
        with self.path.open("a", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols, restval="")
            w.writerow({k: ("" if row.get(k) is None else row.get(k)) for k in FIELDS})


def read_rows(path):
    """The CSV's rows, minus any without a wall time: a row cut short (read while it's appended, or a session killed
    mid-write) would otherwise break every sum over the file."""
    try:
        with open(path, newline="") as f:
            # DictReader fills a short row's missing columns with None.
            return [
                r
                for r in csv.DictReader(f)
                if None not in r.values() and _num(r.get("wall")) is not None
            ]
    except OSError:
        return []


# --- summary --------------------------------------------------------------------------------------------------------
def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def slope_per_hour(rows, key):
    """Least-squares slope of `key` against wall time, in units per hour; None with fewer than 3 points."""
    pts = [(float(r["wall"]), _num(r.get(key))) for r in rows]
    pts = [(t, v) for t, v in pts if v is not None]
    if len(pts) < 3:
        return None
    n = len(pts)
    mt = sum(t for t, _ in pts) / n
    mv = sum(v for _, v in pts) / n
    den = sum((t - mt) ** 2 for t, _ in pts)
    if den == 0:
        return None
    return sum((t - mt) * (v - mv) for t, v in pts) / den * 3600


def steps(rows, key):
    """[(cycle, change)] for every sample where `key` differs from the one before."""
    out, prev = [], None
    for r in rows:
        v = _num(r.get(key))
        if v is None:
            continue
        if prev is not None and v != prev:
            out.append((r.get("cycle"), v - prev))
        prev = v
    return out


def restarts(rows):
    """Rows where the board restarted since the row before: its uptime went backwards, or grew by less than the
    wall time between them (a restart soon after a short-uptime sample still reads higher), with 5 s of slack.
    Timed by up_wall, when the uptime was sampled: `wall` is the cycle's end, and cycle lengths differ."""
    out, prev = [], None
    for r in rows:
        up, wall = _num(r.get("up_ms")), _num(r.get("up_wall") or r.get("wall"))
        if up is not None and wall is not None:
            if prev is not None and (up < prev[0] or up < prev[0] + (wall - prev[1]) * 1000 - 5000):
                out.append(r)
            prev = (up, wall)
    return out


def _dur(seconds):
    seconds = int(max(0, seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h{m:02d}m" if h else f"{m}m{s:02d}s"


def _med(vals):
    vals = sorted(v for v in vals if v is not None)
    if not vals:
        return None
    mid = len(vals) // 2
    return vals[mid] if len(vals) % 2 else (vals[mid - 1] + vals[mid]) / 2


def _rise(meta, rows, key):
    """The rise of the board's `key` counter (adv_rescue, usb_nudge) over a session: baseline sample, the rows, the
    final sample (each where present), summed over the steps the board didn't restart in, by restarts()' test (uptime
    grew by the wall time between the samples, 5 s of slack): its counter starts again at 0 on a restart. A step
    without both wall times can't show that it didn't, so it isn't counted. 0 for firmware without the counter."""
    pts = [
        (_num(p.get(up)), _num(p.get(wall)), _num(p.get(key)))
        for p, up, wall in [
            (meta.get("baseline") or {}, "up", "wall"),
            *((r, "up_ms", "up_wall") for r in rows),
            (meta.get("final_check") or {}, "up", "wall"),
        ]
    ]
    pts = [p for p in pts if p[0] is not None and p[2] is not None]
    return int(
        sum(
            b - a
            for (ua, wa, a), (ub, wb, b) in zip(pts, pts[1:])
            if wa is not None
            and wb is not None
            and ub >= ua
            and ub >= ua + (wb - wa) * 1000 - 5000
            and b > a
        )
    )


def summary(session_dir):
    """Markdown for one session directory (soak.csv + session.json)."""
    d = pathlib.Path(session_dir)
    rows = read_rows(d / "soak.csv")
    try:
        meta = json.loads((d / "session.json").read_text())
    except (OSError, ValueError):
        meta = {}
    lane = meta.get("lane") or (rows[0]["lane"] if rows else d.name)
    lines = [f"### Idle soak: {lane}", ""]
    if not rows:
        lines.append(f"No cycles recorded. End: {meta.get('ended', 'unknown')}.")
        return "\n".join(lines) + "\n"
    # wall is each cycle's end: the first cycle's length goes on top, or one cycle would read as 0 s.
    t0, t1 = float(rows[0]["wall"]), float(rows[-1]["wall"])
    span = t1 - t0 + (_num(rows[0].get("cycle_s")) or 0)
    runs = max(int(r["run"]) for r in rows)
    lines += [
        f"- **Session:** {meta.get('started', '?')}, {_dur(span)} over {len(rows)} cycles in {runs} run(s); "
        f"ended: {meta.get('ended', 'still running?')}",
        f"- **Firmware:** {meta.get('firmware', '?')}; profile {meta.get('profile', '?')}; "
        f"host commit {meta.get('commit', '?')}",
    ]
    if meta.get("level"):
        sent = sum(int(_num(r.get("events")) or 0) for r in rows)
        lines.append(
            f"- **Level:** {meta['level']} ({meta.get('cycle_s', '?')} s cycles, up to {meta.get('samples', '?')} "
            f"inputs per kind); {sent} inputs sent"
        )
    if meta.get("watch"):
        lines.append("- **Watched:** opened shared, so other programs could read the board too")
    up0 = _num(rows[0].get("up_ms"))
    if up0 is not None:
        lines.append(
            f"- **Board uptime at the start:** {_dur(up0 / 1000)} (trends below cover the board's uptime "
            "only if it did not restart)"
        )
    rs = restarts(rows)
    if rs:
        lines.append(
            f"- **Board restarted {len(rs)} time(s)**: "
            + ", ".join(f"cycle {r['cycle']} (reset={r.get('reset') or '?'})" for r in rs)
        )

    lines += ["", "| | start | end | min | trend |", "|---|---|---|---|---|"]
    for key, label in (
        ("heap", "free heap (B)"),
        ("heap_min", "lowest free heap (B)"),
        ("heap_big", "largest free block (B)"),
        ("bluetoothd_rss_kb", "bluetoothd RSS (KiB)"),
        ("temp_c", "board temp (C)"),
    ):
        vals = [_num(r.get(key)) for r in rows]
        vals = [v for v in vals if v is not None]
        if not vals:
            continue
        # The heap figures move in a few steps (a one-off allocation) or not at all: a per-hour slope over a single
        # step reads like a leak. A few changes are listed as steps; anything busier gets the slope.
        st = steps(rows, key) if key.startswith("heap") else None
        if st is not None and len(st) <= 3:
            trend = (
                "flat"
                if not st
                else ", ".join(f"{d:+g} at cycle {c}" for c, d in st)
                + ("; flat since" if st[-1][0] != rows[-1].get("cycle") else "")
            )
        else:
            s = slope_per_hour(rows, key)
            trend = "n/a" if s is None else f"{s:+.0f}/h" if abs(s) >= 1 else f"{s:+.2f}/h"
        lines.append(f"| {label} | {vals[0]:g} | {vals[-1]:g} | {min(vals):g} | {trend} |")
    if span < 3600:
        lines += [
            "",
            f"_Trends over {_dur(span)} are noise more than signal: read them across sessions, or from a "
            "session of an hour or more._",
        ]

    lines += ["", "| input | p50 (ms) | p99 worst (ms) | dropped |", "|---|---|---|---|"]
    for kind in ("button", "axis", "hat"):
        if not any(r.get(f"{kind}_drop") not in (None, "") for r in rows):
            continue  # not measured in this session
        p50 = _med([_num(r.get(f"{kind}_p50")) for r in rows])
        p99 = [_num(r.get(f"{kind}_p99")) for r in rows]
        p99 = max((v for v in p99 if v is not None), default=None)
        drops = sum(int(_num(r.get(f"{kind}_drop")) or 0) for r in rows)
        fmt = lambda v: "n/a" if v is None else f"{v:.1f}"  # noqa: E731 -- every event lost: no latency
        lines.append(f"| {kind} | {fmt(p50)} | {fmt(p99)} | {drops} |")

    lines += _control_lines(rows)
    pl = _play_facts(rows)
    if pl:
        secs = (_num(meta.get("play_s")) or 0) * pl["cycles"]
        rate = f" ({pl['inputs'] / secs:.0f} a second)" if secs else ""
        lines += [
            "",
            f"- **Play:** {pl['inputs']} inputs in {pl['cycles']} cycles of {meta.get('play_s', '?')} s"
            f"{rate}, "
            f"{pl['missed']} missed, {pl['extra']} unexpected reports, "
            f"back at rest {pl['rest']}/{pl['cycles']}; lag p50 {_ms(pl['lag_p50'])}, worst p99 "
            f"{_ms(pl['lag_p99'])}; seed {', '.join(pl['seeds']) or '?'}",
        ]
        by = ((meta.get("input_diag") or {}).get("play") or {}).get("missed_by") or {}
        if by:
            lines.append(
                "  - missed, by control: "
                + ", ".join(f"{c} {n}" for c, n in sorted(by.items(), key=lambda kv: -kv[1]))
            )

    params = {}
    for r in rows:
        if r.get("peer_interval_ms") not in (None, ""):
            key = (r["peer_interval_ms"], r.get("peer_latency"), r.get("peer_timeout_ms"))
            params.setdefault(key, []).append(_num(r.get("button_p50")))
    if params:
        # One line per parameter set: how many cycles ran on it and their median button p50, so a session that mixes
        # a fast and a slow kind of connection shows which is which.
        def one(k, v):
            p50 = _med(v)
            return f"{k[0]} ms / latency {k[1]} / timeout {k[2]} ms x{len(v)} (button p50 {'n/a' if p50 is None else f'{p50:.1f}'} ms)"

        lines += [
            "",
            "- **Connection parameters (PEERINFO?), per cycle:** "
            + "; ".join(one(k, v) for k, v in sorted(params.items(), key=lambda kv: -len(kv[1]))),
        ]

    rec = [r for r in rows if r.get("reconnect_s") or r.get("reconnect_err")]
    # "OK after N retries (...)": it reconnected, the retries are only noted
    ok = [r for r in rec if not r.get("reconnect_err") or r["reconnect_err"].startswith("OK")]
    lines.append("")
    if rec:
        times = sorted(_num(r["reconnect_s"]) for r in ok if _num(r.get("reconnect_s")) is not None)
        tstr = f", median {_med(times):.1f} s, worst {times[-1]:.1f} s" if times else ""
        lines.append(f"- **Kept-bond reconnects:** {len(ok)}/{len(rec)} OK{tstr}")
        # disc= is sampled at the start of a cycle, so the board's status after this reconnect is in the next row. It
        # is the board's *last* disconnect or failed attempt, not necessarily the drop's own reason.
        next_disc = {rows[i]["cycle"]: rows[i + 1].get("disc") for i in range(len(rows) - 1)}
        for r in rec:
            n = _num(r.get("reconnect_links"))
            if n is not None and n > 1:
                lines.append(
                    f"  - cycle {r['cycle']}: took {int(n)} connections (a link dropped on the way; "
                    f"the board's last disc= after it: {next_disc.get(r['cycle']) or '?'})"
                )
            if r.get("reconnect_err"):  # failures and retried successes alike
                lines.append(f"  - cycle {r['cycle']}: {r['reconnect_err']}")
    # The board's own count: every reconnect the soak asked for adds one, and so does a link that dropped and came
    # back. More than that means connections nobody asked for (BlueZ reconnecting by itself, another host).
    # Counted between the first and last rows that have a count: a reconnect asked for in row i shows in row i+1's
    # sample; a recovery at a cycle's start shows in that cycle's own.
    have = [i for i, r in enumerate(rows) if _num(r.get("links")) is not None]
    if len(have) >= 2 and not restarts(rows):
        i0, i1 = have[0], have[-1]
        counted = int(_num(rows[i1]["links"]) - _num(rows[i0]["links"]))
        asked = sum(1 for r in rows[i0:i1] if r.get("reconnect_s") or r.get("reconnect_err"))
        rec_key = "link_recover" if "link_recover" in rows[0] else "link_drops"  # older CSVs
        asked += sum(int(_num(r.get(rec_key)) or 0) for r in rows[i0 + 1 : i1 + 1])
        extra = counted - asked
        lines.append(
            f"- **Connections the board counted:** {counted} "
            f"(asked for {asked}{f', **{extra} unexplained**' if extra > 0 else ''})"
        )
    # The board's count since boot of advertising it restarted after it stopped by itself (hil_runner advRescue()):
    # without it, such a board stays dark -- no host reconnects, no GATT scan finds it -- until it resets.
    # Bounded by the samples before cycle 1 and after the last cycle (session.json), so a rescue during the last
    # cycle's reconnect counts too. Summed over the steps where the board didn't restart (uptime went up), so a
    # restart loses only the step it falls in.
    n = _rise(meta, rows, "adv_rescue")
    if n:
        lines.append(
            f"- **Advertising the board restarted by itself (adv_rescue):** {n} "
            "(each one a board that would have gone dark until a reset)"
        )
    n = _rise(meta, rows, "usb_nudge")
    if n:
        lines.append(
            f"- **Stuck USB console the board got going by itself (usb_nudge):** {n} "
            "(each one a console that would have stayed silent until replugged)"
        )
    # One sample per cycle, after that cycle's reconnect was asked for in the cycle before: so with a reconnect every
    # cycle, each sample's reason is one disconnect. 0x13 is the host closing the link (the soak's own disconnect).
    reasons = {}
    for r in rows:
        if r.get("disc"):
            reasons[r["disc"]] = reasons.get(r["disc"], 0) + 1
    if reasons:
        lines.append(
            "- **The board's last disconnect or failed-attempt status (disc=), per sample:** "
            + ", ".join(f"{k} x{v}" for k, v in sorted(reasons.items()))
        )
    drops = sum(int(_num(r.get("link_drops")) or 0) for r in rows)
    if drops:
        lines.append(f"- **Unplanned link drops:** {drops}")
    bat = [r for r in rows if r.get("battery_ok") != ""]
    if bat:
        lines.append(
            f"- **Battery read-back:** {sum(r['battery_ok'] == '1' for r in bat)}/{len(bat)} OK"
        )
    rep = [r for r in rows if r.get("reports_ok") != ""]
    if rep:
        lines.append(
            f"- **Output/Feature reports:** {sum(r['reports_ok'] == '1' for r in rep)}/{len(rep)} OK"
        )
    last = rows[-1]
    if (_num(last.get("serial_fail")) or 0) or (_num(last.get("serial_junk")) or 0):
        lines.append(
            f"- **Serial path:** {last.get('serial_fail')} failed command attempts, "
            f"{last.get('serial_junk')} junk bytes"
        )
    if meta.get("late_yield_checks_s"):
        lines.append(
            f"- **Yield checks later than the bound:** {len(meta['late_yield_checks_s'])} "
            f"(longest {max(meta['late_yield_checks_s'])} s)"
        )
    # By the cycles' own readings: a blank disk_write_kb is a cycle with nothing to read (writes_kb), not 0 KiB.
    kbs = [_num(r.get("disk_write_kb")) for r in rows]
    got = [v for v in kbs if v is not None]
    if not meta.get("disks") and not any(got):
        got = []  # no devices at the start and only zeros: sessions from before the blank wrote 0 for unmeasured
    if got:
        missing = len(kbs) - len(got)
        lines.append(
            f"- **Written to persistent storage during the session:** {int(sum(got))} KiB"
            + (f", incomplete: {missing} of {len(kbs)} cycles unmeasured" if missing else "")
            + f" (whole host, all writers: {', '.join(meta.get('disks') or []) or 'devices not listed'})"
        )
    else:
        lines.append(
            "- **Written to persistent storage during the session:** not measured (no block devices to read here: "
            "it reads Linux's /sys/block)"
        )
    return "\n".join(lines) + "\n"


def _ms(v):
    return "n/a" if v is None else f"{v:.1f} ms"


def _play_facts(rows):
    """The play part over a session's rows, or None if none of them has one."""
    mine = [r for r in rows if _num(r.get("play_inputs")) is not None]
    if not mine:
        return None
    total = lambda k: sum(int(_num(r.get(f"play_{k}")) or 0) for r in mine)  # noqa: E731
    p99 = [v for v in (_num(r.get("play_lag_p99")) for r in mine) if v is not None]
    return {
        "cycles": len(mine),
        **{k: total(k) for k in ("inputs", "missed", "extra", "rest")},
        "lag_p50": _med([_num(r.get("play_lag_p50")) for r in mine]),
        "lag_p99": max(p99, default=None),
        "seeds": list(dict.fromkeys(r["play_seed"] for r in mine if r.get("play_seed"))),
    }


def _control_lines(rows):
    """Which controls the timed input went round, and any that stand out: one with drops, or whose median p50 is well
    over its kind's (half as much again, and 5 ms)."""
    said, odd = [], []
    for kind in ("button", "axis", "hat"):
        by = {}
        for r in rows:
            # Only if it ran: a link lost before this kind leaves the id with nothing measured.
            ran = _num(r.get(f"{kind}_p50")) is not None or (_num(r.get(f"{kind}_drop")) or 0) > 0
            if ran and r.get(f"{kind}_id") not in (None, ""):
                by.setdefault(str(r[f"{kind}_id"]), []).append(r)
        if not by:
            continue
        said.append(f"{len(by)} {kind if len(by) == 1 else {'axis': 'axes'}.get(kind, kind + 's')}")
        p50 = {c: _med([_num(r.get(f"{kind}_p50")) for r in rs]) for c, rs in by.items()}
        usual = _med(list(p50.values()))
        for c, rs in by.items():
            drops = sum(int(_num(r.get(f"{kind}_drop")) or 0) for r in rs)
            slow = None not in (p50[c], usual) and p50[c] > max(1.5 * usual, usual + 5)
            if drops or slow:
                odd.append(
                    f"  - {kind} {c}: {drops} dropped, p50 {_ms(p50[c])} (usual {_ms(usual)}), {len(rs)} cycle(s)"
                )
    if not said:
        return []
    return ["", f"- **Timed in turn:** {', '.join(said)}; {len(odd) or 'none'} standing out", *odd]


DEFAULT_ROOT = os.environ.get("HIL_SOAK_ROOT") or "/tmp/esp32-hil-soak"


def _session_facts(d):
    """One session directory reduced to what `report` shows; None if it has neither a CSV nor session.json."""
    d = pathlib.Path(d)
    try:
        meta = json.loads((d / "session.json").read_text())
    except (OSError, ValueError):
        meta = {}
    return _facts_from(d.name, read_rows(d / "soak.csv"), meta)


def _facts_from(sid, rows, meta):
    """A session's rows and session.json reduced to what `report` shows; None if it has neither."""
    if not rows and not meta:
        return None
    lane = meta.get("lane") or (rows[0]["lane"] if rows else "")
    board = meta.get("board") or (lane.rsplit("/", 1)[-1] if lane else sid)
    span = 0.0
    if rows:
        span = (
            float(rows[-1]["wall"]) - float(rows[0]["wall"]) + (_num(rows[0].get("cycle_s")) or 0)
        )
    rec = [r for r in rows if r.get("reconnect_s") or r.get("reconnect_err")]
    rec_ok = [r for r in rec if not r.get("reconnect_err") or r["reconnect_err"].startswith("OK")]
    rs = restarts(rows)
    # From the board's last restart inside this session on (the whole session when there was none).
    boot_rows = rows[rows.index(rs[-1]) :] if rs else rows

    def first_last(key, rows=rows):
        vals = [_num(r.get(key)) for r in rows]
        vals = [v for v in vals if v is not None]
        return (vals[0], vals[-1]) if vals else (None, None)

    started = meta.get("started") or ""
    if (
        not started and rows
    ):  # still running: session.json is written at its start but has no "started" from pytest
        t = float(rows[0]["wall"]) - (_num(rows[0].get("cycle_s")) or 0)
        started = dt.datetime.fromtimestamp(t, dt.timezone.utc).replace(microsecond=0).isoformat()
    parts = lane.split("/")
    return {
        "dir": sid,
        "board": board,
        # the BLE host that ran it: the lane's first part (<host>/<adapter>/<board>); "" for a session without one
        "host": parts[0] if len(parts) == 3 else "",
        "started": started,
        "span_s": span,
        "ended": meta.get("ended") or ("running" if rows else "no cycles"),
        "cycles": len(rows),
        # None for a session from before the column existed: its events weren't counted, not zero.
        "events": (
            sum(int(_num(r.get("events")) or 0) for r in rows)
            if rows and any(r.get("events") not in (None, "") for r in rows)
            else None
        ),
        "drops": sum(
            int(_num(r.get(f"{k}_drop")) or 0) for r in rows for k in ("button", "axis", "hat")
        ),
        "link_drops": sum(int(_num(r.get("link_drops")) or 0) for r in rows),
        "play": _play_facts(rows),  # None: no play part
        "rec": (len(rec_ok), len(rec)),
        "heap": first_last("heap"),
        "heap_min": first_last("heap_min"),
        "up": first_last("up_ms"),
        # The first and last rows with an uptime: restarts() across two sessions compares these.
        "up_rows": (lambda u: (u[0], u[-1]) if u else (None, None))(
            [r for r in rows if _num(r.get("up_ms")) is not None]
        ),
        "heap_boot": first_last("heap", boot_rows)[0],
        "up_boot": first_last("up_ms", boot_rows)[0],
        "restarts": len(rs),
        # Ended "board restarted" with no CSV row showing it: found by the final check, after the last sample.
        "restart_at_end": _end_kind(meta.get("ended") or "") == "board restarted"
        and not (rs and rs[-1] is rows[-1]),
        "firmware": meta.get("firmware") or "",
        # A desktop host's session (desktop/soak/test_desktop_soak.py): its own Bluetooth and its own boards, best effort.
        "desktop": bool(meta.get("desktop")),
        # The pace it ran at (hil/soaklevels.py); None for a remote host's, and any from before the levels.
        "level": meta.get("level"),
    }


def _end_kind(ended):
    e = str(ended)
    for k in ("done", "preempted", "board restarted", "error", "killed", "running"):
        if e.startswith(k):
            return k
    return "other"


# --- per-day records ------------------------------------------------------------------------------------------------
# A session runs in a directory of its own, <root>/running/<id>/ (soak.csv, session.json, summary.md). Once it has
# ended, `file` folds it into the records of the day it started (UTC) and removes the directory:
#
#   <root>/YYYY/MM/YYYY-MM-DD.csv     every cycle row of the day's sessions, `session` (the id) first
#   <root>/YYYY/MM/YYYY-MM-DD.jsonl   one line per session: {"session", "meta" (session.json), "facts", "facts_v"}
#   <root>/YYYY/MM/YYYY-MM-DD.md      the sessions' summary.md, one after another
#
# Three files a day, where a directory per session (four inodes each, dozens a day) filled the disk's inodes and
# made every report read every CSV again. `report` reads the "facts" (what _session_facts made of the session when
# it was filed) and only goes back to the CSV for a line whose facts are from an older FACTS_V.
RUNNING = "running"
LEGACY = "sessions"  # before the per-day records: one directory per session, all in here
FACTS_V = 2
_MD_MARK = "<!-- soak-session: {} -->"


def _session_day(d, meta, rows):
    """The UTC date a session started, as YYYY-MM-DD: from session.json, else the id's stamp, else its first row."""
    t = _parse_ts(meta.get("started") or "")
    if t is None:
        stamp = d.name.rsplit("-", 1)[-1]
        try:
            t = dt.datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.timezone.utc)
        except ValueError:
            wall = float(rows[0]["wall"]) if rows else d.stat().st_mtime
            t = dt.datetime.fromtimestamp(wall, dt.timezone.utc)
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%d")


def day_paths(root, day):
    """The day's three record files (csv, jsonl, md) for a YYYY-MM-DD date."""
    base = pathlib.Path(root) / day[:4] / day[5:7] / day
    return tuple(base.with_suffix(s) for s in (".csv", ".jsonl", ".md"))


def _repair_tail(path):
    """Cut an unterminated last line off the JSONL (a write cut short by a crash or a full disk), so the next line
    appended isn't glued onto it. Complete lines are kept. Call it holding .file.lock."""
    try:
        with open(path, "rb+") as f:
            data = f.read()
            if data and not data.endswith(b"\n"):
                f.truncate(data.rfind(b"\n") + 1)
    except OSError:
        pass


def _read_jsonl(path):
    out = []
    try:
        with open(path) as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass  # a line cut short by a crash mid-write: the session is filed again from its directory
    except OSError:
        pass
    return out


def _write_atomic(path, text):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def _append_rows(path, sid, rows):
    """Append a session's rows to the day's CSV. Drops rows already there for `sid` (a filing that was cut short) and
    widens the header when the session has columns the file doesn't (a newer FIELDS): the file is rewritten then."""
    cols = ["session"] + list(FIELDS)
    old_cols, old = [], []
    if path.exists():
        with open(path, newline="") as f:
            r = csv.DictReader(f)
            old_cols = list(r.fieldnames or [])
            old = list(r)
    want = old_cols + [c for c in cols if c not in old_cols] if old_cols else cols
    for row in rows:
        want += [c for c in row if c not in want]
    if want == old_cols and not any(r.get("session") == sid for r in old):
        with open(path, "a", newline="") as f:
            w = csv.DictWriter(f, fieldnames=want, restval="", extrasaction="ignore")
            w.writerows({**r, "session": sid} for r in rows)
        return
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=want, restval="", extrasaction="ignore")
        w.writeheader()
        w.writerows(r for r in old if r.get("session") != sid)
        w.writerows({**r, "session": sid} for r in rows)
    os.replace(tmp, path)


def _md_without(text, sid):
    """The day's Markdown minus `sid`'s block (each block starts with its _MD_MARK line)."""
    mark = _MD_MARK.format(sid)
    if mark not in text:
        return text
    head, _, rest = text.partition(mark)
    nxt = rest.find("<!-- soak-session: ")
    return head + (rest[nxt:] if nxt >= 0 else "")


def file_session(
    session_dir, root, ended_if_unset="killed: never finished (filed later)", new=None
):
    """Fold one ended session directory into the day records under `root`, then remove it. Safe to run again on a
    session whose filing was cut short: it's never in a day's records twice. Returns the day (YYYY-MM-DD). `new`, a
    list, gets True appended if this call wrote the records, False if they were there already."""
    import shutil

    d = pathlib.Path(session_dir)
    sid = d.name
    rows = read_rows(d / "soak.csv")
    try:
        meta = json.loads((d / "session.json").read_text())
    except (OSError, ValueError):
        meta = {}
    if not rows and not meta:
        shutil.rmtree(d, ignore_errors=True)  # nothing recorded: nothing to keep
        return None
    meta.setdefault("ended", ended_if_unset)
    day = _session_day(d, meta, rows)
    csv_p, jsonl_p, md_p = day_paths(root, day)
    csv_p.parent.mkdir(parents=True, exist_ok=True)
    with open(pathlib.Path(root) / ".file.lock", "w") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)  # lanes that share a root file one at a time
        _repair_tail(jsonl_p)
        fresh = not any(e.get("session") == sid for e in _read_jsonl(jsonl_p))
        if new is not None:
            new.append(fresh)
        if fresh:
            # CSV and Markdown first, the JSONL line last: a session is filed once its line is there.
            _append_rows(csv_p, sid, rows)
            try:
                md = (d / "summary.md").read_text()
            except OSError:
                md = summary(d)
            old = md_p.read_text() if md_p.exists() else ""
            _write_atomic(
                md_p, _md_without(old, sid) + f"{_MD_MARK.format(sid)}\n{md.rstrip()}\n\n"
            )
            facts = _facts_from(sid, rows, meta)
            line = {"session": sid, "facts_v": FACTS_V, "facts": facts, "meta": meta}
            with open(jsonl_p, "a") as f:
                f.write(json.dumps(line, separators=(",", ":")) + "\n")
                f.flush()
                os.fsync(f.fileno())
    shutil.rmtree(
        d, ignore_errors=True
    )  # anything left is filed again by `tidy`, and skipped: it's in the JSONL
    return day


# A directory under running/ written to within this long may still have a writer: a session in another lane that
# shares the root, or one that has given the rig up after a yield and hasn't filed itself yet. A live session writes
# its CSV every cycle (a minute or so); one killed outright is filed by the first `tidy` after this.
RUNNING_QUIET_S = 2 * 3600


def _last_write(d):
    try:
        return max([d.stat().st_mtime] + [p.stat().st_mtime for p in d.iterdir()])
    except OSError:
        return time.time()  # vanished or unreadable mid-look: leave it alone this time


def tidy(root, keep=(), quiet_s=RUNNING_QUIET_S):
    """File every session directory left under `root`/running (killed before it could file itself) and quiet for
    `quiet_s`, and every one under the old `root`/sessions, except the names in `keep`. Returns (day, id) for each
    session filed."""
    filed = []
    now = time.time()
    for sub in (RUNNING, LEGACY):
        base = pathlib.Path(root) / sub
        try:
            dirs = sorted(p for p in base.iterdir() if p.is_dir() and p.name not in keep)
        except OSError:
            continue
        for p in dirs:
            if sub == RUNNING and now - _last_write(p) < quiet_s:
                continue
            day = file_session(p, root)
            if day:
                filed.append((day, p.name))
        if sub == LEGACY:
            try:
                base.rmdir()  # empty now: the old layout is gone
            except OSError:
                pass
    return filed


def import_desktop(results_root, root):
    """File the soak sessions desktop hosts shipped (desktop/unattended.py sends each one, once it has ended, to
    <results root>/<user>/<host>/<id>/) into `root`'s day records. A session counts once it has ended and run a cycle:
    one that never got going (no link, a profile the host can't read) says nothing about the board. The results root
    may be read-only here: each session is copied into `root`/running/ and filed from there; one already in its day's
    records is skipped. A session that can't be read or filed is left for the next import, with its error, and the
    rest go on. Returns ((day, id) for each session filed, [error, ...])."""
    import shutil

    filed, errors = [], []
    seen = {}  # day -> the ids already in its records, read once per import
    pathlib.Path(root).mkdir(parents=True, exist_ok=True)
    for meta_p in sorted(pathlib.Path(results_root).glob("*/*/*/session.json")):
        d = meta_p.parent
        sid, stage = d.name, None
        # Every step for one session in here: whatever one upload holds (a bad file, odd metadata), it can't stop the
        # others, and its copy never reaches running/, where tidy and report would read it.
        try:
            if any(x.is_symlink() for x in (d, d.parent, d.parent.parent, meta_p, d / "soak.csv")):
                continue  # what's read here must be what was shipped, not a link to elsewhere
            try:
                meta = json.loads(meta_p.read_text())
            except ValueError:
                continue  # still arriving, or not a session's
            if not isinstance(meta, dict) or not meta.get("desktop") or not meta.get("ended"):
                continue  # a suite run's directory, or a session still being shipped
            rows = read_rows(d / "soak.csv")
            if not rows:
                continue
            day = _session_day(d, meta, rows)
            if day not in seen:
                seen[day] = {e.get("session") for e in _read_jsonl(day_paths(root, day)[1])}
            if sid in seen[day]:
                continue
            _facts_from(
                sid, rows, meta
            )  # what filing will make of it, tried before anything is written
            # A staging directory of this call's own (an import run by hand may overlap the scheduler's), outside
            # running/ so tidy never takes it for a session; the copy in it is named <id>, which file_session goes by.
            stage = pathlib.Path(tempfile.mkdtemp(prefix=".import-", dir=root))
            dest = stage / sid
            dest.mkdir()
            # The contents only, not the modes: a read-only source would make a copy file_session can't remove.
            # Not a symlink: the uploader could point one at a file outside the results tree.
            for f in d.iterdir():
                if f.is_file() and not f.is_symlink() and not f.name.startswith("."):
                    shutil.copyfile(f, dest / f.name)
            new = []
            if file_session(dest, root, new=new) and new == [True]:
                filed.append((day, sid))
            seen[day].add(sid)
        except Exception as e:  # noqa: BLE001 -- one upload's problem is reported, not the whole import's
            errors.append(f"{sid}: {type(e).__name__}: {e}")
        finally:
            if stage is not None:
                shutil.rmtree(stage, ignore_errors=True)
    return filed, errors


def _filed_facts(csv_p, jsonl_p):
    """The report facts of every session filed in one day's records."""
    out, stale = [], []
    for e in _read_jsonl(jsonl_p):
        if e.get("facts_v") == FACTS_V and isinstance(e.get("facts"), dict):
            # filed by a soak.py from before the level was a fact: it's in the session's own record
            level = (e.get("meta") or {}).get("level")
            out.append({"level": level, **e["facts"]})
        else:
            stale.append(e)
    if stale:  # facts from an older version: work them out again from the day's CSV
        try:
            with open(csv_p, newline="") as f:
                all_rows = [r for r in csv.DictReader(f) if _num(r.get("wall")) is not None]
        except OSError:
            all_rows = []
        for e in stale:
            f = _facts_from(
                e.get("session", "?"),
                [r for r in all_rows if r.get("session") == e.get("session")],
                e.get("meta") or {},
            )
            if f:
                out.append(f)
    return out


def report(root=DEFAULT_ROOT, last=30, since=None):
    """Markdown over every session under `root`: the day records (YYYY/MM/*.jsonl), sessions still running, and any
    left in the old one-directory-per-session layout. Totals, a row per session (newest first, at most `last`) and a
    line per board. `since` (an ISO date or time, e.g. the last release's) leaves out sessions that started before
    it: the totals then say how much soaking a release had behind it. A board's heap is compared only since its last
    restart: a restart between sessions (a reflash, a switch to another slot, CI) starts the board's heap over, so a
    change across one isn't a trend."""
    if last < 1:
        raise ValueError(f"--last: at least 1 session, not {last}")
    cut = None
    if since:
        cut = _parse_ts(since)
        if cut is None:
            raise ValueError(f"--since: not an ISO date or time: {since}")
    base = pathlib.Path(root)
    facts = []
    first_day = cut.astimezone(dt.timezone.utc).strftime("%Y-%m-%d") if cut else ""
    for jsonl_p in sorted(base.glob("[0-9][0-9][0-9][0-9]/[0-9][0-9]/*.jsonl")):
        if jsonl_p.stem >= first_day:  # a whole day before the cut is skipped unread
            facts += _filed_facts(jsonl_p.with_suffix(".csv"), jsonl_p)
    filed = {f["dir"] for f in facts}
    for sub in (RUNNING, LEGACY):
        try:
            dirs = [p for p in (base / sub).iterdir() if p.is_dir() and p.name not in filed]
        except OSError:
            dirs = []
        facts += [f for f in (_session_facts(d) for d in dirs) if f]
    title = f"## Idle soak report: {base}"
    if cut:
        facts = [f for f in facts if (_parse_ts(f["started"]) or cut) >= cut]
        title += f", sessions since {since}"
    facts.sort(key=lambda f: (f["started"], f["dir"]))
    lines = [title, ""]
    if not facts:
        return "\n".join(lines + ["No sessions."]) + "\n"

    def fmt(v):
        return "?" if v is None else f"{v:g}"

    counted = [f for f in facts if f["events"] is not None]
    events = sum(f["events"] for f in counted)
    dropped = sum(f["drops"] for f in facts)
    # A host counts once it has run a cycle: a session that failed before its first one names a host that didn't soak.
    hosts = sorted({f.get("host") or "" for f in facts if f["cycles"]} - {""})
    # Named: which machines soaked is the point (the release notes quote this line).
    # Always there, 0 included: no host that ran a cycle is a different thing from a report that can't tell.
    on_hosts = f" and {len(hosts)} host(s)" + (f" ({', '.join(hosts)})" if hosts else "")
    lines.append(
        f"**Total:** {len(facts)} session(s) on {len({f['board'] for f in facts})} board(s){on_hosts}, "
        f"{_dur(sum(f['span_s'] for f in facts))} soaked, {sum(f['cycles'] for f in facts)} cycles; "
        + (
            f"{events} input events sent, {dropped} dropped"
            + (
                f" (events counted in {len(counted)} of the sessions)"
                if len(counted) < len(facts)
                else ""
            )
            if counted
            else f"{dropped} input events dropped (events sent not counted: sessions from before the `events` column)"
        )
    )
    desktops = sorted({f["host"] for f in facts if f["cycles"] and f.get("desktop")} - {""})
    if desktops:
        lines += [
            "",
            f"**Desktop hosts:** {', '.join(desktops)}: best effort, soaked while the machine sat idle, on its own "
            "Bluetooth and its own boards (desktop/unattended.py).",
        ]
    lines.append("")

    # The BLE hosts side by side, when more than one soaked (the rig, a remote host over RFC2217).
    if len(hosts) > 1:
        lines += ["### By host", ""]
        for host in hosts:
            mine = [f for f in facts if f.get("host") == host]
            ok = sum(f["rec"][0] for f in mine)
            tot = sum(f["rec"][1] for f in mine)
            lines.append(
                f"- **{host}:** {len(mine)} session(s) on {', '.join(sorted({f['board'] for f in mine}))}, "
                f"{_dur(sum(f['span_s'] for f in mine))} soaked; {sum(f['drops'] for f in mine)} dropped events, "
                f"{sum(f['link_drops'] for f in mine)} link drops, reconnects {ok}/{tot}"
            )
        lines.append("")

    # Side by side, never averaged together: a drop or a slow reconnect that only one level shows is about the load.
    levels = sorted({f.get("level") for f in facts} - {None})
    if levels:
        lines += [
            "### By level",
            "",
            "| level | sessions | soaked | inputs | dropped | link drops | reconnects |",
            "|---|---|---|---|---|---|---|",
        ]
        for level in levels + ([None] if any(not f.get("level") for f in facts) else []):
            mine = [f for f in facts if f.get("level") == level]
            # A session from before its inputs were counted has None: unknown, not zero.
            ran = [f for f in mine if f["cycles"]]
            counted = [f["events"] for f in ran if f["events"] is not None]
            inputs = str(sum(counted)) if counted or not ran else "not counted"
            if counted and len(counted) < len(ran):
                inputs += f" (counted in {len(counted)} of {len(ran)} sessions)"
            lines.append(
                f"| {level or 'none (a remote host, or before levels)'} | {len(mine)} "
                f"| {_dur(sum(f['span_s'] for f in mine))} | {inputs} "
                f"| {sum(f['drops'] for f in mine)} | {sum(f['link_drops'] for f in mine)} "
                f"| {sum(f['rec'][0] for f in mine)}/{sum(f['rec'][1] for f in mine)} |"
            )
        lines.append("")

    # Apart from the timed input: its inputs aren't in the totals above, and its lag isn't the timed latency.
    played = [f for f in facts if f.get("play")]
    if played:
        lines += [
            "### Play",
            "",
            "| board | sessions | inputs | missed | unexpected | back at rest | lag p50 | worst p99 |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for board in sorted({f["board"] for f in played}):
            mine = [f["play"] for f in played if f["board"] == board]
            p99 = [p["lag_p99"] for p in mine if p["lag_p99"] is not None]
            lines.append(
                f"| {board} | {len(mine)} | {sum(p['inputs'] for p in mine)} | {sum(p['missed'] for p in mine)} "
                f"| {sum(p['extra'] for p in mine)} "
                f"| {sum(p['rest'] for p in mine)}/{sum(p['cycles'] for p in mine)} "
                f"| {_ms(_med([p['lag_p50'] for p in mine]))} | {_ms(max(p99, default=None))} |"
            )
        lines.append("")

    lines += ["### By board", ""]
    for board in sorted({f["board"] for f in facts}):
        mine = [f for f in facts if f["board"] == board]
        kinds = {}
        for f in mine:
            kinds[_end_kind(f["ended"])] = kinds.get(_end_kind(f["ended"]), 0) + 1
        ok = sum(f["rec"][0] for f in mine)
        tot = sum(f["rec"][1] for f in mine)
        # Since the board's last restart: within a session (restarts), at a session's end (restart_at_end, after
        # its last sample) or between two (the uptime didn't keep up with the wall time, as in restarts()).
        since = 0
        for i in range(1, len(mine)):
            prev_row, cur_row = mine[i - 1]["up_rows"][1], mine[i]["up_rows"][0]
            if (
                mine[i]["restarts"]
                or mine[i - 1]["restart_at_end"]
                or (prev_row is not None and cur_row is not None and restarts([prev_row, cur_row]))
            ):
                since = i
        boot = mine[since:]
        if mine[-1]["restart_at_end"]:
            # The restart came after the latest session's last sample: nothing to compare since it yet.
            since_restart = "restarted at the end of its latest session, no samples since"
        else:
            # From the first sample after the restart: inside a session, that's partway through it.
            heap0, heap1 = boot[0]["heap_boot"], boot[-1]["heap"][1]
            up0, up1 = boot[0]["up_boot"], boot[-1]["up"][1]
            since_restart = (
                f"since its last restart ({len(boot)} session(s)): heap {fmt(heap0)} -> {fmt(heap1)} B"
                + (f" ({heap1 - heap0:+g})" if heap0 is not None and heap1 is not None else "")
                + f", lowest {fmt(boot[-1]['heap_min'][1])} B"
                + (
                    f" over board uptime {_dur(up0 / 1000)} -> {_dur(up1 / 1000)}"
                    if up0 is not None and up1 is not None
                    else ""
                )
            )
        lines.append(
            f"- **{board}:** {len(mine)} session(s), {_dur(sum(f['span_s'] for f in mine))} soaked ("
            + ", ".join(f"{v} {k}" for k, v in sorted(kinds.items()))
            + f"); {sum(f['drops'] for f in mine)} dropped events, {sum(f['link_drops'] for f in mine)} link drops, "
            f"reconnects {ok}/{tot}. {since_restart[0].upper()}{since_restart[1:]}"
        )
    lines += [
        "",
        "### Sessions, newest first",
        "",
        "| started (UTC) | board | length | ended | cycles | dropped | reconnects | heap start -> end (B) |"
        + (" level |" if levels else ""),
        "|---|---|---|---|---|---|---|---|" + ("---|" if levels else ""),
    ]
    for f in reversed(facts[-last:]):
        lines.append(
            f"| {f['started'][:16].replace('T', ' ') or f['dir']} "
            f"| {f['board']}{' @ ' + f['host'] if len(hosts) > 1 and f.get('host') else ''} | {_dur(f['span_s'])} "
            f"| {str(f['ended'])[:40]}{' (restarted)' if f['restarts'] else ''} | {f['cycles']} | {f['drops']} "
            f"| {f['rec'][0]}/{f['rec'][1]} | {fmt(f['heap'][0])} -> {fmt(f['heap'][1])} |"
            + (f" {f.get('level') or '-'} |" if levels else "")
        )
    if len(facts) > last:
        lines += ["", f"_{len(facts) - last} older session(s) not listed (--last)._"]
    return "\n".join(lines) + "\n"


def main(argv):
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    cmd, rest = argv[0], argv[1:]
    if cmd == "summary" and rest:
        sys.stdout.write(summary(rest[0]))
        return 0
    if cmd == "yield":
        run_id = rest[rest.index("--run-id") + 1] if "--run-id" in rest else ""
        if not soak_holding() and "--force" not in rest:
            print(
                f"no idle soak holds the rig per {CACHE / 'rig-status.json'}: nothing would read the request. "
                "A --ram-cache soak prints its own yield command (XDG_CACHE_HOME=...); --force writes it anyway.",
                file=sys.stderr,
            )
            return 1
        request_yield(run_id, mark_pending="--pending" in rest)
        print(f"yield requested ({YIELD_REQUEST})")
        return 0
    if cmd == "answered":
        yield_done()
        return 0
    if cmd == "report":
        opts = {}
        for opt in ("--last", "--since"):
            if opt in rest:
                i = rest.index(opt) + 1
                if i >= len(rest):
                    print(f"{opt}: needs a value", file=sys.stderr)
                    return 2
                opts[opt] = rest[i]
        try:
            last = int(opts.get("--last", 30))
        except ValueError:
            print("--last: a number of sessions", file=sys.stderr)
            return 2
        since = opts.get("--since")
        pos = [
            a
            for i, a in enumerate(rest)
            if not a.startswith("--") and (i == 0 or rest[i - 1] not in ("--last", "--since"))
        ]
        try:
            sys.stdout.write(report(pos[0] if pos else DEFAULT_ROOT, last, since))
        except ValueError as e:
            print(e, file=sys.stderr)
            return 2
        return 0
    if cmd == "file" and rest:
        root = rest[1] if len(rest) > 1 else DEFAULT_ROOT
        day = file_session(rest[0], root)
        if day:
            print(day, pathlib.Path(rest[0]).name)  # the files: <root>/YYYY/MM/<day>.csv/.jsonl/.md
        return 0
    if cmd == "tidy":
        keep = rest[rest.index("--keep") + 1 :] if "--keep" in rest else []
        pos = rest[: rest.index("--keep")] if "--keep" in rest else rest
        for day, sid in tidy(pos[0] if pos else DEFAULT_ROOT, keep):
            print(day, sid)
        return 0
    if cmd == "import" and rest:
        filed, errors = import_desktop(rest[0], rest[1] if len(rest) > 1 else DEFAULT_ROOT)
        for day, sid in filed:
            print(day, sid)
        for e in errors:
            print(f"import: not filed: {e}", file=sys.stderr)
        return 1 if errors else 0
    if cmd == "should-start":
        mins = float(rest[rest.index("--cooldown-min") + 1]) if "--cooldown-min" in rest else 5
        why = why_not_start(mins * 60)
        print(why or "idle: a soak may start")
        return 1 if why else 0
    if cmd == "pending":
        p = pending()
        if p is None:
            return 1
        print(json.dumps(p))
        return 0
    if cmd == "clear":
        clear()
        return 0
    if cmd == "blockwrites":
        print(json.dumps(block_writes()))
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
