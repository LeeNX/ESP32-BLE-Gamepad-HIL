# Pairing a board with the desktop host

Part of the [desktop tester](../../desktop/README.md) docs. Commands run from `desktop/` unless a step says otherwise.

The serial-only tests need no pairing. Everything else (`-m sdl`, `hid`, `latency`, `gatt`, `sinput`, `unity`, the
soak) needs the board bonded to this computer once.

macOS and Windows hand a bonded BLE-HID device to the OS HID stack — an app
can't cleanly initiate the bond. So pair **once, by hand**. `pair-assist.py`
reads the board over serial and tells you exactly which entry to click, then
waits for the firmware to see the link (`CONN?` — no host BLE API):

```bash
.venv/bin/python pair-assist.py --port=/dev/cu.usbserial-110
.venv/bin/python pair-assist.py --port=/dev/cu.usbserial-110 --clear-bonds  # if it won't pair clean
.venv/bin/python pair-assist.py --port=/dev/cu.usbserial-110 --reconnect    # macOS: after a re-flash
.venv/bin/python pair-assist.py --port=/dev/cu.usbserial-110 --auto         # macOS: pair with no clicks
.venv/bin/python pair-assist.py --port=/dev/cu.usbserial-110 --forget --auto  # macOS: Forget (names starting HIL), then pair
.venv/bin/python pair-assist.py --port=/dev/cu.usbserial-110 --check        # just show state
```

- **First pair** — **macOS**: System Settings ▸ Bluetooth ▸ *Connect* next to
  the name `pair-assist.py` prints. **Windows**: Settings ▸ Bluetooth & devices
  ▸ Add device. (`blueutil` can't do the *first* BLE pair: `blueutil --pair`
  pages over classic Bluetooth and gets "Page Timeout".)
- **First pair with no clicks (macOS)** — `--auto`. bleak connects to the board,
  which makes macOS show "Connection Request from: <name>", and
  `press-connect.applescript` presses **Connect** on that dialog (its window title
  must match the board's name exactly, so it never accepts another device).
  One-time setup: Bluetooth access for the venv Python (asked on first use), and
  **Accessibility** for whatever runs `osascript` (System Settings ▸ Privacy &
  Security ▸ Accessibility: your terminal or editor, or `/usr/bin/osascript` for
  a launchd job). Tested on macOS 27.2.1 with an ESP32-C3: paired 1 s after the
  connect.
- **The Mac keeps a bond the board dropped.** After `--clear-bonds` (or a wipe),
  every connect fails with "Peer removed pairing information" until you
  **Forget This Device** on the Mac, while the board is disconnected (a Forget
  while connected doesn't stick). `blueutil --unpair` doesn't remove it.
  `pair-assist.py --forget --auto` does both and re-pairs with no clicks (below).
- **Forget from a script (macOS):** `pair-assist.py --forget` runs
  `forget-device.swift`. That presses the (i) button on the board's row in
  System Settings ▸ Bluetooth, then **Forget This Device…**, then the
  confirmation, through the Accessibility API. Only names starting with `HIL`
  are accepted. Meanwhile the board bans the connected host (`BAN CURRENT`), so
  the Mac can't reconnect mid-Forget and the board drops its side of the bond
  too. The ban is lifted afterwards. Add `--auto` to pair again straight after.
  It needs `swiftc` (Xcode command line tools; compiled once into
  `desktop/.cache/`), the same Accessibility grant as `--auto`, an unlocked
  screen, and the Settings window on the current Space (Accessibility can't see
  another Space's windows). On macOS 27 the info sheet's buttons are labelled
  only in `AXDescription`, which System Events and JXA don't return, hence
  Swift rather than AppleScript. The pane keeps listing the row for a while
  after a Forget, so success is checked against the system's paired list
  (IOBluetooth, as `blueutil --paired`). Tested 2026-12-15, macOS 27.2.1,
  esp32dev: forgotten, re-paired and bonded again with no clicks.
  `swift forget-device.swift --list` prints the pane's rows.
- **After a re-flash that changes the profile** the OS clings to the old bond +
  cached HID descriptor (SDL shows the wrong button/hat count, no input flows).
  On macOS, `--reconnect` fixes it without the GUI: `brew install blueutil`,
  then `pair-assist.py --reconnect` power-cycles Bluetooth and reconnects the
  paired entry — the board's Just Works agent re-bonds with the fresh
  descriptor. (`blueutil --connect` prints `Failed to connect` even when it
  works; `--reconnect` polls `CONN?` for the truth.)

**"I don't see my board, only `ESP32 BLE Gamepad` / `HILpad …`"** —

- `HILpad esp32dev / esp32c3 / esp32s3` is the **reference rig** (a separate Pi
  with its own boards). Not yours.
- `ESP32 BLE Gamepad` is the **library's default name** — a board running stock
  `ESP32-BLE-Gamepad` firmware, *not* `hil_runner`. If that's your board, it
  isn't flashed: `pair-assist.py --check` will say `is not running hil_runner`,
  or `ID?` won't start with `ID hil_runner`.
- A **stale bond** (your board was paired earlier, as a different name/profile)
  makes the host show the old entry and skip a fresh pair. `pair-assist.py
  --clear-bonds` wipes it on the board (`CLEARBONDS`); then **Forget This
  Device** host-side too, and pair again.
- Confirm what your board actually advertises: `NAME?` over serial, or
  `python -m serial.tools.miniterm <port> 115200`.

`test_peer_info_when_connected` skips when the board isn't bonded.
