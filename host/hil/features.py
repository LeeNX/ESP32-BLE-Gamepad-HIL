"""The gamepad features this rig knows, by name.

One vocabulary for the test tags (`@pytest.mark.feature("hats")`), the `--feature` option and, later, a gamepad file
and its report (docs/TODO.md "Test your own gamepad"). docs/features.md lists each name with its firmware switch.
A sub-feature is `<feature>.<part>`; the axes, special and sim parts are the tokens CONFIG? reports.
"""

FEATURES = {
    "buttons": (),
    "hats": (),
    "axes": ("x", "y", "z", "rx", "ry", "rz", "s1", "s2"),
    "special": ("start", "select", "menu", "home", "back", "volinc", "voldec", "volmute"),
    "sim": ("rudder", "throttle", "accelerator", "brake", "steering"),
    "reports": ("output", "feature"),
    "sinput": ("imu", "touchpad", "rumble", "rgb", "player_led", "battery"),
    "battery": (),
    "device_info": (),
    "latency": (),
}

NAMES = frozenset(FEATURES) | {f"{f}.{part}" for f, parts in FEATURES.items() for part in parts}


def parse(values):
    """The set of names in a repeatable, comma-separated option's values. ValueError on one that doesn't exist."""
    names = {n.strip() for v in values for n in v.split(",") if n.strip()}
    if unknown := sorted(names - NAMES):
        raise ValueError(f"unknown feature {', '.join(unknown)}; known: {', '.join(sorted(NAMES))}")
    return names


def related(a, b):
    """Whether testing `a` says something about `b`: the same name, or one is the whole the other is part of."""
    return a == b or a.startswith(b + ".") or b.startswith(a + ".")


# --- pytest: shared by ../../conftest.py (Linux rig) and ../../desktop/conftest.py ---
def add_option(parser):
    parser.addoption(
        "--feature",
        action="append",
        default=[],
        metavar="NAME[,NAME...]",
        help="run only the tests tagged with these features, e.g. hats or axes,battery (docs/features.md)",
    )


def register(config):
    config.addinivalue_line(
        "markers", "feature(name, ...): the gamepad features a test covers (docs/features.md)"
    )


def select(config, items):
    """Check every tag against NAMES, then drop what --feature didn't ask for (changes `items` in place)."""
    import pytest

    try:
        wanted = parse(config.getoption("feature"))
    except ValueError as e:
        raise pytest.UsageError(f"--feature: {e}") from None
    kept, dropped = [], []
    for item in items:
        tags = {name for mark in item.iter_markers("feature") for name in mark.args}
        if bad := sorted(tags - NAMES):
            raise pytest.UsageError(f"{item.nodeid}: unknown feature tag {', '.join(bad)}")
        hit = not wanted or any(related(t, w) for t in tags for w in wanted)
        (kept if hit else dropped).append(item)
    if dropped:
        config.hook.pytest_deselected(items=dropped)
        items[:] = kept
