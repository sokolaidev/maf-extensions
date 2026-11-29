"""The form a host was handed its messages in, before a strategy of its own rewrote them."""

from __future__ import annotations

import weakref
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from agent_framework import Content, Message

from ._view_digest import content_digest, json_digest

_READ_ERRORS = (AttributeError, KeyError, TypeError, ValueError, RecursionError)


class _Forms:
    """What one :func:`handed_form` block noted, by object identity; the object proves it."""

    def __init__(self) -> None:
        self.items: dict[int, tuple[Content, Any]] = {}
        self.messages: dict[int, tuple[Message, str | None]] = {}


_current: ContextVar[_Forms | None] = ContextVar("maf_compaction_handed_form", default=None)


class _Carried:
    """An object's form as first handed, and as the host's last block left it.

    A host's list keeps its objects across the calls of one run, so a call is handed what the
    host's strategy rewrote on the call before. An object the host's block left as it still is
    keeps the form it was first handed in; one changed since, by anything else, is handed anew.
    """

    def __init__(self) -> None:
        self._entries: dict[int, tuple[weakref.ref[Any], Any, Any]] = {}

    def handed(self, value: Any, current: Any) -> Any:
        entry = self._entries.get(id(value))
        if entry is not None and entry[0]() is value and entry[2] == current:
            return entry[1]
        return current

    def left(self, value: Any, handed: Any, current: Any) -> None:
        key = id(value)
        self._entries[key] = (weakref.ref(value, self._forget(key)), handed, current)

    def _forget(self, key: int) -> Callable[[weakref.ref[Any]], None]:
        def forget(ref: weakref.ref[Any]) -> None:
            entry = self._entries.get(key)
            if entry is not None and entry[0] is ref:
                del self._entries[key]

        return forget


_carried_items = _Carried()
_carried_messages = _Carried()


@contextmanager
def handed_form(messages: Sequence[Message]) -> Generator[None]:
    """Note ``messages`` as handed, for a host strategy that rewrites them before compaction.

    A persisted compacted view records each stored message by its contents, and a later turn
    is matched against that record. A host strategy that rewrites messages in place ahead of
    the package -- collapsing an earlier copy of a repeated tool result once a newer copy
    arrives, say -- changes an old message's contents on a later turn although the stored
    message never changed, and the view no longer fits. Entered before such a rewrite and held
    until the package's strategy returns, this has the persisted view record and match each
    message as it was handed, while the pass itself still compacts what the host rewrote. A
    rewrite inside the block is no edit after handing, either, to the view the pass writes, nor
    on the run's next call, which is handed what the block left: a message the block left as it
    still is keeps the form it was first handed in. One changed between blocks is handed anew.

    Items added inside the block, and an object whose identity another reuses, read as they
    stand.
    """
    forms = _Forms()
    for message in messages:
        try:
            current = [item.to_dict() for item in message.contents]
        except _READ_ERRORS:
            forms.messages[id(message)] = (message, None)
            continue
        handed: list[Any] = []
        for item, form in zip(message.contents, current, strict=True):
            first = _carried_items.handed(item, form)
            forms.items[id(item)] = (item, first)
            handed.append(first)
        # A host that copies its messages between calls keeps their items: read them as the
        # items were first handed, unless this very message was, under other items.
        digest = _digest(current)
        carried = _carried_messages.handed(message, digest)
        forms.messages[id(message)] = (message, carried if carried != digest else _digest(handed))
    token = _current.set(forms)
    try:
        yield
    finally:
        _current.reset(token)
        _leave(forms)


def _leave(forms: _Forms) -> None:
    for item, handed in forms.items.values():
        try:
            _carried_items.left(item, handed, item.to_dict())
        except _READ_ERRORS:
            continue
    for message, handed in forms.messages.values():
        try:
            current = _digest([item.to_dict() for item in message.contents])
        except _READ_ERRORS:
            continue
        _carried_messages.left(message, handed, current)


def _digest(forms: list[Any]) -> str | None:
    try:
        return json_digest(forms)
    except (TypeError, ValueError, RecursionError):
        return None


def handed_contents_digest(items: Sequence[Content]) -> str | None:
    """``items``' digest as handed, each item as it stands when no host noted it."""
    forms = _current.get()
    if forms is None or not forms.items:
        return content_digest(items)
    try:
        handed: list[Any] = []
        for item in items:
            entry = forms.items.get(id(item))
            handed.append(entry[1] if entry is not None and entry[0] is item else item.to_dict())
        return json_digest(handed)
    except _READ_ERRORS:
        return None


def handed_digest(message: Message) -> str | None:
    """``message``'s digest as handed, or as it stands when no host noted it."""
    forms = _current.get()
    entry = None if forms is None else forms.messages.get(id(message))
    if entry is not None and entry[0] is message:
        return entry[1]
    return handed_contents_digest(message.contents)


__all__ = ["handed_contents_digest", "handed_digest", "handed_form"]
