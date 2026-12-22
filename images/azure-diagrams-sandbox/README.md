# Azure Diagrams runtime

This experimental Linux/amd64 image contains Python Diagrams 0.25.1, native Graphviz with PNG plugins, Pillow, local Azure service icons and DejaVu Sans. No renderer installation or asset download happens during tool calls. The `azure-diagrams` release profile serves `maf-sandbox-diagram`. For DOT input alone, use the separate [Graphviz image](../graphviz-sandbox/README.md).

## Selecting a release

Check the [release catalogue](https://sokolaidev.github.io/maf-extensions/) for a completed `azure-diagrams` release with delivered evidence. Until one is available, build locally. Follow the [verification procedure](../../docs/security/container-image-releases.md#evidence-and-verification) with the selected source, version and digests. Review the current vulnerability assessment and the notices below before use.

Pin the verified registry manifest as `ghcr.io/sokolaidev/maf-extensions/azure-diagrams@sha256:<digest>`. Pull that reference before starting Docker with closed guest networking. For ACAS, import the same reference into the target sandbox group and supply the exact imported reference to the sample. Docker qualification and the saved-layer check leave live ACAS execution to a separate test.

The release check runs the SDK fixtures against the exact image ID, verifies UID/GID 10001 and closed guest networking, decodes PNGs after disposal and checks the unsupported-glyph refusal. The scanner requires inventory entries for native Graphviz, Fontconfig, DejaVu, Python Diagrams, the Python Graphviz binding and Pillow. The monitor repeats this inventory check on published digests.

## Build and qualify

From the repository root:

```bash
docker build --platform linux/amd64 -t maf-azure-diagrams:local -f images/azure-diagrams-sandbox/Dockerfile .
uv sync --locked
uv run python scripts/check_azure_diagrams.py --image maf-azure-diagrams:local --output out/azure-diagrams
```

The build requires registry, APK and PyPI access. The qualification harness uses a reachable controlled TCP endpoint and checks that every diagram sandbox has Docker networking disabled and cannot reach it. It reads stored PNGs after call disposal and retains fixtures, image identity, runtime versions, asset hashes, output hashes and lifecycle evidence. Inspect the saved images as well: decoding and a nonblank bitmap are not visual acceptance. Use a fresh output directory for each run.

The Dockerfile pins the base digest, Python, Graphviz, Fontconfig and font packages. `requirements.txt` pins every Python distribution and wheel hash for CPython 3.14 on Linux/amd64. Transitive APK security dependencies come from the build-time repository; `/opt/maf-azure-diagrams/apk-packages.txt` records the installed versions. An image digest identifies that assembled runtime; the recipe alone is not a byte-for-byte rebuild guarantee. Pin an approved digest in production host configuration.

Docker and ACAS share one runtime with UID/GID 10001. The image provides a writable `/maf-sandbox/work` for guest staging and output. See the [ACAS import and sample instructions](../../samples/experimental/azure_diagrams/README.md#azure-container-apps-sandboxes-acas).

The build probe runs as UID 10001 with a temporary font cache. Each call uses a cache inside its own writable directory. `/opt/maf-azure-diagrams/runtime.json` records Python and distribution versions, Graphviz identity, font coverage and hashes of required icons, font and executable. Every call verifies the manifest and performs a small native PNG render before graph data is staged.

## Native runtime preparation

For a non-containerized backend, provision a trusted POSIX runtime root containing Python 3.12–3.14, `diagrams==0.25.1`, its dependencies, Pillow, native `dot`, PNG plugins/shared libraries, Fontconfig and DejaVu Sans. Preserve installed distribution metadata and the Diagrams `resources` tree. Use the image requirements only on its declared platform; resolve and retain hashes appropriate to another Python/platform during preparation. Copy `_runner.py` as `runner.py` and `_graph.py` from the installed kind into `/opt/maf-azure-diagrams` **inside that runtime**. Then run its own Python to generate the manifest:

```bash
python3 -I -c "import runpy; runpy.run_path('/opt/maf-azure-diagrams/runner.py')['prepare_manifest']()"
```

Run the probe from a writable scratch directory with the runtime's normal unprivileged identity:

```bash
python3 -I /opt/maf-azure-diagrams/runner.py probe --timeout 15
```

These are administrator preparation commands, not commands exposed to the model. Install and prepare before closing runtime egress; keep the runtime immutable while calls run. A `dot` on the outer host does not satisfy the guest check. A missing manifest, binary, import, icon, font or usable PNG plugin produces an incomplete tool result; the kind neither installs nor falls back to another renderer. Reprepare and requalify after changing the runtime.

## Notices and support

Python distribution licenses remain in installed metadata. Graphviz and native packages retain their upstream licensing. `DEJAVU-LICENSE` and the referenced Azure guidance's MIT notice are included separately; Azure service artwork retains its upstream usage terms. The guidance revision is `d7513005f62ad8042c36987cd7da515a114701d1`, independent of the Diagrams library pin.

See the [kind's support matrix](../../docs/sandbox/kinds/azure-diagrams.md) and [experimental consumer sample](../../samples/experimental/azure_diagrams/README.md). Runtime provisioning, guest networking, model/control-plane traffic and host artifact delivery are separate boundaries.
