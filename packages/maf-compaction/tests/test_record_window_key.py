"""A kept record edit is found again after a tool result between its records is rewritten.

A batch's source key fingerprints the contents of every message between its records. A result
edit accepted after the batch, or a host that shortens an old result or answers an interrupted
call late, rewrites such a message in place: the key stopped finding the batch, the replay
refused every edit that followed it, and the work was done again. The window key reads a tool
call or result between the records by its call instead, and an edit kept without one is given
one by the first replay that finds it.
"""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import replace

import pytest
from agent_framework import Content, Message
from agent_framework._compaction import EXCLUDED_KEY, set_excluded
from test_combined_note_followups import _merge_first_two, _round
from test_record_budget import _history, _record_pair, _sent, _strategy, _Summarizer

from maf_compaction import ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
from maf_compaction._composed import _view_decisions
from maf_compaction._pass_seconds import WalkCount
from maf_compaction._record_replay import (
    JOURNAL_WINDOWS,
    RECORD_JOURNAL,
    SOURCE_KEY_VERSION,
    WINDOW_KEY_VERSION,
    RecordEdit,
    ReplayView,
    journal_windows,
    match_members,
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


async def test_without_a_window_key_the_same_rewrite_is_found_by_its_records() -> None:
    """The source key reads the rewritten result's contents and no longer finds the merge.

    An edit kept before windows were could then never be matched, and so never keyed. Its
    records still say which window it was.
    """
    strategy, merged = await _merged()
    later = _conversation()
    _rewrite_result(later, "ta", "[shortened: read this resource again if it is needed]")
    cold = _restored(strategy, windows=False)
    groups = consolidatable_record_groups(later)
    assert source_key(later, groups) != cold._record_order[0].sources
    cold._walk_counts.clear()

    assert cold._replay_record_edits(later)

    assert _sent_texts(later) == [
        text.replace("ta output", "[shortened: read this resource again if it is needed]")
        for text in merged
    ]
    assert cold._walk_counts[WalkCount.REKEYED] == 1
    # Keyed on the window it was found on, it is found by that key from then on.
    assert cold._record_order[0].window == strategy._record_order[0].window
    again = _conversation()
    _rewrite_result(again, "tb", "tb output, answered late")
    warm = _restored(cold)
    warm._walk_counts.clear()
    assert warm._replay_record_edits(again)
    assert not warm._walk_counts[WalkCount.REKEYED]


async def test_an_edit_is_not_found_by_records_put_back_for_the_comparison() -> None:
    """Records put back for the second comparison may be another edit's to exclude.

    One of the merge's records is included again on a list that still excludes the other. With
    its window key the merge is found on the copy that puts both back; without one it is not,
    because records another edit excluded would name that edit's window as this one's.
    """
    strategy = _strategy(_Summarizer(), budget=100_000, share=0.001, cap=None)
    messages = _conversation()
    assert await _merge_first_two(strategy, messages) == "accepted"
    later = copy.deepcopy(messages)
    _rewrite_result(later, "ta", "[shortened: read this resource again if it is needed]")
    set_excluded(_message(later, "rec0_call"), excluded=False)
    keyed = _restored(strategy)
    keyed._walk_counts.clear()
    assert keyed._replay_record_edits(copy.deepcopy(later))
    assert keyed._walk_counts[WalkCount.RECOVERED] == 1
    cold = _restored(strategy, windows=False)
    cold._walk_counts.clear()

    assert not cold._replay_record_edits(later)

    assert cold._walk_counts[WalkCount.RECOVERED] == 1
    assert not cold._walk_counts[WalkCount.REKEYED]
    assert cold._record_order[0].window is None


@pytest.mark.parametrize("refused", ["placement", "error"])
async def test_a_replay_that_does_not_stand_leaves_the_edit_to_be_found_by_its_records(
    monkeypatch: pytest.MonkeyPatch, refused: str
) -> None:
    """A key read off a list the edit was not put back on would stop the records finding it."""
    strategy, merged = await _merged()
    cold = _restored(strategy, windows=False)
    later = _conversation()
    _rewrite_result(later, "ta", "[shortened: read this resource again if it is needed]")
    with monkeypatch.context() as patched:
        if refused == "placement":
            patched.setattr(cold, "_record_replacement_positions", lambda *_: False)
            assert not cold._replay_record_edits(later)
        else:

            def fail(*_: object, **__: object) -> None:
                raise RuntimeError("stopped")

            patched.setattr(cold.tool_results, "consolidate_records", fail)
            with pytest.raises(RuntimeError):
                cold._replay_record_edits(later)
    assert cold._record_order[0].window is None

    # Narration between the records has changed too, which a window key would not match.
    again = _conversation()
    _rewrite_result(again, "ta", "[shortened: read this resource again if it is needed]")
    _message(again, _TALK).contents = [Content.from_text("Narration said otherwise.")]
    cold._walk_counts.clear()
    assert cold._replay_record_edits(again)
    assert cold._walk_counts[WalkCount.REKEYED] == 1
    assert cold._record_order[0].window is not None
    assert len(_sent_texts(again)) == len(merged)


@pytest.mark.parametrize("what", ["record", "a record between", "an older key", "a window key"])
async def test_an_edit_is_not_found_by_its_records_when_they_do_not_say_which_window(
    what: str,
) -> None:
    strategy, _ = await _merged()
    later = _conversation()
    _rewrite_result(later, "ta", "[shortened: read this resource again if it is needed]")
    cold = _restored(strategy, windows=False)
    edit = cold._record_order[0]
    if what == "record":
        record = next(
            message
            for group in consolidatable_record_groups(later)[:1]
            for message in later[group["start_index"] : group["end_index"] + 1]
        )
        record.contents = [Content.from_text(str(record.contents[0].text) + " Edited since.")]
    elif what == "a record between":
        at = later.index(_message(later, _TALK))
        later[at:at] = _record_pair(2)
    elif what == "an older key":
        cold._record_order[0] = replace(edit, sources=edit.sources.removeprefix("v2:"))
    else:
        # A key that finds nothing is an edit whose window is known to read differently.
        cold._record_order[0] = replace(edit, window=f"{WINDOW_KEY_VERSION}:none:")
    before = _sent_texts(later)

    assert not cold._replay_record_edits(later)

    assert _sent_texts(later) == before
    assert not cold._walk_counts[WalkCount.REKEYED]


def _keyed(count: int) -> list[Message]:
    return [Message("assistant", [f"record {index}"]) for index in range(count)]


def test_records_two_windows_share_find_neither() -> None:
    view = ReplayView(_keyed(4))
    groups = [{"start_index": index, "end_index": index} for index in range(4)]
    edit = RecordEdit("v2:lineage:", 2, "merged", [], [], [], ["a", "b"])

    view.message_keys.update({0: "a", 1: "b", 2: "a", 3: "b"})
    assert match_members(view, groups, edit, False) is None
    other = ReplayView(view.messages)
    other.message_keys.update({0: "x", 1: "a", 2: "b", 3: "y"})
    assert match_members(other, groups, edit, False) == groups[1:3]


def test_a_group_with_no_record_left_breaks_the_run() -> None:
    """Two of the edit's records with an emptied group among them are not its window."""
    messages = _keyed(3)
    messages[1].additional_properties[EXCLUDED_KEY] = True
    view = ReplayView(messages)
    view.message_keys.update({0: "a", 1: "gone", 2: "b"})
    groups = [{"start_index": index, "end_index": index} for index in range(3)]

    assert (
        match_members(view, groups, RecordEdit("v2:l:", 3, "m", [], [], [], ["a", "b"]), 0) is None
    )
    assert (
        match_members(view, groups, RecordEdit("v2:l:", 2, "m", [], [], [], ["a", "b"]), 0) is None
    )


def test_reasoning_the_edit_excluded_and_now_included_behind_it_refuses_the_records() -> None:
    messages = [*_keyed(2), Message("assistant", [Content.from_text_reasoning(text="thought")])]
    messages[2].message_id = "msg_reasoning"
    view = ReplayView(messages)
    view.message_keys.update({0: "a", 1: "b"})
    groups = [{"start_index": index, "end_index": index} for index in range(2)]
    named = hashlib.sha256(b"msg_reasoning").hexdigest()

    refused = RecordEdit(f"v2:lineage:{named}", 2, "merged", [], [], [], ["a", "b"])
    assert match_members(view, groups, refused, False) is None
    messages[2].additional_properties[EXCLUDED_KEY] = True
    assert match_members(ReplayView(messages, message_keys={0: "a", 1: "b"}), groups, refused, 0)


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


def _longer() -> list[Message]:
    """Three records with a tool round between each two."""
    messages = _history(0)
    closing = messages.pop()
    return [
        *messages,
        *_record_pair(0),
        *_round("ta"),
        *_record_pair(1),
        *_round("tb"),
        *_record_pair(2),
        closing,
    ]


async def test_a_chain_of_edits_kept_without_window_keys_is_found_again_in_order() -> None:
    """The second merge took the first one's record: it is found once the first is put back."""
    strategy = _strategy(_Summarizer(), budget=100_000, share=0.001, cap=None)
    messages = _longer()
    assert await _merge_first_two(strategy, messages) == "accepted"
    assert await _merge_first_two(strategy, messages) == "accepted"
    assert len(strategy._record_order) == 2

    def later() -> list[Message]:
        rewritten = _longer()
        for name in ("ta", "tb"):
            _rewrite_result(rewritten, name, "[shortened: read this resource again]")
        return rewritten

    keyed, keyless = later(), later()
    assert _restored(strategy)._replay_record_edits(keyed)
    cold = _restored(strategy, windows=False)
    cold._walk_counts.clear()

    assert cold._replay_record_edits(keyless)

    assert _sent_texts(keyless) == _sent_texts(keyed) != _sent_texts(later())
    assert cold._walk_counts[WalkCount.REKEYED] == 2
    assert [edit.window for edit in cold._record_order] == [
        edit.window for edit in strategy._record_order
    ]


async def test_what_lies_between_the_records_is_not_read_for_the_match_by_records() -> None:
    """The one match a window key would refuse: nothing says what the narration read then."""
    strategy, merged = await _merged()
    later = _conversation()
    _message(later, _TALK).contents = [Content.from_text("Narration, edited since.")]

    assert not _restored(strategy)._replay_record_edits(_copied(later))
    cold = _restored(strategy, windows=False)
    assert cold._replay_record_edits(later)

    assert _sent_texts(later) == [
        text.replace("Narration between the rounds.", "Narration, edited since.") for text in merged
    ]
    # Keyed there, it is refused from then on wherever the narration reads differently again.
    again = _conversation()
    _message(again, _TALK).contents = [Content.from_text("Narration, edited once more.")]
    assert not _restored(cold)._replay_record_edits(again)


def _copied(messages: list[Message]) -> list[Message]:
    return [
        Message(
            message.role,
            list(message.contents),
            message_id=message.message_id,
            additional_properties=dict(message.additional_properties),
        )
        for message in messages
    ]
