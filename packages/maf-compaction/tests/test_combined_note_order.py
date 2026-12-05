"""A combined note names its groups in the order they stand in the list (#3191)."""

from __future__ import annotations

from agent_framework import Message
from agent_framework._compaction import (
    GROUP_ANNOTATION_KEY,
    SUMMARY_OF_GROUP_IDS_KEY,
    SUMMARY_OF_MESSAGE_IDS_KEY,
    group_messages,
    set_excluded,
)
from test_combined_note_followups import _round
from test_record_budget import TOKENIZER

from maf_compaction._anchored import AnchoredCompactionStrategy
from maf_compaction._artifacts import is_marker
from maf_compaction._carryover import _removals_unfit

ROUNDS = ("ta", "tb", "tc")
NARRATIONS = ("narration_a", "narration_b")
SHED_IDS = {*NARRATIONS, *(f"{name}_{half}" for name in ROUNDS for half in ("call", "res"))}
INSERT_REASON = "superseded"


def _conversation() -> list[Message]:
    """Three tool rounds with narration between each two, inside one user turn."""
    first, second, third = (_round(name) for name in ROUNDS)
    return [
        Message("user", ["ask"], message_id="ask"),
        *first,
        Message("assistant", ["between the first two"], message_id=NARRATIONS[0]),
        *second,
        Message("assistant", ["between the last two"], message_id=NARRATIONS[1]),
        *third,
        Message("assistant", ["answer"], message_id="answer"),
        Message("user", ["next"], message_id="next"),
    ]


def _shed_then_noted(narrations: tuple[str, ...]) -> list[Message]:
    """Every round and narration shed, then each of ``narrations`` given its note in turn.

    Narration between a result and a call is shed without a note, so the rounds' notes combine
    across it. A message a later pass puts after the narration makes it a noted group, and the
    next replay of the shed adds that note inside the span the combined note stands for.
    """
    strategy = AnchoredCompactionStrategy(max_input_tokens=100_000, tokenizer=TOKENIZER)
    messages = _conversation()
    assert strategy.shed_again(messages, SHED_IDS)
    assert len(_group_ids(_only_note(messages))) == len(ROUNDS), "the premise: one combined note"
    for narration in narrations:
        after = next(i for i, m in enumerate(messages) if m.message_id == narration) + 1
        inserted = Message("assistant", ["inserted"], message_id=f"after_{narration}")
        # Left out of the prompt, so the notes around it stay adjacent.
        set_excluded(inserted, excluded=True, reason=INSERT_REASON)
        messages.insert(after, inserted)
        assert strategy.shed_again(messages, SHED_IDS)
    return messages


def _only_note(messages: list[Message]) -> Message:
    (note,) = [m for m in messages if is_marker(m)]
    return note


def _group_ids(note: Message) -> list[str]:
    return note.additional_properties[GROUP_ANNOTATION_KEY][SUMMARY_OF_GROUP_IDS_KEY]


def _assert_in_list_order(messages: list[Message], groups: int) -> None:
    note = _only_note(messages)
    starts = {group["group_id"]: group["start_index"] for group in group_messages(messages)}
    positions = [starts[group_id] for group_id in _group_ids(note)]
    assert len(positions) == groups, "the premise: each narration's note joined the combined one"
    assert positions == sorted(positions)
    at = {m.message_id: i for i, m in enumerate(messages)}
    sources = note.additional_properties[GROUP_ANNOTATION_KEY][SUMMARY_OF_MESSAGE_IDS_KEY]
    assert [at[source] for source in sources] == sorted(at[source] for source in sources)


def test_a_note_added_inside_a_combined_notes_span_is_combined_in_position_order() -> None:
    messages = _shed_then_noted(NARRATIONS[:1])

    _assert_in_list_order(messages, len(ROUNDS) + 1)


def test_a_second_note_added_inside_the_span_is_combined_in_position_order_too() -> None:
    """The first join reorders the links but not the recorded parts, which still name the
    note's groups: the second join orders part by part, not the first join's note as a whole."""
    messages = _shed_then_noted(NARRATIONS)

    _assert_in_list_order(messages, len(ROUNDS) + len(NARRATIONS))


def test_a_view_holding_that_note_fits_the_next_calls_history() -> None:
    view = _shed_then_noted(NARRATIONS)
    history = [m for m in view if not is_marker(m)]

    assert _removals_unfit(view, history, set()) is None
