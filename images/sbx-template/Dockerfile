# /maf-sandbox goes because the backend mounts the workspace there and refuses an image that has it.
# A base whose unshare cannot map ids fails here, not at acquire.
ARG BASE
FROM ${BASE} AS wolfi-source
USER root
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

FROM ${BASE} AS bicep
USER root
RUN --mount=type=bind,from=packager,source=/packages,target=/packages \
    rm -rf /maf-sandbox \
    && apk add --no-cache --keys-dir /packages bash mount umount coreutils shadow /packages/*.apk \
    && unshare --map-user=0 --map-group=0 --help >/dev/null

FROM ${BASE}
USER root
RUN rm -rf /maf-sandbox \
    && if command -v tdnf >/dev/null; then \
         tdnf install -y bash util-linux coreutils shadow-utils && tdnf clean all; \
       elif command -v apt-get >/dev/null; then \
         apt-get update && apt-get install -y --no-install-recommends bash util-linux mount \
         && rm -rf /var/lib/apt/lists/*; \
       elif command -v apk >/dev/null && apk info -e maf-namespace-tools >/dev/null; then \
         apk add --no-cache bash mount umount coreutils shadow; \
       elif command -v apk >/dev/null; then \
         apk add --no-cache bash util-linux-misc mount umount coreutils shadow; \
       else \
         echo "the base image has no supported package manager (tdnf, apt-get, apk)" >&2 && exit 1; \
       fi \
    && { unshare --map-user=0 --map-group=0 --help >/dev/null \
         || { echo "this base's unshare has no --map-user or --map-group, which the backend needs" >&2; \
              exit 1; }; }
