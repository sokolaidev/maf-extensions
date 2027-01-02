FROM cgr.dev/chainguard/wolfi-base:latest@sha256:94fa13e26d449f7d78dbcd02d12ea37a0da80d24fcc3e1f17b95d515dec607a7 AS runtime
RUN apk upgrade --no-cache && apk add --no-cache 'libcrypt1-2.44>=2.44-r34' 'ld-linux-2.44>=2.44-r34' 'glibc-2.44-locale-posix>=2.44-r34' 'glibc-2.44>=2.44-r34' 'openssl-4.0-libssl>=4.0.4-r0' 'openssl-4.0-libcrypto>=4.0.4-r0' \
    python-3.14 ca-certificates-bundle icu libstdc++ \
    && python3 -c "import ssl, sys; assert sys.version_info[:2] == (3, 14); assert ssl.HAS_PSK" \
    && mkdir -p /usr/local/bin \
    && ln -s /usr/bin/python3 /usr/local/bin/python3
COPY image.json install.py /recipe/
RUN python3 /recipe/install.py bash /tmp \
    && python3 /recipe/install.py powershell /opt/powershell \
    && chmod +x /opt/powershell/pwsh \
    && ln -s /opt/powershell/pwsh /usr/local/bin/pwsh

FROM runtime AS codeact-runtime
COPY codeact-tools.json /recipe/image.json
RUN python3 /recipe/install.py jq /tmp \
    && python3 -I -c "import sqlite3; sqlite3.connect(':memory:').close()"

FROM codeact-runtime AS codeact-rootfs
# ACAS supplies /dev at runtime. Exclude device nodes from the imported layers.
RUN --mount=type=bind,from=codeact-runtime,target=/source \
    set -o pipefail && mkdir /rootfs \
    && tar -C /source --exclude='./dev/*' --exclude='./recipe' -cf - . | tar -C /rootfs -xf -

FROM scratch AS codeact-tools
COPY --from=codeact-rootfs /rootfs/ /
ENV PATH=/usr/local/sbin:/usr/local/bin:/usr/bin:/usr/sbin:/sbin:/bin \
    SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt \
    POWERSHELL_TELEMETRY_OPTOUT=1 DOTNET_CLI_TELEMETRY_OPTOUT=1
USER 0
CMD ["sleep", "infinity"]

FROM python:3.13-slim-trixie@sha256:d98cc29d3266e535dd9da1099688d9cb3ca4753813571e071763d17725460962 AS compiler
RUN apt-get update && apt-get install -y --no-install-recommends \
    ghc libghc-aeson-dev libghc-diff-dev libghc-fgl-dev libghc-regex-tdfa-dev libghc-quickcheck2-dev \
    && rm -rf /var/lib/apt/lists/*
COPY image.json install.py /recipe/
RUN python3 /recipe/install.py shellcheck /build
COPY patch_shellcheck.py ShellAudit.hs /recipe/
RUN python3 /recipe/patch_shellcheck.py \
    && cd /build/shellcheck-0.11.0 \
    && ghc -XHaskell98 -O1 -threaded -rtsopts -isrc -o /usr/local/bin/maf-shell-audit /recipe/ShellAudit.hs

FROM scratch AS wolfi-packaging
FROM alpine:3.24@sha256:be2656061b536c1883c4034790e21d0a09c5aaaf51968b89368a3c0371ea2c9a AS packager
RUN apk add --no-cache abuild
RUN --network=none --mount=type=bind,from=runtime,target=/wolfi \
    --mount=type=bind,from=wolfi-packaging,target=/recipe \
    --mount=type=tmpfs,target=/root/.abuild \
    sh /recipe/package.sh python-3.14-base

FROM runtime AS assembled
RUN --mount=type=bind,from=packager,source=/packages,target=/packages \
    apk del --no-network python-3.14 \
    && apk add --no-cache --keys-dir /packages /packages/*.apk gmp numactl ncurses \
    && python3 /recipe/install.py dash /tmp \
    && python3 /recipe/install.py psscriptanalyzer /opt/maf-shell/modules/PSScriptAnalyzer/1.25.0
COPY --from=compiler /usr/local/bin/maf-shell-audit /usr/local/bin/maf-shell-audit
COPY --from=compiler /usr/share/maf-shell/shellcheck-source.tar.gz /usr/share/maf-shell/
COPY --from=compiler /build/shellcheck-0.11.0/LICENSE /usr/share/licenses/shellcheck/LICENSE
COPY ShellAudit.hs patch_shellcheck.py /usr/share/maf-shell/
COPY runner.py analyze.ps1 analysis-output.ps1 dependencies.json prepare_dependencies.py /opt/maf-shell/
RUN mkdir -p /opt/maf-shell/dependencies/modules /opt/maf-shell/dependencies/assemblies

FROM assembled AS flattened
# Read the image snapshot rather than the build container's runtime device mounts.
RUN --mount=type=bind,from=assembled,target=/source \
    set -o pipefail && mkdir /rootfs \
    && tar -C /source --exclude='./dev/*' -cf - . | tar -C /rootfs -xf -

FROM scratch AS shell
# ACAS supplies runtime devices and rejects device nodes embedded in image layers.
COPY --from=flattened /rootfs/ /
ENV PATH=/usr/local/sbin:/usr/local/bin:/usr/bin:/usr/sbin:/sbin:/bin \
    SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt \
    POWERSHELL_TELEMETRY_OPTOUT=1 DOTNET_CLI_TELEMETRY_OPTOUT=1
USER 0
CMD ["sleep", "infinity"]
