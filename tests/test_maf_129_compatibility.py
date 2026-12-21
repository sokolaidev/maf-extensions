"""MAF 1.29 contracts for label propagation and provider replay."""

import pytest
from agent_framework import (
    Agent,
    AgentResponse,
    AgentSession,
    BaseChatClient,
    CharacterEstimatorTokenizer,
    ChatMiddlewareLayer,
    ChatResponse,
    CompactionProvider,
    Content,
    ContextProvider,
    FunctionInvocationLayer,
    Message,
    SessionContext,
    ToolResultCompactionStrategy,
)
from agent_framework._compaction import group_messages
from agent_framework.exceptions import ChatClientInvalidRequestException
from agent_framework.security import (
    ConfidentialityLabel,
    ContentLabel,
    IntegrityLabel,
    SecureAgentConfig,
)
from agent_framework_openai import OpenAIChatClient
from maf_cachebench import serialize_message
from maf_compaction import UserTurnAnchoredSummarizationCompactionStrategy


def test_response_separates_only_nonempty_message_texts():
    response = AgentResponse(messages=[Message("assistant", value) for value in ("one", "", "two")])
    assert response.text == "one\ntwo"


@pytest.mark.parametrize(
    ("name", "arguments", "value"),
    [
        (
            "web_search",
            {"type": "search", "query": "abc"},
            {"action": {"type": "search", "query": "abc"}},
        ),
        ("file_search", {"queries": ["abc"]}, {"queries": ["abc"], "results": []}),
    ],
)
def test_native_search_requires_its_reasoning_after_reload(name, arguments, value):
    client = OpenAIChatClient(model="offline", api_key="offline")
    messages = [
        Message(
            "assistant",
            [
                Content.from_text_reasoning(id="rs_1", text="summary", protected_data="opaque"),
                Content.from_search_tool_call("s1", tool_name=name, arguments=arguments),
            ],
        ),
        Message("tool", [Content.from_search_tool_result("s1", tool_name=name, result=value)]),
        Message("user", "continue"),
    ]
    assert [group["kind"] for group in group_messages(messages)] == ["tool_call", "user"]
    restored = [Message.from_json(m.to_json()) for m in messages]
    assert list(map(serialize_message, restored)) == list(map(serialize_message, messages))
    wire = client._prepare_messages_for_openai(restored, request_uses_service_side_storage=False)
    assert [entry.get("type") for entry in wire] == ["reasoning", f"{name}_call", "message"]
    restored[0].contents[0].protected_data = None
    with pytest.raises(ChatClientInvalidRequestException, match="reasoning"):
        client._prepare_messages_for_openai(restored, request_uses_service_side_storage=False)


@pytest.mark.anyio
async def test_tool_summary_stays_in_its_original_provider():
    context = SessionContext(input_messages=[])
    context.extend_messages("first", [Message("user", "first"), Message("assistant", "hello")])
    context.extend_messages(
        "second",
        [
            Message(
                "assistant", [Content.from_function_call(call_id="x", name="lookup", arguments={})]
            ),
            Message("tool", [Content.from_function_result(call_id="x", result="second only")]),
            Message("assistant", "done"),
        ],
    )
    provider = CompactionProvider(
        before_strategy=ToolResultCompactionStrategy(keep_last_tool_call_groups=0)
    )
    await provider.before_run(agent=None, session=None, context=context, state={})
    assert [m.text for m in context.context_messages["first"]] == ["first", "hello"]
    summary, _ = context.context_messages["second"]
    assert "second only" in summary.text
    assert summary.additional_properties["_attribution"]["source_id"] == "second"


class Notes(ContextProvider):
    async def before_run(self, *, agent, session, context, state):
        start = 0 if self.source_id == "first" else 3
        context.extend_messages(
            self.source_id,
            [
                Message("user", f"Turn {i} " + "x" * 4000, message_id=f"u{i}")
                for i in range(start, start + 3)
            ],
        )


class Summarizer(BaseChatClient):
    async def _inner_get_response(self, *, messages, **kwargs):
        return ChatResponse(messages=Message("assistant", "Earlier facts."))


class Client(FunctionInvocationLayer, ChatMiddlewareLayer, BaseChatClient):
    def _inner_get_response(self, *, messages, **kwargs):
        async def answer():
            assert any("Earlier facts." in message.text for message in messages)
            return ChatResponse(messages=Message("assistant", "done"))

        return answer()


@pytest.mark.anyio
@pytest.mark.parametrize("unverified", [False, True])
async def test_labeler_requires_live_inputs_across_provider_boundaries(unverified):
    strategy = UserTurnAnchoredSummarizationCompactionStrategy(
        max_input_tokens=3000,
        tokenizer=CharacterEstimatorTokenizer(),
        client=Summarizer(),
        max_summary_input_tokens=20000,
        summary_mode="boundary",
    )
    labeled = []

    def classifier(source, message):
        labeled.append((source, message.message_id))
        return ContentLabel(
            integrity=IntegrityLabel.UNTRUSTED
            if message.message_id == "u2"
            else IntegrityLabel.TRUSTED,
            confidentiality=ConfidentialityLabel.PRIVATE
            if message.message_id == "u4"
            else ConfidentialityLabel.PUBLIC,
        )

    async def compact(messages):
        assert await strategy(messages)
        if unverified:
            # Serialized source links alone must never authorize a new object.
            index = next(i for i, m in enumerate(messages) if "Earlier facts." in m.text)
            messages[index] = Message.from_json(messages[index].to_json())
        return True

    security = SecureAgentConfig(message_labeler=classifier)
    agent = Agent(
        client=Client(),
        context_providers=[
            Notes("first"),
            Notes("second"),
            CompactionProvider(before_strategy=compact),
            security,
        ],
    )
    session = AgentSession()
    if unverified:
        with pytest.raises(ValueError, match="verified context provider inputs"):
            await agent.run("continue", session=session)
        return
    assert (await agent.run("continue", session=session)).text == "done"
    assert sorted(labeled) == [("first" if i < 3 else "second", f"u{i}") for i in range(6)]
    label = security._scope_for_session(AgentSession.from_dict(session.to_dict())).context_label
    assert label.integrity == IntegrityLabel.UNTRUSTED
    assert label.confidentiality == ConfidentialityLabel.PRIVATE
