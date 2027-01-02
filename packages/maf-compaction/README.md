# maf-compaction

[![PyPI](https://img.shields.io/pypi/v/maf-compaction)](https://pypi.org/project/maf-compaction/) [![Python](https://img.shields.io/pypi/pyversions/maf-compaction)](https://pypi.org/project/maf-compaction/) [![License](https://img.shields.io/badge/license-MIT-green)](https://github.com/sokolaidev/maf-extensions/blob/main/LICENSE)

> **Experimental.** Releases before 1.0 may change or remove APIs. Importing the package emits `MafCompactionExperimentalWarning`.

A tool result can fill a model's context window long after the agent has finished using it. `maf-compaction` gives Microsoft Agent Framework (MAF) agents three ways to make room. They can trim old results, keep a record of the values they will need again, or summarize earlier user requests.

Providers can reuse the beginning of a prompt while it stays identical. Editing an early message can make everything after it a cache miss. The strategies keep the opening instructions and recent work intact where possible, and reuse earlier compaction decisions as the conversation grows.

## Install

Use Python 3.12–3.14. The first example runs locally with the base package.

```bash
python -m pip install maf-compaction
```

Work through the examples in order, or go straight to [shared agents](#serving-many-sessions), [session storage](#loading-and-saving-a-session), [budget settings](#per-call-request-budgets-and-chunked-summaries), or [recall diagnostics](#provider-support-for-forced-recall).

## Quickstart

### Trim one tool result locally

Suppose a deployment lookup returns hundreds of health checks with one rollback target buried in the middle. Run this as a Python script to see exactly what position-based trimming keeps. It uses the framework's built-in token estimator.

```python
import asyncio

from agent_framework import CharacterEstimatorTokenizer, Content, Message
from maf_compaction import AnchoredCompactionStrategy, CompactionMiddlewareProvider

tokenizer = CharacterEstimatorTokenizer()


def lookup_deployment(service: str) -> str:
    """Return a sample deployment log for the requested service."""
    checks = "Health check passed.\n" * 200
    return f"{service} deployment\n{checks}Rollback target: build-1846\n{checks}End of log."


log = lookup_deployment("billing")
call = Content.from_function_call("lookup-1", "lookup_deployment", arguments={"service": "billing"})
result = Content.from_function_result("lookup-1", result=log)
messages = [
    Message(role="user", contents=["Check the billing deployment."]),
    Message(role="assistant", contents=[call]),
    Message(role="tool", contents=[result]),
    Message(role="assistant", contents=["I checked the log."]),
]

trim = AnchoredCompactionStrategy(
    max_input_tokens=1_000,
    tokenizer=tokenizer,
    keep_head_groups=1,
    keep_tail_groups=1,
    keep_tokens=64,
)
asyncio.run(trim(messages))
print("End of log retained:", "End of log." in result.result)
print("Rollback target retained:", "build-1846" in result.result)
```

```text
End of log retained: True
Rollback target retained: False
```

The opening request and final reply are the two **anchors**. Between them, the framework treats the lookup and its result as one group. The result keeps its beginning, its end, and a marker showing how many characters were removed. The rollback target was in the removed text.

`keep_tokens` sets a fixed allowance per result. Omit it to give older results an allowance based on their position and `band_share`. `MinimumGainAnchoredCompactionStrategy` also checks the projected saving before accepting an edit. Both strategies can leave a prompt over budget when its protected groups alone are too large.

## Choose a strategy

If the full conversation fits comfortably, keeping it intact preserves the longest possible cached prefix. When history starts crowding the input window, choose according to what the agent will need on its next turn.

| What needs to survive? | Where to start |
| --- | --- |
| The instructions and the latest tool exchange. Older logs can lose detail. | [Anchored trimming](#quickstart). Use the minimum-gain variant if small edits cost too much cached input. |
| Exact values scattered across tool results. | [Tool-result records](#keep-facts-from-tool-results). The model writes down values while it can still see the source. |
| Requirements and corrections spread over a long conversation. | [User-turn summaries](#summarize-user-turns-as-well). Combine them with records when tool results also grow. |
| The current contents of files the agent keeps editing. | [Superseded resources](#superseded-files-and-resources). The host declares which tools read or change each resource. |

## Use the strategy in an agent

Keep the tokenizer and `lookup_deployment` function from the quickstart. For the OpenAI example, install the framework client and set `OPENAI_API_KEY` and `OPENAI_CHAT_MODEL` for a tool-capable model you can use. Other framework chat clients can use the same strategies.

```bash
python -m pip install maf-compaction agent-framework-openai
```

Set the budget from your deployment's input limit and context window. For this example, assume a shared 32,000-token window and reserve 2,000 tokens for the reply. With the OpenAI Responses client, set `store=False` so the framework loads the conversation locally. The harness can then compact the prompt before each model call and the stored history after the turn.

```python
from agent_framework import create_harness_agent
from agent_framework_openai import OpenAIChatClient

client = OpenAIChatClient()
window = 32_000
output_tokens = 2_000
budget = window - output_tokens


def deployment_agent(strategy, *, extra_tools=(), request_middleware=()):
    return create_harness_agent(
        client,
        name="deployment-assistant",
        agent_instructions="Use the deployment log to answer. Quote build IDs exactly.",
        tools=[lookup_deployment, *extra_tools],
        context_providers=[CompactionMiddlewareProvider(list(request_middleware))],
        default_options={"store": False},
        max_context_window_tokens=window,
        max_output_tokens=output_tokens,
        before_compaction_strategy=strategy,
        after_compaction_strategy=strategy,
        tokenizer=tokenizer,
    )


anchored = AnchoredCompactionStrategy(max_input_tokens=budget, tokenizer=tokenizer)
agent = deployment_agent(anchored)
```

Pass the same session on both turns so the follow-up can use the first lookup. Run the following in an async Python console, or inside your application's async entry point. The remaining examples use the same convention for `await`.

```python
session = agent.create_session()
await agent.run("Look up the billing deployment.", session=session)
reply = await agent.run("Which build is the rollback target?", session=session)
print(reply.text)
```

This short exchange fits the example budget. As more lookups arrive, an old result eventually leaves the protected tail. If the agent will need exact values from its middle, give it a chance to record them first.

## Keep facts from tool results

A **record** is the agent's own account of what its tools returned. For the deployment example, a useful record includes “Rollback target: build-1846”. An entry that says only “checked the deployment” cannot answer the follow-up.

Three pieces work together. The middleware asks the model to call the recall tool, the gate permits that tool to write one record, and the strategy checks which source results the record covers. Build fresh pieces for each conversation. The helper is reused in the shared-agent example below.

```python
from maf_compaction import (
    RecallGate,
    ToolResultAnchoredSummarizationCompactionStrategy,
    ToolResultRecallMiddleware,
    make_recall_tool,
)

record_target = 2_000


def record_components(*, max_groups_before_record=None):
    records = ToolResultAnchoredSummarizationCompactionStrategy(
        max_input_tokens=budget,
        tokenizer=tokenizer,
        trigger_fraction=0.6,
        fallback_fraction=0.9,
        record_target_tokens=record_target,
    )
    gate = RecallGate()
    recall = ToolResultRecallMiddleware(
        max_input_tokens=budget,
        tokenizer=tokenizer,
        trigger_fraction=records.trigger_fraction,
        arm=gate.arm,
        disarm=gate.disarm,
        reforce=records.take_reforce,
        max_groups_before_record=max_groups_before_record,
        record_max_tokens=4_000,
    )
    return records, gate, recall


records, gate, recall = record_components(max_groups_before_record=1)
agent = deployment_agent(
    records,
    extra_tools=[make_recall_tool(gate, target_tokens=record_target)],
    request_middleware=[recall],
)
```

The one-group setting lets you see a recall request after a single lookup. Use a fresh session on this agent and check both the answer and how often the middleware asked for a record.

```python
session = agent.create_session()
await agent.run("Look up the billing deployment.", session=session)
reply = await agent.run("Which build is the rollback target?", session=session)
print(reply.text)
print("Recall requests:", recall.forced_calls)
```

Omit the one-group setting for the size-based behavior. The middleware then starts asking for a record at 60% of the budget, and the standalone strategy can use its anchored fallback at 90%. Keep the strategy and tool targets equal, and leave room above the target in `record_max_tokens` for the tool arguments.

A group can leave once its record covers the configured share of distinctive values. A large Markdown table can also lose individual rows quoted verbatim with their headings while uncovered rows stay. This check can recognize a build ID even if the model assigns it to the wrong service. Evaluate recall with questions that ask what each value means. [Record evaluation examples](https://github.com/sokolaidev/maf-extensions/blob/main/docs/compaction/research/record-role-qualification.md)

### Optional instruction on pinned record requests

If the model records titles but omits values, pass `record_instruction=DEFAULT_RECORD_INSTRUCTION` (from `maf_compaction`) to `ToolResultRecallMiddleware`. It asks for exact values, units, identifiers and their headings. The middleware appends this temporary user message only on pinned requests. Hosts that copy in-flight messages for display or storage should filter those marked `additional_properties["_maf_recall_prompt"]`.

### Keep the ask on a provider that caches only at request ends

A record request ends with that temporary message whenever it carries an instruction or retry feedback, and by default the next call drops it. A provider whose prompt cache can be read only up to where an earlier request ended then finds no reusable end past the tools, so the call after a record misses the cache. This was measured on Azure AI Foundry's Responses API with GPT 6 Luna. Pass `keep_record_ask=True` to send an ask that a record answered again on every later call, right before the record's call, so the next request extends the record request. The ask is never stored with the history: the middleware keeps it in its session state, and drops it once the record's call is no longer sent.

### When the next record is due

By default, repeat requests above the size trigger wait for four new tool groups. Set `max_groups_before_record` to request a record after a fixed number of groups even below the trigger. An already oversized prompt can still request a record if the releasable groups occupy at least `pending_record_share` of the budget (10% by default) and removing them leaves room for the record cap. Set that option to `None` to disable this exception.

## Summarize user turns as well

A tool record can retain a build ID. A later *user* message such as “Use that build for staging only” belongs to a different part of the history. For a long conversation that contains both, combine the record strategy with a user-turn summarizer. The composition handles records first, then judges how much user history still needs shortening.

```python
from maf_compaction import (
    CompactionStack,
    ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
    UserTurnAnchoredSummarizationCompactionStrategy,
)


def build_compaction():
    records, gate, recall = record_components()
    users = UserTurnAnchoredSummarizationCompactionStrategy(
        max_input_tokens=budget,
        tokenizer=tokenizer,
        client=client,
        summary_mode="boundary",
        remembered_requests=2,
    )
    combined = ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy(
        tokenizer=tokenizer,
        tool_results=records,
        user_turns=users,
    )
    return CompactionStack(combined, gate, recall)


stack = build_compaction()
agent = deployment_agent(
    stack.strategy,
    extra_tools=[make_recall_tool(stack.gate, target_tokens=record_target)],
    request_middleware=[stack.middleware],
)
```

The user strategy keeps the first and most recent user turns by default. Choose what happens to earlier summaries as the conversation grows.

| `summary_mode` | What happens on a later pass |
| --- | --- |
| `"recompact"` (default) | The previous summary can be rewritten together with newly eligible turns. |
| `"boundary"` | The previous summary stays in place. The next pass summarizes only turns after it. |
| `"fold"` | New turns are summarized past the boundary, and standing summaries can be folded together. |

Use `remembered_requests=2` for a composition in boundary or fold mode so it can remember work across the outgoing and stored versions of history. User-only agents can attach the user strategy directly. For mixed histories, the two strategies share the input budget and tokenizer, and the user strategy's client also handles record merges.

### Decide what can leave under pressure

When the composed prompt still exceeds its sending budget, the strategy first removes eligible duplicate copies of a recall payload. If recall has stopped for the session, it asks the summarizer to write the record the model never will (see below). It then tries to merge records, fold user summaries, and rewrite records more compactly. Completed edits can be replayed against matching history. `record_budget_share` defaults to half of the sending budget. `chain_seconds` defaults to 30 seconds for starting new requests in this last-resort chain. A request already in flight can finish later. `reachable_savings` gives the most the record merges and rewrites of a next chain could save, as the last chain left it. A foreground merge counts every record the chain could hand over, shrunk by the best share an accepted answer has saved this session. Harder rewrites count only the requests there is time to start within `chain_seconds`, going by the fastest rewrite so far (one rewrite before any was timed; one sent in parts needs time for each wave of them), at the best share an accepted rewrite has saved. A host still over by more can go to its last resort without another round. With `skip_record_work_that_cannot_fit=True` the chain itself skips that work in that case, reading again before its rewrites on the prompt a fold left. A prompt further over than that loses its oldest unrecorded groups or records without waiting for rewrites first; the pass line then shows `chain_stopped[cannot_fit]=1`, and `chain_stops_cannot_fit` counts such chains. An INFO line gives the tokens over the budget as each chain starts, and another what each accepted rewrite saved.

| `overflow_policy` | If eligible unrecorded tool results still occupy too much space |
| --- | --- |
| `"shed"` (default) | Remove whole eligible groups, warn with the lost message IDs, and leave a note in the prompt. |
| `"raise"` | Keep the uncovered results and raise `CompactionBudgetExceeded` before sending. |

Pass `refetchable_tools=("microsoft_docs_search", "microsoft_docs_fetch")` to the composed strategy when another call is cheaper than recording a result. Above the record size trigger, older complete groups containing only these tools keep their calls and arguments and receive a fixed call-again notice in each replaceable result. A new notice must reduce the token count of the whole group. At least one message in the group needs a stable ID so a later identical call can keep its own result. Groups already shortened by a resource rule keep that edit. If notices still leave the prompt over budget, the final pass can shed whole groups while respecting host preservation. The protected head and recent tail keep their content. For per-tool wording, pass a mapping such as `{"microsoft_docs_search": "Search output removed to save context. Repeat this search if needed."}`. To point the model to a copy the host saved, pass `refetchable_notice`, a callable that takes the tool name and the result and returns the notice for that one result, or `None` for the tool's fixed notice. The package saves nothing itself. The callable runs on every pass, also on results that already hold its notice, and must return the same text for those, or the pass raises `ValueError`: read the reference from the result's `additional_properties`, which a notice keeps, or from text the notice repeats. Notices accepted before the callable was added stay as they were, except that the changed configuration declines each stored view once. Settings the callable carries (captured values, defaults, bound arguments, instance attributes) are part of the configuration fingerprint, and one that cannot be read by value, a class included, declines stored views. A module global it reads is not seen, so pass a location that can change as one of those. As with a changed fixed notice, a session restored where the callable is missing or says something else does not replay its notices: those results are whole again until a pass writes new notices. A fresh lookup can return updated content. Refetchable groups contribute no work to forced recall or summarizer writes. Mixed batches follow ordinary record handling. A carried pass that writes no new notice still reuses the settled rounds of the pass before. When a carried pass crosses the budget and new record-band notices alone bring it back within budget, the next ordinary tool round can reuse the shortened history. The crossing still runs in full. A replay, another edit or a change across the record trigger still requires a full pass. The per-call log reports `refetchable=N`, and `refetchable_results_shortened` counts notices applied across passes, including replays.

When a record replaces earlier tool calls and results, the composed strategy remembers which groups it excluded and which tables it shortened. On a rebuild it restores accepted result edits, checks the ordered tool groups and records through the covering record, and reapplies matching exclusions before deciding whether another result needs a notice. For a partially covered table it remembers the lines removed from that result. Each row must be unique when the decision is made and quoted verbatim under the same headings. A later result that repeats a row keeps its own copy. A wider budget alone therefore leaves the prompt unchanged. A changed or missing source invalidates the batch, and a group the host now protects stays visible. To recognize a shortened result after a restart, the snapshot also keeps its message ID and the digests of the original and edited contents. These digests require version 20 even when a notice or resource edit precedes the first coverage decision. Upgrade every reader of a shared session before saving one. Older snapshots remain readable but cannot recover exclusions they never stored.

A prompt still over its budget at the end of a pass gets two more steps before `CompactionBudgetExceeded` is raised, each taken only while the prompt is still over. First, before any shedding, under `refetchable_tools`, every qualifying group receives its notice wherever it sits, oldest first, until the prompt fits, since a notice keeps the call to repeat where the shed would lose the whole group: the protected head and recent tail included, and groups after the newest record that the record phase holds whole. The rounds the model has not answered yet are never rewritten, here or by the ordinary record-band notices, so it always reads a result before being told to fetch it again. This runs under either overflow policy because a refetchable result loses nothing that cannot be had again; under `"raise"` it stays behind the last retained reasoning block, and under `"shed"` it does not. The notices are counted, logged and replayed like any other. Second, after the shed, only with `drop_records_over_budget=True` on the composed strategy, whole records are excluded, and only until the prompt is within its budget: no record is dropped for headroom, and none once the prompt fits. The older half of the droppable records, by tokens, goes before the newer half. Within a half the first to go is the record whose distinctive values the messages after it quote least, and records with equal counts go oldest first, so records nothing quotes are dropped in the order they were written. The pass line counts each record taken while an older one was kept as `records_dropped_ahead`, and the WARNING line gives the same count. A prompt left just under its budget is over it again a few tool rounds later, and each crossing edits the prompt and so costs the provider's cached prefix. Pass `over_budget_target_fraction=0.9` to the composed strategy to make both steps go on, once the prompt is over its budget, until it is at or under that share of the budget: more notices or more dropped records in one pass, and no further edit until the prompt has grown by the difference. The drop goes on to the mark even when notices or the shed have already brought the prompt under the budget itself: the over-budget notices, the shed, and the record band's notices of the same pass when the prompt would be over the budget without them. Neither step starts for room alone, the shed keeps its own reserve, and dropped records come back only while the prompt stays within the lower of that mark and the record trigger. The default, 1.0, stops at the budget. What a dropped record said is missing from the prompt until there is room for it again. Expect a drop to be permanent in a long conversation: a record returns only once the prompt is below the record trigger, and a conversation that lives near its budget does not get back under it. That is why this is off by default. The dropped messages stay in the list the strategy was called with, excluded and with their text unchanged, so a host that needs what they said can save it itself, for example to a file the model can search, right after a pass in which `records_dropped` grew. A host that runs its own rounds over budget can keep the drop for the pass it chooses, such as its last round, by overriding `records_drop_allowed()` on the composed strategy: a pass it declines sheds and raises as without the setting, drops already decided are still replayed, and the override neither replaces a phase nor changes the configuration fingerprint, as long as the state it reads is held in private attributes, since every public attribute is a setting the fingerprint reads. Only a record a merge could replace is taken: never one the host or another strategy holds, never the newest record, never a record in the fallback's head or tail, and under `"raise"` never one at or before the last retained reasoning block. The opening request is not a record and is never touched. `records_dropped` on the strategy counts each record on the pass that decided it, the pass line names `records_dropped=N`, and the dropped message IDs are logged at WARNING, so a host can tell the user that earlier context is no longer available when the count grows. A dropped record comes back on a later pass that decides a new edit to the prompt and leaves it below the record trigger, for example when the unread batch it made room for has become notices, or when a merge has landed: dropped records are sent again as they were, newest first, each only if the prompt stays within the trigger, so a return costs the provider's prompt cache no miss of its own and is not what makes the next pass drop. A later chain merges them like any other record, and that makes room for older ones. A new record from the model counts as a new edit, since the pass it arrives on drops the groups it covers; a merged or rewritten record the next pass first sees does not, nor does a summary attempt that fails. A pass that only puts back edits already decided brings nothing back, so a session rebuilt over stored originals sends what the live one does. Nothing returns on a pass that dropped records, on a pass over stored history, for a record the host has excluded or preserved since, at or before retained reasoning unless the pass began over budget under `"shed"`, or when the list no longer holds the record. `records_restored` counts each record on the pass that brought it back, and the pass line names `records_restored=N`. Until then the decision is kept in the strategy's decision state with the count of record edits accepted before it: every later pass, a pass over stored originals and a restored session included, drops the same records at the same point, found by the identity of every record its round holds, so a round that has gained or lost a record since is not taken, with a written record's lineage, or, for one with neither lineage nor a stand-in link, its durable message id (without one it is not dropped), and what a record known only by its call id, or written to stand in for one, says, since a provider can reuse a call id; and only where the record could still be dropped: one that has since come to be held, to share its span with other content, to be the newest, to share that name with another record, or, on a list pruned since, to sit in the fallback's head or tail is left, so a call is never left without its result; later merges are made and replayed without them, an earlier edit whose output was dropped is still replayed so the sources it replaced stay out, and the tool groups a dropped record covered stay out with it. Record edits made while a record was out are replayed without it and later ones with it. Every return is kept, one with no edit between too, so a stored history that already carries the drop is put back on its next pass; a snapshot that holds a return requires at least version 19, which earlier releases refuse. A dropped record answers only for the groups in front of it: a later group whose values only it quotes is judged uncovered, as is the table-row trim of an oversized group, since nothing the model reads quotes them.

Once recall has stopped under `"shed"`, the composed strategy can ask its summarizer to write records for unrecorded tool groups between the fallback's head and tail. With `make_session_record_merge_middleware`, the worker starts during tools once the prompt exceeds the record trigger. Where the provider cannot pin the recall call and the model has written no record yet, the worker writes ahead of recall stopping: a pass takes such an answer in once recall has stopped or the prompt is over the budget, counts it `write_deferred[recall_unanswered]` on each pass until then, and drops it as `write_discarded[writes_stopped]` if the model writes a record first. Each write gets `worker_record_write_seconds` (default 120 seconds), independently of `chain_seconds`. The foreground checks ready answers against the current calls and results and proceeds immediately. A pending write can finish for a later pass. A pass over the budget meanwhile sheds other unrecorded groups before the ones a write is out for, and takes those only when nothing else meets the budget; the pass line counts each such group as `write_spared` or `write_shed`. The worker leaves out of its next request any group shed since it took its list. If a batch of several groups times out, the worker tries at most half as many groups, rounded up, on subsequent requests. An answer cut off at the output limit halves the next request the same way, in the worker and in the foreground, and its uncovered groups are asked for again. Two deadline stops without progress produce one warning per session.

Without that middleware, an over-budget pass writes inline. Its writes share `record_write_seconds` (default five seconds), capped by the remaining `chain_seconds`. A deadline cancels the outstanding inline write and keeps completed records. In either mode, requests take whole tool groups oldest first up to `max_summary_input_tokens`, including the prompt. When space permits, each parallel result lists its distinctive values to help the summarizer quote them accurately. A group too large on its own is skipped with its request size and limit logged. The first refusal ends writing for that pass. An accepted record covers eligible groups in fewer tokens, carries `additional_properties["maf_compaction_record_writer"] == "summarizer"`, persists with session state, and can be merged and rewritten like a model-written record. Pass `summarizer_records=False` to turn this off.

When a host stores whole messages, an upgrade can reuse summarizer records saved under the framework's occurrence IDs. On replay, the strategy translates a missing anchor to the current call IDs only if every original input group is unique under both sets of IDs and the complete batch still matches the saved fingerprint in order. The next snapshot keeps the new keys. This migration requires no new snapshot version. An older reader may need to write those records again after a rollback.

An accepted record merge or rewrite is put back on a later list only where its window is found again: its records, read whole, and the messages between them. A tool call or tool result between the records is read by its call and not by its contents, so a result shortened after the edit was accepted, by this package's own result edits or by a host, does not lose the edit; text or reasoning carried in the same message as a call, and every other message between the records, is still read whole. An edit saved before this is found by its earlier key while that still matches and is then given the new one, which the next snapshot keeps beside the edits. Where its earlier key no longer matches, because a message between its records was rewritten before it could be given the new one, it is found by its records alone: the one run of as many record groups as it replaced whose included messages are, in order, the records it kept. It is put back only when exactly one run is, every group in the run still holds a record, its earlier key is of the current version, and none of the reasoning it was accepted after excluding is included behind the run. What lies between the records is not read for that one match, and the edit is given its new key there once the replay that found it stands, so it is read from then on. A replay that is refused or taken back leaves the edit without a key, to be found by its records again. This holds only on the list as it stands. Where the comparison is made again with excluded records put back, another edit may have excluded them, the records alone do not say whose they are, and the edit is not found by them. An edit that already holds a new key is never found this way. This requires no new snapshot version, and an older reader ignores the new keys.

With an active `summary_options["max_tokens"]`, record writes aim to keep the answer within 80% of that cap. The first batch allows six transcript tokens per target answer token. Complete, accepted writes with reported output usage refine this estimate for the session. A whole group that fits the input limit is always eligible on its own, even if its predicted answer exceeds the target.

Merge coverage applies to each merge's immediate sources. It counts distinctive values, so successive merges can compound losses. The default `merge_coverage_floor` holds the acceptance threshold fixed. Opting into a lower floor allows the composition to reconsider refused answers when records still exceed their share. `current_merge_coverage_share` and `record_values_omitted` show the trade-off on this strategy instance. Retained answers can contain source text and need the same storage controls as session history.

Both policies can raise when protected content alone exceeds the budget. If the exception is `CompactionPendingResultBudgetExceeded`, its `pending_results` are fresh results for calls already in stored history. Persist those results or roll back their stored calls before retrying so a call stays paired with its result.

### Keep a host requirement verbatim

Use `set_preserved` when a particular message must survive compaction. Mark the message before handing it to the agent and retain its metadata when storing history.

```python
from maf_compaction import set_preserved

requirement = Message(role="user", contents=["Staging only. Never deploy this build to production."])
set_preserved(requirement, preserved=True, reason="deployment scope")
```

For host state that gets a new message on every update, give the composition a deterministic `supersede_key(message)`. Return the same key for successive preserved copies of that state and `None` for unrelated messages, including package records. Only the newest included copy with that key needs to stay protected. Use `is_compaction_echo(message)` to identify a model reply that repeats a removal note or starts with the record marker before displaying it. For streaming, check the complete assistant message.

## Serving many sessions

The direct wiring above gives one agent one conversation's decisions. To share the agent, give `SessionCompactionRegistry` the `build_compaction` **factory**. The registry calls it for each new session. The session-aware tool and middleware route each request to the right stack.

```python
from maf_compaction import (
    CompactionMiddlewareProvider,
    SessionCompactionProvider,
    SessionCompactionRegistry,
    SessionToolResultRecallMiddleware,
    make_session_recall_tool,
)


def shared_deployment_agent(registry):
    provider = SessionCompactionProvider(registry, tokenizer=tokenizer, before=False)
    agent = create_harness_agent(
        client,
        name="shared-deployment-assistant",
        agent_instructions="Use the deployment log to answer. Quote build IDs exactly.",
        tools=[lookup_deployment, make_session_recall_tool(registry, target_tokens=record_target)],
        default_options={"store": False},
        disable_compaction=True,
        context_providers=[
            provider,
            CompactionMiddlewareProvider(
                [SessionToolResultRecallMiddleware(registry, compact_before=True)]
            ),
        ],
        max_output_tokens=output_tokens,
        tokenizer=tokenizer,
    )
    # After-run hooks run in reverse, so put compaction immediately after history.
    agent.context_providers.remove(provider)
    agent.context_providers.insert(1, provider)
    return agent


registry = SessionCompactionRegistry(build_compaction, max_cached_sessions=128)
shared_agent = shared_deployment_agent(registry)
```

In MAF 1.29, the framework prepares history before the first model call and reloads it on later calls. Register recall through `CompactionMiddlewareProvider` so a rejected attempt reuses the loaded history and only the accepted response is persisted. Put per-attempt request observers after recall in that provider’s list. It marks generated summaries and removal notes as context without changing their security labels. Hosts that enable `store_context_messages` must filter transient recall prompts themselves.

When a host defers local history writes until the end of a run, register `CompactionMiddlewareProvider([])` even if you have no recall middleware. With `require_per_service_call_history_persistence=True`, it keeps each accepted exchange visible on later model requests, including when a queued message follows a text-only response. The enclosing gate still decides whether to save the exchange. A gate that releases writes after each model call needs no extra replay.

With per-service-call history, install `CompactionMiddlewareProvider` even for a client-level strategy without recall. Pass an empty middleware list in that case. The provider assigns missing input IDs before MAF snapshots history, so a failed model request following a completed tool call can resume on the same session without duplicating the question and call. Supply stable IDs yourself when replaying a transcript. Reusing the failed session differs from restoring the last successful `SessionPersistence` snapshot, which lacks the failed attempt. Use idempotency keys for external writes.

If a provider compacts messages before `SecureAgentConfig(message_labeler=...)`, register security last. The labeler needs the original messages behind each generated summary. The strategies bind live inputs through MAF’s private summary hook in `_summary_links.py`. Replaying a summarizer-written tool record requires the complete batch in its original order, including calls the answer left uncovered. The strategy checks the current messages against the saved batch fingerprint. Older snapshots without this evidence remain readable, but the labeler refuses a regenerated record it cannot verify. Serialized links alone cannot authorize an inserted summary. MAF rejects a provider replacement without verifiable inputs. The labeler does not govern the summarizer’s own request.

**MAF 1.29 compatibility.** The adapter in `_maf_persistence.py` uses `ResponseStream.with_result_transform` to observe finalized streams and `SessionContext.extend_messages` to create replay copies. MAF has no public API for joining the owning run’s persistence gate, checking whether local history was prepared, or separating new inputs from attributed context on a later model request. The adapter uses MAF internals for those decisions. It also updates attribution in place for derived summaries because `extend_messages` preserves an existing source ID. Run `tests/test_maf_persistence_contract.py` and `tests/test_middleware_provider.py` in this package when upgrading MAF.

`compact_before=True` applies the session’s strategy after history loads, including on deferred streams. `before=False` leaves stored-history compaction to the provider’s after-run hook. A plain `Agent` using per-service-call history can use the same arrangement. Hosts that load history in their own provider hooks can enable the before phase and leave `compact_before=False`.

Create a session for each conversation and pass it explicitly on every run. The registry stores decisions in `session.state["maf_compaction"]`. Evicting a stack frees memory. Restoring the whole `AgentSession` restores its decisions. Use identical factory settings on every replica and serialize requests to the same session across all writers.

## Loading and saving a session

`SessionPersistence` holds a host-provided lease from load through execution and save. This single-process example makes two requests and restores the session for the second one. The dictionaries last for the lifetime of the process.

```python
from collections import defaultdict

from maf_compaction import SessionPersistence

snapshots = {}
locks = defaultdict(asyncio.Lock)


async def load_session(session_id):
    return snapshots.get(session_id)


async def save_session(session_id, snapshot):
    snapshots[session_id] = snapshot


persistence = SessionPersistence(
    registry,
    load=load_session,
    save=save_session,
    lease=lambda session_id: locks[session_id],
)
await persistence.run(
    "billing-review",
    lambda session: shared_agent.run("Check the billing deployment.", session=session),
    create=True,
)
reply = await persistence.run(
    "billing-review",
    lambda session: shared_agent.run("Which build was the rollback target?", session=session),
)
print(reply.text)
```

The host authorizes the session ID. `create=True` allows a missing session to be created. With durable storage, atomically replace the full serialized session and retain message IDs, contents, and `additional_properties`. For multiple processes, use a shared lease. If the lease expires, have it yield a fencing token that `save(session_id, snapshot, lease=token)` validates as part of the write.

### Stream a reply

```python
async with persistence.stream(
    "billing-review",
    lambda session: shared_agent.run("Recap the deployment.", session=session, stream=True),
) as stream:
    async for update in stream:
        print(update.text, end="")
```

A successful context exit confirms the save completed. A request that fails or a stream abandoned before saving leaves the previous snapshot in place. If an acknowledgement is lost after saving starts, the snapshot may already have committed. For hosts that branch or migrate sessions, `save_as` selects a destination, `migrate` transforms a loaded snapshot before validation, and `after_save` runs under the lease after a successful write. A branch lease must cover both IDs.

### Persisted compacted view

The session snapshot remembers *decisions*. A view store also remembers the *layout of the compacted prompt*, so a later pass can reuse it without reconstructing the layout from those decisions. To try it locally, replace the registry in the shared-agent example before constructing the agent and persistence adapter.

```python
from maf_compaction import FileViewStore

views = FileViewStore("compaction-views")
registry = SessionCompactionRegistry(build_compaction, view_store=views, view_agent="deployment")
shared_agent = shared_deployment_agent(registry)
```

`FileViewStore` coordinates writers in one process. `BlobViewStore` takes an async Azure Blob `ContainerClient` and uses ETags across processes. Install `maf-compaction[azure-blob]` for the blob client. Both stores hold conversation text. Use host-controlled storage and call `await views.purge_conversation(session_id)` when deleting the conversation.

The view is reused when the messages, settings, and decisions match. During a turn, the registry checks the earlier messages for changes before reusing their layout digest. When the current messages still follow that layout in source order, only the current part needs to be built. If a host rebuilds history with different IDs for messages generated during the run, set `stored_view_covers_run=False`. Such a host never reads the list the pass over the stored history leaves, so that pass is skipped when the run's last model call already left it nothing to do: the stored view is current, only the model's answer is new, and the prompt with that answer fits the budget. The stored list is then left as the run left it. During a turn, user summaries are chosen as if the run had added no user message: the newest user message the host handed stays as it is, and so do user messages a host adds later in the same turn, such as a loop's next request. The next turn can summarize them. A stored view is cut at what the host handed, so it cannot hold a summary of messages on both sides of that cut. This applies when `SessionCompactionProvider` or the record-merge middleware ends the session's turn. Otherwise it applies only within the framework run that started the turn. If a host rewrites messages in place before compaction, wrap the rewrite and strategy call in `async with handed_form(messages)`. After branching, rolling back, or relabelling a conversation, call `await registry.invalidate_view(session, reason=...)` with `"branch"`, `"rollback"`, or `"relabel"` before the next pass.

If a host adds a content item to a message for one call or run only and does not store it, such as reasoning it re-attaches on the run that resumes a tool approval, mark the item with `mark_per_call(content)`, which sets `PER_CALL_CONTENT_KEY` to `True` in the item's `additional_properties`. A marked item is still sent to the model, but no digest of the message's contents reads it, so the stored view, the decisions bound to that message, and a `handed_form` block all read the message the same with the item and without it. A change to any unmarked item still declines the view. Mark only items the store never returns: a marked item that later comes back unmarked reads as an edit to its message.

The provider ends the turn in `after_run`. If you stop early, for example at an approval request, call `registry.release_carried_view(session_id)` to end the turn and log its outcomes immediately. `strategy.forget_carried_view()` alone frees the list. If the last pass carried a view and the strategy now holds neither a carried nor a saved view, the registry closes the interrupted turn when it sees a different framework run. When the view was lost because the session state restored at the start of that run differed from the strategy's own, and not because the host let go of it, the run may be resuming the same turn, so the view it writes stops at the sources the interrupted turn was handed. The DEBUG line `Compaction released the carried view: a session snapshot other than the one in force was restored` names the state entries that differed. Custom loops without a framework run identity must end the turn explicitly.

The INFO log line `Compaction persisted view turn:` distinguishes a restore, a rebuild, and a write conflict. It counts the passes that left the stored view unwritten by why. When the reason is `its layout cannot be represented`, it adds `because` and what made it so: for example, a source in the kept list was edited between calls, or a source or its stand-in changed during the pass. A view continued from one that cannot be represented keeps that first reason for the rest of the turn. When a pass declined the turn's carried view, every later pass of the turn skips the write as `the turn's carried view was lost or declined after a pass carried one`, followed by `because` and why the first such pass declined it. A view that was lost rather than declined has no reason to add. If a mid-turn rebuild loses the original message mapping and subsequent decisions change, the registry discards the stale view using the version it observed. A newer writer's view survives. Hosts upgrading from `saved_view_key` should configure `view_store` and can discard the unused layout under the previous key.

To see where a slow pass spent its time, read the end of the INFO line `Compaction pass:`. After `seconds:` it gives the pass's total and each stage that took measurable time, in the order a pass reaches them: `handed` (reading the handed list), `resume` (fitting a carried or stored view to it), `prepare` (normalizing, grouping and counting tokens), `replay` (putting earlier passes' decisions back), `superseded`, `host` (host exclusion strategies), `records`, `user_turns`, `chain` (the last-resort chain and the requests it waits for), `budget` (the closing check and what it sheds) and `carry` (capturing the list for the next pass). A carried pass can reuse settled rounds when the list grows by whole tool rounds, plain exchanges, or a mix of both. A plain exchange is an assistant text reply, optionally with reasoning, followed by user text. The user message can carry host properties such as a loop reminder flag. A later change to those properties invalidates reuse. Each exchange advances the record wait by one response without adding a tool group to record. User summary replay and the user trigger still run. A pass the closing budget check refused leaves them too when no part of it edited the list: the next pass says `settled rounds reused, over the budget`, skips `replay`, and still runs the chain and the closing check in full. Before `seconds:`, a carried pass says `settled rounds reused`, or `settled rounds not reused:` and why: for example, the pass before changed the list, a round's results do not answer its calls one for one, or the decisions or settings moved, followed by which of them moved. A round is one call message and the one tool message that answers each of its calls once, so a round of parallel calls is reused like a round of one. An exchange falls back to a full pass for other content, restricted properties, exclusions, summary links, compaction echoes, pending host exclusion replay, or a turn ending with reasoning attached to a record. When a round is not plain tool calls and their results, the reason names what about it is not (its message pair, its properties, an exclusion or summary, its call message's content, a recall that wrote a record, a recall that wrote none, a hosted call, an informational-only call, a result that is not plain text, or results that do not answer its calls one for one), and the brackets say whether it was the `last round of the pass before` or an `added round`, followed by each extra message property, such as `property host_label`. When the pass before changed the list, the parts of it that did are named in brackets, in pass order: `prepare`, `replay`, `refetchable` (a new call-again notice), `superseded`, `host`, `records`, `user_summaries` (an earlier user-turn summary put back), `user_turns`, `background` (the background worker's ready answers applied), `chain` and `budget`. A pass that could not continue the carried view adds `carried view declined:` after its rebuild reason, with why and where by position: for example, `a source in the kept list was edited between calls (kept source 41)` or `the list departs from the stored messages (stored message 24 of 63)`, or `the kept view changed after compaction (kept message 12 of 80: property _excluded)`. That last one names the first kept message that changed since the pass that kept it and which of its `id`, `role`, `author`, properties (by key), `links` or `contents` changed, never a value. A kept message whose only change is its summarized-by link is not declined: the framework's summary reconciliation, run on a loaded copy, changes that link through the annotation the copy shares with the kept message, so the pass's own link is put back on an annotation the kept message then owns, and the INFO line `Compaction put back the summarized-by link of N kept message(s)` says so. The reconciliation runs ahead of the pass and also takes the exclusion flag and its reason off the copy it was handed, whenever the list holds no summary the link names, as when a run restarted after a tool approval is handed the stored list. A handed copy that differs from the kept message only by that flag and reason, where the kept message is excluded under a summary link, is read as unchanged, so the view continues and stands in for it. A stored-history pass logs `Compaction stored pass:` with the same stages and `decisions` (digesting the decisions a view is bound to). When the conversation has accepted record edits and the pass walked them, both lines also carry `record edits:` before the seconds, which says where `replay` went: `walks` (walks of the journal in the pass; a replay made on copies first and then on the list is two), `edits` (the accepted edits the journal held as each walk began, summed over the walks), then each count above zero, also summed over the walks. `held`, `unavailable` and `gone` are edits skipped before any work (a record the edit needs is held by another edit's output, none of its member records is on the list, one of them is gone). `repeated` is edits past those three skips that were not compared, because a later merge on the same lineage replaces the same records with the same text. A decision made again on the same records is kept as a second edit, and a walk compares the later one only, so the merge is put back only if that one is found. The earlier one's user summaries are still restored, and what it sheds on the list itself is still shed; no copy of the list is made for it. The earlier one is compared as before where an edit between the two, itself compared, keeps one of its records or keeps no record fingerprints, where a record an over-budget pass dropped is put back between the two, and where the list already holds a written record the comparison would set aside and an edit built on the earlier one's record is not itself repeated after the later one. An edit between the two that was accepted on the layout the earlier one left, and keeps none of its records, is not found when the earlier one is not compared. A reshape is always compared. `separated` is edits past those skips that were not compared, because a record that is not one of the merge's own stands between two that are. A merge is put back only on records that stand together, so it cannot be found while that record is on the list. What it sheds on the list itself is still shed; no copy of the list is made for it. A merge is compared as before when one of its records stands in two places, or when the record between them is excluded, even in part, or would be set aside for the comparison. `staged` is edits for which a copy of the list was made to rebuild the window they were accepted on, `shed` is edits whose captured shedding changed the list or that copy, `tried` is edits compared against the list, one at a time or as one of a batch of merges, `rekeyed` is edits with no window key whose window was found by their records alone and that were given one there, `matched` is edits whose window was found, and `unanchored` is records and notes set aside for an edit and put back before the newest request, because neither the message that followed them nor one of their sources was on the list any more. On a list that already holds every edit, each walk skips each edit; `recovered` is edits not found as the list stood, for which another copy was made to look again with the records an earlier edit had excluded put back. `indexed` is not a count of edits: it is the copies of the list a walk made to index what each reshape writes, with excluded records put back. `indexed`, `staged`, `recovered` and `tried` are the costly ones: each of the first three is a copy of the whole list. When a walk compared an edit on its own and did not find its window, the pass line, and the stored pass line, is followed by the INFO line `Compaction record edits tried and not found:`. It gives how many of the journal's edits that was, then each one: its position in the journal, `merge` or `reshape` with the number of records it replaced, how many of the distinct record fingerprints it keeps were on the list out of how many it keeps, its flags (`k` it holds a window key, `s` it was compared on a staged copy, `r` it was compared again with those of its own records an earlier merge had excluded put back, `-` none), `xN` when N walks of the pass tried it, and why the comparison did not find it. `ambiguous=N` means its key is the key of N windows that stand, and an edit is put back only on a window that is the only one. `reasoning` means every window with its key was refused, because reasoning the edit was accepted after excluding is included again behind the window. With INFO disabled for the package's logger nothing is collected for the line. Otherwise no window has its key, and the entry says where the comparison's own cached fingerprints put its records, which is what that comparison saw and not proof of the layout the edit was accepted on: `groups=G/C` is the record groups they were found in against the groups the edit replaced, `span=S` the groups from the first of those to the last when others lie among them, `outside=M` its fingerprints found in no group the comparison read (a record in a group it never fingerprinted counts here too), `copies=N` the places beyond one where a fingerprint was found, `between=B` the messages among its records that are not its own, `hidden=H` how many of those are excluded and `calls=N` how many hold a tool call or a tool result. `groups=C/C` with nothing after it is an edit whose records were all found in as many groups as it replaced and whose window still reads differently: the groups may have changed places, or a record or a message among them may read differently. `no-window` is an edit that keeps no record fingerprints, as one restored from before they were kept, so there is nothing to place. An edit past the 40 the line names is counted without a reason. After 40 edits it counts the rest. The same positions on pass after pass are edits the list no longer matches and each walk pays for again. The line holds positions and counts only. With a view store, the INFO line `Compaction view save:` reports the seconds spent preparing and writing the view after each pass that attempts a save, including skipped and failed writes. This time falls outside the pass total. `Compaction persisted view turn:` ends with the seconds the turn's passes spent reading the view store and writing it.

### Tool-result token cache

`SessionCompactionRegistry(build, result_token_cache_bytes=16 * 1024 * 1024)` gives all of the registry's stacks one 16 MiB LRU for the distinctive values used in record coverage. The default is 64 MiB per registry. Standalone `ToolResultAnchoredSummarizationCompactionStrategy` accepts the same keyword. A registry supplies its own cache to the stacks it builds. Set the budget to zero to disable local retention between passes.

The estimate charges 512 bytes per result plus 128 bytes and four bytes per character for each distinct token. Oversized entries are skipped. In the long tabular benchmark 3,072 entries cost 30.4 MiB by this estimate and added 14.6–17.7 MiB to resident memory on CPython 3.13 for Windows. Process memory also includes the conversation, active passes and Python allocator overhead.

To share entries across restarts or replicas, pass a trusted `ResultTokenStore` as `result_token_store` to the registry or standalone strategy. Its async `get_many(version, digests)` returns a mapping of known SHA-256 digests to immutable, case-sensitive token sets. Omit a missing key and return an empty `frozenset()` for a known result with no distinctive values. Its async `put_many(version, entries)` upserts locally computed sets. Include the supplied tokeniser version in every storage key and preserve the exact token strings when serialising them. A record scan batches its local misses in one lookup and its computed entries in one write. With a zero local budget, store results live for the scan. Configure deadlines in the adapter. A failed operation falls back to local processing and logs only counts and elapsed time.

Tokens can contain private identifiers. A writer that changes them can change which source results compaction removes. Bind each store instance and registry to the host's intended trust boundary, for example a tenant, and restrict both read and write access. The host chooses the namespace, expiry and capacity. Conversation deletion leaves shared digest entries available to other conversations. If deletion must erase derived data immediately, give the conversation its own namespace and purge it with its registry, or keep these caches disabled. [Benchmark and sizing measurements](https://github.com/sokolaidev/maf-extensions/blob/main/docs/compaction/research/result-token-store.md).

## Per-call request budgets and chunked summaries

There are two input limits to size. The **agent** needs room for the conversation, instructions, tool schemas, and reply. The **summarizer** needs room for its own instructions, source text, and output. A smaller summarizer can work in chunks even when the main agent has a large context window.

| Setting | Where to set it | What it controls |
| --- | --- | --- |
| `max_input_tokens` | Both component strategies | Message budget after reserving the agent's output allowance. Use the same budget and tokenizer for recall. |
| `estimate_margin` | Composition | Fraction held back for estimation error. At send time the message ceiling is `floor(max_input_tokens * (1 - estimate_margin)) - request_overhead`. The overhead counts the instructions and tool schemas supplied in that call's options. |
| `max_summary_input_tokens` | User strategy | Maximum estimated input per summarizer request, including its instructions. |
| `summary_options["max_tokens"]` | User strategy | Output cap passed to the summarizer, also used to size record batches unless `record_request_input_tokens` supplies a separate input limit. |
| `record_merge_max_records` | Composition | Maximum number of whole records in one merge or rewrite request. |

The quickstart's character estimator needs no vocabulary download. For tighter budgets, use the model's tokenizer by supplying `count_tokens(text) -> int` and share it across the harness, strategies and recall middleware.

For a custom before-send integration, use `await combined.compact_before(messages, options=options)`, passing the actual chat options. Calling `await combined(messages)` directly uses its history budget. The session middleware in the shared example already supplies the live options.

For a smaller summarizer, replace the `users` construction in `build_compaction` with this one.

```python
users = UserTurnAnchoredSummarizationCompactionStrategy(
    max_input_tokens=budget,
    tokenizer=tokenizer,
    client=client,
    summary_mode="boundary",
    remembered_requests=2,
    max_summary_input_tokens=6_000,
    summary_input_policy="chunk",
    summary_options={"max_tokens": 1_000},
    summary_timeout_seconds=45,
)
```

The default `"skip"` policy can summarize a bounded prefix. `"chunk"` splits the eligible band at whole user turns and merges the partial summaries. A single oversized turn or a final answer that fails to shrink the band leaves the source in place. One timeout covers the chunked pass, including its merges. Completed chunks can be reused after session restore.

## Sharing summarizer capacity

If several sessions use the same summarizer deployment on the same event loop, create one `SummaryRequestLimiter` outside `build_compaction`. Pass it as `summary_limiter=limiter` in each user strategy. Divide the deployment allowance among replicas when configuring separate limiters.

```python
from maf_compaction import SummaryRequestLimiter

limiter = SummaryRequestLimiter(
    summary_tokens_per_minute=300_000,
    expected_request_seconds=40,
    max_parallel_summary_requests=12,
)
```

The limiter estimates concurrency from the request size and duration. Rate limits reduce admission and can delay new requests for the provider's retry interval. Inspect `limiter.stats` for current concurrency, rate limits and cooldowns. In a composed stack the limiter also paces the records a background worker has the summarizer write: the worker asks for as many at once as the limiter lets out, each for different tool groups, and for one at a time without a limiter. A merge or rewrite too large for one answer is asked in parts, and those parts go out together the same way. Custom tokenizers need to be thread-safe because local compaction work runs on worker threads.

### Merging records during tools

For a composed stack, record merges can use the time the agent spends waiting for tools. In `shared_deployment_agent`, pass the following list as the agent’s `middleware` argument. Keep recall in `CompactionMiddlewareProvider`.

```python
from maf_compaction import make_session_record_merge_middleware

middleware = [make_session_record_merge_middleware(registry)]
```

The background worker prepares merges of existing records and can write new records once recall has stopped. A foreground pass accepts an answer only while its sources still match. A lossless reshape from a model-made record to its written form preserves that match. The worker skips batches containing records the foreground is rewriting or has rewritten since the worker took its snapshot. A pass over its budget takes in the worker's ready answers before it rewrites, sheds or drops anything, and again after each step that waited on the summarizer or while a rewrite waits for a free request slot, as long as the prompt still has to shrink. It rewrites other records first, and rewrites one the worker is merging only when it is still over the budget after shedding. A successful turn can leave admitted work on a cached stack for the next turn. Each worker keeps the context variables and `observe_record_merges` observer of the run that started it, even if it finishes during a later run. When cleanup discards answers from several runs, each run receives its own `worker_closed` counts.

The worker checks each merge before handing it over. The session remembers refused batches, including which ones can split into smaller batches. If a retained merge request expires while the summarizer is answering, later passes skip the same records and prompt until the configured request timeout increases (`summary_timeout_seconds`, with a 120-second default for retained requests). Increasing `chain_seconds` alone only extends the window for starting requests.

By default the pass over the stored history at the end of a run asks its own merges and waits for them, so the run stays open until they answer. `make_session_record_merge_middleware(registry, defer_stored_chain=True)` hands that work to a worker that outlives the run instead. The stored pass then asks nothing, sheds nothing and can leave the stored list over the budget. The worker starts no request after `background_chain_seconds` (`chain_seconds` unless set), record writes included, and each request has its timeout. The next pass that sends applies its answers and enforces the budget, so use the option only where a pass runs before every model call. If the worker is still running then, that pass stops it starting requests, waits for those in flight, and runs its own chain under `chain_seconds`. `background_chain_seconds` is not part of the view fingerprint. A stack that is evicted or rebuilt before the next turn loses the worker's answers, and that turn's first pass asks again. On a registry with `stored_view_covers_run=False` and a view store, the worker is given only what the host handed the turn: that host hands the finished run back in another form, which no answer about it would match, so the next turn's passes do that run's work.

Cancellation, early stream closure, eviction, and `registry.release(session_id)` discard outstanding work. Use an explicit session and close streams when a consumer stops early.

A merge rewrites earlier records, and a record write the worker prepared replaces tool groups, so the next request shares the provider's prompt cache only up to the first message either changed. By default a ready answer is applied on the next pass, inside a run or at the start of the next one, and that call re-reads the prompt from there. Pass `merge_cache_seconds` to the composed strategy with how long your provider keeps a prompt cached. Ready merge answers and record writes then wait until that long has passed since the session's last model call, when the re-read is paid anyway, unless the prompt is over the budget. A worker started meanwhile does not write the tool groups a held write covers. The pass line counts merges as `ready_deferred[warm_cache]`, `ready_applied[cold_cache]` and `ready_applied[over_budget]`, and each write as `write_deferred[...]` or `write_applied[...]` with the same reasons. The call time is recorded by the per-call pass, `compact_before`, which `SessionToolResultRecallMiddleware(registry, compact_before=True)` runs; a wiring that compacts only at run boundaries records none, applies every answer as before, and counts it as `ready_applied[no_call]` or `write_applied[no_call]`. A write is counted `write_applied` when it is taken in; one whose tool groups the list no longer holds as the summarizer saw them is then dropped, counted `write_discarded[...]` and logged at INFO: `sources_unavailable` where a group is gone, `sources_edited` where a call or result in it differs from what the summarizer was shown (a message id or a framework call id does not count, nor a notice the superseded-resource stage has since put in place of a stale read, a repeated result or superseded write content, where the summarizer was shown that content or an earlier notice the stage put there, the stage's last notice is still all the content holds, and an own id pairing it under a shared call id is unchanged), `sources_ineligible` where a group may no longer be written, and `writes_stopped` where the strategy writes no records any more. The time of the last call is saved in the stack snapshot, outside the state a persisted view is bound to, and the setting is not part of the view fingerprint.

Records that end before the last retained reasoning block are not merged while the prompt fits: the reasoning-prefix guard keeps that prefix as sent, and lifts only on a pass over the budget under the `"shed"` policy. Once a tool loop carries reasoning, every record ends before it, so `record_budget_share` merges nothing until the prompt runs over the budget, and the worker's line counts `guard_excluded`. For a provider whose retained reasoning does not depend on the exact messages before it, pass `merges_across_reasoning=True` to the composed strategy. The background worker then merges those records while they exceed their share. Its answers wait under `merge_cache_seconds` like any other, and the setting is not part of the view fingerprint.

## Provider support for forced recall

By default, the middleware asks for a record by pinning `tool_choice` to the recall tool. If the provider rejects named tool choice with a `ChatClientException` mentioning `tool_choice` in the exception or its explicit cause, the middleware retries with automatic tool choice, only the recall tool on offer, and a temporary user instruction. Choose the prompting mode up front with `supports_tool_choice=False`.

| What you observe | What it means for the conversation |
| --- | --- |
| `pin_disabled_reason == "unsupported"` | The route rejected the pin. Prompted recall continues. |
| `pin_disabled_reason == "prompt_cache"` | `preserve_prompt_cache=True` keeps the caller's tool list and tool choice on recall requests. The model may select another tool. |
| `"ignored"` or `"value_free"` | Repeated requests produced no recall call or no useful target values. Recall stops for this session. Existing records remain usable, and the summarizer writes later ones when the prompt exceeds its budget. |
| `"failed"` or `"rejected"` | A forced attempt failed or the host's `forced_call_check` rejected it. Inspect the warning and its cause. |
| `records_truncated` increases | Inspect the target and output cap. A truncated attempt without usable values is discarded and can queue a shorter request. |

Inspect `recall_disabled` to tell whether recall has stopped entirely. Two consecutive non-truncated ignored requests or value-free records stop further requests. A forced call that fails outside the unsupported-pin fallback disables recall and retries the ordinary request once. Forced streams are buffered until the result is accepted. Set `forced_call_timeout_seconds` to bound the forced attempt, including stream consumption. After changing providers, reset the session's compaction state to try pinning again.

## Summarizer instructions and upgrades

Set `MAF_COMPACTION_PROMPT_VERSION` before constructing the user strategy. Unset or `1` selects the original built-in prompts. Version `2` treats the supplied conversation as source material and asks the summarizer to preserve attribution when it reports instructions. Any other value raises `ValueError` at construction. The composition inherits the user strategy's choice.

```powershell
$env:MAF_COMPACTION_PROMPT_VERSION = "2"
```

Custom `prompt`, `fold_prompt`, `merge_prompt`, and `rewrite_prompt` take precedence for their respective operations. A changed prompt applies to fresh work. To reprocess accepted edits under new instructions, rebuild from the original history with fresh compaction state. [Prompt comparison and upgrade evidence](https://github.com/sokolaidev/maf-extensions/blob/main/docs/compaction/research/summarizer-boundary.md)

## Images and other media

Media-bearing user turns stay verbatim by default. To budget for images or other media with a text tokenizer, supply estimates appropriate to the provider and use this tokenizer across the stack.

```python
from maf_compaction import MediaTokenEstimator

media_tokenizer = MediaTokenEstimator(
    CharacterEstimatorTokenizer(),
    image_tokens=1_024,
    other_media_tokens=2_048,
)
```

For provider-specific counting, supply `estimate_media(content)` or implement `count_message_tokens(message)` on your tokenizer. To summarize a media-bearing user turn, pass an async `describe_media(content, message)` to the user strategy. The host chooses the service and the formats it accepts. An accepted description is reused across session restores, so use stable message IDs and immutable or versioned media references. [Media handling](https://github.com/sokolaidev/maf-extensions/blob/main/docs/compaction/strategies.md#media-handling)

## Unloading skills during a turn

Pass an ordered mapping of stable keys to exclusion strategies when constructing `ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy`. To unload skills, create `unload = AgentTriggeredCompactionStrategy(UnloadSkillsCompactionStrategy())`, pass `host_strategies={"unload-skills-v1": unload}` to the composition, and register `unload.tool` with the harness. Use client-managed history and `SessionToolResultRecallMiddleware(registry, compact_before=True)` with harness compaction disabled.

When an unload should survive the loss of a record that already hides the skill, import `RecordAwareUnloadSkillsCompactionStrategy` from `maf_compaction` and wrap it with `AgentTriggeredCompactionStrategy`. Register it with a distinct stable key such as `unload-skills-record-aware-v1`. Its selector also considers complete skill loads and resource reads hidden by the record stage. MAF matches successful result provenance against the unload request. Other host strategies continue to see the annotated history.

Once the trigger completes, the next request drops the matching skill groups. The session carries their exclusions and the consumed trigger across calls and turns. Change a strategy’s key when its behavior changes. See [host exclusion strategies](https://github.com/sokolaidev/maf-extensions/blob/main/docs/compaction/strategies.md#host-exclusion-strategies) for the group and replay rules.

## Superseded files and resources

An agent that reads a file, replaces it, and reads it again can spend tokens on contents that are now obsolete. `SupersededResourceCompactionStrategy` can replace that first result with a short note naming the later change. For the framework's file tools, the package already knows which operations succeeded and which files a search result contained.

```python
from maf_compaction import (
    MAF_FILE_ACCESS_TOOLS,
    SupersededResourceCompactionStrategy,
    maf_file_access_resources_read,
    maf_file_access_succeeded,
)

file_history = SupersededResourceCompactionStrategy(
    MAF_FILE_ACCESS_TOOLS,
    succeeded=maf_file_access_succeeded,
    resources_read=maf_file_access_resources_read,
)
```

For your own tools, declare `ResourceTool` specifications and supply success or per-result resource callbacks. A failed write leaves the previous read usable. A partial edit can supersede an earlier read of the changed file, but two edits to different slices may both still matter. To run this stage first in the composition once its record trigger is crossed, pass `resource_tools`, `resource_succeeded` and `resources_read` to the composition.

For a read-only tool that often returns the same text, pass `ResourceTool("load_skill", repeated_results=True)` in `resource_tools`. The stage keeps the newest full result and replaces earlier byte-identical copies from that tool with a notice naming its call ID. The default minimum is 2,000 characters, configurable per tool with `repeated_result_min_chars`. This works without resource arguments or a success hook. The composition applies the same trigger, reasoning-prefix protection and result-edit counters as it does for file reads.

The file preset keeps write and edit arguments intact so replay satisfies the original tool schema. For a tool whose provider accepts historical calls without the declared `content_args`, set `omit_content_args=True` on its `ResourceTool` to drop those fields once superseded. When resuming older sessions, use `is_superseded_stand_in(content)` before executing a write to reject a copied compaction notice. Previously accepted edits replay exactly to preserve signed reasoning.

Shortening an old result changes the prompt where that result stands, so a provider's prompt cache reads nothing after it on the next request. `max_reread_ratio` (`resource_max_reread_ratio` on the composition) holds a new edit until it pays for that: with a ratio of 10, an edit is made only when at most 10 characters follow it for every character it and the later new edits reclaim. Held edits stay planned, are made together once they pay, and are made whatever the ratio when a composed pass is over its sending budget with the edits already accepted put back. A new repeated-result notice is held the same way, weighed with the resource edits the pass made and costed from the earliest notice it would move: an older notice keeps naming its copy while that copy stays whole. `resource_edits_held` counts the new edits and notices the limit kept from being made, once for each pass that holds them, and a composed pass line names that pass's count as `held=N`. The setting is off by default.

The stage does not edit a record, so a record of a resource keeps what it says after a later call changes that resource. To see how much that is, the composed strategy logs the INFO line `Compaction superseded record reads:` after each stored-history pass in which a standing record covers a read. It judges the reads behind each record by the stage's rules and edits nothing. `records=N of M` counts the standing records that cover a superseded read, and `reads=N of M` the superseded reads among all covered ones. `record_tokens` is the size of those N records, the most an edit could free. `estimated_tokens` is the share of it made of words found in a superseded read and in nothing else the record covers. A read counts for the standing record that carries its text now: the record behind it that marks the call or quotes most of its values (the next one when none does), or what later merges replaced that record with (each part, when a merge came out as several). It counts for none once that record was dropped. Nothing is measured when INFO is off for the package's logger.

## Shortening labelled tool results

Anchored trimming and partial row removal skip labelled or mixed-media results by default. Use `rewrite_result_text` when the host can retain the meaning of the metadata. This hook handles a single text item alongside any number of non-text items and declines text with provider-specific raw state.

```python
def rewrite_single_text(content: Content, text: str) -> bool:
    items = [item for item in content.items or [] if item.type == "text"]
    if len(items) != 1 or items[0].raw_representation is not None:
        return False
    items[0].text = text
    return True


labelled = AnchoredCompactionStrategy(
    max_input_tokens=budget,
    tokenizer=tokenizer,
    rewrite_result_text=rewrite_single_text,
)
```

The hook receives a copy. Return `True` when its text items joined with newlines equal the supplied text, keeping all non-text items in their original order. Return `False` to keep the result whole. Preserve labels or merge them conservatively. Only `items` are adopted, and the library synchronizes `result`. Keep the hook deterministic and free of side effects because minimum-gain planning may discard a proposed edit.

## Measure the result

Check whether a later turn can still answer a question from the original history. For the deployment example, score the rollback target *and* the service it belongs to. Then compare input size, cached input, and the cost of any summarizer calls. A smaller prompt alone says little about either answer quality or cost.

### Measuring whether a record preserves the task’s answer

The [decision-client contract](https://github.com/sokolaidev/maf-extensions/blob/main/docs/compaction/judging.md) defines host ownership, disclosure, typed replies and cancellation. Pass a `RecordRolePolicy` to select a versioned `RecordRoleRubric`, confidence threshold and per-request timeout. Reports retain that policy and any adapter-reported model identity; missing usage stays unknown. The default rubric, threshold and timeout preserve the existing measurement behavior.

The built-in summarizer now asks for short findings once per call, preserves explicit counts and event IDs, and tells the writer to distinguish a reported failure from a failure of the reporting tool. This changes new record requests. The strategy keeps the full tool results in the writer input and does not retry a write on a judge disagreement.

To audit initial records, call [`measure_value_free_records`](https://github.com/sokolaidev/maf-extensions/blob/main/docs/compaction/judging.md#measuring-initial-tool-records) on the composition with an explicit judge and identity. This discloses tool names, raw result text and standing record text for covered groups without distinctive values. The report counts agreement and disagreement with the local rule. The observer never changes the history. Ordinary passes disclose nothing to this judge.

To check a merge or rewrite for directions that contradict a correct field, pass `policy=RecordRolePolicy(rubric=RecordRoleRubric.v2())` to `measure_record_roles`. The [v2 rubric](https://github.com/sokolaidev/maf-extensions/blob/main/docs/compaction/judging.md#checking-directions-against-fields) keeps the 0.8 cutoff. Version 1 remains the default.

For unbatched Decision-1.1 shadow measurement, call `measure_split_record_roles` with the task, role, deployment and host transport. It compares recognized fields and prose separately against the original records and reports which component would veto a replacement. Each request includes one question and counts toward the pass's request budget. [Split measurement and thresholds](https://github.com/sokolaidev/maf-extensions/blob/main/docs/compaction/judging.md#measuring-field-and-prose-vetoes-in-shadow-mode)

The composition's `measure_record_roles` runs a real compaction pass, then compares each candidate merge or rewrite with the records it would replace. Use a fresh stack and a copy of the history for an experiment. Supply the task and field label from the application. This example accepts a judge supplied by the host and allows only local checks by default.

```python
async def measure_rollback(
    combined: ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
    history,
    judge,
    *,
    may_share_records=False,
):
    return await combined.measure_record_roles(
        history,
        task="Which build should billing roll back to?",
        task_role="Rollback target",
        judge=judge,
        max_requests=1 if may_share_records else 0,
    )
```

With a positive request budget, the judge may receive the task, selected source bodies and candidate text. `make_decision_role_judge` adapts a host's authenticated Decision service transport. The report separates the strategy's actual edits from the judge's verdicts and reports request counts, batch sizes and time spent judging. The verdicts do not change the edits made during the pass.

### Further reading

- For strategy selection, see the [comparison of recall, cost and window limits](https://github.com/sokolaidev/maf-extensions/blob/main/docs/compaction/README.md).
- To replay conversations against a configured provider, use the [Cachebench guide](https://github.com/sokolaidev/maf-extensions/blob/main/docs/compaction/cachebench.md) or the [bounded live sample](https://github.com/sokolaidev/maf-extensions/tree/main/samples/22_compaction_cachebench).
- For record merge coverage, replay rules, and failure handling, see the [strategy reference](https://github.com/sokolaidev/maf-extensions/blob/main/docs/compaction/strategies.md).

## Compatibility and licence

The strategies use private grouping, token-counting, and exclusion helpers in `agent-framework-core`. The package pins the compatible framework minor. This independent project is unaffiliated with Microsoft and distributed under the [MIT licence](https://github.com/sokolaidev/maf-extensions/blob/main/LICENSE).
