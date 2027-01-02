FROM cgr.dev/chainguard/wolfi-base:latest@sha256:94fa13e26d449f7d78dbcd02d12ea37a0da80d24fcc3e1f17b95d515dec607a7 AS wolfi
RUN apk upgrade --no-cache \
    && apk add --no-cache 'libcrypt1-2.44>=2.44-r34' 'ld-linux-2.44>=2.44-r34' 'glibc-2.44-locale-posix>=2.44-r34' 'glibc-2.44>=2.44-r34' 'openssl-4.0-libssl>=4.0.4-r0' 'openssl-4.0-libcrypto>=4.0.4-r0' 'libbrotlicommon1>=1.2.0-r7' 'libbrotlidec1>=1.2.0-r7' 'libbrotlienc1>=1.2.0-r7'

FROM wolfi AS wolfi-source
RUN mkdir /maf-apks && apk --cache-dir /maf-apks add --update-cache util-linux-misc=2.42.4-r4

FROM scratch AS wolfi-packaging
FROM alpine:3.24@sha256:be2656061b536c1883c4034790e21d0a09c5aaaf51968b89368a3c0371ea2c9a AS packager
RUN apk add --no-cache abuild curl
RUN --mount=type=bind,from=wolfi-source,target=/wolfi \
    --mount=type=bind,from=wolfi-packaging,target=/recipe \
    sh /recipe/util-linux/source.sh
RUN --network=none --mount=type=bind,from=wolfi-source,target=/wolfi \
    --mount=type=bind,from=wolfi-packaging,target=/recipe \
    --mount=type=tmpfs,target=/root/.abuild \
    sh /recipe/package.sh util-linux-misc

FROM wolfi AS assembled

RUN --mount=type=bind,from=packager,source=/packages,target=/packages \
    apk add --no-cache --keys-dir /packages graphviz ttf-dejavu bash coreutils /packages/*.apk mount \
    && dot -c \
    && for tool in sh bash base64 setsid mount unshare mkdir cat rm sleep; do \
         command -v "$tool" >/dev/null || exit 1; \
       done \
    && unshare --help | grep -q -- --map-user \
    && unshare --help | grep -q -- --map-group

FROM assembled AS flattened
# Read the image snapshot rather than the build container's runtime device mounts.
RUN --mount=type=bind,from=assembled,target=/source \
    set -o pipefail && mkdir /rootfs \
    && tar -C /source --exclude='./dev/*' -cf - . | tar -C /rootfs -xf -

FROM scratch
# ACAS supplies runtime devices and rejects device nodes embedded in image layers.
COPY --from=flattened /rootfs/ /
ENV PATH=/usr/local/sbin:/usr/local/bin:/usr/bin:/usr/sbin:/sbin:/bin \
    SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt
LABEL org.opencontainers.image.description="Graphviz DOT-to-PNG renderer for Linux/amd64. Usage, verification and support: https://github.com/sokolaidev/maf-extensions/blob/main/images/graphviz-sandbox/README.md"
CMD ["/bin/sh"]
