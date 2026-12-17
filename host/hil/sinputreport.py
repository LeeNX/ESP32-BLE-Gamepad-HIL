"""The SInput report: one Markdown file per observer-matrix run, uploaded on its own (unzipped) so the job summary
can link to it.

    python3 host/hil/sinputreport.py results/ > sinput-report.md

For each sinput BlueZ lane of the last run in results/matrix-verdicts.md: tester/sdl3_compare.py's report
(results/matrix/sdl3-compare-<observer>-<gamepad>.json) with every gap grouped by path and by the KNOWN reason that
explains it, so what each path still lacks (evdev@sinput's list is what SDL's evdev backend would need) reads in one
place, then its path table; and tester/sinput_hil.py's GAP lines from that lane's log. Report-only, like both scripts.
Exits 2 if the run had no sinput lane.
"""

import json
import os
import pathlib
import re
import sys

try:
    from hil import sdl3probe
    from hil.matrixsummary import _SDL3, last_run
except ImportError:  # run as a script (hil.yml: python3 host/hil/sinputreport.py results/)
    import sdl3probe
    from matrixsummary import _SDL3, last_run

_LANE = re.compile(
    r"^(PASS|FAIL) observer=(?P<obs>\S+) profile=sinput lane=bluez gamepad=(?P<pad>\S+) "
)
_STALE = "(dropped from KNOWN)"  # the run flagged it known; this checkout's KNOWN no longer has it
_MARK = {(True, False): "✓", (True, True): "!", (False, True): "~", (False, False): "✗"}


def _repo_link(path):
    """`path` as a link to this commit's copy on GitHub when run in Actions, else plain code."""
    server, repo, sha = (
        os.environ.get(k) for k in ("GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_SHA")
    )
    return (
        f"[`{path}`]({server}/{repo}/blob/{sha}/{path})" if server and repo and sha else f"`{path}`"
    )


def _lib(report):
    """The run's library commit, from its versions line (fw=sinput/<libsha>), or None."""
    m = re.search(r"\bfw=\w+/([0-9a-f]{7,40})\b", report.get("versions", ""))
    return m[1] if m else None


def _known_now(r, lib):
    """(known, reason) for a check record, as this checkout's KNOWN sees it for the run's library lib. A gap the run
    saved as known that only an OLDER_LIBRARY entry matches, whose fix lib has, is new (the run couldn't tell its
    library apart); one no entry matches any more is known, as _STALE."""
    if not r["known"]:
        return False, None
    detail = None if r["ok"] else r["detail"]
    why = sdl3probe.known(r["path"], r["check"], detail, lib)
    if why:
        return True, why
    if sdl3probe.known(r["path"], r["check"], detail) is not None:
        return False, None  # an OLDER_LIBRARY entry, and lib has its fix
    return True, _STALE


def gaps_by_path(checks, lib=None):
    """{path: (n checks, [(mark, reason or None, [(check, detail)])])}: each path's gaps (~ known, ✗ new) and
    known gaps that now match (!), grouped by reason, in check order. A new gap has no reason: one group each.
    lib: the run's library commit, for KNOWN's OLDER_LIBRARY entries."""
    out = {}
    for r in checks:
        n, groups = out.setdefault(r["path"], [0, []])
        out[r["path"]][0] = n + 1
        known, why = _known_now(r, lib)
        mark = _MARK[(bool(r["ok"]), known)]
        if mark == "✓":
            continue
        for g in groups:
            if mark != "✗" and g[0] == mark and g[1] == why:
                g[2].append((r["check"], r["detail"]))
                break
        else:
            groups.append((mark, why, [(r["check"], r["detail"])]))
    return {p: (n, groups) for p, (n, groups) in out.items()}


def table(report):
    """The path table, rebuilt from the report's checks: the lane log's marks, except a gap only an OLDER_LIBRARY
    entry explained when the run couldn't tell its library apart, and whose fix that library has: new (✗)."""
    paths = list(report["paths"])
    lib = _lib(report)
    cell = {(r["path"], r["check"]): r for r in report["checks"]}
    out = ["| check | " + " | ".join(paths) + " |", "|---|" + "---|" * len(paths)]
    for c in dict.fromkeys(r["check"] for r in report["checks"]):
        marks = [
            _MARK[(bool(r["ok"]), _known_now(r, lib)[0])] if (r := cell.get((p, c))) else ""
            for p in paths
        ]
        out.append(f"| {c} | " + " | ".join(marks) + " |")
    return out


def sdl3_section(report):
    out = [f"`{report['summary']}`", "", f"Versions: `{report['versions']}`", ""]
    if report.get("restore_error"):
        out += [f"> ⚠️ rig restore failed: {report['restore_error']}", ""]
    out += ["### Gaps by path", ""]
    for path, (n, groups) in gaps_by_path(report["checks"], _lib(report)).items():
        gaps = sum(len(g[2]) for g in groups if g[0] in "~✗")
        if not groups:
            out += [f"**{path}**: all {n} checks match.", ""]
            continue
        out += [f"**{path}**: {gaps} of {n} checks are gaps.", ""]
        for mark, why, items in groups:
            checks = ", ".join(f"`{c}`" for c, _ in items)
            if mark == "✗":
                out.append(f"- ✗ **new** {checks}: {items[0][1]}")
            elif why == _STALE:
                out.append(
                    f"- {mark} {checks}: known at run time, but that KNOWN entry is gone now"
                )
            elif mark == "!":
                out.append(f"- ! now matches, but KNOWN says: {why} ({checks})")
            else:
                out.append(f"- ~ {why} ({checks})")
        out.append("")
    out += ["### Path table", "", "✓ match, ✗ gap, ~ known gap, ! known gap that now matches", ""]
    return out + table(report) + [""]


def driver_section(log):
    """tester/sinput_hil.py's GAP lines (driver features it found missing) and its GAPS total, from the lane log."""
    try:
        lines = log.read_text(errors="replace").splitlines()
    except OSError:
        return [f"No lane log ({log.name})."]
    found = [ln[4:].strip() for ln in lines if ln.startswith("GAP ")]
    total = next((ln for ln in reversed(lines) if ln.startswith("GAPS")), None)
    out = [f"- {g}" for g in found] or [
        total or "No GAPS line (the lane didn't finish: see its log)."
    ]
    return out


def render(results_dir):
    """(markdown, exit code)."""
    results = pathlib.Path(results_dir)
    verdicts = results / "matrix-verdicts.md"
    run = last_run(verdicts.read_text()) if verdicts.exists() else []
    lanes = [(m["obs"], m["pad"]) for ln in run[1:] if (m := _LANE.match(ln))]
    if not lanes:
        return "# SInput report\n\nThis run had no sinput BlueZ lane.\n", 2
    sdl3 = {(m["obs"], m["pad"]): m["rest"] for ln in run[1:] if (m := _SDL3.match(ln))}

    out = [
        "# SInput report",
        "",
        f"Observer matrix `{run[0][3:].strip()}`.",
        "",
        "What an SInput gamepad looks like on each input path, report-only. SDL 3 through HIDAPI and evdev, under"
        " hid-generic and under the sinput kernel driver (`tester/sdl3_compare.py`); then the driver's own checks"
        f" (`tester/sinput_hil.py`). Background and the known gaps: {_repo_link('docs/sinput.md')}; the KNOWN list:"
        f" {_repo_link('host/hil/sdl3probe.py')}.",
        "",
    ]
    for obs, pad in lanes:
        out += [f"## {pad} (observer {obs})", ""]
        js = results / "matrix" / f"sdl3-compare-{obs}-{pad}.json"
        if js.exists():
            out += sdl3_section(json.loads(js.read_text()))
        else:
            why = sdl3.get((obs, pad), "the matrix didn't run it")
            out += [f"No SDL3 report: {why}.", ""]
        out += ["### sinput driver", ""]
        out += driver_section(results / "matrix" / f"obs-{obs}-sinput-bluez-{pad}.log") + [""]
    return "\n".join(out), 0


def main(argv):
    if len(argv) != 2:
        print("usage: sinputreport.py <results dir>", file=sys.stderr)
        return 2
    md, rc = render(argv[1])
    print(md)
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv))
