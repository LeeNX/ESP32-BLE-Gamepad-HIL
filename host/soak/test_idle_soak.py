"""Idle soak on a Linux BLE host (the rig, or a remote host over RFC2217): one board, short cycles, for as long as
the rig is idle (docs/TODO.md "Idle soak", hil/soak.py).

Not part of the suite: pytest.ini's testpaths is host/tests, so only a run that names this file collects it.
tester/idle-soak.sh does, holding the rig lock, with the settings in the environment. hil/soakcycle.py lists them, and
runs the session: its cycles, rows and end rules are shared with the macOS soak (desktop/soak/test_desktop_soak.py).

This file is the BlueZ half of a cycle: paced button / axis / hat events timed to evdev (each cycle
the next control of each kind), a battery level set and read
back over GATT (hil.gatt, D-Bus), an Output and Feature report round trip through hidraw (on a profile that has them),
and every HIL_SOAK_RECONNECT_EVERY cycles a strict reconnect with the kept bond (disconnect, connect, no pairing).
Every reconnect makes BlueZ rewrite the bond's files (<adapter>/<peer>/info, attributes) on the host's disk: on an
SD-card host that's ~100 KiB of card writes each time. The board is never reset or reflashed during a session: a
restart (its uptime going backwards) is a finding and stops the session.
"""

import fcntl
import os
import pathlib
import socket
import time
from contextlib import contextmanager

import pytest

from hil import bluetooth as bt
from hil import hidraw, latency, soak, soakcycle
from hil.evdev_utils import find_gamepad

# As tester/remote-host-check.sh: a link that never gets established (HCI 0x3e) is retried.
CONNECT_RETRIES = 2


@contextmanager
def _pair_lock():
    """conftest's pair.lock (one bluetoothctl agent at a time on the adapter), for when lanes share a host."""
    path = soak.CACHE / "pair.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        yield


def _evdev_alive(dev):
    try:
        dev.capabilities()
        return True
    except OSError:
        return False


def _connect(mac):
    """Connect with the stored keys, never pair. Returns (error or None, the retries' errors)."""
    errs = []
    with _pair_lock(), bt.BtCtl() as c:
        while True:
            err = c.connect_error(mac)
            if err is None and bt.is_connected(mac):
                return None, errs
            if err is None:
                err = "not connected"
            else:
                err = err.removeprefix("Failed to connect: ").removeprefix(
                    "org.bluez.Error.Failed "
                )
                err = err or "no reply from bluetoothctl"
            if len(errs) >= CONNECT_RETRIES:
                return f"connect failed ({err})", errs
            errs.append(err)
            time.sleep(2)


def _attach(name, cap):
    """Point the capture at the gamepad's (new) evdev node."""
    dev = find_gamepad(name, timeout=15)
    try:
        cap.dev.close()
    except Exception:  # noqa: BLE001 -- the old node is usually gone already
        pass
    cap.dev = dev


class BlueZLink:
    """hil/soakcycle.py's link on a BlueZ host: evdev for input, bluetoothctl for the link, hidraw and D-Bus GATT."""

    can_reconnect = True
    takes_pace = True  # latency() has settle= and budget_s=

    def __init__(self, mac, name, cap):
        self.mac, self.name, self.cap = mac, name, cap
        self.picked, self.codes = {}, {}

    def alive(self):
        return _evdev_alive(self.cap.dev)

    def lost(self, exc):
        return not _evdev_alive(self.cap.dev)

    def connected(self):
        return bt.is_connected(self.mac)

    def drain(self):
        self.cap.drain()

    def pick(self, cfg, cycle):
        """This cycle's controls: button 1, the first axis and the last hat in cycle 1, then each cycle the next of
        those this host shows."""
        shown = latency.controls(self.cap.dev.capabilities(), cfg)
        self.picked = {
            "button": 1,
            "axis": (cfg.get("axes") or [None])[0],
            "hat": cfg.get("hats") or None,
        }
        self.codes = {}
        for kind, known in shown.items():
            if known:
                which = list(known)[(cycle - 1) % len(known)]
                self.picked[kind], self.codes[kind] = which, known[which]
        return self.picked

    def latency(self, dut, kind, cfg, n, settle=0.03, budget_s=None):
        return latency.input_latency(
            dut,
            self.cap,
            kind,
            cfg,
            n=n,
            settle=settle,
            which=self.picked.get(kind),
            codes=self.codes.get(kind),
            budget_s=budget_s,
        )

    def host_rss_kb(self):
        return soak.bluetoothd_rss_kb()

    def reconnect(self):
        """The kept-bond reconnect: drop the link, connect again with the bond, wait for GATT and the evdev node.
        Returns (seconds, error); error "" means OK."""
        mac = self.mac
        bt.disconnect(mac)
        for _ in range(10):
            if bt._device_prop(mac, "Connected") == "false":
                break
            time.sleep(1)
        else:
            return None, "the old link never dropped"
        time.sleep(3)
        t = time.monotonic()
        err, retries = _connect(mac)
        note = (
            f" after {len(retries)} retr{'y' if len(retries) == 1 else 'ies'} ({'; '.join(retries)})"
            if retries
            else ""
        )
        if err:
            return None, err + note
        if not bt.wait_services_resolved(mac):
            return None, "GATT services never resolved" + note
        try:
            _attach(self.name, self.cap)
        except TimeoutError:
            return None, "no evdev node after the reconnect" + note
        took = time.monotonic() - t
        if not bt.is_bonded(mac):
            return took, "bond gone after the reconnect" + note
        return round(took, 2), ("" if not retries else f"OK{note}")

    def recover(self, preempt):
        """The link dropped by itself (nobody asked): bring it back the same way. Raises if it can't. `preempt()` is
        checked on every attempt: with the board unreachable this can take minutes."""
        for _ in range(5):
            preempt()
            if not bt.is_connected(self.mac):
                err, _ = _connect(self.mac)
                if err:
                    time.sleep(5)
                    continue
            if bt.wait_services_resolved(self.mac):
                try:
                    _attach(self.name, self.cap)
                    return
                except TimeoutError:
                    pass
            time.sleep(5)
        raise RuntimeError(f"lost the link to {self.mac} and could not bring it back")

    def reports(self, dut, cfg, cycle):
        """Output report host -> device and Feature report both ways, through hidraw. None if the profile has
        neither."""
        if not cfg.get("out") and not cfg.get("feat"):
            return None
        node = hidraw.find_node(mac=self.mac)
        if node is None:
            return False
        rid = int(cfg["_raw"].split("reportId=")[1].split(" ")[0])
        ok = True
        with hidraw.HidRaw(node) as h:
            if cfg.get("out"):
                payload = bytes((cycle + i) & 0xFF for i in range(cfg["out"]))
                h.write_output(rid, payload)
                time.sleep(0.3)
                recv, data = dut.output_report()
                ok &= bool(recv) and data[: cfg["out"]] == payload
            if cfg.get("feat"):
                # The last byte doesn't round-trip (test_feature_report.py USABLE).
                n = cfg["feat"] - 1
                payload = bytes((cycle * 3 + i) & 0xFF for i in range(cfg["feat"]))
                h.set_feature(rid, payload)
                recv, data = dut.feature_report()
                ok &= bool(recv) and data[:n] == payload[:n]
                # and device -> host: a distinct payload set on the board, read with GET_FEATURE
                back = bytes((cycle * 5 + 0x80 + i) & 0xFF for i in range(cfg["feat"]))
                dut.set_feature_report(back)
                ok &= h.get_feature(rid, cfg["feat"])[:n] == back[:n]
        return ok

    def battery(self, dut, cycle):
        """Set a level, read it back over GATT. None if GATT reads aren't available here."""
        try:
            from hil import gatt
        except ImportError:
            return None
        level = (cycle * 7) % 101
        dut.battery(level)
        time.sleep(1.0)
        try:
            return gatt.read_battery_level(self.mac) == level
        except ImportError:  # dbus_fast is imported only when a read runs
            return None
        except Exception:  # noqa: BLE001 -- a failed read is a failed check, not a crashed soak
            return False


def test_idle_soak(connected_dut, gamepad, bt_mac, rigcfg):
    if not os.environ.get("HIL_SOAK_DIR"):
        pytest.skip("HIL_SOAK_DIR not set: run this through tester/idle-soak.sh")
    session = pathlib.Path(os.environ["HIL_SOAK_DIR"])
    dut, (_, cap) = connected_dut, gamepad
    name, mac = rigcfg["device_name"], bt_mac
    # BlueZ must not reconnect the board by itself: the soak does it, and counts a link that drops on its own.
    bt.untrust(mac)
    failure = soakcycle.run_session(
        session,
        dut,
        BlueZLink(mac, name, cap),
        lane=f"{socket.gethostname()}/{bt.adapter()[0]}/{rigcfg['name']}",
        board=rigcfg["name"],
        profile=rigcfg["profile"],
        mac=mac,
        name=name,
    )
    if failure:
        pytest.fail(failure)
