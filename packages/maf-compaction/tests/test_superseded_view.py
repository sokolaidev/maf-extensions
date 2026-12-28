"""The superseded-resource stage's in-place edits and the persisted compacted view (#3151)."""

from __future__ import annotations

import contextlib
import copy
import logging
from collections.abc import Callable
from typing import Any

import pytest
from agent_framework import AgentSession, Content, Message
from test_persisted_view_passes import _LOGGER, _modes, _pass
from test_superseded import (
    BODY,
    CEILING,
    OMIT_TOOLS,
    READ,
    TOKENIZER,
    WRITE,
    _exchange,
    _file_conversation,
    _on,
    _read,
    _result_of,
    _stale,
    _write,
)

from maf_compaction import (
    SUPERSEDED_RESULTS_KEY,
    CompactionStack,
    InMemoryViewStore,
    RecallGate,
    ResourceTool,
    SessionCompactionRegistry,
    ToolResultRecallMiddleware,
    handed_form,
)
from maf_compaction._carryover import REPLACED_SOURCES_KEY, LayoutGap
from maf_compaction._composed import ViewWriteSkip

pytestmark = pytest.mark.anyio

_LARGE = "value=" + "v" * 3_000
_PASS_LINE = "Compaction pass:"
_Strategy = Any


def _write_then_read() -> list[Message]:
    arguments = {"file_name": "a.txt", "content": _LARGE, "overwrite": True}
    return [
        Message(role="system", contents=["You edit files."], message_id="sys"),
        Message(role="user", contents=["Edit a.txt."], message_id="u0"),
        *_exchange("w1", WRITE, arguments, "File 'a.txt' written."),
        *_read("r1", body=_LARGE),
    ]


def _parts(strategy: _Strategy) -> Any:
    return strategy.persisted_view_parts_or_skip()


def _handed_again(stored: list[Message]) -> list[Message]:
    """The stored messages as a host on per-call history persistence hands them: as copies."""
    copies: list[Message] = []
    for message in stored:
        clone = copy.copy(message)
        clone.additional_properties = dict(message.additional_properties)
        copies.append(clone)
    return copies


@pytest.mark.parametrize(
    ("conversation", "results", "arguments"),
    [(_file_conversation, 1, 1), (_write_then_read, 0, 1)],
)
@pytest.mark.parametrize("noted", [False, True])
async def test_a_pass_whose_stage_edited_still_leaves_a_view_to_persist(
    conversation: Any, results: int, arguments: int, noted: bool
) -> None:
    strategy = _on()
    messages = conversation()
    async with handed_form(messages) if noted else contextlib.nullcontext():
        await strategy.compact_before(messages, options={})
    assert strategy.resource_results_shortened == results
    assert strategy.resource_arguments_shortened == arguments
    assert not isinstance(_parts(strategy), ViewWriteSkip)


def _stage_registry(
    store: InMemoryViewStore | None, tools: tuple[ResourceTool, ...] = OMIT_TOOLS
) -> SessionCompactionRegistry:
    def build() -> CompactionStack:
        gate = RecallGate()
        recall = ToolResultRecallMiddleware(
            max_input_tokens=CEILING, tokenizer=TOKENIZER, arm=gate.arm, disarm=gate.disarm
        )
        return CompactionStack(_on(tools=tools), gate, recall)

    return SessionCompactionRegistry(build, view_store=store)


async def test_another_process_restores_the_view_a_stage_edit_left_on_the_unedited_history(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = InMemoryViewStore()
    session = AgentSession(session_id="edited")
    turn = _file_conversation()
    await _pass(_stage_registry(store), session, turn)
    assert _stale(turn, "r1", by="w1")

    def next_turn() -> list[Message]:
        return [*_file_conversation(), Message("user", ["Next."], message_id="u1")]

    rebuilt = AgentSession(session_id="rebuilt")
    rebuilt.state.update(copy.deepcopy(session.state))
    expected = await _pass(_stage_registry(None), rebuilt, next_turn())
    handed = next_turn()
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        sent = await _pass(_stage_registry(store), session, handed)

    assert _modes(caplog) == ["persisted view restored"]
    assert sent == expected
    assert _stale(handed, "r1", by="w1")
    (line,) = [r.getMessage() for r in caplog.records if r.getMessage().startswith(_PASS_LINE)]
    assert "; resource edits: results=1 arguments=1. incremental" in line, line


async def test_a_pass_line_names_resource_edits_only_when_its_stage_made_some(
    caplog: pytest.LogCaptureFixture,
) -> None:
    strategy = _on()
    messages = _file_conversation()
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await strategy.compact_before(messages, options={})
        await strategy.compact_before(messages, options={})
    first, second = [
        r.getMessage() for r in caplog.records if r.getMessage().startswith(_PASS_LINE)
    ]
    assert "; resource edits: results=1 arguments=1. rebuild reason=missing" in first, first
    assert "resource edits" not in second, second


@pytest.mark.parametrize("rebuilt", [False, True])
@pytest.mark.parametrize("edits_again", [False, True])
async def test_a_later_call_of_the_turn_still_leaves_a_view_to_persist(
    rebuilt: bool, edits_again: bool
) -> None:
    strategy = _on()
    messages = _file_conversation()
    stored = list(messages)
    await strategy.compact_before(messages, options={})
    assert not isinstance(_parts(strategy), ViewWriteSkip)
    shortened = strategy.resource_results_shortened

    added = _write("w2") if edits_again else _read("q1", "b.txt")
    later = [*_handed_again(stored), *added] if rebuilt else messages
    if not rebuilt:
        messages.extend(added)
    await strategy.compact_before(later, options={})

    assert strategy.pass_continued_view
    assert (strategy.resource_results_shortened > shortened) is edits_again
    assert not isinstance(_parts(strategy), ViewWriteSkip)
    await strategy.compact_before(
        [*_handed_again(stored), *added] if rebuilt else later, options={}
    )
    assert strategy.pass_continued_view
    assert not isinstance(_parts(strategy), ViewWriteSkip)


def _retext(content: Content, text: str) -> None:
    content.result = text
    content.items = [Content.from_text(text)]


@pytest.mark.parametrize("call_id", ["r1", "w1"])
@pytest.mark.parametrize("before_the_stage", [False, True])
async def test_a_source_the_host_edits_during_a_pass_still_leaves_no_view_to_persist(
    call_id: str, before_the_stage: bool
) -> None:
    """Only the stage's own edit is no edit after handing: r1 is the result it shortens."""
    strategy = _on()
    messages = _file_conversation()
    stage = strategy._superseded
    assert stage is not None
    apply, record_phase = stage.apply, strategy.tool_results.compact_against

    def host_edit() -> None:
        _retext(_result_of(messages, call_id), "File 'a.txt' written. " + BODY)

    def edited_first(history: list[Message], **kwargs: Any) -> bool:
        host_edit()
        return apply(history, **kwargs)

    async def edited_after(history: list[Message], **kwargs: Any) -> bool:
        host_edit()
        return await record_phase(history, **kwargs)

    if before_the_stage:
        stage.apply = edited_first  # type: ignore[method-assign]
    else:
        strategy.tool_results.compact_against = edited_after  # type: ignore[method-assign]
    await strategy.compact_before(messages, options={})

    assert _stale(messages, "r1", by="w1") is ((call_id == "r1") is before_the_stage)
    assert _parts(strategy) is ViewWriteSkip.UNREPRESENTABLE
    assert strategy.view_layout_gap is LayoutGap.EDITED_IN_PASS


async def test_a_stored_history_pass_whose_stage_edited_leaves_a_view_to_persist() -> None:
    strategy = _on()
    messages = _file_conversation()
    changed, carried = await strategy.compact_stored(
        messages, bound=strategy.view_decisions_digest()
    )
    assert changed and carried and strategy.resource_results_shortened
    assert _stale(messages, "r1", by="w1")
    assert not isinstance(_parts(strategy), ViewWriteSkip)


def _two_reads_then_a_write() -> list[Message]:
    """Reads of a.txt and b.txt answered in one tool message, then a write of a.txt."""
    issued = Message(
        role="assistant",
        contents=[
            Content.from_function_call(call_id=call_id, name=READ, arguments={"file_name": name})
            for call_id, name in (("r1", "a.txt"), ("r2", "b.txt"))
        ],
        message_id="reads",
    )
    answered = Message(
        role="tool",
        contents=[
            Content.from_function_result(call_id=call_id, result=_LARGE) for call_id in ("r1", "r2")
        ],
        message_id="results",
    )
    return [
        Message(role="system", contents=["You edit files."], message_id="sys"),
        Message(role="user", contents=["Edit both files."], message_id="u0"),
        issued,
        answered,
        *_write("w1"),
    ]


_RESULTS = 3


def _handed_apart(sent: list[Message]) -> list[Message]:
    """What a call sent, as a host storing role, contents and id hands it: nothing shared."""
    return [
        Message(
            role=message.role,
            contents=copy.deepcopy(message.contents),
            message_id=message.message_id,
        )
        for message in sent
    ]


def _handed_same_items(sent: list[Message]) -> list[Message]:
    """What a call sent, as a host keeping its items hands it: new lists of the same items."""
    return [
        Message(role=message.role, contents=list(message.contents), message_id=message.message_id)
        for message in sent
    ]


_Host = Callable[[list[Message]], list[Message]]
_hosts = pytest.mark.parametrize("host", [_handed_apart, _handed_same_items])


async def _a_stand_in_kept_apart(
    strategy: _Strategy, host: _Host = _handed_apart
) -> tuple[list[Message], Message]:
    """A call whose list keeps the last view's ``results`` message over the copy it is handed."""
    first = _two_reads_then_a_write()
    await strategy.compact_before(first, options={})
    assert _stale(first, "r1", by="w1")
    assert not isinstance(_parts(strategy), ViewWriteSkip)
    handed = [*host(first), *_write("w2", "b.txt")]
    return handed, handed[_RESULTS]


@_hosts
async def test_an_edit_of_a_stand_in_alone_still_leaves_a_view_to_persist(host: _Host) -> None:
    """The edit reaches the source too where the two lists hold the same items."""
    strategy = _on()
    handed, source = await _a_stand_in_kept_apart(strategy, host)
    await strategy.compact_before(handed, options={})

    assert strategy.pass_continued_view
    assert handed[_RESULTS].contents is not source.contents
    assert _stale(handed, "r2", by="w2")
    assert (_result_of([source], "r2").result == _LARGE) is (host is _handed_apart)
    assert not isinstance(_parts(strategy), ViewWriteSkip)

    await strategy.compact_before(host(handed), options={})
    assert strategy.pass_continued_view
    assert not isinstance(_parts(strategy), ViewWriteSkip)


@_hosts
async def test_another_process_restores_the_view_an_edited_stand_in_left(
    host: _Host, caplog: pytest.LogCaptureFixture
) -> None:
    store = InMemoryViewStore()
    session = AgentSession(session_id="apart")
    registry = _stage_registry(store)
    first = _two_reads_then_a_write()
    await _pass(registry, session, first)
    await _pass(registry, session, [*host(first), *_write("w2", "b.txt")])

    def next_turn() -> list[Message]:
        return [
            *_two_reads_then_a_write(),
            *_write("w2", "b.txt"),
            Message("user", ["Next."], message_id="u1"),
        ]

    rebuilt = AgentSession(session_id="rebuilt")
    rebuilt.state.update(copy.deepcopy(session.state))
    expected = await _pass(_stage_registry(None), rebuilt, next_turn())
    handed = next_turn()
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        sent = await _pass(_stage_registry(store), session, handed)

    assert _modes(caplog) == ["persisted view restored"]
    assert sent == expected
    assert _stale(handed, "r1", by="w1")
    assert _stale(handed, "r2", by="w2")


@_hosts
@pytest.mark.parametrize("in_place", [False, True])
@pytest.mark.parametrize("of_the_source", [False, True])
@pytest.mark.parametrize("before_the_stage", [False, True])
async def test_a_host_edit_beside_an_edited_stand_in_still_leaves_no_view_to_persist(
    host: _Host, in_place: bool, of_the_source: bool, before_the_stage: bool
) -> None:
    """The source and the stand-in are each held to, whether or not they hold the same items."""
    strategy = _on()
    handed, source = await _a_stand_in_kept_apart(strategy, host)
    stage = strategy._superseded
    assert stage is not None
    apply, record_phase = stage.apply, strategy.tool_results.compact_against

    def host_edit(history: list[Message]) -> None:
        stood = history[_RESULTS]
        assert stood.contents is not source.contents
        edited = source if of_the_source else stood
        if in_place:
            _retext(_result_of([edited], "r2"), "Read again.")
            return
        at = edited.contents.index(_result_of([edited], "r2"))
        edited.contents[at] = Content.from_function_result(call_id="r2", result="Read again.")

    def edited_first(history: list[Message], **kwargs: Any) -> bool:
        host_edit(history)
        return apply(history, **kwargs)

    async def edited_after(history: list[Message], **kwargs: Any) -> bool:
        host_edit(history)
        return await record_phase(history, **kwargs)

    if before_the_stage:
        stage.apply = edited_first  # type: ignore[method-assign]
    else:
        strategy.tool_results.compact_against = edited_after  # type: ignore[method-assign]
    await strategy.compact_before(handed, options={})

    assert strategy.pass_continued_view
    assert _result_of(handed, "r2").result != _LARGE
    assert _parts(strategy) is ViewWriteSkip.UNREPRESENTABLE
    assert strategy.view_layout_gap is LayoutGap.EDITED_IN_PASS


def _stored_edited(messages: list[Message], *, marked: bool) -> list[Message]:
    """The list a pass edited, as a host that stores it hands it back: read from its storage."""
    stored = [Message.from_dict(message.to_dict()) for message in messages]
    if not marked:
        for message in stored:
            message.additional_properties.pop(SUPERSEDED_RESULTS_KEY, None)
    return stored


def _next_user(turn: int) -> Message:
    return Message("user", [f"Next {turn}."], message_id=f"u{turn}")


@pytest.mark.parametrize("marked", [True, False])
async def test_another_process_restores_the_view_on_the_history_a_stage_edit_left(
    caplog: pytest.LogCaptureFixture, marked: bool
) -> None:
    store = InMemoryViewStore()
    session = AgentSession(session_id="edited")
    history = _file_conversation()
    await _pass(_stage_registry(store), session, history)
    assert _stale(history, "r1", by="w1")
    assert SUPERSEDED_RESULTS_KEY in history[3].additional_properties

    for turn in (1, 2):
        history = [*_stored_edited(history, marked=marked), _next_user(turn)]
        rebuilt = AgentSession(session_id="rebuilt")
        rebuilt.state.update(copy.deepcopy(session.state))
        expected = await _pass(_stage_registry(None), rebuilt, copy.deepcopy(history))
        caplog.clear()
        with caplog.at_level(logging.INFO, logger=_LOGGER):
            sent = await _pass(_stage_registry(store), session, history)

        assert _modes(caplog) == ["persisted view restored"], turn
        assert sent == expected
        assert _stale(history, "r1", by="w1")


@pytest.mark.parametrize("marked_first", [True, False])
async def test_a_mark_the_host_drops_or_hands_back_later_is_no_host_change(
    caplog: pytest.LogCaptureFixture, marked_first: bool
) -> None:
    store = InMemoryViewStore()
    session = AgentSession(session_id="mark")
    history = _file_conversation()
    await _pass(_stage_registry(store), session, history)
    marks = history[3].additional_properties[SUPERSEDED_RESULTS_KEY]

    for turn, marked in enumerate((marked_first, not marked_first, marked_first), start=1):
        history = [*_stored_edited(history, marked=marked), _next_user(turn)]
        if marked:
            history[3].additional_properties[SUPERSEDED_RESULTS_KEY] = list(marks)
        caplog.clear()
        with caplog.at_level(logging.INFO, logger=_LOGGER):
            await _pass(_stage_registry(store), session, history)
        assert _modes(caplog) == ["persisted view restored"], turn


async def test_another_process_restores_the_view_after_a_later_turn_shortened_an_earlier_one(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = InMemoryViewStore()
    session = AgentSession(session_id="later")
    history = [*_file_conversation()[:4], Message("assistant", ["Read."], message_id="a0")]
    await _pass(_stage_registry(store), session, history)
    history = [*_stored_edited(history, marked=True), _next_user(1), *_write("w1"), *_read("r2")]
    await _pass(_stage_registry(store), session, history)
    assert _stale(history, "r1", by="w1")

    history = [*_stored_edited(history, marked=True), _next_user(2)]
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _pass(_stage_registry(store), session, history)
    assert _modes(caplog) == ["persisted view restored"]


async def test_a_host_edit_of_a_shortened_result_still_declines_the_view(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = InMemoryViewStore()
    session = AgentSession(session_id="host-edit")
    history = _file_conversation()
    await _pass(_stage_registry(store), session, history)
    history = [*_stored_edited(history, marked=True), _next_user(1)]
    _retext(_result_of(history, "r1"), "Rewritten by the host.")
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _pass(_stage_registry(store), session, history)
    assert _modes(caplog) == ["full (persisted view declined)"]


async def test_a_state_decline_names_the_handed_properties_and_no_value(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = InMemoryViewStore()
    session = AgentSession(session_id="state")
    history = _file_conversation()
    await _pass(_stage_registry(store), session, history)
    history = [*_stored_edited(history, marked=True), _next_user(1)]
    history[3].additional_properties["host_note"] = "private text"
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _pass(_stage_registry(store), session, history)
    (line,) = [r.getMessage() for r in caplog.records if "saved view declined" in r.getMessage()]
    assert "host state is not one the layout accepts" in line
    assert line.endswith(f"properties=host_note,{REPLACED_SOURCES_KEY},{SUPERSEDED_RESULTS_KEY}"), (
        line
    )
    assert "private text" not in line
