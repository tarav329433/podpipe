#!/bin/bash
# Build podpipe on macOS. Everything it builds stays inside this folder; the
# only things added elsewhere are Homebrew packages. No sudo, no login items.
# Safe to run again, for example after changing versions.env.
set -euo pipefail
cd "$(dirname "$0")"
ROOT="$PWD"
source ./versions.env

say() { printf '\n==> %s\n' "$1"; }
fail() { printf '\nSTOPPED: %s\n' "$1" >&2; exit 1; }

[ "$(uname -s)" = Darwin ] || fail "this installer is for macOS."
case "$ROOT" in *[[:space:]\"\$]*) fail "move this folder to a path without spaces, quotes or \$.";; esac
xcode-select -p >/dev/null 2>&1 || fail "install Apple's command line tools first: xcode-select --install"
command -v brew >/dev/null || fail "Homebrew is needed: https://brew.sh"
[ ! -e engine/owntone.pid ] || ! kill -0 "$(cat engine/owntone.pid)" 2>/dev/null || fail "podpipe is running. Run ./pods off first."

LOG="$ROOT/build/build.log"
mkdir -p build engine hooks patches
: >"$LOG"
trap 'code=$?; [ $code -eq 0 ] || printf "\nBuild log: %s\nLast lines:\n%s\n" "$LOG" "$(tail -n 20 "$LOG")" >&2' EXIT

fetch() { # url sha256 file
  if [ ! -f "build/$3" ]; then
    curl -fL --progress-bar -o "build/$3.part" "$1"
    mv "build/$3.part" "build/$3"
  fi
  [ "$(shasum -a 256 "build/$3" | awk '{print $1}')" = "$2" ] || fail "checksum mismatch for $3. Delete build/$3 and check versions.env."
}

say "1/4 Homebrew packages (first time can take several minutes)"
brew install pkgconf gettext libunistring confuse libplist libevent libgcrypt \
  json-c protobuf-c libsodium ffmpeg sqlite switchaudio-osx

BREW="$(brew --prefix)"
SQLITE="$(brew --prefix sqlite)"
GETTEXT="$(brew --prefix gettext)"
PREFIX="$ROOT/engine/usr"
export CFLAGS="-O2 -I$BREW/include -I$SQLITE/include -I$GETTEXT/include -I$PREFIX/include"
export LDFLAGS="-L$BREW/lib -L$SQLITE/lib -L$GETTEXT/lib -L$PREFIX/lib"
export PKG_CONFIG_PATH="$PREFIX/lib/pkgconfig:$SQLITE/lib/pkgconfig:$BREW/lib/pkgconfig"

say "2/4 libinotify-kqueue $LIBINOTIFY_VERSION"
fetch "https://github.com/libinotify-kqueue/libinotify-kqueue/releases/download/$LIBINOTIFY_VERSION/libinotify-$LIBINOTIFY_VERSION.tar.gz" \
  "$LIBINOTIFY_SHA256" "libinotify-$LIBINOTIFY_VERSION.tar.gz"
tar xf "build/libinotify-$LIBINOTIFY_VERSION.tar.gz" -C build
(cd "build/libinotify-$LIBINOTIFY_VERSION" &&
  CFLAGS="$CFLAGS -Wno-error" ./configure --prefix="$PREFIX" && make && make install) >>"$LOG" 2>&1

say "3/4 OwnTone $OWNTONE_VERSION (the AirPlay sender)"
fetch "https://github.com/owntone/owntone-server/releases/download/$OWNTONE_VERSION/owntone-$OWNTONE_VERSION.tar.xz" \
  "$OWNTONE_SHA256" "owntone-$OWNTONE_VERSION.tar.xz"
tar xf "build/owntone-$OWNTONE_VERSION.tar.xz" -C build
(cd "build/owntone-$OWNTONE_VERSION" &&
  for p in "$ROOT"/patches/*.patch; do [ ! -e "$p" ] || patch -p1 <"$p"; done &&
  ./configure --prefix="$PREFIX" --sysconfdir="$ROOT/engine/etc" --localstatedir="$ROOT/engine/var" \
    --without-avahi --without-pulseaudio --without-libwebsockets --disable-webinterface \
    --disable-install_conf_file --disable-mpd --disable-spotify --disable-lastfm &&
  make -j"$(sysctl -n hw.ncpu)" && make install) >>"$LOG" 2>&1

say "4/4 podtap (captures BlackHole)"
mkdir -p "$PREFIX/bin"
env -u CFLAGS -u LDFLAGS cc -O2 -Wall -o "$PREFIX/bin/podtap" src/podtap.c -framework AudioToolbox -framework CoreFoundation

chmod +x pods
say "Built. Next: ./pods list"
