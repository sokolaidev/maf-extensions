"""Repeated-result decisions across compaction passes and restored histories."""

from __future__ import annotations

import logging
from copy import deepcopy
from typing import Any

import pytest
from agent_framework import AgentSession, Annotation, Content, Message
from agent_framework._compaction import EXCLUDED_KEY
from test_persisted_view_passes import _LOGGER, _modes, _pass
from test_superseded import _composed, _exchange, _reasoning, _result_of, _stale
from test_superseded_view import _stage_registry

from maf_compaction import (
    CompactionBudgetExceeded,
    InMemoryViewStore,
    ResourceTool,
    SupersededResourceCompactionStrategy,
    is_superseded_stand_in,
    set_preserved,
)

BODY = "é" * 2_000
TOOL = ResourceTool("load_skill", repeated_results=True)


def _read(call_id: str, body: str = BODY, name: str = TOOL.name) -> list[Message]:
    return _exchange(call_id, name, {"path": call_id}, body)


def _points_to(messages: list[Message], source: str, target: str) -> bool:
    result = _result_of(messages, source)
    return (
        is_superseded_stand_in(result.result)
        and f"call {target}." in result.result
        and [item.text for item in result.items or []] == [result.result]
    )


def test_keeps_the_newest_identical_result_of_each_opted_in_tool() -> None:
    messages = [
        *_read("a"),
        *_read("b"),
        *_read("other", name="list"),
        *_read("short1", BODY[:-1]),
        *_read("different", BODY[:-1] + " "),
        *_read("short2", BODY[:-1]),
        *_read("c"),
    ]
    original = deepcopy(messages)
    stage = SupersededResourceCompactionStrategy(
        [TOOL, ResourceTool("list", repeated_results=True)]
    )
    assert stage.apply(messages)
    assert _points_to(messages, "a", "c") and _points_to(messages, "b", "c")
    assert [m.to_dict() for m in messages[4:]] == [m.to_dict() for m in original[4:]]
    assert [m.message_id for m in messages] == [m.message_id for m in original]
    assert stage.resource_results_shortened == 2
    assert stage.resource_chars_reclaimed == 2 * (len(BODY) - len(_result_of(messages, "a").result))
    assert not stage.apply(messages)
    assert not SupersededResourceCompactionStrategy(
        [ResourceTool(TOOL.name, reads=("path",))]
    ).apply(original)


def test_repeat_notices_keep_the_properties_of_the_copy_they_replace() -> None:
    messages: list[Message] = []
    copies = [
        ("a", {"label": {"integrity": "untrusted"}}, {}),
        ("b", {}, {"source": "b"}),
        ("c", {"label": {"integrity": "trusted"}}, {"source": "c"}),
    ]
    for call_id, item_properties, result_properties in copies:
        call, answer = _read(call_id)
        items = [
            Content.from_text(part, additional_properties=item_properties) for part in (BODY, "end")
        ]
        answer.contents = [
            Content.from_function_result(
                call_id, result=items, additional_properties=result_properties
            )
        ]
        messages.extend((call, answer))
    newest = deepcopy(_result_of(messages, "c").to_dict())
    stage = SupersededResourceCompactionStrategy([TOOL])
    assert stage.apply(messages)
    assert stage.resource_results_shortened == 2
    for call_id, item_properties, result_properties in copies[:-1]:
        assert _points_to(messages, call_id, "c")
        notice = _result_of(messages, call_id)
        assert notice.items and notice.items[0].additional_properties == item_properties
        assert notice.additional_properties == result_properties
    assert _result_of(messages, "c").to_dict() == newest
    assert not stage.apply(messages)


@pytest.mark.parametrize("bad_index", [0, 1])
@pytest.mark.parametrize(
    "form",
    [
        "media",
        "mixed_properties",
        "annotations",
        "item_annotations",
        "item_provider",
        "provider",
        "split",
        "mismatch",
        "multiple",
        "stand_in",
    ],
)
def test_only_unambiguous_full_plain_results_can_replace_one_another(
    bad_index: int, form: str
) -> None:
    messages = [*_read("a"), *_read("b")]
    call_id = ("a", "b")[bad_index]
    result = _result_of(messages, call_id)
    if form == "media":
        result.items = [Content.from_uri("https://example.com/image.png", media_type="image/png")]
    elif form == "mixed_properties":
        for copy_id in ("a", "b"):
            copy = _result_of(messages, copy_id)
            copy.items = [Content.from_text(BODY), Content.from_text(BODY)]
            copy.result = BODY + "\n" + BODY
        assert result.items
        result.items[0].additional_properties["label"] = 1
    elif form == "annotations":
        result.annotations = [Annotation(type="citation", title="source")]
    elif form == "item_annotations":
        assert result.items
        result.items[0].annotations = [Annotation(type="citation", title="source")]
    elif form == "item_provider":
        assert result.items
        result.items[0].raw_representation = object()
    elif form == "provider":
        result.raw_representation = object()
    elif form == "split":
        result.items = [Content.from_text(BODY), Content.from_text(BODY)]
        result.result = BODY + "\n" + BODY
        other = _result_of(messages, ("b", "a")[bad_index])
        other.result = result.result
        other.items = [Content.from_text(result.result)]
    elif form == "mismatch":
        result.result += " "
    elif form == "multiple":
        messages[2 * bad_index + 1].contents.append(
            Content.from_function_result(call_id, result="extra")
        )
    else:
        stage = SupersededResourceCompactionStrategy([TOOL])
        assert stage.apply(messages)
        notice = _result_of(messages, "a").result
        messages = [*_read("a", notice), *_read("b", notice)]
    spec = ResourceTool(TOOL.name, repeated_results=True, repeated_result_min_chars=1)
    assert not SupersededResourceCompactionStrategy([spec]).apply(messages)


@pytest.mark.parametrize("originals", [True, False])
def test_restored_notice_tracks_the_surviving_body_and_can_recover_after_its_loss(
    originals: bool,
) -> None:
    stage = SupersededResourceCompactionStrategy([TOOL])
    messages = [*_read("a"), *_read("b")]
    original = deepcopy(messages)
    assert stage.apply(messages)
    restored = SupersededResourceCompactionStrategy([TOOL])
    restored.restore_session_state(stage.session_state())
    messages = [*(original if originals else messages), *_read("c")]
    assert restored.apply(messages)
    assert _points_to(messages, "a", "c") and _points_to(messages, "b", "c")

    messages[-1].additional_properties[EXCLUDED_KEY] = True
    assert restored.apply(messages)
    assert "the full content is no longer in context" in _result_of(messages, "a").result
    assert not restored.apply(messages)
    messages.extend(_read("d"))
    assert restored.apply(messages)
    assert _points_to(messages, "a", "d") and _points_to(messages, "b", "d")


def test_signed_prefix_replays_exactly_and_keeps_its_named_full_copy() -> None:
    stage = SupersededResourceCompactionStrategy([TOOL])
    messages = [*_read("a"), *_read("b")]
    assert stage.apply(messages)
    original = [*_read("a"), _reasoning("signed"), *_read("b"), *_read("c")]
    assert stage.apply(original)
    assert _points_to(original, "a", "b")
    assert _result_of(original, "b").result == _result_of(original, "c").result == BODY
    assert not stage.apply(original)
    assert stage.apply(original, across_reasoning=True)
    assert _points_to(original, "a", "c") and _points_to(original, "b", "c")


@pytest.mark.parametrize("accepted_write", [False, True])
def test_resource_supersession_keeps_the_full_target_of_a_protected_repeat(
    accepted_write: bool,
) -> None:
    stage = SupersededResourceCompactionStrategy(
        [
            ResourceTool(TOOL.name, reads=("path",), repeated_results=True),
            ResourceTool("write", changes=("path",)),
        ],
        succeeded=lambda *_: True,
    )
    initial = [*_read("a"), *_read("b")]
    assert stage.apply(initial) and _points_to(initial, "a", "b")
    write = _exchange("w", "write", {"path": "b"}, "ok")
    if accepted_write:
        editable = [*_read("b"), *deepcopy(write)]
        assert stage.apply(editable) and _stale(editable, "b", by="w")
    history = [*_read("a"), _reasoning("signed"), *_read("b"), *write]
    assert stage.apply(history)
    assert _points_to(history, "a", "b")
    assert _result_of(history, "b").result == BODY
    assert not stage.apply(history)
    assert stage.apply(history, across_reasoning=True)
    assert _stale(history, "b", by="w")


@pytest.mark.parametrize("same_occurrence", [False, True])
def test_replay_with_a_reused_call_id_requires_one_durable_occurrence(
    same_occurrence: bool,
) -> None:
    stage = SupersededResourceCompactionStrategy([TOOL])
    assert stage.apply([*_read("a"), *_read("b")])
    restored = SupersededResourceCompactionStrategy([TOOL])
    restored.restore_session_state(stage.session_state())
    later_call, later_result = _read("a")
    later_call.message_id = "another-call"
    if not same_occurrence:
        later_result.message_id = "another-answer"
    history = [*_read("a"), *_read("b"), _reasoning("signed"), later_call, later_result]
    assert restored.apply(history) is (not same_occurrence)
    if same_occurrence:
        assert _result_of(history, "a").result == BODY
    else:
        assert _points_to(history, "a", "b")
    assert later_result.contents[0].result == BODY


@pytest.mark.anyio
@pytest.mark.parametrize("labelled", [False, True])
async def test_stack_versions_repeated_edits_and_replays_them_in_signed_history(
    labelled: bool,
) -> None:
    def registry():
        return _stage_registry(None, (TOOL,))

    with registry().activate(AgentSession(session_id="original")) as stack:
        assert stack.to_dict()["version"] == 11
        messages = [*_read("a", BODY * 2), *_read("b", BODY * 2)]
        if labelled:
            items = _result_of(messages, "a").items
            assert items
            items[0].additional_properties["label"] = {"integrity": "untrusted"}
        history = [*deepcopy(messages), _reasoning("signed")]
        await stack.strategy(messages)
        assert _points_to(messages, "a", "b")
        snapshot = stack.to_dict()
        assert snapshot["version"] == 20
    with registry().activate(AgentSession(session_id="restored")) as restored:
        # Version 13 recorded the same decision shape for plain repeats.
        legacy = deepcopy(snapshot)
        del legacy["strategy"]["decisions"]["coverage_origins"]
        legacy["version"] = 14
        restored.restore(legacy if labelled else legacy | {"version": 13})
        assert restored.to_dict() == legacy
        restored.restore(snapshot)
        assert restored.to_dict() == snapshot
        await restored.strategy(history)
        assert _points_to(history, "a", "b")
        assert _result_of(history, "a").to_dict() == _result_of(messages, "a").to_dict()


def test_replaying_the_original_reproduces_a_notice_the_host_already_handed_back() -> None:
    stage = SupersededResourceCompactionStrategy([TOOL])
    messages = [*_read("a"), *_read("b")]
    assert stage.apply(messages)
    handed = deepcopy(messages)
    messages.extend(_read("c"))
    assert stage.apply(messages) and _points_to(messages, "a", "c")

    set_preserved(handed[-1], preserved=True)
    assert not stage.apply(handed)
    original = [*_read("a"), _reasoning("signed"), *handed[2:]]
    assert stage.apply(original)
    assert _points_to(original, "a", "b")


@pytest.mark.parametrize("absent", [False, True])
@pytest.mark.parametrize("host_preserved", [False, True])
def test_protected_earlier_view_overrides_later_repeat_decisions(
    absent: bool, host_preserved: bool
) -> None:
    stage = SupersededResourceCompactionStrategy([TOOL])
    messages = [*_read("a"), *_read("b")]
    assert stage.apply(messages)
    if absent:
        messages = messages[:2]
        assert stage.apply(messages)
    handed = deepcopy(messages)
    earlier_notice = _result_of(handed, "a").result
    messages.extend(_read("c"))
    assert stage.apply(messages) and _points_to(messages, "a", "c")

    restored = SupersededResourceCompactionStrategy([TOOL])
    restored.restore_session_state(stage.session_state())
    if host_preserved:
        set_preserved(handed[1], preserved=True)
    else:
        handed.insert(2, _reasoning("signed"))
    handed.extend(_read("c"))
    before = [message.to_dict() for message in handed]
    assert not restored.apply(handed)
    assert [message.to_dict() for message in handed] == before

    rebuilt = [*_read("a"), _reasoning("signed")]
    if not absent:
        rebuilt.extend(_read("b"))
    rebuilt.extend(_read("c"))
    assert restored.apply(rebuilt)
    assert _result_of(rebuilt, "a").result == earlier_notice
    if not absent:
        assert _result_of(rebuilt, "b").result == BODY
    assert not restored.apply(rebuilt)


def test_preserved_results_remain_whole_and_changed_sources_do_not_inherit_decisions() -> None:
    stage = SupersededResourceCompactionStrategy([TOOL])
    messages = [*_read("p"), *_read("a"), *_read("b")]
    set_preserved(messages[1], preserved=True)
    assert stage.apply(messages)
    assert _result_of(messages, "p").result == BODY
    assert _points_to(messages, "a", "b")
    changed = [*_read("a", BODY + "new"), *_read("b")]
    assert not stage.apply(changed)
    changed = [*_read("a"), _reasoning("signed"), *_read("b")]
    changed[0].contents[0].arguments = {"path": "replaced"}
    assert not stage.apply(changed)


@pytest.mark.anyio
async def test_composed_pass_repairs_a_target_lost_after_the_latched_stage() -> None:
    spec = ResourceTool(TOOL.name, repeated_results=True, repeated_result_min_chars=200)
    strategy = _composed(resource_tools=[spec])
    small = [*_read("a", "z" * 200), *_read("b", "z" * 200)]
    assert not await strategy(small)
    assert not strategy.resources_latched
    large = [*_read("x", BODY * 2), *_read("y", BODY * 2)]
    assert await strategy(large)
    assert _points_to(large, "x", "y")
    # Restore the latch onto fresh input that would otherwise stay below the trigger.
    state = strategy.session_state()
    strategy = _composed(resource_tools=[spec])
    strategy.restore_session_state(state)
    assert await strategy(small)
    assert _points_to(small, "a", "b")

    async def remove_target(history: list[Message], **kwargs: Any) -> bool:
        _result_of(history, "b").result = "shortened"
        _result_of(history, "b").items = [Content.from_text("shortened")]
        return True

    strategy.tool_results.compact_against = remove_target  # type: ignore[method-assign]
    assert await strategy(small)
    assert "the full content is no longer in context" in _result_of(small, "a").result


@pytest.mark.anyio
@pytest.mark.parametrize("policy", ["shed", "raise"])
async def test_only_shed_can_collapse_a_repeat_behind_reasoning_on_overflow(policy: str) -> None:
    strategy = _composed(resource_tools=[TOOL], overflow_policy=policy)
    history = [*_read("a", BODY * 3), _reasoning("signed"), *_read("b", BODY * 3)]
    if policy == "raise":
        with pytest.raises(CompactionBudgetExceeded):
            await strategy(history)
        assert _result_of(history, "a").result == BODY * 3
    else:
        assert await strategy(history)
        assert _points_to(history, "a", "b")
        assert _result_of(history, "b").result == BODY * 3


@pytest.mark.anyio
async def test_restoring_a_persisted_repeat_notice_matches_rebuilding_the_view(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = InMemoryViewStore()
    session = AgentSession(session_id="repeat")
    history = [
        Message("user", ["Load the skill."], message_id="user"),
        *_read("a", BODY * 2),
        *_read("b", BODY * 2),
    ]
    first = _result_of(history, "a")
    assert first.items
    first.items[0].additional_properties["label"] = {"integrity": "untrusted"}
    next_turn = [
        *deepcopy(history),
        Message("user", ["Load it again."], message_id="next"),
        *_read("c", BODY * 2),
    ]
    await _pass(_stage_registry(store, (TOOL,)), session, history)
    assert _points_to(history, "a", "b")
    rebuilt = AgentSession(session_id="rebuilt")
    rebuilt.state.update(deepcopy(session.state))
    expected = await _pass(_stage_registry(None, (TOOL,)), rebuilt, deepcopy(next_turn))
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        sent = await _pass(_stage_registry(store, (TOOL,)), session, next_turn)
    assert _modes(caplog) == ["persisted view restored"]
    assert sent == expected
    assert _points_to(next_turn, "a", "c") and _points_to(next_turn, "b", "c")
    notice = _result_of(next_turn, "a")
    assert notice.items and notice.items[0].additional_properties["label"] == {
        "integrity": "untrusted"
    }
