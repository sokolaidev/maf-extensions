"""A walk leaves a merge to a later merge of the same records into the same text.

A decision made again on the same records is kept as a second edit. Only the later one is
needed to put the records back, and the earlier one costs a comparison on every walk.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from agent_framework import Message
from test_combined_note_followups import _merge_first_two
from test_record_budget import _strategy, _Summarizer
from test_record_window_key import _conversation, _longer, _merged, _restored, _sent_texts

from maf_compaction import _composed
from maf_compaction._pass_seconds import WalkCount
from maf_compaction._record_replay import RecordEdit, repeated_edits

pytestmark = pytest.mark.anyio

_LINEAGE = "a" * 64


def _edit(members: list[str], text: str | None = "merged", lineage: str = _LINEAGE) -> RecordEdit:
    return RecordEdit(f"v2:{lineage}:", len(members), text, [], [], [], members=members)


async def test_a_walk_leaves_a_repeated_merge_to_the_later_one() -> None:
    strategy, merged = await _merged()
    cold = _restored(strategy)
    kept = cold._record_order[0]
    # The earlier copy holds the key of a window the list no longer has.
    cold._record_order.insert(0, replace(kept, window="0" * 64))
    later = _conversation()
    cold._walk_counts.clear()

    assert cold._replay_record_edits(later)

    assert _sent_texts(later) == merged
    counts = cold._walk_counts
    assert counts[WalkCount.REPEATED] == counts[WalkCount.WALKS]
    assert counts[WalkCount.TRIED] == counts[WalkCount.MATCHED]
    assert not cold._walk_misses


async def _chain() -> tuple[list[RecordEdit], list[str]]:
    """Two merges, the second of the first one's record, and what the model is sent with both."""
    strategy = _strategy(_Summarizer(), budget=100_000, share=0.001, cap=None)
    messages: list[Message] = _longer()
    assert await _merge_first_two(strategy, messages) == "accepted"
    assert await _merge_first_two(strategy, messages) == "accepted"
    return list(_restored(strategy)._record_order), _sent_texts(messages)


async def test_leaving_a_repeated_merge_out_sends_what_trying_it_first_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The merge between the two stood on the first one's record, which reads as the last one's."""
    (first, second), sent = await _chain()
    journal = [first, second, replace(first)]
    cold = _strategy(_Summarizer(), budget=100_000, share=0.001, cap=None)
    cold._record_order = list(journal)
    later = _longer()
    assert repeated_edits(cold._record_order) == frozenset({0})

    assert cold._replay_record_edits(later)

    control = _strategy(_Summarizer(), budget=100_000, share=0.001, cap=None)
    control._record_order = list(journal)
    monkeypatch.setattr(_composed, "repeated_edits", lambda _: frozenset[int]())
    tried_first = _longer()
    assert control._replay_record_edits(tried_first)
    assert _sent_texts(later) == _sent_texts(tried_first) != sent
    assert cold._walk_counts[WalkCount.TRIED] < control._walk_counts[WalkCount.TRIED]


async def test_a_repeated_chain_is_left_to_its_later_copy() -> None:
    (first, second), sent = await _chain()
    cold = _strategy(_Summarizer(), budget=100_000, share=0.001, cap=None)
    cold._record_order = [first, second, replace(first), replace(second)]
    later = _longer()

    assert repeated_edits(cold._record_order) == frozenset({0, 1})
    assert cold._replay_record_edits(later)

    assert _sent_texts(later) == sent
    assert cold._walk_counts[WalkCount.REPEATED] == 2 * cold._walk_counts[WalkCount.WALKS]


async def test_a_merge_of_the_same_records_into_other_text_is_not_a_repeat() -> None:
    strategy, _ = await _merged()
    kept = strategy._record_order[0]
    assert isinstance(kept.text, str)
    strategy._record_order.append(replace(kept, text=kept.text + " More."))

    assert repeated_edits(strategy._record_order) == frozenset()


def test_the_earliest_of_three_is_left_to_the_last() -> None:
    edits = [_edit(["a", "b"]), _edit(["a", "b"]), _edit(["a", "b"])]

    assert repeated_edits(edits) == frozenset({0, 1})


@pytest.mark.parametrize(
    "between",
    [
        pytest.param(["b", "c"], id="one of its records"),
        pytest.param([], id="no fingerprints kept"),
    ],
)
def test_an_edit_between_that_may_take_its_record_keeps_it(between: list[str]) -> None:
    edits = [_edit(["a", "b"]), _edit(between, "other"), _edit(["a", "b"])]

    assert repeated_edits(edits) == frozenset()


@pytest.mark.parametrize(
    "between",
    [
        pytest.param(["c", "d"], id="other records"),
        pytest.param(["w", "c"], id="a record it wrote"),
    ],
)
def test_an_edit_between_that_takes_none_of_its_records_does_not_keep_it(
    between: list[str],
) -> None:
    edits = [_edit(["a", "b"]), _edit(between, "other"), _edit(["a", "b"])]

    assert repeated_edits(edits) == frozenset({0})


def test_an_edit_between_counts_once_it_is_kept_itself() -> None:
    """The second is kept for the third, and kept it holds the first one's record."""
    edits = [
        _edit(["a", "b"]),
        _edit(["b", "c"], "second"),
        _edit(["c", "d"], "third"),
        _edit(["b", "c"], "second"),
        _edit(["a", "b"]),
    ]

    assert repeated_edits(edits) == frozenset()
    edits[2] = _edit(["d", "e"], "third")
    assert repeated_edits(edits) == frozenset({1})


@pytest.mark.parametrize(
    "edits",
    [
        pytest.param([_edit(["a", "b"]), _edit(["a", "b"], "other")], id="another text"),
        pytest.param(
            [_edit(["a", "b"]), _edit(["a", "b"], lineage="b" * 64)], id="another lineage"
        ),
        pytest.param([_edit(["a", "b"]), _edit(["b", "a"])], id="another order"),
        pytest.param([_edit(["a"], None), _edit(["a"], None)], id="reshapes"),
        pytest.param([_edit([]), _edit([])], id="no fingerprints kept"),
        pytest.param(
            [replace(_edit(["a"]), sources="v1:x"), replace(_edit(["a"]), sources="v1:x")],
            id="no lineage",
        ),
    ],
)
def test_what_is_not_the_same_merge_is_not_a_repeat(edits: list[RecordEdit]) -> None:
    assert repeated_edits(edits) == frozenset()


def test_a_merge_into_parts_is_a_repeat_of_one_into_the_same_parts() -> None:
    edits = [
        replace(_edit(["a", "b"]), text=["one", "two"]),
        replace(_edit(["a", "b"]), text=["one", "two"]),
        replace(_edit(["a", "b"]), text=["one", "other"]),
    ]

    assert repeated_edits(edits) == frozenset({0})
