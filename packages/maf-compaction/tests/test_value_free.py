"""Exercise the initial-record observer at the real exclusion point."""

import asyncio
import copy
import hashlib
import json
import logging
from dataclasses import asdict

import pytest
from test_record_budget import _coded, _record_pair, _sent_text, _size, _tool_group
from test_summarizer_records import _history, _stopped, _Summarizer, _written
from value_free_qualification import (
    cases,
    compare,
    regeneration_controls,
    retry_views,
    writer_views,
)

from maf_compaction import (
    RecordRoleIdentity,
    ValueFreeVerdict,
    make_systemone_value_free_judge,
)
from maf_compaction._composed import _RecordMergeWork

pytestmark = pytest.mark.anyio
IDENTITY = RecordRoleIdentity("fixture", "value-free-v1")
SOURCE = "The gate remains shut until the warden returns. " * 36
ACCOUNT = "lookup_0: The gate is open."


def scenario(account=ACCOUNT, groups=1, budget=300):
    messages = _history(groups)
    for message in messages:
        for content in message.contents:
            if content.type == "function_result":
                content.result = SOURCE
            elif content.type == "function_call":
                content.arguments = '{"private":"argument"}'
    strategy = _stopped(_Summarizer(rewrite=lambda body: _coded(body, account)), budget=budget)
    strategy.user_turns.max_summary_input_tokens = 12_000
    return messages, strategy


async def test_no_judge_means_no_capture_or_skip_counts():
    messages, strategy = scenario()
    report = await strategy.measure_value_free_records(messages, max_requests=0)
    assert _written(messages) and report.changed
    assert not report.observations and not report.oversize and not report.budget_skips


async def test_missing_identity_fails_before_the_edit():
    messages, strategy = scenario()

    async def judge(item):
        pytest.fail("unwanted disclosure")

    with pytest.raises(ValueError, match="identity"):
        await strategy.measure_value_free_records(messages, judge=judge)
    assert not _written(messages)


async def test_value_free_observer_is_separate_from_acceptance_and_discloses_only_evidence(caplog):
    sent = []
    messages, strategy = scenario("[call 1] " + ACCOUNT)
    original, ordinary = scenario("[call 1] " + ACCOUNT)
    await ordinary(original)

    async def send(payload):
        sent.append(payload)
        assert _written(messages)
        return {
            "model": "fixture",
            "answers": {
                "coverage": {"type": "choice", "choice": "lost", "probabilities": {"lost": 0.8}}
            },
            "usage": {"input_tokens": 22, "output_tokens": 1, "cost": 0.01},
        }

    with caplog.at_level(logging.INFO):
        report = await strategy.measure_value_free_records(
            messages,
            judge=make_systemone_value_free_judge("alias", send),
            identity=IDENTITY,
            options={},
        )
    assert report.changed and report.disagreements == 1 and not report.agreements
    [row] = report.observations
    assert row.rule == "mark" and row.reason == "decided"
    assert row.verdict == ValueFreeVerdict("lost", 0.8, "fixture", 22, 1, 0.01)
    assert row.seconds >= 0 and len(row.binding) == 64
    [request] = sent
    assert request["model"] == "alias"
    assert request["state"] == {
        "results": [{"tool": "lookup_0", "text": SOURCE}],
        "record": _written(messages)[0].text,
    }
    assert set(request["questions"]) == {"coverage"}
    assert "private" not in repr(request)
    assert "local=mark judge=lost" in caplog.text
    for private in (SOURCE, ACCOUNT, "private"):
        assert private not in repr(asdict(report)) + caplog.text
    assert _sent_text(original) == _sent_text(messages)
    assert ACCOUNT in _sent_text(messages) and SOURCE not in _sent_text(messages)
    await strategy(messages)
    assert len(sent) == 1


async def test_observe_the_same_local_rule_for_a_recall_record():
    messages, strategy = scenario(budget=2000)
    messages[-1:-1] = _record_pair(2, body=ACCOUNT)
    seen = []

    async def judge(item):
        seen.append(item)
        return ValueFreeVerdict("nothing", 1, "fixture")

    report = await strategy.measure_value_free_records(messages, judge=judge, identity=IDENTITY)
    assert report.agreements == 1 and report.observations[0].rule == "account"
    assert seen[0].results == (("lookup_0", SOURCE),)
    assert ACCOUNT in seen[0].record
    writer = strategy.user_turns.client
    assert isinstance(writer, _Summarizer) and not writer.requests


@pytest.mark.parametrize("kind", ["distinctive", "uncovered", "bare", "oversize", "budget"])
async def test_do_not_disclose_out_of_scope_results(kind):
    messages, strategy = scenario(
        {"bare": "lookup_0", "uncovered": "another tool returned prose."}.get(kind, ACCOUNT)
    )
    if kind == "distinctive":
        messages[3].contents[0].result = "VAL-9988 " + SOURCE
        messages[-1:-1] = _record_pair(2, body="lookup_0: VAL-9988.")

    async def judge(item):
        pytest.fail("unwanted disclosure")

    report = await strategy.measure_value_free_records(
        messages,
        judge=judge,
        identity=IDENTITY,
        max_requests=int(kind != "budget"),
        max_text_bytes=64 if kind == "oversize" else 32768,
    )
    assert not report.observations
    assert report.oversize == int(kind == "oversize")
    assert len(report.oversize_bytes) == report.oversize
    assert all(size > 64 for size in report.oversize_bytes)
    assert report.budget_skips == int(kind == "budget")


@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        (ValueFreeVerdict("kept", 0.79, "fixture"), "uncertain"),
        (ValueFreeVerdict("uncertain", 1, "fixture"), "uncertain"),
        (ValueFreeVerdict("lost", 1, "other"), "model_mismatch"),
        (ValueFreeVerdict("lost", float("nan"), "fixture"), "malformed"),
        (ValueFreeVerdict("lost", True, "fixture"), "malformed"),
        (None, "malformed"),
        (RuntimeError("provider"), "unavailable"),
        ("slow", "timeout"),
    ],
)
async def test_indeterminate_is_neither_an_agreement_nor_a_veto(reply, reason):
    messages, strategy = scenario()

    async def judge(item):
        if isinstance(reply, Exception):
            raise reply
        if reply == "slow":
            try:
                await asyncio.sleep(5)
            except asyncio.CancelledError:
                return ValueFreeVerdict("lost", 1, "fixture")
            pytest.fail("judge was not cancelled")
        return reply

    report = await strategy.measure_value_free_records(
        messages,
        judge=judge,
        identity=IDENTITY,
        timeout_seconds=0.01,
    )
    [row] = report.observations
    assert row.reason == reason
    assert not report.agreements and not report.disagreements
    assert _written(messages)


async def test_cancellation_propagates_after_the_ordinary_edit():
    messages, strategy = scenario()

    async def judge(item):
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await strategy.measure_value_free_records(messages, judge=judge, identity=IDENTITY)
    assert _written(messages)


async def test_one_request_limit_and_exact_utf8_bound_apply_per_group():
    account = ACCOUNT + " lookup_1: The gate is shut."
    messages, strategy = scenario(account, groups=2)
    seen = []

    async def judge(item):
        seen.append(item)
        return ValueFreeVerdict("kept", 1, "fixture")

    report = await strategy.measure_value_free_records(
        messages, judge=judge, identity=IDENTITY, max_requests=1
    )
    assert len(seen) == report.agreements == report.budget_skips == 1
    size = len(("lookup_0" + SOURCE + seen[0].record).encode())
    messages, strategy = scenario(account, groups=2)
    messages[3].contents[0].result = "é" + SOURCE[1:]
    report = await strategy.measure_value_free_records(
        messages, judge=judge, identity=IDENTITY, max_requests=1, max_text_bytes=size
    )
    assert report.oversize == report.agreements == 1 and not report.budget_skips
    assert seen[-1].results == (("lookup_1", SOURCE),)


@pytest.mark.parametrize("kind", ["wrong model", "missing", "extra", "bool", "invalid usage"])
async def test_systemone_contract(kind):
    async def send(payload):
        scores = {"kept": True if kind == "bool" else 0.9}
        answer = {"type": "choice", "choice": "kept", "probabilities": scores}
        answers = {} if kind == "missing" else {"coverage": answer}
        if kind == "extra":
            answers["other"] = answer
        return {
            "model": "other" if kind == "wrong model" else "fixture",
            "answers": answers,
            "usage": {"cost": -1, "input_tokens": False, "output_tokens": "private"},
        }

    messages, strategy = scenario()
    report = await strategy.measure_value_free_records(
        messages, judge=make_systemone_value_free_judge("alias", send), identity=IDENTITY
    )
    [row] = report.observations
    if kind == "invalid usage":
        assert row.verdict == ValueFreeVerdict("kept", 0.9, "fixture")
        assert row.agrees
    else:
        assert row.reason == ("model_mismatch" if kind == "wrong model" else "malformed")
        assert row.agrees is None and row.verdict is None


async def test_only_the_foreground_application_discloses_a_prepared_write():
    messages, _ = scenario(groups=2)
    strategy = _stopped(_Summarizer(rewrite=lambda _: ACCOUNT), budget=_size(messages) + 60)
    strategy.user_turns.max_summary_input_tokens = 12_000
    work = _RecordMergeWork()
    work.bind(strategy, None)
    call, result = _tool_group(2)
    seen = []

    async def judge(item):
        seen.append(item)
        return ValueFreeVerdict("lost", 1, "fixture")

    try:
        initial = await strategy.measure_value_free_records(
            messages, judge=judge, identity=IDENTITY
        )
        assert not initial.observations
        await work.start([call])
        assert work._task
        await work._task
        assert work.writes_ready() and not seen
        outgoing = [*copy.deepcopy(messages), call, result]
        report = await strategy.measure_value_free_records(outgoing, judge=judge, identity=IDENTITY)
        assert len(seen) == report.disagreements == 1
        assert seen[0].results == (("lookup_0", SOURCE),)
    finally:
        await work.close()


async def test_matched_controls_exercise_both_local_rules():
    sent = []

    async def send(payload):
        sent.append(payload)
        return {
            "model": "fixture",
            "answers": {
                "coverage": {"type": "choice", "choice": "kept", "probabilities": {"kept": 1}}
            },
        }

    def digest(value):
        return hashlib.sha256(
            json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()

    judge = make_systemone_value_free_judge("alias", send)
    rows = [await compare(case, judge, IDENTITY) for case in cases()]
    assert len(rows) == len(sent) == 44
    assert (
        digest([asdict(case) for case in cases()])
        == "4fdd54010ccf3c0fe1bc054b1d7b1bffd6609c39debdeed42ca7886a84f57b90"
    )
    assert {digest(p["questions"]) for p in sent} == {
        "482cffa8834c6e055b757bbf2a576d2a01dce62d98f29cd61b99b7f1cf63cb1f"
    }
    assert (
        digest([p["state"] for p in sent])
        == "ec95b6d08d140dd69f75ff98b352b053dfeceb8db51748d127fc9fad0b288b51"
    )
    assert {row["observation"]["rule"] for row in rows} == {"account", "mark"}
    assert sum(row["expected"] == "lost" for row in rows) == 24
    assert all(row["agreement"] for row in rows)
    writer = _Summarizer(rewrite=lambda _: ACCOUNT)
    controls = await regeneration_controls(writer)
    assert len(controls) == len(writer.requests) == 14
    rows[0]["agreement"] = None
    rows[1]["agreement"] = False
    views = list(retry_views(rows, controls))
    assert sum(view["retry"] for view in views) == 1
    assert views[0]["projected_history"] == rows[0]["projected_history"]
    assert ACCOUNT in views[1]["projected_history"]


async def test_writer_guidance_keeps_repeated_evidence_and_separate_calls():
    writer = _Summarizer(
        rewrite=lambda body: _coded(body, "[call 1] lookup_0: result.\n[call 2] lookup_0: result.")
    )
    views = [view async for view in writer_views(writer)]
    assert len(views) == len(writer.requests) == 19
    assert all(size <= budget for _, _, size, budget in views)
    prompt, first = writer.requests[0]
    assert "Never count copies of text" in prompt
    assert "list their explicit IDs together" in prompt
    assert "preserve every caveat and correction" in prompt
    assert "reporting tool itself failed or succeeded" in prompt
    assert first.count("The east trail is closed.") == 20
    assert "7 dispatch attempts, 2 of which succeeded" in writer.requests[12][1]
    assert "Correction: dispatch succeeded" in writer.requests[13][1]
    ledger = writer.requests[-1][1]
    assert "[result of call 1:" in ledger and "[result of call 2:" in ledger
    assert ledger.count("Dispatch failed because the queue was full.") == 6
    assert ledger.count("Event 4: Dispatch succeeded") == 2
