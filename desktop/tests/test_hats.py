"""Hats as a game sees them: `HAT <idx> <0..8>` on the serial channel -> SDL's
joystick view moves the matching hat to the matching 8-way direction.

`-m sdl`. Needs a profile with hats (`default` = 4, `maxfeat` = 1) and the
board bonded to this host (`pair-assist.py`).

macOS/SDL surfaces **all** the hats (unlike Linux evdev, which only ever makes
`ABS_HAT0`), but the library emits the hat fields **reversed**, so firmware hat
`h` shows up as SDL hat `n_hats - h`. That reversal is pinned here (it's the
desktop equivalent of the rig's reversed-hat xfail).

Windows, SDL2: SDL's DirectInput driver reads hats 2-4 as "up" from when it opens the joystick until each first
moves (sdlgamepad.dinput_pov_bug). test_hats_centred_at_open pins that as a strict xfail; the other tests move each
hat once first there, so they check the mapping, not that stale state.
"""

import pytest

pytestmark = [pytest.mark.sdl, pytest.mark.feature("hats")]

from hil import sinput_bits  # noqa: E402

sdlgamepad = pytest.importorskip("sdlgamepad", exc_type=ImportError)

# firmware HAT <idx> <v>  ->  SDL get_hat() (x, y)   (v: 0=centre, 1=N, CW to 8=NW)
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


# SDL joysticks whose hats have each been moved once (_unstick_hats).
_unstuck = set()


def _unstick_hats(dut, sdlpad, n):
    """Where SDL2's DirectInput bug leaves hats reading "up" until they move, move each once and back."""
    if not sdlgamepad.dinput_pov_bug(sdlpad) or sdlpad.get_instance_id() in _unstuck:
        return
    for fw_hat in range(1, n + 1):
        dut.hat(fw_hat, 3)
        sdlgamepad.settle()
        dut.hat(fw_hat, 0)
        sdlgamepad.settle()
    _unstuck.add(sdlpad.get_instance_id())


@pytest.fixture
def _hatcfg(dut, sdlpad):
    cfg = dut.config()
    if cfg["profile"] == "sinput":
        pytest.skip("SInput's d-pad is buttons, not a hat: test_sinput_dpad_is_buttons")
    if not cfg["hats"]:
        pytest.skip(f"profile {cfg['profile']!r} has no hats (use default / maxfeat)")
    dut.reset()
    sdlgamepad.settle()
    yield cfg


def test_hats_centred_at_open(_hatcfg, sdlpad, request):
    """With the board's hats centred, SDL reads every hat centred from the moment it opens the joystick: what a
    game sees before the player touches a hat."""
    if (
        sdlgamepad.dinput_pov_bug(sdlpad) and _hatcfg["hats"] > 1
    ):  # hat 1 reads right: a one-hat profile passes
        request.applymarker(
            pytest.mark.xfail(
                strict=True,
                reason="SDL2 DirectInput reads hats 2-4 as up until first moved "
                "(fixed in SDL 7341f04 / 3.4.12, not SDL2)",
            )
        )
    assert sdlgamepad.hats_at_open(sdlpad) == [(0, 0)] * _hatcfg["hats"]


def _sdl_index(n_hats, fw_hat):
    """The library reverses the hat fields."""
    return n_hats - fw_hat


def test_sdl_hat_count(_hatcfg, sdlpad):
    assert sdlpad.get_numhats() == _hatcfg["hats"]


def test_each_hat_all_directions(_hatcfg, dut, sdlpad):
    """Every firmware hat, every direction: the reversed SDL hat shows the right
    (x, y), and no other hat moves."""
    n = _hatcfg["hats"]
    _unstick_hats(dut, sdlpad, n)
    for fw_hat in range(1, n + 1):
        want_idx = _sdl_index(n, fw_hat)
        for direction, xy in DIR_TO_XY.items():
            dut.hat(fw_hat, direction)
            sdlgamepad.wait_until(lambda: sdlgamepad.hats(sdlpad)[want_idx], xy)  # noqa: B023
            hats = sdlgamepad.hats(sdlpad)
            assert hats[want_idx] == xy, (
                f"fw hat {fw_hat} dir {direction} -> SDL hat {want_idx} = {hats[want_idx]}, want {xy}"
            )
            for other in range(n):
                if other != want_idx:
                    assert hats[other] == (0, 0), f"fw hat {fw_hat} also moved SDL hat {other}"
        dut.hat(fw_hat, 0)
        sdlgamepad.settle()


def test_hats_are_one_to_one(_hatcfg, dut, sdlpad):
    """Each firmware hat drives a distinct SDL hat."""
    n = _hatcfg["hats"]
    _unstick_hats(dut, sdlpad, n)
    driven = {}
    for fw_hat in range(1, n + 1):
        dut.hat(fw_hat, 3)  # E
        sdlgamepad.wait_until(
            lambda: any(xy != (0, 0) for xy in sdlgamepad.hats(sdlpad)), lambda v: v
        )
        moved = {i for i, xy in enumerate(sdlgamepad.hats(sdlpad)) if xy != (0, 0)}
        dut.hat(fw_hat, 0)
        sdlgamepad.wait_until(
            lambda: all(xy == (0, 0) for xy in sdlgamepad.hats(sdlpad)), lambda v: v
        )
        assert len(moved) == 1, f"fw hat {fw_hat} moved SDL hats {moved}"
        idx = moved.pop()
        assert idx not in driven.values(), f"fw hats {driven} and {fw_hat} both drive SDL hat {idx}"
        driven[fw_hat] = idx


def test_sinput_dpad_is_buttons(dut, sdlpad):
    """`sinput`: HAT 1 drives SInput's four d-pad buttons, two of them on a diagonal. SDL2, with no SInput driver,
    shows them as plain buttons and no hat."""
    cfg = dut.config()
    if cfg["profile"] != "sinput":
        pytest.skip(f"profile {cfg['profile']!r} has real hats or none (--profile sinput)")
    dut.reset()
    sdlgamepad.settle()
    assert sdlpad.get_numhats() == 0
    for direction, (x, y) in DIR_TO_XY.items():
        names = {1: ["up"], -1: ["down"], 0: []}[y] + {1: ["right"], -1: ["left"], 0: []}[x]
        want = {sinput_bits.DPAD_BIT[n] + 1 for n in names}
        dut.hat(1, direction)
        down = sdlgamepad.wait_until(lambda: sdlgamepad.buttons(sdlpad), want)
        assert down == want, f"HAT 1 {direction}: SDL saw {down}, want {want} ({names})"
    dut.hat(1, 0)
