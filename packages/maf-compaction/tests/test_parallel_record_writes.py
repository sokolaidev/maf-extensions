"""#3358: a worker asks for several summarizer-written records at once."""

import asyncio
from contextlib import suppress
from copy import deepcopy

import pytest
from test_background_record_merges import running
from test_record_budget import _size, _Summarizer, _tool_group
from test_summarizer_records import _GROUPS, _PROMPT_ROOM, _record_of, _stopped
from test_summarizer_records import _history as _write_history

from maf_compaction import CompactionBudgetExceeded, SummaryRequestLimiter, observe_record_merges
from maf_compaction._composed import _RecordMergeWork, _RecordWriteDeadlines
from maf_compaction._toolsummary import _is_written_record

pytestmark = pytest.mark.anyio

PARALLEL = 3
WAIT_SECONDS = 5
TOKENS_PER_MINUTE = 10_000_000
ONE_GROUP_INPUT_TOKENS = 500 + _PROMPT_ROOM
FOUR_GROUP_INPUT_TOKENS = 900 + _PROMPT_ROOM
GROUPS_PER_REQUEST = 4
WAVE_DEADLINE_SECONDS = 0.3


class _Wave(_Summarizer):
    """Holds every request until ``expected`` are out together, or the test releases them."""

    def __init__(self, expected: int, *, refuse_first: bool = False) -> None:
        super().__init__(rewrite=_record_of)
        self.expected = expected
        self.refuse_first = refuse_first
        self.out = 0
        self.most = 0
        self.full = asyncio.Event()
        self.release = asyncio.Event()

    async def get_response(self, messages, *, stream=False, **kwargs):
        first = not self.requests and not self.out
        self.out += 1
        self.most = max(self.most, self.out)
        if self.out >= self.expected:
            self.full.set()
        try:
            # Yield while in flight, so requests sent together are counted together.
            await asyncio.sleep(0)
            if not self.release.is_set():
                await self.release.wait()
            if first and self.refuse_first:
                self.rewrite, kept = (lambda body: "Nothing to keep."), self.rewrite
                try:
                    return await super().get_response(messages, stream=stream, **kwargs)
                finally:
                    self.rewrite = kept
            return await super().get_response(messages, stream=stream, **kwargs)
        finally:
            self.out -= 1


def _worker_strategy(model: _Summarizer, messages, *, parallel: int | None):
    strategy = _stopped(model, budget=_size(messages) + 60)
    strategy.user_turns.max_summary_input_tokens = ONE_GROUP_INPUT_TOKENS
    if parallel is not None:
        strategy.user_turns.summary_limiter = SummaryRequestLimiter(
            TOKENS_PER_MINUTE, max_parallel_summary_requests=parallel
        )
    return strategy


async def _start(strategy, messages) -> tuple[_RecordMergeWork, list]:
    work = _RecordMergeWork()
    work.bind(strategy, None)
    call, result = _tool_group(_GROUPS)
    await strategy(messages)
    await work.start([call])
    following = [*deepcopy(messages[:-1]), call, result, deepcopy(messages[-1])]
    return work, following


async def test_a_worker_asks_for_as_many_records_at_once_as_the_limiter_lets_out():
    messages = _write_history()
    model = _Wave(PARALLEL)
    strategy = _worker_strategy(model, messages, parallel=PARALLEL)
    events: list[str] = []
    with observe_record_merges(lambda phase, event, details: events.append(event)):
        work, following = await _start(strategy, messages)
        await asyncio.wait_for(model.full.wait(), WAIT_SECONDS)
        assert model.out == PARALLEL
        asked = work.awaited_writes()
        assert len(asked) >= PARALLEL, "every request of the wave names its groups to the shed"

        model.release.set()
        await running(work)
        with suppress(CompactionBudgetExceeded):
            await strategy(following)
    await work.close()
    assert model.most == PARALLEL
    bodies = [body for _, body in model.requests]
    assert len(set(bodies)) == len(bodies), "no group is asked for twice"
    assert len([m for m in following if _is_written_record(m)]) >= PARALLEL
    assert "write_discarded" not in events


async def test_a_worker_without_a_limiter_asks_one_request_at_a_time():
    messages = _write_history()
    model = _Wave(PARALLEL)
    model.release.set()
    strategy = _worker_strategy(model, messages, parallel=None)
    work, _ = await _start(strategy, messages)
    await running(work)
    await work.close()
    assert len(model.requests) > 1
    assert model.most == 1


async def test_a_refused_answer_does_not_cost_the_wave_its_other_answers():
    messages = _write_history()
    model = _Wave(PARALLEL, refuse_first=True)
    strategy = _worker_strategy(model, messages, parallel=PARALLEL)
    events: list[str] = []
    with observe_record_merges(lambda phase, event, details: events.append(event)):
        work, following = await _start(strategy, messages)
        await asyncio.wait_for(model.full.wait(), WAIT_SECONDS)
        model.release.set()
        await running(work)
        with suppress(CompactionBudgetExceeded):
            await strategy(following)
    await work.close()
    assert len(model.requests) == PARALLEL, "a refusal ends the requests after its wave"
    assert len([m for m in following if _is_written_record(m)]) == PARALLEL - 1
    assert "write_discarded" not in events


class _Silent(_Summarizer):
    """Never answers, and counts the requests it was sent."""

    def __init__(self) -> None:
        super().__init__(rewrite=_record_of)
        self.sent = 0

    async def get_response(self, messages, *, stream=False, **kwargs):
        self.sent += 1
        await asyncio.Event().wait()


async def test_a_wave_that_times_out_halves_the_batch_by_one_request_not_by_the_wave():
    messages = _write_history()
    model = _Silent()
    strategy = _stopped(
        model, budget=_size(messages) + 60, worker_record_write_seconds=WAVE_DEADLINE_SECONDS
    )
    strategy.user_turns.max_summary_input_tokens = FOUR_GROUP_INPUT_TOKENS
    strategy.user_turns.summary_limiter = SummaryRequestLimiter(
        TOKENS_PER_MINUTE, max_parallel_summary_requests=PARALLEL
    )
    worker = strategy._record_worker(_size(messages) + 60, lambda *_: None, lambda: True)
    worker._write_deadlines.max_groups = GROUPS_PER_REQUEST
    assert not await worker._write_records(messages, None, ready=lambda prepared: None)
    assert model.sent == PARALLEL, "the premise: the whole wave was out when the deadline came"
    assert worker._write_deadlines.max_groups == GROUPS_PER_REQUEST // 2


def test_a_larger_request_of_a_wave_does_not_raise_the_batch_limit_a_smaller_one_set():
    deadlines = _RecordWriteDeadlines()
    assert deadlines.halve(2)
    assert deadlines.halve(GROUPS_PER_REQUEST)
    assert deadlines.max_groups == 1
    deadlines.expired(GROUPS_PER_REQUEST, progress=True, worker=True)
    assert deadlines.max_groups == 1
