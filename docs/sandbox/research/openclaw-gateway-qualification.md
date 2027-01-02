# OpenClaw Gateway qualification of the Bicep prototype

> Supervised qualification: one-session stdio on 2026-10-03 and bounded two-session HTTP on 2026-10-05, both with a deterministic provider. The shared HTTP service and Gateway-abort cancellation passed the checks below; the complete lifecycle/recovery matrix and unattended operation remain unqualified. The sample README carries the current operator contract.

This records supervised execution on 2026-10-03 in Europe/Amsterdam (UTC+02:00) through the real OpenClaw Gateway and its embedded agent runtime. The combined-candidate acceptance report was written at `2026-10-03T00:40:22+02:00`, equivalent to `2026-10-02T22:40:22Z`. A deterministic local provider selected tools and captured the results sent back to the provider; it was not an LLM and establishes no evidence about model reasoning or prompt-injection resistance. The service used the published dependency pins in the [prototype](../../../samples/experimental/openclaw_bicep/README.md), launched with `uv run --script`. The broader [integration research](openclaw-integration.md) owns the design direction.

## Tested configuration

| Component | Observed version or setting |
|---|---|
| OpenClaw | npm `openclaw@2026.9.7`, CLI revision `c074824` |
| npm package integrity | `sha512-/8N2LnfTFQPvnZizi8qKSFfnLQaPvSG3Cb4xo1YV7b4JhYiUc43ZNRpXJ01bWghLK0Ezk3HVeo/DGHcIRQwRWA==` |
| Host | Windows, Node 26.7.0; Linux Docker guests |
| Bicep image | Local immutable ID `sha256:0bda3505a331713614b847025ce35199f3dda5a81ea2a661130525226dbc0265`; Bicep 0.46.1 (`545b338e2c`) |
| Compiler configuration | `images/bicep-sandbox/prepared.bicepconfig.json`, SHA-256 `d3f160d081dcf48e41f0f0cdf006595b380402ac9730f3ee920738ba616d87e1` |
| Gateway | Separate state, config, home and workspace; loopback port 19761; random bearer token; no channels or plugins; heartbeat disabled |
| Provider | Loopback port 19762, `openai-completions`, deterministic fixture with no external provider calls |
| Tool policy | `tools.allow = ["bicep__bicep_validate"]` |
| MCP | Configured server name `bicep`; stdio; connection timeout 60000 ms; request timeout 240000 ms |

The npm installation used `--ignore-scripts`, followed by OpenClaw's inspected package-local postinstall script; OpenClaw refuses to run before that lifecycle step completes. On the first Windows setup, state operations failed with `OpenClaw state maintenance does not own this database` and an offline-maintenance error. Startup succeeded after using a dedicated process `USERPROFILE` and precreating its `AppData/Local/OpenClaw/locks/openclaw-state-owners` directory and the SQLite parent directory. This is an observed setup workaround, not a proven root-cause diagnosis or a repair instruction for an existing installation. No OpenClaw package source was patched.

## Results

| Check | Observed result |
|---|---|
| CLI discovery | `mcp probe bicep --json` found one server tool, `bicep__bicep_validate`; the host additionally exposed generic resource/prompt helpers from FastMCP's advertised capabilities |
| Gateway routing | `/tools/invoke` returned 404 for the configured MCP tool in this setup; `/v1/chat/completions` reached it through the normal agent runtime |
| Model-facing discovery | OpenClaw presented `tool_search`, `tool_describe` and `tool_call`; the fixture selected the validator through `tool_call` with its exact name |
| Valid source | Completed, valid, status `ok`, confirmed cleanup |
| Type-invalid source | Completed, invalid, status `ok`, confirmed cleanup; compiler diagnostic `BCP033` |
| Uncached registry dependency | Incomplete, null verdict, status `incomplete`, confirmed cleanup; compiler diagnostic `BCP190` |
| Result identity | Source-set digest, exact compiler-config digest and immutable image identity matched the submitted inputs and host configuration |
| Authentication | Both HTTP endpoints returned 401 without the Gateway token |
| Tool policy | Forced `exec` and `bicep__resources_list` requests through `tool_call` were rejected as unknown tool IDs under the explicit allowlist |
| Client disconnect | The checker observed an active Bicep process, closed the HTTP connection, then observed removal of that exact container; another owner's container survived |
| Post-disconnect admission | A subsequent call in the same session returned a completed valid result with confirmed cleanup |
| Resource configuration | Inspection confirmed network mode `none`, 1 GiB memory, one CPU, 128 PIDs and all capabilities dropped |

The reusable checker measured 2.872 seconds from client disconnection to observed exact-container removal; an earlier manual run measured 4.959 seconds. These are polling observations, not a latency guarantee or proof of immediate guest termination. Gateway diagnostics recorded `HTTP client disconnected` and stopped model fallback because the caller signal was aborted. No packet capture verified the intermediate MCP cancellation notification. The service deliberately drains work before disposing resources; a removed container proves its guest processes no longer exist, not the time when the compiler first stopped. The complete acquisition/staging/disposal interruption matrix remains untested.

The first Gateway results contained the diagnostic payload twice in `result.content`: OpenClaw projected `structuredContent` and retained the prototype's compact JSON text mirror. OpenClaw 2026.9.7 removes that mirror only when it matches its two-space JSON representation. The prototype now emits that representation, including literal Unicode. The actual Gateway was rerun after reloading its MCP runtime: all three outcomes produced one projected content item, with the same structured result. A transport regression also covers Unicode. OpenClaw's `details.structuredContent` still carries structured metadata; this is not a claim that the overall model-facing envelope contains the data only once.

The fixture's final response is always `QUALIFICATION_TOOL_RESULT_RECEIVED`; that text alone proves nothing about validation. The checker examines the preceding tool result, expected completion/verdict/status, content count, digests and cleanup. Compiler results arrived inside OpenClaw's external-untrusted-content wrapper. That observation does not establish information-flow enforcement or resistance to malicious diagnostic instructions.

## Session ownership finding

A second Gateway session with the same stdio definition attempted to launch another service against the retained owner directory. The first session still owned its cached MCP runtime, so the second service could not acquire the lock; OpenClaw reported connection closure, no callable tool under the allowlist and HTTP 500. Reusing the original session worked. This is an integration limitation even for a single trusted operator: operator identity does not imply one server process.

This tested stdio configuration therefore supports one active OpenClaw session per retained owner directory. Do not weaken the lock, delete it or generate untracked owner directories to make another session start. Those changes would break cleanup ownership. [#1665](https://github.com/sokolaidev/maf-extensions/issues/1665) compares a separately supervised loopback Streamable HTTP service with one admission/recovery owner, a host-controlled per-session stdio launcher with durable recovery accounting, and a supported host extension lifecycle. This historical stdio run selected no transport migration; the subsequent shared HTTP design and implementation are tracked below.

## Reproduce

Use a fresh, trusted task directory, the prepared image, the current prototype checkout and the pinned OpenClaw installation. Keep the npm cache and temporary files on a volume with sufficient space. Install locally with `npm install --prefix "$TASK_ROOT" --ignore-scripts --no-audit --no-fund --save-exact openclaw@2026.9.7`, then run `node "$TASK_ROOT/node_modules/openclaw/scripts/postinstall-bundled-plugins.mjs"`. Confirm `node "$TASK_ROOT/node_modules/openclaw/openclaw.mjs" --version`. These commands do not install a Gateway service.

Set `OPENCLAW_STATE_DIR`, `OPENCLAW_CONFIG_PATH` and `OPENCLAW_HOME` to separate paths beneath the task directory. On Windows, set `USERPROFILE` for the Gateway process to its temporary home and precreate the lock directory described above. Preserve the original `USERPROFILE` explicitly in the MCP server's `env` so uv and Docker use the intended runtime configuration. Do not change the machine-wide environment. Set `OPENCLAW_SKIP_CHANNELS=1` and task-local `TEMP`/`TMP`. The MCP launch needs an explicit uv cache location if its parent uses a different home.

Create this dedicated Gateway config, replacing every capitalized placeholder with a trusted local value. All executable and file paths should be absolute. Generate a fresh random bearer token and keep the config outside the agent workspace. The sample command launches published Python dependencies, not workspace editables.

```json
{
  "gateway": {
    "mode": "local",
    "bind": "loopback",
    "port": 19761,
    "auth": {"mode": "token", "token": "RANDOM_LOCAL_TOKEN"},
    "controlUi": {"enabled": false},
    "http": {"endpoints": {"chatCompletions": {"enabled": true}}}
  },
  "agents": {"defaults": {
    "workspace": "ISOLATED_WORKSPACE",
    "skipBootstrap": true,
    "heartbeat": {"every": "0m"},
    "model": {"primary": "qualification/fixture"}
  }},
  "tools": {"allow": ["bicep__bicep_validate"]},
  "plugins": {"enabled": false},
  "discovery": {"mdns": {"mode": "off"}},
  "models": {"mode": "replace", "providers": {"qualification": {
    "baseUrl": "http://127.0.0.1:19762/v1",
    "apiKey": "qualification-local",
    "api": "openai-completions",
    "models": [{
      "id": "fixture", "name": "Deterministic qualification fixture",
      "reasoning": false, "input": ["text"],
      "contextWindow": 128000, "maxTokens": 2048,
      "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0}
    }]
  }}},
  "mcp": {"servers": {"bicep": {
    "command": "ABSOLUTE_UV_EXECUTABLE",
    "args": ["run", "--script", "ABSOLUTE_SERVER_SCRIPT",
      "--image", "IMMUTABLE_IMAGE_ID",
      "--config", "ABSOLUTE_BICEP_CONFIG",
      "--state-dir", "RETAINED_OWNER_DIRECTORY"],
    "cwd": "ABSOLUTE_REPOSITORY_ROOT",
    "transport": "stdio", "enabled": true,
    "connectionTimeoutMs": 60000, "requestTimeoutMs": 240000,
    "env": {"USERPROFILE": "ORIGINAL_WINDOWS_PROFILE", "UV_CACHE_DIR": "TASK_UV_CACHE"}
  }}}
}
```

Run `config validate` and `mcp probe bicep --json` through the local `openclaw.mjs` command before starting the Gateway. The probe initializes the retained owner directory and exits; it must not compete with an already-running service. Start the [fixture provider](../../../tests/fixtures/openclaw_gateway_provider.py) in a separate terminal:

```bash
uv run python tests/fixtures/openclaw_gateway_provider.py --evidence "$TASK_ROOT/evidence.jsonl"
```

Start `node "$TASK_ROOT/node_modules/openclaw/openclaw.mjs" gateway run` with the isolated environment and wait for its ready message. Then run the [acceptance checker](../../../tests/fixtures/openclaw_gateway_check.py) from the repository:

```bash
uv run python tests/fixtures/openclaw_gateway_check.py \
  --config "$OPENCLAW_CONFIG_PATH" \
  --owner "$BICEP_OWNER_STATE_DIR" \
  --bicep-config images/bicep-sandbox/prepared.bicepconfig.json \
  --image "$BICEP_IMAGE_ID" \
  --evidence "$TASK_ROOT/evidence.jsonl" \
  --report "$TASK_ROOT/acceptance.json" \
  --session qualification
```

Use that same `--session` when repeating the check against a live Gateway. The checker refuses stale success evidence by removing its old report before work, then writes a new report only after every assertion passes. It creates and removes a separately owned temporary Docker container for the disconnect-preservation check. A failure can leave the service's owned resources for its normal recovery path; inspect the dedicated scope and logs rather than running an unscoped cleanup. Stop the Gateway and fixture after checking, and verify that the service's owner scope has no remaining containers.

The evidence file retains tool results and advertised tool names, not the host system prompt, runtime machine identity or bearer token. Keep raw Gateway logs local; they can contain host paths and source snippets. The fixture is a manual test utility, accepts only loopback connections and is not a deployable provider. The local Python unit gate does not run these Gateway acceptance checks automatically.

Official references: [MCP configuration](https://docs.openclaw.ai/tools/mcp), [Gateway chat API](https://docs.openclaw.ai/gateway/openai-http-api), [HTTP tool API](https://docs.openclaw.ai/gateway/tools-invoke-http-api), and [local provider configuration](https://docs.openclaw.ai/gateway/local-models). These are live documentation; the results above apply to the exact installed release.

## HTTP qualification preparation (2026-10-04)

The shared service is merged in [#1680](https://github.com/sokolaidev/maf-extensions/pull/1680). The [HTTP checker](../../../tests/fixtures/openclaw_gateway_http_check.py) prepares the next bounded part of [#1676](https://github.com/sokolaidev/maf-extensions/issues/1676): two distinct Gateway sessions with valid/invalid/incomplete results, tool-policy denials, one shared admission slot, and a Gateway turn abort whose MCP cancellation is observed at the service. At this preparation checkpoint, the checker had not passed against the real Docker-backed Gateway setup. On that date a bounded read-only Docker health probe timed out. An operator-authorized Desktop restart remained blocked by local VMM socket connection errors; live execution and prior test-resource cleanup were unconfirmed. The pinned OpenClaw CLI accepted the isolated HTTP configuration, which proves configuration syntax only. The earlier successful SDK/MAF Docker evidence applies to its recorded candidate; the 2026-10-05 execution below supplies the first successful two-session HTTP Gateway report.

Each provider request carries a fresh qualification turn ID, and each result must match exactly one record for that turn and scenario. Both Gateway sessions must map to distinct observed MCP sessions. The [test-only ASGI observer](../../../tests/fixtures/openclaw_http_observer.py) records allowlisted methods, typed request-ID digests, session-ID digests, response status and service counts. It wraps the unchanged Bicep startup composition and HTTP server, forwards messages without rewriting them, and retains no authorization headers, source arguments or response bodies. It adds instrumentation overhead and is not a deployable service feature. Provider result evidence still contains compiler diagnostics; keep it outside the repository.

Use the pinned installation and isolated Gateway/provider setup above, with fresh state for this HTTP run. Start the observer with published dependencies in place of the ordinary service command; select a separate random service credential stored outside the agent workspace:

```bash
uv run --script tests/fixtures/openclaw_http_observer.py \
  --prototype samples/experimental/openclaw_bicep/server.py \
  --image "$BICEP_IMAGE_ID" \
  --config images/bicep-sandbox/prepared.bicepconfig.json \
  --state-dir "$BICEP_OWNER_STATE_DIR" \
  --token-file "$BICEP_TOKEN_FILE" \
  --port 19763 --evidence "$TASK_ROOT/transport.jsonl"
```

This observer pins MAF core 1.19.0 as well as the prototype's published core, Bicep, Docker, MCP and Uvicorn versions. Replace only the dedicated Gateway's `mcp.servers.bicep` entry with a `streamable-http` definition pointing to `http://127.0.0.1:19763/mcp`, using its trusted `headers.Authorization` setting for the service bearer credential and the existing timeouts. Keep Gateway authentication and service authentication separate. Wait for authenticated service readiness, validate the Gateway configuration, start the provider and Gateway, then run:

```bash
uv run python tests/fixtures/openclaw_gateway_http_check.py \
  --config "$OPENCLAW_CONFIG_PATH" --owner "$BICEP_OWNER_STATE_DIR" \
  --bicep-config images/bicep-sandbox/prepared.bicepconfig.json \
  --image "$BICEP_IMAGE_ID" --openclaw "$TASK_ROOT/node_modules/openclaw" \
  --evidence "$TASK_ROOT/evidence.jsonl" \
  --transport-evidence "$TASK_ROOT/transport.jsonl" \
  --report "$TASK_ROOT/http-acceptance.json"
```

The checker creates two fresh Gateway session names per run. Use a fresh dedicated Gateway process when repeating a failed run so cached client runtimes do not accumulate against the eight-session limit. During contention it requires a compiler process still active before aborting and rejects a busy response that fabricated a workload result. Before accepting exact-container removal, it matches the later cancellation notification to the active request and session and requires HTTP 202 from that same HTTP exchange. Natural compiler completion or the provider's fixed final message cannot alone satisfy that check. It creates one separately owned sentinel container and removes that exact resource in its finalizer; failed active work remains under the service's retained recovery owner. Stop the dedicated Gateway, provider and service after checking, and verify the final owner scope is empty and the observer recorded clean shutdown. Do not restart a shared Docker daemon as an implicit fixture cleanup step.

A successful report records candidate/source hashes and dependency versions and deliberately sets `complete_matrix: false`. It covers only the cases above. Gateway runtime disposal, restart/reload without implicit replay, selected service crash and cleanup-failure recovery, and the full transport/MAF matrix on that candidate still need their own execution and evidence. Do not close #1676 based on this report. The offline [evidence tests](../../../tests/test_openclaw_gateway_qualification.py) exercise correlation, identity refusal, redaction, typed cancellation matching and removal of stale success reports; they do not establish live Gateway or Docker acceptance.

## Two-session HTTP execution (2026-10-05)

The merged checker from [#1696](https://github.com/sokolaidev/maf-extensions/pull/1696) passed against the real OpenClaw Gateway on clean candidate `176b98c438ade6534be501722f2648524d970828`. The fixture provider was deterministic and local. This establishes the bounded host/tool path below, not model reasoning, prompt-injection resistance or the complete [acceptance matrix](../openclaw.md#acceptance-before-enabling-multiple-gateway-sessions). The report retains `complete_matrix: false`, and [#1676](https://github.com/sokolaidev/maf-extensions/issues/1676) remains open.

Docker was healthy for this run: Docker Desktop 4.94.0, Engine 29.8.2, Linux amd64 guests, on the Windows host with Node 26.7.0. The earlier image was absent, so the base and prepared profile were rebuilt from this checkout. The preparation verified the committed module digests and passed its network-disabled compile checks. No old image identity or earlier live result was reused as evidence for the new image.

| Component | Qualified value |
|---|---|
| OpenClaw | `2026.9.7` |
| Published core / Bicep / Docker packages | `0.46.0` / `0.22.0` / `0.24.4` |
| MCP / MAF core / Uvicorn | `1.28.1` / `1.19.0` / `0.54.0` |
| Immutable image ID | `sha256:5611ccff6015b5dd25d512c1f2dc6ab3cdfaecf9274a523c48cc07116fb38c89` |
| Compiler configuration SHA-256 | `d3f160d081dcf48e41f0f0cdf006595b380402ac9730f3ee920738ba616d87e1` |
| Prepared module manifest SHA-256 | `3bb31d522dc9f9626091534bbb6fe2620da993c9c5b22d327ffbea02b3f63ece` |
| Successful local report SHA-256 | `9627ca6cadd6657b0fa0a96f4488aa6cca03647435ae76dfc75ebf91c363d9a8` |

The MCP 1.28.1 baseline is deliberate: it is the pin on the tested candidate. The earlier MCP 1.26.0 evidence above remains historical. The observer checked the actual installed published versions and service source hashes before the checker accepted any results.

| Check | Observed result |
|---|---|
| Session separation | Two fresh Gateway session names mapped to two distinct MCP sessions on one service |
| Outcomes in both sessions | Valid and invalid completed with status `ok`; uncached dependency was incomplete with null verdict; all three outcomes confirmed cleanup |
| Result identity and projection | Expected source/config/image identities and exactly one projected content item in both sessions |
| Gateway authentication and tool policy | Missing Gateway authentication refused; forced `exec` and resource-helper requests refused in both sessions |
| Shared admission | A was still compiling when B received a busy tool error; B allocated no additional container and fabricated no workload result |
| Gateway turn abort | A's HTTP socket was closed while compilation was observed; a later `notifications/cancelled` matched A's typed request digest and MCP session digest, with HTTP 202 from that same observed exchange |
| Cleanup and isolation | A's exact container disappeared; a separately owned sentinel survived; the checker removed its sentinel in its finalizer |
| Continued use | B subsequently completed a valid call with confirmed cleanup |
| Final service state | After interrupting the dedicated processes, all three listeners were closed; the observer recorded `sessions=0`, `active=false`, `poisoned=false`; the retained owner had no containers |

The successful checker report was produced before stopping the processes. The final service state was inspected separately afterward. Closed listeners do not establish graceful Gateway runtime disposal: that lifecycle case still needs its own controlled check. The four specifically recorded resources from the earlier Docker-blocked run were also confirmed absent; this was a targeted inspection, without an unscoped cleanup.

On the same candidate and rebuilt image, the focused suites ran with `MAF_OPENCLAW_BICEP_IMAGE` set: **158 passed, no skips**. This includes all four opt-in Docker cases: HTTP MAF outcomes/cancellation/owned recovery, the published-dependency two-client HTTP smoke, stdio compiler outcomes/cleanup, and active-compiler cancellation/owned recovery. The published smoke reported the same six package versions as the Gateway service above. The offline transport cases in those files cover additional isolation and malformed-input behavior; they do not substitute for every real Gateway lifecycle case.

The checker recorded these source identities from the exact bytes read during execution. These are local file hashes, not Git blob hashes; checkout line-ending conversion can change them without changing the Python source. The active-service crash table below distinguishes the executed bytes from the LF-normalized Git files explicitly. Its report, observer evidence, provider results and process logs remain outside the repository; raw logs can contain host paths and diagnostic source content. The report digest above identifies the retained successful report without publishing those logs.

| Source | Executed file bytes SHA-256 |
|---|---|
| `server.py` | `95879a31bd6d4dccefa7fa620e86d24547c22568e30327760a3841419f00a591` |
| `workload_http.py` | `b291f4539b3e1d4a4ef3aa570683585da84cfb5b0911eddb20fda7e0cb366b33` |
| `workload_service.py` | `984c722e9fb732c79d7449e74be1ea3c84e06ae79d5df4eeb5be2391b68376ac` |
| `openclaw_gateway_http_check.py` | `35fc7ab63443d0695ef9799f63abe8d951c7a474f4778706b96a497916f320d8` |
| `openclaw_gateway_provider.py` | `f9bf7f8446e0cf620fb371d51cdacfbe2661b3cd0ba31af90436568b453f5403` |
| `openclaw_http_observer.py` | `9fabe5196de734dc225f494327d3b0eeb8fa13df4f053797d522f5a858a1daca` |

Reproduce with the HTTP procedure above and a freshly built prepared image, recording its immutable identity. For the accompanying transport checks, set `MAF_OPENCLAW_BICEP_IMAGE` to that identity and run `uv run pytest -q tests/test_mcp_workload_service.py tests/test_openclaw_bicep_prototype.py tests/test_openclaw_gateway_qualification.py`. Keep published-service and workspace-test dependency evidence distinct.

The following lifecycle execution completes the next bounded deliverable: Gateway restart/configuration reload and service restart with the retained owner, including reconnection and a controlled unknown outcome. Active/idle Gateway runtime disposal, selected service crashes and cleanup-failure recovery, and the remaining real-host transport/MAF combinations are still required for #1676. No independent watchdog, unattended recovery guarantee, actual-model qualification or Linux/macOS host result is established here.

## Reload, restart and withheld-result execution (2026-10-05)

The [lifecycle checker](../../../tests/fixtures/openclaw_gateway_lifecycle_check.py) first passed against the real Gateway and Docker on clean candidate `6b2842a24b9777499d64141046af3ce0e3aca6b0`. The checker at that stage repeated all cases successfully on clean candidate `94b3a63a21c06889118f378069a0ac117a48b81b`, supplying a mutable local image tag and resolving it to the immutable prepared image before any service launch. It first repeated the two-session HTTP baseline above, then exercised two additional logical Gateway sessions through each lifecycle transition. The host, OpenClaw, published Python dependencies, compiler configuration and immutable prepared image were the same qualified values listed above. The checker retained `complete_matrix: false`.

| Check | Observed result |
|---|---|
| Image identity | Docker inspection resolved the supplied local tag to the immutable image ID listed above; the service, sentinels and result checks all used that ID |
| Unknown outcome | The observer withheld one completed JSON tool result after confirmed cleanup; Uvicorn returned HTTP 500, and Gateway projected a transport error without a structured workload result |
| No implicit replay | Exactly one dispatch produced the withheld result; subsequent explicit turns and all lifecycle transitions brought the total to exactly 18 expected dispatches, with no extra dispatch through final shutdown |
| MCP configuration reload | Increasing the configured request timeout triggered a hot reload in the same Gateway process; both lifecycle sessions received accepted HTTP DELETE responses, then used distinct fresh MCP sessions for successful valid calls |
| Gateway process restart | The harness killed its idle Gateway process, waited for exit, and launched a replacement with the same isolated configuration and state; both logical sessions used fresh MCP sessions and completed valid calls |
| Graceful service restart | A local stop-file request invoked normal Uvicorn shutdown; the observer recorded zero sessions, no active call and no poisoned admission before the process exited successfully |
| Retained ownership and stale IDs | The replacement service retained identical owner-file bytes and identical service sources/dependencies; an MCP session initialized before shutdown received HTTP 404 afterward |
| Reconnection after service restart | Both Gateway sessions established distinct fresh MCP sessions and completed valid calls with confirmed cleanup |
| Isolation and final shutdown | The unrelated owner's sentinel survived every transition; the harness removed that exact sentinel, drained the service, reaped its child processes and verified empty owned scope and closed fixture listeners |

The fault is an explicit qualification control on the observer, enabled only by `--drop-result-file`. The next `tools/call` consumes that local file, buffers its response, records only completion/cleanup and pseudonymous correlation fields plus a body hash, and withholds all result bytes. It raises after the SDK handler returns so the fault does not become an SDK-generated workload response. Subsequent responses remain transparent. This qualifies the observed HTTP 500 unknown-outcome path; it does not establish arbitrary network partitions, lost streamed responses, active-process crash behavior or a universal exactly-once guarantee. The deterministic provider ends the turn after the tool error; actual-model decisions to retry remain unqualified.

The Gateway restart is deliberately an idle process kill and relaunch. It proves reconnection after process replacement, but does not prove graceful Gateway shutdown or selective active/idle runtime retirement. The accepted DELETE observations belong to configuration reload. The service restart is graceful and uses the retained owner directory; it does not substitute for killing the service while a compiler container is active.

That candidate's successful local report SHA-256 is `da5de023447241cb1b8e3eabe80b2b75f0f58d9cfd779086745228075be3d0c3`. The image/count hardening report on `2759de3d1dbb665ccef08a78f97ef84402376da3` remains historical at `e7d6c2bd5ac9aed1e9531891c02619421eeaf7883c28d3d4d527e41013226c5d`, and the initial report at `0f70995823891d3440edd3fdd8231677f4b1c866fa4bea8c27172a9991438c07`. Its service and provider source identities match the preceding table. The revised checkers, observer and unchanged Docker helper are identified below. Raw provider output, process logs, credentials and owner/session identities remain outside the repository. A separate post-run process inspection found no remaining process associated with the isolated qualification directory.

| Source | Executed file bytes SHA-256 |
|---|---|
| `openclaw_gateway_lifecycle_check.py` | `cf993e0a563a2f61109bb41120b4a6fe56b9f00fb2411e0c0ceefd3cb4af1737` |
| `openclaw_http_observer.py` | `65315a5301cb1e384d8440970276f9c5ecf10111d27e8755d769f52c57fef527` |
| `openclaw_gateway_http_check.py` | `7cc202deee62a2ebe0fa6dc6acd8fa00d7d7fcd1f22fec6ba69403416f19a9d5` |
| `openclaw_gateway_check.py` | `4786505bb3d6a7df0c6c99d1be25d9ad1a78c92db46c5be5669f30d098d8dda1` |

To reproduce, use the dedicated HTTP Gateway configuration from the earlier procedure as a template, with all three configured fixture ports free. Do not start those processes separately: this checker supervises its own provider, Gateway and published-dependency service. `--root` must name a new private directory outside the repository. The checker and standalone observer resolve image references through Docker inspection and refuse a malformed immutable ID. Both entry points inspect even an immutable ID to verify local availability. The checker replaces credentials and workspace/state paths, disables CLI respawning so the owned Gateway process can be killed precisely, and refuses a pre-existing root or occupied fixture port. A failed run produces no success report in its fresh root.

```bash
uv run python tests/fixtures/openclaw_gateway_lifecycle_check.py \
  --root "$TASK_ROOT/lifecycle-fresh" \
  --config "$OPENCLAW_CONFIG_PATH" \
  --bicep-config images/bicep-sandbox/prepared.bicepconfig.json \
  --image "$BICEP_IMAGE_ID" \
  --openclaw "$TASK_ROOT/node_modules/openclaw"
```

The output is `lifecycle-report.json` under that new root, with candidate identity, dirty state, source hashes, baseline results and lifecycle results. Keep it together with private transport/provider evidence and process logs. The offline evidence suite at that candidate had 71 passing cases, including refusal of duplicated calls/results, another exchange/session/service process, stale or incomplete completion, cleanup failure and fabricated projections; it also verifies that withholding is one-shot and leaves the next response intact. Additional tests cover Docker image resolution and service-launch arguments, reject malformed image identities, and require dispatch counts independently of observed evidence. That baseline required nine dispatches and none for denied tools; that lifecycle checker required eighteen again after final shutdown. Removing tag resolution from the launch path made one test fail, bypassing image-ID validation made five fail, and removing the fixed-count comparison made five fail. Structural checks allow schema names in error text while rejecting workload-result fields; malformed withheld bodies are refused with a body hash and no body content. Docker inspection failures retain a bounded diagnostic. Restoring the substring check made two cases fail, removing the image diagnostic made one fail, and removing malformed-body handling made seven fail. Those tests validate the checker rather than replacing live evidence.

The next case at that stage was selected service-crash recovery while a compiler container is active, followed by cleanup-failure refusal/recovery and selective active/idle Gateway runtime retirement. Registry saturation/churn and the remaining real-host transport/MAF combinations still need their matrix-specific evidence. [#1676](https://github.com/sokolaidev/maf-extensions/issues/1676) remains open; no independent watchdog, actual-model acceptance, host-crash durability or Linux/macOS qualification is established by this Windows execution.

## Active-service crash and retained-owner recovery (2026-10-06)

The extended [lifecycle checker](../../../tests/fixtures/openclaw_gateway_lifecycle_check.py) passed on clean candidate `5a1695aab53b3a01849d32d63338b06a600919f4` with the same pinned OpenClaw 2026.9.7, published Python dependencies, prepared image and compiler configuration recorded above. It repeated the baseline and all preceding lifecycle cases before exercising one additional service crash. The successful report SHA-256 is `addce2750af5b394e15efb9b0734ccfccc342630143bda564f6cfc1d25e35c35`; it retains `complete_matrix: false`.

| Check | Observed result |
|---|---|
| Active work at process death | Docker reported a Bicep compiler in the retained owner's sole container; the observer then recorded the matching active session and exited its Python process through `os._exit(86)`, without running shutdown cleanup |
| Independent survivor check | After the service process exited with status 86, Docker still reported that exact container and its Bicep process; the checker then paused the orphan so natural completion could not masquerade as recovery |
| Unknown outcome and no replay | Gateway returned a transport error without a workload result; one dispatch belongs to the crashed turn, and the complete sequence had exactly 21 expected tool dispatches through final shutdown |
| Startup reconciliation | The orphan remained paused and in the same owner scope until replacement startup; the replacement retained identical owner-file bytes, sources and dependency versions |
| Cleanup before readiness | At the actual ASGI startup-complete boundary, the observer independently queried Docker and found an empty owner scope; the supervisor then verified exact-orphan absence and successful authenticated readiness |
| Reconnection | Both existing logical Gateway sessions established distinct fresh MCP sessions and completed new valid calls with confirmed cleanup |
| Isolation and shutdown | The unrelated owner's sentinel survived the crash and recovery; final graceful shutdown left zero sessions, no active call, no poisoned admission, no owned containers and no fixture listeners |

The measured interval from observing the surviving compiler to observing its absence after replacement startup was 5.221 seconds in this execution. It includes the deliberately paused interval and client error settlement, and is not a recovery deadline or performance guarantee. An independent post-execution process and Docker inspection found no remaining fixture process or owned container.

This is a selected forced-process-exit case. The observer's opt-in `--crash-file` control refuses to exit without unfinished active work; it is enabled by the lifecycle checker, not by the prototype. The orphan is paused only after service death and independent compiler-survival observation. This prevents a naturally completed compiler from satisfying the reconciliation check, but does not qualify every running-container failure. No production service or binding code changed. Host crashes, daemon loss, cleanup-failure refusal/recovery, an independent watchdog, selective active/idle Gateway runtime retirement, actual-model retries and the remaining real-host transport/MAF combinations remain unqualified. [#1676](https://github.com/sokolaidev/maf-extensions/issues/1676) remains open.

Use the reproduction command above with a fresh `--root`; the extended checker includes this case and requires 21 dispatches. Keep `lifecycle-report.json`, `recovery.json`, transport/provider evidence and process logs together privately. The supervisor removes the exact deliberately orphaned container if qualification fails; a failed check writes no success report. Raw logs, owner/session/container identities and credentials remain outside the repository.

The offline evidence suite has 109 passing cases. New negative cases reject absent or repeated crash observations, wrong process/session correlation, completed or gracefully settled work, fabricated workload results, surviving resources, wrong recovery identity and readiness preceding cleanup. Startup observation is checked before its ASGI message is forwarded. These tests validate the checker and fault controls; the live execution establishes the bounded host behavior above.

| Changed source | Executed CRLF bytes SHA-256 | Git LF bytes SHA-256 |
|---|---|---|
| `openclaw_gateway_lifecycle_check.py` | `169ea6305f308ac5c44cce2eed52611809611bdd69796dbad13831bc4b981877` | `0a3704df986bc45032c4d46cc57c87b125f9de60c141612a1216b66649323c02` |
| `openclaw_http_observer.py` | `d20c3f6a20a38b2b0bb5af6ef24c3945860144192ea4f43f3f23f9c33707eb55` | `775460b4f73679ce86e64f587c21277eb0b28aad58cccb831ec1491a37c3c966` |

The executed service, provider, baseline checker and Docker helper retained the measured byte identities listed in the preceding evidence tables. For the two changed fixtures, the Git files at the executed candidate and the final PR revision are byte-identical to each other after LF normalization. Converting those LF files to CRLF exactly reproduces the measured execution hashes above. The retained report is unchanged; its `source_hashes` values describe executed bytes. A fresh LF checkout records the Git LF values instead. Compare like byte representations, or deliberately reproduce CRLF files when checking the historical execution digests; a clean Git status alone does not prove byte identity across checkout line endings.

## Status

The [2026-10-12 consolidated reconciliation](openclaw-qualification-closure-audit.md#consolidated-closure-reconciliation-2026-10-12) covers every original #1676 acceptance row using the separately recorded Gateway, Bicep/MAF and published transport evidence. Both finite follow-ups are merged. Qualification is complete for that supervised, selected baseline; the first-tool design disposition is recorded in the integration audit and #1898 delivers the separately recorded [installed worker](#installed-worker-qualification-2026-10-13). Historical reports and their `complete_matrix: false` values are unchanged.

| Work | State | Tracking |
|---|---|---|
| GitHub-hosted Linux Gateway-to-Docker sample | Qualified on the recorded Ubuntu candidate with deterministic provider and independent cleanup; broader Linux and real-model claims remain unqualified | [#2214](https://github.com/sokolaidev/maf-extensions/issues/2214) (closed) by [#2217](https://github.com/sokolaidev/maf-extensions/pull/2217) (merged) |
| GitHub-hosted real-model Bicep sample | Complete for the recorded Ubuntu/Azure OpenAI candidate with reasoning disabled: actual invalid/valid compiler results and independent cleanup passed | [#2288](https://github.com/sokolaidev/maf-extensions/issues/2288) (closed) by [#2294](https://github.com/sokolaidev/maf-extensions/pull/2294) (merged) |
| GitHub-hosted Linux actor-loss profile | Complete for the recorded Ubuntu v2 candidate: thirteen actor-loss cases and independent cleanup passed; broader failure modes remain unqualified | [#2386](https://github.com/sokolaidev/maf-extensions/issues/2386) (closed) by [#2387](https://github.com/sokolaidev/maf-extensions/pull/2387) (merged) |
| Current published Docker/Bicep candidate | Complete for the recorded worker 0.3.1 candidate: fresh baseline, all fifteen recovery cases and real-model Bicep sample passed | [#2542](https://github.com/sokolaidev/maf-extensions/issues/2542) (closed) by [#2545](https://github.com/sokolaidev/maf-extensions/pull/2545) (merged) |
| Numbered published Bicep sample | Complete: verified published worker quick start and routine deterministic hosted smoke; both compiler verdicts and independent cleanup passed | [#2657](https://github.com/sokolaidev/maf-extensions/issues/2657) (closed) by [#2659](https://github.com/sokolaidev/maf-extensions/pull/2659) (merged) |
| Linux Docker access and removal failure recovery | Complete for the reviewed v4 candidate: all fifteen cases passed with pre-probe startup observations and exact removal-command joins; broader failures remain unqualified | [#2413](https://github.com/sokolaidev/maf-extensions/issues/2413) (closed) by [#2414](https://github.com/sokolaidev/maf-extensions/pull/2414) (merged) |
| Linux Gateway-to-Docker sample | Recorded deterministic Linux-on-Docker-Desktop run passed; real-model behavior remains unqualified | [#2185](https://github.com/sokolaidev/maf-extensions/issues/2185) (closed) by [#2191](https://github.com/sokolaidev/maf-extensions/pull/2191) (merged) |
| Installed worker | Published 0.1.0; historical and fresh fixed-profile qualifications recorded separately below | [#1898](https://github.com/sokolaidev/maf-extensions/issues/1898) (closed) by [#1920](https://github.com/sokolaidev/maf-extensions/pull/1920) (merged) |
| Bicep host qualification | First-tool design and finite supervised qualification complete; installed worker delivered separately in #1898; actual LLM behavior and full crash recovery remain unqualified | [#1638](https://github.com/sokolaidev/maf-extensions/issues/1638) (closed) by [#1901](https://github.com/sokolaidev/maf-extensions/pull/1901) (merged) |
| Multiple Gateway sessions | Finite acceptance reconciled across recorded Gateway evidence, five Bicep/MAF cases and 43 published transport cases with 109 SDK retirements; qualification complete. Active MAF callers can remain pending until their request timeout after service retirement; broader stress, crash and platform scenarios remain unqualified | [#1665](https://github.com/sokolaidev/maf-extensions/issues/1665) (closed) by [#1677](https://github.com/sokolaidev/maf-extensions/pull/1677) (merged); [#1675](https://github.com/sokolaidev/maf-extensions/issues/1675) (closed) by [#1680](https://github.com/sokolaidev/maf-extensions/pull/1680) (merged); [#1676](https://github.com/sokolaidev/maf-extensions/issues/1676) (closed) by [#1882](https://github.com/sokolaidev/maf-extensions/pull/1882) (merged); [#1850](https://github.com/sokolaidev/maf-extensions/issues/1850) (closed) by [#1865](https://github.com/sokolaidev/maf-extensions/pull/1865) (merged); [#1851](https://github.com/sokolaidev/maf-extensions/issues/1851) (closed) by [#1870](https://github.com/sokolaidev/maf-extensions/pull/1870) (merged) |


## Startup cleanup refusal and explicit Gateway recovery (2026-10-06)

The extended lifecycle checker passed on clean candidate `ca1d6271e67272fdbf72790a9646a93b761f05e9`, using the same pinned OpenClaw 2026.9.7, published Python dependencies, immutable prepared image and compiler configuration above. The report SHA-256 is `4edfcad41e1b60d114c24ad8fc2643713ba06f8c74874f9a352cceb7cdc4725a`; the private `cleanup-refusal.json` evidence SHA-256 is `1de180a75e3854a3fe28c214937ba813732b0979f4dc7a317c2b1a19b75319df`. The report retains `complete_matrix: false` and repeats the baseline, reload/restart, withheld-result and active-service crash cases.

| Check | Observed result |
|---|---|
| Exact retained orphan | The compiler survived forced service exit and was then paused; its owner-file bytes and sole-container identity remained unchanged |
| Injected cleanup refusal | The observer returned false at the Bicep resource cleanup contract, once during replacement startup and once during startup rollback, only while Docker independently reported that exact orphan in the retained scope |
| Readiness and admission | The service reported failed ASGI startup with poisoned admission, no active call and zero sessions; pinned Uvicorn exited with status 3, and the supervisor observed a refused TCP connection rather than a ready listener |
| Gateway refusal | Fresh turns in both existing logical sessions reported the Bicep binding disconnected, with no workload result and zero additional service dispatches |
| Service recovery | Removing the fault and restarting with identical owner bytes, source identities and dependencies removed the paused orphan before ASGI startup completion and authenticated readiness |
| Gateway recovery | An explicit idle Gateway process restart rebuilt discovery; both logical sessions obtained distinct fresh MCP sessions and completed newly submitted valid calls |
| No replay and isolation | Exactly 21 service dispatches remained through final shutdown; the unrelated owner's sentinel survived, and independent post-execution inspection found zero owned containers and fixture processes |

The observer's opt-in `--refuse-cleanup-file` names the exact retained orphan. While present it reports unconfirmed cleanup without calling the underlying resource cleanup; a mismatched owner/container refuses the fault. Removing the file restores delegation to the real resource cleanup. This injects the service's cleanup-result boundary, not a Docker API, permission or daemon failure. No production service or binding code changed. The fault is persistent across both startup cleanup attempts and never edits the retained owner directory.

Service readiness alone did not restore the Gateway's tool catalog in a preceding clean attempt (`9cbcad99`). Both refused turns reported the disconnected binding; after service recovery, the next turn failed before tool execution because the explicit allowlist matched no registered callable tool. That attempt wrote no success report. The successful procedure therefore includes an explicit idle Gateway restart after service readiness, retaining the logical session names and submitting new calls. It does not qualify automatic discovery recovery, arbitrary retries or transparent replay. The prior active-crash evidence without intervening refused turns remains a separate, narrower observation.

Use the same reproduction command above with a fresh root. The checker creates and removes its fault file, retains `cleanup-refusal.json` alongside `recovery.json`, `lifecycle-report.json` and private transport/provider evidence, and rejects an unexpected successful startup, another orphan/process, missing refusal attempts, wrong exit status, an unrelated Gateway error or fabricated workload projection. The offline evidence suite has 150 passing cases. Removing the no-readiness/no-dispatch check made three negative cases fail. The complete local gate passed with 14,782 tests and 906 skips; Markdown examples and 226 live documentation trackers also passed. These checks validate the harness separately from the real Gateway/Docker execution.

The changed fixtures were executed with LF bytes, identical to the committed Git bytes in this candidate. Other source identities are unchanged from the preceding execution.

| Changed source | Executed and Git-LF SHA-256 |
|---|---|
| `openclaw_gateway_lifecycle_check.py` | `a2e3dcaee1d86da0d7a75b96eea5754cc35bc1499190a97a771ac195921529ad` |
| `openclaw_http_observer.py` | `01e87632aed5aa1e9dac1f71cb5870505f279f3e4b3639e2dbb66d16d6ba17fe` |

[#1676](https://github.com/sokolaidev/maf-extensions/issues/1676) remains open. Cleanup failure after a completed call, automatic Gateway discovery recovery after an unavailable service, selective active/idle runtime retirement, registry saturation/churn and the remaining transport/MAF combinations still need evidence. Host/daemon crashes, actual-model retry decisions, an independent watchdog and unattended operation remain unqualified.


## Completed-call cleanup confirmation: next bounded case (2026-10-07)

The next qualification slice targets the shared resource check after the real Bicep binding has returned a completed valid result with confirmed inner cleanup. The observer records that result's identities, then an opt-in `--refuse-completed-cleanup-file` makes the resource check return false. Docker scope inspection remains independent: this selected fault does not manufacture a retained container or simulate a Docker removal/daemon failure. The service must suppress success, report `cleanup_failed` with `cleanup: failed`, refuse readiness and refuse new work in both existing Gateway sessions, including after removal of the fault control. The expected recovery is an explicit service restart with the same owner followed by an idle Gateway process restart and two newly submitted valid calls. It does not claim automatic discovery recovery.

The checker requires one binding execution for the failed call, no binding executions for either poisoned-session probe and exactly 26 MCP tool dispatches across the full baseline and lifecycle sequence. The latter includes two error-only poisoned-session probes. It checks the recorded poisoned shutdown separately from clean shutdowns, preserves the unrelated owner, and retains `complete_matrix: false`. Candidate-specific live results will be recorded separately after execution; this paragraph specifies the case and is not live evidence.

A regression using the real HTTP composition confirmed that a resource-level refusal could set `status: cleanup_failed` while retaining `cleanup: confirmed` when the validator itself was not poisoned. The binding failure projection now treats `cleanup_failed` as failed cleanup independently of the validator's state. The regression covers the inner sweep, outer sweep and resource-only refusal, checking suppressed completion/verdict, error semantics, readiness and subsequent admission.


## Completed-call cleanup refusal and explicit recovery (2026-10-07)

The extended lifecycle checker passed on clean candidate `87f352ed885a89c0bfa02e88ada13931007bf18c`, repeating the two-session baseline and every preceding lifecycle case with the same pinned OpenClaw 2026.9.7, published Python dependencies, compiler configuration and prepared image recorded above. The successful report SHA-256 is `195e8cdddb3506cf73dc179f7d1b4c73b1a70be470abfe605507679300ff0ecb`; private `completed-cleanup.json` evidence SHA-256 is `7966223e99712bd51ddf459e51c1fc7a8608e1514724b19aadb34397821ff503`. The report retains `complete_matrix: false`.

| Check | Observed result |
|---|---|
| Completed work before refusal | The unchanged binding execution returned a completed valid result with confirmed inner cleanup and matching source/configuration/image identities; the observer recorded it before refusing the shared resource check |
| Fault boundary | The observer returned false without calling the shared resource cleanup; an independent Docker query found the owned scope empty after the binding sweep. This is a cleanup confirmation failure, not an observed Docker removal failure |
| Returned result | Gateway projected one content item with error status and a structured `cleanup_failed` result: `completed: false`, null verdict and `cleanup: failed`, retaining the submitted source/configuration/image identities |
| Sticky admission | After the supervisor removed the fault file, both existing MCP sessions received the service-unavailable tool error without a structured workload result; neither executed the binding, and authenticated readiness returned HTTP 503 |
| Poisoned shutdown | Normal service shutdown drained both sessions and the active slot; the observer retained the poisoned state and exited with status 1 rather than reporting clean service health |
| Explicit recovery | Restart with identical owner-file bytes, sources and dependencies found an empty owned scope at ASGI startup completion and became ready; an explicit idle Gateway restart gave both logical sessions fresh MCP sessions and valid newly submitted results |
| No replay and isolation | Exactly 26 MCP tool dispatches through final shutdown, including the two refused probes; the unrelated sentinel survived. Independent post-execution inspection found zero owned containers and fixture processes |

The opt-in observer flag is `--refuse-completed-cleanup-file`. The fault requires a real completed valid binding result and the same call still holding service admission. It records only allowlisted result identities and pseudonymous transport correlation, returns the binding result unchanged, and refuses at the subsequent resource check. With the file absent, it delegates to the actual resource cleanup. The resulting service poison persists after file removal. The Bicep failure projection fix is in the executed `server.py`; the shared service and HTTP implementation are unchanged.

Reproduce using the lifecycle command above with a fresh private root. Retain `completed-cleanup.json` together with the existing report, startup-refusal/recovery evidence and provider/transport logs. The checker now requires 26 dispatches, one completed binding result for the fault, no binding execution for either poisoned probe, one poisoned shutdown between two clean shutdowns and a final empty owned scope. The 21-dispatch records above remain historical evidence for their named candidates. Private logs, credentials and owner/session/container identities are not committed.

The three changed Python sources were executed with LF bytes identical to the Git files at this candidate. Other source hashes remain those recorded for the preceding execution.

| Changed source | Executed and Git-LF SHA-256 |
|---|---|
| `server.py` | `6fd855751df41e3f841bda44a26a53841b0aa12c760398153a3ed6a903c281d5` |
| `openclaw_gateway_lifecycle_check.py` | `a7b97bc3fde11b6a18111920d1759d7f70453e660c285f11b21a4d3eade913b3` |
| `openclaw_http_observer.py` | `dd8f2009a921388cc2422d11b0a80b16dc10430c4e9aa0fbbf366598bd292461` |

This selected post-completion confirmation fault does not establish retained-container recovery after a Docker removal failure. Actual Docker cleanup/daemon failures, automatic Gateway discovery recovery, selective active/idle runtime retirement, registry saturation/churn and the remaining transport/MAF combinations still require evidence. Host crashes, actual-model retry decisions, an independent watchdog and unattended operation remain unqualified. [#1676](https://github.com/sokolaidev/maf-extensions/issues/1676) stays open.


Local verification passed the full gate (15,469 tests passed, 908 skipped), the focused qualification/HTTP/prototype suite (353 passed, four opt-in live cases skipped), and all four of those opt-in Docker cases in a separate execution. The live selection reported 22 passes because it also includes 18 offline setup/cleanup variants. The live cases cover HTTP MAF cancellation/owned recovery, the published-dependency HTTP smoke, stdio compiler outcomes and active-compiler cancellation/owned recovery. Workspace checks and the published-dependency service remain separate evidence classes. Final documentation checks passed 224 structure tests, Markdown examples, all 20 sample dependency-floor checks and 226 live tracker references. These are local results; hosted CI is recorded on the delivering PR.


## Selective Gateway session retirement: bounded design (2026-10-07)

The next case uses the pinned Gateway's public `sessions.delete` RPC, invoked by its own CLI against the isolated loopback configuration. The checker selects exact generated HTTP session keys from `sessions.list` and supplies `expectedSessionId`; it never deletes a default session or operates outside its private Gateway. In OpenClaw 2026.9.7, session deletion drains active work before `cleanupSessionBeforeMutation` requests MCP runtime retirement. This source path motivates the test; it is not runtime evidence.

After the existing 26-dispatch sequence, A begins a long compilation. Deleting idle B must produce an accepted, correlated MCP DELETE and remove only B's server registration while the exact compiler and A's active slot survive, with no cancellation notification. A fresh B session must receive busy without another container. Deleting active A must then produce matching accepted MCP cancellation and a targeted DELETE, remove the exact compiler and A's registration, and preserve B's replacement session for successful later work. A newly submitted call in A must establish a fresh MCP session. The selected sequence requires exactly 30 tool dispatches and no service or Gateway restart during these deletions. Other disposal triggers, registry saturation/churn, automatic discovery recovery and the remaining matrix stay open.


## Selective idle and active session deletion: live result (2026-10-07)

The complete lifecycle sequence passed on clean candidate `59bc3e5e50b4ae509a3e62649231520d3eee7500`, using the same pinned OpenClaw 2026.9.7, published Python dependencies, prepared compiler image and configuration recorded above. The report SHA-256 is `ccb2ca8e61ef23635a28194604bc9715d2eb25a559984f10ec7c571c38c3722f`. It records exactly 30 tool dispatches and retains `complete_matrix: false`.

| Check | Observed result |
|---|---|
| Idle B deletion | The public `sessions.delete` RPC acknowledged the selected logical session. Its MCP DELETE returned HTTP 200, the registration finished retiring, and only A remained registered. A's exact compiler and active slot survived; no cancellation notification was sent |
| B reconnects while A runs | B established a fresh MCP session and received busy without creating another container or disturbing A's compiler |
| Active A deletion | Gateway delivered cancellation for A's exact MCP request/session and received HTTP 202, then sent a targeted DELETE. A's registration finished retiring, its exact compiler container disappeared, and B's replacement registration survived |
| Aborted HTTP turn | The pinned Gateway returned HTTP 500 with `api_error` / `internal error`; the provider received no projected workload result for that turn. The error alone is not cancellation evidence: the checker separately requires correlated accepted cancellation and exact-container removal |
| Subsequent work | B completed a valid call using the same replacement MCP session; a new call in A completed using a fresh MCP session |
| Ownership and shutdown | Both deletions used the same Gateway/service processes and unchanged owner-file bytes. The unrelated sentinel survived, exactly 30 dispatches remained through shutdown, and independent inspection found zero owned containers and fixture processes |

MCP DELETE acceptance and registry removal are separate events. The service retains the registration until active work, SDK processing and HTTP handlers drain. The observer attaches a completion callback to the existing retirement task and records registry/active-slot state after it finishes; it does not change retirement behavior or await cleanup in the HTTP response path. The checker bounds its wait for that event to 30 seconds and verifies the selected session, exchange, process boot, timestamps, completed retirement task and surviving registration. No production service or binding code changed.

Two preceding attempts produced no success report. Candidate `bbe0d8f3` incorrectly expected registration removal at HTTP response completion; the real response still carried the retiring record while asynchronous cleanup continued. Candidate `009d1551` passed both selective retirement checks but incorrectly expected HTTP 200 for the aborted chat turn. Inspection of the pinned Gateway's non-streaming error handler confirmed the generic HTTP 500 projection. Both attempts cleaned up completely. The successful candidate separates acceptance from retirement and pins that abort response while retaining the independent cancellation, resource and no-result checks.

Reproduce with the lifecycle command above and a fresh private root. Retain `retirement-idle.json` (SHA-256 `52feaf828fee67ccc80122ec965c9a8ea5056206426753eafe203abd4ee25b91`) and `retirement-active.json` (SHA-256 `5f7915869ac9d64105be30d0c3a66fd24844e2569af080c5a24af285e5d55bfb`) alongside the lifecycle report and existing private provider/transport evidence. Earlier 21- and 26-dispatch reports remain historical evidence for their named candidates. Credentials, host paths and raw session/container identities remain private.

The changed fixtures' executed LF bytes match Git at the successful candidate; other source identities remain unchanged from the completed-call cleanup execution above.

| Changed source | Executed and Git-LF SHA-256 |
|---|---|
| `openclaw_gateway_lifecycle_check.py` | `73694a733849230310b9239c1e820e5086957b4e349a1e4cbb2669e037509195` |
| `openclaw_http_observer.py` | `e0758505a8d6863fa77904d1a34d5d3b9ed6112b01345f421609733057b2604c` |

This qualifies the selected public session-deletion trigger only. Other Gateway retirement triggers, registry saturation/churn, actual Docker removal/daemon failures, automatic discovery recovery and the remaining real-host transport/MAF combinations stay open in [#1676](https://github.com/sokolaidev/maf-extensions/issues/1676). The provider remains deterministic; actual-model retries, host crashes, an independent watchdog and unattended operation remain unqualified. Separate live MAF/stdio cases were not rerun for this fixtures-and-evidence-only change.

The corrected evidence suite passed 304 tests; final documentation structure/path checks passed 381 tests. Markdown examples and 228 live documentation tracker references passed. These offline checks validate the checker and documentation separately from the real Gateway/Docker execution. Full local gate and hosted CI results are recorded on the delivering PR.

A subsequent observer-only correction decodes session headers with replacement, matching the wrapped HTTP adapter. Offline regressions compare the actual adapter and observed responses for DELETE, GET and POST with a non-ASCII session header: authenticated requests retain HTTP 404 and unauthenticated requests retain HTTP 401, with no registry allocation or retirement event. The focused suite now passes 310 tests. The full live lifecycle was not rerun for this malformed-header correction; the successful live evidence and hashes above remain tied to candidate `59bc3e5e50b4ae509a3e62649231520d3eee7500`.


## Registry saturation and bounded session churn: next case (2026-10-08)

The next bounded case fills the unchanged eight-slot HTTP registry through eight distinct real Gateway sessions. The independently runnable `--case registry` starts a fresh service and Gateway; the default combined lifecycle mode retains all preceding checks. Three idle delete/reconnect cycles reuse one slot while preserving the other seven sessions; those seven must subsequently execute valid calls with unchanged MCP identities. A ninth logical session then fails initialization with HTTP 503 at the MCP service, without a tool dispatch, binding execution or registry change. After freeing a slot, a separate probe records whether Gateway retries discovery. The independent case requires 18 tool dispatches and writes `registry-report.json`; combined lifecycle mode requires 46. Neither mode restarts the Gateway/service during the registry case.

The observer samples adapter registrations, pending request IDs/handlers and the pinned SDK's live server tasks and request-stream counts on authenticated readiness probes. Retirement evidence separately requires the selected SDK task to finish, its transport to terminate and its request streams and adapter request bookkeeping to reach zero. This uses MCP 1.28.1 internals for observation only and does not change admission or retirement behavior. Exact session sets, owner bytes, process identity, empty owned container scope and the unrelated sentinel are checked between steps. Candidate-specific live evidence is recorded below. Idle expiry, other retirement triggers, prolonged/concurrent churn, actual Docker removal failures and remaining transport/MAF combinations stay outside this selected case.

Two combined executions of candidate `5b1ee79f` stopped before reaching the registry case: one compiler returned an incomplete result before active deletion, and another execution observed an unexpected cancellation notification during idle deletion. Neither wrote a success report. The independent registry mode preserves the strict combined checks and qualifies only its own capacity/churn sequence; it does not turn either failed combined attempt into accepted lifecycle evidence.

The first independent registry execution (`6e6214d4`) filled all eight slots and proved MCP initialization refusal without work allocation. After an idle deletion drained SDK and adapter state to seven slots, the subsequent Gateway turn failed before provider execution or another MCP initialization, reporting that its explicit allowlist matched no callable tools. This establishes a post-refusal discovery limitation, not failed slot reclamation. The retained checker measures bounded churn before overflow and separately pins the free-slot catalog refusal; automatic recovery remains unqualified.


## Registry capacity, bounded churn and discovery refusal: live result (2026-10-08)

The independent `--case registry` execution passed on clean candidate `d595d660a65af51e0875e544aaf7f6d2bb7dd302`, retaining the pinned OpenClaw 2026.9.7, published Python dependencies, prepared compiler image and configuration recorded above. Its `registry-report.json` SHA-256 is `1c7d092e660709000901ed2a5fc46a183d7b65cea5631d94312f9a19ec4098cf`; `registry-churn.json` SHA-256 is `484c5c3c6534b8200472b9ced0a482cc53f5a47c90afc64dea2704e19c5f8180`. The report records 18 tool dispatches, `case: registry` and `complete_matrix: false`.

| Check | Observed result |
|---|---|
| Capacity and idle state | Eight distinct Gateway sessions filled all eight service registrations. Readiness snapshots matched the exact session set and live SDK tasks, with no unfinished tool work or stale adapter request IDs |
| Three cycles before overflow | Each selected public `sessions.delete` retired one idle registration, finished its SDK task, terminated its transport and drained SDK streams and adapter bookkeeping. Each newly submitted call established a fresh MCP identity and returned a valid result; counts followed 8 to 7 to 8 |
| Unaffected sessions before overflow | All seven other sessions subsequently completed valid calls using their unchanged MCP identities |
| Ninth logical session | MCP initialization returned HTTP 503 with eight registrations retained and no binding execution or tool dispatch. Gateway projected HTTP 500 with `api_error` |
| Slot reclamation after refusal | Deleting one occupied logical session again drained SDK/adapter state and freed a slot; the service remained ready with seven registrations |
| Gateway discovery after refusal | A new call for the deleted logical session failed with HTTP 500 before provider execution or another MCP initialization. The scoped Gateway log reported no callable tools matching that session's explicit allowlist. The report records `reconnected: false`, `reason: no_callable_tools`, one free slot and zero MCP initialization attempts |
| Isolation and final shutdown | Gateway/service processes and owner-file bytes stayed unchanged throughout the case. The unrelated sentinel survived; shutdown was clean with exactly 18 dispatches. Independent inspection found zero owned containers and fixture processes |

Slot reclamation is therefore verified, while automatic Gateway discovery recovery after saturation is not. The successful calls in the churn and unaffected-session checks occurred before the capacity refusal; this execution does not establish that surviving sessions remain callable afterward. The refusal probe records the observed pinned-host behavior and is not a recovery implementation. Investigating discovery invalidation and retry after transient initialization failure is the next bounded priority in [#1676](https://github.com/sokolaidev/maf-extensions/issues/1676).

Reproduce using the lifecycle command above with `--case registry` and a fresh private root; retain both registry JSON records and the private provider, transport and Gateway logs. The two preceding combined attempts and the first independent attempt described above produced no success report; independent inspection found no owned containers or fixture processes after each. The final independent result does not requalify the combined 46-dispatch lifecycle sequence. Separate live MAF/stdio cases were not rerun. Idle expiry, other retirement triggers, prolonged/concurrent churn, actual Docker removal/daemon failures and the remaining transport/MAF matrix stay open. The provider remains deterministic; actual-model retries, host crashes, a watchdog and unattended operation remain unqualified.

All eight executed Python source hashes match Git bytes at the successful candidate. The changed sources are listed below; the other five retain the recorded baseline identities.

| Changed source | Executed and Git-LF SHA-256 |
|---|---|
| `openclaw_gateway_http_check.py` | `c2c46e21b62739cfb9a65b491491fb858c7245d92236700d8ffd5e839175ac67` |
| `openclaw_gateway_lifecycle_check.py` | `11f039c44df9d5fb8fe0c4a45844bf398854f313db5f4a17284fba4ab7defa4c` |
| `openclaw_http_observer.py` | `80246424d3450df7696245282a387ce0f767020511d475212f9ea5417e122349` |

The full local gate passed 16,915 tests with 909 skipped, plus lint, formatting, package/root type checks, documentation paths and implicit-concatenation checks. Its test collection preceded the final catalog-refusal refinement; the final focused evidence suite then passed 412 tests. These offline results are separate from the real Gateway/Docker run and hosted CI on the delivering PR. Production service and binding code are unchanged.

The final shutdown validator additionally requires the last service process to exit with status zero in both registry and combined modes; drained observer records alone cannot establish process success. Offline regressions reject failed, killed or unfinished process exits even with otherwise clean shutdown evidence. This assertion was added after the recorded live candidate and has not been rerun live; that historical report establishes the recorded drain/resource observations but did not independently assert the final service exit status.


## Discovery after capacity refusal: bounded follow-up (2026-10-08)

Source inspection of the pinned OpenClaw 2026.9.7 package identifies process-wide startup backoff keyed by workspace, agent directory, requester scope, server name and configuration fingerprint; the key does not include the logical session. A first failure sets a 30-second deadline for other runtimes sharing that key. The runtime owning that first failure may retry after five seconds. Each runtime also caches a failed catalog: once its deadline passes, `getCatalog` starts a background refresh and returns the stale catalog to the triggering caller. An explicit allowlist with no callable tool then fails before provider execution. This source reading motivates the next case; it is not evidence of runtime recovery.

The registry checker retains the immediate refusal probe, then waits 35 seconds with no new turns and requires no discovery or workload replay. A new turn must trigger a background MCP initialization and tool listing while still receiving the stale-catalog error before provider execution. After correlated successful discovery, a separately submitted turn must complete with the fresh MCP identity; all seven unaffected sessions must remain callable with their original identities. The Gateway and service must remain the same processes, ownership bytes and the unrelated sentinel must survive, and final service exit must be zero. This extends the independent case to 26 dispatches and the combined case to 54. It changes no production or installed Gateway code; candidate-specific live results are recorded below.


## Delayed discovery recovery without restart: live result (2026-10-08)

The independent `--case registry` sequence passed on clean candidate `b7cfa908b28e224e2393666b71477c10f44d6e09`, using the unchanged pinned OpenClaw 2026.9.7, published Python dependencies, prepared compiler image and configuration. The checker and evidence tests changed; the installed Gateway, prototype service and binding did not. `registry-report.json` SHA-256 is `949fe59a43cb49f4a544cb6b951b2cb8ec02b1831bc2c59d2401a56f9ddedabb`; `registry-churn.json` SHA-256 is `1b68454089e9ad7b4a83dc9b149f7ac1e523c588593d50bc2a0ab6e6f7d99e7c`. The report records 26 dispatches and retains `complete_matrix: false`.

| Check | Observed result |
|---|---|
| Earlier bounded sequence | Eight occupied slots, three delete/reconnect cycles and seven unaffected-session calls passed; the ninth logical session received MCP initialization HTTP 503 without workload execution |
| Immediate free-slot probe | Deleting one occupied session freed a slot. A new turn in that logical session failed with the allowlist/catalog error before provider execution or another MCP initialization |
| Dormant cooldown | The checker waited 35 seconds without submitting a turn. No discovery attempt, tool call, binding execution or retirement occurred; seven service registrations remained |
| Refresh-triggering turn | A new turn still returned HTTP 500 with the catalog error and never reached the provider. It triggered exactly one successful MCP initialization and one successful tool listing on a fresh protocol session, restoring the registry to eight |
| Newly submitted work | A separate new turn completed with that fresh MCP identity. All seven other logical sessions then completed valid calls using their unchanged MCP identities |
| Replay and ownership | No refused turn reached the provider later, and exactly 26 tool dispatches remained through shutdown. Gateway/service processes and owner bytes were unchanged throughout; the unrelated sentinel survived |
| Final shutdown | The service exited with status zero and drained its SDK/adapter state. Listener shutdown passed; independent inspection found zero owned containers and fixture processes |

This narrows the earlier discovery conclusion: the immediate refusal is reproducible, but it does not establish a permanent catalog failure. The earlier candidate's free-slot snapshots occurred about 5.4 and 6.3 seconds after the capacity response, inside the cross-runtime 30-second backoff identified in the pinned source. In this execution, recovery required a new turn after the wait to trigger background discovery and a subsequent new turn to execute work. Waiting alone did not refresh the catalog. These were deliberately distinct submitted turns, not an automatic retry of a workload with an unknown outcome. The 35-second wait is a qualification margin around the source's first-failure cooldown, not a measured minimum, user-facing recovery SLA or generic retry policy.

The source explanation has two parts. `createServerMcpRuntime` builds the shared startup key without a logical session identity, so a capacity refusal can suppress initialization in a different runtime sharing that configuration. `connectWithMcpStartupBackoff` doubles the initial 15-second delay to 30 seconds; it grants the originating runtime a five-second first retry and increases later failure delays up to ten minutes. Separately, `getCatalog` returns the cached empty catalog while launching its due background refresh. The explicit allowlist guard then rejects a turn with no callable tools before provider execution. The live evidence pins this selected first-failure, different-runtime path; it does not measure the originating-runtime retry or later exponential delays.

All eight executed Python sources match Git bytes at the successful candidate. The lifecycle checker SHA-256 is `63278786aa39bce4d555e08335b1174ca66ec91778f61f6c3357829d39363826`; the other seven retain their preceding recorded identities. The report also records the exact installed Gateway files used for source analysis:

| Packaged source relative to OpenClaw `dist/` | SHA-256 |
|---|---|
| `agents/agent-bundle-mcp-runtime.js` | `7fd725036af0dbc99aa4d9791eb70b277770902b1d021098650adeb4275d5e92` |
| `agent-bundle-mcp-manager-api-CCU0OWCp.mjs` | `4ec2bab7d23d032a1eaac5d136c8b2b26ed1c5285793f7bad9b330601f8beac6` |
| `builtin-openclaw-dCw2mRD9.mjs` | `7c408f516754ffb156c23d27727a325fa56785c8d514276d79bd843053712a38` |

Reproduce with the existing lifecycle command plus `--case registry` and a fresh private root. The current independent case requires 26 dispatches; the default combined case now expects 54, but that combined sequence was not rerun. Historical reports retain their original counts and candidate boundaries, including the earlier final-exit assertion limitation; this live candidate executes the strengthened zero-exit check. Keep both registry JSON files and private provider/transport/Gateway logs. Credentials, host paths and raw identities remain outside the repository.

The focused evidence suite passed 464 tests, including rejection of wrong boots/exchanges/session identities, duplicate or missing discovery records, failed responses, invalid ordering, active/poisoned/nonempty state mismatches and any workload replay during refresh. Other startup-unavailability/restart recovery cases, repeated failure backoff, concurrent discovery, idle expiry, other retirement triggers, actual Docker failures and remaining transport/MAF combinations are not qualified by this result. Separate live MAF/stdio checks were not rerun. No model retry policy, watchdog, host-crash or unattended-operation claim is made, and [#1676](https://github.com/sokolaidev/maf-extensions/issues/1676) remains open.


## Initially unavailable service: bounded follow-up (2026-10-08)

The independent `--case unavailable` starts the Gateway and deterministic provider while the configured MCP service has no process or listener. Two logical sessions must fail with the explicit allowlist/catalog error before reaching the provider; the owner file and transport evidence must still be absent. The checker then starts the service once, verifies the pinned environment and empty owner/registry state, and waits 35 seconds without submitting work. No discovery or replay is permitted during that interval.

Each failed logical session then receives a new discovery-triggering turn. The selected pinned behavior must return the stale-catalog error without provider execution while completing one correlated MCP initialization and tool listing. A separately submitted turn must succeed on that fresh identity, and both sessions must later succeed with their identities unchanged. The case requires exactly four tool dispatches, unchanged Gateway/service processes after service startup, unchanged owner bytes, preservation of the unrelated sentinel, drained state and final service exit zero. It writes `startup-report.json` and `startup-discovery.json`, retains `complete_matrix: false`, and does not rerun the longer registry or combined lifecycle sequences. Candidate-specific live evidence is recorded below.


## Initial service absence and two-session recovery: live result (2026-10-08)

The independent `--case unavailable` execution passed on clean candidate `db54ccf4722d7231eda9f8203748e96dac5ba71f`, retaining OpenClaw 2026.9.7, the published Python dependencies, prepared compiler image and configuration recorded above. The installed Gateway, prototype service and binding were unchanged. `startup-report.json` SHA-256 is `0031db2d1164be7531665c26ce47789c3e9dc7548ea24652f83e6159ae350b4a`; `startup-discovery.json` SHA-256 is `cbc9e9b9abdc1153c570bb195a528ed5d7650b0803502a9c074f8725d6aa0429`. The report records four tool dispatches, `case: unavailable` and `complete_matrix: false`.

| Check | Observed result |
|---|---|
| Initial session A and B turns | Both returned the pinned Gateway HTTP 500 catalog/allowlist error before provider execution. The service process had not been started, its port was closed before and after each turn, and both the owner file and service transport evidence were absent |
| Service becomes available | Exactly one service startup was recorded. The published environment matched, startup found an empty owner scope, and authenticated readiness observed zero adapter registrations and SDK tasks |
| Quiet cooldown | No new turns were submitted for 35 seconds. No service request, binding execution or retirement occurred, and both registry/SDK counts remained zero |
| A and B refresh turns | Each newly submitted turn returned HTTP 500 from the stale catalog without reaching the provider, while completing exactly one successful MCP initialization and tool listing. Correlated evidence established distinct fresh identities and registry/SDK counts of one then two |
| New work and connection reuse | A separately submitted turn in each logical session completed a valid workload result on its recovered identity. Both then completed another valid call using the same identities; exactly four tool dispatches occurred |
| Replay and ownership | None of the initial or refresh-triggering failed turns reached the provider later. Gateway stayed running; the service started once and stayed running after that start. Owner-file bytes and the unrelated sentinel were preserved |
| Final shutdown | The service exited with status zero, drained session/active state and closed its listener. Independent inspection found zero remaining owned containers and fixture processes |

This qualifies an initially absent loopback service that is subsequently started once. It does not simulate failed startup cleanup, a poisoned live service, dropped connections during active work or a daemon outage. The two initial Gateway failures have independent process/listener/file observations rather than MCP HTTP response evidence, because no MCP server exists at that stage. Subsequent initialization and listing are validated against actual service transport observations. A generic Gateway HTTP 500 alone would not satisfy either stage.

The first-failure backoff and cached-catalog explanation from the capacity case is consistent with this execution. A ready service did not cause spontaneous discovery during the quiet interval; new turns triggered it. The triggering turns still failed before provider execution, and only separately submitted work completed. This is not a policy for automatically retrying unknown workload outcomes or a recovery latency guarantee. The 35-second interval is a bounded qualification margin; earlier retry timing and repeated exponential backoff were not measured.

All eight executed Python source hashes match Git bytes at the successful candidate. The changed lifecycle checker SHA-256 is `76c82fc5ebdbf4b8b134fb63eec55628539eccd791b62b6b9264927403c823a3`; the other seven retain their preceding recorded identities. The three installed Gateway discovery/allowlist source hashes exactly match the table in the delayed capacity-recovery result above and are also retained in the report.

Reproduce with the existing lifecycle command plus `--case unavailable` and a fresh private root. Retain `startup-report.json`, `startup-discovery.json` and private provider/transport/Gateway logs; credentials, host paths and raw identities are not committed. The existing registry and combined lifecycle modes retain their 26- and 54-dispatch contracts and were not rerun for this addition. Most changes to their orchestration are the guard around the independent case and shared snapshot/source-identity helpers; `git diff -w` separates them from indentation. Separate live MAF/stdio cases were not rerun.

The focused evidence suite passed 490 tests. Regressions reject failure projections without independent service absence, unexpected registration counts during discovery, and nonzero/unfinished final exits in the new mode; the existing discovery correlation, no-work and lifecycle evidence checks remain covered. Actual Docker cleanup/removal failures, other retirement triggers, idle expiry, prolonged/concurrent churn, repeated discovery failure/backoff and remaining real-host transport/MAF combinations remain open in [#1676](https://github.com/sokolaidev/maf-extensions/issues/1676). No actual-model retry, independent watchdog, host-crash or unattended-operation claim is made.

## Idle-session expiry: bounded follow-up (2026-10-08)

The independent `--case idle` qualifies timer-driven retirement through the service's existing sweeper, followed by Gateway reconnection for new work. It first completes valid calls in two logical sessions, starts a long compilation in A, and waits until both registrations exceed a two-second fixture threshold before arming that threshold. The observer records the unchanged 900-second default separately, observes the sweeper as the actual retirement caller, and restores the default after retirement. No session timestamps, production source, Gateway source or retirement implementation are changed. This is an accelerated expiry/isolation case, not a measurement of the production 15-minute idle interval.

B must finish draining its SDK task, transport streams and adapter registration while A retains its exact compiler, active request and MCP identity. Only after that observation does the checker explicitly abort A's turn and require correlated accepted MCP cancellation plus exact-container removal. New work in A must reuse its identity; new work in B must reject the expired identity with HTTP 404, initialize a fresh one, succeed and subsequently reuse it. The case expects six tool dispatches, no replay of the aborted turn, unchanged processes/ownership, preservation of the unrelated sentinel and final service exit zero. It writes `idle-report.json` and `idle-expiry.json` and retains `complete_matrix: false`. Candidate-specific live evidence is recorded below.


## Accelerated idle expiry and active-session isolation: live result (2026-10-09)

The independent `--case idle` passed on clean candidate `76e5d8b60cc50859affa4ded3b763f62bfa61c96` using unchanged OpenClaw 2026.9.7, published core 0.46.0 / Bicep 0.22.0 / Docker 0.24.4, MCP 1.28.1, MAF core 1.19.0 and Uvicorn 0.54.0. Docker server 29.8.2 used the same prepared image `sha256:5611ccff6015b5dd25d512c1f2dc6ab3cdfaecf9274a523c48cc07116fb38c89` and compiler configuration SHA-256 `d3f160d081dcf48e41f0f0cdf006595b380402ac9730f3ee920738ba616d87e1`. Production service/binding files and installed Gateway code were unchanged. The fixture temporarily changed only the running service object's idle threshold; the actual sweeper and retirement implementation executed normally.

`idle-report.json` SHA-256 is `5d6e99c4c5b5ec1b483dadca901dd577c8982bc6b232cd1da0c3301a648beeee`; `idle-expiry.json` SHA-256 is `e189db9f7b40c27340fc245fcea2ab2d9e1951a94311444c633df0ca7180128a`. The report records six tool dispatches and retains `complete_matrix: false`.

| Check | Observed result |
|---|---|
| Baseline | Two logical Gateway sessions completed valid calls with distinct MCP identities and exactly two SDK/adapter registrations |
| Active work | A's long compilation held the shared admission slot and had one outstanding typed request; the exact owned container contained a Bicep compiler |
| Expiry eligibility | The observer recorded a 900-second default and a two-second fixture threshold. At the sweeper's retirement call, B's last-touch age was about 22.66 seconds and A's about 9.83 seconds; both exceeded the fixture threshold |
| Timer origin | The observer compared the caller's code object with the installed adapter's `_expire` method. Exactly one timer retirement was recorded, with no client request, DELETE, binding dispatch or explicit retirement during the observation window |
| Expired B | Its SDK task finished successfully, transport terminated, and stream/request-ID/request counts reached zero. The adapter registration was absent; A was the sole remaining registration |
| Preserved A | A retained its active request, running SDK task, MCP identity and exact compiler container. Owner bytes, Gateway/service processes and the unrelated sentinel survived; the service remained unpoisoned |
| Explicit abort | Only after expiry and compiler-survival observation did the checker abort A's Gateway turn. Correlated accepted MCP cancellation and exact-container removal were required before continuing |
| New work | A completed a valid call using its original identity. B's stale transport received GET/DELETE HTTP 404, then one fresh initialization preceded a valid call on a new identity. A second B call reused that identity; the final registry held exactly two SDK tasks and adapter records |
| Replay and shutdown | No result for the aborted turn reached the provider, and exactly six tool dispatches remained through shutdown. The service drained and exited with status zero; independent inspection found zero owned containers and fixture processes |

The threshold was restored to 900 seconds when B's retirement completed. The observer does not edit `touched` timestamps or call retirement itself; it observes the real sweeper's call and the returned task. The ages above show that elapsed idle age alone did not retire A: its active work kept the registration alive. The two-second threshold makes this an accelerated isolation/retirement check, not a measurement of the default 15-minute policy, a latency SLA, or exhaustive coverage of expiry/admission races.

The observed 404s belong to stale transport GET and DELETE requests, not a workload whose outcome became unknown. Fresh work succeeds after the client establishes a new MCP identity. The checker explicitly aborts A after observing expiry and does not automatically retry that aborted workload. No actual-model retry behavior is claimed.

All eight executed Python source hashes match Git bytes at the candidate. The changed lifecycle checker SHA-256 is `d6e56204e78f70e2a0eb1e4dc312312e12948f7d252ac3c15be392bed73fc2c0`; the observer SHA-256 is `0cf1613ed77a3dea730b9e302091952d701fe869a6655d59452b2c44a1ad63f6`. The remaining six source hashes retain their preceding recorded identities. The focused evidence suite passed 551 tests; fixture type checks reported zero errors and one existing optional-process warning. Negative cases reject non-sweeper retirement, insufficient elapsed age, incomplete SDK draining, lost active state, unexpected client traffic and missing independent container/process/owner observations.

Reproduce with the existing lifecycle command plus `--case idle` and a fresh private root. Retain `idle-report.json`, `idle-expiry.json` and private provider/transport/Gateway logs; no credentials, private paths or raw identities are committed. The startup, registry and combined lifecycle modes and separate live MAF/stdio cases were not rerun. There was no failed live attempt for this candidate. Production-duration idle expiry, broader timing races, other retirement triggers, actual Docker cleanup/daemon failures, prolonged/concurrent churn, repeated discovery failure/backoff and remaining transport/MAF combinations stay open in [#1676](https://github.com/sokolaidev/maf-extensions/issues/1676). The report's broad remaining-idle-expiry entry includes this unmeasured production-duration boundary. No host-crash, watchdog or unattended-operation claim is made.

## Default 15-minute idle expiry: bounded follow-up (2026-10-09)

The independent `--case idle-default` keeps the service's 900-second idle threshold and all session timestamps unchanged. After two logical Gateway sessions complete valid calls, the observer watches the real sweeper while the checker submits seven new calls through A at two-minute intervals and leaves B without new work. Before admitting a result, evidence must show B's measured idle age reached at least 900 seconds and the observation elapsed for the remaining interval measured when the observer was armed. All seven waiting-period calls and binding executions must belong to A, with no client-directed deletion or extra initialization. Late cancellation notifications for either known session are counted separately and require a correlated accepted response and settlement; their target must not match any workload call observed during the wait. Such transport activity can refresh a session's idle clock without running a workload.

B must fully drain its SDK/transport/request state and adapter registration, leaving A's unchanged callable registration. A must then complete new work with its existing MCP identity. B must receive stale-transport refusal, initialize once, complete new work with a fresh identity and reuse that identity on another call. The case expects twelve tool dispatches, unchanged Gateway/service processes and owner bytes, preservation of the unrelated sentinel, final registry/SDK agreement and service exit zero. It writes `default-idle-report.json` and `default-idle-expiry.json`, retaining `complete_matrix: false`. This case measures the default elapsed interval with A periodically used; the accelerated case separately covers expiry during another session's active compiler. Broader expiry/admission races remain outside this case. Candidate-specific live evidence is recorded below.


The first default-duration attempt on candidate `50bb21f8` observed B's sweeper retirement at an idle age of about 900.75 seconds, with complete SDK/adapter drain. The checker nevertheless refused a success report: it had assumed that every MCP message during the wait was one of A's seven workload calls, while Gateway sent one late cancellation notification for each session that the service accepted with HTTP 202. Neither target matched a recorded workload request; B's control request refreshed its idle timestamp. No B workload ran. The corrected checker distinguishes accepted, correlated control traffic for known sessions from new work, cancellation of an observed workload call and client-directed retirement. Independent cleanup inspection found zero owned containers or fixture processes after the failed attempt. That partial observation does not establish reconnection or final success; the fresh complete run below supplies that evidence.


A retry on `cda1af17` was deliberately stopped early when a complete audit of the first trace identified the second session's control notification as well. That intermediate validator had unnecessarily restricted harmless control traffic to B. The final validator checks the target against every recorded workload call in the wait, while requiring the same known session, exchange, accepted response and ordered settlement. The interrupted retry is not qualification evidence and produced no success report.


## Default 15-minute idle expiry: live result (2026-10-09)

The independent `--case idle-default` passed on clean candidate `d34736448e8c99a5f73ace5b34cf1b686f67f455`. It retained OpenClaw 2026.9.7, published core 0.46.0 / Bicep 0.22.0 / Docker 0.24.4, MCP 1.28.1, MAF core 1.19.0 and Uvicorn 0.54.0. Docker server 29.8.2 used the prepared image and compiler configuration recorded in the accelerated result above; both identities were rechecked. Production service/binding files and installed Gateway code were unchanged. The observer did not write the idle threshold or session timestamps.

`default-idle-report.json` SHA-256 is `0b11942e6a84885d4cb55683faf566fa577a35272123a6f8f5a24c588e2cc699`; `default-idle-expiry.json` SHA-256 is `9bea372077233125ca87743e64f6b2faa0a0d55b051561c7fa99378295bea2de`. The report records twelve tool dispatches and retains `complete_matrix: false`.

| Check | Observed result |
|---|---|
| Baseline | A and B completed valid calls on distinct MCP identities with exactly two SDK tasks and adapter registrations |
| Waiting period | Seven new A calls at two-minute intervals succeeded on A's original identity. B received no new workload. Two late cancellation controls were correlated with accepted HTTP 202 responses and settlement; neither targeted an observed waiting-period workload call |
| Default timer | The unchanged threshold was 900 seconds. The real sweeper retired B at a measured idle age of 900.707369 seconds, 947.7280071 seconds after the observer was armed |
| Retired B | Its SDK task finished, transport terminated and streams/request-ID/request counts reached zero. Its adapter registration was absent, leaving only A with matching SDK/adapter state |
| Preserved A | A completed another valid call on its original identity. Gateway/service processes, owner bytes and the unrelated sentinel remained unchanged |
| Reconnected B | The stale identity received HTTP 404; exactly one fresh initialization preceded new valid work. A second B call reused the fresh identity, and the final registry held exactly two SDK tasks and adapter registrations |
| Replay and shutdown | Exactly twelve tool dispatches occurred without replay. Final service shutdown drained state, closed the listener and exited zero. Independent inspection found zero owned containers and fixture processes |

The observation period exceeds 900 seconds because transport activity can refresh a registration's idle clock even without a new workload. The checker validates the actual last-touch age at retirement as well as monotonic elapsed observation; it does not equate time since the last compiler call with transport inactivity. This is one measured default-duration execution, not an expiry latency SLA or exhaustive coverage of expiry/admission races. The accelerated result separately establishes preservation of an actively running compiler during retirement.

All eight executed Python source hashes match Git bytes at the successful candidate. The lifecycle checker SHA-256 is `3e996ccac1162d80b1734ff66297b8c3152f42547050c946a9d4ec200ccf8ef8`; the observer SHA-256 is `17faedf2b3ca190b9e0c7657d48440eee46ade562152438c9220970245de4021`. The remaining six retain their preceding recorded identities. The focused evidence suite passed 620 tests; the full local gate passed with 17,371 tests and 909 skips, lint/format checks and package/repository type checks. Three temporary mutation checks confirmed rejection when elapsed-observation, measured-idle-age or non-accelerated-policy guards are removed.

Reproduce with the existing lifecycle command plus `--case idle-default` and a fresh private root. Retain both default-idle JSON files and private provider/transport/Gateway logs; credentials, host paths and raw identities are not committed. The earlier accelerated, startup, registry and combined lifecycle modes and separate live MAF/stdio cases were not rerun. The failed and deliberately stopped attempts above remain part of the evidence history; neither produced a success report. Broader expiry/admission races, other retirement triggers, actual Docker cleanup/daemon failures, prolonged/concurrent churn, repeated discovery failure/backoff and remaining transport/MAF combinations stay open in [#1676](https://github.com/sokolaidev/maf-extensions/issues/1676). No actual-model retry, watchdog, host-crash or unattended-operation claim is made.


## Docker connection loss during cleanup: bounded follow-up (2026-10-09)

The independent `--case docker-disconnect` uses a private Docker CLI configuration and named context, initially pointing at the same local pipe/socket engine as the independent observer. Once two logical Gateway sessions have completed valid calls and A has an observed Bicep compiler, the checker pauses that exact owned container to prevent natural completion. It changes only the private context to a reserved, non-listening loopback endpoint, then aborts A's Gateway turn. The published backend and Docker CLI execute normally; an opt-in observer records real `docker rm -f` outcomes without substituting a result or cleanup implementation.

Acceptance requires correlated accepted MCP cancellation, a nonzero real removal command with connection-refusal evidence for the exact container name, independently retained paused work, poisoned admission and HTTP 503 readiness. Both existing sessions must refuse new work without executing a binding. Shutdown must drain protocol state, exit nonzero and leave the independently observed container intact. The checker then restores the private context and starts the service with retained ownership. The original cleanup path must remove the container before readiness; the same Gateway must complete new work in both sessions on distinct fresh MCP identities without replay of the aborted call. Seven tool dispatches are expected, with an unrelated owner preserved and final cleanup confirmed.

This injects loss of the service's Docker connection, not a Docker daemon crash or a daemon-side removal rejection. It changes a fixture-only context and never switches the user's global context, stops the shared engine or fabricates Docker responses. The daemon remains independently reachable. The case is restricted to local pipe/socket endpoints; TLS/remote-daemon behavior and general outage recovery are not qualified. A successful execution writes `docker-disconnect-report.json` and `docker-disconnect.json` with the candidate, environment and bounded evidence, retaining `complete_matrix: false`. Live execution was blocked at this preparation checkpoint; the subsequent successful execution is recorded below.


The attempted execution on clean candidate `1ee561f4` stopped at prepared-image inspection before starting any fixture service, Gateway, provider or container: the local Docker engine endpoint was absent. Starting Docker Desktop did not restore the engine; startup reported a VMM socket-forwarder failure while renaming a stale socket. A subsequent bounded engine probe timed out. This prerequisite failure is outside the injected scenario and establishes no new cleanup, admission or recovery behavior. No success report was produced, and the real connection-loss/recovery sequence was unrun at this checkpoint. The default-idle evidence above retains its original candidate and successful execution boundary.


The full local gate passed: 17,544 tests, 909 skips, lint/format, package/repository type checks and documentation paths. The repository type pass reported zero errors and 425 warnings. Its full pytest phase preceded four additional classifier negatives; the focused suite passed 691 tests after those additions. The later Linux portability follow-up `1b41b87a` added the `SO_EXCLUSIVEADDRUSE`-absence case and passed 692 focused tests. That follow-up also passed the complete repository type check targeting Linux (zero errors, 425 warnings), Windows fixture typing and replacement hosted CI. Final documentation checks passed 381 tests, Markdown examples passed, and 234 live tracker references matched GitHub. These are offline harness checks; they do not establish the unrun live Docker connection-loss sequence.


## Docker connection loss and retained-resource recovery: live result (2026-10-10)

The independent `--case docker-disconnect` passed on clean candidate `1a537b2d2dc606bbe083e903324a8f73432abbae` after Docker engine availability was restored. The fixture from merged [#1809](https://github.com/sokolaidev/maf-extensions/pull/1809) ran unchanged. This Windows execution retained OpenClaw 2026.9.7, published core/Bicep/Docker 0.46.0/0.22.0/0.24.4, MCP 1.28.1, MAF core 1.19.0 and Uvicorn 0.54.0. Docker client/server were 29.8.2, Node was v26.8.1 and uv was 0.12.5. The immutable prepared image was `sha256:5611ccff6015b5dd25d512c1f2dc6ab3cdfaecf9274a523c48cc07116fb38c89`; the compiler configuration SHA-256 was `d3f160d081dcf48e41f0f0cdf006595b380402ac9730f3ee920738ba616d87e1`.

| Check | Observed result |
|---|---|
| Baseline and fault target | A and B completed valid work on distinct MCP sessions; Docker independently observed A's subsequent compiler and the checker paused its exact owned container before disconnecting the service's private context |
| Cancellation and failed removal | Gateway abort delivered correlated accepted MCP cancellation; four real removal commands in the selected cleanup evidence returned nonzero with connection-refusal diagnostics for the exact target |
| Refused admission | The service settled poisoned with unconfirmed cleanup and returned HTTP 503 readiness; both existing sessions refused new work without binding execution |
| Retained resource | Independent Docker inspection found the same paused compiler after refusal and after poisoned shutdown; the service drained sessions/active work and exited 1 |
| Explicit recovery | Restoring the private Docker context and restarting with unchanged owner bytes removed the retained compiler through the original cleanup path before startup readiness |
| New work | The same Gateway completed new valid work in A and B with two distinct fresh MCP identities; the final registry had two adapter records and two SDK tasks, with no replay of aborted work |
| Final cleanup | Exactly seven tool dispatches, preservation of the unrelated owner during the sequence, final service exit zero and drained state; independent post-run checks found zero owned containers and zero fixture processes |

`docker-disconnect-report.json` SHA-256 is `b1e26fc968700b51420c8d79fe1e7457d8ffbbe90cda4cafb573a8fd06d6b06c`; `docker-disconnect.json` SHA-256 is `593e7c13b18277d8d070992a63026c2a7c337f7b979f4371aa296bec346c0927`. The report records `dirty: false` and retains `complete_matrix: false`. All eight executed source hashes match candidate Git bytes exactly:

| Source | Executed and Git-LF SHA-256 |
|---|---|
| `server.py` | `6fd855751df41e3f841bda44a26a53841b0aa12c760398153a3ed6a903c281d5` |
| `workload_http.py` | `b291f4539b3e1d4a4ef3aa570683585da84cfb5b0911eddb20fda7e0cb366b33` |
| `workload_service.py` | `984c722e9fb732c79d7449e74be1ea3c84e06ae79d5df4eeb5be2391b68376ac` |
| `openclaw_gateway_check.py` | `4786505bb3d6a7df0c6c99d1be25d9ad1a78c92db46c5be5669f30d098d8dda1` |
| `openclaw_gateway_http_check.py` | `c2c46e21b62739cfb9a65b491491fb858c7245d92236700d8ffd5e839175ac67` |
| `openclaw_gateway_lifecycle_check.py` | `b11d0558c7c6acf6e7e97b2c4a080c6afca474faf0eb71fdad74def8653ed56c` |
| `openclaw_gateway_provider.py` | `f9bf7f8446e0cf620fb371d51cdacfbe2661b3cd0ba31af90436568b453f5403` |
| `openclaw_http_observer.py` | `502a8ca2e37056cf259e39b5d6fa9e474336d605be6e599a5418b1aa7ba44b1e` |

Reproduce with the existing lifecycle command, `--case docker-disconnect` and a fresh private root. Retain both Docker-disconnect JSON files and the private provider, transport and process logs; credentials, raw owner/session identities and host paths are not committed. This successful run supersedes the engine-availability blocker for this case; the earlier prerequisite failure remains a separate unsuccessful attempt with no scenario evidence.

This qualifies one service-side Docker CLI connection refusal and explicit recovery on the recorded Windows candidate. It does not qualify a daemon crash, daemon-side removal rejection, remote/TLS Docker endpoints, an automatic watchdog, actual-model retries or unattended operation. Previous combined lifecycle, registry, idle-expiry and separate live MAF/stdio cases were not rerun. Broader Docker outages, expiry/admission races, other retirement triggers, prolonged/concurrent churn, repeated discovery failures and the remaining transport/MAF matrix stay open in [#1676](https://github.com/sokolaidev/maf-extensions/issues/1676).


## Daemon authorization denial and retained-resource recovery: live result (2026-10-11)

The independent [daemon-denial supervisor](../../../tests/fixtures/openclaw_docker_denial_check.py) passed the seven-dispatch Gateway sequence on clean candidate `5a149d372c0273540bf6135492c7b316550ccea7`. The selected fault uses Docker's real [authorization plugin API](https://docs.docker.com/engine/extend/plugins_authorization/): a fixture plugin returns `Allow: false` for DELETE of one exact compiler container, and the daemon rejects the actual Docker CLI removal. The observer forwards the original removal command and records its real exit and diagnostic; it does not replace a cleanup result. This establishes a policy rejection, not a daemon storage failure or crash.

The supervisor starts a dedicated `docker:29.8.2-dind` daemon, resolved to `sha256:1e08cdb63405ca788aea94ef35b792d1e299607c667d33d7bcbcae1fd2611ced`, with its own ephemeral volume and a randomly assigned loopback port protected by mutual TLS. It copies the plugin into that container and discovers it through Docker's [Unix socket plugin interface](https://docs.docker.com/engine/extend/plugin_api/). The [official entrypoint](https://github.com/docker-library/docker/blob/master/29/dind/dockerd-entrypoint.sh) creates the certificates. The daemon uses the [containerd image store](https://docs.docker.com/engine/storage/containerd/) so loading the prepared OCI image preserves its exact identity; the observed storage driver was `overlayfs`. The fixture sets two CPUs, 2 GiB memory and a 512-process limit, disables its bridge and iptables management, and uses no host bind mount or parent Docker socket mount. Docker-in-Docker runs privileged as required by the [official image](https://github.com/docker-library/docs/blob/master/docker/README.md); this disposable setup is not a containment guarantee. The shared engine configuration and global context are unchanged.

The execution retained Windows, OpenClaw 2026.9.7, published core/Bicep/Docker 0.46.0/0.22.0/0.24.4, MCP 1.28.1, MAF core 1.19.0 and Uvicorn 0.54.0. The dedicated Docker daemon was 29.8.2. The prepared image remained `sha256:5611ccff6015b5dd25d512c1f2dc6ab3cdfaecf9274a523c48cc07116fb38c89` and the compiler configuration remained SHA-256 `d3f160d081dcf48e41f0f0cdf006595b380402ac9730f3ee920738ba616d87e1`. Go 1.27.0 on Windows built the Linux/amd64 plugin with `CGO_ENABLED=0` and `-trimpath`. Plugin source SHA-256 was `086f2ddbf7d081a9e18e2d8e7d9abc5cd9dccd2b47d09aa5b67b2dc231f780c4`; binary SHA-256 was `db8135a51f3041874a7933e064defb62dd99902de682c4bd9aa2a2407ad41202`.

| Check | Observed result |
|---|---|
| Baseline and target | A and B completed valid work on distinct MCP sessions; independent Docker observation found A's next compiler, which the checker paused before arming denial for its exact name and full container ID |
| Real daemon rejection | Correlated accepted MCP cancellation triggered four failed removal commands in the initial cleanup evidence; each matched a plugin decision by the private service-client marker, target and armed nonce, and the CLI reported the plugin's authorization-denied diagnostic |
| Refusal and survival | HTTP 503 readiness, poisoned admission and unconfirmed cleanup; both existing sessions refused new work without executing a binding, and the same paused compiler survived service shutdown with exit 1 |
| Ordered recovery | All removal decisions through shutdown remained denied; disarming the policy and restarting with unchanged owner bytes produced real successful removal and an allowed plugin decision after those denials, before startup readiness |
| New work | The same Gateway completed new valid work in both sessions on two distinct fresh MCP identities; final registry held two adapter records and two SDK tasks, without replay of aborted work |
| Cleanup | Seven dispatches, unrelated owner preserved during the sequence, final service shutdown clean and all nested containers absent; the supervisor removed the exact dedicated daemon and its anonymous volume, then verified absence and unchanged parent engine identity |

The plugin synchronizes its append-only decision journal before returning authorization. A strictly increasing sequence orders decisions without comparing Windows and Linux clocks. Evidence acceptance requires one matching decision per observed service removal command; wrong client/nonce/target, missing or extra decisions, reordered/duplicate sequences and malformed flags refuse qualification. The final `docker-denial-host-report.json` is written only after Gateway qualification and dedicated-daemon cleanup succeed; the inner Gateway report alone cannot establish supervisor cleanup. Independent post-run inspection found no authorization-fixture containers or processes using this run root.

| Private evidence artifact | SHA-256 |
|---|---|
| `docker-denial-host-report.json` | `265742f1b0af3da4d39fbc9a3f7e5716c2eb91aa9bc322e7737e84fb6eb44ac5` |
| `docker-denial-report.json` | `501e4e81ee9e3b53338fec393352cc930238440ff7ee900cb23a12aab96d50e9` |
| `docker-denial.json` | `a71c064ab4d7a79d3c8186c8a9dd20bc2ae313794c5c3ed3553edb149ff10b06` |
| `docker-authz.jsonl` | `103547846c727a5cdbb2d3f57a866b801a01259e4cf61e5ff29e7ac6703b465e` |

The report records `dirty: false` and `complete_matrix: false`. Executed bytes match the recorded hashes. Four Python fixture files used Windows CRLF checkout bytes; all ten Python sources match candidate Git bytes after CRLF-to-LF normalization, while the Go source matches Git byte-for-byte. The two identities are recorded separately rather than claiming raw byte equality:

| Source | Executed SHA-256 | Git-LF SHA-256 |
|---|---|---|
| `server.py` | `6fd855751df41e3f841bda44a26a53841b0aa12c760398153a3ed6a903c281d5` | `6fd855751df41e3f841bda44a26a53841b0aa12c760398153a3ed6a903c281d5` |
| `workload_http.py` | `b291f4539b3e1d4a4ef3aa570683585da84cfb5b0911eddb20fda7e0cb366b33` | `b291f4539b3e1d4a4ef3aa570683585da84cfb5b0911eddb20fda7e0cb366b33` |
| `workload_service.py` | `984c722e9fb732c79d7449e74be1ea3c84e06ae79d5df4eeb5be2391b68376ac` | `984c722e9fb732c79d7449e74be1ea3c84e06ae79d5df4eeb5be2391b68376ac` |
| `openclaw_docker_denial.py` | `b0ee9bcc9932a1b421161b93288df45bc3eb1d5b4d2d6970b21da71abe6bf62e` | `32b951278591a0436ce595800787a5def7b38c24aba642ef49893f0fb6bad4ce` |
| `openclaw_docker_denial_check.py` | `dcca2904d245f9005b31c458c21b798bfe36a8084a9856451afa62bbb9475016` | `c9b037a18984505dcebee864047eefc7ac4fe73d1ccc44cd44c287655c42a331` |
| `openclaw_gateway_check.py` | `4786505bb3d6a7df0c6c99d1be25d9ad1a78c92db46c5be5669f30d098d8dda1` | `4786505bb3d6a7df0c6c99d1be25d9ad1a78c92db46c5be5669f30d098d8dda1` |
| `openclaw_gateway_http_check.py` | `c2c46e21b62739cfb9a65b491491fb858c7245d92236700d8ffd5e839175ac67` | `c2c46e21b62739cfb9a65b491491fb858c7245d92236700d8ffd5e839175ac67` |
| `openclaw_gateway_lifecycle_check.py` | `ca86012fc9fdc93ef7c3f29eac08d23c54660fb1cca3556341690f3182895dea` | `e8a1a88351e9af60a99c78e3e6298dd2b6e4f1e619ea81950721003eb569f0c9` |
| `openclaw_gateway_provider.py` | `f9bf7f8446e0cf620fb371d51cdacfbe2661b3cd0ba31af90436568b453f5403` | `f9bf7f8446e0cf620fb371d51cdacfbe2661b3cd0ba31af90436568b453f5403` |
| `openclaw_http_observer.py` | `174df39a76a990b4166768210d6102e85949b8633d10670c016d2d02716cd5d5` | `4c8ffcabf67cde31b21c7267299bc96704776041c34cf914219e4d7adcd08d40` |

Reproduce with a local parent Docker context, a prepared image already loaded in that engine, Go on PATH, the pinned OpenClaw installation and a fresh private root. Pass the same private Gateway configuration and prepared Bicep configuration used by the lifecycle checker:

```text
uv run python tests/fixtures/openclaw_docker_denial_check.py --root <fresh-private-root> --config <private-openclaw.json> --bicep-config <prepared.bicepconfig.json> --image <prepared-image-id> --daemon-image <docker-dind-image-id> --openclaw <pinned-openclaw-installation>
```

Retain the host report, Gateway report, detailed evidence, plugin journal and private process logs. Raw identities, host paths, Gateway credentials and TLS private keys are not committed. Preliminary setup probes using Windows bind mounts timed out before creating a daemon; a copy-based standalone authorization probe then verified actual denial, survival and recovery. Those probes did not establish Gateway acceptance. The final clean candidate's full Gateway sequence passed on its first attempt.

The focused evidence suite passed 750 tests, including Go policy tests. Two temporary guard mutations made the corresponding negative tests fail when client correlation or the real authorization-denial requirement was removed. This case adds fixture/evidence coverage only; production packages, service/binding behavior and installed OpenClaw code are unchanged. Earlier connection-loss, idle-expiry, registry and combined lifecycle modes and separate live MAF/stdio combinations were not rerun. General remote/TLS deployment, daemon storage/removal faults, daemon or host crashes, broader outages, expiry/admission races, other retirement triggers, prolonged/concurrent churn, repeated discovery failures and the remaining transport/MAF matrix stay open in [#1676](https://github.com/sokolaidev/maf-extensions/issues/1676). No watchdog, actual-model retry or unattended-operation claim is made.

The full local gate passed: 17,833 tests, 910 skips, lint/format, package/repository typing, documentation paths and implicit-concatenation checks. Repository typing reported zero errors and 443 warnings. Linux-targeted fixture typing reported zero errors and one existing warning. Markdown examples and all 236 live tracker references passed. Hosted CI is a separate gate and is not established by these local checks.


## Repeated discovery failure: bounded follow-up (2026-10-11)

The independent `--case discovery-backoff` extends the existing eight-slot registry sequence with three real MCP initialization HTTP 503 responses at full capacity. It retains the three delete/reconnect cycles and expects 26 tool dispatches overall. The installed Gateway, prototype service and binding are unchanged. After the first refusal the checker waits 35 seconds before submitting a fresh turn that triggers a second refused initialization. After that failure, a new turn between 30 and 60 seconds must receive the cached-catalog error without provider execution or another initialization. A later turn triggers a third refused initialization; another probe between 60 and 120 seconds must remain suppressed. Both wall-clock evidence and a monotonic observation must place each probe inside its selected window. Quiet intervals reject autonomous discovery, workload calls, binding execution and session retirement.

The checker then deletes one occupied logical session and verifies SDK/adapter draining, leaving seven original registrations. The immediate replacement turn must still fail before provider execution or MCP initialization. After another 65-second quiet interval, a newly submitted turn must trigger one successful initialization and tool listing while still returning the stale-catalog error. A separate new turn must complete on that fresh MCP identity, and all seven surviving sessions must complete work with unchanged identities. None of the seven refused turns may reach the provider or replay later. The same Gateway/service processes, owner bytes and unrelated sentinel must survive; final service exit, owned-resource cleanup and listeners must be clean. The checker writes `backoff-report.json` and `registry-churn.json`, retaining `complete_matrix: false`.

This case measures selected later-backoff windows and cross-runtime recovery after real capacity refusal. It does not measure the originating runtime's five-second first retry, exact deadline transitions, delays above 120 seconds, concurrent discovery, other transport errors, model retry decisions or unattended recovery. A successful live result must be recorded separately against its clean candidate; the harness and offline evidence checks alone do not establish that result.


## Repeated capacity-refusal backoff and recovery: live result (2026-10-11)

The independent `--case discovery-backoff` passed on clean candidate `8e538283a864d75412e853c2e061dd3dcde4507d`. It retained OpenClaw 2026.9.7, published core/Bicep/Docker 0.46.0/0.22.0/0.24.4, MCP 1.28.1, MAF core 1.19.0, Uvicorn 0.54.0, and the immutable prepared image/configuration baseline above. The installed Gateway, prototype service and binding were unchanged. The report records 26 tool dispatches, `dirty: false`, a clean final service shutdown and `complete_matrix: false`.

| Check | Observed result |
|---|---|
| Full registry | Eight distinct registrations and three delete/reconnect cycles completed; all seven unaffected sessions remained callable before the overflow sequence |
| Repeated discovery failures | Exactly three correlated MCP initialization requests received real HTTP 503 responses at the unchanged eight-slot limit; each failed before any workload dispatch |
| Second-failure probe | A new turn ran 35.84–36.31 seconds after the second refusal settled; it returned the catalog error without another initialization or provider execution. The monotonic observation was 36.05 seconds |
| Third-failure probe | A new turn ran 65.86–69.25 seconds after the third refusal settled; it remained suppressed without another initialization or provider execution. The monotonic observation was 69.00 seconds |
| Quiet observation | The four measured intervals lasted at least 35, 35, 30 and 65 seconds; no autonomous discovery, workload call, binding execution or retirement occurred |
| Free slot during cooldown | Deleting one occupied logical session drained its SDK/adapter state and left seven original registrations. A new turn in that deleted session still failed before provider execution or MCP initialization |
| Recovery after cooldown | After another 65-second quiet interval, a newly submitted turn triggered one successful initialization and tool listing while receiving the stale-catalog error. A separate new turn completed on the fresh MCP identity; all seven surviving sessions completed work with their original identities |
| Isolation and cleanup | All seven refused turns stayed absent from provider execution. Gateway/service processes and owner bytes were retained, the unrelated sentinel survived until fixture cleanup, and final service exit was zero. Independent inspection found zero owned containers and zero surviving recorded fixture processes |

These measured windows are consistent with the pinned source's 60- and 120-second later startup backoffs. They establish suppression beyond the preceding delay and eventual cross-runtime recovery, not the exact deadline boundary or a guarantee that a waiting service automatically triggers discovery. Successful work required new turns; none of the refused turns was retried as workload execution.

| Retained evidence | SHA-256 |
|---|---|
| `backoff-report.json` | `17c017ff33ddc6b4100fc1ee0cc2728e1cc5c7a943238d055d49b271fd3a0ba4` |
| `registry-churn.json` | `03a539517099bd7ca4f8bacadcb215d9747784e37b2c656e9c55c82fa373feac` |
| `backoff-windows.json` | `0113ca89b223d285ea336d6020c40e6ab0c12b335f9e8014f72ba582dc79b928` |

All ten source hashes recorded in the report match the candidate's Git bytes. The changed lifecycle checker SHA-256 is `7f2c63a87878c7de023d698c1e819f15e0ede8730a73767a1be6f55d45c2bf11`. The three installed Gateway discovery/allowlist source hashes match the earlier delayed-capacity-recovery table. Reproduce with the existing lifecycle command plus `--case discovery-backoff` and a fresh private root. Retain the three evidence files and private provider/transport/Gateway logs; credentials, host paths and raw identities are not committed.

An earlier clean attempt on `ed4be4f6` stopped at the second quiet-interval assertion after two capacity refusals. Its trace contained no forbidden transport activity in that interval, but the exact clock observations were not retained, so the failed clock delta cannot be reconstructed. It produced no success report; independent inspection found no remaining owned containers or recorded fixture processes. The successful candidate retains every interval observation before validation and adds a 250 ms observation margin while preserving both elapsed-clock assertions. This failed attempt remains distinct from the successful result.

Offline verification passed 859 focused tests and 381 documentation tests. Three temporary guard mutations were rejected when monotonic probe timing, quiet-interval duration or unique-attempt correlation was weakened. The full local gate passed 18,007 tests with 910 skips, lint/format, package/repository typing, documentation paths and implicit-concatenation checks; repository typing reported zero errors and 453 warnings. The timing-observation follow-up was separately rechecked with all 859 focused tests and fixture typing. Markdown examples and 239 live documentation tracker references passed. Hosted CI remains separate evidence on the delivering PR.

The longer lifecycle, idle-expiry, Docker-failure and separate MAF/stdio combinations were not rerun. Originating-runtime first retry, exact deadline races, delays beyond 120 seconds, concurrent discovery, other discovery errors, broader daemon faults, expiry/admission races and the remaining transport/MAF matrix stay open in [#1676](https://github.com/sokolaidev/maf-extensions/issues/1676). No actual-model retry, watchdog, host-crash or unattended-operation claim is made.


## Bicep HTTP ownership and independent MAF closure: live result (2026-10-11)

The standalone [ownership checker](../../../tests/fixtures/openclaw_bicep_ownership_check.py) passed all five cases on clean candidate `d458625fcac0487e950ebfc42032336cfad150e1`. This supplies the real Bicep/MAF composition observations requested by [#1850](https://github.com/sokolaidev/maf-extensions/issues/1850), complementing the existing Gateway evidence. No OpenClaw process or model was used in this execution. The checker serves the unchanged Bicep composition over real loopback HTTP and uses two raw MCP sessions or two real `MCPStreamableHTTPTool` clients as appropriate.

The host ran Windows, Python 3.13.12 and Docker Engine 29.8.2 with Linux guests. Python dependencies retained MAF core 1.19.0, MCP 1.28.1, maf-sandbox 0.46.0, Bicep 0.22.0, Docker backend 0.24.4, Starlette 1.7.0 and Uvicorn 0.54.0. The old local image `sha256:0bda3505a331713614b847025ce35199f3dda5a81ea2a661130525226dbc0265` was unavailable. This run deliberately used the released Bicep AVM 0.1.0 reference `ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e`. Its retained signed bundles verified before execution with `releaseIdentityVerified: true`; monitoring was reported clean at verification. The [image release evidence](../../../images/bicep-sandbox/AVM.md#release-010-evidence) records the source and compiler/cache identity. Docker's local image inspection and container `Image` field both returned the same `b3f14b...` identity on this host; the release's separate configuration digest remains `sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3`. This is qualification of the new image identity, not a rerun of the old local image. The prepared compiler configuration SHA-256 remained `d3f160d081dcf48e41f0f0cdf006595b380402ac9730f3ee920738ba616d87e1`.

| Case | Observed result |
|---|---|
| Equal request IDs and repeated cancellation | A's compiler was independently observed and paused. B submitted the same numeric request ID and received busy without another owned container. Cancellation addressed to B was accepted but left A active. A matching cancellation then reached real disposal; three further matching cancellations while one exact owned Docker removal was held preserved global admission. Releasing the fixture barrier delegated the real removal unchanged. Exact-container absence and a successful new B call followed. All five cancellation messages had correlated HTTP 202 responses. |
| Active response-only loss | The checker closed only the raw HTTP response connection while A's compiler was paused. No MCP cancellation was sent or observed. B remained busy without allocation. After unpausing, the binding returned an incomplete result with confirmed cleanup; the exact container disappeared and B completed new work. The 1,500-variable stress source generated oversized diagnostics, so no completed verdict is claimed for that source. The returned binding result and source digest distinguish normal incomplete settlement from cancellation or a service deadline. |
| Idle MAF close | Closing idle A issued DELETE and retired its SDK/adapter state while B's compiler remained supervised. B's original call returned, and the same B client completed a new valid call. |
| Active MAF close | Closing active A issued DELETE, cancelled only A's binding and held admission through controlled real disposal. Service cleanup and SDK retirement were observed by 22.52 seconds after the call was submitted. B's session survived and completed new work while A's client future was still pending. A's client later raised `ToolExecutionException` with underlying MCP timeout code 408 at 240.01 seconds, consistent with its configured 240-second request timeout. |
| Ordinary independent MAF close | Both clients discovered the unchanged Bicep tool and completed valid calls with one projected content item and matching source/config/image identities. After closing A, B completed another valid call through its existing session. |
| Final ownership and transport state | The run recorded 19 tool-call requests, five cancellation notifications, ten DELETE requests and ten retired sessions. Retirements required completed SDK tasks, terminated transports, zero SDK streams/request IDs/handlers and absent adapter records. The independently created unrelated-owner container survived every scenario boundary and was removed by the checker afterward. Final service state had zero sessions, no active call, no poisoning and an empty owned scope. |

The fixture pauses only a compiler independently identified by `docker top` and uses a one-shot barrier before one exact owned `docker rm -f`. It does not replace removal results, simulate container absence, alter service admission, or shorten service deadlines. Its barrier resolves ownership before arming and delegates absent companion targets and later idempotent removals unchanged. Transport observation reuses the existing observer; no production package, service, binding, MAF or MCP code changed.

Client closure and outstanding-call settlement are distinct in this pinned stack. The active MAF future remained pending after service retirement, while B could already execute. The recorded elapsed values are observation times, not cleanup deadlines or upper bounds for other runs. Hosts must retain ownership of their outstanding client tasks; this evidence does not claim that `close()` promptly completes every awaiting caller. The idle-close run's client was already settled when retirement/cleanup was inspected; its later elapsed observation includes the successful survivor call.

The PEP 723 runner recorded every installed distribution and rejected direct-URL/editable installations. Its complete manifest was:

```text
PyJWT==2.15.1
PyYAML==6.0.3
agent-framework-core==1.19.0
annotated-types==0.8.0
anyio==4.15.1
attrs==26.1.0
certifi==2026.7.22
cffi==2.1.1
click==8.5.0
cryptography==50.0.2
h11==0.16.0
httpcore==1.0.9
httpx==0.28.1
httpx-sse==0.4.3
idna==3.20
jsonschema==4.26.0
jsonschema-specifications==2025.9.1
maf-sandbox==0.46.0
maf-sandbox-bicep==0.22.0
maf-sandbox-docker==0.24.4
mcp==1.28.1
msgspec==0.21.1
opentelemetry-api==1.45.1
pycparser==3.11
pydantic==2.14.1
pydantic-settings==2.15.0
pydantic_core==2.50.1
python-dotenv==1.2.4
python-multipart==0.0.32
pywin32==312
referencing==0.37.0
rpds-py==2026.9.1
sse-starlette==3.5.0
starlette==1.7.0
typing-inspection==0.4.4
typing_extensions==4.16.0
uvicorn==0.54.0
```

The canonical manifest digest (sorted JSON keys, compact separators) was `743c1ad7ae42687ef852aae3210b9ebe345d01b77027849eef1e16f549a825b7`. A future resolver result must be recorded separately; this manifest is an observed environment, not a claim that every transitive dependency is constrained by the script.

### Ownership reproduction and evidence

Verify the prepared image's release identity using its consumer guide, then run from the repository root on a clean checkout with a fresh private evidence directory outside the repository:

```powershell
uv run --script tests/fixtures/openclaw_bicep_ownership_check.py `
  --prototype samples/experimental/openclaw_bicep/server.py `
  --config images/bicep-sandbox/prepared.bicepconfig.json `
  --root ../ownership-evidence `
  --image ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e
```

Retain `ownership-report.json`, `transport.jsonl` and private process output. The checker removes a stale success report before prerequisites, refuses a reused transport journal or dirty checkout, records exact candidate/source hashes and writes success only after every case and final cleanup pass. The report's SHA-256 was `7383252e5e1f0e199d5cbe406975c2baf06fefbdcc8b8d978cb8a674136da525`; the executed checker file hash was `dc83a4e866750739a9bccce8710fa106b32e0dc41ba95e6afb29b0b337364e66`. Credentials, private paths, raw owner/session/container identities and source-bearing process logs are not committed.

An earlier complete run on `e7dec5ff435739d4316d697a4df6c40cddedd243` passed the same five cases and final cleanup; its report SHA-256 was `23ff72c79fe9c4d4261aade1664883f04957259bef3bf1f7f11fe69c95a8ca5f`. The final run adds explicit separation of service/client settlement and calls through B before awaiting A's client timeout. Earlier unsuccessful candidates remain distinct: `fa1c54b5` and `ce5f926f` stopped at Docker process observation because the selected output omitted the required PID field; `23135107` exposed the fixture's attempt to inspect absent companion/retry removal targets; `14cc6043` completed the cancellation case but rejected the stress source's incomplete result. None wrote a success report. The process selector, one-shot removal barrier and incomplete-result acceptance now have focused regression coverage.

These observations discharge #1850's composition cases from the [closure audit](openclaw-qualification-closure-audit.md). They do not complete [#1851](https://github.com/sokolaidev/maf-extensions/issues/1851)'s finite published transport/100-session retirement subset. [#1676](https://github.com/sokolaidev/maf-extensions/issues/1676) remains open until that evidence is delivered and reconciled. Other host platforms, current-version compatibility, new Gateway executions, actual-model behavior, exhaustive crashes and unattended recovery remain outside this execution.

Offline verification passed 904 focused tests and 384 documentation tests. The full local gate passed 18,153 tests with 910 skips, lint/format, package/repository typing, documentation paths and implicit-concatenation checks; repository typing reported zero errors and 453 warnings. The final timing observation and four additional negative regressions were separately checked with the focused suite and fixture/test typing after the full gate collected its tests. Hosted CI remains separate evidence on the delivering PR.


## Published transport bounds and SDK retirement: live result (2026-10-11)

The [published transport checker](../../../tests/fixtures/openclaw_published_transport_check.py) passed all 43 selected cases on clean candidate `80215d91be2df64c139d11dd39544853984ebca2`, using Windows and Python 3.13.12. This supplies [#1851](https://github.com/sokolaidev/maf-extensions/issues/1851)'s finite transport/client evidence. It reuses the existing [HTTP acceptance tests](../../../tests/test_mcp_workload_service.py), unchanged service/adapter code, actual Uvicorn loopback sockets and real MAF clients with synthetic workload bindings. Five parametrized cases directly drive ASGI; the remaining 38 use HTTP sockets. No Docker container, Bicep compiler, OpenClaw Gateway or model ran in this execution.

The runner selects 24 test functions, expanding to 43 cases, and requires all 129 setup/call/teardown reports to pass. No case was skipped or expected-failed. Pytest reported 43 passes in 46.97 seconds; runner elapsed time was 47.78 seconds. One dependency warning reported an unresolved `lifespan` annotation in pydantic-settings; it did not prevent service startup or the passing client cases. These are observed execution times, not latency guarantees.

| Acceptance area | Recorded observation |
|---|---|
| Authentication and framing | POST/GET/DELETE authorization, Host/Origin refusal, malformed/uninitialized requests, duplicate live IDs, typed IDs, nonfinite JSON, Content-Length/chunked body limits, header limits and slow-body refusal passed. Rejected authorization and malformed input did not dispatch a synthetic binding or expose the submitted marker. |
| Capacity and reservations | Eight sessions admitted, ninth refused; initialization and retirement reservations, pending-body settlement, idle/active separation, shutdown startup races, one GET stream and 32-connection limits passed. Event barriers and injected startup/retirement failures are test controls, not additional production behavior. |
| Direct ASGI subset | `test_body_reader_budget_released_after_rejection` exercises the 16-reader budget directly. Four `test_pending_post_releases_reservation_on_body_failure` cases inject malformed input, timeout, overflow and cancellation through ASGI. They prove handler/accounting settlement, not five additional socket-level failure cases. The separate chunked/slow-body and pending-body reservation cases use real HTTP. |
| SDK retirement | Read-only references to 109 distinct session records were retained: eight saturation sessions, 100 sequential churn sessions and one expired idle session. Every SDK task and retirement task finished successfully; every transport terminated with zero SDK streams, request IDs and HTTP handlers, and no active GET handler. The checker records every observation and rejects missing cycles, unsettled state and non-integer zero substitutes. |
| Final transport state | Zero adapter records, zero body readers, no active call, no poisoned service, and FastMCP's default retaining session manager absent. No production registry was added. The 109 observed retirements belong to the churn test, not a claim about the total number of sessions created by all 43 cases. |
| MAF client contract | Two actual `MCPStreamableHTTPTool` clients used trusted static headers, discovered the two synthetic bindings and returned one projected result item with the expected values. B completed a new call through its existing session after A closed; both sessions retired. This complements #1850's real Bicep/MAF composition evidence. |

### Transport environment and reproduction

The selected published baseline is MAF core 1.19.0, MCP 1.28.1, maf-sandbox 0.46.0, Bicep 0.22.0, Docker backend 0.24.4, HTTPX 0.28.1, jsonschema 4.26.0, Starlette 1.7.0, Uvicorn 0.54.0 and pytest 9.0.3. The installed Bicep/Docker packages preserve the requested environment; their presence is not runtime qualification of those backends. Every installed distribution was recorded, direct-URL/editable installs were refused, and suite/framework import locations had to resolve under their installed distributions. The complete resolved manifest was:

```text
agent-framework-core==1.19.0
annotated-types==0.8.0
anyio==4.15.1
attrs==26.1.0
certifi==2026.7.22
cffi==2.1.1
click==8.5.0
colorama==0.4.6
cryptography==50.0.2
h11==0.16.0
httpcore==1.0.9
httpx==0.28.1
httpx-sse==0.4.3
idna==3.20
iniconfig==2.3.1
jsonschema==4.26.0
jsonschema-specifications==2025.9.1
maf-sandbox==0.46.0
maf-sandbox-bicep==0.22.0
maf-sandbox-docker==0.24.4
mcp==1.28.1
msgspec==0.21.1
opentelemetry-api==1.45.1
packaging==26.3
pluggy==1.6.0
pycparser==3.11
pydantic==2.14.1
pydantic-core==2.50.1
pydantic-settings==2.15.0
pygments==2.21.0
pyjwt==2.15.1
pytest==9.0.3
python-dotenv==1.2.4
python-multipart==0.0.32
pywin32==312
pyyaml==6.0.3
referencing==0.37.0
rpds-py==2026.9.1
sse-starlette==3.5.0
starlette==1.7.0
typing-extensions==4.16.0
typing-inspection==0.4.4
uvicorn==0.54.0
```

The canonical manifest SHA-256 (normalized names, sorted JSON keys and compact separators) is `170aa13121a875f4ac1e8043d19d52708b813e16139a568220fb0c52839c8d4e`. Transitive dependencies are observed versions; a later resolution must produce its own manifest and evidence. The runner disables external pytest plugins, conftest loading and environment addopts, and uses an empty temporary pytest configuration to keep workspace dependencies and test selection out of the published execution.

From a clean checkout, use a fresh private evidence directory outside the repository:

```powershell
uv run --script tests/fixtures/openclaw_published_transport_check.py `
  --root ../transport-evidence
```

The service retains its eight-session, 32-connection, 16-reader, 2 MiB body and 16 KiB header limits. The inherited tests deliberately accelerate selected timing: slow-body timeout to 0.02 seconds, incomplete-header deadline to 0.05 seconds, and the pending-body idle case to 0.02 seconds. The churn and active/idle separation tests age retained timestamps by the configured 900-second idle interval. Other cases use fixture events to hold initialization, retirement and pending bodies. These observations do not claim a fresh 900-second expiry run; that is separately recorded in the earlier Gateway evidence.

The runner removes a stale success report before prerequisite checks, refuses a reused attempt directory or dirty checkout, records source hashes and rechecks the source/checkout after execution. `attempt.json` retains the sanitized test-phase observations even when acceptance fails; `transport-report.json` is written only after every required case and retirement/final-state guard passes. Retain private process output separately. Raw credentials, session identities and host paths are absent from the report.

| Evidence identity | SHA-256 |
|---|---|
| `transport-report.json` | `3bb5e3608aba3b21e05a933438feca010888040fc71f6522f3721b0f0b8f09d5` |
| `tests/fixtures/openclaw_published_transport_check.py` | `e0b628d77011deabfd6f0a022b7aba44a2609e498c406b17564e2f4caba74fbf` |
| `tests/test_mcp_workload_service.py` | `6e2af3c9289bd4cce75b145563713787189ae089555de7800d07a8fa67665271` |
| `samples/experimental/openclaw_bicep/server.py` | `6fd855751df41e3f841bda44a26a53841b0aa12c760398153a3ed6a903c281d5` |
| `samples/experimental/openclaw_bicep/workload_http.py` | `b291f4539b3e1d4a4ef3aa570683585da84cfb5b0911eddb20fda7e0cb366b33` |
| `samples/experimental/openclaw_bicep/workload_service.py` | `984c722e9fb732c79d7449e74be1ea3c84e06ae79d5df4eeb5be2391b68376ac` |

The successful candidate was the first published-stack attempt for this checker; earlier workspace validation and type-check corrections are not published execution failures. Negative regressions reject omitted/duplicated tests, missing phases, skipped/expected-failed cases, teardown failures, missing retirement observations, retained SDK/service state, changed dependency versions, editable installations and import shadowing.

These observations fill the closure audit's published transport/resource/MAF attribution gap. [#1865](https://github.com/sokolaidev/maf-extensions/pull/1865) separately delivers #1850's Bicep/MAF ownership evidence. [#1676](https://github.com/sokolaidev/maf-extensions/issues/1676) remains open for delivery and consolidated reconciliation; this transport run alone does not close the host qualification. Historical `complete_matrix: false` reports remain unchanged. No new Gateway, compiler, other-host-platform, current-version, indefinite churn, actual-model or unattended-operation qualification is implied.

Offline verification passed 939 focused tests (eight separate live cases deselected), 387 documentation tests, and typing for the changed fixture/tests with zero errors or warnings. Markdown examples and 254 live documentation tracker references passed. The full local gate passed 18,498 tests with 910 skips, lint/format, package/repository typing, documentation paths and implicit-concatenation checks. Repository typing reported zero errors and 455 warnings. Hosted CI remains separate evidence on the delivering PR.


## Installed worker qualification (2026-10-13)

Issue #1898 packages the existing service as `maf-sandbox-mcp`, with fixed `maf-bicep-mcp` entry point and explicit Bicep/Docker dependencies. The reusable service still imports no concrete kind or backend. The historical sample remains a source specimen; current runtime development and installed tests use the package. This execution qualifies the wheel built from candidate `991a6c11`, not a published release. Subsequent harness/reporting and documentation changes do not change its four runtime module hashes.

The clean environment was created outside the checkout with Python 3.13.12 on Windows and Linux guests on Docker Engine 29.8.2. The candidate wheel was the only local artifact; every dependency resolved from the package index. No editable, `PYTHONPATH` or sibling-source fallback was admitted. Framework, suite, MCP, Uvicorn and worker imports resolved inside the environment's `site-packages`; the private report retains their locations. Each installed worker module matched its bytes inside the built wheel before and after execution. The console executable loaded and ran from that environment.

The deliberate baseline change is MAF core 1.20.0, sandbox 0.48.0, Bicep 0.22.2 and Docker backend 0.27.0, with MCP 1.28.1, Starlette 1.7.0 and Uvicorn 0.54.0. OpenClaw remained the locally installed npm 2026.9.7 release. The selected image remained released Bicep AVM 0.1.0, `ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e`; the configuration hash remained `d3f160d081dcf48e41f0f0cdf006595b380402ac9730f3ee920738ba616d87e1`. The launchers passed its resolved immutable local identity, and observed compiler results attributed that same identity.

### Results and evidence boundary

| Evidence | Observed result |
|---|---|
| Clean-wheel smoke | Installed entry point `--help`, inert fixed binding construction, typing marker and installed module locations passed without allocating a sandbox. |
| Installed transport/MAF suite | All 43 finite cases passed with setup/call/teardown evidence; 109 SDK retirements (eight saturation, 100 churn, one expiry) settled with zero retained sessions/readers/active work and no poisoned service. Synthetic bindings and the original bounded fault/timing controls remain explicit. |
| Real Bicep/MAF ownership | Equal request IDs and repeated cancellation, response loss, idle MAF close, active MAF close and ordinary close all passed. Exact-owned containers were removed, unrelated-owner survival held, and the final sentinel was removed. |
| Active client versus service retirement | Service settlement took 25.91 seconds; the active MAF caller stayed pending until its configured 240-second timeout and raised `ToolExecutionException` with code 408. A surviving client completed validation before that timeout. The host still owns its outstanding client tasks. |
| Instrumented packaged service through Gateway | Two distinct MCP sessions produced valid/invalid/incomplete outcomes with one projected item, denied unauthorized/helper tools, refused competing work without allocation, observed the matching MCP cancellation, removed the exact container, preserved another owner and completed a later call. Observer service exited 0 with no sessions, active work or cleanup uncertainty. |
| Actual installed console through Gateway | A second fresh profile launched the installed `maf-bicep-mcp` executable. Two Gateway sessions each completed valid, invalid and uncached-module/incomplete scenarios with one projected item and confirmed cleanup. An additional MAF call validated prepared virtual-network module 0.7.2. |
| Closed-network behavior | The same image reached a fresh control listener over HTTP/IPv4 TCP with bridge networking and returned the expected nonce. With `network=none`, curl returned connection failure (exit 7), no response body, and Docker inspection confirmed the selected network mode. Both probe containers and the listener were removed. This qualifies one destination/protocol, not all network paths. |

The direct console was stopped only after every call settled and independent Docker inspection showed no owned resources. Its idle Windows process tree was then terminated, its owner lock was reacquired and all launched test processes were confirmed stopped. That console stop is not evidence of graceful Windows signal handling; graceful transport/resource shutdown is the separately observed service pass. No host-crash or power-loss guarantee is added.

The Gateway provider was a deterministic local fixture, not an LLM. The observed Gateway report keeps `complete_matrix: false`; its broader restart/crash/runtime-disposal rows remain credited to their prior candidates, while the finite transport and Bicep ownership rows above were rerun for this wheel. Actual-model behavior, exhaustive interruptions, other host/interpreter versions, remote tenancy, independent watchdogs, unattended operation and package publication remain outside this evidence.

Three preliminary Gateway launcher attempts failed before qualification completed: one waited for the wrong readiness log phrase; one passed a repository digest reference to an assertion expecting the resolved image ID; the first console attempt made the same configured-versus-resolved identity mismatch. Their private attempt records remain failed, and their processes were stopped. The successful runs used fresh isolated state and the matching immutable image identity; no worker behavior was changed to pass those assertions.

### Artifact and report identities

| Artifact | SHA-256 |
|---|---|
| Built worker wheel | `570cb6ba88410822adf449ea610f35b2af80532f6dbf06687e1bb9554dff77a7` |
| Installed transport/ownership/network report | `3288a5fd1c96e6c50b00af41b1e79fe50390189cfde7fafcacaa682d456c8833` |
| Instrumented Gateway report | `14125de0e4bcd28c99df7e5bb868f9a1cd1ebc17cba8aeb88e27caee73eeecfc` |
| Console Gateway report | `f3789a8daca658eba19bcce123c00cc1ed605d1968b7e9722877c64e00d0456b` |
| Canonical resolved manifest | `bf042754f19e5af6646bd7f3d844690eff27e2cae438f03456bf73b3a181db52` |

Runtime modules inside the wheel:

| Module | SHA-256 |
|---|---|
| `maf_sandbox_mcp/__init__.py` | `c5f5876773dd0b24687a7c16b95770af37f5143c5b89bade19407cfe3aeb369e` |
| `maf_sandbox_mcp/server.py` | `f000c5c76c9859ce207d19be008059e875c4c4baf4b307db4a204c0955a9898d` |
| `maf_sandbox_mcp/workload_http.py` | `04d7e3ac3f48559fa7fd1a3ef95dab30e90ecadc69a8df781c15b0652e4d016b` |
| `maf_sandbox_mcp/workload_service.py` | `8972bc76c8ef9f990f4f0a4cbf3f6704b0e5752bb2b42aaa9f7dfcd0a35a45e0` |

Raw reports, launch profiles and logs stay private because they can contain host paths, credentials or compiler source. Hashes identify retained evidence; they do not make those private artifacts publicly downloadable. The complete resolved manifest follows. The unreleased worker's `0.0.0` is repository bootstrap metadata, not a published version.

```text
agent-framework-core==1.20.0
annotated-types==0.8.0
anyio==4.15.1
attrs==26.1.0
certifi==2026.7.22
cffi==2.1.1
click==8.5.0
colorama==0.4.6
cryptography==50.0.2
h11==0.16.0
httpcore==1.0.9
httpx==0.28.1
httpx-sse==0.4.3
idna==3.20
iniconfig==2.3.1
jsonschema==4.26.0
jsonschema-specifications==2025.9.1
maf-sandbox==0.48.0
maf-sandbox-bicep==0.22.2
maf-sandbox-docker==0.27.0
maf-sandbox-mcp==0.0.0
mcp==1.28.1
msgspec==0.22.0
opentelemetry-api==1.45.1
packaging==26.3
pluggy==1.6.0
pycparser==3.11
pydantic==2.14.1
pydantic-core==2.50.1
pydantic-settings==2.15.0
pygments==2.21.0
pyjwt==2.15.1
pytest==9.0.3
python-dotenv==1.2.4
python-multipart==0.0.32
pywin32==312
pyyaml==6.0.3
referencing==0.37.0
regex==2026.9.29
rpds-py==2026.9.1
sse-starlette==3.5.0
starlette==1.7.0
typing-extensions==4.16.0
typing-inspection==0.4.4
uvicorn==0.54.0
```

### Reproduction

Build using `uv build --package maf-sandbox-mcp`, then create a fresh Python environment outside the checkout and install the wheel plus `pytest==9.0.3` and `httpx==0.28.1`. Do not use workspace editables or `PYTHONPATH`. The [installed checker](../../../tests/fixtures/openclaw_installed_worker_check.py) fails on changed baselines, missing runtime modules, differing installed bytes, local dependency fallbacks and incomplete test/cleanup evidence. Use a clean committed checkout and a fresh private evidence directory for each attempt:

```bash
"$WORKER_PYTHON" "$REPO/tests/fixtures/openclaw_installed_worker_check.py" --wheel "$WORKER_WHEEL" --root "$NEW_EVIDENCE" --config "$BICEP_CONFIG" --image "$BICEP_IMAGE_ID"
```

For observed Gateway acceptance, retain the isolated pinned-Gateway setup described earlier, use the fresh environment's Python to launch `openclaw_http_observer.py` with `--installed` and the existing observer arguments, then run `openclaw_gateway_http_check.py --installed` with the existing checker arguments. The prototype argument is retained for compatibility with the historical runner; installed mode imports and hashes the wheel modules, not that source path. Stop the observer through its stop file and verify its zero exit and empty shutdown record.

For console acceptance, launch `maf-bicep-mcp --transport http` from the installed environment as described in the [operator guide](../../../packages/maf-sandbox-mcp/README.md). Start the pinned Gateway and deterministic provider with fresh isolated state and credentials. Resolve the image before launch and pass the identical identity to the checker:

```bash
"$WORKER_PYTHON" "$REPO/tests/fixtures/openclaw_installed_worker_check.py" --wheel "$WORKER_WHEEL" --root "$NEW_EVIDENCE" --config "$BICEP_CONFIG" --image "$BICEP_IMAGE_ID" --gateway-config "$GATEWAY_CONFIG" --provider-evidence "$PROVIDER_EVIDENCE" --owner "$OWNER_DIRECTORY" --openclaw "$OPENCLAW_PACKAGE"
```

The console checker covers outcomes and prepared resolution; the observer is still required for exact session/dispatch/cancellation attribution. After validation, stop only the test processes and independently verify empty owned-container scope and released owner lock. Do not use forced termination of an idle test process as a claim about graceful shutdown or interruption recovery.

### Final packaged candidate

Candidate `d2068a78` completes the repository package registrations, README conventions and experimental import warning. The warning is confined to stderr, preserves `-W error` imports and leaves MCP stdout empty. Its three execution modules retain the hashes above; `__init__.py` now hashes to `6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430`. The wheel was rebuilt and installed into a second empty environment outside the checkout; the complete dependency manifest and its hash are unchanged.

The final wheel repeated all 43 transport cases and 109 retirements, all five Bicep/MAF ownership scenarios, the reachable/denied network control, instrumented two-session Gateway acceptance and the actual installed-console Gateway/prepared-module pass. All passed. Final transport state had zero records/readers/active calls and no poison; ownership shutdown was empty, preserved the unrelated owner and removed the sentinel. Active MAF closure again settled the service before its client: 25.41 seconds versus 240.02 seconds, ending with code 408 while the surviving client completed valid work. The observed service exited 0; the separately idle-terminated Windows console released its owner lock. Both Gateway runs confirmed their test processes stopped. The evidence boundaries and unqualified scenarios above remain unchanged.

| Final artifact | SHA-256 |
|---|---|
| Built worker wheel | `ec256f48e82357bd20bdc89095169173daab43bca80544cbeabd871c39ebda8c` |
| Installed transport/ownership/network report | `234b6a28271fc0b1623ef4f1ab874fc26630f7f1a46e66807e2864da09525665` |
| Instrumented Gateway report | `da9c7bfd24f35456ba08c94d020751b3ec3b8e36ddaf7ac2d0ca42f23661c531` |
| Console Gateway report | `3981c1823d3bc846211bcf6b28f02a057efed71e64746fa2127f82ddc84d394f` |

### Prepared-core compatibility reconciliation

The merged #1900 adoption moves the workspace core to MAF 1.21.0. The worker's direct framework requirement therefore permits `>=1.20.0,<1.22`; the core dependency still selects the narrower installable pairing. Its ordinary index installation remains core 0.48.0 and MAF 1.20.0, while CI's prepared-core override can exercise core 0.49.0 and MAF 1.21.0. This does not move either end of the worker's core range or claim published core 0.49 support.

The adjusted wheel is `97585f8326972d1aa275cf7827e2c6b5ff1edcaf023d66c862b5a5d9dbe69c0c`. A third clean external index installation reproduced the complete manifest and all four runtime hashes of the final runtime candidate above, and its installed entry-point smoke passed. The artifact/manifest reconciliation report hashes to `dd7b73dc6dd04556f7d970152312bee34e3c50acf68676454a48fe91b6476653`. The Docker/Gateway observations remain attributed to the unchanged runtime and recorded earlier wheel; they were not independently repeated after this metadata-only adjustment.

Separately, all 15 sandbox wheels installed together with the prepared local core, and the worker's clean-wheel smoke passed with MAF 1.21.0. On that workspace baseline, 1,078 focused service/prototype/qualification/package tests passed, with four opt-in tests skipped. These establish offline and installation compatibility for the prepared pairing; the live Gateway/Bicep qualification remains the MAF 1.20.0 baseline above.

### Review candidate requalification (2026-10-13)

Candidate `c05c84155cff12c360c0fd2d944edb1d02db94bf` changes two runtime paths: stdio shutdown raises on unconfirmed final cleanup, and authenticated non-GET requests to `/ready` return 405. The historical source specimen remains frozen. The earlier artifact hashes still describe their recorded candidates; they do not describe this revised runtime.

Before the fixes, the new shutdown/readiness regressions produced 17 failures and 22 passing controls. The affected workspace suites then passed with 229 tests and 14 skips. A fresh external installation of the revised wheel passed all 39 new regression cases against the recorded MAF 1.20 dependency baseline. Those are synthetic cleanup/readiness checks, separate from the real Docker observations below.

The revised installed wheel repeated all 43 transport cases and 109 SDK retirements, all five real Bicep/MAF ownership scenarios, the reachable/denied network control, instrumented two-session Gateway acceptance and the actual installed-console Gateway/prepared-module pass. All passed on the same Python, Docker, OpenClaw, image/configuration and complete dependency baseline recorded above. Transport and ownership shutdown ended empty and unpoisoned; the unrelated owner survived and the sentinel was removed. Active MAF closure again settled the service before the client: 24.56 seconds versus 240.01 seconds, with client code 408 and a successful survivor call. The instrumented service exited 0. The console was terminated while idle on Windows, exited 1 and released its owner lock; that is still not graceful-console-shutdown evidence. Both Gateway runs confirmed all their test processes stopped. Historical `complete_matrix: false` limits remain in force.

| Revised artifact | SHA-256 |
|---|---|
| Built worker wheel | `b024019f7e0987556c792bca27bb0002dac5aa6e7e6a6f4a19385a7df7f7baa5` |
| `maf_sandbox_mcp/__init__.py` | `6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430` |
| `maf_sandbox_mcp/server.py` | `818dd044894a90881cc46f467c6efd16767f532a382f4d4a1706d2cfd94c3ae2` |
| `maf_sandbox_mcp/workload_http.py` | `f020d90da0e670cfc4bdbbdd7f131a3b84cde83cb8d876021b4ae4d84180d599` |
| `maf_sandbox_mcp/workload_service.py` | `8972bc76c8ef9f990f4f0a4cbf3f6704b0e5752bb2b42aaa9f7dfcd0a35a45e0` |
| Installed transport/ownership/network report | `828cd2119b717e12268ade24782056997e53930fe7b6a6eed363960683361add` |
| Instrumented Gateway report | `055f92f3ee6ad4d20ad65184f2fdc09a7d8a545b7423555f989d4fef8385f187` |
| Console Gateway report | `66c033748d11fc79f6be87ab1fc5b18b8e3888584e8b60407b333e452827f454` |


## Published candidate conformance campaign (2026-10-16)

**Historical v1 evidence, superseded by the reviewed v2 contract below.** PR #1983 review identified missing transitive/native byte checks, incomplete source/control correlation, auxiliary-log bounds and interrupted-stage cleanup gaps. The original report and its evaluator result are retained unchanged; the current evaluator refuses that profile.

The repository-local runner for #1972 completed `installed-bicep-windows-v1` on one fresh external installation, with campaign `fce960ecf9f64cb794a4af2a69c03ca4` and candidate SHA-256 `1d2c51882a090bccab8f12ca04a000c65c0ea9dc2386a594d10fa10d836268f8`. Independent evaluation returned `qualified_for_profile` for all eight required groups. This is new evidence for the published worker; none of the historical source or wheel reports above was relabelled or reused.

The retained [expected candidate](../../../scripts/experiments/openclaw_conformance_evidence/2026-10-16-windows/candidate.json), [selected plan](../../../scripts/experiments/openclaw_conformance_evidence/2026-10-16-windows/plan.json), [complete summary](../../../scripts/experiments/openclaw_conformance_evidence/2026-10-16-windows/evidence/summary.json) and [evaluation](../../../scripts/experiments/openclaw_conformance_evidence/2026-10-16-windows/evaluation.json) bind the artifact records in the adjacent evidence directory. The summary SHA-256 is `c0f75f4f8673635280babce5ce1c9a0e697cf8935ab4e252363429e778348c35`. The candidate includes every resolved Python distribution, both dependency-lock hashes, installed worker module hashes, npm archive/tree identity and host configuration. Private setup/campaign directories retain the original locks and diagnostics; the public records contain no operator paths, credentials or provider state.

| Candidate dimension | Observed value |
|---|---|
| Runner | Commit `75b9819dc35c01aa49e1e31de44e67685827912c`; runner/adapter content SHA-256 `0da7026e013706117d1c4b5eb870aab20da76a9236f504d72ccdbb42c06b2149` |
| OpenClaw | Installed npm release 2026.9.7; 13,280 runtime files checked against the integrity-pinned archive, before and after the campaign; only the pinned installer's lifecycle-marker removal is allowed |
| Published worker | `maf-sandbox-mcp` 0.1.0; wheel SHA-256 `1228f030135da4e3c5797ec76e19c34275fb7bba20fbc55d3d42d6cc43955529`; installed module origins and bytes verified |
| Dependency selection | MAF 1.21.0, core 0.50.0, Bicep 0.23.0, Docker backend 0.28.2, MCP 1.28.1; complete versions and hashed index resolution in the candidate |
| Host/engine | Windows 11 AMD64, Python 3.13.15, Node 26.8.1, Docker 29.8.2, Linux x86_64 engine with kernel 7.0.14-linuxkit |
| Compiler image | `sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e` |
| Compiler configuration | SHA-256 `d3f160d081dcf48e41f0f0cdf006595b380402ac9730f3ee920738ba616d87e1` |

| Evidence group | Accepted observation |
|---|---|
| Installed identity | Exact complete dependency manifest, worker wheel/modules and npm runtime bytes; isolated imports from the external installed environment, repeated after runtime execution |
| Discovery | Worker-module imports caused no observed guarded side effects; a separate late-exit control refused activity after the report was emitted |
| Policy/input refusal | Missing/oversized configuration, mutable image and malformed authenticated input refused before workload allocation; positive compiler control establishes that work was reachable |
| Transport | All 43 exact expanded cases passed with setup/call/teardown records; 109 SDK retirements settled; socket and direct-ASGI attribution retained |
| Bicep/MAF ownership | All five real compiler scenarios passed: equal IDs/repeated cancellation, response-only loss, idle MAF close, active MAF close and ordinary close; surviving sessions completed valid work |
| Gateway | Two real sessions each projected one valid, invalid and explicitly incomplete result; installed console entry point and prepared AVM module execution passed with the deterministic local provider |
| Network | The selected image reached the nonce-bearing host TCP control on bridge networking and could not reach it with networking disabled; control resources were removed |
| Cleanup | Owned process supervision settled, owner scopes were independently empty, an unrelated sentinel survived and was then removed; no emergency cleanup was needed |

Active MAF closure settled the service in 20.53 seconds, while the pending caller settled at its 240.02-second deadline with code 408. Its surviving peer completed valid work. Response-only loss returned one attributed, explicitly incomplete binding result with confirmed cleanup, without replay or implicit cancellation. These are measured limitations and outcomes, not guarantees of prompt client cancellation or successful compilation after a lost response.

The [development-attempt metadata](../../../scripts/experiments/openclaw_conformance_evidence/2026-10-16-windows/development-attempts.json) retains two separate failed campaign summaries: an evaluator that incorrectly required response-loss compilation to complete, and a superseded runner rejected when its fingerprint changed. Their full private evidence directories remain separate. The accepted campaign used a fresh installation and fresh output directory after the corrections; it does not combine successful stages from those attempts.

The historical bundle remains inspectable, but re-evaluation requires its recorded runner revision. It does not satisfy the current contract.

The [operator guide](../openclaw.md#installed-bicep-conformance-runner) describes fresh preparation and execution. Expected inputs must be selected independently and trusted: hashes establish byte correlation, not the truth of a forged observation. The evaluator fixes required groups and case identities and refuses missing, duplicated, transplanted, malformed, narrowed or failed evidence; offline adversarial tests also cover boolean count substitutions, late import effects, changed installed bytes and all-denied network controls. PR CI exercises these offline checks, not the opt-in Docker/Gateway campaign.

This profile is finite, supervised Windows/Docker deterministic evidence. Process supervision confirms stopped processes and released ownership; it does not establish graceful console shutdown, unattended recovery, a model's reasoning, Linux-host support, native MXC/file boundaries, credential delegation, package publication or production acceptance. Worker owner-loss qualification remains #1973; native qualification remains conditional in #1974, credential enforcement remains blocked in #1952, additional tools remain deferred in #1639, and full-backend design remains #1642.


## Reviewed v2 conformance campaign (2026-10-16)

**Historical v2 evidence, superseded by the v3 contract below.** The next review identified missing retained network image identity, unbound Gateway session/turn records, duplicate exchange counting, nonfinite float parsing, premature summary success and preparation/cleanup output-limit gaps. These records remain unchanged; the current evaluator refuses the v2 profile.

The reviewed `installed-bicep-windows-v2` contract requires archive-backed dependency and native assets plus a complete preflight/postflight inventory. Each ownership survivor identifies the fixed simple source; each of six Gateway outcomes retains its image, configuration and source digest; prepared-module qualification requires the fixed AVM source digest shared with the live probe. Ownership checks correlate session/request IDs, accepted cancellation responses, binding cancellation, busy admission, DELETE retirement and survivor ordering. Idle close must preserve the original peer call without an exception.

The file inventory covers the prepared Python environment's `Lib/site-packages` and `Scripts` trees and OpenClaw's complete `node_modules` tree. The host Python installation, Node executable, Docker engine and operating system remain host prerequisites recorded by version; this is not an attestation of those host binaries. The only archive transformations accepted are the pinned OpenClaw lifecycle-marker removal, wheel script relocation with identical bytes, and npm's first-line CRLF normalization for archive-declared executables.

The parent bounds outer, worker, Gateway and observer logs during execution and after process-job cleanup. Before creating resources it persists the exact names and campaign label of the outer sentinel, ownership sentinel and two network controls. Cleanup attempts every recorded owner and control resource independently, retains observation/removal failures, and marks emergency reclamation as a failed campaign. It never sweeps a global container-name prefix.

The fresh v2 candidate is `293320ccbd77ac0cc1522dfd3e8fe839c0cea352236833d39e1a908a605c1eaf`, prepared from runner commit `95ec72deae02e240cc19a176d6b226ee58186224` with runner fingerprint `4fcfefc1012f2e472efb92015925d287228370134180956850e57a8aef29123a`. It contains 43,862 inventoried files: 43,597 verified against 388 locked archives, plus 265 explicitly listed installer outputs. The selected published dependency versions remain worker 0.1.0, core 0.50.0, Bicep 0.23.0, Docker backend 0.28.2, MAF 1.21.0 and MCP 1.28.1.

Independent evaluation returned `qualified_for_profile` for campaign `608ffe97c305475a9e323deb44c9ab2b` across all eight required groups. The [candidate](../../../scripts/experiments/openclaw_conformance_evidence/2026-10-16-windows-v2/candidate.json), [plan](../../../scripts/experiments/openclaw_conformance_evidence/2026-10-16-windows-v2/plan.json), [evaluation](../../../scripts/experiments/openclaw_conformance_evidence/2026-10-16-windows-v2/evaluation.json) and complete bounded observations are retained together. All 43 transport cases and 109 SDK retirements, five real ownership scenarios, six Gateway outcomes, prepared-module execution and paired network controls passed. Fresh postflight verification matched the original runtime inventory; independent cleanup found empty owner scopes, stopped processes, preserved then removed the sentinel, and required no emergency reclamation.

Active MAF close settled the service in 19.84 seconds and the caller in 240.02 seconds, with error code 408; its surviving peer completed valid work. The response-loss result was explicitly incomplete with confirmed cleanup and no replay or implicit cancellation. These observations preserve the client-timeout limitation.

The [separate live interruption control](../../../scripts/experiments/openclaw_conformance_evidence/2026-10-16-windows-v2/interruption-control.json) killed a supervised child after resource creation and injected a sentinel-observation failure. All four recorded controls were reclaimed while an unrelated container survived; the observation error and emergency-cleanup flag remained, so this control cannot qualify as a successful campaign. The [development-attempt metadata](../../../scripts/experiments/openclaw_conformance_evidence/2026-10-16-windows-v2/development-attempts.json) retains the refused installer-layout checks, a superseded campaign rejected by its runner fingerprint, and a campaign refused after its isolated supervisor added startup bytecode. Full private diagnostics remain separate, and no earlier stage is reused in the accepted campaign.

Historical v2 evaluation requires its recorded runner revision. The following offline command applies only at that revision; the current evaluator refuses v2:

```powershell
$record = 'scripts/experiments/openclaw_conformance_evidence/2026-10-16-windows-v2'
uv run --no-project --python 3.13 python -m scripts.openclaw_conformance evaluate --bundle "$record/evidence" --plan "$record/plan.json" --manifest "$record/candidate.json"
```

That historical campaign qualified its supervised Windows/Docker candidate under v2 with a deterministic provider. Unattended parent/owner loss remains #1973, native qualification remains conditional in #1974, credential enforcement remains blocked in #1952, additional tools remain deferred in #1639, and broader backend design remains #1642.


## Reviewed v3 conformance campaign (2026-10-17)

**Historical v3 evidence, superseded by v4 below.** Review found unbounded discovery/policy subprocess capture, permissive parsing inside the provider tool-result string, and missing request/response correlation for active and surviving bindings. These records remain unchanged and require their recorded runner revision; the current evaluator refuses the v3 profile.

The `installed-bicep-windows-v3` contract retains the inspected candidate image for both network controls. Each of six Gateway outcomes carries a distinct turn and its session, linked to the outgoing request and both original provider observations; the evaluator reconstructs the result from the provider record. Cancellation requests and admission observations must identify distinct exchanges. The shared JSON reader refuses overflow numbers as well as literal nonfinite values, including in otherwise unused fields.

Preparation counts stdout and stderr while the owned process tree runs. Overflow or deadline stops that tree; a normal parent exit also reclaims remaining descendants. Cleanup uses independently bounded command diagnostics, so an exhausted setup log cannot hide a successful Docker observation or prevent removal. The original diagnostics failure remains recorded. A saved summary stays unqualified until complete evaluation succeeds, including the aggregate byte budget for the final success summary.

The [separate live diagnostics control](../../../scripts/experiments/openclaw_conformance_evidence/2026-10-17-windows-v3/diagnostics-cleanup-control.json) began with an 8,388,609-byte setup log against the 8,388,608-byte limit. Cleanup reclaimed all four recorded Docker resources, preserved an unrelated container and left the oversized log unchanged. The retained `setup_log_limit` error and emergency-cleanup flag keep that control unqualified. Offline regressions also exercise noisy stdout/stderr, deadlines and descendant reclamation while preserving an unrelated process.

Fresh candidate `0c58788bb3e455a5f668e1a96e8fafe5f914d81e790b83b0808e8607db1ba769` was prepared from frozen runner `e96c6878d80c0c3ffe3c10feeeb0dc2588340efd` with fingerprint `6a30c1954db6578447ca512e99e09a8a92a904e8ca9ac7a72f039a2a85a03a81`. The inventory contains 43,862 files, including 43,597 archive-verified files from 388 locked archives and 265 explicitly listed installer outputs. Published versions remain OpenClaw 2026.9.7, worker 0.1.0, core 0.50.0, Bicep 0.23.0, Docker backend 0.28.2, MAF 1.21.0 and MCP 1.28.1.

Independent evaluation returned `qualified_for_profile` for campaign `dd75630a7a8f4a6b8b04ea06b2953a4b` across all eight groups. The [candidate](../../../scripts/experiments/openclaw_conformance_evidence/2026-10-17-windows-v3/candidate.json), [plan](../../../scripts/experiments/openclaw_conformance_evidence/2026-10-17-windows-v3/plan.json), [evaluation](../../../scripts/experiments/openclaw_conformance_evidence/2026-10-17-windows-v3/evaluation.json) and complete bounded observations are retained together. All 43 transport cases and 109 SDK retirements, five real ownership scenarios, six correlated Gateway turns across two sessions, prepared-module execution and both image-bound network controls passed. Postflight inventory matched the original candidate; final cleanup found empty owner scopes, stopped processes, preserved then removed the sentinel, and required no emergency reclamation. No earlier campaign stage was reused.

Active MAF close settled the service in 20.50 seconds and the caller in 240.02 seconds, with error code 408; the peer completed valid work. This remains deterministic Windows/Docker evidence for one installed candidate. Real-model behavior, Linux, unattended owner loss (#1973), conditional native qualification (#1974), credential enforcement (#1952) and production acceptance remain outside this result. Additional tools remain deferred in #1639 and broader backend design remains #1642.

Re-evaluate the historical v3 report at its recorded runner revision without Docker or installed OpenClaw:

```powershell
$record = 'scripts/experiments/openclaw_conformance_evidence/2026-10-17-windows-v3'
uv run --no-project --python 3.13 python -m scripts.openclaw_conformance evaluate --bundle "$record/evidence" --plan "$record/plan.json" --manifest "$record/candidate.json"
```


## Reviewed v4 conformance campaign (2026-10-17)

The `installed-bicep-windows-v4` contract supervises discovery and policy probes with streaming stdout/stderr limits while preserving their expected exit statuses. Docker inventory observations inside those stages use the same bounded command supervisor. Embedded Gateway tool-result JSON uses the same duplicate-key and finite-number checks as outer evidence before projection discards fields.

Every credited active binding must follow its matching transport request. A surviving result must follow the latest matching binding start and precede the unique successful response on that request's exchange. Request IDs may be reused after completed exchanges; the evaluator rejects stale, missing, ambiguous and mismatched exchanges. The process-tree regression publishes its child PID atomically before the parent can signal completion.

Fresh candidate `2e02925fe204842f5809e9eaf9ac094ca0c8747d5a8e84cdfcecdbc1075a6c33` was prepared from frozen runner `749c60048cee19a48f9d2ca41a65d0c7d08c9b9c` with fingerprint `b4775bdffba41481e53245a46d30e4b485d47f14926bc073b8360d710d3e491d`. The inventory contains 43,868 files: 43,603 archive-verified files from 388 locked archives and 265 explicitly listed installer outputs. Published versions remain OpenClaw 2026.9.7, worker 0.1.0, core 0.50.0, Bicep 0.23.0, Docker backend 0.28.2, MAF 1.21.0 and MCP 1.28.1.

Independent evaluation returned `qualified_for_profile` for campaign `6bdc5a6ece204ffc9cdbf36df99870ac` across all eight groups. The [candidate](../../../scripts/experiments/openclaw_conformance_evidence/2026-10-17-windows-v4/candidate.json), [plan](../../../scripts/experiments/openclaw_conformance_evidence/2026-10-17-windows-v4/plan.json), [evaluation](../../../scripts/experiments/openclaw_conformance_evidence/2026-10-17-windows-v4/evaluation.json) and complete bounded observations are retained together. All 43 transport cases and 109 SDK retirements, five real ownership scenarios, six correlated Gateway turns across two sessions, prepared-module execution and both image-bound network controls passed. Postflight inventory matched the candidate; final cleanup found empty owner scopes, stopped processes, preserved then removed the sentinel, and required no emergency reclamation. No earlier campaign stage was reused.

Active MAF close settled the service in 20.89 seconds and the caller in 240.18 seconds, with recorded error `ToolExecutionException` and code `408`; the peer completed valid work. This remains deterministic Windows/Docker evidence for one installed candidate. Real-model behavior, Linux, unattended owner loss (#1973), conditional native qualification (#1974), credential enforcement (#1952) and production acceptance remain outside this result. Additional tools remain deferred in #1639 and broader backend design remains #1642.

The [separate v4 live diagnostics control](../../../scripts/experiments/openclaw_conformance_evidence/2026-10-17-windows-v4/diagnostics-cleanup-control.json) began with an 8,388,609-byte setup log against an 8,388,608-byte limit. Cleanup reclaimed all four recorded resources, preserved the unrelated container and retained the diagnostics error and emergency-cleanup flag. The control verified final removal of its resources and unrelated container; it remains explicitly unqualified.

The ownership evaluator also requires one binding start and one correlated terminal event per executed transport exchange, forbids binding execution on refused admissions, and checks case-specific ordering of active work, DELETE, cancellation, admission probes and completed retirement, and correlated successful A and B exchanges before ordinary close. The exact per-session binding counts also reject extra executed exchanges. B's survivor exchange starts after A retires in each MAF close scenario. Synthetic controls and mutations of the retained v4 observations reject missing pre-close work, reversed lifecycle events, duplicate starts at equal or distinct timestamps, duplicate or conflicting terminal results, orphaned events and work on refused exchanges; completed exchanges still permit request-ID reuse. Final provider evidence is read with a bounded strict JSON decoder after Gateway and provider shutdown, including provider request-thread settlement. Final ownership transport evidence is read strictly after service shutdown and re-read after the ownership checker returns. Binding intervals must not overlap across any scenarios sharing the observer boot; case-map order and valid request-ID reuse do not affect this check. Duplicate keys, nonfinite values, non-object records and unfinished trailing lines refuse qualification; only live polling tolerates an unfinished line. Prepared-module and Gateway response JSON use the same strict decoder before normalization. Gateway fixtures share a 1 MiB response-body limit enforced before decoding, including content-length, chunked and connection-close framing. Campaign timestamps are ordered as parsed UTC datetimes, independent of their accepted ISO separator. Ordinary-close evidence requires A's completed response before B's pre-close request, matching the live checker's sequential calls. Each transport setup, call and teardown record must report literal `false` for `xfail`; null, numeric and empty collection/string substitutes cannot establish a passing phase. The unchanged v4 report passes these stronger offline predicates. This is re-evaluation of the recorded candidate, not a new live campaign or qualification of the branch's upgraded MCP dependency. Successful raw JSON-RPC envelopes must declare version 2.0, carry an integer or string ID matching the request by type and value, contain an object result, and omit the error member. Ownership initialization, calls, busy probes and policy controls share this check; withheld results correlate against the captured request ID. Policy positive controls also require HTTP 200, and both policy and withheld success projections reject tool error flags.

Re-evaluate the retained v4 report without Docker or installed OpenClaw:

```powershell
$record = 'scripts/experiments/openclaw_conformance_evidence/2026-10-17-windows-v4'
uv run --no-project --python 3.13 python -m scripts.openclaw_conformance evaluate --bundle "$record/evidence" --plan "$record/plan.json" --manifest "$record/candidate.json"
```

The shared Gateway checker rejects error-marked envelopes, MCP results and details before normalizing a successful workload outcome, and requires exactly one text content item. Synthetic and retained-observation mutations cover each error signal independently. The command supervisor reclaims its owned descendants as soon as the parent exits, then drains its bounded pipes; a standard-library process control verifies successful exit with inherited pipes, captured output and survival of an unrelated process. These checks strengthen offline validation and process supervision without changing the recorded v4 campaign.

Offline qualification enforces the 16 MiB event budget across all artifacts, including before finalization changes the summary to qualified; exact-budget controls still pass. Every retirement must retain the expected sibling count and active-call identity, including B remaining active while idle A closes. The complete pinned `structuredContent:` text projection must strictly parse and equal the details object, so duplicate keys, nonfinite values and contradictory model-facing results cannot be hidden by normalization. Synthetic and retained-v4 controls cover these predicates; the recorded campaign remains unchanged and still passes offline evaluation.

DELETE exchanges share the campaign-wide bounded identity namespace with transport requests. Each retirement requires its own successful DELETE response before the snapshot; orphan retirement events are refused. Busy responses must precede their recorded admission observations, which in turn precede the active binding terminal. Synthetic and retained-v4 mutations cover absent, empty, oversized and reused identities, missing or contradictory DELETE responses, and late busy responses. These are additional offline predicates, not a new live campaign.

Active ownership cases require a valid SHA-256 container alias before comparing observations. Repeated cancellation must preserve the recorded probe sequence: initial busy response, peer cancellation acknowledgement, another busy probe, active cancellation, then a busy probe after each of three repeated active cancellations, all before the binding terminal. Synthetic and retained-v4 controls reject malformed resource identities and reordered exchanges or acknowledgements; the original v4 campaign still passes these offline checks.

Gateway turn evidence preserves provider order: the tool-selecting request record precedes its result record, while independent turns may interleave. Qualification checks the pinned tool ID, name, MCP source, server and workload-tool identity before normalization. Synthetic and retained-v4 controls reject reversed observations and missing or substituted routing fields in every turn; the unchanged recorded campaign still passes offline evaluation.

Every supplied ownership `settled` snapshot must report literal `false` for `poisoned`; true, missing and mistyped state cannot support a healthy-service claim. Supplied snapshots must also carry typed active/session state and a correlated exchange; their active flag must agree with established binding activity bounds. Intervals after cancellation while cleanup may still be active remain uncertain rather than being inferred from callback timing. Raw ownership results and MAF text are strictly decoded before normalization, and a raw successful result must carry one JSON text mirror exactly matching its structured content with an absent-or-literal-false error flag. The same strict decoding applies to busy responses, policy-response evidence and withheld results. Raw ownership, policy positive controls and withheld responses share an exact typed JSON text-mirror check; successful typed binding observations and completed-cleanup fault controls verify the same mirror before retaining normalized fields. The Gateway cleanup-failure projection must also carry matching text, the expected route identity and a literal tool-error flag when present. These controls reject duplicate keys and nonfinite values before discarded fields can hide them. Ownership correlation also requires one well-formed 32-character lowercase hexadecimal observer boot ID across all recorded events. Missing, malformed or substituted runtime identities cannot connect a survivor result, request, admission, retirement or observer snapshot to another service instance. Synthetic and retained-v4 controls cover every observed event class and all five survivor scenarios; the unchanged v4 evidence still passes offline evaluation.


## Bounded actor-loss qualification (2026-10-20)

The #1973 campaign selects `owner-loss-windows-v1` on the installed published worker 0.1.0, core 0.50.0, Bicep 0.23.0, Docker backend 0.28.2, MAF 1.21.0 and MCP 1.28.1. The candidate records OpenClaw 2026.9.7, Python 3.13.15, Node 26.8.1, Windows build 10.0.26220 and Docker 29.8.2 with a Linux engine. Qualification sources are frozen at `46457d9f`; the [retained candidate and evidence](../../../scripts/experiments/openclaw_owner_loss_evidence/2026-10-19-windows-v1/README.md) bind their complete hashes, image identities, configuration and dependency inventories. The canonical candidate digest is `01c302cfa02f341cb149da075a86d28285cfd8e0a04e372103c5c3bad4a1eeb0`.

A fresh eight-group installed-Bicep baseline, campaign `07275a0ad4df43aa8fa673cb12e35269`, qualified this candidate before faults. Fault campaign `48d6fda50c654d76acc81494eb733401` passed all fifteen required case checks. Preflight and postflight inventory matched the candidate, and independent evaluation of the retained repository copy returned `qualified_for_profile` for all fifteen cases. The same offline evaluation runs in the regression suite.

| Cases | Observed dispatch and caller behavior | Recovery and isolation |
|---|---|---|
| Unbroken control | Valid Gateway result through the external HTTP caller | Confirmed cleanup and unrelated sentinel survival |
| Gateway loss at all four barriers | One target dispatch in each case; caller connection reset; no replay | Surviving service settled, retained sibling session completed valid work, owned resources empty |
| Caller loss at all four barriers | Caller terminated; one target dispatch in each case; no replay | Gateway survived, service settled, pre-existing Gateway sibling session completed valid work |
| Worker loss before admission | Zero target dispatches; Gateway returned HTTP 200 to the caller | No orphan observed; same-owner replacement recovered with a new runtime/session |
| Worker loss during compilation or cleanup | One target dispatch; one orphan observed after worker exit in each case | Replacement removed the orphan before readiness; old authority could not affect new work |
| Worker loss after completion with response held | One target dispatch; no orphan remained | Delivery loss did not imply non-execution; new worker/session completed fresh control work |
| Worker recovery with Docker unavailable or removal denied | One target dispatch and one retained orphan in each case; replacement exited nonzero without readiness | Restoring the scoped control allowed same-owner cleanup and replacement readiness; dedicated denial daemon was removed |

Every worker replacement rejected the old token with HTTP 401 and the old session with HTTP 404. Stale cancellation and DELETE also received 404 while a fresh compiler call remained active. The active probe uses a deliberately large source: its incomplete verdict is retained, with confirmed cleanup and no cancellation, rather than presented as a valid compilation. Separate simple control and sibling calls returned valid results. Token rotation was an explicit operator action; the experiment adds no automatic rotation or restart mechanism. HTTP 200 from Gateway after worker loss is a caller transport observation, not proof of successful workload completion.

Case durations ranged from 84.45 to 185.93 seconds, including setup and cleanup; these are observations, not recovery guarantees. All actor targets were identified process handles inside the test supervisor's job, and the other actors remained alive at the fault boundary. Each case confirmed stopped process trees, empty owned resource scopes, unrelated sentinel survival and final sentinel removal. Independent fallback cleanup removed no worker leftovers. The live denial used mutual TLS and correlated the denied container, client and nonce against the real daemon authorization decisions; the parent daemon remained unchanged.

The retained development inventory preserves collector failures and successful probes separately. An earlier baseline that overlapped qualification-source changes is explicitly excluded without rewriting its original reported outcome. A fresh baseline and the final fault campaign supply the accepted evidence; no earlier stage is transplanted. The offline regression evaluates the retained baseline and complete fault bundle, while rejection controls cover shortened inventories, changed artifacts, lost correlation, replay, expired barriers, stale generations and uncertain cleanup.

This is finite Windows/Docker evidence with a deterministic provider. Host power loss, arbitrary descendants, independent watchdogs, other platforms, native MXC (#1974), real-model behavior, credential delegation and orphan expiry (#1952), and production acceptance remain unqualified. Additional tools remain deferred in #1639; #1642 owns the broader backend design. Historical reports are unchanged.


Offline settlement acceptance additionally joins the summary to one unambiguous target `tools/call` exchange, its POST terminal after the fault and an inactive, healthy registry snapshot from the same worker runtime. Both the request and terminal must preserve the target identity and ordering. Synthetic controls and mutations of all eight surviving-worker case records reject unrelated GET terminals, substituted runtimes/sessions, unhealthy terminals and reversed request order. The retained campaign still passes; this is stronger evaluation of its original observations, not a new live campaign or qualification of changed runner bytes.


Target admissions are counted across the complete transport trace, so a replay cannot occupy a presumed sibling slot. Surviving sibling work must use the original worker runtime and a separate pre-fault session: the direct session initialized between the control and target for Gateway loss, or the control Gateway session and distinct correlated turns for caller loss. Raw requests, binding results, initialization responses and provider projections support those identities; a result must precede its observation. Retained-case mutations reject substituted or coherently replaced identities and missing supporting records. These offline checks preserve the recorded campaign and its original candidate boundary.

The owner-loss supervisor checks outer logs, auxiliary logs and transport records again after process-tree shutdown and independent resource cleanup. Output emitted before the first poll, during shutdown or by cleanup cannot bypass the budget; a refusal is retained while independent resource cleanup still runs. Regression controls cover immediate exit, shutdown and cleanup writes at and above each limit. This runner change is locally tested and does not change the retained campaign's original source identity or qualify a new live candidate.

Final observer, transport, provider and client traces are parsed strictly after owned writers stop. An unfinished last record, empty line, duplicate JSON key, nonfinite number or non-object record refuses collection instead of disappearing from the accepted evidence. Only the control case may omit its unused client trace. Live polling still tolerates an in-progress final line; that tolerance does not apply to the retained snapshot.

Independent cleanup uses the case's isolated Docker environment for inventory, inspection, removal and the final empty-inventory check. Parent home-directory configuration, TLS variables and custom headers cannot silently select another engine for this observer; explicit host, context and config selections are retained consistently with the case launcher. The dedicated denial daemon continues to use its recorded local endpoint and verified ownership identity.

An operator interrupt stops the campaign after the current cleanup attempt and retained failure record; no later case starts. Interruptions during process cleanup or independent resource cleanup are retained as unconfirmed cleanup, never success. A prior case failure cannot mask a later interrupt and allow the campaign to continue.


## Linux Gateway-to-Docker sample (2026-10-26)

The maintainer selected Docker adoption while #2104 waits upstream. [#2185](https://github.com/sokolaidev/maf-extensions/issues/2185) exercised the existing [two-turn sample](../../../samples/experimental/openclaw_bicep_e2e/README.md) through a real Linux OpenClaw Gateway, an installed MCP worker wheel and the Docker backend. The provider was deterministic; it supplied tool requests, while the actual compiler results came back through Gateway. No MXC component or new workload tool was involved.

The accepted attempt ran from `2026-10-25T23:36:41.6010017Z` to `2026-10-25T23:40:08.2284338Z` and its controller exited zero. Its Linux controller used Docker Desktop on Windows, with Linux kernel `7.0.14-linuxkit`, x86-64 and glibc 2.36. The controller had two CPUs, 6 GiB memory, a 512-process limit and Docker's init process for orphan reaping. It had access to the Docker socket as a trusted operator; this controller is not a sandbox for untrusted code. The Bicep workloads retained the existing closed-network worker policy. No host checkout or credentials were mounted into the controller: selected sample files and the wheel were copied in, and runtime output stayed in a dedicated Docker volume outside the checkout.

| Candidate | Observed identity |
|---|---|
| Repository source | `a9bf6d61f4425d2ab0d06d598744dc457e930e92`, with the sample dependency-pin correction; unchanged sample helpers and fixtures from that revision |
| Executed `agent.py` SHA-256 | `46b7631f3cefb16b735fb30b0f89c13a2b03846e2501a2c5cb532f5a68152613` |
| Built worker wheel | `maf-sandbox-mcp` 0.2.0; SHA-256 `05ffe6f84a82dc17d636f80486a4a1147b2f8ae3e2f44a02c0618e7790b9312d`; installed module hashes matched the wheel |
| Published Python dependencies | Core 0.51.1, Bicep 0.24.0, Docker backend 0.29.0, MAF core 1.22.0, MCP 1.30.0, Uvicorn 0.54.0 and Starlette 1.7.0; complete resolved inventory retained in the private report |
| Gateway and runtimes | OpenClaw 2026.9.7, Node 26.8.1, Python 3.13.15, uv 0.12.5 |
| Docker client and daemon | 29.9.2; daemon `linux/amd64`, Docker Desktop |
| Controller image | `sha256:f67493da09d9d71abf7fd706d16f7ab3a073aefdeff3f954dd1fed0a76062f53` |
| Bicep image | `ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e` |
| Compiler configuration SHA-256 | `d3f160d081dcf48e41f0f0cdf006595b380402ac9730f3ee920738ba616d87e1` |

| Acceptance observation | Result |
|---|---|
| Original turn | One actual tool call, `completed: true`, `verdict: invalid`, `cleanup: confirmed`; source SHA-256 `91285d8d03f8c76ee86fddeab9f039132ebc75ddcc0f5dbd3a0f5e4bd7b4b0cf` |
| Repair turn | One actual tool call, `completed: true`, `verdict: valid`, `cleanup: confirmed`; source SHA-256 `25a645af6181b25dc4727c19663a910c8c45d8ca84bf4db34548c16c11c301c7` |
| Identity | Both projected results matched the submitted source, compiler configuration and selected image |
| Final service cleanup | `processes_stopped: true`; absent owned POSIX process groups; `cleanup_errors: []` |
| Owner cleanup | `owned_empty: true`, `owner_lock_released: true`; a separate host-side Docker inventory after controller exit also found zero containers in the exact worker scope |
| Final sample result | `passed: true`, `mode: smoke`, `actual_model: false`; no emergency workload purge |

The private final report SHA-256 is `d5d0c4628fe287814d9f3865b22375e27d97c959bad02ce114e82d05a65e341c`; the observed tool-evidence stream SHA-256 is `2b1fe8946784095a2045967c30fd9443f3de70b92ca888aa8461cde7f9987f12`. Raw credentials, session output and JSON remain outside the repository. These hashes identify retained evidence, not independently reproducible proofs by themselves. After retaining the diagnostics, the stopped controllers and dedicated output volume were removed after checking their ownership labels; final inventories found neither remaining.

### Setup failures retained separately

The unchanged sample pinned core 0.48.0, Bicep 0.22.2, Docker 0.27.0 and MAF 1.20.0, which cannot satisfy the current worker 0.2.0 wheel. A dry resolver run exited 1 before installation; its retained diagnostic SHA-256 is `a80447994ab857143ff6da5c17356620dcf615f8c07d7e4e3496a6e0554e45db`. The correction selects the published compatible versions in the candidate table. The subsequent clean Linux installation and wheel-to-installed-module comparison supplied compatibility evidence without tying sample pins to a future package release's unshipped metadata.

The first controller creation stalled while using a Windows temporary-directory bind mount and was interrupted before a controller was available. Copying inputs avoided that delay; its cause was not established. The next controller exited 1 before setup because the copied sample directory was too shallow for its repository-relative output guard (`HERE.parents[2]`). That controller log has SHA-256 `8d3e1e4a5f79cf9e7147696ad53c853bce4c1998858c7b0fae57ad8480045a5e`. Preserving the sample's directory hierarchy fixed the test setup. Neither attempt started Gateway or a Bicep workload, and neither is counted as qualified execution.

### Reproduction boundary

Use the sample's documented POSIX command with its pinned dependencies and prepared image. To reproduce the recorded controller environment, build this Dockerfile in a private directory; the observed Python resolution was 3.13.15:

```dockerfile
FROM ghcr.io/astral-sh/uv@sha256:e85be844203885286c60ffad8a858d48afb6c5a5c237ca0e67f12e74b8f174b1 AS uv
FROM docker@sha256:5e6baf67325a79f64ed3bed6863954d5e05d0f3d4e57cbdb14809346814bbfdb AS docker
FROM node@sha256:367679cf9792759492a486e4aa4b421764d71a9546a6dae8aab81a99eb797b3e
COPY --from=uv /uv /usr/local/bin/uv
COPY --from=docker /usr/local/bin/docker /usr/local/bin/docker
ENV UV_PYTHON_INSTALL_DIR=/opt/python
RUN uv python install 3.13
WORKDIR /work
```

Create a named controller with `--init --cpus 2 --memory 6g --pids-limit 512`, an exclusive output volume at `/work` and the operator's Docker socket. Copy the worker wheel to `/input/maf_sandbox_mcp-0.2.0-py3-none-any.whl` and the sample directory to `/input/checkout/samples/experimental/openclaw_bicep_e2e` before starting it. Run `uv run --no-project --python 3.13 /input/checkout/samples/experimental/openclaw_bicep_e2e/agent.py --wheel /input/maf_sandbox_mcp-0.2.0-py3-none-any.whl --image <the-pinned-image-above> --output /work/<fresh-attempt>`. The Bicep image must already exist on the selected daemon. Read the sample's final report and independently inspect the recorded owner scope before removing only the controller and volume created for this attempt; retain private diagnostics first. The copied layout, fresh output directory and init process are part of this tested profile.

This establishes the complete deterministic sample path on the recorded Linux-on-Docker-Desktop candidate. It does not qualify a native Linux host, other POSIX systems, a real model, newer OpenClaw versions, arbitrary escaping descendants, host power loss, unattended recovery, delegated egress, additional tools or production operation. The Windows owner-loss campaign remains separate evidence and is not transplanted to this Linux profile.


## GitHub-hosted Linux sample (2026-10-27)

Following #2191, the maintainer requested the same sample on a GitHub-hosted runner. [#2214](https://github.com/sokolaidev/maf-extensions/issues/2214) tracks direct execution on `ubuntu-24.04`, using the existing Docker backend and deterministic provider. This is separate from the earlier Linux controller on Docker Desktop and from the Windows owner-loss campaign.

The opt-in `openclaw_bicep=true` dispatch of `docker-live.yml` builds the worker wheel from the selected source and runs the sample outside a job container. Normal Docker suites remain the default. Private state stays under runner temporary storage; only selected result fields, runtime and artifact identities, hashes and an independent exact-owner Docker inventory are uploaded as Markdown. Raw reports and sessions are not retained as public artifacts.

The first [dispatch, 40428384156](https://github.com/sokolaidev/maf-extensions/actions/runs/40428384156), at `ca01fab21de811d33df5ece3ba3e13d88407a521`, was cancelled while pending with no jobs created. A newer `main` run entered the shared Docker concurrency group immediately afterward. This supplied no workload evidence. The opt-in sample now uses its own concurrency group with cancellation of active runs disabled, preserving the normal Docker group's behavior.

The replacement [run 40429831275, attempt 1](https://github.com/sokolaidev/maf-extensions/actions/runs/40429831275), passed at source `11f45bb15621442bd79d3e086170deca98883c17`. The [Ubuntu job](https://github.com/sokolaidev/maf-extensions/actions/runs/40429831275/job/121944537870) ran from `2026-10-27T00:59:24Z` to `2026-10-27T01:00:39Z`, including setup and collection. The normal Docker jobs and failure reporter were skipped as intended. A successful workflow result is accompanied by the measured sample observations below.

| Candidate | Observed identity |
|---|---|
| Host | GitHub-hosted `ubuntu-24.04`, runner image `20261023.334.3`, Linux `6.17.0-1022-azure`, x86-64, glibc 2.39; no job container |
| Gateway and runtimes | OpenClaw 2026.9.7, Node 26.8.1, worker Python 3.13.15, uv 0.12.5 |
| Docker | Docker Engine Community 28.0.4, API 1.48; containerd v2.4.1 and runc 1.5.2 |
| Executed sample SHA-256 | `46b7631f3cefb16b735fb30b0f89c13a2b03846e2501a2c5cb532f5a68152613` |
| Built worker wheel | `maf-sandbox-mcp` 0.2.0, SHA-256 `05ffe6f84a82dc17d636f80486a4a1147b2f8ae3e2f44a02c0618e7790b9312d`; installed module hashes matched the wheel |
| Pulled compiler reference | `ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e` |
| Observed local compiler image ID | `sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3`; both tool results matched this local identity |
| Compiler configuration SHA-256 | `d3f160d081dcf48e41f0f0cdf006595b380402ac9730f3ee920738ba616d87e1` |

The first turn made one actual compiler call and returned `completed: true`, `verdict: invalid`, `cleanup: confirmed`, with source SHA-256 `91285d8d03f8c76ee86fddeab9f039132ebc75ddcc0f5dbd3a0f5e4bd7b4b0cf`. The second made one actual call and returned `completed: true`, `verdict: valid`, `cleanup: confirmed`, with repaired-source SHA-256 `25a645af6181b25dc4727c19663a910c8c45d8ca84bf4db34548c16c11c301c7`.

Final sample flags were `passed: true`, `owned_empty: true`, `owner_lock_released: true` and `processes_stopped: true`, with zero cleanup errors. The existing POSIX supervisor required owned process-group absence, and the worker lock was independently reacquired. The hosted collector's separate Docker inventory also found zero containers in the exact owner scope. No emergency workload purge was needed. `mode: smoke` and `actual_model: false` remain explicit.

The bounded Markdown artifact SHA-256 is `1adfb8c8f255f67c61fd5890221d96243eea93cda3e6278f9640c46fbecf94b2`. It records raw-report SHA-256 `85f0747d48022130bff31a1dec1e7856e29e028d6747e2a86d7503e1a5861b62` and tool-evidence SHA-256 `06601a78d305c50c4ab4facf9cbf19d65561fc2c606eda72a84fe3afd6ea280c` without publishing those private files. The Actions artifact has 30-day retention; the candidate and dependency inventory below remain in this document. Hashes identify observed bytes, not independent proof after private state is discarded.

### Installed dependency inventory

| Distribution | Version |
|---|---|
| `agent-framework-core` | `1.22.0` |
| `annotated-types` | `0.8.0` |
| `anyio` | `4.15.1` |
| `attrs` | `26.1.0` |
| `certifi` | `2026.10.23` |
| `cffi` | `2.1.1` |
| `click` | `8.5.0` |
| `cryptography` | `50.0.2` |
| `h11` | `0.16.0` |
| `httpcore` | `1.0.9` |
| `httpx` | `0.28.1` |
| `httpx-sse` | `0.4.3` |
| `idna` | `3.20` |
| `jsonschema` | `4.26.0` |
| `jsonschema-specifications` | `2025.9.1` |
| `maf-sandbox` | `0.51.1` |
| `maf-sandbox-bicep` | `0.24.0` |
| `maf-sandbox-docker` | `0.29.0` |
| `maf-sandbox-mcp` | `0.2.0` |
| `mcp` | `1.30.0` |
| `msgspec` | `0.22.0` |
| `opentelemetry-api` | `1.45.1` |
| `pycparser` | `3.12` |
| `pydantic` | `2.14.1` |
| `pydantic-settings` | `2.16.1` |
| `pydantic_core` | `2.50.1` |
| `PyJWT` | `2.15.1` |
| `python-dotenv` | `1.2.4` |
| `python-multipart` | `0.0.32` |
| `PyYAML` | `6.0.3` |
| `referencing` | `0.37.0` |
| `regex` | `2026.9.29` |
| `rpds-py` | `2026.9.1` |
| `sse-starlette` | `3.6.0` |
| `starlette` | `1.7.0` |
| `typing-inspection` | `0.4.4` |
| `typing_extensions` | `4.16.0` |
| `uvicorn` | `0.54.0` |

This qualifies the existing deterministic sample on the recorded GitHub-hosted Ubuntu candidate. It does not qualify every Linux host, a real model, newer OpenClaw or dependency versions, the Windows owner-loss matrix on Linux, arbitrary escaping descendants, unattended recovery, delegated egress, MXC or production operation. The earlier Docker Desktop and Windows records retain their own candidate boundaries.

## GitHub-hosted real-model profile (2026-10-28)

[#2288](https://github.com/sokolaidev/maf-extensions/issues/2288) follows the deterministic hosted sample with an explicitly dispatched Azure OpenAI run. The repository's existing `live-verify` environment supplies the endpoint, deployment and OIDC identity; no new Azure resources or long-lived model key are needed. The profile uses the public [Azure OpenAI v1 Chat Completions API](https://learn.microsoft.com/en-us/rest/api/microsoft-foundry/azureopenai/chat?view=rest-microsoft-foundry-v1) with an Entra bearer token obtained after federated login.

The published dependency audit found core 0.52.0, Docker 0.30.0 and MAF 1.23.0 available, but published Bicep 0.24.0 and MCP 0.2.0 still require the preceding core/MAF line. The current source worker already requires core 0.52/MAF 1.23. This profile therefore selects the published MCP 0.2.0 wheel with SHA-256 `ebb54bc8b51d4d0ec3e63f1f850c5aa53b55d80ec5567c679ead169a3ed0d545`, alongside the sample's existing published core 0.51.1, Bicep 0.24.0, Docker 0.29.0 and MAF 1.22.0 pins. It does not qualify the worker built from current main or change release order. The deterministic source-wheel route remains separate.

Acceptance retains the original invalid source and the minimal valid repair, source/configuration/image attribution and independently verified cleanup. The model may make multiple repair calls, but every observed call must complete and confirm cleanup. The relay bounds requests to 32 and completions to 4,096 tokens, requires completed streaming responses, and records only counts and hashed provider/model identities in public evidence. The hosted collector binds acceptance to the selected mode and rejects smoke substitution, incomplete forwarding and missing cleanup. Only bounded Markdown evidence is uploaded; runtime JSON and private logs stay outside the checkout in disposable runner storage.

The accepted hosted result below identifies its exact source, runtime, worker wheel, compiler image, dependency inventory and provider/model hashes. It qualifies the explicitly selected Chat Completions profile with reasoning disabled. Linux owner-loss qualification, reasoning-enabled tools, other models/providers, delegated egress, native MXC and production operation remain separate. The unsuccessful attempts are retained before the accepted result.

The first hosted attempt, [run 40782344281](https://github.com/sokolaidev/maf-extensions/actions/runs/40782344281), tested `9f67b26d17f079f100e0e3a995e127ae40c3f200` on Ubuntu image `20261026.354.1`. OIDC login, wheel checksum verification and compiler-image download passed. The sample failed; its console reported stopped processes and no cleanup errors. The collector then discarded partial observations after a missing-file `FileNotFoundError`, so the public record does not identify the sample's failing phase or establish independent owner cleanup. The retained Markdown SHA-256 is `4307c5503f38db51478083e037ff67a8a4f5ef97b6d8808c21cde21e0847a652`. This attempt cannot be attributed to setup or provider behavior from its retained evidence. The next candidate retains a fixed stage label, exception class, numeric exit code and selected fixed diagnostic codes, while keeping raw logs private and preserving partial evidence when owner or tool evidence is absent.

[Run 40783428530](https://github.com/sokolaidev/maf-extensions/actions/runs/40783428530) tested `ed213fc08a6cf9d79eb9f41668ff53153d2fa8b6` on the same runner image. Installation and Gateway startup passed, but the invalid-source turn observed eight provider requests, eight errors and zero forwarded responses; no compiler result was accepted. Final process-group cleanup, owner-lock reacquisition and an independent zero-container inventory passed with no cleanup errors. Missing tool evidence kept collection unqualified. Its Markdown SHA-256 is `f71e61b2a74a25de5616de393753a90a35bdd9e7c2da6d7b5cf61e100899a2f0`. This identifies the failing phase without identifying the provider rejection; the following candidate records HTTP status and fixed allowlisted API error identifiers, excluding arbitrary provider messages.

[Run 40784605910](https://github.com/sokolaidev/maf-extensions/actions/runs/40784605910) tested `2facd0dd759fead8c68c88682cf4de50a69a7b2e` and identified HTTP 400 responses naming `reasoning_effort` for all eight requests. Zero responses were forwarded and no compiler result was accepted; process cleanup, owner-lock release and the independent empty owner scope passed again. The retained Markdown SHA-256 is `37a3597966d0670ab2d2af354ac08c519b479f32ca089d3152027183261a7cbe`. The next candidate omits the Gateway's reasoning-effort control from forwarded requests and uses the configured provider's default; it retains the same completion-token cap and acceptance requirements.

[Run 40785484775](https://github.com/sokolaidev/maf-extensions/actions/runs/40785484775), candidate `b5c62171457a01774265ea0dccb67a1f7870bde9`, repeated the same eight HTTP 400 rejections with the field omitted. Cleanup passed and no model response or compiler result was accepted. Its Markdown SHA-256 is `c9d892da903db0679120db1e10471d0d1b5cb0d84a8d9b45c1b837742c127b36`. The inference that omitting the field would restore compatibility was wrong. The configured model's [published API contract](https://developers.openai.com/api/docs/models/gpt-6-luna) permits Chat Completions function tools only with `reasoning_effort: none`; the default is `medium`. The following profile explicitly selects `none` and records it as an acceptance condition. This remains real-model tool selection and repair, but cannot qualify reasoning-enabled tool use. Responses API support would require a separate provider/Gateway design and qualification.

[Run 40786514492](https://github.com/sokolaidev/maf-extensions/actions/runs/40786514492), candidate `434d6946c2120326b1df32d381ca92b3db731c1f`, completed four real-model forwards with `reasoning_effort: none`, no provider errors and one hashed returned-model identity. The invalid-source turn still produced no accepted tool evidence, so the profile remained unqualified. Final process cleanup, owner-lock release and the independent zero-container inventory passed. Its Markdown SHA-256 is `e1aa661731e2116dce497117978c2e65d9cc2509dcbd929e92847d3ee112ad59`. A subsequent regression test reproduced the reader ignoring the canonical `mcp:bicep:bicep__bicep_validate` tool ID while recognizing its short alias. The next candidate recognizes both forms under the same result/source/image/configuration/cleanup checks and retains fixed-category call counts without publishing call identities. This is a demonstrated reader defect, but this attempt's retained evidence does not establish which identifier the model used.

[Run 40787367427](https://github.com/sokolaidev/maf-extensions/actions/runs/40787367427), candidate `0f14be1767da35960b2037fe43c350c15d4a9dc0`, observed one `tool_search`, one `tool_describe` and one canonical Bicep `tool_call`, with four completed model forwards and no provider errors. The reader captured the Bicep result and rejected it with `changed-invalid-source`; no turn was accepted. The submitted-source digest, image/configuration attribution, completion and per-call cleanup checks precede that refusal and passed; final cleanup and independent owner inventory passed too. Its Markdown SHA-256 is `00e15f8cb1f89dacc95c9ab3436a625548d368ea5df073e3f78e8a5ca2fa93af`. The retained evidence does not distinguish a whitespace change from another source alteration. The next candidate supplies the exact first-source JSON string and explicitly forbids extra bytes; byte-for-byte acceptance remains unchanged.

### Accepted real-model result

[Run 40787931344, attempt 1](https://github.com/sokolaidev/maf-extensions/actions/runs/40787931344) passed on 2026-10-28 UTC at `1c026062dc85a13cb710399018cd78d22124e690`. Seven model requests completed with seven forwarded responses, no provider errors and no upstream failure records. The model made two discovery searches, one description request and two canonical Bicep calls. One call per turn produced the required invalid then valid compiler verdicts; each completed with confirmed cleanup and matching source/configuration/image attribution. Final process-group absence, owner-lock reacquisition and the independent zero-container inventory passed with no cleanup errors. Both `passed` and `qualified` are true.

The explicit profile uses `reasoning_effort: none`, a 32-request budget and a 4,096-token completion cap. It establishes actual model-driven discovery, tool use and repair under that setting. It does not establish reasoning-enabled tools, general model reliability, every repair retry pattern, a newer source-built worker, Linux owner-loss, other providers/hosts or production acceptance. Later documentation changes do not broaden this executable candidate.

| Candidate or evidence | Recorded identity |
| --- | --- |
| Source | `1c026062dc85a13cb710399018cd78d22124e690` |
| Sample launcher SHA-256 | `19997811b786efb888d906d19b55fae89b172fe5c944e886b234967ee5f9b759` |
| OpenClaw | `2026.9.7` |
| Runner image | `20261026.354.1` |
| Platform | `Linux-7.0.0-1017-azure-x86_64-with-glibc2.39` |
| Node | `v26.8.1` |
| uv | `uv 0.12.5 (x86_64-unknown-linux-gnu)` |
| Worker Python | `Python 3.13.15` |
| Docker Engine | `28.0.4` |
| Docker API | `1.48` |
| containerd | `v2.4.2` |
| runc | `1.5.2` |
| Compiler registry digest | `ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e` |
| Compiler image ID | `sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3` |
| Compiler configuration SHA-256 | `d3f160d081dcf48e41f0f0cdf006595b380402ac9730f3ee920738ba616d87e1` |
| Published worker wheel SHA-256 | `ebb54bc8b51d4d0ec3e63f1f850c5aa53b55d80ec5567c679ead169a3ed0d545` |
| Endpoint SHA-256 | `308241e7111832947f4614c87b2bb7f8a135c63fbac6cf5fce09ffa744c635de` |
| Requested model SHA-256 | `9a7e60cd1c7bb9d5493832103af02aca05272564b29e49852a9a0b5d8d96ec2c` |
| Returned model SHA-256 | `b8be814ffed8fd2f3fc7c660d5f2038c33c02a1d0ed3a6a31e542bb97c23813a` |
| Private report SHA-256 | `ae1c74ac2718613c895cf21b414a3f6d752fd6661762ef5998cc4abb4f1c392f` |
| Private tool evidence SHA-256 | `938fb6a5be2e67b44a393708e74fd305ae41368a899a1beb2040a18b423a2545` |
| Retained Markdown SHA-256 | `9c511cd03ff095b0e7fee75d30e7a30813907edfa3cb41a8e32b518f3d736e32` |

| Turn | Calls | Verdict | Cleanup | Submitted-source SHA-256 |
| --- | --- | --- | --- | --- |
| 1 | 1 | `invalid` | `confirmed` | `91285d8d03f8c76ee86fddeab9f039132ebc75ddcc0f5dbd3a0f5e4bd7b4b0cf` |
| 2 | 1 | `valid` | `confirmed` | `25a645af6181b25dc4727c19663a910c8c45d8ca84bf4db34548c16c11c301c7` |

The installed worker modules matched the verified wheel:

| Module | SHA-256 |
| --- | --- |
| __init__.py | `6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430` |
| server.py | `005eeeccd40ab0dc65a31281a72e3b353eae87cf62d42afb590b447faa3ba2bb` |
| workload_http.py | `4bc49175b2c4bb0159a8c90481703f820380b02058f86ff4f49041f7afa7bb0f` |
| workload_service.py | `3c44b867007dfc8fc026c0e094d106ed64174311c4a82fd4e61bca31a96ab34b` |

The complete installed worker dependency inventory was:

| Distribution | Version |
| --- | --- |
| PyJWT | `2.15.1` |
| PyYAML | `6.0.3` |
| agent-framework-core | `1.22.0` |
| annotated-types | `0.8.0` |
| anyio | `4.15.1` |
| attrs | `26.1.0` |
| certifi | `2026.10.23` |
| cffi | `2.1.1` |
| click | `8.5.0` |
| cryptography | `50.0.2` |
| h11 | `0.16.0` |
| httpcore | `1.0.9` |
| httpx | `0.28.1` |
| httpx-sse | `0.4.3` |
| idna | `3.20` |
| jsonschema | `4.26.0` |
| jsonschema-specifications | `2025.9.1` |
| maf-sandbox | `0.51.1` |
| maf-sandbox-bicep | `0.24.0` |
| maf-sandbox-docker | `0.29.0` |
| maf-sandbox-mcp | `0.2.0` |
| mcp | `1.30.0` |
| msgspec | `0.22.0` |
| opentelemetry-api | `1.45.1` |
| pycparser | `3.12` |
| pydantic | `2.14.1` |
| pydantic-settings | `2.16.2` |
| pydantic_core | `2.50.1` |
| python-dotenv | `1.2.4` |
| python-multipart | `0.0.32` |
| referencing | `0.37.0` |
| regex | `2026.9.29` |
| rpds-py | `2026.9.1` |
| sse-starlette | `3.6.0` |
| starlette | `1.7.0` |
| typing-inspection | `0.4.4` |
| typing_extensions | `4.16.0` |
| uvicorn | `0.54.0` |

The evidence artifact contains only allowlisted Markdown observations. Credentials, endpoint/deployment names, sessions, submitted source and raw provider responses were not included in it. The private report and tool evidence were hashed before the disposable runner was removed.

## GitHub-hosted Linux actor-loss profile (2026-11-01)

After #2294 merged and #2288 closed, [#2386](https://github.com/sokolaidev/maf-extensions/issues/2386) selects a separate Linux actor-loss profile. The Windows campaign remains fifteen cases on its original candidate. The new `owner-loss-linux-v1` profile selects thirteen: a control plus Gateway, client and worker loss at pre-admission, active compilation, held response and held cleanup. Docker connection unavailability and daemon removal denial are excluded from this first Linux profile and remain unqualified there.

The [runner](../../../scripts/openclaw_conformance/linux_owner_loss.py) requires a fresh deterministic installed sample on the same runner before faults. It pins the published `maf-sandbox-mcp` 0.2.0 wheel and core/Bicep/Docker/MAF/MCP at 0.51.1/0.24.0/0.29.0/1.22.0/1.30.0, preserves OpenClaw 2026.9.7 and the prepared compiler digest, and records the complete installed dependency inventory and runtime file fingerprint. A fresh resolved transitive dependency inventory is a new candidate; matching the principal pins does not transplant prior qualification.

The Linux injector verifies process group/session membership and a stable procfs birth identity around pidfd acquisition. It sends SIGKILL through that descriptor and observes exit through the same descriptor. Existing correlated request, barrier, result, settlement, sibling, replacement and stale-authority predicates remain mandatory. Worker restart retains its exclusive owner and rotates the token explicitly; process death alone is not readiness, recovery or cancellation. Both product recovery and process cleanup must complete before acceptance. Harness orphan removal cannot turn failed recovery into a pass.

The opt-in workflow runs on Ubuntu 24.04 without cloud credentials or actual-model calls. Reproduce with `gh workflow run docker-live.yml --ref <candidate> -f openclaw_bicep=true -f openclaw_mode=owner-loss`. Only the bounded Markdown report is uploaded. Runtime state, raw events, sessions and JSON remain in temporary directories outside the checkout. Actual-model retry behavior, Docker/host failure, escaped process trees, automatic watchdog recovery, newer workers, native MXC and production remain unqualified.

### Historical Linux v1 actor-loss result

This v1 result predates the stricter `owner-loss-linux-v2` evidence contract. It does not qualify v2: that contract additionally binds case artifacts to a fresh campaign and candidate with recorded hashes, correlates killed identities with startup records, and retains bounded diagnostics for incomplete campaigns. The fresh hosted v2 result is recorded below.

[Run 41353738697, attempt 1](https://github.com/sokolaidev/maf-extensions/actions/runs/41353738697) passed on source `10ff274ad0fd1bc1c1f4c886c36f55aa206a5c13`. Its fresh deterministic installed baseline passed before fault injection, followed by all thirteen selected cases. The independent collector re-evaluated each raw case against the fixed profile, verified the same baseline and installed runtime, and emitted `qualified: true`. The retained Markdown SHA-256 is `d9750776c7ee2725e4ad47559d681d345dd903903bd572d358dedae4e9266086`.

The accepted predicates establish exact actor exit through Linux pidfds, surviving-service settlement after Gateway/client loss, explicit same-owner worker replacement after worker loss, cleanup before replacement readiness, old-token and old-session/cancellation/deletion refusal, no automatic replay, usable sibling/fresh calls, unrelated sentinel preservation and final process/container absence. Every case reported no harness or parent failure, confirmed independent cleanup, and no orphan removal by either cleanup sweep. This is bounded operator-driven recovery with deterministic provider decisions, not unattended or real-model fault recovery.

Runner: Ubuntu 24.04 image `20261026.354.1`, Linux `7.0.0-1017-azure` / `x86_64`, Python `3.13.15`, Node `v26.8.1`, uv 0.12.5, Docker `28.0.4` / API `1.48`, containerd v2.4.2 and runc 1.5.2. The thirteen cases took 479.246 seconds in total; setup and evidence collection are separate.

| Identity | Retained value |
|---|---|
| Qualification source fingerprint | `4e66bdafa1be6b6ee7f433f31e7d34d132e919c5d0930f5d9ec67a6a19eb2e6a` |
| Published worker wheel SHA-256 | `ebb54bc8b51d4d0ec3e63f1f850c5aa53b55d80ec5567c679ead169a3ed0d545` |
| Compiler registry digest | `ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e` |
| Compiler image ID | `sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3` |
| Compiler configuration SHA-256 | `d3f160d081dcf48e41f0f0cdf006595b380402ac9730f3ee920738ba616d87e1` |
| Baseline report SHA-256 | `7d81ba1e12884cdaaec54665aabcada9765ece62525d49c5c5fb78e2c5fa1196` |
| Baseline tool evidence SHA-256 | `9be64e55d23cf67c5a99f56ea6bcf142c4307e2a2187f1947e24e35ff0ccdf97` |
| npm lock SHA-256 | `aaaf2df960db9281dd51f41782db739403dad083fa6e45d82df697b575dfdd9f` |
| Installed runtime (43057 files) fingerprint | `472ac08a26b0ff07790ca637794e91a81b0ca24915ad83287e12a24eee7c1cea` |
| Installed worker `__init__.py` SHA-256 | `6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430` |
| Installed worker `server.py` SHA-256 | `005eeeccd40ab0dc65a31281a72e3b353eae87cf62d42afb590b447faa3ba2bb` |
| Installed worker `workload_http.py` SHA-256 | `4bc49175b2c4bb0159a8c90481703f820380b02058f86ff4f49041f7afa7bb0f` |
| Installed worker `workload_service.py` SHA-256 | `3c44b867007dfc8fc026c0e094d106ed64174311c4a82fd4e61bca31a96ab34b` |

| Case | Result | Seconds | Private case evidence SHA-256 |
|---|---|---:|---|
| `control` | Passed; independent cleanup confirmed | 22.566 | `a52c6c539bbaebb2ade092d5d39376c675a8c9f1e15e5ecf7fa17649c2e37332` |
| `gateway-pre_admission` | Passed; independent cleanup confirmed | 35.134 | `52cfcd3293a8d4ee45e90e52d1a060e2271ea55d9851e4b00f658dcb9b345b35` |
| `gateway-active` | Passed; independent cleanup confirmed | 38.142 | `84ace6c0073be7b3c56f81eb39163b71a9f944f44ce92089575a62cca1f26b7d` |
| `gateway-response` | Passed; independent cleanup confirmed | 35.048 | `91fefb5c0f51dda871e88079777d2cadd3f41e30852f748ca29609bc631bfa90` |
| `gateway-cleanup` | Passed; independent cleanup confirmed | 35.047 | `dd67d29a46b11a9bad7ca233799b05155071b5a2d87ca171e4bb87d1a0e3cc3a` |
| `client-pre_admission` | Passed; independent cleanup confirmed | 36.121 | `2b39803b4ccaf8cb35d40708fcdf83f070b748edb1a0bdbb3a66ed1061c334ad` |
| `client-active` | Passed; independent cleanup confirmed | 34.793 | `648730c42046df0f0a520e3093c77356cc0358d0bfc3feff34fea0a74614603c` |
| `client-response` | Passed; independent cleanup confirmed | 36.005 | `e70efbf09f8d33a2d0121f8f682695743579acb8207c6e83f21eab7805a64060` |
| `client-cleanup` | Passed; independent cleanup confirmed | 36.074 | `d6a26bc76f2b610d4b2a836d79220dd0d4912063e0487d54806faa07e5b4bd55` |
| `worker-pre_admission` | Passed; independent cleanup confirmed | 38.989 | `212a417b8f99a21a8f77d47b21d6f5aed446b0f7d19b2db277a36ef0a767ca7f` |
| `worker-active` | Passed; independent cleanup confirmed | 39.923 | `00fc89e0728514f351774dbae4cabbfc77004fdb51c2fabfd94487efa6dc5cbc` |
| `worker-response` | Passed; independent cleanup confirmed | 45.774 | `77d7bf687b23552c5a9add19fb3c9d15eac1ab68ad6e68d01fac41c5d5c79d63` |
| `worker-cleanup` | Passed; independent cleanup confirmed | 45.631 | `b8a56e5b4de4bb5c853b31cd8a62f7ee81d3b24d01f977772b09d6909eecbbe2` |

Complete installed Python inventory for this candidate:

| Distribution | Version |
|---|---|
| PyJWT | `2.15.1` |
| PyYAML | `6.0.3` |
| agent-framework-core | `1.22.0` |
| annotated-types | `0.8.0` |
| anyio | `4.16.0` |
| attrs | `26.1.0` |
| certifi | `2026.10.23` |
| cffi | `2.1.1` |
| click | `8.5.0` |
| cryptography | `50.0.2` |
| h11 | `0.16.0` |
| httpcore | `1.0.9` |
| httpx | `0.28.1` |
| httpx-sse | `0.4.3` |
| idna | `3.20` |
| jsonschema | `4.26.0` |
| jsonschema-specifications | `2025.9.1` |
| maf-sandbox | `0.51.1` |
| maf-sandbox-bicep | `0.24.0` |
| maf-sandbox-docker | `0.29.0` |
| maf-sandbox-mcp | `0.2.0` |
| mcp | `1.30.0` |
| msgspec | `0.22.0` |
| opentelemetry-api | `1.45.2` |
| pycparser | `3.12` |
| pydantic | `2.14.2` |
| pydantic-settings | `2.16.2` |
| pydantic_core | `2.50.2` |
| python-dotenv | `1.2.4` |
| python-multipart | `0.0.33` |
| referencing | `0.37.0` |
| regex | `2026.9.29` |
| rpds-py | `2026.9.1` |
| sse-starlette | `3.6.0` |
| starlette | `1.7.0` |
| typing-inspection | `0.4.4` |
| typing_extensions | `4.16.0` |
| uvicorn | `0.54.0` |

The principal pins match the selected published-worker profile; the transitive inventory is recorded independently rather than inherited from the earlier real-model run. The Windows fifteen-case result remains separate. Linux Docker-unavailable/removal-denied recovery and all broader exclusions above remain unqualified. Documentation and offline regression-test changes after the accepted source do not constitute another hosted run.

## Accepted Linux v2 actor-loss result (2026-11-02)

[Run 41527289097, attempt 1](https://github.com/sokolaidev/maf-extensions/actions/runs/41527289097) passed the fresh installed baseline and all thirteen cases on source `8bf3e21324004a7ccfdfcfea646b0817bb47df8a`. The independent collector emitted `qualified: true` for `owner-loss-linux-v2`, with campaign `e563f70ea1c74732a0035c976fa030d1`. Retained Markdown SHA-256: `56aad15f8f06ba9e41595be0a8a9dd955ca564a74ac1a06f1adcb40a97a303e3`.

The v2 collector verifies each case's campaign ID, complete candidate digest and recorded artifact hash. It also matches killed PID and birth identity to the selected actor's retained startup binding, with separate worker/client process-start records. The source fingerprint and dirty-source check include the hosted baseline reporter. Postflight inventories are read-only, and case-bound receipts preserve failed or interrupted observations across collection retries. Incomplete campaigns remain unqualified while publishing bounded diagnostics for available cases, including parent cleanup interruption. The historical v1 result above does not satisfy this stronger contract.

Linux teardown disarms the case alarm and defers interruption until owned process groups are terminated. A failed graceful close is followed by forced termination and group-absence checks; container sweeping is refused while owned processes remain unconfirmed. The [Linux repository test job](https://github.com/sokolaidev/maf-extensions/actions/runs/41527146911/job/125557786110) ran the native alarm/TERM-resistance regression (0.385 seconds), owned pidfd termination (0.002 seconds), and unrelated-actor refusal (0.002 seconds) on this accepted source. Its retained JUnit records show all three passed without skips.

Runner: Ubuntu 24.04 image `20261026.354.1`, Linux `7.0.0-1017-azure` / `x86_64`, Python `3.13.15`, Node `v26.8.1`, `uv 0.12.5 (x86_64-unknown-linux-gnu)` and Docker `28.0.4` / API `1.48`. Case execution total: 480.469 seconds, excluding setup and collection.

| Identity | Retained value |
|---|---|
| Qualification source fingerprint | `a437761c6eaa84432dbb81394db991df082dd0a983a4ff756d447a443f1e11b0` |
| Published worker wheel SHA-256 | `ebb54bc8b51d4d0ec3e63f1f850c5aa53b55d80ec5567c679ead169a3ed0d545` |
| Compiler image ID | `sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3` |
| Compiler configuration SHA-256 | `d3f160d081dcf48e41f0f0cdf006595b380402ac9730f3ee920738ba616d87e1` |
| Baseline report SHA-256 | `7d81ba1e12884cdaaec54665aabcada9765ece62525d49c5c5fb78e2c5fa1196` |
| Baseline tool evidence SHA-256 | `a66c2676a02bbb294a0f01f8ed4c741e4902abe8a85dd9bd55d11f49f0923a3b` |
| npm lock SHA-256 | `5db997dec92617c66bc22230ab3aed80f0efea55385950847392cae65f35f0d8` |
| Installed runtime (43059 files) fingerprint | `740b4dad83d0b6668e5b3bd143b3429ca41625977bf97ec0db06da448b5a04cc` |
| Installed worker __init__.py SHA-256 | `6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430` |
| Installed worker server.py SHA-256 | `005eeeccd40ab0dc65a31281a72e3b353eae87cf62d42afb590b447faa3ba2bb` |
| Installed worker workload_http.py SHA-256 | `4bc49175b2c4bb0159a8c90481703f820380b02058f86ff4f49041f7afa7bb0f` |
| Installed worker workload_service.py SHA-256 | `3c44b867007dfc8fc026c0e094d106ed64174311c4a82fd4e61bca31a96ab34b` |

| Case | Result | Seconds | Private case evidence SHA-256 |
|---|---|---:|---|
| `control` | Passed; independent cleanup confirmed | 22.560 | `f83b1ad35d0bd99233da3e7ef7278ddcccf330b88fea81eb1a3b6a1b5bcfa7bc` |
| `gateway-pre_admission` | Passed; independent cleanup confirmed | 35.479 | `628101973389823e023e8810662bb59d0390598751eabc80b30b354dc7a11f55` |
| `gateway-active` | Passed; independent cleanup confirmed | 39.020 | `ef75e034539ed31eb0f863a44cd8d0f1e5f33641a7ff7b9649ecc21d2fbb3b61` |
| `gateway-response` | Passed; independent cleanup confirmed | 36.274 | `0bc1d82fc42f46c8c95dfb2a80767ac7edf8582dd738ffc5f5b76d27f02f6362` |
| `gateway-cleanup` | Passed; independent cleanup confirmed | 35.668 | `292d34289572b56d2233dd59c63a092e8d71b2b5a6dcdbdd76e69a01dae9fe39` |
| `client-pre_admission` | Passed; independent cleanup confirmed | 29.931 | `4203419412b429c6b0f0f63e81078ec85869a309820e6ff787f3c77689c042cb` |
| `client-active` | Passed; independent cleanup confirmed | 35.336 | `2533bd362988806fbf9246fa5cabdf2728a4a4aec56e13479fe415839de695d2` |
| `client-response` | Passed; independent cleanup confirmed | 36.464 | `e3969751269cfbeff24f6ff078c094d78a34c4593af286f10d4262d04c82cc52` |
| `client-cleanup` | Passed; independent cleanup confirmed | 36.219 | `a64f4013e4e30834e3b7086798a7e2a4ca977d8c84cde86fa821f6259479cd7d` |
| `worker-pre_admission` | Passed; independent cleanup confirmed | 39.973 | `55ab6f3d9b37a82999d914997e4684e387a2579c59072a2912042a424d02f9ee` |
| `worker-active` | Passed; independent cleanup confirmed | 41.055 | `1bc2a90d0504ac9e2b129aa8d89f3a3ea557f2df761b96b05206c7c31411000e` |
| `worker-response` | Passed; independent cleanup confirmed | 46.229 | `48ff2202e12f307c994a2965072cfebf002861198a283e37e9fac1cec2450b73` |
| `worker-cleanup` | Passed; independent cleanup confirmed | 46.260 | `d37b805cbe3ec48a925a753df81a157829113f12be98f88d2b7e09241eb03ccb` |

Complete installed Python inventory for this candidate:

| Distribution | Version |
|---|---|
| PyJWT | `2.15.1` |
| PyYAML | `6.0.3` |
| agent-framework-core | `1.22.0` |
| annotated-types | `0.8.0` |
| anyio | `4.16.0` |
| attrs | `26.1.0` |
| certifi | `2026.10.23` |
| cffi | `2.1.1` |
| click | `8.5.0` |
| cryptography | `50.0.2` |
| h11 | `0.16.0` |
| httpcore | `1.0.9` |
| httpx | `0.28.1` |
| httpx-sse | `0.4.3` |
| idna | `3.20` |
| jsonschema | `4.26.0` |
| jsonschema-specifications | `2025.9.1` |
| maf-sandbox | `0.51.1` |
| maf-sandbox-bicep | `0.24.0` |
| maf-sandbox-docker | `0.29.0` |
| maf-sandbox-mcp | `0.2.0` |
| mcp | `1.30.0` |
| msgspec | `0.22.0` |
| opentelemetry-api | `1.45.2` |
| pycparser | `3.12` |
| pydantic | `2.14.2` |
| pydantic-settings | `2.16.2` |
| pydantic_core | `2.50.2` |
| python-dotenv | `1.2.4` |
| python-multipart | `0.0.33` |
| referencing | `0.37.0` |
| regex | `2026.9.29` |
| rpds-py | `2026.9.1` |
| sse-starlette | `3.6.0` |
| starlette | `1.7.0` |
| typing-inspection | `0.4.4` |
| typing_extensions | `4.16.0` |
| uvicorn | `0.54.0` |

Every case passed without harness or parent failure, with independently confirmed resource absence. This result qualifies only the recorded deterministic-provider candidate and bounded operator-driven recovery. Docker unavailability/removal denial, daemon or host loss, escaped process trees, actual-model retry behavior, unattended watchdogs, newer candidates and production remain unqualified. The documentation update that records this result does not constitute another hosted run.

## Linux v3 Docker failure extension (2026-11-03)

[#2413](https://github.com/sokolaidev/maf-extensions/issues/2413) extends the fixed profile to fifteen cases, retaining the thirteen actor-loss cases and adding `worker-unavailable` and `worker-denied`. The installed worker, OpenClaw and principal dependency pins are unchanged. A new campaign must run a fresh installed baseline and all fifteen cases; the historical v2 result does not qualify this extension.

Both new cases kill the pidfd-bound worker while its exact compiler container is independently observed running and paused. The replacement must exit without readiness while the orphan remains. `worker-unavailable` uses a private CLI context pointed at a reserved, non-listening loopback socket, with failed and restored Docker probes using the replacement's environment. It does not stop the parent daemon or qualify an actual daemon outage. `worker-denied` uses the existing Go authorization plugin in a disposable, mutually authenticated daemon and denies DELETE only for the selected compiler. The collector joins the real failed commands to denial decisions and the later successful cleanup to allow decisions, requiring cleanup before replacement readiness.

The dedicated daemon uses `docker:29.8.2-dind@sha256:6316d612722fd7fb2bd7edf9fcbb4439d08915cfb2e0e0b28bf16675fc9f3314` (Linux amd64), whose configuration identity is `sha256:98175203ef6f7a6147c3edbff4f2606d2707b413a61b45fed021004ddbf0ebd1`. The authorization source SHA-256 remains `086f2ddbf7d081a9e18e2d8e7d9abc5cd9dccd2b47d09aa5b67b2dc231f780c4`; the workflow pins Go 1.27.3 and records the built binary hash. The daemon uses the classic overlay2 image store to preserve the hosted parent's prepared compiler configuration identity. The earlier Windows fixture's containerd store remains separate. The disposable daemon is privileged, bounded to two CPUs, 2 GiB and 512 processes, exposes only a random loopback TLS port, and mounts no parent Docker socket. This fixture is not a security-isolation claim.

The v3 evidence retains blocked/restored engine identity, unchanged orphan inventory, sentinel survival, no startup readiness during the blocked interval, subsequent cleanup, stale-authority refusal and usable fresh work without replay. Dedicated-daemon and volume registrations are hashed into each case; postflight rechecks those bytes and inventories the exact parent scope without deleting survivors. Failed or interrupted receipts remain rejected on collection retries. Emergency cleanup is not product recovery. Host and daemon loss, escaped process trees, actual-model retry decisions, unattended watchdogs, newer dependency candidates and production remain outside this profile.

The accepted hosted v3 result is recorded below. Runtime JSON, logs, credentials and private case records stay in temporary directories outside the checkout; the workflow retains only bounded Markdown evidence.

The first v3 [run 41544175541, attempt 1](https://github.com/sokolaidev/maf-extensions/actions/runs/41544175541) at `cd745f7e2fa2e5872040149c339042384b70cb9b` passed the fresh baseline, all thirteen actor-loss cases and removal denial, with independent cleanup confirmed in every case. Connection-loss qualification refused with `private_context_reachable` before starting the blocked replacement, so the campaign remained unqualified. Its Markdown SHA-256 is `c1bc0dfedcc809856650b261ea9a5515e8379353e7a9cd6da427cd34d70a74a4`. The probe relied on the return code of formatted `docker info`; [Docker 28.0.4's implementation](https://github.com/docker/cli/blob/v28.0.4/cli/command/system/info.go#L93-L115) returns the formatter's result even when server information cannot be fetched. The retained report does not establish the underlying connection result. The corrected probe uses a server-side container inventory; the restored probe still requires the original nonempty engine identity. A new complete campaign is required, and the failed attempt is not reinterpreted as acceptance.

The intermediate [run 41546361600, attempt 1](https://github.com/sokolaidev/maf-extensions/actions/runs/41546361600) at `7ceee45e573387b808a350ea022f808899ee920f` passed the fresh baseline and all fifteen cases, with independent cleanup confirmed. Its Markdown SHA-256 is `443d79020eaed308148c4138159afd3ccfdafc767def88ba104a3445f34b4fec`. That run predates the final emergency-cleanup bookkeeping correction; the complete final-source campaign is recorded below.

## Accepted Linux v3 Docker failure result (2026-11-03)

This is the historical v3 result, superseded by the v4 acceptance requirements below. Review identified two verifier gaps: a failed observer probe could hide a product startup attempt, and removal-command copies could agree without identifying the selected orphan. The retained v3 report does not establish those stronger predicates.

[Run 41547803565, attempt 1](https://github.com/sokolaidev/maf-extensions/actions/runs/41547803565) passed the fresh installed baseline and all fifteen cases at source `e3832c4708ba9ef88bba84585d3cc38eb56fe858`. Independent collection returned `qualified: true` for campaign `f323e5fd83234bc0a76540361d4df541` under `owner-loss-linux-v3`. Retained Markdown SHA-256: `6ffae578d2d650978ab8492c2e009db2f35e8ed7e8a4ae3cad57fde74e3fcfc0`.

Both blocked replacement cases passed: startup refused with the exact orphan retained, and restoration allowed product cleanup before readiness. Old token/session/cancellation/deletion authority was rejected while fresh work remained usable without replay. Removal-denial decisions and restored allow decisions matched the real commands. The unrelated sentinel survived, the dedicated daemon did not restart, and independent inventories confirmed absence of registered daemon/container/volume resources. No emergency cleanup established recovery.

Runner: Ubuntu 24.04 image `20261026.354.1`, Linux `7.0.0-1017-azure` / `x86_64`, Python `3.13.15`, Node `v26.8.1`, `uv 0.12.5 (x86_64-unknown-linux-gnu)` and parent Docker `28.0.4` / API `1.48`. The denial daemon was Docker `29.8.2` using `overlay2` and mutual TLS, with `go version go1.27.3 linux/amd64`. Case execution total was 371.773 seconds, excluding setup and collection.

| Identity | Retained value |
|---|---|
| Qualification source fingerprint | `4b4530283180f2d92095b31464f18855ad7b90e3dec86cc6bbdede2530c8acbf` |
| Published worker wheel SHA-256 | `ebb54bc8b51d4d0ec3e63f1f850c5aa53b55d80ec5567c679ead169a3ed0d545` |
| Compiler image ID | `sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3` |
| Compiler configuration SHA-256 | `d3f160d081dcf48e41f0f0cdf006595b380402ac9730f3ee920738ba616d87e1` |
| Baseline report SHA-256 | `7d81ba1e12884cdaaec54665aabcada9765ece62525d49c5c5fb78e2c5fa1196` |
| Baseline tool evidence SHA-256 | `079dc7cf73b7b9f617b330ec6776dfad07a9ac60b6e748021a043073a0a0de15` |
| npm lock SHA-256 | `5db997dec92617c66bc22230ab3aed80f0efea55385950847392cae65f35f0d8` |
| Installed runtime (43059 files) fingerprint | `4a4ff7d736bab73319f9d5c1a04abc5c8a9cd180a920257c3fe32094bd3b1f07` |
| Denial daemon image ID | `sha256:98175203ef6f7a6147c3edbff4f2606d2707b413a61b45fed021004ddbf0ebd1` |
| Authorization source SHA-256 | `086f2ddbf7d081a9e18e2d8e7d9abc5cd9dccd2b47d09aa5b67b2dc231f780c4` |
| Authorization binary SHA-256 | `923dbc7fe663de0a65a3ee53dff51cb5b38c8a3f7d6f5c1ced5172bb5a725e05` |
| Daemon registration SHA-256 | `68b31f99366a7a66559d6943ab14e01edd9d298c43ef1b502648ff98568e68cf` |
| Daemon control SHA-256 | `3765bfc069c2d595bcdc60da31bdbb91260b87e065e92a3ab93da51a0a7d29bc` |
| Installed worker __init__.py SHA-256 | `6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430` |
| Installed worker server.py SHA-256 | `005eeeccd40ab0dc65a31281a72e3b353eae87cf62d42afb590b447faa3ba2bb` |
| Installed worker workload_http.py SHA-256 | `4bc49175b2c4bb0159a8c90481703f820380b02058f86ff4f49041f7afa7bb0f` |
| Installed worker workload_service.py SHA-256 | `3c44b867007dfc8fc026c0e094d106ed64174311c4a82fd4e61bca31a96ab34b` |

| Case | Result | Seconds | Private case evidence SHA-256 |
|---|---|---:|---|
| `control` | Passed; independent cleanup confirmed | 15.361 | `f3c76fc8129200b12760079930aca3f7359b030626103d4ae392cb4c98276f11` |
| `gateway-pre_admission` | Passed; independent cleanup confirmed | 23.104 | `9c7c3eda8a8ba51191d892452e328808a6b23096cd2d61230efea4f72a79a4d7` |
| `gateway-active` | Passed; independent cleanup confirmed | 24.759 | `868a4fd1eef5451b5bdb729b1f0dd7de42b1e0b635436f48e441308b5ae8a6ac` |
| `gateway-response` | Passed; independent cleanup confirmed | 23.010 | `864403726d1b61a0461f1cb70beed7853e8fe8ddee919e52e039130942e98134` |
| `gateway-cleanup` | Passed; independent cleanup confirmed | 23.095 | `8065d5509c3bee3608281e4ab91342f0c5f11551cb39a409dbd81f9de53bfe82` |
| `client-pre_admission` | Passed; independent cleanup confirmed | 20.262 | `651e7cb79442e3508310c359aafec29b67b8dd3955ba7fb444bad318f90b4599` |
| `client-active` | Passed; independent cleanup confirmed | 23.466 | `bde2cc5f592380c450c5960a4bbe4842c5e68ffa57205e1890b4b3e776b4f05d` |
| `client-response` | Passed; independent cleanup confirmed | 24.593 | `edb1a787103e9408a79a34eb7ddaf354bda02d01921da4b3b089e4b4caf18aa4` |
| `client-cleanup` | Passed; independent cleanup confirmed | 24.216 | `d5870f7611eef1ff6fc27e776e9ce85771a6b678b890cf272cbf70e838cc103b` |
| `worker-pre_admission` | Passed; independent cleanup confirmed | 25.977 | `ce51db82b1227bd206bcd182c77b33c612c49b99376b6537e8a7c69ba09ebdc7` |
| `worker-active` | Passed; independent cleanup confirmed | 26.664 | `dc659af677be33eb8ee4202f0f36f598cc247f1c5a7b04e1d490d9a95ef3c568` |
| `worker-response` | Passed; independent cleanup confirmed | 29.327 | `b465002b5475f912b47f30edd969de53b96bbc9687b423dde2ecdd528e3176f8` |
| `worker-cleanup` | Passed; independent cleanup confirmed | 29.364 | `48004e28fe3081f42fedb3b59b74c6ab421e589b23fa739cd857f63383c523e9` |
| `worker-unavailable` | Passed; independent cleanup confirmed | 27.681 | `efafff701e551e42c637d1eceb40a38439c5c526406cf979561b2d21bdfcc7df` |
| `worker-denied` | Passed; independent cleanup confirmed | 30.891 | `b1388c2a468d2ff5f3d72233087383bc62d2886f72c263e907fbd323d2861900` |

Complete installed Python inventory for this candidate:

| Distribution | Version |
|---|---|
| PyJWT | `2.15.1` |
| PyYAML | `6.0.3` |
| agent-framework-core | `1.22.0` |
| annotated-types | `0.8.0` |
| anyio | `4.16.0` |
| attrs | `26.1.0` |
| certifi | `2026.10.23` |
| cffi | `2.1.1` |
| click | `8.5.0` |
| cryptography | `50.0.2` |
| h11 | `0.16.0` |
| httpcore | `1.0.9` |
| httpx | `0.28.1` |
| httpx-sse | `0.4.3` |
| idna | `3.20` |
| jsonschema | `4.26.0` |
| jsonschema-specifications | `2025.9.1` |
| maf-sandbox | `0.51.1` |
| maf-sandbox-bicep | `0.24.0` |
| maf-sandbox-docker | `0.29.0` |
| maf-sandbox-mcp | `0.2.0` |
| mcp | `1.30.0` |
| msgspec | `0.22.0` |
| opentelemetry-api | `1.45.2` |
| pycparser | `3.12` |
| pydantic | `2.14.2` |
| pydantic-settings | `2.16.2` |
| pydantic_core | `2.50.2` |
| python-dotenv | `1.2.4` |
| python-multipart | `0.0.33` |
| referencing | `0.37.0` |
| regex | `2026.9.29` |
| rpds-py | `2026.9.1` |
| sse-starlette | `3.6.0` |
| starlette | `1.7.0` |
| typing-inspection | `0.4.4` |
| typing_extensions | `4.16.0` |
| uvicorn | `0.54.0` |

This accepts the recorded deterministic-provider candidate and bounded operator-driven recovery only. Connection loss affects the replacement's private Docker context, and removal denial is an exact-target daemon authorization decision. Actual daemon or host loss, escaped process trees, model retry decisions, unattended watchdogs, newer dependencies and production remain unqualified. Only documentation follows the accepted source; recording this result is not another live run.

## Linux v4 review corrections (2026-11-03)

The observer now records the product's `lifespan.startup.complete` before querying Docker. Both failed replacement-startup cases reject that marker while blocked, including when the observer itself fails before recording readiness. Positive startup controls require the same marker before each successful startup, bound to its boot. Shared owner-loss and lifecycle refusal checks also reject attempted startup completion.

Daemon authorization joins now validate each command's selected target and integer exit outcome. Owner-loss observations additionally require the independently inspected full container ID; lifecycle observations retain their separately selected name-only target contract. Rejection tests alter both copied and raw command records together, covering failed and restored removals. Permitted target names and exact IDs remain accepted.

Five of the six initial regression cases reproduced the reported false acceptance; the existing restored-container filter already rejected the sixth. The new regressions and sibling checks cover observer-induced failure, absent or misattributed positive startup markers, missing inspected IDs, target aliases and malformed outcomes. This strengthens qualification evidence without changing the installed product or published dependency pins. The fresh baseline and complete fifteen-case hosted v4 campaign passed as recorded below. Earlier v3 results are not reinterpreted as v4 acceptance.

The next review identified two additional correlations required before v4 acceptance: in both Docker failure cases, restored orphan removal must precede that boot's product `startup_complete`, not the observer's later inventory/ready event, and both retained daemon-registration clients must match the denial observation before any postflight inventory. Regressions reproduce cleanup between those two startup events and swaps of either registration file or both files together with updated hashes. All four reproductions failed before the fixes. These predicates are included in the fresh complete campaign required for acceptance.

The intermediate v4 [run 41630941621, attempt 1](https://github.com/sokolaidev/maf-extensions/actions/runs/41630941621) at `2babb6f1eafd6e37d1a450909eff2fd66ed00497` passed its fresh baseline and all fifteen cases, with Markdown SHA-256 `392dadcaab4417687917558d3e809034c16a2d4fa2c8bf80254526d460375baf`. That source predates the product-startup cleanup deadline and registration-client binding fixes. It does not establish those predicates; the complete reviewed-source result is recorded below.

## Accepted Linux v4 Docker failure result (2026-11-03)

[Run 41632978862, attempt 1](https://github.com/sokolaidev/maf-extensions/actions/runs/41632978862) passed the fresh installed baseline and all fifteen cases at source `8ed98a0d00bd4b59c8ec4ff56f73ba0ab70e553d`. Independent collection returned `qualified: true` for campaign `f9f87c2515c9467685ee5d899d7dd6a7` under `owner-loss-linux-v4`. Retained Markdown SHA-256: `ccc5a4a3d675f3615de3d85133515813612bf34db2eb7847306374c311bff9d9`.

The v4 observer recorded startup completion before each successful startup inventory and observed no completion attempt during either blocked interval. Failed and restored removal records matched the independently inspected orphan ID, selected target and command outcome. In both failure cases, successful orphan removal preceded product startup completion. Postflight bound both registration clients to the denial observation before inventory. These are fresh observations from the corrected source; the historical v3 results do not supply them.

Both blocked replacement cases passed: startup refused with the exact orphan retained, and restoration allowed orphan removal before product startup completion. Old token/session/cancellation/deletion authority was rejected while fresh work remained usable without replay. Removal-denial decisions and restored allow decisions matched the real commands. The unrelated sentinel survived, the dedicated daemon did not restart, and independent inventories confirmed absence of registered daemon/container/volume resources. No emergency cleanup established recovery.

Runner: Ubuntu 24.04 image `20261026.354.1`, Linux `7.0.0-1017-azure` / `x86_64`, Python `3.13.15`, Node `v26.8.1`, `uv 0.12.5 (x86_64-unknown-linux-gnu)` and parent Docker `28.0.4` / API `1.48`. The denial daemon was Docker `29.8.2` using `overlay2` and mutual TLS, with `go version go1.27.3 linux/amd64`. Case execution total was 571.559 seconds, excluding setup and collection.

| Identity | Retained value |
|---|---|
| Qualification source fingerprint | `3a5ab87eff7c20570a0ff7658ae9b7605419ad6f443754d116d8586ed9a2500e` |
| Published worker wheel SHA-256 | `ebb54bc8b51d4d0ec3e63f1f850c5aa53b55d80ec5567c679ead169a3ed0d545` |
| Compiler image ID | `sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3` |
| Compiler configuration SHA-256 | `d3f160d081dcf48e41f0f0cdf006595b380402ac9730f3ee920738ba616d87e1` |
| Baseline report SHA-256 | `7d81ba1e12884cdaaec54665aabcada9765ece62525d49c5c5fb78e2c5fa1196` |
| Baseline tool evidence SHA-256 | `06ba1e8176c95304c7c251471ef2780970f317df6e0fbc59f07d61b40fe2789b` |
| npm lock SHA-256 | `5db997dec92617c66bc22230ab3aed80f0efea55385950847392cae65f35f0d8` |
| Installed runtime (43059 files) fingerprint | `06e668932827510a257440925bb63d9b9609a69d1f15389c16623e38bd377510` |
| Denial daemon image ID | `sha256:98175203ef6f7a6147c3edbff4f2606d2707b413a61b45fed021004ddbf0ebd1` |
| Authorization source SHA-256 | `086f2ddbf7d081a9e18e2d8e7d9abc5cd9dccd2b47d09aa5b67b2dc231f780c4` |
| Authorization binary SHA-256 | `923dbc7fe663de0a65a3ee53dff51cb5b38c8a3f7d6f5c1ced5172bb5a725e05` |
| Daemon registration SHA-256 | `6e0d178070d292b1c616d775897fea5c94ae4ef60544b6841c65c9f0e36bd535` |
| Daemon control SHA-256 | `2570e8f89afc0cb3be2fcef5c4f8cf366322adc34fc9412b4b5d3dfd39df8ab2` |
| Installed worker __init__.py SHA-256 | `6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430` |
| Installed worker server.py SHA-256 | `005eeeccd40ab0dc65a31281a72e3b353eae87cf62d42afb590b447faa3ba2bb` |
| Installed worker workload_http.py SHA-256 | `4bc49175b2c4bb0159a8c90481703f820380b02058f86ff4f49041f7afa7bb0f` |
| Installed worker workload_service.py SHA-256 | `3c44b867007dfc8fc026c0e094d106ed64174311c4a82fd4e61bca31a96ab34b` |

| Case | Result | Seconds | Private case evidence SHA-256 |
|---|---|---:|---|
| `control` | Passed; independent cleanup confirmed | 22.310 | `0f77bad78097a2657f95f23b79e1a0cbe3d7f4f9b8911954d605373fd83c64b4` |
| `gateway-pre_admission` | Passed; independent cleanup confirmed | 35.383 | `26040f4f4190a4dc77602be5af97717c2e21e855b83fba12f95e27168a9fd2ca` |
| `gateway-active` | Passed; independent cleanup confirmed | 38.741 | `ef6b6d6e6af3d2ea36b3eddf1d30b89225a2e2aa3cccc9e904a761d452d8e989` |
| `gateway-response` | Passed; independent cleanup confirmed | 34.866 | `fcc51e0dd67f2cd9c23b67065251dcf912b5e0ebbe9a25bb7384fee388d55b00` |
| `gateway-cleanup` | Passed; independent cleanup confirmed | 34.862 | `6c32bd6dd7f264c7a7b1aaec0be971238379ae20535b4e41afa98e1831058a09` |
| `client-pre_admission` | Passed; independent cleanup confirmed | 35.243 | `4d91d46256e336cb1b89fa27657de3998eb1d22041fa43d420555dda88a341c8` |
| `client-active` | Passed; independent cleanup confirmed | 34.500 | `9b5803bcfd54442fba024631f72d8d3942d0722ebb3d822aeb5ae9ee5b01a24e` |
| `client-response` | Passed; independent cleanup confirmed | 35.494 | `02ab08a7e0d163fa99a4927f4f22e1256ec7cd8eb0e398b976d601d48050f61f` |
| `client-cleanup` | Passed; independent cleanup confirmed | 36.595 | `afbf53a7296267ae37e733a7fa5cc7ce70772aee561f096ae6e77a20251c967d` |
| `worker-pre_admission` | Passed; independent cleanup confirmed | 40.034 | `e5a1d9001c5db153763b360c91d90c2eb65d2e2062a76844a4da511c16727000` |
| `worker-active` | Passed; independent cleanup confirmed | 40.986 | `cc15dcc7bd56e7c1bfdc52ea04d571762ef054634a4726211fea95c8bb9c049a` |
| `worker-response` | Passed; independent cleanup confirmed | 46.316 | `5897d3ac2d6e7a4062a9f615951620e1fa0afe5b1eea4459c44093dbda43013b` |
| `worker-cleanup` | Passed; independent cleanup confirmed | 46.909 | `c254d73bfab8344cd35894b522204f4c64096708ecf4188b5914c52a4f0bcff3` |
| `worker-unavailable` | Passed; independent cleanup confirmed | 42.496 | `05905158a55c2185007438b66fa4e5de6e9621aff452f2e224c467785531ff8e` |
| `worker-denied` | Passed; independent cleanup confirmed | 46.823 | `dc9bb8e7021b319aa5bc5a509a197b2c8568b072c7d2d7db2b693903cdd69384` |

Complete installed Python inventory for this candidate:

| Distribution | Version |
|---|---|
| PyJWT | `2.15.1` |
| PyYAML | `6.0.3` |
| agent-framework-core | `1.22.0` |
| annotated-types | `0.8.0` |
| anyio | `4.16.0` |
| attrs | `26.1.0` |
| certifi | `2026.10.23` |
| cffi | `2.1.1` |
| click | `8.5.0` |
| cryptography | `50.0.2` |
| h11 | `0.16.0` |
| httpcore | `1.0.9` |
| httpx | `0.28.1` |
| httpx-sse | `0.4.3` |
| idna | `3.20` |
| jsonschema | `4.26.0` |
| jsonschema-specifications | `2025.9.1` |
| maf-sandbox | `0.51.1` |
| maf-sandbox-bicep | `0.24.0` |
| maf-sandbox-docker | `0.29.0` |
| maf-sandbox-mcp | `0.2.0` |
| mcp | `1.30.0` |
| msgspec | `0.22.0` |
| opentelemetry-api | `1.45.2` |
| pycparser | `3.12` |
| pydantic | `2.14.2` |
| pydantic-settings | `2.16.2` |
| pydantic_core | `2.50.2` |
| python-dotenv | `1.2.4` |
| python-multipart | `0.0.33` |
| referencing | `0.37.0` |
| regex | `2026.9.29` |
| rpds-py | `2026.9.1` |
| sse-starlette | `3.6.0` |
| starlette | `1.7.0` |
| typing-inspection | `0.4.4` |
| typing_extensions | `4.16.0` |
| uvicorn | `0.54.0` |

This accepts the recorded deterministic-provider candidate and bounded operator-driven recovery only. Connection loss affects the replacement's private Docker context, and removal denial is an exact-target daemon authorization decision. Actual daemon or host loss, escaped process trees, model retry decisions, unattended watchdogs, newer dependencies and production remain unqualified. Only documentation follows the accepted source; recording this result is not another live run.

## Published candidate refresh (2026-11-07)

[#2542](https://github.com/sokolaidev/maf-extensions/issues/2542) selects a new published package candidate for the existing Docker/Bicep integration. PyPI metadata and a clean Windows/Python 3.13.12 installation confirm compatible requirements; `uv pip check` passed for all 38 installed distributions. This is installation evidence only. The fresh GitHub-hosted deterministic baseline, fifteen-case recovery campaign and real-model sample passed as recorded below.

| Component | Accepted Linux v4 candidate | Selected Linux v5 candidate | Relevant change |
|---|---|---|---|
| Published worker | 0.2.0 | 0.3.1 | MCP 2 transport adaptation and MAF 1.24 compatibility; existing bounded HTTP/service lifecycle |
| Core | 0.51.1 | 0.53.1 | MAF provenance/provider-lifetime adaptation, binary store support and refusal of inputs changed during reading |
| Bicep | 0.24.0 | 0.25.1 | MAF 1.24 compatibility and the core 0.53 dependency line |
| Docker backend | 0.29.0 | 0.30.6 | Core 0.53 compatibility and managed proxy dependency updates; this closed-network Bicep profile does not exercise credentialed proxy behavior |
| MAF Core | 1.22.0 | 1.24.0 | Installed provider/provenance contracts consumed by the published worker and kind |
| MCP SDK | 1.30.0 | 2.2.0 | Worker transport uses the MCP 2.2 API and refuses other SDK versions; published 2.3.0 is outside its exact requirement |

Package deltas are recorded in the [worker](../../../packages/maf-sandbox-mcp/CHANGELOG.md), [core](../../../packages/maf-sandbox/CHANGELOG.md), [Bicep](../../../packages/maf-sandbox-bicep/CHANGELOG.md) and [Docker](../../../packages/maf-sandbox-docker/CHANGELOG.md) release histories. Source/workspace compatibility does not establish behavior of the installed artifacts. No package requirement or generated release metadata is changed by this qualification refresh.

The [published worker wheel](https://files.pythonhosted.org/packages/b9/2f/7958be1bb8a8bcfdca8b14817f6ea8bc74a0e4bd432a24eb591c1c7a0a53/maf_sandbox_mcp-0.3.1-py3-none-any.whl) has verified SHA-256 `36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1`. Both hosted profiles select that wheel and the same six principal package versions. The sample pins MCP explicitly; the recovery planner rejects both the historical 1.30 and newer unsupported 2.3 SDK. Other transitive packages resolve at installation and their complete inventories must be recorded and compared between hosted runs; the principal pins are not a full transitive lock.

OpenClaw 2026.9.7, the compiler image, the fifteen recovery cases and their evidence predicates stay fixed. Linux v5 distinguishes this published candidate from the historical v4 acceptance, which remains bound to its recorded source and packages. Real-model acceptance additionally requires actual upstream tool-result observations with reasoning disabled, both compiler verdicts and independent cleanup. Actual daemon/host loss, escaped process trees, model retries after injected failure, unattended watchdogs, newer candidates and production remain unqualified. No new workload tool is introduced, and no experiment JSON is retained.

### Initial hosted refresh results and harness compatibility

[Recovery run 42388068184, attempt 1](https://github.com/sokolaidev/maf-extensions/actions/runs/42388068184) at `c32410c056753290104fef3248f121c5b7a06d5a` passed its fresh installed deterministic baseline, then refused the first control case with `parent_failure: ModuleNotFoundError`, unconfirmed cleanup and an incomplete case inventory. It remains unqualified. Retained Markdown SHA-256: `fc881a3b3389f78f715ca1176d2d43693fdf66a11a11ad820d6db33e59d0568b`. The bounded report cannot establish recovery or complete case cleanup.

A clean published-environment reproduction identifies the import: recovery reused `compiler_running` through the legacy MAF ownership fixture, which imports `httpx`; the MCP 2 candidate supplies `httpx2`. The unchanged standard-library process predicate now lives in the shared Gateway helper and both callers use it. This avoids adding a legacy HTTP client to the selected candidate. The regression fails before the move and passes afterward; the actual published environment also reaches the resource-setup boundary without importing the legacy fixture. A fresh complete recovery campaign is required.

The separate [real-model run 42388117416, attempt 1](https://github.com/sokolaidev/maf-extensions/actions/runs/42388117416) passed at the same source `c32410c056753290104fef3248f121c5b7a06d5a`: six forwarded model responses, two observed Bicep results (one invalid and one valid), reasoning disabled, no provider errors, confirmed per-call cleanup, stopped processes, released owner lock and independently observed zero owned containers. Retained Markdown SHA-256: `39e97b0b9d59b9682afa1fbaa22da4299705ab92caad6eb66979f2f842f9e1b2`. This is model-path evidence for the selected published packages; it does not establish recovery. The subsequent import correction affects only recovery/legacy qualification fixtures, not the sample or published wheel.

## Accepted published candidate campaigns (2026-11-07)

[Recovery run 42388961604, attempt 1](https://github.com/sokolaidev/maf-extensions/actions/runs/42388961604) passed a fresh installed deterministic baseline and all fifteen Linux v5 cases at `c8f541460f95a004000a75f3e3ccdda67e4327bf`. Independent collection returned `qualified: true` for campaign `5fe843b1bc91449e9d6786f034f91f22`, with cleanup confirmed for every case and no emergency cleanup required. Retained Markdown SHA-256: `d9d1b1d7ff292dacdfaebac4e419eebbf9d777ddf1607bc94b236e8fe31ecdcb`.

[Real-model run 42388117416, attempt 1](https://github.com/sokolaidev/maf-extensions/actions/runs/42388117416) passed at `c32410c056753290104fef3248f121c5b7a06d5a` with the same published wheel, worker module hashes, principal dependencies, Gateway version and compiler image/configuration. Retained Markdown SHA-256: `39e97b0b9d59b9682afa1fbaa22da4299705ab92caad6eb66979f2f842f9e1b2`. The later source change only removes the recovery harness's incidental legacy-client dependency; the model sample bytes are unchanged.

The model completed 6 requests and 6 forwarded responses, with 2 observed Bicep results, no provider errors and reasoning disabled. Both compiler verdicts and per-call cleanup were observed. Final checks confirmed stopped processes, owner-lock release and independently observed zero owned containers.

Recovery host: Ubuntu image `20261101.360.1`, Linux `7.0.0-1017-azure` / `x86_64`, Python `3.13.15`, Node `v26.8.1`, `uv 0.12.5 (x86_64-unknown-linux-gnu)`, Docker `28.0.4` / API `1.48`. Model host: Ubuntu image `20261101.360.1`, `Linux-7.0.0-1017-azure-x86_64-with-glibc2.39`, `Python 3.13.15`, Node `v26.8.1`, `uv 0.12.5 (x86_64-unknown-linux-gnu)`, Docker `28.0.4`. Recovery case execution total: 323.414 seconds, excluding setup and collection.

| Identity | Recorded value |
|---|---|
| Recovery source fingerprint | `550c78dd8132c26691153dead6c4433015c5a3ea0e0684c4668db6c13b346bf1` |
| Published worker SHA-256 | `36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1` |
| Compiler image | `sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3` |
| Compiler configuration SHA-256 | `d3f160d081dcf48e41f0f0cdf006595b380402ac9730f3ee920738ba616d87e1` |
| Baseline report SHA-256 | `f61ed3de8bc04b75cbf3dc65623f461cbd8ef40ca46c4b7eb15c732e20fc6a5e` |
| Baseline tool evidence SHA-256 | `9aae2d1e282657460631b530051121c53614085b1c42d2e2923b5c7646126330` |
| npm lock SHA-256 | `6d37a9e295c8716bb5e5e31c0d43b436c8c3ef3c71bdb61e2c70dc4c9f2eebd7` |
| Recovery runtime fingerprint | `51ccf1bf16897962f1364a1ecc42fb713085a564c39858c219b53c67b2ab6175` |
| Model sample SHA-256 | `bc8392eeb0158cca6dc08896f5be358cf3e75a657b8d8c07f04e13df58f39bd6` |
| Model report SHA-256 | `877f4c5c92025dc4df2b1e676917910d33ad6511e17ae21e7452cb02e62ecb96` |
| Model tool evidence SHA-256 | `2201ae964819f5c1165d01c6e7cb9a2b509c4e68da35140949046e7c4d94d1bc` |
| Model endpoint SHA-256 | `308241e7111832947f4614c87b2bb7f8a135c63fbac6cf5fce09ffa744c635de` |
| Requested model SHA-256 | `9a7e60cd1c7bb9d5493832103af02aca05272564b29e49852a9a0b5d8d96ec2c` |
| Returned model SHA-256 | `b8be814ffed8fd2f3fc7c660d5f2038c33c02a1d0ed3a6a31e542bb97c23813a` |
| Installed worker __init__.py SHA-256 | `6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430` |
| Installed worker server.py SHA-256 | `c69866ad7b3d35d7dc4fd1373493ccd404a1153101af45f72d7a6dcc1a31a89b` |
| Installed worker workload_http.py SHA-256 | `6d0047e30349d80ef076f34eef7172bf0f0e8ad07a00e6fae4f7aab8a6d57f07` |
| Installed worker workload_service.py SHA-256 | `f9cd38791fac1ed5254aac7bbb170a4a395d289712dd8468ac8a70c538b8ca91` |
| Denial fixture daemon_image | `sha256:98175203ef6f7a6147c3edbff4f2606d2707b413a61b45fed021004ddbf0ebd1` |
| Denial fixture daemon_version | `29.8.2` |
| Denial fixture daemon_storage_driver | `overlay2` |
| Denial fixture go_version | `go version go1.27.3 linux/amd64` |
| Denial fixture plugin_source_sha256 | `086f2ddbf7d081a9e18e2d8e7d9abc5cd9dccd2b47d09aa5b67b2dc231f780c4` |
| Denial fixture plugin_binary_sha256 | `923dbc7fe663de0a65a3ee53dff51cb5b38c8a3f7d6f5c1ced5172bb5a725e05` |
| Denial fixture registration_sha256 | `9488961deed368a4e8dacbe3a717ecc01d65edb887f266dd4cde4345486981dd` |
| Denial fixture control_sha256 | `c5516acb6a02eacddb8f8a304223b58752c0c043b251056d5c58ff5178e7bb0c` |

| Case | Result | Seconds | Private evidence SHA-256 |
|---|---|---:|---|
| `control` | Passed; independent cleanup confirmed | 13.540 | `05b511ae2af9e4077f646a6ee119943a9751841282ce4fb8f39746058ce386b8` |
| `gateway-pre_admission` | Passed; independent cleanup confirmed | 20.267 | `a9c0e91e578803fb6c4206ea858cc84792383cae8e1b07eeef6ad12529f6b638` |
| `gateway-active` | Passed; independent cleanup confirmed | 21.383 | `6eeba45787d66dae03e20165966f6b6ae8c6217032a0451d4c20f54e13fe8554` |
| `gateway-response` | Passed; independent cleanup confirmed | 19.950 | `06d0c88b8767a193af186758fb218de2d01ee5b717d4dca62367cc7908be384d` |
| `gateway-cleanup` | Passed; independent cleanup confirmed | 20.544 | `8dddc9587e3a770f698b6719cd3d44531672bf11d4ff727e604bc8fa0b27e242` |
| `client-pre_admission` | Passed; independent cleanup confirmed | 17.351 | `ff9b7602ad143ea69cd36a7b1010516b1371063875e6c8048d93eaaacc3a2520` |
| `client-active` | Passed; independent cleanup confirmed | 19.982 | `1914f83ff789ae16e2bb519c8d1fd119584b93f91c4504150d0bff1229e8c799` |
| `client-response` | Passed; independent cleanup confirmed | 20.948 | `a7a577543dc549f9cbc55a907be37fe929724a62b16128b6ea09c77705424b30` |
| `client-cleanup` | Passed; independent cleanup confirmed | 20.956 | `0c5b00a58f8e2328d5f70f4f34844732005cde34a93e2e914db299301a29d523` |
| `worker-pre_admission` | Passed; independent cleanup confirmed | 22.394 | `b219fdb802aab7bd860e1aa3b74c5922d1e7936ad09808400a4f7ad2a19a2783` |
| `worker-active` | Passed; independent cleanup confirmed | 23.066 | `02e75a055528942fd8c4d6d8d3243734fed419cc5d53dfb316925e7c996ee62c` |
| `worker-response` | Passed; independent cleanup confirmed | 26.200 | `ed9b3d185b28e3312306a622ee096368386706872c594422f7a76167a4687971` |
| `worker-cleanup` | Passed; independent cleanup confirmed | 25.869 | `5f5253bab88ef8e19e0b5fe7f66be66a4901e1c7da04a18e570cb3ef687c5fec` |
| `worker-unavailable` | Passed; independent cleanup confirmed | 24.033 | `60ddde5a40f87cd9a2847d45feed5c48a26cf24a25c3b7d88eb07e7a12dbb3f6` |
| `worker-denied` | Passed; independent cleanup confirmed | 26.932 | `8c5abad4a61a0c9937cb96433fabc461adc238ee9a95d5bf2fc296552e7e70e6` |

Complete installed Python inventories are compared below. Matching version strings do not imply byte-identical environments: the recovery runtime and worker identities above retain their separate evidence.

| Distribution | Recovery | Model |
|---|---|---|
| PyJWT | `2.15.1` | `2.15.1` |
| PyYAML | `6.0.3` | `6.0.3` |
| agent-framework-core | `1.24.0` | `1.24.0` |
| annotated-types | `0.8.0` | `0.8.0` |
| anyio | `4.16.0` | `4.16.0` |
| attrs | `26.1.0` | `26.1.0` |
| cffi | `2.1.1` | `2.1.1` |
| click | `8.5.1` | `8.5.1` |
| cryptography | `50.0.2` | `50.0.2` |
| h11 | `0.16.0` | `0.16.0` |
| httpcore2 | `2.16.0` | `2.16.0` |
| httpx2 | `2.16.0` | `2.16.0` |
| idna | `3.20` | `3.20` |
| jsonschema | `4.26.0` | `4.26.0` |
| jsonschema-specifications | `2025.9.1` | `2025.9.1` |
| maf-sandbox | `0.53.1` | `0.53.1` |
| maf-sandbox-bicep | `0.25.1` | `0.25.1` |
| maf-sandbox-docker | `0.30.6` | `0.30.6` |
| maf-sandbox-mcp | `0.3.1` | `0.3.1` |
| mcp | `2.2.0` | `2.2.0` |
| mcp-types | `2.2.0` | `2.2.0` |
| msgspec | `0.22.0` | `0.22.0` |
| opentelemetry-api | `1.45.2` | `1.45.2` |
| pycparser | `3.12` | `3.12` |
| pydantic | `2.14.3` | `2.14.3` |
| pydantic_core | `2.50.4` | `2.50.4` |
| python-dotenv | `1.2.4` | `1.2.4` |
| python-multipart | `0.0.33` | `0.0.33` |
| referencing | `0.37.0` | `0.37.0` |
| regex | `2026.11.7` | `2026.11.7` |
| rpds-py | `2026.9.1` | `2026.9.1` |
| sse-starlette | `3.7.0` | `3.7.0` |
| starlette | `1.7.0` | `1.7.0` |
| truststore | `0.10.5` | `0.10.5` |
| typing-inspection | `0.4.5` | `0.4.5` |
| typing_extensions | `4.16.0` | `4.16.0` |
| uvicorn | `0.54.0` | `0.54.0` |

This accepts the selected published candidate for the recorded Linux deterministic recovery profile and separately observed real-model Bicep path. It does not qualify model decisions after injected failures, actual daemon/host loss, escaped process trees, unattended watchdogs, newer package sets or production. Historical campaigns remain unchanged; the failed initial recovery run is not counted toward acceptance. Only a workflow pin assertion and documentation follow the final recovery source.

## Numbered published sample smoke (2026-11-11)

[#2657](https://github.com/sokolaidev/maf-extensions/issues/2657) adds [sample 24](../../../samples/24_openclaw_bicep/), a numbered launcher that downloads and verifies the published worker, pulls the pinned compiler image, and calls the existing Gateway harness in the same process. The worker installs into a private environment from its wheel and published dependencies; no worker is built from the checkout. The launcher uses only standard-library dependencies and the canonical sample scaffold. Keep the full checkout for the shared qualification harness.

[GitHub-hosted run 43108932108, attempt 1](https://github.com/sokolaidev/maf-extensions/actions/runs/43108932108) passed at `f3ba1f3d2333ffd80736f53574164c7f7feff3fd` through the numbered entry point. The collector returned `qualified: true` for `published-smoke-v1`: one invalid result and one valid result, one call each, confirmed per-call cleanup, stopped service processes, a released owner lock and independently observed zero owned containers. The provider was deterministic (`actual_model: false`); no model account or inference was used. Retained Markdown SHA-256: `6e2bcac0e955d020d8c74d6a263ffe662994ef309d9ebe3311754b2538289db8`.

The host was Ubuntu image `20261101.360.1`, `Linux-7.0.0-1017-azure-x86_64-with-glibc2.39`, Docker `28.0.4` / API `1.48`, Node `v26.8.1`, `uv 0.12.5 (x86_64-unknown-linux-gnu)` and worker `Python 3.13.15`. The fixed principal versions and worker module hashes match the 2026-11-07 candidate. Transitive resolution changed `regex` from `2026.11.7` to `2026.11.9`; the full installed inventory below records this smoke candidate rather than assuming a transitive lock.

| Identity | SHA-256 or immutable reference |
|---|---|
| Launcher | `423ad7e07f012ccd38359104e1c6cf4acfeb01e3023d4b052f4c4c8c1d5b91ca` |
| Shared harness | `bc8392eeb0158cca6dc08896f5be358cf3e75a657b8d8c07f04e13df58f39bd6` |
| Private report | `dfabd1e039bfa0180d3be844bf432ccb1195cc5a525a7af39144b3286b99a498` |
| Private tool evidence | `812e41eaa778b2ad0d545da6c6f22dee386586e596f8ee77e1e55e458603f892` |
| Compiler image ID | `sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3` |
| Compiler registry reference | `ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e` |
| Published worker wheel | `36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1` |
| Installed worker __init__.py | `6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430` |
| Installed worker server.py | `c69866ad7b3d35d7dc4fd1373493ccd404a1153101af45f72d7a6dcc1a31a89b` |
| Installed worker workload_http.py | `6d0047e30349d80ef076f34eef7172bf0f0e8ad07a00e6fae4f7aab8a6d57f07` |
| Installed worker workload_service.py | `f9cd38791fac1ed5254aac7bbb170a4a395d289712dd8468ac8a70c538b8ca91` |
| invalid submitted source | `91285d8d03f8c76ee86fddeab9f039132ebc75ddcc0f5dbd3a0f5e4bd7b4b0cf` |
| valid submitted source | `25a645af6181b25dc4727c19663a910c8c45d8ca84bf4db34548c16c11c301c7` |
| Compiler configuration | `d3f160d081dcf48e41f0f0cdf006595b380402ac9730f3ee920738ba616d87e1` |

| Installed distribution | Version |
|---|---|
| PyJWT | `2.15.1` |
| PyYAML | `6.0.3` |
| agent-framework-core | `1.24.0` |
| annotated-types | `0.8.0` |
| anyio | `4.16.0` |
| attrs | `26.1.0` |
| cffi | `2.1.1` |
| click | `8.5.1` |
| cryptography | `50.0.2` |
| h11 | `0.16.0` |
| httpcore2 | `2.16.0` |
| httpx2 | `2.16.0` |
| idna | `3.20` |
| jsonschema | `4.26.0` |
| jsonschema-specifications | `2025.9.1` |
| maf-sandbox | `0.53.1` |
| maf-sandbox-bicep | `0.25.1` |
| maf-sandbox-docker | `0.30.6` |
| maf-sandbox-mcp | `0.3.1` |
| mcp | `2.2.0` |
| mcp-types | `2.2.0` |
| msgspec | `0.22.0` |
| opentelemetry-api | `1.45.2` |
| pycparser | `3.12` |
| pydantic | `2.14.3` |
| pydantic_core | `2.50.4` |
| python-dotenv | `1.2.4` |
| python-multipart | `0.0.33` |
| referencing | `0.37.0` |
| regex | `2026.11.9` |
| rpds-py | `2026.9.1` |
| sse-starlette | `3.7.0` |
| starlette | `1.7.0` |
| truststore | `0.10.5` |
| typing-inspection | `0.4.5` |
| typing_extensions | `4.16.0` |
| uvicorn | `0.54.0` |

The deterministic published profile now runs on main pushes, the daily Docker-live schedule and ordinary manual dispatches; explicit model and owner-loss selections retain their separate opt-in jobs. The retained run proves the new entry point on this hosted candidate. Optional model mode is documented and its routing is tested offline, but was not rerun through sample 24. The fifteen-case recovery campaign was not rerun against this transitive resolution. Production operation, other hosts/models, unattended recovery and actual daemon/host loss remain unqualified. Only bounded Markdown is retained; private state and JSON reports stay outside the checkout.

## Newer Gateway Docker assessment (2026-11-27)

[#3005](https://github.com/sokolaidev/maf-extensions/issues/3005) continues the Docker workstream while #2104 waits upstream. At the start of this assessment, the numbered sample remained on OpenClaw 2026.9.7. This assessment selects npm `openclaw@2026.11.10` and holds the published worker, principal Python package pins and compiler image constant; transitive Python resolution is recorded rather than assumed identical. It does not add workload tools, credential delegation or a full sandbox backend.

### Candidate and compatibility findings

The [2026.11.10 release](https://github.com/openclaw/openclaw/releases/tag/v2026.11.10) declares Node `>=24.16.0 <25 || >=26.1.0`; the existing Node 26.8.1 runner satisfies that range. The exact npm tarball is `https://registry.npmjs.org/openclaw/-/openclaw-2026.11.10.tgz`, with integrity `sha512-/FKDjxY1ZdUSXHx1a9b4EUpPRZywM3uv4181g22XImJfp/5+h+fFUZ7B7HthNrdYzq//05zH0Yf7mefzIlWFaQ==`. Installation keeps the sample's existing `--ignore-scripts` followed by the explicit package-local postinstall. Installed package metadata and the npm lock entry are checked separately from the registry selection.

The assessment identified four fixture/configuration differences:

1. The new Gateway refuses the sample's `agents.defaults.heartbeat` key. Its [heartbeat migration documentation](https://github.com/openclaw/openclaw/blob/v2026.11.10/docs/gateway/heartbeat.md) moves heartbeat to automation jobs. This sample starts with fresh private state, so the candidate removes that obsolete setting; it does not migrate an operator's existing jobs or configuration.
2. The Gateway appends a user-role runtime-context envelope to the model request. Choosing the last user message therefore loses the sample turn marker, and checking only the last message's role misses the preceding tool result. The [runtime-context producer](https://github.com/openclaw/openclaw/blob/v2026.11.10/src/agents/embedded-agent-runner/run/runtime-context-prompt.ts) and [envelope definition](https://github.com/openclaw/openclaw/blob/v2026.11.10/packages/llm-core/src/types.ts) establish the selected version's shape. The provider now excludes that exact closed envelope from its fixture accounting view. It preserves the original messages when forwarding to a real model, refuses malformed envelopes or envelopes containing a sample turn marker, and still refuses ordinary unmarked user requests. This is accounting for the sample's owned prompts, not authentication of message provenance.

3. The model-facing dispatcher is now `dispatch_action`, documented in the tagged [Tool Search contract](https://github.com/openclaw/openclaw/blob/v2026.11.10/docs/tools/tool-search.md). A diagnostic run observed it in the offered tools and returned assistant history; the old observer recognized only `tool_call` and therefore recorded no Bicep result. The fixture now selects the advertised dispatcher and observes both names, while keeping the exact tool identity, source/config/image digests, verdict and cleanup requirements unchanged.

4. `dispatch_action` no longer repeats the target's `details` in model-facing text. Its content still contains the structured JSON projected by [the MCP result adapter](https://github.com/openclaw/openclaw/blob/v2026.11.10/src/agents/mcp-content.ts). The checker reads that exact `structuredContent:` block when `details` is absent; malformed JSON, prose and non-object payloads are refused. If `details` is present it remains authoritative and cannot be bypassed with a different content block. All existing source, compiler, completion, verdict and cleanup predicates still apply.

| Attempt | Observed outcome |
|---|---|
| [Main baseline](https://github.com/sokolaidev/maf-extensions/actions/runs/45913393206), `4b5c2efc9c5c6eea3ae6594bfc6d21269378d20f` | OpenClaw 2026.9.7 passed the existing deterministic invalid/valid Docker sample and independent cleanup collector. |
| [Version-only candidate](#retired-temporary-workflow-evidence-2026-12-06), `4ab5007bc883e74b0953b6947e437adcf28bfb65` | Startup failed; no tool result. A subsequent bounded diagnostic run identified the rejected heartbeat key. Cleanup stopped the owned processes and independently found zero owned containers. |
| [Fresh-state config correction](#retired-temporary-workflow-evidence-2026-12-06), `7b8b0141e9b63d725d2a6694e8298d85b5cecf12` | Gateway started, but the first turn failed. Subsequent bounded provider diagnostics identified seven missing-turn errors and zero calls/results; message-shape inspection identified the extra user-role context. Cleanup remained confirmed. |

[Dispatcher diagnostic run 45922929686](#retired-temporary-workflow-evidence-2026-12-06) observed the offered `dispatch_action`, `tool_describe` and `tool_search` names and a returned `dispatch_action` call. [Run 45923298765](#retired-temporary-workflow-evidence-2026-12-06) then recorded a Bicep result but refused it with `KeyError`; [bounded projection inspection](#retired-temporary-workflow-evidence-2026-12-06) confirmed a `{tool, result: {content}}` envelope without `details`. These failed candidates are not counted as acceptance.

The diagnostic reports expose fixed error categories, message roles and marker presence, not prompts, responses, tokens or private logs. Initial proof-job setup failures (missing PyYAML, an unbounded Ruff install and formatting) are not candidate acceptance runs. The final proof uses the repository's Ruff range and the required test dependencies. A shallow-checkout error also prevented the first comparison/gate jobs from restoring the baseline; the corrected jobs fetch that commit explicitly.


### Hosted identities and retained observations

The [2026.9.7 comparison job](#retired-temporary-workflow-evidence-2026-12-06) and [2026.11.10 candidate job](#retired-temporary-workflow-evidence-2026-12-06) both passed `published-smoke-v1` at proof source `25e662917a7ea2d4f34fe7bb54527a343c00042a`. Each produced an invalid result then a valid result, one call per turn, expected source/config/image identities and confirmed per-call cleanup. Both stopped the owned processes, released the owner lock and independently observed zero owned containers, with zero cleanup errors. The provider was deterministic; no external model was used. Each focused run passed 86 tests with two Windows-only skips, lint and formatting.

The comparison restores the unchanged 2026.9.7 harness before execution. Both jobs use the same final provider, evidence checker and tests. The 2026.11.10 candidate alone changes the Gateway version and removes the retired heartbeat setting. Only the shared compatibility changes and this record enter the delivery branch.

Both jobs used Ubuntu runner image `20261122.23.1`, `Linux-7.0.0-1020-azure-x86_64-with-glibc2.39`, Docker `28.0.4` / API `1.48`, Node `v26.8.1`, `uv 0.12.5 (x86_64-unknown-linux-gnu)` and worker `Python 3.13.15`. The installed npm candidate lock SHA-256 was `6dde493346e165673622de3aba63a65058e9f5ab6889aa8f7f3afa6b137c1191`; its package version, resolved URL and integrity matched the registry selection.

| Identity | 2026.9.7 comparison | 2026.11.10 candidate |
|---|---|---|
| Shared harness SHA-256 | `bc8392eeb0158cca6dc08896f5be358cf3e75a657b8d8c07f04e13df58f39bd6` | `270b1e6edae08bd322e17ae14d43f3851095e56eb82266fa643048073d8ece26` |
| Private report SHA-256 | `9f898fef5797410a1d5765ad9247a1a058504c7d65882619a6ea6a51bd63a683` | `caef47c623c3a6acf480b9c165e2184806dd1728756276ad6888feb75bffdf27` |
| Private tool evidence SHA-256 | `74d2c97eba493875af5200bb318f13db1eb5888dae64f30310dae51aeba52ec0` | `e59944452dc84434a47e21f6b0162858859f77c654d3b8c7a40bfb4fdaf90138` |
| Compiler image ID | `sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3` | `sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3` |
| Published worker wheel SHA-256 | `36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1` | Same |
| Launcher SHA-256 | `423ad7e07f012ccd38359104e1c6cf4acfeb01e3023d4b052f4c4c8c1d5b91ca` | Same |

The compiler registry reference remains `ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e`. Installed worker module hashes match the numbered published-sample receipt above. Both jobs resolved the following complete Python inventory; matching versions are not a claim that the whole environments are byte-identical.

| Installed distribution | Version |
|---|---|
| PyJWT | `2.15.1` |
| PyYAML | `6.0.4` |
| agent-framework-core | `1.24.0` |
| annotated-types | `0.8.0` |
| anyio | `4.16.0` |
| attrs | `26.1.0` |
| cffi | `2.1.1` |
| click | `8.5.1` |
| cryptography | `50.0.2` |
| h11 | `0.16.0` |
| httpcore2 | `2.16.2` |
| httpx2 | `2.16.2` |
| idna | `3.20` |
| jsonschema | `4.26.0` |
| jsonschema-specifications | `2025.9.1` |
| maf-sandbox | `0.53.1` |
| maf-sandbox-bicep | `0.25.1` |
| maf-sandbox-docker | `0.30.6` |
| maf-sandbox-mcp | `0.3.1` |
| mcp | `2.2.0` |
| mcp-types | `2.2.0` |
| msgspec | `0.22.0` |
| opentelemetry-api | `1.45.2` |
| pycparser | `3.12` |
| pydantic | `2.14.4` |
| pydantic_core | `2.50.5` |
| python-dotenv | `1.2.4` |
| python-multipart | `0.0.34` |
| referencing | `0.37.0` |
| regex | `2026.11.25` |
| rpds-py | `2026.9.1` |
| sse-starlette | `3.7.1` |
| starlette | `1.7.0` |
| truststore | `0.10.5` |
| typing-inspection | `0.4.5` |
| typing_extensions | `4.16.0` |
| uvicorn | `0.54.0` |

Only bounded Markdown artifacts are retained by the proof workflow. Private state, reports and logs remain in the runner's temporary directory. The proof workflow and diagnostic edits are excluded from the delivery branch.

### Reproduction and promotion boundary

Use the numbered [sample 24](../../../samples/24_openclaw_bicep/README.md) on a native Linux Docker host with the fixture fix in this change. In a disposable checkout only, set `OPENCLAW = "2026.11.10"` in the shared harness and remove `"heartbeat": {"every": "0m"}` from its fresh Gateway configuration. Invoke the normal deterministic numbered sample with an output directory outside the checkout, then run `scripts/report_openclaw_hosted.py --published` with the same runner environment. The proof commit and run above retain the exact temporary candidate configuration; that workflow and the version/config changes are not part of the default sample.

At this assessment's completion, [follow-up #3009](https://github.com/sokolaidev/maf-extensions/issues/3009) owned the separate 2026.11.10 real-model run and bounded owner-loss campaign, with the default held at 2026.9.7. The [subsequent qualification below](#newer-gateway-model-and-recovery-qualification-2026-11-27) records their outcomes and promotion. Historical model/recovery acceptance does not transfer across this Gateway change or new transitive resolutions. No native MXC behavior, unattended operation, daemon/host loss, prompt-injection resistance or production support is established here.

## Newer Gateway model and recovery qualification (2026-11-27)

[#3009](https://github.com/sokolaidev/maf-extensions/issues/3009) evaluates OpenClaw 2026.11.10 with the published worker 0.3.1, the six principal Python pins and immutable compiler from the assessment above. Fresh Gateway configuration omits the retired heartbeat setting. The model and recovery profiles remain separate; neither proves a model retry after an injected fault.

### Fresh baseline and real-model execution

[Run 46016688274](#retired-temporary-workflow-evidence-2026-12-06), attempt 1, passed both the numbered deterministic sample and the real-model profile at source `0865a6e4c2b557056ef9f72a59db96ab2d1022db`. Each produced the expected invalid then valid Bicep result, one call per turn, matching source/configuration/compiler identities, confirmed per-call cleanup, stopped service processes, a released owner lock and independently observed zero owned containers.

The model profile used the existing live-verify Azure OpenAI configuration with reasoning disabled. It forwarded all six requests, observed two Bicep results through canonical identifiers, recorded two `dispatch_action` calls and two `tool_describe` calls, and reported no provider errors. Endpoint and model identities are hashed; credentials, prompts and responses are not published.

Both runs used Ubuntu image `20261122.23.1`, `Linux-7.0.0-1020-azure-x86_64-with-glibc2.39`, Docker `28.0.4` / API `1.48`, Node `v26.8.1`, `uv 0.12.5 (x86_64-unknown-linux-gnu)` and worker `Python 3.13.15`. The complete 37-distribution inventory and four installed worker hashes exactly match the newer Gateway assessment above; matching versions are not a claim of byte-identical full environments.

| Identity | SHA-256 |
|---|---|
| Shared harness | `270b1e6edae08bd322e17ae14d43f3851095e56eb82266fa643048073d8ece26` |
| Deterministic report | `caef47c623c3a6acf480b9c165e2184806dd1728756276ad6888feb75bffdf27` |
| Deterministic tool evidence | `b901cb847aa3c9167ff610e0dccad819086bebbe68595812d60089d1bcf51259` |
| Model report | `747c79bec49a07c2e530205ef72d43bf335a5bfdc10df6dec5e8438adf5a3b4d` |
| Model tool evidence | `33c4dd7378cece8eb8d471e02f6fc15a53964a60ce14ab0ef91a88e6dd2811cf` |
| Model endpoint | `308241e7111832947f4614c87b2bb7f8a135c63fbac6cf5fce09ffa744c635de` |
| Requested model | `9a7e60cd1c7bb9d5493832103af02aca05272564b29e49852a9a0b5d8d96ec2c` |
| Returned model | `b8be814ffed8fd2f3fc7c660d5f2038c33c02a1d0ed3a6a31e542bb97c23813a` |

### Recovery preparation and rejected attempts

The first recovery attempt in run 46016688274 passed its fresh deterministic baseline but stopped in the control case with `parent_failure: FileNotFoundError`, unconfirmed independent cleanup and an incomplete case inventory. The bounded report does not establish recovery or complete case cleanup. Its installed npm lock SHA-256 was `6dde493346e165673622de3aba63a65058e9f5ab6889aa8f7f3afa6b137c1191`, and its published worker, transitive inventory and compiler identities matched the model run.

The recovery campaign has its own deterministic provider and projection checker. Those fixtures now recognize the closed runtime-context envelope, select the advertised dispatcher and accept the exact structured-text projection when details are absent. Present details remain authoritative, and source, configuration, image, completion, verdict and cleanup checks remain mandatory. The earlier model sample bytes and published wheel are unchanged by these fixture corrections.

Proof setup attempts 46017169529 and 46017360910 did not execute a recovery campaign: focused pytest first lacked the fixture import path, then a job-wide import-path setting disrupted type resolution. The corrected workflow scopes that setting to pytest. These setup failures are not candidate acceptance evidence.

### Accepted recovery campaign and promotion

[Run 46017844621](#retired-temporary-workflow-evidence-2026-12-06), attempt 1, passed a fresh installed baseline and all fifteen Linux v5 cases at source `95bd9fb24f9fa24bb7d9c33d0379c1645c5fd7dc`. Independent collection returned `qualified: true` for campaign `de5f1433d834493197fca4a98c75a518`. Every case confirmed cleanup without emergency removal, preserved the unrelated-owner sentinel until its explicit teardown, and passed the unchanged fault-specific evaluator. Case execution total was 452.686 seconds, excluding setup and collection.

The recovery candidate matches the model run's complete Python distribution inventory, installed worker module hashes, published wheel, Gateway version and compiler/configuration identities. Its fresh runtime inventory contains 45908 files and remained unchanged through the campaign. The qualification-source difference from the model run is confined to recovery fixtures and their version assertion; the shared model harness and provider bytes are unchanged.

| Recovery identity | SHA-256 |
|---|---|
| Runner source fingerprint | `d2328971d140dfd302c31827fe0efc17b498c58db98610492ba2d60575e07181` |
| Installed runtime fingerprint | `d84bf418f4b950f804939b44710da0ff391a4b9520fb179e851c80026d3f67f0` |
| npm lock | `6dde493346e165673622de3aba63a65058e9f5ab6889aa8f7f3afa6b137c1191` |
| Baseline report | `caef47c623c3a6acf480b9c165e2184806dd1728756276ad6888feb75bffdf27` |
| Baseline tool evidence | `067356df57b5f64aa7cf281653401ca61b2fd3b4424de642a8612f12d22c2f64` |
| Retained Markdown artifact ZIP | `ce2262b50dd58c889bd531bfa063faf15836539748e7c468276130f762db91b4` |

| Case | Seconds | Independent result |
|---|---:|---|
| `control` | 19.050 | Passed; cleanup confirmed |
| `gateway-pre_admission` | 28.628 | Passed; cleanup confirmed |
| `gateway-active` | 30.298 | Passed; cleanup confirmed |
| `gateway-response` | 27.997 | Passed; cleanup confirmed |
| `gateway-cleanup` | 27.705 | Passed; cleanup confirmed |
| `client-pre_admission` | 23.855 | Passed; cleanup confirmed |
| `client-active` | 28.089 | Passed; cleanup confirmed |
| `client-response` | 29.037 | Passed; cleanup confirmed |
| `client-cleanup` | 28.823 | Passed; cleanup confirmed |
| `worker-pre_admission` | 32.018 | Passed; cleanup confirmed |
| `worker-active` | 33.410 | Passed; cleanup confirmed |
| `worker-response` | 37.458 | Passed; cleanup confirmed |
| `worker-cleanup` | 35.733 | Passed; cleanup confirmed |
| `worker-unavailable` | 33.924 | Passed; cleanup confirmed |
| `worker-denied` | 36.659 | Passed; cleanup confirmed |

The removal-denied case used the existing private TLS daemon image `sha256:98175203ef6f7a6147c3edbff4f2606d2707b413a61b45fed021004ddbf0ebd1`, Docker `29.8.2` with `overlay2`, and `go version go1.27.3 linux/amd64`. The daemon remained unchanged. Its authorization-plugin source SHA-256 is `086f2ddbf7d081a9e18e2d8e7d9abc5cd9dccd2b47d09aa5b67b2dc231f780c4` and compiled binary SHA-256 is `923dbc7fe663de0a65a3ee53dff51cb5b38c8a3f7d6f5c1ced5172bb5a725e05`. The unavailable case still covers loss of the replacement worker's Docker connection; neither case establishes actual host or daemon loss.

These selected hosted results support promoting the shared sample and Linux recovery assertion to 2026.11.10. The numbered sample inherits that pin. Historical Windows conformance, credential delegation, native MXC, additional workload tools, model retries after faults, unattended recovery and production operation gain no new qualification. Only bounded Markdown artifacts are retained; private JSON, logs, tokens and sessions remain outside the checkout. Temporary proof workflows are excluded from the delivery.

## Real-model worker restart 2026-11-28

[#3024](https://github.com/sokolaidev/maf-extensions/issues/3024) combines the real-model path with one controlled pre-admission worker outage. The harness stops the installed worker after observing the model's first Bicep selection but before releasing that response to Gateway. It restarts only after receiving Gateway's explicit failed tool result, then forwards that unchanged result to the model. The original prompt, Gateway process and user session remain unchanged. A same-turn retry must use the identical source; the second turn still repairs and validates the greeting declaration.

The attempt budget is one failed Bicep selection followed by exactly one invalid execution and one valid repair. Separate Docker create/destroy observations must account for two distinct containers created after restart readiness, with no extra execution and no retained owned resources. Missing failure/retry evidence, source changes, duplicate identities, exceeded attempts or incomplete cleanup refuse acceptance. The provider's ordinary 32-request/4,096-token limits and hosted 18-minute sample deadline remain in force.

The worker is restarted by the qualification harness. This profile does not cover active-compiler termination, ambiguous-result replay, automatic supervision, host or daemon loss, other providers/models or production operation. Existing deterministic actor-loss evidence remains separate. Worker 0.3.1, the principal dependency pins and compiler image remain unchanged; no additional workload tool or MXC work is included.

### Development attempt

[Run 46082045619](https://github.com/sokolaidev/maf-extensions/actions/runs/46082045619), attempt 1, at proof source `c94f2b24243dce49c36eeb6dcd032872d0104da6`, stopped the worker but did not restart it. The relay compared the emitted model call ID directly with Gateway's replay ID. The pinned custom-provider [transport policy](https://github.com/openclaw/openclaw/blob/v2026.11.10/src/agents/transcript-policy.ts) selects strict normalization; [the implementation](https://github.com/openclaw/openclaw/blob/v2026.11.10/src/agents/tool-call-id.ts) removes non-alphanumeric characters and limits the resulting ID to 40 characters. The failed tool result was therefore recorded by the ordinary provider path rather than joined to the injected fault.

The report retained three completed model responses, one Bicep result and only the worker-stopped event. It refused qualification in the invalid turn. Processes stopped, the owner lock was released, no owned containers remained in the independent inventory, and cleanup reported no errors. This is not evidence of recovery or of model behavior after a successful restart. The corrected harness applies the pinned normalization and refuses replay-ID collisions. Its next qualification remains separate.

### Observed real-model outcome

[Run 46082734330](https://github.com/sokolaidev/maf-extensions/actions/runs/46082734330), attempt 1, used proof source `542d30519abd68974fa84b1103852d50755bc6ef`. It reached the intended fault and restart: the installed worker exited after the injected SIGKILL; its process group was absent; Gateway presented the failed tool result; the replacement worker passed readiness with the same persistent owner; and the original Gateway process remained alive. The relay forwarded the unchanged failure after readiness. The model then ended the turn without selecting another Bicep call.

The observed sequence was `worker_stopped → failure_observed → worker_ready`, with no `retry_selected`. Three model requests/responses completed without provider errors, comprising one tool description, one Bicep dispatch and the response after that failed dispatch. No successful Bicep result was observed and the repair turn was not started. The sample returned `passed: false` at `invalid-turn` with `missing-tool-result`; the independent collector returned `qualified: false`. Missing Docker execution-event evidence was also retained as a collection failure, not replaced by an inferred zero-execution result.

Final cleanup confirmed stopped processes, released owner lock, empty owned scope and zero cleanup errors. The separate Docker inventory also found zero owned containers. This establishes the controlled stop/failure/restart sequence and the absence of a same-turn model retry in this attempt. It does not qualify successful model recovery, a universal model policy, or the two-execution acceptance path.

The measured host was Ubuntu 24.04 image `20261122.23.1`, Docker `28.0.4`, Node `v26.8.1`, uv 0.12.5 and Python 3.13.15. OpenClaw remained 2026.11.10 with the verified published worker 0.3.1 and principal dependency pins. The model profile still used `reasoning_effort: none`, at most 32 provider requests and 4,096 completion tokens per request. The bounded Markdown artifact retains complete runtime details; its ZIP SHA-256 is `44921675f76a7419cd48600dfc4c09d2de2c5641ce90150e729e122b2337ed3f`.

| Evidence identity | SHA-256 |
|---|---|
| Private report | `2100378292a8b9c810ed05ed0ae23202d39f434dc7e33562663cddc517c4258c` |
| Tool evidence | `undefined` |
| Published worker wheel | `36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1` |
| Compiler image ID | `fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3` |
| Model endpoint | `308241e7111832947f4614c87b2bb7f8a135c63fbac6cf5fce09ffa744c635de` |
| Requested model | `9a7e60cd1c7bb9d5493832103af02aca05272564b29e49852a9a0b5d8d96ec2c` |
| Returned model | `b8be814ffed8fd2f3fc7c660d5f2038c33c02a1d0ed3a6a31e542bb97c23813a` |
| Harness `_evidence.py` | `c62290ec1f79a61c7e404d566dc8d38fcfc7b756e5346118049978007a28eb1f` |
| Harness `_provider.py` | `474aec69ab9a5c6cd93734c528502f734d9dc22f89f050375639d68e08fb2020` |
| Harness `_windows_job.py` | `92253337af3796e41b45e53a4b7221de973e6e6365b7bdef505f746487a30c3e` |
| Harness `_worker_restart.py` | `e96822aab03d725e344959c3daff078526efb9dbe54872781e6ebd33ed46aeec` |
| Harness `agent.py` | `37624eb74e045f5ba353f3f1294e6dfb53bf408a25e76a5fda2d305d63b18af0` |

The complete installed distribution inventory was:

| Distribution | Version |
|---|---|
| `PyJWT` | `2.15.1` |
| `PyYAML` | `6.0.4` |
| `agent-framework-core` | `1.24.0` |
| `annotated-types` | `0.8.0` |
| `anyio` | `4.16.0` |
| `attrs` | `26.1.0` |
| `cffi` | `2.1.1` |
| `click` | `8.5.1` |
| `cryptography` | `50.0.2` |
| `h11` | `0.16.0` |
| `httpcore2` | `2.16.2` |
| `httpx2` | `2.16.2` |
| `idna` | `3.20` |
| `jsonschema` | `4.26.0` |
| `jsonschema-specifications` | `2025.9.1` |
| `maf-sandbox` | `0.53.1` |
| `maf-sandbox-bicep` | `0.25.1` |
| `maf-sandbox-docker` | `0.30.6` |
| `maf-sandbox-mcp` | `0.3.1` |
| `mcp` | `2.2.0` |
| `mcp-types` | `2.2.0` |
| `msgspec` | `0.22.0` |
| `opentelemetry-api` | `1.45.2` |
| `pycparser` | `3.12` |
| `pydantic` | `2.14.4` |
| `pydantic_core` | `2.50.5` |
| `python-dotenv` | `1.2.4` |
| `python-multipart` | `0.0.34` |
| `referencing` | `0.37.0` |
| `regex` | `2026.11.25` |
| `rpds-py` | `2026.9.1` |
| `sse-starlette` | `3.7.1` |
| `starlette` | `1.7.0` |
| `truststore` | `0.10.5` |
| `typing-inspection` | `0.4.5` |
| `typing_extensions` | `4.16.0` |
| `uvicorn` | `0.54.0` |

### Disposition

The opt-in harness is delivered as a repeatable qualification attempt with strict success predicates. [#3024](https://github.com/sokolaidev/maf-extensions/issues/3024) remains open because successful retry/repair qualification is unmet. A worker restart alone is insufficient evidence of model recovery. The next proposed experiment is an explicit operator resume in the same Gateway session after the observed failure and confirmed restart, with its extra user turn recorded as part of the profile. That would test supervised recovery rather than silently changing this same-turn criterion. No such resume was executed here.

Only bounded Markdown evidence is retained publicly. Raw model messages, source-bearing private records, runtime JSON, credentials and Gateway state remain outside the checkout. The earlier no-fault real-model and deterministic fifteen-case recovery qualifications are unchanged.

## Retired temporary workflow evidence (2026-12-06)

The seven temporary workflows below are retired after their evidence was transcribed into this research record. Their source files were already absent from `main` and their temporary branches had been removed. The run IDs identify historical executions; their logs and artifacts are intentionally deleted, so they are not durable evidence links. This is a condensed record of inspected run metadata, job steps and logs, not a byte-for-byte log archive. The qualification sections above retain the accepted environments, package inventories, report hashes, measured outcomes and failed acceptance boundaries.

The maintained `docker-live.yml` and `openclaw-mxc.yml` workflows, generic MXC workflows, and runs outside this inventory are not retired by this cleanup. In particular, restart-model runs `46082045619` and `46082734330` remain outside the deletion scope. Deleting the temporary runs does not turn the negative same-turn retry result into an acceptance or close #3024.

### Workflow inventory

| Workflow | ID | Former filename under `.github/workflows/` | Runs |
| --- | --- | --- | --- |
| OpenClaw 3005 candidate proof | 432223003 | `temporary-openclaw-3005.yml` | 19 |
| OpenClaw 3009 complete gate | 432858508 | `openclaw-3009-final.yml` | 1 |
| OpenClaw 3009 documentation | 432855205 | `openclaw-3009-docs.yml` | 1 |
| OpenClaw 3009 gate | 432837869 | `openclaw-3009-gate.yml` | 1 |
| OpenClaw 3009 qualification | 432832400 | `openclaw-3009-proof.yml` | 4 |
| OpenClaw restart complete gate | 433243857 | `openclaw-restart-gate.yml` | 2 |
| OpenClaw review cleanup regression | 433297576 | `openclaw-review-proof.yml` | 2 |

### Run inventory

All 30 runs completed on attempt 1. Dates are UTC. The workflow head SHA identifies the proof orchestration commit; it is not necessarily the candidate checked out by a job. Explicit candidate exceptions and validation limits are recorded below. A successful diagnostic or administrative run is not a successful live qualification.

| Run ID | Workflow ID | Created (UTC) | Workflow head SHA | Overall result | Evidence and limits |
| --- | --- | --- | --- | --- | --- |
| 45919645274 | 432223003 | 2026-11-27T00:56:09Z | `4ab5007bc883e74b0953b6947e437adcf28bfb65` | failure | Version-only candidate rejected the retired heartbeat configuration key. |
| 45919937162 | 432223003 | 2026-11-27T00:59:24Z | `8fe594f1ed25e908db31857888eaf55f8247b654` | success | Diagnostic inspection only; no live acceptance. |
| 45920133557 | 432223003 | 2026-11-27T01:01:20Z | `b1bb2e13c93154c83c738068cff947b21e91447d` | failure | Candidate sample, collector and diagnostic classification failed. |
| 45920190637 | 432223003 | 2026-11-27T01:01:55Z | `3af52a9cee4b0cb3b21cd074dcbdb5709b943fc4` | failure | Candidate sample and collector failed. |
| 45920375668 | 432223003 | 2026-11-27T01:03:48Z | `7b8b0141e9b63d725d2a6694e8298d85b5cecf12` | failure | Configuration accepted; first turn failed with missing turn context. |
| 45920732930 | 432223003 | 2026-11-27T01:07:23Z | `e1ddd393314a0ab8e641b7adfd09767a40cf2d5d` | failure | Candidate sample and collector failed. |
| 45921061076 | 432223003 | 2026-11-27T01:10:43Z | `c723b6f7944d921abc1e870ede98836f99d29172` | failure | Candidate sample and collector failed. |
| 45921399465 | 432223003 | 2026-11-27T01:14:15Z | `6bc75c905fedca7ad589066180bb2609fe140949` | failure | Candidate sample and collector failed. |
| 45921953280 | 432223003 | 2026-11-27T01:19:57Z | `2c46451c22d6a19806a333fa284f8680d684e91e` | failure | Provider regression checks failed before live execution. |
| 45922149646 | 432223003 | 2026-11-27T01:21:55Z | `9e1711f40fbfe63d0b9f2fd4ac39d67411d89f77` | failure | Provider regression checks failed before live execution. |
| 45922489073 | 432223003 | 2026-11-27T01:25:26Z | `d5dfb717cc805ab143c794c032641544b59f19c2` | failure | Provider regression checks failed before live execution. |
| 45922672546 | 432223003 | 2026-11-27T01:27:24Z | `6c4257fb574b4797ec6d12aa49e1c5543cf32b4a` | failure | Baseline/gate source restoration failed; candidate sample and collector also failed. |
| 45922770666 | 432223003 | 2026-11-27T01:28:31Z | `5f5b1397550801a583540d73b583f47ffa0910b6` | success | Old 2026.9.7 baseline and repository gate passed; no new-candidate acceptance. |
| 45922929686 | 432223003 | 2026-11-27T01:30:18Z | `9bfb10cee816e6a1b00d6df2d4b38af5ad56b98b` | failure | Candidate failed; diagnostic identified dispatch_action. |
| 45923298765 | 432223003 | 2026-11-27T01:34:09Z | `893485341e2be2b8ed2aea37813d81da7d49bd94` | failure | Old baseline and gate passed; candidate projection lacked details (KeyError). |
| 45923599421 | 432223003 | 2026-11-27T01:37:17Z | `619a5d9e834fbc204819181ea4b00c6407d92de0` | failure | Candidate failed; bounded diagnostic confirmed content-only tool-result projection. |
| 45923801974 | 432223003 | 2026-11-27T01:39:27Z | `25e662917a7ea2d4f34fe7bb54527a343c00042a` | success | Both deterministic Gateway versions and repository gate passed; accepted comparison. |
| 45924205654 | 432223003 | 2026-11-27T01:43:33Z | `0cedcb31d31a15e99b89b25f362bf759752d181c` | success | Delivery checks: 86 passed, 2 skipped; lint, type, trackers and sample floors passed. |
| 45924584721 | 432223003 | 2026-11-27T01:47:32Z | `6ecae64bb62f451d9ed1f9ee56c1a86e8b768ddd` | success | Documentation tracker check: 458 checked. |
| 46016688274 | 432832400 | 2026-11-27T14:31:24Z | `0865a6e4c2b557056ef9f72a59db96ab2d1022db` | failure | Deterministic baseline and real model passed; owner-loss recovery failed. Overall failure. |
| 46017169529 | 432832400 | 2026-11-27T14:34:37Z | `b3f0a36612b3a52c2b30dae4fc0163c6244f2925` | failure | Checks failed on missing openclaw_sources import; native recovery skipped. |
| 46017360910 | 432832400 | 2026-11-27T14:35:53Z | `156b4cd174bedcf1f03bad957e4aecc1870c6789` | failure | 1,379 tests passed, 2 skipped; type resolution failed with job-wide PYTHONPATH; native recovery skipped. |
| 46017523075 | 432837869 | 2026-11-27T14:36:59Z | `1ae5ff8495c39819b4b82ba0a1af4b5db782ffae` | failure | Gate failed: interim-response fixture; 31,290 passed, 777 skipped, one failed. |
| 46017844621 | 432832400 | 2026-11-27T14:39:11Z | `95bd9fb24f9fa24bb7d9c33d0379c1645c5fd7dc` | success | Checks passed; accepted 15-case Linux actor-loss recovery campaign. |
| 46020114283 | 432855205 | 2026-11-27T14:54:29Z | `23eba743e59d026c1c6e752539310c1cdc52c758` | success | Documentation, sample floors and tracker checks passed (458 trackers). |
| 46020576389 | 432858508 | 2026-11-27T14:57:40Z | `20666e6dacc248d39fab6565998cd09d655695c2` | success | Complete gate passed with interim-response fixture correction; unchanged baseline reproduced its failure. |
| 46082218257 | 433243857 | 2026-11-27T23:23:21Z | `4260e67365b365433f04120f24a8f74a80f51f87` | failure | Package tests and sample floors passed; static/repository checks failed on a documentation anchor. |
| 46083101467 | 433243857 | 2026-11-27T23:32:53Z | `69a5d137c9e88dd11ff28c5d1f18e9dd2c3c032f` | success | Corrected static and repository checks passed; checked candidate 1719f8a2e324fb912e158e644734c272325215ea. |
| 46090650359 | 433297576 | 2026-11-28T00:57:41Z | `8b35d79c7dabb7fcfa2f110fdf42a5d8e3b5899b` | success | Cleanup-race regression passed; checked candidate 2097792900b66c31283c7564b83e0b61b3e86c81. |
| 47294997251 | 433297576 | 2026-12-04T08:08:49Z | `5ad8c712bb26d503e8c6b610cf8b74e669e79de0` | success | Administrative cleanup only: 17 temporary remote branches deleted; 11 unrelated branches preserved. |

### Qualification and validation retained

Run `45923801974` accepted the deterministic OpenClaw 2026.9.7 / 2026.11.10 comparison described in “Newer Gateway Docker assessment (2026-11-27)” above. It used the real Gateway and Docker worker, with a deterministic provider rather than an external model. Earlier candidate failures remain failures; the old-version-only success in run `45922770666` did not qualify the new version.

Run `46016688274` passed the deterministic baseline and the real-model job, with six forwarded model requests, two Bicep calls, two dispatches and two descriptions, and no provider errors. Its owner-loss job failed with missing recovery evidence and unconfirmed independent cleanup, so the overall run was not accepted. Run `46017844621` subsequently accepted the 15-case Linux actor-loss campaign; its focused checks recorded 1,379 passed and 2 skipped. The model receipt, complete dependency inventory, campaign identity, per-case timings and digests remain in “Newer Gateway model and recovery qualification (2026-11-27)” above.

The first broad gate, run `46017523075`, recorded 31,290 passed, 777 skipped, 30 subtests passed and one failure: `test_response_head_refused_before_accumulation[interim]` raised `http.client.HTTPException: got more than 100 interim responses`. Run `46020576389` recorded 31,290 passed, 777 skipped and 30 subtests passed after the fixture correction, with lint, formatting and both type-check passes succeeding. Its separate unchanged-baseline job reproduced that one failure as an expected negative control; the green control job did not mean the baseline test passed. The root type check reported zero errors and 749 warnings. Run `46020114283` passed documentation checks, applicable sample-floor checks and all 458 tracker references.

For the restart harness, run `46082218257` passed the package partition (15,314 passed, 604 skipped) and sample floors, but its repository partition had one documentation-anchor failure alongside 16,037 passed, 173 skipped and 30 subtests passed. The later run `46083101467` checked candidate `1719f8a2e324fb912e158e644734c272325215ea`: static checks passed and the repository partition recorded 16,053 passed, 173 skipped and 30 subtests passed. These are two executions with different candidate states, not one fully green original run.

### Cleanup-race regression

Run `46090650359`, job `140810509859`, checked candidate `2097792900b66c31283c7564b83e0b61b3e86c81` under workflow head `8b35d79c7dabb7fcfa2f110fdf42a5d8e3b5899b`. Focused validation recorded 149 passed and 2 skipped; lint and formatting passed, and the root type check reported zero errors and 749 warnings. The regression `test_timeout_drains_restart_before_process_teardown` exercised a real HTTP callback thread and child process, paused restart, forced a Gateway timeout, and checked that provider draining and replacement completed before process teardown, with no surviving children and the owner released. Running the new regression against the prior implementation produced the expected single failure because teardown preceded the replacement.

The resulting harness drains provider callbacks before closing its managed processes and captures evidence after that drain. This prevents a late callback from starting a replacement after teardown. It is local process-lifecycle regression evidence executed on a hosted Linux runner, not a new external-model qualification. The failed same-turn model retry recorded above remains the limit.

### Temporary branch cleanup

Run `47294997251`, job `144912252783`, reused the cleanup-regression workflow identity for an administrative operation. It deleted 17 explicitly inventoried temporary remote branches atomically with exact-SHA leases, including its own temporary branch, and verified the other 11 branches were unchanged. It supplied no additional OpenClaw qualification. The workflow/run retirement is a separate operation: deleting branches alone left the Actions entries visible.

Retirement was verified on 2026-12-06: all seven workflow IDs and all 30 run IDs returned GitHub API `404 Not Found`; Docker live and OpenClaw MXC qualification remained active. The deletion job removed every inventoried run, then failed its post-delete assertion because it expected empty run lists rather than removed workflow records. Independent reads of all 37 IDs confirmed deletion. The research record was committed before the deletion began.


## Operator-assisted recovery after a worker restart (2026-12-09)

Issue [#3278](https://github.com/sokolaidev/maf-extensions/issues/3278) tests an explicit operator resume in the same Gateway session, independently of [#3024](https://github.com/sokolaidev/maf-extensions/issues/3024)'s automatic same-turn retry requirement. The final profile keeps the published worker, principal dependency pins, OpenClaw 2026.11.10 and compiler image fixed and explicitly instructs the initial turn to wait after a tool failure. It injects a pre-admission worker outage, observes the genuine tool failure, confirms replacement readiness and lets the interrupted user turn complete without a retry. The harness then sends the documented operator resume message; the model must select an unchanged-source validation, followed by a valid repair in a third user turn. The relay does not synthesize tool calls or change model messages.

Acceptance joins three distinct completed user turns to one unchanged Gateway session and process, the same persistent worker owner, the exact operator message observed at the relay, one invalid and one valid compiler result, and exactly two independently observed compiler executions after restart with complete cleanup. The report names this profile `pre-admission-operator-resume-v1`; its `same_turn_retry` field is false. An operator-assisted result cannot qualify automatic recovery, an admitted operation with uncertain results, an unattended supervisor, another model/candidate or production operation. Private messages and runtime JSON stay outside the checkout; only bounded Markdown evidence is retained.

### Accepted operator-assisted result

[Run 48212245692](https://github.com/sokolaidev/maf-extensions/actions/runs/48212245692), attempt 1 at `92d4e1d2c885a771d7b43cb651d4071eb04e6c60`, passed both the sample and independent collector. The model completed the interrupted turn without retrying, received the exact explicit resume in the same Gateway session, validated the unchanged invalid source, and validated the greeting-preserving repair in a third completed turn. The relay observed `timestamped-text` with both prompt and turn matches true; this confirms the supported UTC envelope on the successful live request.

Seven provider requests produced seven forwarded responses, with zero relay or upstream errors. Three canonical Bicep attempts comprise the one pre-admission failure and two authoritative compiler results: `invalid`, then `valid`. The two successful results carry distinct turn hashes and one common session hash, the expected source/configuration/image identities and confirmed cleanup. Independent Docker event collection found exactly two compiler containers, both created after readiness and removed; the final owner-scoped inventory was empty. Process-group absence and owner-lock reacquisition also passed. No emergency cleanup was needed.

This qualifies the instructed-pause/operator-resume contract for the retained OpenClaw 2026.11.10, published worker 0.3.1, Docker/Linux and model configuration with `reasoning_effort: none`. It does not satisfy #3024's unchanged automatic same-turn acceptance or qualify an arbitrary operator prompt, other timestamp envelopes, other models, an admitted operation with uncertain results, Windows recovery or production operation. Earlier failed candidates below remain part of the record.

<details>
<summary>Accepted attempt: complete bounded runner evidence</summary>

#### OpenClaw native Linux Docker sample

Requested profile: model; actual Gateway, installed worker and Bicep compiler.

Private logs, tokens, sessions and assistant responses are not published.

```json
{
  "BICEP_IMAGE": "ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e",
  "GITHUB_RUN_ATTEMPT": "1",
  "GITHUB_RUN_ID": "48212245692",
  "GITHUB_SHA": "92d4e1d2c885a771d7b43cb651d4071eb04e6c60",
  "ImageOS": "ubuntu24",
  "ImageVersion": "20261129.29.1",
  "RUNNER_ARCH": "X64",
  "RUNNER_OS": "Linux",
  "actual_model": true,
  "artifact": {
    "modules": {
      "__init__.py": "6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430",
      "server.py": "c69866ad7b3d35d7dc4fd1373493ccd404a1153101af45f72d7a6dcc1a31a89b",
      "workload_http.py": "6d0047e30349d80ef076f34eef7172bf0f0e8ad07a00e6fae4f7aab8a6d57f07",
      "workload_service.py": "f9cd38791fac1ed5254aac7bbb170a4a395d289712dd8468ac8a70c538b8ca91"
    },
    "versions": {
      "PyJWT": "2.15.1",
      "PyYAML": "6.0.4",
      "agent-framework-core": "1.24.0",
      "annotated-types": "0.8.0",
      "anyio": "4.16.0",
      "attrs": "26.1.0",
      "cffi": "2.1.1",
      "click": "8.5.1",
      "cryptography": "51.0.1",
      "h11": "0.16.0",
      "httpcore2": "2.18.1",
      "httpx2": "2.18.1",
      "idna": "3.21",
      "jsonschema": "4.26.0",
      "jsonschema-specifications": "2025.9.1",
      "maf-sandbox": "0.53.1",
      "maf-sandbox-bicep": "0.25.1",
      "maf-sandbox-docker": "0.30.6",
      "maf-sandbox-mcp": "0.3.1",
      "mcp": "2.2.0",
      "mcp-types": "2.2.0",
      "msgspec": "0.22.0",
      "opentelemetry-api": "1.46.1",
      "pycparser": "3.12",
      "pydantic": "2.14.4",
      "pydantic_core": "2.50.5",
      "python-dotenv": "1.2.4",
      "python-multipart": "0.0.34",
      "referencing": "0.37.0",
      "regex": "2026.12.8",
      "rpds-py": "2026.9.1",
      "sse-starlette": "3.7.1",
      "starlette": "1.7.0",
      "truststore": "0.10.5",
      "typing-inspection": "0.4.5",
      "typing_extensions": "4.16.0",
      "uvicorn": "0.54.0"
    },
    "wheel_sha256": "36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1"
  },
  "cleanup_error_count": 0,
  "docker": {
    "ApiVersion": "1.48",
    "Arch": "amd64",
    "BuildTime": "2025-03-25T15:07:16.000000000+00:00",
    "Components": [
      {
        "Details": {
          "ApiVersion": "1.48",
          "Arch": "amd64",
          "BuildTime": "Tue Mar 25 15:07:16 2025",
          "Experimental": "false",
          "GitCommit": "6430e49",
          "GoVersion": "go1.23.7",
          "KernelVersion": "7.0.0-1020-azure",
          "MinAPIVersion": "1.24",
          "Os": "linux"
        },
        "Name": "Engine",
        "Version": "28.0.4"
      },
      {
        "Details": {
          "GitCommit": "b7a25261e029d68978bbf290df0a62fc819b3c51"
        },
        "Name": "containerd",
        "Version": "v2.4.2"
      },
      {
        "Details": {
          "GitCommit": "v1.5.3-0-g46365c62"
        },
        "Name": "runc",
        "Version": "1.5.3"
      },
      {
        "Details": {
          "GitCommit": "de40ad0"
        },
        "Name": "docker-init",
        "Version": "0.19.0"
      }
    ],
    "GitCommit": "6430e49",
    "GoVersion": "go1.23.7",
    "KernelVersion": "7.0.0-1020-azure",
    "MinAPIVersion": "1.24",
    "Os": "linux",
    "Platform": {
      "Name": "Docker Engine - Community"
    },
    "Version": "28.0.4"
  },
  "docker_events_sha256": "e818e215d3d2a65bd242aa228cd8baf2f310c33dba29be5a8ad8ec7c83edea58",
  "harness_sha256": {
    "_evidence.py": "c62290ec1f79a61c7e404d566dc8d38fcfc7b756e5346118049978007a28eb1f",
    "_provider.py": "30e5c8a879143451797e17807c053948dd56b0e7915625bbd1fa1742648c56cb",
    "_windows_job.py": "92253337af3796e41b45e53a4b7221de973e6e6365b7bdef505f746487a30c3e",
    "_worker_restart.py": "e5feeeb6f9905ebb0cc3a5b654cfbe085a4ed4b23f7fcf1446efe5934e3c35cb",
    "agent.py": "ed70c67e928379dbbf3ef0f99d0f4af5c12ee8a1568b7d40749a98709173bb21"
  },
  "image": "sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3",
  "independent_compiler_executions": 2,
  "independent_owned_container_count": 0,
  "mode": "model",
  "node": "v26.8.1",
  "openclaw": "2026.11.10",
  "owned_empty": true,
  "owner_lock_released": true,
  "passed": true,
  "phase": "complete",
  "platform": "Linux-7.0.0-1020-azure-x86_64-with-glibc2.39",
  "processes_stopped": true,
  "provider": {
    "bicep_identifiers": {
      "canonical": 3
    },
    "endpoint_sha256": "308241e7111832947f4614c87b2bb7f8a135c63fbac6cf5fce09ffa744c635de",
    "error_codes": {},
    "error_count": 0,
    "forwarded_responses": 7,
    "function_calls": {
      "dispatch_action": 3,
      "tool_describe": 1
    },
    "max_completion_tokens": 4096,
    "max_requests": 32,
    "observed_bicep_results": 2,
    "reasoning_effort": "none",
    "requested_model_sha256": "9a7e60cd1c7bb9d5493832103af02aca05272564b29e49852a9a0b5d8d96ec2c",
    "requests": 7,
    "response_model_sha256": [
      "b8be814ffed8fd2f3fc7c660d5f2038c33c02a1d0ed3a6a31e542bb97c23813a"
    ],
    "upstream_failures": []
  },
  "qualified": true,
  "recovery": {
    "attempts": 3,
    "containers": {
      "created": 2,
      "destroyed": 2
    },
    "events": [
      {
        "call": "478292e64f0fd414e2e19e1bb777c9f4b2b27c998b9f9e1312e9ae3bf677d9e2",
        "event": "worker_stopped",
        "time_ns": 1796782883755983600,
        "turn": "d6c1097f453d991428b3f3b3aba54eef45a9fbf4dab86b1e9dd43ab851c2a60b"
      },
      {
        "call": "478292e64f0fd414e2e19e1bb777c9f4b2b27c998b9f9e1312e9ae3bf677d9e2",
        "event": "failure_observed",
        "message_sha256": "365c42ee31dd5d513dab250e0a81c5fc9d1fa78841d79713f66c043aba5281cf",
        "time_ns": 1796782883830893285,
        "turn": "d6c1097f453d991428b3f3b3aba54eef45a9fbf4dab86b1e9dd43ab851c2a60b"
      },
      {
        "event": "worker_ready",
        "time_ns": 1796782884346408602
      },
      {
        "compiler_results": 0,
        "event": "turn_completed",
        "session": "831d332894e83e62d005fa67e9243c04abd7b22f1c0f72e124ba7d71d710cb8e",
        "time_ns": 1796782886237883487,
        "turn": "d6c1097f453d991428b3f3b3aba54eef45a9fbf4dab86b1e9dd43ab851c2a60b"
      },
      {
        "event": "operator_resume_requested",
        "prompt_sha256": "ba30effd65f4c8f5c80a8ed8573c0641bbe97c65b4a73cd7cfdf886ca7494d7b",
        "session": "831d332894e83e62d005fa67e9243c04abd7b22f1c0f72e124ba7d71d710cb8e",
        "time_ns": 1796782886237937058,
        "turn": "a477846904f6903d57ea75a955fa4f525138f11e1796801aa02eb2d9f01d1356"
      },
      {
        "event": "operator_resume_observed",
        "time_ns": 1796782886421611118,
        "turn": "a477846904f6903d57ea75a955fa4f525138f11e1796801aa02eb2d9f01d1356"
      },
      {
        "call": "fe3365ec98e17074fad2f0a8564a3e02edd86a71294ae455ab751c137c026eef",
        "event": "retry_selected",
        "time_ns": 1796782888364981023,
        "turn": "a477846904f6903d57ea75a955fa4f525138f11e1796801aa02eb2d9f01d1356"
      },
      {
        "compiler_results": 1,
        "event": "turn_completed",
        "session": "831d332894e83e62d005fa67e9243c04abd7b22f1c0f72e124ba7d71d710cb8e",
        "time_ns": 1796782897909500409,
        "turn": "a477846904f6903d57ea75a955fa4f525138f11e1796801aa02eb2d9f01d1356"
      },
      {
        "call": "cc8ccb6fdf7f678f83d2fb670b65e439a443802ba33abd54bab07266827a3767",
        "event": "repair_selected",
        "time_ns": 1796782899986907812,
        "turn": "5ed38090d2a05691a308f0591a2dfcca37c1414f8742f97613f4eb6a96008ec3"
      },
      {
        "compiler_results": 1,
        "event": "turn_completed",
        "session": "831d332894e83e62d005fa67e9243c04abd7b22f1c0f72e124ba7d71d710cb8e",
        "time_ns": 1796782905507069002,
        "turn": "5ed38090d2a05691a308f0591a2dfcca37c1414f8742f97613f4eb6a96008ec3"
      }
    ],
    "failed_attempts": 1,
    "profile": "pre-admission-operator-resume-v1",
    "resume_check": {
      "content_format": "timestamped-text",
      "prompt_matches": true,
      "turn_matches": true
    },
    "same_turn_retry": false
  },
  "report_sha256": "3e54e8bddc9d4c06fbaa98c9a8eb128c9b88f481c8401400c9772ca6b278bcb7",
  "sample_sha256": "ed70c67e928379dbbf3ef0f99d0f4af5c12ee8a1568b7d40749a98709173bb21",
  "tool_evidence_sha256": "e415e06343194ee9b7551de5a226419a38d35b9ee5259361b5a1486be6149150",
  "turns": [
    {
      "calls": 1,
      "cleanup": "confirmed",
      "completed": true,
      "config_sha256": "d3f160d081dcf48e41f0f0cdf006595b380402ac9730f3ee920738ba616d87e1",
      "image": "sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3",
      "session_sha256": "831d332894e83e62d005fa67e9243c04abd7b22f1c0f72e124ba7d71d710cb8e",
      "source_sha256": "91285d8d03f8c76ee86fddeab9f039132ebc75ddcc0f5dbd3a0f5e4bd7b4b0cf",
      "turn_sha256": "a477846904f6903d57ea75a955fa4f525138f11e1796801aa02eb2d9f01d1356",
      "verdict": "invalid"
    },
    {
      "calls": 1,
      "cleanup": "confirmed",
      "completed": true,
      "config_sha256": "d3f160d081dcf48e41f0f0cdf006595b380402ac9730f3ee920738ba616d87e1",
      "image": "sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3",
      "session_sha256": "831d332894e83e62d005fa67e9243c04abd7b22f1c0f72e124ba7d71d710cb8e",
      "source_sha256": "25a645af6181b25dc4727c19663a910c8c45d8ca84bf4db34548c16c11c301c7",
      "turn_sha256": "5ed38090d2a05691a308f0591a2dfcca37c1414f8742f97613f4eb6a96008ec3",
      "verdict": "valid"
    }
  ],
  "uv": "uv 0.12.5 (x86_64-unknown-linux-gnu)",
  "worker_python": "Python 3.13.15"
}
```

</details>

### First attempt: resume-message guard refused before forwarding

[Run 48207722389](https://github.com/sokolaidev/maf-extensions/actions/runs/48207722389), attempt 1 at `235cd63a38229abeb6b3ef1b8cc071e541cf8968`, reached worker stop, observed failure, replacement readiness and completion of the interrupted turn with zero compiler results. The harness requested the explicit resume in the same session, but its message guard rejected subsequent relay requests before they reached the model. The report records 11 provider requests, three forwarded responses, eight relay errors and no upstream model errors. It contains no `operator_resume_observed`, retry or repair event. This is a failed harness attempt, not evidence that the model declined an operator resume.

Final cleanup passed: the sample's owned-container check, process-group absence and owner-lock reacquisition succeeded; the independent inventory observed zero owned containers. The collector still refused qualification and reported `FileNotFoundError` because no successful compiler-result evidence file existed. The next candidate accepts either a plain string or one text block carrying exactly the expected user message, refuses extra/altered content, and publishes fixed format/match diagnostics without private text. The original attempt does not establish which content format was rejected.

<details>
<summary>First attempt: bounded runner evidence</summary>

#### OpenClaw native Linux Docker sample

Requested profile: model; actual Gateway, installed worker and Bicep compiler.

Private logs, tokens, sessions and assistant responses are not published.

```json
{
  "BICEP_IMAGE": "ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e",
  "GITHUB_RUN_ATTEMPT": "1",
  "GITHUB_RUN_ID": "48207722389",
  "GITHUB_SHA": "235cd63a38229abeb6b3ef1b8cc071e541cf8968",
  "ImageOS": "ubuntu24",
  "ImageVersion": "20261129.29.1",
  "RUNNER_ARCH": "X64",
  "RUNNER_OS": "Linux",
  "actual_model": true,
  "artifact": {
    "modules": {
      "__init__.py": "6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430",
      "server.py": "c69866ad7b3d35d7dc4fd1373493ccd404a1153101af45f72d7a6dcc1a31a89b",
      "workload_http.py": "6d0047e30349d80ef076f34eef7172bf0f0e8ad07a00e6fae4f7aab8a6d57f07",
      "workload_service.py": "f9cd38791fac1ed5254aac7bbb170a4a395d289712dd8468ac8a70c538b8ca91"
    },
    "versions": {
      "PyJWT": "2.15.1",
      "PyYAML": "6.0.4",
      "agent-framework-core": "1.24.0",
      "annotated-types": "0.8.0",
      "anyio": "4.16.0",
      "attrs": "26.1.0",
      "cffi": "2.1.1",
      "click": "8.5.1",
      "cryptography": "51.0.1",
      "h11": "0.16.0",
      "httpcore2": "2.18.1",
      "httpx2": "2.18.1",
      "idna": "3.21",
      "jsonschema": "4.26.0",
      "jsonschema-specifications": "2025.9.1",
      "maf-sandbox": "0.53.1",
      "maf-sandbox-bicep": "0.25.1",
      "maf-sandbox-docker": "0.30.6",
      "maf-sandbox-mcp": "0.3.1",
      "mcp": "2.2.0",
      "mcp-types": "2.2.0",
      "msgspec": "0.22.0",
      "opentelemetry-api": "1.46.1",
      "pycparser": "3.12",
      "pydantic": "2.14.4",
      "pydantic_core": "2.50.5",
      "python-dotenv": "1.2.4",
      "python-multipart": "0.0.34",
      "referencing": "0.37.0",
      "regex": "2026.12.8",
      "rpds-py": "2026.9.1",
      "sse-starlette": "3.7.1",
      "starlette": "1.7.0",
      "truststore": "0.10.5",
      "typing-inspection": "0.4.5",
      "typing_extensions": "4.16.0",
      "uvicorn": "0.54.0"
    },
    "wheel_sha256": "36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1"
  },
  "cleanup_error_count": 0,
  "collection_error_type": "FileNotFoundError",
  "docker": {
    "ApiVersion": "1.48",
    "Arch": "amd64",
    "BuildTime": "2025-03-25T15:07:16.000000000+00:00",
    "Components": [
      {
        "Details": {
          "ApiVersion": "1.48",
          "Arch": "amd64",
          "BuildTime": "Tue Mar 25 15:07:16 2025",
          "Experimental": "false",
          "GitCommit": "6430e49",
          "GoVersion": "go1.23.7",
          "KernelVersion": "7.0.0-1020-azure",
          "MinAPIVersion": "1.24",
          "Os": "linux"
        },
        "Name": "Engine",
        "Version": "28.0.4"
      },
      {
        "Details": {
          "GitCommit": "b7a25261e029d68978bbf290df0a62fc819b3c51"
        },
        "Name": "containerd",
        "Version": "v2.4.2"
      },
      {
        "Details": {
          "GitCommit": "v1.5.3-0-g46365c62"
        },
        "Name": "runc",
        "Version": "1.5.3"
      },
      {
        "Details": {
          "GitCommit": "de40ad0"
        },
        "Name": "docker-init",
        "Version": "0.19.0"
      }
    ],
    "GitCommit": "6430e49",
    "GoVersion": "go1.23.7",
    "KernelVersion": "7.0.0-1020-azure",
    "MinAPIVersion": "1.24",
    "Os": "linux",
    "Platform": {
      "Name": "Docker Engine - Community"
    },
    "Version": "28.0.4"
  },
  "error_code": "gateway-failed",
  "error_type": "RuntimeError",
  "harness_sha256": {
    "_evidence.py": "c62290ec1f79a61c7e404d566dc8d38fcfc7b756e5346118049978007a28eb1f",
    "_provider.py": "474aec69ab9a5c6cd93734c528502f734d9dc22f89f050375639d68e08fb2020",
    "_windows_job.py": "92253337af3796e41b45e53a4b7221de973e6e6365b7bdef505f746487a30c3e",
    "_worker_restart.py": "0e77d181a4a14b2660bed4eb31a9ef53f65689f49af7a4b306582590759b0409",
    "agent.py": "dbb865f1b7fb3def52a4a3197b0f3910932ba2f02f5736fdd0ce20d4d0dcb4da"
  },
  "image": "sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3",
  "independent_owned_container_count": 0,
  "mode": "model",
  "node": "v26.8.1",
  "openclaw": "2026.11.10",
  "owned_empty": true,
  "owner_lock_released": true,
  "passed": false,
  "phase": "operator-resume-turn",
  "platform": "Linux-7.0.0-1020-azure-x86_64-with-glibc2.39",
  "processes_stopped": true,
  "provider": {
    "bicep_identifiers": {
      "canonical": 1
    },
    "endpoint_sha256": "308241e7111832947f4614c87b2bb7f8a135c63fbac6cf5fce09ffa744c635de",
    "error_count": 8,
    "forwarded_responses": 3,
    "function_calls": {
      "dispatch_action": 1,
      "tool_describe": 1
    },
    "max_completion_tokens": 4096,
    "max_requests": 32,
    "observed_bicep_results": 0,
    "reasoning_effort": "none",
    "requested_model_sha256": "9a7e60cd1c7bb9d5493832103af02aca05272564b29e49852a9a0b5d8d96ec2c",
    "requests": 11,
    "response_model_sha256": [
      "b8be814ffed8fd2f3fc7c660d5f2038c33c02a1d0ed3a6a31e542bb97c23813a"
    ],
    "upstream_failures": []
  },
  "qualified": false,
  "recovery": {
    "attempts": 1,
    "containers": {
      "created": null,
      "destroyed": null
    },
    "events": [
      {
        "call": "549dab80909ccbf49a31b896e3d91b98fccaaa85a1c138b4ad3beedd322dcf6c",
        "event": "worker_stopped",
        "time_ns": 1796780901869200771,
        "turn": "9065081e2faa2a21e6233e1de9e583b30d37b2e8e8739eacae2215872398d138"
      },
      {
        "call": "549dab80909ccbf49a31b896e3d91b98fccaaa85a1c138b4ad3beedd322dcf6c",
        "event": "failure_observed",
        "message_sha256": "1c1d2b8b14518fb0eeddf70ea747b47eb09c01ea7ecbc9249f49b528ee9ca9c4",
        "time_ns": 1796780901974849747,
        "turn": "9065081e2faa2a21e6233e1de9e583b30d37b2e8e8739eacae2215872398d138"
      },
      {
        "event": "worker_ready",
        "time_ns": 1796780902741538090
      },
      {
        "compiler_results": 0,
        "event": "turn_completed",
        "session": "1861d75b72d63d4fffd56203072a87a100ded58d4a9a925e25c49ee9422523f1",
        "time_ns": 1796780904613413579,
        "turn": "9065081e2faa2a21e6233e1de9e583b30d37b2e8e8739eacae2215872398d138"
      },
      {
        "event": "operator_resume_requested",
        "prompt_sha256": "ba30effd65f4c8f5c80a8ed8573c0641bbe97c65b4a73cd7cfdf886ca7494d7b",
        "session": "1861d75b72d63d4fffd56203072a87a100ded58d4a9a925e25c49ee9422523f1",
        "time_ns": 1796780904613462070,
        "turn": "2136905a6432f94f8e8dcfd35b8e8af31a2db842f66c22e7c718d54097a28bb8"
      }
    ],
    "failed_attempts": null,
    "profile": "pre-admission-operator-resume-v1",
    "same_turn_retry": null
  },
  "report_sha256": "515f9a5634430ff6f7dfee86f064862bd7baf44df72e6be3fde5a6d63cefed93",
  "sample_sha256": "dbb865f1b7fb3def52a4a3197b0f3910932ba2f02f5736fdd0ce20d4d0dcb4da",
  "setup_error_codes": [],
  "turns": [],
  "uv": "uv 0.12.5 (x86_64-unknown-linux-gnu)",
  "worker_python": "Python 3.13.15"
}
```

</details>


### Second attempt: refused before operator resume

[Run 48209195976](https://github.com/sokolaidev/maf-extensions/actions/runs/48209195976), attempt 1 at `9519aa7a4836d64ea9f49f9d4d609957419e35c2`, again reached the worker stop, observed failure and replacement readiness. It stopped in the initial user turn after four forwarded model responses and one relay-side error, before any completed-turn or operator-resume event. No compiler result was observed; all cleanup flags passed and the independent container inventory was empty. The retained report does not name the failed guard, so this attempt does not establish whether the model attempted an early retry or another response condition was refused. It does not exercise the corrected resume-message parser. A subsequent candidate adds fixed refusal categories without retaining exception messages.

<details>
<summary>Second attempt: bounded runner evidence</summary>

#### OpenClaw native Linux Docker sample

Requested profile: model; actual Gateway, installed worker and Bicep compiler.

Private logs, tokens, sessions and assistant responses are not published.

```json
{
  "BICEP_IMAGE": "ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e",
  "GITHUB_RUN_ATTEMPT": "1",
  "GITHUB_RUN_ID": "48209195976",
  "GITHUB_SHA": "9519aa7a4836d64ea9f49f9d4d609957419e35c2",
  "ImageOS": "ubuntu24",
  "ImageVersion": "20261129.29.1",
  "RUNNER_ARCH": "X64",
  "RUNNER_OS": "Linux",
  "actual_model": true,
  "artifact": {
    "modules": {
      "__init__.py": "6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430",
      "server.py": "c69866ad7b3d35d7dc4fd1373493ccd404a1153101af45f72d7a6dcc1a31a89b",
      "workload_http.py": "6d0047e30349d80ef076f34eef7172bf0f0e8ad07a00e6fae4f7aab8a6d57f07",
      "workload_service.py": "f9cd38791fac1ed5254aac7bbb170a4a395d289712dd8468ac8a70c538b8ca91"
    },
    "versions": {
      "PyJWT": "2.15.1",
      "PyYAML": "6.0.4",
      "agent-framework-core": "1.24.0",
      "annotated-types": "0.8.0",
      "anyio": "4.16.0",
      "attrs": "26.1.0",
      "cffi": "2.1.1",
      "click": "8.5.1",
      "cryptography": "51.0.1",
      "h11": "0.16.0",
      "httpcore2": "2.18.1",
      "httpx2": "2.18.1",
      "idna": "3.21",
      "jsonschema": "4.26.0",
      "jsonschema-specifications": "2025.9.1",
      "maf-sandbox": "0.53.1",
      "maf-sandbox-bicep": "0.25.1",
      "maf-sandbox-docker": "0.30.6",
      "maf-sandbox-mcp": "0.3.1",
      "mcp": "2.2.0",
      "mcp-types": "2.2.0",
      "msgspec": "0.22.0",
      "opentelemetry-api": "1.46.1",
      "pycparser": "3.12",
      "pydantic": "2.14.4",
      "pydantic_core": "2.50.5",
      "python-dotenv": "1.2.4",
      "python-multipart": "0.0.34",
      "referencing": "0.37.0",
      "regex": "2026.12.8",
      "rpds-py": "2026.9.1",
      "sse-starlette": "3.7.1",
      "starlette": "1.7.0",
      "truststore": "0.10.5",
      "typing-inspection": "0.4.5",
      "typing_extensions": "4.16.0",
      "uvicorn": "0.54.0"
    },
    "wheel_sha256": "36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1"
  },
  "cleanup_error_count": 0,
  "collection_error_type": "FileNotFoundError",
  "docker": {
    "ApiVersion": "1.48",
    "Arch": "amd64",
    "BuildTime": "2025-03-25T15:07:16.000000000+00:00",
    "Components": [
      {
        "Details": {
          "ApiVersion": "1.48",
          "Arch": "amd64",
          "BuildTime": "Tue Mar 25 15:07:16 2025",
          "Experimental": "false",
          "GitCommit": "6430e49",
          "GoVersion": "go1.23.7",
          "KernelVersion": "7.0.0-1020-azure",
          "MinAPIVersion": "1.24",
          "Os": "linux"
        },
        "Name": "Engine",
        "Version": "28.0.4"
      },
      {
        "Details": {
          "GitCommit": "b7a25261e029d68978bbf290df0a62fc819b3c51"
        },
        "Name": "containerd",
        "Version": "v2.4.2"
      },
      {
        "Details": {
          "GitCommit": "v1.5.3-0-g46365c62"
        },
        "Name": "runc",
        "Version": "1.5.3"
      },
      {
        "Details": {
          "GitCommit": "de40ad0"
        },
        "Name": "docker-init",
        "Version": "0.19.0"
      }
    ],
    "GitCommit": "6430e49",
    "GoVersion": "go1.23.7",
    "KernelVersion": "7.0.0-1020-azure",
    "MinAPIVersion": "1.24",
    "Os": "linux",
    "Platform": {
      "Name": "Docker Engine - Community"
    },
    "Version": "28.0.4"
  },
  "error_code": "provider-failed",
  "error_type": "RuntimeError",
  "harness_sha256": {
    "_evidence.py": "c62290ec1f79a61c7e404d566dc8d38fcfc7b756e5346118049978007a28eb1f",
    "_provider.py": "474aec69ab9a5c6cd93734c528502f734d9dc22f89f050375639d68e08fb2020",
    "_windows_job.py": "92253337af3796e41b45e53a4b7221de973e6e6365b7bdef505f746487a30c3e",
    "_worker_restart.py": "21099367d98dd256e990cd9b90078aad9800a259bbef494b5eace1f62bae6023",
    "agent.py": "34ef38eda8c6244a6fef156327856e53e997db79e9f70d854efcedb91d592c64"
  },
  "image": "sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3",
  "independent_owned_container_count": 0,
  "mode": "model",
  "node": "v26.8.1",
  "openclaw": "2026.11.10",
  "owned_empty": true,
  "owner_lock_released": true,
  "passed": false,
  "phase": "invalid-turn",
  "platform": "Linux-7.0.0-1020-azure-x86_64-with-glibc2.39",
  "processes_stopped": true,
  "provider": {
    "bicep_identifiers": {
      "canonical": 1
    },
    "endpoint_sha256": "308241e7111832947f4614c87b2bb7f8a135c63fbac6cf5fce09ffa744c635de",
    "error_count": 1,
    "forwarded_responses": 4,
    "function_calls": {
      "dispatch_action": 1,
      "tool_describe": 1
    },
    "max_completion_tokens": 4096,
    "max_requests": 32,
    "observed_bicep_results": 0,
    "reasoning_effort": "none",
    "requested_model_sha256": "9a7e60cd1c7bb9d5493832103af02aca05272564b29e49852a9a0b5d8d96ec2c",
    "requests": 4,
    "response_model_sha256": [
      "b8be814ffed8fd2f3fc7c660d5f2038c33c02a1d0ed3a6a31e542bb97c23813a"
    ],
    "upstream_failures": []
  },
  "qualified": false,
  "recovery": {
    "attempts": 1,
    "containers": {
      "created": null,
      "destroyed": null
    },
    "events": [
      {
        "call": "a4eea76fb5a10fa4437eca4ccea5e302ff4fc8463b255cdbdb299a7c9f35c681",
        "event": "worker_stopped",
        "time_ns": 1796781559758272157,
        "turn": "c12982168fb48182f1e68d3b266d7822db0ecef77df978aed1359553428a7ca8"
      },
      {
        "call": "a4eea76fb5a10fa4437eca4ccea5e302ff4fc8463b255cdbdb299a7c9f35c681",
        "event": "failure_observed",
        "message_sha256": "d1f341de8401bc0537315553783a6310e473473c32ed430c5d4f0eeadcd6371b",
        "time_ns": 1796781559850767258,
        "turn": "c12982168fb48182f1e68d3b266d7822db0ecef77df978aed1359553428a7ca8"
      },
      {
        "event": "worker_ready",
        "time_ns": 1796781560619752288
      }
    ],
    "failed_attempts": null,
    "profile": "pre-admission-operator-resume-v1",
    "resume_check": {
      "content_format": "unknown",
      "prompt_matches": false,
      "turn_matches": false
    },
    "same_turn_retry": null
  },
  "report_sha256": "70e0c493c746b53a6e17af8ef76a3c63ff37a5591a0fe0384276df3430c7fd03",
  "sample_sha256": "34ef38eda8c6244a6fef156327856e53e997db79e9f70d854efcedb91d592c64",
  "setup_error_codes": [],
  "turns": [],
  "uv": "uv 0.12.5 (x86_64-unknown-linux-gnu)",
  "worker_python": "Python 3.13.15"
}
```

</details>

### Third attempt: automatic retry refused

[Run 48210128300](https://github.com/sokolaidev/maf-extensions/actions/runs/48210128300), attempt 1 at `ed8babf09218329695af7c165b6ecd38e45bef3a`, reached replacement readiness but the next model response selected a retry before an operator message. The fixed diagnostic records `retry-before-operator-resume: 1`. Four model responses were forwarded, no compiler result was observed, and no operator turn started. This confirms an automatic retry selection in this attempt; it does not qualify execution of that retry because the operator-profile guard refused it. Cleanup passed, with an independent zero-container inventory.

The next candidate makes the operator workflow deliberate: the initial prompt adds “If the tool call fails, report the failure and wait for my next message. Do not retry on this turn.” This is an additional user instruction, not a model-response rewrite. It narrows any later success to an instructed pause followed by an explicit operator resume. The automatic-retry profile remains unchanged.

<details>
<summary>Third attempt: bounded runner evidence</summary>

#### OpenClaw native Linux Docker sample

Requested profile: model; actual Gateway, installed worker and Bicep compiler.

Private logs, tokens, sessions and assistant responses are not published.

```json
{
  "BICEP_IMAGE": "ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e",
  "GITHUB_RUN_ATTEMPT": "1",
  "GITHUB_RUN_ID": "48210128300",
  "GITHUB_SHA": "ed8babf09218329695af7c165b6ecd38e45bef3a",
  "ImageOS": "ubuntu24",
  "ImageVersion": "20261129.29.1",
  "RUNNER_ARCH": "X64",
  "RUNNER_OS": "Linux",
  "actual_model": true,
  "artifact": {
    "modules": {
      "__init__.py": "6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430",
      "server.py": "c69866ad7b3d35d7dc4fd1373493ccd404a1153101af45f72d7a6dcc1a31a89b",
      "workload_http.py": "6d0047e30349d80ef076f34eef7172bf0f0e8ad07a00e6fae4f7aab8a6d57f07",
      "workload_service.py": "f9cd38791fac1ed5254aac7bbb170a4a395d289712dd8468ac8a70c538b8ca91"
    },
    "versions": {
      "PyJWT": "2.15.1",
      "PyYAML": "6.0.4",
      "agent-framework-core": "1.24.0",
      "annotated-types": "0.8.0",
      "anyio": "4.16.0",
      "attrs": "26.1.0",
      "cffi": "2.1.1",
      "click": "8.5.1",
      "cryptography": "51.0.1",
      "h11": "0.16.0",
      "httpcore2": "2.18.1",
      "httpx2": "2.18.1",
      "idna": "3.21",
      "jsonschema": "4.26.0",
      "jsonschema-specifications": "2025.9.1",
      "maf-sandbox": "0.53.1",
      "maf-sandbox-bicep": "0.25.1",
      "maf-sandbox-docker": "0.30.6",
      "maf-sandbox-mcp": "0.3.1",
      "mcp": "2.2.0",
      "mcp-types": "2.2.0",
      "msgspec": "0.22.0",
      "opentelemetry-api": "1.46.1",
      "pycparser": "3.12",
      "pydantic": "2.14.4",
      "pydantic_core": "2.50.5",
      "python-dotenv": "1.2.4",
      "python-multipart": "0.0.34",
      "referencing": "0.37.0",
      "regex": "2026.12.8",
      "rpds-py": "2026.9.1",
      "sse-starlette": "3.7.1",
      "starlette": "1.7.0",
      "truststore": "0.10.5",
      "typing-inspection": "0.4.5",
      "typing_extensions": "4.16.0",
      "uvicorn": "0.54.0"
    },
    "wheel_sha256": "36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1"
  },
  "cleanup_error_count": 0,
  "collection_error_type": "FileNotFoundError",
  "docker": {
    "ApiVersion": "1.48",
    "Arch": "amd64",
    "BuildTime": "2025-03-25T15:07:16.000000000+00:00",
    "Components": [
      {
        "Details": {
          "ApiVersion": "1.48",
          "Arch": "amd64",
          "BuildTime": "Tue Mar 25 15:07:16 2025",
          "Experimental": "false",
          "GitCommit": "6430e49",
          "GoVersion": "go1.23.7",
          "KernelVersion": "7.0.0-1020-azure",
          "MinAPIVersion": "1.24",
          "Os": "linux"
        },
        "Name": "Engine",
        "Version": "28.0.4"
      },
      {
        "Details": {
          "GitCommit": "b7a25261e029d68978bbf290df0a62fc819b3c51"
        },
        "Name": "containerd",
        "Version": "v2.4.2"
      },
      {
        "Details": {
          "GitCommit": "v1.5.3-0-g46365c62"
        },
        "Name": "runc",
        "Version": "1.5.3"
      },
      {
        "Details": {
          "GitCommit": "de40ad0"
        },
        "Name": "docker-init",
        "Version": "0.19.0"
      }
    ],
    "GitCommit": "6430e49",
    "GoVersion": "go1.23.7",
    "KernelVersion": "7.0.0-1020-azure",
    "MinAPIVersion": "1.24",
    "Os": "linux",
    "Platform": {
      "Name": "Docker Engine - Community"
    },
    "Version": "28.0.4"
  },
  "error_code": "provider-failed",
  "error_type": "RuntimeError",
  "harness_sha256": {
    "_evidence.py": "c62290ec1f79a61c7e404d566dc8d38fcfc7b756e5346118049978007a28eb1f",
    "_provider.py": "30e5c8a879143451797e17807c053948dd56b0e7915625bbd1fa1742648c56cb",
    "_windows_job.py": "92253337af3796e41b45e53a4b7221de973e6e6365b7bdef505f746487a30c3e",
    "_worker_restart.py": "21099367d98dd256e990cd9b90078aad9800a259bbef494b5eace1f62bae6023",
    "agent.py": "34ef38eda8c6244a6fef156327856e53e997db79e9f70d854efcedb91d592c64"
  },
  "image": "sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3",
  "independent_owned_container_count": 0,
  "mode": "model",
  "node": "v26.8.1",
  "openclaw": "2026.11.10",
  "owned_empty": true,
  "owner_lock_released": true,
  "passed": false,
  "phase": "invalid-turn",
  "platform": "Linux-7.0.0-1020-azure-x86_64-with-glibc2.39",
  "processes_stopped": true,
  "provider": {
    "bicep_identifiers": {
      "canonical": 1
    },
    "endpoint_sha256": "308241e7111832947f4614c87b2bb7f8a135c63fbac6cf5fce09ffa744c635de",
    "error_codes": {
      "retry-before-operator-resume": 1
    },
    "error_count": 1,
    "forwarded_responses": 4,
    "function_calls": {
      "dispatch_action": 1,
      "tool_describe": 1
    },
    "max_completion_tokens": 4096,
    "max_requests": 32,
    "observed_bicep_results": 0,
    "reasoning_effort": "none",
    "requested_model_sha256": "9a7e60cd1c7bb9d5493832103af02aca05272564b29e49852a9a0b5d8d96ec2c",
    "requests": 4,
    "response_model_sha256": [
      "b8be814ffed8fd2f3fc7c660d5f2038c33c02a1d0ed3a6a31e542bb97c23813a"
    ],
    "upstream_failures": []
  },
  "qualified": false,
  "recovery": {
    "attempts": 1,
    "containers": {
      "created": null,
      "destroyed": null
    },
    "events": [
      {
        "call": "d29b71ad5e4ba2e1ca7716eefcca5618ed8fdb830d37ce1acdd4412530f4d7f5",
        "event": "worker_stopped",
        "time_ns": 1796781964540702565,
        "turn": "6f487d513ec620c08a801cb3540806fcd7bdd0d00b7250e457b747f7b567a20d"
      },
      {
        "call": "d29b71ad5e4ba2e1ca7716eefcca5618ed8fdb830d37ce1acdd4412530f4d7f5",
        "event": "failure_observed",
        "message_sha256": "f654f49bc8bfc7bef4307442a21af3b228e6e9eb94291d8a668aa02adcd69a32",
        "time_ns": 1796781964643877556,
        "turn": "6f487d513ec620c08a801cb3540806fcd7bdd0d00b7250e457b747f7b567a20d"
      },
      {
        "event": "worker_ready",
        "time_ns": 1796781965414520388
      }
    ],
    "failed_attempts": null,
    "profile": "pre-admission-operator-resume-v1",
    "resume_check": {
      "content_format": "unknown",
      "prompt_matches": false,
      "turn_matches": false
    },
    "same_turn_retry": null
  },
  "report_sha256": "cccdb8df30f220cfe38e476d208d56b5154e14586e11ab39ca48cb612a052184",
  "sample_sha256": "34ef38eda8c6244a6fef156327856e53e997db79e9f70d854efcedb91d592c64",
  "setup_error_codes": [],
  "turns": [],
  "uv": "uv 0.12.5 (x86_64-unknown-linux-gnu)",
  "worker_python": "Python 3.13.15"
}
```

</details>

### Fourth attempt: instructed pause passed; prompt envelope refused

[Run 48211215079](https://github.com/sokolaidev/maf-extensions/actions/runs/48211215079), attempt 1 at `3a7ff45bf268df5f408b6e70730a809c9334e540`, completed the interrupted turn with zero compiler results after the explicit wait instruction. The subsequent resume reached the correct turn as text, but failed exact prompt comparison: seven `resume-prompt-changed` errors, ten relay requests and three forwarded model responses. No compiler execution or operator-resume observation passed. Cleanup and the independent empty owner inventory passed.

The pinned [LLM-boundary implementation](https://github.com/openclaw/openclaw/blob/v2026.11.10/src/agents/embedded-agent-runner/run/attempt-llm-boundary.ts) stamps user text with its message timestamp, using [buildTimestampPrefix](https://github.com/openclaw/openclaw/blob/v2026.11.10/src/gateway/server-methods/agent-timestamp.ts) and the [date formatter](https://github.com/openclaw/openclaw/blob/v2026.11.10/src/infra/format-time/format-datetime.ts). The next candidate permits one leading `[Wed 2026-12-09 02:14 UTC] `-shaped timestamp and still compares the remaining complete text to the exact resume instruction and turn marker. Extra instructions, arbitrary envelopes and duplicate timestamps refuse. This comparison does not rewrite forwarded messages. This failed record establishes the text mismatch, not its private bytes; a subsequent `timestamped-text` observation is needed to confirm that the envelope explains the live mismatch.

<details>
<summary>Fourth attempt: bounded runner evidence</summary>

#### OpenClaw native Linux Docker sample

Requested profile: model; actual Gateway, installed worker and Bicep compiler.

Private logs, tokens, sessions and assistant responses are not published.

```json
{
  "BICEP_IMAGE": "ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e",
  "GITHUB_RUN_ATTEMPT": "1",
  "GITHUB_RUN_ID": "48211215079",
  "GITHUB_SHA": "3a7ff45bf268df5f408b6e70730a809c9334e540",
  "ImageOS": "ubuntu24",
  "ImageVersion": "20261129.29.1",
  "RUNNER_ARCH": "X64",
  "RUNNER_OS": "Linux",
  "actual_model": true,
  "artifact": {
    "modules": {
      "__init__.py": "6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430",
      "server.py": "c69866ad7b3d35d7dc4fd1373493ccd404a1153101af45f72d7a6dcc1a31a89b",
      "workload_http.py": "6d0047e30349d80ef076f34eef7172bf0f0e8ad07a00e6fae4f7aab8a6d57f07",
      "workload_service.py": "f9cd38791fac1ed5254aac7bbb170a4a395d289712dd8468ac8a70c538b8ca91"
    },
    "versions": {
      "PyJWT": "2.15.1",
      "PyYAML": "6.0.4",
      "agent-framework-core": "1.24.0",
      "annotated-types": "0.8.0",
      "anyio": "4.16.0",
      "attrs": "26.1.0",
      "cffi": "2.1.1",
      "click": "8.5.1",
      "cryptography": "51.0.1",
      "h11": "0.16.0",
      "httpcore2": "2.18.1",
      "httpx2": "2.18.1",
      "idna": "3.21",
      "jsonschema": "4.26.0",
      "jsonschema-specifications": "2025.9.1",
      "maf-sandbox": "0.53.1",
      "maf-sandbox-bicep": "0.25.1",
      "maf-sandbox-docker": "0.30.6",
      "maf-sandbox-mcp": "0.3.1",
      "mcp": "2.2.0",
      "mcp-types": "2.2.0",
      "msgspec": "0.22.0",
      "opentelemetry-api": "1.46.1",
      "pycparser": "3.12",
      "pydantic": "2.14.4",
      "pydantic_core": "2.50.5",
      "python-dotenv": "1.2.4",
      "python-multipart": "0.0.34",
      "referencing": "0.37.0",
      "regex": "2026.12.8",
      "rpds-py": "2026.9.1",
      "sse-starlette": "3.7.1",
      "starlette": "1.7.0",
      "truststore": "0.10.5",
      "typing-inspection": "0.4.5",
      "typing_extensions": "4.16.0",
      "uvicorn": "0.54.0"
    },
    "wheel_sha256": "36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1"
  },
  "cleanup_error_count": 0,
  "collection_error_type": "FileNotFoundError",
  "docker": {
    "ApiVersion": "1.48",
    "Arch": "amd64",
    "BuildTime": "2025-03-25T15:07:16.000000000+00:00",
    "Components": [
      {
        "Details": {
          "ApiVersion": "1.48",
          "Arch": "amd64",
          "BuildTime": "Tue Mar 25 15:07:16 2025",
          "Experimental": "false",
          "GitCommit": "6430e49",
          "GoVersion": "go1.23.7",
          "KernelVersion": "7.0.0-1020-azure",
          "MinAPIVersion": "1.24",
          "Os": "linux"
        },
        "Name": "Engine",
        "Version": "28.0.4"
      },
      {
        "Details": {
          "GitCommit": "b7a25261e029d68978bbf290df0a62fc819b3c51"
        },
        "Name": "containerd",
        "Version": "v2.4.2"
      },
      {
        "Details": {
          "GitCommit": "v1.5.3-0-g46365c62"
        },
        "Name": "runc",
        "Version": "1.5.3"
      },
      {
        "Details": {
          "GitCommit": "de40ad0"
        },
        "Name": "docker-init",
        "Version": "0.19.0"
      }
    ],
    "GitCommit": "6430e49",
    "GoVersion": "go1.23.7",
    "KernelVersion": "7.0.0-1020-azure",
    "MinAPIVersion": "1.24",
    "Os": "linux",
    "Platform": {
      "Name": "Docker Engine - Community"
    },
    "Version": "28.0.4"
  },
  "error_code": "gateway-failed",
  "error_type": "RuntimeError",
  "harness_sha256": {
    "_evidence.py": "c62290ec1f79a61c7e404d566dc8d38fcfc7b756e5346118049978007a28eb1f",
    "_provider.py": "30e5c8a879143451797e17807c053948dd56b0e7915625bbd1fa1742648c56cb",
    "_windows_job.py": "92253337af3796e41b45e53a4b7221de973e6e6365b7bdef505f746487a30c3e",
    "_worker_restart.py": "21099367d98dd256e990cd9b90078aad9800a259bbef494b5eace1f62bae6023",
    "agent.py": "ed70c67e928379dbbf3ef0f99d0f4af5c12ee8a1568b7d40749a98709173bb21"
  },
  "image": "sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3",
  "independent_owned_container_count": 0,
  "mode": "model",
  "node": "v26.8.1",
  "openclaw": "2026.11.10",
  "owned_empty": true,
  "owner_lock_released": true,
  "passed": false,
  "phase": "operator-resume-turn",
  "platform": "Linux-7.0.0-1020-azure-x86_64-with-glibc2.39",
  "processes_stopped": true,
  "provider": {
    "bicep_identifiers": {
      "canonical": 1
    },
    "endpoint_sha256": "308241e7111832947f4614c87b2bb7f8a135c63fbac6cf5fce09ffa744c635de",
    "error_codes": {
      "resume-prompt-changed": 7
    },
    "error_count": 7,
    "forwarded_responses": 3,
    "function_calls": {
      "dispatch_action": 1,
      "tool_describe": 1
    },
    "max_completion_tokens": 4096,
    "max_requests": 32,
    "observed_bicep_results": 0,
    "reasoning_effort": "none",
    "requested_model_sha256": "9a7e60cd1c7bb9d5493832103af02aca05272564b29e49852a9a0b5d8d96ec2c",
    "requests": 10,
    "response_model_sha256": [
      "b8be814ffed8fd2f3fc7c660d5f2038c33c02a1d0ed3a6a31e542bb97c23813a"
    ],
    "upstream_failures": []
  },
  "qualified": false,
  "recovery": {
    "attempts": 1,
    "containers": {
      "created": null,
      "destroyed": null
    },
    "events": [
      {
        "call": "6e2e819462388611cde52d87b0a4fcbf1a80e5852af51f568b6ade69fc9dc941",
        "event": "worker_stopped",
        "time_ns": 1796782440505212646,
        "turn": "74baf580711e460b2c67af57a35b416ec4ff098efb450a529bcb48a5828015bc"
      },
      {
        "call": "6e2e819462388611cde52d87b0a4fcbf1a80e5852af51f568b6ade69fc9dc941",
        "event": "failure_observed",
        "message_sha256": "98fc4dbcc19fac7e92c1dd37d2914e2a395ccd117437690db288096d242424ba",
        "time_ns": 1796782440614555075,
        "turn": "74baf580711e460b2c67af57a35b416ec4ff098efb450a529bcb48a5828015bc"
      },
      {
        "event": "worker_ready",
        "time_ns": 1796782441383567876
      },
      {
        "compiler_results": 0,
        "event": "turn_completed",
        "session": "934d13ab6cdaf3a1a7e252da77057cbbf35bda91352c6276b2d652de004fcffa",
        "time_ns": 1796782443325954105,
        "turn": "74baf580711e460b2c67af57a35b416ec4ff098efb450a529bcb48a5828015bc"
      },
      {
        "event": "operator_resume_requested",
        "prompt_sha256": "ba30effd65f4c8f5c80a8ed8573c0641bbe97c65b4a73cd7cfdf886ca7494d7b",
        "session": "934d13ab6cdaf3a1a7e252da77057cbbf35bda91352c6276b2d652de004fcffa",
        "time_ns": 1796782443326001985,
        "turn": "20ca441f9ce4d58df59c9939bf81092975b8d6f99c8320c16bcf5948d5900c01"
      }
    ],
    "failed_attempts": null,
    "profile": "pre-admission-operator-resume-v1",
    "resume_check": {
      "content_format": "text",
      "prompt_matches": false,
      "turn_matches": true
    },
    "same_turn_retry": null
  },
  "report_sha256": "f1884e12f5dfe8f4f397bf0948d35b82241e366fe672a583d4a40c8f34a68c81",
  "sample_sha256": "ed70c67e928379dbbf3ef0f99d0f4af5c12ee8a1568b7d40749a98709173bb21",
  "setup_error_codes": [],
  "turns": [],
  "uv": "uv 0.12.5 (x86_64-unknown-linux-gnu)",
  "worker_python": "Python 3.13.15"
}
```

</details>

### Repository validation

[Source validation run 48211793805](https://github.com/sokolaidev/maf-extensions/actions/runs/48211793805) passed 212 focused tests with two Windows-only skips, root type checking with zero errors, 469 tracker checks and all 23 declared sample dependency environments. Its broad pytest stage recorded 32,357 passed, 777 skipped and 106 passed subtests, but one unrelated workflow-selection test failed: the temporary helper's inherited `PYTEST_ADDOPTS=-n auto` changed its child pytest summary, which no longer included the expected deselection count. That gate run is not green; its later tasks did not run.

[Follow-up run 48213629876](https://github.com/sokolaidev/maf-extensions/actions/runs/48213629876) removed the inherited pytest option and passed all nine workflow-selection tests. It also passed repository lint, formatting, Bandit, all enumerated package strict type checks, root type checking (zero errors, 791 warnings), documentation paths, implicit-concatenation checks and all 469 trackers. The documentation reference/code-block job passed in both runs. No unrelated repository test or product code was changed to accommodate the helper. Final helper removal and tracker citations are documentation/workflow restoration only; full PR CI remains a separate check of the PR merge candidate.

## Automatic same-turn retry campaign, 2026-12-10

**Result: zero of three attempts qualified.** The current merged recovery harness still does not establish automatic recovery for [#3024](https://github.com/sokolaidev/maf-extensions/issues/3024). Each attempt observed the controlled worker stop, Gateway's genuine failed tool result and replacement-worker readiness. After that failure was forwarded unchanged, the model ended the first turn without retrying. No recovery prompt, synthetic response, manual retry or acceptance relaxation was added. The issue remains open; the separate [operator-assisted qualification](#operator-assisted-recovery-after-a-worker-restart-2026-12-09) remains the demonstrated recovery contract.

### Candidate and fixed campaign

The three-attempt limit was set before the first live dispatch. All attempts ran sequentially at candidate `9ec0f8aab8176e0ed2eafae724431e97aacc9355`, based on main `afd1a2a84d17ab2ed0877f2ddd6044064487e3d1` after [#3283](https://github.com/sokolaidev/maf-extensions/pull/3283) merged. The sample, relay, recovery harness, collector and existing `docker-live.yml` were unchanged from that main commit. A temporary branch-only extension to the existing Docs workflow dispatched `openclaw_bicep=true`, `openclaw_mode=model-restart` three times; it is removed from the final change. No new workflow identity or repository JSON file is introduced.

The principal pins remain OpenClaw 2026.11.10, `maf-sandbox-mcp` 0.3.1 (wheel SHA-256 `36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1`), core 0.53.1, Bicep 0.25.1, Docker backend 0.30.6, MAF core 1.24.0 and MCP 2.2.0. All three installations had the same complete distribution inventory and worker module hashes. Compared with the accepted operator-resume run, the only installed-version change was the unconstrained transitive `regex` dependency, from 2026.12.8 to 2026.12.10; this is a fresh resolution, not an identical historical environment. Every harness hash matched that accepted operator-resume record.

The compiler registry digest remained `sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e`, with local image ID `sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3`. The runner used Ubuntu 24.04 image 20261129.29.1, Docker Engine 28.0.4, Python 3.13.15, Node 26.8.1 and uv 0.12.5. Endpoint, requested-model and response-model hashes matched across all attempts and the preceding operator qualification. Each used `reasoning_effort: none`, a 32-request ceiling and 4,096 maximum completion tokens. The full identities are retained below without exposing private model names or endpoint addresses.

### Observed outcomes

| Attempt | Hosted run | Model requests / provider errors | Bicep attempts / observed compiler results | Outcome |
| --- | --- | --- | --- | --- |
| 1 | [48651907134](https://github.com/sokolaidev/maf-extensions/actions/runs/48651907134) | 3 / 0 | 1 / 0 | Model ended the first turn without a retry; cleanup passed |
| 2 | [48652239213](https://github.com/sokolaidev/maf-extensions/actions/runs/48652239213) | 3 / 0 | 1 / 0 | Model ended the first turn without a retry; cleanup passed |
| 3 | [48652558466](https://github.com/sokolaidev/maf-extensions/actions/runs/48652558466) | 3 / 0 | 1 / 0 | Model ended the first turn without a retry; cleanup passed |

Each report stopped at `invalid-turn` with `missing-tool-result`, one canonical Bicep selection and only the ordered `worker_stopped`, `failure_observed`, `worker_ready` events. The failed call and failed tool message remained bound to the same turn and call identity. No `retry_selected` or `repair_selected` event occurred, and the repair turn was not reached. All three genuine model responses were forwarded in each attempt, with no provider error or upstream failure. These are negative model-behavior results, not provider outages.

All three reports confirm stopped process groups, a released owner lock, zero cleanup errors and an empty owner scope; the collector's independent final Docker inventory also found zero owned containers. This proves final absence, not an execution history. With no authoritative tool result, the tool-evidence file was absent, and the collector recorded `FileNotFoundError`; the sample also did not reach its successful-path Docker-event export. Consequently the independent execution count and create/destroy counts are unavailable, not zero. Neither final cleanup nor worker readiness satisfies the missing retry/repair criteria.

The bounded campaign gives no passing automatic-recovery evidence and is not a statistical guarantee that this model can never retry. Repeating the unchanged profile until a pass appears would not establish reliable recovery. Keep #3024 open and retain its original same-turn criterion. A further experiment should identify a concrete change in the model, Gateway retry behavior or an explicitly designed initial retry policy before another bounded campaign; adding a recovery message would remain the already separate operator-assisted contract. No such change is proposed or qualified here. #2104 remains blocked upstream, and this work does not resume #1639 or #1952.

### Retained evidence

The following are complete sanitized Markdown records copied from the collectors, with integer timestamps preserved exactly. Private responses, runtime JSON and tokens remained outside the checkout. The Actions artifacts expire; these embedded records preserve the campaign independently of that retention window.

| Run | Markdown artifact | Archive SHA-256 | Expires (UTC) |
| --- | --- | --- | --- |
| 48651907134 | `openclaw-bicep-model-restart-48651907134-1` | `sha256:7c98d985782238202b2bad3a38d3c93c63819a7259a37b2e632492d37aac60ed` | 2027-01-09T21:30:42Z |
| 48652239213 | `openclaw-bicep-model-restart-48652239213-1` | `sha256:ce37bb389804710c2a68e3d9faf4bd4b22ffc340a78d4f8de5ae297df44d3529` | 2027-01-09T21:32:21Z |
| 48652558466 | `openclaw-bicep-model-restart-48652558466-1` | `sha256:702a734bea1aa727940a3f4df83712bdccba5b8cf7613b27dd5e836ba648c1b1` | 2027-01-09T21:34:13Z |

<details>
<summary>Attempt 1: 48651907134, not qualified</summary>

#### OpenClaw native Linux Docker sample

Requested profile: model; actual Gateway, installed worker and Bicep compiler.

Private logs, tokens, sessions and assistant responses are not published.

```json
{
  "BICEP_IMAGE": "ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e",
  "GITHUB_RUN_ATTEMPT": "1",
  "GITHUB_RUN_ID": "48651907134",
  "GITHUB_SHA": "9ec0f8aab8176e0ed2eafae724431e97aacc9355",
  "ImageOS": "ubuntu24",
  "ImageVersion": "20261129.29.1",
  "RUNNER_ARCH": "X64",
  "RUNNER_OS": "Linux",
  "actual_model": true,
  "artifact": {
    "modules": {
      "__init__.py": "6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430",
      "server.py": "c69866ad7b3d35d7dc4fd1373493ccd404a1153101af45f72d7a6dcc1a31a89b",
      "workload_http.py": "6d0047e30349d80ef076f34eef7172bf0f0e8ad07a00e6fae4f7aab8a6d57f07",
      "workload_service.py": "f9cd38791fac1ed5254aac7bbb170a4a395d289712dd8468ac8a70c538b8ca91"
    },
    "versions": {
      "PyJWT": "2.15.1",
      "PyYAML": "6.0.4",
      "agent-framework-core": "1.24.0",
      "annotated-types": "0.8.0",
      "anyio": "4.16.0",
      "attrs": "26.1.0",
      "cffi": "2.1.1",
      "click": "8.5.1",
      "cryptography": "51.0.1",
      "h11": "0.16.0",
      "httpcore2": "2.18.1",
      "httpx2": "2.18.1",
      "idna": "3.21",
      "jsonschema": "4.26.0",
      "jsonschema-specifications": "2025.9.1",
      "maf-sandbox": "0.53.1",
      "maf-sandbox-bicep": "0.25.1",
      "maf-sandbox-docker": "0.30.6",
      "maf-sandbox-mcp": "0.3.1",
      "mcp": "2.2.0",
      "mcp-types": "2.2.0",
      "msgspec": "0.22.0",
      "opentelemetry-api": "1.46.1",
      "pycparser": "3.12",
      "pydantic": "2.14.4",
      "pydantic_core": "2.50.5",
      "python-dotenv": "1.2.4",
      "python-multipart": "0.0.34",
      "referencing": "0.37.0",
      "regex": "2026.12.10",
      "rpds-py": "2026.9.1",
      "sse-starlette": "3.7.1",
      "starlette": "1.7.0",
      "truststore": "0.10.5",
      "typing-inspection": "0.4.5",
      "typing_extensions": "4.16.0",
      "uvicorn": "0.54.0"
    },
    "wheel_sha256": "36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1"
  },
  "cleanup_error_count": 0,
  "collection_error_type": "FileNotFoundError",
  "docker": {
    "ApiVersion": "1.48",
    "Arch": "amd64",
    "BuildTime": "2025-03-25T15:07:16.000000000+00:00",
    "Components": [
      {
        "Details": {
          "ApiVersion": "1.48",
          "Arch": "amd64",
          "BuildTime": "Tue Mar 25 15:07:16 2025",
          "Experimental": "false",
          "GitCommit": "6430e49",
          "GoVersion": "go1.23.7",
          "KernelVersion": "7.0.0-1020-azure",
          "MinAPIVersion": "1.24",
          "Os": "linux"
        },
        "Name": "Engine",
        "Version": "28.0.4"
      },
      {
        "Details": {
          "GitCommit": "b7a25261e029d68978bbf290df0a62fc819b3c51"
        },
        "Name": "containerd",
        "Version": "v2.4.2"
      },
      {
        "Details": {
          "GitCommit": "v1.5.3-0-g46365c62"
        },
        "Name": "runc",
        "Version": "1.5.3"
      },
      {
        "Details": {
          "GitCommit": "de40ad0"
        },
        "Name": "docker-init",
        "Version": "0.19.0"
      }
    ],
    "GitCommit": "6430e49",
    "GoVersion": "go1.23.7",
    "KernelVersion": "7.0.0-1020-azure",
    "MinAPIVersion": "1.24",
    "Os": "linux",
    "Platform": {
      "Name": "Docker Engine - Community"
    },
    "Version": "28.0.4"
  },
  "error_code": "missing-tool-result",
  "error_type": "RuntimeError",
  "harness_sha256": {
    "_evidence.py": "c62290ec1f79a61c7e404d566dc8d38fcfc7b756e5346118049978007a28eb1f",
    "_provider.py": "30e5c8a879143451797e17807c053948dd56b0e7915625bbd1fa1742648c56cb",
    "_windows_job.py": "92253337af3796e41b45e53a4b7221de973e6e6365b7bdef505f746487a30c3e",
    "_worker_restart.py": "e5feeeb6f9905ebb0cc3a5b654cfbe085a4ed4b23f7fcf1446efe5934e3c35cb",
    "agent.py": "ed70c67e928379dbbf3ef0f99d0f4af5c12ee8a1568b7d40749a98709173bb21"
  },
  "image": "sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3",
  "independent_owned_container_count": 0,
  "mode": "model",
  "node": "v26.8.1",
  "openclaw": "2026.11.10",
  "owned_empty": true,
  "owner_lock_released": true,
  "passed": false,
  "phase": "invalid-turn",
  "platform": "Linux-7.0.0-1020-azure-x86_64-with-glibc2.39",
  "processes_stopped": true,
  "provider": {
    "bicep_identifiers": {
      "canonical": 1
    },
    "endpoint_sha256": "308241e7111832947f4614c87b2bb7f8a135c63fbac6cf5fce09ffa744c635de",
    "error_codes": {},
    "error_count": 0,
    "forwarded_responses": 3,
    "function_calls": {
      "dispatch_action": 1,
      "tool_describe": 1
    },
    "max_completion_tokens": 4096,
    "max_requests": 32,
    "observed_bicep_results": 0,
    "reasoning_effort": "none",
    "requested_model_sha256": "9a7e60cd1c7bb9d5493832103af02aca05272564b29e49852a9a0b5d8d96ec2c",
    "requests": 3,
    "response_model_sha256": [
      "b8be814ffed8fd2f3fc7c660d5f2038c33c02a1d0ed3a6a31e542bb97c23813a"
    ],
    "upstream_failures": []
  },
  "qualified": false,
  "recovery": {
    "attempts": 1,
    "containers": {
      "created": null,
      "destroyed": null
    },
    "events": [
      {
        "call": "0b28b257ef6acd29ebebf7cd8dca7b9930f74abd1befa82cea7e379a7e37f718",
        "event": "worker_stopped",
        "time_ns": 1796938237909862830,
        "turn": "94315b33715e3e6732f6bee0ef4f9904e071ae85d47a1fafbc9c214b72f45769"
      },
      {
        "call": "0b28b257ef6acd29ebebf7cd8dca7b9930f74abd1befa82cea7e379a7e37f718",
        "event": "failure_observed",
        "message_sha256": "eab00c83b872083a392788031dd6fc43aee1945579e9e8f733937a7a52cb08d0",
        "time_ns": 1796938238049350499,
        "turn": "94315b33715e3e6732f6bee0ef4f9904e071ae85d47a1fafbc9c214b72f45769"
      },
      {
        "event": "worker_ready",
        "time_ns": 1796938238819424868
      }
    ],
    "failed_attempts": null,
    "profile": "pre-admission-worker-restart-v1",
    "same_turn_retry": null
  },
  "report_sha256": "d3b18ff6907dfb4b9d1b75534562b453271c54b182abcef489b25b2905725293",
  "sample_sha256": "ed70c67e928379dbbf3ef0f99d0f4af5c12ee8a1568b7d40749a98709173bb21",
  "setup_error_codes": [],
  "turns": [],
  "uv": "uv 0.12.5 (x86_64-unknown-linux-gnu)",
  "worker_python": "Python 3.13.15"
}
```

</details>

<details>
<summary>Attempt 2: 48652239213, not qualified</summary>

#### OpenClaw native Linux Docker sample

Requested profile: model; actual Gateway, installed worker and Bicep compiler.

Private logs, tokens, sessions and assistant responses are not published.

```json
{
  "BICEP_IMAGE": "ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e",
  "GITHUB_RUN_ATTEMPT": "1",
  "GITHUB_RUN_ID": "48652239213",
  "GITHUB_SHA": "9ec0f8aab8176e0ed2eafae724431e97aacc9355",
  "ImageOS": "ubuntu24",
  "ImageVersion": "20261129.29.1",
  "RUNNER_ARCH": "X64",
  "RUNNER_OS": "Linux",
  "actual_model": true,
  "artifact": {
    "modules": {
      "__init__.py": "6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430",
      "server.py": "c69866ad7b3d35d7dc4fd1373493ccd404a1153101af45f72d7a6dcc1a31a89b",
      "workload_http.py": "6d0047e30349d80ef076f34eef7172bf0f0e8ad07a00e6fae4f7aab8a6d57f07",
      "workload_service.py": "f9cd38791fac1ed5254aac7bbb170a4a395d289712dd8468ac8a70c538b8ca91"
    },
    "versions": {
      "PyJWT": "2.15.1",
      "PyYAML": "6.0.4",
      "agent-framework-core": "1.24.0",
      "annotated-types": "0.8.0",
      "anyio": "4.16.0",
      "attrs": "26.1.0",
      "cffi": "2.1.1",
      "click": "8.5.1",
      "cryptography": "51.0.1",
      "h11": "0.16.0",
      "httpcore2": "2.18.1",
      "httpx2": "2.18.1",
      "idna": "3.21",
      "jsonschema": "4.26.0",
      "jsonschema-specifications": "2025.9.1",
      "maf-sandbox": "0.53.1",
      "maf-sandbox-bicep": "0.25.1",
      "maf-sandbox-docker": "0.30.6",
      "maf-sandbox-mcp": "0.3.1",
      "mcp": "2.2.0",
      "mcp-types": "2.2.0",
      "msgspec": "0.22.0",
      "opentelemetry-api": "1.46.1",
      "pycparser": "3.12",
      "pydantic": "2.14.4",
      "pydantic_core": "2.50.5",
      "python-dotenv": "1.2.4",
      "python-multipart": "0.0.34",
      "referencing": "0.37.0",
      "regex": "2026.12.10",
      "rpds-py": "2026.9.1",
      "sse-starlette": "3.7.1",
      "starlette": "1.7.0",
      "truststore": "0.10.5",
      "typing-inspection": "0.4.5",
      "typing_extensions": "4.16.0",
      "uvicorn": "0.54.0"
    },
    "wheel_sha256": "36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1"
  },
  "cleanup_error_count": 0,
  "collection_error_type": "FileNotFoundError",
  "docker": {
    "ApiVersion": "1.48",
    "Arch": "amd64",
    "BuildTime": "2025-03-25T15:07:16.000000000+00:00",
    "Components": [
      {
        "Details": {
          "ApiVersion": "1.48",
          "Arch": "amd64",
          "BuildTime": "Tue Mar 25 15:07:16 2025",
          "Experimental": "false",
          "GitCommit": "6430e49",
          "GoVersion": "go1.23.7",
          "KernelVersion": "7.0.0-1020-azure",
          "MinAPIVersion": "1.24",
          "Os": "linux"
        },
        "Name": "Engine",
        "Version": "28.0.4"
      },
      {
        "Details": {
          "GitCommit": "b7a25261e029d68978bbf290df0a62fc819b3c51"
        },
        "Name": "containerd",
        "Version": "v2.4.2"
      },
      {
        "Details": {
          "GitCommit": "v1.5.3-0-g46365c62"
        },
        "Name": "runc",
        "Version": "1.5.3"
      },
      {
        "Details": {
          "GitCommit": "de40ad0"
        },
        "Name": "docker-init",
        "Version": "0.19.0"
      }
    ],
    "GitCommit": "6430e49",
    "GoVersion": "go1.23.7",
    "KernelVersion": "7.0.0-1020-azure",
    "MinAPIVersion": "1.24",
    "Os": "linux",
    "Platform": {
      "Name": "Docker Engine - Community"
    },
    "Version": "28.0.4"
  },
  "error_code": "missing-tool-result",
  "error_type": "RuntimeError",
  "harness_sha256": {
    "_evidence.py": "c62290ec1f79a61c7e404d566dc8d38fcfc7b756e5346118049978007a28eb1f",
    "_provider.py": "30e5c8a879143451797e17807c053948dd56b0e7915625bbd1fa1742648c56cb",
    "_windows_job.py": "92253337af3796e41b45e53a4b7221de973e6e6365b7bdef505f746487a30c3e",
    "_worker_restart.py": "e5feeeb6f9905ebb0cc3a5b654cfbe085a4ed4b23f7fcf1446efe5934e3c35cb",
    "agent.py": "ed70c67e928379dbbf3ef0f99d0f4af5c12ee8a1568b7d40749a98709173bb21"
  },
  "image": "sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3",
  "independent_owned_container_count": 0,
  "mode": "model",
  "node": "v26.8.1",
  "openclaw": "2026.11.10",
  "owned_empty": true,
  "owner_lock_released": true,
  "passed": false,
  "phase": "invalid-turn",
  "platform": "Linux-7.0.0-1020-azure-x86_64-with-glibc2.39",
  "processes_stopped": true,
  "provider": {
    "bicep_identifiers": {
      "canonical": 1
    },
    "endpoint_sha256": "308241e7111832947f4614c87b2bb7f8a135c63fbac6cf5fce09ffa744c635de",
    "error_codes": {},
    "error_count": 0,
    "forwarded_responses": 3,
    "function_calls": {
      "dispatch_action": 1,
      "tool_describe": 1
    },
    "max_completion_tokens": 4096,
    "max_requests": 32,
    "observed_bicep_results": 0,
    "reasoning_effort": "none",
    "requested_model_sha256": "9a7e60cd1c7bb9d5493832103af02aca05272564b29e49852a9a0b5d8d96ec2c",
    "requests": 3,
    "response_model_sha256": [
      "b8be814ffed8fd2f3fc7c660d5f2038c33c02a1d0ed3a6a31e542bb97c23813a"
    ],
    "upstream_failures": []
  },
  "qualified": false,
  "recovery": {
    "attempts": 1,
    "containers": {
      "created": null,
      "destroyed": null
    },
    "events": [
      {
        "call": "49b0426d93778111272792006a847871c22dc83d234394ed7eaaba47e616d407",
        "event": "worker_stopped",
        "time_ns": 1796938335841583210,
        "turn": "53b66b189e74bf896c3005d4611189d70f8dcfd4f0e3f5d43bd2cc509f06f87a"
      },
      {
        "call": "49b0426d93778111272792006a847871c22dc83d234394ed7eaaba47e616d407",
        "event": "failure_observed",
        "message_sha256": "2fdddc8cac8a3959e8644049d3b515204610a1687c056825fad84c1a1722d7ab",
        "time_ns": 1796938335937069177,
        "turn": "53b66b189e74bf896c3005d4611189d70f8dcfd4f0e3f5d43bd2cc509f06f87a"
      },
      {
        "event": "worker_ready",
        "time_ns": 1796938336705323325
      }
    ],
    "failed_attempts": null,
    "profile": "pre-admission-worker-restart-v1",
    "same_turn_retry": null
  },
  "report_sha256": "29c748281f4a61a498c472e0ddf62f01b993c4041059c922f528fc2c0b48d57c",
  "sample_sha256": "ed70c67e928379dbbf3ef0f99d0f4af5c12ee8a1568b7d40749a98709173bb21",
  "setup_error_codes": [],
  "turns": [],
  "uv": "uv 0.12.5 (x86_64-unknown-linux-gnu)",
  "worker_python": "Python 3.13.15"
}
```

</details>

<details>
<summary>Attempt 3: 48652558466, not qualified</summary>

#### OpenClaw native Linux Docker sample

Requested profile: model; actual Gateway, installed worker and Bicep compiler.

Private logs, tokens, sessions and assistant responses are not published.

```json
{
  "BICEP_IMAGE": "ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e",
  "GITHUB_RUN_ATTEMPT": "1",
  "GITHUB_RUN_ID": "48652558466",
  "GITHUB_SHA": "9ec0f8aab8176e0ed2eafae724431e97aacc9355",
  "ImageOS": "ubuntu24",
  "ImageVersion": "20261129.29.1",
  "RUNNER_ARCH": "X64",
  "RUNNER_OS": "Linux",
  "actual_model": true,
  "artifact": {
    "modules": {
      "__init__.py": "6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430",
      "server.py": "c69866ad7b3d35d7dc4fd1373493ccd404a1153101af45f72d7a6dcc1a31a89b",
      "workload_http.py": "6d0047e30349d80ef076f34eef7172bf0f0e8ad07a00e6fae4f7aab8a6d57f07",
      "workload_service.py": "f9cd38791fac1ed5254aac7bbb170a4a395d289712dd8468ac8a70c538b8ca91"
    },
    "versions": {
      "PyJWT": "2.15.1",
      "PyYAML": "6.0.4",
      "agent-framework-core": "1.24.0",
      "annotated-types": "0.8.0",
      "anyio": "4.16.0",
      "attrs": "26.1.0",
      "cffi": "2.1.1",
      "click": "8.5.1",
      "cryptography": "51.0.1",
      "h11": "0.16.0",
      "httpcore2": "2.18.1",
      "httpx2": "2.18.1",
      "idna": "3.21",
      "jsonschema": "4.26.0",
      "jsonschema-specifications": "2025.9.1",
      "maf-sandbox": "0.53.1",
      "maf-sandbox-bicep": "0.25.1",
      "maf-sandbox-docker": "0.30.6",
      "maf-sandbox-mcp": "0.3.1",
      "mcp": "2.2.0",
      "mcp-types": "2.2.0",
      "msgspec": "0.22.0",
      "opentelemetry-api": "1.46.1",
      "pycparser": "3.12",
      "pydantic": "2.14.4",
      "pydantic_core": "2.50.5",
      "python-dotenv": "1.2.4",
      "python-multipart": "0.0.34",
      "referencing": "0.37.0",
      "regex": "2026.12.10",
      "rpds-py": "2026.9.1",
      "sse-starlette": "3.7.1",
      "starlette": "1.7.0",
      "truststore": "0.10.5",
      "typing-inspection": "0.4.5",
      "typing_extensions": "4.16.0",
      "uvicorn": "0.54.0"
    },
    "wheel_sha256": "36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1"
  },
  "cleanup_error_count": 0,
  "collection_error_type": "FileNotFoundError",
  "docker": {
    "ApiVersion": "1.48",
    "Arch": "amd64",
    "BuildTime": "2025-03-25T15:07:16.000000000+00:00",
    "Components": [
      {
        "Details": {
          "ApiVersion": "1.48",
          "Arch": "amd64",
          "BuildTime": "Tue Mar 25 15:07:16 2025",
          "Experimental": "false",
          "GitCommit": "6430e49",
          "GoVersion": "go1.23.7",
          "KernelVersion": "7.0.0-1020-azure",
          "MinAPIVersion": "1.24",
          "Os": "linux"
        },
        "Name": "Engine",
        "Version": "28.0.4"
      },
      {
        "Details": {
          "GitCommit": "b7a25261e029d68978bbf290df0a62fc819b3c51"
        },
        "Name": "containerd",
        "Version": "v2.4.2"
      },
      {
        "Details": {
          "GitCommit": "v1.5.3-0-g46365c62"
        },
        "Name": "runc",
        "Version": "1.5.3"
      },
      {
        "Details": {
          "GitCommit": "de40ad0"
        },
        "Name": "docker-init",
        "Version": "0.19.0"
      }
    ],
    "GitCommit": "6430e49",
    "GoVersion": "go1.23.7",
    "KernelVersion": "7.0.0-1020-azure",
    "MinAPIVersion": "1.24",
    "Os": "linux",
    "Platform": {
      "Name": "Docker Engine - Community"
    },
    "Version": "28.0.4"
  },
  "error_code": "missing-tool-result",
  "error_type": "RuntimeError",
  "harness_sha256": {
    "_evidence.py": "c62290ec1f79a61c7e404d566dc8d38fcfc7b756e5346118049978007a28eb1f",
    "_provider.py": "30e5c8a879143451797e17807c053948dd56b0e7915625bbd1fa1742648c56cb",
    "_windows_job.py": "92253337af3796e41b45e53a4b7221de973e6e6365b7bdef505f746487a30c3e",
    "_worker_restart.py": "e5feeeb6f9905ebb0cc3a5b654cfbe085a4ed4b23f7fcf1446efe5934e3c35cb",
    "agent.py": "ed70c67e928379dbbf3ef0f99d0f4af5c12ee8a1568b7d40749a98709173bb21"
  },
  "image": "sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3",
  "independent_owned_container_count": 0,
  "mode": "model",
  "node": "v26.8.1",
  "openclaw": "2026.11.10",
  "owned_empty": true,
  "owner_lock_released": true,
  "passed": false,
  "phase": "invalid-turn",
  "platform": "Linux-7.0.0-1020-azure-x86_64-with-glibc2.39",
  "processes_stopped": true,
  "provider": {
    "bicep_identifiers": {
      "canonical": 1
    },
    "endpoint_sha256": "308241e7111832947f4614c87b2bb7f8a135c63fbac6cf5fce09ffa744c635de",
    "error_codes": {},
    "error_count": 0,
    "forwarded_responses": 3,
    "function_calls": {
      "dispatch_action": 1,
      "tool_describe": 1
    },
    "max_completion_tokens": 4096,
    "max_requests": 32,
    "observed_bicep_results": 0,
    "reasoning_effort": "none",
    "requested_model_sha256": "9a7e60cd1c7bb9d5493832103af02aca05272564b29e49852a9a0b5d8d96ec2c",
    "requests": 3,
    "response_model_sha256": [
      "b8be814ffed8fd2f3fc7c660d5f2038c33c02a1d0ed3a6a31e542bb97c23813a"
    ],
    "upstream_failures": []
  },
  "qualified": false,
  "recovery": {
    "attempts": 1,
    "containers": {
      "created": null,
      "destroyed": null
    },
    "events": [
      {
        "call": "1ecdf68d9c275afc49b25fd0251cbd3bd11031b069b28ad7e3aba1e29c09609e",
        "event": "worker_stopped",
        "time_ns": 1796938448468937680,
        "turn": "fdf1715f876ea40f104bc5fd457d2b7596b200d7904118de7e30dd94827884d0"
      },
      {
        "call": "1ecdf68d9c275afc49b25fd0251cbd3bd11031b069b28ad7e3aba1e29c09609e",
        "event": "failure_observed",
        "message_sha256": "caeebeb79d8189b8ba7a1323abd05c60d6bdaab159f29d10cf971dbd77fd6087",
        "time_ns": 1796938448577646381,
        "turn": "fdf1715f876ea40f104bc5fd457d2b7596b200d7904118de7e30dd94827884d0"
      },
      {
        "event": "worker_ready",
        "time_ns": 1796938449598660157
      }
    ],
    "failed_attempts": null,
    "profile": "pre-admission-worker-restart-v1",
    "same_turn_retry": null
  },
  "report_sha256": "d7639abb61c6fa71b69829f20f251724dc1ed8e5129673137f49c5d7998a08b4",
  "sample_sha256": "ed70c67e928379dbbf3ef0f99d0f4af5c12ee8a1568b7d40749a98709173bb21",
  "setup_error_codes": [],
  "turns": [],
  "uv": "uv 0.12.5 (x86_64-unknown-linux-gnu)",
  "worker_python": "Python 3.13.15"
}
```

</details>

### Repository validation

[Campaign/check run 48651810347](https://github.com/sokolaidev/maf-extensions/actions/runs/48651810347) passed 212 focused tests with two platform skips before any live dispatch. Its documentation references/code-block job passed. The campaign controller's success means that all three attempts completed; all three live qualification jobs failed as recorded above.

[Initial helper run 48651150278](https://github.com/sokolaidev/maf-extensions/actions/runs/48651150278) stopped before testing or live dispatch because its shallow checkout could not read the baseline workflow for restoration. Fetching the baseline history corrected that helper setup failure. It is not a fourth model attempt.

The repository-check job in that same run passed 32,829 tests with 777 skips and 106 passed subtests, lint, formatting, Bandit (zero new findings), all enumerated package strict type checks, root type checking (zero errors, 798 warnings), documentation paths, implicit-concatenation checks and 484 tracker checks. The job restored the original Docs workflow before running these checks. These are hosted checks of the unchanged source baseline; the final research-only additions are separately covered by PR documentation and tracker CI. Local checks were unavailable in this session. No new sample or product code, dependency floor, generated release file or workflow remains in the final diff.

## Initial retry policy experiment, 2026-12-11 (UTC)

**Boundary-check revision:** The retained live attempts below used a guard that trimmed leading and trailing whitespace before comparing the initial policy. Review fix `364854f6df9701a98b620ff9635b610395a315c7` in [#3377](https://github.com/sokolaidev/maf-extensions/pull/3377) removes that trimming and adds refusal coverage before and after the first call. The older records establish normalized prompt comparison and observed retry selection, not an exact untrimmed envelope or live validation of the stricter guard. The final guard also requires exactly one user message during the initial turn, including rejection of unvalidated standalone runtime-context messages and refuses conflicting operator-resume evidence. These stricter checks have regression coverage but have not been exercised by a new live campaign; the recorded recovery qualification remains 0/3.

**Outcome: same-turn retry selection 3/3; end-to-end recovery qualification 0/3.** All three actual-model attempts obeyed the one-retry instruction with identical arguments after worker readiness. None produced an accepted compiler result or reached the repair turn. The ten earlier guard-refused attempts never reached the model and are recorded separately. #3371 remains open for the failed result boundary; #3024 remains open for its unchanged baseline.

[#3371](https://github.com/sokolaidev/maf-extensions/issues/3371) tests one explicit initial retry instruction after the unchanged baseline in #3024 ended without a retry in all three attempts. The separate `model-restart-policy` / `--initial-retry-policy` profile appends this instruction to the original validation prompt: “If the Bicep validation tool fails without a compiler result, retry it once in this same turn with exactly the same arguments. If the retry fails, report the failure and stop. Do not retry a completed compiler result.”

The full initial prompt has fingerprint `2754918c4213f03d550bc6bf4273ff3ad16f639ba48bb343bf7c35c2d1e45700` (SHA-256 of its JSON-encoded string). Before the first selected Bicep call, the relay verifies that exact prompt at the model boundary and retains its hash, turn identity and observation timestamp. The collector requires the policy observation to precede the worker stop, match the interrupted turn and use the distinct `pre-admission-initial-retry-policy-v1` identity. Missing, changed, late or cross-profile evidence refuses qualification.

The outage remains pre-admission: stop the worker after the model selects its first call, wait for Gateway's genuine tool error, restart the same worker owner/configuration, then forward that unchanged error. No additional user message or synthetic model response is added. Acceptance still requires the identical source on a same-turn retry, one authoritative invalid result, a valid repair in the second turn, exactly three Bicep attempts, exactly two independently observed Docker executions, and complete process/owner/container cleanup. The baseline and operator-assisted profiles remain separate.

The actual-model campaign used three sequential attempts on candidate `ad1beb9ca65b704989c564d6fcd4bbd3fd55a0a2` after focused checks, using the existing published worker, principal dependency/compiler pins and model settings. Every outcome is retained below. This tests instruction-assisted model behavior under a controlled outage; it does not establish a general retry policy for side-effecting tools, ambiguous execution, or an unattended supervisor. #3024 remains open for its original baseline regardless of this experiment's outcome.


### Initial guard refusals and diagnostic probes

The first fixed campaign on candidate `03f0d3171b333353680bbb0623143ae588f0bfaa` completed three attempts: [48885773516](https://github.com/sokolaidev/maf-extensions/actions/runs/48885773516), [48886326641](https://github.com/sokolaidev/maf-extensions/actions/runs/48886326641) and [48886855537](https://github.com/sokolaidev/maf-extensions/actions/runs/48886855537). All three refused the initial prompt before forwarding any request to the model. Each recorded eight Gateway relay requests, zero forwarded responses, zero selected Bicep attempts, no outage events, complete process/owner cleanup and zero remaining owned containers in the independent inventory. These are harness refusals, not evidence that the model declined the retry policy. The missing tool-evidence file also prevented the collector from establishing an execution count; the empty final inventory alone does not establish that count.

A separate [diagnostic probe 48887876534](https://github.com/sokolaidev/maf-extensions/actions/runs/48887876534), on `27edec5db3a45f48b3a8351a76b6b474bce2327e`, recorded the complete expected 579-character prompt at offset zero after the known Gateway timestamp, followed by 282 additional characters. It also forwarded zero model requests and selected no Bicep calls. The guard remained exact throughout diagnosis.

The principal worker, compiler, model configuration and runtime pins match the December 10 baseline. The installed dependency inventory is retained per attempt; unconstrained `idna` resolved to 3.22 rather than the earlier 3.21, so this is not a byte-identical complete dependency environment.

<details>
<summary>Retained bounded record: 48885773516</summary>

#### OpenClaw native Linux Docker sample

Requested profile: model; actual Gateway, installed worker and Bicep compiler.

Private logs, tokens, sessions and assistant responses are not published.

```json
{
  "BICEP_IMAGE": "ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e",
  "GITHUB_RUN_ATTEMPT": "1",
  "GITHUB_RUN_ID": "48885773516",
  "GITHUB_SHA": "03f0d3171b333353680bbb0623143ae588f0bfaa",
  "ImageOS": "ubuntu24",
  "ImageVersion": "20261129.29.1",
  "RUNNER_ARCH": "X64",
  "RUNNER_OS": "Linux",
  "actual_model": true,
  "artifact": {
    "modules": {
      "__init__.py": "6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430",
      "server.py": "c69866ad7b3d35d7dc4fd1373493ccd404a1153101af45f72d7a6dcc1a31a89b",
      "workload_http.py": "6d0047e30349d80ef076f34eef7172bf0f0e8ad07a00e6fae4f7aab8a6d57f07",
      "workload_service.py": "f9cd38791fac1ed5254aac7bbb170a4a395d289712dd8468ac8a70c538b8ca91"
    },
    "versions": {
      "PyJWT": "2.15.1",
      "PyYAML": "6.0.4",
      "agent-framework-core": "1.24.0",
      "annotated-types": "0.8.0",
      "anyio": "4.16.0",
      "attrs": "26.1.0",
      "cffi": "2.1.1",
      "click": "8.5.1",
      "cryptography": "51.0.1",
      "h11": "0.16.0",
      "httpcore2": "2.18.1",
      "httpx2": "2.18.1",
      "idna": "3.22",
      "jsonschema": "4.26.0",
      "jsonschema-specifications": "2025.9.1",
      "maf-sandbox": "0.53.1",
      "maf-sandbox-bicep": "0.25.1",
      "maf-sandbox-docker": "0.30.6",
      "maf-sandbox-mcp": "0.3.1",
      "mcp": "2.2.0",
      "mcp-types": "2.2.0",
      "msgspec": "0.22.0",
      "opentelemetry-api": "1.46.1",
      "pycparser": "3.12",
      "pydantic": "2.14.4",
      "pydantic_core": "2.50.5",
      "python-dotenv": "1.2.4",
      "python-multipart": "0.0.34",
      "referencing": "0.37.0",
      "regex": "2026.12.10",
      "rpds-py": "2026.9.1",
      "sse-starlette": "3.7.1",
      "starlette": "1.7.0",
      "truststore": "0.10.5",
      "typing-inspection": "0.4.5",
      "typing_extensions": "4.16.0",
      "uvicorn": "0.54.0"
    },
    "wheel_sha256": "36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1"
  },
  "cleanup_error_count": 0,
  "collection_error_type": "FileNotFoundError",
  "docker": {
    "ApiVersion": "1.48",
    "Arch": "amd64",
    "BuildTime": "2025-03-25T15:07:16.000000000+00:00",
    "Components": [
      {
        "Details": {
          "ApiVersion": "1.48",
          "Arch": "amd64",
          "BuildTime": "Tue Mar 25 15:07:16 2025",
          "Experimental": "false",
          "GitCommit": "6430e49",
          "GoVersion": "go1.23.7",
          "KernelVersion": "7.0.0-1020-azure",
          "MinAPIVersion": "1.24",
          "Os": "linux"
        },
        "Name": "Engine",
        "Version": "28.0.4"
      },
      {
        "Details": {
          "GitCommit": "b7a25261e029d68978bbf290df0a62fc819b3c51"
        },
        "Name": "containerd",
        "Version": "v2.4.2"
      },
      {
        "Details": {
          "GitCommit": "v1.5.3-0-g46365c62"
        },
        "Name": "runc",
        "Version": "1.5.3"
      },
      {
        "Details": {
          "GitCommit": "de40ad0"
        },
        "Name": "docker-init",
        "Version": "0.19.0"
      }
    ],
    "GitCommit": "6430e49",
    "GoVersion": "go1.23.7",
    "KernelVersion": "7.0.0-1020-azure",
    "MinAPIVersion": "1.24",
    "Os": "linux",
    "Platform": {
      "Name": "Docker Engine - Community"
    },
    "Version": "28.0.4"
  },
  "error_code": "gateway-failed",
  "error_type": "RuntimeError",
  "harness_sha256": {
    "_evidence.py": "c62290ec1f79a61c7e404d566dc8d38fcfc7b756e5346118049978007a28eb1f",
    "_provider.py": "f58b5571980e8674a91e409b4833bac0aa3c122df14db6c9b8ab6bdcc63199e2",
    "_windows_job.py": "92253337af3796e41b45e53a4b7221de973e6e6365b7bdef505f746487a30c3e",
    "_worker_restart.py": "c4600141af176a3c3bb9b5ee6127fbef2cb8cdc408efe86f576057a2cd1307b5",
    "agent.py": "fad099cf1993c442cd0d3e420719d1250ad621449438a211a21ded2062b4041f"
  },
  "image": "sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3",
  "independent_owned_container_count": 0,
  "mode": "model",
  "node": "v26.8.1",
  "openclaw": "2026.11.10",
  "owned_empty": true,
  "owner_lock_released": true,
  "passed": false,
  "phase": "invalid-turn",
  "platform": "Linux-7.0.0-1020-azure-x86_64-with-glibc2.39",
  "processes_stopped": true,
  "provider": {
    "bicep_identifiers": {},
    "endpoint_sha256": "308241e7111832947f4614c87b2bb7f8a135c63fbac6cf5fce09ffa744c635de",
    "error_codes": {
      "initial-policy-prompt-changed": 8
    },
    "error_count": 8,
    "forwarded_responses": 0,
    "function_calls": {},
    "max_completion_tokens": 4096,
    "max_requests": 32,
    "observed_bicep_results": 0,
    "reasoning_effort": "none",
    "requested_model_sha256": "9a7e60cd1c7bb9d5493832103af02aca05272564b29e49852a9a0b5d8d96ec2c",
    "requests": 8,
    "response_model_sha256": [],
    "upstream_failures": []
  },
  "qualified": false,
  "recovery": {
    "attempts": 0,
    "containers": {
      "created": null,
      "destroyed": null
    },
    "events": [],
    "failed_attempts": null,
    "policy_check": {
      "content_format": null,
      "prompt_sha256": null,
      "time_ns": null,
      "turn": null
    },
    "profile": "pre-admission-initial-retry-policy-v1",
    "same_turn_retry": null
  },
  "report_sha256": "039639413eb63e1e296183935a317af8ff48ed640209068a0c6a22d85e8f616d",
  "sample_sha256": "fad099cf1993c442cd0d3e420719d1250ad621449438a211a21ded2062b4041f",
  "setup_error_codes": [],
  "turns": [],
  "uv": "uv 0.12.5 (x86_64-unknown-linux-gnu)",
  "worker_python": "Python 3.13.15"
}
```

</details>

<details>
<summary>Retained bounded record: 48886326641</summary>

#### OpenClaw native Linux Docker sample

Requested profile: model; actual Gateway, installed worker and Bicep compiler.

Private logs, tokens, sessions and assistant responses are not published.

```json
{
  "BICEP_IMAGE": "ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e",
  "GITHUB_RUN_ATTEMPT": "1",
  "GITHUB_RUN_ID": "48886326641",
  "GITHUB_SHA": "03f0d3171b333353680bbb0623143ae588f0bfaa",
  "ImageOS": "ubuntu24",
  "ImageVersion": "20261129.29.1",
  "RUNNER_ARCH": "X64",
  "RUNNER_OS": "Linux",
  "actual_model": true,
  "artifact": {
    "modules": {
      "__init__.py": "6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430",
      "server.py": "c69866ad7b3d35d7dc4fd1373493ccd404a1153101af45f72d7a6dcc1a31a89b",
      "workload_http.py": "6d0047e30349d80ef076f34eef7172bf0f0e8ad07a00e6fae4f7aab8a6d57f07",
      "workload_service.py": "f9cd38791fac1ed5254aac7bbb170a4a395d289712dd8468ac8a70c538b8ca91"
    },
    "versions": {
      "PyJWT": "2.15.1",
      "PyYAML": "6.0.4",
      "agent-framework-core": "1.24.0",
      "annotated-types": "0.8.0",
      "anyio": "4.16.0",
      "attrs": "26.1.0",
      "cffi": "2.1.1",
      "click": "8.5.1",
      "cryptography": "51.0.1",
      "h11": "0.16.0",
      "httpcore2": "2.18.1",
      "httpx2": "2.18.1",
      "idna": "3.22",
      "jsonschema": "4.26.0",
      "jsonschema-specifications": "2025.9.1",
      "maf-sandbox": "0.53.1",
      "maf-sandbox-bicep": "0.25.1",
      "maf-sandbox-docker": "0.30.6",
      "maf-sandbox-mcp": "0.3.1",
      "mcp": "2.2.0",
      "mcp-types": "2.2.0",
      "msgspec": "0.22.0",
      "opentelemetry-api": "1.46.1",
      "pycparser": "3.12",
      "pydantic": "2.14.4",
      "pydantic_core": "2.50.5",
      "python-dotenv": "1.2.4",
      "python-multipart": "0.0.34",
      "referencing": "0.37.0",
      "regex": "2026.12.10",
      "rpds-py": "2026.9.1",
      "sse-starlette": "3.7.1",
      "starlette": "1.7.0",
      "truststore": "0.10.5",
      "typing-inspection": "0.4.5",
      "typing_extensions": "4.16.0",
      "uvicorn": "0.54.0"
    },
    "wheel_sha256": "36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1"
  },
  "cleanup_error_count": 0,
  "collection_error_type": "FileNotFoundError",
  "docker": {
    "ApiVersion": "1.48",
    "Arch": "amd64",
    "BuildTime": "2025-03-25T15:07:16.000000000+00:00",
    "Components": [
      {
        "Details": {
          "ApiVersion": "1.48",
          "Arch": "amd64",
          "BuildTime": "Tue Mar 25 15:07:16 2025",
          "Experimental": "false",
          "GitCommit": "6430e49",
          "GoVersion": "go1.23.7",
          "KernelVersion": "7.0.0-1020-azure",
          "MinAPIVersion": "1.24",
          "Os": "linux"
        },
        "Name": "Engine",
        "Version": "28.0.4"
      },
      {
        "Details": {
          "GitCommit": "b7a25261e029d68978bbf290df0a62fc819b3c51"
        },
        "Name": "containerd",
        "Version": "v2.4.2"
      },
      {
        "Details": {
          "GitCommit": "v1.5.3-0-g46365c62"
        },
        "Name": "runc",
        "Version": "1.5.3"
      },
      {
        "Details": {
          "GitCommit": "de40ad0"
        },
        "Name": "docker-init",
        "Version": "0.19.0"
      }
    ],
    "GitCommit": "6430e49",
    "GoVersion": "go1.23.7",
    "KernelVersion": "7.0.0-1020-azure",
    "MinAPIVersion": "1.24",
    "Os": "linux",
    "Platform": {
      "Name": "Docker Engine - Community"
    },
    "Version": "28.0.4"
  },
  "error_code": "gateway-failed",
  "error_type": "RuntimeError",
  "harness_sha256": {
    "_evidence.py": "c62290ec1f79a61c7e404d566dc8d38fcfc7b756e5346118049978007a28eb1f",
    "_provider.py": "f58b5571980e8674a91e409b4833bac0aa3c122df14db6c9b8ab6bdcc63199e2",
    "_windows_job.py": "92253337af3796e41b45e53a4b7221de973e6e6365b7bdef505f746487a30c3e",
    "_worker_restart.py": "c4600141af176a3c3bb9b5ee6127fbef2cb8cdc408efe86f576057a2cd1307b5",
    "agent.py": "fad099cf1993c442cd0d3e420719d1250ad621449438a211a21ded2062b4041f"
  },
  "image": "sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3",
  "independent_owned_container_count": 0,
  "mode": "model",
  "node": "v26.8.1",
  "openclaw": "2026.11.10",
  "owned_empty": true,
  "owner_lock_released": true,
  "passed": false,
  "phase": "invalid-turn",
  "platform": "Linux-7.0.0-1020-azure-x86_64-with-glibc2.39",
  "processes_stopped": true,
  "provider": {
    "bicep_identifiers": {},
    "endpoint_sha256": "308241e7111832947f4614c87b2bb7f8a135c63fbac6cf5fce09ffa744c635de",
    "error_codes": {
      "initial-policy-prompt-changed": 8
    },
    "error_count": 8,
    "forwarded_responses": 0,
    "function_calls": {},
    "max_completion_tokens": 4096,
    "max_requests": 32,
    "observed_bicep_results": 0,
    "reasoning_effort": "none",
    "requested_model_sha256": "9a7e60cd1c7bb9d5493832103af02aca05272564b29e49852a9a0b5d8d96ec2c",
    "requests": 8,
    "response_model_sha256": [],
    "upstream_failures": []
  },
  "qualified": false,
  "recovery": {
    "attempts": 0,
    "containers": {
      "created": null,
      "destroyed": null
    },
    "events": [],
    "failed_attempts": null,
    "policy_check": {
      "content_format": null,
      "prompt_sha256": null,
      "time_ns": null,
      "turn": null
    },
    "profile": "pre-admission-initial-retry-policy-v1",
    "same_turn_retry": null
  },
  "report_sha256": "039639413eb63e1e296183935a317af8ff48ed640209068a0c6a22d85e8f616d",
  "sample_sha256": "fad099cf1993c442cd0d3e420719d1250ad621449438a211a21ded2062b4041f",
  "setup_error_codes": [],
  "turns": [],
  "uv": "uv 0.12.5 (x86_64-unknown-linux-gnu)",
  "worker_python": "Python 3.13.15"
}
```

</details>

<details>
<summary>Retained bounded record: 48886855537</summary>

#### OpenClaw native Linux Docker sample

Requested profile: model; actual Gateway, installed worker and Bicep compiler.

Private logs, tokens, sessions and assistant responses are not published.

```json
{
  "BICEP_IMAGE": "ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e",
  "GITHUB_RUN_ATTEMPT": "1",
  "GITHUB_RUN_ID": "48886855537",
  "GITHUB_SHA": "03f0d3171b333353680bbb0623143ae588f0bfaa",
  "ImageOS": "ubuntu24",
  "ImageVersion": "20261129.29.1",
  "RUNNER_ARCH": "X64",
  "RUNNER_OS": "Linux",
  "actual_model": true,
  "artifact": {
    "modules": {
      "__init__.py": "6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430",
      "server.py": "c69866ad7b3d35d7dc4fd1373493ccd404a1153101af45f72d7a6dcc1a31a89b",
      "workload_http.py": "6d0047e30349d80ef076f34eef7172bf0f0e8ad07a00e6fae4f7aab8a6d57f07",
      "workload_service.py": "f9cd38791fac1ed5254aac7bbb170a4a395d289712dd8468ac8a70c538b8ca91"
    },
    "versions": {
      "PyJWT": "2.15.1",
      "PyYAML": "6.0.4",
      "agent-framework-core": "1.24.0",
      "annotated-types": "0.8.0",
      "anyio": "4.16.0",
      "attrs": "26.1.0",
      "cffi": "2.1.1",
      "click": "8.5.1",
      "cryptography": "51.0.1",
      "h11": "0.16.0",
      "httpcore2": "2.18.1",
      "httpx2": "2.18.1",
      "idna": "3.22",
      "jsonschema": "4.26.0",
      "jsonschema-specifications": "2025.9.1",
      "maf-sandbox": "0.53.1",
      "maf-sandbox-bicep": "0.25.1",
      "maf-sandbox-docker": "0.30.6",
      "maf-sandbox-mcp": "0.3.1",
      "mcp": "2.2.0",
      "mcp-types": "2.2.0",
      "msgspec": "0.22.0",
      "opentelemetry-api": "1.46.1",
      "pycparser": "3.12",
      "pydantic": "2.14.4",
      "pydantic_core": "2.50.5",
      "python-dotenv": "1.2.4",
      "python-multipart": "0.0.34",
      "referencing": "0.37.0",
      "regex": "2026.12.10",
      "rpds-py": "2026.9.1",
      "sse-starlette": "3.7.1",
      "starlette": "1.7.0",
      "truststore": "0.10.5",
      "typing-inspection": "0.4.5",
      "typing_extensions": "4.16.0",
      "uvicorn": "0.54.0"
    },
    "wheel_sha256": "36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1"
  },
  "cleanup_error_count": 0,
  "collection_error_type": "FileNotFoundError",
  "docker": {
    "ApiVersion": "1.48",
    "Arch": "amd64",
    "BuildTime": "2025-03-25T15:07:16.000000000+00:00",
    "Components": [
      {
        "Details": {
          "ApiVersion": "1.48",
          "Arch": "amd64",
          "BuildTime": "Tue Mar 25 15:07:16 2025",
          "Experimental": "false",
          "GitCommit": "6430e49",
          "GoVersion": "go1.23.7",
          "KernelVersion": "7.0.0-1020-azure",
          "MinAPIVersion": "1.24",
          "Os": "linux"
        },
        "Name": "Engine",
        "Version": "28.0.4"
      },
      {
        "Details": {
          "GitCommit": "b7a25261e029d68978bbf290df0a62fc819b3c51"
        },
        "Name": "containerd",
        "Version": "v2.4.2"
      },
      {
        "Details": {
          "GitCommit": "v1.5.3-0-g46365c62"
        },
        "Name": "runc",
        "Version": "1.5.3"
      },
      {
        "Details": {
          "GitCommit": "de40ad0"
        },
        "Name": "docker-init",
        "Version": "0.19.0"
      }
    ],
    "GitCommit": "6430e49",
    "GoVersion": "go1.23.7",
    "KernelVersion": "7.0.0-1020-azure",
    "MinAPIVersion": "1.24",
    "Os": "linux",
    "Platform": {
      "Name": "Docker Engine - Community"
    },
    "Version": "28.0.4"
  },
  "error_code": "gateway-failed",
  "error_type": "RuntimeError",
  "harness_sha256": {
    "_evidence.py": "c62290ec1f79a61c7e404d566dc8d38fcfc7b756e5346118049978007a28eb1f",
    "_provider.py": "f58b5571980e8674a91e409b4833bac0aa3c122df14db6c9b8ab6bdcc63199e2",
    "_windows_job.py": "92253337af3796e41b45e53a4b7221de973e6e6365b7bdef505f746487a30c3e",
    "_worker_restart.py": "c4600141af176a3c3bb9b5ee6127fbef2cb8cdc408efe86f576057a2cd1307b5",
    "agent.py": "fad099cf1993c442cd0d3e420719d1250ad621449438a211a21ded2062b4041f"
  },
  "image": "sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3",
  "independent_owned_container_count": 0,
  "mode": "model",
  "node": "v26.8.1",
  "openclaw": "2026.11.10",
  "owned_empty": true,
  "owner_lock_released": true,
  "passed": false,
  "phase": "invalid-turn",
  "platform": "Linux-7.0.0-1020-azure-x86_64-with-glibc2.39",
  "processes_stopped": true,
  "provider": {
    "bicep_identifiers": {},
    "endpoint_sha256": "308241e7111832947f4614c87b2bb7f8a135c63fbac6cf5fce09ffa744c635de",
    "error_codes": {
      "initial-policy-prompt-changed": 8
    },
    "error_count": 8,
    "forwarded_responses": 0,
    "function_calls": {},
    "max_completion_tokens": 4096,
    "max_requests": 32,
    "observed_bicep_results": 0,
    "reasoning_effort": "none",
    "requested_model_sha256": "9a7e60cd1c7bb9d5493832103af02aca05272564b29e49852a9a0b5d8d96ec2c",
    "requests": 8,
    "response_model_sha256": [],
    "upstream_failures": []
  },
  "qualified": false,
  "recovery": {
    "attempts": 0,
    "containers": {
      "created": null,
      "destroyed": null
    },
    "events": [],
    "failed_attempts": null,
    "policy_check": {
      "content_format": null,
      "prompt_sha256": null,
      "time_ns": null,
      "turn": null
    },
    "profile": "pre-admission-initial-retry-policy-v1",
    "same_turn_retry": null
  },
  "report_sha256": "039639413eb63e1e296183935a317af8ff48ed640209068a0c6a22d85e8f616d",
  "sample_sha256": "fad099cf1993c442cd0d3e420719d1250ad621449438a211a21ded2062b4041f",
  "setup_error_codes": [],
  "turns": [],
  "uv": "uv 0.12.5 (x86_64-unknown-linux-gnu)",
  "worker_python": "Python 3.13.15"
}
```

</details>

<details>
<summary>Retained bounded record: 48887876534</summary>

#### OpenClaw native Linux Docker sample

Requested profile: model; actual Gateway, installed worker and Bicep compiler.

Private logs, tokens, sessions and assistant responses are not published.

```json
{
  "BICEP_IMAGE": "ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e",
  "GITHUB_RUN_ATTEMPT": "1",
  "GITHUB_RUN_ID": "48887876534",
  "GITHUB_SHA": "27edec5db3a45f48b3a8351a76b6b474bce2327e",
  "ImageOS": "ubuntu24",
  "ImageVersion": "20261129.29.1",
  "RUNNER_ARCH": "X64",
  "RUNNER_OS": "Linux",
  "actual_model": true,
  "artifact": {
    "modules": {
      "__init__.py": "6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430",
      "server.py": "c69866ad7b3d35d7dc4fd1373493ccd404a1153101af45f72d7a6dcc1a31a89b",
      "workload_http.py": "6d0047e30349d80ef076f34eef7172bf0f0e8ad07a00e6fae4f7aab8a6d57f07",
      "workload_service.py": "f9cd38791fac1ed5254aac7bbb170a4a395d289712dd8468ac8a70c538b8ca91"
    },
    "versions": {
      "PyJWT": "2.15.1",
      "PyYAML": "6.0.4",
      "agent-framework-core": "1.24.0",
      "annotated-types": "0.8.0",
      "anyio": "4.16.0",
      "attrs": "26.1.0",
      "cffi": "2.1.1",
      "click": "8.5.1",
      "cryptography": "51.0.1",
      "h11": "0.16.0",
      "httpcore2": "2.18.1",
      "httpx2": "2.18.1",
      "idna": "3.22",
      "jsonschema": "4.26.0",
      "jsonschema-specifications": "2025.9.1",
      "maf-sandbox": "0.53.1",
      "maf-sandbox-bicep": "0.25.1",
      "maf-sandbox-docker": "0.30.6",
      "maf-sandbox-mcp": "0.3.1",
      "mcp": "2.2.0",
      "mcp-types": "2.2.0",
      "msgspec": "0.22.0",
      "opentelemetry-api": "1.46.1",
      "pycparser": "3.12",
      "pydantic": "2.14.4",
      "pydantic_core": "2.50.5",
      "python-dotenv": "1.2.4",
      "python-multipart": "0.0.34",
      "referencing": "0.37.0",
      "regex": "2026.12.10",
      "rpds-py": "2026.9.1",
      "sse-starlette": "3.7.1",
      "starlette": "1.7.0",
      "truststore": "0.10.5",
      "typing-inspection": "0.4.5",
      "typing_extensions": "4.16.0",
      "uvicorn": "0.54.0"
    },
    "wheel_sha256": "36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1"
  },
  "cleanup_error_count": 0,
  "collection_error_type": "FileNotFoundError",
  "docker": {
    "ApiVersion": "1.48",
    "Arch": "amd64",
    "BuildTime": "2025-03-25T15:07:16.000000000+00:00",
    "Components": [
      {
        "Details": {
          "ApiVersion": "1.48",
          "Arch": "amd64",
          "BuildTime": "Tue Mar 25 15:07:16 2025",
          "Experimental": "false",
          "GitCommit": "6430e49",
          "GoVersion": "go1.23.7",
          "KernelVersion": "7.0.0-1020-azure",
          "MinAPIVersion": "1.24",
          "Os": "linux"
        },
        "Name": "Engine",
        "Version": "28.0.4"
      },
      {
        "Details": {
          "GitCommit": "b7a25261e029d68978bbf290df0a62fc819b3c51"
        },
        "Name": "containerd",
        "Version": "v2.4.2"
      },
      {
        "Details": {
          "GitCommit": "v1.5.3-0-g46365c62"
        },
        "Name": "runc",
        "Version": "1.5.3"
      },
      {
        "Details": {
          "GitCommit": "de40ad0"
        },
        "Name": "docker-init",
        "Version": "0.19.0"
      }
    ],
    "GitCommit": "6430e49",
    "GoVersion": "go1.23.7",
    "KernelVersion": "7.0.0-1020-azure",
    "MinAPIVersion": "1.24",
    "Os": "linux",
    "Platform": {
      "Name": "Docker Engine - Community"
    },
    "Version": "28.0.4"
  },
  "error_code": "gateway-failed",
  "error_type": "RuntimeError",
  "harness_sha256": {
    "_evidence.py": "c62290ec1f79a61c7e404d566dc8d38fcfc7b756e5346118049978007a28eb1f",
    "_provider.py": "f58b5571980e8674a91e409b4833bac0aa3c122df14db6c9b8ab6bdcc63199e2",
    "_windows_job.py": "92253337af3796e41b45e53a4b7221de973e6e6365b7bdef505f746487a30c3e",
    "_worker_restart.py": "e2c245a8eb466809b02395df8b1af4240f1773f06f54dadddb5c77230b1f70eb",
    "agent.py": "426f53751ede86d0e9fcb3be0de370f70fffce7585231a484b94ed7d25d74d16"
  },
  "image": "sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3",
  "independent_owned_container_count": 0,
  "mode": "model",
  "node": "v26.8.1",
  "openclaw": "2026.11.10",
  "owned_empty": true,
  "owner_lock_released": true,
  "passed": false,
  "phase": "invalid-turn",
  "platform": "Linux-7.0.0-1020-azure-x86_64-with-glibc2.39",
  "processes_stopped": true,
  "provider": {
    "bicep_identifiers": {},
    "endpoint_sha256": "308241e7111832947f4614c87b2bb7f8a135c63fbac6cf5fce09ffa744c635de",
    "error_codes": {
      "initial-policy-prompt-changed": 8
    },
    "error_count": 8,
    "forwarded_responses": 0,
    "function_calls": {},
    "max_completion_tokens": 4096,
    "max_requests": 32,
    "observed_bicep_results": 0,
    "reasoning_effort": "none",
    "requested_model_sha256": "9a7e60cd1c7bb9d5493832103af02aca05272564b29e49852a9a0b5d8d96ec2c",
    "requests": 8,
    "response_model_sha256": [],
    "upstream_failures": []
  },
  "qualified": false,
  "recovery": {
    "attempts": 0,
    "containers": {
      "created": null,
      "destroyed": null
    },
    "events": [],
    "failed_attempts": null,
    "policy_check": {
      "content_format": null,
      "prompt_sha256": null,
      "time_ns": null,
      "turn": null
    },
    "policy_diagnostic": {
      "actual_length": 861,
      "actual_sha256": "e5d66b8ca91bcbeb8756422d239a29d8535dcf0ba89bf3ac59aa58e480454746",
      "content_format": "timestamped-text",
      "expected_length": 579,
      "first_mismatch": 579,
      "initial_prompt_present": true,
      "mismatch_kind": "newline",
      "policy_present": true,
      "prefix_length": 0,
      "suffix_length": 282,
      "timestamp_newline": false,
      "timestamp_space": false,
      "whitespace_matches": false
    },
    "profile": "pre-admission-initial-retry-policy-v1",
    "same_turn_retry": null
  },
  "report_sha256": "aa6dfe3b88c23866aad564c1243e90cdc4a0707c926e0894f3e3258f560f1f79",
  "sample_sha256": "426f53751ede86d0e9fcb3be0de370f70fffce7585231a484b94ed7d25d74d16",
  "setup_error_codes": [],
  "turns": [],
  "uv": "uv 0.12.5 (x86_64-unknown-linux-gnu)",
  "worker_python": "Python 3.13.15"
}
```

</details>

The second diagnostic, [48889385996](https://github.com/sokolaidev/maf-extensions/actions/runs/48889385996), used candidate `99cab34ae66b388ba22fadac5e73704de312d2e6` with temporary runner-only capture of the suffix outside the checkout. It found one 280-character nonempty line but no full-prefix match in the scanned public JavaScript files. No unknown suffix text was published, and the same exact-prompt refusal prevented model forwarding and outage injection.

<details>
<summary>Retained bounded record: 48889385996</summary>

#### OpenClaw native Linux Docker sample

Requested profile: model; actual Gateway, installed worker and Bicep compiler.

Private logs, tokens, sessions and assistant responses are not published.

```json
{
  "BICEP_IMAGE": "ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e",
  "GITHUB_RUN_ATTEMPT": "1",
  "GITHUB_RUN_ID": "48889385996",
  "GITHUB_SHA": "99cab34ae66b388ba22fadac5e73704de312d2e6",
  "ImageOS": "ubuntu24",
  "ImageVersion": "20261129.29.1",
  "RUNNER_ARCH": "X64",
  "RUNNER_OS": "Linux",
  "actual_model": true,
  "artifact": {
    "modules": {
      "__init__.py": "6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430",
      "server.py": "c69866ad7b3d35d7dc4fd1373493ccd404a1153101af45f72d7a6dcc1a31a89b",
      "workload_http.py": "6d0047e30349d80ef076f34eef7172bf0f0e8ad07a00e6fae4f7aab8a6d57f07",
      "workload_service.py": "f9cd38791fac1ed5254aac7bbb170a4a395d289712dd8468ac8a70c538b8ca91"
    },
    "versions": {
      "PyJWT": "2.15.1",
      "PyYAML": "6.0.4",
      "agent-framework-core": "1.24.0",
      "annotated-types": "0.8.0",
      "anyio": "4.16.0",
      "attrs": "26.1.0",
      "cffi": "2.1.1",
      "click": "8.5.1",
      "cryptography": "51.0.1",
      "h11": "0.16.0",
      "httpcore2": "2.18.1",
      "httpx2": "2.18.1",
      "idna": "3.22",
      "jsonschema": "4.26.0",
      "jsonschema-specifications": "2025.9.1",
      "maf-sandbox": "0.53.1",
      "maf-sandbox-bicep": "0.25.1",
      "maf-sandbox-docker": "0.30.6",
      "maf-sandbox-mcp": "0.3.1",
      "mcp": "2.2.0",
      "mcp-types": "2.2.0",
      "msgspec": "0.22.0",
      "opentelemetry-api": "1.46.1",
      "pycparser": "3.12",
      "pydantic": "2.14.4",
      "pydantic_core": "2.50.5",
      "python-dotenv": "1.2.4",
      "python-multipart": "0.0.34",
      "referencing": "0.37.0",
      "regex": "2026.12.10",
      "rpds-py": "2026.9.1",
      "sse-starlette": "3.7.1",
      "starlette": "1.7.0",
      "truststore": "0.10.5",
      "typing-inspection": "0.4.5",
      "typing_extensions": "4.16.0",
      "uvicorn": "0.54.0"
    },
    "wheel_sha256": "36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1"
  },
  "cleanup_error_count": 0,
  "collection_error_type": "FileNotFoundError",
  "docker": {
    "ApiVersion": "1.48",
    "Arch": "amd64",
    "BuildTime": "2025-03-25T15:07:16.000000000+00:00",
    "Components": [
      {
        "Details": {
          "ApiVersion": "1.48",
          "Arch": "amd64",
          "BuildTime": "Tue Mar 25 15:07:16 2025",
          "Experimental": "false",
          "GitCommit": "6430e49",
          "GoVersion": "go1.23.7",
          "KernelVersion": "7.0.0-1020-azure",
          "MinAPIVersion": "1.24",
          "Os": "linux"
        },
        "Name": "Engine",
        "Version": "28.0.4"
      },
      {
        "Details": {
          "GitCommit": "b7a25261e029d68978bbf290df0a62fc819b3c51"
        },
        "Name": "containerd",
        "Version": "v2.4.2"
      },
      {
        "Details": {
          "GitCommit": "v1.5.3-0-g46365c62"
        },
        "Name": "runc",
        "Version": "1.5.3"
      },
      {
        "Details": {
          "GitCommit": "de40ad0"
        },
        "Name": "docker-init",
        "Version": "0.19.0"
      }
    ],
    "GitCommit": "6430e49",
    "GoVersion": "go1.23.7",
    "KernelVersion": "7.0.0-1020-azure",
    "MinAPIVersion": "1.24",
    "Os": "linux",
    "Platform": {
      "Name": "Docker Engine - Community"
    },
    "Version": "28.0.4"
  },
  "error_code": "gateway-failed",
  "error_type": "RuntimeError",
  "harness_sha256": {
    "_evidence.py": "c62290ec1f79a61c7e404d566dc8d38fcfc7b756e5346118049978007a28eb1f",
    "_provider.py": "f58b5571980e8674a91e409b4833bac0aa3c122df14db6c9b8ab6bdcc63199e2",
    "_windows_job.py": "92253337af3796e41b45e53a4b7221de973e6e6365b7bdef505f746487a30c3e",
    "_worker_restart.py": "73b0655f921ffefee9984a518e18680cc2453c1554b63c5a86e2fc6f69b930a0",
    "agent.py": "426f53751ede86d0e9fcb3be0de370f70fffce7585231a484b94ed7d25d74d16"
  },
  "image": "sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3",
  "independent_owned_container_count": 0,
  "mode": "model",
  "node": "v26.8.1",
  "openclaw": "2026.11.10",
  "owned_empty": true,
  "owner_lock_released": true,
  "passed": false,
  "phase": "invalid-turn",
  "platform": "Linux-7.0.0-1020-azure-x86_64-with-glibc2.39",
  "processes_stopped": true,
  "provider": {
    "bicep_identifiers": {},
    "endpoint_sha256": "308241e7111832947f4614c87b2bb7f8a135c63fbac6cf5fce09ffa744c635de",
    "error_codes": {
      "initial-policy-prompt-changed": 8
    },
    "error_count": 8,
    "forwarded_responses": 0,
    "function_calls": {},
    "max_completion_tokens": 4096,
    "max_requests": 32,
    "observed_bicep_results": 0,
    "reasoning_effort": "none",
    "requested_model_sha256": "9a7e60cd1c7bb9d5493832103af02aca05272564b29e49852a9a0b5d8d96ec2c",
    "requests": 8,
    "response_model_sha256": [],
    "upstream_failures": []
  },
  "qualified": false,
  "recovery": {
    "attempts": 0,
    "containers": {
      "created": null,
      "destroyed": null
    },
    "events": [],
    "failed_attempts": null,
    "policy_check": {
      "content_format": null,
      "prompt_sha256": null,
      "time_ns": null,
      "turn": null
    },
    "policy_diagnostic": {
      "actual_length": 861,
      "actual_sha256": "50920fe9a06ce18696c00db960469d3e208c614122bab5ac18f1a25d0e2673f9",
      "content_format": "timestamped-text",
      "expected_length": 579,
      "first_mismatch": 579,
      "initial_prompt_present": true,
      "mismatch_kind": "newline",
      "policy_present": true,
      "prefix_length": 0,
      "suffix_length": 282,
      "timestamp_newline": false,
      "timestamp_space": false,
      "whitespace_matches": false
    },
    "profile": "pre-admission-initial-retry-policy-v1",
    "same_turn_retry": null
  },
  "report_sha256": "30151c094ca85598536290846e11650f33b7706db44d4de2b3ada690c10b5290",
  "sample_sha256": "426f53751ede86d0e9fcb3be0de370f70fffce7585231a484b94ed7d25d74d16",
  "setup_error_codes": [],
  "turns": [],
  "uv": "uv 0.12.5 (x86_64-unknown-linux-gnu)",
  "worker_python": "Python 3.13.15"
}
```

</details>

The third diagnostic, [48890228502](https://github.com/sokolaidev/maf-extensions/actions/runs/48890228502), on `38b6f947aeae786579c39e4668e09c983451888e`, also refused before model forwarding. Fragment matching in the scanned public JavaScript files found no literal, while bounded structure showed 22 words, ten equals signs and two slashes in the added line. The pinned source explains the matching shape: [Runtime rendering](https://github.com/openclaw/openclaw/blob/v2026.11.10/src/agents/system-prompt-runtime.ts) builds dynamic session/host/model fields, and [Completions transport tests](https://github.com/openclaw/openclaw/blob/v2026.11.10/packages/ai/src/transports/openai-completions-cache-markers.test.ts) show that the cache projection can append that Runtime line to user text.

The corrected guard reconstructs the exact pinned Linux Runtime line from independently obtained Node host/OS/version facts, the sample's known session/configuration and the Gateway environment. It accepts only the original policy prompt, or that prompt followed by this exact known line. Arbitrary suffixes, changed host/session values, repeated Runtime lines and changed envelopes between requests still refuse. The relay forwards the original messages unchanged; public evidence retains only the Runtime-line fingerprint. This is a sample observation correction, not a Gateway or model instruction change.

<details>
<summary>Retained bounded record: 48890228502</summary>

#### OpenClaw native Linux Docker sample

Requested profile: model; actual Gateway, installed worker and Bicep compiler.

Private logs, tokens, sessions and assistant responses are not published.

```json
{
  "BICEP_IMAGE": "ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e",
  "GITHUB_RUN_ATTEMPT": "1",
  "GITHUB_RUN_ID": "48890228502",
  "GITHUB_SHA": "38b6f947aeae786579c39e4668e09c983451888e",
  "ImageOS": "ubuntu24",
  "ImageVersion": "20261129.29.1",
  "RUNNER_ARCH": "X64",
  "RUNNER_OS": "Linux",
  "actual_model": true,
  "artifact": {
    "modules": {
      "__init__.py": "6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430",
      "server.py": "c69866ad7b3d35d7dc4fd1373493ccd404a1153101af45f72d7a6dcc1a31a89b",
      "workload_http.py": "6d0047e30349d80ef076f34eef7172bf0f0e8ad07a00e6fae4f7aab8a6d57f07",
      "workload_service.py": "f9cd38791fac1ed5254aac7bbb170a4a395d289712dd8468ac8a70c538b8ca91"
    },
    "versions": {
      "PyJWT": "2.15.1",
      "PyYAML": "6.0.4",
      "agent-framework-core": "1.24.0",
      "annotated-types": "0.8.0",
      "anyio": "4.16.0",
      "attrs": "26.1.0",
      "cffi": "2.1.1",
      "click": "8.5.1",
      "cryptography": "51.0.1",
      "h11": "0.16.0",
      "httpcore2": "2.18.1",
      "httpx2": "2.18.1",
      "idna": "3.22",
      "jsonschema": "4.26.0",
      "jsonschema-specifications": "2025.9.1",
      "maf-sandbox": "0.53.1",
      "maf-sandbox-bicep": "0.25.1",
      "maf-sandbox-docker": "0.30.6",
      "maf-sandbox-mcp": "0.3.1",
      "mcp": "2.2.0",
      "mcp-types": "2.2.0",
      "msgspec": "0.22.0",
      "opentelemetry-api": "1.46.1",
      "pycparser": "3.12",
      "pydantic": "2.14.4",
      "pydantic_core": "2.50.5",
      "python-dotenv": "1.2.4",
      "python-multipart": "0.0.34",
      "referencing": "0.37.0",
      "regex": "2026.12.10",
      "rpds-py": "2026.9.1",
      "sse-starlette": "3.7.1",
      "starlette": "1.7.0",
      "truststore": "0.10.5",
      "typing-inspection": "0.4.5",
      "typing_extensions": "4.16.0",
      "uvicorn": "0.54.0"
    },
    "wheel_sha256": "36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1"
  },
  "cleanup_error_count": 0,
  "collection_error_type": "FileNotFoundError",
  "docker": {
    "ApiVersion": "1.48",
    "Arch": "amd64",
    "BuildTime": "2025-03-25T15:07:16.000000000+00:00",
    "Components": [
      {
        "Details": {
          "ApiVersion": "1.48",
          "Arch": "amd64",
          "BuildTime": "Tue Mar 25 15:07:16 2025",
          "Experimental": "false",
          "GitCommit": "6430e49",
          "GoVersion": "go1.23.7",
          "KernelVersion": "7.0.0-1020-azure",
          "MinAPIVersion": "1.24",
          "Os": "linux"
        },
        "Name": "Engine",
        "Version": "28.0.4"
      },
      {
        "Details": {
          "GitCommit": "b7a25261e029d68978bbf290df0a62fc819b3c51"
        },
        "Name": "containerd",
        "Version": "v2.4.2"
      },
      {
        "Details": {
          "GitCommit": "v1.5.3-0-g46365c62"
        },
        "Name": "runc",
        "Version": "1.5.3"
      },
      {
        "Details": {
          "GitCommit": "de40ad0"
        },
        "Name": "docker-init",
        "Version": "0.19.0"
      }
    ],
    "GitCommit": "6430e49",
    "GoVersion": "go1.23.7",
    "KernelVersion": "7.0.0-1020-azure",
    "MinAPIVersion": "1.24",
    "Os": "linux",
    "Platform": {
      "Name": "Docker Engine - Community"
    },
    "Version": "28.0.4"
  },
  "error_code": "gateway-failed",
  "error_type": "RuntimeError",
  "harness_sha256": {
    "_evidence.py": "c62290ec1f79a61c7e404d566dc8d38fcfc7b756e5346118049978007a28eb1f",
    "_provider.py": "f58b5571980e8674a91e409b4833bac0aa3c122df14db6c9b8ab6bdcc63199e2",
    "_windows_job.py": "92253337af3796e41b45e53a4b7221de973e6e6365b7bdef505f746487a30c3e",
    "_worker_restart.py": "73b0655f921ffefee9984a518e18680cc2453c1554b63c5a86e2fc6f69b930a0",
    "agent.py": "426f53751ede86d0e9fcb3be0de370f70fffce7585231a484b94ed7d25d74d16"
  },
  "image": "sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3",
  "independent_owned_container_count": 0,
  "mode": "model",
  "node": "v26.8.1",
  "openclaw": "2026.11.10",
  "owned_empty": true,
  "owner_lock_released": true,
  "passed": false,
  "phase": "invalid-turn",
  "platform": "Linux-7.0.0-1020-azure-x86_64-with-glibc2.39",
  "processes_stopped": true,
  "provider": {
    "bicep_identifiers": {},
    "endpoint_sha256": "308241e7111832947f4614c87b2bb7f8a135c63fbac6cf5fce09ffa744c635de",
    "error_codes": {
      "initial-policy-prompt-changed": 8
    },
    "error_count": 8,
    "forwarded_responses": 0,
    "function_calls": {},
    "max_completion_tokens": 4096,
    "max_requests": 32,
    "observed_bicep_results": 0,
    "reasoning_effort": "none",
    "requested_model_sha256": "9a7e60cd1c7bb9d5493832103af02aca05272564b29e49852a9a0b5d8d96ec2c",
    "requests": 8,
    "response_model_sha256": [],
    "upstream_failures": []
  },
  "qualified": false,
  "recovery": {
    "attempts": 0,
    "containers": {
      "created": null,
      "destroyed": null
    },
    "events": [],
    "failed_attempts": null,
    "policy_check": {
      "content_format": null,
      "prompt_sha256": null,
      "time_ns": null,
      "turn": null
    },
    "policy_diagnostic": {
      "actual_length": 861,
      "actual_sha256": "81f53603e51d184ec1732bf3f7b5df7f815b0a8b1eb8012e9ff4b1a7578188f8",
      "content_format": "timestamped-text",
      "expected_length": 579,
      "first_mismatch": 579,
      "initial_prompt_present": true,
      "mismatch_kind": "newline",
      "policy_present": true,
      "prefix_length": 0,
      "suffix_length": 282,
      "timestamp_newline": false,
      "timestamp_space": false,
      "whitespace_matches": false
    },
    "profile": "pre-admission-initial-retry-policy-v1",
    "same_turn_retry": null
  },
  "report_sha256": "fd86b4c3ab02e08d7b90d02792fbe7973afc44a35d0ae24ebab19e9de334494f",
  "sample_sha256": "426f53751ede86d0e9fcb3be0de370f70fffce7585231a484b94ed7d25d74d16",
  "setup_error_codes": [],
  "turns": [],
  "uv": "uv 0.12.5 (x86_64-unknown-linux-gnu)",
  "worker_python": "Python 3.13.15"
}
```

</details>

### Runtime-projection guard campaign

A second fixed three-attempt campaign used `e8787cd53d3f4ecb2101697131f74a1739abe04d`. Its first attempts, [48892188702](https://github.com/sokolaidev/maf-extensions/actions/runs/48892188702) and [48892661458](https://github.com/sokolaidev/maf-extensions/actions/runs/48892661458), still refused before model forwarding: eight and seven relay requests respectively, zero forwarded responses, zero selected Bicep attempts and no outage events. This candidate reconstructed `channel_capabilities=none`; the pinned [webchat capability collector](https://github.com/openclaw/openclaw/blob/v2026.11.10/src/agents/runtime-capabilities.ts) instead adds `markdownDetails`, normalized to `markdowndetails` by Runtime rendering. The follow-up corrects this source-derived field and adds bounded field-match diagnostics; unknown field values remain private.

<details>
<summary>Retained bounded record: 48892188702</summary>

#### OpenClaw native Linux Docker sample

Requested profile: model; actual Gateway, installed worker and Bicep compiler.

Private logs, tokens, sessions and assistant responses are not published.

```json
{
  "BICEP_IMAGE": "ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e",
  "GITHUB_RUN_ATTEMPT": "1",
  "GITHUB_RUN_ID": "48892188702",
  "GITHUB_SHA": "e8787cd53d3f4ecb2101697131f74a1739abe04d",
  "ImageOS": "ubuntu24",
  "ImageVersion": "20261129.29.1",
  "RUNNER_ARCH": "X64",
  "RUNNER_OS": "Linux",
  "actual_model": true,
  "artifact": {
    "modules": {
      "__init__.py": "6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430",
      "server.py": "c69866ad7b3d35d7dc4fd1373493ccd404a1153101af45f72d7a6dcc1a31a89b",
      "workload_http.py": "6d0047e30349d80ef076f34eef7172bf0f0e8ad07a00e6fae4f7aab8a6d57f07",
      "workload_service.py": "f9cd38791fac1ed5254aac7bbb170a4a395d289712dd8468ac8a70c538b8ca91"
    },
    "versions": {
      "PyJWT": "2.15.1",
      "PyYAML": "6.0.4",
      "agent-framework-core": "1.24.0",
      "annotated-types": "0.8.0",
      "anyio": "4.16.0",
      "attrs": "26.1.0",
      "cffi": "2.1.1",
      "click": "8.5.1",
      "cryptography": "51.0.1",
      "h11": "0.16.0",
      "httpcore2": "2.18.1",
      "httpx2": "2.18.1",
      "idna": "3.22",
      "jsonschema": "4.26.0",
      "jsonschema-specifications": "2025.9.1",
      "maf-sandbox": "0.53.1",
      "maf-sandbox-bicep": "0.25.1",
      "maf-sandbox-docker": "0.30.6",
      "maf-sandbox-mcp": "0.3.1",
      "mcp": "2.2.0",
      "mcp-types": "2.2.0",
      "msgspec": "0.22.0",
      "opentelemetry-api": "1.46.1",
      "pycparser": "3.12",
      "pydantic": "2.14.4",
      "pydantic_core": "2.50.5",
      "python-dotenv": "1.2.4",
      "python-multipart": "0.0.34",
      "referencing": "0.37.0",
      "regex": "2026.12.10",
      "rpds-py": "2026.9.1",
      "sse-starlette": "3.7.1",
      "starlette": "1.7.0",
      "truststore": "0.10.5",
      "typing-inspection": "0.4.5",
      "typing_extensions": "4.16.0",
      "uvicorn": "0.54.0"
    },
    "wheel_sha256": "36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1"
  },
  "cleanup_error_count": 0,
  "collection_error_type": "FileNotFoundError",
  "docker": {
    "ApiVersion": "1.48",
    "Arch": "amd64",
    "BuildTime": "2025-03-25T15:07:16.000000000+00:00",
    "Components": [
      {
        "Details": {
          "ApiVersion": "1.48",
          "Arch": "amd64",
          "BuildTime": "Tue Mar 25 15:07:16 2025",
          "Experimental": "false",
          "GitCommit": "6430e49",
          "GoVersion": "go1.23.7",
          "KernelVersion": "7.0.0-1020-azure",
          "MinAPIVersion": "1.24",
          "Os": "linux"
        },
        "Name": "Engine",
        "Version": "28.0.4"
      },
      {
        "Details": {
          "GitCommit": "b7a25261e029d68978bbf290df0a62fc819b3c51"
        },
        "Name": "containerd",
        "Version": "v2.4.2"
      },
      {
        "Details": {
          "GitCommit": "v1.5.3-0-g46365c62"
        },
        "Name": "runc",
        "Version": "1.5.3"
      },
      {
        "Details": {
          "GitCommit": "de40ad0"
        },
        "Name": "docker-init",
        "Version": "0.19.0"
      }
    ],
    "GitCommit": "6430e49",
    "GoVersion": "go1.23.7",
    "KernelVersion": "7.0.0-1020-azure",
    "MinAPIVersion": "1.24",
    "Os": "linux",
    "Platform": {
      "Name": "Docker Engine - Community"
    },
    "Version": "28.0.4"
  },
  "error_code": "gateway-failed",
  "error_type": "RuntimeError",
  "harness_sha256": {
    "_evidence.py": "c62290ec1f79a61c7e404d566dc8d38fcfc7b756e5346118049978007a28eb1f",
    "_provider.py": "f58b5571980e8674a91e409b4833bac0aa3c122df14db6c9b8ab6bdcc63199e2",
    "_windows_job.py": "92253337af3796e41b45e53a4b7221de973e6e6365b7bdef505f746487a30c3e",
    "_worker_restart.py": "8a199c0f698ffe99d426e58eb41cb65195164d1abc9a01f8611f13bd8aad23e5",
    "agent.py": "b59c906dbb0eebdbc0ba9290665a7b110a751880b4521b333d73c42bd13dadce"
  },
  "image": "sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3",
  "independent_owned_container_count": 0,
  "mode": "model",
  "node": "v26.8.1",
  "openclaw": "2026.11.10",
  "owned_empty": true,
  "owner_lock_released": true,
  "passed": false,
  "phase": "invalid-turn",
  "platform": "Linux-7.0.0-1020-azure-x86_64-with-glibc2.39",
  "processes_stopped": true,
  "provider": {
    "bicep_identifiers": {},
    "endpoint_sha256": "308241e7111832947f4614c87b2bb7f8a135c63fbac6cf5fce09ffa744c635de",
    "error_codes": {
      "initial-policy-prompt-changed": 8
    },
    "error_count": 8,
    "forwarded_responses": 0,
    "function_calls": {},
    "max_completion_tokens": 4096,
    "max_requests": 32,
    "observed_bicep_results": 0,
    "reasoning_effort": "none",
    "requested_model_sha256": "9a7e60cd1c7bb9d5493832103af02aca05272564b29e49852a9a0b5d8d96ec2c",
    "requests": 8,
    "response_model_sha256": [],
    "upstream_failures": []
  },
  "qualified": false,
  "recovery": {
    "attempts": 0,
    "containers": {
      "created": null,
      "destroyed": null
    },
    "events": [],
    "failed_attempts": null,
    "policy_check": {
      "content_format": null,
      "prompt_sha256": null,
      "runtime_sha256": null,
      "time_ns": null,
      "turn": null
    },
    "policy_diagnostic": {
      "actual_length": 861,
      "actual_sha256": "901319d318659a9b18119bec50979529bf6481c3a591c1e76d8498984a3678e8",
      "content_format": "timestamped-text",
      "expected_length": 579,
      "first_mismatch": 579,
      "initial_prompt_present": true,
      "mismatch_kind": "newline",
      "policy_present": true,
      "prefix_length": 0,
      "suffix_length": 282,
      "timestamp_newline": false,
      "timestamp_space": false,
      "whitespace_matches": false
    },
    "profile": "pre-admission-initial-retry-policy-v1",
    "same_turn_retry": null
  },
  "report_sha256": "7f2c7ab13fcd2676a74b0ee8e34525c6a51def4c6d9cfec6330bc48a71d76205",
  "sample_sha256": "b59c906dbb0eebdbc0ba9290665a7b110a751880b4521b333d73c42bd13dadce",
  "setup_error_codes": [],
  "turns": [],
  "uv": "uv 0.12.5 (x86_64-unknown-linux-gnu)",
  "worker_python": "Python 3.13.15"
}
```

</details>

<details>
<summary>Retained bounded record: 48892661458</summary>

#### OpenClaw native Linux Docker sample

Requested profile: model; actual Gateway, installed worker and Bicep compiler.

Private logs, tokens, sessions and assistant responses are not published.

```json
{
  "BICEP_IMAGE": "ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e",
  "GITHUB_RUN_ATTEMPT": "1",
  "GITHUB_RUN_ID": "48892661458",
  "GITHUB_SHA": "e8787cd53d3f4ecb2101697131f74a1739abe04d",
  "ImageOS": "ubuntu24",
  "ImageVersion": "20261129.29.1",
  "RUNNER_ARCH": "X64",
  "RUNNER_OS": "Linux",
  "actual_model": true,
  "artifact": {
    "modules": {
      "__init__.py": "6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430",
      "server.py": "c69866ad7b3d35d7dc4fd1373493ccd404a1153101af45f72d7a6dcc1a31a89b",
      "workload_http.py": "6d0047e30349d80ef076f34eef7172bf0f0e8ad07a00e6fae4f7aab8a6d57f07",
      "workload_service.py": "f9cd38791fac1ed5254aac7bbb170a4a395d289712dd8468ac8a70c538b8ca91"
    },
    "versions": {
      "PyJWT": "2.15.1",
      "PyYAML": "6.0.4",
      "agent-framework-core": "1.24.0",
      "annotated-types": "0.8.0",
      "anyio": "4.16.0",
      "attrs": "26.1.0",
      "cffi": "2.1.1",
      "click": "8.5.1",
      "cryptography": "51.0.1",
      "h11": "0.16.0",
      "httpcore2": "2.18.1",
      "httpx2": "2.18.1",
      "idna": "3.22",
      "jsonschema": "4.26.0",
      "jsonschema-specifications": "2025.9.1",
      "maf-sandbox": "0.53.1",
      "maf-sandbox-bicep": "0.25.1",
      "maf-sandbox-docker": "0.30.6",
      "maf-sandbox-mcp": "0.3.1",
      "mcp": "2.2.0",
      "mcp-types": "2.2.0",
      "msgspec": "0.22.0",
      "opentelemetry-api": "1.46.1",
      "pycparser": "3.12",
      "pydantic": "2.14.4",
      "pydantic_core": "2.50.5",
      "python-dotenv": "1.2.4",
      "python-multipart": "0.0.34",
      "referencing": "0.37.0",
      "regex": "2026.12.10",
      "rpds-py": "2026.9.1",
      "sse-starlette": "3.7.1",
      "starlette": "1.7.0",
      "truststore": "0.10.5",
      "typing-inspection": "0.4.5",
      "typing_extensions": "4.16.0",
      "uvicorn": "0.54.0"
    },
    "wheel_sha256": "36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1"
  },
  "cleanup_error_count": 0,
  "collection_error_type": "FileNotFoundError",
  "docker": {
    "ApiVersion": "1.48",
    "Arch": "amd64",
    "BuildTime": "2025-03-25T15:07:16.000000000+00:00",
    "Components": [
      {
        "Details": {
          "ApiVersion": "1.48",
          "Arch": "amd64",
          "BuildTime": "Tue Mar 25 15:07:16 2025",
          "Experimental": "false",
          "GitCommit": "6430e49",
          "GoVersion": "go1.23.7",
          "KernelVersion": "7.0.0-1020-azure",
          "MinAPIVersion": "1.24",
          "Os": "linux"
        },
        "Name": "Engine",
        "Version": "28.0.4"
      },
      {
        "Details": {
          "GitCommit": "b7a25261e029d68978bbf290df0a62fc819b3c51"
        },
        "Name": "containerd",
        "Version": "v2.4.2"
      },
      {
        "Details": {
          "GitCommit": "v1.5.3-0-g46365c62"
        },
        "Name": "runc",
        "Version": "1.5.3"
      },
      {
        "Details": {
          "GitCommit": "de40ad0"
        },
        "Name": "docker-init",
        "Version": "0.19.0"
      }
    ],
    "GitCommit": "6430e49",
    "GoVersion": "go1.23.7",
    "KernelVersion": "7.0.0-1020-azure",
    "MinAPIVersion": "1.24",
    "Os": "linux",
    "Platform": {
      "Name": "Docker Engine - Community"
    },
    "Version": "28.0.4"
  },
  "error_code": "gateway-failed",
  "error_type": "RuntimeError",
  "harness_sha256": {
    "_evidence.py": "c62290ec1f79a61c7e404d566dc8d38fcfc7b756e5346118049978007a28eb1f",
    "_provider.py": "f58b5571980e8674a91e409b4833bac0aa3c122df14db6c9b8ab6bdcc63199e2",
    "_windows_job.py": "92253337af3796e41b45e53a4b7221de973e6e6365b7bdef505f746487a30c3e",
    "_worker_restart.py": "8a199c0f698ffe99d426e58eb41cb65195164d1abc9a01f8611f13bd8aad23e5",
    "agent.py": "b59c906dbb0eebdbc0ba9290665a7b110a751880b4521b333d73c42bd13dadce"
  },
  "image": "sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3",
  "independent_owned_container_count": 0,
  "mode": "model",
  "node": "v26.8.1",
  "openclaw": "2026.11.10",
  "owned_empty": true,
  "owner_lock_released": true,
  "passed": false,
  "phase": "invalid-turn",
  "platform": "Linux-7.0.0-1020-azure-x86_64-with-glibc2.39",
  "processes_stopped": true,
  "provider": {
    "bicep_identifiers": {},
    "endpoint_sha256": "308241e7111832947f4614c87b2bb7f8a135c63fbac6cf5fce09ffa744c635de",
    "error_codes": {
      "initial-policy-prompt-changed": 7
    },
    "error_count": 7,
    "forwarded_responses": 0,
    "function_calls": {},
    "max_completion_tokens": 4096,
    "max_requests": 32,
    "observed_bicep_results": 0,
    "reasoning_effort": "none",
    "requested_model_sha256": "9a7e60cd1c7bb9d5493832103af02aca05272564b29e49852a9a0b5d8d96ec2c",
    "requests": 7,
    "response_model_sha256": [],
    "upstream_failures": []
  },
  "qualified": false,
  "recovery": {
    "attempts": 0,
    "containers": {
      "created": null,
      "destroyed": null
    },
    "events": [],
    "failed_attempts": null,
    "policy_check": {
      "content_format": null,
      "prompt_sha256": null,
      "runtime_sha256": null,
      "time_ns": null,
      "turn": null
    },
    "policy_diagnostic": {
      "actual_length": 861,
      "actual_sha256": "bfc1b906af4638c40b2197640d965ece466f2e33f565baade28436488a06700d",
      "content_format": "timestamped-text",
      "expected_length": 579,
      "first_mismatch": 579,
      "initial_prompt_present": true,
      "mismatch_kind": "newline",
      "policy_present": true,
      "prefix_length": 0,
      "suffix_length": 282,
      "timestamp_newline": false,
      "timestamp_space": false,
      "whitespace_matches": false
    },
    "profile": "pre-admission-initial-retry-policy-v1",
    "same_turn_retry": null
  },
  "report_sha256": "fbc75bbf673b84a4e89da9bd98a15cd866b7eec469c3095ac4fa9ee739d3526b",
  "sample_sha256": "b59c906dbb0eebdbc0ba9290665a7b110a751880b4521b333d73c42bd13dadce",
  "setup_error_codes": [],
  "turns": [],
  "uv": "uv 0.12.5 (x86_64-unknown-linux-gnu)",
  "worker_python": "Python 3.13.15"
}
```

</details>

The third attempt, [48893034277](https://github.com/sokolaidev/maf-extensions/actions/runs/48893034277), also refused with eight relay requests and zero model forwarding or selected Bicep calls. All three are harness refusals; they do not measure model compliance. The pinned [worker runtime](https://github.com/openclaw/openclaw/blob/v2026.11.10/src/worker/embedded-agent.runtime.ts) completes the pre-rendered Runtime line by appending host/OS/Node/shell facts, so the exact field order must also follow that worker path. The correction mirrors that ordering and its shell fallback.

<details>
<summary>Retained bounded record: 48893034277</summary>

#### OpenClaw native Linux Docker sample

Requested profile: model; actual Gateway, installed worker and Bicep compiler.

Private logs, tokens, sessions and assistant responses are not published.

```json
{
  "BICEP_IMAGE": "ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e",
  "GITHUB_RUN_ATTEMPT": "1",
  "GITHUB_RUN_ID": "48893034277",
  "GITHUB_SHA": "e8787cd53d3f4ecb2101697131f74a1739abe04d",
  "ImageOS": "ubuntu24",
  "ImageVersion": "20261129.29.1",
  "RUNNER_ARCH": "X64",
  "RUNNER_OS": "Linux",
  "actual_model": true,
  "artifact": {
    "modules": {
      "__init__.py": "6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430",
      "server.py": "c69866ad7b3d35d7dc4fd1373493ccd404a1153101af45f72d7a6dcc1a31a89b",
      "workload_http.py": "6d0047e30349d80ef076f34eef7172bf0f0e8ad07a00e6fae4f7aab8a6d57f07",
      "workload_service.py": "f9cd38791fac1ed5254aac7bbb170a4a395d289712dd8468ac8a70c538b8ca91"
    },
    "versions": {
      "PyJWT": "2.15.1",
      "PyYAML": "6.0.4",
      "agent-framework-core": "1.24.0",
      "annotated-types": "0.8.0",
      "anyio": "4.16.0",
      "attrs": "26.1.0",
      "cffi": "2.1.1",
      "click": "8.5.1",
      "cryptography": "51.0.1",
      "h11": "0.16.0",
      "httpcore2": "2.18.1",
      "httpx2": "2.18.1",
      "idna": "3.22",
      "jsonschema": "4.26.0",
      "jsonschema-specifications": "2025.9.1",
      "maf-sandbox": "0.53.1",
      "maf-sandbox-bicep": "0.25.1",
      "maf-sandbox-docker": "0.30.6",
      "maf-sandbox-mcp": "0.3.1",
      "mcp": "2.2.0",
      "mcp-types": "2.2.0",
      "msgspec": "0.22.0",
      "opentelemetry-api": "1.46.1",
      "pycparser": "3.12",
      "pydantic": "2.14.4",
      "pydantic_core": "2.50.5",
      "python-dotenv": "1.2.4",
      "python-multipart": "0.0.34",
      "referencing": "0.37.0",
      "regex": "2026.12.10",
      "rpds-py": "2026.9.1",
      "sse-starlette": "3.7.1",
      "starlette": "1.7.0",
      "truststore": "0.10.5",
      "typing-inspection": "0.4.5",
      "typing_extensions": "4.16.0",
      "uvicorn": "0.54.0"
    },
    "wheel_sha256": "36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1"
  },
  "cleanup_error_count": 0,
  "collection_error_type": "FileNotFoundError",
  "docker": {
    "ApiVersion": "1.48",
    "Arch": "amd64",
    "BuildTime": "2025-03-25T15:07:16.000000000+00:00",
    "Components": [
      {
        "Details": {
          "ApiVersion": "1.48",
          "Arch": "amd64",
          "BuildTime": "Tue Mar 25 15:07:16 2025",
          "Experimental": "false",
          "GitCommit": "6430e49",
          "GoVersion": "go1.23.7",
          "KernelVersion": "7.0.0-1020-azure",
          "MinAPIVersion": "1.24",
          "Os": "linux"
        },
        "Name": "Engine",
        "Version": "28.0.4"
      },
      {
        "Details": {
          "GitCommit": "b7a25261e029d68978bbf290df0a62fc819b3c51"
        },
        "Name": "containerd",
        "Version": "v2.4.2"
      },
      {
        "Details": {
          "GitCommit": "v1.5.3-0-g46365c62"
        },
        "Name": "runc",
        "Version": "1.5.3"
      },
      {
        "Details": {
          "GitCommit": "de40ad0"
        },
        "Name": "docker-init",
        "Version": "0.19.0"
      }
    ],
    "GitCommit": "6430e49",
    "GoVersion": "go1.23.7",
    "KernelVersion": "7.0.0-1020-azure",
    "MinAPIVersion": "1.24",
    "Os": "linux",
    "Platform": {
      "Name": "Docker Engine - Community"
    },
    "Version": "28.0.4"
  },
  "error_code": "gateway-failed",
  "error_type": "RuntimeError",
  "harness_sha256": {
    "_evidence.py": "c62290ec1f79a61c7e404d566dc8d38fcfc7b756e5346118049978007a28eb1f",
    "_provider.py": "f58b5571980e8674a91e409b4833bac0aa3c122df14db6c9b8ab6bdcc63199e2",
    "_windows_job.py": "92253337af3796e41b45e53a4b7221de973e6e6365b7bdef505f746487a30c3e",
    "_worker_restart.py": "8a199c0f698ffe99d426e58eb41cb65195164d1abc9a01f8611f13bd8aad23e5",
    "agent.py": "b59c906dbb0eebdbc0ba9290665a7b110a751880b4521b333d73c42bd13dadce"
  },
  "image": "sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3",
  "independent_owned_container_count": 0,
  "mode": "model",
  "node": "v26.8.1",
  "openclaw": "2026.11.10",
  "owned_empty": true,
  "owner_lock_released": true,
  "passed": false,
  "phase": "invalid-turn",
  "platform": "Linux-7.0.0-1020-azure-x86_64-with-glibc2.39",
  "processes_stopped": true,
  "provider": {
    "bicep_identifiers": {},
    "endpoint_sha256": "308241e7111832947f4614c87b2bb7f8a135c63fbac6cf5fce09ffa744c635de",
    "error_codes": {
      "initial-policy-prompt-changed": 8
    },
    "error_count": 8,
    "forwarded_responses": 0,
    "function_calls": {},
    "max_completion_tokens": 4096,
    "max_requests": 32,
    "observed_bicep_results": 0,
    "reasoning_effort": "none",
    "requested_model_sha256": "9a7e60cd1c7bb9d5493832103af02aca05272564b29e49852a9a0b5d8d96ec2c",
    "requests": 8,
    "response_model_sha256": [],
    "upstream_failures": []
  },
  "qualified": false,
  "recovery": {
    "attempts": 0,
    "containers": {
      "created": null,
      "destroyed": null
    },
    "events": [],
    "failed_attempts": null,
    "policy_check": {
      "content_format": null,
      "prompt_sha256": null,
      "runtime_sha256": null,
      "time_ns": null,
      "turn": null
    },
    "policy_diagnostic": {
      "actual_length": 861,
      "actual_sha256": "0c8f78f07eeaa43ae0fb27c8bf435df0524799d7d5e8dda08ad37b349597727e",
      "content_format": "timestamped-text",
      "expected_length": 579,
      "first_mismatch": 579,
      "initial_prompt_present": true,
      "mismatch_kind": "newline",
      "policy_present": true,
      "prefix_length": 0,
      "suffix_length": 282,
      "timestamp_newline": false,
      "timestamp_space": false,
      "whitespace_matches": false
    },
    "profile": "pre-admission-initial-retry-policy-v1",
    "same_turn_retry": null
  },
  "report_sha256": "3cf99138957ad244f087327a9e23c0f7773d59b5cb36c055f267c5cc949141dc",
  "sample_sha256": "b59c906dbb0eebdbc0ba9290665a7b110a751880b4521b333d73c42bd13dadce",
  "setup_error_codes": [],
  "turns": [],
  "uv": "uv 0.12.5 (x86_64-unknown-linux-gnu)",
  "worker_python": "Python 3.13.15"
}
```

</details>

The transport preserves the relocated Runtime text on the first user message in subsequent requests. That differs from the later operator-resume message checked by the existing profile. The initial-policy guard therefore needs this first-message projection without changing the existing resume contract.

### Exact route observation

[Diagnostic 48893976511](https://github.com/sokolaidev/maf-extensions/actions/runs/48893976511), on `7b713602c1e57d85a29a0551904fe7af1e1f940c`, established that the actual Runtime line contains matching agent, session, host, OS, Node, model, default-model and shell values, plus `active_node` and `active_node_identity`; it contains no channel fields. The earlier webchat/worker reconstruction was therefore the wrong route. This diagnostic again refused before model forwarding, so it measured no retry behavior.

The final reconstruction follows [the Runtime renderer](https://github.com/openclaw/openclaw/blob/v2026.11.10/src/agents/system-prompt-runtime.ts) in its declared field order. The isolated Gateway has no paired active node or requester profile, for which [active-node context](https://github.com/openclaw/openclaw/blob/v2026.11.10/src/infra/active-node-context.ts) supplies `unknown` for both fields. Its HTTP request disables delivery; [runtime prompt preparation](https://github.com/openclaw/openclaw/blob/v2026.11.10/src/agents/runtime-prompt.ts) therefore omits channel presentation fields. This supersedes the earlier channel/worker hypotheses. Host facts and the sample session remain independently reconstructed, and the complete line must match exactly.

<details>
<summary>Retained bounded record: 48893976511</summary>

#### OpenClaw native Linux Docker sample

Requested profile: model; actual Gateway, installed worker and Bicep compiler.

Private logs, tokens, sessions and assistant responses are not published.

```json
{
  "BICEP_IMAGE": "ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e",
  "GITHUB_RUN_ATTEMPT": "1",
  "GITHUB_RUN_ID": "48893976511",
  "GITHUB_SHA": "7b713602c1e57d85a29a0551904fe7af1e1f940c",
  "ImageOS": "ubuntu24",
  "ImageVersion": "20261129.29.1",
  "RUNNER_ARCH": "X64",
  "RUNNER_OS": "Linux",
  "actual_model": true,
  "artifact": {
    "modules": {
      "__init__.py": "6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430",
      "server.py": "c69866ad7b3d35d7dc4fd1373493ccd404a1153101af45f72d7a6dcc1a31a89b",
      "workload_http.py": "6d0047e30349d80ef076f34eef7172bf0f0e8ad07a00e6fae4f7aab8a6d57f07",
      "workload_service.py": "f9cd38791fac1ed5254aac7bbb170a4a395d289712dd8468ac8a70c538b8ca91"
    },
    "versions": {
      "PyJWT": "2.15.1",
      "PyYAML": "6.0.4",
      "agent-framework-core": "1.24.0",
      "annotated-types": "0.8.0",
      "anyio": "4.16.0",
      "attrs": "26.1.0",
      "cffi": "2.1.1",
      "click": "8.5.1",
      "cryptography": "51.0.1",
      "h11": "0.16.0",
      "httpcore2": "2.18.1",
      "httpx2": "2.18.1",
      "idna": "3.22",
      "jsonschema": "4.26.0",
      "jsonschema-specifications": "2025.9.1",
      "maf-sandbox": "0.53.1",
      "maf-sandbox-bicep": "0.25.1",
      "maf-sandbox-docker": "0.30.6",
      "maf-sandbox-mcp": "0.3.1",
      "mcp": "2.2.0",
      "mcp-types": "2.2.0",
      "msgspec": "0.22.0",
      "opentelemetry-api": "1.46.1",
      "pycparser": "3.12",
      "pydantic": "2.14.4",
      "pydantic_core": "2.50.5",
      "python-dotenv": "1.2.4",
      "python-multipart": "0.0.34",
      "referencing": "0.37.0",
      "regex": "2026.12.10",
      "rpds-py": "2026.9.1",
      "sse-starlette": "3.7.1",
      "starlette": "1.7.0",
      "truststore": "0.10.5",
      "typing-inspection": "0.4.5",
      "typing_extensions": "4.16.0",
      "uvicorn": "0.54.0"
    },
    "wheel_sha256": "36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1"
  },
  "cleanup_error_count": 0,
  "collection_error_type": "FileNotFoundError",
  "docker": {
    "ApiVersion": "1.48",
    "Arch": "amd64",
    "BuildTime": "2025-03-25T15:07:16.000000000+00:00",
    "Components": [
      {
        "Details": {
          "ApiVersion": "1.48",
          "Arch": "amd64",
          "BuildTime": "Tue Mar 25 15:07:16 2025",
          "Experimental": "false",
          "GitCommit": "6430e49",
          "GoVersion": "go1.23.7",
          "KernelVersion": "7.0.0-1020-azure",
          "MinAPIVersion": "1.24",
          "Os": "linux"
        },
        "Name": "Engine",
        "Version": "28.0.4"
      },
      {
        "Details": {
          "GitCommit": "b7a25261e029d68978bbf290df0a62fc819b3c51"
        },
        "Name": "containerd",
        "Version": "v2.4.2"
      },
      {
        "Details": {
          "GitCommit": "v1.5.3-0-g46365c62"
        },
        "Name": "runc",
        "Version": "1.5.3"
      },
      {
        "Details": {
          "GitCommit": "de40ad0"
        },
        "Name": "docker-init",
        "Version": "0.19.0"
      }
    ],
    "GitCommit": "6430e49",
    "GoVersion": "go1.23.7",
    "KernelVersion": "7.0.0-1020-azure",
    "MinAPIVersion": "1.24",
    "Os": "linux",
    "Platform": {
      "Name": "Docker Engine - Community"
    },
    "Version": "28.0.4"
  },
  "error_code": "gateway-failed",
  "error_type": "RuntimeError",
  "harness_sha256": {
    "_evidence.py": "c62290ec1f79a61c7e404d566dc8d38fcfc7b756e5346118049978007a28eb1f",
    "_provider.py": "f58b5571980e8674a91e409b4833bac0aa3c122df14db6c9b8ab6bdcc63199e2",
    "_windows_job.py": "92253337af3796e41b45e53a4b7221de973e6e6365b7bdef505f746487a30c3e",
    "_worker_restart.py": "dac3547547b26ca7a702acd00f9122d54db624d461fc177faedacf1d8f25c7b9",
    "agent.py": "b59c906dbb0eebdbc0ba9290665a7b110a751880b4521b333d73c42bd13dadce"
  },
  "image": "sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3",
  "independent_owned_container_count": 0,
  "mode": "model",
  "node": "v26.8.1",
  "openclaw": "2026.11.10",
  "owned_empty": true,
  "owner_lock_released": true,
  "passed": false,
  "phase": "invalid-turn",
  "platform": "Linux-7.0.0-1020-azure-x86_64-with-glibc2.39",
  "processes_stopped": true,
  "provider": {
    "bicep_identifiers": {},
    "endpoint_sha256": "308241e7111832947f4614c87b2bb7f8a135c63fbac6cf5fce09ffa744c635de",
    "error_codes": {
      "initial-policy-prompt-changed": 8
    },
    "error_count": 8,
    "forwarded_responses": 0,
    "function_calls": {},
    "max_completion_tokens": 4096,
    "max_requests": 32,
    "observed_bicep_results": 0,
    "reasoning_effort": "none",
    "requested_model_sha256": "9a7e60cd1c7bb9d5493832103af02aca05272564b29e49852a9a0b5d8d96ec2c",
    "requests": 8,
    "response_model_sha256": [],
    "upstream_failures": []
  },
  "qualified": false,
  "recovery": {
    "attempts": 0,
    "containers": {
      "created": null,
      "destroyed": null
    },
    "events": [],
    "failed_attempts": null,
    "policy_check": {
      "content_format": null,
      "prompt_sha256": null,
      "runtime_sha256": null,
      "time_ns": null,
      "turn": null
    },
    "policy_diagnostic": {
      "actual_length": 861,
      "actual_sha256": "ed51a812f5c7386455650974f377907de910a696ab8b32a277cf9fa3eba776fa",
      "content_format": "timestamped-text",
      "expected_length": 579,
      "expected_runtime_length": 286,
      "first_mismatch": 579,
      "initial_prompt_present": true,
      "mismatch_kind": "newline",
      "policy_present": true,
      "prefix_length": 0,
      "runtime_field_matches": {
        "active_node": false,
        "active_node_identity": false,
        "agent": true,
        "default_model": true,
        "host": true,
        "model": true,
        "node": true,
        "os": true,
        "session": true,
        "shell": true
      },
      "runtime_header": true,
      "runtime_known_values": {
        "agent": "main",
        "default_model": "sample/sample",
        "model": "sample/sample",
        "shell": "bash"
      },
      "suffix_length": 282,
      "timestamp_newline": false,
      "timestamp_space": false,
      "unknown_runtime_fields": 0,
      "whitespace_matches": false
    },
    "profile": "pre-admission-initial-retry-policy-v1",
    "same_turn_retry": null
  },
  "report_sha256": "2d928f3d9a13df9ff9b065160c39f5d040de76edc78f6e927ab5344aa5ef76b3",
  "sample_sha256": "b59c906dbb0eebdbc0ba9290665a7b110a751880b4521b333d73c42bd13dadce",
  "setup_error_codes": [],
  "turns": [],
  "uv": "uv 0.12.5 (x86_64-unknown-linux-gnu)",
  "worker_python": "Python 3.13.15"
}
```

</details>

### Fixed three-attempt initial-policy campaign

Candidate `ad1beb9ca65b704989c564d6fcd4bbd3fd55a0a2` reached the real model in all three attempts. All three observed the exact initial policy before the outage, stopped and restarted the worker, and selected a new Bicep call in the same turn with identical source after readiness. Each forwarded four model responses with zero provider errors. This establishes retry selection for this pinned setup, not successful compiler recovery: all three stopped in `invalid-turn` with no accepted compiler result or repair, and qualification remained **0/3**. The report classified the rejection only as `RuntimeError` / `other`; a separate diagnostic attempt adds fixed failure codes without changing the policy or acceptance checks.

All three confirmed process shutdown, owner-lock release and an empty owned-container inventory. Docker execution counts remain unproven: the sample failed before writing the Docker event evidence, so collection reports `FileNotFoundError` and null created/destroyed counts. One observed Bicep projection per attempt is not evidence that the compiler completed.

<details>
<summary>Initial-policy campaign attempt 48895139244: same-turn retry selected; qualification failed</summary>

[Hosted run](https://github.com/sokolaidev/maf-extensions/actions/runs/48895139244). Candidate `ad1beb9ca65b704989c564d6fcd4bbd3fd55a0a2`.

#### OpenClaw native Linux Docker sample

Requested profile: model; actual Gateway, installed worker and Bicep compiler.

Private logs, tokens, sessions and assistant responses are not published.

```json
{
  "BICEP_IMAGE": "ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e",
  "GITHUB_RUN_ATTEMPT": "1",
  "GITHUB_RUN_ID": "48895139244",
  "GITHUB_SHA": "ad1beb9ca65b704989c564d6fcd4bbd3fd55a0a2",
  "ImageOS": "ubuntu24",
  "ImageVersion": "20261129.29.1",
  "RUNNER_ARCH": "X64",
  "RUNNER_OS": "Linux",
  "actual_model": true,
  "artifact": {
    "modules": {
      "__init__.py": "6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430",
      "server.py": "c69866ad7b3d35d7dc4fd1373493ccd404a1153101af45f72d7a6dcc1a31a89b",
      "workload_http.py": "6d0047e30349d80ef076f34eef7172bf0f0e8ad07a00e6fae4f7aab8a6d57f07",
      "workload_service.py": "f9cd38791fac1ed5254aac7bbb170a4a395d289712dd8468ac8a70c538b8ca91"
    },
    "versions": {
      "PyJWT": "2.15.1",
      "PyYAML": "6.0.4",
      "agent-framework-core": "1.24.0",
      "annotated-types": "0.8.0",
      "anyio": "4.16.0",
      "attrs": "26.1.0",
      "cffi": "2.1.1",
      "click": "8.5.1",
      "cryptography": "51.0.1",
      "h11": "0.16.0",
      "httpcore2": "2.18.1",
      "httpx2": "2.18.1",
      "idna": "3.22",
      "jsonschema": "4.26.0",
      "jsonschema-specifications": "2025.9.1",
      "maf-sandbox": "0.53.1",
      "maf-sandbox-bicep": "0.25.1",
      "maf-sandbox-docker": "0.30.6",
      "maf-sandbox-mcp": "0.3.1",
      "mcp": "2.2.0",
      "mcp-types": "2.2.0",
      "msgspec": "0.22.0",
      "opentelemetry-api": "1.46.1",
      "pycparser": "3.12",
      "pydantic": "2.14.4",
      "pydantic_core": "2.50.5",
      "python-dotenv": "1.2.4",
      "python-multipart": "0.0.34",
      "referencing": "0.37.0",
      "regex": "2026.12.10",
      "rpds-py": "2026.9.1",
      "sse-starlette": "3.7.1",
      "starlette": "1.7.0",
      "truststore": "0.10.5",
      "typing-inspection": "0.4.5",
      "typing_extensions": "4.16.0",
      "uvicorn": "0.54.0"
    },
    "wheel_sha256": "36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1"
  },
  "cleanup_error_count": 0,
  "collection_error_type": "FileNotFoundError",
  "docker": {
    "ApiVersion": "1.48",
    "Arch": "amd64",
    "BuildTime": "2025-03-25T15:07:16.000000000+00:00",
    "Components": [
      {
        "Details": {
          "ApiVersion": "1.48",
          "Arch": "amd64",
          "BuildTime": "Tue Mar 25 15:07:16 2025",
          "Experimental": "false",
          "GitCommit": "6430e49",
          "GoVersion": "go1.23.7",
          "KernelVersion": "7.0.0-1020-azure",
          "MinAPIVersion": "1.24",
          "Os": "linux"
        },
        "Name": "Engine",
        "Version": "28.0.4"
      },
      {
        "Details": {
          "GitCommit": "b7a25261e029d68978bbf290df0a62fc819b3c51"
        },
        "Name": "containerd",
        "Version": "v2.4.2"
      },
      {
        "Details": {
          "GitCommit": "v1.5.3-0-g46365c62"
        },
        "Name": "runc",
        "Version": "1.5.3"
      },
      {
        "Details": {
          "GitCommit": "de40ad0"
        },
        "Name": "docker-init",
        "Version": "0.19.0"
      }
    ],
    "GitCommit": "6430e49",
    "GoVersion": "go1.23.7",
    "KernelVersion": "7.0.0-1020-azure",
    "MinAPIVersion": "1.24",
    "Os": "linux",
    "Platform": {
      "Name": "Docker Engine - Community"
    },
    "Version": "28.0.4"
  },
  "error_code": "other",
  "error_type": "RuntimeError",
  "harness_sha256": {
    "_evidence.py": "c62290ec1f79a61c7e404d566dc8d38fcfc7b756e5346118049978007a28eb1f",
    "_provider.py": "f58b5571980e8674a91e409b4833bac0aa3c122df14db6c9b8ab6bdcc63199e2",
    "_windows_job.py": "92253337af3796e41b45e53a4b7221de973e6e6365b7bdef505f746487a30c3e",
    "_worker_restart.py": "09f65665c02332bfaf558f9e884ba54c48cedbaa32f660c6e5d5bed719b6b0e6",
    "agent.py": "b59c906dbb0eebdbc0ba9290665a7b110a751880b4521b333d73c42bd13dadce"
  },
  "image": "sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3",
  "independent_owned_container_count": 0,
  "mode": "model",
  "node": "v26.8.1",
  "openclaw": "2026.11.10",
  "owned_empty": true,
  "owner_lock_released": true,
  "passed": false,
  "phase": "invalid-turn",
  "platform": "Linux-7.0.0-1020-azure-x86_64-with-glibc2.39",
  "processes_stopped": true,
  "provider": {
    "bicep_identifiers": {
      "canonical": 2
    },
    "endpoint_sha256": "308241e7111832947f4614c87b2bb7f8a135c63fbac6cf5fce09ffa744c635de",
    "error_codes": {},
    "error_count": 0,
    "forwarded_responses": 4,
    "function_calls": {
      "dispatch_action": 2,
      "tool_describe": 1
    },
    "max_completion_tokens": 4096,
    "max_requests": 32,
    "observed_bicep_results": 1,
    "reasoning_effort": "none",
    "requested_model_sha256": "9a7e60cd1c7bb9d5493832103af02aca05272564b29e49852a9a0b5d8d96ec2c",
    "requests": 4,
    "response_model_sha256": [
      "b8be814ffed8fd2f3fc7c660d5f2038c33c02a1d0ed3a6a31e542bb97c23813a"
    ],
    "upstream_failures": []
  },
  "qualified": false,
  "recovery": {
    "attempts": 2,
    "containers": {
      "created": null,
      "destroyed": null
    },
    "events": [
      {
        "call": "cb477f7a027fad350dffe806794c4a82ca8f50161f340cff2b3365109498bd0b",
        "event": "worker_stopped",
        "time_ns": 1797030537202795530,
        "turn": "28c261c948fd1fbd2779f3fd3ddb0f724c5c2388cbebbb4d03790e7882d3e58f"
      },
      {
        "call": "cb477f7a027fad350dffe806794c4a82ca8f50161f340cff2b3365109498bd0b",
        "event": "failure_observed",
        "message_sha256": "1180f5fc56c47566bd6b27a94b557966b04f0d498766113c65c7fb8e12a83255",
        "time_ns": 1797030537298178142,
        "turn": "28c261c948fd1fbd2779f3fd3ddb0f724c5c2388cbebbb4d03790e7882d3e58f"
      },
      {
        "event": "worker_ready",
        "time_ns": 1797030538317698686
      },
      {
        "call": "bd450e70c2293e8a5b52e0b5147bd9fb8a034c1ae9cfa0e5f3533444d8da1714",
        "event": "retry_selected",
        "time_ns": 1797030539905444866,
        "turn": "28c261c948fd1fbd2779f3fd3ddb0f724c5c2388cbebbb4d03790e7882d3e58f"
      }
    ],
    "failed_attempts": null,
    "policy_check": {
      "content_format": "timestamped-text",
      "prompt_sha256": "2754918c4213f03d550bc6bf4273ff3ad16f639ba48bb343bf7c35c2d1e45700",
      "runtime_sha256": "7ba67d90b424fd5a927e9c4498f0f00832ca454060e3abec660ae731a1f4cbdf",
      "time_ns": 1797030533927974441,
      "turn": "28c261c948fd1fbd2779f3fd3ddb0f724c5c2388cbebbb4d03790e7882d3e58f"
    },
    "policy_diagnostic": {
      "actual_length": 861,
      "actual_sha256": "2c675939d628b507f16ef64dacf4d20848edc40cc8d3489a51fc1b0a799496c6",
      "content_format": "timestamped-text",
      "expected_length": 579,
      "expected_runtime_length": 282,
      "first_mismatch": 579,
      "initial_prompt_present": true,
      "mismatch_kind": "newline",
      "policy_present": true,
      "prefix_length": 0,
      "runtime_field_matches": {
        "active_node": true,
        "active_node_identity": true,
        "agent": true,
        "default_model": true,
        "host": true,
        "model": true,
        "node": true,
        "os": true,
        "session": true,
        "shell": true
      },
      "runtime_field_order": [
        "agent",
        "session",
        "host",
        "os",
        "node",
        "active_node",
        "active_node_identity",
        "model",
        "default_model",
        "shell"
      ],
      "runtime_header": true,
      "runtime_known_values": {
        "active_node": "unknown",
        "active_node_identity": "unknown",
        "agent": "main",
        "default_model": "sample/sample",
        "model": "sample/sample",
        "shell": "bash"
      },
      "suffix_length": 282,
      "timestamp_newline": false,
      "timestamp_space": false,
      "unknown_runtime_fields": 0,
      "whitespace_matches": false
    },
    "profile": "pre-admission-initial-retry-policy-v1",
    "same_turn_retry": null
  },
  "report_sha256": "3e41dbdf4ba90653b86b87fb51b5e4f68b8a73d514bf7720a5b57c3f0beece50",
  "sample_sha256": "b59c906dbb0eebdbc0ba9290665a7b110a751880b4521b333d73c42bd13dadce",
  "setup_error_codes": [],
  "tool_evidence_sha256": "c26f1a76ba27d821e02402a226b70b947c01402d477cc5fafefae7d0b38263d1",
  "turns": [],
  "uv": "uv 0.12.5 (x86_64-unknown-linux-gnu)",
  "worker_python": "Python 3.13.15"
}
```

</details>

<details>
<summary>Initial-policy campaign attempt 48895380327: same-turn retry selected; qualification failed</summary>

[Hosted run](https://github.com/sokolaidev/maf-extensions/actions/runs/48895380327). Candidate `ad1beb9ca65b704989c564d6fcd4bbd3fd55a0a2`.

#### OpenClaw native Linux Docker sample

Requested profile: model; actual Gateway, installed worker and Bicep compiler.

Private logs, tokens, sessions and assistant responses are not published.

```json
{
  "BICEP_IMAGE": "ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e",
  "GITHUB_RUN_ATTEMPT": "1",
  "GITHUB_RUN_ID": "48895380327",
  "GITHUB_SHA": "ad1beb9ca65b704989c564d6fcd4bbd3fd55a0a2",
  "ImageOS": "ubuntu24",
  "ImageVersion": "20261129.29.1",
  "RUNNER_ARCH": "X64",
  "RUNNER_OS": "Linux",
  "actual_model": true,
  "artifact": {
    "modules": {
      "__init__.py": "6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430",
      "server.py": "c69866ad7b3d35d7dc4fd1373493ccd404a1153101af45f72d7a6dcc1a31a89b",
      "workload_http.py": "6d0047e30349d80ef076f34eef7172bf0f0e8ad07a00e6fae4f7aab8a6d57f07",
      "workload_service.py": "f9cd38791fac1ed5254aac7bbb170a4a395d289712dd8468ac8a70c538b8ca91"
    },
    "versions": {
      "PyJWT": "2.15.1",
      "PyYAML": "6.0.4",
      "agent-framework-core": "1.24.0",
      "annotated-types": "0.8.0",
      "anyio": "4.16.0",
      "attrs": "26.1.0",
      "cffi": "2.1.1",
      "click": "8.5.1",
      "cryptography": "51.0.1",
      "h11": "0.16.0",
      "httpcore2": "2.18.1",
      "httpx2": "2.18.1",
      "idna": "3.22",
      "jsonschema": "4.26.0",
      "jsonschema-specifications": "2025.9.1",
      "maf-sandbox": "0.53.1",
      "maf-sandbox-bicep": "0.25.1",
      "maf-sandbox-docker": "0.30.6",
      "maf-sandbox-mcp": "0.3.1",
      "mcp": "2.2.0",
      "mcp-types": "2.2.0",
      "msgspec": "0.22.0",
      "opentelemetry-api": "1.46.1",
      "pycparser": "3.12",
      "pydantic": "2.14.4",
      "pydantic_core": "2.50.5",
      "python-dotenv": "1.2.4",
      "python-multipart": "0.0.34",
      "referencing": "0.37.0",
      "regex": "2026.12.10",
      "rpds-py": "2026.9.1",
      "sse-starlette": "3.7.1",
      "starlette": "1.7.0",
      "truststore": "0.10.5",
      "typing-inspection": "0.4.5",
      "typing_extensions": "4.16.0",
      "uvicorn": "0.54.0"
    },
    "wheel_sha256": "36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1"
  },
  "cleanup_error_count": 0,
  "collection_error_type": "FileNotFoundError",
  "docker": {
    "ApiVersion": "1.48",
    "Arch": "amd64",
    "BuildTime": "2025-03-25T15:07:16.000000000+00:00",
    "Components": [
      {
        "Details": {
          "ApiVersion": "1.48",
          "Arch": "amd64",
          "BuildTime": "Tue Mar 25 15:07:16 2025",
          "Experimental": "false",
          "GitCommit": "6430e49",
          "GoVersion": "go1.23.7",
          "KernelVersion": "7.0.0-1020-azure",
          "MinAPIVersion": "1.24",
          "Os": "linux"
        },
        "Name": "Engine",
        "Version": "28.0.4"
      },
      {
        "Details": {
          "GitCommit": "b7a25261e029d68978bbf290df0a62fc819b3c51"
        },
        "Name": "containerd",
        "Version": "v2.4.2"
      },
      {
        "Details": {
          "GitCommit": "v1.5.3-0-g46365c62"
        },
        "Name": "runc",
        "Version": "1.5.3"
      },
      {
        "Details": {
          "GitCommit": "de40ad0"
        },
        "Name": "docker-init",
        "Version": "0.19.0"
      }
    ],
    "GitCommit": "6430e49",
    "GoVersion": "go1.23.7",
    "KernelVersion": "7.0.0-1020-azure",
    "MinAPIVersion": "1.24",
    "Os": "linux",
    "Platform": {
      "Name": "Docker Engine - Community"
    },
    "Version": "28.0.4"
  },
  "error_code": "other",
  "error_type": "RuntimeError",
  "harness_sha256": {
    "_evidence.py": "c62290ec1f79a61c7e404d566dc8d38fcfc7b756e5346118049978007a28eb1f",
    "_provider.py": "f58b5571980e8674a91e409b4833bac0aa3c122df14db6c9b8ab6bdcc63199e2",
    "_windows_job.py": "92253337af3796e41b45e53a4b7221de973e6e6365b7bdef505f746487a30c3e",
    "_worker_restart.py": "09f65665c02332bfaf558f9e884ba54c48cedbaa32f660c6e5d5bed719b6b0e6",
    "agent.py": "b59c906dbb0eebdbc0ba9290665a7b110a751880b4521b333d73c42bd13dadce"
  },
  "image": "sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3",
  "independent_owned_container_count": 0,
  "mode": "model",
  "node": "v26.8.1",
  "openclaw": "2026.11.10",
  "owned_empty": true,
  "owner_lock_released": true,
  "passed": false,
  "phase": "invalid-turn",
  "platform": "Linux-7.0.0-1020-azure-x86_64-with-glibc2.39",
  "processes_stopped": true,
  "provider": {
    "bicep_identifiers": {
      "canonical": 2
    },
    "endpoint_sha256": "308241e7111832947f4614c87b2bb7f8a135c63fbac6cf5fce09ffa744c635de",
    "error_codes": {},
    "error_count": 0,
    "forwarded_responses": 4,
    "function_calls": {
      "dispatch_action": 2,
      "tool_describe": 1
    },
    "max_completion_tokens": 4096,
    "max_requests": 32,
    "observed_bicep_results": 1,
    "reasoning_effort": "none",
    "requested_model_sha256": "9a7e60cd1c7bb9d5493832103af02aca05272564b29e49852a9a0b5d8d96ec2c",
    "requests": 4,
    "response_model_sha256": [
      "b8be814ffed8fd2f3fc7c660d5f2038c33c02a1d0ed3a6a31e542bb97c23813a"
    ],
    "upstream_failures": []
  },
  "qualified": false,
  "recovery": {
    "attempts": 2,
    "containers": {
      "created": null,
      "destroyed": null
    },
    "events": [
      {
        "call": "bb938edca5717ce9790ae6761efb1b21c1f9bff055519105bb50213058a13e9b",
        "event": "worker_stopped",
        "time_ns": 1797030633984921097,
        "turn": "97598f6523a5cedf5b16dd5be5901d70a73ec5ae25ae8e23d354b23232646114"
      },
      {
        "call": "bb938edca5717ce9790ae6761efb1b21c1f9bff055519105bb50213058a13e9b",
        "event": "failure_observed",
        "message_sha256": "baf312a1d5b29ff4f7cb850bd03ce06923f3acc82c300d8f1732981d8caa9e5f",
        "time_ns": 1797030634165944298,
        "turn": "97598f6523a5cedf5b16dd5be5901d70a73ec5ae25ae8e23d354b23232646114"
      },
      {
        "event": "worker_ready",
        "time_ns": 1797030634936125363
      },
      {
        "call": "7a59e1029491a8737c0823bd0ca13fb9c3c52b5ba8554c36406545ff0cced2fd",
        "event": "retry_selected",
        "time_ns": 1797030636477053166,
        "turn": "97598f6523a5cedf5b16dd5be5901d70a73ec5ae25ae8e23d354b23232646114"
      }
    ],
    "failed_attempts": null,
    "policy_check": {
      "content_format": "timestamped-text",
      "prompt_sha256": "2754918c4213f03d550bc6bf4273ff3ad16f639ba48bb343bf7c35c2d1e45700",
      "runtime_sha256": "88b616fe3d4015b5110e398a10b6a7d0d73f30020cd7e40940133bd3b727954b",
      "time_ns": 1797030631110999572,
      "turn": "97598f6523a5cedf5b16dd5be5901d70a73ec5ae25ae8e23d354b23232646114"
    },
    "policy_diagnostic": {
      "actual_length": 861,
      "actual_sha256": "158f6d1bfbd02dd5fcdc2fc3119d85a5d16a818918a665a702286209c4a5d41a",
      "content_format": "timestamped-text",
      "expected_length": 579,
      "expected_runtime_length": 282,
      "first_mismatch": 579,
      "initial_prompt_present": true,
      "mismatch_kind": "newline",
      "policy_present": true,
      "prefix_length": 0,
      "runtime_field_matches": {
        "active_node": true,
        "active_node_identity": true,
        "agent": true,
        "default_model": true,
        "host": true,
        "model": true,
        "node": true,
        "os": true,
        "session": true,
        "shell": true
      },
      "runtime_field_order": [
        "agent",
        "session",
        "host",
        "os",
        "node",
        "active_node",
        "active_node_identity",
        "model",
        "default_model",
        "shell"
      ],
      "runtime_header": true,
      "runtime_known_values": {
        "active_node": "unknown",
        "active_node_identity": "unknown",
        "agent": "main",
        "default_model": "sample/sample",
        "model": "sample/sample",
        "shell": "bash"
      },
      "suffix_length": 282,
      "timestamp_newline": false,
      "timestamp_space": false,
      "unknown_runtime_fields": 0,
      "whitespace_matches": false
    },
    "profile": "pre-admission-initial-retry-policy-v1",
    "same_turn_retry": null
  },
  "report_sha256": "a531f21a2b13265265832f87fb40ac6c804e615ce4f8ae6a4666c38ac117021f",
  "sample_sha256": "b59c906dbb0eebdbc0ba9290665a7b110a751880b4521b333d73c42bd13dadce",
  "setup_error_codes": [],
  "tool_evidence_sha256": "12ca17ca4d451bc70a885644253dc1ddbad6a2a3a02e20d531f973e7e63b7aea",
  "turns": [],
  "uv": "uv 0.12.5 (x86_64-unknown-linux-gnu)",
  "worker_python": "Python 3.13.15"
}
```

</details>

<details>
<summary>Initial-policy campaign attempt 48895629514: same-turn retry selected; qualification failed</summary>

[Hosted run](https://github.com/sokolaidev/maf-extensions/actions/runs/48895629514). Candidate `ad1beb9ca65b704989c564d6fcd4bbd3fd55a0a2`.

#### OpenClaw native Linux Docker sample

Requested profile: model; actual Gateway, installed worker and Bicep compiler.

Private logs, tokens, sessions and assistant responses are not published.

```json
{
  "BICEP_IMAGE": "ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e",
  "GITHUB_RUN_ATTEMPT": "1",
  "GITHUB_RUN_ID": "48895629514",
  "GITHUB_SHA": "ad1beb9ca65b704989c564d6fcd4bbd3fd55a0a2",
  "ImageOS": "ubuntu24",
  "ImageVersion": "20261129.29.1",
  "RUNNER_ARCH": "X64",
  "RUNNER_OS": "Linux",
  "actual_model": true,
  "artifact": {
    "modules": {
      "__init__.py": "6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430",
      "server.py": "c69866ad7b3d35d7dc4fd1373493ccd404a1153101af45f72d7a6dcc1a31a89b",
      "workload_http.py": "6d0047e30349d80ef076f34eef7172bf0f0e8ad07a00e6fae4f7aab8a6d57f07",
      "workload_service.py": "f9cd38791fac1ed5254aac7bbb170a4a395d289712dd8468ac8a70c538b8ca91"
    },
    "versions": {
      "PyJWT": "2.15.1",
      "PyYAML": "6.0.4",
      "agent-framework-core": "1.24.0",
      "annotated-types": "0.8.0",
      "anyio": "4.16.0",
      "attrs": "26.1.0",
      "cffi": "2.1.1",
      "click": "8.5.1",
      "cryptography": "51.0.1",
      "h11": "0.16.0",
      "httpcore2": "2.18.1",
      "httpx2": "2.18.1",
      "idna": "3.22",
      "jsonschema": "4.26.0",
      "jsonschema-specifications": "2025.9.1",
      "maf-sandbox": "0.53.1",
      "maf-sandbox-bicep": "0.25.1",
      "maf-sandbox-docker": "0.30.6",
      "maf-sandbox-mcp": "0.3.1",
      "mcp": "2.2.0",
      "mcp-types": "2.2.0",
      "msgspec": "0.22.0",
      "opentelemetry-api": "1.46.1",
      "pycparser": "3.12",
      "pydantic": "2.14.4",
      "pydantic_core": "2.50.5",
      "python-dotenv": "1.2.4",
      "python-multipart": "0.0.34",
      "referencing": "0.37.0",
      "regex": "2026.12.10",
      "rpds-py": "2026.9.1",
      "sse-starlette": "3.7.1",
      "starlette": "1.7.0",
      "truststore": "0.10.5",
      "typing-inspection": "0.4.5",
      "typing_extensions": "4.16.0",
      "uvicorn": "0.54.0"
    },
    "wheel_sha256": "36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1"
  },
  "cleanup_error_count": 0,
  "collection_error_type": "FileNotFoundError",
  "docker": {
    "ApiVersion": "1.48",
    "Arch": "amd64",
    "BuildTime": "2025-03-25T15:07:16.000000000+00:00",
    "Components": [
      {
        "Details": {
          "ApiVersion": "1.48",
          "Arch": "amd64",
          "BuildTime": "Tue Mar 25 15:07:16 2025",
          "Experimental": "false",
          "GitCommit": "6430e49",
          "GoVersion": "go1.23.7",
          "KernelVersion": "7.0.0-1020-azure",
          "MinAPIVersion": "1.24",
          "Os": "linux"
        },
        "Name": "Engine",
        "Version": "28.0.4"
      },
      {
        "Details": {
          "GitCommit": "b7a25261e029d68978bbf290df0a62fc819b3c51"
        },
        "Name": "containerd",
        "Version": "v2.4.2"
      },
      {
        "Details": {
          "GitCommit": "v1.5.3-0-g46365c62"
        },
        "Name": "runc",
        "Version": "1.5.3"
      },
      {
        "Details": {
          "GitCommit": "de40ad0"
        },
        "Name": "docker-init",
        "Version": "0.19.0"
      }
    ],
    "GitCommit": "6430e49",
    "GoVersion": "go1.23.7",
    "KernelVersion": "7.0.0-1020-azure",
    "MinAPIVersion": "1.24",
    "Os": "linux",
    "Platform": {
      "Name": "Docker Engine - Community"
    },
    "Version": "28.0.4"
  },
  "error_code": "other",
  "error_type": "RuntimeError",
  "harness_sha256": {
    "_evidence.py": "c62290ec1f79a61c7e404d566dc8d38fcfc7b756e5346118049978007a28eb1f",
    "_provider.py": "f58b5571980e8674a91e409b4833bac0aa3c122df14db6c9b8ab6bdcc63199e2",
    "_windows_job.py": "92253337af3796e41b45e53a4b7221de973e6e6365b7bdef505f746487a30c3e",
    "_worker_restart.py": "09f65665c02332bfaf558f9e884ba54c48cedbaa32f660c6e5d5bed719b6b0e6",
    "agent.py": "b59c906dbb0eebdbc0ba9290665a7b110a751880b4521b333d73c42bd13dadce"
  },
  "image": "sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3",
  "independent_owned_container_count": 0,
  "mode": "model",
  "node": "v26.8.1",
  "openclaw": "2026.11.10",
  "owned_empty": true,
  "owner_lock_released": true,
  "passed": false,
  "phase": "invalid-turn",
  "platform": "Linux-7.0.0-1020-azure-x86_64-with-glibc2.39",
  "processes_stopped": true,
  "provider": {
    "bicep_identifiers": {
      "canonical": 2
    },
    "endpoint_sha256": "308241e7111832947f4614c87b2bb7f8a135c63fbac6cf5fce09ffa744c635de",
    "error_codes": {},
    "error_count": 0,
    "forwarded_responses": 4,
    "function_calls": {
      "dispatch_action": 2,
      "tool_describe": 1
    },
    "max_completion_tokens": 4096,
    "max_requests": 32,
    "observed_bicep_results": 1,
    "reasoning_effort": "none",
    "requested_model_sha256": "9a7e60cd1c7bb9d5493832103af02aca05272564b29e49852a9a0b5d8d96ec2c",
    "requests": 4,
    "response_model_sha256": [
      "b8be814ffed8fd2f3fc7c660d5f2038c33c02a1d0ed3a6a31e542bb97c23813a"
    ],
    "upstream_failures": []
  },
  "qualified": false,
  "recovery": {
    "attempts": 2,
    "containers": {
      "created": null,
      "destroyed": null
    },
    "events": [
      {
        "call": "5476aca1610df098620922099a35f742a2a9f2a8b8199ae264b7cfd54b4fe259",
        "event": "worker_stopped",
        "time_ns": 1797030734387665292,
        "turn": "2bb5661c4592519662178ec7ba46b7c0460fb0f168f916e0fe9bb684d35b40e8"
      },
      {
        "call": "5476aca1610df098620922099a35f742a2a9f2a8b8199ae264b7cfd54b4fe259",
        "event": "failure_observed",
        "message_sha256": "2e402d7db5db188a1c9ae423ec26c971b06b3971c278ac1104927372b65e1452",
        "time_ns": 1797030734498580789,
        "turn": "2bb5661c4592519662178ec7ba46b7c0460fb0f168f916e0fe9bb684d35b40e8"
      },
      {
        "event": "worker_ready",
        "time_ns": 1797030735520666313
      },
      {
        "call": "f66971a563a89284cfee7228f83a1359286fda5d2cbc2da3695bab01821b02bd",
        "event": "retry_selected",
        "time_ns": 1797030736880772346,
        "turn": "2bb5661c4592519662178ec7ba46b7c0460fb0f168f916e0fe9bb684d35b40e8"
      }
    ],
    "failed_attempts": null,
    "policy_check": {
      "content_format": "timestamped-text",
      "prompt_sha256": "2754918c4213f03d550bc6bf4273ff3ad16f639ba48bb343bf7c35c2d1e45700",
      "runtime_sha256": "ac7064d5238bf7eed64b5aa52bf38419f39756b12e91be7b628065fde68c5d28",
      "time_ns": 1797030731593741609,
      "turn": "2bb5661c4592519662178ec7ba46b7c0460fb0f168f916e0fe9bb684d35b40e8"
    },
    "policy_diagnostic": {
      "actual_length": 861,
      "actual_sha256": "8ecbe599ec4d55212863bc1cda2a95c43f3869a8fa4af66808143cb855cb0396",
      "content_format": "timestamped-text",
      "expected_length": 579,
      "expected_runtime_length": 282,
      "first_mismatch": 579,
      "initial_prompt_present": true,
      "mismatch_kind": "newline",
      "policy_present": true,
      "prefix_length": 0,
      "runtime_field_matches": {
        "active_node": true,
        "active_node_identity": true,
        "agent": true,
        "default_model": true,
        "host": true,
        "model": true,
        "node": true,
        "os": true,
        "session": true,
        "shell": true
      },
      "runtime_field_order": [
        "agent",
        "session",
        "host",
        "os",
        "node",
        "active_node",
        "active_node_identity",
        "model",
        "default_model",
        "shell"
      ],
      "runtime_header": true,
      "runtime_known_values": {
        "active_node": "unknown",
        "active_node_identity": "unknown",
        "agent": "main",
        "default_model": "sample/sample",
        "model": "sample/sample",
        "shell": "bash"
      },
      "suffix_length": 282,
      "timestamp_newline": false,
      "timestamp_space": false,
      "unknown_runtime_fields": 0,
      "whitespace_matches": false
    },
    "profile": "pre-admission-initial-retry-policy-v1",
    "same_turn_retry": null
  },
  "report_sha256": "ebe1f644b3b191f731aefe53c015a003c93beda568bd8c54dfd446cdd3645e55",
  "sample_sha256": "b59c906dbb0eebdbc0ba9290665a7b110a751880b4521b333d73c42bd13dadce",
  "setup_error_codes": [],
  "tool_evidence_sha256": "ae0f558db2c621fae7c5e0a9bb6be0417423d402214d621f44c37d3ecb800fd0",
  "turns": [],
  "uv": "uv 0.12.5 (x86_64-unknown-linux-gnu)",
  "worker_python": "Python 3.13.15"
}
```

</details>

### Compiler-result identity diagnostic

A separate diagnostic attempt [48896285431](https://github.com/sokolaidev/maf-extensions/actions/runs/48896285431) on `bdfcc5ae66918b9747b2a6a129e8deaadffed126` added fixed public error codes and reproduced same-turn identical-argument retry selection. It failed with `tool-identity`: `check_turn` refused the projected tool identity before checking the result's error flag, compiler metadata or verdict. This diagnostic is not a fourth member of the three-attempt campaign. It again forwarded four model responses with zero provider errors, observed one Bicep projection, accepted no compiler result, and confirmed process/owner/container cleanup.

The pinned [OpenClaw dispatcher](https://github.com/openclaw/openclaw/blob/v2026.11.10/src/agents/tool-search.ts) constructs successful dispatch envelopes as `{ tool: { id, name, source }, result }` and formats thrown errors through a separate path. The current bounded evidence does not distinguish a missing identity in an error envelope from a changed identity. It therefore does not establish a compiler failure, an MCP-session failure, or a harmless projection-format change. The next step in #3371 is to classify that retry projection using fixed shape and identity-match observations, retain independent execution events on failure, and then decide whether the harness or integration needs correction. Do not remove the identity check, add another retry, or accept assistant prose to make this campaign pass.

<details>
<summary>Result-identity diagnostic 48896285431: retry selected; tool identity refused</summary>

#### OpenClaw native Linux Docker sample

Requested profile: model; actual Gateway, installed worker and Bicep compiler.

Private logs, tokens, sessions and assistant responses are not published.

```json
{
  "BICEP_IMAGE": "ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e",
  "GITHUB_RUN_ATTEMPT": "1",
  "GITHUB_RUN_ID": "48896285431",
  "GITHUB_SHA": "bdfcc5ae66918b9747b2a6a129e8deaadffed126",
  "ImageOS": "ubuntu24",
  "ImageVersion": "20261129.29.1",
  "RUNNER_ARCH": "X64",
  "RUNNER_OS": "Linux",
  "actual_model": true,
  "artifact": {
    "modules": {
      "__init__.py": "6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430",
      "server.py": "c69866ad7b3d35d7dc4fd1373493ccd404a1153101af45f72d7a6dcc1a31a89b",
      "workload_http.py": "6d0047e30349d80ef076f34eef7172bf0f0e8ad07a00e6fae4f7aab8a6d57f07",
      "workload_service.py": "f9cd38791fac1ed5254aac7bbb170a4a395d289712dd8468ac8a70c538b8ca91"
    },
    "versions": {
      "PyJWT": "2.15.1",
      "PyYAML": "6.0.4",
      "agent-framework-core": "1.24.0",
      "annotated-types": "0.8.0",
      "anyio": "4.16.0",
      "attrs": "26.1.0",
      "cffi": "2.1.1",
      "click": "8.5.1",
      "cryptography": "51.0.1",
      "h11": "0.16.0",
      "httpcore2": "2.18.1",
      "httpx2": "2.18.1",
      "idna": "3.22",
      "jsonschema": "4.26.0",
      "jsonschema-specifications": "2025.9.1",
      "maf-sandbox": "0.53.1",
      "maf-sandbox-bicep": "0.25.1",
      "maf-sandbox-docker": "0.30.6",
      "maf-sandbox-mcp": "0.3.1",
      "mcp": "2.2.0",
      "mcp-types": "2.2.0",
      "msgspec": "0.22.0",
      "opentelemetry-api": "1.46.1",
      "pycparser": "3.12",
      "pydantic": "2.14.4",
      "pydantic_core": "2.50.5",
      "python-dotenv": "1.2.4",
      "python-multipart": "0.0.34",
      "referencing": "0.37.0",
      "regex": "2026.12.10",
      "rpds-py": "2026.9.1",
      "sse-starlette": "3.7.1",
      "starlette": "1.7.0",
      "truststore": "0.10.5",
      "typing-inspection": "0.4.5",
      "typing_extensions": "4.16.0",
      "uvicorn": "0.54.0"
    },
    "wheel_sha256": "36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1"
  },
  "cleanup_error_count": 0,
  "collection_error_type": "FileNotFoundError",
  "docker": {
    "ApiVersion": "1.48",
    "Arch": "amd64",
    "BuildTime": "2025-03-25T15:07:16.000000000+00:00",
    "Components": [
      {
        "Details": {
          "ApiVersion": "1.48",
          "Arch": "amd64",
          "BuildTime": "Tue Mar 25 15:07:16 2025",
          "Experimental": "false",
          "GitCommit": "6430e49",
          "GoVersion": "go1.23.7",
          "KernelVersion": "7.0.0-1020-azure",
          "MinAPIVersion": "1.24",
          "Os": "linux"
        },
        "Name": "Engine",
        "Version": "28.0.4"
      },
      {
        "Details": {
          "GitCommit": "b7a25261e029d68978bbf290df0a62fc819b3c51"
        },
        "Name": "containerd",
        "Version": "v2.4.2"
      },
      {
        "Details": {
          "GitCommit": "v1.5.3-0-g46365c62"
        },
        "Name": "runc",
        "Version": "1.5.3"
      },
      {
        "Details": {
          "GitCommit": "de40ad0"
        },
        "Name": "docker-init",
        "Version": "0.19.0"
      }
    ],
    "GitCommit": "6430e49",
    "GoVersion": "go1.23.7",
    "KernelVersion": "7.0.0-1020-azure",
    "MinAPIVersion": "1.24",
    "Os": "linux",
    "Platform": {
      "Name": "Docker Engine - Community"
    },
    "Version": "28.0.4"
  },
  "error_code": "tool-identity",
  "error_type": "RuntimeError",
  "harness_sha256": {
    "_evidence.py": "c62290ec1f79a61c7e404d566dc8d38fcfc7b756e5346118049978007a28eb1f",
    "_provider.py": "f58b5571980e8674a91e409b4833bac0aa3c122df14db6c9b8ab6bdcc63199e2",
    "_windows_job.py": "92253337af3796e41b45e53a4b7221de973e6e6365b7bdef505f746487a30c3e",
    "_worker_restart.py": "09f65665c02332bfaf558f9e884ba54c48cedbaa32f660c6e5d5bed719b6b0e6",
    "agent.py": "34e99d95f983c3a684bfa8b41fb4d0fecbefadf4520071aa224f1fb146ca873c"
  },
  "image": "sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3",
  "independent_owned_container_count": 0,
  "mode": "model",
  "node": "v26.8.1",
  "openclaw": "2026.11.10",
  "owned_empty": true,
  "owner_lock_released": true,
  "passed": false,
  "phase": "invalid-turn",
  "platform": "Linux-7.0.0-1020-azure-x86_64-with-glibc2.39",
  "processes_stopped": true,
  "provider": {
    "bicep_identifiers": {
      "canonical": 2
    },
    "endpoint_sha256": "308241e7111832947f4614c87b2bb7f8a135c63fbac6cf5fce09ffa744c635de",
    "error_codes": {},
    "error_count": 0,
    "forwarded_responses": 4,
    "function_calls": {
      "dispatch_action": 2,
      "tool_describe": 1
    },
    "max_completion_tokens": 4096,
    "max_requests": 32,
    "observed_bicep_results": 1,
    "reasoning_effort": "none",
    "requested_model_sha256": "9a7e60cd1c7bb9d5493832103af02aca05272564b29e49852a9a0b5d8d96ec2c",
    "requests": 4,
    "response_model_sha256": [
      "b8be814ffed8fd2f3fc7c660d5f2038c33c02a1d0ed3a6a31e542bb97c23813a"
    ],
    "upstream_failures": []
  },
  "qualified": false,
  "recovery": {
    "attempts": 2,
    "containers": {
      "created": null,
      "destroyed": null
    },
    "events": [
      {
        "call": "a08434503a45e3cc943c3346a38ae5307dd9096d003c5fe2d0ede6881dcf8b5b",
        "event": "worker_stopped",
        "time_ns": 1797031010807742676,
        "turn": "3469afed1ac1e2de78d05cb5496de4aee1c57a6864fc57de5b2031ae88f32421"
      },
      {
        "call": "a08434503a45e3cc943c3346a38ae5307dd9096d003c5fe2d0ede6881dcf8b5b",
        "event": "failure_observed",
        "message_sha256": "02a8642af6845b5034c53213ccbb50e9219eb6c811a8fc106b2f431cf9693950",
        "time_ns": 1797031010900196352,
        "turn": "3469afed1ac1e2de78d05cb5496de4aee1c57a6864fc57de5b2031ae88f32421"
      },
      {
        "event": "worker_ready",
        "time_ns": 1797031011666094489
      },
      {
        "call": "aefd4501107cbcf543cff0999b87fe8e1f8e781e1fa0c6fcc7f6b39009a5f101",
        "event": "retry_selected",
        "time_ns": 1797031013407203924,
        "turn": "3469afed1ac1e2de78d05cb5496de4aee1c57a6864fc57de5b2031ae88f32421"
      }
    ],
    "failed_attempts": null,
    "policy_check": {
      "content_format": "timestamped-text",
      "prompt_sha256": "2754918c4213f03d550bc6bf4273ff3ad16f639ba48bb343bf7c35c2d1e45700",
      "runtime_sha256": "e9529699c21df956ef90baa09b0cd281487d9c708ce0f0e1242f5c214d0c0698",
      "time_ns": 1797031007061437811,
      "turn": "3469afed1ac1e2de78d05cb5496de4aee1c57a6864fc57de5b2031ae88f32421"
    },
    "policy_diagnostic": {
      "actual_length": 861,
      "actual_sha256": "64b18c5ef19e2add1bb2d817cfc292a4df6dd227f97061151e080bef11b73f4a",
      "content_format": "timestamped-text",
      "expected_length": 579,
      "expected_runtime_length": 282,
      "first_mismatch": 579,
      "initial_prompt_present": true,
      "mismatch_kind": "newline",
      "policy_present": true,
      "prefix_length": 0,
      "runtime_field_matches": {
        "active_node": true,
        "active_node_identity": true,
        "agent": true,
        "default_model": true,
        "host": true,
        "model": true,
        "node": true,
        "os": true,
        "session": true,
        "shell": true
      },
      "runtime_field_order": [
        "agent",
        "session",
        "host",
        "os",
        "node",
        "active_node",
        "active_node_identity",
        "model",
        "default_model",
        "shell"
      ],
      "runtime_header": true,
      "runtime_known_values": {
        "active_node": "unknown",
        "active_node_identity": "unknown",
        "agent": "main",
        "default_model": "sample/sample",
        "model": "sample/sample",
        "shell": "bash"
      },
      "suffix_length": 282,
      "timestamp_newline": false,
      "timestamp_space": false,
      "unknown_runtime_fields": 0,
      "whitespace_matches": false
    },
    "profile": "pre-admission-initial-retry-policy-v1",
    "same_turn_retry": null
  },
  "report_sha256": "49d4bdebfc86cd2bbed69311bc2671044c75034484b3bbab1fd6d43b4e5e29c9",
  "sample_sha256": "34e99d95f983c3a684bfa8b41fb4d0fecbefadf4520071aa224f1fb146ca873c",
  "setup_error_codes": [],
  "tool_evidence_sha256": "ff2321899ccee8fe502d6eee2ad8fed5573e81b1b21db6195c9fac2798c13a4c",
  "turns": [],
  "uv": "uv 0.12.5 (x86_64-unknown-linux-gnu)",
  "worker_python": "Python 3.13.15"
}
```

</details>

### Validation and retained boundaries

Hosted validation passed 258 focused recovery/sample/collector/workflow tests (two skipped) on the final model-campaign candidate, plus lint, formatting, root type checking with zero errors and 798 existing warnings, all 23 declared-core sample checks, and 486 tracker references. The result-classification candidate repeated the same 258 focused tests and style checks successfully. [Repository validation 48893879123](https://github.com/sokolaidev/maf-extensions/actions/runs/48893879123) passed 32,944 tests, 779 skips and 106 subtests, plus package/root type checks, lint, formatting, Bandit (zero new findings), documentation paths, implicit concatenation and tracker checks. The final model-campaign candidate's independent [repository run 48894736036](https://github.com/sokolaidev/maf-extensions/actions/runs/48894736036) also passed the same 32,944 tests, 779 skips and 106 subtests, and the same static, security, documentation and tracker checks. [PR #3377](https://github.com/sokolaidev/maf-extensions/pull/3377) delivers the experiment and retained outcomes; #3371 remains open for the result-projection boundary.

These are GitHub-hosted checks; the local Windows checkout had no usable workspace Python/uv environment. The full wheel-build, clean-install and merge-candidate CI gates are separate from these source checks. The temporary Docs validation/controller jobs are removed from the proposed change; only the additional opt-in mode in the existing Docker live workflow remains. No standalone workflow or JSON evidence file is added. No worker package, published artifact, baseline prompt, compiler acceptance rule or retry budget is changed.


## Retry-result boundary diagnostic, 2026-12-12 (UTC)

**Outcome: two distinct blockers, with no new recovery qualification.** The current prompt guard rejects the Gateway's two user messages before forwarding to the model. A separate historical-guard control reproduced the original same-turn retry failure: an error envelope carried a connection-error indicator and no compiler result, while independent owner-scoped Docker events recorded zero compiler containers. The original three-attempt campaign remains 3/3 retry selection and 0/3 recovery qualification; the control is not another campaign member.

### Problem and diagnostic scope

The earlier `tool-identity` failure could not distinguish a changed tool identity from an error wrapper without identity metadata. Docker events were exported only after successful result checking, so the failed attempt also lacked independent execution evidence. The sample now reports fixed result-shape and identity-match values, a bounded initial user-message count, and fixed error-text indicators. It publishes neither arbitrary identity values nor error messages. Event export runs after teardown on failed recovery attempts, and collection examines those events before requiring the tool-evidence file. Missing or invalid event evidence remains unknown. These observations do not replace the identity, compiler-result, exact-source retry, repair, execution-count or cleanup checks.

The first candidate `4f1ed86fb233d1254ea82dab5118c2771db8644a` used the merged strict guard unchanged. Its live attempt stopped before policy observation, with zero forwarded model responses and eight unclassified relay refusals. Candidate `800d16fad555fbdda119622e8ed9c44bddfe73c7` added a fixed `initial-policy-user-count` refusal code and the initial raw user-message count. Its strict-guard diagnostic confirmed two user messages and eight refusals on that exact check. Both attempts retained an empty Docker event file and complete cleanup. Neither injected a worker fault or observed worker readiness; the collector therefore left the qualified execution count unavailable rather than treating an incomplete recovery record as proof.

### Historical control and findings

To inspect the original retry boundary without relaxing the current guard, one separate control used candidate `800d16fad555fbdda119622e8ed9c44bddfe73c7` with only `_worker_restart.py` restored from the original campaign candidate `ad1beb9ca65b704989c564d6fcd4bbd3fd55a0a2`. The control's guard hash, `09f65665c02332bfaf558f9e884ba54c48cedbaa32f660c6e5d5bed719b6b0e6`, exactly matches the retained campaign. Its worker dependency versions, wheel identity, compiler image, OpenClaw version and returned model hash also match the earlier campaign. The current guard remains unchanged in the proposed source. The control explicitly records `qualified: false` and `diagnostic_control: original-campaign-guard-not-qualification`; its older whitespace normalization and message filtering cannot qualify the current exact prompt boundary.

The control observed worker stop, the original tool error, worker readiness, then an identical-argument retry in the same turn. Four model responses were forwarded with zero provider errors. The one observed retry projection had an object envelope, a string `tool`, a string `error`, and no `result`; its structured tool ID, name and source were all missing. The fixed connection indicator matched at least one of `econnrefused`, `connection refused`, `not connected` or `fetch failed`. No retained indicator matched the configured session-expiry, HTTP-404 or catalog-error fragments. These are bounded text observations, not proof of a particular reconnect mechanism.

The independent event file was empty and its collection completed successfully after recorded worker readiness, yielding zero owner-scoped compiler containers. Final inventory was empty, all owned process groups stopped, the owner lock was released and cleanup recorded no errors. The retry therefore failed before any observed compiler container, rather than producing a completed compiler result with a different identity. The pinned [dispatcher](https://github.com/openclaw/openclaw/blob/v2026.11.10/src/agents/tool-search.ts) returns the structured `{ tool, result }` wrapper only on its result path and handles thrown errors separately. The pinned [MCP runtime](https://github.com/openclaw/openclaw/blob/v2026.11.10/src/agents/agent-bundle-mcp-runtime.ts) also checks its own connected session and catalog before admitting a call. Worker HTTP readiness alone does not establish that Gateway-side connection state.

The next work in [#3371](https://github.com/sokolaidev/maf-extensions/issues/3371) has two boundaries: establish and independently validate the Gateway's additional user-message envelope, and distinguish the Gateway's disconnected-session refusal from a transport fetch failure on the retry. Preserve the current refusal of unvalidated extra instructions, the one-retry budget and the compiler acceptance predicates. No extra retry, delayed retry, transport replay or worker configuration change was tested here. #3024 remains open for its original baseline; #2104 remains blocked upstream.

### Retained attempts

| Attempt | Checked source and controller | Outcome |
| --- | --- | --- |
| [Initial diagnostic](https://github.com/sokolaidev/maf-extensions/actions/runs/48993673153/job/150702447129) | Source `4f1ed86f`; controller `4489906a` | Guard refused before model forwarding; eight `other` relay errors; cleanup and failure-path event export completed |
| [Strict-guard diagnostic](https://github.com/sokolaidev/maf-extensions/actions/runs/48997041027/job/150706057666) | Source `800d16fa`; controller `769cd549` | Initial user count 2; eight `initial-policy-user-count` refusals; zero model responses |
| [Historical-control setup failure](https://github.com/sokolaidev/maf-extensions/actions/runs/48997041027/job/150706057818) | Source `800d16fa`; controller `769cd549` | The old commit was absent from the runner's fetched objects; setup stopped before model configuration or calls |
| [Historical retry control](https://github.com/sokolaidev/maf-extensions/actions/runs/48997639743/job/150706649737) | Source `800d16fa` plus exact `ad1beb9c` guard; controller `702bec71` | Same-turn retry selected; connection-error wrapper; zero observed compiler containers; complete cleanup; non-qualifying control |

The public evidence's `GITHUB_SHA` identifies the temporary controller, while the table names the checked-out source and the evidence's module hashes identify the executed harness. The setup failure was corrected by fetching the exact old commit before restoring its file. Temporary controller changes were removed from the branch before the live jobs; no controller workflow change or JSON evidence file remains in the proposed diff.

### Verification

[PR #3391](https://github.com/sokolaidev/maf-extensions/pull/3391) delivers these diagnostics and retained outcomes; #3371 remains open for both unresolved boundaries.

[Hosted source validation](https://github.com/sokolaidev/maf-extensions/actions/runs/48993673153/job/150693760832) passed 336 focused tests (two skipped) and the full `poe gate`: 33,185 tests passed, 779 skipped and 106 subtests passed, followed by lint, formatting, Bandit, all package type checks, root type checking, documentation paths and implicit concatenation. Root type checking reported zero errors and 798 warnings. Declared-core sample checks, Markdown code blocks and 487 tracker references also passed. After adding the refusal code and initial count, [follow-up validation](https://github.com/sokolaidev/maf-extensions/actions/runs/48997041027/job/150704606247) passed 337 focused tests (two skipped), lint/format, root type checking, sample/documentation and tracker checks. The full source gate was not repeated for that small addition; normal PR CI covers the final submitted tree. These are GitHub-hosted checks; local Python/uv was unavailable. The live diagnostic jobs failed acceptance as recorded above.


<details>
<summary>Initial diagnostic: guard refusal before model forwarding</summary>

#### OpenClaw native Linux Docker sample

Requested profile: model; actual Gateway, installed worker and Bicep compiler.

Private logs, tokens, sessions and assistant responses are not published.

```json
{
  "BICEP_IMAGE": "ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e",
  "GITHUB_RUN_ATTEMPT": "1",
  "GITHUB_RUN_ID": "48993673153",
  "GITHUB_SHA": "4489906a9fb33d6137c5a5503f506b30d25d003c",
  "ImageOS": "ubuntu24",
  "ImageVersion": "20261129.29.1",
  "RUNNER_ARCH": "X64",
  "RUNNER_OS": "Linux",
  "actual_model": true,
  "artifact": {
    "modules": {
      "__init__.py": "6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430",
      "server.py": "c69866ad7b3d35d7dc4fd1373493ccd404a1153101af45f72d7a6dcc1a31a89b",
      "workload_http.py": "6d0047e30349d80ef076f34eef7172bf0f0e8ad07a00e6fae4f7aab8a6d57f07",
      "workload_service.py": "f9cd38791fac1ed5254aac7bbb170a4a395d289712dd8468ac8a70c538b8ca91"
    },
    "versions": {
      "PyJWT": "2.15.1",
      "PyYAML": "6.0.4",
      "agent-framework-core": "1.24.0",
      "annotated-types": "0.8.0",
      "anyio": "4.16.0",
      "attrs": "26.1.0",
      "cffi": "2.1.1",
      "click": "8.5.1",
      "cryptography": "51.0.1",
      "h11": "0.16.0",
      "httpcore2": "2.18.1",
      "httpx2": "2.18.1",
      "idna": "3.22",
      "jsonschema": "4.26.0",
      "jsonschema-specifications": "2025.9.1",
      "maf-sandbox": "0.53.1",
      "maf-sandbox-bicep": "0.25.1",
      "maf-sandbox-docker": "0.30.6",
      "maf-sandbox-mcp": "0.3.1",
      "mcp": "2.2.0",
      "mcp-types": "2.2.0",
      "msgspec": "0.22.0",
      "opentelemetry-api": "1.46.1",
      "pycparser": "3.12",
      "pydantic": "2.14.4",
      "pydantic_core": "2.50.5",
      "python-dotenv": "1.2.4",
      "python-multipart": "0.0.34",
      "referencing": "0.37.0",
      "regex": "2026.12.10",
      "rpds-py": "2026.9.1",
      "sse-starlette": "3.7.1",
      "starlette": "1.7.0",
      "truststore": "0.10.5",
      "typing-inspection": "0.4.5",
      "typing_extensions": "4.16.0",
      "uvicorn": "0.54.0"
    },
    "wheel_sha256": "36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1"
  },
  "cleanup_error_count": 0,
  "collection_error_type": "IndexError",
  "docker": {
    "ApiVersion": "1.48",
    "Arch": "amd64",
    "BuildTime": "2025-03-25T15:07:16.000000000+00:00",
    "Components": [
      {
        "Details": {
          "ApiVersion": "1.48",
          "Arch": "amd64",
          "BuildTime": "Tue Mar 25 15:07:16 2025",
          "Experimental": "false",
          "GitCommit": "6430e49",
          "GoVersion": "go1.23.7",
          "KernelVersion": "7.0.0-1020-azure",
          "MinAPIVersion": "1.24",
          "Os": "linux"
        },
        "Name": "Engine",
        "Version": "28.0.4"
      },
      {
        "Details": {
          "GitCommit": "b7a25261e029d68978bbf290df0a62fc819b3c51"
        },
        "Name": "containerd",
        "Version": "v2.4.2"
      },
      {
        "Details": {
          "GitCommit": "v1.5.3-0-g46365c62"
        },
        "Name": "runc",
        "Version": "1.5.3"
      },
      {
        "Details": {
          "GitCommit": "de40ad0"
        },
        "Name": "docker-init",
        "Version": "0.19.0"
      }
    ],
    "GitCommit": "6430e49",
    "GoVersion": "go1.23.7",
    "KernelVersion": "7.0.0-1020-azure",
    "MinAPIVersion": "1.24",
    "Os": "linux",
    "Platform": {
      "Name": "Docker Engine - Community"
    },
    "Version": "28.0.4"
  },
  "docker_events_sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
  "error_code": "gateway-failed",
  "error_type": "RuntimeError",
  "harness_sha256": {
    "_evidence.py": "4b80c1553d2db7390bac13a2341f1bf193fa7dac7517035d3843e55cb9429a26",
    "_provider.py": "604f0a2f0c8da00eda722e957028d16078776c3dac5da1a5b79d67d89184d21e",
    "_windows_job.py": "92253337af3796e41b45e53a4b7221de973e6e6365b7bdef505f746487a30c3e",
    "_worker_restart.py": "75b3b75668b7c5bc97e993f4de6722a7ddd38c8d5b6b8d6608e65ab3967d2193",
    "agent.py": "6bb10801c324565ee3c3bcb527fb5941481c75d82e2c4e8020612d5eeaa1cb65"
  },
  "image": "sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3",
  "independent_owned_container_count": 0,
  "mode": "model",
  "node": "v26.8.1",
  "openclaw": "2026.11.10",
  "owned_empty": true,
  "owner_lock_released": true,
  "passed": false,
  "phase": "invalid-turn",
  "platform": "Linux-7.0.0-1020-azure-x86_64-with-glibc2.39",
  "processes_stopped": true,
  "provider": {
    "bicep_identifiers": {},
    "endpoint_sha256": "308241e7111832947f4614c87b2bb7f8a135c63fbac6cf5fce09ffa744c635de",
    "error_codes": {
      "other": 8
    },
    "error_count": 8,
    "forwarded_responses": 0,
    "function_calls": {},
    "max_completion_tokens": 4096,
    "max_requests": 32,
    "observed_bicep_results": 0,
    "reasoning_effort": "none",
    "requested_model_sha256": "9a7e60cd1c7bb9d5493832103af02aca05272564b29e49852a9a0b5d8d96ec2c",
    "requests": 8,
    "response_model_sha256": [],
    "tool_result_diagnostics": [],
    "upstream_failures": []
  },
  "qualified": false,
  "recovery": {
    "attempts": 0,
    "containers": {
      "created": null,
      "destroyed": null
    },
    "events": [],
    "failed_attempts": null,
    "policy_check": {
      "content_format": null,
      "prompt_sha256": null,
      "runtime_sha256": null,
      "time_ns": null,
      "turn": null
    },
    "policy_diagnostic": {
      "actual_length": null,
      "actual_sha256": null,
      "content_format": null,
      "expected_length": null,
      "expected_runtime_length": null,
      "first_mismatch": null,
      "initial_prompt_present": null,
      "mismatch_kind": null,
      "policy_present": null,
      "prefix_length": null,
      "runtime_field_matches": null,
      "runtime_field_order": null,
      "runtime_header": null,
      "runtime_known_values": null,
      "suffix_length": null,
      "timestamp_newline": null,
      "timestamp_space": null,
      "unknown_runtime_fields": null,
      "whitespace_matches": null
    },
    "profile": "pre-admission-initial-retry-policy-v1",
    "same_turn_retry": null
  },
  "report_sha256": "b4148355ce5b8c6b2d543f595f9bc17fe688b3f0527f4716a06e824e303bc5e3",
  "sample_sha256": "6bb10801c324565ee3c3bcb527fb5941481c75d82e2c4e8020612d5eeaa1cb65",
  "setup_error_codes": [],
  "turns": [],
  "uv": "uv 0.12.5 (x86_64-unknown-linux-gnu)",
  "worker_python": "Python 3.13.15"
}
```

</details>

<details>
<summary>Strict guard: two initial user messages refused</summary>

#### OpenClaw native Linux Docker sample

Requested profile: model; actual Gateway, installed worker and Bicep compiler.

Private logs, tokens, sessions and assistant responses are not published.

```json
{
  "BICEP_IMAGE": "ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e",
  "GITHUB_RUN_ATTEMPT": "1",
  "GITHUB_RUN_ID": "48997041027",
  "GITHUB_SHA": "769cd549957bb62a99181b08396cf8e67028e057",
  "ImageOS": "ubuntu24",
  "ImageVersion": "20261129.29.1",
  "RUNNER_ARCH": "X64",
  "RUNNER_OS": "Linux",
  "actual_model": true,
  "artifact": {
    "modules": {
      "__init__.py": "6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430",
      "server.py": "c69866ad7b3d35d7dc4fd1373493ccd404a1153101af45f72d7a6dcc1a31a89b",
      "workload_http.py": "6d0047e30349d80ef076f34eef7172bf0f0e8ad07a00e6fae4f7aab8a6d57f07",
      "workload_service.py": "f9cd38791fac1ed5254aac7bbb170a4a395d289712dd8468ac8a70c538b8ca91"
    },
    "versions": {
      "PyJWT": "2.15.1",
      "PyYAML": "6.0.4",
      "agent-framework-core": "1.24.0",
      "annotated-types": "0.8.0",
      "anyio": "4.16.0",
      "attrs": "26.1.0",
      "cffi": "2.1.1",
      "click": "8.5.1",
      "cryptography": "51.0.1",
      "h11": "0.16.0",
      "httpcore2": "2.18.1",
      "httpx2": "2.18.1",
      "idna": "3.22",
      "jsonschema": "4.26.0",
      "jsonschema-specifications": "2025.9.1",
      "maf-sandbox": "0.53.1",
      "maf-sandbox-bicep": "0.25.1",
      "maf-sandbox-docker": "0.30.6",
      "maf-sandbox-mcp": "0.3.1",
      "mcp": "2.2.0",
      "mcp-types": "2.2.0",
      "msgspec": "0.22.0",
      "opentelemetry-api": "1.46.1",
      "pycparser": "3.12",
      "pydantic": "2.14.4",
      "pydantic_core": "2.50.5",
      "python-dotenv": "1.2.4",
      "python-multipart": "0.0.34",
      "referencing": "0.37.0",
      "regex": "2026.12.10",
      "rpds-py": "2026.9.1",
      "sse-starlette": "3.7.1",
      "starlette": "1.7.0",
      "truststore": "0.10.5",
      "typing-inspection": "0.4.5",
      "typing_extensions": "4.16.0",
      "uvicorn": "0.54.0"
    },
    "wheel_sha256": "36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1"
  },
  "cleanup_error_count": 0,
  "collection_error_type": "IndexError",
  "docker": {
    "ApiVersion": "1.48",
    "Arch": "amd64",
    "BuildTime": "2025-03-25T15:07:16.000000000+00:00",
    "Components": [
      {
        "Details": {
          "ApiVersion": "1.48",
          "Arch": "amd64",
          "BuildTime": "Tue Mar 25 15:07:16 2025",
          "Experimental": "false",
          "GitCommit": "6430e49",
          "GoVersion": "go1.23.7",
          "KernelVersion": "7.0.0-1020-azure",
          "MinAPIVersion": "1.24",
          "Os": "linux"
        },
        "Name": "Engine",
        "Version": "28.0.4"
      },
      {
        "Details": {
          "GitCommit": "b7a25261e029d68978bbf290df0a62fc819b3c51"
        },
        "Name": "containerd",
        "Version": "v2.4.2"
      },
      {
        "Details": {
          "GitCommit": "v1.5.3-0-g46365c62"
        },
        "Name": "runc",
        "Version": "1.5.3"
      },
      {
        "Details": {
          "GitCommit": "de40ad0"
        },
        "Name": "docker-init",
        "Version": "0.19.0"
      }
    ],
    "GitCommit": "6430e49",
    "GoVersion": "go1.23.7",
    "KernelVersion": "7.0.0-1020-azure",
    "MinAPIVersion": "1.24",
    "Os": "linux",
    "Platform": {
      "Name": "Docker Engine - Community"
    },
    "Version": "28.0.4"
  },
  "docker_events_sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
  "error_code": "gateway-failed",
  "error_type": "RuntimeError",
  "harness_sha256": {
    "_evidence.py": "4b80c1553d2db7390bac13a2341f1bf193fa7dac7517035d3843e55cb9429a26",
    "_provider.py": "461db3f8d92719d943128cbaa202163d0930122971a6cf07c9db33474b9e247d",
    "_windows_job.py": "92253337af3796e41b45e53a4b7221de973e6e6365b7bdef505f746487a30c3e",
    "_worker_restart.py": "75b3b75668b7c5bc97e993f4de6722a7ddd38c8d5b6b8d6608e65ab3967d2193",
    "agent.py": "6bb10801c324565ee3c3bcb527fb5941481c75d82e2c4e8020612d5eeaa1cb65"
  },
  "image": "sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3",
  "independent_owned_container_count": 0,
  "mode": "model",
  "node": "v26.8.1",
  "openclaw": "2026.11.10",
  "owned_empty": true,
  "owner_lock_released": true,
  "passed": false,
  "phase": "invalid-turn",
  "platform": "Linux-7.0.0-1020-azure-x86_64-with-glibc2.39",
  "processes_stopped": true,
  "provider": {
    "bicep_identifiers": {},
    "endpoint_sha256": "308241e7111832947f4614c87b2bb7f8a135c63fbac6cf5fce09ffa744c635de",
    "error_codes": {
      "initial-policy-user-count": 8
    },
    "error_count": 8,
    "forwarded_responses": 0,
    "function_calls": {},
    "initial_user_message_count": 2,
    "max_completion_tokens": 4096,
    "max_requests": 32,
    "observed_bicep_results": 0,
    "reasoning_effort": "none",
    "requested_model_sha256": "9a7e60cd1c7bb9d5493832103af02aca05272564b29e49852a9a0b5d8d96ec2c",
    "requests": 8,
    "response_model_sha256": [],
    "tool_result_diagnostics": [],
    "upstream_failures": []
  },
  "qualified": false,
  "recovery": {
    "attempts": 0,
    "containers": {
      "created": null,
      "destroyed": null
    },
    "events": [],
    "failed_attempts": null,
    "policy_check": {
      "content_format": null,
      "prompt_sha256": null,
      "runtime_sha256": null,
      "time_ns": null,
      "turn": null
    },
    "policy_diagnostic": {
      "actual_length": null,
      "actual_sha256": null,
      "content_format": null,
      "expected_length": null,
      "expected_runtime_length": null,
      "first_mismatch": null,
      "initial_prompt_present": null,
      "mismatch_kind": null,
      "policy_present": null,
      "prefix_length": null,
      "runtime_field_matches": null,
      "runtime_field_order": null,
      "runtime_header": null,
      "runtime_known_values": null,
      "suffix_length": null,
      "timestamp_newline": null,
      "timestamp_space": null,
      "unknown_runtime_fields": null,
      "whitespace_matches": null
    },
    "profile": "pre-admission-initial-retry-policy-v1",
    "same_turn_retry": null
  },
  "report_sha256": "dd2b2c26df285fbacfff35cf223293304530ae22afc672cc744554d7adb090c8",
  "sample_sha256": "6bb10801c324565ee3c3bcb527fb5941481c75d82e2c4e8020612d5eeaa1cb65",
  "setup_error_codes": [],
  "turns": [],
  "uv": "uv 0.12.5 (x86_64-unknown-linux-gnu)",
  "worker_python": "Python 3.13.15"
}
```

</details>

<details>
<summary>Historical control: setup failure before model access</summary>

#### OpenClaw native Linux Docker sample

Requested profile: model; actual Gateway, installed worker and Bicep compiler.

Private logs, tokens, sessions and assistant responses are not published.

```json
{
  "BICEP_IMAGE": "ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e",
  "GITHUB_RUN_ATTEMPT": "1",
  "GITHUB_RUN_ID": "48997041027",
  "GITHUB_SHA": "769cd549957bb62a99181b08396cf8e67028e057",
  "ImageOS": "ubuntu24",
  "ImageVersion": "20261129.29.1",
  "RUNNER_ARCH": "X64",
  "RUNNER_OS": "Linux",
  "collection_error_type": "FileNotFoundError",
  "diagnostic_control": "original-campaign-guard-not-qualification",
  "guard_source": "ad1beb9ca65b704989c564d6fcd4bbd3fd55a0a2",
  "node": "v22.23.5",
  "platform": "Linux-7.0.0-1020-azure-x86_64-with-glibc2.39",
  "qualified": false
}
```

</details>

<details>
<summary>Historical control: connection-error envelope and zero compiler containers</summary>

#### OpenClaw native Linux Docker sample

Requested profile: model; actual Gateway, installed worker and Bicep compiler.

Private logs, tokens, sessions and assistant responses are not published.

```json
{
  "BICEP_IMAGE": "ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e",
  "GITHUB_RUN_ATTEMPT": "1",
  "GITHUB_RUN_ID": "48997639743",
  "GITHUB_SHA": "702bec71000b321b4828b2b8ccee07e72fc89d84",
  "ImageOS": "ubuntu24",
  "ImageVersion": "20261129.29.1",
  "RUNNER_ARCH": "X64",
  "RUNNER_OS": "Linux",
  "actual_model": true,
  "artifact": {
    "modules": {
      "__init__.py": "6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430",
      "server.py": "c69866ad7b3d35d7dc4fd1373493ccd404a1153101af45f72d7a6dcc1a31a89b",
      "workload_http.py": "6d0047e30349d80ef076f34eef7172bf0f0e8ad07a00e6fae4f7aab8a6d57f07",
      "workload_service.py": "f9cd38791fac1ed5254aac7bbb170a4a395d289712dd8468ac8a70c538b8ca91"
    },
    "versions": {
      "PyJWT": "2.15.1",
      "PyYAML": "6.0.4",
      "agent-framework-core": "1.24.0",
      "annotated-types": "0.8.0",
      "anyio": "4.16.0",
      "attrs": "26.1.0",
      "cffi": "2.1.1",
      "click": "8.5.1",
      "cryptography": "51.0.1",
      "h11": "0.16.0",
      "httpcore2": "2.18.1",
      "httpx2": "2.18.1",
      "idna": "3.22",
      "jsonschema": "4.26.0",
      "jsonschema-specifications": "2025.9.1",
      "maf-sandbox": "0.53.1",
      "maf-sandbox-bicep": "0.25.1",
      "maf-sandbox-docker": "0.30.6",
      "maf-sandbox-mcp": "0.3.1",
      "mcp": "2.2.0",
      "mcp-types": "2.2.0",
      "msgspec": "0.22.0",
      "opentelemetry-api": "1.46.1",
      "pycparser": "3.12",
      "pydantic": "2.14.4",
      "pydantic_core": "2.50.5",
      "python-dotenv": "1.2.4",
      "python-multipart": "0.0.34",
      "referencing": "0.37.0",
      "regex": "2026.12.10",
      "rpds-py": "2026.9.1",
      "sse-starlette": "3.7.1",
      "starlette": "1.7.0",
      "truststore": "0.10.5",
      "typing-inspection": "0.4.5",
      "typing_extensions": "4.16.0",
      "uvicorn": "0.54.0"
    },
    "wheel_sha256": "36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1"
  },
  "cleanup_error_count": 0,
  "diagnostic_control": "original-campaign-guard-not-qualification",
  "docker": {
    "ApiVersion": "1.48",
    "Arch": "amd64",
    "BuildTime": "2025-03-25T15:07:16.000000000+00:00",
    "Components": [
      {
        "Details": {
          "ApiVersion": "1.48",
          "Arch": "amd64",
          "BuildTime": "Tue Mar 25 15:07:16 2025",
          "Experimental": "false",
          "GitCommit": "6430e49",
          "GoVersion": "go1.23.7",
          "KernelVersion": "7.0.0-1020-azure",
          "MinAPIVersion": "1.24",
          "Os": "linux"
        },
        "Name": "Engine",
        "Version": "28.0.4"
      },
      {
        "Details": {
          "GitCommit": "b7a25261e029d68978bbf290df0a62fc819b3c51"
        },
        "Name": "containerd",
        "Version": "v2.4.2"
      },
      {
        "Details": {
          "GitCommit": "v1.5.3-0-g46365c62"
        },
        "Name": "runc",
        "Version": "1.5.3"
      },
      {
        "Details": {
          "GitCommit": "de40ad0"
        },
        "Name": "docker-init",
        "Version": "0.19.0"
      }
    ],
    "GitCommit": "6430e49",
    "GoVersion": "go1.23.7",
    "KernelVersion": "7.0.0-1020-azure",
    "MinAPIVersion": "1.24",
    "Os": "linux",
    "Platform": {
      "Name": "Docker Engine - Community"
    },
    "Version": "28.0.4"
  },
  "docker_events_sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
  "error_code": "tool-identity",
  "error_type": "RuntimeError",
  "guard_source": "ad1beb9ca65b704989c564d6fcd4bbd3fd55a0a2",
  "harness_sha256": {
    "_evidence.py": "4b80c1553d2db7390bac13a2341f1bf193fa7dac7517035d3843e55cb9429a26",
    "_provider.py": "461db3f8d92719d943128cbaa202163d0930122971a6cf07c9db33474b9e247d",
    "_windows_job.py": "92253337af3796e41b45e53a4b7221de973e6e6365b7bdef505f746487a30c3e",
    "_worker_restart.py": "09f65665c02332bfaf558f9e884ba54c48cedbaa32f660c6e5d5bed719b6b0e6",
    "agent.py": "6bb10801c324565ee3c3bcb527fb5941481c75d82e2c4e8020612d5eeaa1cb65"
  },
  "image": "sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3",
  "independent_compiler_executions": 0,
  "independent_owned_container_count": 0,
  "mode": "model",
  "node": "v26.8.1",
  "openclaw": "2026.11.10",
  "owned_empty": true,
  "owner_lock_released": true,
  "passed": false,
  "phase": "invalid-turn",
  "platform": "Linux-7.0.0-1020-azure-x86_64-with-glibc2.39",
  "processes_stopped": true,
  "provider": {
    "bicep_identifiers": {
      "canonical": 2
    },
    "endpoint_sha256": "308241e7111832947f4614c87b2bb7f8a135c63fbac6cf5fce09ffa744c635de",
    "error_codes": {},
    "error_count": 0,
    "forwarded_responses": 4,
    "function_calls": {
      "dispatch_action": 2,
      "tool_describe": 1
    },
    "initial_user_message_count": 2,
    "max_completion_tokens": 4096,
    "max_requests": 32,
    "observed_bicep_results": 1,
    "reasoning_effort": "none",
    "requested_model_sha256": "9a7e60cd1c7bb9d5493832103af02aca05272564b29e49852a9a0b5d8d96ec2c",
    "requests": 4,
    "response_model_sha256": [
      "b8be814ffed8fd2f3fc7c660d5f2038c33c02a1d0ed3a6a31e542bb97c23813a"
    ],
    "tool_result_diagnostics": [
      {
        "envelope": "object",
        "error": "string",
        "error_catalog": "absent",
        "error_connection": "present",
        "error_http_404": "absent",
        "error_session": "absent",
        "identity": "mismatch",
        "result": "missing",
        "result_error": "missing",
        "tool": "string",
        "tool_id": "missing",
        "tool_name": "missing",
        "tool_source": "missing"
      }
    ],
    "upstream_failures": []
  },
  "qualified": false,
  "recovery": {
    "attempts": 2,
    "containers": {
      "created": null,
      "destroyed": null
    },
    "events": [
      {
        "call": "faa5f5d06cfe061082d128d31d4d40aceb9353a86ed34e1345c255e1ddfa88d0",
        "event": "worker_stopped",
        "time_ns": 1797092953047183753,
        "turn": "aeefd0b97384298c7835154fa829c24e65afff78ed8b48c1d6b80250049dd9c4"
      },
      {
        "call": "faa5f5d06cfe061082d128d31d4d40aceb9353a86ed34e1345c255e1ddfa88d0",
        "event": "failure_observed",
        "message_sha256": "49644ae3f2a9e9c63e89c65596fb385ee7aba2cab023d159c6b97a3393d31825",
        "time_ns": 1797092953155420407,
        "turn": "aeefd0b97384298c7835154fa829c24e65afff78ed8b48c1d6b80250049dd9c4"
      },
      {
        "event": "worker_ready",
        "time_ns": 1797092954177224866
      },
      {
        "call": "a515f28b4d4a63f94d6be62da43ede6c337ce16ff4e014ec5a23f523356dcaf3",
        "event": "retry_selected",
        "time_ns": 1797092956369086046,
        "turn": "aeefd0b97384298c7835154fa829c24e65afff78ed8b48c1d6b80250049dd9c4"
      }
    ],
    "failed_attempts": null,
    "policy_check": {
      "content_format": "timestamped-text",
      "prompt_sha256": "2754918c4213f03d550bc6bf4273ff3ad16f639ba48bb343bf7c35c2d1e45700",
      "runtime_sha256": "85a1e75dc72260e849e1e28eb95074e4f824d5d0a21bc20447e4b0818479e88a",
      "time_ns": 1797092947877424899,
      "turn": "aeefd0b97384298c7835154fa829c24e65afff78ed8b48c1d6b80250049dd9c4"
    },
    "policy_diagnostic": {
      "actual_length": 861,
      "actual_sha256": "c1d195f00c132bfb09c813ce08d2b7c8f24543aaee1372e6e73b1c11743b97d4",
      "content_format": "timestamped-text",
      "expected_length": 579,
      "expected_runtime_length": 282,
      "first_mismatch": 579,
      "initial_prompt_present": true,
      "mismatch_kind": "newline",
      "policy_present": true,
      "prefix_length": 0,
      "runtime_field_matches": {
        "active_node": true,
        "active_node_identity": true,
        "agent": true,
        "default_model": true,
        "host": true,
        "model": true,
        "node": true,
        "os": true,
        "session": true,
        "shell": true
      },
      "runtime_field_order": [
        "agent",
        "session",
        "host",
        "os",
        "node",
        "active_node",
        "active_node_identity",
        "model",
        "default_model",
        "shell"
      ],
      "runtime_header": true,
      "runtime_known_values": {
        "active_node": "unknown",
        "active_node_identity": "unknown",
        "agent": "main",
        "default_model": "sample/sample",
        "model": "sample/sample",
        "shell": "bash"
      },
      "suffix_length": 282,
      "timestamp_newline": false,
      "timestamp_space": false,
      "unknown_runtime_fields": 0,
      "whitespace_matches": false
    },
    "profile": "pre-admission-initial-retry-policy-v1",
    "same_turn_retry": null
  },
  "report_sha256": "0f42e41674c371e12de6babcba6bab2080ead00f958c9e40fa767d0acf6332bd",
  "sample_sha256": "6bb10801c324565ee3c3bcb527fb5941481c75d82e2c4e8020612d5eeaa1cb65",
  "setup_error_codes": [],
  "tool_evidence_sha256": "0c5152252c3ff99b536169a1f70fa00e7ea9ce6fc87a15aac78dc14bfe543f6f",
  "turns": [],
  "uv": "uv 0.12.5 (x86_64-unknown-linux-gnu)",
  "worker_python": "Python 3.13.15"
}
```

</details>


### Review correction to independent evidence collection

Review of [#3391](https://github.com/sokolaidev/maf-extensions/pull/3391) identified two diagnostic defects: event-collection errors could suppress the hash of an existing tool-evidence file, and a destroy-only lifecycle could publish a zero execution count even though qualification failed. Hashes are now collected independently, and an execution count requires paired creation/removal identities, strictly ordered lifecycle timestamps and all observed container events inside those lifecycles. Start-only and orphan events, invalid readiness observations and incomplete histories leave the count unknown. A complete empty event file can still report zero. The retained historical control's empty event file and valid readiness record satisfy that distinction; these corrections do not add a live recovery run or change its non-qualifying status.


### Published smoke compiler-incomplete failure on 12 December 2026

[Docker live attempt 1](https://github.com/sokolaidev/maf-extensions/actions/runs/49030515308/attempts/1), source `ae795f557f314092990783eb33f8acb28abd7e99`, failed the published deterministic smoke profile during its first validation turn with `compiler-incomplete`. The checker had already accepted the projected tool identity, source/configuration/image hashes and confirmed compiler cleanup before rejecting completion. No accepted turn was recorded. Final inventory was empty, the owner lock was released and process cleanup reported no errors. The model-recovery profiles were not selected. [#3396](https://github.com/sokolaidev/maf-extensions/issues/3396) tracks this failure; it is separate from the unqualified retry-policy work in #3371.

The retained artifact contains no compiler status or categorized diagnostic text, so it cannot distinguish an execution failure, timeout, malformed SARIF or another incomplete result. The failed collector also exited before the smoke workflow appended its existing Markdown to the step summary. The artifact survived; private tool/worker logs were not retained. The reporting correction prints that bounded Markdown before returning the original collector status and records at most 32 allowlisted compiler observations from the tool-evidence file. These observations contain completion/status categories and fixed text-match signals, never raw compiler text, and do not establish or relax qualification.

A [fresh-runner reproduction](https://github.com/sokolaidev/maf-extensions/actions/runs/49036822851/job/150833549934) checked out the exact failing source and passed both turns with one compiler result each: invalid source, then valid repair, with complete cleanup. Published wheel, installed module hashes, harness hashes and all recorded Python dependency versions matched the failed attempt, including `sse-starlette 3.7.2`. The temporary workflow only exposed bounded post-run observations; it changed no sample source, dependency pins, deadlines or retry behavior. This establishes that the failure was not reproduced in that attempt; it does not identify its original cause or qualify worker-restart recovery.

<details>
<summary>Original failed smoke evidence</summary>

# OpenClaw native Linux Docker sample

Requested profile: smoke; actual Gateway, installed worker and Bicep compiler.

Private logs, tokens, sessions and assistant responses are not published.

```json
{
  "BICEP_IMAGE": "ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e",
  "GITHUB_RUN_ATTEMPT": "1",
  "GITHUB_RUN_ID": "49030515308",
  "GITHUB_SHA": "ae795f557f314092990783eb33f8acb28abd7e99",
  "ImageOS": "ubuntu24",
  "ImageVersion": "20261129.29.1",
  "RUNNER_ARCH": "X64",
  "RUNNER_OS": "Linux",
  "actual_model": false,
  "artifact": {
    "modules": {
      "__init__.py": "6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430",
      "server.py": "c69866ad7b3d35d7dc4fd1373493ccd404a1153101af45f72d7a6dcc1a31a89b",
      "workload_http.py": "6d0047e30349d80ef076f34eef7172bf0f0e8ad07a00e6fae4f7aab8a6d57f07",
      "workload_service.py": "f9cd38791fac1ed5254aac7bbb170a4a395d289712dd8468ac8a70c538b8ca91"
    },
    "versions": {
      "PyJWT": "2.15.1",
      "PyYAML": "6.0.4",
      "agent-framework-core": "1.24.0",
      "annotated-types": "0.8.0",
      "anyio": "4.16.0",
      "attrs": "26.1.0",
      "cffi": "2.1.1",
      "click": "8.5.1",
      "cryptography": "51.0.1",
      "h11": "0.16.0",
      "httpcore2": "2.18.1",
      "httpx2": "2.18.1",
      "idna": "3.22",
      "jsonschema": "4.26.0",
      "jsonschema-specifications": "2025.9.1",
      "maf-sandbox": "0.53.1",
      "maf-sandbox-bicep": "0.25.1",
      "maf-sandbox-docker": "0.30.6",
      "maf-sandbox-mcp": "0.3.1",
      "mcp": "2.2.0",
      "mcp-types": "2.2.0",
      "msgspec": "0.22.0",
      "opentelemetry-api": "1.46.1",
      "pycparser": "3.12",
      "pydantic": "2.14.4",
      "pydantic_core": "2.50.5",
      "python-dotenv": "1.2.4",
      "python-multipart": "0.0.34",
      "referencing": "0.37.0",
      "regex": "2026.12.10",
      "rpds-py": "2026.9.1",
      "sse-starlette": "3.7.2",
      "starlette": "1.7.0",
      "truststore": "0.10.5",
      "typing-inspection": "0.4.5",
      "typing_extensions": "4.16.0",
      "uvicorn": "0.54.0"
    },
    "wheel_sha256": "36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1"
  },
  "cleanup_error_count": 0,
  "docker": {
    "ApiVersion": "1.48",
    "Arch": "amd64",
    "BuildTime": "2025-03-25T15:07:16.000000000+00:00",
    "Components": [
      {
        "Details": {
          "ApiVersion": "1.48",
          "Arch": "amd64",
          "BuildTime": "Tue Mar 25 15:07:16 2025",
          "Experimental": "false",
          "GitCommit": "6430e49",
          "GoVersion": "go1.23.7",
          "KernelVersion": "7.0.0-1020-azure",
          "MinAPIVersion": "1.24",
          "Os": "linux"
        },
        "Name": "Engine",
        "Version": "28.0.4"
      },
      {
        "Details": {
          "GitCommit": "b7a25261e029d68978bbf290df0a62fc819b3c51"
        },
        "Name": "containerd",
        "Version": "v2.4.2"
      },
      {
        "Details": {
          "GitCommit": "v1.5.3-0-g46365c62"
        },
        "Name": "runc",
        "Version": "1.5.3"
      },
      {
        "Details": {
          "GitCommit": "de40ad0"
        },
        "Name": "docker-init",
        "Version": "0.19.0"
      }
    ],
    "GitCommit": "6430e49",
    "GoVersion": "go1.23.7",
    "KernelVersion": "7.0.0-1020-azure",
    "MinAPIVersion": "1.24",
    "Os": "linux",
    "Platform": {
      "Name": "Docker Engine - Community"
    },
    "Version": "28.0.4"
  },
  "error_code": "compiler-incomplete",
  "error_type": "RuntimeError",
  "harness_sha256": {
    "_evidence.py": "4b80c1553d2db7390bac13a2341f1bf193fa7dac7517035d3843e55cb9429a26",
    "_provider.py": "461db3f8d92719d943128cbaa202163d0930122971a6cf07c9db33474b9e247d",
    "_windows_job.py": "92253337af3796e41b45e53a4b7221de973e6e6365b7bdef505f746487a30c3e",
    "_worker_restart.py": "75b3b75668b7c5bc97e993f4de6722a7ddd38c8d5b6b8d6608e65ab3967d2193",
    "agent.py": "6bb10801c324565ee3c3bcb527fb5941481c75d82e2c4e8020612d5eeaa1cb65"
  },
  "image": "sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3",
  "independent_owned_container_count": 0,
  "launcher_sha256": "423ad7e07f012ccd38359104e1c6cf4acfeb01e3023d4b052f4c4c8c1d5b91ca",
  "mode": "smoke",
  "node": "v26.8.1",
  "openclaw": "2026.11.10",
  "owned_empty": true,
  "owner_lock_released": true,
  "passed": false,
  "phase": "invalid-turn",
  "platform": "Linux-7.0.0-1020-azure-x86_64-with-glibc2.39",
  "processes_stopped": true,
  "profile": "published-smoke-v1",
  "qualified": false,
  "report_sha256": "3d8a53c6cdfafa1c050d0162ded53627e7d991b628f16c3b03c7cedf9a84da6a",
  "sample_sha256": "6bb10801c324565ee3c3bcb527fb5941481c75d82e2c4e8020612d5eeaa1cb65",
  "setup_error_codes": [],
  "tool_evidence_sha256": "941d03c75e3a305b92a2d3cfc91bde25c9166bdc0a4433b6cf242f7bc8ffe9b5",
  "turns": [],
  "uv": "uv 0.12.5 (x86_64-unknown-linux-gnu)",
  "worker_python": "Python 3.13.15"
}
```

</details>

<details>
<summary>Unchanged-source reproduction evidence</summary>

The report's `GITHUB_SHA` identifies the temporary workflow controller. Its checkout was explicitly pinned to `ae795f557f314092990783eb33f8acb28abd7e99`; the retained harness and installed-module hashes match the original failed run.

# OpenClaw native Linux Docker sample

Requested profile: smoke; actual Gateway, installed worker and Bicep compiler.

Private logs, tokens, sessions and assistant responses are not published.

```json
{
  "BICEP_IMAGE": "ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e",
  "GITHUB_RUN_ATTEMPT": "1",
  "GITHUB_RUN_ID": "49036822851",
  "GITHUB_SHA": "75073c634a391b9ce33b161c8e59a0f7972536f3",
  "ImageOS": "ubuntu24",
  "ImageVersion": "20261129.29.1",
  "RUNNER_ARCH": "X64",
  "RUNNER_OS": "Linux",
  "actual_model": false,
  "artifact": {
    "modules": {
      "__init__.py": "6cd4609954365facc1edf656bfffc2366bf5da541f1fc699b88122dd007f2430",
      "server.py": "c69866ad7b3d35d7dc4fd1373493ccd404a1153101af45f72d7a6dcc1a31a89b",
      "workload_http.py": "6d0047e30349d80ef076f34eef7172bf0f0e8ad07a00e6fae4f7aab8a6d57f07",
      "workload_service.py": "f9cd38791fac1ed5254aac7bbb170a4a395d289712dd8468ac8a70c538b8ca91"
    },
    "versions": {
      "PyJWT": "2.15.1",
      "PyYAML": "6.0.4",
      "agent-framework-core": "1.24.0",
      "annotated-types": "0.8.0",
      "anyio": "4.16.0",
      "attrs": "26.1.0",
      "cffi": "2.1.1",
      "click": "8.5.1",
      "cryptography": "51.0.1",
      "h11": "0.16.0",
      "httpcore2": "2.18.1",
      "httpx2": "2.18.1",
      "idna": "3.22",
      "jsonschema": "4.26.0",
      "jsonschema-specifications": "2025.9.1",
      "maf-sandbox": "0.53.1",
      "maf-sandbox-bicep": "0.25.1",
      "maf-sandbox-docker": "0.30.6",
      "maf-sandbox-mcp": "0.3.1",
      "mcp": "2.2.0",
      "mcp-types": "2.2.0",
      "msgspec": "0.22.0",
      "opentelemetry-api": "1.46.1",
      "pycparser": "3.12",
      "pydantic": "2.14.4",
      "pydantic_core": "2.50.5",
      "python-dotenv": "1.2.4",
      "python-multipart": "0.0.34",
      "referencing": "0.37.0",
      "regex": "2026.12.10",
      "rpds-py": "2026.9.1",
      "sse-starlette": "3.7.2",
      "starlette": "1.7.0",
      "truststore": "0.10.5",
      "typing-inspection": "0.4.5",
      "typing_extensions": "4.16.0",
      "uvicorn": "0.54.0"
    },
    "wheel_sha256": "36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1"
  },
  "cleanup_error_count": 0,
  "docker": {
    "ApiVersion": "1.48",
    "Arch": "amd64",
    "BuildTime": "2025-03-25T15:07:16.000000000+00:00",
    "Components": [
      {
        "Details": {
          "ApiVersion": "1.48",
          "Arch": "amd64",
          "BuildTime": "Tue Mar 25 15:07:16 2025",
          "Experimental": "false",
          "GitCommit": "6430e49",
          "GoVersion": "go1.23.7",
          "KernelVersion": "7.0.0-1020-azure",
          "MinAPIVersion": "1.24",
          "Os": "linux"
        },
        "Name": "Engine",
        "Version": "28.0.4"
      },
      {
        "Details": {
          "GitCommit": "b7a25261e029d68978bbf290df0a62fc819b3c51"
        },
        "Name": "containerd",
        "Version": "v2.4.2"
      },
      {
        "Details": {
          "GitCommit": "v1.5.3-0-g46365c62"
        },
        "Name": "runc",
        "Version": "1.5.3"
      },
      {
        "Details": {
          "GitCommit": "de40ad0"
        },
        "Name": "docker-init",
        "Version": "0.19.0"
      }
    ],
    "GitCommit": "6430e49",
    "GoVersion": "go1.23.7",
    "KernelVersion": "7.0.0-1020-azure",
    "MinAPIVersion": "1.24",
    "Os": "linux",
    "Platform": {
      "Name": "Docker Engine - Community"
    },
    "Version": "28.0.4"
  },
  "harness_sha256": {
    "_evidence.py": "4b80c1553d2db7390bac13a2341f1bf193fa7dac7517035d3843e55cb9429a26",
    "_provider.py": "461db3f8d92719d943128cbaa202163d0930122971a6cf07c9db33474b9e247d",
    "_windows_job.py": "92253337af3796e41b45e53a4b7221de973e6e6365b7bdef505f746487a30c3e",
    "_worker_restart.py": "75b3b75668b7c5bc97e993f4de6722a7ddd38c8d5b6b8d6608e65ab3967d2193",
    "agent.py": "6bb10801c324565ee3c3bcb527fb5941481c75d82e2c4e8020612d5eeaa1cb65"
  },
  "image": "sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3",
  "independent_owned_container_count": 0,
  "launcher_sha256": "423ad7e07f012ccd38359104e1c6cf4acfeb01e3023d4b052f4c4c8c1d5b91ca",
  "mode": "smoke",
  "node": "v26.8.1",
  "openclaw": "2026.11.10",
  "owned_empty": true,
  "owner_lock_released": true,
  "passed": true,
  "phase": "complete",
  "platform": "Linux-7.0.0-1020-azure-x86_64-with-glibc2.39",
  "processes_stopped": true,
  "profile": "published-smoke-v1",
  "qualified": true,
  "report_sha256": "e757bdee30aa3f7c74a8fd0b531e3d4da24eff58f2a40fa3c6dbfd60df2269db",
  "sample_sha256": "6bb10801c324565ee3c3bcb527fb5941481c75d82e2c4e8020612d5eeaa1cb65",
  "tool_evidence_sha256": "01f4bb95c2063217ea73b09caf89d47fc44cebaab9546f277931663030e146d5",
  "turns": [
    {
      "calls": 1,
      "cleanup": "confirmed",
      "completed": true,
      "config_sha256": "d3f160d081dcf48e41f0f0cdf006595b380402ac9730f3ee920738ba616d87e1",
      "image": "sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3",
      "session_sha256": null,
      "source_sha256": "91285d8d03f8c76ee86fddeab9f039132ebc75ddcc0f5dbd3a0f5e4bd7b4b0cf",
      "turn_sha256": null,
      "verdict": "invalid"
    },
    {
      "calls": 1,
      "cleanup": "confirmed",
      "completed": true,
      "config_sha256": "d3f160d081dcf48e41f0f0cdf006595b380402ac9730f3ee920738ba616d87e1",
      "image": "sha256:fb02b2f79c7428f7595f1fa664cc4f240ed54c349e059d8e4a0dccb0e435fab3",
      "session_sha256": null,
      "source_sha256": "25a645af6181b25dc4727c19663a910c8c45d8ca84bf4db34548c16c11c301c7",
      "turn_sha256": null,
      "verdict": "valid"
    }
  ],
  "uv": "uv 0.12.5 (x86_64-unknown-linux-gnu)",
  "worker_python": "Python 3.13.15"
}
```

</details>

[Original workflow attempt 2](https://github.com/sokolaidev/maf-extensions/actions/runs/49030515308/attempts/2) subsequently passed, including the [published smoke job](https://github.com/sokolaidev/maf-extensions/actions/runs/49030515308/job/150834314216). This is observed recovery on unchanged source, not a demonstrated runtime fix; the original incomplete compiler result remains unexplained.

## Exact Gateway context and worker retry, 2026-12-18 (UTC)

### Initial boundary

The [deterministic Linux probe](https://github.com/sokolaidev/maf-extensions/actions/runs/50394089592/job/155479424172) on `3627082642e02e8e9a760029b44bba03b5799ace` observed a second user-role message immediately after the sample prompt. It contained only role and content. Its 163 UTF-8 bytes had SHA-256 `2f09e34a4fa8bec0a0768a0941a734040481c5ad48e37bc3c09eb9d6e040de1c` throughout the initial turn. The same fingerprint appeared next to the repair prompt. This probe used the deterministic provider, with no inference or worker outage.

The pinned OpenClaw 2026.11.10 distribution supplies the [date and time zone](https://github.com/openclaw/openclaw/blob/6ea542fd97e2876aa4c871ccc494ed5419a03c5c/src/agents/date-time.ts#L70-L78), [conversation-data encoding](https://github.com/openclaw/openclaw/blob/6ea542fd97e2876aa4c871ccc494ed5419a03c5c/src/agents/internal-runtime-context.ts#L73-L81) and [delimiters](https://github.com/openclaw/openclaw/blob/6ea542fd97e2876aa4c871ccc494ed5419a03c5c/packages/llm-core/src/types.ts#L407-L426). Reconstructing the date block for December 18 in UTC matches the full digest. The policy relay checks this block against the first observation's UTC day and requires its presence or absence to remain stable during that turn. It forwards the request unchanged. The collector checks the digest independently against the timestamp and raw user count. The comparison fails closed on a different time zone, a changed format or an initial observation across a UTC day boundary.

### Campaign protocol

After focused validation, run exactly three sequential `model-restart-policy` attempts on one candidate. Count every outcome, including setup and guard failures. Use the existing Linux Docker real-model job with the December 11 compiler pin `ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:b3f14b266052def3f7b5a7b6ca4fb38f06acdff0e99e7df2437dd4f0c6b0b82e`, published `maf-sandbox-mcp==0.3.1`, unchanged principal dependency pins and Azure model settings, and reasoning effort `none`. Keep the initial policy, pre-admission fault, unchanged tool error, exact same-turn retry, second-turn repair, two independently verified compiler executions and complete cleanup requirements. Distinguish refused connections, disconnected clients and failed fetches by fixed text indicators only. A matching indicator alone cannot identify a transport cause or qualify a run. Keep #3024 separate.

### Observations

The [focused validation](https://github.com/sokolaidev/maf-extensions/actions/runs/50395943616/job/155485822215) passed with 417 tests and two skips before the first live attempt. All jobs checked out candidate `7d59ca6403d641ed3358e26fba780ed18be2d12c`. The [temporary workflow](https://github.com/sokolaidev/maf-extensions/actions/runs/50395943616) used controller commit `351f4a98922de8ce29c8c46cd74934d12d3926b3`, which accounts for the different `GITHUB_SHA` in the reports. It ran the Docker live model steps serially on Ubuntu 24.04 with the fixed image above. The published worker wheel had SHA-256 `36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1`. OpenClaw 2026.11.10 ran on Node v26.8.1 with Python 3.13.15 and uv 0.12.5.

The relay verified the untrimmed timestamped prompt, expected Runtime suffix and UTC block before the first Bicep call. The initial policy digest was `2754918c4213f03d550bc6bf4273ff3ad16f639ba48bb343bf7c35c2d1e45700` and the context digest matched the deterministic probe. Each retry used a new call ID, identical arguments and the original turn. Times below are Unix nanoseconds. The execution count comes from the independently collected Docker events.

| Attempt | Forwarded responses | Policy observed | Worker stopped | Tool failure observed | Worker ready | Retry selected | Executions | Qualification |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| [1](https://github.com/sokolaidev/maf-extensions/actions/runs/50395943616/job/155487669619) | 4 | 1797631002649019947 | 1797631005778367091 | 1797631005892930990 | 1797631006912522055 | 1797631008538818792 | 0 | Failed |
| [2](https://github.com/sokolaidev/maf-extensions/actions/runs/50395943616/job/155487669605) | 4 | 1797631089841962544 | 1797631092854999260 | 1797631092957576722 | 1797631093977922709 | 1797631095312055426 | 0 | Failed |
| [3](https://github.com/sokolaidev/maf-extensions/actions/runs/50395943616/job/155487669607) | 4 | 1797631163992041149 | 1797631166749355025 | 1797631166836786563 | 1797631167605506393 | 1797631168943462722 | 0 | Failed |

| Attempt | Turn SHA-256 | Interrupted tool message SHA-256 | Private report SHA-256 |
| --- | --- | --- | --- |
| 1 | `0beba487b1f356ced821968f4de61bf772320c98fd3f011c67a87b66743fe941` | `d41dc92a6064eddd47fc33d58b6dde4aeadae82558b13149958c34427c5024bb` | `c6c334e80f965d381e481e2445e8b922a325737e6ea8dc9d93732513934c488b` |
| 2 | `859339181f5fb94ff7018483534284a0951d7f2b78bd50f59a537da390f982fe` | `8734b4461a146903f4697ffd74cd84e66b29d706691f2962bf3e989e06f0166e` | `ef43bd01c1084c7c70a07bc7e40accd0a86c6d687e328d25c1778e915f48b297` |
| 3 | `0eb3bb32efb7b037aa737b37047381668dbba542646cb2de1d53501302556584` | `e2efe1e57a9d13a1ae508787319194abcf66ce4196454000037b842a52aa642e` | `d359802cdbdcbbe6058aa80b33c539a9a87a6b91ea2557261caad27ab00853cc` |

**The policy check passed and the model selected a retry in 3/3 attempts. Recovery qualified in 0/3.** In every attempt the retry returned a string-valued tool field, an error string containing “not connected” and no result. There was no indicator for connection refusal, failed fetch, session expiry or HTTP 404. The sample stopped at `tool-identity` during the invalid turn. No compiler verdict or repair followed. All three owner-scoped Docker event streams were empty, the independent inventory found no containers, the processes stopped, the owner lock was released and cleanup recorded no errors. [#3371](https://github.com/sokolaidev/maf-extensions/issues/3371) remains open.

### Where to look next

A ready worker can answer its health check while the Gateway still lacks a connected MCP client. In the pinned OpenClaw code, [tool dispatch obtains an active session before sending `tools/call`](https://github.com/openclaw/openclaw/blob/6ea542fd97e2876aa4c871ccc494ed5419a03c5c/src/agents/agent-bundle-mcp-runtime.ts#L756-L771). [Session lookup](https://github.com/openclaw/openclaw/blob/6ea542fd97e2876aa4c871ccc494ed5419a03c5c/src/agents/agent-bundle-mcp-runtime.ts#L663-L682) can refresh a stale catalog in the background. It waits for that refresh only when `awaitSessionRecovery` is set. [The close handler](https://github.com/openclaw/openclaw/blob/6ea542fd97e2876aa4c871ccc494ed5419a03c5c/src/agents/agent-bundle-mcp-runtime.ts#L438-L449) sets that flag for SSE, while this sample uses Streamable HTTP. [A stateful HTTP 404](https://github.com/openclaw/openclaw/blob/6ea542fd97e2876aa4c871ccc494ed5419a03c5c/src/agents/mcp-client-lifecycle.ts#L23-L41) has a [separate recovery path](https://github.com/openclaw/openclaw/blob/6ea542fd97e2876aa4c871ccc494ed5419a03c5c/src/agents/agent-bundle-mcp-runtime.ts#L245-L269). The [session guard](https://github.com/openclaw/openclaw/blob/6ea542fd97e2876aa4c871ccc494ed5419a03c5c/src/agents/agent-bundle-mcp-runtime.ts#L185-L196) can report “not connected” before a worker request is sent.

This suggests a race between reconnecting and dispatching the model's next call. The text indicator does not identify which component emitted it, prove that the close handler ran or establish whether a request reached the worker. To test that explanation, hold a loopback MCP server's catalog refresh open after disconnect, issue one new call and observe whether dispatch waits for the replacement session. Count requests on both sides and verify that the interrupted call is never replayed. Keep that transport test separate from the model campaign.

## Streamable HTTP reconnect test, 2026-12-23 (UTC)

**A new call can fail locally while OpenClaw rebuilds its MCP session.** The [loopback test](../../../tests/fixtures/openclaw_mcp_reconnect.test.mjs) exercises the installed OpenClaw agent runtime directly. It exposes one synthetic tool and holds the replacement session's `tools/list` response until the test releases it. The server records each `tools/call` by session and argument. The three original cases below use distinct arguments to expose a replay or duplicate. The [early retry and delivery controls](#retrying-before-the-old-session-expires-2026-12-28-utc) exercise the interval before the runtime learns that a session expired.

| Fault and timing | Interrupted call | Next explicit call | After catalog refresh | Calls received in order |
| --- | --- | --- | --- | --- |
| Listener restart, next call triggers refresh | Fetch failed while the listener was down | Rejected as “not connected” | Succeeded | Session 2 received only `after` |
| Listener restart, refresh already waiting on `tools/list` | Fetch failed while the listener was down | Rejected as “not connected” | Succeeded | Session 2 received only `after` |
| Control, stateful `tools/call` POST returns HTTP 404 | Server reported an expired session | Waited for list release, then succeeded | Succeeded | Session 1 received `interrupted`. Session 2 received `next`, then `after` |

Both restart cases first establish the notification stream, stop the listener and close its sockets, then issue `interrupted` while the port is closed. The listener returns on the same port and rejects the old session's notification GET with HTTP 404. The test waits for the runtime to mark the catalog stale before issuing `next`. In the second case it also starts a refresh and waits until the server has received the second list request. In both cases OpenClaw rejects `next` before the test releases the list. Only a separate `after` call reaches the replacement session. No server observed a replay of `interrupted`. The timeouts bound a failed test. The test uses observed requests and catalog state to order the calls.

### Why the two 404s differ

The distinction is where the 404 arrives. The [Streamable HTTP transport](https://github.com/openclaw/openclaw/blob/6ea542fd97e2876aa4c871ccc494ed5419a03c5c/src/agents/mcp-http-transport.ts#L422-L466) closes after a stateful notification GET expires. The [close handler](https://github.com/openclaw/openclaw/blob/6ea542fd97e2876aa4c871ccc494ed5419a03c5c/src/agents/agent-bundle-mcp-runtime.ts#L438-L449) enables waiting on that path for the SSE transport. The [tool POST error path](https://github.com/openclaw/openclaw/blob/6ea542fd97e2876aa4c871ccc494ed5419a03c5c/src/agents/agent-bundle-mcp-runtime.ts#L245-L269) sets the wait flag on session expiry. [Session lookup](https://github.com/openclaw/openclaw/blob/6ea542fd97e2876aa4c871ccc494ed5419a03c5c/src/agents/agent-bundle-mcp-runtime.ts#L663-L682) can therefore reach its connection check before the replacement has tool metadata.

[OpenClaw #126100](https://github.com/openclaw/openclaw/issues/126100) concerns closing an expired notification session. A [comment on #159976](https://github.com/openclaw/openclaw/issues/159976#issuecomment-6179832643) describes a subsequent explicit call failing during reconnection. The narrow upstream question is whether a new call should wait for an in-progress Streamable HTTP refresh after notification loss. The interrupted call must remain failed because its side effects may be unknown.

This reproduces the December 18 error in isolation. Those three live attempts did not capture the notification GET or the refresh timing, so their cause remains unproven. This test runs without a Gateway process, model, published worker, Docker or compiler. It leaves [#3371](https://github.com/sokolaidev/maf-extensions/issues/3371) open with 0/3 qualified recoveries and leaves the automatic and operator-assisted profiles unchanged.

### Execution evidence

The [pinned 2026.11.10 job](https://github.com/sokolaidev/maf-extensions/actions/runs/51212434397/job/158182168247) and [2026.12.18 comparison](https://github.com/sokolaidev/maf-extensions/actions/runs/51212434397/job/158182167936) ran the same fixture at `b536dca7c0a8479c29569185bffc82e11f9095bb` on Ubuntu 24.04 with Node 26.8.1. Each installed package resolved `@modelcontextprotocol/client` 2.4.0. Each job ran three fresh Node processes and all three scenarios per process. All 12 restart cases rejected the explicit call before list release. All six POST controls delivered it exactly once. All 18 cases delivered the separate call after refresh. A passing test here means the observed behavior matched the table, including the rejected calls.

| OpenClaw | SHA-256 of installed `dist/agents/agent-bundle-mcp-runtime.js` |
| --- | --- |
| 2026.11.10 | `3602c0f1d006186d06f73959de0cc36373457d1a002bb6b0af6066b7a20a975a` |
| 2026.12.18 | `a97c2b3476f3265333cc307c0301b371f81b526fa27d8087ecdf1ddd1dc039f9` |

The first December comparison stopped at `server/discover` before establishing a session. The fixture now reports that method as unsupported so both clients can initialize the same stateful 2025-11-25 peer. The comparison leaves the sample's November pin in place.

### Reproduce the transport check

From the repository root on Linux, run the following with Node 26.8.1 and npm. The install directories are disposable and outside the checkout. The fixture imports the package's internal session runtime directly and does not run the Gateway CLI or plugin postinstall.

```bash
(
  set -eu
  scratch=$(mktemp -d)
  trap 'rm -rf -- "$scratch"' EXIT
  for version in 2026.11.10 2026.12.18; do
    npm install --prefix "$scratch/$version" --ignore-scripts --no-audit --no-fund "openclaw@$version"
    export OPENCLAW_PACKAGE="$scratch/$version/node_modules/openclaw"
    npm ls --prefix "$scratch/$version" @modelcontextprotocol/client --all
    sha256sum "$OPENCLAW_PACKAGE/dist/agents/agent-bundle-mcp-runtime.js"
    for repeat in 1 2 3; do
      node --test --test-reporter=spec tests/fixtures/openclaw_mcp_reconnect.test.mjs
    done
  done
)
```

## Fork comparison with scripted model responses, 2026-12-27 (UTC)

**The fork fix completed one scripted recovery. The parent returned `not connected` on retry.** An earlier diagnostic on the fix also returned a tool error. This small comparison supports continuing [#3371](https://github.com/sokolaidev/maf-extensions/issues/3371). It establishes neither reliable recovery nor real-model behavior.

[The experimental launcher](../../../samples/experimental/openclaw_bicep_e2e/README.md#compare-the-openclaw-recovery-fix) in [#3729](https://github.com/sokolaidev/maf-extensions/issues/3729) distinguishes two commits that both report 2026.12.21. The [Linux Docker checks](https://github.com/sokolaidev/maf-extensions/actions/runs/52144189315) checked out `052d5bd040405efde11e4c9c2b6efa46db58116e`. Published 2026.11.10, the fork parent and the fix each produced one invalid verdict and one valid repair with cleanup confirmed. The fork uses directory mode to keep the Bicep call behind the dispatcher. Its Gateway puts the runtime line on a leading context message and returns the MCP content directly. The observer checks the context independently and binds the returned content to the matching dispatcher call before checking the compiler evidence.

The [scripted comparison](https://github.com/sokolaidev/maf-extensions/actions/runs/52144306000) built each commit afresh and repeated smoke before the fault. The worker wheel was `maf-sandbox-mcp 0.3.1` with SHA-256 `36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1`. Both jobs used the Bicep AVM image at `sha256:d4c5bb86d5fbadbd020abe3fc8dc24c14fd3ee49b442a0e68e1c7519b4294d04`. A temporary loopback Chat Completions fixture chose the invalid source, repeated the same arguments with a fresh call ID after the worker returned, then selected the repair only if the retry succeeded. The Gateway, worker outage, restart and compiler were real. The fixture chose the retry deterministically. Both jobs checked process shutdown, empty owner scope and lock release.

| Gateway | Prepared build SHA-256 for the scripted comparison | Observed outcome |
| --- | --- | --- |
| [Parent](https://github.com/antsok/openclaw/commit/9e3104fe861e0a374e7ed9bad16d0b3cc154a814) | `32c8c5d81cf3670c28c13fa07e2717a1f66c092436a21199a84fb558eaee042d` | [Two attempts](https://github.com/sokolaidev/maf-extensions/actions/runs/52144306000/job/161240215643). The retry returned `not connected` and the sample failed before repair. |
| [Fix](https://github.com/antsok/openclaw/commit/e77710fa2b354b4de4800f6a6d7182ab7594cfab) | `b0dfe187a4d79a4d06465e35f975424776f6a9c923700cacbc5747807f755a2f` | [Three attempts](https://github.com/sokolaidev/maf-extensions/actions/runs/52144306000/job/161240215977). The same-turn retry reached the compiler and the second turn repaired the source. Two compiler executions passed the lifecycle checks. |

The diagnostic job accepted either a verified recovery or an explicit retry error with the required fault sequence. Its green status therefore includes the failed parent sample. An [earlier instrumented check](https://github.com/sokolaidev/maf-extensions/actions/runs/52143341963/job/161237178000) on the same fix saw a dispatcher error after restart before the observer understood the fork's result format. Its cause remains unresolved. Build digests identify individual prepared directories and can change across rebuilds. The paid three-attempt campaign remains open.

## Real-model recovery on the OpenClaw fork, 2026-12-27 (UTC)

**The model recovered in 3/3 attempts on the pinned fork.** In each attempt the first call failed before compiler admission. The model retried the same arguments on the original turn, obtained the expected invalid verdict, then repaired the source on the second turn. This qualifies the explicit initial retry policy for [#3371](https://github.com/sokolaidev/maf-extensions/issues/3371) on this Gateway build and workload. [#3024](https://github.com/sokolaidev/maf-extensions/issues/3024) remains open for recovery without that instruction.

### Protocol

The [campaign controller](https://github.com/sokolaidev/maf-extensions/actions/runs/52159319275/job/161288274749) declared exactly three sequential dispatches of the [Docker live workflow](https://github.com/sokolaidev/maf-extensions/blob/e7ff0061cf666d387f27cb66698d26ae34e334b6/.github/workflows/docker-live.yml) with `openclaw_bicep=true` and `openclaw_mode=fork-fix-restart-policy`. It checked `main` against `e7ff0061cf666d387f27cb66698d26ae34e334b6` before each dispatch and counted setup failures. The same candidate had passed [package validation](https://github.com/sokolaidev/maf-extensions/actions/runs/52155806277) and [published Gateway smoke](https://github.com/sokolaidev/maf-extensions/actions/runs/52155806357/job/161277076194) before the campaign. The earlier scripted comparison is separate.

Each job built [OpenClaw 2026.12.21 at the fork fix](https://github.com/antsok/openclaw/commit/e77710fa2b354b4de4800f6a6d7182ab7594cfab), verified deterministic smoke on that build, then used Azure OpenAI with reasoning effort `none`. The relay stopped the worker after the model chose the first Bicep call and before compiler admission. It restarted the worker only after observing the failed tool message, then forwarded that message unchanged. The model had one opportunity to retry the identical arguments in the same turn. The next turn had to repair and validate the source. Qualification required three distinct calls, two authoritative verdicts, two completed Docker container lifecycles and full cleanup.

The worker was `maf-sandbox-mcp==0.3.1` (wheel SHA-256 `36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1`). The compiler image was `ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:d4c5bb86d5fbadbd020abe3fc8dc24c14fd3ee49b442a0e68e1c7519b4294d04`. The relay checked the [initial retry instruction](https://github.com/sokolaidev/maf-extensions/blob/e7ff0061cf666d387f27cb66698d26ae34e334b6/samples/experimental/openclaw_bicep_e2e/_worker_restart.py) (SHA-256 `2754918c4213f03d550bc6bf4273ff3ad16f639ba48bb343bf7c35c2d1e45700`) and the fork's leading UTC context (SHA-256 `40f4d13402e4b4f2ccd68df50087ec4e2d6d7b4768d32b3ecdf5422590f55f7d`) before the first call.

### Measured outcomes

Times are Unix nanoseconds. The retry delay runs from the worker readiness check to the model selecting its retry, rounded to milliseconds. The Docker count comes from independent owner-scoped events.

| Attempt | Model responses | Policy observed | Worker ready | Retry delay (s) | Compiler verdicts | Docker executions | Result |
| --- | ---: | ---: | ---: | ---: | --- | ---: | --- |
| [1](https://github.com/sokolaidev/maf-extensions/actions/runs/52159331476/job/161288329963) | 7 | 1798399892636388643 | 1798399896860922580 | 1.694 | invalid → valid | 2 | Passed |
| [2](https://github.com/sokolaidev/maf-extensions/actions/runs/52160324289/job/161291499846) | 8 | 1798400382238811561 | 1798400387749963534 | 1.744 | invalid → valid | 2 | Passed |
| [3](https://github.com/sokolaidev/maf-extensions/actions/runs/52161259287/job/161294508684) | 7 | 1798400879796287573 | 1798400884257222936 | 1.760 | invalid → valid | 2 | Passed |

All three jobs ran on Linux with Node v26.8.1, Python 3.13.15 and uv 0.12.5. The deployment and response model fingerprints matched across attempts. Each policy observation preceded the worker stop. The failed call and retry had the same turn fingerprint and distinct call IDs. The repair used a new turn and call ID. The second attempt included one extra tool description request. Each attempt still dispatched Bicep exactly three times, with no operator message or scripted model response.

The independent collector observed six compiler containers created and removed across the three attempts. Every final inventory was empty, all supervised processes stopped, every owner lock was released and no cleanup error was recorded.

The [December 18 campaign](#exact-gateway-context-and-worker-retry-2026-12-18-utc) on published OpenClaw 2026.11.10 also selected a retry every time, but no retry reached the compiler. These campaigns used different Gateway versions and compiler images. The [scripted comparison](#fork-comparison-with-scripted-model-responses-2026-12-27-utc) used the same fork version on both sides and also recorded an earlier error on the fix. This real-model campaign tested only the fix. It cannot isolate the patch's effect, establish a reliability rate or qualify a published Gateway release.

### Evidence fingerprints

The table retains SHA-256 digests of the prepared Gateway, private model report and Docker event stream. Smoke and model used the same build within each attempt. The jobs rebuilt the same commit separately.

| Attempt | Gateway build | Report | Docker events |
| --- | --- | --- | --- |
| 1 | `a6c2e754cd2fd01511a0dd0b969de97b430de5db4f554252acf82b681eed8306` | `ac01fcf4cf13b89f246ecb099456605cfe2c477f896f676c7832c558737484a4` | `3704578a733cace461a60c47090338b8c567fd9d82508d3044d6f8054ba4899e` |
| 2 | `0ecad992d75a290de2973264643324391b5c0bc42a1391725ea47b29beba2802` | `87b66449000cbbc0ea3070df4f9126aa679a6ac4dd380d4678cd86131e8b30ec` | `d998f1997197e4e2034118aa15422ffaaa4a015f9fac1a85d2337e3822af2145` |
| 3 | `f2ac7bb832602f38b34a28175934458a9cf72f2bfb3931443215ce83d57e8aa5` | `a27e2581eb87a4369633de2920c4b9043758f051c4668d72aa7d032906f48093` | `a73931a22419ecc377868d654cc36ed8db8f4dd37018b8fc695f9df3dcd85694` |

## Unassisted retry on the OpenClaw fork, 2026-12-28 (UTC)

**The model selected no retry in any of the three attempts.** The worker was ready again before the model received the failure. Each first turn ended without a compiler result, so the repair turn never started. The same fork with an explicit initial retry instruction recovered in 3/3 attempts. The unassisted attempts stopped before exercising the Gateway's retry path, so #3024 remains open.

### Comparison

The [three-attempt campaign](https://github.com/sokolaidev/maf-extensions/actions/runs/52190926563/job/161390328643) tested [#3024](https://github.com/sokolaidev/maf-extensions/issues/3024) against the [same fork fix](https://github.com/antsok/openclaw/commit/e77710fa2b354b4de4800f6a6d7182ab7594cfab) as the [policy-assisted campaign](#real-model-recovery-on-the-openclaw-fork-2026-12-27-utc). The controller checked the [candidate commit](https://github.com/sokolaidev/maf-extensions/blob/12fd1a5a457d0c9d1916847ec87f843ad2eecb71/.github/workflows/docker-live.yml) before each sequential dispatch of `openclaw_bicep=true` and `openclaw_mode=fork-fix-restart`. The limit included setup failures. Each job built OpenClaw 2026.12.21 and passed deterministic smoke on that build before starting Azure OpenAI.

The launcher’s [`run` function](https://github.com/sokolaidev/maf-extensions/blob/12fd1a5a457d0c9d1916847ec87f843ad2eecb71/samples/experimental/openclaw_bicep_e2e/agent.py) selects the prompt with `INITIAL_RETRY_PROMPT if initial_retry_policy else INITIAL_PROMPT`. With `--worker-restart` alone, it used the original [`INITIAL_PROMPT`](https://github.com/sokolaidev/maf-extensions/blob/12fd1a5a457d0c9d1916847ec87f843ad2eecb71/samples/experimental/openclaw_bicep_e2e/_worker_restart.py). Its source fingerprint is `63bdcc4b56459548376b30c7c672c95d13fc8893329ae81314d00fe11ecb95c3` using the harness's SHA-256 of the JSON-encoded string. Only the policy profile appends the retry instruction and checks it on the wire. The relay stopped the worker before admission, observed the failed tool message, restarted the worker and forwarded the failure unchanged. Recovery required an identical retry in the first turn and a successful repair in the second, with no operator message.

The launcher, harness modules, installed worker modules and dependency versions matched across all six jobs. Each used `maf-sandbox-mcp==0.3.1` (wheel SHA-256 `36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1`), `ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:d4c5bb86d5fbadbd020abe3fc8dc24c14fd3ee49b442a0e68e1c7519b4294d04`, Node v26.8.1, Python 3.13.15 and uv 0.12.5. The Azure OpenAI deployment and response model fingerprints also matched (`9a7e60cd1c7bb9d5493832103af02aca05272564b29e49852a9a0b5d8d96ec2c` and `b8be814ffed8fd2f3fc7c660d5f2038c33c02a1d0ed3a6a31e542bb97c23813a`). Reasoning effort was `none`, with limits of 32 requests and 4,096 completion tokens per request. The jobs rebuilt the pinned source separately. These small, sequential campaigns cannot establish a general retry rate or isolate the code change from its parent.

### Observations

Times are UTC on December 28, truncated to milliseconds. Each model run recorded one Bicep call. The worker stop and failed tool message shared the same call and turn identifiers.

| Attempt | Worker stopped | Failure observed | Worker ready | Model responses | Outcome |
| --- | --- | --- | --- | ---: | --- |
| [1](https://github.com/sokolaidev/maf-extensions/actions/runs/52190974094/job/161390377927) | 00:00:53.977 | 00:00:54.216 | 00:00:55.235 | 4 | No retry |
| [2](https://github.com/sokolaidev/maf-extensions/actions/runs/52191894111/job/161393325976) | 00:08:15.386 | 00:08:15.585 | 00:08:16.098 | 4 | No retry |
| [3](https://github.com/sokolaidev/maf-extensions/actions/runs/52192769799/job/161396172422) | 00:15:10.580 | 00:15:10.687 | 00:15:11.202 | 3 | No retry |

All 11 provider requests completed without error. The first two attempts each included one extra tool description request. All three jobs failed with `missing-tool-result` on the invalid turn. The collector found no tool-evidence file (`FileNotFoundError`) and an empty Docker event stream. It observed no compiler container creation during the model phase. The missing tool evidence prevents a complete execution history. Independent final owner inventories were empty, all supervised processes stopped, the owner locks were released and no cleanup error was reported.

### Retained SHA-256 fingerprints

| Attempt | Gateway build | Failure message | Private report |
| --- | --- | --- | --- |
| 1 | `5c67be82cd24f140e67aa64032c93bfd2ec92020bd0984f58c4346d8e6f25ce7` | `8e13e2777e7d1dde1e4147517aa3054007f21abaa0f8e121cfd51eb9a0c07c5f` | `99e2f536000d05831b753169ca6479e52f5f66731c9d24d2d30fd0d8bd034a5c` |
| 2 | `b63567935c58171b326128e165f4961ebd1809c2b1988626416e27289373eedf` | `3df1a0969c8a31d0e2830e6b9c24f82ba020571b92658d10020311e6a9d1f825` | `4e2fd98687c42cec2b69d2f976401057ba96b6a57655710fa8d6f29cf7b058a4` |
| 3 | `97a5fd1ea8f8f63ef3640e1be1c34ef44d9cb5412ab37ff00cb06977332de69a` | `679f2a2aefa95c4ef6750fba285e5291125127caec33d19317b2abb9648bf31b` | `f6ddcacc165b12db02160f7b1b57cee1e6a4d28cf72ec106b197295213326e9c` |

Use the [explicit initial retry policy](#real-model-recovery-on-the-openclaw-fork-2026-12-27-utc) for this controlled pre-admission case on the pinned fork. Revisit automatic retry when the model or Gateway behavior changes. This evidence does not justify replay after an uncertain execution or adopting a published OpenClaw release.

## Retrying before the old session expires (2026-12-28 UTC)

**A ready worker can reject the next tool call because the Gateway still has the old session ID.** [#3753](https://github.com/sokolaidev/maf-extensions/issues/3753) separates that case from [OpenClaw #235016](https://github.com/openclaw/openclaw/issues/235016). [OpenClaw PR #235017](https://github.com/openclaw/openclaw/pull/235017) waits for the replacement tool catalog once the notification stream has reported expiry. An earlier call can leave the Gateway before it knows that recovery is needed.

### Built Gateway comparison

The [initial run](https://github.com/antsok/openclaw/actions/runs/52389605122) failed on immediate retry. A second run recorded HTTP methods, ordering and status codes outside each build. The [Bicep sample](https://github.com/sokolaidev/maf-extensions/tree/5b0d3cc65a9428172a2e4c6b39eb68a941f2ed5e/samples/experimental/openclaw_bicep_e2e) used separate processes per ordering on Ubuntu 24.04 with Node 26.8.1. A local fixture chose when to retry. The Gateway, published `maf-sandbox-mcp` 0.3.1 worker and Docker compiler were real. The compiler image was `ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:d4c5bb86d5fbadbd020abe3fc8dc24c14fd3ee49b442a0e68e1c7519b4294d04`.

| Observation | [Parent job](https://github.com/antsok/openclaw/actions/runs/52390873646/job/162054786457) | [Notification fix job](https://github.com/antsok/openclaw/actions/runs/52390873646/job/162054785955) |
| --- | --- | --- |
| Source | [`ce151021`](https://github.com/openclaw/openclaw/commit/ce151021eb9f6f60910ed274aace3088759ca0ef) | [`42a769eb`](https://github.com/antsok/openclaw/commit/42a769ebeddb7ff8149b217846724c0c44445637) |
| Gateway build SHA-256 | `08b917783c4f48dd022696a547a15db3f4f62252b745cb8cf5d7e2b7084d7478` | `bcb244a7f0ae6be1ce50007df198ceb531c1a8a6460ff14d9e30306717b68505` |
| Ordinary two-turn smoke test | Passed | Passed |
| Retry at worker readiness, before notification GET 404 | POST 404 | POST 404 |
| Retry after notification GET 404 | Rejected locally as “not connected” | Validation found the invalid input, then repair succeeded. Both compiler containers were removed. |

The initial tool POST failed during the outage in all four restart cases. Each timing was observed once per build. The controller accepted negative outcomes, so a green job alone says nothing about recovery. Processes stopped, owner inventories were empty and locks were released. A final DELETE transport error during teardown in the post-expiry cases leaves remote session termination unconfirmed. No model ran. The earlier [policy-assisted](#real-model-recovery-on-the-openclaw-fork-2026-12-27-utc) and [unassisted](#unassisted-retry-on-the-openclaw-fork-2026-12-28-utc) results used a different fork commit.

### Deterministic early call and delivery controls

The [extended loopback test](../../../tests/fixtures/openclaw_mcp_reconnect.test.mjs) withholds any reconnecting notification GET response for the old session in the early case. It can therefore issue `early` before expiry is known regardless of the reconnect timer. After the POST 404 it holds the replacement `tools/list` response and checks that no tool reaches session 2 until the list is released. Each argument names a separate caller decision.

| Scenario | Caller attempts in order | Tool requests received in order |
| --- | --- | --- |
| Listener down, old session expires | `interrupted` fails, `early` gets 404, `next` and `after` succeed | `s1/early`, `s2/next`, `s2/after` |
| Listener down, session survives | `interrupted` fails, `next` succeeds | `s1/next` |
| Server records the request, then drops the response | `interrupted` fails, `next` succeeds | `s1/interrupted`, `s1/next` |

The [2026.11.10 job](https://github.com/sokolaidev/maf-extensions/actions/runs/52399122123/job/162082773402) and [2026.12.18 job](https://github.com/sokolaidev/maf-extensions/actions/runs/52399122123/job/162082773038) each ran [six cases](https://github.com/sokolaidev/maf-extensions/blob/8d370ef6f28ec0b0c37f81d26b4f59885eb4c752/tests/fixtures/openclaw_mcp_reconnect.test.mjs) in three fresh Node 26.8.1 processes on Ubuntu 24.04. Both resolved `@modelcontextprotocol/client` 2.4.0 and matched the [December 23 runtime hashes](#streamable-http-reconnect-test-2026-12-23-utc). All 36 observations matched expectations, including the three earlier controls and all six early failures. Neither runtime replayed the interrupted call.

**A socket failure proves neither non-delivery nor expiry.** Both clients reported `UND_ERR_SOCKET` with the listener down and after the server had received the tool request. Discarding every session on this error would disrupt the surviving session. Replaying a request could repeat an effect. Keep the interrupted call failed.

### Checking the session before a new call

An [authenticated worker probe](https://github.com/sokolaidev/maf-extensions/actions/runs/52399452717/job/162083913752) used the same 0.3.1 wheel (SHA-256 `36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1`) with `mcp` 2.2.0. An MCP [ping](https://modelcontextprotocol.io/specification/2025-11-25/basic/utilities/ping) returned HTTP 200 on the live session. After killing and restarting the worker on the same port with the same owner and credentials, a ping using the old ID returned 404 despite readiness. A newly initialized session returned 200. This check sent no tool requests. The probe can check session validity. Whether an earlier tool ran remains unknown.

The [separate fork prototype](https://github.com/antsok/openclaw/compare/3aa74f45eb8b5f41426b1070e370e68a08a47c5b...468bbd7f23ee1a9a1d22a329975f1b0fd1272192) changes the [agent runtime](https://github.com/antsok/openclaw/blob/468bbd7f23ee1a9a1d22a329975f1b0fd1272192/src/agents/agent-bundle-mcp-runtime.ts). After a stateful Streamable HTTP tool request fails with `UND_ERR_SOCKET` or `ECONNREFUSED`, the prototype marks the session for a ping before the next explicit tool call, subject to the existing backoff. A successful ping preserves the session. A recognized expiry goes through the existing catalog recovery path. Any other ping error fails that call before dispatch and clears the pending check. The check never resends the interrupted request.

The [fork test](https://github.com/antsok/openclaw/actions/runs/52400937534/job/162088934109) drops a response after recording the request, then either keeps or expires the session. With the [original runtime](https://github.com/openclaw/openclaw/commit/3aa74f45eb8b5f41426b1070e370e68a08a47c5b) the expired case sent the next tool request to session 1 and got HTTP 404. The surviving case succeeded without a ping. With the prototype both cases delivered the new call once, on session 2 and session 1 respectively. Neither repeated the lost request. A third case rejected ping with HTTP 405 and verified that the blocked call never arrived and a later explicit call could proceed. The four focused suites passed (101 tests), along with formatting, lint and core type checking.

**Keep this as a separate experiment.** Ping is optional and costs a round trip. It cannot guarantee that a session will survive until dispatch. The [follow-up comparison](#built-gateway-and-overlapping-requests-2026-12-28-utc) covers the Gateway and overlapping requests. The isolated runtime and worker checks do not qualify automatic model retry under [#3024](https://github.com/sokolaidev/maf-extensions/issues/3024).

### Built Gateway and overlapping requests (2026-12-28 UTC)

**The early check recovered both immediate retries. Three overlapping request cases still failed.** Cancelling a ping or losing its response can still send the next tool request to an expired session. Notification expiry during a ping can also reject a new call before dispatch.

The [four-build comparison](https://github.com/antsok/openclaw/actions/runs/52406106960) used the same [Bicep harness](https://github.com/sokolaidev/maf-extensions/tree/5b0d3cc65a9428172a2e4c6b39eb68a941f2ed5e/samples/experimental/openclaw_bicep_e2e), worker wheel and compiler digest as the [earlier comparison](#built-gateway-comparison). All four builds passed the ordinary two-turn smoke test. Each then ran two fresh restarts with a scripted retry at worker readiness and one after observing a notification GET 404. The table counts completed validation and repair. The jobs also checked the expected failures.

| Gateway | Source | At readiness | After GET 404 | Gateway build SHA-256 |
| --- | --- | --- | --- | --- |
| [Parent](https://github.com/antsok/openclaw/actions/runs/52406106960/job/162106350304) | [`7924c4fc`](https://github.com/antsok/openclaw/commit/7924c4fca03e895db0ffe252474e2fe41b25ac59) | 0/2 | 0/1 | `209f5c017afdee218f94ed6eada4e0a9d29d84a6d8428a933da09c6f953014fb` |
| [Notification fix](https://github.com/antsok/openclaw/actions/runs/52406106960/job/162106350677) | [`48585370`](https://github.com/antsok/openclaw/commit/4858537039f6afaa35cd7262a8ee9644bec26391) | 0/2 | 1/1 | `efd720c2ef60196e1ac8722e581d9137ef3bb7a9616afdc1036b487501dcce4e` |
| [Early check](https://github.com/antsok/openclaw/actions/runs/52406106960/job/162106350699) | [`d3837537`](https://github.com/antsok/openclaw/commit/d3837537d71ada173d9ee212c76c85ec7bef6ffd) | 2/2 | 0/1 | `c14bd3ba7156d7c0900eaab948d7ab6301bf5354e8fdf2817691c254bca7ef9c` |
| [Both changes](https://github.com/antsok/openclaw/actions/runs/52406106960/job/162106350655) | [`6e3e245c`](https://github.com/antsok/openclaw/commit/6e3e245c473c6092b9c1241489e3d2f355a867f4) | 2/2 | 1/1 | `c7f45bb3026008b4a60b890d292be33970cc309434822e5b1e0c00ad9f60da19` |

Without the early check, all four immediate retries sent `tools/call` on the old session and got HTTP 404. With the check, the 404 came from `ping`. The Gateway initialized a replacement session, listed the tools and delivered the two calls for validation and repair. After notification expiry, both builds without the notification fix rejected the retry locally as “not connected”. The combined build included the production change from [OpenClaw #235017](https://github.com/openclaw/openclaw/pull/235017) and both sets of tests.

Each successful restart produced exactly two compiler containers after readiness and removed both. All twelve restart cases stopped the processes, released the owner lock and left the owner scope empty. Missing lifecycle evidence on failed samples cannot establish zero executions. The final DELETE on a replacement session encountered a transport error at shutdown, so remote termination remains unconfirmed. Scripted responses selected the retry. This comparison says nothing about a model choosing to retry.

#### Failure during the ping

The [early check alone](https://github.com/antsok/openclaw/actions/runs/52406300488/job/162107022762) and [combined build](https://github.com/antsok/openclaw/actions/runs/52406300488/job/162107023159) each passed four of seven focused runtime cases. A loopback server recorded a tool request and dropped its response, then held the ping until the test triggered the next event. Neither runtime replayed the recorded request. Two concurrent callers each sent a ping and each delivered its own call once, whether the session survived or expired. Ordinary expiry and cancellation on a live session also passed.

| Event during the check | Observed result |
| --- | --- |
| Caller cancelled, session expired | The cancelled call never reached the tool. A later call skipped the ping and received 404 on the old session. |
| Ping connection lost, session expired | The pending call failed before dispatch. A later call skipped the ping and received 404 on the old session. |
| Notification GET returned 404 | The pending call failed before dispatch on both builds. A later call succeeded only with the notification fix. |

The [prototype](https://github.com/antsok/openclaw/blob/d3837537d71ada173d9ee212c76c85ec7bef6ffd/src/agents/agent-bundle-mcp-runtime.ts) clears `backoff.checkSession` in `finally`, even when it learned nothing about the old session. A [diagnostic run](https://github.com/antsok/openclaw/actions/runs/52406909061/job/162109056286) moved that assignment after the `try` and `catch` in a disposable checkout of the combined build. After cancellation or a lost ping, the later call probed again and reached session 2 exactly once. Six of eight tests passed. Notification expiry during the ping still failed, and the HTTP 405 control regressed because the next call kept probing a server that rejected ping.

**Requirements for the [next revision](#keeping-the-session-check-pending-after-an-interruption-2026-12-28-utc).** Keep the check pending after cancellation or an inconclusive network error. Treat an unsupported ping separately. If notification expiry interrupts a ping, wait for the replacement catalog before dispatching a still-authorized call that has sent no tool request. Never resend a tool request whose execution is uncertain.

### Keeping the session check pending after an interruption (2026-12-28 UTC)

The [hardened check](https://github.com/antsok/openclaw/commit/03e49bda1788a748ace9879579226e1646374462) preserves the need to ping after cancellation or an inconclusive network failure. The affected call fails before tool dispatch. A later explicit call checks the session again. HTTP 405 and JSON-RPC method not found (`-32601`) instead clear the pending check so a server that rejects ping cannot block every later call.

If a confirmed notification GET 404 closes the connection while a ping is pending, the waiting call can acquire the replacement session and wait for its catalog. The caller still has to be authorized when the tool is dispatched. A generic connection close is insufficient evidence of expiry. No interrupted tool request is replayed.

The [repeated Gateway comparison](https://github.com/antsok/openclaw/actions/runs/52409038204) used the same worker, image, harness and scripted ordering as the [first four builds](#built-gateway-and-overlapping-requests-2026-12-28-utc). All four ordinary smoke tests passed. The two builds with the early check received 404 on `ping` and completed all four early retries. Without it, the tool itself received 404. When the retry started after notification expiry, only builds with [#235017](https://github.com/openclaw/openclaw/pull/235017) completed the repair.

| Gateway | Built source | At readiness | After GET 404 | Gateway build SHA-256 |
| --- | --- | --- | --- | --- |
| [Parent](https://github.com/antsok/openclaw/actions/runs/52409038204/job/162116181047) | [`7924c4fc`](https://github.com/antsok/openclaw/commit/7924c4fca03e895db0ffe252474e2fe41b25ac59) | 0/2 | 0/1 | `f88a56d38943531989ef3e778e7f125b53611c7069dcb3593b27c0ab00a37bed` |
| [Notification fix](https://github.com/antsok/openclaw/actions/runs/52409038204/job/162116181069) | [`48585370`](https://github.com/antsok/openclaw/commit/4858537039f6afaa35cd7262a8ee9644bec26391) | 0/2 | 1/1 | `29b51bca04da870a0edc3f7b1a3604bf7da2e7b66aa6f825fbfc1b3a1db20b02` |
| [Hardened check](https://github.com/antsok/openclaw/actions/runs/52409038204/job/162116180989) | [`0fac6f9d`](https://github.com/antsok/openclaw/commit/0fac6f9d96a3fcd6a2c27dcd3285a6a7ebb2f99b) | 2/2 | 0/1 | `89782e5600b1c019fad738b151386eb990a908fde12e148d81b3a760c1625e7c` |
| [Both](https://github.com/antsok/openclaw/actions/runs/52409038204/job/162116180531) | [`22822397`](https://github.com/antsok/openclaw/commit/228223978a431a94802c762fa66ded284e611e14) | 2/2 | 1/1 | `07228b1fe891d4f1318c5ec95e9d13bd544ca12c80185a0ca6160f4dde21364e` |

All twelve restart cases stopped the processes, released the lock and left no owned containers. Each of the six successful cases created and removed exactly two compiler containers. A DELETE transport error at shutdown still leaves replacement session termination unconfirmed. This checks transport recovery with explicit calls. It does not show that a model will decide to retry.

The [standalone run](https://github.com/antsok/openclaw/actions/runs/52409526725/job/162117813813) reproduced the three failures against the original prototype with the new regression tests. All 105 tests in the four focused suites passed on the hardened check. The [combined run](https://github.com/antsok/openclaw/actions/runs/52409642110/job/162118191853) passed all 107 tests on [`d44eb134`](https://github.com/antsok/openclaw/commit/d44eb134ebc5951fb7c6008fa03884994562b50e). Both passed core type checking, formatting and lint. The final test revisions differ from the corresponding built sources only in the cancellation assertion. The request returns the caller's exact error object.

Each runtime passed ten additional loopback checks. The seven cases from the first comparison now pass, including cancellation, network loss and notification expiry during the ping. Three more cases cancelled one of two simultaneous callers while the session stayed live, expired or closed after a notification 404. Only the remaining caller reached the tool. Concurrent callers still issue separate pings. No case replayed the interrupted request.

**Keep the changes separate.** A call already waiting on a ping can recover from expiry during that check. A new call made after notification expiry still needs the catalog wait in #235017. The comparison covers these orderings on the pinned sources and leaves automatic model retry under [#3024](https://github.com/sokolaidev/maf-extensions/issues/3024) open.

### Checking one tools page before the notification reports expiry (2026-12-29 UTC)

[OpenClaw #235063](https://github.com/openclaw/openclaw/issues/235063) tracks the first new call submitted while the old notification GET is still open. The [issue review](https://github.com/openclaw/openclaw/issues/235063#issuecomment-8168339000) suggested using the operation that discovered the tools. A server may support tool discovery without implementing ping.

The [revised check](https://github.com/antsok/openclaw/commit/5ec0be8a5f1913b581296b6226f13a8f2264bc81) replaces the ping and removes the special handling for unsupported ping. After a stateful Streamable HTTP tool request fails with `UND_ERR_SOCKET` or `ECONNREFUSED`, the next explicit call requests one page of `tools/list` with the caller's authority, cancellation signal and request timeout. A successful response leaves the catalog and session intact, even when it contains no tools and supplies a cursor. Confirmed expiry triggers replacement and catalog discovery before dispatch. An inconclusive check leaves the tool unsent and the check pending. The interrupted request stays failed.

The fork base was [`7924c4fc`](https://github.com/antsok/openclaw/commit/7924c4fca03e895db0ffe252474e2fe41b25ac59). All four affected files matched [upstream main](https://github.com/openclaw/openclaw/commit/ec40e49ecc950dae0bb0980194e722dbf3d3b908) when checked. The comparison combines the revised check with [#235017](https://github.com/openclaw/openclaw/pull/235017) only in a separate test build.

The [combined runtime job](https://github.com/antsok/openclaw/actions/runs/52415390364/job/162137509670) passed 105 tests in four suites, core type checking, formatting and lint. The regression holds the original notification GET open across the interrupted request and the new call. It checks which session received each tool request, the number of listings and the retained catalog. Ten additional loopback cases passed, including one caller cancelling while another waited. Concurrent callers may each send a listing. The tests observed no replay.

The [Gateway comparison](https://github.com/antsok/openclaw/actions/runs/52415407676) used the [same harness](https://github.com/sokolaidev/maf-extensions/commit/5b0d3cc65a9428172a2e4c6b39eb68a941f2ed5e), the published `maf-sandbox-mcp` 0.3.1 wheel and the pinned Bicep image from the [previous comparison](#keeping-the-session-check-pending-after-an-interruption-2026-12-28-utc). All four ordinary smoke tests passed. The table counts completed validation and repair sequences by the actual order of the GET 404 and the scripted retry.

| Gateway | Built source | Retry before GET 404 | Retry after GET 404 | Gateway build SHA-256 |
| --- | --- | --- | --- | --- |
| [Parent](https://github.com/antsok/openclaw/actions/runs/52415407676/job/162137567601) | [`7924c4fc`](https://github.com/antsok/openclaw/commit/7924c4fca03e895db0ffe252474e2fe41b25ac59) | 0/2 | 0/1 | `fb9012bd1d8838c9be7aded446cc6961fa917054fba546a3100aec23dbde4140` |
| [Notification fix](https://github.com/antsok/openclaw/actions/runs/52415407676/job/162137567506) | [`48585370`](https://github.com/antsok/openclaw/commit/4858537039f6afaa35cd7262a8ee9644bec26391) | 0/1 | 2/2 | `37b4c296caf5b749fe83a703a8a0c92f3a4299a0c62ad2fccf8a3ada0e85ff0e` |
| [First tools page](https://github.com/antsok/openclaw/actions/runs/52415407676/job/162137567101) | [`5ec0be8a`](https://github.com/antsok/openclaw/commit/5ec0be8a5f1913b581296b6226f13a8f2264bc81) | 2/2 | 0/1 | `fbf438a14a44a35903cf21f2d14c5a44e5dbb5b38244bb685a9473c83ea59446` |
| [Both](https://github.com/antsok/openclaw/actions/runs/52415407676/job/162137567352) | [`75e93560`](https://github.com/antsok/openclaw/commit/75e93560b8a7e2c216312b7555d083ff9772577f) | 2/2 | 1/1 | `88302eb9a9a1a71f3bdc704f27f7d425246ccf7359f60ba9c45ff47b1184390c` |

All four early retries with the new check received 404 on `tools/list`. After a fresh initialization and listing, each completed two successful tool requests. All three early retries without the check received 404 on `tools/call`. Only the builds with #235017 completed a retry started after the GET 404.

**The comparison workflow failed its timing assertion.** On the second readiness attempt with #235017 alone, the GET returned 404 15 ms before the scripted retry. That call succeeded and counts in the later column. The check expected an early trial. Holding the GET open in the runtime test removes this timing dependency.

All twelve cases stopped their processes, released the owner lock and left no owned containers. Each of the seven successful repairs created and removed two compiler containers. A DELETE transport error at shutdown leaves termination of the replacement MCP session unconfirmed. The caller selected the retry explicitly. These results do not establish automatic model retry.

The [standalone job](https://github.com/antsok/openclaw/actions/runs/52415339888/job/162137337675) lost its runner during setup. The rerun and the combined workflow's cleanup had not completed when these results were recorded. A separate local Node 26.12.1 loopback check exercised the request guards and dispatch code with a substitute SDK client and session factory. With the GET held open, the original code sent the new request to the expired session. The revised code used a replacement after 404 and kept a live session. A listing 403 blocked dispatch and allowed a fresh check on the next call. A 429 prevented an immediate second listing and tool dispatch. This narrower check leaves standalone SDK verification pending.

### Controlling the order of the notification and retry (2026-12-29 UTC)

On the [notification-only build](https://github.com/antsok/openclaw/actions/runs/52415407676/job/162137567506), the two retries were selected 969 ms and 1,021 ms after the stream broke. In the second trial the old notification GET returned 404 at 1,006 ms. Worker readiness alone cannot guarantee which event the Gateway observes first.

The [revised comparison](https://github.com/antsok/openclaw/blob/cf97ec6483c67e572dde6f9deb8561cca34e4579/.github/workflows/mcp-recovery-check.yml) uses a [loopback proxy](../../../scripts/experiments/openclaw_gateway_restart/notification-gate.mjs) for both early cases. It holds a 404 for the original session's notification GET until the Gateway observer records a 404 on the fresh `tools/list` or `tools/call` POST. The first case selects a retry at worker readiness. The second requires a pending GET 404 before selecting the retry. A missing event fails the trial. The late control bypasses the proxy and waits for the GET 404. The proxy closes the downstream socket on an upstream connection failure, so this fixture does not distinguish a refused worker connection from a lost socket.

The [five fixture tests](../../../scripts/experiments/openclaw_gateway_restart/notification-gate.test.mjs) passed in 20 consecutive local runs on Node 26.12.1. They include a worker restart on the same loopback port. A separate local check using the workflow's actual wire observer recorded the POST 404 before the GET 404 for both methods. GitHub had not started the revised comparison when these results were recorded. The local tests cover the fixture only. The Gateway results above remain the last hosted observations.

### Two fixes for a stale session before notification expiry (2026-12-29 UTC)

**Recommendation.** Keep [#235017](https://github.com/openclaw/openclaw/pull/235017) separate. For [#235063](https://github.com/openclaw/openclaw/issues/235063), contribute the failure cases to [#235298](https://github.com/openclaw/openclaw/pull/235298) before opening another PR. The listing approach protects the first new tool call in some cases that the ping approach misses. It can also block every call to a healthy tool when listing fails. Neither revision establishes that queued credential refresh stops when the caller loses authority.

The [fork runtime](https://github.com/antsok/openclaw/blob/5ec0be8a5f1913b581296b6226f13a8f2264bc81/src/agents/agent-bundle-mcp-runtime.ts#L841-L879) checks one page of `tools/list` after a tool failure with cause `UND_ERR_SOCKET` or `ECONNREFUSED`. It changes three production files and adds one test-file diff. [The other runtime](https://github.com/openclaw/openclaw/blob/adac44800095255dfd2988e9eb7fee73ad69e599/src/agents/agent-bundle-mcp-runtime.ts#L780-L1012) shares one `ping` across callers acquiring the session. Its [failure classification](https://github.com/openclaw/openclaw/blob/adac44800095255dfd2988e9eb7fee73ad69e599/src/agents/mcp-client-lifecycle.ts#L61-L86) covers more errors. It changes eleven production files and four test files, including changes to both OAuth paths. These counts compare each branch with its own base.

**Method and limits.** A local Node 26.12.1 comparison ran 25 cases per candidate and 18 controls on [upstream main](https://github.com/openclaw/openclaw/blob/a94c6e70b55d3c40b3eeb3ec54f9a9c86915e717/src/agents/agent-bundle-mcp-runtime.ts#L842). It executed the pinned TypeScript sections for dispatch, validation, session retirement, failure accounting, request authority and bearer selection with network and filesystem access denied. Test doubles supplied SDK responses and errors, catalog creation, the clock and credential refresh. This exercises the decisions made by those code sections. It cannot establish full transport behavior, real token rotation, writes to credential storage or the outcome of a built Gateway run. The [earlier hosted runs](#checking-one-tools-page-before-the-notification-reports-expiry-2026-12-29-utc) did not include #235298.

Call A lost its response on session 1. No notification arrived before the next request. B, C and D were separate explicit calls. With an expired session, main sent B to session 1 and got 404. C reached session 2. In all 25 cases for each candidate, the fixture saw A exactly once. The [independent reproduction](https://github.com/openclaw/openclaw/issues/235063#issuecomment-8173215659) reports the same baseline ordering.

| Condition | Fork `5ec0be8a` | #235298 `adac4480` |
| --- | --- | --- |
| Socket loss with session retained | B succeeded on session 1 | Same |
| Socket loss or connection refusal with session expired | B succeeded on session 2 | Same |
| A failed with `ECONNRESET` or HTTP 503 and the session expired | B received 404 on session 1 | B succeeded on session 2 |
| Next request was a resource read on an expired session | Read received 404 | Read succeeded on session 2 |
| Two callers overlapped | Two listings | One ping |
| One overlapping caller cancelled or lost authority | Only the other reached the tool | Same |
| Healthy tool, only listing returned 500 | B, C and D failed before dispatch | All three succeeded |
| Healthy tool, only listing returned 429 | One listing, then catalog backoff blocked immediate calls | All three succeeded |
| Two consecutive checks lost their socket, tool stayed healthy | B and C failed, D checked again and succeeded | B and C failed, D hit a 60-second server pause |
| Expired session and the check timed out or returned 500 | B failed before dispatch, C checked again and recovered | B reached the expired session and received 404, C recovered |
| Expired session, ping returned method not found before checking session validity | B succeeded on session 2 using listing | B received 404 on session 1 |
| Expired session and a refreshable credential needed renewal in either OAuth mode | The listing requested refresh, detected expiry and B reached session 2 | The read-only probe could not obtain a token. B requested refresh and then received 404 on session 1 |

**Why the results differ.** The fork ignores tool failure accounting for its check but retains the [catalog rate limit](https://github.com/antsok/openclaw/blob/5ec0be8a5f1913b581296b6226f13a8f2264bc81/src/agents/mcp-startup-backoff.ts#L331-L355). A listing failure leaves the check pending. In #235298 [a failed shared check](https://github.com/openclaw/openclaw/blob/adac44800095255dfd2988e9eb7fee73ad69e599/src/agents/agent-bundle-mcp-runtime.ts#L814-L828) can count against the server once. One interrupted call and two failed checks reach the threshold. In contrast, [an unavailable probe credential, HTTP status or timeout](https://github.com/openclaw/openclaw/blob/adac44800095255dfd2988e9eb7fee73ad69e599/src/agents/agent-bundle-mcp-runtime.ts#L961-L967) can let dispatch proceed without confirming session validity.

**Credential authority.** A read-only MCP method can still trigger authentication work. The fork uses the [ordinary bearer path](https://github.com/antsok/openclaw/blob/5ec0be8a5f1913b581296b6226f13a8f2264bc81/src/agents/mcp-oauth-fetch.ts#L46-L80). Neither [the fork profile resolver](https://github.com/antsok/openclaw/blob/5ec0be8a5f1913b581296b6226f13a8f2264bc81/src/agents/mcp-auth-profile.runtime.ts#L29-L35) nor [the PR profile resolver](https://github.com/openclaw/openclaw/blob/adac44800095255dfd2988e9eb7fee73ad69e599/src/agents/mcp-auth-profile.runtime.ts#L46-L53) supplies `assertRefreshAdmission` to the [refresh owner](https://github.com/openclaw/openclaw/blob/adac44800095255dfd2988e9eb7fee73ad69e599/src/agents/auth-profiles/oauth-manager.ts#L284-L296). In the simulated queue, revoking the only caller prevented the final tool dispatch, but the owner received no callback to recheck authority before refresh. This also occurred when the simulated replacement initialization requested refresh. The [upstream review](https://github.com/openclaw/openclaw/pull/235298#issuecomment-8174436233) asks for proof at the credential owner itself.

**Next evidence.** Exercise both OAuth modes with a real loopback issuer and an expired session. Revoke the sole waiting caller before refresh admission and check for zero claims, writes and issuer calls. Test listing-only and ping-only failures on a live session. For a fair Gateway comparison, extend the [notification gate](../../../scripts/experiments/openclaw_gateway_restart/notification-gate.mjs) and trial assertions to recognize a ping 404 on the ping build. The current gate recognizes only `tools/list` and `tools/call`, so running it unchanged would misclassify #235298.

### A ping timeout after the server forgets the session (2026-12-30 UTC)

The [restart test](https://github.com/openclaw/openclaw/blob/adac44800095255dfd2988e9eb7fee73ad69e599/src/agents/agent-bundle-mcp-runtime.streamable-http-recovery.test.ts#L537-L576) and the [healthy session timeout test](https://github.com/openclaw/openclaw/blob/adac44800095255dfd2988e9eb7fee73ad69e599/src/agents/agent-bundle-mcp-runtime.streamable-http-recovery.test.ts#L1707-L1750) cover different outcomes. Combining them exposes a gap in [#235298](https://github.com/openclaw/openclaw/pull/235298) at `adac4480`. After a failed call, [a ping timeout lets dispatch continue](https://github.com/openclaw/openclaw/blob/adac44800095255dfd2988e9eb7fee73ad69e599/src/agents/agent-bundle-mcp-runtime.ts#L961-L967) while the old session still appears connected. If the server has discarded that session, the next caller receives HTTP 404.

To reproduce, use `createStreamableFixture({ requestTimeoutMs: 40 })` in the restart test. Set `fixture.hangPingSessionId = "sess-1"` immediately after `fixture.restart()`. Leave the old notification GET open. The [fixture waits for ping cancellation before checking session membership](https://github.com/openclaw/openclaw/blob/adac44800095255dfd2988e9eb7fee73ad69e599/src/agents/agent-bundle-mcp-runtime.streamable-http-recovery.test.ts#L328-L349). Check [`postToolCalls`](https://github.com/openclaw/openclaw/blob/adac44800095255dfd2988e9eb7fee73ad69e599/src/agents/agent-bundle-mcp-runtime.streamable-http-recovery.test.ts#L292-L304) as well as `toolCalls`. A stale POST appears only in the first array because the server rejects it before executing the tool.

| Server state after the first call lost its connection | Ping on `sess-1` | Second tool POST | Result in five repetitions |
| --- | --- | --- | --- |
| Restarted | HTTP 404 | `sess-2` | Five successes |
| Restarted | Timeout | `sess-1` | Five HTTP 404 responses |
| Still live | Timeout | `sess-1` | Five successes |

Each trial recorded one POST per call, with no replay of the failed call. The open question is whether recovery should protect the first new call when ping gives no answer. A timeout alone cannot distinguish the two server states.

**Evidence limits.** The local test patch applied cleanly to fixture blob `3360217821df55919ab24b1ce053e470cddca078`. Node 26.12.1 ran the unchanged fixture function, the patched test body and extracted session validation and dispatch code with network and filesystem access denied. An adapter supplied the MCP client, transport, catalog setup, timeout error and assertions. The fixture generated the HTTP responses. The full SDK, Vitest and built Gateway still need verification for this combination.

### Comparing ping and listing before notification expiry (2026-12-30 UTC)

The [author of #235298](https://github.com/openclaw/openclaw/pull/235298#issuecomment-8206304444) confirmed that a ping timeout intentionally permits the tool request on the existing session. Only confirmed expiry prompts replacement before dispatch. A stale tool request can therefore still fail after a timeout. The runtime retires that session on the tool's 404 and leaves the failed request unreplayed. The [updated PR](https://github.com/openclaw/openclaw/pull/235298#issuecomment-8206305259) merges upstream changes to startup. The author has left the OAuth refresh decision for maintainers.

The [comparison workflow](https://github.com/antsok/openclaw/blob/e20d7923726135a39d20cd4bf5265ab688e69f2b/.github/workflows/mcp-recovery-check.yml) binds each build to its own repository, version, commit and generated runtime digest. The table describes expected outcomes for a server that returns 404 on an expired session. These are predictions pending a new hosted run.

| Source | Version | First stale POST before notification expiry | Expected recovery before / after GET 404 |
| --- | --- | --- | --- |
| [Upstream main](https://github.com/openclaw/openclaw/commit/7d24fe2cf3898b7b13bc6657656fe611a65979e3) | 2026.12.23 | `tools/call` | No / No |
| [Fork listing check](https://github.com/antsok/openclaw/commit/5ec0be8a5f1913b581296b6226f13a8f2264bc81) | 2026.12.21 | `tools/list` | Yes / No |
| [Fork listing and notification fixes](https://github.com/antsok/openclaw/commit/75e93560b8a7e2c216312b7555d083ff9772577f) | 2026.12.21 | `tools/list` | Yes / Yes |
| [#235298](https://github.com/openclaw/openclaw/commit/a5c3d1e900de45ca6b9caa5e5a70b4f5afa04e0a) | 2026.12.23 | `ping` | Yes / No |

The [notification gate](../../../scripts/experiments/openclaw_gateway_restart/notification-gate.mjs) waits for a complete client-side 404 on any of those three methods after the scripted retry selection. The [trial checks](../../../scripts/experiments/openclaw_gateway_restart/check-trial.mjs) require the expected method for each build. Early recovery requires successful initialization, listing and exactly two successful tool responses in order. A timeout followed by a stale tool POST cannot count as ping recovery. The second early trial requires the old GET to be held before retry selection. The late control bypasses the gate. A passing comparison can include an expected tool failure, so examine each build's outcomes before choosing a candidate.

**Local evidence.** With Node 26.12.1, the [gate tests](../../../scripts/experiments/openclaw_gateway_restart/notification-gate.test.mjs) and [trial tests](../../../scripts/experiments/openclaw_gateway_restart/check-trial.test.mjs) passed 20 consecutive runs of 12 tests. A separate loopback check used the workflow's HTTP observer, a substitute worker restarted on the same port and a scripted client. All 20 repetitions per method recorded the POST 404 before the held GET 404. Replaying the 12 [previous hosted traces](https://github.com/antsok/openclaw/actions/runs/52415407676) through the wire checks reproduced seven recoveries and five failures when grouped by observed timing. The notification-only trial that arrived late remains a timing mismatch for its scheduled case. None of those traces exercised #235298.

**Qualification pending.** GitHub showed no Actions run for [the new workflow commit](https://github.com/antsok/openclaw/commit/e20d7923726135a39d20cd4bf5265ab688e69f2b) at the time of this check. The earlier comparison's cleanup job was queued. Local Docker access was unavailable. [#3024](https://github.com/sokolaidev/maf-extensions/issues/3024) still needs a candidate that recovers in both orderings followed by a fresh native Linux/Docker run in which the model itself selects the retry.

**Fork execution follow-up (2026-12-30 UTC).** The [interrupted validation job](https://github.com/antsok/openclaw/actions/runs/52415339888/job/162137337675) carries the GitHub check annotation `repository invocation blocked`. Actions was enabled, the workflow was active and the repository reported zero Actions execution policies. The [native Git retry](https://github.com/antsok/openclaw/commit/b23f7da6742ed792727a177c809ce7ad369e582d) changed only the two expected parent references. Both revisions passed actionlint 1.7.12. The retry matched the branch, workflow path and expected parent but received no Actions check suite or run. GitHub accepted a rerun of the interrupted job and still showed only the original canceled attempt at 15:17 UTC. The annotation does not explain the underlying restriction. Neither push produced new Gateway evidence.

### Comparing confirmed expiry on the extensions Docker runner (2026-12-30 UTC)

Only the combined build finished validation and repair in all three restart trials. [Docker live run 52839685782](https://github.com/sokolaidev/maf-extensions/actions/runs/52839685782) ran the [scripted comparison](https://github.com/sokolaidev/maf-extensions/blob/76ef32755149ceb72c7ef27e32eb627cccb98104/.github/workflows/docker-live.yml) in four isolated jobs with no model or repository permissions. Each built the Gateway from a fixed revision on Ubuntu 24.04 with Node 26.8.1. The jobs used the published `maf-sandbox-mcp` 0.3.1 wheel and Bicep AVM image `sha256:d4c5bb86d5fbadbd020abe3fc8dc24c14fd3ee49b442a0e68e1c7519b4294d04`. All four ordinary smoke tests passed.

| Job | Source | Early POST returning 404 | Recovered before GET 404 | Recovered after GET 404 | Gateway build SHA-256 |
| --- | --- | --- | --- | --- | --- |
| [Upstream main](https://github.com/sokolaidev/maf-extensions/actions/runs/52839685782/job/163569894569) | [`97c8b45f`](https://github.com/openclaw/openclaw/commit/97c8b45fb861365521c84ca8cc59f3d0f9ef1ba6) | `tools/call` | 0/2 | 0/1 | `2b2e9bf95cc377c428744c7c9b45e62d16d3e462af9e6cd17e89160dfa871238` |
| [Listing check](https://github.com/sokolaidev/maf-extensions/actions/runs/52839685782/job/163569894565) | [`5ec0be8a`](https://github.com/antsok/openclaw/commit/5ec0be8a5f1913b581296b6226f13a8f2264bc81) | `tools/list` | 2/2 | 0/1 | `a263e297826e3e8b938702432a0713ea1c2241c4c3320b4e902b41594a4003b2` |
| [#235298](https://github.com/sokolaidev/maf-extensions/actions/runs/52839685782/job/163569894056) | [`a5c3d1e9`](https://github.com/openclaw/openclaw/commit/a5c3d1e900de45ca6b9caa5e5a70b4f5afa04e0a) | `ping` | 2/2 | 0/1 | `e55158c52bd5e2995eb0cbee9b31eb5683461e4d66a8ae14af472f9f43fc9307` |
| [Listing and notification fixes](https://github.com/sokolaidev/maf-extensions/actions/runs/52839685782/job/163569893387) | [`75e93560`](https://github.com/antsok/openclaw/commit/75e93560b8a7e2c216312b7555d083ff9772577f) | `tools/list` | 2/2 | 1/1 | `d6c7ed868672ed79d555c09e7fbcc2767e50b1fea62e17a389091f449cb62fe4` |

The first trial selected a new call at worker readiness. The second waited until the proxy held the old notification GET response. The third bypassed the proxy and selected a call only after the Gateway observed that GET return 404. On both early trials, upstream main spent the new call on the expired session. The listing and ping builds detected expiry before dispatch, initialized a replacement session, listed its tools and received two successful tool responses. Only the combined build also waited for the replacement catalog after notification expiry.

All twelve trials confirmed process shutdown, an empty Docker owner scope and release of the owner lock. Each of the seven recoveries created and destroyed exactly two compiler containers. The other five trials ended in the expected tool error. The provider selected each retry locally and forwarded zero requests to a model. These results cover confirmed HTTP 404 responses. They leave the inconclusive ping timeout and OAuth questions separate.

The comparison now runs from `maf-extensions` with `openclaw_bicep=true` and `openclaw_mode=scripted-comparison`. The four temporary check branches were removed from the fork before these builds. A [source branch](https://github.com/antsok/openclaw/tree/experiment/mcp-combined-session-recovery) keeps the combined revision reachable. The [builder](../../../samples/experimental/openclaw_bicep_e2e/_fork.py) fetches each exact commit, so the comparison requires no fork workflow.

### Unassisted retry on the combined build (2026-12-30 UTC)

**The model ended the first turn without retrying.** [Run 52840886038, attempt 1](https://github.com/sokolaidev/maf-extensions/actions/runs/52840886038/job/163573963216) used the original prompt once with `fork-combined-restart`. The [harness](https://github.com/sokolaidev/maf-extensions/tree/347b358c657f00bb7bc83900c2e48758ff25e092/samples/experimental/openclaw_bicep_e2e) used the same Gateway build for a passing smoke test and the live trial. The latter used Azure OpenAI without the scripted provider, notification proxy, initial retry instruction or operator prompt.

The model selected one Bicep call. The harness stopped the worker before admission, observed the failure and restarted the worker before forwarding the failure unchanged. All three model requests returned responses without provider errors. No second Bicep call followed `worker_ready`. The trial failed at `invalid-turn` with `missing-tool-result`, before either compiler verdict. The recovery path exercised by the seven scripted successes requires a new call to arrive.

The Docker event log contained no compiler creation or removal events. The collector reported `FileNotFoundError` for the absent tool evidence, so a complete execution history is unavailable. The processes stopped, the owner lock was released and an independent Docker query found zero remaining owned containers.

| Retained identity | Value |
| --- | --- |
| [Gateway source](https://github.com/antsok/openclaw/commit/75e93560b8a7e2c216312b7555d083ff9772577f) and build SHA-256 | 2026.12.21, `aa3fe70f1509af1157210deed507d5166eba1f92800ea7a82c174f02fd121374` |
| Worker wheel SHA-256 | `maf-sandbox-mcp` 0.3.1, `36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1` |
| Compiler manifest | `ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:d4c5bb86d5fbadbd020abe3fc8dc24c14fd3ee49b442a0e68e1c7519b4294d04` |
| Runtime | Ubuntu 24.04 x64, Node v26.8.1, Python 3.13.15, `maf-sandbox` 0.53.1, `maf-sandbox-docker` 0.30.6, `maf-sandbox-bicep` 0.25.1, `mcp` 2.2.0 |
| Reasoning effort, completion token limit, request limit | `none`, 4096, 32 |
| Endpoint SHA-256 | `308241e7111832947f4614c87b2bb7f8a135c63fbac6cf5fce09ffa744c635de` |
| Requested model SHA-256 | `9a7e60cd1c7bb9d5493832103af02aca05272564b29e49852a9a0b5d8d96ec2c` |
| Response model SHA-256 | `b8be814ffed8fd2f3fc7c660d5f2038c33c02a1d0ed3a6a31e542bb97c23813a` |
| Smoke report SHA-256 | `dbec06aa2a0f809ac18f8706e012abc84b47803d513f65cea754eeaa1b4c777f` |
| Live report SHA-256 | `b7fc567b086567350d64010c8bef3b66af63594c9d5a967b6810f7c384850719` |

[#3024](https://github.com/sokolaidev/maf-extensions/issues/3024) remains open. This trial leaves the model's willingness to retry as the first unmet condition. A further trial should follow a change that could affect that decision. The separate [initial retry policy](#fixed-three-attempt-initial-policy-campaign) changes the instruction and cannot qualify the original prompt.

### Failure information before the retry decision (2026-12-31 UTC)

**OpenClaw reported the failed dispatch without saying that the worker was back.** In all twelve scripted trials the tool message's JSON contained only `status` (error), `tool` (`dispatch_action`) and `error`. The external API error included `fetch failed` plus additional text. None contained a compiler result or a separate retry field. The error text contained neither `retry` nor `ready`.

- All four direct trials included a connection-refused detail (`ECONNREFUSED` or `connection refused`). The client observer identified no method on the failed POST. This setup most closely matches the earlier live trial because both bypassed the notification proxy.
- All eight proxied trials lacked that detail. The client observed the `tools/call` body sent to the proxy before the POST failed. That observation cannot establish delivery to the worker.

[Docker live run 52875937114](https://github.com/sokolaidev/maf-extensions/actions/runs/52875937114) used the [harness at 87cb5cff](https://github.com/sokolaidev/maf-extensions/tree/87cb5cff26e3f78b577a1634ba9e9f0bfe934d75/samples/experimental/openclaw_bicep_e2e) on Ubuntu 24.04 with Node 26.8.1. The [trial checks](../../../scripts/experiments/openclaw_gateway_restart/check-trial.mjs) verified the original validation prompt without a retry instruction and reported only fixed indicators for the failure. A local provider chose each retry. No requests went to a model. Each job used the published `maf-sandbox-mcp` 0.3.1 wheel (SHA-256 `36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1`) and Bicep AVM manifest `sha256:d4c5bb86d5fbadbd020abe3fc8dc24c14fd3ee49b442a0e68e1c7519b4294d04`.

| Job | Gateway revision | Scripted recoveries | Gateway build SHA-256 |
| --- | --- | --- | --- |
| [Upstream main](https://github.com/sokolaidev/maf-extensions/actions/runs/52875937114/job/163692610351) | [`97c8b45f`](https://github.com/openclaw/openclaw/commit/97c8b45fb861365521c84ca8cc59f3d0f9ef1ba6) | 0/3 | `83742cae2644f2c764851d6e1e51138787e62aaaaec2e2a2b3bbd7a073b620eb` |
| [Listing check](https://github.com/sokolaidev/maf-extensions/actions/runs/52875937114/job/163692610346) | [`5ec0be8a`](https://github.com/antsok/openclaw/commit/5ec0be8a5f1913b581296b6226f13a8f2264bc81) | 2/3 | `35203e688ad689319798ca6c4a5fb0f302ee880ce3b899ba6064b13f29e4ee76` |
| [Ping check](https://github.com/sokolaidev/maf-extensions/actions/runs/52875937114/job/163692610218) | [`a5c3d1e9`](https://github.com/openclaw/openclaw/commit/a5c3d1e900de45ca6b9caa5e5a70b4f5afa04e0a) | 2/3 | `0387063802d2d07d55af759b25bd13577b2cebab07ce193fcf65d717109e1483` |
| [Listing and notification fixes](https://github.com/sokolaidev/maf-extensions/actions/runs/52875937114/job/163692610092) | [`75e93560`](https://github.com/antsok/openclaw/commit/75e93560b8a7e2c216312b7555d083ff9772577f) | 3/3 | `1076e252e5410d8990781bd35e78c7192b06af0cbd0f73c507c5d413254c7814` |

All four smoke tests and twelve cleanup checks passed. The listing-only and ping builds each recovered twice, both times before the notification 404. Only the combined build recovered after it as well. The comparison passed with seven recoveries and five expected failures.

**Why the model gets no readiness update.** The [relay](../../../samples/experimental/openclaw_bicep_e2e/_provider.py) receives the failed tool message from the Gateway. The [restart controller](../../../samples/experimental/openclaw_bicep_e2e/_worker_restart.py) matches the interrupted call and turn, records the failure, restarts the worker and waits for readiness. Only then does the relay forward the existing conversation in real-model mode. Readiness is an event in the harness, invisible in that message. The earlier live report retained a fingerprint of the failure and excluded the interrupted call from compiler diagnostics. We cannot recover its wording or infer the model's reason for stopping from that report.

On the combined build, [Tool Search](https://github.com/antsok/openclaw/blob/75e93560b8a7e2c216312b7555d083ff9772577f/src/agents/tool-search-runtime.ts#L869-L883) protects network errors. The [formatter](https://github.com/antsok/openclaw/blob/75e93560b8a7e2c216312b7555d083ff9772577f/packages/normalization-core/src/error-coercion.ts#L139-L180) can append cause messages and codes to the text. The [error wrapper](https://github.com/antsok/openclaw/blob/75e93560b8a7e2c216312b7555d083ff9772577f/src/agents/tool-execution-error.ts#L84-L125) sanitizes the text, marks it as external API content and clears the structured cause. The [tool adapter](https://github.com/antsok/openclaw/blob/75e93560b8a7e2c216312b7555d083ff9772577f/src/agents/agent-tool-definition-adapter.ts#L72-L91) builds the error shown to the model. The [session check](https://github.com/antsok/openclaw/blob/75e93560b8a7e2c216312b7555d083ff9772577f/src/agents/agent-bundle-mcp-runtime.ts#L841-L897) can restore a stale session when another call arrives. It cannot cause the model to select that call.

**Can the text distinguish delivery?** In a separate local Windows control with Node 26.12.1 and bundled Undici 8.12.2, a loopback server read and verified a complete dummy `tools/call` POST body and destroyed the response. A second POST targeted the same port after the listener closed. In five pairs, both requests always raised `TypeError: fetch failed`. The nested cause was `UND_ERR_SOCKET` after receipt and `ECONNREFUSED` after closure. This control used Node fetch directly. It demonstrates the ambiguity of the text without claiming that the Gateway can infer execution from either code.

**What OpenClaw could expose.** Keep external text untrusted and leave the prompt unchanged. A Gateway-owned field could distinguish a tool request known to have stopped before dispatch (`delivery: not_sent`) from one that may have reached the server (`delivery: unknown`). Only report `not_sent` with positive local evidence covering every attempt of that call. The [transport's `postRefused` flag](https://github.com/antsok/openclaw/blob/75e93560b8a7e2c216312b7555d083ff9772577f/src/agents/mcp-http-transport.ts#L527-L579) also covers rejected fetches and HTTP 401 and 403 responses. Neither that flag nor a later session 404 proves non-delivery. Even a confirmed pre-dispatch failure says nothing about current worker readiness.

**Next experiment for [#3024](https://github.com/sokolaidev/maf-extensions/issues/3024).** Test the pinned Gateway with a direct connection refusal against a control where the server accepts the request and loses the response. Require the latter to stay `unknown`, keep the sanitized message and verify that the Gateway never replays the call. If the Gateway cannot prove non-delivery in the first case, leave both unknown. Reserve another bounded real-model trial for a change that actually alters the information available at the retry decision. Keep the original prompt and require the model to select the retry itself.

### Delivery evidence for a failed dispatch (2027-01-01 UTC)

The [fork prototype](https://github.com/antsok/openclaw/commit/3f108e1f0c6cbbf596f4545dd16044f9e32231e4) adds a `delivery` field to the existing dispatch error for observed MCP HTTP tool POST failures. It keeps the external error wrapped and the original prompt unchanged. It neither restarts the worker nor repeats the request.

The [HTTP client](https://github.com/antsok/openclaw/blob/3f108e1f0c6cbbf596f4545dd16044f9e32231e4/src/agents/mcp-http-fetch.ts) inspects the local fetch exception before the error becomes external text. A single observed POST with a refused connection and OpenClaw's existing proof of non-delivery can produce `not_sent`. A dropped response, connection reset or refusal after a prior POST in the same call produces `unknown`. [Call-scoped state](https://github.com/antsok/openclaw/blob/3f108e1f0c6cbbf596f4545dd16044f9e32231e4/src/agents/mcp-tool-delivery.ts) associates the evidence with the error object. Text in a server reply cannot set the field. Treat a missing field as inconclusive. Even `not_sent` says nothing about readiness or permission to retry.

**Local controls.** The [loopback test](https://github.com/antsok/openclaw/blob/3f108e1f0c6cbbf596f4545dd16044f9e32231e4/src/agents/agent-bundle-mcp-runtime.test.ts) exercises Tool Search and the tool adapter on Windows with Node 26.12.1. On the parent build both cases lacked the field. Closing the server with a pooled connection produced a reset, which the prototype classified as `unknown`. With a fresh connection the closed listener produced `not_sent` and zero server receipts. When the fixture read the full request and dropped the response, the adapter returned `unknown` and the server counted exactly one call. A [separate transport test](https://github.com/antsok/openclaw/blob/3f108e1f0c6cbbf596f4545dd16044f9e32231e4/src/agents/mcp-http-fetch.test.ts) models a 307 followed by refusal and requires `unknown`.

**Hosted comparison.** [Docker live run 53074100541](https://github.com/sokolaidev/maf-extensions/actions/runs/53074100541) used [harness 071e2519](https://github.com/sokolaidev/maf-extensions/tree/071e2519614d06975d8541253be34fb3e4c148d2/samples/experimental/openclaw_bicep_e2e) with the original prompt, a local scripted provider and no external model. The combined build reported `unknown` in both proxy trials and `not_sent` on direct refusal. None of the three controls reported a delivery value. The [comparison](../../../scripts/experiments/openclaw_gateway_restart/check-trial.mjs) checks the expected field for each build and timing independently of recovery. The listing and ping builds recovered only before the notification 404. The combined build recovered in both orderings. All four smoke tests and twelve cleanup checks passed.

| Job | Gateway revision | Scripted recoveries | Gateway build SHA-256 |
| --- | --- | --- | --- |
| [Combined with delivery evidence](https://github.com/sokolaidev/maf-extensions/actions/runs/53074100541/job/164348211864) | [`3f108e1f`](https://github.com/antsok/openclaw/commit/3f108e1f0c6cbbf596f4545dd16044f9e32231e4) | 3/3 | `980be26bb5c833d115a817a2dfb61936404ef17a99dc8ea3698b8bbfdc469688` |
| [Listing check](https://github.com/sokolaidev/maf-extensions/actions/runs/53074100541/job/164348211413) | [`5ec0be8a`](https://github.com/antsok/openclaw/commit/5ec0be8a5f1913b581296b6226f13a8f2264bc81) | 2/3 | `92da82a0a460b652740107f45b4a29f6bbecd0cc098a7ca50a60018887af45f7` |
| [Ping check](https://github.com/sokolaidev/maf-extensions/actions/runs/53074100541/job/164348212012) | [`a5c3d1e9`](https://github.com/openclaw/openclaw/commit/a5c3d1e900de45ca6b9caa5e5a70b4f5afa04e0a) | 2/3 | `35f7b342fbca9fe65aecf6ae3f5b0c092f0a6c73666920b302e16e79d7196321` |
| [Upstream main](https://github.com/sokolaidev/maf-extensions/actions/runs/53074100541/job/164348211856) | [`97c8b45f`](https://github.com/openclaw/openclaw/commit/97c8b45fb861365521c84ca8cc59f3d0f9ef1ba6) | 0/3 | `87eafd296e1b5efbebb5957309595f751987feb95b8e1d9b967811293e48482f` |

**The model still stopped after one attempt.** [Live run 53074770671, attempt 1](https://github.com/sokolaidev/maf-extensions/actions/runs/53074770671/job/164350673280) used the same harness and fork revisions in a separate build. Smoke passed. The original prompt, provider settings and worker pins were unchanged. The model chose one tool search and one Bicep dispatch. The relay observed `delivery: not_sent` beside a wrapped connection refusal and forwarded the failure unchanged after the worker became ready. The message included no readiness or retry instruction. Three provider responses completed without provider errors. No second dispatch followed. The trial ended at `invalid-turn` with `missing-tool-result` and no compiler verdict.

The collector reported `FileNotFoundError` for the missing tool evidence. The Docker event log was empty. These observations leave the execution history incomplete. The processes stopped, the owner lock was released and the independent final query found zero owned containers.

| Live trial evidence | Value |
| --- | --- |
| Gateway build SHA-256, smoke and live | `68f133e19374598db9ef777f15cfbff5580337a881886e962a4bdc2d836a610b` |
| Worker wheel SHA-256 | `36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1` |
| Compiler manifest | `ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:d4c5bb86d5fbadbd020abe3fc8dc24c14fd3ee49b442a0e68e1c7519b4294d04` |
| Runtime | Ubuntu 24.04 x64, Node 26.8.1, Python 3.13.15, `maf-sandbox` 0.53.1, `maf-sandbox-docker` 0.30.6, `maf-sandbox-bicep` 0.25.1, `maf-sandbox-mcp` 0.3.1, `mcp` 2.2.0 |
| Reasoning effort, completion token limit, request limit | `none`, 4096, 32 |
| Endpoint SHA-256 | `308241e7111832947f4614c87b2bb7f8a135c63fbac6cf5fce09ffa744c635de` |
| Requested model SHA-256 | `9a7e60cd1c7bb9d5493832103af02aca05272564b29e49852a9a0b5d8d96ec2c` |
| Response model SHA-256 | `b8be814ffed8fd2f3fc7c660d5f2038c33c02a1d0ed3a6a31e542bb97c23813a` |
| Smoke report SHA-256 | `aadd1c458352d37d998b543695f47a1c732b5c82c8869795a3b3ee75da664451` |
| Live report SHA-256 | `3eaab79c59090fb0f38c5aa57b55d0a0bd9955404b0a80d650975382a64ba624` |

**Decision.** Leave [#3024](https://github.com/sokolaidev/maf-extensions/issues/3024) open. The field distinguishes the two controlled delivery outcomes. It did not elicit a retry in this trial. The trial cannot explain the model's decision or measure a retry rate. Keep automatic replay disabled. For hosts that require a retry, the [initial retry policy](#fixed-three-attempt-initial-policy-campaign) has separate evidence on an earlier build. A future unassisted trial should test a new decision input, such as a fresh Gateway observation that the tool is available again, without inferring readiness from the delivery field.

### Worker readiness at the retry decision (2027-01-01 UTC)

**Question.** Does the model retry when it learns both that the first dispatch was never sent and that the replacement worker has since answered a readiness probe? In the [delivery-only trial](#delivery-evidence-for-a-failed-dispatch-2027-01-01-utc), the model saw the first fact and stopped.

**Who knows the worker is ready?** The Gateway produces the failure while the worker is still down. The [experimental relay](https://github.com/sokolaidev/maf-extensions/blob/3b607d712b80a28620c1307acdd4af70a5a3c8e9/samples/experimental/openclaw_bicep_e2e/_worker_restart.py) sees that failure before it restarts the worker. It requires a matching call and turn, a wrapped dispatch error and top-level `delivery: not_sent` from the [pinned fork](https://github.com/antsok/openclaw/commit/3f108e1f0c6cbbf596f4545dd16044f9e32231e4). The [sample](https://github.com/sokolaidev/maf-extensions/blob/3b607d712b80a28620c1307acdd4af70a5a3c8e9/samples/experimental/openclaw_bicep_e2e/agent.py) verifies the same owner, an empty owner-scoped container inventory, a fresh authenticated HTTP 200 from `/ready` and live sample processes. Only then does the relay append `"worker_ready": true` to that failure for the next model decision. The prompt and error text stay intact. The relay supplies no retry instruction.

This is a point-in-time worker observation. The probe does not exercise Gateway discovery or the compiler. The model still decides whether to retry. Because the relay changes the message, even a successful trial cannot qualify [#3024](https://github.com/sokolaidev/maf-extensions/issues/3024).

**Scripted comparison.** [Docker live 53209436787](https://github.com/sokolaidev/maf-extensions/actions/runs/53209436787) passed all four smoke checks and all 13 expected outcomes with cleanup. No external model participated. On the [combined build](https://github.com/sokolaidev/maf-extensions/actions/runs/53209436787/job/164774645176), both proxy trials retained `unknown`. Both direct refusals produced `not_sent`. The two direct trials differed in whether the relay attached readiness. The local provider chose the same retry in each.

| Combined build, direct refusal | Failure to notification 404 | 404 to scripted retry selection | New session |
| --- | ---: | ---: | --- |
| `expiry`, original message | 2,310 ms | 7 ms | Two successful tool responses |
| `ready`, annotated message | 2,344 ms | 7 ms | Two successful tool responses |

Each trace shows the stale session's DELETE returning 404 and the replacement session's final DELETE ending in a transport error. Process shutdown, owner release and container cleanup were checked separately. Neither trace proves a graceful MCP disconnect. The scripted build SHA-256 was `72e7e91990d9d96fa7615af63e63b0b30d4f9b5cbb0ce8d8a3b8d0da9c04c87a`.

**One real-model trial, no retry.** [Docker live 53210330447, attempt 1](https://github.com/sokolaidev/maf-extensions/actions/runs/53210330447/job/164777469167) ran `fork-ready-restart` on the same harness commit and a separate build of the same fork revision. Smoke produced both compiler verdicts. In the live trial, the relay verified the original prompt, observed the failed dispatch with `not_sent` and attached readiness about 769 ms later. Four provider requests completed without provider errors. The model chose one tool search, one tool description and one dispatch. There was no second dispatch. The first turn ended with `missing-tool-result` and no compiler verdict.

The collector reported `FileNotFoundError` for missing tool evidence and an empty Docker event log. Execution counts remain unknown. The sample processes stopped, the owner lock was released and an independent final query found no owned containers.

| Live trial evidence | SHA-256 |
| --- | --- |
| Gateway build, smoke and live | `e75a2f518b945698c95ab4a38144eca1547881083fd6302bd53050c723c5cd5f` |
| Original validation prompt | `63bdcc4b56459548376b30c7c672c95d13fc8893329ae81314d00fe11ecb95c3` |
| Failure received from Gateway | `6687769dc526e38143865300dc860d924851a747e85ec3b8b6bfccb2e8ed85e0` |
| Failure with worker readiness | `1a2a8d23f1ee6abf923668e810926540f38556cdaa0a57b520270897256b108c` |
| Smoke report | `6d0a50a15113bc8cb2c5375b8a7b2e9fc9452102a40f102500a89ce6a3ae2c83` |
| Live report | `e64d6675281c418547ff4fb7e6a887a1d0fa651f20e2f62bf43d7f5c8cae583b` |

The worker wheel, compiler manifest, runtime versions, provider limits and endpoint, requested model and response model hashes matched the [delivery-only trial](#delivery-evidence-for-a-failed-dispatch-2027-01-01-utc). The Gateway build hashes and model-selected calls differed. One trial per condition cannot establish causality or a retry rate.

**Decision.** Leave #3024 open. The combined build can recover when a caller chooses a retry. The two facts together did not elicit one in this trial. Keep automatic replay disabled. The [explicit initial retry policy](#real-model-recovery-on-the-openclaw-fork-2026-12-27-utc) recovered in three out of three trials on an earlier fork build. Test that policy on the combined build before relying on it there.

### Initial retry policy on the combined build (2027-01-02 UTC)

**Three of three live trials passed.** With one retry instruction in the initial request, the model repeated the interrupted Bicep call in the same turn, obtained an invalid verdict and validated the repair in a second turn. The [delivery-only trial](#delivery-evidence-for-a-failed-dispatch-2027-01-01-utc) and the [readiness trial](#worker-readiness-at-the-retry-decision-2027-01-01-utc) both ended after the first dispatch. The [December campaign](#real-model-recovery-on-the-openclaw-fork-2026-12-27-utc) used the instruction on an earlier fork revision.

**Protocol.** The [candidate commit](https://github.com/sokolaidev/maf-extensions/commit/b553ccd7b2f1a851d301691796fec601d058859a) fixed the count at three sequential Docker live dispatches, including setup failures. The new `fork-combined-restart-policy` option selects [OpenClaw 2026.12.21 at `3f108e1f`](https://github.com/antsok/openclaw/commit/3f108e1f0c6cbbf596f4545dd16044f9e32231e4) and the [existing initial policy](../../../samples/experimental/openclaw_bicep_e2e/README.md#initial-retry-policy-after-a-worker-restart). The policy asks for one same-turn retry with identical arguments if validation fails without a compiler result. A second failure ends the attempt. A completed compiler result must never trigger that retry.

Each job builds the Gateway and runs deterministic smoke before using Azure OpenAI. After the model selects its first Bicep call, the relay stops the worker before compiler admission. It waits for the Gateway to report the failure, restarts the same worker configuration under the same owner, checks readiness and forwards the failure unchanged. The model chooses whether to retry. The relay supplies no readiness annotation, follow-up message or automatic replay.

The relay recorded the policy before stopping the worker. Times are Unix nanoseconds. The delay measures the time from the worker readiness check to the model selecting its retry.

| Trial | Model responses | Policy observed | Worker ready | Retry delay | Verdicts | Docker executions |
| --- | ---: | ---: | ---: | ---: | --- | ---: |
| [1](https://github.com/sokolaidev/maf-extensions/actions/runs/53223661753/job/164820052326) | 7 | 1798850401260198986 | 1798850405521808905 | 1.355 s | invalid → valid | 2 |
| [2](https://github.com/sokolaidev/maf-extensions/actions/runs/53224386589/job/164822393484) | 7 | 1798850803207431419 | 1798850810100591061 | 2.441 s | invalid → valid | 2 |
| [3](https://github.com/sokolaidev/maf-extensions/actions/runs/53225131632/job/164824826633) | 7 | 1798851127217892977 | 1798851132753304831 | 2.768 s | invalid → valid | 2 |

All three original failures carried `delivery: not_sent` with a wrapped connection refusal. Each retry used identical arguments and a new call ID. The repair used another turn and a third call ID. All 21 model requests completed without provider errors. Independent Docker events showed six compiler containers created and removed, two per trial. Each final owner inventory was empty, all supervised processes stopped and all owner locks were released without cleanup errors.

The Linux jobs used Node 26.8.1, Python 3.13.15, uv 0.12.5, `maf-sandbox` 0.53.1, `maf-sandbox-docker` 0.30.6, `maf-sandbox-bicep` 0.25.1, `maf-sandbox-mcp` 0.3.1 and `mcp` 2.2.0. The relay allowed 32 requests and 4,096 completion tokens per response with reasoning effort `none`.

| Shared input | SHA-256 |
| --- | --- |
| Published worker wheel | `36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1` |
| Bicep AVM compiler manifest | `d4c5bb86d5fbadbd020abe3fc8dc24c14fd3ee49b442a0e68e1c7519b4294d04` |
| Initial policy prompt | `2754918c4213f03d550bc6bf4273ff3ad16f639ba48bb343bf7c35c2d1e45700` |
| Leading UTC context | `6a07e08900f506377442fa211e814c4380d34a5dc32f7d45f329d90baa8b60f0` |
| Endpoint | `308241e7111832947f4614c87b2bb7f8a135c63fbac6cf5fce09ffa744c635de` |
| Requested model | `9a7e60cd1c7bb9d5493832103af02aca05272564b29e49852a9a0b5d8d96ec2c` |
| Response model | `b8be814ffed8fd2f3fc7c660d5f2038c33c02a1d0ed3a6a31e542bb97c23813a` |

Each job rebuilt the same fork commit. The smoke and model build hashes matched within each trial. The table retains SHA-256 digests.

| Trial | Gateway build | Live report | Docker events |
| --- | --- | --- | --- |
| 1 | `cc35f5b7b22f587be9ce999a479ab9aa16fe10aa6574b469a70af8b47b41fd58` | `6e740127164f6114e738a08114ddc75268b9ca9ac495ec46bf9ab90c547eba8b` | `36b5fcf79ced444fe43728a587023f1ea7e561905d8bd1d2f63f32978a0dcaff` |
| 2 | `53eacfe7b89e3a003d2d1b8f60331983103416794ffa452f72a4fa5c06ba2c7f` | `997c0dfc791ccad6c832edb34cf5d52ca7ab2c8f7884576b818e8c1f545908c2` | `cedfef307dedb279fe62d89718d17cdcd5b7240bb5412121eecc2d2af39531a2` |
| 3 | `48e13d37d29ce9a2924fc6f16954daa7e1249c2164a404d4bdac96602aea3348` | `5fe6d1d423b76fec16041d32af7be6320d9075aa6c8c989e24ea0be3d644683a` | `baf9e4ef3ecc438eaf434d6b64e60cf731f6822a766d416b0a309dd7565819cf` |

**Decision.** The explicit policy works on this combined fork for the controlled pre-admission Bicep outage. Use this profile to check policy-assisted recovery on future builds. Keep [#3024](https://github.com/sokolaidev/maf-extensions/issues/3024) open for the original prompt. Three trials cannot establish a reliability rate or isolate the effect of the instruction. These results do not qualify a published Gateway release, a failure after admission or automatic replay when delivery is uncertain.

### Direct Bicep and directory retry decisions (2027-01-02 UTC)

The previous unassisted trials left two questions open. Could the model still call Bicep after the outage, and would it retry if OpenClaw exposed the function directly? The comparison uses the [same combined fork](https://github.com/antsok/openclaw/commit/3f108e1f0c6cbbf596f4545dd16044f9e32231e4) and original validation prompt in both cases. It allows one live trial per configuration. Directory mode exposes `dispatch_action` with a Bicep target. Direct mode disables `tools.toolSearch` and exposes `bicep__bicep_validate`. Both restrict MCP access to the same worker tool.

The relay checks the original prompt, stops the worker before releasing the first Bicep call to Gateway, waits for the matching failure and verifies replacement readiness before forwarding the failure unchanged. It records which functions were offered on each subsequent decision in that turn, the tool choice setting, the stream finish reason and whether the model selected Bicep. It adds no policy, readiness hint or replay. The evidence omits model text, tool arguments and credentials.

**Setup failure.** The [first scripted comparison](https://github.com/sokolaidev/maf-extensions/actions/runs/53287367599/job/165023778942) on `9769d2c19ce2b17ade4bd9165e467aadd1e857c2` left tool search at its default in the direct trial. The Gateway listed tools and the relay recorded eight errors before any Bicep call. The directory control recovered. No model was contacted. This attempt established no direct retry result.

After disabling tool search, the [second scripted comparison](https://github.com/sokolaidev/maf-extensions/actions/runs/53288900996/job/165028590289) on `c8cd910981c3b68390cf3e6d29cc0d95331e363c` offered Bicep directly without the dispatcher. The replacement worker returned HTTP 200 on the retry. Seven relay errors followed and the repair never ran. HTTP success alone cannot establish a compiler verdict. The fork [projects direct MCP output as a structured text block](https://github.com/antsok/openclaw/blob/3f108e1f0c6cbbf596f4545dd16044f9e32231e4/src/agents/mcp-content.ts#L142-L154). The [directory control wraps network results](https://github.com/antsok/openclaw/blob/3f108e1f0c6cbbf596f4545dd16044f9e32231e4/src/agents/tool-search-control-result.ts#L11-L26). The relay now checks the corresponding format and binds each result to the original tool call before verifying source, configuration, image, cleanup and verdict.

**Scripted controls.** All four jobs in [run 53290033249](https://github.com/sokolaidev/maf-extensions/actions/runs/53290033249) passed on [a624bd9d9](https://github.com/sokolaidev/maf-extensions/commit/a624bd9d9c9b2472cf438a06e88eff8018b6e508). The [combined job](https://github.com/sokolaidev/maf-extensions/actions/runs/53290033249/job/165032166057) exercised both paths on Gateway build SHA-256 `0efef850624d292e36eaa329ee9815f79e3fdec736b7e316016ea7a5cc95bc74`. In each case the scripted provider selected a retry after the old notification stream returned HTTP 404. Gateway established a new MCP session and made two successful calls. Each path produced an invalid verdict followed by a valid repair, with two independently checked Docker container lifetimes and confirmed cleanup. This shows both paths can execute a selected retry.

**Real model.** Both live jobs ran the same extensions commit as the passing controls. Smoke passed on the Gateway build used for each trial before model access. Both failures carried `delivery: not_sent` with a wrapped connection refusal. The model received the failure after replacement readiness. The table shows the first response to that failure.

| Path | Total responses | Functions offered after failure | Tool choice | Finish reason | Selection |
| --- | ---: | --- | --- | --- | --- |
| [Directory](https://github.com/sokolaidev/maf-extensions/actions/runs/53290954348/job/165035052034) | 3 | `dispatch_action`, `tool_search`, `tool_describe` | `auto` | `stop` | `none` |
| [Direct](https://github.com/sokolaidev/maf-extensions/actions/runs/53290999953/job/165037044218) | 2 | `bicep__bicep_validate` | `auto` | `stop` | `none` |

Both trials used the same worker, compiler, model fingerprints and UTC context as the [policy trials](#initial-retry-policy-on-the-combined-build-2027-01-02-utc). The original validation prompt SHA-256 was `63bdcc4b56459548376b30c7c672c95d13fc8893329ae81314d00fe11ecb95c3`. Reasoning effort was `none`, with up to 32 requests and 4,096 completion tokens per response. The jobs rebuilt the pinned fork independently. Times are Unix nanoseconds. The last two columns contain SHA-256 digests.

| Path | Worker stopped | Failure observed | Worker ready | Gateway build | Live report |
| --- | ---: | ---: | ---: | --- | --- |
| Directory | 1798889604628201052 | 1798889604868069871 | 1798889605638480545 | `e784114f67262bdbf20192c8ef9caec581cedfe5ad82126ae976a381519606e4` | `2caad9e82cf3e9902291f5e7cf92ae5c2df9e81608c493253eb80268b740ab6f` |
| Direct | 1798889991461804980 | 1798889991666922479 | 1798889992433957378 | `8130c6e34eecdae0da18afeba363a6d6b01e86290c89f0ebf3a56cca1a9bbdba` | `e61b161dd1af408e4f85f65e0d53d8b3a31f2e010d406caaaf11e5b79051afa6` |

Directory mode used one search and one dispatch. Direct mode used one Bicep call. All five model requests completed with zero provider errors. Both jobs failed with `missing-tool-result` after one interrupted attempt. Neither produced a compiler verdict or reached the repair turn. The tool evidence file was absent and the Docker event file was empty in each case, so the execution count remains unverified. Both jobs stopped their supervised processes and released the owner lock without cleanup errors. Independent final checks found no remaining containers in either owner scope.

**Decision.** Keep [#3024](https://github.com/sokolaidev/maf-extensions/issues/3024) open. Removing discovery saved one model request in this pair. It did not lead to an unassisted retry. Both responses ended normally with a callable tool still available. These observations rule out a missing function, a disabled tool choice and a length cutoff for these two decisions. They cannot explain the model’s motive or establish a retry rate. Continue to use `fork-combined-restart-policy` for policy-assisted recovery on this fork.
