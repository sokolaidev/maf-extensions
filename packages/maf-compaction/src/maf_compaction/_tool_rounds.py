"""Recognize independent tool rounds appended to an unchanged, settled history."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, cast

from agent_framework import Content, Message, TokenizerProtocol
from agent_framework._compaction import (
    EXCLUDED_KEY,
    GROUP_ANNOTATION_KEY,
    GROUP_TOKEN_COUNT_BASIS_KEY,
    GROUP_TOKEN_COUNT_KEY,
    SUMMARIZED_BY_SUMMARY_ID_KEY,
    SUMMARY_OF_GROUP_IDS_KEY,
    SUMMARY_OF_MESSAGE_IDS_KEY,
    _token_count,  # pyright: ignore[reportPrivateUsage]
    annotate_message_groups,
    group_messages,
    included_token_count,
)

from ._artifacts import RECORD_MARKER
from ._media import annotate_token_counts
from ._preserve import (
    _ATTRIBUTION_KEY,  # pyright: ignore[reportPrivateUsage]
    PRESERVE_REASON_KEY,
    PRESERVED_KEY,
    is_preserved,
    stands_in,
)
from ._shed import positional_shed_sources, unique_shed_groups
from ._toolsummary import (
    PRESERVE_REASON_UNRECORDED,
    RECALL_TOOL_NAME,
    _droppable_groups_after,  # pyright: ignore[reportPrivateUsage]
    _newest_record_identity,  # pyright: ignore[reportPrivateUsage]
    active_record_groups,
    find_record_index,
)


class SettledDecline(StrEnum):
    """Why a carried pass could not reuse the settled prefix the pass before it left."""

    #: The pass before did not settle: it changed the list and ran over budget, failed, or was
    #: not a carried pass.
    UNSETTLED = "the pass before did not settle its rounds"
    #: A phase of the strategy is overridden, so every pass runs the phases in full.
    OVERRIDDEN_PHASE = "a phase is overridden"
    #: A hook rewrites tool result text, so every pass runs the phases in full.
    RESULT_REWRITE = "a hook rewrites tool result text"
    #: The record phase counts with another tokenizer, or the tokenizer counts structure.
    TOKENIZER = "the tokenizer cannot count a settled prefix"
    #: The pass before rebuilt the list rather than continuing a view.
    REBUILT = "the pass before rebuilt the list"
    #: A stored-history pass took the settled rounds since the pass before.
    STORED_PASS = "a stored-history pass ran since the pass before"
    #: The view was restored from the store, so no pass in this process settled it.
    RESTORED = "the view was restored, not carried"
    #: The pass before edited the list, so its output was not yet a settled history.
    CHANGED = "the pass before changed the list"
    #: The pass before counted a different size than the list it left holds.
    COUNT_DRIFT = "the pass before measured a different size than it left"
    #: The pass before left a list other than the one this call took up.
    VIEW_LENGTH = "the pass before left a list of another length"
    # The last round of the pass before, or a round added since, is not plain tool calls:
    #: not an assistant message followed by a tool message,
    NOT_A_PAIR = "a round is not a call message followed by one tool message"
    #: a message carries a property other than attribution, exclusion and grouping,
    HOST_PROPERTIES = "a round's message carries another property"
    #: a message is excluded or stands in a summary,
    EXCLUDED_OR_SUMMARY = "a round's message is excluded or stands in a summary"
    #: the call message declares no call, or holds content other than text and calls,
    CALL_CONTENT = "a round's call message holds other than text and calls"
    #: a call is the recall tool and a result is a record,
    RECORD_CALL = "a round's call wrote a record"
    #: a call is the recall tool and no result is a record,
    RECALL_CALL = "a round's call is a recall that wrote no record"
    #: a call is a hosted call,
    HOSTED_CALL = "a round's call is a hosted call"
    #: a call is informational only,
    INFORMATIONAL_CALL = "a round's call is informational only"
    #: a result is not a plain string, or its items do not repeat it as one text,
    RICH_RESULT = "a round's result is not plain text"
    #: or the tool message does not hold one function result for each call, matched by call id.
    UNANSWERED = "a round's results do not answer its calls one for one"
    #: A record stands in the last round of the pass before.
    RECORD_AT_TAIL = "a record stands in the last round"
    #: The last round is not a group of its own, or the kept head is not yet full.
    GROUPING = "the last round is not its own group or the kept head is not full"
    #: One message object is listed twice, or a shed member is not in the list.
    SHARED_MESSAGES = "a message object is listed twice or a shed member is missing"
    #: A round reuses an id an earlier message holds.
    REUSED_ID = "a round reuses an earlier id"
    #: The list holds content other than text, reasoning, calls and results.
    CONTENT = "the list holds content other than text, reasoning, calls and results"
    #: The record journal, shed sets, decisions or settings moved since the pass before.
    POLICY = "the decisions or settings moved"
    #: The list is not the one the pass before left plus whole rounds.
    NOT_APPENDED = "the list is not the last one plus whole rounds"
    #: Messages share property or annotation objects.
    SHARED_PROPERTIES = "messages share property objects"
    #: A message the pass before left changed since.
    PREFIX_CHANGED = "an earlier message changed"
    #: A message the pass before left counts differently now.
    COUNT_CHANGED = "an earlier message's count changed"
    #: The list is now over the budget, and the pass before left it within.
    OVER_BUDGET = "the list is over the budget"
    #: The list is now within the budget, and the pass before left it over.
    WITHIN_BUDGET = "the list is no longer over the budget"
    #: The list crossed the record trigger since the pass before.
    TRIGGER = "the list crossed the record trigger"
    #: The round the pass before ended on was shed.
    SHED = "the last round was shed"


def _freeze(value: Any) -> Any:
    if value is None or type(value) in (str, bytes):
        return value
    if type(value) in (int, bool, float):
        return (type(value), value)
    if isinstance(value, Content):
        # Compaction checks only whether the client attached a raw representation.
        return tuple(
            (key, True if key == "raw_representation" else _freeze(item))
            for key, item in vars(value).items()
            if item is not None
        )
    if isinstance(value, dict):
        return (
            dict,
            tuple((_freeze(k), _freeze(v)) for k, v in cast(dict[Any, Any], value).items()),
        )
    if isinstance(value, (list, tuple)):
        kind = list if isinstance(value, list) else tuple
        return (kind, tuple(_freeze(v) for v in cast(Sequence[Any], value)))
    # A provider object can change in place without its identity changing.
    return object()


def _state(message: Message, *, check_attribution: bool) -> tuple[Any, ...]:
    props = message.additional_properties
    fields = dict(props)
    fields.pop(_ATTRIBUTION_KEY, None)
    if GROUP_ANNOTATION_KEY in fields:
        annotation = dict(fields[GROUP_ANNOTATION_KEY])
        annotation.pop(GROUP_TOKEN_COUNT_KEY, None)
        annotation.pop(GROUP_TOKEN_COUNT_BASIS_KEY, None)
        fields[GROUP_ANNOTATION_KEY] = annotation
    return (
        message.message_id,
        message.role,
        message.author_name,
        _contents(message),
        _freeze(fields),
        check_attribution and _ATTRIBUTION_KEY in props,
    )


def _contents(message: Message) -> Any:
    try:
        return tuple(_freeze(part) for part in message.contents)
    except RecursionError:
        return object()


#: The message properties a plain round may carry.
_ROUND_PROPERTIES = frozenset({_ATTRIBUTION_KEY, EXCLUDED_KEY, GROUP_ANNOTATION_KEY})
#: The properties of the hold the chain puts on a round no record covers before it falls back.
_HOLD_PROPERTIES = frozenset({PRESERVED_KEY, PRESERVE_REASON_KEY})

#: The reasons :func:`_ordinary_call_ids` refuses a round for.
ROUND_SHAPES = frozenset(
    {
        SettledDecline.NOT_A_PAIR,
        SettledDecline.HOST_PROPERTIES,
        SettledDecline.EXCLUDED_OR_SUMMARY,
        SettledDecline.CALL_CONTENT,
        SettledDecline.RECORD_CALL,
        SettledDecline.RECALL_CALL,
        SettledDecline.HOSTED_CALL,
        SettledDecline.INFORMATIONAL_CALL,
        SettledDecline.RICH_RESULT,
        SettledDecline.UNANSWERED,
    }
)


def round_properties(call: Message, result: Message) -> tuple[str, ...]:
    """The property names a round carries beyond those a plain round may, for the log line."""
    return tuple(
        sorted(
            {
                str(key)
                for message in (call, result)
                for key in message.additional_properties.keys() - _ROUND_PROPERTIES
            }
        )
    )


def _held_unrecorded(message: Message) -> bool:
    return (
        is_preserved(message)
        and message.additional_properties.get(PRESERVE_REASON_KEY) == PRESERVE_REASON_UNRECORDED
    )


def _plain_result(answer: Content) -> bool:
    return isinstance(answer.result, str) and (
        not answer.items
        or (
            len(answer.items) == 1
            and answer.items[0].type == "text"
            and answer.items[0].text == answer.result
            and not answer.items[0].items
        )
    )


def _ordinary_call_ids(
    call: Message, result: Message, *, held: bool = False
) -> tuple[str, ...] | SettledDecline:
    """A complete ordinary exchange cannot answer a declaration outside its round.

    A round is one call message and the tool message that answers each of its calls once, in
    any order. ``held`` admits the hold a chain that ran over the budget left on the round.

    Returns the call ids as declared, or why the round is not plain tool calls and their results.
    """
    if call.role != "assistant" or result.role != "tool" or not result.contents:
        return SettledDecline.NOT_A_PAIR
    for message in (call, result):
        extra = message.additional_properties.keys() - _ROUND_PROPERTIES
        if held and _held_unrecorded(message):
            extra -= _HOLD_PROPERTIES
        if extra:
            return SettledDecline.HOST_PROPERTIES
        if message.additional_properties.get(EXCLUDED_KEY):
            return SettledDecline.EXCLUDED_OR_SUMMARY
        annotation = message.additional_properties.get(GROUP_ANNOTATION_KEY, {})
        if any(
            key in annotation
            for key in (
                SUMMARY_OF_GROUP_IDS_KEY,
                SUMMARY_OF_MESSAGE_IDS_KEY,
                SUMMARIZED_BY_SUMMARY_ID_KEY,
            )
        ):
            return SettledDecline.EXCLUDED_OR_SUMMARY
    calls = [c for c in call.contents if c.type == "function_call"]
    if not calls or any(
        c.type not in {"text", "text_reasoning", "function_call"} or c.items for c in call.contents
    ):
        return SettledDecline.CALL_CONTENT
    answers = result.contents
    if any(declared.name == RECALL_TOOL_NAME for declared in calls):
        if any(RECORD_MARKER in str(answer.result) for answer in answers):
            return SettledDecline.RECORD_CALL
        return SettledDecline.RECALL_CALL
    if any(declared.hosted for declared in calls):
        return SettledDecline.HOSTED_CALL
    if any(declared.informational_only for declared in calls):
        return SettledDecline.INFORMATIONAL_CALL
    if any(answer.type != "function_result" for answer in answers):
        return SettledDecline.UNANSWERED
    if not all(_plain_result(answer) for answer in answers):
        return SettledDecline.RICH_RESULT
    declared_ids = {declared.call_id: declared.id for declared in calls if declared.call_id}
    if len(declared_ids) != len(calls) or len(answers) != len(calls):
        return SettledDecline.UNANSWERED
    answered = {answer.call_id for answer in answers}
    if answered != declared_ids.keys() or any(
        answer.id and answer.id != declared_ids[cast(str, answer.call_id)] for answer in answers
    ):
        return SettledDecline.UNANSWERED
    return tuple(declared_ids)


@dataclass
class SettledTools:
    """Inputs of a per-call pass whose outgoing history needed no further edit.

    The last tool round stays outside the prefix total because the store can change where its
    exclusion flags last and which positional ids its token counts include.

    A pass the closing budget check refused settles too when no part of it edited the list. Its
    decisions stand as they would under the budget; only the chain and the closing check, which
    the next pass runs in full, read the budget.
    """

    states: list[tuple[tuple[Any, ...], int | None]]
    ids: set[str]
    prefix_tokens: int
    policy: tuple[Any, ...]
    anchor: int | None
    identity: str
    pending: int
    responses: int
    records: int
    triggered: bool
    shed_positions: list[tuple[str, tuple[int, ...]]]
    # Value targets before this position were already captured for the outstanding recall.
    target_end: int = 0
    target_count: int = 0
    #: The extra property names of the round :meth:`measure` last refused, for the log line.
    refused_properties: tuple[str, ...] = ()
    #: Whether the pass left the list over the budget.
    over_budget: bool = False

    @classmethod
    def capture(
        cls,
        messages: list[Message],
        *,
        tokens: int,
        policy: tuple[Any, ...],
        responses: int,
        triggered: bool,
        over_budget: bool,
        head: int,
        shed_sources: list[tuple[str, list[Message]]],
    ) -> SettledTools | SettledDecline:
        if len(messages) < 2:
            return SettledDecline.NOT_A_PAIR
        shape = _ordinary_call_ids(messages[-2], messages[-1], held=over_budget)
        if isinstance(shape, SettledDecline):
            return shape
        anchor = find_record_index(messages)
        if anchor is not None and anchor >= len(messages) - 2:
            return SettledDecline.RECORD_AT_TAIL
        groups = group_messages(messages)
        start = len(messages) - 2
        if (
            groups[-1]["start_index"] != start
            or sum(
                not stands_in(messages[g["start_index"] : g["end_index"] + 1]) for g in groups[:-1]
            )
            < head
        ):
            return SettledDecline.GROUPING
        ids: set[str] = set()
        positions = {id(m): i for i, m in enumerate(messages)}
        if len(positions) != len(messages) or any(
            id(m) not in positions for _, members in shed_sources for m in members
        ):
            return SettledDecline.SHARED_MESSAGES
        for index, message in enumerate(messages):
            if index == start:
                boundary = messages[start:]
                if any(m.message_id in ids for m in boundary) or any(
                    name in ids
                    for m in boundary
                    for part in m.contents
                    for name in (part.call_id, part.id)
                    if name
                ):
                    return SettledDecline.REUSED_ID
            if message.message_id:
                ids.add(message.message_id)
            for part in message.contents:
                if part.type not in {
                    "text",
                    "text_reasoning",
                    "function_call",
                    "function_result",
                } or any(item.type != "text" or item.items for item in part.items or []):
                    return SettledDecline.CONTENT
                ids.update(value for value in (part.call_id, part.id) if value)
        return cls(
            states=[
                (_state(m, check_attribution=i < start), _token_count(m))
                for i, m in enumerate(messages)
            ],
            ids=ids,
            prefix_tokens=tokens - included_token_count(messages[-2:]),
            policy=policy,
            anchor=anchor,
            identity=_newest_record_identity(messages),
            pending=_droppable_groups_after(messages, anchor),
            responses=responses,
            records=len(active_record_groups(messages)),
            triggered=triggered,
            over_budget=over_budget,
            shed_positions=[
                (key, tuple(positions[id(m)] for m in members)) for key, members in shed_sources
            ],
        )

    def measure(
        self,
        messages: list[Message],
        policy: tuple[Any, ...],
        *,
        tokenizer: TokenizerProtocol,
        budget: int,
        trigger: int,
        shed_ids: set[str],
        shed_groups: set[str],
    ) -> int | SettledDecline:
        """Measure an independent continuation, or say why it defers to the full pass."""
        start = len(self.states)
        if policy != self.policy:
            return SettledDecline.POLICY
        if len(messages) < start or (len(messages) - start) % 2:
            return SettledDecline.NOT_APPENDED
        annotate_message_groups(messages)
        # Counting or excluding a tail member must leave the prefix's annotations intact.
        if len({id(m.additional_properties) for m in messages}) != len(messages) or len(
            {id(m.additional_properties[GROUP_ANNOTATION_KEY]) for m in messages}
        ) != len(messages):
            return SettledDecline.SHARED_PROPERTIES
        seen = set[str]()
        for index in range(start, len(messages), 2):
            call, result = messages[index : index + 2]
            identities = _ordinary_call_ids(call, result)
            if isinstance(identities, SettledDecline):
                self.refused_properties = round_properties(call, result)
                return identities
            ids = {*identities, call.message_id, result.message_id}
            ids.update(part.id for part in call.contents if part.id)
            names = {value for value in ids if value}
            if not self.ids.isdisjoint(names) or not seen.isdisjoint(names):
                return SettledDecline.REUSED_ID
            seen.update(names)
        count_from = start - 2
        for i, (state, count) in enumerate(self.states):
            if state != _state(messages[i], check_attribution=i < start - 2):
                return SettledDecline.PREFIX_CHANGED
            if i < count_from and _token_count(messages[i]) != count:
                count_from = i
        annotate_token_counts(messages[count_from:], tokenizer=tokenizer)
        if any(
            _token_count(messages[i]) != self.states[i][1] for i in range(count_from, start - 2)
        ):
            return SettledDecline.COUNT_CHANGED
        boundary = messages[start - 2 :]
        tail = messages[start:]
        if any(m.message_id is None for m in tail):
            group_messages(
                tail,
                id_offset=start,
                reserved_ids=[m.message_id for m in messages[:start] if m.message_id],
            )
        tokens = self.prefix_tokens + included_token_count(boundary)
        if self.over_budget != (tokens > budget):
            return SettledDecline.WITHIN_BUDGET if self.over_budget else SettledDecline.OVER_BUDGET
        if self.triggered != (tokens > trigger):
            return SettledDecline.TRIGGER
        if any(m.message_id in shed_ids for m in boundary) or (
            shed_groups and any(key in shed_groups for key, _ in unique_shed_groups(boundary))
        ):
            return SettledDecline.SHED
        return tokens

    def shed_sources(self, messages: list[Message]) -> list[tuple[str, list[Message]]]:
        for i in range(len(self.states), len(messages), 2):
            for key, _ in positional_shed_sources(messages[i : i + 2]):
                self.shed_positions.append((key, (i, i + 1)))
        return [(key, [messages[i] for i in positions]) for key, positions in self.shed_positions]

    def added_rounds(self, messages: list[Message]) -> int:
        return (len(messages) - len(self.states)) // 2

    def extend(
        self, messages: list[Message], tokens: int, policy: tuple[Any, ...], *, over_budget: bool
    ) -> None:
        added = self.added_rounds(messages)
        self.pending += added
        self.responses += added
        start = len(self.states) - 2
        self.states[start:] = [
            (
                _state(messages[i], check_attribution=i < len(messages) - 2),
                _token_count(messages[i]),
            )
            for i in range(start, len(messages))
        ]
        for message in messages[start:]:
            if message.message_id:
                self.ids.add(message.message_id)
            for part in message.contents:
                self.ids.update(value for value in (part.call_id, part.id) if value)
        self.prefix_tokens = tokens - included_token_count(messages[-2:])
        self.policy = policy
        self.over_budget = over_budget
