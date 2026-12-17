"""Content identities shared by a live view and its saved layout."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from typing import Any, Final

from agent_framework import Content

#: Set to True in a content item's ``additional_properties`` by a host that adds the item for one
#: call or run only and does not store it. No digest of a message's contents reads such an item,
#: so the message is the same source with it and without it; the item is still sent.
PER_CALL_CONTENT_KEY: Final[str] = "_per_call_content"


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def json_digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


_CANONICAL = json.JSONEncoder(sort_keys=True, separators=(",", ":"), allow_nan=False)


def layout_text_digest(text: str) -> str:
    """The digest of a serialized layout as stored: of its canonical text itself."""
    return hashlib.sha256(text.encode()).hexdigest()


def streamed_layout_digest(value: Any) -> str:
    """:func:`layout_text_digest` of ``canonical_json(value)``, without building that text.

    A long conversation's earlier-turns layout is several MiB; telling whether it changed
    must not serialize all of it on every pass.
    """
    digest = hashlib.sha256()
    for chunk in _CANONICAL.iterencode(value):
        digest.update(chunk.encode())
    return digest.hexdigest()


def mark_per_call(content: Content, *, per_call: bool = True) -> Content:
    """Mark ``content`` as added for this call or run only, or clear the mark; returns it."""
    if per_call:
        content.additional_properties[PER_CALL_CONTENT_KEY] = True
    else:
        content.additional_properties.pop(PER_CALL_CONTENT_KEY, None)
    return content


def is_per_call(content: Content) -> bool:
    """Whether a host marked ``content`` as added for one call or run only."""
    return bool(content.additional_properties.get(PER_CALL_CONTENT_KEY))


def occurrence_slot(contents: Sequence[Content], content: Content) -> int | None:
    """Where ``content`` stands among the items no host marked per call, the slot an occurrence
    key names; None for a marked item or one not in ``contents``."""
    slot = 0
    for item in contents:
        if item is content:
            return None if is_per_call(item) else slot
        if not is_per_call(item):
            slot += 1
    return None


def content_digest(items: Sequence[Content]) -> str | None:
    """Digest a message's contents, leaving out the items a host marked per call.

    Returns None when a host's contents cannot be represented in a portable layout.
    """
    try:
        return json_digest([item.to_dict() for item in items if not is_per_call(item)])
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        return None


#: What :func:`per_call_digest` gives for marked items it cannot read: never a match.
UNREADABLE_PER_CALL: Final = "unreadable"


def per_call_digest(items: Sequence[Content]) -> str | None:
    """One digest of the items a host marked per call, read whole; None when there are none."""
    for item in items:
        if PER_CALL_CONTENT_KEY in item.additional_properties:
            break
    else:
        return None
    marked = [item for item in items if is_per_call(item)]
    if not marked:
        return None
    try:
        return json_digest([item.to_dict() for item in marked])
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        return UNREADABLE_PER_CALL


def item_digest(item: Content) -> str | None:
    """Digest one item as it stands, whatever its marks; None as for :func:`content_digest`."""
    try:
        return json_digest([item.to_dict()])
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        return None
