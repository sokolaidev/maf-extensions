# Diagrams/Graphviz fixture evidence

These are locally qualified source-checkout artifacts from 2026-12-19 with a Docker rerun on 2026-12-20, not published-image, production or model-selection qualification. [docker-report.json](docker-report.json) records the local image identifier, backend/package versions, Python 3.14.11, Diagrams 0.25.1, Graphviz 16.1.3, Fontconfig-selected DejaVu Sans and required asset hashes. [native-report.json](native-report.json) records separate Bubblewrap execution and fault-injection results from a disposable exported runtime directory.

The Docker configuration uses container isolation, closed networking, 512 MiB memory, one CPU and a non-root guest. The control container's TCP endpoint was reachable from another bridge container and unreachable from all five diagram guests. Each call had a distinct instance and completed cleanup before retained PNGs were decoded. The repeated web graph had identical output bytes; the unsupported glyph produced a content refusal and no PNG. These checks cover this network configuration and controlled TCP destination, not every possible bypass on every backend.

The Bubblewrap run used a temporary user-scoped systemd service with delegated CPU, memory and process controllers. Its runtime directory came from the earlier non-root image export. The Docker rerun used the same filesystem layer and reproduced the same manifest and PNG hashes. The host used Python 3.13.15, backend 0.7.0 and Bubblewrap 0.11.1. The native harness separately verified success, missing/non-executable Graphviz, missing imports/assets/manifest/PNG plugin, an undecodable icon with matching manifest hash and valid chunk checksums, corrupt manifest, empty/malformed/mismatched font coverage, probe timeout and diagnostic overflow, followed by restored success. No failure delivered an artifact, and each call left no ownership record or guest cgroup. Host-loopback reachability had a positive host control and was denied in each guest. The outer host had no Graphviz, so a present-on-host/absent-in-guest control remains unqualified. The same native run checks draw.io automatic layout against installed, missing/non-executable Graphviz, missing PNG plugin, probe timeout, oversized diagnostics and restored-runtime cases. Model selection remains unrun.

## Visual inspection

The three PNGs below were inspected directly at their rendered resolution. They contain recognizable intact service icons, readable unclipped labels, distinct cluster boundaries and no label/icon overlaps. The fan-out graph contains crossing edges and substantial whitespace; it remains legible at full resolution, but automatic layout is not a guarantee of ideal placement for dense graphs. No comparative performance or visual-quality claim against draw.io was tested.

| Fixture | Features | Dimensions |
|---|---|---|
| [web.png](web.png) | Gateway, grouped application and database, labeled connections | 1337 × 667 |
| [nested.png](nested.png) | Nested groups, repeated Functions, directed retry cycle, multiline label and accented Unicode | 1527 × 1573 |
| [fanout.png](fanout.png) | Seven services, eleven connections, repeated Container Apps and a long multiline label | 2243 × 1252 |

![Small web application](web.png)

![Nested event-processing platform](nested.png)

![Container application fan-out](fanout.png)

Fixtures ship with the Python package under `maf_sandbox_diagram/examples`. The runner settings are left-to-right layout, 144 DPI, DejaVu Sans with 10-point edge labels, half-inch outer padding, 0.9-inch node separation, 1.1-inch rank separation, spline edges and separate icon/label rows. The [Docker harness](../../../../scripts/check_azure_diagrams.py) and [native harness](../../../../scripts/check_azure_diagrams_native.py) reproduce the automated evidence; review images again after runtime or layout changes.

The native harness deliberately modifies a **disposable** runtime between calls and restores each file. It requires a `.maf-diagrams-qualification` marker in that root, plus an existing private state directory and cgroup delegation. Never mark a shared serving runtime disposable. It does not create host delegation or install dependencies.

## Status

| Work | State | Tracking |
|---|---|---|
| Backend, visual and model-selection qualification | Partial; local Docker and Bubblewrap evidence retained, model evaluation pending | [#1661](https://github.com/sokolaidev/maf-extensions/issues/1661) (open) |
