# What differs by OS: `desktop/hostos/`

Part of the [desktop tester](../../desktop/README.md) docs. Commands run from `desktop/` unless a step says otherwise.

For anyone porting the desktop tester to another host OS, or changing what it does on one.

The tests, the soak and the serial protocol are the same on every host: they read the board through hidapi, SDL and
bleak, which each have their own per-OS backend. What the desktop tester has to do for itself is in `hostos/`, one
module per OS (`macos.py`, `windows.py`, and `other.py` for Linux, where only CI imports desktop/), picked at import:

| `hostos.` | macOS | Windows |
|---|---|---|
| `idle_seconds()` | ioreg HIDIdleTime | GetLastInputInfo (this session's input: not the console's under SSH) |
| `keep_awake()` | `caffeinate -i` | SetThreadExecutionState |
| `lock(f)` | flock, passed on to the pytest child | msvcrt, not passed on |
| `bluetooth_on()`, `connect(name)` | blueutil | — (a bonded HID device reconnects by itself) |
| `hid_entries(addr)`, `hid_paths(addr)` | ioreg, by `ADDR?`'s address | — (to do: the address is in the device path) |
| `bt_stack_rss_kb()` | bluetoothd's RSS | — |
| `paired`, `reconnect`, `forget`, `auto_pair` | blueutil, `forget-device.swift`, bleak + `press-connect.applescript` | — (to do: WinRT pairing, which needs no dialog) |

A new host is a new module there; the suite, the soak, `unattended.py` and `pair-assist.py` run no OS tool of their
own. The OS checks left outside are `observe.py` (it records which OS ran) and `sdlgamepad.py`'s SDL setting for macOS
27. Where the table has `—`, the lookups (`hid_entries`, `hid_paths`, `bluetooth_on`, `connect`) return None, which
callers take as "can't tell": no HID check, no connect step. The soak doesn't run where `hid_paths` gives nothing,
because it can't tell which device is the board's. `forget` and `auto_pair` return False there, which is a failure:
`hostos.CAN_FORGET` and `CAN_AUTO_PAIR` say whether to try. Where they're False, `pair-assist.py` refuses `--forget`
and `--auto` before touching the board, and `unattended.py` never clears the board's bonds: a board with no link
waits for a person to pair it in the OS's Bluetooth settings. The launchd agent
(`unattended/install-agent.sh`) and HIL Desktop (`hilgui.py`) are macOS only for now.
