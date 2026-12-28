"""Fixtures for the desktop (macOS / Windows) HIL subset.

`dut` (serial command channel) is the portable slice of the Linux rig -- it
needs no BLE bond and no host HID stack, and reuses the rig's
`hil.serialdev.SerialDev` / `hil.hidraw` verbatim (../host is on the path).

`hidgamepad` (raw HID input reports, hidapi) needs the board **bonded to this
host** -- run `pair-assist.py` once first. It reads the reports the firmware
sends over BLE; the `hid`-marked tests decode them against the report layout.

    dut         a ready SerialDev, firmware profile confirmed
    hidgamepad  the DUT's HID device, opened raw (skips if not bonded / no access)

Point it at a board with --port (or $HIL_PORT); flash first with --bundle.
"""

import json
import os
import pathlib
import subprocess
import sys

import pytest

REPO = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "host"))
from hidgamepad import (  # noqa: E402  -- desktop/, on pythonpath
    board_addr,
    drain,
    open_dut,
    read_after,
    usb_ids,
)
from observe import OBS  # noqa: E402  -- desktop/, on pythonpath

from hil import features  # noqa: E402
from hil.serialdev import ConnectionTimeoutError, SerialDev, SerialError  # noqa: E402

GOLDEN_DIR = REPO / "firmware" / "golden"
FLASH_PY = REPO / "tester" / "flash.py"


def pytest_configure(config):
    features.register(config)


def pytest_collection_modifyitems(config, items):
    features.select(config, items)


def pytest_addoption(parser):
    features.add_option(parser)
    parser.addoption("--port", default=os.environ.get("HIL_PORT"), help="hil_runner serial port")
    parser.addoption(
        "--flash-port",
        default=os.environ.get("HIL_FLASH_PORT"),
        help="port esptool flashes on, if different from --port",
    )
    parser.addoption(
        "--profile",
        default=os.environ.get("HIL_PROFILE", "default"),
        help="expected firmware profile (default: default)",
    )
    parser.addoption(
        "--bundle",
        default=os.environ.get("HIL_BUNDLE"),
        help="flash this bundle dir with esptool before the run",
    )
    parser.addoption(
        "--no-flash",
        action="store_true",
        help="use whatever firmware is already on the board (ignore --bundle)",
    )
    parser.addoption(
        "--latency-n",
        type=int,
        default=int(os.environ.get("HIL_LATENCY_N", 100)),
        help="press/release transitions to time (-m latency; default 100)",
    )
    parser.addoption(
        "--unity-probe",
        default=os.environ.get("HIL_UNITY_PROBE"),
        help="-m unity: the Unity Input System probe player (UnityProbe.app / .exe), from leenx-foss/unity-inputsystem-probe",
    )
    parser.addoption(
        "--sdl3-probe",
        default=os.environ.get("HIL_SDL3_PROBE"),
        help="-m sinput: the sdl3probe binary (LeeNX/sdl3-sinput-probe) built for this OS",
    )
    parser.addoption(
        "--observations",
        default=os.environ.get("HIL_OBSERVATIONS"),
        help="write what this run saw (host, board, per-test observations and outcomes) as JSON here (observe.py)",
    )
    parser.addoption(
        "--latency-json",
        action="store_true",
        help="-m latency: also write the record to desktop/results/latency-*.json",
    )


def pytest_runtest_logreport(report):
    # One outcome per test: a failure or skip in setup, else the call's result; a failed teardown turns a pass into
    # its failure (an earlier failure or skip stands).
    if report.when == "teardown":
        if (
            not report.failed
            or OBS.outcomes.get(report.nodeid, {}).get("outcome", "passed") != "passed"
        ):
            return
    elif not (report.when == "call" or (report.when == "setup" and not report.passed)):
        return
    reason = ""
    if report.skipped and isinstance(report.longrepr, tuple):
        reason = report.longrepr[2].removeprefix("Skipped: ")
    elif report.failed:
        reason = str(report.longrepr).strip().splitlines()[-1][:300] if report.longrepr else ""
    OBS.outcome(report.nodeid, report.outcome, reason)


def pytest_sessionfinish(session):
    path = session.config.getoption("--observations")
    if path:
        OBS.write(path)


@pytest.fixture
def observe():
    """`observe(key, value)`: record what this host showed, for the observations file (observe.py)."""
    return OBS.add


@pytest.fixture(scope="session")
def profile(pytestconfig):
    return pytestconfig.getoption("profile")


@pytest.fixture(scope="session")
def port(pytestconfig):
    p = pytestconfig.getoption("port")
    if not p:
        pytest.exit(
            "no serial port -- pass --port (macOS: /dev/cu.usbserial-*, Windows: COM5) or set $HIL_PORT"
        )
    return p


@pytest.fixture(scope="session")
def flashed(pytestconfig, port, profile):
    """Flash --bundle with esptool (reusing tester/flash.py) unless --no-flash.

    esptool output is streamed live (capture is suspended for it) -- a flash is
    a ~10s hardware operation and silence looks like a hang.
    """
    bundle = pytestconfig.getoption("bundle")
    if pytestconfig.getoption("no_flash"):
        print("\n[flash] --no-flash: using the firmware already on the board")
        return None
    if not bundle:
        print(
            "\n[flash] no --bundle: using the firmware already on the board "
            "(pass --bundle=<dir> to flash one)"
        )
        return None

    bundle = pathlib.Path(bundle).expanduser()
    manifest = json.loads((bundle / "manifest.json").read_text())
    if manifest["profile"] != profile:
        pytest.exit(f"bundle profile {manifest['profile']!r} != expected {profile!r}")
    flash_port = pytestconfig.getoption("flash_port") or port

    cmd = [sys.executable, str(FLASH_PY), str(bundle), "--port", flash_port]
    capmgr = pytestconfig.pluginmanager.getplugin("capturemanager")
    print(f"\n[flash] {bundle.name} -> {flash_port}")
    with capmgr.global_and_fixture_disabled():
        r = subprocess.run(cmd)
    if r.returncode != 0:
        pytest.exit(f"flashing {bundle} failed (exit {r.returncode}) -- see esptool output above")
    print(
        f"[flash] ok: {manifest['board']}/{manifest['profile']} {manifest.get('lib_describe', '')}"
    )
    return manifest


@pytest.fixture(scope="session")
def dut(port, profile, flashed):
    d = SerialDev(port)
    d.wait_ready()
    print(f"\n[dut] {d.firmware_id()}")
    cfg = d.config()
    got = cfg.get("profile")
    OBS.board.update(firmware=d.firmware_id(), name=d.device_name(), config=cfg)
    if got != profile:
        d.close()
        pytest.exit(
            f"firmware profile {got!r} != expected {profile!r} -- "
            f"flash the right bundle (--bundle) or pass --profile {got}"
        )
    # A board that last ran on the rig only accepts the rig's host (host/hil/identity.py, `ALLOW`): open it to any
    # host, this computer included (its address isn't readable portably). Firmware without IDENT? is left alone.
    ident = d.ident()
    if ident and ident["allow"]:
        print(f"[dut] accepted hosts were {', '.join(ident['allow'])}: now any host")
        d.set_allow([])
    yield d
    # The GATT tests' BATTERY <n> pauses a -D HIL_BATTERY_SWEEP_MS build's sweep: resume it, so the host's battery
    # indicator moves again between runs. Only on firmware whose HELP lists SWEEP: older firmware would read
    # "BATTERY SWEEP" (and "BATTERY SWEEP?") as BATTERY 0. A build without the flag replies ERR disabled.
    try:
        if _has_sweep(d):
            OBS.add(
                "battery.sweep", d.command("BATTERY SWEEP", prefixes=("SWEEP", "ERR"), retries=0)
            )
    except (SerialError, OSError):
        pass
    finally:
        d.close()


def _has_sweep(d):
    """True if the firmware's HELP lists BATTERY SWEEP. HELP only prints, so asking changes nothing."""
    d.drain()
    d.send("HELP")
    found = False
    while True:
        try:
            line = d._readline(0.5)  # HELP is a burst of "# ..." lines, then silence
        except SerialError:
            return found
        found = found or ("BATTERY" in line and "SWEEP" in line)


@pytest.fixture(scope="module")
def hidgamepad(dut, device_name):
    """The DUT's HID device opened for raw input reports (hidapi).

    Skips unless the board is bonded to this host (`pair-assist.py`) and its
    reports actually reach us -- on macOS that can need Input Monitoring granted
    to this Python (System Settings > Privacy & Security > Input Monitoring).

    Closed after each test file, not at the end of the session: while hidapi has the device open on macOS, SDL3's
    SInput driver can't open it, and every `-m sinput` test would skip.
    """
    hid = pytest.importorskip("hid", reason="pip install hidapi")

    if not _relinked(dut):
        OBS.add("hid.open", "no link")
        pytest.skip("board not bonded/connected -- run  python pair-assist.py --port <port>  first")

    try:
        h = open_dut(hid, *usb_ids(dut.config()), device_name)
    except OSError as e:
        OBS.add("hid.open", f"failed: {e}")
        pytest.skip(f"can't open the DUT HID device ({e}) -- bonded? Input Monitoring granted?")
    h.set_nonblocking(True)

    # Prove reports flow: a stray press must produce at least one report.
    dut.reset()
    drain(h)
    dut.press(1)
    got = read_after(h)
    dut.release(1)
    drain(h)
    OBS.add("hid.open", "ok")
    OBS.add("hid.product", h.get_product_string())
    OBS.add("hid.reports_flow", bool(got))
    if not got:
        h.close()
        pytest.skip(
            "opened the HID device but no input reports arrived -- on macOS grant "
            "Input Monitoring to this Python and re-run"
        )

    yield h
    h.close()


@pytest.fixture(scope="session")
def device_name(dut):
    """`NAME?` -- the DUT's advertised BLE name, what `gatt.py` scans for."""
    return dut.device_name()


@pytest.fixture(scope="session")
def gatt():
    """The desktop gatt module (bleak), with bleak confirmed importable (skip
    otherwise). Mirrors the rig's `gatt` fixture (../conftest.py), which wraps
    hil.gatt (BlueZ/D-Bus) instead."""
    pytest.importorskip("bleak", reason="pip install bleak")
    import gatt as _gatt  # desktop/, on pythonpath

    return _gatt


def _relinked(dut, timeout=25.0):
    """True once the board reports its BLE link, waiting up to `timeout`: opening the serial port reset the ESP32,
    and the host brings a bonded link back in its own time (within SerialDev's 2 s boot wait on a Mac; Windows can
    take longer, so a fixture that looked once skipped every test of the first file to need the link)."""
    try:
        dut.wait_connected(timeout=timeout)
        return True
    except ConnectionTimeoutError:
        return False


@pytest.fixture(scope="session")
def device_info(gatt, dut, device_name):
    """DIS strings + PnP + battery + power-state, read over GATT (not HID).

    Skips unless the board is bonded to this host (`pair-assist.py`) -- bleak
    needs to see it advertising/connectable like any other GATT client.
    """
    try:
        dut.wait_connected(
            timeout=25.0
        )  # opening the serial port reset the ESP32; wait for the BLE relink
    except ConnectionTimeoutError:
        pytest.skip("board not bonded/connected -- run  python pair-assist.py --port <port>  first")
    try:
        info = gatt.read_all(device_name)
    except TimeoutError as e:
        OBS.add("gatt.device_info", f"timeout: {e}")
        pytest.skip(str(e))
    OBS.add("gatt.device_info", info)
    return info


@pytest.fixture(scope="session")
def sdlpad(dut, device_name):
    """The DUT as an SDL joystick (pygame) -- "what a game sees".

    Skips unless the board is bonded to this host (`pair-assist.py`) and SDL
    enumerates it. Headless (SDL_VIDEODRIVER=dummy); a game controller needs no
    macOS TCC grant.
    """
    # sdlgamepad's ImportError says why pygame won't load
    sdlgamepad = pytest.importorskip("sdlgamepad", exc_type=ImportError)

    if not _relinked(dut):
        pytest.skip("board not bonded/connected -- run  python pair-assist.py --port <port>  first")

    # The board's controls at rest when SDL opens it, so sdlgamepad.hats_at_open() is what a game sees untouched.
    dut.reset()
    sdlgamepad.init()
    j = sdlgamepad.find(*usb_ids(dut.config()), name=device_name, addr=board_addr(dut))
    import pygame

    OBS.add("sdl.version", ".".join(map(str, pygame.get_sdl_version())))
    OBS.add("sdl.hints", {k: v for k, v in os.environ.items() if k.startswith("SDL_")})
    OBS.add("sdl.joysticks", pygame.joystick.get_count())
    if j is not None:
        OBS.add(
            "sdl.dut",
            {
                "name": j.get_name(),
                "guid": j.get_guid(),
                "buttons": j.get_numbuttons(),
                "axes": j.get_numaxes(),
                "hats": j.get_numhats(),
            },
        )
    if j is None:
        pytest.skip("SDL does not enumerate the DUT -- bonded? try re-plugging / re-pairing")
    print(
        f"\n[sdl] {j.get_name()!r} guid={j.get_guid()} "
        f"buttons={j.get_numbuttons()} axes={j.get_numaxes()} hats={j.get_numhats()}"
    )
    yield j
    pygame.quit()
