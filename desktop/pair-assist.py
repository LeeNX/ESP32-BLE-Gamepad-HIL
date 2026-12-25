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
for this Python and Accessibility for the program running osascript (see README "Unattended macOS runs").

--forget (macOS) removes the board from this Mac with forget-device.swift (System Settings > Bluetooth > (i) >
Forget This Device, pressed through Accessibility -- blueutil --unpair does nothing on current macOS). The board
bans this Mac while it happens, so the Mac can't reconnect mid-Forget and the board drops its side of the bond too;
the ban is lifted afterwards. Needs Xcode's command line tools (swiftc), Accessibility as for --auto, an unlocked
screen and the Settings window on the current Space.

On macOS a bonded link isn't the end: macOS can hold a fresh bond and still make no HID device for it (seen with
sinput boards after --auto), so SDL and hidapi see nothing. Once bonded, pair-assist checks for the board's
HID device (ioreg: the one macOS made for its Bluetooth address, `ADDR?`) and power-cycles and reconnects, as --reconnect does, up to 3 times until it's there. Exit 3:
bonded, but still no HID device; exit 4: no HID device and the reconnect couldn't run (no blueutil, say). None of this needs the screen: only --forget and --auto do.

Falls back to $HIL_PORT for --port.
"""

import argparse
import os
import pathlib
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "host"))
from hil.serialdev import SerialDev, SerialError  # noqa: E402


def macos_reconnect(name):
    """macOS: Bluetooth power-cycle + `blueutil --connect` the paired entry
    named `name`. Re-establishes and refreshes the bond + cached HID descriptor
    after a firmware/profile change -- the case where the OS otherwise clings to
    a stale device. A never-before-paired board still needs one manual pair in
    System Settings (blueutil can't scan for BLE). Returns True once Bluetooth went off and on again.
    """
    if platform.system() != "Darwin" or not shutil.which("blueutil"):
        print("  (--reconnect needs macOS + `brew install blueutil`)")
        return False
    paired = subprocess.run(["blueutil", "--paired"], capture_output=True, text=True).stdout
    m = re.search(rf'address: ([0-9a-fA-F:-]+),[^\n]*name: "{re.escape(name)}"', paired)
    if not m:
        print(f"  blueutil: nothing paired as {name!r} yet -- pair it once in System Settings")
        return False
    addr = m.group(1)
    print(f"  blueutil: Bluetooth off/on + reconnect {addr} ...")
    off = subprocess.run(["blueutil", "--power", "0"], check=False).returncode
    if off:  # (--connect's own exit status means nothing, see below; the power-cycle's does)
        print(f"  blueutil: couldn't turn Bluetooth off (rc={off}): no power-cycle")
        return False
    time.sleep(3)
    for _ in range(3):  # never leave the Mac with Bluetooth off
        on = subprocess.run(["blueutil", "--power", "1"], check=False).returncode
        if not on:
            break
        time.sleep(2)
    else:
        sys.exit(
            f"!! Bluetooth is off and `blueutil --power 1` failed (rc={on}): turn it on by hand"
        )
    time.sleep(4)
    # prints "Failed to connect" even when it works -- the board's Just Works
    # agent completes the bond a moment later; poll CONN? for the truth.
    subprocess.run(["blueutil", "--connect", addr], capture_output=True, check=False)
    time.sleep(3)
    return True


def board_addr(d):
    """The board's own BLE address as macOS's IORegistry writes it (aa-bb-cc-dd-ee-ff), from `ADDR?`; None if the
    firmware doesn't answer it."""
    try:
        r = d.command("ADDR?", prefixes=("ADDR", "ERR"))
    except SerialError:
        return None
    m = re.fullmatch(r"ADDR ([0-9a-fA-F:]{17})", r.strip())
    return m.group(1).lower().replace(":", "-") if m else None


def macos_hid_devices(name, addr=None):
    """macOS: how many HID devices there are for this board (what SDL, hidapi and GameController open). With its
    address: the IOHIDUserDevices macOS made for that Bluetooth address, so no other board counts. Without it (firmware
    with no `ADDR?`): IOHIDDevices whose Product is `name`, counted by PhysicalDeviceUniqueID (one board shows as
    several nested entries). None off macOS, or when ioreg can't be run or fails: nothing to check there (no
    power-cycles on a failed lookup)."""
    if platform.system() != "Darwin" or not shutil.which("ioreg"):
        return None
    cls = "IOHIDUserDevice" if addr else "IOHIDDevice"
    r = subprocess.run(["ioreg", "-r", "-c", cls, "-a"], capture_output=True, check=False)
    try:
        roots = plistlib.loads(r.stdout) if not r.returncode else None
    except Exception:  # noqa: BLE001 -- not a plist: as a failed ioreg
        roots = None
    if roots is None:
        print(
            f"  ioreg gave no device list (rc={r.returncode}): can't check for the HID device, not checking"
        )
        return None
    if addr:
        return sum(1 for n in roots if isinstance(n, dict) and n.get("DeviceAddress") == addr)
    ids, todo = set(), list(roots)
    while todo:
        n = todo.pop()
        if isinstance(n, dict):
            if n.get("Product") == name:
                ids.add(n.get("PhysicalDeviceUniqueID") or id(n))
            todo.extend(n.get("IORegistryEntryChildren", []))
    return len(ids)


def wait_hid_device(name, addr=None, timeout=10.0):
    """Poll for macOS's HID device for `name`: it shows up a few seconds after the link. macos_hid_devices' count
    once it's not 0, else 0 after `timeout`."""
    deadline = time.time() + timeout
    while True:
        n = macos_hid_devices(name, addr)
        if n != 0 or time.time() >= deadline:
            return n
        time.sleep(1.0)


def hid_ambiguous(name, n):
    print(
        f"!! {n} HID devices on this Mac are named {name!r}: can't tell which is this board's. Give it a unique "
        "name (NAME <text>) and pair again"
    )
    return EXIT_NO_HID


# A bonded link isn't enough on macOS: after a fresh pair (--auto's bleak connect, or a Forget and re-pair) macOS
# can hold the link and the bond yet make no HID device for it, so SDL and hidapi see nothing. Seen with every
# sinput build on macOS 27.3 (2026-12-25), not with `default`. A later reconnect makes it; it took one or two.
HID_RECONNECTS = 3
EXIT_NO_HID = 3  # bonded, but no HID device after the reconnects (unattended.py knows these two)
EXIT_NO_RECONNECT = 4  # bonded, no HID device, and the reconnect couldn't run


def ensure_hid_device(name, d):
    """macOS: make sure the bonded board has its HID device, power-cycling and reconnecting (macos_reconnect) up to
    HID_RECONNECTS times when it hasn't. Returns main's exit code: 0 once it's there, EXIT_NO_HID when the reconnects
    ran and it never came, EXIT_NO_RECONNECT when a reconnect couldn't even run (no blueutil, not listed by name,
    Bluetooth wouldn't turn off)."""
    addr = board_addr(d)
    n = wait_hid_device(name, addr)
    if n is None or n == 1:
        return 0
    if n > 1:
        return hid_ambiguous(name, n)
    for i in range(1, HID_RECONNECTS + 1):
        print(f"\nmacOS made no HID device for {name!r}: reconnect {i}/{HID_RECONNECTS}")
        if not macos_reconnect(name):
            print(
                f"!! bonded, but macOS has no HID device for {name!r} and the reconnect couldn't run (see above): "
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
        n = wait_hid_device(name, addr)
        if n is None or n == 1:
            return 0
        if n > 1:
            return hid_ambiguous(name, n)
    return hid_missing(name)


CLICKER = pathlib.Path(__file__).resolve().with_name("press-connect.applescript")
FORGETTER = pathlib.Path(__file__).resolve().with_name("forget-device.swift")


def forget_tool():
    """forget-device.swift compiled into .cache/ (again when the source is newer); None without swiftc."""
    exe = FORGETTER.with_name(".cache") / "forget-device"
    if exe.exists() and exe.stat().st_mtime >= FORGETTER.stat().st_mtime:
        return exe
    if not shutil.which("swiftc"):
        print("  (--forget needs swiftc: xcode-select --install)")
        return None
    exe.parent.mkdir(exist_ok=True)
    r = subprocess.run(
        ["swiftc", "-O", "-o", str(exe), str(FORGETTER)], capture_output=True, text=True
    )
    if r.returncode != 0:
        print(f"  swiftc failed:\n{r.stderr.strip()}")
        return None
    return exe


def macos_forget(name, d):
    """macOS: Forget `name` on this Mac. While it runs the board bans the connected host (this Mac), which drops
    the link and the board's side of the bond and keeps the Mac from reconnecting; the ban is lifted afterwards.
    Returns True once macOS no longer lists the board as paired."""
    if platform.system() != "Darwin":
        print("  (--forget is macOS only)")
        return False
    if shutil.which("blueutil") and not macos_paired(
        name
    ):  # without blueutil, the tool's own check (exit 4)
        print(f"forget: {name!r} isn't paired with this Mac")
        return True
    exe = forget_tool()
    if exe is None:
        return False
    added = []
    try:
        if d.connected():
            try:
                before = set((d.ident() or {}).get("ban") or [])
                added = sorted(set(d.ban("CURRENT")) - before)
            except SerialError as e:  # firmware without BAN: Forget anyway
                print(f"  (board can't ban: {e})")
            end = time.time() + 10
            while d.connected() and time.time() < end:
                time.sleep(0.5)
        r = subprocess.run([str(exe), name], capture_output=True, text=True)
        out = (r.stdout + r.stderr).strip()
        print("\n".join(f"  forget: {line}" for line in out.splitlines()))
        if r.returncode == 3:
            print("  give Accessibility to this terminal/editor (or the launchd agent's binary)")
        return r.returncode in (0, 4)  # 4: not paired, nothing to forget
    finally:
        for a in added:
            try:
                d.unban(a)
            except SerialError as e:  # don't hide the Forget's result; say what's still banned
                print(
                    f"  !! couldn't lift the ban on {a} ({e}): send UNBAN {a} to the board, or BAN? to check"
                )


def macos_paired(name):
    """macOS lists a paired device named `name` (blueutil; False without it)."""
    if not shutil.which("blueutil"):
        return False
    paired = subprocess.run(["blueutil", "--paired"], capture_output=True, text=True).stdout
    return re.search(rf'paired, name: "{re.escape(name)}"', paired) is not None


def macos_auto_pair(name, d, timeout=60.0):
    """macOS: pair with no one at the screen. bleak's connect raises the "Connection Request from: <name>" dialog;
    press-connect.applescript, running alongside, presses Connect on it. Then the system HID link carries on by
    itself. Returns True once the board reports a link and either a bond it didn't have before or macOS lists the
    board as paired (a re-pairing replaces a stale bond under the same address). A bond for another host, or
    bleak's own unpaired link, isn't this pairing."""
    if platform.system() != "Darwin":
        print("  (--auto is macOS only)")
        return False
    try:
        import asyncio

        from bleak import BleakClient, BleakScanner
    except ImportError:
        print("  (--auto needs bleak: pip install bleak)")
        return False

    clicker = subprocess.Popen(
        ["osascript", str(CLICKER), name, str(int(timeout))],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    async def connect_until_bonded():
        loop = asyncio.get_running_loop()
        try:  # the scan too: Bluetooth off or no Bluetooth access fails here, not at the connect
            dev = await BleakScanner.find_device_by_name(name, timeout=20)
            if dev is None:
                print(f"  bleak: {name!r} not advertising")
                return False
            before = set(await loop.run_in_executor(None, d.bonds))
            async with BleakClient(dev, timeout=20):
                print("  bleak: connected; waiting for the pairing dialog to be answered ...")
                end = time.time() + timeout
                while time.time() < end:
                    await asyncio.sleep(1)
                    new = set(await loop.run_in_executor(None, d.bonds)) - before
                    paired = new or await loop.run_in_executor(None, macos_paired, name)
                    if paired and await loop.run_in_executor(None, d.connected):
                        await asyncio.sleep(3)  # let macOS finish setting up the HID link
                        return True
        except Exception as e:  # bleak raises BleakError and OS-specific errors
            print(f"  bleak: {e}")
            if "Peer removed pairing information" in str(e):
                print(
                    "  macOS still has keys for an old bond the board dropped: Forget the device in System Settings"
                    " > Bluetooth (while it's disconnected), then run --auto again"
                )
        return False

    try:
        ok = asyncio.run(connect_until_bonded())
    finally:
        if clicker.poll() is None:
            clicker.terminate()
        out = (clicker.communicate()[0] or "").strip()
    if "not allowed assistive access" in out:
        print(
            "  clicker: no Accessibility access -- System Settings > Privacy & Security > Accessibility,"
            " for this terminal (or /usr/bin/osascript under launchd)"
        )
    elif out:
        print(f"  clicker: {out}")
    return ok


def hid_missing(name):
    print(
        f"!! bonded, but macOS has no HID device for {name!r}: SDL and hidapi won't see it. "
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
            if not macos_forget(name, d):
                print("forget failed; not pairing")
                return 1

        # A link isn't a pairing: an app's plain BLE connect (bleak) also makes CONN 1. Paired means a bond too.
        # --reconnect goes on regardless: after a re-flash the board reconnects by itself, still under the old
        # HID descriptor, and only the power-cycle below makes the Mac read the new one.
        if d.connected() and d.bonds() and not args.reconnect:
            peer = d.peer_info()
            print(f"\nalready connected: interval {peer['interval_ms']:.1f} ms, MTU {peer['mtu']}")
            if args.check:
                n = macos_hid_devices(name, board_addr(d))
                return (
                    0 if n is None or n == 1 else hid_ambiguous(name, n) if n else hid_missing(name)
                )
            return ensure_hid_device(name, d)

        if args.check:
            return 0

        if args.reconnect:
            print()
            linked = (
                d.connected() and d.bonds()
            )  # before: a blip during the attempt mustn't hide a failure
            if not macos_reconnect(name) and linked:
                # Linked and bonded, so the wait below would call it paired: nothing was refreshed.
                print("reconnect: no power-cycle, so the Mac still has the old HID descriptor")
                return 1

        auto_ok = False
        if args.auto:
            print()
            auto_ok = macos_auto_pair(name, d, timeout=min(args.timeout, 90.0))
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
