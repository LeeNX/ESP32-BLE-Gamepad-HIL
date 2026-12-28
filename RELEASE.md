# Rig release process

The rig is versioned independently of the ESP32-BLE-Gamepad library (see the
[CHANGELOG](CHANGELOG.md) intro for what a bump means). A release is a git tag, a
GitHub Release, and three attached tarballs:

- **`esp32-ble-gamepad-hil-firmware-vX.Y.Z.tar.gz`** — the full `board × profile`
  firmware-bundle set (prebuilt `.bin`s + manifests), the golden HID descriptors,
  and `index.json` (rig + library provenance). This is what lets anyone
  reproduce a run without the rig — see [REPRODUCE.md](REPRODUCE.md).
- **`esp32-ble-gamepad-hil-desktop-firmware-vX.Y.Z.tar.gz`** — the desktop bundles (`builder/build.sh --desktop`):
  `default`, `specials` and `sinput` for a board on someone's desk, with the C3 and S3 console on the chip's USB port
  ([docs/desktop/firmware.md](docs/desktop/firmware.md)). `desktop-firmware.yml` builds them against the same library
  commit. **The full validation doesn't cover them**: the rig's boards use the UART console.
- **`esp32-ble-gamepad-hil-suite-vX.Y.Z.tar.gz`** — a standalone copy of the
  pytest suite + `tester/` scripts.

## Cutting a release

1. Land everything for the release on `main`. Move the `## [Unreleased]` bullets
   in [CHANGELOG.md](CHANGELOG.md) into shape (the version's section opens the
   release notes, ahead of GitHub's auto-generated ones).
2. **Open the release pull request**, from a clean, up-to-date `main`:

   ```bash
   scripts/release.sh 0.2.0 --pr       # branch release-v0.2.0: bump VERSION, roll the changelog, commit, open the PR
   ```

   `main` only takes pull requests (see [Branch and tag rules](#branch-and-tag-rules)), so the release commit is
   one too. Merge it once `lint` passes and its review threads are resolved. Merge commits are the only method,
   so the "Release v0.2.0" commit lands on `main` as it is.
   `scripts/release.sh` refuses a dirty tree, a branch other than `main`, a `main` behind or ahead of the
   remote's, an existing tag or branch, and an empty `[Unreleased]` section.
3. **The full validation runs by itself.** The merge's push to `main` changes `VERSION`, so
   [`hil.yml`](.github/workflows/hil.yml) runs the release's full validation instead of the everyday set: every
   target and board, all six profiles with `--bench`, the full observer matrix, arm64 on `minimal maxfeat sinput`
   (see [CI](docs/ci.md)). It never reuses an earlier run. It takes the rig for **about 3 h**: build ~15 min, x64
   with bench ~1h50m (~6 min per board × profile), the full observer matrix ~20 min, arm64 ~35 min. Any idle soak
   gives the rig up when x64 starts. Don't merge code to `main` while it waits for the rig: the rig's queue keeps one
   waiting run, and a newer one cancels it.

   ```bash
   gh run list --workflow hil.yml --branch main --limit 3   # find it; then gh run watch <id>
   ```

   When every target passes and no board or profile was skipped, its **`full validation`** job succeeds: that's
   what step 4 checks for. A flaky
   failure: re-run the failed jobs (the `full validation` job re-runs with them). A real one: fix it through a pull
   request, then validate again with `gh workflow run hil.yml -f full=true` (the fix's own push runs only the
   everyday set). The job summary carries the matrix verdicts and Bluepad32's gaps. Then regenerate
   `docs/bench/bench-table.md` + SVGs from its `results/` if the numbers moved
   (see [`docs/bench/README.md`](docs/bench/README.md)) and land them in a docs pull request: docs don't take the
   validation away, and `release.yml` inlines whatever's committed at the tag straight into the release notes
   (table + charts), so a stale snapshot ships stale numbers.
4. **Tag `main`** once the full validation has passed:

   ```bash
   git switch main && git pull
   scripts/release.sh 0.2.0 --tag --push    # annotated tag v0.2.0 on main's head, pushed
   ```

   It checks that `VERSION` and the CHANGELOG are already at 0.2.0 and that `main` matches the remote's. It also
   needs a full validation (`scripts/validation-run.sh`: a `hil.yml` run whose `full validation` job passed) on a
   `main` commit that differs from the one being tagged only in docs, `*.md` and `VERSION`: a code change after the
   validation means validating again. It prints that run's URL. The Monday `schedule` runs the same full
   validation, so a week's run can cover the tag too, but the release pull request's own run is the one to wait
   for. `--skip-hil-check` tags without one, for an emergency only; say why in the release notes. Only admins can
   create a `v*` tag, and nobody can move or delete one.
5. Pushing the `v*` tag triggers [`.github/workflows/release.yml`](.github/workflows/release.yml):
   it checks `VERSION` matches the tag, builds the firmware matrix against the
   library (repo variable `HIL_LIB_REF`, else `master` — override with the
   `lib_ref` input on a manual re-run), runs `scripts/make-release-artifacts.sh`,
   and publishes the release with `--generate-notes`. A `-rcN` / `-beta` suffix
   marks it a prerelease. The notes open with the tag's `## [X.Y.Z]` CHANGELOG
   section (relative links pointed at the tag; a missing section is a warning),
   then "Tested on": where the full validation ran, from the run the tag step
   checks for (`--skip-hil-check`: the newest full validation behind the tag,
   and the notes list the files changed since). Each of its jobs' results
   artifacts names the BLE host it used and what passed there
   (`scripts/release-tested-on.py`): BlueZ on the rig, BlueZ on the remote
   arm64 host, Bluepad32 on the ESP32 observers. An expired or unreadable
   artifact drops its entry. Then the idle soak's totals since the
   previous `v*` tag (per board: time soaked, sessions, dropped events, link
   drops, reconnects, heap), read from the rig over the same Tailscale + ssh as
   `hil.yml` (`host/hil/soak.py report --since`). The section names where the
   soak ran: the timer's boards, profile, session length and the hosts it takes
   turns with (`SOAK_HOSTS`), and the tester's host line (hostname, arch and
   CPU, OS, kernel, BlueZ, Bluetooth adapter). Its Total line names the hosts
   whose sessions ran a cycle: the tester, the arm64 Pi when it took turns, and
   a desktop host (macOS or Windows) whose soak sessions the tester filed (`soak.py import`;
   the report names it on a "Desktop hosts" line, and the section says it
   soaked its own boards on its own Bluetooth, best effort).
   Then the desktop hosts' unattended suite runs since the previous tag, as
   they ship them to the rig (`host/hil/desktopruns.py report --since`, reading
   `/srv/hil-results` or repo variable `HIL_DESKTOP_RESULTS`): per host and
   board, the runs that reached the tests, passed or failed. Runs that found no
   board on the serial console, got no BLE link or ran no tests are listed as
   left out, not as failures: desktop runs are best effort. The rig's CI user
   needs read access to that folder. Then the bench snapshot. If the rig
   can't be reached, the soak and desktop sections are left out with a warning
   and the release still publishes. A manual re-run for a tag that already has a release
   only re-uploads the assets: the notes stay as they were.

   > `hil_runner` needs the library's HID report-descriptor getters, which are
   > on a fork branch until merged to `master`. Set repo variable `HIL_LIB_REF`
   > to that branch before the first release, and clear it once merged.

## Pre-release / dry run

```bash
scripts/release.sh 0.2.0 --dry-run           # show what step 1 would change
scripts/release.sh 0.2.0 --tag --dry-run     # check the tag's conditions (VERSION, the full validation) without tagging
scripts/validation-run.sh HEAD               # the full validation covering HEAD, if any (exit 1: none)
./run.sh --profiles default                  # build a bundle or two locally
scripts/make-release-artifacts.sh v0.2.0-test # assemble dist/ without tagging
```

## After the tag

The library's `release.yml` rebuilds the same firmware set from the rig ref
pinned in its `HIL_RIG_REF` repo variable and attaches it to the **library's**
GitHub Release too, so a library release carries the firmware it was validated
with. Bump `HIL_RIG_REF` to the new rig tag when you want the library to pick it
up.

## Branch and tag rules

Set on GitHub as repository rulesets (Settings → Rules). They hold for everyone; the two admin bypasses below are the only exceptions:

- **`main` (`Protect-Main`)**: changes only through a pull request, merged with a merge commit; `lint`'s
  `pre-commit` and `desktop-collect` must pass; every review thread (CodeRabbit, Vortex, Copilot, people) must be
  resolved; no force-push, no deletion. No approving review is required, since there's one maintainer. A PR needn't
  be up to date with `main` before merging: a merge that changes code runs HIL on `main` (below). An admin may bypass the rules
  only when merging a pull request (a stuck check, say), never to push to `main` directly.
- **HIL** doesn't run on pull requests: the rig is one shared resource. It runs on a push to `main` or to a `hil-*`
  branch (to try a change on the rig before it merges), unless every changed file is on `hil.yml`'s `paths-ignore`
  list (`*.md`, `docs/`, `desktop/`, the idle soak's and Pi storage's own files).
- **`v*` tags (`Protect-Release-Tags`)**: only admins create them (`scripts/release.sh --tag`); nobody updates or
  deletes one, so a published release always points at what was validated. An admin can still bypass this, for a
  broken tag that hasn't been published.
- Merged branches are deleted automatically.
