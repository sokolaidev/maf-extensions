"""#3430: a run of prepared record writes is applied with one grouping of the list."""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import copy
from typing import Any

import pytest
from agent_framework import Message
from agent_framework._compaction import _token_count, annotate_message_groups, annotate_token_counts
from test_summarizer_records import _history, _record_of, _stopped, _Summarizer

from maf_compaction import (
    ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
    _media,
    _summarizer_records,
)
from maf_compaction._summarizer_records import PreparedWrite, tool_transcript

_GROUPS = 40
_PER_WRITE = 3
_CONSUMED = "write_discarded[sources_ineligible]"


def _setup(
    writes: int, *, reuse: bool = False
) -> tuple[
    ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy, list[Message], list[PreparedWrite]
]:
    """Writes of consecutive groups, the last reusing the first write's groups when ``reuse``."""
    messages = _history(_GROUPS)
    strategy = _stopped(_Summarizer(rewrite=_record_of), budget=10**9)
    annotate_message_groups(messages)
    annotate_token_counts(messages, tokenizer=strategy.tokenizer)
    eligible = strategy.tool_results.unrecorded_groups(messages)
    batches = [eligible[i * _PER_WRITE : (i + 1) * _PER_WRITE] for i in range(writes)]
    if reuse:
        batches.append(batches[0])
    prepared = [
        PreparedWrite.capture(
            messages, batch, _record_of(tool_transcript(messages, batch, "0a1b2c3d")), False
        )
        for batch in batches
    ]
    return strategy, messages, prepared


def _state(
    strategy: ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy, messages: list[Message]
) -> tuple[Any, ...]:
    return (
        [message.to_dict() for message in messages],
        dict(strategy._merge_event_counts),
        strategy.records_written,
        dict(strategy._written_records),
        set(strategy._unwritten_groups),
    )


@pytest.mark.parametrize("reuse", [False, True])
def test_a_batch_leaves_what_one_write_at_a_time_leaves(reuse: bool) -> None:
    batched, messages, writes = _setup(5, reuse=reuse)
    single, alone, _ = _setup(5, reuse=reuse)
    assert batched._apply_prepared_writes(messages, writes)
    for write in writes:
        single._apply_prepared_writes(alone, [write])
    assert batched.records_written == len(writes) - reuse
    assert _state(batched, messages) == _state(single, alone)


@pytest.mark.parametrize("writes", [1, 6])
def test_a_batch_groups_the_list_once_whatever_its_size(
    writes: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    strategy, messages, prepared = _setup(writes)
    calls = {"unique": 0, "eligible": 0}
    unique = _summarizer_records.unique_tool_groups
    eligible = strategy.tool_results.unrecorded_groups

    def counted_unique(messages: list[Message]) -> dict[str, dict[str, Any]]:
        calls["unique"] += 1
        return unique(messages)

    def counted_eligible(messages: list[Message], **kwargs: Any) -> list[dict[str, Any]]:
        calls["eligible"] += 1
        return eligible(messages, **kwargs)

    monkeypatch.setattr(_summarizer_records, "unique_tool_groups", counted_unique)
    monkeypatch.setattr(strategy.tool_results, "unrecorded_groups", counted_eligible)
    assert strategy._apply_prepared_writes(messages, prepared)
    assert strategy.records_written == writes
    assert calls == {"unique": 1, "eligible": 1}


def test_a_write_whose_groups_an_earlier_write_covered_is_discarded() -> None:
    strategy, messages, writes = _setup(2, reuse=True)
    before = copy.deepcopy(messages)
    assert strategy._apply_prepared_writes(messages, writes)
    assert strategy.records_written == 2
    assert strategy._merge_event_counts[_CONSUMED] == 1
    assert len(messages) == len(before) + 2


def test_counts_after_a_batch_are_those_a_full_recount_gives() -> None:
    strategy, messages, writes = _setup(4)
    assert strategy._apply_prepared_writes(messages, writes)
    recounted = copy.deepcopy(messages)
    _media.annotate_token_counts(recounted, tokenizer=strategy.tokenizer, force_retokenize=True)
    assert [_token_count(message) for message in messages] == [
        _token_count(message) for message in recounted
    ]
