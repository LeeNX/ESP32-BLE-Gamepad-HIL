"""Read the DUT's HID input reports straight off the bonded device (hidapi).

This is the raw-report path: it decodes the bytes the firmware sends over BLE
against the known per-profile report layout. It proves the firmware + HID
descriptor + BLE transport, end to end -- it does NOT test how the host OS's
input stack interprets the device (button -> key code, axis -> control). That
needs a native backend (IOKit HID / Windows Raw Input) and is a later step.

Report layout (from firmware/include/hil_profile.h + the golden descriptors):

    byte 0        report ID (RSIZE? reportId, = 3 for every current profile)
    byte 1..      buttons, one bit each, LSB = button 1, little-endian
    then          hat nibble (if HIL_HAT_COUNT), then each axis as int16 LE

Only the button field is decoded here for now; axes/hats join when their tests
land.
"""

import platform
import plistlib
import re
import shutil
import subprocess
import time

BUTTON_BYTE = 1


def board_addr(d):
    """The board's own BLE address as macOS's IORegistry and blueutil write it (aa-bb-cc-dd-ee-ff), from `ADDR?`
    (hil_runner since v0.10.0); None when the board doesn't give it, for whatever reason."""
    from hil.serialdev import SerialError

    try:
        r = d.command("ADDR?", prefixes=("ADDR", "ERR"))
    except SerialError:
        return None
    m = re.fullmatch(r"ADDR ([0-9a-fA-F:]{17})", r.strip())
    return m.group(1).lower().replace(":", "-") if m else None


def macos_hid_entries(addr):
    """macOS: the IORegistry entry IDs of the HID devices macOS made for the Bluetooth address `addr`
    (IOHIDUserDevice's DeviceAddress): what SDL, hidapi and GameController open. By address, so no other board
    counts, whatever it's named. None off macOS, or when ioreg can't be run or fails."""
    if platform.system() != "Darwin" or not shutil.which("ioreg"):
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


def hid_paths_for(addr):
    """The hidapi paths of the board's HID devices on macOS, by its address: hidapi's macOS path is
    DevSrvsID:<IORegistry entry ID>. A set of bytes, as hid.enumerate gives paths; None when it can't be told (no
    address, not macOS, ioreg failed)."""
    ids = macos_hid_entries(addr) if addr else None
    return None if ids is None else {f"DevSrvsID:{i}".encode() for i in ids}


def open_dut(hid, vid, pid, name):
    """Open the DUT's gamepad interface (usage page 1, usage 5) by its product string, which is the advertised name.

    Several bonded boards share the VID/PID, so the name picks ours. With no name match it falls back to the VID/PID
    only when exactly one such device is there (a host whose HID stack reports another product string). Raises
    OSError when it can't tell or can't open it."""
    pads = [e for e in hid.enumerate(vid, pid) if (e["usage_page"], e["usage"]) == (1, 5)] or list(
        hid.enumerate(vid, pid)
    )
    mine = [e for e in pads if e.get("product_string") == name]
    if len({e["path"] for e in mine}) > 1:
        raise OSError(
            f"more than one device named {name!r}: give each board its own name (NAME <text>)"
        )
    paths = {e["path"] for e in pads}
    if not mine and len(paths) > 1:
        names = sorted({e.get("product_string") or "?" for e in pads})
        raise OSError(
            f"{len(paths)} devices with this VID/PID ({', '.join(names)}), none named {name!r}"
        )
    h = hid.device()
    h.open_path((mine or pads)[0]["path"]) if pads else h.open(vid, pid)
    return h  # first byte after the report ID


def button_bytes(n_buttons):
    return (n_buttons + 7) // 8


def pressed_buttons(report, n_buttons):
    """Set of 1-based button numbers currently down in one input report."""
    if len(report) < BUTTON_BYTE + button_bytes(n_buttons):
        return set()
    field = int.from_bytes(report[BUTTON_BYTE : BUTTON_BYTE + button_bytes(n_buttons)], "little")
    return {i + 1 for i in range(n_buttons) if field & (1 << i)}


def drain(dev):
    """Discard any buffered reports."""
    while dev.read(64):
        pass


def read_after(dev, settle=0.15, window=0.25):
    """Wait `settle` for the report to arrive, then collect what's queued over
    `window`. Returns the list of reports (bytes), newest last."""
    time.sleep(settle)
    out = []
    end = time.time() + window
    while time.time() < end:
        r = dev.read(64)
        if r:
            out.append(bytes(r))
        else:
            time.sleep(0.005)
    return out
