# Unattended runs and soak sessions

Part of the [desktop tester](../../desktop/README.md) docs. Commands run from `desktop/` unless a step says otherwise.

The goal is for a desktop host to run the suite, and soak sessions between, by itself while no one is using it.
So far that is the Mac: a launchd agent starts `unattended.py`. Set the Mac up first
([setup-macos.md](setup-macos.md), including its host checklist). Windows has no scheduler set up yet
([setup-windows.md](setup-windows.md)).

## How a run decides, and what it does

`unattended.py` is one run. The agent starts it every few minutes, and each start decides whether to run:

- **Skip** if another run holds the lock, if the last run started less than `--cooldown` hours ago (default 4), or
  if the keyboard, mouse or trackpad was used in the last `--idle` minutes (default 15, from `ioreg` `HIDIdleTime`).
- **Run:** it holds the Mac awake (`caffeinate -i`) and turns Bluetooth on. Then it brings the board's link up:
  `blueutil --connect` by name; if that fails, `pair-assist.py --auto` when the board has no bond. When the board
  still holds one, it may be a half bond: the board keeps keys the Mac has lost, and only forgetting and re-pairing
  mends it. blueutil can't tell that from a good pairing that's slow to come back, and Forget destroys a good one,
  so the run waits: when the last run on this port, with the same board, also ended with no link while bonded,
  this one runs `pair-assist.py --clear-bonds --forget --auto`. (`--clear-bonds` because, with no link, Forget can't
  make the board drop its side; a desktop board bonds with this Mac only.) `--forget` presses through System
  Settings, so it needs an unlocked screen; on a locked one the run still ends "no BLE link" and the next run tries
  again. A pair-assist that runs past 8 minutes is killed, so it can't hold the run lock. It then
  runs the suite with `--no-flash` and the board's own profile, with a 30-minute limit.
- **Results** go to `results/unattended/<UTC time>/`: `pytest.log`, `junit.xml` and `summary.json`.
  `results/unattended/latest` points at the newest run, and `results/unattended/runs.jsonl` gets one line per run.

```bash
.venv/bin/python unattended.py --port=/dev/cu.usbmodem11101 --dry-run   # would it run now?
.venv/bin/python unattended.py --port=/dev/cu.usbmodem11101 --force     # run now, ignoring idle and cooldown

unattended/install-agent.sh --port /dev/cu.usbmodem11101                # load the agent: every 15 min, 15 min idle, 4 h apart
unattended/install-agent.sh --port ... --unity-probe ~/UnityProbe.app   # with the -m unity lane
unattended/install-agent.sh --kick                                      # start a run now (the checks still apply)
unattended/install-agent.sh --kick --now                                # start a run now, skipping idle and cooldown once
unattended/install-agent.sh --status                                    # launchd's view and the last run
unattended/install-agent.sh --uninstall
```

The agent is `~/Library/LaunchAgents/local.esp32-ble-gamepad-hil.desktop.plist`, and it logs to
`~/Library/Logs/esp32-ble-gamepad-hil/agent.log`. It starts the venv Python directly, so macOS asks about, and
records grants for, that Python rather than a shell.

`--kick --now` runs under launchd, with the agent's grants and environment, while you're using the Mac. It leaves
`results/unattended/.force-<port name>` and the next start on that port takes it and runs as `--force`. A start
that finds another run holding the lock leaves the marker for the one after. Nothing needs focus: SDL, raw HID and
GATT read the gamepad whichever app is in front. The gamepad's button presses do reach the app in front, though, as
they would from any gamepad, and a first pairing still shows the "Connection Request" dialog. Settings in the plist become `HIL_PORT`, `HIL_UNITY_PROBE`,
`HIL_UNATTENDED_IDLE_MIN`, `HIL_UNATTENDED_COOLDOWN_H` and `HIL_UNATTENDED_MARKERS`.

## More than one board

Boards bonded to one Mac share the VID/PID, so the suite picks its board by the advertised name (`NAME?`): hidapi's
product string and SDL's joystick name both carry it. Give each board a name of its own: hil_runner's
`NAME <text>` stores one, no rebuild needed (e.g. a release bundle renamed `HILmac esp32dev`, so it doesn't clash
with the rig's `HILpad esp32dev` nearby). Then one agent per board:

```sh
unattended/install-agent.sh --board c3 --port /dev/cu.usbmodem11101 [--copy-to <host:dir>]
unattended/install-agent.sh --board esp32dev --port /dev/cu.usbserial-1130 [--copy-to <host:dir>]
unattended/install-agent.sh --board esp32dev --status     # --kick / --uninstall take --board too
```

They share the run lock, so runs take turns; the cooldown is per port, so one board's run doesn't hold the other's
back.

## Re-flashing a board on the Mac

Done this way on 2026-12-15 (esp32dev, `local` from v0.13.0). Commands run from `desktop/` unless a step says
otherwise. `<label>` is the agent's: `local.esp32-ble-gamepad-hil.desktop` for one installed without `--board`,
`local.esp32-ble-gamepad-hil.desktop.<board>` for one installed with it.

1. **Stop its agent**, so a run doesn't open the port mid-flash. Unload it and keep the plist:
   `launchctl bootout gui/$(id -u)/<label>`.
2. **Get a bundle.** A release has `default`, `maxbtn`, `maxfeat`, `minimal` and `specials` bundles, and `sinput`
   under `matrix/`, but no `local`. Download the firmware tarball and `SHA256SUMS`, then check the tarball:
   `grep firmware SHA256SUMS | shasum -a 256 -c -`. For `local` at a release, build it from the tag against the
   library commit in a release bundle's `manifest.json` (`lib_sha`): a worktree of each, a
   `hil_config.local.toml` in the rig worktree pointing `lib_dir` at the library one, then, from the rig
   worktree's root, `builder/build.sh --boards <board> --profiles local --name "<name>"`. On this Mac, tags
   before `8bc07be` need that commit's `build.sh` (idedata first), or the build loses its artifacts. A C3 on
   USB-C alone needs the USB-console flags ([hardware.md](hardware.md#a-c3-or-s3-on-its-usb-c-port)).
3. **Flash**: `.venv/bin/python ../tester/flash.py <bundle> --port <port>` (a C3 on its USB port:
   `--console-port <port>` too). Settings in NVS usually survive, so a board renamed with `NAME` keeps its name
   and its bond. Not when `flash.py` converts the board from another partition layout (it says `convert`), or
   with `--wipe-settings`: both write a blank NVS, so set the name again (`NAME <text>`) and pair again as for a
   new board. A release bundle on a fresh board advertises `HILpad <board>`, the rig's name, so rename it.
4. **Pair again if the HID layout changed** (another profile, or buttons/hats/axes moved). The Mac keeps the old
   HID descriptor, so SDL and hidapi see the old layout. With the board still bonded,
   `.venv/bin/python pair-assist.py --port=<port> --reconnect` is enough and needs no screen. If that doesn't
   take, or the Mac logs "Peer removed pairing information", use
   `.venv/bin/python pair-assist.py --port=<port> --forget --auto` (only for names starting with `HIL`; Forget
   any other by hand in System Settings ▸ Bluetooth, then `--auto`. Needs the Settings window on the current
   Space). Same layout: nothing to do, it reconnects by itself. After a fresh pair macOS can hold the bond yet make
   no HID device (seen with `sinput`): pair-assist then reconnects, up to 3 times, until `ioreg` lists the board,
   and exits 3 if it never does (4 if the reconnect couldn't run at all).
5. **Check**: `.venv/bin/pytest -m "sdl or hid" -rs --no-flash --profile=<profile> --port=<port> tests`. The SDL
   and hid tests check the button, hat and axis counts against the profile, but they skip when the board isn't
   linked or this Python lacks Input Monitoring. So read the skip reasons (`-rs`): skips for something the
   profile doesn't have are expected (Feature Report on most, hats on `minimal`, `specials` and `maxbtn`, axes
   on `maxbtn`); any other skip means fix the link or the grant and run it again before going on.
6. **Start the agent again**: `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/<label>.plist`, and
   `unattended/install-agent.sh [--board <board>] --kick --now` for a run straight away.

`--reconnect` turns the Mac's Bluetooth off and on, so every other board drops its link too and reconnects. Once,
after such a reconnect, the C3 on library `ee5245f` stopped advertising and its GATT tests failed until a `REBOOT`
([docs/TODO.md](../TODO.md), "Board stopped advertising while connected"). Run `-m gatt` on the other
boards afterwards too.

## Soak sessions between the suite runs

Between suite runs (every `--cooldown` hours per board), an idle Mac runs the rig's idle soak instead, with its own
Bluetooth as the BLE host. It's the same session as on the rig and the Pi (`host/hil/soakcycle.py`): cycles of
paced button / axis / hat input timed to the host, a `STATS?` sample (heap, uptime, link count), a battery level read
back over GATT, the Output / Feature report round trip on a profile that has them, and an idle wait on the open
link. It writes the same `session.json` and `soak.csv` ([docs/suite-vs-soak.md](../suite-vs-soak.md): how a
soak differs from a suite run). `desktop/soak/test_desktop_soak.py` is the desktop half (so far run on macOS only):

- input is read with hidapi, by the VID/PID the board's profile presents, so latencies are userspace reads, a few ms
  above the rig's evdev timestamps. The board's HID device is the one macOS made for its Bluetooth address
  (`ADDR?`; hidapi's macOS path names that IORegistry entry), at the start and after a reconnect alike, so another
  board with the same name is never taken for it; a board that gives no address isn't soaked;
- the **kept-bond reconnect** is dropped from the board's side: macOS can't drop a BLE HID link short of Forget
  (blueutil's `--disconnect` doesn't see BLE links), so the board gets an accept list that leaves the Mac out
  (`ALLOW`, which disconnects it and keeps the bond), then its own list back. macOS brings the bonded link back by
  itself: about 2 s to the HID device open again. A link that drops by itself is counted, and waited for too;
- `sinput` is read in SInput's own report layout (Input Report 0x01, button 1 at byte 3, the IMU timestamp that
  every report renews left out of the change check), not the library's (`CONFIG?`'s reportId 3), which would count
  every input as dropped. A board whose press doesn't read as button 1 down in its layout isn't soaked: the skip
  names the report IDs and bytes that did arrive (over both start-up presses);
- an axis or hat event is the change of that control's own bytes (the axis `CONFIG?` lists first, hat number
  `hats`), not any change in the report: in the library's layout worked out from `CONFIG?` and checked against
  `RSIZE?`, in SInput's from its fixed offsets. When the layout doesn't add up, any change counts, and
  `session.json`'s `hid.fields_why` says why;
- `session.json` adds `hid` (the device opened, the layout and report ID read, the press report seen at the start)
  and `input_diag` (per input kind: samples, drops, and for the drops the report IDs read meanwhile and the last
  report seen), and the soak runs with `-s`, so `pytest.log` has its `[soak]` lines (one per cycle, one per kind
  with drops).

A session needs the board on serial and its link already up; it doesn't pair or Forget (the suite runs do). It runs
`--soak-min` minutes (default 30; 0 turns soak sessions off), and a port waits `--soak-gap` minutes after its last
(default 30), so each board's agent gets a turn. It stops as soon as someone uses the keyboard, mouse or trackpad
(`HIL_SOAK_USER_IDLE_S`, default 30 s; the gamepad's own input doesn't count) and ends "preempted". Run one now with
`.venv/bin/python unattended.py --soak` (`HIL_SOAK_USER_IDLE_S=0` to keep it going while you're at the Mac).

### How hard a soak works the board

"Idle" is the computer, not the gamepad. The agent picks a level when a session starts, by the hour (local time):

| From | Level | Inputs in 30 min, up to | Cycle |
|---|---|---|---|
| 07:00 | `light` | 2,250 | 60 s |
| 18:00 | `medium` | 10,000 | 15 s |
| 21:00 | `busy` | 30,000 | 15 s |
| 23:00 | `peak` | 50,000 | 15 s |
| 02:00 | `busy` | 30,000 | 15 s |
| 05:00 | `medium` | 10,000 | 15 s |

- **Every fourth session on a board is light**, whatever the hour. Without that baseline, a problem that only shows at
  night could be the load or the time of day.
- The numbers are for a profile with a hat; one without sends fewer. Each input waits for the one before it, and a
  cycle stops sending after 10 s, so a host where input takes longer to arrive sends fewer at `peak`. `events` in
  `soak.csv` is what was sent.
- **Agents installed before 2026-12-30 send far fewer**: about 9,000 at `busy` and `peak` alike, 7,500 at `medium`.
  They were `Background` jobs, and macOS stretches those jobs' short waits by about 100 ms. Run `install-agent.sh` again
  with the same options to change that (`Interactive`). A run still starts only on an idle Mac. Don't compare response
  times across the change: on an S3 at `peak` the median went from 15.5 to 20.3 ms, with 4 times the inputs.
- A reconnect comes every fifth cycle at every level, so the 15 s levels do four times as many as `light`.
- `light` is the pace every soak ran at before the levels (2026-12-29): compare older sessions with that one.
- `session.json` and `summary.md` name the level, and `soak.py report` has a table per level.

### What a cycle moves

- **Timed part, always:** one input at a time, each waited for and timed: a button, then an axis, then a hat. Every
  cycle takes the next of each, so a session goes round all the controls it has time for. `soak.csv` has which ones
  (`button_id`, `axis_id`, `hat_id`), and `summary.md` names any that dropped an input or answered slower than the rest.
- **Play part, with `--play <seconds>`** (8 with `--watch`, else none; or `HIL_SOAK_PLAY_S`): the board moved like
  someone playing (`desktop/soakplay.py`): sticks in circles and figures of eight, buttons rolled and mashed, every hat
  round its eight directions. It streams, so it can't time each input the way the timed part does. It checks
  every one off against the reports that arrive instead: `play_missed` (never arrived), `play_extra` (a state nobody
  sent), `play_rest` (everything let go at the end) and the lag. The cycle gets that much longer, so the timed part
  stays the same. After each part every axis goes back to the middle, and SInput's triggers are let go.
- **Kept apart:** play inputs aren't in `events` or the drops, and `play_lag_p50` isn't comparable with `button_p50`.
  `soak.py report` has a table of its own for them.
- **The same play again:** `session.json` has `play_seed`. Set `HIL_SOAK_SEED` to it.

**A link has a limit.** On 2026-12-29 an esp32dev on `sinput`, on a 30 ms connection interval, missed 232 of 2,174 inputs
sent at 134 to 138 a second, and the rest arrived late. At 108 to 122 a second it missed none. So the play waits when 6
inputs are on their way. What to know about it:

- The interval is the Mac's choice and can change with a reconnect: the S3 went between 15 and 30 ms that way, and its
  lag between 22 and 30 ms. `soak.csv` has it per cycle (`peer_interval_ms`).
- It isn't known to be the esp32dev alone: the S3 missed nothing at 30 ms, but was never sent more than 126 a second.
- The USB-serial bridge caps how fast inputs can be sent (about 125 to 135 a second, one command each). It didn't lose
  these: the board answered every command.

### Changing the levels

`HIL_SOAK_LEVELS` changes the hours (`"7=light,22=peak"`: from 07:00 light, from 22:00 peak) or sets one level for all
day (`light`), and `HIL_SOAK_LIGHT_EVERY` how often a light one comes round (0: never). `install-agent.sh --soak-levels`
puts the first in the agent. For one session now: `.venv/bin/python unattended.py --soak --soak-level peak`. The levels
are in `host/hil/soaklevels.py`. The rig uses the same ones at its own hours (`SOAK_LEVELS`,
`tester/soak-scheduler.sh`). To watch the board meanwhile (`--watch`), see
[running.md](running.md#watch-a-board-in-a-browser).

Each session is a folder in `results/unattended/` (`<host>-<board name>-<UTC time>/`: `session.json`, `soak.csv`,
`summary.md`, `pytest.log`), shipped like a run once it has ended. It adds no line to `runs.jsonl`, which stays the
suite runs' record. One that ran no cycle (no link, a profile hidapi can't open) is removed, and one a killed run
left open is closed as killed at the next start. On the tester, `tester/soak-scheduler.sh` files the sessions that
arrive into the soak records (`host/hil/soak.py import`), under the Mac's host name and its boards' advertised
names (the Mac's boards are its own, not the rig's). `soak.py report` names it on a "Desktop hosts" line, and the
release notes' soak section counts it.

## What a run records, and where it goes

Each run writes `observations.json` beside `junit.xml` (`desktop/observe.py`; any run can, with
`--observations=<path>` or `$HIL_OBSERVATIONS`). It holds what the host showed, not only pass/fail:

- `host`: OS and build, machine model, the Bluetooth controller (chipset, firmware), Python and the input libraries'
  versions. No user names or addresses.
- `board`: hil_runner's `ID?`, `NAME?` and `CONFIG?`.
- `observations`: what the fixtures saw, recorded before any skip, for example `sdl.joysticks`, `sdl.hints`,
  `sdl.dut` (SDL's name, GUID and button / axis / hat counts), `hid.open`, `hid.reports_flow` and
  `gatt.device_info` (or why it timed out).
- `outcomes`: every test's result, with the skip or failure reason.

To collect results from several Macs in one place, set `HIL_RESULTS_COPY_TO` (an ssh `host:dir`, or a local dir).
After each run, `unattended.py` sends every run directory not yet sent to `<dir>/<host id>/` with rsync, plus
`runs.jsonl`. A run that couldn't go is sent with a later one, or at the next agent check. `HIL_RESULTS_COPY_KEY`
picks an ssh key; `HIL_RESULTS_HOST_ID` overrides the host's folder name. The destination is never stored in the
repo: give it to the agent with `install-agent.sh --copy-to <host:dir>` (it goes into the agent's plist), or send
what's waiting by hand with `HIL_RESULTS_COPY_TO=<host:dir> .venv/bin/python unattended.py --ship-only`.

Shipping runs nothing on the far end but rsync, so it works with a key that can do nothing else. Give the Mac its own
key and, on the receiving host, an account whose `authorized_keys` line pins it to write-only rsync into one
directory:

```text
restrict,command="/usr/bin/rrsync -wo -no-del /srv/hil-results/<this Mac>" ssh-ed25519 AAAA… <this Mac>: results
```

Then `--copy-to <account>@<host>:` (an empty dir: rrsync roots it in that directory) and `--copy-key <its private
key>`. The key can't open a shell, read anything back, or delete. `-wo` without `-no-overwrite`, because `runs.jsonl`
is sent again as it grows. A remote destination folder must already exist: rsync makes only the `<host id>` folder
inside it.

**Where there's no rsync (Windows), shipping is a tar stream through ssh.** `hostos.SHIP_METHOD` picks it
(`HIL_RESULTS_SHIP=rsync|tar` overrides): `unattended.py` packs each run directory, and then `runs.jsonl`, as a gzip tar
with Python's `tarfile` and runs `ssh <host> hil-receive 1 <host id>` with it on stdin. The far end's key line runs
[`tester/receive-results.py`](../../tester/receive-results.py) in place of rrsync:

```text
restrict,command="/usr/bin/python3 /usr/local/lib/hil-results/receive-results.py /srv/hil-results/<this PC>" ssh-ed25519 AAAA… <this PC>: results
```

It reads the request from `$SSH_ORIGINAL_COMMAND` and allows what rrsync did: plain files and directories into
`<dir>/<host id>/` only, no links or `..`, nothing through a symlink on disk, no reads back, no deletes. A file sent
again is replaced through a rename, times are kept, and files get the receiving account's umask mode, so the folder's
default ACL keeps its readers in. The key line picks the folder: `--copy-to`'s path part isn't used over ssh. A local
`--copy-to` runs the same script. Its tests run without hardware or ssh:
`python -m pytest -c tester/tests/pytest.ini tester/tests`.

**From the agent, shipping goes through a relay.** macOS's Local Network privacy refuses a LaunchAgent's Python any
connection to the LAN, and every process it starts (rsync, ssh), with `No route to host`. It never asks, and a
Homebrew Python's ad-hoc signature changes with each upgrade, so there's nothing to grant it. The same copy works
from a Terminal or VS Code shell, because there the terminal app holds the permission. Apple's own programs aren't
held back, so for a remote `--copy-to`, `install-agent.sh` also installs a ship relay: a second LaunchAgent
(`local.esp32-ble-gamepad-hil.desktop.ship-relay.<id>`, one per destination host and key) that runs only
`/bin/sh` and `/usr/bin/ssh -N -M`, a master connection to that host, kept up by launchd (restarted a minute after
it drops). The
board agent gets `HIL_RESULTS_SSH_RELAY` (the master's socket), and its rsync's ssh talks to that socket, not the
network. `install-agent.sh --status` says whether the relay is up; its log is
`~/Library/Logs/esp32-ble-gamepad-hil/ship-relay-<id>.log`. While it's down, the agent's copies fail and wait for a
later one, as with the host down. `--no-relay` leaves it out, for a destination that isn't on the local network. The
relay goes when the last agent that ships through it is uninstalled.

## Remote runs

Deferred. For now a desktop tester is driven **by hand** on the box itself (or
over plain `ssh` if you enable Remote Login / OpenSSH Server — it's just
`pytest` in a venv). A self-hosted CI runner or a tailnet SSH target like the
Pi rig is a later step, once the behavioural layer exists.
