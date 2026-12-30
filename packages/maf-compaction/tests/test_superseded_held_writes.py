"""A prepared record write over calls the superseded-resource stage replaced since (#3735).

A write is bound to what the summarizer was shown. The stage can later replace a read a newer
change made stale, or a result repeating a newer one, with its notice, and leave a write's
superseded content arguments out of its call. Those are the package's own replacements: the
write is still taken in. Any other difference still discards it.
"""

from __future__ import annotations

from copy import deepcopy

import pytest
from agent_framework import Content, Message
from agent_framework._compaction import group_messages, set_excluded
from test_background_record_merges import running
from test_merge_cache_timing import CACHE_SECONDS, NOW
from test_record_budget import _size, _Summarizer, _tool_group
from test_repeated_results import TOOL as REPEATED_TOOL
from test_repeated_results import _read as _repeated_read
from test_summarizer_records import _GROUPS, _SPLIT_INPUT, _record_of, _stopped, _written
from test_summarizer_records import _history as _write_history
from test_superseded import (
    OMIT_TOOLS,
    READ,
    _arguments_of,
    _read,
    _result_of,
    _stale,
    _strategy,
    _write,
)

from maf_compaction import (
    SUPERSEDED_RESULT_TEMPLATE,
    SupersededResourceCompactionStrategy,
    maf_file_access_succeeded,
    observe_record_merges,
)
from maf_compaction import (
    is_superseded_stand_in as _is_stand_in,
)
from maf_compaction._carryover import REPLACED_SOURCES_KEY
from maf_compaction._composed import _RecordMergeWork
from maf_compaction._summarizer_records import PreparedWrite

pytestmark = pytest.mark.anyio

#: What a host might put in a result itself, worded as the stage words its stand-in.
_LOOKS_LIKE_A_STAND_IN = SUPERSEDED_RESULT_TEMPLATE.format(call_id="w2")


def _prepared(messages: list[Message]) -> tuple[PreparedWrite, list[dict]]:
    batch = [group for group in group_messages(messages) if group["kind"] == "tool_call"]
    return PreparedWrite.capture(messages, batch, "Read a.txt and wrote it twice.", False), batch


def _edited_files() -> list[Message]:
    """A write, a read of what it wrote, and a later whole write that makes both out of date."""
    return [*_write("w1"), *_read("r1"), *_write("w2")]


def test_a_write_is_taken_in_after_the_stage_replaced_a_stale_read_and_omitted_arguments():
    messages = _edited_files()
    write, batch = _prepared(messages)

    assert _strategy().apply(messages)
    assert _stale(messages, "r1", by="w2"), "the premise: the read is now a stand-in"
    assert "content" not in _arguments_of(messages, "w1"), "the premise: arguments omitted"
    assert write.matching_batch(messages, batch) == batch


def test_a_write_is_taken_in_after_the_stage_pointed_a_result_at_a_newer_identical_one():
    messages = [*_repeated_read("a"), *_repeated_read("b")]
    write, batch = _prepared(messages)

    assert SupersededResourceCompactionStrategy([REPEATED_TOOL]).apply(messages)
    assert _result_of(messages, "a").result.startswith("[Identical result"), "the premise"
    assert write.matching_batch(messages, batch) == batch


def test_a_result_the_host_changed_to_read_like_a_stand_in_still_discards_the_write():
    messages = _edited_files()
    write, batch = _prepared(messages)
    result = _result_of(messages, "r1")
    result.result = _LOOKS_LIKE_A_STAND_IN
    result.items = None

    assert write.matching_batch(messages, batch) == []
    assert write.mismatch(messages, batch) == ("sources_edited", len(batch))


def test_a_result_changed_beside_a_stage_replacement_still_discards_the_write():
    messages = _edited_files()
    write, batch = _prepared(messages)
    assert _strategy().apply(messages)
    _result_of(messages, "w2").result = "File 'a.txt' written, then reverted."

    assert write.matching_batch(messages, batch) == []
    assert write.mismatch(messages, batch) == ("sources_edited", len(batch))


def test_a_stand_in_the_host_rewrote_afterwards_still_discards_the_write():
    messages = _edited_files()
    write, batch = _prepared(messages)
    assert _strategy().apply(messages)
    _result_of(messages, "r1").result = "value=" + "x" * 400

    assert write.matching_batch(messages, batch) == []
    assert write.mismatch(messages, batch) == ("sources_edited", len(batch))


def _call_of(messages: list[Message], call_id: str):
    return next(
        content
        for message in messages
        for content in message.contents
        if content.type == "function_call" and content.call_id == call_id
    )


def test_a_kept_argument_the_host_changed_before_the_stage_omitted_content_discards():
    messages = _edited_files()
    write, batch = _prepared(messages)
    call = _call_of(messages, "w1")
    call.arguments = {**_arguments_of(messages, "w1"), "overwrite": False}

    assert _strategy().apply(messages)
    assert "content" not in _arguments_of(messages, "w1"), "the premise: arguments omitted"
    assert write.matching_batch(messages, batch) == []
    assert write.mismatch(messages, batch) == ("sources_edited", len(batch))


def test_a_result_the_host_corrected_before_the_stage_replaced_it_discards():
    messages = _edited_files()
    write, batch = _prepared(messages)
    _result_of(messages, "r1").result = "value=" + "w" * 400

    assert _strategy().apply(messages)
    assert _stale(messages, "r1", by="w2"), "the premise: the corrected read is a stand-in"
    assert write.matching_batch(messages, batch) == []
    assert write.mismatch(messages, batch) == ("sources_edited", len(batch))


def test_items_the_host_changed_under_a_stand_in_discard():
    messages = _edited_files()
    result = _result_of(messages, "r1")
    result.items = [Content.from_text(result.result)]
    write, batch = _prepared(messages)
    assert _strategy().apply(messages)
    assert _stale(messages, "r1", by="w2"), "the premise"
    result.items = [Content.from_text("value=" + "x" * 400)]

    assert write.matching_batch(messages, batch) == []
    assert write.mismatch(messages, batch) == ("sources_edited", len(batch))


def test_a_stand_in_without_the_record_of_what_it_replaced_discards():
    messages = _edited_files()
    write, batch = _prepared(messages)
    assert _strategy().apply(messages)
    for message in messages:
        message.additional_properties.pop(REPLACED_SOURCES_KEY, None)

    assert write.matching_batch(messages, batch) == []
    assert write.mismatch(messages, batch) == ("sources_edited", len(batch))


def test_a_write_taken_between_two_notices_is_taken_in_once_the_stage_points_it_elsewhere():
    messages = [*_repeated_read("a"), *_repeated_read("b")]
    stage = SupersededResourceCompactionStrategy([REPEATED_TOOL])
    assert stage.apply(messages)
    assert "call b." in _result_of(messages, "a").result, "the premise: a points at b"
    write, batch = _prepared(messages[:2])
    for message in messages[2:]:
        set_excluded(message, excluded=True, reason="test")
    messages += _repeated_read("c")

    assert stage.apply(messages)
    assert "call c." in _result_of(messages, "a").result, "the premise: a now points at c"
    assert write.matching_batch(messages, batch) == batch


def test_a_notice_item_the_host_turned_into_another_type_discards():
    messages = _edited_files()
    result = _result_of(messages, "r1")
    result.items = [Content.from_text(result.result)]
    write, batch = _prepared(messages)
    assert _strategy().apply(messages)
    notice = _result_of(messages, "r1").result
    result.items = [Content.from_text_reasoning(text=notice)]

    assert write.matching_batch(messages, batch) == []
    assert write.mismatch(messages, batch) == ("sources_edited", len(batch))


def _shared_reads() -> list[Message]:
    """Two reads under one call id, each result naming its call by its own id, then a write."""
    calls = Message(
        role="assistant",
        contents=[
            Content.from_function_call(call_id="call_0", name=READ, arguments={"file_name": name})
            for name in ("a.txt", "b.txt")
        ],
        message_id="calls",
    )
    results = Message(
        role="tool",
        contents=[
            Content.from_function_result(call_id="call_0", result=f"value={'v' * 400} {name}")
            for name in ("a.txt", "b.txt")
        ],
        message_id="results",
    )
    for call, result, own in zip(calls.contents, results.contents, "xy", strict=True):
        call.id = result.id = own
    return [calls, results, *_write("w1"), *_write("w2", "b.txt")]


def test_results_under_a_shared_call_id_both_replaced_still_match():
    messages = _shared_reads()
    write, batch = _prepared(messages)

    assert _strategy().apply(messages)
    assert all(_is_stand_in(c.result) for c in messages[1].contents), "the premise"
    assert write.matching_batch(messages, batch) == batch


def test_replaced_results_under_a_shared_call_id_that_traded_ids_discard():
    messages = _shared_reads()
    write, batch = _prepared(messages)
    assert _strategy().apply(messages)
    first, second = messages[1].contents
    first.id, second.id = second.id, first.id

    assert write.matching_batch(messages, batch) == []
    assert write.mismatch(messages, batch) == ("sources_edited", len(batch))


async def test_a_held_write_over_a_read_a_later_write_made_stale_is_applied(monkeypatch):
    monkeypatch.setattr("maf_compaction._composed.time", lambda: NOW)
    messages = [
        *_write_history()[:2],
        *_write("w1"),
        *_read("r1", body="code=CODE-0090 " + "x" * 400),
        *_write_history()[2:],
    ]
    strategy = _stopped(
        _Summarizer(rewrite=_record_of),
        budget=_size(messages) + 60,
        resource_tools=OMIT_TOOLS,
        resource_succeeded=maf_file_access_succeeded,
    )
    strategy.user_turns.max_summary_input_tokens = _SPLIT_INPUT
    work = _RecordMergeWork()
    work.bind(strategy, None)
    call, result = _tool_group(_GROUPS)
    events: list[tuple[str, object]] = []
    with observe_record_merges(lambda _p, event, data: events.append((event, data.get("reason")))):
        await strategy(messages)
        await work.start([call])
        await running(work)
        held = [item for item in work._ready if isinstance(item, PreparedWrite)]
        assert held, "the premise: a write was prepared"
        strategy.merge_cache_seconds = CACHE_SECONDS
        strategy.last_call_at = NOW - 1
        await strategy._apply_ready_merges([*deepcopy(messages), call, result], over=False)
        assert ("write_deferred", "warm_cache") in events, "the premise: the write was held"
        following = [*messages, call, result, *_write("w2")]
        strategy.last_call_at = NOW - CACHE_SECONDS
        await strategy(following)
    await work.close()

    assert _stale(following, "r1", by="w2"), "the premise: the read it covers is now a stand-in"
    assert ("write_applied", "cold_cache") in events
    assert ("write_discarded", "sources_edited") not in events
    assert "CODE-0090" in " ".join(m.text for m in _written(following))


def test_an_unchanged_batch_still_matches():
    messages = _edited_files()
    write, batch = _prepared(messages)

    assert write.matching_batch(deepcopy(messages), batch) == batch
