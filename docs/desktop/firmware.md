# Ready-made firmware for your own board

Part of the [desktop tester](../../desktop/README.md) docs. Commands run from the repo root unless a step says
otherwise. On Windows `python3` is `desktop\.venv\Scripts\python`, on macOS `desktop/.venv/bin/python` (it needs
pyserial and esptool, from `desktop/requirements.txt`).

Releases after v0.18.0 carry **desktop bundles**: the same firmware as the rig's, built for a board on a desk. No
PlatformIO, no custom build:

1. [Check the chip and the port](#1-which-chip-which-port)
2. [Fetch and flash a bundle](#2-fetch-and-flash)
3. [Check that it answers](#3-check-that-it-answers)
4. [Set its LED](#4-set-the-led-optional), if you want one (optional)

Then pair it: [pairing.md](pairing.md).

| | Desktop bundle | Rig bundle |
|---|---|---|
| Fetch | `tester/fetch_release.py --desktop` | `tester/fetch_release.py` |
| Bluetooth name | `HILdev c3-077A`: the chip and the end of the board's own address. Rigs leave it alone | `HILpad <board>`: the rig's own |
| C3 / S3 console | the chip's own **USB** port | the **UART** pins, or the S3's UART port |
| esp32dev console | its USB-UART bridge (it has no other) | the same |
| Profiles | `default` `specials` `sinput` | all six |
| Run on the rig before release | no: the same source, with the console on another port | yes |

## 1. Which chip, which port

```bash
python3 -m serial.tools.list_ports -v         # the ports, with their USB IDs (VID:PID)
python3 -m esptool --port <port> chip_id      # the chip on that port
```

The chip decides the bundle, whatever the board is called: `ESP32-D0WD` / `ESP32-WROOM` → `esp32dev`, `ESP32-C3` →
`esp32c3`, `ESP32-S3` → `esp32s3`. Other chips (S2, C6, H2) have no bundle.

The **USB ID** says what the cable is plugged into. Go by that, not by the port's name (some bridges also show up as
`usbmodem` on a Mac):

| USB ID | It is | C3 or S3: use |
|---|---|---|
| `303A:…` | the chip's own USB port | a **desktop** bundle |
| `10C4:…` (CP210x), `1A86:…` (CH34x), `0403:…` (FTDI) | a USB-UART bridge on the board | a **rig** bundle, or move the cable to the board's other USB port |

An S3 DevKitC-1 has both, labelled `USB` and `UART`. Most small C3 boards have only the chip's own. A classic ESP32
always has a bridge, and either kind of bundle answers on it.

`tester/flash.py` checks this too and warns when the bundle's console won't be on the port you flash through.

**Flash size**: the bundles need 4 MB (`esp32dev`, `esp32c3`) or 8 MB (`esp32s3`). `python3 -m esptool --port <port>
flash_id` shows it.

## 2. Fetch and flash

```bash
python3 tester/fetch_release.py --desktop --board esp32c3     # the latest release; prints each bundle's path
python3 tester/flash.py <bundle> --port <port>
```

Take `default` first. The first flash of a new board also writes the partition table and clears its settings.

If esptool can't connect, hold **BOOT**, tap **RESET** (or plug the cable in while holding BOOT), let go and try again.

## 3. Check that it answers

```bash
python3 -m serial.tools.miniterm <port> 115200        # Ctrl+] leaves; type a command, then Enter
```

| Type | Expect |
|---|---|
| `PING` | `PONG`: the console works |
| `ID?` | `ID hil_runner profile=default board=esp32c3 …`: the board type and profile you flashed |
| `NAME?` | `NAME HILdev c3-077A`: what to look for in the computer's Bluetooth list. The last four digits are your board's own |
| `STATS?` | `… adv=1 …`: it is advertising |

| If | Then |
|---|---|
| nothing comes back | the console is on the other port: compare the USB ID with the table above, and flash the other kind of bundle (or move the cable) |
| the port comes and goes every few seconds | the chip restarts in a loop: a blank chip, or a bundle for another flash size. Flash it again, holding BOOT |
| you want a name you'll recognise | `NAME HILdev kitchen` (18 characters at most): the board restarts under that name and keeps it. `NAME -` goes back to the built-in one |

The four digits are the end of the board's **Bluetooth** address, the one `ADDR?` and Bluetooth scanners show. The MAC
that esptool prints is the chip's base address, which is 2 lower: `…:78` there is `…:7A` here.

## 4. Set the LED (optional)

Desktop bundles leave the LED off, because its pin differs from board to board. Set yours once on the console: it is
stored on the board and works at once.

| Board | Command | |
|---|---|---|
| Most esp32dev boards (DevKit V1, NodeMCU-32S) | `LED PIN 2` | the LED on our boards |
| ESP32-S3-DevKitC-1 v1.0 | `LED PIN RGB48` | the LED on our boards |
| ESP32-S3-DevKitC-1 v1.1 | `LED PIN RGB38` | from the maker's docs |
| ESP32-C3 SuperMini | `LED PIN 8 INV` | wired this way on our C3 |
| ESP32-C3-DevKitM-1 / DevKitC-02 | `LED PIN RGB8` | from the maker's docs |
| Seeed XIAO ESP32S3 | `LED PIN 21 INV` | from the maker's docs |

**Then check it**: `LED ON` must light it and `LED OFF` must turn it off. Each command also blinks a plain LED briefly.
An RGB one is blue while it waits for a host and green once connected.

| You see | It means | Do |
|---|---|---|
| lit after `LED OFF`, dark after `LED ON` | wired the other way round | add `INV`: `LED PIN 8 INV` |
| nothing either way | another pin, or an RGB LED | look the board up (silkscreen, schematic, "LED_BUILTIN"), try `RGB` in front of the number |
| `LED 32 0 0` shows green | an RGB LED with another colour order | harmless: red and green are swapped |
| `ERR range` | that pin is the flash's, the console's or the USB port's, or the chip doesn't have it | another pin |

Try pins only on a board with nothing wired to it: the command drives the pin. On a pin with a boot function (GPIO0, 2,
5, 12 and 15 on the classic ESP32, 2, 8 and 9 on the C3, 0, 3, 45 and 46 on the S3), use only an LED the board already
has.

`LED?` shows the setting, `LED PIN NONE` turns the LED off for good, and `LED PIN DEFAULT` goes back to what the bundle
was built with. `FACTORYRESET` clears it, with the name and the pairings. The Bluepad32 observer firmware doesn't read
it.

## Another profile, library or name

The **Desktop firmware** workflow builds the same kind of bundle for any profile and any branch of the library, with no
tools installed: on GitHub, Actions → *Desktop firmware* → *Run workflow*, or

```bash
gh workflow run desktop-firmware.yml -f boards=esp32dev -f profiles=sinput -f lib_ref=<branch>
gh run list --workflow desktop-firmware.yml --limit 1             # its run ID, once it has started
gh run download <run ID> -n desktop-firmware -D bundles/mine
```

Starting it takes write access to the repository (a fork has its own), and downloading its result a GitHub login. The
result expires with the repository's artifacts.

To build on your own machine instead: `builder/build.sh --desktop --boards esp32c3 --profiles default`
([hardware.md](hardware.md#building-bundles-for-a-desk-board) has the setup).
