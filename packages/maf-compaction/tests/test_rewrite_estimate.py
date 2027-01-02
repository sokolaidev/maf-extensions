"""The play of a chain's rewrites on record sizes, by the rules the chain asks them by."""

from __future__ import annotations

from typing import Any

import pytest

from maf_compaction._rewrite_estimate import RewritePlay, RewriteRecord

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

    def size(run: list[RewriteRecord], attempt: int) -> int:
        total, count = 0.0, 0
        for record in run:
            total += record.body
            if total > limits.get(attempt, limit):
                break
            count += 1
        return count

    def asks(batch: list[RewriteRecord], attempt: int) -> bool:
        request = attempt, tuple(record.source for record in batch)
        if request in refused:
            return False
        asked.append(request)
        return True

    refused = options.pop("refused", ())
    settings: dict[str, Any] = {"attempts": 1, "share": _SHARE, "starts": 99, "most": 2} | options
    return RewritePlay(records, limit=limit, size=size, asks=asks, **settings), asked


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


def test_a_batch_is_sized_from_no_more_records_than_could_fit() -> None:
    seen: list[int] = []

    def size(run: list[RewriteRecord], _: int) -> int:
        seen.append(len(run))
        return len(run) - 1

    play = RewritePlay(
        _records(50),
        attempts=1,
        share=_SHARE,
        starts=1,
        most=None,
        limit=int(2 * _SIZE),
        size=size,
        asks=lambda *_: True,
    )

    play.run(first=None, attempt=1, held=False)

    assert seen == [3], "the two that fit and the one that overfills it"
