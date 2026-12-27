# Setting up a Windows PC as a desktop host

Part of the [desktop tester](../../desktop/README.md) docs. Commands run from `desktop/` unless a step says otherwise.

> **Partly tried on a real PC.** On 2026-12-27, on Windows 11 Pro (build 26200), with an ESP32-C3 on its USB-C
> port: flashing, the serial-only, `hid` and `gatt` lanes, the BLE scan and pairing by hand all worked, over SSH.
> [What works](#what-works-on-windows-so-far) says which steps were tried; the rest is still the plan, so expect
> gaps and tell us what you find.

## TL;DR

**Before you plug a board in**: the PC can't build firmware (no PlatformIO here), so the board has to be able to
talk to it on the cable you use:

- **An esp32dev** talks through its USB-serial bridge: any bundle works, a release's included. Nothing to do first.
- **A C3 or S3 on its USB-C port** needs a USB-console build, and no release has one. Flash one before you connect
  it to the PC, from a machine that builds ([hardware.md](hardware.md#a-c3-or-s3-on-its-usb-c-port)); copy that
  bundle into `bundles\` too, for re-flashing. A release build flashes fine over USB-C, but then goes silent on it.
- **A C3 or S3 with a release build** talks on its UART pins instead (UART0; on the C3, GPIO21 TX / GPIO20 RX):
  wire a 3.3 V USB-serial adapter to them and GND. Flash over USB-C (`flash.py --port <USB-C COM>
  --console-port <adapter COM>`), then give the suite the adapter's port (`pytest --port=<adapter COM>`), the rig's
  layout.

In PowerShell, from nothing to the serial-only tests, then a paired run:

```powershell
winget install Python.Python.3.13 --scope machine   # machine-wide, so the test user has it too
winget install Git.Git
git clone https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL.git
cd ESP32-BLE-Gamepad-HIL\desktop
py -3.13 -m venv .venv
.venv\Scripts\pip install -r requirements.txt
Get-PnpDevice -Class Ports -PresentOnly            # the board's COM port: look again after moving it to
                                                   # another USB port, the number changes (COM5 -> COM6)

# a bundle for the board: the latest release's (checked against SHA256SUMS, into ..\bundles\<tag>\),
# or one you build (hardware.md); then the serial-only tests, which need no pairing
.venv\Scripts\python ..\tester\fetch_release.py --board esp32dev
.venv\Scripts\python ..\tester\flash.py <bundle> --port COM5
# a release bundle advertises as "HILpad esp32dev", like the rig's boards: rename yours on the console, then
# check with NAME? (miniterm: python -m serial.tools.miniterm COM5 115200, then type NAME HILwin esp32dev)
.venv\Scripts\pytest -m serial_only --no-flash --port=COM5 --profile=<the bundle's profile>

# pair once by hand: Settings > Bluetooth & devices > Add device > Bluetooth > the name pair-assist prints
.venv\Scripts\python pair-assist.py --port COM5
.venv\Scripts\pytest --no-flash --port=COM5 --profile=<the bundle's profile>
```

Python 3.13, not 3.14: pygame-ce has no 3.14 wheel yet. Where Smart App Control blocks pygame-ce, the `-m sdl`
files skip with "pygame won't load" and the rest runs; `-m sdl` itself needs the changes in
[`-m sdl` on Windows](#-m-sdl-on-windows). Next: [running.md](running.md) for the markers and lanes.

## What works on Windows so far

The suite reads the board through pyserial, hidapi, SDL (pygame-ce) and bleak (WinRT), all of which support
Windows. What the tester does for itself is in `desktop/hostos/` ([hostos.md](hostos.md)), and on Windows that is
only part done:

| | State on Windows |
|---|---|
| Serial-only tests | ✅ tried: 16 passed (C3, `default`, over SSH) |
| Flashing (`tester/flash.py`) | ✅ tried: over the C3's USB-C, two profiles in a row; the board kept its COM port |
| A release's bundles (`tester/fetch_release.py`) | ✅ tried: downloaded, checked against SHA256SUMS, unpacked |
| Pairing | ✅ tried, by hand in Settings; `pair-assist.py --auto` and `--forget` refuse on Windows |
| Battery level | ✅ tried: Settings shows it, and follows the board's battery sweep (`HIL_BATTERY_SWEEP_MS`) |
| `-m hid` | ✅ tried: passed, over SSH |
| `-m gatt` | ✅ tried: passed, over SSH (bleak warns that a WinRT call it makes is deprecated) |
| `-m sdl` | 🟡 not yet: needs a pygame-ce Smart App Control lets load, and a match by VID/PID ([below](#-m-sdl-on-windows)); with both by hand, 10 passed, 2 hat tests failed |
| `-m latency` | expected to work once paired; not yet tried |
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
- **Bluetooth LE**: the built-in adapter, or a USB dongle, switched on in Settings. Off, bleak says "Bluetooth radio
  is not powered on" from any session.
- **Smart App Control** can stay on. A fresh Windows 11 may have it on (Windows Security > App & browser control >
  Smart App Control; `(Get-MpComputerStatus).SmartAppControlState` says `On`). It blocked pygame-ce 2.5.9, not
  2.5.8: see [`-m sdl` on Windows](#-m-sdl-on-windows). Everything else the suite loads passes it.
- **Python for every user**: `winget install ... --scope machine` (TL;DR). A per-user install, the default for an
  admin's winget, lives in that admin's profile, and the test user can't run it.
- **Power**: never sleep while plugged in (Settings > System > Power), and USB selective suspend off (Control Panel >
  Power Options > Change plan settings > Advanced > USB settings). Set Windows Update's active hours, so it doesn't
  restart the PC in the middle of a run.
- **A user for the tests**: a standard (non-admin) account, say `hil`. For unattended runs later, sign it in at boot
  (Sysinternals Autologon), because the idle check lives in the signed-in session (Unity input may too: not yet
  tried).

## Remote access

Two kinds, for two jobs:

- **SSH, for running things.** Windows ships an OpenSSH server as an optional feature. In an admin PowerShell:

  ```powershell
  Add-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0
  # Start the sshd service
  Start-Service sshd
  # OPTIONAL but recommended:
  Set-Service sshd -StartupType Automatic
  # PowerShell 7, as the SSH shell instead of cmd.exe. Pinned to 7.6 with a machine install: see below
  winget install --id Microsoft.PowerShell --source winget --exact --version 7.6.11.0 --scope machine
  winget pin add --id Microsoft.PowerShell --version 7.6.*   # winget upgrade stays on 7.6

  # Make sshd's shell pwsh 7.6, only once it is really at the machine-wide path
  $pwsh = "C:\Program Files\PowerShell\7\pwsh.exe"
  if (Test-Path $pwsh) {
      & $pwsh -NoProfile -Command '$PSVersionTable.PSVersion.ToString()'   # expect 7.6.x
      New-ItemProperty -Path "HKLM:\SOFTWARE\OpenSSH" -Name DefaultShell `
        -Value $pwsh -PropertyType String -Force
  } else {
      Write-Warning "$pwsh is missing: DefaultShell not set. Is pwsh a per-user install? Check: Get-Command pwsh -All"
  }

  # Confirm the Firewall rule is configured. It should be created automatically by setup. Run the following to verify
  if (!(Get-NetFirewallRule -Name "OpenSSH-Server-In-TCP" -ErrorAction SilentlyContinue)) {
      Write-Output "Firewall Rule 'OpenSSH-Server-In-TCP' does not exist, creating it..."
      New-NetFirewallRule -Name 'OpenSSH-Server-In-TCP' -DisplayName 'OpenSSH Server (sshd)' -Enabled True -Direction Inbound -Protocol TCP -Action Allow -LocalPort 22
  } else {
      Write-Output "Firewall rule 'OpenSSH-Server-In-TCP' has been created and exists."
  }
  ```

  Why 7.6: `winget install Microsoft.PowerShell` takes 7.7, which installs per user, under the admin's own profile. sshd
  then has no `C:\Program Files\PowerShell\7\pwsh.exe` to start, and the `hil` user can't run it. 7.6 still ships the
  machine-wide MSI. A later 7.x is fine once it ships one again; check with `winget show Microsoft.PowerShell --version <v>`.

  If `DefaultShell` names a file that isn't there, every SSH login fails, hence the check before setting it. To undo
  it, `Remove-ItemProperty -Path "HKLM:\SOFTWARE\OpenSSH" -Name DefaultShell` puts sshd back on cmd.exe.

  The key goes in `C:\Users\<user>\.ssh\authorized_keys` for a standard user (`<user>`: the test account, `hil` above). For an **admin** account Windows ignores
  that file and reads only `C:\ProgramData\ssh\administrators_authorized_keys`, which must be writable by
  Administrators and SYSTEM only: another reason to test as a standard user. For a fuller walkthrough of the client
  and server setup, see Level1Techs' [Setup SSH client and server on Windows](https://forum.level1techs.com/t/setup-ssh-client-and-server-on-windows/157936).
- **RustDesk, for the screen** (`winget install RustDesk.RustDesk`): the first pairing in Settings, permission
  prompts, a Unity probe's window. It shows the real console session. Remote Desktop (RDP) starts a session of its
  own and locks the console when it disconnects, which can stop a game-style window getting controller input, so
  don't use it while a test runs.

Over SSH, commands run outside the signed-in desktop. Tried on 2026-12-27:

- **Work over SSH**: serial, flashing, hidapi, the BLE scan (bleak), and the `hid` and `gatt` lanes.
- **Don't**: `hostos.idle_seconds` reads the SSH session's own idle time (an hour, while someone was using the
  console). A scheduled task with an Interactive logon runs in the signed-in session and reads the console's: tried
  with a one-off task (`New-ScheduledTaskPrincipal -UserId <user> -LogonType Interactive`). Unattended runs will need
  that.
- **SDL works over SSH too**: SDL lists the board and reads its input from an SSH session, the same as from the
  signed-in one ([`-m sdl` on Windows](#-m-sdl-on-windows)).
- **Not yet tried**: Unity input over SSH.

## `-m sdl` on Windows

Tried on 2026-12-27 on Windows 11 25H2 (build 26200.10251), Smart App Control on, the C3 paired, `default` profile.
Three things stand between the PC and a passing `-m sdl`. The first is a requirements change, the second a code
change, and the third a finding to look into.

### 1. A pygame-ce that Smart App Control lets load

Smart App Control (SAC) blocks a native module that has no reputation in Microsoft's cloud (the Intelligent Security
Graph), signed or not: hidapi's and winrt's `.pyd` files aren't signed either, and they load. With the pygame-ce that
`requirements.txt` picks today (`>=2.5.8`, so 2.5.9), SAC refuses two of its modules, `color` and `constants`, and
`import pygame` fails with "DLL load failed while importing color: An Application Control policy has blocked this
file". The blocks are logged in Event Viewer > Applications and Services Logs > Microsoft > Windows >
CodeIntegrity > Operational (event 3077).

The same day, each in a fresh venv on that PC:

| Package | Under SAC |
|---|---|
| pygame-ce 2.5.9 | ❌ `color` blocked |
| pygame-ce 2.5.8 | ✅ loads, SDL 2.32.10 |
| pygame-ce 2.5.6 | ✅ loads, SDL 2.32.10 |
| pygame 2.6.1 | ✅ loads, SDL 2.28.4 (but no use on macOS 27: [macos-sdl.md](../macos-sdl.md)) |

**What needs to change**, one of:

- **Pin pygame-ce 2.5.8 on Windows (recommended)**, in `desktop/requirements.txt`:

  ```text
  pygame-ce>=2.5.8 ; sys_platform != "win32"
  pygame-ce==2.5.8 ; sys_platform == "win32"   # 2.5.9 is blocked by Smart App Control (setup-windows.md)
  ```

  2.5.8 is the version the Macs run and the one `requirements.txt` names as verified, so both OSes test with the
  same SDL (2.32.10). Until that lands, in an existing venv: `.venv\Scripts\pip install pygame-ce==2.5.8`.
  Reputation changes over time, both ways: a later pygame-ce may load once it is widely installed. Check a new one
  in a scratch venv with `python -c "import pygame"` before moving the pin.
- **Or turn Smart App Control off** on the PC. Since the April 2026 update for 25H2, it can be switched back on
  without reinstalling Windows; before that, off was for good. If the switch is greyed out, install the updates
  from 28 October 2026 or later, which fix that. Off, any pygame-ce loads, but the PC no longer stops unknown code,
  and a lab PC that tests what users run is better left as they have it.

Self-signing doesn't help: SAC has no allow-list and ignores certificates the PC was told to trust.

### 2. Find the board without its name

With pygame-ce 2.5.8, every `-m sdl` test still skipped: "SDL does not enumerate the DUT". SDL does list the board,
over SSH and in the signed-in session alike, with the right VID and PID in its GUID, but under the name Windows
gives a HID gamepad that has none: `'8 axis 64 button device with hat switch'`, not `LeeNX-HIL HILwin c3`.
`sdlgamepad.find()` takes a joystick only if its name matches the board's advertised name, so it never matches on
Windows.

**What needs to change**: `sdlgamepad.find()` (called from the `sdlpad` fixture in `desktop/conftest.py`) needs
another way to tell boards apart where SDL has no name. With one board paired, the single VID/PID match is safe,
and that is what `find()` already does without a name. With several, it needs a key that the HID device has and SDL
can see, such as its HID path, through `hostos/windows.py` (the HID lookup by address in
[What works](#what-works-on-windows-so-far) is the same gap). The fallback should apply only when SDL's name for
the device lacks the board's name, so a Mac never takes another board's joystick.

### 3. Hats: one firmware hat moves three SDL hats

With the match forced to VID/PID by hand (a local edit, not committed), `-m sdl` gave 10 passed and 2 failed:
`test_each_hat_all_directions` and `test_hats_are_one_to_one` ("fw hat 1 moved SDL hats {1, 2, 3}"). The `default`
profile has 4 hats, and SDL on Windows reports 4, but setting the first moves the last three, and SDL hat 0 doesn't
move. Buttons, axes and rumble passed. This is a Windows finding to look into, in the same place as the hat
mirroring the Unity lane was planned for (the table above): which SDL joystick driver (RawInput, WGI or DirectInput)
SDL picks for the board, and what that driver does with several hat switches.
