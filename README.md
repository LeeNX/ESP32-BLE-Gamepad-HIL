# ESP32-BLE-Gamepad — hardware-in-the-loop test rig

An ESP32 runs the `hil_runner` firmware; this harness drives it over USB serial
and asserts the resulting BLE HID + GATT behaviour on a Linux host. It answers
what the [library](https://github.com/LeeNX/ESP32-BLE-Gamepad)'s compile-only CI
can't: does `press(5)` actually produce one distinct key event on a host, do
axes / hats / special buttons map correctly, does the Device Information / PnP /
battery data reach a GATT client, does the generated HID report descriptor
arrive intact, and how fast do reports get through the air.

## Built on

This rig exists because of two open-source projects, and it tests both of them:

- **[ESP32-BLE-Gamepad](https://github.com/lemmingDev/ESP32-BLE-Gamepad)** by
  lemmingDev, the Arduino library that turns an ESP32 into a BLE HID gamepad.
  It's the code under test: every `hil_runner` bundle is built against it, and
  the suite checks what it puts on the air. CI builds
  [LeeNX's fork](https://github.com/LeeNX/ESP32-BLE-Gamepad) by default, where
  the HIL-driven changes land before going upstream. Any repo/ref can be
  tested instead (`lib_repo` / `lib_ref`).
- **[Bluepad32](https://github.com/ricardoquesada/bluepad32)** by Ricardo
  Quesada, the ESP32 gamepad *host* library. Flashed onto a rig board as the
  observer, it is the second, independent host, alongside Linux/BlueZ. Every
  board is checked against it as a gamepad on the `minimal`, `maxfeat` and
  `sinput` profiles ([Observer matrix](#observer-matrix-bluepad32)). The matrix's per-profile
  "gaps" also record what Bluepad32 does and doesn't expose from a generic HID
  gamepad.

Thanks to both projects and their contributors.

The rig is split into two roles so the BLE host can be a small, cheap Linux
box (an up-cycled 1-litre PC, or a Raspberry Pi for one or two boards) that
doesn't need to build firmware:

```text
 BUILDER (CI runner / dev machine)          TESTER (Linux box + ESP32 + BLE)
 ┌────────────────────────────┐   bundle   ┌──────────────────────────────────┐
 │ builder/build.sh:          │  (rsync/   │ tester/test.sh:                  │
 │  pio run  (lib under test) │   CI       │  tester/flash.py  (esptool only) │
 │  -> bundles/<b>-<p>-<sha>/ │  artifact) │  pytest  (pyserial+evdev+bluez   │
 │     *.bin + manifest.json  │───────────►│         +dbus-fast)              │
 └────────────────────────────┘            │   USB─► ESP32 ─BLE─► /dev/input/ │
                                           │  -> results/ junit + bench + svg │
                                           └──────────────────────────────────┘
```

- **builder** needs PlatformIO. `builder/build.sh` compiles `hil_runner`
  against the library under test and writes a **bundle**: the flashable `.bin`
  parts + `manifest.json` (chip, flash offsets, sha256s, lib git sha).
- **tester** needs only `esptool` + the pytest deps (all pure-Python /
  lightweight — fine on a Pi or a small PC). `tester/test.sh` flashes a bundle and runs the
  suite.
- Command injection is over USB serial, **not** BLE — an independent channel,
  so the harness never depends on the thing under test being up.

BlueZ on the tester is one host. The **observer matrix** adds a second: another rig
ESP32 running [Bluepad32](https://github.com/ricardoquesada/bluepad32), the
controller library many ESP32 projects use as their host, pairs with a gamepad
board and reports what it parsed. Each board takes turns as that observer, so
every board is checked by both hosts — see
[Observer matrix](#observer-matrix-bluepad32).

The library repo drives this end to end with its `scripts/hil.sh` (build,
push to the tester, run, pull results). One box can be both roles
(`./run.sh` does builder then tester locally).

## Layout

| Path | What |
|---|---|
| `firmware/` | PlatformIO project — `hil_runner` serial-command firmware, `hil_profile.h` layout profiles (see below) |
| `builder/build.sh` `builder/make_bundle.py` | compile → firmware bundle(s) → optional `--push` rsync to the tester. Library path comes from `$HIL_LIB_DIR` (exported from `rig.lib_dir`) |
| `firmware/observer/` | the Bluepad32 **observer** firmware — an ESP-IDF project whose `observer.c` prints what Bluepad32 parsed as `HIL ...` lines; Bluepad32 itself stays outside the repo (see [Observer matrix](#observer-matrix-bluepad32)) |
| `builder/build-observers.sh` `builder/fetch-bluepad32.sh` | build the observer bundles (`bundles/matrix/<board>-bp32obs-*`) against the Bluepad32 pinned in `[observer]`, fetching it when no checkout of your own is configured |
| `tester/bootstrap-host.sh` (root) `tester/bootstrap.sh` (user) | tester provisioning, split: privileged half (apt / bluetooth / groups / udev) vs unprivileged half (venv / config / health check) |
| `tester/flash.py` `tester/test.sh` | flash a bundle (multi-slot: boot it from the board's OTA slot cache when it's already there, else write just the app — `docs/multislot-ota.md`), run the suite + benchmark, write `results/`; SKIPs a board the tester doesn't have |
| `tester/slot.py` | list / verify / switch a board's OTA slots over its console |
| `tester/test-all.sh` | loop `tester/test.sh` over every bundle in `~/hil-bundles`, retrying a failed bundle up to `$HIL_RETRY_COUNT` times (default 3, doubling `$HIL_RETRY_PAUSE`-second pause between each, default 15s — both overridable); a solo/sequential retry (including `--bench`) also restarts the BT adapter first (unsafe during `--by-board`'s parallel phase 2, so that path skips it — see `recover_adapter` in the script); `--by-board` runs the boards as parallel lanes (functional only, what CI runs by default); `--bench` is the sequential sweep (weekly + at release) |
| `tester/test-matrix.sh` | the observer matrix: rotations of one observer + two gamepads, BlueZ and Bluepad32 lanes, USB health guards per step; writes `results/matrix-verdicts.md` |
| `tester/sinput_hil.py` `tester/bp32_hil.py` | the `sinput` profile under hid-generic and under the `sinput` kernel driver (`--latency` times every input path); what a Bluepad32 observer parses from a gamepad |
| `tester/sdl3_compare.py` `tester/bootstrap-sdl3.sh` | what an SDL3 app sees of the `sinput` profile: SDL's HIDAPI driver vs its evdev path, under both kernel drivers (report-only); installs the pinned `sdl3probe` |
| `tester/rfc2217_serve.py` `tester/remote-host-check.sh` | test the rig's boards from a second BLE host (manual): the rig serves the board consoles over RFC2217 through an ssh tunnel, and the remote host runs the suite plus kept-bond reconnect rounds; see [`docs/remote-ble-host.md`](docs/remote-ble-host.md) |
| `tester/rig-lock.sh` `tester/rig-status.sh` `tester/rig-kill.sh` `host/hil/riglock.py` | one-rig `flock` + run-status file — serialise CI and local runs; `rig-status.sh` shows who/what is running, `rig-kill.sh` aborts it (see [CI](#rig-lock--status)) |
| `host/conftest.py` `host/hil/` `host/tests/` | the pytest suite. Helpers: `serialdev`, `evdev_utils`, `bluetooth`, `gatt` (DIS/PnP/battery over BlueZ D-Bus), `hidraw` (Feature/Output reports + descriptor), `latency`+`bench`, `pathlatency` (one report timed on several input paths), `sysinfo`, `detect` (present boards), `usbhealth` (USB bus guard), `names` (exact board-name matching), `charts`, `summarize`, `matrixsummary`, `healthsummary` (rig health for the job summary) |
| `hil_config.toml` (+ gitignored `hil_config.local.toml`) | per-machine ports, ssh host, builder board/profile matrix, per-board `enabled` |
| `run.sh` | one-box: build all bundles then flash+test each |
| `scripts/release.sh` `scripts/make-release-artifacts.sh` | cut a rig release (`VERSION` + `CHANGELOG.md` → tag → `release.yml`); see [RELEASE.md](RELEASE.md) |
| `scripts/update-goldens.py` | rebuild + reflash a board per profile, read `RMAP?` over serial, rewrite `firmware/golden/<profile>.hiddesc` — after an intentional descriptor change |
| `.github/workflows/hil.yml` `release.yml` `observer.yml` | CI: build the firmware and the observers in parallel → SSH-to-tester suite + observer matrix; tag → firmware/suite release; `observer.yml` also builds the observers on its own whenever their sources change |
| [`docs/TODO.md`](docs/TODO.md) | parking lot for coverage gaps + infra ideas — nothing planned, pick up if the data's wanted |

### Compile profiles (`firmware/include/hil_profile.h`)

| Profile | Layout | Why it's there | In CI |
|---|---|---|---|
| `default` | 64 btn, 4 hat, 8 axis (0..32767) | what most people run — the known-good baseline (mirrors `TestAll.ino`) | release |
| `specials` | 16 btn, X/Y axis (**−32767..32767**), 8 special buttons, **Output + Feature reports** | the fragile, least-exercised surface in one flash: special usages, signed axes (`test_ranges` negative rail), and the O/F report plumbing (`setEnable{Output,Feature}Report`) | weekly + release |
| `maxbtn` | 128 btn, no hats/axes | the largest layout the HID transport currently supports — the library's 128-button ceiling | release |
| `minimal` | 2 btn, X/Y axis | smallest input report — the latency-curve low-end anchor | every push |
| `maxfeat` | 16 btn, 1 hat, 6 axis (x/y/z/rx/ry/rz), accelerator + brake, home + back | max *features* rather than max buttons: everything Bluepad32's generic HID parser maps, in one descriptor (button 16 is the first it drops). The observer matrix's "max" profile; `maxbtn` still pins the library's 128-button ceiling | every push |
| `sinput` | SInput mode: 25 btn, 1 hat, sticks x/y + z/rz, triggers rx/ry, start/select/home, IMU, RGB, rumble, touchpad; VID/PID `2E8A:10C6` | for SInput-aware observers (SDL3 with the SInput hint, Bluepad32). Drives the SInput-only commands (`MOTION`, `TOUCH`, `RUMBLE?`, `RGB?`, `PLED?`). Needs a library with `GamepadMode::SInput` (0.8.0+). The pytest suite doesn't run it: [`tester/sinput_hil.py`](#sinput-sinput-profile-testersinput_hilpy) and the observer matrix do | every push (quick observer matrix) |
| `local` | 4 btn, 1 hat, 2 axis | **ad-hoc, not built by CI** — for local developer smoke tests ([`desktop/`](desktop/)). Advertises as `HILdev <board>`, not `HILpad <board>`, so a dev board doesn't clash with the rig | never |

Every push runs `minimal` and `maxfeat` through the suite and `sinput` through
a quick observer matrix; the weekly `schedule` adds `specials` (plus the bench
and the full matrix); `default` and `maxbtn` are built at release, which ships
every profile and validates them all first ([RELEASE.md](RELEASE.md)).
`specials` absorbed the old `signed-axes` and `reports` profiles (signed range +
O/F reports cost descriptor bytes, not input-report bytes) and is trimmed to X/Y
with no hat to stay clear of the fixed 150-byte descriptor buffer. `local` is
developer-only — never built by CI or a release.

Each profile is a distinct HID report descriptor; the host caches the descriptor
at bond time, so switching profiles on a board makes the old bond stale and the
harness re-pairs automatically (it records `{mac, profile}` per device in
`~/.cache/esp32-hil/state.json`).

## Setup

### Builder (has PlatformIO)

```bash
git clone https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL ~/src/ESP32-BLE-Gamepad-HIL
git clone https://github.com/LeeNX/ESP32-BLE-Gamepad     ~/src/ESP32-BLE-Gamepad
python3 -m venv ~/.venvs/pio && ~/.venvs/pio/bin/pip install platformio
```

`hil_config.local.toml` on the builder only needs `[rig] lib_dir` / `pio` if
they differ from the template, plus `[tester] ssh_host` / `ssh_user` for
`--push`.

### Tester (has the ESP32 + a BLE adapter)

Bootstrap is split so the CI / test user never needs root:

```bash
git clone https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL ~/ESP32-BLE-Gamepad-HIL

# once, by a host admin -- the only step that touches root:
sudo ~/ESP32-BLE-Gamepad-HIL/tester/bootstrap-host.sh --user <ci-user>

# then as that user, NO sudo -- re-run freely after a requirements.txt change:
tester/bootstrap.sh
```

- `tester/bootstrap-host.sh` (root): apt deps (`bluez` + `rfkill` + `upower` +
  build tools), system locale, the `bluetooth` service + rfkill unblock, adds
  `--user` to `dialout` / `input` / `plugdev`, installs the udev rule for the
  DUT's `/dev/hidraw*` node.
- `tester/bootstrap.sh` (unprivileged): the `~/.venvs/hil` venv from
  `tester/requirements.txt`, the `hil_config.local.toml` stub, a health check.
  It **preflights** the privileged bits and points at `bootstrap-host.sh` if
  they're missing. `--with-host` runs the root half via `sudo` first (handy on
  a dev box); `--skip-preflight` bypasses the check.

Still manual:

- **Host choice**: a Raspberry Pi 3B+ handles one ESP32, maybe two. Its USB,
  Ethernet and any USB storage share one controller, which wedged with three
  boards. The reference rig is now an up-cycled 1-litre PC with USB on its own
  bus. See [`docs/rig-build.md`](docs/rig-build.md) "Choosing a tester host",
  and [`docs/rig-host-selection.md`](docs/rig-host-selection.md) for a buyer's
  guide (host, hubs, Bluetooth dongle, power use, tracking down USB resets).
  [`docs/hardware-tested.md`](docs/hardware-tested.md) lists every part tried
  on the rig, what didn't work and why; reports from other rigs are welcome.
- **Power**: a Pi 3B+ can't reliably power an ESP32 doing BLE off its own USB —
  brownouts show up as a reset loop that never advertises. Use a **powered USB
  hub** for the ESP32s on any host.
- BLE: a built-in adapter works, but a USB BT dongle is steadier. The
  reference rig's onboard Intel `8087:07da` wedged under parallel pairing
  (`hci0: Controller not accepting commands anymore`). It now runs a TP-Link
  UB500 (Realtek RTL8761BU) with the Intel disabled. See "Bluetooth adapter"
  below.
- `hil_config.local.toml` sets the real `[board.<b>].port`
  (`ls -l /dev/serial/by-id/`; for two bridges with no unique serial number,
  such as two plain CH340s, use `/dev/serial/by-path/` instead, see
  `docs/hardware-tested.md`).

First run pairs the device automatically (`NoInputNoOutput` agent, Just Works).
To pair by hand: `bluetoothctl` → `scan on`, wait for `HILpad <board>`, then
`pair` / `trust` / `connect` and answer the agent prompt `yes`.

#### Bluetooth adapter

`HIL_BT_ADAPTER` picks the controller the suite pairs and talks through. Set
it to the controller's BD address (`18:69:45:F3:4C:D3`) or its hci name
(`hci1`). Prefer the address: it stays the same when the adapter is
re-plugged, while the `hciN` index doesn't. Unset, the suite uses the only
controller if there's just one, or `hci0` (with a warning) if there are
several. Everything follows the setting: the `bluetoothctl` pairing session
(`select`), the D-Bus queries, the GATT reads, the matrix's unbond, and the
health report's `adapter` block.

```bash
PYTHONPATH=host ~/.venvs/hil/bin/python -m hil.bluetooth adapter   # -> hci1 18:69:45:F3:4C:D3
```

It has to be in the environment of the CI's non-interactive ssh session.
On Ubuntu, `/etc/environment` does that (pam_env), so
`HIL_BT_ADAPTER=18:69:45:F3:4C:D3` there is enough. Confirm with
`ssh <rig> 'echo $HIL_BT_ADAPTER'`.

A second controller that's still powered keeps its own bonds with the boards
and can win the reconnect race. So disable the one you're not using rather
than just pointing at the other. A udev rule de-authorizing it by USB
`idVendor`/`idProduct` survives reboots, for example
`ATTR{idVendor}=="8087", ATTR{idProduct}=="07da", ATTR{authorized}="0"`.

### Local (one box)

Do **both** the Builder and Tester setup on one Linux machine, plug in the
ESP32 (via a powered hub), and `./run.sh` builds, flashes and tests in one go.

**The full suite needs a Linux tester box** — it asserts on `/dev/input/event*`
via `evdev` and pairs through BlueZ `bluetoothctl`. On macOS, `builder/build.sh
--push` sends bundles to a Linux tester; the portable slice of the suite also
runs there directly — see [Desktop tester (macOS / Windows)](#desktop-tester-macos--windows).

## Running

```bash
# one box (build + flash + test here)
./run.sh                                       # config defaults, current lib checkout
LIB_REF=some-branch ./run.sh --profiles default
./run.sh --boards esp32dev --profiles "default specials"
./run.sh --profiles default -- -k buttons      # args after -- go to pytest

# split: build on the builder, push, test on the tester
PUSH=1 LIB_REF=some-branch builder/build.sh
tester/test.sh ~/hil-bundles/esp32dev-default-<sha>/ --bench

# pytest directly against a hand-flashed board (no builder needed)
~/.venvs/hil/bin/pytest --board esp32dev --no-flash --port /dev/ttyUSB0
```

Useful pytest options: `--bundle <dir>` (flash a bundle via esptool),
`--no-flash`, `--no-pair`, `--repair` (drop bond + pair fresh), `--profile`,
`--bench` (latency / throughput sweep), `--update-golden` (rewrite the HID
descriptor golden files), `--device-name` (the advertised name, for a board
built with a name override and tested with `--no-flash`).

After an **intentional descriptor change** (a new profile, a changed layout),
regenerate the goldens with [`scripts/update-goldens.py`](scripts/update-goldens.py) —
it builds, flashes one board, reads the descriptor back over serial (`RMAP?` —
no BLE, no Linux), and writes `firmware/golden/<profile>.hiddesc`, refusing any
that overruns the 150-byte buffer. Runs on any dev box with PlatformIO + a wired
board (the tester has no PlatformIO; it only flashes prebuilt bundles):

```bash
desktop/.venv/bin/python scripts/update-goldens.py specials minimal
git add firmware/golden/ && git commit
```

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

### SInput (`sinput` profile, `tester/sinput_hil.py`)

A separate, not-yet-pytest check of the `sinput` profile, with two Linux
observers on one BLE connection: raw `/dev/hidraw` reports under
`hid-generic`, and the [LeeNX/linux-hid-sinput](https://github.com/LeeNX/linux-hid-sinput)
kernel driver (evdev, IMU and touchpad input devices, `power_supply`, force
feedback). It switches drivers by unloading and loading the module while the
board stays connected, then repeats that for `--cycles` rounds and checks
`dmesg`. Driver features it finds missing are printed as `GAP` lines, not
failures.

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

### SDL3: HIDAPI vs evdev (`tester/sdl3_compare.py`)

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
dropped from the list. The exit code is 0 whatever the gaps. The observer
matrix runs it in the `sinput` BlueZ lane right after `sinput_hil.py` (own log
`*-sdl3-*.log`, an `INFO … lane=sdl3` verdict line, and a path table in the
job summary). `HIL_SDL3=0` skips it.

Setup is per user, no sudo: `tester/bootstrap-sdl3.sh` downloads the pinned
release (tag + sha256 in the script) to `~/sdl3/current`. The matrix runs it
for you. HIDAPI also needs the hidraw udev rule from `bootstrap-sinput.sh`.

```bash
tester/rig-lock.sh -- env PYTHONPATH=host ~/.venvs/hil/bin/python tester/sdl3_compare.py \
  "$(python3 host/hil/config.py board.esp32c3.port)" "HILpad esp32c3"
```

First run, 2026-11-24 (esp32c3, library `f97085e5`, SDL 3.4.18, driver 0.4.4,
kernel 7.0): hidapi matches on both kernel drivers, and so does evdev under
`sinput`, apart from its known gaps (no IMU, touchpad or LEDs through SDL's
evdev backend). **evdev under hid-generic** is where SDL goes wrong. Its
guessed mapping turns the hat into `y` and swaps the `z` axis (right stick X)
with `rx` (left trigger). The special buttons never arrive, and there's no
rumble. Known on every path: a released trigger reads 16383, and the battery
level never reaches SDL. Button latency p50 is 8.4–10.6 ms on every path.
evdev reads about 1 ms faster only because SDL stamps an evdev event with the
kernel's time but a HIDAPI report with when it read it.

## Observer matrix (Bluepad32)

BlueZ on the tester is one host. The observer matrix adds a second: another rig
ESP32 running [Bluepad32](https://github.com/ricardoquesada/bluepad32). Flashed
with the **observer** firmware, a board pairs with a gamepad board over BLE and
prints what Bluepad32 parsed — buttons, D-pad, sticks, triggers, IMU, the SInput
feature response — as `HIL ...` lines on its serial console.
`tester/bp32_hil.py` drives the gamepad over serial, checks those lines, and
sends player LED, RGB and rumble back through Bluepad32.

```text
 gamepad A (hil_runner) ──BLE──► BlueZ on tester ──────────────► test.sh / sinput_hil.py   BlueZ lane
 gamepad B (hil_runner) ──BLE──► observer board (Bluepad32) ─USB─► bp32_hil.py              Bluepad32 lane
       ▲ both gamepads are driven over USB serial from the tester
```

**Rotations.** `tester/test-matrix.sh` makes each board in turn the observer and
the next two (in `[matrix].boards` order) the gamepads, then runs each profile
(`minimal maxfeat sinput`) as those two lanes. Over a run every board is
observed by both hosts and runs Bluepad32 once. With more than three boards the
rest sit each rotation out. The four-board rig:

| Observer | BlueZ lane | Bluepad32 lane | Idle |
|---|---|---|---|
| esp32dev | esp32c3 | esp32s3 | esp32dev2 |
| esp32c3 | esp32s3 | esp32dev2 | esp32dev |
| esp32s3 | esp32dev2 | esp32dev | esp32c3 |
| esp32dev2 | esp32dev | esp32c3 | esp32s3 |

**Keeping a run clean.**

- Flashing is serialised (the rig-wide flash lock) and only rewrites a board
  that doesn't already hold the bundle.
- A board's settings region (its BLE bonds) is wiped only when it changes
  firmware family, gamepad ↔ observer, so a gamepad keeps the bond its observer
  holds across profiles.
- The observer is reset when each Bluepad32 lane starts, and wipes its bonds and
  `allow` filter on boot. The reset uses RTS → EN on its console bridge, or the
  board's native USB when the bridge has no EN wiring (the esp32c3's FTDI). A
  board sitting a rotation out is reset first, since it's the previous observer,
  and every observer is reset when the run ends. Otherwise an observer can stay
  linked to a gamepad that another lane, or the next bench, is using.
- `hil.usbhealth` checks the USB bus before the run and after every flash and
  cell; the first unhealthy check stops the run (see
  [ESP32-S3 dual-USB-C setup](#esp32-s3-dual-usb-c-setup)).

**Running it.** With the bundles in `~/hil-bundles` (or `$HIL_BUNDLE_DIR`):

```bash
tester/test-matrix.sh                                          # every rotation, minimal maxfeat sinput
tester/test-matrix.sh --rotations esp32dev --profiles sinput --lanes parallel
tester/test-matrix.sh --boards "esp32dev esp32c3 esp32s3 esp32dev2"
```

Each lane logs to `results/matrix/`, and `results/matrix-verdicts.md` gets one
verdict line per lane carrying its `VERSIONS` (kernel, `sinput` driver,
firmware/library, Bluepad32 build); `python3 host/hil/matrixsummary.py results/`
renders them as Markdown. CI runs the matrix after the suite: a quick one (one
rotation, `sinput`) on every push, the full one weekly — see [CI](#ci).

**Gaps.** A Bluepad32 lane reports inputs Bluepad32 doesn't expose as `GAP`
lines, not failures. Today's are by design. For an unrecognised BLE gamepad
Bluepad32 picks its Android parser, which follows Android's layout: the right
stick is `Z`/`Rz`, so `maxfeat`'s `Rx`/`Ry` aren't read, and there are no C or Z
buttons. Bluepad32's `uni_gamepad_t` has no fields for SInput's paddles,
touchpad clicks, power and misc buttons, and no touchpad.

**The observer firmware.** `firmware/observer/` is an ESP-IDF/PlatformIO
project: Bluepad32 with `observer.c` as its platform, derived from the Bluepad32
HIL rig's host firmware (leenx-foss/antBot-hil) minus its NuS and OTA. Bluepad32
stays outside the repo, like the ESP32-BLE-Gamepad library:
`builder/build-observers.sh` builds against `[observer].bluepad32_dir` when set,
otherwise `builder/fetch-bluepad32.sh` checks out the pinned
`[observer].bluepad32_repo` @ `bluepad32_ref` (upstream 5.0.0-beta1; 5.0.0-beta0
was the first release with the SInput parser) and applies Bluepad32's own
BTstack patch. The bundles are
`bundles/matrix/<board>-bp32obs-<bluepad32 sha8>-<rig sha8>/`; CI
and releases build them in parallel with the gamepad firmware, and releases ship
them.

**The fourth board.** `esp32dev2` is a second classic ESP32 DevKit (onboard
CP2102) with its own firmware name, `HILpad esp32dev2`. It runs in the matrix
only: add it to `[matrix].boards` in `hil_config.local.toml`. It isn't in
`[builder].boards` or CI's board lists.

## Benchmarking (`--bench`)

`test_latency.py` runs one sweep per flashed profile via `host/hil/bench.py`,
recording a JSON blob with an environment fingerprint (distro / kernel / arch /
BlueZ version, load average + CPU temp/freq sampled around the measurement):

- `ping_rtt` — serial PING/PONG baseline (USB-serial + parse overhead).
- `input_latency` — per-event latency for button / axis / hat, host-side, timed
  from the command's serial write: `e2e` from just before it, `ble` from just
  after. Never from the reply, which a serial bridge can hold back well after
  the event (the esp32c3's FTDI, up to 16 ms; before rig 0.4.0 the bench timed
  from it). p50 / p90 / p99 / max, plus a dropped count.
- `clean_rate` — fastest paced rate at which **every** distinct state change
  still reaches the host (≥95% delivery).
- `burst` — `BURST` a few hundred toggles at decreasing gaps; shows where
  NimBLE's TX queue overflows and the ESP32 starts dropping before air.
- `PEERINFO?` connection interval + MTU, `RSIZE?` sizes.

`tester/test.sh` then runs `python -m hil.charts results/` → `bench-table.md`
plus three SVGs (latency vs report size, clean rate per profile, latency
distribution). The pytest gates are deliberately loose — the recorded JSON is
the deliverable. A committed snapshot lives in [`docs/bench/`](docs/bench/).

`--bench-quick` (with `--bench`) runs a shorter sweep — n=40, 3 gap values,
~2 min vs ~6 — for a fast check.

The `bench-table.md` **links** column is how many BLE connections the adapter
was carrying during that sweep (normally `1`); `bench.py` records it as
`adapter_links` so a number taken while another bond lingered isn't mistaken
for a clean solo measurement.

### Findings (3 boards × 5 suite profiles, x86_64 mimir-u26 + UB500, kernel 7.0, BlueZ 5.85)

From the 2026-11-16 snapshot in [`docs/bench/`](docs/bench/README.md) (the
v0.6.0 bundles) on mimir-u26 with its TP-Link UB500 (RTL8761BU) dongle; that
README has the full table and the caveats. The Intel figures below are the
2026-11-11 snapshot of the identical bundles on the same host through its
onboard Intel 8087:07da
([run 42984123196](https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/actions/runs/42984123196)),
so only the Bluetooth adapter differs.

- **Connection interval 7.5 ms on all three boards, MTU 255–256.** The Intel
  negotiated 8.75 ms, and the retired Pi 3B+ gave the esp32dev 48.75 ms with
  the same bundles. The interval is the host/adapter's choice, not the
  library's or the core's.
- Single button press → host: **~7.4–7.6 ms** median on the esp32dev for four
  of its five profiles, **~8.7–8.9 ms** on the esp32c3 and **~6.7–7.4 ms** on
  the esp32s3 (Intel: ~13.5, ~8.9–10.4 and ~4.6–4.7 ms), all solo. The
  esp32dev `default` profile recorded **12.7 ms** this run. That outlier moves
  between profiles from run to run, so it's treated as noise (see the snapshot
  README). The dongle isn't a uniform win at the median: the esp32s3 is
  ~2–2.7 ms slower, but its p99 drops from ~13.7 to **~7.8 ms**, and p99
  improves on every board. **0 dropped** across 200 paced presses per profile.
  The v0.3.0 snapshot's ~17.8 ms for the esp32c3 was a measurement artifact
  (the bench timed from the serial reply, which its FTDI bridge holds up to
  16 ms); figures from before rig 0.4.0 aren't comparable.
- **The kernel driver doesn't change latency.** `sinput_hil.py --latency`
  times the same report on hidraw and evdev, under hid-generic and under the
  `sinput` driver: evdev adds 0.003–0.1 ms over hidraw, and the two drivers
  sit within ~0.1 ms of each other.
- **Latency is flat vs HID report size** (5–28 B) within a board. p99 is
  connection-interval jitter and swings run to run; p50 is the signal. The
  interval bounds *latency*, not paced *rate*: NimBLE sends several packets per
  connection event, and the esp32s3 paces **~403–412 Hz** clean. The esp32c3's
  ~63 Hz is its serial bridge, not BLE.
- **Unpaced `sendReport()` bursts overflow and drop silently** — at gap=0 only
  ~2% of a 500-report burst survives. Don't call `sendReport()` faster than you
  can transmit.
- **Feature Report off-by-one**: the last byte of `setFeatureReportLength()`
  doesn't round-trip (host reads back length−1 data + a trailing zero) — pinned
  as a strict xfail (`test_feature_full_length_roundtrips`).
- **Rig note**: the C3/S3 external USB-UART bridges drop a byte occasionally
  under the burst sweep — ~1 `--bench` run in 5 needed a retry (`SerialDev`
  retries `command()` once; CI retries a failed `--bench`). The functional
  suite is solid on all three.

## Serial protocol (`firmware/src/hil_runner.cpp`)

115200 8N1, one `\n`-terminated command per line, one reply line each. The boot
banner and any debug lines are skipped by the host.

| Command | Reply |
|---|---|
| `PING` | `PONG` |
| `ID?` | `ID hil_runner profile=… board=… built=…` |
| `NAME?` | `NAME <advertised BLE name>` — `getDeviceName()`; `HILpad <board>`, or `HILdev <board>` / a `-D HIL_DEVICE_NAME` override for the `local` profile |
| `NAME <text>` / `NAME -` | `OK name=<name> restarting` (or `… unchanged`) — store (or clear) the advertised name in NVS, ≤ 18 printable chars, and restart to apply it; `ERR range` / `ERR args` / `ERR nvs`. Set by the harness from `[board.<b>] ble_name` (`hil/identity.py`) |
| `ALLOW <addr>[,<addr>…]` / `ALLOW -` | `OK allow=<addrs\|->` — only these hosts may connect (or any host): NimBLE's filter accept list + an advertising connect filter, stored in NVS (the `OK` confirms the stored list), ≤ 4 addresses (each as public and random). Applied at once with no host connected; with one connected, a host the list leaves out is disconnected and the list goes into the controller once nothing is connected; `ERR args` / `ERR range`. Set by the harness to the host under test |
| `BAN CURRENT` / `BAN <addr>` / `UNBAN <addr>` / `BAN -` | `OK ban=<addrs\|->` — keep a host off: the connected one (by identity address, so a host with changing private addresses is caught once it has paired) or an address, ≤ 4, stored in NVS; `BAN -` clears them. A banned host is disconnected as soon as it connects and its bond dropped (enforced by the firmware: the accept list can only allow). The harness lifts a ban on its own host. `ERR notconnected` / `ERR args` / `ERR range` |
| `BAN?` | `BAN <addrs\|->` |
| `IDENT?` | `IDENT stored=<0\|1> allow=<addrs\|-> ban=<addrs\|->` — whether a name is stored (else the built-in one is advertised), the accept list and the banned hosts |
| `SETTINGS?` | `SETTINGS board=<b> profile=<p> slot=<n> bonds=<n> allow=<addrs\|-> ban=<addrs\|-> stored=<0\|1> name=<advertised name>` — every setting in one line; the name is last, as it may contain spaces |
| `FACTORYRESET` | `OK factoryreset restarting` — erase NVS (stored name, accept list, bans, every bond) and restart on the built-in defaults, on the same OTA slot; `ERR nvs` |
| `ADDR?` | `ADDR <aa:bb:cc:dd:ee:ff>` — this board's own BLE address (`NimBLEDevice::getAddress()`), e.g. to point a Bluepad32 observer's `allow <addr>` at it |
| `SLOTS?` | `SLOTS running=<n> boot=<n> count=<n> <i>=<sha256>/<state>/<project>/<version> …` (or `<i>=empty`) — the OTA app slots; only meaningful on a board flashed with a multi-slot bundle (`docs/multislot-ota.md`). `running=-1` means a factory app (the observer's single-app layout) |
| `BOOT <n> [WIPE]` | `OK`, then the board restarts into OTA slot `<n>` (`WIPE`: NVS — bonds — erased first); `<n>` is a single digit. `ERR no_such_slot` / `slot_empty` / `image_invalid` / `nvs_erase_failed` / `args` — any `ERR` leaves the next-boot slot unchanged. What `tester/flash.py` uses to switch a multi-slot board, `docs/multislot-ota.md` |
| `CONFIG?` | `CONFIG buttons=… hats=… axes=… special=… axesMin=… axesMax=… vid=… pid=… ver=… reportId=… feat=… out=… profile=… libsha=…` — `libsha` is the ESP32-BLE-Gamepad commit this build embeds (`-D HIL_LIB_SHA`, set by `builder/build.sh`; `"unknown"` for a from-source dev build). `conftest.py`'s `dut` fixture checks it against the flashed bundle's `manifest.json` `lib_sha` to catch a stale/wrong flash — same board/profile/layout can still be the wrong build |
| `DIS?` | `DIS model=… serial=… fw=… hw=… sw=… mfr=…` — the DIS strings the firmware configured |
| `PNP?` | `PNP vidsrc=1 vid=… pid=… ver=…` |
| `RSIZE?` | `RSIZE report=<n> descriptor=<n>` |
| `RMAP?` | `RMAP <len> <hex>` — the generated HID report descriptor bytes |
| `PEERINFO?` | `PEER interval=<1.25ms units> latency=<n> timeout=<10ms units> mtu=<n>` / `ERR notconnected` |
| `BEGIN` | `OK` — handshake only; `bleGamepad.begin()` already ran in `setup()` |
| `CONN?` | `CONN 0` / `CONN 1` |
| `BONDS?` | `BONDS <n> [<mac> …]` — peers this board has a stored bond for |
| `CLEARBONDS` | `OK cleared=<n> remaining=<n> rc=<n>` — `ble_store_clear()`; drop stale bonds (also "forget" the device host-side) |
| `PRESS <n>` / `RELEASE <n>` | `OK` / `ERR range` |
| `TPRESS <n>` / `TRELEASE <n>` | `T <micros>` — like PRESS/RELEASE, replies `micros()` captured just before `sendReport()` |
| `BURST <btn> <count> <gap_us>` | `BURST OK <count> <elapsed_us>` — `count` ≤ 2000 |
| `SPECIAL PRESS\|RELEASE <0..7>` | `OK` / `ERR disabled` |
| `AXIS <x\|y\|z\|rx\|ry\|rz\|s1\|s2> <int16>` | `OK` / `ERR disabled` |
| `HAT <1..4> <0..8>` | `OK` / `ERR disabled` |
| `BATTERY <0..100>` | `OK` |
| `POWERSTATE <info> <discharging> <charging> <level>` | `OK` — 2-bit fields for `setPowerStateAll()` |
| `FEATURE?` | `FEATURE recv=0\|1 <hex>` — `isFeatureReceived()` + `getFeatureBuffer()` |
| `FEATURE SET <hex>` | `OK` — `setFeatureBuffer()` |
| `OUTPUT?` | `OUTPUT recv=0\|1 <hex>` — `isOutputReceived()` + `getOutputBuffer()` |
| `RESET` | `OK` — zero buttons, axes, hats (and IMU + touch on `sinput`) |
| `SIM <rudder\|throttle\|accelerator\|brake\|steering> <int16>` | `OK` / `ERR disabled` / `ERR control` / `ERR range` — a Simulation Controls value (`maxfeat`: accelerator, brake); `CONFIG?` lists the enabled ones as `sim=` |
| `MOTION <gx> <gy> <gz> <ax> <ay> <az>` | `OK` / `ERR range` / `ERR disabled` — `sinput` only: raw int16 gyro + accel counts into the SInput report's IMU block |
| `TOUCH <0\|1> <x> <y> <pressure>` | `OK` / `ERR range` / `ERR disabled` — `sinput` only: touchpad finger; pressure 0 = lifted |
| `RUMBLE?` / `RGB?` / `PLED?` | `RUMBLE recv=0\|1 left=<n> right=<n>` / `RGB recv=0\|1 r= g= b=` / `PLED recv=0\|1 <n>` / `ERR disabled` — `sinput` only: what the host last sent (haptic type 2 amplitudes, RGB, player LED index). `recv=1` means new since the last query |
| `TEMP?` | `TEMP <celsius>` — on-die temp sensor, all 3 boards (`firmware/include/hil_stats.h`). C3/S3: the IDF driver over 20–100 °C (Arduino's `temperatureRead()` uses 10–50 °C, and these chips idle above 50, so it read pinned at the top). Classic esp32: an undocumented ROM function, uncalibrated, reads high, in 0.56 °C (1 °F) steps. A trend indicator, not a precise value |
| `STATS?` | `STATS up=<ms> reset=<reason> temp=<°C> cpu0=<%> [cpu1=<%>] bt=<%> heap=<b> heap_min=<b> heap_big=<b> conn=<0\|1> stack_loop=<b> stack_ble=<b> reports=<n> rssi=<dBm> links=<n> link_ms=<ms> disc=<reason> took_us=<us>` — MCU health for the trend log (`host/hil/mcustats.py`). CPU figures are % of one core since the previous `STATS?`: `cpuN` = 100 − that core's idle task (the loop task polls serial without sleeping, so its core reads ~100%); `bt` = the Bluetooth tasks (`nimble_host` + `btController`). `heap_min` = lowest free heap since boot; `stack_*` = least free stack ever, bytes; `reports` = input reports sent since boot; `reset` = why the chip last restarted (`brownout`, `panic`, `task_wdt`, …). `rssi` = the connected host's signal as the board receives it; `links` = connections since boot; `link_ms` = how long the current one has been up (`na` with none); `disc` = why the last one ended, as the board saw it: an HCI reason (`0x13` the host closed it, `0x08` supervision timeout, `0x3e` never established, …) or `hsN` for a NimBLE host error. `up` is 64-bit (no wrap at 49.7 days). Unmeasurable values read `na`. Takes ~5 ms on the MCU |
| `TASKS?` | `TASKS span_ms=<n> <task>:<cpu %>:<least free stack> …` — a one-line "top": every FreeRTOS task's share of one core since the previous `TASKS?`, and its stack low-water mark in bytes |
| `LED ON\|OFF` | `OK` / `ERR unsupported` — explicit override of the activity LED; `ERR unsupported` until `HIL_LED_PIN` is wired + set for that board (see "Rig hardware TODO") |
| `LED <r> <g> <b>` | `OK` / `ERR range` / `ERR unsupported` — set an RGB activity LED (`led_pin = "RGB<gpio>"`) to a colour, 0..255 each; `ERR unsupported` on a single-colour LED. Held until the next non-LED command |
| `LED?` | `LED rgb <gpio>` / `LED mono <gpio>` / `LED none` — which kind of activity LED this build drives |

Every command also pulses the same LED for ~30ms as a received-activity
indicator (non-blocking — see `ledPulse()`/`ledService()` in
`hil_runner.cpp`), so a healthy board visibly flickers while a test run talks
to it and goes dark if the link dies mid-run. A second, independent LED
(`HIL_CONN_LED_PIN`, no serial command — it just mirrors `CONN?`) stays
steady on while BLE-connected. Wiring guide for both: `docs/rig-hardware.md`.
With `led_pin = "RGB<gpio>"` (e.g. the ESP32-S3 DevKitC-1's onboard RGB LED,
`RGB48`) the one activity LED shows both: a state colour (blue advertising,
green connected) with white/red flashes for commands/errors — see
`docs/rig-hardware.md` "RGB status LED".

`begin()` runs in `setup()` (like `TestAll.ino`): calling it lazily from
`loop()` on the BEGIN command wedged the NimBLE server task on the classic
ESP32. So the firmware always advertises once booted; each board carries a
distinct name (`HILpad esp32dev` / `esp32c3` / `esp32s3`) so the harness bonds
the right one. The name is set at build time (`HIL_DEVICE_NAME` in
`hil_profile.h`) and reported live over serial (`NAME?`). Keep it **≤ 18
chars**: it shares the 31-byte legacy advertising packet with the flags,
appearance and HID service UUID, and NimBLE drops the service UUID (then the
name) once it overruns. The `local` profile defaults to `HILdev <board>`;
override it per box with `$HIL_DEVICE_NAME` or `builder/build.sh --name "…"` —
so a developer's board never collides with the rig, or with another dev, in a
shared BLE space.

Two boards of the same kind on one site (a spare on another host in range)
still share the built-in name, so a host pairing by name can take the wrong
one. A board can store its own name and the hosts it accepts, in NVS:
`NAME <text>` / `ALLOW <addr>` above. The harness (`host/hil/identity.py`) sets
both at setup, before pairing: the name from `[board.<b>] ble_name` in
`hil_config.local.toml` (none = the built-in name, and a stored one is
cleared), and this host's adapter as the only host the board accepts
(`rig.ble_allow = false` turns that off). A host's name isn't visible at
connect time, only its address, so the accept list is by address. The
Bluepad32 lane, where an observer board is the host, clears it.

Hand-test: `python3 -m serial.tools.miniterm <port> 115200`, type `PING`,
`CONFIG?`, `CONN?`, `PRESS 5`, `AXIS x 16000`, `HAT 4 3`.

## How pairing works

BlueZ needs a registered agent to confirm even a no-MITM "Just Works" pairing,
and an agent only lives as long as the `bluetoothctl` that registered it. BlueZ
5.82 additionally drops discovered-but-unconnected devices the moment scanning
stops, and its `NoInputNoOutput` agent still prompts `[agent] Accept pairing
(yes/no)`. So `host/hil/bluetooth.py` keeps one long-lived `bluetoothctl`
session (`BtCtl`) open for the whole run: it holds the agent, keeps discovery
running, auto-answers any `(yes/no)` prompt with `yes`, and drops any bond it
has no state record for (unknown provenance → re-pair).

## ESP32-C3 serial bridge

`hil_runner` writes the command protocol to `Serial`, and on the C3 with this
rig's build (`ARDUINO_USB_CDC_ON_BOOT` unset → `0`) `Serial` is **UART0**
(`GPIO21` TX / `GPIO20` RX), *not* the USB-C port. The USB-C connector on a C3 is
the native USB-Serial/JTAG peripheral — great for flashing, but it carries no
`hil_runner` I/O in this build, and even with CDC-on-boot it re-enumerates on
every chip reset and `serial.Serial()` can wedge on the half-open handle.

So the C3 wants **two interfaces**: flash over USB-C, talk over an external
3.3 V USB-UART bridge on UART0. The harness supports a `flash_port` distinct
from `port`:

```toml
[board.esp32c3]
port       = "/dev/serial/by-id/usb-<CP2102-or-CH340-bridge>-if00-port0"   # UART0
flash_port = "/dev/serial/by-id/usb-Espressif_USB_JTAG_serial_debug_unit_…-if00"  # USB-C
```

(`flash_port` defaults to `port`; `--flash-port` / `HIL_FLASH_PORT` override.)

### Wiring — ESP32-C3 SuperMini

The SuperMini has **no onboard USB-UART chip**, so an external adapter set to
**3.3 V logic** (the C3 is not 5 V tolerant) is mandatory:

| USB-UART adapter | C3 SuperMini | |
|---|---|---|
| `GND` | `GND` | common ground is required |
| `TX` (adapter → C3) | `GPIO20` (U0RXD) | pin nearest the USB-C shell, one side |
| `RX` (adapter ← C3) | `GPIO21` (U0TXD) | pin nearest the USB-C shell, other side |
| `VCC` | **leave unconnected** | board is powered + flashed via USB-C |

## ESP32-S3 dual-USB-C setup

Same underlying story as the C3 — `esp32-s3-devkitc-1` sets `ARDUINO_USB_MODE=1`
but not `ARDUINO_USB_CDC_ON_BOOT`, so `Serial` (hil_runner's command protocol)
is **UART0**, not the native USB port — but boards like the **ESP32-S3-DevKitC-1**
that expose **two USB-C connectors** already have the UART-bridge half of that
story built in, no soldering required:

| Port (silkscreen) | Interface | Use as |
|---|---|---|
| **"USB"** | native USB-OTG (the S3's built-in USB peripheral) | optional `flash_port` — see below |
| **"UART"** | onboard CP2102/CH340 bridge → UART0, with the DTR/RTS auto-reset circuit | `port`, and flashing |

```toml
[board.esp32s3]
port       = "/dev/serial/by-id/usb-<CP2102-or-CH340-bridge>-if00-port0"  # "UART" port: commands + flashing
# flash_port = "/dev/serial/by-id/usb-Espressif…-if00"                   # "USB" port: see below
```

Plug **both** cables into the powered hub, `ls -l /dev/serial/by-id/` to tell
them apart (the native port identifies as an Espressif device; the bridge as a
Silicon Labs/CP210x or CH340), and set `port`. With `flash_port` unset the
board is flashed through the bridge too, exactly like `esp32dev`.

**Prefer flashing through the bridge on a Raspberry Pi 3B+** (and probably any
single-controller host): flashing over the native port makes the S3 drop off
the bus mid-transfer when esptool resets it, and on the 3B+ — one `dwc_otg`
controller shared by every USB port *and* `eth0` — that produced bursts of
12-14 `dwc_otg_hcd_urb_dequeue ... Timed out` warnings per flash, the failure
mode that wedged USB and Ethernet on 2026-09-11 and 2026-10-04. Through the
bridge it's usually ~2, but a single reset can still leave a burst of 6–9 (seen
2026-10-05), which is why `[rig].health_dwc_burst` defaults to 12. Watch for it with
`dmesg | grep -c dwc_otg_hcd_urb_dequeue` climbing after flashes, or
`PYTHONPATH=host python3 -m hil.usbhealth check`. Setting `flash_port` to the
native port still works where the host copes; it's capped at 115200 like the
C3 (`tester/flash.py`'s `SLOW_CHIPS`). The C3 has no such choice: its bridge is
wired to GPIO20/21 only (no EN/IO0), so it can only be flashed natively.

With `flash_port` unset, **unplug the "USB" cable** too: nothing uses it, and it
still re-enumerates on every reset (each flash, each of the observer matrix's
RTS resets). Those bursts were what kept tripping `tester/test-matrix.sh`'s
health guard on 2026-10-05. The "UART" port powers the board on its own.

A single-USB-C S3 board (no separate UART bridge) is the C3 situation: it needs
an external 3.3 V USB-UART adapter on UART0 — check your board's pinout for the
`U0TXD`/`U0RXD` pins (not necessarily GPIO43/44; that's DevKitC-1-specific).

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

## CI

The workflows:

- **`.github/workflows/lint.yml`** — formatting + linting (ruff, shellcheck,
  markdownlint, taplo, actionlint) via `pre-commit`. Runs on every push and PR,
  no hardware. See [CONTRIBUTING.md](CONTRIBUTING.md).
- **`.github/workflows/hil.yml`** — the hardware targets (x64 suite, bp32
  observer matrix, arm64 remote host), below.
- **`.github/workflows/observer.yml`** — builds the observer firmware on any
  push or PR touching it, and is the reusable workflow `hil.yml` and
  `release.yml` call to build it.
- **`.github/workflows/release.yml`** — a `v*` tag → the release (see
  [Releases](#releases)).

`.github/workflows/hil.yml` runs entirely on **GitHub-hosted runners** — no
self-hosted runner, no inbound ports on your network:

- **plan** — which **test targets** run, and the profiles to build for them.
  Push, schedule and `repository_dispatch` run all three; a `workflow_dispatch`
  picks any subset with `targets` (`x64 bp32 arm64`).
- **build** — `pip install platformio`, `builder/build.sh`, upload the bundles.
  All 3 boards (`esp32dev` + `esp32c3` + `esp32s3`) × every profile the
  selected targets need.
- **observers** — the Bluepad32 observer bundles, via `observer.yml`, **in
  parallel with build**: they share nothing, and building them after the
  firmware held the rig back ~5 min. Only when bp32 runs.
- **The three targets**, one job each, one after another (they share the
  boards), each whatever the one before it concluded:

  | target | BLE central | what | check | artifact |
  |---|---|---|---|---|
  | **x64** | the rig (mimir: x86_64, Ubuntu, UB500) | the suite: `test-all.sh --by-board` (push) or `--bench` (schedule); `minimal maxfeat sinput` on a push, `+ specials` on the schedule, or the `profiles` input | HIL x64 | `hil-results` |
  | **bp32** | each board in turn, as a Bluepad32 observer | the observer matrix, `tester/test-matrix.sh`: quick (1 rotation, sinput) or full (schedule); dispatch `matrix` | (the job's exit code) | `hil-results-bp32` |
  | **arm64** | a Raspberry Pi 3B+ (arm64, Raspberry Pi OS, Broadcom) | `tester/ci-arm64.sh`: per board the suite + 3 fresh-pair / kept-bond-reconnect rounds; `maxfeat` on a push, `minimal maxfeat sinput` on the schedule, or `arm64_profiles` | HIL arm64 | `hil-results-arm64` |

  Each brings up an **ephemeral Tailscale node** for the job
  (`tailscale/github-action`), `rsync`s the bundles to the tester over the
  tailnet, `ssh`es in to **`git reset --hard`** the tester's own checkout to the
  rig commit under test (`git clean -ffdx` keeps only the gitignored
  `hil_config.local.toml`, so the checkout never drifts), runs under the rig
  lock, pulls `results/` back (even on failure), and writes its own job
  summary (`.github/actions/rig-session`). The arm64 job flashes on the rig, then
  the rig ssh's to the Pi with reverse forwards to the boards' consoles
  ([docs/remote-ble-host.md](docs/remote-ble-host.md#the-ci-target)). arm64 is
  **report-only** for now: its check goes red, the workflow doesn't, until the
  repo variable `HIL_ARM64_GATE` is `true`.

Each target's job summary opens with its **BLE host** (`host/hil/hostsummary.py`:
host name, arch, distro, kernel, BlueZ, controller), and the arm64 one with the
per-board verdicts of each profile. The suites then get a rolled-up view
(`host/hil/summarize.py results/junit-*.xml`; arm64's includes one
`reconnect::round_N` case per round): a board × profile matrix with
per-bundle test time, **test time per MCU**, a per-feature-area
pass/fail/skip table across every bundle, failures inline, and the skips that
look like a real gap (missing golden, unreadable hidraw, absent dep) — the
routine "this profile has no rz axis" skips are counted, not listed. Times are
the pytest phase only (the flash + first pair, in `tester/test.sh`, aren't in
them). `dorny/test-reporter` still creates the per-test check that gates the job.
Below it, a **Rig health** block (`host/hil/healthsummary.py results/`) shows the
tester host at the start and end of the run: uptime and boot time, Bluetooth
controller hardware errors (`hciN: hardware error`, one per adapter wedge) since
boot with **+N this run**, CPU temperature and load. Any new BT hardware error in
a run is flagged: the adapter dropped every BLE link, so failures around then are
the tester's, not the firmware's. On a Raspberry Pi it also shows `dwc_otg`
dequeue timeouts (+N, flagged at `[rig] health_dwc_burst`), throttling and
undervoltage; elsewhere those rows are left out. The counts keep rising until the
next reboot, so "+N" is the number to compare between runs.

An **MCU health** table (`host/hil/mcustats.py results/`) follows: per board and
profile, the on-die temperature (first → max → last), the Bluetooth tasks' peak
CPU share, the lowest free heap and BLE-task stack, and the reset reason, from
`STATS?` samples taken when each pytest session opens the board, before every
test and at the end (`results/mcu-<board>-<profile>.csv`, plus a `TASKS?`
snapshot in `.tasks.txt`). Observer-matrix lanes add both boards' figures
(the observer under profile `bp32obs`). A board that restarted mid-session, or
whose last reset was a brownout, panic or watchdog, is flagged. Readings are for
trends: the classic esp32's sensor is uncalibrated. With `--bench`,
`test_mcu_thermal` adds a ramp (connected and quiet, then sending reports flat out,
then quiet again; `HIL_THERMAL_SECS` per phase, default 60, 20 with
`--bench-quick`) and the table shows the quiet and busy means.

**Two run modes.** Push, `repository_dispatch` (the library's correctness gate),
and a plain `workflow_dispatch` run `tester/test-all.sh --by-board` — the parallel
functional matrix, ~15 min. The sequential `--bench` latency/throughput sweep
(~40 min, solo) runs only on the **weekly `schedule`** (Mondays 02:17 UTC /
04:17 SAST; GitHub starts scheduled runs late under load, so expect it to land
some hours after that) and on a `workflow_dispatch` with `bench: true` — its gates are
loose, so gating every push on it wasn't worth the rig time. Regenerate
`docs/bench/bench-table.md` from a bench run's `results/` at release time (see
[RELEASE.md](RELEASE.md)).

### Focused re-runs

`workflow_dispatch` (Actions tab → **HIL** → Run workflow) takes, besides
`lib_repo` / `lib_ref`:

| input | effect |
|---|---|
| `boards` | space-separated subset to build + test (blank = all three) |
| `profiles` | space-separated profile subset (blank = `minimal maxfeat sinput`; the weekly schedule adds `specials`) |
| `test_filter` | a pytest `-k` expression, e.g. `feature_report` or `battery or descriptor` (blank = whole suite) |
| `bench` | run the sequential `--bench` sweep instead of the parallel functional matrix (~40 min) |
| `matrix` | the observer matrix after the suite: `quick` (one rotation, `sinput`, ~5 min; the default), `full` (every rotation × `minimal maxfeat sinput`, ~35 min; the weekly schedule), `none` |

Narrowing `boards` / `profiles` narrows the build matrix, and only the built
bundles are pushed, so the flash + test set shrinks with it. So
`boards=esp32s3`, `profiles=specials`, `test_filter=feature_report` flashes one
bundle and runs a handful of tests (~10 min) — the fast path for chasing a single
red test. Locally the same:
`HIL_TEST_FILTER='battery or descriptor' tester/test-all.sh`, or just
`tester/test.sh <bundle> -k battery`.

### Parallel functional runs (`--by-board`)

`tester/test-all.sh --by-board` runs one **lane per board** concurrently — each
lane flashes + tests its own profiles sequentially, but the boards overlap. On
the 3-board Raspberry Pi rig the old 18-bundle functional matrix ran in **~12 min**
(measured, `-k "buttons or descriptor"`) versus ~35 min sequential — about 3x,
bounded by the slowest board's lane. Every push now runs 2 suite profiles
(`minimal maxfeat`, 6 bundles), so it's quicker still, plus a quick observer
matrix for `sinput`.

Only the timing-insensitive checks parallelise. `--by-board` **refuses
`--bench`**: the latency / throughput sweep stays sequential and as close to solo
as possible (with peers connected `clean_rate` drops ~25% — the `bench-table.md`
**links** column flags it). Bench runs as its own pass — the weekly `schedule`
and `workflow_dispatch -f bench=true` (see above).

Why it's safe: the boards have independent serial channels and evdev nodes, and
one BLE adapter carries three concurrent *functional* HID streams with zero
dropped events (a 25-iteration 3-board soak, ~3900 button cycles, was clean).
`conftest.py` serialises the two adapter-global operations with an `flock`:
`state.json` writes, and pairing — the `BtCtl` session (one `bluetoothctl` agent)
lives entirely inside the pair lock, so lanes never run two agents at once.

This is the default `hil.yml` path (push, `repository_dispatch`). Locally:
`tester/rig-lock.sh -- tester/test-all.sh --by-board`.

### Rig lock / status

One physical rig, so every run — CI **and** local (`run.sh`, `tester/test.sh`,
`tester/test-all.sh`) — takes an `flock` on
`~/.cache/esp32-hil/rig.lock` first. A second run **waits up to ~45 min**, then
fails with the current holder's identity (who / what / commit / CI run URL). CI
also keeps its `concurrency: hil-rig` group (a cheap CI-vs-CI guard); the lock is
what stops CI and a local run from stomping each other (the `git reset --hard` on
the tester checkout is the real hazard).

```sh
ssh <tester> ESP32-BLE-Gamepad-HIL/tester/rig-status.sh      # who/what is running now
ssh <tester> ESP32-BLE-Gamepad-HIL/tester/rig-status.sh -f   # + the live log (blocks; Ctrl-C to stop)
ssh <tester> ESP32-BLE-Gamepad-HIL/tester/rig-kill.sh        # abort whatever's running (asks first)
ssh <tester> ESP32-BLE-Gamepad-HIL/tester/rig-kill.sh -y     # same, no prompt (scripts)
tester/test.sh <bundle> --no-wait                          # fail immediately if busy
tester/test.sh <bundle> --wait 300                         # give up after 5 min
```

`-f` (or `-v`) tails whatever's actually growing: all `results/lane-<board>.log`
together under `--by-board`, or the one stamped `results/log-<board>-<profile>-
<stamp>.txt` for a lone `tester/test.sh` run. Rig idle — no run in progress —
just prints the last log's tail instead of blocking.

`rig-kill.sh` sends `SIGTERM` to the *whole process group* of the recorded
`HIL_RUN_PID` (falling back to `SIGKILL` after 15s) — non-interactive shells
run with job control off, so every `&` background job test-all.sh spawns
(`--by-board` lanes, the live tail, pytest, esptool) shares that one process
group rather than getting its own, so one signal reaches all of it. It also
folds the killed run into `rig-status.json`'s `last` (`rc=143`/`137`) so a
follow-up `rig-status.sh` reads clean instead of a stale `BUSY`/`DEAD`.

flock releases automatically when the holder dies — there's no stale lockfile. If
a holder wedged and `rig-status.sh` shows its pid `DEAD` (already dead, no live
process to signal), `rig-kill.sh` detects that and just clears the status; or
clear the lock directly with `rm ~/.cache/esp32-hil/rig.lock` (or `flock -u`).

### Rig hardware TODO

Ideas from the 2026-09-11 rig-crash investigation (see project memory
`hil-rig-usb-bus-crash-sep11`), not yet built — the activity LED / `TEMP?`
above are the software half; these are physical additions:

- **Per-MCU status LEDs**: firmware support landed for both — activity
  (`LED ON\|OFF` + the automatic pulse-on-command) and connection (steady on
  while BLE-connected), see "Serial protocol" above. Still needs actually
  wiring an LED+resistor per board/per LED — full parts list, resistor
  sizing, a pluggable move-between-boards approach, and per-board GPIO
  conflicts to avoid: **`docs/rig-hardware.md`**. Once wired, set
  `[board.<name>].led_pin`/`.conn_led_pin` in `hil_config.local.toml`, or
  export `$HIL_LED_PIN_<BOARD>`/`$HIL_CONN_LED_PIN_<BOARD>` before building
  (wins, no config edit — handy from a CI runner). Picked up by both
  `builder/build.sh` (the bundle path CI/the tester use) and `conftest.py`'s
  direct-from-source build.
- **Ambient box temperature/humidity sensor** (e.g. BME280/SHT31 on I2C to
  a Pi tester, or a USB one on a PC): cheap, and drops straight into `tester/rig-lock.sh`'s
  `health-timeline-*.csv` sampler as one more column.
- **Clean power-off button** (Pi tester): `dtoverlay=gpio-shutdown` in the Pi's
  `config.txt` + a momentary switch on GPIO3/GND — no code, built into
  Raspberry Pi OS, does a proper clean shutdown.
- **Hard reset/power-cycle button** (Pi tester): no native reset line on the Pi, so this
  means a relay or smart-plug cutting 5V. Pair it with `gpio-shutdown` (press
  = clean shutdown first) rather than a raw kill switch — cutting power to a
  live system is the same risk as the crash that prompted this list.

### Which boards run

The build matrix is fixed, but a tester only flashes the boards it actually has.
`host/hil/detect.py` decides: a board runs when it's `enabled` (default true;
`[board.<b>] enabled = false` opts out), its `port` / `flash_port` are set (not
`CHANGE-ME`), and the device node exists. `tester/test.sh` **SKIPs** a bundle
whose board isn't present — a `SKIP` line in `results/run-verdicts.md`, exit 0,
not a failure. So `esp32c3` and `esp32s3` ship with their ports still
`CHANGE-ME` (build in CI, skip on a tester until you fill in a real board's —
see [ESP32-C3 serial bridge](#esp32-c3-serial-bridge) /
[ESP32-S3 dual-USB-C setup](#esp32-s3-dual-usb-c-setup)), and a newly-wired
board starts running with no CI change. All three are verified green on the
reference rig (an up-cycled 1-litre PC since 2026-11-11, a Raspberry Pi 3B+
before that — photos, specs, and why it moved: `docs/rig-build.md`).

```bash
PYTHONPATH=host python3 -m hil.detect            # table of present / absent + why
PYTHONPATH=host python3 -m hil.detect --json
```

The observer matrix has its own board list, `[matrix].boards` (3 or more), so a
board can join it without joining CI's build — the reference rig's `esp32dev2`
does exactly that (see [Observer matrix](#observer-matrix-bluepad32)).

The tester is a plain **SSH target** on the tailnet, not a runner — nothing
untrusted executes on it directly, and its own `hil_config.local.toml` (real
serial ports) is never overwritten.

### Setup

1. **Tailscale on the tester**: `tester/bootstrap-host.sh` installs it; then
   `sudo tailscale up` (tag it, e.g. `--advertise-tags=tag:hil-rig`). Note its
   MagicDNS name.
2. **Tailscale ACL**: allow `tag:ci` → the tester on `tcp:22`, e.g.

   ```jsonc
   "acls": [
     { "action": "accept", "src": ["tag:ci"], "dst": ["tag:hil-rig:22"] }
   ],
   "tagOwners": { "tag:ci": ["autogroup:admin"], "tag:hil-rig": ["autogroup:admin"] }
   ```

3. **OAuth client** (Tailscale admin → Settings → OAuth clients): scope
   *Auth Keys* (write), tag `tag:ci`. → `TS_OAUTH_CLIENT_ID` / `TS_OAUTH_SECRET`.
4. **Repo secrets**: `TS_OAUTH_CLIENT_ID`, `TS_OAUTH_SECRET`, `HIL_TESTER_HOST`
   (the MagicDNS name), `HIL_TESTER_USER`, `HIL_TESTER_SSH_KEY` (a
   passphrase-less key in the tester user's `~/.ssh/authorized_keys`).
5. **Forks only** — set repo **variable** `HIL_RIG_ENABLED=true`. `hil.yml` /
   `release.yml` run unconditionally in `LeeNX/ESP32-BLE-Gamepad-HIL`; in a fork
   they skip until this is set, so a fork with no tester wired shows a clean
   skipped run rather than a red one on the missing Tailscale secret.
6. **Dispatch token** — this lives on the repo that *triggers* your rig, not the
   rig repo. See [The dispatch token](#the-dispatch-token) below.

#### The dispatch token

`hil.yml` / `release.yml` here are driven by a `repository_dispatch` (or a manual
dispatch) from a **library** repo — a fork of `ESP32-BLE-Gamepad` running its
`.github/workflows/hil.yml`. That repo authenticates with a **`HIL_DISPATCH_TOKEN`**
secret it holds: a PAT for **your** rig repo with **Contents: write** (POST the
dispatch) + **Actions: read** (poll the run).

Create it — fine-grained PAT, by someone with write on the rig repo:

1. github.com → your avatar → **Settings** → **Developer settings** → **Personal
   access tokens** → **Fine-grained tokens** → **Generate new token**
2. **Resource owner**: your rig repo's owner (if an org, approve the token in its
   settings afterwards)
3. **Repository access** → *Only select repositories* → your
   `ESP32-BLE-Gamepad-HIL` fork
4. **Permissions → Repository permissions**: **Contents** → *Read and write*;
   **Actions** → *Read-only* (*Metadata: Read-only* is added automatically)
5. Set an **expiration** you'll rotate before — an expired token fails the
   library's dispatch step with `HIL_DISPATCH_TOKEN … is not set`
6. **Generate token**, copy it

Add it as an **Actions secret** named `HIL_DISPATCH_TOKEN` on the library repo
(its Settings → Secrets and variables → Actions → Secrets). Classic-PAT
alternative: **Generate new token (classic)** with the `repo` scope — broader
than needed; prefer fine-grained.

The library's `hil.yml` hardcodes the rig it dispatches to
(`RIG_REPO: LeeNX/ESP32-BLE-Gamepad-HIL`) — point that at your fork. `release.yml`'s
firmware-attach job already reads `vars.HIL_RIG_REPO` / `HIL_RIG_REF`.

**Which library ref gets built** — `hil.yml` and `release.yml` resolve it in this
order: an explicit `lib_repo` / `lib_ref` dispatch input → the
`repository_dispatch` payload (the library repo passes the ref under test) →
repo **variables** `HIL_LIB_REPO` / `HIL_LIB_REF` → the built-in
`LeeNX/ESP32-BLE-Gamepad` @ `master`. The variables are an escape hatch for
pinning a fork/branch — e.g. while a library change `hil_runner` needs is still
unmerged.

Triggers: push to `main` / `hil-*`, manual dispatch (with `lib_repo` / `lib_ref`
inputs), or `repository_dispatch` type `hil` from the library repo. A
`concurrency` group serialises runs — there's one physical rig.

**Untrusted code**: the build job compiles whatever library ref it's handed and
the test job flashes it to hardware. Keep the triggers to same-repo pushes +
manual dispatch; don't run it automatically on PRs from forks.

## Releases

The rig is versioned independently of the library — [SemVer](https://semver.org/)
tags, a [CHANGELOG](CHANGELOG.md), and a GitHub Release per tag carrying:

- **`…-firmware-vX.Y.Z.tar.gz`** — the whole `board × profile` bundle set
  (prebuilt `.bin`s + manifests), the Bluepad32 observer bundles
  (`firmware-bundles/matrix/`), `golden/*.hiddesc`, and `index.json` (rig,
  library and Bluepad32 commits). Flash it and run the suite with no PlatformIO — see
  [REPRODUCE.md](REPRODUCE.md).
- **`…-suite-vX.Y.Z.tar.gz`** — a standalone copy of the pytest suite.

Cut one with `scripts/release.sh X.Y.Z` (see [RELEASE.md](RELEASE.md)); the
`v*` tag push drives `.github/workflows/release.yml`. The library's own release
workflow rebuilds the same firmware set from the pinned rig ref and attaches it
to the library release too, so a library version ships the firmware it was
HIL-validated with.

## Desktop tester (macOS / Windows)

The Linux rig asserts against `evdev` / BlueZ / `hidraw` — Linux-only. The
**portable slice** of it lives in [`desktop/`](desktop/): the checks that ride
the `hil_runner` USB-serial channel, plus a behavioural layer read through SDL
and hidapi, which are cross-platform. It is not a fork — it imports the rig's
`hil.serialdev` / `hil.hidraw` and reuses `firmware/golden/` directly.
[`desktop/README.md`](desktop/README.md) is the full setup and rationale; the
short version:

| Marker | Reads | Needs |
|---|---|---|
| `-m serial_only` | the `hil_runner` serial channel — descriptor generation (`RMAP?` vs golden), report sizing, DIS / PnP, advertised name (`NAME?`), protocol round-trips | `pyserial` + a flashed board. No BLE. |
| `-m sdl` | the DUT as an SDL joystick (pygame) — buttons one-to-one, axes monotonic with −1/0/+1 endpoints, all 8 hat directions. "What a game sees." | board bonded to this host |
| `-m hid` | raw HID input reports off the device (hidapi), decoded against the report layout — pins firmware + descriptor + transport | board bonded to this host |
| `-m latency` (opt-in) | `TPRESS` → timed hidapi read; p50 / p90 / p99 for BLE-air and end-to-end | board bonded to this host |

**Platform status:**

- **macOS** — all four levels run green against a wired board (developed on
  macOS 26 / `esp32dev`). SDL is actually a *cleaner* view than the rig's
  evdev: every hat surfaces (evdev only makes `ABS_HAT0`), all 8 axis slots
  respond, all 64 buttons enumerate one-to-one — with the library's
  reversed-hat quirk pinned (firmware hat `h` = SDL hat `n − h`).
- **Windows** — the deps are cross-platform wheels and the code paths are
  `sys.platform`-neutral, but **it has not been run on Windows yet**. `COM*`
  ports, `Get-PnpDevice -Class Ports`, and *Settings ▸ Bluetooth ▸ Add device*
  for the first pair are the expected substitutions.

**Still manual / not done:**

- **The first BLE bond.** macOS and Windows hand a bonded BLE-HID device to the
  OS HID stack, so an app can't cleanly initiate pairing — it's a one-time
  click in System Settings / Windows Bluetooth. `desktop/pair-assist.py` reads
  the board over serial, names the exact entry to click, and waits on `CONN?`;
  `--clear-bonds`, and (macOS) `--reconnect` to refresh a stale bond after a
  re-flash.
- **GATT reads** (Device Info / PnP / Battery over CoreBluetooth / WinRT) — the
  rig does these over BlueZ D-Bus; no host-native backend on the desktop side
  yet, so DIS / PnP are checked over the serial channel instead.
- **CI.** A hosted Mac / Windows runner needs a logged-in GUI session for BLE
  and, on macOS, a pre-provisioned Input Monitoring grant — more friction than
  the Linux path. For now the desktop tester is run by hand before a release;
  `lint.yml`'s `desktop-collect` job only guards that the imports and fixtures
  still resolve on Linux.

Latency numbers from `-m latency` are **not directly comparable** to the rig's
— the rig times off the kernel evdev timestamp, the desktop path off a
userspace hidapi read, so it runs a few ms high and jittier. Good for same-box
regression, not absolute air-time.
