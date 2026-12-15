#!/usr/bin/env python3
"""One unattended desktop run on macOS, for a launchd agent (`unattended/install-agent.sh`) to start every so often.

Each start decides whether to run, and exits quietly if not:

  - another run holds the lock                      -> skip
  - the last run started less than --cooldown ago   -> skip
  - someone used the keyboard/mouse in --idle       -> skip (ioreg HIDIdleTime)

A run then:
  1. holds the Mac awake (`caffeinate -i` for this process's life) and turns Bluetooth on (blueutil);
  2. checks the board over serial ($HIL_PORT) and its link: not connected -> `blueutil --connect` by name; still not,
     and the board has no bond -> `pair-assist.py --auto` (needs Accessibility for this Python under launchd);
  3. runs the desktop suite (`pytest --no-flash`, the board's own profile; $HIL_BUNDLE, $HIL_UNITY_PROBE and the
     other conftest variables pass through), with a time limit;
  4. writes results/unattended/<UTC time>/ (pytest.log, junit.xml, summary.json), points results/unattended/latest
     at it and appends summary.json's line to results/unattended/runs.jsonl.

    .venv/bin/python unattended.py                 # what the agent runs
    .venv/bin/python unattended.py --force         # now: no idle or cooldown check (the lock still holds)
    .venv/bin/python unattended.py --dry-run       # say what it would do, run nothing

Exit 0 for a run whose tests passed and for a skip; 1 for failed tests; 2 for a run that couldn't start (no port,
no board, no BLE link). Standard library only, plus what the suite itself needs.
"""

import argparse
import datetime
import fcntl
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "host"))
from hil.serialdev import SerialDev, SerialError  # noqa: E402

RESULTS = HERE / "results" / "unattended"


def log(msg):
    print(f"{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')} unattended: {msg}", flush=True)


def idle_seconds():
    """Seconds since the last keyboard/mouse/trackpad input (IOHIDSystem HIDIdleTime, ns); None if unreadable."""
    out = subprocess.run(
        ["ioreg", "-c", "IOHIDSystem", "-d", "4"], capture_output=True, text=True
    ).stdout
    m = re.search(r'"HIDIdleTime" = (\d+)', out)
    return int(m.group(1)) / 1e9 if m else None


def last_start():
    """When the last run started (runs.jsonl's last line), as a UTC datetime; None if none."""
    f = RESULTS / "runs.jsonl"
    if not f.exists():
        return None
    lines = [ln for ln in f.read_text().splitlines() if ln.strip()]
    try:
        return datetime.datetime.fromisoformat(json.loads(lines[-1])["started"]) if lines else None
    except (ValueError, KeyError):
        return None


def blueutil(*args):
    if not shutil.which("blueutil"):
        return None
    return subprocess.run(["blueutil", *args], capture_output=True, text=True)


def ensure_link(d, name, summary):
    """Bring the board's link up; record how in summary["link"]. True once the board reports a link and a bond."""

    def up():
        return d.connected() and bool(d.bonds())

    if up():
        summary["link"] = "connected"
        return True
    power = blueutil("--power")
    if power is not None and power.stdout.strip() == "0":
        blueutil("--power", "1")
        time.sleep(5)
    if blueutil("--connect", name) is not None:
        for _ in range(20):
            if up():
                summary["link"] = "reconnected (blueutil)"
                return True
            time.sleep(1)
    if not d.bonds():
        log(f"{name!r} has no bond: pair-assist.py --auto")
        d.close()  # pair-assist opens the port itself; one process on it at a time
        r = subprocess.run(
            [
                sys.executable,
                str(HERE / "pair-assist.py"),
                "--port",
                d.port,
                "--auto",
                "--timeout",
                "90",
            ],
            capture_output=True,
            text=True,
        )
        summary["pair_assist"] = r.stdout[-2000:]
        d._reopen()  # SerialError if the board went away: the caller's failed start
        if up():
            summary["link"] = "paired (pair-assist --auto)"
            return True
    summary["link"] = "down"
    return False


def main(argv=None):
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "--port", default=os.environ.get("HIL_PORT"), help="hil_runner serial port ($HIL_PORT)"
    )
    ap.add_argument(
        "--idle",
        type=float,
        default=float(os.environ.get("HIL_UNATTENDED_IDLE_MIN", 15)),
        help="minutes without keyboard/mouse input before a run (default 15, $HIL_UNATTENDED_IDLE_MIN)",
    )
    ap.add_argument(
        "--cooldown",
        type=float,
        default=float(os.environ.get("HIL_UNATTENDED_COOLDOWN_H", 4)),
        help="hours between run starts (default 4, $HIL_UNATTENDED_COOLDOWN_H)",
    )
    ap.add_argument(
        "--markers",
        default=os.environ.get("HIL_UNATTENDED_MARKERS", ""),
        help="pytest -m expression (default: the suite's own, everything but latency)",
    )
    ap.add_argument(
        "--timeout", type=float, default=1800, help="pytest time limit, seconds (default 1800)"
    )
    ap.add_argument("--force", action="store_true", help="skip the idle and cooldown checks")
    ap.add_argument("--dry-run", action="store_true", help="check whether it would run, then stop")
    a = ap.parse_args(argv)

    RESULTS.mkdir(parents=True, exist_ok=True)
    lock = open(RESULTS / ".lock", "w")  # noqa: SIM115 -- held for the process's life
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log("another run holds the lock: skip")
        return 0

    if not a.force:
        last = last_start()
        now = datetime.datetime.now(datetime.timezone.utc)
        if last and now - last < datetime.timedelta(hours=a.cooldown):
            log(f"last run started {last:%Y-%m-%d %H:%M}Z, under {a.cooldown:g} h ago: skip")
            return 0
        idle = idle_seconds()
        if idle is None or idle < a.idle * 60:
            log(f"Mac in use (idle {idle or 0:.0f} s, need {a.idle:g} min): skip")
            return 0
    if not a.port:
        log("no port: set HIL_PORT (install-agent.sh --port)")
        return 2
    if a.dry_run:
        log(f"would run now on {a.port}")
        return 0

    started = datetime.datetime.now(datetime.timezone.utc)
    out = RESULTS / started.strftime("%Y%m%dT%H%M%SZ")
    out.mkdir(parents=True)
    summary = {
        "started": started.isoformat(),
        "port": a.port,
        "dir": str(out),
        "idle_s": idle_seconds(),
    }
    awake = subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])
    rc = 2
    try:
        try:
            d = SerialDev(a.port)
            d.wait_ready()
            name, cfg = d.device_name(), d.config()
            summary.update(board=d.firmware_id(), name=name, profile=cfg.get("profile"))
            log(f"{name} ({cfg.get('profile')}) on {a.port}")
            linked = ensure_link(d, name, summary)
            d.close()  # pytest opens the port itself
        except (SerialError, OSError) as e:
            summary["error"] = f"board: {e}"
            log(summary["error"])
            return 2
        if not linked:  # the link tests would only skip, and a skip-only run would read as a pass
            summary["error"] = f"no BLE link to {name!r} (blueutil, then pair-assist --auto)"
            log(summary["error"])
            return 2
        log(f"link: {summary['link']}")

        cmd = [
            sys.executable,
            "-m",
            "pytest",
            "--no-flash",
            f"--port={a.port}",
            f"--profile={summary['profile']}",
            f"--junitxml={out / 'junit.xml'}",
            "-p",
            "no:cacheprovider",
            "-ra",
        ]
        if a.markers:
            cmd += ["-m", a.markers]
        summary["pytest"] = cmd[1:]
        log("pytest ...")
        with open(out / "pytest.log", "w") as f:
            try:
                rc = subprocess.run(
                    cmd, cwd=HERE, stdout=f, stderr=subprocess.STDOUT, timeout=a.timeout
                ).returncode
            except subprocess.TimeoutExpired:
                rc, summary["error"] = 2, f"pytest ran past {a.timeout:g} s"
        tail = (out / "pytest.log").read_text().strip().splitlines()[-1:]
        summary["result"] = tail[0] if tail else ""
        summary["pytest_rc"] = rc
        log(f"pytest exit {rc}: {summary['result']}")
        return 0 if rc in (0, 5) else 1  # 5: nothing collected for the markers
    finally:
        awake.terminate()
        summary["finished"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
        with open(RESULTS / "runs.jsonl", "a") as f:
            f.write(json.dumps(summary) + "\n")
        latest = RESULTS / "latest"
        if latest.is_symlink() or latest.exists():
            latest.unlink()
        latest.symlink_to(out.name)


if __name__ == "__main__":
    sys.exit(main())
