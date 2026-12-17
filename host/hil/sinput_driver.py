"""The BLE SInput HID device (2E8A:10C6) on the tester and which kernel driver holds it: hid-generic, or the
LeeNX/linux-hid-sinput driver (`sinput`), switched through the root-owned wrapper tester/bootstrap-sinput.sh
installs (`sudo -n hil-sinput-driver load|unload|...`). Shared by tester/sinput_hil.py and tester/sdl3_compare.py.
"""

import glob
import os
import subprocess
import time

from hil.hidraw import hid_seq


def driver_ctl(action):
    """`hil-sinput-driver <action>` -> (ok, output)."""
    p = subprocess.run(
        ["sudo", "-n", "hil-sinput-driver", action], capture_output=True, text=True, timeout=60
    )
    return p.returncode == 0, (p.stdout + p.stderr).strip()


def hid_dev():
    """sysfs HID device dir of the (single) BLE SInput device, or None. The newest one, should bluetoothd have left
    a stale one behind (see hil.hidraw.stale_hid_devices): by HID sequence number, not by name, which sorts wrong
    once the hex sequence gains a digit."""
    devs = glob.glob("/sys/bus/hid/devices/0005:2E8A:10C6.*")
    return max(devs, key=hid_seq) if devs else None


def bound_driver():
    d = hid_dev()
    if not d or not os.path.exists(f"{d}/driver"):
        return None
    return os.path.basename(os.path.realpath(f"{d}/driver"))


def wait_driver(name, timeout=10):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if bound_driver() == name:
            return True
        time.sleep(0.2)
    return False


def module_loaded():
    return os.path.isdir("/sys/module/sinput")


def module_autoloads(alias_file=None):
    """The running kernel has the sinput module and udev loads it for a Bluetooth SInput device (modules.alias)."""
    alias_file = alias_file or f"/lib/modules/{os.uname().release}/modules.alias"
    try:
        with open(alias_file) as f:
            return any(
                line.startswith("alias hid:b0005g*v00002E8Ap000010C6 ")
                and line.split()[-1] == "sinput"
                for line in f
            )
    except OSError:
        return False


def settle_driver(loaded_timeout=2.0, autoload_timeout=10.0):
    """Wait for linux-hid-sinput to take the SInput device, when it is going to. It binds a few seconds after
    hid-generic when udev has to load the module first (at once when it is already loaded), recreates the hidraw
    node as it does, and sends the SInput FEATURES command -- which a library with report-on-open answers with
    reports about 300 ms and 1.5 s later. -> the bound driver's name (None if no device)."""
    if bound_driver() == "sinput":
        return "sinput"
    if module_loaded():
        wait_driver("sinput", loaded_timeout)
    elif module_autoloads():
        wait_driver("sinput", autoload_timeout)
    return bound_driver()
