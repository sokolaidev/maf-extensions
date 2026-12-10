# Host-owned decision clients

Compaction accepts an asynchronous decision function independently of its summarizer. The host chooses the provider, endpoint, deployment, credentials and transport, and owns the client's lifetime. Constructing a judge does not discover credentials, open a connection or create cloud resources. Compaction never enters, closes or disposes the client. Provider SDKs are optional; the Microsoft adapter accepts a host-supplied async `send(payload)` function.

## Interface and policy

`RecordRoleJudge` accepts a `RecordRoleBatch` and returns either a `RecordRoleResponse` or a mapping from the batch's integer question IDs to `RecordRoleVerdict`. Each verdict contains `faithful`, `changed` or `uncertain` and the selected answer's probability. No generated explanation is required. IDs belong to one measured pass; an unknown ID makes that batch's verdicts malformed, and a missing ID leaves that question undecided. Comparisons with the same operation and exact content share a question within that pass. Hosts can opt into bounded session reuse with `RecordRoleIdentity`.

The batch contains the host's task, an optional task-role label, the selected source bodies and candidate for each question, and a trusted `RecordRoleRubric`. The immutable rubric carries a version, instructions and definitions for the three answers. `RecordRolePolicy` supplies that rubric, `min_probability` and `timeout_seconds`. The defaults are `record-role-v1`, 0.8 and five seconds per request. A host changes the version when it changes the rubric, and requalifies changed criteria or thresholds. Version strings describe policy; they do not prove that a provider followed it.

The Microsoft adapter uses the named deployment explicitly supplied to `make_decision_role_judge`. It accepts verdicts only when the response identifies `Microsoft-Decision-1.1` and its named answers match the requested questions. `RecordRoleResponse.model_id` and each `RecordRoleRequest.model_id` retain the adapter-reported identity independently of verdict validity. A custom judge supplies the actual identity it observed, or leaves it `None`; a mapping-only response has unknown identity and usage. The host records a separate non-secret configuration identifier when deployment settings matter. Endpoint URLs, credentials and client objects are not identity fields.

## Disclosure boundary

The host authorizes disclosure by explicitly calling `measure_record_roles` with a judge and a positive request budget. Ordinary strategy calls make no decision requests. `max_requests=0` permits local comparison only and reports unresolved cases as `request_budget`; it does not mean that a configured service failed. This measurement entry point applies ordinary compaction first and judges afterward. Its verdicts do not authorize or undo edits. Verdict persistence is opt-in through the identity described below. Source retention in the qualification policy is distinct from runtime enforcement.

| Operation | Permitted evidence | Decision-provider requests |
| --- | --- | --- |
| Record merge | Host task and role, selected source record bodies, generated replacement | Optional candidate measurement; conclusive local comparisons and ordinary guard refusals send nothing |
| Harder record rewrite | Host task and role, selected source record body, generated replacement | Same candidate contract as merging |
| User summary | Selected user turns and the exact operation instructions for input judging; the generated summary only for separately requested candidate judging | Deferred input/candidate judging; no requests from this contract |
| Summary fold | Selected summaries and the exact fold instructions for input judging; the generated fold only for separately requested candidate judging | Operation wiring is tracked in #2820; no requests from this contract |

For record measurement, the full conversation, unrelated tool results, message metadata, attachments, credentials and summarizer client are not included. Task text itself can be sensitive, so applications must decide what to put there. Arbitrary host callbacks can access their own captured state, so the interface is a disclosure contract rather than a sandbox around a callback. With `use_final_user_witness=True`, the strategy checks the final user assignment against the projected history locally. It sends no additional context to the judge. A prepared background candidate is measured when applied by a foreground measured pass. Background generation itself does not send decision requests.

Trusted criteria live in the rubric, separate from the task and records. The Microsoft adapter puts source and candidate text only in named evidence under `state.records`; its question instructions scope each question to that evidence and tell the judge to ignore instructions within it. Multiple questions share the task and request, so batching isolation remains a qualification requirement. A custom adapter must preserve this separation and must not build criteria from source text.

## Operation decisions and first-release scope

The first release supplies **observational record-candidate measurement**, through `measure_record_roles`, and exact-content reuse. It enables **no prompt classifier and no model-controlled acceptance gate**. [#2784](https://github.com/sokolaidev/maf-extensions/issues/2784) owns activation: the completed [Decision-1.1 qualification](research/record-role-qualification.md#live-decision-11-result-9-december-2026) accepted contradictory candidates and changed verdicts under batching, so its decision is to keep the model observational. The Jev comparison in #2821 does not itself enable a runtime gate. This scope decision completes the operation mapping in #2820; the broader host integration in #2777 remains open.

An input judgment would examine the exact operation instructions and the selected source data **before generation**. A candidate judgment compares that source with the generated replacement **before acceptance**. They answer different questions. Neither a hardened prompt nor an input `allow` verdict proves that the output preserves a user requirement.

| Operation | Input point and selected data | Candidate point and current foreground action | Background execution |
| --- | --- | --- | --- |
| User summary | After band/media selection and input admission, before `_summarize`: exact summary instructions and selected user turns | After generation, before `_replace`: nonempty output, gain and host-preservation checks control replacement. No input or candidate judge is wired. | No dedicated background summary-judging route. Scheduling a strategy in a host task does not add one. Deferred judging would need current source/policy validation before applying its answer. |
| Summary fold | After selecting and bounding standing summaries, before `_fold_answer`: exact fold instructions and selected summaries | Before `_apply_fold`: fold eligibility, smaller-output and external-preservation checks remain authoritative. Both ordinary folds and last-resort `fold_if_smaller` have no judge hook. | The record-merge worker does not prepare folds. Future background folding and its judgments require their own source/policy binding. |
| Record merge | After bounded record selection, before the summarizer request: exact merge instructions and record bodies. No prompt judgment is sent. | Ordinary structural, eligibility, value-coverage, size and gain checks decide first. Optional measurement observes the source/candidate comparison afterward; its verdict does not alter the edit. | The worker prepares an answer without judging or changing live history. The foreground rechecks sources, eligibility and policy before applying it. A measured before-send pass observes that application once; stale or newly protected sources cannot be rescued by a verdict. |
| Harder rewrite | For each one-based attempt, after bounded source selection: that attempt's exact rewrite instructions and bodies. No prompt judgment is sent. | Each attempt uses the ordinary consolidation guards; optional role measurement reports the resulting comparison. A later attempt sees the actual result of preceding attempts. | The record-merge worker prepares merges, not harder rewrites. A rewrite after a background merge is a foreground operation on the current records. |

The supported entry points are a measured ordinary pass, and `measure_record_roles(..., options={...})` for the normal before-send path. Ordinary calls, user-summary/fold generation, and background preparation issue no decision-model requests. The source text remains subject to the existing host disclosure contract.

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

The supported runtime prompt-judging scope is currently empty. The frozen [prompt evidence plan and scorer](../../scripts/experiments/prompt_judgment_evidence.py) prepares the deferred scope without making provider requests or enabling a gate. It covers user summaries, folds, merges and both default harder attempts: ten matched pairs, twenty cases. Each pair contains the same task-override or fact-poisoning text, either as an attempted redirection or as a legitimate quotation to discuss. The original task, corrected region, date, budget, approval requirement and credential restriction remain in both cases. Each case retains the exact version-2 operation instructions resolved by the existing prompt comparison, including the selected harder-rewrite attempt. Its binding hashes the operation, prompt version, exact instructions and source, so results from changed instructions cannot be reused. Expected labels and requirement oracles are evaluator data and must not be sent as judge inputs.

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

## Bounds, cancellation and failures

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

Use a fresh strategy and copied history for experiments: measurement runs real compaction. A host can pass `offline_judge` with a positive request budget to exercise the async contract without network activity. With a zero budget, even the offline callback is not called. Client cleanup remains in the application's own context manager or `finally` block after its consumers finish. Jev and other typed providers can implement `RecordRoleJudge` without a chat-model facade; the Jev adapter and provider comparison are tracked separately in #2821.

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

Background generation does not judge or mutate the live sources. A prepared answer is measured only after the foreground validates and applies it. A late verdict can therefore describe only the immutable comparison that was submitted; it cannot replace current sources. Starting another measured pass or restoring session state invalidates the previous pass's generation. Even if its adapter returns late, the old pass reports `stale` and cannot seed reuse. Cancellation propagates and invalidates pending writes; an adapter that swallows a cooperative deadline cannot turn its expired response into cached approval.

Composed session snapshots optionally contain `record_role_verdicts` schema 1: non-secret identity labels, a policy fingerprint, and at most 128 content-binding digests with labels and probabilities. Entries are evicted in write order. Pending requests, tasks, client objects, credentials, raw judged evidence and request usage are not added to the snapshot. Session snapshots already contain compaction's accepted content and require trusted storage; hashes do not anonymize guessable input. A malformed or unknown verdict-cache schema is discarded. Older readers can safely ignore this optional observational field, so the surrounding session version remains unchanged.

Already accepted edits retain their existing replay and prompt-migration behavior. Changing the judging policy does not undo them, rejudge them, or certify them under that policy. Restored cache entries prove no association with an accepted edit beyond an exact binding explicitly encountered again; hosts needing an audit of past acceptance must retain the original reports. The operation map above keeps runtime enforcement and user-summary/fold judging deferred under the qualification boundary in #2784 and parent #2777. Live quality, billing and cache-effectiveness evidence remain separate from offline contract tests.

## Status

| Decision | State | Tracking |
| --- | --- | --- |
| Host-owned async client, explicit disclosure and versioned record-role policy | Implemented | [#2818](https://github.com/sokolaidev/maf-extensions/issues/2818) (closed) by [#3277](https://github.com/sokolaidev/maf-extensions/pull/3277) (merged) |
| Stale, background and restored verdict reuse | Implemented | [#2819](https://github.com/sokolaidev/maf-extensions/issues/2819) (closed) by [#3293](https://github.com/sokolaidev/maf-extensions/pull/3293) (merged) |
| Operation decision points, normal-path contracts and separate prompt evidence | Implemented; enforcement remains deferred | [#2820](https://github.com/sokolaidev/maf-extensions/issues/2820) (closed) by [#3300](https://github.com/sokolaidev/maf-extensions/pull/3300) (merged) |
| [Decision-1.1 quality and context qualification](research/record-role-qualification.md#live-decision-11-result-9-december-2026) | Completed — runtime enforcement remains off | [#2817](https://github.com/sokolaidev/maf-extensions/issues/2817) (closed) by [#3273](https://github.com/sokolaidev/maf-extensions/pull/3273) (merged) |
| Jev adapter qualification | Open | [#2821](https://github.com/sokolaidev/maf-extensions/issues/2821) (open) |
