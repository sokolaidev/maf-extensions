"""The play of a chain's rewrites on record sizes, by the rules the chain asks them by."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest

from maf_compaction._rewrite_estimate import RewriteCost, RewritePlay, RewriteRecord

_SIZE = 100.0
_SHARE = 0.5


def _records(count: int, *, held: tuple[int, ...] = (), earlier: int = 0) -> list[RewriteRecord]:
    return [
        RewriteRecord(
            sent=_SIZE,
            body=_SIZE,
            earlier=index < earlier,
            held=index in held,
            left_out=index in held,
            source=index,
        )
        for index in range(count)
    ]


def _play(records: list[RewriteRecord], **options: Any) -> tuple[RewritePlay, list[Any]]:
    """A play that fits by body size alone, and each request it made: attempt and sources."""
    asked: list[Any] = []
    limit = options.pop("limit", 10_000)
    limits = options.pop("limits", {})

    def fits(run: list[RewriteRecord], attempt: int) -> bool:
        return sum(record.body for record in run) <= limits.get(attempt, limit)

    def cost(batch: list[RewriteRecord], attempt: int) -> RewriteCost | None:
        request = attempt, tuple(record.source for record in batch)
        if request in refused:
            return None
        asked.append(request)
        return each

    refused, each = options.pop("refused", ()), options.pop("cost", RewriteCost(1))
    settings: dict[str, Any] = {
        "attempts": 1,
        "share": _SHARE,
        "starts": 99,
        "most": 2,
        "reads": 9_999,
    } | options
    return RewritePlay(records, fits=fits, cost=cost, **settings), asked


def test_the_free_batch_comes_first_and_then_the_held_ones() -> None:
    play, asked = _play(_records(6, held=(0, 1, 4)))

    saved = play.run(first=None, attempt=1, held=True)

    # The last held batch takes in the free record behind it.
    assert asked == [(1, (2, 3)), (1, (0, 1)), (1, (4, 5))]
    assert saved == 6 * _SIZE * _SHARE


def test_without_later_rewrites_only_the_free_batch_is_asked() -> None:
    play, asked = _play(_records(6))

    assert play.run(first=None, attempt=1, held=False) == 2 * _SIZE * _SHARE
    assert asked == [(1, (0, 1))]


def test_every_attempt_takes_a_start() -> None:
    play, asked = _play(_records(4, held=(2, 3)), attempts=2, starts=2)

    play.run(first=None, attempt=1, held=True)

    assert asked == [(1, (0, 1)), (2, (None,))]


def test_an_attempt_after_an_accepted_one_is_handed_the_new_record_at_its_new_size() -> None:
    play, asked = _play(_records(4), attempts=2)

    saved = play.run(first=None, attempt=1, held=False)

    assert asked == [(1, (0, 1)), (2, (None, 2))]
    assert saved == (2 * _SIZE + 2 * _SIZE) * _SHARE


def test_a_held_batch_counts_what_an_earlier_one_left_and_not_what_it_absorbed() -> None:
    """Attempt two takes record 2 in, so the next batch starts at 3 and no record counts twice."""
    play, asked = _play(_records(5, held=(0, 1, 2, 3, 4)), attempts=2)

    play.run(first=0, attempt=1, held=True)

    assert asked == [(1, (0, 1)), (2, (None, 2)), (1, (3, 4)), (2, (None,))]


def test_a_batch_and_its_refill_stay_on_one_side_of_the_turn() -> None:
    play, asked = _play(_records(4, earlier=2), attempts=2)

    play.run(first=None, attempt=1, held=False)

    assert asked == [(1, (0, 1)), (2, (None,))]


def test_an_attempt_that_fits_no_record_takes_no_start() -> None:
    play, asked = _play(_records(2), attempts=2, starts=1, limits={1: 10})

    assert play.run(first=None, attempt=1, held=False) == 2 * _SIZE * _SHARE
    assert asked == [(2, (0, 1))]


def test_a_refused_batch_takes_no_start_and_the_next_one_follows_it() -> None:
    play, asked = _play(_records(4, held=(0, 1, 2, 3)), starts=1, refused=[(1, (0, 1))])

    play.run(first=0, attempt=1, held=True)

    assert asked == [(1, (2, 3))]


@pytest.mark.parametrize("first", [None, 0])
def test_the_current_batch_goes_on_from_its_attempt_and_later_ones_start_over(
    first: int | None,
) -> None:
    play, asked = _play(_records(4, held=(2, 3)), attempts=2)

    play.run(first=first, attempt=2, held=True)

    assert asked == [(2, (0, 1)), (1, (2, 3)), (2, (None,))]


def test_a_record_the_chain_wrote_is_not_asked_for_that_attempt_again() -> None:
    records = _records(2)
    records[0].spent = 1
    play, asked = _play(records, attempts=2)

    play.run(first=None, attempt=1, held=False)

    assert asked == [(2, (0, 1))]


def _sizes_read(fits: Callable[[int], bool], **options: Any) -> tuple[list[int], int]:
    """The runs a play sized its one batch from, and the records that batch took."""
    seen: list[int] = []
    taken: list[int] = []

    def fitting(run: list[RewriteRecord], _: int) -> bool:
        seen.append(len(run))
        return fits(len(run))

    def cost(batch: list[RewriteRecord], _: int) -> RewriteCost:
        taken.append(len(batch))
        return RewriteCost(1)

    play = RewritePlay(
        _records(50),
        attempts=1,
        share=_SHARE,
        starts=1,
        most=None,
        fits=fitting,
        cost=cost,
        reads=9_999,
        **options,
    )
    play.run(first=None, attempt=1, held=False)
    return seen, taken[0]


def test_a_batch_is_sized_from_few_more_records_than_could_fit() -> None:
    seen, taken = _sizes_read(lambda count: count <= 2)

    assert taken == 2
    assert max(seen) <= 4


def test_a_batch_is_found_as_the_sender_finds_it_though_a_shorter_one_does_not_fit() -> None:
    assert _sizes_read(lambda count: count == 3)[1] == 3


@pytest.mark.parametrize(("starts", "asked"), [(2, 0), (3, 1), (7, 2)])
def test_a_rewrite_counts_only_with_time_for_every_wave(starts: int, asked: int) -> None:
    """One started without it runs out of time, and nothing is asked after it."""
    play, _ = _play(_records(6, held=tuple(range(6))), starts=starts, cost=RewriteCost(3))

    assert play.run(first=0, attempt=1, held=True) == asked * 2 * _SIZE * _SHARE
    assert play.starts == 0


def test_a_record_an_attempt_was_spent_on_ends_the_batch_for_that_attempt_only() -> None:
    records = _records(3)
    records[1].spent = 1
    play, asked = _play(records, attempts=2, most=3)

    play.run(first=None, attempt=1, held=False)

    # The last is the second attempt had the first been refused.
    assert asked == [(1, (0,)), (2, (None, 1, 2)), (2, (0, 1, 2))]


def test_what_the_free_batch_absorbed_is_gone_for_a_held_batch_in_front_of_it() -> None:
    play, asked = _play(_records(3, held=(0,)), most=3)

    play.run(first=None, attempt=1, held=True)

    assert asked == [(1, (1, 2)), (1, (0,))]


def test_each_part_of_an_answer_is_a_record_of_the_next_batch() -> None:
    play, asked = _play(_records(4, held=(0, 1, 2, 3)), attempts=2, cost=RewriteCost(1, parts=2))

    saved = play.run(first=None, attempt=1, held=True)

    assert asked == [(1, (0, 1)), (2, (None, None)), (1, (2, 3)), (2, (None, None))]
    assert saved == 2 * (2 * _SIZE + _SIZE) * _SHARE


def test_sizing_batches_no_request_can_hold_ends_as_not_known() -> None:
    play, asked = _play(_records(50, held=tuple(range(50))), most=None, limit=1, reads=5_000)

    assert play.run(first=None, attempt=1, held=True) is None
    assert not asked


def test_a_record_an_attempt_was_spent_on_ends_the_batch_right_behind_a_rewrite_too() -> None:
    records = _records(3)
    records[2].spent = 2
    play, asked = _play(records, attempts=2, most=3)

    play.run(first=None, attempt=1, held=False)

    assert asked == [(1, (0, 1)), (2, (None,))]


def test_a_refusal_counts_when_it_leaves_room_an_accepted_answer_would_fill() -> None:
    """Attempt one fits one record, and its two parts would be all that attempt two takes."""
    play, asked = _play(
        _records(2), attempts=2, starts=2, cost=RewriteCost(1, parts=2), limits={1: _SIZE}
    )

    saved = play.run(first=None, attempt=1, held=False)

    assert asked == [(1, (0,)), (2, (None, None)), (2, (0, 1))]
    assert saved == 2 * _SIZE * _SHARE
    assert play.starts == 0


@pytest.mark.parametrize("first", [None, 0])
def test_each_outcome_keeps_its_own_time_for_the_batches_behind_it(first: int | None) -> None:
    """The refusal saves more on the first batch and leaves less time for the second."""
    records = _records(4, held=(2,) if first is None else (0, 2))
    records[0].sent = records[1].sent = 120
    records[2].sent = records[3].sent = 200

    def cost(batch: list[RewriteRecord], attempt: int) -> RewriteCost:
        untouched = [record.source for record in batch]
        return RewriteCost(2 if (attempt, untouched) == (2, [0, 1]) else 1, parts=2)

    def fits(run: list[RewriteRecord], attempt: int) -> bool:
        return len(run) <= attempt

    def play(starts: int) -> float | None:
        return RewritePlay(
            [replace(record) for record in records],
            attempts=2,
            share=_SHARE,
            starts=starts,
            most=2,
            fits=fits,
            cost=cost,
            reads=9_999,
        ).run(first=first, attempt=1, held=True)

    # The first batch saves 90 in two starts when accepted, 120 in three when refused first. The
    # second saves 100 in one start, and 200 in two when refused first.
    assert play(2) == 90
    assert play(3) == 90 + 100
    assert play(4) == 90 + 200
    assert play(5) == 120 + 200
