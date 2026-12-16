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


def _hid_name_of(path):
    """HID_NAME of the HID device behind /dev/input/eventN -- the name the board advertises -- or "" if none."""
    try:
        with open(f"/sys/class/input/{os.path.basename(path)}/device/device/uevent") as f:
            for line in f:
                if line.startswith("HID_NAME="):
                    return line.rstrip("\n").split("=", 1)[1]
    except OSError:
        pass
    return ""


# BTN_DIGI .. BTN_TOOL_QUADTAP: a touchpad's or pen's BTN_TOUCH / BTN_TOOL_*. Inside the joystick-to-trigger-happy
# range, but hid-input never maps a gamepad button there (HID buttons go to 0x120-0x13f and BTN_TRIGGER_HAPPY).
_DIGITIZER_KEYS = range(ecodes.BTN_DIGI, ecodes.BTN_DIGI + 0x10)


def _has_gamepad_buttons(key_codes):
    """Any joystick/gamepad button code (BTN_JOYSTICK .. BTN_TRIGGER_HAPPY64), not counting a touchpad's touch keys."""
    return any(
        ecodes.BTN_JOYSTICK <= c <= ecodes.BTN_TRIGGER_HAPPY1 + 63 and c not in _DIGITIZER_KEYS
        for c in key_codes
    )


def _is_dut(dev, name_contains):
    """The node belongs to the DUT: its own name matches, or its HID device's does. A kernel driver may name its
    input devices itself -- linux-hid-sinput's are "SInput Gamepad" / "SInput IMU" / "SInput Touchpad", and it
    auto-loads for an SInput board -- while the HID device keeps the advertised name."""
    return name_matches(dev.name, name_contains) or name_matches(
        _hid_name_of(dev.path), name_contains
    )


def _newest_first(paths):
    """/dev/input/eventN paths, the newest HID device behind them first. bluetoothd can leave a stale UHID device
    behind with the same name (see hil.hidraw.find_node); the live link's is the most recent one."""
    return sorted(paths, key=_hid_seq_of, reverse=True)


def find_gamepad(name_contains, timeout=25.0):
    """The DUT can expose several event nodes (gamepad, consumer control, ...; under linux-hid-sinput also an IMU and
    a touchpad). Return the one that carries gamepad buttons and stick axes, else one with any keys and stick axes,
    else one with gamepad buttons only (of the newest HID device, should there be a stale one with the same name).
    A node is the DUT's when its name or its HID device's name matches (see _is_dut)."""
    deadline = time.time() + timeout
    last_seen = []
    while time.time() < deadline:
        last_seen = []
        keys_sticks = (
            None  # keys and sticks but no gamepad buttons (a touchpad: BTN_TOUCH + ABS_X/Y)
        )
        fallback = None  # a gamepad-buttons-only node, used only if nothing better shows up
        newest = None  # the HID device every candidate must belong to: the first (newest) match's
        for path in _newest_first(evdev.list_devices()):
            dev = _open(path)
            if dev is None:
                continue
            if _is_dut(dev, name_contains):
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
                has_gamepad_keys = _has_gamepad_buttons(caps.get(ecodes.EV_KEY, []))
                if has_gamepad_keys and stick_axes:
                    for d in (keys_sticks, fallback):
                        if d is not None:
                            d.close()
                    return dev
                if ecodes.EV_KEY in caps and stick_axes and keys_sticks is None:
                    keys_sticks = dev
                    continue  # keep it open
                if has_gamepad_keys and fallback is None:
                    fallback = dev
                    continue  # keep it open
            dev.close()
        # a buttons-only profile (maxbtn) has no stick axes at all
        for d, other in ((keys_sticks, fallback), (fallback, keys_sticks)):
            if d is not None:
                if other is not None:
                    other.close()
                return d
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
        if _is_dut(dev, name_contains):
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
