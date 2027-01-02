"""What the rewrites a last-resort chain has left could save, by playing them out on sizes."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass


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

    ``size`` says how many of a run one request of an attempt may hold, and ``asks`` whether the
    chain would send that attempt on a batch: not one refused before, for example.
    """

    records: list[RewriteRecord]
    attempts: int
    share: float
    starts: float
    most: int | None
    limit: int
    size: Callable[[list[RewriteRecord], int], int]
    asks: Callable[[list[RewriteRecord], int], bool]
    saved: float = 0.0

    def run(self, *, first: int | None, attempt: int, held: bool) -> float:
        """Return the tokens saved from ``attempt`` of the current batch to the last rewrite.

        Without ``first`` the current batch is the oldest run nothing holds. With it, the later
        rewrites have reached that record. ``held`` says whether the chain makes those at all.
        """
        cursor = first or 0
        if first is None:
            free = [not record.held for record in self.records]
            start = next((i for i, is_free in enumerate(free) if is_free), len(free))
            stop = next((i for i in range(start, len(free)) if not free[i]), len(free))
            self._batch(start, stop, attempt)
        elif attempt > 1:
            cursor = self._batch(first, len(self.records), attempt)
        while held and self.starts >= 1 and cursor < len(self.records):
            if self.records[cursor].left_out:
                cursor = self._batch(cursor, len(self.records), 1)
            else:
                cursor += 1
        return self.saved

    def _batch(self, at: int, stop: int, attempt: int) -> int:
        """Play the attempts from ``attempt`` on the batch at ``at``; return the next cursor."""
        reached: list[int] = []
        accepted = False
        for number in range(attempt, self.attempts + 1):
            size = self.size(window, number) if (window := self._window(at, stop)) else 0
            if not size:
                continue
            batch = window[:size]
            reached.append(size)
            if batch[0].spent >= number or not self.asks(batch, number):
                continue
            if self.starts < 1:
                break
            self.starts -= 1
            sent = sum(record.sent for record in batch)
            self.saved += sent * self.share
            self.records[at : at + size] = [
                RewriteRecord(
                    sent=sent * (1 - self.share),
                    body=sum(record.body for record in batch) * (1 - self.share),
                    earlier=batch[0].earlier,
                    spent=number,
                )
            ]
            stop -= size - 1
            accepted = True
        # A later batch starts at the first record one of the attempts did not reach.
        return at + (1 if accepted else min(reached, default=1))

    def _window(self, at: int, stop: int) -> list[RewriteRecord]:
        """The records from ``at`` a request could hold, and the one that would overfill it."""
        window: list[RewriteRecord] = []
        body = 0.0
        for index in range(at, stop):
            record = self.records[index]
            if (
                body > self.limit
                or len(window) == self.most
                or record.earlier != self.records[at].earlier
            ):
                break
            window.append(record)
            body += record.body
        return window
