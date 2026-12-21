FROM cgr.dev/chainguard/wolfi-base:latest@sha256:94fa13e26d449f7d78dbcd02d12ea37a0da80d24fcc3e1f17b95d515dec607a7 AS assembled

ARG BICEP_VERSION=v0.50.24
# SHA-256 of that version's bicep-linux-x64; bump it with BICEP_VERSION.
ARG BICEP_SHA256=34ed5bae619f0f3ed2a131ea8b297a4a7236ca848ff31118a36732b52885a01f

# Without `icu` the Bicep CLI aborts at startup: "Couldn't find a valid ICU package".
RUN apk upgrade --no-cache && apk add --no-cache ca-certificates-bundle icu libstdc++ libssl3 \
    && apk add --no-cache --virtual .bicep-download curl \
    && mkdir -p /usr/local/bin \
    && curl -fsSL -o /usr/local/bin/bicep \
        "https://github.com/Azure/bicep/releases/download/${BICEP_VERSION}/bicep-linux-x64" \
    && echo "${BICEP_SHA256}  /usr/local/bin/bicep" | sha256sum -c - \
    && chmod +x /usr/local/bin/bicep \
    && apk del --no-cache .bicep-download

# Fallback policy for clients that do not stage a configuration.
COPY bicepconfig.json /maf-sandbox/work/bicepconfig.json
COPY BICEP-LICENSE /usr/share/licenses/bicep/LICENSE

FROM assembled AS flattened
# Read the image snapshot rather than the build container's runtime device mounts.
RUN --mount=type=bind,from=assembled,target=/source \
    set -o pipefail && mkdir /rootfs \
    && tar -C /source --exclude='./dev/*' -cf - . | tar -C /rootfs -xf -

FROM scratch
# ACAS supplies runtime devices and rejects device nodes embedded in image layers.
COPY --from=flattened /rootfs/ /
ENV PATH=/usr/local/sbin:/usr/local/bin:/usr/bin:/usr/sbin:/sbin:/bin \
    SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt \
    LC_ALL=C
