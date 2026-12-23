"""Build tool rounds, record messages and deterministic summarizer replies."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from agent_framework import ChatResponse, Content, Message
from agent_framework._compaction import project_included_messages
from maf_compaction import RECALL_TOOL_NAME, make_recall_tool

from ._metrics import serialize_message

type Comparison = tuple[dict[str, Any], dict[str, Any], dict[str, bool]]


class RecordWriter:
    def __init__(self, answer: str) -> None:
        self.answer = answer
        self.requests: list[str] = []

    async def get_response(self, messages: Sequence[Message], **kwargs: Any) -> ChatResponse:
        self.requests.append(messages[-1].text or "")
        return ChatResponse(messages=[Message("assistant", [self.answer])])


def exchange(key: str, name: str, text: str, **arguments: str) -> list[Message]:
    return [
        Message(
            "assistant",
            [Content.from_function_call(call_id=key, name=name, arguments=arguments)],
            message_id=f"call-{key}",
        ),
        Message(
            "tool",
            [Content.from_function_result(call_id=key, result=text)],
            message_id=f"result-{key}",
        ),
    ]


def records(bodies: Sequence[str]) -> list[Message]:
    history = [
        Message("system", ["Compare the results."], message_id="system"),
        Message("user", ["Check deployment."], message_id="task"),
    ]
    for index, body in enumerate(bodies):
        history.extend(
            exchange(f"record-{index}", RECALL_TOOL_NAME, make_recall_tool()(body), values=body)
        )
    return [*history, Message("user", ["Report."], message_id="last")]


def sent_text(history: list[Message]) -> str:
    return "\n".join(serialize_message(m) for m in project_included_messages(history))
