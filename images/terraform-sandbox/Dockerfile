# The initial supported guest platform is Linux amd64. Build each engine separately.
ARG ENGINE=terraform
FROM golang:1.27.5-alpine@sha256:5f45016684b61f62471a0fb44e9f5db16a4583df2cd2897c8e601123415c124d AS opentofu-build
ENV CGO_ENABLED=0 GOTOOLCHAIN=local
RUN apk add --no-cache git python3
COPY Dockerfile image.json install.py build_opentofu.py build_go.py /recipe/
RUN python3 /recipe/build_opentofu.py && go clean -cache -modcache

FROM golang:1.27.5-alpine@sha256:5f45016684b61f62471a0fb44e9f5db16a4583df2cd2897c8e601123415c124d AS terraform-build
ENV CGO_ENABLED=0 GOTOOLCHAIN=local
RUN apk add --no-cache git python3
COPY Dockerfile image.json install.py build_terraform.py build_go.py /recipe/
RUN python3 /recipe/build_terraform.py && go clean -cache -modcache

FROM cgr.dev/chainguard/wolfi-base:latest@sha256:94fa13e26d449f7d78dbcd02d12ea37a0da80d24fcc3e1f17b95d515dec607a7 AS wolfi
RUN apk upgrade --no-cache \
    && apk add --no-cache 'libcrypt1-2.44>=2.44-r34' 'ld-linux-2.44>=2.44-r34' 'glibc-2.44-locale-posix>=2.44-r34' 'glibc-2.44>=2.44-r34' 'openssl-4.0-libssl>=4.0.4-r0' 'openssl-4.0-libcrypto>=4.0.4-r0' 'libbrotlicommon1>=1.2.0-r7' 'libbrotlidec1>=1.2.0-r7' 'libbrotlienc1>=1.2.0-r7'

FROM wolfi AS wolfi-source
RUN apk add --no-cache python-3.14

FROM scratch AS wolfi-packaging
FROM alpine:3.24@sha256:be2656061b536c1883c4034790e21d0a09c5aaaf51968b89368a3c0371ea2c9a AS packager
RUN apk add --no-cache abuild
RUN --network=none --mount=type=bind,from=wolfi-source,target=/wolfi \
    --mount=type=bind,from=wolfi-packaging,target=/recipe \
    --mount=type=tmpfs,target=/root/.abuild \
    sh /recipe/package.sh python-3.14-base

FROM wolfi AS runtime
RUN --mount=type=bind,from=packager,source=/packages,target=/packages \
    apk add --no-cache --keys-dir /packages /packages/*.apk ca-certificates-bundle \
    && python3 -c "import ssl, sys; assert sys.version_info[:2] == (3, 14); assert ssl.HAS_PSK" \
    && mkdir -p /usr/local/bin \
    && ln -s /usr/bin/python3 /usr/local/bin/python3
ARG TARGETARCH
ARG ENGINE=terraform
ARG PROFILE=builtin
ARG ENGINE_VERSION
ARG PROVIDER_MANIFEST=image.json
COPY Dockerfile image.json /opt/maf-terraform/
COPY ${PROVIDER_MANIFEST} /opt/maf-terraform/
COPY install.py /opt/maf-terraform/install.py

FROM runtime AS terraform-image
COPY --from=terraform-build /out/ /opt/maf-terraform/source-build/
RUN test "$TARGETARCH" = amd64 \
    && python3 -I /opt/maf-terraform/install.py "$ENGINE" "$PROFILE" "$ENGINE_VERSION" /opt/maf-terraform/source-build \
    && rm /opt/maf-terraform/source-build/terraform /opt/maf-terraform/install.py

FROM runtime AS opentofu-image
COPY --from=opentofu-build /out/ /opt/maf-terraform/source-build/
RUN test "$TARGETARCH" = amd64 \
    && python3 -I /opt/maf-terraform/install.py "$ENGINE" "$PROFILE" "$ENGINE_VERSION" /opt/maf-terraform/source-build \
    && rm /opt/maf-terraform/source-build/tofu /opt/maf-terraform/install.py

FROM ${ENGINE}-image AS assembled
COPY runner.py /opt/maf-terraform/runner.py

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
ARG ENGINE=terraform
ARG ENGINE_VERSION
LABEL org.opencontainers.image.version="${ENGINE_VERSION}" \
      ai.sokol.maf.engine="${ENGINE}" \
      ai.sokol.maf.engine.version="${ENGINE_VERSION}"
# docker exec invokes the launcher; the image entrypoint does not accept workload arguments.
CMD ["sleep", "infinity"]
