"""A host's check on a forced record call, and the rejection the middleware recovers from."""

import json
from copy import deepcopy
from typing import Any

import pytest
from agent_framework import (
    CharacterEstimatorTokenizer,
    ChatContext,
    ChatResponse,
    ChatResponseUpdate,
    Content,
    Message,
    ResponseStream,
)
from agent_framework._compaction import included_token_count
from agent_framework._sessions import _defer_run_persistence

from maf_compaction import (
    MAX_REJECTED_RECORD_STREAK,
    ForcedRecordRejected,
    RecallGate,
    ToolResultRecallMiddleware,
    make_recall_tool,
)
from maf_compaction._media import annotate_token_counts
from maf_compaction._request import RECALL_PROMPT_KEY
from maf_compaction._toolsummary import (
    _OVERSIZED_RECORD_HINT,
    _REJECTED_RECORD_HINT,
    RECALL_TOOL_NAME,
    RECORD_MARKER,
)

pytestmark = pytest.mark.anyio

REASON = "host-reason-7f3a: whitespace run"
PADDED = '{"values": "SKU-123"' + " " * 64 + "}"
REQUIRED = {"mode": "required", "required_function_name": RECALL_TOOL_NAME}


def recall(**kwargs: Any) -> tuple[ToolResultRecallMiddleware, RecallGate]:
    gate = RecallGate()
    middleware = ToolResultRecallMiddleware(
        max_input_tokens=1000,
        tokenizer=CharacterEstimatorTokenizer(),
        arm=gate.arm,
        disarm=gate.disarm,
        **kwargs,
    )
    middleware._force_next = True
    return middleware, gate


def record_call(arguments: Any = None) -> Content:
    return Content.from_function_call(
        call_id="record",
        name=RECALL_TOOL_NAME,
        arguments={"values": "SKU-123"} if arguments is None else arguments,
    )


def reject_padding(update: ChatResponseUpdate) -> None:
    for content in update.contents:
        if content.type == "function_call" and " " * 16 in str(content.arguments):
            raise ForcedRecordRejected(REASON)


def respond(context: ChatContext, response: ChatResponse, stream: bool) -> None:
    if not stream:
        context.result = response
        return

    async def updates():
        for update in response.to_updates():
            yield update

    context.result = ResponseStream(updates(), finalizer=lambda _: response)


async def final(context: ChatContext) -> tuple[ChatResponse, list[ChatResponseUpdate]]:
    if isinstance(context.result, ResponseStream):
        updates = [update async for update in context.result]
        return await context.result.get_final_response(), updates
    assert isinstance(context.result, ChatResponse)
    return context.result, context.result.to_updates()


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("raised_by", ["check", "call_next"])
async def test_a_rejected_forced_call_is_discarded_and_asked_for_again(stream, raised_by):
    settings = {"forced_call_check": reject_padding} if raised_by == "check" else {}
    middleware, gate = recall(**settings)
    tool = make_recall_tool(gate)
    options = {"tools": [tool], "max_tokens": 6000}
    question = Message("user", ["question"])
    context = ChatContext(None, [question], options, stream=stream)
    sent: list[Any] = []
    saved: list[int] = []

    async def send():
        sent.append((context.options or {}).get("tool_choice"))
        current = len(sent)

        async def persist():
            saved.append(current)

        if not _defer_run_persistence(persist):
            await persist()
        if current == 1:
            if raised_by == "call_next":
                raise ForcedRecordRejected(REASON)
            respond(
                context, ChatResponse(messages=Message("assistant", [record_call(PADDED)])), stream
            )
        else:
            assert context.options is options
            assert context.messages == [question]
            assert RECORD_MARKER not in tool("SKU-123")
            respond(
                context, ChatResponse(messages=Message("assistant", ["ordinary answer"])), stream
            )

    await middleware.process(context, send)

    response, updates = await final(context)
    assert response.text == "ordinary answer"
    assert all(c.type != "function_call" for u in updates for c in u.contents)
    assert all(c.type != "function_call" for m in response.messages for c in m.contents)
    assert sent == [REQUIRED, None] and saved == [2]
    assert "record" not in json.dumps([message.to_dict() for message in context.messages])
    assert middleware.rejected_forced_calls == middleware.rejected_record_streak == 1
    assert middleware.failed_forced_calls == middleware.ignored_forced_calls == 0
    assert not middleware.pin_disabled and not middleware.recall_disabled
    state = json.loads(json.dumps(middleware.session_state()))
    assert state["force_next"] and not state["awaiting_record"]
    assert state["feedback"] == _REJECTED_RECORD_HINT and state["rejected_streak"] == 1

    middleware, gate = recall()
    middleware._force_next = False
    middleware.restore_session_state(state)
    context = ChatContext(None, [question], {"tools": [make_recall_tool(gate)]})

    async def succeed():
        assert context.options is not None and context.options["tool_choice"] == REQUIRED
        await context.kwargs["compaction_strategy"](context.messages)
        ask = context.messages[-1]
        assert ask.additional_properties[RECALL_PROMPT_KEY]
        assert _REJECTED_RECORD_HINT in ask.text and "host-reason" not in ask.text
        context.result = ChatResponse(messages=Message("assistant", [record_call()]))

    await middleware.process(context, succeed)
    assert middleware.rejected_record_streak == 0
    assert not middleware.recall_disabled
    assert middleware.session_state()["awaiting_record"]
    assert gate.take()


@pytest.mark.parametrize("stream", [False, True])
async def test_consecutive_rejections_stop_recall_at_the_limit(stream, caplog):
    checked = 0

    def check(update: ChatResponseUpdate) -> None:
        nonlocal checked
        checked += 1
        reject_padding(update)

    middleware, gate = recall(forced_call_check=check)
    options = {"tools": [make_recall_tool(gate)]}
    sent: list[Any] = []

    async def run() -> ChatResponse:
        context = ChatContext(None, [Message("user", ["question"])], options, stream=stream)

        async def send():
            sent.append((context.options or {}).get("tool_choice"))
            contents = [record_call(PADDED)] if sent[-1] == REQUIRED else ["ordinary answer"]
            respond(context, ChatResponse(messages=Message("assistant", contents)), stream)

        await middleware.process(context, send)
        return (await final(context))[0]

    for attempt in range(1, MAX_REJECTED_RECORD_STREAK + 1):
        assert (await run()).text == "ordinary answer"
        assert middleware.rejected_record_streak == attempt
        assert middleware.recall_disabled == (attempt == MAX_REJECTED_RECORD_STREAK)
    assert sent == [REQUIRED, None] * MAX_REJECTED_RECORD_STREAK
    assert middleware.pin_disabled_reason == "rejected"
    assert middleware.rejected_forced_calls == checked == MAX_REJECTED_RECORD_STREAK
    assert middleware.failed_forced_calls == 0
    state = middleware.session_state()
    assert not state["force_next"] and not state["awaiting_record"]
    assert not gate.take()
    assert REASON in caplog.text

    middleware._force_next = True
    assert (await run()).text == "ordinary answer"
    assert sent[-1] is None and len(sent) == 2 * MAX_REJECTED_RECORD_STREAK + 1
    assert checked == MAX_REJECTED_RECORD_STREAK


@pytest.mark.parametrize("stream", [False, True])
async def test_rejections_between_ignored_records_still_stop_recall(stream):
    """An ignored forced call is no accepted record, so it does not end a run of rejections."""
    middleware, gate = recall(forced_call_check=reject_padding)
    options = {"tools": [make_recall_tool(gate)]}

    async def run(forced_contents: list[Any]) -> None:
        context = ChatContext(None, [Message("user", ["question"])], options, stream=stream)

        async def send():
            forced = (context.options or {}).get("tool_choice") == REQUIRED
            contents = forced_contents if forced else ["ordinary answer"]
            respond(context, ChatResponse(messages=Message("assistant", contents)), stream)

        middleware._force_next = True
        await middleware.process(context, send)
        await final(context)

    for attempt in range(1, MAX_REJECTED_RECORD_STREAK + 1):
        await run([record_call(PADDED)])
        if attempt < MAX_REJECTED_RECORD_STREAK:
            await run(["no record this time"])
    assert middleware.ignored_forced_calls == MAX_REJECTED_RECORD_STREAK - 1
    assert middleware.recall_disabled and middleware.pin_disabled_reason == "rejected"


@pytest.mark.parametrize("stream", [False, True])
async def test_rejections_between_oversized_records_still_stop_recall(stream):
    """A record the budget turns away is no accepted record either."""
    middleware, gate = recall(forced_call_check=reject_padding)
    options = {"tools": [make_recall_tool(gate)]}
    history = [Message("user", ["material " * 40])]
    annotate_token_counts(history, tokenizer=CharacterEstimatorTokenizer())
    budget = included_token_count(history) + 20
    oversized = {"values": "SKU-123 " * 100}

    async def run(forced_call: Content) -> None:
        context = ChatContext(None, [Message("user", ["question"])], options, stream=stream)

        async def send():
            await context.kwargs["compaction_strategy"](deepcopy(history))
            forced = (context.options or {}).get("tool_choice") == REQUIRED
            contents = [forced_call] if forced else ["ordinary answer"]
            respond(context, ChatResponse(messages=Message("assistant", contents)), stream)

        middleware._force_next = True
        await middleware.process(context, send, request_budget=lambda: budget)
        assert (await final(context))[0].text == "ordinary answer"

    for attempt in range(1, MAX_REJECTED_RECORD_STREAK + 1):
        await run(record_call(PADDED))
        assert middleware.rejected_record_streak == attempt
        if attempt < MAX_REJECTED_RECORD_STREAK:
            await run(record_call(oversized))
            assert middleware.session_state()["feedback"].startswith(_OVERSIZED_RECORD_HINT)
            assert middleware.rejected_record_streak == attempt
    assert middleware.rejected_forced_calls == MAX_REJECTED_RECORD_STREAK
    assert middleware.recall_disabled and middleware.pin_disabled_reason == "rejected"


@pytest.mark.parametrize("stream", [False, True])
async def test_an_accepted_forced_call_is_checked_once_per_fragment(stream):
    seen: list[ChatResponseUpdate] = []
    middleware, gate = recall(forced_call_check=seen.append)
    middleware._rejected_streak = MAX_REJECTED_RECORD_STREAK - 1
    context = ChatContext(None, [], {"tools": [make_recall_tool(gate)]}, stream=stream)
    fragments = [
        ChatResponseUpdate(role="assistant", contents=[Content.from_text("noting ")]),
        ChatResponseUpdate(role="assistant", contents=[Content.from_text("values")]),
        ChatResponseUpdate(role="assistant", contents=[record_call()]),
    ]
    response = ChatResponse.from_updates(fragments)

    async def send():
        if stream:

            async def updates():
                for update in fragments:
                    yield update

            context.result = ResponseStream(updates(), finalizer=lambda _: response)
        else:
            context.result = response

    await middleware.process(context, send)

    expected = fragments if stream else response.to_updates()
    assert [u.to_dict() for u in seen] == [u.to_dict() for u in expected]
    replayed, _ = await final(context)
    assert len(seen) == len(expected), "the replay is not checked again"
    assert any(c.type == "function_call" for m in replayed.messages for c in m.contents)
    assert middleware.rejected_forced_calls == middleware.rejected_record_streak == 0
    assert middleware.session_state()["awaiting_record"]
    assert not middleware.pin_disabled
    assert gate.take()


@pytest.mark.parametrize("stream", [False, True])
async def test_an_unforced_call_is_never_checked(stream):
    def check(update: ChatResponseUpdate) -> None:
        raise AssertionError("an unforced call was checked")

    middleware, gate = recall(forced_call_check=check)
    middleware._force_next = False
    context = ChatContext(None, [], {"tools": [make_recall_tool(gate)]}, stream=stream)
    calls = 0

    async def send():
        nonlocal calls
        calls += 1
        respond(context, ChatResponse(messages=Message("assistant", [record_call(PADDED)])), stream)

    await middleware.process(context, send)

    response, _ = await final(context)
    assert calls == 1 and "tool_choice" not in context.options
    assert any(c.type == "function_call" for m in response.messages for c in m.contents)
    assert middleware.forced_calls == middleware.rejected_forced_calls == 0


async def test_a_rejection_outside_a_forced_call_is_the_callers_error():
    middleware, _ = recall()
    middleware._force_next = False
    context = ChatContext(None, [], {"tools": [make_recall_tool()]})

    async def send():
        raise ForcedRecordRejected(REASON)

    with pytest.raises(ForcedRecordRejected) as failure:
        await middleware.process(context, send)
    assert failure.value.reason == REASON
    assert middleware.rejected_forced_calls == 0


@pytest.mark.parametrize("stream", [False, True])
async def test_a_check_raising_anything_else_is_a_failed_forced_call(stream):
    def check(update: ChatResponseUpdate) -> None:
        raise RuntimeError("check broke")

    middleware, gate = recall(forced_call_check=check)
    context = ChatContext(None, [], {"tools": [make_recall_tool(gate)]}, stream=stream)
    calls = 0

    async def send():
        nonlocal calls
        calls += 1
        contents = [record_call()] if calls == 1 else ["ordinary answer"]
        respond(context, ChatResponse(messages=Message("assistant", contents)), stream)

    await middleware.process(context, send)

    response, _ = await final(context)
    assert response.text == "ordinary answer" and calls == 2
    assert middleware.failed_forced_calls == 1 and middleware.rejected_forced_calls == 0
    assert middleware.recall_disabled and middleware.pin_disabled_reason == "failed"
    assert not middleware.session_state()["force_next"]


def test_only_the_fixed_hint_is_restored_as_feedback():
    middleware, _ = recall()
    state = middleware.session_state()
    middleware.restore_session_state({**state, "feedback": _REJECTED_RECORD_HINT})
    assert middleware.session_state()["feedback"] == _REJECTED_RECORD_HINT
    middleware.restore_session_state({**state, "feedback": _REJECTED_RECORD_HINT + " " + REASON})
    assert middleware.session_state()["feedback"] == ""
