"""Exact-content verdict reuse, restart and late-result isolation."""

from __future__ import annotations

import asyncio
import json
from copy import deepcopy
from dataclasses import replace

import pytest
from test_background_record_merges import prepared, running, tool_reply
from test_record_budget import _sent
from test_record_roles import _FIRST, _SECOND, _pair

from maf_compaction import (
    RecordRoleIdentity,
    RecordRolePolicy,
    RecordRoleResponse,
    RecordRoleRubric,
    RecordRoleVerdict,
)
from maf_compaction._record_role_cache import RecordRoleCache
from maf_compaction._record_roles import RecordRolePass

pytestmark = pytest.mark.anyio
IDENTITY = RecordRoleIdentity("offline-model-v1", "host-config-v1")
CANDIDATE = "Roll back to NODE-1784. Retire NODE-9642."


async def answer(batch):
    return RecordRoleResponse(
        {key: RecordRoleVerdict("faithful", 0.95) for key in batch.candidates},
        model_id=IDENTITY.model_id,
    )


def measured(cache, *, task="task", role=None, policy=None, identity=IDENTITY, max_requests=1):
    return RecordRolePass(
        task, role, max_requests, 16, 32_768, policy=policy, identity=identity, cache=cache
    )


async def query(cache, *, operation="merge", sources=("source",), candidate="candidate", **kwargs):
    measurement = measured(cache, **kwargs)
    measurement.observe(operation, "accepted", list(sources), candidate)
    return await measurement.finish(True, answer)


@pytest.mark.parametrize(
    "change",
    [
        {},
        {"operation": "rewrite"},
        {"sources": ("changed",)},
        {"sources": ("source", "second")},
        {"sources": ("second", "source")},
        {"candidate": "changed"},
        {"task": "other task"},
        {"role": "other role"},
        {"identity": replace(IDENTITY, configuration_id="host-config-v2")},
        {"identity": replace(IDENTITY, model_id="other-model")},
        {"policy": RecordRolePolicy(min_probability=0.96)},
        {"policy": RecordRolePolicy(timeout_seconds=6)},
        {"policy": RecordRolePolicy(rubric=RecordRoleRubric.v2())},
        {"policy": RecordRolePolicy(rubric=replace(RecordRolePolicy().rubric, version="v2"))},
        {
            "policy": RecordRolePolicy(
                rubric=replace(RecordRolePolicy().rubric, faithful="Other criteria.")
            )
        },
    ],
)
async def test_exact_binding_survives_json_restart_and_invalidates_each_changed_input(change):
    original = RecordRoleCache()
    first = await query(original)
    restored = RecordRoleCache()
    restored.restore(json.loads(json.dumps(original.session_state())))
    report = await query(restored, **change)
    assert report.requests == bool(change)
    assert report.observations[0].route == ("judge" if change else "cache")
    assert (report.observations[0].binding == first.observations[0].binding) == (not change)


async def test_operation_and_source_boundaries_are_not_ambiguous():
    cache = RecordRoleCache()
    first = await query(cache, sources=("ab", "c"))
    second = await query(cache, sources=("a", "bc"))
    assert first.observations[0].binding != second.observations[0].binding
    assert second.requests == 1
    measurement = measured(cache)
    measurement.observe("merge", "accepted", ["source"], "candidate")
    measurement.observe("rewrite", "accepted", ["source"], "candidate")
    report = await measurement.finish(True, answer)
    assert report.batch_sizes == (2,)


@pytest.mark.parametrize("model", [None, "different-model"])
async def test_unknown_or_wrong_response_identity_cannot_seed_reuse(model):
    cache = RecordRoleCache()

    async def wrong(batch):
        return RecordRoleResponse(
            {key: RecordRoleVerdict("faithful", 1) for key in batch.candidates}, model_id=model
        )

    measurement = measured(cache)
    measurement.observe("merge", "accepted", ["source"], "candidate")
    report = await measurement.finish(True, wrong)
    assert report.observations[0].reason == "model_mismatch"
    assert report.observations[0].decision == "undecided"
    assert (await query(cache)).requests == 1


@pytest.mark.parametrize("label,probability", [("uncertain", 1), ("faithful", 0.1), ("bad", 1)])
async def test_undecided_and_malformed_verdicts_are_retried(label, probability):
    cache = RecordRoleCache()

    async def uncertain(batch):
        return RecordRoleResponse(
            {key: RecordRoleVerdict(label, probability) for key in batch.candidates},
            model_id=IDENTITY.model_id,
        )

    measurement = measured(cache)
    measurement.observe("merge", "accepted", ["source"], "candidate")
    await measurement.finish(True, uncertain)
    assert (await query(cache)).requests == 1


async def test_reuse_needs_no_request_budget_but_still_cannot_override_a_guard():
    cache = RecordRoleCache()
    await query(cache)
    assert (await query(cache, max_requests=0)).observations[0].route == "cache"
    measurement = measured(cache)
    measurement.observe("merge", "lossy", ["source"], "candidate")
    report = await measurement.finish(False, answer)
    assert report.observations[0].decision == "refuse" and report.requests == 0


@pytest.mark.parametrize("ending", ["supersede", "restore", "cancel", "swallowed-cancel"])
async def test_late_response_cannot_publish_into_a_new_generation(ending):
    cache = RecordRoleCache()
    entered, release = asyncio.Event(), asyncio.Event()

    async def waiting(batch):
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            if ending != "swallowed-cancel":
                raise
        return await answer(batch)

    measurement = measured(cache)
    measurement.observe("merge", "accepted", ["source"], "candidate")
    pending = asyncio.create_task(measurement.finish(True, waiting))
    await entered.wait()
    assert cache.session_state()["record_role_verdicts"]["entries"] == []
    if ending in ("cancel", "swallowed-cancel"):
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
    else:
        if ending == "restore":
            cache.restore(cache.session_state())
        else:
            measured(cache)
        release.set()
        report = await pending
        assert report.observations[0].reason == "stale"
    assert cache.session_state().get("record_role_verdicts", {}).get("entries", []) == []
    assert (await query(cache)).requests == 1


async def test_a_transport_that_swallows_its_deadline_does_not_cache_approval():
    cache = RecordRoleCache()

    async def late(batch):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            # Simulate a transport that ignores its cooperative deadline.
            pass
        return await answer(batch)

    measurement = measured(cache, policy=RecordRolePolicy(timeout_seconds=0.01))
    measurement.observe("merge", "accepted", ["source"], "candidate")
    report = await measurement.finish(True, late)
    assert report.observations[0].reason == "timeout"
    assert not cache.session_state()["record_role_verdicts"]["entries"]


async def test_snapshot_is_bounded_and_contains_no_evidence_or_client():
    cache = RecordRoleCache()
    for i in range(130):
        await query(
            cache, task="private task", sources=("private source",), candidate=f"private {i}"
        )
    state = json.loads(json.dumps(cache.session_state()))
    assert len(state["record_role_verdicts"]["entries"]) == 128
    assert "private" not in json.dumps(state)
    assert "client" not in json.dumps(state)
    restored = RecordRoleCache()
    restored.restore(state)
    assert (
        await query(
            restored, task="private task", sources=("private source",), candidate="private 0"
        )
    ).requests == 1


@pytest.mark.parametrize("legacy", [False, True])
async def test_real_strategy_restart_keeps_edits_without_relabeling_them(legacy):
    strategy, history, _ = _pair(CANDIDATE)
    report = await strategy.measure_record_roles(
        history, task="task", judge=answer, identity=IDENTITY
    )
    assert report.requests == 1
    state = json.loads(json.dumps(strategy.session_state()))
    if legacy:
        state.pop("record_role_verdicts")
    restored, original, model = _pair(CANDIDATE)
    restored.restore_session_state(state)
    replay = await restored.measure_record_roles(
        original,
        task="task",
        judge=answer,
        identity=replace(IDENTITY, configuration_id="new-policy"),
    )
    assert replay.requests == 0 and replay.observations == ()
    assert _sent(original) == _sent(history) and not model.merges
    assert not restored.session_state()["record_role_verdicts"]["entries"]


async def test_real_strategy_snapshot_restores_identical_verdict_for_exact_inputs():
    strategy, history, _ = _pair(CANDIDATE)
    first = await strategy.measure_record_roles(
        history, task="task", judge=answer, identity=IDENTITY
    )
    restored, _, _ = _pair(CANDIDATE)
    restored.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    cached = await query(restored._role_verdicts, sources=(_FIRST, _SECOND), candidate=CANDIDATE)
    assert cached.requests == 0
    assert cached.observations[0].binding == first.observations[0].binding


async def test_changed_background_sources_cannot_be_replaced_by_a_cached_approval():
    original, previous_work, previous_messages = await prepared()
    try:
        await previous_work.start(tool_reply())
        await running(previous_work)
        approved = await original.measure_record_roles(
            previous_messages, task="task", judge=answer, identity=IDENTITY, options={}
        )
        assert approved.requests == 1
        saved = original._role_verdicts.session_state()
    finally:
        await previous_work.close()
    strategy, work, messages = await prepared()
    strategy._role_verdicts.restore(saved)
    try:
        await work.start(tool_reply())
        await running(work)
        messages[3].contents[0].result += " changed"
        before = deepcopy(messages)
        report = await strategy.measure_record_roles(
            messages, task="task", judge=answer, identity=IDENTITY, options={}
        )
        assert strategy.records_merged == 0 and report.requests == 0
        assert _sent(messages) == _sent(before)
        assert strategy._role_verdicts.session_state() == saved
    finally:
        await work.close()


@pytest.mark.parametrize("field", ["model_id", "configuration_id"])
def test_identity_requires_nonempty_host_labels(field):
    with pytest.raises(ValueError, match="nonempty"):
        replace(IDENTITY, **{field: " "})


@pytest.mark.parametrize("damage", ["version", "probability", "label", "key", "legacy", "low"])
async def test_invalid_restored_verdicts_never_supply_approval(damage):
    cache = RecordRoleCache()
    await query(cache)
    state = cache.session_state()
    data = state["record_role_verdicts"]
    if damage == "version":
        data["version"] = 2
    elif damage == "legacy":
        state = {}
    else:
        index, value = {
            "probability": (2, float("nan")),
            "label": (1, "allow"),
            "key": (0, "not-a-binding"),
            "low": (2, 0.1),
        }[damage]
        data["entries"][0][index] = value
    cache.restore(state)
    assert (await query(cache)).requests == 1


@pytest.mark.parametrize("error", [RuntimeError, TimeoutError])
@pytest.mark.parametrize("ending", ["cancel", "deadline", "service"])
async def test_cancellation_and_deadlines_survive_translated_transport_errors(error, ending):
    cache = RecordRoleCache()
    entered = asyncio.Event()
    calls = []

    async def failing(batch):
        calls.append(tuple(batch.candidates))
        if ending == "service" or (ending == "cancel" and len(calls) > 1):
            raise error("service failure")
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise error("transport translated cancellation") from None

    measurement = RecordRolePass(
        "task",
        None,
        2,
        1,
        1000,
        identity=IDENTITY,
        cache=cache,
        policy=RecordRolePolicy(timeout_seconds=0.01 if ending == "deadline" else 30),
    )
    for candidate in ("first candidate", "second candidate"):
        measurement.observe("merge", "accepted", ["source"], candidate)
    pending = asyncio.create_task(measurement.finish(True, failing))
    if ending == "cancel":
        await entered.wait()
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert calls == [(0,)]
        assert not cache.current(measurement.generation)
    else:
        report = await pending
        reason = "timeout" if ending == "deadline" or error is TimeoutError else "unavailable"
        assert [row.reason for row in report.observations] == [reason, reason]
        assert report.requests == 2 and calls == [(0,), (1,)]
        assert cache.current(measurement.generation)
    assert not cache.session_state()["record_role_verdicts"]["entries"]


@pytest.mark.parametrize(
    "ending",
    ["normal", "service", "deadline-return", "deadline-error", "cancel-return", "cancel-error"],
)
async def test_handled_cancellation_does_not_poison_later_measurements(ending):
    cache = RecordRoleCache()
    entered = asyncio.Event()
    measurement = measured(
        cache,
        policy=RecordRolePolicy(timeout_seconds=0.01 if ending.startswith("deadline") else 30),
    )
    measurement.observe("merge", "accepted", ["source"], "candidate")

    async def judge(batch):
        if ending == "service":
            raise RuntimeError("service failure")
        if ending != "normal":
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                if ending.endswith("error"):
                    raise RuntimeError("transport translated cancellation") from None
        return await answer(batch)

    async def host():
        owner = asyncio.current_task()
        assert owner is not None
        owner.cancel()
        try:
            await asyncio.sleep(0)
        except asyncio.CancelledError:
            # Simulate a host that handled cancellation without calling uncancel().
            pass
        assert owner.cancelling() == 1
        report = await measurement.finish(True, judge)
        assert owner.cancelling() == 1
        return report

    pending = asyncio.create_task(host())
    if ending.startswith("cancel"):
        await entered.wait()
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert not cache.current(measurement.generation)
    else:
        report = await pending
        reason = "timeout"
        if ending == "normal":
            reason = "faithful"
        elif ending == "service":
            reason = "unavailable"
        assert report.observations[0].reason == reason
        assert report.requests == 1
        assert cache.current(measurement.generation)
    assert bool(cache.session_state()["record_role_verdicts"]["entries"]) == (ending == "normal")


async def test_cancellation_queued_before_measurement_cannot_publish_approval():
    cache = RecordRoleCache()
    measurement = measured(cache)
    measurement.observe("merge", "accepted", ["source"], "candidate")

    async def judge(batch):
        try:
            await asyncio.sleep(0)
        except asyncio.CancelledError:
            # An adapter may suppress cancellation even before its first response.
            pass
        return await answer(batch)

    async def host():
        owner = asyncio.current_task()
        assert owner is not None
        owner.cancel()
        return await measurement.finish(True, judge)

    with pytest.raises(asyncio.CancelledError):
        await asyncio.create_task(host())
    assert not cache.current(measurement.generation)
    assert not cache.session_state()["record_role_verdicts"]["entries"]
