"""A walk does not compare a merge while another record stands between the merge's own.

A window is a run of records with no other record among them, so no copy of the list can hold
the merge's window while that record is on it.
"""

from __future__ import annotations

import pytest
from agent_framework import Message
from agent_framework._compaction import annotate_message_groups, set_excluded
from test_combined_note_followups import _merge_first_two, _round
from test_record_budget import _history, _record_pair, _strategy, _Summarizer
from test_record_window_key import _sent_texts

from maf_compaction import ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
from maf_compaction._pass_seconds import WalkCount
from maf_compaction._record_replay import RecordEdit, ReplayView
from maf_compaction._toolsummary import consolidatable_record_groups

pytestmark = pytest.mark.anyio

_Composed = ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy


def _records(*numbers: int) -> list[Message]:
    """The numbered records in order, each with a tool round after it."""
    messages = _history(0)
    closing = messages.pop()
    for number in numbers:
        messages += [*_record_pair(number), *_round(f"t{number}")]
    return [*messages, closing]


async def _merge_of(first: int, second: int) -> RecordEdit:
    strategy = _cold()
    messages = _records(first, second)
    assert await _merge_first_two(strategy, messages) == "accepted"
    (edit,) = strategy._record_order
    return edit


def _cold(*edits: RecordEdit) -> _Composed:
    strategy = _strategy(_Summarizer(), budget=100_000, share=0.001, cap=None)
    strategy._record_order = list(edits)
    return strategy


def _stands_between(
    messages: list[Message], edit: RecordEdit, held: set[int] | None = None
) -> bool:
    annotate_message_groups(messages)
    return _cold(edit)._record_stands_between(ReplayView(messages), edit, held or set())


def _positions(messages: list[Message], record: int) -> list[int]:
    """Where the call and the result of the list's ``record``-th record stand."""
    group = consolidatable_record_groups(messages)[record]
    return list(range(group["start_index"], group["end_index"] + 1))


@pytest.mark.parametrize("written", [False, True], ids=["the model's record", "a merge's record"])
async def test_a_merge_with_another_record_between_its_own_is_not_compared(
    monkeypatch: pytest.MonkeyPatch, written: bool
) -> None:
    """Between the two stands record 1, or the record an earlier merge wrote over 1 and 2."""
    apart = await _merge_of(0, 3)
    journal = [await _merge_of(1, 2), apart] if written else [apart]
    stood = (0, 1, 2, 3) if written else (0, 1, 3)
    match = _Composed._match_record_edit
    compared: list[RecordEdit] = []

    def matching(self: _Composed, view: ReplayView, edit: RecordEdit) -> object:
        compared.append(edit)
        return match(self, view, edit)

    monkeypatch.setattr(_Composed, "_match_record_edit", matching)
    walker, later = _cold(*journal), _records(*stood)

    assert walker._replay_record_edits(later) == written

    counts = walker._walk_counts
    assert counts[WalkCount.SEPARATED] == counts[WalkCount.WALKS] > 0
    assert not any(edit is apart for edit in compared)
    assert not walker._walk_misses

    # Compared, it is not found either, and the list ends the same.
    monkeypatch.setattr(_Composed, "_record_stands_between", lambda *_: False)
    control, tried = _cold(*journal), _records(*stood)
    assert control._replay_record_edits(tried) == written
    assert any(edit is apart for edit in compared)
    assert control._walk_counts[WalkCount.MATCHED] == counts[WalkCount.MATCHED]
    assert _sent_texts(tried) == _sent_texts(later)


async def test_a_merge_whose_records_stand_together_is_still_found() -> None:
    """The tool round between its records is no record, and record 3 is behind them."""
    walker = _cold(await _merge_of(0, 1))
    later = _records(0, 1, 3)

    assert walker._replay_record_edits(later)

    assert walker._walk_counts[WalkCount.MATCHED] == 1
    assert not walker._walk_counts[WalkCount.SEPARATED]


async def test_a_record_that_a_candidate_may_leave_out_does_not_separate() -> None:
    edit = await _merge_of(0, 3)
    messages = _records(0, 1, 3)
    between = _positions(messages, 1)
    assert _stands_between(messages, edit)

    assert not _stands_between(messages, edit, set(between))
    assert not _stands_between(messages, edit, {between[0]})
    set_excluded(messages[between[0]], excluded=True, reason="host")
    assert not _stands_between(messages, edit)
    set_excluded(messages[between[1]], excluded=True, reason="host")
    assert not _stands_between(messages, edit)


async def test_a_merge_with_a_member_in_two_places_or_none_is_compared() -> None:
    edit = await _merge_of(0, 3)

    assert not _stands_between(_records(0, 1, 3, 3), edit)
    assert not _stands_between(_records(0, 1), edit)


async def test_a_merge_that_keeps_no_fingerprints_is_compared() -> None:
    edit = await _merge_of(0, 3)
    edit.members.clear()

    assert not _stands_between(_records(0, 1, 3), edit)


async def test_no_copy_of_the_list_is_made_for_a_separated_merge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its saved summary is not on the list, so comparing it would take a copy of the list."""
    edit = await _merge_of(0, 3)
    edit.summaries = ["summary-the-list-lacks"]
    walker = _cold(edit)
    later = _records(0, 1, 3)
    assert walker._replay_staging(ReplayView(later), edit, set()) is not None

    assert not walker._replay_record_edits(later)

    counts = walker._walk_counts
    assert counts[WalkCount.SEPARATED] == counts[WalkCount.WALKS] > 0
    assert not counts[WalkCount.STAGED]
    assert not counts[WalkCount.TRIED]

    monkeypatch.setattr(_Composed, "_record_stands_between", lambda *_: False)
    control = _cold(edit)
    assert not control._replay_record_edits(_records(0, 1, 3))
    assert control._walk_counts[WalkCount.STAGED]
