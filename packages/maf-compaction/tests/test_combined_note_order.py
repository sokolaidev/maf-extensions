"""A combined note names its groups in the order they stand in the list (#3191)."""

from __future__ import annotations

from agent_framework import Message
from agent_framework._compaction import (
    GROUP_ANNOTATION_KEY,
    SUMMARY_OF_GROUP_IDS_KEY,
    SUMMARY_OF_MESSAGE_IDS_KEY,
    group_messages,
)
from test_combined_note_followups import _round
from test_record_budget import TOKENIZER

from maf_compaction._anchored import AnchoredCompactionStrategy
from maf_compaction._artifacts import is_marker
from maf_compaction._carryover import _removals_unfit

NARRATION_ID = "narration"
SHED_IDS = {"ta_call", "ta_res", NARRATION_ID, "tb_call", "tb_res"}


def _conversation() -> list[Message]:
    return [
        Message("user", ["ask"], message_id="ask"),
        *_round("ta"),
        Message("assistant", ["between the rounds"], message_id=NARRATION_ID),
        *_round("tb"),
        Message("assistant", ["answer"], message_id="answer"),
        Message("user", ["next"], message_id="next"),
    ]


def _shed_then_noted_narration() -> list[Message]:
    """Both rounds and the narration between them shed, then the narration given its note.

    Narration between a result and a call is shed without a note, so the rounds' notes combine
    across it. A message a later pass puts after the narration makes it a noted group, and the
    next replay of the shed adds that note inside the span the combined note stands for.
    """
    strategy = AnchoredCompactionStrategy(max_input_tokens=100_000, tokenizer=TOKENIZER)
    messages = _conversation()
    assert strategy.shed_again(messages, SHED_IDS)
    notes = [m for m in messages if is_marker(m)]
    assert len(notes) == 1 and len(_group_ids(notes[0])) == 2, "the premise: one combined note"
    after_narration = next(i for i, m in enumerate(messages) if m.message_id == NARRATION_ID) + 1
    messages.insert(after_narration, Message("assistant", ["inserted"], message_id="inserted"))
    assert strategy.shed_again(messages, SHED_IDS)
    return messages


def _group_ids(note: Message) -> list[str]:
    return note.additional_properties[GROUP_ANNOTATION_KEY][SUMMARY_OF_GROUP_IDS_KEY]


def test_a_note_added_inside_a_combined_notes_span_is_combined_in_position_order() -> None:
    messages = _shed_then_noted_narration()

    note = next(m for m in messages if is_marker(m))
    starts = {group["group_id"]: group["start_index"] for group in group_messages(messages)}
    positions = [starts[group_id] for group_id in _group_ids(note)]
    assert len(positions) == 3, "the premise: the narration's note joined the combined one"
    assert positions == sorted(positions)
    at = {m.message_id: i for i, m in enumerate(messages)}
    sources = note.additional_properties[GROUP_ANNOTATION_KEY][SUMMARY_OF_MESSAGE_IDS_KEY]
    assert [at[source] for source in sources] == sorted(at[source] for source in sources)


def test_a_view_holding_that_note_fits_the_next_calls_history() -> None:
    view = _shed_then_noted_narration()
    history = [m for m in view if not is_marker(m)]

    assert _removals_unfit(view, history, set()) is None
