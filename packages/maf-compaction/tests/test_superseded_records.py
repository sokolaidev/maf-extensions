"""Measuring what standing records say about resources a later call changed (#3429)."""

from __future__ import annotations

import logging
from copy import deepcopy
from typing import Any

import pytest
from agent_framework import Message
from agent_framework._compaction import annotate_message_groups, group_messages, set_excluded
from test_superseded import TOKENIZER, _on, _read, _slice, _strategy, _write

from maf_compaction._record_replay import RECORD_ANCHOR_EXCLUDE_REASON
from maf_compaction._superseded_records import SupersededRecordReads, superseded_record_reads
from maf_compaction._toolsummary import (
    RECORD_CITES_KEY,
    RECORD_DROP_EXCLUDE_REASON,
    active_record_groups,
    build_record_message,
    drop_record_groups,
    tool_group_key,
)

_OLD = "alpha-111 alpha-222"
_KEPT = "beta-333 beta-444"
_LINE = "Compaction superseded record reads:"


def _covered(*groups: list[Message]) -> list[Message]:
    messages = [message for group in groups for message in group]
    for message in messages:
        set_excluded(message, excluded=True, reason=RECORD_ANCHOR_EXCLUDE_REASON)
    return messages


def _measure(messages: list[Message], edits: Any = ()) -> SupersededRecordReads | None:
    annotate_message_groups(messages)
    before = deepcopy([message.to_dict() for message in messages])
    found = superseded_record_reads(messages, _strategy(), TOKENIZER, edits)
    assert [message.to_dict() for message in messages] == before
    return found


def test_a_later_write_supersedes_the_read_a_record_covers() -> None:
    text = f"a.txt: {_OLD}; b.txt: {_KEPT}"
    found = _measure(
        [
            *_covered(_read("r1", body=_OLD), _read("r2", "b.txt", body=_KEPT)),
            build_record_message(text),
            *_write("w1"),
        ]
    )
    assert found is not None
    assert (found.records, found.standing, found.reads, found.covered) == (1, 1, 1, 2)
    assert found.record_tokens == TOKENIZER.count_tokens(text)
    assert 0 < found.estimated_tokens < found.record_tokens


def test_words_another_covered_call_also_holds_are_not_estimated_as_freed() -> None:
    found = _measure(
        [
            *_covered(_read("r1", body=_OLD), _read("r2", "b.txt", body=_OLD)),
            build_record_message(_OLD),
            *_write("w1"),
        ]
    )
    assert found is not None
    assert (found.reads, found.estimated_tokens) == (1, 0)


@pytest.mark.parametrize(
    "later",
    [[], _slice("s1"), _write("w1", ok=False), _write("w1", "b.txt")],
    ids=["newest", "slice", "failed-write", "other-file"],
)
def test_a_current_read_is_not_counted(later: list[Message]) -> None:
    found = _measure(
        [*_covered(_read("r1", body=_OLD)), build_record_message(_OLD), *deepcopy(later)]
    )
    assert found == SupersededRecordReads(0, 1, 0, 1, 0, 0)


def test_a_write_itself_behind_a_later_record_still_supersedes() -> None:
    found = _measure(
        [
            *_covered(_read("r1", body=_OLD)),
            build_record_message(_OLD),
            *_covered(_write("w1"), _read("r2", "b.txt", body=_KEPT)),
            build_record_message(_KEPT),
        ]
    )
    assert found is not None
    assert (found.records, found.standing, found.reads, found.covered) == (1, 2, 1, 2)
    assert found.record_tokens == TOKENIZER.count_tokens(_OLD)


def test_a_read_behind_a_dropped_record_is_not_charged_to_the_next_one() -> None:
    dropped = build_record_message(_OLD)
    set_excluded(dropped, excluded=True, reason=RECORD_DROP_EXCLUDE_REASON)
    found = _measure(
        [
            *_covered(_read("r1", body=_OLD)),
            dropped,
            *_covered(_read("r2", "b.txt", body=_KEPT)),
            build_record_message(_KEPT),
            *_write("w1"),
        ]
    )
    assert found == SupersededRecordReads(0, 1, 0, 1, 0, 0)


def test_nothing_is_measured_without_a_record_over_a_read() -> None:
    assert _measure([*_read("r1"), *_write("w1")]) is None
    assert _measure([build_record_message(_OLD), *_read("r1"), *_write("w1")]) is None


def _recorded() -> list[Message]:
    return [
        Message(role="user", contents=["Edit a.txt."], message_id="u0"),
        *_covered(_read("r1", body=_OLD)),
        build_record_message(_OLD),
        *_write("w1"),
    ]


@pytest.mark.anyio
async def test_a_stored_pass_logs_the_measurement_once(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="maf_compaction"):
        await _on().compact_stored(_recorded())
    lines = [line for line in caplog.messages if line.startswith(_LINE)]
    assert len(lines) == 1
    assert "records=1 of 1, reads=1 of 1" in lines[0]


@pytest.mark.anyio
async def test_a_failed_measurement_does_not_fail_the_stored_pass(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_: Any) -> None:
        raise ValueError("secret")

    monkeypatch.setattr("maf_compaction._composed.superseded_record_reads", fail)
    with caplog.at_level(logging.WARNING, logger="maf_compaction"):
        await _on().compact_stored(_recorded())
    assert "could not measure" not in caplog.text, "nothing is measured with INFO off"
    with caplog.at_level(logging.INFO, logger="maf_compaction"):
        await _on().compact_stored(_recorded())
    assert "could not measure superseded record reads (ValueError)" in caplog.text
    assert "secret" not in caplog.text


def _merged_past_a_held_record(text: Any) -> tuple[list[Message], Any]:
    """Records of a.txt and c.txt merged into ``text`` across the record of b.txt."""
    messages: list[Message] = []
    for name, body in (("a", _OLD), ("b", _KEPT), ("c", "gamma-555")):
        record = build_record_message(body)
        record.message_id = f"rec-{name}"
        messages += [*_covered(_read(f"r-{name}", f"{name}.txt", body=body)), record]
    messages += _write("w1")
    annotate_message_groups(messages)
    strategy = _on()
    first, _, last = active_record_groups(messages)
    edit = strategy._record_edit(messages, [first, last], text)
    strategy.tool_results.consolidate_records(messages, [first, last], text)
    return messages, edit


def test_a_merge_past_a_held_record_takes_its_sources_reads_with_it() -> None:
    merged = f"{_OLD} gamma-555"
    messages, edit = _merged_past_a_held_record(merged)
    found = _measure(messages, [edit])
    assert found is not None
    assert (found.records, found.standing, found.reads, found.covered) == (1, 2, 1, 3)
    assert found.record_tokens == TOKENIZER.count_tokens(merged)
    assert found.estimated_tokens > 0

    drop_record_groups(messages, active_record_groups(messages)[-1:])
    assert _measure(messages, [edit]) == SupersededRecordReads(0, 1, 0, 1, 0, 0)


def test_each_part_of_a_split_merge_carries_the_read_and_it_counts_once() -> None:
    messages, edit = _merged_past_a_held_record([_OLD, "gamma-555"])
    found = _measure(messages, [edit])
    assert found is not None
    assert (found.records, found.standing, found.reads, found.covered) == (2, 3, 1, 3)


def test_a_merge_of_a_merged_record_is_followed_to_the_last_one() -> None:
    messages, first = _merged_past_a_held_record(f"{_OLD} gamma-555")
    strategy, text = _on(), f"{_OLD} {_KEPT} gamma-555"
    annotate_message_groups(messages)
    groups = active_record_groups(messages)
    second = strategy._record_edit(messages, groups, text)
    strategy.tool_results.consolidate_records(messages, groups, text)
    found = _measure(messages, [first, second])
    assert found is not None
    assert (found.records, found.standing, found.reads, found.covered) == (1, 1, 1, 3)
    assert found.record_tokens == TOKENIZER.count_tokens(text)


def _covered_by_the_second_record(later: Message) -> list[Message]:
    earlier = build_record_message("the lookups all completed.")
    return [*_covered(_read("r1", body=_OLD)), earlier, later, *_write("w1")]


@pytest.mark.parametrize("marked", [False, True], ids=["quoted", "marked"])
def test_a_read_the_next_record_left_uncovered_counts_for_the_later_one(marked: bool) -> None:
    text = "a.txt was read." if marked else _OLD
    later = build_record_message(text)
    messages = _covered_by_the_second_record(later)
    if marked:
        annotate_message_groups(messages)
        key = tool_group_key(messages, group_messages(messages)[0])
        later.additional_properties[RECORD_CITES_KEY] = [key]
    found = _measure(messages)
    assert found is not None
    assert (found.records, found.standing, found.reads, found.covered) == (1, 2, 1, 1)
    assert found.record_tokens == TOKENIZER.count_tokens(text)

    drop_record_groups(messages, active_record_groups(messages)[:1])
    kept = _measure(messages)
    assert kept is not None
    assert (kept.records, kept.standing, kept.reads) == (1, 1, 1)
