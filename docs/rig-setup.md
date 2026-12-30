# Setting up the hosts

Part of the [ESP32-BLE-Gamepad HIL rig](../README.md) docs.

What each machine needs, and the script that sets it up. Every script is plain
bash in `tester/` or `builder/`, idempotent (safe to re-run), and says at the
top what it does. Root scripts are run once by a host admin; the test user
never needs root. (The maintainer's own hosts are set up by a private Ansible
role that does the same things; nothing here needs it.)

| Host | What it does | Needs | Set up with |
|---|---|---|---|
| **Builder** | compiles `hil_runner` against the library into flashable bundles | Python 3 + PlatformIO, the library checkout | [Builder](#builder) |
| **Tester (rig)** | flashes the boards and runs the suite as a BLE host | Linux, BlueZ, a BLE adapter, the boards on a powered hub | [Tester](#tester-the-rig-the-boards--a-ble-adapter) |
| **Second BLE host** (optional) | tests the rig's boards with its own controller, kernel and BlueZ, over the network | Linux, BlueZ, a BLE adapter; no boards | [Second BLE host](#second-ble-host) |
| **Raspberry Pi** (any of the above on a microSD card) | keeps the host's own writes off the card | systemd, rsync | [Raspberry Pi hosts](#raspberry-pi-hosts-keep-the-writes-off-the-microsd-card) |

The scripts:

| Script | Runs as | When | Does |
|---|---|---|---|
| `tester/bootstrap-host.sh` | root | every tester / BLE host | packages, Bluetooth service, groups, sudo rule for `systemctl restart bluetooth`, readable kernel log, hidraw udev rule, `HIL_BT_ADAPTER`, switching off extra controllers, Tailscale |
| `tester/bootstrap.sh` | test user | every tester / BLE host | the `~/.venvs/hil` venv, the `hil_config.local.toml` stub, a health check |
| `tester/bootstrap-sinput.sh` | root | for the `sinput` profile's kernel-driver lane | hidraw rule for the SInput VID:PID, stages the `hid-sinput` `.deb`s, a sudo-able `hil-sinput-driver` wrapper |
| `tester/bootstrap-sdl3.sh` | test user | for `tester/sdl3_compare.py` | the pinned headless SDL3 probe |
| `tester/bootstrap-watchdog.sh` | root | a Pi 3B+ tester (its USB controller wedges) | reboots the host when the USB controller wedges; hardware watchdog |
| `tester/bootstrap-pi-storage.sh` | root | any Pi | BlueZ state in RAM, UPower history on tmpfs, zram-only swap |
| `tester/bootstrap-soak-timer.sh` | root | a tester that should soak boards while idle | `hil-idle-soak.timer`: every 5 min `tester/soak-scheduler.sh` starts an idle soak when the rig is idle; settings in `/etc/default/hil-idle-soak` |
| `tester/bootstrap-remote-ssh.sh` | test user | rig + second BLE host | the ssh keys and restricted `authorized_keys` lines between them |

## Builder

```bash
git clone https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL ~/src/ESP32-BLE-Gamepad-HIL
git clone https://github.com/LeeNX/ESP32-BLE-Gamepad     ~/src/ESP32-BLE-Gamepad
python3 -m venv ~/.venvs/pio && ~/.venvs/pio/bin/pip install platformio
```

`hil_config.local.toml` on the builder only needs `[rig] lib_dir` / `pio` if
they differ from the template, plus `[tester] ssh_host` / `ssh_user` for
`--push`. One Linux box can be builder and tester (`./run.sh`).

## Tester (the rig: the boards + a BLE adapter)

Bootstrap is split so the CI / test user never needs root:

```bash
git clone https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL ~/ESP32-BLE-Gamepad-HIL

# once, by a host admin -- the only step that touches root:
sudo ~/ESP32-BLE-Gamepad-HIL/tester/bootstrap-host.sh --user <ci-user>

# then as that user, NO sudo -- re-run freely after a requirements.txt change:
tester/bootstrap.sh
```

- `tester/bootstrap-host.sh` (root): apt deps (`bluez` + `rfkill` + `upower` +
  build tools), system locale, the `bluetooth` service + rfkill unblock, a sudo
  rule for `systemctl restart bluetooth` only (the harness's adapter recovery),
  adds `--user` to `dialout` / `input` / `plugdev` / `bluetooth` /
  `systemd-journal`, makes the kernel log readable (`kernel.dmesg_restrict=0`;
  Ubuntu restricts it and preflight stops), installs the udev rule for the
  DUT's `/dev/hidraw*` node, and Tailscale for CI (`--no-tailscale` skips it).
  `--bt-adapter` and `--disable-usb-bt` set up the Bluetooth adapter (below).
- `tester/bootstrap.sh` (unprivileged): the `~/.venvs/hil` venv from
  `tester/requirements.txt`, the `hil_config.local.toml` stub, a health check.
  It **preflights** the privileged bits and points at `bootstrap-host.sh` if
  they're missing. `--with-host` runs the root half via `sudo` first (handy on
  a dev box); `--skip-preflight` bypasses the check.

Still manual:

- **Host choice**: a Raspberry Pi 3B+ handles one ESP32, maybe two. Its USB,
  Ethernet and any USB storage share one controller, which wedged with three
  boards. The reference rig is now an up-cycled 1-litre PC with USB on its own
  bus. See [`docs/rig-build.md`](rig-build.md) "Choosing a tester host",
  and [`docs/rig-host-selection.md`](rig-host-selection.md) for a buyer's
  guide (host, hubs, Bluetooth dongle, power use, tracking down USB resets).
  [`docs/hardware-tested.md`](hardware-tested.md) lists every part tried
  on the rig, what didn't work and why; reports from other rigs are welcome.
- **Power**: a Pi 3B+ can't reliably power an ESP32 doing BLE off its own USB —
  brownouts show up as a reset loop that never advertises. Use a **powered USB
  hub** for the ESP32s on any host.
- BLE: a built-in adapter works, but a USB BT dongle is steadier. The
  reference rig's onboard Intel `8087:07da` wedged under parallel pairing
  (`hci0: Controller not accepting commands anymore`). It now runs a TP-Link
  UB500 (Realtek RTL8761BU) with the Intel disabled. See "Bluetooth adapter"
  below.
- `hil_config.local.toml` sets the real `[board.<b>].port`
  (`ls -l /dev/serial/by-id/`; for two bridges with no unique serial number,
  such as two plain CH340s, use `/dev/serial/by-path/` instead, see
  `docs/hardware-tested.md`).

First run pairs the device automatically (`NoInputNoOutput` agent, Just Works).
To pair by hand: `bluetoothctl` → `scan on`, wait for `HILpad <board>`, then
`pair` / `trust` / `connect` and answer the agent prompt `yes`.

### Bluetooth adapter

`HIL_BT_ADAPTER` picks the controller the suite pairs and talks through. Set
it to the controller's BD address (`18:69:45:F3:4C:D3`) or its hci name
(`hci1`). Prefer the address: it stays the same when the adapter is
re-plugged, while the `hciN` index doesn't. Unset, the suite uses the only
controller if there's just one, or `hci0` (with a warning) if there are
several. Everything follows the setting: the `bluetoothctl` pairing session
(`select`), the D-Bus queries, the GATT reads, the matrix's unbond, and the
health report's `adapter` block.

```bash
PYTHONPATH=host ~/.venvs/hil/bin/python -m hil.bluetooth adapter   # -> hci1 18:69:45:F3:4C:D3
```

It has to be in the environment of the CI's non-interactive ssh session,
which reads `/etc/environment` (pam_env) but no shell profile.
`bootstrap-host.sh --bt-adapter` writes it there:

```bash
sudo tester/bootstrap-host.sh --user <ci-user> --bt-adapter 18:69:45:F3:4C:D3
ssh <rig> 'echo $HIL_BT_ADAPTER'                                     # after a re-login
```

A second controller that's still powered keeps its own bonds with the boards
and can win the reconnect race. So switch off the one you're not using rather
than just pointing at the other: `--disable-usb-bt <vendor:product>` (as
`lsusb` prints it, repeatable) writes a udev rule that de-authorizes it as it's
added, from the next reboot. The reference rig switches off its onboard Intel
this way (`--disable-usb-bt 8087:07da`); undo by deleting
`/etc/udev/rules.d/70-hil-bt-disable.rules` and rebooting.

A second controller you want to keep (the Pi 3B+ keeps a Nordic dongle as a
spare central) is fine as long as `HIL_BT_ADAPTER` names the one under test by
address: a USB dongle can take `hci0` and push the onboard one to `hci1`.

### Optional extras

- **SInput** (`sinput` profile, kernel-driver lane): `sudo tester/bootstrap-sinput.sh --user <ci-user> <the .debs>`,
  then as the user `sudo hil-sinput-driver install <version>`. Stage the next
  kernel's module **before** rebooting into it, or the SInput lane fails until
  someone does. See [`docs/sinput.md`](sinput.md).
- **SDL3 probe** for `tester/sdl3_compare.py`: `tester/bootstrap-sdl3.sh`
  (`test-matrix.sh` runs it before an sinput lane anyway).
- **USB watchdog** on a Pi 3B+: `sudo tester/bootstrap-watchdog.sh` (log only)
  then `--arm`.
- **Idle soaks** while the rig is idle: `sudo tester/bootstrap-soak-timer.sh --user <ci-user>`
  (`--remove` to undo; `SOAK_ENABLED=0` in `/etc/default/hil-idle-soak` pauses
  it). The rig's own sessions are `light` by day and work the board harder from 18:00 to 07:00, most from 23:00;
  every fourth is light whatever the hour. `SOAK_LEVELS` there changes the hours, and `SOAK_LEVELS=light` keeps the
  old pace all day ([the levels](desktop/unattended.md#how-hard-a-soak-works-the-board)). Each reconnect writes
  ~100 KiB of bond files, and a harder level does up to four times as many: on an SD card, stay with `light`. See
  [`docs/TODO.md`](TODO.md) "Idle soak".
- **CI access** (Tailscale, the ssh key, repo secrets): [`docs/ci.md`](ci.md#setup).
- **A slow BLE host** (a Pi 3B+) can deliver input late: set
  `[rig] evdev_settle_scale = 2` in its `hil_config.local.toml`.

## Second BLE host

A second Linux host with its own Bluetooth controller tests the rig's boards
without moving them: the rig keeps flashing them and serves their consoles over
the network (RFC2217 through ssh). The reference setup has two: a Raspberry Pi
3B+ that CI uses as its arm64 target, and a Raspberry Pi 4 with a board of its
own for fast feature work. The full guide, sessions and the CI target:
[`docs/remote-ble-host.md`](remote-ble-host.md). Setup in short:

1. As on a tester: `sudo tester/bootstrap-host.sh --user <test user> --no-tailscale --bt-adapter <address>`,
   then `tester/bootstrap.sh` (and the SInput / Pi extras above).
2. The ssh link, as the test user on each side: `tester/bootstrap-remote-ssh.sh`
   (`tunnel-key` / `allow-tunnel` for manual sessions, `ci-hop` / `allow-ci-hop`
   for CI).
3. `hil_config.local.toml`: `port = "rfc2217://localhost:<port>"` per board, and
   a `ble_name` for any board of its own (two boards of one kind otherwise
   advertise the same name).

## Raspberry Pi hosts: keep the writes off the microSD card

A HIL run makes the host's own services write to disk far more than a normal
Pi does, and on a microSD card that costs twice: card wear, and an `fsync`
that now and then takes most of a second. The second one shows up in the
tests. bluetoothd does its writes on its main loop, so while one waits, BLE
input waits too. That was the Pi's "lost input report" in CI, root-caused in
[`docs/bluez-cache-fsync.md`](bluez-cache-fsync.md).

What writes, measured on a Pi 4 during an idle soak (2026-12-04):

| Writer | What | How much |
|---|---|---|
| bluetoothd | `cache/<peer>` rewritten unchanged when a scanned device expires; a bonded board's `info` + `attributes` rewritten, mostly unchanged, on every reconnect | ~250 KiB per reconnect, plus input stalls of up to ~1 s |
| upowerd | four battery-history files per device, rewritten on every battery level change (the tests set it over and over) | with bluetoothd's: ~580 KiB a minute |
| swap | Raspberry Pi OS's default `zram+file` swap backs zram with a file on the card | ~550 MB of card, and writes under memory pressure |
| apt | keeps every downloaded `.deb` | card space |

The fixes are the files in [`tester/pi-storage/`](../tester/pi-storage/), the ones
the reference Pis run; `tester/bootstrap-pi-storage.sh` installs them. On a PC
with SATA/NVMe storage you don't need them.

| File | Installs to | Does |
|---|---|---|
| `hil-bt-state-ram` + `hil-bt-state-ram.service` | `/usr/local/sbin/`, `/etc/systemd/system/` | Before bluetoothd starts: copies `/var/lib/bluetooth` into a 16 MiB tmpfs mounted over it (the card's copy stays reachable under `/run/hil-bt-state/disk`). At shutdown, after bluetoothd stops: writes back only the files whose contents changed (`rsync --checksum --delete`). `cache/` is never copied and starts empty after every boot. `hil-bt-state-ram sync` writes back on demand. |
| `var-lib-upower.mount` | `/etc/systemd/system/` | A 4 MiB tmpfs over `/var/lib/upower`. UPower still works (the battery tests read it over D-Bus); its history starts empty after every boot. |
| `10-zram-only.conf` | `/etc/rpi/swap.conf.d/` | Swap on zram only. Raspberry Pi OS (`rpi-swap`) only; takes effect at the next boot. |
| `99-no-keep-downloaded.conf` | `/etc/apt/apt.conf.d/` | apt deletes `.deb`s after installing them. |

```sh
sudo tester/bootstrap-pi-storage.sh           # install; switches at the next boot
sudo tester/bootstrap-pi-storage.sh --now     # or switch now: restarts bluetooth, drops every BLE link
sudo tester/bootstrap-pi-storage.sh --status  # /var/lib/bluetooth and /var/lib/upower should say tmpfs
sudo tester/bootstrap-pi-storage.sh --remove  # write BlueZ state back, unmount, remove it all
```

Run `--now` and `--remove` with no test running (`tester/rig-status.sh`).

The cost: a power cut (no clean shutdown) loses BlueZ changes since boot. A
bond made since then is gone and the board is paired again on the next run,
which the harness does by itself. Pull the plug only after `sudo
hil-bt-state-ram sync`, or after a clean `shutdown`.

The harness's own writes are separate. An idle soak on a Pi
(`tester/idle-soak.sh`) keeps its sessions under `/tmp/esp32-hil-soak`, and
with `--ram-cache` the harness cache too (rig lock, `rig-status.json`,
`state.json`, yield requests). That only works where nothing else drives
the same boards, because the lock then only covers runs that use the same
cache. The MCU logs in the checkout's `results/` still go to the card.

An earlier, narrower fix put only `cache/` on tmpfs (0 of 20 sessions stalled,
3 of 20 before). BlueZ state in RAM covers that and the bond rewrites, so use
one or the other, not both. The real fix is in BlueZ: a patch that skips the
unchanged rewrite was sent upstream on 2026-12-04 (see
[`docs/bluez-cache-fsync.md`](bluez-cache-fsync.md)).
