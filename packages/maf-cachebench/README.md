# maf-cachebench

[![PyPI](https://img.shields.io/pypi/v/maf-cachebench)](https://pypi.org/project/maf-cachebench/) [![Python](https://img.shields.io/pypi/pyversions/maf-cachebench)](https://pypi.org/project/maf-cachebench/) [![License](https://img.shields.io/badge/license-MIT-green)](https://github.com/sokolaidev/maf-extensions/blob/main/LICENSE)

> **Experimental.** Releases before 1.0 may change or remove APIs. Importing this package emits `MafCachebenchExperimentalWarning`.

A benchmark for [Microsoft Agent Framework](https://aka.ms/AgentFramework) compaction strategies. It measures what each strategy costs in provider prompt-cache hits and what it destroys while doing it: the framework's own strategies and the ones in [`maf-compaction`](https://pypi.org/project/maf-compaction/), twenty in all, on the same conversation, priced at the provider's cached and uncached rates.

This is an independent package. It is not affiliated with or endorsed by Microsoft.

## What it measures

Provider prompt caches match on an exact prefix, and every compaction strategy rewrites history inside that prefix, so compaction breaks the cache by construction. The question is what that costs and what it saves. The benchmark plants facts in a conversation's tool results, runs the conversation under each strategy, and then asks for the facts back from the compacted context. Each strategy gets a cost, a cache hit rate, and a count of facts it kept, and the strategies are ranked on cost behind an accuracy bar.

Two harnesses answer two questions:

- `cachebench` replays a scripted transcript. Every provider and strategy replays the same scripted structure, with a fixed-width per-cell salt isolating its cache prefix. These controlled workloads support comparisons across providers. It answers how a *prompt* caches.
- `cachebench_live` drives a real agent, with real replies and real tool calls, so compaction acts on the history an agent would accumulate. Its numbers compare strategies within one model. It answers what a strategy costs an agent.

## Install

```bash
pip install maf-cachebench[openai]        # Azure OpenAI, OpenRouter and the Azure Responses route
pip install maf-cachebench[foundry]       # Microsoft Foundry project endpoints
pip install maf-cachebench[mistral]
pip install maf-cachebench[ollama]
pip install maf-cachebench[tiktoken]      # then pass --tokenizer tiktoken for exact counts
```

Five commands land on the path: `cachebench`, `cachebench_live`, `cachebench_advise`, `cachebench_recall` and `cachebench_summary`. Each prints its own `--help`.

## Pointing it at a provider

A provider is selected as `provider` or `provider:model`, so two models on one provider can sit in one run. Credentials come from the environment:

| Provider | Variables |
|---|---|
| `azure` | `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_API_KEY`, `AZURE_OPENAI_CHAT_COMPLETION_MODEL` |
| `azure-responses` | `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_RESPONSES_MODEL`, and a working `DefaultAzureCredential` (Entra authentication) |
| `foundry` | `FOUNDRY_PROJECT_ENDPOINT`, `FOUNDRY_MODEL`, and a working `DefaultAzureCredential` |
| `openrouter` | `OPENROUTER_API_KEY`, `OPENROUTER_MODEL`; pin `OPENROUTER_PROVIDER_ORDER`, or you measure the router |
| `mistral` | `MISTRAL_API_KEY`, `MISTRAL_CHAT_MODEL` |
| `ollama` | `OLLAMA_MODEL`, optionally `OLLAMA_HOST` and `OLLAMA_API_KEY`; this provider caches and never reports it |

For a local Ollama daemon, set `OLLAMA_HOST=http://127.0.0.1:11434` and use the full model tag. Cachebench lets Ollama select tools automatically. `--no-ollama-think` disables thinking on both the agent and summarizer unless the summary options override it. Check `nofetch` for missed lookups and `TOOLS` for workload differences. Pinned record merge qualification requires a provider that can require a named tool.

Prices are passed as `--price-input`, `--price-cached` and `--price-output` per million tokens, except on OpenRouter where they are discovered.

## A first run

```bash
# see the plan and the prompt sizes without spending anything
cachebench_live foundry:gpt-5.6-luna --dry-run --strategies none,anchored,tool_summary_anchored

# a live cell: a 120K window, a conversation sized to 1.5 times it, five seeds, records kept
cachebench_live foundry:gpt-5.6-luna --agent harness --context-window 120000 --fill 1.5 --repeats 5 \
  --strategies none,tool_summary_anchored,tool_and_user_summary_anchored --summarizer-provider foundry:gpt-5.6-luna \
  --price-input 0.20 --price-cached 0.02 --price-output 1.20 --results-jsonl runs/cell.jsonl

# render the table again from the records, calling nothing
cachebench_live --from-jsonl runs/cell.jsonl
```

`--results-jsonl` is not optional in practice: a cell runs for hours, and the file is appended one record per seed the moment it is scored, so a stopped run keeps what it paid for. `--from-jsonl` rebuilds the table and the verdict from the records with no provider configured, and files that measured the same cell merge into one table.

## Compaction controls and session experiments

`cachebench_live` supports `maf-compaction>=0.43.0,<0.44`. Use `--view-mode persisted` on the composed strategy to benchmark restoring its compacted prompt from the two-part view store. Add `--session-mode restart` to rebuild the registry between requests.

```bash
cachebench_live foundry:gpt-5.6-luna --dry-run \
  --strategies none,tool_and_user_summary_anchored --summarizer-provider foundry:gpt-5.6-luna \
  --preserve-prompt-cache --session-mode restart --history-mode replay --stream \
  --max-summary-input-tokens 12000 --summary-input-policy chunk \
  --summary-options-json '{"max_tokens": 1024}' --summary-timeout-seconds 60
```

| Area | Controls |
|---|---|
| Recall | `--preserve-prompt-cache`, `--record-instruction`, `--no-supports-tool-choice`, `--forced-call-timeout-seconds`, `--min-groups-before-repeat` |
| Summary input | `--max-summary-input-tokens`, `--summary-input-policy skip\|chunk`, `--chunk-cache-size` (zero disables the cache) |
| Summary requests | `--summary-options-json`, `--retry-without-summary-options`, `--summary-timeout-seconds` |
| Summary backoff | `--max-consecutive-summary-failures` and `--summary-backoff-seconds`, set together |
| Summary prompts | `--user-summary-prompt`, `--user-fold-prompt`, `--record-merge-prompt` |
| Recall and views | `--keep-record-ask`, `--no-stored-view-covers-run` with `--view-mode persisted` |
| Record writing | `--no-summarizer-records`, `--record-write-seconds`, `--worker-record-write-seconds`, `--no-state-record-budget` |
| With background merges | `--merge-cache-seconds`, `--merges-across-reasoning`, `--defer-stored-chain` |
| Tool results | `--result-token-cache-bytes`, `--refetchable-tools`, `--repeated-result-tools`, `--repeated-result-min-chars`, `--resource-max-reread-ratio` |
| Record pressure | `--drop-records-over-budget` permits dropping older records as a last resort. Off by default. |
| Summarizer concurrency | `--summary-tokens-per-minute` with optional `--max-parallel-summary-requests`. Set an output cap in `--summary-options-json` to allow overlap. |
| With compaction 0.44 | `--background-chain-seconds`, `--over-budget-target-fraction`, `--skip-record-work-that-cannot-fit` |
| Composed overflow | `--overflow-policy shed\|raise`, `--estimate-margin` |
| Request lifecycle | `--session-mode memory\|roundtrip\|restart`, `--history-mode incremental\|replay`, `--stream` |
| Composed views | `--view-mode default\|carried\|persisted`, `--log-compaction` |
| Record merge and rewrite limits | `--record-merge-max-records` (at least two), `--record-request-input-tokens` (positive) |
| Superseded resources | `--resource-tools none\|maf_file_access` on the composed row; see [Superseded files](#superseded-files) |
| Simulated storage | `--persistence-scenario none\|fenced\|stale\|branch\|migrate\|invalid_migration\|after_save\|save_failure\|after_save_failure` |
| Synthetic host hooks | `--media-profile none\|preserve\|describe\|decline\|select_pdf`, `--media-tokens`, `--result-rewrite-profile none\|preserve\|invalid` |

`roundtrip` serializes and reloads the whole framework session between requests. `restart` also reconstructs the agent and compaction objects. Record-bearing strategies use the native persistence adapter with detached JSON snapshots and an exclusive local lease, saving only completed requests; other strategies restore their available decision state. These experiments use an in-memory store and rebuild objects in the same process: they do not measure disk latency, process crashes or distributed locking. `replay` resubmits the original conversation, including previously summarized messages, so replayed summaries and restored recall identities are exercised without duplicating stored history. `--stream` consumes the complete response within the persistence lifetime.

Storage scenarios require `roundtrip` or `restart` and apply to recall-bearing strategies. Other rows, including the required `none` control, keep their ordinary local restoration and report `storage_evidence=not_applicable_no_recall_stack`. Applicable rows report events, commit outcome and notification outcome in `compaction_diagnostics.persistence_requests`, including when a request fails. `branch` saves each request under a new ID and leaves its source snapshot intact; live probes branch independently from the seed snapshot. Fault scenarios stop the affected row after the injected failure. A post-save failure can leave a committed snapshot, so request success and commit success are recorded separately.

The host-hook profiles are synthetic fixture policies. `describe` supplies a fixed description without fetching media or calling a model; `decline` returns no description; `select_pdf` describes PDFs and preserves other media turns while allowing later turns to compact. `preserve` installs only the media estimator. `--media-tokens` is a host estimate per part, never billed provider usage. The result `preserve` profile authorizes shortening a single text item while retaining its metadata and non-text items; it declines multiple text items or raw provider representations. `invalid` deliberately drops media to exercise validation. These policies are for fixtures and controlled experiments; their fixed descriptions do not interpret arbitrary user media. Defaults install none of these hooks.

### Record merge loss

Run `uv run cachebench_merge_loss` for a matched comparison of count-only coverage and coverage that credits distinct values present in the retained messages. Add `--fixture-judge` to include a scripted judge. Both commands print JSON and run entirely offline.

Six synthetic cases use the same source records and next task. Each row reports the raw and surviving value counts, later messages mentioning each missing value, acceptance, source facts preserved, and whether the projected prompt identifies the correct deployment target. The task reader requires an unambiguous line with the deployment role. Swapping the active and retired identifiers therefore fails even at full token coverage. A false acceptance loses the correct next target and a false refusal rejects a candidate that would have preserved it. The budget counts estimated tokens in the projected fixture text at one decision per case.

The count policy uses compaction's distinctive tokens and default coverage share. The context policy credits equal tokens anywhere in the final retained messages, so a mention with a different role can earn credit. Both context and judge policies require the candidate to meet the configured raw floor. The judge receives one batch of missing values with their source lines, later mention counts, candidate, retained messages, task and versioned rubric. A confident material verdict vetoes acceptance and an all-minor verdict allows it. Uncertain or unavailable judgments use the count decision. Full-coverage candidates have no missing values to judge.

For a live experiment, await `maf_cachebench.merge_loss.evaluate(judge=adapter, model_id=deployment, rubric=criteria, rubric_version=version)` with a host-owned async callable from `JudgeRequest` to `JudgeAnswer`. The adapter supplies one typed `Verdict` per missing value and optional USD cost. The report records the model identity, per-value probabilities, request count and elapsed time. Unknown cost is JSON null. The request size limit applies to the UTF-8 JSON of the request fields. The timeout cancels a cooperative adapter and caller cancellation propagates. Each evaluation scores fresh fixture projections. Runtime compaction and session replay use their existing policy.

With the default 80% threshold, 60% floor and 45-token text budget, the six fixtures produce the following counts. Crediting surviving tokens accepts the repeated audits but also credits a target mentioned in the wrong role. The scripted judge uses the deployment label to catch that case. Every policy accepts the role swap.

| Policy | False accepts | False refusals | Projections over budget |
| --- | ---: | ---: | ---: |
| Count | 2 | 3 | 4 |
| Count with surviving context | 3 | 2 | 2 |
| Scripted judge | 1 | 1 | 3 |

### Preserving roles at full value coverage

`uv run cachebench_role_preservation` compares the missing-value policy with a literal check on structured label–value pairs. Six pairs of source records cover deployment targets and approved amounts. Each pair has three shorter candidates containing both original values. A faithful merge reorders fields, a paraphrase expresses their roles in prose, and a swap assigns each value to the other role. The reference answer comes from the fixture. Each row reports the answer the candidate supplies and the answer left by the policy's decision.

The report separates two development sources from four held-out sources with different wording and values. The missing-value rule makes zero requests at full coverage. The deterministic check compares the complete sets of colon-delimited pairs, normalizing label case and surrounding whitespace. An unrecognized prose format causes a refusal. To measure a third policy, await `maf_cachebench.role_preservation.evaluate_roles(judge=adapter, model_id=name)`. The host-owned async adapter receives the task, source records, candidate and fixed rubric, and returns a `CandidateVerdict` with a label and its probability. Each candidate is judged independently. The expected answer, split and variant stay with the scorer.

The held-out gate requires zero false accepts, zero false refusals and zero fallbacks. An uncertain response, confidence below 0.8, timeout, malformed response or oversized request falls back to the count decision. The request limit is 4,096 UTF-8 JSON bytes and the timeout is five seconds. Each split reports requests per candidate, median request latency, abstentions and all fallbacks. The opt-in [Foundry runner](https://github.com/sokolaidev/maf-extensions/tree/main/packages/maf-cachebench/runs/role-preservation-v1) uses the same scoring path and saves native choices and usage alongside the report.

### Offline capability scenarios

`cachebench_capabilities` supplies the content, model responses and storage faults needed to exercise these paths without credentials or a network service. Persistence cases use the same agent builder and session runner as `cachebench_live`; media and result cases use the shared strategy builders directly. The command writes one JSON object per scenario and exits nonzero if any contract check fails. Expected injected failures pass only when their observed commit, cleanup and ordering outcomes match the contract.

```bash
uv run cachebench_capabilities --scenario all --output capabilities.jsonl
uv run cachebench_capabilities --scenario all --stream --output capabilities-stream.jsonl
uv run cachebench_capabilities --scenario branch --session-mode roundtrip --history-mode incremental
uv run cachebench_capabilities --scenario persisted_view --session-mode restart
uv run cachebench_capabilities --scenario media_select_pdf --media-tokens 800
uv run cachebench_capabilities --scenario result_invalid
```

Choose a new output filename for each run. Each row identifies itself as `cachebench_capability`, schema 1, with its evidence type, fixture version, package/Python versions, resolved controls, observations and individual checks. The file-backed comparison records `offline_local_file` evidence. The other fixtures use `offline_simulated`. Live cost and cache records use schema 33. The reader accepts schemas 2–33 and preserves the settings recorded by each writer.

| Scenario | Observation |
| --- | --- |
| `fenced`, `stale` | Non-None token forwarding and atomic simulated stale-token rejection |
| `tool_retention` | Compare full copies, identical read-only results, a zero reread limit and refetch notices. Count surviving values, held edits and estimated prompt tokens. |
| `record_recovery` (0.44) | Compare two overflow targets, verify that a quoted older record survives, and count records restored after a large result becomes a notice. |
| `reachable_savings` (0.44) | Compare requests made and skipped after learning how much a merge could save. |
| `warm_merges` | Wait for a background answer during the lookup, then compare immediate application with a warm-cache hold. Both arms check the four values at the model input. |
| `parallel_rounds` | Compare projected prompts and elapsed time for six rounds of paired tool calls with a carried view and a fresh strategy. |
| `token_reuse` | Count writes and hits between two cold strategies sharing an in-memory token store, including the empty token set. |
| `forced_record_retry` | Reject the first forced answer, then check whether the next request extends the successful record prompt with and without the trailing ask. |
| `record_pressure` | Veto record drops, allow it on the next pass and check which values remain when replaying the decision. |
| `record_writing` | Compare shedding with summarizer writes after recall stops. A fixture judge flags a record that reverses a tool finding. |
| `split_answers` | Compare a rewrite and a merge that each need multiple capped answers to retain 72 inventory values. |
| `skill_unload` | Unload a skill already covered by a record, then replay without the record and check that the skill stays hidden. |
| `record_judgments` | Compare bounded role decisions, reuse after restoring verdicts, a changed host policy and separate field and prose decisions. A shadow veto leaves the merge in place. |
| `user_witness` | Check whether the closing user field confirms an omitted value, with and without a competing assignment. |
| `prompt_policy` | Compare observing a source directive with enforcing a host veto before generation. |
| `file_view_rollback` | A one-call content item, a file-backed restart, in-place host rewrite, warm reuse and rollback. Reports pass mode, shared prefix and elapsed compaction time. |
| `pending_record_pressure` | Forced calls, locally estimated sent tokens and retained lookup values with over-budget recall enabled and disabled. Use `--pending-record-share 0.1` or `--pending-record-share none` in the live runner. |
| `superseded_state` | Current task-list retention and tokens occupied by older versions with and without a supersession key. |
| `persisted_view` | Both parts written, the same compacted prefix sent on the next request, a stale write rejected, and both parts removed on invalidation |
| `branch` | Separate source/destination IDs, unchanged source, retained history and restorable compaction state |
| `migrate`, `invalid_migration` | Migration before validation, including rejection before model work |
| `after_save`, `save_failure`, `after_save_failure` | Post-save notification inside the lease, failure before commit, and failure after commit |
| `request_failure`, `interrupted_stream` | Failed model response or early consumer exit closes the stream and leaves storage unchanged |
| `media_preserve`, `media_describe`, `media_decline`, `media_select_pdf` | Protected/selected media, description input, retained source parts and estimated tokens before/after compaction |
| `result_preserve`, `result_rewrite`, `result_invalid` | Default protection, authorized shortening with retained labels/media, and rejected invalid rewriting |

`--stream` applies to persistence cases. `all` always exercises `interrupted_stream` with streaming enabled; selecting that case alone requires `--stream`. Media/result cases apply the strategy directly and do not measure provider streaming. The persistence model fixtures report no billable usage. No result here qualifies real storage durability, distributed lease enforcement, provider cache behavior, model quality or live multimodal handling. Live provider measurements still require `cachebench_live` and suitable provider/workload qualification.

The 0.44 comparisons appear only with a compaction build that provides those features. With 0.43, dropped records stay out of subsequent prompts. With 0.44, the strategy can restore them when a new edit frees space. The live flags `RECRESTORED` and `CHAINCANNOTFIT` count restorations and chains that skipped record work. Look in `compaction_diagnostics` for `reachable_savings` and the configured limiter's peak concurrency.

Use comma-separated tool names for `--refetchable-tools` and `--repeated-result-tools`. Only designate tools that can safely repeat. The composed row can replace refetchable results with instructions to call again, even outside the usual band under pressure. The repeated-result policy retains the newest identical result. Use `--resource-max-reread-ratio 0` to hold edits that would disturb a cached suffix while under budget. Watch `REFETCH`, `RESHELD`, `RECWRITTEN`, `RECDROPPED` and `RECREJECTED` in the flags and inspect `compaction_diagnostics` for counts. The offline judges use scripted answers and send no data to an external model.

Programmatic callers pass `CompactionOptions(...)` through `StrategyOptions(compaction=...)`. Existing record, user-summary, fold, coverage and chain controls remain available. Each option and the installed CacheBench, compaction and framework versions become part of the recorded cell identity. Schema 23 records also contain `compaction_diagnostics`, including forced-call failures, ignored pins, summary replay/skips and final recall-disabled state. Older records remain readable with unknown new settings and diagnostics; they are grouped separately.

Each completed provider attempt is metered, including an attempt rejected and retried by recall middleware. Independent probes restore the complete supported strategy, middleware and gate state, including pin disablement and summary backoff. Costs from older schemas can undercount internal retries and should not be pooled with new runs.

### Record reduction and background merges

The composed row supports `--record-budget-share` (default `0.5`, or `none` to disable the share), `--chain-seconds` (default `30`, or `none` to disable the admission deadline), `--record-merge-split-depth` (default `2`) and `--rewrite-gain-fraction` (default `0.1`). A rewrite must save that fraction of its source records and satisfy the existing value-coverage check. Zero gain permits any smaller answer. Zero split depth disables smaller retries after a lossy or truncated batch.

Pass `--background-record-merges` to `cachebench_live` to prepare record merges during tools on `tool_and_user_summary_anchored`. Both agent kinds support it with memory, round-trip or restart sessions, original-history replay and streaming. Other strategy rows keep their existing execution path. A completed answer must still pass the foreground checks. A cached session can retain late work across runs. With `--defer-stored-chain` the next sending pass can wait for work handed off by the stored pass. The synthetic tools require no approval, so the harness approval wrapper is disabled.

Use `--tool-delay-seconds 1` to give each synthetic lookup one second of asynchronous work during which a background merge can complete. The default is zero; immediate tool fixtures may leave little opportunity for overlap. The delay applies equally to every live comparison row and is recorded with the controls.

Schema 25 records these controls in the cell identity and adds `chain_timeouts` (`CHAINTIMEOUT`), `records_reshaped` (`RECSHAPE`) and `calls_resumed` (`CALLRESUME`) to diagnostics. Diagnostics also state whether background merging applied to the row and count `summarizer_requests_cancelled`. A cancelled request without returned usage makes pricing incomplete; it is not counted as free. Tests use deterministic local models to verify lifecycle and state behavior. Live provider cost, quality and latency comparisons require a separate benchmark run.

For schema 26, add `--record-merge-diagnostics` to an ordinary composed run to retain pressure, eligibility, batch admission and foreground/background outcomes. The diagnostics store counts and bounded samples without record text or fingerprints. Use `--qualify-record-merges` for the separate [live merge workload](https://github.com/sokolaidev/maf-extensions/blob/main/docs/compaction/cachebench.md#live-record-merge-qualification). It requires a checkpoint merge that preserves its planted source values and appears in a subsequent model call. Background qualification requires foreground application of the answer prepared during the checkpoint lookup.

### Superseded files

The `files` transcript preset is a scripted file-editing conversation in twenty-two model calls: three files written, read, sliced with `file_access_read_lines`, edited with `file_access_replace` and `file_access_replace_lines`, overwritten, and one write that fails. A grep reports all three files. A benchmark batch tool then appends a requested suffix to two files and reports the third as identical. Each file's first line carries a value marker, every version its own, so each copy goes stale at a known point. Its user turns name only the operation and the file, so every value lives in tool data and the survival columns measure what compaction kept of it. Its tool results are produced by running the script against the same in-memory file tools the live scenario uses, so a partial edit changes only its line there too. Its closing question asks for every file's current value, and `cachebench_recall --scenario files` scores each file three ways: `current`, `stale` (an earlier version, or the body of the failed write) and `missing`, so a stale read kept in context and a current copy dropped read as different failures. Each file is scored on its own `file: value` part of the answer, so a value given under another file's name does not count for it.

The `superseded_resource` row runs `SupersededResourceCompactionStrategy` over the framework's file tools on every pass. `--resource-tools maf_file_access` gives the composed `tool_and_user_summary_anchored` row the same stage, which runs once the prompt crosses the trigger and then stays on; `none`, the default, leaves the row as it was. Every row reports `RESSHORT:<n>` results shortened, `ARGSHORT:<n>` arguments shortened and `RESCHARS:<n>` characters reclaimed, kept on each seed record from schema 29. Schema 30 also records `READHOOK` for newly shortened results whose identities came from a read hook and `CHANGEHOOK` for those made stale by at least one hook-reported change. A search result can count in both. `cachebench_live --scenario files` runs the same script against a live model: each seed turn tells the model which file call to make, with the body to write or the values to change in the turn itself, and pins that tool, the tools operate on a shared in-memory store, and each file body is `--tool-result-tokens` long (the fill and lookup sizing flags do not apply). The closing question is scored against what the store holds at the snapshot (a file left holding no planted value can never score current), the main accuracy column included, and the flags column reads `FILES:<current>/<stale>/<missing>/<corrupted>` over every probe answer. A file whose entire stored body is a compaction notice scores `corrupted` regardless of the answer. Schema 31 records that count. Earlier records show `?` for it. Because those user turns carry the bodies and values, a live cell's survival columns do not isolate tool data the way the prerecorded preset's do; read its FILES and stage counts for the effect. On the default `recall` scenario the lookup tools are not file tools, so `--resource-tools` finds nothing to shorten there.

## Reading the table

Rows that keep at least `--min-correctness` of the control's accuracy come first, cheapest first; the rest follow below a line. The columns to read, in order:

- `seed$` is what the conversation cost, the strategy's own summariser calls included and the probes left out. The ranking and the verdict are on it.
- `seed$+-` is the spread between the cheapest and dearest seed. A gap smaller than this is not a result, and the verdict line says `NOT SUPPORTED` when that happens.
- `seed hit%` is the share of the conversation's input the provider served from its cache, probes excluded. This is what compaction did to the cache.
- `facts` and `lost` are the planted facts that survived into the compacted context, and the ones compaction removed.
- `acc1` and `acc2` are the model's accuracy on the scoped and the combined closing questions, asked from the same restored snapshot.
- `dq` marks a row that sent a prompt larger than the window it stood in for. A cell that disqualifies at all leaves the ranking.
- `flags` is where a row says it is not measuring what its name claims. Read it before the money columns.

The full option reference, the flags legend and the measurement design are in the [benchmark documentation](https://github.com/sokolaidev/maf-extensions/blob/main/docs/compaction/cachebench.md), and the findings in the [compaction overview](https://github.com/sokolaidev/maf-extensions/blob/main/docs/compaction/README.md).

## What it depends on

`agent-framework-core`, pinned to one minor because the benchmark reads the framework's private `_compaction` helpers; `maf-compaction` for the strategies it was built to measure; and `httpx` for the advisor's price lookup. The provider clients are extras.

## Licence

MIT. See the [LICENSE](https://github.com/sokolaidev/maf-extensions/blob/main/LICENSE).

All commands default to the dependency-free estimator. Install the `tiktoken` extra and pass `--tokenizer tiktoken` for BPE counts. Explicit price rates must be finite and non-negative.
