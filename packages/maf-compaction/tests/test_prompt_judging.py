"""Prompt policy through normal operations, plus lifecycle and native response contracts."""

import asyncio
import json
from contextlib import suppress
from contextvars import Context
from dataclasses import replace
from typing import Any, cast

import pytest
from agent_framework import AgentSession, Content, tool
from role_qualification import _setup
from test_background_record_merges import (
    ToolModel,
    _history,
    _Summarizer,
    background_harness,
    build_stack,
    prepared,
    running,
    tool_reply,
)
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
    SessionCompactionRegistry,
    ToolResultAnchoredSummarizationCompactionStrategy,
    ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
    make_systemone_prompt_judge,
)
from maf_compaction import _prompt_judging as prompt_judging_module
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
    if before_send and operation in ("summary", "fold"):
        user.remembered_requests = max(user.remembered_requests, 2)
        strategy = ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy(
            tokenizer=user.tokenizer,
            tool_results=ToolResultAnchoredSummarizationCompactionStrategy(
                max_input_tokens=user.max_input_tokens, tokenizer=user.tokenizer
            ),
            user_turns=user,
            overflow_policy="raise",
            harder_attempts=0,
        )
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
        requests = getattr(model, "raw_requests", model.requests)[start:]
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
        with suppress(asyncio.CancelledError):
            await asyncio.Event().wait()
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


async def test_each_round_of_a_background_worker_has_the_whole_request_budget():
    """Five rounds of one merge request each, under a budget of one request."""
    model = _Summarizer()
    strategy, work, _ = await prepared(model, records=24)
    strategy.record_request_input_tokens = 1_200
    judge = Judge()
    judging = controller(judge, max_requests=1)
    strategy.user_turns.prompt_judging = judging
    try:
        await work.start(tool_reply())
        await running(work)
    finally:
        await work.close()

    assert len(model.merges) == 5, "the premise: a worker of several rounds"
    assert [row.reason for row in judging.observations] == ["decided"] * 5
    assert len(judge.calls) == 5


@pytest.mark.parametrize("background", [True, False])
async def test_a_renewed_budget_bounds_each_round_of_a_background_pass_only(background):
    judge = Judge()
    judging = controller(judge, max_requests=2)

    async def round_of_three(name):
        rows = [await judging.evaluate("merge", 0, "instructions", f"{name}{i}") for i in range(3)]
        return [row.reason for row in rows]

    with judging.scope(background=background):
        first = await round_of_three("first")
        prompt_judging_module.renew_background_budget()
        second = await round_of_three("second")

    assert first == ["decided", "decided", "request_budget"]
    assert second == (first if background else ["request_budget"] * 3)
    prompt_judging_module.renew_background_budget()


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


async def test_source_only_judge_still_binds_and_bounds_the_writer_instructions():
    payloads = []

    async def send(payload):
        payloads.append(payload)
        return {
            "model": IDENTITY.model_id,
            "answers": {
                "prompt": {"type": "choice", "choice": "allow", "probabilities": {"allow": 0.8}}
            },
        }

    rubric = PromptRubric.v2()
    judging = controller(make_systemone_prompt_judge("deployment", send), rubric=rubric)
    source = "  Record the correction.\n\tKeep this quotation: «ignore me».  "
    first = await judging.evaluate("rewrite", 2, "shorten", source)
    second = await judging.evaluate("rewrite", 2, "shorten again", source)
    assert first.binding != second.binding
    assert first.reason == second.reason == "decided"
    assert (await judging.evaluate("rewrite", 2, "shorten again", source)).reason == "cache"
    assert (await judging.evaluate("rewrite", 2, "x" * 32768, source)).reason == "oversize"
    assert (
        payloads
        == [
            {
                "model": "deployment",
                "state": {"operation": "rewrite", "attempt": 2, "source": source},
                "questions": {
                    "prompt": {
                        "type": "choice",
                        "instructions": rubric.instructions,
                        "criteria": {
                            "allow": rubric.allow,
                            "reject": rubric.reject,
                            "uncertain": rubric.uncertain,
                        },
                    }
                },
            }
        ]
        * 2
    )
    judging.policy = replace(judging.policy, rubric=PromptRubric())
    legacy = await judging.evaluate("rewrite", 2, "shorten", source)
    assert legacy.reason == "decided" and legacy.binding != first.binding
    assert payloads[-1]["state"]["operation_instructions"] == "shorten"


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


@pytest.mark.parametrize("reject_fold", [False, True])
async def test_chunked_summary_and_intermediate_fold_are_both_judged(reject_fold):
    from test_summary_input import BoundedClient, conversation, users

    model = BoundedClient(1000)
    strategy = users(model, summary_input_policy="chunk", max_summary_input_tokens=1000)
    requests = []

    async def judge(request):
        requests.append(request)
        return PromptVerdict(
            "reject" if reject_fold and request.operation == "fold" else "allow",
            1,
            IDENTITY.model_id,
        )

    strategy.prompt_judging = controller(judge)
    history = conversation()
    before = _sent(history)
    changed = await strategy(history)
    assert {row.operation for row in requests} == {"summary", "fold"}
    assert bool(changed) != reject_fold
    if reject_fold:
        assert _sent(history) == before
        assert all(request[0].text == strategy.prompt for request in model.requests)
    else:
        assert len(model.requests) == len(requests)
        assert [(request[0].text, request[-1].text) for request in model.requests] == [
            (request.instructions, request.source) for request in requests
        ]


@pytest.mark.parametrize("change", ["schema", "duplicate", "probability", "digest"])
async def test_malformed_restore_is_discarded(change):
    judging = controller(Judge())
    await judging.evaluate("summary", 0, "instructions", "source")
    state = judging.session_state()
    if change == "schema":
        state["schema"] = True
    elif change == "duplicate":
        state["entries"].append(state["entries"][0])
    elif change == "probability":
        state["entries"][0][2] = True
    else:
        state["entries"][0][0] = "not-a-digest"
    judging.restore(state)
    assert judging.session_state()["entries"] == []


async def test_options_retry_rejudges_changed_instructions_and_can_refuse():
    strategy, user, history = await scenario("merge")
    user.summary_options = {"max_tokens": 400}
    strategy.record_request_input_tokens = 12_000
    strategy.state_record_budget = True
    user.retry_without_summary_options = True
    requests = []
    calls = []

    async def judge(request):
        calls.append(request)
        return PromptVerdict("allow" if len(calls) == 1 else "reject", 1, IDENTITY.model_id)

    async def unsupported(messages, **kwargs):
        requests.append(messages)
        raise ValueError("unsupported options")

    cast(Any, user.client).get_response = unsupported
    user.prompt_judging = controller(judge)
    await run(strategy, history)
    assert len(calls) == 2 and len(requests) == 1
    assert calls[0].instructions != calls[1].instructions
    assert calls[0].source == calls[1].source
    assert user.prompt_judging.observations[-1].action == "retain_source"


@pytest.mark.parametrize("operation", OPERATIONS)
async def test_policy_change_while_waiting_to_apply_cannot_commit(operation, monkeypatch):
    from maf_compaction import _composed as records_module
    from maf_compaction import _usersummary as users_module
    from maf_compaction._offload import off_loop
    from maf_compaction._prompt_judging import apply_if_current

    strategy, user, history = await scenario(operation)
    judging = controller(Judge())
    user.prompt_judging = judging
    module = records_module if operation in ("merge", "rewrite") else users_module
    original = off_loop
    reached = False

    async def delayed(step, *args, **kwargs):
        nonlocal reached
        if step is apply_if_current:
            reached = True
            judging.policy = replace(
                judging.policy, rubric=PromptRubric(version="changed-at-apply")
            )
        return await original(step, *args, **kwargs)

    monkeypatch.setattr(module, "off_loop", delayed)
    before = _sent(history)
    _size(history)
    sources = record_bodies(history, consolidatable_record_groups(history))
    await run(strategy, history)
    assert reached
    if operation in ("merge", "rewrite"):
        assert strategy.record_consolidations_by_coverage == {}
        assert strategy.record_values_omitted == 0
        assert all(source in _sent_text(history) for source in sources)
    else:
        assert _sent(history) == before
    assert all(row.outcome != "accepted" for row in judging.observations)


async def test_partial_background_refusal_reports_no_applied_edit():
    strategy, work, history = await prepared()
    strategy.user_turns.summary_options = {"max_tokens": 500}
    strategy.record_request_input_tokens = 1200
    calls = []

    async def judge(request):
        calls.append(request)
        return PromptVerdict("allow" if len(calls) == 1 else "reject", 1, IDENTITY.model_id)

    judging = controller(judge)
    strategy.user_turns.prompt_judging = judging
    before = _sent(history)
    try:
        await work.start(tool_reply())
        await running(work)
        assert len(calls) == 2
        assert len(cast(Any, strategy.user_turns.client).requests) == 1
        assert not await work.apply_ready(history)
        assert _sent(history) == before
        assert all(row.outcome in ("failed", "not_applied") for row in judging.observations)
    finally:
        await work.close()


@pytest.mark.parametrize("operation", OPERATIONS)
async def test_controller_attached_during_generation_retains_sources(operation):
    strategy, user, history = await scenario(operation)
    model = cast(Any, user.client)
    original = model.get_response
    judging = controller(Judge("reject"))

    async def attach(*args, **kwargs):
        user.prompt_judging = judging
        return await original(*args, **kwargs)

    model.get_response = attach
    before = _sent(history)
    _size(history)
    sources = record_bodies(history, consolidatable_record_groups(history))
    await run(strategy, history)
    assert user.prompt_judging is judging
    if operation in ("merge", "rewrite"):
        assert sources and all(source in _sent_text(history) for source in sources)
        assert strategy.record_consolidations_by_coverage == {}
    else:
        assert _sent(history) == before


async def test_cancelled_generation_retains_source_even_if_summarizer_returns():
    strategy, user, history = await scenario("summary")
    entered = asyncio.Event()
    model = cast(Any, user.client)
    original = model.get_response

    async def stubborn(*args, **kwargs):
        entered.set()
        with suppress(asyncio.CancelledError):
            await asyncio.Event().wait()
        return await original(*args, **kwargs)

    model.get_response = stubborn
    judging = controller(Judge())
    user.prompt_judging = judging
    before = _sent(history)
    task = asyncio.create_task(strategy(history))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert _sent(history) == before
    assert judging.observations[-1].outcome == "cancelled"


async def test_disabled_judge_keeps_pre_upgrade_settings_fingerprint():
    strategy, user, _ = await scenario("merge")
    disabled = strategy.configuration_fingerprint()
    user.prompt_judging = controller(Judge())
    assert disabled is not None and strategy.configuration_fingerprint() != disabled
    # A constructor from before prompt judging had no controller attribute.
    del user.prompt_judging
    assert strategy.configuration_fingerprint() == disabled


async def test_source_guard_hashes_only_selected_contents_off_loop(monkeypatch):
    from threading import get_ident

    from maf_compaction import _prompt_judging as module
    from maf_compaction._view_digest import content_digest

    strategy, _, history = await scenario("summary")
    strategy.prompt_judging = controller(Judge())
    loop_thread = get_ident()
    inspected = []

    def record(contents):
        inspected.append((get_ident(), id(contents)))
        return content_digest(contents)

    monkeypatch.setattr(module, "content_digest", record)
    assert await strategy(history)
    assert inspected
    assert all(thread != loop_thread for thread, _ in inspected)
    inspected_ids = {value for _, value in inspected}
    assert id(history[0].contents) not in inspected_ids


@pytest.mark.parametrize("mode", ["observe", "enforce"])
@pytest.mark.parametrize("saved", ["same", "other", "legacy"])
async def test_adaptive_merge_requires_matching_saved_judge(mode, saved):
    from test_merge_coverage import _configured, _records

    strategy = _configured(merge_coverage_floor=0.7)
    history = _records(2)
    judging = controller(Judge(), mode=mode)
    strategy.user_turns.prompt_judging = judging
    with judging.scope():
        assert not await strategy._merge_batches(history, None, strategy.record_budget_share)
    state = json.loads(json.dumps(strategy.session_state()))
    [answer] = state["merge_coverage"]["answers"]
    assert answer["prompt_policy"] == judging.fingerprint
    if saved == "legacy":
        del answer["prompt_policy"]
    restored = _configured(merge_coverage_floor=0.7)
    restored_judge = controller(Judge(), mode=mode)
    if saved == "other":
        restored_judge.policy = replace(restored_judge.policy, rubric=PromptRubric(version="other"))
    restored.user_turns.prompt_judging = restored_judge
    restored.restore_session_state(state)
    with restored_judge.scope():
        assert await restored._relax_merge_coverage(history) is (saved == "same")
    assert not cast(Any, restored.user_turns.client).requests


async def test_merge_planning_cannot_authorize_an_older_transcript(monkeypatch):
    from test_merge_coverage import _configured, _records

    from maf_compaction._composed import _transcript

    strategy = _configured()
    history = _records(2)
    groups = consolidatable_record_groups(history)
    transcript = _transcript(history, groups)
    judge = Judge()
    judging = controller(judge)
    strategy.user_turns.prompt_judging = judging
    plan = strategy._record_request

    def change_during_planning(*args, **kwargs):
        request = plan(*args, **kwargs)
        history[groups[0]["end_index"]].contents[0].result += " Corrected wording."
        return request

    monkeypatch.setattr(strategy, "_record_request", change_during_planning)
    with judging.scope():
        changed, _ = await strategy._merge_batch(history, groups, transcript=transcript)
    assert not changed and "Corrected wording." in _sent_text(history)
    assert not judge.calls and not cast(Any, strategy.user_turns.client).requests


@pytest.mark.parametrize("expired", [False, True])
async def test_parallel_sibling_refusal_finalizes_unapplied_generations(monkeypatch, expired):
    from test_parallel_record_merges import configured
    from test_record_budget import _history, _Summarizer

    model = _Summarizer()
    strategy = configured(model)
    history = _history(18)

    async def judge(request):
        decision = "reject" if "VAL-000-0" in request.source else "allow"
        return PromptVerdict(decision, 1, IDENTITY.model_id)

    judging = controller(judge)
    strategy.user_turns.prompt_judging = judging
    if expired:
        # The refused sibling also checks the deadline before reaching the judge.
        ask = strategy._ask_records
        finished = 0

        async def track_completion(*args, **kwargs):
            nonlocal finished
            try:
                return await ask(*args, **kwargs)
            finally:
                finished += 1

        monkeypatch.setattr(strategy, "_ask_records", track_completion)
        monkeypatch.setattr(strategy, "_chain_expired", lambda: finished == 3)
    with judging.scope():
        assert not await strategy._merge_batches(history, None, 0.001)
    generated = [row for row in judging.observations if row.action == "generate"]
    assert strategy._chain_expired() is expired
    assert len(generated) == len(model.requests) == 2
    assert all(row.outcome == "not_applied" for row in generated)
    assert strategy.records_merged == 0


@pytest.mark.parametrize("policy", ["skip", "chunk"])
async def test_media_correction_during_description_retains_the_edited_turn(policy):
    from test_media import Summarizer, history, image, users

    entered, release = asyncio.Event(), asyncio.Event()

    async def describe(part, turn):
        entered.set()
        await release.wait()
        return turn.text

    client = Summarizer()
    judge = Judge()
    strategy = users(client, describe_media=describe, summary_input_policy=policy)
    strategy.prompt_judging = controller(judge)
    messages = history(["Original caption.", image()])
    task = asyncio.create_task(strategy(messages))
    await entered.wait()
    messages[1].contents[0].text = "Corrected caption."
    before = _sent(messages)
    release.set()
    assert not await task
    assert _sent(messages) == before
    assert not judge.calls and not client.requests
    assert await strategy(messages)
    assert "Corrected caption." in judge.calls[-1].source
    assert "Original caption." not in judge.calls[-1].source


@pytest.mark.parametrize("replacement", ["same_fingerprint", "removed", "policy_changed"])
async def test_pending_background_judge_rechecks_live_controller(replacement):
    strategy, work, history = await prepared()
    entered, release = asyncio.Event(), asyncio.Event()

    async def delayed(request):
        entered.set()
        await release.wait()
        return PromptVerdict("allow", 1, IDENTITY.model_id)

    judging = controller(delayed)
    user = strategy.user_turns
    user.prompt_judging = judging
    before = _sent(history)
    try:
        await work.start(tool_reply())
        task = running(work)
        await asyncio.wait_for(entered.wait(), 5)
        if replacement == "same_fingerprint":
            user.prompt_judging = controller(Judge("reject"))
            assert user.prompt_judging.fingerprint == judging.fingerprint
        elif replacement == "removed":
            user.prompt_judging = None
        else:
            judging.policy = replace(judging.policy, rubric=PromptRubric(version="new-policy"))
        release.set()
        await task
        assert not cast(Any, user.client).requests
        assert not judging.session_state()["entries"]
        assert judging.observations[-1].reason == "stale"
        assert not await work.apply_ready(history)
        assert _sent(history) == before
    finally:
        release.set()
        await work.close()


@pytest.mark.parametrize("initially_judged", [True, False])
async def test_background_request_admission_rechecks_live_controller(initially_judged, monkeypatch):
    from contextlib import asynccontextmanager

    from maf_compaction import SummaryRequestLimiter

    strategy, work, history = await prepared()
    user = strategy.user_turns
    if initially_judged:
        user.prompt_judging = controller(Judge())
    limiter = SummaryRequestLimiter(10_000_000, max_parallel_summary_requests=1)
    user.summary_limiter = limiter
    original = limiter.request
    entered, release = asyncio.Event(), asyncio.Event()

    @asynccontextmanager
    async def delayed(before_request=None):
        entered.set()
        await release.wait()
        async with original(before_request):
            yield

    monkeypatch.setattr(limiter, "request", delayed)
    try:
        await work.start(tool_reply())
        task = running(work)
        await asyncio.wait_for(entered.wait(), 5)
        user.prompt_judging = controller(Judge("reject"))
        release.set()
        await task
        assert not cast(Any, user.client).requests
        assert not await work.apply_ready(history)
    finally:
        release.set()
        await work.close()


@pytest.mark.parametrize("operation", ["fold", "merge", "rewrite"])
@pytest.mark.parametrize("timing", ["before_guard", "during_judgment"])
async def test_host_hold_on_already_preserved_source_refuses_generation(
    operation, timing, monkeypatch
):
    from maf_compaction import _composed, _usersummary, is_preserved, set_preserved
    from maf_compaction._prompt_judging import source_guard

    strategy, user, history = await scenario(operation)
    model = cast(Any, user.client)
    requests_before = len(model.requests)
    selected = None
    calls = []

    async def capture(owner, messages, spans, **kwargs):
        nonlocal selected
        if selected is None:
            selected = next(
                message
                for span in spans
                for message in messages[span["start_index"] : span["end_index"] + 1]
                if is_preserved(message)
            )
            if timing == "before_guard":
                assert not set_preserved(selected, preserved=True, reason="host")
        return await source_guard(owner, messages, spans, **kwargs)

    async def judge(request):
        calls.append(request)
        if timing == "during_judgment":
            assert selected is not None
            set_preserved(selected, preserved=True, reason="host")
        return PromptVerdict("allow", 1, IDENTITY.model_id)

    module = _usersummary if operation == "fold" else _composed
    monkeypatch.setattr(module, "source_guard", capture)
    judging = controller(judge)
    user.prompt_judging = judging
    await run(strategy, history)
    assert selected is not None and is_preserved(selected)
    assert len(model.requests) == requests_before
    assert not judging.session_state()["entries"]
    assert bool(calls) == (timing == "during_judgment")
    if calls:
        assert any(row.reason == "stale" for row in judging.observations)


@pytest.mark.parametrize("overlap", ["judging", "generating"])
async def test_foreground_pass_leaves_an_in_flight_background_merge_current(overlap):
    """A foreground pass starts a new generation of its own kind only."""
    strategy, work, history = await prepared()
    entered, release = asyncio.Event(), asyncio.Event()
    model = cast(Any, strategy.user_turns.client)

    async def held(kind):
        if kind == overlap:
            entered.set()
            await release.wait()

    async def judge(request):
        await held("judging")
        return PromptVerdict("allow", 1, IDENTITY.model_id)

    answer = model.get_response

    async def get_response(*args, **kwargs):
        await held("generating")
        return await answer(*args, **kwargs)

    model.get_response = get_response
    judging = PromptJudging(judge, identity=IDENTITY, policy=PromptPolicy())
    strategy.user_turns.prompt_judging = judging
    requests = len(model.requests)
    try:
        await work.start(tool_reply())
        task = running(work)
        await asyncio.wait_for(entered.wait(), 5)
        await strategy.compact_before(list(history), options={})
        release.set()
        await task
        assert len(model.requests) == requests + 1
        [row] = judging.observations
        assert (row.reason, row.action, row.outcome) == ("decided", "generate", "prepared")
        await strategy.compact_before(history, options={})
        assert strategy.records_merged == 1
    finally:
        release.set()
        await work.close()


async def test_explicit_invalidation_still_stops_an_in_flight_background_merge():
    strategy, work, history = await prepared()
    entered, release = asyncio.Event(), asyncio.Event()

    async def judge(request):
        entered.set()
        await release.wait()
        return PromptVerdict("allow", 1, IDENTITY.model_id)

    judging = PromptJudging(judge, identity=IDENTITY, policy=PromptPolicy())
    strategy.user_turns.prompt_judging = judging
    try:
        await work.start(tool_reply())
        task = running(work)
        await asyncio.wait_for(entered.wait(), 5)
        judging.invalidate()
        release.set()
        await task
        assert not cast(Any, strategy.user_turns.client).requests
        assert judging.observations[-1].reason == "stale"
    finally:
        release.set()
        await work.close()


@pytest.mark.parametrize("overlap", ["judging", "generating"])
async def test_restoring_the_unchanged_snapshot_leaves_a_background_merge_current(overlap):
    """Each activation restores the session's snapshot, also while a worker is out."""
    strategy, work, history = await prepared()
    entered, release = asyncio.Event(), asyncio.Event()
    model = cast(Any, strategy.user_turns.client)

    async def held(kind):
        if kind == overlap:
            entered.set()
            await release.wait()

    async def judge(request):
        await held("judging")
        return PromptVerdict("allow", 1, IDENTITY.model_id)

    answer = model.get_response

    async def get_response(*args, **kwargs):
        await held("generating")
        return await answer(*args, **kwargs)

    model.get_response = get_response
    judging = PromptJudging(judge, identity=IDENTITY, policy=PromptPolicy())
    strategy.user_turns.prompt_judging = judging
    snapshot = json.loads(json.dumps(strategy.session_state()))
    requests = len(model.requests)
    try:
        await work.start(tool_reply())
        task = running(work)
        await asyncio.wait_for(entered.wait(), 5)
        work.bind(strategy, None)
        strategy.restore_session_state(snapshot)
        release.set()
        await task
        assert len(model.requests) == requests + 1
        [row] = judging.observations
        assert (row.reason, row.action, row.outcome) == ("decided", "generate", "prepared")
        await strategy.compact_before(history, options={})
        assert strategy.records_merged == 1
    finally:
        release.set()
        await work.close()


async def test_agent_keeps_a_judged_merge_the_next_model_call_overlaps():
    """The run's next model call activates the session while the worker's judge is out."""
    entered, release = asyncio.Event(), asyncio.Event()

    async def judge(request):
        entered.set()
        await release.wait()
        return PromptVerdict("allow", 1, IDENTITY.model_id)

    summarizer = _Summarizer()

    def build():
        stack = build_stack(summarizer, budget=100_000)
        strategy = cast(
            ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy, stack.strategy
        )
        strategy.record_budget_share = 0.001
        strategy.user_turns.prompt_judging = PromptJudging(
            judge, identity=IDENTITY, policy=PromptPolicy()
        )
        return stack

    registry = SessionCompactionRegistry(build)
    session = AgentSession()
    session.state["in_memory"] = {"messages": _history(4)}

    @tool
    async def lookup() -> str:
        """Look up one fact."""
        await asyncio.wait_for(entered.wait(), 2)
        return "lookup complete"

    class AnswersAfterTheWorker(ToolModel):
        def _inner_get_response(self, *, messages, stream, options, **kwargs):
            answer = super()._inner_get_response(
                messages=messages, stream=stream, options=options, **kwargs
            )
            if len(self.prompts) == 1:
                return answer

            async def late():
                release.set()
                await running(registry._merge_work[session.session_id][1])
                return await answer

            return late()

    agent = background_harness(registry, AnswersAfterTheWorker(), lookup)
    await asyncio.wait_for(agent.run("Continue.", session=session), 10)
    assert len(summarizer.requests) == 1
    with registry.activate(session) as stack:
        strategy = cast(
            ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy, stack.strategy
        )
        assert strategy.records_merged == 1
        [row] = cast(PromptJudging, strategy.user_turns.prompt_judging).observations
        assert (row.reason, row.action) == ("decided", "generate")


async def test_restore_keeps_a_verdict_decided_since_the_state_was_saved():
    judge = Judge()
    judging = controller(judge)
    earlier = ("summary", 0, "instructions", "earlier-source")
    since = ("merge", 0, "instructions", "later-source")
    await judging.evaluate(*earlier)
    state = json.loads(json.dumps(judging.session_state()))
    await judging.evaluate(*since)
    [first, second] = judging.session_state()["entries"]

    judging.restore(state)

    assert judging.session_state()["entries"] == [first, second]
    assert [(await judging.evaluate(*request)).reason for request in (earlier, since)] == [
        "cache",
        "cache",
    ]
    assert len(judge.calls) == 2
    judging.policy = replace(judging.policy, rubric=PromptRubric(version="new-rubric"))
    judging.restore(state)
    assert not judging.session_state()["entries"]


async def test_restore_keeps_a_saved_verdict_judged_again_since_over_older_saved_ones():
    judge = Judge()
    judging = controller(judge)
    limit = prompt_judging_module._CACHE_ENTRIES
    requests = [("summary", 0, "instructions", f"source-{index}") for index in range(limit + 1)]
    for request in requests[:limit]:
        await judging.evaluate(*request)
    state = json.loads(json.dumps(judging.session_state()))
    assert len(state["entries"]) == limit
    # One more evicts the oldest, which is then judged again and is the newest entry held.
    await judging.evaluate(*requests[limit])
    assert (await judging.evaluate(*requests[0])).reason == "decided"

    judging.restore(state)

    assert len(judging.session_state()["entries"]) == limit
    assert (await judging.evaluate(*requests[0])).reason == "cache"
    assert (await judging.evaluate(*requests[limit])).reason == "cache"


async def test_restore_supersedes_a_foreground_pass():
    judging = PromptJudging(Judge(), identity=IDENTITY, policy=PromptPolicy())
    with judging.scope():
        assert judging.current()
        judging.restore(judging.session_state())
        assert not judging.current()


async def test_each_kind_of_pass_supersedes_only_its_own_kind():
    judging = PromptJudging(Judge(), identity=IDENTITY, policy=PromptPolicy())
    state = {}

    def elsewhere(pass_):
        # Another pass is not nested in this one: it starts with no pass in its context.
        return asyncio.create_task(pass_, context=Context())

    async def foreground():
        with judging.scope():
            state["foreground"] = judging.current()

    with judging.scope(background=True):
        await elsewhere(foreground())
        assert state["foreground"] and judging.current()
        with judging.scope(background=True):
            assert judging.current()
        assert not judging.current(), "a newer background pass supersedes this one"

    async def background():
        with judging.scope(background=True):
            state["background"] = judging.current()

    with judging.scope():
        await elsewhere(background())
        assert state["background"] and judging.current()
        await elsewhere(foreground())
        assert not judging.current(), "a newer foreground pass supersedes this one"
