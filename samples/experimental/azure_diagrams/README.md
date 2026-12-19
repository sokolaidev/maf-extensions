# Direct architecture PNG sample

This checkout-only sample uses the unreleased `maf-sandbox-azure-diagrams` package. It supplies a structured graph directly to the tool, reads and verifies the stored PNG after guest disposal, and needs no model credentials. Move to published-package dependencies after the first release; this is not published-consumer qualification.

From the repository root:

```bash
uv sync --locked
docker build --platform linux/amd64 -t maf-azure-diagrams:local -f images/azure-diagrams-sandbox/Dockerfile .
uv run python samples/experimental/azure_diagrams/agent.py --image maf-azure-diagrams:local --fixture nested
```

Choose `web`, `nested` or `fanout`. Each run writes into a unique directory below `out/azure-diagrams-sample` and prints its artifact reference and SHA-256. The host owns the image and output destination. The model-facing input contains only the graph.

For Linux Bubblewrap, first provide a prepared immutable runtime root and the backend's required private cgroup delegation, then supply `--backend bubblewrap --runtime /path/to/runtime --state /path/to/private/state --cgroup /sys/fs/cgroup/your-delegation --image your-runtime-id`. The sample does not create delegation, install runtime packages or relax backend policy. Read the [backend prerequisites](../../../packages/maf-sandbox-bubblewrap/README.md) and [runtime preparation](../../../images/azure-diagrams-sandbox/README.md).

For a fresh Azure architecture PNG, `create_azure_diagram` performs graph-to-layout-to-PNG in one call. Use `create_drawio` for editable `.drawio` output or precise native geometry/styles; use `export_drawio` for an existing stored document. Draw.io also has Azure icons and PNG export. This sample demonstrates the simpler fresh-PNG workflow, not a performance comparison or an evaluation of a model's choice.

The [Docker qualification harness](../../../scripts/check_azure_diagrams.py) additionally retains controlled network-denial and per-call lifecycle evidence. Build/provisioning downloads happen outside tool calls. Guest egress stays closed; any model/control-plane access and host artifact storage are separately owned by the host.
