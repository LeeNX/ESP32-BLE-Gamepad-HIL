# How the rig works

What the parts are, where they live, and how to run them. New here? Start with the [README](../README.md). What the tests
check is in [what-it-checks.md](what-it-checks.md).

## Two roles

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
  3B+); see [`docs/remote-ble-host.md`](remote-ble-host.md).

BlueZ on the tester is one host. The **observer matrix** adds a second: another rig
ESP32 running [Bluepad32](https://github.com/ricardoquesada/bluepad32), the
controller library many ESP32 projects use as their host, pairs with a gamepad
board and reports what it parsed. Each board takes turns as that observer, so
every board is checked by both hosts — see
[Observer matrix](observer-matrix.md).

The library repo drives this end to end with its `scripts/hil.sh` (build,
push to the tester, run, pull results). One box can be both roles
(`./run.sh` does builder then tester locally).

## Layout

| Path | What |
|---|---|
| `firmware/` | PlatformIO project — `hil_runner` serial-command firmware, `hil_profile.h` layout profiles (see below) |
| `builder/build.sh` `builder/make_bundle.py` | compile → firmware bundle(s) → optional `--push` rsync to the tester. Library path comes from `$HIL_LIB_DIR` (exported from `rig.lib_dir`) |
| `firmware/observer/` | the Bluepad32 **observer** firmware — an ESP-IDF project whose `observer.c` prints what Bluepad32 parsed as `HIL ...` lines; Bluepad32 itself stays outside the repo (see [Observer matrix](observer-matrix.md)) |
| `builder/build-observers.sh` `builder/fetch-bluepad32.sh` | build the observer bundles (`bundles/matrix/<board>-bp32obs-*`) against the Bluepad32 pinned in `[observer]`, fetching it when no checkout of your own is configured |
| `tester/bootstrap-host.sh` (root) `tester/bootstrap.sh` (user) | tester provisioning, split: privileged half (apt / bluetooth / groups / udev / `HIL_BT_ADAPTER`) vs unprivileged half (venv / config / health check); see [`docs/rig-setup.md`](rig-setup.md) |
| `tester/bootstrap-sinput.sh` `-sdl3.sh` `-watchdog.sh` `-pi-storage.sh` `-remote-ssh.sh` `-soak-timer.sh` | optional extras: the SInput driver, the SDL3 probe, a USB watchdog, Raspberry Pi microSD care (`tester/pi-storage/`), the ssh link to a second BLE host, the idle soak timer |
| `tester/flash.py` `tester/test.sh` | flash a bundle (multi-slot: boot it from the board's OTA slot cache when it's already there, else write just the app — `docs/multislot-ota.md`), run the suite + benchmark, write `results/`; SKIPs a board the tester doesn't have |
| `tester/slot.py` | list / verify / switch a board's OTA slots over its console |
| `tester/fetch_release.py` | download a release's firmware bundles into `bundles/<tag>/`, checked against its SHA256SUMS (standard library only: for a host that doesn't build, like a Windows PC) |
| `tester/test-all.sh` | loop `tester/test.sh` over every bundle in `~/hil-bundles`, retrying a failed bundle up to `$HIL_RETRY_COUNT` times (default 3, doubling `$HIL_RETRY_PAUSE`-second pause between each, default 15s — both overridable); a solo/sequential retry (including `--bench`) also restarts the BT adapter first (unsafe during `--by-board`'s parallel phase 2, so that path skips it — see `recover_adapter` in the script); `--by-board` runs the boards as parallel lanes (functional only, what CI runs by default); `--bench` is the sequential sweep (weekly + at release) |
| `tester/test-matrix.sh` | the observer matrix: rotations of one observer + two gamepads, BlueZ and Bluepad32 lanes, USB health guards per step; writes `results/matrix-verdicts.md` |
| `tester/sinput_hil.py` `tester/bp32_hil.py` | the `sinput` profile under hid-generic and under the [`hid-sinput`](https://github.com/LeeNX/linux-hid-sinput) kernel driver (`--latency` times every input path); what a Bluepad32 observer parses from a gamepad |
| `tester/sdl3_compare.py` `tester/bootstrap-sdl3.sh` | what an SDL3 app sees of the `sinput` profile: SDL's HIDAPI driver vs its evdev path, under both kernel drivers (report-only); installs the pinned `sdl3probe` ([LeeNX/sdl3-sinput-probe](https://github.com/LeeNX/sdl3-sinput-probe)) |
| `tester/rfc2217_serve.py` `tester/remote-host-check.sh` `tester/ci-arm64.sh` | test the rig's boards from a second BLE host: the rig serves the board consoles over RFC2217 through ssh, and the remote host runs the suite plus kept-bond reconnect rounds; by hand, or as CI's arm64 target (`ci-arm64.sh`); see [`docs/remote-ble-host.md`](remote-ble-host.md) |
| `tester/idle-soak.sh` `tester/soak-scheduler.sh` `host/soak/` `host/hil/soak.py` | idle soak: long runs of one board while the rig is idle (leaks, drift, reconnects), started by a timer (`tester/bootstrap-soak-timer.sh`) and giving the rig up within a minute when a run asks; see [`docs/TODO.md`](TODO.md) "Idle soak" |
| `tester/rig-lock.sh` `tester/rig-status.sh` `tester/rig-kill.sh` `host/hil/riglock.py` | one-rig `flock` + run-status file — serialise CI and local runs; `rig-status.sh` shows who/what is running, `rig-kill.sh` aborts it (see [CI](ci.md#rig-lock--status)) |
| `host/conftest.py` `host/hil/` `host/tests/` | the pytest suite. Helpers: `serialdev`, `evdev_utils`, `bluetooth`, `gatt` (DIS/PnP/battery over BlueZ D-Bus), `hidraw` (Feature/Output reports + descriptor), `latency`+`bench`, `pathlatency` (one report timed on several input paths), `sysinfo`, `detect` (present boards), `usbhealth` (USB bus guard), `names` (exact board-name matching), `charts`, `summarize`, `matrixsummary`, `healthsummary` (rig health for the job summary) |
| `hil_config.toml` (+ gitignored `hil_config.local.toml`) | per-machine ports, ssh host, builder board/profile matrix, per-board `enabled` |
| `run.sh` | one-box: build all bundles then flash+test each |
| `scripts/release.sh` `scripts/make-release-artifacts.sh` | cut a rig release (`VERSION` + `CHANGELOG.md` → tag → `release.yml`); see [RELEASE.md](../RELEASE.md) |
| `scripts/update-goldens.py` | rebuild + reflash a board per profile, read `RMAP?` over serial, rewrite `firmware/golden/<profile>.hiddesc` — after an intentional descriptor change |
| `.github/workflows/hil.yml` `release.yml` `observer.yml` | CI: build the firmware and the observers in parallel → SSH-to-tester suite + observer matrix; tag → firmware/suite release; `observer.yml` also builds the observers on its own whenever their sources change |
| [`docs/TODO.md`](TODO.md) | what is open, ranked easy to hard, and what is done |

## Compile profiles (`firmware/include/hil_profile.h`)

| Profile | Layout | Why it's there | In CI |
|---|---|---|---|
| `default` | 64 btn, 4 hat, 8 axis (0..32767) | what most people run — the known-good baseline (mirrors `TestAll.ino`) | weekly + release |
| `specials` | 16 btn, X/Y axis (**−32767..32767**), 8 special buttons, **Output + Feature reports** | the fragile, least-exercised surface in one flash: special usages, signed axes (`test_ranges` negative rail), and the O/F report plumbing (`setEnable{Output,Feature}Report`) | weekly + release |
| `maxbtn` | 128 btn, no hats/axes | the largest layout the HID transport currently supports — the library's 128-button ceiling | weekly + release |
| `minimal` | 2 btn, X/Y axis | smallest input report — the latency-curve low-end anchor | every push |
| `maxfeat` | 16 btn, 1 hat, 6 axis (x/y/z/rx/ry/rz), accelerator + brake, home + back | max *features* rather than max buttons: everything Bluepad32's generic HID parser maps, in one descriptor (button 16 is the first it drops). The observer matrix's "max" profile; `maxbtn` still pins the library's 128-button ceiling | every push |
| `sinput` | SInput mode: 25 btn, 1 hat, sticks x/y + z/rz, triggers rx/ry, start/select/home, IMU, RGB, rumble, touchpad; VID/PID `2E8A:10C6` | for SInput-aware observers (SDL3 with the SInput hint, Bluepad32). Drives the SInput-only commands (`MOTION`, `TOUCH`, `RUMBLE?`, `RGB?`, `PLED?`). Needs a library with `GamepadMode::SInput` (0.8.0+). The pytest suite doesn't run it: [`tester/sinput_hil.py`](sinput.md) and the observer matrix do | every push (quick observer matrix) |
| `local` | 4 btn, 1 hat, 2 axis | **ad-hoc, not built by CI** — for local developer smoke tests ([`desktop/`](../desktop/)). Advertises as `HILdev <board>`, not `HILpad <board>`, so a dev board doesn't clash with the rig | never |

Every push runs `minimal` and `maxfeat` through the suite and `sinput` through
a quick observer matrix. The full validation — weekly, and on every release —
runs all six with the bench and the full matrix; the release ships every
profile ([RELEASE.md](../RELEASE.md)).
`specials` absorbed the old `signed-axes` and `reports` profiles (signed range +
O/F reports cost descriptor bytes, not input-report bytes) and is trimmed to X/Y
with no hat to stay clear of the fixed 150-byte descriptor buffer. `local` is
developer-only — never built by CI or a release.

Each profile is a distinct HID report descriptor; the host caches the descriptor
at bond time, so switching profiles on a board makes the old bond stale and the
harness re-pairs automatically (it records `{mac, profile}` per device in
`~/.cache/esp32-hil/state.json`).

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

# pytest directly against a hand-flashed board (no builder needed); write --port=<port>, with the "=":
# after a space, pytest takes /dev/... for a test path and none of the options work
~/.venvs/hil/bin/pytest --board esp32dev --no-flash --port=/dev/ttyUSB0
```

Useful pytest options: `--bundle <dir>` (flash a bundle via esptool),
`--no-flash`, `--no-pair`, `--repair` (drop bond + pair fresh), `--profile`,
`--bench` (latency / throughput sweep), `--update-golden` (rewrite the HID
descriptor golden files), `--device-name` (the advertised name, for a board
built with a name override and tested with `--no-flash`).

After an **intentional descriptor change** (a new profile, a changed layout),
regenerate the goldens with [`scripts/update-goldens.py`](../scripts/update-goldens.py) —
it builds, flashes one board, reads the descriptor back over serial (`RMAP?` —
no BLE, no Linux), and writes `firmware/golden/<profile>.hiddesc`, refusing any
that overruns the 150-byte buffer. Runs on any dev box with PlatformIO + a wired
board (the tester has no PlatformIO; it only flashes prebuilt bundles):

```bash
desktop/.venv/bin/python scripts/update-goldens.py specials minimal
git add firmware/golden/ && git commit
```
