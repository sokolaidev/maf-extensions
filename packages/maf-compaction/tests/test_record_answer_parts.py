"""Oversized merges and rewrites produce independently budgeted records in one edit."""

from __future__ import annotations

import asyncio
import json
import re
from copy import deepcopy

import pytest
from agent_framework import CharacterEstimatorTokenizer, ChatResponse, Message
from agent_framework._compaction import EXCLUDED_KEY
from test_record_budget import (
    TOKENIZER,
    _history,
    _record_pair,
    _records_only,
    _sent,
    _strategy,
    _Summarizer,
)

from maf_compaction._composed import (
    RECORD_VALUES_HEADING,
    _ChainStart,
    _ChainTimeSpent,
    _RecordAnswer,
    _transcript,
)
from maf_compaction._media import MediaTokenEstimator
from maf_compaction._preserve import set_preserved
from maf_compaction._record_parts import (
    PartitionPaused,
    PartitionSearch,
    numbered_records,
    record_parts,
)
from maf_compaction._record_replay import LINEAGE_KEY, journal_edit_states
from maf_compaction._summary_input import fits_summary_input, summary_input_tokens
from maf_compaction._summary_limiter import SummaryRateLimited, SummaryRequestLimiter
from maf_compaction._toolsummary import consolidatable_record_groups, record_bodies

pytestmark = pytest.mark.anyio

CAP = 300
VALUE = re.compile(r"ITEM-\d{4}-inventory")


def test_compact_json_can_split_between_values_without_splitting_an_identifier():
    values = [f"ITEM-{index:04}-inventory" for index in range(72)]
    source = json.dumps(values, separators=(",", ":"))
    parts = record_parts([source], TOKENIZER.count_tokens, 80)
    assert len(parts) > 1
    assert [value for part in parts for value in VALUE.findall(part)] == values
    assert "".join(part.removeprefix("1. ") for part in parts) == source
    assert all(TOKENIZER.count_tokens(part) <= 80 for part in parts)
    assert record_parts(["X" * 800], TOKENIZER.count_tokens, 80) == []


@pytest.mark.parametrize(
    ("expected", "other_fits"),
    [
        (["1. AA BB CC DD", "1. EE FF"], []),
        (["1. AA BB", "1. CC DD EE FF"], ["1. AA BB CC"]),
    ],
)
def test_nonmonotonic_partitions_can_reconsider_an_earlier_cut(expected, other_fits):
    fitting = set(expected + other_fits)

    def count(text):
        return 5 if text in fitting else 25

    assert record_parts(["AA BB CC DD EE FF"], count, 10, search=PartitionSearch()) == expected
    assert record_parts(["GG HH"], count, 10, search=PartitionSearch()) == []


def test_large_indivisible_value_yields_after_a_bounded_number_of_probes():
    search = PartitionSearch()
    calls = 0

    def count(text):
        nonlocal calls
        calls += 1
        return len(text) // 4

    bodies = ["AA " * 2000 + "X" * 5000 + " BB" * 2000]
    with pytest.raises(PartitionPaused):
        record_parts(bodies, count, 1000, search=search, probes=128)
    assert 128 <= calls < 256
    previous = (search.start, search.candidate)
    calls = 0
    with pytest.raises(PartitionPaused):
        record_parts(bodies, count, 1000, search=search, probes=128)
    assert calls == 128
    assert (search.start, search.candidate) != previous


@pytest.mark.parametrize("media_layers", [0, 1, 2], ids=["plain", "media", "nested-media"])
def test_partition_search_resumes_after_snapshot_and_checks_the_chain_deadline(
    monkeypatch, media_layers
):
    from maf_compaction import _composed

    class Tokenizer:
        def count_tokens(self, text):
            return 5 if text in {"1. AA BB CC DD", "1. EE FF"} else 25

    def fresh():
        strategy = strategy_for(CappedModel())
        strategy.run_past_limit_factor = None
        strategy.tokenizer = Tokenizer()
        for _ in range(media_layers):
            strategy.tokenizer = MediaTokenEstimator(strategy.tokenizer)
        return strategy

    monkeypatch.setattr(_composed, "_MAX_BATCH_PROBES", 1)
    bodies = ["AA BB CC DD EE FF"]
    strategy = fresh()
    progress = set()
    for _ in range(24):
        try:
            parts = strategy._partition_records(bodies, 10, "rewrite", search_capacity=1)
        except PartitionPaused:
            state = json.loads(json.dumps(strategy.session_state()))
            assert not state["refused_rewrites"] and not journal_edit_states(
                state["record_journal"]
            )
            cursor = json.dumps(state["partition_searches"]["rewrite"])
            assert cursor not in progress
            progress.add(cursor)
            strategy = fresh()
            strategy.restore_session_state(state)
            deadline = strategy._chain_deadline.set(0)
            try:
                with pytest.raises(_ChainTimeSpent):
                    strategy._partition_records(bodies, 10, "rewrite", search_capacity=1)
            finally:
                strategy._chain_deadline.reset(deadline)
        else:
            assert progress and parts == ["1. AA BB CC DD", "1. EE FF"]
            break
    else:
        pytest.fail("the bounded search did not resume")


def history(count, value_count=72):
    messages = _history(0)
    last = messages.pop()
    values = [f"verified ITEM-{index:04}-inventory" for index in range(value_count)]
    for index in range(count):
        messages.extend(
            _record_pair(
                index,
                body=" ".join(
                    values[index * value_count // count : (index + 1) * value_count // count]
                ),
            )
        )
    return [*messages, last]


class CappedModel(_Summarizer):
    def __init__(self, *, second="stop"):
        super().__init__()
        self.second = second
        self.finishes = []

    async def get_response(self, messages, **kwargs):
        cap = kwargs["options"]["max_tokens"]
        prompt, body = messages[0].text, _records_only(messages[1].text)
        self.raw_requests.append((prompt, messages[1].text))
        self.requests.append((prompt, body))
        finish = self.second if len(self.requests) == 2 else "stop"
        if finish == "cancel":
            raise asyncio.CancelledError
        if finish == "error":
            raise ValueError("provider unavailable")
        values = VALUE.findall(body)
        if finish == "lossy":
            values = values[:1]
            finish = "stop"
        text = " ".join(values)
        if TOKENIZER.count_tokens(text) > cap:
            text = text[: cap * 4]
            finish = "length"
        if finish == "length":
            text += " ITEM-"
        self.finishes.append(finish)
        return ChatResponse(messages=[Message("assistant", [text])], finish_reason=finish)


def strategy_for(model, tokenizer=TOKENIZER):
    strategy = _strategy(model, budget=100_000, share=0.001, cap=CAP, tokenizer=tokenizer)
    strategy.record_request_input_tokens = 850
    strategy.harder_attempts = 1
    return strategy


async def test_partition_search_capacity_uses_the_limiter_on_its_event_loop(monkeypatch):
    strategy = strategy_for(CappedModel())
    strategy.run_past_limit_factor = None
    limiter = SummaryRequestLimiter(10_000_000, max_parallel_summary_requests=2)
    strategy.user_turns.summary_limiter = limiter
    loop = asyncio.get_running_loop()
    configure = limiter.configure_request

    def configure_on_loop(input_limit, options):
        assert asyncio.get_running_loop() is loop
        return configure(input_limit, options)

    monkeypatch.setattr(limiter, "configure_request", configure_on_loop)
    searches = strategy._partition_searches["rewrite"]
    keys = []
    for letter in "abc":
        messages = _history(0)
        messages[-1:-1] = _record_pair(0, body=letter * 8000)
        groups = consolidatable_record_groups(messages)
        transcript = _transcript(messages, groups)
        request = strategy._record_request(messages, groups, transcript, "rewrite")
        answer = await strategy._ask_records(
            messages, groups, "rewrite", transcript, "rewrite", request
        )
        assert answer == _RecordAnswer([])
        keys.append(next(reversed(searches)))
    assert list(searches) == keys[-2:]


@pytest.mark.parametrize("short_by", [1, 0])
async def test_multipart_answer_must_fit_a_two_record_merge_request(short_by):
    strategy = strategy_for(CappedModel())
    messages = history(1)
    original = _sent(messages)
    groups = consolidatable_record_groups(messages)
    transcript = _transcript(messages, groups)
    values = VALUE.findall(transcript)
    parts = [" ".join(values[:-1]), values[-1]]
    pair_tokens = summary_input_tokens(
        strategy.merge_prompt, numbered_records(parts), tokenizer=TOKENIZER
    )
    strategy.record_request_input_tokens = pair_tokens - short_by
    assert all(
        fits_summary_input(
            strategy.merge_prompt,
            numbered_records([part]),
            tokenizer=TOKENIZER,
            limit=strategy.record_request_input_tokens,
        )
        for part in parts
    )

    outcome = await strategy._consolidate(
        messages,
        groups,
        prompt=strategy.rewrite_prompt(1),
        transcript=transcript,
        answer=_RecordAnswer(parts),
        operation="rewrite",
    )

    if short_by:
        assert outcome == "rejected"
        assert _sent(messages) == original
        assert not journal_edit_states(strategy.session_state()["record_journal"])
    else:
        assert outcome == "accepted"
        assert record_bodies(messages, consolidatable_record_groups(messages)) == parts


@pytest.mark.parametrize("change", ["request_limit", "merge_prompt"])
async def test_restored_multipart_refusal_retries_when_the_output_pair_fits(change):
    messages = history(1, value_count=68)
    sample = deepcopy(messages)
    assert await strategy_for(CappedModel())._rewrite_records(sample, _ChainStart.take(sample))
    parts = record_bodies(sample, consolidatable_record_groups(sample))
    assert len(parts) == 2
    merge_prompt = "Merge these records. " * 150
    pair_tokens = summary_input_tokens(merge_prompt, numbered_records(parts), tokenizer=TOKENIZER)

    def fresh(model):
        strategy = strategy_for(model)
        strategy.merge_prompt = merge_prompt
        strategy.record_request_input_tokens = pair_tokens - 1
        return strategy

    model = CappedModel()
    strategy = fresh(model)
    start = _ChainStart.take(messages)
    assert not await strategy._rewrite_records(messages, start)
    assert len(model.requests) == 2
    state = json.loads(json.dumps(strategy.session_state()))
    assert state["refused_rewrites"]

    model = CappedModel()
    restored = fresh(model)
    restored.restore_session_state(state)
    assert not await restored._rewrite_records(messages, start)
    assert not model.requests
    if change == "request_limit":
        restored.record_request_input_tokens = pair_tokens
    else:
        restored.merge_prompt = "Merge these records."
    assert await restored._rewrite_records(messages, start)
    assert record_bodies(messages, consolidatable_record_groups(messages)) == parts


@pytest.mark.parametrize("restore", [False, True])
async def test_exhaustive_search_retries_a_greedy_multipart_refusal(restore):
    fitting = ["1. AA BB CC DD", "1. EE FF"]

    class Tokenizer:
        def count_tokens(self, text):
            if text.startswith("1. "):
                return 5 if text in fitting else 500
            return TOKENIZER.count_tokens(text)

    model = _Summarizer()

    def fresh():
        strategy = strategy_for(model)
        strategy.tokenizer = Tokenizer()
        return strategy

    strategy = fresh()
    messages = _history(0)
    messages[-1:-1] = _record_pair(0, body="AA BB CC DD EE FF")
    start = _ChainStart.take(messages)
    assert not await strategy._rewrite_records(messages, start)
    assert strategy.session_state()["refused_rewrites"] and not model.requests
    if restore:
        state = json.loads(json.dumps(strategy.session_state()))
        strategy = fresh()
        strategy.restore_session_state(state)
    strategy.run_past_limit_factor = None
    await strategy._rewrite_records(messages, start)
    assert [body for _, body in model.requests] == fitting


async def test_duplicate_sources_share_one_answer_and_both_replay():
    body = " ".join(f"ITEM-{index:04}-inventory" for index in range(400))
    model = _Summarizer(merge=lambda transcript: " ".join(dict.fromkeys(VALUE.findall(transcript))))
    strategy = _strategy(model, budget=100_000, share=0.001, cap=3_000)
    strategy.record_request_input_tokens = 6_000
    messages = _history(0)
    messages[-1:-1] = [*_record_pair(0, body=body), *_record_pair(1, body=body)]
    original = deepcopy(messages)
    assert 1_900 < TOKENIZER.count_tokens(body) < 2_400

    assert await strategy._merge_records(messages)
    assert model.merges == [numbered_records([body])]
    assert record_bodies(messages, consolidatable_record_groups(messages)) == [body]
    (edit,) = journal_edit_states(strategy.session_state()["record_journal"])
    assert edit["count"] == 2
    assert strategy._replay_record_edits(original)
    assert _sent(original) == _sent(messages)


@pytest.mark.parametrize("operation", ["merge", "rewrite"])
@pytest.mark.parametrize("change", ["none", "source", "options"])
async def test_deadline_resumes_only_matching_multipart_work(monkeypatch, operation, change):
    model = CappedModel()
    strategy = strategy_for(model)
    messages = history(1 if operation == "rewrite" else 3)
    original = _sent(messages)

    async def reduce_records(active):
        if operation == "rewrite":
            return await active._rewrite_records(messages, _ChainStart.take(messages))
        return await active._merge_records(messages)

    def deadline():
        if model.requests:
            raise _ChainTimeSpent

    monkeypatch.setattr(strategy, "_check_chain_deadline", deadline)
    with pytest.raises(_ChainTimeSpent):
        await reduce_records(strategy)
    assert len(model.requests) == 1
    assert _sent(messages) == original
    state = json.loads(json.dumps(strategy.session_state()))
    assert not journal_edit_states(state["record_journal"]) and state["partial_answers"][operation]

    restored = strategy_for(model)
    restored.restore_session_state(state)
    if change == "source":
        messages[2].message_id = "independent-source"
    elif change == "options":
        restored.user_turns.summary_options["temperature"] = 0.1
    assert await reduce_records(restored)
    bodies = [body for _, body in model.requests]
    assert bodies.count(bodies[0]) == (1 if change == "none" else 2)
    if change == "none":
        assert not restored.session_state()["partial_answers"]
    parts = record_bodies(messages, consolidatable_record_groups(messages))
    assert [value for part in parts for value in VALUE.findall(part)] == [
        f"ITEM-{index:04}-inventory" for index in range(72)
    ]


async def test_rate_limit_retains_the_prefix_across_empty_retry_windows(monkeypatch):
    model = CappedModel()
    get_response = model.get_response
    allowance = 1

    async def limited(*args, **kwargs):
        nonlocal allowance
        if not allowance:
            raise SummaryRateLimited
        allowance -= 1
        return await get_response(*args, **kwargs)

    monkeypatch.setattr(model, "get_response", limited)
    strategy = strategy_for(model)
    strategy.chain_seconds = None
    messages = history(1)
    original = _sent(messages)
    start = _ChainStart.take(messages)
    for window in (1, 0):
        allowance = window
        assert not await strategy._rewrite_records(messages, start)
        assert _sent(messages) == original
        assert len(model.requests) == 1
        state = json.loads(json.dumps(strategy.session_state()))
        assert (
            not journal_edit_states(state["record_journal"]) and state["partial_answers"]["rewrite"]
        )
        strategy.restore_session_state(state)

    allowance = 10
    assert await strategy._rewrite_records(messages, start)
    assert len(model.requests) == len(set(model.requests)) > 1
    assert not strategy.session_state()["partial_answers"]


@pytest.mark.parametrize("retained", ["ordered", "swapped", "protected"])
async def test_flagless_multipart_replay_requires_eligible_siblings_in_order(retained, monkeypatch):
    strategy = strategy_for(CappedModel())
    messages = history(1)
    assert await strategy._rewrite_records(messages, _ChainStart.take(messages))
    expected = _sent(messages)
    outputs = [i for i, m in enumerate(messages) if LINEAGE_KEY in m.additional_properties]
    first, second = outputs[:2]
    for message in messages:
        message.additional_properties.pop(EXCLUDED_KEY, None)
    if retained == "swapped":
        messages[first], messages[second] = messages[second], messages[first]
    elif retained == "protected":
        set_preserved(messages[second], preserved=True, reason="host")

    restored = strategy_for(CappedModel())
    restored.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    position_checks = []
    check_positions = restored._record_replacement_positions

    def positions(view, plans):
        matches = check_positions(view, plans)
        position_checks.append(matches)
        return matches

    monkeypatch.setattr(restored, "_record_replacement_positions", positions)
    before = deepcopy([m.to_dict() for m in messages])
    if retained == "ordered":
        assert restored._replay_record_edits(messages)
        assert _sent(messages) == expected
        assert position_checks and all(position_checks)
        assert [
            i for i, m in enumerate(messages) if LINEAGE_KEY in m.additional_properties
        ] == outputs
        assert not restored._replay_record_edits(messages)
    else:
        assert not restored._replay_record_edits(messages)
        assert [m.to_dict() for m in messages] == before
        if retained == "swapped":
            assert False in position_checks


async def test_twelve_thousand_tokens_merge_under_an_eight_thousand_token_output_cap():
    model = CappedModel()
    strategy = _strategy(model, budget=100_000, share=0.001, cap=8_192)
    strategy.record_request_input_tokens = 12_288
    messages = history(2, value_count=1_660)
    original = _transcript(messages, consolidatable_record_groups(messages))
    values = VALUE.findall(original)
    assert 11_000 < TOKENIZER.count_tokens(original) < strategy.record_request_input_tokens
    assert TOKENIZER.count_tokens(" ".join(values)) > 8_192

    assert await strategy._merge_records(messages)

    parts = record_bodies(messages, consolidatable_record_groups(messages))
    assert model.finishes == ["stop", "stop"] and len(parts) == 2
    assert [value for part in parts for value in VALUE.findall(part)] == values
    assert all(TOKENIZER.count_tokens(part) < 8_192 for part in parts)


@pytest.mark.parametrize("count", [1, 3], ids=["rewrite", "merge"])
@pytest.mark.parametrize("finish", ["stop", "length"])
async def test_parts_have_separate_caps_and_replay_together(count, finish):
    model = CappedModel(second=finish)
    strategy = strategy_for(model)
    messages = history(count)
    original = deepcopy(messages)
    expected = [f"ITEM-{index:04}-inventory" for index in range(72)]
    assert TOKENIZER.count_tokens(" ".join(expected)) > CAP

    if count == 1:
        assert await strategy._rewrite_records(messages, _ChainStart.take(messages))
    else:
        assert await strategy._merge_records(messages)

    parts = record_bodies(messages, consolidatable_record_groups(messages))
    assert len(parts) == len(model.requests) >= 2
    assert model.finishes == ["stop", finish, *(["stop"] * (len(parts) - 2))]
    assert [value for part in parts for value in VALUE.findall(part)] == expected
    assert [value for _, body in model.requests for value in VALUE.findall(body)] == expected
    assert all(not part.endswith("ITEM-") for part in parts)
    assert all(
        fits_summary_input(
            strategy.merge_prompt,
            f"1. {part}\n2. Another record.",
            tokenizer=TOKENIZER,
            limit=strategy.record_request_input_tokens,
        )
        for part in parts
    )
    outputs = [m for m in messages if LINEAGE_KEY in m.additional_properties]
    assert len({m.message_id for m in outputs}) == len(parts)
    state = json.loads(json.dumps(strategy.session_state()))
    (edit,) = journal_edit_states(state["record_journal"])
    assert edit["count"] == count and edit["text"] == parts
    restored = strategy_for(CappedModel())
    restored.restore_session_state(state)
    assert restored._replay_record_edits(original)
    assert _sent(original) == _sent(messages)
    assert [m.message_id for m in original if LINEAGE_KEY in m.additional_properties] == [
        m.message_id for m in outputs
    ]


@pytest.mark.parametrize("failure", ["error", "cancel", "lossy"])
async def test_a_failed_or_refused_second_part_leaves_the_original_record(failure):
    model = CappedModel(second=failure)
    strategy = strategy_for(model)
    messages = history(1)
    original = _sent(messages)
    rewrite = strategy._rewrite_records(messages, _ChainStart.take(messages))
    if failure == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await rewrite
    else:
        assert not await rewrite
    assert len(model.requests) >= 2
    assert _sent(messages) == original
    state = strategy.session_state()
    assert not state["kept_records"] and not journal_edit_states(state["record_journal"])
    assert bool(state["refused_rewrites"]) == (failure == "lossy")
    if failure == "lossy":
        restored = strategy_for(CappedModel())
        restored.restore_session_state(json.loads(json.dumps(state)))
        assert not await restored._rewrite_records(messages, _ChainStart.take(messages))
        messages[2].message_id = "independent-source"
        assert await restored._rewrite_records(messages, _ChainStart.take(messages))


class ListsCostMore(CharacterEstimatorTokenizer):
    """Counts a request that lists its values far above the same request without them."""

    def count_tokens(self, text: str) -> int:
        return super().count_tokens(text) + (1_000 if RECORD_VALUES_HEADING in text else 0)


@pytest.mark.parametrize("raised", [False, True])
async def test_a_merge_in_parts_refused_without_its_lists_is_asked_again_once_they_fit(raised):
    ceiling = 850

    def strategy_under(model, ceiling):
        strategy = strategy_for(model, tokenizer=ListsCostMore())
        strategy.record_merge_split_depth = 0
        strategy.user_turns.max_summary_input_tokens = ceiling
        return strategy

    model = CappedModel(second="lossy")
    strategy = strategy_under(model, ceiling)
    messages = history(3)
    assert not await strategy._merge_records(messages)
    assert len(model.raw_requests) >= 2
    assert not any(RECORD_VALUES_HEADING in body for _, body in model.raw_requests)
    state = json.loads(json.dumps(strategy.session_state()))
    assert state["refused_merges"]

    model = CappedModel()
    restored = strategy_under(model, 5_000 if raised else ceiling)
    restored.restore_session_state(state)
    assert await restored._merge_records(messages) is raised

    assert len(model.raw_requests) >= 2 if raised else not model.raw_requests
    for _, body in model.raw_requests:
        records, _, listed = body.partition(f"\n\n{RECORD_VALUES_HEADING}\n")
        assert listed.split("\n") == VALUE.findall(records)


async def test_one_output_merges_with_a_later_record_and_both_edits_replay():
    model = CappedModel()
    strategy = strategy_for(model)
    messages = history(1)
    original = deepcopy(messages)
    assert await strategy._rewrite_records(messages, _ChainStart.take(messages))
    for view in (messages, original):
        view[-1:-1] = _record_pair(1, body="ITEM-0072-inventory " + "more detail " * 16)
    groups = consolidatable_record_groups(messages)[-2:]
    before = len(model.requests)
    merged, stop = await strategy._merge_batch(
        messages, groups, transcript=_transcript(messages, groups)
    )
    assert merged and stop is None and len(model.requests) == before + 1
    expected = [f"ITEM-{index:04}-inventory" for index in range(73)]
    parts = record_bodies(messages, consolidatable_record_groups(messages))
    assert [value for part in parts for value in VALUE.findall(part)] == expected

    restored = strategy_for(CappedModel())
    restored.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    assert restored._replay_record_edits(original)
    assert _sent(original) == _sent(messages)


PARALLEL = 4
TOKENS_PER_MINUTE = 10_000_000
WAIT_SECONDS = 5
THREE_PART_CAP = 200
FIRST_VALUE = "ITEM-0000-inventory"
LAST_VALUE = "ITEM-0071-inventory"


class Together(CappedModel):
    """Holds each request until ``expected`` are in flight, and can turn chosen ones away."""

    def __init__(self, expected=1, *, second="stop", limited=None, failing=None, stalled=None):
        super().__init__(second=second)
        self.expected = expected
        self.limited = limited
        self.failing = failing
        self.stalled = stalled
        self.cancelled = 0
        self.asked = 0
        self.out = 0
        self.most = 0
        self.full = asyncio.Event()

    async def get_response(self, messages, **kwargs):
        self.asked += 1
        self.out += 1
        self.most = max(self.most, self.out)
        if self.out >= self.expected:
            self.full.set()
        try:
            await asyncio.wait_for(self.full.wait(), WAIT_SECONDS)
            body = messages[1].text
            if self.limited is not None and self.limited in body:
                raise SummaryRateLimited
            if self.failing is not None and self.failing in body:
                raise ValueError("provider unavailable")
            if self.stalled is not None and self.stalled in body:
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    self.cancelled += 1
                    raise
            return await super().get_response(messages, **kwargs)
        finally:
            self.out -= 1


def sharing(model, parallel=PARALLEL, cap=CAP):
    strategy = _strategy(model, budget=100_000, share=0.001, cap=cap)
    strategy.record_request_input_tokens = 850
    strategy.harder_attempts = 1
    strategy.user_turns.summary_limiter = SummaryRequestLimiter(
        TOKENS_PER_MINUTE, max_parallel_summary_requests=parallel
    )
    return strategy


async def test_the_parts_of_one_rewrite_go_out_together_when_the_limiter_lets_them():
    alone, shared = Together(), Together(2)
    one_at_a_time, together = history(1), history(1)
    assert await strategy_for(alone)._rewrite_records(
        one_at_a_time, _ChainStart.take(one_at_a_time)
    )
    assert await sharing(shared)._rewrite_records(together, _ChainStart.take(together))
    assert alone.most == 1
    assert shared.most == len(shared.requests) == 2
    assert sorted(shared.requests) == sorted(alone.requests)
    assert _sent(together) == _sent(one_at_a_time)


async def test_a_wave_never_holds_more_parts_than_the_limiter_lets_out():
    model = Together(2)
    messages = history(1)
    strategy = sharing(model, parallel=2, cap=THREE_PART_CAP)
    await strategy._rewrite_records(messages, _ChainStart.take(messages))
    assert len(model.requests) == 3
    assert model.most == 2


async def test_a_part_turned_away_keeps_the_parts_before_it_in_its_wave():
    model = Together(3, limited=LAST_VALUE)
    strategy = sharing(model, cap=THREE_PART_CAP)
    strategy.chain_seconds = None
    messages = history(1)
    original = _sent(messages)
    start = _ChainStart.take(messages)
    assert not await strategy._rewrite_records(messages, start)
    assert _sent(messages) == original
    assert model.most == model.asked == 3
    state = json.loads(json.dumps(strategy.session_state()))
    assert state["partial_answers"]["rewrite"]

    model.limited = None
    await strategy._rewrite_records(messages, start)
    assert model.asked == 4, "the parts kept from the first wave are not asked again"
    assert not strategy.session_state()["partial_answers"]


async def test_a_failed_part_in_a_wave_leaves_the_original_record():
    model = Together(2, second="error")
    strategy = sharing(model)
    messages = history(1)
    original = _sent(messages)
    assert not await strategy._rewrite_records(messages, _ChainStart.take(messages))
    assert model.most == 2
    assert _sent(messages) == original
    state = strategy.session_state()
    assert not state["kept_records"] and not journal_edit_states(state["record_journal"])


@pytest.mark.parametrize("decisive", ["failing", "limited"])
async def test_a_decisive_part_does_not_wait_for_the_parts_after_it(decisive):
    model = Together(3, stalled=LAST_VALUE, **{decisive: FIRST_VALUE})
    strategy = sharing(model, cap=THREE_PART_CAP)
    strategy.chain_seconds = None
    messages = history(1)
    original = _sent(messages)
    rewrite = strategy._rewrite_records(messages, _ChainStart.take(messages))
    assert not await asyncio.wait_for(rewrite, WAIT_SECONDS)
    assert model.most == 3 and model.cancelled == 1
    assert _sent(messages) == original
    assert not strategy.session_state()["partial_answers"]
