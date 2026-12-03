"""Locate the DUT's evdev node and capture input events from it."""

import os
import select
import time

import evdev
from evdev import ecodes

from hil import config
from hil.names import name_matches

# ABS_HAT0X..ABS_HAT3Y -- the 8 hat axis codes, kept separate from stick axes.
HAT_ABS_CODES = {
    ecodes.ABS_HAT0X,
    ecodes.ABS_HAT0Y,
    ecodes.ABS_HAT1X,
    ecodes.ABS_HAT1Y,
    ecodes.ABS_HAT2X,
    ecodes.ABS_HAT2Y,
    ecodes.ABS_HAT3X,
    ecodes.ABS_HAT3Y,
}


# HIL_EVDEV_TRACE=1 logs every collect() window with its events (time after the window opened,
# type/code=value), to follow where a missing event went.
_TRACE = os.environ.get("HIL_EVDEV_TRACE") == "1"

_settle_scale = None


def settle_scale():
    """How much longer collect() waits on this host: $HIL_EVDEV_SETTLE_SCALE, else
    rig.evdev_settle_scale from hil_config(.local).toml, else 1. A slow BLE host (a Pi 3B+)
    can hand an input event to evdev later than the default quiet window, and the next
    step's drain() then throws it away as if the report never came."""
    global _settle_scale
    if _settle_scale is None:
        raw = os.environ.get("HIL_EVDEV_SETTLE_SCALE") or config.get("rig.evdev_settle_scale", 1)
        try:
            _settle_scale = max(1.0, float(raw))
        except (TypeError, ValueError):
            raise ValueError(f"evdev settle scale must be a number >= 1, got {raw!r}") from None
    return _settle_scale


def _open(path):
    try:
        return evdev.InputDevice(path)
    except OSError:
        return None


def find_gamepad(name_contains, timeout=25.0):
    """The DUT can expose several event nodes (gamepad, consumer control, ...).
    Return the one that carries both keys and stick axes."""
    deadline = time.time() + timeout
    last_seen = []
    while time.time() < deadline:
        last_seen = []
        fallback = None  # a keys-only node, used only if nothing better shows up
        for path in evdev.list_devices():
            dev = _open(path)
            if dev is None:
                continue
            if name_matches(dev.name, name_contains):
                last_seen.append(dev.name)
                caps = dev.capabilities()
                abs_codes = {c for c, _ in caps.get(ecodes.EV_ABS, [])}
                stick_axes = abs_codes - HAT_ABS_CODES
                has_gamepad_keys = any(
                    ecodes.BTN_JOYSTICK <= c <= ecodes.BTN_TRIGGER_HAPPY1 + 63
                    for c in caps.get(ecodes.EV_KEY, [])
                )
                if ecodes.EV_KEY in caps and stick_axes:
                    return dev
                if has_gamepad_keys and fallback is None:
                    fallback = dev
                    continue  # keep it open
            dev.close()
        # a buttons-only profile (maxbtn) has no stick axes at all
        if fallback is not None:
            return fallback
        time.sleep(0.5)
    raise TimeoutError(
        f"no gamepad evdev node matching {name_contains!r} within {timeout}s "
        f"(saw: {last_seen or 'nothing'})"
    )


def find_all_nodes(name_contains):
    out = []
    for path in evdev.list_devices():
        dev = _open(path)
        if dev is None:
            continue
        if name_matches(dev.name, name_contains):
            out.append(dev)
        else:
            dev.close()
    return out


class Capture:
    """Thin event collector around one InputDevice."""

    def __init__(self, dev):
        self.dev = dev
        # The last collect()'s window (start, end), so drain() can tell a late event from a stale one.
        self._window = None
        # (key|abs, code, value, seconds after the window closed) for each late event drain() threw away.
        self.late = []
        # SYN_DROPPED markers seen (the kernel's event buffer for this reader overflowed).
        self.dropped = 0

    def drain(self, ev_type=None):
        """Discard queued events; returns how many there were (only those of `ev_type`, if given).

        A key or axis event stamped after the last collect() started arrived too late for that
        collect: it is logged and kept in `self.late`, since otherwise it would look like a report
        that never came."""
        n = 0
        try:
            while (e := self.dev.read_one()) is not None:
                n += ev_type is None or e.type == ev_type
                self._note_dropped(e, "drain")
                self._note_late(e)
        except BlockingIOError:
            pass
        return n

    def _note_dropped(self, e, where):
        """SYN_DROPPED: this reader's kernel buffer overflowed and the kernel threw events
        away. The suite otherwise ignores EV_SYN, so a lost report would look like one that
        never came."""
        if e.type == ecodes.EV_SYN and e.code == ecodes.SYN_DROPPED:
            self.dropped += 1
            print(
                f"[evdev] SYN_DROPPED in {where} at {e.timestamp():.3f}: kernel buffer overflowed",
                flush=True,
            )

    def _note_late(self, e):
        if self._window is None or e.type not in (ecodes.EV_KEY, ecodes.EV_ABS):
            return
        start, end = self._window
        ts = e.timestamp()
        if ts < start:
            return
        kind = "key" if e.type == ecodes.EV_KEY else "abs"
        self.late.append((kind, e.code, e.value, ts - end))
        print(
            f"[evdev] late event drained: {kind} {e.code}={e.value}, "
            f"{ts - start:.3f}s after collect started, {ts - end:+.3f}s after it ended",
            flush=True,
        )

    def collect(self, settle=0.35, hard_timeout=2.0):
        """Read events until the stream goes quiet for `settle` seconds (both times scaled by
        settle_scale() on a slow host)."""
        scale = settle_scale()
        settle, hard_timeout = settle * scale, hard_timeout * scale
        events = []
        start = time.time()
        last = time.time()
        while True:
            budget = min(settle, hard_timeout - (time.time() - start))
            if budget <= 0:
                break
            r, _, _ = select.select([self.dev.fd], [], [], budget)
            if not r:
                break
            got = False
            for e in self.dev.read():
                self._note_dropped(e, "collect")
                if e.type in (ecodes.EV_KEY, ecodes.EV_ABS):
                    events.append(e)
                    got = True
            if got:
                last = time.time()
            if time.time() - last >= settle:
                break
        self._window = (start, time.time())
        if _TRACE:
            got = " ".join(
                f"{e.timestamp() - start:.3f}:{e.type}/{e.code}={e.value}" for e in events
            )
            print(
                f"[evdev] collect {start:.3f} +{self._window[1] - start:.3f}s: {got or '-'}",
                flush=True,
            )
        return events

    @staticmethod
    def key_changes(events):
        """code -> last value seen (1 down, 0 up)."""
        return {e.code: e.value for e in events if e.type == ecodes.EV_KEY}

    @staticmethod
    def abs_changes(events):
        return {e.code: e.value for e in events if e.type == ecodes.EV_ABS}
