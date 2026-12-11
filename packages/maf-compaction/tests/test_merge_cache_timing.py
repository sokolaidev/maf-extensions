"""#3362: a ready background merge waits while the provider's prompt cache is still warm."""

import asyncio
import json
from copy import deepcopy

import pytest
from agent_framework import AgentSession, tool
from test_background_answers_kept import CAP, RECORDS, RUNS, _LoopModel
from test_background_record_merges import background_harness, prepared, running, tool_reply
from test_record_budget import _history, _Summarizer
from test_session import build_stack

from maf_compaction import (
    SessionCompactionRegistry,
    ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
    observe_record_merges,
)
from maf_compaction._session import LAST_CALL_AT_STATE, CompactionStack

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
    assert work.has_ready(), "the premise: one answer is ready"
    return strategy, work, messages


async def test_a_ready_merge_waits_while_the_cache_is_warm(monkeypatch):
    strategy, work, messages = await ready(monkeypatch, last_call_ago=CACHE_SECONDS - 1)
    try:
        await strategy(messages)
        assert strategy.records_merged == 0
        assert work.has_ready(), "the answer is kept for a later pass"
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
        assert not work.has_ready()
        assert strategy._merge_event_counts["ready_applied[cold_cache]"] == 1
    finally:
        await work.close()


async def test_a_ready_merge_is_applied_when_no_call_was_made_yet(monkeypatch):
    strategy, work, messages = await ready(monkeypatch, last_call_ago=None)
    try:
        await strategy(messages)
        assert strategy.records_merged == 1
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


async def test_a_per_call_pass_marks_the_call_time(monkeypatch):
    monkeypatch.setattr("maf_compaction._composed.time", lambda: NOW)
    stack = build_stack()
    strategy = composed(stack)
    assert strategy.last_call_at is None
    await strategy.compact_before([], options={})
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
