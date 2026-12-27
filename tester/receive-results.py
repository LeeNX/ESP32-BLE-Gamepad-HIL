#!/usr/bin/env python3
"""TESTER role: take a desktop host's results as a tar stream on stdin, for a key pinned to it on the results host.

The copy target's ssh key line runs this in place of rrsync, for a host with no rsync (Windows):

    command="/usr/bin/python3 /opt/hil/receive-results.py /srv/hil-results/<account>",restrict ssh-ed25519 AAAA...

desktop/unattended.py's tar shipping (hostos.ship_method "tar") then runs `ssh <host> hil-receive 1 <host id>` with a
tar stream of one run directory, or of runs.jsonl, on stdin; `hil-receive 1 <host id> probe` only checks the
folder takes a write. ssh hands that command line over as $SSH_ORIGINAL_COMMAND; this script reads nothing else
from the client.

What it allows is what rrsync -wo -no-del allowed: write into ROOT/<host id>/ and nothing else. Plain files and
directories only (no links, devices or other members), relative names with no `..`, nothing through a symlink
already on disk, no reads back, no deletes. A file sent again replaces the old one (runs.jsonl is sent whole each
time), through a temporary file and a rename, so a cut stream never leaves half a file. Times are kept, as rsync -t
kept them. Modes, owners and groups from the client are not: the files get this account's umask and the folder's
default ACL, as rsync -rlt left them.

Exit 0 and "ok <files> files <bytes> bytes" on stdout; 2 with the reason on stderr for a refused request or a
refused member (members before it stay written: a re-send replaces them).

    ROOT/<host id> is made if missing; ROOT must exist.
    receive-results.py ROOT --self-check   # parse a request from $SSH_ORIGINAL_COMMAND and say what it would do
"""

import os
import pathlib
import re
import stat
import sys
import tarfile
import tempfile

PROTOCOL = "1"
HOST_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
MAX_BYTES = 512 << 20  # one stream: a run directory is a few MB; this only bounds a runaway sender
MAX_MEMBERS = 20000
MAX_DEPTH = 8
# The mode a plain open() would give a new file: mkstemp makes them 0600, and on a folder with a default ACL the
# group bits are the ACL's mask, so a 0600 file would shut out the folder's read-only readers.
UMASK = os.umask(0)
os.umask(UMASK)
FILE_MODE = 0o666 & ~UMASK


class Refused(Exception):
    pass


def parse_request(cmd):
    """(host id, probe?) from the client's command line, `hil-receive 1 <host id> [probe]`."""
    words = (cmd or "").split()
    if len(words) not in (3, 4) or words[0] != "hil-receive":
        raise Refused(f"not a hil-receive request: {cmd!r}")
    if words[1] != PROTOCOL:
        raise Refused(f"protocol {words[1]!r}: this end speaks {PROTOCOL}")
    if not HOST_ID.fullmatch(words[2]) or words[2] in (".", ".."):
        raise Refused(f"host id {words[2]!r}: letters, digits, . _ - only")
    if len(words) == 4 and words[3] != "probe":
        raise Refused(f"unknown option {words[3]!r}")
    return words[2], len(words) == 4


def _parts(name):
    """The member's path as a list of safe components, or Refused."""
    if not name or name.startswith(("/", "\\")) or "\\" in name or ":" in name.split("/")[0]:
        raise Refused(f"{name!r}: not a relative path")
    parts = [p for p in name.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise Refused(f"{name!r}: not a path inside the folder")
    if len(parts) > MAX_DEPTH:
        raise Refused(f"{name!r}: deeper than {MAX_DEPTH}")
    if any(p.startswith(".") and p.endswith(".partial") for p in parts):
        raise Refused(f"{name!r}: a name this end uses for its own temporary files")
    return parts


def _real_dir(base, parts):
    """base/parts[0]/.../parts[-1] as a directory, made where missing, every component a real directory (no symlink
    on the way, whoever put it there)."""
    d = base
    for p in parts:
        d = d / p
        try:
            st = os.lstat(d)
        except FileNotFoundError:
            os.mkdir(d)
            continue
        if not stat.S_ISDIR(st.st_mode):
            raise Refused(f"{d.relative_to(base)}: is there and isn't a directory")
    return d


def receive(root, host_id, stream):
    """Unpack `stream` (a tar stream) into root/host_id. Returns (files, bytes)."""
    root = pathlib.Path(root)
    if not root.is_dir():
        raise Refused(f"{root}: no such folder on this end")
    base = _real_dir(root, [host_id])
    files = total = members = 0
    with tarfile.open(fileobj=stream, mode="r|*") as t:
        for m in t:
            members += 1
            if members > MAX_MEMBERS:
                raise Refused(f"more than {MAX_MEMBERS} members")
            parts = _parts(m.name)
            if m.isdir():
                _real_dir(base, parts)
                continue
            if not m.isreg():
                raise Refused(f"{m.name!r}: not a plain file or directory")
            total += m.size
            if total > MAX_BYTES:
                raise Refused(f"more than {MAX_BYTES >> 20} MiB in one stream")
            d = _real_dir(base, parts[:-1])
            dest = d / parts[-1]
            try:
                st = os.lstat(dest)
                if not stat.S_ISREG(st.st_mode):
                    raise Refused(f"{m.name!r}: is there and isn't a plain file")
            except FileNotFoundError:
                pass
            fd, tmp = tempfile.mkstemp(prefix=f".{parts[-1]}.", suffix=".partial", dir=d)
            try:
                with os.fdopen(fd, "wb") as out, t.extractfile(m) as src:
                    left = m.size
                    while left:
                        chunk = src.read(min(left, 1 << 20))
                        if not chunk:
                            raise Refused(f"{m.name!r}: the stream ended inside it")
                        out.write(chunk)
                        left -= len(chunk)
                os.chmod(tmp, FILE_MODE)
                os.utime(tmp, (m.mtime, m.mtime))
                os.replace(tmp, dest)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
            files += 1
    return files, total


def probe(root, host_id):
    """Refused unless root/host_id is (or can be made) a directory this account can write."""
    root = pathlib.Path(root)
    if not root.is_dir():
        raise Refused(f"{root}: no such folder on this end")
    d = _real_dir(root, [host_id])
    if not os.access(d, os.W_OK | os.X_OK):
        raise Refused(f"{host_id}: not writable here")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv or len(argv) > 2 or (len(argv) == 2 and argv[1] != "--self-check"):
        print(__doc__.split("\n\n")[0], file=sys.stderr)
        print("usage: receive-results.py ROOT [--self-check]", file=sys.stderr)
        return 2
    root = argv[0]
    try:
        host_id, is_probe = parse_request(os.environ.get("SSH_ORIGINAL_COMMAND"))
        if len(argv) == 2:
            print(f"would {'probe' if is_probe else 'receive into'} {pathlib.Path(root) / host_id}")
            return 0
        if is_probe:
            probe(root, host_id)
            print("ok")
            return 0
        files, total = receive(root, host_id, sys.stdin.buffer)
    except (Refused, tarfile.TarError, OSError) as e:
        print(f"receive-results: {e}", file=sys.stderr)
        return 2
    print(f"ok {files} files {total} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
