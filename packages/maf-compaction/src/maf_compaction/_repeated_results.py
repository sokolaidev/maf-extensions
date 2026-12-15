"""Match opted-in plain-text tool results and maintain their source-bound notices."""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from typing import Any, Final

from agent_framework import Content, Message
from agent_framework._compaction import EXCLUDED_KEY

from ._anchored import _SHORTENED  # pyright: ignore[reportPrivateUsage]
from ._carryover import SUPERSEDED_RESULTS_KEY
from ._preserve import _marked as _host_preserved  # pyright: ignore[reportPrivateUsage]
from ._shed import durable_message_id
from ._tool_result import can_replace_with_stand_in
from ._toolsummary import _ROWS_OMITTED  # pyright: ignore[reportPrivateUsage]
from ._view_digest import json_digest

REPEATED_RESULT_TEMPLATE: Final = (
    "[Identical result returned by call {call_id}. If its full text is no longer in context, "
    "read the resource again.]"
)
RESULT_ABSENT: Final = "[Repeated result: the full content is no longer in context.]"
REPEAT_KEY: Final = "repeated_result"
_RESULT_FIELDS = {"additional_properties", "call_id", "id", "items", "result"}
_PLAIN_RESULT = Content.from_function_result("id", result="").to_dict(exclude=_RESULT_FIELDS)
_CALL_ID = re.compile(r"[^\s\[\]]+")
_NOTICE = re.compile(
    re.escape(REPEATED_RESULT_TEMPLATE).replace(re.escape("{call_id}"), f"({_CALL_ID.pattern})")
)

type _Binding = tuple[str, int, str, str]


def _notice(call_id: str) -> str:
    return REPEATED_RESULT_TEMPLATE.format(call_id=call_id) if call_id else RESULT_ABSENT


def is_repeated_notice(text: str) -> bool:
    return text == RESULT_ABSENT or _NOTICE.fullmatch(text) is not None


def is_repeat_key(key: str) -> bool:
    return key.startswith(f'["{REPEAT_KEY}",')


@dataclass(slots=True)
class RepeatCandidate:
    message: Message
    result: Content
    slot: int
    tool: str
    arguments: Mapping[str, Any]
    minimum: int

    def binding(self, call_id: str) -> _Binding | None:
        message_id = self.message.message_id
        if not message_id or not durable_message_id(message_id):
            return None
        try:
            call = json_digest([self.tool, self.arguments])
        except (TypeError, ValueError):
            return None
        return message_id, self.slot, call_id, call


@dataclass(slots=True)
class _Copy:
    candidate: RepeatCandidate
    key: str | None
    call_id: str
    recorded_target: str | None
    protected: bool


def _body_parts(result: Content, text: str) -> list[str] | None:
    if (
        result.raw_representation is not None
        or result.to_dict(exclude=_RESULT_FIELDS) != _PLAIN_RESULT
        or not can_replace_with_stand_in(result)
    ):
        return None
    parts = [item.text or "" for item in result.items] if result.items is not None else [text]
    return parts if "\n".join(parts) == text else None


def _recorded(accepted: Mapping[str, str]) -> dict[_Binding, tuple[str, str, str]]:
    recorded: dict[_Binding, tuple[str, str, str]] = {}
    for key, target in accepted.items():
        if is_repeat_key(key):
            _, message, slot, call_id, (call, body) = json.loads(key)
            recorded[message, slot, call_id, call] = (key, body, target)
    return recorded


def _repeat_groups(
    candidates: list[RepeatCandidate],
    messages: list[Message],
    accepted: Mapping[str, str],
    *,
    barrier: int,
    is_stand_in: Callable[[object], bool],
) -> Iterator[tuple[list[_Copy], set[int]]]:
    positions = {id(message): i for i, message in enumerate(messages)}
    recorded = _recorded(accepted)
    result_ids = Counter(
        content.call_id
        for message in messages
        if not message.additional_properties.get(EXCLUDED_KEY)
        for content in message.contents
        if content.type == "function_result"
    )
    reused_occurrences = Counter(
        (candidate.message.message_id, candidate.slot, candidate.result.call_id)
        for candidate in candidates
        if result_ids[candidate.result.call_id] > 1
    )
    groups: dict[tuple[str, str], list[_Copy]] = defaultdict(list)
    for candidate in candidates:
        result, message = candidate.result, candidate.message
        text, call_id = result.result, result.call_id
        if not isinstance(text, str) or not call_id or not _CALL_ID.fullmatch(call_id):
            continue
        notice = is_stand_in(text)
        if not notice and (
            len(text) < candidate.minimum
            or text.startswith(_ROWS_OMITTED)
            or _SHORTENED.search(text)
        ):
            continue
        parts = _body_parts(result, text)
        if parts is None:
            continue
        binding = candidate.binding(call_id)
        prior = recorded.get(binding) if binding is not None else None
        key, digest, target = prior or (None, None, None)
        protected = positions[id(message)] <= barrier or _host_preserved(message)
        if notice:
            if digest is None or target is None or not is_repeated_notice(text):
                continue
            marked = message.additional_properties.get(SUPERSEDED_RESULTS_KEY, [])
            if text != _notice(target):
                if not isinstance(marked, list) or f"{candidate.slot}:{call_id}" not in marked:
                    continue
                if protected:
                    match = _NOTICE.fullmatch(text)
                    target = match[1] if match else ""
        else:
            body = json_digest(parts)
            if digest != body:
                key, target = None, None
            elif _host_preserved(message):
                target = None
            digest = body
            if binding is not None and prior is None:
                message_id, slot, _, call = binding
                key = json.dumps([REPEAT_KEY, message_id, slot, call_id, [call, digest]])
        # A reused ID cannot name a full copy. An accepted edit can still identify its source.
        if result_ids[call_id] > 1 and (
            target is None or reused_occurrences[message.message_id, candidate.slot, call_id] != 1
        ):
            continue
        groups[candidate.tool, digest].append(_Copy(candidate, key, call_id, target, protected))

    for copies in groups.values():
        targets = {copy.recorded_target for copy in copies if copy.protected}
        pinned = {
            id(copy.candidate.result)
            for copy in copies
            if copy.call_id in targets
            and result_ids[copy.call_id] == 1
            and not is_repeated_notice(copy.candidate.result.result)
        }
        yield copies, pinned


def protected_repeat_targets(
    candidates: list[RepeatCandidate],
    messages: list[Message],
    accepted: Mapping[str, str],
    *,
    barrier: int,
    is_stand_in: Callable[[object], bool],
) -> set[int]:
    """Identify full results that a protected notice needs before resource supersession."""
    groups = _repeat_groups(
        candidates, messages, accepted, barrier=barrier, is_stand_in=is_stand_in
    )
    return {result_id for _, pinned in groups for result_id in pinned}


@dataclass(slots=True)
class RepeatNotice:
    """A new notice a pass may make, with the notices naming its copy that it would move.

    ``saving`` is what it reclaims from the prompt as last sent, where a moved notice was
    already one.
    """

    copy: RepeatCandidate
    text: str
    moved: list[RepeatCandidate]
    saving: int


type RepeatHold = Callable[[list[RepeatNotice]], AbstractSet[int]]


def repeated_edits(
    candidates: list[RepeatCandidate],
    messages: list[Message],
    accepted: dict[str, str],
    *,
    barrier: int,
    is_stand_in: Callable[[object], bool],
    repair_only: bool = False,
    hold: RepeatHold | None = None,
) -> Iterator[tuple[RepeatCandidate, str]]:
    """Point every copy but the newest full one at it, replaying signed prefixes exactly.

    ``hold`` is shown every new notice and returns the ones held, by their place in the list:
    a held copy stays whole. A notice already made keeps naming its copy while that copy stays
    whole, and is moved to the newest copy once it does not.
    """
    plans: list[tuple[list[_Copy], str, list[_Copy], int]] = []
    notices: list[RepeatNotice] = []
    for copies, pinned in list(
        _repeat_groups(candidates, messages, accepted, barrier=barrier, is_stand_in=is_stand_in)
    ):
        for copy in copies:
            if id(copy.candidate.result) in pinned:
                if copy.key is not None:
                    accepted.pop(copy.key, None)
                copy.recorded_target = None
        full = [copy for copy in copies if copy.recorded_target is None]
        newest = full[-1].call_id if full else ""
        text = _notice(newest)
        fresh = [
            copy
            for copy in full
            if not repair_only
            and copy.key is not None
            and not copy.protected
            and id(copy.candidate.result) not in pinned
            and copy.call_id != newest
            and len(text) < len(copy.candidate.result.result)
        ]
        plans.append((copies, newest, fresh, len(notices)))
        if hold is None:
            continue
        naming: dict[str, list[RepeatCandidate]] = defaultdict(list)
        for other in copies:
            if other.recorded_target is not None and not other.protected:
                naming[other.recorded_target].append(other.candidate)
        for copy in fresh:
            moved = naming.get(copy.call_id, [])
            saving = len(copy.candidate.result.result) - len(text)
            saving += len(moved) * (len(_notice(copy.call_id)) - len(text))
            notices.append(RepeatNotice(copy.candidate, text, moved, saving))
    held = hold(notices) if hold is not None and notices else frozenset[int]()
    for copies, newest, fresh, start in plans:
        made = {id(copy.candidate.result) for i, copy in enumerate(fresh) if start + i not in held}
        whole = {
            copy.call_id
            for copy in copies
            if copy.recorded_target is None and id(copy.candidate.result) not in made
        }
        for copy in copies:
            candidate, key, old = copy.candidate, copy.key, copy.recorded_target
            if key is None or (old is None and id(candidate.result) not in made):
                continue
            target = old if old is not None and (copy.protected or old in whole) else newest
            replacement = _notice(target)
            accepted[key] = target
            if replacement != candidate.result.result:
                yield candidate, replacement
