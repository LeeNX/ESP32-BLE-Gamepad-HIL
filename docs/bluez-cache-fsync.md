# BlueZ: input held back by cache-file fsync on the main loop

Found on the Raspberry Pi BLE hosts (arm64 CI target) in December 2026. Tracked in issue #108. This page keeps
everything we know: the symptom, how it was found, the root cause, the numbers, the workarounds, the BlueZ
patch (applied upstream), and a quick reproducer that needs no gamepad.

## Summary

When BlueZ forgets a temporary device (one only seen while scanning), `device_remove_stored()` rewrites that
device's `cache/<peer>` file even when there's nothing to remove from it. Each rewrite is a temp file, `fsync`,
rename and a directory `fsync`, run on bluetoothd's main loop. On slow storage (a microSD card) one `fsync` can take
most of a second, and nothing else in bluetoothd runs meanwhile. HID over GATT input from a connected gamepad
waits, then arrives in a burst.

## Symptom

- The arm64 target (the Pi 3B+ as BLE host) lost a button press or release in about 2 of 5 sessions, nearly always
  in `test_every_button_reports_cleanly`, buttons 7–9. It never happened on mimir (x64, SSD).
- btmon showed every "lost" report reaching the Pi's HCI on time. The kernel's evdev timestamps for several reports
  were identical: they were all written to `/dev/uhid` at once, 0.5–0.95 s late. The suite's 0.35 s collect window
  had closed by then, and the next step drained them.
- There were no `SYN_DROPPED` events, no throttling and no other HCI traffic during the gap.

## How it was narrowed down

| Step | Result |
|---|---|
| Library `notify()` return value / coalescing | Ruled out: every report reached the Pi's HCI (167 of 167 notifications per board) |
| Wi-Fi/Bluetooth coexistence on the Pi | Ruled out: same loss rate with Wi-Fi blocked |
| Controller | Ruled out: also lost reports on the onboard CYW43455 alone; btmon timing was correct |
| Kernel vs userspace | The delay is between bluetoothd reading the ATT notification and writing it to uhid |
| strace of bluetoothd during a stall (Pi 4) | A write to `cache/<another device>`, then 0.68–0.83 s with no syscall traced, then the queued notifications read and written back to back |
| `bluetoothd -d` + `strace -f -T` (Pi 4, capture dbg-4) | `fsync` of a cache temp file took 0.678 s inside a 0.954 s gap between notification reads; `device_remove()` for a nearby, never-connected device just before |
| `cache/` on tmpfs | 0 of 20 sessions stalled (3 of 20 before) |
| Patched BlueZ (skip the unchanged rewrite), cache on microSD | 0 of 20 sessions stalled; no `fsync` or rename on device expiry |

## Root cause

The code is the same in BlueZ 5.82 (Raspberry Pi OS trixie) and 5.88:

1. Discovery stops, and `discovery_cleanup()` (`src/adapter.c`) arms a timer, `TemporaryTimeout` (30 s by default).
2. When it fires, `remove_temporary_devices()` calls `btd_adapter_remove_device()` for every temporary device,
   then `device_remove(dev, TRUE)`, then `device_remove_stored()` (`src/device.c`).
3. `device_remove_stored()` deletes `<adapter>/<peer>/` (usually absent), then loads `cache/<peer>`, removes the
   `ServiceRecords`, `Attributes` and `Endpoints` groups and writes the file back with `g_file_set_contents()`.
4. For a device only seen while scanning, the file holds just `[General] Name=...`: nothing was removed, but it's
   rewritten anyway, with GLib's temp file + `fsync` + rename + directory `fsync`, once per expiring device, on the
   main loop.

The stall in the capture quoted in the upstream draft (Pi 4, BlueZ 5.88, `strace -f -tt -T` + `bluetoothd -d`):

```text
22.054235 device_remove() Removing device .../dev_28_AF_42_12_9A_65
22.066321 openat(".../28:AF:42:12:9A:65", O_DIRECTORY) = -1 ENOENT
22.066555 openat(".../cache/28:AF:42:12:9A:65", O_RDONLY) = 28
22.068038 openat(".../cache/28:AF:42:12:9A:65.WFDQZ3", O_CREAT|O_EXCL) = 28
22.069505 fsync(28) = 0 <0.677583>
22.747505 renameat(".../28:AF:42:12:9A:65.WFDQZ3", ".../28:AF:42:12:9A:65")
22.748278 fsync(<cache dir>) = 0 <0.003769>
```

The ATT notifications waiting on the HoG socket were read and written to `/dev/uhid` back to back right after; the
first one had reached the HCI 0.517 s before bluetoothd read it. The device being removed was an unrelated nearby
device, temporary and never connected.

## Results

Pi 4 (BlueZ, kernel 6.18 rpt), one ESP32 board on its USB, the HIL suite (~165 HoG input reports per session):

| Setup | Sessions with a stall |
|---|---|
| BlueZ 5.82 (RPi OS), cache on microSD | 3/20 |
| BlueZ 5.88 (Debian), cache on microSD | 1/20; 1/15 with debug logging on |
| BlueZ 5.82, `cache/` on tmpfs | **0/20** |
| BlueZ 5.88 + the patch below, cache on microSD | **0/20** |

Pi 3B+ (CI arm64 target): 2 of 5 sessions lost a report with the default collect window; 0 of 8 with
`rig.evdev_settle_scale = 2`.

## Reproduce it

`tester/bluez-cache-fsync-repro.sh` shows the bug on any Linux host with BlueZ, one adapter and BLE advertisers
nearby. No gamepad, no HIL rig, about a minute per run:

```sh
sudo tester/bluez-cache-fsync-repro.sh                 # count the unchanged rewrites (any storage)
sudo tester/bluez-cache-fsync-repro.sh --slow-ms 100   # + emulate slow storage and show bluetoothd blocking
```

It attaches strace to bluetoothd (`fsync`/`fdatasync`/`rename*`, with paths), pings bluetoothd over D-Bus
(`org.freedesktop.DBus.Peer.Ping`, answered from its main loop) every ~50 ms, scans for 15 s, then waits for the
temporary devices to expire (plus up to a minute more if a rewrite is still under way on slow storage: it waits
until no cache `fsync` for 5 s and bluetoothd answers on D-Bus again). The report lists the cache files rewritten with unchanged content (new inode, same
bytes), the `fsync`s (split into those rewrites, the cache directory and any other cache file), and the slowest
D-Bus pings with the `fsync`s that overlap them. `--slow-ms` puts `cache/`
on a RAM-backed dm-delay device for the run, so every write waits that long (the delay is switched on after the
device is set up, so the run still takes about a minute); the real `cache/` is underneath the
mount and untouched. Logs go to `/tmp/bluez-cache-fsync-<time>/`.

Runs on the Pi 4 (BlueZ 5.82, 2026-12-04):

| Storage | Devices expired | Unchanged files rewritten | fsync (file + dir) | Worst D-Bus ping (baseline ~27 ms) |
|---|---|---|---|---|
| tmpfs (no delay) | 11 | 5 | 5* | 50 ms |
| dm-delay 100 ms | 11 | 5 | 10, 3.6 s in total, max 416 ms | **2179 ms** |
| dm-delay 500 ms | 11 | 5 | 5*, 10.2 s in total, max 2044 ms | **> 10 s** (hit busctl's timeout then) |

\* Before the report also counted the directory `fsync`s.

The impact on input is the same main loop: with a BLE keyboard or gamepad connected, hold a key or move a stick
during the expiry (watch it with `evtest`), and the events stop, then arrive together when the ping recovers.

The verdict looks only at the devices that expired and had a cache file after the scan, the files a buggy
bluetoothd rewrites:

- `REPRODUCED`: at least one of those files was rewritten with unchanged content.
- `NOT REPRODUCED`: there were such files and none was rewritten with unchanged content. That's what a fixed
  bluetoothd gives, but it isn't proof of one: an unpatched daemon whose files all had something to drop (rewritten
  with new content) gives it too. Other cache files written in the window are counted separately; they don't decide
  the verdict. Compare a patched and an unpatched build on the same host to show the fix.
- `INCONCLUSIVE`: no device expired (nothing advertising nearby, or another client keeps discovery running), or the
  devices that expired had no cache file (BlueZ stores one once it has a name). Run again, or scan longer.

## Workarounds in place

- **BlueZ state in RAM on the Pis** (since 2026-12-04): all of `/var/lib/bluetooth` on a tmpfs, written back to the
  card at shutdown, only what changed. It also takes the bond rewrites on every reconnect off the card. Files and
  install steps: [`docs/rig-setup.md`](rig-setup.md) "Raspberry Pi hosts: keep the writes off the microSD card".
- **`cache/` on tmpfs** (the first fix, the 0/20 row above): a oneshot unit before `bluetooth.service` mounted a tmpfs
  over every `/var/lib/bluetooth/<adapter>/cache`, bonds left on disk. Replaced by the state in RAM, which covers it.
- **`rig.evdev_settle_scale = 2`** on the Pi 3B+ (#106): longer collect windows for late input. A fallback now.

## Upstream fix

Sent to linux-bluetooth on 2026-12-04 as "[PATCH BlueZ] device: Don't rewrite unchanged cache on removal":
[lore](https://lore.kernel.org/linux-bluetooth/20261204094926.24428-1-clinton.lee.taylor@gmail.com/),
[patchwork 15054011](https://patchwork.kernel.org/project/bluetooth/patch/20261204094926.24428-1-clinton.lee.taylor@gmail.com/).
Raspberry Pi OS was asked to carry it until a BlueZ release has it:
[raspberrypi/trixie-feedback#125](https://github.com/raspberrypi/trixie-feedback/issues/125). Progress is tracked
in issue [#108](https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/issues/108).

**Applied upstream.** v2 ([lore](https://lore.kernel.org/linux-bluetooth/20261205062926.65953-1-clinton.lee.taylor@gmail.com/),
[patchwork 15057035](https://patchwork.kernel.org/project/bluetooth/patch/20261205062926.65953-1-clinton.lee.taylor@gmail.com/),
2026-12-05, the same code as below on a newer master) was applied to bluez.git master on 2026-12-09 as
[`ed06d3c33`](https://github.com/bluez/bluez/commit/ed06d3c33541b2010cbdee708d49a979d322770f). No BlueZ release
has it yet (5.88, the latest tag, predates it), and trixie-feedback#125 has had no reply.

The patch skips the rewrite when no group was removed (`device_store_cached_name()` already avoids writing an
unchanged file the same way); an empty file is still unlinked as before. v1 as sent, against bluez.git master
(71f224fd6):

<!-- markdownlint-disable MD010 -- BlueZ code is tab-indented; the patch keeps its tabs -->
```diff
--- a/src/device.c
+++ b/src/device.c
@@ -5590,6 +5590,7 @@ static void device_remove_stored(struct btd_device *device)
 	GError *gerr = NULL;
 	char *data;
 	gsize length = 0;
+	gboolean changed = FALSE;

 	if (device->bredr_state.bonded)
 		device_remove_bonding(device, BDADDR_BREDR);
@@ -5620,20 +5621,24 @@ static void device_remove_stored(struct btd_device *device)
 		g_key_file_free(key_file);
 		return;
 	}
-	g_key_file_remove_group(key_file, "ServiceRecords", NULL);
-	g_key_file_remove_group(key_file, "Attributes", NULL);
-	g_key_file_remove_group(key_file, "Endpoints", NULL);
+	changed |= g_key_file_remove_group(key_file, "ServiceRecords", NULL);
+	changed |= g_key_file_remove_group(key_file, "Attributes", NULL);
+	changed |= g_key_file_remove_group(key_file, "Endpoints", NULL);

 	data = g_key_file_to_data(key_file, &length, NULL);
-	if (length > 0) {
+	if (length == 0) {
+		unlink(filename);
+	} else if (changed) {
+		/* Only rewrite the file if a group was removed: a device that
+		 * was only seen while discovering has nothing to drop, and
+		 * g_file_set_contents() fsyncs on the main loop.
+		 */
 		create_file(filename, 0600);
 		if (!g_file_set_contents(filename, data, length, &gerr)) {
 			error("Unable set contents for %s: (%s)", filename,
 								gerr->message);
 			g_error_free(gerr);
 		}
-	} else {
-		unlink(filename);
 	}

 	g_free(data);
```
<!-- markdownlint-enable MD010 -->

On that master with `cache/` writes slowed to 100 ms (`--slow-ms 100`), the reproducer gave: unpatched, 2 of 2
expired devices with a cache file rewritten unchanged, 4 cache `fsync`s, worst D-Bus ping 692 ms; patched, 0 of 5
rewritten, no cache `fsync`, worst ping 43 ms.

Alternatives upstream might prefer: don't store the cache for temporary devices at all, or move cache writes off
the main loop. Other main-loop writes to `cache/` remain (e.g. the cached name when a new device is found, GATT
attributes after discovery); this patch only removes the one that writes nothing new.

For a v2 or a similar patch: BlueZ userspace patches carry **no** `Signed-off-by` (its `HACKING` file), the
subject is prefixed `[PATCH BlueZ]`, and they go with `git send-email` to `linux-bluetooth@vger.kernel.org`. The
AI assistance is said in the notes below the `---`.

## Evidence

Archived on mimir in `arm64-ab/`:

| Archive | Contents |
|---|---|
| `rp4b-dbg4-captures.tgz` | The quoted stall: `dbg-4.btsnoop`, `dbg-4.strace` (`strace -f -T`), `dbg-4.journal` (`bluetoothd -d`) |
| `rp4b-stall-captures.tgz` | The first two stalls caught on the Pi 4 (`st-4`, `st-12`): btsnoop + strace |
| `local-st-4.log`, `local-st-12.log` | The HIL session logs of those two stalls |
| `rp4b-local-session-logs-20261203.tgz` | Every Pi 4 A/B session log: 5.82, 5.88, debug, tmpfs, patched (20 each) |
| `rp4b-repro-runs-20261204.tgz` | The reproducer runs in the table above (env, strace, D-Bus pings, cache snapshots, report) |
| `pi3-tmp-captures.tgz` | Pi 3B+ btsnoop + btmon text of the lost reports (`loss-1`, `loss-5`, `trace2-8` with the 0.8 s burst) |
| `logs/` | Pi 3B+ arm64 session logs from the investigation |
