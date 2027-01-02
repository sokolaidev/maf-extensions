# 05 — validate a Bicep file in a Docker container

Sample 01 with exactly one thing changed: the backend. Same agent, same tool, same file — a compiler's diagnostics rather than a model's opinion of its own output — but the sandbox is a plain Docker container on your own machine, and there is no Azure subscription anywhere in the picture.

```
app  ->  maf_sandbox (router)  ->  maf_sandbox_docker  ->  the container
              ^ maf_sandbox_bicep calls the router
```

[`agent.py`](agent.py) is the `app` box, and it is worth diffing against [sample 01's](../01_acas_bicep/agent.py): two import lines, one constructor, and the `min_isolation=` argument. Everything below the router is untouched. That is the protocol's central claim shown rather than asserted, which is why `main.bicep` here is a **byte-identical copy** of sample 01's rather than a variation on it — a different file would make the two runs incomparable, and comparing them is the whole exercise.

This is [sample 02](../02_wslc_bicep/) for everyone that sample leaves out. `wslc` needs Windows and WSL; this backend needs only a Docker-compatible engine, which macOS, Linux and Windows-with-WSL all have. The output is the same; the machine it runs on is wider.

Two things are genuinely weaker here, and neither is hidden.

**The boundary is a container, not a VM.** `DockerSandboxBackend` declares `Isolation.CONTAINER`, below `SandboxRouter`'s default `min_isolation=Isolation.MICROVM` floor — this sample has to opt the floor down explicitly to `min_isolation=Isolation.CONTAINER`, and the default would refuse this backend outright. A Docker Desktop or Colima VM does not lift that rung: one shared VM kernel serves every container, the same shape `wslc`'s WSL 2 utility VM has. A shared kernel is a reasonable place to run a compiler on a machine you already trust, and the wrong thing to put next to a deployment's credentials; the router draws that line for you and will not be argued out of it without saying so.

**Egress is closed, by choice.** This backend has no egress-proxy image configured, so it enforces only `Egress.CLOSED` — a container on `--network none`. The workload is therefore wired to *run* closed (`make_bicep_tools(..., egress=Egress.CLOSED)`): it asks for exactly the mode the backend can enforce, and the router serves it. Had it asked for `ALLOWLIST`, the router would **refuse** the pairing at attach rather than quietly serve it behind a closed boundary — egress is resolved, not degraded ([`egress.md`](../../docs/sandbox/research/egress.md)). Running closed, any `br/public:` module reference fails to restore and `bicep_validate` answers with a `MODULE RESTORE FAILED` banner saying type checking of module inputs did not run — loudly wrong beats quietly wrong. `main.bicep` uses no modules, so nothing is restored and this run completes fully offline, which is exactly why this sample validates that file and not one built out of AVM modules.

## Prerequisites

- **A Docker-compatible engine, reachable through the `docker` client.** Docker Desktop (macOS, Linux, Windows with WSL 2) or Docker Engine (Linux). `docker version` confirms the client can reach a running daemon. Colima, OrbStack, Rancher Desktop and Podman expose Docker-compatible sockets and may work through the same client, but they are not officially supported and nothing here is verified against them.
- **The sandbox image**, built from [`images/bicep-sandbox`](../../images/bicep-sandbox/) — the same image sample 01 runs in Azure, two layers on `mcr.microsoft.com/azurelinux/base/core:3.0`: the Bicep CLI, pinned, plus `bicepconfig.json` at `/maf-sandbox/work` — sample-grade, deliberately; production replaces it with a hardened build you own (minimal, digest-pinned, scanned, rebuilt on your patch cadence) built the same way. Run this from the repository root:

  ```bash
  docker build -t bicep-sandbox:local images/bicep-sandbox
  ```

- **An Azure OpenAI deployment.** No key: the sample authenticates with `DefaultAzureCredential`, so an `az login` session — or a federated credential in CI — is enough. The model has to be able to call a tool; beyond that this sample asks nothing unusual of it. Samples 02 and 04 are the ones that keep the key-and-base-URL client, because a local server (Ollama, vLLM, LM Studio) is the case that needs it.

No Azure subscription, no preview enrolment, no billable sandbox. A run that is killed mid-turn leaves the container **running** — it was started with `sleep infinity` and nothing stops it on the way out — so plain `docker ps` shows it, it holds engine memory until it goes, and `docker rm -f <name>` reclaims it.

## Install

Dependencies are declared in `agent.py` itself, in a [PEP 723](https://peps.python.org/pep-0723/) block, so there is nothing to install and nothing to keep in step with this page — [uv](https://docs.astral.sh/uv/) reads them and builds a throwaway environment for the run. From PyPI, never from this workspace:

```bash
uv run agent.py
```

`maf-sandbox` arrives as a dependency, and nothing Azure does — the backend drives the `docker` client and imports only the standard library. `agent-framework-openai` is separate because the framework's core ships no model connector.

## Environment

| Variable | What it is |
|---|---|
| `BICEP_SANDBOX_IMAGE` | Local image reference, e.g. `bicep-sandbox:local`. No registry qualifies it — the backend runs what is already on this machine |
| `AZURE_OPENAI_ENDPOINT` | e.g. `https://my-resource.openai.azure.com` |
| `AZURE_OPENAI_CHAT_MODEL` | The chat deployment name |
| `SAMPLE_BACKEND` | Optional. `docker` (the default) or `docker-sbx`; see [On Docker Sandboxes](#on-docker-sandboxes) |

With any of the first three unset the program says which and exits non-zero, rather than running. That is deliberate: `make_bicep_tools` returns an empty list when the router has no backend, so a half-configured run does not crash — it produces an agent with no tools, which answers from the model alone. That failure looks exactly like success.

## Run

The first call pays for creating and starting the container — a fraction of a second on a warm engine, against the minutes a microVM-isolated sandbox needs; if the image is not local yet, an explicit pull happens first. The model writes its own summary first. Under it the sample prints the diagnostics again, this time straight out of what `bicep_validate` returned:

```
== Diagnostics as bicep_validate returned them ==

  build(main.bicep): 1 diagnostic(s)
    [warning] BCP035 @ main.bicep:31: The specified "resource" declaration is missing
              the following required properties: "sku".
  lint(main.bicep): 2 diagnostic(s)
    [error] no-unused-params @ main.bicep:21: Parameter "environmentName" is declared
            but never used.
    [warning] use-recent-api-versions @ main.bicep:31: Use more recent API version for
              'Microsoft.Storage/storageAccounts'. '2023-01-01' is N days old ...

  [measured] compiles that reached the sandbox: 1

  [measured] Disposed 1 sandbox(es).
```

Only the prose above the heading is the model's; the block under it is the tool's own output, and the `[measured]` lines are the sample vouching for a number. Sample 01's README says why that split is what the live check reads.

Three diagnostics, the same three sample 01 gets from a microVM in Azure. Sample 01's README reads them closely and that reading applies here unchanged; the short version is that `no-unused-params` printing as `[error]` rather than its built-in `[warning]` is the visible proof that `bicepconfig.json` was discovered, `BCP035` really is a warning in current Bicep, and the day count in the last one climbs on its own.

There is not even a difference in where the config came from: sample 01, sample 02 and this one all run [the same image](../../images/bicep-sandbox/), and its `bicepconfig.json` sits at `/maf-sandbox/work` — the work-dir root `maf-sandbox-bicep` fixes in its spec, and the only place Bicep will find it, because Bicep resolves that file solely by walking up from the source it is compiling.

That sameness is what makes this sample worth gating: `verify-live.yml` builds the image on the runner and runs this and sample 01 against **sample 01's assertion**, on demand and once after each release of `maf-sandbox`, `maf-sandbox-bicep` or `maf-sandbox-docker`. One workload, one compiler, two backends — so a red here while sample 01 is green is a statement about the Docker backend, not about Bicep.

## On Docker Sandboxes

`SAMPLE_BACKEND=docker-sbx` runs the same turn in a Docker Sandboxes microVM on this machine, through [`maf-sandbox-docker-sbx`](../../packages/maf-sandbox-docker-sbx/README.md). That backend is `MICROVM`, so the router keeps its default floor instead of lowering it to `CONTAINER`. Egress stays closed.

It needs `sbx` installed and signed in, with SSH agent forwarding off and no MCP server registered; the backend's README says how. The image needs one more layer, from [`images/sbx-template`](../../images/sbx-template/), and then loads as an `sbx` template:

```bash
docker build -t bicep-sandbox:local images/bicep-sandbox
docker build --target bicep --build-context wolfi-packaging=images/wolfi-runtime --build-arg BASE=bicep-sandbox:local -t bicep-sandbox:sbx images/sbx-template
docker save -o bicep-sandbox-sbx.tar bicep-sandbox:sbx
sbx template load bicep-sandbox-sbx.tar
SAMPLE_BACKEND=docker-sbx BICEP_SANDBOX_IMAGE=bicep-sandbox:sbx uv run samples/05_docker_bicep/agent.py
```

That layer removes the image's own `bicepconfig.json`. The diagnostics do not change, because `bicep_validate` stages the kind's configuration into every call. `verify-live.yml` runs this variant as its own job, against the same assertion, after each release of `maf-sandbox`, `maf-sandbox-bicep` or `maf-sandbox-docker-sbx`.

## Troubleshooting

**The image is not found** — build it, from the repository root:

```bash
docker build -t bicep-sandbox:local images/bicep-sandbox
```

**`Cannot connect to the Docker daemon`** — the client is installed but no daemon is reachable. Start Docker Desktop (or your engine) and confirm with `docker version`, which reports both a Client and a Server section when the daemon is up. This is the most common failure by a wide margin, and the backend names it rather than letting it read as a generic sandbox error.

**`the docker backend needs an event loop that can spawn subprocesses`** — only on Windows, and only if the host installed `WindowsSelectorEventLoopPolicy`. Every call spawns the `docker` client, which asyncio's default Proactor loop on Windows supports; a host that changed that has to change it back.

**`SandboxBackendNotPermitted` at startup** — the router was constructed without `min_isolation=Isolation.CONTAINER`. `DockerSandboxBackend` declares `Isolation.CONTAINER`, below the router's default `min_isolation=Isolation.MICROVM` floor, so this is the router refusing a shared-kernel boundary at its default posture. It raises at construction rather than at first call, on purpose. This is not a configuration problem to work around — it is the reason this backend is a developer-machine one, opted into explicitly.

**`MODULE RESTORE FAILED` and `BCP192` on every `br/public:` reference** — the closed egress described above, working as designed. Nothing is misconfigured, and the banner is the tool refusing to let an incomplete validation read as a clean one. If you need module restore, configure an egress-proxy image on the backend, or use sample 01's backend, which can allow those four hosts and deny everything else.

**`no-unused-params` reports as `[warning]`** — `bicepconfig.json` was not found, so every linter rule is at its built-in default and the rule set is weaker than intended. Check the image really has the file at `/maf-sandbox/work/bicepconfig.json`; a build that skipped the `COPY` leaves a run that looks entirely healthy.
