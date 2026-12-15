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

- **2026-12-05**: the v0.13.0 release validation
  ([run 47522541794](https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/actions/runs/47522541794),
  rig `a17c0ad`, ESP32-BLE-Gamepad `281a883c`). All 3 boards x the 5 suite
  profiles (`default specials minimal maxbtn maxfeat`) on the reference rig
  **mimir-u26** (x86_64 Intel i5-3470T, Ubuntu 26.04.1, kernel 7.0.0-44, BlueZ
  5.85) with its **TP-Link UB500 USB dongle (Realtek RTL8761BU)**, the onboard
  Intel 8087:07da disabled. `sinput` isn't in the suite, so it has no row: the
  observer matrix and `sinput_hil.py --latency` cover it.
- **The snapshot before it** (2026-11-16, ESP32-BLE-Gamepad `f97085e`,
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
esp32dev 48.75 ms). Button e2e p50 is **~7.5–7.6 ms** on the esp32dev, **~8.6–8.9 ms**
on the esp32c3 and **~6.7–7.6 ms** on the esp32s3 (Intel, same bundles: ~13.5,
~8.9–10.4 and ~4.6–4.7 ms). The esp32dev, ~9 ms behind the esp32s3 on the Intel,
roughly matches it on the dongle: that gap was the Intel adapter with a classic
ESP32, not the board. The dongle isn't a uniform win at the median: the
esp32s3's p50 is ~2–3 ms above its Intel figure. Its tail is much tighter
though: p99 **~7.7 ms** on every profile, against ~13.6–13.8 ms on the Intel, so
nearly every press lands inside one interval. p99 is lower on every board than
on the Intel: esp32dev ~13.6–14.7 ms, 7.7 ms on `default` (Intel ~20.5–22.6), esp32c3 ~12.5–17.1 ms
(Intel ~17.8–26.7).

**Against the 2026-11-16 snapshot:** the medians are within ~0.2 ms, except
for the esp32s3 (`minimal`, `maxfeat` and `specials` p50 ~0.3–0.9 ms higher,
`maxbtn` ~0.6 ms lower). The esp32c3's p99 came down ~0.5–7 ms. The esp32s3's
clean rate fell from 403–412 Hz to 372–386 Hz. Between the two, the library
moved from `f97085e` to `281a883c` and the kernel from 7.0.0-43 to -44, so this
run alone can't say which caused it.

One outlier: about one interval on top of the usual time, on a different row
each run. Here it's the esp32dev **axis** p50 on `default` and `maxfeat`
(14.8 ms, against ~7.7 ms on its other profiles), while their button p50 is
normal. In the 2026-11-16 snapshot it was the esp32dev `default` button p50
(12.7 ms); the run before that had it on esp32dev `specials` (axis), and the
Intel snapshot on esp32s3 `default`. So treat it as a run-level phase effect,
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
interval (1000 ÷ interval, ~133 Hz at 7.5 ms). The esp32s3's 372–386 Hz
(389–398 Hz on the Intel) is well above it: NimBLE sends several notifications
per connection event, so the interval bounds latency, not paced rate. The
esp32dev's 221–225 Hz (221–226 Hz on the Intel) is above it too. The esp32c3
is unchanged at ~63 Hz, still set by its bridge.

**C3 / S3 `--bench` reliability:** the cheap external USB-UART bridges drop a
byte now and then under the burst sweep — ~1 run in 5 needed a retry (all
passed on the second attempt). `SerialDev.command()` now retries once, and CI
retries a failed `--bench` run. The functional (non-bench) suite is unaffected.
