"""Read the DUT the way a Unity game does: the Unity Input System probe (leenx-foss/unity-inputsystem-probe), a small
Unity player that writes what Unity makes of a gamepad as JSON lines.

Unity builds a device from the HID element list on macOS and Windows. That's where lemmingDev/ESP32-BLE-Gamepad#364's
hat bugs live: 8-bit hats crash Input System < 1.20's device builder, and several hats in one collection mirror each
other on Windows. SDL (`sdlgamepad.py`) parses the same descriptor its own way, so it can't stand in for Unity.

`Probe` runs one player for the session and tails its output file on a thread. The player opens a 320x200 window and
keeps reading while it's in the background.

    p = Probe(find_player(), match="*HILpad*")
    dev = p.device()                    # the "device" line, or None (then p.why_no_device() says why)
    p.wait_hats(lambda h: ..., timeout) # h: {hat name: (sign x, sign y)} from the value lines so far
    p.stop()
"""

import json
import os
import pathlib
import subprocess
import tempfile
import threading
import time


def find_player(explicit=None):
    """--unity-probe, else $HIL_UNITY_PROBE: a UnityProbe.app / .exe / .x86_64. None if the one named doesn't exist:
    a mistyped --unity-probe must not quietly run another build."""
    c = explicit or os.environ.get("HIL_UNITY_PROBE")
    if c and pathlib.Path(c).expanduser().exists():
        return pathlib.Path(c).expanduser()
    return None


def executable(player):
    p = pathlib.Path(player)
    if p.suffix == ".app":
        exes = sorted((p / "Contents" / "MacOS").iterdir())
        if not exes:
            raise FileNotFoundError(f"no executable in {p}/Contents/MacOS")
        return exes[0]
    return p


def first_line(e, key="msg"):
    """The first line of a probe event's text field; "" when it's missing, empty or not a string."""
    v = e.get(key)
    return v.splitlines()[0] if isinstance(v, str) and v.strip() else ""


def _sign(v):
    return (v > 0.5) - (v < -0.5)


class Probe:
    def __init__(self, player, match="*", wait=20, events=3600):
        self.dir = pathlib.Path(tempfile.mkdtemp(prefix="unityprobe-"))
        self.out = self.dir / "probe.jsonl"
        self.log = self.dir / "player.log"
        self.argv = [
            str(executable(player)),
            "-logFile",
            str(self.log),
            "-probe-out",
            str(self.out),
            "-probe-match",
            match,
            "-probe-wait",
            str(wait),
            "-probe-events",
            str(events),
        ]
        self.wait = wait
        self.events = []
        self.hats = {}  # hat name -> (sign x, sign y), from the value lines
        self._cv = threading.Condition()
        self.proc = subprocess.Popen(
            self.argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        self._reader = threading.Thread(target=self._tail, daemon=True)
        self._reader.start()

    def _tail(self):
        while not self.out.exists():
            if self.proc.poll() is not None and not self.out.exists():
                return
            time.sleep(0.05)
        with self.out.open() as f:
            buf = ""
            while True:
                chunk = f.readline()
                if not chunk:
                    if self.proc.poll() is None:
                        time.sleep(0.01)
                        continue
                    # The player has exited: take whatever it wrote after our last read, the last line even
                    # without its newline. Its final "device" / "end" line can land just before it exits.
                    for line in (buf + f.read()).splitlines():
                        self._take(line)
                    return
                buf += chunk
                if not buf.endswith("\n"):
                    continue  # a line still being written
                line, buf = buf, ""
                self._take(line)

    def _take(self, line):
        try:
            ev = json.loads(line)
        except ValueError:
            return
        if not isinstance(ev, dict):
            return
        name = None  # set for a well-formed hat line only
        if ev.get("ev") == "value" and ev.get("kind") == "hat":
            try:
                (x, y), name = ev["value"], ev["name"]
                if not isinstance(name, str):
                    raise TypeError("hat name is not a string")
                hat = (_sign(x), _sign(y))
            except (KeyError, TypeError, ValueError):
                # Keep it visible (why_no_device, a failing assert's events) instead of killing this thread.
                ev, name = {"ev": "malformed", "line": line.strip()}, None
        with self._cv:
            self.events.append(ev)
            if ev.get("ev") == "value" and name is not None:
                self.hats[name] = hat
            self._cv.notify_all()

    def _wait(self, pred, timeout):
        """Wait until pred() (called under the lock) is truthy or the player exits; -> its last value."""
        end = time.monotonic() + timeout
        with self._cv:
            while True:
                v = pred()
                left = end - time.monotonic()
                if v or left <= 0 or (self.proc.poll() is not None and not self._reader.is_alive()):
                    return v
                self._cv.wait(min(left, 0.1))

    def of(self, kind):
        with self._cv:
            return [e for e in self.events if e.get("ev") == kind]

    def device(self, timeout=None):
        """The first "device" line; None once the player gave up (nomatch), quit or died first."""

        def got():  # the first "device", "nomatch" or "end" line: each ends the wait
            for e in self.events:
                if e.get("ev") in ("device", "nomatch", "end"):
                    return e
            return None

        e = self._wait(got, self.wait + 15 if timeout is None else timeout)
        return e if e and e.get("ev") == "device" else None

    def start(self):
        s = self.of("start")
        return s[0] if s else None

    def exceptions(self):
        return [e for e in self.of("log") if e.get("type") == "Exception"]

    def why_no_device(self):
        parts = []
        if self.proc.poll() is not None and not self.of("end"):
            parts.append(f"the player died (exit {self.proc.returncode}, no end line)")
        for e in self.exceptions()[:3]:
            parts.append("exception: " + first_line(e))
        for e in self.of("nomatch"):
            parts.append("Unity had: " + (", ".join(e.get("devices") or []) or "no devices"))
        for e in self.of("unsupported")[-1:]:
            parts.append("unsupported: " + ", ".join(e.get("devices") or []))
        for e in self.of("malformed")[:3]:
            parts.append("malformed probe line: " + e["line"][:120])
        if not self.of("start"):
            parts.append("no output at all")
        return "; ".join(parts) + f" (player log: {self.log})"

    def wait_hats(self, pred, timeout=2.0):
        """Wait until pred({hat name: (sx, sy)}) is truthy; -> the hat state it last saw."""
        with self._cv:
            snap = dict(self.hats)
        if pred(snap):
            return snap
        self._wait(lambda: pred(dict(self.hats)), timeout)
        with self._cv:
            return dict(self.hats)

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self._reader.join(2)
