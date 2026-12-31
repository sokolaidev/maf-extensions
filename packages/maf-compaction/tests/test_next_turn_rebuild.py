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
from agent_framework._compaction import EXCLUDED_KEY, group_messages
from test_background_record_merges import running
from test_merge_cache_timing import CACHE_SECONDS, NOW
from test_record_budget import _size, _Summarizer, _tool_group
from test_restored_records import _stack
from test_summarizer_records import _GROUPS, _SPLIT_INPUT, _record_of, _stopped, _written
from test_summarizer_records import _history as _write_history
from test_superseded import OMIT_TOOLS, _read, _reasoning, _write
from test_toolsummary import _TABLE_HEADER, _quota_rows

from maf_compaction import maf_file_access_succeeded, observe_record_merges
from maf_compaction._composed import _RecordMergeWork
from maf_compaction._summarizer_records import PreparedWrite, passed_over_key, unique_tool_groups
from maf_compaction._toolsummary import RECORD_CITES_KEY, active_record_groups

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


def _legacy_strategy(summarizer: _Summarizer):
    """Restore a record written by 0.44.0 for the last two of three groups in one batch."""
    strategy = _stopped(summarizer, budget=10_000)
    state = strategy.session_state()
    keys = [
        "dd68af4e1abe16e4cc951f672b8ed55b5a6c030eccf531237ed290b4c72028b3",
        "6ee920f139ab58f76ae2c2c811556f50131cd2c4928a4e56b354a84fd071efb5",
        "3312aabfda35d1ca618b2b80e2b1a9ffffd51b850893a2c315128e591e0dd04d",
    ]
    state["written_records"] = [
        {
            "anchor": keys[2],
            "text": "lookup_1 returned CODE-0001. lookup_2 returned CODE-0002.",
            "tools": ["lookup_1", "lookup_2"],
            "source_calls": keys,
            "source_digest": "4f68c50008b7e4f6f829c8c18d15c8702daf978c0dd08c33020be7d030ef2a2a",
            "cites": [
                [keys[1], "e096495b52cd2be4644a0a08903203268724be7007c0695d01d86a7ca8e0b0fd"],
                [keys[2], "5bf3687fde7d8ff973979e65549a09a66f7c8683719a4a092c05663ef34690f9"],
            ],
        }
    ]
    strategy.restore_session_state(state)
    return strategy


async def test_an_occurrence_keyed_record_survives_upgrade_and_the_next_restore():
    summarizer = _Summarizer()
    strategy = _legacy_strategy(summarizer)
    original = _in_run(_write_history(3))
    keys = list(unique_tool_groups(original))
    for messages in (deepcopy(original), _rebuilt(original)):
        await strategy(messages)
        (output,) = _written(messages)
        assert output.text.endswith("lookup_1 returned CODE-0001. lookup_2 returned CODE-0002.")
        assert output.additional_properties[RECORD_CITES_KEY] == keys[1:]
        (record,) = strategy._written_records.values()
        assert strategy._written_records[keys[2]] is record
        assert output.message_id == record.record_id
        assert record.source_calls == tuple(keys)
        assert record.occurrences == (("call2", ("af-call-call2",)),)
        assert record.marks_on(messages) == keys[1:]
        assert list(record.verified_inputs(messages, unique_tool_groups(messages))) == messages[2:8]
        assert not strategy._replay_written_records(messages)
        state = json.loads(json.dumps(strategy.session_state()))
        strategy = _stopped(summarizer, budget=10_000)
        strategy.restore_session_state(state)
    assert not summarizer.requests


@pytest.mark.parametrize("edited", [False, True])
async def test_upgrade_restores_coverage_below_the_trigger_even_after_a_saved_edit(edited):
    state = _legacy_strategy(_Summarizer()).session_state()
    original = _write_history(3)
    _in_run(original[4:8] if edited else original)
    prefix = "6386db257fd87e275d1ae4a24cf8d57b863ec70c960a1a002983db70106a86c8"
    if edited:
        original[2:4] = _read("read")
        original[-1:-1] = _write("write")
        record = state["written_records"][0]
        record["source_calls"][0] = (
            "5fbfd56a9a304c040f93a63a83c4fb00475b943cd36db4d767bb40038fcad72c"
        )
        record["source_digest"] = "2eee2132a5a9416096ea15c42278f7f96111a1a8331eaee3fd5b3d3168a775b4"
        prefix = "155c3c4c1a5664cc6fa002334a9e9710bbf5fff3205d1fb81a47f4bd8a5bac6f"
        state["decisions"]["resource_edits"] = [
            [
                '["result", "result-read", 0, "read", "418c80f33ba8c0f463d48b249e1d8adcab91fe51a23517ee346090f50442114d"]',
                "write",
            ]
        ]
    state["decisions"]["records"]["covered"] = [[4, prefix, [1, 2]]]
    for _ in range(2):
        messages = deepcopy(original)
        strategy = _stopped(
            _Summarizer(),
            budget=10_000_000,
            resource_tools=OMIT_TOOLS,
            resource_succeeded=maf_file_access_succeeded,
        )
        strategy.restore_session_state(state)
        await strategy(messages)
        assert len(_written(messages)) == 1
        assert [m.message_id for m in messages if m.additional_properties.get(EXCLUDED_KEY)] == [
            "c1",
            "r1",
            "c2",
            "r2",
        ]
        state = json.loads(json.dumps(strategy.session_state()))


async def test_upgrade_retries_each_writer_on_the_table_left_by_earlier_coverage():
    rows = _quota_rows(count=180)
    original = [Message("system", "Compare.", message_id="sys"), *_tool_group(0)]
    original[2].contents[0].result = _TABLE_HEADER + "".join(rows)
    snapshot = _stack(1_000_000, "shed").to_dict()
    state = snapshot["strategy"]
    state["written_records"] = []
    state["decisions"]["records"]["covered"] = []
    # The 0.44.0 writers each saw five fewer rows and covered one additional lookup.
    for index, (anchor, digest, prefix, table) in enumerate(
        [
            (
                "6ee920f139ab58f76ae2c2c811556f50131cd2c4928a4e56b354a84fd071efb5",
                "79b694ed776e26e35b70d2e20f50529e83d1f87ae1d62eebfc232614974f1f5f",
                "0576f30374d2aa5b7fcc6728653165a24c50118f43e37211b411fecbedd1df4f",
                "7c4d0d2b2c4d836c4373dbe33d5fc9a8de9dfb50637034e9039e800b8ea103f2",
            ),
            (
                "3312aabfda35d1ca618b2b80e2b1a9ffffd51b850893a2c315128e591e0dd04d",
                "f5a56c47645dd441c50c4c609d652e1ecd02a9890d820d64181d4259e78ad91a",
                "8e70984d6ac5ce22743cefc9ac7b427afb9f7f0fc71404e19a4e15a30e68c662",
                "cd64817bb074a0afa7112b7068e4e86d0a073b103591ff84f9c01d9acbedff21",
            ),
            (
                "0d5879f0190cc25ba3ad037b2a492222c0aa473d8248037c72d1808f42af682a",
                "dbff6485d978706569f25a610b48bcc38b913bfd204371f991317739bc2f195d",
                "1309cd9dbd5aa5085e189ee8a74c1ccd2a077a740f781d8ba3dd06acc47a80c5",
                "d55ee882dc1ac2eecc3aa7cae634bf43cfa81f602f0880dca2452fd278bec6d1",
            ),
        ],
        1,
    ):
        original.extend(_in_run(_tool_group(index, chars=4000)))
        answer = f"lookup_{index} returned CODE-{index:04d}.\n" + _TABLE_HEADER
        state["written_records"].append(
            {
                "anchor": anchor,
                "tools": [f"lookup_{index}"],
                "text": answer + "".join(rows[5 * index - 5 : 5 * index]).rstrip(),
                "source_digest": digest,
                "source_calls": [
                    "0ef91f571c453050b3543255c363991f924ca2564d0594137ed21bf286e5deec",
                    anchor,
                ],
            }
        )
        lines = [2, 3, 4, 5, 6] if index == 1 else [3, 4, 5, 6, 7]
        state["decisions"]["records"]["covered"].append(
            [2 * index + 1, prefix, [2 * index - 1], [[0, table, lines]]]
        )

    for _ in range(2):
        restored = _stack(1_000_000, "shed")
        restored.restore(snapshot)
        messages = deepcopy(original)
        await restored.strategy(messages)
        assert len(_written(messages)) == 3
        assert [row for row in rows if row not in messages[2].contents[0].result] == rows[:15]
        snapshot = json.loads(json.dumps(restored.to_dict()))
        assert all(
            record.get("output_anchor") for record in snapshot["strategy"]["written_records"]
        )


async def test_upgrade_does_not_restore_exclusions_from_a_mismatched_prefix():
    strategy = _legacy_strategy(_Summarizer())
    state = strategy.session_state()
    state["decisions"]["records"]["covered"] = [[4, "0" * 64, [1, 2]]]
    restored = _stopped(_Summarizer(), budget=10_000_000)
    restored.restore_session_state(state)
    messages = _in_run(_write_history(3))
    await restored(messages)
    assert len(_written(messages)) == 1
    assert not any(m.additional_properties.get(EXCLUDED_KEY) for m in messages)


@pytest.mark.parametrize("skipped", [True, False])
async def test_upgrade_skips_an_uncovered_group_only_when_the_saved_batch_did(skipped):
    state = _legacy_strategy(_Summarizer()).session_state()
    if skipped:
        state["unwritten_groups"] = [
            "4c16d3f4eb196fc6db2cd770ac922e8dcc9ee5a65d272876b56e0e0e6ada9338"
        ]
    messages = _in_run(_write_history(3))
    first = next(iter(unique_tool_groups(messages).values()))
    expected = passed_over_key(messages, first)
    summarizer = _Summarizer()
    strategy = _stopped(summarizer, budget=350)
    strategy.user_turns.max_summary_input_tokens = 1_000
    strategy.restore_session_state(state)

    await strategy(messages)

    assert len(_written(messages)) == 1
    if skipped:
        assert not summarizer.requests
    else:
        (request,) = summarizer.requests
        assert "CODE-0000" in request[1]
    assert strategy.session_state()["unwritten_groups"] == [expected]


async def test_updating_only_stored_citations_captures_the_changed_view_once():
    strategy = _stopped(_Summarizer(), budget=10_000_000)
    strategy.restore_session_state(_legacy_strategy(_Summarizer()).session_state())
    messages = _in_run(_write_history(3))
    keys = list(unique_tool_groups(messages))
    (original,) = strategy._written_records.values()
    messages.insert(8, original.message())
    assert messages[8].additional_properties[RECORD_CITES_KEY] == list(original.source_calls[1:])
    assert original.anchor not in keys

    assert await strategy.compact_before(messages, options={})
    assert strategy._carried is not None
    (stored,) = _written(strategy._carried.view)
    assert stored.additional_properties[RECORD_CITES_KEY] == keys[1:]
    assert not await strategy.compact_before(messages, options={})


@pytest.mark.parametrize("keep_id", [True, False])
def test_upgrade_updates_a_stored_output_before_the_next_turn_loses_its_ids(keep_id):
    messages = _in_run(_write_history(3))
    rebuilt = _rebuilt(messages)
    keys = list(unique_tool_groups(messages))
    strategy = _legacy_strategy(_Summarizer())
    (original,) = strategy._written_records.values()
    output = original.message()
    if not keep_id:
        output.message_id = None
    messages.insert(8, output)

    assert not strategy._replay_written_records(messages)
    assert _written(messages) == [output]
    assert output.additional_properties[RECORD_CITES_KEY] == keys[1:]
    restored = _stopped(_Summarizer(), budget=10_000)
    restored.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    assert restored._replay_written_records(rebuilt)
    (replayed,) = _written(rebuilt)
    assert replayed.message_id == original.record_id
    assert replayed.additional_properties[RECORD_CITES_KEY] == keys[1:]


def _legacy_merge():
    strategy = _legacy_strategy(_Summarizer())
    state = strategy.session_state()
    key = "0d5879f0190cc25ba3ad037b2a492222c0aa473d8248037c72d1808f42af682a"
    state["written_records"].append(
        {
            "anchor": key,
            "text": "lookup_3 returned CODE-0003.",
            "tools": ["lookup_3"],
            "source_calls": [key],
            "source_digest": "50051ec38533cb9dcd97750106b9a0204b8e0d1068ab6f35c131ec511abaa0b1",
        }
    )
    strategy.restore_session_state(state)
    first, second = strategy._written_records.values()
    stored = _in_run(_write_history(4))
    stored.insert(8, first.message())
    stored.insert(11, second.message())
    _size(stored)
    merged = "Results: CODE-0001, CODE-0002 and CODE-0003."
    assert strategy._accept_record(stored, active_record_groups(stored), merged, "lookups")
    return strategy, first, second, merged


@pytest.mark.parametrize("reasoning", [False, True])
async def test_upgrade_replays_coverage_saved_after_a_merge_sorted_its_citations(reasoning):
    strategy, _, _, _ = _legacy_merge()
    state = strategy.session_state()
    key = "7a853dea413f57ffc23e880278fa97e08b62a9488480f5d65565cd43958e07d1"
    state["written_records"].append(
        {
            "anchor": key,
            "text": "lookup_4 returned CODE-0004.",
            "tools": ["lookup_4"],
            "source_calls": [key],
            "source_digest": "1c01ccde77553f8428d40c097383a83c882660b3ec190f32c5c806e2ef0e0211",
        }
    )
    state["decisions"]["records"]["covered"] = [
        [4, "6386db257fd87e275d1ae4a24cf8d57b863ec70c960a1a002983db70106a86c8", [1, 2]],
        [6, "629a343a85107ababf2e8236f2e35a9e3680b5db1b4f43c76147455289fd2114", [4]],
        [9, "735f0dcf4a3e552522822f9f11c76bf1af1a1c83a2cb8d1d15d9e3174137d58e", [7]],
    ]
    restored = _stopped(_Summarizer(), budget=10_000_000)
    restored.restore_session_state(state)
    messages = _in_run(_write_history(5))
    if reasoning:
        messages.append(_reasoning("think"))

    await restored(messages)

    assert len(_written(messages)) == 2
    assert [
        m.message_id
        for m in messages
        if m.role == "tool" and not m.additional_properties.get(EXCLUDED_KEY)
    ] == ["r0"]


def test_upgrade_preserves_a_saved_merge_of_two_occurrence_keyed_records():
    strategy, first, second, merged = _legacy_merge()
    for _ in range(2):
        state = json.loads(json.dumps(strategy.session_state()))
        strategy = _stopped(_Summarizer(), budget=10_000)
        strategy.restore_session_state(state)
        messages = _in_run(_write_history(4))
        assert len(strategy._replay_written_records(messages)) == 2
        assert strategy._replay_record_edits(messages)
        (output,) = _written(messages)
        assert output.text.endswith(merged)
        assert {record.record_id for record in strategy._written_records.values()} == {
            first.record_id,
            second.record_id,
        }


def test_upgrade_translates_only_marks_that_match_their_original_occurrence():
    messages = _in_run(_write_history(3))
    strategy = _legacy_strategy(_Summarizer())
    (record,) = strategy._written_records.values()
    first, second = record.cites
    record.cites = ((first[0], second[1]), second)
    (replay,) = strategy._replay_written_records(messages)
    assert replay[1].marks_on(messages) == [list(unique_tool_groups(messages))[2]]


@pytest.mark.parametrize(
    "change", ["edit", "missing", "reordered", "ambiguous", "reused_id", "digest"]
)
def test_upgrade_requires_the_entire_original_batch(change):
    strategy = _legacy_strategy(_Summarizer())
    messages = _in_run(_write_history(3))
    if change == "edit":
        messages[2].contents[0].arguments = {"changed": True}
    elif change == "missing":
        del messages[2:4]
    elif change == "reordered":
        messages[2:6] = messages[4:6] + messages[2:4]
    elif change == "ambiguous":
        messages[2:2] = _tool_group(0)
    elif change == "reused_id":
        duplicate = _in_run(_tool_group(0))
        for message in duplicate:
            message.contents[0].call_id = "another-call"
        messages[2:2] = duplicate
    else:
        next(iter(strategy._written_records.values())).source_digest = ""
    before = strategy.session_state()["written_records"]
    assert not strategy._replay_written_records(messages)
    assert strategy.session_state()["written_records"] == before


async def _next_turn(monkeypatch, *, held: bool, edit=None):
    """Prepare a write in a run, apply it now or hold it, and run the next turn's first pass."""
    monkeypatch.setattr("maf_compaction._composed.time", lambda: NOW)
    messages = _in_run(_write_history())
    strategy = _stopped(_Summarizer(rewrite=_record_of), budget=_size(messages) + 60)
    strategy.user_turns.max_summary_input_tokens = _SPLIT_INPUT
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
