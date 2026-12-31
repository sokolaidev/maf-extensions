"""The last steps of an over-budget pass: refetch notices anywhere, then the oldest records.

A prompt the chain and the shed leave over its budget still holds two things that can go. A
result of a refetchable tool can be asked for again wherever it sits, and, where the host opts
in, a record can be dropped for good. These tests drive the composed row to that point and read
what each step took, what it left, and what a later pass over stored originals sends.
"""

from __future__ import annotations

import copy
import json
import logging
import re
from collections import Counter
from typing import Any, Literal

import pytest
from agent_framework import Content, Message
from agent_framework._compaction import (
    EXCLUDE_REASON_KEY,
    EXCLUDED_KEY,
    annotate_message_groups,
    group_messages,
)
from test_pending_record_relief import _middleware
from test_record_budget import (
    TOKENIZER,
    _body,
    _history,
    _record_pair,
    _sent,
    _sent_values,
    _size,
    _Summarizer,
    _tool_group,
    _values,
)
from test_superseded import _exchange, _reasoning, _result_of

from maf_compaction import (
    CompactionBudgetExceeded,
    CompactionStack,
    RecallGate,
    set_preserved,
)
from maf_compaction._composed import (
    DROPPED_RECORDS_KEY,
    RECORDS_DROPPED_EVENT,
    ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
)
from maf_compaction._preserve import STANDS_IN_KEY
from maf_compaction._record_replay import LINEAGE_KEY
from maf_compaction._session import SNAPSHOT_VERSION_WITH_DROPPED_RECORDS
from maf_compaction._toolsummary import (
    RECORD_DROP_EXCLUDE_REASON,
    REFETCHABLE_HOLD,
    RecordGap,
    ToolResultAnchoredSummarizationCompactionStrategy,
    _RecordCoverage,
    _RecordStanding,
    _table_rows,
    active_record_groups,
    build_record_message,
    drop_record_groups,
    drop_records,
    droppable_records,
    records_in,
)
from maf_compaction._toolsummary import _recall_results as _match_recalls
from maf_compaction._toolsummary import _tokens as _record_tokens
from maf_compaction._usersummary import (
    SUMMARY_MODE_BOUNDARY,
    UserTurnAnchoredSummarizationCompactionStrategy,
)

pytestmark = pytest.mark.anyio

_Composed = ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
_Policy = Literal["shed", "raise"]
_POLICIES: list[_Policy] = ["raise", "shed"]

NOTICE = "Search output removed. Repeat this search if needed."
_SEARCHES = 5
#: The newest search round, which no assistant message has answered.
_UNANSWERED = "s4"
_RECORDS = 8


#: Every value a record of :func:`_recorded` must carry for a merge of it to be kept.
_CARRIED = re.compile(r"VAL-\d{3}-\d|CODE-\d{4}")


def _complete(body: str) -> str:
    """A merge answer that keeps every value, so the batch is merged."""
    return " ".join(sorted(set(_CARRIED.findall(body))))


def _lossy(body: str) -> str:
    """A merge answer that drops values, so every batch is refused and the records stand."""
    return _values(0)[0]


def _strategy(
    budget: int,
    policy: _Policy = "raise",
    *,
    head: int = 1,
    tail: int = 1,
    kind: type[_Composed] = _Composed,
    **kwargs: Any,
) -> _Composed:
    return kind(
        tokenizer=TOKENIZER,
        tool_results=ToolResultAnchoredSummarizationCompactionStrategy(
            max_input_tokens=budget,
            tokenizer=TOKENIZER,
            keep_head_groups=head,
            keep_tail_groups=tail,
            trigger_fraction=0.01,
            fallback_fraction=0.99,
        ),
        user_turns=UserTurnAnchoredSummarizationCompactionStrategy(
            max_input_tokens=budget,
            tokenizer=TOKENIZER,
            client=_Summarizer(merge=_lossy),
            trigger_fraction=0.01,
            summary_mode=SUMMARY_MODE_BOUNDARY,
            remembered_requests=2,
        ),
        overflow_policy=policy,
        harder_attempts=0,
        **kwargs,
    )


def _opening() -> list[Message]:
    return [
        Message(role="system", contents=["You are an assistant."], message_id="sys"),
        Message(role="user", contents=["Look everything up."], message_id="task"),
    ]


def _searches() -> list[Message]:
    """A record, then search rounds after it: two in the band and three in the tail."""
    messages = [*_opening(), *_record_pair(0)]
    for index in range(_SEARCHES):
        messages += _exchange(f"s{index}", "search", {"query": index}, f"hit {index} " * 120)
    return messages


def _refetching(budget: int, policy: _Policy, **kwargs: Any) -> _Composed:
    return _strategy(budget, policy, tail=3, refetchable_tools={"search": NOTICE}, **kwargs)


def _noticed(messages: list[Message]) -> list[str]:
    return [
        f"s{index}"
        for index in range(_SEARCHES)
        if _result_of(messages, f"s{index}").result == NOTICE
    ]


async def _fits(strategy: _Composed, messages: list[Message], **options: Any) -> bool:
    try:
        await strategy.compact_before(messages, options=options)
    except CompactionBudgetExceeded:
        return False
    return True


@pytest.mark.parametrize("policy", _POLICIES)
async def test_over_budget_a_held_group_after_the_newest_record_gets_a_notice(
    policy: _Policy, caplog: pytest.LogCaptureFixture
) -> None:
    original = _searches()
    budget = int(_size(copy.deepcopy(original)) * 0.25)
    strategy = _refetching(budget, policy)
    messages = copy.deepcopy(original)

    with caplog.at_level(logging.INFO, logger="maf_compaction"):
        await _fits(strategy, messages)

    # The band's two were noticed before; the tail's two are what the budget step reaches.
    assert _noticed(messages) == ["s0", "s1", "s2", "s3"]
    assert strategy.refetchable_results_shortened == 4
    (line,) = [
        r.getMessage() for r in caplog.records if r.getMessage().startswith("Compaction pass")
    ]
    assert "refetchable=4" in line
    for call_id in ("s2", "s3"):
        held = next(m for m in messages if m.message_id == f"result-{call_id}")
        assert not held.additional_properties.get(EXCLUDED_KEY)
        assert held.additional_properties["_preserve_reason"] == REFETCHABLE_HOLD

    # The notices are decisions: a restored strategy puts them back on stored originals.
    restored = _refetching(budget, policy)
    restored.restore_session_state(copy.deepcopy(strategy.session_state()))
    stored = copy.deepcopy(original)
    await _fits(restored, stored)
    assert _sent(stored) == _sent(messages)


async def test_over_budget_notices_point_to_the_hosts_copy() -> None:
    original = _searches()

    def notice(tool: str, result: Content) -> str | None:
        return f"See {result.additional_properties['copy']}"

    for index in range(_SEARCHES):
        _result_of(original, f"s{index}").additional_properties["copy"] = f"copies/{index}.md"
    budget = int(_size(copy.deepcopy(original)) * 0.25)
    messages = copy.deepcopy(original)
    await _fits(_refetching(budget, "shed", refetchable_notice=notice), messages)

    assert [_result_of(messages, f"s{index}").result for index in range(4)] == [
        f"See copies/{index}.md" for index in range(4)
    ]
    # The round the model has not answered keeps its result.
    assert _result_of(messages, "s4").result == _result_of(original, "s4").result


async def test_notices_come_before_the_shed_so_a_group_they_fit_keeps_its_call() -> None:
    """A notice keeps the call to repeat; the shed loses the whole group, so it goes second."""
    original = _searches()
    noticed = copy.deepcopy(original)
    for index in range(_SEARCHES - 1):
        _result_of(noticed, f"s{index}").result = NOTICE
    messages = copy.deepcopy(original)

    assert await _fits(_refetching(_size(noticed), "shed"), messages)

    # The step stops at the first notice that fits, which reaches past the band into the tail.
    assert _noticed(messages)[:3] == ["s0", "s1", "s2"]
    searches = {f"result-s{index}" for index in range(_SEARCHES)}
    shed = [
        m.message_id
        for m in messages
        if m.message_id in searches and m.additional_properties.get(EXCLUDED_KEY)
    ]
    assert shed == [], "no search was shed once the notices fit the prompt"


@pytest.mark.parametrize("policy", _POLICIES)
async def test_the_newest_unanswered_round_is_never_rewritten(policy: _Policy) -> None:
    original = _searches()
    whole = _result_of(original, _UNANSWERED).result
    messages = copy.deepcopy(original)
    strategy = _refetching(100, policy)

    with pytest.raises(CompactionBudgetExceeded):
        await strategy(messages)

    assert _result_of(messages, _UNANSWERED).result == whole
    assert _UNANSWERED not in _noticed(messages)

    # Once the model has answered it, it is one more result that can be fetched again.
    answered = [*copy.deepcopy(original), Message("assistant", ["Found it."], message_id="answer")]
    with pytest.raises(CompactionBudgetExceeded):
        await _refetching(100, policy)(answered)
    assert _UNANSWERED in _noticed(answered)


@pytest.mark.parametrize("policy", _POLICIES)
async def test_with_no_tail_the_band_still_leaves_the_unanswered_round(policy: _Policy) -> None:
    messages = _searches()
    budget = int(_size(copy.deepcopy(messages)) * 0.9)
    strategy = _strategy(budget, policy, tail=0, refetchable_tools={"search": NOTICE})

    assert await _fits(strategy, messages)

    assert _noticed(messages) == ["s0", "s1", "s2", "s3"]
    assert _UNANSWERED not in _noticed(messages)


@pytest.mark.parametrize("policy", _POLICIES)
async def test_within_budget_the_tail_is_left_alone(policy: _Policy) -> None:
    messages = _searches()
    budget = int(_size(copy.deepcopy(messages)) * 0.9)
    strategy = _refetching(budget, policy, drop_records_over_budget=True)

    assert await _fits(strategy, messages)

    assert _noticed(messages) == ["s0", "s1"], "the band's notices alone, as before"
    assert strategy.records_dropped == 0
    assert DROPPED_RECORDS_KEY not in strategy.decision_state().to_dict()


async def test_under_raise_notices_stay_behind_retained_reasoning() -> None:
    def conversation() -> list[Message]:
        messages = _searches()
        messages.insert(len(messages) - 2, _reasoning("think"))
        return messages

    kept = conversation()
    with pytest.raises(CompactionBudgetExceeded):
        await _refetching(100, "raise")(kept)
    assert _noticed(kept) == []

    yielded = conversation()
    with pytest.raises(CompactionBudgetExceeded):
        await _refetching(100, "shed")(yielded)
    assert _noticed(yielded) == ["s0", "s1", "s2", "s3"]


def _recorded(records: int = _RECORDS) -> list[Message]:
    """Tool groups, each with the record that covers it, so only records are left to send."""
    messages = _opening()
    for index in range(records):
        messages += _tool_group(index)
        messages += _record_pair(index, body=f"code=CODE-{index:04d} " + _body(index))
    messages.append(Message(role="user", contents=["Now compare them."], message_id="last"))
    return messages


def _dropped(messages: list[Message]) -> list[Message]:
    return [
        message
        for message in messages
        if message.additional_properties.get(EXCLUDED_KEY)
        and message.additional_properties.get(EXCLUDE_REASON_KEY) == RECORD_DROP_EXCLUDE_REASON
    ]


def _tokens(message: Message) -> int:
    clone = copy.copy(message)
    clone.additional_properties = {}
    return _size([clone])


async def _floor(conversation: list[Message], policy: _Policy) -> int:
    """What the conversation costs once everything but dropping records has been done."""
    with pytest.raises(CompactionBudgetExceeded) as refused:
        await _strategy(1, policy)(copy.deepcopy(conversation))
    return refused.value.tokens


@pytest.mark.parametrize("policy", _POLICIES)
async def test_records_are_dropped_only_with_the_option_on(policy: _Policy) -> None:
    budget = await _floor(_recorded(), policy) - 400
    messages = _recorded()
    strategy = _strategy(budget, policy)

    with pytest.raises(CompactionBudgetExceeded):
        await strategy(messages)

    assert not strategy.drop_records_over_budget
    assert strategy.records_dropped == 0 and not _dropped(messages)
    assert len(active_record_groups(messages)) == _RECORDS
    assert DROPPED_RECORDS_KEY not in strategy.decision_state().to_dict()


@pytest.mark.parametrize("policy", _POLICIES)
async def test_exactly_the_oldest_records_needed_to_fit_are_dropped(
    policy: _Policy, caplog: pytest.LogCaptureFixture
) -> None:
    budget = await _floor(_recorded(), policy) - 400
    messages = _recorded()
    strategy = _strategy(budget, policy, drop_records_over_budget=True)

    with caplog.at_level(logging.INFO, logger="maf_compaction"):
        assert await strategy.compact_before(messages, options={})

    dropped = _dropped(messages)
    count = len(dropped)
    assert 1 < count < _RECORDS - 1, "the premise: several dropped and several droppable left"
    assert strategy.records_dropped == count
    # Oldest first: the dropped records are exactly the first ones, in order.
    assert _sent_values(messages) == {
        value for index in range(count, _RECORDS) for value in _values(index)
    }
    assert len(active_record_groups(messages)) == _RECORDS - count
    # No headroom: the prompt fits, and with the last dropped record back it would not.
    size = _size(messages)
    assert size <= budget < size + _tokens(dropped[-1])

    (line,) = [
        r.getMessage() for r in caplog.records if r.getMessage().startswith("Compaction pass")
    ]
    assert f"{RECORDS_DROPPED_EVENT}={count}" in line
    (warning,) = [r for r in caplog.records if "dropped its oldest records" in r.getMessage()]
    assert warning.levelno == logging.WARNING
    assert all(str(message.message_id) in warning.getMessage() for message in dropped)

    # A prompt that fits loses nothing more.
    assert not await strategy.compact_before(messages, options={})
    assert strategy.records_dropped == count and _dropped(messages) == dropped


@pytest.mark.parametrize("policy", _POLICIES)
async def test_the_head_the_tail_the_newest_and_a_held_record_are_never_dropped(
    policy: _Policy,
) -> None:
    messages = _history(_RECORDS)
    set_preserved(messages[8], preserved=True, reason="host")
    strategy = _strategy(1, policy, head=3, tail=2, drop_records_over_budget=True)

    with pytest.raises(CompactionBudgetExceeded):
        await strategy(messages)

    kept = {0: "the head", 3: "the host's hold", _RECORDS - 1: "the newest, in the tail"}
    assert _sent_values(messages) == {value for index in kept for value in _values(index)}
    assert strategy.records_dropped == _RECORDS - len(kept)
    assert not messages[0].additional_properties.get(EXCLUDED_KEY)
    assert not messages[1].additional_properties.get(EXCLUDED_KEY)
    assert not messages[-1].additional_properties.get(EXCLUDED_KEY)


def _stack(budget: int, policy: _Policy) -> CompactionStack:
    middleware = _middleware()
    gate = RecallGate()
    middleware.arm, middleware.disarm = gate.arm, gate.disarm
    return CompactionStack(
        _strategy(budget, policy, drop_records_over_budget=True), gate, middleware
    )


@pytest.mark.parametrize("policy", _POLICIES)
async def test_dropped_records_stay_dropped_over_stored_originals_and_a_restore(
    policy: _Policy,
) -> None:
    original = _recorded()
    budget = await _floor(original, policy) - 400
    first = _stack(budget, policy)
    strategy = first.strategy
    assert isinstance(strategy, _Composed)
    messages = copy.deepcopy(original)
    await strategy(messages)
    count = strategy.records_dropped
    assert count > 1
    lost = {value for index in range(count) for value in _values(index)}

    # The same strategy over the store's originals, as the live path's second list.
    stored = copy.deepcopy(original)
    await strategy(stored)
    assert _sent(stored) == _sent(messages)
    assert strategy.records_dropped == count, "decided once, then only put back"

    snapshot = first.to_dict()
    assert snapshot["version"] == 20
    legacy = copy.deepcopy(snapshot)
    del legacy["strategy"]["decisions"]["records"]["covered"]
    legacy["version"] = SNAPSHOT_VERSION_WITH_DROPPED_RECORDS
    older = _stack(budget, policy)
    older.restore(legacy)
    assert older.to_dict() == legacy
    assert len(snapshot["strategy"]["decisions"][DROPPED_RECORDS_KEY]) == count
    restored = _stack(budget, policy)
    restored.restore(copy.deepcopy(snapshot))
    rebuilt = copy.deepcopy(original)
    await restored.strategy(rebuilt)
    assert _sent(rebuilt) == _sent(messages)
    assert not lost & _sent_values(rebuilt)
    # What the dropped records covered stays out with them.
    included = {m.message_id for m in rebuilt if not m.additional_properties.get(EXCLUDED_KEY)}
    assert not included & {f"c{index}" for index in range(_RECORDS)}
    assert not included & {f"r{index}" for index in range(_RECORDS)}
    assert isinstance(restored.strategy, _Composed) and restored.strategy.records_dropped == 0


@pytest.mark.parametrize("policy", _POLICIES)
async def test_a_later_merge_does_not_bring_dropped_content_back(policy: _Policy) -> None:
    original = _recorded()
    budget = await _floor(original, policy) - 400
    strategy = _strategy(budget, policy, drop_records_over_budget=True)
    messages = copy.deepcopy(original)
    await strategy(messages)
    count = strategy.records_dropped
    lost = {value for index in range(count) for value in _values(index)}
    surviving = {value for index in range(count, _RECORDS) for value in _values(index)}

    # A narrower call, and a summarizer whose merges are now kept.
    summarizer = _Summarizer(merge=_complete)
    setattr(strategy.user_turns, "client", summarizer)
    narrow = {"instructions": "a" * 4 * (budget // 2)}
    assert await _fits(strategy, messages, **narrow)
    assert strategy.records_merged > 0, "the premise: records were merged after the drop"
    assert strategy.records_dropped == count
    assert _sent_values(messages) == surviving
    assert not any(value in body for value in lost for body in summarizer.merges)

    restored = _strategy(budget, policy, drop_records_over_budget=True)
    restored.restore_session_state(copy.deepcopy(strategy.session_state()))
    stored = copy.deepcopy(original)
    assert await _fits(restored, stored, **narrow)
    assert _sent(stored) == _sent(messages)


class _Gated(_Composed):
    """A host that lets only the passes it chooses drop records.

    Its state is private: a public attribute is a setting the configuration fingerprint reads.
    """

    _allowed = False

    def allow(self, allowed: bool) -> None:
        self._allowed = allowed

    def records_drop_allowed(self) -> bool:
        return self._allowed


def test_a_host_gating_drops_keeps_the_stock_phases_and_the_fingerprint() -> None:
    gated = _strategy(1_000, kind=_Gated, drop_records_over_budget=True)
    stock = _strategy(1_000, drop_records_over_budget=True)

    assert gated._stock_phases()
    assert gated.configuration_fingerprint() == stock.configuration_fingerprint()


@pytest.mark.parametrize("policy", _POLICIES)
async def test_a_declined_pass_drops_nothing_and_still_replays_earlier_drops(
    policy: _Policy,
) -> None:
    original = _recorded()
    budget = await _floor(original, policy) - 400
    strategy = _strategy(budget, policy, kind=_Gated, drop_records_over_budget=True)
    assert isinstance(strategy, _Gated)
    fingerprint = strategy.configuration_fingerprint()
    assert fingerprint

    declined = copy.deepcopy(original)
    with pytest.raises(CompactionBudgetExceeded):
        await strategy(declined)
    assert strategy.records_dropped == 0 and not _dropped(declined)

    strategy.allow(True)
    assert strategy.configuration_fingerprint() == fingerprint
    messages = copy.deepcopy(original)
    await strategy(messages)
    count = strategy.records_dropped
    assert count > 1

    strategy.allow(False)
    assert strategy.configuration_fingerprint() == fingerprint
    stored = copy.deepcopy(original)
    await strategy(stored)
    assert _sent(stored) == _sent(messages)
    assert strategy.records_dropped == count


def test_the_option_is_validated_and_binds_views_only_when_on() -> None:
    plain = _strategy(1_000)
    off = _strategy(1_000, drop_records_over_budget=False)
    on = _strategy(1_000, drop_records_over_budget=True)

    assert plain.configuration_fingerprint() == off.configuration_fingerprint()
    assert on.configuration_fingerprint() != plain.configuration_fingerprint()
    assert on.configuration_fingerprint() and on.drop_records_over_budget
    assert plain.session_state() == off.session_state() == on.session_state()
    with pytest.raises(ValueError, match="drop_records_over_budget"):
        _strategy(1_000, drop_records_over_budget=1)


def _written(text: str, lineage: str) -> Message:
    record = build_record_message(text)
    record.additional_properties[LINEAGE_KEY] = lineage
    return record


def test_a_drop_names_a_written_record_by_its_lineage_not_its_text_alone() -> None:
    text = "code=CODE-0007 " + _body(7)
    messages = [
        *_opening(),
        _written(text, "merge-a"),
        *_record_pair(1),
        _written(text, "merge-b"),
        Message(role="user", contents=["Now compare them."], message_id="last"),
    ]
    annotate_message_groups(messages)
    names = [identity for identity, _ in droppable_records(messages)]
    (older,) = [identity for identity in names if "merge-a" in identity]

    dropped = drop_records(messages, {older})

    assert dropped == [messages[2]]
    assert not messages[-2].additional_properties.get(EXCLUDED_KEY), "the newer, same text, stays"


def test_a_drop_put_back_leaves_a_record_whose_call_and_result_no_longer_leave_together() -> None:
    decided = _history(3)
    annotate_message_groups(decided)
    names = {
        identity for identity, group in droppable_records(decided) if group["start_index"] == 2
    }
    assert names, "the premise: the oldest record was droppable"

    # The stored list has something else between that record's call and its result.
    stored = _history(3)
    stored.insert(3, Message(role="user", contents=["Also this."], message_id="aside"))
    annotate_message_groups(stored)

    assert drop_records(stored, names) == []
    assert not any(m.additional_properties.get(EXCLUDED_KEY) for m in stored)


@pytest.mark.parametrize("policy", _POLICIES)
async def test_a_drop_put_back_leaves_a_record_pruning_has_moved_into_the_head(
    policy: _Policy,
) -> None:
    original = _history(_RECORDS)
    budget = await _floor(original, policy) - 400
    strategy = _strategy(budget, policy, head=3, drop_records_over_budget=True)
    await strategy(copy.deepcopy(original))
    assert strategy.records_dropped > 1, "the premise: the oldest middle records were dropped"

    # The host has since pruned the two oldest records, so record 2 is now in the head.
    pruned = [*_opening(), *copy.deepcopy(original)[2 + 2 * 2 :]]
    assert pruned[2].message_id == "rec2_call"
    await _fits(strategy, pruned)

    assert not any(m.message_id in {"rec2_call", "rec2_res"} for m in _dropped(pruned))


def test_a_drop_named_by_a_bare_call_id_does_not_take_a_later_call_reusing_it() -> None:
    def bare(messages: list[Message]) -> list[Message]:
        for message in messages:
            if str(message.message_id).startswith("rec"):
                message.message_id = None
        annotate_message_groups(messages)
        return messages

    decided = bare(_history(3))
    (name,) = [
        identity for identity, group in droppable_records(decided) if group["start_index"] == 2
    ]
    assert name.startswith("call:rec0"), "the premise: the record has only its call id"

    # Record 0 is gone, and the provider has reused its call id for another record.
    reused = _history(3)
    del reused[2:4]
    for message in reused[2:4]:
        for content in message.contents:
            content.call_id = "rec0"
    bare(reused)

    assert drop_records(reused, {name}) == []


def test_a_drop_put_back_leaves_a_record_round_that_has_gained_a_record() -> None:
    def bare(messages: list[Message]) -> list[Message]:
        for message in messages:
            if str(message.message_id).startswith("rec"):
                message.message_id = None
        annotate_message_groups(messages)
        return messages

    decided = bare(_history(3))
    names = {
        identity for identity, group in droppable_records(decided) if group["start_index"] == 2
    }
    assert names, "the premise: the oldest record round was droppable"

    # The stored round holds a second recall the model made alongside the first.
    stored = _history(3)
    added = _record_pair(9)
    stored[2].contents = [*stored[2].contents, *added[0].contents]
    stored.insert(4, added[1])
    bare(stored)
    (expanded,) = [group for _, group in droppable_records(stored) if group["start_index"] == 2]
    assert expanded["end_index"] == 4, "the premise: both recalls are one group"

    assert drop_records(stored, names) == []
    assert not any(m.additional_properties.get(EXCLUDED_KEY) for m in stored)


def test_a_drop_named_by_a_stand_in_call_id_does_not_take_another_record_reusing_it() -> None:
    def stand_in(text: str) -> Message:
        record = build_record_message(text)
        record.additional_properties[STANDS_IN_KEY] = "call:reused"
        return record

    def conversation(text: str) -> list[Message]:
        messages = [*_opening(), stand_in(text), *_record_pair(1), *_record_pair(2)]
        messages.append(Message(role="user", contents=["Now compare them."], message_id="last"))
        annotate_message_groups(messages)
        return messages

    decided = conversation("code=CODE-0007 " + _body(7))
    names = {
        identity for identity, group in droppable_records(decided) if group["start_index"] == 2
    }
    assert names, "the premise: the stand-in record was droppable"

    # That record is gone, and another one stands in for a call reusing the same id.
    stored = conversation("code=CODE-0008 " + _body(8))
    assert any(group["start_index"] == 2 for _, group in droppable_records(stored))

    assert drop_records(stored, names) == []


def test_a_dropped_record_covers_only_the_groups_in_front_of_it() -> None:
    def lookup(name: str, result: str) -> list[Message]:
        return [
            Message(
                role="assistant",
                contents=[
                    {"type": "function_call", "call_id": name, "name": "lookup", "arguments": "{}"}
                ],
                message_id=f"{name}_call",
            ),
            Message(
                role="tool",
                contents=[{"type": "function_result", "call_id": name, "result": result}],
                message_id=f"{name}_res",
            ),
        ]

    # The same values come back after the record that quoted them was dropped.
    messages = [*_opening(), *lookup("before", _body(0)), *_record_pair(0)]
    messages += [*lookup("after", _body(0)), *_record_pair(1)]
    annotate_message_groups(messages)
    drop_record_groups(messages, [{"start_index": 4, "end_index": 5}])
    tool_calls = [g for g in group_messages(messages) if g["kind"] == "tool_call"]
    groups = [g for g in tool_calls if g["start_index"] in (2, 6)]
    half = _strategy(100_000).tool_results

    verdicts = {
        int(v.group["start_index"]): v.gap
        for v in half.judge_record(messages, groups, "lookup returned nothing new.")
    }

    assert verdicts[2] is None, "what the dropped record covered stays covered"
    assert verdicts[6] is RecordGap.VALUES, "a later group's values are quoted nowhere"


def test_coverage_reads_each_record_once_however_drops_and_groups_interleave(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rounds = 12
    messages = _opening()
    for index in range(rounds):
        messages += [*_tool_group(index), *_record_pair(index)]
    annotate_message_groups(messages)
    records = active_record_groups(messages)
    drop_record_groups(messages, records[:-1])
    groups = [g for g in group_messages(messages) if g["kind"] == "tool_call"]
    record_text = sum(len(_body(index)) for index in range(rounds))
    read: list[int] = []

    def counting(text: str, *, fold_case: bool = True, **options: bool) -> list[str]:
        if not fold_case:
            read.append(len(text))
        return _record_tokens(text, fold_case=fold_case, **options)

    monkeypatch.setattr("maf_compaction._toolsummary._tokens", counting)
    verdicts = _strategy(100_000).tool_results.judge_record(
        messages, [g for g in groups if g not in records], "lookup returned nothing new."
    )

    assert len(verdicts) >= rounds, "the premise: every lookup between the drops is judged"
    assert sum(read) >= record_text, "the premise: the patched tokenizer read every record"
    # Each record is read once, not once per boundary a group sits at between the drops.
    assert sum(read) < 2 * record_text


class _Unwalkable(list[_RecordStanding]):
    def __iter__(self):  # type: ignore[override]
        raise AssertionError("a group was read by walking the dropped records")


def test_a_group_is_read_without_walking_the_dropped_records() -> None:
    def standing(index: int, text: str, accounts: dict[str, int]) -> _RecordStanding:
        return _RecordStanding(
            index, text, frozenset(_record_tokens(text, fold_case=False)), Counter(accounts)
        )

    kept = [standing(100, "kept KEEP-1", {"lookup": 1})]
    dropped = [
        standing(index, f"gone GONE-{index}", {"lookup": 1, f"tool_{index}": 1})
        for index in range(0, 40, 4)
    ]
    demand = Counter({"lookup": 6, **{f"tool_{index}": 1 for index in range(0, 40, 4)}})
    coverage = _RecordCoverage(kept, dropped, demand)
    object.__setattr__(coverage, "dropped", _Unwalkable(dropped))

    for end in range(-1, 41):
        group = {"end_index": end}
        behind = [record for record in dropped if record.index > end]
        values = frozenset({"KEEP-1", *(f"GONE-{index}" for index in range(0, 40, 4))})
        tokens = set(kept[0].tokens).union(*(record.tokens for record in behind))
        assert coverage.quoted(group, values) == values & tokens
        accounts = kept[0].accounts + sum((record.accounts for record in behind), Counter())
        names = list(demand)
        assert coverage.named(group, names) == {n for n in names if accounts[n] >= demand[n]}


@pytest.mark.parametrize("lost", ["function_call", "function_result"])
def test_a_dropped_reshaped_record_does_not_block_recovering_its_sources(lost: str) -> None:
    from test_record_budget import _strategy as _record_strategy
    from test_record_reasoning import _retain_later_reasoning

    from maf_compaction._toolsummary import _is_written_record, reshapeable_record_groups

    messages = _history(3)
    strategy = _record_strategy(_Summarizer(), budget=100_000, cap=None)
    first = reshapeable_record_groups(messages)[0]
    sources = {m.message_id for m in messages[first["start_index"] : first["end_index"] + 1]}
    assert strategy._reshape_records(messages)
    annotate_message_groups(messages)
    written = [
        (identity, group)
        for identity, group in droppable_records(messages)
        if any(map(_is_written_record, messages[group["start_index"] : group["end_index"] + 1]))
    ]
    identity, group = written[0]
    drop_record_groups(messages, [group])
    strategy._dropped_records[identity] = len(strategy._record_order)
    _retain_later_reasoning(messages)
    expected = _sent(messages)

    # Stored, one source of that record has lost its exclusion and the other has not.
    rebuilt = copy.deepcopy(messages)
    for message in rebuilt:
        if message.message_id in sources and any(c.type == lost for c in message.contents):
            message.additional_properties.pop(EXCLUDED_KEY, None)
    annotate_message_groups(rebuilt)
    cold = _record_strategy(_Summarizer(), budget=100_000, cap=None)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))

    assert cold._replay_record_edits(rebuilt)
    assert _sent(rebuilt) == expected, "the source is excluded again and the record stays dropped"


@pytest.mark.parametrize("policy", _POLICIES)
async def test_a_dropped_round_of_parallel_recalls_counts_each_record(
    policy: _Policy, caplog: pytest.LogCaptureFixture
) -> None:
    def parallel() -> list[Message]:
        messages = _history(_RECORDS)
        added = _record_pair(_RECORDS)
        messages[2].contents = [*messages[2].contents, *added[0].contents]
        messages.insert(4, added[1])
        return messages

    budget = await _floor(parallel(), policy) - 400
    messages = parallel()
    strategy = _strategy(budget, policy, drop_records_over_budget=True)

    with caplog.at_level(logging.INFO, logger="maf_compaction"):
        assert await strategy.compact_before(messages, options={})

    lost = [
        content
        for message in _dropped(messages)
        for content in message.contents
        if content.type == "function_result"
    ]
    assert {"rec0", f"rec{_RECORDS}"} <= {c.call_id for c in lost}, "the premise: the round went"
    assert strategy.records_dropped == len(lost)
    (line,) = [
        r.getMessage() for r in caplog.records if r.getMessage().startswith("Compaction pass")
    ]
    assert f"{RECORDS_DROPPED_EVENT}={len(lost)}" in line


def test_counting_the_records_of_a_batch_matches_recalls_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    messages = _history(_RECORDS)
    groups = [group for _, group in droppable_records(messages)]
    assert len(groups) > 1, "the premise: several records to count"
    built: list[int] = []

    def counted(*args: Any, **kwargs: Any) -> dict[int, str]:
        built.append(1)
        return _match_recalls(*args, **kwargs)

    monkeypatch.setattr("maf_compaction._toolsummary._recall_results", counted)

    assert records_in(messages, groups) == len(groups)
    assert len(built) == 1


@pytest.mark.parametrize("newest_accounts", [False, True])
def test_a_dropped_record_leaves_the_older_group_judged_as_if_it_stood(
    newest_accounts: bool,
) -> None:
    def lookup(name: str) -> list[Message]:
        return [
            Message(
                role="assistant",
                contents=[
                    {"type": "function_call", "call_id": name, "name": "lookup", "arguments": "{}"}
                ],
                message_id=f"{name}_call",
            ),
            Message(
                role="tool",
                contents=[
                    {
                        "type": "function_result",
                        "call_id": name,
                        "result": "The service answered normally and nothing looked unusual.",
                    }
                ],
                message_id=f"{name}_res",
            ),
        ]

    newest = "lookup: answered normally again." if newest_accounts else "Nothing else to add."

    def judged(*, drop: bool) -> dict[int, RecordGap | None]:
        # Prose results: only the count of accounts can cover them, against a later call.
        messages = [*_opening(), *lookup("before")]
        messages += _record_pair(0, body="lookup: the service answered normally.")
        messages += [*lookup("after"), *_record_pair(1, body=newest)]
        annotate_message_groups(messages)
        if drop:
            drop_record_groups(messages, [{"start_index": 4, "end_index": 5}])
        groups = [
            g
            for g in group_messages(messages)
            if g["kind"] == "tool_call" and g["start_index"] in (2, 6)
        ]
        return {
            int(v.group["start_index"]): v.gap
            for v in _strategy(100_000).tool_results.judge_record(messages, groups, "")
        }

    # A later call raises the count the older group needs whether or not its record stands.
    assert judged(drop=True)[2] == judged(drop=False)[2]


def _unlinked(text: str, message_id: str | None) -> Message:
    record = build_record_message(text)
    record.message_id = message_id
    return record


def test_a_drop_names_an_unlinked_written_record_by_its_durable_id_not_its_text() -> None:
    text = "code=CODE-0007 " + _body(7)

    def listed(record: Message) -> list[Message]:
        messages = [
            *_opening(),
            record,
            *_record_pair(1),
            Message(role="user", contents=["Now compare them."], message_id="last"),
        ]
        annotate_message_groups(messages)
        return messages

    decided = listed(_unlinked(text, "written-a"))
    (name,) = [
        identity for identity, group in droppable_records(decided) if group["start_index"] == 2
    ]

    # The decided record is pruned; another with the same text and no link stands in its place.
    stored = listed(_unlinked(text, "written-b"))

    assert drop_records(stored, {name}) == []
    assert not stored[2].additional_properties.get(EXCLUDED_KEY)


def test_an_unlinked_written_record_with_no_durable_id_is_not_dropped() -> None:
    messages = [
        *_opening(),
        _unlinked("code=CODE-0007 " + _body(7), None),
        *_record_pair(1),
        Message(role="user", contents=["Now compare them."], message_id="last"),
    ]
    annotate_message_groups(messages)

    assert all(group["start_index"] != 2 for _, group in droppable_records(messages))


def test_interleaved_drops_parse_each_record_once_and_keep_one_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def table(name: str) -> str:
        return f"| name | value |\n| --- | --- |\n| {name} | {name}-1 |"

    def standing(index: int, name: str) -> _RecordStanding:
        return _RecordStanding(index, table(name), frozenset(), Counter())

    drops = 30
    kept = [standing(1000, "kept")]
    dropped = [standing(10 * index, f"gone{index}") for index in range(drops)]
    every_row = {
        ("| name | value |", f"| {n} | {n}-1 |")
        for n in ["kept"] + [f"gone{i}" for i in range(drops)]
    }
    parsed: list[str] = []
    parse = _table_rows

    def counting(text: str) -> dict[int, tuple[str, str]]:
        parsed.append(text)
        return parse(text)

    monkeypatch.setattr("maf_compaction._toolsummary._table_rows", counting)
    coverage = _RecordCoverage(kept, dropped, Counter())

    # An oversized group at every boundary between the drops.
    for end in range(-5, 10 * drops, 10):
        group = {"end_index": end}
        read = sorted([*kept, *(r for r in dropped if r.index > end)], key=lambda r: r.index)
        expected = {row for record in read for row in parse(record.text).values()}
        assert coverage.quoted_rows(group, every_row) == expected
        assert coverage.text(group) == "\n".join(record.text for record in read)
        assert len(coverage.read_text) == 1

    assert len(parsed) == drops + 1, "each record's table is parsed once, not once per boundary"
