#!/usr/bin/env python3
"""TESTER role: fetch a release's firmware bundles from GitHub, for a host that doesn't build its own.

    tester/fetch_release.py                         # the latest release -> bundles/<tag>/
    tester/fetch_release.py --tag v0.17.0           # a given one
    tester/fetch_release.py --desktop               # the desktop builds, for a board on your desk -> bundles/<tag>-desktop/
    tester/fetch_release.py --board esp32dev        # list only that board's bundles (all are unpacked)

It downloads the release's firmware tarball and SHA256SUMS, checks the tarball against the sum, and unpacks it into
bundles/<tag>/ (gitignored), where tester/flash.py, the desktop suite's --bundle and HIL Desktop's Flash list find
it. Then it prints each bundle's path, board and profile. Python's standard library only, no gh or git: it runs on a
fresh Windows box. Set $GITHUB_TOKEN if the unauthenticated API rate limit (60 an hour) gets in the way: it goes to
api.github.com only, never to the download hosts.

An install is all or nothing: it unpacks next to the destination, then swaps it in, holding tester/flash.py's flash
lock so no flash reads a bundle mid-swap. The destination records which release it holds (.fetch_release.json), and
is reused only for that same repo and tag. A directory fetch_release didn't make is never deleted: pick another
--dest.

Without --desktop the bundles are the rig's own: they advertise as `HILpad <board>`, and the C3 and S3 ones talk on the
UART pins, not the chip's USB port. The desktop ones advertise as `HILdev <chip>-<end of address>` and have the C3 and S3
console on the chip's USB port. docs/desktop/firmware.md says which one a board needs and how to check it.
"""

import argparse
import hashlib
import json
import os
import pathlib
import shutil
import sys
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from flash import flash_lock  # noqa: E402  -- tester/, stdlib only

REPO = pathlib.Path(__file__).resolve().parent.parent
MARK = ".fetch_release.json"  # in the destination: the release it holds, written last
GITHUB_REPO = "LeeNX/ESP32-BLE-Gamepad-HIL"
ASSET_PREFIX = "esp32-ble-gamepad-hil-firmware-"
DESKTOP_ASSET_PREFIX = "esp32-ble-gamepad-hil-desktop-firmware-"
TOP = "firmware-bundles/"


def _request(url, accept):
    headers = {"Accept": accept, "User-Agent": "esp32-ble-gamepad-hil-fetch-release"}
    token = os.environ.get("GITHUB_TOKEN")
    # The token is for the API's rate limit: only to api.github.com over https, not to the asset URLs (github.com,
    # then a redirect to a storage host).
    u = urllib.parse.urlsplit(url)
    if token and u.scheme == "https" and u.hostname == "api.github.com":
        headers["Authorization"] = f"Bearer {token}"
    return urllib.request.Request(url, headers=headers)


def release(repo, tag):
    url = f"https://api.github.com/repos/{repo}/releases/" + (f"tags/{tag}" if tag else "latest")
    try:
        with urllib.request.urlopen(_request(url, "application/vnd.github+json"), timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        sys.exit(
            f"fetch_release: {url}: HTTP {e.code} {e.reason}"
            + (" (no such tag?)" if e.code == 404 else "")
        )


def download(url, dest):
    with (
        urllib.request.urlopen(_request(url, "application/octet-stream"), timeout=120) as r,
        open(dest, "wb") as f,
    ):
        shutil.copyfileobj(r, f)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def unpack(tarball, dest):
    """Unpack the tarball's firmware-bundles/ into dest, refusing any member that would land outside it."""
    dest = dest.resolve()
    with tarfile.open(tarball) as t:
        for m in t.getmembers():
            if not m.name.startswith(TOP) or m.name == TOP.rstrip("/"):
                continue
            if not (m.isfile() or m.isdir()):
                sys.exit(
                    f"fetch_release: {m.name}: not a plain file or directory, refusing the tarball"
                )
            target = (dest / m.name[len(TOP) :]).resolve()
            if target != dest and dest not in target.parents:
                sys.exit(f"fetch_release: {m.name}: outside the bundle dir, refusing the tarball")
            if m.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with t.extractfile(m) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)


def held(dest):
    """What fetch_release recorded in `dest` (a dict), {} if dest is empty or missing, None if dest is a directory
    fetch_release didn't make (or a file)."""
    if not dest.exists():
        return {}
    if not dest.is_dir():
        return None
    try:
        return json.loads((dest / MARK).read_text())
    except (OSError, ValueError):
        return {} if not any(dest.iterdir()) else None


def recover(dest):
    """Put back the previous tree an interrupted install left aside (`.<dest>.old-*`, see install()) when `dest`
    is missing: the newest one, if fetch_release made it. Under the flash lock, as install() swaps under it."""
    lock = flash_lock()
    try:
        if dest.exists():
            return
        olds = sorted(
            (p for p in dest.parent.glob(f".{dest.name}.old-*") if (p / MARK).is_file()),
            key=lambda p: p.stat().st_mtime,
        )
        if olds:
            olds[-1].rename(dest)
            print(
                f"fetch_release: put back {dest} from {olds[-1].name} (an install was cut short)",
                file=sys.stderr,
            )
    finally:
        os.close(lock)


def install(tarball, dest, mark, expect):
    """Unpack into a staging directory beside `dest`, record `mark` there, then swap it in for `dest` under the
    flash lock, if `dest` still holds what main() decided on (`expect`, as held() gave it). Failed or interrupted,
    `dest` is left as it was: the old tree is put back, and a staging directory is removed (or left with no MARK).
    A run killed between the two renames leaves the old tree aside; the next run's recover() puts it back."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    stage = pathlib.Path(tempfile.mkdtemp(prefix=f".{dest.name}.partial-", dir=dest.parent))
    try:
        unpack(tarball, stage)
        (stage / MARK).write_text(json.dumps(mark, indent=2) + "\n")
        # No flash between its checks and esptool's reads while the tree changes.
        lock = flash_lock()
        old = None
        try:
            if held(dest) != expect:
                sys.exit(
                    f"fetch_release: {dest} changed while this ran (another fetch, or files put there): "
                    "nothing replaced; run it again"
                )
            if dest.exists():
                old = dest.with_name(f".{dest.name}.old-{os.getpid()}")
                dest.rename(old)
            try:
                stage.rename(dest)
            except BaseException:
                if old:
                    old.rename(dest)
                    old = None
                raise
        finally:
            os.close(lock)
        if old:
            shutil.rmtree(old, ignore_errors=True)
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise


def bundles(root):
    for m in sorted(root.rglob("manifest.json")):
        info = json.loads(m.read_text())
        yield m.parent, info


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--tag", help="release tag (default: the latest release)")
    ap.add_argument(
        "--repo", default=GITHUB_REPO, help=f"GitHub owner/name (default {GITHUB_REPO})"
    )
    ap.add_argument(
        "--dest",
        type=pathlib.Path,
        help="unpack here (default: bundles/<tag>/, or <tag>-desktop/, in this checkout)",
    )
    ap.add_argument(
        "--desktop",
        action="store_true",
        help="the desktop builds (docs/desktop/firmware.md): named HILdev, C3 and S3 console on the chip's USB port",
    )
    ap.add_argument("--board", help="list only this board's bundles (esp32dev, esp32c3, esp32s3)")
    ap.add_argument(
        "--force", action="store_true", help="download and unpack again even if already there"
    )
    args = ap.parse_args()

    rel = release(args.repo, args.tag)
    tag = rel["tag_name"]
    assets = {a["name"]: a["browser_download_url"] for a in rel.get("assets", [])}
    name = f"{DESKTOP_ASSET_PREFIX if args.desktop else ASSET_PREFIX}{tag}.tar.gz"
    if args.desktop and name not in assets:
        sys.exit(
            f"fetch_release: release {tag} has no desktop firmware (releases after v0.18.0 do): build it with the "
            '"Desktop firmware" workflow or builder/build.sh --desktop (docs/desktop/firmware.md)'
        )
    if name not in assets or "SHA256SUMS" not in assets:
        sys.exit(f"fetch_release: release {tag} has no {name} and SHA256SUMS")
    dest = (args.dest or REPO / "bundles" / (f"{tag}-desktop" if args.desktop else tag)).absolute()
    recover(dest)
    have = held(dest)
    if have is None:
        sys.exit(
            f"fetch_release: {dest} is there and isn't one fetch_release made (no {MARK}): not touching it; "
            "remove it yourself or pick another --dest"
        )
    same = (have.get("repo"), have.get("tag"), have.get("asset")) == (args.repo, tag, name)

    if same and not args.force:
        print(f"{tag}: already in {dest} (--force to fetch again)", file=sys.stderr)
    elif have and not same and not args.force:
        sys.exit(
            f"fetch_release: {dest} holds {have.get('repo')} {have.get('asset')}, not {args.repo} {name}: "
            "--force to replace it, or pick another --dest"
        )
    else:
        with tempfile.TemporaryDirectory() as tmp:
            tmp = pathlib.Path(tmp)
            print(f"{tag}: downloading {name}", file=sys.stderr)
            download(assets["SHA256SUMS"], tmp / "SHA256SUMS")
            download(assets[name], tmp / name)
            sums = dict(
                reversed(line.split(None, 1))
                for line in (tmp / "SHA256SUMS").read_text().splitlines()
                if line.strip()
            )
            want = sums.get(name) or sums.get("*" + name)
            if not want:
                sys.exit(f"fetch_release: SHA256SUMS has no line for {name}")
            got = sha256(tmp / name)
            if got != want:
                sys.exit(f"fetch_release: {name}: sha256 {got}, SHA256SUMS says {want}")
            install(
                tmp / name,
                dest,
                {
                    "repo": args.repo,
                    "tag": tag,
                    "asset": name,
                    "sha256": got,
                    "release_id": rel.get("id"),
                },
                have,
            )
        print(f"{tag}: checked against SHA256SUMS, unpacked into {dest}", file=sys.stderr)

    for path, info in bundles(dest):
        board, profile = info.get("board", "?"), info.get("profile", "?")
        if args.board and board != args.board:
            continue
        try:
            shown = path.relative_to(pathlib.Path.cwd())
        except ValueError:
            shown = path
        print(f"{board:9} {profile:9} {shown}")


if __name__ == "__main__":
    main()
