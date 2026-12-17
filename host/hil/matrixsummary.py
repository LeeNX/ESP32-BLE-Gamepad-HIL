"""Markdown summary of an observer-matrix run (tester/test-matrix.sh), for CI's job summary.

    python3 host/hil/matrixsummary.py results/ [--sinput-report URL]

Reads results/matrix-verdicts.md (the last `## matrix` section: one verdict line per lane, or an ABORT), the failed
lanes' failure lines from their results/matrix/*.log (so the summary names what failed, not just a count), and the
Bluepad32 lanes' GAP lines from results/matrix/*-bp32-*.log -- inputs Bluepad32 doesn't expose, which aren't failures
but are the observer's findings -- and the sinput lane's report-only SDL3 compare (its INFO line and the path table
from results/matrix/*-sdl3-*.log, under a link to the full SInput report when --sinput-report gives its URL: see
host/hil/sinputreport.py). Exits 1 if any lane failed or the run aborted, 2 if there's no matrix result at all.
"""

import pathlib
import re
import sys

try:
    from hil.mdanchor import heading, link
    from hil.summarize import flash_totals
except ImportError:  # run as a script (hil.yml: python3 host/hil/matrixsummary.py results/)
    from mdanchor import heading, link
    from summarize import flash_totals

_SDL3 = re.compile(
    r"^INFO observer=(?P<obs>\S+) profile=(?P<profile>\S+) lane=sdl3 gamepad=(?P<pad>\S+)\s+(?P<rest>.*)$"
)
_VERDICT = re.compile(
    r"^(?P<verdict>PASS|FAIL) observer=(?P<obs>\S+) profile=(?P<profile>\S+) lane=(?P<lane>\S+) "
    r"gamepad=(?P<pad>\S+) rc=\S+ gaps=(?P<gaps>\d+)(?: slots=(?P<slots>\S+))?\s*(?P<rest>.*)$"
)

# The HIL scripts' (sinput_hil.py, bp32_hil.py) "FAIL <check>: detail", pytest -ra's "FAILED/ERROR <id> - msg"
# (the test.sh lanes; a collection error's id is a bare file, no "::"), and a crash's final "SomeError: message" (a lane that dies pairing has no FAIL line at all).
# Same pattern as tester/test-matrix.sh's step-log echo.
_FAILURE = re.compile(r"^(FAIL |(FAILED|ERROR) \S+( - |$)|[A-Za-z_.]*(Error|Exception): )")
_MAX_FAILURES, _MAX_LEN = 10, 300


def last_run(verdicts_md):
    """The lines of the last `## matrix` section."""
    lines = verdicts_md.splitlines()
    starts = [i for i, ln in enumerate(lines) if ln.startswith("## matrix")]
    return lines[starts[-1] :] if starts else []


def gaps(matrix_dir, logs=None):
    """{profile: [gap text, ...]} from the Bluepad32 lanes, deduplicated across boards and rotations. `logs` (file
    names) limits it to one run's cells: results/matrix/ can still hold an earlier run's logs."""
    found = {}
    for log in sorted(pathlib.Path(matrix_dir).glob("obs-*-bp32-*.log")):
        if logs is not None and log.name not in logs:
            continue
        profile = log.name.split("-")[2]
        for ln in log.read_text(errors="replace").splitlines():
            if ln.startswith("GAP "):
                text = ln[4:].strip()
                if text not in found.setdefault(profile, []):
                    found[profile].append(text)
    return found


def failures(log):
    """The failure lines of one lane log (capped), or [] if it's missing."""
    try:
        text = pathlib.Path(log).read_text(errors="replace")
    except OSError:
        return []
    found = [ln.rstrip()[:_MAX_LEN] for ln in text.splitlines() if _FAILURE.match(ln)]
    return found[:_MAX_FAILURES] + (
        [f"... and {len(found) - _MAX_FAILURES} more"] if len(found) > _MAX_FAILURES else []
    )


def _slots(tok):
    """`pad:1:switch,obs:3:reboot` (tester/test-matrix.sh) -> `pad 1 (switch) · obs 3 (reboot)`; "" for older runs."""
    out = []
    for part in (tok or "").split(","):
        who, _, rest = part.partition(":")
        slot, _, action = rest.partition(":")
        if who:
            out.append(
                f"{who} {slot} ({action})" if slot not in ("", "-") else f"{who} – ({action})"
            )
    return " · ".join(out)


def render(results_dir, sinput_report=None):
    """(markdown, exit code). `sinput_report`: the SInput report's URL, linked from the SDL3 section."""
    results = pathlib.Path(results_dir)
    verdicts = results / "matrix-verdicts.md"
    run = last_run(verdicts.read_text()) if verdicts.exists() else []
    if not run:
        return (
            heading(2, "Observer matrix")
            + "\n\nNo matrix result: it didn't run, or produced nothing (see the step log).\n",
            2,
        )

    out = [heading(2, "Observer matrix"), "", f"`{run[0][3:].strip()}`", ""]
    rows, aborts, failed, logs, why, sdl3 = [], [], False, set(), [], []
    for ln in run[1:]:
        m = _SDL3.match(ln)
        if m:
            sdl3.append(m)
            continue
        m = _VERDICT.match(ln)
        if m:
            failed |= m["verdict"] == "FAIL"
            log = f"obs-{m['obs']}-{m['profile']}-{m['lane']}-{m['pad']}.log"
            logs.add(log)
            if m["verdict"] == "FAIL":
                why.append((f"{m['obs']} · {m['profile']} · {m['lane']} · {m['pad']}", log))
            icon = "✅" if m["verdict"] == "PASS" else "❌"
            detail = re.sub(r"\s*\[.*\]$", "", m["rest"])  # the VERSIONS tag
            # test.sh's status line, "== [hh:mm:ss] PASS  board/profile  37 passed,31 skipped  (40s, ...)": keep the counts
            detail = re.sub(r"^== \[[\d:]+\] \w+\s+\S+\s+", "", detail)
            detail = re.sub(r"\s*(=+\s*)?\(\d+s,.*\)$", "", detail).replace("|", "\\|").strip()
            rows.append(
                f"| {icon} | {m['obs']} | {m['profile']} | {m['lane']} | {m['pad']} | {m['gaps']} "
                f"| {_slots(m['slots'])} | {detail} |"
            )
        elif ln.startswith(("ABORT", "SKIP")):
            aborts.append(ln)
            failed |= ln.startswith("ABORT")
    if rows:
        out += [
            "| | Observer | Profile | Lane | Gamepad | GAPs | Slot | Result |",
            "|---|---|---|---|---|---|---|---|",
            *rows,
            "",
        ]
    out += [f"> ⚠️ {a}" for a in aborts] + ([""] if aborts else [])
    # the suite summary's flash line, over the matrix's own flash log

    totals = flash_totals([results / "matrix" / "x"])
    out += [totals, ""] if totals else []

    if why:
        out += [heading(3, "Failures"), ""]
        for cell, log in why:
            lines = failures(results / "matrix" / log)
            out += [f"**{cell}** (`matrix/{log}` in the hil-results-bp32 artifact)", "", "```"]
            out += lines or ["(no FAIL line in the log -- see the lane log)"]
            out += ["```", ""]

    found = gaps(results / "matrix", logs)
    if found:
        out += [
            heading(3, "Bluepad32 gaps"),
            "",
            "Inputs the gamepad sends that Bluepad32 doesn't expose (not failures):",
            "",
        ]
        for profile in sorted(found):
            out += [f"- **{profile}**: " + "; ".join(found[profile])]
        out.append("")
    out += sdl3_section(results / "matrix", sdl3, sinput_report)
    return "\n".join(out), 1 if failed else 0


def sdl3_section(matrix_dir, infos, sinput_report=None):
    """tester/sdl3_compare.py's results (report-only, never a failure): its summary line and path table per lane."""
    if not infos:
        return []
    out = [heading(3, "SDL3: HIDAPI vs evdev (report-only)", anchor="sdl3"), ""]
    if sinput_report:
        out += [
            f"📄 [SInput report]({sinput_report}): every gap by path and reason, and the sinput driver's own GAP lines.",
            "",
        ]
    for m in infos:
        log = matrix_dir / f"obs-{m['obs']}-{m['profile']}-sdl3-{m['pad']}.log"
        anchor = link(f"sdl3 {m['pad']} {m['obs']}")
        pad = f"**{m['pad']}** (observer {m['obs']}) {anchor}"
        out += [f"{pad}: {m['rest']}", ""]
        table, legend = [], ""
        if log.exists():
            in_table = False
            for ln in log.read_text(errors="replace").splitlines():
                if ln.startswith("== matrix"):
                    in_table, legend = True, ln[len("== matrix") :].strip(" ()")
                elif in_table and ln.startswith("|"):
                    table.append(ln)
                elif in_table and table:
                    break
        out += ([f"Legend: {legend}", ""] if legend else []) + table + ([""] if table else [])
    return out


def main(argv):
    args = argv[1:]
    url = None
    if len(args) == 3 and args[1] == "--sinput-report":
        args, url = args[:1], args[2] or None
    if len(args) != 1:
        print("usage: matrixsummary.py <results dir> [--sinput-report URL]", file=sys.stderr)
        return 2
    md, rc = render(args[0], url)
    print(md)
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv))
