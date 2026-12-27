"""Buttons as a game sees them: PRESS <n> on the serial channel -> SDL's
joystick view of the DUT reports exactly button <n> down.

`-m sdl` -- SDL's per-OS joystick driver (IOKit / RawInput / evdev) does the
HID parsing and control numbering, the same as any game. This is the
behavioural check; raw report bytes are `-m hid` / test_hid_reports.py.

Needs the board bonded to this host: run `pair-assist.py` first.
"""

import hostos
import pytest

pytestmark = pytest.mark.sdl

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
    """The specials this profile sends as controls of their own. `sinput` lists some too, but there they are bits
    of its normal button field, already counted in `buttons`."""
    if cfg["profile"] == "sinput" or cfg.get("special", "none") == "none":
        return []
    return cfg["special"].split(",")


def test_sdl_sees_the_profile_shape(dut, sdlpad):
    """SDL's button / axis / hat counts match the firmware profile, special buttons included."""
    cfg = dut.config()
    specials = _specials(cfg)
    if specials and hostos.NAME != "macos":
        # Which specials SDL shows there hasn't been measured: only the numbered buttons are sure.
        assert sdlpad.get_numbuttons() >= cfg["buttons"]
    else:
        seen = [s for s in specials if s not in MACOS_UNSEEN]
        assert sdlpad.get_numbuttons() == cfg["buttons"] + len(seen)
    assert sdlpad.get_numaxes() == len(cfg["axes"])
    assert sdlpad.get_numhats() == cfg["hats"]


def test_each_button_is_seen_alone(dut, sdlpad):
    """Every configured button: press -> SDL sees {b} only; release -> {}."""
    n = dut.config()["buttons"]
    for b in range(1, n + 1):
        dut.press(b)
        assert _btns(sdlpad, {b}) == {b}, f"button {b}: SDL saw {sdlgamepad.buttons(sdlpad)}"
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
    n = dut.config()["buttons"]
    a, z = 1, n
    dut.press(a)
    dut.press(z)
    assert _btns(sdlpad, {a, z}) == {a, z}

    dut.release(a)
    assert _btns(sdlpad, {z}) == {z}
    dut.release(z)
    assert _btns(sdlpad, set()) == set()


@pytest.mark.skipif(
    hostos.NAME != "macos", reason="which specials SDL shows is measured on macOS only"
)
def test_each_special_is_its_own_button(dut, sdlpad):
    """Every special SDL shows lights one button, past the numbered ones and shared with no other special; the
    ones in MACOS_UNSEEN light nothing."""
    cfg = dut.config()
    specials = _specials(cfg)
    if not specials:
        pytest.skip(
            f"profile {cfg['profile']!r} has no special buttons of its own (use specials / maxfeat)"
        )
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
            assert b > cfg["buttons"], f"{name}: landed on numbered button {b}"
            assert b not in owner, f"{name} and {owner[b]} are both SDL button {b}"
            owner[b] = name
        dut.special("RELEASE", n)
        assert _btns(sdlpad, set()) == set(), f"{name} release: SDL still sees a button"
