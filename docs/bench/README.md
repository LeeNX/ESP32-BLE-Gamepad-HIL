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

- **2026-12-16**: the v0.14.0 release validation
  ([run 49868737529](https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/actions/runs/49868737529),
  rig `f8e5c79`, ESP32-BLE-Gamepad `165dfb31`, 0.9.1 plus fixes). All 3 boards x the 5 suite
  profiles (`default specials minimal maxbtn maxfeat`) on the reference rig
  **mimir-u26** (x86_64 Intel i5-3470T, Ubuntu 26.04.1, kernel 7.0.0-48, BlueZ
  5.85) with its **TP-Link UB500 USB dongle (Realtek RTL8761BU)**, the onboard
  Intel 8087:07da disabled. `sinput` isn't in the suite, so it has no row: the
  observer matrix and `sinput_hil.py --latency` cover it. Library 0.9.1's hat
  layout grew the `default` descriptor from 102 to 131 B and `maxfeat`'s from 123
  to 125 B; the reports are the same size.
- **The snapshot before it** (2026-12-05, the v0.13.0 validation,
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
esp32dev 48.75 ms). Button e2e p50 is **~7.5–7.6 ms** on the esp32dev, **~8.4–8.8 ms**
on the esp32c3 and **~6.8–7.6 ms** on the esp32s3 (Intel, 2026-11-11 bundles
with the older 102 B `default` and 123 B `maxfeat` descriptors, so the firmware
differs as well as the adapter: ~13.5,
~8.9–10.4 and ~4.6–4.7 ms). The esp32dev, ~9 ms behind the esp32s3 on the Intel,
roughly matches it on the dongle: that gap was the Intel adapter with a classic
ESP32, not the board. The dongle isn't a uniform win at the median: the
esp32s3's p50 is ~2–3 ms above its Intel figure. Its tail is much tighter
though: p99 **~7.7–7.9 ms** on every profile, against ~13.6–13.8 ms on the Intel, so
nearly every press lands inside one interval. The esp32dev's p99 is
~7.7–14.7 ms (Intel ~20.5–22.6); the esp32c3's ~12.4–18.5 ms overlaps the
Intel's ~17.8–26.7.

**Against the 2026-12-05 snapshot:** the medians are within ~0.1 ms, except
the esp32c3's `specials` and `maxfeat` (~0.2–0.4 ms lower) and the esp32s3 row
that sits ~0.8 ms below the others, which moved from `maxbtn` to `minimal`.
Clean rates are within ~4 Hz, except the esp32dev's `specials` (224.9 to
219.4 Hz) and the esp32s3's `minimal` (385.9 to 381.7 Hz). The p99 moved both
ways: the esp32dev's
`specials` and `maxbtn` came down from ~13.6 ms to ~7.8–8.6 ms, and the
esp32c3's `minimal` went up from 12.5 to 17.4 ms while its `specials` and
`default` came down ~3 ms. The library (`281a883c` to `165dfb31`) and the kernel
(7.0.0-44 to -48) both changed, and one run can't separate them.

**No one-interval outlier this run.** Earlier runs each had one row about one
interval above the usual time: the esp32dev **axis** p50 on `default` and
`maxfeat` (14.8 ms) on 2026-12-05, the esp32dev `default` button p50 (12.7 ms)
on 2026-11-16, esp32dev `specials` (axis) the run before, and esp32s3
`default` on the Intel. Here every axis p50 is within ~0.9 ms of the board's
button p50. Treat it as a run-level phase effect,
not something about the profile. Latency still doesn't track report size
(5–28 B) within a board. Treat p50 as the signal.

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
interval (1000 ÷ interval, ~133 Hz at 7.5 ms). The esp32s3's 372–383 Hz
(389–398 Hz on the Intel) is well above it: NimBLE sends several notifications
per connection event, so the interval bounds latency, not paced rate. The
esp32dev's 219–224 Hz (221–226 Hz on the Intel) is above it too. The esp32c3
is unchanged at ~63 Hz, still set by its bridge.

**C3 / S3 `--bench` reliability:** the cheap external USB-UART bridges drop a
byte now and then under the burst sweep — ~1 run in 5 needed a retry (all
passed on the second attempt). `SerialDev.command()` now retries once, and CI
retries a failed `--bench` run. The functional (non-bench) suite is unaffected.
