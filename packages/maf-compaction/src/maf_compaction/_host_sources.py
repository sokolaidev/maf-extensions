"""Source occurrences shared by host exclusions and their recall targets."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from agent_framework import Message
from agent_framework._compaction import group_messages

from ._handed_form import handed_contents_digest
from ._shed import durable_message_id
from ._view_digest import content_digest, json_digest

if TYPE_CHECKING:
    from ._carryover import Handed

pass_host_sources: ContextVar[dict[int, str | None] | None] = ContextVar(
    "pass_host_sources", default=None
)


def _source_key(members: list[Message], forms: Mapping[int, str | None]) -> str | None:
    # The harness sets author_name when it stores a completed turn.
    identity: list[tuple[str, str | None, str]] = []
    for message in members:
        source = id(message.contents)
        digest = (
            forms[source]
            if source in forms
            else handed_contents_digest(message.contents, carried=True)
        )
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


def host_occurrence_keys(
    messages: list[Message],
    spans: list[dict[str, Any]],
    originals: dict[int, str | None] | None = None,
    *,
    current: bool = False,
) -> dict[int, str | None]:
    if current:
        forms = {id(m.contents): content_digest(m.contents) for m in messages}
        originals = {}
    else:
        forms = {}
        if originals is None:
            originals = pass_host_sources.get() or {}
    counts: Counter[str] = Counter()
    keys: dict[int, str | None] = {}
    for span in spans:
        start, end = int(span["start_index"]), int(span["end_index"])
        member = id(messages[start])
        source = (
            originals[member]
            if member in originals
            else _source_key(messages[start : end + 1], forms)
        )
        key = source
        if source is not None:
            if counts[source]:
                key = f"{source}.{counts[source]}"
            counts[source] += 1
        keys[member] = key
    return keys
