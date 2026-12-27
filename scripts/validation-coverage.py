#!/usr/bin/env python3
"""Did a full HIL validation really test everything? Exit 0 only when each board x profile it needs has a PASS.

A green target isn't proof: tester/test.sh skips a board that isn't wired (exit 0), and tester/ci-arm64.sh tests the
boards it finds. That suits everyday runs, but a board that dropped off the rig would leave a hole in a release's
validation. So hil.yml's `full validation` job runs this over the targets' results artifacts before it marks the run:

  x64    run-verdicts.md           every board x profile (sinput is the matrix's: test-all.sh doesn't run it)
  bp32   matrix-verdicts.md        every board as the observer x minimal maxfeat sinput x both lanes
  arm64  arm64/remote-verdicts.md  every board x arm64 profile

The last verdict of a combination counts (a retry follows the failure). Prints a Markdown report. Exit 1: something
is missing or didn't pass, or a verdict file isn't there.
"""

import argparse
import re
import sys
from pathlib import Path

MATRIX_PROFILES = ("minimal", "maxfeat", "sinput")
MATRIX_LANES = ("bluez", "bp32")


def lines(path):
    try:
        return path.read_text(errors="replace").splitlines()
    except OSError:
        return []


def x64_verdicts(root):
    got = {}
    for line in lines(root / "run-verdicts.md"):
        if m := re.match(r"- (\w+)\s+([^\s/]+)/(\S+)", line):
            got[m[2], m[3]] = m[1]
    return got


def bp32_verdicts(root):
    got = {}
    for line in lines(root / "matrix-verdicts.md"):
        if m := re.match(r"(\w+) observer=(\S+) profile=(\S+) lane=(\S+)", line):
            got[m[2], m[3], m[4]] = m[1]
    return got


def arm64_verdicts(root):
    got, profile = {}, None
    for line in lines(root / "arm64" / "remote-verdicts.md"):
        if m := re.match(r"## remote .*\bprofile=(\S+)", line):
            profile = m[1]
        elif m := re.match(r"(PASS|FAIL|SKIP)\s+([^\s:]+):", line):
            got[m[2], profile] = m[1]
    return got


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--x64", type=Path, required=True, help="the hil-results artifact")
    ap.add_argument("--bp32", type=Path, required=True, help="the hil-results-bp32 artifact")
    ap.add_argument("--arm64", type=Path, required=True, help="the hil-results-arm64 artifact")
    ap.add_argument("--boards", required=True, help="space-separated")
    ap.add_argument("--profiles", required=True, help="x64's, space-separated")
    ap.add_argument("--arm64-profiles", required=True, help="space-separated")
    a = ap.parse_args()
    boards = a.boards.split()
    profiles = [p for p in a.profiles.split() if p != "sinput"]
    arm64_profiles = a.arm64_profiles.split()
    if not (boards and profiles and arm64_profiles):
        ap.error("--boards, --profiles and --arm64-profiles can't be empty")

    targets = [
        ("x64", x64_verdicts(a.x64), [(b, p) for b in boards for p in profiles]),
        (
            "bp32",
            bp32_verdicts(a.bp32),
            [(b, p, lane) for b in boards for p in MATRIX_PROFILES for lane in MATRIX_LANES],
        ),
        ("arm64", arm64_verdicts(a.arm64), [(b, p) for b in boards for p in arm64_profiles]),
    ]
    holes = []
    print("| target | passed | needed |\n|---|--:|--:|")
    for name, got, need in targets:
        bad = [(combo, got.get(combo, "not run")) for combo in need if got.get(combo) != "PASS"]
        holes += [f"- {name} `{'/'.join(combo)}`: {verdict}" for combo, verdict in bad]
        print(f"| {name} | {len(need) - len(bad)} | {len(need)} |")
    if holes:
        print("\nNot a full validation:\n\n" + "\n".join(holes))
    return 1 if holes else 0


if __name__ == "__main__":
    sys.exit(main())
