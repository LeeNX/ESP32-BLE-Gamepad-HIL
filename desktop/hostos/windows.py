"""Windows: so far only what needs no pairing work. First run on a PC on 2026-12-27 (docs/desktop/setup-windows.md).

Known: idle time (GetLastInputInfo), staying awake (SetThreadExecutionState), the run lock (msvcrt), bleak on a
thread of its own (run_ble), the board's HID devices by its address (hid_paths: Windows puts the address in the
device path). A bonded BLE HID device reconnects by itself on Windows, so there is no connect step. Still to do:
pairing with no one at the screen (WinRT DeviceInformation.Pairing can pair from code, with no dialog to press) and removing
it (UnpairAsync), and Bluetooth power (WinRT Radio).

GetLastInputInfo reads the input of the calling process's own session: under SSH that isn't the console, so the idle
time reads as long however busy the console is. Run unattended starts in the signed-in user's session (a scheduled
task set to run only when that user is logged on), not over SSH.
"""

import asyncio
import ctypes
import msvcrt
import threading

from ._unsupported import (  # noqa: F401 -- part of this module's API
    auto_pair,
    bluetooth_on,
    bt_stack_rss_kb,
    connect,
    forget,
    paired,
    reconnect,
)

NAME = "windows"
MACHINE = "this PC"
CAN_AUTO_PAIR = CAN_FORGET = False  # WinRT pairing: to do
SHIP_METHOD = "tar"  # no rsync on Windows; ssh and Python are there

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


class _LastInputInfo(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]


def idle_seconds():
    """Seconds since this session's last keyboard/mouse input; None if unreadable."""
    info = _LastInputInfo(cbSize=ctypes.sizeof(_LastInputInfo))
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
        return None
    # Both are 32-bit millisecond counters: the difference wraps with them.
    now = ctypes.windll.kernel32.GetTickCount() & 0xFFFFFFFF
    return ((now - info.dwTime) & 0xFFFFFFFF) / 1000


class _Awake:
    """Keeps the system from sleeping until stop(); per thread, so stop() from the thread that started it."""

    def __init__(self):
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)

    def stop(self):
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)


def share_hid():
    return True  # hidapi always shares here


def keep_awake():
    return _Awake()


def lock(f):
    try:
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        return False
    return True


def lock_child_kwargs(f):
    # No pass_fds on Windows: a child that outlives a killed parent doesn't keep the lock.
    return {}


def hid_entries(addr):
    """The hidapi paths (bytes) of the HID devices Windows made for the Bluetooth address `addr`
    (aa-bb-cc-dd-ee-ff): a BLE HID device's path holds the address as 12 hex digits, e.g.
    \\\\?\\HID#{00001812-...}_Dev_VID&011d34_PID&8010_REV&0110_983dae522d9a#9&...#{...}. By address, so no other
    board counts, whatever it's named. None when hidapi isn't there."""
    try:
        import hid
    except ImportError:
        return None
    if not addr:
        return None
    key = "_" + addr.replace("-", "").replace(":", "").lower()
    return sorted(
        {
            e["path"]
            for e in hid.enumerate()
            if isinstance(e.get("path"), bytes)
            and (
                key + "#" in e["path"].decode(errors="replace").lower()
                or key + "&" in e["path"].decode(errors="replace").lower()
            )
        }
    )


def hid_paths(addr):
    """The hidapi paths of those devices, as a set of bytes; None if it can't be told."""
    entries = hid_entries(addr)
    return None if entries is None else set(entries)


def run_ble(coro):
    """asyncio.run(coro) on a thread of its own. bleak's WinRT callbacks never arrive on a thread whose COM apartment
    is single-threaded (STA), and starting SDL (pygame) makes the main thread one: every bleak call after an -m sdl
    test then failed with "Thread is configured for Windows GUI but callbacks are not working". A new thread has no
    apartment yet, and bleak makes it a multithreaded one."""
    out = {}

    def run():
        try:
            out["value"] = asyncio.run(coro)
        except BaseException as e:  # handed to the caller's thread below
            out["error"] = e

    t = threading.Thread(target=run, name="bleak", daemon=True)
    t.start()
    t.join()
    if "error" in out:
        raise out["error"]
    return out["value"]
