"""A record merge batch never crosses the turn boundary, in the foreground or the worker (#3102)."""

from __future__ import annotations

import re

import pytest
from agent_framework import Message
from test_background_record_merges import running, tool_reply
from test_merge_coverage import _configured
from test_record_budget import _record_pair, _size, _Summarizer, _values

from maf_compaction._background_records import TURN_START_KEY, BackgroundRecords
from maf_compaction._composed import (
    _earlier_turn_records,  # pyright: ignore[reportPrivateUsage]
    _RecordMergeWork,  # pyright: ignore[reportPrivateUsage]
)
from maf_compaction._toolsummary import consolidatable_record_groups

pytestmark = pytest.mark.anyio

_RECORD = re.compile(r"VAL-(\d{3})-")


def _two_turns(earlier: int, current: int) -> list[Message]:
    """``earlier`` records, the user message the current turn starts at, then ``current`` more."""
    messages = [Message(role="system", contents=["Keep the facts."], message_id="system")]
    for index in range(earlier + current):
        if index == earlier:
            messages.append(Message(role="user", contents=["Now compare."], message_id="turn"))
        messages.extend(
            _record_pair(index, body=" ".join(_values(index)) + " details are recorded here." * 50)
        )
    _size(messages)
    return messages


def _sides(summarizer: _Summarizer, earlier: int) -> list[set[bool]]:
    """Per merge request, which sides of the boundary its records came from."""
    return [{int(index) < earlier for index in _RECORD.findall(body)} for body in summarizer.merges]


async def test_the_foreground_merges_each_side_of_the_turn_boundary_on_its_own() -> None:
    summarizer = _Summarizer()
    strategy = _configured(summarizer, share=0.00001)
    messages = _two_turns(3, 3)

    assert await strategy._merge_batches(messages, None, strategy.record_budget_share)

    sides = _sides(summarizer, 3)
    assert sides and all(len(side) == 1 for side in sides), sides
    assert {True} in sides and {False} in sides, "both turns' records were merged"


async def test_a_single_merge_without_a_record_share_stays_in_the_earlier_turns() -> None:
    summarizer = _Summarizer()
    strategy = _configured(summarizer, share=None)
    strategy.max_input_tokens = 1
    messages = _two_turns(3, 3)

    assert await strategy._merge_batches(messages, None, None)

    assert _sides(summarizer, 3) == [{True}]


async def test_one_earlier_record_leaves_the_single_merge_to_the_current_turn() -> None:
    summarizer = _Summarizer()
    strategy = _configured(summarizer, share=None)
    strategy.max_input_tokens = 1
    messages = _two_turns(1, 3)

    assert await strategy._merge_batches(messages, None, None)

    assert _sides(summarizer, 1) == [{False}]


def test_a_background_projection_marks_where_the_current_turn_starts() -> None:
    messages = _two_turns(3, 2)
    groups = consolidatable_record_groups(messages)
    assert _earlier_turn_records(messages, groups) == 3

    records = BackgroundRecords.capture(messages)

    marked = [m for m in records.messages if m.additional_properties.get(TURN_START_KEY)]
    assert len(marked) == 1
    projected = consolidatable_record_groups(records.messages)
    assert len(projected) == len(groups)
    assert _earlier_turn_records(records.messages, projected) == 3


def test_records_all_in_the_current_turn_have_no_earlier_side() -> None:
    messages = _two_turns(0, 4)
    groups = consolidatable_record_groups(messages)

    assert _earlier_turn_records(messages, groups) == 0
    records = BackgroundRecords.capture(messages)
    assert not any(m.additional_properties.get(TURN_START_KEY) for m in records.messages)
    assert (
        _earlier_turn_records(records.messages, consolidatable_record_groups(records.messages)) == 0
    )


async def test_the_background_worker_merges_each_side_on_its_own() -> None:
    summarizer = _Summarizer()
    strategy = _configured(summarizer, share=0.00001)
    messages = _two_turns(3, 3)
    work = _RecordMergeWork()
    work.bind(strategy, None)
    work.remember(messages, 1000)
    await work.start(tool_reply())
    try:
        await running(work)

        sides = _sides(summarizer, 3)
        assert sides and all(len(side) == 1 for side in sides), sides
    finally:
        await work.close()
