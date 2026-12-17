"""Linkable sections in a job summary: `heading(3, "MCU health")` gives

    ### MCU health <a id="bp32-mcu-health" href="#user-content-bp32-mcu-health">🔗</a>

Click the 🔗 and the address bar holds a link to that section. GitHub's sanitizer prefixes every id in rendered
Markdown with `user-content-`, so the href names the prefixed id. A run page shows every job's summary, and the same
script runs in several jobs (Rig health in all three), so $HIL_ANCHOR (hil.yml sets it per job: x64, bp32, arm64)
goes in front of each id to keep them apart.
"""

import os
import re


def slug(text, prefix=None):
    """`text` as an id: lowercase words joined by '-', after $HIL_ANCHOR (or `prefix`) when set."""
    prefix = os.environ.get("HIL_ANCHOR", "") if prefix is None else prefix
    words = re.sub(r"[^a-z0-9]+", "-", f"{prefix} {text}".lower()).strip("-")
    return words or "section"


def link(text, prefix=None):
    """The anchor + 🔗 link for `text`, to put at the end of a heading or a bold sub-heading line."""
    s = slug(text, prefix)
    return f'<a id="{s}" href="#user-content-{s}">🔗</a>'


def heading(level, text, anchor=None):
    """A Markdown heading with its 🔗 link. `anchor`: the id's text when the heading's own changes from run to run
    (counts, dates), so a link to it stays the same."""
    return f"{'#' * level} {text} {link(anchor or text)}"
