# ESP32-BLE-Gamepad — hardware-in-the-loop test rig

An ESP32 runs the `hil_runner` firmware; this harness drives it over USB serial
and asserts the resulting BLE HID + GATT behaviour on a Linux host. It answers
what the [library](https://github.com/LeeNX/ESP32-BLE-Gamepad)'s compile-only CI
can't: does `press(5)` actually produce one distinct key event on a host, do
axes / hats / special buttons map correctly, does the Device Information / PnP /
battery data reach a GATT client, does the generated HID report descriptor
arrive intact, and how fast do reports get through the air.

## See it in action

![An ESP32 playing: sticks in circles and eights, buttons, triggers, tilt, battery, rumble and light](docs/desktop/gamepad-demo.gif)

Real input from an ESP32, over Bluetooth. Run it on your own board with one command:
**[docs/desktop/demo.md](docs/desktop/demo.md)**.

## TODO

What's in progress, and ideas to pick up next: **[docs/TODO.md](docs/TODO.md)**.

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
  `sinput` profiles ([Observer matrix](docs/observer-matrix.md)). The matrix's per-profile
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
                                           └────────────────┬─────────────────┘
                                    board consoles over the │  tester/rfc2217_serve.py
                                    network: RFC2217 in ssh │  (ssh -L manual, -R in CI)
                                                            ▼
                                           SECOND BLE HOSTS (optional)
                                           ┌──────────────────────────────────┐
                                           │ remote-host-check.sh:            │
                                           │  pytest --no-flash               │
                                           │    --port rfc2217://localhost:N  │
                                           │  ESP32 ─BLE─► this host's BlueZ  │
                                           │ Pi 3B+: CI arm64, own controller │
                                           │ Pi 4:   dev box, its own board   │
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
- **Second BLE hosts** (optional) test the same boards with a different
  controller, kernel and BlueZ: the rig keeps flashing them and serves their
  consoles over RFC2217 through ssh. CI's arm64 target is one (a Raspberry Pi
  3B+); see [`docs/remote-ble-host.md`](docs/remote-ble-host.md).

BlueZ on the tester is one host. The **observer matrix** adds a second: another rig
ESP32 running [Bluepad32](https://github.com/ricardoquesada/bluepad32), the
controller library many ESP32 projects use as their host, pairs with a gamepad
board and reports what it parsed. Each board takes turns as that observer, so
every board is checked by both hosts — see
[Observer matrix](docs/observer-matrix.md).

The library repo drives this end to end with its `scripts/hil.sh` (build,
push to the tester, run, pull results). One box can be both roles
(`./run.sh` does builder then tester locally).

## Layout

| Path | What |
|---|---|
| `firmware/` | PlatformIO project — `hil_runner` serial-command firmware, `hil_profile.h` layout profiles (see below) |
| `builder/build.sh` `builder/make_bundle.py` | compile → firmware bundle(s) → optional `--push` rsync to the tester. Library path comes from `$HIL_LIB_DIR` (exported from `rig.lib_dir`) |
| `firmware/observer/` | the Bluepad32 **observer** firmware — an ESP-IDF project whose `observer.c` prints what Bluepad32 parsed as `HIL ...` lines; Bluepad32 itself stays outside the repo (see [Observer matrix](docs/observer-matrix.md)) |
| `builder/build-observers.sh` `builder/fetch-bluepad32.sh` | build the observer bundles (`bundles/matrix/<board>-bp32obs-*`) against the Bluepad32 pinned in `[observer]`, fetching it when no checkout of your own is configured |
| `tester/bootstrap-host.sh` (root) `tester/bootstrap.sh` (user) | tester provisioning, split: privileged half (apt / bluetooth / groups / udev / `HIL_BT_ADAPTER`) vs unprivileged half (venv / config / health check); see [`docs/rig-setup.md`](docs/rig-setup.md) |
| `tester/bootstrap-sinput.sh` `-sdl3.sh` `-watchdog.sh` `-pi-storage.sh` `-remote-ssh.sh` `-soak-timer.sh` | optional extras: the SInput driver, the SDL3 probe, a USB watchdog, Raspberry Pi microSD care (`tester/pi-storage/`), the ssh link to a second BLE host, the idle soak timer |
| `tester/flash.py` `tester/test.sh` | flash a bundle (multi-slot: boot it from the board's OTA slot cache when it's already there, else write just the app — `docs/multislot-ota.md`), run the suite + benchmark, write `results/`; SKIPs a board the tester doesn't have |
| `tester/slot.py` | list / verify / switch a board's OTA slots over its console |
| `tester/fetch_release.py` | download a release's firmware bundles into `bundles/<tag>/`, checked against its SHA256SUMS (standard library only: for a host that doesn't build, like a Windows PC) |
| `tester/test-all.sh` | loop `tester/test.sh` over every bundle in `~/hil-bundles`, retrying a failed bundle up to `$HIL_RETRY_COUNT` times (default 3, doubling `$HIL_RETRY_PAUSE`-second pause between each, default 15s — both overridable); a solo/sequential retry (including `--bench`) also restarts the BT adapter first (unsafe during `--by-board`'s parallel phase 2, so that path skips it — see `recover_adapter` in the script); `--by-board` runs the boards as parallel lanes (functional only, what CI runs by default); `--bench` is the sequential sweep (weekly + at release) |
| `tester/test-matrix.sh` | the observer matrix: rotations of one observer + two gamepads, BlueZ and Bluepad32 lanes, USB health guards per step; writes `results/matrix-verdicts.md` |
| `tester/sinput_hil.py` `tester/bp32_hil.py` | the `sinput` profile under hid-generic and under the [`hid-sinput`](https://github.com/LeeNX/linux-hid-sinput) kernel driver (`--latency` times every input path); what a Bluepad32 observer parses from a gamepad |
| `tester/sdl3_compare.py` `tester/bootstrap-sdl3.sh` | what an SDL3 app sees of the `sinput` profile: SDL's HIDAPI driver vs its evdev path, under both kernel drivers (report-only); installs the pinned `sdl3probe` ([LeeNX/sdl3-sinput-probe](https://github.com/LeeNX/sdl3-sinput-probe)) |
| `tester/rfc2217_serve.py` `tester/remote-host-check.sh` `tester/ci-arm64.sh` | test the rig's boards from a second BLE host: the rig serves the board consoles over RFC2217 through ssh, and the remote host runs the suite plus kept-bond reconnect rounds; by hand, or as CI's arm64 target (`ci-arm64.sh`); see [`docs/remote-ble-host.md`](docs/remote-ble-host.md) |
| `tester/idle-soak.sh` `tester/soak-scheduler.sh` `host/soak/` `host/hil/soak.py` | idle soak: long runs of one board while the rig is idle (leaks, drift, reconnects), started by a timer (`tester/bootstrap-soak-timer.sh`) and giving the rig up within a minute when a run asks; see [`docs/TODO.md`](docs/TODO.md) "Idle soak" |
| `tester/rig-lock.sh` `tester/rig-status.sh` `tester/rig-kill.sh` `host/hil/riglock.py` | one-rig `flock` + run-status file — serialise CI and local runs; `rig-status.sh` shows who/what is running, `rig-kill.sh` aborts it (see [CI](docs/ci.md#rig-lock--status)) |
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
| `default` | 64 btn, 4 hat, 8 axis (0..32767) | what most people run — the known-good baseline (mirrors `TestAll.ino`) | weekly + release |
| `specials` | 16 btn, X/Y axis (**−32767..32767**), 8 special buttons, **Output + Feature reports** | the fragile, least-exercised surface in one flash: special usages, signed axes (`test_ranges` negative rail), and the O/F report plumbing (`setEnable{Output,Feature}Report`) | weekly + release |
| `maxbtn` | 128 btn, no hats/axes | the largest layout the HID transport currently supports — the library's 128-button ceiling | weekly + release |
| `minimal` | 2 btn, X/Y axis | smallest input report — the latency-curve low-end anchor | every push |
| `maxfeat` | 16 btn, 1 hat, 6 axis (x/y/z/rx/ry/rz), accelerator + brake, home + back | max *features* rather than max buttons: everything Bluepad32's generic HID parser maps, in one descriptor (button 16 is the first it drops). The observer matrix's "max" profile; `maxbtn` still pins the library's 128-button ceiling | every push |
| `sinput` | SInput mode: 25 btn, 1 hat, sticks x/y + z/rz, triggers rx/ry, start/select/home, IMU, RGB, rumble, touchpad; VID/PID `2E8A:10C6` | for SInput-aware observers (SDL3 with the SInput hint, Bluepad32). Drives the SInput-only commands (`MOTION`, `TOUCH`, `RUMBLE?`, `RGB?`, `PLED?`). Needs a library with `GamepadMode::SInput` (0.8.0+). The pytest suite doesn't run it: [`tester/sinput_hil.py`](docs/sinput.md) and the observer matrix do | every push (quick observer matrix) |
| `local` | 4 btn, 1 hat, 2 axis | **ad-hoc, not built by CI** — for local developer smoke tests ([`desktop/`](desktop/)). Advertises as `HILdev <board>`, not `HILpad <board>`, so a dev board doesn't clash with the rig | never |

Every push runs `minimal` and `maxfeat` through the suite and `sinput` through
a quick observer matrix. The full validation — weekly, and on every release —
runs all six with the bench and the full matrix; the release ships every
profile ([RELEASE.md](RELEASE.md)).
`specials` absorbed the old `signed-axes` and `reports` profiles (signed range +
O/F reports cost descriptor bytes, not input-report bytes) and is trimmed to X/Y
with no hat to stay clear of the fixed 150-byte descriptor buffer. `local` is
developer-only — never built by CI or a release.

Each profile is a distinct HID report descriptor; the host caches the descriptor
at bond time, so switching profiles on a board makes the old bond stale and the
harness re-pairs automatically (it records `{mac, profile}` per device in
`~/.cache/esp32-hil/state.json`).

## Setup

Each machine's tools, services and setup scripts are in
[`docs/rig-setup.md`](docs/rig-setup.md). The short version, for a tester:

```bash
git clone https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL ~/ESP32-BLE-Gamepad-HIL
cd ~/ESP32-BLE-Gamepad-HIL

# once, by a host admin -- the only step that touches root:
sudo tester/bootstrap-host.sh --user <ci-user> --bt-adapter <controller BD address>

# then as that user, NO sudo -- re-run freely after a requirements.txt change:
tester/bootstrap.sh
```

Then plug the boards into a **powered USB hub** and set their ports in
`hil_config.local.toml` (`ls -l /dev/serial/by-id/`). A builder needs
PlatformIO and the library checkout; one Linux box can be both
(`./run.sh`). Pick a host with [`docs/rig-build.md`](docs/rig-build.md) and
[`docs/rig-host-selection.md`](docs/rig-host-selection.md).

**The full suite needs a Linux tester box**: it asserts on
`/dev/input/event*` via `evdev` and pairs through BlueZ. The portable slice
runs on macOS / Windows, see [Desktop tester](#desktop-tester-macos--windows).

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

Beyond the BlueZ suite:

- **SInput** (`sinput` profile): the raw reports under hid-generic, the
  [`hid-sinput`](https://github.com/LeeNX/linux-hid-sinput) kernel driver, and what an SDL3 app sees, in
  [`docs/sinput.md`](docs/sinput.md).
- **Bluepad32 as a second host**: every board is checked by an ESP32 running
  Bluepad32, in [`docs/observer-matrix.md`](docs/observer-matrix.md).
- **A second Linux BLE host**: the suite plus kept-bond reconnect rounds from
  another controller, kernel and BlueZ, in
  [`docs/remote-ble-host.md`](docs/remote-ble-host.md).
- **Latency / throughput** (`--bench`): [`docs/benchmarking.md`](docs/benchmarking.md).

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

`hil.yml` builds the firmware on GitHub-hosted runners and reaches the rig over
an ephemeral Tailscale node (no self-hosted runner, no inbound ports). Three
test targets run one after another on the shared boards: **x64** (the rig as
BLE host), **bp32** (the observer matrix) and **arm64** (a Raspberry Pi as a
second BLE host). A push that only changes docs doesn't take the rig. Run
modes, focused re-runs, the rig lock, and how to wire up your own rig and
library repo: [`docs/ci.md`](docs/ci.md).

## Releases

The rig is versioned independently of the library — [SemVer](https://semver.org/)
tags, a [CHANGELOG](CHANGELOG.md), and a GitHub Release per tag carrying:

- **`…-firmware-vX.Y.Z.tar.gz`** — the whole `board × profile` bundle set
  (prebuilt `.bin`s + manifests), the Bluepad32 observer bundles
  (`firmware-bundles/matrix/`), `golden/*.hiddesc`, and `index.json` (rig,
  library and Bluepad32 commits). Flash it and run the suite with no PlatformIO — see
  [REPRODUCE.md](REPRODUCE.md).
- **`…-desktop-firmware-vX.Y.Z.tar.gz`** — ready-made firmware for a board on your desk
  ([docs/desktop/firmware.md](docs/desktop/firmware.md)); built from the same source, not run on the rig.
- **`…-suite-vX.Y.Z.tar.gz`** — a standalone copy of the pytest suite.

Cut one with `scripts/release.sh X.Y.Z --pr`, then `--tag --push` once that pull
request has merged (see [RELEASE.md](RELEASE.md)); the `v*` tag push drives
`.github/workflows/release.yml`. The library's own release
workflow rebuilds the same firmware set from the pinned rig ref and attaches it
to the library release too, so a library version ships the firmware it was
HIL-validated with.

## Desktop tester (macOS / Windows)

The Linux rig asserts against `evdev` / BlueZ / `hidraw`. The **portable
slice** lives in [`desktop/`](desktop/): the checks that ride the `hil_runner`
USB-serial channel, plus what a game sees through SDL and hidapi. It imports
the rig's own `hil.serialdev` / `hil.hidraw` and `firmware/golden/`.
Green on macOS; on Windows, tried on one PC by hand (one C3, `default`). The first BLE pairing is done once: on
macOS `desktop/pair-assist.py --auto` makes it with no clicks, on Windows by hand
in Settings. Status and a TL;DR per OS: [`desktop/README.md`](desktop/README.md);
setup pages per OS and the rest in [`docs/desktop/`](docs/desktop/).

### Linux rig, macOS desktop or Windows desktop: what each one tells you

All three drive the board the same way, with `hil_runner` commands over USB serial. They differ in what reads the
gamepad back, and in what the host has to be:

- **The Linux rig** reads what the **Linux kernel** makes of it (BlueZ, evdev, hidraw). It runs **headless**: no
  desktop session or display, a service user, the suite started by CI or over ssh, on a small PC or a Raspberry Pi.
  A second headless host can test the rig's boards over the network ([docs/remote-ble-host.md](docs/remote-ble-host.md)).
- **The desktop testers** read what an **app** on macOS or Windows gets (SDL, hidapi, the OS's Bluetooth stack,
  Unity). They need a **signed-in desktop session**, because Bluetooth HID input, permission grants and pairing
  dialogs live there.
- **Windows is in progress**: CI imports and collects the desktop suite on Windows, and one PC has run it by hand
  (a C3 on `default`: serial-only, `hid`, `gatt`, `sdl`, `latency` and a soak). Where its column says "not yet run",
  that's what's expected ([docs/desktop/setup-windows.md](docs/desktop/setup-windows.md)).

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
| Latency | kernel evdev timestamps: compare across rigs | hidapi reads in userspace, a few ms slower and noisier: compare on the same Mac only | hidapi reads, as on the Mac: one C3 at 7.5 ms, p50 6.4 ms, p99 14.3 ms |
| Unity Input System | no (Unity's Linux player reads evdev) | ✅ with a probe build | needs a Windows probe build; the host where hats in one collection mirror ([ESP32-BLE-Gamepad#364](https://github.com/lemmingDev/ESP32-BLE-Gamepad/pull/364)) |
| SInput (`sinput`): IMU, rumble, RGB, player LED, touchpad | `tester/sinput_hil.py`, `tester/sdl3_compare.py`, Bluepad32 ([docs/sinput.md](docs/sinput.md)); they report gaps but don't fail | `-m sinput` (`desktop/tests/test_sinput.py`, the SDL3 probe): the same steps, outputs and known gaps as `sdl3_compare.py`'s `hidapi` column; a known gap is an xfail | needs a Windows build of the SDL3 probe |
| Rumble on a generic descriptor | none, and `test_sdl_report.py` checks it stays that way | none (`test_rumble.py`) | none: `test_rumble.py` passed in the `-m sdl` run on one PC |

**How much of `default` each OS shows** (64 buttons, 8 axes, 4 hats in the descriptor):

| | Buttons | Axes | Hats |
|---|---|---|---|
| Linux evdev | 64 (the ceiling is ~79) | 7 (`s2` gets no code) | 1 (`ABS_HAT0`, driven by the last hat) |
| SDL on Linux (built on evdev, with a guessed mapping) | 22 | 2 | 0 |
| SDL on macOS (IOKit, `SDL_JOYSTICK_MFI=0`) | 64 | 8 | 4, in reverse order |
| SDL on Windows (DirectInput, pygame-ce 2.5.8 / SDL2) | 64 | 8 | 4; hats 2-4 read "up" until first moved (SDL2 bug) |

So a game on macOS can get everything in the descriptor, and a Linux game through SDL gets a fraction of it.

#### Pros and cons

| | Linux rig | macOS desktop | Windows desktop (in progress) |
|---|---|---|---|
| Good for | gating a library change: every profile and board, flashed and paired fresh, in CI | what an app on macOS sees; a developer's own board | what an app on Windows, where most PC games run, sees; a developer's own board |
| Firmware | flashed in the run, the whole profile × board matrix | `--no-flash`: whatever is on the board; re-flash by hand | as on the Mac (`tester/flash.py`, tried on a PC); `tester/fetch_release.py` gets a release's bundles, as the PC can't build |
| Repeatable | yes: a clean bond each run, a rig lock, the same hosts | a kept bond; a profile change needs a re-pair | a kept bond, as on the Mac; a re-pair is by hand |
| Needs | a headless Linux host, root once (`tester/bootstrap-host.sh`) | a Mac with Accessibility, Input Monitoring and Bluetooth granted to the venv's Python | a Windows 10/11 PC with Python 3.13, signed in; OpenSSH Server and RustDesk to work on it remotely |
| Misses | what macOS/Windows apps see; Unity | the kernel-level checks, Output Report, SInput through a kernel driver | what the Mac misses, and for now unattended runs (a soak runs by hand) and SInput |

#### Long runs and quick checks

| | Linux rig | macOS desktop | Windows desktop (in progress) |
|---|---|---|---|
| Quick check | `tester/test.sh`, or `pytest` on a hand-flashed board | `.venv/bin/pytest --no-flash --port=<port> --profile=<the board's profile> tests` (about 1-3 min a board) | `.venv\Scripts\pytest --no-flash --port=COM5 --profile=<the board's profile> tests`; not yet timed |
| On every change | CI on each push ([docs/ci.md](docs/ci.md)) | none | none on hardware; CI imports and collects `desktop/` on Windows |
| Long term | idle soak (`tester/idle-soak.sh` on a timer): paced cycles that record heap, latency and kept-bond reconnects, and stop if the board restarts | launchd agents (`desktop/unattended.py`): the whole suite every few hours when the Mac is idle, and between those the same idle soak session on the Mac's own Bluetooth (its kept-bond reconnect dropped from the board's side); results copied off the Mac (`HIL_RESULTS_COPY_TO`) | a soak started by hand works (the board's HID device by its address; 10 min on one PC, no input dropped: [docs/desktop/setup-windows.md](docs/desktop/setup-windows.md#an-ad-hoc-soak)); unattended runs not yet: no scheduler set up (Task Scheduler, in the signed-in session), no results shipping (no rsync: tar over ssh is planned, [docs/TODO.md](docs/TODO.md)) |
| What a long run catches | leaks, drift, reconnect bugs, a restart, by the hour | intermittent failures, as pass/fail per run; from the soak, heap and latency trends, link drops, reconnects and restarts on macOS | for now, what one soak by hand shows: latency, drops, reconnects, heap over its length |

An idle soak's trend is the better guard against a slow leak, and many desktop runs catch what fails once in a
hundred. On 2026-12-15, eight hours of back-to-back desktop runs (126 a board, an ESP32-C3 and an esp32dev) had one
failure: a garbled `RMAP?` reply on the esp32dev's USB-UART. [docs/suite-vs-soak.md](docs/suite-vs-soak.md) sets the two
kinds of run side by side.

## Docs

| Page | What |
|---|---|
| [`docs/rig-setup.md`](docs/rig-setup.md) | setting up each host: tools, services, the bootstrap scripts, Raspberry Pi microSD care |
| [`docs/rig-build.md`](docs/rig-build.md) | the reference rig, photos, minimum specs, a Pi build |
| [`docs/rig-host-selection.md`](docs/rig-host-selection.md) | buyer's guide: host, USB hubs, Bluetooth, power, tracking down USB resets |
| [`docs/hardware-tested.md`](docs/hardware-tested.md) | every part tried on the rig, what didn't work and why |
| [`docs/rig-hardware.md`](docs/rig-hardware.md) | wiring the status LEDs |
| [`docs/boards.md`](docs/boards.md) | the ESP32-C3 serial bridge and the ESP32-S3's two USB-C ports |
| [`docs/serial-protocol.md`](docs/serial-protocol.md) | every `hil_runner` command, and how pairing works |
| [`docs/sinput.md`](docs/sinput.md) | the `sinput` profile: hid-generic, the kernel driver, SDL3 |
| [`docs/observer-matrix.md`](docs/observer-matrix.md) | Bluepad32 as a second host |
| [`docs/remote-ble-host.md`](docs/remote-ble-host.md) | testing from a second Linux BLE host, by hand and as CI's arm64 target |
| [`docs/benchmarking.md`](docs/benchmarking.md) | `--bench`: what it measures, findings; snapshot in [`docs/bench/`](docs/bench/) |
| [`docs/ci.md`](docs/ci.md) | the workflows, run modes, rig lock, wiring CI to your own rig |
| [`docs/suite-vs-soak.md`](docs/suite-vs-soak.md) | suite runs and soak sessions: what each checks, when each runs, how to read them |
| [`docs/multislot-ota.md`](docs/multislot-ota.md) | OTA slots: flashing without a full write |
| [`docs/bluez-cache-fsync.md`](docs/bluez-cache-fsync.md) | the BlueZ input stall on slow storage, root-caused |
| [`docs/TODO.md`](docs/TODO.md) | what is open, ranked easy to hard, and what is done |
| [`RELEASE.md`](RELEASE.md), [`REPRODUCE.md`](REPRODUCE.md), [`CONTRIBUTING.md`](CONTRIBUTING.md) | cutting a release, re-running one, contributing |
