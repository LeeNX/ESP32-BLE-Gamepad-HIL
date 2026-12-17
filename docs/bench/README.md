# HIL benchmark snapshot

`tester/test.sh <bundle> --bench` runs `host/hil/bench.py`'s latency / throughput
sweep per flashed profile and drops a `results/bench-<board>-<profile>-*.json`;
`python -m hil.charts results/` turns the accumulated JSON into
[`bench-table.md`](bench-table.md) and three SVGs. This directory is a committed
snapshot of that output — refresh it after a meaningful firmware/library change:

```bash
# on the tester, after a full --bench sweep of every bundle:
python -m hil.charts results/
cp results/bench-table.md results/*.svg <this repo>/docs/bench/
```

## This snapshot

- **2026-12-17**: the v0.15.0 release validation
  ([run 50077609763](https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/actions/runs/50077609763),
  rig `6b0646b`, ESP32-BLE-Gamepad `165dfb31`, 0.9.1 plus fixes, NimBLE-Arduino now pinned to `~2.6.0`). All 3 boards x the 5 suite
  profiles (`default specials minimal maxbtn maxfeat`) on the reference rig
  **mimir-u26** (x86_64 Intel i5-3470T, Ubuntu 26.04.1, kernel 7.0.0-48, BlueZ
  5.85) with its **TP-Link UB500 USB dongle (Realtek RTL8761BU)**, the onboard
  Intel 8087:07da disabled. `sinput` isn't in the suite, so it has no row: the
  observer matrix and `sinput_hil.py --latency` cover it.
- **The snapshot before it** (2026-12-16, the v0.14.0 validation,
  [run 49868737529](https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/actions/runs/49868737529),
  rig `f8e5c79`, the same library and kernel). Library 0.9.1's hat
  layout grew the `default` descriptor from 102 to 131 B and `maxfeat`'s from 123
  to 125 B; the reports are the same size.
- **The one before that** (2026-12-05, the v0.13.0 validation,
  [run 47522541794](https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/actions/runs/47522541794),
  rig `a17c0ad`, ESP32-BLE-Gamepad `281a883c`, kernel 7.0.0-44).
  The 2026-11-16 snapshot (ESP32-BLE-Gamepad `f97085e`,
  [run 43869977278](https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/actions/runs/43869977278))
  was the first on the dongle. The **Intel figures quoted below** are from the
  2026-11-11 snapshot
  ([run 42984123196](https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/actions/runs/42984123196)),
  which ran the identical bundles on the same host, boards and serial adapters:
  the Bluetooth adapter was the only difference. The Intel wedged under
  parallel pairing, which is why it was swapped out.

| | |
|---|---|
| [`latency-vs-reportsize.svg`](latency-vs-reportsize.svg) | button latency (BLE-only + end-to-end p50) vs HID report size, per board |
| [`polling-rate.svg`](polling-rate.svg) | clean paced rate vs one report per connection interval, per profile/board |
| [`latency-distribution.svg`](latency-distribution.svg) | p50 / p90 / p99 spread per profile/board |

**Reading it:** every row ran solo (`links` 1) and dropped nothing, and all
three boards connect at 7.5 ms (8.75 ms on the Intel; the retired Pi gave the
esp32dev 48.75 ms). Button e2e p50 is **~7.6 ms** on the esp32dev (`default` is this run's
one-interval outlier, below), **~8.6–8.7 ms** on the esp32c3 and **~7.2–7.6 ms** on the esp32s3 (Intel, 2026-11-11 bundles
with the older 102 B `default` and 123 B `maxfeat` descriptors, so the firmware
differs as well as the adapter: ~13.5,
~8.9–10.4 and ~4.6–4.7 ms). The esp32dev, ~9 ms behind the esp32s3 on the Intel,
roughly matches it on the dongle: that gap was the Intel adapter with a classic
ESP32, not the board. The dongle isn't a uniform win at the median: the
esp32s3's p50 is ~2–3 ms above its Intel figure. Its tail is much tighter
though: p99 **~7.7–8.0 ms** on every profile, against ~13.6–13.8 ms on the Intel, so
nearly every press lands inside one interval. The esp32dev's p99 is
~12.8–14.7 ms (Intel ~20.5–22.6); the esp32c3's ~12.9–18.5 ms overlaps the
Intel's ~17.8–26.7.

**Against the 2026-12-16 snapshot:** same library, kernel and BlueZ; the firmware differs only in NimBLE-Arduino
being pinned to `~2.6.0`. Apart from the outlier below, the button medians are within ~0.2 ms, except the esp32s3's
`minimal` (6.8 to 7.6 ms) and `default` (7.6 to 7.2 ms): its low row moved from one to the other. The esp32s3's clean rates are ~7–12 Hz higher
(383–392 Hz); the other boards' are within ~4 Hz. The p99 moved both ways, as it does between runs: the esp32dev's
`specials` and `maxbtn` went back up to ~12.8–14.6 ms, the esp32c3's `maxbtn` and `default` rose ~2.5 ms and its
`minimal` came down 2.5 ms.

**One-interval outlier: esp32dev `default`.** Its button p50 is 14.65 ms, two 7.5 ms intervals, with nearly all
200 samples there (min 6.8, p90 14.7) and its axis p50 at 14.8 ms; the other esp32dev rows sit at ~7.6 ms. The
2026-12-16 run had no such row; earlier runs each had one: the esp32dev **axis** p50 on `default` and `maxfeat`
(14.8 ms) on 2026-12-05, the esp32dev `default` button p50 (12.7 ms) on 2026-11-16, esp32dev `specials` (axis) the
run before, and esp32s3 `default` on the Intel. Treat it as a run-level phase effect, not something about the
profile. Latency still doesn't track report size (5–28 B) within a board. Treat p50 as the signal.

**Not comparable with earlier snapshots.** Until rig 0.4.0 the bench timed from
the firmware's serial reply, after a blocking `tcdrain`, and the esp32c3's FTDI
bridge holds that reply up to 16 ms: the v0.3.0 snapshot's ~17.8 ms for the
esp32c3 was mostly the bridge. Timed from the write it's ~8–9 ms. Why it's
still ~1.5–2 ms behind the esp32s3 on the same interval (~4–6 ms on the Intel)
isn't settled: the same board
times at ~4.7 ms under `sinput_hil.py --latency` (the `sinput` profile, which
streams reports continuously). The esp32c3's **~63 Hz clean rate** is set by
its serial bridge, not BLE: paced commands wait for their replies (~16 ms PING
round trip, against ~1.6–3.6 ms on the CH340 boards; ~2.6–3.9 ms on the Pi).

**Clean rate vs the interval:** the red bar is one report per connection
interval (1000 ÷ interval, ~133 Hz at 7.5 ms). The esp32s3's 383–392 Hz
(389–398 Hz on the Intel) is well above it: NimBLE sends several notifications
per connection event, so the interval bounds latency, not paced rate. The
esp32dev's 219–224 Hz (221–226 Hz on the Intel) is above it too. The esp32c3
is unchanged at ~63 Hz, still set by its bridge.

**C3 / S3 `--bench` reliability:** the cheap external USB-UART bridges drop a
byte now and then under the burst sweep — ~1 run in 5 needed a retry (all
passed on the second attempt). `SerialDev.command()` now retries once, and CI
retries a failed `--bench` run. The functional (non-bench) suite is unaffected.
