# Non-root Python fixture for ACAS

The [ACAS conformance suite](../../packages/maf-sandbox-acas/tests/test_acas_e2e.py) uses this Linux/amd64 guest to check file access and working directory permissions. The [Dockerfile](Dockerfile) pins the shared Wolfi base by digest and the Python 3.14 package by version. Direct builds use the [shared recipe](../DEPENDENCIES.md#sqlite-in-new-images) with `docker build --build-context wolfi-packaging=images/wolfi-runtime images/python-nonroot` from the repository root. It creates user `app` with UID and GID 10001 and leaves the root directory owned by root.

## Upgrade and verify

1. Update the Python APK pin in the Dockerfile and review shared Wolfi base changes with the other images. For a new Python minor, also update the [guest probe](../../scripts/python_nonroot.py) and its tests. Keep the existing live pin while the candidate is under review.
2. Follow the [container release procedure](../../docs/security/container-image-releases.md) for profile `python-nonroot`. The image has its own release version. Docker qualification checks Python, the effective user and group, file access in the work directory and lack of write access to `/`. The release also checks the saved layers, scans the image and verifies an anonymous pull.
3. After delivery, [Publish ACAS image](../../.github/workflows/publish-acas-image.yml) imports the GHCR digest and runs the same probe in a guest-created directory under `/tmp`. Promotion requires verified sandbox disposal and a stable snapshot. The workflow replaces `live-verify`'s existing `ACAS_SANDBOX_NONROOT_IMAGE` with the full digest reference.
4. Run [live conformance](../../.github/workflows/conformance-live.yml) and confirm the non-root tests ran. Import and probe failures leave the previous pin in place. Retry [ACAS publication](../../docs/maintainers.md#publishing-acas-images) for the delivered profile after correcting the failure.

The daily and release preflights compare managed references to the authenticated catalogue. An unset variable skips the optional tests. For first-time setup, follow the [environment instructions](../../docs/maintainers.md#publishing-acas-images).
