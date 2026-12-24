#!/bin/sh
# Builds a signed apt repository from a folder of Orchard .debs.
#   packaging/linux/build-apt-repo.sh <folder of .debs> <output folder> <gpg key id>
# The output holds pool/, dists/stable/ and the public key (orchard.gpg, orchard.asc).
# Users add it with:
#   deb [signed-by=/usr/share/keyrings/orchard.gpg] https://dqfc.github.io/Orchard/apt stable main
set -eu
DEBS=$(cd "$1" && pwd)
OUT=$2
KEY=$3

mkdir -p "$OUT/pool/main/o/orchard"
cp "$DEBS"/*.deb "$OUT/pool/main/o/orchard/"
cd "$OUT"

ARCHES=$(for f in pool/main/o/orchard/*.deb; do dpkg-deb -f "$f" Architecture; done | sort -u | tr '\n' ' ' | sed 's/ $//')
for arch in $ARCHES; do
    dir=dists/stable/main/binary-$arch
    mkdir -p "$dir"
    apt-ftparchive --arch "$arch" packages pool > "$dir/Packages"
    gzip -9kn "$dir/Packages"
    xz -9k "$dir/Packages"
done

apt-ftparchive \
    -o APT::FTPArchive::Release::Origin=Orchard \
    -o APT::FTPArchive::Release::Label=Orchard \
    -o APT::FTPArchive::Release::Suite=stable \
    -o APT::FTPArchive::Release::Codename=stable \
    -o "APT::FTPArchive::Release::Architectures=$ARCHES" \
    -o APT::FTPArchive::Release::Components=main \
    -o "APT::FTPArchive::Release::Description=Orchard, an iPod manager for Linux" \
    release dists/stable > Release.tmp
mv Release.tmp dists/stable/Release

gpg --batch --yes --local-user "$KEY" --clearsign -o dists/stable/InRelease dists/stable/Release
gpg --batch --yes --local-user "$KEY" --armor --detach-sign -o dists/stable/Release.gpg dists/stable/Release
gpg --batch --yes --export "$KEY" > orchard.gpg
gpg --batch --yes --armor --export "$KEY" > orchard.asc

echo "apt repository for: $ARCHES"
find . -type f | sort
