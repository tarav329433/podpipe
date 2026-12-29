#!/bin/bash
# Build podpipe on macOS. Everything it builds stays inside this folder; the
# only things added elsewhere are Homebrew packages. No sudo, no login items.
# Safe to run again, for example after changing versions.env.
#
# NOTES FOR EDITORS (human or SIM)
#   Result:   engine/usr/sbin/owntone and engine/usr/bin/podtap, both run by ./pods,
#             and engine/Podpipe.app, started by "./pods login on"
#   Scratch:  build/ (downloads, sources, build/build.log). Safe to delete.
#   Inputs:   versions.env, src/podtap.c, app/, patches/*.patch (optional, applied to
#             OwnTone only)
#   Output:   the screen shows the step headings; compiler output goes to the
#             log, and its last 20 lines are printed if something fails.
#   Shell:    must work with macOS's /bin/bash 3.2, so no bash 4 features.
#             "set -euo pipefail" stops at the first failure or unset variable.
set -euo pipefail
# Work from the script's own folder, wherever it was called from
cd "$(dirname "$0")"
ROOT="$PWD"
source ./versions.env # OWNTONE_VERSION, LIBINOTIFY_VERSION and their checksums

# say: step heading. fail: stop with a reason
say() { printf '\n==> %s\n' "$1"; }
fail() { printf '\nSTOPPED: %s\n' "$1" >&2; exit 1; }

# --- Preconditions: check everything before changing anything ---------------
[ "$(uname -s)" = Darwin ] || fail "this installer is for macOS."
# The paths end up in configure flags and config files that do not quote them
case "$ROOT" in *[[:space:]\"\$]*) fail "move this folder to a path without spaces, quotes or \$.";; esac
xcode-select -p >/dev/null 2>&1 || fail "install Apple's command line tools first: xcode-select --install"
command -v brew >/dev/null || fail "Homebrew is needed: https://brew.sh"
# Take the same lock as ./pods, so no command starts while binaries are being
# replaced, and two installs cannot run at once. macOS has no flock command, so
# Python locks file 9 for us. The lock belongs to the open file, which this shell
# keeps, so it lasts until the script ends. See "Lock" in ./pods.
exec 9>>.pods.lock
python3 -c '
import fcntl, json, os, sys
try:
    fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    sys.exit(1)
os.ftruncate(9, 0)
os.write(9, json.dumps({"pid": int(sys.argv[1]), "command": "install.sh"}).encode())
' $$ || fail "a pods command or another install is running. Try again when it has finished."

# Do not replace binaries while the engine is running
[ ! -e engine/owntone.pid ] || ! kill -0 "$(cat engine/owntone.pid)" 2>/dev/null || fail "podpipe is running. Run ./pods off first."

# hooks/ and patches/ are created empty, for the user to add to
LOG="$ROOT/build/build.log"
mkdir -p build engine hooks patches
: >"$LOG"
# On any failing exit, show where the log is and how it ends
trap 'code=$?; [ $code -eq 0 ] || printf "\nBuild log: %s\nLast lines:\n%s\n" "$LOG" "$(tail -n 20 "$LOG")" >&2' EXIT

# Download once into build/, then verify on every run. The .part name means an
# interrupted download is never mistaken for a finished one
fetch() { # url sha256 file
  if [ ! -f "build/$3" ]; then
    curl -fL --progress-bar -o "build/$3.part" "$1"
    mv "build/$3.part" "build/$3"
  fi
  [ "$(shasum -a 256 "build/$3" | awk '{print $1}')" = "$2" ] || fail "checksum mismatch for $3. Delete build/$3 and check versions.env."
}

# --- 1. Libraries OwnTone needs, plus SwitchAudioSource for ./pods ----------
say "1/5 Homebrew packages (first time can take several minutes)"
brew install pkgconf gettext libunistring confuse libplist libevent libgcrypt \
  json-c protobuf-c libsodium ffmpeg sqlite switchaudio-osx \
  9>&- # Homebrew can leave helpers running; they must not keep our lock

# Point the compiler at Homebrew and at our private prefix. sqlite and gettext
# are "keg-only" in Homebrew, so their paths have to be given separately
BREW="$(brew --prefix)"
SQLITE="$(brew --prefix sqlite)"
GETTEXT="$(brew --prefix gettext)"
PREFIX="$ROOT/engine/usr"
export CFLAGS="-O2 -I$BREW/include -I$SQLITE/include -I$GETTEXT/include -I$PREFIX/include"
export LDFLAGS="-L$BREW/lib -L$SQLITE/lib -L$GETTEXT/lib -L$PREFIX/lib"
export PKG_CONFIG_PATH="$PREFIX/lib/pkgconfig:$SQLITE/lib/pkgconfig:$BREW/lib/pkgconfig"

# --- 2. libinotify-kqueue ----------------------------------------------------
# OwnTone watches its library with Linux's inotify; this provides it on macOS.
# -Wno-error: newer compilers would otherwise turn its warnings into failures
say "2/5 libinotify-kqueue $LIBINOTIFY_VERSION"
fetch "https://github.com/libinotify-kqueue/libinotify-kqueue/releases/download/$LIBINOTIFY_VERSION/libinotify-$LIBINOTIFY_VERSION.tar.gz" \
  "$LIBINOTIFY_SHA256" "libinotify-$LIBINOTIFY_VERSION.tar.gz"
tar xf "build/libinotify-$LIBINOTIFY_VERSION.tar.gz" -C build
(cd "build/libinotify-$LIBINOTIFY_VERSION" &&
  CFLAGS="$CFLAGS -Wno-error" ./configure --prefix="$PREFIX" && make && make install) >>"$LOG" 2>&1

# --- 3. OwnTone --------------------------------------------------------------
# Everything optional is switched off: no web interface or websockets (which
# also removes the OpenSSL dependency), no PulseAudio or Avahi (macOS has
# Bonjour), no MPD, Spotify or Last.fm. patches/*.patch apply with -p1.
# Note: an already unpacked source tree is unpacked over, not recreated. After
# removing or changing a patch, delete build/ first.
say "3/5 OwnTone $OWNTONE_VERSION (the AirPlay sender)"
fetch "https://github.com/owntone/owntone-server/releases/download/$OWNTONE_VERSION/owntone-$OWNTONE_VERSION.tar.xz" \
  "$OWNTONE_SHA256" "owntone-$OWNTONE_VERSION.tar.xz"
tar xf "build/owntone-$OWNTONE_VERSION.tar.xz" -C build
(cd "build/owntone-$OWNTONE_VERSION" &&
  for p in "$ROOT"/patches/*.patch; do [ ! -e "$p" ] || patch -p1 <"$p"; done &&
  ./configure --prefix="$PREFIX" --sysconfdir="$ROOT/engine/etc" --localstatedir="$ROOT/engine/var" \
    --without-avahi --without-pulseaudio --without-libwebsockets --disable-webinterface \
    --disable-install_conf_file --disable-mpd --disable-spotify --disable-lastfm &&
  make -j"$(sysctl -n hw.ncpu)" && make install) >>"$LOG" 2>&1

# --- 4. podtap ---------------------------------------------------------------
# CFLAGS and LDFLAGS are unset so the Homebrew paths above do not leak in: it
# needs only Apple's frameworks
say "4/5 podtap (captures BlackHole)"
mkdir -p "$PREFIX/bin"
env -u CFLAGS -u LDFLAGS cc -O2 -Wall -o "$PREFIX/bin/podtap" src/podtap.c -framework AudioToolbox -framework CoreAudio -framework CoreFoundation

# --- 5. Podpipe.app ----------------------------------------------------------
# macOS ties permissions to the exact build, so build it again only when its
# source has changed. The checksum of the source is kept next to it.
say "5/5 Podpipe.app (menu bar)"
APP="$ROOT/engine/Podpipe.app"
SOURCE_SUM="$(cat app/Podpipe.swift app/Info.plist | shasum -a 256)"
if [ -d "$APP" ] && [ "$(cat engine/app.sum 2>/dev/null)" = "$SOURCE_SUM" ]; then
  echo "Unchanged."
else
  rm -rf "$APP"
  mkdir -p "$APP/Contents/MacOS"
  cp app/Info.plist "$APP/Contents/Info.plist"
  env -u CFLAGS -u LDFLAGS swiftc -O -o "$APP/Contents/MacOS/Podpipe" app/Podpipe.swift
  codesign --force --sign - "$APP" # Ad hoc: for this Mac only, no Apple account
  echo "$SOURCE_SUM" >engine/app.sum
  # If it is in the menu bar now, replace the running copy
  launchctl kickstart -k "gui/$(id -u)/io.github.tarav329433.podpipe" 2>/dev/null || true
fi

chmod +x pods
say "Built. Next: ./pods list"
