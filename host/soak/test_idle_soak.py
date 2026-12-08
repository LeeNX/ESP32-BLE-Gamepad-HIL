"""Idle soak: one board, short cycles, for as long as the rig is idle (docs/TODO.md "Idle soak", hil/soak.py).

Not part of the suite: pytest.ini's testpaths is host/tests, so only a run that names this file collects it.
tester/idle-soak.sh does, holding the rig lock, with the settings in the environment:

    HIL_SOAK_DIR        session directory (soak.csv, session.json, summary.md); required
    HIL_SOAK_RUNS       runs in this session (default 1)
    HIL_SOAK_RUN_S      length of one run in seconds (default 900)
    HIL_SOAK_CHECK_S    longest time between two checks for a yield request (default 300); the check also runs
                        between cycles and during each cycle's idle wait, so in practice it's every few seconds
    HIL_SOAK_CYCLE_S    one cycle's length: the work, then an idle wait on the open link (default 60)
    HIL_SOAK_SAMPLES    paced events per input kind per cycle (default 30)
    HIL_SOAK_RECONNECT_EVERY  kept-bond reconnect every N cycles (default 5; 0 = never). Every reconnect makes BlueZ
                        rewrite the bond's files (<adapter>/<peer>/info, attributes) on the host's disk: on an SD-card
                        host that's ~100 KiB of card writes each time
    HIL_SOAK_COPY_TO    rsync destination: the session directory goes to DEST/running/ after every run (best effort)
    HIL_SOAK_COPY_KEY   ssh key for that copy

A cycle: one `STATS?` sample, paced button / axis / hat events timed to evdev, a battery level set and read back over
GATT, an Output and Feature report round trip (on a profile that has them), then a strict reconnect with the kept
bond (disconnect, connect, no pairing) every few cycles. The board is never reset or reflashed during a session: a restart (its uptime
going backwards) is a finding and stops the session.
"""

import fcntl
import json
import os
import pathlib
import socket
import subprocess
import time
from contextlib import contextmanager

import pytest

from hil import bluetooth as bt
from hil import hidraw, latency, soak
from hil.evdev_utils import find_gamepad
from hil.mcustats import parse_stats


def _env(name, default):
    v = os.environ.get(name, "").strip()
    return type(default)(v) if v else default


RUNS = _env("HIL_SOAK_RUNS", 1)
RUN_S = _env("HIL_SOAK_RUN_S", 900)
CHECK_S = _env("HIL_SOAK_CHECK_S", 300)
CYCLE_S = min(_env("HIL_SOAK_CYCLE_S", 60), CHECK_S)
SAMPLES = _env("HIL_SOAK_SAMPLES", 30)
RECONNECT_EVERY = _env("HIL_SOAK_RECONNECT_EVERY", 5)
# As tester/remote-host-check.sh: a link that never gets established (HCI 0x3e) is retried.
CONNECT_RETRIES = 2


class Preempted(Exception):
    pass


@contextmanager
def _pair_lock():
    """conftest's pair.lock (one bluetoothctl agent at a time on the adapter), for when lanes share a host."""
    path = soak.CACHE / "pair.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        yield


def _stats(dut):
    """One `STATS?` reading, {} if it failed. After a timeout its reply may still arrive and answer the next command
    (or the next attempt, with an uptime from before a restart): a PONG-only PING reads past it, as mcustats does."""
    try:
        return parse_stats(dut.command("STATS?", timeout=2.0, retries=0))
    except Exception:  # noqa: BLE001 -- a missed sample leaves the columns blank, nothing more
        try:
            dut.command("PING", timeout=2.0, prefixes=("PONG",), retries=0)
        except Exception:  # noqa: BLE001 -- best effort
            pass
        return {}


def _links(dut):
    """The board's connection count (STATS? links=), or None if the sample failed."""
    return _stats(dut).get("links")


def _evdev_alive(dev):
    try:
        dev.capabilities()
        return True
    except OSError:
        return False


def _connect(mac):
    """Connect with the stored keys, never pair. Returns (error or None, the retries' errors)."""
    errs = []
    with _pair_lock(), bt.BtCtl() as c:
        while True:
            err = c.connect_error(mac)
            if err is None and bt.is_connected(mac):
                return None, errs
            if err is None:
                err = "not connected"
            else:
                err = err.removeprefix("Failed to connect: ").removeprefix(
                    "org.bluez.Error.Failed "
                )
                err = err or "no reply from bluetoothctl"
            if len(errs) >= CONNECT_RETRIES:
                return f"connect failed ({err})", errs
            errs.append(err)
            time.sleep(2)


def _attach(name, cap):
    """Point the capture at the gamepad's (new) evdev node."""
    dev = find_gamepad(name, timeout=15)
    try:
        cap.dev.close()
    except Exception:  # noqa: BLE001 -- the old node is usually gone already
        pass
    cap.dev = dev


def _reconnect(mac, name, cap):
    """The kept-bond reconnect: drop the link, connect again with the bond, wait for GATT and the evdev node.
    Returns (seconds, error); error "" means OK."""
    bt.disconnect(mac)
    for _ in range(10):
        if bt._device_prop(mac, "Connected") == "false":
            break
        time.sleep(1)
    else:
        return None, "the old link never dropped"
    time.sleep(3)
    t = time.monotonic()
    err, retries = _connect(mac)
    note = (
        f" after {len(retries)} retr{'y' if len(retries) == 1 else 'ies'} ({'; '.join(retries)})"
        if retries
        else ""
    )
    if err:
        return None, err + note
    if not bt.wait_services_resolved(mac):
        return None, "GATT services never resolved" + note
    try:
        _attach(name, cap)
    except TimeoutError:
        return None, "no evdev node after the reconnect" + note
    took = time.monotonic() - t
    if not bt.is_bonded(mac):
        return took, "bond gone after the reconnect" + note
    return round(took, 2), ("" if not retries else f"OK{note}")


def _recover(mac, name, cap):
    """The link dropped by itself (nobody asked): bring it back the same way. Raises if it can't. A yield request
    is checked on every attempt: with the board unreachable this can take minutes."""
    for _ in range(5):
        req = soak.yield_requested()
        if req is not None:
            raise Preempted(req.get("run_id") or req.get("who") or "?")
        if not bt.is_connected(mac):
            err, _ = _connect(mac)
            if err:
                time.sleep(5)
                continue
        if bt.wait_services_resolved(mac):
            try:
                _attach(name, cap)
                return
            except TimeoutError:
                pass
        time.sleep(5)
    raise RuntimeError(f"lost the link to {mac} and could not bring it back")


def _report_roundtrip(dut, cfg, mac, cycle):
    """Output report host -> device and Feature report both ways, through hidraw. None if the profile has neither."""
    if not cfg.get("out") and not cfg.get("feat"):
        return None
    node = hidraw.find_node(mac=mac)
    if node is None:
        return False
    rid = int(cfg["_raw"].split("reportId=")[1].split(" ")[0])
    ok = True
    with hidraw.HidRaw(node) as h:
        if cfg.get("out"):
            payload = bytes((cycle + i) & 0xFF for i in range(cfg["out"]))
            h.write_output(rid, payload)
            time.sleep(0.3)
            recv, data = dut.output_report()
            ok &= bool(recv) and data[: cfg["out"]] == payload
        if cfg.get("feat"):
            n = cfg["feat"] - 1  # the last byte doesn't round-trip (test_feature_report.py USABLE)
            payload = bytes((cycle * 3 + i) & 0xFF for i in range(cfg["feat"]))
            h.set_feature(rid, payload)
            recv, data = dut.feature_report()
            ok &= bool(recv) and data[:n] == payload[:n]
            # and device -> host: a distinct payload set on the board, read with GET_FEATURE
            back = bytes((cycle * 5 + 0x80 + i) & 0xFF for i in range(cfg["feat"]))
            dut.set_feature_report(back)
            ok &= h.get_feature(rid, cfg["feat"])[:n] == back[:n]
    return ok


def _battery(dut, mac, cycle):
    """Set a level, read it back over GATT. None if GATT reads aren't available here."""
    try:
        from hil import gatt
    except ImportError:
        return None
    level = (cycle * 7) % 101
    dut.battery(level)
    time.sleep(1.0)
    try:
        return gatt.read_battery_level(mac) == level
    except ImportError:  # dbus_fast is imported only when a read runs
        return None
    except Exception:  # noqa: BLE001 -- a failed read is a failed check, not a crashed soak
        return False


def _copy_off(session):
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


def _wait_checking(seconds, last_check, late):
    """Sleep `seconds`, looking for a yield request every few seconds. Returns the time of the last check.
    A gap since the previous check (`last_check`) longer than HIL_SOAK_CHECK_S, from work that ran long, is
    appended to `late` in seconds: noted in session.json, not a failure."""
    end = time.monotonic() + seconds
    while True:
        now = time.monotonic()
        if now - last_check > CHECK_S:
            late.append(round(now - last_check))
            print(f"[soak] {now - last_check:.0f} s since the last yield check (bound {CHECK_S} s)")
        req = soak.yield_requested()
        last_check = time.monotonic()
        if req is not None:
            raise Preempted(req.get("run_id") or req.get("who") or "?")
        left = end - time.monotonic()
        if left <= 0:
            return last_check
        time.sleep(min(5.0, left))


def _restarted(up, now, prev):
    """True if the board restarted since the previous sample `prev` = (up_ms, monotonic s): its uptime went
    backwards, or grew by less than the time that passed (a restart after a short-uptime sample can still read
    higher). Monotonic, so a host clock step isn't read as a restart; 5 s of slack covers the sample's own timing."""
    if up is None or prev is None:
        return False
    prev_up, prev_t = prev
    return up < prev_up or up < prev_up + (now - prev_t) * 1000 - 5000


_STATS_COLUMNS = (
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
)


def test_idle_soak(connected_dut, gamepad, bt_mac, rigcfg):
    session = pathlib.Path(os.environ.get("HIL_SOAK_DIR", ""))
    if not os.environ.get("HIL_SOAK_DIR"):
        pytest.skip("HIL_SOAK_DIR not set: run this through tester/idle-soak.sh")
    session.mkdir(parents=True, exist_ok=True)
    dut, (_, cap) = connected_dut, gamepad
    name, mac = rigcfg["device_name"], bt_mac
    cfg = dut.config()
    lane = f"{socket.gethostname()}/{bt.adapter()[0]}/{rigcfg['name']}"
    meta_path = session / "session.json"
    try:
        meta = json.loads(meta_path.read_text())
    except (OSError, ValueError):
        meta = {}
    meta.update(
        lane=lane,
        board=rigcfg["name"],
        profile=rigcfg["profile"],
        firmware=dut.firmware_id(),
        mac=mac,
        runs=RUNS,
        run_s=RUN_S,
        cycle_s=CYCLE_S,
        disks=sorted(soak.block_writes()),
    )
    meta_path.write_text(json.dumps(meta, indent=2) + "\n")
    log = soak.SoakLog(session / "soak.csv")

    # BlueZ must not reconnect the board by itself: the soak does it, and counts a link that drops on its own.
    bt.untrust(mac)
    # ended: "done" only when every run finished; a restart or a yield says so, anything else is an error.
    cycle, prev, ended, failure, late = 0, None, None, None, []
    # A baseline before any work, so a restart before cycle 1's sample (or one _recover() papers over) is caught too.
    # Without one, cycle 1's sample becomes it.
    base = _stats(dut)
    if base.get("up") is not None:
        prev = (base["up"], time.monotonic())
    # The link went mid-cycle: the drop is counted in that cycle's row, the recovery runs at the next cycle's start.
    recover_next = False
    last_check = time.monotonic()

    def cycle_work(row, t0, run_end):
        """One cycle's work, filling `row`. Returns a failure message if the board restarted, else None."""
        nonlocal prev, last_check, recover_next
        row["link_drops"] = row["link_recover"] = 0
        if recover_next or not _evdev_alive(cap.dev):
            if not recover_next:
                row["link_drops"] = 1
                print(f"[soak] cycle {cycle}: the link dropped by itself; reconnecting")
            _recover(mac, name, cap)
            recover_next = False
            row["link_recover"] = 1
        stats = dut.mcu.sample(dut, "soak", f"cycle{cycle}") if getattr(dut, "mcu", None) else {}
        row.update(
            up_ms=stats.get("up"),
            reset=stats.get("reset"),
            temp_c=stats.get("temp"),
            **{k: stats.get(k) for k in _STATS_COLUMNS},
        )
        up, now = stats.get("up"), time.monotonic()
        row["up_wall"] = f"{time.time():.3f}"
        if _restarted(up, now, prev):
            return f"{name} restarted during the soak (reset={stats.get('reset')}, up {up} ms)"
        if up is not None:
            prev = (up, now)

        try:
            dut.reset()
            cap.drain()
            kinds = (
                ["button"]
                + (["axis"] if cfg.get("axes") else [])
                + (["hat"] if cfg.get("hats") else [])
            )
            for kind in kinds:
                r = latency.input_latency(
                    dut, cap, kind, cfg, n=SAMPLES if kind != "hat" else max(4, SAMPLES // 2)
                )
                row[f"{kind}_p50"] = r["e2e"].get("p50")
                row[f"{kind}_p99"] = r["e2e"].get("p99")
                row[f"{kind}_drop"] = r["dropped"]
                row["events"] = (row.get("events") or 0) + r["n"]
            dut.reset()
            b = _battery(dut, mac, cycle)
            row["battery_ok"] = "" if b is None else int(b)
            rr = _report_roundtrip(dut, cfg, mac, cycle)
            row["reports_ok"] = "" if rr is None else int(rr)
            dropped = False
        except OSError:
            if _evdev_alive(cap.dev):
                raise
            # The link went mid-cycle: counted here, so a drop in the last cycle isn't lost; the next cycle's start
            # brings it back before its STATS? sample, the way the summary's connection count expects.
            print(f"[soak] cycle {cycle}: the link dropped mid-cycle; recovering next cycle")
            row["link_drops"] = 1
            recover_next = dropped = True

        if not dropped and RECONNECT_EVERY and cycle % RECONNECT_EVERY == 0:
            took, err = _reconnect(mac, name, cap)
            row["reconnect_s"], row["reconnect_err"] = took, err
            # How many connections the board counted for it: 1, or more when a link came up and dropped on the way
            # (seen: a supervision timeout mid-reconnect that BlueZ papered over with a second one).
            after = _links(dut)
            if after is not None and stats.get("links") is not None:
                row["reconnect_links"] = after - stats["links"]
            if err and not err.startswith("OK"):
                print(f"[soak] cycle {cycle}: reconnect FAILED: {err}")
                if not bt.is_connected(mac):
                    _recover(mac, name, cap)
        row["bluetoothd_rss_kb"] = soak.bluetoothd_rss_kb()
        row["serial_fail"] = dut.failed_attempts
        row["serial_junk"] = dut.junk_bytes

        # The idle part of the cycle: the link stays up with nothing to send, checking for a yield request.
        idle = max(0.0, min(CYCLE_S - (time.monotonic() - t0), run_end - time.monotonic()))
        last_check = _wait_checking(idle, last_check, late)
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
            _copy_off(session)
        else:
            # A restart during the last idle wait would otherwise end as "done": one more sample decides.
            stats = {}
            for _ in range(3):
                stats = _stats(dut)
                if stats.get("up") is not None:
                    break
                time.sleep(1)
            # After the last CSV row: kept in session.json, so a restart found here has its reset= on record too.
            meta["final_check"] = {k: stats.get(k) for k in ("up", "reset", "links", "disc")}
            if stats.get("up") is None:
                ended = "error: no STATS? reply from the board at the end"
                failure = f"{name}: couldn't read the board at the end of the soak"
            elif _restarted(stats.get("up"), time.monotonic(), prev):
                ended = "board restarted"
                failure = f"{name} restarted during the last cycle (reset={stats.get('reset')})"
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
            _copy_off(session)  # after a yield, idle-soak.sh copies once the rig is released
    if failure:
        pytest.fail(failure)
