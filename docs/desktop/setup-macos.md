# Setting up a Mac as a desktop host

Part of the [desktop tester](../../desktop/README.md) docs. Commands run from `desktop/` unless a step says otherwise.

## TL;DR

From nothing to a passing run, on the command line (or double-click `HIL Desktop.command` for the same in a browser
page, [below](#hil-desktop-the-same-point-and-click)):

```bash
brew install python@3.13 blueutil      # blueutil: reconnects and Bluetooth power
xcode-select --install                 # only for pair-assist.py --forget (Swift)
git clone https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL.git && cd ESP32-BLE-Gamepad-HIL/desktop
python3.13 -m venv .venv && .venv/bin/pip install -r requirements.txt
ls /dev/cu.usb*                        # the board's port

# a bundle for the board: the release's desktop build (firmware.md), or one you build (hardware.md);
# then the serial-only tests, which need no pairing
.venv/bin/python ../tester/fetch_release.py --desktop --board esp32dev
.venv/bin/python ../tester/flash.py <bundle> --port /dev/cu.usbserial-110
.venv/bin/pytest -m serial_only --no-flash --port=/dev/cu.usbserial-110 --profile=<the bundle's profile>

# pair once (pairing.md), with no clicks, then the whole suite
.venv/bin/python pair-assist.py --port=/dev/cu.usbserial-110 --auto
.venv/bin/pytest --no-flash --port=/dev/cu.usbserial-110 --profile=<the bundle's profile>
```

`--auto` needs Accessibility and Bluetooth access, and `-m hid` Input Monitoring (the checklist below); without
them those steps say so and skip. Next: [running.md](running.md) for the markers and lanes,
[unattended.md](unattended.md) to have the Mac run them by itself.

## Python and the venv

**Python 3.10–3.13** (tested on 3.13) and a USB-serial driver for
your board's bridge (CP210x / CH34x — usually built into macOS; vendor VCP on
Windows).

```bash
cd desktop
python3.13 -m venv .venv        # a 3.10-3.13 interpreter; `uv venv` needs --seed for pip
.venv/bin/pip install -r requirements.txt        # Windows: .venv\Scripts\pip
```

## Host checklist

Each is a one-time step on the Mac, by a person, unless marked otherwise. The suite by hand needs the Bluetooth and
Input Monitoring rows; pairing with no clicks adds Accessibility; unattended runs need them all.

| What | Where | Why |
|---|---|---|
| A user logged in, and able to log in again after a reboot | FileVault is on, so a reboot waits at the login window for a person | Bluetooth HID, TCC grants and dialogs all live in a logged-in session |
| System sleep off | `pmset -g` shows `sleep 0` (already so on this Mac) | a sleeping Mac drops the link; a run also holds `caffeinate -i` |
| Board paired once | bleak connect, then the "Connection Request" dialog's Connect: by hand, or `pair-assist.py --auto` | blueutil can't make a first BLE pairing |
| **Accessibility** for the process that presses Connect | System Settings > Privacy & Security > Accessibility: add VS Code / Terminal for hand runs, and the launchd agent's program (e.g. `/usr/bin/osascript` or the venv Python) for unattended runs | UI scripting (System Events) can't press another app's buttons without it |
| **Bluetooth** for the Python that runs bleak | the prompt on first use, or Privacy & Security > Bluetooth | CoreBluetooth connects and GATT reads (`-m gatt`, the pairing trigger) |
| **Input Monitoring** for that Python | Privacy & Security > Input Monitoring > + `desktop/.venv/bin/python3` | raw HID reports (`-m hid`) |
| `brew install blueutil` | Homebrew | reconnect a paired board, power-cycle Bluetooth |
| A launchd agent (LaunchAgent, not LaunchDaemon) to start runs | `unattended/install-agent.sh` ([unattended.md](unattended.md)) | a LaunchAgent runs in the logged-in session, so the grants above apply to it; ssh sessions don't get them |
| Only run when idle | `ioreg -c IOHIDSystem` `HIDIdleTime`, checked by the run itself | don't press buttons on someone's desktop |

Grants are per program path: a new venv, or a different Python, needs them again.

## HIL Desktop: the same, point and click

For anyone who'd rather not use Terminal: double-click **`HIL Desktop.command`** in this folder (Finder). The first
time, it makes the `.venv` and installs `requirements.txt`, then opens a page in the browser. Keep its Terminal
window open while you use the page; closing it quits. By hand: `.venv/bin/python hilgui.py`.

The page shows:

- **Boards**: every board plugged in over USB. **Check** asks one what it runs and whether it's paired to this
  Mac; **Blink LED** flashes its activity LED, so you know which board is which (a build with
  `HIL_LED_PIN_<BOARD>`, see [docs/rig-hardware.md](../rig-hardware.md); `2` on most esp32dev boards).
  **Run tests** is one full run. **Pair** and **Forget & re-pair** are `pair-assist.py --auto` and
  `--forget --auto`. **Flash firmware** flashes a bundle from `../bundles/`. Boards are checked by themselves
  when they show up, and only bundles for the board's own type are offered: the page and the flash job both
  refuse another board's bundle (a board that doesn't answer gets every bundle, and esptool's chip check). It
  hides UART-console C3/S3 bundles from a board on its USB port (see [hardware.md](hardware.md#a-c3-or-s3-on-its-usb-c-port)). On a
  multi-slot board you pick the slot it goes into (`flash.py --slot`), or leave it to a free or the least
  recently used one; the pairing is kept either way.
  **Boot slot** lists the board's OTA slots (multi-slot layout, [docs/multislot-ota.md](../multislot-ota.md))
  by the bundle each holds, and restarts it into another one (`BOOT <n>`, pairing kept), so a run can test an
  older or newer firmware without flashing. **Automatic runs** installs, updates,
  starts or removes the board's launchd agent (`unattended/install-agent.sh`).
- **Soak**: rounds of runs, one per ticked board per round, with a pause between rounds. Stop ends it after the
  current run writes its results.
- **Recent runs**: `results/unattended/runs.jsonl`, newest first. Click one for its `pytest.log`.
- **Setup**: the parts of the host checklist above that a program can check, and where results are sent
  (`HIL_RESULTS_COPY_TO`, used by runs started here and by agents installed from here).

It wraps the same scripts these docs describe and adds no test logic. A run started from the page is an
`unattended.py --force` run, so its results land where every other run's do. One job runs at a time; while it
talks to a board it holds `unattended.py`'s lock, so an agent that starts meanwhile skips instead of opening the
same port, and tries again at its next interval. The
page is served on 127.0.0.1 only, and its address carries a key made at each start: another web page can't start
anything.
