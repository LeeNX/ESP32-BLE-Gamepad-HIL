# SDL on macOS 27: the gamepad that isn't there

Found 2026-12-15 on macOS 27.2.1 with an ESP32-C3 running `hil_runner` (`default` profile) over BLE.

## Symptom

SDL lists **no joystick** for the gamepad, while the OS plainly has it:

- `ioreg` and hidapi see a HID device with usage page 1 / usage 5 (Game Pad), transport Bluetooth Low Energy.
- `-m hid` (raw reports) and `-m gatt` pass, and Input Monitoring is granted.
- SDL 2.28.4 (pygame 2.6), SDL 2.32.10 (pygame-ce 2.5.8) and SDL 3.4.22 (Homebrew) all report 0 joysticks, from
  VS Code, Terminal or launchd.

## Cause

SDL on macOS has two joystick drivers for a HID device: **IOKit** (SDL's own HID parsing) and **MFi** (Apple's
GameController framework). Before IOKit takes a device it asks `GCController.supportsHIDDevice()`. If Apple says
yes, IOKit steps aside and leaves the device to MFi.

On macOS 27, Apple says yes for this generic gamepad, but GameController never surfaces it:
`GCController.controllers()` stays empty and no `GCControllerDidConnect` arrives (checked from a small Swift tool,
with `shouldMonitorBackgroundEvents` on and the main run loop running). So neither driver opens it.

| Check | Result |
| --- | --- |
| `GCController.supportsHIDDevice(<board>)` | `true` |
| `GCController.controllers()` after 4 s of run loop | `[]` |
| SDL 3.4.22, default hints | 0 joysticks |
| SDL 3.4.22, `SDL_JOYSTICK_MFI=0` | 1 joystick (not a gamepad: no mapping) |
| SDL 3.4.22, `SDL_JOYSTICK_HIDAPI=0` or `SDL_JOYSTICK_IOKIT=0` | 0 joysticks |
| SDL 2.28.4 (pygame), `SDL_JOYSTICK_MFI=0` | 0 joysticks (hint not honoured) |
| SDL 2.32.10 (pygame-ce), `SDL_JOYSTICK_MFI=0` | 1 joystick: 64 buttons, 8 axes, 4 hats |

## Workaround in the desktop tester

- `desktop/sdlgamepad.py` sets `SDL_JOYSTICK_MFI=0` on macOS before importing pygame, so IOKit takes the device.
- `desktop/requirements.txt` uses **pygame-ce** (SDL 2.32) instead of pygame (SDL 2.28, which ignores the hint).
  Both install as `import pygame`; in an existing venv run `pip uninstall pygame` first.

With both, `-m sdl` passes 12/12 and the full desktop run went from 29 passed / 20 skipped to 41 passed / 8 skipped.

## What it means outside the rig

A game built on SDL with default hints sees nothing of this gamepad on macOS 27, and a command-line
GameController client doesn't either (an `.app` is untested, below). The hint is a workaround for our tester, not a fix for users.

With the hint, SDL3 sees a **joystick**, not a **gamepad**: there's no controller mapping for VID 1D34 / PID 8010.
`sdl3probe` (sdl3-sinput-probe) only looks for gamepads, so it still reports "no gamepad" until it gains a
joystick fallback or gets a mapping.

## Reproduce

```sh
# SDL3 from Homebrew, the probe built locally
cc -O1 -o sdl3probe ../sdl3-sinput-probe/src/sdl3probe.c $(pkg-config --cflags --libs sdl3)
./sdl3probe --wait 4 | grep joysticks                       # joysticks=0
SDL_JOYSTICK_MFI=0 ./sdl3probe --wait 4 | grep joysticks    # joysticks=1
```

## Open

- Whether GameController would surface it for a foreground `.app` bundle rather than a command-line process.
- Whether it's worth reporting upstream (SDL: trust `supportsHIDDevice` less; Apple: Feedback Assistant).
