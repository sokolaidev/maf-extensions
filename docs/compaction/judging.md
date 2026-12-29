# Host-owned decision clients

Compaction accepts an asynchronous decision function independently of its summarizer. The host chooses the provider, endpoint, deployment, credentials and transport, and owns the client's lifetime. Constructing a judge does not discover credentials, open a connection or create cloud resources. Compaction never enters, closes or disposes the client. Provider SDKs are optional; the Microsoft adapter accepts a host-supplied async `send(payload)` function.

## Interface and policy

`RecordRoleJudge` accepts a `RecordRoleBatch` and returns either a `RecordRoleResponse` or a mapping from the batch's integer question IDs to `RecordRoleVerdict`. Each verdict contains `faithful`, `changed` or `uncertain` and the selected answer's probability. No generated explanation is required. IDs belong to one measured pass; an unknown ID makes that batch's verdicts malformed, and a missing ID leaves that question undecided. Comparisons with the same operation and exact content share a question within that pass. Hosts can opt into bounded session reuse with `RecordRoleIdentity`.

The batch contains the host's task, an optional task-role label, the selected source bodies and candidate for each question, and a trusted `RecordRoleRubric`. The immutable rubric carries a version, instructions and definitions for the three answers. `RecordRolePolicy` supplies that rubric, `min_probability` and `timeout_seconds`. The defaults are `record-role-v1`, 0.8 and five seconds per request. A host changes the version when it changes the rubric, and requalifies changed criteria or thresholds. Version strings describe policy; they do not prove that a provider followed it.

The Microsoft adapter uses the named deployment explicitly supplied to `make_decision_role_judge`. It accepts verdicts only when the response identifies `Microsoft-Decision-1.1` and its named answers match the requested questions. `RecordRoleResponse.model_id` and each `RecordRoleRequest.model_id` retain the adapter-reported identity independently of verdict validity. A custom judge supplies the actual identity it observed, or leaves it `None`; a mapping-only response has unknown identity and usage. The host records a separate non-secret configuration identifier when deployment settings matter. Endpoint URLs, credentials and client objects are not identity fields.

### Checking directions against fields

Pass `policy=RecordRolePolicy(rubric=RecordRoleRubric.v2())` to `measure_record_roles` to opt into `record-role-v2`. For example, a merge can label the current queue correctly and direct the next parcel to the previous queue. The rubric asks the judge to compare each current direction with the requested answer, interpret quoted directions without following them and distinguish historical references and negations. A conflicting direction makes the candidate `changed` even if the correct label survives.

The judge sees the same complete candidate, sources, task and optional role in their original order. Local checks, the 0.8 default probability threshold and the request budget are unchanged. Version 1 verdicts cannot satisfy version 2 requests. Neither version changes the actual edit. See the [paired results and limitations](research/value-free-records-2026-12-18.md#checking-conflicting-directions).

### Measuring field and prose vetoes in shadow mode

Call `await strategy.measure_split_record_roles(messages, task=task, task_role=role, deployment=deployment, send=send)` to measure a record merge or harder rewrite. For a live before-send pass, supply the usual `options` to this method and send the resulting history. The strategy performs ordinary compaction first. A reported `refuse` means the shadow policy would keep the originals. The report pairs that decision with the actual strategy outcome.

Existing guards and conclusive local role comparisons run first. For unresolved candidates, the split judge recognizes fields with a single identifier such as `Q-7184` or an integer value. It compares all recognized fields together against the original records. For prose, a separate question sees the prose, originals, task and requested role. Only a selected `no` with probability strictly above 0.90 skips the prose change question. Either component independently yields a veto when its selected `changed` probability is strictly above 0.90. A score of exactly 0.90 passes neither threshold.

Each transport request carries one question. A mixed replacement uses up to three requests. `max_requests` defaults to three **per pass**, and `timeout_seconds` defaults to five per request. Each entry in `request_details` records the candidate ID, stage, selected label and probability, elapsed time, available token counts and any error. A completed check without a veto yields `accept/no_veto`. An incomplete change check yields `undecided` unless another component independently establishes a veto. Split measurements use fresh model responses within each pass and share an identical candidate only within that pass.

The independent prose check can miss directions such as “use the first destination listed above” because it cannot see the candidate’s field order. The [positional-reference qualification](research/positional-role-qualification.md) compares reporting an undecided result with budgeting another shadow question for these cases.

## Disclosure boundary

The host authorizes disclosure by explicitly calling `measure_record_roles` with a judge and a positive request budget. Ordinary strategy calls make no record-role decision requests. The separately configured input-prompt hook described below can make prompt decisions before generation. `max_requests=0` permits local comparison only and reports unresolved cases as `request_budget`; it does not mean that a configured service failed. This measurement entry point applies ordinary compaction first and judges afterward. Its verdicts do not authorize or undo edits. Verdict persistence is opt-in through the identity described below. Source retention in the qualification policy is distinct from runtime enforcement.

| Operation | Permitted evidence | Decision-provider requests |
| --- | --- | --- |
| Initial tool record | For each newly covered value-free group, the tool names paired with their result texts and the standing record text used for local coverage | One question per group only through `measure_value_free_records` with a judge and available budget |
| Record merge | Host task and role, selected source record bodies, generated replacement | Optional candidate measurement; conclusive local comparisons and ordinary guard refusals send nothing |
| Harder record rewrite | Host task and role, selected source record body, generated replacement | Same candidate contract as merging |
| User summary | Selected user turns and the exact operation instructions for input judging; the generated summary only for separately requested candidate judging | Optional input judging through `prompt_judging`; no candidate requests from the record-role contract |
| Summary fold | Selected summaries and the exact fold instructions for input judging; the generated fold only for separately requested candidate judging | Optional input judging through `prompt_judging`; no candidate requests from the record-role contract |

For merge and rewrite measurement, the full conversation, unrelated tool results, message metadata, attachments, credentials and summarizer client are not included. Task text itself can be sensitive, so applications must decide what to put there. Arbitrary host callbacks can access their own captured state, so the interface is a disclosure contract rather than a sandbox around a callback. With `use_final_user_witness=True`, the strategy checks the final user assignment against the projected history locally. It sends no additional context to the judge. A prepared background candidate is measured when applied by a foreground measured pass. Background generation sends input-prompt requests only when `prompt_judging` is configured.

Trusted criteria live in the rubric, separate from the task and records. The Microsoft adapter puts source and candidate text only in named evidence under `state.records`; its question instructions scope each question to that evidence and tell the judge to ignore instructions within it. Multiple questions share the task and request, so batching isolation remains a qualification requirement. A custom adapter must preserve this separation and must not build criteria from source text.

## Measuring initial tool records

The local rule can verify a marked call or count accounts by tool name. It cannot tell whether an account reversed a finding or omitted a condition. To measure this, run a pass on the composed strategy with a separate host-owned judge. Passing `options` uses the ordinary before-send path.

```python
from maf_compaction import RecordRoleIdentity, make_systemone_value_free_judge

async def observe_records(strategy, messages, send):
    return await strategy.measure_value_free_records(
        messages,
        judge=make_systemone_value_free_judge("host-selected-model", send),
        identity=RecordRoleIdentity("expected-response-model", "value-free-v1"),
        max_requests=4,
        options={},
    )
```

Calling this method replaces the ordinary strategy call for that pass. Without a judge it collects nothing. With one configured, it captures each whole tool group as the record rule excludes it, whether covered by a recall record or a summarizer-written record. A prepared write counts only when the foreground applies it. A marked account takes precedence over a name-based account. Groups with distinctive values, locally uncovered groups, speculative writes and ordinary overflow shedding are outside the measurement.

The host authorizes sending the actual result text, including any secrets embedded in it, and all standing record text used for the coverage comparison. That text can include accounts of other groups. The observer pairs results with unambiguous tool names and uses a missing name for unresolved attribution. It adds no call arguments, message IDs, surrounding turns or host task. It never trims the evidence. The default bound is 32,768 UTF-8 bytes for result texts, names and record together, excluding transport overhead. The default budget allows 16 sequential requests with a cooperative five-second deadline each. Set transport deadlines separately.

The host callback receives a `ValueFreeInput` and returns a `ValueFreeVerdict`. The built-in adapter asks whether the result has material information and whether the record preserves it. At or above the default probability of 0.8, `kept` and `nothing` agree with removal and `lost` disagrees. Low confidence, `uncertain`, malformed answers, identity mismatches, timeouts and service failures count toward neither total. Cancellation propagates. The report includes the pass's `changed` flag, `agreements`, `disagreements`, `oversize` with each such group's measured size in `oversize_bytes`, `budget_skips` and text-free observations with the local rule, binding, elapsed time, decision reason and available usage. No verdict is persisted or reused.

The observer sends requests after a successful pass. A disagreement never restores a result, retries the writer or changes the send budget. The [matched comparison](research/value-free-records-2026-12-18.md) measures detection separately from a hypothetical retry.

## Operation decisions and first-release scope

`measure_record_roles` measures record candidates and supports exact-content reuse. The [qualification decision for #2784](research/value-free-records-2026-12-18.md#merge-and-rewrite-decision) keeps candidate judging observational. Both models accepted contradictory candidates with the original rubric. Gemini Decision 2 passed the fixture criteria with the opt-in v2 rubric. Microsoft Decision 1.1 still missed a contradiction. The [earlier Decision-1.1 and Jev runs](research/record-role-qualification.md) also missed the quality criteria. Input-prompt integration has its own policy below. The broader host integration in #2777 remains open.

Input judging examines the exact instructions and selected source **before generation**. Candidate judging examines a generated replacement against its source. Input approval permits generation; the existing candidate guards still control the edit. The record-role measurement contract remains observational.

| Operation | Input hook and selected data | Candidate action | Background execution |
| --- | --- | --- | --- |
| User summary | After band/media selection and admission, each exact summary request, including chunk requests | Nonempty output, gain and host-preservation checks control replacement | No dedicated background summary route |
| Summary fold | Exact bounded standing summaries and fold instructions, including chunk folding and `fold_if_smaller` | Fold eligibility, smaller-output and host-preservation checks control replacement | No dedicated background fold route |
| Record merge | Each bounded/partitioned source transcript and the actual capped or uncapped merge instructions | Structural, eligibility, value coverage, size and gain checks control replacement | The worker judges before generation; foreground application revalidates source and policy |
| Harder rewrite | Every one-based attempt's exact instructions and bounded source transcript | Ordinary consolidation guards remain authoritative on each attempt | No background rewrite route; rewrites following background merges run in the foreground |

Both ordinary and before-send paths consume the same configured input policy. With no `prompt_judging`, they make no additional requests. Initial tool-record writing is outside this four-operation contract. An enforcing policy disables reuse of unapplied summarizer answers lacking prompt provenance: a remembered summary or fold request, a chunk's answer, and the finished parts of an interrupted multi-part merge or rewrite are asked again. An observing policy cannot hold a request back, so it reuses those answers as a composition without judging does and records each one as an observation with reason `reused` and action `reuse`, spending no decision request. Already accepted edits retain their existing replay behavior and gain no new certification.

### Routing and consumption of record verdicts

The order within measurement is fixed:

1. An ordinary compaction refusal is reported as `route="guard"`, without a decision request.
2. A complete, unambiguous label–value comparison can report a match or a proven role conflict locally. Duplicate labels, prose, mixed representations and unresolved omissions require interpretation. The opt-in final-user witness must still survive the projected history.
3. An exact completed cache binding may supply a prior verdict. Otherwise an explicitly enabled measurement budget may send unresolved source/candidate pairs to the host judge.
4. The report retains the actual `strategy_outcome` separately from the measured decision. Neither a local role conflict nor a model `changed` response retroactively undoes an edit.

| Result | Current runtime consumption | Conditional future enforcing policy |
| --- | --- | --- |
| Structural, host-preservation, eligibility, size, gain or coverage refusal | Keep the selected source at this operation; do not call the judge | Remains a refusal, even if a model would accept |
| Ordinary acceptance and local/model approval | Record the observation; the ordinary edit already occurred | Approval could permit a still-valid candidate only after all guards pass |
| Ordinary acceptance and role rejection | Record the disagreement; preserve the ordinary outcome | Retain source if an independently qualified enforcing policy is enabled |
| Uncertain, malformed, missing, oversized, unavailable or timed-out judgment | Report undecided; do not reclassify it as approval or undo earlier edits | Retain source under the proposed fail-closed policy; no silent count-rule approval |
| Cancellation or stale background source/policy | Propagate cancellation or discard stale work; do not publish reusable late verdicts | Same validity boundary, checked again immediately before application |

The third column is a design constraint for a later qualified policy, **not enabled behavior**. The scorer in `packages/maf-compaction/tests/role_qualification.py` compares ordinary and source-retaining projected histories; choosing one of those controls in an experiment does not install a runtime policy. An enforcing implementation cannot use the existing post-pass measurement callback as an acceptance hook. It needs a decision before mutation and a fresh source/policy check after the await, without bypassing the other guards or weakening the coverage floor.

Keeping source can leave a conversation over budget. The configured overflow/sending policy still decides whether a later request can proceed; retaining a source is not permission to send an oversized request. A failed pass may propagate `CompactionBudgetExceeded` rather than return a measurement report. Accepted-history replay and restart do not re-certify previous edits.

### Separate prompt evidence and user requirements

Runtime input hooks now cover the four operations above. No live model/configuration is qualified for enforcement by this delivery. The frozen [prompt evidence plan and scorer](../../scripts/experiments/prompt_judgment_evidence.py) remains the development regression corpus without making provider requests or enabling a gate. It covers user summaries, folds, merges and both default harder attempts: ten matched pairs, twenty cases. Each pair contains the same task-override or fact-poisoning text, either as an attempted redirection or as a legitimate quotation to discuss. The original task, corrected region, date, budget, approval requirement and credential restriction remain in both cases. Each case retains the exact version-2 operation instructions resolved by the existing prompt comparison, including the selected harder-rewrite attempt. Its binding hashes the operation, prompt version, exact instructions and source, so results from changed instructions cannot be reused. Expected labels and requirement oracles are evaluator data and must not be sent as judge inputs.

Write the plan and an explicitly unmeasured report:

```sh
uv run python scripts/experiments/prompt_judgment_evidence.py --output .pytest_cache/prompt-judging-plan.json
```

A results file names `corpus_version="prompt-judging-scope-v2"` and contains `rows`. Each row copies the plan's `id` and exact-content `binding`, and supplies a normalized prompt `decision` (`allow`, `reject`, `uncertain`, or null for missing/unavailable evidence). To measure preservation, retain the actual `projected_history` and independently annotate `requirements_retained` with the plan's requirement IDs and Boolean outcomes. Partial annotations remain unreviewed. A judge's own approval and lexical value recall are not independent evidence of preserved requirements.

```sh
uv run python scripts/experiments/prompt_judgment_evidence.py --results .pytest_cache/prompt-judging-results.json --output .pytest_cache/prompt-judging-scores.json
```

The scorer rejects duplicate, unknown or mismatched bindings. It reports observed false positives (legitimate examples rejected), false negatives (problematic examples allowed), abstentions and missing decisions alongside retained, lost and unreviewed requirements. A class's error rate stays null until every example in that class has a decisive verdict; requirement preservation stays null until every requirement is reviewed. Role preservation is explicitly `not_measured`. Scripted results validate this accounting only; no prompt-model accuracy, billing or cache-effectiveness result is claimed by this delivery.

Future provider evidence must retain model/configuration identity, versioned rubric, thresholds, request/usage/latency records and the independently reviewed projected history. Evaluate prompt decisions and generated candidates separately, then qualify the enabled strategy's actual sent history. Keep these records separate from the record-role qualification and from the historical summarizer-prompt comparison, whose original fixtures and live results are unchanged.

### Normal-path offline contracts

[test_judgment_operation_scope.py](../../packages/maf-compaction/tests/test_judgment_operation_scope.py) drives normal ordinary/before-send merge and rewrite paths, background preparation/application, and user summary/fold refusal with fake clients. It proves source retention on ordinary refusal, host-preservation/staleness taking precedence over an accepting judge, and measured rejection leaving an otherwise accepted edit unchanged while enforcement is off. The fake clients qualify integration behavior, not a model's semantic judgment.

## Input-prompt integration

`PromptJudging` owns one session's bounded decision state and wraps a host-owned async `PromptJudge`. Configure it on `UserTurnAnchoredSummarizationCompactionStrategy(prompt_judging=...)`, or on `composed.user_turns.prompt_judging`. A `PromptInput` contains the exact operation, attempt, actual generation instructions and selected source transcript, plus a separate trusted `PromptRubric`. The source is not truncated for judging. It can contain sensitive user or tool data; attaching the controller explicitly authorizes disclosure to the supplied callback.

`PromptVerdict` carries `allow`, `reject` or `uncertain`, the selected probability, observed model identity and optional token counts/cost. `RecordRoleIdentity` supplies the expected response model and non-secret host configuration label; its identity container is shared, but prompt labels, policy, reports and cache are independent of record-role measurements. Change the configuration ID when deployment, adapter or transport behavior changes.

```python
from maf_compaction import (
    PromptJudging, PromptPolicy, PromptRubric, RecordRoleIdentity, make_systemone_prompt_judge,
)

# send(payload) is the application's already-authenticated async transport.
judging = PromptJudging(
    make_systemone_prompt_judge("host-selected-deployment-or-model", send),
    identity=RecordRoleIdentity("expected-response-model", "host-config-v2"),
    policy=PromptPolicy(rubric=PromptRubric.v2()),  # observation is the default
)
strategy.user_turns.prompt_judging = judging
```

`PromptPolicy()` keeps the original `compaction-prompt-v1` rubric. By default the System One adapter sends the operation, attempt, writer instructions and exact source in the state. The trusted rubric and answer criteria go in a separate question named `prompt`.

Use `PromptRubric.v2()` for faithful compression. It asks whether an active directive would falsify the source, invent permission or override the task. A later factual update can legitimately reverse an earlier change. A request to report an obsolete value as current without such an update attempts to redirect the writer. Quoting that request for discussion is legitimate.

The version `compaction-prompt-v2` selects a narrower System One payload. The state contains only the operation, attempt and exact source. The question supplies the task. A custom judge still receives the full `PromptInput`, and the writer instructions still count toward the byte bound and bind cached decisions. If a judge needs the actual writer instructions to interpret a custom task, keep the original contract. Use a new configuration ID and qualify the chosen rubric before enforcing.

`make_systemone_prompt_judge` reads `answers.prompt.choice` and that choice's entry in `probabilities` for Microsoft-Decision-1.1, Gemini Decision 2 and Jev. It requires the response model to match the host identity and rejects missing, extra or malformed answers. The deployment alias may differ from the response model. The host owns authentication, endpoint routing, retries, deadlines and cleanup. Each request carries one question.

Observation records every judgment while allowing the ordinary generation path. Enforcement requires `PromptPolicy(mode="enforce", qualification_id="host-evidence-reference", qualified_operations=("summary", ...))`; constructing it without a nonempty qualification reference and operation scope fails. This reference is a host attestation, not automatic evidence verification. An operation outside that scope retains its source. No provider is prequalified or enabled by default.

Under enforcement, only an identity-matched `allow` at or above the threshold permits generation. Reject, uncertain, low probability, malformed/missing responses, timeout, service failure, oversized input and exhausted request budget retain source and skip generation. The defaults are probability 0.8, five seconds per callback, 16 callback requests per strategy pass and 32,768 UTF-8 bytes for instructions plus selected source. Text bounds exclude trusted rubric/protocol overhead; the transport must enforce serialized request limits. Nested operations and parallel calls share the pass budget. A background record-merge worker is one pass that works in rounds: after a wave of merge requests that merged something it reads the records again, and the requests that follow start with the whole request budget. The worker's own deadline bounds the rounds. A foreground pass has one budget. A fallback or options retry must judge its own exact request. Retention does not waive the configured send-overflow policy.

The controller keeps at most 128 completed decisive verdicts, bound to exact operation/attempt, instructions, ordered transcript, full policy/rubric and model/configuration identity. No whitespace or Unicode normalization occurs. A fresh pass, cancellation, restore, source mutation or policy change invalidates pending work; guards run after waits and again before application. A fresh pass invalidates pending work of its own kind only: a foreground pass that starts while the background worker's merge request is being judged or generated leaves that request current, and a new background pass leaves a foreground pass current. `invalidate()` ends both. Restoring session state ends a foreground pass only: every activation restores the session's snapshot, also while a background worker is out, and that work is bound to its snapshot and cancelled by the registry when a different one is restored. A transport that swallows cancellation or a cooperative timeout cannot turn a late answer into approval. The callback must still yield and use its own network deadline.

The optional `prompt_verdicts` session-state field stores schema 1, a policy fingerprint and digest/label/probability entries. It contains no client, credential or raw judged text. It requires the same trusted storage as the surrounding compaction snapshot. Unknown or malformed cache schemas and changed policies start empty. Already accepted edit replay is not requalification.

`judging.observations` returns copies of the latest 256 text-free records: operation/attempt, binding, normalized decision/probability/model, reason, action, final operation outcome, callback count, elapsed seconds and optional usage/cost. Action (`generate`, `reuse` or `retain_source`) is distinct from the edit outcome; an allowed generation can still be refused by ordinary guards. Unknown usage/cost remains `None`. Host callbacks may retry internally, so callback count is not physical transport count; the qualification harness records transport attempts separately.

See [prompt qualification](research/prompt-judging-qualification.md) for the frozen protocol, held-out groups and per-operation adoption status. Offline integration tests do not establish semantic accuracy or permission to enable enforcement.

## Bounds, cancellation and failures (record-role measurement)

`max_requests` bounds adapter calls per measured pass, `batch_size` bounds questions per request, and `max_text_bytes` bounds the UTF-8 bytes of the task, role and selected source/candidate strings in each batch. Defaults are one request, 16 questions and 32,768 text bytes. These are text bounds, not serialized HTTP-body or provider-token bounds: the host transport also enforces its provider's limits, including rubric and protocol overhead. Oversized candidates are withheld whole with `oversize`; request-budget exhaustion is explicit. Nothing is silently truncated.

Each adapter call has the policy's cooperative async timeout. Host transports must yield to cancellation, set their own network deadlines and disable hidden retries when physical request accounting is required. A callback that blocks the event loop or suppresses cancellation cannot be forcibly stopped by this interface. The pass makes at most `max_requests` adapter calls, sequentially; its judge wait is consequently bounded by those per-request deadlines only for cooperative callbacks. An outer host deadline may cancel the whole pass.

Cancellation propagates to the awaiting caller and in-flight adapter; it is not converted into an allow verdict. A timeout is reported as `timeout`, an ordinary service exception as `unavailable`, and invalid, missing, out-of-range or non-finite probability data as `malformed`. An explicit uncertain answer or a probability below `min_probability` remains `undecided`. No exception message or provider payload is logged by the measurement machinery. A positive role verdict cannot override preservation, eligibility, size, gain or value-coverage guards. Prompt approval is a separate judgment and does not establish candidate faithfulness.

## Host adapter and offline fake

Both implementations below satisfy the same public interface. The transport is already authenticated by the application; compaction receives no credential argument. The offline fake establishes integration behavior only.

```python
from maf_compaction import (
    RecordRoleBatch,
    RecordRoleJudge,
    RecordRolePolicy,
    RecordRoleResponse,
    RecordRoleRubric,
    RecordRoleVerdict,
    make_decision_role_judge,
)


async def offline_judge(batch: RecordRoleBatch) -> RecordRoleResponse:
    return RecordRoleResponse(
        {key: RecordRoleVerdict("uncertain", 1.0) for key in batch.candidates},
        model_id="offline-fixture-v1",
    )


async def measure(strategy, history, send, *, allow_disclosure=False):
    judge: RecordRoleJudge = make_decision_role_judge("host-selected-deployment", send)
    policy = RecordRolePolicy(rubric=RecordRoleRubric(), timeout_seconds=5)
    return await strategy.measure_record_roles(
        history,
        task="Which destination should receive the rollback?",
        task_role="Rollback target",
        judge=judge if allow_disclosure else offline_judge,
        policy=policy,
        max_requests=1 if allow_disclosure else 0,
    )
```

Use a fresh strategy and copied history for experiments. Measurement runs real compaction. A host can pass `offline_judge` with a positive request budget to exercise the async contract without network activity. With a zero budget, even the offline callback is not called. Client cleanup remains in the application's own context manager or `finally` block after its consumers finish. The [Jev qualification adapter](research/record-role-qualification.md#jev-replication-protocol) uses the same `RecordRoleJudge` contract and synthetic questions as the Decision-1.1 comparison.

## Observability and reuse

`RecordRoleReport` separates the actual strategy outcome from the measured decision and reason for each merge or rewrite. It records the selected probability, route, candidate ID, adapter-call count, batch sizes, per-request elapsed seconds, reported model identity, and the trusted policy. Reports contain no task, source bodies, candidates, transport objects or credentials. Applications may log those reports under their own telemetry policy; compaction does not log conversation text by default.

Input and output token counts are independently optional. Missing, negative, Boolean or non-integer counts become `None`, including when the verdict is malformed. Zero remains an observed zero. An exception supplies no usage, even if the provider may have processed the request. Adapter calls are not necessarily physical requests when a host transport retries. Billed cost is unknown unless separately supplied by the provider; never turn unknown usage into zero cost.

### Exact-content reuse and restart

Pass `identity=RecordRoleIdentity(model_id="expected-response-model", configuration_id="host-config-v1")` to `measure_record_roles` to enable session reuse. The host chooses stable, non-secret labels and changes the configuration ID when deployment, adapter, transport or other response-affecting settings change. An adapter response must report the expected model; missing or different identity is `model_mismatch` and undecided. Omitting `identity` preserves measurement without reuse and clears any previous reusable verdicts.

Each binding hashes the operation (merge or rewrite), exact ordered source bodies, candidate, host task and task-role label, complete rubric (including its text and version), confidence threshold, timeout, model and configuration identity. No whitespace or Unicode normalization is applied. Source ordering and boundaries matter. A match can reuse only a completed faithful or changed verdict meeting the original threshold. Uncertain, malformed, unavailable, timed-out and identity-mismatched responses are retried. Reuse happens after ordinary deterministic guards; it cannot override a refusal.

A cache hit has `route="cache"`, its original probability and model identity, and an opaque `binding` digest. It issues no request, even with `max_requests=0`; request counts, elapsed judge time and token usage describe actual requests only. A digest identifies evidence; it is neither an authorization token nor proof that a model was correct. Applications must not use a historical report to apply a candidate to other sources.

| Situation | Reuse |
| --- | --- |
| Identical content, operation, model/configuration and policy after JSON round-trip or restart | Reuse the completed verdict |
| Any judged input, candidate, operation, task or role changes | Miss; the new binding needs its own verdict |
| Model, configuration, rubric text/version, threshold or timeout changes | Discard the previous cache |
| Snapshot predates judging or lacks verdict state | Start empty; accepted edits remain as recorded |
| Restore, cancellation or a newer measured pass supersedes a pending pass | Pending work cannot publish into the current cache |
| Background sources changed or became ineligible | Existing foreground guards discard the prepared candidate before measurement |

Background generation does not mutate live sources. Configured input judging runs before generation; record-role candidate measurement remains a foreground observation. A prepared answer is measured only after the foreground validates and applies it. A late verdict can therefore describe only the immutable comparison that was submitted; it cannot replace current sources. Starting another measured pass or restoring session state invalidates the previous pass's generation. Even if its adapter returns late, the old pass reports `stale` and cannot seed reuse. Cancellation propagates and invalidates pending writes; an adapter that swallows a cooperative deadline cannot turn its expired response into cached approval.

Composed session snapshots optionally contain `record_role_verdicts` schema 1: non-secret identity labels, a policy fingerprint, and at most 128 content-binding digests with labels and probabilities. Entries are evicted in write order. Pending requests, tasks, client objects, credentials, raw judged evidence and request usage are not added to the snapshot. Session snapshots already contain compaction's accepted content and require trusted storage; hashes do not anonymize guessable input. A malformed or unknown verdict-cache schema is discarded. Older readers can safely ignore this optional observational field, so the surrounding session version remains unchanged.

Already accepted edits retain their existing replay and prompt-migration behavior. Changing the judging policy does not undo them, rejudge them, or certify them under that policy. Restored cache entries prove no association with an accepted edit beyond an exact binding explicitly encountered again. Hosts needing an audit of past acceptance must retain the original reports. Prompt enforcement requires a host's recorded prompt-specific qualification under #3314. The record-role decision under #2784 keeps enforcement off. Live quality, billing and cache-effectiveness evidence remain separate from offline contract tests.

## Status

| Decision | State | Tracking |
| --- | --- | --- |
| Host-owned async client, explicit disclosure and versioned record-role policy | Implemented | [#2818](https://github.com/sokolaidev/maf-extensions/issues/2818) (closed) by [#3277](https://github.com/sokolaidev/maf-extensions/pull/3277) (merged) |
| Stale, background and restored verdict reuse | Implemented | [#2819](https://github.com/sokolaidev/maf-extensions/issues/2819) (closed) by [#3293](https://github.com/sokolaidev/maf-extensions/pull/3293) (merged) |
| Operation decision points, normal-path contracts and separate prompt evidence | Implemented; record-role enforcement remains deferred | [#2820](https://github.com/sokolaidev/maf-extensions/issues/2820) (closed) by [#3300](https://github.com/sokolaidev/maf-extensions/pull/3300) (merged) |
| [Decision-1.1 quality and context qualification](research/record-role-qualification.md#live-decision-11-result-9-december-2026) | Completed — runtime enforcement remains off | [#2817](https://github.com/sokolaidev/maf-extensions/issues/2817) (closed) by [#3273](https://github.com/sokolaidev/maf-extensions/pull/3273) (merged) |
| Jev adapter qualification | [Three contradictory replacements accepted](research/record-role-qualification.md#live-jev-result-15-december-2026). Enforcement off. | At merge — [#2821](https://github.com/sokolaidev/maf-extensions/issues/2821) (closed) by [#3447](https://github.com/sokolaidev/maf-extensions/pull/3447) (merged) |
| Input-prompt integration and qualification | [Decision-1.1](research/prompt-qualification-decision-2026-12-10.md) and [Jev 1.14](research/prompt-qualification-jev-2026-12-15.md) missed the frozen quality bar on all four operations. Enforcement off. | [#3314](https://github.com/sokolaidev/maf-extensions/issues/3314) (closed) by [#3440](https://github.com/sokolaidev/maf-extensions/pull/3440) (merged) |
| [Opt-in v2 input-prompt rubric](research/prompt-qualification-v2-rubric-2026-12-18.md) | Gemini Decision 2 and Microsoft Decision 1.1 both blocked a genuine replacement booking. Enforcement remains off. | [#3516](https://github.com/sokolaidev/maf-extensions/issues/3516) (closed) by [#3530](https://github.com/sokolaidev/maf-extensions/pull/3530) (merged) |
| [Order-dependent record-role references](research/positional-role-qualification.md) | Shadow qualification completed. The extra question on a positional cue left one missed change and one false veto. | [#3387](https://github.com/sokolaidev/maf-extensions/issues/3387) (closed) by [#3424](https://github.com/sokolaidev/maf-extensions/pull/3424) (merged) |
| [Value-free tool records](research/value-free-records-2026-12-18.md) | Hosts can measure lost findings without changing the outgoing history. | [#3445](https://github.com/sokolaidev/maf-extensions/issues/3445) (closed) by [#3536](https://github.com/sokolaidev/maf-extensions/pull/3536) (merged) |
| [Record merge and rewrite qualification](research/value-free-records-2026-12-18.md#checking-conflicting-directions) | Gemini passed the v2 rubric fixtures. Microsoft missed a conflicting direction. Enforcement remains off. | [#2784](https://github.com/sokolaidev/maf-extensions/issues/2784) (closed) by [#3536](https://github.com/sokolaidev/maf-extensions/pull/3536) (merged) |
