"""The record bodies, token counts and source fingerprints a speculative merge can use."""

from __future__ import annotations

import hashlib
from copy import copy, deepcopy
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from agent_framework import Message
from agent_framework._compaction import (
    EXCLUDED_KEY,
    GROUP_ANNOTATION_KEY,
    GROUP_TOKEN_COUNT_BASIS_KEY,
    GROUP_TOKEN_COUNT_KEY,
    SUMMARY_OF_GROUP_IDS_KEY,
    SUMMARY_OF_MESSAGE_IDS_KEY,
    TOKEN_COUNT_BASIS_VERSION,
    annotate_message_groups,
    group_messages,
    included_token_count,
)

from ._artifacts import is_marker, is_user_summary
from ._media import MESSAGE_COUNTED, annotate_token_counts, structural_counter
from ._persisted_view import starts_turn
from ._record_replay import source_lineage, window_message_key
from ._shed import durable_message_id
from ._toolsummary import (
    RECALL_TOOL_NAME,
    _consolidatable_record_groups,  # pyright: ignore[reportPrivateUsage]
    _is_written_record,  # pyright: ignore[reportPrivateUsage]
    _record_body,  # pyright: ignore[reportPrivateUsage]
    build_record_message,
)

if TYPE_CHECKING:
    from agent_framework import TokenizerProtocol


def has_records(messages: list[Message]) -> bool:
    return any(
        _is_written_record(m)
        or any(c.type == "function_call" and c.name == RECALL_TOOL_NAME for c in m.contents)
        for m in messages
        if m.role == "assistant" and not m.additional_properties.get(EXCLUDED_KEY)
    )


#: The annotation keys that link a note or a summary to what it stands for.
_SOURCE_LINK_KEYS: Final = (SUMMARY_OF_MESSAGE_IDS_KEY, SUMMARY_OF_GROUP_IDS_KEY)


#: Marks the projected gap that holds the message the current turn starts at (#3102): the
#: records after it are the current turn's, and no merge batch crosses it.
TURN_START_KEY: Final[str] = "_maf_compaction_turn_start"


def turn_start(messages: list[Message]) -> int | None:
    """Index of the message the current turn starts at, or None when no turn has started.

    The last user message the host handed: a user summary is a pass's own insert, which the
    persisted view does not cut at and a projected gap leaves out. In a background projection,
    which keeps no user messages, the gap marked as holding that message.
    """
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if message.additional_properties.get(TURN_START_KEY) or (
            starts_turn(message) and not is_user_summary(message)
        ):
            return index
    return None


def earlier_turn_records(messages: list[Message], groups: list[dict[str, Any]]) -> int:
    """How many of ``groups``, in order, end before the current turn starts (#3102).

    A merge batch stays on one side of :func:`turn_start`, so a merged record belongs to one
    part of the persisted view. Zero when the turn starts before every record, or none has.
    """
    start = turn_start(messages)
    return 0 if start is None else sum(int(group["end_index"]) < start for group in groups)


def _left_out_of_gaps(message: Message) -> bool:
    """A shed's note or a user summary, which a pass writes between records; never reasoning.

    Reasoning keeps counting where it stands, as :func:`~._record_replay._is_pass_exclusion` and
    the reasoning certificate read it, whatever message carries it.
    """
    return (is_marker(message) or is_user_summary(message)) and not any(
        content.type == "text_reasoning" for content in message.contents
    )


def counted_history(
    history: list[Message], response: list[Message], tokenizer: TokenizerProtocol
) -> list[Message]:
    """Use the foreground's token counts. Own any annotation the response or a new message needs."""
    messages = [*history, *response]
    count = structural_counter(tokenizer)
    for index, message in enumerate(messages):
        annotation = message.additional_properties.get(GROUP_ANNOTATION_KEY, {})
        if (
            message.message_id
            and count is None
            and MESSAGE_COUNTED not in message.additional_properties
            and annotation.get(GROUP_TOKEN_COUNT_BASIS_KEY) == TOKEN_COUNT_BASIS_VERSION
            and isinstance(annotation.get(GROUP_TOKEN_COUNT_KEY), int)
        ):
            continue
        owned = copy(message)
        owned.additional_properties = dict(message.additional_properties)
        owned.additional_properties.pop(GROUP_ANNOTATION_KEY, None)
        # The counts are taken again, but a note's or a summary's source links are what make it
        # one: the snapshot's gaps must read it as the applying pass does.
        links = {key: annotation[key] for key in _SOURCE_LINK_KEYS if key in annotation}
        if links:
            owned.additional_properties[GROUP_ANNOTATION_KEY] = links
        messages[index] = owned
    # Assign positional ids in the original coordinate system.
    if any(not m.message_id for m in messages):
        group_messages(messages)
    for message in messages:
        if GROUP_TOKEN_COUNT_KEY not in message.additional_properties.get(GROUP_ANNOTATION_KEY, {}):
            annotate_token_counts([message], tokenizer=tokenizer)
    return messages


def write_snapshot(messages: list[Message]) -> list[Message]:
    """Own the contents and annotations the record writer can edit, omitting provider objects."""
    snapshot: list[Message] = []
    for message in messages:
        owned = copy(message)
        owned.raw_representation = None
        owned.contents = deepcopy(message.contents)
        owned.additional_properties = deepcopy(message.additional_properties)
        snapshot.append(owned)
    return snapshot


def member_key(message: Message) -> str | None:
    """A record member's identity in any later history: its durable id, else its call's.

    A record whose message ids are positional is still identified by its function call and
    result, as :func:`~._record_replay.source_lineage` identifies it, so it can be found again
    after a pass renumbers its messages. None for a member with neither.
    """
    if durable_message_id(message.message_id):
        return "m:" + str(message.message_id)
    for content in message.contents:
        call_id = getattr(content, "call_id", None)
        if isinstance(call_id, str) and call_id:
            return f"c:{content.type}:{call_id}"
    return None


#: A projected record's own lineage, its span's length, and each keyed member's offset in it
#: with its :func:`member_key`: enough to find the whole span again, unkeyed members included.
RecordIdentity = tuple[str, int, tuple[tuple[int, str], ...]]


@dataclass
class BackgroundRecords:
    messages: list[Message]
    originals: dict[int, dict[str, Any]]
    held_tokens: int
    exclusions: dict[str, int]
    #: Each projected record's own lineage and the keys of the messages it stands for
    #: (:func:`member_key`), by the record's identity: what a ready answer is applied by
    #: (#3001). Unlike the record's
    #: id, neither folds in the excluded reasoning after it, which later history moves.
    identities: dict[int, RecordIdentity] = field(
        # Typed, not ``dict``: strict pyright reads a bare ``dict`` factory as partially unknown.
        default_factory=lambda: dict[int, RecordIdentity]()
    )

    def annotate(self, tokenizer: TokenizerProtocol) -> None:
        """Keep the source weights on the projection and measure newly inserted records."""
        annotate_message_groups(self.messages)
        for message in self.messages:
            annotation = message.additional_properties[GROUP_ANNOTATION_KEY]
            if annotation.get(GROUP_TOKEN_COUNT_KEY) is None:
                annotate_token_counts([message], tokenizer=tokenizer)

    @classmethod
    def capture(cls, history: list[Message]) -> BackgroundRecords:
        """Collapse each gap to its token count and a fingerprint of its ordered messages."""
        exclusions: dict[str, int] = {}
        groups, recalls, active = _consolidatable_record_groups(history, exclusions=exclusions)
        held = sum(
            included_token_count(history[g["start_index"] : g["end_index"] + 1]) for g in active
        )
        messages: list[Message] = []
        originals: dict[int, dict[str, Any]] = {}
        identities: dict[int, RecordIdentity] = {}
        weights: list[int] = []
        # A later excluded reasoning block is part of the source certificate. Fold its
        # durable id into the suffix once for all preceding records.
        suffix = hashlib.sha256()
        durable = True

        def include_reasoning(message: Message) -> None:
            nonlocal durable
            if message.additional_properties.get(EXCLUDED_KEY) and any(
                content.type == "text_reasoning" for content in message.contents
            ):
                if durable_message_id(message.message_id):
                    suffix.update(hashlib.sha256(str(message.message_id).encode()).digest())
                else:
                    durable = False

        end = len(history)
        # The tokens of a gap holding only notes: no gap is left for them, but they are sent.
        carried = 0
        # Where the current turn starts, kept on the gap holding it (TURN_START_KEY). That
        # message is never left out of its gap (:func:`turn_start`), so the gap always stands.
        boundary = turn_start(history)
        for group in reversed(groups):
            last = int(group["end_index"])
            turn_starts = boundary is not None and last < boundary < end
            gap = hashlib.sha256()
            tokens = 0
            # A shed's note is not part of the gap, as it is not part of a batch's key: the list
            # snapshotted after a pass's shed carries notes the next pass's copy does not yet. A
            # user summary is not either: the next pass folds turns before it applies answers.
            hashed = 0
            for index in range(end - 1, last, -1):
                message = history[index]
                tokens += included_token_count([message])
                if _left_out_of_gaps(message):
                    continue
                hashed += 1
                if messages:
                    gap.update(bytes.fromhex(window_message_key(message, users=True)))
                include_reasoning(message)
            if hashed:
                marker = Message("system", [], message_id="gap-" + gap.hexdigest())
                if turn_starts:
                    marker.additional_properties[TURN_START_KEY] = True
                messages.append(marker)
                weights.append(tokens)
            else:
                carried += tokens
            record = build_record_message(_record_body(history, group, recalls))
            lineage = source_lineage(history, [group])
            if lineage and durable:
                record.message_id = "record-" + lineage + suffix.hexdigest()
            if lineage:
                span = history[int(group["start_index"]) : last + 1]
                keyed = tuple(
                    (offset, key)
                    for offset, member in enumerate(span)
                    if (key := member_key(member)) is not None
                )
                identities[id(record)] = (lineage, len(span), keyed)
            originals[id(record)] = group
            messages.append(record)
            end = int(group["start_index"])
            members = history[end : last + 1]
            for member in reversed(members):
                include_reasoning(member)
            tokens = included_token_count(members)
            held -= tokens
            weights.append(tokens)
        if end or carried:
            # Before the first record, outside every batch's window, so no key moves with it.
            messages.append(Message("system", [], message_id="prefix"))
            weights.append(sum(included_token_count([history[i]]) for i in range(end)) + carried)
        messages.reverse()
        annotate_message_groups(messages)
        for message, tokens in zip(messages, reversed(weights), strict=True):
            annotation = message.additional_properties[GROUP_ANNOTATION_KEY]
            annotation[GROUP_TOKEN_COUNT_KEY] = tokens
            annotation[GROUP_TOKEN_COUNT_BASIS_KEY] = TOKEN_COUNT_BASIS_VERSION
        return cls(messages, originals, held, exclusions, identities)
