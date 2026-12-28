"""Every route that lets go of a carried view outside the pass that declines it says why."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any, cast

import pytest
from agent_framework import AgentSession, Message
from agent_framework._compaction import apply_compaction
from test_call_carryover import _budget, _compact, _Composed, _Rebuilding, _registry, _transcript
from test_persisted_view_passes import _compactor, _pass
from test_record_budget import _strategy, _Summarizer

from maf_compaction import CompactionBudgetExceeded, InMemoryViewStore
from maf_compaction._composed import SavedLayoutOutcome, ViewReleaseReason, log_view_release

pytestmark = pytest.mark.anyio

_LOGGER = "maf_compaction._carryover"
_PREFIX = "Compaction released the carried view: "


def _released(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage()[len(_PREFIX) : -1]
        for r in caplog.records
        if r.name == _LOGGER and r.getMessage().startswith(_PREFIX)
    ]


def _messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == _LOGGER]


def _with(reason: ViewReleaseReason, outcome: SavedLayoutOutcome) -> str:
    return f"{reason.value}; {outcome.value}"


def _fresh() -> _Composed:
    return _strategy(_Summarizer(), budget=_budget(_transcript(14, 10, 6), 0.6), policy="shed")


async def _carrying() -> _Composed:
    strategy = _fresh()
    await _compact(strategy, _transcript(14, 10, 6))
    assert strategy.carries_view
    return strategy


@pytest.fixture
def debug(caplog: pytest.LogCaptureFixture) -> pytest.LogCaptureFixture:
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    return caplog


@pytest.mark.parametrize("held", [True, False])
async def test_forget_carried_view_logs_the_reason_given_once(
    debug: pytest.LogCaptureFixture, held: bool
) -> None:
    strategy = await _carrying() if held else _fresh()

    strategy.forget_carried_view()
    strategy.forget_carried_view(reason=ViewReleaseReason.OVER_CAP)

    assert _released(debug) == ([ViewReleaseReason.HOST] if held else [])


@pytest.mark.parametrize("held", [True, False])
async def test_restoring_other_decisions_logs_the_release(
    debug: pytest.LogCaptureFixture, held: bool
) -> None:
    strategy = await _carrying() if held else _fresh()
    strategy.restore_decisions(strategy.decision_state())
    assert strategy.carries_view is held

    strategy.restore_decisions(_fresh().decision_state())

    assert not strategy.carries_view
    assert _released(debug) == ([ViewReleaseReason.DECISIONS_RESTORED] if held else [])


@pytest.mark.parametrize("held", [True, False])
async def test_restoring_another_snapshot_logs_the_release(
    debug: pytest.LogCaptureFixture, held: bool
) -> None:
    strategy = await _carrying() if held else _fresh()
    strategy.restore_session_state(strategy.session_state())
    assert strategy.carries_view is held

    other = _fresh().session_state()
    differing = sorted(
        key for key, value in strategy.session_state().items() if other[key] != value
    )
    strategy.restore_session_state(other)

    assert not strategy.carries_view and (differing or not held)
    named = f"{ViewReleaseReason.STATE_RESTORED.value}; differing state: {', '.join(differing)}"
    assert _released(debug) == ([named] if held else [])


async def test_a_restored_snapshot_names_entries_either_side_lacks_and_counts_unknown_ones(
    debug: pytest.LogCaptureFixture,
) -> None:
    strategy = await _carrying()
    held = strategy.session_state()
    assert held["batch_resume"] is None and "record_write_deadlines" not in held
    other = {key: value for key, value in held.items() if key != "batch_resume"}
    other["record_write_deadlines"] = {}
    other["a host's own\nname"] = 1

    strategy.restore_session_state(other)

    named = "batch_resume, record_write_deadlines, 1 unknown to this strategy"
    assert _released(debug) == [
        f"{ViewReleaseReason.STATE_RESTORED.value}; differing state: {named}"
    ]


async def test_a_verdict_judged_since_the_snapshot_was_saved_keeps_the_view_and_the_verdict(
    debug: pytest.LogCaptureFixture,
) -> None:
    from test_prompt_judging import Judge, controller

    strategy = await _carrying()
    judging = controller(Judge())
    strategy.user_turns.prompt_judging = judging
    saved = strategy.session_state()
    bound = strategy.view_decisions_digest()
    # What a background worker's judge does between two phases: it shares this controller.
    assert (await judging.evaluate("merge", 0, "instructions", "source")).reason == "decided"
    [verdict] = judging.session_state()["entries"]
    assert strategy.session_state() != saved
    assert strategy.view_decisions_digest() == bound, "a stored view stays bound"

    strategy.restore_session_state(saved)

    assert strategy.carries_view and not _released(debug)
    assert judging.session_state()["entries"] == [verdict]


@pytest.mark.parametrize("held", [True, False])
async def test_offering_a_saved_layout_logs_the_release(
    debug: pytest.LogCaptureFixture, held: bool
) -> None:
    saved = (await _carrying()).take_saved_view()
    assert saved is not None
    debug.clear()
    strategy = await _carrying() if held else _fresh()

    strategy.restore_saved_view(saved)

    assert _released(debug) == ([ViewReleaseReason.SAVED_OFFERED] if held else [])


@pytest.mark.parametrize("outcome", ["saved", "moved", "unrepresentable", "none-held"])
async def test_taking_the_saved_view_logs_each_outcome(
    debug: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    strategy = _fresh() if outcome == "none-held" else await _carrying()
    if outcome == "moved":
        await strategy(_transcript(9, 8, 15))
    if outcome == "unrepresentable":
        monkeypatch.setattr("maf_compaction._composed.save_view", lambda *_: None)

    taken = strategy.take_saved_view()
    strategy.take_saved_view()

    ended = ViewReleaseReason.TURN_ENDED
    assert (taken is not None) is (outcome == "saved")
    assert (
        _released(debug)
        == {
            "saved": [_with(ended, SavedLayoutOutcome.RETURNED)],
            "moved": [_with(ended, SavedLayoutOutcome.MOVED)],
            "unrepresentable": [_with(ended, SavedLayoutOutcome.UNREPRESENTABLE)],
            "none-held": [],
        }[outcome]
    )


async def test_taking_the_saved_view_logs_the_callers_reason(
    debug: pytest.LogCaptureFixture,
) -> None:
    strategy = await _carrying()

    strategy.take_saved_view(reason=ViewReleaseReason.SESSION_RELEASED)

    assert _released(debug) == [
        _with(ViewReleaseReason.SESSION_RELEASED, SavedLayoutOutcome.RETURNED)
    ]


def _raising(error: BaseException) -> Callable[..., Awaitable[Any]]:
    async def fail(*_: Any, **__: Any) -> Any:
        raise error

    return fail


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (RuntimeError("boom"), ViewReleaseReason.PASS_FAILED),
        (CompactionBudgetExceeded(2, 1), ViewReleaseReason.OVER_BUDGET_UNSETTLED),
    ],
)
@pytest.mark.parametrize("held", [True, False])
async def test_a_pass_that_ends_early_logs_the_view_it_continued(
    debug: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    error: BaseException,
    reason: ViewReleaseReason,
    held: bool,
) -> None:
    transcript = _transcript(14, 10, 6)
    host = _Rebuilding(transcript)
    strategy = _fresh()
    if held:
        await _compact(strategy, host.hand())
        host.answered(1)
        assert strategy.carries_view
    monkeypatch.setattr(_Composed, "__call__", _raising(error))
    monkeypatch.setattr(_Composed, "_continued", _raising(error))

    with pytest.raises(type(error)):
        await strategy.compact_before(host.hand(), options={})

    assert strategy.pass_continued_view is held
    assert _released(debug) == ([reason] if held else [])


def _settled_then_over_budget() -> Callable[..., Awaitable[Any]]:
    async def over(self: _Composed, *_: Any, **__: Any) -> Any:
        self._settled = True  # pyright: ignore[reportPrivateUsage]
        raise CompactionBudgetExceeded(2, 1)

    return over


async def _changed(*_: Any, **__: Any) -> Any:
    return True


async def _changed_continued(*_: Any, **__: Any) -> Any:
    return True, None


def _failing_capture(error: BaseException) -> Callable[..., Any]:
    def capture(*_: Any, **__: Any) -> Any:
        raise error

    return capture


@pytest.mark.parametrize("error", [RuntimeError("boom"), asyncio.CancelledError()])
@pytest.mark.parametrize("route", ["completed", "settled-over-budget"])
@pytest.mark.parametrize("held", [True, False])
async def test_a_failed_capture_logs_the_view_the_pass_continued(
    debug: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    error: BaseException,
    route: str,
    held: bool,
) -> None:
    transcript = _transcript(14, 10, 6)
    host = _Rebuilding(transcript)
    strategy = _fresh()
    if held:
        await _compact(strategy, host.hand())
        host.answered(1)
        assert strategy.carries_view
    if route == "completed":
        monkeypatch.setattr(_Composed, "__call__", _changed)
        monkeypatch.setattr(_Composed, "_continued", _changed_continued)
    else:
        monkeypatch.setattr(_Composed, "__call__", _settled_then_over_budget())
        monkeypatch.setattr(_Composed, "_continued", _settled_then_over_budget())
    monkeypatch.setattr("maf_compaction._composed.CarriedView", _failing_capture(error))

    with pytest.raises(type(error)):
        await strategy.compact_before(host.hand(), options={})

    assert not strategy.carries_view
    assert _released(debug) == ([ViewReleaseReason.CAPTURE_FAILED] if held else [])


async def _registry_pass(registry: Any, session: AgentSession) -> _Composed:
    with registry.activate(session) as stack:
        strategy = cast(_Composed, stack.strategy)
        await _compact(strategy, _transcript(14, 10, 6))
    return strategy


def _registry_for(**options: Any) -> Any:
    return _registry(_budget(_transcript(14, 10, 6), 0.6), [], **options)


async def test_the_carried_view_cap_logs_each_view_it_lets_go_and_whose_it_was(
    debug: pytest.LogCaptureFixture,
) -> None:
    registry = _registry_for(max_carried_views=1)
    older = AgentSession()

    await _registry_pass(registry, older)
    assert _released(debug) == []
    await _registry_pass(registry, AgentSession())

    assert _released(debug) == [f"{ViewReleaseReason.OVER_CAP.value}; session={older.session_id!r}"]


async def test_an_evicted_stack_logs_the_view_it_carried_and_whose_it_was(
    debug: pytest.LogCaptureFixture,
) -> None:
    registry = _registry_for(max_cached_sessions=1)
    first = await _registry_pass(registry, AgentSession())
    first.forget_carried_view()
    debug.clear()
    evicted = AgentSession()

    await _registry_pass(registry, evicted)
    assert _released(debug) == []
    await _registry_pass(registry, AgentSession())

    assert _released(debug) == [
        f"{ViewReleaseReason.EVICTED.value}; session={evicted.session_id!r}"
    ]


def test_a_session_id_cannot_end_the_release_line(debug: pytest.LogCaptureFixture) -> None:
    forged = "abc" + chr(10) + "Compaction released the carried view: forged."

    log_view_release(ViewReleaseReason.EVICTED, session_id=forged)

    [line] = _messages(debug)
    assert chr(10) not in line
    assert line.endswith(f"; session={forged!r}.")


@pytest.mark.parametrize("held", [True, False])
async def test_releasing_a_session_logs_the_view_it_carried(
    debug: pytest.LogCaptureFixture, held: bool
) -> None:
    registry = _registry_for()
    session = AgentSession()
    strategy = await _registry_pass(registry, session)
    if not held:
        strategy.forget_carried_view()
        debug.clear()

    registry.release(session.session_id)
    registry.release(session.session_id)

    assert _released(debug) == ([ViewReleaseReason.SESSION_RELEASED.value] if held else [])


@pytest.mark.parametrize("held", [True, False])
async def test_a_turn_end_logs_the_release(debug: pytest.LogCaptureFixture, held: bool) -> None:
    registry = _registry_for()
    session = AgentSession()
    strategy = await _registry_pass(registry, session)
    if not held:
        strategy.forget_carried_view()
        debug.clear()

    registry.release_carried_view(session.session_id)

    assert _released(debug) == ([ViewReleaseReason.TURN_ENDED.value] if held else [])


@pytest.mark.parametrize("held", [True, False])
async def test_invalidating_a_view_logs_the_release(
    debug: pytest.LogCaptureFixture, held: bool
) -> None:
    registry = _registry_for()
    session = AgentSession()
    strategy = await _registry_pass(registry, session)
    if not held:
        strategy.forget_carried_view()
        debug.clear()

    await registry.invalidate_view(session.session_id)

    assert _released(debug) == ([ViewReleaseReason.INVALIDATED] if held else [])


@pytest.mark.parametrize("held", [True, False])
async def test_a_write_over_unobserved_versions_logs_the_release(
    debug: pytest.LogCaptureFixture, held: bool
) -> None:
    registry = _registry_for(view_store=InMemoryViewStore())
    session = AgentSession(session_id="unobserved")
    with registry.activate(session) as stack:
        strategy = cast(_Composed, stack.strategy)
        if held:
            await _compact(strategy, _transcript(14, 10, 6))
            assert strategy.carries_view

        await registry._persist_view(session.session_id, strategy)

    assert _released(debug) == ([ViewReleaseReason.VERSIONS_UNOBSERVED] if held else [])


async def test_a_conflicting_write_logs_the_release(debug: pytest.LogCaptureFixture) -> None:
    transcript = _transcript(14, 10, 6)
    store = InMemoryViewStore()
    slow, fast = _registry_for(view_store=store), _registry_for(view_store=store)
    session, other = AgentSession(session_id="race"), AgentSession(session_id="race")

    with slow.activate(session) as stack:
        strategy = cast(_Composed, stack.strategy)
        await slow._load_view("race", strategy)
        await _pass(fast, other, _Rebuilding(transcript).hand())
        messages: list[Message] = _Rebuilding(transcript).hand()
        await apply_compaction(messages, strategy=_compactor(strategy))
        debug.clear()
        await slow._persist_view("race", strategy)

    assert _released(debug) == [ViewReleaseReason.NEWER_STORED]
