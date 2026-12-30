# ESP32-BLE-Gamepad — hardware-in-the-loop test rig

**Does your ESP32 gamepad really work?** This project checks, on real hardware. An ESP32 running the
[ESP32-BLE-Gamepad](https://github.com/LeeNX/ESP32-BLE-Gamepad) library is told over USB to press a button or move a
stick, and a computer checks what arrives over Bluetooth.

![An ESP32 playing: sticks in circles and eights, buttons, triggers, tilt, battery, rumble and light](docs/desktop/gamepad-demo.gif)

*Real input from an ESP32, over Bluetooth. [Run it on your own board.](docs/desktop/demo.md)*

It began as a Linux-only test rig for the library, and that is still its main job: changes are tested on real boards
before they go out. It has since grown tools for a Mac or a Windows PC, to check a board on your own desk or just watch
what it can do. They aren't the focus here, but they may be useful to you too.

## Where to start

| You want to | Go to |
|---|---|
| **See what the gamepad can do** | [the demo](docs/desktop/demo.md): one command, once the board is set up |
| **Check your own board** on a Mac or a Windows PC | [the desktop tester](desktop/README.md) |
| **Find where a fault is**: the board, the library or the computer | [what each computer tells you](docs/what-it-checks.md#linux-rig-macos-desktop-or-windows-desktop-what-each-one-tells-you) |
| **Test library changes automatically** | [the Linux rig](#the-linux-rig) |
| **Help out**, or see what's next | [docs/TODO.md](docs/TODO.md) and [CONTRIBUTING.md](CONTRIBUTING.md) |

**New to this?** The demo is the place to begin. Setting it up takes some work in a terminal: installing Python, putting the
firmware on the board and pairing it. The guide goes through it step by step. You need an ESP32 board, a USB cable that
carries data, and a computer with Bluetooth.

## What it answers

The library's own CI only compiles it. This finds out:

- Does pressing button 5 give exactly one button press on the computer?
- Do sticks, triggers, hats and special buttons end up where they should?
- Do the battery level and the device's name and version arrive?
- Does the computer get the same description of the gamepad (the HID descriptor) that the library made?
- How fast do inputs get through the air, and are any lost in half an hour of play?

Where the same input is right on one computer and wrong on another, the difference is that system's own gamepad support.
[docs/what-it-checks.md](docs/what-it-checks.md) lists every area, the quirks found so far, and Linux, macOS and Windows
side by side.

## The Linux rig

A small Linux computer with ESP32 boards on a USB hub. CI builds the firmware, flashes the boards, pairs them and runs the
suite. The rig needs no screen and builds no firmware itself, so a small old PC will do, or a Raspberry Pi for one or two
boards. Two more kinds of host check the same boards: another ESP32 running Bluepad32, and a second Linux computer.

[docs/how-it-works.md](docs/how-it-works.md) has the parts, the repo's layout, the firmware profiles and how to run it by
hand.

### Set up the rig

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
runs on macOS / Windows: [On a Mac or a Windows PC](#on-a-mac-or-a-windows-pc).

## On a Mac or a Windows PC

The [desktop tester](desktop/README.md) drives a board the same way, and reads it as an app or a game does (SDL, hidapi).
It runs the checks that don't need Linux.

- **macOS**: in regular use, also by itself while the Mac is idle.
- **Windows**: in progress. The suite and long runs pass on the one PC they have been tried on, started by hand.

The first pairing is done once: on macOS `desktop/pair-assist.py --auto` makes it with no clicks, on Windows by hand in
Settings.

## TODO

What's in progress, and ideas to pick up next: **[docs/TODO.md](docs/TODO.md)**.

## Built on

This project exists because of two open-source projects, and it tests both of them:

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

## Docs

| Page | What |
|---|---|
| [`docs/how-it-works.md`](docs/how-it-works.md) | the rig's parts, the repo's layout, the firmware profiles, running it by hand |
| [`docs/what-it-checks.md`](docs/what-it-checks.md) | what each test area covers, known quirks, Linux, macOS and Windows compared |
| [`desktop/README.md`](desktop/README.md), [`docs/desktop/`](docs/desktop/) | testing a board on a Mac or a Windows PC |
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
