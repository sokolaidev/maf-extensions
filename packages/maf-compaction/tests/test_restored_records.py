"""Records dropped over budget are sent again once an edited prompt has room for them."""

from __future__ import annotations

import copy
import json
import logging
from typing import Any

import pytest
from agent_framework import Message
from agent_framework._compaction import EXCLUDED_KEY, set_excluded
from agent_framework.exceptions import ChatClientException
from test_over_budget_last_resort import (
    _POLICIES,
    NOTICE,
    _complete,
    _Composed,
    _dropped,
    _fits,
    _floor,
    _lossy,
    _opening,
    _Policy,
    _recorded,
)
from test_pending_record_relief import _middleware
from test_record_budget import (
    TOKENIZER,
    _body,
    _record_pair,
    _sent,
    _sent_values,
    _size,
    _Summarizer,
    _tool_group,
    _values,
)
from test_superseded import _exchange, _reasoning, _result_of
from test_toolsummary import _TABLE_HEADER, _quota_rows

from maf_compaction import CompactionBudgetExceeded, CompactionStack, RecallGate, ResourceTool
from maf_compaction._composed import (
    DROPPED_RECORDS_KEY,
    RECORDS_RESTORED_EVENT,
    RESTORED_RECORDS_KEY,
)
from maf_compaction._preserve import PRESERVE_REASON_KEY, is_preserved, set_preserved
from maf_compaction._session import SNAPSHOT_VERSION
from maf_compaction._toolsummary import (
    ToolResultAnchoredSummarizationCompactionStrategy,
    dropped_record_groups,
)
from maf_compaction._usersummary import (
    SUMMARY_MODE_BOUNDARY,
    UserTurnAnchoredSummarizationCompactionStrategy,
)

pytestmark = pytest.mark.anyio

_RECORDS = 8
_EVERY_VALUE = {value for index in range(_RECORDS) for value in _values(index)}
_TRIGGER = 0.9
#: A call narrow enough that a merge is needed, and too narrow for dropped records beside it.
_MERGE_WIDTH = 0.8


def _strategy(
    budget: int,
    policy: _Policy,
    *,
    head: int = 1,
    trigger: float = _TRIGGER,
    host_strategies: dict[str, Any] | None = None,
    over_budget_target_fraction: float = 1.0,
    drop_records: bool = True,
    resource_tools: tuple[ResourceTool, ...] = (),
) -> _Composed:
    return _Composed(
        tokenizer=TOKENIZER,
        tool_results=ToolResultAnchoredSummarizationCompactionStrategy(
            max_input_tokens=budget,
            tokenizer=TOKENIZER,
            keep_head_groups=head,
            keep_tail_groups=1,
            trigger_fraction=trigger,
            fallback_fraction=0.99,
        ),
        user_turns=UserTurnAnchoredSummarizationCompactionStrategy(
            max_input_tokens=budget,
            tokenizer=TOKENIZER,
            client=_Summarizer(merge=_lossy),
            trigger_fraction=trigger,
            summary_mode=SUMMARY_MODE_BOUNDARY,
            remembered_requests=2,
        ),
        overflow_policy=policy,
        harder_attempts=0,
        refetchable_tools={"search": NOTICE},
        resource_tools=resource_tools,
        drop_records_over_budget=drop_records,
        host_strategies=host_strategies,
        over_budget_target_fraction=over_budget_target_fraction,
    )


def _stack(budget: int, policy: _Policy, **options: Any) -> CompactionStack:
    middleware = _middleware()
    gate = RecallGate()
    middleware.arm, middleware.disarm = gate.arm, gate.disarm
    return CompactionStack(_strategy(budget, policy, **options), gate, middleware)


def _batch(name: str = "s0", *, words: int = 1400) -> list[Message]:
    return _exchange(name, "search", {"query": name}, "hit " * words)


def _answer(name: str = "answer") -> Message:
    return Message(role="assistant", contents=["Noted."], message_id=name)


async def _budget(policy: _Policy) -> int:
    """Room for every record under the trigger, and not for them beside an unread batch."""
    return int(await _floor(_recorded(), policy) / _TRIGGER) + 300


async def _overrun(
    policy: _Policy, **options: Any
) -> tuple[CompactionStack, _Composed, list[Message], int]:
    budget = await _budget(policy)
    stack = _stack(budget, policy, **options)
    strategy = stack.strategy
    assert isinstance(strategy, _Composed)
    messages = [*_recorded(), *_batch()]
    assert await strategy.compact_before(messages, options={})
    assert strategy.records_dropped > 1, "the premise: an unread batch cost older records"
    assert _result_of(messages, "s0").result != NOTICE
    return stack, strategy, messages, budget


@pytest.mark.parametrize("policy", _POLICIES)
async def test_records_dropped_for_an_unread_batch_return_when_it_becomes_a_notice(
    policy: _Policy, caplog: pytest.LogCaptureFixture
) -> None:
    stack, strategy, messages, budget = await _overrun(policy)
    count = strategy.records_dropped
    messages.append(_answer())

    with caplog.at_level(logging.INFO, logger="maf_compaction"):
        assert await strategy.compact_before(messages, options={})

    assert _result_of(messages, "s0").result == NOTICE
    assert _sent_values(messages) == _EVERY_VALUE and not _dropped(messages)
    assert (strategy.records_dropped, strategy.records_restored) == (count, count)
    assert _size(messages) <= int(budget * _TRIGGER)
    (line,) = [
        r.getMessage() for r in caplog.records if r.getMessage().startswith("Compaction pass")
    ]
    assert f"{RECORDS_RESTORED_EVENT}={count}" in line

    # Nothing was merged in between: the return is kept to put back a list carrying the drop.
    decisions = strategy.decision_state().to_dict()
    assert DROPPED_RECORDS_KEY not in decisions
    assert len(decisions[RESTORED_RECORDS_KEY]) == count

    assert not await strategy.compact_before(messages, options={}), "the next pass edits nothing"
    restored = _stack(budget, policy)
    restored.restore(json.loads(json.dumps(stack.to_dict())))
    stored = [*_recorded(), *_batch(), _answer()]
    assert isinstance(restored.strategy, _Composed)
    assert await _fits(restored.strategy, stored)
    assert _sent(stored) == _sent(messages)


async def test_a_prompt_with_no_other_edit_is_left_as_the_cache_holds_it() -> None:
    budget = await _budget("shed")
    strategy = _strategy(budget * 3, "shed")
    messages = [*_recorded(), *_batch()]
    narrow = {"instructions": "a" * 4 * budget * 2}
    assert await strategy.compact_before(messages, options=narrow)
    assert strategy.records_dropped > 1, "the premise: a narrower call cost older records"
    before = _sent(messages)

    # The next call has the room, and nothing else to change.
    assert not await strategy.compact_before(messages, options={})

    assert strategy.records_restored == 0 and _sent(messages) == before


async def test_only_what_stays_within_the_trigger_returns_newest_first() -> None:
    _, strategy, messages, budget = await _overrun("shed")
    count = strategy.records_dropped
    # The next turn takes part of the room the notice frees.
    messages += [_answer(), Message("user", ["word " * 450], message_id="more")]

    assert await strategy.compact_before(messages, options={})

    assert 0 < strategy.records_restored < count, "the premise: room for some of them"
    assert _size(messages) <= int(budget * _TRIGGER)
    out = count - strategy.records_restored
    assert _sent_values(messages) == {
        value for index in range(out, _RECORDS) for value in _values(index)
    }
    assert len(strategy.decision_state().dropped_records) == out


@pytest.mark.parametrize("policy", _POLICIES)
@pytest.mark.parametrize("head", [1, 4])
async def test_a_merge_made_while_records_were_out_replays_without_them(
    policy: _Policy, head: int
) -> None:
    """With a record in the head, the merge spans the place the dropped records return to."""
    stack, strategy, messages, budget = await _overrun(policy, head=head)
    # A narrower call, and a summarizer whose merges are kept: the merge makes the room.
    setattr(strategy.user_turns, "client", _Summarizer(merge=_complete))
    messages.append(_answer())
    narrow = {"instructions": "a" * 4 * int(budget * 0.65)}
    assert await _fits(strategy, messages, **narrow)
    assert strategy.records_merged > 0, "the premise: survivors were merged after the drop"
    assert strategy.records_restored > 0
    returned = _sent_values(messages)

    snapshot = json.loads(json.dumps(stack.to_dict()))
    assert snapshot["version"] == SNAPSHOT_VERSION
    assert len(snapshot["strategy"]["decisions"][RESTORED_RECORDS_KEY]) == strategy.records_restored
    legacy = copy.deepcopy(snapshot)
    del legacy["strategy"]["decisions"]["records"]["covered"]
    del legacy["strategy"]["decisions"]["coverage_origins"]
    legacy["version"] = 19
    older = _stack(budget, policy, head=head)
    older.restore(legacy)
    assert older.to_dict() == legacy

    live = _sent(messages)
    assert not await strategy.compact_before(messages, options=narrow), "out and back is no edit"
    assert _sent(messages) == live

    restored = _stack(budget, policy, head=head)
    restored.restore(snapshot)
    stored = [*_recorded(), *_batch(), _answer()]
    assert isinstance(restored.strategy, _Composed)
    assert await _fits(restored.strategy, stored, **narrow)
    assert _sent_values(stored) == returned
    assert _sent(stored) == live
    assert restored.strategy.records_restored == 0, "decided once, then only replayed"


async def test_a_returned_record_can_be_dropped_and_return_again() -> None:
    _, strategy, messages, _ = await _overrun("shed")
    first = strategy.records_dropped
    messages.append(_answer())
    assert await strategy.compact_before(messages, options={})
    messages += _batch("s1")
    assert await strategy.compact_before(messages, options={})
    assert strategy.records_dropped > first and _dropped(messages)

    messages.append(_answer("again"))
    assert await strategy.compact_before(messages, options={})

    assert strategy.records_restored == strategy.records_dropped
    assert _sent_values(messages) == _EVERY_VALUE


async def test_under_raise_nothing_returns_in_front_of_retained_reasoning() -> None:
    _, strategy, messages, _ = await _overrun("raise")
    messages[-2:-2] = [_reasoning("think"), _answer("thought")]
    messages.append(_answer())

    await _fits(strategy, messages)

    assert _result_of(messages, "s0").result == NOTICE, "the premise: the notice made room"
    assert strategy.records_restored == 0 and _dropped(messages)


async def test_a_record_that_shares_its_name_does_not_return() -> None:
    _, _, messages, _ = await _overrun("shed")
    (identity, group), *_ = dropped_record_groups(messages)
    twin = copy.deepcopy(messages[group["start_index"] : group["end_index"] + 1])
    for message in twin:
        message.additional_properties[EXCLUDED_KEY] = False

    assert identity not in dict(dropped_record_groups([*messages, *twin]))


@pytest.mark.parametrize("policy", _POLICIES)
@pytest.mark.parametrize("head", [1, 4])
@pytest.mark.parametrize("reasoning", [False, True])
async def test_dropped_records_come_back_and_are_merged_as_the_summarizer_recovers(
    policy: _Policy, head: int, reasoning: bool
) -> None:
    """More was dropped than fits as it was: the ordinary chain merges what returned first."""
    records = 16
    original = _recorded(records)
    budget = await _floor(original, policy) // 2
    stack = _stack(budget, policy, head=head)
    strategy = stack.strategy
    assert isinstance(strategy, _Composed)
    messages = copy.deepcopy(original)
    assert await _fits(strategy, messages)
    count = strategy.records_dropped
    assert count > records // 3, "the premise: failing merges cost records"

    setattr(strategy.user_turns, "client", _Summarizer(merge=_complete))
    for turn in range(12):
        added = [*_batch(f"t{turn}", words=900), _answer(f"noted-{turn}")]
        if reasoning and turn % 3 == 0:
            added.insert(0, _reasoning(f"think-{turn}"))
        original += copy.deepcopy(added)
        messages += added
        # Under "raise" nothing in front of retained reasoning can go, so a turn can be refused.
        fits = await _fits(strategy, messages)
        assert fits or (reasoning and policy == "raise")

        cold = _stack(budget, policy, head=head)
        cold.restore(json.loads(json.dumps(stack.to_dict())))
        stored = copy.deepcopy(original)
        assert isinstance(cold.strategy, _Composed)
        assert await _fits(cold.strategy, stored) is fits
        assert _sent(stored) == _sent(messages), f"turn {turn}"
        assert cold.strategy.records_restored == cold.strategy.records_dropped == 0

    if reasoning and policy == "raise":
        return
    out = len(strategy.decision_state().dropped_records)
    assert strategy.records_merged > 0 and out <= count // 2
    oldest = 1 if head > 1 else 0
    missing = {v for i in range(oldest, oldest + out) for v in _values(i)}
    assert _sent_values(messages) == {v for i in range(records) for v in _values(i)} - missing


async def test_a_record_the_host_excluded_while_it_was_out_does_not_return() -> None:
    hidden: set[str] = set()

    async def hide(messages: list[Message]) -> bool:
        changed = False
        for message in messages:
            if message.message_id in hidden:
                changed = set_excluded(message, excluded=True, reason="host") or changed
        return changed

    _, strategy, messages, _ = await _overrun("shed", host_strategies={"hide": hide})
    hidden.update(str(message.message_id) for message in _dropped(messages))
    messages.append(_answer())

    assert await strategy.compact_before(messages, options={})

    assert _result_of(messages, "s0").result == NOTICE, "the premise: the notice made room"
    assert strategy.records_restored == 0
    sent = {m.message_id for m in messages if not m.additional_properties.get(EXCLUDED_KEY)}
    assert not sent & hidden


async def test_replaying_notices_is_not_an_edit_a_record_returns_on() -> None:
    """A rebuild over stored originals replays them, which a live list never does."""
    budget = await _budget("shed")
    stack = _stack(budget * 3, "shed")
    strategy = stack.strategy
    assert isinstance(strategy, _Composed)
    narrow = {"instructions": "a" * 4 * budget * 2}
    messages = [*_recorded(), *_batch()]
    assert await strategy.compact_before(messages, options=narrow)
    assert strategy.records_dropped > 1, "the premise: the unread batch cost records"
    # Read, the batch becomes a notice on a call still too narrow for the records.
    messages.append(_answer())
    narrower = {"instructions": "a" * 4 * int(budget * 2.4)}
    await strategy.compact_before(messages, options=narrower)
    assert _result_of(messages, "s0").result == NOTICE, "the premise: the notice was decided"
    assert strategy.records_restored == 0 and _dropped(messages)
    snapshot = json.loads(json.dumps(stack.to_dict()))

    # The next call has room, and nothing new to decide.
    live = copy.deepcopy(messages)
    await strategy.compact_before(live, options={})
    cold = _stack(budget * 3, "shed")
    cold.restore(snapshot)
    stored = [*_recorded(), *_batch(), _answer()]
    assert isinstance(cold.strategy, _Composed)
    await cold.strategy.compact_before(stored, options={})

    assert strategy.records_restored == cold.strategy.records_restored == 0
    assert (
        strategy.decision_state().dropped_records == cold.strategy.decision_state().dropped_records
    )
    assert _sent(stored) == _sent(live)


@pytest.mark.parametrize("resource", [False, True], ids=["refetch", "repeated-result"])
@pytest.mark.parametrize("earlier", [False, True])
async def test_direct_call_replays_coverage_over_unshortened_results(
    resource: bool, earlier: bool
) -> None:
    tools = (ResourceTool("read", repeated_results=True, repeated_result_min_chars=1),)
    prefix = (
        [*_exchange("s0", "read", {}, "hit " * 120), *_exchange("s1", "read", {}, "hit " * 120)]
        if resource
        else _batch(words=120)
    )
    original = _recorded(2)
    original[2:2] = prefix
    live = copy.deepcopy(original)
    budget = _size(copy.deepcopy(original))
    stack = _stack(budget, "shed", trigger=0.1, resource_tools=tools)
    assert isinstance(stack.strategy, _Composed)
    if earlier:
        split = 2 + len(prefix) + 2
        first = live[:split]
        await stack.strategy(first)
        assert _result_of(first, "s0").result != _result_of(original, "s0").result
        assert not stack.strategy.tool_results.decision_state().covered
        live = copy.deepcopy(first) + live[split:]
    await stack.strategy(live)
    assert _result_of(live, "s0").result != _result_of(original, "s0").result
    assert stack.strategy.tool_results.decision_state().covered

    snapshot = json.loads(json.dumps(stack.to_dict()))
    changed = copy.deepcopy(original)
    _result_of(changed, "s0").result = "different result"
    other = _stack(2 * budget, "shed", resource_tools=tools)
    other.restore(snapshot)
    assert isinstance(other.strategy, _Composed)
    await other.strategy(changed)
    assert not changed[2 + len(prefix)].additional_properties.get(EXCLUDED_KEY)

    cold = _stack(2 * budget, "shed", resource_tools=tools)
    cold.restore(snapshot)
    assert isinstance(cold.strategy, _Composed)
    await cold.strategy(original)
    assert _sent(original) == _sent(live)


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("refused", [False, True])
async def test_coverage_with_notices_accepted_on_different_calls(
    restart: bool, refused: bool
) -> None:
    original = _recorded(2)
    original[2:2] = _batch(words=120)
    original[6:6] = _batch("s1", words=120)
    budget = _size(copy.deepcopy(original))
    stack = _stack(budget, "shed", trigger=0.1)
    assert isinstance(stack.strategy, _Composed)
    first = copy.deepcopy(original[:6])
    if refused:
        first.append(Message(role="user", contents=["forced " * budget], message_id="excess"))
        with pytest.raises(CompactionBudgetExceeded):
            await stack.strategy(first)
        first.pop()
    else:
        await stack.strategy(first)
    assert _result_of(first, "s0").result == NOTICE
    if restart:
        saved = json.loads(json.dumps(stack.to_dict()))
        stack = _stack(budget, "shed", trigger=0.1)
        stack.restore(saved)
        assert isinstance(stack.strategy, _Composed)
    live = copy.deepcopy(first + original[6:])
    await stack.strategy(live)
    assert _result_of(live, "s1").result == NOTICE
    assert stack.strategy.tool_results.decision_state().covered
    cold = _stack(2 * budget, "shed")
    cold.restore(json.loads(json.dumps(stack.to_dict())))
    assert isinstance(cold.strategy, _Composed)
    await cold.strategy(original)
    assert _sent(original) == _sent(live)


@pytest.mark.parametrize(
    ("later", "restart"), [(False, False), (False, True), (True, False), (True, True)]
)
async def test_covered_group_and_partial_table_survive_a_direct_restore(
    later: bool, restart: bool
) -> None:
    rows = _quota_rows()
    original = [
        *_opening(),
        *_tool_group(0),
        *_exchange("table", "quotas", {}, _TABLE_HEADER + "".join(rows)),
        *_record_pair(0, body="code=CODE-0000\n" + _TABLE_HEADER + "".join(rows[:90])),
        _answer(),
    ]
    live = copy.deepcopy(original)
    stack = _stack(20_000, "shed", trigger=0.1)
    assert isinstance(stack.strategy, _Composed)
    await stack.strategy(live)
    assert live[2].additional_properties.get(EXCLUDED_KEY)
    assert rows[0] not in _result_of(live, "table").result
    assert rows[-1] in _result_of(live, "table").result
    if restart:
        saved = json.loads(json.dumps(stack.to_dict()))
        stack = _stack(20_000, "shed", trigger=0.1)
        stack.restore(saved)
        assert isinstance(stack.strategy, _Composed)
        assert stack.to_dict() == saved
    if later:
        suffix = [*_tool_group(1), *_record_pair(1, body="code=CODE-0001"), _answer("last")]
        original.extend(suffix)
        live = copy.deepcopy(live + suffix)
        await stack.strategy(live)
        assert live[-5].additional_properties.get(EXCLUDED_KEY)
        assert len(stack.strategy.tool_results.decision_state().covered) == 2
    elif restart:
        repeated = _exchange("again", "quotas", {}, _TABLE_HEADER + rows[0])
        original.extend(repeated)
        live.extend(copy.deepcopy(repeated))
        assert rows[0] in _result_of(live, "again").result
    snapshot = json.loads(json.dumps(stack.to_dict()))
    changed = copy.deepcopy(original)
    _result_of(changed, "table").result += "Changed footer."
    other = _stack(20_000, "shed")
    other.restore(snapshot)
    assert isinstance(other.strategy, _Composed)
    await other.strategy(changed)
    assert not changed[2].additional_properties.get(EXCLUDED_KEY)
    if later:
        assert not changed[-5].additional_properties.get(EXCLUDED_KEY)
    assert rows[0] in _result_of(changed, "table").result
    cold = _stack(20_000, "shed")
    cold.restore(snapshot)
    assert isinstance(cold.strategy, _Composed)
    await cold.strategy(original)
    assert original[2].additional_properties.get(EXCLUDED_KEY)
    if later:
        assert original[-5].additional_properties.get(EXCLUDED_KEY)
    assert _sent(original) == _sent(live)


@pytest.mark.parametrize("restart", [False, True])
async def test_rebuild_keeps_the_covered_group_out_before_deciding_a_notice(restart: bool) -> None:
    original = [*_recorded(), *_batch()]
    budget = _size(copy.deepcopy(original)) + 20
    stack = _stack(budget, "shed")
    assert isinstance(stack.strategy, _Composed)
    live = copy.deepcopy(original)
    await stack.strategy.compact_before(live, options={})
    live.append(_answer())
    await stack.strategy.compact_before(live, options={})
    assert not _dropped(live) and _result_of(live, "s0").result != NOTICE
    if restart:
        snapshot = json.loads(json.dumps(stack.to_dict()))
        stack = _stack(budget, "shed")
        stack.restore(snapshot)
    stored = [*original, _answer()]
    assert isinstance(stack.strategy, _Composed)
    await stack.strategy.compact_before(stored, options={})
    assert _sent(stored) == _sent(live)
    assert not stack.strategy.decision_state().refetchable_edits


@pytest.mark.parametrize("first_width", [2500, 5900])
async def test_two_coverage_decisions_survive_record_reshapes(first_width: int) -> None:
    """Records can change shape between the two decisions or after both."""
    budget = 20_000
    stack = _stack(budget, "shed")
    assert isinstance(stack.strategy, _Composed)
    original = [*_recorded(), *_batch()]
    live = copy.deepcopy(original)
    await stack.strategy.compact_before(
        live, options={"instructions": "a" * 4 * (budget - first_width)}
    )
    added = [
        _answer(),
        *_tool_group(9),
        *_record_pair(9, body="code=CODE-0009 " + _body(9)),
    ]
    original.extend(copy.deepcopy(added))
    live.extend(added)
    await stack.strategy.compact_before(live, options={"instructions": "a" * 4 * (budget - 1300)})
    decisions = stack.strategy.decision_state()
    assert len(decisions.records.covered) == 2 and decisions.dropped_records
    restored = _stack(budget, "shed")
    restored.restore(json.loads(json.dumps(stack.to_dict())))
    assert isinstance(restored.strategy, _Composed)
    await stack.strategy.compact_before(live, options={})
    await restored.strategy.compact_before(original, options={})
    assert _sent(original) == _sent(live)
    assert restored.strategy.decision_state().dropped_records == decisions.dropped_records
    assert restored.strategy.records_restored == 0


async def _one_record(*, narrow: bool = True) -> tuple[CompactionStack, list[Message]]:
    stack = _stack(2000, "shed", drop_records=False)
    live = _recorded(1)
    assert isinstance(stack.strategy, _Composed)
    options = {"instructions": "a" * 4600} if narrow else {}
    await stack.strategy.compact_before(live, options=options)
    assert bool(live[2].additional_properties.get(EXCLUDED_KEY)) == narrow
    assert not _dropped(live)
    return stack, live


@pytest.mark.parametrize("narrow", [False, True])
async def test_only_a_previously_excluded_group_is_replayed_below_trigger(narrow: bool) -> None:
    first, live = await _one_record(narrow=narrow)
    snapshot = json.loads(json.dumps(first.to_dict()))
    assert snapshot["version"] == (20 if narrow else 11)
    cold = _stack(2000, "shed", drop_records=False)
    cold.restore(snapshot)
    original = _recorded(1)
    await cold.strategy(original)
    assert _sent(original) == _sent(live)
    assert cold.to_dict() == snapshot


@pytest.mark.parametrize(
    "change", ["result", "call", "record", "hidden", "hold", "missing", "partial", "new_head"]
)
async def test_replay_needs_the_sources_and_a_removable_group(change: str) -> None:
    stack, _ = await _one_record()
    original = _recorded(1)
    if change == "result":
        original[3].contents[0].result = "changed"
    elif change == "call":
        original[2].contents[0].arguments = '{"changed":true}'
    elif change == "record":
        original[5].contents[0].result = "changed"
    elif change == "hidden":
        for message in original[4:6]:
            set_excluded(message, excluded=True, reason="host")
    elif change == "hold":
        set_preserved(original[3], preserved=True, reason="host")
    elif change == "missing":
        del original[4:6]
    elif change == "partial":
        del original[3]
    else:
        del original[:2]
    await stack.strategy(original)
    assert not next(m for m in original if m.message_id == "c0").additional_properties.get(
        EXCLUDED_KEY
    )


@pytest.mark.parametrize("linked", [True, False])
async def test_coverage_does_not_spread_to_a_later_copy_of_the_same_group(linked: bool) -> None:
    stack, _ = await _one_record()
    original = [*_recorded(1), *_tool_group(0)]
    if not linked:
        original[-2].message_id, original[-1].message_id = "another-call", "another-result"
    await stack.strategy(original)
    assert bool(original[2].additional_properties.get(EXCLUDED_KEY)) != linked
    assert not original[-2].additional_properties.get(EXCLUDED_KEY)


def _sized(bodies: list[str]) -> list[Message]:
    messages = _opening()
    for index, body in enumerate(bodies):
        messages += _tool_group(index)
        messages += _record_pair(index, body=f"code=CODE-{index:04d} " + body)
    messages.append(Message(role="user", contents=["Now compare them."], message_id="last"))
    return messages


async def test_a_pass_that_drops_sends_none_of_its_drops_back() -> None:
    """A large record dropped after a small one can leave room for the small one."""
    small, large = _body(0), " ".join(_body(1) for _ in range(12))
    conversation = _sized([small, large, *(_body(index) for index in range(2, _RECORDS))])
    small_tokens = _size(_record_pair(0, body=f"code=CODE-0000 {small}"))
    budget = await _floor(conversation, "shed") - small_tokens - 20
    strategy = _strategy(budget, "shed")
    messages = copy.deepcopy(conversation)

    assert await strategy.compact_before(messages, options={})

    assert strategy.records_dropped == 2, "the premise: the small record was not enough"
    assert _size(messages) + small_tokens <= int(budget * _TRIGGER), "the premise: room for it"
    assert strategy.records_restored == 0
    assert len(strategy.decision_state().dropped_records) == 2


async def test_room_a_new_model_record_makes_brings_records_back() -> None:
    covered = "code=CODE-0099 " + _body(99)
    budget = await _budget("shed")
    strategy = _strategy(budget, "shed")
    messages = [*_recorded(), *_tool_group(99, chars=6_000)]
    assert await strategy.compact_before(messages, options={})
    assert strategy.records_dropped > 1, "the premise: the unread group cost records"

    # The model records what it read, and the record phase drops the group behind it.
    messages += _record_pair(99, body=covered)
    assert await strategy.compact_before(messages, options={})

    group = {m.message_id for m in messages if m.message_id in {"c99", "r99"}}
    assert group and all(
        m.additional_properties.get(EXCLUDED_KEY) for m in messages if m.message_id in group
    ), "the premise: the new record covered the group"
    assert strategy.records_restored > 0


class _Failing(_Summarizer):
    async def get_response(self, messages: list[Message], **kwargs: Any) -> Any:
        raise ChatClientException("summarizer unavailable")


async def test_a_failed_summary_is_not_an_edit_a_record_returns_on() -> None:
    budget = await _budget("shed")
    strategy = _strategy(budget * 3, "shed")
    setattr(strategy.user_turns, "client", _Failing())
    strategy.user_trigger_fraction = 0.01
    narrow = {"instructions": "a" * 4 * budget * 2}
    messages = [*_recorded(), *_batch()]
    await _fits(strategy, messages, **narrow)
    assert strategy.records_dropped > 1, "the premise: a narrower call dropped records"
    messages.append(_answer())
    narrower = {"instructions": "a" * 4 * int(budget * 2.4)}
    await _fits(strategy, messages, **narrower)
    assert _result_of(messages, "s0").result == NOTICE
    assert strategy.decision_state().dropped_records, "the premise: records are still out"
    restored = strategy.records_restored
    failures = strategy.user_turns.session_state()["summary_failures"]
    before = _sent(messages)

    for turn in range(4):
        messages += [
            Message(
                role="user", contents=[f"Question {turn}: " + "word " * 200], message_id=f"q{turn}"
            ),
            Message(role="assistant", contents=["Answer. " + "word " * 200], message_id=f"a{turn}"),
        ]
    messages.append(Message(role="user", contents=["And the rest?"], message_id="rest"))
    before = _sent(messages)[: len(before)]
    await strategy.compact_before(messages, options={})

    assert strategy.user_turns.session_state()["summary_failures"] > failures, "the premise"
    assert strategy.records_restored == restored
    assert _sent(messages)[: len(before)] == before


async def test_a_record_the_host_preserved_while_it_was_out_does_not_return() -> None:
    _, strategy, messages, _ = await _overrun("shed")
    held = _dropped(messages)
    for message in held:
        set_preserved(message, preserved=True, reason="host")
    messages.append(_answer())

    assert await strategy.compact_before(messages, options={})

    assert _result_of(messages, "s0").result == NOTICE, "the premise: the notice made room"
    assert strategy.records_restored == 0
    assert all(
        is_preserved(m) and m.additional_properties.get(PRESERVE_REASON_KEY) == "host" for m in held
    )


async def test_a_merged_record_the_anchor_reads_late_is_not_an_edit_a_record_returns_on() -> None:
    _, strategy, messages, budget = await _overrun("shed")
    setattr(strategy.user_turns, "client", _Summarizer(merge=_complete))
    messages.append(_answer())
    narrow = {"instructions": "a" * 4 * int(budget * _MERGE_WIDTH)}
    assert await _fits(strategy, messages, **narrow)
    assert strategy.records_merged > 0, "the premise: survivors were merged"
    assert strategy.records_restored == 0, "the premise: the merge left no room for them"
    anchor = strategy._anchor  # pyright: ignore[reportPrivateUsage]
    before = _sent(messages)

    await strategy.compact_before(messages, options={})

    assert strategy._anchor != anchor, "the premise: the anchor read the merge a pass late"  # pyright: ignore[reportPrivateUsage]
    assert strategy.records_restored == 0
    assert _sent(messages) == before


async def test_a_record_back_with_no_edit_between_is_put_back_on_the_stored_history() -> None:
    """The store already carries the drop, and a stored pass sends nothing back of its own."""
    _, strategy, messages, _ = await _overrun("shed")
    assert not strategy.records_merged, "the premise: no record edit between drop and return"
    store = copy.deepcopy(messages)
    await strategy.stored_call(store)
    assert _dropped(store), "the premise: the store carries the drop"
    store.append(_answer())
    copies = copy.deepcopy(store)

    assert await strategy.compact_before(copies, options={})
    assert strategy.records_restored > 0, "the premise: the copies were sent them"
    await strategy.stored_call(store)

    assert _sent_values(store) == _sent_values(copies) == _EVERY_VALUE
    assert not _dropped(store)
