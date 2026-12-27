# CI

Part of the [ESP32-BLE-Gamepad HIL rig](../README.md) docs.

The workflows:

- **`.github/workflows/lint.yml`** — formatting + linting (ruff, shellcheck,
  markdownlint, taplo, actionlint) via `pre-commit`. Runs on every PR and push
  to `main`, no hardware. See [CONTRIBUTING.md](../CONTRIBUTING.md).
- **`.github/workflows/hil.yml`** — the hardware targets (x64 suite, bp32
  observer matrix, arm64 remote host), below.
- **`.github/workflows/observer.yml`** — builds the observer firmware on any
  PR or push to `main` touching it, and is the reusable workflow `hil.yml` and
  `release.yml` call to build it.
- **`.github/workflows/release.yml`** — a `v*` tag → the release (see
  [Releases](../README.md#releases)).

**Each change is tested once.** lint and observer run on the PR, not also on
the push to its branch (the same commit twice); HIL runs on the `hil-*` push,
as it doesn't run on PRs. The push to `main` that merges the PR then reuses
those runs: when the merge commit has the same tree as a parent that already
passed the workflow (a PR that was up to date with `main`, nearly every merge
here), `.github/actions/same-tree-run` finds that run, links it from the job
summary, and the jobs are skipped. HIL checks twice: in `plan` (a hit skips the
build too) and again in `hil-rig.yml` once the run holds the rig's group. A
merge usually lands while the branch's HIL run is still on the rig, and by the
time the main run gets the rig that run has finished. A merge that changed the files (`main` had
moved on) runs as usual, and so does any dispatch: run one by hand to force a
fresh run. For HIL the library is the one input that can differ: `master` may
have moved since the branch's run, and the library repo's
`repository_dispatch` covers that.

`.github/workflows/hil.yml` runs entirely on **GitHub-hosted runners** — no
self-hosted runner, no inbound ports on your network:

- **plan** — which **test targets** run, and the profiles to build for them.
  Push, schedule and `repository_dispatch` run all three; a `workflow_dispatch`
  picks any subset with `targets` (`x64 bp32 arm64`).
- **build** — `pip install platformio`, `builder/build.sh`, upload the bundles.
  All 3 boards (`esp32dev` + `esp32c3` + `esp32s3`) × every profile the
  selected targets need.
- **observers** — the Bluepad32 observer bundles, via `observer.yml`, **in
  parallel with build**: they share nothing, and building them after the
  firmware held the rig back ~5 min. Only when bp32 runs.
- **The three targets** (`.github/workflows/hil-rig.yml`, called by the
  `rig` job), one job each, one after another (they share the boards), each
  whatever the one before it concluded. Only `rig` holds the `hil-rig`
  concurrency group, so another run's plan, build and observers go ahead
  while one run is on the rig:

  | target | BLE central | what | check | artifact |
  |---|---|---|---|---|
  | **x64** | the rig (mimir: x86_64, Ubuntu, UB500) | the suite: `test-all.sh --by-board` (push) or `--bench` (the full validation); `minimal maxfeat sinput` on a push, all six in the full validation, or the `profiles` input | HIL x64 | `hil-results` |
  | **bp32** | each board in turn, as a Bluepad32 observer | the observer matrix, `tester/test-matrix.sh`: quick (1 rotation, sinput) or full (the full validation); dispatch `matrix` | (the job's exit code) | `hil-results-bp32`, `sinput-report.md` |
  | **arm64** | a Raspberry Pi 3B+ (arm64, Raspberry Pi OS, Broadcom) | `tester/ci-arm64.sh`: per board the suite + 3 fresh-pair / kept-bond-reconnect rounds; `maxfeat` on a push, `minimal maxfeat sinput` in the full validation, or `arm64_profiles` | HIL arm64 | `hil-results-arm64` |

  Each brings up an **ephemeral Tailscale node** for the job
  (`tailscale/github-action`), `rsync`s the bundles to the tester over the
  tailnet, `ssh`es in to **`git reset --hard`** the tester's own checkout to the
  rig commit under test (`git clean -ffdx` keeps only the gitignored
  `hil_config.local.toml`, so the checkout never drifts), runs under the rig
  lock, pulls `results/` back (even on failure), and writes its own job
  summary (`.github/actions/rig-session`). The arm64 job flashes on the rig, then
  the rig ssh's to the Pi with reverse forwards to the boards' consoles
  ([docs/remote-ble-host.md](remote-ble-host.md#the-ci-target)). arm64 is
  gates like x64 while the repo variable `HIL_ARM64_GATE` is `true` (it has
  been since 2026-12-17). Unset it and arm64 is report-only: its check goes
  red, the workflow doesn't.

Every section of a job summary ends in a 🔗 link to itself: click it and the
address bar holds a link to that section, to paste into an issue or a chat. The
ids carry the job's name, from `HIL_ANCHOR` (`host/hil/mdanchor.py`), because a
run page shows all three jobs' summaries: `#user-content-bp32-sdl3` is the
bp32 job's SDL3 section and `#user-content-x64-rig-health` x64's rig health.

Each target's job summary opens with its **BLE host** (`host/hil/hostsummary.py`:
host name, arch, distro, kernel, BlueZ, controller), and the arm64 one with the
per-board verdicts of each profile. The suites then get a rolled-up view
(`host/hil/summarize.py results/junit-*.xml`; arm64's includes one
`reconnect::round_N` case per round): a board × profile matrix with
per-bundle test time, **test time per MCU**, a per-feature-area
pass/fail/skip table across every bundle, failures inline, and the skips that
look like a real gap (missing golden, unreadable hidraw, absent dep) — the
routine "this profile has no rz axis" skips are counted, not listed. Times are
the pytest phase only (the flash + first pair, in `tester/test.sh`, aren't in
them). `dorny/test-reporter` still creates the per-test check that gates the job.
Below it, a **Rig health** block (`host/hil/healthsummary.py results/`) shows the
tester host at the start and end of the run: uptime and boot time, Bluetooth
controller hardware errors (`hciN: hardware error`, one per adapter wedge) since
boot with **+N this run**, CPU temperature and load. Any new BT hardware error in
a run is flagged: the adapter dropped every BLE link, so failures around then are
the tester's, not the firmware's. On a Raspberry Pi it also shows `dwc_otg`
dequeue timeouts (+N, flagged at `[rig] health_dwc_burst`), throttling and
undervoltage; elsewhere those rows are left out. The counts keep rising until the
next reboot, so "+N" is the number to compare between runs.

An **MCU health** table (`host/hil/mcustats.py results/`) follows: per board and
profile, the on-die temperature (first → max → last), the Bluetooth tasks' peak
CPU share, the lowest free heap and BLE-task stack, and the reset reason, from
`STATS?` samples taken when each pytest session opens the board, before every
test and at the end (`results/mcu-<board>-<profile>.csv`, plus a `TASKS?`
snapshot in `.tasks.txt`). Observer-matrix lanes add both boards' figures
(the observer under profile `bp32obs`). A board that restarted mid-session, or
whose last reset was a brownout, panic or watchdog, is flagged. Readings are for
trends: the classic esp32's sensor is uncalibrated. With `--bench`,
`test_mcu_thermal` adds a ramp (connected and quiet, then sending reports flat out,
then quiet again; `HIL_THERMAL_SECS` per phase, default 60, 20 with
`--bench-quick`) and the table shows the quiet and busy means.

**Two run modes.** Push, `repository_dispatch` (the library's correctness gate),
and a plain `workflow_dispatch` run `tester/test-all.sh --by-board` — the parallel
functional matrix, ~15 min. The sequential `--bench` latency/throughput sweep
(solo, ~6 min per board × profile: ~1h50m for all six) runs in the **full
validation** (below) and on a `workflow_dispatch` with `bench: true` — its gates
are loose, so gating every push on it wasn't worth the rig time. Regenerate
`docs/bench/bench-table.md` from a bench run's `results/` at release time (see
[RELEASE.md](../RELEASE.md)).

**The full validation** is the release's: all three targets on all three boards,
x64 with every profile and `--bench`, the full observer matrix, arm64 on
`minimal maxfeat sinput`, no test filter, the default library — about 3 h of rig
time. Three things run it, and `plan` sets the whole set for them:

- the **weekly `schedule`** (Mondays 02:17 UTC / 04:17 SAST; GitHub starts
  scheduled runs late under load, so expect it to land some hours after that),
  so `main` is checked end to end every week;
- a **push to `main` that changes `VERSION`**: the release pull request's merge
  (it never reuses an earlier run);
- a dispatch with **`full: true`** (`gh workflow run hil.yml -f full=true`). A
  dispatch whose other inputs add up to the set counts too.

When every target passes (arm64's session too, even with `HIL_ARM64_GATE` off),
the run's **`full validation`** job checks that every board and profile really
ran (`scripts/validation-coverage.py`: a target skips a board that isn't wired,
and still passes) and succeeds. That job is the mark
`scripts/validation-run.sh` looks for: `scripts/release.sh --tag` won't tag a
commit no full validation covers, and `release.yml`'s "Tested on" notes read
that run's artifacts. The plan's job summary says whether a run is one.

The `hil-rig` group keeps one waiting run, and a newer one cancels it: a push
to `main` while a full validation waits for the rig cancels the validation.
Hold merges until it's on the rig, or dispatch it again.

## Focused re-runs

`workflow_dispatch` (Actions tab → **HIL** → Run workflow) takes, besides
`lib_repo` / `lib_ref`:

| input | effect |
|---|---|
| `full` | the full validation (above), whatever the other inputs say but the library |
| `boards` | space-separated subset to build + test (blank = all three) |
| `profiles` | space-separated profile subset (blank = `minimal maxfeat sinput`; the full validation runs all six) |
| `test_filter` | a pytest `-k` expression, e.g. `feature_report` or `battery or descriptor` (blank = whole suite) |
| `bench` | run the sequential `--bench` sweep instead of the parallel functional matrix (~6 min per board × profile) |
| `matrix` | the observer matrix after the suite: `quick` (one rotation, `sinput`, ~5 min; the default), `full` (every rotation × `minimal maxfeat sinput`, ~20 min; the full validation), `none` |

Narrowing `boards` / `profiles` narrows the build matrix, and only the built
bundles are pushed, so the flash + test set shrinks with it. So
`boards=esp32s3`, `profiles=specials`, `test_filter=feature_report` flashes one
bundle and runs a handful of tests (~10 min) — the fast path for chasing a single
red test. Locally the same:
`HIL_TEST_FILTER='battery or descriptor' tester/test-all.sh`, or just
`tester/test.sh <bundle> -k battery`.

## Parallel functional runs (`--by-board`)

`tester/test-all.sh --by-board` runs one **lane per board** concurrently — each
lane flashes + tests its own profiles sequentially, but the boards overlap. On
the 3-board Raspberry Pi rig the old 18-bundle functional matrix ran in **~12 min**
(measured, `-k "buttons or descriptor"`) versus ~35 min sequential — about 3x,
bounded by the slowest board's lane. Every push now runs 2 suite profiles
(`minimal maxfeat`, 6 bundles), so it's quicker still, plus a quick observer
matrix for `sinput`.

Only the timing-insensitive checks parallelise. `--by-board` **refuses
`--bench`**: the latency / throughput sweep stays sequential and as close to solo
as possible (with peers connected `clean_rate` drops ~25% — the `bench-table.md`
**links** column flags it). Bench runs as its own pass — the full validation
and `workflow_dispatch -f bench=true` (see above).

Why it's safe: the boards have independent serial channels and evdev nodes, and
one BLE adapter carries three concurrent *functional* HID streams with zero
dropped events (a 25-iteration 3-board soak, ~3900 button cycles, was clean).
`conftest.py` serialises the two adapter-global operations with an `flock`:
`state.json` writes, and pairing — the `BtCtl` session (one `bluetoothctl` agent)
lives entirely inside the pair lock, so lanes never run two agents at once.

This is the default `hil.yml` path (push, `repository_dispatch`). Locally:
`tester/rig-lock.sh -- tester/test-all.sh --by-board`.

## Rig lock / status

One physical rig, so every run — CI **and** local (`run.sh`, `tester/test.sh`,
`tester/test-all.sh`) — takes an `flock` on
`~/.cache/esp32-hil/rig.lock` first. A second run **waits up to ~45 min**, then
fails with the current holder's identity (who / what / commit / CI run URL). CI
also keeps its `concurrency: hil-rig` group on the `rig` job (a cheap CI-vs-CI
guard); the lock is
what stops CI and a local run from stomping each other (the `git reset --hard` on
the tester checkout is the real hazard).

```sh
ssh <tester> ESP32-BLE-Gamepad-HIL/tester/rig-status.sh      # who/what is running now
ssh <tester> ESP32-BLE-Gamepad-HIL/tester/rig-status.sh -f   # + the live log (blocks; Ctrl-C to stop)
ssh <tester> ESP32-BLE-Gamepad-HIL/tester/rig-kill.sh        # abort whatever's running (asks first)
ssh <tester> ESP32-BLE-Gamepad-HIL/tester/rig-kill.sh -y     # same, no prompt (scripts)
tester/test.sh <bundle> --no-wait                          # fail immediately if busy
tester/test.sh <bundle> --wait 300                         # give up after 5 min
```

`-f` (or `-v`) tails whatever's actually growing: all `results/lane-<board>.log`
together under `--by-board`, or the one stamped `results/log-<board>-<profile>-
<stamp>.txt` for a lone `tester/test.sh` run. Rig idle — no run in progress —
just prints the last log's tail instead of blocking.

`rig-kill.sh` sends `SIGTERM` to the *whole process group* of the recorded
`HIL_RUN_PID` (falling back to `SIGKILL` after 15s) — non-interactive shells
run with job control off, so every `&` background job test-all.sh spawns
(`--by-board` lanes, the live tail, pytest, esptool) shares that one process
group rather than getting its own, so one signal reaches all of it. It also
folds the killed run into `rig-status.json`'s `last` (`rc=143`/`137`) so a
follow-up `rig-status.sh` reads clean instead of a stale `BUSY`/`DEAD`.

flock releases automatically when the holder dies — there's no stale lockfile. If
a holder wedged and `rig-status.sh` shows its pid `DEAD` (already dead, no live
process to signal), `rig-kill.sh` detects that and just clears the status; or
clear the lock directly with `rm ~/.cache/esp32-hil/rig.lock` (or `flock -u`).

## Which boards run

The build matrix is fixed, but a tester only flashes the boards it actually has.
`host/hil/detect.py` decides: a board runs when it's `enabled` (default true;
`[board.<b>] enabled = false` opts out), its `port` / `flash_port` are set (not
`CHANGE-ME`), and the device node exists. `tester/test.sh` **SKIPs** a bundle
whose board isn't present — a `SKIP` line in `results/run-verdicts.md`, exit 0,
not a failure. So `esp32c3` and `esp32s3` ship with their ports still
`CHANGE-ME` (build in CI, skip on a tester until you fill in a real board's —
see [ESP32-C3 serial bridge](boards.md#esp32-c3-serial-bridge) /
[ESP32-S3 dual-USB-C setup](boards.md#esp32-s3-dual-usb-c-setup)), and a newly-wired
board starts running with no CI change. All three are verified green on the
reference rig (an up-cycled 1-litre PC since 2026-11-11, a Raspberry Pi 3B+
before that — photos, specs, and why it moved: `docs/rig-build.md`).

```bash
PYTHONPATH=host python3 -m hil.detect            # table of present / absent + why
PYTHONPATH=host python3 -m hil.detect --json
```

The observer matrix has its own board list, `[matrix].boards` (3 or more), so a
board can join it without joining CI's build — the reference rig's `esp32dev2`
does exactly that (see [Observer matrix](observer-matrix.md)).

The tester is a plain **SSH target** on the tailnet, not a runner — nothing
untrusted executes on it directly, and its own `hil_config.local.toml` (real
serial ports) is never overwritten.

## Setup

1. **Tailscale on the tester**: `tester/bootstrap-host.sh` installs it; then
   `sudo tailscale up` (tag it, e.g. `--advertise-tags=tag:hil-rig`). Note its
   MagicDNS name.
2. **Tailscale ACL**: allow `tag:ci` → the tester on `tcp:22`, e.g.

   ```jsonc
   "acls": [
     { "action": "accept", "src": ["tag:ci"], "dst": ["tag:hil-rig:22"] }
   ],
   "tagOwners": { "tag:ci": ["autogroup:admin"], "tag:hil-rig": ["autogroup:admin"] }
   ```

3. **OAuth client** (Tailscale admin → Settings → OAuth clients): scope
   *Auth Keys* (write), tag `tag:ci`. → `TS_OAUTH_CLIENT_ID` / `TS_OAUTH_SECRET`.
4. **Repo secrets**: `TS_OAUTH_CLIENT_ID`, `TS_OAUTH_SECRET`, `HIL_TESTER_HOST`
   (the MagicDNS name), `HIL_TESTER_USER`, `HIL_TESTER_SSH_KEY` (a
   passphrase-less key in the tester user's `~/.ssh/authorized_keys`).
5. **Forks only** — set repo **variable** `HIL_RIG_ENABLED=true`. `hil.yml` /
   `release.yml` run unconditionally in `LeeNX/ESP32-BLE-Gamepad-HIL`; in a fork
   they skip until this is set, so a fork with no tester wired shows a clean
   skipped run rather than a red one on the missing Tailscale secret.
6. **Dispatch token** — this lives on the repo that *triggers* your rig, not the
   rig repo. See [The dispatch token](#the-dispatch-token) below.

### The dispatch token

`hil.yml` / `release.yml` here are driven by a `repository_dispatch` (or a manual
dispatch) from a **library** repo — a fork of `ESP32-BLE-Gamepad` running its
`.github/workflows/hil.yml`. That repo authenticates with a **`HIL_DISPATCH_TOKEN`**
secret it holds: a PAT for **your** rig repo with **Contents: write** (POST the
dispatch) + **Actions: read** (poll the run).

Create it — fine-grained PAT, by someone with write on the rig repo:

1. github.com → your avatar → **Settings** → **Developer settings** → **Personal
   access tokens** → **Fine-grained tokens** → **Generate new token**
2. **Resource owner**: your rig repo's owner (if an org, approve the token in its
   settings afterwards)
3. **Repository access** → *Only select repositories* → your
   `ESP32-BLE-Gamepad-HIL` fork
4. **Permissions → Repository permissions**: **Contents** → *Read and write*;
   **Actions** → *Read-only* (*Metadata: Read-only* is added automatically)
5. Set an **expiration** you'll rotate before — an expired token fails the
   library's dispatch step with `HIL_DISPATCH_TOKEN … is not set`
6. **Generate token**, copy it

Add it as an **Actions secret** named `HIL_DISPATCH_TOKEN` on the library repo
(its Settings → Secrets and variables → Actions → Secrets). Classic-PAT
alternative: **Generate new token (classic)** with the `repo` scope — broader
than needed; prefer fine-grained.

The library's `hil.yml` hardcodes the rig it dispatches to
(`RIG_REPO: LeeNX/ESP32-BLE-Gamepad-HIL`) — point that at your fork. `release.yml`'s
firmware-attach job already reads `vars.HIL_RIG_REPO` / `HIL_RIG_REF`.

**Which library ref gets built** — `hil.yml` and `release.yml` resolve it in this
order: an explicit `lib_repo` / `lib_ref` dispatch input → the
`repository_dispatch` payload (the library repo passes the ref under test) →
repo **variables** `HIL_LIB_REPO` / `HIL_LIB_REF` → the built-in
`LeeNX/ESP32-BLE-Gamepad` @ `master`. The variables are an escape hatch for
pinning a fork/branch — e.g. while a library change `hil_runner` needs is still
unmerged.

Triggers: push to `main` / `hil-*` (a merge whose tree the branch already
passed reuses that run, above), manual dispatch (with `lib_repo` / `lib_ref`
inputs), or `repository_dispatch` type `hil` from the library repo. A
`concurrency` group on the `rig` job serialises runs on the rig (there's one
physical rig). It keeps one waiting run: a newer one cancels it.

**Untrusted code**: the build job compiles whatever library ref it's handed and
the test job flashes it to hardware. Keep the triggers to same-repo pushes +
manual dispatch; don't run it automatically on PRs from forks.
