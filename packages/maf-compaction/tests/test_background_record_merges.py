"""Background answers require foreground validation against the session's current records."""

import asyncio
import logging
from contextlib import suppress
from contextvars import ContextVar
from copy import deepcopy
from types import SimpleNamespace
from typing import cast

import pytest
from agent_framework import (
    Agent,
    AgentContext,
    AgentMiddleware,
    AgentSession,
    CharacterEstimatorTokenizer,
    ChatResponse,
    ChatResponseUpdate,
    Content,
    Message,
    ResponseStream,
    create_harness_agent,
    tool,
)
from agent_framework._compaction import EXCLUDED_KEY, annotate_message_groups
from agent_framework.observability import OBSERVABILITY_SETTINGS
from test_record_budget import (
    _VALUE,
    _base_prompt,
    _body,
    _history,
    _record_pair,
    _sent,
    _sent_values,
    _size,
    _strategy,
    _Summarizer,
    _values,
)
from test_record_merge_limits import _KEPT, _batch_size, _CutOff
from test_session import TOKENIZER, Model, build_stack

from maf_compaction import (
    CompactionBudgetExceeded,
    CompactionMiddlewareProvider,
    InMemoryViewStore,
    SessionCompactionProvider,
    SessionCompactionRegistry,
    SessionToolResultRecallMiddleware,
    SummaryRequestLimiter,
    ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
    make_session_recall_tool,
    make_session_record_merge_middleware,
    observe_record_merges,
)
from maf_compaction import _composed as composed_module
from maf_compaction._composed import _RecordAnswer, _RecordMergeWork, _transcript
from maf_compaction._preserve import set_preserved
from maf_compaction._record_replay import journal_edit_states, source_lineage
from maf_compaction._session import _RecordMergeRunMiddleware
from maf_compaction._summary_input import summary_input_tokens
from maf_compaction._toolsummary import (
    _distinctive_tokens,
    consolidatable_record_groups,
    record_bodies,
)

pytestmark = pytest.mark.anyio


def running(work: _RecordMergeWork) -> asyncio.Task[None]:
    assert work._task is not None
    return work._task


def tool_reply():
    return [
        Message(
            "assistant",
            [Content.from_function_call(call_id="lookup", name="lookup", arguments={})],
            message_id="lookup-call",
        )
    ]


async def prepared(model=None, records=4):
    strategy = _strategy(model or _Summarizer(), budget=100_000, share=0.001, cap=None)
    work = _RecordMergeWork()
    work.bind(strategy, None)
    messages = _history(records)
    await strategy(messages)
    return strategy, work, messages


async def test_background_does_not_mutate_live_history_or_decisions():
    strategy, work, messages = await prepared()
    before = deepcopy(strategy.session_state()), deepcopy(messages)
    await work.start(tool_reply())
    await running(work)
    assert strategy.session_state() == before[0]
    assert [m.to_dict() for m in messages] == [m.to_dict() for m in before[1]]
    assert await strategy(messages)
    assert strategy.records_merged == 1
    assert _sent_values(messages) == {v for i in range(4) for v in _values(i)}
    accepted = _sent(messages)
    restored = _strategy(_Summarizer(), budget=100_000, share=0.001, cap=None)
    restored.restore_session_state(deepcopy(strategy.session_state()))
    original = _history(4)
    await restored(original)
    assert _sent(original) == accepted
    await work.close()


async def test_background_keeps_a_multipart_answer_as_one_foreground_edit():
    model = _Summarizer()
    strategy, work, messages = await prepared(model)
    strategy.user_turns.summary_options = {"max_tokens": 500}
    strategy.record_request_input_tokens = 1_200
    before = _sent(messages)
    try:
        await work.start(tool_reply())
        await running(work)
        assert len(model.merges) == 2
        assert len(work._ready) == 1
        assert _sent(messages) == before
        assert await work.apply_ready(messages)
        (edit,) = journal_edit_states(strategy.session_state()["record_journal"])
        assert edit["count"] == 4 and len(edit["text"]) == 2
        assert _sent_values(messages) == {v for i in range(4) for v in _values(i)}
        assert len(model.merges) == 2
    finally:
        await work.close()


@pytest.mark.parametrize("change_gap", [False, True])
async def test_long_intervening_history_becomes_one_gap_and_does_not_hold_the_answer(change_gap):
    """An answer is applied by its records (#3001): history between them is not merged, so a
    change there does not discard it. An edited record does, which the next test pins."""
    strategy, work, messages = await prepared()
    gap = [Message("user", ["old payload"], message_id=f"gap-{i}") for i in range(1000)]
    for message in gap:
        message.additional_properties[EXCLUDED_KEY] = True
    messages[4:4] = gap
    await work.start(tool_reply())
    try:
        assert work._worker is not None
        snapshot = work._worker._background_records
        assert snapshot is not None
        # Four records, the task before them, the intervening gap and the trailing turn.
        assert len(snapshot.messages) == 7
        assert all("old payload" not in m.text for m in snapshot.messages)
        assert work._history is None
        await running(work)
        assert len(work._ready) == 1
        if change_gap:
            gap[500].contents = [Content.from_text("changed after preparation")]
        assert await work.apply_ready(messages)
        assert strategy.records_merged == 1
    finally:
        await work.close()


@pytest.mark.parametrize("cut_off", [False, True])
async def test_merge_observer_separates_preparation_and_application(cut_off):
    """A cut-off answer is applied without its last word, under the batch id it was prepared as."""
    model = (
        _CutOff(merge=lambda body: " ".join(sorted(set(_KEPT.findall(body)))) + " VAL-00")
        if cut_off
        else None
    )
    events = []
    with observe_record_merges(
        lambda phase, event, details: events.append((phase, event, details)),
        tracked_values=_values(0),
    ):
        strategy, work, messages = await prepared(model)
        await work.start(tool_reply())
        await running(work)
        assert ("background", "answer_prepared") in [(p, e) for p, e, _ in events]
        assert all(p != "apply" for p, _, _ in events)
        await strategy(messages)
    survey = next(d for p, e, d in events if p == "background" and e == "survey")
    assert survey["pressure"] == 1 and survey["eligible"] == 4
    assert survey["record_tokens"] > survey["record_limit"]
    accepted = next(d for p, e, d in events if p == "apply" and e == "answer_accepted")
    prepared_batch = next(d["batch"] for p, e, d in events if e == "answer_prepared")
    assert accepted["tracked_values"] == accepted["kept_tracked_values"] == len(_values(0))
    assert accepted["batch"] == prepared_batch
    assert accepted["records"] == 4
    await work.close()


async def test_observer_failure_preserves_merge_journal_and_worker_cleanup():
    def fail(phase, event, details):
        if (phase, event) in {("apply", "answer_accepted"), ("background", "worker_closed")}:
            raise RuntimeError("observer failure")

    with observe_record_merges(fail):
        strategy, work, messages = await prepared()
        await work.start(tool_reply())
        await running(work)
        assert await strategy(messages)
        work.remember(messages, strategy.max_input_tokens)
        await work.start(tool_reply())
        task = running(work)
        await work.close()
    assert task.done()
    assert strategy._background is None
    assert len(journal_edit_states(strategy.session_state()["record_journal"])) == 1
    assert len(strategy.session_state()["kept_records"]) == 1


async def test_tracked_values_require_whole_identifiers_and_rewrites_emit_no_merge_events():
    model = _Summarizer()
    strategy = _strategy(model, budget=100_000)
    messages = _history(6)
    annotate_message_groups(messages)
    groups = consolidatable_record_groups(messages)
    bodies = record_bodies(messages, groups)
    values = set().union(*(_distinctive_tokens(body) for body in bodies))
    marker = next(value for value in _values(0) if value in values)
    replacement = " ".join(sorted((values - {marker}) | {f"{marker}9"}))
    events = []
    with observe_record_merges(lambda p, e, d: events.append((e, d)), tracked_values=[marker]):
        await strategy._ask(
            prompt=strategy.merge_prompt, transcript="synthetic", operation="rewrite"
        )
        assert not events
        outcome = await strategy._consolidate(
            messages,
            groups,
            prompt=strategy.merge_prompt,
            transcript=_transcript(messages, groups),
            answer=_RecordAnswer(replacement),
        )
    assert outcome == "accepted"
    accepted = next(data for event, data in events if event == "answer_accepted")
    assert accepted["tracked_values"] == 1
    assert accepted["kept_tracked_values"] == 0


async def test_next_pass_does_not_wait_for_unfinished_merge():
    entered, release = asyncio.Event(), asyncio.Event()

    class Waiting(_Summarizer):
        async def get_response(self, messages, **kwargs):
            entered.set()
            await release.wait()
            return await super().get_response(messages, **kwargs)

    strategy, work, messages = await prepared(Waiting())
    await work.start(tool_reply())
    await entered.wait()
    assert not await strategy(messages)
    assert not release.is_set() and not running(work).done()
    assert strategy.records_merged == 0
    release.set()
    await running(work)
    assert await strategy(messages)
    assert strategy.records_merged == 1
    await work.close()


@pytest.mark.parametrize("complete", [False, True])
async def test_prompt_change_discards_background_answer_and_search(complete):
    entered, release = asyncio.Event(), asyncio.Event()

    class Waiting(_Summarizer):
        async def get_response(self, messages, **kwargs):
            entered.set()
            await release.wait()
            return await super().get_response(messages, **kwargs)

    strategy, work, messages = await prepared(Waiting())
    await work.start(tool_reply())
    await entered.wait()
    if complete:
        release.set()
        await running(work)
    strategy.merge_prompt += " Preserve the source attribution."
    release.set()
    await running(work)
    assert work._ready
    before = _sent(messages)
    assert not await strategy(messages)
    assert _sent(messages) == before
    assert not strategy._kept_records
    assert not strategy.session_state()["searched_records"]
    assert not strategy.session_state()["refused_merges"]
    await work.close()


@pytest.mark.parametrize("restore", [False, True])
async def test_partial_search_after_prompt_change_drops_old_batches(monkeypatch, restore):
    class PolicyTokenizer(CharacterEstimatorTokenizer):
        def count_tokens(self, text):
            if '"role": "system"' in text and "compaction records" in text:
                return 100 if "New merge policy." in text else 49_000
            if '"role": "user"' in text and '"text": "1. ' in text and "\\n2. " in text:
                return 1500
            return super().count_tokens(text)

    model = _Summarizer()
    tokenizer = PolicyTokenizer()
    model.rewrite = model.merge
    strategy = _strategy(model, budget=100_000, share=0.001, cap=None, tokenizer=tokenizer)
    work = _RecordMergeWork()
    work.bind(strategy, None)
    messages = _history(4)
    await strategy(messages)
    await work.start(tool_reply())
    await running(work)
    assert not await strategy(messages)
    assert len(strategy.session_state()["searched_records"]) > 1
    assert not model.requests
    if restore:
        state = deepcopy(strategy.session_state())
        await work.close()
        strategy = _strategy(model, budget=100_000, share=0.001, cap=None, tokenizer=tokenizer)
        strategy.restore_session_state(state)
        work = _RecordMergeWork()
        work.bind(strategy, None)
        await strategy(messages)
    strategy.merge_prompt += " New merge policy."
    with monkeypatch.context() as limited:
        limited.setattr(composed_module, "_MAX_BATCH_PROBES", 1)
        await work.start(tool_reply())
        await running(work)
        assert work._worker is not None
        partial = work._worker.session_state()
        assert len(partial["searched_records"]) == 1
        assert not await strategy(messages)
    adopted = strategy.session_state()
    await work.start(tool_reply())
    await running(work)
    assert await strategy(messages)
    assert strategy.records_merged == 2
    assert [_batch_size(body) for _, body in model.requests] == [2, 2]
    assert _sent_values(messages) == {v for i in range(4) for v in _values(i)}
    assert adopted["search_prompt"] == partial["search_prompt"]
    assert adopted["searched_records"] == partial["searched_records"]
    await work.close()


@pytest.mark.parametrize("change", ["content", "identity", "hold", "reasoning", "excluded"])
async def test_stale_or_newly_protected_sources_refuse_background_answer(change):
    strategy, work, messages = await prepared()
    await work.start(tool_reply())
    await running(work)
    if change == "content":
        messages[3].contents[0].result += " changed"
    elif change == "identity":
        messages[3].message_id = "different-source"
    elif change == "hold":
        set_preserved(messages[3], preserved=True, reason="host")
    elif change == "excluded":
        messages[3].additional_properties[EXCLUDED_KEY] = True
    else:
        messages.append(Message("assistant", [Content.from_text_reasoning(text="later thought")]))
    await strategy(messages)
    assert strategy.records_merged == 0
    assert not strategy._kept_records
    await work.close()


@pytest.mark.parametrize("ignore_cancellation", [False, True])
async def test_cancelled_worker_cannot_publish_late_results(ignore_cancellation):
    entered = asyncio.Event()

    class Waiting(_Summarizer):
        async def get_response(self, messages, **kwargs):
            entered.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                if not ignore_cancellation:
                    raise
            return await super().get_response(messages, **kwargs)

    strategy, work, messages = await prepared(Waiting())
    await work.start(tool_reply())
    await entered.wait()
    await work.close()
    assert not work._ready
    assert not strategy._kept_records
    assert "timed_out_merges" not in strategy.session_state()
    assert strategy._background is None
    assert not await work.apply_ready(messages)


async def test_completed_child_can_apply_while_its_sibling_is_running():
    entered, release = asyncio.Event(), asyncio.Event()

    class Waiting(_Summarizer):
        async def get_response(self, messages, **kwargs):
            if len(self.requests) == 2:
                entered.set()
                await release.wait()
            return await super().get_response(messages, **kwargs)

    model = Waiting(
        merge=lambda body: (
            _VALUE.findall(body)[0]
            if _batch_size(body) > 2
            else " ".join(sorted(set(_VALUE.findall(body))))
        )
    )
    strategy, work, messages = await prepared(model)
    await work.start(tool_reply())
    await entered.wait()
    assert await strategy(messages)
    assert strategy.records_merged == 1
    assert strategy.record_merges_rejected == 1
    release.set()
    await running(work)
    assert await strategy(messages)
    assert strategy.records_merged == 2
    assert strategy.record_merges_rejected == 1
    assert [_batch_size(body) for body in model.merges] == [4, 2, 2]
    await work.close()


async def test_running_split_sibling_survives_run_end_and_restore():
    entered, release = asyncio.Event(), asyncio.Event()

    class Waiting(_Summarizer):
        async def get_response(self, messages, **kwargs):
            if len(self.requests) == 2:
                entered.set()
                await release.wait()
            return await super().get_response(messages, **kwargs)

    model = Waiting(
        merge=lambda body: (
            _VALUE.findall(body)[0]
            if _batch_size(body) > 2
            else " ".join(sorted(set(_VALUE.findall(body))))
        )
    )
    strategy, work, messages = await prepared(model)
    await work.start(tool_reply())
    await entered.wait()
    assert await strategy(messages)
    assert strategy.records_merged == 1
    state = deepcopy(strategy.session_state())
    assert work._worker is not None
    worker_state = work._worker.session_state()
    await work.close()
    assert state["pending_merges"] == worker_state["pending_merges"]
    assert len(state["pending_merges"]) == 1
    assert state["pending_merges"][0][2] == 1
    assert state["searched_records"] == worker_state["searched_records"]

    restored = _strategy(model, budget=100_000, share=0.001, cap=None)
    restored.restore_session_state(state)
    resumed = _RecordMergeWork()
    resumed.bind(restored, None)
    await restored(messages)
    release.set()
    await resumed.start(tool_reply())
    await running(resumed)
    assert await restored(messages)
    assert restored.records_merged == 1
    assert [_batch_size(body) for body in model.merges] == [4, 2, 2]
    assert _sent_values(messages) == {v for i in range(4) for v in _values(i)}
    await resumed.close()


@pytest.mark.parametrize("budget", [50, 100_000])
async def test_disabled_share_only_merges_background_records_over_budget(budget):
    model = _Summarizer()
    strategy, work, messages = await prepared(model)
    strategy.record_budget_share = None
    work.remember(messages, budget)
    await work.start(tool_reply())
    await running(work)
    assert bool(model.requests) == (budget == 50)
    await strategy(messages)
    assert strategy.records_merged == int(budget == 50)
    await work.close()


OVER_BUDGET = 50


async def test_an_over_budget_background_merge_reaches_records_behind_the_loops_reasoning():
    """#2706: a tool-calling reply carries its reasoning after every record.

    Over budget, the worker still prepares the merge, and the next pass, whose history now holds
    that reasoning too, still applies it.
    """
    model = _Summarizer()
    strategy, work, messages = await prepared(model)
    strategy.record_budget_share = None
    strategy.overflow_policy = "shed"
    reply = [
        Message(
            "assistant",
            [
                Content.from_text_reasoning(text="Compare the lookups."),
                Content.from_function_call(call_id="lookup", name="lookup", arguments={}),
            ],
            message_id="lookup-call",
        )
    ]
    work.remember(messages, OVER_BUDGET)
    await work.start(reply)
    await running(work)
    assert model.merges, "the worker prepared a merge behind the reasoning"

    live = [
        *messages,
        *deepcopy(reply),
        Message(
            "tool",
            [Content.from_function_result(call_id="lookup", result="done")],
            message_id="lookup-result",
        ),
    ]
    token = strategy._request_budget.set(OVER_BUDGET)
    try:
        with suppress(CompactionBudgetExceeded):
            await strategy(live)
    finally:
        strategy._request_budget.reset(token)
    assert strategy.records_merged >= 1, "the next pass applied it"
    await work.close()


async def over_budget_pass(strategy, messages):
    """One foreground pass that ends over budget, as on a host every pass of which does."""
    token = strategy._request_budget.set(OVER_BUDGET)
    try:
        with pytest.raises(CompactionBudgetExceeded):
            await strategy(messages)
    finally:
        strategy._request_budget.reset(token)


async def test_a_pass_that_ends_over_budget_still_hands_the_worker_its_history():
    """A pass that ends over budget still hands the worker its list, so a tool round starts it."""
    model = _Summarizer()
    strategy = _strategy(model, budget=100_000, share=None, cap=None, policy="shed")
    work = _RecordMergeWork()
    work.bind(strategy, None)
    messages = _history(4)
    # An earlier tool round left the merges to the worker, so this pass merges nothing itself.
    work.defer_merges = True

    await over_budget_pass(strategy, messages)
    assert not model.merges
    await work.start(tool_reply())
    await running(work)
    assert model.merges, "the worker started from the over-budget pass's list"

    await over_budget_pass(strategy, messages)
    assert strategy.records_merged >= 1, "the next pass applied what the worker prepared"
    await work.close()


async def test_a_worker_that_cannot_start_leaves_the_merges_to_the_foreground():
    """While no worker can start, a tool-calling reply leaves the merges to the foreground."""
    model = _Summarizer()
    strategy = _strategy(model, budget=100_000, share=None, cap=None, policy="shed")
    work = _RecordMergeWork()
    work.bind(strategy, None)
    messages = _history(4)

    await work.start(tool_reply())
    assert work._task is None
    assert not work.defer_merges
    await over_budget_pass(strategy, messages)
    assert strategy.records_merged >= 1, "the foreground merged, as without the bundle"
    await work.close()


async def test_snapshot_failure_reaches_run_observer_from_reader_task(monkeypatch):
    tag = ContextVar("conversation", default="reader")
    seen = []

    def fail(*args):
        seen.append(("snapshot", tag.get()))
        tag.set("snapshot")
        raise ValueError("snapshot failed")

    def observe(phase, event, details):
        if phase == "background":
            seen.append((event, tag.get()))

    token = tag.set("run")
    try:
        with observe_record_merges(observe):
            _, work, _ = await prepared()
    finally:
        tag.reset(token)
    monkeypatch.setattr(composed_module, "counted_history", fail)
    await asyncio.create_task(work.start(tool_reply()))
    assert seen == [("snapshot", "run"), ("worker_failed", "run")]
    assert not work.defer_merges
    assert work._task is None
    await work.close()


async def test_a_worker_stopped_at_its_deadline_says_so(caplog, monkeypatch):
    events = []
    with observe_record_merges(lambda phase, event, details: events.append((phase, event))):
        strategy, work, _ = await prepared()
    strategy.chain_seconds = 1.0
    clock = iter([0.0])
    monkeypatch.setattr(composed_module, "monotonic", lambda: next(clock, 2.0))
    with caplog.at_level(logging.INFO, logger="maf_compaction"):
        await work.start(tool_reply())
        await running(work)
    assert "Background record merge stopped at its" in caplog.text
    assert ("background", "deadline") in events
    await work.close()


@pytest.mark.parametrize("lossy", [False, True])
@pytest.mark.parametrize("close_first", [False, True])
async def test_worker_refusal_survives_without_a_ready_answer(monkeypatch, lossy, close_first):
    now = 0.0
    monkeypatch.setattr(composed_module, "monotonic", lambda: now)

    def late(body):
        nonlocal now
        now = 31.0
        return _VALUE.findall(body)[0] if lossy else body * 2

    model = _Summarizer(merge=late)
    events = []
    with observe_record_merges(
        lambda phase, event, details: events.append((phase, event, details))
    ):
        strategy, work, messages = await prepared(model)
        await work.start(tool_reply())
        await running(work)
        assert not work._ready
        assert [p for p, e, _ in events if e == "answer_rejected"] == ["background"]
        assert not any(e == "answer_prepared" for _, e, _ in events)
        if not close_first:
            assert not await work.apply_ready(messages, hold=True)
        await work.close()
        state = strategy.session_state()
        assert len(state["refused_merges"]) == 1
        assert state["split_merges"] == (state["refused_merges"] if lossy else [])
        assert strategy.record_merges_rejected == 1
        assert strategy.record_consolidations_lossy == int(lossy)

        restored = _strategy(model, budget=100_000, share=0.001, cap=None)
        restored.restore_session_state(state)
        restored.record_merge_split_depth = 0
        assert not await restored._merge_records(messages)
        assert len(model.requests) == 1
        assert ("foreground", "batch_skipped", {"reason": "previous_refusal"}) in events


@pytest.mark.parametrize("outcome", ["refused", "timeout", "reset", "replaced"])
async def test_run_failure_preserves_only_the_owning_sessions_merge_outcomes(outcome):
    entered = asyncio.Event()

    class Summarizer(_Summarizer):
        async def get_response(self, messages, **kwargs):
            if outcome == "timeout" and not entered.is_set():
                entered.set()
                await asyncio.Event().wait()
            return await super().get_response(messages, **kwargs)

    model = Summarizer(merge=lambda body: _VALUE.findall(body)[0])

    def build():
        stack = build_stack(model, budget=100_000, summary_timeout_seconds=0.01)
        assert isinstance(
            stack.strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
        )
        stack.strategy.record_budget_share = 0.001
        return stack

    registry = SessionCompactionRegistry(build)
    session = AgentSession()
    messages = _history(2)
    context = AgentContext(agent=Agent(client=Model()), messages=messages, session=session)
    middleware = _RecordMergeRunMiddleware(registry, defer_stored_chain=False)

    async def start():
        with registry.activate(session) as stack:
            await stack.strategy(messages)
        work = registry._merge_work[session.session_id][1]
        await work.start(tool_reply())
        if outcome == "timeout":
            await entered.wait()
        else:
            await running(work)

    async def fail():
        if outcome != "timeout":
            await start()
        if outcome == "reset":
            del session.state[registry.state_key]
        elif outcome == "replaced":
            session.state[registry.state_key]["strategy"]["shed_ids"] = ["replacement"]
        raise ValueError("run failed")

    async with asyncio.timeout(10):
        if outcome == "timeout":
            await middleware.process(context, start)
            await running(registry._retained[session.session_id])
        with pytest.raises(ValueError, match="run failed"):
            await middleware.process(context, fail)

    if outcome == "reset":
        assert registry.state_key not in session.state
        return
    with registry.activate(session) as stack:
        strategy = stack.strategy
        assert isinstance(strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy)
        if outcome == "replaced":
            assert strategy._shed_ids == {"replacement"}
            assert not strategy._refused_merges
            return
        if outcome == "refused":
            assert len(strategy._refused_merges) == len(strategy._split_merges) == 1
        else:
            assert len(strategy._timed_out_merges) == 1
        before = len(model.requests)
        assert not await strategy._merge_records(messages)
        assert len(model.requests) == before


async def test_retained_deadline_waiting_for_capacity_does_not_suppress_a_merge():
    model = _Summarizer()
    strategy, work, messages = await prepared(model)
    limiter = SummaryRequestLimiter(10_000_000, max_parallel_summary_requests=1)
    strategy.user_turns.summary_limiter = limiter
    strategy.user_turns.summary_timeout_seconds = 0.01
    async with asyncio.timeout(5), limiter.request():
        await work.start_stored()
        assert work.retain()
        await running(work)
    assert not model.requests
    work.bind(strategy, None)
    assert not await work.apply_ready(messages)
    await work.close()
    assert "timed_out_merges" not in strategy.session_state()
    assert await strategy._merge_records(messages)


@pytest.mark.parametrize("change", ["same", "smaller", "larger", "prompt", "records"])
async def test_retained_merge_timeout_only_suppresses_the_same_batch_and_limit(change):
    entered = asyncio.Event()

    class Waiting(_Summarizer):
        async def get_response(self, messages, **kwargs):
            entered.set()
            await asyncio.Event().wait()

    strategy, work, messages = await prepared(Waiting())
    strategy.user_turns.summary_timeout_seconds = 0.01
    await work.start(tool_reply())
    async with asyncio.timeout(5):
        await entered.wait()
        assert work.retain()
        await running(work)
    work.bind(strategy, None)
    assert not await work.apply_ready(messages)
    await work.close()
    state = strategy.session_state()
    assert not state["refused_merges"]
    assert len(state["timed_out_merges"]) == 1
    assert state["timed_out_merges"][0][-1] == 0.01
    model = _Summarizer()
    restored = _strategy(model, budget=100_000, share=0.001, cap=None)
    restored.restore_session_state(state)
    restored.record_merge_split_depth = 0
    restored.user_turns.summary_timeout_seconds = {"smaller": 0.005, "larger": 1}.get(change, 0.01)
    if change == "prompt":
        restored.merge_prompt += " Preserve attribution."
    if change == "records":
        messages[2:4] = _record_pair(0, body=_body(0) + " Updated.")
        restored._annotate_messages(messages)
    await restored._merge_records(messages)
    assert len(model.requests) == int(change not in {"same", "smaller"})


async def test_cancelled_lossy_answer_cannot_start_child_requests():
    entered = asyncio.Event()

    class Waiting(_Summarizer):
        async def get_response(self, messages, **kwargs):
            entered.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                # Ignoring cancellation must not allow child requests to start.
                pass
            return await super().get_response(messages, **kwargs)

    model = Waiting(merge=lambda body: _VALUE.findall(body)[0])
    _, work, _ = await prepared(model)
    await work.start(tool_reply())
    await entered.wait()
    await asyncio.wait_for(work.close(), 2)
    assert len(model.requests) == 1
    assert not work._ready


def background_harness(registry, model, lookup, *outer_middleware, todo=True):
    provider = SessionCompactionProvider(registry, tokenizer=TOKENIZER, before=False)
    agent = create_harness_agent(
        model,
        name="background-merges",
        disable_compaction=True,
        disable_file_memory=True,
        disable_web_search=True,
        disable_tool_auto_approval=True,
        disable_todo=not todo,
        context_providers=[
            provider,
            CompactionMiddlewareProvider(
                [SessionToolResultRecallMiddleware(registry, compact_before=True)]
            ),
        ],
        middleware=[*outer_middleware, make_session_record_merge_middleware(registry)],
        tools=[make_session_recall_tool(registry), lookup],
    )
    agent.context_providers.remove(provider)
    agent.context_providers.insert(1, provider)
    return agent


class ToolModel(Model):
    def _inner_get_response(self, *, messages, stream, options, **kwargs):
        self.prompts.append(deepcopy(list(messages)))
        contents = (
            tool_reply()[0].contents if len(self.prompts) == 1 else [Content.from_text("answer")]
        )
        response = ChatResponse(
            messages=Message("assistant", contents, message_id=f"reply-{len(self.prompts)}")
        )
        if stream:

            async def updates():
                yield ChatResponseUpdate(role="assistant", contents=contents)

            return ResponseStream(updates(), finalizer=lambda _: response)

        async def answer():
            return response

        return answer()


@pytest.mark.parametrize("todo", [False, True], ids=["stable-history", "moving-todo"])
async def test_next_run_matches_handed_history_after_a_background_survey(caplog, todo):
    registry = SessionCompactionRegistry(
        lambda: build_stack(budget=100_000), view_store=InMemoryViewStore()
    )
    session = AgentSession()
    transcript = _history(2)
    transcript.insert(2, Message("assistant", ["Checking the figures."], message_id="old-answer"))
    with registry.activate(session) as stack:
        assert isinstance(
            stack.strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
        )
        # A previous compaction shed this message from the history the host reloads.
        stack.strategy._shed_ids.add("old-answer")
    session.state["in_memory"] = {"messages": deepcopy(transcript)}

    @tool
    async def lookup() -> str:
        """Look up one fact."""
        await running(registry._merge_work[session.session_id][1])
        return "found"

    model = ToolModel()
    agent = background_harness(registry, model, lookup, todo=todo)
    first = Message("user", ["Continue."], message_id="first")
    with (
        caplog.at_level(logging.INFO, logger="maf_compaction"),
        observe_record_merges(lambda *args: None),
    ):
        result = await agent.run(first, session=session)
    assert "Compaction background worker finished: merge events: survey=1." in caplog.text
    assert session.state[registry.state_key]["strategy"]["search_prompt"]

    session.state["in_memory"] = {"messages": [*transcript, first, *result.messages]}
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="maf_compaction"):
        await agent.run(Message("user", ["Next."], message_id="next"), session=session)
    if todo:
        assert "Compaction pass: mode=full (persisted view declined);" in caplog.text
        assert "rebuild reason=history_mismatch" in caplog.text
    else:
        assert "Compaction pass: mode=persisted view restored;" in caplog.text
    assert [m.text for m in model.prompts[-1] if m.message_id in {"first", "next"}] == [
        "Continue.",
        "Next.",
    ]


@pytest.mark.parametrize("ending", ["pending", "ready", "held", "replaced"])
async def test_retained_work_uses_the_run_that_started_each_worker(caplog, ending):
    run_id = ContextVar("run_id", default="outside")
    entered, release = asyncio.Event(), asyncio.Event()
    requests, events, closed, logs = [], [], [], []

    def collect_close_log(record):
        if record.getMessage().startswith("Background record merge closed"):
            logs.append(run_id.get())
        return True

    class Summarizer(_Summarizer):
        async def get_response(self, messages, **kwargs):
            requests.append(run_id.get())
            entered.set()
            await release.wait()
            return await super().get_response(messages, **kwargs)

    def build():
        stack = build_stack(Summarizer(), budget=100_000)
        assert isinstance(
            stack.strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
        )
        stack.strategy.record_budget_share = 0.001
        return stack

    registry = SessionCompactionRegistry(build)
    session = AgentSession()
    messages = _history(4)
    context = AgentContext(agent=Agent(client=Model()), messages=messages, session=session)
    middleware = _RecordMergeRunMiddleware(registry)

    async def start():
        with registry.activate(session) as stack:
            await stack.strategy(messages)
        work = registry._merge_work[session.session_id][1]
        await work.start(tool_reply())
        await entered.wait()

    async def resume():
        work = registry._merge_work[session.session_id][1]
        if ending == "pending":
            raise ValueError("run failed")
        release.set()
        await running(work)
        if ending == "ready":
            raise ValueError("run failed")
        if ending == "held":
            await work.apply_ready(messages, hold=True)
            work.remember(messages, 100_000)
            await work.start(tool_reply())
            await running(work)
            raise ValueError("run failed")
        entered.clear()
        messages.extend(m for i in range(4, 8) for m in _record_pair(i))
        await start()
        await running(work)

    async def run(name, call_next):
        def observe(phase, event, details):
            if event in {"worker_started", "answer_prepared"}:
                events.append((event, name, run_id.get()))
            if event == "worker_closed":
                closed.append((name, run_id.get(), details))

        token = run_id.set(name)
        try:
            with observe_record_merges(None if name == "second" and ending == "ready" else observe):
                await middleware.process(context, call_next)
        finally:
            run_id.reset(token)

    with (
        caplog.at_level(logging.INFO, logger="maf_compaction"),
        caplog.filtering(collect_close_log),
    ):
        async with asyncio.timeout(10):
            await run("first", start)
            if ending == "replaced":
                await run("second", resume)
                registry.release(session.session_id)
            else:
                with pytest.raises(ValueError, match="run failed"):
                    await run("second", resume)

    if ending != "replaced":
        pending = int(ending == "pending")
        expected = [("first", "first", {"pending": pending, "discarded": 1 - pending})]
        if ending == "held":
            expected.append(("second", "second", {"pending": 0, "discarded": 0}))
        assert closed == expected
        assert logs == ["first"]
        return

    assert closed == [("second", "second", {"pending": 0, "discarded": 1})]
    assert logs == ["second"]
    assert requests == ["first", "second"]
    assert events == [
        ("worker_started", "first", "first"),
        ("answer_prepared", "first", "first"),
        ("worker_started", "second", "second"),
        ("answer_prepared", "second", "second"),
    ]


@pytest.mark.parametrize("early_close", [False, True])
async def test_streamed_worker_uses_run_context(caplog, monkeypatch, early_close):
    if early_close:
        # Framework telemetry resets its own tokens in the first reader's task.
        monkeypatch.setattr(OBSERVABILITY_SETTINGS, "enable_instrumentation", False)
    tag = ContextVar("conversation", default="reader")
    background, reader_events, requests, close_logs = [], [], [], []

    def observe(phase, event, details):
        if phase == "background":
            background.append((event, tag.get(), details))

    class BindRun(AgentMiddleware):
        async def process(self, context, call_next):
            token = tag.set("run")
            try:
                with observe_record_merges(observe):
                    await call_next()
            finally:
                tag.reset(token)

    class Summarizer(_Summarizer):
        async def get_response(self, messages, **kwargs):
            requests.append(tag.get())
            return await super().get_response(messages, **kwargs)

    def build():
        stack = build_stack(Summarizer(), budget=100_000)
        assert isinstance(
            stack.strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
        )
        stack.strategy.record_budget_share = 0.001
        return stack

    def collect_close_log(record):
        if record.getMessage().startswith("Background record merge closed"):
            close_logs.append(tag.get())
        return True

    registry = SessionCompactionRegistry(build)
    session = AgentSession()
    session.state["in_memory"] = {"messages": _history(4)}

    @tool
    async def lookup() -> str:
        """Look up one fact."""
        await running(registry._merge_work[session.session_id][1])
        return "lookup complete"

    agent = background_harness(registry, ToolModel(), lookup, BindRun())
    stream = agent.run("Continue.", session=session, stream=True)

    async def close():
        tag.set("closer")
        await stream.close()
        assert tag.get() == "closer"

    with (
        caplog.at_level(logging.INFO, logger="maf_compaction"),
        caplog.filtering(collect_close_log),
        observe_record_merges(lambda p, e, d: reader_events.append(p)),
    ):
        async with asyncio.timeout(10), stream:
            if early_close:
                async for update in stream:
                    if any(c.type == "function_result" for c in update.contents):
                        break
                await asyncio.create_task(close())
            else:
                assert (await stream.get_final_response()).text == "answer"
            assert tag.get() == "reader"

    assert requests == ["run"]
    assert {"worker_started", "answer_prepared"} <= {e for e, _, _ in background}
    assert all(value == "run" for _, value, _ in background)
    assert "background" not in reader_events
    if early_close:
        assert background[-1] == ("worker_closed", "run", {"pending": 0, "discarded": 1})
        assert close_logs == ["run"]
    else:
        assert "apply" in reader_events
    assert not registry._merge_work


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("ready", [False, True])
async def test_agent_merges_during_tools_without_waiting_for_pending_work(stream, ready):
    entered, release, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()

    class Waiting(_Summarizer):
        async def get_response(self, messages, **kwargs):
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise
            return await super().get_response(messages, **kwargs)

    summarizer = Waiting()

    def build():
        stack = build_stack(summarizer, budget=100_000)
        assert isinstance(
            stack.strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
        )
        stack.strategy.record_budget_share = 0.001
        return stack

    registry = SessionCompactionRegistry(build)
    session = AgentSession()
    session.state["in_memory"] = {"messages": _history(4)}

    @tool
    async def lookup() -> str:
        """Look up one fact."""
        await asyncio.wait_for(entered.wait(), 2)
        work = registry._merge_work[session.session_id][1]
        assert not running(work).done()
        if ready:
            release.set()
            await running(work)
        return "lookup complete"

    model = ToolModel()
    agent = background_harness(registry, model, lookup)
    result = agent.run("Continue.", session=session, stream=stream)
    response = await asyncio.wait_for(
        result.get_final_response() if isinstance(result, ResponseStream) else result, 10
    )
    assert response.text == "answer"
    assert len(model.prompts) == 2
    assert not registry._merge_work
    with registry.activate(session) as stack:
        assert isinstance(
            stack.strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
        )
        assert stack.strategy.records_merged == int(ready)
        assert stack.strategy._background is None
        assert bool(stack.strategy._kept_records) == ready
    assert _sent_values(model.prompts[1]) == {v for i in range(4) for v in _values(i)}
    assert not cancelled.is_set()
    assert len(summarizer.requests) == int(ready)
    if not ready:
        # A second run can finish even while the original request still owns the batch.
        work = registry._retained[session.session_id]
        pending = running(work)
        async with asyncio.timeout(10):
            await agent.run("Continue while pending.", session=session)
        assert registry._retained[session.session_id] is work
        saved = deepcopy(session.to_dict())
        release.set()
        await pending
        assert session.to_dict() == saved
        session = AgentSession.from_dict(saved)
        await agent.run("Apply the late answer.", session=session)
        assert not registry._retained
        with registry.activate(session) as stack:
            assert isinstance(
                stack.strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
            )
            assert stack.strategy.records_merged == 1
        assert len(summarizer.requests) == 1


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("ending", ["done", "tool_error", "model_error", "cancel"])
@pytest.mark.parametrize("parallel", [1, 3])
async def test_agent_failure_or_cancellation_cleans_up_work(stream, ending, parallel):
    entered, tool_entered, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()
    started_count = cancelled_count = 0

    class Waiting(_Summarizer):
        async def get_response(self, messages, **kwargs):
            nonlocal started_count, cancelled_count
            started_count += 1
            if started_count == parallel:
                entered.set()
            try:
                await asyncio.Future()
            finally:
                cancelled_count += 1
                cancelled.set()

    def build():
        stack = build_stack(Waiting(), budget=100_000)
        assert isinstance(
            stack.strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
        )
        stack.strategy.record_budget_share = 0.001
        if parallel > 1:
            stack.strategy.user_turns.summary_options = {"max_tokens": 1_200}
            stack.strategy.user_turns.summary_limiter = SummaryRequestLimiter(
                10_000_000, max_parallel_summary_requests=parallel
            )
        return stack

    registry = SessionCompactionRegistry(build)
    session = AgentSession()
    session.state["in_memory"] = {"messages": _history(18 if parallel > 1 else 4)}

    @tool
    async def lookup() -> str:
        """Look up one fact."""
        await asyncio.wait_for(entered.wait(), 2)
        tool_entered.set()
        if ending == "cancel":
            await asyncio.Future()
        if ending == "tool_error":
            raise ValueError("tool unavailable")
        return "lookup complete"

    class FailingModel(ToolModel):
        def _inner_get_response(self, **kwargs):
            if self.prompts and ending == "model_error":
                raise ValueError("model unavailable")
            return super()._inner_get_response(**kwargs)

    agent = background_harness(registry, FailingModel(), lookup)
    result = agent.run("Continue.", session=session, stream=stream)
    task = asyncio.ensure_future(
        result.get_final_response() if isinstance(result, ResponseStream) else result
    )
    if ending == "cancel":
        await asyncio.wait_for(tool_entered.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    elif ending == "model_error":
        with pytest.raises(ValueError, match="model unavailable"):
            await asyncio.wait_for(task, 10)
    else:
        await asyncio.wait_for(task, 10)
        # The framework delivers a handled tool error as a normal completed run.
        assert not cancelled.is_set()
        pending = running(registry._retained[session.session_id])
        registry.release(session.session_id)
        await asyncio.gather(pending, return_exceptions=True)
    assert cancelled.is_set()
    assert started_count == cancelled_count == parallel
    assert not registry._merge_work
    with registry.activate(session) as stack:
        assert isinstance(
            stack.strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
        )
        assert not stack.strategy._kept_records
        assert stack.strategy._background is None


@pytest.mark.parametrize("change", ["evict", "reset", "replace"])
async def test_cached_worker_is_discarded_when_its_session_or_stack_changes(change):
    entered = asyncio.Event()

    class Waiting(_Summarizer):
        async def get_response(self, messages, **kwargs):
            entered.set()
            # A provider can still return an answer after its worker loses the session.
            with suppress(asyncio.CancelledError):
                await asyncio.Future()
            return await super().get_response(messages, **kwargs)

    def build():
        stack = build_stack(Waiting(), budget=100_000)
        assert isinstance(
            stack.strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
        )
        stack.strategy.record_budget_share = 0.001
        return stack

    registry = SessionCompactionRegistry(build, max_cached_sessions=1)
    session = AgentSession()
    session.state["in_memory"] = {"messages": _history(4)}

    @tool
    async def lookup() -> str:
        """Look up one fact."""
        await asyncio.wait_for(entered.wait(), 2)
        return "lookup complete"

    await background_harness(registry, ToolModel(), lookup).run("Continue.", session=session)
    work = registry._retained[session.session_id]
    pending = running(work)
    if change == "reset":
        del session.state[registry.state_key]
    elif change == "replace":
        session.state[registry.state_key]["strategy"]["refused_merges"] = [
            {"transcript": "different", "source_count": 2}
        ]
    with registry.activate(AgentSession() if change == "evict" else session):
        pass
    await asyncio.wait_for(asyncio.gather(pending, return_exceptions=True), 2)
    assert not registry._retained
    assert not work._ready


@pytest.mark.parametrize("ending", ["timeout", "provider_error"])
async def test_retained_parallel_wave_keeps_its_answer_when_a_sibling_fails(ending):
    entered, answered, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    requests = 0

    class Waiting(_Summarizer):
        async def get_response(self, messages, **kwargs):
            nonlocal requests
            requests += 1
            if "VAL-000-0" in messages[-1].text and not entered.is_set():
                entered.set()
                # Exercise a provider that returns its answer even after timeout cancellation.
                with suppress(asyncio.CancelledError):
                    await release.wait()
                if ending == "provider_error":
                    raise RuntimeError("summary unavailable")
            response = await super().get_response(messages, **kwargs)
            answered.set()
            return response

    model = Waiting()
    strategy, work, _ = await prepared(model)
    strategy.record_merge_max_records = 2
    strategy.user_turns.summary_timeout_seconds = 0.02 if ending == "timeout" else 5
    strategy.user_turns.summary_options = {"max_tokens": 1_200}
    strategy.user_turns.retry_without_summary_options = False
    strategy.user_turns.summary_limiter = SummaryRequestLimiter(
        10_000_000, max_parallel_summary_requests=2
    )
    messages = _history(12)
    await strategy(messages)
    await work.start(tool_reply())
    async with asyncio.timeout(5):
        await entered.wait()
        await answered.wait()
        assert work.retain()
        if ending == "provider_error":
            release.set()
        await running(work)
    work.bind(strategy, None)
    assert await work.apply_ready(messages)
    assert strategy.records_merged == 1
    assert requests == 2
    assert len(strategy.session_state().get("timed_out_merges", [])) == int(ending == "timeout")
    await work.close()
    if ending == "timeout":
        before = len(model.merges)
        await strategy._merge_records(messages)
        retried = model.merges[before:]
        assert retried
        assert all("VAL-000-0" not in body for body in retried)


@pytest.mark.parametrize("parallel", [1, 3])
async def test_early_stream_close_cancels_pending_merge(parallel):
    entered, cancelled = asyncio.Event(), asyncio.Event()
    started_count = cancelled_count = 0

    class Waiting(_Summarizer):
        async def get_response(self, messages, **kwargs):
            nonlocal started_count, cancelled_count
            started_count += 1
            if started_count == parallel:
                entered.set()
            try:
                await asyncio.Future()
            finally:
                cancelled_count += 1
                cancelled.set()

    def build():
        stack = build_stack(Waiting(), budget=100_000)
        assert isinstance(
            stack.strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
        )
        stack.strategy.record_budget_share = 0.001
        if parallel > 1:
            stack.strategy.user_turns.summary_options = {"max_tokens": 1_200}
            stack.strategy.user_turns.summary_limiter = SummaryRequestLimiter(
                10_000_000, max_parallel_summary_requests=parallel
            )
        return stack

    registry = SessionCompactionRegistry(build)
    session = AgentSession()
    session.state["in_memory"] = {"messages": _history(18 if parallel > 1 else 4)}

    @tool
    async def lookup() -> str:
        """Look up one fact."""
        await asyncio.wait_for(entered.wait(), 2)
        return "lookup complete"

    model = ToolModel()
    agent = background_harness(registry, model, lookup)
    async with asyncio.timeout(10):
        async with agent.run("Continue.", session=session, stream=True) as response:
            async for update in response:
                if any(c.type == "function_result" for c in update.contents):
                    break
    assert len(model.prompts) == 1
    assert cancelled.is_set()
    assert started_count == cancelled_count == parallel
    assert not registry._merge_work


@pytest.mark.parametrize("change", ["reset", "state", "stack"])
@pytest.mark.parametrize("complete", [False, True])
async def test_authoritative_state_or_stack_changes_discard_background_work(change, complete):
    entered, release = asyncio.Event(), asyncio.Event()

    class Waiting(_Summarizer):
        async def get_response(self, messages, **kwargs):
            entered.set()
            await release.wait()
            return await super().get_response(messages, **kwargs)

    model = Waiting()

    def build():
        stack = build_stack(model, budget=100_000)
        assert isinstance(
            stack.strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
        )
        stack.strategy.record_budget_share = 0.001
        return stack

    registry = SessionCompactionRegistry(build)
    session = AgentSession()
    work = _RecordMergeWork()
    registry._merge_work[session.session_id] = session, work
    messages = _history(4)
    with registry.activate(session) as first:
        await first.strategy(messages)
    await work.start(tool_reply())
    await entered.wait()
    if complete:
        release.set()
        await running(work)
    if change == "reset":
        session.state.pop(registry.state_key)
    elif change == "state":
        session.state[registry.state_key]["strategy"]["refused_merges"] = [
            {"transcript": "different", "source_count": 2}
        ]
    else:
        registry._cache.clear()
    with registry.activate(session) as stack:
        assert isinstance(
            stack.strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
        )
        await stack.strategy(messages)
        assert stack.strategy.records_merged == 0
        assert not stack.strategy._kept_records
    await work.close()
    assert not work._ready
    assert not work._tasks


async def test_background_deadline_keeps_search_and_unfinished_sibling_across_restore(monkeypatch):
    now = 0.0
    monkeypatch.setattr(composed_module, "monotonic", lambda: now)

    class Late(_Summarizer):
        async def get_response(self, messages, **kwargs):
            nonlocal now
            answer = await super().get_response(messages, **kwargs)
            if len(self.requests) == 2:
                now = 31.0
            return answer

    model = Late(
        merge=lambda body: (
            _VALUE.findall(body)[0]
            if _batch_size(body) > 2
            else " ".join(sorted(set(_VALUE.findall(body))))
        )
    )
    strategy, work, messages = await prepared(model)
    await work.start(tool_reply())
    await running(work)
    assert work._worker is not None
    worker_state = work._worker.session_state()
    assert await strategy(messages)
    assert strategy.records_merged == 1
    state = deepcopy(strategy.session_state())
    assert state["pending_merges"] == worker_state["pending_merges"]
    assert state["pending_merges"]
    assert state["searched_records"] == worker_state["searched_records"]
    assert state["search_prompt"] == worker_state["search_prompt"]
    await work.close()

    restored = _strategy(model, budget=100_000, share=0.001, cap=None)
    restored.restore_session_state(state)
    resumed = _RecordMergeWork()
    resumed.bind(restored, None)
    await restored(messages)
    await resumed.start(tool_reply())
    await running(resumed)
    assert await restored(messages)
    assert restored.records_merged == 1
    assert [_batch_size(body) for body in model.merges] == [4, 2, 2]
    assert _sent_values(messages) == {v for i in range(4) for v in _values(i)}
    await resumed.close()


@pytest.mark.parametrize("batch_fits", [False, True])
@pytest.mark.parametrize("share", [None, 0.001])
async def test_background_batch_search_yields_to_the_next_pass(batch_fits, share):
    entered = asyncio.Event()
    # The worker counts tokens on a worker thread, where an asyncio.Event may not be set.
    loop = asyncio.get_running_loop()

    class BatchTokenizer(CharacterEstimatorTokenizer):
        probes = 0

        def count_tokens(self, text):
            if '"role": "user"' in text and '"text": "1. ' in text and "\\n2. " in text:
                self.probes += 1
                if self.probes == 3:
                    loop.call_soon_threadsafe(entered.set)
                return 100 if batch_fits else 100_000
            return super().count_tokens(text)

    tokenizer = BatchTokenizer()
    model = _Summarizer()
    strategy = _strategy(model, budget=100_000, share=share, cap=None, tokenizer=tokenizer)
    requests: list[str] = []

    def observe(phase: str, event: str, counts: object) -> None:
        if event == "request_prepared":
            requests.append(phase)

    with observe_record_merges(observe):
        work = _RecordMergeWork()
        work.bind(strategy, None)
        messages = _history(30)
        await strategy(messages)
        if share is None:
            work.remember(messages, 50)
        try:
            await work.start(tool_reply())
            worker = running(work)
            await asyncio.wait_for(entered.wait(), 2)
            # The search runs beside the pass on its own state: the pass is not held up waiting for
            # it, and leaves the merging to it.
            await asyncio.wait_for(strategy(messages), 2)
            await asyncio.wait_for(worker, 2)
        finally:
            await work.close()
    assert set(requests) <= {"background"}
    assert len(model.requests) == len(requests)


async def merging_two(oldest=0, *, written=True, count=4, share=0.008, parallel=1):
    """A worker waiting on its merge of records ``oldest`` and the next."""
    entered, release = asyncio.Event(), asyncio.Event()

    class Waiting(_Summarizer):
        async def get_response(self, messages, **kwargs):
            if not entered.is_set() and _values(oldest)[0] in messages[-1].text:
                entered.set()
                await release.wait()
            return await super().get_response(messages, **kwargs)

    model = Waiting()
    model.rewrite = model.merge
    if oldest:
        # Refused, so the worker goes on to the next batch.
        model.merge = lambda body: model.rewrite(body) if _values(oldest)[0] in body else "Lossy."
    messages = _history(count)
    if written:
        await _strategy(_Summarizer(), budget=_size(messages) - 50, share=None)(messages)
    strategy = _strategy(model, budget=100_000, share=share, cap=None)
    if parallel > 1:
        strategy.user_turns.summary_options = {"max_tokens": 1_200}
        strategy.user_turns.summary_limiter = SummaryRequestLimiter(
            10_000_000, max_parallel_summary_requests=parallel
        )
    strategy.harder_attempts = 1
    strategy.record_merge_max_records = 2
    work = _RecordMergeWork()
    work.bind(strategy, None)
    await strategy(messages)
    await work.start(tool_reply())
    await asyncio.wait_for(entered.wait(), 2)
    return strategy, work, messages, model, release


async def test_a_background_merge_survives_a_lossless_reshape(caplog):
    strategy, work, messages, model, release = await merging_two(
        written=False, count=2, share=0.001
    )
    token = strategy._request_budget.set(_size(messages) - 50)
    try:
        await strategy(messages)
        assert strategy.records_reshaped == 2
        assert len(work.held_records(messages)) == 2
        release.set()
        await running(work)
        with caplog.at_level(logging.INFO, logger="maf_compaction._composed"):
            assert await work.apply_ready(messages)
        assert strategy.records_merged == len(model.requests) == 1
        assert _sent_values(messages) == {*_values(0), *_values(1)}
        assert "sources_edited" not in caplog.text
    finally:
        strategy._request_budget.reset(token)
        await work.close()


async def test_an_edit_after_a_reshape_still_invalidates_a_background_merge():
    strategy, work, messages, _, release = await merging_two(written=False, count=2, share=0.001)
    try:
        assert strategy._reshape_records(messages)
        first = consolidatable_record_groups(messages)[0]
        record = messages[first["end_index"]]
        record.contents = [Content.from_text(record.text + " changed")]
        release.set()
        await running(work)
        assert not work.held_records(messages)
        assert not await work.apply_ready(messages)
        assert strategy.records_merged == 0
    finally:
        await work.close()


@pytest.mark.parametrize(
    ("written", "parallel", "in_flight"),
    [(True, 1, False), (False, 1, False), (True, 2, False), (True, 1, True)],
)
async def test_worker_skips_rewritten_records_and_keeps_merging(
    written, parallel, in_flight, caplog
):
    # Keep a further pair beyond the rewritten one, in the same wave with parallel requests.
    count = 2 * parallel + 4
    strategy, work, messages, model, release = await merging_two(
        written=written, count=count, share=0.001, parallel=parallel
    )
    budget = _size(messages) - 50
    if not written:
        reshaped = deepcopy(messages)
        await _strategy(_Summarizer(), budget=budget, share=None)(reshaped)
        budget = _size(reshaped) - 50
    token = strategy._request_budget.set(budget)
    try:
        if in_flight:
            respond = model.get_response

            async def finish_worker(request, **kwargs):
                if _base_prompt(request[0].text) != strategy.merge_prompt:
                    release.set()
                    await running(work)
                return await respond(request, **kwargs)

            setattr(model, "get_response", finish_worker)
        await strategy(messages)
        (rewrite,) = [b for p, b in model.requests if _base_prompt(p) != strategy.merge_prompt]
        rewritten = {*_values(2 * parallel), *_values(2 * parallel + 1)}
        assert set(_VALUE.findall(rewrite)) == rewritten
        release.set()
        await running(work)
        with caplog.at_level(logging.INFO, logger="maf_compaction._composed"):
            assert await work.apply_ready(messages)
        assert not rewritten.intersection(_VALUE.findall(" ".join(model.merges)))
        assert strategy.records_merged == len(model.merges) == parallel + 1
        assert _sent_values(messages) == {v for i in range(count) for v in _values(i)}
        assert "sources_edited" not in caplog.text
    finally:
        strategy._request_budget.reset(token)
        await work.close()


async def test_a_worker_claim_during_rewrite_selection_moves_the_rewrite_to_the_next_pair():
    strategy, work, messages, model, _ = await merging_two(count=6, share=0.001)
    worker = work._worker
    assert worker is not None and worker._record_batch_asked is not None
    ask = worker._record_batch_asked
    select = strategy._bounded_records
    claimed = False

    def select_then_claim(*args, **kwargs):
        nonlocal claimed
        groups, bodies = select(*args, **kwargs)
        if not claimed:
            claimed = True
            keys = tuple(key for group in groups if (key := source_lineage(messages, [group])))
            assert len(keys) == 2
            assert ask(keys)
        return groups, bodies

    strategy._bounded_records = select_then_claim
    try:
        assert await strategy._rewrite_records(messages, composed_module._ChainStart.take(messages))
        (rewrite,) = [b for p, b in model.requests if _base_prompt(p) != strategy.merge_prompt]
        assert set(_VALUE.findall(rewrite)) == {*_values(4), *_values(5)}
    finally:
        await work.close()


async def test_a_cancelled_workers_rewrites_do_not_follow_the_next_snapshot():
    strategy, work, messages, model, _ = await merging_two(share=0.001)
    original = deepcopy(messages)
    try:
        assert await strategy._rewrite_records(messages, composed_module._ChainStart.take(messages))
        # A fresh strategy has no accepted rewrite to replay onto the original list.
        strategy = _strategy(model, budget=100_000, share=0.001, cap=None)
        strategy.record_merge_max_records = 2
        work.bind(strategy, None)
        await strategy(original)
        await work.start(tool_reply())
        await running(work)
        assert await work.apply_ready(original)
        assert strategy.records_merged == len(model.merges) == 2
    finally:
        await work.close()


async def test_a_worker_can_merge_a_record_after_the_foreground_refuses_its_rewrite():
    strategy, work, messages, model, release = await merging_two(share=0.001)
    model.rewrite = lambda body: "Lossy."
    try:
        start = composed_module._ChainStart.take(messages)
        assert not await strategy._rewrite_records(messages, start)
        assert strategy.record_rewrites_rejected == 1
        release.set()
        await running(work)
        assert await work.apply_ready(messages)
        assert strategy.records_merged == len(model.merges) == 2
    finally:
        await work.close()


async def test_an_answer_ready_before_the_rewrites_is_applied_instead_of_them():
    strategy, work, messages, model, release = await merging_two()
    fold = strategy._merge_user_summaries

    async def published(messages):
        release.set()
        while not work._ready:
            await asyncio.sleep(0)
        return await fold(messages)

    strategy._merge_user_summaries = published
    token = strategy._request_budget.set(_size(messages) - 50)
    try:
        await asyncio.wait_for(strategy(messages), 5)
    finally:
        strategy._request_budget.reset(token)
        await work.close()
    assert not [b for p, b in model.requests if _base_prompt(p) != strategy.merge_prompt]
    assert strategy.records_merged == 1
    assert _sent_values(messages) == {v for i in range(4) for v in _values(i)}


async def test_an_over_budget_rewrite_leaves_out_the_records_a_worker_is_merging():
    """A rewrite of a record the worker merges makes its paid-for answer unusable (#3618)."""
    events = []
    with observe_record_merges(lambda phase, event, details: events.append((event, details))):
        strategy, work, messages, model, release = await merging_two()
        worker = running(work)
        token = strategy._request_budget.set(_size(messages) - 50)
        try:
            await asyncio.wait_for(strategy(messages), 5)
        finally:
            strategy._request_budget.reset(token)
        (rewritten,) = [b for p, b in model.requests if _base_prompt(p) != strategy.merge_prompt]
        assert set(_VALUE.findall(rewritten)) == {*_values(2), *_values(3)}
        release.set()
        await worker
        assert await work.apply_ready(messages)
        await work.close()
    assert not [d for _, d in events if d.get("reason") == "sources_edited"]
    assert strategy.records_merged == 1
    assert _sent_values(messages) == {v for i in range(4) for v in _values(i)}


async def test_a_pass_only_a_held_record_can_bring_into_budget_rewrites_it():
    """The worker's answer is given up before the pass drops a record or refuses the call."""
    strategy, work, messages, model, _ = await merging_two()
    # Rewriting the two free records alone does not reach this budget.
    token = strategy._request_budget.set(_size(messages) // 2)
    try:
        await asyncio.wait_for(strategy(messages), 5)
    finally:
        strategy._request_budget.reset(token)
        await work.close()
    rewritten = [b for p, b in model.requests if _base_prompt(p) != strategy.merge_prompt]
    assert set(_VALUE.findall(rewritten[0])) == {*_values(2), *_values(3)}
    assert {*_values(0), *_values(1)} <= set(_VALUE.findall(" ".join(rewritten[1:])))
    assert _sent_values(messages) == {v for i in range(4) for v in _values(i)}


@pytest.mark.parametrize("before", ["free", "held"])
async def test_the_last_rewrite_reaches_a_held_batch_behind_a_refused_one(before):
    """Refused records ahead of a held batch, held or not, must not keep it from being tried."""
    strategy, work, messages, model, _ = await merging_two(oldest=2)
    assert len(work._merging) == 2
    if before == "free":
        del work._merging[0]
    keep = model.rewrite
    model.rewrite = lambda body: "Lossy." if _values(0)[0] in body else keep(body)
    token = strategy._request_budget.set(_size(messages) - 50)
    try:
        await asyncio.wait_for(strategy(messages), 5)
    finally:
        strategy._request_budget.reset(token)
        await work.close()
    rewritten = [b for p, b in model.requests if _base_prompt(p) != strategy.merge_prompt]
    assert [set(_VALUE.findall(body)) for body in rewritten] == [
        {*_values(0), *_values(1)},
        {*_values(2), *_values(3)},
    ]
    assert _sent_values(messages) == {v for i in range(4) for v in _values(i)}


async def test_records_a_worker_refuses_during_the_pass_are_still_rewritten():
    """Left out while the worker held them, they are not lost to the pass when it lets them go."""
    strategy, work, messages, model, release = await merging_two()
    model.merge = lambda body: "Lossy."
    worker, fall_back = running(work), strategy._fall_back

    async def refused(messages, start):
        release.set()
        await worker
        assert not work.held_records(messages)
        return await fall_back(messages, start)

    strategy._fall_back = refused
    token = strategy._request_budget.set(_size(messages) // 2)
    try:
        await asyncio.wait_for(strategy(messages), 5)
    finally:
        strategy._request_budget.reset(token)
        await work.close()
    assert worker.done()
    assert _sent_values(messages) == {v for i in range(4) for v in _values(i)}


@pytest.mark.parametrize("gated", [False, True])
async def test_the_last_rewrite_tries_an_attempt_whose_prompt_fits(gated):
    """A first prompt over the request limit does not rule out a second that fits."""
    strategy, work, messages, model, _ = await merging_two()
    strategy._skip_unfittable, strategy._best_record_shrink = gated, 0.9
    strategy.chain_seconds = None
    strategy.harder_attempts = 2
    strategy.record_request_input_tokens = 2_000
    prompt = strategy.rewrite_prompt
    strategy.rewrite_prompt = lambda attempt: "Long. " * 4_000 if attempt == 1 else prompt(attempt)
    token = strategy._request_budget.set(_size(messages) // 2)
    try:
        await asyncio.wait_for(strategy(messages), 5)
    finally:
        strategy._request_budget.reset(token)
        await work.close()
    assert _sent_values(messages) == {v for i in range(4) for v in _values(i)}


async def test_the_last_rewrite_reaches_a_record_only_a_refused_attempt_covered():
    """Attempt one takes both held records and is refused; attempt two fits one at a time."""
    strategy, work, messages, model, _ = await merging_two()
    strategy.harder_attempts = 2
    prompts = [strategy.rewrite_prompt(1), strategy.rewrite_prompt(2) + " Long." * 1_000]
    strategy.rewrite_prompt = lambda attempt: prompts[attempt - 1]
    bodies = record_bodies(messages, consolidatable_record_groups(messages)[:2])
    pair = composed_module._numbered_records(bodies)
    strategy.record_request_input_tokens = (
        summary_input_tokens(prompts[1], pair, tokenizer=TOKENIZER) - 1
    )
    keep = model.rewrite
    model.rewrite = lambda body: (
        "Lossy." if {_values(0)[0], _values(1)[0]} <= set(_VALUE.findall(body)) else keep(body)
    )
    # Reached only once records 0 and 1 are both rewritten.
    token = strategy._request_budget.set(_size(messages) // 3)
    try:
        await asyncio.wait_for(strategy(messages), 5)
    finally:
        strategy._request_budget.reset(token)
        await work.close()
    rewritten = [
        set(_VALUE.findall(body))
        for prompt, body in model.requests
        if _base_prompt(prompt) != strategy.merge_prompt
    ]
    assert set(_values(0)) in rewritten
    assert any(set(_values(1)) <= r and not r & set(_values(0)) for r in rewritten)
    assert _sent_values(messages) == {v for i in range(4) for v in _values(i)}


@pytest.mark.parametrize("first_answer", ["Lossy.", None])
async def test_the_last_rewrite_stops_when_the_summarizer_fails_after_a_refusal(first_answer):
    """Neither a refusal nor an accepted attempt before the failure hides it."""
    strategy, work, messages, model, _ = await merging_two(oldest=2)
    strategy.harder_attempts = 2
    keep, asked = model.rewrite, []

    def rewrite(body):
        asked.append(body)
        if len(asked) == 1:
            return first_answer or keep(body)
        raise RuntimeError("summarizer down")

    model.rewrite = rewrite
    token = strategy._request_budget.set(_size(messages) // 4)
    try:
        with pytest.raises(CompactionBudgetExceeded):
            await asyncio.wait_for(strategy(messages), 5)
    finally:
        strategy._request_budget.reset(token)
        await work.close()
    assert len(asked) == 2


async def test_a_deadline_spent_on_the_last_rewrite_is_reported():
    events = []
    with observe_record_merges(lambda phase, event, details: events.append(event)):
        strategy, work, messages, model, _ = await merging_two()
        strategy.harder_attempts = 2
        strategy.chain_seconds = 60
        check, spent = strategy._check_chain_deadline, []

        def refuse(body):
            if _values(0)[0] in body:
                spent.append(True)
            return "Lossy."

        def deadline():
            if spent:
                raise composed_module._ChainTimeSpent
            check()

        model.rewrite = refuse
        strategy._check_chain_deadline = deadline
        token = strategy._request_budget.set(_size(messages) // 2)
        try:
            with pytest.raises(CompactionBudgetExceeded):
                await asyncio.wait_for(strategy(messages), 5)
        finally:
            strategy._request_budget.reset(token)
            await work.close()
    assert spent
    assert strategy.chain_timeouts == 1
    assert events.count("deadline") == 1


async def test_a_worker_that_finishes_during_the_lookup_still_holds_its_records():
    strategy, work, messages, _, _ = await merging_two()
    held = work.held_records(messages)
    assert len(held) == 2
    task, finished = work._task, []

    class Finishing(list):
        """Read as empty just before the worker publishes its answer and ends."""

        def __iter__(self):
            finished.append(True)
            return super().__iter__()

    work._task = cast("asyncio.Task[None]", SimpleNamespace(done=lambda: bool(finished)))
    work._ready = Finishing()
    try:
        assert work.held_records(messages) == held
        assert finished
    finally:
        work._task, work._ready = task, []
        await work.close()


async def test_pending_background_work_does_not_bypass_the_sending_budget():
    entered = asyncio.Event()

    class Waiting(_Summarizer):
        async def get_response(self, messages, **kwargs):
            entered.set()
            await asyncio.Future()

    strategy, work, messages = await prepared(Waiting())
    await work.start(tool_reply())
    await entered.wait()
    token = strategy._request_budget.set(50)
    try:
        with pytest.raises(CompactionBudgetExceeded):
            await asyncio.wait_for(strategy(messages), 2)
        assert not running(work).done()
    finally:
        strategy._request_budget.reset(token)
        await work.close()


async def test_background_option_retirement_is_reused_by_later_requests():
    options = []

    class RejectingOptions(_Summarizer):
        async def get_response(self, messages, **kwargs):
            options.append(kwargs["options"])
            if kwargs["options"]:
                raise ValueError("Unsupported option")
            return await super().get_response(messages, **kwargs)

    strategy, work, messages = await prepared(RejectingOptions())
    strategy.user_turns.summary_options = {"reasoning_effort": "minimal"}
    strategy.user_turns.retry_without_summary_options = True
    await work.start(tool_reply())
    await running(work)
    assert await strategy(messages)
    assert strategy.user_turns._summary_options_disabled
    await strategy._ask(prompt=strategy.merge_prompt, transcript="1. VAL-001-0")
    assert options == [{"reasoning_effort": "minimal"}, {}, {}]
    await work.close()
