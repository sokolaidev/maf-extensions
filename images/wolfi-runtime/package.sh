#!/bin/sh
set -eu

mkdir /packages
# The generic Docker Sandboxes wrapper also accepts non-Wolfi parents.
if ! grep -q '^ID=wolfi' /wolfi/etc/os-release; then
    test "$1" = util-linux-misc
    exit
fi
mkdir -p /build/runtime
cd /build/runtime
cp /recipe/APKBUILD .
if [ "$1" = util-linux-misc ]; then
    cp -R /recipe/util-linux .
    (cd util-linux && sha256sum -c - <<'HASHES'
8177f97513213526df2cf6184d8ff986c675afb514d4e68a404010521b880643  COPYING
a021a9879c1c172236196265dd346ab3dad60daf75deaf6f2ca8364ce9b849e7  NOTICE
HASHES
    )
fi
abuild-keygen -anq
cp /root/.abuild/*.rsa.pub /etc/apk/keys/
# abuild targets musl. The signed APK's dependencies are resolved on Wolfi.
component="$1" abuild -Fd
cp /wolfi/etc/apk/keys/* /root/packages/*/"$(apk --print-arch)"/maf-*.apk /root/.abuild/*.rsa.pub /packages/
