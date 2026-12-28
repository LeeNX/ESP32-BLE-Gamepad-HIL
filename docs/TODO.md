# Possible future work

Nothing here is planned. It's a parking lot for ideas that only earn their keep
if someone actually wants the data they'd produce — pick one up when that
happens, not before. The rig's job is to answer questions people are asking; a
test nobody reads is just flash wear.

## Ranked: easy to hard

Easiest first, and the more interesting ones first within each effort. **Effort** is about a day or less (easy), a few
days (medium) or longer (hard). **Interest** is how much the answer or feature would be worth to us: a first guess, so
change it freely. The details are below, by topic, in the same order; finished items are under [Done](#done).

| Item | Effort | Interest | Status | Details |
|---|---|---|---|---|
| Quick x64-only rig runs | Easy | High | started | [Infrastructure](#reporting--infrastructure) |
| Ship desktop results from Windows | Easy | High | started | [Infrastructure](#reporting--infrastructure) |
| Temperature / humidity sensor in the rig box | Easy | High | needs a sensor | [Hardware](#rig-hardware) |
| TX power level test | Easy | Medium | - | [Features](#feature-coverage-gaps) |
| Simulation controls on the BlueZ host | Easy | Medium | - | [Features](#feature-coverage-gaps) |
| Move the NimBLE-Arduino pin up | Easy | Medium | needs a NimBLE release | [Infrastructure](#reporting--infrastructure) |
| Look at the Mac's 29 no-link runs | Easy | Low | started | [Infrastructure](#reporting--infrastructure) |
| SDL battery: mark the known gap as old | Easy | Low | needs a library release | [Features](#feature-coverage-gaps) |
| macOS back in the required CI check | Easy | Low | needs GitHub's runners | [Infrastructure](#reporting--infrastructure) |
| Clean power-off button | Easy | Low | needs parts | [Hardware](#rig-hardware) |
| Wire the status LEDs | Easy | Low | needs parts | [Hardware](#rig-hardware) |
| Board stops advertising while connected: still so? | Medium | High | - | [Infrastructure](#reporting--infrastructure) |
| Board stops taking hosts after `ALLOW` | Medium | High | - | [Features](#feature-coverage-gaps) |
| Bench trend history | Medium | High | - | [Infrastructure](#reporting--infrastructure) |
| Idle soak: trend flags and history | Medium | High | started | [Idle soak](#idle-soak-long-run-testing-on-an-idle-rig) |
| Check the desktop builds on the rig | Medium | Medium | - | [Infrastructure](#reporting--infrastructure) |
| Self-healing Bluepad32 lane | Medium | Medium | - | [Infrastructure](#reporting--infrastructure) |
| Feature tags and a coverage gate | Medium | Medium | - | [Infrastructure](#reporting--infrastructure) |
| Live link RSSI on the host side | Medium | Medium | - | [Infrastructure](#reporting--infrastructure) |
| arm64: controller and kernels | Medium | Medium | - | [Infrastructure](#reporting--infrastructure) |
| Idle soak: stop on hardware faults | Medium | Medium | - | [Idle soak](#idle-soak-long-run-testing-on-an-idle-rig) |
| Idle soak: observer lanes, pinning a board | Medium | Medium | started | [Idle soak](#idle-soak-long-run-testing-on-an-idle-rig) |
| Idle soak: no grab-back race | Medium | Low | - | [Idle soak](#idle-soak-long-run-testing-on-an-idle-rig) |
| Idle soak: preemptible remote lock holder | Medium | Low | - | [Idle soak](#idle-soak-long-run-testing-on-an-idle-rig) |
| Hard reset / power-cycle button | Medium | Low | needs parts | [Hardware](#rig-hardware) |
| Windows as a full desktop host | Hard | High | started | [Infrastructure](#reporting--infrastructure) |
| One gamepad, several machines | Hard | High | - | [Features](#feature-coverage-gaps) |
| Android as a host | Hard | High | needs a spare phone | [Infrastructure](#reporting--infrastructure) |
| OTA and commands over Bluetooth (NuS) | Hard | Medium | - | [Infrastructure](#reporting--infrastructure) |
| Nordic UART Service test | Hard | Medium | - | [Features](#feature-coverage-gaps) |
| Every board soaking at once | Hard | Medium | - | [Idle soak](#idle-soak-long-run-testing-on-an-idle-rig) |
| Soak lanes side by side | Hard | Medium | - | [Idle soak](#idle-soak-long-run-testing-on-an-idle-rig) |
| Hardware qualification runner | Hard | Medium | - | [Infrastructure](#reporting--infrastructure) |
| One codebase for desktop and Linux | Hard | Medium | - | [Infrastructure](#reporting--infrastructure) |
| Unity lane | Hard | Medium | parked: needs a Unity licence | [Infrastructure](#reporting--infrastructure) |

## Feature coverage gaps

The suite covers the gamepad core well (buttons, hats, axes, special buttons,
HID descriptor, Device Info / PnP, battery, Feature / Output reports, latency),
and the SInput lanes cover the SInput-only features. What's left:

- [ ] **TX power level** (`setTXPowerLevel`) — checkable from the advertising
  data during a scan.
- [ ] **Simulation controls on the BlueZ host.** `SIM` exists and the
  `maxfeat` profile turns on accelerator + brake (in its golden), but only
  the Bluepad32 lane checks them (`bp32_hil.py`: accelerator → throttle,
  brake → brake). No `host/tests/` test reads them through evdev / hidraw,
  and no profile turns on rudder, throttle or steering. Cost: a
  `test_sim.py` on `maxfeat` (skips elsewhere), and maybe a profile with all
  five for a flight / racing descriptor.
- [ ] **SDL's battery at open: mark the KNOWN gap as older-library once #375 ships.**
  ESP32-BLE-Gamepad#375 (merged 2026-12-16, after 0.9.1) sends the SInput report about
  300 ms and 1.5 s after SDL's FEATURES command, so SDL has the battery within about 1 s of
  opening the gamepad. Until then it waits for the next input or the 60 s heartbeat. The
  `fact:battery_at_open` entry in `host/hil/sdl3probe.py` `KNOWN` still describes the old
  library, and `desktop/tests/test_sinput.py::test_battery_known_soon_after_open` xfails on
  it. Once a library release has #375: mark the entry `OLDER_LIBRARY` (as #156 did for
  `fact:battery`), so the fixed library reads `ok` and an older one stays a known gap. Then
  update the sdl3-sinput-probe README's corner case 2 ("merged after 0.9.1, unreleased").
- [ ] **A board can stop taking hosts after `ALLOW` drops one.** Blocks
  multi-host switching (below) and the Mac soak's board-side reconnect. Seen 2026-12-24 on both
  esp32c3 boards, each stuck until `REBOOT`:
  - **The rig's (`maxfeat`), in the overnight two-host loop.** Each batch
    switched it between the tester and the Pi 3B+ with `ALLOW <host>`. After 12
    good switches in batch 1, and 7 in batch 2, the board linked to neither
    host for the rest of the batch. From batch 3 on it was no longer
    advertising: `conn=0`, last `disc=0x16`, with its serial console still
    answering.
  - **The Mac's (`default`), on an idle soak's first board-side reconnect.**
    `ALLOW 02:00:00:00:00:01` didn't drop the Mac within 10 s ("the link
    never dropped"). The soak put the list back to any host, and the link went
    a few minutes later and never came back. The board then read `conn=1`
    with every `PEERINFO?` field 0, and macOS showed no HID device for it, so
    every soak after that was skipped for 7 h.

  Suspect, untested: `allowApply()` in `firmware/src/hil_runner.cpp` has two
  ways to wait forever.
  - With a host connected, it stops advertising and leaves the change
    pending. A board whose connected flag stays set after the link has gone
    (the Mac's) never advertises again.
  - With nothing connected, it waits for the library to start advertising
    again. If its `stop()` lands after the library's restart on disconnect
    (`isConnected()` still true for a moment), nothing restarts it (the rig's).

  Next:
  - Run the switch loop with the board's console logged, adding `STATS?`, the
    pending flag and `isAdvertising()` to a status line, until it sticks.
  - Then make `allowApply()` start advertising itself once nothing has been
    connected for a moment, and check `getPeerDevices()` rather than trusting
    `isConnected()` alone.
  - The two-host loop (`ALLOW` round-robin, 20 switches an hour) caught it
    within an hour: a lane on it would hold the fix.
- [ ] **Multi-host fast switching (one gamepad, several machines).** A pad
  bonded to N hosts, connected to one at a time, switched by the user: not
  mirroring input to every host at once. What's there:
  - **Bonds:** NimBLE-Arduino keeps `CONFIG_BT_NIMBLE_MAX_BONDS` (3 by
    default, a build flag can raise it), and `CONFIG_BT_NIMBLE_MAX_CCCDS` (8,
    shared by every bond) may run out first: each host subscribes to several
    characteristics. NVS has room (the multi-slot layout's is 24 KB).
  - **Switching works with what the firmware has.** Tried 2026-12-24 on the
    rig's esp32c3 (`maxfeat`), bonded to the tester and to the Pi 3B+: `ALLOW
    <host>` dropped the other host in 0.02–0.22 s, keeping its bond, and the
    chosen host reconnected by itself. 5 of 6 switches took 0.46–2.33 s in
    all, one 6.27 s. Both bonds stayed on the board.
  - **Exclusive on the board; the hosts' view lags.** In a second trial
    (6 switches, each held 8 s) the board counted exactly one new connection
    per switch (`STATS?` `links`), yet the host just shut out still read
    itself connected for up to about 1 s of the hold in 5 of the 6. So the
    overlap is the host's own state catching up, not a second link. Still
    worth closing for a real feature: the library keeps advertising while a
    host is connected (up to `CONFIG_BT_NIMBLE_MAX_CONNECTIONS`, 3) and the
    accept list only goes into the controller once nothing is connected, so a
    shut-out host could connect and be dropped by `hil_runner` within about
    50 ms. One connection at a time (`MAX_CONNECTIONS=1`), or the accept list
    as an advertising filter while connected, rules that out.

  What a real feature needs, in the library, with a HIL lane on the tester
  plus the Pi 3B+ (both reach the rig's boards):
  - host slots in NVS: slot → identity address → name, the name read from the
    host's own GAP Device Name (`0x2A00`) over a client on the same link
    (`NimBLEServer::getClient()`), or a label the user sets when the host
    won't give one;
  - a switch call (`HOST <n>` in `hil_runner`), exclusive as above, and a
    pairing mode that adds a host to a free or chosen slot;
  - for the user: a button combo per slot (Home + 1–4), player LEDs or a
    colour showing the slot (solid connected, blinking reconnecting or
    pairing), names on a screen or in a companion page;
  - a lane: switch round-robin, time each switch, check the other hosts get
    no input and keep their bonds.

  Seen on the way, and fixed: after the Pi 3B+'s soak the board was left
  with its accept list on the Pi only, a host that had just forgotten it.
  `tester/remote-soak.sh` now puts it back on the rig's adapter.
- [ ] **Nordic UART Service** (`sendDataOverNUS`, NUS receive callback) — the
  HIL firmware uses a *wired* serial channel, so this needs a BLE-side test.
  Prior art on the `bluepad32-observer` branch (see below).

## Reporting / infrastructure

- [~] **HIL runs only when the rig can tell something.** Every push to
  `main` / `hil-*` runs the whole plan (x64, observer matrix, arm64; 15-30
  min of the one rig), and a newer push cancels the queued one: on
  2026-12-05 that cancelled four runs in an hour, `main`'s own after a merge
  among them. *Built:* docs-only pushes skip (#116), and so do pushes that
  only touch the idle soak's own files. Still to do: an easy x64-only push
  (a `hil-x64-*` branch prefix or a PR label) for host-side changes; "firmware
  unchanged (cache hit)" in the plan summary; re-queue `main`'s run when a
  branch push cancels it.
- [~] **Ship desktop results by tar over ssh (Windows has no rsync).**
  `unattended.py`'s ship step is rsync over ssh into a key pinned to `rrsync -wo -no-del` (write into the host's
  folder, never read or delete). Windows has `ssh` and `tar.exe` but no rsync: winget has none, MSYS2 / cwRsync
  are unpackaged binaries Smart App Control may block, WSL is heavy, and SFTP can't be made write-only (every host
  shares the results account). So: the PC packs a run directory with Python's `tarfile` and pipes it through
  `ssh`; the far end's key runs a receiver instead of rrsync that unpacks into that host's folder only (plain files
  and directories, no absolute or `..` paths, no links, no reads, no deletes). The receiver lives in this repo, with
  tests; the copy target only installs it and pins the host's key to it. The method per OS goes in `desktop/hostos/`
  (rsync on macOS, tar on Windows; the Mac may move to tar later, for one path). binky-windows' key already reaches
  mimir (rrsync refuses non-rsync, as designed). Discussed 2026-12-27; after #208 and #209. 2026-12-27: the receiver,
  the tar transport and their tests are in; the copy target's key line for binky-windows is the next step there.
- [ ] **NimBLE-Arduino: pinned to `~2.6.0`, and `getPeerInfo()` still broken in 2.6.1.**
  `firmware/platformio.ini` pins `h2zero/NimBLE-Arduino@~2.6.0` (since
  2026-12-17; before that it was unpinned and took 2.6.0 unchosen), which
  now resolves to 2.6.1 (2026-12-21). 2.6.1, like 2.5.2 and 2.6.0, has
  `NimBLEServer::getPeerInfo(index)` return `m_connectedPeers[count]` instead
  of the peer it found, so whenever the live link isn't in slot 0 it reads
  all zeros. hil_runner no longer calls it: `PEERINFO?`, `SEC?` and
  `BAN CURRENT` find the live link by handle (`liveLinkHandle()`), and
  `banCheck()` already used `getPeerInfoByHandle()`. The library itself
  still does (`BleGamepad::getPeerInfo()`), so its users still hit it.
  Upstream `master` has the fix (`getPeerInfoByHandle(peer)`), alongside
  `[Breaking]` callback changes (write-callback value parameter,
  `setCallbacks` renames). Still to do: when a release has the fix, check
  ESP32-BLE-Gamepad against its API, move the pin up and re-run the suite.
- [~] **The Mac's unattended runs in the release notes, next to the soak
  totals.** Decided 2026-12-24: a desktop run (or soak) counts only once its
  board answered on its console (serial; NUS once the runner has one) and
  its BLE link came up. Runs with no board, no link or no tests are listed
  as left out, not failures: desktop runs are best effort, for host variety,
  and a missing link has too many causes to call it the board's. Built:
  `host/hil/desktopruns.py report --since` over what the Macs ship to
  `/srv/hil-results` (#184), and a "Desktop runs" section in `release.yml`.
  The rig's CI user can read `/srv/hil-results` (v0.18.0's notes had the
  section).
  The 29 no-link runs on esp32dev since v0.15.0 may still be worth a look on
  their own.
- [ ] **Put macOS back into the required `desktop-collect` check.** Taken out
  2026-12-26 while GitHub's macOS (arm64) runners kept stalling: a job queued
  15 min with no runner was cancelled and blocked merges. `lint.yml` keeps it as
  `desktop-collect-macos`, switched off since 2026-12-27 (it runs only with the
  repo variable `HIL_MACOS_CI=1`). Once those runners are reliable again, set
  that to watch it run, then add
  `macos-latest` back to `desktop-collect-os`'s matrix and drop that job.
- [ ] **Board stopped advertising while connected (library `ee5245f`,
  2026-12-15).** The C3 (`HILmac c3`, `default`) stayed connected to the Mac
  but no longer advertised, so every GATT test timed out ("no BLE advertisement
  seen"), though they had passed an hour earlier. `STATS?`: `conn=1 links=3
  disc=0x08` (supervision timeout) after 61 min up. A `REBOOT` brought
  advertising back and GATT passed 10/10. Advertising seems not to restart after
  a reconnect. The library was on `fix-sinput-security-request` (with
  `b8111aa`, connection parameters after encryption). It happened again the
  same day (`STATS?`: `conn=1 links=13 disc=0x13` after 2.9 h up): the link
  had come back after `pair-assist.py --reconnect`, run for the other board,
  power-cycled the Mac's Bluetooth. A forced run then failed the same 6 GATT
  tests; `REBOOT` again brought advertising back (GATT 10/10). A power-cycle
  alone doesn't reproduce it, though: straight after that reboot, 9 cycles
  (`blueutil --power 0; sleep 2; blueutil --power 1`, wait for `CONN?`, then
  bleak `find_device_by_name`) each reconnected in about 1 s and still
  advertised (`links` 2 to 10, `disc=0x13`). Both stalls came after an hour or
  more up, so time up (or something else that happened in it) seems to matter.
  On 2026-12-16 the same C3 froze in another way: its USB console stopped
  reading. The port opened and took a write, but `tcdrain()` never returned,
  so a forced unattended run hung for 11 min before it reached pytest. The board
  still advertised and stayed connected. An esptool reset over the USB-Serial/JTAG
  got "No serial data received" and didn't reboot it; only unplugging it did
  (`host/hil/serialdev.py` now fails such a port after 5 s instead of hanging). On
  2026-12-17, about 14 h after that replug (`up=50561598 conn=1 links=5
  disc=0x08`), it had stopped advertising again: 6 GATT tests failed.
  To do: repeat those cycles after a few hours up, check on `master`, then
  report.
- [ ] **Bench trend history.** `--bench` numbers are only ever compared to the
  checked-in `docs/bench/` snapshot. A small time series (per board / profile,
  p50 / p99 / clean-rate) would catch slow drift, not just step regressions.
- [ ] **USB-console builds on the rig.** Releases carry desktop bundles whose
  C3 and S3 console is on the chip's own USB port (`builder/build.sh
  --desktop`, `docs/desktop/firmware.md`), and nothing on the rig runs them.
  The rig's C3 has that port connected too (`flash_port`): flash one there
  and run the serial-only checks through it, before a release ships them.
- [ ] **Self-healing Bluepad32 lane.** `tester/bp32_hil.py` waits up to 90 s
  for `HIL ready` and then fails the lane. On 2026-11-17 the C3 observer's
  pairing with the esp32dev dropped (`Reason=0x3e`) and the gamepad then
  stopped advertising for good, so every C3 → esp32dev lane went red for a
  day. The cause was a bad USB hub port: the kernel logged
  `cp210x ttyUSB0: failed to get comm status: -121`, and moving the cable
  fixed it. Proposal: if the observer isn't ready after ~20 s, ask the gamepad
  `CONN?` / `STATS?`, log what both sides saw (the observer's `Reason=` line and
  the gamepad's state), reset the gamepad (RTS → EN) and retry once. Record the
  retry in the verdict (like `gaps=`) so a flaky port shows up as a warning
  rather than either a red run or a hidden pass. A kernel-log check for
  `-121` / USB disconnects on the lane's ports would point at the hardware
  directly.
- [ ] **Feature-tag markers + a generated coverage gate.** `@pytest.mark.feature("hats")`
  on each test; a script diffs the tag set against a canonical feature list and
  warns (or fails) on anything untested. Self-maintaining version of this
  list.
- [ ] **Live link RSSI on the host side.** The host's view of a board is only
  its advertising RSSI, before a connect and after a disconnect
  (`hil/rssilog.py`); the connected link is only seen from the board's side
  (`STATS?` `rssi=`). The kernel's Get Connection Information (`btmgmt
  conn-info`: link RSSI, TX power) needs `CAP_NET_ADMIN`, and the bot user gets
  `Permission Denied`. If the advertising numbers don't explain enough: a
  root-owned helper that only reads conn-info for an adapter and address, with
  one sudoers line for it (`tester/bootstrap-host.sh` would install both), sampled with
  `STATS?`. The Bluepad32 lane needs no permission: the observer can read the
  link RSSI itself (BTstack `gap_read_rssi`) into its `stats?`.
- [ ] **The arm64 target's controller and kernels.** Notes from the Pi PoC
  (2026-11-30); the CI target (`tester/ci-arm64.sh`) already runs functional
  and `sinput` profiles only, with no `--bench` (serial over the network adds
  jitter, so its latency numbers wouldn't compare with mimir's), and its job
  summary names the BLE controller (`hil.hostsummary`). Still open:
  - Pick the controller on purpose. The Pi's onboard Broadcom (Cypress
    CYW43455, used today) gives more coverage: it supports the LL Connection
    Parameters Request and found the kept-bond reconnect bug. But a failure
    there could be the controller. A second UB500 is the same controller as
    mimir's, so any difference would be the architecture or the kernel.
    Since 2026-12-04 a Nordic "Zephyr USBD BT HCI" dongle (2fe3:000b) is
    plugged in and left enabled; it enumerates as hci0, so the tests stay on
    the onboard controller by its pinned address (`hil_bt_adapter`). A third
    controller to compare with, and the second adapter for the idle soak
    lanes ("Every board soaking at once" below).
  - [x] Why the Pi "dropped" input reports (first CI runs, 2026-12-01).
    Not the controller: the reports reached the HCI on time and then sat in
    bluetoothd while its main loop was blocked by `fsync` of unchanged GATT
    cache files on the microSD (#108, `docs/bluez-cache-fsync.md`). Fixed on
    the Pis by keeping BlueZ state off the card (first `cache/` on tmpfs, now
    all of `/var/lib/bluetooth` in RAM: `tester/bootstrap-pi-storage.sh`), with
    `rig.evdev_settle_scale = 2` (#106) as a fallback. Still open: a
    BlueZ release with the fix (applied to master as `ed06d3c33` on
    2026-12-09; #107 tracks it), and,
    with the cause known, a run of green arm64 pushes for its gate.
  - [x] linux-hid-sinput's weekly "New kernel .debs" workflow builds the
    Raspberry Pi kernels (`rpi-v8`) as well as Ubuntu's (checked
    2026-12-05: scheduled runs green).
- [~] **Windows desktop hosts: the suite and the soak on Windows, as on the
  Mac.** One desktop/, not a Windows copy: what differs by OS is in
  `desktop/hostos/` (2026-12-26: macOS moved in, Windows has the idle time,
  staying awake and the run lock; CI's `desktop-collect` imports and collects
  on Windows). Left, with a Windows host (OpenSSH Server for runs, RustDesk
  for the screen): the suite by hand after pairing in Settings
  (`-m serial_only`, then `sdl` / `hid` / `gatt` / `latency`; whether SDL and
  hidapi see input from an SSH session); the board's hidapi path by its
  address (`hostos.windows.hid_paths`) so the soak runs; pairing and removal
  from code (WinRT `DeviceInformation.Pairing`, no dialog to press); results
  shipped without rsync (none on Windows: tar over ssh, below); a Task Scheduler start in the
  signed-in session in place of launchd, and the run lock kept while pytest
  runs (`hostos.lock_child_kwargs` is `{}` on Windows: a killed parent frees
  it with its child still on the board); then `-m unity`, where the hats'
  mirroring (ESP32-BLE-Gamepad#364) shows.
- [ ] **Android as a host (manual-pair lane, like desktop).** Android is a
  big gamepad platform with its own Bluetooth stack, and nothing tests it
  today. It has the same problem as desktop: the first pairing needs a
  human. Stock Android has no command-line "pair", just as macOS
  `blueutil` can't do a first BLE pair (`desktop/pair-assist.py`). So
  share the approach: pair once by hand, then automate everything after
  it. Plan:
  - **Phone:** a spare Android 12+ phone or tablet on USB to mimir, with
    USB debugging authorised for the bot user's adb key (one tap on the
    phone the first time) and kept awake with `svc power stayon usb`.
    Android supports BLE HID gamepads natively, so no app is needed for
    input.
  - **Input checks, no root:** `adb shell getevent -lt` streams input
    events (the Android counterpart of the evdev tests: send a button or
    axis on the HIL console, expect the event). `dumpsys input` shows how
    Android classified and mapped the device (keycodes, axes, the
    GAS/BRAKE trigger mapping). `dumpsys bluetooth_manager` shows bond and
    connection state.
  - **Pairing, three steps up:** (1) PoC: pair by hand once, automate
    input checks, disconnect and kept-bond reconnect; (2) drive the
    Settings pairing screens with `uiautomator dump` + `input tap`
    (fragile across Android versions and skins); (3) a small test APK,
    installed by adb, that pairs with `createBond()`. Only (3) can be
    CI-grade, and only half of it is easy:
    - *Pairing* is public API. On Android 12+ it needs only the runtime
      `BLUETOOTH_CONNECT` permission, which `pm grant` can give an
      adb-installed APK. The system may still show a pairing-consent
      dialog for a Just Works pair, so expect one `uiautomator` tap.
    - *Unpairing* is not public. `BluetoothDevice.removeBond()` is hidden
      and needs `BLUETOOTH_PRIVILEGED`, a signature/privileged permission
      that `pm grant` can't give. The public
      `CompanionDeviceManager.removeBond()` needs API 36 and an
      associated device. So unbonding means one of: a phone on Android 16+
      with the board associated through the companion-device flow; a
      rooted, `userdebug` or system-signed build; or tapping Settings
      "Forget" through `uiautomator`. Try these on a real device before
      counting (3) as the CI plan.
  - **Rig:** a phone lane like the Bluepad32 one, under the rig lock.
  - **Why now:** many phone controllers support the LL Connection
    Parameters Request procedure, like the Pi's Broadcom that hit the
    kept-bond reconnect bug (fixed in the library by asking for connection
    parameters after encryption, LeeNX/ESP32-BLE-Gamepad#4; upstream
    issue lemmingDev/ESP32-BLE-Gamepad#362). A phone would show whether
    Android hits it too, and the library documents SInput/XInput as
    unsupported on Android, which only a real device can check.
  - If desktop's manual-pair flow gets reworked first (`docs/desktop/pairing.md`), shape
    it so the Android lane can reuse it: "pair by hand once, then a
    bonded-only test run" is the same flow on both.
- [ ] **NuS / OTA testing from the old `bluepad32-observer` branch.** The
  branch (gitea only, 7 commits, kept on purpose) predates the
  `firmware/observer` rewrite and has hardware-verified work that never landed:
  a NuS second host mirroring the HIL output and commands, OTA over NuS
  (authenticated / unauthenticated, arming via GPIO0 / gamepad chord / serial,
  rollback, factory reset, factory + ota_0 + ota_1 partitions), a NuS access
  gate, and runners `ota_client.py`, `ota_test.py`, `gate_test.py`,
  `chord_test.py` plus `PARTITIONS.md` and BLE-vs-serial OTA timings. Worth
  mining for the **Nordic UART Service** gap and for an OTA-over-BLE
  test next to the multi-slot flashing. Port the ideas onto
  `firmware/observer` / `hil_runner`, don't merge the branch (its layout is
  obsolete). A second reason since 2026-11-17: the esp32dev's CP2102 loses
  the odd reply line (and adds a packet of `0xFF` junk) only while the radio
  is busy, and a NuS copy of the command channel would tell "the serial path
  lost the line" from "the board never replied" with one command. Keep it a
  complement to serial, not a replacement, and opt-in (a build flag, off in
  the CI profiles): it shares the radio and the connection with the HID
  reports the bench measures, adds a GATT service the descriptor and
  device-info tests would see, and can't help before pairing, for flashing,
  or when BLE itself is the fault.
- [ ] **Hardware qualification runner (side project).** Telling the bad
  CP2102 DevKit apart took ad-hoc scripts on 2026-11-18: a serial-only
  flood, `BURST` with no BLE connection, `BURST` while connected (with the
  other boards held in reset so only one advertises), and a raw read of
  what arrives when a reply goes missing. Package that as one command
  (`tester/qualify.sh <port>`): flash the test firmware, run the three
  stages, and print one line per stage in the format of
  [`docs/hardware-tested.md`](hardware-tested.md), so anyone can test a
  board, bridge, cable or hub port and paste the result into a report.
  Gotchas found the hard way: a background job in a non-interactive shell
  ignores SIGINT; releasing DTR/RTS with DTR still asserted boots the ESP32
  into download mode; boards sharing a name confuse the pairing cache in
  `~/.cache/esp32-hil/state.json`. Could grow into a standing "plug it in
  and get a verdict" service on the rig, but that's a bigger design.
- [ ] **Re-check desktop testing against the current Linux CI/CD flow.**
  `desktop/` (macOS / Windows) was last worked on 2026-10-07 (v0.4.0; on
  2026-12-03 board identity only added clearing a stored accept list to
  `conftest.py` and `pair-assist.py`); the rig
  side has moved on since: `sinput` profile + observer matrix, multi-slot
  flashing, power-state (0x2A1A) required by default, `CONFIG?` libsha
  mismatch check, retry/backoff, rig health. Walk the desktop docs (`docs/desktop/`) end to
  end on real hardware and sync it up: does `builder/build.sh --profiles local`
  still produce what the desktop suite expects; do the shared
  `hil.serialdev` / `hil.hidraw` helpers still match the firmware's serial
  protocol; and which `host/tests/` the desktop subset now lacks
  (`test_battery`, `test_descriptor`, `test_device_info`,
  `test_output_report`, `test_special_buttons`, `test_sdl_report`; some
  overlap `desktop/gatt.py` / `test_hid_reports.py`). Then decide whether
  desktop gets a lint/smoke job in CI or stays a manual, documented path.
  **Goal: one codebase, not two.** Linux CI and desktop should share the same
  firmware build (`builder/build.sh`, `firmware/`), the same `host/hil/`
  helpers and, where the transport allows, the same test files — only a thin
  platform adapter (hidraw/evdev vs `hidapi`/`bleak`) should differ. Prefer
  moving a desktop test into `host/tests/` behind a transport fixture over
  keeping a parallel copy, and fold the desktop-only `local` profile into a
  shared one if its only reason to exist is history.
- [ ] **Unity lane on the desktop tester (`-m unity`).** Parked until there is
  a (free) Unity developer licence. What a Unity game
  makes of the descriptor, for
  [ESP32-BLE-Gamepad#364](https://github.com/lemmingDev/ESP32-BLE-Gamepad/pull/364)
  (8-bit hats crash Input System < 1.20; hats in one collection mirror on
  Windows). The probe is its own repo, `leenx-foss/unity-inputsystem-probe`
  (a Unity player writing JSON lines, built in GameCI containers on cylon);
  `desktop/tests/test_unity.py` drives each hat and checks Unity's view.
  Left: a Unity licence for the container builds, a first run on the C3,
  then a flag-off / flag-on pair of firmware images in two OTA slots once
  the library has the gate, and release builds of the probe in CI.

## Rig hardware

Physical additions from the 2026-09-11 rig-crash investigation (the USB bus
wedge on the Pi 3B+). The firmware half (the activity / connection LEDs,
`TEMP?`) is already in; these need parts and a soldering iron.

- [ ] **Ambient box temperature / humidity sensor** (e.g. a BME280 / SHT31 on
  I2C to a Pi tester, or a USB one on a PC): cheap, and drops straight into
  `tester/rig-lock.sh`'s `health-timeline-*.csv` sampler as one more column.
- [ ] **Clean power-off button** (Pi tester): `dtoverlay=gpio-shutdown` in the
  Pi's `config.txt` + a momentary switch on GPIO3/GND. No code: it's built
  into Raspberry Pi OS and does a proper clean shutdown.
- [ ] **Wire the per-MCU status LEDs.** Firmware support is in for both
  activity (`LED ON|OFF` + the automatic pulse-on-command) and connection
  (steady on while BLE-connected), see `docs/serial-protocol.md`. Still needs
  an LED + resistor per board per LED: parts list, resistor sizing, a
  pluggable move-between-boards approach and per-board GPIO conflicts to avoid
  are in `docs/rig-hardware.md`. Once wired, set
  `[board.<name>].led_pin` / `.conn_led_pin` in `hil_config.local.toml`, or
  export `$HIL_LED_PIN_<BOARD>` / `$HIL_CONN_LED_PIN_<BOARD>` before building
  (wins, no config edit; handy from a CI runner). Both `builder/build.sh` (the
  bundle path CI and the tester use) and `conftest.py`'s direct-from-source
  build pick it up.
- [ ] **Hard reset / power-cycle button** (Pi tester): the Pi has no native
  reset line, so this means a relay or smart plug cutting 5 V. Pair it with
  `gpio-shutdown` (press = clean shutdown first) rather than a raw kill
  switch: cutting power to a live system is the same risk as the crash that
  prompted this list.

## Idle soak: long-run testing on an idle rig

The rig sits idle most of the day. An **idle soak** uses that time for what CI
runs can't catch because they last minutes: memory leaks, slow heap
fragmentation, counters that wrap, reconnect paths that fail on the thousandth
try, and thermal drift. CI must still win: an idle soak gives the rig up within
a few minutes of a CI run asking for it.

- [~] **Reporting.** A `host/hil/summarize.py`-style pass per session: duration, cycles,
  end reason, heap trend (least-squares slope of `heap` and `heap_min` in
  bytes per hour, ignoring the first ~30 min of warm-up), largest-free-block
  trend (fragmentation), latency drift and reconnect failures. Flag
  "free heap falling N B/h" and "heap_min still falling after 6 h". Keep a
  per-board history so a library bump that starts leaking shows up as a
  step change between sessions, like the bench trend history.
  *Partly built:* `summary.md` per session (#113), and `soak.py report`
  over every session under a root: totals (soak time, cycles, input events
  sent and dropped, from a new `events` column), a row per session and a
  line per board, its heap compared only since the board's last restart.
  `--since <last release's date>` gives what a release had behind it.
  `idle-soak.sh` refreshes `<root>/report.md` after each session;
  `SOAK_ROOT` keeps sessions past a reboot. Ended sessions are filed into
  per-day records (`<root>/YYYY/MM/YYYY-MM-DD.csv/.jsonl/.md`), three files
  a day instead of a directory per session, and `report` reads each
  session's facts from the JSONL rather than every CSV. The soak totals since
  the previous release open the release notes: `release.yml` reads them
  from the rig over Tailscale + ssh. Not yet: the slope flags, warm-up skip,
  latency drift and the bench-style history.
- [ ] **Rig wear and health.** Near-continuous serial and BLE traffic for
  20+ hours a day loads a USB bus that has already flaked (CP2102 reply loss,
  hub port `-121`). The rig-lock health sampler already runs for as long as
  the lock is held. Have the soak stop itself (and say so in `rig-status.sh`)
  on USB disconnects, `-121` errors, adapter wedges or a temperature ceiling,
  rather than burning a week on a hardware fault.
- [~] **Scheduling and rotation.** A systemd timer on the rig (every ~10 min)
  starts or resumes a soak when the rig is idle, nothing is pending and the
  cooldown has passed. Rotate one board per day (by day of year, mod the
  enabled boards) so each board gets long runs in turn. Open: pin a board for
  a targeted investigation, or soak the Bluepad32 observer lanes too. The
  remote-host tooling (`tester/rfc2217_serve.py`, v0.10.0) lets the arm64 Pi
  drive the soak over RFC2217 and leave mimir's adapter alone. It must still
  take the same lock (the server's default `--lock server` does), since the
  boards are the shared resource.
  *Partly built:* `hil-idle-soak.timer` (`tester/bootstrap-soak-timer.sh`)
  runs `tester/soak-scheduler.sh` every 5 min. Cooldown: 5 min after the
  rig's last CI or local run (`SOAK_COOLDOWN_MIN`); none after a soak that
  ended by itself. Rotation is per session, not per day, over the boards
  with a bundle of `SOAK_PROFILE` (maxfeat) in `~/hil-bundles`; each session
  puts that bundle on the board first, leaving a board that already runs it
  alone (`flash.py --keep-running`). Arm64 lanes: `SOAK_HOSTS="local
  hil-arm64"` takes turns on each board between mimir's adapter and the Pi
  3B+ (`tester/remote-soak.sh`: the board stays on the rig and is served over
  RFC2217, as CI's arm64 target does; the session runs on the Pi with
  `idle-soak.sh --no-file` and is filed into mimir's root, so `soak.py
  report` shows both hosts side by side). No observer lanes yet. Running on mimir since 2026-12-05: its first
  session (esp32c3) gave the rig to CI run 47502094854 within about 7 s of
  the request, ended `preempted`. Sessions default to 60 min
  (`SOAK_RUN_MIN`). Next: a longer cooldown (`SOAK_COOLDOWN_MIN=15`).
- [ ] **No grab-back race.** `flock` doesn't queue waiters fairly, so a soak
  that releases the lock could take it straight back. CI writes a "pending"
  marker before it waits. CI owns both the marker and the yield request: each
  carries the run id and a timestamp, and CI removes both once it holds the
  lock, and from an exit trap if the job fails or is cancelled first. The
  soak won't start or resume while either exists, or until the rig has been
  idle for a cooldown (15–30 min, configurable). Either file older than the CI
  wait timeout (`flock -w 2700`) is stale: the soak ignores and removes it, so
  a job killed too hard for its trap to run (runner lost, `SIGKILL`) can't
  stop idle soaks for good.
  *Partly built:* the pending marker and yield request, one of each per
  waiter (`pending.<id>`, `yield-request.<id>`, so waiters can't remove each
  other's), removal of one's own, and stale files (a local `--wait` longer
  than 45 min keeps its markers live that long). The cooldown before a soak
  resumes belongs to the scheduler (not built).
- [ ] **Preemptible lock holder.** Today `rig.lock` (`tester/rig-lock.sh`, and
  the raw `flock -w 2700` in `.github/actions/rig-session/action.yml`) has one kind of
  holder. Add a second: `host/hil/riglock.py write busy` gains
  `mode=idle-soak preemptible=1 yield_eta_s=N` (plus board, firmware, started), and
  `tester/rig-status.sh` shows them. Every writer of the busy status needs
  this, not only `riglock.py`'s callers: `tester/rfc2217_serve.py` takes the
  lock and writes `busy` itself (`--lock server`, its default). So the server
  needs a way to pass the fields through (for example `--holder-mode
  idle-soak`), and a way to get a yield request to a remote runner (the
  runner checks for it over its ssh link, or the server drops its clients
  and releases the lock).
  *Mostly built:* `riglock.py` writes `mode`, `preemptible`, `yield_eta_s` and
  `board` from `HIL_RUN_*` (set by `tester/idle-soak.sh`) and `rig-status.sh`
  shows them. The idle soak from a remote host (`tester/remote-soak.sh`) holds
  the lock itself (`--lock none` on the server), as a preemptible holder, and
  passes a yield request on over ssh. Not built: the `rfc2217_serve.py`
  pass-through, for a remote runner that leaves `--lock server` on.
- [ ] **Every board soaking at once, on three host adapters (roadmap,
  maybe wishful).** The runner soaks one board from one host adapter, so an
  idle day gives one board-day while the other two of mimir's three boards
  sit idle. Instead: all three soak at the same time, each paired with a
  different host adapter: mimir's UB500, and the Pi 3B+'s two adapters (its
  onboard Broadcom and the Nordic "Zephyr USBD BT HCI" dongle, 2fe3:000b,
  plugged in since 2026-12-04), driving mimir's boards over RFC2217. That's
  three times the board-hours a day and three controllers under the same
  load (Realtek on x86_64 + BlueZ 5.85; Broadcom and Nordic on arm64 + the
  Pi's BlueZ), so a slow leak or a reconnect failure on only one
  of them points at the host or controller, not the firmware. Rotation
  then moves the board ↔ adapter pairing each day, not the board. (The Pi
  4's own board is for fast feature development, not for soaking.) What it
  needs:
  - One lock, one yield. The three boards are one rig under `rig.lock`, and
    CI wants all of them, so one soak session holds the lock and runs three
    lanes (like the test matrix runs its cells), and a yield request stops
    all three. The Pi's two lanes need the remote yield path from the
    preemptible lock holder.
  - Two adapters on one Pi: each lane pinned to its adapter
    (`HIL_BT_ADAPTER` per lane, by BD address), and checks that pairing,
    bond clearing and the BlueZ reset on yield touch only that adapter.
  - Board identity (`NAME` + `ALLOW`, v0.12.0) set per lane, each board
    accepting only its lane's adapter, so no host takes another lane's board
    (how the Pi 4 took mimir's esp32dev on 2026-12-03).
  - All three share the 2.4 GHz air, so latency and reconnect numbers from a
    concurrent session aren't comparable with a solo one. Record the lane
    count and the board ↔ adapter pairing in each session, and let reporting
    split by it.
  - Per-board history keyed on board + host adapter.
  - The Pi 3B+ is also the CI arm64 target: a CI arm64 job yields its lanes
    like any other CI run.
- [ ] **Soak lanes side by side (follow-up to the arm64 lanes).** Today the
  rig lock covers every board, so mimir and the Pi take turns: one lane at a
  time. Running mimir on one board while the Pi soaks another needs a lock
  per board, with CI (and anything that flashes or re-pairs every board)
  taking all of them, and the yield/pending markers per board too. Worth it
  once the turn-taking has shown the Pi lanes are worth more hours.

## Done

- [x] **SInput protocol** (`setEnableSInput`). The `sinput` profile, checked
  by `tester/sinput_hil.py` through hid-generic (raw reports) and the
  LeeNX/linux-hid-sinput driver (evdev, IMU, touchpad, power_supply, force
  feedback), by `tester/sdl3_compare.py` (SDL3 HIDAPI vs evdev, report-only)
  and by the Bluepad32 observer lane (`tester/bp32_hil.py`), all from
  `tester/test-matrix.sh`. There's no `firmware/golden/sinput.hiddesc`.
  What SDL sees of the *default* (non-SInput) descriptor:
  `host/hil/sdlreport.py` and `docs/desktop/findings-macos.md` "What
  macOS/SDL does differently from the Linux rig" (Linux/SDL sees 22 of 64 buttons and 2 of
  8 axes, the hid-generic mapping ceiling; no force feedback, which
  `test_sdl_rumble_unsupported` checks stays absent).
- [x] **Motion controls** (IMU), **rumble** and **player LED**, in SInput
  mode: `MOTION`, `RUMBLE?`, `PLED?` (and `TOUCH`, `RGB?`) in `hil_runner`,
  checked by `sinput_hil.py` (raw + driver: IMU axes, FF rumble → board,
  player LED), `sdl3_compare.py` (SDL's rumble / RGB / player LED arrive at
  the board) and `bp32_hil.py`. The default HID descriptor has none of them.
- [x] **Unattended macOS runs of the desktop suite.** The Mac runs
  `desktop/` (including `-m unity`) by itself while idle: a LaunchAgent,
  `caffeinate`, blueutil reconnects, results saved for the rig. First
  pairing is the one human step: bleak's connect raises macOS's
  "Connection Request" dialog, and an AppleScript presses Connect
  through the Accessibility API, for our board names only (worked
  2026-12-15; reconnects after reboot, slot switch and Bluetooth off/on
  needed nothing). Findings and the host checklist: `docs/desktop/findings-macos.md`
  and `docs/desktop/setup-macos.md`; the clicker is `pair-assist.py --auto` (#128). SDL on macOS 27
  sees the board with `SDL_JOYSTICK_MFI=0` and pygame-ce (GameController
  claims it, then never surfaces it; `docs/macos-sdl.md`).
  `desktop/unattended.py` + `unattended/install-agent.sh` ran under launchd
  on 2026-12-15 (29 passed, 20 skipped before the SDL fix; one Bluetooth
  prompt for Python), and with the screen locked (4 runs, 41 passed / 8
  skipped each). Runs now record `observations.json` and ship to
  `$HIL_RESULTS_COPY_TO` (`docs/desktop/unattended.md` "What a run records"). The
  macOS soak and the report across hosts, both once left over, are done too
  (below, and `host/hil/desktopruns.py`).
- [x] **The release notes call every desktop host a Mac.** Done: `release.yml`
  says "desktop hosts", and each host's OS comes from its own line in the
  report. That line was empty for `binky-windows` because `desktopruns.py`
  didn't split a Windows path, so it never found the run's
  `observations.json`. v0.18.0's notes were corrected by hand.
- [x] **A macOS soak session, in line with the rig's and the Pi's.** Done:
  one session for every host (`host/hil/soakcycle.py`), driven through a
  link of each host's own: BlueZ (`host/soak/test_idle_soak.py`) and macOS
  (`desktop/soak/test_desktop_soak.py`, hidapi and bleak). `desktop/unattended.py`
  runs one on an idle Mac between the suite runs, and the tester files the
  shipped sessions into its soak records (`soak.py import`, from
  `tester/soak-scheduler.sh`), so the report and the release notes count the
  Mac as a host. Two gaps, below.
- [x] **A kept-bond reconnect in the macOS soak.** macOS can't drop a BLE HID
  link short of Forget, so `test_desktop_soak.py` drops it from the board's side
  with the accept list (`ALLOW` that leaves the Mac out, then the board's own
  list back); macOS reconnects a bonded board by itself, about 2 s to the HID
  device. A dedicated `hil_runner` command (`ble_gap_terminate`) would still
  give every host the same board-side drop.
- [x] **Soak `sinput` on macOS.** Done: the missing HID device was on the
  host's side (pairing, #193), and the soak reads the SInput reports through
  hidapi like any other board's (#195). The esp32dev soaks on `sinput` every
  night; 5 full sessions with no dropped input on 2026-12-27/28.
- [x] **Name a board from the serial console, and limit which hosts it accepts,
  both kept in NVS.** Done: `hil_runner` `NAME`, `ALLOW`, `BAN`/`UNBAN`,
  `IDENT?`, `SETTINGS?`, `FACTORYRESET`; the harness sets them at setup
  (`hil/identity.py`, `[board.<b>] ble_name`, `rig.ble_allow`). Two boards of one kind
  sharing "HILpad esp32dev" let the Pi 4 pair mimir's board mid-CI on
  2026-12-03; see `docs/serial-protocol.md` and the CHANGELOG.
- [x] **Setting up a second BLE host without hand steps.** Done
  (2026-12-05): `tester/bootstrap-host.sh` (`--bt-adapter`,
  `--disable-usb-bt`, the `bluetooth` / `systemd-journal` groups, a readable
  kernel log), `tester/bootstrap-pi-storage.sh` and
  `tester/bootstrap-remote-ssh.sh` (the tunnel and CI hop keys and their
  restricted `authorized_keys` lines), described in `docs/rig-setup.md`. By
  hand still: staging the next kernel's `hid-sinput` `.deb` before it boots,
  and the per-run RFC2217 server and tunnel (the CI job starts them).
- [x] **CI asks the rig to yield instead of only waiting.** In `hil.yml`, before
  the `flock`: if `rig-status.json` says the holder is a preemptible idle soak,
  write a yield request (`~/.cache/esp32-hil/yield-request`, with the run id)
  and log a notice like `Rig held by idle soak (esp32s3, 14h in); yield
  requested, expect free in ~4 min`. Then wait on the same `flock` as now. A
  CI or local holder is never asked to yield, so those runs queue exactly as
  they do today. Local `tester/test.sh` / `test-all.sh` runs do the same.
  *Built:* `.github/actions/rig-session/action.yml` and `tester/rig-lock.sh`
  (waiting runs only; `--no-wait` never asks).
- [x] **Idle-soak runner (`tester/idle-soak.sh --board <board>`).** Short cycles (1–5 min) so
  yielding is fast: input bursts across buttons / axes / hats, a
  disconnect / reconnect, battery and Output / Feature report traffic. After
  each cycle, sample `STATS?` (`up`, `heap`, `heap_min`, `heap_big`, `reset`,
  CPU / BT load, temperature) and the host side (report latency p50 / p99,
  missed reports, reconnect count and time, BlueZ `bluetoothd` RSS) and
  append one row to `results/idle-soak-<board>-<start>.csv`, reusing
  `host/hil/mcustats.py`'s parser. Check for a yield request between cycles.
  If there is one, disconnect cleanly, clear host BlueZ state the way the
  matrix bond / observer reset does (the next CI run must not inherit the
  soak's bond or connection), write `ended=preempted run=<id>`, and release
  the lock.
  *Built (unreleased), first run on the Pi 4's own board:* `tester/idle-soak.sh`,
  `host/soak/test_idle_soak.py`, `host/hil/soak.py`. Runs of 15 min made of
  ~60 s cycles; one row per cycle in `<session>/soak.csv` (under
  `/tmp/esp32-hil-soak`; `--ram-cache` also moves the harness cache there.
  That cuts SD-card writes, but doesn't end them: the MCU logs in the
  checkout's `results/` and BlueZ's bond files are still on disk; see
  `docs/rig-setup.md` "Raspberry Pi hosts: keep the writes off the microSD
  card" for the host side),
  `summary.md` per run. The kept-bond reconnect runs every 5th cycle
  (`--reconnect-every`): each one makes BlueZ rewrite the bond's files,
  unchanged (in RAM on the Pis since 2026-12-04, see `docs/rig-setup.md`).
  Still to do: on a yield, the matrix-style BlueZ
  reset (today the soak disconnects and keeps the bond), and `--copy-to`
  needs a restricted key on the copy target (rsync only, like
  `tester/bootstrap-remote-ssh.sh` does for the tunnel).
- [x] **Same firmware image for the whole session.** A leak test only means
  something if the device keeps running without a reflash or reset. Use the
  ordinary CI firmware (the most honest leak test), not a heap-tracing build.
  CI reflashes when it runs, so a preempted session ends there and the next
  one starts fresh. A soak reports length so short sessions aren't read as
  clean results. An unexpected `reset=` value (panic, watchdog, brownout)
  mid-session is itself a finding: stop and keep the evidence (serial log,
  `STATS?` history, kernel log).
  *Built:* nothing is flashed; the board's uptime going backwards stops the
  session as a failure, with `reset=` in the CSV (or, for a restart found
  by the check after the last cycle, in `session.json`'s `final_check`). The serial and kernel logs
  aren't kept yet.
