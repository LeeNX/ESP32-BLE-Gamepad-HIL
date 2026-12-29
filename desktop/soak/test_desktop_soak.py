"""Idle soak on a desktop host: one board, short cycles, for as long as the computer sits idle -- the rig's and the
Pi's soak session (host/hil/soakcycle.py runs it, with the same rows, session.json and end rules), with the host's
own Bluetooth as the BLE host. hidapi, bleak and the board's serial channel are the same on every host; what isn't
(the idle time, which HID device is the board's, the Bluetooth stack's memory) is hostos's. Written on macOS, the
only host it has run on so far; the lane names the OS (<host>/macos/<board>).

Not part of the desktop suite: pytest.ini's testpaths is tests/, so only a run that names this file collects it.
desktop/unattended.py does, with the settings in the environment (soakcycle.py lists them), once the board answers
on serial and its link is up. Run by hand:

    cd desktop && HIL_SOAK_DIR=results/soak-try HIL_SOAK_RUN_S=300 .venv/bin/python -m pytest \\
        soak/test_desktop_soak.py --no-flash --port=/dev/cu.usbmodem11101 --profile=default -p no:cacheprovider

The macOS half of a cycle:

  - paced button / axis / hat events, each timed from the serial write to the first input report (hidapi) that
    differs from the one before it with the same report ID: a userspace read, so a few ms higher than the rig's
    evdev timestamps (latency.py has the caveat);
  - a battery level set and read back over GATT (bleak, CoreBluetooth);
  - an Output and Feature report round trip through hidapi, on a profile that has them (macOS round-trips the
    Feature report's full length, unlike Linux hidraw: tests/test_feature_report.py);
  - a kept-bond reconnect every HIL_SOAK_RECONNECT_EVERY cycles, dropped from the board's side: macOS has no way to
    drop a BLE HID link short of forgetting the device (blueutil's --disconnect doesn't see BLE links), so the board
    is given an accept list that leaves this Mac out (`ALLOW`, which disconnects it and keeps the bond), then its
    own list back, and macOS brings the bonded link back by itself (about 1 s, the HID device about 1 s later). Timed
    from the list put back to the HID device open again.
    Firmware without `IDENT?` doesn't reconnect. A link that drops by itself is counted, and waited for too.

What a session's session.json adds on the Mac: `hid` (the HID device it opened, and the report format it reads:
the library's layout, or SInput's own) and `input_diag` (per input kind: samples, drops, and for the drops the
report IDs read meanwhile and the last report seen), so a session full of drops shows whether the board sent nothing
or the reports didn't match. pytest runs it with -s, so the [soak] lines land in pytest.log too.

The session gives way when someone uses the Mac (keyboard, mouse or trackpad input within HIL_SOAK_USER_IDLE_S,
default 30 s; a gamepad's input doesn't count) or a rig-style yield request appears, and ends "preempted".

HIL_SOAK_WATCH=1 (unattended.py --watch) is for watching the board in a browser meanwhile: the board is opened shared,
which macOS needs, and the session doesn't stop for someone at the computer.
"""

import os
import pathlib
import random
import socket
import time

import hidgamepad
import hostos
import pytest
import soakplay
from hidgamepad import drain, read_after

from hil import sinput_bits, soakcycle
from hil.serialdev import ConnectionTimeoutError, SerialError

WATCH = soakcycle.env("HIL_SOAK_WATCH", 0) != 0
USER_IDLE_S = 0 if WATCH else soakcycle.env("HIL_SOAK_USER_IDLE_S", 30)
RECOVER_S = 120  # how long a dropped link gets to come back before the session ends as an error
# An address no host has (locally administered): an accept list of only this one keeps every host off.
NOBODY = "02:00:00:00:00:01"


def preempt():
    """Stop for a yield request (as on the rig) or for someone back at the computer."""
    soakcycle.yield_check()
    if USER_IDLE_S <= 0:
        return
    idle = hostos.idle_seconds()
    if idle is None:
        # Can't tell whether someone is there: stop, rather than send them gamepad input (unattended.py doesn't
        # start a session without a reading either).
        raise soakcycle.Preempted(f"{hostos.MACHINE}'s idle time is unreadable")
    if idle < USER_IDLE_S:
        raise soakcycle.Preempted(f"{hostos.MACHINE} is in use (input {idle:.0f} s ago)")


def _stim(kind, cfg, which):
    """The command for transition i of one input kind on control `which`: as the rig's hil/latency.py sends them."""
    if kind == "button":
        return lambda i: f"{'TPRESS' if i % 2 == 0 else 'TRELEASE'} {which}"
    if kind == "axis":
        lo, hi = cfg["axesMin"], cfg["axesMax"]
        a, b = lo + (hi - lo) // 5, hi - (hi - lo) // 5
        return lambda i: f"AXIS {which} {b if i % 2 else a}"
    return lambda i: f"HAT {which} {1 if i % 2 else 5}"


# The library's generic report (BleGamepad::sendGenericReport), after the report ID: the button bytes, one byte of
# special buttons if any, the axes in this order (CONFIG? lists them in its own: x,y,z,rx,ry,rz,s1,s2), 2 bytes each,
# the simulation controls, 2 bytes each, then one byte per hat, the last hat first. hil_runner enables no gyro or
# accelerometer fields. RSIZE? gives the report's size, which a layout worked out from CONFIG? must match.
LIBRARY_AXIS_ORDER = ("x", "y", "z", "rz", "rx", "ry", "s1", "s2")
# SInput's input report (BleSInput.h's SINPUT_IN_IDX_*, +1 for the report ID): left x/y, right x, left trigger, as
# the suite's SDL steps map them (AXIS x -> leftx, z -> rightx, rx -> lefttrigger), and right y, right trigger; the hat is the d-pad's bits.
SINPUT_AXIS_AT = {"x": 7, "y": 9, "z": 11, "rz": 13, "rx": 15, "ry": 17}
SINPUT_DPAD = (3, 1, 0xF0)


def _names(v):
    return [] if v in (None, "", "none") else v.split(",")


def report_format(cfg, report_size=None):
    """Where this profile's gamepad input sits in a hidapi input report (byte 0 is the report ID):
    rid       the gamepad input report's ID
    button    (byte, mask) of button 1
    ignore    bytes that change on every report, so a change there isn't a sign of the stimulus
    fields    per input kind the soak drives, (first byte, length, mask or None) of the control it stimulates: the
              axis CONFIG? lists first, and hat number `hats` (as _stim sends them); None when it can't be told,
              and a change anywhere in the report (outside `ignore`) counts, as `fields_why` says
    at        every control's place, {(kind, which): (first byte, length, mask or None)}, for taking them in turn
              (pick) and for the play (DesktopLink.play); without it (a layout not known) only the first ones are used
    The library's own layout uses CONFIG?'s reportId, button 1 at byte 1 bit 0, its fields worked out from CONFIG?
    and checked against `report_size` (RSIZE?'s report). SInput has its own (the library's BleSInput.h, whose
    payload indices are hidapi's minus 1): Input Report 0x01 whatever CONFIG? says, buttons_0 at byte 3 with South
    (button 1) at bit 0, and a 4-byte IMU timestamp at bytes 19-22 that every report renews."""
    axis = (cfg.get("axes") or [None])[0]
    hats = cfg.get("hats") or 0
    if cfg.get("profile") == "sinput":
        fields = {"axis": (SINPUT_AXIS_AT[axis], 2, None) if axis in SINPUT_AXIS_AT else None}
        fields["hat"] = SINPUT_DPAD if hats else None
        why = (
            ""
            if fields["axis"] or not axis
            else f"axis {axis!r} has no known place in SInput's report"
        )
        return {
            "layout": "sinput",
            "rid": 1,
            "button": (3, 0x01),
            "ignore": (19, 20, 21, 22),
            "fields": fields,
            "fields_why": why,
            "at": {
                **{
                    ("button", n): (sinput_bits.FIELD_BYTE + bit // 8, 1, 1 << bit % 8)
                    for n, bit in sinput_bits.LIB_BIT.items()
                    if n <= cfg.get("buttons", 0)
                },
                **{
                    ("axis", a): (SINPUT_AXIS_AT[a], 2, None)
                    for a in cfg.get("axes") or []
                    if a in SINPUT_AXIS_AT
                },
                **({("hat", 1): SINPUT_DPAD} if hats else {}),
            },
        }
    rid = int(cfg["_raw"].split("reportId=")[1].split(" ")[0])
    fmt = {"layout": "library", "rid": rid, "button": (1, 0x01), "ignore": (), "at": {}}
    off = 1 + (cfg.get("buttons", 0) + 7) // 8 + (1 if _names(cfg.get("special")) else 0)
    enabled = [a for a in LIBRARY_AXIS_ORDER if a in (cfg.get("axes") or [])]
    axis_at = {a: off + 2 * i for i, a in enumerate(enabled)}
    hats_at = off + 2 * len(enabled) + 2 * len(_names(cfg.get("sim")))
    size = hats_at + hats - 1  # without the report ID, as RSIZE? counts it
    if report_size is None:
        fmt.update(
            fields={"axis": None, "hat": None}, fields_why="no RSIZE? to check the layout against"
        )
    elif size != report_size:
        fmt.update(
            fields={"axis": None, "hat": None},
            fields_why=f"the layout from CONFIG? is {size} bytes, RSIZE? says {report_size}",
        )
    else:
        fmt["fields"] = {
            "axis": (axis_at[axis], 2, None) if axis in axis_at else None,
            # Hat k is at hats_at + (hats - k), the last hat first; _stim drives hat number `hats`.
            "hat": (hats_at, 1, None) if hats else None,
        }
        fmt["fields_why"] = ""
        fmt["at"] = {
            **{
                ("button", n): (1 + (n - 1) // 8, 1, 1 << (n - 1) % 8)
                for n in range(1, cfg.get("buttons", 0) + 1)
            },
            **{("axis", a): (at, 2, None) for a, at in axis_at.items()},
            **{("hat", k): (hats_at + hats - k, 1, None) for k in range(1, hats + 1)},
        }
    return fmt


def _masked(fmt, r):
    return None if r is None else bytes(b for i, b in enumerate(r) if i not in fmt["ignore"])


def _field(f, r):
    start, n, mask = f
    if len(r) < start + n:
        return None
    v = r[start : start + n]
    return v[0] & mask if mask is not None else bytes(v)


def changed(fmt, kind, r, prev):
    """Whether `r` (the gamepad report) shows the stimulated axis or hat changed from `prev`, the last report with its
    ID; with no known field for the kind, whether anything outside fmt["ignore"] changed. No `prev`: changed."""
    if prev is None:
        return True
    f = (fmt.get("fields") or {}).get(kind)
    if f is None:
        return _masked(fmt, r) != _masked(fmt, prev)
    return _field(f, r) != _field(f, prev)


# The d-pad's bits in SInput's report for HAT's 1..8, up and then clockwise (0: centred).
DPAD = {0: 0x00, 1: 0x10, 2: 0x90, 3: 0x80, 4: 0xA0, 5: 0x20, 6: 0x60, 7: 0x40, 8: 0x50}


def pick(cfg, fmt, cycle):
    """The controls a cycle's timed part uses, by kind: button 1, the first axis and the last hat in cycle 1, then each
    cycle the next of each. Only those whose place in the report is known."""
    at, out, i = fmt["at"], {}, cycle - 1
    for kind, first, every in (
        ("button", 1, range(1, cfg.get("buttons", 0) + 1)),
        ("axis", (cfg.get("axes") or [None])[0], cfg.get("axes") or []),
        ("hat", cfg.get("hats") or None, range(cfg.get("hats") or 0, 0, -1)),
    ):
        known = [w for w in every if (kind, w) in at]
        out[kind] = known[i % len(known)] if known else first
    return out


def aim(fmt, picked):
    """`fmt` reading the picked controls."""
    at, fields = fmt["at"], dict(fmt["fields"])
    for kind in ("axis", "hat"):
        if (kind, picked[kind]) in at:
            fields[kind] = at[kind, picked[kind]]
    b = at.get(("button", picked["button"]))
    return {**fmt, "fields": fields, "button": (b[0], b[2]) if b else fmt["button"]}


def value_at(fmt, control, r):
    """What report `r` says control (kind, which) is, in the serial commands' numbers."""
    start, n, mask = fmt["at"][control]
    if control[0] == "axis":
        return int.from_bytes(r[start : start + n], "little", signed=True)
    v = r[start] if mask is None else r[start] & mask
    if control[0] == "button":
        return int(bool(v))
    return {bits: d for d, bits in DPAD.items()}.get(v, -1) if mask is not None else v


def button_down(fmt, r):
    """True if `r` is the gamepad report with the button `fmt` reads (button 1, or aim()'s) down, False if up, None if it isn't the gamepad report."""
    byte, mask = fmt["button"]
    if not r or r[0] != fmt["rid"] or len(r) <= byte:
        return None
    return bool(r[byte] & mask)


def open_mine(hid, ids, addr):
    """The board's own HID device (usage page 1, usage 5), by its Bluetooth address (`ADDR?`): the one the OS made for
    that address (hostos.hid_paths), so no other board can be taken for it, whatever the names. No fallback
    to its name or to "the one device with this VID/PID" (hidgamepad.open_dut has it): after a drop that could be
    another board, before this one's is back. Used at the start and in recovery alike, so a session that starts can
    recover."""
    paths = hostos.hid_paths(addr)
    if paths is None:
        raise OSError(
            f"can't tell which HID device is the board's (the OS gave no HID devices for {addr})"
        )
    mine = [
        e
        for e in hid.enumerate(*ids)
        if e.get("path") in paths and (e["usage_page"], e["usage"]) == (1, 5)
    ]
    if len({e["path"] for e in mine}) != 1:
        raise OSError(f"{len(mine)} HID devices for {addr} with this VID/PID")
    h = hid.device()
    h.open_path(mine[0]["path"])
    return h, mine[0]


class DesktopLink:
    """hil/soakcycle.py's link on a desktop host: hidapi for input and reports, the board's CONN? for the link, bleak for
    GATT."""

    def __init__(self, dut, hid, h, name, ids, preempt=preempt, fmt=None, addr=None):
        self.takes_pace = True  # latency() has settle= and budget_s=
        self.dut, self.hid, self.h, self.name, self.ids = dut, hid, h, name, ids
        self.addr = addr or hidgamepad.board_addr(dut)
        self.fmt = fmt or report_format(dut.config(), _report_size(dut))
        # Per input kind, over the session: samples, drops, and for the drops what was read instead (session.json).
        self.diag = {}
        # IDENT? and ALLOW: firmware that has the accept list can drop the link from its side.
        self.can_reconnect = dut.ident() is not None
        # Checked before each burst of input too, not only in the idle wait: someone back at the Mac gets no more
        # gamepad input than one input kind's samples (a few seconds).
        self.preempt = preempt
        self.picked = pick(dut.config(), self.fmt, 1)
        self.last = {}  # report ID -> the last input report seen with it
        self.stale = (
            False  # a read on the HID handle failed: reopen it, even if the link is (back) up
        )

    def _read(self, timeout_ms):
        try:
            r = self.h.read(64, timeout_ms)
        except OSError:
            self.stale = True
            raise
        if not r:
            return None
        r = bytes(r)
        self.last[r[0]] = r
        return r

    def alive(self):
        # A SerialError goes up: a dead serial port ends the session as an error, it isn't a Bluetooth drop.
        return not self.stale and self.connected()

    def connected(self):
        return self.dut.connected()

    def lost(self, exc):
        """A failed HID read is a lost link, whatever CONN? says by now (macOS can bring the link back within the
        read's own timeout, and the old handle stays dead): recover() reopens it. Anything else, if the board says
        it has no link."""
        if self.stale:
            return True
        try:
            return not self.dut.connected()
        except SerialError:
            return False  # the serial side failed too: not a link drop, raise it

    def drain(self):
        self.h.set_nonblocking(True)
        try:
            while self._read(0):
                pass
        finally:
            self.h.set_nonblocking(False)

    def quiet(self, quiet_s=0.1, most_s=1.0):
        """Read until no input report has come for `quiet_s` (at most `most_s`): a report still in flight, from a
        command before this one (the cycle's RESET), is read here and not taken for the next stimulus's."""
        end = time.monotonic() + most_s
        while time.monotonic() < end and self._read(int(quiet_s * 1000)) is not None:
            pass

    def latency(self, dut, kind, cfg, n, settle=0.03, timeout_s=1.5, budget_s=None):
        # From the call, so the waits below count too.
        stop = None if budget_s is None else time.monotonic() + budget_s
        line = _stim(kind, cfg, self.picked[kind])
        fmt = aim(self.fmt, self.picked)
        e2e, dropped = [], 0
        d = self.diag.setdefault(
            kind, {"samples": 0, "dropped": 0, "read_while_dropped": {}, "last_report": None}
        )
        self.preempt()
        self.quiet()
        # Counted as each sample is sent and each drop as it is confirmed, so a burst cut short (someone at the Mac,
        # a failed HID read) leaves counts for what actually ran.
        sent = 0
        for i in range(n):
            # Out of time: no new press and release (or there and back), none at all if the time was gone already. A
            # started pair keeps its full waits: a shorter one couldn't tell a dropped input from a late one. So a
            # dropped or late input, or a slow serial reply, can run past the budget, by what's left of that pair.
            if stop is not None and i % 2 == 0 and time.monotonic() >= stop:
                break
            sent += 1
            self.drain()
            before = dict(self.last)
            t0 = time.perf_counter()
            d["samples"] += 1
            dut.send(line(i), flush=False)  # no flush: it blocks on the bridge, past the event
            deadline = time.perf_counter() + timeout_s
            got, read = None, []
            while got is None:
                budget = int((deadline - time.perf_counter()) * 1000)
                if budget <= 0:
                    break
                r = self._read(budget)
                if r is None:
                    continue
                read.append(r)
                if _masked(fmt, r) == _masked(fmt, before.get(r[0])):
                    continue
                # The gamepad report with the change asked for. A button is checked bit by bit (report_format's
                # button 1); an axis or hat by a change in its own field (report_format's fields), else by a change
                # in the report outside the bytes every report renews.
                if r[0] == fmt["rid"] and (
                    button_down(fmt, r) == (i % 2 == 0)
                    if kind == "button"
                    else changed(fmt, kind, r, before.get(r[0]))
                ):
                    got = time.perf_counter()
            try:
                dut.reply(line(i))  # after the timing: a bridge can hold the reply back
            except SerialError:
                dut.command("PING", prefixes=("PONG",), retries=0)  # resync past a late reply
            if got is None:
                dropped += 1
                d["dropped"] += 1
                by = d.setdefault("dropped_by", {})
                by[str(self.picked[kind])] = by.get(str(self.picked[kind]), 0) + 1
                seen = d["read_while_dropped"]
                for r in read:
                    seen[str(r[0])] = seen.get(str(r[0]), 0) + 1
                if read:
                    d["last_report"] = read[-1][:24].hex(" ")
                continue
            e2e.append((got - t0) * 1000)
            time.sleep(settle)
        # Back to rest before the next kind starts: left at its last value, a stick looks stuck in a browser meanwhile.
        # The next kind's quiet() reads this report. A button is up already (an even count).
        if kind == "axis":
            dut.axis(self.picked[kind], soakplay.rest(cfg)[self.picked[kind]])
        elif kind == "hat":
            dut.hat(self.picked[kind], 0)
        if dropped:
            print(
                f"[soak] {kind}: {dropped}/{sent} dropped; read meanwhile, by report ID: "
                f"{d['read_while_dropped'] or 'nothing'}; last {d['last_report']}; looking for ID "
                f"{fmt['rid']} ({fmt['layout']} layout)"
            )
        s = sorted(e2e)
        pct = (lambda p: round(s[min(len(s) - 1, round(p / 100 * (len(s) - 1)))], 3)) if s else None
        return {
            "n": sent,
            "dropped": dropped,
            "e2e": {"n": len(s), "p50": pct(50), "p99": pct(99)} if s else {"n": 0},
        }

    def pick(self, cfg, cycle):
        """Take the next control of each kind for this cycle's timed part; returns them by kind."""
        self.picked = pick(cfg, self.fmt, cycle)
        return self.picked

    def rest(self, dut, cfg):
        """RESET, then the sticks to the middle and the triggers let go, where RESET's 0 isn't that."""
        dut.reset()
        for axis, v in soakplay.rest(cfg).items():
            if v:
                dut.axis(axis, v)

    def play(self, dut, cfg, secs, seed):
        """Move the board like someone playing for `secs` (soakplay.py): Tracker's result, or None on a profile whose
        report layout isn't known. The board is at rest before and after."""
        if not self.fmt["at"]:
            return None
        at = soakplay.scenes(cfg, random.Random(seed), secs)
        watch = list(at(0.0))
        rid = self.fmt["rid"]

        def state(r):
            return {c: value_at(self.fmt, c, r) for c in watch}

        self.preempt()
        self.drain()
        # A report must show everything at rest first. RESET sends one even when nothing changes.
        middle = soakplay.rest(cfg)
        rest = {c: middle[c[1]] if c[0] == "axis" else 0 for c in watch}
        self.last.pop(rid, None)
        for _ in range(3):
            self.rest(dut, cfg)
            self.quiet()
            if rid in self.last and state(self.last[rid]) == rest:
                break
        else:
            seen = state(self.last[rid]) if rid in self.last else "no input report"
            print(f"[soak] play: skipped, not at rest after 3 RESETs: {seen}")
            return None
        track = soakplay.Tracker(rest)

        def read(until):
            """Every report that comes before `until`; at least what is waiting already."""
            while True:
                left = int((until - time.monotonic()) * 1000)
                r = self._read(max(0, left))
                if r is not None and r[0] == rid:
                    track.got(state(r), time.perf_counter())
                elif r is None and time.monotonic() >= until - 0.001:
                    return

        def send(line, changes, control):
            track.sent(changes, time.perf_counter(), control)
            dut.send(line, flush=False)
            try:
                answer = dut.reply(line)
            except SerialError:
                answer = dut.command(
                    line
                )  # again, on a resynced line: setting the same state twice is harmless
            if answer != "OK":
                raise SerialError(f"{line!r} -> {answer!r} during the play")
            read(0)  # what's waiting: macOS keeps only the last 30 reports nobody read
            full = (
                time.monotonic() + 0.25
            )  # not for ever: the last ones may be lost, and only a later one shows it
            while track.waiting() >= soakplay.ON_THE_WAY and time.monotonic() < full:
                read(time.monotonic() + 0.002)

        self.h.set_nonblocking(True)
        try:
            t0 = checked = time.monotonic()
            while (now := time.monotonic()) - t0 < secs:
                if now - checked > 1:
                    self.preempt()
                    checked = now
                for c, v in at(now - t0).items():
                    if track.now[c] != v:
                        send(soakplay.command(c, v), {c: v}, ":".join(map(str, c)))
                read(now + soakplay.FRAME_S)
            for c in watch:  # let go of everything
                if track.now[c] != rest[c]:
                    send(soakplay.command(c, rest[c]), {c: rest[c]}, ":".join(map(str, c)))
            end = time.monotonic() + 1.5
            while not track.done() and time.monotonic() < end:
                read(min(end, time.monotonic() + 0.05))
        except BaseException:
            try:
                self.rest(dut, cfg)  # nothing left pressed for whoever is at the computer
            except SerialError:
                pass
            raise
        finally:
            self.h.set_nonblocking(False)
        out = track.result()
        d = self.diag.setdefault("play", {"inputs": 0, "missed": 0, "extra": 0, "missed_by": {}})
        for k in ("inputs", "missed", "extra"):
            d[k] += out[k]
        for c, n in track.missed_by.items():
            d["missed_by"][c] = d["missed_by"].get(c, 0) + n
        if out["missed"] or out["extra"] or not out["rest"]:
            print(f"[soak] play: {out}; missed by control: {track.missed_by}; seed {seed!r}")
        return out

    def recover(self, preempt):
        """Wait for macOS to bring the bonded link back (it does that by itself), then reopen the HID device."""
        end = time.monotonic() + RECOVER_S
        while time.monotonic() < end:
            preempt()
            if self.dut.connected():  # a SerialError goes up, as in alive()
                try:
                    self.h.close()
                except Exception:  # noqa: BLE001 -- the old handle may be gone already
                    pass
                try:
                    self.h = self._open_mine()
                    self.last, self.stale = {}, False
                    return
                except OSError:
                    pass  # the link is up, its HID device not yet: try again
            time.sleep(5)
        raise RuntimeError(
            f"lost the link to {self.name!r}; macOS didn't bring it back in {RECOVER_S} s"
        )

    def _open_mine(self):
        return open_mine(self.hid, self.ids, self.addr)[0]

    def reconnect(self):
        """The kept-bond reconnect, dropped from the board's side: an accept list that leaves this Mac out disconnects
        it (the bond stays), then the board's own list again lets macOS bring the bonded link back by itself. Timed
        from the list put back to the HID device open again. Returns (seconds, error), error "" when it worked."""
        allow = self.dut.ident()["allow"]
        try:
            self.dut.set_allow([NOBODY])
            end = time.monotonic() + 10
            while self.dut.connected():
                if time.monotonic() > end:
                    return None, "the link never dropped"
                time.sleep(0.2)
        finally:
            self._restore_allow(allow)
        t = time.monotonic()
        try:
            self.h.close()
        except Exception:  # noqa: BLE001 -- the old handle is dead with the link
            pass
        while time.monotonic() - t < RECOVER_S:
            self.preempt()  # a yield request is seen here too, not only after up to RECOVER_S
            if self.dut.connected():
                try:
                    self.h = self._open_mine()
                    self.last, self.stale = {}, False
                    return round(time.monotonic() - t, 2), ""
                except OSError:
                    pass  # the link is up, its HID device not yet
            time.sleep(0.25)
        return None, f"macOS didn't bring the link back in {RECOVER_S} s"

    def _restore_allow(self, allow, tries=3):
        """Put the board's own accept list back, retrying (a write that fails, `ERR nvs`): a board left on NOBODY keeps
        every host off, and a later soak only finds no link. Raises, naming the list to restore, if it can't."""
        last = None
        for _ in range(tries):
            try:
                self.dut.set_allow(allow)
                return
            except SerialError as e:
                last = e
                time.sleep(1)
        raise SerialError(
            f"the board may still keep every host off (ALLOW {NOBODY}); restore it with "
            f"ALLOW {','.join(allow) or '-'}: {last}"
        )

    def battery(self, dut, cycle):
        """Set a level, read it back over GATT (bleak). None if bleak isn't installed."""
        try:
            import bleak  # noqa: F401
            import gatt  # desktop/gatt.py
        except ImportError:
            return None
        self.preempt()  # a GATT read can take up to its 15 s scan
        level = (cycle * 7) % 101
        dut.battery(level)
        time.sleep(1.0)
        try:
            return gatt.read_battery_level(self.name) == level
        except Exception:  # noqa: BLE001 -- a failed read is a failed check, not a crashed soak
            return False

    def reports(self, dut, cfg, cycle):
        """Output report host -> device and Feature report both ways, through hidapi. None if the profile has
        neither."""
        if not cfg.get("out") and not cfg.get("feat"):
            return None
        rid = int(cfg["_raw"].split("reportId=")[1].split(" ")[0])
        ok = True
        if cfg.get("out"):
            payload = bytes((cycle + i) & 0xFF for i in range(cfg["out"]))
            self.h.write(bytes([rid]) + payload)
            time.sleep(0.3)
            recv, data = dut.output_report()
            ok &= bool(recv) and data[: cfg["out"]] == payload
        if cfg.get("feat"):
            n = cfg["feat"]
            payload = bytes((cycle * 3 + i) & 0xFF for i in range(n))
            self.h.send_feature_report(bytes([rid]) + payload)
            recv, data = dut.feature_report()
            ok &= bool(recv) and data[:n] == payload
            back = bytes((cycle * 5 + 0x80 + i) & 0xFF for i in range(n))
            dut.set_feature_report(back)
            try:
                ok &= hidgamepad.get_feature(self.h, rid, n) == back
            except AssertionError:  # wrong length or report ID: a failed check
                ok = False
        return ok

    def host_rss_kb(self):
        """The OS Bluetooth stack's resident memory in KiB (macOS: bluetoothd), or None."""
        return hostos.bt_stack_rss_kb()


def _report_size(dut):
    """RSIZE?'s report size, or None (firmware without it, a serial error)."""
    try:
        return dut.report_sizes()["report"]
    except (SerialError, KeyError, ValueError):
        return None


def _open(hid, dut, name):
    """The board's HID device by the VID/PID its profile presents (CONFIG?), with a press shown to arrive as
    report_format says; skips if not, naming what did arrive. Not conftest's `hidgamepad`, which goes by
    name: by the board's address only, as recovery opens it (open_mine): a board
    that gives none (`ADDR?`, hil_runner since v0.10.0) isn't soaked. Returns (handle, ids, format, address, what was
    opened, for session.json)."""
    try:
        # Opening the serial port reset the board: the host brings the bonded link back in its own time (Windows
        # takes longer than SerialDev's 2 s boot wait), so wait for it as conftest's fixtures do.
        dut.wait_connected(timeout=25.0)
    except ConnectionTimeoutError:
        pytest.skip(f"no BLE link to {name!r}")
    addr = hidgamepad.board_addr(dut)
    if addr is None:
        pytest.skip(
            f"{name!r} gave no address (ADDR?): its HID device can't be told from another board's"
        )
    cfg = dut.config()
    ids = (int(cfg["vid"], 16), int(cfg["pid"], 16))
    fmt = report_format(cfg, _report_size(dut))
    try:
        h, entry = open_mine(hid, ids, addr)
    except OSError as e:
        pytest.skip(
            f"hidapi can't open {name!r} ({cfg.get('profile')}, {cfg['vid']}:{cfg['pid']}): {e}"
        )
    path = entry.get("path")
    info = {
        "addr": addr,
        "vid_pid": f"{cfg['vid']}:{cfg['pid']}",
        "product": entry.get("product_string"),
        "usage": f"{entry.get('usage_page', 0):#x}/{entry.get('usage', 0):#x}",
        "path": path.decode(errors="replace") if isinstance(path, bytes) else path,
        "layout": fmt["layout"],
        "report_id": fmt["rid"],
        "button1": list(fmt["button"]),
        "ignored_bytes": list(fmt["ignore"]),
        "fields": {k: list(v) if v else None for k, v in fmt["fields"].items()},
        **({"fields_why": fmt["fields_why"]} if fmt["fields_why"] else {}),
    }
    h.set_nonblocking(True)
    seen, down = [], []  # seen: every attempt's reports, for the skip; down: this attempt's presses
    for attempt in range(2):  # a second try: the first press after an open can be lost
        try:
            preempt()  # no press, the first included, for someone at the computer (or a yield request)
        except soakcycle.Preempted as e:
            h.close()
            pytest.skip(f"no start-up press {attempt + 1}: {e}")
        dut.reset()
        drain(h)
        dut.press(1)
        got = read_after(h)
        dut.release(1)
        drain(h)
        seen += got
        down = [r for r in got if button_down(fmt, r)]
        if down:
            break
    h.set_nonblocking(False)
    if not seen:
        h.close()
        pytest.skip(
            f"no input reports from {name!r} over 2 presses: Input Monitoring granted to this Python?"
        )
    if not down:
        h.close()
        ids_seen = sorted({r[0] for r in seen})
        pytest.skip(
            f"2 presses (PRESS 1) brought {len(seen)} report(s) from {name!r} (IDs {ids_seen}, last "
            f"{seen[-1][:24].hex(' ')}), none "
            f"with button 1 down as the {fmt['layout']} layout reads it (ID {fmt['rid']}, byte/mask "
            f"{fmt['button']}): the soak would count every input as dropped"
        )
    info["press_report"] = down[0][:24].hex(" ")
    print(f"[soak] HID device: {info}")
    return h, ids, fmt, addr, info


def test_desktop_soak(dut, device_name):
    if hostos.NAME not in ("macos", "windows"):
        pytest.skip(
            f"the desktop soak hasn't run on {hostos.NAME} yet (hostos.{hostos.NAME} has no HID lookup)"
        )
    if not os.environ.get("HIL_SOAK_DIR"):
        pytest.skip("HIL_SOAK_DIR not set: run this through desktop/unattended.py")
    hid = pytest.importorskip("hid", reason="pip install hidapi")
    if WATCH and not hostos.share_hid():
        pytest.skip(
            "HIL_SOAK_WATCH: this hidapi can't open the board shared (needs hidapi 0.12 or later)"
        )
    h, ids, fmt, addr, info = _open(hid, dut, device_name)
    link = DesktopLink(dut, hid, h, device_name, ids, preempt, fmt=fmt, addr=addr)

    session = pathlib.Path(os.environ["HIL_SOAK_DIR"])
    host = socket.gethostname().split(".")[0]
    # The board by its advertised name: the Mac's boards are its own, not the rig's esp32dev / esp32c3 / esp32s3, so
    # the report mustn't fold their heap and uptime into the rig boards'.
    # input_diag is link.diag itself, which fills in as the session runs: run_session's last session.json write
    # (however the session ends) and its copy carry it as it is by then.
    failure = soakcycle.run_session(
        session,
        dut,
        link,
        lane=f"{host}/{hostos.NAME}/{device_name}",
        board=device_name,
        profile=dut.config().get("profile"),
        mac="",
        name=device_name,
        preempt=preempt,
        meta_extra={
            "desktop": True,
            **({"watch": True} if WATCH else {}),
            "hid": info,
            "input_diag": link.diag,
        },
    )
    try:
        link.h.close()
    except Exception:  # noqa: BLE001 -- closing is best effort
        pass
    if failure:
        pytest.fail(failure)
