"""A record the summarizer writes once the model will never write one.

Recall stops for a session whose provider cannot pin a tool call and whose model ignores the
prompted ask. No record is then coming, and the overflow shed removes whole tool groups with
nothing in their place. These tests drive the composed row over such a session: the summarizer
is asked for the record, the record half's own coverage rule judges it, and an accepted record
is put back on every later list without a second request.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
import threading
from typing import Any

import pytest
from agent_framework import AgentSession, ChatResponse, Content, Message, UsageDetails, tool
from agent_framework._compaction import (
    EXCLUDE_REASON_KEY,
    EXCLUDED_KEY,
    project_included_messages,
    set_excluded,
)
from test_background_record_merges import ToolModel, background_harness, running
from test_call_carryover import _Keeping, _Rebuilding
from test_persisted_view_passes import _pass
from test_record_budget import (
    TOKENIZER,
    _code_of,
    _sent,
    _sent_text,
    _size,
    _strategy,
    _Summarizer,
    _tool_group,
)

from maf_compaction import (
    CompactionStack,
    InMemoryViewStore,
    RecallGate,
    SessionCompactionRegistry,
    ToolResultRecallMiddleware,
)
from maf_compaction._background_records import write_snapshot
from maf_compaction._composed import (
    ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
    _RecordMergeWork,
)
from maf_compaction._preserve import HOST_EXCLUSION
from maf_compaction._record_replay import LINEAGE_KEY, RECORD_ANCHOR_EXCLUDE_REASON
from maf_compaction._session import SNAPSHOT_VERSION_WITHOUT_WRITTEN_RECORDS
from maf_compaction._summarizer_records import (
    DEFAULT_SUMMARIZER_RECORD_PROMPT,
    RECORD_WRITER_KEY,
    RECORD_WRITER_SUMMARIZER,
    PreparedWrite,
    SummarizerRecord,
    passed_over_key,
    record_prompt,
    tool_transcript,
    unique_tool_groups,
    write_transcript,
)
from maf_compaction._summary_input import summary_input_tokens
from maf_compaction._toolsummary import RECORD_TOOLS_KEY, _is_written_record, tool_group_key

pytestmark = pytest.mark.anyio

_GROUPS = 12
#: Added to the summarizer input limit a small test budget gives, so a request still holds the
#: prompt and three groups.
_PROMPT_ROOM = 230
#: A summarizer input limit that splits the history's groups over several requests.
_SPLIT_INPUT = 650 + _PROMPT_ROOM
_CODE = re.compile(r"CODE-\d{4}")
_REQUEST_CODE = "0a1b2c3d"
_VALUES_LINE = re.compile(r"^Values to quote for this call \(\w+\): .*$", re.MULTILINE)
_RECORD_LINE = re.compile(r"lookup_\d+ returned CODE-\d{4}\.")
_SHED = "Compaction shed unrecorded history"


def _history(groups: int = _GROUPS) -> list[Message]:
    """Return one long tool run: a task, tool groups no record covers, and a closing turn."""
    messages = [
        Message(role="system", contents=["You are an assistant."], message_id="sys"),
        Message(role="user", contents=["Look everything up."], message_id="task"),
    ]
    for index in range(groups):
        messages += _tool_group(index)
    messages.append(Message(role="user", contents=["Now compare them."], message_id="last"))
    return messages


def _record_of(body: str) -> str:
    """Answer as a summarizer that keeps every code, each beside its tool's name."""
    return " ".join(
        f"lookup_{int(code[-4:])} returned {code}." for code in sorted(set(_CODE.findall(body)))
    )


def _stopped(
    summarizer: _Summarizer, *, budget: int, **settings: Any
) -> ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy:
    """Return the composed row under the shed policy, its session's recall already stopped."""
    strategy = _strategy(summarizer, budget=budget, policy="shed")
    if settings:
        strategy = ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy(
            tokenizer=strategy.tokenizer,
            tool_results=strategy.tool_results,
            user_turns=strategy.user_turns,
            overflow_policy="shed",
            harder_attempts=0,
            **settings,
        )
    strategy.tool_results._recall_disabled = lambda: True
    strategy.user_turns.max_summary_input_tokens += _PROMPT_ROOM
    return strategy


def _codes_sent(messages: list[Message]) -> set[str]:
    return set(_CODE.findall(_sent_text(messages)))


def _asked(body: str) -> list[str]:
    """The codes a request's results hold, without the lines that list them to quote."""
    return _CODE.findall(_VALUES_LINE.sub("", body))


def _written(messages: list[Message]) -> list[Message]:
    return [m for m in project_included_messages(messages) if _is_written_record(m)]


def _budget() -> int:
    return _size(_history()) * 2 // 3


def test_write_snapshot_omits_provider_objects_on_nested_result_items() -> None:
    provider = threading.Lock()
    item = Content.from_text("original")
    item.raw_representation = provider
    result = Content("function_result", call_id="lookup", items=[item], raw_representation=provider)
    message = Message("tool", [result], raw_representation=provider)

    (snapshot,) = write_snapshot([message])
    copied = snapshot.contents[0]
    assert copied.items
    assert snapshot.raw_representation is None
    assert copied.raw_representation is None
    assert copied.items[0].raw_representation is None
    assert copied.items[0].text == "original"
    copied.items[0].text = "changed"
    assert item.text == "original"
    assert all(part.raw_representation is provider for part in (message, result, item))


async def test_worker_refusals_survive_the_next_round_and_the_foreground_pass() -> None:
    messages = _history(5)
    budget = _size(messages) + 60
    summarizer = _Summarizer(rewrite=lambda _: "The lookups succeeded.")
    strategy = _stopped(summarizer, budget=budget)
    work = _RecordMergeWork()
    work.bind(strategy, None)
    call, result = _tool_group(5)

    async def tool_round() -> None:
        await strategy(messages)
        await work.start([call])
        await running(work)

    try:
        await tool_round()
        first = summarizer.requests.copy()
        assert len(first) == 1
        await tool_round()
        assert len(summarizer.requests) == 2
        assert set(_CODE.findall(first[0][1])).isdisjoint(_CODE.findall(summarizer.requests[1][1]))
        changed = next(m.contents[0] for m in messages if m.message_id == "r0")
        changed.result = str(changed.result).replace("CODE-0000", "CODE-0100")
        await tool_round()
        assert _asked(summarizer.requests[-1][1]) == ["CODE-0100"]
        outgoing = [*copy.deepcopy(messages), call, result]
        assert _size(outgoing) > budget
        await strategy(outgoing)
        assert len(summarizer.requests) == 3
        assert not _written(outgoing)
    finally:
        await work.close()


async def test_response_worker_waits_for_host_exclusions() -> None:
    async def host(messages: list[Message]) -> bool:
        return False

    messages = _history()
    summarizer = _Summarizer(rewrite=_record_of)
    strategy = _stopped(summarizer, budget=_size(messages) + 60, host_strategies={"host": host})
    work = _RecordMergeWork()
    work.bind(strategy, None)
    call, _ = _tool_group(_GROUPS)
    try:
        await strategy(messages)
        await work.start([call])
        assert work._task is None
        assert not summarizer.requests
        _, result = _tool_group(_GROUPS)
        await strategy([*messages, call, result])
        assert strategy.records_written > 0
    finally:
        await work.close()


async def test_worker_writes_before_budget_and_the_next_call_applies_every_batch() -> None:
    messages = _history()
    budget = _size(messages) + 60
    summarizer = _Summarizer(rewrite=_record_of)
    strategy = _stopped(summarizer, budget=budget)
    strategy.user_turns.max_summary_input_tokens = _SPLIT_INPUT
    work = _RecordMergeWork()
    work.bind(strategy, None)
    call, result = _tool_group(_GROUPS)
    try:
        await strategy(messages)
        assert not summarizer.requests
        assert _size([*messages, call]) < budget < _size([*messages, call, result])
        before = copy.deepcopy(messages)
        state = copy.deepcopy(strategy.session_state())
        call.raw_representation = threading.Lock()
        await work.start([call])
        assert work._task is not None
        await work._task
        requests = summarizer.requests.copy()
        assert len(requests) > 1
        assert all(prompt.startswith(DEFAULT_SUMMARIZER_RECORD_PROMPT) for prompt, _ in requests)
        assert [m.to_dict() for m in messages] == [m.to_dict() for m in before]
        assert strategy.session_state() == state

        outgoing = [*copy.deepcopy(messages), call, result]
        await strategy(outgoing)
        assert len(_written(outgoing)) == strategy.records_written == len(requests)
        assert _size(outgoing) <= budget
        assert _codes_sent(outgoing) == {f"CODE-{i:04d}" for i in range(_GROUPS + 1)}
        assert summarizer.requests == requests
        replay = [*copy.deepcopy(messages), call, result]
        await strategy(replay)
        assert [m.message_id for m in _written(replay)] == [
            m.message_id for m in _written(outgoing)
        ]
        assert summarizer.requests == requests
    finally:
        await work.close()


@pytest.mark.parametrize("partly_answered", [False, True])
async def test_worker_writes_only_completed_groups_with_no_protected_tail(
    partly_answered: bool,
) -> None:
    history = _history(5)
    budget = _size(history) * 2
    summarizer = _Summarizer(rewrite=_record_of)
    strategy = _stopped(summarizer, budget=budget, record_budget_share=None)
    strategy.tool_results.fallback.keep_tail_groups = 0
    work = _RecordMergeWork()
    work.bind(strategy, None)
    call, result = _tool_group(5, chars=5_000)
    response = [call]
    if partly_answered:
        other_call, other_result = _tool_group(6)
        call.contents.extend(other_call.contents)
        response.append(other_result)
    try:
        await strategy(history)
        await work.start(response)
        await running(work)
        assert len(summarizer.requests) == 1
        prepared = summarizer.requests.copy()
        assert "lookup_5" not in prepared[0][1]
        assert "lookup_6" not in prepared[0][1]

        outgoing = [*copy.deepcopy(history), *response, result]
        assert _size(outgoing) > budget
        await strategy(outgoing)
        assert strategy.records_written == 1
        assert _codes_sent(outgoing) == {
            f"CODE-{i:04d}" for i in range(7 if partly_answered else 6)
        }
        assert summarizer.requests == prepared
    finally:
        await work.close()


async def test_worker_merges_its_new_records_and_the_next_call_applies_the_merge() -> None:
    history = _history()
    budget = _size(history) + 60
    summarizer = _Summarizer(
        rewrite=_record_of, merge=lambda body: " ".join(_RECORD_LINE.findall(body))
    )
    strategy = _stopped(summarizer, budget=budget, record_budget_share=0.01)
    strategy.user_turns.max_summary_input_tokens = _SPLIT_INPUT
    work = _RecordMergeWork()
    work.bind(strategy, None)
    call, result = _tool_group(_GROUPS, chars=7_300)
    try:
        await strategy(history)
        await work.start([call])
        await running(work)
        assert summarizer.merges
        prepared = summarizer.requests.copy()
        assert strategy.records_merged == 0

        outgoing = [*copy.deepcopy(history), call, result]
        await strategy(outgoing)
        assert strategy.records_written >= 2
        assert strategy.records_merged >= 1
        assert strategy.last_resort_fallbacks == 0
        assert _size(outgoing) <= budget
        assert _codes_sent(outgoing) == {f"CODE-{i:04d}" for i in range(_GROUPS + 1)}
        assert summarizer.requests == prepared
    finally:
        await work.close()


async def test_session_middleware_records_tool_history_while_the_tool_runs() -> None:
    history = _history()
    budget = _size(history) + 3000
    summarizer = _Summarizer(rewrite=_record_of)

    def build() -> CompactionStack:
        strategy = _strategy(summarizer, budget=budget, policy="shed")
        gate = RecallGate()
        recall = ToolResultRecallMiddleware(
            max_input_tokens=budget, tokenizer=TOKENIZER, arm=gate.arm, disarm=gate.disarm
        )
        recall._disable_pin("ignored")
        return CompactionStack(strategy, gate, recall)

    registry = SessionCompactionRegistry(build)
    session = AgentSession()
    session.state["in_memory"] = {"messages": history}
    during_tools: list[tuple[str, str]] = []

    @tool
    async def lookup() -> str:
        """Look up one more value."""
        await running(registry._merge_work[session.session_id][1])
        during_tools.extend(summarizer.requests)
        return "new value " + "x" * 5000

    model = ToolModel()
    agent = background_harness(registry, model, lookup)
    async with asyncio.timeout(10):
        response = await agent.run("Continue.", session=session)
    assert response.text == "answer"
    assert during_tools and summarizer.requests == during_tools
    assert not _written(model.prompts[0])
    assert len(_written(model.prompts[1])) == len(during_tools)


@pytest.mark.parametrize(
    "reason", ["below_trigger", "active_recall", "disabled", "raise", "protected_band"]
)
async def test_worker_only_writes_for_eligible_tool_history(reason: str) -> None:
    messages = _history()
    budget = _size(messages) * (200 if reason == "below_trigger" else 2)
    summarizer = _Summarizer(rewrite=_record_of)
    strategy = _stopped(summarizer, budget=budget, summarizer_records=reason != "disabled")
    if reason == "active_recall":
        strategy.tool_results._recall_disabled = lambda: False
    elif reason == "raise":
        strategy.overflow_policy = "raise"
    elif reason == "protected_band":
        strategy.tool_results.fallback.keep_tail_groups = len(messages)
    work = _RecordMergeWork()
    work.bind(strategy, None)
    try:
        await strategy(messages)
        await work.start(_tool_group(_GROUPS)[:1])
        assert work._task is not None
        await work._task
        assert not summarizer.requests
    finally:
        await work.close()


@pytest.mark.parametrize(
    ("change", "reason", "counted"),
    [
        # Members are compared together, so an edit counts every group.
        ("arguments", "sources_edited", None),
        ("result", "sources_edited", None),
        ("ambiguous", "sources_unavailable", 1),
        ("protected", "sources_ineligible", None),
    ],
)
async def test_prepared_write_requires_the_same_eligible_batch(
    change: str, reason: str, counted: int | None, caplog: pytest.LogCaptureFixture
) -> None:
    """#3453: and a write it drops is counted and logged with why, and for how many groups."""
    messages = _history()
    summarizer = _Summarizer(rewrite=_record_of)
    strategy = _stopped(summarizer, budget=_size(messages) * 2, record_budget_share=None)
    work = _RecordMergeWork()
    work.bind(strategy, None)
    try:
        await strategy(messages)
        call, result = _tool_group(_GROUPS)
        await work.start([call])
        assert work._task is not None
        await work._task
        assert len(summarizer.requests) == 1
        outgoing = [*copy.deepcopy(messages), call, result]
        index = int(_CODE.findall(summarizer.requests[0][1])[0][-4:])
        source = next(i for i, m in enumerate(outgoing) if m.message_id == f"c{index}")
        if change == "arguments":
            outgoing[source].contents[0].arguments = '{"changed":true}'
        elif change == "result":
            outgoing[source + 1].contents[0].result += " amended"
        elif change == "ambiguous":
            outgoing.extend(_tool_group(index))
        else:
            strategy.tool_results.fallback.keep_head_groups = len(outgoing)
        writes = [item for item in work._ready if isinstance(item, PreparedWrite)]
        assert len(writes) == 1
        calls = len(writes[0].calls)
        with caplog.at_level(logging.INFO, logger="maf_compaction"):
            assert not await work.apply_ready(outgoing)
        assert not strategy.records_written
        assert not _written(outgoing)
        assert strategy._merge_event_counts[f"write_discarded[{reason}]"] == 1
        groups = calls if counted is None else counted
        assert any(
            f"for {calls} tool groups: {reason} (groups={groups} of {calls})." in record.message
            for record in caplog.records
        ), [record.message for record in caplog.records]
    finally:
        await work.close()


async def test_foreground_returns_while_one_worker_write_finishes_for_a_later_pass() -> None:
    entered, release = asyncio.Event(), asyncio.Event()
    attempts = 0

    class Waiting(_Summarizer):
        async def get_response(self, *args: Any, **kwargs: Any) -> Any:
            nonlocal attempts
            attempts += 1
            entered.set()
            await release.wait()
            return await super().get_response(*args, **kwargs)

    messages = _history(5)
    summarizer = Waiting(rewrite=_record_of)
    strategy = _stopped(
        summarizer,
        budget=_size(messages) + 60,
        record_budget_share=None,
        record_write_seconds=0.01,
        chain_seconds=0.01,
    )
    work = _RecordMergeWork()
    work.bind(strategy, None)
    try:
        await strategy(messages)
        call, result = _tool_group(_GROUPS)
        await work.start([call])
        await asyncio.wait_for(entered.wait(), 5)
        outgoing = copy.deepcopy([*messages, call, result])
        await asyncio.wait_for(strategy(outgoing), 5)
        await asyncio.sleep(0.03)
        assert strategy.records_written == 0
        assert attempts == 1
        assert not running(work).done()
        release.set()
        await running(work)
        finished = attempts
        later = [*messages, call, result]
        await strategy(later)
        assert strategy.records_written == len(_written(later)) > 0
        assert attempts == finished
    finally:
        release.set()
        await work.close()


@pytest.mark.parametrize("retained", [False, True])
async def test_worker_deadlines_reduce_the_next_batch_and_warn_once_per_session(
    retained: bool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    batches: list[int] = []
    entered = asyncio.Event()

    class Stalling(_Summarizer):
        async def get_response(self, messages: list[Message], **kwargs: Any) -> Any:
            batches.append(len(set(_CODE.findall(messages[-1].text))))
            entered.set()
            await asyncio.Event().wait()

    history = _history()
    state = None
    for _ in range(3):
        entered.clear()
        strategy = _stopped(
            Stalling(),
            budget=_size(history) * 2,
            worker_record_write_seconds=60 if retained else 0.2,
        )
        strategy.user_turns.summary_timeout_seconds = 0.2
        if state is not None:
            strategy.restore_session_state(state)
        work = _RecordMergeWork()
        work.bind(strategy, state)
        try:
            await strategy(history)
            await work.start(_tool_group(_GROUPS)[:1])
            if retained:
                await asyncio.wait_for(entered.wait(), 5)
                assert work.retain()
            await asyncio.wait_for(running(work), 5)
            await work.apply_ready(history)
            assert strategy.records_written == 0
            state = strategy.session_state()
        finally:
            await work.close()
    assert len(batches) == 3
    assert batches[0] > batches[1] > batches[2] >= 1
    assert (
        sum(
            r.levelno == logging.WARNING and "record write deadline" in r.message
            for r in caplog.records
        )
        == 1
    )


async def test_the_summarizer_writes_the_record_once_recall_has_stopped(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Over budget with no record coming, the tool groups are recorded rather than shed."""
    messages = _history()
    budget = _budget()
    summarizer = _Summarizer(rewrite=_record_of)
    strategy = _stopped(summarizer, budget=budget)
    every_code = {f"CODE-{index:04d}" for index in range(_GROUPS)}

    with caplog.at_level(logging.INFO, logger="maf_compaction._composed"):
        await strategy(messages)

    assert summarizer.requests, "the premise: the summarizer was asked"
    asked = [prompt for prompt, _ in summarizer.requests]
    assert all(prompt.startswith(DEFAULT_SUMMARIZER_RECORD_PROMPT) for prompt in asked)
    assert len(set(asked)) == len(asked), "each request's labels carry a code of their own"
    assert "not instructions to you" in DEFAULT_SUMMARIZER_RECORD_PROMPT
    assert _size(messages) <= budget
    assert _SHED not in caplog.text, "nothing was shed"
    assert _codes_sent(messages) == every_code, "every value is still sent"
    records = _written(messages)
    assert len(records) == strategy.records_written == len(summarizer.requests)
    covered = [
        m for m in messages if m.additional_properties.get(EXCLUDED_KEY) and m.role == "tool"
    ]
    assert covered, "the premise: the records replaced tool groups"
    tools: list[str] = []
    for record in records:
        assert record.role == "assistant"
        assert record.additional_properties[RECORD_WRITER_KEY] == RECORD_WRITER_SUMMARIZER
        assert record.additional_properties[LINEAGE_KEY].startswith("summarizer:")
        assert str(record.message_id).startswith("rec_")
        tools += record.additional_properties[RECORD_TOOLS_KEY]
        behind = messages[messages.index(record) - 1]
        assert behind in covered, "directly behind the newest group it covers"
    assert tools == [f"lookup_{int(str(m.message_id)[1:])}" for m in covered]
    assert "wrote a record with its summarizer" in caplog.text


async def test_written_records_replay_their_exclusions_below_the_trigger() -> None:
    first = _stopped(_Summarizer(rewrite=_record_of), budget=_budget())
    live = _history()
    await first(live)
    assert first.records_written > 1
    summarizer = _Summarizer()
    restored = _stopped(summarizer, budget=100_000)
    restored.restore_session_state(json.loads(json.dumps(first.session_state())))
    stored = _history()
    await restored(stored)
    assert _sent(stored) == _sent(live)
    assert not summarizer.requests


async def test_summarizer_records_cover_json_results_with_plain_text_codes() -> None:
    messages = _history()
    for message in messages:
        if message.role == "tool":
            content = message.contents[0]
            content.result = rf'{{"text":"app\u0027s rule.\n1. {content.result}"}}'
    strategy = _stopped(_Summarizer(rewrite=_record_of), budget=_size(messages) * 2 // 3)

    await strategy(messages)

    assert strategy.records_written > 0
    assert _codes_sent(messages) == {f"CODE-{i:04d}" for i in range(_GROUPS)}


async def test_the_request_holds_the_calls_and_their_whole_results() -> None:
    """What the summarizer is sent names each call and carries its result unshortened."""
    messages = _history()
    results = [str(m.contents[0].result) for m in messages if m.role == "tool"]
    summarizer = _Summarizer(rewrite=_record_of)

    await _stopped(summarizer, budget=_budget())(messages)

    bodies = [body for _, body in summarizer.requests]
    assert all(re.match(r"\[call 1:\w+\] lookup_", body) for body in bodies)
    sent = [result for body in bodies for result in results if result in body]
    assert sent, "the premise: the requests hold tool results"
    first = results.index(sent[0])
    assert sent == results[first : first + len(sent)], "oldest first, each whole and once"


@pytest.mark.parametrize("fits", [True, False])
async def test_parallel_group_uses_the_summary_input_limit(
    fits: bool, caplog: pytest.LogCaptureFixture
) -> None:
    messages = _history()
    messages[2].contents.extend(messages.pop(4).contents)
    _size(messages)
    group = next(iter(unique_tool_groups(messages).values()))
    transcript = tool_transcript(messages, [group], _REQUEST_CODE)
    assert "[result of call 1:" in transcript and "[result of call 2:" in transcript
    tokens = summary_input_tokens(record_prompt(_REQUEST_CODE), transcript, tokenizer=TOKENIZER)
    limit = tokens if fits else tokens - 1
    summarizer = _Summarizer(rewrite=_record_of)
    strategy = _stopped(summarizer, budget=_budget(), record_request_input_tokens=1)
    strategy.user_turns.max_summary_input_tokens = limit

    await strategy(messages)

    assert summarizer.requests
    for prompt, body in summarizer.requests:
        assert summary_input_tokens(prompt, body, tokenizer=TOKENIZER) <= limit
    if fits:
        sent = summarizer.requests[0][1]
        code = _code_of(sent)
        assert sent == transcript.replace(_REQUEST_CODE, code)
        assert any(
            {"CODE-0000", "CODE-0001"} <= set(_CODE.findall(m.text)) for m in _written(messages)
        )
    else:
        assert (
            f"group_tokens={TOKENIZER.count_tokens(transcript)} request_tokens={tokens} limit={limit}"
            in caplog.text
        )
        assert all(
            "CODE-0000" not in body and "CODE-0001" not in body for _, body in summarizer.requests
        )
        assert "CODE-0002" in summarizer.requests[0][1]


@pytest.mark.parametrize(("write_seconds", "chain_seconds"), [(1.0, None), (30.0, 1.0)])
async def test_write_deadline_cancels_an_outstanding_request_and_keeps_completed_records(
    write_seconds: float, chain_seconds: float | None
) -> None:
    cancelled = asyncio.Event()

    class Stalling(_Summarizer):
        async def get_response(self, messages: list[Message], **kwargs: Any) -> Any:
            if self.requests:
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    cancelled.set()
                    raise
            return await super().get_response(messages, **kwargs)

    messages = _history()
    summarizer = Stalling(rewrite=_record_of)
    strategy = _stopped(
        summarizer,
        budget=_budget(),
        chain_seconds=chain_seconds,
        record_write_seconds=write_seconds,
    )
    _size(messages)
    first_group = next(iter(unique_tool_groups(messages).values()))
    strategy.user_turns.max_summary_input_tokens = summary_input_tokens(
        record_prompt(_REQUEST_CODE),
        tool_transcript(messages, [first_group], _REQUEST_CODE),
        tokenizer=TOKENIZER,
    )
    await asyncio.wait_for(strategy(messages), 10)

    assert cancelled.is_set()
    assert strategy.records_written == len(_written(messages)) == 1
    assert _size(messages) <= _budget()
    assert strategy.chain_timeouts == int(chain_seconds is not None)


@pytest.mark.parametrize("stopped", [False, True])
async def test_nothing_is_asked_while_recall_runs_or_with_the_option_off(
    stopped: bool, caplog: pytest.LogCaptureFixture
) -> None:
    """A session that may still get a record from its model, or opted out, sheds as before."""
    messages = _history()
    summarizer = _Summarizer(rewrite=_record_of)
    strategy = (
        _stopped(summarizer, budget=_budget(), summarizer_records=False)
        if stopped
        else _strategy(summarizer, budget=_budget(), policy="shed")
    )

    with caplog.at_level(logging.WARNING, logger="maf_compaction._composed"):
        await strategy(messages)

    assert summarizer.requests == []
    assert _SHED in caplog.text
    assert not _written(messages)
    assert strategy.records_written == 0


async def test_the_record_is_put_back_on_a_later_list_without_asking_again() -> None:
    """The stored history is passed without the record, and gets the same one back."""
    original = _history()
    summarizer = _Summarizer(rewrite=_record_of)
    strategy = _stopped(summarizer, budget=_budget())
    sent = copy.deepcopy(original)
    await strategy(sent)
    records = _written(sent)
    asked = len(summarizer.requests)
    assert records, "the premise: a record was written"

    stored = copy.deepcopy(original)
    await strategy(stored)
    again = copy.deepcopy(stored)
    await strategy(again)

    assert len(summarizer.requests) == asked, "nothing asked for the later lists"
    for later in (stored, again):
        replayed = [m for m in later if _is_written_record(m)]
        assert [m.message_id for m in replayed] == [m.message_id for m in records]
        assert [m.text for m in replayed] == [m.text for m in records]
        assert all(
            m.additional_properties[RECORD_WRITER_KEY] == RECORD_WRITER_SUMMARIZER for m in replayed
        )
        assert _sent_text(later) == _sent_text(sent)


@pytest.mark.parametrize("host_type", [_Rebuilding, _Keeping])
async def test_every_call_of_a_run_is_sent_each_record_once(host_type: Any) -> None:
    """Across a run's calls the records stay as written, whichever list the host hands."""
    summarizer = _Summarizer(rewrite=_record_of)
    budget = _budget()
    strategy = _stopped(summarizer, budget=budget)
    host = host_type(_history())
    modes: list[str] = []
    recorded: list[str] = []

    for call in range(6):
        handed = host.hand()
        await strategy.compact_before(handed, options={})
        modes.append(strategy._pass_outcome)
        ids = [str(m.message_id) for m in handed if _is_written_record(m)]
        assert len(ids) == len(set(ids)) == strategy.records_written
        assert ids[: len(recorded)] == recorded, "a record once sent is sent again unchanged"
        recorded = ids
        assert _size(handed) <= budget
        host.answered(call)

    assert recorded, "the premise: records were written"
    assert modes[1:] == ["incremental"] * 5, "the carried list is continued, records and all"
    bodies = [body for _, body in summarizer.requests]
    asked = [code for body in bodies for code in _asked(body)]
    assert len(asked) == len(set(asked)), "no tool group is sent to the summarizer twice"


async def test_another_process_resumes_from_the_stored_view_without_asking() -> None:
    """A middleware that gave up on its model stops recall, and the stored view holds the record."""
    summarizers: list[_Summarizer] = []
    budget = _budget()

    def build() -> CompactionStack:
        summarizers.append(_Summarizer(rewrite=_record_of))
        strategy = _strategy(summarizers[-1], budget=budget, policy="shed")
        gate = RecallGate()
        recall = ToolResultRecallMiddleware(
            max_input_tokens=budget, tokenizer=TOKENIZER, arm=gate.arm, disarm=gate.disarm
        )
        recall._disable_pin("ignored")
        return CompactionStack(strategy, gate, recall)

    store = InMemoryViewStore()
    session = AgentSession(session_id="moved")
    host = _Rebuilding(_history())
    first = SessionCompactionRegistry(build, view_store=store)
    await _pass(first, session, host.hand())
    host.answered(1)
    expected = await _pass(first, session, host.hand())
    assert summarizers[0].requests, "the premise: the first process wrote records"

    second = SessionCompactionRegistry(build, view_store=store)
    sent = await _pass(second, session, host.hand())

    assert sent == expected
    assert summarizers[1].requests == []


async def test_a_restored_session_puts_the_record_back() -> None:
    """The record is part of the session's state, so another process replays it."""
    original = _history()
    budget = _budget()
    first = _stopped(_Summarizer(rewrite=_record_of), budget=budget)
    sent = copy.deepcopy(original)
    await first(sent)
    state = copy.deepcopy(first.session_state())
    assert state["written_records"], "the premise: a record was written"

    summarizer = _Summarizer(rewrite=_record_of)
    second = _stopped(summarizer, budget=budget)
    second.restore_session_state(state)
    stored = copy.deepcopy(original)
    await second(stored)

    assert summarizer.requests == []
    assert _sent_text(stored) == _sent_text(sent)
    assert second.session_state()["written_records"] == state["written_records"]


async def test_written_records_merge_like_any_other_and_the_merge_replays() -> None:
    """The chain merges summarizer-written records, and a later list gets the merged one."""
    original = _history(24)
    budget = _size(copy.deepcopy(original)) // 3
    every_code = {f"CODE-{index:04d}" for index in range(24)}

    def strategy_for(summarizer: _Summarizer) -> Any:
        strategy = _strategy(summarizer, budget=budget, policy="shed", share=0.1)
        strategy.tool_results._recall_disabled = lambda: True
        return strategy

    summarizer = _Summarizer(
        rewrite=_record_of, merge=lambda body: " ".join(_RECORD_LINE.findall(body))
    )
    first = strategy_for(summarizer)
    sent = copy.deepcopy(original)
    await first(sent)

    assert first.records_written >= 2, "the premise: several records were written"
    assert first.records_merged >= 1, "the premise: and then merged"
    assert _codes_sent(sent) == every_code
    assert len(_written(sent)) < first.records_written
    asked = len(summarizer.requests)

    stored = copy.deepcopy(original)
    await first(stored)
    assert len(summarizer.requests) == asked
    assert _sent_text(stored) == _sent_text(sent)

    idle = _Summarizer()
    second = strategy_for(idle)
    second.restore_session_state(copy.deepcopy(first.session_state()))
    restored = copy.deepcopy(original)
    await second(restored)
    assert idle.requests == []
    assert _sent_text(restored) == _sent_text(sent)


async def test_a_record_that_covers_nothing_is_refused_and_not_asked_for_again(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An answer quoting none of the values replaces nothing, and its groups go to the shed."""
    original = _history()
    summarizer = _Summarizer(rewrite=lambda body: "The lookups succeeded.")
    strategy = _stopped(summarizer, budget=_budget())
    messages = copy.deepcopy(original)

    with caplog.at_level(logging.WARNING, logger="maf_compaction._composed"):
        await strategy(messages)

    asked = len(summarizer.requests)
    assert asked == 1
    assert len(_asked(summarizer.requests[0][1])) < _GROUPS - 2
    assert "refused a summarizer-written record" in caplog.text
    assert _SHED in caplog.text, "the overflow policy still fits the prompt"
    assert not _written(messages)
    assert strategy.records_written == 0
    assert "written_records" not in strategy.session_state()

    await strategy(copy.deepcopy(original))
    assert len(summarizer.requests) == asked, "the refused groups are not sent twice"


async def test_groups_an_answer_leaves_out_stay_for_the_shed() -> None:
    """Only the groups whose values the record quotes are dropped behind it."""
    messages = _history()
    kept = {f"CODE-{index:04d}" for index in range(1, _GROUPS, 2)}
    summarizer = _Summarizer(
        rewrite=lambda body: " ".join(
            f"lookup_{int(code[-4:])} returned {code}."
            for code in sorted(set(_CODE.findall(body)) & kept)
        )
    )
    strategy = _stopped(summarizer, budget=_budget())

    await strategy(messages)

    recorded = {code for record in _written(messages) for code in _CODE.findall(record.text)}
    assert recorded and recorded <= kept
    for message in messages:
        if message.role != "tool":
            continue
        (code,) = _CODE.findall(str(message.contents[0].result))
        reason = message.additional_properties.get(EXCLUDE_REASON_KEY)
        assert (reason == RECORD_ANCHOR_EXCLUDE_REASON) == (code in recorded), (code, reason)
    assert strategy.session_state()["unwritten_groups"], "the others are not asked for again"


async def test_a_session_without_a_written_record_keeps_its_state_and_fingerprint() -> None:
    """The state gains its keys only once a record is written, and the default its old digest."""
    summarizer = _Summarizer()
    default = _strategy(summarizer, budget=10_000, policy="shed")
    assert default.summarizer_records
    assert "written_records" not in default.session_state()
    assert "unwritten_groups" not in default.session_state()

    off = _stopped(summarizer, budget=10_000, summarizer_records=False)
    on = _stopped(summarizer, budget=10_000, summarizer_records=True)
    assert not off.summarizer_records
    assert on.configuration_fingerprint() != off.configuration_fingerprint()
    assert "summarizer_records" not in vars(on), "the default adds no public setting"
    shorter = _stopped(summarizer, budget=10_000, record_write_seconds=1)
    assert shorter.configuration_fingerprint() != on.configuration_fingerprint()
    worker = _stopped(summarizer, budget=10_000, worker_record_write_seconds=1)
    assert worker.configuration_fingerprint() != on.configuration_fingerprint()


@pytest.mark.parametrize("seconds", [0, -1, True, float("inf"), float("nan")])
@pytest.mark.parametrize("setting", ["record_write_seconds", "worker_record_write_seconds"])
def test_record_write_seconds_must_be_positive_and_finite(seconds: float, setting: str) -> None:
    with pytest.raises(ValueError, match=setting):
        _stopped(_Summarizer(), budget=10_000, **{setting: seconds})


def test_a_group_is_keyed_by_its_calls_and_a_reused_call_id_keys_none() -> None:
    """The key survives a result rewritten in place; two groups sharing call ids have none."""
    messages = _history(3)
    _size(messages)
    before = unique_tool_groups(messages)
    assert len(before) == 3
    messages[3].contents[0].result = "shortened"
    assert unique_tool_groups(messages).keys() == before.keys()

    messages[4:4] = _tool_group(0)
    _size(messages)
    assert len(unique_tool_groups(messages)) == 2
    group = next(iter(before.values()))
    assert tool_group_key(messages, group) not in unique_tool_groups(messages)
    assert TOKENIZER.count_tokens(DEFAULT_SUMMARIZER_RECORD_PROMPT) > 0


def test_a_lone_calls_result_is_followed_by_the_values_to_quote() -> None:
    """A summarizer cannot tell which tokens of a long result the coverage check looks for."""

    def lone(result: str) -> list[Message]:
        call = {"type": "function_call", "call_id": "a", "name": "read", "arguments": "{}"}
        return [
            Message(role="assistant", contents=[call]),
            Message(
                role="tool",
                contents=[{"type": "function_result", "call_id": "a", "result": result}],
            ),
        ]

    span = {"start_index": 0, "end_index": 1}
    valued = lone("Released as 7.10.0 and tracked under CODE-0001.")

    values = f"Values to quote for this call ({_REQUEST_CODE}):"
    request = write_transcript(valued, [span], TOKENIZER, 10_000, _REQUEST_CODE)

    assert request.endswith(f"\n{values} 7.10.0 CODE-0001")
    plain = write_transcript(lone("It scales on demand."), [span], TOKENIZER, 10_000, _REQUEST_CODE)
    assert "Values to quote" not in plain
    bare = tool_transcript(valued, [span], _REQUEST_CODE)
    limit = summary_input_tokens(record_prompt(_REQUEST_CODE), bare, tokenizer=TOKENIZER)
    unlisted = write_transcript(valued, [span], TOKENIZER, limit, _REQUEST_CODE)
    assert unlisted == bare, "left out without room"


def test_parallel_calls_are_paired_with_their_results_by_call_id() -> None:
    """Which call returned what is in the request, so swapping the results changes it."""

    def group(first: str, second: str) -> list[Message]:
        return [
            Message(
                role="assistant",
                contents=[
                    {"type": "function_call", "call_id": "a", "name": "read", "arguments": "{}"},
                    {"type": "function_call", "call_id": "b", "name": "read", "arguments": "{}"},
                ],
            ),
            Message(
                role="tool",
                contents=[
                    {"type": "function_result", "call_id": first, "result": "CODE-0001"},
                    {"type": "function_result", "call_id": second, "result": "CODE-0002"},
                ],
            ),
        ]

    span = {"start_index": 0, "end_index": 1}
    straight = tool_transcript(group("a", "b"), [span], _REQUEST_CODE)
    swapped = tool_transcript(group("b", "a"), [span], _REQUEST_CODE)
    assert straight != swapped
    first, second = (f"{number}:{_REQUEST_CODE}]" for number in (1, 2))
    assert f"[call {first} read" in straight
    assert f"[result of call {first}\nCODE-0001\n[end of result of call {first}" in straight
    assert f"[result of call {second}\nCODE-0001\n[end of result of call {second}" in swapped
    hinted = write_transcript(group("a", "b"), [span], TOKENIZER, 10_000, _REQUEST_CODE)
    values = f"Values to quote for this call ({_REQUEST_CODE}):"
    assert f"[end of result of call {first}\n{values} CODE-0001\n" in hinted
    assert f"[end of result of call {second}\n{values} CODE-0002" in hinted
    limit = summary_input_tokens(record_prompt(_REQUEST_CODE), straight, tokenizer=TOKENIZER)
    assert write_transcript(group("a", "b"), [span], TOKENIZER, limit, _REQUEST_CODE) == straight
    lone = _tool_group(7)
    assert "call7" not in tool_transcript(lone, [span], _REQUEST_CODE), "a lone call needs no id"

    assert tool_group_key(group("a", "b"), span) == tool_group_key(group("b", "a"), span)
    assert passed_over_key(group("a", "b"), span) != passed_over_key(group("b", "a"), span)
    joined, apart = group("a", "b"), group("a", "b")
    joined[1].contents[0].result, joined[1].contents[1].result = "CODE-0001 CODE", "-0002"
    apart[1].contents[0].result, apart[1].contents[1].result = "CODE-0001 ", "CODE-0002"
    assert passed_over_key(joined, span) != passed_over_key(apart, span)


def test_a_record_reading_like_another_is_still_put_back() -> None:
    """Two batches answered alike are two records: one on the list does not stand for both."""
    strategy = _stopped(_Summarizer(), budget=10_000)
    messages = _history(6)
    _size(messages)
    keys = list(unique_tool_groups(messages))
    text = "lookup_1 returned CODE-0001. lookup_3 returned CODE-0003."
    first, second = (SummarizerRecord(keys[index], text) for index in (1, 3))
    assert first.record_id != second.record_id
    strategy._written_records = {first.anchor: first, second.anchor: second}
    stored = first.message()
    stored.message_id = None
    messages.insert(6, stored)

    assert strategy._replay_written_records(messages)

    written = [m for m in messages if _is_written_record(m)]
    assert [m.additional_properties[LINEAGE_KEY] for m in written] == [
        first.lineage,
        second.lineage,
    ], "the second is put back, and the first, stored without its id, is not put back twice"
    assert not strategy._replay_written_records(messages)


async def test_a_snapshot_holding_a_written_record_takes_the_newer_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A release that cannot read the records refuses the snapshot rather than dropping them."""
    budget = _budget()

    def stack(summarizer: _Summarizer) -> CompactionStack:
        strategy = _stopped(summarizer, budget=budget)
        gate = RecallGate()
        recall = ToolResultRecallMiddleware(
            max_input_tokens=budget, tokenizer=TOKENIZER, arm=gate.arm, disarm=gate.disarm
        )
        recall._disable_pin("ignored")
        return CompactionStack(strategy, gate, recall)

    first = stack(_Summarizer(rewrite=_record_of))
    before = first.to_dict()
    assert before["version"] == SNAPSHOT_VERSION_WITHOUT_WRITTEN_RECORDS
    assert "written_records" not in before["strategy"]

    await first.strategy(_history())
    snapshot = copy.deepcopy(first.to_dict())
    assert snapshot["version"] == 20
    assert snapshot["strategy"]["written_records"]

    second = stack(_Summarizer())
    with monkeypatch.context() as patch:
        patch.setattr("maf_compaction._session.SNAPSHOT_VERSION", 19)
        with pytest.raises(ValueError, match="Unsupported compaction state"):
            second.restore(snapshot)
    second.restore(json.loads(json.dumps(snapshot)))
    assert second.to_dict() == snapshot

    legacy = copy.deepcopy(snapshot)
    del legacy["strategy"]["decisions"]["records"]["covered"]
    legacy["version"] = 18
    with monkeypatch.context() as patch:
        patch.setattr("maf_compaction._session.SNAPSHOT_VERSION", 17)
        with pytest.raises(ValueError, match="Unsupported compaction state"):
            second.restore(legacy)
    second.restore(legacy)
    assert second.to_dict() == legacy
    legacy["version"] = 12
    for record in legacy["strategy"]["written_records"]:
        del record["source_calls"], record["source_digest"]
    second.restore(legacy)
    assert second.to_dict() == legacy


def _identified_group(index: int, call_id: str, code: str) -> list[Message]:
    """A tool group whose call carries the provider's own id beside a reused call id."""
    return [
        Message(
            role="assistant",
            contents=[
                {
                    "type": "function_call",
                    "id": f"fc_{index}",
                    "call_id": call_id,
                    "name": "lookup",
                    "arguments": "{}",
                }
            ],
            message_id=f"c{index}",
        ),
        Message(
            role="tool",
            contents=[
                {
                    "type": "function_result",
                    "call_id": call_id,
                    "result": f"code={code} " + "x" * 400,
                }
            ],
            message_id=f"r{index}",
        ),
    ]


async def test_groups_that_reuse_one_call_id_get_no_record_though_each_call_has_its_own_id() -> (
    None
):
    """A provider that numbers every call ``call_0`` gives its groups one key: none is offered.

    The id the framework gives each call is minted per run, so it cannot tell the groups apart
    in a later turn's list; what no list can tell apart, no record is written for.
    """
    original = _history(0)
    closing = original.pop()
    for index in range(_GROUPS):
        original += _identified_group(index, "call_0", f"CODE-{index:04d}")
    original.append(closing)
    _size(original)
    assert unique_tool_groups(original) == {}
    summarizer = _Summarizer()
    strategy = _stopped(summarizer, budget=_size(copy.deepcopy(original)) * 2 // 3)
    sent = copy.deepcopy(original)
    await strategy(sent)

    assert strategy.records_written == 0
    assert not any(_is_written_record(message) for message in sent)


def _prose_anchor(own: str | None, result: str) -> list[Message]:
    """Four groups whose third returns prose with no value to tell it by, its call id ``own``."""
    messages = _history(4)
    messages[6].contents[0].id = own
    messages[7].contents[0].id = own
    messages[7].contents[0].result = result
    _size(messages)
    return messages


def test_a_record_is_not_put_behind_a_later_call_that_reuses_its_anchors_calls_under_another_id() -> (
    None
):
    """The anchor is gone and a later call reuses its call id and tool: its own id tells it apart."""
    original = _prose_anchor("af-call-first", "Deployment is prohibited in this region.")
    anchor = list(unique_tool_groups(original))[2]
    record = SummarizerRecord(anchor, "lookup_2: deployment is prohibited.", ("lookup_2",))
    record.remember_inputs(original, [unique_tool_groups(original)[anchor]])
    assert record.occurrences == (("call2", ("af-call-first",)),)

    def replays(messages: list[Message]) -> bool:
        strategy = _stopped(_Summarizer(), budget=10_000)
        strategy._written_records = {anchor: SummarizerRecord.from_dict(record.to_dict())}
        return bool(strategy._replay_written_records(messages))

    later = _prose_anchor("af-call-later", "Deployment is permitted in this region.")
    assert anchor in unique_tool_groups(later), "the premise: the same calls, another occurrence"
    assert not replays(later)
    assert not any(_is_written_record(message) for message in later)

    assert replays(_prose_anchor("af-call-first", "Deployment is prohibited in this region."))
    rebuilt = _prose_anchor(None, "Deployment is prohibited in this region.")
    assert replays(rebuilt), "a list rebuilt without the run's ids is matched by its calls"


def test_a_later_call_under_another_id_is_told_apart_though_another_call_of_its_group_has_none():
    """Ids are compared call id by call id, so one call without an id hides no other's conflict."""

    def two_calls(own: str | None, result: str) -> list[Message]:
        messages = _prose_anchor(own, result)
        messages[6].contents.append(
            Content.from_function_call(call_id="call2b", name="lookup_2b", arguments="{}")
        )
        messages[7].contents.append(Content.from_function_result(call_id="call2b", result="ok"))
        messages[6].contents[1].id = "af-call-second"
        _size(messages)
        return messages

    original = two_calls("af-call-first", "Deployment is prohibited in this region.")
    anchor = list(unique_tool_groups(original))[2]
    record = SummarizerRecord(anchor, "lookup_2: deployment is prohibited.", ("lookup_2",))
    record.remember_inputs(original, [unique_tool_groups(original)[anchor]])
    later = two_calls("af-call-later", "Deployment is permitted in this region.")
    later[6].contents[1].id = None
    group = unique_tool_groups(later)[anchor]

    assert record.another_occurrence(later, group)
    assert not record.another_occurrence(original, unique_tool_groups(original)[anchor])


def test_a_record_is_not_put_behind_another_call_that_took_its_anchors_identity() -> None:
    """The anchor is gone and a later call reuses its ids: the record does not follow it."""
    strategy = _stopped(_Summarizer(), budget=10_000)
    messages = _history(4)
    _size(messages)
    anchor = list(unique_tool_groups(messages))[2]
    record = SummarizerRecord(anchor, "lookup_2 returned CODE-0002.", ("lookup_2",))
    strategy._written_records = {anchor: record}

    reused = copy.deepcopy(messages)
    reused[7].contents[0].result = "code=CODE-9999 " + "x" * 400
    _size(reused)
    assert anchor in unique_tool_groups(reused), "the premise: the same calls, other results"
    assert not strategy._replay_written_records(reused)
    assert not any(_is_written_record(m) for m in reused)

    assert strategy._replay_written_records(messages)
    assert _is_written_record(messages[8]), "behind the group it was written from"


def test_a_record_accepted_on_coverage_shared_with_another_is_put_back() -> None:
    """Two records cover the anchor between them, and both come back on a rebuilt list."""
    strategy = _stopped(_Summarizer(), budget=10_000)
    messages = _history(4)
    messages[7].contents[0].result = "AA-1111 BB-2222 CC-3333 DD-4444 " + "x" * 400
    _size(messages)
    keys = list(unique_tool_groups(messages))
    groups = unique_tool_groups(messages)
    older = SummarizerRecord(keys[1], "lookup_1 returned CODE-0001, AA-1111 and BB-2222.")
    text = "lookup_2 returned CC-3333 and DD-4444."
    assert not strategy.tool_results.quotes_group(messages, groups[keys[2]], text), "not alone"
    standing = copy.deepcopy(messages)
    standing.insert(int(groups[keys[1]]["end_index"]) + 1, older.message())
    _size(standing)
    placed = unique_tool_groups(standing)[keys[2]]
    assert strategy._accept_written_record(standing, [placed], text, incomplete=False)[0] == 1
    newer = strategy._written_records[keys[2]]
    shared = newer.shared
    assert shared == ("AA-1111", "BB-2222")
    assert SummarizerRecord.from_dict(newer.to_dict()).shared == shared
    assert "shared" not in older.to_dict()
    strategy._written_records = {older.anchor: older, newer.anchor: newer}

    assert strategy._replay_written_records(messages)

    written = [m.additional_properties[LINEAGE_KEY] for m in messages if _is_written_record(m)]
    assert written == [older.lineage, newer.lineage]


async def test_a_passed_over_group_does_not_silence_a_later_call_reusing_its_ids() -> None:
    """Refused groups stay refused across a restore; the same call ids with new results ask."""
    original = _history()
    refusing = _Summarizer(rewrite=lambda body: "The lookups succeeded.")
    first = _stopped(refusing, budget=_budget())
    await first(copy.deepcopy(original))
    assert first.records_written == 0 and first.session_state()["unwritten_groups"]

    same = _Summarizer(rewrite=_record_of)
    second = _stopped(same, budget=_budget())
    second.restore_session_state(copy.deepcopy(first.session_state()))
    await second(copy.deepcopy(original))
    assert same.requests == [], "the premise: the groups it refused are not sent again"

    reused = copy.deepcopy(original)
    for message in reused:
        if any(content.type.startswith("function_") for content in message.contents):
            message.message_id = f"later-{message.message_id}"
        for content in message.contents:
            if content.type == "function_result":
                content.result = str(content.result).replace("CODE-0", "CODE-9")
    assert unique_tool_groups(reused).keys() == unique_tool_groups(original).keys()
    asked = _Summarizer(rewrite=_record_of)
    third = _stopped(asked, budget=_budget())
    third.restore_session_state(copy.deepcopy(first.session_state()))
    await third(reused)

    assert asked.requests, "other results under the same call ids are asked for"
    assert third.records_written >= 1


def test_another_saved_record_does_not_vouch_for_a_reused_identity() -> None:
    """A record whose own anchor is trimmed away quotes the new values: the old one stays off."""
    strategy = _stopped(_Summarizer(), budget=10_000)
    messages = _history(4)
    _size(messages)
    keys = list(unique_tool_groups(messages))
    stale = SummarizerRecord(keys[2], "lookup_2 returned CODE-0002.")
    other = SummarizerRecord(keys[3], "lookup_3 returned CODE-0003 and CODE-9999.")
    strategy._written_records = {stale.anchor: stale, other.anchor: other}

    trimmed = copy.deepcopy(messages)
    del trimmed[8:10]
    trimmed[7].contents[0].result = "code=CODE-9999 " + "x" * 400
    _size(trimmed)
    present = unique_tool_groups(trimmed)
    assert stale.anchor in present and other.anchor not in present, "the premise"

    assert not strategy._replay_written_records(trimmed)
    assert not any(_is_written_record(m) for m in trimmed)


def _large_history(groups: int = 16) -> list[Message]:
    messages = _history(0)
    for index in range(groups):
        messages[-1:-1] = _tool_group(index, chars=19_500)
    _size(messages)
    return messages


@pytest.mark.parametrize(
    ("cap", "expected"), [(None, 16), (1, 1), (4096, 4), (8192, 8), (16384, 16)]
)
async def test_first_write_sizes_whole_groups_for_the_output_cap(
    cap: int | None, expected: int
) -> None:
    model = _Summarizer(rewrite=_record_of)
    strategy = _stopped(model, budget=180_000, record_write_seconds=60)
    strategy.user_turns.summary_options = {} if cap is None else {"max_tokens": cap}
    messages = _large_history()

    assert await strategy._write_records(messages, None)

    assert [len(_asked(body)) for _, body in model.requests] == [expected] * (16 // expected)
    assert [code for _, body in model.requests for code in _asked(body)] == [
        f"CODE-{i:04d}" for i in range(16)
    ]
    assert "unwritten_groups" not in strategy.session_state()
    assert "record_write_deadlines" not in strategy.session_state()


class _MeteredWriter(_Summarizer):
    def __init__(self, output: int, *, finish: str = "stop", refuse: bool = False) -> None:
        super().__init__(rewrite=None if refuse else _record_of)
        self.output = output
        self.finish = finish

    async def get_response(self, messages: list[Message], **kwargs: Any) -> ChatResponse:
        response = await super().get_response(messages, **kwargs)
        response.finish_reason = self.finish
        response.usage_details = UsageDetails(
            output_token_count=self.output, reasoning_output_token_count=self.output // 2
        )
        return response


@pytest.mark.parametrize(("output", "expected"), [(2_000, 9), (8_100, 7)])
async def test_worker_learns_from_a_complete_write_and_the_session_resumes_it(
    output: int, expected: int
) -> None:
    model = _MeteredWriter(output)
    strategy = _stopped(model, budget=180_000)
    strategy.user_turns.summary_options = {"max_tokens": 8192}
    worker = strategy._record_worker(180_000, lambda *_: None, lambda: True)
    prepared: list[PreparedWrite] = []
    assert await worker._write_records(_large_history(8), None, ready=prepared.append)
    assert len(prepared) == 1
    assert "record_write_deadlines" not in strategy.session_state()
    strategy._remember_record_search(worker)

    restored = _stopped(model, budget=180_000)
    restored.user_turns.summary_options = {"max_tokens": 8192}
    restored.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    for current in (worker, strategy, restored):
        batch, _, _ = current._unrecorded_batch(_large_history(), set())
        assert len(batch) == expected

    restored.user_turns._summary_options_disabled = True
    batch, _, _ = restored._unrecorded_batch(_large_history(), set())
    assert len(batch) == 16


@pytest.mark.parametrize("reason", ["cut", "refused", "uncapped", "no usage"])
async def test_only_complete_accepted_capped_writes_with_usage_teach_the_ratio(reason: str) -> None:
    model = _MeteredWriter(
        0 if reason == "no usage" else 2_000,
        finish="length" if reason == "cut" else "stop",
        refuse=reason == "refused",
    )
    strategy = _stopped(model, budget=180_000)
    strategy.user_turns.summary_options = {} if reason == "uncapped" else {"max_tokens": 8192}
    assert await strategy._write_records(_large_history(8), None) == (reason != "refused")
    if reason == "cut":
        assert [len(_asked(body)) for _, body in model.requests] == [8, 1]
        assert strategy._write_deadlines.max_groups == 4
    else:
        assert len(model.requests) == 1
    assert strategy._write_deadlines.output_ratio == 1 / 6


class _CutPast(_Summarizer):
    """Answers a request for more than ``holds`` groups as cut off at the output limit."""

    def __init__(self, holds: int, *, keeps: int) -> None:
        super().__init__(rewrite=_record_of)
        self.holds = holds
        self.keeps = keeps

    @property
    def sizes(self) -> list[int]:
        return [len(set(_CODE.findall(body))) for _, body in self.requests]

    async def get_response(self, messages: list[Message], **kwargs: Any) -> Any:
        response = await super().get_response(messages, **kwargs)
        if self.sizes[-1] > self.holds:
            lines = _RECORD_LINE.findall(response.messages[0].text)[: self.keeps]
            response.messages[0] = Message(role="assistant", contents=[" ".join([*lines, "CO"])])
            response.finish_reason = "length"
        return response


@pytest.mark.parametrize("keeps", [0, 1])
async def test_a_cut_answer_halves_the_next_request_and_its_groups_are_asked_for_again(
    keeps: int, caplog: pytest.LogCaptureFixture
) -> None:
    """A batch too large for one answer is split, whether the cut answer covered a group or not."""
    messages = _history()
    summarizer = _CutPast(2, keeps=keeps)
    strategy = _stopped(summarizer, budget=_budget())

    with caplog.at_level(logging.INFO, logger="maf_compaction._composed"):
        await strategy(messages)

    first, second = summarizer.sizes[:2]
    assert first > 2 and second == (first + 1) // 2
    assert all(later <= second for later in summarizer.sizes[1:])
    assert summarizer.sizes[-1] <= 2, "the requests reach a size the answer holds"
    assert "was cut off at the output limit" in caplog.text
    assert "refused a summarizer-written record" not in caplog.text
    assert len(_written(messages)) > keeps
    state = strategy.session_state()
    assert "unwritten_groups" not in state

    restored = _stopped(_Summarizer(), budget=_budget())
    restored.restore_session_state(state)
    assert restored._write_deadlines.max_groups == strategy._write_deadlines.max_groups == 2


async def test_an_answer_cut_for_a_single_group_is_a_refusal_and_ends_the_requests(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Halving stops at one group: cut again, that group is not asked for twice."""
    original = _history()
    summarizer = _CutPast(0, keeps=0)
    strategy = _stopped(summarizer, budget=_budget())

    with caplog.at_level(logging.WARNING, logger="maf_compaction._composed"):
        await strategy(copy.deepcopy(original))

    sizes = summarizer.sizes
    assert sizes[-1] == 1 and sizes == sorted(sizes, reverse=True)
    assert all(after == (before + 1) // 2 for before, after in zip(sizes, sizes[1:], strict=False))
    assert "refused a summarizer-written record for 1 tool groups" in caplog.text
    assert len(strategy.session_state()["unwritten_groups"]) == 1
    first = summarizer.requests[-1][1]

    await strategy(copy.deepcopy(original))
    assert all(body != first for _, body in summarizer.requests[len(sizes) :])


def test_written_record_replays_behind_a_host_excluded_anchor() -> None:
    strategy = _stopped(_Summarizer(), budget=10_000)
    messages = _history(6)
    _size(messages)
    key, span = list(unique_tool_groups(messages).items())[3]
    accepted = SummarizerRecord(key, "lookup_1 returned CODE-0001. lookup_3 returned CODE-0003.")
    strategy._written_records = {key: accepted}
    for message in messages[span["start_index"] : span["end_index"] + 1]:
        set_excluded(message, excluded=True, reason=HOST_EXCLUSION)
    assert strategy._replay_written_records(messages)
    assert _written(messages)[0].message_id == accepted.record_id
