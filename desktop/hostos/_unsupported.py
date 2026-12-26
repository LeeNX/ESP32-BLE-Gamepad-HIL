"""What a host without its own way to do something gets: None or False, and a line saying so where a person reads
it (pair-assist's options)."""


def _say(what):
    print(f"  ({what} isn't done on this OS yet: do it in the OS's Bluetooth settings)")


def bluetooth_on():
    return None


def connect(name):
    return None


def hid_entries(addr):
    return None


def hid_paths(addr):
    return None


def bt_stack_rss_kb():
    return None


def paired(name):
    return False


def reconnect(name, addr=None):
    _say("--reconnect")
    return False


def forget(name, d):
    _say("--forget")
    return False


def auto_pair(name, d, timeout=60.0):
    _say("--auto")
    return False
