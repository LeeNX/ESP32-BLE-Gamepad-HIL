# What the tests check, and on which computer

What the Linux rig covers, the mapping quirks its tests pin down, and what a Mac or a Windows PC adds.

## What it covers

| Area | Notes |
|---|---|
| Buttons | every configured button → one distinct evdev key, one-to-one, in the gamepad key range. `maxbtn` pins the finding that **Linux surfaces only ~79 of 128** buttons for a gamepad-application collection (`BTN_GAMEPAD + n` runs out at `0x17e`) |
| Axes | each axis → exactly one ABS code, monotonic, exact min/centre/max endpoints; `s1`→`ABS_THROTTLE`; `s2` gets no distinct code (strict xfail); negative rail via `specials` (signed axes) |
| Hats | 8 directions + centre; Linux creates only `ABS_HAT0` and this library emits hat fields reversed so the working hat is the highest index — both pinned as strict xfails |
| Special buttons | start/select/menu/home/back/vol± → one event each, across every input node the DUT exposes |
| HID descriptor | the descriptor the library generated (`getHidReportDescriptor()`) == its reported size == the copy the **kernel received over GATT** == a checked-in golden per profile |
| Device Information | model / serial / fw / hw / sw revision + manufacturer, read over GATT, match the firmware config |
| PnP ID | `0x2A50` vendor / product / version match `setVid` / `setPid` / `setGuidVersion` |
| Battery | `setBatteryLevel()` via raw `0x2A19`, BlueZ `Battery1` D-Bus, and `upower` where installed; nothing in `/sys/class/power_supply` (BLE Battery Service, not a HID battery usage). `setPowerStateAll()` bitfield via `0x2A1A` (required; `[rig] require_power_state = false` skips it for a library without it) |
| Feature / Output reports | `specials` profile — Feature Report both directions (`setFeatureBuffer` ↔ `HIDIOCGFEATURE`, `HIDIOCSFEATURE` ↔ `getFeatureBuffer`); Output Report host→device via `write(/dev/hidraw*)` → `getOutputBuffer` |
| Latency / throughput | `--bench`, see below |

Beyond the BlueZ suite:

- **SInput** (`sinput` profile): the raw reports under hid-generic, the
  [`hid-sinput`](https://github.com/LeeNX/linux-hid-sinput) kernel driver, and what an SDL3 app sees, in
  [`docs/sinput.md`](sinput.md).
- **Bluepad32 as a second host**: every board is checked by an ESP32 running
  Bluepad32, in [`docs/observer-matrix.md`](observer-matrix.md).
- **A second Linux BLE host**: the suite plus kept-bond reconnect rounds from
  another controller, kernel and BlueZ, in
  [`docs/remote-ble-host.md`](remote-ble-host.md).
- **Latency / throughput** (`--bench`): [`docs/benchmarking.md`](benchmarking.md).

## Known mapping quirks the tests pin down

- **Buttons**: kernel `hid-input` maps a gamepad-application Button usage to
  `BTN_GAMEPAD + n`, running out of the named key block at `0x17e` (~79 codes).
  Tests don't hard-code per-button codes; they assert the sweep is one-to-one
  and in range. Buttons past ~79 (`maxbtn`) get no usable code — pinned.
- **Axes**: `x y z rx ry rz` → `ABS_X..ABS_RZ`, `s1` → `ABS_THROTTLE`. A second
  bare `Usage(Slider)` (`s2`) gets no distinct code — strict xfail.
- **Hats**: only `ABS_HAT0` exists, driven by the *highest* firmware hat index
  because the library emits hat fields reversed — strict xfail.
- **`setAxes()` arg order**: the firmware uses per-axis setters
  (`setX/setRX/…`) to avoid `setAxes()`'s positional quirk. See the library's
  `IndividualAxes` example.

## Linux rig, macOS desktop or Windows desktop: what each one tells you

All three drive the board the same way, with `hil_runner` commands over USB serial. They differ in what reads the
gamepad back, and in what the host has to be:

- **The Linux rig** reads what the **Linux kernel** makes of it (BlueZ, evdev, hidraw). It runs **headless**: no
  desktop session or display, a service user, the suite started by CI or over ssh, on a small PC or a Raspberry Pi.
  A second headless host can test the rig's boards over the network ([docs/remote-ble-host.md](remote-ble-host.md)).
- **The desktop testers** read what an **app** on macOS or Windows gets (SDL, hidapi, the OS's Bluetooth stack,
  Unity). They need a **signed-in desktop session**, because Bluetooth HID input, permission grants and pairing
  dialogs live there.
- **Windows is in progress**: CI imports and collects the desktop suite on Windows, and one PC has run it by hand, with a
  C3 on `default` and an esp32dev on `default` and `sinput`: everything but the Unity tests, and soaks
  ([docs/desktop/setup-windows.md](desktop/setup-windows.md)).

A firmware bug shows on every host. A gap on only one is that OS's HID stack.

| Area | Linux rig (`host/tests/`) | macOS desktop (`desktop/tests/`) | Windows desktop (`desktop/tests/`, in progress) |
|---|---|---|---|
| Buttons, axes, hats | evdev | SDL (what a game sees), plus raw input reports through hidapi | the same tests; SDL reads it through DirectInput: ✅ on one PC, hats 2-4 "up" until first moved (an SDL2 bug, strict xfail) |
| HID descriptor, config | `RMAP?` against the golden, and the copy the kernel received over GATT | `RMAP?` against the golden (serial only) | the same serial-only tests: ✅ on one PC |
| Device Info, PnP, Battery | GATT through BlueZ / D-Bus, `upower` | GATT through bleak / CoreBluetooth | GATT through bleak / WinRT: ✅ on one PC; Settings shows the battery level |
| Feature Report (`specials`) | hidraw ioctls; the last byte is lost (strict xfail) | hidapi; the full length round-trips | hidapi; unknown |
| Output Report (`specials`) | hidraw `write()` | not tested yet (a GATT client can't reach the HID service; hidapi should) | not tested yet |
| Special buttons, axis ranges, the 128-button ceiling | ✅ | no | no |
| Link and pairing | pairs in the run (`bluetoothctl`), checks the input nodes | bonds once (`pair-assist.py`, `--auto` with no clicks), checks the link is up | bonds once by hand in Settings; no `--auto` or `--forget` yet |
| Board diagnostics (`STATS?`, LED, temperature) | ✅ | no | no |
| Latency | kernel evdev timestamps: compare across rigs | hidapi reads in userspace, a few ms slower and noisier: compare on the same Mac only | hidapi reads, as on the Mac: a C3 on a 7.5 ms link, p50 6.4 ms, p99 14.3 ms; an esp32dev on 8.75 ms, p50 13.1 ms, p99 22.1 ms |
| Unity Input System | no (Unity's Linux player reads evdev) | ✅ with a probe build | needs a Windows probe build; the host where hats in one collection mirror ([ESP32-BLE-Gamepad#364](https://github.com/lemmingDev/ESP32-BLE-Gamepad/pull/364)) |
| SInput (`sinput`): IMU, rumble, RGB, player LED, touchpad | `tester/sinput_hil.py`, `tester/sdl3_compare.py`, Bluepad32 ([docs/sinput.md](sinput.md)); they report gaps but don't fail | `-m sinput` (`desktop/tests/test_sinput.py`, the SDL3 probe): the same steps, outputs and known gaps as `sdl3_compare.py`'s `hidapi` column; a known gap is an xfail | `-m sinput`, with the probe in Python (`desktop/sdl3pyprobe.py`): ✅ on one PC, the same known gaps as the Mac |
| Rumble on a generic descriptor | none, and `test_sdl_report.py` checks it stays that way | none (`test_rumble.py`) | none: `test_rumble.py` passed in the `-m sdl` run on one PC |

**How much of `default` each OS shows** (64 buttons, 8 axes, 4 hats in the descriptor):

| | Buttons | Axes | Hats |
|---|---|---|---|
| Linux evdev | 64 (the ceiling is ~79) | 7 (`s2` gets no code) | 1 (`ABS_HAT0`, driven by the last hat) |
| SDL on Linux (built on evdev, with a guessed mapping) | 22 | 2 | 0 |
| SDL on macOS (IOKit, `SDL_JOYSTICK_MFI=0`) | 64 | 8 | 4, in reverse order |
| SDL on Windows (DirectInput, pygame-ce 2.5.8 / SDL2) | 64 | 8 | 4; hats 2-4 read "up" until first moved (SDL2 bug) |

So a game on macOS can get everything in the descriptor, and a Linux game through SDL gets a fraction of it.

### Pros and cons

| | Linux rig | macOS desktop | Windows desktop (in progress) |
|---|---|---|---|
| Good for | gating a library change: every profile and board, flashed and paired fresh, in CI | what an app on macOS sees; a developer's own board | what an app on Windows, where most PC games run, sees; a developer's own board |
| Firmware | flashed in the run, the whole profile × board matrix | `--no-flash`: whatever is on the board; re-flash by hand | as on the Mac (`tester/flash.py`, tried on a PC); `tester/fetch_release.py` gets a release's bundles, as the PC can't build |
| Repeatable | yes: a clean bond each run, a rig lock, the same hosts | a kept bond; a profile change needs a re-pair | a kept bond, as on the Mac; a re-pair is by hand |
| Needs | a headless Linux host, root once (`tester/bootstrap-host.sh`) | a Mac with Accessibility, Input Monitoring and Bluetooth granted to the venv's Python | a Windows 10/11 PC with Python 3.13, signed in; OpenSSH Server and RustDesk to work on it remotely |
| Misses | what macOS/Windows apps see; Unity | the kernel-level checks, Output Report, SInput through a kernel driver | what the Mac misses, and for now unattended runs (a soak runs by hand) |

### Long runs and quick checks

| | Linux rig | macOS desktop | Windows desktop (in progress) |
|---|---|---|---|
| Quick check | `tester/test.sh`, or `pytest` on a hand-flashed board | from `desktop/`: `.venv/bin/pytest --no-flash --port=<port> --profile=<the board's profile> tests` (about 1-3 min a board) | from `desktop\`: `.venv\Scripts\pytest --no-flash --port=COM5 --profile=<the board's profile> tests` (about 1-2 min a board) |
| On every change | CI on each push ([docs/ci.md](ci.md)) | none | none on hardware; CI imports and collects `desktop/` on Windows |
| Long term | idle soak (`tester/idle-soak.sh` on a timer): paced cycles that record heap, latency and kept-bond reconnects, and stop if the board restarts | launchd agents (`desktop/unattended.py`): the whole suite every few hours when the Mac is idle, and between those the same idle soak session on the Mac's own Bluetooth (its kept-bond reconnect dropped from the board's side); results copied off the Mac (`HIL_RESULTS_COPY_TO`) | a soak started by hand works (up to 30 min on one PC, no input dropped: [docs/desktop/setup-windows.md](desktop/setup-windows.md#an-ad-hoc-soak)); unattended runs not yet: no scheduler set up (Task Scheduler, in the signed-in session: [docs/TODO.md](TODO.md)) |
| What a long run catches | leaks, drift, reconnect bugs, a restart, by the hour | intermittent failures, as pass/fail per run; from the soak, heap and latency trends, link drops, reconnects and restarts on macOS | for now, what one soak by hand shows: latency, drops, reconnects, heap over its length |

An idle soak's trend is the better guard against a slow leak, and many desktop runs catch what fails once in a
hundred. On 2026-12-15, eight hours of back-to-back desktop runs (126 a board, an ESP32-C3 and an esp32dev) had one
failure: a garbled `RMAP?` reply on the esp32dev's USB-UART. [docs/suite-vs-soak.md](suite-vs-soak.md) sets the two
kinds of run side by side.
