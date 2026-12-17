#!/usr/bin/env bash
# TESTER role, unprivileged, optional: install sdl3probe (a headless SDL 3.4 build, LeeNX/sdl3-sinput-probe) for
# tester/sdl3_compare.py on Linux, and for the desktop tester's `-m sinput` lane on macOS. No sudo: it unpacks into
# ~/sdl3/sdl3-<SDL version>-<tag>/ and points ~/sdl3/current at it, where both find it with no option. Idempotent
# and quick when that release is already there, so test-matrix.sh runs it before an sinput lane.
#
#   tester/bootstrap-sdl3.sh            # the pinned release below
#   tester/bootstrap-sdl3.sh --check    # only say whether it is installed (exit 1 if not)
#
# The release tag and each tarball's sha256 are pinned here: a new probe release is a reviewed change to this file,
# not whatever GitHub serves today. Linux: the trixie tarball needs only libc/libm (glibc <= 2.41) and dlopens
# libudev; SDL's HIDAPI path also needs the hidraw udev rule from tester/bootstrap-sinput.sh. macOS: the universal
# tarball (arm64 + x86_64) links only its own libSDL3 and the system; curl leaves no quarantine flag on it, so
# Gatekeeper doesn't stop the unsigned build. Runs under macOS's bash 3.2: no associative arrays.
set -euo pipefail

SDL_VERSION=3.4.22
REPO=https://github.com/LeeNX/sdl3-sinput-probe
ROOT=${HIL_SDL3_ROOT:-$HOME/sdl3}

check=0
case ${1:-} in
  --check) check=1 ;;
  "") ;;
  -h | --help) sed -n '2,15p' "$0"; exit 0 ;;
  *) echo "unknown arg: $1" >&2; exit 2 ;;
esac

# Per OS (and on Linux per arch): the release, its tarball and that tarball's sha256. v0.3.0 added the macOS builds
# and a "power" event on each battery change SDL reports (v0.2.0 gave only the final.power / final.battery facts).
# v0.4.0-rc1 (a prerelease): SDL 3.4.22, and on Linux its "patched" build, where SDL's evdev backend drives the sinput
# driver's RGB/player LEDs and reads its battery (LeeNX/SDL sinput-evdev-sysfs-3.4; the release's plain trixie
# tarballs are the same SDL without it). macOS takes the plain release: there is no evdev there.
case $(uname -s)/$(uname -m) in
  Linux/x86_64)
    TAG=v0.4.0-rc1 arch=amd64 sha=7bb158d77184830d879a195211cc75f9c7e13f659513c4e18496d985efb3141c ;;
  Linux/aarch64 | Linux/arm64)
    TAG=v0.4.0-rc1 arch=arm64 sha=ce0b2daf53c984563478448399746ab98f42fe33b273377f2db877b58c3d4512 ;;
  Darwin/x86_64 | Darwin/arm64)
    TAG=v0.4.0-rc1 arch=universal sha=c079040a720ea81c305305054fff97bc87e287dee5547173f5eccc3399c19bea ;;
  *) echo "sdl3: no release build for $(uname -s) $(uname -m)" >&2; exit 2 ;;
esac
case $(uname -s) in
  Darwin) name="sdl3-$SDL_VERSION-macos-$arch.tar.gz" ;;
  *) name="sdl3-$SDL_VERSION-patched-trixie-$arch.tar.gz" ;;
esac
dir="$ROOT/sdl3-$SDL_VERSION-$TAG"
probe="$dir/bin/sdl3probe"
if [[ -x $probe && $(readlink "$ROOT/current" 2>/dev/null) == "$dir" ]]; then
  echo "sdl3: $TAG (SDL $SDL_VERSION) installed: $ROOT/current/bin/sdl3probe"
  exit 0
fi
((check)) && { echo "sdl3: $TAG not installed (tester/bootstrap-sdl3.sh)" >&2; exit 1; }

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
curl -fsSL --retry 3 -o "$tmp/$name" "$REPO/releases/download/$TAG/$name"
if command -v sha256sum >/dev/null; then sum=(sha256sum); else sum=(shasum -a 256); fi
echo "$sha  $tmp/$name" | "${sum[@]}" -c --quiet - || { echo "sdl3: $name sha256 mismatch" >&2; exit 1; }
mkdir -p "$tmp/x" "$ROOT"
tar -C "$tmp/x" -xzf "$tmp/$name"
"$tmp/x/sdl3-$SDL_VERSION/bin/sdl3probe" --json --wait 0 >/dev/null 2>&1 || [[ $? == 1 ]] \
  || { echo "sdl3: the unpacked sdl3probe doesn't run" >&2; exit 1; }
rm -rf "$dir"
mv "$tmp/x/sdl3-$SDL_VERSION" "$dir"
ln -sfn "$dir" "$ROOT/current"
echo "sdl3: installed $TAG (SDL $SDL_VERSION, $arch): $ROOT/current/bin/sdl3probe"
