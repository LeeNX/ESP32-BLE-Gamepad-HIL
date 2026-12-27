#!/usr/bin/env python3
"""The desktop hosts' unattended runs, for the release notes: what desktop/unattended.py shipped.

    python3 host/hil/desktopruns.py report [ROOT] [--since ISO-TIME]

ROOT (default /srv/hil-results) holds what each desktop host ships: <account>/<host id>/runs.jsonl (one line per
run, summary.json's) and <account>/<host id>/<run>/observations.json (the host it ran on). Prints Markdown: a Total
line, then one section per host with a line per board.

Desktop runs are best effort, there for host variety, so a run counts only once it reached the tests: its board
answered on its console (serial today; NUS once the runner has one), the BLE link came up, and pytest collected
something. The others are listed apart, not as failures: no board on the port (unplugged), no BLE link (pairing,
macOS Bluetooth, a sleeping Mac: too many causes to call it the board's), no tests run (pytest rc 5).

A counted run passed (pytest rc 0), failed (rc 1: a test failed) or errored (any other end: interrupted, timed out,
internal error). Stdlib only: the release job pipes it to the tester's python3, as host/hil/soak.py.

Exits 3 if ROOT, or a host's folder in it, can't be read (a permissions gap reads as "no runs" otherwise).
"""

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

ROOT = "/srv/hil-results"
_COUNTS = re.compile(r"(\d+) (passed|failed|errors?|skipped|xfailed|xpassed)")


class Unreadable(Exception):
    pass


def _runs(path):
    """The file's runs; a line that doesn't parse is skipped. A file there but unreadable raises Unreadable: a
    permissions gap must not read as a host with no runs."""
    out = []
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError as e:
        raise Unreadable(f"can't read {path} ({e.strerror or e})") from e
    for ln in lines:
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        if isinstance(r, dict):
            out.append(r)
    return out


def classify(r):
    """'passed' | 'failed' | 'errored' (counted), or 'no board' | 'no link' | 'no tests' (left out). No pytest exit
    code at all is 'no tests': the run stopped after its link came up but before pytest (a pytest timeout has rc 2,
    which counts as errored)."""
    if not r.get("board"):
        return "no board"
    if r.get("link") in (None, "", "down"):
        return "no link"
    rc = r.get("pytest_rc")
    if rc is None or rc == 5:
        return "no tests"
    if rc == 0:
        return "passed"
    if rc == 1:
        return "failed"
    return "errored"


def _board(r):
    """(name, board type, profile) from the run's console ID line and advertised name."""
    ident = str(r.get("board") or "")
    b = re.search(r"board=(\S+)", ident)
    p = re.search(r"profile=(\S+)", ident)
    return (
        r.get("name") or (b.group(1) if b else "?"),
        b.group(1) if b else "?",
        (p.group(1) if p else None) or r.get("profile") or "?",
    )


def _run_name(r):
    """The run directory's own name. "dir" is the host's own path to it, so on Windows it has backslashes, which the
    tester's Path doesn't split on."""
    return re.split(r"[\\/]", str(r.get("dir") or "").rstrip("\\/"))[-1]


def _tests(r):
    counts = {}
    for n, kind in _COUNTS.findall(str(r.get("result") or "")):
        kind = "error" if kind.startswith("error") else kind
        counts[kind] = counts.get(kind, 0) + int(n)
    return counts


def _host_line(host_id, obs, sdl3=None):
    """host id · machine model · OS · Bluetooth chipset · SDL, from a run's observations.json "host". The SDL is
    pygame-ce's SDL2, for the SDL tests on the library's profiles; `sdl3` (a run's "host" libs, the newest run that
    has them) adds the SDL3 of the sdl3probe that tests/test_sinput.py tested `sinput` with, and the probe's release."""
    h = (obs or {}).get("host") or {}
    libs = h.get("libs") or {}
    sdl3 = sdl3 or {}
    sdl2 = f"SDL {libs['sdl']}" if libs.get("sdl") else ""
    if sdl2 and (libs.get("pygame-ce") or libs.get("pygame")):
        sdl2 += " (pygame-ce)" if libs.get("pygame-ce") else " (pygame)"
    probe = f"sdl3probe {sdl3['sdl3probe']}, `sinput`" if sdl3.get("sdl3probe") else "`sinput`"
    sdl3_part = f"SDL3 {sdl3['sdl3']} ({probe})" if sdl3.get("sdl3") else ""
    bt = (h.get("bluetooth") or {}).get("chipset")
    os_ = h.get("os")
    if os_ and h.get("os_build"):
        os_ += f" ({h['os_build']})"
    parts = [
        f"**{host_id}**",
        " ".join(x for x in (h.get("machine"), h.get("model")) if x),
        os_,
        f"Bluetooth {bt}" if bt else "",
        sdl2,
        sdl3_part,
    ]
    return " · ".join(p for p in parts if p)


def _when(s):
    """An ISO time as an aware datetime (UTC if it names no zone), or None."""
    try:
        t = dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def _n(n, word):
    return f"{n} {word}" + ("" if n == 1 else "s")


def _readable(d):
    return os.access(d, os.R_OK | os.X_OK)


def report(root, since=None):
    root = Path(root)
    if not root.is_dir() or not _readable(root):
        raise Unreadable(f"can't read {root}")
    shut = [d for d in [*root.iterdir(), *root.glob("*/*")] if d.is_dir() and not _readable(d)]
    if shut:
        raise Unreadable("can't read " + ", ".join(str(d) for d in sorted(shut)))
    after = _when(since) if since else None
    if since and not after:
        raise ValueError(f"--since {since!r} isn't an ISO time")
    hosts = []
    for f in sorted(root.glob("*/*/runs.jsonl")):
        # times compared as times: a tag's date carries its own zone, a run's is UTC
        runs = [r for r in _runs(f) if not after or ((t := _when(r.get("started"))) and t >= after)]
        if runs:
            hosts.append(
                (f.parent.name, f.parent, sorted(runs, key=lambda r: str(r.get("started") or "")))
            )
    title = "# Desktop runs" + (f" since {since}" if since else "")
    if not hosts:
        return f"{title}\n\nNo desktop runs.\n"

    total = {}
    for _, _, runs in hosts:
        for r in runs:
            k = classify(r)
            total[k] = total.get(k, 0) + 1
    counted = sum(total.get(k, 0) for k in ("passed", "failed", "errored"))
    # hosts and boards alike count once they have a counted run; a left-out-only host keeps its own section below
    counts = ("passed", "failed", "errored")
    live = [h for h, _, runs in hosts if any(classify(r) in counts for r in runs)]
    boards = {
        _board(r)[0]
        for _, _, runs in hosts
        for r in runs
        if classify(r) in ("passed", "failed", "errored")
    }
    tests = {}
    for _, _, runs in hosts:
        for r in runs:
            if classify(r) in ("passed", "failed", "errored"):
                for k, v in _tests(r).items():
                    tests[k] = tests.get(k, 0) + v
    left = [
        f"{total[k]} with {k} found" if k == "no board" else f"{total[k]} with {k}"
        for k in ("no board", "no link", "no tests")
        if total.get(k)
    ]
    line = (
        f"**Total:** {_n(counted, 'run')} counted on {_n(len(boards), 'board')} and {_n(len(live), 'host')}: "
        f"{total.get('passed', 0)} passed, {total.get('failed', 0)} with a failed test"
    )
    if total.get("errored"):
        line += f", {total['errored']} errored"
    if tests:
        line += f"; {tests.get('passed', 0)} tests passed, {tests.get('failed', 0) + tests.get('error', 0)} failed"
    if left:
        line += f". Left out: {', '.join(left)}"
    out = [title, "", line, ""]

    for host_id, d, runs in hosts:
        counted_runs = [r for r in runs if classify(r) in ("passed", "failed", "errored")]
        # the host as the newest counted run saw it (else the newest run): a Mac's OS moves between releases
        # SDL3 only from a run that tested `sinput`: the newest such one, which needn't be the newest run
        obs = sdl3 = None
        for r in reversed(counted_runs or runs):
            run_dir = d / _run_name(r)
            try:
                o = json.loads((run_dir / "observations.json").read_text())
            except (OSError, ValueError):
                continue
            obs = obs or o
            libs = ((o.get("host") or {}).get("libs") or {}) if isinstance(o, dict) else {}
            if libs.get("sdl3"):
                sdl3 = libs
                break
        out += [f"### {host_id}", "", f"> {_host_line(host_id, obs, sdl3)}", ""]
        # a run that found no board has no ID line: it goes under the board other runs on its port found
        on_port = {r.get("port"): _board(r)[:2] for r in runs if r.get("board")}
        per = {}
        for r in runs:
            key = (
                _board(r)[:2]
                if r.get("board")
                else on_port.get(r.get("port"), (str(r.get("port") or "?"), "?"))
            )
            per.setdefault(key, []).append(r)
        for (name, btype), rs in sorted(per.items()):
            c = {}
            for r in rs:
                k = classify(r)
                c[k] = c.get(k, 0) + 1
            n = sum(c.get(k, 0) for k in ("passed", "failed", "errored"))
            profiles = sorted({_board(r)[2] for r in rs if classify(r) in counts} - {"?"})
            inner = ([btype] if btype != "?" else []) + (
                [f"`{'`, `'.join(profiles)}`"] if profiles else []
            )
            text = f"- **{name}**" + (f" ({', '.join(inner)})" if inner else "")
            text += f": {_n(n, 'run')} counted"
            if n:
                text += f", {c.get('passed', 0)} passed"
                if c.get("failed"):
                    text += f", {c['failed']} with a failed test"
                if c.get("errored"):
                    text += f", {c['errored']} errored"
            gone = [f"{c[k]} {k}" for k in ("no board", "no link", "no tests") if c.get(k)]
            if gone:
                text += f"; left out: {', '.join(gone)}"
            out.append(text)
        out.append("")
    return "\n".join(out).rstrip("\n") + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    rp = sub.add_parser("report", help="Markdown summary of the desktop runs")
    rp.add_argument("root", nargs="?", default=ROOT)
    rp.add_argument("--since", help="only runs started at or after this ISO time (a tag's date)")
    a = ap.parse_args(argv)
    if a.since and not _when(a.since):
        ap.error(f"--since {a.since!r} isn't an ISO time (for example 2026-12-23T13:23:01+02:00)")
    try:
        sys.stdout.write(report(a.root, a.since))
    except Unreadable as e:
        print(
            f"desktopruns: {e} (this user needs read access to the shipped results)",
            file=sys.stderr,
        )
        sys.exit(3)


if __name__ == "__main__":
    main()
