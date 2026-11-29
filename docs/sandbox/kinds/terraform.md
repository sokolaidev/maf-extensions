# Terraform and OpenTofu

The host selects `engine="terraform"` or `engine="opentofu"`. The kind validates a supplied project offline and checks formatting. Optional formatting tools return changed file contents for the model to save through host file tools.

See the [package README](../../../packages/maf-sandbox-terraform/README.md) for wiring, and the [image usage guide](../../../images/terraform-sandbox/USAGE.md) for runnable examples.

## Contract

| Setting | Behavior |
|---|---|
| Kind | `terraform` or `opentofu`, selected by the host |
| Validation tool | `terraform_validate` or `opentofu_validate` |
| Optional formatting tool | `terraform_format` or `opentofu_format` |
| Required capabilities | `EXEC`, `FILES_IN` |
| Guest | POSIX; supplied images pin Linux amd64 engines and dependencies |
| Isolation and lifetime | At least container isolation; a separate sandbox per call; mandatory disposal |
| Network | `CLOSED`, with a filesystem provider mirror and no direct-download fallback |
| Results | A [`SandboxResult`](../information-flow.md#the-result-contract): completion, verdict, a trusted diagnostic summary or fixed failure reason, the engine's report, then fixed guidance. Validation answers `valid` or `invalid`; formatting answers `changed` or `unchanged` |

This kind exposes no plan, apply or state commands. It does not write to the agent's store. Providers and expressions may access other guest paths, so there is no call-directory confinement or warm-reuse claim.

## Inputs and validation

Each call supplies a file manifest and root module. All files are read through the session with their original listing records, checked against transfer limits and staged before execution.

Variable-value files (`.tfvars`, `.tfvars.json`) are optional manifest entries. The model chooses entries from the host's visible listing; files omitted from the manifest are not staged. Expose these files only when their contents may enter tool results, including diagnostic excerpts and whole changed files from the optional formatter. Integrity labels and closed egress do not redact secrets; file visibility and result confidentiality remain host policy.

The tool refuses:

- Missing files, normalized name collisions and reserved paths.
- Configuration siblings omitted from a selected directory.
- Roots without a recognized configuration file.
- Dot-prefixed configuration files, which the engines ignore.
- `.tofu` files in Terraform mode. OpenTofu keeps its native precedence rules.

The fixed launcher runs noninteractive initialization with `-backend=false`. A supplied root lock is read-only. Without one, any generated lock exists only in the disposable guest.

Initialization failure means incomplete validation. `validate -json` must return a supported 1.x format, a Boolean verdict, consistent diagnostic counts and a matching exit status. Malformed, truncated, oversized or inconsistent output is incomplete.

Formatting checks use `fmt -check -recursive` across the staged project. Validation returns no formatted file contents; the model edits the files through host tools.

## Trusted diagnostic summary

Both validation tools emit a `terraform_diagnostics` JSON item after completed validation:

```json
{"type":"terraform_diagnostics","diagnostics":[{"file":"files[0] 'root/main.tf'","severity":"error"}],"unattributed_diagnostics":false}
```

The [Terraform validation format](https://developer.hashicorp.com/terraform/cli/commands/validate#json-output-format) and [OpenTofu validation format](https://opentofu.org/docs/cli/commands/validate/#json-output-format) provide severity and optional source ranges without stable rule IDs. The kind selects only diagnostic presence for an input and severity. It does not derive categories or IDs from summary or detail text. Provider messages, expressions, addresses, snippets, source positions and raw counts stay in workload output, subject to the file-read checks below.

Each `file` starts with its manifest position, from `files[0]` through `files[63]`. When the arguments are trusted, the reference includes the caller's spelling if it is visible and within the echo limit. Paths that would reveal a hidden root directory retain only their position. A diagnostic filename must exactly match a successfully staged path expressed relative to `root_module`, the CLI's working directory. For example, a finding at `../modules/child/main.tf` can select the caller's `files[1] './modules/child/main.tf'`. There is no basename, suffix, URI or absolute-path inference.

Duplicate input/severity pairs collapse. At most 128 pairs are possible, ordered by input position and then `error`, `warning`. Missing, malformed or unmatched locations set `unattributed_diagnostics` to `true` without exposing their values. An unfamiliar message still contributes its checked severity and location; no message taxonomy is claimed. An unknown severity or malformed required diagnostic field makes the report incomplete. Future additive JSON fields are ignored for summary selection.

The summary helps the model choose a file to inspect. It does not explain the defect or supply a repair instruction. Read the separate verdict: an empty attributed set can accompany `invalid`, and warnings can accompany `valid`. Failed initialization, launcher failures and incomplete reports produce neither a verdict nor a diagnostic summary. Provider and module initialization errors are not classified from their prose.

## Optional formatting

Set `formatting=True` to attach a separate formatting tool. Its separate name lets the host expose or approve it independently. Validation-only is the default.

The formatting tool accepts the same manifest and root. It runs `fmt -recursive -no-color` without dependency initialization or validation. A base image with no providers is sufficient.

The result reports completion and a readable `changed` or `unchanged` verdict. Its workload report contains a JSON mapping from store-relative paths to whole changed files. Unchanged files are omitted. Every returned path must belong to the staged manifest. An incomplete call has no verdict or partial formatted files.

| Bound | Behavior |
|---|---|
| Complete report | At most 128 KiB, including JSON escaping and metadata |
| CLI output plus returned file bytes | Shared 128 KiB allowance |
| Failure or overflow | No partial formatted text |
| Hidden argument names | Formatted file contents are withheld |

An oversized project needs a smaller complete manifest. A single changed file larger than the bound cannot be returned. Saving formatted text remains a separate host-tool call with the host's approvals.

## Result labels and tool flow

Provider programs and stored configuration are sources of the reports. Formatted file contents also come from that configuration. The kind defaults to `untrusted` for both validation and formatting output. Egress is closed and no host-tool sources are enabled, so core labels the reports trusted after at least one accepted file read when every read is trusted. Any unknown or untrusted read makes them untrusted. With no accepted reads, trusted framework conversation and argument labels permit promotion; without that evidence, reports retain the default claim.

![Terraform and OpenTofu tools return readable completion, a valid/invalid or changed/unchanged verdict when complete, diagnostic summaries, fixed failure reasons, and standing guidance. Engine reports and formatted files follow the host file evidence: all accepted reads trusted yields trusted output; unknown or untrusted reads yield untrusted output, which FIDES may hide. With no reads, trusted framework conversation and argument labels permit promotion; absent or untrusted call evidence retains the untrusted claim. The wrapper's framework declaration is trusted, while the workload claim remains untrusted. Items retain the call's effective confidentiality. A later file-write tool can persist formatted files only after the host's integrity, confidentiality and approval checks. The validation and formatting tools themselves do not write to the host store.](../assets/terraform-information-flow.svg)

The wrapper raises the framework-facing declaration to keep completion, declared verdicts, diagnostic summaries, fixed failure reasons and guidance readable. It stores the workload claim in `maf_sandbox_derived_integrity` and labels engine output separately. Hidden names suppress guest prose in reports. Summaries retain the call's effective confidentiality and never restore an already-untrusted conversation.

Use completion and the readable verdict to determine whether validation passed or formatting changed files; the engine report can remain hidden. An incomplete call carries no verdict. Hidden content still affects confidentiality, and forwarding its reference remains subject to host policy. The host chooses result classification. See [information flow](../information-flow.md).

## Execution limits and cleanup

The launcher removes inherited CLI arguments, credentials, variables, logging settings and provider overrides. Its private data directory is outside the project tree.

Each CLI process group is supervised. Both output streams share one 128 KiB ceiling, and all phases share the configured deadline. Cancellation waits for bounded execution to finish before core disposes the sandbox.

Disposal is required even after a successful check. Keeping only the staged directory clean would not account for provider activity elsewhere in the guest.

## Images and prepared dependencies

The [image guide](../../../images/terraform-sandbox/README.md) owns engine pins, provider profiles and build commands. Select an image that contains the dependencies the project needs; other profiles and backends need their own validation.

Dependency preparation is a host-controlled image-build step. It downloads only approved, pinned artifacts, verifies their content and writes a provider mirror, module files and a sanitized receipt. It runs no provider executable on the host.

![The host prepares an image online by downloading and verifying approved dependencies. Each later tool call uses a disposable sandbox with networking closed. Session reads stage the project manifest. Validation initializes without backend access, validates and checks formatting; missing dependencies leave it incomplete without downloading replacements. Formatting only runs fmt and needs no prepared providers. The model reads completion and a valid/invalid or changed/unchanged verdict when complete, with diagnostic summaries, fixed failure reasons and guidance. Engine reports and changed whole files follow file-read integrity checks, or trusted framework conversation and argument evidence when no files were read. Saving those files requires another call to host file tools under integrity, confidentiality and approval policy. Neither sandbox tool writes the agent store, and core disposes the sandbox.](../assets/terraform-offline-flow.svg)

| Dependency | Supported preparation |
|---|---|
| Providers | Full identity, version, platform, digest and source reference are pinned |
| Multiple provider versions | Policy may approve several version ranges; duplicate resolved versions are refused |
| Local module bundles | A complete graph is included in the image |
| Registry modules, including Azure Verified Modules | Both engines; pinned graphs and catalog selections use the selected engine's registry |
| OpenTofu AVM image | [AVM catalogue and Azure provider mirror](../../../images/terraform-sandbox/OPENTOFU-AVM.md) |

Only preparation has network access. Validation stays offline and gives the model no download interface. Missing modules leave initialization incomplete; other remote or dynamic module sources are refused.

Registry module sources and version constraints remain as authored. Prepared providers are unpacked and linked into each call. The launcher refuses copied providers and permits OpenTofu's empty lock beside a link. Supplied `h1:` hashes are checked; `zh:`-only locks are not checked against the unpacked mirror.

Prepared receipts pin the launcher as `reader_sha256`. Rebuild both base and derived images when changing launcher modes; replacing only the launcher file does not update that receipt.

The [platform image](../../../images/terraform-sandbox/README.md#azure-platform-provider-image) adds service-specific OpenTofu providers. The [multi-version example](../../../images/terraform-sandbox/USAGE.md#build-an-image-with-two-provider-lines) shows two provider lines in one offline mirror.

## Live verification

The diagnostic summary and FIDES repair flow passed local Docker checks on 2026-09-22 with Terraform 1.16.2 and OpenTofu 1.12.6 using the `random` profile. All 40 validation, formatting and cleanup checks passed, including root and sibling-module attribution, provider-schema errors, missing providers and modules, cancellation and deadlines. With automatic hiding enabled, each repair-flow test read the summary, kept raw diagnostics hidden, wrote a corrected file through a permitted host tool and revalidated it successfully. These checks use the workspace package; they do not establish published-package, ACAS or WSLC coverage for the summary.

[Sample 20](../../../samples/20_terraform_validation/) validates the same random-provider module with both engines on Docker and ACAS. Its live checks require the expected engine version, provider-schema diagnostics and per-call disposal. Each combination runs as a separate published-package verification job.

The [published-package Terraform-only run](https://github.com/sokolaidev/maf-extensions/actions/runs/35607979401) passed all four jobs on 2026-09-21. Each agent called its validation tool once. The tool loaded the random provider schema, reported the deliberately missing `length` argument, and completed formatting checks. Host observations reported successful per-call disposal and a final scope purge with no remaining sandbox to remove.

| Engine | Profile | Docker call | ACAS call |
|---|---|---|---|
| Terraform 1.16.2 | `random` | Passed; 1.28 seconds | Passed; 14.48 seconds |
| OpenTofu 1.12.6 | `random` | Passed; 1.30 seconds | Passed; 13.41 seconds |

The durations cover the tool body and cleanup, excluding model latency. All four jobs resolved `maf-sandbox` 0.41.0, `maf-sandbox-terraform` 0.3.0, `maf-sandbox-docker` 0.22.0 and `maf-sandbox-acas` 0.26.0 from PyPI. These measurements cover the pinned `random` images and backend-reported disposal; they do not qualify other provider profiles or WSLC.

All four combinations also passed in the [all-sample published-package dispatch](https://github.com/sokolaidev/maf-extensions/actions/runs/35607982566). Each validation call reported the expected provider diagnostic and successful disposal; each final scope purge found no remaining sandbox to remove. Backend and engine suffixes give concurrent jobs distinct conversation scopes.

## Status

| Contract | State | Details |
|---|---|---|
| Offline validation and optional formatting | Implemented | [Package README](../../../packages/maf-sandbox-terraform/README.md) |
| Explicit variable-file staging with host-controlled visibility | Implemented | [#2610](https://github.com/sokolaidev/maf-extensions/pull/2610) (merged) |
| Approved providers, local modules and registry modules for both engines | Implemented; support depends on the selected image | [Image guide](../../../images/terraform-sandbox/README.md) |
| OpenTofu AVM network image | Implemented; bounded local Docker qualification, publication pending | [#2182](https://github.com/sokolaidev/maf-extensions/issues/2182) (closed) by [#2186](https://github.com/sokolaidev/maf-extensions/pull/2186) (merged); [Image guide](../../../images/terraform-sandbox/OPENTOFU-AVM.md) |
| OpenTofu AVM mirror for plain Azure roots | Published as [opentofu-avm 0.3.0](https://github.com/sokolaidev/maf-extensions/releases/tag/image-opentofu-avm-v0.3.0); nine offline probes passed before and after publication; ACAS and live Azure deployment validation remain unqualified | [#2603](https://github.com/sokolaidev/maf-extensions/issues/2603) (closed) by [#2607](https://github.com/sokolaidev/maf-extensions/pull/2607) (merged); [release evidence](https://github.com/sokolaidev/maf-extensions/actions/runs/42693880522); [Image guide](../../../images/terraform-sandbox/OPENTOFU-AVM.md) |
| OpenTofu AVM catalogue | Published as [opentofu-avm 0.4.0](https://github.com/sokolaidev/maf-extensions/releases/tag/image-opentofu-avm-v0.4.0), the whole AVM catalogue on par with terraform-avm | [#2881](https://github.com/sokolaidev/maf-extensions/issues/2881) (closed) by [#2887](https://github.com/sokolaidev/maf-extensions/pull/2887) (merged) |
| Plan, apply, state operations and warm reuse | Outside the supported contract | [Package README](../../../packages/maf-sandbox-terraform/README.md) |
| Four-field result contract | Implemented for Terraform and OpenTofu, including live checks | [#1367](https://github.com/sokolaidev/maf-extensions/pull/1367) (merged); migration completed in [#1357](https://github.com/sokolaidev/maf-extensions/issues/1357) (closed) by [#1369](https://github.com/sokolaidev/maf-extensions/pull/1369) (merged) |
| Trusted diagnostic summaries for repair loops | Implemented for Terraform and OpenTofu | [#1390](https://github.com/sokolaidev/maf-extensions/issues/1390) (closed) by [#1394](https://github.com/sokolaidev/maf-extensions/pull/1394) (merged) |
| Caller filenames in trusted diagnostic summaries | Implemented for Terraform and OpenTofu | [#2955](https://github.com/sokolaidev/maf-extensions/issues/2955) (closed) by [#2959](https://github.com/sokolaidev/maf-extensions/pull/2959) (merged) |
| Published-package random-profile samples on Docker and ACAS | Implemented and measured for both engines | [#1296](https://github.com/sokolaidev/maf-extensions/issues/1296) (closed) by [#1378](https://github.com/sokolaidev/maf-extensions/pull/1378) (merged) |
