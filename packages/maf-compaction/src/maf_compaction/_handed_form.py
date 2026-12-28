"""The form a host was handed its messages in, before a strategy of its own rewrote them."""

from __future__ import annotations

import threading
import weakref
from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any

from agent_framework import Content, Message

from ._offload import off_loop
from ._view_digest import content_digest, is_per_call, json_digest

_READ_ERRORS = (AttributeError, KeyError, TypeError, ValueError, RecursionError)


class _Forms:
    """What one :func:`handed_form` block noted, by object identity; the object proves it."""

    def __init__(self) -> None:
        self.items: dict[int, tuple[Content, Any]] = {}
        self.messages: dict[int, tuple[Message, str | None]] = {}
        self.open = True

    def release(self) -> None:
        """Drop the noted list once the block ends, though a context copied inside it lives on."""
        self.open = False
        self.items = {}
        self.messages = {}


_current: ContextVar[_Forms | None] = ContextVar("maf_compaction_handed_form", default=None)


def _active() -> _Forms | None:
    forms = _current.get()
    return forms if forms is not None and forms.open else None


class _Carried:
    """Each item's form as first handed, and as the host's last block left it.

    A host's list keeps its items across the calls of one run, so a call is handed what the
    host's strategy rewrote on the call before. An item the host's block left as it still is
    keeps the form it was first handed in; one changed since, by anything else, is handed anew.
    Only items carry a form: a message reads as its items do, so the two never disagree.
    """

    def __init__(self) -> None:
        self._entries: dict[int, tuple[weakref.ref[Any], Any, Any]] = {}
        # Re-entrant: a freed item's callback runs on the thread that freed it, also on one
        # inside this lock.
        self._lock = threading.RLock()

    def handed(self, item: Any, current: Any) -> Any:
        with self._lock:
            entry = self._entries.get(id(item))
        # By canonical JSON: Python's equality takes 1, 1.0 and True for one another. A form JSON
        # cannot represent has no digest, and two of those prove nothing about each other.
        if (
            entry is not None
            and entry[0]() is item
            and entry[2] is not None
            and entry[2] == _digest(current)
        ):
            return entry[1]
        return current

    def left(self, item: Any, handed: Any, current: Any) -> None:
        key = id(item)
        entry = (weakref.ref(item, self._forget(key)), handed, _digest(current))
        with self._lock:
            self._entries[key] = entry

    def _forget(self, key: int) -> Callable[[weakref.ref[Any]], None]:
        def forget(ref: weakref.ref[Any]) -> None:
            with self._lock:
                entry = self._entries.get(key)
                if entry is not None and entry[0] is ref:
                    del self._entries[key]

        return forget


_carried = _Carried()


@asynccontextmanager
async def handed_form(messages: Sequence[Message]) -> AsyncGenerator[None]:
    """Note ``messages`` as handed, for a host strategy that rewrites them before compaction.

    A persisted compacted view records each stored message by its contents, and a later turn
    is matched against that record. A host strategy that rewrites messages in place ahead of
    the package -- collapsing an earlier copy of a repeated tool result once a newer copy
    arrives, say -- changes an old message's contents on a later turn although the stored
    message never changed, and the view no longer fits. Entered before such a rewrite and held
    until the package's strategy returns, this has the persisted view record and match each
    message as it was handed, while the pass itself still compacts what the host rewrote.

    A rewrite inside the block is no edit after handing, either: not to the view the pass
    writes, and not on the run's next call, which is handed the items the block left, so an item
    left as it still is keeps the form it was first handed in, while one changed between blocks
    is read anew. A block entered inside another reads each item as the enclosing block was
    handed it. An item added inside the block, or put in place of another, is read as it
    stands on a later call: what a host stores for it cannot be known, so a view recording it
    declines rather than matching something else. The history is read, on entry and exit, off
    the event loop.
    """
    forms = await off_loop(_note, list(messages), _active())
    token = _current.set(forms)
    try:
        yield
    finally:
        _current.reset(token)
        try:
            await off_loop(_leave, forms)
        finally:
            forms.release()


def _note(messages: list[Message], enclosing: _Forms | None) -> _Forms:
    forms = _Forms()
    for message in messages:
        try:
            # A per-call item is no part of the form, as in :func:`content_digest`.
            items = [item for item in message.contents if not is_per_call(item)]
            current = [item.to_dict() for item in items]
        except _READ_ERRORS:
            forms.messages[id(message)] = (message, None)
            continue
        handed: list[Any] = []
        for item, form in zip(items, current, strict=True):
            # Inside another block, an item reads as that block was handed it.
            outer = None if enclosing is None else enclosing.items.get(id(item))
            first = (
                outer[1] if outer is not None and outer[0] is item else _carried.handed(item, form)
            )
            forms.items[id(item)] = (item, first)
            handed.append(first)
        forms.messages[id(message)] = (message, _digest(handed))
    return forms


def _leave(forms: _Forms) -> None:
    for item, handed in forms.items.values():
        try:
            _carried.left(item, handed, item.to_dict())
        except _READ_ERRORS:
            continue


def _digest(forms: list[Any]) -> str | None:
    try:
        return json_digest(forms)
    except (TypeError, ValueError, RecursionError):
        return None


def noting() -> bool:
    """Whether a :func:`handed_form` block is active, so a handed form can differ from contents."""
    return _active() is not None


def handed_contents_digest(items: Sequence[Content], *, carried: bool = False) -> str | None:
    """Digest the active handed form, optionally recognizing items left by an earlier pass."""
    forms = _active()
    if not carried and (forms is None or not forms.items):
        return content_digest(items)
    try:
        handed: list[Any] = []
        for item in items:
            if is_per_call(item):
                continue
            entry = forms.items.get(id(item)) if forms is not None else None
            if entry is not None and entry[0] is item:
                handed.append(entry[1])
            else:
                current = item.to_dict()
                handed.append(_carried.handed(item, current) if carried else current)
        return json_digest(handed)
    except _READ_ERRORS:
        return None


def handed_digest(message: Message, *, current: str | None) -> str | None:
    """``message``'s digest as handed, or ``current``, its digest now, when no host noted it."""
    forms = _active()
    entry = None if forms is None else forms.messages.get(id(message))
    if entry is not None and entry[0] is message:
        return entry[1]
    return current


__all__ = ["handed_contents_digest", "handed_digest", "handed_form", "noting"]
