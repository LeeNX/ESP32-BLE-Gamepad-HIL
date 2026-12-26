"""What a desktop run saw, kept as data -- not only pass/fail.

A test or fixture calls `OBS.add("sdl.joysticks", 0)` (or the `observe` fixture) for anything worth comparing
across hosts: what SDL enumerates, what GATT returns, which hint was in force. It records before it skips, so a
skip still says what the host showed. With --observations=<path> (or $HIL_OBSERVATIONS) the session ends by
writing one JSON file:

    {"schema": 1, "written": <UTC>, "host": {...}, "board": {...},
     "observations": {key: value}, "outcomes": {nodeid: {"outcome": ..., "reason": ...}}}

`host` is host_facts(): OS and version, machine model, Bluetooth controller, Python and the input libraries'
versions. A test adds a library it ran outside this process with `OBS.lib(...)`: tests/test_sinput.py records the
SDL3 of its sdl3probe (`sdl3`) and the probe's release (`sdl3probe`). No user names or addresses. The file
sits beside junit.xml; unattended.py ships both (see its docstring).
"""

import datetime
import importlib.metadata
import json
import platform
import subprocess
import sys

SCHEMA = 1


class Observations:
    def __init__(self):
        self.board = {}
        self.values = {}
        self.outcomes = {}
        self.libs = {}  # versions a test learned at run time, merged into host["libs"]

    def add(self, key, value):
        self.values[key] = value

    def lib(self, name, version):
        """A library this run used that host_facts() can't see from here (a separate binary): `version` None
        leaves it out."""
        if version:
            self.libs[name] = str(version)

    def outcome(self, nodeid, outcome, reason=""):
        self.outcomes[nodeid] = {"outcome": outcome, **({"reason": reason} if reason else {})}

    def write(self, path):
        doc = {
            "schema": SCHEMA,
            "written": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "host": host_facts(self.libs),
            "board": self.board,
            "observations": self.values,
            "outcomes": self.outcomes,
        }
        with open(path, "w") as f:
            json.dump(doc, f, indent=2, sort_keys=True, default=str)
            f.write("\n")


OBS = Observations()


def _run(cmd, timeout=20):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 else None


def _versions():
    out = {"python": platform.python_version()}
    for dist in ("pygame-ce", "pygame", "hidapi", "bleak", "pyserial", "pytest"):
        try:
            out[dist] = importlib.metadata.version(dist)
        except importlib.metadata.PackageNotFoundError:
            pass
    # Only if a test loaded it: importing it here would set up SDL for nothing.
    if "pygame" in sys.modules:
        out["sdl"] = ".".join(map(str, sys.modules["pygame"].get_sdl_version()))
    return out


def _mac_bluetooth():
    raw = _run(["system_profiler", "SPBluetoothDataType", "-json"])
    if not raw:
        return {}
    try:
        ctl = json.loads(raw)["SPBluetoothDataType"][0].get("controller_properties", {})
    except (ValueError, LookupError, AttributeError):
        return {}
    keep = (
        "controller_chipset",
        "controller_firmwareVersion",
        "controller_productID",
        "controller_vendorID",
        "controller_transport",
        "controller_supportedServices",
    )
    return {k.removeprefix("controller_"): ctl[k] for k in keep if k in ctl}


def host_facts(extra_libs=None):
    facts = {
        "system": platform.system(),
        "machine": platform.machine(),
        "libs": {**_versions(), **(extra_libs or {})},
    }
    if sys.platform == "darwin":
        facts["os"] = f"macOS {platform.mac_ver()[0]}"
        build = _run(["sw_vers", "-buildVersion"])
        if build:
            facts["os_build"] = build.strip()
        model = _run(["sysctl", "-n", "hw.model"])
        if model:
            facts["model"] = model.strip()
        facts["bluetooth"] = _mac_bluetooth()
    elif sys.platform == "win32":
        rel, ver, _, _ = platform.win32_ver()
        facts["os"] = f"Windows {rel} {ver}"
    else:
        facts["os"] = f"{platform.system()} {platform.release()}"
    return facts
