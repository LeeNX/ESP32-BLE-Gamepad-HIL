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

- **2026-12-27**: the v0.18.0 release validation
  ([run 52121611506](https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/actions/runs/52121611506),
  rig `8d35b34`, ESP32-BLE-Gamepad `165dfb31`, 0.9.1 plus fixes, NimBLE-Arduino `~2.6.0`, which resolves to 2.6.1). All 3 boards x the 5 suite
  profiles (`default specials minimal maxbtn maxfeat`) on the reference rig
  **mimir-u26** (x86_64 Intel i5-3470T, Ubuntu 26.04.1, kernel 7.0.0-48, BlueZ
  5.85) with its **TP-Link UB500 USB dongle (Realtek RTL8761BU)**, the onboard
  Intel 8087:07da disabled. `sinput` isn't in the suite, so it has no row: the
  observer matrix and `sinput_hil.py --latency` cover it.
- **The snapshot before it** (2026-12-26, the v0.17.0 validation,
  [run 51905261479](https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/actions/runs/51905261479),
  rig `c0d7481`, the same library and NimBLE-Arduino 2.6.1).
- **The one before that** (2026-12-22, the v0.16.0 validation,
  [run 51148253646](https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/actions/runs/51148253646),
  rig `702e136`, the same library and NimBLE-Arduino 2.6.1).
- **Before that** (2026-12-17, the v0.15.0 validation,
  [run 50077609763](https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/actions/runs/50077609763),
  rig `6b0646b`, the same library; NimBLE-Arduino 2.6.0).
- **And before that** (2026-12-16, the v0.14.0 validation,
  [run 49868737529](https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/actions/runs/49868737529),
  rig `f8e5c79`, the same library and kernel). Library 0.9.1's hat
  layout grew the `default` descriptor from 102 to 131 B and `maxfeat`'s from 123
  to 125 B; the reports are the same size.
- **Earlier** (2026-12-05, the v0.13.0 validation,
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
esp32dev 48.75 ms). Button e2e p50 is **~7.6 ms** on the esp32dev (all five profiles; this run's
one-interval outlier is an axis row, below), **~8.4–8.9 ms** on the esp32c3 and **~7.5–7.6 ms** on the esp32s3 (Intel, 2026-11-11 bundles
with the older 102 B `default` and 123 B `maxfeat` descriptors, so the firmware
differs as well as the adapter: ~13.5,
~8.9–10.4 and ~4.6–4.7 ms). The esp32dev, ~9 ms behind the esp32s3 on the Intel,
roughly matches it on the dongle: that gap was the Intel adapter with a classic
ESP32, not the board. The dongle isn't a uniform win at the median: the
esp32s3's p50 is ~3 ms above its Intel figure. Its tail is much tighter
though: p99 **~7.8–9.5 ms** on all five profiles, against
~13.6–13.8 ms on the Intel, so few presses wait for a second interval. The esp32dev's p99 is
~14.6–14.8 ms on three profiles and 13.0 and 8.9 ms on `maxfeat` and `default` (Intel ~20.5–22.6); the esp32c3's
~12.4–17.9 ms just reaches the Intel's ~17.8–26.7.

**Against the 2026-12-26 snapshot:** same library, NimBLE-Arduino, kernel and BlueZ. The rig firmware changed: it
restarts advertising that stopped by itself, resends the advertising data every 5 s while advertising, and counts
live links. The numbers show no clear effect from that. The esp32dev's `maxbtn` button p50 is back at 7.6 ms (from
14.6, last run's outlier) and its `minimal` axis p50 is this run's outlier (7.7 to 14.8 ms, below). The other button
medians are within ~0.1 ms on the esp32dev and esp32s3 and ~0.4 ms on the esp32c3. Clean rates are ~2–8 Hz lower on
the esp32dev (204–214 Hz) and within ~5 Hz on the esp32s3 (371–382 Hz); the esp32c3 stays at 62.7. The p99 moved both
ways, as it does between runs: up on the esp32dev's `maxfeat` (7.8 to 13.0 ms), the esp32c3's `specials` (13.4 to
17.9) and the esp32s3's `default` (8.1 to 9.5); down on the esp32c3's `maxbtn` (14.9 to 12.6) and `minimal` (15.8 to
13.7) and the esp32s3's `maxfeat` (10.5 to 8.7).

**One-interval outliers.** Most runs have one row whose median sits a whole 7.5 ms interval high: the esp32dev
`minimal` **axis** p50 at 14.78 ms (mean 13.4, so most but not all of its 200 samples there) on 2026-12-27, the esp32dev
`maxbtn` button p50 at 14.61 ms (p99 14.75, so nearly all 200 samples there) on 2026-12-26, the esp32dev
`default` button p50 at 14.65 ms on 2026-12-17, the esp32dev **axis** p50 on `default`
and `maxfeat` (14.8 ms) on 2026-12-05, the esp32dev `default` button p50 (12.7 ms) on 2026-11-16, esp32dev
`specials` (axis) the run before, and esp32s3 `default` on the Intel. 2026-12-22 and 2026-12-16 had none. Treat it as
a run-level phase effect, not something about the profile. Latency still doesn't track report size (5–28 B) within
a board. Treat p50 as the signal.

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
interval (1000 ÷ interval, ~133 Hz at 7.5 ms). The esp32s3's 371–382 Hz
(389–398 Hz on the Intel) is well above it: NimBLE sends several notifications
per connection event, so the interval bounds latency, not paced rate. The
esp32dev's 204–214 Hz (221–226 Hz on the Intel) is above it too. The esp32c3
is unchanged at ~63 Hz, still set by its bridge.

**C3 / S3 `--bench` reliability:** the cheap external USB-UART bridges drop a
byte now and then under the burst sweep — ~1 run in 5 needed a retry (all
passed on the second attempt). `SerialDev.command()` now retries once, and CI
retries a failed `--bench` run. The functional (non-bench) suite is unaffected.
