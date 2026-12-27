#!/usr/bin/env python3
"""TESTER role: fetch a release's firmware bundles from GitHub, for a host that doesn't build its own.

    tester/fetch_release.py                         # the latest release -> bundles/<tag>/
    tester/fetch_release.py --tag v0.17.0           # a given one
    tester/fetch_release.py --board esp32dev        # list only that board's bundles (all are unpacked)

It downloads the release's firmware tarball and SHA256SUMS, checks the tarball against the sum, and unpacks it into
bundles/<tag>/ (gitignored), where tester/flash.py, the desktop suite's --bundle and HIL Desktop's Flash list find
it. Then it prints each bundle's path, board and profile. Python's standard library only, no gh or git: it runs on a
fresh Windows box. Set $GITHUB_TOKEN if the unauthenticated API rate limit (60 an hour) gets in the way.

A release bundle is a rig build: it advertises as `HILpad <board>`, and its C3 and S3 builds talk on the UART pins,
not the USB-C port. On a desk board, rename it after flashing (`NAME HILwin esp32dev` on the serial console: kept
in NVS) so it isn't taken for a rig board; a C3 or S3 on its USB-C port needs a USB-console build of your own
(docs/desktop/hardware.md).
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
import urllib.request

REPO = pathlib.Path(__file__).resolve().parent.parent
GITHUB_REPO = "LeeNX/ESP32-BLE-Gamepad-HIL"
ASSET_PREFIX = "esp32-ble-gamepad-hil-firmware-"
TOP = "firmware-bundles/"


def _request(url, accept):
    headers = {"Accept": accept, "User-Agent": "esp32-ble-gamepad-hil-fetch-release"}
    token = os.environ.get("GITHUB_TOKEN")
    if token:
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


def bundles(root):
    for m in sorted(root.rglob("manifest.json")):
        info = json.loads(m.read_text())
        yield m.parent, info.get("board", "?"), info.get("profile", "?")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--tag", help="release tag (default: the latest release)")
    ap.add_argument(
        "--repo", default=GITHUB_REPO, help=f"GitHub owner/name (default {GITHUB_REPO})"
    )
    ap.add_argument(
        "--dest", type=pathlib.Path, help="unpack here (default: bundles/<tag>/ in this checkout)"
    )
    ap.add_argument("--board", help="list only this board's bundles (esp32dev, esp32c3, esp32s3)")
    ap.add_argument(
        "--force", action="store_true", help="download and unpack again even if already there"
    )
    args = ap.parse_args()

    rel = release(args.repo, args.tag)
    tag = rel["tag_name"]
    assets = {a["name"]: a["browser_download_url"] for a in rel.get("assets", [])}
    name = f"{ASSET_PREFIX}{tag}.tar.gz"
    if name not in assets or "SHA256SUMS" not in assets:
        sys.exit(f"fetch_release: release {tag} has no {name} and SHA256SUMS")
    dest = args.dest or REPO / "bundles" / tag

    if dest.exists() and any(dest.rglob("manifest.json")) and not args.force:
        print(f"{tag}: already in {dest} (--force to fetch again)", file=sys.stderr)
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
            if dest.exists():
                shutil.rmtree(dest)
            unpack(tmp / name, dest)
        print(f"{tag}: checked against SHA256SUMS, unpacked into {dest}", file=sys.stderr)

    for path, board, profile in bundles(dest):
        if args.board and board != args.board:
            continue
        try:
            shown = path.relative_to(pathlib.Path.cwd())
        except ValueError:
            shown = path
        print(f"{board:9} {profile:9} {shown}")


if __name__ == "__main__":
    main()
