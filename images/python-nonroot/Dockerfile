FROM cgr.dev/chainguard/wolfi-base:latest@sha256:94fa13e26d449f7d78dbcd02d12ea37a0da80d24fcc3e1f17b95d515dec607a7 AS wolfi
RUN apk upgrade --no-cache \
    && apk add --no-cache 'libcrypt1-2.44>=2.44-r34' 'ld-linux-2.44>=2.44-r34' 'glibc-2.44-locale-posix>=2.44-r34' 'glibc-2.44>=2.44-r34' 'openssl-4.0-libssl>=4.0.4-r0' 'openssl-4.0-libcrypto>=4.0.4-r0'

FROM wolfi AS wolfi-source
RUN apk add --no-cache python-3.14=3.14.11_git20261216-r0

FROM scratch AS wolfi-packaging
FROM alpine:3.24@sha256:be2656061b536c1883c4034790e21d0a09c5aaaf51968b89368a3c0371ea2c9a AS packager
RUN apk add --no-cache abuild
RUN --network=none --mount=type=bind,from=wolfi-source,target=/wolfi \
    --mount=type=bind,from=wolfi-packaging,target=/recipe \
    --mount=type=tmpfs,target=/root/.abuild \
    sh /recipe/package.sh python-3.14-base

FROM wolfi AS assembled
RUN --mount=type=bind,from=packager,source=/packages,target=/packages \
    apk add --no-cache --keys-dir /packages /packages/*.apk \
    && addgroup -g 10001 app && adduser -D -u 10001 -G app app

# ACAS rejects device nodes even in lower layers.
FROM assembled AS flattened
RUN --mount=type=bind,from=assembled,target=/source \
    set -o pipefail && mkdir /rootfs \
    && tar -C /source --exclude='./dev/*' -cf - . | tar -C /rootfs -xf -

FROM scratch
COPY --from=flattened /rootfs/ /
ENV PATH=/usr/local/sbin:/usr/local/bin:/usr/bin:/usr/sbin:/sbin:/bin \
    SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt
LABEL org.opencontainers.image.description="Non-root Python guest for ACAS conformance. https://github.com/sokolaidev/maf-extensions/blob/main/images/python-nonroot/README.md"
USER 10001:10001
CMD ["python3"]
