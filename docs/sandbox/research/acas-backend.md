# ACA Sandboxes research

> Consolidated research record for ACAS host credentials, exec byte capture and method-scoped egress, with a follow-up method qualification on 2026-09-26 and a proposed group-identity declaration model for #1170. The implemented operational contracts live in [`../backends/acas.md`](../backends/acas.md), [`../backends/acas-credentials.md`](../backends/acas-credentials.md), [`../exec-output.md`](../exec-output.md) and [`../network.md`](../network.md). This record keeps the source evidence, measurements and remaining limits without repeating those guides. Statements below withholding method support describe the earlier measurement boundary; the [2026-09-26 qualification](#follow-up-qualification--2026-09-26) led to adoption in [#1520](https://github.com/sokolaidev/maf-extensions/pull/1520). The current [network policy](../backends/acas.md#network-policy) declares the eleven qualified HTTPS tokens and retains the unqualified scheme, port and token limits.

## Conclusions at a glance

- ACAS control-plane credentials are host-owned and selected per request. Acquired wrappers capture a non-secret authority binding; later disposal resolves cleanup authority independently so another replica can clean up after the creator disappears. Credential objects and bearer tokens never enter the guest.
- ACAS exec output loses arbitrary bytes before the SDK decodes it. The implemented solution uses bounded FIFO capture and chunked retrieval through guest execution, preserving exact stdout/stderr while retaining deadlines, cancellation, overflow refusal and cleanup semantics.
- The initial ACAS method measurements left redirects, precedence and plaintext HTTP unqualified. The 2026-09-26 follow-up below qualifies a finite HTTPS token set, exact/wildcard union and policy-safe adapter reuse. CONNECT and arbitrary tokens remain outside that declaration; plaintext HTTP did not reach the recording origins.
- ACAS working-directory preparation preserves existing directories and creates missing directories with guest authority, refusing if that creation fails. The service stat exposes no ownership, so the host-authority file plane — which mints root-owned directories — cannot be bounded by an ownership check and is not used for preparation.
- ACAS remains the reference `MICROVM` backend and the only shipped backend that declares directory listing. It is a remote, billable service: live evidence is separate from offline tests and must be run with disposable groups and explicit cleanup.

## Non-root diagram outputs on Azure

On 2026-12-22, the live tests for [#3588](https://github.com/sokolaidev/maf-extensions/issues/3588) verified the working-directory check from [#3586](https://github.com/sokolaidev/maf-extensions/pull/3586) on ACAS in Sweden Central. The host ran Python 3.13.12 with the [workspace at `0ed79558`](https://github.com/sokolaidev/maf-extensions/tree/0ed79558ab6570d354768482536b89161d50690a), `maf-sandbox-acas` 0.35.0 and `azure-containerapps-sandbox` 1.0.0b3. The [published Wolfi image](https://github.com/sokolaidev/maf-extensions/releases/tag/image-azure-diagrams-v0.1.0) was imported temporarily by digest after verifying the release evidence, provenance, SPDX inventory and completion.

`ghcr.io/sokolaidev/maf-extensions/azure-diagrams@sha256:231616a8577e1a9947571a72022e8e4e97aa34b24536c226d1c989aa54e2e221`

The [opt-in sample tests](../../../samples/experimental/azure_diagrams/README.md#tests) staged the graph and rendered each fixture as UID/GID 10001 in a separate microVM with the image's writable `/maf-sandbox/work`. A separate SDK client observed a deny-default HTTP policy with no allow rules on each acquired sandbox. An HTTPS GET to `mcr.microsoft.com/v2/` from that sandbox returned 403 with `x-deny-reason`. Each call reported disposal, and the independent client confirmed the same sandbox ID returned 404. The host decoded the bounded PNG from storage after disposal. Every file matched the Docker run byte for byte and matched the release's `runtime.json` digest.

| Fixture | Dimensions | Bytes | SHA-256 |
|---|---:|---:|---|
| `web` | 1337 × 667 | 76,182 | `902482aede9fc7ae5ded9202c3367bb6e708f20ee4d8125d4fb5c3b1f43c2880` |
| `nested` | 1527 × 1573 | 139,425 | `26681936006093b83ef6b246e83ef3cbcb868de1eec931625ff5ce5d3cd971e0` |
| `fanout` | 2243 × 1252 | 224,258 | `5230d1ced19b9636d4793e44408a9ba2e006dd0ac2ec2f801dbc9274136f216f` |

The [ACAS permissions tests](../../../packages/maf-sandbox-acas/tests/test_acas_e2e.py) used the same Wolfi digest for `MAF_SANDBOX_ACAS_E2E_NONROOT_IMAGE` and Bicep as the root control with `MAF_SANDBOX_ACAS_E2E_QUALIFY=1`. With a guest-created base under `/tmp`, Wolfi failed the service-owned removal check but returned the exact 12 bytes `input-output` through bounded file reads on cold acquisition and warm reuse. Writes under protected parents and acquisition for deletion or host tools remained refused. The final group inventory contained zero sandboxes. Deletion of the temporary image was confirmed by 404 and a fresh inventory.

This verifies the tested guest, writable bases, HTTPS denial and normal disposal. The [native file read race](../backends/acas.md#native-reads-retain-a-confinement-residual), other network paths and failure recovery outside these cases remain separate concerns.

## SDK 1.0.0b3 and non-root files

On 2026-12-20, [#3592](https://github.com/sokolaidev/maf-extensions/issues/3592) exercised Azure Container Apps Sandboxes in Sweden Central using host Python 3.13.12, `azure-containerapps-sandbox==1.0.0b3` and API `2026-09-01-preview`. The imported controls were the public Bicep image at `sha256:5cbc92f215bec46238ffa5e61f720b9c5a0f414a610d84807f2fef93d2e49f6c` and `python-nonroot:3.13`. The separate egress tests used `mcr.microsoft.com/devcontainers/python:3.13-bookworm` because the Bicep runtime has no `curl`.

### Effective identity

The commands measured `id -u`, `id -g` and `id -G` inside the guest. The SDK's generated operations expose the process settings and directory options missing from the convenience helpers. The adapter continues to use the image default.

| Setting | UID | GID | Groups | Outcome |
|---|---:|---:|---|---|
| Bicep default | 0 | 0 | 0 | Root control |
| Python non-root default | 10001 | 10001 | 10001 | Image user |
| Command user `nobody` on either image | 65534 | 65534 | 65534 | Applied |
| Command user `10001` or `10002` on either image | — | — | — | HTTP 500, user lookup failed in the container's passwd database |
| Container security context on Bicep, user 10001 and group 10002 | 10001 | 10002 | 10002 | Applied |
| Pod security context on Bicep, same user and group plus supplemental group 10003 | 10001 | 10002 | 10002, 10003 | Applied |

Both security contexts requested `runAsNonRoot`. The pod source required top-level CPU and memory even with container resources specified. Omitting them returned HTTP 400 for the plain pod control too. No successful identity request silently retained the root default. The numeric command-user failures were repeatable, so the probe disables retries on these requests. With default retries the sandbox could auto-suspend before the last attempt and return HTTP 409 instead.

### File authority

Guest `stat` measured the following paths. Each row tested creating a sibling, appending to an input and removing that input. Root succeeded throughout. The non-root results below describe the same operations in a separate sandbox.

| Creation method | Owner and group under the non-root image | Mode | UID 10001 |
|---|---|---|---|
| Guest creates the work directory below `/tmp` and a staging directory inside it | 10001:10001 | 0755 | All three succeeded |
| Guest stages the input and produces the artifact | 10001:10001 | 0644 | Writable and removable |
| Native `write_file(create_dirs=True)` inside the work directory or directly below `/` | 0:0 | Parent 0755, file 0644 | All three denied |
| Native `create_directory(create_parents=True, mode=0o751)` | 0:0 | Both new directories 0751 | All three denied |

The explicit mode lets the guest traverse the parent to measure the child. At 0750 the non-root guest could not stat the child. The service honored the requested directory mode without transferring ownership. The root control's guest-created directories and files were 0:0 with modes 0755 and 0644 respectively.

With HTTP egress set to deny by default and no allow rules, both SDK clients staged `input` through guest execution, generated `input-output`, checked the size and streamed back exactly 12 bytes on first use and after reopening the same sandbox. The adapter's root control returned the same bytes through bounded `read_file`. UID 10001 failed the service-owned removal probe and the adapter refused `FILES_OUT` on cold acquisition and warm reuse. With only `EXEC` and `FILES_IN`, guest staging and bounded stdout returned the expected bytes both times. This does not qualify adapter file retrieval for that user. No imported Wolfi diagram image was available, so PNG retrieval remains unverified.

**Recommendation for [#3588](https://github.com/sokolaidev/maf-extensions/issues/3588).** Qualify output collection in the prepared working directory on the actual sandbox, with guest creation, a bounded read and verified cleanup. A failed removal under a root-owned parent predicted the native staging failure but did not predict the guest-owned result. Keep deletion and host-tool checks independent. The [diagram sample](../../../samples/experimental/azure_diagrams/README.md) now uses the same non-root image on Docker and ACAS. These SDK measurements predate the [live diagram qualification](#non-root-diagram-outputs-on-azure).

### Migration checks and reproduction

The SDK's public stat and list methods expose the symlink, directory, target and integer mode fields tracked in [#136](https://github.com/sokolaidev/maf-extensions/issues/136). The adapter checks the models' mapping values before coercion and suppresses the listing callback that supplies an empty list for missing entries. Generated-client tests reject missing or malformed type flags and missing or null listings. The native path race and special-file limits in the [ACAS guide](../backends/acas.md#native-reads-retain-a-confinement-residual) remain. Bounded execution still streams through the shared pipeline because the SDK may buffer HTTP errors. The retry observer still distinguishes an interrupted 429 sleep from a guest deadline. The disabled-state test uses a simulated service response.

All 63 live ACAS tests passed with no skips, including stopped-sandbox resume, lifecycle recovery, egress, symlinks and byte capture. Both permission cases passed again with randomized guest paths. The final group inventory contained zero sandboxes, matching the initial inventory.

The separate [exec research probe](../../../scripts/probe_acas_exec_bytes.py) again exited 1 because the experimental single-response base64 envelope truncated at 1,048,576 bytes with guest exit 137. The 65,536-byte case, direct binary files and concurrent FIFO readers at 1 MiB per stream returned exact bytes. The probe found no capture directories or sandboxes left in its scope. The production adapter continues to use chunked retrieval.

Configure the [live suite](../../../packages/maf-sandbox-acas/tests/test_acas_e2e.py) with the sandbox group settings, `MAF_SANDBOX_ACAS_E2E_IMAGE`, `MAF_SANDBOX_ACAS_E2E_NONROOT_IMAGE` and a curl-capable `MAF_SANDBOX_ACAS_E2E_EGRESS_IMAGE`. Set `MAF_SANDBOX_ACAS_E2E_QUALIFY=1` and run `uv run --locked pytest packages/maf-sandbox-acas/tests/test_acas_e2e.py packages/maf-sandbox-acas/tests/test_acas_exec_bytes_e2e.py -s -ra`. This creates billable resources. The permissions cases require both imported images and verify an empty label-scoped inventory after disposal.

## Group identity declaration proposal for #1170

The separate description model was adopted for implementation. The operational API and its limits live in [configured group identity](../backends/acas.md#report-configured-group-identity) and [host-configured identity descriptions](../hosts.md#host-configured-identity-descriptions). The proposal below records the decision and alternatives.

This proposal preserves the configuration decision in [#1243](https://github.com/sokolaidev/maf-extensions/pull/1243): the host selects group assignments, permissions and sharing; acquisition neither reads ARM assignments nor requires an identity-free group. It addresses [#1170](https://github.com/sokolaidev/maf-extensions/issues/1170)'s remaining declaration question. It is not an implemented API or an adopted change to the core authority contract.

### Why the existing declaration cannot describe it

`AttachedIdentity` promises a complete set of bounded authority channels and a positive, platform-enforced lifetime from creation. Its only channel is destination- and audience-bound egress header injection. ACAS group configuration establishes neither promise: [M1](https://github.com/sokolaidev/maf-extensions/issues/1164) found a guest token endpoint outside the header rules, and [M7](https://github.com/sokolaidev/maf-extensions/issues/1167) did not establish an absolute authority deadline. A configured idle or stopped-retention interval cannot supply the missing lifetime. Tokens already issued and the principal shared by other sandboxes have separate lifetimes.

The router rejects authority-bearing specs for ACAS because the backend does not declare `ATTACHED_IDENTITY`. The adapter does not implement identity header transforms. A declaration must not advertise header injection until the adapter translates and applies those rules and preserves their identity during reuse. Successful platform measurements alone do not supply that implementation.

### Proposed separation

Add an optional host-configured identity description beside the existing enforced attachment declaration. Carry it through `BackendDeclarations`, acquisition events and `EffectiveState`, with its provenance and lack of an enforced authority deadline explicit in the serialized value. The purpose is to let a host inspect and record the configured authority of the backend that served a call. It does not satisfy `Capability.ATTACHED_IDENTITY`, grant a workload permission, or make `max_identity_retention_seconds` apply to ACAS group identity.

| Property | Proposed meaning | Owner |
|---|---|---|
| Declaration omitted | Group identity is unreported; absence is not evidence of an identity-free deployment | Host |
| `NONE` | Host asserts that the selected group exposes no configured identity | Host |
| `SHARED` | Group authority can be shared across caller scopes | Host |
| `PER_SCOPE` | Every principal exposed by the group is exclusive to one configured caller scope | Host provisions exclusivity; adapter rejects acquisition for another scope |
| `PER_SANDBOX` | Unsupported for group-configured identity | Adapter rejects configuration |
| Guest token access | Available authority includes the group token endpoint; egress audiences do not constrain token acquisition | Host declaration, informed by M1 |
| Authority deadline | No enforced maximum is declared | Core representation and adapter |
| Principal identifiers | Omitted from persisted effective state | Host retains assignment details in deployment configuration |

A group can expose several principals. Any sharing statement must cover all of them: one scope-exclusive principal beside a cross-scope principal is `SHARED`. A group per scope is insufficient if a principal is also assigned elsewhere. The adapter can check the requested scope before resolving credentials or contacting the service; it cannot prove the host's exclusivity assertion. That check must cover cold and warm acquisition. Cleanup remains able to reach owned resources and must never revoke the group's principals.

Ordinary specs continue to work with configured groups, including when this description is supplied. The existing strict attachment admission remains separate: a workload requiring `ATTACHED_IDENTITY` is still refused on ACAS. No new spec opt-in or router-wide default refusal is introduced by merely reporting deployment facts. An application may inspect the description when selecting its backends, but core must not present that description as verified policy enforcement.

### Alternatives and decision needed

One alternative extends `AttachedIdentity` with a guest-token channel and an explicitly unbounded lifetime. That changes its existing meaning and requires distinct host and workload acceptance, channel matching, information-flow handling and migration rules. Making the lifetime nullable alone would silently weaken the contract. This proposal does not adopt that change.

Another alternative keeps the existing deployment-configuration boundary without adding a description API. It is sufficient if hosts have no consumer for recording configured identity alongside served backend state. In that case #1170 can be resolved by documenting that decision rather than adding unused vocabulary. The separate description is useful only if that visibility is wanted; it does not enable identity access that ACAS lacks today.

### Implementation and verification boundary

After adoption, implement the description in core and the ACAS configuration together. Advance both ends of ACAS's core dependency range to the release carrying the new surface; leave samples floors for their separate release sequence. Do not add principal minting or host-tool sandbox identity dispatch, which belong to #566, or service header injection as an incidental addition.

Focused checks must establish configuration validation, omitted versus explicitly absent identity, serialized provenance and lifetime, `PER_SCOPE` refusal before any credential resolution on cold and warm acquisition, ordinary workload compatibility, and continued refusal of strict attached-identity requests. Existing acquisition observers must receive the description of the backend actually selected, including per-spec routing. An offline result cannot establish assignment, endpoint availability, token permissions or lifetime in a live deployment.

No new Azure measurement accompanies this proposal. M1 and M7 remain evidence for their measured service/API/image configuration. A metadata-only implementation makes no new service-integration claim; any later header-rule implementation needs live positive and negative controls, reuse checks and verified cleanup before claiming support.

## Host-selected credentials

### Implemented authority model

`AcasSandboxConfig.credential_resolver` receives an `AcasCredentialRequest` containing trusted `scope`, `thread_id`, `operation` and optional `key`. It returns an `AcasCredentialBinding(authority, generation, create_credential)`, where the authority and generation are non-secret host references and the factory creates a fresh async Azure credential on the owning event loop.

| Operation | Resolver purpose |
|---|---|
| `acquire` | Select the current request's grant from trusted host context; two callers in one scope may receive different bindings |
| `dispose` | Recover an authorized cleanup grant for a target key without requiring the original request context |
| `dispose_scope` | Recover scope/thread cleanup authority on whichever replica receives the conversation deletion |

An acquired wrapper captures its binding. Exec, streaming, file operations, polling and cancellation cleanup continue under that binding even if ambient request context changes. Immediate failure cleanup keeps the acquire binding; later disposal and retained retries resolve cleanup authority anew. A resolver, credential factory or permission failure never falls back to `DefaultAzureCredential`, and authentication failures do not trigger replacement creation.

The backend caches clients locally by event loop, authority and generation. A lease lasts through the full SDK operation, including response consumption and streaming cleanup. Wrappers retain resource IDs and captured bindings rather than permanent transports, so an evicted client can be rebuilt without changing the authority of a warm wrapper. Shared credential singletons are unsupported; the cache owns and closes credentials it creates. Rotation selects a new generation while in-flight work keeps its old binding.

The current defaults are `max_clients_per_loop=32`, `client_wait_seconds=30` and `client_close_seconds=30`. Capacity and shutdown are per event loop and therefore multiply across replicas; they are not a distributed credential-minting limit. Eager construction registers ownership before resource work, cancellation of one waiter does not cancel another's lease, and nested helpers share an existing lease to avoid deadlock at capacity one.

`await backend.aclose()` permanently refuses new work, drains admitted operations and closes SDK resources on their owning loops before those loops stop. It does not delete sandboxes. Incomplete closure raises `AcasClientCloseError`, retaining resources for a later retry; hosts must keep owner loops alive through closure. This replaced earlier behavior that logged and suppressed close failures.

### Replica-independent cleanup

Service labels and durable host policy, not a creator's process-local credential cache, are the recovery mechanism. If replica A creates a sandbox and disappears, replica B must resolve cleanup authority from trusted host state, an explicit cleanup principal or a reconstructible grant. Scope labels alone cannot recreate an expired caller assertion, and a cleanup principal different from the request principal is an explicit host policy rather than an automatic 401/403 fallback.

Disposal does not persist bearer tokens or authority references in resource labels. The local pool coordinates client ownership only; it does not provide distributed sandbox locks or exactly-once deletion. Hosts must stop new work across replicas before conversation purge. Failed cleanup remains observable and retryable, including after process restart.

ACAS group-attached managed identity is a separate platform configuration. The host owns group assignments and permissions; acquisition does not inspect ARM assignments or require management-read access. Group identity is not the same as the host's control-plane credential, does not automatically satisfy core's attached-identity capability contract and is not revoked by deleting one sandbox. Guest token access was measured for a specific API, image and group configuration only; deployment acceptance remains separate.

### Baseline evidence

The source baseline used Python 3.13.12, `azure-containerapps-sandbox` 0.1.0b4, `azure-core` 1.41.0 and `azure-identity` 1.25.3 without Azure requests or real credentials. The inspected pre-implementation backend cached group clients by event loop, retained SDK clients in sandbox wrappers, closed resources from the calling loop and selected cleanup credentials from local state. Those observations motivated the implemented binding, lease, generation and shutdown contract.

Offline probes established three hazards:

1. Azure Core's bearer-token policy reused a cached authorization header across two synthetic caller contexts when a shared dynamic credential was used. A credential shortcut that reads ambient context behind a shared policy is unsafe.
2. The old `aclose()` closed a client while an operation was still pending.
3. Closing a cache populated on one event loop from another loop closed fake client and credential resources on the wrong loop.

The focused baseline suite passed 29 tests with 414 deselected and two warnings. It did not exercise live authorization, delegated-token acceptance, distributed deployment or production performance.

## Exact ACAS exec output

### Where loss occurs

The service's `executeShellCommand` response already contains replacement characters for invalid UTF-8 before the SDK constructs its typed result. A program writing `b"ok\\xff\\xfe"` to stdout and `b"err\\xff\\xfe"` to stderr returned JSON text containing U+FFFD; the adapter cannot reverse that loss. The SDK and CLI exposed no raw-byte selector, and the interactive shell path is not evidence for separate noninteractive byte streams.

### Historical measurements

The probe used the public Python 3.13 image, `azure-containerapps-sandbox` 0.1.0b4 and the pre-implementation backend. It measured temporary-file/base64 envelopes, direct file redirection and FIFO readers.

| Strategy or case | Result |
|---|---|
| 277-byte corpus containing every byte, U+FFFD, CRLF and incomplete UTF-8 | Base64 envelope preserved both streams and exit 7 |
| Empty streams, quoted argv and three concurrent commands | Exact |
| 65,536 bytes per stream through the envelope | Exact |
| 1 MiB per stream through the envelope | Service truncated/terminated at 1 MiB, returned exit 137 and an incomplete response |
| Direct file redirection and binary retrieval at 1 MiB per stream | Exact streams and exit 7 |
| Two concurrent FIFO readers at 1 MiB per stream | All four streams exact and both exit codes 7 |
| Delayed background writer | FIFO capture returned `beforeafter`; plain file redirection returned only `before` |

The envelope's service diagnostic was `[adc] output exceeded 1048576 bytes and was truncated; process terminated`. Base64 consumes response budget and can change the reported status, so incomplete frames must be refused, never treated as successful output. Plain redirection also reads too early: a descendant can write after the parent shell exits. FIFO readers wait for writer EOF and preserve that background output.

### Implemented capture contract

The implementation uses bounded FIFO capture and retrieves 48 KiB base64 chunks through guest exec, avoiding privileged file reads and the single-response envelope limit. It preserves malformed-byte corpora in argv and shell forms, quoted arguments, delayed background output and concurrent 1 MiB-per-stream commands with exit 7. Successful captures leave no scratch directories.

`exec_output_limit_bytes` defaults to 1 MiB per stream. Overflow, malformed framing, reader failure, interrupted retrieval or scratch-removal failure raises without returning partial output. A timeout or cancellation invalidates and attempts to delete the sandbox; a one-second command timeout returned after 7.67 seconds including deletion in the live validation. The deadline covers launch, draining, retrieval and cleanup, with a separate bounded deletion allowance. The narrow exception is a completed HTTP 429 `Retry-After` wait with no retry started: the throttled request answered, so the sandbox remains reusable. Other ambiguous retryable statuses and cancellation still dispose.

The capture wrapper requires `sh`, `mkdir`, `mkfifo`, `cat`, `wc`, `dd`, `base64`, `rm`, `rmdir`, writable scratch space and independent directories for concurrent captures. It does not relax strict host-tool/control-message decoding. A non-root image must also permit the guest to create and read its scratch files; missing utilities or permissions are acquisition/exec failures, not reasons to use the host file plane.

The live implementation validation passed concurrent byte capture, background output, overflow refusal, timeout and cancellation, confirmed empty scopes after cleanup and passed direct Docker EXEC/FILES_IN conformance with the widened byte corpus. Portable tests cover root and UID 65534 containers, original umask, symlink replacement, failed readers and unwritable scratch. WSLC raw adapter behavior is covered offline; the capture implementation was not live-exercised on WSLC.

## Method-scoped egress

### Setup and measurements

The live service measurement used main `7de3c5e1`, `maf-sandbox-acas` 0.21.0, `azure-containerapps-sandbox` 0.1.0b4, API `2026-02-01-preview`, host Python 3.12 and guest Python 3.13. A temporary HTTP origin behind HTTPS ingress accepted arbitrary methods, returned 200 and recorded the received method and synthetic request content. Guest sandboxes used full traffic inspection, deny-default policy and one allow rule for the scoped host.

| Policy | Guest method | Result |
|---|---|---|
| All methods | GET, POST, `get`, `Get`, PROPFIND, `propfind`, `PropFind`, X-CUSTOM | 200 |
| GET only | GET, `get`, `Get` | 200 |
| GET only | POST, PROPFIND, `propfind`, `PropFind`, X-CUSTOM | 403 with service denial reason |
| `get` only | GET, `get`, `Get` | 200 |
| PROPFIND only | PROPFIND, `propfind`, `PropFind` | 200 |
| PROPFIND only | GET, POST, `get`, `Get`, X-CUSTOM | 403 with service denial reason |

The service admits custom methods but matches case-insensitively. The outgoing trace retained `get` and `Get`; their origin receipts contained GET, so the complete rewrite path cannot be attributed to one proxy. The custom-method result is unambiguous: a PROPFIND-only rule admitted all three spellings. A GET request carrying `issue377-synthetic-body` reached the origin under GET-only policy, proving method scope does not make a channel body-free or read-only.

The ordinary GET/POST egress probe would pass this service: allowed GET reaches, scoped POST is denied and the all-method control reaches. It does not establish literal case semantics, redirects, rule precedence, wildcard overlap, every token, or the non-TLS path. Those gaps keep `EGRESS_METHODS` withheld. Core now uses uppercase method tokens and does not express case distinctions; that removes the old case-mismatch objection but does not close the unmeasured surfaces.

### Reuse and policy changes

A live reuse measurement acquired a host-wide allowlist, changed the same key/kind to another host, then changed it to CLOSED. Every acquire returned the same physical instance, and the original endpoint remained reachable. The service received no replacement policy. This surviving-instance mismatch is unsafe for a changed egress declaration, so the implementation records mode and normalized host set with the held instance and raises `AcasEgressPolicyConflict` before resume. Equivalent policies reuse regardless of host order or case. A caller must dispose the kind successfully or use another key before changing policy; automatic replacement could disrupt another caller. Capture invalidation is a separate deletion path and requires successful deletion before replacement.

### Contract boundary

The backend declares `{Egress.ALLOWLIST, Egress.CLOSED}` and never `UNRESTRICTED`; ACAS cannot express an unrestricted mode because the service policy is deny-by-default. A method-scoped rule therefore refuses at router preflight and direct backend acquisition with `SandboxCapabilityNotSupported`. The service measurement is evidence for a future capability, not its implementation acceptance.

When method scope is eventually reconsidered, acceptance must cover an endpoint that accepts both GET and POST, a control policy where POST reaches, a scoped policy where GET reaches and POST is denied, custom methods, case behavior, redirects, precedence, wildcard overlap and the non-TLS path. A backend must declare enforceable tokens and compare policy changes during warm reuse; a raw SDK method field is not enough.

### Follow-up qualification — 2026-09-26

Issues [#1507](https://github.com/sokolaidev/maf-extensions/issues/1507) and [#1508](https://github.com/sokolaidev/maf-extensions/issues/1508) were measured together against baseline `0c5a0f7c`, the proposed adapter, `azure-containerapps-sandbox==0.1.0b4`, API `2026-02-01-preview`, host CPython 3.13.12 and the prebuilt `python-3.13` guest. Two temporary recording origins served HTTP on port 80 and valid public HTTPS on port 443. Origin receipts were collected independently over an authenticated host-side endpoint. Only synthetic request IDs and methods were recorded; resource identifiers and origin addresses are excluded from this record.

The raw-SDK matrix covered 20 policy executions across three runs: 418 guest requests, 147 origin receipts and 246 checked HTTPS hops, including redirects. The adapter matrix covered 15 policies: 294 requests, 100 receipts and 166 checked HTTPS hops. Every accepted HTTPS hop required its matching origin receipt; every denied HTTPS hop required a service 403 and denial reason, with no corresponding receipt. These counts exclude the adapter's shared conformance probe, which separately recorded exactly the allowed GET and the all-method control POST, with no scoped POST. Every matrix verified an empty probe-owned sandbox inventory after disposal.

| Case | Measured result |
|---|---|
| GET-only versus all-method control | GET reached; scoped POST was denied; control POST reached. HEAD, PUT, PATCH, DELETE, OPTIONS and TRACE were also denied under GET-only policy. |
| Standard-method set | GET, HEAD, POST, PUT, PATCH, DELETE, OPTIONS and TRACE reached under the named set. PROPFIND, X-CUSTOM and `*` were denied. |
| Custom-method set | PROPFIND and X-CUSTOM reached when named and denied under GET-only policy; unnamed standard methods were denied. |
| Literal `*` | Reached only when named or unscoped. A `*`-only rule denied GET and the other tested tokens; it was not a wildcard. |
| CONNECT | No successful origin control: the HTTPS control and CONNECT-only policy reset the connection. This request shape does not qualify CONNECT support or prove a general CONNECT denial. |
| Exact/wildcard overlap | Exact POST plus wildcard GET admitted both on the exact host and only GET on its sibling, in both rule orders. An overlapping all-method entry admitted all tested methods, matching allow-rule union. |
| Explicit allow/deny precedence | Deny-POST before allow-all denied POST; the reverse order admitted POST. The adapter emits only allow actions. |
| Mixed legacy host rules and advanced method rules | Unscoped hosts retained their tested HTTPS access; scoped-only hosts retained method restrictions. Exact and wildcard overlap combined as allow rules. |
| 302/303/307/308 redirects | Each hop was checked. GET-only redirects to an unlisted origin were denied there. POST-only 302/303 changed to GET and were denied at the next hop; 307/308 preserved POST and reached an allowed destination. |
| Plaintext HTTP and scheme changes | No HTTP request reached either origin under host-wide or advanced rules. Standard verbs returned service 403; custom verbs disconnected. HTTPS-to-HTTP redirects also stopped. A separate host-side HTTP request reached the origin with 200. This bounds observed service behavior; a failed HTTP control is not evidence that plaintext method matching works. |
| Nonstandard TLS port | An additional all-method control to the public TLS test endpoint on port 1012 returned curl status `000` for GET and POST. With no successful control, no nonstandard-port enforcement claim follows. |
| Adapter reuse | Every policy reused under reversed rule/method ordering and uppercase host spelling. A changed method policy refused, then the original policy reacquired the same instance. Per-policy disposal and final scope purge succeeded. |

**Adoption decision.** Declare only the eleven measured literal tokens: GET, HEAD, POST, PUT, PATCH, DELETE, OPTIONS, TRACE, PROPFIND, X-CUSTOM and `*`. Refuse CONNECT and other unqualified tokens before borrowing credentials or provisioning, including direct acquisition. Preserve bare-host rules, translate scoped entries only to advanced rules, and include method sets in the creation-policy identity. Case handling does not warrant a separate refusal under the core uppercase-token contract. Path rules, attached-authority rules, plaintext HTTP support, arbitrary tokens and nonstandard ports are not qualified by these measurements. GET-only remains capable of outbound data transfer.

**Reproduction.** [`acas_egress_origin.py`](../../../scripts/acas_egress_origin.py) is a standard-library recording origin listening on port 8080. Host it twice behind valid TLS with plaintext ingress also enabled; set a host-only `PROBE_TOKEN` for receipt retrieval. Keep a local JSON config with `endpoint`, `subscription_id`, `resource_group`, `sandbox_group`, `hosts` (the two FQDNs, sharing a wildcard suffix) and `token`. Do not commit that deployment-specific file. Run `uv run python scripts/probe_acas_egress.py --config <local-config> --output <local-report> --live` for SDK qualification, then repeat with `--adapter` for adapter conformance and reuse. `--case` selects a named policy. The script sanitizes hostnames in reports and verifies probe-sandbox cleanup; the host must delete its recording-origin deployments afterward. The opt-in pytest entry uses `MAF_ACAS_EGRESS_PROBE_CONFIG` and otherwise skips. This is live service evidence for the measured configurations, not an exhaustive protocol or containment proof.

The service's documented [rule evaluation order and inspection modes](https://learn.microsoft.com/en-us/azure/container-apps/sandboxes-egress-policies) agree with the measured first-match action behavior; they do not replace the live origin controls.

## Working-directory preparation authority

Measured 2026-09-21 against a disposable dev sandbox group (Sweden Central), `azure-containerapps-sandbox 0.1.0b4`, on prebuilt `python-3.13`, imported `bicep-sandbox:0.46.1` (root guests) and imported `python-nonroot:3.13` (guest uid 10001).

### The service stat carries no ownership

A raw `files/stat` payload carries `name`, `path`, `size`, `mode`, `isDir`, `isSymlink` and `modifiedTime` — no owner, uid or gid. `mode` is the low nine permission bits with the sticky and setuid bits stripped: `/tmp`, really `1777`, reports `511` (`0o777`). So core's `path_ancestors_are_host_owned`, which needs `(uid, mode)` per ancestor, cannot be answered from a stat; `mode` alone cannot tell a root-owned `0755` directory from a guest-owned one, nor see the sticky bit that makes `/tmp` safe to create under.

### Why creation runs as the guest

The data plane creates every directory root-owned (#722), and preparation's ancestry check and its creation are separate service calls, so a parent replaced between them could redirect a host-authority `mkdir` to a protected location the guest could not reach. With no ownership to bound it by, the reach rule cannot license a host-authority creation here. Preparation therefore issues `mkdir -p` as the guest over exec for missing directories and refuses if that creation fails (#1339). Existing directories are preserved without checking whether the guest could create or write to them. The kernel applies the guest's permissions to the syscall, so a redirected creation can only land where the guest could already have made one. This does not restore the host-authority write fallback #1266 removed.

### Live evidence

On `python-nonroot:3.13` the guest (uid 10001) could not `mkdir` under `/`; acquiring with a base under the root-owned `/maf-sandbox` tree was refused, while a `/tmp` base was prepared and usable. Root guests (`python-3.13`, `bicep-sandbox:0.46.1`) prepared, reused and repaired a nested `/maf-sandbox/...` base. The full live suite passed 58/58 and left zero sandboxes in the group.

## Remaining limits and operational boundaries

- Live credential acceptance for a particular delegated token, audience, RBAC grant or cleanup principal remains deployment-specific. The offline credential suite does not establish distributed performance or Azure authorization.
- Client capacity is local to event loops and replicas; it is not a global token-minting limit. Hosts needing global coordination must provide it.
- ACAS native reads and listings retain a measured concurrent-swap residual. A future atomic service operation is needed to bind path resolution to a trusted directory boundary.
- ACAS does not declare `SNAPSHOT` or `RECLAIM`; cleanup uses disposal. Snapshot timing and lifecycle measurements did not establish a consistent benefit sufficient to change that decision, and snapshot quota/storage pricing remains unverified.
- The service's file metadata lacks a regular-file type signal beyond “not directory and not symlink”; FIFO reads are bounded by timeout rather than proven safe.
- Method-scoped egress remains unsupported while redirects, rule precedence, wildcard overlap and non-TLS behavior are unmeasured.
- All live measurements require disposable ACAS groups, explicit label-based cleanup and post-run inventory. No research result should be read as a universal claim about every ACAS region, image, API version or service rollout.
