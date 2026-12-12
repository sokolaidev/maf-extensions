"""Replace older results of host-declared tools with stable instructions to fetch them again."""

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from agent_framework import Content, Message
from agent_framework._compaction import EXCLUDED_KEY, group_messages

from ._preserve import PRESERVE_REASON_KEY, removable_spans, set_preserved
from ._preserve import _marked as _host_preserved  # pyright: ignore[reportPrivateUsage]
from ._shed import durable_message_id
from ._tool_result import can_replace_with_stand_in, refetchable_group
from ._toolsummary import _OWN_HOLDS  # pyright: ignore[reportPrivateUsage]
from ._view_digest import content_digest, json_digest


def notice_settings(tools: Sequence[str] | Mapping[str, str]) -> dict[str, str]:
    if isinstance(tools, str):
        raise ValueError("refetchable_tools needs a sequence of tool names or a notice mapping.")
    notices: dict[str, str] = {}
    for name in tools:
        if not name or not name.strip():
            raise ValueError("A refetchable tool name must be non-empty.")
        notice = (
            tools[name]
            if isinstance(tools, Mapping)
            else f"Removed to save context. Call {name} again with the same arguments if needed."
        )
        if not notice.strip():
            raise ValueError(f"The refetchable notice for {name!r} must be non-empty.")
        notices[name] = notice
    return notices


@dataclass
class NoticeEdit:
    key: str
    start: int
    members: list[Message]
    results: list[tuple[Message, Content, str]]

    def apply(self, before_edit: Callable[[Message], None] | None) -> int:
        written = 0
        for message, result, text in self.results:
            if result.result == text and (
                result.items is None or [i.text for i in result.items] == [text]
            ):
                continue
            if before_edit is not None:
                before_edit(message)
            result.result = text
            if result.items is not None:
                props = result.items[0].additional_properties if result.items else None
                result.items = [Content.from_text(text, additional_properties=props)]
            written += 1
        for message in self.members:
            set_preserved(message, preserved=True, reason="refetchable_tool_result")
        return written


def notice_plan(
    messages: list[Message],
    notices: Mapping[str, str],
    band: list[dict[str, Any]],
    accepted: set[str],
) -> tuple[list[NoticeEdit], list[NoticeEdit]]:
    """Locate accepted edits anywhere and new ones only in the record band."""
    eligible = {group["start_index"] for group in band}
    groups = group_messages(messages)
    removable = removable_spans(messages, groups)
    plans: list[NoticeEdit] = []
    for group in groups:
        start, end = group["start_index"], group["end_index"]
        members = messages[start : end + 1]
        if (
            group.get("kind") != "tool_call"
            or (start, end) not in removable
            or not refetchable_group(members, notices)
            or any(
                m.additional_properties.get(EXCLUDED_KEY)
                or (
                    _host_preserved(m)
                    and m.additional_properties.get(PRESERVE_REASON_KEY) not in _OWN_HOLDS
                )
                for m in members
            )
        ):
            continue
        calls = [c for m in members for c in m.contents if c.type == "function_call"]
        by_id = {c.call_id: notices[str(c.name)] for c in calls}
        results = [(m, c) for m in members for c in m.contents if c.type == "function_result"]
        if (
            not all(by_id)
            or len(calls) != len(by_id)
            or Counter(c.call_id for _, c in results) != Counter(by_id.keys())
            or any(
                c.raw_representation is not None or not can_replace_with_stand_in(c)
                for _, c in results
            )
        ):
            continue
        digests = [content_digest(m.contents) for m in members]
        if None in digests:
            continue
        ids = [m.message_id if durable_message_id(m.message_id) else None for m in members]
        key = json_digest([ids, digests, by_id])
        plans.append(
            NoticeEdit(key, start, members, [(m, c, by_id[c.call_id]) for m, c in results])
        )

    counts = Counter(edit.key for edit in plans)
    unique = [edit for edit in plans if counts[edit.key] == 1]
    return (
        [edit for edit in unique if edit.key in accepted],
        [edit for edit in unique if edit.key not in accepted and edit.start in eligible],
    )
