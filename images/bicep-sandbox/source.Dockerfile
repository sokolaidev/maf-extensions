FROM mcr.microsoft.com/dotnet/sdk:10.0.404@sha256:cf3f65c82e25016f002204a1940137934f5a368b4fa7084b6b744b08a4832eff AS build
RUN apt-get update && apt-get install -y --no-install-recommends python3 \
    && rm -rf /var/lib/apt/lists/*
COPY source.json source.Dockerfile dependencies.csproj /build/
COPY --from=scripts bicep_source.py container_image_inputs.py /build/
RUN --mount=type=cache,target=/root/.nuget/packages \
    python3 /build/bicep_source.py --policy /build/source.json --output /out

FROM cgr.dev/chainguard/wolfi-base:latest@sha256:94fa13e26d449f7d78dbcd02d12ea37a0da80d24fcc3e1f17b95d515dec607a7 AS assembled
RUN apk upgrade --no-cache && apk add --no-cache 'libcrypt1-2.44>=2.44-r34' 'ld-linux-2.44>=2.44-r34' 'glibc-2.44-locale-posix>=2.44-r34' 'glibc-2.44>=2.44-r34' 'openssl-4.0-libssl>=4.0.4-r0' 'openssl-4.0-libcrypto>=4.0.4-r0' ca-certificates-bundle icu libstdc++ libssl3
COPY --from=build /out/bicep /usr/local/bin/bicep
COPY --from=build /out/build.json /usr/share/maf-bicep/build.json
COPY --from=build /out/NOTICE /usr/share/licenses/bicep/NOTICE
COPY BICEP-LICENSE /usr/share/licenses/bicep/LICENSE
COPY bicepconfig.json /maf-sandbox/work/bicepconfig.json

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
LABEL dev.sokolai.maf.bicep.route="source"
