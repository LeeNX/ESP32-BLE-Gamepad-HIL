#!/usr/bin/env bash
# BUILDER role: compile hil_runner against the library under test and produce
# flashable firmware bundles (see builder/make_bundle.py). Optionally rsync them
# to the tester.
#
#   builder/build.sh                                   # config defaults
#   LIB_REF=some-branch builder/build.sh               # check the library out first
#   builder/build.sh --boards "esp32dev" --profiles "default specials"
#   PUSH=1 builder/build.sh                            # also rsync bundles to [tester].ssh_host
#   builder/build.sh --desktop --boards "esp32c3"       # for a desk board: console on a C3's or S3's own USB port,
#                                                      # named "HILdev c3-<end of its address>" (docs/desktop/firmware.md)
#   HIL_LED_PIN_ESP32DEV=2 builder/build.sh             # activity LED for one board, no config edit
#   HIL_CONN_LED_PIN_ESP32DEV=4 builder/build.sh        # connection LED, same idea
#   HIL_LED_PIN_ESP32S3=RGB48 builder/build.sh          # RGB (WS2812) activity LED -- docs/rig-hardware.md
#
# SC2206: BOARDS / PROFILES are space-separated lists we deliberately word-split.
# shellcheck disable=SC2206
set -euo pipefail
cd "$(dirname "$0")/.."
REPO=$(pwd)

cfg() { python3 host/hil/config.py "$1"; }

PIO=${HIL_PIO:-$(cfg rig.pio)}; PIO=${PIO:-$HOME/.local/bin/pio}
LIB_DIR=$(cfg rig.lib_dir); LIB_DIR=${LIB_DIR:-$HOME/src/ESP32-BLE-Gamepad}
# platformio.ini resolves the library-under-test via symlink://${sysenv.HIL_LIB_DIR}
export HIL_LIB_DIR="$LIB_DIR"
BOARDS=(${HIL_BOARDS:-$(cfg builder.boards)}); BOARDS=(${BOARDS[@]:-esp32dev})
PROFILES=(${HIL_PROFILES:-$(cfg builder.profiles)}); PROFILES=(${PROFILES[@]:-default})
OUT_ROOT=${HIL_BUNDLES:-$REPO/bundles}

# Advertised BLE name override (intended for `--profiles local`), highest wins:
#   --name <n>  >  $HIL_DEVICE_NAME  >  hil_config.local.toml [rig] local_device_name
# Unset -> firmware default from hil_profile.h ("HILpad <board>", or
# "HILdev <board>" for the local profile).
DEVICE_NAME=${HIL_DEVICE_NAME:-$(cfg rig.local_device_name)}

DESKTOP=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --boards) BOARDS=($2); shift 2 ;;
    --profiles) PROFILES=($2); shift 2 ;;
    --name) DEVICE_NAME=$2; shift 2 ;;
    --out) OUT_ROOT=$2; shift 2 ;;
    --desktop) DESKTOP=1; shift ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done

# Cap at 18 chars -- past that NimBLE drops the HID service UUID from the advert,
# then the name (docs/serial-protocol.md "How pairing works").
if [[ -n "$DEVICE_NAME" ]]; then
  if (( ${#DEVICE_NAME} > 18 )); then
    echo "== warning: --name '$DEVICE_NAME' is ${#DEVICE_NAME} chars; truncating to 18" >&2
    DEVICE_NAME=${DEVICE_NAME:0:18}
  fi
  # PlatformIO shlex-splits PLATFORMIO_BUILD_FLAGS: '"..."' keeps the inner
  # double quotes so the compiler sees a real C string literal (needed -- a
  # name can contain a space).
  export PLATFORMIO_BUILD_FLAGS="${PLATFORMIO_BUILD_FLAGS:-} -DHIL_DEVICE_NAME='\"${DEVICE_NAME}\"'"
  echo "== advertised name: $DEVICE_NAME"
fi

profile_suffix() { case "$1" in
  default) echo "" ;; specials) echo "-specials" ;;
  minimal) echo "-minimal" ;; maxbtn) echo "-maxbtn" ;;
  local) echo "-local" ;; sinput) echo "-sinput" ;; maxfeat) echo "-maxfeat" ;;
  *) echo "unknown profile: $1" >&2; exit 2 ;; esac; }
board_chip() { case "$1" in
  esp32dev|esp32dev2) echo esp32 ;; esp32c3) echo esp32c3 ;; esp32s3) echo esp32s3 ;;
  esp32c6) echo esp32c6 ;; esp32h2) echo esp32h2 ;;
  *) echo "unknown board: $1" >&2; exit 2 ;; esac; }

if [[ -n "${LIB_REF:-}" ]]; then
  echo "== library $LIB_DIR @ $LIB_REF"
  git -C "$LIB_DIR" fetch --all --quiet
  git -C "$LIB_DIR" checkout --quiet "$LIB_REF"
  git -C "$LIB_DIR" pull --ff-only --quiet 2>/dev/null || true
fi
echo "== library at $(git -C "$LIB_DIR" describe --tags --always --dirty) ($(git -C "$LIB_DIR" rev-parse --abbrev-ref HEAD))"

# Embed the library commit in the firmware itself (CONFIG?'s libsha= field,
# firmware/include/hil_profile.h) -- 8 chars, matching manifest.json's lib_sha
# truncation (make_bundle.py) and the bundle dirname convention. Lets the host
# catch a stale/wrong flash (conftest.py's dut fixture): same board, same
# profile, same layout, but not actually today's library build.
# --short=8 is a *minimum* (git lengthens it to stay unique on a collision),
# so force exactly 8 -- conftest.py's dut fixture compares against manifest
# lib_sha truncated the same way, and a longer value here would never match.
LIB_SHA_SHORT=$(git -C "$LIB_DIR" rev-parse --short=8 HEAD 2>/dev/null || echo unknown)
LIB_SHA_SHORT=${LIB_SHA_SHORT:0:8}
export PLATFORMIO_BUILD_FLAGS="${PLATFORMIO_BUILD_FLAGS:-} -DHIL_LIB_SHA='\"${LIB_SHA_SHORT}\"'"

# Reproducible images: GCC takes __DATE__ / __TIME__ (hil_runner's ID? "built=") from SOURCE_DATE_EPOCH, so the
# same library + firmware source builds byte-identical -- and tester/flash.py finds it already in a multi-slot
# board's slots (a re-run, a rig change that doesn't touch firmware/) instead of writing it again. The newer of the
# library HEAD and the last firmware/ commit here; an explicit $SOURCE_DATE_EPOCH wins.
if [[ -z "${SOURCE_DATE_EPOCH:-}" ]]; then
  lib_t=$(git -C "$LIB_DIR" log -1 --format=%ct 2>/dev/null || echo 0)
  fw_t=$(git -C "$REPO" log -1 --format=%ct -- firmware/src firmware/include firmware/platformio.ini 2>/dev/null || echo 0)
  SOURCE_DATE_EPOCH=$(( lib_t > fw_t ? lib_t : fw_t ))
fi
export SOURCE_DATE_EPOCH
# PlatformIO rebuilds on a changed flag, not a changed environment variable: without this, a build after a commit
# reuses objects compiled under the previous SOURCE_DATE_EPOCH and the image keeps the old "built=" stamp. The macro
# itself is unused.
export PLATFORMIO_BUILD_FLAGS="${PLATFORMIO_BUILD_FLAGS:-} -DHIL_SOURCE_DATE_EPOCH=${SOURCE_DATE_EPOCH}"
echo "== SOURCE_DATE_EPOCH=$SOURCE_DATE_EPOCH ($(date -u -r "$SOURCE_DATE_EPOCH" +%FT%TZ 2>/dev/null || date -u -d "@$SOURCE_DATE_EPOCH" +%FT%TZ))"

# Status LED GPIOs, per board: $HIL_LED_PIN_<BOARD> / $HIL_CONN_LED_PIN_<BOARD> or
# [board.*].led_pin/.conn_led_pin -- builder/led-pin.sh, docs/rig-hardware.md.
# Unset -> no -D flag, firmware compiles that LED's support out for that board.
# shellcheck source=builder/led-pin.sh
source "$REPO/builder/led-pin.sh"

mkdir -p "$OUT_ROOT"
for board in "${BOARDS[@]}"; do
  chip=$(board_chip "$board")
  board_flags="${PLATFORMIO_BUILD_FLAGS:-}"
  board_leds "$board" || exit 2
  [[ -n "$LED_GPIO" ]] && board_flags="$board_flags -DHIL_LED_PIN=$LED_GPIO"
  [[ "$LED_RGB" == 1 ]] && board_flags="$board_flags -DHIL_LED_RGB"
  [[ -n "$CONN_LED_GPIO" ]] && board_flags="$board_flags -DHIL_CONN_LED_PIN=$CONN_LED_GPIO"
  name=$DEVICE_NAME
  # Where the console is, for the manifest: USB when the caller's own flags put it there (docs/desktop/hardware.md).
  console=uart
  [[ $chip != esp32 && $board_flags == *ARDUINO_USB_CDC_ON_BOOT=1* ]] && console=usb
  bundle_args=(--console "$console")
  if [[ $DESKTOP == 1 ]]; then
    # A desk board: the console where its USB cable is. The C3 and S3 have USB of their own (Serial on the USB-Serial/
    # JTAG port instead of UART0); the classic ESP32 only has its board's UART bridge.
    if [[ $chip != esp32 ]]; then
      console=usb
      board_flags="$board_flags -DARDUINO_USB_MODE=1 -DARDUINO_USB_CDC_ON_BOOT=1"
    fi
    if [[ -z $name ]]; then
      # Short, as the board adds the last four digits of its address ("HILdev c3-077A") and 18 characters is the most.
      # The manifest has **** for them: they differ per board.
      name=${chip#esp32}  # c3, s3; empty for the classic ESP32
      name="HILdev ${name:-esp32}"
      board_flags="$board_flags -DHIL_DEVICE_NAME='\"$name\"' -DHIL_NAME_ADDR"
      name="$name-****"
    fi
    bundle_args=(--console "$console" --name-suffix desktop)
    echo "== $board desktop build: console on $console, named $name"
  fi
  for profile in "${PROFILES[@]}"; do
    env="${board}$(profile_suffix "$profile")"
    echo "== build $env  (board=$board chip=$chip profile=$profile)"
    # idedata before the build: on PlatformIO 6.2.1 (macOS) `-t idedata` after the build empties the build dir,
    # and make_bundle.py then finds no bootloader.bin.
    ide=$(mktemp)
    PLATFORMIO_BUILD_FLAGS="$board_flags" "$PIO" run -e "$env" -d "$REPO/firmware" -t idedata > "$ide" 2>/dev/null
    PLATFORMIO_BUILD_FLAGS="$board_flags" "$PIO" run -e "$env" -d "$REPO/firmware"
    # `sinput` bundles are for the SInput / matrix runners (tester/sinput_hil.py, tester/bp32_hil.py), not the
    # BlueZ pytest suite: they go under matrix/, which test-all.sh skips (no manifest.json at that level).
    out_root=$OUT_ROOT
    [[ $profile == sinput && $DESKTOP == 0 ]] && out_root=$OUT_ROOT/matrix
    python3 builder/make_bundle.py \
      --build-dir "$REPO/firmware/.pio/build/$env" \
      --idedata "$ide" --env "$env" --profile "$profile" \
      --board "$board" --chip "$chip" --lib-dir "$LIB_DIR" --out-root "$out_root" \
      --device-name "$name" ${bundle_args[@]+"${bundle_args[@]}"}
    rm -f "$ide"
  done
done

if [[ -n "${PUSH:-}" ]]; then
  ssh_host=$(cfg tester.ssh_host); ssh_user=$(cfg tester.ssh_user)
  bundle_dir=$(cfg tester.bundle_dir); bundle_dir=${bundle_dir:-'~/hil-bundles'}
  dest="${ssh_user:+$ssh_user@}$ssh_host:$bundle_dir/"
  [[ -n "$ssh_host" ]] || { echo "PUSH set but [tester].ssh_host empty" >&2; exit 2; }
  echo "== rsync bundles -> $dest"
  rsync -a --delete "$OUT_ROOT"/ "$dest"
fi

echo "== bundles in $OUT_ROOT:"
ls -1 "$OUT_ROOT"
