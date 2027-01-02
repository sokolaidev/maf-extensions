"""A chain whose record work could not fit the prompt even at its best skips that work."""

from __future__ import annotations

import asyncio
import logging
from time import monotonic
from typing import Any

import pytest
from agent_framework import Content, Message
from agent_framework._compaction import set_excluded
from test_background_record_merges import _base_prompt, merging_two, running
from test_record_budget import (
    _history,
    _record_pair,
    _record_size,
    _size,
    _strategy,
    _Summarizer,
    _tool_group,
)

from maf_compaction import CompactionBudgetExceeded
from maf_compaction._composed import (
    ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy as Composed,
)

pytestmark = pytest.mark.anyio

_RECORDS = 16
_SHARE = 0.25


def _merged_once(
    *, skip: bool = True, attempts: int = 0, **options: Any
) -> tuple[_Summarizer, list[Message], int, Composed]:
    messages = _history(_RECORDS)
    budget = _record_size(messages) - 200
    summarizer = options.pop("summarizer", None) or _Summarizer()
    strategy = _strategy(
        summarizer,
        budget=budget,
        share=_SHARE,
        policy="shed",
        harder_attempts=attempts,
        skip_record_work_that_cannot_fit=skip,
        **options,
    )
    return summarizer, messages, budget, strategy


async def test_a_chain_its_best_case_cannot_fit_asks_for_no_merge_or_rewrite(
    caplog: pytest.LogCaptureFixture,
) -> None:
    summarizer, messages, budget, strategy = _merged_once()
    await strategy(messages)
    assert strategy.records_merged > 0, "the premise: an accepted answer to read a shrink off"
    asked = len(summarizer.requests)

    # More records, and an old exchange no record covers: only the fallback can shed it.
    messages[2:2] = _tool_group(99, chars=16 * budget)
    messages[-1:-1] = [m for index in range(_RECORDS, _RECORDS + 4) for m in _record_pair(index)]
    with caplog.at_level(logging.INFO, logger="maf_compaction._composed"):
        await strategy.compact_before(messages, options={})

    assert summarizer.merges[asked:] == [], "no merge was asked"
    assert len(summarizer.requests) == asked, "nor anything else of the record work"
    assert strategy.chain_stops_cannot_fit == 1
    reachable = strategy.reachable_savings
    assert reachable is not None and 0 < reachable < _size(messages)
    (line,) = [
        r.getMessage() for r in caplog.records if r.getMessage().startswith("Compaction pass")
    ]
    assert "chain_stopped[cannot_fit]=1" in line


async def test_with_no_accepted_answer_the_merges_are_asked_and_then_read() -> None:
    summarizer, messages, budget, strategy = _merged_once(attempts=1)
    messages.append(Message(role="user", contents=["word " * 4 * budget], message_id="huge"))

    with pytest.raises(CompactionBudgetExceeded):
        await strategy(messages)

    assert summarizer.merges, "nothing to read a shrink off, so the merges were asked"
    assert len(summarizer.requests) == len(summarizer.merges), "and no rewrite after them"
    assert strategy.chain_stops_cannot_fit == 1, "their shrink then showed rewrites cannot fit"
    assert strategy.reachable_savings is not None


async def test_a_chain_its_best_case_can_fit_runs() -> None:
    summarizer, messages, budget, strategy = _merged_once()
    await strategy(messages)
    asked = len(summarizer.merges)
    messages[-1:-1] = [
        m for index in range(_RECORDS, _RECORDS + _RECORDS) for m in _record_pair(index)
    ]
    assert _size(messages) > budget, "the premise: the new records take the prompt over"

    await strategy(messages)

    assert len(summarizer.merges) > asked, "the new records were merged"
    assert strategy.chain_stops_cannot_fit == 0
    reachable = strategy.reachable_savings
    assert reachable is not None and _size(messages) <= budget


async def test_off_the_chain_still_runs_and_the_estimate_is_kept() -> None:
    summarizer, messages, budget, strategy = _merged_once(skip=False)
    await strategy(messages)
    asked = len(summarizer.requests)
    messages[2:2] = _tool_group(99, chars=16 * budget)
    messages[-1:-1] = [m for index in range(_RECORDS, _RECORDS + 4) for m in _record_pair(index)]

    await strategy(messages)

    assert len(summarizer.requests) > asked, "the record work was asked"
    assert strategy.chain_stops_cannot_fit == 0
    assert strategy.reachable_savings is not None, "a host can read the estimate either way"


def test_the_option_is_validated() -> None:
    with pytest.raises(ValueError, match="skip_record_work_that_cannot_fit"):
        _strategy(_Summarizer(), budget=1_000, skip_record_work_that_cannot_fit=1)


_MORE_RECORDS = 24


async def test_a_chain_ended_by_its_deadline_still_reports_what_record_work_could_save() -> None:
    summarizer, messages, budget, strategy = _merged_once(skip=False, attempts=1)
    # The deadline runs out once the first merge is in, whatever the machine's speed.
    setattr(strategy, "_chain_expired", lambda: strategy.records_merged > 0)
    messages.append(Message(role="user", contents=["word " * 4 * budget], message_id="huge"))

    with pytest.raises(CompactionBudgetExceeded):
        await strategy(messages)

    assert strategy.records_merged > 0 and strategy.chain_timeouts > 0, "the premise"
    assert len(summarizer.requests) == len(summarizer.merges), "the deadline left no rewrite"
    assert strategy.reachable_savings is not None


async def test_a_fold_that_makes_room_lets_the_rewrites_run() -> None:
    summarizer, messages, budget, strategy = _merged_once(attempts=1)
    await strategy(messages)
    asked = len(summarizer.requests)
    padding = _tool_group(99, chars=16 * budget)
    messages[2:2] = padding
    messages[-1:-1] = [
        m for index in range(_RECORDS, _RECORDS + _MORE_RECORDS) for m in _record_pair(index)
    ]
    folded: list[int] = []

    async def fold(messages: list[Message]) -> bool:
        # A fold that takes the unrecorded exchange out, leaving the records just over.
        for message in padding:
            set_excluded(message, excluded=True)
        folded.append(_size(messages))
        return True

    setattr(strategy, "_merge_user_summaries", fold)
    # The test summarizer's rewrite drops values, so it is refused and the prompt stays over.
    with pytest.raises(CompactionBudgetExceeded):
        await strategy.compact_before(messages, options={})

    rewrites = [
        b for p, b in summarizer.requests[asked:] if _base_prompt(p) != strategy.merge_prompt
    ]
    assert strategy.chain_stops_cannot_fit == 1, "the premise: the merges were skipped"
    assert folded and folded[0] > budget, "the premise: the fold left the prompt over"
    assert rewrites, "the prompt the fold left could fit, so the rewrite was asked"


async def test_held_record_rewrites_are_skipped_too() -> None:
    strategy, work, messages, model, _ = await merging_two()
    strategy._skip_unfittable = True  # pyright: ignore[reportPrivateUsage]
    strategy._best_record_shrink = 0.01  # pyright: ignore[reportPrivateUsage]
    token = strategy._request_budget.set(_size(messages) // 2)  # pyright: ignore[reportPrivateUsage]
    try:
        with pytest.raises(CompactionBudgetExceeded):
            await asyncio.wait_for(strategy(messages), 5)
    finally:
        strategy._request_budget.reset(token)  # pyright: ignore[reportPrivateUsage]
        await work.close()

    assert not [b for p, b in model.requests if _base_prompt(p) != strategy.merge_prompt]
    assert strategy.chain_stops_cannot_fit == 1, "counted once for the chain"


async def test_each_shrink_a_pass_can_make_is_counted() -> None:
    """Two harder rewrites can fit what one cannot: the second rewrites the first's output."""
    messages = _history(_RECORDS)
    shrink = 0.2
    probe = _strategy(_Summarizer(), budget=1, harder_attempts=2)
    probe._best_record_shrink = shrink  # pyright: ignore[reportPrivateUsage]
    probe.harder_attempts = 1
    once = probe._estimate_reachable(messages, merges=False, seconds=None)  # pyright: ignore[reportPrivateUsage]
    probe.harder_attempts = 2
    twice = probe._estimate_reachable(messages, merges=False, seconds=None)  # pyright: ignore[reportPrivateUsage]
    assert once is not None and twice is not None and once < twice < 2 * once
    strategy = _strategy(
        _Summarizer(),
        budget=_size(messages) - twice,
        harder_attempts=2,
        skip_record_work_that_cannot_fit=True,
    )
    strategy._best_record_shrink = shrink  # pyright: ignore[reportPrivateUsage]

    assert not strategy._records_cannot_fit(messages)  # pyright: ignore[reportPrivateUsage]
    strategy.harder_attempts = 1
    assert strategy._records_cannot_fit(messages)  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize("policy", ["shed", "raise"])
async def test_records_before_retained_reasoning_count_as_the_record_work_would_see_them(
    policy: str,
) -> None:
    """Under "shed" an over-budget chain edits in front of retained reasoning; under "raise" not."""
    messages = _history(_RECORDS)
    messages[-1:-1] = [
        Message(role="assistant", contents=[Content.from_text_reasoning(text="thinking")]),
        Message(role="assistant", contents=["Noted."], message_id="noted"),
    ]
    strategy = _strategy(_Summarizer(), budget=1, policy=policy)
    strategy._best_record_shrink = 0.5  # pyright: ignore[reportPrivateUsage]

    reachable = strategy._estimate_reachable(messages, merges=True, seconds=None)  # pyright: ignore[reportPrivateUsage]

    assert reachable is not None
    assert (reachable > 0) is (policy == "shed")


async def test_a_best_case_that_fits_by_part_of_a_token_runs() -> None:
    """The estimate is rounded up: it is the most the work could save, so a near tie runs."""
    messages = _history(_RECORDS)
    probe = _strategy(_Summarizer(), budget=1)
    probe._best_record_shrink = 1.0  # pyright: ignore[reportPrivateUsage]
    records = probe._estimate_reachable(messages, merges=True, seconds=None)  # pyright: ignore[reportPrivateUsage]
    assert records is not None and records > 1
    shrink = (records // 2 + 0.5) / records
    strategy = _strategy(
        _Summarizer(),
        budget=_size(messages) - (records // 2 + 1),
        harder_attempts=1,
        skip_record_work_that_cannot_fit=True,
    )
    strategy._best_record_shrink = shrink  # pyright: ignore[reportPrivateUsage]

    assert not strategy._records_cannot_fit(messages)  # pyright: ignore[reportPrivateUsage]


_LONG = 600.0


@pytest.mark.parametrize("batches", [1, 3])
async def test_rewrites_count_only_the_batches_there_is_time_for(batches: int) -> None:
    messages = _history(_RECORDS)
    strategy = _strategy(_Summarizer(), budget=100_000, harder_attempts=1)
    strategy.record_merge_max_records = 2
    strategy.record_request_input_tokens = 100_000
    strategy._best_record_shrink = 0.5  # pyright: ignore[reportPrivateUsage]
    everything = strategy._estimate_reachable(messages, merges=False, seconds=None)  # pyright: ignore[reportPrivateUsage]
    assert everything is not None
    if batches > 1:
        strategy._fastest_rewrite = _LONG / batches  # pyright: ignore[reportPrivateUsage]

    reachable = strategy._estimate_reachable(messages, merges=False, seconds=_LONG)  # pyright: ignore[reportPrivateUsage]

    # The records differ by the digits of their index alone.
    assert reachable is not None
    assert reachable == pytest.approx(everything * batches * 2 / _RECORDS, rel=0.01)


async def test_rewrites_are_read_off_rewrites_once_one_was_accepted() -> None:
    messages = _history(_RECORDS)
    strategy = _strategy(_Summarizer(), budget=1, harder_attempts=1)
    strategy._best_record_shrink = 0.8  # pyright: ignore[reportPrivateUsage]
    before = strategy._estimate_reachable(messages, merges=False, seconds=None)  # pyright: ignore[reportPrivateUsage]
    strategy._best_rewrite_shrink = 0.2  # pyright: ignore[reportPrivateUsage]
    after = strategy._estimate_reachable(messages, merges=False, seconds=None)  # pyright: ignore[reportPrivateUsage]

    assert before is not None and after is not None
    assert after == pytest.approx(before / 4, abs=1)


@pytest.mark.parametrize("one_batch_fits", [True, False])
async def test_a_pass_rewrites_only_when_the_batches_it_has_time_for_can_fit(
    one_batch_fits: bool, caplog: pytest.LogCaptureFixture
) -> None:
    """All four records together could close the larger gap; the one pair there is time for not."""
    strategy, work, messages, model, _ = await merging_two()
    strategy._skip_unfittable = True  # pyright: ignore[reportPrivateUsage]
    strategy._best_record_shrink = 0.9  # pyright: ignore[reportPrivateUsage]
    strategy.chain_seconds = _LONG
    size, records = _size(messages), _record_size(messages)
    gap = 50 if one_batch_fits else records * 7 // 10
    token = strategy._request_budget.set(size - gap)  # pyright: ignore[reportPrivateUsage]
    try:
        with caplog.at_level(logging.INFO, logger="maf_compaction._composed"):
            if one_batch_fits:
                await asyncio.wait_for(strategy(messages), 5)
            else:
                with pytest.raises(CompactionBudgetExceeded):
                    await asyncio.wait_for(strategy(messages), 5)
    finally:
        strategy._request_budget.reset(token)  # pyright: ignore[reportPrivateUsage]
        await work.close()

    rewrites = [b for p, b in model.requests if _base_prompt(p) != strategy.merge_prompt]
    assert bool(rewrites) is one_batch_fits
    assert strategy.chain_stops_cannot_fit == (0 if one_batch_fits else 1)
    lines = [record.getMessage() for record in caplog.records]
    assert f"Compaction chain started {gap} tokens over max_input_tokens={size - gap}." in lines
    accepted = [line for line in lines if line.startswith("Compaction accepted a rewrite of 2 ")]
    assert len(accepted) == len(rewrites)


@pytest.mark.parametrize("finishes", ["rewrite", "deadline", "fallback", "failure"])
async def test_an_answer_ready_during_the_chain_is_applied_before_the_next_step(
    finishes: str,
) -> None:
    """The worker finishes during a refused rewrite, the fallback or a held rewrite that fails."""
    strategy, work, messages, _, release = await merging_two()
    strategy.chain_seconds = _LONG
    worker = running(work)
    consolidate, fall_back = strategy._consolidate, strategy._fall_back  # pyright: ignore[reportPrivateUsage]
    merged_at_fallback: list[int] = []
    rewrites: list[int] = []

    async def finish() -> None:
        release.set()
        await worker

    async def refused(*args: Any, **options: Any) -> Any:
        if options.get("operation") != "rewrite":
            return await consolidate(*args, **options)
        rewrites.append(strategy.records_merged)
        if finishes in {"rewrite", "deadline"}:
            await finish()
        if finishes == "deadline":
            strategy._chain_deadline.set(monotonic())  # pyright: ignore[reportPrivateUsage]
        if finishes == "failure" and len(rewrites) == 2:
            await finish()
            return "failed"
        return "rejected"

    async def fallen_back(*args: Any) -> bool:
        merged_at_fallback.append(strategy.records_merged)
        if finishes == "fallback":
            await finish()
        return await fall_back(*args)

    setattr(strategy, "_consolidate", refused)
    setattr(strategy, "_fall_back", fallen_back)
    token = strategy._request_budget.set(_size(messages) - 50)  # pyright: ignore[reportPrivateUsage]
    try:
        await asyncio.wait_for(strategy(messages), 5)
    finally:
        strategy._request_budget.reset(token)  # pyright: ignore[reportPrivateUsage]
        await work.close()

    assert strategy.records_merged == 1, "its answer was applied on the same pass"
    assert len(rewrites) == (2 if finishes == "failure" else 1), "its records were not rewritten"
    if finishes in {"rewrite", "deadline"}:
        assert 0 not in merged_at_fallback, "nor was narration shed first"


async def test_a_spent_deadline_does_not_stop_a_ready_answer() -> None:
    strategy, work, messages, _, release = await merging_two()
    release.set()
    await running(work)
    apply = strategy._apply_ready_merges  # pyright: ignore[reportPrivateUsage]
    expired: list[bool] = []

    async def applied(messages: list[Message], *, over: bool) -> bool:
        expired.append(strategy._chain_expired())  # pyright: ignore[reportPrivateUsage]
        return await apply(messages, over=over)

    setattr(strategy, "_apply_ready_merges", applied)
    token = strategy._chain_deadline.set(monotonic())  # pyright: ignore[reportPrivateUsage]
    try:
        assert strategy._chain_expired()  # pyright: ignore[reportPrivateUsage]
        assert await strategy._take_ready_answers(messages)  # pyright: ignore[reportPrivateUsage]
    finally:
        strategy._chain_deadline.reset(token)  # pyright: ignore[reportPrivateUsage]
        await work.close()

    assert expired == [False]
    assert strategy.records_merged == 1
