"""A walk counts what an edit's shedding put on a copy of the list only when it keeps the copy."""

from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest
from agent_framework import Content, Message
from agent_framework._compaction import _token_count  # pyright: ignore[reportPrivateUsage]
from test_record_budget import _record_pair, _sent, _size, _strategy, _Summarizer
from test_record_replay_per_pass import DEFAULT_RECORD_MERGE_PROMPT, _transcript

from maf_compaction import (
    ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
    _anchored,
    _composed,
    _toolsummary,
)
from maf_compaction._anchored import ShedLayout
from maf_compaction._media import annotate_token_counts
from maf_compaction._pass_seconds import WalkCount
from maf_compaction._record_replay import RecordEdit
from maf_compaction._toolsummary import consolidatable_record_groups

pytestmark = pytest.mark.anyio

type _Strategy = ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy

_MERGES = 3
_RECORDS = 3 * _MERGES


def _conversation() -> list[Message]:
    messages = [
        Message("system", ["Rules."], message_id="system"),
        Message("user", ["Start."], message_id="task"),
    ]
    for index in range(_RECORDS):
        call_id = f"t{index}"
        messages += [
            Message(
                "assistant",
                [Content.from_function_call(call_id=call_id, name="lookup", arguments="{}")],
                message_id=f"{call_id}_call",
            ),
            Message(
                "tool",
                [Content.from_function_result(call_id=call_id, result=f"Value {index}. " * 20)],
                message_id=f"{call_id}_result",
            ),
            *_record_pair(index),
        ]
    return [*messages, Message("user", ["Compare them."], message_id="last")]


def _new() -> _Strategy:
    return _strategy(_Summarizer(), budget=1_000_000, cap=None)


async def _journal() -> tuple[list[RecordEdit], set[str]]:
    """Merges, each accepted after more of the list was shed, and everything shed."""
    strategy = _new()
    messages = _conversation()
    _size(messages)
    for index in range(_MERGES):
        first = index * 3
        strategy._shed_ids.update(
            f"t{turn}_{end}" for turn in range(first, first + 3) for end in ("call", "result")
        )
        assert strategy._keep_shedding(messages)
        groups = consolidatable_record_groups(messages)[index : index + 3]
        outcome = await strategy._consolidate(
            messages,
            groups,
            prompt=DEFAULT_RECORD_MERGE_PROMPT,
            transcript=_transcript(messages, groups),
        )
        assert outcome == "accepted"
    edits = [edit for edit in strategy._record_order if edit.text is not None]
    assert len(edits) == _MERGES
    return edits, set(strategy._shed_ids)


def _restored(edits: list[RecordEdit], shed: set[str]) -> tuple[_Strategy, list[Message]]:
    """A strategy holding ``edits``, and a list that everything was shed from beforehand."""
    cold = _new()
    cold._record_order = list(edits)
    cold._shed_ids.update(shed)
    messages = _conversation()
    _size(messages)
    assert cold._keep_shedding(messages)
    return cold, messages


def _watch_copies(monkeypatch: pytest.MonkeyPatch, live: list[Message]) -> list[str]:
    """Name the module of every count the replay asks for on a list other than ``live``."""
    counted: list[str] = []

    def watched(name: str) -> Callable[..., None]:
        def count(messages: list[Message], **kwargs: Any) -> None:
            if messages is not live:
                counted.append(name)
            annotate_token_counts(messages, **kwargs)

        return count

    for module in (_anchored, _composed, _toolsummary):
        monkeypatch.setattr(module, "annotate_token_counts", watched(module.__name__))
    return counted


def _token_counts(messages: list[Message]) -> list[int | None]:
    return [_token_count(message) for message in messages]


def _assert_counted_as_a_recount_would(strategy: _Strategy, messages: list[Message]) -> None:
    recounted = copy.deepcopy(messages)
    annotate_token_counts(recounted, tokenizer=strategy.tokenizer, force_retokenize=True)
    assert None not in _token_counts(messages)
    assert _token_counts(messages) == _token_counts(recounted)


async def test_a_copy_whose_edit_is_not_found_is_not_counted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (first, second, _), shed = await _journal()
    # Every record it merged is on the list, and the window it was accepted on is not.
    lost = replace(second, sources=f"v2:{'0' * 64}:{'0' * 64}", window="0" * 64)
    cold, messages = _restored([first, lost], shed)
    counted = _watch_copies(monkeypatch, messages)

    assert cold._replay_record_edits(messages)

    counts = cold._walk_counts
    assert counts[WalkCount.STAGED] == counts[WalkCount.TRIED] == 2
    assert counts[WalkCount.SHED] == counts[WalkCount.MATCHED] == 1
    # The one count is the first merge's.
    assert counted == [_toolsummary.__name__]


async def test_a_kept_copy_is_counted_once_and_in_full(monkeypatch: pytest.MonkeyPatch) -> None:
    edits, shed = await _journal()
    cold, messages = _restored(edits, shed)
    control, counted_at_once = _restored(edits, shed)
    counted = _watch_copies(monkeypatch, messages)

    assert cold._replay_record_edits(messages)

    counts = cold._walk_counts
    assert counts[WalkCount.MATCHED] == len(edits)
    assert counts[WalkCount.STAGED] == counts[WalkCount.SHED] == len(edits) - 1
    # The last merge is made on the list itself.
    assert counted == [_toolsummary.__name__] * (len(edits) - 1)
    _assert_counted_as_a_recount_would(cold, messages)

    monkeypatch.setattr(
        _composed, "ShedLayout", lambda *, counts, leave_uncounted: ShedLayout(counts=counts)
    )
    assert control._replay_record_edits(counted_at_once)
    assert _sent(messages) == _sent(counted_at_once)
    assert _token_counts(messages) == _token_counts(counted_at_once)
