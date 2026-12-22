"""Kept-bond reconnect: drop the bonded link, reconnect with the stored keys (no pairing), and check the link comes back
encrypted with input still arriving.

The case that broke on a Raspberry Pi while CI stayed green on every host: the library's connection-parameter request
collided with the host starting encryption, so a reconnect with the bond failed every time though a fresh pair worked
(ESP32-BLE-Gamepad #362). tester/remote-host-check.sh checks it from outside pytest on a remote host; this puts it in
every host's suite. Both use hil.bluetooth.kept_bond_reconnect.

It drops the link, which replaces the HID nodes the session fixtures hold (`gamepad`'s evdev device, `all_nodes`), so
conftest.py runs this module last (LAST_MODULES).
"""

import pytest

from hil import bluetooth
from hil.evdev_utils import find_gamepad
from hil.serialdev import SerialError


def test_kept_bond_reconnect(rigcfg, connected_dut, bt_mac, gamepad, pair_lock):
    name = rigcfg["device_name"]
    _, cap = gamepad
    bonds_before = sorted(connected_dut.bonds())
    assert bonds_before, "the board has no stored bond before the reconnect"

    with pair_lock(), bluetooth.BtCtl() as btctl:
        try:
            why, took, errs = bluetooth.kept_bond_reconnect(btctl, bt_mac)
        finally:
            # Leave the session as it was whatever happened: linked and trusted (BlueZ's background auto-reconnect,
            # which _recover_link relies on). Never a pairing: that would hide the failure this test is for.
            if not bluetooth.is_connected(bt_mac):
                btctl.connect(bt_mac)
            btctl.send(f"trust {bt_mac}")
    note = (
        f", after {len(errs)} connect retr{'y' if len(errs) == 1 else 'ies'} ({'; '.join(errs)})"
        if errs
        else ""
    )
    assert why is None, f"kept-bond reconnect failed: {why}{note}"
    print(f"\n[bt] kept-bond reconnect OK in {took:.1f}s{note}")

    connected_dut.wait_connected(timeout=10)
    try:
        sec = connected_dut.security()
    except SerialError as e:
        # a timeout or garbled reply on current firmware is a failure, not old firmware
        if "ERR unknown" not in str(e):
            raise
        sec = None  # firmware older than SEC?
        print(
            f"[bt] the board can't report link security ({e}); not checking encryption board-side"
        )
    else:
        assert sec is not None, "the board reports no link right after the reconnect"
        assert sec["enc"] == 1 and sec["bonded"] == 1, (
            f"the reconnected link isn't encrypted with the bond, as the board sees it: {sec}"
        )
    assert sorted(connected_dut.bonds()) == bonds_before, (
        f"the board's bonds changed across the reconnect: {bonds_before} -> {connected_dut.bonds()}"
    )

    # Input still arrives, on the node the reconnect created: hand it to the session's Capture.
    dev = find_gamepad(name, timeout=15)
    if cap.dev is not None:
        try:
            cap.dev.close()
        except OSError:
            pass
    cap.dev = dev
    cap.drain()
    connected_dut.press(1)
    downs = [c for c, v in cap.key_changes(cap.collect()).items() if v == 1]
    connected_dut.release(1)
    if len(downs) != 1:
        pytest.fail(
            f"button 1 after the reconnect: {len(downs)} key-down events {downs} on {dev.path}"
            + ("" if sec is None else f" (link security {sec})")
        )
