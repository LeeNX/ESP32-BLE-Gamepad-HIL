# Board notes: the ESP32-C3 serial bridge and the ESP32-S3's two USB-C ports

Part of the [ESP32-BLE-Gamepad HIL rig](../README.md) docs.

## ESP32-C3 serial bridge

`hil_runner` writes the command protocol to `Serial`, and on the C3 with this
rig's build (`ARDUINO_USB_CDC_ON_BOOT` unset → `0`) `Serial` is **UART0**
(`GPIO21` TX / `GPIO20` RX), *not* the USB-C port. The USB-C connector on a C3 is
the native USB-Serial/JTAG peripheral — great for flashing, but it carries no
`hil_runner` I/O in this build, and even with CDC-on-boot it re-enumerates on
every chip reset and `serial.Serial()` can wedge on the half-open handle.

So the C3 wants **two interfaces**: flash over USB-C, talk over an external
3.3 V USB-UART bridge on UART0. The harness supports a `flash_port` distinct
from `port`:

```toml
[board.esp32c3]
port       = "/dev/serial/by-id/usb-<CP2102-or-CH340-bridge>-if00-port0"   # UART0
flash_port = "/dev/serial/by-id/usb-Espressif_USB_JTAG_serial_debug_unit_…-if00"  # USB-C
```

(`flash_port` defaults to `port`; `--flash-port` / `HIL_FLASH_PORT` override.)

### Wiring — ESP32-C3 SuperMini

The SuperMini has **no onboard USB-UART chip**, so an external adapter set to
**3.3 V logic** (the C3 is not 5 V tolerant) is mandatory:

| USB-UART adapter | C3 SuperMini | |
|---|---|---|
| `GND` | `GND` | common ground is required |
| `TX` (adapter → C3) | `GPIO20` (U0RXD) | pin nearest the USB-C shell, one side |
| `RX` (adapter ← C3) | `GPIO21` (U0TXD) | pin nearest the USB-C shell, other side |
| `VCC` | **leave unconnected** | board is powered + flashed via USB-C |

## ESP32-S3 dual-USB-C setup

Same underlying story as the C3 — `esp32-s3-devkitc-1` sets `ARDUINO_USB_MODE=1`
but not `ARDUINO_USB_CDC_ON_BOOT`, so `Serial` (hil_runner's command protocol)
is **UART0**, not the native USB port — but boards like the **ESP32-S3-DevKitC-1**
that expose **two USB-C connectors** already have the UART-bridge half of that
story built in, no soldering required:

| Port (silkscreen) | Interface | Use as |
|---|---|---|
| **"USB"** | native USB-OTG (the S3's built-in USB peripheral) | optional `flash_port` — see below |
| **"UART"** | onboard CP2102/CH340 bridge → UART0, with the DTR/RTS auto-reset circuit | `port`, and flashing |

```toml
[board.esp32s3]
port       = "/dev/serial/by-id/usb-<CP2102-or-CH340-bridge>-if00-port0"  # "UART" port: commands + flashing
# flash_port = "/dev/serial/by-id/usb-Espressif…-if00"                   # "USB" port: see below
```

Plug **both** cables into the powered hub, `ls -l /dev/serial/by-id/` to tell
them apart (the native port identifies as an Espressif device; the bridge as a
Silicon Labs/CP210x or CH340), and set `port`. With `flash_port` unset the
board is flashed through the bridge too, exactly like `esp32dev`.

**Prefer flashing through the bridge on a Raspberry Pi 3B+** (and probably any
single-controller host): flashing over the native port makes the S3 drop off
the bus mid-transfer when esptool resets it, and on the 3B+ — one `dwc_otg`
controller shared by every USB port *and* `eth0` — that produced bursts of
12-14 `dwc_otg_hcd_urb_dequeue ... Timed out` warnings per flash, the failure
mode that wedged USB and Ethernet on 2026-09-11 and 2026-10-04. Through the
bridge it's usually ~2, but a single reset can still leave a burst of 6–9 (seen
2026-10-05), which is why `[rig].health_dwc_burst` defaults to 12. Watch for it with
`dmesg | grep -c dwc_otg_hcd_urb_dequeue` climbing after flashes, or
`PYTHONPATH=host python3 -m hil.usbhealth check`. Setting `flash_port` to the
native port still works where the host copes; it's capped at 115200 like the
C3 (`tester/flash.py`'s `SLOW_CHIPS`). The C3 has no such choice: its bridge is
wired to GPIO20/21 only (no EN/IO0), so it can only be flashed natively.

With `flash_port` unset, **unplug the "USB" cable** too: nothing uses it, and it
still re-enumerates on every reset (each flash, each of the observer matrix's
RTS resets). Those bursts were what kept tripping `tester/test-matrix.sh`'s
health guard on 2026-10-05. The "UART" port powers the board on its own.

A single-USB-C S3 board (no separate UART bridge) is the C3 situation: it needs
an external 3.3 V USB-UART adapter on UART0 — check your board's pinout for the
`U0TXD`/`U0RXD` pins (not necessarily GPIO43/44; that's DevKitC-1-specific).
