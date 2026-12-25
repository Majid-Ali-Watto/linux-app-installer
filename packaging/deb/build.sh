#!/bin/bash
# Builds dist/linux-app-installer_<version>_all.deb; the version comes from appinstaller/__init__.py.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
NAME=linux-app-installer
ID=org.linuxappinstaller.App
VERSION="$(sed -n 's/^VERSION = "\(.*\)"$/\1/p' "$ROOT/appinstaller/__init__.py")"
PKG="$(mktemp -d)"
trap 'rm -rf -- "$PKG"' EXIT
chmod 0755 "$PKG"

install -Dm755 "$ROOT/$NAME" "$PKG/usr/share/$NAME/$NAME"
install -Dm644 -t "$PKG/usr/share/$NAME/appinstaller" "$ROOT"/appinstaller/*.py
install -Dm644 "$ROOT/packaging/deb/$ID.desktop" "$PKG/usr/share/applications/$ID.desktop"
install -Dm644 "$ROOT/assets/$ID.svg" "$PKG/usr/share/icons/hicolor/scalable/apps/$ID.svg"
install -d "$PKG/usr/bin" "$PKG/DEBIAN"
ln -s "../share/$NAME/$NAME" "$PKG/usr/bin/$NAME"
cat > "$PKG/DEBIAN/control" <<CONTROL
Package: $NAME
Version: $VERSION
Architecture: all
Maintainer: Majid Ali <majidaliqau@gmail.com>
Section: admin
Priority: optional
Depends: python3 (>= 3.10), python3-gi, gir1.2-gtk-4.0, gir1.2-adw-1 (>= 1.5), pkexec, desktop-file-utils
Recommends: unzip, squashfs-tools, gpg, bubblewrap
Description: Install any Linux software file, and choose how
 Opens .deb, .rpm, AppImage, Snap, Flatpak, archive, script and disk image
 files, offers several ways to install each one and shows the exact commands.
CONTROL
rm -rf "$ROOT/dist"; mkdir "$ROOT/dist"
dpkg-deb --build --root-owner-group "$PKG" "$ROOT/dist/${NAME}_${VERSION}_all.deb"
