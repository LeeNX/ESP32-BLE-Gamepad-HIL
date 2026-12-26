# Setting up a Windows PC as a desktop host

Part of the [desktop tester](../../desktop/README.md) docs. Commands run from `desktop/` unless a step says otherwise.

> **Not yet run on a Windows host.** This page is the plan: CI imports and collects the suite on Windows, but no
> board has been tested from a PC. Steps that have been tried on a real PC will say so; until then, expect gaps
> and tell us what you find.

## TL;DR

In PowerShell, from nothing to the serial-only tests, then a paired run:

```powershell
winget install Python.Python.3.13
winget install Git.Git
git clone https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL.git
cd ESP32-BLE-Gamepad-HIL\desktop
py -3.13 -m venv .venv
.venv\Scripts\pip install -r requirements.txt
Get-PnpDevice -Class Ports -PresentOnly            # the board's COM port

# a bundle for the board: a release's firmware tarball, or one you build (hardware.md);
# then the serial-only tests, which need no pairing
.venv\Scripts\python ..\tester\flash.py <bundle> --port COM5
.venv\Scripts\pytest -m serial_only --no-flash --port=COM5 --profile=<the bundle's profile>

# pair once by hand: Settings > Bluetooth & devices > Add device > Bluetooth > the name pair-assist prints
.venv\Scripts\python pair-assist.py --port COM5
.venv\Scripts\pytest --no-flash --port=COM5 --profile=<the bundle's profile>
```

Python 3.13, not 3.14: pygame-ce has no 3.14 wheel yet. Next: [running.md](running.md) for the markers and lanes.

## What works on Windows so far

The suite reads the board through pyserial, hidapi, SDL (pygame-ce) and bleak (WinRT), all of which support
Windows. What the tester does for itself is in `desktop/hostos/` ([hostos.md](hostos.md)), and on Windows that is
only part done:

| | State on Windows |
|---|---|
| Serial-only tests, flashing | expected to work: plain pyserial and esptool |
| `-m sdl` / `hid` / `latency` / `gatt` | expected to work once paired; not yet tried |
| Pairing | by hand in Settings only: `pair-assist.py --auto` and `--forget` refuse on Windows |
| Finding the board's HID device by its address | not done: the soak skips, and pair-assist doesn't check for the HID device |
| `-m sinput` | needs an sdl3-sinput-probe build for Windows (`--sdl3-probe=`) |
| `-m unity` | needs a Windows build of the Unity probe; this is the lane where hats mirror on Windows |
| Soak sessions | not yet (needs the HID lookup above) |
| Unattended runs | not yet: no Task Scheduler setup, and results shipping uses rsync, which Windows doesn't have |
| HIL Desktop (`hilgui.py`) | macOS only: it manages launchd agents and macOS settings |

## The PC itself

- **Windows 10 or 11.** Home is enough with RustDesk below; hosting Remote Desktop needs Pro.
- **USB-serial driver** for an esp32dev's bridge (CP210x or CH34x). Windows Update often installs it; otherwise the
  vendor's VCP driver. A C3 or S3 on its own USB-C port needs none ([hardware.md](hardware.md)).
- **Bluetooth LE**: the built-in adapter, or a USB dongle.
- **Power**: never sleep while plugged in (Settings > System > Power), and USB selective suspend off (Control Panel >
  Power Options > Change plan settings > Advanced > USB settings). Set Windows Update's active hours, so it doesn't
  restart the PC in the middle of a run.
- **A user for the tests**: a standard (non-admin) account, say `hil`. For unattended runs later, sign it in at boot
  (Sysinternals Autologon), because Bluetooth HID input and the idle check live in the signed-in session.

## Remote access

Two kinds, for two jobs:

- **SSH, for running things.** Windows ships an OpenSSH server as an optional feature. In an admin PowerShell:

  ```powershell
  Add-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0
  Start-Service sshd
  Set-Service sshd -StartupType Automatic
  winget install Microsoft.PowerShell              # PowerShell 7, as the SSH shell instead of cmd.exe
  New-ItemProperty -Path "HKLM:\SOFTWARE\OpenSSH" -Name DefaultShell `
    -Value "C:\Program Files\PowerShell\7\pwsh.exe" -PropertyType String -Force
  ```

  The key goes in `C:\Users\<user>\.ssh\authorized_keys` for a standard user (`<user>`: the test account, `hil` above). For an **admin** account Windows ignores
  that file and reads only `C:\ProgramData\ssh\administrators_authorized_keys`, which must be writable by
  Administrators and SYSTEM only: another reason to test as a standard user.
- **RustDesk, for the screen** (`winget install RustDesk.RustDesk`): the first pairing in Settings, permission
  prompts, a Unity probe's window. It shows the real console session. Remote Desktop (RDP) starts a session of its
  own and locks the console when it disconnects, which can stop a game-style window getting controller input, so
  don't use it while a test runs.

Over SSH, commands run outside the signed-in desktop. Serial, hidapi and bleak should work there; SDL and Unity
input may only reach the signed-in session, and `hostos.idle_seconds` reads the SSH session's own input, not the
console's. Which of these hold is the first thing to find out on a real PC.
