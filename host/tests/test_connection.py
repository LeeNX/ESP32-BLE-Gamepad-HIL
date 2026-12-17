"""BEGIN -> connected -> evdev node appears with a sane capability set."""

import time

import pytest
from evdev import ecodes

from hil.evdev_utils import HAT_ABS_CODES


def test_firmware_alive(dut):
    assert dut.ping()


def test_advertised_name(dut, expected_name):
    """NAME? -- the BLE name the board actually advertises (getDeviceName()).
    It must be exactly the name the harness discovers + bonds by, or a run
    could pair the wrong device (or fail to find one). The expected value is
    a name set for this run (--device-name / ble_name, stored on the board),
    else the build-time override from the bundle manifest if there was one,
    else the firmware default for this profile/board (conftest.expected_name)."""
    got = dut.device_name()
    assert got, "NAME? returned nothing"
    # NimBLE drops the HID service UUID, then the name, from the legacy
    # advertising packet once it overruns 31 bytes -- keep the name <= 18.
    assert len(got) <= 18, f"advertised name {got!r} is {len(got)} chars (> 18)"
    assert got == expected_name, (
        f"advertised name {got!r} != expected {expected_name!r} (the name the harness pairs by)"
    )


ALL_AXES = ["x", "y", "z", "rx", "ry", "rz", "s1", "s2"]
PROFILE_LAYOUT = {
    "default": dict(buttons=64, hats=4, special="none", axes=ALL_AXES),
    # specials carries signed axes (min -32767) + Output/Feature reports too, but
    # test_config_matches_profile doesn't assert on axesMin / feat / out -- the
    # layout dict is just the button/hat/axis set.
    "specials": dict(
        buttons=16,
        hats=0,
        axes=["x", "y"],
        special="start,select,menu,home,back,volinc,voldec,volmute",
    ),
    "minimal": dict(buttons=2, hats=0, special="none", axes=["x", "y"]),
    "maxbtn": dict(buttons=128, hats=0, special="none", axes=[]),
    "maxfeat": dict(
        buttons=16, hats=1, special="home,back", axes=["x", "y", "z", "rx", "ry", "rz"]
    ),
    "sinput": dict(
        buttons=25, hats=1, special="start,select,home", axes=["x", "y", "z", "rx", "ry", "rz"]
    ),
    "local": dict(buttons=4, hats=1, special="none", axes=["x", "y"]),
}


def test_config_matches_profile(dut, rigcfg):
    cfg = dut.config()
    assert cfg["profile"] == rigcfg["profile"]
    expected = PROFILE_LAYOUT[rigcfg["profile"]]
    assert cfg["buttons"] == expected["buttons"]
    assert cfg["hats"] == expected["hats"]
    assert cfg.get("special") == expected["special"]
    assert cfg["axes"] == expected["axes"]


def test_descriptor_within_buffer(connected_dut):
    """BleGamepad assembles the HID report descriptor into a fixed 150-byte
    buffer with no bounds check. RSIZE? reports the size the library computed."""
    sizes = connected_dut.report_sizes()
    assert 0 < sizes["descriptor"] <= 150, (
        f"HID report descriptor is {sizes['descriptor']} bytes -- "
        f"tempHidReportDescriptor[150] overflow risk"
    )
    assert 0 < sizes["report"] <= 63, f"unexpected input report size {sizes['report']}"


def test_ble_connects(connected_dut, bt_mac):
    """bt_mac is the fixture that actually pairs/connects over bluetoothctl --
    connected_dut alone only puts the firmware into advertising mode (BEGIN).
    Depend on bt_mac explicitly so this test doesn't rely on some earlier test
    in the session having pulled it in first (e.g. test_axes.py's gamepad
    fixture); run this file in isolation and CONN? would otherwise time out
    against a device nothing ever told to connect."""
    connected_dut.wait_connected(timeout=30)
    assert connected_dut.connected()


def test_evdev_node_capabilities(gamepad, dut):
    dev, _ = gamepad
    cfg = dut.config()
    caps = dev.capabilities()
    key_codes = set(caps.get(ecodes.EV_KEY, []))
    abs_codes = {c for c, _ in caps.get(ecodes.EV_ABS, [])}
    stick_codes = abs_codes - HAT_ABS_CODES

    # Linux runs out of gamepad key codes at ~79 (BTN_GAMEPAD..0x17e) for a
    # gamepad-application HID collection -- test_ranges::test_maxbtn_button_ceiling
    # pins that. Here just assert a healthy floor.
    assert len(key_codes) >= min(cfg["buttons"], 64)
    # enabled non-hat axes surface as non-hat ABS codes (Linux drops the 2nd
    # bare Usage(Slider) -- see test_axes.py -- so allow one short).
    want_axes = len(cfg["axes"])
    assert len(stick_codes) >= max(0, want_axes - 1)
    # Linux only ever creates one hat (ABS_HAT0) regardless of hat count.
    assert bool(abs_codes & HAT_ABS_CODES) == (cfg["hats"] > 0)


def test_all_input_nodes_listed(all_nodes, rigcfg):
    names = [d.name for d in all_nodes]
    assert names, "no /dev/input nodes matched the DUT name"
    print("DUT nodes:", names)


# What ESP32-BLE-Gamepad asks every host for once the link is encrypted (BleConnectionStatus::requestConnParams:
# updateConnParams(6, 7, 0, 600), the library's default ConnParamsRequest::AfterEncryption; no rig profile changes
# it): a 7.5-8.75 ms interval, in 1.25 ms units, and no slave latency.
REQUESTED_INTERVAL_MS = (7.5, 8.75)


def test_conn_params_granted(connected_dut, bt_mac):
    """The host granted the low-latency parameters the library asks for. They set the latency floor and the
    one-report-per-event ceiling, so a request that stopped working would otherwise only show as drift in the
    weekly bench. mimir's UB500 grants 7.5 ms, the Pi 4's Broadcom 8.75 ms.

    NimBLE-Arduino 2.6.0's getPeerInfo(index) returns the wrong slot when the live link isn't in slot 0, so
    PEERINFO? reads all zeros although the link is up (docs/TODO.md "NimBLE-Arduino"): that's an xfail, not a
    pass."""
    connected_dut.wait_connected(timeout=30)
    lo, hi = REQUESTED_INTERVAL_MS
    # The request goes out after encryption: give the host a moment to apply it.
    deadline = time.monotonic() + 5
    while True:
        peer = connected_dut.peer_info()
        if lo <= peer["interval_ms"] <= hi or time.monotonic() > deadline:
            break
        time.sleep(0.5)
    if peer["interval_ms"] == 0 and peer["mtu"] == 0:
        pytest.xfail(
            f"PEERINFO? all zeros on a live link: NimBLE-Arduino getPeerInfo() slot bug ({peer})"
        )
    assert lo <= peer["interval_ms"] <= hi, (
        f"connection interval {peer['interval_ms']} ms, the library asks for {lo}-{hi} ms ({peer})"
    )
    assert peer["latency"] == 0, f"slave latency {peer['latency']}, the library asks for 0 ({peer})"
