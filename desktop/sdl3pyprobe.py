"""LeeNX/sdl3-sinput-probe's `sdl3probe --json` in Python: the same options, facts and events, from any SDL3 library.

For a Windows PC with Smart App Control on: it blocks the probe's own exe and the SDL3.dll built with it, and lets
libsdl.org's SDL3.dll load (3.4.22, 2026-12-30). `-m sinput` uses it there by itself once that DLL is in place
(docs/desktop/setup-windows.md); elsewhere, `--sdl3-probe=sdl3pyprobe.py`.

    python sdl3pyprobe.py --json [--wait S] [--events S] [--rumble LO HI MS] [--led R G B] [--player N] [--no-hidapi]

The library: $HIL_SDL3_LIB, else the first of LIBS under $HIL_SDL3_ROOT (default ~/sdl3)/current. SIGINT, SIGTERM or
the end of stdin (when it's a pipe: Windows can't send a process a signal it could act on) end the event stream, and
the final.* facts are still printed. Event times are on time.monotonic_ns()'s clock.
"""

import argparse
import ctypes as C
import json
import os
import pathlib
import signal
import struct
import sys
import threading
import time

LIBS = ("SDL3.dll", "bin/SDL3.dll", "lib/libSDL3.dylib", "lib/libSDL3.so")

INIT = 0x1000 | 0x2000 | 0x8000  # HAPTIC, GAMEPAD, SENSOR
EV_QUIT, EV_BATTERY, EV_AXIS, EV_DOWN, EV_UP, EV_ADDED, EV_REMOVED = (
    (0x100, 0x607) + tuple(range(0x650, 0x655))  # SDL_events.h, SDL 3.4
)
EV_TOUCH = {0x656: "down", 0x657: "motion", 0x658: "up"}
EV_SENSOR = 0x659
BUTTONS, AXES = 26, 6
SENSORS = {1: "accel", 2: "gyro"}
POWER = {0: "unknown", 1: "on_battery", 2: "no_battery", 3: "charging", 4: "charged"}
CONNECTION = {0: "unknown", 1: "wired", 2: "wireless"}
BACKEND = {
    "h": "hidapi",
    "x": "xinput",
    "w": "wgi",
    "r": "rawinput",
    "g": "gameinput",
    "m": "mfi",
    "v": "virtual",
    "\0": {"win32": "dinput", "darwin": "iokit"}.get(sys.platform, "evdev"),
}


class Guid(C.Structure):
    _fields_ = [("data", C.c_uint8 * 16)]


def find_lib():
    given = os.environ.get("HIL_SDL3_LIB")
    if given:
        return given if os.path.exists(given) else None
    root = pathlib.Path(os.environ.get("HIL_SDL3_ROOT") or pathlib.Path.home() / "sdl3") / "current"
    return next((str(root / p) for p in LIBS if (root / p).exists()), None)


def load(path):
    """The library, with the argument and result types of what's used here."""
    sdl = C.CDLL(path)
    P, S, N, U, B, F = C.c_void_p, C.c_char_p, C.c_int, C.c_uint32, C.c_bool, C.c_float
    for name, res, *args in (
        ("SetMainReady", None),
        ("SetHint", B, S, S),
        ("Init", B, U),
        ("Quit", None),
        ("GetError", S),
        ("GetVersion", N),
        ("GetRevision", S),
        ("GetTicksNS", C.c_uint64),
        ("PollEvent", B, P),
        ("PumpEvents", None),
        ("free", None, P),
        ("GetJoysticks", C.POINTER(U), C.POINTER(N)),
        ("GetJoystickNameForID", S, U),
        ("GetJoystickPathForID", S, U),
        ("GetJoystickVendorForID", C.c_uint16, U),
        ("GetJoystickProductForID", C.c_uint16, U),
        ("GetJoystickGUID", Guid, P),
        ("GUIDToString", None, Guid, S, N),
        ("IsGamepad", B, U),
        ("GetGamepadTypeForID", N, U),
        ("GetGamepadStringForType", S, N),
        ("GetGamepadStringForButton", S, N),
        ("GetGamepadStringForAxis", S, N),
        ("OpenGamepad", P, U),
        ("CloseGamepad", None, P),
        ("GetGamepadJoystick", P, P),
        ("GetGamepadName", S, P),
        ("GetGamepadPath", S, P),
        ("GetGamepadSerial", S, P),
        ("GetGamepadVendor", C.c_uint16, P),
        ("GetGamepadProduct", C.c_uint16, P),
        ("GetGamepadProductVersion", C.c_uint16, P),
        ("GetGamepadType", N, P),
        ("GetRealGamepadType", N, P),
        ("GetGamepadConnectionState", N, P),
        ("GetGamepadPowerInfo", N, P, C.POINTER(N)),
        ("GetGamepadProperties", U, P),
        ("GetBooleanProperty", B, U, S, B),
        ("GamepadHasButton", B, P, N),
        ("GamepadHasAxis", B, P, N),
        ("GetGamepadAxis", C.c_int16, P, N),
        ("GetNumGamepadTouchpads", N, P),
        ("GetNumGamepadTouchpadFingers", N, P, N),
        ("GamepadHasSensor", B, P, N),
        ("GetGamepadSensorDataRate", F, P, N),
        ("SetGamepadSensorEnabled", B, P, N, B),
        ("GetGamepadMapping", P, P),
        ("RumbleGamepad", B, P, C.c_uint16, C.c_uint16, U),
        ("SetGamepadLED", B, P, C.c_uint8, C.c_uint8, C.c_uint8),
        ("SetGamepadPlayerIndex", B, P, N),
    ):
        f = getattr(sdl, f"SDL_{name}")
        f.restype, f.argtypes = res, args
        setattr(sdl, name, f)
    return sdl


def text(b):
    return (b or b"").decode("utf-8", "replace")


def out(obj):
    print(json.dumps(obj, separators=(",", ":")), flush=True)


def fact(key, value):
    out({"fact": key, "value": int(value) if isinstance(value, bool) else value})


def event_fields(sdl, kind, raw, last):
    """An SDL_Event's (name, {fields}) as the probe prints them; None for one it doesn't. `last`: each sensor's last
    reading, since one that hasn't changed isn't printed."""
    if kind in (EV_DOWN, EV_UP):
        b, down = struct.unpack_from("<B?", raw, 20)
        return "button", {"name": text(sdl.GetGamepadStringForButton(b)), "down": down}
    if kind == EV_AXIS:
        a, v = struct.unpack_from("<B3xh", raw, 20)
        return "axis", {"name": text(sdl.GetGamepadStringForAxis(a)), "value": v}
    if kind in EV_TOUCH:
        pad, finger, x, y, p = struct.unpack_from("<iifff", raw, 20)
        xyp = {"x": round(x, 4), "y": round(y, 4), "p": round(p, 4)}
        return "touch", {"action": EV_TOUCH[kind], "pad": pad, "finger": finger, **xyp}
    if kind == EV_SENSOR:
        s, *data = struct.unpack_from("<ifff", raw, 20)
        if s not in SENSORS or last.get(s) == data:
            return None
        last[s] = data
        return "sensor", {"name": SENSORS[s], "data": [round(d, 4) for d in data]}
    if kind == EV_BATTERY:
        state, pct = struct.unpack_from("<ii", raw, 20)
        return "power", {"state": POWER.get(state, "error"), "battery": pct}
    if kind == EV_REMOVED:
        return "removed", {}
    return None


def describe(sdl, pad, events):
    """What SDL says about the open gamepad, as facts."""
    guid = sdl.GetJoystickGUID(sdl.GetGamepadJoystick(pad))
    buf = C.create_string_buffer(33)
    sdl.GUIDToString(guid, buf, 33)
    fact("name", text(sdl.GetGamepadName(pad)))
    fact("path", text(sdl.GetGamepadPath(pad)))
    fact("driver", BACKEND.get(chr(guid.data[14]), "other"))
    fact("guid", text(buf.value))
    fact("vid", f"{sdl.GetGamepadVendor(pad):04x}")
    fact("pid", f"{sdl.GetGamepadProduct(pad):04x}")
    fact("version", f"{sdl.GetGamepadProductVersion(pad):04x}")
    fact("serial", text(sdl.GetGamepadSerial(pad)))
    fact("type", text(sdl.GetGamepadStringForType(sdl.GetGamepadType(pad))))
    fact("real_type", text(sdl.GetGamepadStringForType(sdl.GetRealGamepadType(pad))))
    fact("connection", CONNECTION.get(sdl.GetGamepadConnectionState(pad), "invalid"))
    power(sdl, pad, "")
    props = sdl.GetGamepadProperties(pad)
    for cap in ("rumble", "trigger_rumble", "rgb_led", "mono_led", "player_led"):
        fact(f"cap.{cap}", sdl.GetBooleanProperty(props, f"SDL.joystick.cap.{cap}".encode(), False))
    has = [b for b in range(BUTTONS) if sdl.GamepadHasButton(pad, b)]
    fact("buttons", [text(sdl.GetGamepadStringForButton(b)) for b in has])
    axes = {
        a: text(sdl.GetGamepadStringForAxis(a)) for a in range(AXES) if sdl.GamepadHasAxis(pad, a)
    }
    fact("axes", list(axes.values()))
    pads = sdl.GetNumGamepadTouchpads(pad)
    fact("touchpads", pads)
    for t in range(pads):
        fact(f"touchpad.{t}.fingers", sdl.GetNumGamepadTouchpadFingers(pad, t))
    for s, name in SENSORS.items():
        there = sdl.GamepadHasSensor(pad, s)
        fact(f"sensor.{name}", there)
        fact(
            f"sensor.{name}.rate",
            round(sdl.GetGamepadSensorDataRate(pad, s), 1) if there else 0.0,
        )
        if there and events:
            sdl.SetGamepadSensorEnabled(pad, s, True)
    for a, name in axes.items():
        fact(f"state.{name}", sdl.GetGamepadAxis(pad, a))
    m = sdl.GetGamepadMapping(pad)
    fact("mapping", text(C.cast(m, C.c_char_p).value) if m else "")
    sdl.free(m)


def power(sdl, pad, prefix):
    pct = C.c_int(-1)
    state = sdl.GetGamepadPowerInfo(pad, C.byref(pct))
    fact(f"{prefix}power", POWER.get(state, "error"))
    fact(f"{prefix}battery", pct.value)


def main():
    ap = argparse.ArgumentParser(description="SDL3's view of a gamepad, as sdl3probe --json")
    ap.add_argument("--json", action="store_true", help="the only output there is; accepted as is")
    ap.add_argument("--wait", type=float, default=5)
    ap.add_argument("--events", type=float, default=0)
    ap.add_argument("--rumble", type=int, nargs=3, metavar=("LO", "HI", "MS"))
    ap.add_argument("--led", type=int, nargs=3, metavar=("R", "G", "B"))
    ap.add_argument("--player", type=int, default=-1)
    ap.add_argument("--no-hidapi", action="store_true")
    a = ap.parse_args()

    stop = threading.Event()
    for s in (signal.SIGINT, signal.SIGTERM):
        signal.signal(s, lambda *_: stop.set())
    if os.environ.get("HIL_SDL3_STDIN_STOP") == "1":

        def at_eof():
            while os.read(0, 64):
                pass
            stop.set()

        threading.Thread(target=at_eof, daemon=True).start()

    path = find_lib()
    if path is None:
        fact("error", "no SDL3 library ($HIL_SDL3_LIB, or ~/sdl3/current)")
        return 1
    try:
        sdl = load(path)
    except (OSError, AttributeError) as e:
        fact("error", f"{path}: {e}")
        return 1
    hid = b"0" if a.no_hidapi else b"1"
    sdl.SetMainReady()
    sdl.SetHint(b"SDL_JOYSTICK_HIDAPI", hid)
    sdl.SetHint(b"SDL_JOYSTICK_HIDAPI_SINPUT", hid)
    if not sdl.Init(INIT):
        fact("error", text(sdl.GetError()))
        return 1
    v = sdl.GetVersion()
    fact("sdl_version", f"{v // 1000000}.{v // 1000 % 1000}.{v % 1000}")
    fact("sdl_revision", text(sdl.GetRevision()))
    fact("hidapi", int(not a.no_hidapi))

    ev = C.create_string_buffer(128)
    pad = ours = None
    end = time.monotonic() + a.wait
    while not pad and time.monotonic() < end and not stop.is_set():
        while sdl.PollEvent(ev):
            kind, which = struct.unpack_from("<I", ev)[0], struct.unpack_from("<I", ev, 16)[0]
            if kind == EV_ADDED and not pad:
                pad, ours = sdl.OpenGamepad(which), which
        time.sleep(0.02)
    n = C.c_int(0)
    ids = sdl.GetJoysticks(C.byref(n))
    fact("joysticks", n.value)
    for i in range(n.value):
        j = ids[i]
        what = {
            "index": i,
            "name": text(sdl.GetJoystickNameForID(j)),
            "vid": f"{sdl.GetJoystickVendorForID(j):04x}",
            "pid": f"{sdl.GetJoystickProductForID(j):04x}",
            "gamepad": int(sdl.IsGamepad(j)),
            "type": text(sdl.GetGamepadStringForType(sdl.GetGamepadTypeForID(j))),
            "path": text(sdl.GetJoystickPathForID(j)),
        }
        fact("joystick", what)
    sdl.free(ids)
    if not pad:
        fact("error", f"no gamepad within {a.wait:.1f}s")
        sdl.Quit()
        return 1

    # Let the first input reports land, so the state below is the device's, not SDL's zeroed defaults.
    settle = time.monotonic() + 0.5
    while time.monotonic() < settle:
        sdl.PumpEvents()
        time.sleep(0.01)
    describe(sdl, pad, a.events > 0)
    if a.rumble:
        fact("rumble", sdl.RumbleGamepad(pad, *a.rumble))
    if a.led:
        fact("led", sdl.SetGamepadLED(pad, *a.led))
    if a.player >= 0:
        fact("player", sdl.SetGamepadPlayerIndex(pad, a.player))
    if a.rumble or a.led or a.player >= 0 or a.events > 0:
        fact("listening", 1)
        end = time.monotonic() + (a.events or (a.rumble[2] / 1000 if a.rumble else 0) + 0.2)
        last = {}
        while time.monotonic() < end and not stop.is_set():
            while sdl.PollEvent(ev):
                kind, _, ts = struct.unpack_from("<IIQ", ev)
                if kind == EV_QUIT:
                    stop.set()
                if struct.unpack_from("<I", ev, 16)[0] != ours:
                    continue  # another gamepad's
                said = event_fields(sdl, kind, ev, last)
                if said:
                    # Both clocks now, not once at the start, so their drift can't build up over a long run.
                    mono = time.monotonic_ns() - max(0, sdl.GetTicksNS() - ts)
                    out({"ev": said[0], "t": ts // 1000000, "mono_ns": mono, **said[1]})
                if kind == EV_REMOVED:
                    stop.set()
            time.sleep(0.002)
    power(sdl, pad, "final.")
    sdl.CloseGamepad(pad)
    sdl.Quit()
    return 0


if __name__ == "__main__":
    sys.exit(main())
