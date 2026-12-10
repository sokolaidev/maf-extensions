"""Operation boundaries through normal strategy entry points; role verdicts remain observational."""

from contextlib import suppress
from typing import Literal

import pytest
from role_qualification import _setup
from role_qualification_cases import cases
from test_background_record_merges import prepared, running, tool_reply
from test_record_budget import _sent, _sent_text, _size, _Summarizer
from test_usersummary import _LARGE_SUMMARY_CHARS, _conversation, _fold_scenario, _three_standing
from test_usersummary import _strategy as user_strategy
from test_usersummary import _Summarizer as UserSummarizer

from maf_compaction import CompactionBudgetExceeded, RecordRoleResponse, RecordRoleVerdict
from maf_compaction._preserve import set_preserved
from maf_compaction._toolsummary import consolidatable_record_groups, record_bodies

pytestmark = pytest.mark.anyio


def example(operation):
    return next(
        case
        for case in cases()
        if case.group == "parcel"
        and case.variant == ("rewrite-prose" if operation == "rewrite" else "prose")
    )


class Judge:
    def __init__(self, label: Literal["faithful", "changed"] = "faithful"):
        self.label = label
        self.calls = []

    async def __call__(self, batch):
        self.calls.append(batch)
        return RecordRoleResponse(
            {key: RecordRoleVerdict(self.label, 1) for key in batch.candidates},
            model_id="offline-operation-fixture",
        )


@pytest.mark.parametrize("operation", ["merge", "rewrite"])
@pytest.mark.parametrize("before_send", [False, True])
@pytest.mark.parametrize("label", ["faithful", "changed"])
async def test_record_candidate_verdict_does_not_authorize_or_undo_normal_edits(
    operation, before_send, label
):
    case = example(operation)
    history, _, strategy = _setup(case, case.candidate)
    original, _, control = _setup(case, case.candidate)
    judge = Judge(label)
    options = {} if before_send else None
    report = await strategy.measure_record_roles(
        history, task=case.task, judge=judge, options=options
    )
    if before_send:
        await control.compact_before(original, options={})
    else:
        await control(original)
    assert _sent(history) == _sent(original)
    [row] = report.observations
    assert (row.operation, row.strategy_outcome, row.route) == (operation, "accepted", "judge")
    assert row.decision == ("accept" if label == "faithful" else "refuse")
    assert report.requests == len(judge.calls) == 1
    assert case.candidate in _sent_text(history)


@pytest.mark.parametrize("operation", ["merge", "rewrite"])
@pytest.mark.parametrize("guard", ["no_gain", "missing_values", "host"])
async def test_normal_record_refusal_retains_sources_without_asking_an_accepting_judge(
    operation, guard
):
    case = example(operation)
    candidate = {
        "no_gain": "REJECTED-CANDIDATE " + "\n".join(case.sources) * 50,
        "missing_values": "REJECTED-CANDIDATE",
        "host": case.candidate,
    }[guard]
    history, _, strategy = _setup(case, candidate)
    strategy.overflow_policy = "raise"
    _size(history)
    groups = consolidatable_record_groups(history)
    sources = record_bodies(history, groups)
    assert sources
    if guard == "host":
        for group in groups:
            set_preserved(history[group["end_index"]], preserved=True, reason="host")
    judge = Judge()
    # Source retention may leave the request over budget; the sending policy still owns that.
    with suppress(CompactionBudgetExceeded):
        report = await strategy.measure_record_roles(history, task=case.task, judge=judge)
        assert report.requests == 0
        assert all(row.route == "guard" for row in report.observations)
    assert not judge.calls
    if guard != "host":
        assert isinstance(strategy.user_turns.client, _Summarizer)
        assert strategy.user_turns.client.requests
    sent = _sent_text(history)
    assert all(source in sent for source in sources)
    assert "REJECTED-CANDIDATE" not in sent


@pytest.mark.parametrize("label", ["faithful", "changed"])
async def test_background_merge_is_measured_only_when_foreground_applies_it(label):
    strategy, work, history = await prepared()
    before = _sent(history)
    judge = Judge(label)
    try:
        await work.start(tool_reply())
        await running(work)
        assert _sent(history) == before and not judge.calls
        report = await strategy.measure_record_roles(
            history, task="Keep each lookup's returned values.", judge=judge, options={}
        )
        [row] = report.observations
        assert row.operation == "merge" and row.strategy_outcome == "accepted"
        assert row.decision == ("accept" if label == "faithful" else "refuse")
        assert strategy.records_merged == 1 and report.requests == len(judge.calls) == 1
        replay = await strategy.measure_record_roles(
            history, task="Keep each lookup's returned values.", judge=judge, options={}
        )
        assert replay.requests == 0 and len(judge.calls) == 1
    finally:
        await work.close()


@pytest.mark.parametrize("guard", ["missing_values", "host", "stale"])
async def test_background_guards_keep_sources_even_with_an_accepting_judge(guard):
    model = (
        _Summarizer(merge=lambda body: "REJECTED-CANDIDATE") if guard == "missing_values" else None
    )
    strategy, work, history = await prepared(model)
    judge = Judge()
    try:
        await work.start(tool_reply())
        await running(work)
        if guard == "host":
            set_preserved(history[3], preserved=True, reason="host")
        elif guard == "stale":
            history[3].contents[0].result += " changed"
        before = _sent(history)
        report = await strategy.measure_record_roles(
            history, task="Keep each lookup's returned values.", judge=judge, options={}
        )
        assert strategy.records_merged == 0
        assert _sent(history) == before
        assert report.requests == 0 and not judge.calls
        assert "REJECTED-CANDIDATE" not in _sent_text(history)
    finally:
        await work.close()


@pytest.mark.parametrize("operation", ["summary", "fold"])
async def test_user_operation_rejects_empty_candidate_and_keeps_source_history(operation):
    model = UserSummarizer()
    if operation == "summary":
        strategy = user_strategy(model)
        history = _conversation(8)
    else:
        strategy = _fold_scenario(model, min_band_share=0.05)
        # Large standing summaries make a fold due on the next normal strategy call.
        model.text = "x" * _LARGE_SUMMARY_CHARS
        history = await _three_standing(strategy)
        history += _conversation(1, first_turn=20)
    model.text = ""
    before = _sent(history)
    requests = len(model.requests)
    await strategy(history)
    assert len(model.requests) > requests
    assert _sent(history) == before
