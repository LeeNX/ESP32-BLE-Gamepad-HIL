# Suite runs and soak sessions

The harness tests a board in two ways. A **suite run** asks "does every feature work right now?". A **soak session**
asks "does it keep working, hour after hour?". Both run on every kind of host: the Linux tester, a second BLE host
that takes turns with it ([remote-ble-host.md](remote-ble-host.md)), and a Mac ([desktop/README.md](../desktop/README.md)).

| | Suite run | Soak session |
|---|---|---|
| What it runs | the whole pytest suite once: HID layout, SDL, GATT, battery, reports, the profile's own checks | one short cycle, repeated about once a minute (every 15 s at the [harder levels](desktop/unattended.md#how-hard-a-soak-works-the-board), on a desktop and on the rig's own adapter) for the session: 60 min by default from `tester/soak-scheduler.sh` (`SOAK_RUN_MIN`), 15 from `tester/idle-soak.sh` run by hand (`--run-min`), 30 on a Mac (`--soak-min`) |
| Each test or cycle | pass, fail or skip, with the reason | paced button / axis / hat input timed to the host, a `STATS?` sample (heap, uptime, links), a battery level read back, the Output / Feature round trip on a profile that has them, an idle wait on the open link, and a kept-bond reconnect every few cycles where the host can do one |
| Result | JUnit XML, `observations.json`; on a Mac one line in `runs.jsonl` | `session.json` and `soak.csv` (a row per cycle), `summary.md`; filed into day records by `host/hil/soak.py` |
| Read as | pass / fail per test | trends: heap and lowest heap, latency p50 / p99, dropped events, link drops, reconnects, board temperature, the host's `bluetoothd` memory, card writes |
| Catches | a broken feature, a wrong layout, a failure that shows once in many runs | slow leaks, heap fragmentation, drift, reconnects that fail on the hundredth try, a board that restarts |
| Firmware | the rig flashes every profile × board in the run; a Mac uses what's on the board | one profile per session (the tester's `SOAK_PROFILE`; a Mac: what's on the board) |
| Pairing | pairs or mends the link as it starts | Linux: pairs as it starts if it must (a new or changed layout), then keeps the bond through the session's reconnects. Mac: needs the link already up, and never pairs |
| Gives way | holds the rig lock for the run | stops between cycles when a run asks for the rig (or, on a Mac, when someone uses it), and ends "preempted" |

## When each runs

| Host | Suite runs | Soak sessions |
|---|---|---|
| Linux tester | CI on every push and the release validation ([ci.md](ci.md)); `tester/test.sh` by hand | `hil-idle-soak.timer` while the rig is idle ([rig-setup.md](rig-setup.md)): `tester/soak-scheduler.sh` rotates the boards, one session each |
| Second BLE host | CI's arm64 lane | the same scheduler, taking turns with the tester (`SOAK_HOSTS`, `tester/remote-soak.sh`) |
| Mac | `desktop/unattended.py` from a launchd agent: every `--cooldown` hours per board (default 4), once the Mac has been idle 15 min | the same agent, between suite runs: every `--soak-gap` minutes per board (default 30), while the Mac is idle |

## How a Mac differs

- **No host-side disconnect.** macOS can't drop one BLE HID link short of Forget, so the Mac's kept-bond reconnect
  is dropped from the board's side (an `ALLOW` list that leaves the Mac out, then the board's own list back) and
  macOS brings the link back by itself. Linux hosts drop it themselves (BlueZ's `Disconnect`). Both keep the
  bond, but time different spans: the Mac from the accept list put back to the HID device open again, Linux from
  its connect (a few seconds after the drop) to the evdev node attached and the bond checked. Neither waits for
  input, so compare `reconnect_s` within one kind of host, not across them.
- **Best effort.** Sessions run only while the Mac sits idle, and stop when someone uses it, so a Mac's hours are
  fewer and more broken up than the tester's. `soak.py report` lists such hosts on a "Desktop hosts" line.

## Reading them together

A suite run that passes says the features worked at that moment. It doesn't say they keep working: a heap that
loses a few bytes an hour, or a reconnect that fails once in a hundred, passes every run. A soak's trends catch
those, but only over the inputs it cycles, so it can miss a feature that's broken outright. Read the suite's skips
too: a run whose tests all skip for want of a link or a device exits 0, and shows nothing.

`python3 host/hil/soak.py report [root] [--since DATE]` sums the soak sessions: totals, one line per host and per
board, and a row each. The release notes' soak section is built from it ([../RELEASE.md](../RELEASE.md)).
