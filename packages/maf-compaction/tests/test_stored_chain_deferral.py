"""A stored pass may leave its summarizer work to a worker that outlives the run."""

import asyncio
import copy
import logging

import pytest
from agent_framework import AgentSession, Message, create_harness_agent, tool
from agent_framework._compaction import included_token_count
from test_background_record_merges import (
    OVER_BUDGET,
    ToolModel,
    over_budget_pass,
    running,
    tool_reply,
)
from test_record_budget import _history, _size, _strategy, _Summarizer, _tool_group
from test_session import TOKENIZER, build_stack
from test_summarizer_records import _SPLIT_INPUT, _record_of, _stopped
from test_summarizer_records import _history as _tool_history

from maf_compaction import (
    CompactionBudgetExceeded,
    CompactionMiddlewareProvider,
    SessionCompactionProvider,
    SessionCompactionRegistry,
    SessionToolResultRecallMiddleware,
    ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
    make_session_recall_tool,
    make_session_record_merge_middleware,
    observe_record_merges,
)
from maf_compaction._composed import (
    _BackgroundRequests,
    _before,
    _RecordMergeWork,
    _RetainedRequestExpired,
    _RunFinished,
)
from maf_compaction._session import _TurnSources
from maf_compaction._toolsummary import _is_written_record

pytestmark = pytest.mark.anyio


def bound(model, *, defer: bool):
    strategy = _strategy(model, budget=100_000, share=None, cap=None, policy="shed")
    work = _RecordMergeWork()
    work.defer_stored_chain = defer
    work.bind(strategy, None)
    return strategy, work


async def stored_pass(strategy, messages):
    """The stored-history pass on a list over the budget."""
    token = strategy._request_budget.set(OVER_BUDGET)
    try:
        return await strategy.compact_stored(messages)
    finally:
        strategy._request_budget.reset(token)


async def test_a_stored_pass_hands_its_chain_to_a_worker_and_leaves_the_list_whole():
    """With the option, the pass asks nothing, sheds nothing and starts the worker."""
    model = _Summarizer()
    messages = _history(4)
    events: list[tuple[str, str]] = []

    # Work captures its observer at creation. The worker can ask before compact_stored returns.
    with observe_record_merges(lambda phase, event, details: events.append((phase, event))):
        strategy, work = bound(model, defer=True)
        await stored_pass(strategy, messages)
        size = included_token_count(messages)
        await running(work)

    assert size > OVER_BUDGET, "left over the budget, with nothing shed for it"
    assert ("foreground", "stored_deferred") in events
    assert ("foreground", "chain_started") not in events
    assert ("foreground", "request_prepared") not in events
    assert events.count(("background", "response_received")) == len(model.requests)
    assert model.merges, "the worker asked what the pass left it"

    await over_budget_pass(strategy, messages)
    assert strategy.records_merged >= 1, "the next pass that sends applied the answers"
    await work.close()


async def test_a_stored_pass_keeps_its_chain_without_the_option():
    """Off by default: the pass merges in the foreground and holds its list to the budget."""
    model = _Summarizer()
    strategy, work = bound(model, defer=False)

    with pytest.raises(CompactionBudgetExceeded):
        await stored_pass(strategy, _history(4))

    assert model.merges
    assert work._task is None
    await work.close()


async def test_a_stored_pass_keeps_its_chain_while_a_tool_round_worker_runs():
    """A worker a tool round started admits nothing after the run, so the pass keeps its chain."""
    gate = asyncio.Event()

    class Held(_Summarizer):
        async def get_response(self, messages, **kwargs):
            await gate.wait()
            return await super().get_response(messages, **kwargs)

    strategy, work = bound(Held(), defer=True)
    messages = _history(4)
    await over_budget_pass_deferred(strategy, work, messages)
    await work.start(tool_reply())
    task = running(work)
    events: list[str] = []

    with (
        observe_record_merges(lambda phase, event, details: events.append(event)),
        pytest.raises(CompactionBudgetExceeded),
    ):
        await stored_pass(strategy, messages)

    assert "stored_deferred" not in events
    assert work._task is task
    gate.set()
    await work.close()


async def over_budget_pass_deferred(strategy, work, messages):
    """A per-call pass whose merges an earlier tool round left to the worker."""
    work.defer_merges = True
    await over_budget_pass(strategy, messages)


async def test_the_next_pass_waits_for_the_handed_over_worker(caplog):
    """A pass that sends waits for the answers the stored pass left its list over budget for."""
    gate = asyncio.Event()

    class Held(_Summarizer):
        async def get_response(self, messages, **kwargs):
            await gate.wait()
            return await super().get_response(messages, **kwargs)

    model = Held()
    strategy, work = bound(model, defer=True)
    messages = _history(4)
    await stored_pass(strategy, messages)
    assert not running(work).done()

    with caplog.at_level(logging.INFO, logger="maf_compaction"):
        sending = asyncio.ensure_future(over_budget_pass(strategy, messages))
        await asyncio.sleep(0.05)
        assert not sending.done(), "the pass waits while the worker's request is out"
        gate.set()
        await sending

    assert strategy.records_merged >= 1
    assert "for the record work the previous run's stored pass handed over" in caplog.text
    assert work._task is None
    assert not work.defer_merges, "what is still over is the foreground's again"
    await work.close()


async def test_per_call_passes_enforce_the_budget_after_a_handed_over_stored_pass():
    """Only the stored pass is let off the budget, not the passes after it."""
    strategy, work = bound(_Summarizer(), defer=True)
    messages = _history(4)

    await stored_pass(strategy, messages)
    await running(work)

    await over_budget_pass(strategy, messages)
    await over_budget_pass(strategy, messages)
    await work.close()


@pytest.mark.parametrize("admits_after_run", [False, True])
async def test_only_a_handed_over_worker_starts_requests_after_the_run(admits_after_run):
    """A tool round's worker finishes what it started; a stored pass's worker starts more."""
    requests = _BackgroundRequests(0.01, admits_after_run=admits_after_run)
    requests.finish_run()

    if not admits_after_run:
        assert requests.closed
        with pytest.raises(_RunFinished):
            async with requests.request(fallback_seconds=1.0):
                pass
        return

    assert not requests.closed
    async with requests.request(fallback_seconds=1.0):
        pass
    with pytest.raises(_RetainedRequestExpired):
        async with requests.request(fallback_seconds=1.0):
            await asyncio.sleep(1.0)


async def test_a_handed_over_worker_outlives_its_run_and_serves_the_next():
    """The run ends with the request still out; the next run's first pass gets its answer."""
    gate = asyncio.Event()

    class Held(_Summarizer):
        async def get_response(self, messages, **kwargs):
            await gate.wait()
            return await super().get_response(messages, **kwargs)

    model = Held()
    strategy, work = bound(model, defer=True)
    messages = _history(4)
    await stored_pass(strategy, messages)

    assert work.retain(), "kept for the next run, as the run middleware does at a run's end"
    assert strategy._background is None
    assert not model.merges
    gate.set()
    await running(work)
    assert model.merges, "asked after the run ended"

    work.bind(strategy, None)
    await over_budget_pass(strategy, messages)
    assert strategy.records_merged >= 1
    await work.close()


@pytest.mark.parametrize("defer", [False, True])
async def test_the_bundle_passes_the_option_to_each_runs_work(defer):
    registry = SessionCompactionRegistry(lambda: build_stack(budget=100_000))
    session = AgentSession()
    seen: list[bool] = []

    @tool
    async def lookup() -> str:
        """Look up one fact."""
        seen.append(registry._merge_work[session.session_id][1].defer_stored_chain)
        return "found"

    provider = SessionCompactionProvider(registry, tokenizer=TOKENIZER, before=False)
    agent = create_harness_agent(
        ToolModel(),
        name="stored-chain",
        disable_compaction=True,
        disable_file_memory=True,
        disable_web_search=True,
        disable_tool_auto_approval=True,
        context_providers=[
            provider,
            CompactionMiddlewareProvider(
                [SessionToolResultRecallMiddleware(registry, compact_before=True)]
            ),
        ],
        middleware=[make_session_record_merge_middleware(registry, defer_stored_chain=defer)],
        tools=[make_session_recall_tool(registry), lookup],
    )
    agent.context_providers.remove(provider)
    agent.context_providers.insert(1, provider)

    await agent.run(Message("user", ["Continue."], message_id="first"), session=session)

    assert seen == [defer]


async def test_the_stored_pass_of_a_registry_without_a_view_store_hands_over_too():
    """The registry's stored pass defers whether or not it keeps a persisted view."""
    registry = SessionCompactionRegistry(lambda: build_stack(budget=100_000))
    session = AgentSession()
    work = _RecordMergeWork()
    work.defer_stored_chain = True
    events: list[str] = []

    with registry.activate(session) as stack:
        strategy = stack.strategy
        assert isinstance(strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy)
        work.bind(strategy, None)
        token = strategy._request_budget.set(OVER_BUDGET)
        try:
            with observe_record_merges(lambda phase, event, details: events.append(event)):
                await registry._compact_stored(_history(4))
        finally:
            strategy._request_budget.reset(token)

    assert "stored_deferred" in events
    assert "chain_started" not in events
    await work.close()


@pytest.mark.parametrize("stored", [False, True])
async def test_a_handed_over_workers_record_writes_end_at_the_chain_deadline(stored):
    """Past the run nothing else ends its writes, so the chain deadline does from the start."""

    class Slow(_Summarizer):
        async def get_response(self, messages, **kwargs):
            await asyncio.sleep(0.1)
            return await super().get_response(messages, **kwargs)

    messages = _tool_history()
    model = Slow(rewrite=_record_of)
    strategy = _stopped(model, budget=_size(messages) + 60, chain_seconds=0.05)
    strategy.user_turns.max_summary_input_tokens = _SPLIT_INPUT
    work = _RecordMergeWork()
    work.bind(strategy, None)
    await strategy(messages)

    if stored:
        await work.start_stored()
    else:
        await work.start(tool_reply())
    await running(work)

    if stored:
        assert len(model.requests) == 1, "the deadline passed while the first write was out"
    else:
        assert len(model.requests) > 1, "a tool round's worker writes every batch, as before"
    await work.close()


_HANDED = 7


def _two_turns() -> list[Message]:
    """A turn of two tool groups as the host handed it with the next request, and that run."""
    run = [*_tool_group(2), *_tool_group(3)]
    return [*_tool_history(2), *run, Message("assistant", ["Compared."], message_id="answer")]


def _rebuilt_run(messages: list[Message], handed: int) -> list[Message]:
    """The list a host that rebuilds its history hands next: the run's messages under new ids."""
    rebuilt = copy.deepcopy(messages)
    for message in rebuilt[handed:]:
        if message.role in ("assistant", "tool"):
            message.message_id = f"rebuilt-{message.message_id}"
    return rebuilt


async def _handed_over_writes(
    handed_sources: int | None, following: list[Message] | None = None, *, stop_writes=False
) -> tuple[_Summarizer, list[Message]]:
    """Hand a stored pass's chain over, then pass the list a rebuilding host hands next."""
    messages = _two_turns()
    model = _Summarizer(rewrite=_record_of)
    strategy = _stopped(model, budget=_size(messages) + 60)
    strategy.user_turns.max_summary_input_tokens = _SPLIT_INPUT
    work = _RecordMergeWork()
    work.defer_stored_chain = True
    work.bind(strategy, None)
    await strategy(messages)

    token = strategy._request_budget.set(OVER_BUDGET)
    try:
        await strategy.stored_call(messages, handed_sources=handed_sources)
    finally:
        strategy._request_budget.reset(token)
    await running(work)

    if following is None:
        following = _rebuilt_run(_two_turns(), _HANDED)
    if stop_writes:
        strategy._summarizer_records = False
    await strategy(following)
    await work.close()
    return model, following


async def test_a_handed_over_worker_is_given_what_the_host_handed_the_turn():
    """#3498: the next run is handed the finished run in another form, and no answer fits it."""
    model, following = await _handed_over_writes(_HANDED)

    asked = " ".join(str(request) for request in model.requests)
    assert "CODE-0000" in asked and "CODE-0001" in asked, "the groups the turn was handed"
    assert "CODE-0002" not in asked and "CODE-0003" not in asked, "the run's own are not asked"
    assert len(model.requests) == 1
    written = [message for message in following if _is_written_record(message)]
    assert written, "and the records written for the handed groups are on the next list"


async def test_a_handed_over_worker_given_the_whole_list_writes_for_the_run_too():
    """Without the count the worker reads the run's groups, as a host that stores them needs."""
    model, _ = await _handed_over_writes(None)

    asked = " ".join(str(request) for request in model.requests)
    assert "CODE-0003" in asked


@pytest.mark.parametrize(
    ("covers_run", "mapped", "expected"),
    [(False, True, 6), (False, False, None), (True, True, None)],
)
async def test_the_registry_names_what_the_turn_was_handed(
    monkeypatch, covers_run, mapped, expected
):
    """Only a host whose run comes back in another form, and only a turn still counted."""
    registry = SessionCompactionRegistry(
        lambda: build_stack(budget=100_000), stored_view_covers_run=covers_run
    )
    session = AgentSession()
    registry._handed[session.session_id] = _TurnSources(6, mapped=mapped)
    seen: list[int | None] = []

    async def stored_call(self, messages, *, handed_sources=None):
        seen.append(handed_sources)
        return False

    monkeypatch.setattr(
        ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy, "stored_call", stored_call
    )
    with registry.activate(session):
        await registry._compact_stored(_history(4))

    assert seen == [expected]


def test_the_cut_finds_the_runs_first_message_in_a_copy_a_replay_put_in_its_place():
    """A replay commits shallow copies; a positional id like ``msg_7`` names nothing durable."""
    messages = _two_turns()
    for index, message in enumerate(messages):
        message.message_id = f"msg_{index}"
    until = messages[_HANDED]
    replayed = [copy.copy(message) for message in messages]

    assert _before(replayed, until) == replayed[:_HANDED]
    assert _before(messages, until) == messages[:_HANDED]
    assert _before(replayed, Message("assistant", ["Elsewhere."], message_id="msg_7")) == replayed


def _edited_run() -> list[Message]:
    """The rebuilt list with each of the run's results replaced since the write was prepared."""
    rebuilt = _rebuilt_run(_two_turns(), _HANDED)
    for message in rebuilt[_HANDED:]:
        for content in message.contents:
            if content.type == "function_result":
                content.result = f"{content.result} (replaced)"
    return rebuilt


def _without_run() -> list[Message]:
    """The next list of a host that dropped the finished run's tool rounds."""
    turns = _two_turns()
    return [*turns[:_HANDED], turns[-1]]


@pytest.mark.parametrize(
    ("following", "stop_writes", "expected"),
    [
        (_edited_run, False, "sources_edited"),
        (_without_run, False, "sources_unavailable"),
        (_two_turns, True, "writes_stopped"),
        (_two_turns, False, None),
    ],
    ids=["results-edited", "groups-gone", "writes-stopped", "same-list"],
)
async def test_a_prepared_write_the_pass_cannot_apply_is_counted_and_logged(
    caplog, following, stop_writes, expected
):
    """#3453: a summarizer answer paid for and dropped says so, as a discarded merge does."""
    events: list[str] = []

    def observe(phase, event, details):
        if event == "write_discarded":
            events.append(str(details.get("reason")))

    with (
        observe_record_merges(observe),
        caplog.at_level(logging.INFO, logger="maf_compaction"),
    ):
        _, applied = await _handed_over_writes(None, following(), stop_writes=stop_writes)

    lines = [
        r.getMessage() for r in caplog.records if "discarded a prepared record write" in r.message
    ]
    if expected is None:
        assert not events and not lines
        assert any(_is_written_record(message) for message in applied)
        return
    assert expected in events
    assert any(f": {expected} (groups=" in line for line in lines), lines
