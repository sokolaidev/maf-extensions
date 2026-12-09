# Host-owned decision clients

Compaction accepts an asynchronous decision function independently of its summarizer. The host chooses the provider, endpoint, deployment, credentials and transport, and owns the client's lifetime. Constructing a judge does not discover credentials, open a connection or create cloud resources. Compaction never enters, closes or disposes the client. Provider SDKs are optional; the Microsoft adapter accepts a host-supplied async `send(payload)` function.

## Interface and policy

`RecordRoleJudge` accepts a `RecordRoleBatch` and returns either a `RecordRoleResponse` or a mapping from the batch's integer question IDs to `RecordRoleVerdict`. Each verdict contains `faithful`, `changed` or `uncertain` and the selected answer's probability. No generated explanation is required. IDs belong to one measured pass; an unknown ID makes that batch's verdicts malformed, and a missing ID leaves that question undecided. Duplicate comparisons share a question only within that pass.

The batch contains the host's task, an optional task-role label, the selected source bodies and candidate for each question, and a trusted `RecordRoleRubric`. The immutable rubric carries a version, instructions and definitions for the three answers. `RecordRolePolicy` supplies that rubric, `min_probability` and `timeout_seconds`. The defaults are `record-role-v1`, 0.8 and five seconds per request. A host changes the version when it changes the rubric, and requalifies changed criteria or thresholds. Version strings describe policy; they do not prove that a provider followed it.

The Microsoft adapter uses the named deployment explicitly supplied to `make_decision_role_judge`. It accepts verdicts only when the response identifies `Microsoft-Decision-1.1` and its named answers match the requested questions. `RecordRoleResponse.model_id` and each `RecordRoleRequest.model_id` retain the adapter-reported identity independently of verdict validity. A custom judge supplies the actual identity it observed, or leaves it `None`; a mapping-only response has unknown identity and usage. The host records a separate non-secret configuration identifier when deployment settings matter. Endpoint URLs, credentials and client objects are not identity fields.

## Disclosure boundary

The host authorizes disclosure by explicitly calling `measure_record_roles` with a judge and a positive request budget. Ordinary strategy calls make no decision requests. `max_requests=0` permits local comparison only and reports unresolved cases as `request_budget`; it does not mean that a configured service failed. This measurement entry point applies ordinary compaction first and judges afterward. Its verdicts do not authorize or undo edits, and no verdict is persisted. Source retention in the qualification policy is distinct from runtime enforcement.

| Operation | Permitted evidence | Decision-provider requests |
| --- | --- | --- |
| Record merge | Host task and role, selected source record bodies, generated replacement | Optional candidate measurement; conclusive local comparisons and ordinary guard refusals send nothing |
| Harder record rewrite | Host task and role, selected source record body, generated replacement | Same candidate contract as merging |
| User summary | Selected user turns and the exact operation instructions for input judging; the generated summary only for separately requested candidate judging | Operation wiring is tracked in #2820; no requests from this contract |
| Summary fold | Selected summaries and the exact fold instructions for input judging; the generated fold only for separately requested candidate judging | Operation wiring is tracked in #2820; no requests from this contract |

For record measurement, the full conversation, unrelated tool results, message metadata, attachments, credentials and summarizer client are not included. Task text itself can be sensitive, so applications must decide what to put there. Arbitrary host callbacks can access their own captured state, so the interface is a disclosure contract rather than a sandbox around a callback. With `use_final_user_witness=True`, the strategy checks the final user assignment against the projected history locally. It sends no additional context to the judge. A prepared background candidate is measured when applied by a foreground measured pass. Background generation itself does not send decision requests.

Trusted criteria live in the rubric, separate from the task and records. The Microsoft adapter puts source and candidate text only in named evidence under `state.records`; its question instructions scope each question to that evidence and tell the judge to ignore instructions within it. Multiple questions share the task and request, so batching isolation remains a qualification requirement. A custom adapter must preserve this separation and must not build criteria from source text.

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

Reports are measurement evidence, not reusable verdict certificates. Client objects and credentials stay outside session snapshots. A restored or replayed edit does not acquire a fresh judgment or a new rubric identity. Exact-content, model/configuration and policy binding for future verdict reuse belongs to #2819, and the operation points that enforce judgments belong to #2820. Live quality and cache-effectiveness evidence remain separate from fake-client contract tests.

## Status

| Decision | State | Tracking |
| --- | --- | --- |
| Host-owned async client, explicit disclosure and versioned record-role policy | Implemented | [#2818](https://github.com/sokolaidev/maf-extensions/issues/2818) (closed) by [#3277](https://github.com/sokolaidev/maf-extensions/pull/3277) (merged) |
| Stale, background and restored verdict reuse | Open | [#2819](https://github.com/sokolaidev/maf-extensions/issues/2819) (open) |
| Prompt/candidate operation wiring and enforcement | Open | [#2820](https://github.com/sokolaidev/maf-extensions/issues/2820) (open) |
| [Decision-1.1 quality and context qualification](research/record-role-qualification.md#live-decision-11-result-9-december-2026) | Completed — runtime enforcement remains off | [#2817](https://github.com/sokolaidev/maf-extensions/issues/2817) (closed) by [#3273](https://github.com/sokolaidev/maf-extensions/pull/3273) (merged) |
| Jev adapter qualification | Open | [#2821](https://github.com/sokolaidev/maf-extensions/issues/2821) (open) |
