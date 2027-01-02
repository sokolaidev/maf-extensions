#!/bin/sh
set -eu

# Generic Docker Sandboxes parents can also be non-Wolfi.
grep -q '^ID=wolfi' /wolfi/etc/os-release || exit 0
mkdir /source
cd /source
# The signed index selected this APK for the binaries mounted from the same stage.
tar -xzf /wolfi/maf-apks/util-linux-misc-2.42.4-r4.*.apk .melange.yaml .source.sha256 .PKGINFO
grep -qx 'pkgver = 2.42.4-r4' .PKGINFO
grep -qx 'commit = bffb748abb9b04b67a401056b23c7225524a16e8' .PKGINFO
upstream=d76cbf8f13e65ff657344f7f6a90042cf755ba59
grep -Fq "upstream/git:$upstream.tar.gz" .source.sha256
wolfi=https://raw.githubusercontent.com/wolfi-dev/os/adaaad3042873264bba2b015a871a7951a39f46f

fetch() {
    curl --fail --silent --show-error --retry 3 --output "$1" "$2"
    echo "$3  $1" | sha256sum -c -
}

fetch util-linux.tar.gz "https://codeload.github.com/util-linux/util-linux/tar.gz/$upstream" 29708436c29e1dd21531f6e3ceb76adff42cc0b71e015db164e04d50ac2499cc
fetch Wolfi-LICENSE "$wolfi/LICENSE" 5f7a57459627fff76b53831c6582d839da4cbd8d31de642452f28dd0adcb4d01
fetch ttydefaults.h "$wolfi/util-linux/ttydefaults.h" 46faf1198bd884d12c5d45019a5fec8dfdefeae6721d8c9f3da89921acdb2a6d
fetch su-l.pamd "$wolfi/util-linux/su-l.pamd" b3350ff6b04ca21e22c2274a38cad1cf610d466a126ba7bd8469e88fecaa23f0
