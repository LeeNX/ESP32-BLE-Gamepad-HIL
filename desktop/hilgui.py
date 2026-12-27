#!/usr/bin/env python3
"""HIL Desktop: a small page in the browser to set up, watch and start the macOS desktop runs, for people who would
rather not use the command line. Double-click `HIL Desktop.command`, or run it by hand:

    .venv/bin/python hilgui.py                # serve on 127.0.0.1 and open the browser
    .venv/bin/python hilgui.py --no-browser   # print the address only

It wraps what is already here and adds no test logic of its own:

  - a test run is unattended.py --force (results in results/unattended/, one line in runs.jsonl, shipped as usual);
  - a soak is rounds of such runs, one per chosen board per round, with a pause between rounds;
  - pairing and Forget are pair-assist.py --auto / --forget --auto;
  - flashing is ../tester/flash.py with a bundle from ../bundles/;
  - the launchd agent is unattended/install-agent.sh.

One job runs at a time. Jobs that talk to a board themselves (check, identify, pair, flash, boot) hold unattended.py's
lock while they do, so an agent that starts meanwhile skips (it tries again at its next interval) instead of opening
the same serial port. Every API call carries a
token made at start (it is in the address the browser opens), so another web page can't start anything.
"""

import argparse
import contextlib
import datetime
import glob
import hashlib
import http.server
import importlib.util
import json
import os
import pathlib
import plistlib
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO / "host"))
import hostos  # noqa: E402 -- desktop/, beside this script

RESULTS = HERE / "results" / "unattended"
SETTINGS = HERE / "results" / "gui-settings.json"
BUNDLES = REPO / "bundles"
AGENTS_DIR = pathlib.Path.home() / "Library" / "LaunchAgents"
AGENT_PREFIX = "local.esp32-ble-gamepad-hil.desktop"
AGENT_LOGS = pathlib.Path.home() / "Library" / "Logs" / "esp32-ble-gamepad-hil"
PORT_GLOBS = (
    "/dev/cu.usbserial-*",
    "/dev/cu.usbmodem*",
    "/dev/cu.wchusbserial*",
    "/dev/cu.SLAB_USBtoUART*",
)
RUN_DIR_RE = re.compile(r"^\d{8}T\d{6}Z$")
BOARD_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
PY = sys.executable


class Busy(Exception):
    """Another job, or a run holding unattended.py's lock, has the boards."""


# --- small helpers -------------------------------------------------------------------------------------------------


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def sh(cmd, timeout=10):
    """Run a quick command; (rc, stdout). rc None if it couldn't start or ran too long."""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout
    except (OSError, subprocess.TimeoutExpired):
        return None, ""


def load_settings():
    try:
        return json.loads(SETTINGS.read_text())
    except (OSError, ValueError):
        return {}


def save_settings(s):
    SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS.write_text(json.dumps(s, indent=2) + "\n")


def run_env():
    """The environment for unattended.py: ours, with where results ship to as saved on the page (blank: nowhere)."""
    env = dict(os.environ)
    s = load_settings()
    if (
        "ship_to" in s
    ):  # saved on the page, blank included (= keep them here); else the environment's
        ship = str(s["ship_to"]).strip()
        if ship:
            env["HIL_RESULTS_COPY_TO"] = ship
        else:
            env.pop("HIL_RESULTS_COPY_TO", None)
    return env


@contextlib.contextmanager
def board_lock(wait=10.0):
    """unattended.py's lock, held while this page's job talks to a board: an agent start then skips. Waits up to
    `wait` s for it (the page's own automatic check holds it for a few seconds); a test run holds it far longer."""
    RESULTS.mkdir(parents=True, exist_ok=True)
    with open(RESULTS / ".lock", "w") as f:
        end = time.monotonic() + wait
        while not hostos.lock(f):
            if time.monotonic() >= end:
                raise Busy("a test run is using the boards (an agent's, or one from a terminal)")
            time.sleep(0.5)
        yield


def lock_held():
    """True while someone (an agent's run, usually) holds unattended.py's lock."""
    try:
        with board_lock(wait=0):
            return False
    except Busy:
        return True


def ports():
    return sorted({p for g in PORT_GLOBS for p in glob.glob(g)})


# --- what is on disk: runs, bundles, agents ------------------------------------------------------------------------


def read_runs(limit=40):
    """The newest runs in runs.jsonl, newest first."""
    f = RESULTS / "runs.jsonl"
    try:
        with open(f, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - 256 * 1024))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    out = []
    for ln in reversed(lines):
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        rc = r.get("pytest_rc")
        if r.get("error") or rc is None:
            status = "error"
        elif rc in (0, 5):
            status = "pass"
        else:
            status = "fail"
        out.append(
            {
                "run": pathlib.Path(r.get("dir", "")).name,
                "started": r.get("started"),
                "finished": r.get("finished"),
                "port": r.get("port"),
                "name": r.get("name"),
                "profile": r.get("profile"),
                "link": r.get("link"),
                "result": (r.get("result") or "").strip("= "),
                "error": r.get("error"),
                "status": status,
            }
        )
        if len(out) >= limit:
            break
    return out


def usb_console(firmware):
    """True if a build talks on the C3/S3's own USB (HWCDC), so it answers over a USB-C cable alone."""
    try:
        return b"hwcdc" in firmware.read_bytes().lower()
    except OSError:
        return False


def image_sha256(firmware, chip):
    """The app image's digest as SLOTS? reports it, so a slot can be named by the bundle it came from."""
    try:
        from hil import multislot as ms

        return ms.parse_image(firmware.read_bytes(), chip)["image_sha256"]
    except (OSError, ValueError, KeyError, ImportError):
        return ""


NVS_OFFSET = 0x9000  # every layout the rig flashes (tester/flash.py SETTINGS_REGION)
_bundle_cache = {}  # manifest path -> (mtime, entry): firmware.bin is read once, not at every page refresh


def list_bundles():
    out = []
    # build.sh writes one level down, or two for a single-profile build (bundles/<dir>/matrix/<bundle>).
    found = [m for depth in ("*", "*/*", "*/*/*") for m in BUNDLES.glob(f"{depth}/manifest.json")]
    for m in sorted(found):
        try:
            mtime = m.stat().st_mtime
            if _bundle_cache.get(m, (None,))[0] == mtime:
                out.append(_bundle_cache[m][1])
                continue
            raw = m.read_bytes()
            j = json.loads(raw)
        except (OSError, ValueError):
            continue
        fw = m.parent / "firmware.bin"
        entry = {
            "path": str(m.parent.relative_to(BUNDLES)),
            "board": j.get("board"),
            "chip": j.get("chip"),
            "profile": j.get("profile"),
            "name": j.get("device_name") or "",
            "rig": j.get("rig_describe") or (j.get("rig_sha") or "")[:8],
            "lib": j.get("lib_describe") or (j.get("lib_sha") or "")[:8],
            "built": j.get("built_at"),
            "usb_console": usb_console(fw),
            "image_sha256": image_sha256(fw, j.get("chip", "")),
            # The bundle as listed: a flash is of this one (flash.py --expect-manifest), not whatever a later
            # tester/fetch_release.py refresh puts at the same path. The manifest holds every image's sha256.
            "manifest_sha256": hashlib.sha256(raw).hexdigest(),
            # What writing it does to the pairing (tester/flash.py): "always" for a composed whole-flash image (its
            # partition table and blank NVS replace the board's), "on_switch" for one that carries a blank NVS (the
            # Bluepad32 observer: flash.py wipes NVS whenever the board switches to it from another app), else "".
            "erases_pairing": "always"
            if "slots" in j
            else "on_switch"
            if any(
                int(i.get("offset", "0"), 16) == NVS_OFFSET and i.get("verify") is False
                for i in j.get("images", [])
            )
            else "",
        }
        _bundle_cache[m] = (mtime, entry)
        out.append(entry)
    out.sort(key=lambda b: b.get("built") or "", reverse=True)
    return out


_loaded_cache = {"at": 0.0, "labels": set()}


def loaded_agents():
    if time.time() - _loaded_cache["at"] > 10:
        rc, out = sh(["launchctl", "list"])
        _loaded_cache["labels"] = (
            {ln.split("\t")[-1] for ln in out.splitlines() if AGENT_PREFIX in ln}
            if rc == 0
            else set()
        )
        _loaded_cache["at"] = time.time()
    return _loaded_cache["labels"]


def last_line(path):
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - 4096))
            lines = [ln for ln in fh.read().decode("utf-8", "replace").splitlines() if ln.strip()]
        return lines[-1] if lines else ""
    except OSError:
        return ""


def read_agents():
    """The launchd agents install-agent.sh wrote, one per board."""
    out = []
    for p in sorted(AGENTS_DIR.glob(f"{AGENT_PREFIX}*.plist")):
        try:
            pl = plistlib.loads(p.read_bytes())
        except (OSError, ValueError, plistlib.InvalidFileException):
            continue
        label = pl.get("Label", p.stem)
        board = label[len(AGENT_PREFIX) + 1 :] if label.startswith(AGENT_PREFIX + ".") else ""
        env = pl.get("EnvironmentVariables", {})
        out.append(
            {
                "board": board,
                "label": label,
                "port": env.get("HIL_PORT", ""),
                "every_min": int(pl.get("StartInterval", 0)) // 60,
                "idle_min": env.get("HIL_UNATTENDED_IDLE_MIN", ""),
                "cooldown_h": env.get("HIL_UNATTENDED_COOLDOWN_H", ""),
                "ship_to": env.get("HIL_RESULTS_COPY_TO", ""),
                # Not edited on the page, but kept across an Update (install-agent.sh rewrites the whole plist).
                "unity": env.get("HIL_UNITY_PROBE", ""),
                "markers": env.get("HIL_UNATTENDED_MARKERS", ""),
                "copy_key": env.get("HIL_RESULTS_COPY_KEY", ""),
                "host_id": env.get("HIL_RESULTS_HOST_ID", ""),
                "loaded": label in loaded_agents(),
                "last_log": last_line(AGENT_LOGS / f"agent{'-' + board if board else ''}.log"),
            }
        )
    return out


_setup_cache = {"at": 0.0, "checks": []}


def setup_checks(fresh=False):
    """The host checklist (docs/desktop/setup-macos.md), as far as a program can check it."""
    if not fresh and time.time() - _setup_cache["at"] < 20:
        return _setup_cache["checks"]
    c = []
    missing = [
        m
        for m in ("serial", "pytest", "hid", "pygame", "bleak", "esptool")
        if not importlib.util.find_spec(m)
    ]
    c.append(
        {
            "name": "Python packages",
            "ok": not missing,
            "detail": "all there" if not missing else "missing: " + ", ".join(missing),
            "fix": "Quit this page (Ctrl-C in its window) and double-click HIL Desktop.command again: it "
            "reinstalls whatever is missing.",
        }
    )
    blue = shutil.which("blueutil")
    c.append(
        {
            "name": "blueutil",
            "ok": bool(blue),
            "detail": blue or "not installed",
            "fix": "In Terminal: brew install blueutil",
        }
    )
    if blue:
        rc, out = sh([blue, "--power"])
        on = rc == 0 and out.strip() == "1"
        c.append(
            {
                "name": "Bluetooth",
                "ok": on,
                "detail": "on" if on else "off",
                "fix": "",
                "action": None if on else "bluetooth_on",
            }
        )
    swiftc = shutil.which("swiftc")
    c.append(
        {
            "name": "Xcode command line tools (for Forget)",
            "ok": bool(swiftc),
            "detail": swiftc or "not installed",
            "fix": "In Terminal: xcode-select --install",
        }
    )
    c.append(
        {
            "name": "Accessibility (pairing presses Connect for you)",
            "ok": None,
            "detail": "can't be checked from here: allow the app that started this page "
            "(Terminal, or your editor) and, for agents, this venv's Python",
            "fix": "",
            "action": "open_accessibility",
        }
    )
    c.append(
        {
            "name": "Bluetooth access for apps",
            "ok": None,
            "detail": "the same apps need Bluetooth access (System Settings > Privacy & Security > Bluetooth)",
            "fix": "",
            "action": "open_bt_privacy",
        }
    )
    _setup_cache.update(at=time.time(), checks=c)
    return c


# --- boards ----------------------------------------------------------------------------------------------------------

BOARDS = {}  # port -> what the last check found


def probe(port):
    """Ask a board what it is, over serial. Call with the board lock held."""
    from hil.serialdev import (
        SerialDev,  # the venv's pyserial; imported late so the page starts without it
    )

    d = SerialDev(port)
    try:
        d.wait_ready()
        fid = d.firmware_id()
        cfg = d.config()
        kind, gpio = d.led_kind()
        info = {
            "id": fid,
            "board": (re.search(r"board=(\S+)", fid) or [None, ""])[1],
            "name": d.device_name(),
            "profile": cfg.get("profile"),
            "bonds": d.bonds(),
            "connected": d.connected(),
            "led": f"{kind} GPIO{gpio}" if kind else "",
            "checked": now_iso(),
        }
    finally:
        d.close()
    try:
        info["slots"] = read_slots(port)
    except Exception as e:  # the identity above stands; only the slot list is unknown
        info["slots"], info["slots_error"] = None, f"{type(e).__name__}: {e}"
    BOARDS[port] = info
    return info


def read_slots(port):
    """The board's OTA slots (SLOTS?), each named by the bundle whose image it holds, else by flash.py's record of
    what it wrote there. None on a board without the multi-slot layout. Raises when SLOTS? got no usable reply (no
    answer, or firmware without SLOTS?): that says nothing about the layout, so probe() records it as unknown rather
    than as one-slot. Call with the board lock held."""
    from hil import multislot as ms

    con = ms.Console(port)
    try:
        got = con.slots(timeout=4.0, retries=2)
    finally:
        con.close()
    if got is None:
        raise RuntimeError(
            "no SLOTS? reply (no answer, or firmware without SLOTS?): flash layout unknown"
        )
    if not got.get("slots"):
        return None
    by_sha = {}
    for b in list_bundles():
        if b["image_sha256"]:
            by_sha.setdefault(b["image_sha256"], b)
    record = ms.load_state(port)
    out = []
    for i, v in sorted(got["slots"].items()):
        row = {"slot": i, "running": got.get("running") == i, "next_boot": got.get("boot") == i}
        if v is None:
            row.update(empty=True, label="empty")
        else:
            b = by_sha.get(v["sha256"])
            rec = record.get(i, {})
            if b:
                label = f"{b['rig']} · {b['profile']} · {b['name'] or b['board']}"
            elif rec.get("sha256") == v["sha256"]:
                label = rec.get("label", "")
            else:
                label = ""
            row.update(
                empty=False,
                known=bool(label),
                label=label or "unknown image (not flashed from here)",
                bundle=b["path"] if b else "",
            )
        out.append(row)
    return out


def board_mismatch(port, bundle):
    """Why `bundle` must not go on the board at `port`, or "" if it may. Uses the last check."""
    info = BOARDS.get(port) or {}
    have = info.get("board")
    if have and bundle["board"] != have:
        return (
            f"this bundle is for {bundle['board']}, but the board on {port} is {have}: "
            "pick a bundle for that board"
        )
    return ""


# --- jobs ----------------------------------------------------------------------------------------------------------


class Job:
    MAX_LINES = 4000

    def __init__(self, title, kind, ports=()):
        self.id = secrets.token_hex(4)
        self.title, self.kind, self.ports = title, kind, list(ports)
        self.state = "running"
        self.started, self.finished = now_iso(), None
        self.progress = ""
        self.lines, self.dropped = [], 0
        self.stop_ev = threading.Event()
        self.proc = None
        # Stop and a process start take this in turn: a Stop accepted before the start prevents it, one after it
        # finds the process to signal. (self.mu is the log's.)
        self.proc_mu = threading.Lock()
        self.mu = threading.Lock()

    def log(self, msg):
        stamp = datetime.datetime.now().strftime("%H:%M:%S")
        with self.mu:
            for ln in str(msg).splitlines() or [""]:
                self.lines.append(f"{stamp} {ln}")
            extra = len(self.lines) - self.MAX_LINES
            if extra > 0:
                del self.lines[:extra]
                self.dropped += extra

    def since(self, n):
        with self.mu:
            start = max(0, n - self.dropped)
            return self.dropped + len(self.lines), self.lines[start:]

    def stopped(self):
        return self.stop_ev.is_set()

    def sleep(self, seconds):
        """Wait, but wake at once on Stop. True if Stop was pressed."""
        return self.stop_ev.wait(seconds)

    def run(self, cmd, cwd=HERE, env=None):
        """Run one command, its output into the log. Returns (rc, output); (None, "") if Stop came first."""
        out = []
        with self.proc_mu:
            if self.stop_ev.is_set():
                return None, ""
            self.log("$ " + " ".join(str(c) for c in cmd))
            try:
                self.proc = subprocess.Popen(
                    [str(c) for c in cmd],
                    cwd=cwd,
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                )
            except OSError as e:
                self.log(f"couldn't start: {e}")
                return 127, ""
        for ln in self.proc.stdout:
            ln = ln.rstrip("\n")
            out.append(ln)
            self.log(ln)
        rc = self.proc.wait()
        self.proc = None
        return rc, "\n".join(out)

    def stop(self):
        """Ask the running command to stop the way Ctrl-C would, so unattended.py still writes its summary."""
        with self.proc_mu:
            self.stop_ev.set()
            p = self.proc
        if p and p.poll() is None:
            self.log("stopping ...")
            p.send_signal(signal.SIGINT)

            def escalate():
                for sig, wait in ((signal.SIGTERM, 30), (signal.SIGKILL, 10)):
                    try:
                        p.wait(wait)
                        return
                    except subprocess.TimeoutExpired:
                        p.send_signal(sig)

            threading.Thread(target=escalate, daemon=True).start()

    def summary(self):
        return {
            "id": self.id,
            "title": self.title,
            "kind": self.kind,
            "ports": self.ports,
            "state": self.state,
            "started": self.started,
            "finished": self.finished,
            "progress": self.progress,
        }


class Jobs:
    def __init__(self):
        self.mu = threading.Lock()
        self.current = None
        self.history = []

    def start(self, title, kind, fn, ports=()):
        with self.mu:
            if self.current and self.current.state == "running":
                raise Busy(f"busy with: {self.current.title}")
            job = Job(title, kind, ports)
            self.current = job
            self.history = [job, *self.history][:12]

        def body():
            try:
                ok = fn(job)
                job.state = (
                    "stopped" if job.stopped() else ("done" if ok is not False else "failed")
                )
            except Busy as e:
                job.log(f"not now: {e}")
                job.state = "failed"
            except Exception as e:  # a job's own bug must not take the page down
                job.log(f"error: {type(e).__name__}: {e}")
                job.state = "failed"
            job.finished = now_iso()
            job.log(f"-- {job.state}")

        threading.Thread(target=body, daemon=True).start()
        return job

    def get(self, job_id):
        return next((j for j in self.history if j.id == job_id), None)


JOBS = Jobs()


def unattended_once(job, port, markers=""):
    """One unattended.py --force run on `port`. Waits (up to ~30 min) while an agent's run holds the lock.
    Returns "pass", "fail", "error" or "stopped"."""
    cmd = [PY, HERE / "unattended.py", f"--port={port}", "--force"]
    if markers:
        cmd.append(f"--markers={markers}")
    for _ in range(60):
        if job.stopped():
            return "stopped"
        rc, out = job.run(cmd, env=run_env())
        if job.stopped():
            return "stopped"
        if "another run holds the lock" in out:
            job.log("another run has the boards: waiting 30 s")
            if job.sleep(30):
                return "stopped"
            continue
        return {0: "pass", 1: "fail"}.get(rc, "error")
    return "error"


def check_board(port, wait=10.0):
    """probe() under the lock; a board that doesn't answer is recorded as such (a blank chip, other firmware)."""
    with board_lock(wait):
        try:
            return probe(port)
        except Exception as e:
            BOARDS[port] = {"error": f"{type(e).__name__}: {e}", "checked": now_iso()}
            raise


def auto_check():
    """Check each board once by itself when it shows up, so its card and firmware list are right without a click.
    A board that didn't answer is tried again after two minutes. Never while a job runs or a run holds the lock."""
    while True:
        time.sleep(3)
        present = set(ports())
        for p in list(BOARDS):
            if p not in present:
                BOARDS.pop(p, None)
        j = JOBS.current
        if j and j.state == "running":
            continue
        for p in sorted(present):
            old = BOARDS.get(p)
            if old and not (old.get("error") and _age(old.get("checked")) > 120):
                continue
            try:
                check_board(p, wait=0)
            except Busy:
                break
            except Exception:
                pass


def _age(iso):
    try:
        then = datetime.datetime.fromisoformat(iso)
        return (datetime.datetime.now(datetime.timezone.utc) - then).total_seconds()
    except (TypeError, ValueError):
        return 1e9


def job_check(job, port):
    info = check_board(port)
    job.log(json.dumps(info, indent=2))
    if not info["bonds"] or not info["connected"]:
        job.log(
            "not paired and connected to this Mac: use Pair (or Forget & re-pair if the Mac still lists it)"
        )


def job_identify(job, port):
    from hil.serialdev import SerialDev

    with board_lock():
        d = SerialDev(port)
        try:
            d.wait_ready()
            kind, gpio = d.led_kind()
            if not kind:
                job.log(
                    "this build has no activity LED: build it with HIL_LED_PIN_<BOARD>, see docs/rig-hardware.md"
                )
                return False
            job.log(f"blinking the {kind} LED on GPIO{gpio} for 5 s")
            for _ in range(10):
                d.led(True)
                time.sleep(0.25)
                d.led(False)
                time.sleep(0.25)
        finally:
            d.close()


def refresh_or_mark(job, port):
    """probe() after a job changed the board; if that fails, the card shows the board as unknown (a later check
    retries it) instead of what it was before the job. The probe's info, or None."""
    try:
        return probe(port)
    except Exception as e:  # noqa: BLE001
        BOARDS[port] = {"error": f"{type(e).__name__}: {e}", "checked": now_iso()}
        job.log(f"couldn't read the board back ({e}): Check it")
        return None


def job_pair(job, port, forget):
    args = [PY, HERE / "pair-assist.py", f"--port={port}", "--auto", "--timeout", "120"]
    if forget:
        args.insert(3, "--forget")
        job.log(
            "System Settings will open and click itself: keep the screen unlocked and leave it alone for a minute"
        )
    with board_lock():
        rc, _ = job.run(args)
        # 3 and 4: bonded, but macOS made no HID device for it (pair-assist's log says why). The bond changed all the
        # same, so the card reads the board back; the job still fails.
        if rc in (0, 3, 4):
            refresh_or_mark(job, port)
    return rc == 0


def job_run(job, port, markers):
    job.progress = "running"
    r = unattended_once(job, port, markers)
    job.progress = r
    return r == "pass"


def job_soak(job, soak_ports, rounds, gap_min, markers):
    tally = {p: {"pass": 0, "fail": 0, "error": 0} for p in soak_ports}
    n = 0
    while not job.stopped() and (rounds == 0 or n < rounds):
        n += 1
        for p in soak_ports:
            job.progress = f"round {n}{'' if rounds == 0 else f'/{rounds}'}, {p.rsplit('/', 1)[-1]}"
            r = unattended_once(job, p, markers)
            if r == "stopped":
                break
            tally[p][r] += 1
            job.log(f"round {n} {p}: {r}")
        totals = "; ".join(
            f"{p.rsplit('/', 1)[-1]} {t['pass']} pass {t['fail']} fail {t['error']} error"
            for p, t in tally.items()
        )
        job.progress = f"{n} round(s): {totals}"
        if job.stopped() or (rounds and n >= rounds):
            break
        job.log(f"next round in {gap_min:g} min")
        if job.sleep(gap_min * 60):
            break
    job.log("soak: " + job.progress)
    return all(t["fail"] == 0 and t["error"] == 0 for t in tally.values())


def job_flash(job, port, bundle, entry, slot=None, convert=False):
    """flash.py, after asking the board again what it is (it may have been swapped since the page last looked).
    convert: the user agreed to put a one-slot board on the multi-slot layout, which erases its pairing; without it
    flash.py refuses that (--no-convert) instead of turning a slot write into a conversion."""
    with board_lock():
        before = BOARDS.get(port) or {}
        try:
            fresh = probe(port)
        except Exception as e:
            BOARDS[port] = {"error": f"{type(e).__name__}: {e}", "checked": now_iso()}
            if before.get(
                "board"
            ):  # it answered before: don't fall back to esptool's chip check alone
                job.log(
                    f"not flashing: the board answered before but not now ({e}). Check it, then flash again"
                )
                return False
            fresh = None
            job.log(
                f"the board doesn't answer ({e}); esptool checks it is a {entry['chip']} before writing"
            )
        if fresh and fresh["board"] != entry["board"]:
            job.log(
                f"not flashing: this bundle is for {entry['board']}, the board on {port} is {fresh['board']}"
            )
            return False
        cmd = [PY, REPO / "tester" / "flash.py", f"--port={port}", f"--console-port={port}", bundle]
        if slot is not None:
            cmd.append(f"--slot={slot}")
        if not convert:
            cmd.append("--no-convert")
        cmd.append(
            f"--expect-manifest={entry['manifest_sha256']}"
        )  # the bundle the checks were made on
        rc, out = job.run(cmd)
        time.sleep(2)
        try:  # also after a failure: the write may have happened, so don't leave the old slots on the card
            info = probe(port)
        except Exception as e:
            BOARDS[port] = {"error": f"{type(e).__name__}: {e}", "checked": now_iso()}
            info = None
    if rc != 0:
        if "(--no-convert)" in out:
            what = (
                "this bundle replaces the board's whole flash layout"
                if "replaces the board's partition table" in out
                else "this board needs converting to the multi-slot layout first"
            )
            job.log(
                f"nothing written: {what}. Flash again and allow it (it erases the pairing; Forget & re-pair "
                "afterwards)"
            )
        return False
    if "NVS wiped" in out:
        job.log("the flash wiped the board's settings, its pairing included")
    if info:
        job.log(f"now: {info['id']}  ({info['name']})")
        if not info["bonds"]:
            job.log(
                "the board has no pairing now: if this Mac still lists it, use Forget & re-pair; else Pair"
            )
    return True


def running_slot(info):
    return next((x["slot"] for x in (info or {}).get("slots") or [] if x.get("running")), None)


def job_boot(job, port, slot):
    """Restart the board into another OTA slot with BOOT <n>. NVS -- the pairing -- is shared by the slots and kept."""
    from hil import multislot as ms

    with board_lock():
        before = (BOARDS.get(port) or {}).get("profile")
        con = ms.Console(port)
        try:
            ok, why = con.boot(slot)
            if not ok:
                job.log(f"the board refused: {why}")
                return False
            job.log(f"BOOT {slot}: OK, restarting")
            got = con.wait_running(slot)
        finally:
            con.close()
        booted = bool(got and got.get("running") == slot)
        if booted:  # flash.py evicts the least recently used slot: this one is in use now
            try:
                st = ms.load_state(port)
                if slot in st:
                    st[slot]["used"] = time.time()
                    ms.save_state(port, st)
            except (
                OSError
            ) as e:  # only a hint for flash.py's choice: never fails a boot that worked
                job.log(f"slot record not updated: {e}")
        else:
            job.log(
                f"the board didn't come back in slot {slot} (it may have fallen back to another one)"
            )
        time.sleep(1)
        info = refresh_or_mark(job, port)
    if info is None:
        return False
    now = running_slot(info)
    job.log(f"now: {info['id']}  ({info['name']}, slot {now if now is not None else '?'})")
    if booted and before and info.get("profile") != before:
        job.log(
            f"profile changed ({before} -> {info.get('profile')}): if a run shows the old buttons, "
            "Forget & re-pair so macOS reads the new HID layout"
        )
    return booted


def job_ship(job):
    """unattended.py --ship-only; it skips with exit 0 while a run holds the lock, which is no success."""
    rc, out = job.run([PY, HERE / "unattended.py", "--ship-only"], env=run_env())
    if "another run holds the lock" in out:
        job.log(
            "not sent: a test run is using the boards. It sends everything itself when it ends."
        )
        return False
    if rc != 0:
        job.log(
            "not everything was sent (above); what's left goes with the next run or the next Send"
        )
    return rc == 0


def job_agent(job, args):
    rc, _ = job.run(["bash", HERE / "unattended" / "install-agent.sh", *args])
    _loaded_cache["at"] = 0
    return rc == 0


# --- actions from the page -------------------------------------------------------------------------------------------


def need_port(a):
    p = a.get("port", "")
    if p not in ports():
        raise ValueError(f"no such port: {p!r}")
    return p


def need_board_id(a):
    """An agent's name ("" = the one install-agent.sh makes without --board)."""
    b = str(a.get("board", ""))
    if b and not BOARD_ID_RE.match(b):
        raise ValueError("agent name: letters, digits, - or _ (or blank for the unnamed one)")
    return b


def board_flag(bid):
    return ["--board", bid] if bid else []


def agent_args(port, bid, a):
    """install-agent.sh's arguments for a new agent, or an Update of one: the page's fields, the saved results
    destination, and -- for an existing agent -- everything else it was installed with, passed explicitly, so the
    rewrite keeps it rather than taking this process's environment."""
    agents = read_agents()
    same_name = next((x for x in agents if x["board"] == bid), None)
    if same_name and same_name["port"] != port:
        raise ValueError(
            f"the agent {bid or '(unnamed)'} runs {same_name['port']}: give this one another name"
        )
    on_port = next((x for x in agents if x["port"] == port and x["board"] != bid), None)
    if on_port:
        raise ValueError(
            f"this board already has the agent {on_port['board'] or '(unnamed)'}: Update that one, or Remove it first"
        )
    args = ["--port", port, *board_flag(bid)]
    cur = same_name or {}
    for k, flag, old in (
        ("every", "--every", cur.get("every_min")),
        ("idle", "--idle", cur.get("idle_min")),
        ("cooldown", "--cooldown", cur.get("cooldown_h")),
    ):
        v = str(a.get(k, "")).strip() or (str(old) if old not in (None, "", 0) else "")
        if v:
            if not re.match(r"^\d+(\.\d+)?$", v):
                raise ValueError(f"{k}: a number")
            args += [flag, v]
    s = load_settings()
    if "ship_to" in s:  # saved on the page (blank = keep them here)
        args += ["--copy-to", str(s["ship_to"]).strip()]
    elif same_name:
        args += ["--copy-to", cur.get("ship_to", "")]
    if same_name:
        args += ["--copy-key", cur.get("copy_key", ""), "--host-id", cur.get("host_id", "")]
        args += ["--unity-probe", cur.get("unity", ""), "--markers", cur.get("markers", "")]
    return args


def act(a):
    kind = a.get("action")
    short = lambda p: p.rsplit("/", 1)[-1]  # noqa: E731
    if kind == "stop":
        # Only the job the page shows: another tab may have started a newer one since.
        with JOBS.mu:
            j = JOBS.current
            if not (j and j.state == "running" and j.id == a.get("job")):
                raise ValueError("that job isn't the running one any more: the page will refresh")
            j.stop()
        return {"ok": True}
    if kind == "settings":
        s = load_settings()
        s["ship_to"] = str(a.get("ship_to", "")).strip()
        save_settings(s)
        return {"ok": True}
    if kind == "bluetooth_on":
        sh(["blueutil", "--power", "1"])
        setup_checks(fresh=True)
        return {"ok": True}
    if kind in ("open_accessibility", "open_bt_privacy"):
        pane = "Privacy_Accessibility" if kind == "open_accessibility" else "Privacy_Bluetooth"
        sh(["open", f"x-apple.systempreferences:com.apple.preference.security?{pane}"])
        return {"ok": True}
    if kind == "refresh_setup":
        setup_checks(fresh=True)
        return {"ok": True}
    if kind == "check":
        p = need_port(a)
        j = JOBS.start(f"Check {short(p)}", kind, lambda job: job_check(job, p), [p])
    elif kind == "identify":
        p = need_port(a)
        j = JOBS.start(f"Blink LED on {short(p)}", kind, lambda job: job_identify(job, p), [p])
    elif kind in ("pair", "forget"):
        p = need_port(a)
        title = ("Forget & re-pair " if kind == "forget" else "Pair ") + short(p)
        j = JOBS.start(title, kind, lambda job: job_pair(job, p, kind == "forget"), [p])
    elif kind == "run":
        p = need_port(a)
        m = str(a.get("markers", "")).strip()
        j = JOBS.start(f"Test run on {short(p)}", kind, lambda job: job_run(job, p, m), [p])
    elif kind == "soak":
        sp = [need_port({"port": p}) for p in a.get("ports", [])]
        if not sp:
            raise ValueError("pick at least one board")
        if a.get("rounds") is None or a.get("gap_min") is None:
            raise ValueError("rounds and pause are required (0 rounds = until Stop)")
        rounds, gap = int(a["rounds"]), float(a["gap_min"])
        if rounds < 0 or gap < 0:
            raise ValueError("rounds and pause can't be negative")
        m = str(a.get("markers", "")).strip()
        title = f"Soak on {', '.join(short(p) for p in sp)}" + (
            f" ({rounds} rounds)" if rounds else ""
        )
        j = JOBS.start(title, kind, lambda job: job_soak(job, sp, rounds, gap, m), sp)
    elif kind == "flash":
        p = need_port(a)
        known = {b["path"]: b for b in list_bundles()}
        b = known.get(a.get("bundle", ""))
        if not b:
            raise ValueError("pick a bundle from the list")
        if a.get("manifest") and a["manifest"] != b["manifest_sha256"]:
            raise ValueError(
                "that bundle changed since the page showed it (bundles/ was refreshed): the page will refresh, "
                "check what it says and flash again"
            )
        info = BOARDS.get(p)
        if not info:
            raise ValueError("Check the board first, so only firmware for its type is offered")
        why = board_mismatch(p, b)
        if why:
            raise ValueError(why)
        if "usbmodem" in p and b["board"] in ("esp32c3", "esp32s3") and not b["usb_console"]:
            raise ValueError(
                "this bundle talks on UART0 pins, not USB: over a USB-C cable alone the board would go silent. "
                "Build a USB-console bundle (docs/desktop/hardware.md, 'A C3 or S3 on its USB-C port')."
            )
        slot = a.get("slot")
        if slot is not None and (not isinstance(slot, int) or not 0 <= slot <= 9):
            raise ValueError("slot: 0-9, or none for the least recently used one")
        path = BUNDLES / b["path"]
        where = "" if slot is None else f" slot {slot}"
        j = JOBS.start(
            f"Flash {b['path']} to {short(p)}{where}",
            kind,
            lambda job: job_flash(job, p, path, b, slot, bool(a.get("convert"))),
            [p],
        )
    elif kind == "boot_slot":
        p = need_port(a)
        slot = a.get("slot")
        if not isinstance(slot, int) or not 0 <= slot <= 9:
            raise ValueError("slot: 0-9")
        j = JOBS.start(
            f"Boot slot {slot} on {short(p)}", kind, lambda job: job_boot(job, p, slot), [p]
        )
    elif kind == "agent_install":
        p, bid = need_port(a), need_board_id(a)
        args = agent_args(p, bid, a)
        j = JOBS.start(
            f"Install agent {bid or '(unnamed)'}", kind, lambda job: job_agent(job, args), [p]
        )
    elif kind in ("agent_remove", "agent_kick"):
        bid = need_board_id(a)
        if not any(x["board"] == bid for x in read_agents()):
            raise ValueError(f"no agent {bid or '(unnamed)'} installed")
        extra = ["--uninstall"] if kind == "agent_remove" else ["--kick", "--now"]
        title = ("Remove agent " if kind == "agent_remove" else "Run now: agent ") + (
            bid or "(unnamed)"
        )
        j = JOBS.start(title, kind, lambda job: job_agent(job, [*board_flag(bid), *extra]))
    elif kind == "ship":
        j = JOBS.start("Send results", kind, job_ship)
    else:
        raise ValueError(f"unknown action {kind!r}")
    return {"ok": True, "job": j.summary()}


def rig_version():
    """This checkout's rig version: `git describe` (v0.15.0, or v0.15.0-3-gabc1234 past the tag), else the newest
    release in CHANGELOG.md (a copy without .git)."""
    rc, out = sh(["git", "-C", str(REPO), "describe", "--tags", "--always", "--dirty"])
    if rc == 0 and out.strip():
        return out.strip()
    try:
        m = re.search(r"^## \[(\d+\.\d+\.\d+)\]", (REPO / "CHANGELOG.md").read_text(), re.M)
        return f"v{m.group(1)}" if m else ""
    except OSError:
        return ""


VERSION = rig_version()


def state():
    agents = read_agents()
    by_port = {a["port"]: a for a in agents}
    runs = read_runs()
    boards = []
    for p in ports():
        boards.append(
            {
                "port": p,
                "info": BOARDS.get(p),
                "agent": by_port.get(p),
                "last_run": next((r for r in runs if r["port"] == p), None),
            }
        )
    job = JOBS.current
    running = bool(job and job.state == "running")
    return {
        "now": now_iso(),
        "version": VERSION,
        "boards": boards,
        "agents": agents,
        "runs": runs,
        "job": job.summary() if job else None,
        "jobs": [j.summary() for j in JOBS.history],
        "busy_elsewhere": (not running) and lock_held(),
        "setup": setup_checks(),
        "bundles": list_bundles(),
        "settings": load_settings(),
    }


def run_log(run):
    if not RUN_DIR_RE.match(run or ""):
        raise ValueError("bad run id")
    d = RESULTS / run
    try:
        text = (d / "pytest.log").read_text(errors="replace")
    except OSError:
        text = "(no pytest.log: the run stopped before the tests)"
    try:
        summary = json.loads((d / "summary.json").read_text())
    except (OSError, ValueError):
        summary = {}
    return {
        "run": run,
        "dir": str(d),
        "summary": summary,
        "log": "\n".join(text.splitlines()[-400:]),
    }


# --- HTTP ----------------------------------------------------------------------------------------------------------


class Handler(http.server.BaseHTTPRequestHandler):
    token = ""

    def log_message(self, fmt, *args):  # quiet: the page polls every few seconds
        pass

    def send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def authed(self):
        if secrets.compare_digest(self.headers.get("X-HIL-Token", ""), self.token):
            return True
        self.send(403, {"error": "bad token: open the address this program printed"})
        return False

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        if u.path == "/":
            return self.send(200, (HERE / "hilgui.html").read_bytes(), "text/html; charset=utf-8")
        if not u.path.startswith("/api/") or not self.authed():
            return None if u.path.startswith("/api/") else self.send(404, {"error": "not found"})
        try:
            if u.path == "/api/state":
                return self.send(200, state())
            if u.path == "/api/job":
                j = JOBS.get(q.get("id", [""])[0])
                if not j:
                    return self.send(404, {"error": "no such job"})
                n, lines = j.since(int(q.get("since", ["0"])[0]))
                return self.send(200, {"job": j.summary(), "next": n, "lines": lines})
            if u.path == "/api/runlog":
                return self.send(200, run_log(q.get("run", [""])[0]))
        except ValueError as e:
            return self.send(400, {"error": str(e)})
        return self.send(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/api/action" or not self.authed():
            return None if self.path == "/api/action" else self.send(404, {"error": "not found"})
        try:
            n = int(self.headers.get("Content-Length", "0"))
            a = json.loads(self.rfile.read(min(n, 64 * 1024)) or b"{}")
            return self.send(200, act(a))
        except Busy as e:
            return self.send(409, {"error": str(e)})
        except (ValueError, TypeError) as e:
            return self.send(400, {"error": str(e)})


def main(argv=None):
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "--port", type=int, default=0, help="TCP port on 127.0.0.1 (default: any free one)"
    )
    ap.add_argument("--no-browser", action="store_true", help="don't open the browser")
    a = ap.parse_args(argv)

    Handler.token = secrets.token_urlsafe(16)
    threading.Thread(target=auto_check, daemon=True).start()
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    url = f"http://127.0.0.1:{srv.server_port}/#t={Handler.token}"
    print(
        f"HIL Desktop: {url}\n(keep this window open while you use the page; Ctrl-C quits)",
        flush=True,
    )
    if not a.no_browser:
        threading.Timer(0.5, webbrowser.open, [url]).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    j = JOBS.current
    if j and j.state == "running":
        print(f"stopping: {j.title}", flush=True)
        j.stop()
        for _ in range(60):
            if j.state != "running":
                break
            time.sleep(0.5)
    return 0


if __name__ == "__main__":
    sys.exit(main())
