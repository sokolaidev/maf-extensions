"""Host ownership, disclosure and versioned policy through the record strategy."""

from __future__ import annotations

import asyncio
from dataclasses import asdict

import pytest
from test_record_roles import _pair

from maf_compaction import (
    RecordRolePolicy,
    RecordRoleResponse,
    RecordRoleRubric,
    RecordRoleVerdict,
    make_decision_role_judge,
)
from maf_compaction._record_roles import RecordRolePass

pytestmark = pytest.mark.anyio


class HostTransport:
    def __init__(self):
        self.payloads = []
        self.closed = False

    async def __call__(self, payload):
        self.payloads.append(payload)
        return {
            "model": "Microsoft-Decision-1.1",
            "answers": {
                name: {"type": "choice", "choice": "faithful", "probabilities": {"faithful": 0.9}}
                for name in payload["questions"]
            },
        }

    async def aclose(self):
        self.closed = True


async def test_host_transport_and_offline_fake_share_policy_through_normal_strategy(caplog):
    rubric = RecordRoleRubric(version="host-roles-v2", instructions="Preserve the rollback role.")
    policy = RecordRolePolicy(rubric=rubric, min_probability=0.95, timeout_seconds=2)
    transport = HostTransport()
    candidate = "Roll back to NODE-1784. Retire NODE-9642."

    async def fake(batch):
        assert batch.rubric == rubric
        return RecordRoleResponse(
            {key: RecordRoleVerdict("faithful", 0.9) for key in batch.candidates},
            model_id="offline-fixture-v1",
        )

    reports = []
    for judge in (make_decision_role_judge("host-selected-deployment", transport), fake):
        strategy, history, _ = _pair(candidate)
        reports.append(
            await strategy.measure_record_roles(
                history, task="Which node receives the rollback?", judge=judge, policy=policy
            )
        )
    for report in reports:
        assert report.policy == policy
        assert report.observations[0].reason == "uncertain"
        assert report.observations[0].strategy_outcome == "accepted"
        assert report.request_details[0].input_tokens is None
        assert report.request_details[0].output_tokens is None
        assert report.judge_seconds >= 0
        assert candidate not in repr(asdict(report))
    assert reports[0].request_details[0].model_id == "Microsoft-Decision-1.1"
    assert reports[1].request_details[0].model_id == "offline-fixture-v1"
    question = transport.payloads[0]["questions"]["record_0"]
    assert question["instructions"].endswith(rubric.instructions)
    assert question["criteria"]["faithful"] == rubric.faithful
    assert candidate not in repr(question)
    assert candidate not in caplog.text
    assert not transport.closed
    await transport.aclose()
    assert transport.closed


async def test_disabled_disclosure_and_ordinary_compaction_leave_client_idle():
    transport = HostTransport()
    judge = make_decision_role_judge("configured", transport)
    candidate = "Roll back to NODE-1784. Retire NODE-9642."
    strategy, history, _ = _pair(candidate)
    await strategy(history)
    strategy, history, _ = _pair(candidate)
    report = await strategy.measure_record_roles(
        history, task="Rollback?", judge=judge, max_requests=0
    )
    assert report.requests == 0
    assert report.observations[0].reason == "request_budget"
    assert transport.payloads == [] and not transport.closed


async def test_utf8_limit_withholds_whole_candidate_without_truncating():
    measurement = RecordRolePass("task", None, 2, 1, 8)
    measurement.observe("merge", "accepted", ["éé"], "x")
    measurement.observe("rewrite", "accepted", ["é"], "x")
    seen = []

    async def judge(batch):
        seen.append(batch)
        return {key: RecordRoleVerdict("faithful", 1) for key in batch.candidates}

    report = await measurement.finish(True, judge)
    assert [row.reason for row in report.observations] == ["oversize", "faithful"]
    assert list(seen[0].candidates) == [1]
    assert seen[0].candidates[1].sources == ("é",)
    assert report.request_details[0].model_id is None


@pytest.mark.parametrize("mode", ["cancel", "deadline"])
async def test_cancellation_reaches_host_transport_without_closing_it(mode):
    started, cleaned = asyncio.Event(), asyncio.Event()

    class WaitingTransport(HostTransport):
        async def __call__(self, payload):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaned.set()

    transport = WaitingTransport()
    policy = RecordRolePolicy(timeout_seconds=0.01 if mode == "deadline" else 30)
    measurement = RecordRolePass("task", None, 1, 1, 100, policy=policy)
    measurement.observe("merge", "accepted", ["source"], "candidate")
    task = asyncio.create_task(
        measurement.finish(True, make_decision_role_judge("configured", transport))
    )
    await started.wait()
    if mode == "cancel":
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        report = await task
        assert report.observations[0].reason == "timeout"
        assert report.requests == 1 and report.request_details[0].model_id is None
    assert cleaned.is_set() and not transport.closed


@pytest.mark.parametrize("mode", ["error", "malformed"])
async def test_failures_preserve_usage_without_logging_payload_or_exception(mode, caplog):
    measurement = RecordRolePass("private task", None, 1, 1, 100)
    measurement.observe("merge", "accepted", ["private source"], "private candidate")

    async def judge(batch):
        if mode == "error":
            raise RuntimeError("credential-shaped-secret and private source")
        return RecordRoleResponse({}, input_tokens=7, model_id="host-model")

    report = await measurement.finish(True, judge)
    assert report.observations[0].reason == ("unavailable" if mode == "error" else "malformed")
    assert report.observations[0].decision == "undecided"
    assert report.request_details[0].input_tokens == (None if mode == "error" else 7)
    assert report.request_details[0].output_tokens is None
    assert "private" not in repr(asdict(report))
    assert "credential-shaped-secret" not in caplog.text


@pytest.mark.parametrize("threshold", [-1, 1.1, float("nan"), float("inf"), True])
def test_policy_rejects_invalid_confidence(threshold):
    with pytest.raises(ValueError, match="min_probability"):
        RecordRolePolicy(min_probability=threshold)


@pytest.mark.parametrize("seconds", [0, -1, float("nan"), float("inf"), True])
def test_policy_rejects_invalid_deadlines(seconds):
    with pytest.raises(ValueError, match="timeout_seconds"):
        RecordRolePolicy(timeout_seconds=seconds)


@pytest.mark.parametrize("name", ["version", "instructions", "faithful", "changed", "uncertain"])
def test_rubric_requires_version_and_all_criteria(name):
    with pytest.raises(ValueError, match="nonempty"):
        RecordRoleRubric(**{name: " "})
