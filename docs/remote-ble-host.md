# Testing from a second BLE host

The rig tests the boards with its own Bluetooth controller and BlueZ. A bug
that only shows up with a different controller, kernel or BlueZ build stays
invisible to it. A second BLE host fixes that without moving any boards: the
boards stay plugged into the rig, which still flashes them, and the other host
reaches their serial consoles over the network.

This page is the **manual path**; CI runs the same check as its **arm64
target** ([below](#the-ci-target)). It's how the Raspberry Pi 3B+
(Broadcom onboard controller, Raspberry Pi OS trixie, arm64) found a bug that
mimir's Realtek dongle never shows: a bonded host could never reconnect,
because the library's connection-parameter request collided with the host
starting encryption
([ESP32-BLE-Gamepad #362](https://github.com/lemmingDev/ESP32-BLE-Gamepad/issues/362)).

The reference hosts:

| Host | Role | Bluetooth | Boards |
|---|---|---|---|
| mimir (x86_64, Ubuntu, BlueZ 5.85) | the rig: flashes the boards, serves their consoles, CI's x64 target | TP-Link UB500 (Realtek RTL8761BU); the onboard Intel switched off | all three |
| Raspberry Pi 3B+ (arm64, Raspberry Pi OS trixie) | second BLE host: CI's arm64 target, and manual sessions | onboard Broadcom CYW43455, pinned by address; a Nordic "Zephyr USBD BT HCI" dongle (`2fe3:000b`) stays plugged in as a spare and takes `hci0` | none: mimir's, over RFC2217 |
| Raspberry Pi 4 (arm64, Raspberry Pi OS) | a dev box for fast feature work; not in CI | onboard | one of its own (a `ble_name` of its own, so it never answers to a rig board's name) |

Any Linux host with BlueZ and a BLE adapter can be a second host; the setup
below is plain scripts.

## How it fits together

```text
 remote host (BLE central under test)            rig (mimir)
 ------------------------------------            -----------
 pytest / remote-host-check.sh
   port = rfc2217://localhost:4001
        |
   ssh -L 4001:127.0.0.1:4001  ======tunnel=====>  rfc2217_serve.py esp32dev=4001
                                                     | (127.0.0.1 only, holds the rig lock)
                                                     +-- /dev/serial/... --> esp32dev
   Bluetooth  <~~~~~~~~~~~~~~~~ BLE ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~ esp32dev
```

- **`tester/rfc2217_serve.py`** (rig) serves each board's console as RFC2217
  on 127.0.0.1. It opens a board's port only while a client is connected, one
  client per board.
- **The rig lock.** By default the server takes the rig lock when it starts
  and holds it until it exits, so CI can't take the rig between the many
  short connections of a session and reflash the boards. CI waits up to about
  45 minutes for the lock, so **stop the server when you're done**. Ctrl-C
  or SIGTERM releases the lock and marks the rig idle. `--lock client` holds
  it only while a client is connected; `--lock none` is for a dev box.
- **The rig's own bonds.** With the default lock, the server also makes the
  rig's BlueZ forget the boards it serves. A rig run that ends without its
  cleanup (a board-by-board run on its own; CI's matrix teardown does unbond)
  leaves them bonded and trusted, and the rig then keeps reconnecting to them
  and takes boards away from the remote host.
- **The tunnel** is the access control: nothing listens on the LAN. The
  remote host's key on the rig is forward-only (below): no shell, and no
  other ports. It is still full access to the board connections it forwards.
  They carry DTR/RTS, so esptool over `rfc2217://` can put a board with an
  auto-reset bridge into its bootloader and flash it. Treat the tunnel key
  like access to the boards themselves.
- **The harness** opens ports with `serial.serial_for_url()`, so anything that
  takes a board's port (`--port`, `tester/slot.py`, `tester/sinput_hil.py`,
  `tester/bp32_hil.py`, `tester/sdl3_compare.py`) accepts
  `rfc2217://localhost:<port>` as well as a device path.

## One-time setup

On the remote host (see [`docs/rig-setup.md`](rig-setup.md) for what each
script does):

```sh
git clone https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL ~/ESP32-BLE-Gamepad-HIL && cd ~/ESP32-BLE-Gamepad-HIL
sudo tester/bootstrap-host.sh --user <test user> --no-tailscale --bt-adapter <controller BD address>
tester/bootstrap.sh                                   # as the test user
sudo tester/bootstrap-sinput.sh --user <test user> <the hid-sinput .debs>   # for the SInput lane
sudo tester/bootstrap-pi-storage.sh                   # a Raspberry Pi: BlueZ state off the microSD card
```

- `--bt-adapter` matters as soon as the host has a second controller: a USB
  dongle can take `hci0` and push the onboard one to `hci1`, so pin the one
  under test by its address.
- Staging a `hid-sinput` module needs an admin, because whoever picks the
  `.deb` has root. Stage the next kernel's module before rebooting into it.
- A slow host (a Pi 3B+) can deliver input late: `[rig] evdev_settle_scale = 2`
  in its `hil_config.local.toml`.
- `hil_config.local.toml` gives each board `port = "rfc2217://localhost:<port>"`.

The ssh link, as the test user on each side (`tester/bootstrap-remote-ssh.sh`;
the CI direction is under [The CI target](#the-ci-target)):

```sh
# remote host: make the tunnel key; prints the command to run on the rig
tester/bootstrap-remote-ssh.sh tunnel-key
# rig: accept it as forward-only (no shell, only 127.0.0.1:<port> forwards)
tester/bootstrap-remote-ssh.sh allow-tunnel - --ports 4001,4002,4003 <<'EOF'
ssh-ed25519 AAAA... <remote host> HIL serial tunnel
EOF
```

That writes this line into the rig's `~/.ssh/authorized_keys` (a second run
replaces it, never duplicates it):

```text
restrict,port-forwarding,permitopen="127.0.0.1:4001",permitopen="127.0.0.1:4002",permitopen="127.0.0.1:4003",command="/bin/false" ssh-ed25519 AAAA... remote-host serial tunnel
```

Then add the rig's host key to the remote host's `known_hosts`, and check that
a shell is refused and only the listed ports forward.

## A session

1. **Rig: flash the profile you want to test**, while the rig is idle
   (`tester/rig-status.sh`). `tester/flash.py` boots the bundle from the
   board's OTA slot cache when it's already there, so this is quick after a
   CI run:

   ```sh
   cd ~/ESP32-BLE-Gamepad-HIL && export PYTHONPATH=host
   for b in esp32dev esp32c3 esp32s3; do
     read -r port fport < <(~/.venvs/hil/bin/python -c "from hil.config import load; c=load()['board']['$b']; print(c['port'], c.get('flash_port') or c['port'])")
     tester/rig-lock.sh --no-wait -- ~/.venvs/hil/bin/python tester/flash.py ~/hil-bundles/$b-maxfeat-* --port "$fport" --console-port "$port"
   done
   ```

   To test a library branch, build bundles against it (`builder/build.sh`, or
   the CI build artifact), copy them to the rig, and flash those instead.

2. **Rig: start the server.** It refuses to start (exit 75) while the rig is
   busy.

   ```sh
   cd ~/ESP32-BLE-Gamepad-HIL && PYTHONPATH=host ~/.venvs/hil/bin/python \
     tester/rfc2217_serve.py esp32dev=4001 esp32c3=4002 esp32s3=4003
   ```

3. **Remote host: open the tunnel and run the check.**

   ```sh
   ssh -f -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 -i ~/.ssh/id_hil-tunnel \
     -L 4001:127.0.0.1:4001 -L 4002:127.0.0.1:4002 -L 4003:127.0.0.1:4003 <test user>@<rig>
   tester/remote-host-check.sh --profile maxfeat esp32dev=4001 esp32c3=4002 esp32s3=4003
   ```

   For each board, `tester/remote-host-check.sh`:
   - checks that the board runs the expected profile, then clears its bonds
     and forgets it on this host;
   - runs the functional suite (`pytest --no-flash`);
   - runs `--rounds` (default 3) rounds of a fresh pair followed by a
     reconnect with the kept bond.

   It prints one PASS/FAIL line per board. With `--profile sinput` (boards
   flashed with sinput, `hid-sinput` loaded), it runs `tester/sinput_hil.py`
   instead. Any single test runs the same way, for example
   `pytest --board esp32dev --no-flash --profile maxfeat --port rfc2217://localhost:4001 -k connection`.

4. **Clean up.** On the remote host, close the tunnel (kill its `ssh -f -N`
   process by PID). On the rig, stop the server (Ctrl-C, or kill it by PID).
   The boards keep this host's profile until CI re-slots them.

## Gotchas

- **"No BLE device found" on some boards only?** Check that nothing else is
  connected to them: `CONN?` on the board's console, and
  `bluetoothctl devices Connected` on the rig. The server unbonds the rig at
  start-up, but another host that bonded a board can still reconnect.
- **Clear bonds between hosts.** A board holds only a few bonds. Once the
  store is full, a newly paired host pairs but gets no input: its CCC write is
  rejected with Insufficient Encryption. `remote-host-check.sh` clears them
  first. By hand: `CLEARBONDS` on the console.
- **Kill by PID, not `pkill -f`, over ssh.** The pattern also matches the
  remote shell running the `pkill`, which kills itself before it reaches the
  real process.
- **Keep btmon captures until they've been checked.** `btmon -w` on the
  remote host is the best evidence when something fails. It needs root, so
  start and stop it through an admin account.
- **systemd 257** (Debian 13, Raspberry Pi OS trixie) can't render BlueZ's
  `GetManagedObjects` as JSON. `hil.bluetooth` falls back to asking each
  device object instead, so nothing changes for the tests.
- **Kernel updates** on the remote host need the matching `hid-sinput` module
  staged before the reboot, or the SInput lane fails until someone stages it.
- **Board identity follows the last host that ran the suite.** The suite's
  setup stores this host's adapter as the board's only accepted host
  (`ALLOW`, `rig.ble_allow`) and clears a stored name the host doesn't set.
  After a remote session the boards accept only the remote host until the
  rig's next run sets them back, which every rig run does at setup. A board
  that won't connect anywhere: `IDENT?` on its console, `ALLOW -` to open it.
- **Late input on a Pi is the host, not the board.** bluetoothd on a microSD
  card can hold HID input for up to ~1 s while it `fsync`s cache files
  ([`docs/bluez-cache-fsync.md`](bluez-cache-fsync.md)). Keep BlueZ state off
  the card (`tester/bootstrap-pi-storage.sh`); `evdev_settle_scale = 2` is the
  fallback.
- **`0x3e` (connection failed to be established)** is common on the Pi 3B+
  (17-20% of connections, with either adapter). `remote-host-check.sh` retries a failed
  connect (`CONNECT_RETRIES`) and records every retry in the verdict;
  everything after the link is up gets no retry.

## The CI target

`hil.yml`'s **arm64** job runs this check on every push (`maxfeat`) and in the
full validation, weekly and on a release (`minimal maxfeat sinput`), after the
x64 and bp32 targets.
It turns the manual session around: the rig starts everything, inside the CI
job's own rig lock, so nothing outlives the job.

```text
 GitHub runner --tailnet--> rig (mimir), under the CI job's rig lock
                              tester/ci-arm64.sh, per profile:
                                flash.py each board
                                rfc2217_serve.py --lock none --unbond esp32dev=4001 ...
                                ssh -R 4001:127.0.0.1:4001 ... hil-arm64   ----LAN---->  Pi
                                                                remote-host-check.sh --results results
                              copy the Pi's results/ to results/arm64/, CLEARBONDS every board
```

- **No key from the Pi to the rig.** The rig ssh's to the Pi, and the reverse
  forwards (`-R`) bind the board ports on the Pi's loopback for exactly as long
  as the session. The manual tunnel key isn't used.
- **Setup**, as the test user on each side:

  ```sh
  # rig: key ~/.ssh/id_hil-arm64, "Host hil-arm64" in ~/.ssh/config, the Pi's host key
  tester/bootstrap-remote-ssh.sh ci-hop <pi address> --user <test user on the Pi>
  # Pi: accept that key from the rig's addresses only (the script prints the exact command)
  tester/bootstrap-remote-ssh.sh allow-ci-hop - --from <rig address,...> --ports 4001,4002,4003 <<'EOF'
  ssh-ed25519 AAAA... <rig> CI hop to hil-arm64
  EOF
  ```

  `ci-hop` prints the Pi's host key fingerprint: compare it with the Pi's own
  `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`. The Pi's line is

  ```text
  from="<rig addresses>",restrict,port-forwarding,permitlisten="4001",permitlisten="4002",permitlisten="4003" ssh-ed25519 AAAA... rig CI hop
  ```

  `restrict` turns off the pty and agent forwarding, and `permitlisten` limits
  `-R` to the board ports. The job runs commands (a script on stdin), so
  `from=` pins the key to the rig. A different ssh destination goes in the
  repo variable `HIL_ARM64_HOST` (and `--alias` to `ci-hop`).
- **The Pi's checkout** is hard-reset to the commit under test, as the rig's
  is, so it needs the same `origin` and a clean tree. Each session takes the
  Pi's own rig lock, so a manual session there makes CI wait (10 min at most).
- **Results**: `results/arm64/` in the `hil-results-arm64` artifact: per-board
  junit (the suite, plus a `test_reconnect` case per round or a `test_sinput`
  case), `remote-verdicts.md`, the Pi's `host-env.json`, health samples and MCU
  CSVs, and the rig's flash records and server logs.
- **Gating**: a red arm64 job fails the workflow while the repo variable
  `HIL_ARM64_GATE` is `true` (it has been since 2026-12-17). Unset it to make
  arm64 **report-only** again, say while a Pi-side problem is being chased:
  a red arm64 job then shows on its "HIL arm64" check, and a "Report-only
  failure" warning names the failed boards, but the workflow stays green.
- **The commit under test**: the job passes `RIG_SHA`, so the Pi's checkout
  runs the same rig commit as the rig.
- **Ad hoc**: dispatch `hil.yml` with `targets: arm64` and the profiles in
  `arm64_profiles`.

## Idle soak from the Pi

The rig's idle soak ([`docs/TODO.md`](TODO.md) "Idle soak") can take turns
between its own adapter and the Pi. Set `SOAK_HOSTS="local hil-arm64"` in
`/etc/default/hil-idle-soak`. Each board is then soaked by mimir, then by the
Pi, then the next board by mimir, and so on. The rig lock covers every board,
so the two never run at once (a lock per board is a `docs/TODO.md` follow-up).
The Pi soaks at one pace all day; the rig's harder levels (`SOAK_LEVELS`) are for its own sessions.

```text
 rig (mimir), as a preemptible idle soak under its rig lock
   tester/soak-scheduler.sh -> tester/remote-soak.sh --host hil-arm64 --board esp32dev
     flash.py --keep-running (only when the board doesn't run the bundle yet)
     rfc2217_serve.py --lock none --unbond esp32dev=4001
     ssh -R 4001:127.0.0.1:4001 hil-arm64   ----LAN---->  Pi, under its own rig lock
                                             ~/hil-soak reset to the rig's soak commit
                                             idle-soak.sh --no-file --root /tmp/esp32-hil-soak-remote
                                             forget the board here (BlueZ mustn't reconnect it later)
     copy the Pi's ended sessions into the rig's soak root, file them there (soak.py file)
```

- **Same key and setup as the CI target**: the rig's `hil-arm64` ssh
  destination and the Pi's `restrict,port-forwarding,permitlisten=...` line.
  The soak needs nothing new on the Pi but its own checkout, `~/hil-soak`. It
  is cloned from the CI checkout's `origin` on the first session. CI resets
  `~/ESP32-BLE-Gamepad-HIL`, so the soak doesn't run there; it links that
  checkout's `hil_config.local.toml` for the board ports.
- **The Pi's SD card**: the session runs in `/tmp` (tmpfs) and is moved to the
  rig as it ends. The soak checkout's `results/` (pytest's logs, and the rig
  lock's health timeline, a line every 15 s) is a link into the same `/tmp`
  root. What's still written to the card: the harness cache
  (`~/.cache/esp32-hil`: the rig lock's status file, a few writes a session)
  and BlueZ's own bond files, one rewrite per kept-bond reconnect (every 5
  cycles). `tester/pi-storage` keeps BlueZ's state in RAM on the reference
  Pi; the cache stays on the card, because CI's arm64 checks share its lock.
- **CI still wins**: the rig side holds the rig lock as a preemptible idle
  soak, so CI's yield request reaches it. It passes the request on to the Pi's
  soak (`soak.py yield` there), which stops within a minute or so. If the
  Pi's soak hasn't stopped after 3 min, the rig stops it (its whole process
  group). CI's arm64 session, which waits for the Pi's own lock, starts after
  that.
- **A clean hand-back**: however a session ends (done, yield, a dropped ssh
  link), the rig keeps its lock until the Pi confirms that its soak has
  stopped and that the board is forgotten there. A Pi that can't confirm it
  is retried every 30 s for up to 10 min (`HIL_SOAK_STOP_HOLD_S`), then the
  rig is given up with a warning, and nothing is collected that time.
  Sessions are collected only while holding the Pi's own rig lock, so none
  is still being written.
- **One report**: each session's lane is `<host>/<adapter>/<board>`, so
  `soak.py report` on the rig counts both hosts. The Total line reads "on 3
  board(s) and 2 host(s) (mimir-u26, rp3b-ble-hil)", and a "By host" section puts them side by side.
  A session that couldn't be collected (the copy failed) stays in the Pi's
  `/tmp/esp32-hil-soak-remote/running/` and is collected by the next one.
- **Pairing**: the rig's BlueZ forgets the board for the session
  (`--unbond`), and the Pi forgets it after. Each host pairs again at its next
  turn; a soak's kept-bond reconnects happen within a session.

## Not done yet

- Soak lanes side by side: a lock per board, so mimir and the Pi soak
  different boards at once (`docs/TODO.md` "Soak lanes side by side").
