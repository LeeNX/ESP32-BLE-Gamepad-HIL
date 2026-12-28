#!/usr/bin/env python3
"""TESTER role: flash a firmware bundle (builder/make_bundle.py output) with
nothing but esptool. No PlatformIO, no toolchain -- fine on a Raspberry Pi.

    tester/flash.py <bundle_dir> --port /dev/ttyUSB0 [--console-port /dev/ttyUSB1]

Multi-slot (the default, docs/multislot-ota.md): the board's flash holds four apps in OTA slots behind a shared
partition table (firmware/partitions/multislot.csv; eight, multislot-8mb.csv, when the runner bootloader says 8 MB+ --
the esp32s3), and this treats them as a cache:

  1. the bundle's app already in a slot -> boot it: over the console (`BOOT <n>`, no esptool, no USB bulk transfer,
     no native-USB re-enumeration) when --console-port answers, else an 8 KB otadata write with esptool;
  2. not in any slot -> write just the app into the least recently used slot (plus otadata); --slot <n> picks the
     slot instead: booted if it holds the app already, else written (a copy held in another slot doesn't count);
  3. board not on the multi-slot layout yet -> convert it: bootloader, table, blank otadata + NVS, app in slot 0.

Either way the chip restarts into the bundle's app, as a legacy flash does. A slot is trusted only after the chip
digests it (SLOTS? reports each slot's image SHA-256; esptool verify_flash compares MD5s on the chip). A bundle
whose own layout must be kept (a composed multi-slot bundle, builder/make_multislot.py) or --no-multislot /
HIL_MULTISLOT=0 flashes the legacy way: every image at its own offset, skipped when already on the chip.

$HIL_FLASH_RECORD (or --record): write a JSON record of what happened (slot, action, method, bytes written,
seconds) there -- tester/test.sh points it at results/flash-<board>-<profile>.json for the run summary; and
$HIL_FLASH_LOG: append the same record as one JSON line (results/flash-log.jsonl: every flash of a run).
"""

import argparse

# Windows (desktop/ flashes with this script too): msvcrt's byte-range lock in place of flock.
try:
    import fcntl
except ImportError:
    fcntl = None
    import msvcrt
import hashlib
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "host"))
from hil import multislot as ms  # noqa: E402

# Native USB-Serial/JTAG (C3/S3) drops packets above this; a UART bridge is fine
# faster but 115200 is universally safe.
SLOW_CHIPS = {"esp32c3", "esp32s3", "esp32c6", "esp32h2"}


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


# One flash at a time across the whole rig (CI lanes, tester/test-matrix.sh, manual runs). On the reference
# Raspberry Pi 3B+ every USB port and the Ethernet share one dwc_otg controller, and parallel flashing has wedged
# it (dwc_otg_hcd_urb_dequeue timeouts, Ethernet and USB serial dropping off -- 2026-09-11, 2026-10-04). Serial
# I/O and BLE can stay concurrent; esptool's bulk transfers can't. $HIL_FLASH_LOCK overrides the lock file.
FLASH_LOCK = pathlib.Path(
    os.environ.get("HIL_FLASH_LOCK")
    or pathlib.Path(os.environ.get("XDG_CACHE_HOME") or pathlib.Path.home() / ".cache")
    / "esp32-hil"
    / "flash.lock"
)


# NVS / otadata / phy on both layouts the rig flashes (hil_runner: nvs 0x9000+0x5000, otadata 0xe000, app at 0x10000;
# the Bluepad32 observer: nvs 0x9000+0x6000, otadata 0xf000, phy 0x11000, app at 0x20000). The erase stops at the
# bundle's app (firmware.bin) when that comes first -- the runner's -- so it never touches application bytes.
# Legacy path only: the multi-slot path wipes just the nvs partition, keeping otadata (the slot selection).
SETTINGS_REGION = ("0x9000", "0x9000")
PARTITION_TABLE_OFFSET = 0x8000  # every ESP32 layout here (CONFIG_PARTITION_TABLE_OFFSET default)


def flash_lock():
    """Block until this process holds the rig-wide flash lock; released when the process exits."""
    FLASH_LOCK.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(FLASH_LOCK, os.O_RDWR | os.O_CREAT, 0o644)
    if fcntl is None:
        waiting = False
        while True:
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                return fd
            except OSError:
                if not waiting:
                    print(f"flash: waiting for the flash lock ({FLASH_LOCK})", flush=True)
                    waiting = True
                time.sleep(1)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(f"flash: waiting for the flash lock ({FLASH_LOCK})", flush=True)
        fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


def esptool_cmd():
    for cand in ([sys.executable, "-m", "esptool"], ["esptool.py"], ["esptool"]):
        try:
            subprocess.run(cand + ["version"], capture_output=True, check=True)
            return cand
        except (subprocess.CalledProcessError, FileNotFoundError):
            continue
    raise SystemExit("esptool not found -- pip install esptool")


def run_retried(cmd, retries, capture=False):
    """Run an esptool command up to `retries` times; the last CompletedProcess."""
    r = None
    for attempt in range(1, retries + 1):
        r = subprocess.run(cmd, capture_output=capture, text=capture)
        if r.returncode == 0:
            return r
        print(f"esptool failed (attempt {attempt}/{retries})", file=sys.stderr)
        if capture:
            print((r.stdout + r.stderr).strip()[-600:], file=sys.stderr)
        time.sleep(3)
    return r


# esptool 5.x: "Verifying 0x.. (..) bytes at 0x00020000 in flash against ..." then "Verification successful ..." /
# "Verification failed ..."; 4.x: "... bytes @ 0x00020000 in flash against ..." then "-- verify OK ..." /
# "-- verify FAILED ...".
VERIFY_AT = re.compile(r"Verifying .*?(?:at|@) (0x[0-9a-fA-F]+) in flash")
VERIFY_OK = re.compile(r"Verification successful|verify OK", re.IGNORECASE)
VERIFY_BAD = re.compile(r"Verification failed|verify FAILED", re.IGNORECASE)


def parse_verify(text):
    """{address: True/False} for every region esptool verify_flash reported on."""
    out, cur = {}, None
    for line in text.splitlines():
        m = VERIFY_AT.search(line)
        if m:
            cur = int(m.group(1), 16)
            continue
        if cur is not None and VERIFY_OK.search(line):
            out[cur], cur = True, None
        elif cur is not None and VERIFY_BAD.search(line):
            out[cur], cur = False, None
    return out


def write_record(path, rec):
    if path:
        p = pathlib.Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(rec, indent=2) + "\n")
    log = os.environ.get("HIL_FLASH_LOG")
    if log:
        p = pathlib.Path(log)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a") as f:
            f.write(json.dumps(rec) + "\n")


def legacy(args, manifest, base, rec):
    """Every image at its own offset; skipped when already on the chip (verify_flash)."""
    write_args, verify_args, settings_args, sizes = [], [], [], {}
    lo = int(SETTINGS_REGION[0], 16)
    app = [int(i["offset"], 16) for i in manifest["images"] if i["file"] == "firmware.bin"]
    hi = min([lo + int(SETTINGS_REGION[1], 16), *(a for a in app if a > lo)])
    for img in manifest["images"]:
        path = args.bundle / img["file"]
        sizes[str(path)] = path.stat().st_size
        write_args += [img["offset"], str(path)]
        if lo <= int(img["offset"], 16) < hi:
            settings_args += [img["offset"], str(path)]
        if img.get("verify", True):
            verify_args += [img["offset"], str(path)]

    rec.update(mode="legacy", method="esptool")
    what = f"({manifest['chip']} @ {args.baud_eff})"
    if not args.force:
        # Already on the chip? verify_flash compares an on-chip digest of each region: reads only, no wear.
        r = subprocess.run(base + ["verify_flash", *verify_args], capture_output=True, text=True)
        if r.returncode == 0:
            if not args.wipe_settings:
                print(
                    "flash:",
                    manifest["board"],
                    manifest["profile"],
                    manifest["lib_describe"],
                    "already on the chip (verified) -- not rewritten",
                )
                rec.update(action="unchanged", bytes_written=0)
                return 0
            # The app stays, but the wipe is still owed: a board kept on the same bundle otherwise keeps its bonds
            # (2026-11-09: sinput gamepads left over from the previous run then failed BlueZ's fresh pairing with
            # "GATT services never resolved"). Erase, then rewrite just the bundle's images inside the region
            # (otadata, the observer's blank NVS) -- the write also resets the chip into the erased settings.
            write_args = settings_args
            what = "already on the chip (verified) -- settings wiped, app not rewritten"
    if args.no_convert:
        # The legacy path (a composed bundle, or HIL_MULTISLOT=0) writes the bundle's whole layout: a partition table
        # or anything in the settings region (NVS -- BLE bonds --, otadata) replaces the board's. That is the
        # conversion --no-convert refuses; checked here, after the already-on-the-chip return, which writes nothing.
        layout = [
            f
            for o, f in zip(write_args[0::2], write_args[1::2])
            if int(o, 16) == PARTITION_TABLE_OFFSET or lo <= int(o, 16) < hi
        ]
        if layout or args.wipe_settings:
            print(
                "flash: this bundle replaces the board's partition table / settings ("
                + ", ".join(pathlib.Path(f).name for f in layout or ["--wipe-settings"])
                + "), which erases its NVS (BLE bonds). Not done (--no-convert): flash again without it to write it",
                file=sys.stderr,
            )
            return 1
    if args.wipe_settings:
        r = subprocess.run(
            base + ["erase_region", hex(lo), hex(hi - lo)], capture_output=True, text=True
        )
        if r.returncode != 0:
            # Writing anyway would report success with the old settings (bonds) still in place.
            print(f"erase_region failed:\n{(r.stdout + r.stderr).strip()}", file=sys.stderr)
            return 1

    # default reset-before / hard-reset-after are the esptool defaults; naming
    # them explicitly just trips deprecation warnings across the 4.x/5.x split.
    # "run" when there's nothing to write (no settings image in the bundle): just reboot the chip
    cmd = base + (["write_flash", *write_args] if write_args else ["run"])
    print("flash:", manifest["board"], manifest["profile"], manifest["lib_describe"], what)
    r = run_retried(cmd, args.retries)
    if r.returncode != 0:
        return 1
    rec.update(
        action="written" if "already" not in what else "wiped",
        bytes_written=sum(sizes[f] for f in write_args[1::2]),
    )
    time.sleep(2)  # let it reboot into the new image
    return 0


def multislot_bootloader(bundle, manifest):
    """(offset, path) of the bootloader a multi-slot board must have: a hil_runner bundle's (Arduino-ESP32's prebuilt
    one, identical across profiles) for this chip -- the bundle's own, or the newest sibling runner bundle's when
    this one is the observer. Under the observer build's bootloader hil_runner boots but its SLOTS? reads every slot
    as empty (rig, 2026-11-09, esp32c3); under the Arduino one both apps run and answer SLOTS?. None: no bootloader."""

    def own(b, m):
        img = next((i for i in m["images"] if i["file"] == "bootloader.bin"), None)
        return (img["offset"], b / "bootloader.bin") if img else None

    if manifest.get("profile") != "bp32obs":
        return own(bundle, manifest)
    best = None
    for d in {bundle.parent, bundle.parent.parent}:
        for b in d.iterdir() if d.is_dir() else ():
            try:
                m = json.loads((b / "manifest.json").read_text())
            except (OSError, ValueError):
                continue
            if m.get("chip") != manifest["chip"] or m.get("profile") == "bp32obs" or "slots" in m:
                continue
            got = own(b, m)
            if got and got[1].is_file() and (not best or b.stat().st_mtime > best[0]):
                best = (b.stat().st_mtime, got)
    if best:
        return best[1]
    print(
        f"flash: no hil_runner bundle for {manifest['chip']} next to {bundle} -- converting with the observer's "
        "bootloader, under which hil_runner can't report its slots",
        file=sys.stderr,
    )
    return own(bundle, manifest)


def multislot(args, manifest, base, rec):
    """The slot cache -- see the module docstring."""
    boot = multislot_bootloader(args.bundle, manifest)
    if not boot:
        raise SystemExit(f"{args.bundle}: no bootloader.bin")
    # The table goes by the flash size in the bootloader this board gets (and keeps): what its apps can address.
    flash_size = ms.bootloader_flash_size(boot[1].read_bytes()) or 4 << 20
    lay = ms.layout(ms.table_for(flash_size), flash_size)
    slots, nslots = lay["slots"], len(lay["slots"])
    fw = args.bundle / "firmware.bin"
    try:
        facts = ms.parse_image(fw.read_bytes(), manifest["chip"])
    except ValueError as e:
        raise SystemExit(f"{fw}: {e}") from None
    if facts["image_size"] > slots[0]["size"]:
        raise SystemExit(
            f"{fw}: {facts['image_size']} bytes doesn't fit a {slots[0]['size']}-byte slot "
            "(HIL_MULTISLOT=0 / --no-multislot flashes the legacy layout)"
        )
    want = facts["image_sha256"]
    if args.slot is not None and not 0 <= args.slot < nslots:
        raise SystemExit(f"--slot {args.slot}: this board's layout has slots 0-{nslots - 1}")
    data = fw.read_bytes()
    # Images built before SLOTS? existed (an older bundle) can't be asked what they run: esptool only, no console
    # check after a write. Both firmwares carry the literal command string.
    speaks_slots = b"SLOTS?" in data
    # A bundle that carries a blank NVS (the observer's: it must start without stale bonds) gets it whenever its app
    # is (re)started from another one -- as the legacy flash writes it whenever it writes the app.
    nvs_off = lay["nvs"]["offset"]
    blank_nvs_on_change = any(
        int(i["offset"], 16) == nvs_off and i.get("verify") is False for i in manifest["images"]
    )
    state = ms.load_state(args.port)
    label = f"{manifest['board']} {manifest['profile']} {manifest['lib_describe']}"
    rec.update(mode="multislot", image_sha256=want, slots=nslots)

    def verify_slot(slot):
        """Does the chip's slot hold this bundle's app? esptool verify_flash, a read only; retried when esptool gets no
        answer at all, as step 2 below is."""
        off = slots[slot]["offset"]
        for attempt in range(1, args.retries + 1):
            r = subprocess.run(
                base + ["verify_flash", hex(off), str(fw)], capture_output=True, text=True
            )
            res = parse_verify(r.stdout + r.stderr)
            if off in res:
                return res[off]
            print(
                f"esptool verify_flash: no result (attempt {attempt}/{args.retries})",
                file=sys.stderr,
            )
            time.sleep(3)
        print((r.stdout + r.stderr).strip()[-800:], file=sys.stderr)
        return False

    def done(slot, action, method, nbytes, wipe):
        now = time.time()
        state[slot] = {
            "sha256": want,
            "label": label,
            "used": now,
            "written": state.get(slot, {}).get("written", now),
        }
        if action in ("write", "convert"):
            state[slot]["written"] = now
        try:
            ms.save_state(args.port, state)
        except OSError as e:  # only a hint (labels, LRU): never fails a flash that worked
            print(f"flash: slot record not saved: {e}", file=sys.stderr)
        rec.update(slot=slot, action=action, method=method, bytes_written=nbytes, wipe=wipe)
        verb = {
            "kept": "already running, left alone",
            "reboot": "already running, restarted",
            "switch": "switched",
            "write": "written",
            "convert": "board converted to multi-slot, written",
        }[action]
        print(
            f"flash: {label} -> slot {slot} ({verb} via {method}, {nbytes} B written"
            f"{', NVS wiped' if wipe else ''})"
        )
        return 0

    # 1. Console: the running firmware knows its slots (on-chip digests) and switches without esptool.
    known = None
    if args.console_port and not args.force:
        con = None
        try:
            con = ms.Console(args.console_port)
            # Short tries: a board on legacy firmware answers ERR, a crashed one nothing -- don't hold up the
            # esptool path for long.
            known = con.slots(timeout=4.0, retries=3)
            if known and known.get("count") == nslots:
                for k, v in known["slots"].items():
                    if not v:
                        state.pop(k, None)
                    elif state.get(k, {}).get("sha256") != v["sha256"]:
                        # Learned from the chip, not put there by us: label it from another slot with that image.
                        twin = next(
                            (s for s in state.values() if s.get("sha256") == v["sha256"]), {}
                        )
                        state[k] = {
                            "sha256": v["sha256"],
                            "label": twin.get("label", "?"),
                            "used": 0,
                        }
                hits = [k for k, v in known["slots"].items() if v and v["sha256"] == want]
                if (
                    args.slot is not None
                ):  # --slot: only that slot may serve; a copy elsewhere doesn't count
                    hits = [k for k in hits if k == args.slot]
                if hits:
                    slot = known.get("running") if known.get("running") in hits else hits[0]
                    same = known.get("running") == slot
                    wipe = args.wipe_settings or (blank_nvs_on_change and not same)
                    if same and not wipe and args.keep_running:
                        return done(slot, "kept", "console", 0, False)
                    ok, why = con.boot(slot, wipe)
                    if ok:
                        after = con.wait_running(slot)
                        got = (after or {}).get("slots", {}).get(slot) or {}
                        if after and after.get("running") == slot and got.get("sha256") == want:
                            return done(slot, "reboot" if same else "switch", "console", 0, wipe)
                        print(
                            f"flash: BOOT {slot} didn't come up as asked ({after}) -- esptool",
                            file=sys.stderr,
                        )
                    else:
                        print(f"flash: BOOT {slot} -> {why} -- esptool", file=sys.stderr)
            else:
                known = None
        except (OSError, ValueError) as e:
            print(f"flash: console {args.console_port}: {e} -- esptool", file=sys.stderr)
            known = None
        finally:
            if con:
                con.close()

    with tempfile.TemporaryDirectory() as tmp:
        tmp = pathlib.Path(tmp)
        (tmp / "partitions.bin").write_bytes(lay["table"])
        (tmp / "nvs_blank.bin").write_bytes(b"\xff" * lay["nvs"]["size"])

        def otadata(slot):
            p = tmp / f"otadata{slot}.bin"
            p.write_bytes(ms.otadata_bin(slot))
            return str(p)

        # 2. esptool verify, one session: is the table ours, the bootloader the runner's, and which slot (if any)
        # holds the app?
        boot_off, boot_bin = int(boot[0], 16), boot[1]
        regions = [hex(ms.TABLE_OFFSET), str(tmp / "partitions.bin"), hex(boot_off), str(boot_bin)]
        for s in slots:
            regions += [hex(s["offset"]), str(fw)]
        # A mismatch is an ordinary answer here (rc != 0); only no answer at all (no connection) is retried.
        for attempt in range(1, args.retries + 1):
            r = subprocess.run(base + ["verify_flash", *regions], capture_output=True, text=True)
            res = parse_verify(r.stdout + r.stderr)
            if ms.TABLE_OFFSET in res:
                break
            print(
                f"esptool verify_flash: no result (attempt {attempt}/{args.retries})",
                file=sys.stderr,
            )
            time.sleep(3)
        else:
            print((r.stdout + r.stderr).strip()[-800:], file=sys.stderr)
            return 1
        table_ok = res[ms.TABLE_OFFSET]
        boot_ok = res.get(boot_off, False)
        hits = [i for i, s in enumerate(slots) if res.get(s["offset"])]
        for i, s in enumerate(slots):
            if not res.get(s["offset"]) and state.get(i, {}).get("sha256") == want:
                del state[i]

        if (
            args.slot is not None
        ):  # --slot: only that slot may serve; a copy elsewhere doesn't count
            hits = [i for i in hits if i == args.slot]
        fw_size = fw.stat().st_size
        if not table_ok:
            # 3. Convert: the board is on another layout (a legacy bundle, an erased chip).
            if args.no_convert:
                print(
                    "flash: this board isn't on the multi-slot layout; putting it there erases its NVS (BLE bonds). "
                    "Not done (--no-convert): flash again without it to convert",
                    file=sys.stderr,
                )
                return 1
            state.clear()
            slot, action, wipe = args.slot or 0, "convert", True
            writes = [
                hex(boot_off), str(boot_bin),
                hex(ms.TABLE_OFFSET), str(tmp / "partitions.bin"),
                hex(lay["otadata"]["offset"]), otadata(slot),
                hex(nvs_off), str(tmp / "nvs_blank.bin"),
                hex(slots[slot]["offset"]), str(fw),
            ]  # fmt: skip
            nbytes = (
                boot_bin.stat().st_size
                + ms.TABLE_SIZE
                + lay["otadata"]["size"]
                + lay["nvs"]["size"]
                + fw_size
            )
        elif hits and not args.force:
            prev = (known or {}).get("running")
            slot = prev if prev in hits else hits[0]
            same = prev == slot
            action = "reboot" if same else "switch"
            wipe = args.wipe_settings or (blank_nvs_on_change and not same)
            writes = [hex(lay["otadata"]["offset"]), otadata(slot)]
            nbytes = lay["otadata"]["size"]
        else:
            # Not on the chip (or --force): the least recently used slot, never the one that holds it already.
            if args.slot is not None:
                slot = args.slot
            else:
                slot = hits[0] if hits else ms.pick_victim(state, nslots)
            action, wipe = "write", args.wipe_settings or blank_nvs_on_change
            writes = [
                hex(slots[slot]["offset"]), str(fw),
                hex(lay["otadata"]["offset"]), otadata(slot),
            ]  # fmt: skip
            nbytes = fw_size + lay["otadata"]["size"]
            evicted = state.get(slot, {}).get("label")
            if evicted and evicted != "?":
                print(f"flash: slot {slot} evicted: {evicted}")
        if wipe and action != "convert":
            writes += [hex(nvs_off), str(tmp / "nvs_blank.bin")]
            nbytes += lay["nvs"]["size"]
        if not boot_ok and action != "convert":
            # A board converted with another bootloader (an older flash.py, the observer's): put the runner's back.
            print(f"flash: bootloader at {boot_off:#x} isn't {boot_bin} -- rewriting it")
            writes += [hex(boot_off), str(boot_bin)]
            nbytes += boot_bin.stat().st_size

        r = run_retried(base + ["write_flash", *writes], args.retries)
        if r.returncode != 0:
            return 1

    # esptool hard-reset the chip into the slot. With a console, check it really runs it (and the digest holds).
    if args.console_port and speaks_slots:
        con = None
        try:
            con = ms.Console(args.console_port)
            after = con.wait_running(slot, timeout=30.0)
        except (OSError, ValueError) as e:
            after = None
            print(f"flash: console {args.console_port}: {e}", file=sys.stderr)
        finally:
            if con:
                con.close()
        got = (after or {}).get("slots", {}).get(slot) or {}
        ok = bool(after) and after.get("running") == slot and got.get("sha256") == want
        if after and after.get("running") == slot and "sha256" not in got:
            # Runs the slot, but its SLOTS? line left the slot out: an image built before the 8-slot table (512-byte
            # buffer, about four slots) running from ota_4..7. Its digest is unknown, not wrong: ask the chip instead.
            print(
                f"flash: slot {slot} not in the image's SLOTS? reply -- verifying it with esptool"
            )
            ok = verify_slot(slot)
        if not ok:
            print(
                f"flash: after the write the board doesn't run slot {slot} with this image: {after}",
                file=sys.stderr,
            )
            return 1
    else:
        time.sleep(2)  # let it reboot into the new image
    return done(slot, action, "esptool", nbytes, wipe)


ESPRESSIF_VID = 0x303A  # the C3's / S3's own USB port; a board's UART bridge has the bridge maker's (CP210x, CH34x)


def console_hint(manifest, port, console_port=""):
    """What to say when the bundle's console won't be on the port the board is plugged in by, else "". Only when the
    manifest says where the console is, no separate console port was named, and the port's USB ID is known."""
    console = manifest.get("console")
    if not console or manifest["chip"] == "esp32" or (console_port and console_port != port):
        return ""
    try:
        from serial.tools import list_ports
    except ImportError:
        return ""
    real = os.path.realpath(port)
    vid = next((p.vid for p in list_ports.comports() if os.path.realpath(p.device) == real), None)
    if vid is None or (vid == ESPRESSIF_VID) == (console == "usb"):
        return ""
    if console == "uart":
        return (
            f"{port} is the chip's own USB port, and this bundle's console is on the UART pins: it will flash and then "
            "not answer here. Use a desktop bundle (tester/fetch_release.py --desktop), or the board's UART port"
        )
    return (
        f"{port} is a UART bridge, and this bundle's console is on the chip's own USB port: it will flash and then "
        "not answer here. Move the cable to the USB port, or use a rig bundle (tester/fetch_release.py)"
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("bundle", type=pathlib.Path)
    ap.add_argument(
        "--port", required=True, help="esptool's port (hil_config [board.*].flash_port or port)"
    )
    ap.add_argument(
        "--console-port",
        default="",
        help="the firmware's command console (hil_config [board.*].port): multi-slot switches over it -- no "
        "esptool -- when the app is already in a slot, and it confirms what booted after an esptool write",
    )
    ap.add_argument("--baud", type=int, default=None)
    ap.add_argument("--retries", type=int, default=3)
    ap.add_argument(
        "--force",
        action="store_true",
        help="always write; by default a board already holding this bundle (esptool verify_flash: the chip "
        "digests each image region) is left alone -- no flash wear for an unchanged image",
    )
    ap.add_argument(
        "--keep-running",
        action=argparse.BooleanOptionalAction,
        default=os.environ.get("HIL_FLASH_KEEP_RUNNING", "") not in ("0", "", "false", "no"),
        help="multi-slot: a board already running this bundle's app is left running, not restarted (an idle soak, "
        "so a board's uptime and heap trends carry across sessions); $HIL_FLASH_KEEP_RUNNING=1 sets it",
    )
    ap.add_argument(
        "--wipe-settings",
        action="store_true",
        help=f"legacy: erase the settings region ({SETTINGS_REGION[0]}+{SETTINGS_REGION[1]}, or up to the app if "
        "that's lower: NVS -- BLE bonds --, otadata, phy) and write the bundle's images in it; done even when the app "
        "is already on the chip (only those images are rewritten then). Multi-slot: erase the nvs partition only. "
        "For a board changing role, or whose stored bonds are unknown",
    )
    ap.add_argument(
        "--multislot",
        action=argparse.BooleanOptionalAction,
        default=os.environ.get("HIL_MULTISLOT", "1") not in ("0", "", "false", "no"),
        help="treat the board's OTA slots as a cache (default; HIL_MULTISLOT=0 turns it off)",
    )
    ap.add_argument(
        "--no-convert",
        action="store_true",
        help="fail instead of converting a board on another layout (that write blanks NVS, so its BLE bonds go); "
        "on the legacy path (a composed bundle, HIL_MULTISLOT=0), fail instead of writing a partition table or "
        "settings image, or wiping settings; for a caller whose user agreed to a slot write, not to losing the "
        "pairing",
    )
    ap.add_argument(
        "--slot",
        type=int,
        default=None,
        help="multi-slot: put the bundle in this OTA slot (0-3, or 0-7 on an 8 MB board): booted if it already holds "
        "it, else written there, replacing what it held. Default: a slot that already holds it, else the least "
        "recently used one",
    )
    ap.add_argument("--record", default=os.environ.get("HIL_FLASH_RECORD", ""))
    ap.add_argument(
        "--expect-manifest",
        metavar="SHA256",
        help="refuse unless the bundle's manifest.json still has this sha256 (checked under the flash lock): a "
        "caller that decided on one bundle (HIL Desktop's USB-console and pairing checks) can't have another written",
    )
    args = ap.parse_args()
    if args.retries < 1:
        ap.error("--retries must be at least 1")

    # The lock before the checks, so the bundle can't change between them and esptool's reads: tester/fetch_release.py
    # swaps a release's tree in under the same lock.
    flash_lock()
    raw = (args.bundle / "manifest.json").read_bytes()
    if args.expect_manifest and hashlib.sha256(raw).hexdigest() != args.expect_manifest.lower():
        raise SystemExit(
            f"{args.bundle}: manifest.json changed since it was chosen (not {args.expect_manifest[:12]}...): "
            "nothing written; choose the bundle again"
        )
    manifest = json.loads(raw)
    chip = manifest["chip"]
    args.baud_eff = baud = args.baud or (115200 if chip in SLOW_CHIPS else 460800)
    for img in manifest["images"]:
        path = args.bundle / img["file"]
        if not path.is_file():
            raise SystemExit(f"missing {path}")
        got = sha256(path)
        if got != img["sha256"]:
            raise SystemExit(f"sha256 mismatch for {img['file']}: {got} != {img['sha256']}")

    hint = console_hint(manifest, args.port, args.console_port)
    if hint:
        print(f"flash: WARNING: {hint}", file=sys.stderr)
    base = esptool_cmd() + ["--chip", chip, "--port", args.port, "--baud", str(baud)]
    rec = {
        "board": manifest["board"],
        "profile": manifest["profile"],
        "lib_describe": manifest.get("lib_describe", ""),
        "bundle": args.bundle.name,
        "port": args.port,
    }
    t0 = time.monotonic()
    use_slots = (
        args.multislot
        and "slots" not in manifest
        and any(i["file"] == "firmware.bin" for i in manifest["images"])
    )
    if args.slot is not None and not use_slots:
        raise SystemExit(
            "--slot needs the multi-slot path (not --no-multislot / HIL_MULTISLOT=0, not a composed bundle)"
        )
    rc = multislot(args, manifest, base, rec) if use_slots else legacy(args, manifest, base, rec)
    rec.update(rc=rc, seconds=round(time.monotonic() - t0, 1))
    write_record(args.record, rec)
    if rc == 0:
        # For shell callers (tester/test-matrix.sh): slot, action, method, bytes written.
        print(
            f"flash-slot: {rec.get('slot', '-')} {rec.get('action', '?')} {rec.get('method', '?')} "
            f"{rec.get('bytes_written', 0)}"
        )
    return rc


if __name__ == "__main__":
    sys.exit(main())
