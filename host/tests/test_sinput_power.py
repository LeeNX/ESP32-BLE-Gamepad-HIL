"""SInput power reporting, read from the raw input reports on /dev/hidraw*, on the `sinput` profile.

SInput carries battery and plug status in its own input report (bytes 0-1 after the Report ID); SDL ignores the
level while the plug status is 0 (unknown). Checked here, below SDL:
- the plug status each POWERSTATE gives, and that a sketch that only sets a battery level reports "on battery";
- that a power-state change sends a report by itself, not with the next button or axis change;
- the heartbeat: with nothing changing, the library resends the report every HEARTBEAT ms, and not at all with 0;
  while input flows it adds no report of its own.

Edge rows (library 0.9.1 behaviour): charging wins over discharging; battery information "not supported" is no
battery; present, not discharging and "not chargeable" falls back to on battery; the critical power-level bits
have no SInput field and change nothing.

A library that predates these (HEARTBEAT? -> ERR unsupported) xfails them.
"""

import select
import time

import pytest

from hil import hidraw, sinput_driver

pytestmark = pytest.mark.feature("sinput.battery")

SINPUT_VID, SINPUT_PID = 0x2E8A, 0x10C6
REPORT_ID = 0x01
# SInput plug status (BleSInput.h SINPUT_PLUG_STATUS_*)
NO_BATTERY, CHARGING, CHARGED, ON_BATTERY = 1, 2, 3, 4


@pytest.fixture(scope="module")
def sinput(connected_dut, bt_mac):
    """(dut, hidraw node, library default heartbeat period, or None without one). RESET before and after: the
    heartbeat a test sets doesn't outlive the module, and a run doesn't start from one an earlier run left."""
    if connected_dut.config().get("profile") != "sinput":
        pytest.skip("profile has no SInput power reporting (use --profile sinput)")
    # linux-hid-sinput can still be binding: it recreates the hidraw node and its FEATURES command makes the board
    # send its report twice more (report-on-open), which a test counting reports would take for heartbeats.
    # Wait for the driver here, and for the reports to stop (_quiet, below), before the first test.
    sinput_driver.settle_driver()
    node = hidraw.find_node(SINPUT_VID, SINPUT_PID, mac=bt_mac)
    if node is None:
        pytest.skip("no /dev/hidraw node for the DUT")
    try:
        with hidraw.HidRaw(node):
            pass
    except PermissionError:
        pytest.skip(f"{node} not readable -- run bootstrap-host.sh for the udev rule")
    connected_dut.reset()  # RESET puts the heartbeat back to the library default, whatever an earlier run left
    period = connected_dut.heartbeat()
    with hidraw.HidRaw(node) as h:
        _quiet(h)
    yield connected_dut, node, period
    connected_dut.reset()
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


def _quiet(h, gap=2.0, timeout=8.0):
    """Read until no report has come for `gap` s: report-on-open's two reports are 1.2 s apart."""
    end = time.monotonic() + timeout
    while _reports(h, min(gap, max(0.0, end - time.monotonic()))) and time.monotonic() < end:
        pass


@pytest.mark.parametrize(
    "state, plug",
    [
        ((3, 3, 2, 2), ON_BATTERY),  # present, discharging
        ((3, 2, 3, 2), CHARGING),  # present, charging
        ((3, 2, 2, 2), CHARGED),  # present, neither: full on the charger
        ((2, 0, 0, 0), NO_BATTERY),  # not present
        ((3, 3, 3, 2), CHARGING),  # discharging and charging both set: charging wins
        ((1, 0, 0, 0), NO_BATTERY),  # battery "not supported"
        (
            (3, 2, 1, 2),
            ON_BATTERY,
        ),  # not discharging, "not chargeable": no charged state, so on battery
        ((3, 3, 2, 3), ON_BATTERY),  # critically low: no SInput field for it
    ],
    ids=[
        "on_battery",
        "charging",
        "charged",
        "no_battery",
        "charging_wins",
        "not_supported",
        "not_chargeable",
        "critical",
    ],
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


@pytest.mark.parametrize("level", [0, 1, 100])
def test_battery_level_boundaries(sinput, level):
    dut, node, period = sinput
    _needs_fix(period)
    dut.power_state(0, 0, 0, 0)
    dut.battery(50)
    with hidraw.HidRaw(node) as h:
        _drain(h)
        dut.battery(level)
        got = _reports(h, 1.0)
    assert got, f"BATTERY {level} sent no input report within 1 s"
    assert (got[-1][0], got[-1][1]) == (ON_BATTERY, level), (
        f"plug/level {got[-1][0]}/{got[-1][1]}, expected 4/{level}"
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


def test_heartbeat_adds_nothing_while_input_flows(sinput):
    """The heartbeat only fills idle time: with a press or release every ~100 ms and HEARTBEAT 500, every report is
    one the runner sent."""
    dut, node, period = sinput
    _needs_fix(period)
    assert dut.heartbeat(500) == 500
    sent, got = 0, []
    with hidraw.HidRaw(node) as h:
        _drain(h)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            dut.press(1)
            got += _reports(h, 0.1)
            dut.release(1)
            got += _reports(h, 0.1)
            sent += 2
        got += _reports(h, 0.2)
    assert len(got) == sent, f"{len(got)} reports for {sent} inputs with HEARTBEAT 500"
