"""#3362: a ready background merge waits while the provider's prompt cache is still warm."""

import asyncio
import json
from copy import deepcopy

import pytest
from agent_framework import AgentSession, tool
from test_background_answers_kept import CAP, RECORDS, RUNS, _LoopModel
from test_background_record_merges import (
    OVER_BUDGET,
    background_harness,
    prepared,
    running,
    tool_reply,
)
from test_record_budget import _history, _size, _strategy, _Summarizer, _tool_group
from test_session import build_stack
from test_summarizer_records import _GROUPS, _SPLIT_INPUT, _record_of, _stopped, _written
from test_summarizer_records import _history as _write_history

from maf_compaction import (
    CompactionBudgetExceeded,
    SessionCompactionRegistry,
    ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
    observe_record_merges,
)
from maf_compaction._composed import ListEdit, _RecordMergeWork
from maf_compaction._session import LAST_CALL_AT_STATE, CompactionStack
from maf_compaction._summarizer_records import PreparedWrite

pytestmark = pytest.mark.anyio

CACHE_SECONDS = 300.0
NOW = 1_000_000.0


def composed(
    stack: CompactionStack,
) -> ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy:
    strategy = stack.strategy
    assert isinstance(strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy)
    return strategy


async def ready(
    monkeypatch, *, last_call_ago: float | None, cache_seconds: float | None = CACHE_SECONDS
):
    """A strategy whose worker has one answer ready, the clock at ``NOW``."""
    monkeypatch.setattr("maf_compaction._composed.time", lambda: NOW)
    strategy, work, messages = await prepared()
    strategy.merge_cache_seconds = cache_seconds
    strategy.last_call_at = None if last_call_ago is None else NOW - last_call_ago
    await work.start(tool_reply())
    await running(work)
    assert work.merges_ready(), "the premise: one answer is ready"
    return strategy, work, messages


async def test_a_ready_merge_waits_while_the_cache_is_warm(monkeypatch):
    strategy, work, messages = await ready(monkeypatch, last_call_ago=CACHE_SECONDS - 1)
    try:
        await strategy(messages)
        assert strategy.records_merged == 0
        assert work.merges_ready(), "the answer is kept for a later pass"
        assert strategy._merge_event_counts["ready_deferred[warm_cache]"] == 1
    finally:
        await work.close()


async def test_a_ready_merge_is_applied_once_the_cache_has_lapsed(monkeypatch):
    strategy, work, messages = await ready(monkeypatch, last_call_ago=CACHE_SECONDS - 1)
    try:
        await strategy(messages)
        assert strategy.records_merged == 0, "the premise: it waited"
        strategy.last_call_at = NOW - CACHE_SECONDS
        await strategy(messages)
        assert strategy.records_merged == 1
        assert not work.merges_ready()
        assert strategy._merge_event_counts["ready_applied[cold_cache]"] == 1
    finally:
        await work.close()


async def test_a_ready_merge_is_applied_when_no_call_was_made_yet(monkeypatch):
    strategy, work, messages = await ready(monkeypatch, last_call_ago=None)
    try:
        await strategy(messages)
        assert strategy.records_merged == 1
        assert strategy._merge_event_counts["ready_applied[no_call]"] == 1, (
            "a wiring that never records a call is told apart from a lapsed cache"
        )
    finally:
        await work.close()


async def test_a_ready_merge_is_applied_on_a_pass_over_the_budget(monkeypatch):
    strategy, work, messages = await ready(monkeypatch, last_call_ago=1)
    try:
        assert await strategy._apply_ready_merges(messages, over=True)
        assert strategy.records_merged == 1
        assert strategy._merge_event_counts["ready_applied[over_budget]"] == 1
    finally:
        await work.close()


async def test_without_a_cache_lifetime_a_ready_merge_is_applied_as_before(monkeypatch):
    strategy, work, messages = await ready(monkeypatch, last_call_ago=1, cache_seconds=None)
    try:
        await strategy(messages)
        assert strategy.records_merged == 1
        assert not any(key.startswith("ready_") for key in strategy._merge_event_counts)
    finally:
        await work.close()


async def test_a_finished_worker_with_nothing_to_merge_retires_while_the_cache_is_warm(
    monkeypatch,
):
    monkeypatch.setattr("maf_compaction._composed.time", lambda: NOW)
    strategy = _strategy(_Summarizer(), budget=100_000, share=None, cap=None)
    strategy.merge_cache_seconds = CACHE_SECONDS
    strategy.last_call_at = NOW - 1
    work = _RecordMergeWork()
    work.bind(strategy, None)
    messages = _history(4)
    try:
        await strategy(messages)
        await work.start(tool_reply())
        await running(work)
        assert not work._ready, "the premise: the worker found nothing to merge"
        await strategy(messages)
        assert work._task is None, "an empty finished worker does not hold off the next one"
        assert not any(key.startswith("ready_") for key in strategy._merge_event_counts)
        await work.start(tool_reply())
        assert strategy._merge_event_counts["worker_started"] == 2
    finally:
        await work.close()


async def _prepared_writes() -> tuple[
    ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy, _RecordMergeWork, list
]:
    """A worker that finished with record writes ready for the next call's prompt."""
    messages = _write_history()
    strategy = _stopped(_Summarizer(rewrite=_record_of), budget=_size(messages) + 60)
    strategy.user_turns.max_summary_input_tokens = _SPLIT_INPUT
    work = _RecordMergeWork()
    work.bind(strategy, None)
    call, result = _tool_group(_GROUPS)
    await strategy(messages)
    await work.start([call])
    await running(work)
    assert any(isinstance(item, PreparedWrite) for item in work._ready), "the premise"
    return strategy, work, [*deepcopy(messages), call, result]


async def test_a_prepared_record_write_waits_while_the_cache_is_warm(monkeypatch):
    monkeypatch.setattr("maf_compaction._composed.time", lambda: NOW)
    strategy, work, outgoing = await _prepared_writes()
    try:
        strategy.merge_cache_seconds = CACHE_SECONDS
        strategy.last_call_at = NOW - 1
        writes = list(work._ready)
        before = [message.to_dict() for message in outgoing]
        assert not await strategy._apply_ready_merges(outgoing, over=False)
        assert [message.to_dict() for message in outgoing] == before
        assert strategy.records_written == 0
        assert work._ready == writes, "the writes wait for the cache to lapse"
        assert strategy._merge_event_counts["write_deferred[warm_cache]"] == len(writes)
    finally:
        await work.close()


@pytest.mark.parametrize(
    ("last_call_ago", "over", "reason"),
    [(CACHE_SECONDS, False, "cold_cache"), (1, True, "over_budget"), (None, False, "no_call")],
)
async def test_a_held_record_write_is_applied_once_the_cache_lapses_or_the_room_is_needed(
    monkeypatch, last_call_ago, over, reason
):
    monkeypatch.setattr("maf_compaction._composed.time", lambda: NOW)
    strategy, work, outgoing = await _prepared_writes()
    try:
        strategy.merge_cache_seconds = CACHE_SECONDS
        strategy.last_call_at = NOW - 1
        writes = len(work._ready)
        assert not await strategy._apply_ready_merges(outgoing, over=False), "the premise"
        strategy.last_call_at = None if last_call_ago is None else NOW - last_call_ago
        assert await strategy._apply_ready_merges(outgoing, over=over)
        assert strategy.records_written == len(_written(outgoing)) > 0
        assert not work._ready
        assert strategy._merge_event_counts[f"write_applied[{reason}]"] == writes
    finally:
        await work.close()


async def test_a_write_published_while_the_pass_drains_is_counted(monkeypatch):
    monkeypatch.setattr("maf_compaction._composed.time", lambda: NOW)
    strategy, work, outgoing = await _prepared_writes()
    try:
        strategy.merge_cache_seconds = CACHE_SECONDS
        strategy.last_call_at = NOW - CACHE_SECONDS
        writes = list(work._ready)
        original = strategy._apply_record_answers
        drained: list[int] = []

        async def publishing(messages, prepared):
            if not drained:
                work._ready.append(writes[0])
            drained.append(len(prepared))
            return await original(messages, prepared)

        monkeypatch.setattr(strategy, "_apply_record_answers", publishing)
        assert await strategy._apply_ready_merges(outgoing, over=False)
        assert drained == [len(writes), 1], "the premise: the last drain took the late write"
        assert strategy._merge_event_counts["write_applied[cold_cache]"] == len(writes) + 1
    finally:
        await work.close()


async def test_a_merge_published_while_writes_drain_is_counted_applied(monkeypatch):
    _, other, _ = await _prepared_writes()
    writes = [item for item in other._ready if isinstance(item, PreparedWrite)]
    await other.close()
    strategy, work, messages = await ready(monkeypatch, last_call_ago=CACHE_SECONDS)
    try:
        merges, work._ready[:] = list(work._ready), writes
        assert not work.merges_ready(), "the premise: only writes are ready when the pass starts"
        applied: list[object] = []

        async def record(_messages, prepared):
            if not applied:
                work._ready.extend(merges)
            applied.extend(prepared)
            return bool(prepared)

        monkeypatch.setattr(strategy, "_apply_record_answers", record)
        assert await strategy._apply_ready_merges(messages, over=False)
        assert applied == [*writes, *merges]
        assert strategy._merge_event_counts["ready_applied[cold_cache]"] == 1
        assert strategy._merge_event_counts["write_applied[cold_cache]"] == len(writes)
    finally:
        await work.close()


async def test_without_a_cache_lifetime_a_prepared_write_is_applied_as_before(monkeypatch):
    monkeypatch.setattr("maf_compaction._composed.time", lambda: NOW)
    strategy, work, outgoing = await _prepared_writes()
    try:
        strategy.last_call_at = NOW - 1
        assert await strategy._apply_ready_merges(outgoing, over=False)
        assert strategy.records_written == len(_written(outgoing)) > 0
        assert not work._ready
        assert not any(key.startswith("write_") for key in strategy._merge_event_counts)
    finally:
        await work.close()


async def test_a_warm_pass_holds_merges_and_writes_together(monkeypatch):
    _, other, _ = await _prepared_writes()
    writes = [item for item in other._ready if isinstance(item, PreparedWrite)]
    await other.close()
    strategy, work, messages = await ready(monkeypatch, last_call_ago=1)
    try:
        work._ready.extend(writes)
        kept = list(work._ready)
        applied: list[object] = []

        async def record(_messages, prepared):
            applied.extend(prepared)
            return bool(prepared)

        monkeypatch.setattr(strategy, "_apply_record_answers", record)
        assert not await strategy._apply_ready_merges(messages, over=False)
        assert not applied
        assert work._ready == kept
        assert work._task is None, "the answers are held, not the worker"
        assert strategy._merge_event_counts["ready_deferred[warm_cache]"] == 1
        assert strategy._merge_event_counts["write_deferred[warm_cache]"] == len(writes)
    finally:
        await work.close()


async def test_a_worker_does_not_write_the_groups_a_held_write_covers(monkeypatch):
    monkeypatch.setattr("maf_compaction._composed.time", lambda: NOW)
    strategy, work, outgoing = await _prepared_writes()
    summarizer = strategy.user_turns.client
    assert isinstance(summarizer, _Summarizer)
    try:
        strategy.merge_cache_seconds = CACHE_SECONDS
        strategy.last_call_at = NOW - 1
        writes = [item for item in work._ready if isinstance(item, PreparedWrite)]
        assert writes == work._ready, "the premise: only writes are ready"
        held = {call for item in writes for call in item.calls}
        assert not await strategy._apply_ready_merges(outgoing, over=False)
        work.remember(outgoing, strategy._budget)
        asked = len(summarizer.requests)
        await work.start(tool_reply())
        await running(work)
        assert strategy._merge_event_counts["worker_started"] == 2
        later = [
            item for item in work._ready if isinstance(item, PreparedWrite) and item not in writes
        ]
        assert not held & {call for item in later for call in item.calls}
        assert len(summarizer.requests) - asked == len(later), "no held group is asked again"
    finally:
        await work.close()


async def test_a_pass_that_applies_a_ready_write_names_it_apart_from_the_chain(monkeypatch):
    monkeypatch.setattr("maf_compaction._composed.time", lambda: NOW)
    strategy, work, outgoing = await _prepared_writes()
    try:
        strategy.max_input_tokens = 10 * _size(outgoing)
        await strategy(outgoing)
        assert strategy.records_written > 0, "the premise: the pass applied the writes"
        assert ListEdit.BACKGROUND in strategy._list_edits
        assert ListEdit.CHAIN not in strategy._list_edits
    finally:
        await work.close()


async def test_a_held_merge_does_not_hold_off_the_next_worker(monkeypatch):
    strategy, work, messages = await ready(monkeypatch, last_call_ago=1)
    summarizer = strategy.user_turns.client
    assert isinstance(summarizer, _Summarizer)
    try:
        await strategy(messages)
        assert strategy._merge_event_counts["ready_deferred[warm_cache]"] == 1
        assert work._task is None, "the finished worker retires; its answer stays ready"
        asked = len(summarizer.requests)
        await work.start(tool_reply())
        assert strategy._merge_event_counts["worker_started"] == 2, (
            "record writes for the next tool round are not blocked by the hold"
        )
        await running(work)
        assert len(summarizer.requests) == asked, "the held batches are not asked again"
        strategy.last_call_at = NOW - CACHE_SECONDS
        await strategy(messages)
        assert strategy.records_merged == 1
        assert not work.merges_ready()
    finally:
        await work.close()


async def test_a_per_call_pass_marks_the_call_time(monkeypatch):
    monkeypatch.setattr("maf_compaction._composed.time", lambda: NOW)
    stack = build_stack()
    strategy = composed(stack)
    assert strategy.last_call_at is None
    await strategy.compact_before([], options={})
    assert strategy.last_call_at == NOW


async def test_a_closing_budget_refusal_keeps_the_next_fitting_pass_warm(monkeypatch):
    now = NOW
    monkeypatch.setattr("maf_compaction._composed.time", lambda: now)
    strategy, work, messages = await prepared()
    strategy.merge_cache_seconds = CACHE_SECONDS
    budget = strategy.max_input_tokens
    strategy.max_input_tokens = OVER_BUDGET
    work.defer_merges = True
    try:
        for now in (NOW, NOW + CACHE_SECONDS):
            with pytest.raises(CompactionBudgetExceeded):
                await strategy.compact_before(messages, options={})
            assert strategy.last_call_at == now

        await work.start(tool_reply())
        await running(work)
        assert work.merges_ready()
        strategy.max_input_tokens = budget
        now += 1
        await strategy.compact_before(messages, options={})
        assert work.merges_ready()
        assert strategy.records_merged == 0
    finally:
        await work.close()


async def test_excess_request_overhead_does_not_refresh_the_call_time(monkeypatch):
    now = NOW
    monkeypatch.setattr("maf_compaction._composed.time", lambda: now)
    strategy = composed(build_stack(budget=1000))
    await strategy.compact_before([], options={})
    now += 1
    with pytest.raises(CompactionBudgetExceeded):
        await strategy.compact_before([], options={"instructions": "x" * 8000})
    assert strategy.last_call_at == NOW


def test_the_call_time_rides_the_stack_snapshot_outside_the_strategy_state():
    stack = build_stack()
    strategy = composed(stack)
    strategy.merge_cache_seconds = CACHE_SECONDS
    strategy.last_call_at = NOW
    digest = strategy.view_decisions_digest()
    state = stack.to_dict()
    assert state[LAST_CALL_AT_STATE] == NOW
    assert LAST_CALL_AT_STATE not in state["strategy"]
    strategy.last_call_at = NOW + 60
    assert strategy.view_decisions_digest() == digest, "a call does not move the view's binding"

    restored = build_stack()
    composed(restored).merge_cache_seconds = CACHE_SECONDS
    restored.restore(deepcopy(state))
    assert composed(restored).last_call_at == NOW


def test_a_snapshot_without_the_setting_keeps_its_shape():
    stack = build_stack()
    composed(stack).last_call_at = NOW
    assert LAST_CALL_AT_STATE not in stack.to_dict()


@pytest.mark.parametrize("stored", ["soon", True, float("nan"), None])
def test_a_malformed_call_time_restores_as_unknown(stored):
    stack = build_stack()
    state = stack.to_dict()
    state[LAST_CALL_AT_STATE] = stored
    restored = build_stack()
    restored.restore(state)
    assert composed(restored).last_call_at is None


def test_the_setting_leaves_the_view_fingerprint_unchanged():
    stack = build_stack()
    strategy = composed(stack)
    before = strategy.configuration_fingerprint()
    strategy.merge_cache_seconds = CACHE_SECONDS
    strategy.last_call_at = NOW
    assert strategy.configuration_fingerprint() == before


@pytest.mark.parametrize("value", [0, -1.0, float("inf"), True])
def test_an_unusable_cache_lifetime_is_refused(value):
    stack = build_stack()
    strategy = composed(stack)
    with pytest.raises(ValueError, match="merge_cache_seconds"):
        ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy(
            tokenizer=strategy.tokenizer,
            tool_results=strategy.tool_results,
            user_turns=strategy.user_turns,
            merge_cache_seconds=value,
        )


@pytest.mark.parametrize("roundtrip", [False, True], ids=["same session", "saved and loaded"])
async def test_across_runs_ready_merges_land_only_where_the_cache_has_lapsed(
    monkeypatch, roundtrip
):
    """Runs alternate between a reply inside the cache lifetime and one after it lapsed.

    Every answer is applied on the first pass of a run that starts after a lapse, never on a
    call inside a run or at the start of a run that follows the last one closely. The time of
    the last call rides the session snapshot, so a loaded session still waits.
    """
    clock = [NOW]
    monkeypatch.setattr("maf_compaction._composed.time", lambda: clock[0])
    release = asyncio.Event()
    lapsed = [False]

    class Summarizer(_Summarizer):
        async def get_response(self, messages, **kwargs):
            await release.wait()
            return await super().get_response(messages, **kwargs)

    summarizer = Summarizer()

    def build():
        stack = build_stack(summarizer, budget=100_000)
        assert isinstance(
            stack.strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
        )
        stack.strategy.record_budget_share = 0.001
        stack.strategy.record_merge_max_records = CAP
        stack.strategy.merge_cache_seconds = CACHE_SECONDS
        return stack

    registry = SessionCompactionRegistry(build)
    session = AgentSession()
    session.state["in_memory"] = {"messages": _history(RECORDS)}

    @tool
    async def lookup() -> str:
        """Look up one fact."""
        return "lookup complete"

    async def finish_background():
        work = registry._merge_work[session.session_id][1]
        release.set()
        if work._task is not None:
            await asyncio.wait_for(running(work), timeout=10)

    model = _LoopModel(finish_background)
    calls_before = model._inner_get_response

    def calling(**kwargs):
        lapsed[0] = False
        return calls_before(**kwargs)

    model._inner_get_response = calling
    agent = background_harness(registry, model, lookup)
    accepted: list[bool] = []
    deferred: list[bool] = []

    def observe(phase, event, details):
        if phase == "apply" and event == "answer_accepted":
            accepted.append(lapsed[0])
        elif event == "ready_deferred":
            deferred.append(lapsed[0])

    with observe_record_merges(observe):
        for run in range(RUNS * 2):
            release.clear()
            gap = CACHE_SECONDS + 1 if run % 2 else 1
            clock[0] += gap
            lapsed[0] = gap > CACHE_SECONDS
            await asyncio.wait_for(agent.run(f"Continue {run}.", session=session), timeout=10)
            if roundtrip:
                session = AgentSession.from_dict(json.loads(json.dumps(session.to_dict())))

    assert summarizer.merges, "the premise: the worker merged records"
    assert deferred, "the premise: answers were ready while the cache was warm"
    assert accepted, "answers were applied once the cache had lapsed"
    assert all(accepted), "no answer was applied while the cache was warm"
