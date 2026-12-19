# maf-sandbox-azure-diagrams

[![PyPI](https://img.shields.io/pypi/v/maf-sandbox-azure-diagrams)](https://pypi.org/project/maf-sandbox-azure-diagrams/) [![Python](https://img.shields.io/pypi/pyversions/maf-sandbox-azure-diagrams)](https://pypi.org/project/maf-sandbox-azure-diagrams/) [![License](https://img.shields.io/badge/license-MIT-green)](https://github.com/sokolaidev/maf-extensions/blob/main/packages/maf-sandbox-azure-diagrams/LICENSE)

> **Experimental.** Not yet released. `maf_sandbox_azure_diagrams` may change or be removed without notice and emits `MafSandboxAzureDiagramsExperimentalWarning` on import.

**Experimental, not yet released.** Create Azure architecture PNGs using the actual Python [Diagrams](https://github.com/mingrammer/diagrams) library and native Graphviz inside a sandbox. The host package supplies the graph contract, fixed guest runner and artifact integration; the guest runtime must already contain the renderer, local icons and fonts.

## Attach the tool

```python
from maf_sandbox_azure_diagrams import make_azure_diagram_tools

[create_azure_diagram] = make_azure_diagram_tools(
    router,
    "diagram-designer",
    context,
    sink,
    image=approved_runtime_image,
    direction="LR",
    exec_timeout_seconds=60,
)
```

Construct `router`, `context` and `sink` using the [sandbox host integration guide](https://github.com/sokolaidev/maf-extensions/blob/main/docs/sandbox/hosts.md). The host selects the runtime, direction, execution deadline and output destination. The model supplies only the graph. Use a per-call sink policy when retaining repeated outputs named `azure-diagram.png`.

## Model input

```json
{
  "version": 1,
  "title": "Web application",
  "nodes": [
    {"id": "web", "service": "app-service", "label": "Web"},
    {"id": "db", "service": "sql-database", "label": "Database"}
  ],
  "edges": [{"source": "web", "target": "db", "label": "SQL"}]
}
```

Nodes require `id`, `service` and `label`, with optional `group`. Optional `groups` contain `id`, `label` and optional `parent`. Edges require `source` and `target` node IDs, with optional `label` and `style` (`solid`, `dashed` or `dotted`). Node and group IDs must be unique. Group parents must exist and cannot form cycles; directed edge cycles are allowed. Unknown fields and service IDs are refused.

The installed `CATALOG` mapping and tool description list every accepted service ID. Version 1 includes App Service, Functions, AKS, Container Apps, Container Registry, virtual machines, Application Gateway, Front Door, load balancers, virtual networks, Firewall, Private Endpoint, Cosmos DB, SQL Database, PostgreSQL, Redis, Blob Storage, Data Lake, Service Bus, Event Grid, API Management, Logic Apps, Key Vault and Entra ID. These map to specific classes and local icons in `diagrams==0.25.1`.

Limits are 60 nodes, 120 edges, 16 groups nested at most three levels, and 64 KiB of serialized input. Labels allow at most three lines of 48 characters each. PNG output is bounded to 8 MiB, 4096 pixels per axis and 12 megapixels. The runner checks the provisioned font's glyph coverage and refuses unsupported characters. Automatic layout can still require simpler graphs or shorter labels; rendering does not establish architectural correctness.

## Choose between diagram tools

For a new architecture PNG within this catalog and schema, prefer `create_azure_diagram`. Supply services and connections; Python Diagrams and Graphviz perform layout and PNG rendering in one call. This is the easier authoring path when an editable draw.io document is unnecessary.

Draw.io also supports Azure icons and PNG export. Use `create_drawio` for editable `.drawio` output or draw.io-specific geometry and styling. Use `export_drawio` to export an existing stored draw.io document. Both kinds can attach to the same host through separate tool and kind identities. No speed, memory or universal visual-quality advantage is claimed.

## Runtime and execution contract

The kind requires a POSIX sandbox with native execution, file input/output and call isolation. It declares `Egress.CLOSED`, an empty allowlist and no host tools. Each call probes the actual guest before staging graph data: imports and local assets, `dot -V`, font resolution and a small PNG render. No successful probe is cached. Missing or unusable prerequisites produce an incomplete result with provisioning guidance; calls never install packages, fetch icons or change network policy.

The prepared runtime manifest lives at `/opt/maf-azure-diagrams/runtime.json`. It records Python, installed distributions, Graphviz, font coverage and hashes of required icons, the font and native executable. Runtime preparation happens outside tool calls. Repository images bake in Graphviz and its rendering dependencies. Non-containerized backends must provision the same prerequisites inside their execution environment; Graphviz on the outer host does not satisfy the check.

The fixed guest runner constructs real Diagrams nodes, clusters and edges and supervises native Graphviz. Raw Python, DOT, image URLs and arbitrary attributes are not accepted. The tool delivers a saved PNG reference through the host's `OutputSink`. A valid content refusal completes with verdict `refused`; execution and delivery failures remain incomplete. Output labels and call attribution follow the core sandbox contract.

Backend-neutral implementation is not backend qualification. Docker, Docker Sandboxes, ACAS, WSLC and Bubblewrap configurations require their own prepared-runtime and live evidence. The current direct Hyperlight runtime lacks native execution and cannot serve this kind. There is no draw.io, host-process or replacement-renderer fallback.

## Verification status

Implementation and qualification are tracked in [#1658](https://github.com/sokolaidev/maf-extensions/issues/1658), [#1659](https://github.com/sokolaidev/maf-extensions/issues/1659), [#1660](https://github.com/sokolaidev/maf-extensions/issues/1660) and [#1661](https://github.com/sokolaidev/maf-extensions/issues/1661). This package is under development. A source checkout, successful environment sync or protocol-fake test does not establish published-package, image, live-backend, visual or model-selection qualification.

## License

The host package is MIT licensed. Diagrams, Graphviz, fonts and service icons retain their respective licenses and usage terms. The Azure authoring guidance references [azure-diagrams-skill](https://github.com/cmb211087/azure-diagrams-skill) at revision `d7513005f62ad8042c36987cd7da515a114701d1`; that revision is separate from the rendering-library pin.
