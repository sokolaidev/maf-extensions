"""Run host exclusion strategies against a private copy of the annotated pass."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from agent_framework import Message
from agent_framework._compaction import (
    EXCLUDE_REASON_KEY,
    EXCLUDED_KEY,
    CompactionStrategy,
    group_messages,
    set_excluded,
)

from ._carryover import Handed
from ._occurrences import function_result_candidates
from ._offload import off_loop
from ._preserve import HOST_EXCLUSION, PRESERVE_REASON_KEY, is_preserved, removal_blocks
from ._request import RECALL_PROMPT_KEY
from ._shed import durable_message_id
from ._toolsummary import (
    PRESERVE_REASON_UNCOVERED,
    PRESERVE_REASON_UNRECORDED,
    _last_reasoning_index,  # pyright: ignore[reportPrivateUsage]
)
from ._view_digest import content_digest, json_digest

# MAF stores this on the completed function call. Only host strategies need to see it.
_CONSUMED = "_agent_compaction_trigger_consumed"


@dataclass(frozen=True)
class HostDecisions:
    keys: tuple[str, ...] = ()
    excluded: tuple[str, ...] = ()
    consumed: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "keys": list(self.keys),
            "excluded": list(self.excluded),
            "consumed": list(self.consumed),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> HostDecisions:
        return cls(tuple(data["keys"]), tuple(data["excluded"]), tuple(data["consumed"]))


def _source_key(members: list[Message], forms: Mapping[int, str | None]) -> str | None:
    # The harness sets author_name when it stores a completed turn.
    identity: list[tuple[str, str | None, str]] = []
    for message in members:
        source = id(message.contents)
        digest = forms[source] if source in forms else content_digest(message.contents)
        if digest is None:
            return None
        mid = message.message_id if durable_message_id(message.message_id) else None
        identity.append((message.role, mid, digest))
    return json_digest(identity)


def host_source_keys(messages: list[Message], handed: Handed | None) -> dict[int, str | None]:
    """Bind each group to its source before a resource edit can rewrite its contents."""
    forms = (
        {}
        if handed is None
        else {id(message.contents): handed.form(i) for i, message in enumerate(handed.stood)}
    )
    return {
        id(messages[int(span["start_index"])]): _source_key(
            messages[span["start_index"] : span["end_index"] + 1], forms
        )
        for span in group_messages(messages)
    }


@dataclass(frozen=True)
class _Group:
    indices: range
    keys: frozenset[str]
    unique: bool
    removable: bool


def _groups(messages: list[Message], originals: dict[int, str | None]) -> list[_Group]:
    spans = group_messages(messages)
    matches = function_result_candidates(messages)
    blocked = removal_blocks(messages, spans, matches=matches)
    paired = {
        call for result, calls in matches.items() if len(calls) == 1 for call in (result, calls[0])
    }
    aliases: list[frozenset[str]] = []
    for span in spans:
        members = messages[span["start_index"] : span["end_index"] + 1]
        key = _source_key(members, {})
        original = originals.get(id(members[0]), key)
        aliases.append(
            frozenset((key, original)) if key is not None and original is not None else frozenset()
        )
    counts: Counter[str] = Counter()
    groups: list[_Group] = []
    for span, names in zip(spans, aliases, strict=True):
        start, end = int(span["start_index"]), int(span["end_index"])
        indices = range(start, end + 1)
        occurrence_keys = frozenset(f"{key}.{counts[key]}" if counts[key] else key for key in names)
        counts.update(names)
        unique = bool(names)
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
                occurrence_keys,
                unique,
                unique and complete and not held and (start, end) not in blocked,
            )
        )
    return groups


def replay_exclusions(
    messages: list[Message], decisions: HostDecisions, handed: Handed | None
) -> bool:
    removed = set(decisions.excluded)
    if not removed and not any(
        m.additional_properties.get(EXCLUDE_REASON_KEY) == HOST_EXCLUSION for m in messages
    ):
        return False
    changed = False
    originals = host_source_keys(messages, handed) if handed is not None else {}
    for group in _groups(messages, originals):
        hide = group.removable and not removed.isdisjoint(group.keys)
        for i in group.indices:
            message = messages[i]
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
        self.excluded = set(decisions.excluded)
        self.consumed = set(decisions.consumed)
        self.calls: dict[tuple[int, int], set[str]] = {}
        for group in self.groups:
            for i in group.indices:
                for j, part in enumerate(self.messages[i].contents):
                    if part.type == "function_call":
                        names: set[str] = (
                            {f"{key}:{i - group.indices.start}:{j}" for key in group.keys}
                            if group.unique
                            else set()
                        )
                        self.calls[i, j] = names
                        if not self.consumed.isdisjoint(names):
                            part.additional_properties[_CONSUMED] = True
        self.hidden = [bool(m.additional_properties.get(EXCLUDED_KEY)) for m in messages]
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
            if hidden == self.hidden[span.start : span.stop]:
                continue
            if not all(hidden) or not group.removable:
                raise ValueError(
                    "Host compaction requires a complete, uniquely identified, removable group."
                )
            self.hidden[span.start : span.stop] = hidden
            self.excluded.update(group.keys)
            self.new_groups.append(span)
        for (i, j), occurrences in self.calls.items():
            if self.messages[i].contents[j].additional_properties.get(_CONSUMED) is True:
                if not occurrences:
                    raise ValueError(
                        "Host compaction requires a uniquely identified trigger occurrence."
                    )
                self.consumed.update(occurrences)

    def commit(self, messages: list[Message], keys: tuple[str, ...]) -> HostDecisions:
        for span in self.new_groups:
            for i in span:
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
            if any(span.start <= retained for span in proposal.new_groups[start:]):
                proposal = previous
    return proposal.commit(history, tuple(strategies)), len(proposal.new_groups)
