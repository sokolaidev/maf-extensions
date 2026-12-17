"""A content item a host adds for one run only is sent, and no stored view reads it."""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest
from agent_framework import Content, Message
from agent_framework._compaction import (
    EXCLUDED_KEY,
    GROUP_ANNOTATION_KEY,
    GROUP_TOKEN_COUNT_KEY,
    apply_compaction,
    project_included_messages,
)
from test_record_budget import _strategy, _Summarizer
from test_user_summary_replay import history as user_history

from maf_compaction import (
    PER_CALL_CONTENT_KEY,
    CompactionBudgetExceeded,
    handed_form,
    is_per_call,
    mark_per_call,
)
from maf_compaction._carryover import CarriedView, Handed
from maf_compaction._saved_view import resume_saved_view, save_view
from maf_compaction._toolsummary import build_record_message
from maf_compaction._view_digest import content_digest, item_digest

pytestmark = pytest.mark.anyio

_BUDGET = 6000
_REASONING = "The file must be read before it is edited."
_CALL_ID = "call-1"
_CALL_MESSAGE = "call"
_PLAN_MESSAGE = "plan"
_REASONED = (_PLAN_MESSAGE, _CALL_MESSAGE)


def _history() -> list[Message]:
    turns = user_history()
    return [
        *turns[:2],
        Message("assistant", ["The plan is to read, then edit."], message_id=_PLAN_MESSAGE),
        *turns[2:],
        Message(
            "assistant",
            [
                Content.from_text("Reading it first."),
                Content.from_function_call(_CALL_ID, "read", arguments={"path": "a.txt"}),
            ],
            message_id=_CALL_MESSAGE,
        ),
        Message(
            "tool", [Content.from_function_result(_CALL_ID, result="alpha")], message_id="result"
        ),
        Message("assistant", ["Done."], message_id="reply"),
    ]


def _reload(messages: list[Message]) -> list[Message]:
    return [Message.from_dict(json.loads(m.to_json())) for m in messages]


def _handed(*, reasoning: bool, marked: bool = True, plan: str | None = None) -> list[Message]:
    """The stored history as a run is handed it, the reasoning put back in copies or not."""
    messages = _reload(_history())
    for at, message in enumerate(messages):
        if message.message_id not in _REASONED:
            continue
        contents = list(message.contents)
        if plan is not None and message.message_id == _PLAN_MESSAGE:
            contents[0] = Content.from_text(plan)
        if reasoning:
            item = Content.from_text_reasoning(text=_REASONING)
            contents.insert(0, mark_per_call(item) if marked else item)
        messages[at] = copy.copy(message)
        messages[at].contents = contents
    return messages


def _saved(messages: list[Message]) -> dict[str, Any]:
    """The view a pass over ``messages`` saves: everything up to the plan behind a record."""
    handed = Handed.take(messages)
    cut = next(i for i, m in enumerate(messages) if m.message_id == _PLAN_MESSAGE) + 1
    view: list[Message] = []
    for message in messages[:cut]:
        hidden = copy.copy(message)
        hidden.additional_properties = {EXCLUDED_KEY: True}
        view.append(hidden)
    view += [build_record_message("The user asked for an edit."), *messages[cut:]]
    saved = save_view(CarriedView(handed, view), {})
    assert saved
    return json.loads(json.dumps(saved))


def _reasoning_sent(messages: list[Message]) -> dict[str | None, bool]:
    """Whether each included message a host put reasoning back in still carries it."""
    return {
        m.message_id: any(c.type == "text_reasoning" and is_per_call(c) for c in m.contents)
        for m in project_included_messages(messages)
        if m.message_id in _REASONED
    }


def test_marking_sets_and_clears_the_key_and_leaves_an_unmarked_digest_as_it_was() -> None:
    item = Content.from_text_reasoning(text=_REASONING)
    plain = [Content.from_text("Reading it first.")]
    before = content_digest([item, *plain])
    assert mark_per_call(item) is item
    assert item.additional_properties == {PER_CALL_CONTENT_KEY: True} and is_per_call(item)
    assert content_digest([item, *plain]) == content_digest(plain) != before
    assert item_digest(item) != item_digest(Content.from_text_reasoning(text=_REASONING))
    mark_per_call(item, per_call=False)
    assert not is_per_call(item) and content_digest([item, *plain]) == before


@pytest.mark.parametrize("saved_with", [True, False])
def test_a_view_saved_with_or_without_per_call_items_resumes_on_the_other_list(
    saved_with: bool,
) -> None:
    saved = _saved(_handed(reasoning=saved_with))
    later = _handed(reasoning=not saved_with)
    current = Handed.take(later)

    assert resume_saved_view(saved, {}, later, current)

    sent = project_included_messages(later)
    assert [m.message_id for m in sent][-3:] == [_CALL_MESSAGE, "result", "reply"]
    assert _reasoning_sent(later) == {_CALL_MESSAGE: not saved_with}


@pytest.mark.parametrize("change", ["unmarked reasoning", "plan text"])
def test_a_view_declines_a_message_that_differs_in_an_unmarked_item(change: str) -> None:
    saved = _saved(_handed(reasoning=True))
    later = (
        _handed(reasoning=True, marked=False)
        if change == "unmarked reasoning"
        else _handed(reasoning=True, plan="The plan is to edit at once.")
    )
    before = [m.to_dict() for m in later]
    current = Handed.take(later)

    assert not resume_saved_view(saved, {}, later, current)

    assert current.rebuild_reason == "history_mismatch"
    assert [m.to_dict() for m in later] == before


async def _pass(strategy: Any, messages: list[Message], saved: dict[str, Any] | None) -> None:
    async def compact(messages: list[Message]) -> bool:
        try:
            if saved is not None:
                strategy.restore_saved_view(saved)
            return await strategy.compact_before(messages, options={})
        except CompactionBudgetExceeded:
            return True

    await apply_compaction(messages, strategy=compact)


@pytest.mark.parametrize("noted", [False, True])
@pytest.mark.parametrize("order", ["marked first", "marked later", "marked both"])
async def test_a_run_with_per_call_items_and_one_without_resume_each_others_view(
    order: str, noted: bool
) -> None:
    first_with, later_with = {
        "marked first": (True, False),
        "marked later": (False, True),
        "marked both": (True, True),
    }[order]
    first = _strategy(_Summarizer(), budget=_BUDGET, policy="shed")
    handed = _handed(reasoning=first_with)
    if noted:
        async with handed_form(handed):
            await _pass(first, handed, None)
    else:
        await _pass(first, handed, None)
    sent = _reasoning_sent(handed)
    assert _CALL_MESSAGE in sent and set(sent.values()) == {first_with}
    saved = first.take_saved_view()
    assert saved
    restored = _strategy(_Summarizer(), budget=_BUDGET, policy="shed")
    restored.restore_session_state(json.loads(json.dumps(first.session_state())))
    later = _handed(reasoning=later_with)

    if noted:
        async with handed_form(later):
            await _pass(restored, later, json.loads(json.dumps(saved)))
    else:
        await _pass(restored, later, json.loads(json.dumps(saved)))

    assert restored.calls_resumed == 1
    sent = _reasoning_sent(later)
    assert _CALL_MESSAGE in sent and set(sent.values()) == {later_with}
    # The run's next call is handed the list the pass left, and the one after it new copies.
    await _pass(restored, later, None)
    assert restored.carries_view and restored.calls_resumed == 1
    again = _handed(reasoning=later_with)
    if noted:
        async with handed_form(again):
            await _pass(restored, again, None)
    else:
        await _pass(restored, again, None)
    assert restored.calls_resumed == 2
    sent = _reasoning_sent(again)
    assert _CALL_MESSAGE in sent and set(sent.values()) == {later_with}


async def test_a_run_whose_unmarked_reasoning_differs_rebuilds() -> None:
    first = _strategy(_Summarizer(), budget=_BUDGET, policy="shed")
    await _pass(first, _handed(reasoning=True, marked=False), None)
    saved = first.take_saved_view()
    assert saved
    restored = _strategy(_Summarizer(), budget=_BUDGET, policy="shed")
    restored.restore_session_state(json.loads(json.dumps(first.session_state())))

    await _pass(restored, _handed(reasoning=False), json.loads(json.dumps(saved)))

    assert restored.calls_resumed == 0


@pytest.mark.parametrize("first_with", [True, False])
async def test_consecutive_calls_on_fresh_copies_keep_the_carried_view_as_items_come_and_go(
    first_with: bool,
) -> None:
    """Without ``handed_form``, a call whose fresh copies add or drop only marked items still
    carries the view, and each call sends its own marked items."""
    strategy = _strategy(_Summarizer(), budget=_BUDGET, policy="shed")
    await _pass(strategy, _handed(reasoning=first_with), None)
    assert strategy.carries_view

    for resumed, carried in enumerate((not first_with, first_with), start=1):
        handed = _handed(reasoning=carried)
        await _pass(strategy, handed, None)
        assert strategy.calls_resumed == resumed
        sent = _reasoning_sent(handed)
        assert _CALL_MESSAGE in sent and set(sent.values()) == {carried}


def _kept(messages: list[Message], message_id: str) -> Message:
    return next(m for m in messages if m.message_id == message_id)


@pytest.mark.parametrize("first_with", [True, False])
async def test_marked_items_changed_on_the_kept_messages_still_carry_and_save(
    first_with: bool,
) -> None:
    """A host that adds or drops marked items on the very messages the pass left keeps the
    view: a later call on fresh copies resumes it, and the turn's layout saves."""
    strategy = _strategy(_Summarizer(), budget=_BUDGET, policy="shed")
    handed = _handed(reasoning=first_with)
    await _pass(strategy, handed, None)
    kept = _kept(handed, _CALL_MESSAGE)
    if first_with:
        kept.contents = [c for c in kept.contents if not is_per_call(c)]
    else:
        marked = mark_per_call(Content.from_text_reasoning(text=_REASONING))
        kept.contents = [marked, *kept.contents]
    await _pass(strategy, handed, None)
    assert strategy.carries_view

    fresh = _handed(reasoning=first_with)
    await _pass(strategy, fresh, None)

    assert strategy.calls_resumed == 1
    sent = _reasoning_sent(fresh)
    assert _CALL_MESSAGE in sent and set(sent.values()) == {first_with}
    assert strategy.take_saved_view()


@pytest.mark.parametrize("first_with", [True, False])
async def test_a_turn_that_changed_marked_items_on_the_kept_messages_saves_its_layout(
    first_with: bool,
) -> None:
    strategy = _strategy(_Summarizer(), budget=_BUDGET, policy="shed")
    handed = _handed(reasoning=first_with)
    await _pass(strategy, handed, None)
    kept = _kept(handed, _CALL_MESSAGE)
    if first_with:
        kept.contents = [c for c in kept.contents if not is_per_call(c)]
    else:
        marked = mark_per_call(Content.from_text_reasoning(text=_REASONING))
        kept.contents = [marked, *kept.contents]

    await _pass(strategy, handed, None)

    assert strategy.carries_view
    assert strategy.take_saved_view()


async def test_a_shared_item_edited_beside_an_added_marked_item_does_not_raise() -> None:
    strategy = _strategy(_Summarizer(), budget=_BUDGET, policy="shed")
    handed = _handed(reasoning=False)
    original = list(handed)
    async with handed_form(handed):
        await _pass(strategy, handed, None)
    assert strategy.carries_view

    fresh: list[Message] = []
    for message in original:
        again = copy.copy(message)
        again.contents = list(message.contents)
        if message.message_id == _CALL_MESSAGE:
            again.contents[0].text = "Reading it twice."
            again.contents.append(mark_per_call(Content.from_text_reasoning(text=_REASONING)))
        fresh.append(again)
    async with handed_form(fresh):
        await _pass(strategy, fresh, None)

    sent = _reasoning_sent(fresh)
    assert sent.get(_CALL_MESSAGE) is True


def _writes(*, reasoning: bool) -> list[Message]:
    from test_superseded import _write

    messages = [*_write("w1"), *_write("w2")]
    if reasoning:
        call = messages[0]
        marked = mark_per_call(Content.from_text_reasoning(text=_REASONING))
        call.contents = [marked, *call.contents]
    return messages


@pytest.mark.parametrize("first_with", [True, False])
async def test_an_accepted_argument_omission_replays_whether_or_not_marked_items_come_first(
    first_with: bool,
) -> None:
    """An edit is keyed by its item's place among the unmarked items, so a restore handed the
    call with a marked item before it, or without the one it had, still replays the edit."""
    from test_superseded import _arguments_of, _file_conversation, _on

    strategy = _on()
    await strategy(_file_conversation())
    assert strategy.resources_latched
    first = _writes(reasoning=first_with)
    assert await strategy(first)
    assert "content" not in _arguments_of(first, "w1")
    restored = _on()
    restored.restore_session_state(json.loads(json.dumps(strategy.session_state())))

    again = _writes(reasoning=not first_with)
    await restored(again)

    assert "content" not in _arguments_of(again, "w1")


async def test_a_marked_reasoning_item_still_guards_its_prefix_against_new_edits() -> None:
    """A marked item is sent on its call, so the signed-reasoning guard holds for it: a call it
    stands in front of gets no edit it did not already have."""
    from test_superseded import _arguments_of, _file_conversation, _on, _write

    strategy = _on()
    await strategy(_file_conversation())
    messages = [*_write("w5"), *_write("w6")]
    marked = mark_per_call(Content.from_text_reasoning(text=_REASONING))
    messages[2].contents = [marked, *messages[2].contents]

    await strategy(messages)

    assert "content" in _arguments_of(messages, "w5")


def _repeat_reads(*, marked: bool) -> list[Message]:
    from test_repeated_results import _read

    messages = [*_read("a"), *_read("b")]
    if marked:
        answer = messages[1]
        answer.contents = [
            mark_per_call(Content.from_text("Sent with this call only.")),
            *answer.contents,
        ]
    return messages


@pytest.mark.parametrize("first_with", [True, False])
def test_an_accepted_repeat_notice_replays_whether_or_not_marked_items_come_first(
    first_with: bool,
) -> None:
    """A repeated result's binding names it among the unmarked items, so a signed prefix still
    gets the accepted notice back after a marked item before it comes or goes."""
    from test_repeated_results import TOOL, _points_to, _read
    from test_superseded import _reasoning

    from maf_compaction import SupersededResourceCompactionStrategy

    stage = SupersededResourceCompactionStrategy([TOOL])
    first = _repeat_reads(marked=first_with)
    assert stage.apply(first) and _points_to(first, "a", "b")
    restored = SupersededResourceCompactionStrategy([TOOL])
    restored.restore_session_state(stage.session_state())

    later = _repeat_reads(marked=not first_with)
    history = [*later[:2], _reasoning("signed"), *later[2:], *_read("c")]
    assert restored.apply(history)

    assert _points_to(history, "a", "b")


def test_a_recall_calls_identity_ignores_a_marked_item_before_it() -> None:
    from maf_compaction._toolsummary import _call_identity, _identity_forms

    call = Content.from_function_call("call-r", "recall", arguments={})
    plain = Message("assistant", [Content.from_text("Recalling."), call], message_id="m-1")
    marked = mark_per_call(Content.from_text_reasoning(text=_REASONING))
    carried = Message("assistant", [marked, *plain.contents], message_id="m-1")

    assert _call_identity(plain, 1) == _call_identity(carried, 2) == "message:m-1:1"
    assert _identity_forms(plain, 1) == _identity_forms(carried, 2)


def test_a_marked_call_and_an_unmarked_recall_call_get_distinct_identities() -> None:
    from maf_compaction._toolsummary import _call_identity, _identity_forms

    marked = mark_per_call(Content.from_function_call("call-p", "lookup", arguments={}))
    recall = Content.from_function_call("call-r", "recall", arguments={})
    message = Message("assistant", [marked, recall], message_id="m-1")

    assert _call_identity(message, 1) == "message:m-1:0"
    assert _call_identity(message, 0) == "message:m-1:per-call-0"
    assert _identity_forms(message, 0).isdisjoint(_identity_forms(message, 1))


def _counted_kept(*contents: Content) -> Message:
    message = Message("assistant", list(contents), message_id="kept")
    message.additional_properties = {GROUP_ANNOTATION_KEY: {GROUP_TOKEN_COUNT_KEY: 40}}
    return message


def _count(message: Message) -> int | None:
    return message.additional_properties[GROUP_ANNOTATION_KEY].get(GROUP_TOKEN_COUNT_KEY)


@pytest.mark.parametrize("staged", [False, True])
@pytest.mark.parametrize("change", ["added", "removed", "grown", "none"])
def test_a_kept_message_whose_marked_items_changed_is_counted_again(
    change: str, staged: bool
) -> None:
    """The kept list's count was taken with the last call's marked items, not this call's."""
    reasoning = mark_per_call(Content.from_text_reasoning(text=_REASONING))
    text = Content.from_text("Reading it first.")
    stored = _counted_kept(*([text] if change == "added" else [reasoning, text]))
    shared = stored.additional_properties[GROUP_ANNOTATION_KEY]
    handed = Handed.take([stored])
    if staged:
        # As a package edit left it, which skips the form check.
        handed.staged[0] = handed.digests[0] or ""
    view = CarriedView(handed, [stored])
    if change == "added":
        stored.contents.insert(0, reasoning)
    elif change == "removed":
        del stored.contents[0]
    elif change == "grown":
        reasoning.text = _REASONING * 50
    messages = [stored]

    resumed = view.resume(messages, Handed.take(messages))

    assert resumed is not None
    assert _count(stored) == (40 if change == "none" else None)
    assert shared == {GROUP_TOKEN_COUNT_KEY: 40}


def test_a_marked_item_removed_then_restored_on_the_kept_list_is_counted_each_time() -> None:
    """A continuing view records the items its own pass counted, not the first view's."""
    reasoning = mark_per_call(Content.from_text_reasoning(text=_REASONING))
    stored = _counted_kept(reasoning, Content.from_text("Reading it first."))
    view = CarriedView(Handed.take([stored]), [stored])
    messages = [stored]
    counts: list[int | None] = []
    for change in ("remove", "restore"):
        if change == "remove":
            del stored.contents[0]
        else:
            stored.contents.insert(0, reasoning)
        assert view.resume(messages, Handed.take(messages)) is not None
        counts.append(_count(stored))
        # The pass counts it again, and leaves a view that continues this one.
        stored.additional_properties[GROUP_ANNOTATION_KEY][GROUP_TOKEN_COUNT_KEY] = 30
        view = CarriedView(Handed.take(messages), list(messages), continuing=view)

    assert counts == [None, None]


@pytest.mark.parametrize("change", ["removed", "none"])
def test_a_copy_sharing_the_kept_annotation_is_counted_again_when_marked_items_changed(
    change: str,
) -> None:
    """A shallow copy with the kept message's own annotation stands in for it unchanged."""
    reasoning = mark_per_call(Content.from_text_reasoning(text=_REASONING))
    text = Content.from_text("Reading it first.")
    stored = _counted_kept(reasoning, text)
    view = CarriedView(Handed.take([stored]), [stored])
    loaded = copy.copy(stored)
    loaded.contents = [text] if change == "removed" else [reasoning, text]
    messages = [loaded]

    resumed = view.resume(messages, Handed.take(messages))

    assert resumed is not None and resumed.restored
    assert messages[0] is loaded
    assert _count(loaded) == (None if change == "removed" else 40)
    assert _count(stored) == 40


def test_a_kept_message_beside_a_fresh_copy_is_counted_again_when_marked_items_changed() -> None:
    """A list mixing kept messages with fresh copies resumes the stored way, kept ones as-is."""
    reasoning = mark_per_call(Content.from_text_reasoning(text=_REASONING))
    kept = _counted_kept(Content.from_text("Reading it first."))
    reply = Message("assistant", ["Done."], message_id="reply")
    view = CarriedView(Handed.take([kept, reply]), [kept, reply])
    kept.contents.insert(0, reasoning)
    messages = [kept, copy.copy(reply)]

    resumed = view.resume(messages, Handed.take(messages))

    assert resumed is not None and resumed.restored
    assert messages[0] is kept
    assert _count(kept) is None
