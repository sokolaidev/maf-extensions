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
fi
abuild-keygen -anq
cp /root/.abuild/*.rsa.pub /etc/apk/keys/
# abuild targets musl. The signed APK's dependencies are resolved on Wolfi.
component="$1" abuild -Fd
cp /wolfi/etc/apk/keys/* /root/packages/*/x86_64/maf-*.apk /root/.abuild/*.rsa.pub /packages/
