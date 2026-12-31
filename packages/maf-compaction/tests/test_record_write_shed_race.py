"""#3358: the shed and the record-writing worker no longer take the same tool groups."""

import asyncio
import threading
from contextlib import suppress
from copy import deepcopy

import pytest
from agent_framework import Message
from agent_framework._compaction import EXCLUDED_KEY
from test_background_record_merges import running
from test_record_budget import _size, _Summarizer, _tool_group
from test_summarizer_records import _GROUPS, _SPLIT_INPUT, _record_of, _stopped
from test_summarizer_records import _history as _write_history

from maf_compaction import CompactionBudgetExceeded, observe_record_merges
from maf_compaction._composed import (
    ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
    _RecordMergeWork,
    _sparing_awaited_writes,
)
from maf_compaction._preserve import PRESERVED_KEY
from maf_compaction._summarizer_records import unique_tool_groups
from maf_compaction._toolsummary import _is_written_record

pytestmark = pytest.mark.anyio

EXTRA_GROUPS = 6
WAIT_SECONDS = 5


class _Held(_Summarizer):
    """A summarizer whose first request waits until the test releases it."""

    def __init__(self) -> None:
        super().__init__(rewrite=_record_of)
        self.release = asyncio.Event()
        self.entered = asyncio.Event()

    async def get_response(self, messages, *, stream=False, **kwargs):
        if not self.entered.is_set():
            self.entered.set()
            await self.release.wait()
        return await super().get_response(messages, stream=stream, **kwargs)


def _excluded(messages: list[Message], message_id: str) -> bool:
    message = next(m for m in messages if m.message_id == message_id)
    return bool(message.additional_properties.get(EXCLUDED_KEY, False))


def _keys(messages: list[Message], *call_ids: str) -> frozenset[str]:
    return frozenset(
        key
        for key, group in unique_tool_groups(messages).items()
        if messages[group["start_index"]].message_id in call_ids
    )


async def _send(strategy, messages: list[Message]) -> None:
    with suppress(CompactionBudgetExceeded):
        await strategy(messages)


async def test_a_shed_during_a_record_request_leaves_its_groups_and_the_answer_is_applied():
    messages = _write_history()
    model = _Held()
    strategy = _stopped(model, budget=_size(messages) + 60)
    strategy.user_turns.max_summary_input_tokens = _SPLIT_INPUT
    events: list[str] = []
    with observe_record_merges(lambda phase, event, details: events.append(event)):
        work = _RecordMergeWork()
        work.bind(strategy, None)
        call, result = _tool_group(_GROUPS)
        await strategy(messages)
        await work.start([call])
        await asyncio.wait_for(model.entered.wait(), WAIT_SECONDS)
        asked = work.awaited_writes()
        assert asked, "the premise: a record request is out"

        following = [*deepcopy(messages[:-1]), call, result]
        for index in range(_GROUPS + 1, _GROUPS + 1 + EXTRA_GROUPS):
            following += list(_tool_group(index))
        following.append(deepcopy(messages[-1]))
        await _send(strategy, following)

        groups = unique_tool_groups(following)
        shed = {
            key
            for key, group in groups.items()
            if following[group["start_index"]].additional_properties.get(EXCLUDED_KEY)
        }
        assert shed, "the premise: the pass shed"
        assert not shed & asked
        assert len(asked) > 1, "the premise: the batch holds several groups"
        assert events.count("write_spared") == len(asked)

        model.release.set()
        await running(work)
        assert len(model.requests) == 1, "the groups shed meanwhile are not asked for"
        following = deepcopy(following)
        await _send(strategy, following)
    await work.close()
    assert [m for m in following if _is_written_record(m)]
    assert "write_discarded" not in events


async def test_the_awaited_groups_are_shed_when_nothing_else_meets_the_budget():
    messages = _write_history()
    strategy = _stopped(_Summarizer(), budget=_size(messages) // 2)
    work = _RecordMergeWork()
    work.bind(strategy, None)
    assert work.writes().ask(frozenset(unique_tool_groups(messages)))
    events: list[str] = []
    try:
        with observe_record_merges(lambda phase, event, details: events.append(event)):
            await _send(strategy, messages)
    finally:
        await work.close()
    assert _excluded(messages, "c1")
    shed = [
        key
        for key, group in unique_tool_groups(messages).items()
        if _excluded(messages, messages[group["start_index"]].message_id)
    ]
    assert len(shed) > 1, "the premise: several awaited groups were shed"
    assert events.count("write_shed") == len(shed)


def test_sparing_leaves_each_message_as_it_was():
    messages = _write_history()
    messages[2].additional_properties[PRESERVED_KEY] = False
    before = [dict(message.additional_properties) for message in messages]
    with _sparing_awaited_writes(messages, _keys(messages, "c0", "c1")) as spared:
        assert [group[0].message_id for group in spared] == ["c0", "c1"]
        assert all(m.additional_properties[PRESERVED_KEY] for group in spared for m in group)
    assert [dict(message.additional_properties) for message in messages] == before


def _grown(messages: list[Message], call: Message, result: Message) -> list[Message]:
    """The next call's list: the tool round answered, and enough new groups to need a shed."""
    following = [*deepcopy(messages[:-1]), call, result]
    for index in range(_GROUPS + 1, _GROUPS + 1 + EXTRA_GROUPS):
        following += list(_tool_group(index))
    following.append(deepcopy(messages[-1]))
    return following


async def test_a_group_shed_while_the_worker_chose_its_batch_is_not_requested(monkeypatch):
    """The foreground sheds between the worker's choice of a batch and its registration."""
    chosen, resume = threading.Event(), threading.Event()
    batches: list[frozenset[str]] = []
    choose = ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy._unrecorded_batch

    def paused(self, messages, pending):
        batch, tokens, code = choose(self, messages, pending)
        first = not batches
        batches.append(_keys(messages, *(messages[g["start_index"]].message_id for g in batch)))
        if first:
            chosen.set()
            assert resume.wait(WAIT_SECONDS)
        return batch, tokens, code

    monkeypatch.setattr(
        ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy, "_unrecorded_batch", paused
    )
    messages = _write_history()
    model = _Summarizer(rewrite=_record_of)
    strategy = _stopped(model, budget=_size(messages) + 60)
    strategy.user_turns.max_summary_input_tokens = _SPLIT_INPUT
    events: list[str] = []
    with observe_record_merges(lambda phase, event, details: events.append(event)):
        work = _RecordMergeWork()
        work.bind(strategy, None)
        call, result = _tool_group(_GROUPS)
        await strategy(messages)
        await work.start([call])
        assert await asyncio.to_thread(chosen.wait, WAIT_SECONDS)
        following = _grown(messages, call, result)
        await _send(strategy, following)
        shed = _keys(
            following, *(m.message_id for m in following if _excluded(following, m.message_id))
        )
        assert batches[0] <= shed, "the premise: the chosen batch was shed before it registered"
        resume.set()
        await running(work)
        following = deepcopy(following)
        await _send(strategy, following)
    await work.close()
    requested = [batch for batch in batches[1:] if batch]
    assert len(model.requests) == len(requested)
    assert not any(batch & shed for batch in requested)
    assert "write_discarded" not in events


def test_a_retired_worker_does_not_clear_its_replacements_batch():
    work = _RecordMergeWork()
    retired = work.writes()
    assert retired.ask(frozenset({"old"}))
    work.cancel()
    assert not work.awaited_writes(), "its answer can no longer be accepted"
    current = work.writes()
    assert current.ask(frozenset({"new"}))
    retired.done()
    assert work.awaited_writes() == {"new"}
    assert retired.ask(frozenset({"stale"}))
    assert work.awaited_writes() == {"new"}
    current.done()
    assert not work.awaited_writes()


def test_a_worker_ending_its_writes_does_not_wait_for_a_shed():
    """Its cleanup runs on the event loop, where waiting would stall every session."""
    work = _RecordMergeWork()
    writes = work.writes()
    assert writes.ask(frozenset({"asked"}))
    with work.shedding():
        ending = threading.Thread(target=writes.done, daemon=True)
        ending.start()
        ending.join(WAIT_SECONDS)
        assert not ending.is_alive()
    assert not work.awaited_writes()
