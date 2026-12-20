FROM cgr.dev/chainguard/wolfi-base:latest@sha256:94fa13e26d449f7d78dbcd02d12ea37a0da80d24fcc3e1f17b95d515dec607a7
LABEL org.opencontainers.image.title="Hyperlight AKS probe" \
      org.opencontainers.image.description="Scoped Hyperlight verification application with pinned workspace dependencies" \
      org.opencontainers.image.documentation="https://github.com/sokolaidev/maf-extensions/blob/main/images/hyperlight-sandbox/README.md"

RUN apk upgrade --no-cache \
    && apk add --no-cache 'libcrypt1-2.44>=2.44-r34' 'ld-linux-2.44>=2.44-r34' 'glibc-2.44-locale-posix>=2.44-r34' 'glibc-2.44>=2.44-r34' 'openssl-4.0-libssl>=4.0.4-r0' 'openssl-4.0-libcrypto>=4.0.4-r0' python-3.14 py3.14-pip libstdc++ openssl \
       'libbrotlicommon1>=1.2.0-r7' 'libbrotlidec1>=1.2.0-r7' 'libbrotlienc1>=1.2.0-r7' \
    && python3 -c "import ssl, sys; assert sys.version_info[:2] == (3, 14); assert ssl.HAS_PSK" \
    && python3.14 -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY requirements.txt /opt/requirements.txt
COPY wheels/ /opt/wheels/
RUN python -m pip install --no-cache-dir --require-hashes -r /opt/requirements.txt \
    && python -m pip install --no-cache-dir --no-deps /opt/wheels/*.whl \
    && python -m pip check
COPY probe.py /opt/hyperlight-probe.py
COPY .dockerignore Dockerfile build-inputs.json source.json verify.py /opt/
USER 65534:65534
CMD ["python", "-I", "-u", "-m", "maf_sandbox_hyperlight._pod_supervisor", "python", "-I", "-u", "/opt/hyperlight-probe.py"]
