"""The run lock on macOS and Linux: flock, handed on to a child through pass_fds."""

import fcntl


def lock(f):
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def lock_child_kwargs(f):
    # The child holds the lock too: if the parent is killed and the child isn't, no next start runs alongside it.
    return {"pass_fds": (f.fileno(),)}
