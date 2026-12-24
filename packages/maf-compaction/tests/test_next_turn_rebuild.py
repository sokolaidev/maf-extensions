"""Records written in a run, and writes held past it, on the next turn's rebuilt list.

During a run the framework gives each call, and the result that answers it, an id of its own,
and a call's arguments are a mapping. A list rebuilt from a client's history for the next turn
holds none of that: no such ids, arguments as JSON, new message ids on the calls and no host
metadata on the results. The same calls and results must still find what was written for them.
"""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from agent_framework import Message
from agent_framework._compaction import group_messages
from test_background_record_merges import running
from test_merge_cache_timing import CACHE_SECONDS, NOW
from test_record_budget import _size, _Summarizer, _tool_group
from test_summarizer_records import _GROUPS, _record_of, _stopped, _written
from test_summarizer_records import _history as _write_history

from maf_compaction import observe_record_merges
from maf_compaction._composed import _RecordMergeWork
from maf_compaction._summarizer_records import PreparedWrite, unique_tool_groups

pytestmark = pytest.mark.anyio

#: The prefix the framework gives the id it mints for each call of a run.
_RUN_ID_PREFIX = "af-call-"
#: Host metadata a run's result carries and a rebuilt list does not.
_HOST_METADATA = {"_meta": {"host": True}}
#: What the next turn's history holds in place of a result that was replaced since.
_REPLACED_RESULT = "Result removed; call the tool again."


def _in_run(messages: list[Message]) -> list[Message]:
    """The list as a run holds it."""
    for message in messages:
        for content in message.contents:
            if content.type in ("function_call", "function_result") and content.call_id:
                content.id = _RUN_ID_PREFIX + content.call_id
            if content.type == "function_call" and isinstance(content.arguments, str):
                content.arguments = json.loads(content.arguments or "{}")
            if content.type == "function_result":
                content.additional_properties = deepcopy(_HOST_METADATA)
    return messages


def _rebuilt(messages: list[Message]) -> list[Message]:
    """The list as the next turn is handed it."""
    rebuilt = deepcopy(messages)
    for message in rebuilt:
        calls = False
        for content in message.contents:
            if content.type not in ("function_call", "function_result"):
                continue
            content.id = None
            if content.type == "function_call":
                calls = True
                if not isinstance(content.arguments, str):
                    content.arguments = json.dumps(content.arguments)
            else:
                content.additional_properties = {}
        if calls and message.message_id:
            message.message_id = f"rebuilt-{message.message_id}"
    return rebuilt


async def _next_turn(monkeypatch, *, held: bool, edit=None):
    """Prepare a write in a run, apply it now or hold it, and run the next turn's first pass."""
    monkeypatch.setattr("maf_compaction._composed.time", lambda: NOW)
    messages = _in_run(_write_history())
    strategy = _stopped(_Summarizer(rewrite=_record_of), budget=_size(messages) + 60)
    strategy.user_turns.max_summary_input_tokens = 650
    work = _RecordMergeWork()
    work.bind(strategy, None)
    call, result = _in_run(list(_tool_group(_GROUPS)))
    events: list[tuple[str, object]] = []
    with observe_record_merges(lambda _p, event, data: events.append((event, data.get("reason")))):
        await strategy(messages)
        await work.start([call])
        await running(work)
        assert any(isinstance(item, PreparedWrite) for item in work._ready)
        outgoing = [*deepcopy(messages), call, result]
        strategy.merge_cache_seconds = CACHE_SECONDS
        strategy.last_call_at = NOW - 1 if held else NOW - CACHE_SECONDS
        await strategy._apply_ready_merges(outgoing, over=False)
        written_in_run = len(_written(outgoing))
        following = _rebuilt([*messages, call, result])
        if edit is not None:
            edit(following)
        strategy.last_call_at = NOW - CACHE_SECONDS
        await strategy(following)
    await work.close()
    return written_in_run, following, events


async def test_a_record_written_in_a_run_is_replayed_on_the_next_turns_rebuilt_list(monkeypatch):
    written_in_run, following, _ = await _next_turn(monkeypatch, held=False)

    assert written_in_run > 0
    assert len(_written(following)) == written_in_run


async def test_a_write_held_past_a_run_is_applied_on_the_next_turns_rebuilt_list(monkeypatch):
    written_in_run, following, events = await _next_turn(monkeypatch, held=True)

    assert written_in_run == 0, "the premise: the cache was warm, so the write was held"
    assert ("write_deferred", "warm_cache") in events
    assert _written(following)
    assert not any(event == "write_discarded" for event, _ in events)


async def test_a_held_write_is_discarded_once_a_result_it_read_was_replaced(monkeypatch):
    def replace(messages: list[Message]) -> None:
        for message in messages:
            for content in message.contents:
                if content.type == "function_result":
                    content.result = _REPLACED_RESULT
                    content.items = None

    _, following, events = await _next_turn(monkeypatch, held=True, edit=replace)

    assert ("write_discarded", "sources_edited") in events
    assert not _written(following)


def _shared_call_id_group(first: str, second: str) -> list[Message]:
    """Two calls under one call id, each result naming the call it answers by its own id."""
    calls = [
        {
            "type": "function_call",
            "id": own,
            "call_id": "call_0",
            "name": "search",
            "arguments": query,
        }
        for own, query in (("x", '{"q": "scale rules"}'), ("y", '{"q": "limits"}'))
    ]
    results = [
        {"type": "function_result", "id": own, "call_id": "call_0", "result": text}
        for own, text in ((first, "Scales on demand."), (second, "Ten replicas at most."))
    ]
    return [
        Message(role="user", contents=["Look both up."], message_id="task"),
        Message(role="assistant", contents=calls, message_id="calls"),
        Message(role="tool", contents=results, message_id="results"),
    ]


def test_a_held_write_is_discarded_once_results_under_a_shared_call_id_answer_the_other_call():
    made = _shared_call_id_group("x", "y")
    batch = [group for group in group_messages(made) if group["kind"] == "tool_call"]
    write = PreparedWrite.capture(made, batch, "Both searches.", incomplete=False)
    same, swapped = deepcopy(made), _shared_call_id_group("y", "x")

    assert write.matching_batch(same, batch) == batch
    assert set(unique_tool_groups(swapped)) == set(write.calls), "the premise: the same calls"
    assert write.matching_batch(swapped, batch) == []
    assert write.mismatch(swapped, batch) == ("sources_edited", 1)
