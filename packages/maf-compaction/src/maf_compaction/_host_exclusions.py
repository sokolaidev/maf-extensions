"""Run host exclusion strategies against a private copy of the annotated pass."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping
from copy import copy, deepcopy
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from agent_framework import FunctionTool, Message, UnloadSkillsCompactionStrategy
from agent_framework._compaction import (
    EXCLUDE_REASON_KEY,
    EXCLUDED_KEY,
    CompactionStrategy,
    group_messages,
    set_excluded,
)

from ._artifacts import is_generated_message
from ._carryover import Handed
from ._host_sources import host_occurrence_keys, host_source_keys
from ._occurrences import function_result_candidates
from ._offload import off_loop
from ._preserve import (
    HOST_CLAIM_KEY,
    HOST_EXCLUSION,
    PRESERVE_REASON_KEY,
    is_preserved,
    removal_blocks,
)
from ._record_replay import RECORD_ANCHOR_EXCLUDE_REASON
from ._request import RECALL_PROMPT_KEY
from ._shed import durable_message_id
from ._toolsummary import (
    PRESERVE_REASON_UNCOVERED,
    PRESERVE_REASON_UNRECORDED,
    _last_reasoning_index,  # pyright: ignore[reportPrivateUsage]
)
from ._view_digest import json_digest

if TYPE_CHECKING:
    from agent_framework._tools import ApprovalMode


# MAF stores this on the completed function call. Only host strategies need to see it.
_CONSUMED = "_agent_compaction_trigger_consumed"


@dataclass(frozen=True)
class HostDecisions:
    keys: tuple[str, ...] = ()
    excluded: tuple[str, ...] = ()
    consumed: tuple[str, ...] = ()
    duplicate_counts: tuple[tuple[str, int], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "keys": list(self.keys),
            "excluded": list(self.excluded),
            "consumed": list(self.consumed),
            **({"duplicate_counts": dict(self.duplicate_counts)} if self.duplicate_counts else {}),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> HostDecisions:
        return cls(
            tuple(data["keys"]),
            tuple(data["excluded"]),
            tuple(data["consumed"]),
            tuple(sorted(data.get("duplicate_counts", {}).items())),
        )


@dataclass(frozen=True)
class _Group:
    indices: range
    key: str | None
    removable: bool


def _groups(messages: list[Message], originals: dict[int, str | None]) -> list[_Group]:
    spans = group_messages(messages)
    matches = function_result_candidates(messages)
    blocked = removal_blocks(messages, spans, matches=matches)
    paired = {
        call for result, calls in matches.items() if len(calls) == 1 for call in (result, calls[0])
    }
    keys = host_occurrence_keys(messages, spans, originals)
    groups: list[_Group] = []
    anchor: str | None = None
    for span in spans:
        start, end = int(span["start_index"]), int(span["end_index"])
        indices = range(start, end + 1)
        key = keys[id(messages[start])]
        anchored = any(
            durable_message_id(messages[i].message_id)
            or any(part.type == "function_call" and part.call_id for part in messages[i].contents)
            for i in indices
        )
        if anchored:
            if not any(is_generated_message(messages[i]) for i in indices):
                anchor = _source_family(key) if key else None
        elif anchor is not None and key is not None:
            key = json_digest((anchor, _source_family(key)))
        held = any(
            is_preserved(messages[i])
            and messages[i].additional_properties.get(PRESERVE_REASON_KEY)
            not in (PRESERVE_REASON_UNRECORDED, PRESERVE_REASON_UNCOVERED)
            for i in indices
        )
        complete = all(
            (i, j) in paired
            for i in indices
            for j, part in enumerate(messages[i].contents)
            if part.type in ("function_call", "function_result")
        )
        groups.append(
            _Group(
                indices,
                key,
                key is not None and complete and not held and (start, end) not in blocked,
            )
        )
    return groups


def _skill_selection_view(
    messages: list[Message],
) -> tuple[list[Message], list[tuple[Message, Message]]]:
    view = list(messages)
    exposed: list[tuple[Message, Message]] = []
    for group in _groups(messages, {}):
        members = messages[group.indices.start : group.indices.stop]
        if group.removable and not any(m.additional_properties.get(EXCLUDED_KEY) for m in members):
            continue
        reveal = group.removable and all(
            m.additional_properties.get(EXCLUDED_KEY)
            and m.additional_properties.get(EXCLUDE_REASON_KEY) == RECORD_ANCHOR_EXCLUDE_REASON
            for m in members
        )
        for index in group.indices:
            original = messages[index]
            if not reveal and original.additional_properties.get(EXCLUDED_KEY):
                continue
            projected = copy(original)
            view[index] = projected
            projected.additional_properties = dict(original.additional_properties)
            set_excluded(projected, excluded=not reveal)
            if reveal:
                projected.additional_properties.pop(EXCLUDE_REASON_KEY, None)
                exposed.append((original, projected))
    return view, exposed


class RecordAwareUnloadSkillsCompactionStrategy:
    """Let a model-triggered unload also claim complete skill groups hidden by a record.

    Wrap this selector in AgentTriggeredCompactionStrategy and register it in host_strategies.
    """

    def __init__(
        self,
        *,
        tool_name: str = UnloadSkillsCompactionStrategy.DEFAULT_TOOL_NAME,
        approval_mode: ApprovalMode = "never_require",
    ) -> None:
        self._selector = UnloadSkillsCompactionStrategy(
            tool_name=tool_name, approval_mode=approval_mode
        )

    def create_trigger_tool(self) -> FunctionTool:
        return self._selector.create_trigger_tool()

    async def __call__(self, messages: list[Message]) -> bool:
        view, exposed = await off_loop(_skill_selection_view, messages)
        changed = await self._selector(view)
        for original, projected in exposed:
            if projected.additional_properties.get(EXCLUDED_KEY):
                set_excluded(
                    original,
                    excluded=True,
                    reason=projected.additional_properties[EXCLUDE_REASON_KEY],
                )
        return changed


def _source_family(key: str) -> str:
    return key.partition(":")[0].partition(".")[0]


def _occurrence_counts(groups: list[_Group]) -> Counter[str]:
    return Counter(_source_family(g.key) for g in groups if g.key is not None)


def _ambiguous_families(counts: Counter[str], decisions: HostDecisions) -> set[str]:
    ambiguous = {key for key, count in counts.items() if count > 1}
    ambiguous.update(key for key, _ in decisions.duplicate_counts)
    return ambiguous


def replay_exclusions(
    messages: list[Message], decisions: HostDecisions, handed: Handed | None
) -> bool:
    removed = set(decisions.excluded)
    if not removed and not any(
        m.additional_properties.get(HOST_CLAIM_KEY)
        or m.additional_properties.get(EXCLUDE_REASON_KEY) == HOST_EXCLUSION
        for m in messages
    ):
        return False
    changed = False
    originals = host_source_keys(messages, handed) if handed is not None else {}
    groups = _groups(messages, originals)
    missing = _ambiguous_families(_occurrence_counts(groups), decisions)
    for group in groups:
        hide = (
            group.removable
            and group.key is not None
            and group.key in removed
            and _source_family(group.key) not in missing
        )
        for i in group.indices:
            message = messages[i]
            if hide:
                message.additional_properties[HOST_CLAIM_KEY] = True
            else:
                message.additional_properties.pop(HOST_CLAIM_KEY, None)
            if hide and not message.additional_properties.get(EXCLUDED_KEY):
                changed |= set_excluded(message, excluded=True, reason=HOST_EXCLUSION)
            elif (
                not hide and message.additional_properties.get(EXCLUDE_REASON_KEY) == HOST_EXCLUSION
            ):
                message.additional_properties.pop(EXCLUDE_REASON_KEY)
                changed |= set_excluded(message, excluded=False)
    return changed


def _form(message: Message) -> str:
    """Serialized message except the fields the host is allowed to change."""
    form = message.to_dict()
    props = form.get("additional_properties", {})
    for flag in (EXCLUDED_KEY, EXCLUDE_REASON_KEY):
        props.pop(flag, None)
    for part in form.get("contents", []):
        if part["type"] == "function_call":
            extras = part.get("additional_properties", {})
            extras.pop(_CONSUMED, None)
            if not extras:
                part.pop("additional_properties", None)
    return json.dumps(form, sort_keys=True, separators=(",", ":"))


class _Proposal:
    def __init__(
        self, messages: list[Message], decisions: HostDecisions, originals: dict[int, str | None]
    ) -> None:
        self.groups = _groups(messages, originals)
        self.messages = deepcopy(messages)
        self.members = tuple(self.messages)
        self.forms = [_form(m) for m in messages]
        missing = _ambiguous_families(_occurrence_counts(self.groups), decisions)
        self.excluded = {key for key in decisions.excluded if _source_family(key) not in missing}
        self.consumed = {key for key in decisions.consumed if _source_family(key) not in missing}
        self.ambiguous = missing
        self.calls: dict[tuple[int, int], str | None] = {}
        for group in self.groups:
            for i in group.indices:
                for j, part in enumerate(self.messages[i].contents):
                    if part.type == "function_call":
                        name = (
                            f"{group.key}:{i - group.indices.start}:{j}"
                            if group.key is not None
                            else None
                        )
                        self.calls[i, j] = name
                        if name in self.consumed:
                            part.additional_properties[_CONSUMED] = True
        self.hidden = [bool(m.additional_properties.get(EXCLUDED_KEY)) for m in messages]
        self.reasons = [m.additional_properties.get(EXCLUDE_REASON_KEY) for m in messages]
        self.new_groups: list[range] = []

    def accept(self) -> None:
        if len(self.messages) != len(self.members) or any(
            m is not original or _form(m) != form
            for m, original, form in zip(self.messages, self.members, self.forms, strict=True)
        ):
            raise ValueError("Host compaction strategies may only exclude complete groups.")
        for group in self.groups:
            span = group.indices
            hidden = [bool(self.messages[i].additional_properties.get(EXCLUDED_KEY)) for i in span]
            reasons = [self.messages[i].additional_properties.get(EXCLUDE_REASON_KEY) for i in span]
            prior_reasons = self.reasons[span.start : span.stop]
            explicit = all(hidden) and all(
                new is not None and new != old
                for new, old in zip(reasons, prior_reasons, strict=True)
            )
            if hidden == self.hidden[span.start : span.stop] and not explicit:
                continue
            if not all(hidden) or not group.removable or group.key is None:
                raise ValueError(
                    "Host compaction requires a complete, uniquely identified, removable group."
                )
            self.hidden[span.start : span.stop] = hidden
            self.reasons[span.start : span.stop] = reasons
            if group.key not in self.excluded and span not in self.new_groups:
                self.new_groups.append(span)
            if _source_family(group.key) not in self.ambiguous:
                self.excluded.add(group.key)
        for (i, j), occurrence in self.calls.items():
            if self.messages[i].contents[j].additional_properties.get(_CONSUMED) is True:
                if occurrence is None:
                    raise ValueError(
                        "Host compaction requires a uniquely identified trigger occurrence."
                    )
                if _source_family(occurrence) not in self.ambiguous:
                    self.consumed.add(occurrence)

    def commit(self, messages: list[Message], keys: tuple[str, ...]) -> HostDecisions:
        for span in self.new_groups:
            for i in span:
                messages[i].additional_properties[HOST_CLAIM_KEY] = True
                if not messages[i].additional_properties.get(EXCLUDED_KEY):
                    set_excluded(messages[i], excluded=True, reason=HOST_EXCLUSION)
        if not self.excluded and not self.consumed:
            return HostDecisions()
        return HostDecisions(keys, tuple(sorted(self.excluded)), tuple(sorted(self.consumed)))


async def host_exclusions(
    messages: list[Message],
    strategies: Mapping[str, CompactionStrategy],
    decisions: HostDecisions,
    originals: dict[int, str | None],
) -> tuple[HostDecisions, int]:
    # The middleware appends its transient recall instruction after the completed tool group.
    history = [m for m in messages if not m.additional_properties.get(RECALL_PROMPT_KEY)]
    try:
        proposal = await off_loop(_Proposal, history, decisions, originals)
    except (TypeError, ValueError, RecursionError):
        # An opaque host value cannot be handed to a strategy in an isolated copy.
        return decisions, 0
    protected = _last_reasoning_index(history)
    for strategy in strategies.values():
        previous = await off_loop(deepcopy, proposal) if protected >= 0 else None
        start = len(proposal.new_groups)
        await strategy(proposal.messages)
        await off_loop(proposal.accept)
        if previous is not None:
            retained = _last_reasoning_index(proposal.messages)
            if any(
                not previous.hidden[i]
                for span in proposal.new_groups[start:]
                for i in span
                if i <= retained
            ):
                proposal = previous
    return proposal.commit(history, tuple(strategies)), len(proposal.new_groups)
