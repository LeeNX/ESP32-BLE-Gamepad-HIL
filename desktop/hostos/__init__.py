"""What differs between the desktop hosts, behind one set of names: the suite, the soak, unattended.py and
pair-assist.py call these, and only the module for the OS they run on says how. Everything else in desktop/ (the
tests, the soak cycle, the serial protocol, hidapi, SDL, bleak) is the same on every host.

    NAME                 the host OS in a soak lane (<host>/<NAME>/<board>): "macos", "windows", else sys.platform
    MACHINE              how messages name this computer ("the Mac", "this PC")
    CAN_AUTO_PAIR        auto_pair can pair here (else a person pairs in the OS's Bluetooth settings)
    CAN_FORGET           forget can remove a pairing here: without it, never clear the board's bonds expecting a
                         re-pair, because the OS keeps its side
    SHIP_METHOD          how unattended.py ships results: "rsync" over ssh, or "tar" (a tar stream through ssh, to
                         tester/receive-results.py at the far end) where there's no rsync
    idle_seconds()       seconds since the last keyboard/mouse input, or None if it can't be read
    keep_awake()         keep the computer from sleeping until .stop() is called on what it returns
    bluetooth_on()       turn Bluetooth on if it's off; True if it had to; None if it can't be told
    connect(name)        ask the OS to connect the paired board `name`: the tool's name if it asked, None if it can't
    hid_entries(addr)    the OS's HID devices for the Bluetooth address `addr` (aa-bb-cc-dd-ee-ff): a list, None if
                         it can't be told
    hid_paths(addr)      the hidapi paths of those devices (a set of bytes), None if it can't be told
    share_hid()          let other programs read the devices hidapi opens from here on in this process: False if this
                         hidapi can't (nothing to do where it always shares)
    bt_stack_rss_kb()    the OS Bluetooth stack's resident memory in KiB, or None
    lock(f)              take an exclusive lock on the open file `f` without waiting: True if taken
    lock_child_kwargs(f) subprocess.run keyword arguments that hand the lock on to a child, where the OS can
    paired(name)         the OS lists a paired device named `name` (False if it can't be told)
    reconnect(name, addr) Bluetooth off/on and a connect to the paired board, so the OS reads its HID descriptor
                         again: True once Bluetooth went off and on
    forget(name, d)      remove the board from the OS's paired devices (`d`: its SerialDev): True once gone
    auto_pair(name, d, timeout) pair with no one at the screen: True once bonded
    run_ble(coro)        run a bleak coroutine to the end and return its result (asyncio.run, where bleak's
                         callbacks reach it): every bleak call in desktop/ goes through this

A function a host can't do yet says so (prints why, or returns None/False): the caller decides what that means.
False from forget or auto_pair is a failure, so check CAN_FORGET / CAN_AUTO_PAIR before choosing that path.
macos.py is the one in use; windows.py has what is known to work on Windows without a pairing and is otherwise a
placeholder; other.py (Linux, CI's collect job) does nothing.
"""

import sys

if sys.platform == "darwin":
    from . import macos as current
elif sys.platform == "win32":
    from . import windows as current
else:
    from . import other as current

NAME = current.NAME
MACHINE = current.MACHINE
CAN_AUTO_PAIR = current.CAN_AUTO_PAIR
CAN_FORGET = current.CAN_FORGET
SHIP_METHOD = current.SHIP_METHOD
idle_seconds = current.idle_seconds
keep_awake = current.keep_awake
bluetooth_on = current.bluetooth_on
connect = current.connect
hid_entries = current.hid_entries
hid_paths = current.hid_paths
share_hid = current.share_hid
bt_stack_rss_kb = current.bt_stack_rss_kb
lock = current.lock
lock_child_kwargs = current.lock_child_kwargs
paired = current.paired
reconnect = current.reconnect
forget = current.forget
auto_pair = current.auto_pair
run_ble = current.run_ble
