#!/usr/bin/env python3
"""Tokens a Claude Code session used, for the AI-Usage trailer on commits and the PR body (see AGENTS.md).

    scripts/ai-usage.py [--session ID] [--since REF|ISO-TIME] [--markdown]

Reads the session's transcript, CLAUDE_CONFIG_DIR (default ~/.claude)/projects/*/<ID>.jsonl, and the transcripts
of the subagents it started (<ID>/subagents/*.jsonl). The session is --session, else CLAUDE_CODE_SESSION_ID
(which Claude Code sets in the shells it runs), else the transcript changed most recently. Each API response is
counted once: the transcript repeats a response's usage for every content block in it.

--since counts only responses after that time: a git ref (its committer date) or an ISO-8601 time (local time if it has no offset). For a commit,
--since HEAD counts the work after the last commit; for a PR, leave it out to count the whole session.

Prints one trailer line per model, such as
    AI-Usage: claude-opus-5-5 total=1234567 input=12 cache_write=80000 cache_read=1150000 output=4555
or with --markdown a table for a PR description. Prints nothing (exit 1) if no usage was found.

Stdlib only.
"""

import argparse
import json
import os
import subprocess
import sys
from collections import defaultdict
from datetime import datetime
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
        out = subprocess.run(
            ["git", "log", "-1", "--format=%cI", value], capture_output=True, text=True, check=True
        ).stdout.strip()
        return _time(out)
    except (subprocess.CalledProcessError, ValueError, OSError):
        sys.exit(f"ai-usage: --since {value!r} is neither a git ref nor an ISO-8601 time")


def _transcripts(session):
    projects = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
    if not session:
        found = sorted(projects.glob("*/*.jsonl"), key=lambda p: p.stat().st_mtime)
        if not found:
            return []
        session = found[-1].stem
    files = []
    for main in projects.glob(f"*/{session}.jsonl"):
        files.append(main)
        files.extend(sorted((main.parent / session / "subagents").glob("*.jsonl")))
    return files


def usage(files, since=None):
    """{model: {field: tokens}}, each response counted once."""
    seen = set()
    totals = defaultdict(lambda: dict.fromkeys((name for name, _ in FIELDS), 0))
    for path in files:
        try:
            lines = path.read_text(errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                entry = json.loads(line)
            except ValueError:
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
    return {
        model: row for model, row in totals.items() if any(row.values()) and model != "<synthetic>"
    }


def _short(n):
    for div, unit in ((1_000_000, "M"), (1_000, "k")):
        if n >= div:
            return f"{n / div:.1f}{unit}"
    return str(n)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument(
        "--session", help="session id (default: CLAUDE_CODE_SESSION_ID, else the newest transcript)"
    )
    ap.add_argument(
        "--since", help="count only after this git ref's committer date, or ISO-8601 time"
    )
    ap.add_argument("--markdown", action="store_true", help="a table for a PR description")
    args = ap.parse_args()

    files = _transcripts(args.session or os.environ.get("CLAUDE_CODE_SESSION_ID"))
    totals = usage(files, _since(args.since) if args.since else None)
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
