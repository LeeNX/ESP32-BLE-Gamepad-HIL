# Observer matrix (Bluepad32)

Part of the [ESP32-BLE-Gamepad HIL rig](../README.md) docs.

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
  `allow` filter on boot. `bp32_hil.py` sets `allow` to the gamepad's address as soon as the observer's console
  is up; the observer then drops any other device that connected in the meantime and refuses one at ready
  (`HIL dropped` / `HIL rejected` in the lane's log), so another gamepad in range can't stand in for the rig's. The reset uses RTS → EN on its console bridge, or the
  board's native USB when the bridge has no EN wiring (the esp32c3's FTDI). A
  board sitting a rotation out is reset first, since it's the previous observer,
  and every observer is reset when the run ends. Otherwise an observer can stay
  linked to a gamepad that another lane, or the next bench, is using.
- `hil.usbhealth` checks the USB bus before the run and after every flash and
  cell; the first unhealthy check stops the run (see
  [ESP32-S3 dual-USB-C setup](boards.md#esp32-s3-dual-usb-c-setup)).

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
rotation, `sinput`) on every push, the full one in the full validation (weekly
and on a release) — see [CI](ci.md).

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
