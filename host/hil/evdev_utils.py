"""Locate the DUT's evdev node and capture input events from it."""

import os
import select
import time

import evdev
from evdev import ecodes

from hil import config
from hil.hidraw import hid_seq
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


def _hid_seq_of(path):
    """The kernel's HID sequence number of the device behind /dev/input/eventN (-1 if none)."""
    return hid_seq(f"/sys/class/input/{os.path.basename(path)}/device/device")


def _newest_first(paths):
    """/dev/input/eventN paths, the newest HID device behind them first. bluetoothd can leave a stale UHID device
    behind with the same name (see hil.hidraw.find_node); the live link's is the most recent one."""
    return sorted(paths, key=_hid_seq_of, reverse=True)


def find_gamepad(name_contains, timeout=25.0):
    """The DUT can expose several event nodes (gamepad, consumer control, ...).
    Return the one that carries both keys and stick axes (of the newest HID
    device, should there be a stale one with the same name)."""
    deadline = time.time() + timeout
    last_seen = []
    while time.time() < deadline:
        last_seen = []
        fallback = None  # a keys-only node, used only if nothing better shows up
        newest = None  # the HID device every candidate must belong to: the first (newest) match's
        for path in _newest_first(evdev.list_devices()):
            dev = _open(path)
            if dev is None:
                continue
            if name_matches(dev.name, name_contains):
                seq = _hid_seq_of(path)
                if newest is None:
                    newest = seq
                elif seq != newest:
                    # an older (stale) HID device: never its nodes, even as a fallback
                    dev.close()
                    continue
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

    def drain(self, ev_type=None):
        """Discard queued events; returns how many there were (only those of `ev_type`, if given)."""
        n = 0
        try:
            while (e := self.dev.read_one()) is not None:
                n += ev_type is None or e.type == ev_type
        except BlockingIOError:
            pass
        return n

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
                if e.type in (ecodes.EV_KEY, ecodes.EV_ABS):
                    events.append(e)
                    got = True
            if got:
                last = time.time()
            if time.time() - last >= settle:
                break
        return events

    @staticmethod
    def key_changes(events):
        """code -> last value seen (1 down, 0 up)."""
        return {e.code: e.value for e in events if e.type == ecodes.EV_KEY}

    @staticmethod
    def abs_changes(events):
        return {e.code: e.value for e in events if e.type == ecodes.EV_ABS}
