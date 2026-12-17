"""Roll one or more pytest junit files into a Markdown report.

    python -m hil.summarize results/junit-*.xml                 # -> stdout
    python -m hil.summarize results/junit-*.xml --out results/summary.md
    python -m hil.summarize results/arm64/junit-*.xml --title "HIL arm64"   # heading, default "HIL"

Board and profile come from the filename (`junit-<board>-<profile>.xml`, the
name tester/test.sh writes). The report has a bundle matrix, a feature-area
rollup across every bundle, per-MCU test time, the failures inline, and only the
skips that look like a real gap (missing golden, unreadable hidraw, absent dep)
-- the routine "this profile has no rz axis" skips are counted, not listed.
Failures and gap skips render as GitHub-flavored markdown alerts (colored,
icon'd boxes in the job summary; a plain quoted block elsewhere).

The bundle matrix also has a "retries" column: how many extra attempts (beyond
the first) that board/profile needed this run, read from a sidecar
`retries-<board>-<profile>.txt` (tester/test-all.sh's record_retry(), written
next to the junit files) if one exists next to the junit file, else 0. This is
often the actual reason one board took longer than its neighbors -- a retry's
failed first attempt isn't itself in the final junit.

"test time" is the pytest phase from each junit `<testsuite time>` -- pairing
happens inside that (a session fixture in conftest.py, so its ~20s setup cost
is attributed to whichever test triggers it), but flashing and any failed
retry attempt are not: esptool runs before pytest even starts, and a retry's
failed attempt is overwritten by the eventual pass, not merged into the junit.
"wall time" adds that missing time back in, read from a sidecar
`overhead-<board>-<profile>.txt` (tester/test-all.sh's record_overhead(),
accumulated across every attempt this run) if one exists, else it just equals
test time.

The "flash" column is what tester/flash.py did for that bundle's last flash -- which multi-slot OTA slot it runs from
and how it got there (switch / reboot over the console, write, convert; or a legacy write) -- read from a sidecar
`flash-<board>-<profile>.json` (tester/test.sh's HIL_FLASH_RECORD); a line under the table totals every flash of the
run from `flash-log.jsonl` (HIL_FLASH_LOG, retries included) and the bytes they wrote.

Pass --run-seconds <n> (tester/test-all.sh does, from its own start-of-batch
timer) to also print a footer comparing that wall-clock total against the sum
of every bundle's wall time -- a sanity check, not an identity: --by-board
runs boards in parallel lanes, so the sum legitimately runs ahead of the
batch's own wall clock there.

Exit status is 1 if any test failed, else 0.
"""

import json
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path

try:
    from hil.mdanchor import heading
except ImportError:  # run as a script: host/hil itself is on sys.path, not host/
    from mdanchor import heading

# skip reasons that are the suite working as intended -- counted, never listed
ROUTINE_SKIP = (
    "not in this profile",
    "profile has no",
    "no hats",
    "unsigned-axes profile",
    "not the minimal profile",
    "not the maxbtn profile",
    "single-hat profile",
    "benchmark is opt-in",
    "profile has <=80 buttons",
    "no Feature Report",
    "no Output Report",
    "profile has no special buttons",
    "RGB colours don't apply",  # test_led_rgb_colours on a single-colour or LED-less board
)


def _area(classname):
    # "host.tests.test_feature_report" / "test_feature_report" -> "feature_report"
    mod = (classname or "").split(".")[-1]
    return mod[5:] if mod.startswith("test_") else mod or "?"


def _bundle(path):
    # junit-<board>-<profile>.xml ; board has no dash, profile may ("signed-axes")
    stem = Path(path).stem
    parts = stem.split("-")
    if len(parts) >= 3 and parts[0] == "junit":
        return parts[1], "-".join(parts[2:])
    return stem, "?"


def _first_line(text):
    lines = (text or "").strip().splitlines()
    return lines[0] if lines else ""


def _md(text):
    # Messages are shown as markdown text: escape what GitHub would take as HTML, so `RGB<gpio>` isn't
    # rendered as "RGB" with the unknown <gpio> tag silently dropped.
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _dur(seconds):
    s = int(round(seconds))
    return f"{s // 60}m{s % 60:02d}s" if s >= 60 else f"{s}s"


def _suite_time(root):
    # pytest writes <testsuites><testsuite time="..">; fall back to summing cases
    node = root if root.tag == "testsuite" else root.find("testsuite")
    if node is not None and node.get("time"):
        try:
            return float(node.get("time"))
        except ValueError:
            pass
    return sum(float(c.get("time") or 0) for c in root.iter("testcase"))


def _classify(case):
    """-> ('pass' | 'fail' | 'skip' | 'xfail', message)."""
    node = case.find("failure")
    if node is None:
        node = case.find("error")
    if node is not None:
        return "fail", _first_line(node.get("message") or node.text)
    sk = case.find("skipped")
    if sk is not None:
        if (sk.get("type") or "").endswith("xfail"):
            return "xfail", ""
        return "skip", _first_line(sk.get("message") or sk.text)
    return "pass", ""


def _retries(path, board, profile):
    sidecar = Path(path).parent / f"retries-{board}-{profile}.txt"
    try:
        return int(sidecar.read_text().strip())
    except (OSError, ValueError):
        return 0


def _flash(path, board, profile):
    """tester/flash.py's record of this bundle's (last) flash -- flash-<board>-<profile>.json -- or None."""
    try:
        return json.loads((Path(path).parent / f"flash-{board}-{profile}.json").read_text())
    except (OSError, ValueError):
        return None


def _flash_cell(rec):
    """`slot 2 · switch` / `slot 1 · write 617 KB` / `written 640 KB` (legacy) / "–" (no record)."""
    if not rec:
        return "–"
    action = rec.get("action", "?")
    n = rec.get("bytes_written") or 0
    size = f" {_size(n)}" if action in ("write", "convert", "written", "wiped") and n else ""
    slot = rec.get("slot")
    where = f"slot {slot} · " if slot is not None else ""
    via = " (console)" if rec.get("method") == "console" else ""
    return f"{where}{action}{size}{via}"


def _size(n):
    return f"{n / 1e6:.1f} MB" if n >= 1e6 else f"{n / 1e3:.0f} KB"


def flash_totals(paths):
    """One line over every flash of the run (results/flash-log.jsonl next to the junit files), or ""."""
    dirs = {Path(p).parent for p in paths}
    recs = []
    for d in dirs:
        try:
            recs += [
                json.loads(ln)
                for ln in (d / "flash-log.jsonl").read_text().splitlines()
                if ln.strip()
            ]
        except (OSError, ValueError):
            continue
    if not recs:
        return ""
    by = defaultdict(int)
    for r in recs:
        by[r.get("action", "?")] += 1
    written = sum(r.get("bytes_written") or 0 for r in recs)
    console = sum(1 for r in recs if r.get("method") == "console")
    parts = [f"{v} {k}" for k, v in sorted(by.items())]
    return (
        f"**Flash:** {len(recs)} flashes — {', '.join(parts)}; {console} over the console (no esptool); "
        f"{_size(written)} written in all."
    )


def _overhead(path, board, profile):
    sidecar = Path(path).parent / f"overhead-{board}-{profile}.txt"
    try:
        return float(sidecar.read_text().strip())
    except (OSError, ValueError):
        return 0.0


def collect(paths):
    bundles = {}  # (board, profile) -> counts
    areas = defaultdict(lambda: {"pass": 0, "fail": 0, "skip": 0})
    failures = []  # (board, profile, area, name, msg)
    gap_skips = []  # (board, profile, area, name, reason)

    for p in sorted(paths):
        board, profile = _bundle(p)
        b = bundles.setdefault(
            (board, profile),
            {
                "pass": 0,
                "fail": 0,
                "skip": 0,
                "xfail": 0,
                "time": 0.0,
                "retries": 0,
                "overhead": 0.0,
                "flash": None,
            },
        )
        b["flash"] = _flash(p, board, profile)
        b["retries"] = _retries(p, board, profile)
        b["overhead"] = _overhead(p, board, profile)
        try:
            root = ET.parse(p).getroot()
        except (ET.ParseError, OSError) as e:
            b["fail"] += 1
            failures.append((board, profile, "-", f"(junit unreadable: {type(e).__name__})", p))
            continue
        b["time"] += _suite_time(root)
        for case in root.iter("testcase"):
            kind, msg = _classify(case)
            area = _area(case.get("classname"))
            name = case.get("name", "?")
            b[kind] += 1
            if kind in ("pass", "fail", "skip"):
                areas[area][kind] += 1
            if kind == "fail":
                failures.append((board, profile, area, name, msg))
            elif kind == "skip" and not any(s in msg for s in ROUTINE_SKIP):
                gap_skips.append((board, profile, area, name, msg))
    return bundles, areas, failures, gap_skips


def render(bundles, areas, failures, gap_skips, run_seconds=None, flash_line="", title="HIL"):
    tot = {k: sum(b[k] for b in bundles.values()) for k in ("pass", "fail", "skip", "xfail")}
    head = f"{tot['pass']} passed · {tot['fail']} failed · {tot['skip']} skipped"
    if tot["xfail"]:
        head += f" · {tot['xfail']} xfailed"
    n = len(bundles)
    out = [heading(2, f"{title} — {n} bundle{'' if n == 1 else 's'} · {head}", anchor=title), ""]

    out += [
        "| board / profile | pass | fail | skip | xfail | retries | flash | test time | wall time |",
        "|---|---:|---:|---:|---:|---:|---|---:|---:|",
    ]
    wall_total = 0.0
    for (board, profile), b in sorted(bundles.items()):
        mark = "" if b["fail"] == 0 else "❌ "
        retries = f"↻ {b['retries']}" if b["retries"] else "0"
        wall = b["time"] + b["overhead"]
        wall_total += wall
        out.append(
            f"| {mark}{board} / {profile} | {b['pass']} | {b['fail']} | {b['skip']} | "
            f"{b['xfail']} | {retries} | {_flash_cell(b['flash'])} | {_dur(b['time'])} | {_dur(wall)} |"
        )
    out.append("")
    if flash_line:
        out += [flash_line, ""]

    by_board = defaultdict(lambda: {"n": 0, "time": 0.0, "wall": 0.0})
    for (board, _profile), b in bundles.items():
        by_board[board]["n"] += 1
        by_board[board]["time"] += b["time"]
        by_board[board]["wall"] += b["time"] + b["overhead"]
    if len(by_board) > 1 or next(iter(by_board.values()))["n"] > 1:
        out += [
            heading(3, "Test time per MCU"),
            "",
            "| MCU | bundles | test time | wall time |",
            "|---|---:|---:|---:|",
        ]
        for board in sorted(by_board):
            v = by_board[board]
            out.append(f"| {board} | {v['n']} | {_dur(v['time'])} | {_dur(v['wall'])} |")
        out.append("")

    if run_seconds is not None:
        # a sanity check, not an identity -- see the module docstring on why
        # --by-board's sum legitimately runs ahead of the batch wall clock.
        note = (
            f"Bundles' own wall time sums to **{_dur(wall_total)}**; "
            f"this batch took **{_dur(run_seconds)}**."
        )
        if wall_total > run_seconds * 1.15:
            note += " (sum > batch total -- boards likely ran in parallel lanes.)"
        out += [note, ""]

    out += [
        heading(3, "By feature area"),
        "",
        "| area | pass | fail | skip |",
        "|---|---:|---:|---:|",
    ]
    for area in sorted(areas):
        a = areas[area]
        mark = "✅" if a["fail"] == 0 else "❌"
        out.append(f"| {mark} {area} | {a['pass']} | {a['fail']} | {a['skip']} |")
    out.append("")

    # GitHub-flavored markdown alerts -- render as a colored, icon'd box in
    # the job summary (and a PR body, if this ever gets pasted there); a
    # plain quoted block anywhere that doesn't know the `[!TAG]` convention.
    if failures:
        out += ["> [!CAUTION]", "> **Failures**", ">"]
        for board, profile, area, name, msg in failures:
            out.append(f"> - `{board}/{profile}` · `{area}::{name}`")
            if msg:
                out.append(f">   {_md(msg)}")
        out.append("")

    if gap_skips:
        out += ["> [!WARNING]", "> **Skipped — worth a look**", ">"]
        for board, profile, area, name, reason in gap_skips:
            out.append(f"> - `{board}/{profile}` · `{area}::{name}` — {_md(reason)}")
        out.append("")

    return "\n".join(out).rstrip() + "\n"


def main(argv):
    args = list(argv)
    out_file = None
    if "--out" in args:
        i = args.index("--out")
        if i + 1 >= len(args):
            print("summarize.py: --out needs a file path", file=sys.stderr)
            return 2
        out_file = args[i + 1]
        args = args[:i] + args[i + 2 :]
    run_seconds = None
    if "--run-seconds" in args:
        i = args.index("--run-seconds")
        if i + 1 >= len(args):
            print("summarize.py: --run-seconds needs a number", file=sys.stderr)
            return 2
        try:
            run_seconds = float(args[i + 1])
        except ValueError:
            print("summarize.py: --run-seconds needs a number", file=sys.stderr)
            return 2
        args = args[:i] + args[i + 2 :]
    title = "HIL"
    if "--title" in args:
        i = args.index("--title")
        if i + 1 >= len(args):
            print("summarize.py: --title needs a heading", file=sys.stderr)
            return 2
        title = args[i + 1]
        args = args[:i] + args[i + 2 :]
    paths = [a for a in args if not a.startswith("-")]
    if not paths:
        print(
            "usage: summarize.py <junit.xml>... [--out FILE] [--run-seconds N] [--title HEADING]",
            file=sys.stderr,
        )
        return 2

    bundles, areas, failures, gap_skips = collect(paths)
    report = render(
        bundles,
        areas,
        failures,
        gap_skips,
        run_seconds=run_seconds,
        flash_line=flash_totals(paths),
        title=title,
    )
    sys.stdout.write(report)
    if out_file:
        Path(out_file).write_text(report)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
