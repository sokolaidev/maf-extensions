"""A kept view survives a summary link changed through an annotation it shares with a copy."""

from __future__ import annotations

from copy import copy

import pytest
from agent_framework import Message
from agent_framework._compaction import (
    EXCLUDE_REASON_KEY,
    EXCLUDED_KEY,
    GROUP_ANNOTATION_KEY,
    SUMMARIZED_BY_SUMMARY_ID_KEY,
    SUMMARY_OF_MESSAGE_IDS_KEY,
    _reconcile_compaction_summaries,
)

from maf_compaction._carryover import CarriedView, CarryDecline, Handed

_RECORD = "record-1"
_OTHER_RECORD = "record-2"


def _kept() -> tuple[CarriedView, list[Message]]:
    messages = [
        Message("user", ["First"], message_id="first"),
        Message("assistant", ["Answer"], message_id="answer"),
        Message("user", ["Next"], message_id="next"),
    ]
    summarized = messages[1]
    summarized.additional_properties[GROUP_ANNOTATION_KEY] = {
        "id": "group_answer",
        SUMMARIZED_BY_SUMMARY_ID_KEY: _RECORD,
    }
    summarized.additional_properties[EXCLUDED_KEY] = True
    summarized.additional_properties[EXCLUDE_REASON_KEY] = "summarized"
    return CarriedView(Handed.take(messages), list(messages)), messages


def _loaded(messages: list[Message]) -> list[Message]:
    """The stored messages as the framework loads them: own properties, shared annotations."""
    copies: list[Message] = []
    for message in messages:
        loaded = copy(message)
        loaded.additional_properties = dict(message.additional_properties)
        copies.append(loaded)
    return copies


def _link(message: Message) -> object:
    return message.additional_properties[GROUP_ANNOTATION_KEY].get(SUMMARIZED_BY_SUMMARY_ID_KEY)


def _next_call(messages: list[Message]) -> tuple[list[Message], Handed]:
    later = [*_loaded(messages), Message("user", ["More."], message_id="more")]
    return later, Handed.take(later)


def test_the_framework_reconcile_on_a_loaded_copy_does_not_decline_the_kept_view() -> None:
    carried, messages = _kept()
    stored = messages[1].additional_properties[GROUP_ANNOTATION_KEY]
    loaded = _loaded(messages)

    _reconcile_compaction_summaries(loaded, loaded, {id(message) for message in loaded})

    assert SUMMARIZED_BY_SUMMARY_ID_KEY not in stored
    assert messages[1].additional_properties[EXCLUDED_KEY] is True
    later, current = _next_call(messages)
    assert carried.resume(later, current) is not None
    assert current.declined is None
    assert _link(messages[1]) == _RECORD
    assert SUMMARIZED_BY_SUMMARY_ID_KEY not in stored


def test_a_retargeted_link_is_put_back() -> None:
    carried, messages = _kept()
    messages[1].additional_properties[GROUP_ANNOTATION_KEY][SUMMARIZED_BY_SUMMARY_ID_KEY] = (
        _OTHER_RECORD
    )

    assert len(carried.restore_shared_links()) == 1
    assert _link(messages[1]) == _RECORD
    assert carried.matches_completed_view()


def test_a_link_added_to_a_message_the_pass_left_unlinked_is_removed() -> None:
    carried, messages = _kept()
    messages[0].additional_properties[GROUP_ANNOTATION_KEY] = {
        SUMMARIZED_BY_SUMMARY_ID_KEY: _OTHER_RECORD
    }

    assert len(carried.restore_shared_links()) == 1
    assert carried.matches_completed_view()
    assert carried.restore_shared_links() == []


@pytest.mark.parametrize("change", ["other link", "flag with the link"])
def test_any_other_change_still_declines(change: str) -> None:
    carried, messages = _kept()
    annotation = messages[1].additional_properties[GROUP_ANNOTATION_KEY]
    del annotation[SUMMARIZED_BY_SUMMARY_ID_KEY]
    if change == "other link":
        annotation[SUMMARY_OF_MESSAGE_IDS_KEY] = ["first"]
    else:
        del messages[1].additional_properties[EXCLUDED_KEY]
    later, current = _next_call(messages)

    assert carried.resume(later, current) is None
    assert current.declined is CarryDecline.KEPT_VIEW_CHANGED
    assert SUMMARIZED_BY_SUMMARY_ID_KEY not in annotation
    assert messages[1].additional_properties[GROUP_ANNOTATION_KEY] is annotation


def test_a_later_decline_leaves_the_kept_objects_handed_back_as_they_were() -> None:
    carried, messages = _kept()
    annotation = messages[1].additional_properties[GROUP_ANNOTATION_KEY]
    del annotation[SUMMARIZED_BY_SUMMARY_ID_KEY]
    messages[0].contents[0].text = "Edited"
    later = [*messages, Message("user", ["More."], message_id="more")]
    current = Handed.take(later)

    assert carried.resume(later, current) is None
    assert current.declined is CarryDecline.KEPT_SOURCE_EDITED
    assert messages[1].additional_properties[GROUP_ANNOTATION_KEY] is annotation
    assert SUMMARIZED_BY_SUMMARY_ID_KEY not in annotation


def test_one_unmendable_message_leaves_every_link_as_it_was() -> None:
    carried, messages = _kept()
    annotation = messages[1].additional_properties[GROUP_ANNOTATION_KEY]
    del annotation[SUMMARIZED_BY_SUMMARY_ID_KEY]
    messages[2].message_id = "renamed"

    assert carried.restore_shared_links() == []
    assert SUMMARIZED_BY_SUMMARY_ID_KEY not in annotation


def test_an_unchanged_view_keeps_sharing_its_annotations() -> None:
    carried, messages = _kept()
    stored = messages[1].additional_properties[GROUP_ANNOTATION_KEY]
    later, current = _next_call(messages)

    assert carried.resume(later, current) is not None
    assert messages[1].additional_properties[GROUP_ANNOTATION_KEY] is stored
