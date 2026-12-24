#!/usr/bin/env python3
"""The release notes' "Tested on" section: where the release's full HIL validation ran, from its artifacts.

    scripts/release-tested-on.py --run-url URL --sha SHA [--x64 DIR] [--arm64 DIR] [--bp32 DIR]

Each DIR is that job's downloaded results artifact (hil-results, hil-results-arm64, hil-results-bp32). Reads the
BLE host each job used (host-env.json, as host/hil/hostsummary.py does for the job summaries) and that job's
verdicts: run-verdicts.md (x64 suite), arm64/remote-verdicts.md (remote host), matrix-verdicts.md (observer
matrix). A job whose directory is missing or empty is left out. Prints nothing (exit 0) if none has anything,
so release.yml can skip the section.

Stdlib only; imports host_line from host/hil/hostsummary.py by path.
"""

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "host" / "hil"))
from hostsummary import host_line  # noqa: E402


def _env(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def _host(env):
    """hostsummary's line, plus the CPU/board model when it says more than the arch (a Raspberry Pi's model)."""
    line = host_line(env)
    cpu = ((env or {}).get("static") or {}).get("cpu") or ""
    if line and cpu.startswith("Raspberry Pi"):
        line += f" · {cpu}"
    return line


def _lines(path):
    try:
        return Path(path).read_text(errors="replace").splitlines()
    except OSError:
        return []


def _n(n, word):
    return f"{n} {word}" + ("" if n == 1 else "s")


def _count(oks, total):
    if not total:
        return "none ran"
    return f"{oks}/{total} passed" if oks != total else f"all {total} passed"


def x64(d):
    """(platform, detail, host line, machines) for the rig's own suite runs, or None."""
    runs = [
        m.groups()
        for ln in _lines(d / "run-verdicts.md")
        if (m := re.match(r"-?\s*(PASS|FAIL|SKIP)\s+([\w-]+)/([\w-]+)", ln.strip()))
    ]
    host = _host(_env(d / "host-env.json"))
    if not runs and not host:
        return None
    # a SKIP (board not wired or disabled) never ran: it counts toward the grid, not toward what passed
    # one verdict per board/profile cell: a --by-board run writes a line per phase (and a failed attempt one each),
    # so the last non-SKIP line for the cell is its verdict
    ran = list({(b, p): v for v, b, p in runs if v != "SKIP"}.values())
    skipped = sorted({f"{b}/{p}" for v, b, p in runs if v == "SKIP"})
    boards = sorted({b for _, b, _ in runs})
    profiles = sorted({p for _, _, p in runs})
    oks = sum(v == "PASS" for v in ran)
    detail = (
        f"the suite on {_n(len(boards), 'board')} × {_n(len(profiles), 'profile')}, {_count(oks, len(ran))}"
        if runs
        else "no suite result (the job recorded its host, then stopped)"
    )
    if skipped:
        detail += f"; {len(skipped)} skipped ({', '.join(skipped)})"
    arch = (((_env(d / "host-env.json") or {}).get("static") or {}).get("arch")) or "x86_64"
    return f"BlueZ on {arch} Linux", detail, host, 1 if ran else 0


def arm64(d):
    """(platform, detail, host line, machines) for the remote host's suite + kept-bond reconnect rounds, or None."""
    d = d / "arm64" if (d / "arm64").is_dir() else d
    heads, verdicts, reconnects = [], [], []
    for ln in _lines(d / "remote-verdicts.md"):
        if ln.startswith("## "):
            heads.append(ln)
        elif m := re.match(r"(PASS|FAIL)\s+([\w-]+):", ln.strip()):
            verdicts.append(m.groups())
            # a profile that skips the reconnect loop (sinput) has no "reconnect n/m" on its verdict line
            if r := re.search(r"reconnect (\d+)/(\d+)", ln):
                reconnects.append((int(r.group(1)), int(r.group(2))))
    env = _env(d / "host-env.json")
    host = _host(env)
    if not verdicts and not host:
        return None
    prof = sorted({m.group(1) for h in heads if (m := re.search(r"profile=(\S+)", h))})
    oks = sum(v == "PASS" for v, _ in verdicts)
    # host details but no verdicts: the job got as far as recording its host, not to a result
    detail = (
        "the suite" if verdicts else "no suite result (the job recorded its host, then stopped)"
    )
    if prof and verdicts:
        detail += f" on `{'`, `'.join(prof)}`"
    if reconnects and verdicts:
        done, tried = sum(r[0] for r in reconnects), sum(r[1] for r in reconnects)
        detail += f" plus kept-bond reconnects ({done}/{tried} OK)"
    if verdicts:
        detail += f", {_n(len({b for _, b in verdicts}), 'board')}, {_count(oks, len(verdicts))}"
    arch = ((env or {}).get("static") or {}).get("arch") or "aarch64"
    return f"BlueZ on {arch} Linux", detail, host, 1 if verdicts else 0


def bp32(d, rig_listed=True):
    """[entries] for the observer matrix: (platform, detail, host line, machines) for its Bluepad32 lanes. Its BlueZ
    lanes run on the rig: a note on that entry when the x64 entry names the rig (rig_listed), else an entry of their
    own, so the rig is still counted as a host and a machine."""
    cells, skipped = [], []
    for ln in _lines(d / "matrix-verdicts.md"):
        if m := re.match(r"(PASS|FAIL|INFO) observer=(\S+) profile=(\S+) lane=(\S+)", ln):
            cells.append((*m.groups(), re.search(r"bluepad32=(\S+?)\]?(\s|$)", ln), ln))
        # a cell test-matrix.sh couldn't run at all (a missing bundle): none of its lanes ran
        elif m := re.match(r"SKIP ([\w-]+)/([\w-]+):", ln):
            skipped.append(m.groups())
    lanes = [c for c in cells if c[3] == "bp32"]
    # the rig's own lanes: BlueZ pass/fail cells, and SDL3 comparisons, which are INFO lines (gaps, not verdicts)
    bluez = [c for c in cells if c[3] == "bluez" and c[0] != "INFO"]
    rig_bluez = None
    if not rig_listed and bluez:
        n_ok = sum(c[0] == "PASS" for c in bluez)
        # the matrix job runs on the rig, and its artifact carries the rig's host-env.json too
        env = _env(d / "host-env.json")
        arch = ((env or {}).get("static") or {}).get("arch") or "x86_64"
        rig_bluez = (
            f"BlueZ on {arch} Linux",
            f"the observer matrix's {_n(len(bluez), 'BlueZ lane')} on the rig, {_count(n_ok, len(bluez))}",
            _host(env),
            1,
        )
    if not lanes and not skipped:
        return [rig_bluez] if rig_bluez else []
    # the hosts: observers that ran a lane; one whose every cell was skipped is only in the skipped detail
    observers = sorted({c[1] for c in lanes})
    profiles = sorted({c[2] for c in lanes})
    oks = sum(c[0] == "PASS" for c in lanes)
    # an SDL3 INFO line is a comparison only when it says SDL3 COMPARE; SKIP, ERROR or "no result" is an attempt
    sdl3 = [c for c in cells if c[3] == "sdl3" and "SDL3 COMPARE" in c[5]]
    sdl3_not = sum(c[3] == "sdl3" and "SDL3 COMPARE" not in c[5] for c in cells)
    version = next((c[4].group(1) for c in lanes if c[4]), None)
    who = f"each of {', '.join(observers)} in turn" if len(observers) > 1 else ", ".join(observers)
    detail = (
        f"the observer matrix: {who} as the host, on "
        f"`{'`, `'.join(profiles)}`: {_n(len(lanes), 'Bluepad32 lane')}, {_count(oks, len(lanes))}"
        if lanes
        else "the observer matrix: no Bluepad32 lane ran"
    )
    if skipped:
        names = ", ".join(f"{o}/{p}" for o, p in sorted(set(skipped)))
        detail += f"; {_n(len(set(skipped)), 'cell')} skipped ({names})"
    rig = []
    if bluez and rig_listed:
        rig.append(
            f"{_n(len(bluez), 'BlueZ lane')}, {_count(sum(c[0] == 'PASS' for c in bluez), len(bluez))}"
        )
    if sdl3:
        rig.append(_n(len(sdl3), "SDL3 comparison"))
    if sdl3_not:
        rig.append(f"{_n(sdl3_not, 'SDL3 comparison')} skipped or without a result")
    if rig:
        detail += f" (plus, on the rig: {'; '.join(rig)})"
    host = (
        f"Bluepad32 `{version}` on the ESP32 observers"
        if version
        else "Bluepad32 on the ESP32 observers"
    )
    return [("Bluepad32 on ESP32", detail, host, len(observers)), rig_bluez]


def render(run_url, sha, entries):
    entries = [e for e in entries if e]
    if not entries:
        return ""
    # a kind of host counts once something ran on it: an entry with no machine (no result, every cell skipped)
    # is still listed, for what it says, but not counted
    platforms = list(dict.fromkeys(p for p, _, _, n in entries if n))
    machines = sum(n for _, _, _, n in entries)
    # nothing ran anywhere (each job stopped after recording its host): no section, rather than "0 machines"
    if not machines:
        return ""
    run_id = run_url.rstrip("/").rsplit("/", 1)[-1]
    out = [
        "## Tested on",
        "",
        f"This release's full HIL validation, [run {run_id}]({run_url}) on `{sha[:7]}`, ran against "
        f"{_n(len(platforms), 'kind')} of BLE host on {_n(machines, 'machine')}:",
        "",
    ]
    for platform, detail, host, _ in entries:
        out.append(f"- **{platform}:** {detail}." + (f"  \n  {host}" if host else ""))
    return "\n".join(out) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--run-url", required=True)
    ap.add_argument("--sha", required=True)
    ap.add_argument("--x64", type=Path)
    ap.add_argument("--arm64", type=Path)
    ap.add_argument("--bp32", type=Path)
    a = ap.parse_args(argv)
    rig = x64(a.x64) if a.x64 else None
    entries = [rig, arm64(a.arm64) if a.arm64 else None]
    if a.bp32:
        # the rig is listed only if its entry ran something; an x64 entry with no result leaves it to the matrix
        obs, *rig_bluez = bp32(a.bp32, rig_listed=bool(rig and rig[3])) or [None]
        rig_bluez = [e for e in rig_bluez if e]
        if rig_bluez and rig:
            # one entry for the rig: its suite's missing result, then what the matrix ran on it
            p, matrix, host, n = rig_bluez[0]
            rig_bluez = [(p, f"{rig[1]}; {matrix}", rig[2] or host, n)]
            entries.remove(rig)
        # the rig first, as the x64 entry would be
        entries = [*rig_bluez, *entries, obs]
    sys.stdout.write(render(a.run_url, a.sha, entries))


if __name__ == "__main__":
    main()
