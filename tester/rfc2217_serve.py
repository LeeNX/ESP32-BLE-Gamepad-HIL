#!/usr/bin/env python3
"""Serve rig boards' command consoles over RFC2217, for a second BLE host (EXPERIMENTAL, arm64 Pi PoC).

The boards stay on this rig, which keeps flashing them. Another host -- the BLE central under test -- talks to a
board's hil_runner console with `port = "rfc2217://localhost:<tcp port>"` through a forward-only ssh tunnel
(docs/TODO.md, "Second BLE host"). Run from ~/ESP32-BLE-Gamepad-HIL as the test user, with PYTHONPATH=host:

  rfc2217_serve.py esp32dev=4001 [esp32c3=4002 ...]     # board name (hil_config port) or a device path
  rfc2217_serve.py --bind 127.0.0.1 /dev/ttyUSB0=4001

Listens on 127.0.0.1 only by default: the tunnel is the access control. A board's serial port is opened only
while a client is connected (one client per board), and the rig lock is held for as long as any client is: a CI
run here waits for the remote session, and a remote client is turned away while this rig is busy. Opening the
port resets a board on an auto-reset bridge, just as a local open does.
"""

import argparse
import fcntl
import logging
import os
import pathlib
import socket
import sys
import threading
import time

import serial
import serial.rfc2217

from hil import riglock
from hil.config import load as load_config

LOCK = riglock.CACHE / "esp32-hil" / "rig.lock"
log = logging.getLogger("rfc2217")


class RigLock:
    """The rig's flock (tester/rig-lock.sh's file), shared by every session in this process: held while any
    client is connected, released when the last one leaves."""

    def __init__(self, enabled):
        self.enabled, self.users, self.fd = enabled, 0, None
        self.mu = threading.Lock()

    def acquire(self, what):
        with self.mu:
            if self.users == 0 and self.enabled:
                LOCK.parent.mkdir(parents=True, exist_ok=True)
                fd = os.open(LOCK, os.O_WRONLY | os.O_CREAT, 0o644)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    os.close(fd)
                    return False
                self.fd = fd
                os.environ.update(HIL_RUN_WHAT=what, HIL_RUN_PID=str(os.getpid()))
                riglock.write("busy")
            self.users += 1
            return True

    def release(self):
        with self.mu:
            self.users -= 1
            if self.users == 0 and self.fd is not None:
                riglock.write("idle", 0)
                os.close(self.fd)  # drops the flock
                self.fd = None


class Session:
    """One client <-> one serial port, after pyserial's examples/rfc2217_server.py."""

    def __init__(self, ser, sock, name):
        self.ser, self.sock, self.name = ser, sock, name
        self.alive = True
        self.wlock = threading.Lock()
        self.pm = serial.rfc2217.PortManager(ser, self, logger=log.getChild(name))

    def write(self, data):  # PortManager's connection interface
        with self.wlock:
            self.sock.sendall(data)

    def _serial_to_net(self):
        while self.alive:
            try:
                data = self.ser.read(self.ser.in_waiting or 1)
                if data:
                    self.write(b"".join(self.pm.escape(data)))
            except (OSError, serial.SerialException) as e:
                if self.alive:  # not just run() closing the port under us
                    log.warning("%s: serial read: %s", self.name, e)
                    try:  # the port went away: end the session, or run() waits on the client forever
                        self.sock.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                break
        self.alive = False

    def _modem_lines(self):
        while self.alive:
            time.sleep(1)
            try:
                self.pm.check_modem_lines()
            except (OSError, serial.SerialException):
                pass

    def run(self):
        threading.Thread(target=self._serial_to_net, daemon=True).start()
        threading.Thread(target=self._modem_lines, daemon=True).start()
        try:
            while self.alive:
                data = self.sock.recv(1024)
                if not data:
                    break
                self.ser.write(b"".join(self.pm.filter(data)))
        except (OSError, serial.SerialException) as e:
            log.warning("%s: %s", self.name, e)
        self.alive = False


def serve(name, device, bind, tcp_port, rig):
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((bind, tcp_port))
    srv.listen(1)
    log.info("%s: %s on %s:%d", name, device, bind, tcp_port)
    while True:
        sock, peer = srv.accept()  # one client at a time per board
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        who = f"rfc2217 {name} for {peer[0]}:{peer[1]}"
        if not rig.acquire(who):
            log.warning("%s: rig busy, refused %s:%d", name, *peer)
            sock.close()
            continue
        ser = None
        try:
            ser = serial.Serial(device, 115200, timeout=0.2, dsrdtr=False, rtscts=False)
            log.info("%s: client %s:%d connected", name, *peer)
            Session(ser, sock, name).run()
        except (OSError, serial.SerialException) as e:
            log.warning("%s: %s", name, e)
        finally:
            for c in (ser, sock):
                try:
                    c and c.close()
                except (OSError, serial.SerialException):
                    pass
            rig.release()
            log.info("%s: client %s:%d gone", name, *peer)


def main(argv):
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("maps", nargs="+", metavar="BOARD|DEVICE=PORT")
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument(
        "--no-lock", action="store_true", help="don't take the rig lock (a dev box, not the rig)"
    )
    ap.add_argument("-v", "--verbose", action="store_true", help="log RFC2217 negotiation")
    a = ap.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if a.verbose else logging.INFO,
        format="%(asctime)s %(name)s %(message)s",
        stream=sys.stderr,
    )
    boards = load_config().get("board", {})
    rig = RigLock(not a.no_lock)
    threads = []
    for m in a.maps:
        src, _, tcp = m.rpartition("=")
        if not src or not tcp.isdigit():
            ap.error(f"expected BOARD=PORT or DEVICE=PORT, got {m!r}")
        device = src if "/" in src else boards.get(src, {}).get("port", "")
        if not device or "CHANGE-ME" in device or not pathlib.Path(device).exists():
            ap.error(f"{src}: no serial device ({device or 'not in hil_config'})")
        t = threading.Thread(target=serve, args=(src, device, a.bind, int(tcp), rig), daemon=True)
        t.start()
        threads.append(t)
    try:
        while all(t.is_alive() for t in threads):
            time.sleep(1)
    except KeyboardInterrupt:
        return 0
    return 1  # a listener died (bind failed?)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
