"""Reuse the digest of a verified earlier-turn layout while a call extends the current turn."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import batched
from typing import Any

from agent_framework import Content, Message
from agent_framework._compaction import GROUP_ANNOTATION_KEY

from ._carryover import (
    _PER_CALL_ANNOTATIONS,  # pyright: ignore[reportPrivateUsage]
    _PER_CALL_PROPERTIES,  # pyright: ignore[reportPrivateUsage]
    CarriedView,
    LayoutGap,
)
from ._handed_form import noting
from ._persisted_view import split_layout_data
from ._saved_view import _layout_data  # pyright: ignore[reportPrivateUsage]
from ._view_digest import canonical_json, content_digest, item_digest


@dataclass(frozen=True)
class EarlierLayout:
    """The inputs of one successful split, without retaining its messages or layout."""

    count: int
    members: int
    digest: str
    inputs: str
    ids: frozenset[str]
    required_after: bool

    @classmethod
    def capture(
        cls, carried: CarriedView, earlier: dict[str, Any], digest: str, required: int
    ) -> EarlierLayout | None:
        count = len(earlier["sources"])
        members = len(earlier["order"])
        if not count:
            return None
        inputs = _inputs(carried, count, members, capture=True)
        if inputs is None:
            return None
        ids = {row[4] for row in earlier["sources"] if row[4] is not None}
        ids.update(
            mid
            for entry in earlier["order"]
            if "insert" in entry and isinstance(mid := entry["insert"].get("message_id"), str)
        )
        return cls(count, members, digest, inputs, frozenset(ids), required > count)

    def current(self, carried: CarriedView, handed_sources: int | None) -> dict[str, Any] | None:
        """Build just the suffix when neither cut can move or relink an earlier insert."""
        if not carried.portable or (handed_sources is not None and handed_sources < self.count):
            return None
        tail = carried.standing[self.count :]
        # Inserts can name either side of a cut. Let the full split resolve their ownership.
        if len(carried.view) != self.members + len(tail) or any(
            member is not message
            or (isinstance(message.message_id, str) and message.message_id in self.ids)
            for member, message in zip(tail, carried.view[self.members :], strict=True)
        ):
            return None
        data = _layout_data(carried, start=self.count, first_member=self.members)
        # A required source in the suffix makes the entire prefix required.
        if isinstance(data, LayoutGap) or bool(data["required"]) != self.required_after:
            return None
        cut = len(tail) if handed_sources is None else min(len(tail), handed_sources - self.count)
        parts = split_layout_data(data, cut)
        if parts is None or _inputs(carried, self.count, self.members) != self.inputs:
            return None
        return parts[0]


def _inputs(carried: CarriedView, count: int, members: int, *, capture: bool = False) -> str | None:
    """Compare the live and handed inputs before reusing a digest, including post-pass edits."""
    digest = hashlib.sha256()
    try:
        # Keep temporary JSON bounded even when the earlier layout is several MiB.
        for batch in batched(_rows(carried, count, members, capture), 128):
            digest.update(canonical_json(batch).encode())
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, RecursionError):
        return None
    return digest.hexdigest()


def _rows(
    carried: CarriedView, count: int, members: int, capture: bool
) -> Iterator[tuple[Any, ...]]:
    positions: dict[int, int] = {}
    for i in range(count):
        items = carried.contents[i]
        member = carried.standing[i]
        if member is not None:
            if (
                id(member) in positions
                or len(items) != len(member.contents)
                or any(a is not b for a, b in zip(items, member.contents, strict=True))
            ):
                raise ValueError
            positions[id(member)] = i
        # A host rewrite accepted only inside a handed-form block is no proof for later calls.
        if capture and (noting() or carried.forms[i] != carried.digests[i]):
            if content_digest(items) != carried.digests[i]:
                raise ValueError
        yield (
            carried.forms[i],
            carried.digests[i],
            carried.states[i],
            carried.links[i],
            carried.replaced.get(i),
            carried.staged.get(i),
            carried.source_ids[i],
            member is not None,
            [_plain(item) for item in items],
        )
    if any(id(m) in positions for m in carried.standing[count:]):
        raise ValueError
    for i in range(members):
        message = carried.view[i]
        if type(message) is not Message:
            raise TypeError
        position = positions.get(id(message))
        # Both sides of the completion check matter. The live message can change after capture.
        if position is None:
            yield None, carried.completed[i], message.to_dict(), message.additional_properties
        else:
            props = message.additional_properties
            group = props.get(GROUP_ANNOTATION_KEY, {})
            yield (
                position,
                carried.completed[i],
                message.role,
                message.author_name,
                message.message_id,
                {k: v for k, v in props.items() if k not in _PER_CALL_PROPERTIES},
                {k: v for k, v in group.items() if k not in _PER_CALL_ANNOTATIONS},
            )


def _plain(item: Content) -> dict[str, Any] | str:
    """Compare flat items by their fields. Rich content needs its portable digest."""
    if type(item) is Content:
        fields = {k: v for k, v in vars(item).items() if v is not None}
        if all(type(v) in (str, bool) or (type(v) is dict and not v) for v in fields.values()):
            return fields
    digest = item_digest(item)
    if digest is None:
        raise ValueError
    return digest
