FROM python:3.14.11-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0 AS assembled
RUN groupadd --gid 10001 app && useradd --no-log-init --create-home --uid 10001 --gid 10001 app

# ACAS rejects device nodes even in lower layers.
FROM assembled AS flattened
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
RUN --mount=type=bind,from=assembled,target=/source \
    mkdir /rootfs && tar -C /source --exclude='./dev/*' -cf - . | tar -C /rootfs -xf -

FROM scratch
COPY --from=flattened /rootfs/ /
ENV PATH=/usr/local/bin:/usr/local/sbin:/usr/sbin:/usr/bin:/sbin:/bin \
    SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt \
    LANG=C.UTF-8
LABEL org.opencontainers.image.description="Non-root Python guest for ACAS conformance. https://github.com/sokolaidev/maf-extensions/blob/main/images/python-nonroot/README.md"
USER 10001:10001
CMD ["python3"]
