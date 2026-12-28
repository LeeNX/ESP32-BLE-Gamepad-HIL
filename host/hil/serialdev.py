"""Line-protocol client for the hil_runner firmware (see firmware/src/hil_runner.cpp)."""

import hashlib
import threading
import time

import serial

try:
    import termios
except ImportError:  # Windows (the desktop suite): no termios
    termios = None

# flush() is tcdrain(): milliseconds normally. A board that has stopped reading its USB console (seen on an
# esp32c3 after hours up: the port opens and takes writes, the drain never ends) would block it for ever.
WRITE_TIMEOUT = 5.0

# What an open attempt may raise for a port that's absent, busy or mid-reset: retried. pyserial's POSIX open() wraps
# tcgetattr() failures in SerialException but not tcsetattr()'s, so a USB-CDC port that drops mid-reset (EIO) can
# surface as termios.error, which isn't an OSError.
PORT_ERRORS = (serial.SerialException, OSError) + ((termios.error,) if termios else ())

# First token of every command reply. The boot banner ("HIL hil_runner ready
# ...") is deliberately not here so it gets skipped like any other stray line.
REPLY_PREFIXES = (
    "OK",
    "ERR",
    "PONG",
    "CONN",
    "ID",
    "NAME",
    "IDENT",
    "SETTINGS",
    "BAN",
    "BONDS",
    "CONFIG",
    "DIS",
    "PNP",
    "RSIZE",
    "RMAP",
    "PEER",
    "SEC",
    "BURST",
    "T",
    "FEATURE",
    "OUTPUT",
    "TEMP",
    "SLOTS",
    "STATS",
    "TASKS",
    "LED",
    "HEARTBEAT",
)


def _addrs(v):
    """ "AA:..,BB:.." -> [..]; "-" or None -> []."""
    return [] if v in (None, "", "-") else v.split(",")


# CONFIG? fields hid_layout() needs, all with a value, before it trusts a reply for a fingerprint.
LAYOUT_FIELDS = {
    "buttons",
    "hats",
    "axes",
    "vid",
    "pid",
    "ver",
    "reportId",
    "feat",
    "out",
    "libsha",
}
EMPTY_OK_FIELDS = {"axes"}  # a profile with no axes prints `axes=`


class SerialError(RuntimeError):
    pass


class ConnectionTimeoutError(SerialError):
    """wait_connected() gave up without ever seeing CONN 1 -- distinct from
    the other SerialErrors it can propagate (dropped port, protocol error),
    which a caller skipping on "not paired yet" should let through instead of
    swallowing."""


class SerialDev:
    def __init__(self, port, baud=115200, boot_wait=2.0):
        self.port = port
        self.baud = baud
        # Serial-path trouble this session, for the run log (conftest prints it at teardown): bytes outside
        # printable ASCII that _readline() threw away, and command replies that never arrived.
        self.junk_bytes = 0
        # Command attempts that raised SerialError: a lost reply, a timeout, a port drop.
        self.failed_attempts = 0
        # Set once a write or flush outlives WRITE_TIMEOUT: every later send() raises at once (see _flush()).
        self.stuck = None
        self.ser = self._open()
        # Opening the port resets the ESP32; give it time to boot before we talk.
        time.sleep(boot_wait)
        self.ser.reset_input_buffer()

    def _open(self):
        """Open the port, retrying while it's absent. Native USB-CDC ports (the
        ESP32-C3/S3 USB-Serial/JTAG) vanish for ~1s whenever the chip resets,
        and a half-open one can make serial.Serial() *block* rather than raise --
        so each attempt runs in a thread with a hard timeout."""
        last = ["never returned"]
        # Set by an attempt that raised something other than a port error (a bad setting, a pyserial limit): no
        # retry can fix that, so the loop stops and reports it rather than spending 20 tries on "never returned".
        fatal = threading.Event()
        # The first attempt to open wins; any other that opens later (after its join timed out) closes its port.
        # A leaked rfc2217:// session would keep tester/rfc2217_serve.py's one client slot for that board.
        mu = threading.Lock()
        won = {"port": None, "open": True}
        # dsrdtr/rtscts off so opening a USB-CDC port doesn't block on
        # modem lines and doesn't pulse a UART-bridge board into reset.
        opts = dict(timeout=0.2, dsrdtr=False, rtscts=False)
        # pyserial's rfc2217:// raises NotImplementedError for any write_timeout. It doesn't need one: its socket is
        # made with a 5 s timeout, so a write the server stops taking raises SerialException ("timed out") after 5 s,
        # which send() handles like any other port error. _flush()'s own limit covers the flush.
        if not self.port.startswith("rfc2217://"):
            opts["write_timeout"] = WRITE_TIMEOUT

        def attempt():
            try:
                # serial_for_url: a device path, or rfc2217://host:port for a
                # board on another rig (tester/rfc2217_serve.py).
                s = serial.serial_for_url(self.port, self.baud, **opts)
            except PORT_ERRORS as e:
                last[0] = repr(e)
                return
            except Exception as e:  # noqa: BLE001 -- not a port that's absent or busy: retrying won't help
                last[0] = repr(e)
                fatal.set()
                return
            with mu:
                if won["open"] and won["port"] is None:
                    won["port"] = s
                    return
            try:
                s.close()
            except (serial.SerialException, OSError):
                pass

        for _ in range(20):
            t = threading.Thread(target=attempt, daemon=True)
            t.start()
            t.join(timeout=4.0)
            with mu:
                if won["port"] is not None:
                    won["open"] = False
                    return won["port"]
            if fatal.is_set():
                break
            time.sleep(1.0)
        with mu:
            won["open"] = False
            if won["port"] is not None:  # opened in the last moment: use it after all
                return won["port"]
        raise SerialError(f"could not open {self.port}: {last[0]}")

    def _reopen(self):
        try:
            self.ser.close()
        except Exception:
            pass
        time.sleep(0.5)
        self.ser = self._open()
        time.sleep(1.5)
        self.ser.reset_input_buffer()

    def close(self):
        if self.stuck:  # a thread may still be in tcdrain() on this port: leave it to process exit
            return
        try:
            self.ser.close()
        except Exception:
            pass

    # --- raw I/O -----------------------------------------------------------
    def drain(self):
        try:
            self.ser.reset_input_buffer()
        except (serial.SerialException, OSError):
            self._reopen()

    def _readline(self, timeout):
        deadline = time.time() + timeout
        buf = bytearray()
        while time.time() < deadline:
            try:
                b = self.ser.read(1)
            except (serial.SerialException, OSError):
                self._reopen()
                raise SerialError("serial port dropped mid-read (chip reset?)")
            if not b:
                continue
            if b == b"\n":
                return buf.decode("ascii").strip()
            # The protocol is printable ASCII only. Anything else is line noise -- the esp32dev's CP2102 has been
            # seen to deliver a 64-byte packet of 0xFF ahead of the next reply under BLE load -- and kept, it
            # would hide that reply's prefix from reply(), turning one lost line into a run of timeouts.
            if 0x20 <= b[0] < 0x7F or b == b"\t":
                buf += b
            elif b != b"\r":
                self.junk_bytes += 1
        raise SerialError("timeout waiting for a reply line")

    def command(self, cmd, timeout=6.0, prefixes=REPLY_PREFIXES, retries=1, replay=True):
        """Send one command line, return the first reply line matching a known
        prefix. Stray lines (boot banner, debug) are skipped.

        Retries once by default: the cheap USB-UART bridges on the C3/S3 (an
        external PL2303 / CH340) drop a byte here and there under the `--bench`
        burst load, so a lone missed reply shouldn't fail the run. For a command
        that must not run twice, pass retries=0 and replay=False (see send())."""
        last = None
        for attempt in range(retries + 1):
            try:
                return self._command_once(cmd, timeout, prefixes, replay)
            except SerialError as e:
                last = e
                self.failed_attempts += 1
                if attempt < retries:
                    self.drain()
                    time.sleep(0.2)
        raise last

    def _command_once(self, cmd, timeout, prefixes, replay=True):
        self.send(cmd, replay=replay)
        return self.reply(cmd, timeout, prefixes)

    def send(self, cmd, flush=True, replay=True):
        """Write one command line without waiting for its reply; read that with reply(). For timing an effect of the
        command: a serial bridge can hold the reply back -- an FTDI's latency timer, up to 16 ms -- well after the
        effect itself has happened. Time with flush=False too: flush() is tcdrain(), which blocks until the bridge
        has taken the bytes (~8 ms on the esp32c3's FTDI) -- the bytes go out just the same without it.

        A write that fails is re-sent once on a reopened port, unless replay=False: then the port is reopened and
        SerialError raised, since the first write may already have reached the firmware.

        The protocol is one command per line, so a CR or LF inside `cmd` (a configured name, say) would send the rest
        as a second command: refused with ValueError before anything is written."""
        if "\n" in cmd or "\r" in cmd:
            raise ValueError(f"serial command must be one line: {cmd!r}")
        if self.stuck:
            raise SerialError(self.stuck)
        try:
            self._put(cmd, flush)
        except (serial.SerialException, OSError) as e:
            self._reopen()
            if not replay:
                raise SerialError(f"write of {cmd!r} failed, not re-sent: {e}") from e
            self._put(cmd, flush)

    def _put(self, cmd, flush):
        """Write one line and, with flush, wait for the board to take it. A write or flush that outlives WRITE_TIMEOUT
        marks the port stuck and raises SerialError (see _flush()); other port errors go to the caller."""
        try:
            self.ser.write((cmd + "\n").encode("ascii"))
        except serial.SerialTimeoutException as e:  # the board took nothing: reopening won't help
            self._stall(f"write of {cmd!r} still blocked after {WRITE_TIMEOUT:g} s ({e})")
        if flush:
            self._flush()

    def _flush(self):
        """self.ser.flush() with a time limit. pyserial's write_timeout doesn't cover flush(), which is tcdrain() and
        has none, so it runs in a thread: past WRITE_TIMEOUT the board is taken to have stopped reading its console
        and SerialError is raised. That thread may stay blocked, so the port is left open (close() skips it) and every
        later send() fails at once instead of hanging the run -- only a reset or replug of the board brings it back."""
        done, err = threading.Event(), []

        def drain():
            try:
                self.ser.flush()
            except Exception as e:  # noqa: BLE001 -- handed back to the caller's thread
                err.append(e)
            finally:
                done.set()

        threading.Thread(target=drain, daemon=True).start()
        if not done.wait(WRITE_TIMEOUT):
            self._stall(f"flush still waiting after {WRITE_TIMEOUT:g} s")
        if err:
            raise err[0]

    def _stall(self, what):
        self.stuck = (
            f"{self.port}: the board isn't reading its serial console ({what}): reset or replug it"
        )
        raise SerialError(self.stuck)

    def reply(self, cmd="", timeout=6.0, prefixes=REPLY_PREFIXES):
        """The reply to the command last sent with send(): the first line with a known prefix."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            line = self._readline(timeout=max(0.1, deadline - time.time()))
            if line.split(" ", 1)[0] in prefixes:
                return line
        raise SerialError(f"no reply to {cmd!r}")

    def ok(self, cmd, **kw):
        r = self.command(cmd, **kw)
        if r != "OK":
            raise SerialError(f"{cmd!r} -> {r!r} (expected OK)")
        return r

    # --- protocol convenience -------------------------------------------------
    def ping(self):
        return self.command("PING") == "PONG"

    def wait_ready(self, timeout=10.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                if self.ping():
                    return
            except SerialError:
                pass
        raise SerialError("firmware never answered PING")

    def firmware_id(self):
        return self.command("ID?")

    def device_name(self):
        """`NAME?` -> the advertised BLE name (getDeviceName())."""
        r = self.command("NAME?")
        return r.split(" ", 1)[1] if r.startswith("NAME ") else ""

    def ident(self):
        """`IDENT?` -> {"stored": bool, "allow": [addr, ...], "ban": [addr, ...]}: whether a name is stored in NVS (else
        the built-in one is advertised), the host accept list (empty = any host) and the banned hosts. None from
        firmware without it (ERR unknown)."""
        r = self.command("IDENT?")
        if not r.startswith("IDENT "):
            return None
        kv = self._kv(r)
        return {
            "stored": kv.get("stored") == "1",
            "allow": _addrs(kv.get("allow")),
            "ban": _addrs(kv.get("ban")),
        }

    def set_name(self, name, timeout=15.0):
        """`NAME <name>` (`None`/"" -> `NAME -`, back to the built-in name). The board stores it and restarts when it
        changes; this waits for it to answer again. Returns the name it advertises."""
        r = self.command(f"NAME {name or '-'}", timeout=4.0, retries=0, replay=False)
        if not r.startswith("OK"):
            raise SerialError(f"NAME {name or '-'} -> {r!r}")
        if r.endswith("restarting"):
            time.sleep(1.5)
            self.drain()
            self.wait_ready(timeout=timeout)
        return self.device_name()

    def settings(self):
        """`SETTINGS?` -> {"board", "profile", "slot", "bonds", "allow": [...], "ban": [...], "led", "led_stored",
        "stored", "name"}: every setting in one line; the name is the rest of the line after "name=" (it may contain
        spaces). "led" is led_config()'s text (None from firmware before `LED PIN`). None from firmware without it."""
        r = self.command("SETTINGS?")
        if not r.startswith("SETTINGS ") or " name=" not in r:
            return None
        head, name = r.split(" name=", 1)
        kv = self._kv(head)
        return {
            "board": kv.get("board"),
            "profile": kv.get("profile"),
            "slot": int(kv.get("slot", -1)),
            "bonds": int(kv.get("bonds", 0)),
            "allow": _addrs(kv.get("allow")),
            "ban": _addrs(kv.get("ban")),
            "led": kv["led"].replace(":", " ") if "led" in kv else None,
            "led_stored": kv.get("led_stored") == "1",
            "stored": kv.get("stored") == "1",
            "name": name,
        }

    def factory_reset(self, timeout=15.0):
        """`FACTORYRESET`: the board erases NVS (stored name, host accept list, bonds) and restarts on its built-in
        defaults; this waits for it to answer again. Returns settings() afterwards."""
        r = self.command("FACTORYRESET", timeout=4.0, retries=0, replay=False)
        if r != "OK factoryreset restarting":
            raise SerialError(f"FACTORYRESET -> {r!r}")
        time.sleep(1.5)
        self.drain()
        self.wait_ready(timeout=timeout)
        return self.settings()

    def ban(self, addr):
        """`BAN <addr>` (or "CURRENT": the connected host, by identity address; "-": clear every ban). A banned host is
        disconnected as soon as it connects and its bond dropped. Returns the ban list.

        `BAN CURRENT` is sent once, never retried or replayed: a resend after a lost reply could ban whichever host is
        connected by then. An explicit address is the same target on a retry."""
        if str(addr).upper() == "CURRENT":
            r = self.command("BAN CURRENT", retries=0, replay=False)
        else:
            r = self.command(f"BAN {addr}")
        return self._ban_reply(r, f"BAN {addr}")

    def unban(self, addr):
        """`UNBAN <addr>`; returns the ban list."""
        return self._ban_reply(self.command(f"UNBAN {addr}"), f"UNBAN {addr}")

    @staticmethod
    def _ban_reply(r, sent):
        if not r.startswith("OK ban="):
            raise SerialError(f"{sent} -> {r!r}")
        return _addrs(r.split("=", 1)[1])

    def set_allow(self, addrs):
        """`ALLOW <a,b,...>` (empty -> `ALLOW -`, any host): only these hosts may connect. Returns the list the board
        stored. With no host connected it's applied at once; with one connected, a host the list leaves out is
        disconnected and the list goes into the controller once nothing is connected."""
        v = ",".join(a.upper() for a in addrs) or "-"
        r = self.command(f"ALLOW {v}")
        if not r.startswith("OK allow="):
            raise SerialError(f"ALLOW {v} -> {r!r}")
        got = r.split("=", 1)[1]
        return [] if got == "-" else got.split(",")

    def temp_c(self):
        """`TEMP?` -> on-die temp in Celsius (all 3 boards support it, via
        Arduino's temperatureRead() -- see hil_runner.cpp), or None if the
        firmware ever replies ERR (e.g. a future chip with no sensor API)."""
        r = self.command("TEMP?")
        if r.startswith("ERR"):
            return None
        return float(r.split(" ", 1)[1])

    def led(self, on):
        """`LED ON|OFF` -> True if applied, False if no activity LED is configured
        for this board (firmware replies ERR unsupported)."""
        r = self.command(f"LED {'ON' if on else 'OFF'}")
        return r == "OK"

    def led_kind(self):
        """`LED?` -> ("rgb"|"mono", gpio), or (None, None) when no activity LED is
        configured (`LED none`, or an older firmware that replies ERR unknown)."""
        parts = self.command("LED?").split()
        if len(parts) >= 3 and parts[0] == "LED" and parts[1] in ("rgb", "mono"):
            return parts[1], int(parts[2])
        return None, None

    def led_config(self, setting=None):
        """The activity LED in use, as "none", "mono <gpio>", "mono <gpio> inv" or "rgb <gpio>". With a setting
        (`LED PIN`'s argument: "<gpio>", "<gpio> INV", "RGB<gpio>", "NONE", "DEFAULT" for the build's own), stores
        that first: it applies at once and is kept over restarts and flashes that leave NVS alone."""
        if setting is None:
            r = self.command("LED?")
            if not r.startswith("LED "):
                raise SerialError(f"LED? -> {r!r}")
            return r[4:]
        r = self.command(f"LED PIN {setting}")
        if not r.startswith("OK led="):
            raise SerialError(f"LED PIN {setting} -> {r!r}")
        return r[7:]

    def led_rgb(self, r, g, b):
        """`LED <r> <g> <b>` -> True if applied (RGB builds only; held until the next non-LED command)."""
        return self.command(f"LED {r} {g} {b}") == "OK"

    def bonds(self):
        """`BONDS?` -> list of bonded peer MACs the firmware has stored."""
        parts = self.command("BONDS?").split()
        return parts[2:] if len(parts) >= 2 and parts[0] == "BONDS" else []

    def clear_bonds(self):
        """`CLEARBONDS` -> wipe the security store. Returns (cleared, remaining)."""
        r = self.command("CLEARBONDS")
        kv = self._kv(r)
        return int(kv.get("cleared", 0)), int(kv.get("remaining", 0))

    def config(self, retries=3):
        for attempt in range(retries):
            self.drain()
            line = self.command("CONFIG?")
            out = {"_raw": line}
            for tok in line.split(" ")[1:]:
                if "=" in tok:
                    k, v = tok.split("=", 1)
                    out[k] = v
            if "profile" in out and "buttons" in out:
                break
            time.sleep(0.5)
        for k in ("buttons", "hats", "axesMin", "axesMax", "feat", "out"):
            out[k] = int(out.get(k, 0))
        out["axes"] = out.get("axes", "").split(",") if out.get("axes") else []
        return out

    def begin(self):
        return self.ok("BEGIN", timeout=10.0)

    def connected(self):
        return self.command("CONN?") == "CONN 1"

    def wait_connected(self, timeout=25.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.connected():
                return
            time.sleep(0.5)
        raise ConnectionTimeoutError("device did not report CONN 1")

    def press(self, n):
        self.ok(f"PRESS {n}")

    def release(self, n):
        self.ok(f"RELEASE {n}")

    def special(self, sub, idx):
        self.ok(f"SPECIAL {sub} {idx}")

    def axis(self, name, value):
        self.ok(f"AXIS {name} {int(value)}")

    def hat(self, idx, direction):
        self.ok(f"HAT {idx} {direction}")

    def battery(self, level):
        self.ok(f"BATTERY {level}")

    def power_state(self, info, discharging, charging, level):
        self.ok(f"POWERSTATE {info} {discharging} {charging} {level}")

    def heartbeat(self, ms=None):
        """The library's SInput heartbeat period in ms (setting it first when ms is given), or None when this build
        has none: a non-sinput profile (ERR disabled) or a library that predates it (ERR unsupported)."""
        r = self.command("HEARTBEAT?" if ms is None else f"HEARTBEAT {int(ms)}")
        if r.startswith("HEARTBEAT "):
            return int(r.split()[1])
        if r in ("ERR disabled", "ERR unsupported"):
            return None
        raise SerialError(f"HEARTBEAT -> {r!r}")

    def reset(self):
        self.ok("RESET")

    # --- introspection ------------------------------------------------------
    @staticmethod
    def _kv(line):
        out = {"_raw": line}
        for tok in line.split(" ")[1:]:
            if "=" in tok:
                k, v = tok.split("=", 1)
                out[k] = v
        return out

    def device_info(self):
        """`DIS?` -> {model, serial, fw, hw, sw, mfr}."""
        return self._kv(self.command("DIS?"))

    def pnp(self):
        """`PNP?` -> {vidsrc, vid, pid, ver} (hex strings for vid/pid/ver)."""
        return self._kv(self.command("PNP?"))

    def report_sizes(self):
        """`RSIZE?` -> {report, descriptor, limit} as ints. limit: the descriptor buffer of the library in the
        firmware. Firmware from before it was reported gets the smaller, pre-0.8.0 one."""
        d = self._kv(self.command("RSIZE?"))
        return {
            k: int(d.get(k, 150) if k == "limit" else d[k])
            for k in ("report", "descriptor", "limit")
        }

    def feature_report(self):
        """`FEATURE?` -> (received: bool, data: bytes)."""
        return self._recv_hex(self.command("FEATURE?"), "FEATURE")

    def set_feature_report(self, data):
        """`FEATURE SET <hex>` on the device."""
        self.ok(f"FEATURE SET {bytes(data).hex().upper()}")

    def output_report(self):
        """`OUTPUT?` -> (received: bool, data: bytes)."""
        return self._recv_hex(self.command("OUTPUT?"), "OUTPUT")

    @staticmethod
    def _recv_hex(line, tag):
        parts = line.split(" ")
        if parts[0] != tag or not parts[1].startswith("recv="):
            raise SerialError(f"{tag}? -> {line!r}")
        recv = parts[1] == "recv=1"
        data = bytes.fromhex(parts[2]) if len(parts) > 2 and parts[2] else b""
        return recv, data

    def report_descriptor(self):
        """`RMAP?` -> the HID report descriptor bytes the library generated."""
        r = self.command("RMAP?", timeout=8.0)
        parts = r.split(" ", 2)
        if len(parts) != 3 or parts[0] != "RMAP":
            raise SerialError(f"RMAP? -> {r!r}")
        # A garbled line (seen once in a Mac soak, on an esp32dev's USB-UART) fails here: keep the raw reply.
        try:
            length, data = int(parts[1]), bytes.fromhex(parts[2].strip())
        except ValueError as e:
            raise SerialError(f"RMAP? -> {r!r}: {e}") from None
        if len(data) != length:
            raise SerialError(f"RMAP? length {length} != {len(data)} hex bytes: {r!r}")
        return data

    def hid_layout(self):
        """A short fingerprint of what a host caches against a bond: the HID report descriptor (`RMAP?`) and the
        `CONFIG?` fields that shape the GATT table (feature/output reports, PnP IDs, the library build), but not the
        profile name. Two profiles with the same fingerprint can share one bond; a host holding a bond made under a
        different one has a stale HID descriptor or GATT table and needs a fresh pair. None if the board couldn't say.
        """
        try:
            desc = self.report_descriptor()
            cfg = self.config()
        except (
            SerialError,
            ValueError,
        ):  # ValueError: a garbled number in CONFIG? (config()'s int())
            return None
        fields = sorted(
            t for t in cfg["_raw"].split(" ")[1:] if "=" in t and not t.startswith("profile=")
        )
        # A reply that lost a field (a dropped byte) would give another fingerprint for the same image: none then.
        have = {k for k, _, v in (f.partition("=") for f in fields) if v or k in EMPTY_OK_FIELDS}
        if not desc or not LAYOUT_FIELDS <= have:
            return None
        h = hashlib.sha256(desc)
        h.update(" ".join(fields).encode())
        return h.hexdigest()[:16]

    def peer_info(self):
        """`PEERINFO?` -> connection params, intervals converted to ms."""
        d = self._kv(self.command("PEERINFO?"))
        return {
            "interval_ms": int(d["interval"]) * 1.25,
            "latency": int(d["latency"]),
            "timeout_ms": int(d["timeout"]) * 10,
            "mtu": int(d["mtu"]),
        }

    def security(self):
        """`SEC?` -> the live link's security, {"enc", "auth", "bonded", "keysize"} as ints; None when there's no link
        (`ERR notconnected`). Raises SerialError on any other reply, a truncated one included (firmware older than
        SEC?: `ERR unknown`)."""
        r = self.command("SEC?")
        if r == "ERR notconnected":
            return None
        d = self._kv(r)
        try:  # all four, as ints: a reply cut short by a dropped byte is a SerialError, not a partial dict
            if not r.startswith("SEC "):
                raise ValueError
            return {k: int(d[k]) for k in ("enc", "auth", "bonded", "keysize")}
        except (KeyError, ValueError):
            raise SerialError(f"SEC? -> {r!r}") from None

    # --- timed / bulk input ----------------------------------------------
    def tpress(self, n, down=True):
        """Timed press/release: firmware replies `T <micros_before_sendReport>`."""
        cmd = f"TPRESS {n}" if down else f"TRELEASE {n}"
        r = self.command(cmd)
        if not r.startswith("T "):
            raise SerialError(f"{cmd!r} -> {r!r} (expected 'T <micros>')")
        return int(r.split(" ", 1)[1])

    def burst(self, button, count, gap_us=0, timeout=30.0):
        """Fire <count> toggles of <button>, <gap_us> apart. Returns
        (count, elapsed_us) from the firmware's own clock -- elapsed_us is None
        when the burst was sent but its reply line got lost on the way back.

        Never re-sent, neither after a lost reply nor after a failed write: the
        burst may well have run (on the CP2102 board its late `BURST OK` turned
        up behind the junk), and running it twice would double what the host
        counts. Resynchronise on a PING instead, whose PONG-only prefix also
        skips a late `BURST OK`; only a board that doesn't answer that is an
        error. elapsed_us=None means "not confirmed": a caller that needs the
        load to have happened must check for its effect (the thermal test
        counts evdev events)."""
        cmd = f"BURST {button} {count} {gap_us}"
        try:
            r = self.command(cmd, timeout=timeout, retries=0, replay=False)
        except SerialError:
            self.drain()
            if self.command("PING", prefixes=("PONG",)) != "PONG":
                raise
            return count, None
        parts = r.split()
        if len(parts) != 4 or parts[:2] != ["BURST", "OK"]:
            raise SerialError(f"BURST -> {r!r}")
        return int(parts[2]), int(parts[3])
