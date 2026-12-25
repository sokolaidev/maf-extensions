"""
Restore settled notes and a user boundary around one contiguous batch of records.

The record phase sees the reshaped calls. Only after it has advanced recall may the
merges run, with later notes out of the way while the suffix is numbered.
"""

from __future__ import annotations

from copy import copy
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from agent_framework import Message
from agent_framework._compaction import (
    EXCLUDE_REASON_KEY,
    EXCLUDED_KEY,
    GROUP_ANNOTATION_KEY,
    GROUP_TOKEN_COUNT_KEY,
    SUMMARIZED_BY_SUMMARY_ID_KEY,
    annotate_message_groups,
    set_excluded,
)

from ._anchored import EXCLUDE_REASON
from ._artifacts import USER_SUMMARY_EXCLUDE_REASON, is_marker, is_written_record
from ._carryover import (
    CarriedView,
    Handed,
    _host_state,  # pyright: ignore[reportPrivateUsage]
    _removals_unfit,  # pyright: ignore[reportPrivateUsage]
)
from ._record_replay import (
    RecordEdit,
    ReplayView,
    replacement_identity,
    source_key,
    window_key,
)
from ._tool_rounds import SettledDecline
from ._toolsummary import RECALL_TOOL_NAME, reshapeable_record_groups

if TYPE_CHECKING:
    from ._toolsummary import ToolResultAnchoredSummarizationCompactionStrategy


@dataclass
class StoredRecords:
    """A contiguous batch whose merges can be replayed independently of the rest of the list."""

    start: int
    end: int

    def commit(self, messages: list[Message], records: list[Message], first: int) -> None:
        """Number the merged suffix while later summaries and shed notes are staged away."""
        messages[self.start : self.end] = records
        # The prefix retains its pre-merge group numbers. Deferred notes return with theirs.
        index = self.start + first
        visible = messages[:index] + [m for m in messages[index:] if not is_marker(m)]
        annotate_message_groups(visible, from_index=index)


def prepare_stored_records(
    messages: list[Message],
    handed: Handed,
    carried: CarriedView,
    edits: list[RecordEdit],
    shed_ids: set[str],
    summaries: list[str],
    tool: ToolResultAnchoredSummarizationCompactionStrategy,
    policy: tuple[Any, ...],
    budget: int,
) -> StoredRecords | None:
    """Restore the pre-merge list only for an exact, independent continuation."""
    steady = carried.settled_tools
    size = len(carried.states)
    if (
        steady is None
        or steady.over_budget
        or not carried.portable
        or carried.staged
        or len(messages) < size
        or handed.states[:size] != carried.states
        or handed.links[:size] != carried.links
        or handed.digests[:size] != carried.digests
        or None in carried.digests
        or len(edits) < 3
        or edits[0].text is not None
        or any(not isinstance(edit.text, str) for edit in edits[1:])
        or any(edit.summaries or edit.shed_ids or edit.shed_groups for edit in edits)
        or len(summaries) != 1
        or not shed_ids
        or handed.forms is None
        or handed.forms[:size] != carried.forms
        or len({id(m) for m in messages}) != len(messages)
        or any(
            replacement_identity(m)
            or is_written_record(m)
            or is_marker(m)
            or m.message_id in summaries
            for m in messages
        )
        or any(c.type == "text_reasoning" for m in messages for c in m.contents)
    ):
        return None

    # The entire set must be the accepted batch. A slice cannot prove uniqueness.
    groups = reshapeable_record_groups(messages, replay=True)
    if (
        not groups
        or len(groups) != edits[0].count
        or (
            source_key(messages, groups) != edits[0].sources
            and (edits[0].window is None or window_key(messages, groups) != edits[0].window)
        )
    ):
        return None
    start, end = int(groups[0]["start_index"]), int(groups[-1]["end_index"]) + 1
    if (
        end > size
        or any(
            left["end_index"] + 1 != right["start_index"]
            for left, right in zip(groups, groups[1:], strict=False)
        )
        or any(c.type == "function_call" for m in messages[:start] for c in m.contents)
        or any(m.message_id in shed_ids for m in messages[start:end])
        or any(
            c.type == "function_call" and c.name == RECALL_TOOL_NAME
            for m in messages[end:]
            for c in m.contents
        )
    ):
        return None

    projected = [*carried.view, *messages[size:]]
    if isinstance(
        steady.measure(
            projected,
            policy,
            tokenizer=tool.tokenizer,
            budget=budget,
            trigger=int(budget * tool.trigger_fraction),
            shed_ids=shed_ids,
            shed_groups=set(),
        ),
        SettledDecline,
    ):
        return None
    if _removals_unfit(
        carried.view,
        messages,
        {i for i, m in enumerate(messages) if m.additional_properties.get(EXCLUDED_KEY)},
        messages[size:],
    ):
        return None
    layout = _surrounding_history(messages, handed, carried, start, end, summaries[0], shed_ids)
    if layout is None:
        return None
    prefix, suffix, boundary = layout
    block = messages[start:end]
    local = [
        dict(g, start_index=g["start_index"] - start, end_index=g["end_index"] - start)
        for g in groups
    ]
    tool.reshape_records(block, local, replay=True)
    entry = ReplayView([*prefix, *block, *suffix, *messages[size:]]).fork().messages
    annotate_message_groups(entry, from_index=boundary)
    messages[:] = entry
    return StoredRecords(len(prefix), len(prefix) + len(block))


def _surrounding_history(
    messages: list[Message],
    handed: Handed,
    carried: CarriedView,
    start: int,
    end: int,
    summary: str,
    shed_ids: set[str],
) -> tuple[list[Message], list[Message], int] | None:
    """Keep stored messages on either side of the records, restoring only the boundary and notes."""
    prefix: list[Message] = []
    suffix: list[Message] = []
    shed: set[str] = set()
    placed = 0
    boundary = None
    for member in carried.view:
        if replacement_identity(member):
            continue
        if member.message_id == summary:
            if placed >= start or boundary is not None:
                return None
            boundary = len(prefix)
        elif is_marker(member):
            if start < placed < end:
                return None
        else:
            if placed >= len(carried.standing) or carried.standing[placed] is not member:
                return None
            source = messages[placed]
            if source.message_id != member.message_id:
                return None
            i = placed
            placed += 1
            if start <= i < end:
                continue
            props = source.additional_properties
            if props.get(EXCLUDE_REASON_KEY) == EXCLUDE_REASON:
                if not props.get(EXCLUDED_KEY) or source.message_id is None:
                    return None
                shed.add(source.message_id)
            kept = member.additional_properties
            if props[GROUP_ANNOTATION_KEY].get(GROUP_TOKEN_COUNT_KEY) != kept[
                GROUP_ANNOTATION_KEY
            ].get(GROUP_TOKEN_COUNT_KEY):
                return None
            state = _host_state(member)
            if state == handed.states[i]:
                member = source
            elif (
                i < start
                and source.role == "user"
                and not props.get(EXCLUDED_KEY)
                and kept.get(EXCLUDE_REASON_KEY) == USER_SUMMARY_EXCLUDE_REASON
                and kept[GROUP_ANNOTATION_KEY].get(SUMMARIZED_BY_SUMMARY_ID_KEY) == summary
            ):
                member = copy(source)
                member.additional_properties = dict(props)
                annotation = dict(props[GROUP_ANNOTATION_KEY])
                annotation[SUMMARIZED_BY_SUMMARY_ID_KEY] = summary
                member.additional_properties[GROUP_ANNOTATION_KEY] = annotation
                set_excluded(member, excluded=True, reason=USER_SUMMARY_EXCLUDE_REASON)
                if _host_state(member) != state:
                    return None
            else:
                return None
        (prefix if placed <= start else suffix).append(member)
    if placed != len(carried.standing) or boundary is None or shed != shed_ids:
        return None
    return prefix, suffix, boundary
