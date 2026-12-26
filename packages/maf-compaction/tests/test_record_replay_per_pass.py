"""A replay reads the history once, however many stored edits it then looks for in it."""

from __future__ import annotations

import copy
import dataclasses
import gc
import hashlib
import weakref
from collections import Counter
from typing import Any

import pytest
from agent_framework import Message
from agent_framework._compaction import (
    EXCLUDED_KEY,
    GROUP_ANNOTATION_KEY,
    GROUP_TOKEN_COUNT_KEY,
)
from test_pass_cost import (
    DEFAULT_RECORD_MERGE_PROMPT,
    _counting,
    _history,
    _retain_later_reasoning,
    _transcript,
    consolidatable_record_groups,
)
from test_record_budget import TOKENIZER, _sent, _size, _strategy, _Summarizer

from maf_compaction import _anchored, _record_replay
from maf_compaction._anchored import AnchoredCompactionStrategy
from maf_compaction._composed import ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
from maf_compaction._media import TokenCounts, annotate_token_counts
from maf_compaction._record_replay import MessageKeyCache, RecordEdit, ReplayView

pytestmark = pytest.mark.anyio

RECORDS = 40
NARRATION = 24
MERGES = 3
#: Window widths the unmatched edits ask for, so more edits bring no new width.
WIDTHS = 3
FEW = 6
MANY = 4 * FEW
WEIGHT_KEY = "_test_weight"
WEIGHED = 50
#: A fingerprint no message has.
GONE_MEMBER = "0" * 64
PER_HISTORY = ("_source_key", "split_combined_notes", "group_messages")


async def _unmatched(
    edits: int,
    *,
    merges: int = MERGES,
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
    for _ in range(merges):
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


def _staged(messages: list[Message]) -> list[Message]:
    """Copies that share their contents with ``messages``, as a replay's staged list does."""
    copies = [copy.copy(message) for message in messages]
    for message in copies:
        message.additional_properties = copy.deepcopy(message.additional_properties)
    return copies


async def test_lists_shed_in_one_replay_count_each_message_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    strategy, _, handed = await _unmatched(FEW)
    anchored = strategy.tool_results.fallback
    shed = sorted(strategy._shed_ids)
    counted: Counter[str] = Counter()
    _counting(monkeypatch, type(TOKENIZER), "count_tokens", counted)
    shared = TokenCounts()
    lists: dict[str, list[Message]] = {}
    calls: dict[str, int] = {}
    for name, counts in (("plain", None), ("first", shared), ("second", shared)):
        lists[name] = _staged(handed)
        before = counted["count_tokens"]
        assert anchored.shed_again(lists[name], shed, layout=_anchored.ShedLayout(counts=counts))
        calls[name] = counted["count_tokens"] - before

    assert calls["plain"] > len(handed) // 2
    assert calls["second"] <= NARRATION
    assert _token_counts(lists["second"]) == _token_counts(lists["plain"])
    assert _token_counts(lists["first"]) == _token_counts(lists["plain"])


def _token_counts(messages: list[Message]) -> list[object]:
    return [
        message.additional_properties[GROUP_ANNOTATION_KEY].get(GROUP_TOKEN_COUNT_KEY)
        for message in messages
    ]


@pytest.mark.parametrize("which", ["applied", "handed"])
async def test_an_edit_with_a_member_gone_builds_no_candidate(
    monkeypatch: pytest.MonkeyPatch, which: str
) -> None:
    strategy, messages, handed = await _unmatched(0)
    history = messages if which == "applied" else handed
    expected = copy.deepcopy(history)
    strategy._replay_record_edits(expected)
    merged = strategy._record_order[-1]
    assert merged.members
    # Accepted before anything was shed, so each needs a list of its own with the sheds undone.
    strategy._record_order.extend(
        dataclasses.replace(
            merged,
            sources=f"v2:{hashlib.sha256(str(index).encode()).hexdigest()}:",
            members=[*merged.members, GONE_MEMBER],
            shed_ids=[],
            window=None,
        )
        for index in range(FEW)
    )
    calls: Counter[str] = Counter()
    composed = ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
    for name in ("_record_replay_view", "_match_record_edit"):
        _counting(monkeypatch, composed, name, calls)
    before = Counter(calls)
    control = copy.deepcopy(history)
    for edit in strategy._record_order[-FEW:]:
        edit.members.remove(GONE_MEMBER)
    strategy._replay_record_edits(control)
    present = calls - before
    for edit in strategy._record_order[-FEW:]:
        edit.members.append(GONE_MEMBER)
    before = Counter(calls)

    strategy._replay_record_edits(history)

    gone = calls - before
    assert present["_match_record_edit"] - gone["_match_record_edit"] == FEW
    assert gone["_record_replay_view"] <= present["_record_replay_view"]
    assert _sent(history) == _sent(expected) == _sent(control)


@pytest.mark.parametrize("held", ["changing", "constant"])
async def test_one_staged_view_is_alive_at_a_time(
    monkeypatch: pytest.MonkeyPatch, held: str
) -> None:
    alive: dict[int, int] = {}
    built: dict[int, int] = {}
    for merges in (MERGES, 2 * MERGES):
        strategy, history, _ = await _unmatched(0, merges=merges)
        real = list(strategy._record_order)
        shed = sorted(strategy._shed_ids)

        def unmatched(index: int, shed_ids: list[str], last: RecordEdit = real[-1]) -> RecordEdit:
            return dataclasses.replace(
                last,
                sources=f"v2:{hashlib.sha256(str(index).encode()).hexdigest()}:",
                members=[],
                shed_ids=shed_ids,
            )

        if held == "changing":
            # One before each merge, so each is staged under other held outputs.
            strategy._record_order[:] = [
                edit
                for index, accepted in enumerate(real)
                for edit in (unmatched(index, []), accepted)
            ]
        else:
            # All behind the last merge, each accepted after a different shed.
            strategy._record_order.extend(
                unmatched(index, shed[: index + 1]) for index in range(merges)
            )
        staged: list[weakref.ref[ReplayView]] = []
        most = 0
        original = ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy._record_replay_view

        def staging(self: Any, base: ReplayView, *args: Any) -> ReplayView:
            nonlocal most
            gc.collect()
            most = max(most, sum(view() is not None for view in staged))
            view = original(self, base, *args)
            if view is not base:
                staged.append(weakref.ref(view))
            return view

        with monkeypatch.context() as patch:
            patch.setattr(
                ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
                "_record_replay_view",
                staging,
            )
            strategy._replay_record_edits(history)
        alive[merges] = most
        built[merges] = len(staged)

    assert built[2 * MERGES] > built[MERGES] > 1
    assert alive[2 * MERGES] == alive[MERGES] <= 1


async def test_the_member_bound_keeps_no_serialized_contents() -> None:
    strategy, messages, _ = await _unmatched(0)
    base = ReplayView(messages, key_cache=MessageKeyCache())

    possible = strategy._possible_record_members(base)

    assert not base.key_cache.serialized
    assert set(strategy._record_order[-1].members) <= possible
    assert {
        base.message_key(index)
        for index, message in enumerate(messages)
        if not message.additional_properties.get(EXCLUDED_KEY)
    } <= possible


class _WholeMessages:
    """Counts a message by a property no serialized text shows."""

    def count_tokens(self, text: str) -> int:
        return len(text)

    def count_message_tokens(self, message: Message) -> int:
        return WEIGHED if message.additional_properties.get(WEIGHT_KEY) else 1


async def test_a_whole_message_tokenizer_recounts_every_message_after_a_shed() -> None:
    strategy, _, handed = await _unmatched(0)
    tokenizer = _WholeMessages()
    anchored = AnchoredCompactionStrategy(max_input_tokens=1_000_000, tokenizer=tokenizer)
    annotate_token_counts(handed, tokenizer=tokenizer, force_retokenize=True)
    handed[0].additional_properties[WEIGHT_KEY] = True

    assert anchored.shed_again(
        handed,
        sorted(strategy._shed_ids),
        layout=_anchored.ShedLayout(counts=TokenCounts()),
    )

    assert _token_counts(handed)[0] == WEIGHED
