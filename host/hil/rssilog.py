"""Signal strength over a run, both ways.

- The host hearing the board: the board's advertising RSSI on the host's adapter (BlueZ Device1.RSSI), just before
  each connect and once it advertises again after a disconnect (up to 5 s, else "not heard") -- the only times a
  board advertises. bluetooth.BtCtl records it
  through `bluetooth.rssi_recorder` (set by conftest.py and tester/remote-host-check.sh) into
  results/rssi-<board>-<profile>.csv.
- The board hearing the host: the connected link's RSSI from hil_runner's `STATS?` rssi=, in the rssi column of
  results/mcu-<board>-<profile>.csv (hil/mcustats.py samples it before every test).

Both are coarse trends, not measurements: BlueZ publishes a new advertising RSSI only when it moves by 8 dB or more,
and the two radios and antennas differ. A board well below the others (the rig's esp32c3 read ~30 dB under the
esp32dev and esp32s3 from the same host) is the one to expect failed connects from.

    python3 host/hil/rssilog.py results/      # Markdown for the job summary (nothing if no data)
"""

import csv
import statistics
import sys
import time
from pathlib import Path

try:
    from hil.mdanchor import heading
except ImportError:  # run as a script: host/hil itself is on sys.path, not host/
    from mdanchor import heading

FIELDS = (
    "wall",  # host time.time()
    "board",
    "profile",
    "phase",  # pre-connect | post-disconnect
    "mac",
    "adapter",  # the host adapter's BD address
    "rssi",  # dBm; empty = not heard within the wait (not advertising, or out of range)
)

# Weakest reading below this gets a warning mark: on the rig, a board at -85 dBm failed reconnects in 5 of 6
# sessions where boards at -46 and -53 dBm failed none and 2 (Pi 4 at 3 m, 2026-12-03).
WEAK_DBM = -80


class RssiLog:
    """Appends one row per reading to a CSV. Callable as bluetooth.rssi_recorder(phase, mac, dbm). Never raises:
    it's diagnostics."""

    def __init__(self, path, board, profile, adapter=""):
        self.path = Path(path)
        self.board = board
        self.profile = profile
        self.adapter = adapter

    def __call__(self, phase, mac, dbm):
        row = {
            "wall": f"{time.time():.3f}",
            "board": self.board,
            "profile": self.profile,
            "phase": phase,
            "mac": mac,
            "adapter": self.adapter,
            "rssi": "" if dbm is None else dbm,
        }
        try:
            new = not self.path.exists()
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", newline="") as f:
                w = csv.DictWriter(f, fieldnames=FIELDS)
                if new:
                    w.writeheader()
                w.writerow(row)
        except OSError:
            pass


# --- job summary ---------------------------------------------------------------------------------------


def _rows(results, pattern):
    out = {}
    for path in sorted(Path(results).glob(pattern)):
        try:
            with path.open(newline="") as f:
                for r in csv.DictReader(f):
                    out.setdefault((r.get("board", "?"), r.get("profile", "?")), []).append(r)
        except OSError:
            continue
    return out


def _dbm(rows, phase=None):
    out = []
    for r in rows:
        if phase and r.get("phase") != phase:
            continue
        try:
            out.append(int(r.get("rssi") or ""))
        except ValueError:
            continue
    return out


def _cell(xs, missed=0):
    """median (weakest), n -- plus how many readings found nothing."""
    if not xs:
        return f"– ({missed} not heard)" if missed else "–"
    weak = " ⚠️" if min(xs) < WEAK_DBM else ""
    cell = f"{statistics.median(xs):.0f} ({min(xs)}){weak}, n={len(xs)}"
    return cell + (f", {missed} not heard" if missed else "")


def render(results):
    adv = _rows(results, "rssi-*.csv")
    link = {k: _dbm(v) for k, v in _rows(results, "mcu-*.csv").items()}
    link = {k: v for k, v in link.items() if v}
    keys = sorted(set(adv) | set(link))
    if not keys:
        return ""
    out = [
        heading(3, "Signal strength"),
        "",
        "dBm as median (weakest), n readings; ⚠️ = a reading below"
        f" {WEAK_DBM} dBm, where failed connects and reconnects start.",
        "Host hears board: the board's advertising on the host adapter (BlueZ), just before a connect and once it"
        " advertises again after a disconnect (up to 5 s). Board hears host: the connected link, from `STATS?` before"
        " every test.",
        "Coarse: BlueZ only republishes an advertising RSSI that moved by 8 dB or more.",
        "",
        "| board | profile | host hears board, before connect | after disconnect | board hears host, connected |",
        "|---|---|---|---|---|",
    ]
    for key in keys:
        rows = adv.get(key, [])
        cells = []
        for phase in ("pre-connect", "post-disconnect"):
            xs = _dbm(rows, phase)
            missed = sum(1 for r in rows if r.get("phase") == phase and not r.get("rssi"))
            cells.append(_cell(xs, missed))
        cells.append(_cell(link.get(key, [])))
        out.append(f"| {key[0]} | {key[1]} | " + " | ".join(cells) + " |")
    return "\n".join(out) + "\n"


def main(argv):
    if len(argv) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    sys.stdout.write(render(argv[0]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
