"""Session-owned compaction stacks for agents shared by many conversations."""

from __future__ import annotations

import asyncio
import json
import logging
from collections import Counter, OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable, Generator
from contextlib import AsyncExitStack, contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field
from enum import StrEnum
from functools import partial
from math import isfinite
from time import monotonic
from typing import Any, Final, cast
from uuid import uuid4

from agent_framework import (
    AgentContext,
    AgentMiddleware,
    AgentResponseUpdate,
    AgentSession,
    ChatContext,
    ChatMiddleware,
    ChatResponse,
    CompactionProvider,
    FunctionInvocationContext,
    Message,
    MiddlewareBundle,
    ResponseStream,
    TokenizerProtocol,
)

from ._carryover import (
    CarryDecline,
    LayoutGap,
    _is_transient,  # pyright: ignore[reportPrivateUsage]
)
from ._carryover import logger as _carryover_logger
from ._composed import (
    COVERAGE_ORIGINS_KEY,
    DROPPED_RECORDS_KEY,
    PASS_MODE_PERSISTED,
    REFETCHABLE_EDITS_KEY,
    RESOURCE_EDITS_KEY,
    RESTORED_RECORDS_KEY,
    VIEW_INPUT_DECISIONS,
    VIEW_INPUT_EARLIER,
    VIEW_INPUT_SETTINGS,
    ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
    ViewReleaseReason,
    ViewWriteSkip,
    _RecordMergeWork,  # pyright: ignore[reportPrivateUsage]
    log_view_release,
)
from ._maf_persistence import current_run_identity, identify_run_inputs
from ._offload import off_loop
from ._pass_seconds import format_seconds
from ._persisted_view import (
    CompactedViewStore,
    PersistedViewPart,
    StoredView,
    ViewInvalidationReason,
    ViewKey,
    ViewMetadata,
    ViewPart,
    ViewWriteConflict,
)
from ._repeated_results import is_repeat_key
from ._request import inherit_strategy_settings
from ._summarizer_records import WRITTEN_RECORDS_STATE
from ._toolsummary import (
    DEFAULT_RECORD_TARGET_TOKENS,
    DEFAULT_RESULT_TOKEN_CACHE_BYTES,
    RecallGate,
    RecordDecisions,
    ResultTokenStore,
    ToolResultAnchoredSummarizationCompactionStrategy,
    ToolResultRecallMiddleware,
    _ResultTokenCache,  # pyright: ignore[reportPrivateUsage]
    make_recall_tool,
)
from ._view_digest import layout_text_digest

#: Sessions whose strategy may keep the list its last per-call pass left.
DEFAULT_MAX_CARRIED_VIEWS: Final[int] = 16
#: The newest snapshot schema a stack writes. A reader accepts this one and every one before it.
SNAPSHOT_VERSION: Final[int] = 20
SNAPSHOT_VERSION_WITH_RESTORED_RECORDS: Final[int] = 19
SNAPSHOT_VERSION_WITH_SOURCE_DIGESTS: Final[int] = 18
SNAPSHOT_VERSION_WITH_DROPPED_RECORDS: Final[int] = 17
SNAPSHOT_VERSION_WITH_HOST_EXCLUSIONS: Final[int] = 16
SNAPSHOT_VERSION_WITH_REFETCHABLE_EDITS: Final[int] = 15
SNAPSHOT_VERSION_WITH_REPEATS: Final[int] = 14
SNAPSHOT_VERSION_WITH_WRITTEN_RECORDS: Final[int] = 12
SNAPSHOT_VERSION_WITHOUT_WRITTEN_RECORDS: Final[int] = 11

#: The snapshot key of the session's last model call time, for ``merge_cache_seconds``.
LAST_CALL_AT_STATE: Final[str] = "last_call_at"

#: Set while a provider compacts stored history, in its after phase.
_STORED_PASS: ContextVar[bool] = ContextVar("maf_compaction_stored_pass", default=False)

#: Logged where a turn's stored-history pass is skipped.
STORED_PASS_SKIPPED_LOG: Final[str] = (
    "Compaction stored pass skipped: the stored view is current and the host rebuilds its history"
)

_Strategy = (
    ToolResultAnchoredSummarizationCompactionStrategy
    | ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
)


@dataclass
class CompactionStack:
    """A fresh strategy, gate and recall middleware wired exclusively to each other."""

    strategy: _Strategy
    gate: RecallGate
    middleware: ToolResultRecallMiddleware

    def __post_init__(self) -> None:
        self._record_strategy.bind_recall(self.middleware)

    @property
    def _record_strategy(self) -> ToolResultAnchoredSummarizationCompactionStrategy:
        return (
            self.strategy.tool_results
            if isinstance(
                self.strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
            )
            else self.strategy
        )

    def to_dict(self) -> dict[str, Any]:
        """Snapshot behavioral state without configuration or diagnostic-only counts."""
        composed = isinstance(
            self.strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
        )
        strategy = (
            self.strategy.session_state()
            if isinstance(
                self.strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
            )
            else self.strategy.decision_state().to_dict()
        )
        decisions = strategy.get("decisions", {})
        records = decisions.get("records", {}) if composed else strategy
        if records.get("covered") or decisions.get(COVERAGE_ORIGINS_KEY):
            version = SNAPSHOT_VERSION
        elif decisions.get(RESTORED_RECORDS_KEY):
            # Earlier readers would replay the edits made while a record was out with it in.
            version = SNAPSHOT_VERSION_WITH_RESTORED_RECORDS
        elif any(record.get("source_digest") for record in strategy.get(WRITTEN_RECORDS_STATE, ())):
            # Earlier readers silently discard the evidence required by the message labeler.
            version = SNAPSHOT_VERSION_WITH_SOURCE_DIGESTS
        elif decisions.get(DROPPED_RECORDS_KEY):
            version = SNAPSHOT_VERSION_WITH_DROPPED_RECORDS
        elif "host_exclusions" in decisions or any(
            records.get(field) for field in ("value_sources", "source_coverage", "coverage_aliases")
        ):
            version = SNAPSHOT_VERSION_WITH_HOST_EXCLUSIONS
        elif decisions.get(REFETCHABLE_EDITS_KEY):
            version = SNAPSHOT_VERSION_WITH_REFETCHABLE_EDITS
        elif any(is_repeat_key(key) for key, _ in decisions.get(RESOURCE_EDITS_KEY, ())):
            version = SNAPSHOT_VERSION_WITH_REPEATS
        elif WRITTEN_RECORDS_STATE in strategy:
            version = SNAPSHOT_VERSION_WITH_WRITTEN_RECORDS
        else:
            version = SNAPSHOT_VERSION_WITHOUT_WRITTEN_RECORDS
        stack: dict[str, Any] = {
            "version": version,
            "kind": "composed" if composed else "record",
            "strategy": strategy,
            "gate": self.gate.session_state(),
            "middleware": self.middleware.session_state(),
        }
        # Outside the strategy's state, which views are bound to: the clock moves every call.
        # Written only for a strategy that reads it, so other snapshots keep their shape.
        if (
            isinstance(self.strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy)
            and self.strategy.merge_cache_seconds is not None
            and self.strategy.last_call_at is not None
        ):
            stack[LAST_CALL_AT_STATE] = self.strategy.last_call_at
        return stack

    def restore(self, data: dict[str, Any]) -> None:
        """Restore compatible state; legacy recall identities require an explicit rebuild."""
        composed = isinstance(
            self.strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
        )
        if data.get("version") not in range(1, SNAPSHOT_VERSION + 1) or data.get("kind") != (
            "composed" if composed else "record"
        ):
            raise ValueError("Unsupported compaction state version or stack kind.")
        if isinstance(self.strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy):
            self.strategy.restore_session_state(data["strategy"])
            last_call_at = data.get(LAST_CALL_AT_STATE)
            self.strategy.last_call_at = (
                float(last_call_at)
                if isinstance(last_call_at, (int, float))
                and not isinstance(last_call_at, bool)
                and isfinite(last_call_at)
                else None
            )
        else:
            self.strategy.restore_decisions(RecordDecisions.from_dict(data["strategy"]))
        self.gate.restore_session_state(data["gate"])
        self.middleware.restore_session_state(data["middleware"])


def _carries_view(stack: CompactionStack) -> bool:
    strategy = stack.strategy
    return (
        isinstance(strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy)
        and strategy.carries_view
    )


@dataclass
class _Binding:
    session: AgentSession | None
    stack: CompactionStack | None


logger = logging.getLogger(__name__)

#: The agent key of a registry's views when the host names none.
DEFAULT_VIEW_AGENT: Final[str] = "agent"
#: Reads and deletes an invalidation tries before a part that keeps changing raises.
_INVALIDATE_ATTEMPTS: Final[int] = 3
#: The most decision entries a refused view names before it counts the rest.
_MAX_NAMED_INPUTS: Final[int] = 8


class SessionCompactionRegistry:
    """Cache stacks while treating ``session.state[state_key]`` as authoritative.

    ``build`` must return fresh, identically configured components. Serialize requests for
    each session at the host, including across replicas; distinct sessions may run concurrently.

    A composed strategy keeps the list its last per-call pass left, so the next call need not
    put every decision back. That list holds a conversation's messages, so only the
    ``max_carried_views`` most recently used sessions keep one; zero keeps none.
    Set ``view_store`` to persist the view after every per-call pass, and after a
    stored-history pass that leaves other decisions than it is bound to (#3067), in an
    earlier-turns part and a current-turn part, and to resume a session from it when this
    process holds no carried view of it (#2995). ``view_agent`` keys this registry's views
    apart from other agents' views of the same conversation. ``stored_view_covers_run`` says
    which list the stored-history pass's view covers: the whole stored list, the default, for a
    host that hands the next turn that list as the pass left it, or only what the host handed
    the turn, for a host that rebuilds its history and hands the run's messages back in another
    form (#3075). Such a host never reads the list that pass leaves, so the pass is skipped
    when it would add nothing. The store must be trusted
    storage, as session state is: see :class:`CompactedViewStore`.

    All stacks share this registry's ``result_token_cache_bytes`` budget and optional
    trusted ``result_token_store``. Zero disables retention between passes in this registry.
    """

    def __init__(
        self,
        build: Callable[[], CompactionStack],
        *,
        state_key: str = "maf_compaction",
        max_cached_sessions: int = 128,
        max_carried_views: int = DEFAULT_MAX_CARRIED_VIEWS,
        result_token_cache_bytes: int = DEFAULT_RESULT_TOKEN_CACHE_BYTES,
        result_token_store: ResultTokenStore | None = None,
        view_store: CompactedViewStore | None = None,
        view_agent: str = DEFAULT_VIEW_AGENT,
        stored_view_covers_run: bool = True,
    ) -> None:
        if max_cached_sessions < 0:
            raise ValueError("max_cached_sessions must be non-negative.")
        if max_carried_views < 0:
            raise ValueError("max_carried_views must be non-negative.")
        if not state_key:
            raise ValueError("state_key must not be empty.")
        self.build = build
        self.state_key = state_key
        self.max_cached_sessions = max_cached_sessions
        self.max_carried_views = max_carried_views
        self.view_store = view_store
        self.view_agent = view_agent
        self.stored_view_covers_run = stored_view_covers_run
        # Fresh stacks restoring a view can reuse the values while this registry lives.
        self._result_tokens = _ResultTokenCache(result_token_cache_bytes, result_token_store)
        # What this process knows of each session's stored view; dropped with the session.
        self._views: dict[str, _ViewState] = {}
        # Per session, how many sources the running turn's first pass was handed: what the
        # host has stored. Dropped with the turn's carried view, so bounded by running turns.
        self._handed: dict[str, _TurnSources] = {}
        # Per session, the handed count of a turn closed as interrupted after a restored
        # snapshot took its view; the turn that follows counts no more sources than that.
        self._handed_ceiling: dict[str, int] = {}
        # Per session, the running turn's view-store outcomes, logged once when it ends (#3094).
        self._view_turns: dict[str, _ViewTurn] = {}
        self._cache: OrderedDict[str, CompactionStack] = OrderedDict()
        self._active: dict[str, _Binding] = {}
        self._current: ContextVar[_Binding | None] = ContextVar("compaction_session", default=None)
        self._merge_work: dict[str, tuple[AgentSession, _RecordMergeWork]] = {}
        self._retained: dict[str, _RecordMergeWork] = {}
        #: Sessions in a run whose turn a :class:`SessionCompactionProvider` ends.
        self._provider_turns: set[str] = set()

    @contextmanager
    def activate(self, session: AgentSession) -> Generator[CompactionStack]:
        """Restore a stack for one phase and persist it even when the phase raises."""
        current = self._current.get()
        if current is not None and current.session is session:
            if self._active.get(session.session_id) is current and current.stack is not None:
                stack = current.stack
                try:
                    yield stack
                finally:
                    session.state[self.state_key] = stack.to_dict()
                    self._remember_merge_state(session)
                return
        if session.session_id in self._active:
            raise RuntimeError("Overlapping compaction phases for one session are unsupported.")
        stack = self._cache.pop(session.session_id, None)
        data = session.state.get(self.state_key)
        if retained := self._retained.get(session.session_id):
            if stack is None or retained.expected_state != data:
                self._retained.pop(session.session_id).cancel()
        # A removed snapshot is a reset, even when this session is still cached.
        if stack is None or data is None:
            stack = self.build()
            stack._record_strategy._result_tokens = self._result_tokens  # pyright: ignore[reportPrivateUsage]
        held = False
        if entry := self._merge_work.get(session.session_id):
            owner, work = entry
            if owner is not session:
                raise RuntimeError("Background record work belongs to another session object.")
            if not isinstance(
                stack.strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
            ):
                raise ValueError("Background record merging requires a composed strategy.")
            held = work.bind(stack.strategy, data)
        # A cached stack whose own last snapshot is still the saved state holds it already.
        if data is not None and not held:
            carried = _carries_view(stack)
            stack.restore(data)
            if (
                carried
                and not _carries_view(stack)
                and (turn := self._handed.get(session.session_id))
            ):
                turn.snapshot_took_view = True
        stack.middleware._bind_session_id(session.session_id)  # pyright: ignore[reportPrivateUsage]
        binding = _Binding(session, stack)
        self._active[session.session_id] = binding
        token = self._current.set(binding)
        try:
            yield stack
        finally:
            try:
                session.state[self.state_key] = stack.to_dict()
                self._remember_merge_state(session)
            finally:
                self._current.reset(token)
                # Copied contexts may outlive the phase, including cancelled timer contexts.
                binding.session = None
                binding.stack = None
                del self._active[session.session_id]
            self._cache[session.session_id] = stack
            while len(self._cache) > self.max_cached_sessions:
                evicted, evicted_stack = self._cache.popitem(last=False)
                if (
                    isinstance(
                        evicted_stack.strategy,
                        ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
                    )
                    and evicted_stack.strategy.carries_view
                ):
                    log_view_release(ViewReleaseReason.EVICTED, session_id=evicted)
                self._views.pop(evicted, None)
                self._view_turns.pop(evicted, None)
                # Not the turn's handed count: a turn can go on after its stack is evicted, and
                # a later pass would count the run's own messages as handed. It goes when the
                # turn ends, which releases the view whether the stack is cached or not.
                self._discard_merge_work(evicted)
            self._release_carried_views()

    def _release_carried_views(self) -> None:
        carried = 0
        for session_id, stack in reversed(self._cache.items()):
            strategy = stack.strategy
            if (
                isinstance(strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy)
                and strategy.carries_view
            ):
                carried += 1
                if carried > self.max_carried_views:
                    strategy.forget_carried_view(
                        reason=ViewReleaseReason.OVER_CAP, session_id=session_id
                    )

    def release(self, session_id: str) -> None:
        """Drop a session's cached stack and carried view, preserving its saved state.

        An uncached session needs no cleanup. An active phase raises RuntimeError.
        """
        if session_id in self._active:
            raise RuntimeError("Cannot release a session during an active compaction phase.")
        self._release_carried_view(session_id, reason=ViewReleaseReason.SESSION_RELEASED)
        self._cache.pop(session_id, None)
        self._views.pop(session_id, None)
        self._handed.pop(session_id, None)
        self._provider_turns.discard(session_id)
        self._view_turns.pop(session_id, None)
        self._discard_merge_work(session_id)

    def _discard_merge_work(self, session_id: str) -> None:
        if retained := self._retained.pop(session_id, None):
            retained.cancel()
        if entry := self._merge_work.get(session_id):
            entry[1].cancel()

    def release_carried_view(self, session_id: str) -> None:
        """Release a turn's kept list.

        The turn's count of handed messages goes too: the next pass starts a turn of its own,
        and the turn's view-store outcomes are logged once at INFO (#3094).
        """
        if (turn := self._view_turns.pop(session_id, None)) is not None:
            turn.log()
        self._release_carried_view(session_id, reason=ViewReleaseReason.TURN_ENDED)

    def _release_carried_view(self, session_id: str, *, reason: ViewReleaseReason) -> None:
        self._handed.pop(session_id, None)
        self._handed_ceiling.pop(session_id, None)
        stack = self._cache.get(session_id)
        if stack is None or not isinstance(
            stack.strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
        ):
            return
        stack.strategy.forget_carried_view(reason=reason)

    async def _end_turn(self, session_id: str) -> None:
        self._provider_turns.discard(session_id)
        self.release_carried_view(session_id)

    async def _compact_stored(self, messages: list[Message]) -> bool:
        """Compact stored history; a stored view its decisions left behind is written again.

        The stored view is bound to the decisions of its last write. A pass after it that
        writes nothing, or this pass deciding on what the run produced, moves them, and the
        next turn would decline that view (#3067): the view of the list this pass leaves is
        written instead. With ``stored_view_covers_run`` it covers the whole stored list, for a
        host that hands the next turn that list as this pass left it. Without it the view is
        cut at what the host handed the turn, as a per-call write is: a host that rebuilds its
        history hands the run's own messages back in another form, which a view of the whole
        stored list does not fit (#3075). Only a view this process wrote or restored is kept
        current: of any other, the decisions it is bound to are not known here.

        Such a host never reads the list this pass leaves, so the pass is skipped where the
        last per-call pass left it nothing to do
        (:meth:`~._composed.ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy.stored_pass_adds_nothing`).
        """
        session, stack = self._active_phase()
        session_id = session.session_id
        strategy = stack.strategy
        state = self._views.get(session_id)
        if not isinstance(strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy):
            return await strategy(messages)
        turn = None if self.stored_view_covers_run else self._handed.get(session_id)
        # A worker this pass hands its chain to is given what the next turn is handed again.
        handed = turn.count if turn is not None and turn.mapped else None
        if state is None or state.bound is None:
            with strategy._timed_stored_pass():  # pyright: ignore[reportPrivateUsage]
                return await strategy.stored_call(messages, handed_sources=handed)
        if (
            turn is not None
            and turn.mapped
            and await off_loop(
                partial(strategy.stored_pass_adds_nothing, messages, bound=state.bound)
            )
        ):
            logger.info(STORED_PASS_SKIPPED_LOG)
            return False
        changed, carried = await strategy.compact_stored(
            messages, bound=state.bound, handed_sources=handed
        )
        if carried:
            if turn is not None and not turn.mapped:
                write = self._skip_unmapped_view(session_id, turn, strategy)
            else:
                write = self._persist_view(
                    session_id, strategy, handed_sources=None if turn is None else turn.count
                )
            await self._timed_view_io(session_id, _ViewIo.WRITE, write)
        return changed

    async def _timed_view_io(self, session_id: str, kind: _ViewIo, io: Awaitable[None]) -> None:
        """Run a guarded view-store read or write and add its time to the turn's."""
        started = monotonic()
        try:
            await _guarded_view_io(io)
        finally:
            if (turn := self._view_turns.get(session_id)) is not None:
                elapsed = monotonic() - started
                turn.seconds[kind] += elapsed
                if kind is _ViewIo.WRITE:
                    logger.info("Compaction view save: seconds=%.3f", elapsed)

    def _view_key(self, session_id: str, part: ViewPart | ViewMetadata) -> ViewKey:
        return ViewKey(session_id, self.view_agent, part)

    async def _load_view(
        self,
        session_id: str,
        strategy: ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
    ) -> None:
        """Offer the stored view to a strategy that holds no view of its own (#2995).

        Either way, the versions this pass will write over are observed before it runs.
        """
        if self.view_store is None:
            return
        strategy._require_all_sources = True  # pyright: ignore[reportPrivateUsage]
        try:
            await self._offer_view(session_id, strategy, self.view_store)
        except Exception:
            self._views.pop(session_id, None)
            strategy.rebuild_view("unreadable")
            raise
        finally:
            strategy._run_sources = self._run_sources(session_id)  # pyright: ignore[reportPrivateUsage]

    def _run_sources(self, session_id: str) -> int | None:
        """How many sources the running turn was handed; None on its first pass.

        A loop gives each iteration a framework run of its own, so another run identity does not
        mean another turn where the package ends this session's turn. Elsewhere the count holds
        for the run that fixed it only: a later run that still carries the view would leave the
        user turns before it out of its summaries.
        """
        turn = self._handed.get(session_id)
        if turn is None or not turn.mapped:
            return None
        run = current_run_identity()
        if (
            session_id in self._provider_turns
            or session_id in self._merge_work
            or (run is not None and turn.counted_by is run)
        ):
            return turn.count
        return None

    async def _offer_view(
        self,
        session_id: str,
        strategy: ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
        store: CompactedViewStore,
    ) -> None:
        # A dropped list alone cannot distinguish an interrupted run from a mid-run eviction.
        held = strategy.carries_view or strategy.has_saved_view
        previous = self._handed.get(session_id)
        run = current_run_identity()
        if (
            not held
            and previous is not None
            and previous.carried
            and run is not None
            and previous.run_identity is not None
            and previous.run_identity is not run
        ):
            self.release_carried_view(session_id)
            if previous.snapshot_took_view:
                # The host did not let go of the view, so nothing says its run ended or that
                # it stored what the run produced: this run may be resuming the same turn.
                self._handed_ceiling[session_id] = previous.count
        turn = self._view_turns.setdefault(session_id, _ViewTurn())
        # An offer stands for this pass only: one an earlier pass never matched is offered again
        # below, and a read that fails now offers nothing.
        turn.offered = False
        marker = await store.read(self._view_key(session_id, ViewMetadata.INVALIDATION))
        generation = marker.etag if marker is not None else None
        pending = marker
        event = "missing"
        if marker is not None:
            rebuilt = marker.data.get("rebuilt")
            if isinstance(rebuilt, str):
                generation = rebuilt
                pending = None
            try:
                event = ViewInvalidationReason(marker.data.get("reason")).value
            except ValueError:
                event = "unreadable"
        config = await off_loop(strategy.configuration_fingerprint)
        known = self._views.get(session_id)
        if (
            strategy.carries_view
            and known is not None
            and known.generation == generation
            and config is not None
            and known.config == config
        ):
            turn.began(_TurnStart.CARRIED)
            return
        earlier = await store.read(self._view_key(session_id, ViewPart.EARLIER))
        current = await store.read(self._view_key(session_id, ViewPart.CURRENT))
        # What this pass will write over, absence included, observed before it runs.
        self._views[session_id] = _ViewState(
            generation=generation,
            pending_invalidation=pending,
            config=config,
            etags={
                ViewPart.EARLIER: None if earlier is None else earlier.etag,
                ViewPart.CURRENT: None if current is None else current.etag,
            },
        )
        if held:
            # A local offer has no authority over a host event or the producing configuration.
            if known is not None and known.generation != generation:
                strategy.rebuild_view(event)
                self._handed.pop(session_id, None)
                turn.began(_TurnStart.NOT_OFFERED)
                return
            if known is not None and (config is None or known.config != config):
                strategy.rebuild_view("settings")
                turn.began(_TurnStart.NOT_OFFERED)
                return
            strategy.forget_carried_view()
        if current is not None and current.data.get("invalidation") != generation:
            strategy.rebuild_view(event if pending is not None else "unreadable")
            turn.began(_TurnStart.NOT_OFFERED)
            return
        if earlier is None or current is None:
            reason = "none stored" if earlier is None and current is None else "a part is missing"
            strategy.rebuild_view(event if current is None and pending is not None else "missing")
            logger.info("Compaction persisted view not offered: %s.", reason)
            turn.began(_TurnStart.NOT_OFFERED)
            return
        # Parsing, hashing and joining the stored layout is history-wide: off the loop.
        accepted = await off_loop(partial(_accepted_view, strategy, earlier.data, current.data))
        if isinstance(accepted, _ViewRefusal):
            strategy.rebuild_view(accepted.reason)
            logger.info("Compaction persisted view not offered: %s.", accepted.detail)
            turn.began(_TurnStart.NOT_OFFERED)
            return
        turn.offered = True
        offer, earlier_digest, earlier_sources = accepted
        strategy.restore_saved_view(offer, source=PASS_MODE_PERSISTED)
        # The stored earlier part is this process's now, so an unchanged one is not rewritten.
        state = self._views[session_id]
        state.earlier_digest = earlier_digest
        state.earlier_sources = earlier_sources
        # Offered, so bound to the decisions this process holds.
        state.bound = await off_loop(strategy.view_decisions_digest)

    async def _persist_handed_view(
        self,
        session_id: str,
        strategy: ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
        handed: list[Message],
    ) -> None:
        """Write only the sources handed to the turn, counted on its first pass."""
        if self.view_store is None:
            return
        outcomes = self._view_turns.get(session_id)
        if outcomes is not None and strategy.pass_decided:
            # A pass that chose what to start from fixes how the turn began, offered or not: one
            # whose store read failed rebuilt, though a later pass may restore.
            if outcomes.offered:
                outcomes.offered = False
                outcomes.began(
                    _TurnStart.RESTORED if strategy.pass_resumed_saved_view else _TurnStart.DECLINED
                )
            else:
                outcomes.began(_TurnStart.NOT_OFFERED)
        turn = self._handed.get(session_id)
        if turn is None:
            counted = strategy.carried_source_count
            count = counted if counted is not None else sum(not _is_transient(m) for m in handed)
            count = min(count, self._handed_ceiling.pop(session_id, count))
            turn = self._handed[session_id] = _TurnSources(count, counted_by=current_run_identity())
        elif turn.carried and not strategy.pass_continued_view:
            # After a rebuild, even an earlier pass's inserts can count as sources.
            if turn.mapped:
                turn.declined = strategy.carry_decline
            turn.mapped = False
        turn.run_identity = current_run_identity()
        turn.snapshot_took_view = False
        turn.carried = strategy.carries_view
        if not turn.mapped:
            await self._skip_unmapped_view(session_id, turn, strategy)
            return
        if strategy.pass_resumed_saved_view and (state := self._views.get(session_id)) is not None:
            turn.current_etag = state.etags[ViewPart.CURRENT]
        await self._persist_view(session_id, strategy, handed_sources=turn.count)

    async def _skip_unmapped_view(
        self,
        session_id: str,
        turn: _TurnSources,
        strategy: ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
    ) -> None:
        """Keep the last mapped view until the turn moves the decisions it is bound to."""
        self.note_view_skip(session_id, ViewWriteSkip.TURN_UNMAPPED, turn.declined)
        etag = turn.current_etag
        state = self._views.get(session_id)
        if etag is None or self.view_store is None or state is None:
            return
        if state.etags[ViewPart.CURRENT] == etag and state.bound == await off_loop(
            strategy.view_decisions_digest
        ):
            return
        # A concurrent writer can reuse the earlier part and publish a new current part.
        try:
            await self.view_store.delete(self._view_key(session_id, ViewPart.CURRENT), etag=etag)
        except ViewWriteConflict:
            self._view_turn(session_id).conflicts += 1
            state.bound = None
            logger.info("Compaction persisted view retained: another writer's is newer.")
        else:
            if state.etags[ViewPart.CURRENT] == etag:
                state.etags[ViewPart.CURRENT] = None
            logger.info("Compaction persisted view removed: the unmapped turn moved its decisions.")
        turn.current_etag = None

    async def _persist_view(
        self,
        session_id: str,
        strategy: ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
        *,
        handed_sources: int | None = None,
    ) -> None:
        """Write the view the pass left: the earlier part only when it changed (#2995).

        ``handed_sources`` keeps the view to what the host handed the turn
        (:meth:`~._composed.ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy.persisted_view_parts`).
        """
        store = self.view_store
        if store is None:
            return
        state = self._views.get(session_id)
        if state is None:
            # The versions this pass would write over were not observed before it ran (a store
            # read failed), so a write could overwrite a view published meanwhile. This
            # process's view may be the older one: drop it, and the next pass reads first.
            strategy.forget_carried_view(reason=ViewReleaseReason.VERSIONS_UNOBSERVED)
            self._views.pop(session_id, None)
            self._view_turn(session_id).unobserved += 1
            logger.info(
                "Compaction persisted view not written: the stored versions were not observed "
                "before the pass."
            )
            return
        # History-wide work: off the loop, as the pass's own steps are.
        view = await off_loop(
            partial(
                strategy.persisted_view_parts_or_skip,
                unchanged_earlier=state.earlier_digest,
                handed_sources=handed_sources,
            )
        )
        if isinstance(view, ViewWriteSkip):
            self.note_view_skip(session_id, view, strategy.view_layout_gap)
            return
        earlier, earlier_digest, current, binding, inputs = view
        bound = await off_loop(strategy.view_decisions_digest)
        parts: list[PersistedViewPart] = []
        if earlier is None and state.earlier_sources is not None:
            earlier_sources = state.earlier_sources
        elif earlier is None:
            self.note_view_skip(session_id, ViewWriteSkip.EARLIER_UNCOUNTED)
            return
        else:
            earlier_sources = _source_count(earlier)
            parts.append(
                PersistedViewPart(ViewPart.EARLIER, 0, earlier_sources, earlier, earlier_digest)
            )
        end = earlier_sources + _source_count(current)
        parts.append(
            PersistedViewPart(ViewPart.CURRENT, earlier_sources, end, current, binding, inputs)
        )
        for part in parts:
            key = self._view_key(session_id, part.part)
            data = part.to_dict()
            if part.part is ViewPart.CURRENT and state.generation is not None:
                data["invalidation"] = state.generation
            try:
                etag = await store.write(key, data, etag=state.etags[part.part])
            except ViewWriteConflict:
                # Another writer published a newer view. This process's view is now stale: it
                # must not be written again, so drop it and what was observed, and the next
                # pass reads the newer view or rebuilds.
                strategy.forget_carried_view(reason=ViewReleaseReason.NEWER_STORED)
                self._views.pop(session_id, None)
                self._view_turn(session_id).conflicts += 1
                logger.info("Compaction persisted view not written: another writer's is newer.")
                return
            state.etags[part.part] = etag
            if part.part is ViewPart.EARLIER:
                state.earlier_digest = earlier_digest
                state.earlier_sources = earlier_sources
        state.bound = bound
        if (turn := self._handed.get(session_id)) is not None and turn.mapped:
            turn.current_etag = state.etags[ViewPart.CURRENT]
        self._view_turn(session_id).written += 1
        if marker := state.pending_invalidation:
            # Keep the generation visible to warm readers that missed the host event.
            try:
                await store.write(
                    self._view_key(session_id, ViewMetadata.INVALIDATION),
                    {**marker.data, "rebuilt": marker.etag},
                    etag=marker.etag,
                )
            except ViewWriteConflict:
                pass  # Another writer acknowledged it or the host recorded a newer event.
            state.pending_invalidation = None
        _carryover_logger.debug(
            "Compaction persisted view written: %d part(s), %d sources.", len(parts), end
        )

    def _view_turn(self, session_id: str) -> _ViewTurn:
        return self._view_turns.setdefault(session_id, _ViewTurn())

    def note_view_skip(
        self,
        session_id: str,
        reason: ViewWriteSkip,
        because: LayoutGap | CarryDecline | None = None,
    ) -> None:
        """Count and log at DEBUG a pass that left the stored view as it was (#3094).

        ``because`` says why the layout cannot be represented, or why the carried view that
        left the turn unmapped was declined, when that is the reason.
        """
        why = reason.value if because is None else f"{reason.value} because {because.value}"
        self._view_turn(session_id).skipped[why] += 1
        _carryover_logger.debug("Compaction persisted view not written: %s.", why)

    async def invalidate_view(self, session: AgentSession | str, *, reason: str = "host") -> None:
        """Remove a session's stored view, so its next pass starts from the stored history.

        Other registries observe the shared invalidation record before reusing a view.
        ``reason`` is a :class:`ViewInvalidationReason` value. Each part is deleted at the version
        stored now, read afresh. Raises RuntimeError during the session's active phase, as
        :meth:`release` does, and ViewWriteConflict if a part keeps changing while it is deleted.
        """
        event = ViewInvalidationReason(reason)
        session_id = session if isinstance(session, str) else session.session_id
        if session_id in self._active:
            raise RuntimeError("Cannot invalidate a view during an active compaction phase.")
        stack = self._cache.get(session_id)
        if stack is not None and isinstance(
            stack.strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
        ):
            stack.strategy.rebuild_view(event.value)
        self._views.pop(session_id, None)
        self._handed.pop(session_id, None)
        store = self.view_store
        if store is not None:
            key = self._view_key(session_id, ViewMetadata.INVALIDATION)
            # A content-addressed store must advance even for two successive rollbacks.
            marker = {"reason": event.value, "id": uuid4().hex}
            for attempt in range(_INVALIDATE_ATTEMPTS):
                previous = await store.read(key)
                try:
                    await store.write(key, marker, etag=previous.etag if previous else None)
                    break
                except ViewWriteConflict:
                    if attempt + 1 == _INVALIDATE_ATTEMPTS:
                        raise
            for part in ViewPart:
                await _delete_stored(store, self._view_key(session_id, part))
        logger.info("Compaction persisted view invalidated by the host: %s.", event.value)

    def _remember_merge_state(self, session: AgentSession) -> None:
        if entry := self._merge_work.get(session.session_id):
            entry[1].expected_state = deepcopy(session.state[self.state_key])

    async def _close_merge_work(self, session: AgentSession, work: _RecordMergeWork) -> None:
        """Save late outcomes only while the closing worker still owns the snapshot."""
        await work.close()
        stack = self._cache.get(session.session_id)
        snapshot = session.state.get(self.state_key)
        strategy = work.strategy
        if (
            strategy is not None
            and stack is not None
            and stack.strategy is strategy
            and snapshot is not None
            and snapshot == work.expected_state
        ):
            outcomes = strategy._merge_outcome_state()  # pyright: ignore[reportPrivateUsage]
            session.state[self.state_key] = {
                **snapshot,
                "strategy": {**snapshot["strategy"], **outcomes},
            }

    def current_stack(self) -> CompactionStack:
        """Return the active stack, refusing calls outside a session phase."""
        return self._active_phase()[1]

    def _active_phase(self) -> tuple[AgentSession, CompactionStack]:
        binding = self._current.get()
        if (
            binding is None
            or binding.session is None
            or binding.stack is None
            or self._active.get(binding.session.session_id) is not binding
        ):
            raise RuntimeError("No active compaction session.")
        return binding.session, binding.stack


class SessionCompactionProvider(CompactionProvider):
    """Compact loaded context and stored history with a session's own stack."""

    def __init__(
        self,
        registry: SessionCompactionRegistry,
        *,
        tokenizer: TokenizerProtocol | None = None,
        source_id: str = "session_compaction",
        history_source_id: str = "in_memory",
        before: bool = True,
        after: bool = True,
    ) -> None:
        if registry.state_key in (source_id, history_source_id):
            raise ValueError("The registry state_key must differ from provider source IDs.")
        self.registry = registry
        super().__init__(
            before_strategy=self._compact if before else None,
            after_strategy=self._compact if after else None,
            tokenizer=tokenizer,
            source_id=source_id,
            history_source_id=history_source_id,
        )

    async def _compact(self, messages: list[Message]) -> bool:
        if _STORED_PASS.get():
            return await self.registry._compact_stored(messages)  # pyright: ignore[reportPrivateUsage]
        return await self.registry.current_stack().strategy(messages)

    async def before_run(
        self, *, agent: Any, session: Any, context: Any, state: dict[str, Any]
    ) -> None:
        identify_run_inputs(agent, context)
        self.registry._provider_turns.add(session.session_id)  # pyright: ignore[reportPrivateUsage]
        with self.registry.activate(session):
            await super().before_run(agent=agent, session=session, context=context, state=state)

    async def after_run(
        self, *, agent: Any, session: Any, context: Any, state: dict[str, Any]
    ) -> None:
        with self.registry.activate(session):
            # A host that wraps _compact still runs its own steps on the stored history first.
            token = _STORED_PASS.set(True)
            try:
                await super().after_run(agent=agent, session=session, context=context, state=state)
            finally:
                _STORED_PASS.reset(token)
        await self.registry._end_turn(session.session_id)  # pyright: ignore[reportPrivateUsage]


class _RecordMergeRunMiddleware(AgentMiddleware):
    def __init__(
        self, registry: SessionCompactionRegistry, *, defer_stored_chain: bool = False
    ) -> None:
        self.registry = registry
        self.defer_stored_chain = defer_stored_chain

    async def process(
        self, context: AgentContext, call_next: Callable[[], Awaitable[None]]
    ) -> None:
        session = context.session
        if session is None:
            raise RuntimeError("Background record merging requires an AgentSession.")
        workers = self.registry._merge_work  # pyright: ignore[reportPrivateUsage]
        if session.session_id in workers:
            raise RuntimeError("Overlapping agent runs for one compaction session are unsupported.")
        retained = self.registry._retained  # pyright: ignore[reportPrivateUsage]
        work = retained.pop(session.session_id, None)
        if work is None:
            work = _RecordMergeWork()
        else:
            work.resume()
        work.defer_stored_chain = self.defer_stored_chain
        entry = session, work
        workers[session.session_id] = entry
        close_lock = asyncio.Lock()

        async def close(completed: bool = False) -> None:
            async with close_lock:
                if workers.get(session.session_id) is not entry:
                    return
                try:
                    async with AsyncExitStack() as discard:
                        discard.push_async_callback(
                            self.registry._close_merge_work,  # pyright: ignore[reportPrivateUsage]
                            session,
                            work,
                        )
                        await self.registry._end_turn(session.session_id)  # pyright: ignore[reportPrivateUsage]
                        cached = self.registry._cache.get(session.session_id)  # pyright: ignore[reportPrivateUsage]
                        if (
                            completed
                            and cached
                            and cached.strategy is work.strategy
                            and work.retain()
                        ):
                            retained[session.session_id] = work
                            discard.pop_all()
                finally:
                    workers.pop(session.session_id)

        try:
            await call_next()
        except BaseException:
            await close()
            raise
        if isinstance(stream := context.result, ResponseStream):

            async def updates() -> AsyncIterator[AgentResponseUpdate]:
                async for update in stream:
                    yield update
                await close(completed=True)

            async def stream_closed() -> None:
                try:
                    await stream.close()
                finally:
                    await close()

            context.result = ResponseStream(
                updates(),
                finalizer=lambda _: stream.get_final_response(),
                cleanup_hooks=[stream_closed],
            )
        else:
            await close(completed=True)


@dataclass(frozen=True)
class _ViewRefusal:
    reason: str
    detail: str


def _accepted_view(
    strategy: ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
    earlier: dict[str, Any],
    current: dict[str, Any],
) -> tuple[dict[str, Any], str, int] | _ViewRefusal:
    """The stored parts as a layout this strategy can resume, its earlier part's digest and
    source count, or why the view is not offered."""
    first = PersistedViewPart.from_dict(earlier)
    second = PersistedViewPart.from_dict(current)
    if (
        first is None
        or second is None
        or first.part is not ViewPart.EARLIER
        or second.part is not ViewPart.CURRENT
        or first.start != 0
        or first.end != second.start
    ):
        return _ViewRefusal("unreadable", "a part is unreadable")
    earlier_digest = layout_text_digest(first.layout)
    binding = strategy.persisted_view_binding(earlier_digest, second.layout)
    if binding is None or second.config != binding:
        # Decisions or settings changed after the parts were written, or the earlier part is
        # not the one the current part was written with: an interrupted or overtaken write.
        inputs = strategy.view_binding_inputs(earlier_digest)
        moved = _moved_inputs(second.inputs, inputs)
        settings_changed = inputs is None or (
            second.inputs is not None
            and second.inputs.get(VIEW_INPUT_SETTINGS) != inputs[VIEW_INPUT_SETTINGS]
        )
        return _ViewRefusal(
            "settings" if settings_changed else "binding_mismatch",
            f"it is bound to other decisions or settings ({moved})",
        )
    offer = strategy.persisted_view_offer(first.layout, second.layout)
    if offer is None:
        return _ViewRefusal("unreadable", "its parts do not join")
    return offer, earlier_digest, first.end


async def _delete_stored(store: CompactedViewStore, key: ViewKey) -> None:
    """Delete a part at the version stored now, read afresh, never one observed for a pass."""
    for _ in range(_INVALIDATE_ATTEMPTS):
        stored = await store.read(key)
        if stored is None:
            return
        try:
            await store.delete(key, etag=stored.etag)
            return
        except ViewWriteConflict:
            continue  # published between the read and the delete
    raise ViewWriteConflict(f"{key.part} view of {key.agent!r} kept changing while invalidated")


def _moved_inputs(stored: dict[str, Any] | None, now: dict[str, Any] | None) -> str:
    """Which recorded binding inputs differ from this process's, as a short phrase (#3094).

    Decision entries are named by this package's own keys, never a host's text.
    """
    if now is None:
        return "the settings cannot be fingerprinted"
    if stored is None:
        return "its inputs were not recorded"
    moved: list[str] = []
    if stored.get(VIEW_INPUT_SETTINGS) != now[VIEW_INPUT_SETTINGS]:
        moved.append("settings")
    if stored.get(VIEW_INPUT_EARLIER) != now[VIEW_INPUT_EARLIER]:
        moved.append("earlier part")
    before = stored.get(VIEW_INPUT_DECISIONS)
    after: dict[str, str] = now[VIEW_INPUT_DECISIONS]
    if not isinstance(before, dict):
        moved.append("decisions")
    else:
        recorded = cast(dict[str, Any], before)
        names = sorted(
            name for name in recorded.keys() | after.keys() if recorded.get(name) != after.get(name)
        )
        if names:
            shown = names[:_MAX_NAMED_INPUTS]
            more = len(names) - len(shown)
            listed = ", ".join(shown) + (f" and {more} more" if more else "")
            moved.append(f"decisions: {listed}")
    return "; ".join(moved) if moved else "no recorded input differs"


def _source_count(layout: str) -> int:
    return len(json.loads(layout)["sources"])


async def _guarded_view_io(io: Awaitable[None]) -> None:
    """Run a view-store read or write; a store failure is logged and never fails the pass."""
    try:
        await io
    except Exception as error:  # noqa: BLE001 - the view is an optimisation, the pass is not
        logger.warning("Compaction persisted view store failed (%s).", type(error).__name__)


class _ViewIo(StrEnum):
    """The two sides of a pass a turn's view-store seconds are counted on."""

    #: Reading and checking the stored view before a pass.
    READ = "read"
    #: Building and writing the view after a pass.
    WRITE = "write"


class _TurnStart(StrEnum):
    """How a turn's first pass found the view (#3094)."""

    CARRIED = "carried by this process"
    RESTORED = "restored from the store"
    DECLINED = "offered by the store, declined by the pass"
    UNSETTLED = "offered by the store, no pass settled it"
    NOT_OFFERED = "not offered"


@dataclass
class _ViewTurn:
    """One turn's view-store outcomes, logged at INFO once when the turn ends (#3094).

    One line a turn, with counts, fixed phrases and seconds only, so a log query can follow how
    often a conversation's turns resume from the store, why passes leave it unwritten and what
    the store cost the turn.
    """

    start: _TurnStart | None = None
    #: A stored layout was offered and no pass has yet matched or declined it.
    offered: bool = False
    written: int = 0
    #: By why: a :class:`ViewWriteSkip` value, with the layout gap behind it where there is one.
    skipped: Counter[str] = field(default_factory=lambda: Counter[str]())
    conflicts: int = 0
    unobserved: int = 0
    #: What the turn's passes spent on each side of the view store.
    seconds: dict[_ViewIo, float] = field(default_factory=lambda: dict.fromkeys(_ViewIo, 0.0))

    def began(self, start: _TurnStart) -> None:
        if self.start is None:
            self.start = start

    def _start(self) -> _TurnStart:
        if self.start is not None:
            return self.start
        return _TurnStart.UNSETTLED if self.offered else _TurnStart.NOT_OFFERED

    def log(self) -> None:
        skipped = "; ".join(f"{why}: {count}" for why, count in self.skipped.items())
        logger.info(
            "Compaction persisted view turn: start=%s, written=%d, skipped=%d%s, "
            "conflicts=%d, unobserved=%d. seconds: read=%s write=%s",
            self._start().value,
            self.written,
            self.skipped.total(),
            f" ({skipped})" if skipped else "",
            self.conflicts,
            self.unobserved,
            format_seconds(self.seconds[_ViewIo.READ]),
            format_seconds(self.seconds[_ViewIo.WRITE]),
        )


@dataclass
class _TurnSources:
    """How many sources a running turn was handed, and whether later passes still name them."""

    count: int
    #: The framework run whose first pass fixed the count, when the host supplies one.
    counted_by: object | None = None
    #: The framework run of the last pass, when the host supplies one.
    run_identity: object | None = None
    #: Whether the last pass left a carried view; the next pass should begin from it.
    carried: bool = False
    #: False once a pass rebuilt after the turn's carried view was lost or declined.
    mapped: bool = True
    #: Why the carried view was declined when the turn stopped being mapped; None when lost.
    declined: CarryDecline | None = None
    #: Current part restored or written while mapped. A later store read cannot replace it.
    current_etag: str | None = None
    #: A snapshot restored at the start of a phase released the view the last pass carried.
    snapshot_took_view: bool = False


@dataclass
class _ViewState:
    """What one process knows of one session's stored view."""

    #: Per part, the version a write must replace; None records an observed absence.
    etags: dict[ViewPart, str | None] = field(default_factory=lambda: {})
    generation: str | None = None
    pending_invalidation: StoredView | None = None
    config: str | None = None
    #: The earlier part this process last wrote, so an unchanged one is not written again.
    earlier_digest: str | None = None
    earlier_sources: int | None = None
    #: The decisions the stored view is bound to, once this process wrote or restored it.
    bound: str | None = None


class _RecordMergeChatMiddleware(ChatMiddleware):
    def __init__(self, registry: SessionCompactionRegistry) -> None:
        self.registry = registry

    async def process(self, context: ChatContext, call_next: Callable[[], Awaitable[None]]) -> None:
        session = context.session
        if session is None or session.session_id not in self.registry._merge_work:  # pyright: ignore[reportPrivateUsage]
            raise RuntimeError("Background record merging requires its agent-run middleware.")
        owner, work = self.registry._merge_work[session.session_id]  # pyright: ignore[reportPrivateUsage]
        if owner is not session:
            raise RuntimeError("Background record work belongs to another session object.")
        with self.registry.activate(session):
            pass

        async def observed(response: ChatResponse) -> ChatResponse:
            await work.start(list(response.messages))
            return response

        await call_next()
        if isinstance(context.result, ResponseStream):
            context.result.with_result_transform(observed)
        elif isinstance(context.result, ChatResponse):
            await observed(context.result)


def make_session_record_merge_middleware(
    registry: SessionCompactionRegistry, *, defer_stored_chain: bool = False
) -> MiddlewareBundle:
    """Prepare record writes and merges during tools and retain late answers on the cached session.

    Install on the agent alongside session compaction and recall middleware. The bundle
    requires explicit sessions and must not be installed on a chat client alone.

    Keyword Args:
        defer_stored_chain: Leave the summarizer work of an over-budget stored-history pass to
            a worker that outlives the run, so the run ends without waiting for it. That pass
            then asks nothing, sheds nothing and may leave the stored list over the budget; the
            next pass that sends applies the worker's answers and enforces the budget. The
            worker starts no request after ``background_chain_seconds`` (``chain_seconds``
            unless set), record writes included, and each request has its timeout. A pass that
            sends while it runs stops it starting requests and waits for those in flight.
            On a registry with ``stored_view_covers_run=False`` and a view store it is given
            only what the host handed the turn: the finished run comes back in another form,
            which no answer about it would match (#3498).
            Requires a host that runs a pass before every model call. Off by default, where
            the stored pass fits the budget itself.
    """

    return MiddlewareBundle(
        [
            _RecordMergeRunMiddleware(registry, defer_stored_chain=defer_stored_chain),
            _RecordMergeChatMiddleware(registry),
        ]
    )


class SessionToolResultRecallMiddleware(ChatMiddleware):
    """Dispatch recall and optional per-model-call compaction through ``context.session``.

    Enable ``compact_before`` for a harness with per-service-call history loading. The
    strategy captures the session explicitly because a stream may execute after this hook.
    """

    def __init__(
        self, registry: SessionCompactionRegistry, *, compact_before: bool = False
    ) -> None:
        self.registry = registry
        self.compact_before = compact_before

    async def process(self, context: ChatContext, call_next: Callable[[], Awaitable[None]]) -> None:
        session = context.session
        if session is None:
            raise RuntimeError("Session recall middleware requires an AgentSession.")
        if self.compact_before:

            async def compact(messages: list[Message]) -> bool:
                with self.registry.activate(session) as stack:
                    if isinstance(
                        stack.strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
                    ):
                        strategy = stack.strategy
                        await self.registry._timed_view_io(  # pyright: ignore[reportPrivateUsage]
                            session.session_id,
                            _ViewIo.READ,
                            self.registry._load_view(session.session_id, strategy),  # pyright: ignore[reportPrivateUsage]
                        )
                        handed = list(messages)
                        try:
                            return await strategy.compact_before(
                                messages, options=context.options or {}
                            )
                        finally:
                            await self.registry._timed_view_io(  # pyright: ignore[reportPrivateUsage]
                                session.session_id,
                                _ViewIo.WRITE,
                                self.registry._persist_handed_view(  # pyright: ignore[reportPrivateUsage]
                                    session.session_id, strategy, handed
                                ),
                            )
                    return await stack.strategy(messages)

            context.kwargs = {**context.kwargs, "compaction_strategy": compact}
        with self.registry.activate(session) as stack:
            strategy = stack.strategy
            if self.compact_before:
                inherit_strategy_settings(context.kwargs["compaction_strategy"], strategy)
            request_budget = None
            if self.compact_before and isinstance(
                strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
            ):

                def sending_budget() -> int:
                    return strategy.sending_budget(context.options or {})

                request_budget = sending_budget

            await stack.middleware.process(context, call_next, request_budget=request_budget)


def make_session_recall_tool(
    registry: SessionCompactionRegistry,
    *,
    target_tokens: int | None = DEFAULT_RECORD_TARGET_TOKENS,
) -> Callable[..., Awaitable[str]]:
    """Build one registered recall tool whose injected context selects the session gate."""
    description = make_recall_tool(target_tokens=target_tokens)

    async def tool(values: str, ctx: FunctionInvocationContext) -> str:
        if ctx.session is None:
            raise RuntimeError("Session recall tool requires an AgentSession.")
        with registry.activate(ctx.session):
            return make_recall_tool(registry.current_stack().gate, target_tokens=target_tokens)(
                values
            )

    tool.__name__ = description.__name__
    tool.__doc__ = description.__doc__
    return tool
