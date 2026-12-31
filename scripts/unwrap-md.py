#!/usr/bin/env python3
"""Joins the wrapped lines of Markdown paragraphs and list items (stdin to stdout), changing no word.

GitHub shows a release's notes with every newline as a line break, so the CHANGELOG's lines, wrapped at ~118 columns,
broke off mid-sentence on the release page. release.yml passes the notes' changelog section through this. Headings,
tables, quotes, code blocks and deliberate line breaks (two spaces or a backslash at the end) stay as they are.
"""

import re
import sys

ITEM = re.compile(r"\s*([-*+]|\d+[.)])\s")
KEEP = re.compile(r"\s*(#{1,6}\s|\||>|<!--|([-*_]\s*){3,}$)")
FENCE = re.compile(r"\s*(```|~~~)")


def unwrap(text):
    out, joinable, fence = [], False, None
    for line in text.split("\n"):
        mark = FENCE.match(line)
        if fence or mark:
            if not fence:
                fence = mark[1]
            elif mark and mark[1] == fence:
                fence = None
            out.append(line)
            joinable = False
            continue
        if not line.strip() or KEEP.match(line):
            out.append(line)
            joinable = False
            continue
        if joinable and not ITEM.match(line):
            out[-1] += " " + line.lstrip()
        else:
            out.append(line)
        joinable = not line.endswith(("  ", "\\"))
    return "\n".join(out)


if __name__ == "__main__":
    sys.stdout.write(unwrap(sys.stdin.read()))
