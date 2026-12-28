"""Fixtures for the ESP32-BLE-Gamepad hardware-in-the-loop suite.

Fixture chain (all session-scoped):
    rigcfg -> firmware -> dut -> connected_dut -> bt_mac -> gamepad
An autouse per-test fixture resets the pad and drains pending events.
"""

import fcntl
import json
import os
import pathlib
import re
import subprocess
import sys
import time
from contextlib import contextmanager

import pytest

REPO = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(REPO / "host"))
from hil import bluetooth, features, hidraw, identity  # noqa: E402
from hil.config import load as load_config  # noqa: E402
from hil.evdev_utils import Capture, find_all_nodes, find_gamepad  # noqa: E402
from hil.mcustats import McuLog  # noqa: E402
from hil.rssilog import RssiLog  # noqa: E402
from hil.serialdev import SerialDev, SerialError  # noqa: E402

# $XDG_CACHE_HOME like the rig lock and the slot cache (tester/rig-lock.sh, tester/flash.py), so a run that moves the
# cache (tester/idle-soak.sh --ram-cache, to keep an SD card out of it) moves this with it.
STATE = (
    pathlib.Path(os.environ.get("XDG_CACHE_HOME") or (pathlib.Path.home() / ".cache"))
    / "esp32-hil"
    / "state.json"
)

# pytest.exit() returncode for a firmware/bundle libsha MISMATCH (dut fixture,
# --bench only). A value distinct from pytest's own exit codes (0-5) and
# rig-lock.sh's (2, 75) -- tester/test-all.sh's retry_run checks for exactly
# this to stop immediately instead of burning retries a reflash can't fix
# (the mismatch means we're testing the wrong build, not that this attempt
# was flaky). Keep the two in sync if this changes.
HIL_MISMATCH_EXIT = 90


# Modules that drop the BLE link and so replace the HID nodes the session fixtures hold (`gamepad`'s evdev device,
# `all_nodes`): run after everything else, so no later test reads a node that's gone.
LAST_MODULES = ("test_reconnect.py",)


def pytest_configure(config):
    features.register(config)


def pytest_collection_modifyitems(config, items):
    features.select(config, items)
    # stable: the order within each group is kept
    items.sort(key=lambda item: item.path.name in LAST_MODULES)


def pytest_addoption(parser):
    features.add_option(parser)
    parser.addoption("--board", default=os.environ.get("HIL_BOARD", "esp32dev"))
    parser.addoption(
        "--port", default=os.environ.get("HIL_PORT"), help="serial command channel to hil_runner"
    )
    parser.addoption(
        "--flash-port",
        default=os.environ.get("HIL_FLASH_PORT"),
        help="port esptool/pio flash on, if different from --port "
        "(esp32-c3: native USB to flash, UART bridge to talk)",
    )
    parser.addoption("--profile", default=os.environ.get("HIL_PROFILE"))
    parser.addoption(
        "--no-flash",
        action="store_true",
        help="skip building/flashing; use firmware already on the board",
    )
    parser.addoption(
        "--bundle",
        default=os.environ.get("HIL_BUNDLE"),
        help="flash a prebuilt firmware bundle (builder/make_bundle.py) "
        "with esptool instead of running PlatformIO",
    )
    parser.addoption(
        "--no-pair", action="store_true", help="assume the DUT is already bonded+connected"
    )
    parser.addoption("--repair", action="store_true", help="drop the existing bond and pair fresh")
    parser.addoption(
        "--device-name",
        default=None,
        help="the name the board advertises, when it was built with a --name / $HIL_DEVICE_NAME "
        "override and --no-flash leaves no bundle manifest to say so (tester/remote-host-check.sh "
        "passes what the board reports with NAME?)",
    )
    parser.addoption(
        "--bench",
        action="store_true",
        help="run the slow latency/throughput benchmark tests "
        "(test_latency.py) and let bench.py record results",
    )
    parser.addoption(
        "--bench-quick",
        action="store_true",
        help="with --bench: run the short sweep (n=40, 3 gap values, ~2 min "
        "vs ~6) -- for a quick check when you don't need full rigour",
    )
    parser.addoption(
        "--update-golden",
        action="store_true",
        help="rewrite firmware/golden/<profile>.hiddesc from the "
        "live device instead of asserting against it",
    )


# --- config -----------------------------------------------------------------
@pytest.fixture(scope="session")
def rigcfg(pytestconfig):
    cfg = load_config(REPO)
    board = pytestconfig.getoption("board")
    if board not in cfg.get("board", {}):
        pytest.exit(f"unknown board {board!r}; known: {list(cfg.get('board', {}))}")
    b = dict(cfg["board"][board])
    b["name"] = board
    b["rig"] = cfg["rig"]
    if pytestconfig.getoption("port"):
        b["port"] = pytestconfig.getoption("port")
    if pytestconfig.getoption("profile"):
        b["profile"] = pytestconfig.getoption("profile")
    # flash_port defaults to the command port -- only boards whose flash channel
    # and command channel are physically different interfaces set it (esp32-c3
    # with an external UART bridge; see docs/boards.md "ESP32-C3 serial bridge").
    b["flash_port"] = pytestconfig.getoption("flash_port") or b.get("flash_port") or b["port"]
    # The name the firmware advertises with no --name / $HIL_DEVICE_NAME override:
    # "<rig.device_name> <board>", except the `local` dev profile which uses
    # "HILdev <board>" (firmware/include/hil_profile.h HIL_DEVICE_NAME). An
    # actual override is carried in the bundle manifest -- see the `manifest`
    # fixture and test_connection.py::test_advertised_name.
    prefix = "HILdev" if b.get("profile") == "local" else cfg["rig"]["device_name"]
    # [board.<b>] ble_name: the name this host gives the board (hil/identity.py sets it on the board at setup), so
    # two boards of one kind in range of each other don't share one.
    # Trimmed: the firmware trims the NAME argument, so " pad " would be stored and advertised as "pad".
    if b.get("ble_name"):
        b["ble_name"] = b["ble_name"].strip()
    b["device_name"] = (
        (pytestconfig.getoption("device_name") or "").strip()
        or b.get("ble_name")
        or f"{prefix} {board}"
    )
    for key in ("port", "flash_port"):
        if "CHANGE-ME" in b[key]:
            pytest.exit(
                f"set {key} for board '{board}' in hil_config.toml "
                f"(or pass --{key.replace('_', '-')}); got {b[key]!r}"
            )
    return b


# --- firmware --------------------------------------------------------------
PROFILE_ENV_SUFFIX = {
    "default": "",
    "specials": "-specials",
    "minimal": "-minimal",
    "maxbtn": "-maxbtn",
    "maxfeat": "-maxfeat",
    "sinput": "-sinput",
    "local": "-local",  # ad-hoc dev profile -- not in CI; see firmware/include/hil_profile.h
}


def _flash_bundle(bundle_dir, port, console_port=""):
    """TESTER path: flash a prebuilt bundle with esptool (no PlatformIO) -- or, on a multi-slot board already
    holding its app, switch to it over the console (tester/flash.py)."""
    bundle = pathlib.Path(bundle_dir)
    manifest = json.loads((bundle / "manifest.json").read_text())
    cmd = [sys.executable, str(REPO / "tester" / "flash.py"), str(bundle), "--port", port]
    if console_port:
        cmd += ["--console-port", console_port]
    print(
        f"\n[firmware] bundle {bundle.name}  ({manifest['lib_describe']}, "
        f"profile={manifest['profile']})"
    )
    r = subprocess.run(cmd)
    if r.returncode != 0:
        pytest.exit(f"flashing bundle {bundle} failed")
    return manifest


@pytest.fixture(scope="session")
def firmware(rigcfg, pytestconfig):
    env_name = rigcfg["pio_env"] + PROFILE_ENV_SUFFIX.get(rigcfg["profile"], "")
    bundle = pytestconfig.getoption("bundle")

    if pytestconfig.getoption("no_flash"):
        return env_name  # --no-flash wins over everything

    if bundle:
        manifest = _flash_bundle(bundle, rigcfg["flash_port"], rigcfg["port"])
        if manifest["board"] != rigcfg["name"] or manifest["profile"] != rigcfg["profile"]:
            pytest.exit(
                f"bundle is {manifest['board']}/{manifest['profile']}, "
                f"expected {rigcfg['name']}/{rigcfg['profile']}"
            )
        time.sleep(2)
        return env_name

    pio = rigcfg["rig"]["pio"]
    cmd = [
        pio,
        "run",
        "-e",
        env_name,
        "-t",
        "upload",
        "--upload-port",
        rigcfg["flash_port"],
        "-d",
        str(REPO / "firmware"),
    ]
    # platformio.ini resolves the library-under-test via symlink://${sysenv.HIL_LIB_DIR}
    env = {**os.environ, "HIL_LIB_DIR": rigcfg["rig"].get("lib_dir", "")}
    # Status LED GPIOs (docs/rig-hardware.md, docs/TODO.md "Rig hardware"):
    # $HIL_LED_PIN_<BOARD> / $HIL_CONN_LED_PIN_<BOARD> win over hil_config.toml
    # [board.*].led_pin/.conn_led_pin -- same precedence as builder/build.sh,
    # for parity between the bundle-build path (used on the tester) and this
    # direct-from-source one.
    board_upper = rigcfg["name"].upper()
    led_flags = []
    led_pin = str(os.environ.get(f"HIL_LED_PIN_{board_upper}") or rigcfg.get("led_pin") or "")
    # `RGB<gpio>` (RGB48 / rgb:48) = a WS2812-style RGB LED (builder/build.sh has the same rule).
    rgb = re.fullmatch(r"rgb:?(\d+)", led_pin, re.IGNORECASE)
    # int(): emit decimal, so "RGB010" is GPIO10, not the C octal literal 010 (= 8). Same as builder/led-pin.sh.
    if rgb:
        led_flags += [f"-DHIL_LED_PIN={int(rgb.group(1))}", "-DHIL_LED_RGB"]
    elif led_pin.isdigit():
        led_flags.append(f"-DHIL_LED_PIN={int(led_pin)}")
    elif led_pin:
        raise ValueError(f"led_pin {led_pin!r} for {board_upper} is neither <gpio> nor RGB<gpio>")
    conn_led_pin = os.environ.get(f"HIL_CONN_LED_PIN_{board_upper}") or rigcfg.get("conn_led_pin")
    if conn_led_pin:
        if not str(conn_led_pin).isdigit():
            raise ValueError(f"conn_led_pin {conn_led_pin!r} for {board_upper} is not a <gpio>")
        led_flags.append(f"-DHIL_CONN_LED_PIN={int(conn_led_pin)}")
    if led_flags:
        env["PLATFORMIO_BUILD_FLAGS"] = (
            f"{env.get('PLATFORMIO_BUILD_FLAGS', '')} {' '.join(led_flags)}".strip()
        )
    print(f"\n[firmware] {' '.join(cmd)}")
    # Native USB-Serial/JTAG (C3/S3) uploads are flaky -- "Packet content
    # transfer stopped" -- and usually succeed on a retry.
    for attempt in range(3):
        r = subprocess.run(cmd, capture_output=True, text=True, env=env)
        if r.returncode == 0:
            break
        print(f"[firmware] upload attempt {attempt + 1} failed, retrying")
        time.sleep(3)
    else:
        pytest.exit(f"firmware build/upload failed:\n{r.stdout[-4000:]}\n{r.stderr[-2000:]}")
    time.sleep(2)  # let the board reboot into the new image
    return env_name


@pytest.fixture(scope="session")
def expected_name(rigcfg, manifest, pytestconfig):
    """The name the board should advertise: a name set for this run (--device-name, or [board.<b>] ble_name -- the
    harness stores it on the board at setup, hil/identity.py), else the bundle's build-time override (--name, in its
    manifest), else the firmware's built-in name."""
    if pytestconfig.getoption("device_name") or rigcfg.get("ble_name"):
        return rigcfg["device_name"]
    return manifest.get("device_name") or rigcfg["device_name"]


@pytest.fixture(scope="session")
def manifest(pytestconfig):
    """The flashed bundle's manifest.json, or {} when building from source /
    --no-flash. Tests read optional keys (e.g. `device_name`, set only when the
    advertised BLE name was overridden at build time)."""
    bundle = pytestconfig.getoption("bundle")
    if not bundle:
        return {}
    return json.loads((pathlib.Path(bundle) / "manifest.json").read_text())


# --- serial DUT -----------------------------------------------------------
@pytest.fixture(scope="session")
def dut(rigcfg, firmware, manifest, pytestconfig):
    d = SerialDev(rigcfg["port"])
    d.wait_ready()
    fid = d.firmware_id()
    print(f"[dut] {fid}")
    cfg = d.config()
    print(f"[dut] CONFIG raw: {cfg.get('_raw')!r}")
    want = rigcfg["profile"]
    if cfg.get("profile") != want:
        d.close()
        pytest.exit(
            f"firmware profile {cfg.get('profile')!r} != expected {want!r} "
            f"(flash the right env or fix hil_config.toml)"
        )
    # libsha= (firmware/include/hil_profile.h HIL_LIB_SHA, set at build time by
    # builder/build.sh) vs manifest.json's lib_sha (builder/make_bundle.py):
    # same board, same profile, same layout can still be the *wrong build* --
    # a flash that silently didn't take, or the wrong port wired to this board
    # -- which nothing else here would catch. Only meaningful on the TESTER
    # (--bundle) path; a from-source dev build has no manifest, so want_sha is
    # blank and this is skipped rather than false-alarming. Once want_sha *is*
    # set, require an exact match -- an empty or "unknown" have_sha is itself
    # the mismatch (firmware built before HIL_LIB_SHA existed, or from a
    # from-source build flashed under a bundle's identity), not a pass.
    want_sha = (manifest.get("lib_sha") or "")[:8]
    have_sha = cfg.get("libsha", "")
    if want_sha and have_sha != want_sha:
        msg = (
            f"flashed firmware reports library sha {have_sha!r}, but the bundle "
            f"manifest says {want_sha!r} -- this board is running a different "
            f"library build than the one this run is testing (stale/failed "
            f"flash, or the wrong board wired to this port)"
        )
        if pytestconfig.getoption("bench"):
            # --bench runs in the full validation (weekly, and RELEASE.md's
            # pre-tag run) -- a genuinely mismatched flash can't produce a
            # meaningful result, so stop with an unambiguous diagnostic rather
            # than let the suite run against it. HIL_MISMATCH_EXIT (not
            # pytest's default) tells test-all.sh's retry_run to stop right
            # away too -- a reflash retry can't fix "we're testing the wrong
            # build", so retrying would just burn the full backoff budget for
            # nothing.
            d.close()
            pytest.exit(f"[dut] MISMATCH: {msg}", returncode=HIL_MISMATCH_EXIT)
        print(f"[dut] WARNING: {msg}")
    # The name the board advertises and the hosts it accepts (hil/identity.py): ble_name (or the built-in name), and
    # this host's adapter only -- before anything pairs, so no other host can take the board, and this host can't
    # take another board of the same kind by name. rig.ble_allow = false lets any host connect.
    identity.prepare(
        d,
        # --device-name names the board for this run: set the board to it (and look for it), rather than clear it.
        name=rigcfg["device_name"]
        if pytestconfig.getoption("device_name")
        else rigcfg.get("ble_name"),
        allow=identity.NOT_SET if rigcfg["rig"].get("ble_allow", True) else (),
    )
    # MCU health log (hil/mcustats.py): a "boot" sample now, before BEGIN and pairing -- the board is only
    # advertising -- then one before every test (_mcu_sample) and an "end" sample plus a TASKS? snapshot here.
    d.mcu = McuLog(REPO / "results" / f"mcu-{rigcfg['name']}-{want}.csv", rigcfg["name"], want)
    d.mcu.sample(d, "boot")
    yield d
    d.mcu.sample(d, "end")
    d.mcu.tasks(d)
    if d.junk_bytes or d.failed_attempts:
        # Recovered from, or the run would have failed -- but a serial path that needs it is worth knowing about.
        print(
            f"\n[dut] serial path: {d.failed_attempts} failed command attempts, {d.junk_bytes} junk bytes dropped"
        )
    d.close()


@pytest.fixture(scope="session")
def connected_dut(dut):
    dut.begin()
    time.sleep(1.0)
    # begin() builds the HID report descriptor into a fixed buffer (RSIZE?'s limit) and writes past
    # its end if it doesn't fit -- an over-large descriptor corrupts memory here. If the
    # firmware stops answering right after BEGIN, that's the most likely cause.
    if not dut.ping():
        pytest.exit(
            "firmware stopped responding right after BEGIN -- likely a HID "
            "report descriptor overflow in bleGamepad.begin() for this profile"
        )
    return dut


# --- bluetooth bond ------------------------------------------------------
def _load_state():
    try:
        return json.loads(STATE.read_text())
    except Exception:
        return {}


@contextmanager
def _flock(name):
    """Cross-process mutex (POSIX flock -- Linux tester, macOS one-box). Used to
    serialise the two things parallel per-board runs (tester/test-all.sh
    --by-board) must not do at once on the shared adapter: writing state.json,
    and pairing (BlueZ discovery + `remove`/`pair` are adapter-global)."""
    STATE.parent.mkdir(parents=True, exist_ok=True)
    with open(STATE.with_name(name), "w") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        yield


@pytest.fixture(scope="session")
def pair_lock():
    """`with pair_lock():` -- the cross-process lock every pair/connect on the shared adapter takes (see bt_mac)."""
    return lambda: _flock("pair.lock")


def _merge_state(name, entry):
    """Set one device's record without clobbering a concurrent writer's."""
    with _flock("state.lock"):
        s = _load_state()
        s[name] = entry
        STATE.write_text(json.dumps(s, indent=2))


def _reconnect_bond(name, mac, connected_dut, timeout=90):
    """--no-pair (phase 2 of a --by-board run) trusts the link phase 1 left
    up. If it dropped in between -- seen on mimir-u26: the Intel controller
    wedging during another lane's pairing ("hci0: Controller not accepting
    commands anymore" -> injected hardware error -> every LE link reset),
    after which BlueZ's trusted-bond auto-reconnect brought some boards back
    but not all -- nothing in phase 2 would ever reconnect it, so every
    retry of the bundle failed identically at the evdev wait. Reconnect the
    existing bond instead (never re-pair: --no-pair lanes run in parallel,
    and a fresh pair is phase 1's job). A no-op when the link is up."""
    if bluetooth.is_connected(mac):
        return
    if not bluetooth.is_bonded(mac):
        raise RuntimeError(
            f"--no-pair: {name} ({mac}) has no bond any more -- nothing to reconnect; "
            "re-run without --no-pair to pair it fresh"
        )
    print(f"\n[bt] {name} ({mac}) not connected -- reconnecting the existing bond")
    deadline = time.time() + timeout
    while time.time() < deadline:
        # short-lived BtCtl under the lock -- one agent at a time (see bt_mac)
        with _flock("pair.lock"), bluetooth.BtCtl() as btctl:
            if not bluetooth.is_connected(mac):
                btctl.connect(mac)
            if bluetooth.is_connected(mac):
                # re-trust so _recover_link's mid-run auto-reconnect works too
                btctl.send(f"trust {mac}")
        if bluetooth.is_connected(mac) and bluetooth.wait_services_resolved(mac):
            try:
                connected_dut.wait_connected(timeout=5)
            except Exception:  # noqa: BLE001 -- the evdev wait below is the real check
                pass
            try:
                find_gamepad(name, timeout=15).close()
            except TimeoutError:
                continue
            print(f"[bt] {name} reconnected")
            return
        time.sleep(2)
    raise RuntimeError(
        f"--no-pair: {name} ({mac}) dropped its link and did not reconnect within {timeout}s "
        f"(DUT reports {'connected' if connected_dut.connected() else 'not connected'})"
    )


def _stale_descriptor(mac, dut):
    """Compare the kernel's HID descriptor for `mac` with the one the firmware generated (`RMAP?`).
    Returns (stale, unread): `stale` says how they differ, as a short string, or is None when they match; `unread`
    says why they couldn't be compared (no hidraw node, or a read failed: test_descriptor reports it too), else None.
    """
    node = hidraw.find_node(mac=mac)
    if not node:
        return None, f"no hidraw node for {mac}"
    try:
        kern = hidraw.descriptor_via_sysfs(node)
        fw = dut.report_descriptor()
    except (OSError, SerialError) as e:
        return None, str(e)
    return (None if kern == fw else f"kernel {len(kern)}B, firmware {len(fw)}B"), None


def _needs_fresh_pair(prev, profile, layout):
    """Whether the host's bond (state.json record `prev`) is stale for a board now running `profile` with HID/GATT
    fingerprint `layout` (SerialDev.hid_layout). The host caches the HID descriptor and GATT table against the bond, so a change
    there needs a re-pair; a profile that differs only in code doesn't. A record without a fingerprint (written before
    there was one), or a board that couldn't give one, falls back to comparing profile names, as before."""
    if not prev:
        return False
    if layout and prev.get("layout"):
        return prev["layout"] != layout
    return prev.get("profile") != profile


@pytest.fixture(scope="session")
def bt_mac(rigcfg, connected_dut, pytestconfig):
    name = rigcfg["device_name"]
    state = _load_state()
    prev = state.get(name, {})
    # A changed HID descriptor or GATT table (the host caches both against the
    # old bond) -> must re-pair; a profile change that leaves them alone keeps
    # the bond (the board's NVS, and so its keys, is shared by every slot). A
    # state record that can't confirm either is treated as a change (and
    # ensure_paired drops an untracked bond).
    #
    # --no-pair (phase 2 of a --by-board run) reuses the bond phase 1 just made for this same bundle: it doesn't read
    # the fingerprint, so a garbled CONFIG? read can't send it into a fresh pair (or an adapter restart) that
    # tester/test-all.sh leaves to phase 1, which holds the adapter alone. It keeps the profile-name rule.
    no_pair = pytestconfig.getoption("no_pair")
    layout = None if no_pair else connected_dut.hid_layout()
    want_fresh = pytestconfig.getoption("repair") or _needs_fresh_pair(
        prev, rigcfg["profile"], layout
    )
    if prev and not want_fresh and prev.get("profile") != rigcfg["profile"]:
        print(
            f"[bt] {name}: profile {prev.get('profile')} -> {rigcfg['profile']}, same HID/GATT layout: keeping the bond"
        )
    # The board's advertising RSSI on this host before every connect and after the teardown disconnect
    # (hil/rssilog.py; BtCtl records it). Best effort: no adapter here means pairing fails below anyway.
    try:
        adapter_addr = bluetooth.adapter()[1]
    except Exception:  # noqa: BLE001
        adapter_addr = ""
    bluetooth.rssi_recorder = RssiLog(
        REPO / "results" / f"rssi-{rigcfg['name']}-{rigcfg['profile']}.csv",
        rigcfg["name"],
        rigcfg["profile"],
        adapter_addr,
    )

    if no_pair and prev.get("mac") and not want_fresh:
        # Normally no BtCtl at all -- lets --by-board lanes stay independent.
        # Only if the link phase 1 left up has since dropped does this touch
        # the adapter (see _reconnect_bond).
        _reconnect_bond(name, prev["mac"], connected_dut)
        yield prev["mac"]
        return  # phase 1 owns this link's teardown -- not ours to disconnect

    # One board pairs at a time: `remove`/`pair` and BlueZ discovery are
    # adapter-global, and a second bluetoothctl agent confuses bluetoothd
    # (org.bluez.Error.InProgress). So the BtCtl session lives *entirely* inside
    # the lock -- only one agent exists at any moment across parallel lanes.
    # Whether the bond this run ends with is the one the state record describes: no fresh pair on the way. Lets a
    # failed fingerprint read keep the stored one (below) instead of dropping back to the profile-name rule.
    kept = bool(not want_fresh and prev.get("mac") and bluetooth.is_bonded(prev["mac"]))
    with _flock("pair.lock"):
        try:
            with bluetooth.BtCtl() as btctl:
                mac = bluetooth.ensure_paired(
                    btctl, name, known_mac=prev.get("mac"), want_fresh=want_fresh
                )
                connected_dut.wait_connected()
        except RuntimeError as e:
            # PoC: the rig's recurring BLE flake (org.bluez.Error.Failed
            # le-connection-abort-by-local, pairing that never bonds -- see
            # hil-rig-ble-flake-sep09) has so far only cleared with a full rig
            # reboot or a manual `systemctl restart bluetooth`. Try the latter
            # automatically, once, before failing the run -- ignore whatever
            # bond state we had going in, it's suspect after a wedged adapter.
            print(f"[bt] pairing failed ({e}); restarting the bluetooth adapter and retrying once")
            bluetooth.restart_adapter()
            kept = False
            with bluetooth.BtCtl() as btctl:
                mac = bluetooth.ensure_paired(btctl, name, known_mac=None, want_fresh=True)
                connected_dut.wait_connected()

    # GATT ServicesResolved (bluetooth.ensure_paired) is necessary but not
    # sufficient: BlueZ's HID input plugin bridges the HID service into the
    # kernel (creating /dev/input/event* + /dev/hidraw*) on its own schedule,
    # measurably after GATT itself resolves. --no-pair (phase 2 of a --by-board
    # run, see tester/test-all.sh) trusts this fixture's state.json record with
    # no wait of its own, so block here until the node genuinely exists --
    # otherwise it's only ever phase 1 (here) racing it, not phase 2 too.
    find_gamepad(name, timeout=30).close()

    # The kernel must hold the descriptor this firmware generates, and nothing later in the run can fix it if it
    # doesn't: phase 2 and its retries all reuse this link. The one case seen (mimir 2026-12-01) was a stale UHID
    # device bluetoothd left behind, which hidraw.find_node now steps around; a mismatch on the newest device has no
    # known cause, so re-pair from scratch once and say so. Best effort: if the re-pair itself fails, carry on and let
    # test_descriptor's test_kernel_received_intact (and whatever else breaks) report it.
    nodes = hidraw.find_nodes(mac=mac)
    if len(nodes) > 1:
        print(
            f"[bt] {name}: {len(nodes)} HID devices for {mac} ({', '.join(nodes)}): bluetoothd left a stale "
            f"one behind; using the newest, {nodes[0]}. `sudo systemctl restart bluetooth` clears it."
        )
    stale, unread = _stale_descriptor(mac, connected_dut)
    if unread:
        print(f"[bt] {name}: couldn't compare HID descriptors ({unread}); not re-pairing")
    if stale:
        print(
            f"[bt] {name}: the kernel holds a stale HID descriptor ({stale}); re-pairing from scratch"
        )
        try:
            kept = False
            with _flock("pair.lock"):
                with bluetooth.BtCtl() as btctl:
                    mac = bluetooth.ensure_paired(btctl, name, known_mac=None, want_fresh=True)
                    connected_dut.wait_connected()
            find_gamepad(name, timeout=30).close()
        # SerialError is a RuntimeError; a hung busctl in forget/remove is a TimeoutExpired
        except (RuntimeError, TimeoutError, subprocess.TimeoutExpired) as e:
            print(
                f"[bt] {name}: the re-pair failed ({e}); carrying on, the tests will report the state"
            )
        else:
            stale, unread = _stale_descriptor(mac, connected_dut)
            print(
                f"[bt] {name}: after the re-pair: "
                + (
                    f"couldn't compare ({unread})"
                    if unread
                    else f"still stale ({stale})"
                    if stale
                    else "descriptor OK"
                )
            )

    if layout is None and kept and mac == prev.get("mac"):
        layout = prev.get(
            "layout"
        )  # this read failed, the bond is the recorded one: its fingerprint still holds
    _merge_state(name, {"mac": mac, "profile": rigcfg["profile"], "layout": layout})
    print(f"[bt] {name} -> {mac}")
    yield mac

    # HIL_KEEP_LINK=1 (set by tester/test-all.sh's phase1_turn) means phase 2
    # -- a *separate* pytest process, --no-pair, trusting state.json with no
    # reconnect of its own -- starts the moment this session ends. Tearing
    # the link down here would just hand phase 2 a disconnected device with
    # nothing left to reconnect it (that's the evdev-node race this fixture's
    # own find_gamepad wait above can't fix by itself -- it only guarantees
    # the node exists at the *end* of phase 1, not that it stays up for
    # phase 2). Leave the link exactly as phase 1 left it and let whichever
    # session runs last for this device do the real teardown.
    if os.environ.get("HIL_KEEP_LINK") == "1":
        return

    # Leave the system neutral for the next run: drop the live link but keep
    # the bond, so next time gets a fast reconnect instead of a full re-pair
    # (want_fresh already forces a re-pair on a profile change, regardless).
    # Untrust first -- Trusted is what makes BlueZ auto-reconnect a bonded
    # device in the background (see _recover_link), which would otherwise
    # silently undo the disconnect below and recreate /dev/input/js*.
    # ensure_paired() re-trusts on its next connect, so this doesn't cost
    # anything at the start of the next run. Best-effort -- a teardown
    # failure here shouldn't mask the real test results.
    try:
        with _flock("pair.lock"):
            bluetooth.untrust(mac)
            bluetooth.disconnect(mac)
            # Back to advertising: what the host hears from it now (a short scan, so under the lock too).
            with bluetooth.BtCtl() as btctl:
                btctl.note_rssi_after_disconnect(mac)
        print(f"[bt] disconnected {mac} (bond kept, untrusted)")
    except Exception as e:  # noqa: BLE001
        print(f"[bt] WARNING: failed to disconnect {mac} after the run: {e}")


# --- evdev node ---------------------------------------------------------
@pytest.fixture(scope="session")
def gamepad(rigcfg, bt_mac):
    name = rigcfg["device_name"]
    dev = find_gamepad(name)
    print(f"[evdev] {dev.path}  {dev.name}")
    cap = Capture(dev)
    yield dev, cap
    for n in find_all_nodes(name):
        n.close()


def _evdev_alive(dev):
    try:
        dev.capabilities()
        return True
    except OSError:
        return False


def _recover_link(rigcfg, connected_dut, cap, mac):
    """A transient BLE drop takes the evdev node with it (ENODEV). BlueZ
    auto-reconnects a trusted bond; nudge it and re-acquire the node."""
    name = rigcfg["device_name"]
    print(f"\n[recover] evdev node gone -- reconnecting {mac}")
    for _ in range(20):
        if not bluetooth.is_connected(mac):
            # short-lived BtCtl under the lock -- one agent at a time (see bt_mac)
            with _flock("pair.lock"), bluetooth.BtCtl() as btctl:
                btctl.connect(mac)
        try:
            connected_dut.wait_connected(timeout=3)
        except Exception:  # noqa: BLE001
            pass
        try:
            dev = find_gamepad(name, timeout=5)
        except Exception:  # noqa: BLE001
            time.sleep(2)
            continue
        cap.dev.close() if cap.dev else None
        cap.dev = dev
        print(f"[recover] back on {dev.path}")
        return
    pytest.fail(f"lost the BLE link to {mac} and could not reconnect")


@pytest.fixture(scope="session")
def all_nodes(rigcfg, bt_mac):
    nodes = find_all_nodes(rigcfg["device_name"])
    yield nodes
    for n in nodes:
        n.close()


# --- GATT / Device Information -------------------------------------------
@pytest.fixture(scope="session")
def gatt():
    """The hil.gatt module, with dbus-fast confirmed importable (skip otherwise)."""
    from hil import gatt as _gatt

    try:
        import dbus_fast  # noqa: F401
    except ImportError as e:
        pytest.skip(f"dbus-fast not installed -- GATT reads unavailable: {e}")
    return _gatt


@pytest.fixture(scope="session")
def device_info(gatt, bt_mac):
    """DIS strings + PnP + battery + power-state, read over GATT (not HID)."""
    return gatt.read_all(bt_mac)


# --- benchmark gate -----------------------------------------------------
@pytest.fixture(scope="session")
def bench_enabled(pytestconfig):
    if not pytestconfig.getoption("bench"):
        pytest.skip("latency/throughput benchmark is opt-in; pass --bench")
    return True


# --- per-test reset --------------------------------------------------------
@pytest.fixture(autouse=True)
def _reset(request):
    fx = request.fixturenames
    if "connected_dut" in fx and "gamepad" in fx:
        dut = request.getfixturevalue("connected_dut")
        _, cap = request.getfixturevalue("gamepad")
        if not _evdev_alive(cap.dev):
            _recover_link(
                request.getfixturevalue("rigcfg"),
                dut,
                cap,
                request.getfixturevalue("bt_mac"),
            )
        dut.reset()
        cap.drain()
    yield


# --- MCU health sample per test ----------------------------------------------
@pytest.fixture(autouse=True)
def _mcu_sample(request):
    """One STATS? before every test that talks to the board (hil/mcustats.py): temperature, CPU and BLE load,
    heap. Taken before the test body, so its ~5 ms on the MCU never lands inside a timed measurement."""
    if "dut" in request.fixturenames:
        dut = request.getfixturevalue("dut")
        mcu = getattr(dut, "mcu", None)
        if mcu is not None:
            mcu.sample(dut, "test", request.node.name)
    yield
