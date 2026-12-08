"""A replay reads the history once, however many stored edits it then looks for in it."""

from __future__ import annotations

import copy
import dataclasses
import hashlib
from collections import Counter

import pytest
from agent_framework import Message
from test_pass_cost import (
    DEFAULT_RECORD_MERGE_PROMPT,
    _counting,
    _history,
    _retain_later_reasoning,
    _transcript,
    consolidatable_record_groups,
)
from test_record_budget import _sent, _size, _strategy, _Summarizer

from maf_compaction import _anchored, _record_replay
from maf_compaction._composed import ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy

pytestmark = pytest.mark.anyio

RECORDS = 40
NARRATION = 24
MERGES = 3
#: Window widths the unmatched edits ask for, so more edits bring no new width.
WIDTHS = 3
FEW = 6
MANY = 4 * FEW
PER_HISTORY = ("_source_key", "split_combined_notes", "group_messages")


async def _unmatched(
    edits: int,
) -> tuple[
    ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy, list[Message], list[Message]
]:
    """A strategy holding ``edits`` stored edits no window matches, and its two histories."""
    messages = _history(RECORDS)
    step = len(messages) // NARRATION
    for index in range(NARRATION):
        at = 2 + index * step
        messages[at:at] = [
            Message("user", [f"Question {index}."], message_id=f"question{index}"),
            Message("assistant", [f"Narration {index}. " * 20], message_id=f"narration{index}"),
        ]
    handed = copy.deepcopy(messages)
    strategy = _strategy(_Summarizer(), budget=1_000_000, cap=None)
    _size(messages)
    assert strategy._reshape_records(messages)
    for _ in range(MERGES):
        groups = consolidatable_record_groups(messages)[:3]
        accepted = await strategy._consolidate(
            messages,
            groups,
            prompt=DEFAULT_RECORD_MERGE_PROMPT,
            transcript=_transcript(messages, groups),
        )
        assert accepted == "accepted"
    strategy._shed_ids.update(f"narration{index}" for index in range(NARRATION))
    assert strategy._keep_shedding(messages)
    for history in (messages, handed):
        _retain_later_reasoning(history)
        _size(history)
    merged = strategy._record_order[-1]
    shed = sorted(strategy._shed_ids)
    strategy._record_order.extend(
        dataclasses.replace(
            merged,
            sources=f"v2:{hashlib.sha256(str(index).encode()).hexdigest()}:",
            members=[],
            count=2 + index % WIDTHS,
            # Every edit after a different shed, each of a message since gone.
            shed_ids=[*shed, f"gone{index}"],
        )
        for index in range(edits)
    )
    return strategy, messages, handed


@pytest.mark.parametrize("which", ["applied", "handed"])
async def test_unmatched_edits_do_not_reread_the_history(
    monkeypatch: pytest.MonkeyPatch, which: str
) -> None:
    calls: dict[int, Counter[str]] = {}
    sent: dict[int, list[object]] = {}
    for edits in (FEW, MANY):
        strategy, messages, handed = await _unmatched(edits)
        history = messages if which == "applied" else handed
        counted: Counter[str] = Counter()
        with monkeypatch.context() as patch:
            _counting(patch, _record_replay, "_source_key", counted)
            _counting(patch, _record_replay, "split_combined_notes", counted)
            _counting(patch, _anchored, "group_messages", counted)
            strategy._replay_record_edits(history)
        calls[edits] = counted
        sent[edits] = _sent(history)

    assert calls[FEW]["_source_key"]
    assert {name: calls[MANY][name] for name in PER_HISTORY} == {
        name: calls[FEW][name] for name in PER_HISTORY
    }
    assert sent[MANY] == sent[FEW]


async def test_unmatched_edits_leave_the_replayed_history_as_the_applied_one() -> None:
    strategy, messages, handed = await _unmatched(MANY)

    assert strategy._replay_record_edits(handed)
    strategy._keep_shedding(handed)

    assert _sent(handed) == _sent(messages)
    assert not strategy._replay_record_edits(handed)


async def test_a_shed_layout_is_refilled_after_a_call_that_sheds() -> None:
    strategy, messages, handed = await _unmatched(FEW)
    anchored = strategy.tool_results.fallback
    shed = sorted(strategy._shed_ids)
    layout = _anchored.ShedLayout()
    plain = copy.deepcopy(handed)

    assert not anchored.shed_again(handed, ["gone"], layout=layout)
    assert layout.groups is not None
    assert anchored.shed_again(handed, shed[:1], layout=layout)
    assert layout.groups is None
    assert anchored.shed_again(handed, shed, layout=layout)
    assert not anchored.shed_again(handed, shed, layout=layout)
    assert not anchored.shed_again(handed, shed, layout=layout)

    assert anchored.shed_again(plain, shed[:1])
    assert anchored.shed_again(plain, shed)
    assert _sent(handed) == _sent(plain)
