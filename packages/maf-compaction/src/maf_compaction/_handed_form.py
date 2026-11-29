"""The form a host was handed its messages in, before a strategy of its own rewrote them."""

from __future__ import annotations

from collections.abc import Generator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar

from agent_framework import Message

from ._view_digest import content_digest

# Each noted message's handed-form digest, keyed by identity; the message is kept to prove it.
_noted: ContextVar[dict[int, tuple[Message, str | None]] | None] = ContextVar(
    "maf_compaction_handed_form", default=None
)


@contextmanager
def handed_form(messages: Sequence[Message]) -> Generator[None]:
    """Note ``messages`` as handed, for a host strategy that rewrites them before compaction.

    A persisted compacted view records each stored message by its contents, and a later turn
    is matched against that record. A host strategy that rewrites messages in place ahead of
    the package -- collapsing an earlier copy of a repeated tool result once a newer copy
    arrives, say -- changes an old message's contents on a later turn although the stored
    message never changed, and the view no longer fits. Entered before such a rewrite and held
    until the package's strategy returns, this has the persisted view record and match each
    message as it was handed, while the pass itself still compacts what the host rewrote.

    Messages added inside the block, and a message whose identity is reused by another, are
    matched as they stand.
    """
    token = _noted.set(
        {id(message): (message, content_digest(message.contents)) for message in messages}
    )
    try:
        yield
    finally:
        _noted.reset(token)


def handed_digest(message: Message) -> str | None:
    """``message``'s digest as handed, or as it stands when no host noted it."""
    noted = _noted.get()
    entry = None if noted is None else noted.get(id(message))
    if entry is not None and entry[0] is message:
        return entry[1]
    return content_digest(message.contents)


__all__ = ["handed_digest", "handed_form"]
