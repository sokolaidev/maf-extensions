"""A per-call pass starts from the list the previous call's pass left.

A host that compacts before every model call rarely hands the strategy the list it compacted
last time: the framework's chat-middleware layer compacts a copy of the tool loop's list, and
per-service-call history persistence hands fresh copies of the stored messages. These tests
drive both, and a host that keeps its list, through the same calls. They read what each call
sends, how much of a pass is spent putting decisions back, and what the store is left holding.
"""

from __future__ import annotations

import copy
import logging
import sys
from collections import Counter
from typing import Any, Final, Literal

import pytest
from agent_framework import (
    Agent,
    AgentSession,
    BaseChatClient,
    ChatMiddleware,
    ChatMiddlewareLayer,
    ChatResponse,
    ChatResponseUpdate,
    Content,
    FunctionInvocationLayer,
    InMemoryHistoryProvider,
    Message,
    ResponseStream,
    create_harness_agent,
    tool,
)
from agent_framework._compaction import (
    EXCLUDE_REASON_KEY,
    EXCLUDED_KEY,
    GROUP_ANNOTATION_KEY,
    GROUP_TOKEN_COUNT_KEY,
    SUMMARIZED_BY_SUMMARY_ID_KEY,
    SUMMARY_OF_GROUP_IDS_KEY,
    apply_compaction,
    included_token_count,
    project_included_messages,
    set_excluded,
)
from test_pass_cost import _applied, _counting
from test_record_budget import (
    TOKENIZER,
    _history,
    _record_pair,
    _sent,
    _size,
    _strategy,
    _Summarizer,
    _tool_group,
)
from test_superseded import _on, _write
from test_superseded import _read as _file_read

from maf_compaction import (
    DEFAULT_MAX_CARRIED_VIEWS,
    CompactionBudgetExceeded,
    CompactionStack,
    RecallGate,
    SessionCompactionProvider,
    SessionCompactionRegistry,
    SessionToolResultRecallMiddleware,
    ToolResultAnchoredSummarizationCompactionStrategy,
    ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
    ToolResultRecallMiddleware,
    make_session_record_merge_middleware,
)
from maf_compaction._anchored import AnchoredCompactionStrategy, _is_marker
from maf_compaction._artifacts import RECORD_MARKER
from maf_compaction._carryover import CarriedView, Handed, _positions, _removals_unfit, apply_view
from maf_compaction._composed import ListEdit, _RecordMergeWork
from maf_compaction._pass_seconds import PassStage, WalkCount
from maf_compaction._preserve import (
    IN_LINKED_GROUP,
    MIXED_ATTRIBUTION,
    PRESERVE_REASON_KEY,
    set_preserved,
)
from maf_compaction._record_replay import JOURNAL_WINDOWS, RECORD_JOURNAL
from maf_compaction._refetchable import notice_plan, notice_settings
from maf_compaction._request import RECALL_PROMPT_KEY
from maf_compaction._shed import positional_shed_sources
from maf_compaction._summary_input import summary_input_tokens
from maf_compaction._tool_rounds import (
    ROUND_SHAPES,
    SettledDecline,
    SettledTools,
    _ordinary_call_ids,  # pyright: ignore[reportPrivateUsage]
    round_properties,
)
from maf_compaction._toolsummary import (
    PRESERVE_REASON_UNRECORDED,
    RECALL_TOOL_NAME,
    build_record_message,
)

pytestmark = pytest.mark.anyio

_Composed = ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
_ATTRIBUTION = "_attribution"
_HOST_REASON = "host"

#: Records, shed narration and plain tool groups in the transcript, and the budget's share of it.
_SHAPES = [
    pytest.param((14, 10, 6), 0.33, id="tight"),
    pytest.param((14, 10, 6), 0.6, id="loose"),
    pytest.param((30, 20, 12), 0.25, id="long-tight"),
    pytest.param((8, 4, 20), 0.5, id="mostly-tools"),
    pytest.param((20, 0, 0), 0.4, id="records-only"),
]
_CALLS = 8


def _transcript(records: int, narration: int, groups: int) -> list[Message]:
    messages = _history(records)
    for index in range(narration):
        messages[2:2] = [
            Message("user", [f"Question {index}."], message_id=f"question{index}"),
            Message("assistant", [f"Narration {index}. " * 20], message_id=f"narration{index}"),
        ]
    for index in range(groups):
        messages[-1:-1] = _tool_group(100 + index)
    return messages


def _budget(transcript: list[Message], share: float) -> int:
    return int(_size(copy.deepcopy(transcript)) * share)


#: How many calls each round a host answers declares; the results come back in another order.
_parallel = 1
_ROUND_SIZES = [pytest.param(1, id="one-call"), pytest.param(3, id="parallel-calls")]


@pytest.fixture
def parallel(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setattr(sys.modules[__name__], "_parallel", request.param)
    return request.param


def _answer(call: int) -> tuple[Message, Message]:
    """Return a model's tool calls and their results in one message, neither with an id."""
    names = [f"run{call}" if n == 0 else f"run{call}.{n}" for n in range(_parallel)]
    return (
        Message(
            "assistant",
            [
                {"type": "function_call", "call_id": name, "name": "read", "arguments": "{}"}
                for name in names
            ],
        ),
        Message(
            "tool",
            [
                {
                    "type": "function_result",
                    "call_id": name,
                    "result": f"result {name} " + "y" * (300 + 40 * call),
                }
                for name in reversed(names)
            ],
        ),
    )


class _Rebuilding:
    """A host on per-service-call history persistence.

    Each call is handed copies of the stored messages, made as ``SessionContext.extend_messages``
    makes them, and the messages the call carries in as they are. Those are stored once the
    call returns, with whatever the pass left on them.
    """

    def __init__(self, transcript: list[Message]) -> None:
        self.store: list[Message] = []
        self.carried_in = list(transcript)

    def hand(self) -> list[Message]:
        copies: list[Message] = []
        for message in self.store:
            clone = copy.copy(message)
            clone.additional_properties = dict(message.additional_properties)
            clone.additional_properties[_ATTRIBUTION] = {"source_id": "in_memory"}
            copies.append(clone)
        return [*copies, *self.carried_in]

    def answered(self, call: int) -> None:
        self.append(*_answer(call))

    def append(self, response: Message, result: Message) -> None:
        self.store = [*self.store, *self.carried_in, response]
        self.carried_in = [result]


class _Keeping:
    """A host that hands every call the list the last pass left, with what was said since."""

    def __init__(self, transcript: list[Message]) -> None:
        self.messages = list(transcript)

    def hand(self) -> list[Message]:
        return self.messages

    def answered(self, call: int) -> None:
        self.messages.extend(_answer(call))


async def _compact(strategy: _Composed, messages: list[Message]) -> list[Any]:
    """Compact as the framework does before a model call, and return what the call sends."""

    async def before(messages: list[Message]) -> bool:
        try:
            return await strategy.compact_before(messages, options={})
        except CompactionBudgetExceeded:
            return True

    await apply_compaction(messages, strategy=before)
    return _sent(messages)


def _without_carrying(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(CarriedView, "resume", lambda self, messages, current: None)


async def _run(
    host: _Rebuilding | _Keeping, strategy: _Composed, calls: int = _CALLS
) -> list[list[Any]]:
    sent: list[list[Any]] = []
    for call in range(1, calls + 1):
        sent.append(await _compact(strategy, host.hand()))
        host.answered(call)
    return sent


@pytest.mark.parametrize(("shape", "share"), _SHAPES)
async def test_a_rebuilt_list_sends_what_a_kept_list_sends(
    monkeypatch: pytest.MonkeyPatch, shape: tuple[int, int, int], share: float
) -> None:
    """Rebuilding the list every call changes nothing a call sends, and puts nothing back."""
    budget = _budget(_transcript(*shape), share)
    kept = await _run(
        _Keeping(_transcript(*shape)), _strategy(_Summarizer(), budget=budget, policy="shed")
    )
    strategy = _strategy(_Summarizer(), budget=budget, policy="shed")
    host = _Rebuilding(_transcript(*shape))
    calls: Counter[str] = Counter()
    for name in ("_record_replay_view", "_match_record_edit"):
        _counting(monkeypatch, _Composed, name, calls)

    for call in range(1, _CALLS + 1):
        calls.clear()
        sent = await _compact(strategy, host.hand())
        host.answered(call)

        assert sent == kept[call - 1], f"call {call} sent something else than a kept list"
        if call > 1:
            assert not calls, f"call {call} rebuilt a record's window"
    assert strategy.calls_resumed == _CALLS - 1


@pytest.mark.parametrize("parallel", _ROUND_SIZES, indirect=True)
@pytest.mark.parametrize("trigger", [0.0001, 0.9])
@pytest.mark.parametrize("configuration", ["stock", "subclass", "resources", "both"])
async def test_settled_tool_rounds_match_full_passes(
    monkeypatch: pytest.MonkeyPatch,
    trigger: float,
    configuration: str,
    parallel: int,
) -> None:
    strategy, summarizer, _, handed = await _applied(9, 4)
    if configuration in {"subclass", "both"}:
        for part in (
            strategy,
            strategy.tool_results,
            strategy.user_turns,
            strategy.tool_results.fallback,
        ):
            monkeypatch.setattr(part, "__class__", type("Host", (type(part),), {}))
    strategy.tool_results.trigger_fraction = trigger
    full = _strategy(_Summarizer(), budget=strategy.max_input_tokens, cap=None)
    full.tool_results.trigger_fraction = trigger
    if configuration in {"resources", "both"}:
        strategy._superseded = _on()._superseded
        full._superseded = _on()._superseded
    full.restore_session_state(strategy.session_state())
    monkeypatch.setattr(full, "_settled_tools", lambda *_: None)
    host, reference = _Rebuilding(copy.deepcopy(handed)), _Rebuilding(copy.deepcopy(handed))
    work: Counter[str] = Counter()
    for owner, name in (
        (strategy, "_replay_record_edits"),
        (strategy, "_over"),
        (strategy, "_annotate_messages"),
        (strategy.tool_results, "_record_candidates"),
        (strategy.tool_results, "_resume_record_phase"),
    ):
        _counting(monkeypatch, owner, name, work)
    asked = len(summarizer.requests)
    raw = None
    for call in range(1, 10):
        work.clear()
        actual, expected = host.hand(), reference.hand()
        assert await _compact(strategy, actual) == await _compact(full, expected)
        assert included_token_count(actual) == included_token_count(expected)
        assert [m.to_dict() for m in actual] == [m.to_dict() for m in expected]
        assert strategy.session_state() == full.session_state()
        if raw is not None:
            assert any(
                part.raw_representation is raw
                for message in project_included_messages(actual)
                for part in message.contents
            )
        if call >= 3:
            assert work["_resume_record_phase"] == 1
            assert work["_over"] == work["_replay_record_edits"] == work["_annotate_messages"] == 0
        if call >= 8:
            assert work["_record_candidates"] == 0
        raw = object()
        for loop in (host, reference):
            loop.answered(call)
            loop.store[-1].contents[0].raw_representation = raw
            loop.store[-1].contents.insert(0, Content.from_text_reasoning(text="checking"))
            loop.carried_in[0].contents[0].result = f"delivery CODE-{call:05}"
    assert strategy.calls_resumed == 8
    assert len(summarizer.requests) == asked


_REFETCH_NOTICE = "Removed. Call read again if needed."
_REUSED = "; settled rounds reused"
_IDENTIFIED_ANSWERS = 3


def _refetching(strategy: _Composed) -> None:
    strategy._refetch_notices = notice_settings({"read": _REFETCH_NOTICE})
    strategy.tool_results.refetchable_tools = frozenset(strategy._refetch_notices)


class _Identified(_Rebuilding):
    """A rebuilding host whose first answers carry message ids, so only theirs are refetchable."""

    def answered(self, call: int) -> None:
        super().answered(call)
        if call <= _IDENTIFIED_ANSWERS:
            self.store[-1].message_id = f"ask{call}"
            self.carried_in[0].message_id = f"got{call}"


@pytest.mark.parametrize("parallel", _ROUND_SIZES, indirect=True)
@pytest.mark.parametrize(("trigger", "shortens"), [(0.0001, True), (0.9, False)])
async def test_settled_tool_rounds_with_refetchable_tools_match_full_passes(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    trigger: float,
    shortens: bool,
    parallel: int,
) -> None:
    """A pass that writes no new notice reuses settled rounds and sends what a full pass sends."""
    strategy, _, _, handed = await _applied(9, 4)
    full = _strategy(_Summarizer(), budget=strategy.max_input_tokens, cap=None)
    for compactor in (strategy, full):
        _refetching(compactor)
        compactor.tool_results.trigger_fraction = trigger
    full.restore_session_state(strategy.session_state())
    monkeypatch.setattr(full, "_settled_tools", lambda *_: None)
    host, reference = _Identified(copy.deepcopy(handed)), _Identified(copy.deepcopy(handed))
    notes: list[str] = []
    for call in range(1, 12):
        actual, expected = host.hand(), reference.hand()
        caplog.clear()
        with caplog.at_level(logging.INFO, logger="maf_compaction._composed"):
            sent = await _compact(strategy, actual)
        notes.append(_settled_note(caplog))
        assert sent == await _compact(full, expected)
        assert [m.to_dict() for m in actual] == [m.to_dict() for m in expected]
        assert strategy.session_state() == full.session_state()
        host.answered(call)
        reference.answered(call)

    assert strategy.refetchable_results_shortened == full.refetchable_results_shortened
    assert bool(strategy.refetchable_results_shortened) == shortens
    assert notes[-4:] == [_REUSED] * 4
    refetched = "; settled rounds not reused: the pass before changed the list (refetchable)"
    assert (refetched in notes) == shortens


@pytest.mark.parametrize(
    ("host_type", "first"),
    [(_Keeping, "reuse"), (_Rebuilding, "reuse"), (_Keeping, "trigger"), (_Rebuilding, "replay")],
)
async def test_only_the_crossing_replays_when_new_notices_fit_the_prompt(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    host_type: type[_Keeping] | type[_Rebuilding],
    first: str,
) -> None:
    prior, _, applied, handed = await _applied(9, 4)
    budget = _size(applied) + 2_600
    strategy, full = (
        _strategy(_Summarizer(), budget=budget, policy="shed", cap=None) for _ in range(2)
    )
    for compactor in (strategy, full):
        compactor.restore_session_state(prior.session_state())
        _refetching(compactor)
        compactor.tool_results.trigger_fraction = 0.65 if first == "trigger" else 0.4
    monkeypatch.setattr(full, "_settled_tools", lambda *_: None)
    answer = _answer

    def read(call: int) -> tuple[Message, Message]:
        request, result = answer(call)
        request.message_id = f"ask{call}"
        if host_type is _Rebuilding:
            result.message_id = f"got{call}"
        # Retained reasoning protects the earlier results until the prompt exceeds its budget.
        request.contents.insert(
            0, Content.from_text_reasoning(text="checking", protected_data="signed")
        )
        result.contents[0].result = f"{call}:" + "x" * 1_600
        return request, result

    monkeypatch.setattr(sys.modules[__name__], "_answer", read)
    host, reference = host_type(copy.deepcopy(handed)), host_type(handed)
    notes: list[str] = []
    walks: list[bool] = []
    for call in range(1, 17):
        host.answered(call)
        reference.answered(call)
        actual, expected = host.hand(), reference.hand()
        if first == "replay" and call == 6:
            # One result already has a notice accepted on another copy of this history.
            _, fresh = notice_plan(
                [*read(1), *read(2)], strategy._refetch_notices, [], set(), anywhere=True
            )
            for compactor in (strategy, full):
                compactor._refetchable_edits.add(fresh[0].key)
        caplog.clear()
        with caplog.at_level(logging.INFO, logger="maf_compaction._composed"):
            sent = await _compact(strategy, actual)
        notes.append(_settled_note(caplog))
        walks.append("record edits: walks=" in caplog.text)
        if host_type is _Keeping and strategy._list_edits == (ListEdit.REFETCHABLE,):
            carried = strategy._carried
            assert carried is not None and carried.settled_tools is not None
            sources = positional_shed_sources(actual)
            assert sources and carried.settled_tools.shed_sources(actual) == sources
        assert sent == await _compact(full, expected)
        assert included_token_count(actual) == included_token_count(expected) <= budget
        assert [m.to_dict() for m in actual] == [m.to_dict() for m in expected]
        assert strategy.session_state() == full.session_state()

    crossing = f"; settled rounds not reused: {SettledDecline.OVER_BUDGET.value}"
    crossings = [i for i, note in enumerate(notes) if note == crossing]
    assert len(crossings) == 4
    for i in crossings:
        assert walks[i]
        if i == crossings[0] and first == "replay":
            assert notes[i + 1] == (
                "; settled rounds not reused: the pass before changed the list (replay, refetchable)"
            )
            assert walks[i + 1]
        elif i == crossings[0] and first == "trigger":
            assert notes[i + 1] == f"; settled rounds not reused: {SettledDecline.TRIGGER.value}"
            assert walks[i + 1]
        else:
            assert notes[i + 1] == _REUSED
            assert not walks[i + 1]


_REUSED_OVER = "; settled rounds reused, over the budget"
_Policy = Literal["shed", "raise"]


def _settled_note(caplog: pytest.LogCaptureFixture) -> str:
    (line,) = [r.getMessage() for r in caplog.records if "Compaction pass:" in r.getMessage()]
    _, note, rest = line.partition("; settled rounds")
    return note + rest.partition("; seconds:")[0]


def _exchange(index: int) -> tuple[Message, Message]:
    return (
        Message("assistant", [f"Progress {index}."]),
        Message("user", ["Please continue."], additional_properties={"host_loop": True}),
    )


@pytest.mark.parametrize("first", ["tool", "exchange"])
@pytest.mark.parametrize("trigger", [0.0001, 0.9])
async def test_settled_exchanges_match_full_passes(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, first: str, trigger: float
) -> None:
    strategy, _, _, handed = await _applied(9, 4)
    full = _strategy(_Summarizer(), budget=strategy.max_input_tokens, cap=None)
    for compactor in (strategy, full):
        compactor.tool_results.trigger_fraction = trigger
    full.restore_session_state(strategy.session_state())
    monkeypatch.setattr(full, "_settled_tools", lambda *_: None)
    host, reference = _Rebuilding(copy.deepcopy(handed)), _Rebuilding(copy.deepcopy(handed))
    growth = [
        "",
        first,
        "exchange",
        "tool",
        "tool exchange",
        "exchange tool",
        "exchange",
        "exchange",
    ]
    for call, batch in enumerate(growth):
        for loop in (host, reference):
            for kind in batch.split():
                if kind == "tool":
                    loop.answered(call)
                else:
                    loop.append(*_exchange(call))
        actual, expected = host.hand(), reference.hand()
        caplog.clear()
        with caplog.at_level(logging.INFO, logger="maf_compaction._composed"):
            sent = await _compact(strategy, actual)
        if call >= 2:
            assert _settled_note(caplog) == _REUSED
        assert sent == await _compact(full, expected)
        if call >= 2:
            assert strategy._walk_counts[WalkCount.WALKS] == 0 < full._walk_counts[WalkCount.WALKS]
        assert included_token_count(actual) == included_token_count(expected)
        assert [m.to_dict() for m in actual] == [m.to_dict() for m in expected]
        assert strategy.session_state() == full.session_state()


async def test_settled_exchanges_advance_the_record_wait_and_allow_user_compaction(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    strategy, _, _, handed = await _applied(9, 4)
    full = _strategy(_Summarizer(), budget=strategy.max_input_tokens, cap=None)
    for compactor in (strategy, full):
        compactor.tool_results.trigger_fraction = 0.0001
        compactor.user_turns.keep_tail_user_turns = 1
        compactor.user_turns.min_band_share = 0
    full.restore_session_state(strategy.session_state())
    monkeypatch.setattr(full, "_settled_tools", lambda *_: None)
    actual, expected = handed, copy.deepcopy(handed)
    for call in range(7):
        if call:
            for messages in (actual, expected):
                messages.extend(_answer(call) if call <= 4 else _exchange(call))
        if call == 4:
            strategy.user_trigger_fraction = full.user_trigger_fraction = 0.0001
        caplog.clear()
        with caplog.at_level(logging.INFO, logger="maf_compaction._composed"):
            sent = await _compact(strategy, actual)
        if call >= 4:
            assert _settled_note(caplog) == _REUSED
        assert sent == await _compact(full, expected)
        assert [m.to_dict() for m in actual] == [m.to_dict() for m in expected]
        assert strategy.session_state() == full.session_state()
        assert strategy.user_passes_waited == full.user_passes_waited
    assert strategy.user_passes_waited == 2
    assert strategy.user_compactions == 1


async def test_refused_exchanges_name_the_exchange_and_echoes_are_excluded(
    caplog: pytest.LogCaptureFixture,
) -> None:
    strategy, _, _, handed = await _applied(9, 4)
    host = _Rebuilding(handed)
    await _compact(strategy, host.hand())
    host.answered(1)
    await _compact(strategy, host.hand())

    async def advance(reply: Message, following: Message) -> tuple[str, list[Message]]:
        host.append(reply, following)
        caplog.clear()
        actual = host.hand()
        with caplog.at_level(logging.INFO, logger="maf_compaction._composed"):
            await _compact(strategy, actual)
        return _settled_note(caplog), actual

    reply, user = _exchange(2)
    user.additional_properties[PRESERVE_REASON_KEY] = "private value"
    added, _ = await advance(reply, user)
    boundary, _ = await advance(*_answer(3))
    assert "added round" in added
    assert "last round of the pass before" in boundary
    for note in (added, boundary):
        assert SettledDecline.EXCHANGE_PROPERTIES in note
        assert PRESERVE_REASON_KEY in note and "private value" not in note
    resumed, _ = await advance(*_answer(4))
    assert resumed == _REUSED
    echo, actual = await advance(Message("assistant", [RECORD_MARKER + " echo"]), _exchange(5)[1])
    assert SettledDecline.EXCHANGE_ECHO in echo
    assert actual[-2].additional_properties[EXCLUDED_KEY]


def test_plain_exchanges_require_unlinked_user_text_and_a_reply_without_calls() -> None:
    reply, user = _exchange(1)
    reply.contents.insert(0, Content.from_text_reasoning(text="checking"))
    assert _ordinary_call_ids(reply, user) == ()
    assert _ordinary_call_ids(_answer(1)[0], user) is SettledDecline.EXCHANGE_CONTENT
    assert _ordinary_call_ids(reply, Message("user", [])) is SettledDecline.EXCHANGE_CONTENT
    user.additional_properties[RECALL_PROMPT_KEY] = True
    assert _ordinary_call_ids(reply, user) is SettledDecline.EXCHANGE_PROPERTIES
    del user.additional_properties[RECALL_PROMPT_KEY]
    user.additional_properties[GROUP_ANNOTATION_KEY] = {SUMMARY_OF_GROUP_IDS_KEY: ["source"]}
    assert _ordinary_call_ids(reply, user) is SettledDecline.EXCHANGE_EXCLUDED
    del user.additional_properties[GROUP_ANNOTATION_KEY]
    user.additional_properties[EXCLUDED_KEY] = True
    assert _ordinary_call_ids(reply, user) is SettledDecline.EXCHANGE_EXCLUDED


def test_exchanges_recheck_user_properties_ids_and_turn_boundaries() -> None:
    strategy = _strategy(_Summarizer(), budget=1_000_000)

    def measure(
        steady: SettledTools, messages: list[Message], *, excluded: bool = False
    ) -> int | SettledDecline:
        return steady.measure(
            messages,
            steady.policy,
            tokenizer=TOKENIZER,
            budget=1_000_000,
            trigger=10_000,
            shed_ids=set(),
            shed_groups=set(),
            host_exclusions=excluded,
        )

    history = [*_history(0), *_exchange(1)]
    steady = strategy._settled_tools(history, [], _size(history))
    assert isinstance(steady, SettledTools)
    grown = [*history, *_exchange(2)]
    assert measure(steady, grown, excluded=True) is SettledDecline.EXCHANGE_HOST
    assert measure(steady, grown) == _size(grown)
    sources = steady.shed_sources(grown)
    assert sources == positional_shed_sources(grown)
    assert [group for _, group in sources] == [[history[-2]], [grown[-2]]]
    grown[-1].contents[0].id = history[0].message_id
    assert measure(steady, grown) is SettledDecline.EXCHANGE_ID
    history[-1].additional_properties["host_loop"] = False
    assert measure(steady, history) is SettledDecline.PREFIX_CHANGED

    record = _record_pair(1)
    record[0].contents.insert(0, Content.from_text_reasoning(text="planning"))
    history = [*_history(0), *record, *_answer(1)]
    steady = strategy._settled_tools(history, [], _size(history))
    assert isinstance(steady, SettledTools)
    assert measure(steady, [*history, *_exchange(2)]) is SettledDecline.EXCHANGE_RECORD


async def _over_the_budget(
    monkeypatch: pytest.MonkeyPatch, policy: _Policy, configuration: str = "stock"
) -> tuple[_Composed, _Composed, list[Message]]:
    """Return a strategy whose records alone exceed its budget, and one that never settles.

    The run's rounds stay in the fallback's kept tail, so no pass can shed them.
    """
    strategy, _, applied, handed = await _applied(9, 4)
    full = _strategy(_Summarizer(), budget=strategy.max_input_tokens, cap=None)
    full.restore_session_state(strategy.session_state())
    budget = _size(copy.deepcopy(applied)) // 2
    if configuration == "subclass":
        for part in (
            strategy,
            strategy.tool_results,
            strategy.user_turns,
            strategy.tool_results.fallback,
        ):
            monkeypatch.setattr(part, "__class__", type("Host", (type(part),), {}))
    for compactor in (strategy, full):
        compactor.max_input_tokens = budget
        compactor.overflow_policy = policy
        compactor.tool_results.fallback.keep_tail_groups = 40
        if configuration == "resources":
            compactor._superseded = _on()._superseded
    monkeypatch.setattr(full, "_settled_tools", lambda *_: None)
    return strategy, full, handed


@pytest.mark.parametrize("parallel", _ROUND_SIZES, indirect=True)
@pytest.mark.parametrize("policy", ["raise", "shed"])
@pytest.mark.parametrize("configuration", ["stock", "subclass", "resources"])
async def test_settled_tool_rounds_over_the_budget_match_full_passes(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    policy: _Policy,
    configuration: str,
    parallel: int,
) -> None:
    """Every pass is refused with nothing left to edit, and the next one reuses its rounds."""
    strategy, full, handed = await _over_the_budget(monkeypatch, policy, configuration)
    host, reference = _Rebuilding(copy.deepcopy(handed)), _Rebuilding(copy.deepcopy(handed))
    work: Counter[str] = Counter()
    for owner, name in (
        (strategy, "_replay_record_edits"),
        (strategy, "_keep_decisions"),
        (strategy, "_enforce_budget"),
        (strategy.tool_results, "_resume_record_phase"),
    ):
        _counting(monkeypatch, owner, name, work)
    raw = None
    for call in range(1, 10):
        work.clear()
        caplog.clear()
        actual, expected = host.hand(), reference.hand()
        with caplog.at_level(logging.INFO, logger="maf_compaction._composed"):
            sent = await _compact(strategy, actual)
        note = _settled_note(caplog)
        assert sent == await _compact(full, expected)
        assert included_token_count(actual) == included_token_count(expected)
        assert included_token_count(actual) > strategy.max_input_tokens
        assert [m.to_dict() for m in actual] == [m.to_dict() for m in expected]
        assert strategy.session_state() == full.session_state()
        assert work["_enforce_budget"] >= 1
        if call >= 3:
            assert note == _REUSED_OVER
            assert work["_resume_record_phase"] == 1
            assert work["_replay_record_edits"] == work["_keep_decisions"] == 0
        raw = object()
        for loop in (host, reference):
            loop.answered(call)
            loop.store[-1].contents[0].raw_representation = raw
            loop.store[-1].contents.insert(0, Content.from_text_reasoning(text="checking"))
            loop.carried_in[0].contents[0].result = f"delivery CODE-{call:05}"
    assert strategy.calls_resumed == 8


@pytest.mark.parametrize(
    ("policy", "share"),
    [("raise", 0.02), ("raise", 0.12), ("raise", 0.2), ("shed", 0.02), ("shed", 0.12)],
)
async def test_settled_tool_rounds_match_full_passes_as_the_list_crosses_the_budget(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    policy: _Policy,
    share: float,
) -> None:
    """Passes that summarize, shed or fit stand between the refused ones that edit nothing."""
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, share)
    strategy = _strategy(_Summarizer(), budget=budget, policy=policy)
    full = _strategy(_Summarizer(), budget=budget, policy=policy)
    for compactor in (strategy, full):
        compactor.tool_results.fallback.keep_tail_groups = 6
    monkeypatch.setattr(full, "_settled_tools", lambda *_: None)
    host, reference = _Rebuilding(copy.deepcopy(transcript)), _Rebuilding(transcript)
    notes: list[str] = []
    for call in range(1, 13):
        caplog.clear()
        actual, expected = host.hand(), reference.hand()
        with caplog.at_level(logging.INFO, logger="maf_compaction._composed"):
            sent = await _compact(strategy, actual)
        notes.append(_settled_note(caplog))
        assert sent == await _compact(full, expected)
        assert included_token_count(actual) == included_token_count(expected)
        assert [m.to_dict() for m in actual] == [m.to_dict() for m in expected]
        assert strategy.session_state() == full.session_state()
        for loop in (host, reference):
            loop.answered(call)
    assert _REUSED_OVER in notes


@pytest.mark.parametrize("ending", ["edited", "unsettled"])
async def test_a_refused_pass_that_edited_the_list_or_did_not_settle_leaves_no_settled_rounds(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, ending: str
) -> None:
    strategy, _, handed = await _over_the_budget(monkeypatch, "raise")
    host = _Rebuilding(handed)
    work: Counter[str] = Counter()
    _counting(monkeypatch, strategy, "_walk_record_edits", work)
    original = strategy._last_resort

    async def edited(*args: Any, **kwargs: Any) -> bool:
        await original(*args, **kwargs)
        return True

    async def unsettled(*args: Any, **kwargs: Any) -> bool:
        raise CompactionBudgetExceeded(2, 1)

    fourth = edited if ending == "edited" else unsettled
    notes: list[str] = []
    replays: list[int] = []
    for call in range(1, 7):
        monkeypatch.setattr(strategy, "_last_resort", fourth if call == 4 else original)
        work.clear()
        caplog.clear()
        with caplog.at_level(logging.INFO, logger="maf_compaction._composed"):
            await _compact(strategy, host.hand())
        notes.append(_settled_note(caplog))
        replays.append(work["_walk_record_edits"])
        host.answered(call)

    unsettled_note = f"; settled rounds not reused: {SettledDecline.UNSETTLED.value}"
    assert notes[2:4] == [_REUSED_OVER, _REUSED_OVER]
    assert replays[2:4] == [0, 0]
    assert notes[4] == (unsettled_note if ending == "edited" else "")
    assert replays[4] > 0
    assert notes[5] == (_REUSED_OVER if ending == "edited" else unsettled_note)


@pytest.mark.parametrize("policy", ["raise", "shed"])
@pytest.mark.parametrize("merge_cache_seconds", [None, 300.0])
async def test_a_ready_background_answer_applied_over_the_budget_leaves_no_settled_rounds(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    policy: _Policy,
    merge_cache_seconds: float | None,
) -> None:
    """With merges left to the worker, refused passes are reused until one applies its answer.

    Over the budget a warm prompt cache holds no answer back, so the pass after the worker
    finishes applies it, and the pass after that one replays in full.
    """
    transcript = _history(12)
    transcript[-1:-1] = _tool_group(100)
    budget = _budget(transcript, 0.3)
    pairs: list[tuple[_Composed, _RecordMergeWork]] = []
    for _ in range(2):
        compactor = _strategy(_Summarizer(), budget=budget, share=None, cap=None, policy=policy)
        compactor.merge_cache_seconds = merge_cache_seconds
        compactor.tool_results.fallback.keep_tail_groups = 40
        work = _RecordMergeWork()
        work.bind(compactor, None)
        work.defer_merges = True
        pairs.append((compactor, work))
    (strategy, _), (full, _) = pairs
    monkeypatch.setattr(full, "_settled_tools", lambda *_: None)
    hosts = [_Rebuilding(copy.deepcopy(transcript)), _Rebuilding(transcript)]
    replayed: Counter[str] = Counter()
    for name in ("_replay_record_edits", "_keep_decisions"):
        _counting(monkeypatch, strategy, name, replayed)
    notes: list[str] = []
    replays: list[int] = []
    merged: list[int] = []
    try:
        for call in range(1, 10):
            replayed.clear()
            caplog.clear()
            actual, expected = hosts[0].hand(), hosts[1].hand()
            with caplog.at_level(logging.INFO, logger="maf_compaction._composed"):
                sent = await _compact(strategy, actual)
            notes.append(_settled_note(caplog))
            replays.append(sum(replayed.values()))
            merged.append(strategy.records_merged)
            assert sent == await _compact(full, expected)
            assert included_token_count(actual) == included_token_count(expected)
            assert included_token_count(actual) > budget
            assert [m.to_dict() for m in actual] == [m.to_dict() for m in expected]
            assert strategy.session_state() == full.session_state()
            for host, (_, work) in zip(hosts, pairs, strict=True):
                host.answered(call)
                if call in (4, 7):
                    # The worker starts on the model's tool call, and answers before the next pass.
                    await work.start([host.store[-1]])
                    assert work._task is not None
                    await work._task
                    assert work.merges_ready()
    finally:
        for _, work in pairs:
            await work.close()

    unsettled = f"; settled rounds not reused: {SettledDecline.UNSETTLED.value}"
    assert notes == [
        "",
        unsettled,
        _REUSED_OVER,
        _REUSED_OVER,
        _REUSED_OVER,
        unsettled,
        _REUSED_OVER,
        _REUSED_OVER,
        unsettled,
    ]
    assert merged == [0, 0, 0, 0, 1, 1, 1, 2, 2]
    assert [count == 0 for count in replays] == [note == _REUSED_OVER for note in notes]


@pytest.mark.parametrize("merge_cache_seconds", [None, 300.0])
async def test_a_ready_record_write_applied_over_the_budget_leaves_no_settled_rounds(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    merge_cache_seconds: float | None,
) -> None:
    """Recall has stopped, so the worker writes the record for a round that leaves the kept tail.

    Until the tail is full no round can be shed or written, and each refused pass is reused.
    The pass after the worker prepares a write applies it, warm cache or not, and the pass
    after that one replays in full.
    """
    from test_summarizer_records import _SPLIT_INPUT, _record_of, _stopped
    from test_summarizer_records import _history as tool_run

    from maf_compaction._summarizer_records import PreparedWrite

    now = 1_000_000.0
    monkeypatch.setattr("maf_compaction._composed.time", lambda: now)
    transcript = tool_run(2)
    pairs: list[tuple[_Composed, _RecordMergeWork]] = []
    for _ in range(2):
        compactor = _stopped(_Summarizer(rewrite=_record_of), budget=40)
        compactor.user_turns.max_summary_input_tokens = _SPLIT_INPUT
        compactor.merge_cache_seconds = merge_cache_seconds
        compactor.tool_results.fallback.keep_tail_groups = 8
        work = _RecordMergeWork()
        work.bind(compactor, None)
        pairs.append((compactor, work))
    (strategy, _), (full, _) = pairs
    monkeypatch.setattr(full, "_settled_tools", lambda *_: None)
    hosts = [_Rebuilding(copy.deepcopy(transcript)), _Rebuilding(transcript)]
    replayed: Counter[str] = Counter()
    for name in ("_replay_record_edits", "_keep_decisions"):
        _counting(monkeypatch, strategy, name, replayed)
    notes: list[str] = []
    lines: list[str] = []
    replays: list[int] = []
    written: list[int] = []
    prepared: list[int] = []
    try:
        for call in range(1, 11):
            replayed.clear()
            caplog.clear()
            actual, expected = hosts[0].hand(), hosts[1].hand()
            for compactor, _ in pairs:
                # A refused pass records no call, and the host sends its list all the same.
                compactor.last_call_at = now - 1
            with caplog.at_level(logging.INFO, logger="maf_compaction._composed"):
                sent = await _compact(strategy, actual)
            notes.append(_settled_note(caplog))
            lines.extend(r.getMessage() for r in caplog.records if "pass:" in r.getMessage())
            replays.append(sum(replayed.values()))
            written.append(strategy.records_written)
            assert sent == await _compact(full, expected)
            assert included_token_count(actual) == included_token_count(expected)
            assert included_token_count(actual) > strategy.max_input_tokens
            assert [m.to_dict() for m in actual] == [m.to_dict() for m in expected]
            assert strategy.session_state() == full.session_state()
            for host, (_, work) in zip(hosts, pairs, strict=True):
                host.answered(call)
                await work.start([host.store[-1]])
                if work._task is not None:
                    await work._task
                assert all(isinstance(item, PreparedWrite) for item in work._ready)
            prepared.append(len(pairs[0][1]._ready))
    finally:
        for _, work in pairs:
            await work.close()

    unsettled = f"; settled rounds not reused: {SettledDecline.UNSETTLED.value}"
    assert prepared == [0, 0, 0, 0, 0, 1, 1, 0, 0, 0]
    assert written == [0, 0, 0, 0, 0, 0, 1, 2, 2, 2]
    assert notes == [
        "",
        unsettled,
        _REUSED_OVER,
        _REUSED_OVER,
        _REUSED_OVER,
        _REUSED_OVER,
        _REUSED_OVER,
        unsettled,
        unsettled,
        _REUSED_OVER,
    ]
    assert [count == 0 for count in replays] == [note == _REUSED_OVER for note in notes]
    assert not any("write_deferred" in line for line in lines)
    applied = [call for call, line in enumerate(lines, 1) if "write_applied[over_budget]=1" in line]
    assert applied == ([7, 8] if merge_cache_seconds else [])


@pytest.mark.parametrize("policy", ["raise", "shed"])
@pytest.mark.parametrize("hides", [None, "run2"])
async def test_settled_tool_rounds_over_the_budget_match_full_passes_with_a_host_strategy(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    policy: _Policy,
    hides: str | None,
) -> None:
    """A host strategy that decides nothing leaves refused passes reusable, and one that
    excludes a round on the sixth call makes that pass an edit the next one replays after."""
    source, _, applied, handed = await _applied(9, 4)
    budget = _size(copy.deepcopy(applied)) // 2
    deciding = False

    def build() -> _Composed:
        async def hide(messages: list[Message]) -> bool:
            changed = False
            for message in messages if deciding and hides else ():
                if any(part.call_id == hides for part in message.contents):
                    changed = set_excluded(message, excluded=True) or changed
            return changed

        base = _strategy(_Summarizer(), budget=source.max_input_tokens, cap=None, policy=policy)
        compactor = _Composed(
            tokenizer=base.tokenizer,
            tool_results=base.tool_results,
            user_turns=base.user_turns,
            overflow_policy=policy,
            harder_attempts=0,
            host_strategies={"hide": hide},
        )
        compactor.restore_session_state(copy.deepcopy(source.session_state()))
        compactor.max_input_tokens = budget
        compactor.tool_results.fallback.keep_tail_groups = 40
        return compactor

    strategy, full = build(), build()
    monkeypatch.setattr(full, "_settled_tools", lambda *_: None)
    host, reference = _Rebuilding(copy.deepcopy(handed)), _Rebuilding(copy.deepcopy(handed))
    replayed: Counter[str] = Counter()
    for name in ("_replay_record_edits", "_keep_decisions"):
        _counting(monkeypatch, strategy, name, replayed)
    notes: list[str] = []
    replays: list[int] = []
    hidden: list[bool] = []
    for call in range(1, 11):
        deciding = call >= 6
        replayed.clear()
        caplog.clear()
        actual, expected = host.hand(), reference.hand()
        with caplog.at_level(logging.INFO, logger="maf_compaction._composed"):
            sent = await _compact(strategy, actual)
        notes.append(_settled_note(caplog))
        replays.append(sum(replayed.values()))
        hidden.append(
            any(
                message.additional_properties.get(EXCLUDED_KEY)
                for message in actual
                if any(part.call_id == "run2" for part in message.contents)
            )
        )
        assert sent == await _compact(full, expected)
        assert included_token_count(actual) == included_token_count(expected)
        assert included_token_count(actual) > budget
        assert [m.to_dict() for m in actual] == [m.to_dict() for m in expected]
        assert strategy.session_state() == full.session_state()
        for loop in (host, reference):
            loop.answered(call)

    unsettled = f"; settled rounds not reused: {SettledDecline.UNSETTLED.value}"
    if hides is None:
        assert notes == ["", unsettled, *[_REUSED_OVER] * 8]
        assert replays[2:] == [0] * 8
        assert not any(hidden)
    else:
        # The sixth pass starts from settled rounds, and the exclusion sends it back to replay.
        assert notes == ["", unsettled, *[_REUSED_OVER] * 4, unsettled, *[_REUSED_OVER] * 3]
        assert replays[2:5] == replays[7:] == [0, 0, 0]
        assert replays[5] > 0 and replays[6] > 0
        assert hidden == [False] * 5 + [True] * 5


async def test_rounds_settled_over_the_budget_are_not_reused_once_the_list_fits(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    strategy, full, handed = await _over_the_budget(monkeypatch, "raise")
    outcomes: list[Any] = []
    notes: list[str] = []
    for compactor in (strategy, full):
        loop = _Rebuilding(copy.deepcopy(handed))
        for call in (1, 2, 3, 4):
            if call == 4:
                compactor.max_input_tokens = 1_000_000
            messages = loop.hand()
            caplog.clear()
            with caplog.at_level(logging.INFO, logger="maf_compaction._composed"):
                sent = await _compact(compactor, messages)
            notes.append(_settled_note(caplog))
            loop.answered(call)
        outcomes.append((sent, included_token_count(messages), compactor.session_state()))
    assert outcomes[0] == outcomes[1]
    assert notes[2] == _REUSED_OVER
    assert notes[3] == f"; settled rounds not reused: {SettledDecline.WITHIN_BUDGET.value}"


async def test_an_overridden_phase_still_runs_on_an_unchanged_prefix(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class Host(_Composed):
        entries = 0

        def _enter_pass(self, messages: list[Message]) -> Any:
            self.entries += 1
            return super()._enter_pass(messages)

    strategy, _, _, handed = await _applied(9, 4)
    strategy.__class__ = Host
    assert isinstance(strategy, Host)
    with caplog.at_level(logging.INFO, logger="maf_compaction._composed"):
        await _run(_Rebuilding(handed), strategy, calls=5)
    assert strategy.calls_resumed == 4
    assert strategy.entries == 5
    first, *resumed = [
        r.getMessage() for r in caplog.records if r.getMessage().startswith("Compaction pass:")
    ]
    assert "settled rounds" not in first
    assert len(resumed) == 4
    assert all(
        "; settled rounds not reused: a phase is overridden; seconds:" in line for line in resumed
    )


async def test_a_write_rechecks_the_settled_read_it_retires(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    strategy, _, _, handed = await _applied(9, 4)
    full = _strategy(_Summarizer(), budget=strategy.max_input_tokens, cap=None)
    full.restore_session_state(strategy.session_state())
    monkeypatch.setattr(full, "_settled_tools", lambda *_: None)
    for compactor in (strategy, full):
        compactor._superseded = _on()._superseded
        compactor.tool_results.trigger_fraction = 0.0001
    work: Counter[str] = Counter()
    _counting(monkeypatch, strategy.tool_results, "_resume_record_phase", work)
    host, reference = _Rebuilding(handed), _Rebuilding(copy.deepcopy(handed))
    for call in range(1, 8):
        work.clear()
        actual, expected = host.hand(), reference.hand()
        assert await _compact(strategy, actual) == await _compact(full, expected)
        assert [m.to_dict() for m in actual] == [m.to_dict() for m in expected]
        assert included_token_count(actual) == included_token_count(expected)
        assert strategy.session_state() == full.session_state()
        if call in (3, 4, 7):
            assert work["_resume_record_phase"] == 1
        if call == 5:
            assert strategy.resource_results_shortened == 1
            assert work["_resume_record_phase"] == 0
        for loop in (host, reference):
            loop.answered(call)
            if call in (2, 4):
                loop.store[-1], loop.carried_in[0] = (
                    _file_read("read-file") if call == 2 else _write("write-file")
                )


@pytest.mark.parametrize(
    "change",
    [
        "none",
        "resources",
        "save",
        "wait",
        "bounded",
        "record",
        "source",
        "preserved",
        "reused-call",
        "new-turn",
        "trigger",
    ],
)
async def test_stored_round_replays_the_same_history_and_decisions(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    transcript = _transcript(16, 50, 80)
    budget = _budget(transcript, 0.6)
    strategy = _strategy(_Summarizer(), budget=budget, policy="shed")
    full = _strategy(_Summarizer(), budget=budget, policy="shed")
    if change == "resources":
        for compactor in (strategy, full):
            compactor._superseded = _on()._superseded
    host = _Rebuilding(transcript)
    if change == "bounded":
        user = strategy.user_turns
        limit = user.max_summary_input_tokens
        for call in range(1, _CALLS + 1):
            if strategy._record_order and not user._replacements:
                user.max_summary_input_tokens = (
                    summary_input_tokens(user.prompt, "", tokenizer=TOKENIZER) + 90
                )
            await _compact(strategy, host.hand())
            host.answered(call)
            if user._replacements:
                user.max_summary_input_tokens = limit
                strategy.user_trigger_fraction = 1.0
        (replacement,) = user._replacements.values()
        assert len(replacement.tail) > user.keep_tail_user_turns
        strategy.user_trigger_fraction = full.user_trigger_fraction
    else:
        await _run(host, strategy)
    actual = host.hand()
    if change == "record":
        next(m for m in actual if m.message_id == "rec2_res").contents[0].result = "changed"
    elif change == "source":
        actual[2].contents[0].text = "A different question."
    elif change == "preserved":
        actual[2].additional_properties["_preserved"] = True
    elif change == "reused-call":
        actual[-2:] = _answer(2)
    elif change == "new-turn":
        actual.append(Message("user", ["Continue."], message_id="next"))

    expected = copy.deepcopy(actual)
    if change == "trigger":
        strategy.tool_results.trigger_fraction = full.tool_results.trigger_fraction = 0.99
    if change == "wait":
        strategy._wait_since = 1
    full.restore_session_state(strategy.session_state())
    phase: list[Counter[str]] = []
    replay_counts = [compactor.user_summaries_replayed for compactor in (strategy, full)]
    for compactor in (strategy, full):
        counts: Counter[str] = Counter()
        _counting(monkeypatch, compactor, "_holds_for_record", counts)
        _counting(monkeypatch, compactor.user_turns, "compact_against", counts)
        phase.append(counts)
    work: Counter[str] = Counter()
    _counting(monkeypatch, strategy, "_enter_pass", work)
    _counting(monkeypatch, strategy, "_replay_record_candidates", work)
    bound = "previous" if change == "save" else None
    assert await strategy.compact_stored(actual, bound=bound) == await full.compact_stored(
        expected, bound=bound
    )
    assert [m.to_dict() for m in actual] == [m.to_dict() for m in expected]
    assert included_token_count(actual) == included_token_count(expected)
    assert strategy.session_state() == full.session_state()
    assert phase[0] == phase[1]
    if change == "save":
        saved = strategy.take_saved_view()
        assert saved is not None and saved == full.take_saved_view()
    if change in {"none", "save", "resources", "wait", "bounded"}:
        assert not work
        assert strategy.user_summaries_replayed - replay_counts[0] == (
            full.user_summaries_replayed - replay_counts[1]
        )
    else:
        assert work["_enter_pass"] == 1


@pytest.mark.parametrize("edited", [False, True])
async def test_stored_merges_share_a_view_only_for_matching_windows(
    monkeypatch: pytest.MonkeyPatch, edited: bool
) -> None:
    transcript = _transcript(40, 90, 120)
    budget = _budget(transcript, 0.6)
    strategy = _strategy(_Summarizer(), budget=budget, policy="shed")
    host = _Rebuilding(transcript)
    await _run(host, strategy, calls=4)
    actual = host.hand()
    if edited:
        result = next(m for m in actual if m.message_id == "rec12_res")
        result.contents[0].result = "Changed by the host."
    expected = copy.deepcopy(actual)
    full = _strategy(_Summarizer(), budget=budget, policy="shed")
    full.restore_session_state(strategy.session_state())
    monkeypatch.setattr(full, "_replay_independent_merges", lambda *_: 0)
    batched: Counter[str] = Counter()
    sequential: Counter[str] = Counter()
    _counting(monkeypatch, strategy, "_record_replay_view", batched)
    _counting(monkeypatch, full, "_record_replay_view", sequential)
    assert await strategy.compact_stored(actual) == await full.compact_stored(expected)
    assert [m.to_dict() for m in actual] == [m.to_dict() for m in expected]
    assert included_token_count(actual) == included_token_count(expected)
    assert strategy.session_state() == full.session_state()
    if not edited:
        assert batched["_record_replay_view"] < sequential["_record_replay_view"] // 2
        # A merge put back as one of a batch is counted as one matched alone is.
        matched = strategy._walk_counts[WalkCount.MATCHED]
        assert matched == full._walk_counts[WalkCount.MATCHED] > 1


async def test_stored_merges_put_back_as_a_batch_are_each_given_a_window_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An edit kept before window keys existed gets one whichever way a replay finds it."""
    transcript = _transcript(40, 90, 120)
    budget = _budget(transcript, 0.6)
    strategy = _strategy(_Summarizer(), budget=budget, policy="shed")
    host = _Rebuilding(transcript)
    await _run(host, strategy, calls=4)
    actual = host.hand()
    expected = copy.deepcopy(actual)
    state = copy.deepcopy(strategy.session_state())
    kept = state[RECORD_JOURNAL].pop(JOURNAL_WINDOWS)
    assert None not in kept
    batched = _strategy(_Summarizer(), budget=budget, policy="shed")
    batched.restore_session_state(copy.deepcopy(state))
    single = _strategy(_Summarizer(), budget=budget, policy="shed")
    single.restore_session_state(state)
    monkeypatch.setattr(single, "_replay_independent_merges", lambda *_: 0)
    assert await batched.compact_stored(actual) == await single.compact_stored(expected)
    assert batched._walk_counts[WalkCount.MATCHED] > 1
    windows = batched.session_state()[RECORD_JOURNAL][JOURNAL_WINDOWS]
    assert windows == single.session_state()[RECORD_JOURNAL][JOURNAL_WINDOWS]
    assert sum(window is not None for window in windows) > 2


@pytest.mark.parametrize(
    "change",
    [
        "new-record",
        "reused-call",
        "edited-result",
        "raw-added",
        "raw-removed",
        "budget",
        "saved-edit",
        "trigger",
        "new-turn",
    ],
)
async def test_settled_tool_round_rechecks_changed_inputs(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    strategy, _, _, handed = await _applied(9, 4)
    full = _strategy(_Summarizer(), budget=strategy.max_input_tokens, cap=None)
    full.restore_session_state(strategy.session_state())
    monkeypatch.setattr(full, "_settled_tools", lambda *_: None)
    work: Counter[str] = Counter()
    _counting(monkeypatch, strategy.tool_results, "_resume_record_phase", work)
    outcomes: list[Any] = []
    for compactor in (strategy, full):
        loop = _Rebuilding(copy.deepcopy(handed))
        for call in (1, 2, 3):
            await _compact(compactor, loop.hand())
            loop.answered(call)
            if change == "raw-removed":
                loop.carried_in[0].contents[0].raw_representation = {}
        if change == "new-record":
            loop.store[-1], loop.carried_in[0] = _record_pair(999)
        elif change == "reused-call":
            loop.store[-1].contents[0].call_id = loop.carried_in[0].contents[0].call_id = "run1"
        elif change == "edited-result":
            loop.store[-2].contents[0].result = "edited in place"
        elif change in {"raw-added", "raw-removed"}:
            loop.store[-2].contents[0].raw_representation = {} if change == "raw-added" else None
        elif change == "budget":
            compactor.max_input_tokens = 256
        elif change == "trigger":
            compactor.tool_results.trigger_fraction = 0.0001
        elif change == "new-turn":
            loop.carried_in.append(Message("user", ["Compare the results."]))
        else:
            compactor._shed_ids.add(loop.store[-1].message_id or "newly-shed")
        messages = loop.hand()
        sent = await _compact(compactor, messages)
        outcomes.append((sent, included_token_count(messages), compactor.session_state()))
    assert outcomes[0] == outcomes[1]
    assert work["_resume_record_phase"] == 1


def _own(message: Message) -> dict[str, Any]:
    """Return what a message holds for itself: a loaded copy shares only its group annotation."""
    properties = message.additional_properties
    return copy.deepcopy(
        {key: properties[key] for key in properties if key != GROUP_ANNOTATION_KEY}
    )


def _half_excluded(messages: list[Message]) -> list[str]:
    """Return the calls whose call and result do not share one exclusion."""
    calls: dict[str, bool] = {}
    results: dict[str, bool] = {}
    for message in messages:
        excluded = bool(message.additional_properties.get(EXCLUDED_KEY))
        for content in message.contents:
            if content.type == "function_call":
                calls[str(content.call_id)] = excluded
            elif content.type == "function_result":
                results[str(content.call_id)] = excluded
    return [call for call in calls.keys() & results.keys() if calls[call] != results[call]]


async def test_each_carried_pass_says_why_it_did_not_reuse_its_settled_rounds(
    caplog: pytest.LogCaptureFixture,
) -> None:
    strategy, _, _, handed = await _applied(9, 4)
    host = _Rebuilding(handed)
    notes: list[str] = []
    for call in range(1, 6):
        if call == 4:
            strategy.tool_results.keep_head_groups += 1
        caplog.clear()
        with caplog.at_level(logging.INFO, logger="maf_compaction._composed"):
            await _compact(strategy, host.hand())
        (line,) = [r.getMessage() for r in caplog.records if "Compaction pass:" in r.getMessage()]
        _, note, rest = line.partition("; settled rounds")
        notes.append(note + rest.partition("; seconds:")[0])
        host.answered(call)

    assert notes == [
        "",
        "; settled rounds not reused: the pass before rebuilt the list",
        "; settled rounds reused",
        "; settled rounds not reused: the decisions or settings moved (keep_head_groups)",
        "; settled rounds reused",
    ]


async def test_a_carried_pass_names_the_part_of_the_pass_before_that_changed_the_list(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    strategy, _, _, handed = await _applied(9, 4)
    host = _Rebuilding(handed)
    original = strategy._last_resort

    async def chained(*args: Any, **kwargs: Any) -> bool:
        await original(*args, **kwargs)
        return True

    notes: list[str] = []
    for call in range(1, 6):
        monkeypatch.setattr(strategy, "_last_resort", chained if call == 3 else original)
        caplog.clear()
        with caplog.at_level(logging.INFO, logger="maf_compaction._composed"):
            await _compact(strategy, host.hand())
        (line,) = [r.getMessage() for r in caplog.records if "Compaction pass:" in r.getMessage()]
        _, note, rest = line.partition("; settled rounds")
        notes.append(note + rest.partition("; seconds:")[0])
        host.answered(call)

    assert notes[3] == "; settled rounds not reused: the pass before changed the list (chain)"
    assert notes[2] == notes[4] == "; settled rounds reused"


async def test_a_carried_pass_names_why_a_round_is_not_one_plain_tool_call(
    caplog: pytest.LogCaptureFixture,
) -> None:
    strategy, _, _, handed = await _applied(9, 4)
    host = _Rebuilding(handed)
    notes: list[str] = []
    for call in range(1, 6):
        caplog.clear()
        with caplog.at_level(logging.INFO, logger="maf_compaction._composed"):
            await _compact(strategy, host.hand())
        (line,) = [r.getMessage() for r in caplog.records if "Compaction pass:" in r.getMessage()]
        _, note, rest = line.partition("; settled rounds")
        notes.append(note + rest.partition("; seconds:")[0])
        host.answered(call)
        if call == 3:
            host.carried_in[-1].additional_properties["host_label"] = "kept"

    refused = f"; settled rounds not reused: {SettledDecline.HOST_PROPERTIES.value}"
    assert notes[2] == "; settled rounds reused"
    assert notes[3] == f"{refused} (added round, property host_label)"
    assert notes[4] == f"{refused} (last round of the pass before, property host_label)"


def _plain_round(**changes: Any) -> tuple[Message, Message]:
    call = Message(
        "assistant",
        [
            Content.from_function_call(
                call_id="c1", name=changes.get("name", "read"), arguments="{}"
            )
        ],
    )
    result = Message(
        "tool",
        [Content.from_function_result(call_id=changes.get("answers", "c1"), result="ok")],
    )
    return call, result


def _two_calls() -> tuple[Message, Message]:
    """Return a round of two calls whose results come back in the other order."""
    call, result = _plain_round()
    call.contents.append(Content.from_function_call(call_id="c2", name="read", arguments="{}"))
    result.contents.insert(0, Content.from_function_result(call_id="c2", result="fine"))
    return call, result


def _one_of_two_answered() -> tuple[Message, Message]:
    call, result = _two_calls()
    del result.contents[0]
    return call, result


def _one_answered_twice() -> tuple[Message, Message]:
    call, result = _two_calls()
    result.contents[0].call_id = "c1"
    return call, result


def _two_calls_under_one_id() -> tuple[Message, Message]:
    call, result = _two_calls()
    call.contents[1].call_id = result.contents[0].call_id = "c1"
    return call, result


def _answered_from_outside() -> tuple[Message, Message]:
    call, result = _two_calls()
    result.contents.append(Content.from_function_result(call_id="c0", result="late"))
    return call, result


def _two_calls_one_recall() -> tuple[Message, Message]:
    call, result = _two_calls()
    call.contents[1].name = RECALL_TOOL_NAME
    return call, result


def _two_calls_one_record() -> tuple[Message, Message]:
    call, result = _two_calls_one_recall()
    result.contents[0].result = f"{RECORD_MARKER} kept"
    return call, result


def _two_calls_one_hosted() -> tuple[Message, Message]:
    call, result = _two_calls()
    call.contents[1].hosted = True
    return call, result


def _two_calls_one_rich() -> tuple[Message, Message]:
    call, result = _two_calls()
    result.contents[0].items = [Content.from_text("Another text.")]
    return call, result


def _no_result() -> tuple[Message, Message]:
    call, _ = _plain_round()
    return call, Message("tool", [])


def _text_only() -> tuple[Message, Message]:
    _, result = _plain_round()
    return Message("assistant", ["No call."]), result


def _labelled() -> tuple[Message, Message]:
    call, result = _plain_round()
    result.additional_properties["host_label"] = "kept"
    return call, result


def _excluded() -> tuple[Message, Message]:
    call, result = _plain_round()
    call.additional_properties[EXCLUDED_KEY] = True
    return call, result


def _rich() -> tuple[Message, Message]:
    call, result = _plain_round()
    result.contents[0].items = [Content.from_text("Another text.")]
    return call, result


def _record() -> tuple[Message, Message]:
    call, _ = _plain_round(name=RECALL_TOOL_NAME)
    result = Message(
        "tool", [Content.from_function_result(call_id="c1", result=f"{RECORD_MARKER} kept")]
    )
    return call, result


def _hosted() -> tuple[Message, Message]:
    call, result = _plain_round()
    call.contents[0].hosted = True
    return call, result


def _informational() -> tuple[Message, Message]:
    call, result = _plain_round()
    call.contents[0].informational_only = True
    return call, result


def _not_a_pair() -> tuple[Message, Message]:
    call, _ = _plain_round()
    return call, Message("assistant", ["Answer."])


@pytest.mark.parametrize(
    ("build", "reason"),
    [
        (_not_a_pair, SettledDecline.NOT_A_PAIR),
        (_labelled, SettledDecline.HOST_PROPERTIES),
        (_excluded, SettledDecline.EXCLUDED_OR_SUMMARY),
        (_no_result, SettledDecline.NOT_A_PAIR),
        (_one_of_two_answered, SettledDecline.UNANSWERED),
        (_one_answered_twice, SettledDecline.UNANSWERED),
        (_two_calls_under_one_id, SettledDecline.UNANSWERED),
        (_answered_from_outside, SettledDecline.UNANSWERED),
        (_two_calls_one_recall, SettledDecline.RECALL_CALL),
        (_two_calls_one_record, SettledDecline.RECORD_CALL),
        (_two_calls_one_hosted, SettledDecline.HOSTED_CALL),
        (_two_calls_one_rich, SettledDecline.RICH_RESULT),
        (_text_only, SettledDecline.CALL_CONTENT),
        (_record, SettledDecline.RECORD_CALL),
        (lambda: _plain_round(name=RECALL_TOOL_NAME), SettledDecline.RECALL_CALL),
        (_hosted, SettledDecline.HOSTED_CALL),
        (_informational, SettledDecline.INFORMATIONAL_CALL),
        (_rich, SettledDecline.RICH_RESULT),
        (lambda: _plain_round(answers="c9"), SettledDecline.UNANSWERED),
    ],
)
def test_each_way_a_round_is_not_plain_calls_has_its_own_reason(
    build: Any, reason: SettledDecline
) -> None:
    assert _ordinary_call_ids(*build()) is reason
    assert reason in ROUND_SHAPES


def test_a_round_held_as_unrecorded_is_plain_only_after_a_pass_over_the_budget() -> None:
    call, result = _plain_round()
    for message in (call, result):
        set_preserved(message, preserved=True, reason=PRESERVE_REASON_UNRECORDED)
    assert _ordinary_call_ids(call, result) is SettledDecline.HOST_PROPERTIES
    assert _ordinary_call_ids(call, result, held=True) == ("c1",)
    result.additional_properties[PRESERVE_REASON_KEY] = "host"
    assert _ordinary_call_ids(call, result, held=True) is SettledDecline.HOST_PROPERTIES


def test_a_plain_round_still_gives_its_call_ids() -> None:
    assert _ordinary_call_ids(*_plain_round()) == ("c1",)
    assert _ordinary_call_ids(*_two_calls()) == ("c1", "c2")
    assert round_properties(*_labelled()) == ("host_label",)


def test_the_parts_that_changed_the_list_are_named_in_pass_order() -> None:
    stages = [stage.value for stage in PassStage]
    # Notices, summaries and background answers are put back inside another stage.
    named = [
        edit.value
        for edit in ListEdit
        if edit not in {ListEdit.REFETCHABLE, ListEdit.USER_SUMMARIES, ListEdit.BACKGROUND}
    ]
    assert named == [stage for stage in stages if stage in named]
    # Notices are written after the replay and before the superseded stage.
    order = list(ListEdit)
    assert order.index(ListEdit.REPLAY) < order.index(ListEdit.REFETCHABLE)
    assert order.index(ListEdit.REFETCHABLE) < order.index(ListEdit.SUPERSEDED)
    # Summaries are put back after the record phase, at the start of the user-turn phase.
    assert order.index(ListEdit.RECORDS) < order.index(ListEdit.USER_SUMMARIES)
    assert order.index(ListEdit.USER_SUMMARIES) < order.index(ListEdit.USER_TURNS)
    # Ready background answers are applied at the start of the chain stage.
    assert order.index(ListEdit.USER_TURNS) < order.index(ListEdit.BACKGROUND)
    assert order.index(ListEdit.BACKGROUND) < order.index(ListEdit.CHAIN)


@pytest.mark.parametrize(("shape", "share"), _SHAPES)
async def test_a_resumed_pass_writes_on_no_stored_message(
    shape: tuple[int, int, int], share: float
) -> None:
    """A flag reaches the store on a message the call carried in, and never on half a pair."""
    strategy = _strategy(_Summarizer(), budget=_budget(_transcript(*shape), share), policy="shed")
    host = _Rebuilding(_transcript(*shape))

    for call in range(1, _CALLS + 1):
        stored = [(message, _own(message)) for message in host.store]
        await _compact(strategy, host.hand())
        host.answered(call)

        changed = [message.message_id for message, own in stored if _own(message) != own]
        assert not changed, f"call {call} changed stored messages {changed}"
        marked = [m.message_id for m in host.store if _ATTRIBUTION in m.additional_properties]
        assert not marked, f"call {call} left the framework's mark on stored {marked}"
        assert not _half_excluded(host.store), f"call {call} stored half a pair excluded"


@pytest.mark.parametrize(("shape", "share"), _SHAPES)
async def test_a_resumed_list_carries_the_marks_this_call_was_handed(
    shape: tuple[int, int, int], share: float
) -> None:
    """The framework's mark says where a flag lasts, so a kept message takes this call's."""
    strategy = _strategy(_Summarizer(), budget=_budget(_transcript(*shape), share), policy="shed")
    host = _Rebuilding(_transcript(*shape))

    for call in range(1, _CALLS + 1):
        stored = {id(message.contents) for message in host.store}
        handed = host.hand()
        await _compact(strategy, handed)
        host.answered(call)

        wrong = [
            message.message_id
            for message in handed
            if (_ATTRIBUTION in message.additional_properties) != (id(message.contents) in stored)
        ]
        assert not wrong, f"call {call} left another call's mark on {wrong}"


def _counted(message: Message, count: int | None) -> Message:
    annotation = message.additional_properties.setdefault(GROUP_ANNOTATION_KEY, {})
    if count is None:
        annotation.pop(GROUP_TOKEN_COUNT_KEY, None)
    else:
        annotation[GROUP_TOKEN_COUNT_KEY] = count
    return message


@pytest.mark.parametrize("dropped", [True, False])
def test_a_kept_message_is_counted_again_only_when_the_host_dropped_its_count(
    dropped: bool,
) -> None:
    """A message the pass changed stays in the list, with the count taken before a rewrite."""
    stored = _counted(Message("tool", ["a long result"], message_id="result"), 40)
    handed = Handed.take([stored])
    kept = copy.copy(stored)
    kept.additional_properties = {
        EXCLUDED_KEY: True,
        GROUP_ANNOTATION_KEY: {GROUP_TOKEN_COUNT_KEY: 40},
    }
    view = CarriedView(handed, [kept])
    loaded = copy.copy(stored)
    loaded.additional_properties = {GROUP_ANNOTATION_KEY: {}}
    _counted(loaded, None if dropped else 40)
    messages = [loaded]

    resumed = view.resume(messages, Handed.take(messages))

    assert resumed is not None and resumed.restored
    assert messages == [kept]
    count = kept.additional_properties[GROUP_ANNOTATION_KEY].get(GROUP_TOKEN_COUNT_KEY)
    assert count == (None if dropped else 40)


@pytest.mark.parametrize("linked", [True, False])
def test_a_kept_message_gives_way_only_to_one_carrying_its_links(linked: bool) -> None:
    """A link a pass wrote on its own copy is lost if the handed message takes its place."""
    stored = Message("user", ["an earlier turn"], message_id="turn")
    handed = Handed.take([stored])
    kept = copy.copy(stored)
    kept.additional_properties = {
        GROUP_ANNOTATION_KEY: {SUMMARIZED_BY_SUMMARY_ID_KEY: "user_summary_0"}
    }
    view = CarriedView(handed, [kept])
    loaded = copy.copy(stored)
    loaded.additional_properties = {
        GROUP_ANNOTATION_KEY: {SUMMARIZED_BY_SUMMARY_ID_KEY: "user_summary_0"} if linked else {}
    }
    messages = [loaded]

    resumed = view.resume(messages, Handed.take(messages))

    assert resumed is not None and resumed.restored and not resumed.changed
    assert messages[0] is (loaded if linked else kept)


def test_a_flag_written_out_as_false_is_no_change() -> None:
    """A pass writes an included message's flag out, and the store may hold it without one."""
    stored = Message("user", ["a turn"], message_id="turn")
    kept = copy.copy(stored)
    kept.additional_properties = {EXCLUDED_KEY: False}
    view = CarriedView(Handed.take([stored]), [kept])
    loaded = copy.copy(stored)
    loaded.additional_properties = {}
    messages = [loaded]

    resumed = view.resume(messages, Handed.take(messages))

    assert resumed is not None and resumed.restored and not resumed.changed
    assert messages[0] is loaded


def test_a_kept_message_keeps_standing_for_one_handed_under_new_lists() -> None:
    """A host that rebuilds a message on every load still has its dropped count honoured."""
    stored = Message("tool", ["a long result"], message_id="result")
    kept = copy.copy(stored)
    kept.additional_properties = {EXCLUDED_KEY: True}
    view = CarriedView(Handed.take([stored]), [kept])
    for _ in (1, 2):
        _counted(kept, 40)
        loaded = Message("tool", ["a long result"], message_id="result")
        messages = [loaded]
        current = Handed.take(messages)

        assert view.resume(messages, current) is not None

        assert messages == [kept]
        assert GROUP_TOKEN_COUNT_KEY not in kept.additional_properties[GROUP_ANNOTATION_KEY]
        view = CarriedView(current, messages)


def _rewrite(contents: list[Content], edit: str) -> None:
    if edit == "an-item-replaced":
        contents[0] = Content.from_text("an edited turn")
    elif edit == "an-item-added":
        contents.append(Content.from_text("and more"))
    elif edit == "an-item-removed":
        contents.clear()
    else:
        contents[0].text = "an edited turn"


@pytest.mark.parametrize("edit", ["an-item-replaced", "an-item-added", "an-item-removed"])
def test_a_stored_list_edited_in_place_gets_a_full_pass(edit: str) -> None:
    """The list is the same object, so only the items it held when handed show the edit."""
    stored = Message("user", ["an earlier turn"], message_id="turn")
    kept = copy.copy(stored)
    kept.additional_properties = {EXCLUDED_KEY: True}
    view = CarriedView(Handed.take([stored]), [kept])
    _rewrite(stored.contents, edit)
    loaded = copy.copy(stored)
    loaded.additional_properties = {}
    messages = [loaded]

    assert view.resume(messages, Handed.take(messages)) is None

    assert messages == [loaded]


@pytest.mark.parametrize("edit", ["an-item-replaced", "an-item-rewritten"])
def test_a_message_reloaded_under_a_new_list_and_then_edited_gets_a_full_pass(edit: str) -> None:
    """A kept copy still holding the first list must not stand for the edited message."""
    stored = Message("user", ["an earlier turn"], message_id="turn")
    kept = copy.copy(stored)
    kept.additional_properties = {
        GROUP_ANNOTATION_KEY: {SUMMARIZED_BY_SUMMARY_ID_KEY: "user_summary_0"}
    }
    view = CarriedView(Handed.take([stored]), [kept])
    reloaded = Message("user", ["an earlier turn"], message_id="turn")
    messages = [reloaded]
    current = Handed.take(messages)
    assert view.resume(messages, current) is not None
    assert messages == [kept]
    view = CarriedView(current, messages)
    _rewrite(reloaded.contents, edit)
    edited = copy.copy(reloaded)
    edited.additional_properties = {}
    messages = [edited]

    assert view.resume(messages, Handed.take(messages)) is None

    assert messages == [edited] and edited.text == "an edited turn"


def test_an_item_rewritten_in_place_is_sent_as_rewritten() -> None:
    """Nothing tells a rewritten content object from itself; the kept copy shares it."""
    stored = Message("user", ["an earlier turn"], message_id="turn")
    kept = copy.copy(stored)
    kept.additional_properties = {EXCLUDED_KEY: True}
    view = CarriedView(Handed.take([stored]), [kept])
    _rewrite(stored.contents, "an-item-rewritten")
    loaded = copy.copy(stored)
    loaded.additional_properties = {}
    messages = [loaded]

    assert view.resume(messages, Handed.take(messages)) is not None

    assert messages == [kept] and kept.text == "an edited turn"


async def test_a_lost_list_costs_one_pass_and_no_pair() -> None:
    """Without the kept list a pass puts its decisions back, and no call is sent a half pair."""
    transcript = _transcript(14, 10, 6)
    strategy = _strategy(_Summarizer(), budget=_budget(transcript, 0.33), policy="shed")
    host = _Rebuilding(transcript)
    resumed: list[bool] = []

    for call in range(1, _CALLS + 1):
        if call == 5:
            strategy.forget_carried_view()
        before = strategy.calls_resumed
        handed = host.hand()
        await _compact(strategy, handed)
        host.answered(call)

        resumed.append(strategy.calls_resumed > before)
        sent = project_included_messages(handed)
        called = {c.call_id for m in sent for c in m.contents if c.type == "function_call"}
        answered = {c.call_id for m in sent for c in m.contents if c.type == "function_result"}
        assert called == answered, f"call {call} sent a call or a result alone"
    assert resumed == [False, True, True, True, False, True, True, True]


def _depart(host: _Rebuilding, departure: str) -> None:
    if departure == "dropped":
        del host.store[30]
    elif departure == "truncated":
        del host.store[-2:]
        host.carried_in = [Message("user", ["Start again from there."], message_id="again")]
    elif departure == "cut-short":
        del host.store[-2:]
        host.carried_in = []
    elif departure == "reordered":
        host.store[1], host.store[-2] = host.store[-2], host.store[1]
    elif departure == "another-conversation":
        host.store = copy.deepcopy(host.store)
        other = next(m for m in host.store if m.message_id == "question3")
        other.contents = [Content.from_text("A question nobody asked here.")]
    else:
        held = next(m for m in host.store if m.message_id == "question3")
        held.additional_properties[EXCLUDED_KEY] = True
        held.additional_properties[EXCLUDE_REASON_KEY] = _HOST_REASON


@pytest.mark.parametrize(
    "departure",
    ["dropped", "truncated", "cut-short", "reordered", "another-conversation", "host-hold"],
)
async def test_a_list_that_does_not_continue_the_last_one_is_compacted_afresh(
    monkeypatch: pytest.MonkeyPatch, departure: str
) -> None:
    """Anything but the same stored messages, in order and unchanged, gets today's pass."""
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    strategy = _strategy(_Summarizer(), budget=budget, policy="shed")
    host = _Rebuilding(transcript)
    for call in (1, 2):
        await _compact(strategy, host.hand())
        host.answered(call)
    assert strategy.calls_resumed == 1
    _depart(host, departure)
    handed = host.hand()

    sent = await _compact(strategy, handed)

    assert strategy.calls_resumed == 1
    with monkeypatch.context() as patch:
        _without_carrying(patch)
        control = _strategy(_Summarizer(), budget=budget, policy="shed")
        rebuilt = _Rebuilding(_transcript(14, 10, 6))
        for call in (1, 2):
            await _compact(control, rebuilt.hand())
            rebuilt.answered(call)
        _depart(rebuilt, departure)
        assert sent == await _compact(control, rebuilt.hand())
    if departure == "host-hold":
        standing = next(m for m in handed if m.message_id == "question3")
        assert standing.additional_properties[EXCLUDE_REASON_KEY] == _HOST_REASON


class _Reloading(_Rebuilding):
    """A host whose loads rebuild stored messages, under new lists or as new objects."""

    def __init__(self, transcript: list[Message], rebuilt: str) -> None:
        super().__init__(transcript)
        self.rebuilt = rebuilt

    def hand(self) -> list[Message]:
        handed = super().hand()
        for message in handed[: len(self.store)]:
            if self.rebuilt == "same-items":
                message.contents = list(message.contents)
            else:
                message.contents = copy.deepcopy(message.contents)
        return handed


@pytest.mark.parametrize("rebuilt", ["same-items", "equal-items"])
@pytest.mark.parametrize(("shape", "share"), _SHAPES[:2])
async def test_a_stored_message_handed_under_new_contents_still_resumes(
    monkeypatch: pytest.MonkeyPatch, shape: tuple[int, int, int], share: float, rebuilt: str
) -> None:
    """The framework rebuilds a message that mixes a resolved approval with other content.

    It does so on every load, under a new list of the same items; a host that deserializes its
    store hands equal items instead.
    """
    budget = _budget(_transcript(*shape), share)
    kept = await _run(
        _Keeping(_transcript(*shape)), _strategy(_Summarizer(), budget=budget, policy="shed")
    )
    strategy = _strategy(_Summarizer(), budget=budget, policy="shed")
    calls: Counter[str] = Counter()
    _counting(monkeypatch, _Composed, "_record_replay_view", calls)

    sent = await _run(_Reloading(_transcript(*shape), rebuilt), strategy)

    assert sent == kept
    assert strategy.calls_resumed == _CALLS - 1
    assert not calls


async def test_the_call_after_a_recall_prompt_resumes() -> None:
    """The prompt a forced record call ends with is handed once, so it is no stored message."""
    transcript = _transcript(14, 10, 6)
    strategy = _strategy(_Summarizer(), budget=_budget(transcript, 0.6), policy="shed")
    host = _Rebuilding(transcript)
    for call in (1, 2):
        await _compact(strategy, host.hand())
        host.answered(call)
    handed = host.hand()
    prompt = Message("user", ["Write the record."], additional_properties={RECALL_PROMPT_KEY: True})
    handed.append(prompt)
    await _compact(strategy, handed)
    assert handed[-1] is prompt
    host.answered(3)
    before = strategy.calls_resumed
    handed = host.hand()

    await _compact(strategy, handed)

    assert strategy.calls_resumed == before + 1
    assert prompt not in handed


async def test_a_list_compacted_twice_still_resumes_on_the_next_call() -> None:
    """Handed back as the pass left it, a list holds records no rebuilt list will."""
    transcript = _transcript(14, 10, 6)
    strategy = _strategy(_Summarizer(), budget=_budget(transcript, 0.6), policy="shed")
    host = _Rebuilding(transcript)
    for call in (1, 2):
        await _compact(strategy, host.hand())
        host.answered(call)
    handed = host.hand()
    first = await _compact(strategy, handed)
    assert await _compact(strategy, handed) == first
    host.answered(3)
    before = strategy.calls_resumed

    await _compact(strategy, host.hand())

    assert strategy.calls_resumed == before + 1


async def test_a_message_handed_again_as_new_input_is_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    """A host may hand one object as a later input too, and it is a new message all the same."""
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)

    async def second_call(strategy: _Composed, messages: list[Message]) -> list[Any]:
        host = _Rebuilding(messages)
        await _compact(strategy, host.hand())
        again = messages[-1]
        host.store = [*host.store, *host.carried_in, Message("assistant", ["Here it is."])]
        host.carried_in = [again]
        return await _compact(strategy, host.hand())

    strategy = _strategy(_Summarizer(), budget=budget, policy="shed")
    sent = await second_call(strategy, transcript)

    assert sent[-1][0] == "user"
    assert strategy.calls_resumed == 1
    _without_carrying(monkeypatch)
    control = _strategy(_Summarizer(), budget=budget, policy="shed")
    assert sent == await second_call(control, _transcript(14, 10, 6))


async def test_ids_stay_unique_and_each_group_keeps_one_note() -> None:
    """A positional id handed for this call cannot take one the kept list already uses."""
    transcript = _transcript(14, 10, 6)
    strategy = _strategy(_Summarizer(), budget=_budget(transcript, 0.33), policy="shed")
    host = _Rebuilding(transcript)
    most = 0

    for call in range(1, _CALLS + 1):
        handed = host.hand()
        await _compact(strategy, handed)
        host.answered(call)

        ids = [message.message_id for message in handed]
        assert all(ids) and len(ids) == len(set(ids)), f"call {call} repeated an id"
        noted = Counter(
            group
            for message in handed
            if _is_marker(message)
            for group in message.additional_properties[GROUP_ANNOTATION_KEY][
                SUMMARY_OF_GROUP_IDS_KEY
            ]
        )
        most = max(most, len(noted))
        assert not [group for group, count in noted.items() if count > 1], f"call {call}"
    assert most, "the shape sheds, so there were notes to count"
    assert strategy.calls_resumed == _CALLS - 1


async def test_a_count_the_host_dropped_is_taken_again() -> None:
    """A host that rewrites a result and drops its count is counted at the new size."""
    transcript = _transcript(8, 0, 6)
    strategy = _strategy(_Summarizer(), budget=_budget(transcript, 0.9), policy="shed")
    host = _Rebuilding(transcript)
    for call in (1, 2):
        await _compact(strategy, host.hand())
        host.answered(call)
    result = next(m for m in host.store if m.message_id == "r103")
    result.contents[0].result = "code=CODE-0103"
    handed = host.hand()
    for message in handed:
        annotation = message.additional_properties.get(GROUP_ANNOTATION_KEY)
        if isinstance(annotation, dict):
            annotation.pop(GROUP_TOKEN_COUNT_KEY, None)

    await _compact(strategy, handed)

    assert strategy.calls_resumed == 2
    counted = included_token_count(handed)
    assert counted == _size(handed)


async def test_a_refused_budget_still_carries_the_list(monkeypatch: pytest.MonkeyPatch) -> None:
    """The closing budget check refuses a list every phase has worked on, and it is kept."""
    transcript = _transcript(14, 10, 6)
    strategy = _strategy(_Summarizer(), budget=120, policy="shed")
    host = _Rebuilding(transcript)
    calls: Counter[str] = Counter()
    _counting(monkeypatch, _Composed, "_record_replay_view", calls)

    for call in (1, 2, 3):
        calls.clear()
        with pytest.raises(CompactionBudgetExceeded):
            await strategy.compact_before(host.hand(), options={})
        host.answered(call)
        if call > 1:
            assert not calls

    assert strategy.calls_resumed == 2


@pytest.mark.parametrize("error", [RuntimeError("down"), CompactionBudgetExceeded(2, 1)])
async def test_a_pass_that_fails_carries_nothing(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    """Only the closing budget check refuses a finished list; a phase that raises has not."""
    transcript = _transcript(14, 10, 6)
    strategy = _strategy(_Summarizer(), budget=_budget(transcript, 0.33), policy="shed")
    host = _Rebuilding(transcript)
    await _compact(strategy, host.hand())
    host.answered(1)
    assert strategy.carries_view

    async def fail(*args: Any, **kwargs: Any) -> bool:
        raise error

    with monkeypatch.context() as patch:
        patch.setattr(_Composed, "_last_resort", fail)
        with pytest.raises(type(error)):
            await strategy.compact_before(host.hand(), options={})

    assert not strategy.carries_view
    before = strategy.calls_resumed
    await _compact(strategy, host.hand())
    assert strategy.calls_resumed == before


async def test_below_every_trigger_nothing_is_kept_or_reported() -> None:
    transcript = _transcript(2, 1, 1)
    strategy = _strategy(_Summarizer(), budget=10 * _size(copy.deepcopy(transcript)), policy="shed")
    strategy.tool_results.trigger_fraction = 0.9
    strategy.user_trigger_fraction = 0.9
    host = _Rebuilding(transcript)

    for call in (1, 2, 3):
        handed = host.hand()
        assert not await strategy.compact_before(handed, options={})
        assert not strategy.carries_view
        host.answered(call)
    assert strategy.calls_resumed == 0


async def test_a_resumed_list_is_reported_as_changed() -> None:
    """The framework annotates and logs only what a strategy says it changed."""
    transcript = _transcript(14, 10, 6)
    strategy = _strategy(_Summarizer(), budget=_budget(transcript, 0.6), policy="shed")
    host = _Rebuilding(transcript)
    assert await strategy.compact_before(host.hand(), options={})
    host.answered(1)
    handed = host.hand()
    included = len(project_included_messages(handed))

    assert await strategy.compact_before(handed, options={})

    assert strategy.calls_resumed == 1
    assert len(project_included_messages(handed)) < included


@pytest.mark.parametrize(("shape", "share"), _SHAPES[:2])
async def test_a_host_that_keeps_its_list_has_nothing_restored(
    shape: tuple[int, int, int], share: float
) -> None:
    strategy = _strategy(_Summarizer(), budget=_budget(_transcript(*shape), share), policy="shed")

    await _run(_Keeping(_transcript(*shape)), strategy)

    assert strategy.calls_resumed == 0


class _NoOp(ChatMiddleware):
    async def process(self, context: Any, call_next: Any) -> None:
        await call_next()


class _Layered(ChatMiddlewareLayer, BaseChatClient):
    """A client with chat middleware, which compacts a copy of the list it is given."""

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[list[Any]] = []

    def _inner_get_response(
        self, *, messages: Any, stream: bool, options: Any, **kwargs: Any
    ) -> Any:
        self.sent.append(
            [(str(m.role), [content.to_dict() for content in m.contents]) for m in messages]
        )

        async def respond() -> ChatResponse:
            return ChatResponse(messages=[Message("assistant", ["Done."])])

        return respond()


@pytest.mark.parametrize(("shape", "share"), _SHAPES)
async def test_behind_a_chat_middleware_later_calls_put_nothing_back(
    monkeypatch: pytest.MonkeyPatch, shape: tuple[int, int, int], share: float
) -> None:
    """The tool loop's list never holds a record, and every call is still sent them."""
    budget = _budget(_transcript(*shape), share)
    kept = await _run(
        _Keeping(_transcript(*shape)), _strategy(_Summarizer(), budget=budget, policy="shed")
    )
    strategy = _strategy(_Summarizer(), budget=budget, policy="shed")
    loop = _transcript(*shape)
    client = _Layered()
    calls: Counter[str] = Counter()
    for name in ("_record_replay_view", "_match_record_edit"):
        _counting(monkeypatch, _Composed, name, calls)

    async def before(messages: list[Message]) -> bool:
        try:
            return await strategy.compact_before(messages, options={})
        except CompactionBudgetExceeded:
            return True

    for call in range(1, _CALLS + 1):
        calls.clear()
        await client.get_response(
            loop, compaction_strategy=before, client_kwargs={"middleware": [_NoOp()]}
        )
        loop.extend(_answer(call))

        assert client.sent[-1] == kept[call - 1], f"call {call} sent something else"
        if call > 1:
            assert not calls, f"call {call} rebuilt a record's window"
    assert strategy.calls_resumed == _CALLS - 1


async def test_behind_a_chat_middleware_one_object_listed_twice_is_sent_twice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tool loop's list may hold one message object as a stored and as a new message."""
    budget = _budget(_transcript(14, 10, 6), 0.6)

    async def second_call(strategy: _Composed) -> list[Any]:
        loop = _transcript(14, 10, 6)
        client = _Layered()

        async def before(messages: list[Message]) -> bool:
            return await strategy.compact_before(messages, options={})

        for _ in (1, 2):
            await client.get_response(
                loop, compaction_strategy=before, client_kwargs={"middleware": [_NoOp()]}
            )
            loop.extend([Message("assistant", ["Here it is."]), loop[-1]])
        return client.sent[-1]

    sent = await second_call(_strategy(_Summarizer(), budget=budget, policy="shed"))

    assert sent[-1][0] == "user"
    _without_carrying(monkeypatch)
    assert sent == await second_call(_strategy(_Summarizer(), budget=budget, policy="shed"))


_HARNESS_CALLS = 7


@tool(name="read", approval_mode="never_require")
def _read() -> str:
    return "result " + "y" * 400


class _Scripted(FunctionInvocationLayer, ChatMiddlewareLayer, BaseChatClient):
    """Answers with a tool call on every roundtrip but the last."""

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[int] = []

    def _inner_get_response(
        self, *, messages: Any, stream: bool, options: Any, **kwargs: Any
    ) -> Any:
        self.sent.append(len(messages))
        call = len(self.sent)
        contents = (
            [Content.from_function_call(call_id=f"run{call}", name="read", arguments={})]
            if call < _HARNESS_CALLS
            else [Content.from_text("Done.")]
        )
        if stream:

            async def updates() -> Any:
                yield ChatResponseUpdate(role="assistant", contents=contents)

            return ResponseStream(updates(), finalizer=ChatResponse.from_updates)

        async def respond() -> ChatResponse:
            return ChatResponse(messages=[Message("assistant", contents)])

        return respond()


def _registry(budget: int, built: list[_Composed], **options: Any) -> SessionCompactionRegistry:
    def build() -> CompactionStack:
        strategy = _strategy(_Summarizer(), budget=budget, policy="shed")
        built.append(strategy)
        gate = RecallGate()
        recall = ToolResultRecallMiddleware(
            max_input_tokens=budget, tokenizer=TOKENIZER, arm=gate.arm, disarm=gate.disarm
        )
        return CompactionStack(strategy, gate, recall)

    return SessionCompactionRegistry(build, **options)


async def _harness_run(
    monkeypatch: pytest.MonkeyPatch, *, stream: bool
) -> tuple[list[int], list[int], _Composed]:
    """Run one harness turn; return what each call was sent, rebuilt, and the strategy."""
    transcript = _transcript(14, 10, 6)
    built: list[_Composed] = []
    rebuilt: list[int] = []
    calls: Counter[str] = Counter()
    for name in ("_record_replay_view", "_match_record_edit"):
        _counting(monkeypatch, _Composed, name, calls)
    compact_before = _Composed.compact_before

    async def counted(self: _Composed, messages: list[Message], *, options: Any) -> bool:
        calls.clear()
        try:
            return await compact_before(self, messages, options=options)
        finally:
            rebuilt.append(sum(calls.values()))

    monkeypatch.setattr(_Composed, "compact_before", counted)
    client = _Scripted()
    agent = create_harness_agent(
        client=client,
        name="carryover",
        tools=[_read],
        disable_compaction=True,
        disable_web_search=True,
        disable_file_memory=True,
        disable_todo=True,
        disable_mode=True,
        middleware=[
            SessionToolResultRecallMiddleware(
                _registry(_budget(transcript, 0.6), built), compact_before=True
            )
        ],
    )
    session = agent.create_session()
    if stream:
        async for _ in agent.run(transcript, session=session, stream=True):
            pass
    else:
        await agent.run(transcript, session=session)
    assert len(built) == 1
    return client.sent, rebuilt, built[0]


@pytest.mark.parametrize("stream", [True, False])
async def test_a_harness_run_resumes_on_every_later_call(
    monkeypatch: pytest.MonkeyPatch, stream: bool
) -> None:
    """Per-service-call persistence, as the framework's harness agent runs it."""
    with monkeypatch.context() as patch:
        fast: Counter[str] = Counter()
        _counting(
            patch, ToolResultAnchoredSummarizationCompactionStrategy, "_resume_record_phase", fast
        )
        sent, rebuilt, strategy = await _harness_run(patch, stream=stream)
    with monkeypatch.context() as patch:
        _without_carrying(patch)
        control_sent, control_rebuilt, control = await _harness_run(patch, stream=stream)

    assert len(sent) == _HARNESS_CALLS
    assert sent == control_sent
    assert fast["_resume_record_phase"] > 0
    assert rebuilt == [0] * _HARNESS_CALLS
    assert strategy.calls_resumed == _HARNESS_CALLS - 1
    assert all(control_rebuilt[1:])
    assert control.calls_resumed == 0


async def _pass(registry: SessionCompactionRegistry, session: AgentSession) -> _Composed:
    with registry.activate(session) as stack:
        strategy = stack.strategy
        assert isinstance(strategy, _Composed)
        await _compact(strategy, _transcript(14, 10, 6))
    return strategy


async def test_only_the_sessions_used_last_keep_a_list() -> None:
    budget = _budget(_transcript(14, 10, 6), 0.6)
    registry = _registry(budget, [], max_carried_views=2)
    sessions = [AgentSession() for _ in range(4)]

    strategies = [await _pass(registry, session) for session in sessions]

    assert [strategy.carries_view for strategy in strategies] == [False, False, True, True]
    await _pass(registry, sessions[0])
    assert [strategy.carries_view for strategy in strategies] == [True, False, False, True]
    assert SessionCompactionRegistry(lambda: None).max_carried_views == DEFAULT_MAX_CARRIED_VIEWS  # type: ignore[arg-type, return-value]


async def test_releasing_a_cached_stack_forgets_its_carried_view() -> None:
    registry = _registry(_budget(_transcript(14, 10, 6), 0.6), [])
    session = AgentSession()
    strategy = await _pass(registry, session)
    assert strategy.carries_view
    saved = copy.deepcopy(session.state[registry.state_key])

    registry.release(session.session_id)

    assert not strategy.carries_view
    with registry.activate(session) as rebuilt:
        assert rebuilt.strategy is not strategy
        assert rebuilt.to_dict() == saved


async def test_a_registry_can_keep_no_list() -> None:
    registry = _registry(_budget(_transcript(14, 10, 6), 0.6), [], max_carried_views=0)

    strategy = await _pass(registry, AgentSession())

    assert not strategy.carries_view
    with pytest.raises(ValueError, match="max_carried_views"):
        _registry(1, [], max_carried_views=-1)


_SAME_DECISIONS: Final = ("the-same", "an-equal-copy")


@pytest.mark.parametrize(
    "restored",
    [*_SAME_DECISIONS, "from-elsewhere", "into-the-same-dictionary", "into-its-nested-state"],
)
async def test_decisions_restored_from_elsewhere_drop_the_list(restored: str) -> None:
    """The kept list belongs to the decisions that made it, wherever a host puts others."""
    registry = _registry(_budget(_transcript(14, 10, 6), 0.33), [])
    session = AgentSession()
    strategy = await _pass(registry, session)
    assert strategy.carries_view
    key = registry.state_key
    if restored == "an-equal-copy":
        session.state[key] = copy.deepcopy(session.state[key])
    elif restored not in _SAME_DECISIONS:
        other = AgentSession()
        with registry.activate(other) as stack:
            assert isinstance(stack.strategy, _Composed)
            await _compact(stack.strategy, _transcript(8, 4, 20))
        elsewhere = copy.deepcopy(other.state[key])
        held = session.state[key]
        assert held != elsewhere
        if restored == "from-elsewhere":
            session.state[key] = elsewhere
        elif restored == "into-the-same-dictionary":
            held.clear()
            held.update(elsewhere)
        else:
            nested = [name for name, value in held.items() if isinstance(value, dict)]
            assert nested
            for name in nested:
                held[name].clear()
                held[name].update(elsewhere[name])
            held.update({name: elsewhere[name] for name in elsewhere if name not in nested})
            assert session.state[key] is held and held == elsewhere

    with registry.activate(session) as stack:
        assert stack.strategy is strategy
        assert strategy.carries_view is (restored in _SAME_DECISIONS)


@pytest.mark.parametrize("ending", [None, "stored-history-phase", "record-merge-middleware"])
async def test_the_list_is_released_when_the_turn_ends(ending: str | None) -> None:
    """Whatever the package runs at the end of a turn lets the list go: no call follows."""
    transcript = _transcript(14, 10, 6)
    built: list[_Composed] = []
    registry = _registry(_budget(transcript, 0.6), built)
    providers: list[Any] = [InMemoryHistoryProvider()]
    middleware: list[Any] = [SessionToolResultRecallMiddleware(registry, compact_before=True)]
    if ending == "stored-history-phase":
        providers.append(SessionCompactionProvider(registry, tokenizer=TOKENIZER, before=False))
    elif ending == "record-merge-middleware":
        middleware.insert(0, make_session_record_merge_middleware(registry))
    agent = Agent(
        client=_Layered(),
        name="carryover",
        context_providers=providers,
        middleware=middleware,
    )

    await agent.run(transcript, session=AgentSession())

    assert len(built) == 1
    assert built[0].carries_view is (ending is None)


@pytest.mark.parametrize("through", ["session-state", "decisions"])
@pytest.mark.parametrize("state", ["an-earlier-one", "the-one-it-holds"])
async def test_a_direct_restore_keeps_the_list_only_for_the_state_it_holds(
    through: str, state: str
) -> None:
    """The strategy's own restore methods are public, so a host can roll it back without a registry."""
    transcript = _transcript(14, 10, 6)
    strategy = _strategy(_Summarizer(), budget=_budget(transcript, 0.33), policy="shed")
    earlier = copy.deepcopy(strategy.session_state()), strategy.decision_state()
    await _compact(strategy, _Rebuilding(transcript).hand())
    held = copy.deepcopy(strategy.session_state()), strategy.decision_state()
    assert strategy.carries_view and held[0] != earlier[0] and held[1] != earlier[1]
    snapshot, decisions = earlier if state == "an-earlier-one" else held

    if through == "session-state":
        strategy.restore_session_state(snapshot)
    else:
        strategy.restore_decisions(decisions)

    assert strategy.carries_view is (state == "the-one-it-holds")


async def test_a_retry_from_an_earlier_snapshot_does_not_start_from_the_failed_attempt() -> None:
    """Rolled back on the same instance, a retry over the same rebuilt history is a pass of its own."""
    transcript = _transcript(14, 10, 6)
    strategy = _strategy(_Summarizer(), budget=_budget(transcript, 0.33), policy="shed")
    earlier = copy.deepcopy(strategy.session_state())
    first = await _compact(strategy, _Rebuilding(copy.deepcopy(transcript)).hand())
    assert strategy.carries_view

    strategy.restore_session_state(earlier)
    retry = await _compact(strategy, _Rebuilding(copy.deepcopy(transcript)).hand())

    assert strategy.calls_resumed == 0
    assert retry == first


async def test_the_kept_list_is_no_part_of_a_session_snapshot() -> None:
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.33)
    strategy = _strategy(_Summarizer(), budget=budget, policy="shed")
    host = _Rebuilding(transcript)
    await _compact(strategy, host.hand())
    host.answered(1)
    assert strategy.carries_view
    state = copy.deepcopy(strategy.session_state())
    worker = strategy._record_worker(budget, lambda *args: None, lambda: True)
    assert not worker.carries_view

    strategy.forget_carried_view()

    assert strategy.session_state() == state
    restored = _strategy(_Summarizer(), budget=budget, policy="shed")
    restored.restore_session_state(state)
    assert not restored.carries_view


def _round(call_id: str, *, between: bool = False, loaded_call: bool = False) -> list[Message]:
    """A user request, a call and its result, with a message between them when ``between``."""
    call = Message(
        "assistant",
        [Content.from_function_call(call_id, "read", arguments="{}")],
        message_id=f"call-{call_id}",
    )
    if loaded_call:
        call.additional_properties[_ATTRIBUTION] = {"source_id": "in_memory"}
    result = Message(
        "tool", [Content.from_function_result(call_id, result="r")], message_id=f"result-{call_id}"
    )
    middle = [Message("user", ["Approved."], message_id=f"approve-{call_id}")] if between else []
    return [Message("user", ["Read it."], message_id=f"ask-{call_id}"), call, *middle, result]


@pytest.mark.parametrize(
    ("layout", "excluded", "reason"),
    [
        ("adjacent", {1, 2}, None),
        ("adjacent", {1}, "the tool_call group of messages 1-2 is only partly excluded, at 1"),
        (
            "linked",
            {1},
            f"messages 1-1, excluded at 1, cannot be removed whole: it {IN_LINKED_GROUP}",
        ),
        (
            "mixed",
            {1, 2},
            f"messages 1-2, excluded at 1-2, cannot be removed whole: it {MIXED_ATTRIBUTION}",
        ),
    ],
)
def test_a_kept_view_whose_exclusions_do_not_fit_this_call_says_why(
    layout: str, excluded: set[int], reason: str | None
) -> None:
    """A kept view's exclusions must remove whole, removable groups of the history this call was
    handed; when they do not, the reason names the group and the positions excluded in it."""
    messages = _round("c1", between=layout == "linked", loaded_call=layout == "mixed")

    unfit = _removals_unfit(list(messages), messages, excluded)

    if reason is None:
        assert unfit is None
    else:
        assert unfit is not None and reason in unfit


def test_a_view_resumes_on_a_history_without_the_records_its_notes_were_written_beside() -> None:
    """A note is written from its neighbours in the view, which holds the records a pass inserted.
    The history a later call loads need not hold them, and the view resumes all the same."""
    history = [
        *_round("c1"),
        Message("assistant", ["Reading the next one."], message_id="narration"),
        *_round("c2")[1:],
    ]
    view = copy.deepcopy(history)
    for message in view[1:3]:
        message.additional_properties[EXCLUDED_KEY] = True
    view.insert(3, build_record_message("read: r"))
    assert AnchoredCompactionStrategy(max_input_tokens=1, tokenizer=TOKENIZER).shed_again(
        view, ["narration"]
    )
    assert any(_is_marker(message) for message in view)
    messages = [*history, Message("user", ["Next."], message_id="next")]
    standing = {message.message_id: message for message in view}
    paired = [(standing[m.message_id], m, index) for index, m in enumerate(history)]

    resumed = apply_view(view, messages, Handed.take(messages), paired, len(history))

    assert resumed is not None and resumed.restored
    assert [m.message_id for m in messages[-2:]] == ["result-c2", "next"]


def test_a_view_that_does_not_fit_this_call_logs_why_at_debug(
    caplog: pytest.LogCaptureFixture,
) -> None:
    messages = _round("c1", between=True)
    view = copy.deepcopy(messages)
    view[1].additional_properties[EXCLUDED_KEY] = True
    paired = [(kept, message, index) for index, (kept, message) in enumerate(zip(view, messages))]

    with caplog.at_level(logging.DEBUG, logger="maf_compaction._carryover"):
        resumed = apply_view(view, messages, Handed.take(messages), paired, len(messages))

    assert resumed is None
    assert (
        "does not fit this call's history: the tool_call group of messages 1-1, excluded at 1, "
        f"cannot be removed whole: it {IN_LINKED_GROUP}." in caplog.text
    )


def _called(call_id: str, message_id: str | None) -> list[Message]:
    return [
        Message(
            "assistant",
            [Content.from_function_call(call_id, "read", arguments="{}")],
            message_id=message_id,
        ),
        Message(
            "tool", [Content.from_function_result(call_id, result="r")], message_id=f"r-{call_id}"
        ),
    ]


def _noted_view(first_id: str) -> tuple[list[Message], list[Message]]:
    """A history of two tool rounds, and its view with both shed into one note."""
    history = [
        Message("user", ["Read them."], message_id="ask"),
        *_called("a", first_id),
        *_called("b", "call-b"),
        Message("user", ["Next."], message_id="next"),
    ]
    view = copy.deepcopy(history)
    assert AnchoredCompactionStrategy(max_input_tokens=1, tokenizer=TOKENIZER).shed_again(
        view, [first_id, "r-a", "call-b", "r-b"]
    )
    (note,) = [message for message in view if _is_marker(message)]
    assert note.additional_properties[GROUP_ANNOTATION_KEY][SUMMARY_OF_GROUP_IDS_KEY] == [
        f"group_{first_id}",
        "group_call-b",
    ]
    return history, view


def test_a_view_resumes_when_this_call_numbered_a_new_message_with_an_id_the_view_holds() -> None:
    """A list's positional ids are assigned without the view's. A reply this call added can be
    numbered ``msg_6`` while a message of the view kept ``msg_6`` from a list numbered otherwise;
    the reply gives that id up once it follows the view, and the view still fits."""
    history, view = _noted_view("msg_6")
    handed = copy.deepcopy(history)
    handed[1].message_id = "msg_1"
    messages = [*handed, *_called("c", "msg_6")]
    standing = {message.message_id: message for message in view}
    paired = [
        (standing[kept.message_id], message, index)
        for index, (kept, message) in enumerate(zip(history, handed, strict=True))
    ]

    assert _removals_unfit(view, messages, {1, 2, 3, 4}, messages[len(handed) :]) is None
    resumed = apply_view(view, messages, Handed.take(messages), paired, len(handed))

    assert resumed is not None and resumed.restored
    assert messages[len(view)].message_id != "msg_6"
    assert [m.message_id for m in messages].count("msg_6") == 1


async def test_stored_positional_ids_from_another_numbering_cost_no_full_pass(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Stored messages that kept positional ids from an older list take the ids the framework
    would give the store's id-less replies, which then number past the list's end, where the
    next call's new reply is numbered: every later call resumes all the same."""
    transcript = _transcript(0, 0, 12)
    for pair in range(2):
        transcript[3 + 2 * pair].message_id = f"msg_{len(transcript) + 2 + 2 * pair}"
    strategy = _strategy(_Summarizer(), budget=_budget(transcript, 0.3), policy="shed")
    host = _Rebuilding(transcript)
    calls = 12

    with caplog.at_level(logging.DEBUG, logger="maf_compaction._carryover"):
        await _run(host, strategy, calls)

    assert "does not fit this call's history" not in caplog.text
    assert strategy.calls_resumed == calls - 1


def test_a_view_holding_one_id_twice_names_both_groups_when_its_note_overlaps() -> None:
    """A view that itself holds one positional id twice does not fit; the reason names the
    groups the note's ids resolved to, and how many groups hold the shared id."""
    history, view = _noted_view("msg_6")
    view.extend(_called("c", "msg_6"))

    unfit = _removals_unfit(view, history, set())

    assert unfit == (
        "a note's groups overlap at message 4: "
        "group_msg_6 (tool_call 7-8, one of 2 groups with that id), "
        "then group_call-b (tool_call 4-5)"
    )


@pytest.mark.parametrize(
    ("indices", "shown"), [({1}, "1"), ({1, 2, 3}, "1-3"), ({6, 1, 4, 5}, "1, 4-6")]
)
def test_excluded_positions_are_shown_as_runs(indices: set[int], shown: str) -> None:
    assert _positions(indices) == shown
