"""The mark an over-budget step works down to once it has to edit.

A step that stops as soon as the prompt fits leaves it at the edge of its budget, so the next
few tool rounds put it over again and every crossing edits the prompt. With a lower mark the
refetch notices and the record drop of one crossing go on to it. These tests read where each
step stops, that neither starts for room alone, and what comes back afterwards.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest
from agent_framework import Message
from test_over_budget_last_resort import (
    _POLICIES,
    _SEARCHES,
    NOTICE,
    _dropped,
    _fits,
    _floor,
    _noticed,
    _Policy,
    _recorded,
    _refetching,
    _searches,
    _strategy,
    _tokens,
)
from test_record_budget import _sent, _size
from test_restored_records import _TRIGGER, _answer, _batch, _budget
from test_restored_records import _strategy as _restoring
from test_superseded import _exchange, _result_of

from maf_compaction import CompactionBudgetExceeded

pytestmark = pytest.mark.anyio

_MARK = 0.8
#: Below the record trigger of :mod:`test_restored_records`, so the mark is what bounds a return.
_LOW_MARK = 0.7


def _growth(name: str, words: int) -> list[Message]:
    return [
        Message(role="assistant", contents=["step " * words], message_id=f"{name}-a"),
        Message(role="user", contents=["Go on."], message_id=f"{name}-u"),
    ]


@pytest.mark.parametrize("policy", _POLICIES)
async def test_a_forced_drop_goes_on_to_the_mark(policy: _Policy) -> None:
    budget = await _floor(_recorded(), policy) - 400
    mark = int(budget * _MARK)
    edge = _recorded()
    stops_at_budget = _strategy(budget, policy, drop_records_over_budget=True)
    assert await stops_at_budget.compact_before(edge, options={})
    messages = _recorded()
    strategy = _strategy(
        budget, policy, drop_records_over_budget=True, over_budget_target_fraction=_MARK
    )

    assert await strategy.compact_before(messages, options={})

    dropped = _dropped(messages)
    assert strategy.records_dropped > stops_at_budget.records_dropped
    # Down to the mark and no further: with the last dropped record back it would be above it.
    size = _size(messages)
    assert size <= mark < size + _tokens(dropped[-1])

    # The room is what the mark bought: growth that puts the other prompt over leaves this one.
    grown = _growth("next", (budget - _size(edge)) // 2 + 40)
    edge += copy.deepcopy(grown)
    messages += grown
    count = strategy.records_dropped
    assert _size(edge) > budget >= _size(messages), "the premise: only the edge is over again"
    assert await stops_at_budget.compact_before(edge, options={})
    assert not await strategy.compact_before(messages, options={})
    assert strategy.records_dropped == count and _dropped(messages) == dropped


@pytest.mark.parametrize("policy", _POLICIES)
async def test_a_prompt_within_its_budget_drops_nothing_for_the_mark(policy: _Policy) -> None:
    conversation = _recorded()
    floor = await _floor(conversation, policy)
    budget = floor + 50
    assert floor > int(budget * _MARK), "the premise: within the budget and above the mark"
    strategy = _strategy(
        budget, policy, drop_records_over_budget=True, over_budget_target_fraction=_MARK
    )

    await strategy.compact_before(conversation, options={})

    assert strategy.records_dropped == 0 and not _dropped(conversation)


async def test_forced_notices_go_on_to_the_mark() -> None:
    original = _searches()
    noticed = copy.deepcopy(original)
    for name in ("s0", "s1", "s2", "s3"):
        _result_of(noticed, name).result = NOTICE
    budget = _size(noticed)
    at_budget = copy.deepcopy(original)
    assert await _fits(_refetching(budget, "shed"), at_budget)
    assert _noticed(at_budget) == ["s0", "s1", "s2"], "the premise: it stops once it fits"
    messages = copy.deepcopy(original)

    assert await _fits(_refetching(budget, "shed", over_budget_target_fraction=0.5), messages)

    assert _noticed(messages) == ["s0", "s1", "s2", "s3"]


def _recorded_then_searched() -> list[Message]:
    """Covered tool groups with their records, then search rounds a notice may stand in for."""
    messages = _recorded()[:-1]
    for index in range(_SEARCHES):
        messages += _exchange(f"s{index}", "search", {"query": index}, f"hit {index} " * 120)
    messages.append(Message(role="user", contents=["Now compare them."], message_id="last"))
    return messages


async def _left(conversation: list[Message], *, notices: bool = True) -> int:
    """What a pass leaves once it is refused at a budget of one token."""
    strategy = _refetching(1, "raise") if notices else _strategy(1, "raise", tail=3)
    with pytest.raises(CompactionBudgetExceeded) as refused:
        await strategy.compact_before(copy.deepcopy(conversation), options={})
    return refused.value.tokens


async def test_a_drop_goes_on_to_the_mark_after_the_notices_fit_the_budget() -> None:
    """The notices alone bring the prompt under the budget but not to the mark; the step started
    over the budget, so the drop takes it the rest of the way (sokolaidev/maf-extensions#3675)."""
    conversation = _recorded_then_searched()
    noticed = await _left(conversation)
    budget = noticed + 1
    mark = int(budget * _MARK)
    assert budget < await _left(conversation, notices=False), "the premise: over at first"
    assert mark < noticed, "the premise: the notices leave it above the mark"
    messages = copy.deepcopy(conversation)
    strategy = _refetching(
        budget, "raise", drop_records_over_budget=True, over_budget_target_fraction=_MARK
    )

    assert await strategy.compact_before(messages, options={})

    assert _noticed(messages), "the notices ran first"
    assert strategy.records_dropped > 0
    assert _size(messages) <= mark


async def test_a_drop_goes_on_to_the_mark_after_the_record_band_notices_fit_the_budget() -> None:
    """The prompt enters over the budget and the record band's notices, written before the last
    resorts run, bring it just under: the drop still takes it on to the mark."""
    conversation = _recorded_then_searched()
    edge = copy.deepcopy(conversation)
    await _refetching(_size(conversation) - 1, "raise").compact_before(edge, options={})
    budget = _size(edge) + 1
    mark = int(budget * _MARK)
    at_budget = copy.deepcopy(conversation)
    stops_at_budget = _refetching(budget, "raise", drop_records_over_budget=True)
    assert await stops_at_budget.compact_before(at_budget, options={})
    assert _noticed(at_budget) and stops_at_budget.records_dropped == 0, "the premise"
    assert _size(at_budget) > mark, "the premise: the notices leave it above the mark"
    messages = copy.deepcopy(conversation)
    strategy = _refetching(
        budget, "raise", drop_records_over_budget=True, over_budget_target_fraction=_MARK
    )

    assert await strategy.compact_before(messages, options={})

    assert _noticed(messages) == _noticed(at_budget)
    assert strategy.records_dropped > 0
    assert _size(messages) <= mark


async def test_at_the_budget_itself_nothing_is_dropped_once_the_notices_fit() -> None:
    conversation = _recorded_then_searched()
    budget = await _left(conversation) + 1
    messages = copy.deepcopy(conversation)
    strategy = _refetching(budget, "raise", drop_records_over_budget=True)

    assert await strategy.compact_before(messages, options={})

    assert strategy.records_dropped == 0 and not _dropped(messages)


@pytest.mark.parametrize("policy", _POLICIES)
async def test_a_drop_to_the_mark_is_put_back_on_stored_originals(policy: _Policy) -> None:
    budget = await _floor(_recorded(), policy) - 400
    options: dict[str, Any] = {
        "drop_records_over_budget": True,
        "over_budget_target_fraction": _MARK,
    }
    messages = _recorded()
    strategy = _strategy(budget, policy, **options)
    assert await strategy.compact_before(messages, options={})

    restored = _strategy(budget, policy, **options)
    restored.restore_session_state(copy.deepcopy(strategy.session_state()))
    stored = _recorded()
    assert await _fits(restored, stored)

    assert _dropped(messages) and _sent(stored) == _sent(messages)


@pytest.mark.parametrize("policy", _POLICIES)
async def test_dropped_records_return_only_up_to_the_mark(policy: _Policy) -> None:
    budget = await _budget(policy)
    strategy = _restoring(budget, policy, over_budget_target_fraction=_LOW_MARK)
    messages = [*_recorded(), *_batch()]
    assert await strategy.compact_before(messages, options={})
    assert strategy.records_dropped > 1, "the premise: an unread batch cost older records"
    # Below the mark the prompt is under the record trigger too; it has to grow past that
    # for the batch to become a notice, the edit a return waits for.
    trigger = int(budget * _TRIGGER)
    messages.append(_answer())
    words = next(
        words
        for words in range(20, 4_000, 20)
        if _size([*messages, *_growth("more", words)]) > trigger
    )
    messages += _growth("more", words)
    assert trigger < _size(messages) <= budget, "the premise: past the trigger, within the budget"

    assert await strategy.compact_before(messages, options={})

    assert _result_of(messages, "s0").result == NOTICE
    assert 0 < strategy.records_restored < strategy.records_dropped
    assert _size(messages) <= int(budget * _LOW_MARK)
    assert not await strategy.compact_before(messages, options={}), "the next pass edits nothing"


def test_the_mark_is_validated_and_binds_views_only_when_lowered() -> None:
    plain = _strategy(1_000)
    off = _strategy(1_000, over_budget_target_fraction=1.0)
    lowered = _strategy(1_000, over_budget_target_fraction=0.9)

    assert plain.over_budget_target_fraction == off.over_budget_target_fraction == 1.0
    assert plain.configuration_fingerprint() == off.configuration_fingerprint()
    assert lowered.configuration_fingerprint() != plain.configuration_fingerprint()
    assert lowered.configuration_fingerprint() and lowered.over_budget_target_fraction == 0.9
    for bad in (0.0, 1.01, -0.5, True):
        with pytest.raises(ValueError, match="over_budget_target_fraction"):
            _strategy(1_000, over_budget_target_fraction=bad)
