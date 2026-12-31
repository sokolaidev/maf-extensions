"""Passes persist the view through a store and another process resumes from it (#2995)."""

from __future__ import annotations

import contextlib
import copy
import json
import logging
import threading
from collections import Counter
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from agent_framework import (
    Agent,
    AgentSession,
    Content,
    InMemoryHistoryProvider,
    Message,
    SessionContext,
    create_harness_agent,
)
from agent_framework._compaction import apply_compaction, project_included_messages
from agent_framework._sessions import _run_identity_scope
from test_call_carryover import (
    _HARNESS_CALLS,
    _answer,
    _budget,
    _Composed,
    _read,
    _Rebuilding,
    _registry,
    _Scripted,
    _transcript,
)
from test_record_budget import TOKENIZER

from maf_compaction import (
    CompactionBudgetExceeded,
    CompactionMiddlewareProvider,
    InMemoryViewStore,
    SessionCompactionProvider,
    SessionToolResultRecallMiddleware,
    ViewKey,
    ViewMetadata,
    ViewPart,
    _handed_form,
    handed_form,
    make_session_record_merge_middleware,
)
from maf_compaction._carryover import CarryDecline, LayoutGap
from maf_compaction._composed import ViewWriteSkip
from maf_compaction._handed_form import handed_digest
from maf_compaction._session import STORED_PASS_SKIPPED_LOG
from maf_compaction._view_digest import content_digest

pytestmark = pytest.mark.anyio

_LOGGER = "maf_compaction"


class _CountingStore(InMemoryViewStore):
    def __init__(self) -> None:
        super().__init__()
        self.writes: Counter[str] = Counter()

    async def write(self, key: ViewKey, data: dict[str, Any], *, etag: str | None) -> str:
        self.writes[key.part] += 1
        return await super().write(key, data, etag=etag)


async def _pass(registry: Any, session: AgentSession, messages: list[Message]) -> list[Any]:
    """One per-call pass as the session middleware runs it, with the view loaded and written."""

    async def compact(messages: list[Message]) -> bool:
        with registry.activate(session) as stack:
            strategy = cast(_Composed, stack.strategy)
            await registry._load_view(session.session_id, strategy)
            try:
                return await strategy.compact_before(messages, options={})
            except CompactionBudgetExceeded:
                return True
            finally:
                await registry._persist_view(session.session_id, strategy)

    await apply_compaction(messages, strategy=compact)
    return [
        (m.message_id, m.role, [c.to_dict() for c in m.contents])
        for m in project_included_messages(messages)
    ]


def _modes(caplog: pytest.LogCaptureFixture) -> list[str]:
    prefix = "Compaction pass: mode="
    return [
        r.getMessage()[len(prefix) :].split(";")[0]
        for r in caplog.records
        if r.getMessage().startswith(prefix)
    ]


async def test_another_process_resumes_from_the_stored_view_and_sends_the_same(
    caplog: pytest.LogCaptureFixture,
) -> None:
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = InMemoryViewStore()
    session = AgentSession(session_id="moved")
    first = _registry(budget, [], view_store=store)
    host = _Rebuilding(transcript)
    await _pass(first, session, host.hand())
    host.answered(1)

    # The same next call on the first process, which still carries its view in memory.
    kept_registry = _registry(budget, [], view_store=InMemoryViewStore())
    kept_session = AgentSession(session_id="kept")
    kept_host = _Rebuilding(transcript)
    await _pass(kept_registry, kept_session, kept_host.hand())
    kept_host.answered(1)
    expected = await _pass(kept_registry, kept_session, kept_host.hand())

    # A second process: the session's state, the shared store, and no view in memory.
    second = _registry(budget, [], view_store=store)
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        sent = await _pass(second, session, host.hand())

    assert sent == expected
    assert _modes(caplog) == ["persisted view restored"]


def _outcome(caplog: pytest.LogCaptureFixture) -> str:
    (line,) = [
        r.getMessage() for r in caplog.records if r.getMessage().startswith("Compaction pass:")
    ]
    return line.rsplit(". ", 1)[-1].partition("; seconds:")[0].partition("; settled rounds")[0]


@pytest.mark.parametrize("event", ["branch", "rollback", "deletion", "relabel"])
@pytest.mark.parametrize("same_conversation", [False, True])
async def test_host_event_is_visible_to_a_warm_registry_before_it_uses_the_view(
    event: str, same_conversation: bool, caplog: pytest.LogCaptureFixture
) -> None:
    raw = _transcript(14, 10, 6)
    budget = _budget(raw, 0.6)
    store = InMemoryViewStore()
    session = AgentSession(session_id="watched")
    owner = _registry(budget, [], view_store=store)
    elsewhere = _registry(budget, [], view_store=store)
    await _pass(owner, session, copy.deepcopy(raw))
    expected = await _pass(_registry(budget, []), copy.deepcopy(session), copy.deepcopy(raw))
    await elsewhere.invalidate_view("watched" if same_conversation else "other", reason=event)

    with caplog.at_level(logging.INFO, logger=_LOGGER):
        sent = await _pass(owner, session, copy.deepcopy(raw))
    assert _outcome(caplog) == (f"rebuild reason={event}" if same_conversation else "incremental")
    assert sent == expected

    caplog.clear()
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _pass(_registry(budget, [], view_store=store), session, copy.deepcopy(raw))
    assert _outcome(caplog) == "incremental"


@pytest.mark.parametrize("lost", [(ViewPart.EARLIER,), (ViewPart.CURRENT,), tuple(ViewPart)])
async def test_losing_parts_after_a_rollback_was_rebuilt_reports_missing(
    lost: tuple[ViewPart, ...], caplog: pytest.LogCaptureFixture
) -> None:
    raw = _transcript(14, 10, 6)
    budget = _budget(raw, 0.6)
    store = InMemoryViewStore()
    session = AgentSession(session_id="rebuilt-rollback")
    warm = _registry(budget, [], view_store=store)
    await _pass(warm, session, copy.deepcopy(raw))
    owner = _registry(budget, [], view_store=store)
    await owner.invalidate_view(session, reason="rollback")
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _pass(owner, session, copy.deepcopy(raw))
    assert _outcome(caplog) == "rebuild reason=rollback"

    for part in lost:
        key = ViewKey(session.session_id, "agent", part)
        stored = await store.read(key)
        assert stored is not None
        await store.delete(key, etag=stored.etag)
    caplog.clear()
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _pass(_registry(budget, [], view_store=store), session, copy.deepcopy(raw))
    assert _outcome(caplog) == "rebuild reason=missing"

    caplog.clear()
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _pass(warm, session, copy.deepcopy(raw))
    assert _outcome(caplog) == "rebuild reason=rollback"


async def test_acknowledging_a_rebuild_preserves_a_concurrent_host_event(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class _ConcurrentInvalidation(InMemoryViewStore):
        async def write(self, key: ViewKey, data: dict[str, Any], *, etag: str | None) -> str:
            if key.part is ViewMetadata.INVALIDATION and "rebuilt" in data and self.interrupt:
                self.interrupt = False
                await owner.invalidate_view(session, reason="branch")
            return await super().write(key, data, etag=etag)

        interrupt = True

    raw = _transcript(14, 10, 6)
    budget = _budget(raw, 0.6)
    store = _ConcurrentInvalidation()
    session = AgentSession(session_id="concurrent-invalidation")
    owner = _registry(budget, [], view_store=store)
    await owner.invalidate_view(session, reason="rollback")
    await _pass(_registry(budget, [], view_store=store), session, copy.deepcopy(raw))
    assert not store.interrupt
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _pass(_registry(budget, [], view_store=store), session, copy.deepcopy(raw))
    assert _outcome(caplog) == "rebuild reason=branch"


@pytest.mark.parametrize("warm", [False, True])
@pytest.mark.parametrize("change", ["prompt", "settings", "unrelated"])
async def test_only_view_settings_invalidate_a_warm_or_stored_view(
    warm: bool, change: str, caplog: pytest.LogCaptureFixture
) -> None:
    raw = _transcript(14, 10, 6)
    budget = _budget(raw, 0.6)
    session = AgentSession(session_id="settings")
    store = InMemoryViewStore()
    writer = _registry(budget, [], view_store=store)
    await _pass(writer, session, copy.deepcopy(raw))
    reader = writer if warm else _registry(budget, [], view_store=store)
    reference = _registry(budget, [])
    replay = copy.deepcopy(session)
    for registry, target in ((reader, session), (reference, replay)):
        with registry.activate(target) as stack:
            strategy = cast(_Composed, stack.strategy)
            if change == "prompt":
                strategy.user_turns.prompt += " Use bullet points."
            elif change == "settings":
                strategy.tool_results.fallback.keep_tail_groups += 1
            else:
                target.state["unrelated"] = "host bookkeeping"
    expected = await _pass(reference, replay, copy.deepcopy(raw))
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        sent = await _pass(reader, session, copy.deepcopy(raw))
    assert _outcome(caplog) == (
        "incremental" if change == "unrelated" else "rebuild reason=settings"
    )
    assert sent == expected


@pytest.mark.parametrize("warm", [False, True])
@pytest.mark.parametrize("change", ["append", "edit", "delete", "relabel"])
async def test_only_append_only_history_can_resume_the_covered_tail(
    warm: bool, change: str, caplog: pytest.LogCaptureFixture
) -> None:
    raw = _transcript(14, 10, 6)
    raw.extend(Message("assistant", [f"Tail {i}"], message_id=f"tail-{i}") for i in range(3))
    budget = _budget(raw, 0.6)
    store = InMemoryViewStore()
    session = AgentSession(session_id="tail")
    writer = _registry(budget, [], view_store=store)
    await _pass(writer, session, copy.deepcopy(raw))
    if change == "append":
        raw.append(Message("user", ["A new turn."], message_id="new-turn"))
    elif change == "edit":
        raw[-1].contents[:] = [Content.from_text("Edited after storage.")]
    elif change == "delete":
        raw.pop()
    else:
        raw[-1].additional_properties["classification"] = "restricted"
    reader = writer if warm else _registry(budget, [], view_store=store)
    expected = await _pass(_registry(budget, []), copy.deepcopy(session), copy.deepcopy(raw))
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        sent = await _pass(reader, session, copy.deepcopy(raw))
    declined = {
        "edit": f"{CarryDecline.DEPARTS.value} (stored message 65 of 66)",
        "delete": f"{CarryDecline.SHORT.value} (65 of 66 handed)",
        "relabel": f"{CarryDecline.STORED_CHANGED.value} (stored message 65 of 66)",
    }.get(change)
    assert _outcome(caplog) == (
        "incremental"
        if declined is None
        else "rebuild reason=history_mismatch"
        + (f"; carried view declined: {declined}" if warm else "")
    )
    assert sent == expected


@pytest.mark.parametrize("bad", ["missing", "unreadable"])
@pytest.mark.parametrize("same_agent", [False, True])
async def test_missing_and_unreadable_parts_only_force_the_affected_agent_to_rebuild(
    bad: str, same_agent: bool, caplog: pytest.LogCaptureFixture
) -> None:
    raw = _transcript(14, 10, 6)
    budget = _budget(raw, 0.6)
    store = InMemoryViewStore()
    session = AgentSession(session_id="parts")
    await _pass(_registry(budget, [], view_store=store), session, copy.deepcopy(raw))
    await _pass(
        _registry(budget, [], view_store=store, view_agent="other"),
        AgentSession(session_id="parts"),
        copy.deepcopy(raw),
    )
    key = ViewKey("parts", "agent" if same_agent else "other", ViewPart.CURRENT)
    stored = await store.read(key)
    assert stored is not None
    if bad == "missing":
        await store.delete(key, etag=stored.etag)
    else:
        await store.write(key, {"version": "broken"}, etag=stored.etag)
    expected = await _pass(_registry(budget, []), copy.deepcopy(session), copy.deepcopy(raw))
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        sent = await _pass(_registry(budget, [], view_store=store), session, copy.deepcopy(raw))
    assert _outcome(caplog) == (f"rebuild reason={bad}" if same_agent else "incremental")
    assert sent == expected


async def test_the_earlier_part_is_written_again_only_when_it_changes() -> None:
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = _CountingStore()
    session = AgentSession(session_id="writes")
    registry = _registry(budget, [], view_store=store)
    host = _Rebuilding(transcript)

    for call in range(1, 5):
        await _pass(registry, session, host.hand())
        host.answered(call)

    assert store.writes[ViewPart.CURRENT] == 4
    assert store.writes[ViewPart.EARLIER] < store.writes[ViewPart.CURRENT]


async def test_a_view_bound_to_other_decisions_is_not_offered(
    caplog: pytest.LogCaptureFixture,
) -> None:
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = InMemoryViewStore()
    session = AgentSession(session_id="stale")
    await _pass(_registry(budget, [], view_store=store), session, _Rebuilding(transcript).hand())
    state = session.state["maf_compaction"]
    # A decision made after the parts were written: here, one more shed id.
    state["strategy"]["shed_ids"] = [*state["strategy"]["shed_ids"], "phantom"]

    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _pass(
            _registry(budget, [], view_store=store), session, _Rebuilding(transcript).hand()
        )

    refused = [r.getMessage() for r in caplog.records if "bound to other" in r.getMessage()]
    assert refused == [
        (
            "Compaction persisted view not offered: it is bound to other decisions or settings "
            "(decisions: shed_ids)."
        )
    ], refused
    assert _modes(caplog)[0].startswith("full")


async def test_the_host_can_invalidate_a_stored_view() -> None:
    transcript = _transcript(14, 10, 6)
    store = InMemoryViewStore()
    session = AgentSession(session_id="invalidated")
    registry = _registry(_budget(transcript, 0.6), [], view_store=store)
    await _pass(registry, session, _Rebuilding(transcript).hand())

    await registry.invalidate_view(session.session_id)

    for part in ViewPart:
        assert await store.read(ViewKey(session.session_id, "agent", part)) is None


async def test_a_failing_store_never_fails_the_pass(caplog: pytest.LogCaptureFixture) -> None:
    class _Broken(InMemoryViewStore):
        async def read(self, key: ViewKey) -> Any:
            raise OSError("unreachable")

        async def write(self, key: ViewKey, data: dict[str, Any], *, etag: str | None) -> str:
            raise OSError("unreachable")

    transcript = _transcript(14, 10, 6)
    session = AgentSession(session_id="broken")
    registry = _registry(_budget(transcript, 0.6), [], view_store=_Broken())

    with caplog.at_level(logging.INFO, logger=_LOGGER):
        sent = await _pass_guarded(registry, session, _Rebuilding(transcript).hand())

    assert sent
    # The read fails; with nothing observed the write is not attempted.
    assert sum("view store failed (OSError)" in r.getMessage() for r in caplog.records) == 1
    assert any("versions were not observed" in r.getMessage() for r in caplog.records)


async def _pass_guarded(registry: Any, session: AgentSession, messages: list[Message]) -> list[Any]:
    """:func:`_pass` through the guard the session middleware wraps view I/O in."""
    from maf_compaction._session import _guarded_view_io

    async def compact(messages: list[Message]) -> bool:
        with registry.activate(session) as stack:
            strategy = cast(_Composed, stack.strategy)
            await _guarded_view_io(registry._load_view(session.session_id, strategy))
            try:
                return await strategy.compact_before(messages, options={})
            except CompactionBudgetExceeded:
                return True
            finally:
                await _guarded_view_io(registry._persist_view(session.session_id, strategy))

    await apply_compaction(messages, strategy=compact)
    return list(project_included_messages(messages))


def test_a_linked_record_gets_the_same_durable_id_each_time_and_an_unlinked_one_none() -> None:
    from maf_compaction._artifacts import RECORD_ID_PREFIX
    from maf_compaction._record_replay import LINEAGE_KEY
    from maf_compaction._toolsummary import build_record_message, identify_record

    def linked(lineage: str) -> Message:
        record = build_record_message("Record: value-1 value-2")
        record.additional_properties[LINEAGE_KEY] = lineage
        return identify_record(record)

    first, again, other = linked("abc"), linked("abc"), linked("xyz")
    unlinked = identify_record(build_record_message("Record: value-1 value-2"))

    assert first.message_id == again.message_id
    assert str(first.message_id).startswith(RECORD_ID_PREFIX)
    assert other.message_id != first.message_id
    assert unlinked.message_id is None


async def test_a_view_published_during_a_pass_makes_its_write_conflict_and_drop_its_view(
    caplog: pytest.LogCaptureFixture,
) -> None:
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = InMemoryViewStore()
    slow, fast = _registry(budget, [], view_store=store), _registry(budget, [], view_store=store)
    session, other = AgentSession(session_id="race"), AgentSession(session_id="race")

    with slow.activate(session) as stack:
        strategy = cast(_Composed, stack.strategy)
        await slow._load_view("race", strategy)  # observes nothing stored
        await _pass(fast, other, _Rebuilding(transcript).hand())  # publishes meanwhile
        published = await store.read(ViewKey("race", "agent", ViewPart.CURRENT))
        await apply_compaction(_Rebuilding(transcript).hand(), strategy=_compactor(strategy))
        with caplog.at_level(logging.INFO, logger=_LOGGER):
            await slow._persist_view("race", strategy)
        assert not strategy.carries_view

    kept = await store.read(ViewKey("race", "agent", ViewPart.CURRENT))
    assert published is not None and kept is not None and kept.etag == published.etag
    assert any("another writer's is newer" in r.getMessage() for r in caplog.records)
    assert "race" not in slow._views


def _compactor(strategy: _Composed) -> Any:
    async def compact(messages: list[Message]) -> bool:
        try:
            return await strategy.compact_before(messages, options={})
        except CompactionBudgetExceeded:
            return True

    return compact


async def test_a_view_written_under_other_settings_is_not_offered(
    caplog: pytest.LogCaptureFixture,
) -> None:
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = InMemoryViewStore()
    session = AgentSession(session_id="settings")
    await _pass(_registry(budget, [], view_store=store), session, _Rebuilding(transcript).hand())
    reconfigured = _registry(budget, [], view_store=store)

    with reconfigured.activate(session) as stack:
        reconfiguring = cast(_Composed, stack.strategy)
        reconfiguring.user_turns.prompt = "Summarize differently."
        with caplog.at_level(logging.INFO, logger=_LOGGER):
            await reconfigured._load_view("settings", reconfiguring)
        assert not reconfiguring.has_saved_view

    refused = [r.getMessage() for r in caplog.records if "bound to other" in r.getMessage()]
    assert refused == [
        (
            "Compaction persisted view not offered: it is bound to other decisions or settings "
            "(settings)."
        )
    ], refused


def test_a_layout_json_refuses_is_no_saved_view_rather_than_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from maf_compaction import _saved_view

    monkeypatch.setattr(
        _saved_view,
        "_layout_data",
        lambda carried: {"sources": [], "order": [{"insert": {"v": float("nan")}}], "required": 0},
    )

    assert _saved_view.save_view(cast(Any, object()), {}) is None


async def test_release_and_eviction_drop_what_was_known_of_a_sessions_view() -> None:
    transcript = _transcript(14, 10, 6)
    registry = _registry(
        _budget(transcript, 0.6), [], view_store=InMemoryViewStore(), max_cached_sessions=1
    )
    first, second = AgentSession(session_id="first"), AgentSession(session_id="second")
    await _run_pass(registry, first, _Rebuilding(transcript).hand())
    assert "first" in registry._views and "first" in registry._handed

    await _run_pass(registry, second, _Rebuilding(transcript).hand())
    assert "first" not in registry._views
    # The evicted session's turn has not ended: its handed count stays until it does.
    assert registry._handed["first"].count > 0
    registry.release_carried_view("first")
    registry.release("second")
    assert registry._views == {} and registry._handed == {}


async def test_the_layout_is_built_off_the_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    transcript = _transcript(14, 10, 6)
    loop_thread = threading.get_ident()
    threads: list[int] = []
    original = _Composed.persisted_view_parts_or_skip

    def recorded(self: _Composed, **kwargs: Any) -> Any:
        threads.append(threading.get_ident())
        return original(self, **kwargs)

    monkeypatch.setattr(_Composed, "persisted_view_parts_or_skip", recorded)
    registry = _registry(_budget(transcript, 0.6), [], view_store=InMemoryViewStore())
    await _pass(registry, AgentSession(session_id="off"), _Rebuilding(transcript).hand())

    assert threads and all(thread != loop_thread for thread in threads)


async def test_after_invalidation_the_next_pass_rebuilds(
    caplog: pytest.LogCaptureFixture,
) -> None:
    transcript = _transcript(14, 10, 6)
    store = InMemoryViewStore()
    session = AgentSession(session_id="rebuilt")
    registry = _registry(_budget(transcript, 0.6), [], view_store=store)
    host = _Rebuilding(transcript)
    await _pass(registry, session, host.hand())
    host.answered(1)

    await registry.invalidate_view("rebuilt")
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _pass(registry, session, host.hand())

    assert _modes(caplog) == ["full (nothing carried or saved)"]
    with registry.activate(session), pytest.raises(RuntimeError, match="active compaction phase"):
        await registry.invalidate_view("rebuilt")


async def test_a_pass_resuming_its_own_layout_still_conflicts_with_a_view_published_meanwhile(
    caplog: pytest.LogCaptureFixture,
) -> None:
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = InMemoryViewStore()
    session = AgentSession(session_id="reuse")
    await _pass(_registry(budget, [], view_store=store), session, _Rebuilding(transcript).hand())
    slow, fast = _registry(budget, [], view_store=store), _registry(budget, [], view_store=store)

    with slow.activate(session) as stack:
        strategy = cast(_Composed, stack.strategy)
        # A layout of its own is pending, so the stored view is not loaded; the versions this
        # pass will write over must still be observed now.
        earlier = await store.read(ViewKey("reuse", "agent", ViewPart.EARLIER))
        current = await store.read(ViewKey("reuse", "agent", ViewPart.CURRENT))
        assert earlier is not None and current is not None
        offer = strategy.persisted_view_offer(earlier.data["layout"], current.data["layout"])
        assert offer is not None
        strategy.restore_saved_view(offer)
        await slow._load_view("reuse", strategy)
        await _pass(fast, AgentSession(session_id="reuse"), _Rebuilding(transcript).hand())
        published = await store.read(ViewKey("reuse", "agent", ViewPart.CURRENT))
        await apply_compaction(_Rebuilding(transcript).hand(), strategy=_compactor(strategy))
        with caplog.at_level(logging.INFO, logger=_LOGGER):
            await slow._persist_view("reuse", strategy)

    kept = await store.read(ViewKey("reuse", "agent", ViewPart.CURRENT))
    assert published is not None and kept is not None and kept.etag == published.etag
    assert any("another writer's is newer" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize(
    "reconfigure",
    [
        pytest.param(
            lambda s: setattr(s.tool_results.fallback, "keep_tail_groups", 99), id="fallback"
        ),
        pytest.param(lambda s: s.user_turns.summary_options.update(temperature=0.9), id="options"),
        pytest.param(
            lambda s: s.user_turns.summary_options.update(stop=["new"]), id="nested-options"
        ),
    ],
)
async def test_a_view_written_under_other_fallback_or_summary_options_is_not_offered(
    reconfigure: Any, caplog: pytest.LogCaptureFixture
) -> None:
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = InMemoryViewStore()
    session = AgentSession(session_id="nested")
    await _pass(_registry(budget, [], view_store=store), session, _Rebuilding(transcript).hand())
    reconfigured = _registry(budget, [], view_store=store)

    with reconfigured.activate(session) as stack:
        reconfiguring = cast(_Composed, stack.strategy)
        reconfigure(reconfiguring)
        with caplog.at_level(logging.INFO, logger=_LOGGER):
            await reconfigured._load_view("nested", reconfiguring)
        assert not reconfiguring.has_saved_view

    assert any("other decisions or settings" in r.getMessage() for r in caplog.records)


async def test_a_session_moving_between_processes_does_not_rewrite_an_unchanged_earlier_part(
    caplog: pytest.LogCaptureFixture,
) -> None:
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = _CountingStore()
    session = AgentSession(session_id="handoff")
    host = _Rebuilding(transcript)

    with caplog.at_level(logging.INFO, logger=_LOGGER):
        for call in range(1, 5):
            # A fresh process each call: nothing carried, the view comes from the store.
            await _pass(_registry(budget, [], view_store=store), session, host.hand())
            host.answered(call)

    assert "persisted view restored" in _modes(caplog)
    assert store.writes[ViewPart.CURRENT] == 4
    assert store.writes[ViewPart.EARLIER] < store.writes[ViewPart.CURRENT]


async def test_a_pass_whose_pre_pass_read_failed_does_not_write_over_a_view_published_meanwhile(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from maf_compaction._session import _guarded_view_io

    class _Flaky(InMemoryViewStore):
        down = True

        async def read(self, key: ViewKey) -> Any:
            if self.down:
                raise OSError("unreachable")
            return await super().read(key)

    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = _Flaky()
    slow, fast = _registry(budget, [], view_store=store), _registry(budget, [], view_store=store)
    session = AgentSession(session_id="flaky")

    with slow.activate(session) as stack:
        strategy = cast(_Composed, stack.strategy)
        await _guarded_view_io(slow._load_view("flaky", strategy))  # the read fails
        store.down = False  # the store recovers, and another process publishes
        await _pass(fast, AgentSession(session_id="flaky"), _Rebuilding(transcript).hand())
        published = await store.read(ViewKey("flaky", "agent", ViewPart.CURRENT))
        await apply_compaction(_Rebuilding(transcript).hand(), strategy=_compactor(strategy))
        with caplog.at_level(logging.INFO, logger=_LOGGER):
            await slow._persist_view("flaky", strategy)
        assert not strategy.carries_view

    kept = await store.read(ViewKey("flaky", "agent", ViewPart.CURRENT))
    assert published is not None and kept is not None and kept.etag == published.etag
    assert any("versions were not observed" in r.getMessage() for r in caplog.records)


async def test_invalidation_deletes_the_versions_stored_now_not_those_a_pass_observed() -> None:
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = InMemoryViewStore()
    session = AgentSession(session_id="moved-on")
    first = _registry(budget, [], view_store=store)
    await _pass(first, session, _Rebuilding(transcript).hand())
    # Another process publishes newer parts after the first one last saw them.
    await _pass(
        _registry(budget, [], view_store=store),
        AgentSession(session_id="moved-on"),
        _Rebuilding(transcript).hand(),
    )

    await first.invalidate_view("moved-on")

    for part in ViewPart:
        assert await store.read(ViewKey("moved-on", "agent", part)) is None


async def test_a_setting_json_cannot_represent_disables_the_persisted_view() -> None:
    transcript = _transcript(14, 10, 6)
    store = _CountingStore()
    session = AgentSession(session_id="opaque")
    registry = _registry(_budget(transcript, 0.6), [], view_store=store)

    with registry.activate(session) as stack:
        cast(_Composed, stack.strategy).user_turns.summary_options["opaque"] = object()
    await _pass(registry, session, _Rebuilding(transcript).hand())

    assert sum(store.writes.values()) == 0


async def test_a_stored_view_is_parsed_and_joined_off_the_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = InMemoryViewStore()
    session = AgentSession(session_id="restored")
    await _pass(_registry(budget, [], view_store=store), session, _Rebuilding(transcript).hand())
    loop_thread = threading.get_ident()
    threads: list[int] = []
    original = _Composed.persisted_view_offer

    def recorded(self: _Composed, earlier: str, current: str) -> Any:
        threads.append(threading.get_ident())
        return original(self, earlier, current)

    monkeypatch.setattr(_Composed, "persisted_view_offer", recorded)
    fresh = _registry(budget, [], view_store=store)
    with fresh.activate(session) as stack:
        strategy = cast(_Composed, stack.strategy)
        await fresh._load_view("restored", strategy)
        assert strategy.has_saved_view

    assert threads and all(thread != loop_thread for thread in threads)


# Module-level lambdas all share the qualified name ``<lambda>``: only their code differs.
_REWRITERS = (
    lambda attempt: f"Rewrite tighter, attempt {attempt}.",
    lambda attempt: f"Rewrite tighter, attempt {attempt}.",
    lambda attempt: f"Rewrite looser, attempt {attempt}.",
)


@pytest.mark.parametrize(
    ("resuming", "offered"),
    [
        pytest.param(_REWRITERS[1], True, id="same-code"),
        pytest.param(_REWRITERS[2], False, id="other-code"),
    ],
)
async def test_a_callable_setting_is_bound_by_its_code_not_only_its_name(
    resuming: Any, offered: bool
) -> None:
    assert resuming.__qualname__ == _REWRITERS[0].__qualname__
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = InMemoryViewStore()
    session = AgentSession(session_id="callable")
    writer = _registry(budget, [], view_store=store)
    with writer.activate(session) as stack:
        cast(_Composed, stack.strategy).rewrite_prompt = _REWRITERS[0]
    await _pass(writer, session, _Rebuilding(transcript).hand())

    reader = _registry(budget, [], view_store=store)
    with reader.activate(session) as stack:
        strategy = cast(_Composed, stack.strategy)
        strategy.rewrite_prompt = resuming
        await reader._load_view("callable", strategy)
        assert strategy.has_saved_view is offered


async def _run_pass(registry: Any, session: AgentSession, messages: list[Message]) -> None:
    """:func:`_pass` with the turn's handed count kept, as the session middleware keeps it."""

    async def compact(messages: list[Message]) -> bool:
        with registry.activate(session) as stack:
            strategy = cast(_Composed, stack.strategy)
            await registry._load_view(session.session_id, strategy)
            handed = list(messages)
            try:
                return await strategy.compact_before(messages, options={})
            except CompactionBudgetExceeded:
                return True
            finally:
                await registry._persist_handed_view(session.session_id, strategy, handed)

    await apply_compaction(messages, strategy=compact)


def _call_pair(
    message_id: str | None,
    arguments: str,
    occurrence: str | None,
    *,
    size: int = 400,
    call_id: str = "run1",
) -> list[Message]:
    call: dict[str, Any] = {
        "type": "function_call",
        "call_id": call_id,
        "name": "read",
        "arguments": arguments,
    }
    result: dict[str, Any] = {"type": "function_result", "call_id": call_id, "result": "z" * size}
    if occurrence is not None:
        call["id"] = result["id"] = occurrence
    return [
        Message("assistant", [call], message_id=message_id),
        Message("tool", [result], message_id=f"results_{call_id}"),
    ]


async def test_a_turn_resumes_a_view_whose_run_produced_messages_the_host_stores_differently(
    caplog: pytest.LogCaptureFixture,
) -> None:
    import copy

    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = InMemoryViewStore()
    session = AgentSession(session_id="replayed")
    first = _registry(budget, [], view_store=store)

    # Turn 1: the first pass is handed what the host stored, a later one also the run's own
    # call and a result large enough that the pass compacts it, as the run holds them.
    in_run = copy.deepcopy(transcript)
    await _run_pass(first, session, in_run)
    handed = first._handed["replayed"].count
    await _run_pass(
        first, session, [*in_run, *_call_pair("calls_run1", "{}", "af-call-1", size=20_000)]
    )
    await first._end_turn("replayed")
    stored = await store.read(ViewKey("replayed", "agent", ViewPart.CURRENT))
    assert stored is not None and stored.data["end"] == handed  # the run's own pair left out
    assert "replayed" not in first._handed  # the turn's count goes with the turn

    # Turn 2 in another process: the host replays its stored copies, which carry another
    # message id, the empty arguments written differently and no occurrence id.
    replayed = [
        *copy.deepcopy(transcript),
        *_call_pair("4d61518e-aaaa", "", None, size=20_000),
        Message("assistant", ["Done."], message_id="answer1"),
        Message("user", ["Next question."], message_id="question-next"),
    ]
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _run_pass(_registry(budget, [], view_store=store), session, replayed)

    assert _modes(caplog)[0].startswith("persisted view"), _modes(caplog)


@pytest.mark.parametrize(("result_size", "moves"), [(400, False), (20_000, True)])
async def test_a_stored_history_pass_that_moves_the_decisions_writes_the_view_again(
    caplog: pytest.LogCaptureFixture, result_size: int, moves: bool
) -> None:
    """#3067: the stored-history pass decides on what the run produced, after its last per-call
    write. The next turn declined that write as bound to other decisions."""
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = _CountingStore()
    session = AgentSession(session_id="stored")
    first = _registry(budget, [], view_store=store)
    in_run = copy.deepcopy(transcript)
    await _run_pass(first, session, in_run)
    pair = _call_pair("calls_run1", "{}", "af-call-1", size=result_size)
    await _run_pass(first, session, [*in_run, *pair])
    stored = [
        *copy.deepcopy(transcript),
        *copy.deepcopy(pair),
        Message("assistant", ["Done."], message_id="answer1"),
    ]
    session.state["in_memory"] = {"messages": stored}
    written = sum(store.writes.values())
    provider = SessionCompactionProvider(first, tokenizer=TOKENIZER, before=False)
    await provider.after_run(agent=None, session=session, context=None, state={})
    assert (sum(store.writes.values()) > written) is moves

    def next_turn() -> list[Message]:
        return [*copy.deepcopy(stored), Message("user", ["Next."], message_id="question-next")]

    rebuilt = AgentSession(session_id="rebuilt")
    rebuilt.state.update(copy.deepcopy(session.state))
    expected = await _pass(_registry(budget, []), rebuilt, next_turn())
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        sent = await _pass(_registry(budget, [], view_store=store), session, next_turn())

    assert _modes(caplog) == ["persisted view restored"]
    assert sent == expected


async def _unwritten_pass(registry: Any, session: AgentSession, messages: list[Message]) -> None:
    """A per-call pass that reads the view and decides, and writes nothing."""

    async def compact(messages: list[Message]) -> bool:
        with registry.activate(session) as stack:
            strategy = cast(_Composed, stack.strategy)
            await registry._load_view(session.session_id, strategy)
            try:
                return await strategy.compact_before(messages, options={})
            except CompactionBudgetExceeded:
                return True

    await apply_compaction(messages, strategy=compact)


async def test_a_stored_history_pass_writes_the_view_again_after_a_later_pass_moved_its_decisions(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """#3067: a pass after the turn's last write, one that wrote nothing, moved the decisions
    that write is bound to, and the stored-history pass found nothing more to decide. The next
    turn declined the view; what the view is bound to is what decides whether it is written."""
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = _CountingStore()
    session = AgentSession(session_id="moved-after-write")
    first = _registry(budget, [], view_store=store)
    in_run = copy.deepcopy(transcript)
    await _run_pass(first, session, in_run)
    pair = _call_pair("calls_run1", "{}", "af-call-1", size=20_000)
    await _run_pass(first, session, [*in_run, *pair])
    later = _call_pair("calls_run2", "{}", "af-call-2", size=20_000, call_id="run2")
    answer = Message("assistant", ["Done."], message_id="answer1")
    await _unwritten_pass(first, session, [*in_run, *pair, *later, copy.deepcopy(answer)])
    stored = [*copy.deepcopy(transcript), *copy.deepcopy(pair), *copy.deepcopy(later), answer]
    session.state["in_memory"] = {"messages": stored}
    with first.activate(session) as stack:
        left = cast(_Composed, stack.strategy).view_decisions_digest()
    written = sum(store.writes.values())
    provider = SessionCompactionProvider(first, tokenizer=TOKENIZER, before=False)
    await provider.after_run(agent=None, session=session, context=None, state={})
    with first.activate(session) as stack:
        assert cast(_Composed, stack.strategy).view_decisions_digest() == left
    assert sum(store.writes.values()) > written

    def next_turn() -> list[Message]:
        return [*copy.deepcopy(stored), Message("user", ["Next."], message_id="question-next")]

    rebuilt = AgentSession(session_id="rebuilt")
    rebuilt.state.update(copy.deepcopy(session.state))
    expected = await _pass(_registry(budget, []), rebuilt, next_turn())
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        sent = await _pass(_registry(budget, [], view_store=store), session, next_turn())

    assert _modes(caplog) == ["persisted view restored"]
    assert sent == expected


async def test_a_stored_history_pass_writes_no_view_this_process_did_not_write_or_restore() -> None:
    """Of a view this process neither wrote nor restored, the decisions it is bound to are not
    known, and a turn whose passes wrote none has no view of its own to keep current."""
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = _CountingStore()
    session = AgentSession(session_id="nothing-written")
    first = _registry(budget, [], view_store=store)
    in_run = copy.deepcopy(transcript)
    await _unwritten_pass(first, session, in_run)
    pair = _call_pair("calls_run1", "{}", "af-call-1", size=20_000)
    session.state["in_memory"] = {
        "messages": [
            *copy.deepcopy(transcript),
            *copy.deepcopy(pair),
            Message("assistant", ["Done."], message_id="answer1"),
        ]
    }
    with first.activate(session) as stack:
        before = cast(_Composed, stack.strategy).view_decisions_digest()

    provider = SessionCompactionProvider(first, tokenizer=TOKENIZER, before=False)
    await provider.after_run(agent=None, session=session, context=None, state={})

    with first.activate(session) as stack:
        assert cast(_Composed, stack.strategy).view_decisions_digest() != before
    assert sum(store.writes.values()) == 0


async def test_a_stored_history_pass_records_an_item_the_host_rewrote_on_a_call_as_first_handed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """#3067: a host copies each stored message for a call, sharing its items, and its strategy
    collapses an old item in place, noted. The stored item is rewritten with it, and the next
    turn reads it in its first form."""
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = _CountingStore()
    session = AgentSession(session_id="stored-rewrite")
    first = _registry(budget, [], view_store=store)
    history = copy.deepcopy(transcript)
    item = next(c for c in history[3].contents if c.type == "text")

    def hand(messages: list[Message]) -> list[Message]:
        copies = [copy.copy(m) for m in messages]
        for clone, message in zip(copies, messages, strict=True):
            clone.additional_properties = dict(message.additional_properties)
        return copies

    def untouched(messages: list[Message]) -> None:
        return None

    def collapse(messages: list[Message]) -> None:
        item.text = "See the newer copy of this result."

    in_run = hand(history)
    await _host_run_pass(first, session, in_run, untouched, noted=True)
    pair = _call_pair("calls_run1", "{}", "af-call-1", size=20_000)
    await _host_run_pass(first, session, [*in_run, *pair], collapse, noted=True)
    stored = [*history, *copy.deepcopy(pair), Message("assistant", ["Done."], message_id="answer1")]
    session.state["in_memory"] = {"messages": stored}
    written = sum(store.writes.values())
    provider = SessionCompactionProvider(first, tokenizer=TOKENIZER, before=False)
    await provider.after_run(agent=None, session=session, context=None, state={})
    assert sum(store.writes.values()) > written

    next_turn = [*hand(stored), Message("user", ["Next."], message_id="question-next")]
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _host_run_pass(
            _registry(budget, [], view_store=store), session, next_turn, untouched, noted=True
        )

    assert _modes(caplog)[0] == "persisted view restored", _modes(caplog)


async def test_the_turns_handed_count_goes_with_a_released_view_and_an_invalidation() -> None:
    transcript = _transcript(14, 10, 6)
    registry = _registry(_budget(transcript, 0.6), [], view_store=InMemoryViewStore())
    session = AgentSession(session_id="counted")

    await _run_pass(registry, session, _Rebuilding(transcript).hand())
    assert "counted" in registry._handed
    registry.release_carried_view("counted")  # a host's own end of a run, as at a stop
    assert "counted" not in registry._handed

    await _run_pass(registry, session, _Rebuilding(transcript).hand())
    assert "counted" in registry._handed
    await registry.invalidate_view(session)  # a rollback mid-turn shortens the history
    assert "counted" not in registry._handed


@pytest.mark.parametrize(
    ("resumed", "user_messages"), [(True, True), (False, True), (False, False)]
)
async def test_a_cut_that_would_leave_out_a_record_of_handed_sources_moves_to_the_turns_start(
    monkeypatch: pytest.MonkeyPatch, resumed: bool, user_messages: bool
) -> None:
    """A record left out of the cut can stand for a handed source only in a resumed turn.

    A record stands for records on its own side of the turn boundary. When the host handed
    part of the current turn, as a run resumed after an approval is, a record after the run's
    messages may stand for one of those handed sources, and the view is cut at the turn's user
    message instead (#3241). When the handed list ends at that message the record cannot, and
    the view is written there as it is (#3115). Either way the current part holds the user
    message alone. With no user message no turn has started, every record is on one side, and
    it is not written.
    """
    from maf_compaction import _composed, _saved_view

    transcript = _transcript(14, 10, 6)
    registry = _registry(_budget(transcript, 0.6), [], view_store=InMemoryViewStore())
    session = AgentSession(session_id="merged")
    in_run = copy.deepcopy(transcript)
    if not user_messages:
        in_run = [message for message in in_run if message.role != "user"]
    if resumed:
        in_run += _call_pair("calls_run0", "{}", "af-call-0", call_id="run0")
    await _run_pass(registry, session, in_run)
    handed = registry._handed["merged"].count
    await _run_pass(registry, session, [*in_run, *_call_pair("calls_run1", "{}", "af-call-1")])
    strategy = cast(_Composed, registry._cache["merged"].strategy)
    layout_data = _saved_view._layout_data

    def with_merge_after_the_run(carried: Any) -> Any:
        # A merged record placed after the run's own messages, as a merge spanning handed and
        # produced records is; it names no summary sources, so the split puts it after them.
        data = layout_data(carried)
        assert not isinstance(data, LayoutGap)
        merged = Message("assistant", ["Merged record."], message_id="merge1").to_dict()
        return {**data, "order": [*data["order"], {"insert": merged}]}

    monkeypatch.setattr(_composed, "_layout_data", with_merge_after_the_run)

    parts = strategy.persisted_view_parts(handed_sources=handed)
    if user_messages:
        assert parts is not None
        assert [source[4] for source in json.loads(parts[2])["sources"]] == [
            transcript[-1].message_id
        ]
    else:
        assert parts is None
        # One handed source and no user message: source 0 is no turn's start.
        assert strategy.persisted_view_parts(handed_sources=1) is None
    assert strategy.persisted_view_parts() is not None


async def test_a_stored_user_summary_ending_the_handed_list_is_no_turn_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The handed list ends with a stored user summary after a record of the current turn.

    Merge batching passes a user summary over when it looks for the turn's start, so the
    handed record before it is the current turn's and a record after the run's messages may
    stand for it. The cut cannot move to the turn's user message either, since the summary
    after it would put the turn's start in the earlier part: the write is skipped.
    """
    from agent_framework._compaction import (
        GROUP_ANNOTATION_KEY,
        SUMMARY_OF_GROUP_IDS_KEY,
        SUMMARY_OF_MESSAGE_IDS_KEY,
    )

    from maf_compaction import _composed, _saved_view
    from maf_compaction._artifacts import USER_SUMMARY_MARKER

    transcript = _transcript(14, 10, 6)
    registry = _registry(_budget(transcript, 0.6), [], view_store=InMemoryViewStore())
    session = AgentSession(session_id="summary-last")
    summary = Message(
        role="user", contents=[USER_SUMMARY_MARKER + " A summary."], message_id="stored-summary"
    )
    summary.additional_properties[GROUP_ANNOTATION_KEY] = {
        SUMMARY_OF_MESSAGE_IDS_KEY: ["earlier"],
        SUMMARY_OF_GROUP_IDS_KEY: ["earlier"],
    }
    in_run = [
        *copy.deepcopy(transcript),
        *_call_pair("calls_run0", "{}", "af-call-0", call_id="run0"),
        summary,
    ]
    await _run_pass(registry, session, in_run)
    handed = registry._handed["summary-last"].count
    await _run_pass(registry, session, [*in_run, *_call_pair("calls_run1", "{}", "af-call-1")])
    strategy = cast(_Composed, registry._cache["summary-last"].strategy)
    layout_data = _saved_view._layout_data

    def with_merge_after_the_run(carried: Any) -> Any:
        data = layout_data(carried)
        assert not isinstance(data, LayoutGap)
        merged = Message("assistant", ["Merged record."], message_id="merge1").to_dict()
        return {**data, "order": [*data["order"], {"insert": merged}]}

    monkeypatch.setattr(_composed, "_layout_data", with_merge_after_the_run)

    assert strategy.persisted_view_parts(handed_sources=handed) is None
    assert strategy.persisted_view_parts() is not None


async def test_a_pending_record_requests_bookkeeping_does_not_unbind_a_stored_view(
    caplog: pytest.LogCaptureFixture,
) -> None:
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = InMemoryViewStore()
    session = AgentSession(session_id="bookkeeping")
    await _pass(_registry(budget, [], view_store=store), session, _Rebuilding(transcript).hand())
    records = session.state["maf_compaction"]["strategy"]["decisions"]["records"]
    # What a later model answer does to a pending request's targets, after the pass wrote.
    records["value_target_groups"] = int(records.get("value_target_groups", 0)) + 1
    records["value_target_anchor"] = "a-later-anchor"

    resuming = _registry(budget, [], view_store=store)
    with resuming.activate(session) as stack:
        strategy = cast(_Composed, stack.strategy)
        with caplog.at_level(logging.INFO, logger=_LOGGER):
            await resuming._load_view("bookkeeping", strategy)
        assert strategy.has_saved_view, [r.getMessage() for r in caplog.records]


def test_view_binding_distinguishes_merge_progress_from_policy_and_applied_merges() -> None:
    from test_merge_coverage import _configured

    strategy = _configured(merge_coverage_floor=0.7)
    binding = strategy.persisted_view_binding("earlier", "current")
    assert binding is not None
    progress = strategy.session_state()
    progress["searched_records"] = [["start", 1000, 2, "records", 2, True, None]]
    progress["search_prompt"] = "prompt"
    progress["record_input_fits"] = [["prompt", "record", 1000, True]]
    progress["batch_resume"] = ["prompt", 1000, 4, "records", 2]
    progress["pending_merges"] = [[2, "records", 1, "prompt", 1000]]
    refused = {"digest": "source digest", "count": 2, "policy": "prompt"}
    progress["refused_merges"] = progress["split_merges"] = [refused]
    progress["merge_coverage"].update(
        current=0.75,
        answers=[dict(sources="records", count=2, text="candidate", total=4, kept=3, guarded=True)],
    )
    progress["decisions"].update(
        wait_since=3, anchor="last", quiet_through=4, declined_behind="old"
    )
    strategy.restore_session_state(progress)
    assert strategy.persisted_view_binding("earlier", "current") == binding
    assert strategy.session_state() == progress

    reconfigured = _configured(merge_coverage_floor=0.6)
    reconfigured.restore_session_state(progress)
    assert reconfigured.persisted_view_binding("earlier", "current") != binding
    progress["kept_records"] = [{"transcript": "source text", "source_count": 2, "text": "merged"}]
    strategy.restore_session_state(progress)
    assert strategy.persisted_view_binding("earlier", "current") != binding


async def test_a_turn_whose_stack_was_evicted_keeps_its_handed_count() -> None:
    transcript = _transcript(14, 10, 6)
    store = InMemoryViewStore()
    registry = _registry(_budget(transcript, 0.6), [], view_store=store, max_cached_sessions=1)
    session, other = AgentSession(session_id="evicted"), AgentSession(session_id="other")
    in_run = copy.deepcopy(transcript)
    await _run_pass(registry, session, in_run)
    handed = registry._handed["evicted"].count
    key = ViewKey("evicted", "agent", ViewPart.CURRENT)
    assert await store.read(key) is not None

    await _run_pass(registry, other, _Rebuilding(transcript).hand())  # evicts the turn's stack
    await _run_pass(
        registry, session, [*in_run, *_call_pair("calls_run1", "{}", "af-call-1", size=20_000)]
    )

    assert registry._handed["evicted"].count == handed
    assert not registry._handed["evicted"].mapped
    assert await store.read(key) is None


async def test_without_a_view_store_no_handed_count_is_kept() -> None:
    transcript = _transcript(14, 10, 6)
    registry = _registry(_budget(transcript, 0.6), [])
    session = AgentSession(session_id="storeless")

    await _run_pass(registry, session, _Rebuilding(transcript).hand())

    assert registry._handed == {}


async def test_a_failed_delete_retries_the_turns_version_on_its_next_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transcript = _transcript(14, 10, 6)
    store = InMemoryViewStore()
    registry = _registry(_budget(transcript, 0.6), [], view_store=store)
    session = AgentSession(session_id="dropped")
    in_run = copy.deepcopy(transcript)
    await _run_pass(registry, session, in_run)
    key = ViewKey("dropped", "agent", ViewPart.CURRENT)
    stored = await store.read(key)
    assert stored is not None

    attempted: list[tuple[ViewKey, str]] = []

    async def unavailable(key: ViewKey, *, etag: str) -> None:
        attempted.append((key, etag))
        raise OSError("store unavailable")

    cast(_Composed, registry._cache["dropped"].strategy).forget_carried_view()
    session.state["maf_compaction"]["strategy"]["shed_ids"].append("another-shed-id")
    with monkeypatch.context() as patch:
        patch.setattr(store, "delete", unavailable)
        await _guarded_run_pass(registry, session, copy.deepcopy(transcript))
    assert attempted == [(key, stored.etag)]
    assert not registry._handed["dropped"].mapped
    assert await store.read(key) == stored
    await _guarded_run_pass(registry, session, copy.deepcopy(transcript))
    assert await store.read(key) is None


async def test_a_turn_retires_a_restored_view_even_if_its_first_write_was_skipped(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = InMemoryViewStore()
    session = AgentSession(session_id="declined")
    await _run_pass(_registry(budget, [], view_store=store), session, copy.deepcopy(transcript))
    key = ViewKey("declined", "agent", ViewPart.CURRENT)
    stored = await store.read(key)
    assert stored is not None

    registry = _registry(budget, [], view_store=store, stored_view_covers_run=False)
    with monkeypatch.context() as patch, caplog.at_level(logging.INFO, logger=_LOGGER):
        patch.setattr(
            _Composed,
            "persisted_view_parts_or_skip",
            lambda *args, **kwargs: ViewWriteSkip.DECISIONS_MOVED,
        )
        await _run_pass(registry, session, copy.deepcopy(transcript))
    assert _modes(caplog) == ["persisted view restored"]
    assert await store.read(key) == stored
    caplog.clear()

    # A list that no longer fits the carried view: an earlier message reads differently.
    changed = copy.deepcopy(transcript)
    changed[3] = Message(changed[3].role, ["Rewritten by the host."], message_id="rewritten")
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _run_pass(registry, session, [*changed, *_call_pair("calls_run1", "{}", None)])

    assert _modes(caplog) == ["full (carried view declined)"], _modes(caplog)
    assert registry._handed["declined"].mapped is False
    assert await store.read(key) == stored
    await _run_pass(
        registry, session, [*changed, *_call_pair("calls_run1", "{}", None, size=20_000)]
    )
    assert await store.read(key) is None


async def test_an_unmapped_turn_leaves_another_writers_view_restorable(
    caplog: pytest.LogCaptureFixture,
) -> None:
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = InMemoryViewStore()
    registry = _registry(budget, [], view_store=store)
    session = AgentSession(session_id="concurrent")
    await _run_pass(registry, session, copy.deepcopy(transcript))

    peer = copy.deepcopy(session)
    await _run_pass(_registry(budget, [], view_store=store), peer, copy.deepcopy(transcript))
    current = ViewKey(session.session_id, "agent", ViewPart.CURRENT)
    published = await store.read(current)
    assert published is not None
    cast(_Composed, registry._cache[session.session_id].strategy).forget_carried_view()
    for _ in range(2):
        await _run_pass(registry, session, copy.deepcopy(transcript))

    assert await store.read(current) == published
    assert registry._view_turns[session.session_id].conflicts == 1
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _run_pass(_registry(budget, [], view_store=store), peer, copy.deepcopy(transcript))
    assert _modes(caplog) == ["persisted view restored"]


async def test_a_declined_stored_view_logs_where_and_why_it_stopped_matching(
    caplog: pytest.LogCaptureFixture,
) -> None:
    import copy

    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = InMemoryViewStore()
    session = AgentSession(session_id="why")
    await _pass(_registry(budget, [], view_store=store), session, copy.deepcopy(transcript))

    changed = copy.deepcopy(transcript)
    original_id = changed[3].message_id
    changed[3] = Message(changed[3].role, ["Rewritten by the host."], message_id="rewritten")
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _pass(_registry(budget, [], view_store=store), session, changed)

    (line,) = [r.getMessage() for r in caplog.records if "saved view declined" in r.getMessage()]
    assert "fewer handed messages match than the layout needs" in line, line
    assert "at=3 source=3" in line and f"role={changed[3].role}" in line, line
    assert "handed_id=rewritten" in line and f"layout_id={original_id}" in line, line
    assert "Rewritten" not in line  # ids and roles only, never content


async def test_a_renamed_message_declines_with_both_ids_in_the_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    import copy

    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = InMemoryViewStore()
    session = AgentSession(session_id="renamed")
    await _pass(_registry(budget, [], view_store=store), session, copy.deepcopy(transcript))

    renamed = copy.deepcopy(transcript)
    original_id = renamed[3].message_id
    renamed[3].message_id = "renamed-by-the-host"  # the same content under another id
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _pass(_registry(budget, [], view_store=store), session, renamed)

    (line,) = [r.getMessage() for r in caplog.records if "saved view declined" in r.getMessage()]
    assert "host state is not one the layout accepts" in line, line
    assert "handed_id=renamed-by-the-host" in line and f"layout_id={original_id}" in line, line


async def _host_pass(
    registry: Any,
    session: AgentSession,
    messages: list[Message],
    rewrite: Any,
    *,
    noted: bool,
) -> None:
    """:func:`_pass` behind a host strategy that rewrites messages in place before the package."""

    async def compact(messages: list[Message]) -> bool:
        with registry.activate(session) as stack:
            strategy = cast(_Composed, stack.strategy)
            await registry._load_view(session.session_id, strategy)
            try:
                return await strategy.compact_before(messages, options={})
            except CompactionBudgetExceeded:
                return True
            finally:
                await registry._persist_view(session.session_id, strategy)

    async def host(messages: list[Message]) -> bool:
        async with handed_form(messages) if noted else contextlib.nullcontext():
            rewrite(messages)
            return await compact(messages)

    await apply_compaction(messages, strategy=host)


@pytest.mark.parametrize("noted", [True, False])
async def test_a_host_rewrite_of_an_old_message_keeps_the_view_only_when_the_handed_form_is_noted(
    caplog: pytest.LogCaptureFixture, noted: bool
) -> None:
    """A host that collapses an earlier copy of a repeated result once a newer copy arrives
    rewrites an old message on a later turn, although the message it stores never changed."""
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = InMemoryViewStore()
    session = AgentSession(session_id=f"host-rewrite-{noted}")

    def untouched(messages: list[Message]) -> None:
        return None

    def collapse(messages: list[Message]) -> None:
        messages[3].contents[:] = [Content.from_text("See the newer copy of this result.")]

    await _host_pass(
        _registry(budget, [], view_store=store),
        session,
        copy.deepcopy(transcript),
        untouched,
        noted=noted,
    )
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _host_pass(
            _registry(budget, [], view_store=store),
            session,
            copy.deepcopy(transcript),
            collapse,
            noted=noted,
        )

    if noted:
        assert _modes(caplog) == ["persisted view restored"], _modes(caplog)
    else:
        assert _modes(caplog) == ["full (persisted view declined)"], _modes(caplog)


async def test_the_handed_form_is_dropped_when_the_block_ends_and_ignores_another_message() -> None:
    first = Message("user", ["as handed"], message_id="m1")
    other = Message("user", ["as handed"], message_id="m1")
    async with handed_form([first]):
        first.contents[:] = [Content.from_text("rewritten")]
        assert handed_digest(first, current=None) == content_digest(
            [Content.from_text("as handed")]
        )
        assert handed_digest(other, current="now") == "now"
    assert handed_digest(first, current="now") == "now"


async def _host_run_pass(
    registry: Any, session: AgentSession, messages: list[Message], rewrite: Any, *, noted: bool
) -> None:
    """:func:`_run_pass` behind a host strategy that rewrites messages in place before it."""

    async def host(messages: list[Message]) -> bool:
        async with handed_form(messages) if noted else contextlib.nullcontext():
            rewrite(messages)
            with registry.activate(session) as stack:
                strategy = cast(_Composed, stack.strategy)
                await registry._load_view(session.session_id, strategy)
                handed = list(messages)
                try:
                    return await strategy.compact_before(messages, options={})
                except CompactionBudgetExceeded:
                    return True
                finally:
                    await registry._persist_handed_view(session.session_id, strategy, handed)

    await apply_compaction(messages, strategy=host)


@pytest.mark.parametrize("noted", [True, False])
async def test_a_later_pass_whose_host_rewrites_an_earlier_message_in_place_still_writes(
    noted: bool,
) -> None:
    """Within a run the host's list keeps its objects, so a host strategy that rewrites an old
    item in place on a later pass changes contents an earlier pass recorded as handed."""
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = _CountingStore()
    session = AgentSession(session_id=f"in-run-rewrite-{noted}")
    registry = _registry(budget, [], view_store=store)
    in_run = copy.deepcopy(transcript)
    item = next(c for c in in_run[3].contents if c.type == "text")

    def untouched(messages: list[Message]) -> None:
        return None

    def collapse(messages: list[Message]) -> None:
        item.text = "See the newer copy of this result."

    await _host_run_pass(registry, session, in_run, untouched, noted=noted)
    written = store.writes[ViewPart.CURRENT]
    await _host_run_pass(
        registry, session, [*in_run, *_call_pair("calls_run1", "{}", None)], collapse, noted=noted
    )

    assert store.writes[ViewPart.CURRENT] == written + (1 if noted else 0)


@pytest.mark.parametrize("noted", [True, False])
async def test_a_rewrite_on_an_earlier_call_of_the_run_is_recorded_as_first_handed(
    caplog: pytest.LogCaptureFixture, noted: bool
) -> None:
    """The run's next call is handed the objects the host rewrote on the call before; the view
    the turn leaves must still record what the host stores, which the next turn hands back."""
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = _CountingStore()
    session = AgentSession(session_id=f"across-calls-{noted}")
    registry = _registry(budget, [], view_store=store)
    in_run = copy.deepcopy(transcript)
    item = next(c for c in in_run[3].contents if c.type == "text")

    def collapse(messages: list[Message]) -> None:
        item.text = "See the newer copy of this result."

    def untouched(messages: list[Message]) -> None:
        return None

    await _host_run_pass(registry, session, in_run, collapse, noted=noted)
    written = store.writes[ViewPart.CURRENT]
    await _host_run_pass(
        registry, session, [*in_run, *_call_pair("calls_run1", "{}", None)], untouched, noted=noted
    )
    await registry._end_turn(session.session_id)
    # The next call writes too: with the handed form, it does not read the rewrite as an edit.
    assert store.writes[ViewPart.CURRENT] == written + 1

    stored = [
        *copy.deepcopy(transcript),
        *_call_pair("calls_run1", "{}", None),
        Message("user", ["Next question."], message_id="question-next"),
    ]
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _host_run_pass(
            _registry(budget, [], view_store=store), session, stored, untouched, noted=noted
        )

    if noted:
        assert _modes(caplog)[0] == "persisted view restored", _modes(caplog)
    else:
        assert _modes(caplog)[0] != "persisted view restored", _modes(caplog)


async def test_a_fold_is_written_at_both_cuts_and_resumes_on_the_next_turn(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from test_user_summary_replay import Client, history, strategy, visible

    users = strategy(Client(), "fold")
    stored = history()
    compacted = copy.deepcopy(stored)
    assert await users(compacted)
    growth = [Message("user", ["g" * 4_000], message_id=f"g{i}") for i in range(3)]
    stored.extend(copy.deepcopy(growth))
    compacted.extend(growth)
    assert await users(compacted)
    assert await users.fold_if_smaller(compacted) == "folded"

    store = _CountingStore()
    registry = _registry(100_000, [], view_store=store)
    session = AgentSession(session_id="fold")
    with registry.activate(session) as stack:
        cast(_Composed, stack.strategy).user_turns.restore_session_state(users.session_state())
    first = copy.deepcopy(stored)
    await _run_pass(registry, session, first)
    assert visible(first) == visible(compacted)
    assert store.writes[ViewPart.CURRENT] == 1
    await _run_pass(registry, session, [*copy.deepcopy(stored), *_answer(1)])
    assert store.writes[ViewPart.CURRENT] == 2
    await registry._end_turn(session.session_id)
    stored.append(Message("user", ["Next question."], message_id="next"))
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _run_pass(_registry(100_000, [], view_store=store), session, stored)
    assert _modes(caplog) == ["persisted view restored"]
    assert store.writes[ViewPart.CURRENT] == 3


@pytest.mark.parametrize("edit_stored", [False, True])
async def test_a_rebuilt_history_matches_its_handed_form_across_calls_and_turns(
    caplog: pytest.LogCaptureFixture, edit_stored: bool
) -> None:
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = _CountingStore()
    session = AgentSession(session_id="rebuilt")
    registry = _registry(budget, [], view_store=store)

    def collapse(messages: list[Message]) -> None:
        messages[3].contents[0].text = (
            "Same visible rewrite."
            if edit_stored
            else f"Collapsed on call of length {len(messages)}."
        )

    await _host_run_pass(registry, session, copy.deepcopy(transcript), collapse, noted=True)
    assert store.writes[ViewPart.CURRENT] == 1
    if edit_stored:
        transcript[3].contents[0].text = "Changed in storage."
    transcript.extend(_answer(1))
    rebuilt = copy.deepcopy(transcript)
    source = rebuilt[3]
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _host_run_pass(registry, session, rebuilt, collapse, noted=True)
    if edit_stored:
        assert _modes(caplog) == ["full (carried view declined)"]
        assert store.writes[ViewPart.CURRENT] == 1
        return
    assert _modes(caplog) == ["carried view restored"]
    standing = next(message for message in rebuilt if message.message_id == source.message_id)
    assert standing.contents[0] is source.contents[0]
    assert store.writes[ViewPart.CURRENT] == 2
    transcript.extend(_answer(2))
    await _host_run_pass(registry, session, copy.deepcopy(transcript), collapse, noted=True)
    assert store.writes[ViewPart.CURRENT] == 3
    await registry._end_turn(session.session_id)
    caplog.clear()
    transcript.append(Message("user", ["Next question."], message_id="next"))
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _host_run_pass(
            _registry(budget, [], view_store=store),
            session,
            copy.deepcopy(transcript),
            collapse,
            noted=True,
        )
    assert _modes(caplog) == ["persisted view restored"]


async def test_without_a_handed_form_block_the_handed_list_takes_no_second_digest() -> None:
    from maf_compaction._carryover import Handed

    messages = _transcript(14, 10, 6)

    assert Handed.take(messages).forms is None
    async with handed_form(messages):
        noted = Handed.take(messages)
    assert noted.forms == noted.digests


async def test_the_handed_form_reads_the_history_off_the_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from maf_compaction import _handed_form

    loop_thread = threading.get_ident()
    threads: dict[str, int] = {}
    for name in ("_note", "_leave"):
        original = getattr(_handed_form, name)

        def recorded(*args: Any, _name: str = name, _original: Any = original) -> Any:
            threads[_name] = threading.get_ident()
            return _original(*args)

        monkeypatch.setattr(_handed_form, name, recorded)

    async with handed_form(_transcript(14, 10, 6)):
        pass

    assert set(threads) == {"_note", "_leave"}
    assert all(thread != loop_thread for thread in threads.values())


async def test_a_message_reads_as_its_items_were_first_handed_and_an_item_edited_between_blocks_anew() -> (
    None
):
    """Only items carry a form across blocks, so a message's form never disagrees with them."""
    rewritten = Content.from_text("as handed")
    other = Content.from_text("second item")
    message = Message("tool", [rewritten, other], message_id="m1")
    first = content_digest([Content.from_text("as handed")])

    async with handed_form([message]):
        rewritten.text = "collapsed by the host"
    message.contents.remove(other)  # outside a block: the host's own edit
    async with handed_form([message]):
        assert handed_digest(message, current=None) == first

    rewritten.text = "edited by something else"  # between blocks
    async with handed_form([message]):
        assert handed_digest(message, current=None) == content_digest(message.contents)


@pytest.mark.parametrize("continued", [False, True])
async def test_an_item_the_host_replaces_is_never_matched_as_the_one_it_replaced(
    caplog: pytest.LogCaptureFixture, continued: bool
) -> None:
    """A replaced item is a new object, read as it stands: the view declines, and never fits a
    turn whose stored message is something else."""
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = InMemoryViewStore()
    session = AgentSession(session_id=f"replaced-{continued}")
    registry = _registry(budget, [], view_store=store)
    in_run = copy.deepcopy(transcript)

    def replace(messages: list[Message]) -> None:
        in_run[3].contents[:] = [Content.from_text("A stand-in the host put in its place.")]

    def edit(messages: list[Message]) -> None:
        item = next(c for c in in_run[3].contents if c.type == "text")
        item.text = "The stand-in, edited again."

    def untouched(messages: list[Message]) -> None:
        return None

    first, second = (untouched, replace) if continued else (replace, edit)
    await _host_run_pass(registry, session, in_run, first, noted=True)
    await _host_run_pass(
        registry, session, [*in_run, *_call_pair("calls_run1", "{}", None)], second, noted=True
    )
    await registry._end_turn(session.session_id)

    changed = copy.deepcopy(transcript)
    changed[3] = Message(
        changed[3].role, ["Something else entirely."], message_id=changed[3].message_id
    )
    stored = [
        *changed,
        *_call_pair("calls_run1", "{}", None),
        Message("user", ["Next."], message_id="next"),
    ]
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _host_run_pass(
            _registry(budget, [], view_store=store), session, stored, untouched, noted=True
        )

    assert _modes(caplog)[0] != "persisted view restored", _modes(caplog)


async def test_an_edit_between_blocks_equal_only_to_python_is_read_anew() -> None:
    """``1 == True == 1.0`` in Python, but each serializes, and digests, differently."""
    item = Content.from_function_result(call_id="c1", result=0)
    message = Message("tool", [item], message_id="r1")
    async with handed_form([message]):
        item.result = 1  # the host's rewrite
    item.result = True  # someone else's edit, between blocks
    async with handed_form([message]):
        assert handed_digest(message, current=None) == content_digest(message.contents)


async def test_a_block_inside_another_reads_each_item_as_the_enclosing_block_was_handed_it() -> (
    None
):
    item = Content.from_text("as handed")
    message = Message("tool", [item], message_id="r1")
    handed = content_digest([Content.from_text("as handed")])
    async with handed_form([message]):
        item.text = "rewritten by the outer wrapper"
        async with handed_form([message]):
            item.text = "rewritten again by the inner one"
            assert handed_digest(message, current=None) == handed


async def test_two_forms_without_a_digest_are_no_proof_an_item_is_unchanged() -> None:
    item = Content.from_function_result(call_id="c1", result=0)
    message = Message("tool", [item], message_id="r1")
    async with handed_form([message]):
        item.result = float("nan")  # the host's rewrite leaves a form JSON cannot represent
    item.result = float("inf")  # someone else's edit, between blocks: also without a digest
    async with handed_form([message]):
        assert handed_digest(message, current="now") is None  # read anew, not as first handed


def test_an_item_freed_while_the_registry_notes_another_does_not_deadlock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A freed item's weakref callback runs on the thread that dropped it, also one that is
    inside the registry: noting another item serializes its form, and a collection can run there."""
    carried = _handed_form._Carried()

    class _Item:
        pass

    freed: _Item | None = _Item()
    carried.left(freed, {"form": 1}, {"form": 1})
    digest = _handed_form._digest

    def dropping(forms: list[Any]) -> str | None:
        nonlocal freed
        freed = None
        return digest(forms)

    monkeypatch.setattr(_handed_form, "_digest", dropping)
    noting = threading.Thread(
        target=carried.left, args=(_Item(), {"form": 2}, {"form": 2}), daemon=True
    )
    noting.start()
    noting.join(timeout=10)

    assert not noting.is_alive()


async def test_a_view_stored_without_its_binding_inputs_says_so_when_refused(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """#3094: a part written before the inputs were recorded cannot say what moved."""
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = InMemoryViewStore()
    session = AgentSession(session_id="unrecorded")
    await _pass(_registry(budget, [], view_store=store), session, _Rebuilding(transcript).hand())
    key = ViewKey("unrecorded", "agent", ViewPart.CURRENT)
    stored = store._parts[key]
    assert "inputs" in stored.data
    stored.data.pop("inputs")
    state = session.state["maf_compaction"]
    state["strategy"]["shed_ids"] = [*state["strategy"]["shed_ids"], "phantom"]

    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _pass(
            _registry(budget, [], view_store=store), session, _Rebuilding(transcript).hand()
        )

    assert any(r.getMessage().endswith("(its inputs were not recorded).") for r in caplog.records)


async def test_each_turn_logs_one_info_line_of_how_it_began_and_what_it_wrote(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """#3094: the turn line is the trend to follow.

    After a turn loses its carried view, the next turn starts without an offer and writes
    a view the following turn restores.
    """
    transcript = _transcript(14, 10, 6)
    store = InMemoryViewStore()
    registry = _registry(_budget(transcript, 0.6), [], view_store=store)
    session = AgentSession(session_id="trend")
    in_run = copy.deepcopy(transcript)
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _run_pass(registry, session, in_run)
        cast(_Composed, registry._cache["trend"].strategy).forget_carried_view()
        await _run_pass(
            registry, session, [*in_run, *_call_pair("calls_run1", "{}", "af-call-1", size=20_000)]
        )
        await registry._end_turn("trend")
        for _ in range(2):
            await _run_pass(registry, session, copy.deepcopy(in_run))
            await registry._end_turn("trend")

    lines = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
    turns = _turn_lines(caplog)
    assert turns == [
        (
            "Compaction persisted view turn: start=not offered, written=1, skipped=1 "
            f"({ViewWriteSkip.TURN_UNMAPPED.value}: 1), conflicts=0, unobserved=0."
        ),
        (
            "Compaction persisted view turn: start=not offered, written=1, skipped=0, "
            "conflicts=0, unobserved=0."
        ),
        (
            "Compaction persisted view turn: start=restored from the store, written=1, "
            "skipped=0, conflicts=0, unobserved=0."
        ),
    ], turns
    assert not any("bound to other" in line for line in lines)
    assert "Compaction persisted view not offered: a part is missing." in lines
    assert "trend" not in registry._view_turns


async def test_a_pass_that_writes_or_skips_logs_it_at_debug_on_the_carryover_logger(
    caplog: pytest.LogCaptureFixture,
) -> None:
    transcript = _transcript(14, 10, 6)
    registry = _registry(_budget(transcript, 0.6), [], view_store=InMemoryViewStore())
    session = AgentSession(session_id="per-pass")
    with caplog.at_level(logging.DEBUG, logger="maf_compaction._carryover"):
        await _run_pass(registry, session, copy.deepcopy(transcript))
        registry.note_view_skip("per-pass", ViewWriteSkip.DECISIONS_MOVED)

    lines = [
        r.getMessage()
        for r in caplog.records
        if r.name == "maf_compaction._carryover" and "persisted view" in r.getMessage()
    ]
    assert len(lines) == 2, lines
    assert lines[0].startswith("Compaction persisted view written: 2 part(s), ")
    assert lines[1] == (
        f"Compaction persisted view not written: {ViewWriteSkip.DECISIONS_MOVED.value}."
    )


async def test_the_turn_line_says_why_a_layout_cannot_be_represented(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    transcript = _transcript(14, 10, 6)
    registry = _registry(_budget(transcript, 0.6), [], view_store=InMemoryViewStore())
    session = AgentSession(session_id="gap")
    in_run = copy.deepcopy(transcript)
    await _run_pass(registry, session, in_run)
    strategy = cast(_Composed, registry._cache["gap"].strategy)

    def unrepresentable(self: _Composed, **_: Any) -> ViewWriteSkip:
        self._view_layout_gap = LayoutGap.KEPT_SOURCE_EDITED
        return ViewWriteSkip.UNREPRESENTABLE

    # On the class: a callable instance attribute moves the settings fingerprint.
    monkeypatch.setattr(type(strategy), "persisted_view_parts_or_skip", unrepresentable)
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _run_pass(
            registry, session, [*in_run, *_call_pair("calls_gap", "{}", "af-call-1", size=20_000)]
        )
        await registry._end_turn("gap")

    (line,) = _turn_lines(caplog)
    assert (
        f"skipped=1 ({ViewWriteSkip.UNREPRESENTABLE.value} because "
        f"{LayoutGap.KEPT_SOURCE_EDITED.value}: 1)"
    ) in line, line


async def test_the_turn_line_says_why_the_carried_view_that_unmapped_it_was_declined(
    caplog: pytest.LogCaptureFixture,
) -> None:
    transcript = _transcript(14, 10, 6)
    registry = _registry(_budget(transcript, 0.6), [], view_store=InMemoryViewStore())
    session = AgentSession(session_id="declined")
    in_run = copy.deepcopy(transcript)
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _run_pass(registry, session, in_run)
        # Read back from storage: no message is one the carried view kept.
        reloaded = copy.deepcopy(in_run)
        for extra in range(2):
            reloaded.extend(_call_pair(f"calls_{extra}", "{}", f"af-call-{extra}", size=20_000))
            await _run_pass(registry, session, reloaded)
        await registry._end_turn("declined")

    (line,) = _turn_lines(caplog)
    assert (
        f"skipped=2 ({ViewWriteSkip.TURN_UNMAPPED.value} because {CarryDecline.DEPARTS.value}: 2)"
    ) in line, line


async def test_release_drops_the_turns_view_outcomes() -> None:
    transcript = _transcript(14, 10, 6)
    registry = _registry(_budget(transcript, 0.6), [], view_store=InMemoryViewStore())
    await _run_pass(registry, AgentSession(session_id="gone"), copy.deepcopy(transcript))
    assert "gone" in registry._view_turns

    registry.release("gone")

    assert "gone" not in registry._view_turns


def test_a_refusal_names_each_moved_input_and_caps_the_decision_names() -> None:
    from maf_compaction._session import (
        _MAX_NAMED_INPUTS,  # pyright: ignore[reportPrivateUsage]
        _moved_inputs,  # pyright: ignore[reportPrivateUsage]
    )

    names = [f"entry{i:02d}" for i in range(_MAX_NAMED_INPUTS + 3)]
    stored = {"settings": "a", "earlier": "e", "decisions": {name: "x" for name in names}}
    now = {"settings": "b", "earlier": "f", "decisions": {name: "y" for name in names}}

    moved = _moved_inputs(stored, now)

    shown = ", ".join(names[:_MAX_NAMED_INPUTS])
    assert moved == f"settings; earlier part; decisions: {shown} and 3 more"
    assert _moved_inputs(stored, stored) == "no recorded input differs"
    assert _moved_inputs(stored, None) == "the settings cannot be fingerprinted"


def _turn_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Each turn's line up to its seconds, which no two runs share."""
    return [
        r.getMessage().partition(" seconds:")[0]
        for r in caplog.records
        if r.levelno == logging.INFO
        and r.getMessage().startswith("Compaction persisted view turn:")
    ]


async def test_an_interrupted_stream_does_not_absorb_the_next_run(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from agent_framework import ChatResponse, ChatResponseUpdate, ResponseStream
    from test_call_carryover import _Layered

    class _Streaming(_Layered):
        def _inner_get_response(self, *, stream: bool, **kwargs: Any) -> Any:
            if not stream:
                return super()._inner_get_response(stream=False, **kwargs)

            async def updates() -> Any:
                yield ChatResponseUpdate(role="assistant", contents=[Content.from_text("One")])
                raise ConnectionError("stream interrupted")

            return ResponseStream(updates(), finalizer=ChatResponse.from_updates)

    transcript = _transcript(14, 10, 6)
    built: list[_Composed] = []
    registry = _registry(_budget(transcript, 0.6), built, view_store=InMemoryViewStore())
    agent = Agent(
        client=_Streaming(),
        context_providers=[
            SessionCompactionProvider(registry, tokenizer=TOKENIZER, before=False),
            CompactionMiddlewareProvider(
                [SessionToolResultRecallMiddleware(registry, compact_before=True)]
            ),
        ],
    )
    session = AgentSession()
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        with pytest.raises(ConnectionError, match="stream interrupted"):
            stream = agent.run(copy.deepcopy(transcript), session=session, stream=True)
            async for _ in stream:
                pass
        assert not _turn_lines(caplog) and built[0].carries_view
        built[0].forget_carried_view()
        await agent.run(copy.deepcopy(transcript), session=session)

    first, second = _turn_lines(caplog)
    assert "start=not offered, written=1, skipped=0" in first
    assert "start=restored from the store, written=1, skipped=0" in second


@pytest.mark.parametrize("new_run", [True, False])
async def test_a_lost_carried_view_only_unmaps_later_passes_of_the_same_run(
    caplog: pytest.LogCaptureFixture, new_run: bool
) -> None:
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = InMemoryViewStore()
    built: list[_Composed] = []
    registry = _registry(budget, built, view_store=store)
    session = AgentSession(session_id="interrupted")
    key = ViewKey(session.session_id, "agent", ViewPart.CURRENT)
    run = object()
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        with _run_identity_scope(run):
            await _run_pass(registry, session, copy.deepcopy(transcript))
        first = await store.read(key)
        assert first is not None and built[0].carries_view
        built[0].forget_carried_view()

        with _run_identity_scope(object() if new_run else run):
            handed = [*transcript, Message("user", ["Continue."], message_id="next")]
            in_run = copy.deepcopy(handed)
            await _run_pass(registry, session, in_run)
            resumed = await store.read(key)
            pair = _call_pair("calls_run1", "{}", "af-call-1", size=20_000)
            await _run_pass(registry, session, [*in_run, *pair])
            registry.release_carried_view(session.session_id)

    current = await store.read(key)
    turns = _turn_lines(caplog)
    if not new_run:
        assert resumed == first and current is None
        assert len(turns) == 1 and "written=1, skipped=2" in turns[0]
        return

    assert resumed is not None and resumed.etag != first.etag
    assert current is not None and current.etag != resumed.etag
    assert current.data["end"] == first.data["end"] + 1
    assert len(turns) == 2
    assert "start=not offered, written=1, skipped=0" in turns[0]
    assert "start=restored from the store, written=2, skipped=0" in turns[1]
    caplog.clear()
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _run_pass(_registry(budget, [], view_store=store), session, [*handed, *pair])
    assert _modes(caplog) == ["persisted view restored"]


_UNBOUND_STATE = "search_prompt"
_RELEASED_BY_SNAPSHOT = (
    "Compaction released the carried view: a session snapshot other than the one in force was "
    f"restored; differing state: {_UNBOUND_STATE}."
)


@pytest.mark.parametrize("snapshot_differs", [True, False])
async def test_a_run_that_resumes_a_turn_whose_view_a_snapshot_released_writes_a_view_the_next_turn_restores(
    caplog: pytest.LogCaptureFixture, snapshot_differs: bool
) -> None:
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = InMemoryViewStore()
    built: list[_Composed] = []
    registry = _registry(budget, built, view_store=store)
    session = AgentSession(session_id="resumed")
    key = ViewKey(session.session_id, "agent", ViewPart.CURRENT)
    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        with _run_identity_scope(object()):
            await _run_pass(registry, session, copy.deepcopy(transcript))
        first = await store.read(key)
        assert first is not None and built[0].carries_view
        if snapshot_differs:
            state = session.state[registry.state_key]["strategy"]
            state[_UNBOUND_STATE] = f"{state[_UNBOUND_STATE]} "

        with _run_identity_scope(object()):
            live = _call_pair(None, "{}", "af-call-1", size=20_000)
            await _run_pass(registry, session, [*copy.deepcopy(transcript), *live])
        registry.release_carried_view(session.session_id)

    current = await store.read(key)
    assert current is not None and current.data["end"] == first.data["end"]
    released = [
        r.getMessage() for r in caplog.records if "released the carried view" in r.getMessage()
    ]
    assert (_RELEASED_BY_SNAPSHOT in released) is snapshot_differs
    assert len(_turn_lines(caplog)) == (2 if snapshot_differs else 1)

    stored = _call_pair("stored-call", '{"a": 1}', None, size=20_000)
    caplog.clear()
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _run_pass(
            _registry(budget, [], view_store=store),
            session,
            [*transcript, *stored, Message("user", ["Continue."], message_id="next")],
        )
    assert _modes(caplog) == ["persisted view restored"]


async def test_turns_ended_through_release_carried_view_each_log_their_own_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The public turn-ending API logs the turn too, once, and the next turn counts afresh."""
    transcript = _transcript(14, 10, 6)
    registry = _registry(_budget(transcript, 0.6), [], view_store=InMemoryViewStore())
    session = AgentSession(session_id="public")
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        for _ in range(2):
            await _run_pass(registry, session, copy.deepcopy(transcript))
            registry.release_carried_view("public")
        registry.release_carried_view("public")

    assert _turn_lines(caplog) == [
        (
            "Compaction persisted view turn: start=not offered, written=1, skipped=0, "
            "conflicts=0, unobserved=0."
        ),
        (
            "Compaction persisted view turn: start=restored from the store, written=1, "
            "skipped=0, conflicts=0, unobserved=0."
        ),
    ]


async def test_a_stored_layout_the_first_pass_declines_is_not_counted_as_restored(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Offered and declined reads apart from restored: the offer is settled by the pass."""
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = InMemoryViewStore()
    session = AgentSession(session_id="offered")
    await _run_pass(_registry(budget, [], view_store=store), session, copy.deepcopy(transcript))
    changed = copy.deepcopy(transcript)
    changed[3].contents[:] = [Content.from_text("Rewritten by the host.")]
    elsewhere = _registry(budget, [], view_store=store)

    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _run_pass(elsewhere, session, changed)
        elsewhere.release_carried_view("offered")

    assert _modes(caplog) == ["full (persisted view declined)"], _modes(caplog)
    assert _turn_lines(caplog) == [
        (
            "Compaction persisted view turn: start=offered by the store, declined by the pass, "
            "written=1, skipped=0, conflicts=0, unobserved=0."
        )
    ]


async def test_an_offer_a_pass_never_matched_stays_unsettled(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pass that stops before matching, here on the call's overhead alone, settles nothing."""
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = InMemoryViewStore()
    session = AgentSession(session_id="unmatched")
    await _run_pass(_registry(budget, [], view_store=store), session, copy.deepcopy(transcript))

    def overhead_alone(self: _Composed, options: Any) -> int:
        raise CompactionBudgetExceeded(2, 1)

    monkeypatch.setattr(_Composed, "sending_budget", overhead_alone)
    elsewhere = _registry(budget, [], view_store=store)
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _run_pass(elsewhere, session, copy.deepcopy(transcript))
        elsewhere.release_carried_view("unmatched")

    assert _modes(caplog) == ["undecided"], _modes(caplog)
    assert _turn_lines(caplog) == [
        (
            "Compaction persisted view turn: start=offered by the store, no pass settled it, "
            f"written=0, skipped=1 ({ViewWriteSkip.NO_CARRIED_VIEW.value}: 1), conflicts=0, "
            "unobserved=0."
        )
    ], _turn_lines(caplog)


class _ReadFailsOnce(InMemoryViewStore):
    def __init__(self) -> None:
        super().__init__()
        self.failing = False

    async def read(self, key: ViewKey) -> Any:
        if self.failing:
            self.failing = False
            raise OSError("store unavailable")
        return await super().read(key)


async def test_a_warm_registry_rebuilds_when_it_cannot_read_the_invalidation_record(
    caplog: pytest.LogCaptureFixture,
) -> None:
    raw = _transcript(14, 10, 6)
    store = _ReadFailsOnce()
    session = AgentSession(session_id="unobserved-event")
    owner = _registry(_budget(raw, 0.6), [], view_store=store)
    await _guarded_run_pass(owner, session, copy.deepcopy(raw))
    before = await store.read(ViewKey(session.session_id, "agent", ViewPart.CURRENT))
    assert before is not None
    store.failing = True
    session.state["maf_compaction"]["strategy"]["shed_ids"].append("another-shed-id")
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _guarded_run_pass(owner, session, copy.deepcopy(raw))
    assert _outcome(caplog) == "rebuild reason=unreadable"
    assert await store.read(ViewKey(session.session_id, "agent", ViewPart.CURRENT)) == before
    await _guarded_run_pass(owner, session, copy.deepcopy(raw))
    assert await store.read(ViewKey(session.session_id, "agent", ViewPart.CURRENT)) is None


async def test_a_cold_reader_rejects_both_old_parts_after_interrupted_invalidation(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = _transcript(14, 10, 6)
    budget = _budget(raw, 0.6)
    store = InMemoryViewStore()
    session = AgentSession(session_id="interrupted")
    owner = _registry(budget, [], view_store=store)
    await _pass(owner, session, copy.deepcopy(raw))

    async def unavailable(key: ViewKey, *, etag: str) -> None:
        raise OSError("store unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(store, "delete", unavailable)
        with pytest.raises(OSError):
            await owner.invalidate_view(session, reason="rollback")
    for part in ViewPart:
        assert await store.read(ViewKey(session.session_id, "agent", part)) is not None
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _pass(_registry(budget, [], view_store=store), session, copy.deepcopy(raw))
    assert _outcome(caplog) == "rebuild reason=rollback"


async def _guarded_run_pass(registry: Any, session: AgentSession, messages: list[Message]) -> None:
    """:func:`_run_pass` with view I/O guarded, as the session middleware runs it."""
    from maf_compaction._session import _guarded_view_io

    async def compact(messages: list[Message]) -> bool:
        with registry.activate(session) as stack:
            strategy = cast(_Composed, stack.strategy)
            await _guarded_view_io(registry._load_view(session.session_id, strategy))
            handed = list(messages)
            try:
                return await strategy.compact_before(messages, options={})
            finally:
                await _guarded_view_io(
                    registry._persist_handed_view(session.session_id, strategy, handed)
                )

    await apply_compaction(messages, strategy=compact)


async def test_a_turn_whose_first_read_failed_began_not_offered_though_a_later_pass_restores(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The start is fixed by the first pass that chose what to start from, not the first offer."""
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = _ReadFailsOnce()
    session = AgentSession(session_id="recovered")
    await _guarded_run_pass(
        _registry(budget, [], view_store=store), session, copy.deepcopy(transcript)
    )
    elsewhere = _registry(budget, [], view_store=store)

    store.failing = True
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _guarded_run_pass(elsewhere, session, copy.deepcopy(transcript))
        await _guarded_run_pass(elsewhere, session, copy.deepcopy(transcript))
        elsewhere.release_carried_view("recovered")

    modes = _modes(caplog)
    assert modes[0] == "full (nothing carried or saved)", modes
    assert _turn_lines(caplog)[0].startswith("Compaction persisted view turn: start=not offered,")


async def test_an_unmatched_offer_does_not_outlive_the_pass_it_was_made_to(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An offer a stopped pass never matched, then a failed read: the rebuild was not offered."""
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = _ReadFailsOnce()
    session = AgentSession(session_id="stale-offer")
    await _guarded_run_pass(
        _registry(budget, [], view_store=store), session, copy.deepcopy(transcript)
    )
    elsewhere = _registry(budget, [], view_store=store)
    original = _Composed.sending_budget
    stops = iter([True])

    def overhead_once(self: _Composed, options: Any) -> int:
        if next(stops, False):
            raise CompactionBudgetExceeded(2, 1)
        return original(self, options)

    monkeypatch.setattr(_Composed, "sending_budget", overhead_once)
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        with contextlib.suppress(CompactionBudgetExceeded):
            await _guarded_run_pass(elsewhere, session, copy.deepcopy(transcript))
        store.failing = True
        await _guarded_run_pass(elsewhere, session, copy.deepcopy(transcript))
        elsewhere.release_carried_view("stale-offer")

    assert _modes(caplog)[:2] == ["undecided", "full (nothing carried or saved)"], _modes(caplog)
    assert _turn_lines(caplog)[0].startswith("Compaction persisted view turn: start=not offered,")


async def test_a_turn_restored_after_a_pass_stopped_before_matching_reads_as_restored(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stopped pass settles nothing; the next load offers the layout again and the pass restores."""
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = InMemoryViewStore()
    session = AgentSession(session_id="stopped-then-restored")
    await _guarded_run_pass(
        _registry(budget, [], view_store=store), session, copy.deepcopy(transcript)
    )
    elsewhere = _registry(budget, [], view_store=store)
    original = _Composed.sending_budget
    stops = iter([True])

    def overhead_once(self: _Composed, options: Any) -> int:
        if next(stops, False):
            raise CompactionBudgetExceeded(2, 1)
        return original(self, options)

    monkeypatch.setattr(_Composed, "sending_budget", overhead_once)
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        with contextlib.suppress(CompactionBudgetExceeded):
            await _guarded_run_pass(elsewhere, session, copy.deepcopy(transcript))
        await _guarded_run_pass(elsewhere, session, copy.deepcopy(transcript))
        elsewhere.release_carried_view("stopped-then-restored")

    assert _modes(caplog) == ["undecided", "persisted view restored"], _modes(caplog)
    assert _turn_lines(caplog)[0].startswith(
        "Compaction persisted view turn: start=restored from the store,"
    )


@pytest.mark.parametrize("resumed", [False, True])
async def test_a_turn_that_rewrites_the_runs_own_records_leaves_a_view_the_next_turn_restores(
    caplog: pytest.LogCaptureFixture, resumed: bool
) -> None:
    """#3115: a written record in the run's part stands for the run's records alone.

    The host handed nothing of the current turn but its user message, and a record never stands
    for records across the turn boundary, so each pass writes the handed part with the decisions
    it left. Resumed after an approval, the host also handed the turn's call and its result, a
    record in the run's part may stand for one of them, and each pass writes the view cut at the
    turn's user message (#3241). Either way the next turn restores it and sends what a full
    rebuild from the same decisions sends.
    """
    from test_record_budget import _record_pair

    transcript = _transcript(14, 10, 6)
    resumed_pair = _call_pair("calls_run0", "{}", "af-call-0", call_id="run0") if resumed else []
    budget = _budget(transcript, 0.6)
    store = InMemoryViewStore()
    session = AgentSession(session_id="reshaped")
    first = _registry(budget, [], view_store=store)
    in_run = [*copy.deepcopy(transcript), *copy.deepcopy(resumed_pair)]
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _run_pass(first, session, in_run)
        for index in range(4):
            in_run = [*in_run, *_record_pair(100 + index)]
            await _run_pass(first, session, in_run)
        first.release_carried_view("reshaped")
    turn_lines = _turn_lines(caplog)

    def next_turn() -> list[Message]:
        """The stored history as a host hands it: no message a pass inserted, then the user."""
        return [
            *copy.deepcopy(transcript),
            *copy.deepcopy(resumed_pair),
            *(message for index in range(4) for message in _record_pair(100 + index)),
            Message(role="user", contents=["And then?"], message_id="turn-next"),
        ]

    async def sent(registry: Any, running: AgentSession) -> list[Any]:
        messages = next_turn()
        await _run_pass(registry, running, messages)
        return [
            (m.message_id, m.role, [c.to_dict() for c in m.contents])
            for m in project_included_messages(messages)
        ]

    rebuilding = AgentSession(session_id="reshaped")
    rebuilding.state.update(copy.deepcopy(session.state))
    expected = await sent(_registry(budget, [], view_store=InMemoryViewStore()), rebuilding)

    caplog.clear()
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        restored = await sent(_registry(budget, [], view_store=store), session)

    assert _modes(caplog) == ["persisted view restored"], _modes(caplog)
    assert restored == expected
    assert turn_lines == [
        (
            "Compaction persisted view turn: start=not offered, written=5, skipped=0, "
            "conflicts=0, unobserved=0."
        )
    ], turn_lines


async def test_a_resumed_turns_stored_history_pass_leaves_a_view_the_next_turn_restores(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """#3241: a run resumed after an approval writes a record after its last call.

    The host rebuilds its history, so the stored-history pass cuts its view at what the host
    handed the turn: the turn's call and its result too. No per-call pass saw the last record,
    so that pass decides on it, its decisions move, and the record it writes in the run's part
    may stand for a handed source. It writes the view cut at the turn's user message, bound to
    the decisions it left, and the next turn restores that view and sends what a full rebuild
    from the same decisions sends.
    """
    from test_record_budget import _record_pair

    transcript = _transcript(14, 10, 6)
    resumed_pair = _call_pair("calls_run0", "{}", "af-call-0", call_id="run0")
    budget = _budget(transcript, 0.6)
    store = _CountingStore()
    session = AgentSession(session_id="resumed-stored")
    first = _registry(budget, [], view_store=store, stored_view_covers_run=False)
    in_run = [*copy.deepcopy(transcript), *copy.deepcopy(resumed_pair)]
    await _run_pass(first, session, in_run)
    for index in range(3):
        in_run = [*in_run, *_record_pair(100 + index)]
        await _run_pass(first, session, in_run)

    def history() -> list[Message]:
        """The turn as the host stores it, and rebuilds it for the next turn."""
        return [
            *copy.deepcopy(transcript),
            *copy.deepcopy(resumed_pair),
            *(message for index in range(4) for message in _record_pair(100 + index)),
            Message("assistant", ["Done."], message_id="answer1"),
        ]

    session.state["in_memory"] = {"messages": history()}
    written = sum(store.writes.values())
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        provider = SessionCompactionProvider(first, tokenizer=TOKENIZER, before=False)
        await provider.after_run(agent=None, session=session, context=None, state={})
    stored_pass_wrote = sum(store.writes.values()) > written
    turn_lines = _turn_lines(caplog)

    def next_turn() -> list[Message]:
        return [*history(), Message("user", ["Next."], message_id="question-next")]

    rebuilding = AgentSession(session_id="resumed-stored")
    rebuilding.state.update(copy.deepcopy(session.state))
    expected = await _pass(_registry(budget, []), rebuilding, next_turn())
    caplog.clear()
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        sent = await _pass(
            _registry(budget, [], view_store=store, stored_view_covers_run=False),
            session,
            next_turn(),
        )

    assert _modes(caplog) == ["persisted view restored"], _modes(caplog)
    assert sent == expected
    assert stored_pass_wrote
    assert [" skipped=0," in line for line in turn_lines] == [True], turn_lines


@pytest.mark.parametrize("rebuilt", [True, False], ids=["rebuilt-list", "kept-list"])
@pytest.mark.parametrize("added", [1, 2, 3])
async def test_a_user_summary_written_after_the_run_added_user_messages_leaves_a_view_the_next_turn_restores(
    caplog: pytest.LogCaptureFixture, added: int, rebuilt: bool
) -> None:
    """A host that continues its run adds user messages of its own to the list.

    With two added, a summary of all but the newest user turn would stand for the turn's handed
    request and for the first added message. A view cut at what the host handed cannot hold it,
    so the stored view would stay bound to the decisions before it. The next turn writes it.
    """
    transcript = _transcript(14, 10, 6)
    # Large enough that the user turns are worth a summary only once the request joins them.
    transcript[-1] = Message("user", ["Current request. " * 1_500], message_id="request")
    budget = _budget(transcript, 0.6)
    store = InMemoryViewStore()
    session = AgentSession(session_id="continued")

    def registry(built: list[_Composed]) -> Any:
        made = _registry(budget, built, view_store=store, stored_view_covers_run=False)
        build = made.build

        def wide() -> Any:
            stack = build()
            cast(_Composed, stack.strategy).user_turns.max_summary_input_tokens = 100_000
            return stack

        made.build = wide
        return made

    built: list[_Composed] = []
    first = registry(built)
    in_run = copy.deepcopy(transcript)

    async def call(new: list[Message]) -> None:
        in_run.extend(new)
        handed = [copy.copy(message) for message in in_run] if rebuilt else in_run
        await _run_pass(first, session, handed)

    with (
        caplog.at_level(logging.INFO, logger=_LOGGER),
        _run_identity_scope(object()),
    ):
        await call([])
        await call(_call_pair("calls_run1", "{}", "af-call-1"))
        assert built[0].user_compactions == 0
        added_by_run = [
            Message("assistant", ["Done."], message_id="answer"),
            *(Message("user", [f"Go on, {n}."], message_id=f"added{n}") for n in range(added)),
        ]
        await call(added_by_run)
        assert built[0].user_compactions == 0
        first.release_carried_view(session.session_id)

    caplog.clear()
    stored = [
        *copy.deepcopy(transcript),
        *_call_pair("calls_run1", "{}", "af-call-1"),
        *copy.deepcopy(added_by_run),
    ]
    later: list[_Composed] = []
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _run_pass(
            registry(later), session, [*stored, Message("user", ["Next."], message_id="next")]
        )
    assert _modes(caplog) == ["persisted view restored"], [r.getMessage() for r in caplog.records]
    assert later[0].user_compactions == 1


@pytest.mark.parametrize("other_session_ends_turns", [False, True])
async def test_a_run_after_one_whose_turn_never_ended_summarizes_the_user_turns_before_it(
    other_session_ends_turns: bool,
) -> None:
    """With only per-call passes no hook ends the turn, and the carried view outlives the run.

    The count the first run fixed is not the later run's, on its first pass or any after it, and
    a session of the same registry whose turns a provider ends does not make it so.
    """
    transcript = _transcript(14, 10, 6)
    built: list[_Composed] = []
    registry = _registry(
        _budget(transcript, 0.6),
        built,
        view_store=InMemoryViewStore(),
        stored_view_covers_run=False,
    )
    build = registry.build

    def wide() -> Any:
        stack = build()
        cast(_Composed, stack.strategy).user_turns.max_summary_input_tokens = 100_000
        return stack

    registry.build = wide
    session = AgentSession(session_id="unended")
    if other_session_ends_turns:
        provider = SessionCompactionProvider(registry, before=False, after=False)
        other = AgentSession(session_id="provided")
        await provider.before_run(
            agent=None, session=other, context=SessionContext(input_messages=[]), state={}
        )
    in_run = copy.deepcopy(transcript)
    with _run_identity_scope(object()):
        await _run_pass(registry, session, in_run)
    strategy = next(s for s in built if s.carries_view)
    with _run_identity_scope(object()):
        in_run += [
            Message("assistant", ["Done."], message_id="answer"),
            Message("user", ["Second request. " * 1_500], message_id="second"),
        ]
        await _run_pass(registry, session, in_run)
        assert strategy.user_compactions == 0
        in_run.append(Message("user", ["Go on."], message_id="nudge"))
        await _run_pass(registry, session, in_run)

    assert strategy.user_compactions == 1


class _CopyingHistory(InMemoryHistoryProvider):
    """Stores and returns copies, as a host with a store outside the process does."""

    async def get_messages(self, *args: Any, **kwargs: Any) -> list[Message]:
        return copy.deepcopy(await super().get_messages(*args, **kwargs))

    async def save_messages(self, session_id: Any, messages: Any, **kwargs: Any) -> None:
        await super().save_messages(session_id, copy.deepcopy(list(messages)), **kwargs)


@pytest.mark.parametrize("ends_turns", ["provider", "merge-middleware"])
async def test_a_harness_loop_that_adds_user_messages_leaves_a_view_the_next_run_restores(
    caplog: pytest.LogCaptureFixture, ends_turns: str
) -> None:
    """Each loop iteration is a framework run with an identity of its own, within one turn."""
    transcript = _transcript(14, 10, 6)
    transcript[-1] = Message("user", ["Current request. " * 1_500], message_id="request")
    budget = _budget(transcript, 0.8)
    store = InMemoryViewStore()
    session = AgentSession(session_id="looped")

    def harness(built: list[_Composed], *, iterations: int) -> Any:
        registry = _registry(budget, built, view_store=store, stored_view_covers_run=False)
        build = registry.build

        def wide() -> Any:
            stack = build()
            cast(_Composed, stack.strategy).user_turns.max_summary_input_tokens = 100_000
            return stack

        registry.build = wide
        agent = create_harness_agent(
            client=_Scripted(),
            name="looped",
            tools=[_read],
            history_provider=_CopyingHistory(),
            disable_compaction=True,
            disable_web_search=True,
            disable_file_memory=True,
            disable_todo=True,
            disable_mode=True,
            context_providers=(
                [SessionCompactionProvider(registry, before=False, after=False)]
                if ends_turns == "provider"
                else []
            ),
            middleware=[SessionToolResultRecallMiddleware(registry, compact_before=True)],
            loop_should_continue=lambda **_: True,
            loop_next_message=lambda **_: [
                Message("user", ["Go on."], message_id="nudge"),
                Message("user", ["The list changed."], message_id="context"),
            ],
            loop_max_iterations=iterations,
        )
        if ends_turns == "merge-middleware":
            # Ahead of the harness's loop, so the turn spans the loop.
            agent.middleware = [
                make_session_record_merge_middleware(registry),
                *(agent.middleware or []),
            ]
        return agent

    async def run(agent: Any, messages: Any) -> None:
        # Unstreamed, the framework names the author on response messages the view still holds.
        async for _ in agent.run(messages, session=session, stream=True):
            pass

    built: list[_Composed] = []
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await run(harness(built, iterations=2), transcript)
        assert len(_modes(caplog)) == _HARNESS_CALLS + 1
        assert built[0].user_compactions == 0
        caplog.clear()
        await run(harness([], iterations=1), "Next.")

    assert _modes(caplog)[0] == "persisted view restored", [r.getMessage() for r in caplog.records]


async def test_recall_between_incremental_passes_never_rebuilds_the_view(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """#3000: a record the model writes through the recall tool is new history after the view.

    Recall writes from the results still in the prompt and reads nothing the view dropped, so no
    pass after the turn's first rebuilds: each continues the view the pass before it left.
    """
    from test_record_budget import _record_pair

    transcript = _transcript(14, 10, 6)
    registry = _registry(_budget(transcript, 0.6), [], view_store=InMemoryViewStore())
    session = AgentSession(session_id="recall")
    in_run = copy.deepcopy(transcript)
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _run_pass(registry, session, in_run)
        for index in range(4):
            in_run = [*in_run, *_record_pair(100 + index)]
            await _run_pass(registry, session, in_run)

    modes = _modes(caplog)
    assert modes[0].startswith("full"), modes
    assert modes[1:] == ["carried view continued"] * 4, modes
    passes = [
        r.getMessage() for r in caplog.records if r.getMessage().startswith("Compaction pass:")
    ]
    assert [("incremental" in line, "rebuild reason" in line) for line in passes[1:]] == [
        (True, False)
    ] * 4, passes


async def test_a_users_message_that_starts_with_the_summary_marker_still_starts_the_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A summary is told by its marker and its source links together, never the text alone.

    The handed list ends at a user's own message whose text starts with the marker. It carries
    no summary links, so the turn starts there and a record after the run's messages stands for
    the run's own: the view is written.
    """
    from maf_compaction import _composed, _saved_view
    from maf_compaction._artifacts import USER_SUMMARY_MARKER

    transcript = _transcript(14, 10, 6)
    assert transcript[-1].role == "user"
    in_run = copy.deepcopy(transcript)
    in_run[-1] = Message(
        role="user", contents=[USER_SUMMARY_MARKER + " is how my note begins."], message_id="mine"
    )
    registry = _registry(_budget(in_run, 0.6), [], view_store=InMemoryViewStore())
    session = AgentSession(session_id="literal-marker")
    await _run_pass(registry, session, in_run)
    handed = registry._handed["literal-marker"].count
    await _run_pass(registry, session, [*in_run, *_call_pair("calls_run1", "{}", "af-call-1")])
    strategy = cast(_Composed, registry._cache["literal-marker"].strategy)
    layout_data = _saved_view._layout_data

    def with_record_after_the_run(carried: Any) -> Any:
        data = layout_data(carried)
        assert not isinstance(data, LayoutGap)
        merged = Message("assistant", ["Merged record."], message_id="merge1").to_dict()
        return {**data, "order": [*data["order"], {"insert": merged}]}

    monkeypatch.setattr(_composed, "_layout_data", with_record_after_the_run)

    assert strategy.persisted_view_parts(handed_sources=handed) is not None


@pytest.mark.parametrize("covers_run", [False, True])
async def test_a_host_that_rebuilds_its_history_resumes_the_stored_passs_view_cut_at_the_handed(
    caplog: pytest.LogCaptureFixture, covers_run: bool
) -> None:
    """#3075: the next turn is handed the run's messages in another form than the pass saw.

    The stored-history pass decides on the run's tool result and writes the view again. A view
    of the whole stored list holds the run's messages as that list had them, so the rebuilt
    ones do not fit and the turn rebuilds. Cut at what the host handed the turn, the view fits,
    the run's messages are new history after it, and the turn sends what a full rebuild sends.
    """
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = _CountingStore()
    session = AgentSession(session_id="rebuilding-host")
    first = _registry(budget, [], view_store=store, stored_view_covers_run=covers_run)
    in_run = copy.deepcopy(transcript)
    await _run_pass(first, session, in_run)
    pair = _call_pair("calls_run1", "{}", "af-call-1", size=20_000)
    await _run_pass(first, session, [*in_run, *pair])
    stored = [
        *copy.deepcopy(transcript),
        *copy.deepcopy(pair),
        Message("assistant", ["Done."], message_id="answer1"),
    ]
    session.state["in_memory"] = {"messages": stored}
    written = sum(store.writes.values())
    provider = SessionCompactionProvider(first, tokenizer=TOKENIZER, before=False)
    await provider.after_run(agent=None, session=session, context=None, state={})
    assert sum(store.writes.values()) > written

    def next_turn() -> list[Message]:
        """As a host that rebuilds its history hands it: the run's call under its own id."""
        return [
            *copy.deepcopy(transcript),
            *_call_pair("host-rebuilt-id", "{}", "af-call-1", size=20_000),
            Message("assistant", ["Done."], message_id="answer1"),
            Message("user", ["Next."], message_id="question-next"),
        ]

    rebuilt = AgentSession(session_id="rebuilt")
    rebuilt.state.update(copy.deepcopy(session.state))
    expected = await _pass(_registry(budget, []), rebuilt, next_turn())
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        sent = await _pass(
            _registry(budget, [], view_store=store, stored_view_covers_run=covers_run),
            session,
            next_turn(),
        )

    if covers_run:
        assert _modes(caplog) == ["full (persisted view declined)"], _modes(caplog)
    else:
        assert _modes(caplog) == ["persisted view restored"], _modes(caplog)
    assert sent == expected


@pytest.mark.parametrize("covers_run", [False, True])
async def test_a_stored_history_pass_does_not_cut_at_a_count_the_turn_no_longer_maps(
    covers_run: bool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A turn whose carried view was dropped writes no more cut views, after the run either.

    Only a host that covers the whole stored list can publish a replacement after the run.
    """
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    store = InMemoryViewStore()
    registry = _registry(budget, [], view_store=store, stored_view_covers_run=covers_run)
    session = AgentSession(session_id="unmapped")
    in_run = copy.deepcopy(transcript)
    await _run_pass(registry, session, in_run)
    cast(_Composed, registry._cache["unmapped"].strategy).forget_carried_view()
    pair = _call_pair("calls_run1", "{}", "af-call-1", size=20_000)
    await _run_pass(registry, session, [*in_run, *pair])
    assert registry._handed["unmapped"].mapped is False
    key = ViewKey("unmapped", "agent", ViewPart.CURRENT)
    assert await store.read(key) is None
    stored = [
        *copy.deepcopy(transcript),
        *copy.deepcopy(pair),
        Message("assistant", ["Done."], message_id="answer1"),
    ]
    session.state["in_memory"] = {"messages": stored}

    provider = SessionCompactionProvider(registry, tokenizer=TOKENIZER, before=False)
    await provider.after_run(agent=None, session=session, context=None, state={})

    assert (await store.read(key) is not None) is covers_run

    next_turn = [*copy.deepcopy(stored), Message("user", ["Next."], message_id="question-next")]
    expected = await _pass(_registry(budget, []), copy.deepcopy(session), copy.deepcopy(next_turn))
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        sent = await _pass(_registry(budget, [], view_store=store), session, next_turn)
    assert sent == expected
    assert _modes(caplog) == [
        "persisted view restored" if covers_run else "full (nothing carried or saved)"
    ]


@pytest.mark.parametrize(
    ("case", "skipped"),
    [
        ("answer-only", True),
        ("no-tool-round", True),
        ("input-ending-on-an-assistant-message", True),
        ("host-keeps-the-list", False),
        ("unread-tool-round", False),
        ("unread-round-reusing-a-call-id", False),
        ("unread-user-message", False),
        ("unread-user-message-said-before", False),
        ("ends-on-a-user-message", False),
        ("answer-over-the-budget", False),
        ("decisions-moved", False),
        ("host-strategy", False),
        ("replaced-phase", False),
    ],
)
async def test_a_host_that_rebuilds_its_history_runs_no_stored_pass_that_would_add_nothing(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    skipped: bool,
) -> None:
    """The host never reads the stored list, and the next turn sends what it would have sent."""
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    covers_run = case == "host-keeps-the-list"
    store = _CountingStore()
    session = AgentSession(session_id="skipping")
    built: list[_Composed] = []
    registry = _registry(budget, built, view_store=store, stored_view_covers_run=covers_run)
    await _run_pass(registry, session, copy.deepcopy(transcript))
    pair = [] if case == "no-tool-round" else _call_pair("calls_run1", "{}", "af-call-1")
    if case == "input-ending-on-an-assistant-message":
        # Counted twice, it alone would take the prompt over the budget.
        pair.append(Message("assistant", ["Partly. " * (budget // 3)], message_id="partial"))
    if pair:
        await _run_pass(registry, session, [*copy.deepcopy(transcript), *copy.deepcopy(pair)])

    run = [*pair]
    if case == "unread-tool-round":
        run += _call_pair("calls_run2", "{}", "af-call-2", call_id="run2")
    elif case == "unread-round-reusing-a-call-id":
        run += _call_pair("calls_run2", "{}", "af-call-2")
    elif case == "unread-user-message":
        run.append(Message("user", ["One more thing."], message_id="added"))
    elif case == "unread-user-message-said-before":
        run.append(Message("user", [transcript[-1].text], message_id="added"))
    text = "Done. " * (budget * 4) if case == "answer-over-the-budget" else "Done."
    run.append(Message("assistant", [text], message_id="answer1"))
    if case == "ends-on-a-user-message":
        run.append(Message("user", ["Go on."], message_id="added"))
    if case == "decisions-moved":
        registry._views[session.session_id].bound = "bound to earlier decisions"
    if case == "host-strategy":
        cast(Any, built[-1])._host_strategies = {"unload": AsyncMock(return_value=False)}
    if case == "replaced-phase":
        built[-1].__class__ = type(
            "_Replaced", (type(built[-1]),), {"_last_resort": _Composed._last_resort}
        )
    stored = [*copy.deepcopy(transcript), *copy.deepcopy(run)]
    before = [(m.role, m.to_dict()["contents"]) for m in stored]
    session.state["in_memory"] = {"messages": stored}
    calls: list[int] = []

    async def counted(self: Any, messages: list[Message], **kwargs: Any) -> bool:
        calls.append(len(messages))
        return False

    monkeypatch.setattr(_Composed, "stored_call", counted)
    written = sum(store.writes.values())
    provider = SessionCompactionProvider(registry, tokenizer=TOKENIZER, before=False)
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await provider.after_run(agent=None, session=session, context=None, state={})

    lines = [r for r in caplog.records if r.getMessage() == STORED_PASS_SKIPPED_LOG]
    assert (len(calls), len(lines)) == ((0, 1) if skipped else (1, 0))
    if not skipped:
        return
    assert sum(store.writes.values()) == written
    assert [(m.role, m.to_dict()["contents"]) for m in stored] == before

    def next_turn() -> list[Message]:
        rebuilt_run = copy.deepcopy(run)
        if pair:
            rebuilt_run[0].message_id = "host-rebuilt-id"
        return [
            *copy.deepcopy(transcript),
            *rebuilt_run,
            Message("user", ["Next."], message_id="question-next"),
        ]

    rebuilt = AgentSession(session_id="rebuilt")
    rebuilt.state.update(copy.deepcopy(session.state))
    expected = await _pass(_registry(budget, []), rebuilt, next_turn())
    caplog.clear()
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        sent = await _pass(
            _registry(budget, [], view_store=store, stored_view_covers_run=False),
            session,
            next_turn(),
        )
    assert _modes(caplog) == ["persisted view restored"]
    assert sent == expected
