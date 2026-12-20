"""Bind live summary inputs separately from serialized source links."""

from collections.abc import Generator, Iterable
from contextlib import contextmanager
from copy import copy
from typing import Any, cast

from agent_framework import Message
from agent_framework._compaction import (
    _SUMMARY_INPUTS,  # pyright: ignore[reportPrivateUsage]
    GROUP_ANNOTATION_KEY,
    SUMMARY_OF_GROUP_IDS_KEY,
    SUMMARY_OF_MESSAGE_IDS_KEY,
    _record_summary_inputs,  # pyright: ignore[reportPrivateUsage]
)


def collecting_inputs() -> bool:
    """Only provider compaction consumes run-scoped input bindings."""
    return _SUMMARY_INPUTS.get() is not None


class StagedBindings:
    """Keep speculative sources out of the provider until their history is accepted."""

    def __init__(self) -> None:
        self._inputs: dict[int, tuple[Message, tuple[Message, ...]]] = {}

    def fork(self) -> "StagedBindings":
        child = StagedBindings()
        child._inputs.update(self._inputs)
        return child

    @contextmanager
    def capture(self) -> Generator[None]:
        if not collecting_inputs():
            yield
            return
        token = _SUMMARY_INPUTS.set(self._inputs)
        try:
            yield
        finally:
            _SUMMARY_INPUTS.reset(token)

    def commit(self) -> None:
        if (parent := _SUMMARY_INPUTS.get()) is not None:
            parent.update(self._inputs)
        self._inputs.clear()


def bind_summary(summary: Message, inputs: Iterable[Message]) -> None:
    """Let MAF combine provider labels from live objects, never serialized IDs."""
    _record_summary_inputs(summary, inputs)


def replay_copy(message: Message) -> Message:
    """Keep staged copies traceable to their live provider input for this pass."""
    staged = copy(message)
    bind_summary(staged, (message,))
    return staged


def bind_record(record: Message, messages: list[Message], groups: Iterable[dict[str, Any]]) -> None:
    """Include the entire source batch even when only some groups were covered."""
    bind_summary(
        record,
        (
            messages[i]
            for group in groups
            for i in range(group["start_index"], group["end_index"] + 1)
        ),
    )


def has_summary_links(message: Message) -> bool:
    """Require nonempty source links that generated summaries and removal notes carry."""
    annotation = message.additional_properties.get(GROUP_ANNOTATION_KEY)
    if not isinstance(annotation, dict):
        return False
    links = cast(dict[str, object], annotation)
    for key in (SUMMARY_OF_MESSAGE_IDS_KEY, SUMMARY_OF_GROUP_IDS_KEY):
        ids = links.get(key)
        if not isinstance(ids, list):
            return False
        values = cast(list[object], ids)
        if not values or not all(isinstance(value, str) and bool(value) for value in values):
            return False
    return True
