"""A newer preserved copy of a host's state supersedes the older copies for each pass."""

from __future__ import annotations

import contextlib
import copy
import functools
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any, Final

import pytest
from agent_framework import AgentSession, Message
from agent_framework._compaction import EXCLUDE_REASON_KEY, EXCLUDED_KEY
from test_call_carryover import _budget, _compact, _Rebuilding, _transcript
from test_pass_cost import _applied
from test_persisted_view_passes import _modes, _pass
from test_record_budget import TOKENIZER, _size, _Summarizer

from maf_compaction import (
    DEFAULT_RECORD_BUDGET_SHARE,
    PRESERVE_REASON_KEY,
    PRESERVED_KEY,
    SUMMARY_MODE_BOUNDARY,
    CompactionBudgetExceeded,
    CompactionStack,
    InMemoryViewStore,
    RecallGate,
    SessionCompactionRegistry,
    ToolResultAnchoredSummarizationCompactionStrategy,
    ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
    ToolResultRecallMiddleware,
    UserTurnAnchoredSummarizationCompactionStrategy,
    is_preserved,
    set_preserved,
    superseded_messages,
    superseding,
)
from maf_compaction._carryover import CarriedView, Handed
from maf_compaction._record_replay import ReplayView
from maf_compaction._saved_view import DeclineReason, resume_saved_view, save_view
from maf_compaction._usersummary import EXCLUDE_REASON as USER_EXCLUDE_REASON

pytestmark = pytest.mark.anyio

_Composed = ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
_STATE: Final[str] = "host_state_kind"
_HOST_REASON: Final[str] = "host"
_TODO: Final[str] = "todo"
_ROSTER: Final[str] = "roster"
_LOGGER: Final[str] = "maf_compaction"
_CALLS: Final[int] = 6
#: Copies the host stores: every key a host or the package writes on a message for itself.
_HOST_KEYS: Final[tuple[str, ...]] = (PRESERVED_KEY, PRESERVE_REASON_KEY, _STATE)


def _state_key(message: Message) -> str | None:
    value = message.additional_properties.get(_STATE)
    return value if isinstance(value, str) else None


def _copy(name: str, version: int, *, preserved: bool = True, role: str = "user") -> Message:
    properties: dict[str, Any] = {_STATE: name}
    if preserved:
        properties |= {PRESERVED_KEY: True, PRESERVE_REASON_KEY: _HOST_REASON}
    text = f"{name} v{version}: " + "item " * 150
    return Message(role, [text], message_id=f"{name}{version}", additional_properties=properties)


def _kept(*names: str) -> Message:
    properties = {PRESERVED_KEY: True, PRESERVE_REASON_KEY: _HOST_REASON}
    return Message("user", [" ".join(names)], additional_properties=properties)


def _with_state(transcript: list[Message]) -> list[Message]:
    """Put a new preserved task-list copy right after each narration, as a state update."""
    out: list[Message] = []
    version = 0
    for message in transcript:
        out.append(message)
        if (message.message_id or "").startswith("narration"):
            out.append(_copy(_TODO, version))
            version += 1
    return out


def _keyed_strategy(
    budget: int, *, key: bool | Callable[[Message], str | None] = True
) -> _Composed:
    supersede_key = (_state_key if key else None) if isinstance(key, bool) else key
    return _Composed(
        tokenizer=TOKENIZER,
        tool_results=ToolResultAnchoredSummarizationCompactionStrategy(
            max_input_tokens=budget,
            tokenizer=TOKENIZER,
            keep_head_groups=1,
            keep_tail_groups=1,
            trigger_fraction=0.01,
            fallback_fraction=0.99,
        ),
        user_turns=UserTurnAnchoredSummarizationCompactionStrategy(
            max_input_tokens=budget,
            tokenizer=TOKENIZER,
            client=_Summarizer(),
            trigger_fraction=0.01,
            summary_mode=SUMMARY_MODE_BOUNDARY,
            remembered_requests=2,
            summary_options={"max_tokens": 4096},
        ),
        overflow_policy="shed",
        harder_attempts=0,
        record_budget_share=DEFAULT_RECORD_BUDGET_SHARE,
        supersede_key=supersede_key,
    )


def _keyed_registry(budget: int, **options: Any) -> SessionCompactionRegistry:
    def build() -> CompactionStack:
        gate = RecallGate()
        recall = ToolResultRecallMiddleware(
            max_input_tokens=budget, tokenizer=TOKENIZER, arm=gate.arm, disarm=gate.disarm
        )
        return CompactionStack(_keyed_strategy(budget), gate, recall)

    return SessionCompactionRegistry(build, **options)


def _host_marks(messages: list[Message]) -> list[tuple[str | None, list[Any], dict[str, Any]]]:
    return [
        (
            message.message_id,
            [content.to_dict() for content in message.contents],
            {key: message.additional_properties.get(key) for key in _HOST_KEYS},
        )
        for message in messages
    ]


def _excluded(messages: list[Message], name: str) -> list[str | None]:
    return [
        message.message_id
        for message in messages
        if message.additional_properties.get(_STATE) == name
        and message.additional_properties.get(EXCLUDED_KEY)
    ]


def test_inside_a_pass_only_the_newest_preserved_copy_of_each_state_is_preserved() -> None:
    plain = _kept("no state")
    todo = [_copy(_TODO, version) for version in range(3)]
    roster = [_copy(_ROSTER, version) for version in range(2)]
    unpreserved_later = _copy(_ROSTER, 9, preserved=False)
    lone_plan = _copy("plan", 0)
    messages = [plain, todo[0], roster[0], todo[1], lone_plan, roster[1], todo[2]]
    messages.append(unpreserved_later)
    before = copy.deepcopy([m.additional_properties for m in messages])

    with superseding(messages, _state_key):
        assert [is_preserved(m) for m in todo] == [False, False, True]
        assert [is_preserved(m) for m in roster] == [False, True]
        assert is_preserved(plain)
        assert is_preserved(lone_plan)
        assert not is_preserved(unpreserved_later)

    assert all(is_preserved(m) for m in (*todo, *roster, plain, lone_plan))
    assert [m.additional_properties for m in messages] == before


def test_an_unpreserved_or_excluded_later_copy_releases_nothing() -> None:
    older = _copy(_TODO, 0)
    unpreserved = _copy(_TODO, 1, preserved=False)
    excluded = _copy(_TODO, 2)
    excluded.additional_properties[EXCLUDED_KEY] = True

    assert superseded_messages([older, unpreserved], _state_key) == ()
    assert superseded_messages([older, excluded], _state_key) == ()
    assert superseded_messages([older, excluded, _copy(_TODO, 3)], _state_key) == (
        older,
        excluded,
    )


def test_without_a_key_every_mark_holds() -> None:
    messages = [_copy(_TODO, version) for version in range(3)]

    with superseding(messages, None):
        assert all(is_preserved(m) for m in messages)


def test_a_superseded_copy_is_never_written_during_the_pass() -> None:
    older, newer = _copy(_TODO, 0), _copy(_TODO, 1)
    before = copy.deepcopy(older.additional_properties)

    with superseding([older, newer], _state_key):
        assert not set_preserved(older, preserved=False)
        assert not set_preserved(older, preserved=True, reason="package_hold")

    assert older.additional_properties == before


def test_a_nested_scope_keeps_the_releases_of_the_whole_list() -> None:
    older, newer = _copy(_TODO, 0), _copy(_TODO, 1)

    with superseding([older, newer], _state_key), superseding([older], _state_key):
        assert not is_preserved(older)


async def _sending(strategy: _Composed, messages: list[Message]) -> None:
    await _compact(strategy, messages)


async def _storing(strategy: _Composed, messages: list[Message]) -> None:
    await strategy.compact_stored(messages)


async def _called(strategy: _Composed, messages: list[Message]) -> None:
    with contextlib.suppress(CompactionBudgetExceeded):
        await strategy(messages)


@pytest.mark.parametrize("entry", [_sending, _storing, _called], ids=["before", "stored", "call"])
async def test_an_over_budget_pass_takes_superseded_copies_and_never_the_newest(
    entry: Callable[[_Composed, list[Message]], Awaitable[None]],
) -> None:
    messages = _with_state(_transcript(14, 10, 6))
    originals = [m for m in messages if _STATE in m.additional_properties]
    newest = messages[[m.message_id for m in messages].index(f"{_TODO}9")]
    before = _host_marks(originals)

    await entry(_keyed_strategy(_budget(messages, 0.4)), messages)

    assert _excluded(messages, _TODO) == [f"{_TODO}{version}" for version in range(9)]
    assert not newest.additional_properties.get(EXCLUDED_KEY)
    assert _host_marks(originals) == before


async def test_a_superseded_copy_taken_on_one_call_lets_every_later_call_resume() -> None:
    """Shed beside the narration it follows, a copy changes no note the next call matches."""
    transcript = _with_state(_transcript(14, 10, 6))
    strategy = _keyed_strategy(_budget(transcript, 0.4))
    host = _Rebuilding(transcript)
    states = [m for m in transcript if _STATE in m.additional_properties]
    marks = _host_marks(states)

    for call in range(1, _CALLS + 1):
        handed = host.hand()
        await _compact(strategy, handed)
        assert _excluded(handed, _TODO), f"call {call} sent every superseded copy"
        host.answered(call)

    assert strategy.calls_resumed == _CALLS - 1
    assert _host_marks(states) == marks


async def test_a_newer_copy_arriving_in_the_tail_releases_the_last_one_and_the_next_call_resumes(
    caplog: pytest.LogCaptureFixture,
) -> None:
    transcript = _with_state(_transcript(14, 10, 6))
    strategy = _keyed_strategy(_budget(transcript, 0.4))
    host = _Rebuilding(transcript)
    for call in (1, 2):
        await _compact(strategy, host.hand())
        host.answered(call)
    host.carried_in.append(_copy(_TODO, 10))
    handed = host.hand()
    with superseding(handed, _state_key):
        assert not is_preserved(next(m for m in handed if m.message_id == f"{_TODO}9"))
    await _compact(strategy, handed)
    host.answered(3)
    resumed = strategy.calls_resumed

    handed = host.hand()
    await _compact(strategy, handed)

    assert strategy.calls_resumed == resumed + 1
    assert not [m for m in handed if m.message_id == f"{_TODO}10"][0].additional_properties.get(
        EXCLUDED_KEY
    )


async def test_another_process_restores_the_persisted_view_of_a_conversation_with_superseded_copies(
    caplog: pytest.LogCaptureFixture,
) -> None:
    transcript = _with_state(_transcript(14, 10, 6))
    budget = _budget(transcript, 0.4)
    store = InMemoryViewStore()
    session = AgentSession(session_id="superseded")
    host = _Rebuilding(transcript)
    handed = host.hand()
    await _pass(_keyed_registry(budget, view_store=store), session, handed)
    assert _excluded(handed, _TODO)
    host.answered(1)

    with caplog.at_level(logging.INFO, logger=_LOGGER):
        sent = await _pass(_keyed_registry(budget, view_store=store), session, host.hand())

    assert _modes(caplog) == ["persisted view restored"]
    assert (f"{_TODO}9", "user") in [(message_id, role) for message_id, role, _ in sent]
    assert f"{_TODO}0" not in [message_id for message_id, _, _ in sent]


async def test_with_no_keyed_message_a_key_changes_nothing_a_call_sends() -> None:
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.4)
    runs: list[list[Any]] = []
    for key in (False, True):
        strategy = _keyed_strategy(budget, key=key)
        host = _Rebuilding(copy.deepcopy(transcript))
        sent: list[Any] = []
        for call in range(1, _CALLS + 1):
            sent.append(await _compact(strategy, host.hand()))
            host.answered(call)
        runs.append([sent, strategy.session_state(), strategy.calls_resumed])

    assert runs[0] == runs[1]


def test_a_key_is_part_of_the_settings_a_persisted_view_is_bound_to() -> None:
    budget = 10_000
    without = _keyed_strategy(budget, key=False).configuration_fingerprint()

    assert _keyed_strategy(budget, key=False).configuration_fingerprint() == without
    assert _keyed_strategy(budget).configuration_fingerprint() not in {None, without}
    assert _keyed_strategy(budget).supersede_key is _state_key


def _prefixed_key(prefix: str, message: Message) -> str | None:
    name = _state_key(message)
    return None if name is None else f"{prefix}{name}"


class _KeyReader:
    def __call__(self, message: Message) -> str | None:
        return _state_key(message)


class _OtherKeyReader:
    def __call__(self, message: Message) -> str | None:
        return _state_key(message)


def test_a_partial_or_a_callable_object_key_is_fingerprinted_by_what_it_calls() -> None:
    budget = 10_000

    def fingerprint(key: Callable[[Message], str | None]) -> str | None:
        return _keyed_strategy(budget, key=key).configuration_fingerprint()

    by_a = fingerprint(functools.partial(_prefixed_key, "a:"))
    by_b = fingerprint(functools.partial(_prefixed_key, "b:"))
    by_object = fingerprint(_KeyReader())

    assert None not in {by_a, by_b, by_object}
    assert by_a == fingerprint(functools.partial(_prefixed_key, "a:"))
    assert by_a != by_b
    assert by_object == fingerprint(_KeyReader())
    assert by_object != fingerprint(_OtherKeyReader())


def test_the_newest_copy_stays_held_wherever_the_same_object_recurs() -> None:
    older, newest = _copy(_TODO, 0), _copy(_TODO, 1)
    messages = [older, newest, Message("assistant", ["noted"]), newest]

    assert superseded_messages(messages, _state_key) == (older,)
    with superseding(messages, _state_key):
        assert not is_preserved(older)
        assert is_preserved(newest)


def _hiding(messages: list[Message], hidden: set[str]) -> dict[str, Any]:
    """A saved layout of ``messages`` that hides the copies named in ``hidden``."""
    kept: list[Message] = []
    for message in messages:
        if message.message_id in hidden:
            message = copy.copy(message)
            message.additional_properties = {
                **message.additional_properties,
                EXCLUDED_KEY: True,
                EXCLUDE_REASON_KEY: USER_EXCLUDE_REASON,
            }
        kept.append(message)
    saved = save_view(CarriedView(Handed.take(messages), kept), {})
    assert saved is not None
    return json.loads(json.dumps(saved))


@pytest.mark.parametrize(
    ("hidden", "restored"),
    [
        pytest.param({f"{_TODO}0"}, True, id="older only"),
        pytest.param({f"{_TODO}0", f"{_TODO}1"}, False, id="older and newest"),
    ],
)
def test_a_layout_hiding_a_copy_resumes_only_while_its_superseder_is_still_sent(
    caplog: pytest.LogCaptureFixture, hidden: set[str], restored: bool
) -> None:
    def handed() -> list[Message]:
        return [
            Message("user", ["Start."], message_id="task"),
            _copy(_TODO, 0),
            _copy(_TODO, 1),
            Message("user", ["Next."], message_id="tail"),
        ]

    saved = _hiding(handed(), hidden)
    messages = handed()

    with (
        caplog.at_level(logging.INFO, logger=_LOGGER),
        superseding(messages, _state_key),
    ):
        resumed = resume_saved_view(saved, {}, messages, Handed.take(messages))

    assert (resumed is not None) is restored
    assert any(DeclineReason.HELD in r.getMessage() for r in caplog.records) is not restored


def _by_id(messages: list[Message], message_id: str) -> Message:
    return next(message for message in messages if message.message_id == message_id)


def test_a_copy_of_a_superseded_copy_stays_released_and_a_copy_of_the_newest_stays_held() -> None:
    older, newest = _copy(_TODO, 0), _copy(_TODO, 1)
    messages = [older, newest]

    with superseding(messages, _state_key):
        older_copy, newest_copy = copy.copy(older), copy.copy(newest)
        forked = ReplayView(list(messages)).fork().messages

        assert not is_preserved(older_copy)
        assert is_preserved(newest_copy)
        assert not set_preserved(older_copy, preserved=True)
        assert not is_preserved(_by_id(forked, f"{_TODO}0"))
        assert is_preserved(_by_id(forked, f"{_TODO}1"))
    assert is_preserved(older_copy)


@pytest.mark.parametrize("sharer", ["newest copy", "unkeyed preserved message"])
def test_an_id_another_preserved_message_carries_is_not_released_by_id(sharer: str) -> None:
    older, newest = _copy(_TODO, 0), _copy(_TODO, 1)
    if sharer == "newest copy":
        shared = newest
    else:
        shared = _kept("unkeyed")
    shared.message_id = older.message_id

    with superseding([older, shared, newest], _state_key):
        assert not is_preserved(older)
        assert is_preserved(shared)
        assert is_preserved(copy.copy(shared))


async def test_a_pass_that_replays_staged_record_edits_keeps_the_superseded_copy_released() -> None:
    strategy, _, _, handed = await _applied(records=12, narration=8)
    older, newest = _copy(_TODO, 0), _copy(_TODO, 1)
    rebuilt = copy.deepcopy(handed)
    rebuilt[1:1] = [older, newest]
    _size(rebuilt)

    with superseding(rebuilt, _state_key):
        assert strategy._replay_record_edits(rebuilt)  # pyright: ignore[reportPrivateUsage]

        assert not is_preserved(_by_id(rebuilt, f"{_TODO}0"))
        assert is_preserved(_by_id(rebuilt, f"{_TODO}1"))
    assert all(
        _by_id(rebuilt, name).additional_properties[PRESERVED_KEY] for name in ("todo0", "todo1")
    )
