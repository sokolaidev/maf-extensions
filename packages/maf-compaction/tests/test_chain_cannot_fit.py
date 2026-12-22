"""A chain whose record work could not fit the prompt even at its best skips that work."""

from __future__ import annotations

import logging

import pytest
from agent_framework import Message
from test_record_budget import (
    _history,
    _record_pair,
    _record_size,
    _size,
    _strategy,
    _Summarizer,
    _tool_group,
)

from maf_compaction import CompactionBudgetExceeded
from maf_compaction._composed import (
    ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy as Composed,
)

pytestmark = pytest.mark.anyio

_RECORDS = 16
_SHARE = 0.25


def _merged_once(*, skip: bool = True) -> tuple[_Summarizer, list[Message], int, Composed]:
    messages = _history(_RECORDS)
    budget = _record_size(messages) - 200
    summarizer = _Summarizer()
    strategy = _strategy(
        summarizer,
        budget=budget,
        share=_SHARE,
        policy="shed",
        skip_record_work_that_cannot_fit=skip,
    )
    return summarizer, messages, budget, strategy


async def test_a_chain_its_best_case_cannot_fit_asks_for_no_merge_or_rewrite(
    caplog: pytest.LogCaptureFixture,
) -> None:
    summarizer, messages, budget, strategy = _merged_once()
    await strategy(messages)
    assert strategy.records_merged > 0, "the premise: an accepted answer to read a shrink off"
    asked = len(summarizer.requests)

    # More records, and an old exchange no record covers: only the fallback can shed it.
    messages[2:2] = _tool_group(99, chars=16 * budget)
    messages[-1:-1] = [m for index in range(_RECORDS, _RECORDS + 4) for m in _record_pair(index)]
    with caplog.at_level(logging.INFO, logger="maf_compaction._composed"):
        await strategy.compact_before(messages, options={})

    assert summarizer.merges[asked:] == [], "no merge was asked"
    assert len(summarizer.requests) == asked, "nor anything else of the record work"
    assert strategy.chain_stops_cannot_fit == 1
    reachable = strategy.reachable_savings
    assert reachable is not None and 0 < reachable < _size(messages)
    (line,) = [
        r.getMessage() for r in caplog.records if r.getMessage().startswith("Compaction pass")
    ]
    assert "chain_stopped[cannot_fit]=1" in line


async def test_with_no_accepted_answer_the_merges_are_asked_and_then_read() -> None:
    summarizer, messages, budget, strategy = _merged_once()
    messages.append(Message(role="user", contents=["word " * 4 * budget], message_id="huge"))

    with pytest.raises(CompactionBudgetExceeded):
        await strategy(messages)

    assert summarizer.merges, "nothing to read a shrink off, so the merges were asked"
    assert strategy.chain_stops_cannot_fit == 1, "their shrink then showed rewrites cannot fit"
    assert strategy.reachable_savings is not None


async def test_a_chain_its_best_case_can_fit_runs() -> None:
    summarizer, messages, budget, strategy = _merged_once()
    await strategy(messages)
    asked = len(summarizer.merges)
    messages[-1:-1] = [
        m for index in range(_RECORDS, _RECORDS + _RECORDS) for m in _record_pair(index)
    ]
    assert _size(messages) > budget, "the premise: the new records take the prompt over"

    await strategy(messages)

    assert len(summarizer.merges) > asked, "the new records were merged"
    assert strategy.chain_stops_cannot_fit == 0
    reachable = strategy.reachable_savings
    assert reachable is not None and _size(messages) <= budget


async def test_off_the_chain_still_runs_and_the_estimate_is_kept() -> None:
    summarizer, messages, budget, strategy = _merged_once(skip=False)
    await strategy(messages)
    asked = len(summarizer.requests)
    messages[2:2] = _tool_group(99, chars=16 * budget)
    messages[-1:-1] = [m for index in range(_RECORDS, _RECORDS + 4) for m in _record_pair(index)]

    await strategy(messages)

    assert len(summarizer.requests) > asked, "the record work was asked"
    assert strategy.chain_stops_cannot_fit == 0
    assert strategy.reachable_savings is not None, "a host can read the estimate either way"


def test_the_option_is_validated() -> None:
    with pytest.raises(ValueError, match="skip_record_work_that_cannot_fit"):
        _strategy(_Summarizer(), budget=1_000, skip_record_work_that_cannot_fit=1)
