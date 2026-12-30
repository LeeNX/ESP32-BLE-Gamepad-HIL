# Running the desktop suite

Part of the [desktop tester](../../desktop/README.md) docs. Commands run from `desktop/` unless a step says otherwise.

How to run the suite by hand once the host is set up ([macOS](setup-macos.md), [Windows](setup-windows.md)) and
the board is flashed ([hardware.md](hardware.md)) and paired ([pairing.md](pairing.md)).

## Test levels

- **`-m serial_only`** — the serial command channel only. Firmware regressions
  in HID **descriptor generation** (`RMAP?` vs the golden), **report sizing**,
  **DIS / PnP**, the **advertised BLE name** (`NAME?`), protocol round-trips. No
  BLE bond — a laptop smoke test.
- **`-m sdl`** — the DUT as an **SDL joystick** (pygame-ce). SDL's per-OS driver
  (IOKit / RawInput / evdev) does the HID parsing and control numbering, so this
  is **"what a game sees"** — the behavioural layer: buttons one-to-one, axes
  monotonic with correct −1/0/+1 endpoints, all 8 hat directions. Headless, no
  window, no macOS permission for a game controller.
- **`-m hid`** — the **raw HID input reports** off the device (hidapi), decoded
  against the report layout. Pins **firmware + descriptor + transport**,
  independent of SDL / the OS. The lower-level cross-check.
- **`-m latency`** *(opt-in — a bare `pytest` run skips it)* — `TPRESS` on the
  serial channel, then time the blocking hidapi read of the resulting report.
  p50 / p90 / p99 for BLE-air (`ble`) and end-to-end (`e2e`), plus a dropped
  count and the serial `ping` baseline. `--latency-n` (default 100),
  `--latency-json` writes `results/latency-*.json`. **Not directly comparable to
  the rig's numbers** — the rig times off the kernel evdev timestamp; here it's
  a userspace hidapi read, so a few ms high and jittier. Good for regression /
  same-box comparison.

`-m sdl` / `-m hid` / `-m latency` need the board **bonded to this host**
(`pair-assist.py`).

## Running

Find the port — macOS `ls /dev/cu.usbserial-*`, Windows `Get-PnpDevice -Class Ports`.

```bash
# serial-only: flash the local bundle first, no bond needed
.venv/bin/pytest -m serial_only \
    --bundle=../bundles/esp32dev-local-<sha> --profile=local --port=/dev/cu.usbserial-110

# board already flashed:
.venv/bin/pytest -m serial_only --no-flash --profile=local --port=/dev/cu.usbserial-110

# + the behavioural button tests (board must be bonded here -- pair-assist.py first):
.venv/bin/pytest --no-flash --profile=local --port=/dev/cu.usbserial-110       # all markers except latency
.venv/bin/pytest -m sdl --no-flash --profile=local --port=/dev/cu.usbserial-110

# latency sweep (opt-in, ~15-30s, board bonded):
.venv/bin/pytest -m latency --no-flash --profile=local --port=/dev/cu.usbserial-110 -s --latency-json
```

esptool output streams live during the flash (~10s) — it's not a hang.

**Does the test spew input into my desktop?** `-m sdl` / `-m hid` press buttons
and move axes on a bonded gamepad. While `-m sdl` runs, the OS also routes that
input to the foreground app — but a gamepad's buttons/axes do nothing in Finder /
Terminal / an editor, so on a dedicated tester box it's a non-issue. `-m hid` on
macOS is different: hidapi opens the board exclusively by default, so other apps
get nothing from it meanwhile ([below](#watch-a-board-in-a-browser)). The Linux
rig opens it shared.

`-m sdl` runs headless (a game controller needs no macOS permission). If `-m
hid` skips with *"no input reports arrived"*, grant **Input Monitoring** to the
venv Python (System Settings ▸ Privacy & Security ▸ Input Monitoring ▸ **+** ▸
`…/desktop/.venv/bin/python3`).

Write path-valued options with `=` (`--bundle=../x`, not `--bundle ../x`) — a
bare path arg pointing outside `desktop/` makes pytest walk up loading
`conftest.py` files and trip over the Linux-only `../conftest.py`. Or sidestep
it with env vars: `HIL_PORT` / `HIL_PROFILE` / `HIL_BUNDLE` / `HIL_FLASH_PORT`
(all four options fall back to these).

## `-m unity`: what a Unity game sees

`tests/test_unity.py` reads the board through the
[Unity Input System probe](https://gitea.h.leenx.nz/leenx-foss/unity-inputsystem-probe), a small Unity player that
writes what Unity makes of the gamepad as JSON lines. It runs the checks from
[ESP32-BLE-Gamepad#364](https://github.com/lemmingDev/ESP32-BLE-Gamepad/pull/364) (hat switches):

- Unity makes a device at all, with no exception logged. Input System below 1.20 crashes on 8-bit hats.
- There is one Unity hat per firmware hat, and each reads its own bits. On Windows, hats in one HID collection mirror
  each other.
- Each firmware hat moves exactly one Unity hat, to the right direction.

```bash
.venv/bin/pytest -m unity --no-flash --port=/dev/cu.usbmodem-1101 \
    --unity-probe=../../unity-inputsystem-probe/dist/unityprobe-6000.0.87f1-is1.19.0-osx/UnityProbe.app
```

The tests skip without a probe build (`--unity-probe=` or `$HIL_UNITY_PROBE`). The probe opens a small window and
keeps reading while it's in the background. Its Input System version is in the build name; run one below 1.20 and
one at 1.20+ to see both sides of the crash. The lane runs on macOS and Windows only: Unity's Linux player reads
gamepads through SDL, not the HID descriptor.

## `-m sinput`: what an SDL3 game sees of an SInput gamepad

`tests/test_sinput.py` runs [`sdl3probe`](https://github.com/LeeNX/sdl3-sinput-probe) against a board flashed with
`sinput`, with the same steps, output checks and known gaps as the rig's `tester/sdl3_compare.py`
([docs/sinput.md](../sinput.md)):

- SDL's own SInput driver owns the gamepad (HIDAPI, over IOKit on macOS), with accelerometer, gyro, a touchpad and
  rumble / RGB / player-LED capabilities.
- Each serial stimulus arrives as its SDL event: buttons, a special, the hat, both sticks, a trigger, `MOTION` (IMU)
  and `TOUCH`.
- The battery level reaches SDL.
- SDL's rumble, RGB LED and player LED reach the board (`RUMBLE?`, `RGB?`, `PLED?`).

A gap the rig already knows (`KNOWN` in `host/hil/sdl3probe.py`) is an xfail with its reason. Install the probe
with `../tester/bootstrap-sdl3.sh`. It downloads sdl3-sinput-probe's pinned macOS release (v0.4.0-rc1, a universal
build with its own SDL 3.4.22, the version the rig's SDL3 lane uses), checks its sha256 and unpacks it to
`~/sdl3/current`, where the tests find it with no option. The run's `observations.json` records the probe's
SDL and release (host libs `sdl3`, `sdl3probe`), which the release notes' host line shows. No sudo and no Homebrew:

```bash
../tester/bootstrap-sdl3.sh
.venv/bin/pytest -m sinput --no-flash --profile=sinput --port=/dev/cu.usbserial-1130
```

Nothing to build. Without the script, download `sdl3-3.4.22-macos-universal.tar.gz` from the
[v0.4.0-rc1 release](https://github.com/LeeNX/sdl3-sinput-probe/releases/tag/v0.4.0-rc1), check it against the release's
`SHA256SUMS`, unpack it, and pass `--sdl3-probe=<dir>/bin/sdl3probe` (or set `$HIL_SDL3_PROBE`). Download it with
`curl`, not a browser: a browser marks it quarantined, and Gatekeeper then blocks the unsigned build. Probes before
v0.3.0 are Linux-only, and on macOS they timestamp events on a clock that counts time asleep, so the run fails at
the start.

Each probe start (`inputs`, `outputs`, `battery_at_open`) is in `observations.json` as `sdl3.open.<what>`: how long
SDL took to open the gamepad (about 1.5-2.5 s on the M1 Pro), or, when it opened none within the probe's `--wait`
(`$HIL_SDL3_WAIT`, default 10 s), what the probe printed and how it ended, the board's link, and the HID devices this
Python's hidapi sees for the board's VID/PID, with the ones macOS made for the board's own address (`ADDR?`).

- **A second try:** the `inputs` and `outputs` starts get one after any failed start (a timeout, or the probe
  exiting or reporting an error without opening a gamepad) when hidapi lists the board's HID device. Without that device, or when it can't be told (no address, ioreg failed), they don't: a second wait
  would see the same nothing. `battery_at_open` never does, as its checks are timed from before the first try.
- **Hints in the skip:** "re-pair" only when the link is up and macOS made no HID device for the board's address;
  "Input Monitoring? SDL hints?" only when hidapi lists the board's device and SDL still opened nothing. In any other
  case (no link, a device macOS has and hidapi doesn't list, no address) the skip gives the diagnosis and no hint.
- **The unattended summary:** an unattended run's `summary.json` (and `runs.jsonl`) carries a condensed record per
  probe start, as `sdl3`. It gives whether the probe opened the gamepad, the number of tries, and SDL's time to open,
  or for a failed start its error, exit code, whether it was killed, the link and how many HID devices hidapi listed.
  The probe's output and the device details are in `observations.json` only.

The tests skip on another profile and without a probe. After flashing
`sinput` over another profile, pair again (`pair-assist.py --reconnect`): until then the Mac keeps the old HID
descriptor and SDL treats the board as a plain joystick.

First run, 2026-12-16 (esp32dev, `sinput` from v0.13.0, SDL 3.4.22, macOS 27.2): 26 passed and 1 xfailed in 14 s.
The xfail is the rig's known released trigger, which reads 16383. The battery, a known gap on the rig, reaches SDL
here as `charging 77`, once an input report arrives after SDL opens the gamepad.

## Watch a board in a browser

A gamepad tester page shows what the board sends. Two that work:

- <https://gamepad-tester.net>: the nicer one to watch a soak on. It draws a controller with moving sticks, a circle per
  stick with its path if you want it ("Show Paths"), and the history of button presses.
- <https://hardwaretester.com/gamepad>: plain numbers for every axis and button.

Keep its tab in front: browsers only pass gamepad input to the page you're looking at, and list a gamepad after its
first press. Then send commands over serial (`PRESS 1`, `RELEASE 1`, `AXIS x 16384`, `HAT 1 3`;
[serial-protocol.md](../serial-protocol.md)) while no test is using the board. `HAT` needs a profile with a hat:
`specials`, `minimal` and `maxbtn` have none and answer `ERR disabled`.

**On a Mac, a soak hides its board from browsers and games** for the whole session, and the suite does during the tests
that read raw HID reports. hidapi opens the gamepad for itself alone there, so its input reaches only the test. The
board is fine: if its activity LED is set, it blinks with every command (`LED?` shows the setting; the desktop
bundles leave it off until you [set it](firmware.md#4-set-the-led-optional)). Other boards stay visible.

**To watch a soak**, start one with `--watch`: hidapi then shares the board, and the soak doesn't stop when you use the
keyboard or mouse. From `desktop/`, with the board linked:

```bash
HIL_PORT=/dev/cu.usbserial-1120 .venv/bin/python unattended.py --soak --watch --soak-min 5 --soak-level peak
```

Each cycle has a timed part (one button, then one axis, then one hat, the next ones each cycle), 8 s of play, and a
short rest with every axis in the middle. The play is what to watch: sticks in circles and figures of eight, the
direction pad going round, buttons in turn and mashed. `--play <seconds>` makes it longer, `--play 0` leaves it out. Every fifth cycle
reconnects the board, so it can leave the page for a moment. The agents' own soaks never use
`--watch`, so on a Mac they hide the board. On Windows hidapi always shares it: its input shows during any soak.

After a flash to or from `sinput`, the page can show the old gamepad for a moment: `sinput` has a vendor and product of its
own (2E8A, 10C6), and the browser lists it only once it is linked again and has sent an input.

Windows has a tester of its own: run `joy.cpl`, pick the board, then Properties. It draws the first 32 buttons only.

What looks wrong on such a page but isn't:

- **Sticks resting in the top-left corner (-1).** The `default` profile's axes run from 0 to 32767 and rest at 0. The
  middle is 16384. `specials` and `sinput` run from negative to positive and rest in the middle.
- **Axes at -1 on `sinput`.** SInput's two triggers are axes that rest at the bottom of their range: -1 is let go, +1 is
  fully pressed. A page that takes one for a stick's direction draws that stick at its edge.
- **The direction pad on a page's picture lit by buttons 13 to 16.** A page that takes the board for a standard gamepad
  reads those as up, down, left and right. The board's hats show as an axis (9). The play moves both together.
- **"Unknown Gamepad" on Windows**: Windows doesn't pass the board's name on.
- **Fewer controls than the board has.** Chrome on Windows showed 32 of the `default` profile's 64 buttons, 7 of its 8
  axes and one of its 4 hats.
- **A hat axis at 1227133568** in Chrome on Windows: a centred hat. The hats send 0 for centred, just below their range
  of 1 to 8, and that number is what scaling it as an unsigned value gives.
