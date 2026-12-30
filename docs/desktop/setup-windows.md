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
- **A C3 or S3 on its USB-C port** needs a USB-console build: a release's desktop bundle, from v0.18.0's successor on
  (`fetch_release.py --desktop`, below). Until that release is out, take one from the "Desktop firmware" workflow or
  build it on another machine ([firmware.md](firmware.md)) and copy it into `bundles\`.
- **A C3 or S3 with a rig bundle** (a release's plain firmware) flashes over USB-C and then talks on its UART pins
  (UART0; on the C3, GPIO21 TX / GPIO20 RX): wire a 3.3 V USB-serial adapter to them and GND. Flash over USB-C (`.venv\Scripts\python ..\tester\flash.py
  <bundle> --port <USB-C COM> --console-port <adapter COM>`), then give the suite the adapter's port (`pytest --port=<adapter COM>`), the rig's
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
# (for a C3 or S3, put esp32c3 or esp32s3 in place of esp32dev)
.venv\Scripts\python ..\tester\fetch_release.py --desktop --board esp32dev      # releases after v0.18.0
.venv\Scripts\python ..\tester\flash.py <bundle> --port COM5
# it advertises as "HILdev esp32-2566" (c3-..., s3-...), ending in the last four digits of its own address, so two
# boards of one kind differ (if yours ever end the same, give one its own name, or the tests can't tell them apart).
# A name of your own, and setting its LED: ..\docs\desktop\firmware.md
# (miniterm: .venv\Scripts\python -m serial.tools.miniterm COM5 115200, then type NAME HILwin esp32dev)
.venv\Scripts\pytest -m serial_only --no-flash --port=COM5 --profile=<the bundle's profile>

# pair once by hand: Settings > Bluetooth & devices > Add device > Bluetooth > the name pair-assist prints
.venv\Scripts\python pair-assist.py --port COM5
.venv\Scripts\pytest --no-flash --port=COM5 --profile=<the bundle's profile>
```

Python 3.13, not 3.14: pygame-ce has no 3.14 wheel yet. On Windows `requirements.txt` pins pygame-ce 2.5.8 and
winrt-runtime 3.2.1, which Smart App Control lets load ([pygame-ce](#-m-sdl-on-windows),
[winrt-runtime](#winrt-runtime-and-smart-app-control)); if pygame won't load, the `-m sdl` files skip with the reason
and the rest runs. Next: [running.md](running.md) for the markers and lanes.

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
| `-m sdl` | ✅ tried: passed, and 1 xfail for an SDL2 DirectInput bug (hats 2-4 read "up" until first moved); with pygame-ce 2.5.8 under Smart App Control ([below](#-m-sdl-on-windows)) |
| `-m latency` | ✅ tried: 3 passed, over SSH; button press to hidapi read p50 6.4 ms, p99 14.3 ms ([below](#latency)) |
| Finding the board's HID device by its address | ✅ `hostos.windows.hid_paths`: Windows puts the address in the HID device path (`..._983dae522d9a#...`); pair-assist's HID-device check uses it too (not yet tried) |
| `-m sinput` | ✅ tried: 40 passed, and the 2 xfails the Mac has too, with an esp32dev; a Python probe on libsdl.org's `SDL3.dll`, as Smart App Control blocks ours ([below](#-m-sinput-on-windows)) |
| `-m unity` | needs a Windows build of the Unity probe; this is the lane where hats mirror on Windows |
| Soak sessions | ✅ tried, by hand ([below](#an-ad-hoc-soak)): 10 min, 10 cycles, no input dropped, 2/2 reconnects |
| Unattended runs | `unattended.py --force` / `--soak` run by hand (start a long one detached: below); shipping is a tar stream through ssh (no rsync on Windows: [unattended.md](unattended.md)); no Task Scheduler setup yet |
| HIL Desktop (`hilgui.py`) | macOS only: it manages launchd agents and macOS settings |

## The PC itself

- **Windows 10 or 11.** Home is enough with RustDesk below; hosting Remote Desktop needs Pro.
- **USB-serial driver** for an esp32dev's bridge (CP210x or CH34x). Windows Update often installs it; otherwise the
  vendor's VCP driver. A C3 or S3 on its own USB-C port needs none ([hardware.md](hardware.md)).
- **Bluetooth LE**: the built-in adapter, or a USB dongle, switched on in Settings. Off, bleak says "Bluetooth radio
  is not powered on" from any session.
- **Smart App Control** can stay on. A fresh Windows 11 may have it on (Windows Security > App & browser control >
  Smart App Control; `(Get-MpComputerStatus).SmartAppControlState` says `On`). It blocks pygame-ce 2.5.9 and
  winrt-runtime 4.2.1, so `requirements.txt` pins 2.5.8 ([`-m sdl` on Windows](#-m-sdl-on-windows)) and 3.2.1
  ([below](#winrt-runtime-and-smart-app-control)) on Windows. Everything else the suite loads passes it. It is separate
  from Defender's real-time protection: turning that off doesn't lift the block.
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

  # Confirm the Firewall rule is there and on. Setup creates it, but an existing rule can be disabled
  $rule = Get-NetFirewallRule -Name "OpenSSH-Server-In-TCP" -ErrorAction SilentlyContinue
  if (!$rule) {
      Write-Output "Firewall rule 'OpenSSH-Server-In-TCP' does not exist, creating it..."
      New-NetFirewallRule -Name 'OpenSSH-Server-In-TCP' -DisplayName 'OpenSSH Server (sshd)' -Enabled True -Direction Inbound -Protocol TCP -Action Allow -LocalPort 22
  } elseif ($rule.Enabled -ne 'True' -or $rule.Action -ne 'Allow') {
      Write-Output "Firewall rule 'OpenSSH-Server-In-TCP' is off or blocks: enabling it as allow..."
      Set-NetFirewallRule -Name 'OpenSSH-Server-In-TCP' -Enabled True -Action Allow
  } else {
      Write-Output "Firewall rule 'OpenSSH-Server-In-TCP' exists and allows port $(($rule | Get-NetFirewallPortFilter).LocalPort)."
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

## Latency

`pytest -m latency --latency-json` on 2026-12-27, over SSH: the C3 (`default` profile, USB-C console), Windows 11
25H2 with an Intel Wireless Bluetooth adapter, n=100.

```text
link: interval 7.50 ms  MTU 256  report 28 B      ping RTT (serial): p50 0.33 ms
ble  p50  6.0  p90  7.1  p99 13.9  max 21.8 (ms)   dropped 0
e2e  p50  6.4  p90  7.3  p99 14.3  max 21.9 (ms)
```

Windows granted a 7.5 ms connection interval, the shortest BLE allows, so a press reaches the host within about one
interval, and the tail stays under 22 ms. For comparison: the Mac's first run (esp32dev, 30 ms interval) had p50 23
ms, p99 173 ms ([findings-macos.md](findings-macos.md)), and the Mac's C3 soaks see 15 or 30 ms intervals, button
p50 16-22 ms. One run, one board: soaks on the PC show the spread. A soak started by hand works ([An ad-hoc soak](#an-ad-hoc-soak), below); unattended soaks (`unattended.py`, a scheduled task) don't run on Windows yet.

## An ad-hoc soak

`unattended.py` doesn't run on Windows yet, so a soak session is started the way it starts one, by hand. From
`desktop\`, with the board linked:

```powershell
$out = "results\unattended\$env:COMPUTERNAME-<board>-adhoc-$(Get-Date -Format yyyyMMddTHHmmss)"
New-Item -ItemType Directory -Force $out | Out-Null
$env:HIL_SOAK_DIR = $out; $env:HIL_SOAK_RUNS = "1"; $env:HIL_SOAK_RUN_S = "600"   # one 10-minute run
$env:HIL_SOAK_USER_IDLE_S = "0"   # don't stop for someone at the PC (over SSH it reads the SSH session anyway)
.venv\Scripts\python -m pytest soak/test_desktop_soak.py --no-flash --port=COM6 --profile=default -p no:cacheprovider -q -rs -s
```

`summary.md` in that directory has the session. The first one, on 2026-12-27 over SSH (the C3, `default`):

| input | p50 (ms) | p99 worst (ms) | dropped |
|---|---|---|---|
| button | 6.4 | 22.6 | 0 |
| axis | 6.7 | 27.7 | 0 |
| hat | 6.8 | 37.2 | 0 |

10 cycles in 10 minutes, at 7.5 ms / latency 0 / timeout 6000 ms in every cycle; kept-bond reconnects 2/2, median
0.8 s, worst 1.0 s (the board drops the link, Windows brings the bonded link back by itself); battery read-back over
GATT 10/10; free heap flat. Its `session.json` has no start time or commit, which `unattended.py` writes.

Since then `unattended.py` itself starts them on the PC: `--force` for a suite run, `--soak` for a soak session (30
min by default), with `HIL_PORT=COM6` and, over SSH, `HIL_SOAK_USER_IDLE_S=0`. Over SSH, start a long one detached:
Windows' OpenSSH ends every process the session started when it closes, `Start-Process` children included. A process
WMI starts isn't the session's:

```powershell
Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
  CommandLine = "C:\Program Files\PowerShell\7\pwsh.exe -NoProfile -File C:\Users\<you>\soak.ps1" }
```

where `soak.ps1` sets those variables, `cd`s to `desktop\` and runs `.venv\Scripts\python unattended.py --soak *>
soak-run.log`. Results ship with `HIL_RESULTS_COPY_TO` as on a Mac, by tar over ssh ([unattended.md](unattended.md)).

## winrt-runtime and Smart App Control

bleak reaches Bluetooth through the `winrt-*` packages. On 2026-12-29 (build 26200.10253) Smart App Control blocked
`_winrt` from winrt-runtime 4.2.1, the same file that had loaded two days before: every `-m gatt` test failed with
"DLL load failed while importing _winrt: An Application Control policy has blocked this file". What each version did
that day, with every module bleak needs loaded from a fresh install:

| winrt-runtime (with its `winrt-Windows.*` packages) | Under SAC |
|---|---|
| 4.2.1 | ❌ `_winrt` blocked |
| 4.2.0, 4.1.0, 4.0.3 | ✅ loads |
| 3.2.1 | ✅ loads; full suite 41 passed, 1 xfailed |
| 3.1.0 | ❌ `_winrt_windows_devices_bluetooth` blocked |

**The fix**: `desktop/requirements.txt` pins `winrt-runtime==3.2.1` on Windows, the one out longest of those that load
(June 2025). In a venv made before the pin, `.venv\Scripts\pip install -r requirements.txt` moves it, with its
`winrt-Windows.*` packages. If a pinned version is ever blocked too, try others in a scratch venv,
with that venv's own Python. This loads bleak's Windows side, with every `winrt` module it uses (`import bleak` alone
doesn't):

```powershell
scratch\Scripts\python -c "import bleak.backends.winrt.client, bleak.backends.winrt.scanner"
```

## `-m sinput` on Windows

The probe the other hosts use, [sdl3-sinput-probe](https://github.com/LeeNX/sdl3-sinput-probe), has a Windows build, but
Smart App Control blocks it (2026-12-30): `sdl3probe.exe` and the `SDL3.dll` built with it, both v3.4.22 and v3.4.18, each
with a pop-up on the PC's screen. libsdl.org's own `SDL3.dll` 3.4.22 loads. So on Windows the tests run
`desktop/sdl3pyprobe.py`, the same probe in Python, on that DLL. On a Mac, with the same SDL and board, it printed the same
facts as the original, and `-m sinput` passed with it (40 passed, 2 xfailed).

On the PC the first run gave the same: 40 passed, 2 xfailed (2026-12-30, Windows 11 with Smart App Control on, an
esp32dev). SDL's own SInput driver opened the board in 0.7 s; buttons, sticks, triggers, motion, touchpad and battery
came in, and rumble, light and player number reached the board. Windows gives SDL the board's model (`HIL-MODEL`) for its
name, so the tests know the board by the Bluetooth address in its HID path.

Put the DLL in `~\sdl3\current`, where the tests look:

```powershell
$zip = "$env:TEMP\SDL3-3.4.22-win32-x64.zip"
Invoke-WebRequest https://github.com/libsdl-org/SDL/releases/download/release-3.4.22/SDL3-3.4.22-win32-x64.zip -OutFile $zip
(Get-FileHash $zip).Hash     # compare with the sha256 the release page shows for the file
Expand-Archive $zip "$HOME\sdl3\current"
.venv\Scripts\pytest -m sinput --no-flash --port=COM6 --profile=sinput
```

After flashing `sinput` over another profile, remove the board in Settings and pair it again: Windows keeps the old
HID descriptor. With Smart App Control off, `--sdl3-probe=<sdl3probe.exe>` runs the original instead.

## `-m sdl` on Windows

Tried on 2026-12-27 on Windows 11 25H2 (build 26200.10251), Smart App Control on, the C3 paired, `default` profile.
Three things stood between the PC and `-m sdl`, and a fourth showed up in a full run. The first three are fixed, so
the full suite gives 41 passed, 1 xfailed (the hats, item 3: an SDL2 bug), the rest skipped (other profiles, no
Unity probe).

### 1. A pygame-ce that Smart App Control lets load (fixed: pinned)

Smart App Control (SAC) blocks a native module that has no reputation in Microsoft's cloud (the Intelligent Security
Graph), signed or not: hidapi's and winrt's `.pyd` files aren't signed either, and they load. pygame-ce 2.5.9 has
two modules SAC refuses, `color` and `constants`, and `import pygame` fails with "DLL load failed while importing
color: An Application Control policy has blocked this file". The blocks are logged in Event Viewer > Applications
and Services Logs > Microsoft > Windows > CodeIntegrity > Operational (event 3077).

The same day, each in a fresh venv on that PC:

| Package | Under SAC |
|---|---|
| pygame-ce 2.5.9 | ❌ `color` blocked |
| pygame-ce 2.5.8 | ✅ loads, SDL 2.32.10 |
| pygame-ce 2.5.6 | ✅ loads, SDL 2.32.10 |
| pygame 2.6.1 | ✅ loads, SDL 2.28.4 (but no use on macOS 27: [macos-sdl.md](../macos-sdl.md)) |

**The fix**: `desktop/requirements.txt` pins `pygame-ce==2.5.8` on Windows (`>=2.5.8` elsewhere). It is the
version the Macs run, so both OSes test with the same SDL (2.32.10). In a venv made before the pin:
`.venv\Scripts\pip install -r requirements.txt` moves it to 2.5.8. Reputation changes over time, both ways: a
later pygame-ce may load once it is widely installed. Check a new one in a scratch venv (`python -c "import
pygame"`) before moving the pin.

**Or turn Smart App Control off** on the PC. Since the April 2026 update for 25H2, it can be switched back on
without reinstalling Windows; before that, off was for good. If the switch is greyed out, install the updates from
28 October 2026 or later, which fix that. Off, any pygame-ce loads, but the PC no longer stops unknown code, and a
lab PC that tests what users run is better left as they have it. Self-signing doesn't help: SAC has no allow-list
and ignores certificates the PC was told to trust.

### 2. Find the board without its name (fixed: VID/PID fallback)

With pygame-ce 2.5.8, every `-m sdl` test skipped: "SDL does not enumerate the DUT". SDL did list the board, over
SSH and in the signed-in session alike, with the right VID and PID in its GUID, but under the name Windows gives a
HID gamepad from its layout: `'8 axis 64 button device with hat switch'`, not `LeeNX-HIL HILwin c3`.
`sdlgamepad.find()` took a joystick only if its name matched the board's advertised name.

**The fix**: where SDL's name for the device lacks the firmware's manufacturer (`LeeNX-HIL`), so SDL never read the
HID strings, `find()` takes a lone VID/PID match. Where SDL has the strings (macOS), a name that doesn't match is
another board, as before. **Two boards paired to one PC** are still refused, as SDL can't tell them apart there:
that needs a key the HID device has and SDL can see, such as its HID path, through `hostos/windows.py` (the HID
lookup by address in [What works](#what-works-on-windows-so-far) is the same gap).

### 3. Hats 2-4 read "up" until first moved: an SDL2 bug (pinned in the suite)

`test_each_hat_all_directions` and `test_hats_are_one_to_one` failed: "fw hat 1 moved SDL hats {1, 2, 3}". A probe
that sets one firmware hat at a time and reads SDL and the raw HID report side by side showed:

- **The firmware and the descriptor are right.** In the HID report, the four hats are the last four nibbles, in
  reverse order as on macOS (firmware hat h is SDL hat `4 - h`), centre `0`, N `1`, E `3`. Windows' own HID parser
  (`HidP_GetValueCaps`) reads all four the same: logical 1..8, physical 0..315, Null State set, each in its own
  collection.
- **SDL maps every hat one to one** and gets every direction right. What is wrong is the rest state: right after
  SDL opens the joystick, SDL hat 0 is centred, and SDL hats 1-3 read N `(0, 1)` while the report says centre. A hat
  reads centred once its firmware hat has been moved and released. So "moved {1, 2, 3}" is the moved hat plus two
  that were never centred.
- **SDL's DirectInput driver does it.** SDL picks DirectInput for the board, whatever the RawInput, WGI or HIDAPI
  hints say (the GUID ends in `00`, not a driver's letter). Turned off (`SDL_DIRECTINPUT_ENABLED=0`), WGI takes the
  board, and reads all hats centred, but gets no input at all, buttons included, for a process with no window in
  front.
- **The cause** is SDL2's polled read of the POVs: `state.rgdwPOV[in->ofs - DIJOFS_POV(0)]`. `ofs` is a byte offset,
  so hat n reads `rgdwPOV[4 * n]`: right for hat 0, and past the four POV slots into the button bytes for hats 1-3.
  With no buttons down those are 0, which DirectInput means as 0° (north). Changes after that come as buffered
  events with the right values, hence "right once moved". SDL fixed it in June 2026
  ([7341f04](https://github.com/libsdl-org/SDL/commit/7341f04a12aa55ee1f412b0074284a41715b63bd), "Fix DirectInput
  POV handling for devices with extra hats"), in SDL 3.4.12 and later. SDL2's `release-2.32.x` still has the old
  line, so every pygame-ce (SDL 2.32) has it.

**What it means**: a game built on SDL2 sees hats 2-4 of a multi-hat gamepad held up until first moved, on Windows
with DirectInput; one on SDL 3.4.12 or later doesn't. It isn't this library's bug, and a one-hat profile
(`specials`) isn't affected.

**In the suite**: `sdlgamepad.find()` keeps the hats as SDL read them when it opened the joystick (the `sdlpad`
fixture centres the board's hats first), and `test_hats_centred_at_open` checks they were all centred. Where
`sdlgamepad.dinput_pov_bug()` says this bug applies (Windows, SDL before 3.4.12, the DirectInput driver), that test
is a strict `xfail` naming it, as the rig pins its reversed hats: it starts failing, usefully, once an SDL with the
fix is in use. There, the direction tests first move each hat once and back, so they check the mapping, which is
right. On the PC: 41 passed, 1 xfailed.

**Still to do upstream**: ask SDL for a backport of 7341f04 to `release-2.32.x`. The SInput lane's SDL3 probe
(3.4.22) already has the fix.

### 4. GATT after SDL (fixed: bleak on its own thread)

In a full run, every `test_gatt` test after the `-m sdl` files failed: "Thread is configured for Windows GUI but
callbacks are not working". On its own, `-m gatt` passed. Starting SDL makes the main thread's COM apartment
single-threaded (STA), and bleak's WinRT callbacks never arrive on such a thread unless it runs a message loop.

**The fix**: every bleak call in `desktop/` goes through `hostos.run_ble()`, which on Windows runs it on a thread
of its own (a new thread has no apartment, and bleak makes it a multithreaded one); elsewhere it is `asyncio.run`.
