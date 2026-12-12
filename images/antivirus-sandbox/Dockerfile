FROM python:3.14.11-alpine3.24@sha256:b2b27d69687bdc7f560d17c3dd9b588d944aea91d665389bd8ca80d2dd11d6fa AS base

FROM base AS sqlite-build

ADD --checksum=sha256:de648fc75c4ec249f958c9cf557793ab35a5a9e90b7d8758a3ec654f483117bd https://raw.githubusercontent.com/alpinelinux/aports/f8081b25590214e2695a4faa77c7892bd902a4e8/main/sqlite/APKBUILD /build/sqlite/alpine.APKBUILD
WORKDIR /build/sqlite
COPY APKBUILD .
RUN apk add --no-cache abuild build-base readline-dev \
    && abuild-keygen -anq \
    && cp /root/.abuild/*.rsa.pub /etc/apk/keys/ \
    && abuild -FK \
    && mkdir /sqlite-package \
    && sed -n 's/^pkgver=//p' APKBUILD > /sqlite-package/version \
    && cp /root/packages/*/"$(apk --print-arch)"/sqlite-libs-*.apk /root/.abuild/*.rsa.pub /sqlite-package/ \
    && cp src/sqlite-src-*/LICENSE.md /sqlite-package/LICENSE.md

FROM base AS seed

RUN apk upgrade --no-cache \
    && apk add --no-cache clamav-scanner=1.4.7-r0 ca-certificates \
    && mkdir -p /opt/maf-antivirus/seed \
    && printf '%s\n' 'DatabaseMirror database.clamav.net' \
       'DatabaseDirectory /opt/maf-antivirus/seed' 'DatabaseOwner root' \
       'ScriptedUpdates no' 'Bytecode yes' > /tmp/freshclam.conf \
    && freshclam --config-file=/tmp/freshclam.conf \
    && sigtool --info /opt/maf-antivirus/seed/main.cvd \
    && sigtool --info /opt/maf-antivirus/seed/daily.cvd \
    && sigtool --info /opt/maf-antivirus/seed/bytecode.cvd \
    && rm -f /opt/maf-antivirus/seed/freshclam.dat

FROM base

LABEL org.opencontainers.image.description="Offline ClamAV upload scanner with an authenticated seed and host-supplied updates. Usage: https://github.com/sokolaidev/maf-extensions/blob/main/images/antivirus-sandbox/README.md"

RUN --mount=type=bind,from=sqlite-build,source=/sqlite-package,target=/sqlite-package \
    apk upgrade --no-cache \
    && apk add --no-network --keys-dir /sqlite-package /sqlite-package/sqlite-libs-*.apk \
    && apk add --no-cache clamav-scanner=1.4.7-r0 \
    && install -Dm644 /sqlite-package/LICENSE.md /usr/share/licenses/sqlite/LICENSE.md \
    && test "$(python3 -I -c 'import sqlite3; print(sqlite3.sqlite_version)')" = "$(cat /sqlite-package/version)" \
    && mkdir -p /maf-sandbox/work
COPY --from=seed /opt/maf-antivirus/seed /opt/maf-antivirus/seed

CMD ["sleep", "infinity"]
