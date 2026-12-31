"""One idle-soak session, whatever the BLE host: the cycle loop, the session records and the end check.

host/soak/test_idle_soak.py (the rig and the remote Linux hosts: BlueZ, evdev, hidraw) and desktop/soak/test_desktop_soak.py
(macOS: hidapi, bleak) each give `run_session` a *link*: the host-specific half of a cycle (how input reaches the host,
how a dropped link comes back, GATT and report checks). Everything else is here, so every host's sessions have the same
rows, the same session.json and the same end rules (hil/soak.py reads them all alike).

Settings, from the environment (tester/idle-soak.sh and desktop/unattended.py set them):

    HIL_SOAK_DIR        session directory (soak.csv, session.json, summary.md); required
    HIL_SOAK_RUNS       runs in this session (default 1)
    HIL_SOAK_RUN_S      length of one run in seconds (default 900)
    HIL_SOAK_CHECK_S    longest time between two checks for a yield request (default 300); the check also runs
                        between cycles and during each cycle's idle wait, so in practice it's every few seconds
    HIL_SOAK_CYCLE_S    one cycle's length: the work, then an idle wait on the open link (default 60)
    HIL_SOAK_SAMPLES    paced events per input kind per cycle (default 30)
    HIL_SOAK_SETTLE_MS  wait after each input, ms, on a link that takes one (default: the link's own, 30)
    HIL_SOAK_BUSY_S     most time a cycle spends sending input, shared by the kinds: a host too slow for SAMPLES sends
                        fewer (default 0: no limit), on a link that takes one
    HIL_SOAK_LEVEL      the pace's name, for session.json and the reports (hil/soaklevels.py; default none)
    HIL_SOAK_PLAY_S     seconds of play per cycle, after its timed input (desktop/soakplay.py; default 0: none), on a
                        link that can. The cycle gets that much longer, so the timed input stays the same
    HIL_SOAK_SEED       the play's seed (default: a new one each session, in session.json)
    HIL_SOAK_RECONNECT_EVERY  kept-bond reconnect every N cycles (default 5; 0 = never), on a link that can do one
    HIL_SOAK_COPY_TO    rsync destination: the session directory goes to DEST/running/ after every run (best effort)
    HIL_SOAK_COPY_KEY   ssh key for that copy

A link has:

    alive()                  the link is up (checked at each cycle's start)
    recover(preempt)         bring a dropped link back, or raise; `preempt()` is checked on every attempt
    drain()                  discard queued input
    latency(dut, kind, cfg, n)   paced input of one kind: {"n", "dropped", "e2e": {"p50", "p99", ...}}; "n" is
                             what it sent
    takes_pace               True if latency() also takes settle= / budget_s= (seconds; HIL_SOAK_SETTLE_MS / _BUSY_S).
                             Optional: a link without it runs at its own pace
    rest(dut, cfg)           optional: RESET and whatever else rest means here (the sticks in the middle); else RESET
    pick(cfg, cycle)         optional: choose the controls this cycle's latency() uses: {"button", "axis", "hat"}
    play(dut, cfg, secs, seed)   optional: move the board like someone playing: {"inputs", "missed", "extra",
                             "lag_p50", "lag_p99", "rest"}, or None if it can't be checked on this profile
    battery(dut, cycle)      set a level, read it back over GATT: True / False, None if not checked here
    reports(dut, cfg, cycle) Output and Feature report round trip: True / False, None if the profile has neither
    can_reconnect            True if reconnect() exists here
    reconnect()              the kept-bond reconnect: (seconds or None, error; "" or "OK ..." when it worked)
    connected()              after a failed reconnect: is there a link at all
    lost(exc)                an OSError mid-cycle: True if it came from the link going (else it's raised)
    host_rss_kb()            the host's Bluetooth daemon's resident memory in KiB, or None
"""

import json
import os
import random
import subprocess
import time

from . import soak


def env(name, default):
    v = os.environ.get(name, "").strip()
    return type(default)(v) if v else default


RUNS = env("HIL_SOAK_RUNS", 1)
RUN_S = env("HIL_SOAK_RUN_S", 900)
CHECK_S = env("HIL_SOAK_CHECK_S", 300)
CYCLE_S = min(env("HIL_SOAK_CYCLE_S", 60), CHECK_S)
SAMPLES = env("HIL_SOAK_SAMPLES", 30)
SETTLE_MS = env("HIL_SOAK_SETTLE_MS", 0.0)  # 0: the link's own
BUSY_S = env("HIL_SOAK_BUSY_S", 0.0)  # 0: no limit
PLAY_S = env("HIL_SOAK_PLAY_S", 0.0)  # 0: none
if not 0 <= PLAY_S < float("inf"):
    raise ValueError(f"HIL_SOAK_PLAY_S: {PLAY_S} isn't a number of seconds")
SEED = env("HIL_SOAK_SEED", "")
LEVEL = env("HIL_SOAK_LEVEL", "")
RECONNECT_EVERY = env("HIL_SOAK_RECONNECT_EVERY", 5)


class Preempted(Exception):
    pass


def yield_check():
    """The rig's yield request (hil/soak.py), as a preempt check: raises Preempted if there is one."""
    req = soak.yield_requested()
    if req is not None:
        raise Preempted(req.get("run_id") or req.get("who") or "?")


def stats(dut):
    """One `STATS?` reading, {} if it failed. After a timeout its reply may still arrive and answer the next command
    (or the next attempt, with an uptime from before a restart): a PONG-only PING reads past it, as mcustats does."""
    from .mcustats import parse_stats

    try:
        return parse_stats(dut.command("STATS?", timeout=2.0, retries=0))
    except Exception:  # noqa: BLE001 -- a missed sample leaves the columns blank, nothing more
        try:
            dut.command("PING", timeout=2.0, prefixes=("PONG",), retries=0)
        except Exception:  # noqa: BLE001 -- best effort
            pass
        return {}


def peer(dut):
    """The live connection's parameters (`PEERINFO?`) as soak.csv's peer_* columns; blanks when it fails (no link,
    firmware without it). A link that drops between the board's two lookups reads all zeros: blanks too."""
    try:
        p = dut.peer_info()
    except Exception:  # noqa: BLE001 -- a missed sample leaves the columns blank, as stats() does
        try:
            dut.command("PING", timeout=2.0, prefixes=("PONG",), retries=0)
        except Exception:  # noqa: BLE001 -- best effort
            pass
        return {}
    if not p.get("interval_ms"):
        return {}
    iv = p["interval_ms"]
    return {
        "peer_interval_ms": int(iv) if iv == int(iv) else iv,
        "peer_latency": p["latency"],
        "peer_timeout_ms": p["timeout_ms"],
    }


def links(dut):
    """The board's connection count (STATS? links=), or None if the sample failed."""
    return stats(dut).get("links")


def copy_off(session):
    dest = os.environ.get("HIL_SOAK_COPY_TO", "").strip()
    if not dest:
        return
    ssh = "ssh -o BatchMode=yes -o ConnectTimeout=10"
    key = os.environ.get("HIL_SOAK_COPY_KEY", "").strip()
    if key:
        ssh += f" -o IdentitiesOnly=yes -i {key}"
    try:
        r = subprocess.run(
            # Into DEST/running/: idle-soak.sh files the session at the end and sends the day's records instead.
            [
                "rsync",
                "-a",
                "--timeout=30",
                "-e",
                ssh,
                str(session),
                dest.rstrip("/") + "/running/",
            ],
            capture_output=True,
            text=True,
            timeout=90,
        )
        print(
            f"[soak] copied to {dest}"
            if r.returncode == 0
            else f"[soak] copy to {dest} failed: {(r.stderr or r.stdout).strip()[-200:]}"
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        print(f"[soak] copy to {dest} failed: {e}")


def wait_checking(seconds, last_check, late, preempt=yield_check):
    """Sleep `seconds`, calling `preempt()` (it raises Preempted to stop) every few seconds. Returns the time of the
    last check. A gap since the previous check (`last_check`) longer than HIL_SOAK_CHECK_S, from work that ran long, is
    appended to `late` in seconds: noted in session.json, not a failure."""
    end = time.monotonic() + seconds
    while True:
        now = time.monotonic()
        if now - last_check > CHECK_S:
            late.append(round(now - last_check))
            print(f"[soak] {now - last_check:.0f} s since the last yield check (bound {CHECK_S} s)")
        preempt()
        last_check = time.monotonic()
        left = end - time.monotonic()
        if left <= 0:
            return last_check
        time.sleep(min(5.0, left))


def restarted(up, now, prev):
    """True if the board restarted since the previous sample `prev` = (up_ms, monotonic s): its uptime went
    backwards, or grew by less than the time that passed (a restart after a short-uptime sample can still read
    higher). Monotonic, so a host clock step isn't read as a restart; 5 s of slack covers the sample's own timing."""
    if up is None or prev is None:
        return False
    prev_up, prev_t = prev
    return up < prev_up or up < prev_up + (now - prev_t) * 1000 - 5000


STATS_COLUMNS = (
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
    "links",
    "link_ms",
    "disc",
    "adv_rescue",
    "adv",
    "peers",
    "live",
    "adv_refresh",
    "adv_refresh_err",
    "usb_nudge",
)


def run_session(
    session, dut, link, *, lane, board, profile, mac, name, preempt=yield_check, meta_extra=None
):
    """Soak one board over `link` for HIL_SOAK_RUNS runs; returns a failure message (the board restarted, or couldn't
    be read at the end) or None. The session's records go to `session`; an exception other than Preempted ends the
    session as an error and is raised again."""
    session.mkdir(parents=True, exist_ok=True)
    cfg = dut.config()
    takes_pace = getattr(link, "takes_pace", False)
    settle_ms, busy_s = (SETTLE_MS, BUSY_S) if takes_pace else (0.0, 0.0)
    play_s = PLAY_S if hasattr(link, "play") else 0.0
    seed = SEED or f"{random.randrange(16**8):08x}"
    cycle_len = CYCLE_S + play_s
    to_rest = getattr(link, "rest", lambda dut, cfg: dut.reset())
    meta_path = session / "session.json"
    try:
        meta = json.loads(meta_path.read_text())
    except (OSError, ValueError):
        meta = {}
    meta.update(
        lane=lane,
        board=board,
        profile=profile,
        firmware=dut.firmware_id(),
        mac=mac,
        runs=RUNS,
        run_s=RUN_S,
        cycle_s=CYCLE_S,
        **({"play_s": play_s, "play_seed": seed} if play_s else {}),
        samples=SAMPLES,
        **({"level": LEVEL} if LEVEL else {}),
        **({"settle_ms": settle_ms} if settle_ms else {}),
        **({"busy_s": busy_s} if busy_s else {}),
        disks=sorted(soak.block_writes()),
        **(meta_extra or {}),
    )
    meta_path.write_text(json.dumps(meta, indent=2) + "\n")
    log = soak.SoakLog(session / "soak.csv")
    reconnect_every = RECONNECT_EVERY if link.can_reconnect else 0

    # ended: "done" only when every run finished; a restart or a yield says so, anything else is an error.
    cycle, prev, ended, failure, late = 0, None, None, None, []
    # A baseline before any work, so a restart before cycle 1's sample (or one recover() papers over) is caught too.
    # Without one, cycle 1's sample becomes it.
    base = stats(dut)
    if base.get("up") is not None:
        prev = (base["up"], time.monotonic())
    # The counters a session total needs from before cycle 1's sample (soak.summary(): adv_rescue, usb_nudge).
    meta["baseline"] = {
        "wall": round(time.time(), 3),
        **{k: base.get(k) for k in ("up", "adv_rescue", "usb_nudge")},
    }
    meta_path.write_text(json.dumps(meta, indent=2) + "\n")
    # The link went mid-cycle: the drop is counted in that cycle's row, the recovery runs at the next cycle's start.
    recover_next = False
    last_check = time.monotonic()

    def cycle_work(row, t0, run_end):
        """One cycle's work, filling `row`. Returns a failure message if the board restarted, else None."""
        nonlocal prev, last_check, recover_next
        row["link_drops"] = row["link_recover"] = 0
        if recover_next or not link.alive():
            if not recover_next:
                row["link_drops"] = 1
                print(f"[soak] cycle {cycle}: the link dropped by itself; reconnecting")
            link.recover(preempt)
            recover_next = False
            row["link_recover"] = 1
        s = (
            dut.mcu.sample(dut, "soak", f"cycle{cycle}")
            if getattr(dut, "mcu", None)
            else stats(dut)
        )
        # The restart check's times are the sample's: taken before PEERINFO?, whose timeout and retry (over 6 s)
        # would otherwise outrun restarted()'s 5 s of slack and read a healthy board as restarted.
        up, now = s.get("up"), time.monotonic()
        row["up_wall"] = f"{time.time():.3f}"
        row.update(
            up_ms=up,
            reset=s.get("reset"),
            temp_c=s.get("temp"),
            **{k: s.get(k) for k in STATS_COLUMNS},
            **peer(dut),
        )
        if restarted(up, now, prev):
            return f"{name} restarted during the soak (reset={s.get('reset')}, up {up} ms)"
        if up is not None:
            prev = (up, now)

        try:
            to_rest(dut, cfg)
            link.drain()
            kinds = (
                ["button"]
                + (["axis"] if cfg.get("axes") else [])
                + (["hat"] if cfg.get("hats") else [])
            )
            if hasattr(link, "pick"):
                picked = link.pick(cfg, cycle)
                row.update({f"{k}_id": picked[k] for k in kinds})
            todo = {k: SAMPLES if k != "hat" else max(4, SAMPLES // 2) for k in kinds}
            busy_end = time.monotonic() + busy_s
            for kind in kinds:
                pace = {"settle": settle_ms / 1000} if settle_ms else {}
                if busy_s:
                    # Its share of the time left, by its share of the inputs left: what one kind doesn't use, the
                    # next can.
                    left = max(0.0, busy_end - time.monotonic())
                    pace["budget_s"] = left * todo[kind] / sum(todo.values())
                r = link.latency(dut, kind, cfg, todo.pop(kind), **pace)
                row[f"{kind}_p50"] = r["e2e"].get("p50")
                row[f"{kind}_p99"] = r["e2e"].get("p99")
                row[f"{kind}_drop"] = r["dropped"]
                row["events"] = (row.get("events") or 0) + r["n"]
            to_rest(dut, cfg)
            b = link.battery(dut, cycle)
            row["battery_ok"] = "" if b is None else int(b)
            rr = link.reports(dut, cfg, cycle)
            row["reports_ok"] = "" if rr is None else int(rr)
            if play_s:
                p = link.play(dut, cfg, play_s, f"{seed}/{cycle}")
                if p:
                    row.update({f"play_{k}": v for k, v in p.items()}, play_seed=seed)
            dropped = False
        except OSError as e:
            if not link.lost(e):
                raise
            # The link went mid-cycle: counted here, so a drop in the last cycle isn't lost; the next cycle's start
            # brings it back before its STATS? sample, the way the summary's connection count expects.
            print(f"[soak] cycle {cycle}: the link dropped mid-cycle; recovering next cycle")
            row["link_drops"] = 1
            recover_next = dropped = True

        if not dropped and reconnect_every and cycle % reconnect_every == 0:
            took, err = link.reconnect()
            row["reconnect_s"], row["reconnect_err"] = took, err
            # How many connections the board counted for it: 1, or more when a link came up and dropped on the way
            # (seen: a supervision timeout mid-reconnect that BlueZ papered over with a second one).
            after = links(dut)
            if after is not None and s.get("links") is not None:
                row["reconnect_links"] = after - s["links"]
            if err and not err.startswith("OK"):
                print(f"[soak] cycle {cycle}: reconnect FAILED: {err}")
                if not link.connected():
                    link.recover(preempt)
        row["bluetoothd_rss_kb"] = link.host_rss_kb()
        row["serial_fail"] = dut.failed_attempts
        row["serial_junk"] = dut.junk_bytes

        # The idle part of the cycle: the link stays up with nothing to send, checking for a yield request.
        idle = max(0.0, min(cycle_len - (time.monotonic() - t0), run_end - time.monotonic()))
        last_check = wait_checking(idle, last_check, late, preempt)
        return None

    try:
        for run in range(1, RUNS + 1):
            run_end = time.monotonic() + RUN_S
            print(f"\n[soak] {lane} run {run}/{RUNS}, {RUN_S // 60} min")
            while time.monotonic() < run_end and failure is None:
                cycle += 1
                t0 = time.monotonic()
                disk0 = soak.block_writes()
                row = {"lane": lane, "run": run, "cycle": cycle}
                # The row is written however the cycle ends (a yield, an error mid-cycle): what was measured is kept.
                try:
                    failure = cycle_work(row, t0, run_end)
                finally:
                    row["disk_write_kb"] = soak.writes_kb(disk0, soak.block_writes())
                    row["cycle_s"] = round(time.monotonic() - t0, 1)
                    row["wall"] = f"{time.time():.3f}"
                    log.write(row)
                print(
                    f"[soak] cycle {cycle}: heap {row.get('heap')} min {row.get('heap_min')} "
                    f"button p50 {row.get('button_p50')} ms, reconnect {row.get('reconnect_s')} s "
                    f"{row.get('reconnect_err') or ''}"
                )
            if failure:
                ended = "board restarted"
                break
            (session / "summary.md").write_text(soak.summary(session))
            copy_off(session)
        else:
            # A restart during the last idle wait would otherwise end as "done": one more sample decides.
            s = {}
            for _ in range(3):
                s = stats(dut)
                if s.get("up") is not None:
                    break
                time.sleep(1)
            # After the last CSV row: kept in session.json, so a restart found here has its reset= on record too.
            meta["final_check"] = {
                "wall": round(time.time(), 3),
                **{
                    k: s.get(k) for k in ("up", "reset", "links", "disc", "adv_rescue", "usb_nudge")
                },
            }
            if s.get("up") is None:
                ended = "error: no STATS? reply from the board at the end"
                failure = f"{name}: couldn't read the board at the end of the soak"
            elif restarted(s.get("up"), time.monotonic(), prev):
                ended = "board restarted"
                failure = f"{name} restarted during the last cycle (reset={s.get('reset')})"
            else:
                ended = "done"
    except Preempted as e:
        ended = f"preempted run={e}"
        print(f"\n[soak] yield requested ({e}): stopping after cycle {cycle}")
    except BaseException as e:
        ended = f"error after cycle {cycle}: {type(e).__name__}: {e}"[:300]
        raise
    finally:
        meta["ended"] = ended or "error"
        meta["cycles"] = cycle
        if late:
            meta["late_yield_checks_s"] = late
        meta_path.write_text(json.dumps(meta, indent=2) + "\n")
        (session / "summary.md").write_text(soak.summary(session))
        if not ended or not ended.startswith("preempted"):
            copy_off(session)  # after a yield, idle-soak.sh copies once the rig is released
    return failure
