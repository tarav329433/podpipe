#!/bin/bash
# Build OwnTone on Linux for tests/test_real_engine.py. For testing only: podpipe
# itself runs on a Mac and is built by install.sh.
#
#   tests/build_engine_linux.sh <folder to install into>
#
# Uses the version, checksum and patches that install.sh uses, so a new release
# or a patch is tested before anyone's speakers see it. Differences from the Mac
# build: Avahi instead of Bonjour, and no libinotify-kqueue (Linux has inotify).
# The packages it needs are listed in .github/workflows/test.yml.
set -euo pipefail
[ $# -eq 1 ] || { echo "usage: $0 <folder to install into>" >&2; exit 2; }
mkdir -p "$1"
PREFIX="$(cd "$1" && pwd)"
cd "$(dirname "$0")/.."
ROOT="$PWD"
source ./versions.env

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
FILE="$WORK/owntone.tar.xz"
curl -fL --retry 3 -o "$FILE" \
  "https://github.com/owntone/owntone-server/releases/download/$OWNTONE_VERSION/owntone-$OWNTONE_VERSION.tar.xz"
echo "$OWNTONE_SHA256  $FILE" | sha256sum -c -
tar xf "$FILE" -C "$WORK"
cd "$WORK/owntone-$OWNTONE_VERSION"
for p in "$ROOT"/patches/*.patch; do [ ! -e "$p" ] || patch -p1 <"$p"; done
# Keep these options the same as in install.sh, apart from Avahi and ALSA
./configure --prefix="$PREFIX" --sysconfdir="$PREFIX/etc" --localstatedir="$PREFIX/var" \
  --with-avahi --without-alsa --without-pulseaudio --without-libwebsockets --disable-webinterface \
  --disable-install_conf_file --disable-mpd --disable-spotify --disable-lastfm
make -j"$(nproc)"
make install
