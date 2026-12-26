"""A kept record edit is found again after a tool result between its records is rewritten.

A batch's source key fingerprints the contents of every message between its records. A result
edit accepted after the batch, or a host that shortens an old result or answers an interrupted
call late, rewrites such a message in place: the key stopped finding the batch, the replay
refused every edit that followed it, and the work was done again. The window key reads a tool
call or result between the records by its call instead, and an edit kept without one is given
one by the first replay that finds it.
"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from agent_framework import Content, Message
from test_combined_note_followups import _merge_first_two, _round
from test_record_budget import _history, _record_pair, _sent, _strategy, _Summarizer

from maf_compaction import ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
from maf_compaction._composed import _view_decisions
from maf_compaction._record_replay import (
    JOURNAL_WINDOWS,
    RECORD_JOURNAL,
    SOURCE_KEY_VERSION,
    WINDOW_KEY_VERSION,
    RecordEdit,
    journal_windows,
    source_key,
    window_key,
)
from maf_compaction._toolsummary import consolidatable_record_groups

pytestmark = pytest.mark.anyio

_TALK = "talk"


def _conversation() -> list[Message]:
    """Two records with two tool rounds and a line of narration between them."""
    messages = _history(0)
    closing = messages.pop()
    return [
        *messages,
        *_record_pair(0),
        *_round("ta"),
        Message("assistant", ["Narration between the rounds."], message_id=_TALK),
        *_round("tb"),
        *_record_pair(1),
        closing,
    ]


def _message(messages: list[Message], message_id: str) -> Message:
    return next(message for message in messages if message.message_id == message_id)


def _rewrite_result(messages: list[Message], name: str, text: str) -> None:
    """Replace a round's result in place, as a result edit or a host's late answer does."""
    result = _message(messages, f"{name}_res")
    result.contents = [Content.from_function_result(call_id=name, result=text)]


async def _merged() -> tuple[
    ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy, list[str]
]:
    """A strategy that merged the two records, and what the model is sent with the merge."""
    strategy = _strategy(_Summarizer(), budget=100_000, share=0.001, cap=None)
    messages = _conversation()
    assert await _merge_first_two(strategy, messages) == "accepted"
    return strategy, [str(contents) for _, contents in _sent(messages)]


def _restored(
    strategy: ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy, *, windows: bool = True
) -> ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy:
    state = json.loads(json.dumps(strategy.session_state()))
    if not windows:
        state[RECORD_JOURNAL].pop(JOURNAL_WINDOWS)
    cold = _strategy(_Summarizer(), budget=100_000, share=0.001, cap=None)
    cold.restore_session_state(state)
    return cold


def _sent_texts(messages: list[Message]) -> list[str]:
    return [str(contents) for _, contents in _sent(messages)]


async def test_a_merge_replays_after_a_result_between_its_records_is_rewritten() -> None:
    strategy, merged = await _merged()
    later = _conversation()
    _rewrite_result(later, "ta", "[shortened: read this resource again if it is needed]")
    expected = [
        text.replace("ta output", "[shortened: read this resource again if it is needed]")
        for text in merged
    ]

    assert _restored(strategy)._replay_record_edits(later)

    assert _sent_texts(later) == expected


async def test_without_a_window_key_the_same_rewrite_loses_the_merge() -> None:
    """The premise of the fix: the source key alone reads the rewritten result's contents."""
    strategy, _ = await _merged()
    later = _conversation()
    _rewrite_result(later, "ta", "[shortened: read this resource again if it is needed]")
    before = _sent_texts(later)

    assert not _restored(strategy, windows=False)._replay_record_edits(later)

    assert _sent_texts(later) == before


async def test_an_edit_kept_without_a_window_key_is_given_one_by_the_replay_that_finds_it() -> None:
    strategy, merged = await _merged()
    cold = _restored(strategy, windows=False)
    assert [edit.window for edit in cold._record_order] == [None]
    unchanged = _conversation()

    assert cold._replay_record_edits(unchanged)

    kept = strategy._record_order[0].window
    assert kept is not None and [edit.window for edit in cold._record_order] == [kept]
    assert _sent_texts(unchanged) == merged
    # Saved and restored, it is found across a rewrite the source key would have lost it to.
    later = _conversation()
    _rewrite_result(later, "tb", "tb output, answered late")
    assert _restored(cold)._replay_record_edits(later)


@pytest.mark.parametrize("what", ["narration", "record", "another call", "text beside a call"])
async def test_what_the_window_key_still_reads_refuses_the_merge(what: str) -> None:
    """Only a tool call or result between the records is read by its call."""
    strategy, _ = await _merged()
    later = _conversation()
    if what == "narration":
        _message(later, _TALK).contents = [Content.from_text("Narration, edited since.")]
    elif what == "record":
        record = next(
            message
            for group in consolidatable_record_groups(later)[:1]
            for message in later[group["start_index"] : group["end_index"] + 1]
        )
        record.contents = [Content.from_text(str(record.contents[0].text) + " Edited since.")]
    elif what == "text beside a call":
        call = _message(later, "ta_call")
        call.contents = [Content.from_text("Said with the call, since."), *call.contents]
    else:
        at = later.index(_message(later, "ta_call"))
        later[at : at + 2] = _round("tc")
    before = _sent_texts(later)

    assert not _restored(strategy)._replay_record_edits(later)

    assert _sent_texts(later) == before


async def test_the_window_key_is_kept_beside_the_edits_and_decides_nothing() -> None:
    strategy, _ = await _merged()
    state = strategy.session_state()
    journal = state[RECORD_JOURNAL]
    edit = strategy._record_order[0]

    assert edit.sources.startswith(f"{SOURCE_KEY_VERSION}:")
    assert edit.window is not None and edit.window.startswith(f"{WINDOW_KEY_VERSION}:")
    assert journal[JOURNAL_WINDOWS] == [edit.window]
    assert all("window" not in entry for entry in journal["edits"])
    # A view is bound to a digest of the decisions: a window learned on a replay must not
    # change it, or the first pass after an upgrade would decline every saved view.
    without = json.loads(json.dumps(state))
    without[RECORD_JOURNAL].pop(JOURNAL_WINDOWS)
    assert _view_decisions(without) == _view_decisions(state)


async def test_a_journal_that_holds_no_window_key_keeps_its_earlier_shape() -> None:
    strategy, _ = await _merged()
    cold = _restored(strategy, windows=False)

    assert JOURNAL_WINDOWS not in cold.session_state()[RECORD_JOURNAL]


@pytest.mark.parametrize("table", ["w1:abc:", ["w1:abc:", "w1:def:"], [7], None])
def test_a_windows_table_that_is_not_one_window_an_edit_is_read_as_none(table: object) -> None:
    assert journal_windows({JOURNAL_WINDOWS: table}, 1) == [None]
    assert journal_windows({}, 2) == [None, None]
    assert journal_windows({JOURNAL_WINDOWS: ["w1:abc:", None]}, 2) == ["w1:abc:", None]


def test_the_window_key_changes_with_the_layout_and_not_with_a_result() -> None:
    messages = _conversation()
    groups = consolidatable_record_groups(messages)[:2]
    key, sources = window_key(messages, groups), source_key(messages, groups)
    assert key is not None and sources is not None

    _rewrite_result(messages, "ta", "rewritten")
    assert window_key(messages, groups) == key
    assert source_key(messages, groups) != sources

    at = messages.index(_message(messages, "tb_call"))
    del messages[at : at + 2]
    groups = consolidatable_record_groups(messages)[:2]
    assert window_key(messages, groups) != key


def test_an_edit_given_a_window_key_is_still_the_edit_the_journal_holds() -> None:
    kept = RecordEdit(
        sources="v2:a:", count=2, text=None, summaries=[], shed_ids=[], shed_groups=[]
    )
    again = replace(kept, window="w1:b:")
    assert again == kept
    assert again in [kept]
