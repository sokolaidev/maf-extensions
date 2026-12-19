FROM cgr.dev/chainguard/wolfi-base:latest@sha256:94fa13e26d449f7d78dbcd02d12ea37a0da80d24fcc3e1f17b95d515dec607a7 AS assembled

COPY images/azure-diagrams-sandbox/requirements.txt /opt/maf-azure-diagrams/requirements.txt
RUN apk upgrade --no-cache \
    && apk add --no-cache 'openssl-4.0-libssl>=4.0.4-r0' 'openssl-4.0-libcrypto>=4.0.4-r0' \
       python-3.14=3.14.11_git20261216-r0 graphviz=16.1.3-r0 fontconfig=2.18.4-r0 ttf-dejavu=2.37-r11 \
    && apk add --no-cache --virtual .install py3.14-pip \
    && python3 -m pip install --no-cache-dir --only-binary=:all: --require-hashes \
       --target /usr/lib/python3.14/site-packages -r /opt/maf-azure-diagrams/requirements.txt \
    && python3 -m pip check \
    && apk del --no-cache .install \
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

FROM scratch AS runtime
COPY --from=flattened /rootfs/ /
ENV PATH=/usr/local/sbin:/usr/local/bin:/usr/bin:/usr/sbin:/sbin:/bin \
    SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt
LABEL org.opencontainers.image.description="Azure architecture PNG runtime using Python Diagrams and native Graphviz. https://github.com/sokolaidev/maf-extensions/blob/main/images/azure-diagrams-sandbox/README.md"
CMD ["sleep", "infinity"]

# ACAS checks that the guest can remove files in root-owned file-plane directories.
FROM runtime AS acas
USER 0

FROM runtime AS docker
USER 10001:10001
