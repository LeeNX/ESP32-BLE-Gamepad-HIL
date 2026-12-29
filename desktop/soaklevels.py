"""How hard a desktop soak works the board, by the hour: unattended.py picks the level when a session starts.

Light all through the working day, more in the evening, the most around midnight, and down again by morning. Every
LIGHT_EVERY-th session on a board is light whatever the hour, so there is a baseline at every time of day: without
one, a problem that only shows at night could be the load or the hour. The level goes into session.json, and soak.py
report keeps levels apart.

    HIL_SOAK_LEVELS       the schedule: "<from hour>=<level>,...", local time, each until the next; or one level's
                          name for all day (default: SCHEDULE below)
    HIL_SOAK_LIGHT_EVERY  every N-th session on a board is light (default 4; 0: never)
"""

# Inputs in a 30 min session on a profile with a hat, if the host keeps up: light 2,250, medium ~10,000, busy 30,000,
# peak 50,000. A press takes ~7 ms to arrive on the Windows PC and ~20 ms on the Mac, and each input waits for the one
# before it: busy_s stops a cycle's input after that long (seconds, shared by the input kinds), so a slower host sends
# fewer and the link still gets quiet time. settle_ms is the wait after each input.
# samples is even: every input kind ends released, whatever comes next.
# light is hil/soakcycle.py's own pace, the only one before the levels: the older sessions compare with it.
LEVELS = {
    "light": {"cycle_s": 60, "samples": 30},
    "medium": {"cycle_s": 15, "samples": 34, "busy_s": 10},
    "busy": {"cycle_s": 15, "samples": 100, "settle_ms": 8, "busy_s": 10},
    "peak": {"cycle_s": 15, "samples": 168, "settle_ms": 8, "busy_s": 10},
}
SCHEDULE = "7=light,18=medium,21=busy,23=peak,2=busy,5=medium"
LIGHT_EVERY = 4
# soakcycle.py's settings a level sets. One of these already in the environment is someone's own pace: no level then.
ENV = {
    "cycle_s": "HIL_SOAK_CYCLE_S",
    "samples": "HIL_SOAK_SAMPLES",
    "settle_ms": "HIL_SOAK_SETTLE_MS",
    "busy_s": "HIL_SOAK_BUSY_S",
}


def parse(schedule):
    """[(from hour, level), ...] by hour. ValueError says what's wrong with it."""
    s = schedule.strip()
    if s in LEVELS:
        return [(0, s)]
    out = {}
    for part in s.split(","):
        hour, eq, level = (p.strip() for p in part.partition("="))
        if not eq or not hour.isdecimal() or int(hour) > 23:
            raise ValueError(f"HIL_SOAK_LEVELS: {part.strip()!r} isn't <hour 0-23>=<level>")
        if level not in LEVELS:
            raise ValueError(f"HIL_SOAK_LEVELS: no level {level!r} (there are {', '.join(LEVELS)})")
        if int(hour) in out:
            raise ValueError(f"HIL_SOAK_LEVELS: {int(hour)} is there twice")
        out[int(hour)] = level
    return sorted(out.items())


def pick(schedule, hour, done, light_every=LIGHT_EVERY):
    """The level for a session starting at `hour` (local) on a board with `done` sessions behind it."""
    steps = parse(schedule)  # first: a bad schedule is refused at every start, a light one's too
    if light_every > 0 and done % light_every == light_every - 1:
        return "light"
    # before the day's first step, the last one still runs: it started the evening before
    return next((level for start, level in reversed(steps) if start <= hour), steps[-1][1])


def env(level):
    """soakcycle.py's environment for one level. What the level doesn't set is blank (soakcycle.py's default), so a value
    already in the environment can't change a named level."""
    blank = dict.fromkeys(ENV.values(), "")
    return {"HIL_SOAK_LEVEL": level, **blank, **{ENV[k]: str(v) for k, v in LEVELS[level].items()}}
