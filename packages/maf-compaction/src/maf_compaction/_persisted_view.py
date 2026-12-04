"""A conversation's compacted view, persisted in two parts instead of rebuilt on every pass (#2995).

The **earlier-turns** part holds the compacted form of every completed turn and changes only when
a turn ends or compaction edits it. The **current-turn** part holds the live turn and is saved
after every pass. Each part is the per-turn saved view's layout (:mod:`._saved_view`) cut to the
range of stored messages it covers, bound to the compaction configuration that produced it, and
able to say why it no longer fits a stored history.

A host supplies storage through :class:`CompactedViewStore`. Every write and delete names the
version it expects, so two writers -- two replicas, or an advisor and a sub-agent -- cannot
overwrite or remove a newer view: the loser gets :class:`ViewWriteConflict` and rebuilds.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Final, Protocol, cast

from agent_framework import Message
from agent_framework._compaction import (
    GROUP_ANNOTATION_KEY,
    SUMMARY_OF_GROUP_IDS_KEY,
    SUMMARY_OF_MESSAGE_IDS_KEY,
)

from ._artifacts import USER_SUMMARY_MARKER
from ._carryover import Handed
from ._saved_view import (
    SOURCE_FIELDS,
    _flags,  # pyright: ignore[reportPrivateUsage]
    _state,  # pyright: ignore[reportPrivateUsage]
    source_forms,
)
from ._view_digest import canonical_json, json_digest

#: Format of a serialized :class:`PersistedViewPart`; a part of another version is not read.
VIEW_PART_VERSION: Final[int] = 2
_USER_ROLE: Final[str] = "user"
#: A layout source: digest, accepted states, accepted flags, accepted link digests, message id.


class ViewPart(StrEnum):
    """Which part of a conversation's compacted view."""

    EARLIER = "earlier"
    CURRENT = "current"


class MisfitReason(StrEnum):
    """Why a persisted part no longer fits a stored history."""

    CONFIG = "config"
    RANGE = "range"
    DIGEST = "digest"
    IDENTITY = "identity"
    LAYOUT = "layout"


class ViewMetadata(StrEnum):
    """Store keys that carry metadata about both layout parts."""

    INVALIDATION = "invalidation"


class ViewInvalidationReason(StrEnum):
    """Host events that require a fresh view of the stored history."""

    HOST = "host"
    BRANCH = "branch"
    ROLLBACK = "rollback"
    DELETION = "deletion"
    RELABEL = "relabel"


@dataclass(frozen=True)
class ViewKey:
    """Where a layout part or its host-invalidation record is stored."""

    conversation: str
    agent: str
    part: ViewPart | ViewMetadata


@dataclass(frozen=True)
class StoredView:
    """A part as the store holds it, with the version a write must name to replace it."""

    data: dict[str, Any]
    etag: str


class ViewWriteConflict(Exception):
    """The stored part is not the version the writer read: someone else wrote a newer one."""


class CompactedViewStore(Protocol):
    """Storage for persisted view parts, supplied by the host.

    **Trusted storage.** A stored part holds record, summary and note text that a resumed pass
    sends to the model, and nothing here authenticates it. Its trust boundary is the session
    state's: keep the store where only the host writes, and grant it no writer you would not
    let write session state or the stored history.
    """

    async def read(self, key: ViewKey) -> StoredView | None:
        """Return the stored part, or None when there is none."""

    async def write(self, key: ViewKey, data: dict[str, Any], *, etag: str | None) -> str:
        """Store ``data`` if the stored version is ``etag`` (None: nothing stored yet).

        Returns the new version. Raises :class:`ViewWriteConflict` otherwise.
        """
        raise NotImplementedError

    async def delete(self, key: ViewKey, *, etag: str) -> None:
        """Remove the part if the stored version is ``etag``.

        A part already gone is not an error. A newer one -- another writer published after this
        caller read ``etag`` -- raises :class:`ViewWriteConflict` and stays.
        """


class InMemoryViewStore:
    """A process-local :class:`CompactedViewStore`, for tests and single-process hosts."""

    def __init__(self) -> None:
        self._parts: dict[ViewKey, StoredView] = {}
        self._writes = 0

    async def read(self, key: ViewKey) -> StoredView | None:
        stored = self._parts.get(key)
        return (
            None if stored is None else StoredView(json.loads(json.dumps(stored.data)), stored.etag)
        )

    async def write(self, key: ViewKey, data: dict[str, Any], *, etag: str | None) -> str:
        stored = self._parts.get(key)
        if (stored.etag if stored is not None else None) != etag:
            raise ViewWriteConflict(f"{key.part} view of {key.agent!r} changed since it was read")
        self._writes += 1
        new = str(self._writes)
        self._parts[key] = StoredView(json.loads(json.dumps(data)), new)
        return new

    async def delete(self, key: ViewKey, *, etag: str) -> None:
        stored = self._parts.get(key)
        if stored is None:
            return
        if stored.etag != etag:
            raise ViewWriteConflict(f"{key.part} view of {key.agent!r} changed since it was read")
        del self._parts[key]


def _parse_layout(layout: str) -> tuple[list[list[Any]], list[dict[str, Any]], int] | None:
    """A layout's sources, order and required count, or None for anything malformed.

    Each source is ``[digest, accepted states, accepted flags, accepted link digests, id]``, then
    the digest a package edit left it with where one did; each order entry is an ``insert``
    mapping or a ``source`` index inside the sources.
    """
    try:
        data = json.loads(layout)
    except (TypeError, ValueError):
        return None
    return _checked_layout(data)


def _checked_layout(data: Any) -> tuple[list[list[Any]], list[dict[str, Any]], int] | None:
    """:func:`_parse_layout` for a layout already parsed, or built and not yet serialized."""
    if not isinstance(data, dict):
        return None
    data = cast(dict[str, Any], data)
    sources, order, required = data.get("sources"), data.get("order"), data.get("required")
    if not isinstance(sources, list) or not isinstance(order, list):
        return None
    checked_sources = cast(list[Any], sources)
    if (
        not isinstance(required, int)
        or isinstance(required, bool)
        or not 0 <= required <= len(checked_sources)
    ):
        return None
    checked_order = cast(list[Any], order)
    for source in checked_sources:
        if not isinstance(source, list):
            return None
        fields = cast(list[Any], source)
        if not (
            len(fields) in (SOURCE_FIELDS, SOURCE_FIELDS + 1)
            and all(isinstance(field, str) for field in source_forms(fields))
            and all(isinstance(field, list) for field in fields[1:4])
            and (fields[4] is None or isinstance(fields[4], str))
        ):
            return None
    for item in checked_order:
        if not isinstance(item, dict):
            return None
        entry = cast(dict[str, Any], item)
        if ("insert" in entry) == ("source" in entry):
            # Exactly one discriminator: the split reads either kind by its key.
            return None
        if "insert" in entry:
            if not isinstance(entry["insert"], dict):
                return None
            continue
        position = entry.get("source")
        if not isinstance(position, int) or isinstance(position, bool):
            return None
        if not 0 <= position < len(checked_sources):
            return None
    return checked_sources, cast(list[dict[str, Any]], checked_order), required


def _inputs(value: Any) -> dict[str, Any] | None:
    """A stored part's binding inputs, or None when absent or not a mapping."""
    return cast(dict[str, Any], value) if isinstance(value, dict) else None


@dataclass(frozen=True)
class PersistedViewPart:
    """One part of the view: a saved-view layout over stored messages ``start`` to ``end``.

    ``layout`` is the saved view's canonical JSON with source positions counted from ``start``;
    ``config`` fingerprints the compaction configuration and prompts that produced it.
    ``inputs`` keeps a current part's binding apart by what it covers, so a process that refuses
    the part can say which input moved (#3094); None in a part written without them.
    """

    part: ViewPart
    start: int
    end: int
    layout: str
    config: str
    inputs: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "version": VIEW_PART_VERSION,
            "part": str(self.part),
            "start": self.start,
            "end": self.end,
            "layout": self.layout,
            "config": self.config,
        }
        if self.inputs is not None:
            data["inputs"] = self.inputs
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PersistedViewPart | None:
        """Read a serialized part; None for another version or a malformed one."""
        try:
            if data["version"] != VIEW_PART_VERSION:
                return None
            part = cls(
                ViewPart(data["part"]),
                int(data["start"]),
                int(data["end"]),
                str(data["layout"]),
                str(data["config"]),
                _inputs(data.get("inputs")),
            )
        except (KeyError, TypeError, ValueError):
            return None
        parsed = _parse_layout(part.layout)
        if parsed is None or part.end - part.start != len(parsed[0]):
            return None
        return part if 0 <= part.start <= part.end else None

    def misfit(self, messages: list[Message], config: str) -> MisfitReason | None:
        """Why this part does not fit ``messages`` under ``config``, or None when it does.

        Each stored message the part covers must still be the one the layout recorded: the same
        contents, and a host state, flags and links the layout accepted -- what
        :func:`~._saved_view._match` checks before it resumes a saved view. An identical text
        under another id, role, author or links does not fit.
        """
        if self.config != config:
            return MisfitReason.CONFIG
        parsed = _parse_layout(self.layout)
        if parsed is None:
            return MisfitReason.LAYOUT
        sources, _, _ = parsed
        if (
            not 0 <= self.start <= self.end <= len(messages)
            or len(sources) != self.end - self.start
        ):
            return MisfitReason.RANGE
        covered = messages[self.start : self.end]
        handed = Handed.take(covered)
        for offset, source in enumerate(sources):
            _, accepted, flags, known_links, _ = source[:SOURCE_FIELDS]
            if handed.form(offset) not in source_forms(source):
                return MisfitReason.DIGEST
            properties = covered[offset].additional_properties
            if (
                _state(handed.states[offset]) not in accepted
                or list(_flags(properties)) not in flags
                or json_digest(handed.links[offset]) not in known_links
            ):
                return MisfitReason.IDENTITY
        return None


def starts_turn(message: Message) -> bool:
    """Whether a turn starts at ``message``: a user message."""
    return message.role == _USER_ROLE


def turn_boundary(messages: list[Message]) -> int:
    """Index of the message the current turn starts at: the last user message, or 0.

    For :func:`split_saved_layout`, pass the list the layout was saved from: there each handed
    message is one source, so the index is a source index. A later history can hold stored
    copies of inserted messages, which are not sources, and its indexes can differ.
    """
    for index in range(len(messages) - 1, -1, -1):
        if starts_turn(messages[index]):
            return index
    return 0


def join_layouts(earlier: str, current: str) -> str | None:
    """The one layout :func:`split_saved_layout` cut into ``earlier`` and ``current``.

    The current part's source positions are counted from the boundary again. Returns None when
    either part is malformed.
    """
    first, second = _parse_layout(earlier), _parse_layout(current)
    if first is None or second is None:
        return None
    sources, order, required = first
    later_sources, later_order, later_required = second
    shift = len(sources)
    joined_order = [
        *order,
        *(
            {**entry, "source": int(entry["source"]) + shift} if "source" in entry else entry
            for entry in later_order
        ),
    ]
    joined_required = shift + later_required if later_required else required
    return canonical_json(
        {"sources": [*sources, *later_sources], "order": joined_order, "required": joined_required}
    )


def source_turn_start(
    states: list[tuple[Any, ...]],
    contents: Sequence[Sequence[Any]] | None = None,
    links: Sequence[Any] | None = None,
) -> int | None:
    """Index of the source the current turn starts at, or None when no source is a user message.

    Over a carried view's source states, whose first field is the role. With the sources'
    ``contents`` and captured ``links``, a stored copy of a user summary is passed over, as
    merge batching passes one over (:func:`~._background_records.turn_start`): it is a pass's
    insert, not the user's. A summary is told as :func:`~._artifacts.is_user_summary` tells
    one, by its marker text and its source links together, so a user's own message that starts
    with the marker still starts a turn.
    """
    for index in range(len(states) - 1, -1, -1):
        if str(states[index][0]) != _USER_ROLE:
            continue
        if (
            contents is not None
            and links is not None
            and _reads_as_user_summary(contents[index], links[index])
        ):
            continue
        return index
    return None


def _reads_as_user_summary(items: Sequence[Any], links: Any) -> bool:
    """Whether a source is a stored user summary: the marker text and its source links."""
    text = next((item.text for item in items if getattr(item, "text", None)), "")
    return str(text).startswith(USER_SUMMARY_MARKER) and _names_summary_sources(links)


def _names_summary_sources(links: Any) -> bool:
    """Whether captured links hold nonempty message and group ids, as a summary's do.

    ``links`` is a source's frozen group annotation: pairs of a key and its frozen value.
    """
    if not isinstance(links, tuple):
        return False
    found: dict[str, Any] = {}
    for pair in cast(tuple[Any, ...], links):
        if isinstance(pair, tuple):
            entry = cast(tuple[Any, ...], pair)
            if len(entry) == 2:
                found[str(entry[0])] = entry[1]
    for key in (SUMMARY_OF_MESSAGE_IDS_KEY, SUMMARY_OF_GROUP_IDS_KEY):
        ids: Any = found.get(key)
        if not isinstance(ids, tuple) or not ids:
            return False
        values = cast(tuple[Any, ...], ids)
        if not all(isinstance(value, str) and bool(value) for value in values):
            return False
    return True


def source_turn_boundary(states: list[tuple[Any, ...]]) -> int:
    """:func:`turn_boundary` over a carried view's source states: the turn's start, or 0."""
    return source_turn_start(states) or 0


def _covered_ids(insert: dict[str, Any]) -> list[Any]:
    """The ids an inserted summary or note names as what it stands for."""
    properties: Any = insert.get("additional_properties")
    if not isinstance(properties, dict):
        return []
    group: Any = cast(dict[str, Any], properties).get(GROUP_ANNOTATION_KEY)
    if not isinstance(group, dict):
        return []
    ids: Any = cast(dict[str, Any], group).get(SUMMARY_OF_MESSAGE_IDS_KEY)
    if not isinstance(ids, list):
        return []
    return cast(list[Any], ids)


def names_sources(insert: dict[str, Any]) -> bool:
    """Whether an inserted message names what it stands for, as a summary or a note does.

    A written record names none: it stands for the records before it on its own side of the
    turn boundary.
    """
    return bool(_covered_ids(insert))


def split_saved_layout(layout: str, boundary: int) -> tuple[str, str] | None:
    """Cut a saved-view layout at source ``boundary`` into earlier and current layouts.

    ``boundary`` is a source index -- :func:`turn_boundary` over the list the layout was saved
    from. Sources before it go to the earlier part, the rest to the current part with their
    positions counted from it. An inserted message that names the sources it stands for (a user
    summary, which is inserted before them, or a note) goes with the part holding them. One
    that names none (a written record, inserted after its sources) goes with the part of the
    source entry before it, or the earlier part when none precedes it.

    Returns None for a malformed layout, a boundary outside it, an insert that stands for
    sources on both sides of the boundary, which neither part can hold alone, or one that names
    a source whose side cannot be determined.
    """
    parsed = _parse_layout(layout)
    if parsed is None:
        return None
    parts = _split_checked(parsed, boundary)
    if parts is None:
        return None
    return canonical_json(parts[0]), canonical_json(parts[1])


def split_layout_data(
    data: dict[str, Any], boundary: int
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """:func:`split_saved_layout` on a layout mapping, without serializing the whole of it.

    A pass's layout is several MiB on a long conversation; serializing it to split it and
    serializing each part again held three copies at once.
    """
    parsed = _checked_layout(data)
    return None if parsed is None else _split_checked(parsed, boundary)


def _split_checked(
    parsed: tuple[list[list[Any]], list[dict[str, Any]], int], boundary: int
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    sources, order, required = parsed
    if not 0 <= boundary <= len(sources):
        return None
    sides: dict[str, bool | None] = {}
    for position, source in enumerate(sources):
        mid = source[4]
        if mid is not None:
            sides[mid] = position >= boundary if mid not in sides else None

    # Unlinked inserts follow the preceding source. A fold precedes the summaries it covers,
    # so resolve their links from the end of the view back towards the fold.
    current_side: list[bool] = []
    ambiguous: set[str] = set()
    after_cut = False
    for entry in order:
        if "source" in entry:
            after_cut = entry["source"] >= boundary
        elif isinstance(mid := entry["insert"].get("message_id"), str):
            if mid in sides:
                ambiguous.add(mid)
            sides[mid] = None
        current_side.append(after_cut)
    for index in reversed(range(len(order))):
        insert = order[index].get("insert")
        if insert is None:
            continue
        named = _covered_ids(insert)
        if named:
            if not all(isinstance(mid, str) for mid in named):
                return None
            side = sides.get(named[0])
            if side is None or any(sides.get(mid) != side for mid in named):
                return None
            current_side[index] = side
        mid = insert.get("message_id")
        if isinstance(mid, str) and mid not in ambiguous:
            sides[mid] = current_side[index]

    split = current_side.index(True) if True in current_side else len(order)
    if not all(current_side[split:]):
        return None  # Joining the parts must reproduce the original order.
    earlier = {
        "sources": sources[:boundary],
        "order": order[:split],
        "required": min(required, boundary),
    }
    current = {
        "sources": sources[boundary:],
        "order": [
            {**entry, "source": entry["source"] - boundary} if "source" in entry else entry
            for entry in order[split:]
        ],
        "required": max(required - boundary, 0),
    }
    return earlier, current


__all__ = [
    "VIEW_PART_VERSION",
    "CompactedViewStore",
    "InMemoryViewStore",
    "MisfitReason",
    "PersistedViewPart",
    "StoredView",
    "ViewInvalidationReason",
    "ViewKey",
    "ViewMetadata",
    "ViewPart",
    "ViewWriteConflict",
    "join_layouts",
    "source_turn_boundary",
    "split_layout_data",
    "split_saved_layout",
    "turn_boundary",
]
