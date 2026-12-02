"""A record merge batch never crosses the turn boundary, in the foreground or the worker (#3102)."""

from __future__ import annotations

import re

import pytest
from agent_framework import Message
from test_background_record_merges import running, tool_reply
from test_merge_coverage import _configured
from test_record_budget import _record_pair, _size, _Summarizer, _values

from maf_compaction._background_records import (
    TURN_START_KEY,
    BackgroundRecords,
    earlier_turn_records,
)
from maf_compaction._composed import _RecordMergeWork  # pyright: ignore[reportPrivateUsage]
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
    assert earlier_turn_records(messages, groups) == 3

    records = BackgroundRecords.capture(messages)

    marked = [m for m in records.messages if m.additional_properties.get(TURN_START_KEY)]
    assert len(marked) == 1
    projected = consolidatable_record_groups(records.messages)
    assert len(projected) == len(groups)
    assert earlier_turn_records(records.messages, projected) == 3


def test_records_all_in_the_current_turn_have_no_earlier_side() -> None:
    messages = _two_turns(0, 4)
    groups = consolidatable_record_groups(messages)

    assert earlier_turn_records(messages, groups) == 0
    records = BackgroundRecords.capture(messages)
    assert not any(m.additional_properties.get(TURN_START_KEY) for m in records.messages)
    assert (
        earlier_turn_records(records.messages, consolidatable_record_groups(records.messages)) == 0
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


@pytest.mark.parametrize("turn_between", [False, True])
async def test_the_batch_taken_across_same_tool_runs_stays_within_the_turn(
    turn_between: bool,
) -> None:
    """Same-tool runs are a preference a sweep may cross; the turn boundary is not."""
    from test_record_budget import _body, _history, _strategy
    from test_record_merge_limits import _tool_then_record

    from maf_compaction._composed import _numbered_records  # pyright: ignore[reportPrivateUsage]
    from maf_compaction._summary_input import summary_input_tokens

    large = _body(0) + " and its full listing" * 200
    messages = _history(0)
    closing = messages.pop()
    for index, tool in enumerate(["docs_search", "docs_search", "file_write"]):
        if turn_between and tool == "file_write":
            messages.append(Message(role="user", contents=["Now write it."], message_id="turn"))
        messages += _tool_then_record(
            index,
            tool,
            None if tool == "file_write" else large.replace("lookup_0", f"lookup_{index}"),
        )
    if not turn_between:
        messages.append(closing)
    summarizer = _Summarizer()
    strategy = _strategy(summarizer, budget=1_000_000, share=0.001, cap=None)
    strategy.record_request_input_tokens = summary_input_tokens(
        strategy.merge_prompt,
        _numbered_records([large.replace("lookup_0", "lookup_1"), _body(2)]),
        tokenizer=strategy.tokenizer,
    )

    merged = await strategy._merge_batches(messages, None, 0.001)

    assert merged is not turn_between
    assert len(summarizer.merges) == (0 if turn_between else 1)


def _user_summary(message_id: str) -> Message:
    """A user summary as a pass writes one: the user role, the marker text and source links."""
    from agent_framework._compaction import (
        GROUP_ANNOTATION_KEY,
        SUMMARY_OF_GROUP_IDS_KEY,
        SUMMARY_OF_MESSAGE_IDS_KEY,
    )

    from maf_compaction._artifacts import USER_SUMMARY_MARKER

    summary = Message(
        role="user", contents=[USER_SUMMARY_MARKER + " A summary."], message_id=message_id
    )
    summary.additional_properties[GROUP_ANNOTATION_KEY] = {
        SUMMARY_OF_MESSAGE_IDS_KEY: ["earlier"],
        SUMMARY_OF_GROUP_IDS_KEY: ["earlier"],
    }
    return summary


def test_a_user_summary_after_the_turns_user_message_does_not_start_a_turn() -> None:
    """The turn starts at the last message the host handed as the user's, not a pass's insert."""
    from maf_compaction._artifacts import is_user_summary
    from maf_compaction._background_records import turn_start

    messages = _two_turns(2, 3)
    summary = _user_summary("summary")
    assert is_user_summary(summary)
    last_record = consolidatable_record_groups(messages)[-1]
    messages.insert(int(last_record["start_index"]), summary)
    _size(messages)
    groups = consolidatable_record_groups(messages)

    assert messages[turn_start(messages) or 0].message_id == "turn"
    assert earlier_turn_records(messages, groups) == 2
    records = BackgroundRecords.capture(messages)
    projected = consolidatable_record_groups(records.messages)
    assert earlier_turn_records(records.messages, projected) == 2


def test_a_remembered_answer_whose_window_crosses_the_turn_boundary_is_dropped() -> None:
    """An answer remembered before batches stopped at the boundary must not apply across it."""
    from maf_compaction import _record_replay as replay_module
    from maf_compaction._merge_coverage import LossyMerge

    strategy = _configured(merge_coverage_floor=0.7)
    messages = _two_turns(2, 2)
    groups = consolidatable_record_groups(messages)
    crossing = LossyMerge(replay_module.source_key(messages, groups[1:3]) or "", 2, "x", 4, 3)
    within = LossyMerge(replay_module.source_key(messages, groups[2:4]) or "", 2, "y", 4, 3)
    strategy._merge_coverage.remember(crossing)
    strategy._merge_coverage.remember(within)

    matches = strategy._lossy_merge_matches(messages)

    assert [answer for _, answer in matches] == [within]
    assert strategy._merge_coverage.answers == [within]


def test_a_harder_rewrite_takes_records_from_the_oldest_records_side_only() -> None:
    strategy = _configured()
    prompt = strategy.merge_prompt

    one_earlier, _ = strategy._bounded_records(_two_turns(1, 3), prompt)
    all_current, _ = strategy._bounded_records(_two_turns(0, 3), prompt)
    two_earlier, _ = strategy._bounded_records(_two_turns(2, 3), prompt)

    assert (len(one_earlier), len(all_current), len(two_earlier)) == (1, 3, 2)


async def test_a_pending_split_child_that_crosses_the_turn_boundary_is_not_resumed() -> None:
    """A child saved before batches stopped at the boundary is dropped and selected afresh."""
    from test_parallel_record_merges import RateLimit, _batch_size, configured
    from test_record_budget import _VALUE, _history

    class LimitedSplit(_Summarizer):
        limited = True

        async def get_response(self, messages: list[Message], **kwargs: object) -> object:
            body = messages[-1].text or ""
            if self.limited and "VAL-000-0" in body and _batch_size(body) <= 2:
                raise RateLimit()
            return await super().get_response(messages, **kwargs)

    model = LimitedSplit(
        merge=lambda body: (
            _VALUE.findall(body)[0]
            if "VAL-000-0" in body and _batch_size(body) > 2
            else " ".join(sorted(set(_VALUE.findall(body))))
        )
    )
    strategy = configured(model)
    messages = _history(8)
    assert await strategy._merge_batches(messages, None, 0.001)
    assert strategy._pending_merges
    # The turn now starts inside the pending child: after record 0, before record 1.
    messages.pop()
    second = next(
        index
        for index, message in enumerate(messages)
        if any(getattr(content, "call_id", None) == "rec1" for content in message.contents)
    )
    messages.insert(second, Message(role="user", contents=["Go on."], message_id="turn"))
    _size(messages)
    model.limited = False
    asked = len(model.merges)

    await strategy._merge_batches(messages, None, 0.001)

    crossing = [
        body
        for body in model.merges[asked:]
        if "VAL-000-0" in body and any(f"VAL-00{index}-0" in body for index in range(1, 8))
    ]
    assert not crossing, "record 0 is the only one before the turn and merges with none after it"
