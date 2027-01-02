FROM cgr.dev/chainguard/wolfi-base:latest@sha256:94fa13e26d449f7d78dbcd02d12ea37a0da80d24fcc3e1f17b95d515dec607a7 AS wolfi
RUN apk upgrade --no-cache \
    && apk add --no-cache 'libcrypt1-2.44>=2.44-r34' 'ld-linux-2.44>=2.44-r34' 'glibc-2.44-locale-posix>=2.44-r34' 'glibc-2.44>=2.44-r34' 'openssl-4.0-libssl>=4.0.4-r0' 'openssl-4.0-libcrypto>=4.0.4-r0'

FROM wolfi AS wolfi-source
RUN apk add --no-cache python-3.14=3.14.11_git20261216-r0

FROM scratch AS wolfi-packaging
COPY images/wolfi-runtime/APKBUILD images/wolfi-runtime/package.sh /
FROM alpine:3.24@sha256:be2656061b536c1883c4034790e21d0a09c5aaaf51968b89368a3c0371ea2c9a AS packager
RUN apk add --no-cache abuild
RUN --network=none --mount=type=bind,from=wolfi-source,target=/wolfi \
    --mount=type=bind,from=wolfi-packaging,target=/recipe \
    --mount=type=tmpfs,target=/root/.abuild \
    sh /recipe/package.sh python-3.14-base

FROM wolfi AS assembled

COPY images/azure-diagrams-sandbox/requirements.txt /opt/maf-azure-diagrams/requirements.txt
RUN --mount=type=bind,from=packager,source=/packages,target=/packages \
    apk add --no-cache --keys-dir /packages /packages/*.apk graphviz=16.1.3-r0 fontconfig=2.18.4-r0 ttf-dejavu=2.37-r11 \
    && python3 -m venv --system-site-packages /tmp/installer \
    && /tmp/installer/bin/python -m pip install --no-cache-dir --only-binary=:all: --require-hashes \
       --target /usr/lib/python3.14/site-packages -r /opt/maf-azure-diagrams/requirements.txt \
    && /tmp/installer/bin/python -m pip check \
    && rm -rf /tmp/installer \
    && dot -c && fc-cache -f \
    && mkdir -p /maf-sandbox/work \
    && chmod 1777 /maf-sandbox/work \
    && apk info -v > /opt/maf-azure-diagrams/apk-packages.txt

COPY packages/maf-sandbox-diagram/src/maf_sandbox_diagram/_graph.py /opt/maf-azure-diagrams/_graph.py
COPY packages/maf-sandbox-diagram/src/maf_sandbox_diagram/_runner.py /opt/maf-azure-diagrams/runner.py
COPY packages/maf-sandbox-diagram/src/maf_sandbox_diagram/UPSTREAM-LICENSE /usr/share/licenses/azure-diagrams/UPSTREAM-LICENSE
COPY images/azure-diagrams-sandbox/DEJAVU-LICENSE /usr/share/licenses/azure-diagrams/DEJAVU-LICENSE
RUN python3 -I -c "import runpy; runpy.run_path('/opt/maf-azure-diagrams/runner.py')['prepare_manifest']()"
# Keep the build probe's font cache out of the guest work directory.
USER 10001:10001
RUN --mount=type=tmpfs,target=/tmp \
    cd "$(mktemp -d)" && python3 -I /opt/maf-azure-diagrams/runner.py probe --timeout 15

FROM assembled AS flattened
USER 0
RUN --mount=type=bind,from=assembled,target=/source \
    set -o pipefail && mkdir /rootfs \
    && tar -C /source --exclude='./dev/*' -cf - . | tar -C /rootfs -xf -

FROM scratch
COPY --from=flattened /rootfs/ /
ENV PATH=/usr/local/sbin:/usr/local/bin:/usr/bin:/usr/sbin:/sbin:/bin \
    SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt
LABEL org.opencontainers.image.description="Azure architecture PNG runtime using Python Diagrams and native Graphviz. https://github.com/sokolaidev/maf-extensions/blob/main/images/azure-diagrams-sandbox/README.md"
USER 10001:10001
CMD ["sleep", "infinity"]
