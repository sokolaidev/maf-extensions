"""What the rewrites a last-resort chain has left could save, by playing them out on sizes."""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Callable
from dataclasses import dataclass
from typing import NamedTuple

from ._summary_input import prefix_extent


@dataclass(slots=True)
class RewriteRecord:
    """A record as the rewrites would find it, or one an earlier counted request would leave."""

    #: Tokens it takes in the prompt, and its body in a request.
    sent: float
    body: float
    #: Whether it ends before the current turn; a batch stays on one side of the turn's start.
    earlier: bool
    #: Whether a background merge holds it, which the chain's first rewrites leave out.
    held: bool = False
    #: Whether a batch of the later rewrites starts here: held, or held when they were left out.
    left_out: bool = False
    #: Its place among the records as they stand; None for one a counted request leaves.
    source: int | None = None
    #: The last attempt already asked on it, or on the batch it replaced.
    spent: int = 0


class RewriteCost(NamedTuple):
    """What one rewrite takes: waves of requests, and the parts its answer is written in."""

    waves: int
    #: Each part's answer is a record of its own.
    parts: int = 1


class _Path(NamedTuple):
    """The rewrites so far: what they saved, and how the batch they are at stands."""

    starts: float
    #: Where the records no rewrite took begin, behind those the rewrites left.
    tail: int
    left: tuple[RewriteRecord, ...] = ()
    saved: float = 0.0
    #: The smallest batch an attempt fitted.
    reached: int | None = None


class _ReadsSpent(Exception):
    """The play read as many records as it may."""


@dataclass
class RewritePlay:
    """The rewrites left to a chain, each asked when its turn comes and saving ``share``.

    ``fits`` says whether one request of an attempt may hold a run, and ``cost`` what the chain
    would spend on that attempt on a batch: None when it would not ask, as for one refused
    before. ``starts`` is how many waves there is time for, and ``reads`` how many records
    ``fits`` may be handed in all.
    """

    records: list[RewriteRecord]
    attempts: int
    share: float
    starts: float
    most: int | None
    fits: Callable[[list[RewriteRecord], int], bool]
    cost: Callable[[list[RewriteRecord], int], RewriteCost | None]
    reads: int

    def run(self, *, first: int | None, attempt: int, held: bool) -> float | None:
        """Return the tokens saved from ``attempt`` of the current batch to the last rewrite.

        Without ``first`` the current batch is the oldest run nothing holds. With it, the later
        rewrites have reached that record. ``held`` says whether the chain makes those at all.
        None when sizing the batches takes more than ``reads``.
        """
        try:
            return self._run(first, attempt, held)
        except _ReadsSpent:
            return None

    def _run(self, first: int | None, attempt: int, held: bool) -> float:
        begin = _Path(self.starts, first or 0)
        self._spent = self._find_spent()
        if first is not None:
            ends = self._outcomes(begin, len(self.records), attempt) if attempt > 1 else [begin]
            return self._best(self._sweep(ends) if held else ends)
        free = [not record.held for record in self.records]
        start = next((i for i, is_free in enumerate(free) if is_free), len(free))
        stop = next((i for i in range(start, len(free)) if not free[i]), len(free))
        ends = self._outcomes(begin._replace(tail=start), stop, attempt)
        if not held:
            return self._best(ends)
        records, swept = self.records, list[_Path]()
        for end in ends:
            # A held batch in front may still take in the records this one left.
            taken = end.tail if end.left else start
            self.records = [*records[:start], *end.left, *records[taken:]]
            self._spent = self._find_spent()
            swept += self._sweep([_Path(end.starts, 0, saved=end.saved)])
        return self._best(swept)

    def _best(self, ends: list[_Path]) -> float:
        best = max(ends, key=lambda end: end.saved)
        self.starts = best.starts
        return best.saved

    def _sweep(self, paths: list[_Path]) -> list[_Path]:
        """Play the batches of the later rewrites from each of ``paths``, each in its own time."""
        ends: list[_Path] = []
        left_out = [index for index, record in enumerate(self.records) if record.left_out]
        waiting: dict[int, list[_Path]] = {}

        def queue(path: _Path) -> None:
            following = bisect_left(left_out, path.tail)
            if path.starts < 1 or following == len(left_out):
                ends.append(path)
            else:
                at = left_out[following]
                waiting.setdefault(at, []).append(_Path(path.starts, at, saved=path.saved))

        for path in paths:
            queue(path)
        while waiting:
            # Batches only move on, so every path to the first one waiting has arrived.
            arrived = waiting.pop(min(waiting))
            arrived.sort(key=lambda path: (path.saved, path.starts), reverse=True)
            starts = 0.0
            for path in arrived:
                # Behind one that saved as much, only one with more time left can end better.
                if path.starts > starts:
                    starts = path.starts
                    for end in self._outcomes(path, len(self.records), 1):
                        queue(end)
        return ends

    def _find_spent(self) -> dict[int, list[int]]:
        """Where the records stand that each attempt was already made on."""
        return {
            number: [index for index, record in enumerate(self.records) if record.spent >= number]
            for number in range(1, self.attempts + 1)
        }

    def _outcomes(self, begin: _Path, stop: int, attempt: int) -> list[_Path]:
        """Play the attempts from ``attempt`` on the batch at ``begin``, and return its ends.

        Each has ``tail`` where the next batch is looked for: behind the records its rewrites
        took, or at the first one an attempt did not reach.
        """
        return [
            end if end.left else end._replace(tail=begin.tail + (end.reached or 1))
            for end in self._follow(begin, stop, attempt)
        ]

    def _follow(self, path: _Path, stop: int, attempt: int) -> list[_Path]:
        """Every end of the attempts from ``attempt`` on that may turn out best.

        An accepted answer can fill the next request with its own parts, where after a refusal a
        shorter prompt has room for more of the untouched records. A refusal is played only then.
        """
        for number in range(attempt, self.attempts + 1):
            size = self._size(path, stop, number)
            if not size:
                continue
            path = path._replace(reached=min(size, path.reached or size))
            batch = self._run_of(path, size)
            if batch[0].spent >= number or (cost := self.cost(batch, number)) is None:
                continue
            if cost.waves > path.starts:
                # It is started and runs out of time.
                return [path._replace(starts=0)]
            refused = path._replace(starts=path.starts - cost.waves)
            sent = sum(record.sent for record in batch)
            part = RewriteRecord(
                sent=sent * (1 - self.share) / cost.parts,
                body=sum(record.body for record in batch) * (1 - self.share) / cost.parts,
                earlier=batch[0].earlier,
                spent=number,
            )
            accepted = refused._replace(
                tail=path.tail + max(0, size - len(path.left)),
                left=(part,) * cost.parts + path.left[size:],
                saved=path.saved + sent * self.share,
            )
            if any(
                self._size(path, stop, later) > size
                for later in range(number + 1, self.attempts + 1)
            ):
                return [
                    end
                    for outcome in (accepted, refused)
                    for end in self._follow(outcome, stop, number + 1)
                ]
            path = accepted
        return [path]

    def _run_of(self, path: _Path, count: int) -> list[RewriteRecord]:
        """The first ``count`` records of a batch: what its rewrites left, then the untouched."""
        rest = max(0, count - len(path.left))
        return [*path.left[:count], *self.records[path.tail : path.tail + rest]]

    def _size(self, path: _Path, stop: int, number: int) -> int:
        """How many records the request of attempt ``number`` holds."""
        left, tail = path.left, path.tail
        if not left and tail >= stop:
            return 0
        end = stop if self.most is None else min(stop, tail + self.most)
        side = (left[0] if left else self.records[tail]).earlier
        end = bisect_left(self.records, True, tail, end, key=lambda record: record.earlier != side)
        # The first record of a batch that was asked before only skips the attempt.
        spent = self._spent[number]
        ahead = bisect_left(spent, tail if left else tail + 1)
        if ahead < len(spent):
            end = min(end, spent[ahead])
        count = len(left) + end - tail
        return prefix_extent(
            count if self.most is None else min(count, self.most),
            lambda size: self._fits(self._run_of(path, size), number),
        )[0]

    def _fits(self, run: list[RewriteRecord], number: int) -> bool:
        self.reads -= len(run)
        if self.reads < 0:
            raise _ReadsSpent
        return self.fits(run, number)
