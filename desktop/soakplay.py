"""The play part of a desktop soak cycle: the board moved like someone playing, and every input checked off against
what the computer got.

The timed part of a cycle (test_desktop_soak.py's latency()) sends one input, waits for it and times it. This one
streams: sticks circle, buttons go down while they do, the hat turns. It can't wait for each input, so it checks the
order instead. Each command changes one control and makes the board send one report, so the reports must show the
states commanded, one after another: a state that never shows is a missed input, a state nobody asked for an extra.

No board or HID here: scenes() says what every control should be at a time, Tracker checks the reports.
"""

import math

FRAME_S = 0.016  # a new target this often, if the serial line keeps up (each changed control is a command)
SCENE_S = 2.0
BUTTONS = 16
# Hat directions (1 up, then clockwise) as the buttons a browser's standard gamepad has for the direction pad, counted
# from 1: up 13, down 14, left 15, right 16.
DPAD_BUTTONS = {
    1: {13},
    2: {13, 16},
    3: {16},
    4: {14, 16},
    5: {14},
    6: {14, 15},
    7: {15},
    8: {13, 15},
}
# Inputs on their way at most. A link carries only so many reports a second (an esp32dev on SInput at a 30 ms interval:
# ~120), and the library doesn't say when one more didn't fit: past that, stick moves are lost and the rest arrive late.
# Waiting here keeps a missed input a finding, and the rate the play reached (inputs over play_s) says what the link takes.
ON_THE_WAY = 6
WINDOW = (
    64  # how far ahead a report is looked for: more inputs lost in a row than this read as extras
)


def controls(cfg):
    """What the play moves on this profile: {"left", "right": (x axes, y axes), "triggers", "others": axes, "buttons",
    "hats"}. The right stick's y goes to rz and rx both: a browser's gamepad page takes the axes in the OS's order, and
    on a Mac that puts rx where the page draws it. SInput says what each axis is: its rx and ry are the triggers."""
    axes = cfg.get("axes") or []
    sinput = cfg.get("profile") == "sinput"
    have = lambda *names: [a for a in names if a in axes]  # noqa: E731
    return {
        "left": (have("x"), have("y")),
        "right": (have("z"), have("rz") if sinput else have("rz", "rx")),
        "triggers": have("rx", "ry") if sinput else [],
        "others": have("s1", "s2") if sinput else have("ry", "s1", "s2"),
        "buttons": list(range(1, min(BUTTONS, cfg.get("buttons") or 0) + 1)),
        "hats": list(range(1, (cfg.get("hats") or 0) + 1)),
        "dpad_buttons": not sinput and (cfg.get("buttons") or 0) >= 16,
    }


def rest(cfg):
    """{axis: value} with every axis in the middle and SInput's triggers let go. RESET puts every axis at 0, which on a
    profile that runs from 0 up is one end: a stick in the corner."""
    c = controls(cfg)
    lo, hi = cfg.get("axesMin", 0), cfg.get("axesMax", 0)
    return {a: lo if a in c["triggers"] else _axis(0.0, lo, hi) for a in cfg.get("axes") or []}


def _axis(u, lo, hi):
    """-1..1 to the profile's own range."""
    return round(lo + (max(-1.0, min(1.0, u)) + 1) / 2 * (hi - lo))


def _circle(t, turns=1.0, phase=0.0):
    a = 2 * math.pi * (turns * t / SCENE_S) + phase
    return math.sin(a), -math.cos(a)


def _eight(t):
    a = 2 * math.pi * t / SCENE_S
    return math.sin(a), math.sin(2 * a)


def _ease(t, s=0.25):
    """0 to 1 and back over a scene, so a figure grows out of the middle instead of jumping to its edge."""
    return max(0.0, min(1.0, t / s, (SCENE_S - t) / s))


def scenes(cfg, rng, secs):
    """A function of the time: {control: value} for every control the play moves. A control is ("axis", name),
    ("button", n) or ("hat", k). `rng` (random.Random) picks the scenes, so a seed gives the same play again."""
    c = controls(cfg)
    buttons, hats = c["buttons"], c["hats"]
    lo, hi = cfg.get("axesMin", 0), cfg.get("axesMax", 0)
    n = max(1, math.ceil(secs / SCENE_S))
    # Circles and the direction pad first, always: the rest in an order of the seed's.
    more = ["eight", "mirror", "sweep", "mash"]
    order = ["circle", "dpad"]
    while len(order) < n:
        rng.shuffle(more)
        order += more
    turn = [rng.choice((-1, 1)) * rng.choice((1, 1.5, 2)) for _ in range(n)]
    # Mashing: (button, down at, held for), some overlapping.
    mash = [
        (rng.choice(buttons[:8]), rng.uniform(0.1, SCENE_S - 0.5), rng.uniform(0.08, 0.3))
        for _ in range(9 if buttons else 0)
    ]

    def at(t):
        i = min(int(t / SCENE_S), n - 1)
        s = min(t - i * SCENE_S, SCENE_S)
        scene, e, part = order[i], _ease(s), min(s / SCENE_S, 0.999)
        left = right = (0.0, 0.0)
        swing, down, hat = 0.0, set(), {}
        if scene == "circle":  # the left stick round, the buttons one after another
            left = _circle(s, turn[i])
            down = {buttons[int(part * len(buttons))]} if buttons else set()
        elif (
            scene == "dpad"
        ):  # every hat round its eight directions, and the direction-pad buttons with them
            d = int(part * 8) + 1
            hat = dict.fromkeys(hats, d)
            down = DPAD_BUTTONS[d] if c["dpad_buttons"] else set()
        elif (
            scene == "eight"
        ):  # a figure of eight on the right stick, the last hat turning the other way
            right = _eight(s)
            hat = {h: 8 - int(part * 8) for h in hats[-1:]}
        elif scene == "mirror":  # both sticks, opposite ways
            left, right = _circle(s, turn[i]), _circle(s, -turn[i], math.pi)
        elif (
            scene == "sweep"
        ):  # slowly side to side with the triggers and whatever other axes, two buttons held
            left = (math.sin(2 * math.pi * part), 0.0)
            swing = math.sin(2 * math.pi * part)
            down = set(buttons[:2]) if 0.4 < s < 1.4 else set()
        else:  # mash: a fight, buttons over each other and the stick thrown about
            left = _circle(s, 0.5, math.floor(s / 0.4) * 2.1)
            down = {b for b, start, held in mash if start <= s < start + held}
        out = {}
        for (xs, ys), (px, py) in ((c["left"], left), (c["right"], right)):
            out.update({("axis", a): _axis(px * e, lo, hi) for a in xs})
            out.update({("axis", a): _axis(py * e, lo, hi) for a in ys})
        out.update({("axis", a): _axis(swing * e, lo, hi) for a in c["others"]})
        out.update({("axis", a): _axis(2 * abs(swing) * e - 1, lo, hi) for a in c["triggers"]})
        out.update({("button", b): int(b in down) for b in buttons})
        out.update({("hat", h): hat.get(h, 0) for h in hats})
        return out

    return at


def command(control, value):
    kind, which = control
    if kind == "button":
        return f"{'PRESS' if value else 'RELEASE'} {which}"
    return f"{'AXIS' if kind == 'axis' else 'HAT'} {which} {value}"


class Tracker:
    """Checks the reports off against the commands. `state` gives a report's {control: value}, as sent() takes them."""

    def __init__(self, start):
        self.now = dict(start)  # what the board has been told
        self.sent_states = []  # (state, sent at, control), in order
        self.next = 0  # the first one no report has shown
        self.start = dict(start)
        self.last = dict(start)
        self.again = 0  # how many had been sent when the last state came once more (0: it hasn't)
        self.lags, self.missed_by, self.extra = [], {}, 0

    def sent(self, changes, t, control):
        """A command about to go out: `changes` is what it makes different."""
        self.now = {**self.now, **changes}
        self.sent_states.append((self.now, t, control))

    def got(self, state, t):
        if state == self.last:
            # A heartbeat, or a release whose press was lost. Which one only shows later: _missed() uses it.
            self.again = len(self.sent_states)
            return
        before, self.last = self.last, state
        for j in range(self.next, min(len(self.sent_states), self.next + WINDOW)):
            if self.sent_states[j][0] == state:
                self._missed(self.next, j, before)
                self.lags.append((t - self.sent_states[j][1]) * 1000)
                self.next = j + 1
                return
        self.extra += 1

    def _missed(self, a, b, last):
        """Count states a..b-1 as missed. But if `last`, the state before them, came again, the newest of them that is
        that same state, and was sent by then, did arrive: only what was between the two is lost. Returns that one's
        place, or None."""
        same = [i for i in range(a, min(b, self.again)) if self.sent_states[i][0] == last]
        arrived = same[-1] if same else None
        self.again = 0
        for i in range(a, b):
            control = self.sent_states[i][2]
            if i != arrived:
                self.missed_by[control] = self.missed_by.get(control, 0) + 1
        return arrived

    def waiting(self):
        return len(self.sent_states) - self.next

    def done(self):
        return self.next == len(self.sent_states)

    def result(self):
        """Call once, at the end: what no report has shown by now is missed. `rest`: the last command's state arrived,
        and it is the one the play started from (everything at rest)."""
        n, done = len(self.sent_states), self.done()
        arrived = self._missed(self.next, n, self.last)
        rest = (done or arrived == n - 1) and self.now == self.last == self.start
        self.next = n
        s = sorted(self.lags)
        pct = lambda p: round(s[round(p / 100 * (len(s) - 1))], 3) if s else None  # noqa: E731
        return {
            "inputs": len(self.sent_states),
            "missed": sum(self.missed_by.values()),
            "extra": self.extra,
            "lag_p50": pct(50),
            "lag_p99": pct(99),
            "rest": int(rest),
        }
