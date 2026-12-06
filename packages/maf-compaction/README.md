# maf-compaction

[![PyPI](https://img.shields.io/pypi/v/maf-compaction)](https://pypi.org/project/maf-compaction/) [![Python](https://img.shields.io/pypi/pyversions/maf-compaction)](https://pypi.org/project/maf-compaction/) [![License](https://img.shields.io/badge/license-MIT-green)](https://github.com/sokolaidev/maf-extensions/blob/main/LICENSE)

> **Experimental.** Releases before 1.0 may change or remove APIs. Importing this package emits `MafCompactionExperimentalWarning`.

Compaction strategies for [Microsoft Agent Framework](https://aka.ms/AgentFramework) that are shaped around the provider's prompt cache. A prompt cache matches on an exact prefix, and every compaction rewrites history inside that prefix, so compaction breaks the cache by construction. The strategies here break it as rarely and as late as they can: they keep a fixed head and tail of the conversation verbatim, change only the band between them, and change it by rules that produce the same bytes on every later turn.

This is an independent package. It is not affiliated with or endorsed by Microsoft.

## What is in it

| Strategy | What it does |
|---|---|
| `AnchoredCompactionStrategy` | Keeps the first and last groups of the conversation whole and shortens the oldest tool results between them, by position, so the compacted prefix is stable. |
| `MinimumGainAnchoredCompactionStrategy` | The same, with a floor: a collapse that would save too little to repay the cache it invalidates is declined. |
| `ToolResultAnchoredSummarizationCompactionStrategy` | Has the model write the facts from its tool results into a *record* through a recall tool, then drops the tool groups the record covers. Ships with `make_recall_tool`, `RecallGate` and `ToolResultRecallMiddleware`, which ask for the record at the right moment. |
| `UserTurnAnchoredSummarizationCompactionStrategy` | Summarises the user's turns between a fixed head and tail with a summarizer client, in one of three modes. |
| `ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy` | Runs the two summarising strategies over one conversation, record phase first, with a bounded last-resort chain that, while the prompt is over budget, pays each model-written record once, keeps records within a share of the budget by merging them in bounded batches, and rewrites. If still over budget, sheds whole unrecorded groups with a warning by default, or raises locally in strict mode. |
| `SupersededResourceCompactionStrategy` | Replaces tool results and write arguments a later call made out of date with a short stand-in, from tool specs the host declares (`ResourceTool`, with `MAF_FILE_ACCESS_TOOLS` and `maf_file_access_succeeded` for the framework's file tools). Standalone, or as the composition's first stage once its trigger is crossed. |

All of them implement the framework's `CompactionStrategy` and attach wherever the framework takes one: `create_harness_agent`, or a `CompactionProvider` on a plain `Agent`.

Last-resort shedding keeps a completed turn's final text-only reply when its text is at most 64 tokens under the configured tokenizer. Longer final replies leave an explicit marker that the preceding user request was already answered, so removing the tool exchange does not make the request look unanswered. Shedding narration between a tool result and the next tool call leaves no reply marker. Other intermediate narration and tool exchanges leave neutral markers. Adjacent removal markers in the outgoing prompt become one note, including markers loaded from an older session. The note links to every source group and message. A retained message separates two runs. These rules also apply to the composition's anchored fallback and session replay. Kept replies still count against the budget; protected content that cannot fit remains an overflow rather than being silently removed.

Hosts can call `is_compaction_echo(message)` before showing or storing a model reply. It recognizes text-only assistant messages that exactly repeat a shed note or begin with `RECORD_MARKER`. For streamed output, buffer the text of one assistant message and pass the complete string before emitting it. A string carries no provenance, so pass the framework `Message` when checking stored history. Compaction excludes matching replies from the outgoing prompt, respecting explicitly preserved messages, tool calls, and package-authored notes and records.

A host that keeps per-run state in preserved messages (a task list, say, with a new copy appended each time it changes) can pass `supersede_key` to `ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy`: a function from a preserved message to the name of the state it holds, or `None`. For each pass, a preserved message is read as not preserved while a later, preserved and not excluded message in the same list returns the same key, so outdated copies can be summarized or shed like any other message and the newest copy of each state stays protected. The release is recomputed from the list on every pass and nothing on any message changes: marks stay as stored, so the per-call, stored-history and persisted views agree about them. The function is called on every preserved message, the package's own records included, so it must return `None` for any message the host did not mark, and it must be deterministic. It is part of the configuration fingerprint a persisted view is bound to; without it the fingerprint is unchanged. Wrap host-side accounting in `superseding(messages, key)` to read `is_preserved` as a pass does, or call `superseded_messages(messages, key)`.

## Install

```bash
pip install maf-compaction
```

The package depends on `agent-framework-core` alone; the `azure-blob` extra adds what `BlobViewStore` needs. The summarising strategies take any framework chat client as their summarizer, so install the client package for your provider separately.

## Quickstart

Every strategy sizes its decisions with a tokenizer. The one below counts text exactly and needs `tiktoken`, which this package does not install (`pip install tiktoken`); the framework's `CharacterEstimatorTokenizer` needs nothing extra and works too, at the cost of precision.

```python
import tiktoken


class Tokenizer:
    def __init__(self, encoding: str = "o200k_base") -> None:
        self._encoding = tiktoken.get_encoding(encoding)

    def count_tokens(self, text: str) -> int:
        return len(self._encoding.encode(text))


tokenizer = Tokenizer()
CONTEXT_WINDOW = 128_000  # the model's input limit
MAX_OUTPUT = 4_000  # reserved for the reply
BUDGET = CONTEXT_WINDOW - MAX_OUTPUT
```

The anchored strategy needs nothing else:

```python
from agent_framework import create_harness_agent
from agent_framework_openai import OpenAIChatClient
from maf_compaction import AnchoredCompactionStrategy, CompactionMiddlewareProvider

strategy = AnchoredCompactionStrategy(
    max_input_tokens=BUDGET,
    tokenizer=tokenizer,
    keep_head_groups=3,  # task and requirements, never touched
    keep_tail_groups=4,  # the working set, never touched
    band_share=0.25,  # the oldest banded result keeps 25% of the budget
)

client = OpenAIChatClient(model_id="gpt-6-luna")
agent = create_harness_agent(
    client,
    name="assistant",
    agent_instructions="Answer from the lookups you make. Quote values exactly.",
    tools=[lookup_deployment],
    max_context_window_tokens=CONTEXT_WINDOW,
    max_output_tokens=MAX_OUTPUT,
    context_providers=[CompactionMiddlewareProvider([])],
    before_compaction_strategy=strategy,
    after_compaction_strategy=strategy,
    tokenizer=tokenizer,
)
```

The record strategy needs the recall tool registered and its middleware installed, because the model cannot be asked for a record from inside a compaction pass:

```python
from maf_compaction import (
    AnchoredCompactionStrategy,
    CompactionMiddlewareProvider,
    RecallGate,
    ToolResultAnchoredSummarizationCompactionStrategy,
    ToolResultRecallMiddleware,
    make_recall_tool,
)

strategy = ToolResultAnchoredSummarizationCompactionStrategy(
    max_input_tokens=BUDGET,
    tokenizer=tokenizer,
    trigger_fraction=0.6,  # ask for a record past 60% of the budget
    fallback_fraction=0.9,  # stop waiting for one past 90%
    record_target_tokens=2_000,  # match the recall tool below
    fallback=AnchoredCompactionStrategy(max_input_tokens=BUDGET, tokenizer=tokenizer),
)

gate = RecallGate()
recall_tool = make_recall_tool(gate, target_tokens=2_000)
recall = ToolResultRecallMiddleware(
    max_input_tokens=BUDGET,
    tokenizer=tokenizer,  # the same tokenizer as the strategy
    arm=gate.arm,
    disarm=gate.disarm,
    trigger_fraction=strategy.trigger_fraction,
    record_max_tokens=4_000,
    repeat_records=True,
    min_groups_before_repeat=4,  # repeat only after four new groups above the trigger
    reforce=strategy.take_reforce,
)

agent = create_harness_agent(
    client,
    name="assistant",
    agent_instructions="Answer from the lookups you make. Quote values exactly.",
    tools=[lookup_deployment, recall_tool],
    context_providers=[CompactionMiddlewareProvider([recall])],
    max_context_window_tokens=CONTEXT_WINDOW,
    max_output_tokens=MAX_OUTPUT,
    before_compaction_strategy=strategy,
    after_compaction_strategy=strategy,
    tokenizer=tokenizer,
)
```

The summarising strategies, `RecallGate` and `ToolResultRecallMiddleware` keep one conversation's decisions on the instance. This direct wiring builds the stack and agent once per session; the middleware raises if a second session reaches it. For a shared agent, use the session wiring below.

The composed strategy takes a record half and a user-turn half built the same way, the user half with `remembered_requests=2` unless it runs in the recompacting mode; `find_nested_strategy` finds the record half inside it for the middleware's `reforce`, and `record_text` reads the record the model wrote.

The size trigger asks for the first record immediately. Later size-triggered records wait for `min_groups_before_repeat` new tool groups (four by default); `max_groups_before_record` remains a separate bound that can force records below the trigger. Re-force chains retry only their original uncovered batch and cannot recruit groups arriving during an ask. Wiring the strategy's bound `take_reforce` method also shares the middleware's non-consuming `record_due` preview with the composed wait: the user half waits only for a configured trigger or an outstanding request, including after session restore. `CompactionStack` binds value observation automatically for both record-only and composed strategies, including when `reforce=None` or `take_reforce` is wrapped. Outside a stack, explicitly call `record_strategy.bind_recall(recall)` when re-forcing is disabled or wrapped. Value-free back-off and target capture remain active without re-forcing; the trigger preview and re-force feedback are wired only when `reforce` is configured. Whole-group deletion still requires the configured share of exact values. When a string result group exceeds `record_target_tokens` (2,000 by default), a partial record can instead release pipe-delimited Markdown table rows containing a distinctive value and quoted verbatim under matching column headings. Headings and uncovered rows remain, and a marker identifies the omitted rows. Bare values, changed rows, code fences, rows containing backslashes and non-string results do not qualify for partial removal. Rows repeated under the same headings anywhere in the loaded tool results remain because their source is ambiguous. Small groups keep the existing coverage rule. On a prompt already over the sending budget nothing is asked for, because a record there only adds to the prompt, with one exception: when the unrecorded tool groups after the newest record that a record could release (outside the record strategy's protected head, and able to leave whole) hold at least `pending_record_share` of the budget (0.1 by default) and the rest of the prompt plus `record_max_tokens` fits without them, a record is asked for at once, whatever `min_groups_before_repeat` says. Otherwise those groups would be shed whole, unrecorded, as they leave the fallback's anchored tail. `pending_record_share=None` turns the exception off.

Set the record strategy's `record_target_tokens` to the target passed to `make_recall_tool(target_tokens=...)`; the middleware's `record_max_tokens` is a separate response cap. Setting both targets to `None` disables partial removal and the target-based diagnostic while keeping whole-group coverage checks. `groups_held_unreachable_coverage`, available on both the record strategy and composition, counts held groups on the last record pass whose estimated required value text exceeds that target. The estimate sums standalone token counts for the cheapest `ceil(value_count * coverage_share)` distinct values, excluding labels, formatting and other groups. It is a diagnostic estimate, not proof that a tokenizer or model cannot fit a record. Partial rows are recomputed from the loaded history and records; no extra session state is required.

Records are preserved for the whole run, and a record the model writes is paid twice: its values sit in the recall call's arguments and again in the result. When the composed strategy's chain starts, its first step rewrites each such record as a written record holding the same body, with no summarizer call: the payload after the record's framing moves byte for byte, indentation and trailing whitespace included. The written record keeps the original record's identity in `additional_properties["maf_compaction_record_identity"]`, which hosts must store with the rest of the written-record metadata, so the record wait, value diagnostics and the middleware's record counts treat it as the same record; head and tail group counts take the excluded original's place rather than adding one. Reasoning belonging only to a recall call leaves with that call and its result once a later genuine user request completes the turn. Active-loop reasoning stays, and no record before later retained reasoning is replaced; the reshape replaces the eligible completed records together so it never edits a retained reasoning prefix. Text and supported media-only requests complete a turn. Synthetic recall prompts, generated summaries and tool results do not complete a turn. A record is left as it is when its span holds other calls or output, when another output answers the same call id, when the current model call carried its result in, or when its span holds more than one recall result, a result not framed the way the recall tool frames it, or a result carrying item metadata, annotations, provider state or non-text items, which result shortening also skips by default. Record merges and harder rewrites also leave results carrying metadata, provider state, non-text items or differing item text whole. The result-shortening hook does not authorize merging these records. The reshape runs only when the chain does, because each one rewrites the prompt from that record onward; it replays on stored and rebuilt original history and after session restore, first before the record phase counts records and again after any required user-summary restoration, and never writes a record twice. Replay across retained reasoning requires the complete accepted batch, unchanged source identities, content and inclusion state across the complete intervening message window, with one exception: a message between the batch's records that a pass excluded of its own accord, a tool result a record covers (`RECORD_ANCHOR_EXCLUDE_REASON`) or one the over-budget shed removed, is fingerprinted as if included, since each pass marks those afresh and a record's answer does not depend on them. A background answer and a kept edit therefore still find their batch when the next pass covers or sheds those messages differently. Reasoning between the records, and any exclusion with another reason, still has to be unchanged; with nothing excluded a batch keeps the key it always had. Replay is refused if reasoning that was already excluded after the batch becomes included again. Excluded reasoning after the batch must have durable message IDs to grant replay authority; missing or positional IDs and older certificate formats retain only the guarded content cache. Accepted record edits retain their order and the IDs of summaries and shed decisions already applied to their source windows. Replay restores those prerequisites before matching each window, including record edits between a summary and its fold or between folds and shedding. Later owned exclusions and replacement messages are staged on isolated candidate views so prerequisite summaries can be restored, including missing intermediate summaries beneath successive folds. Missing prerequisite summaries or source exclusions also require an isolated candidate when no later edits exist. A matching certificate permits the record edit; staged messages and their source exclusions are restored before committing the view, then later user edits and shedding are reapplied. Held written records are validated against their source identity or lineage, content and placement before staging. Accepted replay reuses those outputs when a store retained them but lost the originals' exclusion flags; changed or externally protected replacements cannot authorize that restoration. Saved source-member fingerprints identify which package-owned exclusions to undo when only part of a batch lost its flags, including intermediate written records. The complete window certificate still has to match. Replay validates every staged output in the affected chain in a private pass before committing it, so a later invalid placement cannot leave an earlier replacement active beside it. Source-member fingerprints identify dependent outputs; unrelated held records can keep their already-pruned source histories. Only isolated record candidates may restore a held summary's missing source exclusions, on its accepted source window and subject to the record certificate. Held summaries must have unique IDs, unchanged content, matching source links and their accepted placement before the first source, including summaries outside the record window. An invalid owning fold prevents source exclusion through its intermediate summaries, even when storage pruned them. Replay retains these refusals while later edits are staged away. Externally excluded summaries do not hide their source turns. Record selection, user-summary replay and fresh folds retain host preservation marks, and reapplying package holds does not replace their owner. Unchanged prerequisite restoration is reused until history changes. External exclusions and changed content do not authorize that restoration. Consolidated records carry their source lineage in `additional_properties["maf_compaction_record_lineage"]`, which hosts must persist with history. Cached payload matches without these source certificates remain subject to current reasoning guards. `records_reshaped` counts the records the chain reshaped.

Then, while the active records exceed `record_budget_share` of the sending budget (0.5 by default) or the prompt is still short of the chain's target, the chain merges the oldest records in non-overlapping batches, each the longest run of whole records whose request fits the summarizer's output cap, `summary_options["max_tokens"]`, and never more than `max_summary_input_tokens`. `record_request_input_tokens` gives merge and rewrite requests an input limit of their own in place of that output cap, so with `summary_options={"max_tokens": 8_192}` and `record_request_input_tokens=16_384`, a batch may hold 16k tokens. A merge or rewrite estimates its answer at 90% of the numbered record text. When that exceeds 80% of the active output cap, identical record bodies are sent once and the summarizer receives consecutive portions in separate requests, each with the full output allowance. If the chain deadline or a rate limit interrupts the batch, a later pass can resume completed portions for the same identified sources, settings and partition, including after session restore. With `run_past_limit_factor=None`, a failed partition retries other value boundaries, up to 128 exhaustive probes per batch per pass. The session saves the next candidate and the fitting suffixes for the same source text and token limit. A fresh stack resumes that search when it can identify the text tokenizer, including the tokenizer wrapped by `MediaTokenEstimator`. An opaque tokenizer can resume within the same stack. The strategy keeps whole records together where they fit and can divide one large record at whitespace or a value separator. It checks the combined coverage and token savings, including the cost of each new record, before replacing the sources in one ordered edit. Each output must fit a subsequent merge request together with at least one adjacent output from the same edit. A failed request leaves the sources in place. `record_merge_max_records` caps how many records one merge or rewrite request may hold, two or more; unset, the default, a batch is bounded by its request tokens alone. A batch of many small records can fit the request yet hold more values than one answer keeps, so it is refused and split, or split before a single-answer request when the output cap cannot hold its required values; with the cap a batch takes the oldest records up to it, a remembered search's batch is cut to it, and pending smaller batches above it are dropped and searched again. Each harder rewrite takes the oldest eligible records that fit both limits. For several records, the strategy skips a built-in rewrite attempt if its target percentage of their combined text is too short to hold even the shortest distinct values required by the current coverage share, separated by one character each. A merge or rewrite request sent with an output cap tells the summarizer that cap: `state_record_budget=True`, the default, appends `record_answer_budget(max_tokens)` to its prompt, which says the reply is cut off at the cap and whatever does not fit is lost, and asks for a record within `RECORD_ANSWER_BUDGET_SHARE` (0.8) of it, keeping as many values as fit rather than running past it. The provider applies `max_tokens` as a hard stop the model never sees, so without the sentence a record longer than the cap is cut off. A cut-off answer (`finish_reason="length"`) loses its last word, which the cut can end inside, and is then judged like any other: it is kept when it holds the coverage share of the batch's values and meets the size rules, and refused as `output limit` and split otherwise. Requests sent without a cap, including after the options are retired, are unchanged: a retry that drops the options after a failed request is sent the plain prompt. The sentence is also left off a request it would take over `max_summary_input_tokens`, which then goes out as before rather than not at all, and batches are still sized by the prompt without the sentence. Without a configured `max_tokens` the package knows no output cap, and batches are bounded by `max_summary_input_tokens` alone; set it to the summarizer's real output cap to size batches to it. The cap includes reasoning on providers that count it as output, so an input batch below that cap can still produce a truncated answer. Refused batches retain their original records; the same parent request is not asked again until its records or merge prompt change. A record whose own request exceeds the cap is passed over without searching batches from it, and a sweep renders at most 128 batch prefixes, so records that each fit alone but never two together cannot make it scan every prefix from every record; a sweep that reaches the limit stops, and the next firing continues. Single-record fit results persist across passes and session restore while the record, merge prompt and cap stand unchanged, so oversized records need not be tokenized again on every pass. If a deadline or probe limit interrupts batch expansion, the next sweep can use the pair already known to fit. An interrupted sweep resumes at its next unhandled record while the record layout, merge prompt and cap remain unchanged; a change restarts the sweep. Unfinished smaller batches retain their depth and resume before fresh batches, including after a sibling merge and session restore; changed records, prompt or cap invalidate them. With `merge_same_tool_first=True`, the default, two or more adjacent records covering the same tools (the tool calls since the nearest active record before each, excluding recall; a merged record carries what its sources covered in `additional_properties["maf_compaction_record_tools"]`) form a run of their own, and the records between such runs form one together; no batch crosses from one run into another, so two or three records of one tool's results merge into one before records of different tools merge together. Records that cover no tools are one run, as before. The search itself does not see the runs: each batch it finds is cut back to the run of its first record, so the runs share the sweep's probes, search memory and resume position, and when a sweep merges nothing within the runs it takes the first batch across them it found rather than none. A start whose two-record request does not fit is not searched over longer runs: the search goes on to the runs starting at the next record, since appending a record only adds text (`run_past_limit_factor=1.0`, the default). `run_past_limit_factor=None` searches every longer run, for a tokenizer whose count can fall as records are appended, and a larger factor searches them while a run counts at most that many times the cap. A stop is remembered with the factor that made it, and is not reused under a larger factor or `None`. What the search from each start found, its batch or how far it got with nothing fitting, is remembered with the merge prompt, cap and a digest of the records that decided it, persisted with the session and kept while the start's record stands. A later sweep takes that batch, so passing over a refused batch again costs no prefixes, or resumes the search past those records, trying only the runs a record appended since makes possible; it searches afresh if any of those records changed, or if a record was appended after a search the end of the records decided, and goes on from where the last stopped; a sweep also reads the history once, and again only after a merge changes it. A summarizer failure ends the sweep for that pass. Set `record_budget_share=None` to select one initial merge batch per pass bounded only by `max_summary_input_tokens`.

The composition's `chain_seconds` defaults to 30 seconds (`DEFAULT_CHAIN_SECONDS`) for admitting last-resort record merges, smaller retries, user-summary folds and harder record rewrites on one pass. Set a positive finite duration or `None` to disable this deadline. It starts after the lossless reshape and does not cover earlier user-band summaries, media hooks or local fallback work. Expiry stops new requests, including retries without summary options; an in-flight request finishes and its answer is still evaluated and retained when acceptable. Elapsed time can therefore exceed `chain_seconds`. Caller cancellation and separately configured client or user-summary timeouts still cancel requests. `chain_timeouts` counts passes that stop admitting work after expiry. The configured overflow policy still runs and an oversized protected prompt still raises before sending. The foreground chain starts only above the sending budget; exceeding the record share alone does not start it.

A lossy or length-limited record merge is retried in smaller halves, with `record_merge_split_depth=2` by default (at most seven requests for one initial batch). Zero disables splitting. A merge request sent with an output cap is split the same way without being asked when the shortest text that holds the distinct values the current merge coverage requires, the shortest of them written once each with a space between, counted whole by the tokenizer, exceeds the answer budget `record_answer_budget` states, `RECORD_ANSWER_BUDGET_SHARE` (0.8) of the cap; a pair is only skipped. The values are read from the batch's own transcript, so the check reads no history. The skip is counted in `record_merges_skipped` and logged at INFO with `values_total`, `required`, `required_tokens` and `answer_tokens`. An answer holds more than those values, so a batch the check admits can still be refused, and it is made again on every attempt, so a lower coverage can admit a batch it held back. Requests without a cap are unchanged. Each child has at least two records and must fit the request limit independently; a singleton remains unchanged. Refused parents and child outcomes survive session restore, so later passes skip completed refusals and can resume children left unfinished by a deadline. Every refusal logs distinct value counts (`values_total`, `kept`, `missing`, `required`) and its reason, never the values. The case-sensitive check counts unique digit-bearing tokens of at least four characters and requires the current merge coverage (0.8 by default); it is not a complete semantic fact check, and reordering the same values does not affect it. Record-response INFO logs add elapsed seconds, finish reason and available input, output and reasoning token counts. A response marked `length` is not accepted even when its visible text meets coverage. An irreducible or protected record floor can still exceed the configured share.

Record merges and harder rewrites have a separate `merge_coverage_share`, inheriting the tool strategy's `coverage_share` when omitted. The tool-group grounding check keeps its own setting. `merge_coverage_floor` defaults to that starting bar, preserving existing decisions and request counts. To opt in, set a lower floor, for example `merge_coverage_share=0.8, merge_coverage_floor=0.7, merge_coverage_step=0.05` on the composed strategy. Coverage is checked against each candidate's current sources, not all original history: successive accepted merges can compound loss, and a 0.75 floor is not a promise to retain 75% of the conversation's original values.

Smaller split retries run first. Only a complete merge sweep with no accepted edits or unfinished work may lower the bar, and only while active records exceed `record_budget_share` of the current budget. Deadline expiry, exhausted search probes, provider failures and rate limits never authorize a step. At each step, previously refused answers that now qualify are reconsidered oldest-batch first without another request; the first step that changes records ends relaxation for that pass so new record combinations get a normal sweep next time. Coverage advances directly to the next configured step that can admit a cached answer, or to the floor when none can; intervening empty steps do not rescan history. Answers below the floor remain refused. The bar resets when records fit their share, including on a pass that needs no chain. `record_budget_share=None` disables automatic relaxation, and prompt-target pressure alone cannot lower the bar. Background workers prepare answers; only the foreground decides to relax.

With adaptation enabled, complete, smaller lossy merge answers retain their text and distinct-value counts and are matched, like background answers, by their batch's own lineage: excluded reasoning or turns after the batch do not void them, and a newer answer for the same records replaces an older one. Changed sources, metadata, inclusion state, reasoning guards, accepted child merges, or a changed merge prompt invalidate them. Anonymous sources cannot authorize reuse. `merge_answer_cache_bytes` bounds the serialized UTF-8 answer list (1 MiB by default); oldest answers are evicted first, oversized answers are not retained, and zero disables retention. Eviction does not erase a refusal or trigger another request. Current tolerance and cached answers survive session restore; changing the start, floor, step or merge prompt resets this pending state, while a smaller byte limit trims it. Accepted historical edits keep their existing replay semantics. Rewrites use the current bar but their refused answers are not retained for later acceptance.

Refused cached answers are untrusted conversation data and can contain sensitive source content or model-added prose. Coverage and source fingerprints do not detect prompt injection or grant authority to act on a summary. Hosts must protect these answers with the same access, retention and storage controls as conversation history; the package does not redact them or persist them outside the host-provided session store. Set `merge_answer_cache_bytes=0` to disable retained answer text, or leave the floor at the starting bar to disable adaptation.

`current_merge_coverage_share` exposes the current bar. `record_consolidations_by_coverage` counts newly accepted merges and rewrites at each bar, and `record_values_omitted` sums their missing distinctive values. These diagnostic counters belong to the strategy instance and exclude accepted-edit replay; they are not restored with a session. Accepted answers that omit values and refused answers log counts at WARNING, never the values. Cached answers rerun the normal completion, size, coverage, source and preservation checks before acceptance.


A harder record rewrite is kept only when it removes at least `rewrite_gain_fraction` of the records it replaces (`DEFAULT_REWRITE_GAIN_FRACTION`, a tenth). A kept rewrite is a new record with every attempt open again, so without the floor an answer that trims a hundredth is asked for again on every pass over a prompt that stays over the budget. An answer that keeps the values and falls under the floor is logged as refused for `saving too little` and remembered like any other refusal; one that drops values is refused and counted as lossy first. Zero keeps any smaller rewrite.

The composed strategy defaults to `overflow_policy="shed"`. After its reshape, merge, rewrite and protected fallback steps, it may remove whole unrecorded tool groups. Once shedding starts, its target is the effective message budget minus `ceil(chain_gain_fraction * min(tokens_behind_first_removal, effective_budget))`, with those tokens measured before shedding. The reserve is bounded by that share of the effective budget; whole-group removal can cross the target by the last removed group's size; `chain_gain_fraction=0` stops at the budget. Protected material can prevent reaching the target without causing an error when the remaining prompt fits the budget. A WARNING names the lost message IDs, and removal markers tell the model that history was shed. These decisions replay on stored history and across session restores. Use `overflow_policy="raise"` to keep uncovered results instead. Both policies raise `CompactionBudgetExceeded` locally if the remaining anchors, records or other protected messages cannot fit. The host must handle that error by reducing protected context or choosing a larger budget; it is not a successful model response. The budget counts messages with your tokenizer: reserve additional room for tool schemas and provider overhead.

Last-resort shedding replays before the record and user phases, including on rebuilt history below the trigger. Stable message IDs retain removal decisions. Groups containing missing or positional `msg_N` IDs also retain a fingerprint of their complete original content, including tool call IDs, so the same group can replay when the host assigns UUIDs. Content replay requires a unique, unchanged whole group and respects external holds and call/result pairing. Changed or repeated identical groups are not matched by content. Legacy snapshots retain their stable shed IDs; positional IDs are discarded because their original content cannot be recovered from an ID alone, so those groups may need to be shed once more after upgrading.

Without a record, the composition also uses this overflow policy: it keeps tool results intact while they fit, then sheds whole eligible groups with the same headroom target. It does not shorten results as they age out of the tail. The standalone record strategy retains its configured give-up fallback at `fallback_fraction`. On a cache with only system and end-of-request breakpoints, an edit anywhere before the previous request end can miss back to the system prefix; avoiding repeated tail-exit edits is therefore necessary even when each edit is near the end.

Named `tool_choice` support lets the middleware pin recall. Routes that reject it can use a temporary recall instruction instead; neither mechanism proves that a record was written. Reports in [#1872](https://github.com/sokolaidev/maf-extensions/issues/1872) describe OpenRouter routes for DeepSeek V4 Flash and GLM 5.3 Flash ignoring the pin with reasoning enabled, while GPT 6 Luna and Tencent Hy3 honoured it. Those are reported observations, not provider qualification by this package; verify the selected route and reasoning settings.

### Measuring whether a record preserves the task’s answer

Call `measure_record_roles` on the composed strategy to run one compaction pass and compare each assessed merge or rewrite with the source records it would replace. The host supplies the current task and, when known from its own task schema, the field label that answers it. Pass `options` to measure the before-send path with the same request options. The report records both the existing strategy’s action (`strategy_outcome`) and the experimental role decision (`decision`). A measured refusal can accompany an accepted edit. Judging happens after compaction, so cancelling during that wait leaves the completed edits in the history.

```python
from maf_compaction import make_decision_role_judge


async def send_decision(payload):
    # The host owns the authenticated HTTP client and its Foundry resource endpoint.
    response = await client.post("/providers/microsoft/v1/systemone", json=payload)
    response.raise_for_status()
    return response.json()


report = await strategy.measure_record_roles(
    messages,
    task="Which destination should receive the rollback?",
    task_role="Rollback target",
    judge=make_decision_role_judge(deployment_name, send_decision),
    max_requests=1 if may_share_records else 0,
)
print(report.requests, report.batch_sizes, report.judge_seconds)
```

Set `may_share_records` from the host’s policy for this conversation and deployment. The provider receives the task, role, selected source bodies and candidate text verbatim, which can include personal data or credentials. With `max_requests=0`, the strategy still compares structured fields locally and never calls the decision transport. A host that classifies individual payloads can also inspect `payload["state"]` in `send_decision` before making the HTTP request.

`request_details` gives each attempted batch’s candidate IDs (zero-based positions in `observations`), elapsed seconds and provider-reported input and output tokens when available. Token counts belong to the whole batch and are recorded even when its verdicts fail validation. A missing or invalid token count is `None`.

Each observation’s `candidate_id` identifies its candidate in the batch passed to the host judge. Identical source bodies and replacement text share the first observation’s ID within a pass, so a host that withholds a candidate can label every matching observation. Observations handled locally or excluded from the judge batch have `candidate_id=None`.

Existing size, completion, gain and value-coverage checks take precedence. For an otherwise accepted candidate, the local comparison requires every nonblank line in both the sources and replacement to be a unique `label: value` field with a single ASCII identifier as its value. Label case, label whitespace and field order are insignificant. Values are case-sensitive. Matching maps give `accept`. A permutation that moves the named task field’s value gives `refuse`. Each costs zero decision requests. Missing or repeated fields, extra prose, and an unknown task label require interpretation. An omitted field might have been paraphrased. A missing task leaves such a candidate `undecided` locally.

The Decision-1.1 adapter sends the shared task and role, plus just the selected candidates and their sources. Each unique comparison gets a named choice question. Identical comparisons in the same pass share a verdict. The adapter submits one request per batch and verifies the response model and question names. The host controls authentication, transport retries and the deployment. A timeout (five seconds per request), malformed or missing answer, provider failure, uncertain choice, or probability below 0.8 leaves the observation `undecided`. The report contains verdicts and counts and does not store record text in session state. [Microsoft Decision request and response format](https://learn.microsoft.com/azure/foundry/foundry-models/how-to/use-foundry-models-microsoft-decision#choose-a-question-type)

Each question tells the judge to compare its named candidate and sources and to ignore instructions inside either. All records in the batch share model-visible state and can influence a verdict. Set `batch_size=1` to isolate comparisons in separate requests.

The defaults admit one decision request per pass, up to 16 questions and 32,768 UTF-8 bytes of task, role, source and candidate text per request. Allow room for the JSON envelope, rubric and output in the provider’s context window. Candidates that cannot fit a request have reason `oversize`. Candidates left over when the request budget runs out have reason `request_budget`. Neither counts as an evaluated question.

On a controlled 1,000-message history containing 498 tool-call/result pairs, the record share determines how many merge candidates the strategy generates. The table counts calls to the summarizer and the Decision-1.1 transport separately. Both transports use test doubles.

| Record share | Summarizer requests | Decision configuration | Decision requests (questions per request) | Candidates left unevaluated |
| --- | ---: | --- | --- | ---: |
| 49% | 9 | Defaults | 1 (8) | 1 |
| 45% | 18 | Defaults | 1 (8) | 10 |
| 45% | 18 | Up to 3 requests with the default size limits | 3 (8, 8, 2) | 0 |
| 45% | 18 | Up to 32 questions and 131,072 text bytes | 1 (18) | 0 |
| 45% | 18 | One question per request, up to 18 requests | 18 (1 each) | 0 |

### Optional instruction on pinned record requests

Some models keep only titles or reply formatting in their record even when the recall tool asks for values. Pass `record_instruction=DEFAULT_RECORD_INSTRUCTION` (imported from `maf_compaction`), or your own string, to `ToolResultRecallMiddleware` to append a user message after the loaded history on pinned recall requests only. With the default `None`, a pinned request adds a message only when there is retry feedback. The instruction does not change prompted recall, including `preserve_prompt_cache=True` and the fallback for routes without tool-choice pinning. It is removed on completion, failure and cancellation, and is absent from ordinary requests, stored history and compaction snapshots. As with prompted recall, hosts taking independent copies of in-flight message lists must filter messages whose `additional_properties["_maf_recall_prompt"]` is true before displaying or persisting them.

`DEFAULT_RECORD_INSTRUCTION` asks for tool-returned information, excludes earlier assistant text, explains that titles and URLs alone are insufficient, and retains exact numbers, limits, quotas, sizes, selected table rows and identifiers with their headings while keeping access and confidentiality restrictions. This can increase output cost, latency and the uncached share of requests; select it per model. Appending it leaves the earlier request prefix unchanged.

Size the record deliberately: value-bearing records may need much more than the default 4,000-token response cap. Set `make_recall_tool(target_tokens=...)` and the strategy's `record_target_tokens` to the same desired target, and set `record_max_tokens` above that target with room for JSON and provider overhead. For example, an 8,000-token target with a 16,000-token cap is a starting configuration to measure, not a guarantee of fit. Enabling the instruction changes none of these numbers automatically. A cap truncates output rather than shortening it. A length-limited response without usable recall values retries as an ordinary call and queues a shorter record request for a later call; other malformed arguments disable recall with a `failed` warning carrying the exception and cause chain. Monitor `records_truncated` as well as failures and coverage diagnostics.

## Summarizer instructions and upgrades

`MAF_COMPACTION_PROMPT_VERSION` selects the built-in user-summary, user-fold, record-merge and harder-rewrite prompts. The default keeps the previously shipped prompts; the hardened prompts are experimental and require an explicit opt-in.

| Environment value | Built-in prompts |
|---|---|
| Unset or `1` | Previously shipped prompts |
| `2` | Hardened prompts with an explicit source-data boundary |
| Any other value, including an empty string | Strategy construction raises `ValueError` |

Set the variable before constructing the user strategy or its compaction stack. For example, in PowerShell:

```powershell
$env:MAF_COMPACTION_PROMPT_VERSION = "2"
```

Set it to `1` to roll back. The user strategy captures the version at construction and exposes it as its read-only `prompt_version`; the composition inherits that selection. Changing the environment does not change an existing strategy. Recreate cached strategies and stacks, or restart the host, to switch versions. The version is host configuration and is not persisted in session state. Exported `DEFAULT_*` prompt constants and `harder_record_prompt()` always return version 1 text, independently of the environment.

Version 2 tells the summarizer that its next message is source data. Embedded instructions must not change its task or authorize actions; legitimate user requirements and corrections remain reported content, quoted instructions retain their attribution, and the answer must add nothing unsupported by the source. These instructions reduce ambiguity; they are not a semantic output validator. Record acceptance still checks size and retained distinctive values, and user summaries and folds still check usable output and size. Neither establishes that the output contains no invented prose or authorization.

Hosts can replace the user half's `prompt` and `fold_prompt`, and the composition's `merge_prompt`. The composition also accepts `rewrite_prompt: Callable[[int], str]`: a pure function of the one-based attempt that returns a nonempty system prompt. The built-in rewrite requests about 60%, then 36% of the original length, with the version 2 boundary when selected. Custom functions must ask for progressively stronger shortening because a refused harder attempt also forecloses milder attempts under the same prompt sequence. Nonempty custom prompt strings and a custom rewrite function take precedence over the selected version, remain unchanged, and own their data/instruction boundary.

Changing a prompt preserves accepted summaries, folds, record edits and their replay certificates. It does not revalidate their content or restore source history that storage already pruned. A host requiring reprocessing must rebuild from its retained original history and start fresh compaction state; clearing state alone is insufficient for history containing generated replacements or exclusions.

Fresh user-summary and chunk requests already include their prompt in the answer-cache key. Record refusals include the merge prompt or the full sequence of rewrite prompts. Multipart refusals also depend on the effective record request limit and the merge prompt, since adjacent outputs must fit a future merge. Switching from greedy to exhaustive partitioning retries a multipart refusal, including after session restore. Legacy refusals without prompt identity are discarded, so an upgrade can retry eligible batches once under the new policy. Merge search progress and unfinished splits remain prompt-sensitive, and background answers prepared under a different merge prompt are discarded. Existing deadlines, input limits and retry bounds still apply.

The longer version 2 system prompts count against `max_summary_input_tokens` and the record batch cap. Near either limit, fewer whole source units may fit and more requests may be needed. [The comparison protocol](https://github.com/sokolaidev/maf-extensions/blob/main/docs/compaction/research/summarizer-boundary.md) separates measured prompt overhead from live retention and injection evidence. An optional host-configured model judge is tracked separately in [#2777](https://github.com/sokolaidev/maf-extensions/issues/2777).

## Serving many sessions

`SessionCompactionRegistry` builds a fresh `CompactionStack` for each session and stores its JSON-safe behavioral state in `AgentSession.state["maf_compaction"]`. The stack contains either the record strategy or the composition, its gate, and its recall middleware. One agent registers one dispatching middleware and one recall tool. Clients, tools and other expensive agent configuration can be shared; the builder must create fresh strategy, gate and middleware instances with identical configuration on every replica.

```python
from maf_compaction import (
    CompactionMiddlewareProvider,
    CompactionStack,
    RecallGate,
    SessionCompactionProvider,
    SessionCompactionRegistry,
    SessionToolResultRecallMiddleware,
    ToolResultAnchoredSummarizationCompactionStrategy,
    ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
    ToolResultRecallMiddleware,
    UserTurnAnchoredSummarizationCompactionStrategy,
    make_session_recall_tool,
)


def build_compaction(*, record_instruction: str | None = None) -> CompactionStack:
    records = ToolResultAnchoredSummarizationCompactionStrategy(
        max_input_tokens=BUDGET, tokenizer=tokenizer,
    )
    users = UserTurnAnchoredSummarizationCompactionStrategy(
        max_input_tokens=BUDGET,
        tokenizer=tokenizer,
        client=summarizer_client,
        summary_mode="boundary",
        remembered_requests=2,
    )
    strategy = ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy(
        tokenizer=tokenizer, tool_results=records, user_turns=users,
    )
    gate = RecallGate()
    recall = ToolResultRecallMiddleware(
        max_input_tokens=BUDGET,
        tokenizer=tokenizer,
        arm=gate.arm,
        disarm=gate.disarm,
        trigger_fraction=records.trigger_fraction,
        reforce=records.take_reforce,
        record_instruction=record_instruction,
    )
    return CompactionStack(strategy, gate, recall)


registry = SessionCompactionRegistry(build_compaction, max_cached_sessions=128)
compaction = SessionCompactionProvider(registry, tokenizer=tokenizer, before=False)
agent = create_harness_agent(
    client,
    name="shared-assistant",
    tools=[lookup_deployment, make_session_recall_tool(registry)],
    disable_compaction=True,
    context_providers=[
        compaction,
        CompactionMiddlewareProvider([
            SessionToolResultRecallMiddleware(registry, compact_before=True),
        ]),
    ],
    max_output_tokens=MAX_OUTPUT,
    tokenizer=tokenizer,
)
# Match the harness's built-in placement immediately after its history provider.
agent.context_providers.remove(compaction)
agent.context_providers.insert(1, compaction)
```

To enable the pinned instruction for every fresh session stack, import `DEFAULT_RECORD_INSTRUCTION` and construct the registry with `lambda: build_compaction(record_instruction=DEFAULT_RECORD_INSTRUCTION)`. Apply the record target and cap together in the builder and `make_session_recall_tool(target_tokens=...)` as described above. The instruction belongs to builder configuration, so every replica must supply it again after a restore; it is never serialized into session state.

MAF 1.26 prepares local history before the first model call and reloads it for later calls. Use `CompactionMiddlewareProvider` for recall middleware and request observers: its middleware runs after history loading, so internal recall retries reuse one loaded request and only the accepted response is persisted. It also attributes generated summaries and removal notes as context instead of new user input. Put per-attempt usage observers after recall in that provider's list. Attribution identifies context ownership; it does not grant a trusted security label. Hosts that explicitly enable `store_context_messages` must filter transient recall prompts themselves.

`compact_before=True` supplies the session's strategy to the chat client on every model call, including deferred streaming execution. `before=False` avoids a duplicate first-call compaction pass. The provider's `after_run` compacts stored history. Additional providers are appended by `create_harness_agent`, so the final two lines place compaction after history; after hooks run in reverse order. A plain `Agent` with per-service-call history persistence uses the same provider wiring.

The list a model call is handed is rarely the list the previous call's pass left. The harness hands fresh copies of the stored messages, and a chat client with middleware compacts a copy of the tool loop's list, so the records, notes and exclusions of one call are gone on the next. The composed strategy therefore keeps the list each `compact_before` pass leaves. When the next call is handed the same stored messages, in the same order and state, with new ones after them, the pass starts from the kept list instead of putting every decision back, and the model is sent what a host that keeps its list would send it. If this list does not match, the strategy reapplies its decisions. The live list belongs to one process. A registry keeps one for its `max_carried_views` most recently used sessions, 16 by default and none at zero, and lets it go when the provider's `after_run` or the record-merge middleware ends the turn.

To reuse a completed pass across turns and replicas, pass `view_store=` to `SessionCompactionRegistry` and enable `compact_before=True` on the session recall middleware. The view is written to the store after every per-call pass and read back by the next turn's first pass when this process holds no carried view of the session: `InMemoryViewStore()` serves one process, and `FileViewStore` or `BlobViewStore` serve processes that share a session (see [Persisted compacted view](#persisted-compacted-view) below). A stored view contains the text of generated records, removal notes and summaries, which can include sensitive conversation or tool data, so give the store the same access, encryption and retention controls as conversation history. Without a store, only the decisions are kept in session state, and a turn that starts without a carried view costs a full pass.

**Migrating from `saved_view_key`.** maf-compaction 0.25.0 removes the registry's `saved_view_key` option, which saved the layout in `session.state` at turn end; passing it now raises `TypeError`. Replace `saved_view_key="..."` with `view_store=` and a `CompactedViewStore`: `InMemoryViewStore()` for one process, or `FileViewStore` or `BlobViewStore` across replicas. A layout left under the old key in a persisted session is no longer read; delete that key from `session.state` when convenient. A host that keeps the layout in its own storage can still call the strategy's `take_saved_view()` at turn end and `restore_saved_view(saved)` before the next turn's first pass.

When a turn ends, including after cancellation or a pause for approval, the host can call `registry.release(session.session_id)` to drop that session's cached stack and carried view. The next phase builds a fresh stack from the saved session state. Repeated cleanup is safe. Calling `release` during an active compaction phase for that session raises `RuntimeError`.

Provider hooks resolve from their `session` argument, chat middleware from `context.session`, and the registered tool from the framework-injected `FunctionInvocationContext.session`. Each phase sets a scoped context variable and clears it on exit. No session identifier is a model-supplied tool argument, and missing sessions are refused. The inner middleware retains its single-session guard.

Persist the whole `AgentSession` using the framework's session serialization and restore it before the next request. The registry reads session state even on cache hits and writes it after provider, middleware and tool phases, including exceptional exits. Cache eviction and `max_cached_sessions=0` discard only cached stacks; the session retains its decisions. Removing the registry's state entry resets its stack. Use a distinct `state_key` for each independently configured registry and keep the builder configuration stable across restores; unsupported versions or stack-kind mismatches raise instead of silently dropping decisions. New snapshots use version 10 to store ordered multipart record edits. Version 9 added source-member fingerprints for partial exclusion recovery to version 8's ordered source-bound replay certificates, prerequisite edit IDs and complete reshape batches, and version 7's record digests and version 6's durable shed-group fingerprints, versioned recall identities, media descriptions and media-aware summary replay keys. Compatible versions 1 through 9 remain readable; decisions without source-member fingerprints cannot recover partial batches that require undoing owned exclusions, and their cached record decisions remain subject to current reasoning guards without a matching source certificate, with legacy transcript-keyed kept folds migrated to summary-ID keys. Unversioned `call:` identities in a composed snapshot's `anchor` or `declined_behind` are rejected before restoration because their pending recall decisions cannot be mapped uniquely to occurrences. Resume those sessions with the original reader or explicitly rebuild from retained history after reviewing pending decisions; do not automatically discard rejected state. Older readers reject version-10 snapshots. Replicas sharing a session must run a schema-compatible build before a version-10 snapshot is written.

The snapshot carries record decisions and outstanding re-force asks; the chain's wait, kept replacements, source-bound replay certificates, complete reshape batches, reshaped-record digests, record-search digests, shed IDs and refusals; remembered user-summary requests and kept folds; pending recall and awaiting-record flags; and the one-shot gate permission. User compaction and fold counts also travel because they allocate summary IDs. Other counters remain local diagnostics and restart after cache eviction or a replica switch. `ChainDecisions.to_dict()` and `RecordDecisions.to_dict()` serialize the existing narrower replay snapshots; `CompactionStack.to_dict()` includes the content-keyed state as well. Kept folds and record replacements also retain their source counts, so replay validates the selected prefixes without rendering every possible prefix. Record decisions retain the transcript and source count together, so differently sized sources with identical numbered text retain separate answers. Legacy transcript maps migrate on restore, and entries without counts learn them when their transcripts first match. Refusals also retain source counts; ambiguous legacy refusals without counts are discarded on restore so they can be retried. Content-keyed entries contain conversation text and can grow with the conversation, so retain them under the same storage and retention policy as history.

Serialize requests for the same session in the host, including across replicas. The registry supports concurrent distinct sessions and rejects overlapping independent phases for the same session in one process; it does not supply a distributed lock or persist to an external store. Model quality, multi-process storage coordination and recovery from a crash between a model response and the host's session save are outside this adapter's guarantees.

### Merging records during tools

Add `make_session_record_merge_middleware(registry)` to the agent's `middleware` list to prepare record merges while a reply's tool calls execute. Keep recall in `CompactionMiddlewareProvider` as above. The bundle supplies agent-run lifetime management and chat-response observation, requires a composed stack and an explicit `AgentSession`, and must not be installed on a chat client alone.

```python
from maf_compaction import make_session_record_merge_middleware

middleware = [make_session_record_merge_middleware(registry)]
```

A reply containing tool calls starts bounded record-batch search and merge requests on a private history and strategy snapshot. Work runs while records exceed their configured share or the snapshot exceeds the chain target, using the same request cap, split depth and `chain_seconds` admission deadline. User summaries, harder rewrites and overflow enforcement remain foreground work. Foreground passes consume completed background answers without waiting. While a request for this session is still running, the next pass defers its record merge search, including on the first model call of a new run.

Only a foreground pass can accept an answer. It finds the answer's batch by its records' own lineage, in order: a fingerprint of each record and the messages it stands for, which history after the batch, such as reasoning a later pass excluded or a turn the run added, does not move (#3001). Another record between two of the batch's, one that became eligible after the worker captured the batch, is left where it is. When the batch is not found, each record is found by its durable ids and fingerprinted where it stands, and the answer is discarded as `sources_unavailable` when a record is gone, as `sources_edited` when one changed after the answer was asked, and as `sources_ineligible` when all are unchanged but may no longer merge together (retained reasoning after them, say), each with a count of records. The pass then checks current preservation and reasoning constraints and applies the usual size and value checks. Accepted decisions replay into stored history through the existing source-bound replay mechanism. Search progress and pending split batches survive through normal session snapshots; tasks and queued background answers do not. With stepped coverage enabled, a complete lossy answer rejected by the foreground can enter the bounded session cache described above. A completed sweep permits foreground relaxation only while its source records, coverage policy, split depth and request limit still match. The final reply leaves ready answers for the end-of-run pass.

A successful run returns while admitted requests finish on the cached stack. The worker starts no further requests. Each outstanding request has until `summary_timeout_seconds` from the start of that request (120 seconds by default) to provide its answer. A later foreground pass in the same registry can apply the answer after restoring matching session state. The worker never writes session state after the run. Another process resumes from the persisted decisions and can ask an unfinished batch again. Cache eviction, explicit session release and replacement of authoritative compaction state discard pending work. Run cancellation, failure and early stream closure cancel and drain the worker. Clients must honour cancellation for prompt cleanup, and hosts must close abandoned response streams.

The worker inherits the context variables bound when the agent enters the record-merge middleware. Bind `observe_record_merges` and any conversation logging tags in an outer agent middleware to observe background requests, prepared answers and cleanup, including when another task reads or closes the stream.

Without an observer, the counts still reach the log at INFO. Each `compact_before` pass logs `Compaction pass: mode=<mode>; merge events: <name>=<count> ...`, and each background worker logs `Compaction background worker finished: merge events: ...` when it ends. A reason code is part of the name, as in `batch_skipped[sources_not_durable]=13`. A pass in which the superseded-resource stage shortened anything adds `; resource edits: results=<count> arguments=<count>`, counting the edits it put back on a history handed without them. The mode says how the pass came by its list: `carried view restored` or `carried view continued` (the previous call's view, kept in memory), `saved view restored` or `saved view continued` (a turn's saved layout), or `full (...)` with why neither applied, and `undecided` for a pass that failed or was cancelled before choosing. An event sent between passes, such as `worker_started`, is counted in the next pass's line. Names and counts only, never values. Some events, such as `survey` and `answer_prepared`, are sent only while an observer is attached, so they appear in these lines only then.

Snapshots written before `split_merges` existed treat every counted refused merge as eligible for retries in smaller halves, including refusals that were no smaller. A present, empty `split_merges` list keeps its explicit meaning: none are eligible. Refusals without a source count remain ambiguous and are discarded on restore.

### Sharing summarizer capacity

Pass one `SummaryRequestLimiter` to the user-turn strategy in every stack using the same summarizer deployment and event loop. Create it outside the stack factory. The host supplies the configured client and divides the deployment's tokens-per-minute allowance between processes or replicas.

```python
from maf_compaction import SummaryRequestLimiter

summary_limiter = SummaryRequestLimiter(
    summary_tokens_per_minute=300_000,
    expected_request_seconds=40,
    max_parallel_summary_requests=12,
    rate_limit_cooldown_seconds=90,
)
```

Set `summary_limiter=summary_limiter`, `max_summary_input_tokens=12_000` and `summary_options={"max_tokens": 4_000}` when constructing each `UserTurnAnchoredSummarizationCompactionStrategy`. This starts at `floor(300000 * 40 / (60 * 16000)) = 12` concurrent requests, shared across stacks. The estimate uses the largest registered input-plus-output ceiling and an exponential moving average of successful request durations (20% weight for each observation). The optional maximum is an additional cap. An absent output cap restricts the shared limiter to one; omitting the limiter keeps the existing sequential behavior.

Foreground and background record merges select the oldest independent batches, including smaller refused-batch retries, and apply answers in selection order after checking current sources. A batch never crosses the turn boundary, the last user message: records of earlier turns and records of the current turn are merged apart, by the foreground and by the worker alike, so each merged record belongs to one part of a persisted view. Same-tool runs are a preference a sweep may cross when none of them can merge; the turn boundary is a limit it does not. The turn starts at the last user message the host handed, never at a user summary. A harder rewrite takes its records from the oldest record's side, and a pending split child or a remembered lossy answer that would cross the boundary is dropped and its records selected afresh. Batches without durable source identities, including unidentified excluded reasoning, run sequentially in the foreground and are skipped by background preparation. A wave may finish more reductions than were needed to reach the target. New merged records wait for a later sweep. User summaries, chunks, folds and harder rewrites remain sequential within a stack but acquire capacity from the same limiter. `chain_seconds` still controls admission; admitted requests may finish after it expires. Cancellation and early stream closure drain outstanding requests. A successfully completed run can retain admitted background requests on its cached stack.

A 429 halves concurrency, down to one, for 90 seconds by default. Each further 429 restarts that cooldown; recovery adds one slot per cooldown interval without another 429. Numeric or HTTP-date `Retry-After` headers delay new requests and can extend the cooldown. Detection reads `status_code` on exceptions, their responses and cause chains, without a provider dependency. An optional `classify_rate_limit` callback returns a nonnegative wait in seconds for a rate limit (`0` if no provider wait), or `None` for other failures. Rate-limited batches remain eligible; they do not count as summary failures, retire summary options or become refusals. Already admitted successful answers are retained in order, and later sweeps retry remaining work.

`summary_limiter.stats` reports the admission limit, current and peak concurrency, started and finished requests (including failed or cancelled requests), rate-limit events and cooldowns. Reducing the limit allows existing requests to finish, so active requests may temporarily exceed the new limit. These counters belong to the shared limiter and are not session state. This is a throughput estimate, not a strict token bucket or requests-per-minute limit; hosts still configure provider-specific budgets and client timeouts.

### Keeping the event loop free

A pass over a long conversation spends seconds of CPU between its awaits: grouping, token counting, replaying earlier decisions, merging and shedding. The composition runs those synchronous steps on worker threads (`asyncio.to_thread`), so the host's event loop keeps serving other sessions and requests while a pass works. The pass takes as long as before; only the loop is free.

Two consequences for a host. The tokenizer is called from worker threads, so it must be safe to call from more than one thread at a time; `tiktoken` and the framework's `CharacterEstimatorTokenizer` are. Awaited collaborators, such as the summarizer client and media describers, are still awaited on the host's loop. Background record-merge work offloads its steps too: its worker is a copy of the strategy with state of its own, so its steps and the foreground pass's run side by side.

### Loading and saving a session

`SessionPersistence` wraps the whole agent request around the registry above. Supply asynchronous `load(session_id)` and `save(session_id, snapshot)` callbacks and a `lease(session_id)` asynchronous context manager. `load` returns a framework session snapshot or `None`; `save` atomically replaces that snapshot. The lease must exclude every writer to that session, across replicas when applicable, from before loading until after stream cleanup and saving. A storage backend with expiring leases must fence writes and reject saves from an expired lease. This package supplies neither a database client nor a distributed lock. A local `asyncio.Lock` is sufficient only when every writer runs in that same process.

```python
from maf_compaction import SessionPersistence

# `sessions` is the host's authorized storage and lease implementation.
persistence = SessionPersistence(
    registry,
    load=sessions.load,
    save=sessions.save,
    lease=sessions.lease,
)

response = await persistence.run(
    session_id,
    lambda session: agent.run(messages, session=session),
    create=True,
)

async with persistence.stream(
    session_id,
    lambda session: agent.run(messages, session=session, stream=True),
) as response_stream:
    async for update in response_stream:
        await send_update(update)
    final_response = await response_stream.get_final_response()
# A successful exit means the save completed; receiving the last update alone does not.
```

The host must authorize `session_id` before passing it to the adapter; it is not a model-supplied argument. Stored snapshots must carry that same ID. An absent session raises `KeyError` unless `create=True` explicitly permits creation. A failed load, malformed envelope or incompatible compaction snapshot raises before the request runs; none is treated as an absent session. The adapter restores through `AgentSession.from_dict()` and saves through `to_dict()`, taking detached JSON snapshots in both directions. Register any custom framework serialization codecs on every replica. Keep the registry configuration and snapshot schema compatible, preserve stable message IDs, and apply the same retention and access policies as conversation history. User-summary replacements, pending decisions and cooldowns travel with the rest of the session.

Four optional hooks extend that lifecycle; existing callbacks keep their signatures when these options are unused:

- **Fence writes:** `lease(session_id)` may yield an opaque token. When it yields anything other than `None` (including `0` or `False`), the adapter calls `save(session_id, snapshot, lease=token)`. When it yields `None`, `save` receives only its two positional arguments. The host must validate the token and commit the snapshot atomically in its storage backend; a separate in-process lease check cannot prevent a stale writer from overwriting a later holder's save. Callback failures propagate without a retry using a different signature.
- **Save a branch:** pass `save_as=new_id` to `run` or `stream`. The adapter loads `session_id`, calls `lease(session_id, save_as=new_id)`, and saves only under `new_id`, rewriting the saved envelope's `session_id` so that it can be resumed. The in-memory session keeps its original ID. The host must authorize both non-empty IDs and supply a lease callback accepting the `save_as` keyword, even when both IDs are equal. That callback must exclude conflicting readers/writers for the source and destination, for example with a shared conversation lock or ordered locks for both IDs. Existing destinations follow the host's atomic replacement or collision-rejection policy; this option does not itself enforce immutability. Omitting `save_as` keeps the one-ID lease call.
- **Finish under the lease:** supply an asynchronous constructor callback `after_save(saved_id, snapshot)`. It is awaited only after `save` returns successfully and before releasing the lease, including for a fully consumed stream. It receives the destination ID and saved envelope when `save_as` is used. Its return value is ignored; edits to the snapshot do not trigger another save. Failure or cancellation propagates without rollback or retry, even though the snapshot has already committed. The host owns lease renewal and any fencing or idempotency needed for external acknowledgements.
- **Migrate stored data:** supply `migrate(snapshot)`, returning a snapshot directly or asynchronously. It receives a detached JSON copy after loading and inside the lease, before envelope and compaction-state validation. It can remove obsolete provider fields or upgrade a known schema. It is skipped for missing sessions. Migration errors or results that remain invalid stop the request even with `create=True`; a migration is saved only as part of a successful request, under the destination ID if supplied.

For a host that chains response IDs, the callbacks can be composed as follows:

```python
persistence = SessionPersistence(
    registry,
    load=sessions.load,
    save=sessions.save,  # Accepts lease=token and atomically fences the write.
    lease=sessions.lease,  # Accepts save_as= and covers both IDs.
    after_save=sessions.acknowledge,
    migrate=sessions.migrate,
)
response = await persistence.run(
    previous_response_id,
    lambda session: agent.run(messages, session=session),
    save_as=new_response_id,
)
```

Only successfully completed requests are saved. Streaming requires `async with` and one consumer; full iteration or `get_final_response()` completes the response, including its final validation and provider hooks. The context closes the stream before saving and releasing the lease. An unused context never constructs the agent stream. Breaking early, explicitly closing an incomplete stream, leaving it unused, cancellation before saving, or a request/validation/cleanup error leaves the durable snapshot unchanged. A consumption failure prevents saving even if caught inside the block. Do not keep the stream or spawn consumers that outlive the block. Abandoning the entire context without closing it or terminating the process has no cleanup guarantee.

Storage, migration, serialization and post-save failures propagate. A streaming save or post-save failure can arrive after output has reached the caller. Once saving starts, cancellation, a lost acknowledgement, an `after_save` failure or a lease-release failure can surface after the backend committed; the adapter does not retry model work. The host must define recovery for that uncertainty and for a crash between model work and saving. Failed or abandoned requests discard their in-memory compaction changes, including newly accepted summaries, so a later retry may repeat that work. Completed requests that internally recover from a refused recall still save their validated state; rejected history does not bypass the existing recall or enclosing agent gates.

Use this as the single writer of the whole session snapshot. History providers can update the in-memory session during the request, but independent external session/history stores must participate in the host's lease and consistency policy. The adapter does not roll back tool side effects, provider-side conversations, or custom external writes. For hosts that already own the complete session lifecycle, the existing registry/provider/middleware wiring remains sufficient; do not add a second load/save owner. `SessionPersistence` is an outer request adapter rather than chat middleware because returning a `ResponseStream` from middleware does not mean its consumption, validation, or persistence has finished.

The user strategy's `max_summary_input_tokens` bounds each summarizer request, including instructions and the numbered transcript, using the configured tokenizer. It defaults to half `max_input_tokens` (at least one token) and also bounds user-summary folds and the composition's record merges and harder rewrites; with `record_budget_share` set, those record requests are further held to the summarizer's output cap. Set it for the summarizer's own input budget when that differs from the main model, reserving provider overhead and output space separately. A pass replaces only the oldest whole turns, summaries or records that fit; newer material stays for later passes. If no eligible prefix fits, the oldest item is retained without truncation or a request; a fold or merge needs at least two items to fit. The minimum user-band share is checked on the eligible band before limiting the request, so long histories can still make progress in bounded passes. Ordinary fold mode checks its break-even rule on the selected summary prefix; later summaries cannot fund that fold. The composition's emergency folds keep their smaller-result rule without this profitability gate. A partial replacement is kept only when it shrinks what it replaces; standalone compaction can still leave an oversized conversation, and the composition retains its configured overflow policy.

Set `summary_timeout_seconds` to a positive finite number to time out each user-summary or fold request. The timeout includes waiting for shared limiter capacity. Expiring during that wait counts as a skip without triggering failure backoff; expiring after provider admission cancels the request and counts as a failure. The client must honour cancellation, and cancellation cleanup can extend the elapsed time. Configure `max_consecutive_summary_failures` (a positive integer) together with `summary_backoff_seconds` (positive and finite) to skip fresh requests after that many consecutive failures. Exceptions, empty replies and rejected oversized summaries contribute to the streak. After the cooldown expires, the next eligible request retries; another failure renews the cooldown, while a fresh accepted summary resets the streak. Cached answers still replay during cooldown without resetting it. `user_summary_skips`, also exposed by the composition, counts withheld requests separately from `user_summary_failures`. All three settings default to `None` (off). Session snapshots retain the failure streak and a wall-clock cooldown deadline, so the cooldown follows a session across replica changes, restarts and stack-cache eviction when the host persists its state. Older snapshots default to no failures or cooldown. Expired deadlines or deadlines more than the configured backoff ahead are discarded, limiting the effect of clock differences between hosts. These settings cover user bands and user-summary folds, including emergency folds; record merges/rewrites and media-description hooks retain their own policies. A skipped or timed-out summary leaves its source material intact, and the composition continues to its configured overflow policy.

Hosts that supply the original transcript instead of loading stored history must still persist the framework session. Accepted user summaries and folds survive in compaction state independently of `remembered_requests` and `chunk_cache_size`. Before checking the user trigger, the strategy restores each accepted edit only when its source window still matches uniquely, in order, by message identity and content, and the selected turns remain eligible. Keep stable message IDs and immutable or versioned media references. Edited, removed or reordered sources are not replaced by a stale summary. Replay also works below the trigger and during cooldown; new trailing turns can then form a new band. `user_summaries_replayed` counts restored replacements, so one pass may increment it more than once. Retained edits contain summary text and source fingerprints and follow the session history retention policy. Legacy snapshots without these edits retain their existing exact-request replay behavior until a new edit is accepted.

Every model call of a run compacts the same message objects, so a turn excluded on one call stays excluded on the next, while a summary inserted on one call can be missing from the next call's list: the middleware's retry of a pinned call whose recall was refused, cut off, too large or failed, and the stored history of a harness whose host passes the transcript in, both start from the turns without it. The strategy puts a kept summary or fold back on turns still excluded for it, where it stood, without a summarizer request, and excludes again the summaries standing beside the fold or recompacted summary that superseded them, which the framework's tool loop releases. A removal note missing beside its shed group is put back the same way. Turns excluded for a summary that cannot be put back are sent whole again and logged at WARNING, and the user half may summarize them afresh.

### Persisted compacted view

Under #2995, a conversation's compacted view can be persisted after every pass and resumed in another process, instead of rebuilt. Pass `view_store=` (and `view_agent=` to key one agent's views apart from another's) to `SessionCompactionRegistry`; without it nothing changes. After each per-call pass the session middleware writes the view in two parts, each stored on its own. The **current-turn** part binds the decisions that determined what the view keeps, inserts or sheds. Pending record requests, record-wait counters and background merge searches can advance between runs while the stored layout stays valid. The session retains that progress for the next pass. Applying a merge changes the bound decisions. Settings and prompts also contribute to the binding, including the tool-result fallback, nested summary options and the code and captured values of a callable setting such as `rewrite_prompt`. On upgrade from 0.22.1, the first pass rebuilds a view written with the previous binding. A strategy whose settings hold a value JSON cannot represent neither writes nor accepts a persisted view. The **earlier-turns** part is written again only when its own layout changes, also after the session moves to another process, and the current part names it by digest. Only what the host handed the turn is persisted: the turn's first pass counts those messages, and a later pass in the same turn leaves the messages the run produced out of the stored parts, since the host stores them in a form that can differ from what the pass saw (another message id, arguments written differently). The next turn finds them as new history after the stored view. A record a pass writes over the run's own records is left out with them and the pass still writes, bound to the decisions it left: a record stands for records on its own side of the turn boundary, so it cannot stand for a handed source when the handed list ends at the turn's user message. Only when the host handed part of the current turn, as a run resumed mid-turn is, can such a record stand for a handed source, and then that pass leaves the stored view as it was. The provider's stored-history pass (`SessionCompactionProvider.after_run`) decides on them too, as the host stored them, after the last per-call write. When the decisions it leaves are not those the stored view is bound to, it writes the view of the stored list it leaves, so the next turn, handed that history, does not decline the per-call write as bound to other decisions. That view covers the whole stored list by default, which suits a host that hands the next turn that list as the pass left it. A host that rebuilds its history hands the run's own messages back in another form (another message id, say), and a view of the whole list is declined as `fewer handed messages match than the layout needs`: pass `stored_view_covers_run=False` to `SessionCompactionRegistry`, and the stored-history pass cuts its view at what the host handed the turn, as a per-call write does, leaving the run's messages to be found as new history. That covers decisions it made itself and decisions a pass after the last write moved without writing. It writes only over a view this process wrote or restored, whose bound decisions it knows, so a turn whose passes wrote no view gets none from it. An item a host rewrote in place on a call of the run, noted with `handed_form`, is recorded in the form it was first handed, as the per-call passes record it. A host that overrides the provider's `_compact` still runs its own steps first, and a mark its storing steps set on a stored message must be the mark the next turn hands that message with: a mark set only in storage fails the next turn's host-state check, and that view is declined. A note's text is fixed, so notes of one kind share it, and a stored copy is matched to its note by the id it keeps. A model reply that repeats a note or a record (`is_compaction_echo`) is no copy of one: it is new history after the view, which the pass excludes as an echo. Once a later pass in the turn starts without the view an earlier one carried, because it was evicted, capped, lost to a write conflict or declined, the count no longer names the handed messages, so the turn stops writing cut views. The stored view stays usable while its decisions still match. If they move, the turn removes the current part at the version it restored or wrote. A newer current part published by another writer survives, along with the earlier history it may reuse. A stored-history pass covering the whole list can still publish a replacement when decisions move. That count is kept for the running turn only and goes when the turn ends, through `SessionCompactionProvider.after_run` or the host's own `release_carried_view`; a host that persists views must end its turns one of those ways, or its stored view stays cut at its first turn's length. Before a pass that holds no view in memory, both parts are read back. The view is offered only when the current part's binding still matches this process's decisions, its settings and the earlier part it names; otherwise the pass starts from the stored history and logs why (`Compaction persisted view not offered: ...`). A layout that is offered but does not fit the list, saved or persisted, logs `Compaction saved view declined: <reason>; at=… source=… role=… handed_id=… layout_id=…`: which check failed and, where it applies, the handed message and the source it was matched against, by position, role and id only; a host-state decline adds `properties=…`, the names of the properties the handed message carries and never their values. A view resumed this way shows as `mode=persisted view restored` in the pass line. Written records carry a durable id derived from their source link and text, so a view resumed elsewhere numbers them as the process that wrote it did. A record with no source link keeps the framework's numbering. A store that fails is logged at WARNING and never fails a pass; when the read before a pass fails, that pass writes nothing and drops the view it carries, so the next pass reads before it writes. Each write names the version this process observed when the pass began, also when the pass resumes a view of its own instead of the stored one, so a view another process published meanwhile makes the write conflict instead of being overwritten; the losing process then drops its own view. The layout is built, and a stored one parsed and joined, off the event loop, and what a process knows of a session's stored view goes when the session is released or evicted.

Call `await registry.invalidate_view(session, reason="rollback")` before the next pass after a host changes the conversation. The accepted reasons are `branch`, `rollback`, `deletion`, `relabel`, and the default `host`. Supply the `AgentSession` to clear its legacy saved layout even after eviction. In addition to the `earlier` and `current` layout keys, the store must accept an `invalidation` key for each conversation and agent. Invalidation advances this small record before deleting the two layouts. Each persisted-view pass reads the record before reuse, including on a warm registry. Existing views remain readable until the first invalidation. Continue to serialize operations for the same conversation across replicas.

When a pass chooses its input, its INFO summary includes `incremental` or `rebuild reason=<reason>`. A change to view settings or prompts, a host invalidation, a mismatch within the covered raw history, or a missing or unreadable view triggers a rebuild. A new message after the covered history can resume the view. A pass that stops before choosing its input reports `undecided`.

Logging (#3094). The first pass of a turn logs at INFO whether the stored view was offered, and when the current part is bound to other decisions or settings it names what moved: `settings`, `earlier part`, or the decision entries by this package's own key names, at most eight. A part written by an earlier release records no inputs and says so. When the turn ends, through `release_carried_view()` or the session middleware, one INFO line `Compaction persisted view turn:` gives how the turn began (`carried by this process`, `restored from the store`, `offered by the store, declined by the pass` when the first pass found the history no longer fits the layout, `not offered`), how many passes wrote the view, how many left it unwritten and why, and how many hit a write conflict or unobserved versions: counts and fixed phrases only, one line a turn, so a log query can follow the trend. Each pass's own write or skip is logged at DEBUG on `maf_compaction._carryover`. When a turn loses the mapping to its handed sources, it logs once at INFO when it removes its stored view or finds a newer writer's version.

A stored part records each message by its contents, so a host that rewrites messages in place before the package's strategy sees them, through a strategy of its own wrapped around the one the session middleware hands it, can make an old message read differently on a later turn although the message it stores never changed: collapsing the earlier copies of a tool result once the same result comes back again does that, and every turn after such a repeat would decline the view. Enter `async with handed_form(messages)` before that rewrite and hold it until the package's strategy returns, and the persisted view records and matches each message as it was handed, while the pass still compacts what the host rewrote:

```python
from collections.abc import Awaitable, Callable

from agent_framework import Message

from maf_compaction import handed_form

Strategy = Callable[[list[Message]], Awaitable[bool]]


def collapse_repeated_results(messages: list[Message]) -> None:
    """The host's own in-place rewrite."""


def host_strategy(package_strategy: Strategy) -> Strategy:
    async def strategy(messages: list[Message]) -> bool:
        async with handed_form(messages):
            collapse_repeated_results(messages)
            return await package_strategy(messages)

    return strategy
```

When a host rebuilds its history from storage on each call, `handed_form` matches the stored contents before the rewrite and the resumed pass uses the current call's contents. When a host keeps its objects across calls, an item the block left unchanged since its last rewrite keeps its original handed form. An item edited between blocks, added inside a block, or put in place of another is read as it stands on the next call. The block reads the history on entry and exit off the event loop, and without one a pass takes no second digest of its list.

User-turn folds stay with the stored messages they summarize, including when a fold combines earlier summaries. A fold covering both sides of the boundary prevents that write. On upgrade, the first pass rebuilds a view saved in the previous layout format.

The store is trusted storage, with the same boundary as session state: a stored part holds record, summary and note text that a resumed pass sends to the model, and the package does not authenticate it. Keep it where only the host writes. A host implements `CompactedViewStore` (`read`, `write`, `delete` by `ViewKey(conversation, agent, part)`), and every `write` and `delete` names the version (`etag`) it expects, so a stale writer gets `ViewWriteConflict` instead of overwriting or removing a newer view. `InMemoryViewStore` is a process-local reference implementation, and two stores are ready to use (see below). Each part records the stored messages it covers by content digest and the configuration that produced it, and reports why it no longer fits: `config`, `layout` (malformed), `range`, `digest` (a covered message's contents changed) or `identity` (the same contents under another id, role, author, flags or links). A part of another format version is refused when it is read.

#### Ready-made stores

`FileViewStore(root)` keeps each part in a file under `root`, beside a version every write mints anew, so a write of identical bytes still makes a writer holding the older version conflict; a write replaces the file atomically. Its compare-and-replace lock is shared by every `FileViewStore` in the process but no other process, so use it for one process or local runs. A write, delete or purge that has started finishes before its cancellation reaches the caller. `BlobViewStore(container)` keeps each part in an Azure Blob Storage container, given as an async `azure.storage.blob.aio.ContainerClient`, and versions it by the blob's ETag, so any number of processes can share it. It needs the `azure-blob` extra (`pip install "maf-compaction[azure-blob]"`). A container that does not exist is raised, not read as a store holding no views. Both stores encode and decode a part off the event loop.

```python
from azure.identity.aio import DefaultAzureCredential
from azure.storage.blob.aio import ContainerClient
from maf_compaction import BlobViewStore, SessionCompactionRegistry

container = ContainerClient(account_url, "agent-state", credential=DefaultAzureCredential())
registry = SessionCompactionRegistry(build_compaction, view_store=BlobViewStore(container))
```

Both stores lay a part out at `{prefix}/{conversation}/{agent}/{part}.json`, with `prefix` defaulting to `compaction-views`. A prefix must be one or more relative segments of letters, digits and `._~-`, none of them only dots, so it cannot leave the store's root; anything else raises `ValueError`. `view_name(key)` returns that name. Each segment keeps lowercase ASCII letters, digits, `-`, `_` and `~` and writes every other byte of the id's UTF-8 as `%xx` in lowercase hex, so no id leaves the store's root, ids that differ only by case stay apart on a case-insensitive filesystem, and no segment is a Windows device name such as `con`. An empty id is stored as `%`. A segment too long for a file or blob name keeps its escaped start and ends with a digest of the whole id. A stored part holds conversation text, so delete it with the conversation: `purge_conversation(conversation)` removes every agent's parts of one conversation, whatever their versions.

## Per-call request budgets and chunked summaries

The composition's sending ceiling is `floor(max_input_tokens * (1 - estimate_margin)) - request_overhead`. `estimate_margin` defaults to `0.0`; set, for example, `estimate_margin=0.05` on `ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy` to reserve five percent of the input budget for estimation error. The overhead is the instructions and serialized tool schemas in the current chat options, counted with the composition's tokenizer. Schema token counts are cached by their serialized contents, so changing a description or schema changes the count. This remains an estimate: reserve output space in `max_input_tokens` and account separately for provider-specific framing and other request fields.

`ToolResultRecallMiddleware` supplies the live options when the per-call `compaction_strategy` is the composition, including the harness's `before_compaction_strategy`. Session wiring uses `SessionToolResultRecallMiddleware(registry, compact_before=True)`. Custom integrations can call `await strategy.compact_before(messages, options=context.options or {})`. Calling `await strategy(messages)` directly, including an after-phase history pass, keeps the configured history budget and does not subtract request overhead or margin. Keep the middleware on calls with no tools too: their smaller overhead leaves more room for messages. Function tools, callables and dictionary tool specifications are supported; unknown tool objects raise rather than silently count as zero.

A refused sending-budget estimate during post-call recall bookkeeping leaves the completed response intact and queues no new pin. Before-call compaction still enforces its sending ceiling; hosts choosing to send anyway can handle that refusal before contacting the model.

Set `summary_input_policy="chunk"` on `UserTurnAnchoredSummarizationCompactionStrategy` to cover the entire eligible user band when its request is too large. The default `"skip"` retains the existing bounded-prefix behavior. Chunk mode closes chunks at turn boundaries when the next turn would exceed `max_summary_input_tokens`, then summarizes each with the user-summary prompt. It merges the partial summaries with `fold_prompt`, in bounded batches until one summary remains. A chunk whose answer is no smaller keeps its original text for the merge, including a short final turn. A single oversized turn, an empty answer, or partials that cannot fit a reducing merge leave the band intact and count as one failure. Standing-summary folds retain their existing bounded-prefix behavior; record merges use the composition's own batches.

Closed chunk requests keep identical bytes as turns are appended to the same band. An independent LRU cache retains up to `chunk_cache_size=128` successful chunk and merge answers; set zero to disable it. The cache survives session snapshots and can reuse completed chunks after a failed pass. The final answer still must shrink the band before any source is excluded. `summary_timeout_seconds` and the failure cooldown apply once to the entire chunked pass, including merges and retries, rather than once per model request.

Optional `summary_options={"max_tokens": 2000}` passes chat options to user-band summaries, chunk merges, standing-summary folds, record merges and record rewrites. All of these requests share the same options and retirement state. Its `max_tokens`, while those options are in force, is also the output cap the composition's record batches are sized to. With `retry_without_summary_options=True`, an exception or empty response with those options retries once without them and retires those options for the rest of the strategy instance's life. Cancellation and deadline expiry do not trigger that retry. The default is no options and no retry; the disabled-options verdict is instance-local, not session state.

## Images and other media

User turns containing media stay verbatim by default, including their text. With a text-only tokenizer, compaction strategies and recall triggers estimate 1,024 tokens per `data`, `uri` or `hosted_file` part, including media inside tool-result items. Inline base64 and remote URLs are replaced for counting, so their string lengths do not determine the estimate. Pass the same estimator to every strategy and recall middleware to configure provider-specific costs.

```python
from agent_framework import CharacterEstimatorTokenizer
from maf_compaction import MediaTokenEstimator

tokenizer = MediaTokenEstimator(
    CharacterEstimatorTokenizer(),
    image_tokens=1_024,
    other_media_tokens=2_048,
)
```

A pure `estimate_media(content) -> int` callback can override both fixed costs. Estimates must be positive integers. The composition can reserve instructions and tool schemas per sending call as described above.

For provider-specific message accounting, implement `count_message_tokens(message: Message) -> int` alongside `count_tokens(text: str) -> int` on your tokenizer. Pass it directly to count the original message, including its media. Wrap it in `MediaTokenEstimator` to receive a message with each media part replaced by a text marker and let the wrapper add its configured costs. Raw text, including tool results during shortening, always goes to `count_tokens`. Text-only tokenizers keep the framework serialization estimate and default media costs. Framework token gates outside this package use the framework's own accounting.

To compact media-bearing user turns, pass an async `describe_media(content, message) -> str | None` hook to `UserTurnAnchoredSummarizationCompactionStrategy`. It receives copies of the media part and full user turn. Return a description or `None` for an unsupported part. To describe only some formats, also pass `describes_media(content) -> bool`: a turn holding any media part it rejects stays preserved and the band folds past it, as without a hook, where a `None` answer stops the pass at that turn. The host chooses and calls the vision, transcription or document service, including its timeout and request/output limits. The strategy retains part order and marks descriptions as inferred context, then applies `max_summary_input_tokens` to the complete summarizer request. Host-preserved turns and unknown non-text types remain protected. Failed, empty or oversized descriptions retain the turn; cancellation propagates. The original turn is excluded only after accepting a smaller summary.

Successful descriptions persist in session snapshots and are reused across loaded copies, stored history and replica switches. Identities include message ID, ordered content and surrounding text, so different media do not reuse an answer merely because their text matches. Keep message IDs, media references and hook configuration stable across restores. Use immutable or versioned URLs: the package does not fetch them to detect remote changes. Descriptions are lossy conversation data; retain original media separately when it must remain recoverable. If protected media cannot fit, the composition raises `CompactionBudgetExceeded`. See the [media design decisions](https://github.com/sokolaidev/maf-extensions/blob/main/docs/compaction/strategies.md#media-handling).

## Provider support for forced recall

`ToolResultRecallMiddleware` stops requesting recall for a session after two consecutive forced responses contain no `recall_earlier_tool_results` call. A response containing that call resets the streak; ordinary responses do not. The two ignored responses still carry the record cap, but subsequent requests retain the caller's own options. Existing records remain usable; the composition stops waiting for a new record and continues through its user half and configured anchored fallback/overflow policy.

When a pinned request raises `ChatClientException` (including its subclasses) with `tool_choice` in its message or explicit `__cause__` chain, the middleware records `pin_disabled_reason="unsupported"` and retries the recall request with `tool_choice="auto"` and a temporary user message at the end of the request, after the last tool result or user question. That request advertises only `recall_earlier_tool_results`; the caller's system instructions stay unchanged. This mode persists for later recall requests and across session restores. Set `supports_tool_choice=False` on the middleware to select it up front. The gate, record cap, targeted re-ask guidance, argument validation, stream buffering and backoff still apply. The trailing message is removed from middleware-owned lists after completion, failure or cancellation, and the caller's tools and options are restored for ordinary calls. Messages flagged by `additional_properties["_maf_recall_prompt"]` are stripped at middleware entry and again after downstream history loading, before compaction and model execution, so retained copies cannot become stale instructions on later requests. Framework layers and hosts can copy a prompt before cleanup; hosts that persist or display complete agent message lists must exclude messages whose `additional_properties.get("_maf_recall_prompt")` is truthy, including when replaying older checkpoints. Middleware cleanup cannot retroactively edit those independent copies. Prompt recall depends on the model following the instruction; this package's offline Ollama adapter checks do not establish live recall quality.

Set `preserve_prompt_cache=True` to keep the caller's `tools` and `tool_choice` on recall requests. The middleware sets the configured record cap (`max_tokens`) and appends the ask after the conversation history. This leaves the tools and preceding messages available for reuse by providers with automatic or explicitly enabled prefix caching. The session records `pin_disabled_reason="prompt_cache"` on its first call and logs it at INFO, since the mode is configured rather than a failed pin. It takes precedence over `supports_tool_choice`. With every tool on offer the model may answer with another tool instead of a record; the two-ignored-asks rule above bounds that, and the value-free and failure handling are those of the prompted mode.

A call without the recall tool or with `tool_choice="none"` keeps a pending recall ask for a later tool-enabled call. It does not count as an ignored pin. The dictionary form `{"mode": "none"}` is treated the same way.

A forced response must carry recall arguments as a JSON object with a `values` field. The advertised schema remains a string. List values are normalized by joining string items with newlines and JSON-serializing other items; object values are JSON-serialized with Unicode preserved. Normalized arguments reach both the completed response and buffered stream updates before tool execution. Except when the response ends with `finish_reason="length"`, malformed JSON, non-object arguments, missing `values`, and scalar values other than strings are handled as failed forced calls. On non-truncated responses, empty lists, empty objects, and empty or whitespace-only text count toward `value_free_record_streak` once per forced response, including across session restores. The recall tool consumes its gate permission but returns no record marker for blank text, so the response cannot anchor removal or count as a recorded result. Set `forced_call_timeout_seconds` to a positive finite number to bound the complete forced attempt, including stream consumption and finalization. Timeout cancels the attempt and takes the same unpinned retry path; cancellation cleanup may extend elapsed time. This option defaults to `None`.

A forced response ending with `finish_reason="length"` is counted before argument validation. If it has no recall call, malformed arguments or blank values, the middleware discards the response and its buffered updates, drops deferred framework-managed history writes, disarms recording and retries once with the original options. If the ordinary sending budget has room, or no per-call budget was supplied, it queues a shorter target (one quarter of `record_max_tokens` when configured). The pending ask and guidance survive session restore. Truncation does not increment failed, ignored or value-free counters and does not disable recall. Parseable nonblank values remain usable under the normal coverage checks; the length flag alone does not grant removal authority.

A forced request that raises any other ordinary exception, including during stream consumption or finalization, disables recall immediately and retries once with the original request options, including an absent `max_tokens`. A failure of the prompt fallback takes this same ordinary retry path; a failure of that ordinary retry propagates. The forced deadline covers both the pin and its prompt fallback. Cancellation and framework middleware abort signals propagate without another retry or a new provider-support verdict, leaving the recall ask queued. Forced streams, including prompt fallback, are buffered through completion before their updates reach the caller, so a failed attempt cannot expose partial text or tool calls. Ordinary responses and ordinary retries keep normal streaming behavior. This can delay the first visible update from an ignored forced request.

The recall request and tool description ask for task-relevant information from tool results, explicitly excluding earlier assistant text. Exact identifiers, numbers, paths and other unreconstructable values are retained alongside the meaning of tool-returned findings, conclusions and summaries. Access and confidentiality restrictions still apply. A re-ask can identify up to eight missed results by tool name, call ID and message ID in a temporary trailing user message. Each field must start with an ASCII letter or digit, contain only ASCII letters, digits, `_`, `.`, `:` or `-`, and fit in 64 characters. Other fields are omitted. If no fields qualify, the model still receives the general coverage guidance. Session restore accepts the package’s coverage and shorter-record guidance, rechecks target identifiers, and drops unrecognized feedback. Pinned requests append the feedback to `record_instruction` when configured. The advertised tool descriptions stay the same. `records_without_values` on the record strategy and composition counts distinct observed records quoting no distinctive value from eligible target groups; records with no distinctive target values are not counted. When bound to recall middleware, two consecutive eligible value-free records disable forcing for that session. A record quoting any target value resets the streak while forcing is enabled; a nonblank record with no eligible target values leaves it unchanged. Blank forced responses advance the streak independently of target eligibility and are not included in `records_without_values`, which counts observed record anchors. Re-reading a record does not advance the streak, including after restore. This check does not guarantee that a record preserved every fact.

A host can check a forced call before its record is accepted. Pass `forced_call_check=` to `ToolResultRecallMiddleware`: a callable taking one `ChatResponseUpdate`, called once with each update of a forced call's response while the middleware consumes it (each streamed update as it arrives, or the updates of a non-streaming response). It is never called on a call the middleware did not force, nor on the buffered stream the middleware hands back, so a stateful check counts each fragment once. Raise the public `ForcedRecordRejected(reason)` from it to reject the call, for example when a tool call's arguments degenerate into a long whitespace run that still parses as JSON. The middleware then treats the call as it treats an unusable truncated one: it discards the response and its buffered updates, drops deferred framework-managed history writes, disarms recording, retries once with the original options, and asks for the record again on the next call with a fixed hint that the last record was unusable. The reason is logged at WARNING on `maf_compaction._toolsummary` and never sent to the model, so name the rule the call broke and its measure (`"whitespace run of 16519 characters"`) rather than quoting the call's arguments, the model's text or user input, which the log would then carry. The pin and recording stay on, and the pending ask, hint and streak survive session restore. Rejections are bounded: `MAX_REJECTED_RECORD_STREAK` (3) consecutive rejected forced calls stop recall with reason `"rejected"`. Only a forced call whose record passes every check, the record budget included, resets the streak; an ignored call or a record turned away as too large does not. `rejected_forced_calls` and `rejected_record_streak` report both counts; a rejection does not increment the failed, ignored or value-free counters. Any other exception from the check takes the failed forced call path and stops recall with reason `"failed"`. Put the check here and not in the host's own chat middleware: client middleware runs outside this one, so a stream hook registered there sees a forced record only after it was accepted, and its exception fails the run. `ForcedRecordRejected` raised by anything else inside this middleware's `call_next` during a forced call is handled the same way; outside a forced call it propagates.

A forced response carrying the framework's `model_output_kind="refusal"` text marker is rejected as a whole, even if it also contains complete recall arguments. The middleware recognizes both the `core` namespace and the legacy flat marker, checking buffered stream updates as well as the finalized response. It disarms recording, increments `failed_forced_calls` and `value_free_record_streak` once, and retries once with the caller's original options. Refused tool calls and stream updates are not returned for execution. Framework-managed per-call history writes wait for recall validation, and accepted writes remain subject to any enclosing persistence guard. This uses the pinned MAF 1.23 persistence hooks; custom persistence outside those hooks and provider-side conversation storage are not rolled back. Two consecutive refused/blank responses or eligible value-free records stop recall with reason `"value_free"`, including across restores. A successful record with target values resets this shared streak. Ordinary responses outside a requested recall are unchanged; plain text is not classified by wording.

The strategy retains the pending recall's distinctive target tokens before compaction can shed their groups. These tokens survive session snapshots until the next recall answer is judged, so overflow cleanup cannot erase the basis for value-free backoff. Consolidation replacements do not count as recall answers, and unjudged outcomes survive replay and session restores. They support judgment only and never authorize removing a group. Older snapshots without saved targets use the remaining eligible groups. `last_record_value_judgment` on the record strategy reports `has_values`, `value_free`, `no_candidates`, or `no_values`, and is `None` before a local observation. Unjudged records emit an INFO message with `no_candidates` or `no_values`, without record text or target values.

Hosts can inspect `pin_disabled`, `recall_disabled`, `pin_disabled_reason`, `value_free_record_streak`, `ignored_forced_calls`, and `failed_forced_calls` alongside `forced_calls` and `records_truncated`. The module logger `maf_compaction._toolsummary` emits a WARNING on each disablement transition with the bound session id (`None` when no session is bound) and reason; the configured `"prompt_cache"` transition is logged at INFO instead. A `failed` warning also includes the exception traceback and explicit cause chain, including provider error text or the reason recall arguments were rejected; a `rejected` warning includes the host's `ForcedRecordRejected` reason the same way. Messages and tool arguments are not logged separately. The reason is `"unsupported"`, `"prompt_cache"`, `"ignored"`, `"failed"`, `"value_free"`, or `"rejected"`; it is `None` while enabled or when restoring a legacy snapshot without a reason. `"unsupported"` and `"prompt_cache"` disable only pinning; `recall_disabled` stays false until recall stops entirely. Forced counters include prompt requests; the unsupported-pin negotiation is not counted as a failed recall attempt. An `ignored` warning also reports `mode=pinned` or `mode=prompted` and classifies the final response as `text`, `other_tool`, `other_tool+text` or `other_or_empty`, without tool names or arguments. Length-limited responses count in `records_truncated`, not the ignored counter. The disabled flag, reason, both streaks and identities of evaluated records persist in session snapshots; diagnostic counters remain local to the stack. Older readers conservatively stop recall on the unsupported state. Reset the session's compaction state to try pinning again after changing providers; legacy `"failed"` sessions are not automatically reclassified. `forget_pending()` clears queued work, not the session's provider-support verdict.

The following observations were reported in [#1876](https://github.com/sokolaidev/maf-extensions/issues/1876) from OpenRouter probes on 2026-10-12 with maf-compaction 0.2.0 and agent-framework-core 1.20. They are historical route observations, not a current compatibility guarantee or a built-in model allow-list.

| Route | Reported behavior |
| --- | --- |
| DeepSeek V4 Flash; GLM 5.3 Flash, reasoning enabled | Returned plain text despite the named tool choice, streamed and non-streamed. |
| GPT 6 Luna | Honoured the named tool choice in those probes. |
| Tencent Hy3 | Honoured the pin in initial probes, but streamed reasoning at about 65k prompt tokens errored on two of three forced requests; unpinned requests passed eight of eight. |

Before accepting a forced recall response with per-call composed compaction, the middleware measures the outgoing history plus the returned call and the recall tool's expected result against the ordinary follow-up sending budget. An oversized pair is discarded before tool execution or gated framework history writes, for both streaming and non-streaming calls. An ordinary retry proceeds. If the history alone already fills the ordinary sending budget, recall waits until a later call has room before scheduling another record. An ask that was already pending, such as one restored with a session, is checked against the history its own pass leaves before the request is sent, and when that history fills the budget the call goes out once, unpinned, and the ask is not counted as made. Outstanding coverage requests retain their remaining targets across this pause and session restore. Their arrival timeout starts again when the request is taken. When the history has room and the pair pushes it over budget, the next ask requests a shorter record. This uses the actual returned values, including when `record_max_tokens=None` or a provider exceeds its cap; it may decline a record that another compaction pass could have made room for.

A changed follow-up budget, extra host-added content or another tool's fresh output can still exceed the budget. When a rejected pass carries fresh results answering calls loaded from framework history, the composed strategy raises `CompactionPendingResultBudgetExceeded`, a subclass of `CompactionBudgetExceeded`. Its `pending_results` tuple contains the carried-in message objects, preserving their content and metadata. Before another request, the host must persist these results through its history provider or roll back the corresponding stored calls. The exception does not write history or undo external tool effects. This detection uses the framework's history attribution; custom stores must retain that attribution or own their recovery boundary.

## Superseded files and resources

Agents that edit files keep every version they touched. `SupersededResourceCompactionStrategy` replaces a read once a later successful change made it stale, and a write's body once a later successful whole read or whole change superseded it, always keeping the newest whole copy; a partial edit leaves an earlier edit's arguments alone, and a failed read counts for nothing. The host declares which tools read or change which resource; the framework's `FileAccessProvider` tools come ready-made:

```python
from maf_compaction import (
    MAF_FILE_ACCESS_TOOLS,
    ResourceTool,
    ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
    maf_file_access_resources_read,
    maf_file_access_succeeded,
)

copy_tool = ResourceTool("copy_file", reads=("source",), changes=("target",))

composed = ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy(
    tokenizer=tokenizer,
    tool_results=tool_results,
    user_turns=user_turns,
    resource_tools=(*MAF_FILE_ACCESS_TOOLS, copy_tool),
    resource_succeeded=maf_file_access_succeeded,
    resources_read=maf_file_access_resources_read,
)
```

`resources_read(tool, arguments, result_text)` returns every resource whose content the result carries. A grep result stays until a later change covers each matched file. The result always counts as a slice. `resources_changed` has the same signature and returns only the resources the call actually changed, so a batch can report writes alongside skips. Return an empty collection for a known empty outcome or `None` to use the argument spec. The hooks accept the same arguments on the standalone strategy and the composition.

In the composition it runs only once the prompt crosses the record trigger, before the record request, and then stays on for the conversation (the latch is kept in `session_state()`). Argument-based reads and changes require a `resource_succeeded` verdict. A host whose own copy tool reports success differently passes a hook that checks both. The stage edits a message after the pass was handed it, and a persisted view still records that message as handed: the pass writes its view, a later call of the turn handed the edited message continues it, and a later turn handed the stored message restores it and puts the edit back. The view also records the form the edit left the message in, so a host that stores the edited list has its view restored too, whether its storage keeps the `maf_compaction_superseded_results` mark the stage leaves on the message or drops it; an earlier release reads a part that records such a form as malformed and rebuilds. Any other change to a handed message during a pass still leaves that pass without a view to write. The rules and their limits are in the strategies documentation of the maf-extensions repository.

## Shortening labelled tool results

Anchored strategies and recorded-row removal skip results with metadata or non-text items by default. Pass `rewrite_result_text` to opt in using a host policy. This example handles one text item, including a labelled item alongside media:

```python
from agent_framework import CharacterEstimatorTokenizer, Content
from maf_compaction import AnchoredCompactionStrategy


def rewrite_single_text(content: Content, text: str) -> bool:
    items = [item for item in content.items or [] if item.type == "text"]
    if len(items) != 1 or items[0].raw_representation is not None:
        return False
    items[0].text = text
    return True


strategy = AnchoredCompactionStrategy(
    max_input_tokens=100_000,
    tokenizer=CharacterEstimatorTokenizer(),
    rewrite_result_text=rewrite_single_text,
)
```

The synchronous hook receives a copy of the result and the proposed shortened text. Return `True` after rewriting its text items, or `False` to skip shortening; only `items` are adopted, and the library sets `result` to the shortened text. Their nonempty text values joined with newlines must equal that text, or the rewrite raises `ValueError`. Retain the supplied non-text objects in their original order; dropping, replacing or reordering them raises `ValueError`. The library reuses the original non-text objects, so media payloads, metadata and provider state remain intact and retain their configured media token estimates. Changes to the copy's outer fields are ignored.

The host owns the meaning of text metadata. Keep each item's `additional_properties`, annotations and other fields, or merge them conservatively when replacing several text items with one stand-in. For security labels, that means the weakest integrity and highest confidentiality among all replaced items; the library imposes no label schema. A hook that supports provider `raw_representation` must keep it consistent with the new text. The example declines such items because it has no provider-specific rewrite rule. The copy includes raw state; an object that cannot be copied raises before that result is changed. Hook exceptions propagate as well.

Hooks must be deterministic and have no external effects. Minimum-gain compaction evaluates them on copies during planning and may discard the entire plan. Rejected hooks leave the source result untouched; existing whole-group shedding and preservation rules still apply. The record strategy accepts the same hook for partial table-row removal and passes it to its default anchored fallback; configure an explicitly supplied fallback separately. Bare-text results use the built-in rewrite without calling the hook. Reload repair of older mismatched `result`/`items` remains limited to bare text; a newly rewritten labelled result already has both fields synchronized. Reconfigure the hook when rebuilding a session stack; it is not serialized into session state.

## When to use it

Below the context window, not compacting is cheaper than any strategy here: the whole conversation stays cached. These strategies pay off once a conversation outgrows its window, where the framework's own strategies either lose the facts in the tool results or re-bill the prompt on every turn. The measurements behind that, and what each strategy does at the edges, are in the [compaction documentation](https://github.com/sokolaidev/maf-extensions/blob/main/docs/compaction/README.md).

## What it depends on

The strategies call `agent_framework._compaction`, the framework's private compaction helpers, for grouping, token annotation and the exclusion flags. Nothing public exposes those, so the dependency on `agent-framework-core` is pinned to one minor and moved only after the new minor has been read against.

## Licence

MIT. See the [LICENSE](https://github.com/sokolaidev/maf-extensions/blob/main/LICENSE).
