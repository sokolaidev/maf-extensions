"""The portable layout of a completed per-call pass."""

from __future__ import annotations

import hashlib
import json
import logging
from collections import Counter, defaultdict, deque
from copy import copy
from enum import StrEnum
from typing import Any, Final, cast

from agent_framework import Message
from agent_framework._compaction import (
    EXCLUDE_REASON_KEY,
    EXCLUDED_KEY,
    GROUP_ANNOTATION_KEY,
    SUMMARIZED_BY_SUMMARY_ID_KEY,
    SUMMARY_OF_GROUP_IDS_KEY,
    SUMMARY_OF_MESSAGE_IDS_KEY,
    group_messages,
)

from ._anchored import EXCLUDE_REASON
from ._artifacts import ECHO_EXCLUDE_REASON, is_compaction_echo, is_generated_message
from ._carryover import (
    REPLACED_SOURCES_KEY,
    SUPERSEDED_ARGUMENTS_KEY,
    SUPERSEDED_RESULTS_KEY,
    CarriedView,
    Handed,
    LayoutGap,
    Resumed,
    _host_state,  # pyright: ignore[reportPrivateUsage]
    _links,  # pyright: ignore[reportPrivateUsage]
    _same_but_per_call,  # pyright: ignore[reportPrivateUsage]
    apply_view,
)
from ._handed_form import handed_contents_digest
from ._preserve import (
    HOST_CLAIM_KEY,
    HOST_EXCLUSION,
    PRESERVE_REASON_KEY,
    PRESERVED_KEY,
    is_preserved,
)
from ._record_replay import RECORD_ANCHOR_EXCLUDE_REASON, with_whole_edits
from ._shed import durable_message_id
from ._toolsummary import (
    CONSOLIDATE_EXCLUDE_REASON,
    PRESERVE_REASON,
    PRESERVE_REASON_UNCOVERED,
    PRESERVE_REASON_UNRECORDED,
    RECORD_DROP_EXCLUDE_REASON,
    REFETCHABLE_HOLD,
)
from ._usersummary import EXCLUDE_REASON as USER_EXCLUDE_REASON
from ._usersummary import (
    FOLD_EXCLUDE_REASON,
)
from ._usersummary import PRESERVE_REASON as USER_PRESERVE_REASON
from ._view_digest import canonical_json, content_digest, is_per_call, json_digest

_EXCLUSIONS = (EXCLUDED_KEY, EXCLUDE_REASON_KEY, HOST_CLAIM_KEY)
_VERSION = 6
_LINKS = (SUMMARIZED_BY_SUMMARY_ID_KEY, SUMMARY_OF_GROUP_IDS_KEY, SUMMARY_OF_MESSAGE_IDS_KEY)
_OWN_EXCLUSIONS = {
    HOST_EXCLUSION,
    ECHO_EXCLUDE_REASON,
    EXCLUDE_REASON,
    CONSOLIDATE_EXCLUDE_REASON,
    RECORD_DROP_EXCLUDE_REASON,
    USER_EXCLUDE_REASON,
    FOLD_EXCLUDE_REASON,
    RECORD_ANCHOR_EXCLUDE_REASON,
}
_OWN_HOLDS = (
    PRESERVE_REASON,
    PRESERVE_REASON_UNCOVERED,
    PRESERVE_REASON_UNRECORDED,
    USER_PRESERVE_REASON,
    REFETCHABLE_HOLD,
    "user_media",
)


def _layout_digest(decisions: dict[str, Any], layout: str) -> str:
    checksum = hashlib.sha256(canonical_json(with_whole_edits(decisions)).encode())
    checksum.update(b"\0")
    checksum.update(layout.encode())
    return checksum.hexdigest()


def _state(state: tuple[Any, ...]) -> str:
    role, author, durable_id, properties = state
    props = dict(properties)
    # The stage that shortens a superseded result marks its message after the pass was handed
    # it, and a host that stores the list hands the mark back, or drops it.
    props.pop(HOST_CLAIM_KEY, None)
    props.pop(SUPERSEDED_RESULTS_KEY, None)
    props.pop(SUPERSEDED_ARGUMENTS_KEY, None)
    props.pop(REPLACED_SOURCES_KEY, None)
    # A fresh pass derives its own holds. Host holds and exclusions remain part of identity.
    if props.get(PRESERVE_REASON_KEY) in _OWN_HOLDS:
        props.pop(PRESERVED_KEY, None)
        props.pop(PRESERVE_REASON_KEY)
    if props.get(EXCLUDE_REASON_KEY) in _OWN_EXCLUSIONS:
        for key in _EXCLUSIONS:
            props.pop(key, None)
    return json_digest([role, author, durable_id, props])


def _property_names(state: tuple[Any, ...]) -> str:
    """The names of the properties a handed message's state holds, never their values."""
    return "properties=" + ",".join(sorted(key for key, _ in state[3]))


def _overlay(message: Message) -> dict[str, Any]:
    properties = message.additional_properties
    group = properties.get(GROUP_ANNOTATION_KEY, {})
    return {
        **{key: properties[key] for key in _EXCLUSIONS if key in properties},
        GROUP_ANNOTATION_KEY: {key: group[key] for key in _LINKS if key in group},
    }


def _standing(message: Message, mid: str | None, overlay: dict[str, Any]) -> Message:
    if message.message_id == mid and _overlay(message) == overlay:
        return message
    kept = copy(message)
    kept.message_id = mid
    props = kept.additional_properties = dict(message.additional_properties)
    for key in _EXCLUSIONS:
        props.pop(key, None)
    group = dict(props.get(GROUP_ANNOTATION_KEY, {}))
    for key in _LINKS:
        group.pop(key, None)
    props.update(overlay)
    props[GROUP_ANNOTATION_KEY] = {**group, **overlay[GROUP_ANNOTATION_KEY]}
    return kept


def _unlinked(links: Any) -> Any:
    """Return a source's links without the ones a layout's overlay restores."""
    return tuple(pair for pair in links if pair[0] not in _LINKS)


def _without_per_call(message: Message) -> Message:
    """The message as stored: a host's per-call items are sent with it, never stored with it."""
    stored = copy(message)
    stored.contents = [item for item in message.contents if not is_per_call(item)]
    return stored


def _insertable(message: Message) -> bool:
    return (
        len(message.contents) == 1
        and message.contents[0].type == "text"
        and is_generated_message(message)
    )


def save_view(carried: CarriedView, decisions: dict[str, Any]) -> dict[str, Any] | None:
    """Detach a cache from its messages and bind it to the decisions that produced it."""
    data = _layout_data(carried)
    if isinstance(data, LayoutGap):
        return None
    try:
        # JSON detaches the layout from live annotations and lets a store carry it opaquely.
        layout = canonical_json(data)
        return {"version": _VERSION, "layout": layout, "digest": _layout_digest(decisions, layout)}
    except (TypeError, ValueError, RecursionError):
        # A value JSON refuses (a non-finite number in a record's metadata): no layout, as for
        # anything else the layout cannot represent.
        return None


def _layout_data(
    carried: CarriedView, *, start: int = 0, first_member: int = 0
) -> dict[str, Any] | LayoutGap:
    """Build the whole layout or its suffix, numbering sources from zero in either case.

    Returns why it cannot be represented instead, for the view-store turn line.

    ``first_member`` is the view position corresponding to source ``start`` after inserts and
    omissions. The caller must have checked the prefix and the cut before skipping them.
    """
    if carried.unportable is not None:
        return carried.unportable
    if not carried.matches_completed_view(first_member):
        return LayoutGap.LAYOUT_CHANGED
    standing = carried.standing[start:]
    positions = {id(m): i for i, m in enumerate(standing) if m is not None}
    if len(positions) != sum(m is not None for m in standing):
        return LayoutGap.SHARED_MEMBER
    sources: list[Any] = []
    order: list[dict[str, Any]] = []
    required = max(start, max(carried.replaced, default=-1) + 1)
    try:
        for i in range(start, len(carried.contents)):
            items = carried.contents[i]
            digest = carried.digests[i]
            # Unchanged since it was recorded, or since this pass was handed it: a host rewrite
            # inside this pass of what an earlier pass recorded is no edit after handing.
            if digest is None:
                return LayoutGap.UNRECORDED
            if (
                content_digest(items) != digest
                and handed_contents_digest(items) != carried.forms[i]
            ):
                return LayoutGap.REWRITTEN
            member = carried.standing[i]
            accepted = [carried.states[i]]
            known_links = [carried.links[i]]
            if i in carried.replaced:
                accepted.append(carried.replaced[i])
            if member is None:
                required = max(required, i + 1)
            else:
                if not _same_but_per_call(items, member.contents):
                    return LayoutGap.MEMBER_CONTENTS
                accepted.append(_host_state(member))
                known_links.append(_links(member))
                if (
                    accepted[-1] != accepted[0]
                    or known_links[-1]
                    or known_links[0]
                    or member.additional_properties.get(EXCLUDED_KEY)
                    or member.additional_properties.get(PRESERVED_KEY)
                    or is_generated_message(_without_per_call(member))
                ):
                    required = max(required, i + 1)
            flags = {_flags(dict(state[3])) for state in accepted}
            if any(reason in _OWN_EXCLUSIONS for _, reason in flags):
                flags.add((False, None))
            # A host that rebuilds its transcript hands a source back without the links a pass
            # wrote on it, and the overlay puts them back.
            known_links.extend([_unlinked(value) for value in known_links])
            source = [
                # As the host was handed it: a host strategy may rewrite it on a later turn.
                carried.forms[i],
                sorted({_state(s) for s in accepted}),
                sorted(flags, key=canonical_json),
                sorted({json_digest(value) for value in known_links}),
                member.message_id if member is not None else carried.source_ids[i],
            ]
            staged = carried.staged.get(i)
            if staged is not None and staged != carried.forms[i]:
                # As a package edit left it: a host that stores the edited list hands it so.
                source.append(staged)
            sources.append(source)
        required -= start
        previous = -1
        for message in carried.view[first_member:]:
            position = positions.get(id(message))
            if position is None:
                inserted = _without_per_call(message)
                if not _insertable(inserted):
                    return LayoutGap.FOREIGN
                order.append({"insert": inserted.to_dict()})
                required = max(required, previous + 1)
            else:
                if position <= previous:
                    return LayoutGap.ORDER
                previous = position
                order.append({"source": position, "overlay": _overlay(message)})
        return {"sources": sources, "order": order, "required": required}
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        return LayoutGap.UNREADABLE


logger = logging.getLogger(__name__)

#: A layout's source: ``[digest, accepted states, accepted flags, accepted link digests, id]``,
#: then the digest a package edit left it with, where one did.
SOURCE_FIELDS: Final[int] = 5


class DeclineReason(StrEnum):
    """Why a saved or persisted layout did not fit the list a pass was handed."""

    BINDING = "bound to other decisions"
    UNREADABLE = "the layout or a handed message cannot be read"
    STATE = "a matched message's host state is not one the layout accepts"
    FLAGS = "a matched message's exclusion flags differ"
    LINKS = "a matched message's links differ"
    INSERT = "a stored copy of an inserted message differs from it"
    ORDER = "the handed messages come in another order"
    SHORT = "fewer handed messages match than the layout needs"
    DUPLICATE = "a handed message object is handed twice"
    TRAILING = "an inserted message or its stored copy follows the matched part"
    INSERT_ID = "an inserted message's id is taken or positional"
    SOURCE_ID = "a matched message carries another id than the layout recorded"
    HELD = "a message the layout hides is preserved by the host"
    UNFIT = "the layout could not be applied to the list"


def _declined(
    current: Handed,
    reason: DeclineReason,
    *,
    at: int | None = None,
    position: int | None = None,
    message: Message | None = None,
    layout_id: str | None = None,
    detail: str = "",
) -> None:
    """Log why a layout was declined, by position, role and id only."""
    current.rebuild_reason = {
        DeclineReason.UNREADABLE: "unreadable",
        DeclineReason.BINDING: "binding_mismatch",
    }.get(reason, "history_mismatch")
    fields = [
        f"at={at}" if at is not None else "",
        f"source={position}" if position is not None else "",
        f"role={message.role}" if message is not None else "",
        f"handed_id={message.message_id}" if message is not None else "",
        f"layout_id={layout_id}" if layout_id is not None else "",
        detail,
    ]
    logger.info("Compaction saved view declined: %s; %s", reason, " ".join(f for f in fields if f))


def resume_saved_view(
    saved: dict[str, Any],
    decisions: dict[str, Any],
    messages: list[Message],
    current: Handed,
) -> Resumed | None:
    """Fit the layout to this turn without mutating the caller's list on a cache miss."""
    try:
        if saved["version"] != _VERSION or saved["digest"] != _layout_digest(
            decisions, saved["layout"]
        ):
            _declined(current, DeclineReason.BINDING)
            return None
        match = _match(json.loads(saved["layout"]), current)
    except (AttributeError, KeyError, IndexError, TypeError, ValueError, RecursionError):
        _declined(current, DeclineReason.UNREADABLE)
        return None
    if match is None:
        return None
    view, paired, consumed, assigned = match
    omitted = set(range(consumed)).difference(index for _, _, index in paired)
    hidden = omitted.union(
        at for kept, _, at in paired if kept.additional_properties.get(EXCLUDED_KEY)
    )
    for at in hidden:
        properties = messages[at].additional_properties
        if is_preserved(messages[at]) and properties.get(PRESERVE_REASON_KEY) not in _OWN_HOLDS:
            _declined(current, DeclineReason.HELD, at=at, message=messages[at])
            return None
    resumed = apply_view(view, messages, current, paired, consumed, omitted=omitted)
    if resumed is None:
        _declined(current, DeclineReason.UNFIT)
        return None
    for message, mid in assigned:
        if not message.message_id:
            message.message_id = mid
    return resumed


def source_forms(source: list[Any]) -> list[Any]:
    """The digests a source may be handed with: as recorded, or as a package edit left it."""
    return [source[0], *source[SOURCE_FIELDS:]]


def _flags(properties: dict[str, Any]) -> tuple[bool, str | None]:
    return properties.get(EXCLUDED_KEY, False), properties.get(EXCLUDE_REASON_KEY)


def _match(
    layout: dict[str, Any],
    current: Handed,
) -> (
    tuple[list[Message], list[tuple[Message, Message, int]], int, list[tuple[Message, str | None]]]
    | None
):
    messages = current.messages
    numbered = messages
    assigned: list[tuple[Message, str | None]] = []
    if any(not m.message_id for m in messages):
        # Full replay numbers sources first. A cache miss must leave the input intact.
        numbered = [m if m.message_id else copy(m) for m in messages]
        group_messages(numbered)
        assigned = [
            (m, n.message_id) for m, n in zip(messages, numbered, strict=True) if m is not n
        ]
    sources = layout["sources"]
    order: list[dict[str, Any]] = layout["order"]
    inserted: dict[int, Message] = {}
    # Inserted messages not matched yet, counted by digest, and queued by digest and id: a note's
    # text is fixed, so notes of one text share a digest and differ by the id a copy keeps (#3067).
    unmatched: Counter[str] = Counter()
    by_id: defaultdict[tuple[str, str | None], deque[int]] = defaultdict(deque)
    source_slots: dict[int, int] = {}
    for index, entry in enumerate(order):
        if "insert" in entry:
            message = Message.from_dict(entry["insert"])
            if not _insertable(message):
                _declined(current, DeclineReason.UNREADABLE, detail=f"insert={index}")
                return None
            inserted[index] = message
            digest = content_digest(message.contents)
            if digest is None:
                _declined(current, DeclineReason.UNREADABLE, detail=f"insert={index}")
                return None
            unmatched[digest] += 1
            by_id[digest, message.message_id].append(index)
        else:
            source_slots[entry["source"]] = index
    matched: list[int] = []
    consumed = 0
    from_store: dict[int, int] = {}
    last_slot = -1
    stopped: tuple[int, int] | None = None
    for index, message in enumerate(messages):
        position = len(matched)
        digest = current.form(index)
        if digest is None:
            _declined(current, DeclineReason.UNREADABLE, at=index, message=message)
            return None
        if position < len(sources) and digest in source_forms(sources[position]):
            _, accepted, flags, known_links, source_id = sources[position][:SOURCE_FIELDS]
            props = message.additional_properties
            reason = (
                DeclineReason.STATE
                if _state(current.states[index]) not in accepted
                else DeclineReason.FLAGS
                if list(_flags(props)) not in flags
                else DeclineReason.LINKS
                if json_digest(current.links[index]) not in known_links
                else None
            )
            if reason is not None:
                # The layout's id too: a host state holds the durable id, so a renamed message
                # declines here before the id check.
                _declined(
                    current,
                    reason,
                    at=index,
                    position=position,
                    message=message,
                    layout_id=source_id,
                    detail=_property_names(current.states[index]),
                )
                return None
            if (message.message_id or source_id) and numbered[index].message_id != source_id:
                _declined(
                    current,
                    DeclineReason.SOURCE_ID,
                    at=index,
                    position=position,
                    message=numbered[index],
                    layout_id=source_id,
                )
                return None
            matched.append(index)
            slot = source_slots.get(position)
        # Only an inserted message not matched yet, and the one of the id its stored copy keeps.
        # Once every source is matched, a model reply repeating a note or a record is no copy of
        # one: it ends the matched part, as new history the pass excludes as an echo (#3067).
        # Between sources it stands where a stored copy would, and is read as one.
        elif unmatched[digest] and not (
            position >= len(sources) and is_compaction_echo(_without_per_call(message))
        ):
            slot, behind = None, False
            if is_generated_message(_without_per_call(message)):
                # An id-less copy is numbered here, and fits an id-less note too.
                ids = [numbered[index].message_id]
                if not message.message_id:
                    ids.append(None)
                slot, behind = _next_insert(by_id, digest, ids, last_slot)
            if slot is None:
                _declined(
                    current,
                    DeclineReason.ORDER if behind else DeclineReason.INSERT,
                    at=index,
                    message=message,
                )
                return None
            unmatched[digest] -= 1
            previous = inserted[slot]
            if (
                _state(current.states[index]) != _state(_host_state(previous))
                or current.links[index] != _links(previous)
                or not _insert_flags_match(message, previous)
            ):
                _declined(
                    current,
                    DeclineReason.INSERT,
                    at=index,
                    message=message,
                    layout_id=previous.message_id,
                )
                return None
            from_store[slot] = index
            inserted[slot] = _standing(
                message, previous.message_id or numbered[index].message_id, _overlay(previous)
            )
        else:
            stopped = index, position
            break
        if slot is not None:
            if slot <= last_slot:
                _declined(current, DeclineReason.ORDER, at=index, message=message)
                return None
            last_slot = slot
        consumed = index + 1
    required = len(sources) if current.require_all_sources else layout["required"]
    if not matched or len(matched) < required:
        # Where matching stopped: the handed message whose content fits neither the next source
        # nor an inserted message, against the id the layout recorded for that source.
        at, position = stopped if stopped is not None else (len(messages), len(matched))
        _declined(
            current,
            DeclineReason.SHORT,
            at=at,
            position=position,
            message=messages[at] if at < len(messages) else None,
            layout_id=sources[position][4] if position < len(sources) else None,
            detail=f"matched={len(matched)} required={required} sources={len(sources)}",
        )
        return None
    if len({id(message) for message in messages}) != len(messages):
        _declined(current, DeclineReason.DUPLICATE)
        return None
    complete = len(matched) == len(sources)
    for at in range(consumed, len(messages)):
        form = current.form(at)
        # After every source, an echo is new history here too.
        stored = _without_per_call(messages[at])
        if is_generated_message(stored) or (
            form is not None and unmatched[form] and not (complete and is_compaction_echo(stored))
        ):
            _declined(current, DeclineReason.TRAILING, at=at, message=messages[at])
            return None
    rebuilt: list[Message] = []
    paired: list[tuple[Message, Message, int]] = []
    taken = {m.message_id for m in numbered if m.message_id}
    for index, entry in enumerate(order):
        if index in inserted:
            member = inserted[index]
            if index not in from_store and member.message_id in taken:
                _declined(current, DeclineReason.INSERT_ID, layout_id=member.message_id)
                return None
            # On a positional collision the framework allocates from the length of the
            # list at insertion. A fresh replay on a longer history assigns a different ID.
            mid = member.message_id
            if (
                index not in from_store
                and mid
                and not durable_message_id(mid)
                and int(mid[4:]) > index
            ):
                _declined(current, DeclineReason.INSERT_ID, layout_id=mid)
                return None
            if (
                index not in from_store
                and member.additional_properties.get(PRESERVE_REASON_KEY) in _OWN_HOLDS
            ):
                member.additional_properties.pop(PRESERVED_KEY, None)
                member.additional_properties.pop(PRESERVE_REASON_KEY)
            if index in from_store:
                at = from_store[index]
                paired.append((member, messages[at], at))
            rebuilt.append(member)
        elif entry["source"] < len(matched):
            at = matched[cast(int, entry["source"])]
            source = messages[at]
            kept = _standing(source, numbered[at].message_id, entry["overlay"])
            paired.append((kept, source, at))
            rebuilt.append(kept)
    return rebuilt, paired, consumed, assigned


def _next_insert(
    by_id: dict[tuple[str, str | None], deque[int]],
    digest: str,
    ids: list[str | None],
    after: int,
) -> tuple[int | None, bool]:
    """Take the first inserted message after slot ``after`` of ``digest`` and one of ``ids``.

    Also returns whether one of them lay at or before ``after``: the copy came out of order.
    """
    behind = False
    queues = [queue for key in ids if (queue := by_id.get((digest, key)))]
    for queue in queues:
        # Never a later copy's note: the match has passed it. It stays unmatched for the
        # trailing check, which counts by digest.
        while queue and queue[0] <= after:
            queue.popleft()
            behind = True
    ready = [queue for queue in queues if queue]
    if not ready:
        return None, behind
    return min(ready, key=lambda queue: queue[0]).popleft(), behind


def _insert_flags_match(message: Message, inserted: Message) -> bool:
    flags = _flags(message.additional_properties)
    saved = _flags(inserted.additional_properties)
    return flags == saved or (flags == (False, None) and saved[1] in _OWN_EXCLUSIONS)
