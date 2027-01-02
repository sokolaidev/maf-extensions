# OpenClaw Bicep end-to-end sample

For the published-package quick start with automatic wheel download, use [sample 24](../../24_openclaw_bicep/). This entry point accepts an explicit wheel for qualification development.

For a controlled worker outage, use the [recommended Bicep recovery check](#recommended-bicep-recovery-check) on the pinned OpenClaw fork.

Run two turns through a real OpenClaw Gateway, an installed `maf-bicep-mcp` worker, and the Bicep compiler in Docker. The first submits [`main.bicep`](main.bicep), whose output has the wrong type. The second changes `int` to `string` and validates the repair. No Azure resources are deployed.

**You do not need an existing OpenClaw installation.** The launcher installs OpenClaw 2026.11.10 inside the output directory, creates an isolated configuration and session, and starts both services. Smoke mode uses a deterministic local model substitute and needs no model account. Model mode sends the same task to an operator-selected streaming Chat Completions endpoint.

This experimental harness tests a locally built `maf-sandbox-mcp` wheel against pinned published dependencies. Supply its locally built wheel; the launcher installs it into a fresh environment outside the checkout, verifies its installed module hashes against the wheel, and obtains its dependencies from the package index. The worker console discards inherited Python import overrides so a parent `PYTHONPATH` cannot substitute source for the installed worker. The historical [source prototype](../openclaw_bicep/) and the [worker package](../../../packages/maf-sandbox-mcp/README.md) remain separate. The numbered launcher reuses this harness and its evidence/cleanup checks; its deterministic published profile runs routinely in Docker live.

## Prerequisites

- A full Git checkout, authenticated GitHub CLI, `uv`, `node` and `npm` on `PATH`. The pinned OpenClaw package requires Node `>=24.16.0 <25` or `>=26.1.0`. The launcher asks uv for Python 3.13.
- A reachable Docker daemon running Linux/amd64 containers, and a pulled or locally built prepared Bicep image. Follow the [AVM consumer guide](../../../images/bicep-sandbox/AVM.md) to verify the public release; its registry digest is distinct from a local Docker image ID.
- Network access for the initial npm/Python installation and image pull. Bicep tool calls use the worker's closed-network guest configuration. Smoke mode makes no external model request.
- A new, private output directory outside this checkout. It retains credentials, source, model responses, logs and OpenClaw state; do not upload it or place it in a shared directory. POSIX permissions restrict newly created state; on Windows choose a directory protected by your user's ACLs.

## Run without a model account

From the repository root, in PowerShell:

```powershell
uv build --package maf-sandbox-mcp
$image = uv run --no-project --python 3.12 scripts/resolve_branch_image.py bicep-avm
if ($LASTEXITCODE -ne 0) { throw "Image verification failed" }
docker pull $image
$output = Join-Path $env:TEMP ('openclaw-bicep-' + [guid]::NewGuid().ToString('N'))
uv run --no-project samples/experimental/openclaw_bicep_e2e/agent.py --wheel dist/maf_sandbox_mcp-0.3.1-py3-none-any.whl --image $image --output $output
Get-Content (Join-Path $output 'report.json')
```

Or in a POSIX shell:

```bash
uv build --package maf-sandbox-mcp
image="$(uv run --no-project --python 3.12 scripts/resolve_branch_image.py bicep-avm)" || exit 1
docker pull "$image"
private_parent=$(mktemp -d)
uv run --no-project samples/experimental/openclaw_bicep_e2e/agent.py --wheel dist/maf_sandbox_mcp-0.3.1-py3-none-any.whl --image "$image" --output "$private_parent/result"
cat "$private_parent/result/report.json"
```

Use the wheel filename produced by your build if its version differs. Setup can take several minutes. `setup.log`, `worker.log` and `gateway.log` are in the output directory. Every attempt needs a fresh output directory; the launcher refuses reuse. To reuse only an already provisioned OpenClaw package, add `--openclaw <previous-output>/openclaw/node_modules/openclaw`. Its version must still match the pin; configuration, sessions, owner state and the worker environment are always new. Gateway temporary storage is directed to the private output directory's `temp` child through `TEMP`, `TMP` and `TMPDIR`.

The worker environment pins core 0.53.1, Bicep 0.25.1, Docker backend 0.30.6, MAF 1.24.0 and MCP 2.2.0, compatible with the worker 0.3.1 wheel. Historical qualification below retains its original dependency versions. Other dependency versions are resolved at installation and recorded in the report; this is not a complete transitive lock. A worker or OpenClaw upgrade needs fresh qualification. npm dependency lifecycle scripts are disabled; the launcher explicitly runs the pinned OpenClaw package's bundled-plugin setup script.

## What passes

Both turns use one Gateway session through a stable HTTP `user` value. The only admitted workload tool is `bicep__bicep_validate`. OpenClaw can expose it through its compact `tool_call` surface; the sample records its actual arguments and the Gateway-projected tool result when the provider receives the follow-up request. Assistant prose cannot supply acceptance evidence.

The launcher requires:

1. An actual tool result for the first turn, with the original source, `completed: true`, `status: ok`, and `verdict: invalid`.
2. An actual tool result for the repair turn, ending with `verdict: valid` and the single declaration `output greeting string = 'hello'` (whitespace may differ). A real model may try several repairs, but every observed call must complete and confirm cleanup.
3. Matching image identity, configuration hash and submitted-source hash on every observed result, plus `cleanup: confirmed` and zero Docker containers in this worker's exact owner scope after each turn.
4. Confirmed empty Windows jobs or absent POSIX process groups, stopped service leaders, an independently reacquired worker owner lock, and no owned containers at final cleanup. Any cleanup error or emergency container purge makes the result fail.

Successful output includes two `[measured]` lines with the invalid/valid verdicts and a final `passed: true`. The exit code is nonzero on failure. `report.json` retains measured verdicts, identities, dependency versions and cleanup status. `tool-evidence.jsonl` retains the actual calls/results; `answer-1.json` and `answer-2.json` retain assistant responses separately. Missing observations fail rather than falling back to prose.

On normal exit or Ctrl+C, the launcher stops the processes it started and checks its owner scope. Windows assigns a waiting wrapper to a private job before permitting it to start the service; descendants inherit that job. Cleanup terminates the job, waits on captured process handles and requires zero active processes. POSIX signals the original process group even if its leader has already exited, escalates surviving members to SIGKILL, and requires group absence. Processes that deliberately leave the POSIX group are outside this sample's supervision contract. This is not evidence of graceful Windows signals, independent crash recovery, or cleanup after the launcher itself is killed. Keep the private owner directory for diagnosis after interruption; do not delete ownership state as a recovery shortcut. The worker's [ownership contract](../../../packages/maf-sandbox-mcp/README.md) governs recovery.

## GitHub-hosted Linux run

Maintainers can run this sample directly on an `ubuntu-24.04` GitHub runner with `gh workflow run docker-live.yml --ref <branch-or-tag> -f openclaw_bicep=true`. This explicit mode skips the workflow's normal Docker suites; ordinary dispatches, scheduled runs and pushes retain them. The hosted smoke now runs the numbered published-package launcher with the pinned compiler image, Node 26.8.1, uv 0.12.5 and Python 3.13.15. It also runs on main pushes, the schedule and ordinary dispatches.

The job stores private sample state under runner temporary storage and uploads only `openclaw-bicep-evidence.md`: selected compiler results, dependency and runtime identities, hashes and an independent final owner-scope inventory. Tokens, sessions, raw logs and assistant responses are not uploaded. A failed sample or incomplete collection fails the job. This deterministic run makes no external model request and does not qualify the broader owner-loss matrix or production use.

## Recommended Bicep recovery check

Use `fork-combined-restart-policy` when testing whether Bicep validation survives a worker restart before compiler admission. This opt-in [Docker live](../../../.github/workflows/docker-live.yml) profile builds the pinned combined fork, checks smoke and cleanup, then uses [Azure OpenAI](#real-model-on-github-hosted-linux). It incurs inference charges. Smoke remains the default.

From a checkout of the reviewed branch pushed to GitHub, dispatch one trial with the GitHub CLI.

```bash
gh workflow run docker-live.yml --ref "$(git branch --show-current)" -f openclaw_bicep=true -f openclaw_mode=fork-combined-restart-policy
```

The [initial instruction](#initial-retry-policy-after-a-worker-restart) asks the model to retry once with identical arguments if the call fails without a compiler result. The relay forwards the Gateway error unchanged. The model chooses the retry. The transport never replays the call. Keep this policy scoped to the controlled Bicep outage where the harness stops the worker before execution. A missing result alone cannot establish whether a tool ran.

Check the model job's `openclaw-bicep-evidence.md` for `pre-admission-initial-retry-policy-v1` and `"qualified": true`. A pass requires one same-turn retry, an invalid verdict followed by a valid repair, two independently verified compiler executions and zero remaining owned containers. The [three hosted trials](../../../docs/sandbox/research/openclaw-gateway-qualification.md#initial-retry-policy-on-the-combined-build-2027-01-02-utc) passed on this fork. To measure [unassisted recovery](#controlled-worker-restart-with-a-real-model) on the same build, select `fork-combined-restart`.

## Compare the OpenClaw recovery fix

Select `openclaw_bicep=true` on a reviewed branch of `docker-live.yml`. Use the following `openclaw_mode` values for [#3729](https://github.com/sokolaidev/maf-extensions/issues/3729). The numbered sample and routine runs keep the published version.

| Gateway | Deterministic smoke | Real model with initial retry policy |
| --- | --- | --- |
| Published 2026.11.10 | `smoke` | `model-restart-policy` |
| [Fork parent](https://github.com/antsok/openclaw/commit/9e3104fe861e0a374e7ed9bad16d0b3cc154a814) | `fork-parent-smoke` | `fork-parent-restart-policy` |
| [Fork fix](https://github.com/antsok/openclaw/commit/e77710fa2b354b4de4800f6a6d7182ab7594cfab) | `fork-fix-smoke` | `fork-fix-restart-policy` |

For [#3024](https://github.com/sokolaidev/maf-extensions/issues/3024), select `fork-fix-restart` to test the same fix with the original prompt. This mode passes `--worker-restart` to both the launcher and the collector. The model must retry the interrupted call in the same turn without a retry instruction or operator message. Compare it with `fork-fix-restart-policy` to measure the effect of the instruction.

Both fork builds report 2026.12.21. Compare the parent with the fix to isolate the code change. The published baseline also differs in version. Each fork run fetches one fixed commit into a fresh directory, uses the repository's pinned pnpm with a frozen lockfile and builds the Gateway runtime. The launcher and collector check the source, generated build metadata and a SHA-256 digest covering the launcher, lockfile, build metadata and JavaScript under `dist`. The digest detects changes to a prepared build. It does not authenticate a build supplied by someone else. Use a fresh directory you control.

OpenClaw 2026.12.21 exposes small MCP inventories directly by default. Both fork profiles select directory mode to keep Bicep behind the same dispatcher as the published control. The policy observer checks the fork's leading turn context and runtime line independently of the user prompt. It forwards the original messages unchanged.

For local Linux smoke, prepare a new directory outside the checkout with `python3 samples/experimental/openclaw_bicep_e2e/_fork.py build fix "$HOME/openclaw-fix"` from the repository root. Add `--fork fix --openclaw "$HOME/openclaw-fix"` to the experimental launcher command above. Use `parent` and a different directory for the control. Pass the same pair to the hosted evidence collector. Without `--fork`, `--openclaw` still requires the published pin.

All real-model fork modes run smoke and independently check cleanup on the same build before Azure sign-in. They incur inference charges. Each run retains bounded smoke evidence in `fork-smoke.md` and separate model evidence when applicable. A smoke pass only demonstrates the two normal Bicep turns. Each recovery profile requires a genuine same-turn retry, repair and Docker observations.

### Compare worker restart timing

The comparison profiles use the same Bicep AVM image digest pinned in the [Docker live workflow](../../../.github/workflows/docker-live.yml). A new branch release leaves this comparison unchanged.

The scripted trials verify the original validation prompt without a retry instruction. The local provider chooses the retry. Each trial prints the names of the true indicators observed in the interrupted tool message before the worker restarts. These describe what the Gateway sent. They cannot establish whether a request reached the worker or whether repeating it would be safe. The real-model report records the same fixed indicators on the failure event without forwarding any extra instructions.

Select `scripted-comparison` to run four pinned Gateway builds in separate Linux jobs without Azure credentials. The [source definitions](./_fork.py) select upstream main, the fork's listing check, the combined listing and notification fixes, and the ping proposal. Each job runs smoke first and then selects a retry at worker readiness, while the stale notification response is held, and after the Gateway sees the notification 404. The checks include expected tool failures on the controls. Look for `recovered` in each trial's output to see which builds handled each timing.

The [combined build](https://github.com/antsok/openclaw/commit/3f108e1f0c6cbbf596f4545dd16044f9e32231e4) also reports delivery on HTTP tool failures. The scripted check expects `delivery_not_sent` for a direct connection refusal and `delivery_unknown` when the proxy accepts the request and loses the response. A connection reset remains uncertain. Neither value says that the worker is ready or authorizes a replay.

### Compare direct Bicep calls with directory dispatch

Select `openclaw_bicep=true` in Docker live and choose one of the following profiles. Each runs smoke on the selected build before signing in to Azure. Each live trial incurs Azure OpenAI charges. Both use the combined fork, the original validation prompt and the same pre-admission outage. The relay forwards the error unchanged and leaves the retry decision to the model.

| `openclaw_mode` | Launcher and collector setting | How the model calls Bicep |
| --- | --- | --- |
| `fork-combined-restart` | `--retry-surface directory` | `dispatch_action` with the Bicep tool ID and arguments |
| `fork-combined-direct-restart` | `--retry-surface direct` | `bicep__bicep_validate` with the file arguments directly and `tools.toolSearch` disabled |

Inspect `recovery.decisions` in the model job's Markdown evidence. Each entry describes one model response after the failure on the same turn, up to and including a selected retry. The flags show whether the request offered Bicep directly, the dispatcher, search or description. `tool_choice` records the selection constraint (`default` means omitted). `finish_reason` reports how the stream ended. `selection` distinguishes a Bicep call, another tool or no tool call. A normal `stop` with no call records what the model did. It cannot explain the model's motive.

For a comparison without inference charges, `scripted-comparison` adds `directory` and `direct` trials on the combined build. Each uses the `expiry` ordering and a local provider that selects the retry. These trials check transport recovery and the evidence collector. Only a genuine model retry can qualify [#3024](https://github.com/sokolaidev/maf-extensions/issues/3024).

In the [paired comparison](../../../docs/sandbox/research/openclaw-gateway-qualification.md#direct-bicep-and-directory-retry-decisions-2027-01-02-utc) both scripted trials recovered. Both live trials ended with `stop` and no retry even though the relevant tool remained available. Use `fork-combined-restart-policy` to exercise the separately verified policy-assisted recovery.

### Tell the model when the replacement worker is ready

Select `fork-ready-restart` for a separate, billable Azure OpenAI trial on the combined build. It adds `--worker-readiness` to the original-prompt worker restart. The relay waits for the Gateway's failed dispatch with top-level `delivery: not_sent` and restarts the worker under the same owner. After checking that the owner has no compiler containers, it confirms the replacement's authenticated `GET /ready` returns 200 and that the sample processes are still running.

The relay adds `"worker_ready": true` to that tool message for the next model decision only. The original error and user prompt stay intact. The observation says the worker answered a probe at that instant. It neither guarantees a working Gateway session nor authorizes replay. Unknown delivery, an unexpected message shape or a failed check stops the experiment. The model still chooses every call.

The `scripted-comparison` job for the combined build also runs a fourth trial, `ready`, with the same direct connection refusal and notification ordering as `expiry`. Compare these two trials to check that the annotation preserves the scripted recovery path. Both readiness profiles record separate hashes for the received and annotated messages. Neither qualifies [#3024](https://github.com/sokolaidev/maf-extensions/issues/3024), which requires forwarding the original tool message unchanged.

## Optional real model

Use an endpoint that supports streaming OpenAI-compatible Chat Completions with function tools. Create a local env-file outside the repository with these variables, using your provider's endpoint, model and credential:

```dotenv
OPENAI_BASE_URL=https://your-provider.example/v1
OPENAI_MODEL=your-tool-capable-model
OPENAI_API_KEY=your-local-credential
```

Then add `--mode model` and load the file through uv:

```powershell
$modelOutput = Join-Path $env:TEMP ('openclaw-bicep-model-' + [guid]::NewGuid().ToString('N'))
uv run --no-project --env-file C:/private/model.env samples/experimental/openclaw_bicep_e2e/agent.py --mode model --wheel dist/maf_sandbox_mcp-0.3.1-py3-none-any.whl --image $image --output $modelOutput
```

For a local compatible server, a loopback `http://localhost:<port>/v1` endpoint is allowed and the key may be omitted. Remote endpoints require HTTPS and a credential. The relay accepts a caller-supplied bearer token but does not acquire or refresh one; the hosted Azure profile below obtains its token before starting the sample. Provider-specific APIs and existing OpenClaw login profiles are not supported. The sample never reads or rewrites your normal OpenClaw configuration. Model mode forwards prompts, tool schemas and results to the configured endpoint and may incur inference charges.

The local authenticated relay records results before forwarding to the real provider. It limits model requests to 32, each request/response to 4 MiB, each completion to 4,096 tokens, and socket waits to 240 seconds. It replaces the Gateway's token limit with `max_completion_tokens` and omits its `reasoning_effort` field so the configured provider uses its own default reasoning setting. The Gateway turn has a 300-second socket timeout. These are finite budgets and socket timeouts, not a production proxy or a total wall-clock deadline. The same compiler-evidence checker gates smoke and model modes, including cleanup on every repair attempt. A passing smoke report explicitly says `actual_model: false`; it does not establish model reasoning. Model reports additionally record completed upstream-response counts and hashes of the endpoint, requested deployment and returned model identities. Model credentials stay out of setup, worker and Gateway child environments.

### Real model on GitHub-hosted Linux

This hosted profile explicitly selects `--reasoning-effort none`. The configured model's [Chat Completions function-tool support](https://developers.openai.com/api/docs/models/gpt-6-luna) requires that setting; omitting it selects a default that cannot be combined with tools on this API. The local sample defaults to the provider's setting unless this option is supplied. A passing hosted result qualifies actual model-driven tool use with reasoning disabled, not reasoning-enabled tool use through the Responses API. The collector requires the selected setting in its evidence.

Dispatch `gh workflow run docker-live.yml --ref <branch-or-tag> -f openclaw_bicep=true -f openclaw_mode=model`. The separate model job uses the existing `live-verify` environment: `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID` and `AZURE_OPENAI_ENDPOINT` secrets, plus the `AZURE_OPENAI_CHAT_MODEL` variable. The endpoint is the Azure OpenAI resource root. Azure OIDC login obtains a short-lived bearer token for the [Azure OpenAI v1 Chat Completions API](https://learn.microsoft.com/en-us/rest/api/microsoft-foundry/azureopenai/chat?view=rest-microsoft-foundry-v1); no long-lived model API key is added. Only this explicitly selected mode accesses the model configuration and incurs inference charges. It creates no Azure resources.

This profile downloads the published `maf-sandbox-mcp==0.3.1` wheel and verifies SHA-256 `36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1` before installation with the sample's dependency pins. The [2026-11-07 qualification](../../../docs/sandbox/research/openclaw-gateway-qualification.md#accepted-published-candidate-campaigns-2026-11-07) records this candidate; historical runs below used older packages. It does not test a worker built from current `main`. The deterministic hosted profile now uses the same published worker through the numbered launcher.

The model job has a 25-minute deadline and an 18-minute sample step. It uploads only `openclaw-bicep-evidence.md`; the mode-specific collector requires actual successful upstream forwarding, matching mode, both compiler verdicts, complete cleanup and an independent empty owner scope. Multiple repair attempts are allowed only when every observed call passes the sample's evidence checks. Private logs, tokens, endpoint/deployment names, source, sessions and responses stay in runner temporary storage. [#2288](https://github.com/sokolaidev/maf-extensions/issues/2288) tracks this profile's measured qualification; adding the workflow alone does not qualify the configured model.


### Controlled worker restart with a real model

On native Linux, add `--worker-restart` to `--mode model`, or dispatch `gh workflow run docker-live.yml --ref <branch-or-tag> -f openclaw_bicep=true -f openclaw_mode=model-restart`. This uses the same published worker, compiler image and explicit `live-verify` model configuration. It incurs inference charges only when selected.

After the model selects its first Bicep call, the relay stops the worker process group before delivering that response to Gateway. The worker stays unavailable until Gateway sends the failed tool result to the relay. The harness then restarts the worker with the same owner directory and configuration, checks readiness, and forwards the original failure to the model. The Gateway process and user session remain unchanged. No retry response or recovery prompt is synthesized.

Acceptance requires the model to retry the identical invalid source in the same turn, receive an authoritative invalid result, then validate the repair in the second turn. The profile permits exactly three Bicep attempts: the failed call and two completed executions. The collector checks ordered fault/failure/restart/retry identities, two distinct Docker container creations and removals, and final owner-scoped absence. Extra calls, no retry, changed source or incomplete cleanup fail the profile. Only the verified interrupted call is excluded from the ordinary compiler-result checks.

This is a controlled pre-admission outage. It does not qualify a compiler killed during execution, replay after an uncertain result, an unattended supervisor, host/daemon loss or every model's retry policy. The [research record](../../../docs/sandbox/research/openclaw-gateway-qualification.md#real-model-worker-restart-2026-11-28) retains measured results for [#3024](https://github.com/sokolaidev/maf-extensions/issues/3024). Raw Docker events and model messages stay in private output outside the checkout; only bounded Markdown evidence is uploaded.

Recovery reports include bounded result-shape and tool-identity diagnostics. Missing identity metadata, mismatched identity fields and an explicit tool-error flag are recorded separately; fixed error-text indicators are observations, not proof of a transport cause. Raw values and error messages stay private, and these diagnostics cannot satisfy compiler acceptance. Owner-scoped Docker events are exported after teardown even when result validation fails. The collector hashes tool and event evidence independently, so a failure in one does not suppress the other. It reports execution counts only for complete, correctly ordered container lifecycles; missing or inconsistent history remains unknown rather than zero.

In [attempt 46082734330](https://github.com/sokolaidev/maf-extensions/actions/runs/46082734330) the worker became ready and cleanup passed, but the model ended the turn without retrying. Unassisted recovery remains unqualified. The separate operator-resume profile below tests recovery with an additional user message.

## Initial retry policy after a worker restart

Use the [recommended combined fork](#recommended-bicep-recovery-check) for recovery. Select `model-restart-policy` only to compare the published Gateway. For local native Linux runs, pass `--mode model --initial-retry-policy` to both the launcher and collector with the same Gateway selection. The policy cannot be combined with `--operator-resume` or `--worker-readiness`.

The initial validation request adds: “If the Bicep validation tool fails without a compiler result, retry it once in this same turn with exactly the same arguments. If the retry fails, report the failure and stop. Do not retry a completed compiler result.” The relay checks the exact initial prompt at the model boundary before the interrupted call, retaining its hash, turn identity and observation time. No additional recovery message is sent. The model still selects every call, and its responses and genuine tool error are forwarded unchanged.

The relay accepts one policy prompt, optionally followed immediately by the exact UTC date block that OpenClaw 2026.11.10 sends with the user role. It rebuilds the block from the first observation's UTC date and rejects any change, extra field or additional message during that turn. It never removes the block from the model request. The collector checks its digest against the observation time and raw user count.

Acceptance requires one interrupted call, an identical same-turn retry, a second-turn repair, two independently observed compiler executions and complete cleanup. Missing, altered or conflicting policy evidence fails the profile. This experiment covers a pre-admission Bicep outage. It does not authorize replay after uncertain execution or establish a retry policy for side-effecting tools. The original `--worker-restart` prompt and acceptance criteria in [#3024](https://github.com/sokolaidev/maf-extensions/issues/3024) remain unchanged.

The [December 11 campaign](../../../docs/sandbox/research/openclaw-gateway-qualification.md#initial-retry-policy-experiment-2026-12-11-utc) and [December 12 diagnostic](../../../docs/sandbox/research/openclaw-gateway-qualification.md#retry-result-boundary-diagnostic-2026-12-12-utc) document the early failures. On [published OpenClaw 2026.11.10](../../../docs/sandbox/research/openclaw-gateway-qualification.md#exact-gateway-context-and-worker-retry-2026-12-18-utc), the model retried in all three attempts but each retry returned “not connected”. The [December 27 fork campaign](../../../docs/sandbox/research/openclaw-gateway-qualification.md#real-model-recovery-on-the-openclaw-fork-2026-12-27-utc) qualified [#3371](https://github.com/sokolaidev/maf-extensions/issues/3371) with three successful recoveries in three attempts.

The [January 2 combined-fork campaign](../../../docs/sandbox/research/openclaw-gateway-qualification.md#initial-retry-policy-on-the-combined-build-2027-01-02-utc) also passed three of three live trials. Each trial used the original Gateway failure without a readiness annotation, validated the repair in the second turn and confirmed two compiler containers created and removed.

## Explicit operator resume after restart

On native Linux, select `openclaw_mode=model-operator-resume` with `openclaw_bicep=true` in the existing Docker live workflow, or pass `--operator-resume` alongside `--mode model` to this sample. Use the same published wheel, immutable compiler image and private output requirements as the model profile. The matching evidence collector takes `--mode model --operator-resume`.

The initial validation prompt explicitly tells the model to report a tool failure, wait for the next message and avoid retrying on that turn. The profile injects the same pre-admission outage, observes the failed tool result, confirms worker readiness and waits for the interrupted user turn to finish without a retry. The harness then sends one explicit operator message in that same Gateway session: “The worker is ready again. Retry the interrupted Bicep validation now, using exactly the original main.bicep source. Do not repair or change it on this turn. Report the compiler result.” A third user turn requests the repair. This is a scripted operator action; the model still selects every tool call, and the relay preserves genuine model responses and tool failures.

Acceptance requires three distinct completed user turns, an observed resume message, unchanged session/process and persistent owner, one authoritative invalid validation of the original source, one valid repair, and exactly two independently observed compiler executions with complete cleanup. An automatic retry, a premature or altered resume, duplicate execution or missing evidence refuses this profile. The exact-message check accepts one leading UTC timestamp from the pinned Gateway; other prompt envelopes require separate qualification. Model-request and tool-attempt budgets stay bounded. Only sanitized Markdown evidence leaves the runner; runtime JSON and messages stay in private output outside the checkout.

[#3278](https://github.com/sokolaidev/maf-extensions/issues/3278) tracks qualification of this separate recovery contract. It does not satisfy #3024's automatic same-turn retry requirement. The [2026-12-09 hosted qualification](../../../docs/sandbox/research/openclaw-gateway-qualification.md#operator-assisted-recovery-after-a-worker-restart-2026-12-09) passed with seven model requests, one interrupted attempt, two authoritative compiler results, three completed turns in one session, two independently observed compiler executions and complete cleanup. The record retains the exact candidate and four failed attempts.

## Qualification and limits

On 2026-10-13, the default installation path passed on Windows with Python 3.13.12, Node 26.8.1, OpenClaw 2026.9.7 and Docker 29.8.2 running Linux guests. A fresh worker environment produced one invalid and one valid compiler result, confirmed per-call cleanup, zero owned containers, stopped service leaders and a released owner lock. These original runs did not independently prove descendant absence. That source was also rerun with the provisioned pinned OpenClaw package, the documented registry-digest reference, and a deliberately failing shadow module on the parent `PYTHONPATH`. The unsanitized import control failed on that module; the installed console passed both turns and cleanup. The sample's offline tests cover evidence refusal, history attribution/deduplication, deterministic provider HTTP behavior, authenticated relay forwarding and cleanup failure reporting.

On 2026-10-14, a fresh Windows Gateway/Docker smoke passed with job-based process supervision, both compiler verdicts, zero owned containers and owner-lock release. All 40 focused tests passed on Windows; 39 passed and the Windows-only admission test skipped in a Linux container. The process tests cover a SIGTERM-ignoring descendant, cleanup after its leader exits, preservation of an unrelated process, and refusal to confirm cleanup when ownership inspection fails. Restoring whitespace normalization failed all three first-turn byte-identity regressions; restoring the exited-leader shortcut failed the live descendant test. This qualifies process-group cleanup on Linux, not the complete POSIX Gateway path.

On 2026-10-26, the complete deterministic Gateway path passed in a Linux controller hosted by Docker Desktop, using the worker 0.2.0 wheel with core 0.51.1, Bicep 0.24.0, Docker 0.29.0 and MAF 1.22.0. Both actual compiler results and per-call cleanup passed; final cleanup confirmed absent POSIX process groups, zero owned Docker containers and independent owner-lock reacquisition. The [retained qualification record](../../../docs/sandbox/research/openclaw-gateway-qualification.md#linux-gateway-to-docker-sample-2026-10-26) pins the controller, source, wheel, runtime versions and evidence hashes, and retains setup failures separately. This is a Linux-on-Docker-Desktop profile, not qualification of a native Linux host.

On 2026-10-27, [GitHub-hosted run 40429831275](https://github.com/sokolaidev/maf-extensions/actions/runs/40429831275) passed the same deterministic sample directly on Ubuntu 24.04 with Docker Engine 28.0.4. Both compiler verdicts, per-call cleanup, process-group absence, owner-lock reacquisition and the independent zero-container inventory passed. The [hosted qualification record](../../../docs/sandbox/research/openclaw-gateway-qualification.md#github-hosted-linux-sample-2026-10-27) retains the exact candidate and installed dependency inventory.

The preceding smoke runs used a deterministic provider. On 2026-10-28, [GitHub-hosted real-model run 40787931344](https://github.com/sokolaidev/maf-extensions/actions/runs/40787931344) passed with the verified published worker on Ubuntu 24.04. Seven model requests completed with no provider errors; the model discovered/described the tool and made two canonical Bicep calls. The exact original source returned `invalid`, and the minimal repair returned `valid`, with confirmed cleanup on both calls. Final process-group absence, owner-lock reacquisition and the independent zero-container inventory passed. The [accepted research record](../../../docs/sandbox/research/openclaw-gateway-qualification.md#accepted-real-model-result) retains the candidate, complete dependency inventory, hashes and unsuccessful attempts.

On 2026-11-07, the refreshed worker 0.3.1 candidate passed a fresh GitHub-hosted deterministic baseline, all fifteen Linux recovery cases and a separate real-model run. The model produced both compiler verdicts in six requests with confirmed cleanup; both runs installed the same 37 distribution versions. The [candidate record](../../../docs/sandbox/research/openclaw-gateway-qualification.md#accepted-published-candidate-campaigns-2026-11-07) retains their distinct sources, exact artifacts and complete inventories. The recovery cases use a deterministic provider; they do not establish model behavior after injected failures.

This qualifies that recorded provider/model/candidate with `reasoning_effort: none`. Reasoning-enabled tool use, other models/providers, other Linux configurations, other POSIX systems, arbitrary OpenClaw versions, production operation, file/artifact delivery and broader sandbox conformance remain unverified. This sample implements [#1932](https://github.com/sokolaidev/maf-extensions/issues/1932) and the real-model qualification [#2288](https://github.com/sokolaidev/maf-extensions/issues/2288), narrow follow-ups under [#1641](https://github.com/sokolaidev/maf-extensions/issues/1641).

The 2026-11-27 [Linux qualification](../../../docs/sandbox/research/openclaw-gateway-qualification.md#newer-gateway-model-and-recovery-qualification-2026-11-27) passed the current 2026.11.10 candidate in deterministic and real-model modes, plus the separate fifteen-case Docker recovery campaign. The fresh configuration omits the retired heartbeat setting; it does not migrate an existing operator configuration. The historical Windows evidence above does not qualify this newer candidate on Windows.
