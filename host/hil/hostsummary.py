"""The test target's header for a CI job summary: which host ran the BLE side, and on what.

    python3 host/hil/hostsummary.py results/ --target x64
    python3 host/hil/hostsummary.py results/arm64/ --target arm64

Reads <dir>/host-env.json (`python -m hil.sysinfo` on the host that was the BLE central: the rig for x64 and
bp32, the remote host for arm64) and prints a `# HIL <target>` heading (the job summary's title) with one line:
host name, arch, distro, kernel, BlueZ and the Bluetooth controller the tests used. With <dir>/remote-verdicts.md
(tester/remote-host-check.sh --results) it adds the per-board verdict lines of each profile run.

Prints the heading alone if host-env.json is missing (a rig commit that predates it, or a run that died before
sampling it). Always exits 0: the summary is post-only, the test reporter is the gate.
"""

import json
import sys
from pathlib import Path

try:
    from hil.mdanchor import heading
except ImportError:  # run as a script: host/hil itself is on sys.path, not host/
    from mdanchor import heading

# Bluetooth SIG company identifiers of the controllers seen on HIL hosts so far (hciconfig's Manufacturer).
_VENDORS = {
    2: "Intel",
    10: "Qualcomm",
    15: "Broadcom",
    29: "Qualcomm",
    70: "MediaTek",
    93: "Realtek",
    305: "Cypress (Broadcom)",  # the Raspberry Pi 3B+'s CYW43455
}


def host_line(env):
    s = (env or {}).get("static") or {}
    if not s:
        return ""
    a = s.get("adapter") or {}
    # BlueZ's controller name is its alias, which defaults to the host name: say nothing new, so leave it out then
    name = a.get("name") if a.get("name") not in (None, "", s.get("hostname")) else None
    mid = a.get("manufacturer_id")
    vendor = _VENDORS.get(mid) or (f"manufacturer {mid}" if mid is not None else None)
    ctrl = " ".join(x for x in (vendor, f"({name})" if name else None) if x) or "?"
    parts = [
        f"**{s.get('hostname') or '?'}**",
        s.get("arch") or "?",
        s.get("distro") or "?",
        f"kernel {s.get('kernel') or '?'}",
        f"BlueZ {s.get('bluez') or '?'}",
        f"controller {ctrl}" + (f" `{a['hci']}`" if a.get("hci") else ""),
    ]
    return " · ".join(parts)


def verdicts(path):
    """[(heading, [verdict lines])] from remote-verdicts.md, in file order."""
    out = []
    try:
        text = Path(path).read_text(errors="replace")
    except OSError:
        return out
    for ln in text.splitlines():
        if ln.startswith("## "):
            out.append((ln[3:].strip(), []))
        elif ln.strip() and out:
            out[-1][1].append(ln.strip())
    return out


def render(results, target):
    results = Path(results)
    try:
        env = json.loads((results / "host-env.json").read_text())
    except (OSError, ValueError):
        env = None
    lines = [heading(1, f"HIL {target}".rstrip(), anchor="summary"), ""]
    hl = host_line(env)
    lines += [f"BLE host: {hl}" if hl else "BLE host: unknown (no host-env.json)", ""]
    runs = verdicts(results / "remote-verdicts.md")
    if runs:
        lines += ["| run | board verdicts |", "|---|---|"]
        for head, vs in runs:
            cells = "<br>".join(
                ("✅ " if v.startswith("PASS") else "❌ ") + v.split(None, 1)[-1] for v in vs
            )
            lines.append(f"| `{head}` | {cells or '–'} |")
        lines.append("")
    return "\n".join(lines) + "\n"


def main(argv):
    args, target = list(argv), ""
    if "--target" in args:
        i = args.index("--target")
        if i + 1 >= len(args):
            print(__doc__, file=sys.stderr)
            return 2
        target = args[i + 1]
        del args[i : i + 2]
    if len(args) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    sys.stdout.write(render(args[0], target))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
