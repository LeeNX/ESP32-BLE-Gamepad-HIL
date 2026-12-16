"""SInput power reporting, read from the raw input reports on /dev/hidraw*, on the `sinput` profile.

SInput carries battery and plug status in its own input report (bytes 0-1 after the Report ID); SDL ignores the
level while the plug status is 0 (unknown). Checked here, below SDL:
- the plug status each POWERSTATE gives, and that a sketch that only sets a battery level reports "on battery";
- that a power-state change sends a report by itself, not with the next button or axis change;
- the heartbeat: with nothing changing, the library resends the report every HEARTBEAT ms, and not at all with 0.

A library that predates these (HEARTBEAT? -> ERR unsupported) xfails them.
"""

import select
import time

import pytest

from hil import hidraw

SINPUT_VID, SINPUT_PID = 0x2E8A, 0x10C6
REPORT_ID = 0x01
# SInput plug status (BleSInput.h SINPUT_PLUG_STATUS_*)
NO_BATTERY, CHARGING, CHARGED, ON_BATTERY = 1, 2, 3, 4


@pytest.fixture(scope="module")
def sinput(connected_dut, bt_mac):
    """(dut, hidraw node, library heartbeat period). The period is put back afterwards."""
    if connected_dut.config().get("profile") != "sinput":
        pytest.skip("SInput power reporting: use --profile sinput")
    node = hidraw.find_node(SINPUT_VID, SINPUT_PID, mac=bt_mac)
    if node is None:
        pytest.skip("no /dev/hidraw node for the DUT")
    try:
        with hidraw.HidRaw(node):
            pass
    except PermissionError:
        pytest.skip(f"{node} not readable -- run bootstrap-host.sh for the udev rule")
    period = connected_dut.heartbeat()
    yield connected_dut, node, period
    if period is not None:
        connected_dut.heartbeat(period)
    connected_dut.power_state(0, 0, 0, 0)


def _needs_fix(period):
    if period is None:
        pytest.xfail(
            "library predates the SInput power-status fix and heartbeat (HEARTBEAT? -> ERR unsupported)"
        )


def _reports(h, seconds):
    """Every SInput input report (Report ID stripped) that arrives within `seconds`."""
    out = []
    deadline = time.monotonic() + seconds
    while (left := deadline - time.monotonic()) > 0:
        if not select.select([h.fd], [], [], left)[0]:
            break
        r = h.read_input(64)
        if r and r[0] == REPORT_ID:
            out.append(r[1:])
    return out


def _drain(h):
    _reports(h, 0.3)


@pytest.mark.parametrize(
    "state, plug",
    [
        ((3, 3, 2, 2), ON_BATTERY),  # present, discharging
        ((3, 2, 3, 2), CHARGING),  # present, charging
        ((3, 2, 2, 2), CHARGED),  # present, neither: full on the charger
        ((2, 0, 0, 0), NO_BATTERY),  # not present
    ],
    ids=["on_battery", "charging", "charged", "no_battery"],
)
def test_power_state_sends_plug_status(sinput, state, plug):
    """POWERSTATE alone sends a report carrying the plug status, with no button press to carry it."""
    dut, node, period = sinput
    _needs_fix(period)
    dut.battery(77)
    with hidraw.HidRaw(node) as h:
        _drain(h)
        dut.power_state(*state)
        got = _reports(h, 1.0)
    assert got, f"POWERSTATE {state} sent no input report within 1 s"
    assert got[-1][0] == plug, f"plug status {got[-1][0]}, expected {plug}"
    assert got[-1][1] == 77, f"charge level {got[-1][1]}, expected 77"


def test_battery_level_alone_reports_on_battery(sinput):
    """With the power state left unknown, a set battery level still reaches SDL: plug status "on battery"."""
    dut, node, period = sinput
    _needs_fix(period)
    dut.power_state(0, 0, 0, 0)
    with hidraw.HidRaw(node) as h:
        _drain(h)
        dut.battery(63)
        got = _reports(h, 1.0)
    assert got, "BATTERY 63 sent no input report within 1 s"
    assert (got[-1][0], got[-1][1]) == (ON_BATTERY, 63), (
        f"plug/level {got[-1][0]}/{got[-1][1]}, expected 4/63"
    )


def test_heartbeat_resends_while_idle(sinput):
    dut, node, period = sinput
    _needs_fix(period)
    assert dut.heartbeat(500) == 500
    with hidraw.HidRaw(node) as h:
        _drain(h)
        got = _reports(h, 3.2)
    # 6 expected; a connection-interval or scheduler hiccup may cost one or two.
    assert len(got) >= 4, f"{len(got)} reports in 3.2 s idle with HEARTBEAT 500"
    assert len(got) <= 8, (
        f"{len(got)} reports in 3.2 s idle with HEARTBEAT 500: more than the heartbeat sends"
    )


def test_heartbeat_off_sends_nothing_while_idle(sinput):
    dut, node, period = sinput
    _needs_fix(period)
    assert dut.heartbeat(0) == 0
    with hidraw.HidRaw(node) as h:
        _drain(h)
        got = _reports(h, 2.0)
    assert not got, f"{len(got)} reports in 2 s idle with HEARTBEAT 0"
