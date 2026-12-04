"""The board's stored identity (`IDENT?`, `NAME`, `ALLOW`; hil/identity.py sets it at setup) and `SETTINGS?`.

None of these restart the board or change who may connect: the suite runs on this host's link (so `FACTORYRESET`
isn't here either -- it would drop the bond mid-suite). The name a board stores and the accept list it enforces are
exercised by the setup itself (conftest.py `dut`) and on the rig.
"""

import pytest

from hil import identity


@pytest.fixture
def ident(dut):
    st = dut.ident()
    if st is None:
        pytest.skip("firmware has no IDENT? (built before NAME/ALLOW)")
    return st


def test_ident_reply(dut, ident, rigcfg, expected_name, pytestconfig):
    """IDENT? parses; with rig.ble_allow on, the setup left this host's adapter as the only accepted host, and the
    board advertises the name this host expects. With no name set for this run (no --device-name, no ble_name) the
    setup leaves no stored name."""
    if rigcfg["rig"].get("ble_allow", True):
        assert ident["allow"] == identity.host_addresses(), (
            f"accepted hosts {ident['allow']} != this host {identity.host_addresses()}"
        )
    else:
        assert ident["allow"] == []
    assert dut.device_name() == expected_name
    if not (pytestconfig.getoption("device_name") or rigcfg.get("ble_name")):
        assert not ident["stored"], "no name set for this run, but the board has one stored"


def test_allow_rejects_bad_input(dut, ident):
    """A malformed or too long accept list is refused and leaves the current one in place."""
    before = dut.ident()["allow"]
    assert dut.command("ALLOW not-an-address") == "ERR args"
    assert dut.command("ALLOW AA:BB:CC:DD:EE") == "ERR args"
    assert dut.command("ALLOW AA:BB:CC:DD:EE:01,") == "ERR args"  # an empty last address
    five = ",".join(f"AA:BB:CC:DD:EE:0{i}" for i in range(5))
    assert dut.command(f"ALLOW {five}") == "ERR range"
    assert dut.ident()["allow"] == before


def test_name_unchanged_and_too_long(dut, ident, expected_name):
    """Setting the name it already has doesn't restart the board; a name past the advertising packet's room is
    refused."""
    # What the setup left: a stored name (--device-name or ble_name), or none ("-" keeps it that way).
    current = dut.device_name() if ident["stored"] else "-"
    r = dut.command(f"NAME {current}", retries=0, replay=False)
    assert r.startswith("OK") and r.endswith("unchanged"), r
    assert dut.command("NAME " + "x" * 19, retries=0, replay=False) == "ERR range"
    assert dut.device_name() == expected_name


def test_settings_reply(dut, ident, rigcfg):
    """SETTINGS? reports the same build, name, accept list and bonds as the separate queries."""
    st = dut.settings()
    assert st is not None, "SETTINGS? -> no SETTINGS line"
    cfg = dut.config()
    assert st["board"] == rigcfg["name"]
    assert st["profile"] == cfg["profile"]
    assert st["name"] == dut.device_name()
    assert st["allow"] == ident["allow"] and st["stored"] == ident["stored"]
    assert st["bonds"] == len(dut.bonds())


def test_ban_list(dut, ident):
    """BAN?/BAN/UNBAN parse and validate without touching this host: a malformed address is refused, banning and
    unbanning an unrelated address round-trips, and this host isn't banned (the setup lifts that)."""
    before = dut.ident()["ban"]
    assert dut.command("BAN?") == "BAN " + (",".join(before) or "-")
    assert dut.command("BAN not-an-address") == "ERR args"
    if len(before) >= 4:
        pytest.skip(
            f"the board's ban list is full ({', '.join(before)}): no room for the round trip"
        )
    # An address the board doesn't already ban, so the round trip leaves its list exactly as it was.
    other = next(
        a
        for a in (f"02:00:00:00:00:{i:02X}" for i in range(1, 9))
        if a not in before and a not in identity.host_addresses()
    )
    assert other in dut.ban(other)
    assert other not in dut.unban(other)
    assert dut.ident()["ban"] == before
    assert not set(identity.host_addresses()) & set(before)
