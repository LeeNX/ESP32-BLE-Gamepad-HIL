"""Read the DUT the way a game does -- SDL's joystick subsystem, via pygame.

SDL is what real apps use. Its per-OS joystick driver (IOKit on macOS, RawInput
/ WGI on Windows, evdev on Linux) applies the same HID parsing and control
numbering a game sees -- so `-m sdl` tests answer "what does an app on this OS
make of the device?", which raw HID reports (`-m hid`) can't.

Headless: SDL_VIDEODRIVER=dummy, no window. A game controller needs no TCC
grant on macOS. Poll model -- call pump() then read get_button/get_axis/get_hat;
no event queue needed.
"""

import os
import sys
import time

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
# read state even though our process isn't foreground
os.environ.setdefault("SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", "1")
if sys.platform == "darwin":
    # macOS 27: GCController.supportsHIDDevice() says yes for a generic BLE HID
    # gamepad, so SDL's IOKit driver steps aside for its GameController (MFi)
    # driver -- but GameController never surfaces the device (GCController
    # .controllers() stays empty), and SDL sees no joystick at all. Off, IOKit
    # takes it. SDL 2.32 honours the hint, 2.28 doesn't (pygame-ce >= 2.5.8, not pygame's
    # SDL 2.28). See docs/macos-sdl.md.
    os.environ.setdefault("SDL_JOYSTICK_MFI", "0")

try:
    import pygame  # noqa: E402  -- after the SDL_* env is set
except Exception as e:
    # Not only "not installed": Windows Smart App Control blocks pygame-ce's unsigned DLLs ("An Application Control
    # policy has blocked this file"). Drop the half-loaded pygame modules, or the next import fails with a misleading
    # AttributeError instead of that reason. One ImportError either way, so the -m sdl files skip with the reason
    # (pytest.importorskip) instead of failing collection for every run.
    for name in [m for m in sys.modules if m == "pygame" or m.startswith("pygame.")]:
        del sys.modules[name]
    raise ImportError(f"pygame won't load: {type(e).__name__}: {e}") from e


import hostos  # noqa: E402

# The firmware's Device Information manufacturer (HIL_DIS_MANUFACTURER, firmware/include/hil_profile.h): SDL
# puts it in front of the product name where it reads the HID strings.
MANUFACTURER = "LeeNX-HIL"


# Joystick instance id -> its hats as SDL read them when find() opened it, before any hat event (hats_at_open).
_AT_OPEN = {}


def _opened(j):
    _AT_OPEN.setdefault(j.get_instance_id(), hats(j))
    return j


def hats_at_open(j):
    """`j`'s hats as SDL read them when find() opened it: what a game sees before the player touches a hat."""
    return _AT_OPEN.get(j.get_instance_id())


def dinput_pov_bug(j):
    """SDL2's DirectInput driver, on its polled read when it opens a joystick, reads hat n from rgdwPOV[4 * n]
    (a byte offset used as an index): right for hat 0, button bytes for hats 1-3, which read 0 = north with no
    button down. Buffered events set them right once the hat moves. SDL fixed it in 7341f04 (SDL 3.4.12), not in
    SDL2. True where it applies to `j`: Windows, SDL before 3.4.12, the DirectInput driver (its GUID ends in 00,
    where SDL's other drivers put a letter). docs/desktop/setup-windows.md, "-m sdl on Windows"."""
    return (
        hostos.NAME == "windows"
        and pygame.get_sdl_version() < (3, 4, 12)
        and j.get_guid()[28:30] == "00"
    )


def init():
    pygame.init()
    pygame.joystick.init()


def _guid_vid_pid(vid, pid):
    # SDL joystick GUID: bytes 4-5 = vendor LE, 8-9 = product LE (hex chars
    # 8..12 and 16..20). e.g. VID 0x1D34 PID 0x8010 -> "341d" / "1080".
    return f"{vid & 0xFF:02x}{vid >> 8:02x}", f"{pid & 0xFF:02x}{pid >> 8:02x}"


def _lone_hid_is(vid, pid, addr):
    """True if the board at Bluetooth address `addr` is the only HID gamepad with this VID/PID hidapi lists, and the
    OS has HID devices for that address (hostos.hid_paths): then a lone SDL joystick with the VID/PID is that board,
    not another one bonded here while the board is linked to some other host. False when it can't be told."""
    if not addr:
        return False
    paths = hostos.hid_paths(addr)
    if not paths:
        return False
    try:
        import hid
    except ImportError:
        return False
    pads = {e["path"] for e in hid.enumerate(vid, pid) if (e["usage_page"], e["usage"]) == (1, 5)}
    return len(pads) == 1 and pads <= paths


def find(vid, pid, name=None, timeout=10.0, addr=None):
    """The SDL Joystick for VID/PID (open), or None. Retries -- a fresh
    bond can take a moment to enumerate.

    Several bonded boards share the VID/PID: with `name` (the advertised name),
    only the one joystick SDL names after it counts -- never another board's.
    Without a name, a VID/PID match counts only if it's the only one. Where SDL
    names the device without its HID strings (Windows), a lone VID/PID match
    counts only if the board's Bluetooth address `addr` (ADDR?) shows it's the
    board (_lone_hid_is). Two boards paired to a Windows PC: refused, as SDL
    can't tell them apart."""
    want_vid, want_pid = _guid_vid_pid(vid, pid)
    end = time.time() + timeout
    while time.time() < end:
        pygame.event.pump()
        matches = []
        for i in range(pygame.joystick.get_count()):
            j = pygame.joystick.Joystick(i)
            g = j.get_guid()
            if g[8:12] == want_vid and g[16:20] == want_pid:
                matches.append(j)
        if name:
            # SDL names it "<manufacturer> <product>" (LeeNX-HIL HILmac c3): the whole name, not a substring, so
            # "HILmac c3" can't pick "HILmac c3 v2". Two with the same name: refuse rather than guess.
            named = [
                j for j in matches if j.get_name() == name or j.get_name().endswith(" " + name)
            ]
            if len(named) == 1:
                return _opened(named[0])
            # Windows names a HID gamepad after its layout ("8 axis 64 button device with hat switch"), without the
            # board's strings, so no name can match there. Then, and only then, a lone VID/PID match counts, if the
            # OS's HID devices say it's this board (by address). Where SDL does carry the strings (macOS: "LeeNX-HIL
            # HILmac c3"), a name that doesn't match is another board.
            if (
                not named
                and len(matches) == 1
                and MANUFACTURER not in matches[0].get_name()
                and _lone_hid_is(vid, pid, addr)
            ):
                return _opened(matches[0])
        elif len(matches) == 1:
            return _opened(matches[0])
        time.sleep(0.3)
    return None


def settle(seconds=0.2):
    """Let a state change propagate through SDL, then refresh."""
    time.sleep(seconds)
    pygame.event.pump()


def buttons(j):
    """1-based set of buttons SDL currently reports down."""
    pygame.event.pump()
    return {i + 1 for i in range(j.get_numbuttons()) if j.get_button(i)}


def axes(j):
    pygame.event.pump()
    return [j.get_axis(i) for i in range(j.get_numaxes())]


def hats(j):
    pygame.event.pump()
    return [j.get_hat(i) for i in range(j.get_numhats())]


def rumble(j, low=1.0, high=1.0, ms=300):
    """True if SDL accepted the rumble request. Expect False here: this HID
    descriptor has no force-feedback usage, and SDL's rumble needs either that
    or a hardcoded per-VID/PID driver this custom device doesn't have.
    Confirmed False on both this (macOS) and the Linux rig -- see docs/desktop/findings-macos.md
    "What macOS/SDL does differently from the Linux rig"."""
    return j.rumble(low, high, ms)


def wait_until(read, want, timeout=2.0, poll=0.02):
    """Pump SDL until `read()` equals `want` (or a matcher returns True), or
    timeout. Returns the last value read -- assert on it so a failure shows what
    SDL actually settled on. macOS's BLE-HID tail is jittery (see -m latency),
    so a fixed sleep isn't enough for the tight state-equality checks."""
    match = want if callable(want) else (lambda v: v == want)
    end = time.time() + timeout
    val = read()
    while not match(val) and time.time() < end:
        time.sleep(poll)
        pygame.event.pump()
        val = read()
    return val
