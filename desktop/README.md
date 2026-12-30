# Desktop tester (macOS / Windows)

The Linux rig (repo root) tests the boards against `evdev` / BlueZ / `hidraw`. This directory tests them against a
desktop OS's own Bluetooth and HID stack, as a game on a Mac or a PC sees them: the same `hil_runner` firmware, the
same serial command channel, with hidapi, SDL and bleak on the host side.

It is **not** a fork: it reuses the rig's `hil.serialdev` / `hil.hidraw` / `hil.soakcycle` (`../host`) and the
checked-in golden descriptors (`../firmware/golden`). One repo, one source of truth for the protocol and the
goldens; what differs by OS is in [`hostos/`](hostos/) ([docs](../docs/desktop/hostos.md)).

## Status

| | macOS | Windows |
|---|---|---|
| Serial-only tests (`-m serial_only`), flashing (`../tester/flash.py`) | ✅ | ✅ tried on a PC (a C3, over SSH) |
| Pairing (`pair-assist.py`) | ✅ by hand, or `--auto` with no clicks; `--forget`, `--reconnect` | 🟡 by hand in Settings only (tried) |
| SDL / raw HID / latency / GATT (`-m sdl`, `hid`, `latency`, `gatt`) | ✅ | ✅ `hid`, `gatt`, `sdl`, `latency` pass (`sdl`: 1 xfail, an SDL2 hat bug: [setup-windows.md](../docs/desktop/setup-windows.md#-m-sdl-on-windows)) |
| SInput through SDL3 (`-m sinput`) | ✅ | ✅ |
| Unity Input System (`-m unity`) | 🟡 needs a probe build | ⬜ needs a probe build |
| Soak sessions (`soak/test_desktop_soak.py`) | ✅ | 🟡 by hand: a 10-minute session passed ([setup-windows.md](../docs/desktop/setup-windows.md#an-ad-hoc-soak)) |
| Unattended runs (`unattended.py`) | ✅ launchd agents, results shipped | ◐ by hand (`--force`, `--soak`); results shipped by tar over ssh; no scheduler setup yet |
| HIL Desktop (`hilgui.py`, in a browser) | ✅ | ⬜ macOS only |

✅ works · 🟡 partly, or untested · ⬜ not yet

## Get started

- **macOS:** [setup-macos.md](../docs/desktop/setup-macos.md). TL;DR: `brew install python@3.13 blueutil`, a venv
  with `requirements.txt`, flash a bundle, `pytest -m serial_only`, `pair-assist.py --auto`, `pytest`. Or
  double-click **`HIL Desktop.command`** for the same in a browser page.
- **Windows:** [setup-windows.md](../docs/desktop/setup-windows.md). TL;DR: `winget install` Python 3.13 and Git,
  a venv with `requirements.txt`, flash a bundle, `pytest -m serial_only`, pair in Settings, `pytest`.
  Partly tried on a real PC (2026-12-27).

Both need a board with a bundle on it, and a name of its own: [hardware.md](../docs/desktop/hardware.md).

## Docs

| Page | What's in it |
|---|---|
| [demo.md](../docs/desktop/demo.md) | `demo.py`: see everything the gamepad can do, in a browser page |
| [setup-macos.md](../docs/desktop/setup-macos.md) | TL;DR, Python, the host checklist (permissions), HIL Desktop |
| [setup-windows.md](../docs/desktop/setup-windows.md) | TL;DR, what works on Windows so far, the PC, SSH and RustDesk |
| [firmware.md](../docs/desktop/firmware.md) | ready-made firmware: which bundle, flashing, checking the console, setting the LED |
| [hardware.md](../docs/desktop/hardware.md) | boards, cables, drivers; the `local` profile; building bundles; USB-console C3/S3; names |
| [pairing.md](../docs/desktop/pairing.md) | `pair-assist.py`: first pairing, with no clicks, Forget, after a re-flash, "I don't see my board" |
| [running.md](../docs/desktop/running.md) | the test levels and markers, commands, `-m unity`, `-m sinput` |
| [unattended.md](../docs/desktop/unattended.md) | runs by themselves, several boards, re-flashing, soak sessions, results and shipping |
| [findings-macos.md](../docs/desktop/findings-macos.md) | what macOS showed: SDL, Feature Report, GATT, latency, pairing quirks, first unattended runs |
| [hostos.md](../docs/desktop/hostos.md) | what differs by OS, and how to add a host |

How the desktop soak relates to the rig's: [suite-vs-soak.md](../docs/suite-vs-soak.md). The SDL on macOS 27
write-up: [macos-sdl.md](../docs/macos-sdl.md).
