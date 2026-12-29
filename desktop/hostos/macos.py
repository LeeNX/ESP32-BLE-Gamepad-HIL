"""macOS: blueutil for Bluetooth power and connects, ioreg for the HID devices and the idle time, caffeinate to stay
awake, and for pairing with no one at the screen bleak plus press-connect.applescript (Connect on macOS's dialog) and
forget-device.swift (Forget This Device in System Settings). The last two need Accessibility; see
docs/desktop/setup-macos.md, "Host checklist"."""

import asyncio
import pathlib
import plistlib
import re
import shutil
import subprocess
import sys
import time

from ._posix import lock, lock_child_kwargs  # noqa: F401 -- part of this module's API

NAME = "macos"
MACHINE = "the Mac"
CAN_AUTO_PAIR = CAN_FORGET = True
SHIP_METHOD = "rsync"

DESKTOP = pathlib.Path(__file__).resolve().parents[1]
CLICKER = DESKTOP / "press-connect.applescript"
FORGETTER = DESKTOP / "forget-device.swift"


def idle_seconds():
    """Seconds since the last keyboard/mouse/trackpad input (IOHIDSystem HIDIdleTime, ns); None if unreadable."""
    try:
        out = subprocess.run(
            ["ioreg", "-c", "IOHIDSystem", "-d", "4"], capture_output=True, text=True, timeout=10
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.search(r'"HIDIdleTime" = (\d+)', out)
    return int(m.group(1)) / 1e9 if m else None


class _Caffeinate:
    """`caffeinate -i` for as long as this process lives, or until stop()."""

    def __init__(self, pid):
        self.p = subprocess.Popen(["caffeinate", "-i", "-w", str(pid)])

    def stop(self):
        self.p.terminate()


def keep_awake():
    import os

    return _Caffeinate(os.getpid())


def _blueutil(*args):
    if not shutil.which("blueutil"):
        return None
    return subprocess.run(["blueutil", *args], capture_output=True, text=True)


def bluetooth_on():
    power = _blueutil("--power")
    if power is None:
        return None
    if power.stdout.strip() == "0":
        _blueutil("--power", "1")
        time.sleep(5)
        return True
    return False


def connect(name):
    """`blueutil --connect` by name. Its exit status means nothing (it says "Failed to connect" when it works): the
    caller polls the board's CONN? for the truth."""
    return "blueutil" if _blueutil("--connect", name) is not None else None


def hid_entries(addr):
    """The IORegistry entry IDs of the HID devices macOS made for the Bluetooth address `addr`
    (IOHIDUserDevice's DeviceAddress): what SDL, hidapi and GameController open. By address, so no other board
    counts, whatever it's named. None when ioreg can't be run or fails."""
    if not shutil.which("ioreg"):
        return None
    r = subprocess.run(
        ["ioreg", "-r", "-c", "IOHIDUserDevice", "-a"], capture_output=True, check=False
    )
    try:
        roots = plistlib.loads(r.stdout) if not r.returncode else None
    except Exception:  # noqa: BLE001 -- not a plist: as a failed ioreg
        roots = None
    if roots is None:
        return None
    return [
        n.get("IORegistryEntryID")
        for n in roots
        if isinstance(n, dict) and n.get("DeviceAddress") == addr
    ]


def hid_paths(addr):
    """hidapi's macOS path is DevSrvsID:<IORegistry entry ID>."""
    ids = hid_entries(addr) if addr else None
    return None if ids is None else {f"DevSrvsID:{i}".encode() for i in ids}


def share_hid():
    """hidapi opens a device for itself alone on macOS unless told not to, and the Python module has no call for that:
    ask the hidapi inside it. enumerate() first, because hid_init() sets exclusive again."""
    import ctypes

    import hid

    hid.enumerate(1, 1)
    try:
        lib = ctypes.CDLL(hid.__file__)
        lib.hid_darwin_set_open_exclusive(0)
        return lib.hid_darwin_get_open_exclusive() == 0
    except (OSError, AttributeError):  # hidapi before 0.12, or one linked from elsewhere
        return False


def bt_stack_rss_kb():
    """bluetoothd's resident memory in KiB (ps reads any process's RSS), or None."""
    try:
        pid = subprocess.run(
            ["pgrep", "-x", "bluetoothd"], capture_output=True, text=True, timeout=5
        ).stdout.split()
        if not pid:
            return None
        rss = subprocess.run(
            ["ps", "-o", "rss=", "-p", pid[0]], capture_output=True, text=True, timeout=5
        ).stdout.strip()
        return int(rss) if rss else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def paired(name):
    """macOS lists a paired device named `name` (blueutil; False without it)."""
    r = _blueutil("--paired")
    return r is not None and re.search(rf'paired, name: "{re.escape(name)}"', r.stdout) is not None


def reconnect(name, addr=None):
    """Bluetooth power-cycle + `blueutil --connect` the paired entry named `name`. Re-establishes and refreshes the
    bond + cached HID descriptor after a firmware/profile change -- the case where the OS otherwise clings to a stale
    device. A never-before-paired board still needs one pairing (blueutil can't scan for BLE). Returns True once
    Bluetooth went off and on again."""
    if not shutil.which("blueutil"):
        print("  (--reconnect needs `brew install blueutil`)")
        return False
    listed = subprocess.run(["blueutil", "--paired"], capture_output=True, text=True).stdout
    if addr:  # the board's own address (ADDR?): no other board, same name or not, can be picked
        if not re.search(rf"address: {re.escape(addr)},", listed, re.I):
            print(f"  blueutil: {addr} ({name!r}) isn't paired with this Mac")
            return False
    else:
        m = re.search(rf'address: ([0-9a-fA-F:-]+),[^\n]*name: "{re.escape(name)}"', listed)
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


def _forget_tool():
    """forget-device.swift compiled into desktop/.cache/ (again when the source is newer); None without swiftc. The
    compiled binary's path is what Accessibility was granted to: keep it where it is."""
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


def forget(name, d):
    """Forget `name` on this Mac. While it runs the board bans the connected host (this Mac), which drops the link and
    the board's side of the bond and keeps the Mac from reconnecting; the ban is lifted afterwards. Returns True once
    macOS no longer lists the board as paired."""
    # Imported here: hilgui imports hostos before pyserial may be installed.
    from hil.serialdev import SerialError

    # Without blueutil, the tool's own check (its exit 4).
    if shutil.which("blueutil") and not paired(name):
        print(f"forget: {name!r} isn't paired with this Mac")
        return True
    exe = _forget_tool()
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


def auto_pair(name, d, timeout=60.0):
    """Pair with no one at the screen. bleak's connect raises the "Connection Request from: <name>" dialog;
    press-connect.applescript, running alongside, presses Connect on it. Then the system HID link carries on by
    itself. Returns True once the board reports a link and either a bond it didn't have before or macOS lists the
    board as paired (a re-pairing replaces a stale bond under the same address). A bond for another host, or
    bleak's own unpaired link, isn't this pairing."""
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
                    ok = new or await loop.run_in_executor(None, paired, name)
                    if ok and await loop.run_in_executor(None, d.connected):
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


def run_ble(coro):
    return asyncio.run(coro)
