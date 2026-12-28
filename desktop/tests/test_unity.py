"""Hats as a Unity game sees them: the Unity Input System probe (`unityprobe.py`) reading the DUT while
`HAT <idx> <dir>` moves one firmware hat at a time. The checks from lemmingDev/ESP32-BLE-Gamepad#364:

- Unity makes a device at all, without logging an exception (Input System < 1.20 crashes on 8-bit hats)
- one Unity hat per firmware hat, each on its own state bits (several hats in one HID collection mirror on Windows)
- each firmware hat moves exactly one Unity hat, a different one each, to the right direction

`-m unity`. Needs a profile with hats (`default` = 4, `specials` = 1), the board bonded to this host
(`pair-assist.py`), and a probe build: `--unity-probe=<UnityProbe.app>` or $HIL_UNITY_PROBE. The probe's Input System
version is in its build name (`unityprobe-<editor>-is<version>-<target>`); run one below 1.20 and one at 1.20+ to see
both sides of the crash. Unity's own hat order is learnt, not assumed: SDL sees this library's hats reversed
(`test_hats.py`), and Unity reads the same descriptor.
"""

import pytest
import unityprobe

pytestmark = [pytest.mark.unity, pytest.mark.feature("hats")]

# firmware HAT <idx> <v> -> Unity Dpad (sign x, sign y)   (v: 0=centre, 1=N, clockwise to 8=NW)
DIR_TO_XY = {
    0: (0, 0),
    1: (0, 1),
    2: (1, 1),
    3: (1, 0),
    4: (1, -1),
    5: (0, -1),
    6: (-1, -1),
    7: (-1, 0),
    8: (-1, 1),
}


@pytest.fixture(scope="session")
def unitypad(pytestconfig, dut, device_name):
    given = pytestconfig.getoption("unity_probe")
    player = unityprobe.find_player(given)
    if given and player is None:
        pytest.fail(f"--unity-probe / $HIL_UNITY_PROBE names {given!r}, which doesn't exist")
    if player is None:
        pytest.skip(
            "no Unity probe: build leenx-foss/unity-inputsystem-probe, then --unity-probe=<UnityProbe.app>"
        )
    if not dut.connected():
        pytest.skip("board not bonded/connected -- run  python pair-assist.py --port <port>  first")
    dut.reset()
    p = unityprobe.Probe(player, match=f"*{device_name}*")
    yield p
    p.stop()


@pytest.fixture(scope="session")
def unitydev(unitypad):
    dev = unitypad.device()
    s = unitypad.start()
    if s:
        print(
            f"\n[unity] Unity {s.get('unity')}, Input System {s.get('inputsystem')}, {s.get('platform')}"
        )
    if dev:
        hats = " ".join(
            f"{h['name']}@{h['byte'] * 8 + h['bit']}/{h['bits']}" for h in dev.get("hats") or []
        )
        print(
            f"[unity] {dev.get('product') or dev['name']} as {dev['layout']}; hats: {hats or 'none'}"
        )
    return dev


@pytest.fixture
def hatcfg(dut, unitydev):
    cfg = dut.config()
    if not cfg["hats"]:
        pytest.skip(f"profile {cfg['profile']!r} has no hats (use default / specials)")
    if not unitydev:
        pytest.fail("Unity made no device, so no hats to check (see test_unity_device)")
    dut.reset()
    return cfg


def test_unity_device(unitypad, unitydev):
    """Unity builds a device for the DUT and logs no exception doing it."""
    assert unitydev, f"Unity made no device for the DUT: {unitypad.why_no_device()}"
    exc = unitypad.exceptions()
    assert not exc, "Unity logged: " + "; ".join(unityprobe.first_line(e) for e in exc[:3])


def test_unity_hat_count(hatcfg, unitydev):
    assert len(unitydev["hats"]) == hatcfg["hats"]


def test_unity_hats_own_bits(hatcfg, unitydev):
    """No two hat controls read the same state bits: the Windows mirroring of hat onto hatN."""
    ranges = {
        h["name"]: range(h["byte"] * 8 + h["bit"], h["byte"] * 8 + h["bit"] + h["bits"])
        for h in unitydev["hats"]
    }
    shared = sorted(
        (a, b) for a in ranges for b in ranges if a < b and set(ranges[a]) & set(ranges[b])
    )
    assert not shared, (
        f"hats share state bits: {shared} ({ {n: (r.start, r.stop) for n, r in ranges.items()} })"
    )


def test_unity_each_hat_moves_alone(hatcfg, dut, unitypad):
    """Every firmware hat, every direction: exactly one Unity hat moves, to the right direction, and each firmware
    hat drives a different Unity hat."""
    driven = {}
    for fw_hat in range(1, hatcfg["hats"] + 1):
        for direction, xy in DIR_TO_XY.items():
            if direction == 0:
                continue
            dut.hat(fw_hat, direction)
            hats = unitypad.wait_hats(lambda h: xy in h.values())  # noqa: B023
            moved = {n: v for n, v in hats.items() if v != (0, 0)}
            assert list(moved.values()) == [xy], (
                f"fw hat {fw_hat} dir {direction}: Unity hats {moved}, want one {xy}"
            )
            name = next(iter(moved))
            assert driven.setdefault(fw_hat, name) == name, (
                f"fw hat {fw_hat} moved {driven[fw_hat]}, then {name}"
            )
        dut.hat(fw_hat, 0)
        hats = unitypad.wait_hats(lambda h: all(v == (0, 0) for v in h.values()))
        assert all(v == (0, 0) for v in hats.values()), (
            f"fw hat {fw_hat} centred, Unity hats {hats}"
        )
    names = list(driven.values())
    assert len(set(names)) == len(names), f"firmware hats share Unity hats: {driven}"
    print(f"\n[unity] firmware hat -> Unity hat: {driven}")
