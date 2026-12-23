# Azure architecture PNGs

`maf-sandbox-diagram` exposes `create_azure_diagram(graph)`. It constructs real [Python Diagrams](https://github.com/mingrammer/diagrams) nodes, clusters and edges and renders through native Graphviz. A bounded, versioned graph is the only model input. The host chooses the runtime, direction, execution deadline and `OutputSink`; the result is a saved PNG reference.

## Selection alongside draw.io

Keep separate kinds and schemas. A service graph expresses relationships for automatic layout; draw.io XML expresses an editable document and native geometry/styles. Combining them behind a generic diagram kind would still require an engine-specific input discriminator and runtime capabilities, while obscuring which artifact a call produces. The two factories use the same router/context/sink pattern and can attach together.

| Request | Tool |
|---|---|
| Fresh Azure architecture PNG within the catalog/schema | `create_azure_diagram`: one graph-to-layout-to-PNG call |
| Editable `.drawio` file | `create_drawio` |
| Precise draw.io geometry, native shapes or styles | `create_drawio` |
| Export an existing stored `.drawio` document | `export_drawio` |
| Services or diagrams outside this catalog | Assess draw.io's supported contract or another host-provided tool; do not invent service IDs |

PNG creation is easier through the new kind when editing a draw.io document is unnecessary: no model-authored draw.io intermediate or separate export call is required. Draw.io also has Azure icons and PNG export. This distinction is workflow guidance, not a measured speed, memory or universal visual-quality advantage. The installed tool description carries the same guidance, catalog and example.

## Contract and failure behavior

The [package README](../../../packages/maf-sandbox-diagram/README.md) defines the schema and factory. Version 1 accepts 24 catalog services, directed edges, repeated service instances and groups nested at most three levels. Limits are 60 nodes, 120 edges, 16 groups and 64 KiB input; labels allow three lines of 48 characters each. Unknown fields, remote assets, paths, arbitrary attributes, Python and DOT are not inputs.

The spec requires POSIX `EXEC`, `FILES_IN`, `FILES_OUT` and call isolation, with `Egress.CLOSED`, no allowlist and no host tools. Before staging the requested graph, the fixed guest runner checks its prepared manifest, Python imports, all catalog icons, font and executable hashes, Graphviz version, font resolution and a small native PNG render. It never uses the outer host's Graphviz, installs dependencies or widens networking. Every call performs a fresh check; no success cache outlives runtime replacement.

Content outside the graph/font/size contract completes with verdict `refused`. Missing or broken prerequisites, renderer errors, timeouts and artifact-delivery failures are incomplete results. `created` means a bounded PNG was delivered, not that the architecture is correct. Guest output stays untrusted; core owns call attribution, outward-flow checks and cleanup reporting. Cancellation propagates through the core's disposal path.

Framework calls validate the original graph before type coercion or field removal; malformed arguments may be rejected at that boundary before a tool body runs. Direct Python calls to the body retain its explicit `refused` result. Both paths reject unsupported fields without acquiring a sandbox.

The runner limits native diagnostics, execution time, file bytes, PNG axes and pixel count. It measures layout before raster allocation and decodes the final PNG before collection. Labels and icons occupy separate table rows; user text is escaped and only catalog-owned local image paths enter generated Graphviz source. Output is at most 8 MiB, 4096 pixels per axis and 12 megapixels. The renderer refuses unsupported font characters instead of silently substituting missing glyph boxes. Dense graphs can still have crossing edges; split systems into smaller views where that harms readability.

Draw.io's Graphviz-dependent automatic layout now checks `dot -V` and a bounded PNG smoke render in the actual guest before laying out content. Preserved geometry that needs no Graphviz remains independent of that check. Existing draw.io desktop-export prerequisites remain separately owned by its export runtime.

## Runtime and qualification

The [image recipe](../../../images/azure-diagrams-sandbox/README.md) bakes in native Graphviz, pinned Python dependencies, icons and fonts. It records exact installed runtime versions and required asset hashes. Native backends need equivalent preparation inside their own runtime root and an administrator-generated manifest. Build/provisioning downloads happen outside tool calls. Model/control-plane traffic and host artifact delivery are separate from closed guest networking.

| Backend/configuration | Evidence and limits |
|---|---|
| Docker, local Linux/amd64 image, container isolation, 512 MiB/1 CPU | Real fixture rendering, stored-byte read-back after disposal, distinct call instances, repeated-call checks and controlled TCP-denial evidence retained; no image publication claim |
| Bubblewrap 0.7.0 / Bubblewrap executable 0.11.1 on WSL2 Linux, separately prepared runtime and delegated cgroups | Real render/read-back; missing/non-executable dot, missing import/icon/font/manifest/PNG plugin, corrupt manifest, timeout, oversized diagnostics and restored-runtime tests; reachable host-loopback control denied inside each guest. Other bypass surfaces remain unqualified |
| ACAS, imported Wolfi image, UID/GID 10001 | [Release qualification](../../maintainers.md#publishing-acas-images) checks the imported digest before updating `MAF_ACAS_DIAGRAM_IMAGE`. [Sample and opt-in test](../../../samples/experimental/azure_diagrams/README.md#azure-container-apps-sandboxes-acas) with microVM isolation and closed guest egress. [Live evidence](../research/acas-backend.md#non-root-diagram-outputs-on-azure) covers three PNGs identical to Docker, HTTPS denial in each rendering guest and independent confirmation of deletion |
| WSLC, Docker Sandboxes, other EXEC backends | Unqualified for this kind; require their own prepared artifacts and native, file, network and lifecycle checks |
| Direct Hyperlight without native EXEC | Unsupported; rejected by capability admission |

Run the [experimental consumer sample](../../../samples/experimental/azure_diagrams/README.md) for a direct call. Run `uv run python scripts/check_azure_diagrams.py --image <prepared-image> --output <fresh-directory>` for retained Docker evidence. The harness resolves image identity, verifies actual Docker network configuration, uses a reachable TCP control endpoint, decodes PNGs after disposal and checks no scoped container survives. It does not qualify every network bypass or fault mode on other backends.

Representative retained artifacts cover a small application, nested clusters, labeled fan-out, a directed cycle, repeated icons, multiline labels and Unicode. Visual inspection is separate from structural PNG checks. The [fixture evidence](../assets/azure-diagrams/README.md) records the exact runtime and reviewed limitations. Protocol-fake tests cover invalid graphs, missing output, limits, timeout/cancellation, stale outputs, sink failure and host cleanup reporting. They are not native failure-injection evidence. Model-selection reliability remains unevaluated; deterministic schema/description tests are not model evaluations.

## Status

| Work | State | Tracking |
|---|---|---|
| Azure diagrams milestone | Open; qualification continues | [#1658](https://github.com/sokolaidev/maf-extensions/issues/1658) (open) |
| Python Diagrams/Graphviz PNG kind | Shipped | [#1659](https://github.com/sokolaidev/maf-extensions/issues/1659) (closed) by [#3574](https://github.com/sokolaidev/maf-extensions/pull/3574) (merged) |
| Prepared offline runtime | Shipped; local image and native preparation contract, publication separate | [#1660](https://github.com/sokolaidev/maf-extensions/issues/1660) (closed) by [#3574](https://github.com/sokolaidev/maf-extensions/pull/3574) (merged) |
| Backend, visual and model-selection qualification | Partial; declared evidence only | [#1661](https://github.com/sokolaidev/maf-extensions/issues/1661) (open) |
