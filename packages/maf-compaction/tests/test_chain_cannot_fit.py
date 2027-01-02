"""A chain whose record work could not fit the prompt even at its best skips that work."""

from __future__ import annotations

import asyncio
import json
import logging
from functools import partial
from time import monotonic, time
from types import SimpleNamespace
from typing import Any

import pytest
from agent_framework import Content, Message
from agent_framework._compaction import set_excluded
from test_background_record_merges import _base_prompt, merging_two, running
from test_record_budget import (
    _VALUE,
    _history,
    _record_pair,
    _record_size,
    _size,
    _strategy,
    _Summarizer,
    _tool_group,
    _values,
)

from maf_compaction import CompactionBudgetExceeded
from maf_compaction import _composed as composed_module
from maf_compaction._composed import (
    ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy as Composed,
)
from maf_compaction._record_parts import PartitionSearch, record_parts
from maf_compaction._summary_limiter import SummaryRequestLimiter
from maf_compaction._toolsummary import consolidatable_record_groups, record_bodies
from maf_compaction._usersummary import _SummaryProgress  # pyright: ignore[reportPrivateUsage]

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
    probe = _strategy(_Summarizer(), budget=100_000, harder_attempts=2)
    probe.record_request_input_tokens = 100_000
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
    strategy.record_request_input_tokens = 100_000
    strategy.user_turns.max_summary_input_tokens = 100_000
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
        skip_record_work_that_cannot_fit=True,
    )
    strategy._best_record_shrink = shrink  # pyright: ignore[reportPrivateUsage]

    assert not strategy._records_cannot_fit(messages, merges=True)  # pyright: ignore[reportPrivateUsage]


_LONG = 600.0
_SHRINK = 0.5


def _timed(*, attempts: int = 1, starts: int = 1, held: int | None = None) -> tuple[Any, Any]:
    """A strategy with time to start ``starts`` rewrites, and its estimate over the history.

    ``held`` has a background merge hold every record from there on.
    """
    messages = _history(_RECORDS)
    strategy = _strategy(_Summarizer(), budget=100_000, harder_attempts=attempts)
    strategy.record_merge_max_records = 2
    strategy.record_request_input_tokens = 100_000
    strategy._best_record_shrink = _SHRINK  # pyright: ignore[reportPrivateUsage]
    strategy._fastest_rewrite = _LONG / starts  # pyright: ignore[reportPrivateUsage]
    if held is not None:
        ends = [int(g["end_index"]) for g in consolidatable_record_groups(messages)[held:]]
        background: Any = SimpleNamespace(held_records=lambda _: frozenset(ends), defer_merges=True)
        strategy._background = background  # pyright: ignore[reportPrivateUsage]

    def estimate(first: int | None = None, attempt: int = 1) -> float:
        """The savings counted, in whole records of the history."""
        reachable = strategy._estimate_reachable(  # pyright: ignore[reportPrivateUsage]
            messages, merges=False, seconds=_LONG, first=first, attempt=attempt
        )
        assert reachable is not None
        return reachable / (_record_size(messages) / _RECORDS)

    return strategy, estimate


@pytest.mark.parametrize(
    ("attempts", "starts", "held", "first", "records"),
    [
        pytest.param(1, 3, None, None, 2 * _SHRINK, id="without a worker one batch is asked"),
        pytest.param(1, 3, 2, None, 6 * _SHRINK, id="then the held ones while there is time"),
        pytest.param(1, 1, 2, None, 2 * _SHRINK, id="but none the deadline leaves out"),
        pytest.param(1, 9, 2, _RECORDS - 2, 2 * _SHRINK, id="nor one behind the cursor"),
        pytest.param(2, 1, None, None, 2 * _SHRINK, id="a second attempt needs its own time"),
        pytest.param(
            2, 2, None, None, 2 * _SHRINK + (2 * (1 - _SHRINK) + 1) * _SHRINK, id="two attempts"
        ),
    ],
)
async def test_rewrites_count_only_the_requests_the_chain_would_start(
    attempts: int, starts: int, held: int | None, first: int | None, records: float
) -> None:
    _, estimate = _timed(attempts=attempts, starts=starts, held=held)

    assert estimate(first) == pytest.approx(records, rel=0.02)


async def test_an_attempt_refused_on_a_batch_is_not_counted() -> None:
    strategy, estimate = _timed(held=2)
    with_it = estimate()
    messages = _history(_RECORDS)
    groups, bodies = strategy._bounded_records(messages, strategy.rewrite_prompt(1), first=0)
    policy = composed_module._digest(json.dumps([strategy.rewrite_prompt(1)]))  # pyright: ignore[reportPrivateUsage]
    request = strategy._record_request(
        messages,
        groups,
        composed_module._numbered_records(bodies),  # pyright: ignore[reportPrivateUsage]
        policy,
    )
    strategy._refused_rewrites[request.refusal] = 1

    strategy._fastest_rewrite = _LONG / _RECORDS
    everything = estimate()

    assert with_it == pytest.approx(2 * _SHRINK, rel=0.02)
    assert everything == pytest.approx((_RECORDS - 2) * _SHRINK, rel=0.02)


async def test_the_estimate_is_read_once_when_nothing_is_skipped_by_it() -> None:
    strategy, work, messages, _, _ = await merging_two()
    strategy._best_record_shrink = _SHRINK  # pyright: ignore[reportPrivateUsage]
    estimate, read = strategy._estimate_reachable, []  # pyright: ignore[reportPrivateUsage]

    def counted(*args: Any, **options: Any) -> int | None:
        read.append(options)
        return estimate(*args, **options)

    setattr(strategy, "_estimate_reachable", counted)
    token = strategy._request_budget.set(_size(messages) // 2)  # pyright: ignore[reportPrivateUsage]
    try:
        await asyncio.wait_for(strategy(messages), 5)
    finally:
        strategy._request_budget.reset(token)  # pyright: ignore[reportPrivateUsage]
        await work.close()

    assert strategy.record_rewrites > 1, "the premise: a check would run before each"
    assert len(read) == 1, "as the chain ended"


@pytest.mark.parametrize("answered", [True, False])
async def test_only_an_answered_rewrite_is_timed(answered: bool) -> None:
    strategy, work, messages, _, _ = await merging_two()
    ask = strategy._ask_records  # pyright: ignore[reportPrivateUsage]

    async def unsent(*args: Any) -> Any:
        return await ask(*args) if answered else composed_module._RecordAnswer([])  # pyright: ignore[reportPrivateUsage]

    setattr(strategy, "_ask_records", unsent)
    token = strategy._request_budget.set(_size(messages) - 50)  # pyright: ignore[reportPrivateUsage]
    try:
        if answered:
            await asyncio.wait_for(strategy(messages), 5)
        else:
            with pytest.raises(CompactionBudgetExceeded):
                await asyncio.wait_for(strategy(messages), 5)
    finally:
        strategy._request_budget.reset(token)  # pyright: ignore[reportPrivateUsage]
        await work.close()

    assert strategy.record_rewrites > 0
    assert (strategy._fastest_rewrite is not None) is answered  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize("drops", [True, False])
async def test_a_ready_answer_waits_on_a_prompt_that_fits_unless_records_would_be_dropped(
    drops: bool,
) -> None:
    strategy, work, messages, _, release = await merging_two()
    strategy.merge_cache_seconds = _LONG
    strategy.last_call_at = time()
    strategy._drop_records = drops  # pyright: ignore[reportPrivateUsage]
    strategy._over_budget_target = 0.5  # pyright: ignore[reportPrivateUsage]
    release.set()
    await running(work)
    size = _size(messages)
    token = strategy._request_budget.set(size + 10)  # pyright: ignore[reportPrivateUsage]
    # The notices this pass wrote are all that brought the prompt under its budget.
    strategy._band_notice_savings = 20  # pyright: ignore[reportPrivateUsage]
    try:
        changed = await strategy._last_resort(messages)  # pyright: ignore[reportPrivateUsage]
    finally:
        strategy._request_budget.reset(token)  # pyright: ignore[reportPrivateUsage]
        await work.close()

    assert changed is drops
    assert strategy.records_merged == int(drops)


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


@pytest.mark.parametrize("finishes", ["rewrite", "deadline", "fallback", "failure", "held"])
async def test_an_answer_ready_during_the_chain_is_applied_before_the_next_step(
    finishes: str,
) -> None:
    """The worker finishes during a refused rewrite, the fallback or a held rewrite that fails."""
    strategy, work, messages, _, release = await merging_two()
    strategy.chain_seconds = _LONG
    # A second attempt would follow the first, were the answer not taken in between them.
    strategy.harder_attempts = 2 if finishes in {"rewrite", "held"} else 1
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
        if finishes == "held" and len(rewrites) == 3:
            await finish()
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
    asked = {"failure": 2, "held": 3}.get(finishes, 1)
    assert len(rewrites) == asked, "and its records were not rewritten after it"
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
    budget = strategy._request_budget.set(_size(messages) - 50)  # pyright: ignore[reportPrivateUsage]
    try:
        assert strategy._chain_expired()  # pyright: ignore[reportPrivateUsage]
        assert await strategy._take_ready_answers(messages)  # pyright: ignore[reportPrivateUsage]
    finally:
        strategy._request_budget.reset(budget)  # pyright: ignore[reportPrivateUsage]
        strategy._chain_deadline.reset(token)  # pyright: ignore[reportPrivateUsage]
        await work.close()

    assert expired == [False]
    assert strategy.records_merged == 1


async def test_a_second_attempt_that_cannot_fit_alone_is_not_asked() -> None:
    """Both attempts together could have closed the gap; the first is refused."""
    messages = _history(_RECORDS)
    summarizer = _Summarizer()
    strategy = _strategy(
        summarizer, budget=100_000, harder_attempts=2, skip_record_work_that_cannot_fit=True
    )
    strategy.record_merge_max_records = 2
    strategy.record_request_input_tokens = 100_000
    strategy._best_record_shrink = _SHRINK  # pyright: ignore[reportPrivateUsage]
    both = strategy._estimate_reachable(messages, merges=False, seconds=None)  # pyright: ignore[reportPrivateUsage]
    assert both is not None
    token = strategy._request_budget.set(_size(messages) - both)  # pyright: ignore[reportPrivateUsage]
    try:
        assert not strategy._records_cannot_fit(messages)  # pyright: ignore[reportPrivateUsage]
        start = composed_module._ChainStart.take(messages)  # pyright: ignore[reportPrivateUsage]
        await strategy._rewrite_records(messages, start)  # pyright: ignore[reportPrivateUsage]
    finally:
        strategy._request_budget.reset(token)  # pyright: ignore[reportPrivateUsage]

    assert strategy.record_rewrites_rejected == strategy.record_rewrites == 1


async def test_held_batches_are_chosen_again_from_the_oldest_once_an_answer_moved_them() -> None:
    strategy, work, messages, _, _ = await merging_two()
    cursors: list[int] = []

    async def rewrite(messages: list[Message], start: Any, *, first: int) -> bool:
        cursors.append(first)
        strategy._rewrites_interrupted = len(cursors) == 2  # pyright: ignore[reportPrivateUsage]
        strategy._rewrites_stopped = len(cursors) == 3  # pyright: ignore[reportPrivateUsage]
        return False

    setattr(strategy, "_rewrite_records", rewrite)
    setattr(strategy, "_next_held_batch", lambda _, first: (first, 1, 4))
    token = strategy._request_budget.set(_size(messages) - 50)  # pyright: ignore[reportPrivateUsage]
    try:
        start = composed_module._ChainStart.take(messages)  # pyright: ignore[reportPrivateUsage]
        await strategy._rewrite_held_records(messages, start, None)  # pyright: ignore[reportPrivateUsage]
    finally:
        strategy._request_budget.reset(token)  # pyright: ignore[reportPrivateUsage]
        await work.close()

    assert cursors == [0, 1, 0]


@pytest.mark.parametrize("during", ["selection", "last estimate"])
async def test_an_answer_ready_while_the_chain_reads_the_records_is_taken_in(during: str) -> None:
    strategy, work, messages, _, release = await merging_two()
    worker = running(work)
    finished: list[str] = []

    async def finish() -> None:
        release.set()
        await worker
        finished.append(during)

    take, estimate = strategy._take_ready_answers, strategy._estimate_next  # pyright: ignore[reportPrivateUsage]
    fits = strategy._rewrite_target_fits  # pyright: ignore[reportPrivateUsage]
    chosen: list[int] = []
    estimates: list[bool] = []

    def choosing(*args: Any) -> bool:
        chosen.append(strategy.record_rewrites)
        return fits(*args)

    async def taking(messages: list[Message]) -> bool | None:
        # The free batch was asked and the held one is chosen.
        if during == "selection" and len(chosen) == 2 and not finished:
            await finish()
        return await take(messages)

    async def estimating(messages: list[Message]) -> None:
        estimates.append(bool(finished))
        await estimate(messages)
        if during == "last estimate" and not finished:
            await finish()

    setattr(strategy, "_rewrite_target_fits", choosing)
    setattr(strategy, "_take_ready_answers", taking)
    setattr(strategy, "_estimate_next", estimating)
    consolidate = strategy._consolidate  # pyright: ignore[reportPrivateUsage]

    async def refused(*args: Any, **options: Any) -> Any:
        if options.get("operation") != "rewrite":
            return await consolidate(*args, **options)
        return "rejected"

    setattr(strategy, "_consolidate", refused)
    token = strategy._request_budget.set(_size(messages) - 50)  # pyright: ignore[reportPrivateUsage]
    try:
        await asyncio.wait_for(strategy(messages), 5)
    finally:
        strategy._request_budget.reset(token)  # pyright: ignore[reportPrivateUsage]
        await work.close()

    assert finished and strategy.records_merged == 1
    assert strategy.record_rewrites == (1 if during == "selection" else 2)
    assert estimates[-1], "the estimate kept is of the records as the answer left them"


async def test_answers_are_taken_in_until_none_is_ready_after_an_estimate() -> None:
    messages = _history(_RECORDS)
    strategy = _strategy(_Summarizer(), budget=100_000, harder_attempts=0)
    steps: list[str] = []
    # The first one changes no message, as an answer that is not usable.
    answers = [False, True]

    async def take(_: list[Message]) -> bool | None:
        if not steps or steps[0] != "estimate":
            return None
        steps.append("take")
        return answers.pop(0) if answers else None

    async def estimate(_: list[Message]) -> None:
        steps.append("estimate")

    setattr(strategy, "_take_ready_answers", take)
    setattr(strategy, "_estimate_next", estimate)
    token = strategy._request_budget.set(_size(messages) - 50)  # pyright: ignore[reportPrivateUsage]
    try:
        await strategy(messages)
    finally:
        strategy._request_budget.reset(token)  # pyright: ignore[reportPrivateUsage]

    assert steps == ["estimate", "take", "estimate", "take", "estimate", "take"]


async def test_a_later_attempt_is_weighed_as_the_one_it_is() -> None:
    """The held batch's second attempt is left, though nothing holds the record it starts at."""
    strategy, estimate = _timed(attempts=2, starts=9, held=_RECORDS)
    messages = _history(_RECORDS)
    weighed: list[dict[str, Any]] = []

    async def refused(*_: Any, **__: Any) -> str:
        return "rejected"

    def cannot_fit(_: list[Message], **at: Any) -> bool:
        weighed.append(at)
        return True

    assert estimate(_RECORDS - 2) == 0
    assert estimate(_RECORDS - 2, attempt=2) == pytest.approx(2 * _SHRINK, rel=0.02)

    strategy._background = None  # pyright: ignore[reportPrivateUsage]
    setattr(strategy, "_consolidate", refused)
    setattr(strategy, "_records_cannot_fit", cannot_fit)
    token = strategy._request_budget.set(_size(messages) - 50)  # pyright: ignore[reportPrivateUsage]
    try:
        start = composed_module._ChainStart.take(messages)  # pyright: ignore[reportPrivateUsage]
        await strategy._rewrite_records(messages, start, first=0)  # pyright: ignore[reportPrivateUsage]
    finally:
        strategy._request_budget.reset(token)  # pyright: ignore[reportPrivateUsage]

    assert weighed == [{"merges": False, "first": 0, "attempt": 2}]


@pytest.mark.parametrize("outcome", ["accepted", "rejected"])
async def test_a_batch_goes_on_from_its_attempt_after_an_answer_moved_the_records(
    outcome: str,
) -> None:
    """Its records are not handed to the first attempt again, though a merge put one in front."""
    strategy, work, messages, _, release = await merging_two()
    strategy.harder_attempts = 2
    worker = running(work)
    consolidate = strategy._consolidate  # pyright: ignore[reportPrivateUsage]
    asked: list[tuple[str, set[str]]] = []

    async def finishing(*args: Any, **options: Any) -> Any:
        rewrite = options.get("operation") == "rewrite"
        if rewrite and outcome == "rejected":
            options["min_gain_fraction"] = 0.99
        result = await consolidate(*args, **options)
        if rewrite:
            asked.append((options["prompt"], set(_VALUE.findall(options["transcript"]))))
            if len(asked) == 1:
                assert result == outcome, "the premise"
                release.set()
                await worker
        return result

    setattr(strategy, "_consolidate", finishing)
    # Out of reach, so every attempt left is asked.
    token = strategy._request_budget.set(10)  # pyright: ignore[reportPrivateUsage]
    try:
        with pytest.raises(CompactionBudgetExceeded):
            await asyncio.wait_for(strategy(messages), 5)
    finally:
        strategy._request_budget.reset(token)  # pyright: ignore[reportPrivateUsage]
        await work.close()

    assert strategy.records_merged == 1, "the premise: the answer was taken in between"
    first, second = strategy.rewrite_prompt(1), strategy.rewrite_prompt(2)
    attempts = [[prompt for prompt, values in asked if _values(n)[0] in values] for n in range(4)]
    # A batch refused at the second attempt may still be asked as a smaller one.
    assert [prompts[:2] for prompts in attempts[2:]] == [[first, second]] * 2
    assert all(prompts.count(first) == 1 for prompts in attempts)
    if outcome == "accepted":
        assert all(prompts.count(second) <= 1 for prompts in attempts)


@pytest.mark.parametrize(
    ("answers", "taken"),
    [([], None), ([False], False), ([False, True], True), ([True, False], True)],
)
async def test_ready_answers_are_taken_in_until_none_is_left(
    answers: list[bool], taken: bool | None
) -> None:
    """One that becomes ready while an unusable one is checked is not left to the budget steps."""
    messages = _history(_RECORDS)
    strategy = _strategy(_Summarizer(), budget=100_000)
    background: Any = SimpleNamespace(
        merges_ready=lambda: bool(answers),
        writes_ready=lambda: 0,
        held_records=lambda _: frozenset(),
        defer_merges=True,
    )
    strategy._background = background  # pyright: ignore[reportPrivateUsage]

    async def apply(_: list[Message], *, over: bool) -> bool:
        return answers.pop(0)

    setattr(strategy, "_apply_ready_merges", apply)
    token = strategy._request_budget.set(_size(messages) - 50)  # pyright: ignore[reportPrivateUsage]
    try:
        assert await strategy._take_ready_answers(messages) is taken  # pyright: ignore[reportPrivateUsage]
    finally:
        strategy._request_budget.reset(token)  # pyright: ignore[reportPrivateUsage]
    assert not answers


async def test_a_rewrite_in_parts_needs_time_for_each_wave_of_them() -> None:
    strategy, estimate = _timed(starts=1)
    whole = estimate()
    messages = _history(_RECORDS)
    cap = 64
    strategy.user_turns.summary_options = {"max_tokens": cap}
    groups, bodies = strategy._bounded_records(messages, strategy.rewrite_prompt(1))
    policy = composed_module._digest(json.dumps([strategy.rewrite_prompt(1)]))  # pyright: ignore[reportPrivateUsage]
    request = strategy._record_request(
        messages,
        groups,
        composed_module._numbered_records(bodies),  # pyright: ignore[reportPrivateUsage]
        policy,
    )
    assert request.part_limit is not None, "the premise"

    in_waves = estimate()
    strategy._rewrite_wave_size = 1_000
    at_once = estimate()
    strategy._rewrite_wave_size = 1
    parts, key = strategy._request_parts(bodies, strategy.rewrite_prompt(1), "rewrite", request, 1)
    answered = ("Kept.",) * (len(parts) - 1), False
    strategy._partial_answers["rewrite"] = {key: answered}
    resumed = estimate()
    strategy._partial_answers["rewrite"] = {"of other settings": answered}
    not_resumed = estimate()
    strategy._fastest_rewrite = None
    untimed = estimate()

    assert in_waves == not_resumed == 0
    assert whole == at_once == resumed == untimed == pytest.approx(2 * _SHRINK, rel=0.02)


async def test_a_batch_ends_before_a_record_already_rewritten_at_its_attempt() -> None:
    messages = _history(_RECORDS)
    strategy = _strategy(_Summarizer(), budget=100_000, harder_attempts=2)
    strategy.record_merge_max_records = 3
    record = messages[int(consolidatable_record_groups(messages)[1]["end_index"])]
    strategy._rewrites_asked[id(record)] = (record, 1)  # pyright: ignore[reportPrivateUsage]

    sizes = [
        len(
            strategy._bounded_records(  # pyright: ignore[reportPrivateUsage]
                messages, strategy.rewrite_prompt(attempt), attempt=attempt
            )[0]
        )
        for attempt in (1, 2)
    ]

    assert sizes == [1, 3]


@pytest.mark.parametrize("usable", [True, False])
async def test_a_rewrite_waiting_for_capacity_gives_way_to_a_ready_answer(usable: bool) -> None:
    strategy, work, messages, model, release = await merging_two()
    limiter = SummaryRequestLimiter(10_000_000, max_parallel_summary_requests=1)
    strategy.user_turns.summary_limiter = limiter
    asked = len(model.requests)
    if not usable:

        async def unusable(*_: Any) -> bool:
            return False

        setattr(strategy, "_apply_record_answers", unusable)
    worker = running(work)
    chain: asyncio.Future[bool] | None = None
    token = strategy._request_budget.set(_size(messages) - 50)  # pyright: ignore[reportPrivateUsage]
    try:
        async with limiter.request():
            chain = asyncio.ensure_future(strategy(messages))
            async with asyncio.timeout(5):
                while not strategy.record_rewrites and not chain.done():
                    await asyncio.sleep(0.01)
            release.set()
            await worker
            merged = len(model.requests)
        await asyncio.wait_for(chain, 5)
    finally:
        if chain is not None:
            chain.cancel()
        strategy._request_budget.reset(token)  # pyright: ignore[reportPrivateUsage]
        await work.close()

    assert merged == asked + 1, "the premise: only the worker's request was sent meanwhile"
    assert strategy.records_merged == int(usable)
    assert strategy.record_rewrites == len(model.requests) - merged == int(not usable)


def _always_ready(strategy: Any) -> None:
    background: Any = SimpleNamespace(merges_ready=lambda: True, writes_ready=lambda: 0)
    strategy._background = background


async def test_a_request_gives_way_only_until_one_of_its_rewrite_is_sent() -> None:
    strategy = _strategy(_Summarizer(), budget=100_000)
    _always_ready(strategy)
    ask = partial(strategy._ask, prompt="Rewrite.", transcript="A record.", operation="rewrite")  # pyright: ignore[reportPrivateUsage]

    strategy._unsent_rewrite = []  # pyright: ignore[reportPrivateUsage]
    with pytest.raises(composed_module._AnswerReady):  # pyright: ignore[reportPrivateUsage]
        await ask()
    # Its response is being judged, so it is no longer in flight.
    requests = [_SummaryProgress(sent=True)]
    strategy._unsent_rewrite = requests  # pyright: ignore[reportPrivateUsage]
    assert await ask() is not None
    assert requests[1].sent and not requests[1].in_flight
    del requests[0]
    assert await ask() is not None, "a later part is asked though an answer is ready"


async def test_an_answer_that_has_to_wait_does_not_hold_the_rewrite() -> None:
    messages = _history(_RECORDS)
    strategy = _strategy(_Summarizer(), budget=100_000)
    _always_ready(strategy)
    gave_way: list[bool] = []

    async def consolidate(*_: Any, **__: Any) -> str:
        gave_way.append(strategy._unsent_rewrite is not None)  # pyright: ignore[reportPrivateUsage]
        assert len(gave_way) < 3
        if gave_way[-1]:
            raise composed_module._AnswerReady  # pyright: ignore[reportPrivateUsage]
        return "rejected"

    setattr(strategy, "_consolidate", consolidate)
    request: Any = None
    outcome = await strategy._ask_rewrite(messages, [], 1, "Rewrite.", "A record.", request)  # pyright: ignore[reportPrivateUsage]

    assert outcome == "rejected"
    assert gave_way == [True, False]
    assert strategy.record_rewrites == 1


async def test_a_rewrite_in_parts_is_timed_by_the_wave(monkeypatch: pytest.MonkeyPatch) -> None:
    strategy = _strategy(_Summarizer(), budget=100_000)
    clock = iter([0.0, 80.0])

    async def consolidate(*_: Any, **__: Any) -> str:
        strategy._rewrite_waves += 4  # pyright: ignore[reportPrivateUsage]
        strategy._rewrite_responses += 4  # pyright: ignore[reportPrivateUsage]
        return "accepted"

    setattr(strategy, "_consolidate", consolidate)
    monkeypatch.setattr(composed_module, "monotonic", lambda: next(clock))
    request: Any = None
    await strategy._ask_rewrite(_history(1), [], 1, "Rewrite.", "A record.", request)  # pyright: ignore[reportPrivateUsage]

    assert strategy._fastest_rewrite == 20.0  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize(
    ("unfit", "taken", "skips"),
    [
        pytest.param([True], [None], True, id="nothing was ready"),
        pytest.param([True], [True], None, id="an answer changed the prompt"),
        pytest.param([True, False], [False], False, id="an unusable one gave the work back"),
        pytest.param([True, True], [False, None], True, id="or did not"),
        pytest.param([False], [], False, id="it can fit"),
    ],
)
async def test_work_is_skipped_only_when_no_answer_became_ready_during_the_estimate(
    unfit: list[bool], taken: list[bool | None], skips: bool | None
) -> None:
    strategy = _strategy(_Summarizer(), budget=100_000)

    async def take(_: list[Message]) -> bool | None:
        return taken.pop(0)

    setattr(strategy, "_records_cannot_fit", lambda *_, **__: unfit.pop(0))  # pyright: ignore
    setattr(strategy, "_take_ready_answers", take)

    assert await strategy._cannot_fit([]) is skips  # pyright: ignore[reportPrivateUsage]
    assert not unfit and not taken
    assert strategy.chain_stops_cannot_fit == int(skips is True)


def _weighs(strategy: Any, answers: list[bool | None]) -> list[dict[str, Any]]:
    """Have each estimate of a chain end as ``answers`` says, and return what each was of."""
    weighed: list[dict[str, Any]] = []

    async def cannot_fit(_: list[Message], **at: Any) -> bool | None:
        weighed.append(at)
        return answers.pop(0)

    strategy._cannot_fit = cannot_fit
    return weighed


async def test_the_chain_weighs_its_work_again_on_a_prompt_an_answer_changed() -> None:
    messages = _history(_RECORDS)
    strategy = _strategy(_Summarizer(), budget=100_000, harder_attempts=1)
    weighed = _weighs(strategy, [None, True, None, True])
    token = strategy._request_budget.set(_size(messages) // 3)  # pyright: ignore[reportPrivateUsage]
    try:
        assert await strategy._last_resort(messages)  # pyright: ignore[reportPrivateUsage]
    finally:
        strategy._request_budget.reset(token)  # pyright: ignore[reportPrivateUsage]

    assert weighed == [{"merges": True}, {"merges": True}, {}, {}]


async def test_the_held_batches_start_over_when_an_answer_changed_the_prompt() -> None:
    strategy, work, messages, _, _ = await merging_two()
    weighed = _weighs(strategy, [False, None, True])

    async def rewrite(*_: Any, **__: Any) -> bool:
        return False

    setattr(strategy, "_rewrite_records", rewrite)
    setattr(strategy, "_next_held_batch", lambda _, first: (first, 1, 4))  # pyright: ignore
    token = strategy._request_budget.set(_size(messages) - 50)  # pyright: ignore[reportPrivateUsage]
    try:
        start = composed_module._ChainStart.take(messages)  # pyright: ignore[reportPrivateUsage]
        assert await strategy._rewrite_held_records(messages, start, None)  # pyright: ignore[reportPrivateUsage]
    finally:
        strategy._request_budget.reset(token)  # pyright: ignore[reportPrivateUsage]
        await work.close()

    assert [at["first"] for at in weighed] == [0, 1, 0]


async def test_a_batch_is_chosen_again_when_an_answer_came_before_its_second_attempt() -> None:
    messages = _history(_RECORDS)
    strategy = _strategy(_Summarizer(), budget=100_000, harder_attempts=2)
    _weighs(strategy, [None])

    async def refused(*_: Any, **__: Any) -> str:
        strategy._rewrite_responses += 1  # pyright: ignore[reportPrivateUsage]
        return "rejected"

    setattr(strategy, "_consolidate", refused)
    token = strategy._request_budget.set(_size(messages) - 50)  # pyright: ignore[reportPrivateUsage]
    try:
        start = composed_module._ChainStart.take(messages)  # pyright: ignore[reportPrivateUsage]
        assert await strategy._rewrite_records(messages, start)  # pyright: ignore[reportPrivateUsage]
    finally:
        strategy._request_budget.reset(token)  # pyright: ignore[reportPrivateUsage]

    assert strategy._rewrites_interrupted and strategy.record_rewrites == 1  # pyright: ignore[reportPrivateUsage]
    assert strategy._rewrites_deferred, "its second attempt is still to be made"  # pyright: ignore[reportPrivateUsage]


async def test_a_body_several_records_have_is_counted_in_one_part(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    strategy, estimate = _timed()
    body = " ".join(f"word{n}" for n in range(300))
    monkeypatch.setattr(composed_module, "record_bodies", lambda _, groups: [body] * len(groups))  # pyright: ignore
    strategy.user_turns.summary_options = {"max_tokens": 64}
    part = composed_module._record_part_limit(64)  # pyright: ignore[reportPrivateUsage]
    waves = -(-strategy.tokenizer.count_tokens(body) // part)
    strategy._fastest_rewrite = _LONG / waves

    assert waves > 1, "the premise"
    assert estimate() == pytest.approx(2 * _SHRINK, rel=0.02)
    strategy._fastest_rewrite = _LONG / (waves - 1)
    assert estimate() == 0


async def test_an_estimate_that_reads_too_much_rules_nothing_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    strategy, estimate = _timed(held=0)
    strategy.record_merge_max_records = None
    monkeypatch.setattr(composed_module, "_ESTIMATE_READS_PER_RECORD", 8)
    monkeypatch.setattr(composed_module, "fits_summary_input", lambda *_, **__: False)  # pyright: ignore

    assert estimate() == pytest.approx(_RECORDS * _SHRINK, rel=0.02)


async def test_each_estimate_reads_how_many_requests_the_limiter_admits_now() -> None:
    strategy = _strategy(_Summarizer(), budget=100_000)
    admitted, read = [5, 2], []

    def cannot_fit(*_: Any, **__: Any) -> bool:
        read.append(strategy._rewrite_wave_size)  # pyright: ignore[reportPrivateUsage]
        return len(read) < 2

    async def unusable(_: list[Message]) -> bool:
        return False

    setattr(strategy, "_summary_parallelism", lambda: admitted.pop(0))
    setattr(strategy, "_records_cannot_fit", cannot_fit)
    setattr(strategy, "_take_ready_answers", unusable)

    assert await strategy._cannot_fit([]) is False  # pyright: ignore[reportPrivateUsage]
    assert read == [5, 2]


async def test_the_bound_behind_a_merge_counts_what_the_records_take_in_the_prompt() -> None:
    messages = _history(_RECORDS)
    strategy, _ = _timed(starts=1)
    limit = 20
    setattr(strategy, "_record_request_limit", lambda: limit)
    groups = consolidatable_record_groups(messages)
    body = strategy.tokenizer.count_tokens(record_bodies(messages, groups)[0])
    size = _record_size(messages)
    framing = size / _RECORDS / body

    saved = strategy._estimate_reachable(messages, merges=True, seconds=_LONG)

    assert framing > 1.2, "the premise"
    assert saved == pytest.approx(size * _SHRINK + limit * framing * _SHRINK, abs=2)


@pytest.mark.parametrize("kept", [True, False])
async def test_a_rewrite_no_part_can_hold_leaves_its_time_to_others(
    kept: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    strategy, estimate = _timed(starts=1)
    strategy.user_turns.summary_options = {"max_tokens": 1 if not kept else 64}
    if kept:
        strategy._partial_answers["rewrite"] = {"another": (("Kept.",), False)}
        monkeypatch.setattr(composed_module, "record_parts", lambda *_, **__: [])  # pyright: ignore
    else:
        assert composed_module._record_part_limit(1) == 0, "the premise"  # pyright: ignore[reportPrivateUsage]

    assert estimate() == 0


async def test_an_estimate_matches_the_bodies_once_and_leaves_the_partition_searches_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    strategy, estimate = _timed(starts=99, held=0)
    strategy.user_turns.summary_options = {"max_tokens": 64}
    strategy.run_past_limit_factor = None
    strategy._partial_answers["rewrite"] = {"another": (("Kept.",), False)}
    paused = {"the sender's": PartitionSearch()}
    strategy._partition_searches["rewrite"] = dict(paused)
    matched: list[int] = []
    bodies, parts = record_bodies, record_parts
    searched: list[Any] = []

    def matching(messages: list[Message], groups: Any) -> list[str]:
        matched.append(len(groups))
        return bodies(messages, groups)

    def searching(*args: Any, **options: Any) -> list[str]:
        searched.append(options["search"])
        options["search"].links.append((0, 1))
        return parts(*args, **options | {"search": PartitionSearch()})

    monkeypatch.setattr(composed_module, "record_bodies", matching)
    monkeypatch.setattr(composed_module, "record_parts", searching)
    assert estimate() > 0

    assert matched == [_RECORDS]
    assert searched, "the premise: each of them had links to keep"
    assert strategy._partition_searches["rewrite"] == paused
