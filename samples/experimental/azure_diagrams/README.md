# Render an Azure architecture PNG with Docker or ACAS

Run the same graph through `create_azure_diagram` on either backend. The [Wolfi recipe](../../../images/azure-diagrams-sandbox/README.md) includes Python Diagrams, native Graphviz, Azure icons and fonts. The host chooses the backend, prepared image and output directory. The tool receives only a graph. No model credentials are needed.

Use Python 3.13 or 3.14 from the checkout root. The commands below use the script's inline dependencies to install published wheels on the host. For workspace development use `uv sync --locked` and replace `uv run --no-project` with `uv run --locked python`.

## Docker

Use Docker with Linux/amd64 containers. The default target runs as UID/GID 10001, with container isolation, one CPU and 512 MiB of memory in this sample.

[Verify the image release](../../../images/azure-diagrams-sandbox/README.md#selecting-a-release) and set `DIAGRAM_IMAGE` to the verified digest reference.

```bash
docker pull --platform linux/amd64 "$DIAGRAM_IMAGE"
uv run --no-project samples/experimental/azure_diagrams/agent.py --backend docker --image "$DIAGRAM_IMAGE" --fixture nested
```

## Azure Container Apps Sandboxes (ACAS)

Use an existing sandbox group and an authorized host identity through `DefaultAzureCredential`, for example an Azure CLI login. Running the sample creates a billable microVM. The host needs these settings.

| Variable | Value |
|---|---|
| `ACAS_SANDBOX_ENDPOINT` | Group management endpoint |
| `ACAS_SANDBOX_SUBSCRIPTION_ID` | Subscription containing the group |
| `ACAS_SANDBOX_RESOURCE_GROUP` | Resource group containing the sandbox group |
| `ACAS_SANDBOX_GROUP` | Sandbox group name |
| `ACAS_SANDBOX_REGISTRY` | Optional registry host for a short `repository:tag` reference |

Use the same Wolfi image as Docker. It runs as UID/GID 10001 and includes a writable `/maf-sandbox/work`. The ACAS backend checks that the guest can create a file there and the service can read it back. Older backends that require removal from a root-owned directory will refuse `FILES_OUT` on this image.

If the image is already imported, set `DIAGRAM_IMAGE` to its exact imported reference and skip preparation. For a published image, [verify the release](../../../images/azure-diagrams-sandbox/README.md#selecting-a-release), set `DIAGRAM_IMAGE` to its digest reference and proceed directly to import. For a local build, an operator with registry and group permissions can prepare it as follows. Set `REGISTRY` to the registry host and `REVISION` to a new, unused revision. Check the [image notices](../../../images/azure-diagrams-sandbox/README.md#notices-and-support) before distributing it.

```bash
export DIAGRAM_IMAGE="${REGISTRY:?}/azure-diagrams:${REVISION:?}"
docker build --platform linux/amd64 --provenance=false -t "$DIAGRAM_IMAGE" -f images/azure-diagrams-sandbox/Dockerfile .
docker push "$DIAGRAM_IMAGE"
```

[Import the disk image](../../../packages/maf-sandbox-acas/scripts/README.md#import-a-disk-image) into the same group using `--image "$DIAGRAM_IMAGE"` and the group's settings. An import snapshots the image. Never reuse an imported tag for a different build. If you import by digest, supply that exact digest reference to the sample.

```bash
uv run --no-project samples/experimental/azure_diagrams/agent.py --backend acas --image "$DIAGRAM_IMAGE" --fixture nested
```

The sample never pushes, imports or replaces an image. A missing import fails the ACAS call. There is no fallback to Docker.

## Output and cleanup

Choose `web`, `nested` or `fanout`. Each call saves `azure-diagram.png` under a unique directory beneath `out/azure-diagrams-sample` or the root selected by `--output`. The sample checks the tool verdict and per-call disposal, purges the scope, closes ACAS clients and then decodes the saved PNG. The JSON result includes the path, call ID, backend, package versions, dimensions, byte count and SHA-256. A disposal outcome of `gone` is the backend's report. The sample does not query Azure independently to verify deletion.

Both backends request closed guest egress with an empty allowlist. Image preparation, Azure authentication, control-plane traffic and host artifact storage happen outside the guest. The [Docker qualification harness](../../../scripts/check_azure_diagrams.py) separately checks a controlled TCP destination. An ACAS sample run alone does not establish network isolation. See the [backend evidence](../../../docs/sandbox/kinds/azure-diagrams.md#runtime-and-qualification).

For Linux Bubblewrap, first provide a prepared immutable runtime root and the backend's required private cgroup delegation, then supply `--backend bubblewrap --runtime /path/to/runtime --state /path/to/private/state --cgroup /sys/fs/cgroup/your-delegation --image your-runtime-id`. Read the [backend prerequisites](../../../packages/maf-sandbox-bubblewrap/README.md) and [runtime preparation](../../../images/azure-diagrams-sandbox/README.md#native-runtime-preparation).

For a fresh Azure PNG, one graph call handles layout and rendering. Choose `create_drawio` for editable documents or precise draw.io geometry, and `export_drawio` for an existing stored document.

## Optional tool selection evaluation

Sign in with the Azure CLI. Set `AZURE_OPENAI_ENDPOINT` to the resource endpoint without an API path and `AZURE_OPENAI_CHAT_MODEL` to a deployment supporting tools and reasoning effort `none`. This sends five billable requests with synthetic prompts and the installed tools' schemas. It checks the proposed arguments without executing any tools, creating sandboxes or rendering images.

```bash
uv run --no-project samples/experimental/azure_diagrams/evaluate_selection.py
```

See the [recorded choices](../../../docs/sandbox/assets/azure-diagrams/README.md#model-selection) for the exact prompts, model and scope.

## Tests

Run `uv run --locked pytest -q tests/test_sample_azure_diagrams.py` for offline checks. Each opt-in command renders `web`, `nested` and `fanout` and checks UID/GID 10001 in each rendering sandbox. The ACAS command creates three billable microVMs using the group settings above. It checks the HTTP policy and a proxy denial for `https://mcr.microsoft.com/v2/` inside each rendering sandbox. A separate Azure client confirms each sandbox is gone after disposal. See the [live results](../../../docs/sandbox/research/acas-backend.md#non-root-diagram-outputs-on-azure) for the tested digest and output hashes.

```bash
MAF_DOCKER_DIAGRAM_LIVE=1 MAF_DOCKER_DIAGRAM_IMAGE="$DIAGRAM_IMAGE" uv run --locked pytest -q tests/test_sample_azure_diagrams.py -k docker
MAF_ACAS_DIAGRAM_LIVE=1 MAF_ACAS_DIAGRAM_IMAGE="$DIAGRAM_IMAGE" uv run --locked pytest -q tests/test_sample_azure_diagrams.py -k acas
```
