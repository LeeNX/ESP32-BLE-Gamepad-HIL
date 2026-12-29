"""Any other OS (Linux: CI's collect job imports desktop/ there). The Linux rig has its own suite in host/; this is
only so desktop/ imports and its fixtures collect."""

import asyncio
import sys

from ._posix import lock, lock_child_kwargs  # noqa: F401 -- part of this module's API
from ._unsupported import (  # noqa: F401
    auto_pair,
    bluetooth_on,
    bt_stack_rss_kb,
    connect,
    forget,
    hid_entries,
    hid_paths,
    paired,
    reconnect,
)

NAME = sys.platform
MACHINE = "this computer"
CAN_AUTO_PAIR = CAN_FORGET = False
SHIP_METHOD = "rsync"


def idle_seconds():
    return None


class _Nothing:
    def stop(self):
        pass


def share_hid():
    return True  # hidapi always shares here


def keep_awake():
    return _Nothing()


def run_ble(coro):
    return asyncio.run(coro)
