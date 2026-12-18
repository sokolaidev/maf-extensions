"""#3358: the worker writes records before recall stops, where no ask has been answered yet."""

from copy import deepcopy

import pytest
from agent_framework import ChatContext, ChatResponse, Content, Message
from test_background_record_merges import running
from test_prompt_recall import recall
from test_record_budget import _size, _Summarizer, _tool_group
from test_record_write_shed_race import _grown, _send
from test_summarizer_records import _GROUPS, _record_of, _strategy, _written
from test_summarizer_records import _history as _write_history

from maf_compaction import make_recall_tool, observe_record_merges
from maf_compaction._background_records import BackgroundRecords
from maf_compaction._composed import _RecordMergeWork
from maf_compaction._preserve import stands_in
from maf_compaction._toolsummary import (
    PIN_REASON_PROMPT_CACHE,
    PIN_REASON_UNSUPPORTED,
    RECALL_TOOL_NAME,
    RECORD_MARKER,
    _is_written_record,
    build_record_message,
)

pytestmark = pytest.mark.anyio

ROOM = 60
REQUEST_TOKENS = 650
DEFERRED = ("write_deferred", "recall_unanswered")
DISCARDED = ("write_discarded", "writes_stopped")


def _unanswered(model: _Summarizer, *, budget: int):
    strategy = _strategy(model, budget=budget, policy="shed")
    strategy.tool_results._recall_unanswered = lambda: True
    strategy.user_turns.max_summary_input_tokens = REQUEST_TOKENS
    return strategy


def _answered(messages: list[Message], call: Message, result: Message) -> list[Message]:
    return [*deepcopy(messages[:-1]), call, result, deepcopy(messages[-1])]


async def _prepared(strategy, messages: list[Message], call: Message) -> _RecordMergeWork:
    work = _RecordMergeWork()
    work.bind(strategy, None)
    await strategy(messages)
    await work.start([call])
    if work._task is not None:
        await running(work)
    return work


def _observing(events: list[tuple[str, object]]):
    return observe_record_merges(
        lambda phase, event, details: events.append((event, details.get("reason")))
    )


async def test_a_prepared_write_waits_within_the_budget_and_is_applied_once_recall_stops():
    messages = _write_history()
    call, result = _tool_group(_GROUPS)
    following = _answered(messages, call, result)
    model = _Summarizer(rewrite=_record_of)
    strategy = _unanswered(model, budget=_size(following) + ROOM)
    events: list[tuple[str, object]] = []
    with _observing(events):
        work = await _prepared(strategy, messages, call)
        assert model.requests, "the premise: the worker asked before recall stopped"
        await strategy(following)
        assert not _written(following)
        assert DEFERRED in events

        strategy.tool_results._recall_disabled = lambda: True
        following = deepcopy(following)
        await strategy(following)
    await work.close()
    assert _written(following)
    assert DISCARDED not in events


async def test_a_pass_over_the_budget_takes_the_prepared_write_in():
    messages = _write_history()
    call, result = _tool_group(_GROUPS)
    model = _Summarizer(rewrite=_record_of)
    strategy = _unanswered(model, budget=_size(messages) + ROOM)
    events: list[tuple[str, object]] = []
    with _observing(events):
        work = await _prepared(strategy, messages, call)
        assert model.requests
        following = _grown(messages, call, result)
        await _send(strategy, following)
    await work.close()
    assert _written(following)
    assert DEFERRED not in events
    assert DISCARDED not in events


async def test_a_prepared_write_is_dropped_once_the_model_writes_a_record():
    messages = _write_history()
    call, result = _tool_group(_GROUPS)
    following = _answered(messages, call, result)
    model = _Summarizer(rewrite=_record_of)
    strategy = _unanswered(model, budget=_size(following) + ROOM)
    events: list[tuple[str, object]] = []
    with _observing(events):
        work = await _prepared(strategy, messages, call)
        assert model.requests
        strategy.tool_results._recall_unanswered = lambda: False
        await strategy(following)
    await work.close()
    assert not _written(following)
    assert DISCARDED in events


async def test_nothing_is_prepared_while_recall_may_still_answer():
    messages = _write_history()
    call, _ = _tool_group(_GROUPS)
    model = _Summarizer(rewrite=_record_of)
    strategy = _strategy(model, budget=_size(messages) + ROOM, policy="shed")
    strategy.user_turns.max_summary_input_tokens = REQUEST_TOKENS
    work = await _prepared(strategy, messages, call)
    await work.close()
    assert not model.requests


async def test_the_pass_itself_writes_nothing_before_recall_stops():
    messages = _write_history()
    model = _Summarizer(rewrite=_record_of)
    strategy = _unanswered(model, budget=_size(messages) // 2)
    await _send(strategy, messages)
    assert not model.requests
    assert not _written(messages)


def _model_record() -> list[Message]:
    call = Content.from_function_call(
        call_id="record", name=RECALL_TOOL_NAME, arguments={"values": "SKU-123"}
    )
    result = Content.from_function_result(call_id="record", result=f"{RECORD_MARKER} SKU-123")
    return [Message("assistant", [call]), Message("tool", [result])]


async def _observe(middleware, messages: list[Message]) -> None:
    context = ChatContext(None, messages, {"tools": [make_recall_tool()]})

    async def answer():
        context.result = ChatResponse(messages=Message("assistant", ["answer"]))

    await middleware.process(context, answer)


async def test_recall_is_unanswered_until_the_model_writes_a_record():
    middleware, _ = recall()
    middleware._force_next = False
    assert not middleware.recall_unanswered
    middleware._disable_pin(PIN_REASON_UNSUPPORTED)
    assert middleware.recall_unanswered

    written = [Message("user", ["task"]), build_record_message(f"{RECORD_MARKER} SKU-123")]
    await _observe(middleware, written)
    assert middleware.session_state()["last_record"], "the premise: the written record was seen"
    assert middleware.recall_unanswered

    await _observe(middleware, [*written, *_model_record()])
    assert not middleware.recall_unanswered
    restored, _ = recall()
    restored.restore_session_state(middleware.session_state())
    assert not restored.recall_unanswered


def test_the_prompted_ask_a_host_chose_is_not_unanswered():
    middleware, _ = recall()
    middleware._disable_pin(PIN_REASON_PROMPT_CACHE)
    assert not middleware.recall_unanswered


def test_a_state_saved_without_the_flag_reads_a_record_as_the_models():
    middleware, _ = recall()
    middleware._disable_pin(PIN_REASON_UNSUPPORTED)
    state = middleware.session_state()
    state.pop("model_record_seen")
    state["last_record"] = "record"
    restored, _ = recall()
    restored.restore_session_state(state)
    assert not restored.recall_unanswered


class _Answering(_Summarizer):
    """A summarizer during whose first request the model writes its own record."""

    def __init__(self, answered) -> None:
        super().__init__(rewrite=_record_of)
        self.answered = answered

    async def get_response(self, messages, *, stream=False, **kwargs):
        self.answered()
        return await super().get_response(messages, stream=stream, **kwargs)


@pytest.mark.parametrize("answers", [False, True])
async def test_the_worker_asks_for_no_further_batch_once_the_model_writes_a_record(answers):
    messages = _write_history()
    call, _ = _tool_group(_GROUPS)
    unanswered = [True]
    model = _Answering(lambda: unanswered.__setitem__(0, not answers))
    strategy = _unanswered(model, budget=_size(messages) + ROOM)
    strategy.tool_results._recall_unanswered = lambda: unanswered[0]
    work = await _prepared(strategy, messages, call)
    await work.close()
    assert (len(model.requests) == 1) is answers, "the premise: several batches otherwise"


@pytest.mark.parametrize("recall_state", ["stopped", "unanswered", "answered"])
async def test_the_worker_searches_no_merge_of_a_record_no_pass_will_take_in_yet(
    recall_state, monkeypatch
):
    captured: list[bool] = []
    capture = BackgroundRecords.capture.__func__

    def spy(cls, history):
        captured.append(any(_is_written_record(message) for message in history))
        return capture(cls, history)

    monkeypatch.setattr(BackgroundRecords, "capture", classmethod(spy))
    messages = _write_history()
    call, _ = _tool_group(_GROUPS)
    unanswered = [True]
    model = _Answering(lambda: unanswered.__setitem__(0, recall_state != "answered"))
    strategy = _unanswered(model, budget=_size(messages) + ROOM)
    strategy.tool_results._recall_unanswered = lambda: unanswered[0]
    if recall_state == "stopped":
        strategy.tool_results._recall_disabled = lambda: True
    work = await _prepared(strategy, messages, call)
    await work.close()
    assert model.requests
    assert any(captured) is (recall_state == "stopped")


async def test_a_models_record_in_the_list_drops_the_prepared_write_on_that_pass():
    messages = _write_history()
    call, result = _tool_group(_GROUPS)
    model = _Summarizer(rewrite=_record_of)
    strategy = _unanswered(model, budget=_size(messages) + ROOM)
    middleware, _ = recall()
    middleware._disable_pin(PIN_REASON_UNSUPPORTED)
    strategy.tool_results._recall_unanswered = lambda: middleware.recall_unanswered
    strategy.tool_results._observe_model_record = middleware._observe_model_record
    events: list[tuple[str, object]] = []
    with _observing(events):
        work = await _prepared(strategy, messages, call)
        assert model.requests
        following = _grown(messages, call, result)
        following[-1:-1] = _model_record()
        await _send(strategy, following)
    await work.close()
    assert not middleware.recall_unanswered
    assert all(stands_in([record]) for record in _written(following)), "only the model's own"
    assert DISCARDED in events
