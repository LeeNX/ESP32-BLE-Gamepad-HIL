# Features by name

Every gamepad feature the rig tests has a name, and larger ones have named parts: `hats`, `axes.x`, `special.home`.
The list lives in [`host/hil/features.py`](../host/hil/features.py); test tags and `--feature` use it.

| Feature | Parts | Firmware switch ([`hil_profile.h`](../firmware/include/hil_profile.h)) |
|---|---|---|
| `buttons` | - | `HIL_BUTTON_COUNT` (0 to 128) |
| `hats` | - | `HIL_HAT_COUNT` (0 to 4) |
| `axes` | `x` `y` `z` `rx` `ry` `rz` `s1` `s2` | `HIL_AX_X`, `HIL_AX_Y`... |
| `special` | `start` `select` `menu` `home` `back` `volinc` `voldec` `volmute` | `HIL_SP_START`, `HIL_SP_HOME`... |
| `sim` | `rudder` `throttle` `accelerator` `brake` `steering` | `HIL_SIM_RUDDER`, `HIL_SIM_BRAKE`... |
| `reports` | `output` `feature` | `HIL_OUTPUT_REPORT_LEN`, `HIL_FEATURE_REPORT_LEN` (bytes, 0 is off) |
| `sinput` | `imu` `touchpad` `rumble` `rgb` `player_led` `battery` | `HIL_SINPUT` (all of them together) |
| `battery` | - | always on |
| `device_info` | - | always on |
| `latency` | - | always on; the tests need `--bench` (Linux) or `-m latency` (desktop) |

A profile sets the switches; the board reports the result with `CONFIG?` ([serial protocol](serial-protocol.md)).
No pytest test covers `sim` yet ([TODO](TODO.md#feature-coverage-gaps)).

## Running only some features

The same option works on the Linux rig and in `desktop/`:

```bash
# Linux rig, from the repo root
pytest --board esp32dev --profile maxfeat --no-flash --feature hats,battery
./run.sh --profiles default -- --feature axes

# macOS / Windows, from desktop/
pytest --port <port> --profile maxfeat --no-flash --feature hats,battery
```

It picks tests by tag; it doesn't change the board's layout. A test for a feature the flashed profile lacks still
skips. Asking for a part also runs the tests of the whole feature: `--feature axes.x` runs every `axes` test. Tests
without a tag (connection, identity, the descriptor) are left out. An unknown name is an error that lists the known
ones, and so is an unknown tag on a test.

## Tagging a test

```python
pytestmark = pytest.mark.feature("hats")  # a whole file; in a list beside other marks


@pytest.mark.feature("sinput.rumble")  # one test
def test_rumble_reaches_board(sdl3_outputs): ...
```

A new feature goes in `host/hil/features.py` and in the table above.

## Descriptor size

Each feature adds to the HID report descriptor, which the library builds in a fixed buffer: 512 bytes since v0.8.0,
150 before. `RSIZE?` reports the descriptor's size and that `limit`, and the tests compare the two.
