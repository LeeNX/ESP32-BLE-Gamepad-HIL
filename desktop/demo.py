#!/usr/bin/env python3
"""Show what the gamepad can do: one command, then watch.

    python demo.py

It finds the board, opens a page in your browser and plays a 30 s show, over and over until Ctrl-C: the sticks draw
circles and eights, the buttons light up, the pad tilts, its battery drains and charges, it rumbles and changes colour.

It's all real. The board is told what to do over its USB cable, sends it to this computer over Bluetooth as a gamepad
does, and the page draws what SDL3 (what many games read gamepads with) got. Rumble and light go the other way: SDL3
sends them, and the page draws what the board says it received.

Needs a board with the `sinput` firmware, paired to this computer, and SDL3 (docs/desktop/demo.md says how).
`--film show.webm` saves one round as a video, without opening a window (needs Chrome).
"""

import argparse
import ctypes
import http.server
import json
import math
import os
import pathlib
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "host"))
import sdl3pyprobe as probe  # noqa: E402 -- desktop/, beside this script
from hidgamepad import board_addr  # noqa: E402
from serial.tools import list_ports  # noqa: E402

from hil.serialdev import REPLY_PREFIXES, SerialDev, SerialError  # noqa: E402

CHROMES = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    "google-chrome",
    "chromium",
)
SETUP = "docs/desktop/demo.md has the steps."
FULL = 32767
ONE_G = 4096  # MOTION's accelerometer counts
FRAME_S = 0.016

state = {
    "name": "",
    "via": "as SDL3 sees it",
    "caption": "",
    "down": [],
    "axes": {},
    "battery": {"state": "unknown", "percent": 0},
    "accel": [0, 0, 0],
    "rumble": {"left": 0, "right": 0},
    "rgb": [0, 0, 0],
    "film": "",
}
said = {what: threading.Event() for what in ("ready", "video")}
video = []
to_sdl = queue.Queue()  # what the show wants SDL3 to send to the gamepad: SDL is the main thread's
over = threading.Event()


class Page(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/":
            body = (HERE / "gamepad.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/stream":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                while not over.is_set():
                    self.wfile.write(f"data: {json.dumps(state)}\n\n".encode())
                    time.sleep(1 / 90)
            except OSError:
                pass  # the page was closed
        else:
            self.send_error(404)

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        what = self.path.strip("/")
        if what == "video":
            video.append(body)
        if what in said:
            said[what].set()
        self.send_response(204)
        self.end_headers()

    def log_message(self, *_):
        pass


class Show(threading.Thread):
    """Tells the board what to do, scene by scene."""

    def __init__(self, dut):
        super().__init__(daemon=True)
        self.dut, self.told, self.error = dut, {}, None
        self.go, self.round_done = threading.Event(), threading.Event()

    def tell(self, line):
        """Send a command that sets something, unless the board already has it so."""
        what = " ".join(line.split()[:2]) if line.startswith(("AXIS", "HAT")) else line.split()[0]
        if self.told.get(what) != line:
            self.dut.ok(line)
            self.told[what] = line

    def frames(self, secs, frame):
        """Call frame(0..1) over and over for `secs`."""
        start = time.monotonic()
        while not over.is_set() and (t := time.monotonic() - start) < secs:
            frame(t / secs)
            time.sleep(max(0.0, FRAME_S - (time.monotonic() - start - t)))

    def stick(self, axes, x, y):
        for a, v in zip(axes, (x, y), strict=True):
            self.tell(f"AXIS {a} {round(max(-1, min(1, v)) * FULL)}")

    def button(self, n, down):
        if down != self.told.get(n, False):
            self.dut.ok(f"{'PRESS' if down else 'RELEASE'} {n}")
            self.told[n] = down

    def rest(self):
        for n in range(1, 7):  # a slow reply can end the buttons' scene with one still down
            self.button(n, False)
        for a in "xyz":
            self.tell(f"AXIS {a} 0")
        self.tell("AXIS rz 0")
        for a in ("rx", "ry"):  # SInput's triggers: let go is the bottom of the range
            self.tell(f"AXIS {a} {-FULL - 1}")
        self.tell("HAT 1 0")
        self.tell(f"MOTION 0 0 0 0 0 {ONE_G}")

    def outputs(self):
        """What the board says it was last sent."""
        ask = lambda c: self.dut.command(c, prefixes=(*REPLY_PREFIXES, "RUMBLE", "RGB"))  # noqa: E731
        got = dict(p.split("=") for p in ask("RUMBLE?").split() if "=" in p)
        # The amplitudes come as 0 to 255.
        state["rumble"] = {k: min(1.0, int(got.get(k, 0)) / 255) for k in ("left", "right")}
        got = dict(p.split("=") for p in ask("RGB?").split() if "=" in p)
        state["rgb"] = [int(got.get(k, 0)) for k in "rgb"]

    # The scenes: (what the page says, how long, what to do at 0..1 of it)

    def circles(self, u):
        e, a = min(1, u * 8, (1 - u) * 8), 2 * math.pi * 3 * u
        self.stick("xy", math.sin(a) * e, -math.cos(a) * e)
        self.stick(("z", "rz"), -math.sin(a) * e, -math.cos(a) * e)

    def eights(self, u):
        e, a = min(1, u * 8, (1 - u) * 8), 2 * math.pi * 2 * u
        self.stick("xy", math.sin(a) * e, math.sin(2 * a) * 0.7 * e)
        self.stick(("z", "rz"), math.sin(2 * a) * 0.7 * e, math.sin(a) * e)

    def buttons(self, u):
        n = int(u * 24)
        want = {(4, 2, 1, 3, 5, 6)[n % 6]} if n < 23 else set()
        for b in range(1, 7):
            self.button(b, b in want)
        self.tell(f"HAT 1 {n % 8 + 1 if n < 23 else 0}")

    def triggers(self, u):
        v = [max(0.0, math.sin(2 * math.pi * 2 * u + p)) for p in (0, math.pi)]
        for a, x in zip(("rx", "ry"), v, strict=True):
            self.tell(f"AXIS {a} {round(-FULL - 1 + x * (2 * FULL + 1))}")

    def tilt(self, u):
        """Rock it side to side, then to and fro: gravity as the accelerometer would feel it."""
        roll = 0.6 * math.sin(4 * math.pi * u) if u < 0.5 else 0.0
        pitch = 0.0 if u < 0.5 else 0.4 * math.sin(4 * math.pi * (u - 0.5))
        x, z = math.sin(roll) * math.cos(pitch), math.sin(pitch)
        up = math.cos(roll) * math.cos(pitch)
        self.tell(f"MOTION 0 0 0 {round(-x * ONE_G)} {round(-z * ONE_G)} {round(up * ONE_G)}")

    def drain(self, u):
        self.tell("POWERSTATE 3 3 2 2")
        self.tell(f"BATTERY {round(100 - 95 * u)}")

    def charge(self, u):
        self.tell("POWERSTATE 3 2 3 2")
        self.tell(f"BATTERY {round(5 + 95 * u)}")

    def shake(self, u):
        beat = int(u * 6)
        left, right = ((1, 0), (0, 1), (1, 1), (0.4, 0), (0, 0.4), (0, 0))[min(beat, 5)]
        if self.told.get("beat") != beat:
            self.told["beat"] = beat
            to_sdl.put(("rumble", left, right))
        self.outputs()

    def colours(self, u):
        step = int(u * 6)
        if self.told.get("step") != step:
            self.told["step"] = step
            rgb = (
                (255, 40, 40),
                (255, 170, 0),
                (40, 220, 90),
                (0, 170, 255),
                (170, 80, 255),
                (0, 0, 0),
            )
            to_sdl.put(("led", *rgb[min(step, 5)]))
        self.outputs()

    def run(self):
        scenes = (
            ("Sticks: circles", 5, self.circles),
            ("Sticks: figures of eight", 5, self.eights),
            ("Buttons and direction pad", 3.5, self.buttons),
            ("Triggers", 2.5, self.triggers),
            ("Motion: tilting the pad", 5, self.tilt),
            ("Battery: running down", 2.5, self.drain),
            ("Battery: charging", 2, self.charge),
            ("Rumble: sent to the pad", 3.5, self.shake),
            ("Light: set by the computer", 3, self.colours),
        )
        try:
            self.rest()
            self.drain(0)
            to_sdl.put(("led", 0, 0, 0))
            self.go.wait()
            time.sleep(1)
            while not over.is_set():
                self.told.pop("beat", None)
                self.told.pop("step", None)
                for caption, secs, frame in scenes:
                    state["caption"] = caption
                    self.frames(secs, frame)
                    self.rest()
                self.round_done.set()
        except (SerialError, OSError) as e:
            self.error = e
            over.set()
        finally:
            self.leave()

    def leave(self):
        """Leave the board at rest. Here, not in main(): only one thread may talk to it."""
        try:
            self.dut.ok("RESET")
            self.told.clear()
            self.rest()
            self.dut.ok("POWERSTATE 0 0 0 0")
        except (SerialError, OSError) as e:
            self.error = self.error or e


def is_board(sdl, which, name, addr):
    """Whether SDL's device is this board: by the name it advertises (macOS), or by the Bluetooth address in the
    device's path (Windows, which names it by its model). Every SInput board has the same vendor and product."""
    said = probe.text(sdl.GetJoystickNameForID(which))
    path = probe.text(sdl.GetJoystickPathForID(which)).lower()
    return said == name or said.endswith(" " + name) or bool(addr) and addr.replace("-", "") in path


def find_board(port):
    """The first board that answers on a USB cable with the sinput firmware."""
    other = []
    for p in [port] if port else [p.device for p in list_ports.comports() if p.vid]:
        try:
            dut = SerialDev(p)
            dut.wait_ready(timeout=6)
            profile = dut.config().get("profile")
        except (SerialError, OSError, ValueError):
            continue
        if profile == "sinput":
            return dut
        other.append(f"{p} has the {profile!r} firmware")
        dut.close()
    sys.exit(
        f"No board with the sinput firmware found{': ' + ', '.join(other) if other else ''}. {SETUP}"
    )


def main():
    ap = argparse.ArgumentParser(
        description="Show what the gamepad can do, in a page in your browser."
    )
    ap.add_argument(
        "--port", default=os.environ.get("HIL_PORT"), help="the board's port (default: looked for)"
    )
    ap.add_argument(
        "--film", type=pathlib.Path, metavar="FILE.webm", help="save one round as a video"
    )
    a = ap.parse_args()
    chrome = next(filter(None, map(shutil.which, CHROMES)), None)
    if a.film and not chrome:
        ap.error("--film needs Chrome")
    lib = probe.find_lib()
    if not lib:
        sys.exit(f"SDL3 isn't installed. {SETUP}")

    print("Looking for the board ...")
    dut = find_board(a.port)
    dut.begin()  # opening the port can restart the board: it links again by itself
    name = dut.command("NAME?").removeprefix("NAME ")
    print(f"Found {name}. Waiting for its Bluetooth link ...")
    try:
        dut.wait_connected(timeout=40)
    except SerialError:
        sys.exit(f"{name} isn't linked: pair it in this computer's Bluetooth settings. {SETUP}")

    sdl = probe.load(lib)
    sdl.SetMainReady()
    for hint in (b"SDL_JOYSTICK_HIDAPI", b"SDL_JOYSTICK_HIDAPI_SINPUT"):
        sdl.SetHint(hint, b"1")
    if not sdl.Init(probe.INIT):
        sys.exit(f"SDL3: {probe.text(sdl.GetError())}")
    addr = board_addr(dut)
    ev, pad, ours = ctypes.create_string_buffer(128), None, None
    end = time.monotonic() + 15
    while not pad and time.monotonic() < end:
        while sdl.PollEvent(ev):
            kind = int.from_bytes(ev[0:4], "little")
            which = int.from_bytes(ev[16:20], "little")
            if kind == probe.EV_ADDED and not pad and is_board(sdl, which, name, addr):
                pad, ours = sdl.OpenGamepad(which), which
        time.sleep(0.02)
    if not pad:
        sys.exit(
            f"SDL3 sees no gamepad. Remove {name} in the Bluetooth settings and pair it again. {SETUP}"
        )
    state["name"] = name
    sdl.SetGamepadSensorEnabled(pad, 1, True)

    web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
    web.daemon_threads = True
    threading.Thread(target=web.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{web.server_port}/"
    browser = profile = None
    if a.film:
        profile = tempfile.mkdtemp(prefix="gamepad-demo-")
        browser = subprocess.Popen(
            [
                chrome,
                "--headless=new",
                f"--user-data-dir={profile}",
                "--no-first-run",
                "--window-size=1280,720",
                url + "#film",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    else:
        print(f"The show is at {url} (Ctrl-C ends it)")
        webbrowser.open(url)

    show, down, last, filming, stop_at = Show(dut), set(), {}, a.film is not None, None
    show.start()
    if not filming:
        show.go.set()
    started = time.monotonic()
    try:
        while not over.is_set():
            while sdl.PollEvent(ev):
                kind = int.from_bytes(ev[0:4], "little")
                if int.from_bytes(ev[16:20], "little") != ours:
                    continue  # another gamepad's
                what, f = probe.event_fields(sdl, kind, ev, last) or (None, None)
                if what == "button":
                    (down.add if f["down"] else down.discard)(f["name"])
                    state["down"] = sorted(down)
                elif what == "axis":
                    state["axes"] = {**state["axes"], f["name"]: max(-1.0, f["value"] / FULL)}
                elif what == "sensor" and f["name"] == "accel":
                    state["accel"] = f["data"]
                elif what == "power":
                    state["battery"] = {"state": f["state"], "percent": max(0, f["battery"])}
                elif what == "removed":
                    sys.exit("the gamepad's Bluetooth link dropped")
            while not to_sdl.empty():
                do, *v = to_sdl.get()
                if do == "rumble":
                    sdl.RumbleGamepad(pad, *(round(x * 65535) for x in v), 3000)
                else:
                    sdl.SetGamepadLED(pad, *v)
            if filming:
                if said["ready"].is_set() and not show.go.is_set():
                    time.sleep(0.5)
                    state["film"] = "record"
                    show.go.set()
                if show.round_done.is_set() and not stop_at:
                    stop_at = time.monotonic()
                    state["film"] = "stop"
                if said["video"].is_set():
                    a.film.write_bytes(video[0])
                    print(f"Saved {a.film} ({len(video[0]) / 1e6:.1f} MB)")
                    break
                if time.monotonic() - started > 90:
                    sys.exit("no video from the page")
            time.sleep(0.004)
    except KeyboardInterrupt:
        pass
    finally:
        over.set()
        show.go.set()
        show.join(20)  # a command it is waiting on can take 12 s to give up
        if browser:
            browser.terminate()
            browser.wait(10)
            shutil.rmtree(profile, ignore_errors=True)
        sdl.RumbleGamepad(pad, 0, 0, 0)
        sdl.CloseGamepad(pad)
        sdl.Quit()
    if show.error:
        sys.exit(f"The board stopped answering: {show.error}")


if __name__ == "__main__":
    main()
