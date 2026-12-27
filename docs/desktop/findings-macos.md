# Findings on macOS

Part of the [desktop tester](../../desktop/README.md) docs. Commands run from `desktop/` unless a step says otherwise.

What the Mac showed that the Linux rig doesn't, or that a reader of the suite would otherwise have to find again.
Dated where it was measured; newer macOS or library versions may differ.

## Feature Report and GATT on macOS

- **Feature Report round trip** (`-m hid`, `tests/test_feature_report.py`, ported from
  [`host/tests/test_feature_report.py`](../../host/tests/test_feature_report.py) with hidapi's get/send_feature_report standing in for the rig's hidraw
  ioctls): the rig's strict-xfail last-byte truncation does *not* reproduce here. The full length round-trips clean
  on macOS's native HID stack, so that one is a Linux/hidraw (or BlueZ) transport quirk, not a firmware bug.
  `specials` profile only (no Feature Report on `local`). hidapi documents the report ID as the reply's first byte, but
  here the reply was the bare 16-byte payload (2026-12-27, macOS 27.3, hidapi 0.15.0, C3); the test takes either.
- **GATT reads** (`-m gatt`, `gatt.py`, bleak over CoreBluetooth): Device Info, PnP and Battery read fine even on an
  already-bonded, HID-owned device, but the HID service itself (0x1812: Feature/Input/Output Report) is *not*
  exposed to a generic GATT client. macOS hands that one service to its own Bluetooth HID stack once a HID-class
  peripheral connects; non-HID services stay reachable. `test_hid_service_not_reachable_via_gatt` pins it. Use
  Feature Report get/set (`-m hid`) for that characteristic instead: it goes through the OS's native HID API, which
  *can* reach it.

## What macOS/SDL does differently from the Linux rig

- **All hats work** — SDL surfaces every hat (the rig's evdev only ever makes
  `ABS_HAT0`). But the library still emits the hat fields **reversed**, so
  firmware hat `h` is SDL hat `n_hats − h`. `test_hats.py` pins that.
- **8 axis slots** — SDL reports `get_numaxes() == 8` on `default` and each
  responds to its firmware axis (Linux collapses the second bare
  `Usage(Slider)`, `s2`, a strict xfail on the rig).
- **Buttons**: SDL exposes all 64 on `default`, one-to-one — no ~79-code
  ceiling like the Linux gamepad keycode block.
- **Special buttons**: SDL adds one button per special after the numbered ones, except `menu` (Generic Desktop 0x86,
  System App Menu), which it doesn't show: `specials` is 16 + 7 = 23 buttons (2026-12-27, SDL 2.32.10).
  `test_buttons.py` pins that.
- **`sinput` through SDL2** (pygame, no SInput driver): SInput's 32-bit button field as 32 plain buttons in SInput's
  order (`host/hil/sinput_bits.py`), the d-pad among them, 6 axes and no hat. SDL3 is what decodes it (`-m sinput`).
- **One opener at a time on `sinput`**: while Python's hidapi has the board open, SDL3's SInput driver opens nothing
  (2026-12-27), so the suite closes its raw HID device before the `-m sinput` tests.
- SDL normalises any HID logical range to `[−1.0, +1.0]`.

So SDL is a *cleaner* view than evdev here. A raw `pyobjc-IOKit` backend would
only be needed to observe something SDL's remapping hides — none found yet.

**This is macOS-specific, not "SDL in general" — SDL on the Linux rig itself
inherits evdev's limits.** SDL's Linux joystick backend is built *on* evdev
(unlike macOS's IOKit backend, which talks to the HID transport more
directly), so running SDL on the rig doesn't recover what evdev already
dropped. Confirmed via `host/hil/sdlreport.py` / `host/tests/test_sdl_report.py`
against the real rig (`default` profile, 64 buttons / 8 axes / 4 hats
declared): SDL there sees **22 buttons, 2 axes, 0 hats** — same ceiling as
raw evdev, not the rig's real HID report. It does still resolve
`SDL_IsGameController() == true` with an auto-generated mapping, so a
Linux/SDL app at least gets *a* working GameController, just a smaller one
than the actual descriptor. This gap (and the rumble finding below) is the
concrete case for the SInput profile (`docs/TODO.md`) — a report format
chosen so a generic OS/SDL consumer doesn't have to guess-map around it.

**On macOS it's SDL that reads the gamepad, not macOS.** macOS's own game
controller support (Apple's GameController framework) claims the board on
macOS 27 and then shows nothing ([macos-sdl.md](../macos-sdl.md)). SDL reads
the HID device itself instead: through its IOKit HID backend for a generic
descriptor such as `default` (with `SDL_JOYSTICK_MFI=0`), and through its
**HIDAPI** SInput driver for the `sinput` profile, which SDL claims before
GameController is asked. So what a game gets here depends on the game reading
the HID device itself, as SDL does. A command-line client of macOS's own
gamepad API (GameController) got no input from this board on macOS 27; whether a
foreground `.app` does is untested ([macos-sdl.md](../macos-sdl.md)). SInput's extras (IMU, touchpad,
rumble, RGB and player LEDs, and the battery and charging state in its input
report) live in SInput's own reports. The one client seen to get them here
decodes those reports itself: SDL 3.4's SInput driver (`-m sinput`). macOS
showed no SInput support of its own in what was tested (the GameController
client above got nothing at all), so an app that wants the extras should
expect to read the reports itself, as SDL does, until macOS supports such a
gamepad. The battery *level* is
the exception: the board also reports it over GATT, in the standard Battery
Service, on every profile, and macOS reads that itself. It shows in the Mac's
Bluetooth menu (the battery sweep in [hardware.md](hardware.md) makes it move),
and `-m gatt` reads it back through CoreBluetooth (`test_gatt.py`). Linux is the other way round: the
[`hid-sinput`](https://github.com/LeeNX/linux-hid-sinput) kernel driver exposes
those extras through Linux's own interfaces (evdev input devices, force
feedback, LED class devices and `power_supply`), so an app can use them with no
SInput driver of its own. What an app actually picks up still depends on the
app: SDL's evdev backend gets the IMU (driver 0.4.6 and later) but not the
touchpad, and the LEDs and battery only with a patched SDL. SDL can also read
the board through HIDAPI over hidraw, its SInput driver decoding the reports
itself, with the known gaps [sinput.md](../sinput.md) lists.

**Rumble / force feedback: none on a generic descriptor, but SInput has it.**
On `default` and the other generic profiles there is no rumble on either
platform, confirmed via `sdlgamepad.rumble()` here (pygame `Joystick.rumble()`
→ `False`) and `SDL_JoystickRumble()` on the rig (`rc=-1`, `"That operation is
not supported"`). The cause is the same on both: the generic HID report descriptor
has no force-feedback usage, and neither platform's SDL has a driver for this
VID:PID to fall back on. `test_rumble.py` / `test_sdl_rumble_unsupported` pin
this as a documented limit, and they start failing (usefully) if the
descriptor ever gains real force feedback. The `sinput` profile carries rumble
in its own output report, and there it works:

| Host and path | Rumble on `sinput` | Checked by |
|---|---|---|
| macOS, SDL's HIDAPI SInput driver | reaches the board (`RUMBLE?`) | `-m sinput` (`desktop/tests/test_sinput.py`), first run 2026-12-16 |
| Linux, SDL over HIDAPI (hidraw), under either kernel driver | reaches the board | `tester/sdl3_compare.py`'s `hidapi` columns |
| Linux, the `hid-sinput` kernel driver (evdev force feedback), for an app that uses it | reaches the board | `tester/sinput_hil.py`; `tester/sdl3_compare.py`'s `evdev@sinput` column |
| Linux, evdev under hid-generic | none | `tester/sdl3_compare.py`: hid-generic registers no force feedback |

## Latency — first run (macOS 26, esp32dev, `minimal`, n=100)

```text
link: interval 30 ms, MTU 255      ping RTT (serial) p50 3.6 ms
ble  p50 23  p90 78  p99 173  max 229   (ms)     dropped 0
```

p50 ≈ half the connection interval + stack, in line with the rig's ~19 ms
median (the rig's interval is 48.75 ms, this one 30). The **tail** is the story
— p99 ~170 ms vs the rig's ~20–68: macOS isn't a real-time BLE-HID host, and
the userspace hidapi read adds its own jitter. 0 dropped over 100 presses.

## Pairing, reconnects and SDL on macOS 27

What we found getting the Mac to run the suite by itself (macOS 27.2.1, ESP32-C3 named `HILmac c3`, 2026-12-15):

- **First pairing: bleak's connect plus one click, and the click can be scripted.** `blueutil --pair` can't pair a
  BLE gamepad: it pages over classic Bluetooth and gets "Page Timeout". A CoreBluetooth connect (bleak) brings up
  macOS's "Connection Request from: <name>" dialog, owned by `BluetoothUIServer`. Pressing **Connect** there makes
  the pairing. `pair-assist.py --auto` does both: it connects with bleak and `press-connect.applescript` presses
  Connect through System Events (Accessibility granted). It paired the board 1 s after bleak connected, with no one
  at the Mac.
- **Reconnects need nothing.** Once paired, macOS reconnected by itself, with no dialog and no blueutil, after a board
  `REBOOT`, an OTA slot switch (`BOOT 0`, bond kept) and a Bluetooth off/on on the Mac.
- **SDL on macOS 27: GameController claims the board, then shows nothing.** `GCController.supportsHIDDevice()`
  returns true for the board (BLE, usage page 1 / usage 5), so SDL's IOKit driver steps aside for its GameController
  (MFi) driver. But `GCController.controllers()` stays empty, so SDL (2.28, 2.32 and 3.4.22 alike) lists no joystick.
  With `SDL_JOYSTICK_MFI=0`, IOKit takes it: SDL 2.32 sees 64 buttons, 8 axes, 4 hats on `default` and `-m sdl`
  passes (12/12, 2026-12-15). `sdlgamepad.py` sets the hint on macOS. pygame's own SDL 2.28 ignores it, hence
  pygame-ce (SDL 2.32) in `requirements.txt`. A game built on SDL with default hints sees nothing of this gamepad on
  macOS 27. Full write-up: [docs/macos-sdl.md](../macos-sdl.md).
- **Keep the pairing on both sides.** If the board loses its bond (`CLEARBONDS`, `WIPE`, `FACTORYRESET`), the Mac
  keeps its keys and every connect fails with "Peer removed pairing information" (CBError 14). Turning Bluetooth
  off and on doesn't clear it. Only **Forget This Device** in System Settings does, done while the board is
  disconnected. A Forget done while connected doesn't stick. `blueutil --unpair` returns 0 but does nothing.

## Unattended runs: first results

First runs (2026-12-15, ESP32-C3 `default`): forced from a terminal, 29 passed and 20 skipped in 77 s; under launchd
(agent kicked), the same 29 and 20 in 107 s. The skips were SDL (no joystick, before
[docs/macos-sdl.md](../macos-sdl.md)'s fix; a terminal run now gives 41 passed, 8 skipped), Unity (no probe
build yet) and Feature Report (`default` has none). Under launchd, macOS asked once for **Bluetooth** access for the venv's Python
(needed by bleak's GATT tests); allowing it was the only prompt. Raw HID (`-m hid`) passed with no prompt.

**With the screen locked** (2026-12-15, idle 5 min, every 1 min, no cooldown): 4 runs back to back, each 41 passed and
8 skipped in about 173 s. SDL, raw HID and GATT all get the gamepad's input on a locked Mac. The gamepad's input wakes
the display (`bluetoothd` asserts "Bluetooth LE HID Activity"), which stays on the lock screen; it doesn't reset
`HIDIdleTime`, so the idle check still passes on the next run.
