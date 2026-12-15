# Benchmarking (`--bench`)

Part of the [ESP32-BLE-Gamepad HIL rig](../README.md) docs.

`test_latency.py` runs one sweep per flashed profile via `host/hil/bench.py`,
recording a JSON blob with an environment fingerprint (distro / kernel / arch /
BlueZ version, load average + CPU temp/freq sampled around the measurement):

- `ping_rtt` — serial PING/PONG baseline (USB-serial + parse overhead).
- `input_latency` — per-event latency for button / axis / hat, host-side, timed
  from the command's serial write: `e2e` from just before it, `ble` from just
  after. Never from the reply, which a serial bridge can hold back well after
  the event (the esp32c3's FTDI, up to 16 ms; before rig 0.4.0 the bench timed
  from it). p50 / p90 / p99 / max, plus a dropped count.
- `clean_rate` — fastest paced rate at which **every** distinct state change
  still reaches the host (≥95% delivery).
- `burst` — `BURST` a few hundred toggles at decreasing gaps; shows where
  NimBLE's TX queue overflows and the ESP32 starts dropping before air.
- `PEERINFO?` connection interval + MTU, `RSIZE?` sizes.

`tester/test.sh` then runs `python -m hil.charts results/` → `bench-table.md`
plus three SVGs (latency vs report size, clean rate per profile, latency
distribution). The pytest gates are deliberately loose — the recorded JSON is
the deliverable. A committed snapshot lives in [`docs/bench/`](bench/).

`--bench-quick` (with `--bench`) runs a shorter sweep — n=40, 3 gap values,
~2 min vs ~6 — for a fast check.

The `bench-table.md` **links** column is how many BLE connections the adapter
was carrying during that sweep (normally `1`); `bench.py` records it as
`adapter_links` so a number taken while another bond lingered isn't mistaken
for a clean solo measurement.

## Findings (3 boards × 5 suite profiles, x86_64 mimir-u26 + UB500, kernel 7.0, BlueZ 5.85)

From the 2026-11-16 snapshot in [`docs/bench/`](bench/README.md) (the
v0.6.0 bundles) on mimir-u26 with its TP-Link UB500 (RTL8761BU) dongle; that
README has the full table and the caveats. The Intel figures below are the
2026-11-11 snapshot of the identical bundles on the same host through its
onboard Intel 8087:07da
([run 42984123196](https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/actions/runs/42984123196)),
so only the Bluetooth adapter differs.

- **Connection interval 7.5 ms on all three boards, MTU 255–256.** The Intel
  negotiated 8.75 ms, and the retired Pi 3B+ gave the esp32dev 48.75 ms with
  the same bundles. The interval is the host/adapter's choice, not the
  library's or the core's.
- Single button press → host: **~7.4–7.6 ms** median on the esp32dev for four
  of its five profiles, **~8.7–8.9 ms** on the esp32c3 and **~6.7–7.4 ms** on
  the esp32s3 (Intel: ~13.5, ~8.9–10.4 and ~4.6–4.7 ms), all solo. The
  esp32dev `default` profile recorded **12.7 ms** this run. That outlier moves
  between profiles from run to run, so it's treated as noise (see the snapshot
  README). The dongle isn't a uniform win at the median: the esp32s3 is
  ~2–2.7 ms slower, but its p99 drops from ~13.7 to **~7.8 ms**, and p99
  improves on every board. **0 dropped** across 200 paced presses per profile.
  The v0.3.0 snapshot's ~17.8 ms for the esp32c3 was a measurement artifact
  (the bench timed from the serial reply, which its FTDI bridge holds up to
  16 ms); figures from before rig 0.4.0 aren't comparable.
- **The kernel driver doesn't change latency.** `sinput_hil.py --latency`
  times the same report on hidraw and evdev, under hid-generic and under the
  `sinput` driver: evdev adds 0.003–0.1 ms over hidraw, and the two drivers
  sit within ~0.1 ms of each other.
- **Latency is flat vs HID report size** (5–28 B) within a board. p99 is
  connection-interval jitter and swings run to run; p50 is the signal. The
  interval bounds *latency*, not paced *rate*: NimBLE sends several packets per
  connection event, and the esp32s3 paces **~403–412 Hz** clean. The esp32c3's
  ~63 Hz is its serial bridge, not BLE.
- **Unpaced `sendReport()` bursts overflow and drop silently** — at gap=0 only
  ~2% of a 500-report burst survives. Don't call `sendReport()` faster than you
  can transmit.
- **Feature Report off-by-one**: the last byte of `setFeatureReportLength()`
  doesn't round-trip (host reads back length−1 data + a trailing zero) — pinned
  as a strict xfail (`test_feature_full_length_roundtrips`).
- **Rig note**: the C3/S3 external USB-UART bridges drop a byte occasionally
  under the burst sweep — ~1 `--bench` run in 5 needed a retry (`SerialDev`
  retries `command()` once; CI retries a failed `--bench`). The functional
  suite is solid on all three.
