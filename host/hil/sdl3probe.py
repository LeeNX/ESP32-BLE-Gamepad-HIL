"""SDL3's view of the gamepad, through LeeNX/sdl3-sinput-probe's `sdl3probe --json` (a headless SDL 3.4.x build;
tester/bootstrap-sdl3.sh installs it). Unlike host/hil/sdlreport.py (pysdl2, SDL2: no SInput driver), SDL 3.4 has
two ways to read an SInput gamepad on Linux:

  hidapi   SDL's own SInput driver on /dev/hidraw*: sensors, touchpad, LEDs, rumble straight from the reports
  evdev    whatever the bound kernel driver (hid-generic, or the sinput module) exposes as input devices

`Probe` runs one sdl3probe and collects its JSON lines; two at once (one per path) see the same stimulus, and every
event carries a CLOCK_MONOTONIC time (`mono_ns`), the clock `time.monotonic_ns()` reads, so a script can match it
to the serial write that caused it. `observe()` / `evaluate()` turn one step's events into a verdict.
"""

import contextlib
import fnmatch
import functools
import json
import os
import pathlib
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.request

# Where tester/bootstrap-sdl3.sh installs it: $HIL_SDL3_ROOT (default ~/sdl3), then current/bin/sdl3probe.
DEFAULT_PROBE = (
    pathlib.Path(os.environ.get("HIL_SDL3_ROOT") or pathlib.Path.home() / "sdl3")
    / "current"
    / "bin"
    / "sdl3probe"
)


def find_probe(explicit=None):
    """The sdl3probe to run: --probe, $HIL_SDL3_PROBE, or ~/sdl3/current/bin/sdl3probe; None if not there."""
    for c in (explicit, os.environ.get("HIL_SDL3_PROBE"), DEFAULT_PROBE):
        if c and os.access(c, os.X_OK):
            return str(c)
    return None


def probe_release(exe):
    """The sdl3-sinput-probe release `exe` came from, e.g. "v0.3.0", or None. tester/bootstrap-sdl3.sh installs each
    release as <root>/sdl3-<SDL version>-<tag>/bin/sdl3probe (behind the `current` link), so the tag is in the
    folder's name once links are resolved; a probe installed any other way has none."""
    try:
        name = pathlib.Path(exe).resolve().parent.parent.name
    except (OSError, RuntimeError, TypeError):
        return None
    m = re.fullmatch(r"sdl3-[0-9][0-9.]*-(v[0-9][\w.+-]*)", name)
    return m.group(1) if m else None


@contextlib.contextmanager
def _signals_deferred(sigs=(signal.SIGINT, signal.SIGTERM)):
    """Hold SIGINT/SIGTERM until the block ends, then deliver them to the handlers that were set. Python-level, not a
    signal mask: a child started inside would inherit a mask, and then ignore the SIGTERM that Probe.stop() sends.
    Only the main thread can set handlers; elsewhere the block just runs."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    pending = []
    old = {}
    try:
        for s in sigs:
            old[s] = signal.signal(s, lambda n, _frame: pending.append(n))
        yield
    finally:
        for s, h in old.items():
            signal.signal(s, h)
        for n in pending:
            signal.raise_signal(n)


class Probe:
    """One `sdl3probe --json` process. `facts` fills in as lines arrive; `events` is every {"ev": ...} line."""

    started = []  # every Probe ever created, for a cleanup that must stop them all (stop() on a finished one is a no-op)

    def __init__(self, exe, label, hidapi=True, wait=10, events=600, extra=()):
        self.label = label
        self.hidapi = hidapi
        self.facts = {}
        self.events = []
        self.other = []  # non-JSON output (SDL log lines, a crash)
        self.listening = threading.Event()
        self.done = threading.Event()
        # A probe in Python (desktop/sdl3pyprobe.py) runs under this one. Windows' SIGTERM just kills: there it is asked
        # to end by closing its stdin (stop()), so it still prints its final.* facts.
        script = str(exe).endswith(".py")
        self.stdin_stop = script and os.name == "nt"
        argv = [
            *([sys.executable] if script else []),
            str(exe),
            "--json",
            "--wait",
            str(wait),
            "--events",
            str(events),
            *extra,
        ]
        if not hidapi:
            argv.append("--no-hidapi")
        self.argv = argv
        self.wait = wait
        self.t_start = time.monotonic()
        self.ready_s = None  # seconds from the start to the "listening" fact: how long SDL took to open the gamepad
        # Start and register as one step: a Ctrl-C / SIGTERM in between would leave a process no cleanup knows of.
        with _signals_deferred():
            self.proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE if self.stdin_stop else None,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env={**os.environ, "HIL_SDL3_STDIN_STOP": "1"} if self.stdin_stop else None,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
            Probe.started.append(self)
        self._lock = threading.Lock()
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self):
        for line in self.proc.stdout:
            try:
                obj = json.loads(line)
            except ValueError:
                self.other.append(line.rstrip())
                continue
            with self._lock:
                if "ev" in obj:
                    self.events.append(obj)
                elif "fact" in obj:
                    self.facts[obj["fact"]] = obj.get("value")
                    if obj["fact"] == "listening" and self.ready_s is None:
                        self.ready_s = round(time.monotonic() - self.t_start, 2)
                    if obj["fact"] in ("listening", "error"):
                        self.listening.set()
        self.listening.set()
        self.done.set()

    @property
    def error(self):
        return self.facts.get("error")

    def wait_ready(self, timeout=20):
        """True once the probe has the gamepad open and streams events."""
        self.listening.wait(timeout)
        return bool(self.facts.get("listening"))

    def diagnose(self, lines=12):
        """What this probe did, for a report when it opened no gamepad: its command line, how long it ran and how it
        ended (exit code, None while running), its facts so far and its last non-JSON output (SDL's log, a crash)."""
        with self._lock:
            return {
                "argv": self.argv,
                "ran_s": round(time.monotonic() - self.t_start, 2),
                "ready_s": self.ready_s,
                "exit": self.proc.poll(),
                "error": self.error,
                "facts": dict(self.facts),
                "events": len(self.events),
                "output": self.other[-lines:],
            }

    def events_between(self, t0, t1):
        with self._lock:
            return [e for e in self.events if t0 <= e["mono_ns"] < t1]

    def stop(self, timeout=5):
        """SIGTERM (or a closed stdin) ends the stream cleanly (the probe still prints final.*); then the process's exit code."""
        if self.proc.poll() is None:
            if self.stdin_stop:
                self.proc.stdin.close()
            else:
                self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(timeout)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.done.wait(timeout)
        return self.proc.returncode


# ---------------------------------------------------------------------------------------------------------------
# Stimulus steps: a hil_runner serial command and what SDL should report for it. SDL names (a, back, dpup, leftx,
# lefttrigger, ...) are SDL's gamepad mapping of the SInput report, as SDL's hidapi driver gives them.
#   ("button", name, down)   a button event with that state
#   ("axis", name, value)    the axis's last value in the window, within AXIS_TOL
#   ("sensor", None, moved)  accel+gyro readings: any non-zero (True) / all zero (False)
#   ("touch", action, None)  a touchpad down/up event
STEPS = [
    ("PRESS 1", ("button", "a", True)),
    ("RELEASE 1", ("button", "a", False)),
    ("PRESS 2", ("button", "b", True)),
    ("RELEASE 2", ("button", "b", False)),
    ("SPECIAL PRESS 1", ("button", "back", True)),
    ("SPECIAL RELEASE 1", ("button", "back", False)),
    ("HAT 1 1", ("button", "dpup", True)),
    ("HAT 1 0", ("button", "dpup", False)),
    ("AXIS x 16000", ("axis", "leftx", 16000)),
    ("AXIS x 0", ("axis", "leftx", 0)),
    ("AXIS z 12345", ("axis", "rightx", 12345)),
    ("AXIS z 0", ("axis", "rightx", 0)),
    ("AXIS rx 32767", ("axis", "lefttrigger", 32767)),
    ("AXIS rx 0", ("axis", "lefttrigger", 0)),
    ("MOTION 100 -200 300 -4096 4096 8192", ("sensor", None, True)),
    ("MOTION 0 0 0 0 0 0", ("sensor", None, False)),
    ("TOUCH 0 1000 -1000 500", ("touch", "down", None)),
    ("TOUCH 0 0 0 0", ("touch", "up", None)),
]
AXIS_TOL = 256  # evdev rescales the descriptor's range into SDL's; allow a little rounding

# What a path is expected to lack, so a report shows new differences apart from ones already understood -- and a
# known gap that stops showing up is reported as possibly fixed. (path glob, check glob, detail substring or None):
# the substring pins an entry to the symptom it explains, so the same check failing another way still counts as new.
# An optional 5th field, OLDER_LIBRARY, marks a gap the current library has fixed but an older one still shows; a 6th
# names the library commit that fixed it. A match is just a match, not a possible fix. A gap explains itself only on a
# library without that commit (known()'s lib, the board's CONFIG? libsha): on one with it, the gap is new; when that
# can't be told (no lib, no local clone, GitHub unreachable), the reason reads "possibly: ...".
OLDER_LIBRARY = "older library"
# For the compare API when the clone can't answer; HIL_LIB_GITHUB="" (a private library fork) never asks GitHub.
LIB_GITHUB = os.environ.get("HIL_LIB_GITHUB", "LeeNX/ESP32-BLE-Gamepad")
KNOWN = [
    (
        "*",
        "step:AXIS rx 0",
        "lefttrigger=16383",
        "released trigger reads 16383 (half): SInput's released trigger is -32768, the library sends 0",
    ),
    (
        "*",
        "fact:trigger_rest",
        "'lefttrigger': 16383, 'righttrigger': 16383",
        "library before the report-on-open change (LeeNX/ESP32-BLE-Gamepad#375): triggers read 16383 (half) at"
        " rest, for the same reason: SInput's released trigger is -32768, the library sends 0",
        OLDER_LIBRARY,
        "165dfb31208a9ea8848c719f68b85e3a3dcbea86",  # Merge #375 (sinput-report-on-open)
    ),
    # SDL's evdev backend reads the battery and drives the RGB/player LEDs through the sinput driver's power_supply
    # and LED class devices: sdl3-sinput-probe v0.4.0-rc1's Linux build carries that patch (LeeNX/SDL
    # sinput-evdev-sysfs-3.4). hid-generic has neither, and an older probe shows these on evdev@sinput too.
    (
        "evdev@hid-generic",
        "fact:battery",
        "power=unknown battery=-1",
        "hid-generic exposes no power_supply for SInput's battery, so SDL's evdev backend has nothing to read",
    ),
    (
        "*",
        "fact:battery",
        "power=unknown battery=-1",
        "library before the SInput power-status fix (LeeNX/ESP32-BLE-Gamepad sinput-power-status) reports plug"
        " status UNKNOWN unless charging state is set, and SDL then drops the level",
        OLDER_LIBRARY,
        "e4e66fdb3d886957afd6e960320feedf94b3f6ba",  # Merge #368 (sinput-power-status)
    ),
    (
        "*",
        "fact:battery_at_open",
        "1 s in ('unknown', -1)",
        "library before the report-on-open change (LeeNX/ESP32-BLE-Gamepad#375): SDL learns the battery only from an"
        " input report after it opens the gamepad, and that library sends none on open, so it waits for input or the"
        " SInput heartbeat (60 s by default)",
        OLDER_LIBRARY,
        "06d1548fdd69ee1395aa73faea2684af9cd39820",  # #375's own commit, so a build of its branch counts too
    ),
    # SDL's evdev backend reads sensors from a separate accelerometer input device (INPUT_PROP_ACCELEROMETER) whose
    # uniq (EVIOCGUNIQ) equals the gamepad node's. Under hid-generic there's no such device. The sinput driver makes one,
    # and from 0.4.6 sets uniq, so SDL pairs it; 0.4.5 and older leave uniq unset (EVIOCGUNIQ fails with ENOENT), and
    # evdev@sinput's fact:sensors and MOTION steps then show as new gaps: upgrade the driver.
    (
        "evdev@hid-generic",
        "fact:sensors",
        "accel=0 gyro=0",
        "hid-generic makes no separate accelerometer input device, the only place SDL's evdev backend reads sensors",
    ),
    (
        "evdev@hid-generic",
        "step:MOTION*",
        "saw no events",
        "no sensors on the evdev path under hid-generic",
    ),
    (
        "evdev@*",
        "fact:touchpad",
        "touchpads=0",
        "SDL's evdev backend has no touchpad support (the sinput driver's touchpad device goes unused)",
    ),
    ("evdev@*", "step:TOUCH*", "saw no events", "no touchpad on the evdev path"),
    (
        "evdev@hid-generic",
        "out:led",
        "sdl=0 ",
        "hid-generic registers no LED class device for SDL's evdev backend",
    ),
    (
        "evdev@hid-generic",
        "out:player",
        "recv=0",
        "hid-generic registers no player LED class devices for SDL's evdev backend",
    ),
    (
        "evdev@hid-generic",
        "out:rumble",
        "sdl=0 ",
        "hid-generic: no force-feedback usage in the SInput descriptor",
    ),
    # Under hid-generic, SDL has no SInput mapping for the evdev device and guesses one from Linux gamepad
    # conventions, while hid-generic just numbers SInput's buttons (usage n -> BTN_A + n-1, from the 17th on
    # BTN_TRIGGER_HAPPY*) and axes in report order. linux-hid-sinput and SDL's own SInput driver (hidapi) map it.
    (
        "evdev@hid-generic",
        "step:SPECIAL*",
        "saw no events",
        "hid-generic gives SInput's Back BTN_TRIGGER_HAPPY2, which SDL's guessed evdev mapping leaves out",
    ),
    (
        "evdev@hid-generic",
        "step:HAT*",
        "saw y",
        "SInput's dpad is buttons, not a hat: hid-generic gives dpad up BTN_WEST, which SDL's guessed evdev"
        " mapping reads as y",
    ),
    (
        "evdev@hid-generic",
        "step:AXIS z 12345",
        "saw lefttrigger",
        "hid-generic gives SInput's right stick X ABS_Z, which SDL's guessed evdev mapping reads as the left"
        " trigger (the Xbox layout)",
    ),
    (
        "evdev@hid-generic",
        "step:AXIS rx *",
        "saw rightx",
        "hid-generic gives SInput's left trigger ABS_RX, which SDL's guessed evdev mapping reads as the right"
        " stick X (the Xbox layout)",
    ),
]


@functools.cache
def library_has(fix, lib):
    """True if library commit lib (CONFIG?'s libsha) contains commit fix, False if not, None if that can't be told.
    Asks the rig's library clone (rig.lib_dir, as builder/build.sh), then GitHub's compare API."""
    if not lib or not re.fullmatch(r"[0-9a-f]{7,40}", lib):
        return None  # "?", "unknown" (a build without -D HIL_LIB_SHA)
    from hil import config  # noqa: PLC0415 -- only when an OLDER_LIBRARY entry is in question

    clone = pathlib.Path(
        config.get("rig.lib_dir") or pathlib.Path.home() / "src/ESP32-BLE-Gamepad"
    ).expanduser()
    if (clone / ".git").exists():
        r = subprocess.run(
            ["git", "-C", str(clone), "merge-base", "--is-ancestor", fix, lib],
            capture_output=True,
            check=False,
        )
        if r.returncode == 0:
            return True
        shallow = subprocess.run(
            ["git", "-C", str(clone), "rev-parse", "--is-shallow-repository"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
        if r.returncode == 1 and shallow == "false":
            return False
        # 1 in a shallow clone (the history between them may be cut off), or 128 (a commit this clone doesn't have):
        # not conclusive, ask GitHub
    if not LIB_GITHUB:
        return None
    req = urllib.request.Request(
        f"https://api.github.com/repos/{LIB_GITHUB}/compare/{fix}...{lib}",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "hil-sdl3probe"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as f:
            return json.load(f)["status"] in ("ahead", "identical")
    except Exception:  # noqa: BLE001 -- offline, rate-limited, unknown commit: can't tell
        return None


def known(path, check, detail=None, lib=None):
    """The KNOWN reason for this path/check (and, if the entry pins one, this symptom), or None. With detail=None
    (the check passed) only the path and check are matched, to flag a known gap that may be fixed; OLDER_LIBRARY
    entries are skipped then. On a gap, an OLDER_LIBRARY entry explains it only if lib (the board's library commit)
    lacks the entry's fix: with the fix, the gap is new; can't tell, its reason reads "possibly: ..."."""
    for pglob, cglob, symptom, why, *flags in KNOWN:
        if not (fnmatch.fnmatchcase(path, pglob) and fnmatch.fnmatchcase(check, cglob)):
            continue
        older = OLDER_LIBRARY in flags
        if detail is None and older:
            continue  # the current library fixed it: a match is expected
        if detail is None or symptom is None or symptom in detail:
            if older:
                has = library_has(flags[1], lib)
                if has:
                    continue  # this library has the fix: something else is wrong
                if has is None:
                    return f"possibly: {why}"
            return why
    return None


def observe(events, expect):
    """What `events` (one step's window) show for `expect`, as a short JSON-friendly value."""
    kind, name, _ = expect
    if kind == "button":
        states = [e["down"] for e in events if e["ev"] == "button" and e["name"] == name]
        return states[-1] if states else None
    if kind == "axis":
        vals = [e["value"] for e in events if e["ev"] == "axis" and e["name"] == name]
        return vals[-1] if vals else None
    if kind == "sensor":
        last = {}
        for e in events:
            if e["ev"] == "sensor":
                last[e["name"]] = e["data"]
        return last or None
    if kind == "touch":
        acts = [e["action"] for e in events if e["ev"] == "touch"]
        return acts or None
    return None


def evaluate(expect, seen, before=None):
    """True when `seen` (from observe) matches `expect`. `before` is the axis value before the step: an axis that
    doesn't move sends no event, so no event still matches when it already sat at the target."""
    kind, name, want = expect
    if kind == "button":
        return seen is want
    if kind == "axis":
        v = seen if seen is not None else before
        return v is not None and abs(v - want) <= AXIS_TOL
    if kind == "sensor":
        # Both sensors, either way: a reset seen on one of them doesn't show the other one went back to zero.
        if seen is None or not {"accel", "gyro"} <= set(seen):
            return False
        moved = any(abs(x) > 1e-3 for data in seen.values() for x in data)
        return moved == want
    if kind == "touch":
        return bool(seen) and name in seen
    return False


def summarize_events(events):
    """A one-line digest of a window's events, for a GAP line."""
    out = []
    for e in events:
        if e["ev"] == "button":
            out.append(f"{e['name']}{'+' if e['down'] else '-'}")
        elif e["ev"] == "axis":
            out.append(f"{e['name']}={e['value']}")
        elif e["ev"] == "touch":
            out.append(f"touch:{e['action']}")
        elif e["ev"] == "sensor":
            out.append(f"{e['name']}={[round(x, 3) for x in e['data']]}")
        else:
            out.append(e["ev"])
    return " ".join(out) or "no events"


def wait_for(probes, pred, t0, timeout=1.0):
    """Per probe label: the first event at/after t0 matching pred, or None after timeout."""
    found = {p.label: None for p in probes}
    end = time.monotonic() + timeout
    while time.monotonic() < end and any(v is None for v in found.values()):
        for p in probes:
            if found[p.label] is None:
                hits = [e for e in p.events_between(t0, 2**63) if pred(e)]
                if hits:
                    found[p.label] = hits[0]
        time.sleep(0.003)
    return found
