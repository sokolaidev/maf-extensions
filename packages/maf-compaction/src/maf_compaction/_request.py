"""Share request-only metadata and measure options outside conversation messages."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from copy import copy
from functools import lru_cache
from typing import Any, Final, cast

from agent_framework import Content, FunctionTool, Message, TokenizerProtocol
from agent_framework import tool as function_tool
from agent_framework._compaction import EXCLUDED_KEY, GROUP_ANNOTATION_KEY

from ._maf_persistence import mark_compaction_context
from ._media import MEDIA_TYPES
from ._summary_links import has_summary_links

RECALL_PROMPT_KEY: Final[str] = "_maf_recall_prompt"


def completed_user_boundary(messages: Sequence[Message]) -> int:
    """Return the last included user request, excluding tool results and synthetic prompts."""
    return next(
        (
            index
            for index in range(len(messages) - 1, -1, -1)
            if (message := messages[index]).role == "user"
            and not message.additional_properties.get(EXCLUDED_KEY)
            and not message.additional_properties.get(RECALL_PROMPT_KEY)
            and not has_summary_links(message)
            and any(
                content.type == "text" or content.type in MEDIA_TYPES
                for content in message.contents
            )
            and not any(
                content.type in {"function_call", "function_result"} for content in message.contents
            )
        ),
        -1,
    )


def inherit_strategy_settings(
    wrapper: Callable[[list[Message]], Awaitable[bool]], strategy: object
) -> None:
    """Expose the settings MAF reads before calling a wrapped strategy."""
    if getattr(strategy, "requires_client_managed_history", False) is True:
        wrapper.requires_client_managed_history = True  # pyright: ignore[reportFunctionMemberAccess]
    tokenizer = getattr(strategy, "tokenizer", None)
    if tokenizer is not None:
        wrapper.tokenizer = tokenizer  # pyright: ignore[reportFunctionMemberAccess]


def recall_checkpoint(messages: Sequence[Message]) -> Callable[[], None]:
    """Roll back in-place compaction edits without replacing caller-owned messages or SDK data."""
    saved: list[tuple[Message, Message, list[Content]]] = []
    rewrites: list[tuple[Content, Content]] = []
    for message in messages:
        properties = dict(message.additional_properties)
        annotation = properties.get(GROUP_ANNOTATION_KEY)
        if isinstance(annotation, dict):
            properties[GROUP_ANNOTATION_KEY] = dict(cast(dict[str, Any], annotation))
        saved.append((message, copy(message), list(message.contents)))
        message.additional_properties = properties
        for part in message.contents:
            # Trigger consumption lives on the call, while result rewrites replace its fields.
            rewrites.append((part, copy(part)))
            if part.type == "function_call":
                part.additional_properties = dict(part.additional_properties)

    def restore() -> None:
        # Aliased messages and parts must end at their first snapshot.
        for message, before, contents in reversed(saved):
            message.message_id = before.message_id
            message.additional_properties = before.additional_properties
            message.contents = before.contents
            message.contents[:] = contents
        for part, original in reversed(rewrites):
            part.additional_properties = original.additional_properties
            part.text = original.text
            part.arguments = original.arguments
            part.result = original.result
            part.items = original.items

    return restore


def attribute_compaction_context(
    messages: Sequence[Message], original_contents: Mapping[int, object]
) -> None:
    """Keep derived summaries out of the finalized request's new-input history."""
    from ._toolsummary import _is_written_record  # pyright: ignore[reportPrivateUsage]

    for message in messages:
        if id(message.contents) not in original_contents and (
            has_summary_links(message) or _is_written_record(message)
        ):
            mark_compaction_context(message)


def request_tools(options: Mapping[str, Any]) -> list[Any]:
    """Normalize the single-tool and sequence forms accepted by chat options."""
    tools = options.get("tools")
    if tools is None:
        return []
    return (
        list(cast(Sequence[Any], tools))
        if isinstance(tools, Sequence) and not isinstance(tools, str)
        else [tools]
    )


def tool_spec(tool: Any) -> dict[str, Any]:
    """Read the current schema, including changes to descriptions and input models."""
    if isinstance(tool, FunctionTool):
        return tool.to_json_schema_spec()
    if isinstance(tool, Mapping):
        return dict(cast(Mapping[str, Any], tool))
    if callable(tool):
        return function_tool(tool).to_json_schema_spec()
    raise TypeError(f"Cannot estimate request overhead for tool type {type(tool).__name__}.")


class RequestOverhead:
    """Cache token counts by serialized schema rather than tool identity."""

    def __init__(self, tokenizer: TokenizerProtocol) -> None:
        self.tokenizer = tokenizer
        self._count = lru_cache(maxsize=256)(tokenizer.count_tokens)

    def count(self, options: Mapping[str, Any]) -> int:
        instructions = options.get("instructions") or ""
        total = self.tokenizer.count_tokens(instructions) if instructions else 0
        for tool in request_tools(options):
            serialized = json.dumps(tool_spec(tool), ensure_ascii=False, sort_keys=True)
            total += self._count(serialized)
        return total
