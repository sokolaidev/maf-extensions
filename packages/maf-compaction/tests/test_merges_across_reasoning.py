"""#3434: background merges reach records before retained reasoning, with the setting on."""

import logging
from copy import deepcopy

import pytest
from agent_framework import Content, Message
from test_background_record_merges import prepared, running
from test_record_budget import _size, _Summarizer, _tool_group
from test_session import build_stack
from test_summarizer_records import _GROUPS, _SPLIT_INPUT, _record_of, _stopped, _written
from test_summarizer_records import _history as _write_history

from maf_compaction import ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
from maf_compaction._composed import _RecordMergeWork
from maf_compaction._summarizer_records import PreparedWrite

pytestmark = pytest.mark.anyio

NOW = 1_000_000.0
CACHE_SECONDS = 300.0


def reasoning_reply() -> list[Message]:
    return [
        Message(
            "assistant",
            [
                Content.from_text_reasoning(text="Compare the lookups."),
                Content.from_function_call(call_id="lookup", name="lookup", arguments={}),
            ],
            message_id="lookup-call",
        )
    ]


def after_the_round(messages: list[Message], reply: list[Message]) -> list[Message]:
    return [
        *messages,
        *deepcopy(reply),
        Message(
            "tool",
            [Content.from_function_result(call_id="lookup", result="done")],
            message_id="lookup-result",
        ),
    ]


async def worker_after_reasoning(
    *, across: bool, share: float | None = 0.001, caplog: pytest.LogCaptureFixture | None = None
):
    """A worker started under the budget on a reply that carries reasoning after every record."""
    strategy, work, messages = await prepared()
    strategy.merges_across_reasoning = across
    strategy.record_budget_share = share
    reply = reasoning_reply()
    if caplog is not None:
        caplog.set_level(logging.INFO, logger="maf_compaction._composed")
        caplog.clear()
    await work.start(reply)
    await running(work)
    return strategy, work, after_the_round(messages, reply)


def worker_line(caplog: pytest.LogCaptureFixture) -> str:
    (line,) = [
        record.getMessage()
        for record in caplog.records
        if "background worker finished" in record.getMessage()
    ]
    return line


async def test_without_the_setting_the_guard_bars_every_record_under_the_budget(caplog):
    strategy, work, live = await worker_after_reasoning(across=False, caplog=caplog)
    try:
        assert not work.merges_ready()
        assert "guard_excluded=1" in worker_line(caplog)
        assert "batch_selected" not in worker_line(caplog)
        await strategy(live)
        assert strategy.records_merged == 0
    finally:
        await work.close()


async def test_with_the_setting_a_worker_merges_records_before_reasoning_under_the_budget(
    caplog,
):
    strategy, work, live = await worker_after_reasoning(across=True, caplog=caplog)
    try:
        assert work.merges_ready(), "the worker prepared a merge behind the reasoning"
        assert "guard_excluded" not in worker_line(caplog)
        await strategy(live)
        assert strategy.records_merged >= 1, "the next pass, under the budget, applied it"
    finally:
        await work.close()


async def test_records_within_their_share_are_not_merged_with_the_setting_on():
    strategy, work, live = await worker_after_reasoning(across=True, share=1.0)
    try:
        assert not work.merges_ready()
        await strategy(live)
        assert strategy.records_merged == 0
    finally:
        await work.close()


async def test_an_answer_across_reasoning_waits_for_the_cache_like_any_other(monkeypatch):
    monkeypatch.setattr("maf_compaction._composed.time", lambda: NOW)
    strategy, work, live = await worker_after_reasoning(across=True)
    try:
        strategy.merge_cache_seconds = CACHE_SECONDS
        strategy.last_call_at = NOW - 1
        await strategy(live)
        assert strategy.records_merged == 0
        assert strategy._merge_event_counts["ready_deferred[warm_cache]"] == 1
        strategy.last_call_at = NOW - CACHE_SECONDS
        await strategy(live)
        assert strategy.records_merged >= 1
    finally:
        await work.close()


def test_the_setting_leaves_the_view_fingerprint_unchanged():
    strategy = build_stack().strategy
    assert isinstance(strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy)
    before = strategy.configuration_fingerprint()
    strategy.merges_across_reasoning = True
    assert strategy.configuration_fingerprint() == before


async def test_records_the_worker_writes_are_merged_across_reasoning(caplog):
    """The snapshot taken again after the worker's writes keeps the guard lifted too."""
    messages = _write_history()
    strategy = _stopped(_Summarizer(rewrite=_record_of), budget=_size(messages) * 2)
    strategy.user_turns.max_summary_input_tokens = _SPLIT_INPUT
    strategy.record_budget_share = 0.001
    strategy.merges_across_reasoning = True
    work = _RecordMergeWork()
    work.bind(strategy, None)
    call, _ = _tool_group(_GROUPS)
    call.contents.insert(0, Content.from_text_reasoning(text="Compare the lookups."))
    try:
        await strategy(messages)
        assert not _written(messages), "the premise: no record before the worker writes"
        caplog.set_level(logging.INFO, logger="maf_compaction._composed")
        caplog.clear()
        await work.start([call])
        await running(work)
        line = worker_line(caplog)
        assert any(isinstance(item, PreparedWrite) for item in work._ready), line
        assert "guard_excluded" not in line
        assert "batch_selected" in line, "the written records were searched across the reasoning"
    finally:
        await work.close()
