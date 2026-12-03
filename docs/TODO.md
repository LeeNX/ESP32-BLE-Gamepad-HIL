# Possible future work

Nothing here is planned. It's a parking lot for ideas that only earn their keep
if someone actually wants the data they'd produce — pick one up when that
happens, not before. The rig's job is to answer questions people are asking; a
test nobody reads is just flash wear.

## Feature coverage gaps

The suite covers the gamepad core well (buttons, hats, axes, special buttons,
HID descriptor, Device Info / PnP, battery, Feature / Output reports, latency).
These ESP32-BLE-Gamepad features have **no firmware command and no test**:

- [ ] **Simulation controls** — rudder / throttle / accelerator / brake /
  steering. `setWhichSimulationControls(false, …)` is hardcoded off in
  `hil_profile.h`. Real HID report-descriptor content (flight / racing rigs).
  Cost: a `SIMCTRL` serial command, a profile that enables them, a `test_*.py`,
  a golden.
- [ ] **Motion controls** — accelerometer / gyroscope. Same shape as above
  (`MOTION` command, profile, test, golden).
- [ ] **Rumble** (`setEnableRumble`) — host → device, adjacent to the Output
  Report path already covered.
- [ ] **Player LED** (`isPlayerLedReceived`) — host → device, like Feature /
  Output reports.
- [ ] **Nordic UART Service** (`sendDataOverNUS`, NUS receive callback) — the
  HIL firmware uses a *wired* serial channel, so this needs a BLE-side test.
  Prior art on the `bluepad32-observer` branch (see below).
- [ ] **SInput protocol** (`setEnableSInput`) — an alternate input report
  format; scope depends on whether it's a shipped feature. Prep work done:
  `host/hil/sdlreport.py` (Linux rig) + `desktop/sdlgamepad.py`'s `rumble()`
  (macOS/Windows) quantify what today's default HID descriptor actually looks
  like through SDL, the layer most real apps/games use — see
  `desktop/README.md` "What macOS/SDL does differently from the Linux rig".
  Headline gaps SInput would need to address: Linux/SDL only sees 22 of 64
  buttons and 2 of 8 axes (evdev's hid-generic mapping ceiling, not an SDL
  limit — macOS/SDL sees all of them), and no force-feedback on either
  platform (no FF usage in the descriptor).
- [ ] **TX power level** (`setTXPowerLevel`) — checkable from the advertising
  data during a scan.
- [ ] **Kept-bond reconnect.** No test drops a bonded link and checks that
  the host reconnects with the stored keys. That's the case that broke on a
  Raspberry Pi (the library's connection-parameter request collided with the
  host starting encryption, ESP32-BLE-Gamepad #362), and CI stayed green on
  every host. `tester/remote-host-check.sh` does it from outside pytest. Move
  it into `host/tests/` (disconnect, reconnect with the bond, check the link
  is encrypted and input still arrives) so every host checks it on every run.
- [ ] **Connection interval actually granted.** `test_conn_interval_recorded`
  (`host/tests/test_latency.py`) accepts 5-100 ms, and its comment says the
  library doesn't request an interval, which isn't true: it asks for
  7.5-8.75 ms (after encryption since LeeNX/ESP32-BLE-Gamepad#4). If the
  request stopped working, only the weekly bench numbers would drift. Assert
  the requested range on the default builds, or read `PEERINFO?` on every
  run (trustworthy from NimBLE-Arduino 2.6.0).

## Reporting / infrastructure

- [ ] **The arm64 remote host in the ansible role.** The CI target exists
  (`hil.yml` arm64 job, `tester/ci-arm64.sh`), but the Pi and its access were
  set up by hand. The role needs: the bot user and its keys, everything
  `tester/bootstrap-host.sh` does, `rfkill unblock bluetooth` in sudoers to
  match mimir, `tester/bootstrap-sinput.sh` plus staging the next kernel's
  `hid-sinput` module **before** the role reboots, `HIL_BT_ADAPTER`, the
  `systemd-journal` group, the forward-only tunnel key in mimir's
  `authorized_keys` (manual path, added by hand 2026-11-30), and for CI (added
  by hand 2026-12-01): mimir bot's `~/.ssh/id_hil-arm64` + its `Host hil-arm64`
  entry in `~/.ssh/config` + the Pi's host key in its `known_hosts`, and on the
  Pi the matching `authorized_keys` line
  (`from="192.168.101.32,192.168.101.33",restrict,port-forwarding,permitlisten="4001",permitlisten="4002",permitlisten="4003"`).
- [ ] **Live link RSSI on the host side.** The host's view of a board is only
  its advertising RSSI, before a connect and after a disconnect
  (`hil/rssilog.py`); the connected link is only seen from the board's side
  (`STATS?` `rssi=`). The kernel's Get Connection Information (`btmgmt
  conn-info`: link RSSI, TX power) needs `CAP_NET_ADMIN`, and the bot user gets
  `Permission Denied`. If the advertising numbers don't explain enough: a
  root-owned helper that only reads conn-info for an adapter and address, with
  one sudoers line for it, from the ansible `hil` role, sampled with
  `STATS?`. The Bluepad32 lane needs no permission: the observer can read the
  link RSSI itself (BTstack `gap_read_rssi`) into its `stats?`.
- [ ] **Name a board from the serial console, and limit which hosts it accepts,
  both kept in NVS.** Every build
  advertises `<rig.device_name> <board>`, so two boards of one kind share a
  name: on 2026-12-03 a spare esp32dev on the Pi 4's USB and mimir's esp32dev
  were both "HILpad esp32dev", the Pi paired mimir's (in range, still bonded),
  drove the local one over serial and failed 20 tests -- and took mimir's board
  in the middle of a CI arm64 job. Plan: `hil_runner` `NAME <text>` stores the
  name in NVS and restarts (the BLE name is set when advertising starts),
  `NAME -` clears it, a stored name overrides the built-in one at boot, `NAME?`
  (exists) reports it. Harness: `[board.<b>] name = "..."` in
  `hil_config.local.toml` (the ansible `hil` role per host); conftest compares
  `NAME?` at setup and sends `NAME` when it differs, which also covers flashes
  that wipe NVS. No configured name may be another one plus a
  separator: `name_matches` (host/hil/names.py) is a substring match that
  only requires no word character right after it, so "HILpad esp32dev" doesn't
  match "HILpad esp32dev2" but does match "HILpad esp32dev pi4" (on purpose:
  it has to match the kernel's "HILpad esp32dev Consumer Control" node). A serial
  protocol addition: minor bump. Until then: pin the board's address in
  `~/.cache/esp32-hil/state.json` -- which isn't enough on its own: the same
  evening the harness's pairing-failure fallback (adapter restart + re-pair by
  name) paired mimir's esp32dev from the Pi 4 twice more, once during an arm64
  job, and a BlueZ `block` on the Pi didn't survive the fallback's bond clean-up.
  The other half, on the board: a host filter accept list. A host's name isn't
  visible at connect time (only its address; GAP Device Name is readable only
  once connected), so filter by address: `hil_runner` `ALLOW <addr>` (NVS,
  `ALLOW -` clears) puts the host in NimBLE's accept list
  (`NimBLEDevice::whiteListAdd()`) and advertises with a connect filter policy,
  so only listed hosts can connect. The harness sends `ALLOW` with the host
  under test's adapter address at setup (`bluetooth.adapter()`; for arm64, the
  rig sends the remote host's over RFC2217 before it pairs), so a board is
  open to one host per session. The rig's hosts use fixed public addresses and
  BlueZ doesn't connect with private ones by default. Name and accept list
  together: a host can't pick the wrong board, and a board can't accept the
  wrong host. The Bluepad32 observer already does the reverse with `allow`.
- [ ] **Gate on arm64.** Once the arm64 target has a run of green pushes, set
  the repo variable `HIL_ARM64_GATE=true` so a red arm64 job fails the workflow.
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
  - Find out why the Pi drops input reports. In the first CI runs
    (2026-12-01) reconnect was 3/3 on every board, but the Pi lost two
    reports in a row: an esp32dev button 8 release + button 9 press
    (8bbe98a), then an esp32c3 button 6 release + button 7 press and one
    esp32s3 `ry` move (5c69489). mimir passed the same tests each time, so
    the Pi's onboard controller is the first suspect. It is not Wi-Fi
    coexistence: on 2026-12-02, five manual `tester/ci-arm64.sh` maxfeat
    sessions failed `test_every_button_reports_cleanly` once in three with
    Wi-Fi blocked (esp32c3) and once in two with it on (esp32dev).
    Reconnect was 3/3 every time. Next: the same sessions with a UB500 on
    the Pi, which separates the controller from the arm64 kernel and BlueZ.
    Settle this before turning on the arm64 gate.
  - linux-hid-sinput ships modules for the Raspberry Pi kernels
    (`rpt-rpi-v8`). Check that its weekly new-kernel workflow picks up new
    Pi kernels as well as Ubuntu's, or the target goes red after every Pi
    kernel bump.
- [ ] **Feature-tag markers + a generated coverage gate.** `@pytest.mark.feature("hats")`
  on each test; a script diffs the tag set against a canonical feature list and
  warns (or fails) on anything untested. Self-maintaining version of the list
  above.
- [ ] **Bench trend history.** `--bench` numbers are only ever compared to the
  checked-in `docs/bench/` snapshot. A small time series (per board / profile,
  p50 / p99 / clean-rate) would catch slow drift, not just step regressions.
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
- [ ] **NimBLE-Arduino after 2.5.2.** `firmware/platformio.ini` leaves
  `h2zero/NimBLE-Arduino` unpinned, so builds take the latest release (2.5.2,
  2026-10-25). In 2.5.2, `NimBLEServer::getPeerInfo(index)` returns
  `m_connectedPeers[count]` instead of the peer it found. So whenever the live
  link isn't in slot 0, hil_runner's `PEERINFO?` reports all zeros
  (`interval=0 … mtu=0`) although the link is up. Upstream `master` already
  has the fix (`getPeerInfoByHandle(peer)`). Until the next release, don't
  trust an all-zero `PEERINFO?`. `master` also carries `[Breaking]` callback
  changes (write-callback value parameter, `setCallbacks` renames), and an
  unpinned dependency picks up the next release, major version included, on
  the next CI build. So decide whether to pin `h2zero/NimBLE-Arduino@~2.5.2`
  until ESP32-BLE-Gamepad has been checked against the new API. Then move up
  deliberately and re-run the suite.
- [ ] **Re-check desktop testing against the current Linux CI/CD flow.**
  `desktop/` (macOS / Windows) was last touched 2026-10-07 (v0.4.0); the rig
  side has moved on since: `sinput` profile + observer matrix, multi-slot
  flashing, power-state (0x2A1A) required by default, `CONFIG?` libsha
  mismatch check, retry/backoff, rig health. Walk `desktop/README.md` end to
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
  - If desktop's manual-pair flow gets reworked first (item above), shape
    it so the Android lane can reuse it: "pair by hand once, then a
    bonded-only test run" is the same flow on both.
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
- [ ] **NuS / OTA testing from the old `bluepad32-observer` branch.** The
  branch (gitea only, 7 commits, kept on purpose) predates the
  `firmware/observer` rewrite and has hardware-verified work that never landed:
  a NuS second host mirroring the HIL output and commands, OTA over NuS
  (authenticated / unauthenticated, arming via GPIO0 / gamepad chord / serial,
  rollback, factory reset, factory + ota_0 + ota_1 partitions), a NuS access
  gate, and runners `ota_client.py`, `ota_test.py`, `gate_test.py`,
  `chord_test.py` plus `PARTITIONS.md` and BLE-vs-serial OTA timings. Worth
  mining for the **Nordic UART Service** gap above and for an OTA-over-BLE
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

## Idle soak: long-run testing on an idle rig

The rig sits idle most of the day. An **idle soak** uses that time for what CI
runs can't catch because they last minutes: memory leaks, slow heap
fragmentation, counters that wrap, reconnect paths that fail on the thousandth
try, and thermal drift. CI must still win: an idle soak gives the rig up within
a few minutes of a CI run asking for it.

- [ ] **Preemptible lock holder.** Today `rig.lock` (`tester/rig-lock.sh`, and
  the raw `flock -w 2700` in `.github/workflows/hil.yml`) has one kind of
  holder. Add a second: `host/hil/riglock.py write busy` gains
  `mode=idle-soak preemptible=1 yield_eta_s=N` (plus board, firmware, started), and
  `tester/rig-status.sh` shows them. Every writer of the busy status needs
  this, not only `riglock.py`'s callers: `tester/rfc2217_serve.py` takes the
  lock and writes `busy` itself (`--lock server`, its default). So the server
  needs a way to pass the fields through (for example `--holder-mode
  idle-soak`), and a way to get a yield request to a remote runner (the
  runner checks for it over its ssh link, or the server drops its clients
  and releases the lock). Until then, an idle soak driven from a remote host
  is **not** preemptible, and CI waits for it like any other holder.
- [ ] **CI asks the rig to yield instead of only waiting.** In `hil.yml`, before
  the `flock`: if `rig-status.json` says the holder is a preemptible idle soak,
  write a yield request (`~/.cache/esp32-hil/yield-request`, with the run id)
  and log a notice like `Rig held by idle soak (esp32s3, 14h in); yield
  requested, expect free in ~4 min`. Then wait on the same `flock` as now. A
  CI or local holder is never asked to yield, so those runs queue exactly as
  they do today. Local `tester/test.sh` / `test-all.sh` runs do the same.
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
- [ ] **Idle-soak runner (`tester/idle-soak.sh <board>`).** Short cycles (1–5 min) so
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
- [ ] **Same firmware image for the whole session.** A leak test only means
  something if the device keeps running without a reflash or reset. Use the
  ordinary CI firmware (the most honest leak test), not a heap-tracing build.
  CI reflashes when it runs, so a preempted session ends there and the next
  one starts fresh. A soak reports length so short sessions aren't read as
  clean results. An unexpected `reset=` value (panic, watchdog, brownout)
  mid-session is itself a finding: stop and keep the evidence (serial log,
  `STATS?` history, kernel log).
- [ ] **Scheduling and rotation.** A systemd timer on the rig (every ~10 min)
  starts or resumes a soak when the rig is idle, nothing is pending and the
  cooldown has passed. Rotate one board per day (by day of year, mod the
  enabled boards) so each board gets long runs in turn. Open: pin a board for
  a targeted investigation, or soak the Bluepad32 observer lanes too. The
  remote-host tooling (`tester/rfc2217_serve.py`, v0.10.0) lets the arm64 Pi
  drive the soak over RFC2217 and leave mimir's adapter alone. It must still
  take the same lock (the server's default `--lock server` does), since the
  boards are the shared resource.
- [ ] **Reporting.** A `host/hil/summarize.py`-style pass per session: duration, cycles,
  end reason, heap trend (least-squares slope of `heap` and `heap_min` in
  bytes per hour, ignoring the first ~30 min of warm-up), largest-free-block
  trend (fragmentation), latency drift and reconnect failures. Flag
  "free heap falling N B/h" and "heap_min still falling after 6 h". Keep a
  per-board history so a library bump that starts leaking shows up as a
  step change between sessions, like the bench trend history above.
- [ ] **Rig wear and health.** Near-continuous serial and BLE traffic for
  20+ hours a day loads a USB bus that has already flaked (CP2102 reply loss,
  hub port `-121`). The rig-lock health sampler already runs for as long as
  the lock is held. Have the soak stop itself (and say so in `rig-status.sh`)
  on USB disconnects, `-121` errors, adapter wedges or a temperature ceiling,
  rather than burning a week on a hardware fault.
