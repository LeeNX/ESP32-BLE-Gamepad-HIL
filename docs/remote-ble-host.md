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

On the remote host, as the test user:

- A checkout of this repo, then `tester/bootstrap-host.sh` and
  `tester/bootstrap.sh`, as on a rig. On a host without Tailscale:
  `NO_TAILSCALE=1 tester/bootstrap-host.sh`.
- For the SInput lane: `tester/bootstrap-sinput.sh`, which stages the
  `hid-sinput` module for the host's kernel. Staging needs an admin, because
  whoever picks the `.deb` has root.
- `HIL_BT_ADAPTER=<controller address>` in `/etc/environment` if the host has
  more than one controller.
- A tunnel key, for example `~/.ssh/id_hil-tunnel`, with no passphrase.

On the rig, in the test user's `~/.ssh/authorized_keys`, add the tunnel key as
forward-only, with one `permitopen` per board port:

```text
restrict,port-forwarding,permitopen="127.0.0.1:4001",permitopen="127.0.0.1:4002",permitopen="127.0.0.1:4003",command="/bin/false" ssh-ed25519 AAAA... remote-host serial tunnel
```

Then add the rig's host key to the remote host's `known_hosts`. Check that a
shell is refused and that only the listed ports forward. If the rig's
`authorized_keys` is managed by configuration management (ansible), add the
line there, or its next run may drop it.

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

## The CI target

`hil.yml`'s **arm64** job runs this check on every push (`maxfeat`) and on the
weekly schedule (`minimal maxfeat sinput`), after the x64 and bp32 targets.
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
- **Setup.** On the rig, as the test user: a key (`~/.ssh/id_hil-arm64`), a
  `Host hil-arm64` entry in `~/.ssh/config` (`HostName`, `User`,
  `IdentityFile`, `IdentitiesOnly yes`, `StrictHostKeyChecking yes`), and the
  Pi's host key in `known_hosts` (compare the fingerprint with the Pi's own
  `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`). On the Pi, in the test
  user's `authorized_keys`:

  ```text
  from="<rig addresses>",restrict,port-forwarding,permitlisten="4001",permitlisten="4002",permitlisten="4003" ssh-ed25519 AAAA... rig CI hop
  ```

  `restrict` turns off the pty and agent forwarding, and `permitlisten` limits
  `-R` to the board ports. A different ssh destination goes in the repo variable
  `HIL_ARM64_HOST`.
- **The Pi's checkout** is hard-reset to the commit under test, as the rig's
  is, so it needs the same `origin` and a clean tree. Each session takes the
  Pi's own rig lock, so a manual session there makes CI wait (10 min at most).
- **Results**: `results/arm64/` in the `hil-results-arm64` artifact: per-board
  junit (the suite, plus a `test_reconnect` case per round or a `test_sinput`
  case), `remote-verdicts.md`, the Pi's `host-env.json`, health samples and MCU
  CSVs, and the rig's flash records and server logs.
- **Report-only** while it proves itself: a red arm64 job shows on its "HIL
  arm64" check but doesn't fail the workflow. Set the repo variable
  `HIL_ARM64_GATE=true` to make it gate.
- **Ad hoc**: dispatch `hil.yml` with `targets: arm64` and the profiles in
  `arm64_profiles`.

## Not done yet

- The remote host's setup in configuration management (user, sudoers, sinput
  staging on kernel bumps, the tunnel and CI keys): `docs/TODO.md`.
- A kept-bond reconnect test in the suite itself, so every host, the rig
  included, checks it on every run (docs/TODO.md).
