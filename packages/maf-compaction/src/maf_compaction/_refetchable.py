"""Replace older results of host-declared tools with stable instructions to fetch them again."""

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from copy import copy
from dataclasses import dataclass
from typing import Any

from agent_framework import Content, Message, TokenizerProtocol
from agent_framework._compaction import EXCLUDED_KEY, group_messages

from ._media import MediaTokenEstimator
from ._preserve import (
    PRESERVE_REASON_KEY,
    pending_result_messages,
    removable_spans,
    set_preserved,
)
from ._preserve import _marked as _host_preserved  # pyright: ignore[reportPrivateUsage]
from ._shed import durable_message_id
from ._superseded import has_resource_edit
from ._tool_result import can_replace_with_stand_in, refetchable_group
from ._toolsummary import REFETCHABLE_HOLD, REFETCHABLE_HOLDS
from ._view_digest import content_digest, json_digest

type RefetchableNotice = Callable[[str, Content], str | None]
"""Return the notice for one tool's result, or ``None`` for the tool's fixed notice.

Called with the tool name and the result on every pass, so it must read only what stays with the
result, and return the same text once the result holds that text. It must not change the result.
"""


def _write_notice(result: Content, text: str) -> None:
    result.result = text
    if result.items is not None:
        props = result.items[0].additional_properties if result.items else None
        result.items = [Content.from_text(text, additional_properties=props)]


def _holds(result: Content, text: str) -> bool:
    return result.result == text and (
        result.items is None or [item.text for item in result.items] == [text]
    )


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


def _notice_for(name: str, result: Content, fixed: str, notice_of: RefetchableNotice | None) -> str:
    # A fixed notice in place stays, as replaying it over the original result would put it back.
    if notice_of is None or _holds(result, fixed) or (text := notice_of(name, result)) is None:
        return fixed
    if not text.strip():
        raise ValueError(f"The refetchable notice for {name!r} must be non-empty.")
    noticed = copy(result)
    _write_notice(noticed, text)
    if notice_of(name, noticed) != text:
        raise ValueError(
            f"refetchable_notice must return the same text for a {name!r} result holding it."
        )
    return text


@dataclass
class NoticeEdit:
    key: str
    start: int
    members: list[Message]
    results: list[tuple[Message, Content, str]]

    def shrinks(self, tokenizer: TokenizerProtocol) -> bool:
        return self.saving(tokenizer) > 0

    def saving(self, tokenizer: TokenizerProtocol) -> int:
        """Price the complete replacement with the same message counter as the sending budget."""
        estimator = (
            tokenizer
            if isinstance(tokenizer, MediaTokenEstimator)
            else MediaTokenEstimator(tokenizer)
        )
        notices = {id(result): text for _, result, text in self.results}
        before = after = 0
        for member in self.members:
            preview = copy(member)
            preview.additional_properties = dict(member.additional_properties)
            preview.contents = list[Content]()
            for part in member.contents:
                if (text := notices.get(id(part))) is not None:
                    part = copy(part)
                    _write_notice(part, text)
                preview.contents.append(part)
            set_preserved(preview, preserved=True, reason=REFETCHABLE_HOLD)
            before += estimator.count_message_tokens(member)
            after += estimator.count_message_tokens(preview)
        return before - after

    def apply(self, before_edit: Callable[[Message], None] | None) -> int:
        written = 0
        for message, result, text in self.results:
            if _holds(result, text):
                continue
            if before_edit is not None:
                before_edit(message)
            _write_notice(result, text)
            written += 1
        for message in self.members:
            set_preserved(message, preserved=True, reason=REFETCHABLE_HOLD)
        return written


def _unanswered_starts(messages: list[Message], groups: list[dict[str, Any]]) -> set[int]:
    """Return where the tool rounds start whose results the model has not answered.

    The newest included round with no assistant message behind it, and any round holding a
    result the current call carries in: a notice there asks the model to repeat a call whose
    answer it has yet to read.
    """
    pending = {id(message) for message in pending_result_messages(messages)}
    starts = {
        int(group["start_index"])
        for group in groups
        if any(
            id(message) in pending
            for message in messages[group["start_index"] : group["end_index"] + 1]
        )
    }
    for group in reversed(groups):
        members = [
            message
            for message in messages[group["start_index"] : group["end_index"] + 1]
            if not message.additional_properties.get(EXCLUDED_KEY)
        ]
        if not members:
            continue
        if group.get("kind") == "tool_call":
            starts.add(int(group["start_index"]))
            break
        if any(message.role == "assistant" for message in members):
            break
    return starts


def notice_plan(
    messages: list[Message],
    notices: Mapping[str, str],
    band: list[dict[str, Any]],
    accepted: set[str],
    *,
    anywhere: bool = False,
    notice_of: RefetchableNotice | None = None,
) -> tuple[list[NoticeEdit], list[NoticeEdit]]:
    """Locate accepted edits anywhere and new ones only in the record band.

    New ones never land on a round the model has not answered. With ``anywhere``, for a prompt
    nothing else has brought within its budget, they are planned in every other group. An edit
    accepted with the fixed notices keeps them when ``notice_of`` would now say otherwise.
    """
    groups = group_messages(messages)
    eligible = (
        {int(group["start_index"]) for group in groups}
        if anywhere
        else {int(group["start_index"]) for group in band}
    ) - _unanswered_starts(messages, groups)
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
                    and m.additional_properties.get(PRESERVE_REASON_KEY) not in REFETCHABLE_HOLDS
                )
                for m in members
            )
        ):
            continue
        calls = [c for m in members for c in m.contents if c.type == "function_call"]
        names = {c.call_id: str(c.name) for c in calls}
        by_id: dict[str | None, str] = {call_id: notices[name] for call_id, name in names.items()}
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
        ids = [m.message_id if durable_message_id(m.message_id) else None for m in members]
        if not any(ids):
            continue
        digests = [content_digest(m.contents) for m in members]
        if None in digests:
            continue
        fixed_key = json_digest([ids, digests, by_id])
        if notice_of is not None and fixed_key not in accepted:
            by_id = {
                call_id: _notice_for(names[call_id], c, by_id[call_id], notice_of)
                for _, c in results
                if (call_id := c.call_id)
            }
        key = json_digest([ids, digests, by_id])
        if key not in accepted and any(has_resource_edit(m) for m in members):
            eligible.discard(start)
        plans.append(
            NoticeEdit(key, start, members, [(m, c, by_id[c.call_id]) for m, c in results])
        )

    counts = Counter(edit.key for edit in plans)
    unique = [edit for edit in plans if counts[edit.key] == 1]
    return (
        [edit for edit in unique if edit.key in accepted],
        [edit for edit in unique if edit.key not in accepted and edit.start in eligible],
    )
