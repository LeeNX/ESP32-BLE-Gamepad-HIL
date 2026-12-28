# Hardware and firmware

Part of the [desktop tester](../../desktop/README.md) docs. Commands run from `desktop/` unless a step says otherwise.

What a desktop host needs besides the computer, and how to get firmware onto the boards. The rig's own hardware is
in [rig-hardware.md](../rig-hardware.md); the boards themselves in [boards.md](../boards.md).

## What you need

- **A board**: an esp32dev (classic ESP32), an ESP32-C3 or an ESP32-S3, the same kinds the rig tests.
- **A USB data cable** to it, for the serial command channel and flashing. A charge-only cable shows no port.
- **A USB-serial driver** for the board's bridge, if it has one (CP210x / CH34x on most esp32dev boards: usually
  built into macOS; Windows Update often installs it, or the vendor's VCP driver). A C3 or S3 on its own USB-C port
  needs no driver, but does need a desktop bundle ([firmware.md](firmware.md)).
- **Bluetooth LE** on the computer: the BLE host under test. Any recent Mac has it; on a PC, the built-in adapter or
  a USB dongle.
- **A name of its own** for each board (below), so it isn't taken for the rig's boards or another desk's.

## Firmware: ready-made, or your own

**Start with a release's desktop bundle: [firmware.md](firmware.md).** No build tools needed. The rest of this page is
for building your own.

## The `local` profile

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

## Building bundles for a desk board

The page's Flash list reads `../bundles/` (gitignored: local to this Mac), and so does `tester/flash.py`. Building
needs PlatformIO and a library checkout (the builder's setup; [docs/rig-setup.md](../rig-setup.md)). For a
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

- **Profiles** are described at the top of [hil_config.toml](../../hil_config.toml). `sinput` bundles land in
  `bundles/mac/matrix/`.
- **The name** keeps a desk board apart from the rig's `HILpad` boards. Bluetooth reaches between rooms: in the
  v0.15.0 validation a rig observer took a desk C3 for one of its own (CHANGELOG, Unreleased).
- **The LED** is optional (`docs/rig-hardware.md`): left out, the build has none and Blink LED says so. A C3
  SuperMini's LED is wired the other way round, so it stays lit and blinks off.
- **A C3 or S3 on its USB-C port** needs the USB-console flags. A build without them talks on the UART pins and
  goes silent over the cable; the page hides such bundles for a board on its USB port.
- **Release bundles** (the release's firmware tarball) are rig builds: `HILpad` names and UART-console C3/S3. They
  work on an esp32dev; rename it afterwards with `NAME <text>`. The release's desktop bundles ([firmware.md](firmware.md))
  need neither.
- **Another profile changes the HID layout** the Mac has stored: after flashing or booting one, use **Forget &
  re-pair** (or `pair-assist.py --reconnect`, step 4 of
  [Re-flashing a board on the Mac](unattended.md#re-flashing-a-board-on-the-mac)).

## A C3 or S3 on its USB-C port

The rig's C3 and S3 bundles put hil_runner's console on UART0 (on the C3, GPIO21/20). A C3 or S3 on its USB-C port
alone needs the USB-console flags, or the build talks on the UART pins and goes silent over the cable (HIL Desktop
hides such bundles for a board on its USB port). A release's desktop bundles have them, and so does
`builder/build.sh --desktop` ([firmware.md](firmware.md)). By hand, for a C3, from the repo root (the builder's setup:
[rig-setup.md](../rig-setup.md)):

```bash
PLATFORMIO_BUILD_FLAGS="-DARDUINO_USB_MODE=1 -DARDUINO_USB_CDC_ON_BOOT=1 -DHIL_BATTERY_SWEEP_MS=15000" \
  builder/build.sh --boards esp32c3 --name "HILmac c3"
```

`HIL_BATTERY_SWEEP_MS` is optional. It steps the battery level 100 → 0 → 100 by 10 every 15 s while connected, so
the host's Bluetooth menu shows a live link at a glance. `BATTERY <n>` (the GATT tests) pauses it; `BATTERY SWEEP`
resumes it.

## Naming boards

Boards bonded to one host share the VID/PID, so the suite's SDL and raw HID tests pick their board by the
advertised name (`NAME?`): hidapi's product string and SDL's joystick name both carry it. The soak goes by the
board's Bluetooth address (`ADDR?`) instead, so no name can make it take another board, and a board that gives no
address isn't soaked ([unattended.md](unattended.md#soak-sessions-between-the-suite-runs)). hil_runner's `NAME <text>` stores one with no
rebuild (e.g. a release bundle renamed `HILmac esp32dev`, so it doesn't clash with the rig's `HILpad esp32dev`
nearby), or build with `--name`. [Unattended runs](unattended.md#more-than-one-board) has one agent per board.
