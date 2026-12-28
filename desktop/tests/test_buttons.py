"""Buttons as a game sees them: PRESS <n> on the serial channel -> SDL's
joystick view of the DUT reports exactly button <n> down.

`-m sdl` -- SDL's per-OS joystick driver (IOKit / RawInput / evdev) does the
HID parsing and control numbering, the same as any game. This is the
behavioural check; raw report bytes are `-m hid` / test_hid_reports.py.

Needs the board bonded to this host: run `pair-assist.py` first.
"""

import hostos
import pytest

from hil import sinput_bits

pytestmark = [pytest.mark.sdl, pytest.mark.feature("buttons")]

sdlgamepad = pytest.importorskip("sdlgamepad", exc_type=ImportError)


@pytest.fixture(autouse=True)
def _reset(dut, sdlpad):
    dut.reset()
    sdlgamepad.wait_until(lambda: sdlgamepad.buttons(sdlpad), set())
    yield


def _btns(sdlpad, want):
    return sdlgamepad.wait_until(lambda: sdlgamepad.buttons(sdlpad), want)


# The firmware's special buttons, in `SPECIAL PRESS <n>` order.
SPECIALS = ("start", "select", "menu", "home", "back", "volinc", "voldec", "volmute")
# macOS (SDL 2.32.10, measured 2026-12-27): SDL gives each special its own button after the numbered ones, except
# `menu` (Generic Desktop 0x86, System App Menu), which it doesn't show at all.
MACOS_UNSEEN = {"menu"}


def _specials(cfg):
    """The special buttons this profile has."""
    return [] if cfg.get("special", "none") == "none" else cfg["special"].split(",")


def _sdl_button(cfg, n):
    """The SDL button (1-based) firmware button `n` lands on: `n` itself, except on `sinput`, whose SInput button
    order is the library's (hil.sinput_bits). SDL2 has no SInput driver, so it shows SInput's field as plain buttons."""
    return sinput_bits.LIB_BIT[n] + 1 if cfg["profile"] == "sinput" else n


def test_sdl_sees_the_profile_shape(dut, sdlpad):
    """SDL's button / axis / hat counts match the firmware profile, special buttons included."""
    cfg = dut.config()
    specials = _specials(cfg)
    if cfg["profile"] == "sinput":
        # SInput's whole button field: numbered buttons, specials and the d-pad, which is buttons and not a hat.
        assert sdlpad.get_numbuttons() == sinput_bits.FIELD_BITS
    elif specials and hostos.NAME != "macos":
        # Which specials SDL shows there hasn't been measured: only the numbered buttons are sure.
        assert sdlpad.get_numbuttons() >= cfg["buttons"]
    else:
        seen = [s for s in specials if s not in MACOS_UNSEEN]
        assert sdlpad.get_numbuttons() == cfg["buttons"] + len(seen)
    assert sdlpad.get_numaxes() == len(cfg["axes"])
    assert sdlpad.get_numhats() == (0 if cfg["profile"] == "sinput" else cfg["hats"])


def test_each_button_is_seen_alone(dut, sdlpad):
    """Every configured button: press -> SDL sees that button only; release -> {}."""
    cfg = dut.config()
    for b in range(1, cfg["buttons"] + 1):
        want = {_sdl_button(cfg, b)}
        dut.press(b)
        down = _btns(sdlpad, want)
        assert down == want, f"button {b}: SDL saw {down}, want {want}"
        dut.release(b)
        assert _btns(sdlpad, set()) == set(), f"button {b} release: SDL still sees it"


def test_buttons_are_one_to_one(dut, sdlpad):
    """No two firmware buttons collapse onto the same SDL index."""
    n = dut.config()["buttons"]
    seen = {}
    for b in range(1, n + 1):
        dut.press(b)
        down = sdlgamepad.wait_until(lambda: sdlgamepad.buttons(sdlpad), lambda v: len(v) == 1)
        dut.release(b)
        _btns(sdlpad, set())
        assert len(down) == 1, f"button {b}: SDL saw {down}"
        idx = next(iter(down))
        assert idx not in seen.values(), f"buttons {seen}, {b} all map to SDL #{idx}"
        seen[b] = idx


def test_two_buttons_combine(dut, sdlpad):
    cfg = dut.config()
    a, z = 1, cfg["buttons"]
    sa, sz = _sdl_button(cfg, a), _sdl_button(cfg, z)
    dut.press(a)
    dut.press(z)
    assert _btns(sdlpad, {sa, sz}) == {sa, sz}

    dut.release(a)
    assert _btns(sdlpad, {sz}) == {sz}
    dut.release(z)
    assert _btns(sdlpad, set()) == set()


@pytest.mark.feature("special")
@pytest.mark.skipif(
    hostos.NAME != "macos", reason="which specials SDL shows is measured on macOS only"
)
def test_each_special_is_its_own_button(dut, sdlpad):
    """Every special SDL shows lights one button, that no numbered button and no other special has; the ones in
    MACOS_UNSEEN light nothing. On `sinput` it's the special's own SInput bit."""
    cfg = dut.config()
    specials = _specials(cfg)
    if not specials:
        pytest.skip(
            f"profile {cfg['profile']!r} has no special buttons (use specials / maxfeat / sinput)"
        )
    numbered = {_sdl_button(cfg, n) for n in range(1, cfg["buttons"] + 1)}
    owner = {}
    for name in specials:
        n = SPECIALS.index(name)
        dut.special("PRESS", n)
        if name in MACOS_UNSEEN:
            sdlgamepad.settle(0.5)
            down = sdlgamepad.buttons(sdlpad)
            assert down == set(), f"{name}: SDL now shows it, as {down}: update MACOS_UNSEEN"
        else:
            down = _btns(sdlpad, lambda v: len(v) == 1)
            assert len(down) == 1, f"{name}: SDL saw {down}"
            b = down.pop()
            assert b not in numbered, f"{name}: landed on a numbered button's, SDL {b}"
            if cfg["profile"] == "sinput":
                assert b == sinput_bits.SPECIAL_BIT[n] + 1, f"{name}: SDL button {b}"
            assert b not in owner, f"{name} and {owner[b]} are both SDL button {b}"
            owner[b] = name
        dut.special("RELEASE", n)
        assert _btns(sdlpad, set()) == set(), f"{name} release: SDL still sees a button"
