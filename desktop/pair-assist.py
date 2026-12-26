#!/usr/bin/env python3
"""Tell you which BLE device to pair, then wait for the board to see the bond.

macOS and Windows can't start a BLE-HID bond from an app -- you pair once by
hand in the OS Bluetooth settings. This reads the board over serial so you know
exactly which entry to click, then polls `CONN?` until the firmware reports the
link. No host BLE API, no permissions.

    python pair-assist.py --port /dev/cu.usbserial-110   # macOS
    python pair-assist.py --port COM5                    # Windows
    python pair-assist.py --port ... --clear-bonds       # drop stale bonds first
    python pair-assist.py --port ... --reconnect         # macOS: blueutil re-link (after a re-flash)
    python pair-assist.py --port ... --auto              # macOS: pair with no clicks (bleak + Accessibility)
    python pair-assist.py --port ... --forget --auto     # macOS: Forget it on this Mac first, then re-pair
    python pair-assist.py --port ... --check             # just print state, don't wait

--auto (macOS) pairs unattended: bleak connects to the board, which makes macOS show its "Connection Request from:
<name>" dialog, and press-connect.applescript presses Connect on that dialog only. Needs bleak, Bluetooth access
for this Python and Accessibility for the program running osascript (see docs/desktop/setup-macos.md, "Host checklist").

--forget (macOS) removes the board from this Mac with forget-device.swift (System Settings > Bluetooth > (i) >
Forget This Device, pressed through Accessibility -- blueutil --unpair does nothing on current macOS). The board
bans this Mac while it happens, so the Mac can't reconnect mid-Forget and the board drops its side of the bond too;
the ban is lifted afterwards. Needs Xcode's command line tools (swiftc), Accessibility as for --auto, an unlocked
screen and the Settings window on the current Space.

On macOS a bonded link isn't the end: macOS can hold a fresh bond and still make no HID device for it (seen with
sinput boards after --auto), so SDL and hidapi see nothing. Once bonded, pair-assist checks for the board's
HID device (ioreg: the one macOS made for its Bluetooth address, `ADDR?`; no address or a failed ioreg: not
checked) and power-cycles and reconnects, as --reconnect does, up to 3 times until it's there. Exit 3:
bonded, but still no HID device; exit 4: no HID device and the reconnect couldn't run (no blueutil, say). None of this needs the screen: only --forget and --auto do.

Falls back to $HIL_PORT for --port.
"""

import argparse
import os
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "host"))
import hostos  # noqa: E402 -- desktop/, beside this script
from hidgamepad import board_addr  # noqa: E402

from hil.serialdev import SerialDev, SerialError  # noqa: E402


def hid_devices(addr):
    """How many HID devices the OS made for the Bluetooth address `addr` (hostos.hid_entries). None when it can't be
    told (no way to on this OS, or ioreg failed): nothing to check there (no power-cycles on a failed lookup)."""
    ids = hostos.hid_entries(addr)
    if ids is None:
        print("  no list of the OS's HID devices here: not checking for the board's")
        return None
    return len(ids)


def wait_hid_device(addr, timeout=10.0):
    """Poll for macOS's HID device for `addr`: it shows up a few seconds after the link. hid_devices' count
    once it's not 0, else 0 after `timeout`."""
    deadline = time.time() + timeout
    while True:
        n = hid_devices(addr)
        if n != 0 or time.time() >= deadline:
            return n
        time.sleep(1.0)


# A bonded link isn't enough on macOS: after a fresh pair (--auto's bleak connect, or a Forget and re-pair) macOS
# can hold the link and the bond yet make no HID device for it, so SDL and hidapi see nothing. Seen with every
# sinput build on macOS 27.3 (2026-12-25), not with `default`. A later reconnect makes it; it took one or two.
HID_RECONNECTS = 3
EXIT_NO_HID = 3  # bonded, but no HID device after the reconnects (unattended.py knows these two)
EXIT_NO_RECONNECT = 4  # bonded, no HID device, and the reconnect couldn't run


def ensure_hid_device(name, d):
    """Make sure the bonded board has its HID device, power-cycling and reconnecting (hostos.reconnect) up to
    HID_RECONNECTS times when it hasn't. Returns main's exit code: 0 once it's there (or when it can't be checked: the
    board gives no address, or the OS can't list its HID devices), EXIT_NO_HID when the reconnects ran and it never came,
    EXIT_NO_RECONNECT when a reconnect couldn't even run (no blueutil, the address not paired, Bluetooth wouldn't
    turn off)."""
    addr = board_addr(d)
    if addr is None:
        print("  the board gave no address (ADDR?): can't check for its HID device, not checking")
        return 0
    if wait_hid_device(addr) != 0:
        return 0
    for i in range(1, HID_RECONNECTS + 1):
        print(
            f"\n{hostos.MACHINE} made no HID device for {name!r} ({addr}): reconnect {i}/{HID_RECONNECTS}"
        )
        if not hostos.reconnect(name, addr):
            print(
                f"!! bonded, but {hostos.MACHINE} has no HID device for {name!r} and the reconnect couldn't run (see above): "
                "fix that, then --reconnect"
            )
            return EXIT_NO_RECONNECT
        deadline = time.time() + 30.0
        while time.time() < deadline:
            try:
                if d.connected() and d.bonds():
                    break
            except SerialError:
                pass
            time.sleep(1.0)
        if wait_hid_device(addr) != 0:
            return 0
    return hid_missing(name)


def hid_missing(name):
    print(
        f"!! bonded, but {hostos.MACHINE} has no HID device for {name!r}: SDL and hidapi won't see it. "
        "Run --reconnect again, or --forget --auto"
    )
    return EXIT_NO_HID


def main(argv=None):
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--port", default=os.environ.get("HIL_PORT"), help="hil_runner serial port")
    ap.add_argument(
        "--clear-bonds", action="store_true", help="CLEARBONDS on the board before pairing"
    )
    ap.add_argument(
        "--reconnect",
        action="store_true",
        help="macOS: blueutil BT power-cycle + reconnect (refreshes a stale bond after a re-flash)",
    )
    ap.add_argument(
        "--auto",
        action="store_true",
        help="macOS: pair unattended -- bleak connects, press-connect.applescript presses Connect",
    )
    ap.add_argument(
        "--forget",
        action="store_true",
        help="macOS: Forget the board on this Mac first (forget-device.swift); with --auto, re-pairs it",
    )
    ap.add_argument("--check", action="store_true", help="print board state and exit (don't wait)")
    ap.add_argument(
        "--timeout", type=float, default=180.0, help="seconds to wait for the bond (default 180)"
    )
    args = ap.parse_args(argv)

    if not args.port:
        ap.error(
            "no --port (and $HIL_PORT unset). macOS: ls /dev/cu.usbserial-*  Windows: Get-PnpDevice -Class Ports"
        )

    # Before anything touches the board: --forget after --clear-bonds on a host that can't Forget would drop the
    # board's side of the bond and leave the OS's.
    if args.forget and not hostos.CAN_FORGET:
        ap.error(
            f"--forget isn't done on {hostos.NAME} yet: remove the board in the OS's Bluetooth settings"
        )
    if args.auto and not hostos.CAN_AUTO_PAIR:
        ap.error(
            f"--auto isn't done on {hostos.NAME} yet: pair the board in the OS's Bluetooth settings"
        )

    d = SerialDev(args.port)
    try:
        d.wait_ready()
        fid = d.firmware_id()
        name = d.device_name()
        cfg = d.config()
        bonds = d.bonds()

        if not fid.startswith("ID hil_runner"):
            print(f"!! {args.port} is not running hil_runner -- got {fid!r}")
            print("   Flash a bundle first (builder/build.sh + tester/flash.py).")
            return 2

        print(f"board     : {fid.split('ID ', 1)[1]}")
        print(
            f"profile   : {cfg.get('profile')}  ({cfg.get('buttons')} btn / {cfg.get('hats')} hat / {cfg.get('axes')})"
        )
        print(f"advertises : {name}   <-- pair with THIS")
        # A board that last ran on the rig only accepts the rig's host (`ALLOW`, host/hil/identity.py): open it to
        # any host, or this computer can't connect.
        ident = d.ident()
        if ident and ident["allow"]:
            d.set_allow([])
            print(f"accepted hosts were {', '.join(ident['allow'])}: now any host")
        print(f"stored bonds: {len(bonds)}{' ' + ', '.join(bonds) if bonds else ''}")

        if args.clear_bonds and bonds:
            cleared, remaining = d.clear_bonds()
            print(
                f"cleared {cleared} bond(s) on the board (remaining: {remaining}). "
                f"Also remove it on this computer:"
            )
            print(
                "  macOS: System Settings > Bluetooth > (i) next to the device > Forget This Device"
            )
            print("  Windows: Settings > Bluetooth & devices > device > Remove device")

        if args.forget:
            print()
            if not hostos.forget(name, d):
                print("forget failed; not pairing")
                return 1

        # A link isn't a pairing: an app's plain BLE connect (bleak) also makes CONN 1. Paired means a bond too.
        # --reconnect goes on regardless: after a re-flash the board reconnects by itself, still under the old
        # HID descriptor, and only the power-cycle below makes the Mac read the new one.
        if d.connected() and d.bonds() and not args.reconnect:
            peer = d.peer_info()
            print(f"\nalready connected: interval {peer['interval_ms']:.1f} ms, MTU {peer['mtu']}")
            if args.check:
                addr = board_addr(d)
                return hid_missing(name) if addr and hid_devices(addr) == 0 else 0
            return ensure_hid_device(name, d)

        if args.check:
            return 0

        if args.reconnect:
            print()
            linked = (
                d.connected() and d.bonds()
            )  # before: a blip during the attempt mustn't hide a failure
            if not hostos.reconnect(name, board_addr(d)) and linked:
                # Linked and bonded, so the wait below would call it paired: nothing was refreshed.
                print(
                    f"reconnect: no power-cycle, so {hostos.MACHINE} still has the old HID descriptor"
                )
                return 1

        auto_ok = False
        if args.auto:
            print()
            auto_ok = hostos.auto_pair(name, d, timeout=min(args.timeout, 90.0))
            if auto_ok:
                print(f"auto: {name!r} bonded; waiting for the HID link")

        if not auto_ok:
            print()
            print(f"Now pair '{name}' in your OS Bluetooth settings.")
            print("  Ignore 'HILpad esp32dev / esp32c3 / esp32s3'  -- that's the reference rig.")
            print(
                "  Ignore 'ESP32 BLE Gamepad'                    -- a board on stock library firmware."
            )
            print(
                f"  If '{name}' isn't listed: unplug/replug the board, or wait for the scan to refresh."
            )
            print()

        deadline = time.time() + args.timeout
        while time.time() < deadline:
            try:
                if d.connected() and d.bonds():
                    peer = d.peer_info()
                    print(
                        f"\npaired. interval {peer['interval_ms']:.1f} ms, latency {peer['latency']}, MTU {peer['mtu']}"
                    )
                    break
            except SerialError:
                pass
            left = int(deadline - time.time())
            print(f"\r  waiting for the bond... {left:3d}s  (CONN 0)", end="", flush=True)
            time.sleep(1.0)
        else:
            print("\n\ntimed out waiting for the bond.")
            return 1
        return ensure_hid_device(name, d)
    finally:
        d.close()


if __name__ == "__main__":
    sys.exit(main())
