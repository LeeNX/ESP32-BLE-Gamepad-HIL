# Serial protocol (`firmware/src/hil_runner.cpp`)

Part of the [ESP32-BLE-Gamepad HIL rig](../README.md) docs.

115200 8N1, one `\n`-terminated command per line, one reply line each. The boot
banner and any debug lines are skipped by the host.

Commands sent before Bluetooth is up (the first fraction of a second after a
restart) wait and are answered once it is. If it isn't up 5 s after the
restart, the board answers `PING`, `HELP`, `ID?`, `NAME?`, `IDENT?`, `REBOOT`,
`FACTORYRESET`, `SLOTS?` and `BOOT`, and `ERR ble not started` to the rest.

| Command | Reply |
|---|---|
| `PING` | `PONG` |
| `HELP` | `#` lines listing the commands, then `OK`. For typing by hand; scripts skip `#` lines |
| `STATE?` | `STATE src=serial buttons=0x<hex> x=<n> y=<n> …` — the state the serial commands have set: buttons as a hex bitmask (bit 0 = button 1, at least two digits), then each axis the profile enables (`CONFIG?` `axes=`), by its `AXIS` name. The same format as the Perfect Open Gamepad firmware's `STATE?`, where `src=gpio` means wired inputs |
| `REBOOT` | `OK`, then the board restarts. The name, accept and ban lists and bonds persist (they are in NVS); the input state the serial commands set (buttons, axes, hats) does not: it starts over |
| `ID?` | `ID hil_runner profile=… board=… built=…` |
| `NAME?` | `NAME <advertised BLE name>` — `getDeviceName()`; `HILpad <board>`, or `HILdev <board>` / a `-D HIL_DEVICE_NAME` override for the `local` profile; `HILdev c3-077A` on a desktop build, ending in the last four digits of `ADDR?` |
| `NAME <text>` / `NAME -` | `OK name=<name> restarting` (or `… unchanged`) — store (or clear) the advertised name in NVS, ≤ 18 printable chars, and restart to apply it; `ERR range` / `ERR args` / `ERR nvs`. Set by the harness from `[board.<b>] ble_name` (`hil/identity.py`) |
| `ALLOW <addr>[,<addr>…]` / `ALLOW -` | `OK allow=<addrs\|->` — only these hosts may connect (or any host): NimBLE's filter accept list + an advertising connect filter, stored in NVS (the `OK` confirms the stored list), ≤ 4 addresses (each as public and random). Applied at once with no host connected; with one connected, a host the list leaves out is disconnected and the list goes into the controller once nothing is connected (advertising stays off until then, so no host joins under the old list). Setting the list the controller already has changes nothing. If advertising is off for 2 s when the board has room for another host and no list is waiting, the board starts it again (`STATS?` `adv_rescue=`); `ERR args` / `ERR range`. Set by the harness to the host under test |
| `BAN CURRENT` / `BAN <addr>` / `UNBAN <addr>` / `BAN -` | `OK ban=<addrs\|->` — keep a host off: the connected one (by identity address, so a host with changing private addresses is caught once it has paired) or an address, ≤ 4, stored in NVS; `BAN -` clears them. A banned host is disconnected as soon as it connects and its bond dropped (enforced by the firmware: the accept list can only allow). The harness lifts a ban on its own host. `ERR notconnected` / `ERR args` / `ERR range` |
| `BAN?` | `BAN <addrs\|->` |
| `IDENT?` | `IDENT stored=<0\|1> allow=<addrs\|-> ban=<addrs\|->` — whether a name is stored (else the built-in one is advertised), the accept list and the banned hosts |
| `SETTINGS?` | `SETTINGS board=<b> profile=<p> slot=<n> bonds=<n> allow=<addrs\|-> ban=<addrs\|-> led=<LED?'s reply, ":" for spaces> led_stored=<0\|1> stored=<0\|1> name=<advertised name>` — every setting in one line (`led_stored`: set by `LED PIN`, not the build); the name is last, as it may contain spaces |
| `FACTORYRESET` | `OK factoryreset restarting` — erase NVS (stored name, accept list, bans, every bond) and restart on the built-in defaults, on the same OTA slot; `ERR nvs` |
| `ADDR?` | `ADDR <aa:bb:cc:dd:ee:ff>` — this board's own BLE address (`NimBLEDevice::getAddress()`), e.g. to point a Bluepad32 observer's `allow <addr>` at it |
| `SLOTS?` | `SLOTS running=<n> boot=<n> count=<n> <i>=<sha256>/<state>/<project>/<version> …` (or `<i>=empty`) — the OTA app slots; only meaningful on a board flashed with a multi-slot bundle (`docs/multislot-ota.md`). `running=-1` means a factory app (the observer's single-app layout) |
| `BOOT <n> [WIPE]` | `OK`, then the board restarts into OTA slot `<n>` (`WIPE`: NVS — bonds — erased first); `<n>` is a single digit. `ERR no_such_slot` / `slot_empty` / `image_invalid` / `nvs_erase_failed` / `args` — any `ERR` leaves the next-boot slot unchanged. What `tester/flash.py` uses to switch a multi-slot board, `docs/multislot-ota.md` |
| `CONFIG?` | `CONFIG buttons=… hats=… axes=… special=… axesMin=… axesMax=… vid=… pid=… ver=… reportId=… feat=… out=… profile=… libsha=…` — `libsha` is the ESP32-BLE-Gamepad commit this build embeds (`-D HIL_LIB_SHA`, set by `builder/build.sh`; `"unknown"` for a from-source dev build). `conftest.py`'s `dut` fixture checks it against the flashed bundle's `manifest.json` `lib_sha` to catch a stale/wrong flash — same board/profile/layout can still be the wrong build |
| `DIS?` | `DIS model=… serial=… fw=… hw=… sw=… mfr=…` — the DIS strings the firmware configured |
| `PNP?` | `PNP vidsrc=1 vid=… pid=… ver=…` |
| `RSIZE?` | `RSIZE report=<n> descriptor=<n>` |
| `RMAP?` | `RMAP <len> <hex>` — the generated HID report descriptor bytes |
| `PEERINFO?` | `PEER interval=<1.25ms units> latency=<n> timeout=<10ms units> mtu=<n>` / `ERR notconnected` — the live link, found by handle like `SEC?` (not `getPeerInfo()`, whose slot bug read all zeros) |
| `SEC?` | `SEC enc=<0\|1> auth=<0\|1> bonded=<0\|1> keysize=<n>` / `ERR notconnected` — the live link's security state (`ble_gap_conn_find` by handle, not `getPeerInfo()`); `test_reconnect.py` checks a kept-bond reconnect comes back `enc=1 bonded=1` |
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
| `BATTERY <0..100>` | `OK` — on `sinput` also sends an input report, which carries the level |
| `BATTERY SWEEP` / `BATTERY SWEEP?` | `SWEEP <on> <ms>` — resume / query the `-D HIL_BATTERY_SWEEP_MS` sweep (any `BATTERY <n>` pauses it); `SWEEP` without the flag: `ERR disabled` |
| `POWERSTATE <info> <discharging> <charging> <level>` | `OK` — 2-bit fields for `setPowerStateAll()`; on `sinput` also sends an input report, which carries the plug status |
| `FEATURE?` | `FEATURE recv=0\|1 <hex>` — `isFeatureReceived()` + `getFeatureBuffer()` |
| `FEATURE SET <hex>` | `OK` — `setFeatureBuffer()` |
| `OUTPUT?` | `OUTPUT recv=0\|1 <hex>` — `isOutputReceived()` + `getOutputBuffer()` |
| `RESET` | `OK` — zero buttons, axes, hats (and IMU + touch on `sinput`, where it also puts `HEARTBEAT` back to the library default) |
| `SIM <rudder\|throttle\|accelerator\|brake\|steering> <int16>` | `OK` / `ERR disabled` / `ERR control` / `ERR range` — a Simulation Controls value (`maxfeat`: accelerator, brake); `CONFIG?` lists the enabled ones as `sim=` |
| `MOTION <gx> <gy> <gz> <ax> <ay> <az>` | `OK` / `ERR range` / `ERR disabled` — `sinput` only: raw int16 gyro + accel counts into the SInput report's IMU block |
| `TOUCH <0\|1> <x> <y> <pressure>` | `OK` / `ERR range` / `ERR disabled` — `sinput` only: touchpad finger; pressure 0 = lifted |
| `HEARTBEAT <ms>` / `HEARTBEAT?` | `HEARTBEAT <ms>` / `ERR range` / `ERR disabled` / `ERR unsupported` — `sinput` only: the library's SInput heartbeat, which resends the input report after `<ms>` without one so battery and power state reach the host while nothing moves (library default 60000, `0` = off). `ERR unsupported`: the library under test predates it |
| `RUMBLE?` / `RGB?` / `PLED?` | `RUMBLE recv=0\|1 left=<n> right=<n>` / `RGB recv=0\|1 r= g= b=` / `PLED recv=0\|1 <n>` / `ERR disabled` — `sinput` only: what the host last sent (haptic type 2 amplitudes, RGB, player LED index). `recv=1` means new since the last query |
| `TEMP?` | `TEMP <celsius>` — on-die temp sensor, all 3 boards (`firmware/include/hil_stats.h`). C3/S3: the IDF driver over 20–100 °C (Arduino's `temperatureRead()` uses 10–50 °C, and these chips idle above 50, so it read pinned at the top). Classic esp32: an undocumented ROM function, uncalibrated, reads high, in 0.56 °C (1 °F) steps. A trend indicator, not a precise value |
| `STATS?` | `STATS up=<ms> reset=<reason> temp=<°C> cpu0=<%> [cpu1=<%>] bt=<%> heap=<b> heap_min=<b> heap_big=<b> conn=<0\|1> stack_loop=<b> stack_ble=<b> reports=<n> rssi=<dBm> links=<n> link_ms=<ms> disc=<reason> adv_rescue=<n> adv=<0\|1> peers=<n> live=<n> adv_refresh=<n> adv_refresh_err=<n> [usb_nudge=<n>] took_us=<us>` — MCU health for the trend log (`host/hil/mcustats.py`). CPU figures are % of one core since the previous `STATS?`: `cpuN` = 100 − that core's idle task (the loop task polls serial without sleeping, so its core reads ~100%); `bt` = the Bluetooth tasks (`nimble_host` + `btController`). `heap_min` = lowest free heap since boot; `stack_*` = least free stack ever, bytes; `reports` = input reports sent since boot; `reset` = why the chip last restarted (`brownout`, `panic`, `task_wdt`, …). `rssi` = the connected host's signal as the board receives it; `links` = connections since boot; `link_ms` = how long the oldest live one has been up (`na` with none), so a second host that comes and goes doesn't reset it (a link already up when the board starts tracking, within ms of boot, is timed from then); `disc` = why the last one ended, as the board saw it: an HCI reason (`0x13` the host closed it, `0x08` supervision timeout, `0x3e` never established, …) or `hsN` for a NimBLE host error. `adv_rescue` = times since boot the board restarted advertising that had stopped by itself while it had room for another host (see `ALLOW`). `adv` = whether NimBLE's host says it is advertising; `peers` = the hosts on the server's peer list, which the library's room-for-another-host check reads; `live` = the links NimBLE's host has (the server's peers and the board's own link table, each confirmed). `live` below `peers` means stale entries; `adv=0` with room means the restart above should run within about 2 s. It doesn't run before advertising has been seen once since boot, or while an `ALLOW` change is waiting with a host connected (that holds advertising off deliberately), so only a repeated `adv=0` outside those is a failed restart. `adv=1` while scans keep seeing nothing may mean the controller stopped without the host knowing, or is advertising an empty payload (one missed scan proves nothing): seen on an S3, where a scan by name or HID service missed the board while an unnamed advertiser came and went with its advertising. So while advertising, the board sends NimBLE's copy of the advertising data (name, appearance, HID service) again every 5 s: `adv_refresh` = those resends since boot, `adv_refresh_err` = the ones the stack refused (a rising count means the payload can't be put back). `advRescue()` and `ALLOW` count room from `live`, and the ban and accept-list check walks those links, so a host the stale list missed is still dropped: a banned one at once, paired or not, one off the accept list once a host has paired. `usb_nudge` (only on a build whose console is the chip's own USB port) = times since boot the board got its console going again after its replies had stuck in the USB driver. `up` is 64-bit (no wrap at 49.7 days). Unmeasurable values read `na`. Takes ~5 ms on the MCU |
| `TASKS?` | `TASKS span_ms=<n> <task>:<cpu %>:<least free stack> …` — a one-line "top": every FreeRTOS task's share of one core since the previous `TASKS?`, and its stack low-water mark in bytes |
| `LED ON\|OFF` | `OK` / `ERR unsupported` — explicit override of the activity LED; `ERR unsupported` with no LED set (`LED PIN`, or the build's `HIL_LED_PIN`) |
| `LED <r> <g> <b>` | `OK` / `ERR range` / `ERR unsupported` — set an RGB activity LED (`led_pin = "RGB<gpio>"`) to a colour, 0..255 each; `ERR unsupported` on a single-colour LED. Held until the next non-LED command |
| `LED?` | `LED rgb <gpio>` / `LED mono <gpio>[ inv]` / `LED none` — the activity LED in use |
| `LED PIN <gpio> [INV]` / `LED PIN RGB<gpio>` / `LED PIN NONE\|DEFAULT` | `OK led=<none\|mono <gpio>[ inv]\|rgb <gpio>>` / `ERR args` / `ERR range` / `ERR nvs` — store which activity LED the board has and use it at once, no restart. `INV`: lit when the pin is low. `DEFAULT`: the build's own again. `ERR range`: a pin the chip lacks, or one the flash, the console or the USB port uses. Kept in NVS (`FACTORYRESET` clears it). How to find a board's LED: [desktop/firmware.md](desktop/firmware.md#4-set-the-led-optional) |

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
shared BLE space. A desktop build (`builder/build.sh --desktop`) without a name
of its own ends it in the last four digits of the board's BLE address.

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

Hand-test: `python3 -m serial.tools.miniterm <port> 115200`, type `HELP`, `PING`,
`CONFIG?`, `CONN?`, `PRESS 5`, `AXIS x 16000`, `HAT 4 3`.

## Shared with the Perfect Open Gamepad firmware

The [Perfect Open Gamepad (POG)](https://gitlab.com/leet/perfect-open-gamepad) firmware follows this protocol: commands both define keep the same names, arguments and replies. POG added some of its own in the same style; `HELP`, `STATE?` and `REBOOT` above came from there. The others don't fit the runner, which has only its serial port, no wired inputs and no settings beyond those above:

| POG command | Why it isn't in `hil_runner` |
|---|---|
| `PROTO?`, `AUTH <pin>` / `LEVEL?` / `LOGOUT` | For a console reachable over Bluetooth (NUS): companion-app identity and access levels. The runner's console is USB serial only |
| `LINK?` | Per-link detail for a gamepad on USB and Bluetooth at once; the runner is Bluetooth only, and `CONN?` covers it |
| `DEBUG?` / `DEBUG ON\|OFF` | Chooses serial or wired inputs; the runner has only serial ones |
| `GET` / `SET` / `SAVE` / `DEFAULTS` | Generic settings; the runner's few settings (`NAME`, `ALLOW`, `BAN`) are stored as they are set |
| `CAL …`, `RAW …` | Stick calibration and injected raw readings; the runner has no stick |
| `FW?`, `OTA …` | Firmware identity and updates over the console. The runner is installed with `esptool` from bundles, has no version of its own beyond `CONFIG?` `libsha`, and `SLOTS?` / `BOOT` already cover the slots. Worth adding if the rig ever updates boards without a cable |

## How pairing works

BlueZ needs a registered agent to confirm even a no-MITM "Just Works" pairing,
and an agent only lives as long as the `bluetoothctl` that registered it. BlueZ
5.82 additionally drops discovered-but-unconnected devices the moment scanning
stops, and its `NoInputNoOutput` agent still prompts `[agent] Accept pairing
(yes/no)`. So `host/hil/bluetooth.py` keeps one long-lived `bluetoothctl`
session (`BtCtl`) open for the whole run: it holds the agent, keeps discovery
running, auto-answers any `(yes/no)` prompt with `yes`, and drops any bond it
has no state record for (unknown provenance → re-pair).
