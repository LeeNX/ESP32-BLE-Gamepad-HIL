#!/usr/bin/env python3
"""Serve rig boards' command consoles over RFC2217, so a second BLE host can test them (a manual path).

The boards stay on this rig, which flashes them. Another host -- the BLE central under test -- talks to a
board's hil_runner console with `port = "rfc2217://localhost:<tcp port>"` through a forward-only ssh tunnel
(docs/remote-ble-host.md). Run from ~/ESP32-BLE-Gamepad-HIL as the test user, with PYTHONPATH=host:

  rfc2217_serve.py esp32dev=4001 [esp32c3=4002 ...]     # board name (hil_config port) or a device path
  rfc2217_serve.py --bind 127.0.0.1 /dev/ttyUSB0=4001

Listens on 127.0.0.1 only by default: the tunnel is the access control. A board's serial port is opened only
while a client is connected (one client per board); opening it resets a board on an auto-reset bridge, just as
a local open does.

The rig lock (tester/rig-lock.sh's flock), --lock:
  server  (default) taken at start-up and held until the server exits; refuses to start while the rig is busy.
          A remote session is many short connections (one per pytest run or script), and CI must not slip in
          between them and reflash the boards mid-session. CI waits for the lock (about 45 minutes), so stop
          the server when the session is done.
  client  held only while at least one client is connected; another run can take the rig between connections.
  none    no lock: a dev box, not the rig -- or a caller that already holds it (CI: tester/ci-arm64.sh, which
          runs under the CI job's lock and passes --lock none --unbond).
SIGTERM / Ctrl-C release the lock and mark the rig idle.

With --lock server (or --unbond) it also makes this rig's own BlueZ forget the boards it serves (by the name each board
reports with NAME?, else the configured names), so the rig
doesn't keep reconnecting to them and take a board away from the remote host. A rig run that ends without its
cleanup (a by-board run on its own; CI's matrix teardown does unbond) leaves them bonded and trusted here.
"""

import argparse
import fcntl
import logging
import os
import pathlib
import signal
import socket
import subprocess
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
    user holds it -- each connected client, plus the server itself with --lock server."""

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
            if self.users == 0:
                self._drop()

    def close(self, rc=0):
        """Server exit: drop the lock whoever still holds it, recording the server's exit status."""
        with self.mu:
            self.users = 0
            self._drop(rc)

    def _drop(self, rc=0):
        if self.fd is not None:
            riglock.write("idle", rc)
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
            # TypeError: pyserial's read() on a port run() just closed (fd None)
            except (OSError, TypeError, serial.SerialException) as e:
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


def advertised_name(device):
    """The name the board advertises, from hil_runner's NAME? (covers every build-time override), or None."""
    try:
        ser = serial.Serial()
        ser.port, ser.baudrate, ser.timeout = device, 115200, 0.3
        ser.dtr = ser.rts = False  # don't hold an auto-reset board in reset or in its bootloader
        ser.open()
    except (OSError, serial.SerialException):
        return None
    try:
        time.sleep(1.5)  # opening may reset the board: let it boot
        ser.reset_input_buffer()
        ser.write(b"NAME?\n")
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            line = ser.readline().decode(errors="replace").strip()
            if line.startswith("NAME "):
                return line[5:].strip() or None
        return None
    except (OSError, serial.SerialException):
        return None
    finally:
        ser.close()


def same_board(name, wanted):
    """The exact advertised name, or it followed by a space (a kernel per-node name like "HILpad esp32dev
    Consumer Control"). Stricter than hil.names.name_matches, which also takes "HILpad esp32dev-backup": a bond
    removed here is another board's to re-pair."""
    return name == wanted or name.startswith(wanted + " ")


def forget_rig_bonds(boards, cfg):
    """Unbond the served boards from this rig's BlueZ (see the module docstring). Best effort: a failure is
    logged, not fatal -- the remote session can still work if nothing here reconnects.

    boards: [(board name, device)]. Each board's name is what it reports (NAME?); if it doesn't answer, the
    configured device_name / local_device_name and the HILpad / HILdev defaults. Matched by same_board, so
    serving esp32dev leaves a bonded "HILpad esp32dev2" or "HILpad esp32dev-backup" alone."""
    try:
        from hil import bluetooth  # BlueZ over busctl: only the rig needs it, and only here
    except ImportError as e:
        log.warning("can't unbond the boards from this rig (%s)", e)
        return
    for board, device in boards:
        asked = advertised_name(device)
        if asked:
            names = {asked}
        else:
            prefixes = {"HILpad", "HILdev", cfg.get("device_name") or "HILpad"}
            names = {f"{p} {board}" for p in prefixes}
            if cfg.get("local_device_name"):
                names.add(cfg["local_device_name"])
            log.info(
                "%s: no NAME? reply, unbonding by the configured names: %s", board, sorted(names)
            )
        try:
            gone = []
            for mac, n in bluetooth.known_devices().items():
                if any(same_board(n, want) for want in names):
                    bluetooth.remove(mac)
                    gone.append(mac)
            if gone:
                log.info("%s: unbonded from this rig: %s", board, " ".join(gone))
        # RuntimeError from BlueZ, plus busctl missing / bluetoothd hung
        except (RuntimeError, OSError, subprocess.SubprocessError) as e:
            log.warning("%s: unbond from this rig failed: %s", board, e)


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
        "--lock",
        choices=("server", "client", "none"),
        default="server",
        help="hold the rig lock for the server's lifetime (default), only while clients are connected, or not",
    )
    ap.add_argument(
        "--unbond",
        action="store_true",
        help="unbond the served boards from this rig's BlueZ at start-up (always done with --lock server; not with --lock client)",
    )
    ap.add_argument("-v", "--verbose", action="store_true", help="log RFC2217 negotiation")
    a = ap.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if a.verbose else logging.INFO,
        format="%(asctime)s %(name)s %(message)s",
        stream=sys.stderr,
    )
    if a.unbond and a.lock == "client":
        # The unbond talks to the boards (NAME?) and to this rig's BlueZ at start-up, before any client connects --
        # so before --lock client would take the lock: it could unbond a running session's boards.
        ap.error(
            "--unbond needs the lock held at start-up: --lock server, or --lock none when the caller holds it"
        )
    cfg = load_config()
    boards, rig_cfg = cfg.get("board", {}), cfg.get("rig", {})
    rig = RigLock(a.lock != "none")
    devices = []
    for m in a.maps:
        src, _, tcp = m.rpartition("=")
        if not src or not tcp.isdigit():
            ap.error(f"expected BOARD=PORT or DEVICE=PORT, got {m!r}")
        device = src if "/" in src else boards.get(src, {}).get("port", "")
        if not device or "CHANGE-ME" in device or not pathlib.Path(device).exists():
            ap.error(f"{src}: no serial device ({device or 'not in hil_config'})")
        devices.append((src, device, int(tcp)))

    # SIGTERM (kill, systemd stop) runs the finally below, like Ctrl-C. Installed before the lock is taken, so a
    # SIGTERM during start-up (the unbond can take seconds) still marks the rig idle.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    rc = 0  # recorded in the rig status when the lock is dropped: 0 for a normal stop (Ctrl-C, SIGTERM)
    try:
        if a.lock == "server":
            names = " ".join(f"{n}={t}" for n, _, t in devices)
            if not rig.acquire(f"rfc2217 server {names} (remote BLE host session)"):
                print("rfc2217_serve: the rig is busy -- see tester/rig-status.sh", file=sys.stderr)
                return 75  # EX_TEMPFAIL, as CI's lock wait uses
        if a.lock == "server" or a.unbond:
            forget_rig_bonds([(n, d) for n, d, _ in devices], rig_cfg)
        threads = []
        for name, device, tcp in devices:
            t = threading.Thread(target=serve, args=(name, device, a.bind, tcp, rig), daemon=True)
            t.start()
            threads.append(t)
        while all(t.is_alive() for t in threads):
            time.sleep(1)
        rc = 1  # a listener died (bind failed?)
        return rc
    except KeyboardInterrupt:
        return rc
    finally:
        rig.close(rc)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
