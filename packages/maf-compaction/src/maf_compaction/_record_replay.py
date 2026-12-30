"""Source-bound authority for replaying accepted record replacements."""

from __future__ import annotations

import hashlib
import json
from bisect import bisect_right
from collections.abc import Callable, Collection, Iterable, Sequence, Set
from copy import copy
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Final, cast

from agent_framework import Content, Message
from agent_framework._compaction import (
    EXCLUDE_REASON_KEY,
    EXCLUDED_KEY,
    GROUP_ANNOTATION_KEY,
    SUMMARIZED_BY_SUMMARY_ID_KEY,
    SUMMARY_OF_MESSAGE_IDS_KEY,
    annotate_message_groups,
)

from ._anchored import EXCLUDE_REASON as SHED_EXCLUDE_REASON
from ._anchored import ShedLayout, split_combined_notes
from ._artifacts import USER_FOLD_EXCLUDE_REASON, USER_SUMMARY_EXCLUDE_REASON, is_marker
from ._media import TokenCounts, media_identity
from ._preserve import HOST_EXCLUSION, STANDS_IN_KEY
from ._request import completed_user_boundary
from ._shed import ShedGroupKeys, durable_message_id, unique_shed_groups
from ._summary_links import StagedBindings, bind_summary, replay_copy

if TYPE_CHECKING:
    from ._usersummary import UserTurnAnchoredSummarizationCompactionStrategy

LINEAGE_KEY: Final[str] = "maf_compaction_record_lineage"
RecordText = str | list[str]


@dataclass
class RecordEdit:
    """An accepted record replacement and the edits its source window already contained."""

    sources: str
    count: int
    text: RecordText | None
    summaries: list[str]
    shed_ids: list[str]
    shed_groups: list[str]
    members: list[str] = field(default_factory=list[str])
    #: The window's :func:`window_key`, which the edit is matched by when it holds one. None on
    #: an edit accepted before windows were kept, until a replay matches it by ``sources``.
    window: str | None = field(default=None, compare=False)


#: An edit's shed state in session state, as what changed since the edit before it. Each edit
#: holds the whole conversation's shed state, so whole copies grow as edits times sheds.
SHED_IDS_ADDED: Final[str] = "shed_ids_added"
SHED_IDS_DROPPED: Final[str] = "shed_ids_dropped"
SHED_GROUPS_ADDED: Final[str] = "shed_groups_added"
SHED_GROUPS_DROPPED: Final[str] = "shed_groups_dropped"


def edit_state(edit: RecordEdit, previous: RecordEdit | None) -> dict[str, Any]:
    """``edit`` for session state, its shed state as what changed since ``previous``."""
    ids_before = set(previous.shed_ids) if previous is not None else set[str]()
    groups_before = set(previous.shed_groups) if previous is not None else set[str]()
    ids, groups = set(edit.shed_ids), set(edit.shed_groups)
    return {
        "sources": edit.sources,
        "count": edit.count,
        "text": edit.text,
        "summaries": list(edit.summaries),
        "members": list(edit.members),
        SHED_IDS_ADDED: sorted(ids - ids_before),
        SHED_IDS_DROPPED: sorted(ids_before - ids),
        SHED_GROUPS_ADDED: sorted(groups - groups_before),
        SHED_GROUPS_DROPPED: sorted(groups_before - groups),
    }


def repeated_edits(edits: Sequence[RecordEdit], drops: Collection[int] = ()) -> frozenset[int]:
    """Positions of the merges a later merge repeats, which that later one alone puts back.

    Two merges of the same records on the same lineage into the same text write the same
    records, so a replay needs the later one only, and it relies on the later one being found:
    that one was accepted on the list as it stood last. The earlier one stays where an edit
    between the two, itself not repeated, keeps one of the earlier's records, or keeps no
    fingerprints to tell by: left out, the earlier would let that edit take the record first.
    It stays too where one of ``drops``, the positions a dropped record is put back before,
    lies after it and not after the later one: the drop has nothing to take until the later
    one has written. An edit between them that keeps none of its records does not hold it,
    though it may have been accepted on the layout the earlier left: it is then not found.
    An edit between them that keeps a record the earlier wrote does not hold
    it: a held record is read as the later merge's, so that edit is not found either way. A
    reshape writes from the records it finds, and an edit with no lineage or no fingerprints
    says too little: neither is a repeat.

    Whether an edit is a repeat depends only on the edits after it, so the journal is read
    once, from its end.
    """
    due = sorted(drops)
    latest: dict[tuple[tuple[str, ...], str, str | tuple[str, ...]], int] = {}
    # The nearest compared edit after the one in hand that keeps each fingerprint, or none.
    kept: dict[str, int] = {}
    unreadable = len(edits)
    repeats: set[int] = set()
    for index in range(len(edits) - 1, -1, -1):
        edit = edits[index]
        lineage = source_key_lineage(edit.sources) if edit.text is not None else None
        if edit.text is not None and lineage is not None and edit.members:
            text = edit.text if isinstance(edit.text, str) else tuple(edit.text)
            key = (tuple(edit.members), lineage, text)
            later = latest.get(key)
            latest[key] = index
            if (
                later is not None
                and unreadable >= later
                and bisect_right(due, index) == bisect_right(due, later)
                and all(kept.get(member, later) >= later for member in edit.members)
            ):
                repeats.add(index)
                continue
        if not edit.members:
            unreadable = index
        for member in edit.members:
            kept[member] = index
    return frozenset(repeats)


def repeats_built_on(
    edits: Sequence[RecordEdit],
    repeated: Collection[int],
    written: Callable[[RecordEdit], Set[str]],
) -> frozenset[int]:
    """Positions in ``repeated`` that an edit not repeated after their last copy is built on.

    ``repeated`` is what :func:`repeated_edits` gave, and ``written`` gives the fingerprints of
    the records a merge writes. An edit before a merge's last copy that keeps one of those
    records is built on it, and so is an edit built on that one.

    On a list that holds such an edit's own written record, comparing the merge sets the record
    aside and requires it to be written again, and a walk that does not is taken back. An edit
    repeated after the last copy is asked for there. One that is not is behind the last copy in
    the journal, which alone does not ask for it.
    """
    last: dict[tuple[tuple[str, ...], str | None, str | tuple[str, ...]], int] = {}
    records: dict[tuple[tuple[str, ...], str | None, str | tuple[str, ...]], Set[str]] = {}
    # For each fingerprint, the first position from which some edit that keeps it is not asked
    # for again: the edit's last copy, or the edit itself where the walk compares it.
    asked_until: dict[str, int] = {}
    built_on: set[int] = set()
    for index in range(len(edits) - 1, -1, -1):
        edit = edits[index]
        until = index
        if edit.text is not None:
            text = edit.text if isinstance(edit.text, str) else tuple(edit.text)
            key = (tuple(edit.members), source_key_lineage(edit.sources), text)
            copy_at = last.setdefault(key, index)
            if index in repeated:
                if key not in records:
                    records[key] = written(edit)
                if any(asked_until.get(record, copy_at) < copy_at for record in records[key]):
                    built_on.add(index)
                else:
                    until = copy_at
        for member in edit.members:
            asked_until[member] = min(until, asked_until.get(member, until))
    return frozenset(built_on)


def edits_from_state(entries: Collection[dict[str, Any]]) -> list[RecordEdit]:
    """The edits :func:`edit_state` wrote, in order, each with its whole shed state again."""
    shed_ids: set[str] = set()
    shed_groups: set[str] = set()
    edits: list[RecordEdit] = []
    for entry in entries:
        shed_ids.difference_update(entry[SHED_IDS_DROPPED])
        shed_ids.update(entry[SHED_IDS_ADDED])
        shed_groups.difference_update(entry[SHED_GROUPS_DROPPED])
        shed_groups.update(entry[SHED_GROUPS_ADDED])
        edits.append(
            RecordEdit(
                entry["sources"],
                entry["count"],
                copy(entry["text"]),
                list(entry["summaries"]),
                sorted(shed_ids),
                sorted(shed_groups),
                list(entry.get("members", [])),
            )
        )
    return edits


#: The record edits in session state, each text and each member list held once. A replacement
#: is journaled again each time it is put back under other prerequisites, so whole copies grow
#: as edits times the size of a record.
RECORD_JOURNAL: Final[str] = "record_journal"
#: The record edits as session state held them before the journal, one whole entry an edit.
RECORD_EDITS: Final[str] = "record_edits"
JOURNAL_TEXTS: Final[str] = "texts"
JOURNAL_MEMBERS: Final[str] = "members"
JOURNAL_EDITS: Final[str] = "edits"
EDIT_TEXT: Final[str] = "text"
EDIT_MEMBERS: Final[str] = "members"
#: Each edit's window key by the edit's position, or null. Beside the edits and not in them: a
#: digest of the decisions reads the edits, and a window learned on a replay decides nothing.
JOURNAL_WINDOWS: Final[str] = "windows"


def journal_windows(journal: dict[str, Any], edits: int) -> list[str | None]:
    """The window keys a journal holds for its ``edits`` edits; none for a table that is not one."""
    table = journal.get(JOURNAL_WINDOWS)
    if (
        not isinstance(table, list)
        or len(cast("list[object]", table)) != edits
        or not all(entry is None or isinstance(entry, str) for entry in cast("list[object]", table))
    ):
        return [None] * edits
    return list(cast("list[str | None]", table))


def journal_state(states: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Edit states (:func:`edit_state`) with each text and member list once, named by position.

    Every list is the caller's own: nothing it changes reaches ``states``.
    """
    texts: dict[str | tuple[str, ...], int] = {}
    members: dict[tuple[str, ...], int] = {}
    edits: list[dict[str, Any]] = []
    for state in states:
        text = cast("RecordText | None", state[EDIT_TEXT])
        entry: dict[str, Any] = {
            # The text and the members go to the tables, which hold lists of their own.
            key: list(cast("list[Any]", value)) if isinstance(value, list) else value
            for key, value in state.items()
            if key not in (EDIT_TEXT, EDIT_MEMBERS)
        }
        entry[EDIT_TEXT] = (
            None
            if text is None
            else texts.setdefault(tuple(text) if isinstance(text, list) else text, len(texts))
        )
        entry[EDIT_MEMBERS] = members.setdefault(tuple(state[EDIT_MEMBERS]), len(members))
        edits.append(entry)
    return {
        JOURNAL_TEXTS: [list(text) if isinstance(text, tuple) else text for text in texts],
        JOURNAL_MEMBERS: [list(batch) for batch in members],
        JOURNAL_EDITS: edits,
    }


def _strings(value: object) -> bool:
    return isinstance(value, list) and all(
        isinstance(item, str) for item in cast("list[object]", value)
    )


def _journal_table(journal: dict[str, Any], name: str, *, text: bool) -> list[Any]:
    """A journal table, refused unless it is a list of texts or of member lists.

    A string indexes as a list does, and would hand one character back as a replacement; a
    null among the texts would turn the edit that names it into a reshape.
    """
    table = journal[name]
    if not isinstance(table, list) or not all(
        _strings(entry) or (text and isinstance(entry, str))
        for entry in cast("list[object]", table)
    ):
        raise ValueError(f"Compaction record journal holds {name} that are not {name}.")
    return cast("list[Any]", table)


def _journal_entry(table: list[Any], position: object) -> Any:
    """What a journal edit names in ``table``; a position the table does not hold is refused.

    A negative number or a boolean would index the list too, and put another edit's text or
    members on this one.
    """
    if type(position) is not int or not 0 <= position < len(table):
        raise ValueError("Compaction record journal names an entry it does not hold.")
    return table[position]


def journal_edit_states(journal: dict[str, Any]) -> list[dict[str, Any]]:
    """The edit states :func:`journal_state` was given, each with its text and members again.

    Raises:
        ValueError: A table holds something other than texts or member lists, or an edit
            names an entry its table does not hold.
    """
    texts = _journal_table(journal, JOURNAL_TEXTS, text=True)
    members = _journal_table(journal, JOURNAL_MEMBERS, text=False)
    return [
        {
            **entry,
            EDIT_TEXT: (
                None if entry[EDIT_TEXT] is None else _journal_entry(texts, entry[EDIT_TEXT])
            ),
            EDIT_MEMBERS: _journal_entry(members, entry[EDIT_MEMBERS]),
        }
        for entry in journal[JOURNAL_EDITS]
    ]


def journal_text_positions(journal: dict[str, Any]) -> dict[str | tuple[str, ...], int]:
    """Where each text of a journal :func:`journal_state` wrote is, by the text."""
    return {
        tuple(cast("list[str]", text)) if isinstance(text, list) else text: position
        for position, text in enumerate(journal[JOURNAL_TEXTS])
    }


def journal_texts(journal: dict[str, Any]) -> list[Any]:
    """The texts of a journal, checked once for every :func:`journal_text` read of them.

    Raises:
        ValueError: The texts are not texts.
    """
    return _journal_table(journal, JOURNAL_TEXTS, text=True)


def journal_text(texts: list[Any], position: object) -> RecordText:
    """The text :func:`journal_texts` holds at ``position``, the caller's own.

    Raises:
        ValueError: The texts hold none at ``position``.
    """
    return copy(_journal_entry(texts, position))


def with_whole_edits(state: dict[str, Any]) -> dict[str, Any]:
    """``state`` with its journal as the edits themselves, as a digest of the decisions reads it.

    A view is bound to a digest of the decisions it was made under. Taken over the edits, the
    digest is the one a view written before the journal carries, and does not depend on how
    the edits are stored.
    """
    if RECORD_JOURNAL not in state:
        return state
    whole = {key: value for key, value in state.items() if key != RECORD_JOURNAL}
    whole[RECORD_EDITS] = journal_edit_states(state[RECORD_JOURNAL])
    return whole


@dataclass
class SummaryReplayCache:
    """Share content fingerprints across annotation-only candidate copies."""

    invalid: dict[bool, set[str]] = field(default_factory=dict[bool, set[str]])
    outputs: dict[tuple[str, str], str] = field(default_factory=dict[tuple[str, str], str])
    messages: dict[tuple[str | None, int], tuple[Message, str]] = field(
        default_factory=dict[tuple[str | None, int], tuple[Message, str]]
    )

    def message_key(self, message: Message) -> str:
        key = (message.message_id, id(message.contents))
        if key not in self.messages:
            self.messages[key] = (message, media_identity(message))
        return self.messages[key][1]

    def fork(self) -> SummaryReplayCache:
        return SummaryReplayCache(outputs=self.outputs, messages=self.messages)


#: Why the record phase excludes a tool result a record covers.
RECORD_ANCHOR_EXCLUDE_REASON: Final[str] = "tool_summary_anchored"
#: Exclusions a pass makes of its own and redoes on every pass: a covered tool result and the
#: over-budget shed. Between a batch's records they are fingerprinted as if included, since a
#: record's answer does not depend on them and the next pass may mark them differently.
PASS_EXCLUDE_REASONS: Final = frozenset(
    {RECORD_ANCHOR_EXCLUDE_REASON, SHED_EXCLUDE_REASON, HOST_EXCLUSION}
)

#: The user phase's own exclusions: a turn it summarised and a summary a fold superseded. Read
#: as included only in a background snapshot's gaps (:func:`window_message_key` with ``users``).
USER_PASS_EXCLUDE_REASONS: Final = frozenset(
    {USER_SUMMARY_EXCLUDE_REASON, USER_FOLD_EXCLUDE_REASON}
)


@dataclass
class MessageKeyCache:
    """Share message fingerprints across the candidate views of one replay call.

    A view's own cache is keyed by position, so a fork, a staged copy and the history they came
    from each fingerprint the same message again. This one is keyed by everything
    :func:`_message_key` reads besides the contents, and by the contents' identity, which a
    copied message shares with its original. Each entry holds the contents it was taken from,
    so that identity cannot pass to another list while the entry lives.

    It must not outlive one replay call. The compaction around a replay rewrites a result or a
    call's arguments in place, which no identity shows; nothing a replay itself calls does.
    The group fingerprints shedding is replayed by, and the token counts taken behind each
    record put back, are shared the same way and for as long.
    """

    entries: dict[tuple[Any, ...], tuple[list[Content], tuple[Content, ...], str]] = field(
        default_factory=dict[tuple[Any, ...], tuple[list[Content], tuple[Content, ...], str]]
    )
    #: Serialized contents by contents identity, so the as-included fingerprint of a message
    #: does not serialize contents its full fingerprint already did.
    serialized: dict[int, tuple[list[Content], tuple[Content, ...], str]] = field(
        default_factory=dict[int, tuple[list[Content], tuple[Content, ...], str]]
    )
    shed_groups: ShedGroupKeys = field(default_factory=ShedGroupKeys)
    counts: TokenCounts = field(default_factory=TokenCounts)

    def key(self, message: Message, *, as_included: bool = False, retain: bool = True) -> str:
        """Fingerprint ``message``; ``retain=False`` keeps the fingerprint but not its JSON.

        The serialized contents are kept so a message's other fingerprint need not serialize
        them again. A caller that fingerprints every message for one fingerprint each passes
        ``retain=False``, and nothing as large as the conversation is held for the call.
        """
        properties = message.additional_properties
        contents = message.contents
        fields = (
            message.role,
            message.author_name,
            message.message_id,
            properties.get(STANDS_IN_KEY),
            properties.get(LINEAGE_KEY),
        )
        # Equal values of different types serialize differently; those are fingerprinted afresh.
        if not all(value is None or isinstance(value, str) for value in fields):
            return _message_key(message, as_included=as_included)
        excluded = False if as_included else bool(properties.get(EXCLUDED_KEY, False))
        slot = (*fields, excluded, id(contents))
        entry = self.entries.get(slot)
        if (
            entry is not None
            and len(entry[1]) == len(contents)
            and all(held is content for held, content in zip(entry[1], contents, strict=True))
        ):
            return entry[2]
        fingerprint = _message_key(
            message,
            as_included=as_included,
            contents_json=self._contents_json(contents, retain=retain),
        )
        self.entries[slot] = (contents, tuple(contents), fingerprint)
        return fingerprint

    def _contents_json(self, contents: list[Content], *, retain: bool = True) -> str:
        held = self.serialized.get(id(contents))
        if (
            held is not None
            and len(held[1]) == len(contents)
            and all(kept is content for kept, content in zip(held[1], contents, strict=True))
        ):
            return held[2]
        serialized = _serialize_contents(contents)
        if retain:
            self.serialized[id(contents)] = (contents, tuple(contents), serialized)
        return serialized


@dataclass
class RecordReplayIndex:
    """Index held outputs and their last accepted edit in one unchanged replay history.

    ``reshapes`` is None until an edit at or before ``last_reshape`` reads it: building it walks
    the whole history, and an edit accepted after the last reshape never does.
    """

    held: list[tuple[int, Message]]
    known: set[tuple[str, str]]
    reshapes: dict[tuple[str, str], Message] | None
    merges: dict[tuple[str, str], tuple[int, Message]]
    last_reshape: int


class _Placed:
    """One message of a history that deferred messages are being put back into."""

    __slots__ = ("home", "message", "original")

    def __init__(self, message: Message, home: int, *, original: bool) -> None:
        self.message = message
        self.home = home
        self.original = original


_Kept = tuple[
    Message,
    dict[str, Any],
    dict[str, Any],
    dict[str, Any],
    dict[str, Any] | None,
    dict[str, Any] | None,
]


@dataclass
class ReplayUndo:
    """A history as a replay was handed it, kept so a refused replay leaves no trace on it.

    A replay over a history that holds package-written records can stop part of the way
    through a chain of staged edits, and must then have changed nothing. It works on the
    history itself and is taken back from this, where it once ran a second time on copies to
    find out. What is kept is what a copied message would have had of its own: its attributes,
    its ``additional_properties`` and its group annotation, each restored in place, since a
    loaded message shares its annotation with the stored one.
    """

    messages: list[Message]
    order: list[Message]
    kept: list[_Kept]

    @classmethod
    def take(cls, messages: list[Message]) -> ReplayUndo | None:
        """Keep ``messages`` as they stand, or None for a history copies would not mirror.

        Copies give every message its own properties and annotation, so two messages sharing
        either would be told apart on the copies and not here; such a history keeps the replay
        on copies. So does a message whose state is not all in its ``__dict__``.
        """
        seen: set[int] = set()
        owned: set[int] = set()
        kept: list[_Kept] = []
        if not all(keeps_state_in_dict(kind) for kind in {type(message) for message in messages}):
            return None
        for message in messages:
            if id(message) in seen:
                continue
            seen.add(id(message))
            properties = _plain_dict(message.additional_properties)
            if properties is None:
                return None
            held: object = properties.get(GROUP_ANNOTATION_KEY)
            annotation = _plain_dict(held)
            if annotation is None and isinstance(held, dict):
                return None
            identities = (
                {id(properties)} if annotation is None else {id(properties), id(annotation)}
            )
            if owned & identities:
                return None
            owned |= identities
            kept.append(
                (
                    message,
                    dict(vars(message)),
                    properties,
                    dict(properties),
                    annotation,
                    None if annotation is None else dict(annotation),
                )
            )
        return cls(messages, list(messages), kept)

    def restore(self) -> None:
        """Put the history back as it was taken."""
        self.messages[:] = self.order
        for message, fields, properties, kept_properties, annotation, kept_annotation in self.kept:
            state = vars(message)
            state.clear()
            state.update(fields)
            properties.clear()
            properties.update(kept_properties)
            if annotation is not None and kept_annotation is not None:
                annotation.clear()
                annotation.update(kept_annotation)


def keeps_state_in_dict(kind: type) -> bool:
    """Return whether an instance of ``kind`` has every attribute in its ``__dict__``."""
    return kind.__dictoffset__ != 0 and not any(
        cls.__dict__.get("__slots__") for cls in kind.__mro__
    )


@dataclass
class ReplayWindows:
    """What matching an edit reads off one unchanged history, kept between a replay's edits.

    Valid only while the history it was read from stays as it was: its owner replaces it with
    any change to the list. ``current`` and ``legacy`` give, for a group list (``kind``) and a
    window width, the start of every window by its source key, so an edit is looked up by its
    key.
    """

    current: dict[tuple[object, int], dict[str, list[int]]] = field(
        default_factory=dict[tuple[object, int], dict[str, list[int]]]
    )
    #: By the key a window holding a note had before notes were skipped.
    legacy: dict[tuple[object, int], dict[str, list[int]]] = field(
        default_factory=dict[tuple[object, int], dict[str, list[int]]]
    )
    #: By :func:`window_key`, which reads a message between the records by what it is.
    layout: dict[tuple[object, int], dict[str, list[int]]] = field(
        default_factory=dict[tuple[object, int], dict[str, list[int]]]
    )
    #: For a group list (``kind``), the fingerprints of each group's included messages.
    members: dict[object, list[tuple[str, ...]]] = field(
        default_factory=dict[object, list[tuple[str, ...]]]
    )
    window_keys: dict[int, str] = field(default_factory=dict[int, str])
    layout_keys: dict[int, str] = field(default_factory=dict[int, str])
    included_reasoning: dict[int, str | None] | None = None
    notes: list[int] | None = None
    split: tuple[list[Message], dict[int, int]] | None | bool = False
    split_keys: dict[int, str] = field(default_factory=dict[int, str])
    split_windows: dict[int, str] = field(default_factory=dict[int, str])


@dataclass
class ReplayView:
    """Cache source and shed identities until this candidate history changes."""

    messages: list[Message]
    summary_cache: SummaryReplayCache = field(default_factory=SummaryReplayCache)
    bindings: StagedBindings = field(default_factory=StagedBindings)
    message_keys: dict[int, str] = field(default_factory=dict[int, str])
    shed_groups: dict[str, set[str]] | None = None
    exclusions: list[tuple[Message, dict[str, Any]]] = field(
        default_factory=list[tuple[Message, dict[str, Any]]]
    )
    deferred: list[tuple[Message, Message | None]] = field(
        default_factory=list[tuple[Message, Message | None]]
    )
    #: For a note a deferred message was followed by, the message after the note: a pass
    #: rebuilds its notes, so the note itself may not be there to put the message back before.
    past_notes: dict[int, Message] = field(default_factory=dict[int, Message])
    summary_preview: UserTurnAnchoredSummarizationCompactionStrategy | None = None
    record_replacements: set[int] = field(default_factory=set[int])
    restored_summary_ids: set[str] = field(default_factory=set[str])
    invalid_summary_ids: set[str] = field(default_factory=set[str])
    replacement_keys: dict[tuple[tuple[str, str] | None, str | None, bool], str] = field(
        default_factory=dict[tuple[tuple[str, str] | None, str | None, bool], str]
    )
    key_cache: MessageKeyCache | None = None
    record_index: RecordReplayIndex | None = None
    available_members: set[str] | None = None
    possible_members: set[str] | None = None
    member_positions: dict[str, list[int]] | None = None
    #: The prerequisites a repeated merge was last found to need a copy of the history for.
    needs_copy: tuple[Any, ...] | None = None
    #: Read off the history as it stands, and dropped with it by :meth:`invalidate`.
    windows: ReplayWindows = field(default_factory=ReplayWindows)
    record_groups: dict[bool, list[dict[str, Any]]] = field(
        default_factory=dict[bool, list[dict[str, Any]]]
    )
    #: The matched recall results and every active record group, where ``record_groups`` was read
    #: with them.
    record_layout: tuple[dict[int, str], list[dict[str, Any]]] | None = None
    owned_exclusions: set[int] | None = None
    shed_layout: ShedLayout | None = None
    #: The shed states (ids, groups) putting back changed nothing for.
    shed_noops: set[tuple[tuple[str, ...], tuple[str, ...]]] = field(
        default_factory=set[tuple[tuple[str, ...], tuple[str, ...]]]
    )
    #: Deferred messages the last :meth:`restore_later` found no place for by what followed
    #: them or by their sources, and put before the newest request.
    unanchored: int = 0

    def fork(self) -> ReplayView:
        """Copy mutable history annotations while retaining deferred-message relationships."""
        originals = self.messages + [message for message, _ in self.deferred]
        bindings = self.bindings.fork()
        with bindings.capture():
            copies = {id(message): replay_copy(message) for message in originals}
        for message in copies.values():
            message.additional_properties = dict(message.additional_properties)
            annotation = message.additional_properties.get(GROUP_ANNOTATION_KEY)
            if isinstance(annotation, dict):
                message.additional_properties[GROUP_ANNOTATION_KEY] = dict(
                    cast(dict[str, Any], annotation)
                )
        return replace(
            self,
            messages=[copies[id(message)] for message in self.messages],
            bindings=bindings,
            message_keys=dict(self.message_keys),
            replacement_keys=dict(self.replacement_keys),
            exclusions=[
                (copies[id(message)], properties) for message, properties in self.exclusions
            ],
            deferred=[
                (copies[id(message)], copies.get(id(after), after))
                for message, after in self.deferred
            ],
            record_replacements={id(copies[identity]) for identity in self.record_replacements},
            past_notes={
                id(copies[note]) if note in copies else note: copies.get(id(after), after)
                for note, after in self.past_notes.items()
            },
            summary_preview=copy(self.summary_preview),
            summary_cache=self.summary_cache.fork(),
            record_index=None,
            available_members=None,
            possible_members=None,
            member_positions=None,
            windows=ReplayWindows(),
            record_groups={},
            record_layout=None,
            owned_exclusions=None,
            shed_layout=None,
            shed_noops=set(),
            unanchored=0,
        )

    def invalidate(self) -> None:
        self.message_keys.clear()
        self.shed_groups = None
        self.replacement_keys.clear()
        # A fingerprint is of a message, not of the history; only the refusals are of both.
        self.summary_cache = self.summary_cache.fork()
        self.record_index = None
        self.available_members = None
        self.possible_members = None
        self.member_positions = None
        self.needs_copy = None
        self.windows = ReplayWindows()
        self.record_groups = {}
        self.record_layout = None
        self.owned_exclusions = None
        self.shed_layout = None
        self.shed_noops = set()

    def message_key(self, index: int, *, retain: bool = True) -> str:
        if index not in self.message_keys:
            message = self.messages[index]
            self.message_keys[index] = (
                _message_key(message)
                if self.key_cache is None
                else self.key_cache.key(message, retain=retain)
            )
        return self.message_keys[index]

    def matches_replacement(self, index: int, expected: Message) -> bool:
        """Validate a newly built plain record output once per unchanged history."""
        excluded = bool(self.messages[index].additional_properties.get(EXCLUDED_KEY))
        expected.additional_properties[EXCLUDED_KEY] = excluded
        key = (replacement_identity(expected), expected.text, excluded)
        if key not in self.replacement_keys:
            self.replacement_keys[key] = _message_key(expected)
        return self.message_key(index) == self.replacement_keys[key]

    def shed_lookup(self) -> dict[str, set[str]]:
        if self.shed_groups is None:
            keys = None if self.key_cache is None else self.key_cache.shed_groups
            self.shed_groups = {
                key: {message.message_id for message in members if message.message_id}
                for key, members in unique_shed_groups(self.messages, keys=keys)
            }
        return self.shed_groups

    def restore_later(self) -> None:
        """Restore temporarily staged state without undoing the accepted record replacement."""
        for message, properties in self.exclusions:
            for key in (EXCLUDED_KEY, EXCLUDE_REASON_KEY):
                message.additional_properties[key] = properties[key]
            owner = properties.get(GROUP_ANNOTATION_KEY, {}).get(SUMMARIZED_BY_SUMMARY_ID_KEY)
            if owner is not None:
                message.additional_properties[GROUP_ANNOTATION_KEY][
                    SUMMARIZED_BY_SUMMARY_ID_KEY
                ] = owner
        self.unanchored = 0
        if not self._place_deferred():
            self._scan_for_deferred()
        annotate_message_groups(self.messages)
        self.invalidate()
        self.bindings.commit()

    def _scan_for_deferred(self) -> None:
        """Put each deferred message back by reading the history for where it goes.

        A message whose place is not found goes before the newest request, and before
        whatever was put back in front of that since, so the request stays the last thing in
        the list and the messages keep their order. With no request it goes at the end.
        """
        boundary = completed_user_boundary(self.messages)
        fallback = self.messages[boundary] if boundary >= 0 else None
        for message, following in reversed(self.deferred):
            if id(message) in self.record_replacements:
                regenerated = next(
                    (
                        index
                        for index, item in enumerate(self.messages)
                        if replacement_identity(item) == replacement_identity(message)
                    ),
                    None,
                )
                if regenerated is not None:
                    self.messages[regenerated] = _restored_output(
                        message, self.messages[regenerated]
                    )
                    continue
            sources = message.additional_properties.get(GROUP_ANNOTATION_KEY, {}).get(
                SUMMARY_OF_MESSAGE_IDS_KEY, []
            )
            insertion = None
            while insertion is None:
                insertion = next(
                    (
                        index
                        for index, item in enumerate(self.messages)
                        if item is following
                        or (
                            following is not None
                            and following.message_id is not None
                            and item.message_id == following.message_id
                        )
                        or item.message_id in sources
                    ),
                    None,
                )
                following = None if following is None else self.past_notes.get(id(following))
                if following is None:
                    break
            if insertion is None:
                self.unanchored += 1
                insertion = next(
                    (index for index, item in enumerate(self.messages) if item is fallback),
                    len(self.messages),
                )
            if insertion == len(self.messages) or self.messages[insertion] is fallback:
                fallback = message
            self.messages.insert(insertion, message)

    def _place_deferred(self) -> bool:
        """Put the deferred messages back where :meth:`_scan_for_deferred` would, in one pass.

        A rebuilt window defers every note and summary accepted after its edit, and reading
        the history once for each is that many walks of it for every edit replayed. The
        history is indexed once instead, by the three things a walk looks for: the following
        message itself, a message id, and a staged output's identity. Each message keeps the
        place it was handed with, and what is put back in front of it queues there, so the
        earliest match is found by place without renumbering anything.

        Returns:
            False, having changed nothing, for ids or source links the index cannot hold.
        """
        staged: list[tuple[Message, Message | None, tuple[str, str] | None, list[Any]]] = []
        for message, following in reversed(self.deferred):
            output = id(message) in self.record_replacements
            identity = replacement_identity(message) if output else None
            annotation = _plain_dict(message.additional_properties.get(GROUP_ANNOTATION_KEY, {}))
            sources = (
                None
                if annotation is None
                else _plain_list(annotation.get(SUMMARY_OF_MESSAGE_IDS_KEY, []))
            )
            if (
                (output and identity is None)
                or sources is None
                or not all(_plain_id(source) for source in sources)
                or not _plain_id(message.message_id)
                or (following is not None and not _plain_id(following.message_id))
            ):
                return False
            staged.append((message, following, identity, sources))
        if not all(_plain_id(item.message_id) for item in self.messages):
            return False
        count = len(self.messages)
        boundary = completed_user_boundary(self.messages)
        handed = [_Placed(item, index, original=True) for index, item in enumerate(self.messages)]
        queued: list[list[_Placed]] = [[] for _ in range(count + 1)]
        by_object: dict[int, list[_Placed]] = {}
        by_id: dict[str | None, list[_Placed]] = {}
        by_identity: dict[tuple[str, str], list[_Placed]] = {}
        # Only a staged output is looked for by identity, and most windows stage none.
        outputs = any(identity is not None for _, _, identity, _ in staged)
        fallback = handed[boundary] if boundary >= 0 else None

        def lists_of(placed: _Placed) -> list[list[_Placed]]:
            found = [
                by_object.setdefault(id(placed.message), []),
                by_id.setdefault(placed.message.message_id, []),
            ]
            identity = replacement_identity(placed.message) if outputs else None
            if identity is not None:
                found.append(by_identity.setdefault(identity, []))
            return found

        def place(placed: _Placed) -> tuple[int, int, int]:
            if placed.original:
                return placed.home, 1, 0
            return placed.home, 0, _queue_index(queued[placed.home], placed)

        for placed in handed:
            for found in lists_of(placed):
                found.append(placed)
        for message, following, identity, sources in staged:
            if identity is not None:
                regenerated = min(by_identity.get(identity, ()), key=place, default=None)
                if regenerated is not None:
                    for found in lists_of(regenerated):
                        found.remove(regenerated)
                    regenerated.message = _restored_output(message, regenerated.message)
                    for found in lists_of(regenerated):
                        found.append(regenerated)
                    continue
            matches: list[_Placed] = []
            if following is not None:
                matches.extend(by_object.get(id(following), ()))
                if following.message_id is not None:
                    matches.extend(by_id.get(following.message_id, ()))
            for source in sources:
                matches.extend(by_id.get(source, ()))
            while not matches and following is not None:
                following = self.past_notes.get(id(following))
                if following is not None:
                    matches.extend(by_object.get(id(following), ()))
                    if _plain_id(following.message_id) and following.message_id is not None:
                        matches.extend(by_id.get(following.message_id, ()))
            anchor = min(matches, key=place, default=None)
            unanchored = anchor is None
            if unanchored:
                self.unanchored += 1
                anchor = fallback
            placed = _Placed(message, count if anchor is None else anchor.home, original=False)
            if unanchored or anchor is fallback:
                fallback = placed
            queue = queued[placed.home]
            if anchor is None or anchor.original:
                queue.append(placed)
            else:
                queue.insert(_queue_index(queue, anchor), placed)
            for found in lists_of(placed):
                found.append(placed)
        self.messages[:] = [
            item.message for index, placed in enumerate(handed) for item in (*queued[index], placed)
        ] + [item.message for item in queued[count]]
        return True


def replacement_identity(message: Message) -> tuple[str, str] | None:
    """Identify package-written record outputs without treating their bodies as authority."""
    for key in (STANDS_IN_KEY, LINEAGE_KEY):
        identity = message.additional_properties.get(key)
        if isinstance(identity, str) and identity:
            return key, identity
    return None


def _restored_output(message: Message, current: Message) -> Message:
    """Return a staged output as it was held, under the state its regenerated form now has."""
    restored = copy(message)
    restored.additional_properties = dict(message.additional_properties)
    for key in (EXCLUDED_KEY, EXCLUDE_REASON_KEY):
        restored.additional_properties.pop(key, None)
    restored.additional_properties.update(current.additional_properties)
    # The held body and regenerated metadata can come from different sources.
    bind_summary(restored, (message, current))
    return restored


def _plain_id(value: object) -> bool:
    return value is None or type(value) is str


def _plain_dict(value: object) -> dict[str, Any] | None:
    return cast(dict[str, Any], value) if type(value) is dict else None


def _plain_list(value: object) -> list[Any] | None:
    return cast(list[Any], value) if type(value) is list else None


def _queue_index(queue: list[_Placed], placed: _Placed) -> int:
    return next(index for index, other in enumerate(queue) if other is placed)


#: The version prefix of a :func:`source_key`.
SOURCE_KEY_VERSION: Final[str] = "v2"


#: The version prefix of a :func:`window_key`.
WINDOW_KEY_VERSION: Final[str] = "w1"


def source_key_lineage(sources: str) -> str | None:
    """The batch lineage a :func:`source_key` was built on, or None for another version.

    It names the batch's own records whatever followed them, which is all an answer about the
    batch depends on (#3001).
    """
    version, _, payload = sources.partition(":")
    lineage, separator, _ = payload.partition(":")
    return lineage if version == SOURCE_KEY_VERSION and separator and lineage else None


def source_key(
    messages: list[Message],
    groups: list[dict[str, Any]],
    *,
    keys: MessageKeyCache | None = None,
) -> str | None:
    """Identify a replay's source window and originally excluded later reasoning."""
    key = source_lineage(messages, groups, keys=keys)
    if key is None:
        return None
    excluded_reasoning = {
        _reasoning_key(message)
        for message in messages[groups[-1]["end_index"] + 1 :]
        if message.additional_properties.get(EXCLUDED_KEY, False)
        and any(content.type == "text_reasoning" for content in message.contents)
    }
    if None in excluded_reasoning:
        # Content cannot identify old reasoning once unrelated metadata changes.
        return None
    return f"{SOURCE_KEY_VERSION}:{key}:" + ",".join(
        sorted(value for value in excluded_reasoning if value)
    )


def window_key(
    messages: list[Message],
    groups: list[dict[str, Any]],
    *,
    keys: MessageKeyCache | None = None,
    sources: str | None = None,
) -> str | None:
    """What a replay finds an accepted batch's window by, whatever was edited between its records.

    :func:`source_key` with each message between the records read by what it is
    (:func:`_between_key`) where it is a tool call or a tool result, and not by what it holds.
    A result edit accepted after the batch rewrites such a message in place, and so does a
    host that shortens an old result or answers an interrupted call late; neither changes
    what the batch's records say, and a key that read their contents stopped finding the
    batch from then on. The records themselves are fingerprinted whole, as in
    :func:`source_key`, and so is every message between them that is not a call or a result,
    and whatever a call's message carries beside the call.

    ``sources`` is the batch's :func:`source_key` when the caller has it: the reasoning it
    names is the same.
    """
    key = _source_key(messages, groups, {}, keys, layout_keys={})
    if key is None:
        return None
    if sources is None:
        sources = source_key(messages, groups, keys=keys)
    if sources is None:
        return None
    return f"{WINDOW_KEY_VERSION}:{key}:" + sources.partition(":")[2].partition(":")[2]


def source_members(
    messages: list[Message],
    groups: list[dict[str, Any]],
    *,
    keys: MessageKeyCache | None = None,
) -> list[str]:
    """Fingerprint included batch members whose owned exclusions can be reconstructed."""
    return [
        _message_key(message) if keys is None else keys.key(message)
        for group in groups
        for message in messages[group["start_index"] : group["end_index"] + 1]
        if not message.additional_properties.get(EXCLUDED_KEY)
    ]


def source_lineage(
    messages: list[Message],
    groups: list[dict[str, Any]],
    *,
    keys: MessageKeyCache | None = None,
) -> str | None:
    """Fingerprint identified sources independently of later history.

    ``keys`` shares the message fingerprints of the replay call that is putting the edit back.
    """
    return _source_key(messages, groups, {}, keys)


def _serialize_contents(contents: list[Content]) -> str:
    return json.dumps(
        [content.to_dict(exclude={"raw_representation"}) for content in contents],
        sort_keys=True,
        default=str,
    )


def _message_key(
    message: Message, *, as_included: bool = False, contents_json: str | None = None
) -> str:
    """Fingerprint a message; ``as_included`` reads its excluded flag as False.

    The contents, the costly part, are serialized apart and spliced in, which gives the
    bytes ``json.dumps`` gives the whole list, so a fingerprint is what it always was and
    ``contents_json`` can be shared between a message's two fingerprints.
    """
    fields = [
        message.role,
        message.author_name,
        message.message_id
        if durable_message_id(message.message_id)
        and not message.additional_properties.get(STANDS_IN_KEY)
        and not message.additional_properties.get(LINEAGE_KEY)
        else None,
        message.additional_properties.get(STANDS_IN_KEY),
        message.additional_properties.get(LINEAGE_KEY),
        False if as_included else bool(message.additional_properties.get(EXCLUDED_KEY, False)),
    ]
    if contents_json is None:
        contents_json = _serialize_contents(message.contents)
    payload = json.dumps(fields, sort_keys=True, default=str)[:-1] + ", " + contents_json + "]"
    return hashlib.sha256(payload.encode()).hexdigest()


def _is_pass_exclusion(message: Message, *, users: bool = False) -> bool:
    """Whether ``message`` is excluded for a pass's own reason (:data:`PASS_EXCLUDE_REASONS`).

    With ``users``, the user phase's reasons (:data:`USER_PASS_EXCLUDE_REASONS`) count too.
    Never reasoning: replay authority over reasoning reads its inclusion, whoever excluded it.
    """
    properties = message.additional_properties
    reason = properties.get(EXCLUDE_REASON_KEY)
    return (
        bool(properties.get(EXCLUDED_KEY, False))
        and (reason in PASS_EXCLUDE_REASONS or (users and reason in USER_PASS_EXCLUDE_REASONS))
        and not any(content.type == "text_reasoning" for content in message.contents)
    )


def window_message_key(message: Message, *, users: bool = False) -> str:
    """Fingerprint a message between a batch's records, a pass's own exclusion read as included.

    The one rule for both places that fingerprint those messages: a batch's source key and the
    gap a background snapshot collapses them into, so neither changes when a later pass covers or
    sheds a tool round differently. ``users`` also reads the user phase's exclusions as
    included, for the gaps alone: the phase runs before a pass applies ready background answers,
    after the worker snapshotted the list. A kept edit's key keeps reading them, so an edit is
    not put back across a summary that has changed since.
    """
    return _message_key(message, as_included=_is_pass_exclusion(message, users=users))


def _source_content(content: Content, shared: Collection[str]) -> object:
    """What the summarizer is shown of a tool group's content, and nothing a run alone holds.

    A call or result whose call id another call of its group shares keeps its own id: that id
    is what pairs the result with its call in the summarizer's request.
    """
    pairing = [content.id] if content.call_id in shared else []
    if content.type == "function_call":
        arguments = content.arguments
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments or "{}")
            except ValueError:
                # Arguments that are not JSON are compared as the text they are.
                pass
        return [content.type, content.call_id, content.name, arguments, *pairing]
    if content.type == "function_result":
        items = [[item.type, getattr(item, "text", None)] for item in content.items or ()]
        return [content.type, content.call_id, str(content.result), items, *pairing]
    return content.to_dict(exclude={"raw_representation", "id", "additional_properties"})


def source_message_key(message: Message, shared: Collection[str] = ()) -> str:
    """Fingerprint a written record's source message as a later turn's list still holds it.

    What :func:`window_message_key` reads, less what only the run that made the message holds:
    the framework's own id on a call and its result, a call message's id, arguments sent as
    a mapping rather than JSON, and a result's host metadata. A list rebuilt from a client's
    history for the next turn holds none of them, so the same calls and results keep the key
    the summarizer's answer was written for, while an edited result or argument changes it.
    ``shared`` names the call ids that more than one call of the message's group carries; their
    calls and results keep their own ids, so results that changed calls change the key.
    """
    return _json_sha(
        [*_source_fields(message), [_source_content(c, shared) for c in message.contents]]
    )


def source_message_parts(
    message: Message, shared: Collection[str] = ()
) -> tuple[str, tuple[tuple[str, str, str], ...]]:
    """:func:`source_message_key` in parts: the message's own fields, then each content's.

    So a later difference can be told apart content by content. Each content gives its digest
    as the key reads it, its :func:`source_content_digest`, and the own id that pairs it under
    a call id in ``shared`` (empty for any other).
    """
    return _json_sha(_source_fields(message)), tuple(
        (
            _json_sha(_source_content(content, shared)),
            source_content_digest(content),
            str(content.id or "") if content.call_id in shared else "",
        )
        for content in message.contents
    )


def source_content_digest(content: Content) -> str:
    """Digest one call or result as :func:`source_message_key` reads it, without pairing ids.

    What the superseded-resource stage records of a content before it replaces it, where it
    does not know the content's group.
    """
    return _json_sha(_source_content(content, ()))


def _source_fields(message: Message) -> list[object]:
    properties = message.additional_properties
    return [
        message.role,
        message.author_name,
        properties.get(STANDS_IN_KEY),
        properties.get(LINEAGE_KEY),
        not _is_pass_exclusion(message) and bool(properties.get(EXCLUDED_KEY, False)),
    ]


def _json_sha(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def _between_key(message: Message) -> str | None:
    """Identify a tool call or result between a batch's records by its calls; None for any other.

    Its role and author, its durable id or what it stands in for, the calls it makes or
    answers, and whether something other than a pass excluded it. Not what a call or result
    holds: see :func:`window_key`. Anything else the message carries beside them, text said
    with a call among it, is read whole and in its place. Every other message keeps the
    fingerprint of its contents, a summary of user turns among them: an edit is not put back
    across a summary that has changed.
    """
    properties = message.additional_properties
    stands_in, lineage = properties.get(STANDS_IN_KEY), properties.get(LINEAGE_KEY)
    named = (
        message.message_id
        if durable_message_id(message.message_id) and not stands_in and not lineage
        else None
    )
    calls: list[object] = []
    found = False
    for content in message.contents:
        if content.type in ("function_call", "function_result") and content.call_id:
            found = True
            calls.append([content.type, content.call_id])
        else:
            calls.append(content.to_dict(exclude={"raw_representation"}))
    if not found:
        return None
    fields = [
        message.role,
        message.author_name,
        named,
        stands_in,
        lineage,
        not _is_pass_exclusion(message) and bool(properties.get(EXCLUDED_KEY, False)),
        calls,
    ]
    return hashlib.sha256(json.dumps(fields, sort_keys=True, default=str).encode()).hexdigest()


def _reasoning_key(message: Message) -> str | None:
    if durable_message_id(message.message_id):
        return hashlib.sha256(str(message.message_id).encode()).hexdigest()
    return None


def _source_key(
    messages: list[Message],
    groups: list[dict[str, Any]],
    message_keys: dict[int, str],
    key_cache: MessageKeyCache | None = None,
    window_keys: dict[int, str] | None = None,
    *,
    skip_notes: bool = True,
    layout_keys: dict[int, str] | None = None,
) -> str | None:
    """Fingerprint a batch: its records, the messages between them, and the layout.

    With ``layout_keys``, which caches by index as ``window_keys`` does, a tool call or
    result between the records is read by :func:`_between_key`: the key of :func:`window_key`.

    A message between the records that a pass excluded of its own accord
    (:func:`_is_pass_exclusion`) is fingerprinted as if included, so a later pass that covers or
    sheds it differently still finds the batch, and a batch whose in-between messages are all
    included keeps the key it always had. A shed's note between them (:func:`is_marker`) is left
    out, and so is its place in the layout: a pass puts the notes back only when it sheds, so the
    list a background worker snapshots carries them and the next pass's copy does not yet. With
    no note there the key is what it always was; ``skip_notes=False`` gives a note's window its
    key from before, for an edit accepted then. Every other exclusion there, and the records'
    own, stays in the key. ``window_keys`` caches, by index for one unchanging history, the
    as-if-included fingerprint of a pass exclusion and an empty string for any other message, so
    the many windows of one replay decide each message once.
    """
    for group in groups:
        members = messages[group["start_index"] : group["end_index"] + 1]
        if not any(
            durable_message_id(message.message_id)
            or message.additional_properties.get(STANDS_IN_KEY)
            or message.additional_properties.get(LINEAGE_KEY)
            or any(
                content.type == "function_call" and content.call_id for content in message.contents
            )
            for message in members
        ):
            return None
    start, end = groups[0]["start_index"], groups[-1]["end_index"]
    members = {
        index for group in groups for index in range(group["start_index"], group["end_index"] + 1)
    }
    if window_keys is None:
        window_keys = {}
    keys: list[str] = []
    positions: dict[int, int] = {}
    for index in range(start, end + 1):
        message = messages[index]
        if index not in members:
            if skip_notes and is_marker(message):
                continue
            positions[index] = len(keys)
            if layout_keys is not None:
                between = layout_keys.get(index)
                if between is None:
                    between = layout_keys[index] = _between_key(message) or ""
                if between:
                    keys.append(between)
                    continue
            window_key = window_keys.get(index)
            if window_key is None:
                window_key = window_keys[index] = (
                    (
                        _message_key(message, as_included=True)
                        if key_cache is None
                        else key_cache.key(message, as_included=True)
                    )
                    if _is_pass_exclusion(message)
                    else ""
                )
            if window_key:
                keys.append(window_key)
                continue
        positions[index] = len(keys)
        if index not in message_keys:
            message_keys[index] = (
                _message_key(message) if key_cache is None else key_cache.key(message)
            )
        keys.append(message_keys[index])
    payload = [
        [[positions[group["start_index"]], positions[group["end_index"]]] for group in groups],
        keys,
    ]
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def _notes_before(messages: list[Message]) -> list[int]:
    """How many shed notes precede each index, so a window's are counted in constant time."""
    counts = [0]
    for message in messages:
        counts.append(counts[-1] + is_marker(message))
    return counts


def _included_reasoning(windows: ReplayWindows, messages: list[Message]) -> dict[int, str | None]:
    """Where ``messages`` include reasoning, and each one's key: read once for ``windows``."""
    if windows.included_reasoning is None:
        windows.included_reasoning = {
            index: _reasoning_key(message)
            for index, message in enumerate(messages)
            if not message.additional_properties.get(EXCLUDED_KEY, False)
            and any(content.type == "text_reasoning" for content in message.contents)
        }
    return windows.included_reasoning


def replay_match(
    messages: list[Message],
    groups: list[dict[str, Any]],
    accepted: Collection[tuple[str, int]],
    *,
    message_keys: dict[int, str] | None = None,
    key_cache: MessageKeyCache | None = None,
    windows: ReplayWindows | None = None,
    kind: object = None,
) -> tuple[list[dict[str, Any]], tuple[str, int]] | None:
    """Find an unambiguous accepted batch; shared fingerprints require an unchanged history.

    ``windows`` shares the window fingerprints between calls over one unchanged history, and
    ``kind`` names the group list among them: every call passing the same ``windows`` and
    ``kind`` must pass the same ``groups``.
    """
    matches: dict[tuple[str, int], list[list[dict[str, Any]]]] = {}
    if message_keys is None:
        message_keys = {}
    if windows is None:
        windows = ReplayWindows()
    certificates: dict[tuple[str, int], list[tuple[str, set[str]]]] = {}
    layouts: dict[tuple[str, int], list[tuple[str, set[str]]]] = {}
    for certificate, count in accepted:
        version, _, payload = certificate.partition(":")
        key, separator, excluded = payload.partition(":")
        wanted = {SOURCE_KEY_VERSION: certificates, WINDOW_KEY_VERSION: layouts}.get(version)
        if wanted is not None and separator and count > 0:
            wanted.setdefault((key, count), []).append(
                (certificate, set(excluded.split(",")) if excluded else set())
            )
    included_reasoning = _included_reasoning(windows, messages)

    def consider(found: list[tuple[str, set[str]]], run: list[dict[str, Any]], count: int) -> None:
        for certificate, excluded in found:
            if not any(
                identity in excluded
                for index, identity in included_reasoning.items()
                if index > run[-1]["end_index"]
            ):
                matches.setdefault((certificate, count), []).append(run)

    def look_up(
        wanted: dict[tuple[str, int], list[tuple[str, set[str]]]],
        count: int,
        table: dict[str, list[int]],
    ) -> None:
        """Consider each window of ``count`` groups holding a wanted key, earliest first."""
        hits = sorted(
            (start, key) for key, width in wanted if width == count for start in table.get(key, ())
        )
        for start, key in hits:
            consider(wanted[(key, count)], groups[start : start + count], count)

    for count in sorted({count for _, count in layouts}, reverse=True):
        table = windows.layout.get((kind, count))
        if table is None:
            table = windows.layout[(kind, count)] = {}
            for start in range(len(groups) - count + 1):
                key = _source_key(
                    messages,
                    groups[start : start + count],
                    message_keys,
                    key_cache,
                    windows.window_keys,
                    layout_keys=windows.layout_keys,
                )
                if key is not None:
                    table.setdefault(key, []).append(start)
        look_up(layouts, count, table)
    for count in sorted({count for _, count in certificates}, reverse=True):
        table = windows.current.get((kind, count))
        if table is None:
            table = windows.current[(kind, count)] = {}
            for start in range(len(groups) - count + 1):
                key = _source_key(
                    messages,
                    groups[start : start + count],
                    message_keys,
                    key_cache,
                    windows.window_keys,
                )
                if key is not None:
                    table.setdefault(key, []).append(start)
        look_up(certificates, count, table)
    # Only an edit no window matched is looked for again, by the older key a window holding a
    # note had before notes were skipped: a session whose edits all match pays nothing more.
    unmatched = {
        (key, count): found
        for (key, count), found in certificates.items()
        if not any((certificate, count) in matches for certificate, _ in found)
    }
    for count in sorted({count for _, count in unmatched}, reverse=True):
        table = windows.legacy.get((kind, count))
        if table is None:
            table = windows.legacy[(kind, count)] = _legacy_windows(
                messages, groups, count, message_keys, key_cache, windows
            )
        look_up(unmatched, count, table)
    return _unambiguous(matches)


def match_edit(
    messages: list[Message],
    groups: list[dict[str, Any]],
    edit: RecordEdit,
    *,
    message_keys: dict[int, str] | None = None,
    key_cache: MessageKeyCache | None = None,
    windows: ReplayWindows | None = None,
    kind: object = None,
) -> list[dict[str, Any]] | None:
    """The window ``edit`` was accepted on: by its window key, and failing that its source key.

    The source key is what an edit accepted before windows were kept is found by, and what
    an edit is still found by where nothing between its records has changed.
    """
    for certificate in (edit.window, edit.sources):
        if certificate is None:
            continue
        matched = replay_match(
            messages,
            groups,
            {(certificate, edit.count)},
            message_keys=message_keys,
            key_cache=key_cache,
            windows=windows,
            kind=kind,
        )
        if matched is not None:
            return matched[0]
    return None


def match_members(
    view: ReplayView, groups: list[dict[str, Any]], edit: RecordEdit, kind: object
) -> list[dict[str, Any]] | None:
    """The one window whose records are exactly ``edit``'s, for an edit with no window key.

    An edit accepted before windows were kept is found only by its source key, which reads
    every message between its records whole. One result between them rewritten since, by a
    result edit or by the host, changes that key for good, and the edit is given a window key
    only on a match it can then never make. Its records still say which window it was: this
    finds the run of ``edit.count`` groups whose included messages are, in order, the
    fingerprints the edit kept, and returns it only when exactly one run is, every group in
    it holds a record, and none of the reasoning the edit was accepted after excluding is
    included behind it. What lies between the records is not read, which is what the window
    key the caller then gives the edit reads from there on.

    ``groups`` and ``kind`` are those :func:`match_edit` was given for ``view``.
    """
    wanted = edit.members
    if (
        edit.window is not None
        # An older key names no reasoning, so nothing says what the edit may be put back behind.
        or source_key_lineage(edit.sources) is None
        or not wanted
        or not 0 < edit.count <= len(groups)
    ):
        return None
    members = view.windows.members.get(kind)
    if members is None:
        members = view.windows.members[kind] = [
            tuple(
                view.message_key(index)
                for index in range(group["start_index"], group["end_index"] + 1)
                if not view.messages[index].additional_properties.get(EXCLUDED_KEY)
            )
            for group in groups
        ]
    found: list[int] = []
    for start in range(len(groups) - edit.count + 1):
        first = members[start]
        if not first or first[0] != wanted[0]:
            continue
        run = members[start : start + edit.count]
        if all(run) and [key for group in run for key in group] == wanted:
            found.append(start)
    if len(found) != 1:
        return None
    window = groups[found[0] : found[0] + edit.count]
    named = edit.sources.partition(":")[2].partition(":")[2]
    excluded = set(named.split(",")) if named else set[str]()
    if excluded and any(
        identity in excluded
        for index, identity in _included_reasoning(view.windows, view.messages).items()
        if index > window[-1]["end_index"]
    ):
        return None
    return window


#: What :func:`miss_reason` says of an edit no window has the key of and that keeps no record
#: fingerprints to place.
MISS_NO_WINDOW: Final[str] = "no-window"


def miss_reason(
    view: ReplayView, groups: list[dict[str, Any]], edit: RecordEdit, kind: object
) -> str:
    """Why :func:`match_edit` did not find ``edit`` on ``view``, from what that comparison left.

    Called straight after the comparison, with the same ``groups`` and ``kind``. It reads the
    window tables and the fingerprints the comparison cached and computes none, so it costs a
    pass over the groups and nothing of a message is serialized for it. Counts only:

    - ``ambiguous=N``: one of the edit's keys is the key of N windows that stand, and an edit
      is put back only on a window that is the only one.
    - ``reasoning``: every window with its key was refused, because reasoning the edit was
      accepted after excluding is included again behind the window.
    - otherwise no window has its key, and the rest says where this view's cached fingerprints
      put its records. It is what the comparison saw, not proof of the layout the edit was
      accepted on: groups that changed places still count as found, and a record in a group
      the comparison never fingerprinted counts as not found. ``groups=G/C``: the groups they
      were found in against the groups the edit replaced. ``span=S``: the groups from the
      first of those to the last, when others lie among them. ``outside=M``: its fingerprints
      found in no group the comparison read. ``copies=N``: places beyond one where a fingerprint
      was found. ``between=B``: the messages among its records that are not its own,
      ``hidden=H`` how many of those are excluded and ``calls=N`` how many hold a tool call or
      a tool result, which a result edit or a host rewrites in place.
    """
    included_reasoning = view.windows.included_reasoning or {}
    ambiguous = 0
    refused = False
    for certificate in (edit.window, edit.sources):
        if certificate is None:
            continue
        version, _, payload = certificate.partition(":")
        key, _, named = payload.partition(":")
        excluded = set(named.split(",")) if named else set[str]()
        # As replay_match reads them: an older key's windows only when no other window stood.
        tables = {
            SOURCE_KEY_VERSION: (view.windows.current, view.windows.legacy),
            WINDOW_KEY_VERSION: (view.windows.layout,),
        }.get(version, ())
        standing = 0
        for table in tables:
            if standing:
                break
            for start in table.get((kind, edit.count), {}).get(key, ()):
                end = groups[start + edit.count - 1]["end_index"]
                if any(
                    identity in excluded
                    for index, identity in included_reasoning.items()
                    if index > end
                ):
                    refused = True
                else:
                    standing += 1
        ambiguous = max(ambiguous, standing)
    # One window standing is a match, which the comparison this follows did not make.
    if ambiguous > 1:
        return f"ambiguous={ambiguous}"
    if refused:
        return "reasoning"
    members = set(edit.members)
    if not members:
        # An edit restored from before members were kept: there is nothing to look for.
        return MISS_NO_WINDOW
    places: dict[str, list[int]] = {}
    holding: set[int] = set()
    for ordinal, group in enumerate(groups):
        for index in range(group["start_index"], group["end_index"] + 1):
            key = view.message_keys.get(index)
            if key in members and not view.messages[index].additional_properties.get(EXCLUDED_KEY):
                places.setdefault(key, []).append(index)
                holding.add(ordinal)
    said = [f"groups={len(holding)}/{edit.count}"]
    if holding:
        span = max(holding) - min(holding) + 1
        if span != len(holding):
            said.append(f"span={span}")
    if len(places) != len(members):
        said.append(f"outside={len(members) - len(places)}")
    at = {index for indices in places.values() for index in indices}
    if len(at) != len(places):
        said.append(f"copies={len(at) - len(places)}")
    if at:
        between = [view.messages[index] for index in range(min(at), max(at) + 1) if index not in at]
        if between:
            said.append(f"between={len(between)}")
            hidden = sum(1 for m in between if m.additional_properties.get(EXCLUDED_KEY))
            if hidden:
                said.append(f"hidden={hidden}")
            calls = sum(
                1
                for m in between
                if any(c.type in ("function_call", "function_result") for c in m.contents)
            )
            if calls:
                said.append(f"calls={calls}")
    return " ".join(said)


def _legacy_windows(
    messages: list[Message],
    groups: list[dict[str, Any]],
    count: int,
    message_keys: dict[int, str],
    key_cache: MessageKeyCache | None,
    windows: ReplayWindows,
) -> dict[str, list[int]]:
    """Where each window of ``count`` groups holding a note starts, by its key from before."""
    if windows.notes is None:
        windows.notes = _notes_before(messages)
    notes = windows.notes
    table: dict[str, list[int]] = {}
    for start in range(len(groups) - count + 1):
        run = groups[start : start + count]
        if notes[run[-1]["end_index"] + 1] == notes[run[0]["start_index"]]:
            continue
        if windows.split is False:
            # Built once, for the first window holding a note.
            windows.split = split_combined_notes(messages)
        split = windows.split
        window = range(run[0]["start_index"], run[-1]["end_index"] + 1)
        if isinstance(split, tuple) and any(index not in split[1] for index in window):
            view, at = split
            legacy = _source_key(
                view,
                [
                    {**g, "start_index": at[g["start_index"]], "end_index": at[g["end_index"]]}
                    for g in run
                ],
                windows.split_keys,
                key_cache,
                windows.split_windows,
                skip_notes=False,
            )
        else:
            legacy = _source_key(
                messages, run, message_keys, key_cache, windows.window_keys, skip_notes=False
            )
        if legacy is not None:
            table.setdefault(legacy, []).append(start)
    return table


def _unambiguous(
    matches: dict[tuple[str, int], list[list[dict[str, Any]]]],
) -> tuple[list[dict[str, Any]], tuple[str, int]] | None:
    """The earliest, then widest, edit that exactly one window matched."""
    candidates = [(runs[0], key) for key, runs in matches.items() if len(runs) == 1]
    return min(
        candidates,
        key=lambda match: (match[0][0]["start_index"], -len(match[0])),
        default=None,
    )
