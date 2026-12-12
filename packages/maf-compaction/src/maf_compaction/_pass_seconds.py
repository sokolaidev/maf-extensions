"""How long a compaction pass spent in each of its stages.

A pass over a long conversation can take minutes with no model request in it. The pass's log
line names the stages that took measurable time, so a host reads from its log where a pass
went, without replaying the conversation under a profiler.
"""

from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import contextmanager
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
