# SInput and SDL3

Part of the [ESP32-BLE-Gamepad HIL rig](../README.md) docs.

## SInput (`sinput` profile, `tester/sinput_hil.py`)

A separate, not-yet-pytest check of the `sinput` profile, with two Linux
observers on one BLE connection: raw `/dev/hidraw` reports under
`hid-generic`, and the [LeeNX/linux-hid-sinput](https://github.com/LeeNX/linux-hid-sinput)
kernel driver (evdev, IMU and touchpad input devices, `power_supply`, force
feedback). It switches drivers by unloading and loading the module while the
board stays connected, then repeats that for `--cycles` rounds and checks
`dmesg`. Driver features it finds missing are printed as `GAP` lines, not
failures. That includes the driver's LEDs: it lights player LEDs 1-3
through sysfs and expects the board's `PLED?` to read 3, then sets the RGB
indicator to 40/50/60, which the driver scales to SInput's 6-bit 10/12/15,
and reads `RGB?`. Both must arrive as a new report
(`recv=1`), with values the raw checks don't use (`RESET` keeps the LED
state). Writing those sysfs files needs the
leds udev rule that `bootstrap-sinput.sh` installs (re-run it on an older
tester); without it the check is a `GAP`.

Setup is root-only and done once: `sudo tester/bootstrap-sinput.sh --user <test user> sinput-common_<ver>_all.deb
<module .deb>...`, with the module package for the tester's kernel and architecture (from a driver release, e.g.
`sinput-modules-7.0.0-44-generic_0.4.5-ubuntu26.04_amd64.deb` on Ubuntu, `sinput-modules-6.18.60.rpt-rpi-v8_0.4.5_arm64.deb`
on a Pi), then `sudo hil-sinput-driver install <version>` (e.g. `0.4.5`) as the test user. A run, with
the board already flashed with an `sinput` bundle:

```bash
tester/rig-lock.sh -- env PYTHONPATH=host ~/.venvs/hil/bin/python tester/sinput_hil.py \
  "$(python3 host/hil/config.py board.esp32c3.port)" "HILpad esp32c3" --cycles 5
```

Afterwards, reflash the board's usual bundle and remove its BLE bond (the
`sinput` descriptor differs). First run, 2026-10-04 (esp32c3, library
`65d5178`, driver 0.3.0, kernel `6.18.50+rpt-rpi-v8`): 44/44 checks pass;
gaps: the IMU input device has no vendor/product, and SInput's paddle,
touchpad-click, power and misc buttons have no evdev codes.

`--latency N` also times the same report on every input path at once — hidraw
and evdev, under hid-generic and under the `sinput` driver — and writes
`results/latency-<board>-sinput-*.json`. On the esp32c3 (2026-10-06) evdev adds
0.003–0.1 ms over hidraw and the two drivers are within ~0.1 ms of each other
(~4.7–4.9 ms p50): the driver choice doesn't change latency.

## SDL3: HIDAPI vs evdev (`tester/sdl3_compare.py`)

What an SDL 3.4 app sees of the `sinput` profile, by input path. SDL can read
an SInput gamepad two ways on Linux: its own SInput driver on `/dev/hidraw*`
(**hidapi**), or whatever input devices the kernel driver creates (**evdev**).
The script runs two headless
[`sdl3probe --json`](https://github.com/LeeNX/sdl3-sinput-probe) at once, one
per path, under hid-generic and then under the `sinput` driver. That gives
four columns: `hidapi@hid-generic`, `evdev@hid-generic`, `hidapi@sinput` and
`evdev@sinput`. Every serial stimulus (buttons, special, hat, sticks, trigger,
IMU, touchpad) is checked on each path, as are the facts SDL reports
(driver, battery, sensors, touchpad, trigger rest) and SDL's outputs (rumble,
RGB, player LED, read back from the board). `--latency N` (default 20) also
times button presses on all four paths.

It's **report-only**. A difference prints as `GAP <path> <check>` and is
tagged `(known: …)` when `KNOWN` in `host/hil/sdl3probe.py` already explains
that symptom. A known gap that stops appearing prints `FIXED?`, so it can be
dropped from the list, or marked `OLDER_LIBRARY` when only an older library
still shows it. Such an entry names the library commit that fixed it. It
explains the gap only when the board's library (`CONFIG?` `libsha`) lacks
that commit, checked against the rig's library clone or else GitHub's compare
API. On a library with the fix, the gap is new. When this can't be checked,
the reason reads "possibly: ...". A match is plain `ok`. The exit code is 0 whatever the gaps. The observer
matrix runs it in the `sinput` BlueZ lane right after `sinput_hil.py` (own log
`*-sdl3-*.log`, an `INFO … lane=sdl3` verdict line, and a path table in the
job summary). `HIL_SDL3=0` skips it. The job summary's SDL3 section links to
the run's **SInput report**, `sinput-report.md` (`host/hil/sinputreport.py`, an
unzipped artifact of its own). It lists each path's gaps grouped by the `KNOWN`
reason, so evdev@sinput's list is what SDL's evdev backend still lacks. It also
has the path table and `sinput_hil.py`'s `GAP` lines.

Setup is per user, no sudo: `tester/bootstrap-sdl3.sh` downloads the pinned
release (tag + sha256 in the script) to `~/sdl3/current`. The matrix runs it
for you. HIDAPI also needs the hidraw udev rule from `bootstrap-sinput.sh`.

```bash
tester/rig-lock.sh -- env PYTHONPATH=host ~/.venvs/hil/bin/python tester/sdl3_compare.py \
  "$(python3 host/hil/config.py board.esp32c3.port)" "HILpad esp32c3"
```

First run, 2026-11-24 (esp32c3, library `f97085e5`, SDL 3.4.18, driver 0.4.4,
kernel 7.0): hidapi matches on both kernel drivers, and so does evdev under
`sinput`, apart from its known gaps: no touchpad, LEDs or battery, which SDL's
evdev backend has no code for. It had no IMU either, up to driver 0.4.5: SDL pairs
a gamepad with its accelerometer input device by `uniq` (`EVIOCGUNIQ`), and the
driver left `uniq` unset on every node it made, so that ioctl failed with `ENOENT`
(checked on mimir, 2026-12-17). Driver 0.4.6 sets it, and SDL's evdev path gets
the accelerometer and gyro (Pi 4, 2026-12-17); on an older driver those checks show
as new gaps. **evdev under hid-generic** is where SDL goes wrong. Its
guessed mapping turns the hat into `y` and swaps the `z` axis (right stick X)
with `rx` (left trigger). The special buttons never arrive, and there's no
rumble. The cause (checked on the Pi 4 on 2026-12-17): hid-generic numbers SInput's
buttons and axes in report order, and SDL, with no SInput mapping for that
evdev device, guesses one from Linux and Xbox conventions. Back arrives as
`BTN_TRIGGER_HAPPY2`, which the guess leaves out; dpad up as `BTN_WEST`, read
as `y`; the right stick X as `ABS_Z` and the left trigger as `ABS_RX`, read
the other way round. `KNOWN` lists those four, so they show as known gaps.
The West and North face buttons come out as nothing and `x` too, but no step
checks them, so they're not in `KNOWN`. Known on every path: a released trigger reads 16383, and the battery
level never reaches SDL. Button latency p50 is 8.4–10.6 ms on every path.
evdev reads about 1 ms faster only because SDL stamps an evdev event with the
kernel's time but a HIDAPI report with when it read it.

**LEDs and battery on evdev (2026-12-17).** From sdl3-sinput-probe
[v0.4.0-rc1](https://github.com/LeeNX/sdl3-sinput-probe/releases/tag/v0.4.0-rc1)
(SDL 3.4.22), the probe's Linux build carries a fork-only SDL patch
(LeeNX/SDL `sinput-evdev-sysfs-3.4`): SDL's evdev backend finds the sinput
driver's LED class devices and `power_supply` under the HID device in sysfs.
It sets the RGB indicator (`multi_intensity`), lights the first *index + 1*
player LEDs, and reads `capacity`/`status` when it opens the gamepad and then
every second. `evdev@sinput` then passes `fact:battery`, `out:player` and
`out:led`. The board gets the RGB at the driver's 6-bit scale, (v·63+127)/255,
so `--led 10 20 30` arrives as `2 5 7`. HIDAPI sends 10/20/30 unchanged.
Checked plain against patched 3.4.22 on the Pi 4, the Pi 3B+ and mimir: the
three gaps close and no others appear
([#169](https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/pull/169)). Under
hid-generic they stay: it registers no LEDs and no battery.

## SDL3 on macOS

The same probe runs on macOS: `tester/bootstrap-sdl3.sh` installs
sdl3-sinput-probe's [v0.4.0-rc1](https://github.com/LeeNX/sdl3-sinput-probe/releases/tag/v0.4.0-rc1)
universal build there (its own SDL 3.4.22, like the rig's), with nothing to
build. SDL's SInput driver takes the
gamepad over Bluetooth through IOKit. Two things differ from Linux. A board
flashed from another profile to `sinput` keeps the Mac's old HID descriptor
until the Mac's Bluetooth is power-cycled (`blueutil -p 0; blueutil -p 1`, or
`pair-assist.py --reconnect`). And the probe has to timestamp its events with
`CLOCK_UPTIME_RAW` (what Python's `time.monotonic_ns()` reads on macOS);
`CLOCK_MONOTONIC` there counts time asleep, so it can be hours apart from
Python's clock.

First run, 2026-12-16 (esp32dev, `sinput` from v0.13.0, library `281a883c`,
SDL 3.4.22, macOS 27.2): the `hidapi` column's 27 checks, run by hand with
`tester/sdl3_compare.py`'s steps, matched Linux. Every button, special,
hat, stick, trigger, IMU and touchpad step arrives; rumble, RGB LED and
player LED reach the board. A released trigger reads 16383, the same known
gap. The battery differs: it reached SDL as `charging 77` once an input
report arrived after SDL opened the gamepad (with none, it reads -1, the
rig's known gap). Button latency p50 was 22.6 ms (p90 51 ms), against 8-11 ms on the rig:
macOS gave the link a 30 ms connection interval. `SDL_JOYSTICK_MFI` doesn't
matter here: HIDAPI claims an SInput gamepad before MFi is asked.

The desktop tester runs these checks as `-m sinput`
([desktop/README.md](../desktop/README.md), `desktop/tests/test_sinput.py`),
with `host/hil/sdl3probe.py`'s steps and KNOWN list, so a known gap is an
xfail.
