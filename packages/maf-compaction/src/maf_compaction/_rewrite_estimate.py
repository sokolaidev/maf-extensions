"""What the rewrites a last-resort chain has left could save, by playing them out on sizes."""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Callable
from dataclasses import dataclass, field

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
    #: The last attempt already asked on the batch it replaced.
    spent: int = 0


@dataclass
class RewritePlay:
    """The rewrites left to a chain, each asked when its turn comes and saving ``share``.

    ``fits`` says whether one request of an attempt may hold a run, and ``waves`` how many waves of
    requests the chain would send for that attempt on a batch: zero for one refused before, for
    example. ``starts`` is how many waves there is time for.
    """

    records: list[RewriteRecord]
    attempts: int
    share: float
    starts: float
    most: int | None
    fits: Callable[[list[RewriteRecord], int], bool]
    waves: Callable[[list[RewriteRecord], int], int]
    saved: float = 0.0
    #: The records an attempt was spent on before the batch being played.
    _spent: list[int] = field(default_factory=list[int], init=False)

    def run(self, *, first: int | None, attempt: int, held: bool) -> float:
        """Return the tokens saved from ``attempt`` of the current batch to the last rewrite.

        Without ``first`` the current batch is the oldest run nothing holds. With it, the later
        rewrites have reached that record. ``held`` says whether the chain makes those at all.
        """
        self._find_spent()
        cursor = first or 0
        if first is None:
            free = [not record.held for record in self.records]
            start = next((i for i, is_free in enumerate(free) if is_free), len(free))
            stop = next((i for i in range(start, len(free)) if not free[i]), len(free))
            slot, _ = self._batch(start, stop, attempt)
            # A held batch in front may still take in the record this one left.
            del self.records[start:slot]
            self._find_spent()
        elif attempt > 1:
            _, cursor = self._batch(first, len(self.records), attempt)
        while held and self.starts >= 1 and cursor < len(self.records):
            if self.records[cursor].left_out:
                _, cursor = self._batch(cursor, len(self.records), 1)
            else:
                cursor += 1
        return self.saved

    def _find_spent(self) -> None:
        self._spent = [index for index, record in enumerate(self.records) if record.spent]

    def _batch(self, at: int, stop: int, attempt: int) -> tuple[int, int]:
        """Play the attempts from ``attempt`` on the batch at ``at``.

        What a rewrite leaves takes the last place of its batch, and the places before it are not
        read again. Returns that place, or ``at``, and where the next batch is looked for.
        """
        slot = at
        reached: list[int] = []
        accepted = False
        for number in range(attempt, self.attempts + 1):
            size = self._size(slot, stop, number)
            if not size:
                continue
            batch = self.records[slot : slot + size]
            reached.append(size)
            if batch[0].spent >= number or not (waves := self.waves(batch, number)):
                continue
            if waves > self.starts:
                # It is started and runs out of time.
                self.starts = 0
                break
            self.starts -= waves
            sent = sum(record.sent for record in batch)
            self.saved += sent * self.share
            slot += size - 1
            self.records[slot] = RewriteRecord(
                sent=sent * (1 - self.share),
                body=sum(record.body for record in batch) * (1 - self.share),
                earlier=batch[0].earlier,
                spent=number,
            )
            accepted = True
        # A later batch starts at the first record one of the attempts did not reach.
        return slot, slot + 1 if accepted else at + min(reached, default=1)

    def _size(self, at: int, stop: int, number: int) -> int:
        """How many records from ``at`` the request of attempt ``number`` holds."""
        if at >= stop:
            return 0
        end = stop if self.most is None else min(stop, at + self.most)
        side = self.records[at].earlier
        end = bisect_left(self.records, True, at, end, key=lambda record: record.earlier != side)
        end = next(
            (i for i in self._spent if at < i < end and self.records[i].spent >= number), end
        )
        return prefix_extent(
            end - at, lambda count: self.fits(self.records[at : at + count], number)
        )[0]
