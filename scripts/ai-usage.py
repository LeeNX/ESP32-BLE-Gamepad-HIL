#!/usr/bin/env python3
"""Tokens a Claude Code session used, for the AI-Usage trailer on commits and the PR body (see AGENTS.md).

    scripts/ai-usage.py [--session ID ...] [--since REF|ISO-TIME] [--markdown]

Reads the session's transcript, CLAUDE_CONFIG_DIR (default ~/.claude)/projects/*/<ID>.jsonl, and the transcripts
of the subagents it started (<ID>/subagents/*.jsonl). The session is --session (repeat it to add sessions
together), else CLAUDE_CODE_SESSION_ID (which Claude Code sets in the shells it runs), else the newest transcript
of this directory's project: the current directory's project if it has one, else the repo top level's, never
another project's. It names the session on stderr. Each API response is counted once: the transcript repeats a
response's usage for every content block in it.

--since counts only responses after that time: an ISO-8601 time (local time if it has no offset; in the hour
repeated when clocks go back, the first of the two, so give an offset there), or a git ref,
whose whole committer second counts as before it (git keeps whole seconds, and the response that ran the commit
is logged in that second or earlier). For a commit, --since <your previous commit> counts the work after it; for
a PR, leave it out to count the whole session.

Exits 1, printing nothing on stdout, if no usage was found, or a transcript or subagent folder could not be read,
or a transcript line is not JSON (an unfinished last line too: it may be a truncated record; if a write was in
progress, run it again): a partial count is not printed as if it were whole.

Prints one trailer line per model, such as
    AI-Usage: claude-opus-5-5 total=1234567 input=12 cache_write=80000 cache_read=1150000 output=4555
or with --markdown a table for a PR description.

Stdlib only.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

FIELDS = (
    ("input", "input_tokens"),
    ("cache_write", "cache_creation_input_tokens"),
    ("cache_read", "cache_read_input_tokens"),
    ("output", "output_tokens"),
)


def _time(value):
    """An ISO-8601 time; one without an offset is local time, so it compares with the transcript's UTC times."""
    t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return t if t.tzinfo else t.astimezone()


def _since(value):
    try:
        return _time(value)
    except ValueError:
        pass
    try:
        if not value.strip() or value.startswith("-"):
            raise ValueError(value)
        out = subprocess.run(
            ["git", "log", "-1", "--format=%cI", "--end-of-options", value],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        # %cI is whole seconds: count the rest of that second as before the commit.
        return _time(out) + timedelta(seconds=1) - timedelta(microseconds=1)
    except (subprocess.CalledProcessError, ValueError, OSError):
        sys.exit(f"ai-usage: --since {value!r} is neither a git ref nor an ISO-8601 time")


def _project_dirs(projects):
    """This directory's Claude Code project folders: the current directory's, then the repo top level's."""
    dirs = [os.getcwd()]
    try:
        top = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True
        ).stdout.strip()
        if top:
            dirs.append(top)
    except (subprocess.CalledProcessError, OSError):
        pass
    return [projects / re.sub(r"[^A-Za-z0-9]", "-", d) for d in dict.fromkeys(dirs)]


def _transcripts(sessions):
    """(sessions, transcript files, problems): each session's transcript and its subagents'."""
    projects = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
    if not sessions:
        # The first project folder that has a transcript, in _project_dirs' order: not pooled.
        found = next((f for d in _project_dirs(projects) if (f := list(d.glob("*.jsonl")))), [])
        if not found:
            return [], [], ["no transcript in this directory's project"]
        sessions = [max(found, key=lambda p: p.stat().st_mtime).stem]
    files, problems = [], []
    for session in sessions:
        mains = list(projects.glob(f"*/{session}.jsonl"))
        if not mains:
            problems.append(f"no transcript for session {session}")
        for main in mains:
            files.append(main)
            sub = main.parent / session / "subagents"
            try:
                # Listed by hand: glob() hides a folder it cannot read, which would drop its usage.
                files.extend(sorted(p for p in sub.iterdir() if p.suffix == ".jsonl"))
            except FileNotFoundError:
                pass
            except OSError as e:
                problems.append(f"cannot list {sub}: {e.strerror}")
    return sessions, files, problems


def usage(files, since=None):
    """({model: {field: tokens}}, [problems]), each response counted once."""
    seen = set()
    problems = []
    totals = defaultdict(lambda: dict.fromkeys((name for name, _ in FIELDS), 0))
    for path in files:
        try:
            # Split on newlines only: splitlines() also breaks a line at U+2028 and the like,
            # which the transcript's raw JSON may hold, and the response's usage would be lost.
            lines = path.read_text(encoding="utf-8", errors="replace").split("\n")
        except OSError as e:
            problems.append(f"cannot read {path}: {e.strerror}")
            continue
        for n, line in enumerate(lines, 1):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                # Any bad line may hold usage, an unfinished last one too (truncated, or mid-write: retry).
                problems.append(f"{path}:{n} is not JSON")
                continue
            if not isinstance(entry, dict):
                continue
            msg = entry.get("message")
            if not isinstance(msg, dict) or not isinstance(msg.get("usage"), dict):
                continue
            key = msg.get("id") or entry.get("uuid")
            if key in seen:
                continue
            seen.add(key)
            if since and entry.get("timestamp"):
                try:
                    if _time(entry["timestamp"]) <= since:
                        continue
                except ValueError:
                    pass
            row = totals[msg.get("model") or "unknown"]
            for name, field in FIELDS:
                row[name] += int(msg["usage"].get(field) or 0)
    totals = {
        model: row for model, row in totals.items() if any(row.values()) and model != "<synthetic>"
    }
    return totals, problems


def _short(n):
    for div, unit in ((1_000_000, "M"), (1_000, "k")):
        if round(n / div, 1) >= 1:  # by the rounded value, so 999_999 is 1.0M, not 1000.0k
            return f"{n / div:.1f}{unit}"
    return str(n)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument(
        "--session",
        action="append",
        help="session id, repeatable to add sessions (default: CLAUDE_CODE_SESSION_ID, else the newest transcript)",
    )
    ap.add_argument(
        "--since", help="count only after this git ref's committer date, or ISO-8601 time"
    )
    ap.add_argument("--markdown", action="store_true", help="a table for a PR description")
    args = ap.parse_args()

    since = _since(args.since) if args.since is not None else None  # "" is refused, not "no cutoff"
    env = os.environ.get("CLAUDE_CODE_SESSION_ID")
    sessions, files, problems = _transcripts(args.session or ([env] if env else []))
    for session in sessions:
        where = next((f.parent.name for f in files if f.stem == session), "?")
        print(f"ai-usage: session {session} ({where})", file=sys.stderr)
    totals, more = usage(files, since)
    problems += more
    if problems:
        for problem in problems:
            print(f"ai-usage: {problem}", file=sys.stderr)
        print("ai-usage: the count would be partial, so nothing is printed", file=sys.stderr)
        return 1
    if not totals:
        print("ai-usage: no usage found", file=sys.stderr)
        return 1
    if args.markdown:
        print("| Model | Total | Input | Cache write | Cache read | Output |")
        print("|---|--:|--:|--:|--:|--:|")
        for model, row in sorted(totals.items()):
            cells = " | ".join(_short(row[name]) for name, _ in FIELDS)
            print(f"| {model} | {_short(sum(row.values()))} | {cells} |")
    else:
        for model, row in sorted(totals.items()):
            parts = " ".join(f"{name}={row[name]}" for name, _ in FIELDS)
            print(f"AI-Usage: {model} total={sum(row.values())} {parts}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
