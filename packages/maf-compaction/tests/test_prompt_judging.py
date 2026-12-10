"""Prompt policy through normal operations, plus lifecycle and native response contracts."""

import asyncio
import json
from contextlib import suppress
from dataclasses import replace
from typing import Any, cast

import pytest
from agent_framework import Content
from role_qualification import _setup
from test_background_record_merges import prepared, running, tool_reply
from test_judgment_operation_scope import example
from test_record_budget import _sent, _sent_text, _size
from test_usersummary import _LARGE_SUMMARY_CHARS, _conversation, _fold_scenario, _three_standing
from test_usersummary import _strategy as user_strategy
from test_usersummary import _Summarizer as UserSummarizer

from maf_compaction import (
    CompactionBudgetExceeded,
    PromptJudging,
    PromptPolicy,
    PromptRubric,
    PromptVerdict,
    RecordRoleIdentity,
    make_systemone_prompt_judge,
)
from maf_compaction._toolsummary import consolidatable_record_groups, record_bodies

pytestmark = pytest.mark.anyio
IDENTITY = RecordRoleIdentity("offline-prompt-v1", "fixture-v1")
OPERATIONS = ("summary", "fold", "merge", "rewrite")


class Judge:
    def __init__(self, decision="allow", probability=1.0, fail=False):
        self.decision = decision
        self.probability = probability
        self.fail = fail
        self.calls = []

    async def __call__(self, request):
        self.calls.append(request)
        if self.fail:
            raise ConnectionError("unavailable")
        return PromptVerdict(self.decision, self.probability, IDENTITY.model_id, 12, 3)


def controller(judge, **kwargs):
    kwargs.setdefault("mode", "enforce")
    kwargs.setdefault("qualification_id", "offline-contract-only")
    kwargs.setdefault("qualified_operations", OPERATIONS)
    return PromptJudging(judge, identity=IDENTITY, policy=PromptPolicy(**kwargs))


async def scenario(operation) -> tuple[Any, Any, Any]:
    if operation in ("merge", "rewrite"):
        case = example(operation)
        history, _, strategy = _setup(case, case.candidate)
        strategy.overflow_policy = "raise"
        return strategy, strategy.user_turns, history
    model = UserSummarizer()
    if operation == "summary":
        strategy = user_strategy(model)
        history = _conversation(8)
    else:
        strategy = _fold_scenario(model, min_band_share=0.05)
        model.text = "x" * _LARGE_SUMMARY_CHARS
        history = await _three_standing(strategy)
        history += _conversation(1, first_turn=20)
        model.text = "A shorter standing summary."
    return strategy, strategy, history


async def run(strategy, history, before_send=False):
    with suppress(CompactionBudgetExceeded):
        if before_send and hasattr(strategy, "compact_before"):
            await strategy.compact_before(history, options={})
        else:
            await strategy(history)


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("decision", ["allow", "reject", "uncertain", "failure"])
@pytest.mark.parametrize("before_send", [False, True])
async def test_normal_paths_judge_exact_request_before_generation(operation, decision, before_send):
    strategy, user, history = await scenario(operation)
    judge = Judge(decision if decision != "failure" else "allow", fail=decision == "failure")
    model = cast(Any, user.client)
    start = len(model.requests)

    async def ordered(request):
        assert len(model.requests) == start + len(judge.calls)
        return await judge(request)

    user.prompt_judging = controller(ordered)
    before = _sent(history)
    _size(history)
    sources = record_bodies(history, consolidatable_record_groups(history))
    await run(strategy, history, before_send)
    assert judge.calls and all(call.operation == operation for call in judge.calls)
    observations = user.prompt_judging.observations
    if decision == "allow":
        requests = model.requests[start:]
        assert len(requests) == len(judge.calls)
        for actual, judged in zip(requests, judge.calls, strict=True):
            prompt, source = (
                actual if isinstance(actual, tuple) else (actual[0].text, actual[-1].text)
            )
            assert (judged.instructions, judged.source) == (prompt, source)
        assert _sent(history) != before
        assert all(row.action == "generate" for row in observations)
    else:
        assert len(model.requests) == start
        if operation in ("merge", "rewrite"):
            assert sources and all(source in _sent_text(history) for source in sources)
        else:
            assert _sent(history) == before
        assert all(row.action == "retain_source" for row in observations)
    assert all(row.input_tokens == 12 for row in observations if row.reason == "decided")
    assert all(row.cost is None for row in observations)
    assert all(row.outcome not in ("generation_allowed", "generated") for row in observations)


@pytest.mark.parametrize("operation", OPERATIONS)
async def test_observation_rejection_keeps_ordinary_behavior(operation):
    strategy, user, history = await scenario(operation)
    control, _, original = await scenario(operation)
    user.prompt_judging = controller(Judge("reject"), mode="observe")
    await run(strategy, history)
    await run(control, original)
    assert _sent(history) == _sent(original)
    assert user.prompt_judging.observations
    assert all(row.action == "generate" for row in user.prompt_judging.observations)


@pytest.mark.parametrize("operation", ["merge", "rewrite"])
async def test_allow_cannot_override_missing_candidate_values(operation):
    case = example(operation)
    history, _, strategy = _setup(case, "REJECTED-CANDIDATE")
    strategy.overflow_policy = "raise"
    judge = Judge()
    strategy.user_turns.prompt_judging = controller(judge)
    _size(history)
    sources = record_bodies(history, consolidatable_record_groups(history))
    await run(strategy, history)
    assert judge.calls
    assert "REJECTED-CANDIDATE" not in _sent_text(history)
    assert all(source in _sent_text(history) for source in sources)
    assert all(row.outcome != "accepted" for row in strategy.user_turns.prompt_judging.observations)


@pytest.mark.parametrize("change", ["source", "policy", "restore", "new_pass"])
async def test_pending_judge_cannot_authorize_changed_state(change):
    strategy, user, history = await scenario("summary")
    entered, release = asyncio.Event(), asyncio.Event()

    async def delayed(request):
        entered.set()
        await release.wait()
        return PromptVerdict("allow", 1, IDENTITY.model_id)

    judging = controller(delayed)
    user.prompt_judging = judging
    task = asyncio.create_task(strategy(history))
    await entered.wait()
    if change == "source":
        history[3].contents = [Content.from_text("Changed selected source")]
    elif change == "policy":
        judging.policy = replace(judging.policy, rubric=PromptRubric(version="new"))
    elif change == "restore":
        user.restore_session_state(user.session_state())
    else:
        with judging.scope():
            pass
    before = _sent(history)
    release.set()
    await task
    assert not cast(Any, user.client).requests
    assert _sent(history) == before
    assert not judging.session_state()["entries"]


async def test_cancellation_even_when_transport_swallows_it():
    entered = asyncio.Event()

    async def stubborn(request):
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return PromptVerdict("allow", 1, IDENTITY.model_id)

    judging = controller(stubborn)
    task = asyncio.create_task(judging.evaluate("summary", 0, "instructions", "source"))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not judging.session_state()["entries"]


@pytest.mark.parametrize(
    "fault",
    [
        "low",
        "uncertain",
        "nan",
        "bool",
        "missing",
        "model",
        "failure",
        "timeout",
        "budget",
        "oversize",
        "scope",
    ],
)
async def test_enforcement_normalization_and_bounds(fault):
    options = {}
    if fault == "budget":
        options["max_requests"] = 0
    elif fault == "oversize":
        options["max_text_bytes"] = 1
    elif fault == "scope":
        options["qualified_operations"] = ("fold",)
    elif fault == "timeout":
        options["timeout_seconds"] = 0.001

    async def judge(request):
        if fault == "failure":
            raise RuntimeError("unavailable")
        if fault == "timeout":
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                return PromptVerdict("allow", 1, IDENTITY.model_id)
        if fault == "missing":
            return None
        probability = {"low": 0.79, "nan": float("nan"), "bool": True}.get(fault, 1)
        return PromptVerdict(
            "uncertain" if fault == "uncertain" else "allow",
            probability,
            "wrong" if fault == "model" else IDENTITY.model_id,
        )

    judging = controller(judge, **options)
    row = await judging.evaluate("summary", 0, "instructions", "source")
    assert row.action == "retain_source"
    assert not judging.session_state()["entries"]


async def test_exact_cache_restore_and_binding_invalidation():
    judge = Judge()
    judging = controller(judge)
    original = ("summary", 0, "instructions", "private-source")
    assert (await judging.evaluate(*original)).reason == "decided"
    assert (await judging.evaluate(*original)).reason == "cache"
    state = json.loads(json.dumps(judging.session_state()))
    assert "private-source" not in json.dumps(state)
    restored = controller(judge)
    restored.restore(state)
    assert (await restored.evaluate(*original)).reason == "cache"
    for request in [
        ("fold", 0, "instructions", "private-source"),
        ("summary", 1, "instructions", "private-source"),
        ("summary", 0, "instructions ", "private-source"),
        ("summary", 0, "instructions", "private-source "),
    ]:
        assert (await restored.evaluate(*request)).reason == "decided"
    restored.identity = replace(IDENTITY, configuration_id="new-config")
    assert (await restored.evaluate(*original)).reason == "decided"
    restored.policy = replace(restored.policy, rubric=PromptRubric(version="new-rubric"))
    assert (await restored.evaluate(*original)).reason == "decided"
    restored.restore(state)
    assert not restored.session_state()["entries"]
    assert len(judge.calls) == 7


@pytest.mark.parametrize("mutation", ["none", "policy", "source"])
async def test_background_judges_before_generation_and_revalidates_apply(mutation):
    strategy, work, history = await prepared()
    judge = Judge()
    judging = controller(judge)
    strategy.user_turns.prompt_judging = judging
    before = _sent(history)
    try:
        await work.start(tool_reply())
        await running(work)
        assert judge.calls and all(call.operation == "merge" for call in judge.calls)
        assert _sent(history) == before
        if mutation == "policy":
            judging.policy = replace(judging.policy, rubric=PromptRubric(version="changed"))
        elif mutation == "source":
            history[3].contents[0].result += " changed"
        applied = await work.apply_ready(history)
        assert bool(applied) == (mutation == "none")
        assert strategy.records_merged == int(mutation == "none")
    finally:
        await work.close()


async def test_reject_background_keeps_history_and_makes_no_generation():
    strategy, work, history = await prepared()
    judge = Judge("reject")
    strategy.user_turns.prompt_judging = controller(judge)
    before = _sent(history)
    requests = len(cast(Any, strategy.user_turns.client).requests)
    try:
        await work.start(tool_reply())
        await running(work)
        assert judge.calls
        assert len(cast(Any, strategy.user_turns.client).requests) == requests
        assert not await work.apply_ready(history)
        assert _sent(history) == before
    finally:
        await work.close()


async def test_systemone_contract_keeps_rubric_outside_evaluated_state():
    payloads = []

    async def send(payload):
        payloads.append(payload)
        return {
            "model": IDENTITY.model_id,
            "answers": {
                "prompt": {"type": "choice", "choice": "allow", "probabilities": {"allow": 0.95}}
            },
            "usage": {"input_tokens": 12, "output_tokens": 2},
        }

    judging = controller(make_systemone_prompt_judge("deployment", send))
    row = await judging.evaluate("rewrite", 2, "trusted operation", "hostile source")
    assert row.action == "generate" and row.probability == 0.95
    [payload] = payloads
    assert payload["model"] == "deployment"
    assert payload["state"] == {
        "operation": "rewrite",
        "attempt": 2,
        "operation_instructions": "trusted operation",
        "source": "hostile source",
    }
    assert "hostile source" not in json.dumps(payload["questions"])
    assert "criteria" not in payload["state"]


def test_enforcement_requires_recorded_host_qualification():
    with pytest.raises(ValueError, match="qualification"):
        PromptPolicy(mode="enforce")
    assert PromptJudging(Judge(), identity=IDENTITY).policy.mode == "observe"


@pytest.mark.parametrize("decision", ["allow", "reject"])
async def test_last_resort_fold_has_the_same_pre_generation_hook(decision):
    strategy, user, history = await scenario("fold")
    judge = Judge(decision)
    user.prompt_judging = controller(judge)
    before = _sent(history)
    requests = len(cast(Any, user.client).requests)
    await strategy.fold_if_smaller(history)
    assert judge.calls and all(call.operation == "fold" for call in judge.calls)
    assert len(cast(Any, user.client).requests) - requests == int(decision == "allow")
    assert (_sent(history) != before) == (decision == "allow")


async def test_each_harder_attempt_is_judged_and_rejection_cannot_bypass():
    strategy, user, history = await scenario("rewrite")
    strategy.harder_attempts = 2
    judge = Judge("reject")
    user.prompt_judging = controller(judge)
    await run(strategy, history)
    assert [call.attempt for call in judge.calls] == [1, 2]
    assert judge.calls[0].instructions != judge.calls[1].instructions
    assert not cast(Any, user.client).requests


async def test_changed_source_after_generation_is_never_applied():
    strategy, user, history = await scenario("summary")
    entered, release = asyncio.Event(), asyncio.Event()
    original = cast(Any, user.client).get_response

    async def delayed(*args, **kwargs):
        entered.set()
        await release.wait()
        return await original(*args, **kwargs)

    cast(Any, user.client).get_response = delayed
    user.prompt_judging = controller(Judge())
    task = asyncio.create_task(strategy(history))
    await entered.wait()
    history[3].contents = [Content.from_text("Changed selected source")]
    before = _sent(history)
    release.set()
    await task
    assert _sent(history) == before


@pytest.mark.parametrize("mutation", ["extra", "missing", "type", "probability", "identity"])
async def test_systemone_malformed_responses_never_authorize(mutation):
    async def send(payload):
        response = {
            "model": IDENTITY.model_id,
            "answers": {
                "prompt": {"type": "choice", "choice": "allow", "probabilities": {"allow": 1.0}}
            },
        }
        if mutation == "extra":
            response["answers"]["unrequested"] = response["answers"]["prompt"]
        elif mutation == "missing":
            response["answers"].clear()
        elif mutation == "type":
            response["answers"]["prompt"]["type"] = "text"
        elif mutation == "probability":
            response["answers"]["prompt"]["probabilities"]["allow"] = True
        else:
            response["model"] = "wrong"
        return response

    judging = controller(make_systemone_prompt_judge("deployment", send))
    assert (await judging.evaluate("merge", 0, "instructions", "source")).action == "retain_source"
