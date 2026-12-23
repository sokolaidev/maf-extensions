"""Which records an over-budget drop takes first.

Age alone would take a record the conversation still quotes before an unused one beside it.
The drop takes the older half of the droppable records before the newer half, and within a
half the record whose values later messages quote least. These tests read that order, what the
pass reports about it, and that a stored drop is put back whatever the order was.
"""

from __future__ import annotations

import copy
import logging

import pytest
from agent_framework import Message
from agent_framework._compaction import (
    annotate_message_groups,
    annotate_token_counts,
    included_token_count,
    set_excluded,
)
from test_over_budget_last_resort import (
    _POLICIES,
    _RECORDS,
    _dropped,
    _fits,
    _floor,
    _opening,
    _Policy,
    _recorded,
    _strategy,
)
from test_record_budget import (
    TOKENIZER,
    _body,
    _record_pair,
    _sent,
    _sent_values,
    _tool_group,
    _values,
)

from maf_compaction._composed import RECORDS_DROPPED_AHEAD_EVENT, RECORDS_DROPPED_EVENT
from maf_compaction._toolsummary import droppable_records, record_drop_order

pytestmark = pytest.mark.anyio


def _code(index: int) -> str:
    return f"CODE-{index:04d}"


def _quoting(*indexes: int, at: int | None = None) -> list[Message]:
    """The recorded conversation with a message that quotes those records' codes."""
    messages = _recorded()
    quote = Message(
        role="assistant",
        contents=["Still using " + " and ".join(_code(index) for index in indexes) + "."],
        message_id="quote",
    )
    messages.insert(len(messages) - 1 if at is None else at, quote)
    return messages


def _order(messages: list[Message]) -> list[int]:
    """The records in the order a drop would take them, by their number."""
    annotate_message_groups(messages)
    annotate_token_counts(messages, tokenizer=TOKENIZER)
    candidates = droppable_records(messages)
    positions = {id(group): at for at, (_, group) in enumerate(candidates)}
    return [positions[id(group)] for _, group in record_drop_order(messages, candidates)]


def test_records_nothing_quotes_go_oldest_first() -> None:
    assert _order(_recorded()) == list(range(_RECORDS - 1))


def test_a_quoted_record_goes_last_in_its_half_and_before_the_newer_half() -> None:
    order = _order(_quoting(0, 4))
    half = order.index(0) + 1

    # Record 0 is the last of the older half; the newer half follows, its quoted record last.
    assert order[:half] == [*range(1, half), 0]
    assert order[half:] == [index for index in range(half, _RECORDS - 1) if index != 4] + [4]
    assert 1 < half < _RECORDS - 1, "the premise: both halves hold several records"


def test_the_halves_are_split_by_tokens_and_not_by_the_number_of_records() -> None:
    """One record as large as the rest together is the whole older half."""
    messages = _opening()
    for index in range(_RECORDS):
        messages += _tool_group(index)
        body = f"code={_code(index)} " + _body(index)
        messages += _record_pair(index, body=body * (12 if index == 0 else 1))
    messages.append(
        Message(role="assistant", contents=[f"Still using {_code(1)}."], message_id="quote")
    )
    messages.append(Message(role="user", contents=["Now compare them."], message_id="last"))
    annotate_message_groups(messages)
    annotate_token_counts(messages, tokenizer=TOKENIZER)
    sizes = [
        included_token_count(messages[group["start_index"] : group["end_index"] + 1])
        for _, group in droppable_records(messages)
    ]
    assert len(sizes) == _RECORDS - 1 and sizes[0] > sum(sizes[1:]), "the premise"

    # By tokens the older half is record 0 alone, so the quoted record 1 is in the newer half
    # and goes last of all. By count it would be in the older half and go third.
    assert _order(messages) == [0, 2, 3, 4, 5, 6, 1]


def test_the_record_quoted_more_outlasts_the_one_quoted_less() -> None:
    messages = _recorded()
    more = " ".join(_values(1))
    messages.insert(
        len(messages) - 1,
        Message(role="assistant", contents=[f"Using {_code(0)} and {more}."], message_id="quote"),
    )

    order = _order(messages)

    assert order.index(0) < order.index(1), "one value quoted against several"
    assert order[0] == 2


def test_only_what_follows_a_record_counts() -> None:
    before = _quoting(0, at=2)

    assert _order(before) == list(range(_RECORDS - 1))


def test_an_excluded_message_quotes_nothing() -> None:
    messages = _quoting(0)
    set_excluded(next(m for m in messages if m.message_id == "quote"), excluded=True)

    assert _order(messages) == list(range(_RECORDS - 1))


@pytest.mark.parametrize("policy", _POLICIES)
async def test_a_drop_keeps_the_quoted_record_and_says_how_many_it_took_ahead(
    policy: _Policy, caplog: pytest.LogCaptureFixture
) -> None:
    budget = await _floor(_recorded(), policy) - 400
    plain = _recorded()
    oldest_first = _strategy(budget, policy, drop_records_over_budget=True)
    assert await oldest_first.compact_before(plain, options={})
    count = oldest_first.records_dropped
    assert count > 1 and not set(_values(0)) & _sent_values(plain), "the premise: record 0 went"
    original = _quoting(0)
    messages = copy.deepcopy(original)
    strategy = _strategy(budget, policy, drop_records_over_budget=True)
    caplog.clear()

    with caplog.at_level(logging.INFO, logger="maf_compaction"):
        assert await strategy.compact_before(messages, options={})

    assert set(_values(0)) <= _sent_values(messages), "the quoted record is still sent"
    assert not set(_values(1)) & _sent_values(messages), "the unused one beside it went"
    dropped = strategy.records_dropped
    assert dropped >= count
    (line,) = [
        r.getMessage()
        for r in caplog.records
        if r.getMessage().startswith("Compaction pass") and RECORDS_DROPPED_EVENT in r.getMessage()
    ]
    assert f"{RECORDS_DROPPED_EVENT}={dropped}" in line
    # Every one of them went while record 0, older than all of them, was kept.
    assert f"{RECORDS_DROPPED_AHEAD_EVENT}={dropped}" in line
    (warning,) = [r for r in caplog.records if "dropped its oldest records" in r.getMessage()]
    assert f"{dropped} taken ahead of an older record" in warning.getMessage()

    # The drop is kept by name, so stored originals lose the same records after a restore.
    restored = _strategy(budget, policy, drop_records_over_budget=True)
    restored.restore_session_state(copy.deepcopy(strategy.session_state()))
    stored = copy.deepcopy(original)
    assert await _fits(restored, stored)
    assert _dropped(stored) and _sent(stored) == _sent(messages)


@pytest.mark.parametrize("policy", _POLICIES)
async def test_a_drop_in_age_order_takes_none_ahead(
    policy: _Policy, caplog: pytest.LogCaptureFixture
) -> None:
    budget = await _floor(_recorded(), policy) - 400
    messages = _recorded()
    strategy = _strategy(budget, policy, drop_records_over_budget=True)

    with caplog.at_level(logging.INFO, logger="maf_compaction"):
        assert await strategy.compact_before(messages, options={})

    (line,) = [
        r.getMessage() for r in caplog.records if r.getMessage().startswith("Compaction pass")
    ]
    assert RECORDS_DROPPED_AHEAD_EVENT not in line
    (warning,) = [r for r in caplog.records if "dropped its oldest records" in r.getMessage()]
    assert "0 taken ahead of an older record" in warning.getMessage()
