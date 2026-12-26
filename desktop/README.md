# Desktop tester (macOS / Windows) — serial-only subset

The Linux rig (repo root) asserts against `evdev` / BlueZ / `hidraw`, which is
Linux-only. This directory is the **portable slice**: the checks that ride the
`hil_runner` USB-serial command channel and need no BLE bond and no host HID
stack. It runs on macOS and Windows with nothing but Python + `pyserial`.

It is **not** a fork — it reuses the rig's `hil.serialdev` / `hil.hidraw`
(`../host`) and the checked-in golden descriptors (`../firmware/golden`)
directly. One repo, one source of truth for the protocol and the goldens.

## Status

| Layer | State |
|---|---|
| `esptool` flashing (`../tester/flash.py`) | ✅ reused as-is, cross-platform |
| Serial protocol client (`hil.serialdev.SerialDev`) | ✅ reused as-is |
| Serial-only assertions (`tests/test_serial_only.py`, `-m serial_only`) | ✅ done |
| One-time BLE pairing | ✅ `pair-assist.py` — names the device to click, `--clear-bonds`, `--reconnect` (macOS blueutil), `--auto` (macOS, no clicks), `--forget` (macOS, Forget This Device), waits on `CONN?` |
| Behavioural — buttons / axes / hats (`-m sdl`, SDL joystick, + `-m hid` raw for buttons) | ✅ `test_buttons.py` / `test_axes.py` / `test_hats.py` / `test_hid_reports.py`; board bonded here |
| Press-to-host latency (`-m latency`) | ✅ `test_latency.py`; hidapi timestamps (rig-comparable only loosely — see below) |
| Force-feedback / rumble (`-m sdl`) | ✅ `test_rumble.py` — documents unsupported, see below |
| Feature Report round-trip (`-m hid`) | ✅ `test_feature_report.py` — ported from `../host/tests/test_feature_report.py`, `hidapi` get/send_feature_report standing in for the rig's hidraw ioctls. **Finding**: the rig's strict-xfail last-byte truncation does *not* reproduce here — full length round-trips clean on macOS's native HID stack, so that one is a Linux/hidraw (or BlueZ) transport quirk, not a firmware bug. `specials` profile only (no Feature Report on `local`) — advertises as `HILpad <board>`, so build it with `--name` to avoid clashing with the reference rig, same as any non-`local` profile. |
| GATT reads (`-m gatt`, `gatt.py`, bleak over CoreBluetooth / WinRT) | ✅ `test_gatt.py` — Device Info / PnP / Battery, matching `../host/hil/gatt.py`'s fields (BlueZ/D-Bus there). **Confirmed on macOS hardware, both directions**: these read fine even on an already-bonded, HID-owned device, but the HID service itself (0x1812 — Feature/Input/Output Report) is *not* exposed to a generic GATT client here — macOS hands that one service to its own Bluetooth HID stack once a HID-class peripheral connects, non-HID services stay reachable. `test_hid_service_not_reachable_via_gatt` pins it. Use Feature Report get/set (`-m hid`, `test_feature_report.py`) for that characteristic instead — it goes through the OS's native HID API, which *can* reach it. |
| SInput as an SDL3 game sees it (`-m sinput`, `sinput` profile) | ✅ `test_sinput.py` — LeeNX/sdl3-sinput-probe through SDL's SInput driver (HIDAPI over IOKit): inputs, IMU, touchpad, battery, and rumble / RGB / player LED read back from the board. The rig's `sdl3_compare.py` steps and known gaps. See below |
| What differs by OS (`hostos/`, below) | ✅ macOS (`hostos/macos.py`); 🟡 Windows: idle time, staying awake and the run lock only, not yet run on a Windows host |
| Remote drive (SSH / CI runner) | 🔴 later — for now, run it by hand (below) |

### What differs by OS: `hostos/`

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

### Three levels of test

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

### What macOS/SDL does differently from the Linux rig

- **All hats work** — SDL surfaces every hat (the rig's evdev only ever makes
  `ABS_HAT0`). But the library still emits the hat fields **reversed**, so
  firmware hat `h` is SDL hat `n_hats − h`. `test_hats.py` pins that.
- **8 axis slots** — SDL reports `get_numaxes() == 8` on `default` and each
  responds to its firmware axis (Linux collapses the second bare
  `Usage(Slider)`, `s2`, a strict xfail on the rig).
- **Buttons**: SDL exposes all 64 on `default`, one-to-one — no ~79-code
  ceiling like the Linux gamepad keycode block.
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

**Rumble / force-feedback: unsupported on both platforms**, confirmed via
`sdlgamepad.rumble()` here (pygame `Joystick.rumble()` → `False`) and
`SDL_JoystickRumble()` on the rig (`rc=-1`, `"That operation is not
supported"`). Root cause on both: this HID report descriptor has no
force-feedback usage, and neither platform's SDL backend has a hardcoded
driver for this custom VID:PID to fall back on. `test_rumble.py` /
`test_sdl_rumble_unsupported` pin this as a documented limit — they start
failing (usefully) if the descriptor ever gains real FF support.

### Latency — first run (macOS 26, esp32dev, `minimal`, n=100)

```text
link: interval 30 ms, MTU 255      ping RTT (serial) p50 3.6 ms
ble  p50 23  p90 78  p99 173  max 229   (ms)     dropped 0
```

p50 ≈ half the connection interval + stack, in line with the rig's ~19 ms
median (the rig's interval is 48.75 ms, this one 30). The **tail** is the story
— p99 ~170 ms vs the rig's ~20–68: macOS isn't a real-time BLE-HID host, and
the userspace hidapi read adds its own jitter. 0 dropped over 100 presses.

## Setup

**Python 3.10–3.13** (tested on 3.13) and a USB-serial driver for
your board's bridge (CP210x / CH34x — usually built into macOS; vendor VCP on
Windows).

```bash
cd desktop
python3.13 -m venv .venv        # a 3.10-3.13 interpreter; `uv venv` needs --seed for pip
.venv/bin/pip install -r requirements.txt        # Windows: .venv\Scripts\pip
```

## HIL Desktop: the same, point and click (macOS)

For anyone who'd rather not use Terminal: double-click **`HIL Desktop.command`** in this folder (Finder). The first
time, it makes the `.venv` and installs `requirements.txt`, then opens a page in the browser. Keep its Terminal
window open while you use the page; closing it quits. By hand: `.venv/bin/python hilgui.py`.

The page shows:

- **Boards**: every board plugged in over USB. **Check** asks one what it runs and whether it's paired to this
  Mac; **Blink LED** flashes its activity LED, so you know which board is which (a build with
  `HIL_LED_PIN_<BOARD>`, see [docs/rig-hardware.md](../docs/rig-hardware.md); `2` on most esp32dev boards).
  **Run tests** is one full run. **Pair** and **Forget & re-pair** are `pair-assist.py --auto` and
  `--forget --auto`. **Flash firmware** flashes a bundle from `../bundles/`. Boards are checked by themselves
  when they show up, and only bundles for the board's own type are offered: the page and the flash job both
  refuse another board's bundle (a board that doesn't answer gets every bundle, and esptool's chip check). It
  hides UART-console C3/S3 bundles from a board on its USB port (see "Unattended macOS runs" below). On a
  multi-slot board you pick the slot it goes into (`flash.py --slot`), or leave it to a free or the least
  recently used one; the pairing is kept either way.
  **Boot slot** lists the board's OTA slots (multi-slot layout, [docs/multislot-ota.md](../docs/multislot-ota.md))
  by the bundle each holds, and restarts it into another one (`BOOT <n>`, pairing kept), so a run can test an
  older or newer firmware without flashing. **Automatic runs** installs, updates,
  starts or removes the board's launchd agent (`unattended/install-agent.sh`).
- **Soak**: rounds of runs, one per ticked board per round, with a pause between rounds. Stop ends it after the
  current run writes its results.
- **Recent runs**: `results/unattended/runs.jsonl`, newest first. Click one for its `pytest.log`.
- **Setup**: the parts of the host checklist below that a program can check, and where results are sent
  (`HIL_RESULTS_COPY_TO`, used by runs started here and by agents installed from here).

It wraps the same scripts this README describes and adds no test logic. A run started from the page is an
`unattended.py --force` run, so its results land where every other run's do. One job runs at a time; while it
talks to a board it holds `unattended.py`'s lock, so an agent that starts meanwhile skips instead of opening the
same port, and tries again at its next interval. The
page is served on 127.0.0.1 only, and its address carries a key made at each start: another web page can't start
anything.

### Bundles for this Mac

The page's Flash list reads `../bundles/` (gitignored: local to this Mac), and so does `tester/flash.py`. Building
needs PlatformIO and a library checkout (the builder's setup; [docs/rig-setup.md](../docs/rig-setup.md)). For a
release's firmware, make a worktree of the rig at the tag and one of the library at the release's `lib_sha` (any
release bundle's `manifest.json`), and give the rig worktree a `hil_config.local.toml` whose `[rig] lib_dir` is the
library worktree. Then, from the rig worktree's root (`<repo>` is this checkout):

```bash
# esp32dev: activity LED on the onboard GPIO2
HIL_LED_PIN_ESP32DEV=2 HIL_BUNDLES=<repo>/bundles/mac builder/build.sh --boards esp32dev \
  --profiles "default minimal maxbtn maxfeat specials sinput" --name "HILmac esp32dev"

# ESP32-C3 on its USB-C port: the USB-console build, LED on GPIO8
PLATFORMIO_BUILD_FLAGS="-DARDUINO_USB_MODE=1 -DARDUINO_USB_CDC_ON_BOOT=1 -DHIL_BATTERY_SWEEP_MS=15000" \
  HIL_LED_PIN_ESP32C3=8 HIL_BUNDLES=<repo>/bundles/mac builder/build.sh --boards esp32c3 \
  --profiles "default minimal maxbtn maxfeat specials sinput" --name "HILmac c3"
```

- **Profiles** are described at the top of [hil_config.toml](../hil_config.toml). `sinput` bundles land in
  `bundles/mac/matrix/`.
- **The name** keeps a desk board apart from the rig's `HILpad` boards. Bluetooth reaches between rooms: in the
  v0.15.0 validation a rig observer took a desk C3 for one of its own (CHANGELOG, Unreleased).
- **The LED** is optional (`docs/rig-hardware.md`): left out, the build has none and Blink LED says so. A C3
  SuperMini's LED is wired the other way round, so it stays lit and blinks off.
- **A C3 or S3 on its USB-C port** needs the USB-console flags. A build without them talks on the UART pins and
  goes silent over the cable; the page hides such bundles for a board on its USB port.
- **Release bundles** (the release's firmware tarball) are rig builds: `HILpad` names and UART-console C3/S3. They
  work on an esp32dev; rename it afterwards with `NAME <text>`.
- **Another profile changes the HID layout** the Mac has stored: after flashing or booting one, use **Forget &
  re-pair** (or `pair-assist.py --reconnect`, step 4 of "Re-flashing a board on the Mac" below).

## Firmware — use the `local` profile

The tester never compiles (same rule as the rig) — it flashes a **bundle**.
Build one for the **`local`** profile: it's a small classic-gamepad layout
(4 btn / 1 hat / X-Y) that is **not in the CI matrix**, and it advertises as
**`HILdev <board>`** instead of `HILpad <board>` — so your board doesn't clash
with the reference rig's gamepads in the Bluetooth list.

```bash
# from the repo root -- needs PlatformIO + the library checkout (rig setup)
HIL_BOARDS=esp32dev HIL_PROFILES=local builder/build.sh
# -> bundles/esp32dev-local-<sha>/

# sharing BLE space with a rig / another dev? name yours (<= 18 chars) --
# $HIL_DEVICE_NAME in the env, or --name (--name wins):
HIL_DEVICE_NAME="HILdev clt" HIL_PROFILES=local builder/build.sh
builder/build.sh --profiles local --name "HILdev clt"
```

The board reports whatever it ended up with over serial — `NAME?` (or `pair-assist.py`).

`../tester/flash.py` flashes the bundle with `esptool` (the `flashed` fixture
calls it). Or flash by hand / with the rig and pass `--no-flash`. The board
reports its own advertised name over serial — `NAME?`, or
`python -m serial.tools.miniterm <port> 115200`.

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
and move axes on a bonded gamepad. Neither SDL nor hidapi **seizes** the device,
so the OS still routes that input to the foreground app — but a gamepad's
buttons/axes do nothing in Finder / Terminal / an editor, so on a dedicated
tester box it's a non-issue. A hard lock (nothing else sees the device) needs
`IOHIDDeviceOpen(kIOHIDOptionsTypeSeizeDevice)`, which on macOS requires running
as **root**; not done here. The Linux rig doesn't seize either.

`-m sdl` runs headless (a game controller needs no macOS permission). If `-m
hid` skips with *"no input reports arrived"*, grant **Input Monitoring** to the
venv Python (System Settings ▸ Privacy & Security ▸ Input Monitoring ▸ **+** ▸
`…/desktop/.venv/bin/python3`).

Write path-valued options with `=` (`--bundle=../x`, not `--bundle ../x`) — a
bare path arg pointing outside `desktop/` makes pytest walk up loading
`conftest.py` files and trip over the Linux-only `../conftest.py`. Or sidestep
it with env vars: `HIL_PORT` / `HIL_PROFILE` / `HIL_BUNDLE` / `HIL_FLASH_PORT`
(all four options fall back to these).

### `-m unity`: what a Unity game sees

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

### `-m sinput`: what an SDL3 game sees of an SInput gamepad

`tests/test_sinput.py` runs [`sdl3probe`](https://github.com/LeeNX/sdl3-sinput-probe) against a board flashed with
`sinput`, with the same steps, output checks and known gaps as the rig's `tester/sdl3_compare.py`
([docs/sinput.md](../docs/sinput.md)):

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

### One-time BLE pairing (only for the `PEERINFO?` check, and later steps)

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

## Unattended macOS runs (in progress)

The goal is for the Mac to run the desktop suite by itself while no one is using it. What we know so far (macOS
27.2.1, ESP32-C3 named `HILmac c3`, 2026-12-15):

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
  macOS 27. Full write-up: [docs/macos-sdl.md](../docs/macos-sdl.md).
- **Keep the pairing on both sides.** If the board loses its bond (`CLEARBONDS`, `WIPE`, `FACTORYRESET`), the Mac
  keeps its keys and every connect fails with "Peer removed pairing information" (CBError 14). Turning Bluetooth
  off and on doesn't clear it. Only **Forget This Device** in System Settings does, done while the board is
  disconnected. A Forget done while connected doesn't stick. `blueutil --unpair` returns 0 but does nothing.
- **The C3 needs a USB-console build.** The rig's C3 bundles put hil_runner's console on UART0 (GPIO21/20). For a
  C3 on USB-C only, build with
  `PLATFORMIO_BUILD_FLAGS="-DARDUINO_USB_MODE=1 -DARDUINO_USB_CDC_ON_BOOT=1 -DHIL_BATTERY_SWEEP_MS=15000" builder/build.sh --boards esp32c3 --name "HILmac c3"`.
  `HIL_BATTERY_SWEEP_MS` is optional. It steps the battery level 100 → 0 → 100 by 10 every 15 s while connected,
  so the Mac's Bluetooth menu shows a live link at a glance. `BATTERY <n>` (the GATT tests) pauses it;
  `BATTERY SWEEP` resumes it.

### Host setup checklist

Each is a one-time step on the Mac, by a person, unless marked otherwise:

| What | Where | Why |
|---|---|---|
| A user logged in, and able to log in again after a reboot | FileVault is on, so a reboot waits at the login window for a person | Bluetooth HID, TCC grants and dialogs all live in a logged-in session |
| System sleep off | `pmset -g` shows `sleep 0` (already so on this Mac) | a sleeping Mac drops the link; a run also holds `caffeinate -i` |
| Board paired once | bleak connect, then the "Connection Request" dialog's Connect: by hand, or `pair-assist.py --auto` | blueutil can't make a first BLE pairing |
| **Accessibility** for the process that presses Connect | System Settings > Privacy & Security > Accessibility: add VS Code / Terminal for hand runs, and the launchd agent's program (e.g. `/usr/bin/osascript` or the venv Python) for unattended runs | UI scripting (System Events) can't press another app's buttons without it |
| **Bluetooth** for the Python that runs bleak | the prompt on first use, or Privacy & Security > Bluetooth | CoreBluetooth connects and GATT reads (`-m gatt`, the pairing trigger) |
| **Input Monitoring** for that Python | Privacy & Security > Input Monitoring > + `desktop/.venv/bin/python3` | raw HID reports (`-m hid`) |
| `brew install blueutil` | Homebrew | reconnect a paired board, power-cycle Bluetooth |
| A launchd agent (LaunchAgent, not LaunchDaemon) to start runs | `unattended/install-agent.sh` (below) | a LaunchAgent runs in the logged-in session, so the grants above apply to it; ssh sessions don't get them |
| Only run when idle | `ioreg -c IOHIDSystem` `HIDIdleTime`, checked by the run itself | don't press buttons on someone's desktop |

Grants are per program path: a new venv, or a different Python, needs them again.

### Running it

`unattended.py` is one run. The agent starts it every few minutes, and each start decides whether to run:

- **Skip** if another run holds the lock, if the last run started less than `--cooldown` hours ago (default 4), or
  if the keyboard, mouse or trackpad was used in the last `--idle` minutes (default 15, from `ioreg` `HIDIdleTime`).
- **Run:** it holds the Mac awake (`caffeinate -i`) and turns Bluetooth on. Then it brings the board's link up:
  `blueutil --connect` by name; if that fails, `pair-assist.py --auto` when the board has no bond. When the board
  still holds one, it may be a half bond: the board keeps keys the Mac has lost, and only forgetting and re-pairing
  mends it. blueutil can't tell that from a good pairing that's slow to come back, and Forget destroys a good one,
  so the run waits: when the last run on this port, with the same board, also ended with no link while bonded,
  this one runs `pair-assist.py --clear-bonds --forget --auto`. (`--clear-bonds` because, with no link, Forget can't
  make the board drop its side; a desktop board bonds with this Mac only.) `--forget` presses through System
  Settings, so it needs an unlocked screen; on a locked one the run still ends "no BLE link" and the next run tries
  again. A pair-assist that runs past 5 minutes is killed, so it can't hold the run lock. It then
  runs the suite with `--no-flash` and the board's own profile, with a 30-minute limit.
- **Results** go to `results/unattended/<UTC time>/`: `pytest.log`, `junit.xml` and `summary.json`.
  `results/unattended/latest` points at the newest run, and `results/unattended/runs.jsonl` gets one line per run.

```bash
.venv/bin/python unattended.py --port=/dev/cu.usbmodem11101 --dry-run   # would it run now?
.venv/bin/python unattended.py --port=/dev/cu.usbmodem11101 --force     # run now, ignoring idle and cooldown

unattended/install-agent.sh --port /dev/cu.usbmodem11101                # load the agent: every 15 min, 15 min idle, 4 h apart
unattended/install-agent.sh --port ... --unity-probe ~/UnityProbe.app   # with the -m unity lane
unattended/install-agent.sh --kick                                      # start a run now (the checks still apply)
unattended/install-agent.sh --kick --now                                # start a run now, skipping idle and cooldown once
unattended/install-agent.sh --status                                    # launchd's view and the last run
unattended/install-agent.sh --uninstall
```

The agent is `~/Library/LaunchAgents/local.esp32-ble-gamepad-hil.desktop.plist`, and it logs to
`~/Library/Logs/esp32-ble-gamepad-hil/agent.log`. It starts the venv Python directly, so macOS asks about, and
records grants for, that Python rather than a shell.

`--kick --now` runs under launchd, with the agent's grants and environment, while you're using the Mac. It leaves
`results/unattended/.force-<port name>` and the next start on that port takes it and runs as `--force`. A start
that finds another run holding the lock leaves the marker for the one after. Nothing needs focus: SDL, raw HID and
GATT read the gamepad whichever app is in front. The gamepad's button presses do reach the app in front, though, as
they would from any gamepad, and a first pairing still shows the "Connection Request" dialog. Settings in the plist become `HIL_PORT`, `HIL_UNITY_PROBE`,
`HIL_UNATTENDED_IDLE_MIN`, `HIL_UNATTENDED_COOLDOWN_H` and `HIL_UNATTENDED_MARKERS`.

First runs (2026-12-15, ESP32-C3 `default`): forced from a terminal, 29 passed and 20 skipped in 77 s; under launchd
(agent kicked), the same 29 and 20 in 107 s. The skips were SDL (no joystick, before
[docs/macos-sdl.md](../docs/macos-sdl.md)'s fix; a terminal run now gives 41 passed, 8 skipped), Unity (no probe
build yet) and Feature Report (`default` has none). Under launchd, macOS asked once for **Bluetooth** access for the venv's Python
(needed by bleak's GATT tests); allowing it was the only prompt. Raw HID (`-m hid`) passed with no prompt.

**With the screen locked** (2026-12-15, idle 5 min, every 1 min, no cooldown): 4 runs back to back, each 41 passed and
8 skipped in about 173 s. SDL, raw HID and GATT all get the gamepad's input on a locked Mac. The gamepad's input wakes
the display (`bluetoothd` asserts "Bluetooth LE HID Activity"), which stays on the lock screen; it doesn't reset
`HIDIdleTime`, so the idle check still passes on the next run.

### More than one board

Boards bonded to one Mac share the VID/PID, so the suite picks its board by the advertised name (`NAME?`): hidapi's
product string and SDL's joystick name both carry it. Give each board a name of its own: hil_runner's
`NAME <text>` stores one, no rebuild needed (e.g. a release bundle renamed `HILmac esp32dev`, so it doesn't clash
with the rig's `HILpad esp32dev` nearby). Then one agent per board:

```sh
unattended/install-agent.sh --board c3 --port /dev/cu.usbmodem11101 [--copy-to <host:dir>]
unattended/install-agent.sh --board esp32dev --port /dev/cu.usbserial-1130 [--copy-to <host:dir>]
unattended/install-agent.sh --board esp32dev --status     # --kick / --uninstall take --board too
```

They share the run lock, so runs take turns; the cooldown is per port, so one board's run doesn't hold the other's
back.

### Re-flashing a board on the Mac

Done this way on 2026-12-15 (esp32dev, `local` from v0.13.0). Commands run from `desktop/` unless a step says
otherwise. `<label>` is the agent's: `local.esp32-ble-gamepad-hil.desktop` for one installed without `--board`,
`local.esp32-ble-gamepad-hil.desktop.<board>` for one installed with it.

1. **Stop its agent**, so a run doesn't open the port mid-flash. Unload it and keep the plist:
   `launchctl bootout gui/$(id -u)/<label>`.
2. **Get a bundle.** A release has `default`, `maxbtn`, `maxfeat`, `minimal` and `specials` bundles, and `sinput`
   under `matrix/`, but no `local`. Download the firmware tarball and `SHA256SUMS`, then check the tarball:
   `grep firmware SHA256SUMS | shasum -a 256 -c -`. For `local` at a release, build it from the tag against the
   library commit in a release bundle's `manifest.json` (`lib_sha`): a worktree of each, a
   `hil_config.local.toml` in the rig worktree pointing `lib_dir` at the library one, then, from the rig
   worktree's root, `builder/build.sh --boards <board> --profiles local --name "<name>"`. On this Mac, tags
   before `8bc07be` need that commit's `build.sh` (idedata first), or the build loses its artifacts. A C3 on
   USB-C alone needs the USB-console flags (above).
3. **Flash**: `.venv/bin/python ../tester/flash.py <bundle> --port <port>` (a C3 on its USB port:
   `--console-port <port>` too). Settings in NVS usually survive, so a board renamed with `NAME` keeps its name
   and its bond. Not when `flash.py` converts the board from another partition layout (it says `convert`), or
   with `--wipe-settings`: both write a blank NVS, so set the name again (`NAME <text>`) and pair again as for a
   new board. A release bundle on a fresh board advertises `HILpad <board>`, the rig's name, so rename it.
4. **Pair again if the HID layout changed** (another profile, or buttons/hats/axes moved). The Mac keeps the old
   HID descriptor, so SDL and hidapi see the old layout. With the board still bonded,
   `.venv/bin/python pair-assist.py --port=<port> --reconnect` is enough and needs no screen. If that doesn't
   take, or the Mac logs "Peer removed pairing information", use
   `.venv/bin/python pair-assist.py --port=<port> --forget --auto` (only for names starting with `HIL`; Forget
   any other by hand in System Settings ▸ Bluetooth, then `--auto`. Needs the Settings window on the current
   Space). Same layout: nothing to do, it reconnects by itself. After a fresh pair macOS can hold the bond yet make
   no HID device (seen with `sinput`): pair-assist then reconnects, up to 3 times, until `ioreg` lists the board,
   and exits 3 if it never does (4 if the reconnect couldn't run at all).
5. **Check**: `.venv/bin/pytest -m "sdl or hid" -rs --no-flash --profile=<profile> --port=<port> tests`. The SDL
   and hid tests check the button, hat and axis counts against the profile, but they skip when the board isn't
   linked or this Python lacks Input Monitoring. So read the skip reasons (`-rs`): skips for something the
   profile doesn't have are expected (Feature Report on most, hats on `minimal`, `specials` and `maxbtn`, axes
   on `maxbtn`); any other skip means fix the link or the grant and run it again before going on.
6. **Start the agent again**: `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/<label>.plist`, and
   `unattended/install-agent.sh [--board <board>] --kick --now` for a run straight away.

`--reconnect` turns the Mac's Bluetooth off and on, so every other board drops its link too and reconnects. Once,
after such a reconnect, the C3 on library `ee5245f` stopped advertising and its GATT tests failed until a `REBOOT`
([docs/TODO.md](../docs/TODO.md), "Board stopped advertising while connected"). Run `-m gatt` on the other
boards afterwards too.

### Soak sessions between the suite runs

Between suite runs (every `--cooldown` hours per board), an idle Mac runs the rig's idle soak instead, with its own
Bluetooth as the BLE host. It's the same session as on the rig and the Pi (`host/hil/soakcycle.py`): cycles of
paced button / axis / hat input timed to the host, a `STATS?` sample (heap, uptime, link count), a battery level read
back over GATT, the Output / Feature report round trip on a profile that has them, and an idle wait on the open
link. It writes the same `session.json` and `soak.csv` ([docs/suite-vs-soak.md](../docs/suite-vs-soak.md): how a
soak differs from a suite run). `desktop/soak/test_desktop_soak.py` is the desktop half (so far run on macOS only):

- input is read with hidapi, by the VID/PID the board's profile presents, so latencies are userspace reads, a few ms
  above the rig's evdev timestamps. The board's HID device is the one macOS made for its Bluetooth address
  (`ADDR?`; hidapi's macOS path names that IORegistry entry), at the start and after a reconnect alike, so another
  board with the same name is never taken for it; a board that gives no address isn't soaked;
- the **kept-bond reconnect** is dropped from the board's side: macOS can't drop a BLE HID link short of Forget
  (blueutil's `--disconnect` doesn't see BLE links), so the board gets an accept list that leaves the Mac out
  (`ALLOW`, which disconnects it and keeps the bond), then its own list back. macOS brings the bonded link back by
  itself: about 2 s to the HID device open again. A link that drops by itself is counted, and waited for too;
- `sinput` is read in SInput's own report layout (Input Report 0x01, button 1 at byte 3, the IMU timestamp that
  every report renews left out of the change check), not the library's (`CONFIG?`'s reportId 3), which would count
  every input as dropped. A board whose press doesn't read as button 1 down in its layout isn't soaked: the skip
  names the report IDs and bytes that did arrive (over both start-up presses);
- an axis or hat event is the change of that control's own bytes (the axis `CONFIG?` lists first, hat number
  `hats`), not any change in the report: in the library's layout worked out from `CONFIG?` and checked against
  `RSIZE?`, in SInput's from its fixed offsets. When the layout doesn't add up, any change counts, and
  `session.json`'s `hid.fields_why` says why;
- `session.json` adds `hid` (the device opened, the layout and report ID read, the press report seen at the start)
  and `input_diag` (per input kind: samples, drops, and for the drops the report IDs read meanwhile and the last
  report seen), and the soak runs with `-s`, so `pytest.log` has its `[soak]` lines (one per cycle, one per kind
  with drops).

A session needs the board on serial and its link already up; it doesn't pair or Forget (the suite runs do). It runs
`--soak-min` minutes (default 30; 0 turns soak sessions off), and a port waits `--soak-gap` minutes after its last
(default 30), so each board's agent gets a turn. It stops as soon as someone uses the keyboard, mouse or trackpad
(`HIL_SOAK_USER_IDLE_S`, default 30 s; the gamepad's own input doesn't count) and ends "preempted". Run one now with
`.venv/bin/python unattended.py --soak` (`HIL_SOAK_USER_IDLE_S=0` to keep it going while you're at the Mac).

Each session is a folder in `results/unattended/` (`<host>-<board name>-<UTC time>/`: `session.json`, `soak.csv`,
`summary.md`, `pytest.log`), shipped like a run once it has ended. It adds no line to `runs.jsonl`, which stays the
suite runs' record. One that ran no cycle (no link, a profile hidapi can't open) is removed, and one a killed run
left open is closed as killed at the next start. On the tester, `tester/soak-scheduler.sh` files the sessions that
arrive into the soak records (`host/hil/soak.py import`), under the Mac's host name and its boards' advertised
names (the Mac's boards are its own, not the rig's). `soak.py report` names it on a "Desktop hosts" line, and the
release notes' soak section counts it.

### What a run records, and where it goes

Each run writes `observations.json` beside `junit.xml` (`desktop/observe.py`; any run can, with
`--observations=<path>` or `$HIL_OBSERVATIONS`). It holds what the host showed, not only pass/fail:

- `host`: OS and build, machine model, the Bluetooth controller (chipset, firmware), Python and the input libraries'
  versions. No user names or addresses.
- `board`: hil_runner's `ID?`, `NAME?` and `CONFIG?`.
- `observations`: what the fixtures saw, recorded before any skip, for example `sdl.joysticks`, `sdl.hints`,
  `sdl.dut` (SDL's name, GUID and button / axis / hat counts), `hid.open`, `hid.reports_flow` and
  `gatt.device_info` (or why it timed out).
- `outcomes`: every test's result, with the skip or failure reason.

To collect results from several Macs in one place, set `HIL_RESULTS_COPY_TO` (an ssh `host:dir`, or a local dir).
After each run, `unattended.py` sends every run directory not yet sent to `<dir>/<host id>/` with rsync, plus
`runs.jsonl`. A run that couldn't go is sent with a later one, or at the next agent check. `HIL_RESULTS_COPY_KEY`
picks an ssh key; `HIL_RESULTS_HOST_ID` overrides the host's folder name. The destination is never stored in the
repo: give it to the agent with `install-agent.sh --copy-to <host:dir>` (it goes into the agent's plist), or send
what's waiting by hand with `HIL_RESULTS_COPY_TO=<host:dir> .venv/bin/python unattended.py --ship-only`.

Shipping runs nothing on the far end but rsync, so it works with a key that can do nothing else. Give the Mac its own
key and, on the receiving host, an account whose `authorized_keys` line pins it to write-only rsync into one
directory:

```text
restrict,command="/usr/bin/rrsync -wo -no-del /srv/hil-results/<this Mac>" ssh-ed25519 AAAA… <this Mac>: results
```

Then `--copy-to <account>@<host>:` (an empty dir: rrsync roots it in that directory) and `--copy-key <its private
key>`. The key can't open a shell, read anything back, or delete. `-wo` without `-no-overwrite`, because `runs.jsonl`
is sent again as it grows. A remote destination folder must already exist: rsync makes only the `<host id>` folder
inside it.

**From the agent, shipping goes through a relay.** macOS's Local Network privacy refuses a LaunchAgent's Python any
connection to the LAN, and every process it starts (rsync, ssh), with `No route to host`. It never asks, and a
Homebrew Python's ad-hoc signature changes with each upgrade, so there's nothing to grant it. The same copy works
from a Terminal or VS Code shell, because there the terminal app holds the permission. Apple's own programs aren't
held back, so for a remote `--copy-to`, `install-agent.sh` also installs a ship relay: a second LaunchAgent
(`local.esp32-ble-gamepad-hil.desktop.ship-relay.<id>`, one per destination host and key) that runs only
`/bin/sh` and `/usr/bin/ssh -N -M`, a master connection to that host, kept up by launchd (restarted a minute after
it drops). The
board agent gets `HIL_RESULTS_SSH_RELAY` (the master's socket), and its rsync's ssh talks to that socket, not the
network. `install-agent.sh --status` says whether the relay is up; its log is
`~/Library/Logs/esp32-ble-gamepad-hil/ship-relay-<id>.log`. While it's down, the agent's copies fail and wait for a
later one, as with the host down. `--no-relay` leaves it out, for a destination that isn't on the local network. The
relay goes when the last agent that ships through it is uninstalled.

## Remote runs

Deferred. For now a desktop tester is driven **by hand** on the box itself (or
over plain `ssh` if you enable Remote Login / OpenSSH Server — it's just
`pytest` in a venv). A self-hosted CI runner or a tailnet SSH target like the
Pi rig is a later step, once the behavioural layer exists.
