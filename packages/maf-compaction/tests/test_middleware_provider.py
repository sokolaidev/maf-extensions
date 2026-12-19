"""Recall retries share loaded history and persist only their accepted response."""

import json
from copy import deepcopy

import pytest
from agent_framework import (
    Agent,
    AgentMiddleware,
    AgentSession,
    BaseChatClient,
    CharacterEstimatorTokenizer,
    ChatMiddleware,
    ChatMiddlewareLayer,
    ChatResponse,
    ChatResponseUpdate,
    Content,
    FunctionInvocationLayer,
    FunctionMiddleware,
    InMemoryHistoryProvider,
    Message,
    MessageInjectionMiddleware,
    MiddlewareTermination,
    ResponseStream,
    enqueue_messages,
)
from agent_framework._compaction import (
    GROUP_ANNOTATION_KEY,
    SUMMARY_OF_GROUP_IDS_KEY,
    SUMMARY_OF_MESSAGE_IDS_KEY,
    ToolResultCompactionStrategy,
    included_token_count,
    set_excluded,
)
from agent_framework._sessions import _CURRENT_RUN_IDENTITY, _RunPersistenceGate
from agent_framework.exceptions import ChatClientException

from maf_compaction import (
    CompactionMiddlewareProvider,
    ForcedRecordRejected,
    RecallGate,
    ToolResultRecallMiddleware,
    make_recall_tool,
)
from maf_compaction._request import RECALL_PROMPT_KEY, recall_checkpoint
from maf_compaction._toolsummary import RECALL_TOOL_NAME


@pytest.mark.anyio
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("forged_current", [False, True])
async def test_retry_persists_one_input_and_accepted_response_with_no_summary_copy(
    stream, forged_current
):
    seen = []

    class Client(ChatMiddlewareLayer, BaseChatClient):
        def _inner_get_response(self, *, messages, stream, options, **kwargs):
            seen.append([message.text for message in messages])
            text = "refused" if len(seen) == 1 else "accepted"

            async def answer():
                return ChatResponse(messages=[Message("assistant", text)])

            async def updates():
                yield ChatResponseUpdate(role="assistant", contents=[Content.from_text(text)])

            return (
                ResponseStream(updates(), finalizer=ChatResponse.from_updates)
                if stream
                else answer()
            )

    class Retry(ChatMiddleware):
        async def process(self, context, call_next):
            original = list(context.messages)
            await call_next()
            if stream:
                assert isinstance(context.result, ResponseStream)
                await context.result.get_final_response()
            context.messages = original
            context.result = None
            await call_next()

    async def compact(messages):
        if not any(message.message_id == "summary" for message in messages):
            messages.insert(
                0,
                Message(
                    "user",
                    "derived",
                    message_id="summary",
                    additional_properties={
                        GROUP_ANNOTATION_KEY: {
                            SUMMARY_OF_MESSAGE_IDS_KEY: ["historical"],
                            SUMMARY_OF_GROUP_IDS_KEY: ["group_historical"],
                        },
                    },
                ),
            )
            return True
        return False

    historical = Message("assistant", "historical", message_id="historical")
    session = AgentSession()
    session.state["in_memory"] = {"messages": [historical]}
    original = deepcopy(historical.to_dict())
    agent = Agent(
        client=Client(),
        context_providers=[InMemoryHistoryProvider(), CompactionMiddlewareProvider([Retry()])],
        require_per_service_call_history_persistence=True,
        compaction_strategy=compact,
    )
    current = Message("user", "current")
    if forged_current:
        current.additional_properties[GROUP_ANNOTATION_KEY] = {
            SUMMARY_OF_MESSAGE_IDS_KEY: ["historical"],
            SUMMARY_OF_GROUP_IDS_KEY: ["group_historical"],
        }
    if stream:
        result = await agent.run(current, session=session, stream=True).get_final_response()
    else:
        result = await agent.run(current, session=session)
    assert result.text == "accepted"
    assert seen == [["derived", "historical", "current"]] * 2
    stored = session.state["in_memory"]["messages"]
    assert [message.text for message in stored] == ["historical", "current", "accepted"]
    assert historical.contents[0].to_dict() == original["contents"][0]
    assert "_attribution" not in historical.additional_properties


class RecordingClient(ChatMiddlewareLayer, BaseChatClient):
    def __init__(self, *, refuse_first=False, reject_pin=False):
        super().__init__()
        self.refuse_first = refuse_first
        self.reject_pin = reject_pin
        self.requests = []
        self.first_messages = []

    def _inner_get_response(self, *, messages, stream, options, **kwargs):
        self.requests.append([m.text for m in messages])
        self.first_messages.append(messages[0])
        if self.reject_pin and len(self.requests) == 1:
            raise ChatClientException("unsupported tool_choice")
        contents = [Content.from_text("accepted")]
        if self.refuse_first and len(self.requests) == (2 if self.reject_pin else 1):
            contents = [
                Content.from_function_call(
                    call_id="refused", name=RECALL_TOOL_NAME, arguments={"values": "SKU 73"}
                ),
                Content.from_text(
                    "refusal", additional_properties={"core": {"model_output_kind": "refusal"}}
                ),
            ]

        async def answer():
            return ChatResponse(messages=Message("assistant", contents))

        async def updates():
            for content in contents:
                yield ChatResponseUpdate(role="assistant", contents=[content])

        return (
            ResponseStream(updates(), finalizer=ChatResponse.from_updates) if stream else answer()
        )


def tool_session(*, origins=False):
    call = Message(
        "assistant",
        [Content.from_function_call(call_id="lookup", name="get", arguments={})],
        message_id="call",
    )
    if origins:
        call.additional_properties["_attribution"] = {
            "source_id": "in_memory",
            "origin_session_ids": ["earlier"],
        }
    result = Message(
        "tool",
        [Content.from_function_result(call_id="lookup", result="SKU 73")],
        message_id="result",
    )
    session = AgentSession()
    session.state["in_memory"] = {"messages": [call, result]}
    return session


async def run_turn(agent, session, stream, text="current"):
    response = agent.run(text, session=session, stream=stream)
    final = await response.get_final_response() if stream else await response
    assert final.text == "accepted"


@pytest.mark.anyio
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("reject_pin", [False, True])
async def test_refused_recall_retries_with_the_summary_and_no_excluded_source(stream, reject_pin):
    session = tool_session()
    client = RecordingClient(refuse_first=True, reject_pin=reject_pin)
    gate = RecallGate()
    recall = ToolResultRecallMiddleware(
        max_input_tokens=100_000,
        tokenizer=CharacterEstimatorTokenizer(),
        arm=gate.arm,
        disarm=gate.disarm,
    )
    recall._force_next = True
    agent = Agent(
        client=client,
        tools=[make_recall_tool(gate)],
        context_providers=[InMemoryHistoryProvider(), CompactionMiddlewareProvider([recall])],
        require_per_service_call_history_persistence=True,
        compaction_strategy=ToolResultCompactionStrategy(keep_last_tool_call_groups=0),
    )
    await run_turn(agent, session, stream)
    assert recall.failed_forced_calls == 1
    expected = ["[Tool results: get: SKU 73]", "current"]
    assert client.requests[0] == client.requests[-1] == expected
    assert len(client.requests) == (3 if reject_pin else 2)
    if reject_pin:
        assert client.requests[1][:-1] == expected
    stored = session.state["in_memory"]["messages"]
    assert [m.role for m in stored] == ["assistant", "tool", "user", "assistant"]
    assert [m.text for m in stored[2:]] == ["current", "accepted"]


@pytest.mark.anyio
@pytest.mark.parametrize("stream", [False, True])
async def test_summary_with_origins_is_context_on_every_turn(stream):
    session = tool_session(origins=True)
    client = RecordingClient()
    agent = Agent(
        client=client,
        context_providers=[InMemoryHistoryProvider(), CompactionMiddlewareProvider([])],
        require_per_service_call_history_persistence=True,
        compaction_strategy=ToolResultCompactionStrategy(keep_last_tool_call_groups=0),
    )
    await run_turn(agent, session, stream)
    await run_turn(agent, session, stream, "next")
    assert client.requests[1] == ["[Tool results: get: SKU 73]", "current", "accepted", "next"]
    for summary in client.first_messages:
        attribution = summary.additional_properties["_attribution"]
        assert attribution["origin_session_ids"] == ["earlier"]
        assert attribution["source_id"] == "maf_compaction_context"
    assert [m.text for m in session.state["in_memory"]["messages"][2:]] == [
        "current",
        "accepted",
        "next",
        "accepted",
    ]


@pytest.mark.anyio
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("with_recall", [False, True])
async def test_strategy_tokenizer_supplies_counts_through_middleware(stream, with_recall):
    class Budget:
        tokenizer = CharacterEstimatorTokenizer()

        async def __call__(self, messages):
            if included_token_count(messages) <= 1:
                return False
            for message in messages[:-1]:
                set_excluded(message, excluded=True)
            return True

    client = RecordingClient()
    middleware = []
    if with_recall:
        middleware.append(
            ToolResultRecallMiddleware(
                max_input_tokens=100_000, tokenizer=Budget.tokenizer, arm=RecallGate().arm
            )
        )
    agent = Agent(
        client=client,
        context_providers=[InMemoryHistoryProvider(), CompactionMiddlewareProvider(middleware)],
        require_per_service_call_history_persistence=True,
        compaction_strategy=Budget(),
    )
    await run_turn(agent, tool_session(), stream)
    assert client.requests == [["current"]]


def test_discarded_attempt_restores_shared_annotations_trigger_and_result():
    call, result = tool_session().state["in_memory"]["messages"]
    trigger = call.contents[0]
    part = result.contents[0]
    original_contents = result.contents
    original_items = part.items
    provider = part.raw_representation = object()
    annotation = {SUMMARY_OF_MESSAGE_IDS_KEY: ["source"]}
    call.additional_properties[GROUP_ANNOTATION_KEY] = annotation
    restore = recall_checkpoint([call, result, call])

    set_excluded(call, excluded=True)
    call.additional_properties[GROUP_ANNOTATION_KEY].clear()
    trigger.additional_properties["consumed"] = True
    trigger.arguments = {"path": "changed"}
    part.result = "short"
    part.items = [Content.from_text("short")]
    result.contents.clear()
    restore()

    assert call.additional_properties == {GROUP_ANNOTATION_KEY: annotation}
    assert annotation == {SUMMARY_OF_MESSAGE_IDS_KEY: ["source"]}
    assert "consumed" not in trigger.additional_properties
    assert trigger.arguments == {}
    assert result.contents is original_contents and result.contents[0] is part
    assert part.result == "SKU 73" and part.items is original_items
    assert part.raw_representation is provider


class Enclose(AgentMiddleware):
    def __init__(self, gate):
        self.gate = gate

    async def process(self, context, call_next):
        context._run_persistence_gate = self.gate
        await call_next()


class LookupClient(FunctionInvocationLayer, ChatMiddlewareLayer, BaseChatClient):
    def __init__(self, *, reject=False):
        super().__init__()
        self.reject = reject
        self.requests = []

    def _inner_get_response(self, *, messages, stream, options, **kwargs):
        self.requests.append(
            [
                (m.role, c.type, c.call_id if c.type != "text" else c.text)
                for m in messages
                if not m.additional_properties.get(RECALL_PROMPT_KEY)
                for c in m.contents
            ]
        )
        index = len(self.requests) - int(self.reject)
        if index == 0:
            content = Content.from_function_call(
                call_id="discard", name=RECALL_TOOL_NAME, arguments='{"values":"discard"}'
            )
        elif index <= 2:
            content = Content.from_function_call(
                call_id=f"call-{index}", name="lookup", arguments="{}"
            )
        else:
            content = Content.from_text("done")

        async def answer():
            return ChatResponse(messages=Message("assistant", [content]))

        async def updates():
            yield ChatResponseUpdate(role="assistant", contents=[content])

        return (
            ResponseStream(updates(), finalizer=ChatResponse.from_updates) if stream else answer()
        )


@pytest.mark.anyio
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("release", [False, True])
@pytest.mark.parametrize("reject", [False, True])
async def test_gated_tool_loop_sees_only_accepted_history_before_commit(stream, release, reject):
    def lookup() -> str:
        return "value"

    def refuse(update):
        if any(c.type == "function_call" and c.name == RECALL_TOOL_NAME for c in update.contents):
            raise ForcedRecordRejected("discard")

    session = AgentSession()
    session.state["in_memory"] = {"messages": [Message("user", "prior")]}
    writes = []

    class History(InMemoryHistoryProvider):
        async def save_messages(self, session_id, messages, *, state=None, **kwargs):
            writes.append([m.role for m in messages])
            await super().save_messages(session_id, messages, state=state, **kwargs)

    client = LookupClient(reject=reject)
    outer = _RunPersistenceGate()
    gate = RecallGate()
    recall = ToolResultRecallMiddleware(
        max_input_tokens=100_000,
        tokenizer=CharacterEstimatorTokenizer(),
        arm=gate.arm,
        disarm=gate.disarm,
        forced_call_check=refuse,
    )
    recall._force_next = reject
    agent = Agent(
        client=client,
        tools=[lookup, make_recall_tool(gate)],
        middleware=[Enclose(outer)],
        context_providers=[
            History(store_context_messages=True),
            CompactionMiddlewareProvider([recall]),
            CompactionMiddlewareProvider([], source_id="observers"),
        ],
        require_per_service_call_history_persistence=True,
    )
    with outer:
        if stream:
            final = await agent.run("query", session=session, stream=True).get_final_response()
        else:
            final = await agent.run("query", session=session)
        assert final.text == "done"
        assert [m.text for m in session.state["in_memory"]["messages"]] == ["prior"]
    assert not writes
    assert recall.rejected_forced_calls == int(reject)
    expected = [("user", "text", "prior"), ("user", "text", "query")]
    assert client.requests[int(reject)] == expected
    for index in (1, 2):
        expected.extend(
            [
                ("assistant", "function_call", f"call-{index}"),
                ("tool", "function_result", f"call-{index}"),
            ]
        )
        assert client.requests[int(reject) + index] == expected
    if release:
        await outer.flush()
    else:
        outer.drop()
    assert writes == (
        [["user", "assistant"], ["tool", "assistant"], ["tool", "assistant"]] if release else []
    )
    expected.append(("assistant", "text", "done"))
    assert [
        (m.role, c.type, c.call_id if c.type != "text" else c.text)
        for m in session.state["in_memory"]["messages"]
        for c in m.contents
    ] == (expected if release else expected[:1])


@pytest.mark.anyio
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("release", [False, True])
async def test_gated_queued_messages_see_each_accepted_text_exchange(stream, release):
    session = AgentSession()
    session.state["in_memory"] = {"messages": [Message("user", "prior")]}

    class QueuingClient(RecordingClient):
        def _inner_get_response(self, **kwargs):
            if len(self.requests) < 2:
                enqueue_messages(session, f"queued-{len(self.requests) + 1}")
            return super()._inner_get_response(**kwargs)

    client = QueuingClient()
    outer = _RunPersistenceGate()
    agent = Agent(
        client=client,
        middleware=[Enclose(outer), MessageInjectionMiddleware()],
        context_providers=[
            InMemoryHistoryProvider(store_context_messages=True),
            CompactionMiddlewareProvider([]),
        ],
        require_per_service_call_history_persistence=True,
    )
    with outer:
        if stream:
            await agent.run("query", session=session, stream=True).get_final_response()
        else:
            await agent.run("query", session=session)
    assert [m.text for m in session.state["in_memory"]["messages"]] == ["prior"]
    first = ["prior", "query"]
    second = [*first, "accepted", "queued-1"]
    third = [*second, "accepted", "queued-2"]
    assert client.requests == [first, second, third]
    if release:
        await outer.flush()
    else:
        outer.drop()
    expected = [*third, "accepted"] if release else ["prior"]
    assert [m.text for m in session.state["in_memory"]["messages"]] == expected


@pytest.mark.anyio
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("release", [False, True])
@pytest.mark.parametrize("stop_at", [1, 2])
async def test_gated_terminal_result_is_saved_only_with_its_call(stream, release, stop_at):
    def lookup() -> str:
        return "value"

    class StopLookup(FunctionMiddleware):
        calls = 0

        async def process(self, context, call_next):
            self.calls += 1
            if self.calls == stop_at:
                raise MiddlewareTermination(result="terminal")
            await call_next()

    client = LookupClient()
    outer = _RunPersistenceGate()
    session = AgentSession()
    session.state["in_memory"] = {"messages": []}
    agent = Agent(
        client=client,
        tools=[lookup],
        middleware=[Enclose(outer), StopLookup()],
        context_providers=[
            InMemoryHistoryProvider(store_context_messages=True),
            CompactionMiddlewareProvider([]),
        ],
        require_per_service_call_history_persistence=True,
    )
    with outer:
        if stream:
            final = await agent.run("query", session=session, stream=True).get_final_response()
        else:
            final = await agent.run("query", session=session)
    assert len(client.requests) == stop_at
    assert final.messages[-1].contents[-1].result == "terminal"
    assert not session.state["in_memory"]["messages"]
    if release:
        await outer.flush()
    else:
        outer.drop()
    stored = session.state["in_memory"]["messages"]
    if not release:
        assert not stored
        return
    assert [m.role for m in stored] == ["user", *(["assistant", "tool"] * stop_at)]
    for index in range(stop_at):
        call = stored[1 + 2 * index].contents[0]
        result = stored[2 + 2 * index].contents[0]
        assert result.type == "function_result"
        assert call.call_id == result.call_id == f"call-{index + 1}"
        assert call.id == result.id
        assert result.result == ("terminal" if index + 1 == stop_at else "value")


class PerCallGate(ChatMiddleware):
    async def process(self, context, call_next):
        gate = _RunPersistenceGate()
        gate.bind_owner(_CURRENT_RUN_IDENTITY.get())
        with gate:
            await call_next()
        await gate.flush()


@pytest.mark.anyio
async def test_per_call_gate_already_persisted_the_exchange():
    def lookup() -> str:
        return "value"

    client = LookupClient()
    agent = Agent(
        client=client,
        tools=[lookup],
        middleware=[PerCallGate()],
        context_providers=[InMemoryHistoryProvider(), CompactionMiddlewareProvider([])],
        require_per_service_call_history_persistence=True,
    )
    await agent.run("query", session=AgentSession())
    assert [len(request) for request in client.requests] == [1, 3, 5]


@pytest.mark.anyio
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("reload", [False, True])
@pytest.mark.parametrize("recall_enabled", [False, True])
@pytest.mark.parametrize("input_kind", ["text", "anonymous", "identified"])
async def test_failed_followup_replays_one_complete_exchange(
    stream, reload, recall_enabled, input_kind
):
    class Client(LookupClient):
        def _inner_get_response(self, **kwargs):
            if len(self.requests) == 1:
                self.requests.append([])
                raise ChatClientException("model unavailable")
            return super()._inner_get_response(**kwargs)

    calls = []

    def lookup() -> str:
        calls.append(True)
        return "value"

    async def unchanged(messages):
        return False

    client = Client()
    gate = RecallGate()
    recall = ToolResultRecallMiddleware(
        max_input_tokens=100_000,
        tokenizer=CharacterEstimatorTokenizer(),
        arm=gate.arm,
        disarm=gate.disarm,
    )
    if not recall_enabled:
        client.compaction_strategy = unchanged
    agent = Agent(
        client=client,
        tools=[lookup, make_recall_tool(gate)],
        context_providers=[
            InMemoryHistoryProvider(),
            CompactionMiddlewareProvider([recall] if recall_enabled else []),
        ],
        require_per_service_call_history_persistence=True,
    )
    session = AgentSession()

    supplied_id = "caller" if input_kind == "identified" else None
    request = "query" if input_kind == "text" else Message("user", "query", message_id=supplied_id)

    async def turn():
        if stream:
            return await agent.run(request, session=session, stream=True).get_final_response()
        return await agent.run(request, session=session)

    with pytest.raises(ChatClientException, match="model unavailable"):
        await turn()
    if reload:
        session = AgentSession.from_dict(json.loads(json.dumps(session.to_dict())))
    assert (await turn()).text == "done"
    assert calls == [True]
    assert client.requests[-1] == [
        ("user", "text", "query"),
        ("assistant", "function_call", "call-1"),
        ("tool", "function_result", "call-1"),
    ]
    stored = session.state["in_memory"]["messages"]
    assert [m.role for m in stored] == ["user", "assistant", "tool", "assistant"]
    assert stored[0].message_id
    if isinstance(request, Message):
        assert request.message_id == supplied_id
    if supplied_id:
        assert stored[0].message_id == supplied_id
    else:
        await turn()
        stored = session.state["in_memory"]["messages"]
        assert [m.text for m in stored if m.role == "user"] == ["query", "query"]
        assert stored[0].message_id != stored[-2].message_id
