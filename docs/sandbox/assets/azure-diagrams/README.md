# Diagrams/Graphviz fixture evidence

## Published image and packages

On 2026-12-23 the [consumer sample](../../../../samples/experimental/azure_diagrams/README.md) ran all three fixtures with published wheels on Docker 29.8.2 (Linux/amd64, WSL2, Python 3.13.15). The [release](https://github.com/sokolaidev/maf-extensions/releases/tag/image-azure-diagrams-v0.1.0) was pinned to `ghcr.io/sokolaidev/maf-extensions/azure-diagrams@sha256:231616a8577e1a9947571a72022e8e4e97aa34b24536c226d1c989aa54e2e221`. Each call reported disposal as `gone`. Decoding the stored file afterwards reproduced the dimensions and SHA-256 of the visually reviewed image below.

[ACAS promotion](https://github.com/sokolaidev/maf-extensions/actions/runs/51345415910) and the [published-package ACAS check](https://github.com/sokolaidev/maf-extensions/actions/runs/51359273990/job/158674964279) exercised the imported digest. The latter ran from `898275c2` and checked UID/GID 10001, default deny with no exceptions, a proxy denial (HTTP 403 with `x-deny-reason`) for `https://mcr.microsoft.com/v2/` in each guest and a service 404 after deletion before decoding the three PNGs. See the [ACAS results](../../research/acas-backend.md#non-root-diagram-outputs-on-azure) for the matching hashes.

Both paths used `maf-sandbox` 0.57.0 and `maf-sandbox-diagram` 0.2.0. Docker used `maf-sandbox-docker` 0.33.0. ACAS used `maf-sandbox-acas` 0.35.0 and `azure-containerapps-sandbox` 1.0.0b3. The sample requests closed egress. The separate network probes below and in the ACAS test establish which destinations were actually checked.

## Docker controls

The [published Docker results](published-docker.json) summarize a separate run of the checkout harness against the pinned digest with published wheels on 2026-12-23. The manifest matched the `runtime` object in [native-report.json](native-report.json) exactly. Five distinct non-root guests ran with Docker networking disabled. No scoped container or control network survived cleanup.

The source-checkout runs on 2026-12-19 and 2026-12-20 used a local build. [docker-report.json](docker-report.json) records the local image identifier, backend/package versions, Python 3.14.11, Diagrams 0.25.1, Graphviz 16.1.3, Fontconfig-selected DejaVu Sans and required asset hashes.

Both Docker runs used container isolation, closed networking, 512 MiB memory, one CPU and a non-root guest. In each run, a bridge container reached the control container's TCP endpoint and all five diagram guests failed to reach it. Each call had a distinct instance and completed cleanup before retained PNGs were decoded. The repeated web graph had identical output bytes; the unsupported glyph produced a content refusal and no PNG. These checks cover this network configuration and controlled TCP destination, not every possible bypass on every backend.

## Native runtime controls

On 2026-12-23 the [native harness](../../../../scripts/check_azure_diagrams_native.py) ran with the locked workspace packages from `898275c2`, Python 3.13.15, `maf-sandbox-bubblewrap` 0.8.0 and Bubblewrap 0.11.1 on WSL2 Linux. A temporary user service delegated CPU, memory and process controllers. The disposable runtime came from the pinned image above. [native-report.json](native-report.json) includes the guest manifest, fault cases and cleanup results. Host Graphviz 14.1.2 laid out a control graph even while the guest lacked `dot`. Only the prepared and restored guest runtimes with Graphviz 16.1.3 rendered the web fixture, both matching the reviewed PNG.

All 15 faulty PNG calls returned incomplete before the host wrote `graph.json` and delivered no file. Cases included absent, non-executable and broken Graphviz, a missing PNG plugin, missing imports or assets, icon and manifest corruption, invalid font coverage, timeout and excessive diagnostics. The same runtime exercised draw.io automatic layout with six failing controls between two successful calls. Each of the 25 guests failed to reach a host-loopback TCP listener reachable from the host. Each call left no ownership record or guest cgroup. This probe covers loopback isolation only.

## Model selection

The [selection report](selection-report.json) records five independent Azure OpenAI Chat Completions requests on 2026-12-23 using `gpt-6-luna-2026-09-22`, Python 3.13.12 and published tool definitions. Each request used automatic tool choice, reasoning effort `none`, default temperature, a 4,096-token completion limit and no retries. The [evaluation](../../../../samples/experimental/azure_diagrams/evaluate_selection.py) checked only the first response and never executed model-supplied arguments. For draw.io XML it used the installed renderer's structural checks on every page, including cell IDs, parents, geometry and edge endpoints. For pages missing vertex geometry, the evaluator checks eligibility for automatic layout, including the limits of 200 vertices and 600 edges per flat graph. Groups require complete geometry. The evaluation does not run Graphviz or check the rendered appearance.

| Request | Single observed call | Argument check |
|---|---|---|
| Fresh Azure PNG | `create_azure_diagram` | Valid graph connecting App Service to Azure SQL Database |
| Editable document | `create_drawio` | XML with vertices and an edge |
| Native geometry | `create_drawio` | Requested position and dimensions |
| Existing document to PNG | `export_drawio` | Exact stored reference `orders.drawio` |
| Manuscript flow outside the Azure catalog | `create_drawio` | XML with vertices and an edge |

All five choices matched the expected tool. One response per prompt gives no estimate of reliability across models or prompts. Rendering and delivery are tested separately.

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

The native harness deliberately modifies a **disposable** runtime between calls and restores each file. It requires working Graphviz on the outer host for the positive control, a `.maf-diagrams-qualification` marker in that root, plus an existing private state directory and cgroup delegation. Never mark a shared serving runtime disposable. It does not create host delegation or install dependencies.

## Status

| Work | State | Tracking |
|---|---|---|
| Backend, visual and model-selection qualification | Qualified for the configurations above | [#1661](https://github.com/sokolaidev/maf-extensions/issues/1661) (closed) by [#3667](https://github.com/sokolaidev/maf-extensions/pull/3667) (merged) |
