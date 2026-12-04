"""A board's BLE identity for one session: the name it advertises and the hosts it accepts.

Two boards of one kind advertise the same built-in name ("HILpad esp32dev"), so a host pairing by name can take the
wrong one -- in range and still bonded, on 2026-12-03 a Pi 4 paired mimir's esp32dev instead of its own board, twice
in the middle of a CI job. hil_runner (firmware/src/hil_runner.cpp) can store a name (`NAME`) and a host accept list
(`ALLOW`) in NVS; the harness sets both for the host under test before pairing:

- the name: `[board.<b>] ble_name` in hil_config(.local).toml, else the built-in one -- a name stored for another
  host is cleared, so a board moved between hosts isn't left advertising a name nobody here looks for;
- the accept list: this host's adapter address, so no other host can connect to the board while it's under test
  (`rig.ble_allow = false` turns that off). A tool whose host isn't a Linux adapter -- the Bluepad32 lane, where an
  observer board connects -- clears it instead (`prepare(..., allow=())`).

Firmware without these commands (ERR unknown: built before them) is left as it is, with a note.
"""

from hil import bluetooth

NOT_SET = object()


def host_addresses():
    """This host's BLE adapter address (the one bluetooth.adapter() selects) as a one-item list, or [] if there's no
    adapter to read."""
    try:
        return [bluetooth.adapter()[1].upper()]
    except Exception:  # noqa: BLE001 -- no adapter: nothing to allow, the pairing will say why
        return []


def prepare(dut, name=None, allow=NOT_SET, log=print):
    """Set `dut`'s (a hil.serialdev.SerialDev) advertised name and host accept list.

    name: the name to advertise; None = the built-in one (clears a stored name).
    allow: host addresses that may connect; () = any host; default: this host's adapter.
    Returns the name the board advertises afterwards, or None when the firmware doesn't support identities."""
    # A failed IDENT? (serial timeout, transport error) is an error: carrying on would pair with whatever accept list
    # the board has -- none at all on a fresh one -- which is what this module is here to prevent.
    st = dut.ident()
    if st is None:
        log(
            "[ident] firmware has no IDENT? (built before NAME/ALLOW): name and accept list left as they are"
        )
        return None
    # A ban on this host (BAN, set by hand when it took a board it shouldn't have) would disconnect every session:
    # lift that one ban and say so.
    for addr in sorted(set(host_addresses()) & set(st.get("ban", []))):
        log(f"[ident] this host ({addr}) was banned on the board: unbanning it")
        dut.unban(addr)
    current = dut.device_name()
    if name and current != name:
        log(f"[ident] advertised name {current!r} -> {name!r} (stored; the board restarts)")
        current = dut.set_name(name)
    elif not name and st["stored"]:
        log(
            f"[ident] clearing the stored name {current!r} (back to the built-in one; the board restarts)"
        )
        current = dut.set_name(None)
    if allow is NOT_SET:
        want = host_addresses()
        if not want:
            # Sending `ALLOW -` here would leave the board open to every host in range: the opposite of asking for
            # "this host only". Say so instead (rig.ble_allow = false, or allow=(), opens it on purpose).
            raise RuntimeError(
                "[ident] can't read this host's adapter address to put the board's accept list on it; "
                "set rig.ble_allow = false to let any host connect"
            )
    else:
        want = [a.upper() for a in allow]
    if sorted(st["allow"]) != sorted(want):
        got = dut.set_allow(want)
        log(f"[ident] accepted hosts: {', '.join(got) if got else 'any'}")
    return current
