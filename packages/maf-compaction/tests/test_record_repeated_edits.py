"""A walk leaves a merge to a later merge of the same records into the same text.

A decision made again on the same records is kept as a second edit. Only the later one is
needed to put the records back, and the earlier one costs a comparison on every walk.
"""

from __future__ import annotations

import copy
import json
import random
from collections import Counter
from dataclasses import replace

import pytest
from agent_framework import Message
from agent_framework._compaction import (
    EXCLUDE_REASON_KEY,
    EXCLUDED_KEY,
    annotate_message_groups,
    group_messages,
    set_excluded,
)
from test_combined_note_followups import _merge_first_two, _round, _shed
from test_record_budget import _history, _record_pair, _sent, _size, _strategy, _Summarizer
from test_record_replay_per_pass import DEFAULT_RECORD_MERGE_PROMPT, _transcript, _unmatched
from test_record_window_key import _conversation, _longer, _merged, _restored, _sent_texts

from maf_compaction import ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy, _composed
from maf_compaction._pass_seconds import WalkCount
from maf_compaction._record_replay import (
    RecordEdit,
    ReplayView,
    repeated_edits,
    repeats_built_on,
)
from maf_compaction._toolsummary import (
    RECORD_DROP_EXCLUDE_REASON,
    consolidatable_record_groups,
    drop_record_groups,
    droppable_records,
)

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
    monkeypatch.setattr(_composed, "repeated_edits", lambda *_: frozenset[int]())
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
    counts = cold._walk_counts
    # The second's record is not on the list yet, so the walk rules it out before it asks.
    assert counts[WalkCount.REPEATED] == counts[WalkCount.GONE] == counts[WalkCount.WALKS]
    assert counts[WalkCount.TRIED] == counts[WalkCount.MATCHED] == 2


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


async def test_a_repeated_merge_still_restores_and_sheds_on_the_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the comparison is left out: what the edit does to the list before it still runs."""
    strategy, _ = await _merged()
    cold = _restored(strategy)
    repeated = replace(cold._record_order[0], window="0" * 64)
    cold._record_order.insert(0, repeated)
    composed = ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
    shed: list[RecordEdit | None] = []
    compared: list[RecordEdit] = []
    keep_shedding, match = composed._keep_shedding, composed._match_record_edit

    def shedding(self, messages, *, edit=None, **kwargs):
        shed.append(edit)
        return keep_shedding(self, messages, edit=edit, **kwargs)

    def matching(self, view, edit):
        compared.append(edit)
        return match(self, view, edit)

    monkeypatch.setattr(composed, "_keep_shedding", shedding)
    monkeypatch.setattr(composed, "_match_record_edit", matching)

    assert cold._replay_record_edits(_conversation())

    assert any(edit is repeated for edit in shed)
    assert not any(edit is repeated for edit in compared)


@pytest.mark.parametrize("drop", [1, 2])
def test_a_record_put_back_between_the_two_keeps_the_earlier(drop: int) -> None:
    edits = [_edit(["a", "b"]), _edit(["c", "d"], "other"), _edit(["a", "b"])]

    assert repeated_edits(edits, [drop]) == frozenset()


@pytest.mark.parametrize("drop", [0, 3])
def test_a_record_put_back_before_or_after_both_does_not_keep_it(drop: int) -> None:
    edits = [_edit(["a", "b"]), _edit(["c", "d"], "other"), _edit(["a", "b"])]

    assert repeated_edits(edits, [drop]) == frozenset({0})


def _by_definition(edits: list[RecordEdit], drops: list[int]) -> frozenset[int]:
    """The rule read off its definition, every gap compared whole."""
    later: dict[int, int] = {}
    for index, edit in enumerate(edits):
        if edit.text is None or not edit.members:
            continue
        for after in range(index + 1, len(edits)):
            if edits[after] == edit:
                later[index] = after
                break
    repeats = {
        index for index, after in later.items() if not any(index < drop <= after for drop in drops)
    }
    while True:
        needed = {
            index
            for index in repeats
            if any(
                between not in repeats
                and (
                    not edits[between].members
                    or set(edits[between].members) & set(edits[index].members)
                )
                for between in range(index + 1, later[index])
            )
        }
        if not needed:
            return frozenset(repeats)
        repeats -= needed


def test_one_reading_of_the_journal_finds_what_comparing_every_gap_does() -> None:
    choose = random.Random(3370)
    windows = [["a", "b"], ["b", "c"], ["c", "d"], ["e", "f"], ["a", "b", "c"], []]
    seen: set[frozenset[int]] = set()
    for _ in range(2000):
        edits = [
            _edit(list(choose.choice(windows)), choose.choice([None, "one", "one", "one", "two"]))
            for _ in range(choose.randint(2, 9))
        ]
        drops = choose.sample(range(len(edits) + 1), choose.choice([0, 0, 1]))
        found = repeated_edits(edits, drops)
        assert found == _by_definition(edits, drops), (edits, drops)
        seen.add(found)
    assert len(seen) > 20


async def test_no_copy_of_the_list_is_made_for_a_repeated_merge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its saved summary is not on the list, so comparing it would take a copy of the list."""
    strategy, merged = await _merged()
    cold = _restored(strategy)
    repeated = replace(cold._record_order[0], summaries=["summary-the-list-lacks"], window="0" * 64)
    cold._record_order.insert(0, repeated)
    composed = ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
    staged: list[RecordEdit] = []
    build = composed._record_replay_view

    def building(self, base, edit, record_indices):
        staged.append(edit)
        return build(self, base, edit, record_indices)

    monkeypatch.setattr(composed, "_record_replay_view", building)
    later = _conversation()
    assert cold._replay_staging(ReplayView(later), repeated, set()) is not None
    cold._walk_counts.clear()

    assert cold._replay_record_edits(later)

    assert _sent_texts(later) == merged
    counts = cold._walk_counts
    assert counts[WalkCount.REPEATED] == counts[WalkCount.WALKS]
    assert not counts[WalkCount.STAGED]
    assert not any(edit is repeated for edit in staged)


_FACTS = "source-user"
_SUMMARY = "held-summary"


def _summarized() -> list[Message]:
    """A long user turn, then two records with a tool round between them."""
    messages = _history(0)
    closing = messages.pop()
    return [
        *messages,
        Message("user", ["Facts. " * 1000], message_id=_FACTS),
        Message("assistant", ["Noted."], message_id="noted"),
        *_record_pair(0),
        *_round("ta"),
        *_record_pair(1),
        closing,
    ]


async def test_a_repeated_merge_restores_its_summary_and_sheds_before_the_later_is_reached(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    strategy = _strategy(_Summarizer(), budget=100_000, share=0.001, cap=None)
    messages = _summarized()
    annotate_message_groups(messages)
    turn = next(
        group
        for group in group_messages(messages)
        if messages[group["start_index"]].message_id == _FACTS
    )
    strategy.user_turns._replace(messages, [turn], "Facts.", summary_id=_SUMMARY)
    _shed(strategy, messages, "ta")
    strategy._shed_ids |= {"ta_call", "ta_res"}
    assert await _merge_first_two(strategy, messages) == "accepted"
    cold = _restored(strategy)
    kept = cold._record_order[0]
    assert kept.summaries == [_SUMMARY] and kept.shed_ids == ["ta_call", "ta_res"]
    repeated = replace(kept, window="0" * 64)
    cold._record_order.insert(0, repeated)
    later = _summarized()
    composed = ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
    keep_shedding, match = composed._keep_shedding, composed._match_record_edit
    seen: list[tuple[str, bool, bool]] = []

    def state(step: str) -> None:
        by_id = {message.message_id: message for message in later}
        seen.append(
            (
                step,
                _SUMMARY in by_id,
                bool(by_id["ta_res"].additional_properties.get(EXCLUDED_KEY)),
            )
        )

    def shedding(self, messages, *, edit=None, **kwargs):
        changed = keep_shedding(self, messages, edit=edit, **kwargs)
        if edit is repeated:
            assert messages is later
            state("repeated shed")
        return changed

    def matching(self, view, edit):
        assert edit is not repeated
        state("later compared")
        return match(self, view, edit)

    monkeypatch.setattr(composed, "_keep_shedding", shedding)
    monkeypatch.setattr(composed, "_match_record_edit", matching)

    assert cold._replay_record_edits(later)

    # On the list itself, at the repeated merge's place: before the later one is compared.
    assert seen[:2] == [("repeated shed", True, True), ("later compared", True, True)]
    assert _sent_texts(later) == _sent_texts(messages)


def _walks_of_a_held_list(
    monkeypatch: pytest.MonkeyPatch, messages: list[Message], journal: list[RecordEdit]
) -> list[tuple[bool, list[str], Counter[WalkCount]]]:
    """Walk ``journal`` over a list holding its written records beside their sources.

    With the repeats left out, then with every edit compared.
    """
    for message in messages:
        if message.additional_properties.get(EXCLUDED_KEY):
            set_excluded(message, excluded=False)
    stored = [message.to_dict() for message in messages]
    walks = []
    for compare_all in (False, True):
        walker = _strategy(_Summarizer(), budget=100_000, share=0.001, cap=None)
        walker._record_order = list(journal)
        if compare_all:
            monkeypatch.setattr(_composed, "repeated_edits", lambda *_: frozenset[int]())
        replayed = [Message.from_dict(message) for message in stored]
        changed = walker._replay_record_edits(replayed)
        walks.append((changed, _sent_texts(replayed), Counter(walker._walk_counts)))
    return walks


async def test_a_repeated_merge_is_left_out_on_a_list_holding_its_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    strategy = _strategy(_Summarizer(), budget=100_000, share=0.001, cap=None)
    messages: list[Message] = _longer()
    assert await _merge_first_two(strategy, messages) == "accepted"
    kept = _restored(strategy)._record_order[0]
    journal = [replace(kept, window="0" * 64), kept]
    assert repeated_edits(journal) == frozenset({0})

    left_out, compared = _walks_of_a_held_list(monkeypatch, messages, journal)

    assert left_out[:2] == compared[:2]
    assert left_out[0]
    assert left_out[2][WalkCount.REPEATED] == left_out[2][WalkCount.WALKS]
    assert not compared[2][WalkCount.REPEATED]


async def test_a_repeated_merge_a_held_record_is_built_on_is_compared(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Comparing it requires the second merge's record again, which refuses this walk."""
    strategy = _strategy(_Summarizer(), budget=100_000, share=0.001, cap=None)
    messages: list[Message] = _longer()
    assert await _merge_first_two(strategy, messages) == "accepted"
    assert await _merge_first_two(strategy, messages) == "accepted"
    first, second = _restored(strategy)._record_order
    journal = [first, second, replace(first)]
    assert repeated_edits(journal) == frozenset({0})

    left_out, compared = _walks_of_a_held_list(monkeypatch, messages, journal)

    assert left_out == compared
    assert not left_out[0]
    assert left_out[2][WalkCount.TRIED] and not left_out[2][WalkCount.REPEATED]


async def test_a_chain_repeated_whole_is_left_out_on_a_list_holding_its_records(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The second merge is asked for again by its own later copy."""
    strategy = _strategy(_Summarizer(), budget=100_000, share=0.001, cap=None)
    messages: list[Message] = _longer()
    assert await _merge_first_two(strategy, messages) == "accepted"
    assert await _merge_first_two(strategy, messages) == "accepted"
    first, second = _restored(strategy)._record_order
    journal = [first, second, replace(first), replace(second)]

    left_out, compared = _walks_of_a_held_list(monkeypatch, messages, journal)

    assert left_out[:2] == compared[:2]
    assert left_out[0]
    assert left_out[2][WalkCount.REPEATED] and not compared[2][WalkCount.REPEATED]


@pytest.mark.parametrize(
    ("order", "built_on"),
    [
        pytest.param("aa", set[int](), id="nothing between"),
        pytest.param("aba", {0}, id="not repeated"),
        pytest.param("abab", set[int](), id="repeated whole"),
        pytest.param("ababa", {0, 2}, id="last copy before the merge's"),
        pytest.param("abcab", {0, 1}, id="through an edit it holds"),
        pytest.param("abcabc", set[int](), id="longer chain repeated whole"),
    ],
)
def test_a_repeat_is_built_on_by_an_edit_not_repeated_after_it(
    order: str, built_on: set[int]
) -> None:
    """Each merge of the chain keeps the record the one before it wrote."""
    chain = {
        "a": _edit(["r0", "r1"], "a"),
        "b": _edit(["a", "r2"], "b"),
        "c": _edit(["b", "r3"], "c"),
    }
    edits = [replace(chain[name]) for name in order]
    repeated = repeated_edits(edits)

    assert repeats_built_on(edits, repeated, lambda edit: {str(edit.text)}) == built_on


def _built_on_by_gap(edits: list[RecordEdit], repeated: frozenset[int]) -> set[int]:
    """The rule written out gap by gap: each edit's text is the one record it wrote."""

    def last(index: int) -> int:
        return max(at for at, edit in enumerate(edits) if edit == edits[index])

    built_on: set[int] = set()
    for index in sorted(repeated, reverse=True):
        for at in range(index + 1, last(index)):
            if edits[index].text in edits[at].members and (
                at not in repeated or last(at) < last(index) or at in built_on
            ):
                built_on.add(index)
    return built_on


def test_one_reading_of_the_journal_finds_what_the_rule_gap_by_gap_does() -> None:
    rng = random.Random(3370)
    found = 0
    for _ in range(2_000):
        merges = [_edit(["r0", "r1"], "m0")]
        for index in range(1, 5):
            kept = rng.sample([f"m{at}" for at in range(index)] + ["r2", "r3"], 2)
            merges.append(_edit(kept, f"m{index}"))
        edits = [replace(rng.choice(merges)) for _ in range(rng.randint(2, 14))]
        drops = [at for at in range(len(edits)) if rng.random() < 0.05]
        repeated = repeated_edits(edits, drops)

        built_on = repeats_built_on(edits, repeated, lambda edit: {str(edit.text)})

        assert built_on == _built_on_by_gap(edits, repeated)
        found += bool(built_on)
    assert found > 100


def test_built_on_merges_are_found_without_reading_every_gap() -> None:
    class Members(list[str]):
        reads = 0

        def __iter__(self):
            Members.reads += 1
            return super().__iter__()

    asked: list[RecordEdit] = []

    def written(edit: RecordEdit) -> set[str]:
        asked.append(edit)
        return {str(edit.text)}

    reads = []
    for copies in (100, 200):
        edits = [replace(_edit([], "a"), members=Members(["r0", "r1"])) for _ in range(copies)]
        repeated = frozenset(range(copies - 1))
        Members.reads = 0
        asked.clear()
        assert not repeats_built_on(edits, repeated, written)
        assert len(asked) == 1
        reads.append(Members.reads)

    assert reads[1] == 2 * reads[0]


async def test_repeated_merges_with_the_same_prerequisites_read_the_list_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    strategy, merged = await _merged()
    cold = _restored(strategy)
    stale = replace(cold._record_order[0], summaries=["summary-the-list-lacks"], window="0" * 64)
    repeats = [stale, replace(stale), replace(stale)]
    cold._record_order[:0] = repeats
    composed = ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
    read: list[RecordEdit] = []
    staging = composed._replay_staging

    def reading(self, base, edit, record_indices):
        read.append(edit)
        return staging(self, base, edit, record_indices)

    monkeypatch.setattr(composed, "_replay_staging", reading)
    later = _conversation()
    cold._walk_counts.clear()

    assert cold._replay_record_edits(later)

    assert _sent_texts(later) == merged
    counts = cold._walk_counts
    assert counts[WalkCount.REPEATED] == len(repeats) * counts[WalkCount.WALKS]
    assert (
        sum(any(edit is repeat for repeat in repeats) for edit in read) == counts[WalkCount.WALKS]
    )


async def test_a_repeated_merge_a_batch_compared_is_not_counted_as_left_out() -> None:
    """A run of merges on one view compares the edits that follow its first, a repeat too."""
    strategy, _, handed = await _unmatched(0, merges=3)
    reshape, first, second, third = strategy._record_order
    plain = copy.deepcopy(handed)
    assert strategy._replay_record_edits(plain)
    strategy._record_order = [reshape, first, replace(second, window="0" * 64), second, third]
    assert repeated_edits(strategy._record_order) == frozenset({2})
    strategy._walk_counts.clear()
    later = copy.deepcopy(handed)

    assert strategy._replay_record_edits(later)

    assert strategy._batch_compared == {2}
    assert not strategy._walk_counts[WalkCount.REPEATED]
    assert _sent(later) == _sent(plain)


@pytest.mark.parametrize("due", [2, 3])
async def test_a_run_of_merges_ends_before_a_record_is_dropped_or_put_back(due: int) -> None:
    """The walk drops and puts back between two edits, so a run on one view stops there."""
    strategy, _, handed = await _unmatched(0, merges=3)
    plain = copy.deepcopy(handed)
    assert strategy._replay_record_edits(plain)
    assert strategy._batch_compared == {2}, "the premise: the second merge joins the first's run"
    strategy._dropped_records = {"a-record-the-list-lacks": due}
    later = copy.deepcopy(handed)

    assert strategy._replay_record_edits(later)

    assert strategy._batch_compared == ({2} if due == 3 else set())
    assert _sent(later) == _sent(plain)


async def test_a_dropped_record_is_out_before_the_merge_accepted_after_it_is_compared(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A record dropped between two merges: the second is compared on the list without it."""
    messages = _history(12)
    handed = copy.deepcopy(messages)
    strategy = _strategy(_Summarizer(), budget=1_000_000, cap=None)
    _size(messages)
    assert strategy._reshape_records(messages)

    async def merge() -> None:
        groups = consolidatable_record_groups(messages)[:3]
        accepted = await strategy._consolidate(
            messages,
            groups,
            prompt=DEFAULT_RECORD_MERGE_PROMPT,
            transcript=_transcript(messages, groups),
        )
        assert accepted == "accepted"

    await merge()
    annotate_message_groups(messages)
    identity, group = droppable_records(messages)[1]
    dropped = {m.message_id for m in messages[group["start_index"] : group["end_index"] + 1]}
    drop_record_groups(messages, [group])
    strategy._dropped_records[identity] = len(strategy._record_order)
    await merge()
    await merge()
    cold = _strategy(_Summarizer(), budget=1_000_000, cap=None)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    after_the_drop = cold._record_order[cold._dropped_records[identity]]
    composed = ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
    match = composed._match_record_edit
    out_when_compared: list[bool] = []

    def matching(self, view, edit):
        if edit is after_the_drop:
            out_when_compared.append(
                all(
                    message.additional_properties.get(EXCLUDE_REASON_KEY)
                    == RECORD_DROP_EXCLUDE_REASON
                    for message in view.messages
                    if message.message_id in dropped
                )
            )
        return match(self, view, edit)

    monkeypatch.setattr(composed, "_match_record_edit", matching)
    later = copy.deepcopy(handed)

    assert cold._replay_record_edits(later)

    # Compared by the walk itself, after the drop, and not as one of the first merge's run.
    assert out_when_compared == [True]
    assert not cold._batch_compared
    assert _sent(later) == _sent(messages)
