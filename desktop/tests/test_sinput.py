"""SInput as an SDL3 game sees it: LeeNX/sdl3-sinput-probe's `sdl3probe --json`, through SDL's own SInput driver
(HIDAPI over IOKit on macOS), on the `sinput` profile. The same steps, outputs and known gaps as the rig's
`tester/sdl3_compare.py` (`host/hil/sdl3probe.py`), so the Mac's column reads like the rig's `hidapi@` ones:

- what SDL says about the device: the HIDAPI driver owns it, accelerometer + gyro, a touchpad, triggers at rest
- every serial stimulus (buttons, a special, the hat, sticks, a trigger, IMU, touchpad) arrives as its SDL event
- SDL's outputs (rumble, RGB LED, player LED) arrive at the board (`RUMBLE?`, `RGB?`, `PLED?`)
- the battery level SDL reports

`-m sinput`. Needs the board flashed with `sinput` and bonded to this host after the flash (the Mac keeps the old HID
descriptor until its Bluetooth is power-cycled: docs/desktop/unattended.md "Re-flashing a board on the Mac"), and a probe:
`../tester/bootstrap-sdl3.sh` installs sdl3-sinput-probe's pinned release build to ~/sdl3/current, found with no
option; or `--sdl3-probe=<sdl3probe>` / $HIL_SDL3_PROBE for a probe downloaded from a release. On Windows, with neither,
`sdl3pyprobe.py` runs on ~/sdl3/current's SDL3.dll (docs/desktop/setup-windows.md). On macOS it must be
v0.3.0 or later: older probes timestamp with CLOCK_MONOTONIC, which counts time asleep there, and the session
fixture fails on that clock.
A gap KNOWN to the rig is an xfail with its reason, not a failure.

Each probe start is recorded in observations.json as `sdl3.open.<what>`: how long SDL took to open the gamepad, or,
when it opened none, what the probe printed, the board's link and what this process's hidapi sees of the board's HID
device. A probe that times out while that device is there gets one more try; with no device, the skip says so (the
Mac has the link but no HID device: re-pair). $HIL_SDL3_WAIT sets the probe's --wait (default 10 s).
"""

import os
import time

import hidgamepad
import hostos
import pytest
import sdl3pyprobe
from observe import OBS

from hil import sdl3probe as sp
from hil.serialdev import REPLY_PREFIXES, ConnectionTimeoutError, SerialError

pytestmark = pytest.mark.sinput

LABEL = (
    "hidapi@desktop"  # matches KNOWN's "*" and "hidapi@*" entries, as the rig's hidapi columns do
)
OUT_PREFIXES = REPLY_PREFIXES + ("RUMBLE", "RGB", "PLED")
CLOCK_SLACK_NS = (
    2_000_000_000  # the probe's event times and time.monotonic_ns() share a clock, within this
)


# The probe's --wait: how long it looks for a gamepad.
WAIT_S = float(os.environ.get("HIL_SDL3_WAIT") or 10)


def _link(dut):
    try:
        return "connected" if dut.connected() else "not connected"
    except SerialError as e:
        return f"unknown ({e})"


def _hid_view(dut):
    """What the OS and this process's hidapi have of the board. The board's own HID devices are told by its address
    (`ADDR?`): `macos_devices` counts those the OS made for it (hostos.hid_entries: ioreg on macOS; the key keeps its
    old name, as shipped observations have it), `mine` those hidapi lists (hostos.hid_paths). Both are None without an
    address, when the lookup fails (ioreg on macOS), or on a host with no lookup by address yet (Windows, Linux): no
    device is taken for the board's by its name. `devices` is everything hidapi lists for the VID/PID the profile presents (CONFIG?). The
    probe runs as this process's child, so it sees the same devices (and the same Input Monitoring grant)."""
    addr = hidgamepad.board_addr(dut)
    entries = hostos.hid_entries(addr) if addr else None
    paths = hostos.hid_paths(addr) if entries is not None else None
    view = {"addr": addr, "macos_devices": None if entries is None else len(entries), "mine": None}
    try:
        import hid
    except ImportError:
        return {**view, "hidapi": "not installed"}
    try:
        cfg = dut.config()
        vid, pid = int(cfg["vid"], 16), int(cfg["pid"], 16)
    except (SerialError, KeyError, ValueError) as e:
        return {**view, "error": f"CONFIG?: {e}"}
    devs, mine = [], 0
    for e in hid.enumerate(vid, pid):
        path = e.get("path")
        mine += paths is not None and path in paths
        devs.append(
            {
                "product": e.get("product_string"),
                "usage": f"{e.get('usage_page', 0):#x}/{e.get('usage', 0):#x}",
                "path": path.decode(errors="replace") if isinstance(path, bytes) else path,
            }
        )
    if paths is not None:
        view["mine"] = mine
    return {**view, "vid_pid": f"{cfg['vid']}:{cfg['pid']}", "devices": devs}


def _why(d):
    """One line from a failed start's diagnosis, for the skip reason."""
    said = d["error"] or "; ".join(d["output"][-3:]) or "nothing"
    if d["killed"]:
        said += f" (still running after {d['ran_s']} s: killed)"
    elif d["exit"]:
        said += f" (exit {d['exit']})"
    hidv = d["hid"]
    if "devices" in hidv:
        names = sorted({x["product"] or "?" for x in hidv["devices"]})
        seen = f"hidapi sees {len(hidv['devices'])} device(s) for {hidv['vid_pid']}" + (
            f" ({', '.join(names)})" if names else ""
        )
    else:
        seen = f"hidapi: {hidv.get('hidapi') or hidv.get('error')}"
    if hidv["addr"] is None:
        seen += "; the board gave no address (ADDR?), so which is its HID device isn't told"
    elif hidv["macos_devices"] is None:
        why = (
            "ioreg failed"
            if hostos.NAME == "macos"
            else f"{hostos.NAME} has no HID lookup by address yet"
        )
        seen += f"; {why}, so which is its HID device isn't told"
    else:
        seen += f"; {hostos.MACHINE} has {hidv['macos_devices']} for {hidv['addr']}, hidapi lists {hidv['mine']}"
    hint = ""
    if d["link"] == "connected" and hidv["macos_devices"] == 0:
        hint = (
            " -- the Mac has the BLE link but no HID device for it: re-pair "
            "(pair-assist.py --reconnect, or --clear-bonds --forget --auto)"
        )
    elif hidv["mine"]:
        hint = " -- the HID device is there but SDL opened nothing: Input Monitoring for this Python? SDL hints?"
    return f"{said}; after {d['ran_s']} s; link {d['link']}; {seen}{hint}"


def _path_is(dut, path):
    """Whether the gamepad SDL opened at `path` is the board, by the Bluetooth address Windows puts in a HID device's
    path. Its name there is the board's model number (HIL-MODEL), the same for every board."""
    addr = hidgamepad.board_addr(dut)
    return bool(addr) and addr.replace("-", "") in (path or "").lower()


def open_probe(exe, dut, what, retry=True, **kw):
    """A running probe with the gamepad open, or a skip that says what was seen. One more try when the board's HID
    device (by its address, _hid_view) is there after a timeout (SDL slow to open it, the device late after a
    reconnect); none without it, or when it can't be told, as a second wait would only see the same nothing, and none
    with retry=False (a caller timed from before the first try). Recorded as observations' sdl3.open.<what>."""
    tries = []
    for attempt in (1, 2) if retry else (1,):
        p = sp.Probe(exe, LABEL, hidapi=True, wait=WAIT_S, **kw)
        ready = p.wait_ready(timeout=WAIT_S + 10)
        # The SDL3 this run tested SInput with, for the host line: the probe says its SDL as it starts, gamepad or not.
        OBS.lib("sdl3", p.facts.get("sdl_version"))
        OBS.lib("sdl3probe", sp.probe_release(exe))
        if ready:
            f = p.facts
            OBS.add(
                f"sdl3.open.{what}",
                {
                    "ok": True,
                    "attempts": attempt,
                    "ready_s": p.ready_s,
                    "sdl_version": f.get("sdl_version"),
                    "driver": f.get("driver"),
                    "name": f.get("name"),
                    "failed": tries,
                },
            )
            return p
        # A probe that gave up exits right after its error line: let it, for its exit code.
        p.done.wait(2)
        killed = p.proc.poll() is None
        p.stop()
        d = p.diagnose()
        d.update(killed=killed, attempt=attempt, link=_link(dut), hid=_hid_view(dut))
        tries.append(d)
        print(f"\n[sdl3] {what}: try {attempt} opened no gamepad: {_why(d)}")
        if not d["hid"].get("mine"):
            break
    OBS.add(f"sdl3.open.{what}", {"ok": False, "attempts": len(tries), "failed": tries})
    n = len(tries)
    pytest.skip(
        f"SDL3 opened no gamepad ({what}, {n} {'try' if n == 1 else 'tries'}): {_why(tries[-1])}"
    )


def cmd(dut, c):
    return dut.command(c, prefixes=OUT_PREFIXES)


def judge(check, ok, detail, lib=None):
    """Pass, xfail with the rig's KNOWN reason, or fail. lib: the board's library commit, so that a gap its library
    has the fix for fails."""
    if ok:
        return
    why = sp.known(LABEL, check, detail, lib)
    if why:
        pytest.xfail(f"known: {why} ({detail})")
    pytest.fail(f"{check}: {detail}")


@pytest.fixture(scope="session")
def sdl3_exe(pytestconfig, profile):
    if profile != "sinput":
        pytest.skip(f"profile {profile!r} is not SInput (flash `sinput`, --profile sinput)")
    given = pytestconfig.getoption("sdl3_probe")
    exe = sp.find_probe(given)
    if given and exe is None:
        pytest.fail(f"--sdl3-probe / $HIL_SDL3_PROBE names {given!r}, which isn't an executable")
    if exe is None and hostos.NAME == "windows" and sdl3pyprobe.find_lib():
        exe = sdl3pyprobe.__file__
    if exe is None:
        if hostos.NAME == "windows":
            pytest.skip("no SDL3.dll in ~/sdl3/current (docs/desktop/setup-windows.md)")
        pytest.skip("no sdl3probe: run ../tester/bootstrap-sdl3.sh, or --sdl3-probe=<sdl3probe>")
    return exe


@pytest.fixture(scope="session")
def sdl3pad(sdl3_exe, dut, device_name):
    """One probe for the input checks, open for the session. The battery is set first: SDL only learns it from an
    input report, and reads it back when the probe stops (final.battery)."""
    try:
        dut.wait_connected(
            timeout=25.0
        )  # opening the port restarts some boards: the link comes back
    except ConnectionTimeoutError:
        pytest.skip("board not bonded/connected -- run  python pair-assist.py --port <port>  first")
    dut.reset()
    dut.battery(77)
    time.sleep(0.3)
    p = open_probe(sdl3_exe, dut, "inputs")
    # Stopped whatever happens from here on (a skip, a failed check, a serial error): a probe left running holds the
    # gamepad for the rest of the session. stop() on a stopped probe does nothing.
    try:
        name = p.facts.get("name") or ""
        if device_name not in name and not _path_is(dut, p.facts.get("path")):
            pytest.skip(
                f"SDL3's gamepad is {name!r}, not {device_name!r}: another SInput gamepad is connected"
            )
        # The time base: a press must show up between the two readings of this process's clock.
        t0 = time.monotonic_ns()
        dut.press(1)
        try:
            hit = sp.wait_for(
                [p], lambda e: e["ev"] == "button" and e["name"] == "a", 0, timeout=2.0
            )[LABEL]
        finally:
            dut.release(1)
        # Searched from time 0, so a probe on another clock still finds the press, and fails below on its time.
        if hit is None:
            pytest.fail(
                "PRESS 1 reached no SDL event within 2 s: no input arrives from the board "
                "(link down, or the Mac holding an old HID descriptor: pair-assist.py --reconnect)"
            )
        if not (t0 - CLOCK_SLACK_NS <= hit["mono_ns"] <= time.monotonic_ns() + CLOCK_SLACK_NS):
            pytest.fail(
                f"sdl3probe's event clock is {(hit['mono_ns'] - t0) / 1e9:+.0f} s off Python's: use "
                "sdl3-sinput-probe v0.3.0 or later on macOS (../tester/bootstrap-sdl3.sh installs it)"
            )
        time.sleep(0.3)
        f = p.facts
        print(
            f"\n[sdl3] SDL {f.get('sdl_version')}, driver {f.get('driver')}, {name}, "
            f"open in {p.ready_s} s"
        )
        yield p
    finally:
        p.stop()


def test_sdl_uses_its_sinput_driver(sdl3pad):
    f = sdl3pad.facts
    judge("fact:driver", f.get("driver") == "hidapi", f"{f.get('driver')} via {f.get('path')}")


def test_sdl_sees_sensors(sdl3pad):
    f = sdl3pad.facts
    judge(
        "fact:sensors",
        f.get("sensor.accel") == 1 and f.get("sensor.gyro") == 1,
        f"accel={f.get('sensor.accel')} gyro={f.get('sensor.gyro')}",
    )


def test_sdl_sees_touchpad(sdl3pad):
    f = sdl3pad.facts
    judge("fact:touchpad", (f.get("touchpads") or 0) >= 1, f"touchpads={f.get('touchpads')}")


def test_sdl_output_caps(sdl3pad):
    f = sdl3pad.facts
    caps = {k: f.get(f"cap.{k}") for k in ("rumble", "rgb_led", "player_led")}
    assert all(v == 1 for v in caps.values()), caps


def test_triggers_at_rest(sdl3pad):
    f = sdl3pad.facts
    rest = {k: f.get(f"state.{k}") for k in ("lefttrigger", "righttrigger")}
    judge("fact:trigger_rest", all(v == 0 for v in rest.values()), f"{rest}")


@pytest.mark.parametrize("step", sp.STEPS, ids=[c for c, _ in sp.STEPS])
def test_step(sdl3pad, dut, step):
    c, expect = step
    before = None
    if expect[0] == "axis":
        hist = [
            e["value"]
            for e in sdl3pad.events_between(0, 2**63)
            if e["ev"] == "axis" and e["name"] == expect[1]
        ]
        before = hist[-1] if hist else sdl3pad.facts.get(f"state.{expect[1]}")
    t0 = time.monotonic_ns()
    cmd(dut, c)
    time.sleep(0.45)
    evs = sdl3pad.events_between(t0, time.monotonic_ns())
    ok = sp.evaluate(expect, sp.observe(evs, expect), before)
    judge(
        f"step:{c}",
        ok,
        f"want {expect[1] or expect[0]} {expect[2]}; saw {sp.summarize_events(evs)}",
    )


# POWERSTATE <info> <discharging> <charging> <level> -> what SDL reports. "charged" is forced to 100 by SDL,
# "no_battery" to 0. The 5th row puts the state back to unknown, where a set battery level still reads on_battery.
# The session starts at BATTERY 77 with the state unknown (on_battery 77), so each of the first five rows is a change.
# The edge rows after them may leave SDL's state as it was (critical has no SInput field): _await_power allows that.
POWER_STEPS = [
    ((3, 2, 3, 2), "charging", 77),
    ((3, 3, 2, 2), "on_battery", 77),
    ((3, 2, 2, 2), "charged", 100),
    ((2, 0, 0, 0), "no_battery", 0),
    ((0, 0, 0, 0), "on_battery", 77),
    ((3, 3, 3, 2), "charging", 77),  # discharging and charging both set: charging wins
    ((1, 0, 0, 0), "no_battery", 0),  # battery "not supported"
    (
        (3, 2, 1, 2),
        "on_battery",
        77,
    ),  # not discharging, "not chargeable": no charged state, so on battery
    ((3, 3, 2, 3), "on_battery", 77),  # critically low: SInput has no field for it, so no change
]
POWER_IDS = ["charging", "on_battery", "charged", "no_battery", "unknown"]
POWER_IDS += ["charging_wins", "not_supported", "not_chargeable", "critical"]


def _sdl_power(probe):
    """SDL's power state and level as of its last power event (or at open), as (state, battery)."""
    evs = [e for e in probe.events_between(0, 2**63) if e["ev"] == "power"]
    if evs:
        return evs[-1]["state"], evs[-1]["battery"]
    return probe.facts.get("power"), probe.facts.get("battery")


def _await_power(probe, t0, before, want, timeout=2.0, settle=0.6):
    """SDL's power state after a change sent at t0, polled until it is `want` or `timeout` runs out. The probe
    appends events on its own thread, so one fixed-time snapshot can miss a late one. SDL sends no event when the
    state doesn't change: when `want` is `before`, wait `settle` and take what is there, so a wrong event still
    shows. Returns (state, number of power events since t0)."""
    deadline = time.monotonic() + (settle if want == before else timeout)
    while True:
        evs = [e for e in probe.events_between(t0, time.monotonic_ns()) if e["ev"] == "power"]
        got = (evs[-1]["state"], evs[-1]["battery"]) if evs else before
        if (got == want and want != before) or time.monotonic() >= deadline:
            return got, len(evs)
        time.sleep(0.05)


@pytest.mark.parametrize(
    "state, power, battery",
    POWER_STEPS,
    ids=POWER_IDS,
)
def test_power_state_reaches_sdl(sdl3pad, dut, state, power, battery):
    """A power-state change reaches SDL on its own, with no button press to carry it. SDL sends a power event
    only on a change, so a row that leaves SDL's state as it was passes on that state."""
    if dut.heartbeat() is None:
        pytest.xfail("library predates the SInput power-status fix (HEARTBEAT? -> ERR unsupported)")
    before = _sdl_power(sdl3pad)
    t0 = time.monotonic_ns()
    dut.power_state(*state)
    got, n = _await_power(sdl3pad, t0, before, (power, battery))
    assert got == (power, battery), (
        f"POWERSTATE {state}: SDL at {got} ({n} power events), want {(power, battery)}"
    )


@pytest.mark.parametrize("level", [0, 1, 100, 77])
def test_battery_level_reaches_sdl(sdl3pad, dut, level):
    """BATTERY alone, with the power state unknown, reaches SDL as on_battery at that level."""
    if dut.heartbeat() is None:
        pytest.xfail("library predates the SInput power-status fix (HEARTBEAT? -> ERR unsupported)")
    dut.power_state(0, 0, 0, 0)
    before = _sdl_power(sdl3pad)
    t0 = time.monotonic_ns()
    dut.battery(level)
    got, _ = _await_power(sdl3pad, t0, before, ("on_battery", level))
    assert got == ("on_battery", level), (
        f"BATTERY {level}: SDL at {got}, want ('on_battery', {level})"
    )


@pytest.fixture(scope="session")
def sdl3_outputs(sdl3_exe, sdl3pad, dut):
    """A second probe sends rumble 51200/10240 (2 s), RGB 10/20/30 and player 2; the board's replies are read while
    the rumble still runs (when it ends, SDL sends a stop). The session probe is stopped first: one process at a time
    holds the device. Its final.* facts (the battery) are read then."""
    sdl3pad.stop()
    for q in ("RUMBLE?", "RGB?", "PLED?"):  # the ? queries clear the received flags
        cmd(dut, q)
    # The probe stopped and the board's outputs reset whatever happens (a skip, a serial timeout on a query).
    op = None
    try:
        op = open_probe(
            sdl3_exe,
            dut,
            "outputs",
            events=2,
            extra="--rumble 51200 10240 2000 --led 10 20 30 --player 2".split(),
        )
        time.sleep(0.5)
        got = {q: cmd(dut, q) for q in ("RUMBLE?", "RGB?", "PLED?")}
    finally:
        if op is not None:
            op.stop()
        dut.reset()
    return got, op.facts


def test_battery_reaches_sdl(sdl3_outputs, sdl3pad):
    f = sdl3pad.facts
    judge(
        "fact:battery",
        f.get("final.battery") == 77,
        f"power={f.get('final.power')} battery={f.get('final.battery')}",
    )


def test_rumble_reaches_board(sdl3_outputs):
    got, f = sdl3_outputs
    r = got["RUMBLE?"] or ""
    judge("out:rumble", "recv=1 left=200 right=40" in r, f"sdl={f.get('rumble')} board={r!r}")


def test_rgb_led_reaches_board(sdl3_outputs):
    got, f = sdl3_outputs
    r = got["RGB?"] or ""
    judge("out:led", "recv=1 r=10 g=20 b=30" in r, f"sdl={f.get('led')} board={r!r}")


def test_player_led_reaches_board(sdl3_outputs):
    # SDL's player index is 0-based, SInput's player LED 1-based: --player 2 arrives as LED 3.
    got, f = sdl3_outputs
    r = (got["PLED?"] or "").strip()
    judge("out:player", r == "PLED recv=1 3", f"sdl={f.get('player')} board={r!r}")


AT_OPEN_HEARTBEAT_MS = 4000


@pytest.fixture(scope="session")
def battery_at_open(sdl3_exe, sdl3_outputs, dut):
    """A fresh probe, opened with the battery already set (BATTERY 55, its report sent before the open) and
    HEARTBEAT 4000, left idle. Returns (state at open, state 1 s after the open or None when that reading would come
    too close to the heartbeat to tell the two apart, state once the heartbeat has fired). Times count from the
    BATTERY report, which is when the heartbeat's idle time starts. Runs after the outputs probe (one process at a
    time); RESET puts the heartbeat back whatever happens."""
    if dut.heartbeat() is None:
        pytest.xfail("library predates the SInput heartbeat (HEARTBEAT? -> ERR unsupported)")
    hb_ns = AT_OPEN_HEARTBEAT_MS * 1_000_000
    try:
        dut.heartbeat(AT_OPEN_HEARTBEAT_MS)
        dut.power_state(0, 0, 0, 0)
        dut.battery(55)
        t_set = time.monotonic_ns()
        time.sleep(0.3)
        # No retry: the checks are timed from the BATTERY report, and a second try would open past the heartbeat.
        p = open_probe(sdl3_exe, dut, "battery_at_open", retry=False)
        try:
            t_open = time.monotonic_ns()
            at_open = (p.facts.get("power"), p.facts.get("battery"))
            soon = None
            if (
                t_open + 1_000_000_000 < t_set + hb_ns - 500_000_000
            ):  # 1 s in, still 0.5 s before the heartbeat
                time.sleep(1.0)
                soon = _sdl_power(p)
            time.sleep(max(0.0, (t_set + hb_ns + 1_500_000_000 - time.monotonic_ns()) / 1e9))
            after_hb = _sdl_power(p)
        finally:
            p.stop()
    finally:
        dut.reset()
    return at_open, soon, after_hb


def test_battery_known_soon_after_open(battery_at_open, dut):
    """The battery was set before SDL opened the gamepad; SDL only learns it from an input report read after the
    open, which the library sends on a host's FEATURES request (report on open) or else with the next input or
    heartbeat."""
    at_open, soon, _ = battery_at_open
    if soon is None:
        pytest.skip(
            f"SDL took too long to open the gamepad to tell this from the heartbeat (at open {at_open})"
        )
    ok = soon == ("on_battery", 55)
    lib = None if ok else dut.config().get("libsha")
    judge("fact:battery_at_open", ok, f"at open {at_open}, 1 s in {soon}", lib)


def test_heartbeat_brings_battery_after_open(battery_at_open):
    """Idle after the open, the battery reaches SDL by the heartbeat at the latest (4 s here, 60 s by default)."""
    _, _, after_hb = battery_at_open
    assert after_hb == ("on_battery", 55), (
        f"idle past HEARTBEAT {AT_OPEN_HEARTBEAT_MS}: SDL at {after_hb}"
    )
