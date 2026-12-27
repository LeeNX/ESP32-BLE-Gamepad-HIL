# Changelog

All notable changes to this rig — the `hil_runner` serial protocol, the firmware
bundle format, and the test-suite semantics — are recorded here. The format is
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions are
[SemVer](https://semver.org/). The rig is versioned independently of the
[ESP32-BLE-Gamepad](https://github.com/LeeNX/ESP32-BLE-Gamepad) library it
tests — a rig release pins nothing about the library, it just says "this is how
the rig behaved on this date".

What a bump means:

- **major** — a breaking change to the serial protocol or the bundle/manifest
  format (an older tester can't run a newer bundle, or vice versa).
- **minor** — new profiles, new tests, new `test.sh` / `detect.py`
  behaviour, new config keys (backwards compatible).
- **patch** — fixes and doc changes that don't move any of the above.

## [Unreleased]

### Fixed

- **The desktop suite and soak wait for the BLE link after opening the serial port** (`desktop/conftest.py`,
  `desktop/soak/test_desktop_soak.py`). Opening the port resets the board, and the `sdlpad` and `hidgamepad` fixtures
  and the soak's start looked at the link once. On a Mac the bonded link is back within SerialDev's 2 s boot wait; on
  Windows it isn't, so through `unattended.py` (whose board check is a second open, a second reset) every `-m sdl`
  test skipped ("board not bonded/connected": 29 passed, not 41) and the soak ran no cycle. They now wait up to 25 s,
  as the GATT fixture already did.
- **`-m sdl` on Windows** (`desktop/requirements.txt`, `desktop/sdlgamepad.py`). Smart App Control blocks pygame-ce
  2.5.9's `color` and `constants` modules (no cloud reputation yet), so on Windows the requirements pin 2.5.8, the
  version the Macs run, which loads. And SDL on Windows names the board after its layout ("8 axis 64 button device
  with hat switch"), without its HID strings, so `sdlgamepad.find()` never matched it by name: where SDL's name
  lacks the firmware's manufacturer, it now takes a lone VID/PID match, and only when the board's address (`ADDR?`)
  shows it's that board: the OS has HID devices for the address, and hidapi lists just one gamepad with the VID/PID.
  So another board bonded to the PC isn't taken for one linked elsewhere. Two boards paired to one PC are still
  refused.
- **GATT after SDL on Windows** (`desktop/hostos/`, `desktop/gatt.py`, `desktop/tests/test_gatt.py`). Once SDL had
  started, every bleak call failed ("Thread is configured for Windows GUI but callbacks are not working"): SDL makes
  the main thread's COM apartment single-threaded, where bleak's WinRT callbacks never arrive. Bleak calls go through
  the new `hostos.run_ble()`, which on Windows runs them on a thread of their own.
- **The desktop suite runs where pygame won't load** (`desktop/sdlgamepad.py`, the four `-m sdl` test files,
  `desktop/conftest.py`). On a Windows PC with Smart App Control on, pygame-ce's DLLs are blocked, and the `-m sdl`
  files failed collection, so even `pytest -m serial_only` stopped with 4 errors (the first an ImportError, the rest a
  misleading "partially initialized module 'pygame'"). They now skip, each with the real reason, and the rest runs.
  `desktop/requirements.txt` needs pytest 8.2, where `importorskip(exc_type=)` came in.
- **A desktop soak checks for someone at the computer before its first start-up press**
  (`desktop/soak/test_desktop_soak.py`), not only before the second.
- **A soak on a host with no `/sys/block` says its disk writes weren't measured** (`host/hil/soak.py`): macOS and
  Windows sessions recorded 0 KiB a cycle and summed it as "0 KiB written". The CSV's `disk_write_kb` is now blank
  there, the summary goes by the cycles' readings (a total with unmeasured cycles says it's incomplete), and an
  older session with no devices and only zeros reads "not measured" too.
- **HIL Desktop flashes the bundle it checked** (`desktop/hilgui.py`, `desktop/hilgui.html`, `tester/flash.py`).
  Its USB-console and pairing-erase checks were on the bundle at a path, and a `fetch_release.py` refresh could put
  other bytes there before the flash. The page sends the manifest's sha256 it showed, the server refuses a bundle
  that has changed since, and `flash.py --expect-manifest` checks it again under the flash lock.
- **`-m sdl`'s hats-at-open xfail applies to profiles with more than one hat** (`desktop/tests/test_hats.py`): SDL2's
  DirectInput reads hat 1 right, so a one-hat profile passes.
- **A board whose advertising lost its name and HID service gets them back within 5 s** (`firmware/src/hil_runner.cpp`).
  On 2026-12-27 the Mac's S3 failed `test_gatt` in both overnight suite runs ("no BLE advertisement seen") while
  `STATS?` read `adv=1 peers=1 live=1` and `adv_rescue=0`. It was advertising, but with an empty payload: a scan of
  every advertiser found an unnamed one at the strongest signal that went away when the board's advertising was
  stopped (`ALLOW` with a host connected) and came back when it restarted, still empty. NimBLE sends the advertising
  data to the controller once and a restart doesn't send it again; its copy of the data was intact, and a host reset
  does send it again, so the payload went missing below NimBLE. The board now sends NimBLE's copy again every 5 s
  while advertising. `STATS?` gains `adv_refresh=` (resends since boot) and `adv_refresh_err=` (refused), and the
  MCU-stats and soak CSVs record both.
- **A firmware build after a commit no longer keeps the previous build's `built=` stamp** (`builder/build.sh`). The
  stamp comes from `SOURCE_DATE_EPOCH`, an environment variable PlatformIO doesn't track, so a rebuild reused the
  objects compiled under the old time: the S3 flashed with the fix above first reported main's `built=` time. The
  builder now passes the time as a build flag too, which PlatformIO does rebuild on, and reads the firmware commit
  time from the repo it builds rather than the current directory.
- **A board linked to one host no longer stays dark after another host's connections** (`firmware/src/hil_runner.cpp`).
  On 2026-12-26 the Mac's S3 stayed linked to the Mac but stopped advertising, and its suite run failed all of
  `test_gatt` ("no BLE advertisement seen"). A banned host had connected 67 times since boot, each time dropped by the
  board, and `adv_rescue=0`: no advertising restart had succeeded. `advRescue()`, like the library, counted room for
  another host from the server's peer list, which keeps an entry until its disconnect event arrives. It now counts the peers NimBLE still has
  a link for (the server's peers and the board's own link table), as does `ALLOW`'s restart of held advertising, and the ban and accept-list check walks every live link: a host that connects while the server's list is full of stale entries isn't recorded there, and a banned one would otherwise stay. Bans are now checked on every link, paired or not; before, the check waited for a paired host, so a banned host that never paired could hold a slot while no other host was connected. `STATS?` gains `adv=` (advertising as NimBLE's host sees it), `peers=` (the server's list) and `live=`
  (those with a link). The next dark board then shows whether stale peers held it (`live` below `peers`); if not,
  `adv=1` while scans keep finding nothing points at advertising stopped below NimBLE's host, without proving it. `link_ms` now times
  the oldest live link: it read `na` while the Mac's link was up, because the dropped host's disconnect cleared it.
  The soak CSVs and `results/mcu-*.csv` get the three new columns.
- **A board no longer goes dark after an `ALLOW` change** (`firmware/src/hil_runner.cpp`). Nothing restarted
  advertising that stopped by itself: NimBLE starts it on a disconnect, the library on a connect and `allowApply()`
  after a list change, each once, and when that one start was missed the board stayed invisible until it reset. No
  bonded host could reconnect and a GATT scan found nothing. On the Mac's C3 the soak's kept-bond reconnect (an
  accept list that drops the Mac, then the old list again) hit it on 2026-12-24 and 12-26. The reconnect failed
  ("macOS didn't bring it back in 120 s"), and the next suite runs failed `test_gatt` with "no BLE advertisement
  seen" until the board was reset. A loop of that reconnect got it stuck on the third try. Now `advRescue()`
  starts advertising again (loading a waiting list first) after 2 s off when the board has room for another host
  and no list change is holding it off. With the fix, the same loop reconnected 30 of 30 times; the rescue fired
  3 times, each one a 2.3 s reconnect instead of none. `STATS?` gains `adv_rescue=` (the restarts that worked, since boot),
  which the MCU log and `soak.csv` record. A soak's `summary.md` says how many a session needed, counting from the
  sample before cycle 1 to the one after the last (`session.json` `baseline` and `final_check`). Steps where the board
  restarted are left out, because its counter starts again at 0, so the figure is a lower bound.
- **`ALLOW` with the list the controller already has changes nothing.** It used to count as a change: with a host
  connected, advertising stayed off until that host disconnected, so a GATT scan couldn't find the board meanwhile.
  The soak's reconnect does this when the link doesn't drop in time and the old list goes back with the host still
  connected (2026-12-24: that cycle's battery read over GATT failed). An `ALLOW` that cancels a pending list this way
  tries to restart the advertising that list held off at once, when there's room for another host (else the rescue
  does, 2 s on). A load NimBLE refused part of doesn't count as having the
  list, so sending the same `ALLOW` again loads it again; one where an old address wouldn't come out leaves advertising
  off and the change pending, and the rescue tries it again.

### Added

- **Desktop results ship by tar over ssh where there's no rsync** (`tester/receive-results.py`,
  `desktop/unattended.py`, `desktop/hostos/`). Windows has `ssh` and Python but no rsync, so `hostos.SHIP_METHOD` is
  `tar` there (`HIL_RESULTS_SHIP` overrides): each run directory, then `runs.jsonl`, goes as a gzip tar stream to
  `ssh <host> hil-receive 1 <host id>`, and the far end's key runs `tester/receive-results.py` in place of rrsync. It
  allows what `rrsync -wo -no-del` did (plain files and directories into the host's folder, no links, `..` or reads
  back, no deletes), replaces a re-sent file through a rename, and gives files the account's umask mode so the
  folder's default ACL keeps its readers. Offline tests (`tester/tests/`) run in CI's desktop-collect jobs on Linux and
  Windows. A local `HIL_RESULTS_COPY_TO` such as `C:\results` is now local, not an ssh host named `C`, and is made
  with `os.makedirs` (no `mkdir -p` on Windows).
- **`tester/fetch_release.py` gets a release's firmware bundles** for a host that doesn't build, like a Windows PC:
  the latest release (or `--tag`), checked against its SHA256SUMS and unpacked into `bundles/<tag>/`, where
  `flash.py`, the desktop suite's `--bundle` and HIL Desktop find them. Python's standard library only, no `gh`.
  An install is all or nothing (unpacked beside the destination, then swapped in under `flash.py`'s flash lock, which
  `flash.py` now takes before it checks a bundle). The destination records its repo and tag, and is reused only for
  the same ones, checked again under the lock before the swap. A failed swap puts the old tree back, and a run killed
  mid-swap has it put back by the next. A directory it didn't make is never deleted, and `$GITHUB_TOKEN` goes to
  api.github.com only.
- **The desktop suite on a Windows PC, first run** (`docs/desktop/setup-windows.md`, `desktop/README.md`). On
  2026-12-27, Windows 11 Pro with an ESP32-C3 on its USB-C port, over SSH: flashing, the serial-only (16 passed),
  `hid` and `gatt` lanes, the BLE scan and pairing by hand in Settings worked, and Settings showed the battery level
  following the board's sweep. `hostos.idle_seconds` over SSH reads the SSH session's idle time, not the console's;
  a scheduled task with an Interactive logon reads the console's. The setup page gains what a PC needs first: a
  board that talks on the cable it is on (a release's C3/S3 builds talk on UART0, so a USB-C board needs a
  USB-console build flashed elsewhere, or a USB-serial adapter on its UART pins), PowerShell 7.6 as a machine install
  for sshd's shell (7.7 installs per user), and Python installed machine-wide. With the fixes below, the full suite on
  the PC: 41 passed, 1 xfailed, the rest skipped; `-m latency`: 3 passed, button p50 6.4 ms, p99 14.3 ms, at the
  7.5 ms connection interval Windows granted. The xfail is an SDL2 bug: its DirectInput driver reads hats 2-4
  from the wrong slot when it opens the joystick, so they read "up" until first moved (fixed in SDL 3.4.12, not in
  SDL2). New `test_hats_centred_at_open` pins it (strict `xfail` where `sdlgamepad.dinput_pov_bug()` applies), and
  there the direction tests move each hat once first.
- **Soak sessions on Windows** (`desktop/hostos/windows.py`, `desktop/soak/test_desktop_soak.py`). `hostos.hid_paths`
  and `hid_entries` find the board's HID devices by its address, which Windows puts in the device path, and the soak
  no longer skips there. The first session, by hand (10 min, over SSH): button / axis / hat p50 6.4 / 6.7 / 6.8 ms,
  nothing dropped, kept-bond reconnects 2/2 (median 0.8 s), battery read-back 10/10.

- **Soak cycles record the connection's parameters** (`host/hil/soakcycle.py`, `host/hil/soak.py`). Each row of
  `soak.csv` gains `peer_interval_ms`, `peer_latency` and `peer_timeout_ms` from `PEERINFO?`, sampled with `STATS?`
  (the connection the cycle's latency is measured on; blank when it fails). `summary.md` lists the parameter sets a
  session saw, with the cycles and the median button p50 of each. On the Mac, the classic ESP32 board gets one of two
  kinds of connection: 30 ms / latency 0 (about 25 ms button p50) or the Mac's 15 ms / latency 22 (about 340 ms, 23
  connection events of 15 ms: the board waits out the peripheral latency with a report queued). Which one depends on
  whether the library's parameter request reaches the Mac before or after its connect callback
  ([LeeNX/ESP32-BLE-Gamepad#9](https://github.com/LeeNX/ESP32-BLE-Gamepad/issues/9)). The C3 gets the second every
  time and stays at about 12 ms. Rig, Pi and Mac soaks alike; day files gain the columns at
  the end of their header, and a session's `soak.csv` left by an older version (an output directory reused, as the
  Mac's manual command does) is rewritten under the widened header rather than appended to under its old one. The
  restart check's times are still the `STATS?` sample's, so a slow `PEERINFO?` can't read as a restart.
- **The release notes' desktop host line names the SDL3 that tested `sinput`** (`desktop/tests/test_sinput.py`,
  `desktop/observe.py`, `host/hil/desktopruns.py`, `host/hil/sdl3probe.py`). It said only "SDL 2.32.10": pygame-ce's
  SDL2, which the SDL tests on the library's profiles use. `test_sinput` drives the separate sdl3probe binary, and
  nothing recorded its SDL. Now its `observations.json` records the probe's SDL (`sdl3`, the version the probe
  reports as it starts) and its sdl3-sinput-probe release (`sdl3probe`, from the folder
  `tester/bootstrap-sdl3.sh` installs it in), and the line reads e.g. "SDL 2.32.10 (pygame-ce) · SDL3 3.4.18
  (sdl3probe v0.3.0, `sinput`)". The SDL3 part comes from the newest run that tested `sinput`, so a newer `default`
  run doesn't hide it; a host with none shows only the SDL2 part.

### Changed

- **Releases: the full validation runs by itself and is checked, not trusted** (`.github/workflows/hil.yml`,
  `hil-rig.yml`, `release.yml`, `scripts/release.sh`, new `scripts/validation-run.sh`; RELEASE.md). The release's
  ~3 h validation (every target, board and profile, bench, the full observer matrix, arm64 on `minimal maxfeat
  sinput`) was a hand-typed dispatch, and `release.sh --tag` took any successful dispatched run, so a narrowed one
  passed too. Now the release pull request's merge (a push to `main` that changes `VERSION`) runs it, and so does the
  Monday schedule, which ran a smaller set (no `default`/`maxbtn`, four profiles). By hand it's
  `gh workflow run hil.yml -f full=true`.
  `plan` decides whether a run is the full validation, and a `full validation` job passes only when it is, every
  target did, and `scripts/validation-coverage.py` finds a PASS for every board and profile (a target skips an unwired
  board and still passes); `release.sh --tag` and `release.yml`'s "Tested on" both find that run with `scripts/validation-run.sh`.
  arm64's full-validation set grows from the dispatch's `maxfeat` to `minimal maxfeat sinput`. Runs from before this
  have no such job: a release cut now needs a new full validation.

- **CI: each change is tested once** (`.github/workflows/lint.yml`, `hil.yml`, `observer.yml`, new
  `.github/actions/same-tree-run`). lint ran twice for every `hil-*` push (the push and the PR, the same commit), and
  every merge ran lint and the whole HIL again on `main`, ~45 min of rig time queued behind the branch's own run,
  though 11 of the last 12 merge commits had the PR head's exact tree. lint and observer now run on the PR and on
  `main` only, and a push whose tree a parent already passed reuses that run: the jobs are skipped and the summary
  links it. A dispatch always runs afresh.
- **CI: only the rig jobs queue for the rig** (`.github/workflows/hil.yml`, new `hil-rig.yml`). The `hil-rig`
  concurrency group held whole HIL runs, so a run's plan and ~11 min build waited behind another run's rig time, and
  a run that only needed to see it could reuse one queued too. The three targets move to `hil-rig.yml`, which the
  `rig` job calls under the group; plan, build and observers go ahead at once. Checks are now named
  `rig / x64 (rig as BLE host)` and so on; the test reports ("HIL x64", "HIL arm64") and artifacts keep their names.

- **CI: macOS no longer holds up `desktop-collect`** (`.github/workflows/lint.yml`). GitHub's macOS (arm64)
  runners kept stalling on 2026-12-26: a job queued 15 min without a runner was cancelled, the required check failed,
  and merges were blocked. macOS now runs the same steps as `desktop-collect-macos`, which reports but can't fail the
  workflow, and the required gate waits only for Linux and Windows. The steps live in
  `.github/actions/desktop-collect/` so the two jobs can't drift. On 2026-12-27 the macOS job was switched off
  as well (it runs only with the repo variable `HIL_MACOS_CI=1`): it kept failing on PRs while GitHub's runners stalled. The Mac's own desktop runs cover
  macOS meanwhile. Put macOS back into the gate once the runners recover (docs/TODO.md).
- **The desktop tester's docs are split up** (`desktop/README.md`, `docs/desktop/`). The README was 687 lines of
  setup, commands and research notes in one; it's now a status table per OS, a TL;DR per OS and a list of pages,
  and the rest moved, with its wording, into `docs/desktop/`: `setup-macos.md` (TL;DR, the host checklist, HIL
  Desktop), `setup-windows.md` (new: TL;DR, what works on Windows so far, the PC, SSH and RustDesk; not yet run on
  a PC), `hardware.md`, `pairing.md`, `running.md`, `unattended.md`, `findings-macos.md` and `hostos.md`. Code
  comments that named README sections point at the new pages. `tester/flash.py` loads on Windows (its flash lock uses `msvcrt` where there is
  no `fcntl`), which the Windows TL;DR needs, and lint's `desktop-collect` loads it on every OS.
- **What the desktop tester does differently on each OS is in one place, `desktop/hostos/`**, a step towards
  Windows desktop hosts. The suite, the soak, `unattended.py`, `pair-assist.py` and `hilgui.py` call `hostos`, and
  one module per OS says how: the idle time, staying awake, Bluetooth power and connects, which HID device is the
  board's, the Bluetooth stack's memory, the run lock, and pairing or Forgetting with no one at the screen.
  `hostos/macos.py` holds the macOS code that was spread over those files (blueutil, ioreg, caffeinate, the
  AppleScript and Swift helpers, which stay where they are), unchanged in what it does. `hostos/windows.py` has the
  idle time, staying awake and the lock. It hasn't run on a Windows host yet, and the rest (HID lookup, pairing)
  waits for one. Where a host can't pair or Forget from code (`hostos.CAN_AUTO_PAIR` / `CAN_FORGET`; Windows so
  far), `pair-assist.py` refuses `--auto` and `--forget` before touching the board, and `unattended.py` never clears
  the board's bonds: a board with no link waits for a person to pair it. The macOS soak is now `desktop/soak/test_desktop_soak.py` (its link `DesktopLink`); a Mac's lane
  is `<host>/macos/<board>` as before. `host/hil/hidraw.py` and `host/hil/soak.py` import `fcntl` only where it
  exists, so desktop/ imports on Windows, and lint's `desktop-collect` job now collects the suite and the soak and
  loads the scripts on Linux, Windows and macOS.

## [0.17.0] — 2026-12-26

Validated by the full HIL run [51905261479](https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/actions/runs/51905261479)
on `c0d7481`. #195 merged after it: on the rig it changes only `host/hil/sdl3probe.py` (timing fields and a
`diagnose()` that only the desktop tests call), and the rest is `desktop/`, which no HIL run exercises. Its push run
[51912884994](https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/actions/runs/51912884994) covers the rig's side, so this
tag was cut with `--skip-hil-check`. The bench snapshot is refreshed from the validation run.

### Changed

- **The release notes' soak section says where the soak ran.** The tester prints its host ahead of the report:
  hostname, arch and CPU, OS, kernel, BlueZ, and the Bluetooth adapter's USB product and ID. It also prints the
  timer's current boards, profile, session length and the hosts it takes turns with, labelled as set at this
  release. The adapter is the one named by the lane of the tester's own latest-started session (not a Pi turn's).
  The section shows the host as a line like the bench section's. It goes by the hosts the report names: the tester
  alone says only the tester soaked, so the arm64 Pi's CI checks and the macOS desktop runs aren't counted; the
  tester and the Pi (`SOAK_HOSTS`) says the Pi soaked too, taking turns with the tester; the Pi alone says so, and
  leaves the tester's host line out; no host at all says nothing soaked, and no session at all says so. Host names are compared without their domain. A report from before `soak.py` counted hosts gets "and 1 host(s) (<name>)" on its Total line. A probe
  that comes back empty is left out.

### Added

- **The macOS soak does the kept-bond reconnect.** macOS can't drop a BLE HID link, so `test_mac_soak.py` drops
  it from the board's side: an accept list that leaves the Mac out (`ALLOW`, the bond kept), then the board's own
  list back, and macOS reconnects by itself. Every `HIL_SOAK_RECONNECT_EVERY` cycles, as on the rig, timed to the
  HID device open again (about 2 s on an esp32dev); firmware without `IDENT?` skips it. The reconnect columns of a
  Mac session are filled in now.
- **[docs/suite-vs-soak.md](docs/suite-vs-soak.md): suite runs and soak sessions side by side** — what each checks,
  when each runs on the tester, the second BLE host and a Mac, and how to read them together.
- **A macOS soak session, in line with the rig's and the Pi's.** The idle soak's session (its cycles, rows,
  `session.json` and end rules) moves into `host/hil/soakcycle.py`, which each BLE host drives through a link of
  its own: `host/soak/test_idle_soak.py` is the BlueZ one (evdev, hidraw, D-Bus GATT, the kept-bond reconnect),
  unchanged in what it does, and `desktop/soak/test_mac_soak.py` the macOS one (hidapi, bleak; its kept-bond
  reconnect is dropped from the board's side, above, since macOS can't drop a BLE HID link). Between suite runs, `desktop/unattended.py` runs a soak
  session on an idle Mac (`--soak-min`, default 30; `--soak-gap` per port, default 30; `install-agent.sh` passes
  both), only with the board on serial and its link up, and stops when someone uses the Mac. Sessions ship with the
  runs; on the tester, `tester/soak-scheduler.sh` files them into the soak records with the new
  `host/hil/soak.py import` (from `SOAK_DESKTOP_RESULTS`, default `/srv/hil-results`), counting a session only once
  it ran a cycle. `soak.py report` names desktop hosts on a line of their own, and the release notes' soak section
  says when one soaked. A session with no cycle, or a profile hidapi can't open (`sinput`), leaves nothing behind.
- **"Desktop runs" in the release notes.** `host/hil/desktopruns.py report --since` reads what the desktop hosts'
  `desktop/unattended.py` ships to the rig (`/srv/hil-results/<account>/<host id>/runs.jsonl`, and each run's
  `observations.json` for the host line: machine, macOS, Bluetooth chipset, SDL). Per host and board it counts the
  runs that reached the tests, passed or with a failed test. Runs that found no board on the serial console, got no
  BLE link or ran no tests are listed as left out, not counted as failures: desktop runs are best effort, for host
  variety. `release.yml` adds the section after the soak's, read over the same Tailscale + ssh, from repo variable
  `HIL_DESKTOP_RESULTS` (default `/srv/hil-results`). The rig's CI user needs read access there; an unreadable
  folder leaves the section out with a warning (the script exits 3 rather than report no runs).

- **"Tested on" in the release notes: where the release's full validation ran.** `release.yml` finds the run
  `scripts/release.sh --tag` checks for and downloads its jobs' results artifacts. That's the newest successful manual
  `hil.yml` run on `main` behind the tag that differs from it only in docs, `*.md` and `VERSION`. A tag cut with
  `--skip-hil-check` gets the newest run behind it, and the notes list the files changed since.
  `scripts/release-tested-on.py` turns them into one entry per kind of BLE host: BlueZ on the rig (x86_64), BlueZ on
  the remote arm64 Pi, and Bluepad32 on the ESP32 observers. Each entry gives the host's own line (from
  `host-env.json`, as the job summaries have it) and what passed there. For v0.16.0 that's 3 kinds of BLE host on 5
  machines. Skipped boards, reconnects (from each board's verdict) and SDL3 comparisons that didn't produce a result
  are counted as such. Without the x64 artifact, the observer matrix's BlueZ lanes still count the rig as a host and
  a machine. A host that ran nothing (no result, or every observer cell skipped) is listed but not counted. The step
  is best effort: an expired or unreadable artifact, or one whose listing fails, drops its
  entry, and no run at all drops the section with a warning. The release job gains `actions: read` for the download.
- **The idle soak takes turns with the arm64 Pi** (`tester/remote-soak.sh`, `SOAK_HOSTS`). With
  `SOAK_HOSTS="local hil-arm64"`, `tester/soak-scheduler.sh` rotates over lanes, not just boards: each board is
  soaked by mimir's adapter, then by the Pi, then the next board. For a Pi turn, the rig takes its lock as a
  preemptible idle soak and flashes the board if needed. It serves the board's console over RFC2217, the way CI's
  arm64 target does. The session itself runs on the Pi with `idle-soak.sh --no-file`, under the Pi's own rig lock,
  from a soak checkout of its own (`~/hil-soak`, reset to the rig's soak commit) and in `/tmp`. When it ends, the
  rig copies it back and files it into its own soak root. A yield request on the rig is passed on to the Pi's soak.
  The two hosts take turns because the rig lock covers every board; a lock per board is a TODO follow-up.
- **`idle-soak.sh --no-file`** leaves the ended session in `running/`, and files no leftovers, for another host to
  collect.
- **`soak.py report` counts hosts.** Each session's host comes from its lane (`<host>/<adapter>/<board>`). The Total
  line says "on N board(s) and M host(s) (<names>)", counting a host once it has run a cycle ("and 0 host(s)" when none has). With more than one host, a "By host" section lists each one's sessions,
  time soaked, drops and reconnects, and the session table shows `board @ host`. Facts filed by an older version are
  worked out again from the day CSVs (`FACTS_V` 2).
- **Commits and pull requests record the AI work that went into them.** [AGENTS.md](AGENTS.md) (imported by
  `CLAUDE.md`) asks an AI agent for an `AI-Usage:` trailer on each commit, one line per model, and an
  `### AI usage` section in each pull request. `scripts/ai-usage.py` prints them from the Claude Code session
  transcript: the API's own token counts (input, cache write, cache read, output and total), subagents included.
  `--since <commit or ISO time>` counts only the work after the agent's previous commit, `--session` adds sessions
  up, and `--markdown` prints the PR table. A transcript it can't read, or a last line still being written, gives
  nothing on stdout, so the trailer says `unknown` rather than a partial count.

### Fixed

- **The Mac's soak reads `sinput` in SInput's own report layout** (`desktop/soak/test_mac_soak.py`). It matched the
  library's: report ID 3 (`CONFIG?`'s reportId), button 1 at byte 1. SInput's input report is ID 0x01, with button 1
  (South) at byte 3, so a sinput session counted every input as dropped (150 of 150 a session) while the board sent
  them. It also leaves out the IMU timestamp that every SInput report renews, which would otherwise make any report
  look like an axis or hat change. An axis or hat event is now the change of that control's own bytes, not any
  change in the report (an IMU reading or another control changing with it): the library's layout is worked out
  from `CONFIG?` and checked against `RSIZE?`, SInput's comes from its fixed offsets, and when the layout doesn't
  add up any change counts, with the reason in `session.json`. A board whose press doesn't read as button 1 down in
  its layout is no longer soaked: the skip names the report IDs and bytes that arrived over both start-up presses. Sessions from before this, on a sinput board, carry
  no input latency.
- **An SDL3 probe that opens no gamepad says why** (`desktop/tests/test_sinput.py`, `host/hil/sdl3probe.py`). The
  skip was "no gamepad within 10.0s" alone. It now gives what the probe printed and how it ended, the board's link,
  and the HID devices hidapi sees for the board's VID/PID. It hints "re-pair" when the link is up and macOS made no HID
  device for the board, and "Input Monitoring?" when hidapi lists the device and SDL still opened nothing. With the
  device there, a failed inputs or outputs start (a timeout, an early exit or an error) gets one more try (battery at open, timed from before its first try,
  doesn't). Every start (inputs, outputs, battery at open) is recorded as `sdl3.open.<what>` in `observations.json`,
  with SDL's time to open on success, and condensed in an unattended run's `summary.json` as `sdl3`. `$HIL_SDL3_WAIT` sets the probe's `--wait`. The Mac's soak records its HID device and
  per-kind drop diagnostics in `session.json` (`hid`, `input_diag`), and runs with `-s`, so `pytest.log` has its
  `[soak]` lines. Both tell the board's HID device by its Bluetooth address (`ADDR?`), as `pair-assist.py` does,
  not by its name: the soak opens the one macOS made for that address (hidapi's macOS path names its IORegistry
  entry) and doesn't soak a board that gives no address. In the probe's diagnosis, the re-pair hint goes by the HID
  devices macOS made for that address (ioreg); the retry and the Input Monitoring hint go by the ones of those that
  hidapi lists. With no address, or ioreg failing, neither count is known: no retry and no hint.

- **A remote soak gives the board back to the rig.** The Pi's soak puts the board's accept list on the Pi (through
  the served console), and `tester/remote-soak.sh` forgot the board on the Pi but left the list there: the board
  then accepted only a host that no longer knew it, until the rig's next run set it again. Once the console server
  stops, the script now puts the list back on the rig's adapter (or any host, `rig.ble_allow = false`), still
  holding the rig, and says so.
- **Shipped results take the receiving folder's group and modes.** `unattended.py` copied with `rsync -a`, whose
  `-g` asked for the Mac's group (`staff`), so on a receiver whose account isn't in it every file fell back to the
  account's own group, and whose `-p` copied the Mac's modes and dropped a setgid folder's bit: the files inside each
  run ended up outside a readers group set on the receiving folder. It now copies with `-rlt` (recursive, symlinks,
  times), so they take the folder's group and the receiving account's umask.

- **Desktop result shipping works with a key pinned to rsync.** `unattended.py` created the remote folder with `ssh
  <host> mkdir -p` and used that again to tell an unreachable host from one bad copy, so a key the receiving host
  restricts to write-only rsync (`restrict,command="rrsync -wo …"` in `authorized_keys`) failed every ship. It now
  runs only rsync on the far end: rsync makes the `<host id>` folder, and the reachability check is a `--dry-run` of
  the results folder with every entry excluded, so it needs no particular file. A remote destination folder must
  exist already. `desktop/README.md` shows the restricted-key setup.

- **Desktop agents ship their results again.** macOS's Local Network privacy refuses a LaunchAgent's Python, and
  everything it starts, any connection to the LAN, so every ship from an agent failed with `No route to host`, while
  the same copy worked from a shell. For a remote `--copy-to`, `install-agent.sh` now also installs a ship relay: a
  LaunchAgent that runs only Apple's `/usr/bin/ssh` as a master connection to the destination, kept up by launchd.
  The board agent's rsync goes through its socket (`HIL_RESULTS_SSH_RELAY`, read by `unattended.py`). One relay per
  destination host and key; `--status` shows it; it's removed with the last agent that uses it; `--no-relay` leaves
  it out.
- **Installing a second board's agent no longer fails at the relay.** It reloaded the shared ship relay every time,
  and once launchd refused the reload (`Bootstrap failed: 5: Input/output error`), leaving that board's agent not
  installed. A relay that's running, with an unchanged plist, is now left alone. Every reload, of a relay or a board
  agent, waits for the old job to go before loading the new one, and retries a failed load once.
- **A Mac's SInput board gets its HID device after pairing.** macOS could pair and bond a board on the `sinput`
  profile through `desktop/pair-assist.py --auto` and keep its BLE link up, yet make no HID device for it, so SDL3
  saw no gamepad and every `test_sinput` test skipped (the Mac's esp32dev from 2026-12-17, when a re-flash wiped its
  bonds; `default` boards weren't affected). `pair-assist` now asks the board for its address (`ADDR?`) and looks
  for a HID device with that address in the IORegistry. Without one it turns Bluetooth off and on and reconnects,
  up to 3 times, then exits 3 (no HID device) or 4 (the reconnect couldn't run: no `blueutil`, the board's address
  isn't in the Mac's paired list, or Bluetooth wouldn't turn off; so 4 alone doesn't mean the board is unpaired).
  `--reconnect` finds the board by its address; a board that gives none (no `ADDR?`) falls back to the paired entry
  with its name, which can be another board of the same name. `--check` reports a missing HID device.
  `desktop/unattended.py` reports both exits as a link with no HID device rather than a failed pairing, and owes no
  Forget for them; its time limit for `pair-assist` goes from 300 to 480 s to leave room for the reconnects.
  Only the first pairing (`--forget`, `--auto`) needs the screen unlocked.

## [0.16.0] — 2026-12-23

Validated by the full HIL run [51148253646](https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/actions/runs/51148253646)
on `702e136`. The release-notes fix below landed after it, in `release.yml`, which no HIL run exercises, so this tag
was cut with `--skip-hil-check`.

### Added

- **The idle soak's totals since the previous release open the release notes.** `release.yml` joins the tailnet
  and reads them from the rig as the CI user, the way `hil.yml`'s rig jobs reach it, but read-only and without the
  rig lock. It pipes in the release's own `host/hil/soak.py` and runs `report --since <previous v* tag's date>`: the
  totals and a line per board (time soaked, sessions done and preempted, dropped events, link drops, reconnects,
  heap), not the per-session table. If the rig can't be reached, the section is left out with a warning; the release
  still publishes.
- **Kept-bond reconnect in every host's suite: `host/tests/test_reconnect.py`.** No test dropped a bonded link and
  reconnected with the stored keys, the case that broke on a Raspberry Pi while CI stayed green on every host
  (ESP32-BLE-Gamepad #362). The test drops the link, reconnects with the bond without pairing, holds it 5 s, and
  checks that the board sees the link encrypted with the bond (new `SEC?` command; firmware older than it skips only
  that check), that the board's bonds didn't change, and that a button press still arrives on the new evdev node. It
  runs last in the session (`LAST_MODULES` in `conftest.py`), since the reconnect replaces the HID nodes the session
  fixtures hold. The reconnect itself moved from `tester/remote-host-check.sh` into
  `hil.bluetooth.kept_bond_reconnect`, which the script now calls, so the two can't drift.
- **`SEC?`** (serial protocol): `SEC enc=<0|1> auth=<0|1> bonded=<0|1> keysize=<n>`, the live link's security state
  read by connection handle (`ble_gap_conn_find`), not through `getPeerInfo()` and its NimBLE 2.6.0 slot bug.
- **A golden descriptor for the `sinput` profile, checked by `tester/sinput_hil.py`.** `firmware/golden/sinput.hiddesc`
  (139 B, library 165dfb3) was read with `RMAP?` from an esp32dev already running the profile. Right after pairing,
  `sinput_hil.py` now does the checks `host/tests/test_descriptor.py` does for the pytest profiles: `RMAP?` is
  readable, the kernel's copy (sysfs) is intact, and it matches the golden. `scripts/update-goldens.py` now finds
  bundles that `builder/build.sh` puts under `matrix/`, so `update-goldens.py sinput` works.

- **HIL Desktop, a point-and-click page for the macOS desktop runs** (`desktop/hilgui.py`, `desktop/hilgui.html`,
  `desktop/HIL Desktop.command`): double-click to set up the venv and open it in the browser. It lists the boards
  on USB (checked by themselves when they show up; blink the activity LED, pair, Forget & re-pair, flash a bundle
  for that board's type only and into a slot you pick, boot another OTA slot, install the launchd agent),
  starts a test run or a soak of rounds across boards, shows recent runs with their logs, and checks the host
  setup. No new dependencies (the standard library and the desktop venv's own); it wraps `unattended.py`, `pair-assist.py`, `tester/flash.py` and
  `install-agent.sh`, holding `unattended.py`'s lock while it talks to a board.

- **`tester/flash.py --slot <n>`** puts the bundle in that OTA slot: booted if the slot already holds it, else
  written there (a copy in another slot doesn't count), replacing what it held. Without it nothing changes: a slot
  that holds the bundle, else the least recently used one. Refused on the legacy (single-app) path.
  `--no-convert` makes it fail rather than convert a board on another layout (that write blanks NVS, so the BLE
  bonds go); HIL Desktop passes it unless you agreed to the conversion.

### Changed

- **A profile change re-pairs only when the HID/GATT layout changed.** `conftest.py`'s `bt_mac` re-paired whenever
  the profile name in `state.json` differed, even when the new profile's HID report descriptor and GATT table were
  the same as the old one's, so only the code differed. Every slot shares the board's NVS, so the board still holds
  the bond's keys after a slot switch. The state record now carries a `layout` fingerprint: a hash of `RMAP?` plus
  the `CONFIG?` fields other than `profile=`, which covers feature/output reports, PnP IDs and `libsha`. A fresh pair
  happens only when that fingerprint changes. A record written before this change, or a board that can't report the
  fingerprint, falls back to comparing profile names. The check that compares the kernel's descriptor with the
  board's after pairing stays as the safety net, and `--repair` still forces a fresh pair.

- **`desktop/unattended.py --ship-only` exits 1 when a copy failed** (was 0 whatever happened), so a caller can tell
  "sent" from "still pending". A test run's own shipping stays best effort and never changes its exit.
- **HIL CI skips desktop-only pushes** (`hil.yml`'s `paths-ignore` adds `desktop/**`): nothing the rig runs reads
  `desktop/`, so a run there only took rig time. A push that also changes `host/` (which `desktop/` imports) or
  anything else still runs. `lint.yml` still checks `desktop/`, its `desktop-collect` job included.

### Fixed

- **The release notes carry the release's CHANGELOG section.** RELEASE.md has always said they do, but
  `release.yml` never read `CHANGELOG.md`: published notes were GitHub's generated PR list plus the bench snapshot.
  The `## [X.Y.Z]` section now opens them, under "Changelog", with relative links pointed at the tag; a version
  with no section publishes with a warning.
- **A desktop agent re-pairs a board with a half bond instead of giving up.** When the board keeps a bond the Mac has
  lost, `blueutil --connect` fails on every run, and `unattended.py` only ran `pair-assist.py --auto` for a board with
  no bond. So esp32dev on the Mac ended every run from 12-19 to 12-23 with "no BLE link" and no tests. Now, when the
  previous run on that port also ended with no link while bonded, it runs `pair-assist.py --clear-bonds --forget
  --auto`: clear the board's bonds, Forget on the Mac, then a fresh pairing. The record must be the same board's, and
  a run in which pair-assist reported a pairing done doesn't count toward a Forget, even if its link is slow to come
  up (two later runs that still can't connect do). One failed connect is left alone, as blueutil can't tell a half
  bond from a good pairing (`--info` says "not paired" for healthy BLE ones too) and Forget would destroy it. A Forget
  that fails (on a locked screen, say) is retried by the next run, even though `--clear-bonds` has already emptied the
  board. `summary["link"]` says "re-paired" only when pair-assist succeeded.
- **`PEERINFO?` and `BAN CURRENT` find the live link by connection handle** (`liveLinkHandle()` in
  `firmware/src/hil_runner.cpp`, as `SEC?` does), not through `getPeerInfo()`. NimBLE-Arduino 2.6.1, out
  2026-12-21, still has its slot bug, so whenever the live link wasn't in slot 0 `PEERINFO?` read all zeros and
  `BAN CURRENT` would have banned `00:00:00:00:00:00`. `test_conn_params_granted` no longer xfails an all-zero
  `PEERINFO?`: on a live link it's now a failure.
- **BlueZ property queries are bounded by time, not by tries** (`host/hil/bluetooth.py`). `_get_prop` takes a
  timeout; `wait_services_resolved` and `kept_bond_reconnect`'s wait for the old link to drop poll against a
  monotonic deadline and pass each query what's left of it, so a stalled bluetoothd can't stretch a 10 s wait to
  about 160 s. A query that times out in `kept_bond_reconnect` is a failure result (`BlueZ didn't answer within
  …`), not a `subprocess.TimeoutExpired` escaping the helper.

- **Forget works on macOS 27.3** (`desktop/forget-device.swift`, so `pair-assist.py --forget`): System Settings
  now answers `AXWindows` with an empty list, so every Forget failed with "no device rows in the Bluetooth pane".
  It falls back to the app's window children, `AXMainWindow` and `AXFocusedWindow`. A press on the confirmation
  that reports an error no longer fails a Forget that happened: the paired list decides.

- **A Bluepad32 observer no longer takes another gamepad in range for the rig's.** Between its boot and
  `tester/bp32_hil.py`'s `allow <addr>`, the observer accepted any gamepad not named `HILpad*`, and `allow` didn't
  drop one already connected. In the v0.15.0 validation (run 50077609763, attempt 1) the esp32s3 observer took a
  desk board, "HILmac c3" (the `default` profile, same VID/PID as the rig's `minimal`), and three esp32c3 lanes
  failed. The observer (`firmware/observer/main/observer.c`) now drops a connected device that `allow` doesn't admit
  (`HIL dropped`), and refuses one at ready (`HIL rejected`), which also covers a connection that didn't come from
  its scan. `HIL ready` carries `addr=`. `bp32_hil.py` sends `allow` as soon as the observer prints
  `HIL init-complete` (was a fixed 2.5 s), counts only the allowed address as ready, and logs any device it dropped.

## [0.15.0] — 2026-12-17

### Added

- **`KNOWN`'s `OLDER_LIBRARY` entries check the board's library** (`host/hil/sdl3probe.py`): each names the
  library commit that fixed its gap. It explains a gap only when the board's library (`CONFIG?` `libsha`) lacks
  that commit, checked against the rig's library clone (`rig.lib_dir`) or else GitHub's compare API. The API is
  asked only when the clone can't settle it (a shallow clone, a commit it doesn't have); `HIL_LIB_GITHUB=""` turns it
  off, for a library fork that isn't on GitHub. On a current
  library the same symptom is a new gap, so a real `fact:battery` regression on `evdev@sinput` or `hidapi@*` is no
  longer put down to a pre-fix library. When the board's library can't be checked, the reason reads
  "possibly: ...". `sdl3_compare.py` reads `libsha` before its first check, and `sinputreport.py` takes it from
  the run's versions line.
- **SDL's evdev path gets the sinput driver's LEDs and battery** (`tester/sdl3_compare.py`'s `evdev@sinput`):
  `tester/bootstrap-sdl3.sh` installs sdl3-sinput-probe v0.4.0-rc1, a prerelease (SDL 3.4.22, was v0.3.0 / 3.4.18).
  On Linux it installs the release's `patched` build: SDL's evdev backend sets the RGB indicator and player LEDs
  through the driver's LED class devices, and reads its `power_supply` (fork-only, LeeNX/SDL
  `sinput-evdev-sysfs-3.4`). `fact:battery`, `out:led` and `out:player` now pass on `evdev@sinput`. Their `KNOWN`
  entries now cover `evdev@hid-generic` only. On `evdev@sinput`, an older probe then shows `out:led` and
  `out:player` as new gaps; run `tester/bootstrap-sdl3.sh`. Its `fact:battery` gap stays known, through the `*`
  OLDER_LIBRARY battery entry. `out:led` there expects the driver's 6-bit scaling: `--led 10 20 30` arrives as
  `2 5 7` (#169). macOS takes the plain 3.4.22 build.
- **`test_conn_params_granted`** (`host/tests/test_connection.py`, every run): the host granted the 7.5-8.75 ms
  interval and zero slave latency the library asks for once the link is encrypted. Until now only the `--bench`
  sweep recorded the interval, against a 5-100 ms sanity bound, under a comment saying the library requests none.
  mimir's UB500 grants 7.5 ms, the Pi 4's Broadcom 8.75 ms (checked on rp4b-ble-hil). An all-zero `PEERINFO?` on
  a live link is NimBLE-Arduino 2.6.0's `getPeerInfo()` slot bug: an xfail.
- **SInput report, linked from the bp32 job summary** (`host/hil/sinputreport.py`). For each sinput BlueZ lane:
  the SDL3 comparison's gaps per path, grouped by the `KNOWN` reason (new gaps and known gaps that now match
  apart), the path table, and `sinput_hil.py`'s driver `GAP` lines. `hil.yml` uploads it unzipped as
  `sinput-report.md`, its own artifact, and `matrixsummary.py --sinput-report URL` links it from the SDL3 section.
  Until now the summary only named the `*-sdl3-*.log` inside the zipped `hil-results-bp32`.
- **Linkable job-summary sections.** Each heading the summary scripts write ends in a 🔗 anchor
  (`host/hil/mdanchor.py`), as do the SDL3 section's per-gamepad blocks, so a section can be linked from an issue.
  The ids are prefixed with the job (`HIL_ANCHOR` in `hil.yml`: `bp32-sdl3`, `x64-rig-health`, `arm64-mcu-health`),
  since one run page shows every job's summary, and don't change with a heading's counts.

### Changed

- **`docs/bench/` re-taken for v0.15.0** (run 50077609763, library `165dfb31`, kernel 7.0.0-48, NimBLE-Arduino
  pinned to `~2.6.0`): button medians within ~0.2 ms of the 2026-12-16 snapshot, except two. The esp32s3's fast
  row moved from `minimal` (6.8 to 7.6 ms) to `default` (7.6 to 7.2 ms). esp32dev `default` is a one-interval
  outlier at 14.65 ms (button) and 14.8 ms (axis), two connection intervals against ~7.6 ms on the board's other
  rows: a run-level phase effect seen in earlier snapshots too. The esp32s3's clean rates are ~7–12 Hz higher, the
  others within ~4 Hz; p99 moved both ways.
- **arm64 gates.** The repo variable `HIL_ARM64_GATE` is `true` since 2026-12-17, so a red arm64 job fails the
  workflow like x64's. Its earlier red runs were not the lane: the 0/3 reconnects of 2026-12-16 were library builds
  before `dbcfecc0` (connection parameters requested before encryption, which broke Pi re-encryption; fixed in 0.9.1),
  and the "never returned" console opens were `write_timeout` on `rfc2217://` (#155, fixed in #163). Unset the
  variable to make arm64 report-only again. `hil.yml`, `docs/ci.md` and `docs/remote-ble-host.md` say so.

- **`firmware/platformio.ini` pins `h2zero/NimBLE-Arduino@~2.6.0`** (was unpinned). Builds took the latest release
  unchosen; NimBLE's `master` carries `[Breaking]` callback changes for its next release. Patch releases still come
  in. The change to the file also moves the CI PlatformIO cache key, so the first build after it is a cold one.
- **SDL3 comparison: the seven `evdev@hid-generic` gaps are known, with their cause.** hid-generic numbers SInput's
  buttons and axes in report order, and SDL guesses a Linux/Xbox mapping for that evdev device: Back arrives as
  `BTN_TRIGGER_HAPPY2` (left out of the guess), dpad up as `BTN_WEST` (read as `y`), the right stick X as `ABS_Z` and
  the left trigger as `ABS_RX` (read the other way round). Four `KNOWN` entries in `host/hil/sdl3probe.py`, each
  pinned to its symptom; checked on the Pi 4 with its esp32dev (`known 29, new 0, fixed?=0`). `docs/sinput.md` gives
  the cause.
- **`docs/bluez-cache-fsync.md` documents the BlueZ patch as sent and applied upstream** (lore/patchwork links,
  raspberrypi/trixie-feedback#125, the diff against bluez.git master and its A/B numbers; v2 applied to master as
  `ed06d3c33` on 2026-12-09, in no release yet), and no longer says to add a `Signed-off-by`, which BlueZ
  userspace patches don't carry.
- **`tester/bluez-cache-fsync-repro.sh` reports the running bluetoothd's version** (`/proc/<pid>/exe`, with its
  path), not the installed one, which differed for a hand-run patched build or after an upgrade.
- **SDL3 comparison: two known gaps the current library fixed no longer show as `FIXED?`.** `fact:trigger_rest`
  (triggers at 16383 at rest) matches on all four paths and `fact:battery` (plug status UNKNOWN) on both hidapi paths
  with library `165dfb31`, which left `fixed?=6` on every run. Their `KNOWN` entries in `host/hil/sdl3probe.py` are now
  marked `OLDER_LIBRARY`: they still explain the gap against an older library (a `known` gap on the rig, an xfail on
  the desktop), and a match is plain `ok`. The evdev paths, which still read the battery as unknown with the fixed
  library, get their own `fact:battery` entry.
- **`tester/bootstrap-sdl3.sh` installs sdl3-sinput-probe v0.3.0 on Linux too** (was v0.2.0; macOS was already on
  it). v0.3.0 prints a `power` event each time SDL reports a battery change, where v0.2.0 gave only the
  `final.power` / `final.battery` facts. Its `driver` fact now comes from the joystick GUID instead of the device
  path, which gives the same `hidapi` / `evdev` answers on Linux. `tester/sdl3_compare.py` on the Raspberry Pi 4
  (esp32dev `sinput`, hid-generic and linux-hid-sinput 0.4.5) gives the same 108 checks and 29 gaps as with v0.2.0.

### Fixed

- **A signal while `tester/rig-lock.sh` waits for the lock runs the caller's traps.** The wait swapped in its own
  EXIT and HUP/INT/TERM traps to drop the pending marker, so a caller's EXIT trap (set before `rig_lock_acquire`)
  never ran on a signal. Now the wait's traps drop the marker, then run the caller's: its signal trap if it set one,
  then its EXIT trap with the exit status. A signal the caller ignores stays ignored. Edge cases from #114's review.
- **The CI rig session exits 129 on HUP and 130 on INT** (`.github/actions/rig-session`), not 143 for every signal.
- **`tester/rig-lock.sh` writes its pending and yield-request markers with `json.dumps`.** `HIL_RUN_WHO` went
  into them through `printf` unescaped, so a `"` or `\` in it made the marker invalid JSON, and `host/hil/soak.py`
  lost its `wait_s`. A leftover from #114's review.
- **A board that stops reading its serial console no longer hangs the run.** `SerialDev` flushed each command
  with pyserial's `flush()` (`tcdrain()`), which has no time limit. An esp32c3 whose USB console had stopped reading
  hung a desktop unattended run in it, holding the lock that every board's agent shares. Writes and flushes now give
  up after 5 s (`WRITE_TIMEOUT`) with a `SerialError` that says to reset or replug the board; later commands on that
  port fail at once. An `rfc2217://` port gets no pyserial `write_timeout`, which that backend refuses with
  `NotImplementedError`. Its writes are still limited: pyserial's socket times out after 5 s, and the flush limit
  applies as before. Before this fix every arm64 run failed to open its consoles
  with "never returned". Opening a port also stops at the first error that isn't a port error, and reports that
  error, instead of retrying 20 times and reporting "never returned".
- `host/tests/test_sinput_power.py`: `test_heartbeat_adds_nothing_while_input_flows` counted one report too many when
  it ran first after the board connected (alone with `-k`, straight after a flash). linux-hid-sinput was still
  binding: udev loads it a few seconds after hid-generic, it recreates the hidraw node, and its FEATURES command
  makes a library with report-on-open (ESP32-BLE-Gamepad#375) send its report twice more. The fixture now waits for
  the driver (`hil.sinput_driver.settle_driver()`), then for 2 s without a report, before the first test.
- **The job summary's "Skipped — worth a look" box no longer lists the SInput power tests on every other profile.**
  `test_sinput_power.py` skips with "profile has no SInput power reporting (use --profile sinput)", which
  `summarize.py`'s `ROUTINE_SKIP` already treats as routine; the old reason put 90 entries in the box on a full run.

## [0.14.0] — 2026-12-16

### Added

- **SInput power reporting checks and `HEARTBEAT <ms>` / `HEARTBEAT?`** (`sinput` only): sets or reads the library's
  SInput heartbeat, which resends the input report after `<ms>` of idle (library default 60000, `0` = off). A library
  without it replies `ERR unsupported`. New rig test `host/tests/test_sinput_power.py` (hidraw): the plug status each
  `POWERSTATE` gives, in a report of its own; a battery level on its own reads "on battery"; the heartbeat resends
  while idle and stays quiet at 0. A library without the fix (lemmingDev/ESP32-BLE-Gamepad#368) xfails them. The
  desktop `-m sinput` lane checks that each power state reaches SDL with no button press, and that SDL knows the
  battery soon after it opens the gamepad (a KNOWN gap, `fact:battery_at_open`, until the library sends a report on
  open). `RESET` puts `HEARTBEAT` back to the library default, so a test's period can't outlive it.

- **`tester/bootstrap-sdl3.sh` on macOS:** it installs sdl3-sinput-probe v0.3.0's universal build (SDL 3.4.18,
  sha256-pinned) to `~/sdl3/current`, where the desktop `-m sinput` lane finds it with no option. It now runs under
  macOS's bash 3.2. Linux stays on v0.2.0.
- **`sinput_hil.py` checks the SInput driver's LEDs.** Player LEDs 1-3 through sysfs should reach the board as
  player 3 (`PLED?`), and the RGB indicator at 40/50/60 as `RGB?` 10/12/15 (the driver scales to SInput's 6-bit
  range), each as a new report (`recv=1`). Report-only (`GAP` lines) for now. `tester/bootstrap-sinput.sh` installs a
  udev rule that makes those LED files group-writable (`plugdev`): re-run it on an existing tester. `docs/sinput.md`
  has the first SDL3 run on macOS.
- **`-m sinput` on the desktop tester:** what an SDL3 game sees of the `sinput` profile, through
  LeeNX/sdl3-sinput-probe (`--sdl3-probe=` / `$HIL_SDL3_PROBE`) and SDL's SInput driver. It uses the steps, output
  checks and known gaps of the rig's `tester/sdl3_compare.py`: inputs, IMU, touchpad, battery, and rumble / RGB /
  player LED read back from the board. A known gap is an xfail. Skips on other profiles and without a probe.
- **Forget a board on the Mac from a script.** `pair-assist.py --forget` (`desktop/forget-device.swift`) presses
  System Settings' Forget This Device for a board named `HIL…`, with the board banning the Mac meanwhile.
  `--forget --auto` re-pairs with no clicks. `install-agent.sh --kick --now` starts an agent run that skips the idle
  and cooldown checks once (a one-shot marker `unattended.py` consumes).
- **Several boards on one desktop.** The HID and SDL fixtures pick the board by its advertised name, not VID/PID
  alone (falling back to the VID/PID only when one such device is there). `install-agent.sh --board <id>` installs
  one agent per board, and `unattended.py`'s cooldown is per port.
- **Desktop runs record what the host saw, and can ship it.** `observations.json` beside `junit.xml`: host facts
  (OS, model, Bluetooth controller, library versions), the board's `CONFIG?`, what SDL / HID / GATT showed
  (recorded before a skip), and every test's outcome (`--observations=` / `$HIL_OBSERVATIONS`). With
  `$HIL_RESULTS_COPY_TO`, `unattended.py` sends each run to `<dest>/<host id>/` (rsync over ssh), catching up on runs
  that couldn't go; `install-agent.sh --copy-to` puts the destination in the agent's plist, not the repo.
- **Battery sweep, opt-in (`-D HIL_BATTERY_SWEEP_MS=<ms>`):** while connected, hil_runner steps the battery level
  100 → 0 → 100 by 10 every `<ms>`, so a desktop's battery indicator shows a live link. `BATTERY <n>` pauses it,
  `BATTERY SWEEP` resumes it, `BATTERY SWEEP?` replies `SWEEP <on> <ms>`. Off in rig and release builds.
- **Unattended macOS runs of the desktop suite.** `desktop/unattended.py` runs the suite when the Mac has been idle
  (15 min) and no run has started for a while (4 h). It holds the Mac awake, brings the board's link up (blueutil, or
  `pair-assist.py --auto`), and writes `results/unattended/<time>/` plus `runs.jsonl`.
  `desktop/unattended/install-agent.sh` loads it as a LaunchAgent in the user's session.
- **`-m unity` on the desktop tester:** what a Unity game makes of the gamepad, read through the Unity Input System
  probe (`leenx-foss/unity-inputsystem-probe`, `--unity-probe=` / `$HIL_UNITY_PROBE`). It checks that Unity makes a
  device with no exception, one hat per firmware hat on its own bits, and that each firmware hat moves exactly one
  Unity hat, the checks from ESP32-BLE-Gamepad#364. Skips without a probe build.
- **`pair-assist.py --auto` (macOS): first pairing with no clicks.** bleak connects to the board, which makes macOS
  show its "Connection Request from: <name>" dialog, and `desktop/press-connect.applescript` presses Connect on that
  dialog only (exact window title). Needs Accessibility for the program running `osascript`. Paired an ESP32-C3 in
  under 10 s on macOS 27.2.1. `pair-assist.py` now counts a board as paired only with a bond, not just a link.
- **`HELP`, `STATE?` and `REBOOT` in `hil_runner`,** from the Perfect Open Gamepad firmware, which follows this protocol: a
  command list for typing by hand, the state the serial commands have set (`STATE src=serial buttons=0x<hex> x=… y=…`
  plus the profile's other axes), and a plain restart. `docs/serial-protocol.md` lists POG's other commands and why
  they don't fit the runner.

### Changed

- **`BATTERY`, `POWERSTATE` and the battery sweep send an input report on `sinput`.** SInput carries the level and
  plug status in its input report, and `hil_runner` runs with auto-report off, so before this they reached the host
  only with the next button or axis change. Other profiles are unchanged.
- **`maxfeat` and `default` golden descriptors follow ESP32-BLE-Gamepad 0.9.1's hat layout.** 0.9.1 turns on
  separate hat descriptors by default (library `fd32dd45`): each hat is a 4-bit field in its own Physical
  collection, then 4 bits of constant padding. `maxfeat` (1 hat) grows from 123 to 125 B, and `default` (4 hats)
  from 102 to 131 B, still under the library's 150-byte buffer. Before the goldens were regenerated
  (`--update-golden` on esp32dev, bundles `maxfeat-4c377e98` and `default-165dfb31`),
  `test_descriptor.py::test_matches_golden` failed on every board for those profiles. `specials`, `minimal` and
  `maxbtn` have no hats and still match. `local` has a hat too and still holds the 0.9.0 layout: CI doesn't run it.
- **Releases go through a pull request.** `main` now takes changes only through pull requests: `lint` must pass,
  review threads must be resolved, merge commits only, and the admin bypass works only when merging a PR. `v*`
  tags can't be moved or deleted. `scripts/release.sh X.Y.Z --pr` opens the release pull request (VERSION and
  the CHANGELOG roll on a `release-vX.Y.Z` branch). Once it merges, `scripts/release.sh X.Y.Z --tag --push` tags
  `main`, but only if a successful manual HIL run covers that commit (`--skip-hil-check` to override). `--push`
  without `--tag` and `--allow-branch` are gone. RELEASE.md "Branch and tag rules" lists the rules.
- **Idle soak sessions are filed into per-day records.** A directory per session (`<root>/sessions/<id>/`, four
  inodes each, dozens a day) was on course to run the soak root out of inodes, and `soak.py report` read every
  session's CSV again after each one. A session now runs in `<root>/running/<id>/`; when it ends,
  `soak.py file` folds it into the day it started (UTC): `<root>/YYYY/MM/YYYY-MM-DD.csv` (every cycle row, with a
  `session` column first), `.jsonl` (one line per session: its `session.json` and the facts `report` shows) and
  `.md` (the sessions' summaries), then removes the directory. Three files a day. Filing again never duplicates a
  session. `report` reads the JSONL lines, skips whole days before `--since`, and still lists running sessions and
  any left in the old layout. `idle-soak.sh` files sessions left behind (killed before the end and quiet for 2 h,
  or in the old `<root>/sessions/`) once it holds the rig lock, so an existing root moves over on its next session;
  `soak.py tidy <root>` does the same by hand. With `--copy-to`, copies during the session go to
  `DEST/running/<id>/`, and at the end the records of every day filed into go to `DEST/YYYY/MM/` and those
  directories are removed.
- **`docs/bench/` re-taken for v0.14.0** (run 49868737529, library `165dfb31`, kernel 7.0.0-48): medians within
  ~0.1 ms of the 2026-12-05 snapshot except the esp32c3's `specials` and `maxfeat` (~0.2–0.4 ms lower) and the
  esp32s3's fast row, which moved from `maxbtn` to `minimal` (~0.8 ms each way); clean rates within ~4 Hz except the
  esp32dev's `specials` (−5.5 Hz) and the esp32s3's `minimal` (−4.2 Hz); p99 moved both ways. No one-interval
  outlier row this run. `default` and `maxfeat` descriptors grew to 131 and 125 B with 0.9.1's hat layout.
- **Idle soak sessions default to 60 minutes** (`SOAK_RUN_MIN`, was 15), closer to a gaming session's length. Only
  a new `/etc/default/hil-idle-soak` gets the new default: an existing one keeps its setting.

### Fixed

- **Desktop `-m sinput`: `test_triggers_at_rest` failed on every run.** SDL reads both triggers as 16383 (half) at
  rest: SInput's released trigger is -32768 and the library sends 0. `KNOWN` in `host/hil/sdl3probe.py` gave that
  reason only to the `AXIS rx 0` step, so the at-rest check is now a known gap too: an xfail on the desktop, `known`
  in `tester/sdl3_compare.py`.
- **pytest pairs a `sinput` board on a host with linux-hid-sinput installed.** The driver auto-loads for the SInput
  VID:PID and names its input devices "SInput Gamepad" / "SInput IMU" / "SInput Touchpad", so the pairing fixtures,
  which looked for an evdev node with the board's name, timed out and every test errored at setup. `find_gamepad()`
  and `find_all_nodes()` now also take a node whose HID device carries the board's name (`HID_NAME`), and
  `find_gamepad()` prefers a node with gamepad buttons and sticks over the driver's touchpad (keys and X/Y too).
- **A stale UHID device no longer passes for the board in the SInput lanes.** bluetoothd can leave a board's HID
  device behind when the link drops mid-setup (mimir, 2026-12-16: the x64 job flashed the esp32c3 while it was
  reconnecting). It outlives fresh pairing, and its input nodes have the live device's names. `sinput_hil.py` read
  those silent nodes, and 13 driver checks read 0 (run 49797028238). Now `sinput_hil.py` and `sdl3_compare.py` wait
  for the HID device of the link they just paired, `sinput_inputs()` takes only that device's nodes, and
  `hid_dev()` picks the newest device by HID sequence number rather than by name. A leaked device is a `FAIL` of its
  own in `sinput_hil.py` (`no stale HID device left behind by bluetoothd`) and `STALE-UHID=n` on the SDL3 lane's
  line. SDL's evdev backend can't be pointed at one device, so restarting bluetooth on the rig is still the fix.
- **Desktop PnP checks on the `sinput` profile:** `test_gatt.py::test_pnp_id` and
  `test_serial_only.py::test_pnp_matches_firmware_constants` expected the HIL VID:PID (1D34:8010) on every
  profile; `sinput` has the SInput pair (2E8A:10C6), so they failed on a correct board.
- **A garbled `RMAP?` reply now shows what came back.** `SerialDev.report_descriptor()` raises `SerialError` with
  the raw reply when it isn't hex or its length is wrong. Before, a bare `ValueError` gave only the position of the bad
  character (seen once in 126 esp32dev runs of an 8-hour Mac soak). On the Linux rig, a descriptor check that
  can't read either side now says so, instead of counting as a match (`descriptor OK` after a re-pair).
- **`pair-assist.py --reconnect` did nothing on a board that was already connected and bonded,** the usual state
  after a re-flash (the board reconnects by itself under the old HID descriptor): it returned "already connected"
  before the Bluetooth power-cycle. It now power-cycles and reconnects whenever blueutil is installed and the Mac
  has the board paired, and fails (exit 1) on a linked board when it can't.
- **`-m sdl` on macOS 27 found no joystick:** macOS's GameController framework claims a generic BLE HID gamepad
  (`supportsHIDDevice` is true) but never surfaces it, and SDL's IOKit driver steps aside for it. `sdlgamepad.py`
  now sets `SDL_JOYSTICK_MFI=0` on macOS, and the desktop tester uses pygame-ce (SDL 2.32), since pygame's SDL 2.28
  ignores that hint. In an existing venv, `pip uninstall pygame` before reinstalling the requirements.
  Write-up: `docs/macos-sdl.md`.
- **`builder/build.sh` on PlatformIO 6.2.1 (macOS):** the `-t idedata` pass ran after the build and emptied the build
  directory, so `make_bundle.py` stopped with `missing build artifact: …/bootloader.bin`. idedata now runs first.
- **The console check no longer resets the board.** `multislot.Console` (`flash.py --keep-running`, `slot.py`)
  cleared DTR and RTS on open; pyserial clears DTR first, and in between a DevKit's auto-reset circuit pulled EN
  low. esp32dev (CH340) and esp32s3 (CH343) rebooted at the start of every idle soak session, while `flash.py`
  reported them "left alone", so no soak trend outlasted a session. It now leaves both lines as the tty raises
  them, as `SerialDev` does.

## [0.13.0] — 2026-12-05

### Added

- **The link as the board sees it, in `STATS?`.** `hil_runner` adds `links=` (connections since boot), `link_ms=`
  (how long the current one has been up, `na` with none) and `disc=` (why the last one ended: an HCI reason such as
  `0x13` host closed it, `0x08` supervision timeout, `0x3e` never established, or `hsN` for a NimBLE host error).
  They come from NimBLE's GAP event listener, so the library is untouched. `up=` is now 64-bit: as a 32-bit count of
  milliseconds it wrapped after 49.7 days. `host/hil/mcustats.py` logs the new fields, and `test_diagnostics.py`
  checks them (`test_stats_link`: with the host connected, `links>=1` and `link_ms` within `up`).
- **Idle soak: long runs of one board, for what minutes-long CI runs can't show** (docs/TODO.md "Idle soak").
  `tester/idle-soak.sh --board B` takes the rig lock, marked as a preemptible idle soak in `rig-status.sh`, and runs
  `host/soak/test_idle_soak.py` (outside `host/tests`, so the suite never collects it): runs of 15 min (`--run-min`)
  made of ~60 s cycles. Each cycle samples `STATS?`, times paced button / axis / hat events to evdev, sets the battery
  level and reads it back over GATT, round-trips the Output and Feature reports where the profile has them, and every
  5th cycle (`--reconnect-every`) reconnects with the kept bond; then the link idles. One CSV row per cycle, and
  `summary.md` after every run: heap and `bluetoothd` memory trends, latency, reconnects, the board's connection count
  against the reconnects the soak asked for (and, per reconnect, any that took more than one connection: a link that
  dropped on the way, with the board's `disc=` reason), disconnect reasons, heap changes as steps rather than a
  per-hour slope when there are only a few, and how much the host wrote to its disks. The board is never reflashed or
  reset; if it restarts, the session stops and fails. A soak gives the rig up when asked:
  `python3 host/hil/soak.py yield` (what CI will do) is noticed within seconds. `--ram-cache` keeps the harness cache
  off an SD card. The timer below schedules them.
- **Idle soaks start by themselves on an idle rig.** `tester/bootstrap-soak-timer.sh` (run once with sudo) installs
  `hil-idle-soak.timer`: every 5 min, `tester/soak-scheduler.sh` starts a session when nobody holds the rig or waits
  for it and its last CI or local run finished at least `SOAK_COOLDOWN_MIN` (5) minutes ago. A session soaks the next
  board in `SOAK_BOARDS` for `SOAK_RUNS` x `SOAK_RUN_MIN` (1 x 15) minutes, from a checkout of `main` of its own,
  and gives the rig up to any run that asks. Settings in `/etc/default/hil-idle-soak`. `soak.py should-start` makes
  the decision.
- **`idle-soak.sh --bundle DIR`** puts a firmware bundle on the board first, so a soak doesn't depend on what CI left
  there (the observer matrix leaves Bluepad32 firmware behind). `tester/flash.py --keep-running`
  (`$HIL_FLASH_KEEP_RUNNING=1`, which the soak sets) leaves a board already running the bundle's app alone instead of
  restarting it, so its uptime and heap carry across sessions.
- **A run that wants the rig asks an idle soak to give it up.** CI's rig session and any local run that waits for the
  lock (`tester/rig-lock.sh`, so `test.sh` / `test-all.sh` too) write a pending marker of their own before waiting
  (`pending.<id>`; no soak starts while any exists) and, when `rig-status.json` says the holder is a preemptible idle
  soak, a yield request of their own (`yield-request.<id>`): the soak stops within a minute and the waiter gets the
  lock. Each removes only its own files, once it holds the lock or gives up. A file older than its writer's wait (CI's
  45 min, or a longer local `--wait`) is ignored as stale. `--no-wait` (how a soak takes the lock) never asks.
- **`soak.py report`: every session under a soak root in one page.** Totals (sessions, boards, time soaked, cycles,
  input events sent and dropped), a line per board (sessions and how they ended, drops, link drops, reconnects, and its
  heap since its last restart: inside a session, at a session's end, or between two, found by the uptime not keeping
  up with the wall time) and a row per session, newest first. `--since DATE` counts only the sessions that started
  after it: given the last release's date, it says how much soaking a release had behind it. `--last N` limits the
  table. `tester/idle-soak.sh` writes it to `<root>/report.md` after each session (replaced only when it succeeds).
  Each soak cycle's CSV row gains `events` (input events sent), `up_wall` (when the uptime was sampled) and
  `link_recover`; a row cut short is skipped.
- **`SOAK_ROOT` / `HIL_SOAK_ROOT`: sessions kept somewhere other than `/tmp`.** `soak-scheduler.sh` passes `SOAK_ROOT`
  to `idle-soak.sh --root`; `soak.py report` reads `HIL_SOAK_ROOT`. `/tmp` is emptied at every reboot.
- **`tester/pi-storage/`: keep a Raspberry Pi host's writes off its microSD card.** BlueZ state in RAM (written back
  at shutdown, only what changed), UPower history on tmpfs, zram-only swap, and apt not keeping `.deb`s: the files the
  reference Pis run, installed by `tester/bootstrap-pi-storage.sh` (below). `docs/rig-setup.md` "Raspberry Pi hosts:
  keep the writes off the microSD card" says what writes and how much, and how to install, check and undo them.
- **Setup scripts for everything a host needs, no configuration management.** `tester/bootstrap-host.sh` gains
  `--bt-adapter` (`HIL_BT_ADAPTER` in `/etc/environment`, where CI's non-interactive ssh sessions see it),
  `--disable-usb-bt <vendor:product>` (a udev rule switching off a second controller) and `--no-tailscale`, and now
  also adds the user to `bluetooth` and `systemd-journal` and sets `kernel.dmesg_restrict=0` (Ubuntu's 1 stopped
  preflight). New `tester/bootstrap-pi-storage.sh` installs `tester/pi-storage/` (`--now`, `--status`, `--remove`).
  New `tester/bootstrap-remote-ssh.sh` sets up the ssh link to a second BLE host: `tunnel-key` / `allow-tunnel` for
  manual sessions, `ci-hop` / `allow-ci-hop` for CI's arm64 target, each writing its restricted `authorized_keys`
  line. `docs/rig-setup.md` says what each host needs and which script does it.

### Changed

- **`conftest.py` keeps `state.json` under `$XDG_CACHE_HOME`,** like the rig lock and the slot cache, instead of always
  `~/.cache`. Nothing changes where `XDG_CACHE_HOME` is unset.
- **HIL CI skips doc-only pushes.** `hil.yml`'s push trigger ignores `**/*.md`, `docs/**` and `tester/pi-storage/**`,
  so a push that only changes those no longer takes the rig. Schedule, dispatch and `repository_dispatch` runs are
  unchanged, and `lint.yml` still checks the Markdown.
- **HIL CI skips soak-only pushes too.** `hil.yml`'s `paths-ignore` adds `host/soak/**`, `tester/idle-soak.sh`,
  `tester/soak-scheduler.sh` and `tester/bootstrap-soak-timer.sh`: no CI run uses them.
- **`docs/bench/` re-taken for v0.13.0** (run 47522541794, library `281a883c`): medians within ~0.2 ms of the
  2026-11-16 snapshot except the esp32s3 (up to ~0.9 ms higher on three profiles), the esp32c3's p99 down, the
  esp32s3's clean rate down from 403–412 to 372–386 Hz. The one-interval outlier moved to the esp32dev's axis p50.
- **`docs/TODO.md` brought up to date.** The feature coverage list now reflects the SInput lanes (SInput, motion,
  rumble and player LED are covered; simulation controls only on the Bluepad32 lane). The NimBLE-Arduino item notes
  2.6.0 still has the `getPeerInfo()` slot bug. The Pi "dropped reports" are root-caused, and the arm64 ansible
  setup is done. Open items are listed first, easiest first, done items last.
- **README split into docs.** The README (1,076 lines) keeps the overview, the diagram (now with the second BLE
  hosts), layout, profiles, a short setup and a docs index; the rest moved unchanged to `docs/rig-setup.md`,
  `docs/serial-protocol.md`, `docs/sinput.md`, `docs/observer-matrix.md`, `docs/benchmarking.md`, `docs/boards.md`
  and `docs/ci.md`, and "Rig hardware TODO" to `docs/TODO.md` "Rig hardware". Comments and docs that pointed at
  README sections point at the new pages. `docs/remote-ble-host.md` is brought up to date: the reference hosts,
  the setup scripts, board identity, adapter pinning, the Pi's late input and `0x3e` retries.

### Fixed

- **`tester/bootstrap-host.sh` on a minimal image:** `update-locale` comes from `locales`, which it now installs next
  to `locales-all`; without it the script stopped there.

## [0.12.0] — 2026-12-04

### Added

- **A board's name and the hosts it accepts, stored on the board.** Two boards of one kind advertised the same
  built-in name, so a host pairing by name could take the wrong one: on 2026-12-03 a Pi 4 paired mimir's esp32dev
  instead of its own spare, twice during a CI arm64 job. `hil_runner` gains `NAME <text>` / `NAME -` (stored in NVS,
  applied by a restart), `ALLOW <addr>[,...]` / `ALLOW -` (NimBLE's filter accept list and an advertising connect
  filter: only those hosts can connect; stored, and applied at once with no host connected -- with one connected, a
  host the list leaves out is disconnected, its bond kept, and the list goes in once nothing is connected), `BAN CURRENT` / `BAN <addr>` / `UNBAN <addr>` /
  `BAN -` / `BAN?` (keep a host off: the connected one, by identity address, or an address; a banned host is
  disconnected as it connects and its bond dropped -- the harness lifts a ban on its own host), `IDENT?`,
  `SETTINGS?` (every setting in one line: board, profile, OTA slot, bonds, accept list, bans, stored name,
  advertised name) and `FACTORYRESET` (erase NVS -- name, accept list, bans, bonds -- and restart on the built-in
  defaults). The harness sets both at setup, before
  pairing (`host/hil/identity.py`, from conftest's `dut` fixture and `tester/sinput_hil.py`): the name from the new
  `[board.<b>] ble_name` (none = the built-in name; a stored one is cleared), and this host's adapter as the only
  host the board accepts (`rig.ble_allow`, default `true`). `tester/bp32_hil.py` clears the list (its host is an
  observer board), as do `desktop/conftest.py` and `desktop/pair-assist.py` (a desktop's address isn't readable
  portably), and `tester/remote-host-check.sh` clears a stored name before reading it. Firmware without these
  commands is left as it is; `sinput_hil.py` clears a stored name that hides the one it was given, and stops
  before pairing (exit 3; the matrix runs the SDL3 compare only after its `SETUP OK` line) unless the board confirms the name and it can
  limit the board to this host (and lift a ban on it). Names are trimmed, as the
  firmware trims them. A
  serial command containing a CR or LF (a configured name, say) is refused rather than sent as two. New
  `host/tests/test_identity.py`. On the Pi 4: a board allowed only another address
  refused the bonded Pi (`le-connection-abort-by-local`); allowed again, it connected in 0.3 s.
- **`tester/bluez-cache-fsync-repro.sh`: a one-minute reproducer for the BlueZ stall behind the Pi hosts' late input
  (#108).** BlueZ rewrites a temporary device's unchanged `cache/<peer>` file, with `fsync`, on bluetoothd's main loop
  when the device expires after a scan; on a microSD card that held HID over GATT input back for up to ~1 s. The
  script needs no gamepad: it straces bluetoothd, pings it over D-Bus every ~50 ms, scans, waits for the devices to
  expire, and reports the unchanged rewrites, their `fsync`s and the slowest pings (REPRODUCED / NOT REPRODUCED /
  INCONCLUSIVE). `--slow-ms N` puts `cache/` on a RAM-backed dm-delay device for the run to emulate slow storage: on
  the Pi 4 at 100 ms, bluetoothd stopped answering for 2.2 s. `docs/bluez-cache-fsync.md` has the investigation,
  results, evidence and the proposed BlueZ patch.

## [0.11.0] — 2026-12-04

### Added

- **CI test targets: x64, bp32, arm64.** `hil.yml` runs three targets, each its own job, check, job summary and results
  artifact, one after another under the rig lock: **x64** (the suite, with the rig as the BLE central; check "HIL x64",
  was "HIL"), **bp32** (the observer matrix, which used to run inside the suite's job; artifact `hil-results-bp32`) and
  **arm64** (new: the Raspberry Pi 3B+ as the BLE central against the rig's boards; check "HIL arm64", artifact
  `hil-results-arm64`). A dispatch's `targets` input picks any subset, `arm64_profiles` the arm64 profiles (push:
  maxfeat; schedule: minimal maxfeat sinput). arm64 is report-only until the repo variable `HIL_ARM64_GATE` is `true`.
  `tester/ci-arm64.sh` (rig) flashes the boards, serves them with `rfc2217_serve.py --lock none --unbond` under the CI
  job's lock, and ssh's to the Pi with reverse forwards (`HIL_ARM64_HOST`, default `hil-arm64` in the rig user's ssh
  config). The shared session (tailnet, lock, checkout reset, results) is `.github/actions/rig-session`.
- **Reports for the new targets.** `remote-host-check.sh --results DIR` writes junit (the suite plus a
  `test_reconnect` case per round, or a `test_sinput` case) and `remote-verdicts.md`; `host/hil/hostsummary.py` heads
  each job summary with the BLE host (arch, distro, kernel, BlueZ, controller); `summarize.py` and `healthsummary.py`
  take `--title`; `host/hil/junit_add.py` appends a case to a junit file.
- **`hil.bluetooth.BtCtl.connect_error()`**: connects like `connect()`, and returns bluetoothctl's
  `Failed to connect: ...` line when it fails.
- **`rig.evdev_settle_scale` / `$HIL_EVDEV_SETTLE_SCALE`** (default 1, the environment wins): stretches every evdev
  collect window, the quiet time and the hard timeout, on a BLE host that delivers input late. On the Raspberry Pi
  hosts (BlueZ 5.82), a report reached the HCI on time, then sat in the host for up to ~0.8 s before evdev got it,
  together with the next few; the 0.35 s window had closed, and the next step threw the events away, so the suite saw
  a lost press or release (2 in 5 sessions on the Pi 3B+). At 2 the same host lost nothing in 8 of 8 sessions. Set it
  in that host's `hil_config.local.toml`; the x64 rig keeps 1.

- **Signal strength both ways.** `STATS?` gains `rssi=` (`hil_runner`): the connected host's signal as the board
  receives it, in dBm, or `na` with no connection or a failed read; `results/mcu-*.csv` gets an `rssi` column (last,
  so the other columns keep their place). The host's side: when `bluetooth.rssi_recorder` is set (conftest and
  `tester/remote-host-check.sh` set it), `bluetooth.BtCtl` records each board's advertising RSSI on the host adapter
  (BlueZ `Device1.RSSI`) just before every connect and pair and, through `note_rssi_after_disconnect()`, once the
  board advertises again after a disconnect (discovery restarted, up to 5 s; "not heard" if it doesn't, or if another
  discovery client kept BlueZ's cached value), into `results/rssi-<board>-<profile>.csv` (`hil/rssilog.py`). conftest
  records the pairing session's connects and the teardown disconnect, `tester/remote-host-check.sh` every reconnect
  round, leaving the readings' time out of its reconnect figures. The job summary (`host/hil/mcustats.py`) adds a
  "Signal strength" table, median and weakest per board, ⚠️ below -80 dBm: on the Pi 4 at 3 m, the esp32c3 at -85 dBm
  failed reconnects in 5 of 6 sessions, the boards at -46 and -53 dBm in 0 and 2.

### Changed

- **A report-only arm64 run that fails is a warning on a green job, not a red one.** The test step has its own
  `continue-on-error` while `HIL_ARM64_GATE` isn't `true`, a "Report-only failure" step posts a warning naming the
  failed boards (from `remote-verdicts.md`), and the test reporter fails its step only when gating. The "HIL arm64"
  test report still lists the failed tests.

- **The observer matrix (CI's bp32 target) streams its lanes live.** `tester/test-matrix.sh` ran each cell's BlueZ
  and Bluepad32 lanes into their own logs and printed nothing until both had finished, so the CI log sat on
  "flashing ..." for the whole cell. One `tail -f` over the cell's lane logs (and the SDL3 compare's) now streams them
  as they run, with GNU tail's `==> file <==` headers naming the lane, as `test-all.sh --by-board` does; the lanes
  run with `PYTHONUNBUFFERED=1` so their lines arrive as they're printed. The logs are still in `results/matrix/`.
  An interrupted run (Ctrl-C, CI cancelling the job, a hangup) now stops everything it started in the background,
  whole process trees, and waits until all of it is gone (a lane's own cleanup included, up to 75 s) before it exits
  and the rig lock is released, instead of leaving lanes driving the boards. The tail never holds the rig lock, and
  stops only once it has streamed the lanes' last lines.

- **The remote host's strict reconnect retries a failed connect** up to twice, and the verdict lists each retry
  with bluetoothctl's error (`reconnect OK in 7.2s, after 1 connect retry (le-connection-abort-by-local)`). On the
  Pi 3B+ 17-20% of connections never get established (HCI `0x3e`), which failed rounds on link setup alone. The
  retry can't be limited to `0x3e`: the Pi's BlueZ 5.82 reports it and a dropped link the same way. A failure that
  repeats, like the encryption collision this test exists for, still fails all three attempts, and everything
  after the link is up (GATT, the 5 s hold, the bond) gets no retry. A failed connect now names bluetoothctl's
  error.

### Fixed

- **CI's arm64 target tested whatever the remote host had checked out, not the commit under test.** The rig session
  sets `RIG_SHA` without exporting it, so `tester/ci-arm64.sh` saw it empty and skipped the remote host's reset; the
  Pi stayed on the commit it was set up with by hand (5c69489, PR #100). `hil.yml` now exports it.

- **A stale HID device left behind by bluetoothd no longer stands in for the live one.** On mimir (2026-12-01) a
  UHID device from 14:02 UTC kept the esp32c3's maxfeat descriptor as `hidraw0` through every later connection, and
  `hidraw.find_node` took the lowest-numbered match, so the minimal profile's `test_kernel_received_intact` failed on
  every retry (and after a fresh re-pair). `hidraw.find_node` and `evdev_utils.find_gamepad` now take the newest HID
  device for the board (the kernel's HID sequence number only grows), and `find_gamepad` takes nodes from that device
  only, even for a buttons-only profile; `hidraw.find_nodes` lists them all, and phase 1 logs a warning when there's
  more than one (`sudo systemctl restart bluetooth` clears the stale one).
- **Fresh pairs are checked.** The bond removal before a fresh pair (profile switch) was fire and forget: when
  `bluetoothctl remove` didn't take, `pair` reported success on the old keys. It's now verified, with a fallback to
  D-Bus `RemoveDevice` and a loud failure if the bond still stands or BlueZ can't say (a failed read never counts as
  removed). Phase 1 also compares the kernel's descriptor with the firmware's (`RMAP?`) and, best effort, re-pairs
  from scratch once when they differ.
- **`BtCtl.wait_for()` saw nothing new once bluetoothctl had printed 8000 lines.** It marked its start with
  `len()` of the scrollback buffer, which stops growing when the buffer is full, so a long-lived session (scanning
  stays on) timed out on output that was there. It now counts lines; `connect_error()` uses the same count.

## [0.10.0] — 2026-12-01

### Added

- **Test the rig's boards from a second BLE host** (manual path, `docs/remote-ble-host.md`). `tester/rfc2217_serve.py`
  serves the boards' consoles over RFC2217 on 127.0.0.1, for an ssh tunnel from the other host. By default it holds the
  rig lock for its whole lifetime, so CI can't reflash the boards between a session's connections, and SIGTERM / Ctrl-C
  mark the rig idle again. `tester/remote-host-check.sh` runs on the other host: per board it clears bonds, runs the
  suite, then fresh-pair + kept-bond reconnect rounds (or `sinput_hil.py` with `--profile sinput`). The reconnect is
  strict: one connect with the stored keys, no pairing fallback, and the link must stay up 5 s. At start-up the server
  also makes the rig's own BlueZ forget the boards it serves (by the name each board reports), so the rig doesn't
  reconnect to them during a remote session. The harness opens every board port with `serial.serial_for_url()`, so
  `--port rfc2217://localhost:4001` works everywhere a device path did. A Raspberry Pi 3B+ used this to find the
  ESP32-BLE-Gamepad reconnect bug (lemmingDev/ESP32-BLE-Gamepad#362).
- **pytest `--device-name`**: the name a board advertises, for a board built with a `--name` / `$HIL_DEVICE_NAME`
  override and tested with `--no-flash` (no bundle manifest to say so). `tester/remote-host-check.sh` passes what the
  board reports with `NAME?`.

### Fixed

- **BlueZ device listing on systemd 257** (Debian 13 / Raspberry Pi OS trixie). Its `busctl` can't render
  `GetManagedObjects` as JSON, so `hil.bluetooth` failed to list devices; it now falls back to asking each device object,
  and for a device whose properties it can't render either (nearby phones and TVs with manufacturer data), to reading
  just Address / Alias / Connected. A device that still can't be read is an error, not "no device".

- **A serial port that opens after its attempt timed out is closed, not leaked** (`hil.serialdev`). A leaked
  `rfc2217://` session would hold the board's only client slot on the server.

- **`tester/bootstrap-sinput.sh` works on x86 testers and with current driver releases.** It only took
  `sinput-modules-*_<digits.dots>_arm64.deb`, from the Pi days, so it refused Ubuntu's
  `…_0.4.5-ubuntu26.04_amd64.deb` (mimir's driver packages had to be installed with apt instead). It now stages any
  architecture and Ubuntu-style versions, names each staged file from the package's own fields (a GitHub release
  download has `.` where the package name has `+`, which the wrapper never found), and stages `sinput-common` too: the
  module packages have depended on it since driver 0.4.1, so `hil-sinput-driver install` failed without it. The wrapper
  installs the newest staged `sinput-common` that satisfies the module with it, unless one that does is installed
  already (it never downgrades it), and `install 0.4.5` also finds `0.4.5-ubuntu26.04`. `-dbgsym` packages are refused (they're not
  drivers).

## [0.9.0] — 2026-11-24

### Added

- **The esp32s3 keeps eight apps in its slots, not four.** Every image a run uses (six runner profiles and the
  observer) now stays on the S3, so a warm run switches between them without writing to it. `tester/flash.py` picks
  the new `firmware/partitions/multislot-8mb.csv` when the runner bootloader it writes says 8 MB or more (the S3's
  does). The 4 MB boards keep `multislot.csv`. The new table keeps every offset of the old one, so slots 0-3 survive
  the one-time conversion. The `SLOTS?` line buffer in hil_runner and the observer grows from 512 bytes (about full
  at four slots) to room for all 16. The host now joins a reply that arrives in more than one read, and drops a slot
  whose digest was cut short. An image built before this change, written to `ota_4`..`ota_7`, leaves its own slot out
  of `SLOTS?`; `flash.py` then checks that slot with esptool `verify_flash` instead of failing the write.
- **SDL3 HIDAPI vs evdev for the `sinput` profile** (`tester/sdl3_compare.py`, report-only). Two headless
  `sdl3probe --json` (LeeNX/sdl3-sinput-probe v0.2.0) watch the same board at once, one through SDL's SInput HIDAPI
  driver and one through evdev, under hid-generic and then under the `sinput` kernel driver. Every stimulus, device
  fact and output (rumble / RGB / player LED, read back from the board) is checked on all four paths, with button
  latency per path. Gaps already understood are tagged known (`KNOWN` in `host/hil/sdl3probe.py`); one that
  disappears prints `FIXED?`. The observer matrix runs it in the `sinput` BlueZ lane after `sinput_hil.py`: own log,
  an `INFO … lane=sdl3` verdict line and a path table in the job summary. It never fails the lane, and
  `HIL_SDL3=0` skips it. `tester/bootstrap-sdl3.sh` installs the pinned probe release per user (no sudo); the matrix
  calls it. First finding: under hid-generic, SDL's guessed evdev mapping turns the hat into `y`, swaps the right
  stick X and the left trigger, and drops the special buttons.
- **The observer prints the parser's `extra_info`, and the Bluepad32 lane
  checks it.** After every `HIL features` line comes
  `HIL extra_info <text>` (or `none`), from Bluepad32 5.0.0-beta1's
  `device_extra_info` parser hook. In the sinput lane, `bp32_hil.py` reads the
  SInput summary back (protocol, caps, poll interval, IMU ranges) and checks
  that it agrees field for field with `HIL features`. In the minimal/maxfeat
  lanes, the generic HID parser must report `none`. An observer built against
  an older Bluepad32 prints no such line and fails both checks.
- **`docs/hardware-tested.md`: a photo of the retired CP2102 DevKit** and how to recognise it (no maker's name on
  the board, so `lsusb` matters more than the look). Metadata stripped.

### Changed

- `tester/sinput_hil.py`'s driver helpers (`driver_ctl`, `bound_driver`, …) moved to `host/hil/sinput_driver.py`,
  shared with `sdl3_compare.py`.
- **The observer builds against upstream Bluepad32 5.0.0-beta1** (`1e81c8c8`),
  up from 5.0.0-beta0. The bump itself needed no observer changes: the SInput
  parser only gained `uni_hid_parser_sinput_device_extra_info`, and the new
  `bp.bt.hid_allow` filter defaults to all device types (observer bundles
  flash a blank NVS anyway). The changes that matter to the rig are the BTstack
  update and the central-role fixes: the handler now ignores
  peripheral-role LE events and ATT transactions canceled on disconnect.

## [0.8.0] — 2026-11-18

### Added

- **MCU health over a run: temperature, CPU and Bluetooth load, heap, stack, reset reason.** New `STATS?` and
  `TASKS?` serial commands on hil_runner, and `stats?` / `tasks?` on the Bluepad32 observer, from one shared header
  (`firmware/include/hil_stats.h`). CPU comes from FreeRTOS run-time stats, so it's measured, not estimated; `bt=`
  is the Bluetooth tasks' share. conftest.py samples `STATS?` when a session opens the board, before every test and
  at the end into `results/mcu-<board>-<profile>.csv`; the observer matrix logs both boards per lane. The job summary
  gets an **MCU health** table that flags mid-run restarts and brownout/panic/watchdog resets. New
  `test_mcu_thermal` (`--bench` only): quiet / busy / cool-down temperature ramp, `HIL_THERMAL_SECS` per phase.
- **RGB status LED (`HIL_LED_PIN_<BOARD>=RGB<gpio>`, e.g. `RGB48`).** The existing activity-LED setting (config
  `led_pin` or the env var) now accepts an `RGB` prefix for a WS2812-style addressable LED, such as the onboard one
  on the ESP32-S3 DevKitC-1 (GPIO48 on v1.0 boards, GPIO38 on v1.1). No new variable: `builder/build.sh` /
  `conftest.py` turn the prefix into an internal `-DHIL_LED_RGB`. The one LED then shows state and events: dim blue =
  advertising, green = connected, white flash = command handled, red flash = `ERR` reply, amber = `BOOT <n>` slot
  switch. LED writes are deferred to `loop()` and only made on a colour change, so the timed report path never waits
  on them. New serial commands `LED?` (`LED rgb|mono <gpio>` / `LED none`) and `LED <r> <g> <b>` (RGB builds only;
  held until the next non-LED command), plus `test_led_kind` / `test_led_rgb_colours`. A plain number keeps the old
  single-colour behaviour; anything else fails the build. `docs/rig-hardware.md` also documents a white-only
  fallback that needs none of this: `97` (`RGB_BUILTIN`, GPIO48 + 49) lights the S3's RGB LED white through plain `digitalWrite()`.
- **Status LEDs on the Bluepad32 observer too.** `builder/build-observers.sh` applies the same per-board `led_pin` /
  `conn_led_pin` settings, through a shared `builder/led-pin.sh` that `builder/build.sh` now uses as well. Observer
  colours: dim purple scanning, cyan connected, green ready, white flicker on reports (one flash per ~100 ms at
  most), red flash on `HIL err`, amber on `BOOT <n>`. New observer console commands `statusled?` and
  `statusled on|off|<r> <g> <b>`. The WS2812 is driven with ESP-IDF's RMT TX driver from a low-priority task, so the
  Bluetooth thread never waits on it.
- **`docs/rig-host-selection.md`: a buyer's guide for tester hardware.** Host options (Pi 3B+/4/5, used 1-litre PC,
  N100), powered and `uhubctl`-capable hubs, Bluetooth dongle choice (a known model from a reputable seller, not the cheapest) and placement, sourcing a reliable hub, idle/busy power and yearly kWh per
  host, a kernel-log table for tracking down USB resets, and a pre-purchase checklist. Linked from README and
  `docs/rig-build.md`.
- **Buyer's guide: a hub-port case study.** On 2026-11-17 one esp32dev on a
  second-tier port of mimir's 7-port hub (two cascaded GL850G chips) broke every C3-observer Bluepad32 pairing with it
  (`Reason=0x3e`) for most of a day, and showed up in the kernel log only as rare `cp210x … -121` lines. Moving the
  cable to another port fixed it. The guide now explains that 7-port hubs are often two chips, adds `-121` to the
  kernel-log table, and points to `docs/hardware-tested.md` (below) for every hub, bridge and dongle tried. The checklist
  adds `lsusb -t` on arrival. `docs/rig-build.md` gets a photo of the current mimir rig (metadata stripped, the
  host's serial-number label masked) and an up-to-date mimir section: one 7-port hub, not two, and three boards
  since the CP2102 DevKit became `esp32dev`. `docs/TODO.md` gains two follow-ups: retry a Bluepad32 lane once with diagnostics, and
  NimBLE-Arduino's `getPeerInfo()` fix (on `master`, not in 2.5.2) plus the breaking changes waiting there for the
  unpinned dependency.
- **`HIL_BT_ADAPTER` picks the Bluetooth controller.** Set it to a BD address (`18:69:45:F3:4C:D3`, recommended: it
  stays the same across re-plugging) or an hci name (`hci1`). Unset, the suite uses the only controller if there's
  just one, or `hci0` with a warning if there are several, so single-adapter rigs behave as before.
  `python -m hil.bluetooth adapter` prints what it resolves to. The health report's `adapter` block now names the
  controller actually used (`hci`, `address`).

- **`docs/hardware-tested.md`: what worked, what didn't, and how to report a part.** The one home of the rig's parts
  table (the buyer's guide links to it), with a verdict per part and the evidence behind each
  "avoid": the CP2102 DevKit that lost serial replies under BLE load (one sample, comparison table against two
  CH340 DevKits), the hub port behind 2026-11-17's pairing failures, and the Intel onboard Bluetooth. A
  "Reporting a part" section asks others to confirm or contradict rows. The buyer's guide's bridge advice is
  qualified accordingly, and `docs/TODO.md` adds a hardware qualification runner as a side project.

### Changed

- **A manual `hil.yml` run now lists every profile.** The workflow_dispatch `profiles` field is pre-filled with
  `default specials minimal maxbtn maxfeat sinput`, so an ad-hoc run covers all six unless trimmed (it used to
  default to blank, which ran only `minimal maxfeat sinput`). Push and scheduled runs are unchanged.
- **`TEMP?` on the esp32c3/esp32s3 now reads 20–100 °C.** It used Arduino's `temperatureRead()`, which sets the sensor up
  for 10–50 °C; these chips idle at 50–53 °C, so readings sat pinned at the top of the range (a C3 read a flat
  52.9 °C). The classic esp32 is unchanged (an uncalibrated ROM reading in 0.56 °C steps).
- **No more hardcoded `hci0`.** BlueZ D-Bus paths (`hil.bluetooth`, `hil.gatt`) follow the chosen adapter. The
  pairing session `select`s it, and fails if that controller isn't available instead of quietly falling back to
  bluetoothd's default. The one-shot queries and actions (bonded, connected, trust, disconnect, remove, device list)
  now use D-Bus directly instead of one-shot `bluetoothctl`, which can only see the default controller.
  `test-matrix.sh` / `bp32_swap.sh` unbond through the new `python -m hil.bluetooth remove-matching`.
- **Reference rig's Bluetooth is now a TP-Link UB500 USB dongle (Realtek RTL8761BU).** mimir's onboard Intel 8087:07da
  wedged under parallel pairing (`Controller not accepting commands anymore`), which caused the phase-2 link drops. It's
  de-authorized by a udev rule. The `docs/bench/` snapshot is re-taken on the dongle (same v0.6.0 bundles, run
  43869977278), so the adapter is the only change. Every board now connects at 7.5 ms (8.75 ms on the Intel). Button
  p50 drops on the esp32dev (~13.5 → ~7.5 ms) and esp32c3 (~8.9–10.4 → ~8.7–8.9 ms) but rises on the esp32s3 (~4.6 →
  ~6.7–7.4 ms), whose p99 falls ~13.7 → ~7.8 ms. p99 improves on every board. The README findings, `docs/rig-build.md`
  and the `test_conn_interval_recorded` comment follow; no gate changed.

### Fixed

- **One lost serial reply no longer cascades into a run of failures.** Under sustained BLE load the esp32dev's
  CP2102 bridge sometimes drops a reply line and then delivers a 64-byte packet of `0xFF` ahead of the next one.
  The junk hid that reply's prefix, so the retry timed out too and later tests errored one after another; the
  release-prep bench on 2026-11-17 only passed on six esp32dev retries. `SerialDev` now drops any byte outside
  printable ASCII, and `burst()` no longer re-sends a `BURST` whose reply went missing (the burst may have run, so the
  host would count it twice; nor is a `BURST` whose write failed re-sent on the reopened port): it resyncs on `PING` and returns `elapsed_us=None`, which the thermal test treats as
  inconclusive: such a burst must show its own button key events on the host, or the test fails. The thermal test's `BURST` waits
  15 s, not 30 s, before calling a reply lost. conftest prints `[dut] serial path: N failed command attempts, M
  junk bytes dropped` at the end of a session that needed any of this.
- **Run summary: no more "worth a look" warnings for RGB colours on single-colour LED boards.** `test_led_rgb_colours`
  skips on the esp32dev and esp32c3, which is expected: their LEDs are single-colour, and `test_led_kind` already checks
  that they reject colours. Its skip reasons are now routine, so they're counted, not listed (8 lines per full run). A
  board with no LED configured is still flagged, once, by `test_led_kind`.
- **Run summary: messages keep their `<...>` text.** Failure and skip messages are escaped for markdown, so
  `RGB<gpio>` no longer renders as "RGB".
- **MCU health table: the quiet / busy °C column only appears on `--bench` runs.** It comes from
  `test_mcu_thermal`, which only runs with `--bench`, so in other runs it was a column of dashes that looked like
  missing data. Without bench data, the column is left out and the note says how to get it.

## [0.7.0] — 2026-11-13

### Fixed

- **The observer matrix resets the previous rotation's observer before flashing anything.** With three boards, the
  previous observer is always the next rotation's Bluepad32 gamepad and is flashed second. Until then it still ran
  Bluepad32 with its last `allow <addr>` filter and autoconnect, so it could take the BlueZ gamepad (its own last
  gamepad) as that board booted, and BlueZ never saw it advertise. That was `observer=esp32c3 minimal bluez
  gamepad=esp32s3` failing with "no BLE device named HILpad esp32s3" on 2026-11-11 and 2026-11-13. `test-matrix.sh`
  only reset a board that sat a rotation out; it now also resets any non-observer board still on observer firmware.
- **The matrix's sinput BlueZ lane no longer fails with `found ['pad']` when the driver's nodes come up one at a
  time.** `sinput_hil.py` returned as soon as `SInput Gamepad` had an event node. The driver registers the Gamepad,
  IMU and Touchpad in one probe, but udev creates their `/dev/input` nodes one by one, so the check could run
  before the IMU/Touchpad existed (twice on mimir, both esp32dev observer / esp32c3 gamepad, after a fresh write).
  It now waits for every node the check needs.
- **`--by-board` phase 2 reconnects a dropped link instead of failing the bundle.** Phase 2 (`--no-pair`) trusted the
  link phase 1 left up and never touched the adapter. A drop in between failed every test, and every retry failed the
  same way. On mimir the drop comes from the Intel controller wedging during another lane's pairing (`hci0: Controller
  not accepting commands anymore`, then a reset that drops every LE link). `bt_mac` now reconnects the existing bond
  under `pair.lock` when it finds it disconnected (it never re-pairs), and does nothing when the link is up.

### Changed

- **Rig health block fits an x86 tester.** The Pi-only rows (`dwc_otg` timeouts, `throttled`, `undervoltage now`)
  are left out when the tester has no dwc_otg controller / `vcgencmd` / `rpi_volt` sensor; on mimir they were always
  `0` / `?`. `hil.sysinfo` samples a new `bt_hw_errors`: `hciN: hardware error` lines in this boot's kernel log,
  one per Bluetooth controller wedge. It reads the journal, falling back to dmesg, whose ring buffer on mimir is
  too small to hold a whole boot (the count went down mid-run) (the failure behind the phase-2 fix above). The block shows it with **+N this
  run** and warns on any new one. `cpu_temp_c` now reads the CPU's own zone (`x86_pkg_temp`, the Pi's `cpu-thermal`)
  rather than whichever thermal zone came first, which on a PC can be an ACPI board sensor ~25 °C cooler.
- **A missing Battery Power State (0x2A1A) characteristic now fails `test_battery.py`'s
  power-state tests instead of skipping them.** The library dropped the
  characteristic in 13fb3c6 (2026-08-31), which made `setPowerStateAll()` and its setters
  silent no-ops. The skip hid that as a "worth a look" note on every run for two
  months, until d21f096 restored it. It's in both LeeNX and lemmingDev `master`, so the
  tests now expect it. A library ref between those two commits fails them. A tester for
  a library without 0x2A1A opts out with `[rig] require_power_state = false` (new key,
  default `true`) in its `hil_config.local.toml`, which brings back the skip.
- **Reference rig moved to mimir-u26 (x86_64 Ubuntu, kernel 7.0, BlueZ 5.85).** The Raspberry Pi 3B+ is retired: its
  shared dwc_otg USB/Ethernet controller kept wedging. mimir took over all four boards and their adapters unchanged.
  The `docs/bench/` snapshot is re-taken on it (v0.6.0 bundles, run 42984123196). The Pi comparison uses the Pi's
  bench of the identical bundles (run 42814840087). Every board now connects at 8.75 ms, the classic esp32dev included
  (48.75 ms on the Pi with the same firmware), so its button p50 drops ~17.7 → ~13.5 ms and its clean rate roughly
  doubles. The esp32c3/esp32s3 come out slower than on the Pi, profile for profile: ~0.7–2.1 ms and ~0.2–0.4 ms. The
  README's bench findings and the `test_conn_interval_recorded` comment follow; no gate changed.
- **`docs/rig-build.md`: "Choosing a tester host".** A Pi 3B+ is good for one ESP32, maybe two. Its shared
  USB/Ethernet/storage controller is what wedged with three. A Pi 4 is untested, and an up-cycled 1-litre PC with USB on
  its own bus is the recommendation. Adds mimir's specs and keeps the Pi build notes, BOM and numbers for anyone trying
  it on a Pi. The README's architecture intro, setup notes and reference-rig mentions follow.
- **README: "Built on" section at the top** crediting and linking the two projects this rig tests:
  [ESP32-BLE-Gamepad](https://github.com/lemmingDev/ESP32-BLE-Gamepad) (lemmingDev; CI builds the LeeNX fork by default)
  and [Bluepad32](https://github.com/ricardoquesada/bluepad32) (Ricardo Quesada; the observer matrix's second host).

## [0.6.0] — 2026-11-10

### Added

- **Multi-slot flashing: fewer writes, less wear, fewer esptool sessions** (`docs/multislot-ota.md`). Every board's
  flash now holds four apps — the run's hil_runner profiles and the Bluepad32 observer — in OTA slots behind a shared
  table (`firmware/partitions/multislot.csv`, 4 × 960 KB), and `tester/flash.py` treats them as a cache: an app
  already in a slot is booted — over the firmware console (`BOOT <n>`, no esptool, no native-USB reset) when
  `--console-port` is given, else with an 8 KB otadata write — and a new one is written into the least recently
  used slot, just the app. A board on another layout is converted on first contact; `HIL_MULTISLOT=0` /
  `--no-multislot` keeps the legacy whole-bundle flash. Slots are trusted only after an on-chip digest.
- **New serial commands, both firmwares:** `SLOTS?` (running / next-boot slot, each slot's image SHA-256 and OTA
  state) and `BOOT <n> [WIPE]`. hil_runner replies `SLOTS …` / `OK`, the observer `HIL slots …` /
  `HIL ok boot <n>`. The observer now marks its image valid once Bluetooth is up, so the bootloader's rollback
  keeps a slot switched to.
- **Slot reporting.** The run summary has a *flash* column (slot + action, e.g. `slot 2 · switch (console)`) and a
  flash totals line; the matrix summary a *Slot* column per lane (from a new `slots=` field on the verdict lines)
  and its own totals. `flash.py` writes `$HIL_FLASH_RECORD` / appends `$HIL_FLASH_LOG` (JSON) and prints a
  `flash-slot:` line.
- **Reproducible images.** `builder/build.sh` sets `SOURCE_DATE_EPOCH` from the library / firmware commits, and the
  observer's version and bundle name follow its own source commit rather than the rig HEAD, so unchanged source
  builds a byte-identical image a slot already holds.
- `tester/slot.py` (list / verify / boot a board's slots over its console) and `builder/make_multislot.py` (compose
  a bundle with apps in fixed slots, with image, size and table checks).

### Fixed

- `tester/bp32_hil.py`: a console line torn by the observer's reset (`dpad=0x0ESP-ROM…`) no longer kills the reader
  thread (and with it every later check of the lane); a gamepad command with no reply is resent once, so a line
  dropped by a USB-UART bridge can't leave a button held.
- `tester/test.sh` exports `HIL_FLASH_LOG`, so conftest.py's own flash of the bundle is in the run's flash totals.

### Changed

- A multi-slot board always gets hil_runner's (Arduino-ESP32's) bootloader, also when an observer bundle converts
  it — under the observer build's, hil_runner's `SLOTS?` sees no slots — and `flash.py` rewrites a different one.
- `--wipe-settings` on a multi-slot board erases only the nvs partition (bonds), keeping the slot selection.
- `hil_runner`'s `ID?` `built=` is now the source commit time (reproducible), not the wall clock of the build.
- Observer bundle names end in the observer's source commit (`…-bp32obs-<bluepad32>-<observer src>`), not the rig
  HEAD.
- All partition tables live in `firmware/partitions/` (README there says who uses which): the multi-slot table, the
  observer's, and hil_runner's — Arduino-ESP32's `default.csv` / `default_8MB.csv` (S3), now pinned copies instead
  of an implicit core default. Every table is byte-identical to before.
- **hil_runner's PlatformIO platform is pinned** to the pioarduino release `55.03.312-1` (by commit, `2959e98`;
  Arduino-ESP32 3.3.12 / ESP-IDF 5.5.5 — the release's own 3.3.12 core + libs tarballs, where a develop commit such
  as the observer's `d41d838` fetches arduino-esp32 `master.zip`). It was an unpinned `espressif32`, and CI's `~/.platformio` cache (keyed on
  `firmware/platformio.ini`) had kept **Arduino-ESP32 2.0.17 / ESP-IDF 4.4.7** since 2026-10-05, so CI runs and the
  0.5.0 bundles were 2.0.17 builds while local builds were 3.x. CI and releases now build hil_runner on the 3.3.12
  core — expect bench timings to move. The pin also fixes the image size: a fresh unpinned install got the official
  platform (Espressif 32 8.0.0), whose hil_runner is ~881 KB, 92% of a 960 KB multi-slot slot; pinned it is ~634 KB.

## [0.5.0] — 2026-11-09

### Added

- **Rig health in the job summary.** `hil.yml` samples the tester host under the
  rig lock before the suite and after the observer matrix
  (`results/rig-health-{start,end}.json`), and `host/hil/healthsummary.py`
  renders them: uptime and boot time, `dwc_otg_hcd_urb_dequeue` timeouts since
  boot plus this run's delta, CPU temperature, load, throttling and
  undervoltage. A burst of at least `[rig] health_dwc_burst` in one run, a
  non-zero `get_throttled` or an undervoltage alarm becomes a warning. Tells
  "rig degraded since its last reboot" apart from a code failure without
  pulling the artifact. `hil.sysinfo --dynamic-only` (and so each bundle's
  `health-before/after-*.json`) now also records `sampled_at`, `uptime_s`,
  `boot_id` (a reboot between the samples is reported as one, not as a delta),
  `dwc_otg_warnings` and the tester's effective `dwc_otg_burst`.
- **Observer matrix names what failed.** A failed lane's verdict was only a
  count (`FAILED (1 failures of 46)`), and the check that failed was only in
  the lane log inside the `hil-results` artifact. `test-matrix.sh` now echoes
  the lane's failure lines (`FAIL <check>`, pytest's `FAILED`/`ERROR <id>`
  including collection errors, or a crash's final `SomeError: message`, e.g. a
  pairing that never resolved GATT) under its verdict in the step log, and
  `matrixsummary.py` adds a **Failures** section to the job summary. Lane logs
  are grepped with `-a`, so observer console noise (a NUL byte) can't make
  grep treat one as binary and print nothing.

### Fixed

- **CI only forwarded `HIL_LED_PIN_ESP32DEV`.** `hil.yml`'s build step mapped
  that one repo Variable/Secret, so `HIL_LED_PIN_ESP32C3` never reached
  `builder/build.sh`: the LED compiled out and `test_diagnostics` skipped with
  "HIL_LED_PIN not wired/configured for this board". The step now forwards
  `HIL_LED_PIN_<BOARD>` and `HIL_CONN_LED_PIN_<BOARD>` for every board in
  `hil_config.toml` (esp32dev, esp32dev2, esp32c3, esp32s3), so wiring an LED
  later only needs the Variable. Unset ones are no-ops.
- **`sinput_hil.py` driver button check flake.** Each press was read once after
  a fixed 400 ms, so one late press failed the whole 30-button check
  (`bit 10 (PRESS 5)->[]` on esp32c3, while the raw-report and reload-cycle
  checks in the same lane passed). Bits with an expected key -- the optional
  paddle/power/misc ones included, so a late one isn't recorded as an
  unmapped GAP -- now poll until it lands (up to 2 s), like the axis/IMU
  checks since 0.4.1; only touchpad 2's click, which must produce nothing,
  still waits out the 400 ms window.
- **`bp32_hil.py` observer command lost on the console.** `led 4` got no
  `HIL ok` within 3 s and the gamepad never saw it (still on LED 3), while
  every other command in the run went through: the observer's BTstack UART
  stdin lost the line. The Bluepad32 -> gamepad checks now resend a command
  once when the observer doesn't ack it, and print what the observer said
  instead. The observer reader keeps every line, not only `HIL ...` ones, so a
  garbled line shows up in that note.
- **`flash.py --wipe-settings` skipped the wipe on an unchanged board.** When
  the bundle was already on the chip, `flash.py` returned before the erase, so
  `test-matrix.sh`'s "wipe each board's settings on its first flash of the run"
  silently kept the bonds of whatever ran before (found while chasing BlueZ
  pairing failures that turned out to be a degraded rig -- a reboot fixed
  those). The wipe now happens either way; with the app already there only the bundle's images inside the
  settings region (otadata, the observer's blank NVS) are rewritten. The
  erased region now ends at the bundle's app when that comes first: the
  runner's app starts at 0x10000, inside the fixed 0x9000+0x9000, so every
  wipe used to erase (and need to rewrite) its first 8 KiB.

## [0.4.1] — 2026-11-02

### Fixed

- **`sinput_hil` driver axis/IMU checks poll until the value lands.** They read
  the evdev state once after a fixed 400 ms settle, so one late report on a slow
  link failed the check: the 2026-10-20 scheduled run's
  `obs-esp32s3-sinput-bluez-esp32dev` lane got `ABS_Z: got 0` while the raw
  hidraw check of the same report passed (esp32dev's ~49 ms interval, ~67 ms
  p99). `settle()` now takes an `until=` predicate and returns as soon as it
  holds, capped at 2 s for those checks: no slower when green. The button
  checks keep the fixed wait, since some expect no key at all.

## [0.4.0] — 2026-10-07

### Added

- **The observer matrix runs in CI** (`hil.yml`), after the suite and under the
  same rig lock: a quick matrix (one rotation, `sinput`, BlueZ + Bluepad32
  lanes) on every push and `repository_dispatch`, the full matrix (every
  rotation × `minimal maxfeat sinput`) on the weekly schedule, and a `matrix`
  dispatch input (`quick` / `full` / `none`). The build job builds the
  observers; a failed lane fails the job.
- **`host/hil/matrixsummary.py`**: the matrix verdicts and Bluepad32's gaps
  (inputs it doesn't expose) as Markdown, appended to CI's job summary.
- **`tester/sinput_hil.py --latency N`** (`host/hil/pathlatency.py`): times
  the same report on every input path at once -- hidraw and evdev, under
  hid-generic and under the `sinput` driver -- and writes
  `results/latency-<board>-sinput-*.json`. First result (esp32c3): evdev adds
  0.003-0.1 ms over hidraw, and the two drivers are within ~0.1 ms of each
  other, at ~4.7-4.9 ms p50.
- **`SerialDev.send()` / `reply()`**: `command()` split in two, for timing an
  effect without waiting on the reply.

### Changed

- **Everyday profiles are `minimal maxfeat sinput`** (`[builder].profiles`
  and CI pushes; `sinput` through the observer matrix). The weekly schedule
  adds `specials`; `default` and `maxbtn` are release-only. Releases still
  ship every profile, and RELEASE.md's validation dispatch names them all
  plus `matrix=full`. With CI no longer staging `default` bundles,
  `test-matrix.sh --restore` and `tester/bp32_swap.sh` need them built by
  hand on a CI-run rig.
- **CI builds the firmware and the observers in parallel.** `observer.yml` is
  now also a reusable workflow; `hil.yml` runs it as an `observers` job beside
  `build` (skipped when the matrix is off), and `release.yml` splits into
  `firmware` and `observers` jobs feeding `release`. The observers used to
  build after the firmware, holding the rig back ~5 min a run.
- **README covers the observer matrix**: a second host in the intro, the
  observer and matrix tools in the layout table, a new "Observer matrix
  (Bluepad32)" section (rotations, keeping a run clean, running it, gaps, the
  observer firmware, `esp32dev2`), the current per-profile CI schedule, and
  the corrected bench timing.
- **New bench snapshot** (`docs/bench/`, from the v0.4.0 validation run): the
  first timed from the serial write, every board solo. esp32s3 ~4.2-4.5 ms,
  esp32c3 ~8.0-8.5 ms, esp32dev ~17.7 ms (48.75 ms interval) button e2e p50,
  0 dropped; not comparable with earlier snapshots. The polling chart's red
  series is now "one report per interval", not a "ceiling" the esp32s3 beats.
- **Bench bar charts set their group labels at 45°** (`host/hil/charts.py`):
  15 horizontal `profile board` labels overlapped into an unreadable line.
  Each bar also carries a `<title>` with its value, a tooltip when the SVG is
  opened directly. The `docs/bench/` charts are re-rendered from the same v0.3.0
  data.
- **`scripts/release.sh` releases from `main` only**: it refuses another branch
  unless `--allow-branch` (or `RELEASE_ALLOW_BRANCH=1`), and a `main` that's
  behind the remote's. v0.3.0 and v0.3.1 were both cut on a feature branch,
  tagging a commit `main` didn't have. `RELEASE_BRANCH` names another release
  branch.

### Fixed

- **Bench latency timed from the serial reply.** `bench.py` (and
  `desktop/latency.py`) started the clock only after `SerialDev.command()`
  returned -- after the firmware's reply had crossed the serial bridge, and
  after a blocking `tcdrain`. The esp32c3's FTDI holds that reply up to 16 ms,
  so its benched ~17.8 ms (v0.3.0 snapshot) was mostly the bridge; timed from
  the write without the drain it measures ~7.5 ms. CH340 boards were much less
  affected. `e2e` is now from before the write, `ble` from after it; the
  v0.3.0 snapshot carries a correction until the next full bench.
- **`tester/test-matrix.sh` resets its observers at the end of a run.** The
  last observer stayed linked to its last gamepad, so whatever ran next shared
  that gamepad with it: a bench measured 18 ms instead of 4 ms on the esp32s3,
  and a gamepad held by an observer doesn't advertise for BlueZ.

## [0.3.1] — 2026-10-06

### Added

- **`firmware/observer/`**: the Bluepad32 observer firmware now lives in the
  rig repo, next to `hil_runner`. It comes from the Bluepad32 HIL rig's host
  firmware (leenx-foss/antBot-hil `host/`) minus NuS, OTA, the access gate and
  the OTA chord, which the observer never used; every `HIL ...` line and
  command `tester/bp32_hil.py` relies on is unchanged, as is the partition
  layout. Compared with the 0.3.0 observers it no longer enables Bluepad32's
  BLE service, ignores nameless devices until an address is allowed, escapes
  device names in its output, prints the features of the device that just
  became ready, and tracks the last printed state per device (cleared on
  connect and disconnect). Bluepad32 stays external: `[observer].bluepad32_dir`, as
  `[builder].lib_dir` is for the library.
- **`rig_sha` / `rig_describe` in every bundle manifest**: the rig commit the
  firmware source came from, next to the library's `lib_sha`.
- **`esp32dev2` board**: a second classic ESP32 DevKit (the rig's original
  esp32dev, onboard CP2102), with its own firmware envs so it advertises
  `HILpad esp32dev2`. Observer matrix only: it isn't in `[builder].boards` or
  the CI board lists.
- **`[matrix].boards`** (and `test-matrix.sh --boards`): the matrix's boards,
  3 or more, separate from the CI build list.
- **Releases ship the observer firmware**: `release.yml` builds the `bp32obs`
  bundles for the CI boards into `firmware-bundles/matrix/`, and `index.json`
  records the Bluepad32 commit under `bluepad32`. A new **`observer.yml`**
  workflow builds them on every push or PR that touches their sources and
  uploads them as the `observer-bundles` artifact.
- **`builder/fetch-bluepad32.sh`** checks out the pinned Bluepad32
  (`[observer].bluepad32_repo` @ `bluepad32_ref`, new keys) with its BTstack
  submodule and patches; `build-observers.sh` uses it when no
  `[observer].bluepad32_dir` is set.

### Changed

- **The observer builds against upstream Bluepad32 5.0.0-beta0**, the first
  release with the SInput parser (ricardoquesada/bluepad32#234), instead of
  the LeeNX/bluepad32 `feature/sinput` branch. Its `src/` is identical to the
  fork commit the 0.3.0 observer matrix ran with (`6f603c7`).
- **`firmware/observer` pins its pioarduino platform** to the commit the
  verified observers were built with, instead of the moving `#develop`.
- **`builder/build-observers.sh` builds `firmware/observer`**:
  `[observer].host_dir` and `HIL_OBSERVER` are gone. Observer bundles are
  named `<board>-bp32obs-<bluepad32 sha8>-<rig sha8>` and report the same in
  `version?`, so two builds from the same Bluepad32 commit can be told apart
  (`make_bundle.py --name-suffix`).
- **`tester/test-matrix.sh` runs on 3 or more boards**: each rotation uses the
  observer and the next two boards, and resets any other board first. That
  board is the previous observer, which would otherwise keep its allow filter
  and bonds and could take a gamepad another lane is pairing.
- **Board names match exactly** (`hil.names.name_matches`) in BlueZ pairing and
  evdev lookups: a substring test let `HILpad esp32dev` match
  `HILpad esp32dev2`.
- **`tester/test-matrix.sh` picks the most recently built bundle** (by mtime)
  rather than the last by name, which ends in a sha and says nothing about age.
- **`[rig].health_dwc_burst` defaults to 12** (was 5). A single board reset
  can leave a burst of 6–9 `dwc_otg` timeouts even through a UART bridge (the
  0.3.0 notes said ~2), and at 5 the guard kept aborting healthy runs; a real
  wedge is dozens.
- **README findings** follow the v0.3.0 bench snapshot (library 0.8.0's faster
  connection interval) instead of the v0.2.6 numbers.

## [0.3.0] — 2026-10-05

### Added

- **`sinput` profile** (`GamepadMode::SInput`, VID/PID `2E8A:10C6`, IMU + RGB
  on; needs a library with SInput mode) and its serial commands `MOTION`,
  `TOUCH`, `RUMBLE?`, `RGB?`, `PLED?`. `sinput` bundles go under
  `bundles/matrix/`, which `test-all.sh` skips.
- **`tester/sinput_hil.py`**: the `sinput` profile against `hid-generic`
  (raw hidraw) and the [linux-hid-sinput](https://github.com/LeeNX/linux-hid-sinput)
  kernel driver, switching drivers by module load/unload on a live connection
  (it waits for the HID device to bind first: on the esp32dev the device lands
  after pairing returns); `tester/bootstrap-sinput.sh` (root) sets up the
  hidraw rule, driver staging dir, `hil-sinput-driver` wrapper and sudoers rule
  (also in the `leenx-ansible` `hil` role, `hil_sinput_*`).
- **`maxfeat` profile**: max *features* rather than max buttons -- 16 buttons,
  1 hat, x/y/z/rx/ry/rz, accelerator + brake, home + back: what Bluepad32 maps
  from a generic gamepad. Golden descriptor `firmware/golden/maxfeat.hiddesc`.
- **`SIM <control> <int16>`** serial command and per-profile Simulation Controls
  / special-button subsets (`HIL_SIM_*`, `HIL_SP_*`); **`ADDR?`** reports the
  board's BLE address.
- **Bluepad32 as an observer**: `builder/build-observers.sh` builds
  `bundles/matrix/<board>-bp32obs-*` (the Bluepad32 HIL host firmware,
  leenx-foss/antBot-hil, `HIL_OBSERVER=1`; new `[observer]` config section);
  `tester/bp32_hil.py` checks what Bluepad32 parses (`sinput`, `minimal`,
  `maxbtn`, `maxfeat`; its expectations follow the parser Bluepad32 picks --
  Android for an unrecognised BLE gamepad -- and report unmapped inputs as GAPs).
  It holds the observer in reset (RTS -> EN) until it is listening; for a board
  whose console bridge has no RTS -> EN (the esp32c3's FTDI is TX/RX/GND only),
  `--bp32-reset-port` resets it through its native USB-Serial/JTAG instead.
- **`tester/test-matrix.sh`**: the observer matrix -- each rotation makes one
  board a Bluepad32 observer and the other two gamepads (one observed by BlueZ,
  one by Bluepad32), for `minimal`/`maxfeat`/`sinput`; serial flashing, USB
  health guards per step, `--lanes serial|parallel`, `--max-cells`. Boards stay
  on what they ran last (`--restore` puts every board back on `default`), so
  the next run or CI flashes only what differs; a board's settings region
  (bonds) is wiped only when it changes firmware family (hil_runner <->
  observer), so the observer's copy of a gamepad's bond stays valid across
  profiles; a failed flash stops the run. Verdict lines carry each lane's
  `VERSIONS` (kernel, `sinput` driver + package, firmware/library, BlueZ,
  Bluepad32 build). `tester/bp32_swap.sh` is the one-off version.
- `builder/make_bundle.py`: `--app-offset` and `--extra-image OFFSET:FILE`.
- **Rig-wide flash lock** in `tester/flash.py` (`$XDG_CACHE_HOME/esp32-hil/flash.lock`,
  or `$HIL_FLASH_LOCK`): flashes anywhere on the rig run one at a time. On the
  Raspberry Pi 3B+ every USB port and `eth0` share one `dwc_otg` controller, and
  parallel flashing wedged it (USB serial EIO/vanishing, Ethernet down) on
  2026-09-11 and 2026-10-04.
- **`hil.usbhealth`** (`python3 -m hil.usbhealth baseline|check [--ignore-dwc]`):
  a burst of new `dwc_otg_hcd_urb_dequeue` timeouts, a configured board's device
  node missing, or `eth0` without carrier = unhealthy. New `[rig]` config keys
  `health_iface` (default `eth0`) and `health_dwc_burst` (default 5).
- **`tester/bootstrap-watchdog.sh`** (root, optional): reboot the host when its
  USB wedges (STRIKES bad minutes, at most once per MIN_INTERVAL, log-only
  until `--arm`), plus the SoC hardware watchdog for hangs. The
  `leenx-ansible` `hil` role carries the same setup (`hil_usb_watchdog_*`).

### Changed

- **`tester/flash.py` leaves an unchanged board alone**: it first runs esptool
  `verify_flash` (an on-chip digest of each image region -- reads only) and
  skips the write when the bundle is already there; `--force` always writes.
  `--wipe-settings` erases the settings region (NVS/otadata/phy) before a real
  write, for a board changing role, and stops if that erase fails.
  `make_bundle.py --extra-image` images are marked `"verify": false` (e.g. a
  blank NVS the firmware writes to).
- **Releases ship `maxfeat` and `sinput` bundles** (`sinput` under
  `firmware-bundles/matrix/`, listed in `index.json`), and the weekly CI
  schedule adds `maxfeat` to `minimal`. The pre-release `hil.yml` dispatch
  covers the 5 suite profiles; `sinput` is validated by the observer matrix
  (see [RELEASE.md](RELEASE.md)).
- **`CONFIG?`** lists the specials a profile actually enables and adds a
  `sim=` field; the special-button tests sweep only the listed specials.
- **Flash the ESP32-S3 DevKitC-1 through its UART bridge**: the config
  template and README "ESP32-S3 dual-USB-C" now recommend leaving `flash_port`
  unset. Flashing over the native USB port gave bursts of 12-14 `dwc_otg`
  timeouts per flash on the 3B+; through the bridge, ~2. Unplug the unused
  native "USB" cable as well: it still re-enumerates on every reset.
- **REPRODUCE.md** covers the `sinput` bundles and the observer matrix,
  including the Bluepad32 and antBot-hil refs the observer firmware was built
  from (it isn't in the archive yet).

## [0.2.6] — 2026-09-18

### Added

- **`tester/rig-kill.sh`** — a single command to abort whatever's running on
  the rig, instead of hunting down a wedged `test-all.sh`/`ssh` tree by hand.
  It sends `SIGTERM` to the whole process group of the recorded
  `HIL_RUN_PID` (falling back to `SIGKILL` after 15s) — non-interactive
  shells run with job control off, so every `&` background job `test-all.sh`
  spawns (`--by-board` lanes, the live tail, pytest, esptool) shares that one
  process group rather than getting its own, so one signal reaches all of
  it. Also folds the killed run into `rig-status.json`'s `last` (`rc=143`/
  `137`) so a follow-up `rig-status.sh` reads clean instead of a stale
  `BUSY`/`DEAD`, and self-clears an already-dead holder's stale status
  without sending any signal. `host/hil/riglock.py` gained a `pid` command
  (the current busy holder's pid, or exit 1) so the shell side never has to
  parse `status`'s human-readable text.

- **Firmware/bundle mismatch detection** — `CONFIG?` gained a `libsha=` field
  (the ESP32-BLE-Gamepad commit the firmware was built against, `-D
  HIL_LIB_SHA` set by `builder/build.sh`). `conftest.py`'s `dut` fixture now
  requires an exact match against the flashed bundle's `manifest.json`
  `lib_sha`: same board, same profile, same layout can still be the *wrong
  build* (a flash that silently didn't take, or the wrong board wired to a
  port) — nothing previously caught that, so CI just kept retrying a bundle
  that could never pass. `--bench` runs (the weekly regression watch and
  RELEASE.md's pre-tag validation) fail fast with an unambiguous `MISMATCH`
  diagnostic and a dedicated exit code that tells `test-all.sh` not to retry
  at all (a reflash can't fix testing the wrong build); other runs
  (`--by-board`, everyday push/PR) log a `[dut] WARNING` and continue, since a
  transient bad flash there can still be fixed by the next retry's reflash.

### Changed

- **Configurable retry count + backoff** — `tester/test-all.sh` retried a
  failed bundle exactly once, with no pause. It now retries up to
  `$HIL_RETRY_COUNT` times (default 3, e.g. `HIL_RETRY_COUNT=0` for none),
  pausing `$HIL_RETRY_PAUSE` seconds before each attempt (default 15,
  doubling after every retry — 15s, 30s, 60s, ...); both are overridable and
  apply to phase 1 (`--by-board`'s flash+pair+smoke step) as well as the main
  suite. `--by-board`'s barrier/mutex timeout defaults
  (`$HIL_PHASE1_BARRIER_TIMEOUT`, `$HIL_PHASE1_MUTEX_TIMEOUT`) now scale with
  these knobs instead of assuming a single retry.

- **Live `--by-board` output** — each lane's output went only to
  `results/lane-<board>.log`, replayed in full after every lane finished; a
  caller streaming `test-all.sh`'s stdout (CI's "Flash + test on the tester"
  step, over ssh) sat silent for the whole ~12 min run. `test-all.sh` now
  also tails every lane file live as it runs (GNU tail's own `==> file <==`
  headers mark which lane a line came from), on top of — not instead of —
  the full per-lane replay at the end.

- **`rig-status.sh` shows how long the last run took** — the idle readout
  (`host/hil/riglock.py`) already tracked a finished run's `started`/
  `finished` timestamps but never showed the gap between them. It now prints
  a `took:` line (e.g. `took:    11m32s`, reusing the same `h/m/s` formatting
  as the busy-state elapsed time) — a quick reference for whether a run in
  progress is tracking normal or running long.

- **BT adapter restart on retry** — a solo/sequential `test-all.sh` retry
  (including `--bench`) now restarts BlueZ (`host/hil/bluetooth.py
  restart_adapter()`, now also reachable as `python -m hil.bluetooth
  restart-adapter`) before trying again, on top of the MCU reset a retry
  already gets for free (every retried bundle reflashes, and esptool resets
  the chip as part of that). `--by-board`'s parallel phase 2 deliberately
  skips this — it shares the one BT radio with other lanes' live connections,
  and restarting bluetoothd there would drop all of them (the contention bug
  PR #34 fixed); phase 1 is globally serialized, so it's safe there too.

- **Report shows wall time, not just test time** — `summarize.py`'s per-bundle
  time was pytest's own `<testsuite time>` only; flashing (runs before pytest
  even starts) and a retried attempt's wasted run (overwritten by the eventual
  pass, never in the final junit) were invisible, so a slow board's report row
  didn't explain where the extra time went. `test.sh` now times its own flash
  step and drops it (plus its pytest phase time) to a per-attempt sidecar on
  every attempt; `test-all.sh`'s `retry_run` folds those, and each retry's
  backoff sleep, into a `results/overhead-<board>-<profile>.txt` running total
  (`record_overhead`, alongside the existing `record_retry`). The bundle
  matrix gained a **wall time** column (test time + that overhead), "Test time
  per MCU" gained a matching wall-time column, and `test-all.sh` now passes
  its own batch wall clock to `summarize.py --run-seconds` for a footer
  comparing the two — a sanity check, not an identity: `--by-board`'s parallel
  lanes mean the bundle sum legitimately runs ahead of the batch total there.

### Fixed

- **Stale FAIL in the run report after a passing retry** — `results/run-verdicts.md`
  (what CI prints in the job summary) is append-only, so a bundle that failed
  its first attempt and then passed on retry left both a `FAIL` and a `PASS`
  line in the report — a real run with zero net failures still read as red at
  a glance. `test-all.sh` now drops the stale `FAIL` line(s) for a bundle once
  a retry of it succeeds, under a lock shared with `test.sh`'s own append so a
  `--by-board` lane's cleanup can't clobber a sibling lane's concurrently
  appended verdict line.

- **Orphaned `tail -f` on an interrupted `--by-board` run** — the live lane
  tail (above) was only stopped on the normal post-wait path; Ctrl-C locally
  or CI canceling the job skipped straight to `rig-lock.sh`'s `EXIT` trap,
  which releases the rig lock but doesn't know about the tail's pid, leaving
  it running as an orphan. `test-all.sh` now traps `INT`/`TERM` to stop the
  tail before exiting (the `EXIT` trap still runs afterward, so lock cleanup
  is unaffected).

## [0.2.5] — 2026-09-17

### Added

- **`docs/rig-build.md`** — photos of the reference rig and minimum specs to
  run multiple MCUs concurrently, measured on the live 3-board Raspberry Pi
  3B+ tester (CPU/RAM/temp/USB, via `free` and a `health-timeline-*.csv`
  sample from a real `--by-board` run — kernel thermal-zone temp, cpufreq,
  and the `rpi_volt` hwmon undervoltage alarm, not `vcgencmd`, which needs
  `sudo`/group access this tester user doesn't have; see
  `host/hil/sysinfo.py`).

- **Retry count in the report** — `tester/test-all.sh` now records how many
  extra attempts (beyond the first) each board/profile needed this run, in a
  `results/retries-<board>-<profile>.txt` sidecar (`record_retry()`), and
  `summarize.py`'s bundle matrix has a new `retries` column reading it. A
  retry's failed first attempt isn't in the final junit at all, so without
  this a board that ran noticeably longer than its neighbors gave no hint
  why — a flaky pairing or a dropped byte on the C3/S3 UART bridge (README
  "Rig note") looked identical to "just slower" in the report.

- **Inline benchmark charts + table into release notes** — `release.yml`'s
  release body now prepends the committed `docs/bench/` snapshot (table + up
  to 3 SVGs) via `gh release create --notes-file`, images embedded via
  `raw.githubusercontent.com` pinned to the release tag so they match
  exactly what was committed at that point. Falls back to a plain
  `--generate-notes` body if `docs/bench/bench-table.md` is missing/empty
  (e.g. the very first release). Each chart is linked only if that specific
  SVG actually exists — `host/hil/charts.py` can skip an individual chart
  when it has no data for it that sweep, independent of the table, so a
  snapshot missing one chart no longer ships a broken image link for the
  whole release.

### Fixed

- **`--by-board` false failure when a board has no port configured** — an
  unwired (`CHANGE-ME`) board's lane finishes its phase-1 SKIP almost
  instantly, then sat waiting at `round_barrier` for the real boards' actual
  flash+pair+smoke test; that wait used the same `HIL_PHASE1_BARRIER_TIMEOUT`
  (180s default) that real hardware can now legitimately exceed since the
  BLE pairing robustness fixes added real wall-clock time. The unwired
  board's lane would give up first and fail the whole run's exit code even
  when every wired board passed everything. `round_barrier` now waits only
  on boards that are actually present (`hil.detect --present`), and the
  default timeout is raised to 300s for headroom.

- **`--by-board` false failure from a flat barrier timeout on a multi-board
  rig** — phase1 (flash+pair+smoke) is a one-board-at-a-time global mutex,
  so the time a fast board waits at `round_barrier` for the round to clear
  scales with fleet size, and `phase1_turn`'s own built-in retry can double
  one board's turn on top of that. The 300s flat default above was only
  headroom for ~1-2 boards' worth of turns. Seen live on the 3-board rig:
  esp32c3 (first to arrive) timed out at 300s just 5s before esp32dev's
  retried phase1 (~180s vs ~85s normal) finished, failing the whole
  `--by-board` run's exit code despite 349 passed / 0 failed across every
  board. `round_barrier`'s default timeout now scales as 150s per synced
  board (300s floor), so a 3-board rig gets 450s of headroom; override with
  `HIL_PHASE1_BARRIER_TIMEOUT` still works as before.

- **CI build cache never actually hit** — the `.pio/build` cache step added
  for releases (0.2.4) cached the repo-root `.pio/build`, but
  `builder/build.sh` invokes PlatformIO with `-d firmware/`, so build
  artifacts land in `firmware/.pio/build` instead — the cache had never
  actually saved or restored anything since it was added (confirmed via a
  "Path Validation Error... no cache is being saved" in the Actions log).

## [0.2.4] — 2026-09-15

### Added

- **Desktop GATT reads via bleak** (`desktop/sdlgamepad.py` now reads Device Info,
  PnP ID, and Battery status from the gamepad's GATT characteristics via bleak,
  independent of HID Feature Reports; `desktop/tests/ -m hid` exercises both paths).

### Fixed

- **Recover from BLE pairing flakes** — `tester/test.sh` now disconnects and
  untrusts the device after each run to clear stale pairing state that can cause
  mid-suite reconnect failures.
- **BLE link stability between by-board phases** — phase-1 (flash+pair+smoke)
  was tearing down the BLE connection before phase-2 heavy tests; the link now
  stays up across the phase barrier on platforms that support re-connection
  without re-pairing.
- **ServicesResolved readiness** — `bluetooth.ensure_paired()` now waits for
  the D-Bus `ServicesResolved` flag (not just GATT characteristics available)
  before returning, blocking race where service discovery was incomplete.
- **test_ble_connects dependency chain** — test now depends on `bt_mac` fixture
  in addition to `connected_dut` to ensure BLE discovery completes before
  connection attempts.
- **CI cache handling for releases** — `hil.yml` now zeros the PlatformIO build
  cache on release runs to guarantee fresh builds, while preserving it on dev
  runs for faster iteration.

## [0.2.3] — 2026-09-13

### Added

- **Rig health/USB/BT logging + firmware `TEMP?`/LED diagnostics** — prompted
  by the 2026-09-11 rig crash investigation (dwc_otg USB bus timeouts during a
  simultaneous 3-board reconnect). `tester/rig-lock.sh` now runs a background
  sampler for the lock's whole lifetime (temp/freq/under-voltage/loadavg →
  `results/health-timeline-*.csv`); every `tester/test.sh` run snapshots
  sysinfo before/after and greps the journal for `dwc_otg`/`ftdi_sio`/
  `bluetoothd` activity, not just `--bench` runs. Firmware gained `TEMP?`
  (`temperatureRead()`, all 3 boards) and `LED ON|OFF` plus an automatic
  activity pulse, opt-in behind `-D HIL_LED_PIN=<gpio>`.
- **`HIL_CONN_LED_PIN`** — second opt-in status LED, steady on while
  BLE-connected (mirrors `CONN?`), threaded through the same config/env
  mechanism as `HIL_LED_PIN`. New `docs/rig-hardware.md`: parts list, resistor
  sizing, wiring diagram, per-board GPIO conflicts to avoid.
- **USB topology in every run's health snapshot** — `host/hil/sysinfo.py`
  captures `lsusb -t` so hub power/negotiated-speed questions don't need
  asking by hand when reviewing a CI run.
- **SDL/GameController-layer reporting** (`host/hil/sdlreport.py` on the rig,
  `desktop/sdlgamepad.py` gains `rumble()`) — prep for the SInput profile:
  what SDL/games actually see, not just raw HID bytes. Verified against real
  hardware on both testers; SDL on Linux inherits evdev's ceiling (22/64
  buttons, 2/8 axes on the default profile), rumble unsupported on either
  platform.
- `pytest.ini` streams fixture progress instead of capturing it, so
  long-running fixture setup is visible live under CI.

### Fixed

- **`tester/rig-lock.sh` exit trap silently overriding every nested
  `test.sh` exit code** — a long-standing bug where a failing test under the
  lock could still report success.
- Health-timeline sampler never actually ran under CI: `hil.yml`'s own raw
  `flock` pre-export of `HIL_RIG_LOCK_HELD` hit the re-entrant early-return
  before starting the sampler. The re-entrant path now also starts it, guarded
  so the 3 parallel `--by-board` lanes don't each spawn a redundant one.
- CI never forwarded `HIL_LED_PIN_<BOARD>` / `HIL_CONN_LED_PIN_<BOARD>` into
  the build job, so a repo Variable/Secret for either never reached
  `builder/build.sh`.
- `--by-board` lanes now serialize flash+pair+smoke across boards before
  parallelizing the heavy tests, fixing mid-suite pairing failures caused by
  simultaneous BLE pairing across lanes; a timed-out round barrier now fails
  closed instead of silently continuing, `--by-board` without `flock`
  available is now refused instead of silently skipping the phase-1 mutex,
  and stale phase-1 junit files are cleared before either `test-all.sh` path
  runs.
- `sdl_report` now skips (instead of failing) when SDL can't see the device,
  and the report is colorized.

## [0.2.2] — 2026-09-11

### Added

- **`tester/rig-status.sh -f` / `-v`** — follow the currently-running test's
  log instead of only the one-line verdict: all `results/lane-<board>.log`
  together under `--by-board`, or the one stamped `results/log-<board>-
  <profile>-<stamp>.txt` for a lone `tester/test.sh` run. Prints the last log's
  tail instead of blocking when the rig is idle.
- **`scripts/update-goldens.py`** — regenerate `firmware/golden/<profile>.hiddesc`
  after an intentional descriptor change: build, flash one board, read the
  descriptor over serial (`RMAP?` — no BLE, no Linux), write the golden, refusing
  any that overruns the 150-byte buffer. Runs on any dev box with PlatformIO + a
  wired board — closes the v0.2.1 gap where `specials` / `minimal` shipped
  without goldens.
- **`desktop/` behavioural tests — axes and hats** (`pytest -m sdl`,
  `test_axes.py` / `test_hats.py`): each firmware axis → the matching SDL axis,
  monotonic, −1/0/+1 endpoints; each firmware hat → all 8 directions on the
  matching SDL hat. macOS/SDL surfaces **all** hats (evdev only makes
  `ABS_HAT0`) but the library's reversed hat fields mean firmware hat `h` is SDL
  hat `n − h` — pinned. `sdlgamepad.wait_until()` polls SDL instead of a fixed
  sleep (macOS's BLE-HID tail is jittery).
- **`desktop/` latency sweep** (`pytest -m latency`, opt-in — a bare `pytest`
  run skips it): `TPRESS` on the serial channel, then time the blocking hidapi
  read of the resulting HID report. p50 / p90 / p99 for BLE-air and end-to-end,
  a dropped count, and the serial `ping` baseline. `--latency-n` (default 100),
  `--latency-json` writes `desktop/results/latency-*.json`. Host-side hidapi
  timestamps, so a few ms high and jittier than the rig's kernel-timestamped
  `--bench` numbers — for regression / same-box comparison.
- **`pair-assist.py --reconnect`** (macOS): `blueutil` Bluetooth power-cycle +
  reconnect, to refresh a stale bond / cached HID descriptor after a re-flash
  without touching System Settings. (The *first* pair still needs the GUI —
  blueutil can't scan for BLE.)
- **HIL run summary on the Actions run page.** `hil.yml` writes
  `host/hil/summarize.py results/junit-*.xml` to `$GITHUB_STEP_SUMMARY`: a
  board × profile matrix (with per-bundle test time), **test time per MCU**, a
  per-feature-area pass/fail/skip rollup across every bundle, failures inline
  (first line of the message), and only the skips that look like a real gap —
  routine "profile has no rz axis" skips are counted, not listed.
  `dorny/test-reporter` still creates the gating per-test check.
- **`docs/TODO.md`** — parking lot for coverage gaps (simulation controls,
  motion controls, rumble, player LED, NUS, SInput, TX power — none tested) and
  infra ideas. Nothing planned; pick one up only if the data's wanted.

### Changed

- `host/hil/summarize.py` rewritten to aggregate **multiple** junit files into
  one report (was one file → one `summary.md`, last-writer-wins under
  `--by-board`), and to report the pytest-phase time per bundle and per MCU.
  `tester/test-all.sh` regenerates `results/summary.md` from all lanes at the
  end of a run.
- **`lint.yml` gains a `desktop-collect` job** — imports and collects
  `desktop/` on Linux (no hardware). The desktop tester has no hardware CI, so
  this is the guard that a refactor of the shared `host/hil.*` helpers hasn't
  broken its imports or fixtures.
- **README "macOS as a tester" / "Cross-platform tester — TODO" sections
  replaced** by a single **"Desktop tester (macOS / Windows)"** section
  describing what `desktop/` actually is now (four test levels, all green on
  macOS; Windows not yet run) instead of the pre-`desktop/` scoping notes.

## [0.2.1] — 2026-09-09

### Added

- **`desktop/` — a macOS / Windows tester** for the portable slice of the rig,
  reusing `hil.serialdev` / `hil.hidraw` and `firmware/golden/` directly (not a
  fork). Three test levels, pytest markers:
  - `-m serial_only` — the `hil_runner` serial channel only, no BLE bond:
    descriptor generation (`RMAP?` vs golden), report sizing, DIS / PnP, the
    advertised name, protocol round-trips. Runs on macOS/Windows with just
    `pyserial`.
  - `-m sdl` — the DUT as an SDL joystick (`pygame`): button behaviour "as a
    game sees it", one code path for all three OSes, headless.
  - `-m hid` — raw HID input reports (`hidapi`): firmware + descriptor +
    transport, byte-level.
  - `pair-assist.py` — reads the board over serial and says which BLE entry to
    pair, clears stale bonds, waits on `CONN?`.
- **`local` firmware profile** (`HIL_PROFILE_LOCAL`, 4 btn / 1 hat / X-Y) —
  ad-hoc, for local developer testing. **Never built by CI or a release**
  (explicit profile lists; `hil_config.toml` notes it). Advertises as
  `HILdev <board>`, not `HILpad <board>`.
- **Serial protocol:** `NAME?` (advertised BLE name / `getDeviceName()`),
  `BONDS?` (stored-bond peer list), `CLEARBONDS` (`ble_store_clear()`).
- **`HIL_DEVICE_NAME`** build flag / `builder/build.sh --name` /
  `$HIL_DEVICE_NAME` / `hil_config` `[rig] local_device_name` — override the
  advertised BLE name (≤ 18 chars, or NimBLE drops the HID service UUID then the
  name from the legacy advertising packet).
- **`test_connection.py::test_advertised_name`** (+ the desktop `serial_only`
  equivalent) — asserts `NAME?` is *exactly* the name the harness discovers and
  bonds by, not just a sane-looking string. Expected value is the build-time
  override recorded in the bundle manifest, else `<HILpad|HILdev> <board>`.
- Bundle `manifest.json` carries **`device_name`** when the advertised name was
  overridden at build time (`builder/build.sh --name` etc.), so the tester can
  check the post-truncation result. Omitted when the firmware default is used.
  New `manifest` pytest fixture exposes the flashed bundle's manifest.

### Changed

- **`hil.yml` runs the parallel functional matrix by default.** Push,
  `repository_dispatch` (the library's correctness gate), and a plain
  `workflow_dispatch` now run `tester/test-all.sh --by-board` — ~3x faster,
  ~15 min instead of ~1 h. The
  sequential `--bench` latency/throughput sweep is no longer on every push: it
  runs on a weekly `schedule` (Mondays 02:00 UTC / 04:00 SAST) and on a
  `workflow_dispatch` with `bench: true`. Its gates are deliberately loose, so
  gating every push on it bought little. The remote heredoc falls back to a
  sequential functional run if the rig commit under test predates `--by-board`.
- **Compile profiles 6 → 4, and only 3 run on every push.** `signed-axes` and
  `reports` folded into **`specials`**, which is now the one "fragile surface"
  flash: 8 special (consumer/desktop) usages, signed axes (`test_ranges`
  negative rail), *and* the Output + Feature reports (`test_feature_report.py` /
  `test_output_report.py`). Trimmed to X/Y axes, no hat, to stay clear of the
  fixed 150-byte HID descriptor buffer. **`minimal`** is now 2 btn / X-Y (was
  1 / X) — purely the latency-curve low-end anchor, nothing depends on it, so it
  is the one CI profile left **off push/PR**: it builds only on the weekly
  `schedule` and at release.
  - push / PR / local `builder/build.sh` default: `default specials maxbtn`
  - weekly `schedule` + release: `+ minimal`, with `--bench`
  - rationale, per profile: `default` = what most people run;
    `specials` = the fragile, least-exercised surface; `maxbtn` = the largest
    layout the HID transport supports (128-button ceiling).
  Cuts a push matrix from 6 flashes/board to 3. `specials` loses its lone hat
  (`test_hats` real coverage is `default`'s 4). `local` dev profile unaffected.

### Removed

- `signed-axes` and `reports` compile profiles, their `platformio.ini` envs, and
  `firmware/golden/{signed-axes,reports}.hiddesc`. `firmware/golden/{minimal,
  specials}.hiddesc` dropped too — regenerate on the rig with
  `pytest --update-golden` and commit (both descriptors changed).

### Fixed

- Bundle staging no longer races the rig lock. `hil.yml` (and the library's
  `scripts/hil.sh`) rsync'd bundles straight to `~/hil-bundles` with `--delete`
  *before* acquiring the lock, so a concurrent CI + local run clobbered each
  other's bundles mid-flash. Callers now rsync to a staging dir and pass
  `HIL_BUNDLE_STAGE`; `tester/test-all.sh` swaps it into `~/hil-bundles`
  atomically once it holds the lock (`hil.yml` also swaps in its heredoc, so it
  works when the rig commit under test predates this).

## [0.2.0] — 2026-09-08

### Added

- **`tester/test-all.sh --by-board`** — run the boards as parallel lanes (one
  `pytest` per board, profiles sequential within a lane). On the 3-board rig the
  full 18-bundle functional matrix went ~35 min → **~12 min** (measured, all
  pass). Refuses `--bench` (the latency sweep stays sequential + solo — with
  peers connected `clean_rate` drops ~25%). Not wired into `hil.yml` yet — prove
  it on your rig first.

### Changed

- `conftest.py` serialises the two adapter-global operations across parallel
  per-board runs with an `fcntl.flock`: `state.json` writes, and pairing. The
  `BtCtl` session (one `bluetoothctl` agent) now lives entirely inside the pair
  lock — created, used, closed — so lanes never run two agents at once (a second
  agent made `bluetoothd` return `org.bluez.Error.InProgress`). `ensure_paired()`
  also drops a live link before `pair` and retries the pair+bond block 3x.
- `hil.bluetooth.BtCtl` is now a context manager (`with BtCtl() as c: ...`).

## [0.1.2] — 2026-09-07

### Added

- **Rig lock** (`tester/rig-lock.sh` + `host/hil/riglock.py`): one physical rig,
  so `run.sh` / `tester/test.sh` / `tester/test-all.sh` and CI take an `flock` on
  `~/.cache/esp32-hil/rig.lock` before touching it — a second run waits ~45 min
  then fails with the holder's identity. `tester/rig-status.sh` prints
  who / what / commit / CI-URL is running (or the last run's verdict).
- `tester/test-all.sh` — the per-bundle flash+test loop with one retry, lifted
  out of `hil.yml` so it's committed and runnable locally
  (`tester/rig-lock.sh -- tester/test-all.sh --bench`).
- `tester/test.sh` accepts `--wait <secs>` / `--no-wait` for the rig lock.
- **Focused HIL runs**: `hil.yml` `workflow_dispatch` gains `boards` / `profiles`
  / `test_filter` (a pytest `-k` expression) inputs — narrow the matrix and test
  selection to chase one red test in ~10 min instead of the full ~80. Locally:
  `HIL_TEST_FILTER=... tester/test-all.sh`.
- `--bench-quick` (with `--bench`) — a short sweep (n=40, 3 gap values, ~2 min
  vs ~6) for a fast check.
- Every bench result records how many BLE connections shared the adapter during
  the sweep — `adapter_links` / `adapter_link_macs`, surfaced as a **links**
  column in `bench-table.md` — so a number taken while another bond lingered
  isn't mistaken for a clean solo measurement.

### Fixed

- `tester/test.sh` writes `results/junit-<board>-<profile>.xml` (no timestamp),
  so a bundle's retry **overwrites** its failed first attempt. A flaky test that
  passed on retry was still reddening CI because `dorny/test-reporter` globbed
  the stale attempt-1 JUnit.
- `hil.latency.clean_rate()` re-measures a weak point on the flat part of the
  sweep once and keeps the better run; `test_clean_rate`'s slowest-point gate
  relaxed 0.95 → 0.90. Stops host-scheduling jitter at ~6 Hz from failing the
  bench.

## [0.1.1] — 2026-09-06

### Fixed

- `hil.yml` / `release.yml` resolve the library repo/ref from repo **variables**
  `HIL_LIB_REPO` / `HIL_LIB_REF` (else the built-in `LeeNX/ESP32-BLE-Gamepad` @
  `master`); explicit dispatch inputs still win. `hil_runner` needs the library's
  HID report-descriptor getters, which live on a fork branch not yet on `master`
  — **`v0.1.0`'s `release.yml` build failed against `master` and published no
  artifacts.** Set `HIL_LIB_REF` to the fork branch; drop it once merged.
- `CHANGELOG.md`: dropped a duplicate `## [0.1.0]` section and link ref (a
  pre-populated placeholder that collided with `scripts/release.sh`).

## [0.1.0] — 2026-09-05

First tagged rig. Baseline (predating this release): the builder/tester split,
`bootstrap-host.sh` + `bootstrap.sh`, the six compile profiles (`default`,
`signed-axes`, `specials`, `minimal`, `maxbtn`, `reports`), the BLE-HID + GATT +
descriptor + latency suite, and the Tailscale-based CI. Plus:

### Added

- `VERSION`, this changelog, `scripts/release.sh`, `.github/workflows/release.yml`
  and `RELEASE.md` — the rig now cuts versioned GitHub releases carrying a
  reproducible firmware-bundle set (`firmware-bundles/` + `golden/` + `index.json`)
  and a standalone copy of the test suite.
- `host/hil/detect.py` — reports which configured boards are physically
  present and `enabled`. `tester/test.sh` now **skips** (exit 0, `SKIP` verdict)
  a bundle whose board is absent or disabled instead of failing the run.
- `hil_config.toml`: `[board.<b>] enabled` (default `true`) — set `false` to keep
  a board in the build matrix but out of the flash/test loop.
- `host/hil/config.py --boards` lists the configured board names.
- `esp32s3` board: `[env:esp32s3*]` in `firmware/platformio.ini` (6 profiles,
  `esp32-s3-devkitc-1`) and `[board.esp32s3]` in `hil_config.toml`. Dual-USB-C S3
  boards (e.g. DevKitC-1) have the C3's UART-bridge fix built in — no external
  wiring — see README "ESP32-S3 dual-USB-C setup".
- **All three boards × all six profiles verified green on the reference rig**
  (Raspberry Pi 3B+), functional suite **and** `--bench`: flash → BLE pair →
  62-test suite + latency/throughput sweep over the real command channel
  (onboard CP2102 for esp32dev; external UART bridge on UART0 + native-USB
  `flash_port` for the C3/S3).
- `docs/bench/` — committed snapshot of the cross-board benchmark
  (`bench-table.md` + 3 SVGs). Button e2e p50 is a flat ~18.6 ms on every
  board/profile; conn interval 48.75 ms / MTU 255 everywhere; 0 dropped.

### Fixed

- `hidraw.find_node()` now matches the DUT by MAC (`HID_UNIQ`), not just the
  shared VID/PID — on a multi-board tester the descriptor / feature / output
  tests were reading a *different* bonded board's hidraw node.
- `SerialDev.command()` retries once on a timeout — the cheap C3/S3 external
  USB-UART bridges drop a byte occasionally under the `--bench` burst load
  (~1 run in 5 previously needed a manual retry). CI also retries a failed
  `--bench` run once.

### Changed

- CI (`.github/workflows/hil.yml`) builds the full `esp32dev` + `esp32c3` +
  `esp32s3` matrix; the tester runs only the boards it actually has wired
  (`esp32c3` / `esp32s3` ship with `port`/`flash_port` still `CHANGE-ME`, so
  they build here and skip on a tester until real ports are set — see README
  "ESP32-C3 serial bridge" / "ESP32-S3 dual-USB-C setup"). No board defaults to
  `enabled = false` any more.
- The `hil-test` job now `git fetch` + `git reset --hard`es the tester's checkout
  to the rig commit under test (was: `rsync` over it, which left the tester's
  `.git` drifting behind a working tree full of "modifications"). Only the
  gitignored `hil_config.local.toml` is preserved. `results/` is pulled back even
  when the suite fails.
- `hil.yml` / `release.yml` jobs are guarded: they always run in
  `LeeNX/ESP32-BLE-Gamepad-HIL`, and in a fork only when repo variable
  `HIL_RIG_ENABLED=true` is set — so a fork with no tester wired gets a clean
  skipped run, not a failure on the missing Tailscale secret.

[Unreleased]: https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/compare/v0.17.0...HEAD
[0.17.0]: https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/releases/tag/v0.17.0
[0.16.0]: https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/releases/tag/v0.16.0
[0.15.0]: https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/releases/tag/v0.15.0
[0.14.0]: https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/releases/tag/v0.14.0
[0.13.0]: https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/releases/tag/v0.13.0
[0.12.0]: https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/releases/tag/v0.12.0
[0.11.0]: https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/releases/tag/v0.11.0
[0.10.0]: https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/releases/tag/v0.10.0
[0.9.0]: https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/releases/tag/v0.9.0
[0.8.0]: https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/releases/tag/v0.8.0
[0.7.0]: https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/releases/tag/v0.7.0
[0.6.0]: https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/releases/tag/v0.6.0
[0.5.0]: https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/releases/tag/v0.5.0
[0.4.1]: https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/releases/tag/v0.4.1
[0.4.0]: https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/releases/tag/v0.4.0
[0.3.1]: https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/releases/tag/v0.3.1
[0.3.0]: https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/releases/tag/v0.3.0
[0.2.6]: https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/releases/tag/v0.2.6
[0.2.5]: https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/releases/tag/v0.2.5
[0.2.4]: https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/releases/tag/v0.2.4
[0.2.3]: https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/releases/tag/v0.2.3
[0.2.2]: https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/releases/tag/v0.2.2
[0.2.1]: https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/releases/tag/v0.2.1
[0.2.0]: https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/releases/tag/v0.2.0
[0.1.2]: https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/releases/tag/v0.1.2
[0.1.1]: https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/releases/tag/v0.1.1
[0.1.0]: https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/releases/tag/v0.1.0
