#!/bin/sh
# Builds dist/orchard_<version>_<arch>.deb (for Ubuntu 24.04+ / Debian 13+).
set -eu
cd "$(dirname "$0")/../.."
VERSION=$(python3 -c 'import orchard; print(orchard.__version__)')
ARCH=$(dpkg --print-architecture)
make -C native
PKG=build/deb/orchard_${VERSION}_${ARCH}
rm -rf "build/deb"
mkdir -p "$PKG/DEBIAN" "$PKG/usr/lib/orchard/native" "$PKG/usr/lib/orchard/data" "$PKG/usr/bin" \
         "$PKG/usr/share/applications" "$PKG/usr/share/icons/hicolor/256x256/apps" "$PKG/usr/share/doc/orchard"
cp -r orchard "$PKG/usr/lib/orchard/"
find "$PKG/usr/lib/orchard" -name __pycache__ -prune -exec rm -rf {} +
install -m 0644 native/libipodshim.so "$PKG/usr/lib/orchard/native/"
install -m 0644 data/orchard.png "$PKG/usr/lib/orchard/data/"
install -m 0644 data/orchard.png "$PKG/usr/share/icons/hicolor/256x256/apps/orchard.png"
install -m 0644 packaging/linux/orchard.desktop "$PKG/usr/share/applications/"
install -m 0644 README.md "$PKG/usr/share/doc/orchard/"
install -m 0644 native/libgpod/COPYING "$PKG/usr/share/doc/orchard/COPYING.libgpod"
cat > "$PKG/usr/bin/orchard" <<'SH'
#!/bin/sh
export PYTHONPATH="/usr/lib/orchard${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m orchard "$@"
SH
chmod 0755 "$PKG/usr/bin/orchard"
SIZE=$(du -sk "$PKG/usr" | cut -f1)
cat > "$PKG/DEBIAN/control" <<CTRL
Package: orchard
Version: $VERSION
Architecture: $ARCH
Maintainer: Orchard <noreply@github.com>
Installed-Size: $SIZE
Section: sound
Priority: optional
Homepage: https://github.com/dqfc/Orchard
Depends: python3 (>= 3.10), python3-gi, python3-gi-cairo, python3-cairo, gir1.2-gtk-4.0, python3-pil, python3-mutagen, ffmpeg, libglib2.0-0t64 | libglib2.0-0, libgdk-pixbuf-2.0-0, libxml2 | libxml2-16, zlib1g, libgtk-4-media-gstreamer, gstreamer1.0-plugins-good, gstreamer1.0-libav
Recommends: gir1.2-secret-1, udisks2
Description: iPod manager for music, movies and TV shows
 A GTK 4 app for the iPod classic and other click-wheel iPods: music, video
 (with automatic conversion), playlists, photos, notes, Last.fm scrobbling
 and TheTVDB episode info.
CTRL
mkdir -p dist
dpkg-deb --root-owner-group --build "$PKG" "dist/orchard_${VERSION}_${ARCH}.deb"
