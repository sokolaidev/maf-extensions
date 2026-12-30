"""How long a compaction pass spent in each of its stages.

A pass over a long conversation can take minutes with no model request in it. The pass's log
line names the stages that took measurable time, so a host reads from its log where a pass
went, without replaying the conversation under a profiler.

The replay stage's time goes to walking the accepted record edits, so the line also counts
what those walks did: see :class:`WalkCount`.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from time import monotonic
from typing import Final

#: Decimal places a duration is logged to; a stage that rounds to zero is left out.
_DECIMALS: Final[int] = 1


class PassStage(StrEnum):
    """The stages of a pass, in the order a pass reaches them and a line names them."""

    #: Reading the list as the host handed it.
    HANDED = "handed"
    #: Fitting a carried or stored view to that list.
    RESUME = "resume"
    #: Normalizing artifacts, grouping messages and counting tokens.
    PREPARE = "prepare"
    #: Putting back what earlier passes decided.
    REPLAY = "replay"
    #: The superseded-resource stage.
    SUPERSEDED = "superseded"
    HOST = "host"
    #: The record phase.
    RECORDS = "records"
    #: The user-turn phase, and measuring what the record phase left for it.
    USER_TURNS = "user_turns"
    #: The last-resort chain, the model requests it waits for included.
    CHAIN = "chain"
    #: The closing budget check and what it sheds.
    BUDGET = "budget"
    #: Digesting the decisions a stored view is bound to.
    DECISIONS = "decisions"
    #: Capturing the list the pass left, for the next pass to continue from.
    CARRY = "carry"


class WalkCount(StrEnum):
    """What a pass's walks of the accepted record edits did, in the order a line names them.

    Each but the first and :attr:`INDEXED` is a count of edits, summed over the pass's walks.
    """

    #: Walks of the journal. A replay made on copies first and then on the list is two.
    WALKS = "walks"
    #: Edits the journal held as each walk began: a pass can accept more after its walks.
    EDITS = "edits"
    #: Copies of the list made to index what each reshape writes, with excluded records put back.
    INDEXED = "indexed"
    #: Skipped: a record the edit needs is held by another edit's output.
    HELD = "held"
    #: Skipped: none of the edit's member records is on the list to match.
    UNAVAILABLE = "unavailable"
    #: Skipped: one of the edit's member records is gone, so its window cannot match.
    GONE = "gone"
    #: Not compared: a later merge on the same lineage replaces the same records with the same
    #: text. Counted after the three skips above, so it is an edit a walk would have compared.
    REPEATED = "repeated"
    #: Not compared: another record stands between the merge's own, so its window cannot match.
    #: Counted after the skips above.
    SEPARATED = "separated"
    #: Edits for which a copy of the list was staged to rebuild the window they were made on.
    STAGED = "staged"
    #: Edits whose captured shedding changed the list or its staged copy.
    SHED = "shed"
    #: Edits compared against the list, after the skips above or as one of a batch of merges.
    TRIED = "tried"
    #: Edits not found as the list stood, for which a copy of it was made to look again with
    #: the records an earlier edit had excluded put back.
    RECOVERED = "recovered"
    #: Edits with no window key whose window was found by their records alone, and given one.
    REKEYED = "rekeyed"
    #: Edits whose window was found.
    MATCHED = "matched"
    #: Records and notes set aside for an edit whose place was not found afterwards, put
    #: back before the newest request.
    UNANCHORED = "unanchored"


def walk_summary(counts: Counter[WalkCount]) -> str:
    """What the walks did as a log line carries it: the walks, the edits, each count above zero.

    Nothing for a pass that made no walk or whose walks had no edit to go through.
    """
    if not counts[WalkCount.EDITS]:
        return ""
    always = (WalkCount.WALKS, WalkCount.EDITS)
    return " ".join(
        f"{count.value}={counts[count]}" for count in WalkCount if count in always or counts[count]
    )


#: Unmatched edits a line names before it counts the rest.
WALK_MISSES_NAMED: Final[int] = 40


@dataclass
class WalkMiss:
    """One record edit a pass's walks compared against the list and did not find.

    Counts and flags only, as the last walk that tried it saw them: nothing of what a record
    or a message says.
    """

    #: ``merge`` or ``reshape``.
    kind: str
    #: Records the edit replaced.
    records: int
    #: Of the records' fingerprints the edit keeps, how many the list held, included or
    #: excluded by something a staged copy releases.
    present: int
    #: The distinct fingerprints the edit keeps. The rest of them were records a merge had replaced.
    members: int
    #: The edit holds a window key.
    keyed: bool
    #: It was compared on a staged copy of the list, not the list itself.
    staged: bool
    #: It was compared again with those of its records that merges had replaced put back. A
    #: copy made to look for them that found none of its own is not a second comparison.
    released: bool
    #: Walks of the pass that tried it.
    tries: int = 1
    #: Why the first comparison did not find it, as counts; empty when it cannot be said.
    why: str = ""


def walk_misses_summary(misses: dict[int, WalkMiss], edits: int) -> str:
    """The edits a pass tried and did not find, as its log line names them; nothing for none.

    Each as its journal position, ``kind:records``, ``present/members`` and its flags
    (``k`` keyed, ``s`` staged, ``r`` released, ``-`` for none), ``xN`` when more than one
    walk tried it, and why it was not found. After :data:`WALK_MISSES_NAMED` of them the rest
    are counted.
    """
    if not misses:
        return ""
    named: list[str] = []
    for position in sorted(misses)[:WALK_MISSES_NAMED]:
        miss = misses[position]
        flags = "".join(
            flag
            for flag, held in (("k", miss.keyed), ("s", miss.staged), ("r", miss.released))
            if held
        )
        again = f" x{miss.tries}" if miss.tries > 1 else ""
        why = f" {miss.why}" if miss.why else ""
        named.append(
            f"{position} {miss.kind}:{miss.records} {miss.present}/{miss.members} "
            f"{flags or '-'}{again}{why}"
        )
    more = len(misses) - len(named)
    return f"{len(misses)} of {edits}: " + ", ".join(named) + (f", +{more} more" if more else "")


def format_seconds(seconds: float) -> str:
    """A duration as a log line carries it."""
    return f"{seconds:.{_DECIMALS}f}"


class PassSeconds:
    """The seconds one pass spent in each stage, from the moment this is made.

    A stage entered inside another takes its time away from the outer one, so the stages never
    count a moment twice and their sum is at most the total. Stages are entered and left on
    the pass's own task.
    """

    def __init__(self, clock: Callable[[], float] = monotonic) -> None:
        self._clock = clock
        self._began = clock()
        self._since = self._began
        self._open: list[PassStage] = []
        self._spent: dict[PassStage, float] = {}

    def _settle(self) -> None:
        now = self._clock()
        if self._open:
            stage = self._open[-1]
            self._spent[stage] = self._spent.get(stage, 0.0) + now - self._since
        self._since = now

    @contextmanager
    def stage(self, stage: PassStage) -> Generator[None]:
        """Count what runs inside as ``stage``, a failure's time included."""
        self._settle()
        self._open.append(stage)
        try:
            yield
        finally:
            self._settle()
            self._open.pop()

    def summary(self) -> str:
        """The total so far, then each stage that took measurable time, in pass order."""
        parts = [f"total={format_seconds(self._clock() - self._began)}"]
        for stage in PassStage:
            spent = self._spent.get(stage, 0.0)
            if round(spent, _DECIMALS) > 0:
                parts.append(f"{stage.value}={format_seconds(spent)}")
        return " ".join(parts)
