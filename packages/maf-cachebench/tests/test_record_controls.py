"""Record reduction controls and background work through the benchmark lifecycle."""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import replace
from inspect import signature
from typing import Any, cast

import maf_compaction
import pytest
from agent_framework import Agent, CharacterEstimatorTokenizer, ChatResponse, Message
from test_compaction_features import Model, Summarizer, binding_factory

from maf_cachebench import (
    CompactionOptions,
    MeteredClient,
    ProviderRuntime,
    StrategyOptions,
    UsageRecorder,
    build_live_scenario,
    build_strategy,
    run_live,
)
from maf_cachebench._configuration import compaction_options, validate_session_support
from maf_cachebench._lifecycle import SessionExperiment
from maf_cachebench._live_cli import _strategy_options, _strategy_settings, build_parser
from maf_cachebench._merge_evidence import MergeEvidence
from maf_cachebench._merge_workload import PRESSURE_REQUEST
from maf_cachebench._records import SCHEMA_VERSION, _settings_from_dict

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.parametrize("share,seconds", [("0.2", "4.5"), ("none", "none")])
def test_record_controls_reach_cli_strategy_and_saved_identity(share, seconds):
    args = build_parser().parse_args(
        [
            "azure",
            "--record-budget-share",
            share,
            "--pending-record-share",
            share,
            "--chain-seconds",
            seconds,
            "--record-merge-split-depth",
            "3",
            "--rewrite-gain-fraction",
            "0.25",
            "--background-record-merges",
            "--view-mode",
            "persisted",
            "--record-merge-max-records",
            "3",
            "--record-request-input-tokens",
            "2048",
            "--tool-delay-seconds",
            "0.25",
        ]
    )
    controls = compaction_options(args)
    options = _strategy_options(
        args, CharacterEstimatorTokenizer(), summarizer=cast(Any, Summarizer())
    )
    strategy = build_strategy("tool_and_user_summary_anchored", options)
    assert isinstance(
        strategy, maf_compaction.ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
    )
    assert strategy.record_budget_share == (None if share == "none" else 0.2)
    assert strategy.chain_seconds == (None if seconds == "none" else 4.5)
    assert strategy.record_merge_split_depth == 3
    assert strategy.record_merge_max_records == 3
    assert strategy.record_request_input_tokens == 2048
    assert strategy.rewrite_gain_fraction == 0.25
    settings = _strategy_settings(args, options, summarizer=None)
    assert _settings_from_dict(settings.to_dict()) == settings
    assert settings.compaction == controls
    assert controls.pending_record_share == (None if share == "none" else 0.2)
    assert controls.tool_delay_seconds == 0.25
    for name, value in {
        "record_budget_share": 0.3,
        "pending_record_share": 0.4,
        "chain_seconds": 6.0,
        "record_merge_split_depth": 0,
        "rewrite_gain_fraction": 0.0,
        "background_record_merges": False,
        "view_mode": "carried",
        "record_merge_max_records": None,
        "record_request_input_tokens": None,
        "record_merge_diagnostics": True,
        "qualify_record_merges": True,
        "tool_delay_seconds": 0.0,
    }.items():
        assert (
            settings.to_dict()
            != replace(settings, compaction=replace(controls, **{name: value})).to_dict()
        )


async def test_reject_inactive_composed_reread_limit_before_provider_setup():
    from maf_cachebench._live_cli import run_live_comparison

    args = build_parser().parse_args(
        [
            "azure",
            "--strategies",
            "none,tool_and_user_summary_anchored",
            "--resource-max-reread-ratio",
            "1",
        ]
    )
    with pytest.raises(SystemExit, match="reread limit"):
        await run_live_comparison(args)


def test_worker_and_retention_controls_reach_strategy_and_record():
    args = build_parser().parse_args(
        [
            "azure",
            "--keep-record-ask",
            "--view-mode",
            "persisted",
            "--no-stored-view-covers-run",
            "--result-token-cache-bytes",
            "0",
            "--no-summarizer-records",
            "--record-write-seconds",
            "3",
            "--worker-record-write-seconds",
            "15",
            "--background-record-merges",
            "--merge-cache-seconds",
            "60",
            "--merges-across-reasoning",
            "--defer-stored-chain",
            "--refetchable-tools",
            "lookup_b, lookup_a,lookup_b",
            "--repeated-result-tools",
            "search",
            "--repeated-result-min-chars",
            "300",
            "--resource-max-reread-ratio",
            "0",
            "--drop-records-over-budget",
            "--no-state-record-budget",
        ]
    )
    options = _strategy_options(
        args, CharacterEstimatorTokenizer(), summarizer=cast(Any, Summarizer())
    )
    settings = _strategy_settings(args, options, summarizer=None)
    assert _settings_from_dict(settings.to_dict()) == settings
    controls = options.compaction
    assert controls.refetchable_tools == "lookup_a,lookup_b"
    assert controls.result_token_cache_bytes == 0
    assert (
        controls.keep_record_ask
        and controls.defer_stored_chain
        and not controls.stored_view_covers_run
    )
    strategy = build_strategy("tool_and_user_summary_anchored", options)
    assert isinstance(
        strategy, maf_compaction.ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
    )
    assert strategy.tool_results.refetchable_tools == {"lookup_a", "lookup_b"}
    assert strategy.record_write_seconds == 3 and strategy.worker_record_write_seconds == 15
    assert strategy.merge_cache_seconds == 60 and strategy.merges_across_reasoning
    assert strategy.drop_records_over_budget and not strategy.summarizer_records
    assert not strategy.state_record_budget


@pytest.mark.parametrize(
    "kwargs",
    [
        {"refetchable_tools": "one,,two"},
        {"repeated_result_tools": maf_compaction.RECALL_TOOL_NAME},
        {"merge_cache_seconds": 30},
        {"merges_across_reasoning": True},
        {"defer_stored_chain": True},
        {"stored_view_covers_run": False},
    ],
)
def test_reject_inapplicable_options(kwargs):
    with pytest.raises(ValueError):
        CompactionOptions(**kwargs)


@pytest.mark.parametrize("deadline", ["none", "12.5", "chain_seconds"])
def test_worker_deadline_and_overflow_controls(deadline):
    args = build_parser().parse_args(
        [
            "azure",
            "--background-record-merges",
            "--background-chain-seconds",
            deadline,
            "--skip-record-work-that-cannot-fit",
            "--over-budget-target-fraction",
            "0.85",
            "--summary-tokens-per-minute",
            "10000000",
            "--max-parallel-summary-requests",
            "2",
            "--summary-options-json",
            '{"max_tokens": 400}',
        ]
    )
    options = _strategy_options(
        args, CharacterEstimatorTokenizer(), summarizer=cast(Any, Summarizer())
    )
    settings = _strategy_settings(args, options, summarizer=None)
    assert _settings_from_dict(settings.to_dict()) == settings
    recorded = settings.to_dict()["compaction"]
    assert recorded["summary_tokens_per_minute"] == 10_000_000
    assert recorded["max_parallel_summary_requests"] == 2
    assert options.summary_limiter is not None
    if not hasattr(maf_compaction, "SameAs"):
        with pytest.raises(ValueError, match="0.44"):
            build_strategy("tool_and_user_summary_anchored", options)
        return
    strategy = build_strategy("tool_and_user_summary_anchored", options)
    assert isinstance(
        strategy, maf_compaction.ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
    )
    assert (
        strategy.skip_record_work_that_cannot_fit and strategy.over_budget_target_fraction == 0.85
    )
    expected = {"none": None, "chain_seconds": maf_compaction.SameAs.CHAIN_SECONDS, "12.5": 12.5}
    assert strategy.background_chain_seconds == expected[deadline]
    assert strategy.user_turns.summary_limiter is options.summary_limiter
    assert options.summary_limiter.concurrency_limit == 2


def test_older_record_controls_remain_absent_on_roundtrip():
    args = build_parser().parse_args(["azure"])
    options = _strategy_options(args, CharacterEstimatorTokenizer(), summarizer=None)
    data = _strategy_settings(args, options, summarizer=None).to_dict()
    for name in (
        "pending_record_share",
        "record_budget_share",
        "chain_seconds",
        "record_merge_split_depth",
        "rewrite_gain_fraction",
        "background_record_merges",
        "view_mode",
        "record_merge_max_records",
        "record_request_input_tokens",
        "record_merge_diagnostics",
        "qualify_record_merges",
        "tool_delay_seconds",
        "resource_tools",
        "keep_record_ask",
        "stored_view_covers_run",
        "result_token_cache_bytes",
        "summarizer_records",
        "record_write_seconds",
        "worker_record_write_seconds",
        "merge_cache_seconds",
        "merges_across_reasoning",
        "defer_stored_chain",
        "refetchable_tools",
        "repeated_result_tools",
        "repeated_result_min_chars",
        "resource_max_reread_ratio",
        "drop_records_over_budget",
        "state_record_budget",
        "background_chain_seconds",
        "skip_record_work_that_cannot_fit",
        "over_budget_target_fraction",
        "summary_tokens_per_minute",
        "max_parallel_summary_requests",
    ):
        del data["compaction"][name]
    restored = _settings_from_dict(data)
    assert restored.to_dict() == data
    assert "rewrite_gain_fraction" in restored.unrecorded_compaction_fields
    assert "qualify_record_merges" in restored.unrecorded_compaction_fields
    assert hash(restored) == hash(_settings_from_dict(data))
    assert "view_mode" in restored.unrecorded_compaction_fields
    assert "pending_record_share" in restored.unrecorded_compaction_fields
    assert "resource_tools" in restored.unrecorded_compaction_fields
    assert SCHEMA_VERSION == 33


def test_a_record_of_the_retired_saved_view_mode_still_loads_but_cannot_run():
    args = build_parser().parse_args(["azure"])
    options = _strategy_options(args, CharacterEstimatorTokenizer(), summarizer=None)
    data = _strategy_settings(args, options, summarizer=None).to_dict()
    data["compaction"]["view_mode"] = "saved"
    restored = _settings_from_dict(data)
    assert restored.to_dict() == data
    assert restored.compaction is not None
    assert restored.compaction.view_mode == "saved"
    with pytest.raises(ValueError, match="older records"):
        validate_session_support(restored.compaction, has_recall=False)
    with pytest.raises(SystemExit):
        build_parser().parse_args(["azure", "--view-mode", "saved"])


def test_worker_acceptance_does_not_qualify_and_observed_fingerprints_stay_private():
    evidence = MergeEvidence()
    replacement = Message(
        "assistant",
        ["qualified synthetic record"],
        additional_properties={"maf_compaction_record_lineage": "fixture-lineage"},
    )
    identifier = maf_compaction.record_merge_identity(replacement)
    assert identifier is not None
    data = {
        "tracked_values": 3,
        "kept_tracked_values": 3,
        "replacement": identifier,
        "batch": "prepared-fixture",
    }
    evidence.observe("background", "answer_accepted", data)
    evidence.sent([replacement])
    assert "apply.value_preserving_merge_sent" not in evidence.counts
    evidence.observe("apply", "answer_accepted", {**data, "kept_tracked_values": 2})
    evidence.sent([replacement])
    assert "apply.value_preserving_merge_sent" not in evidence.counts
    evidence.observe("apply", "answer_accepted", data)
    evidence.sent([Message("assistant", [replacement.text])])
    assert "apply.value_preserving_merge_sent" not in evidence.counts
    evidence.sent([replacement])
    evidence.sent([replacement])
    assert evidence.counts["apply.value_preserving_merge_sent"] == 1
    assert evidence.counts["apply.checkpoint_merge_sent"] == 0
    serialized = json.dumps(evidence.snapshot())
    assert identifier not in serialized
    assert "prepared-fixture" not in serialized
    assert replacement.text not in serialized


@pytest.mark.parametrize(
    "lookup,prepared_batch,checkpoint_turn,qualifies",
    [
        (True, "same", True, True),
        (False, "same", True, False),
        (True, "other", True, False),
        (True, "same", False, False),
    ],
)
def test_checkpoint_requires_overlap_from_the_applied_batch(
    lookup, prepared_batch, checkpoint_turn, qualifies
):
    evidence = MergeEvidence()
    replacement = Message(
        "assistant",
        ["replacement"],
        additional_properties={"maf_compaction_record_lineage": "fixture-lineage"},
    )
    identity = maf_compaction.record_merge_identity(replacement)
    assert identity is not None
    evidence.active_lookups = 1
    evidence.active_checkpoint_lookups = int(lookup)
    evidence.observe("background", "answer_prepared", {"batch": prepared_batch})
    evidence.active_lookups = 0
    evidence.checkpoint_turn = checkpoint_turn
    evidence.observe(
        "apply",
        "answer_accepted",
        {
            "batch": "same",
            "replacement": identity,
            "tracked_values": 1,
            "kept_tracked_values": 1,
        },
    )
    evidence.sent([replacement])
    assert evidence.counts["apply.checkpoint_merge_sent"] == int(qualifies)


def test_record_controls_preserve_the_positional_lookup_delay():
    parameters = list(signature(CompactionOptions).parameters.values())
    defaults = [parameter.default for parameter in parameters[:23]]
    controls = cast("Any", CompactionOptions)(*defaults, 30.0, "restart")
    assert controls.tool_delay_seconds == 30.0
    assert controls.session_mode == "restart"
    assert not controls.record_merge_diagnostics and not controls.qualify_record_merges


def test_qualification_refuses_to_retry_without_configured_summarizer_options():
    args = build_parser().parse_args(
        ["azure", "--qualify-record-merges", "--retry-without-summary-options"]
    )
    with pytest.raises(ValueError, match="requires fixed summarizer options"):
        compaction_options(args)


def test_merge_survey_sample_is_bounded_but_counts_include_every_pass():
    evidence = MergeEvidence()
    for index in range(100):
        evidence.observe("background", "survey", {"pressure": 1, "eligible": 0, "records": index})
    summary = evidence.snapshot()
    counts = cast(dict[str, int], summary["counts"])
    by_status = cast(dict[str, list[dict[str, int | str]]], summary["surveys"])
    assert counts["background.too_few_eligible"] == 100
    surveys = by_status["background.too_few_eligible"]
    assert len(surveys) == 16
    assert surveys[-1]["records"] == 99


async def test_qualification_checkpoint_adds_pressure_once():
    options = StrategyOptions(
        tokenizer=CharacterEstimatorTokenizer(),
        max_context_window_tokens=5000,
        max_output_tokens=1000,
        summarizer=cast(Any, Summarizer()),
        compaction=CompactionOptions(qualify_record_merges=True),
    )
    strategy = build_strategy("tool_and_user_summary_anchored", options)
    assert isinstance(
        strategy, maf_compaction.ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
    )
    request = Message("user", [PRESSURE_REQUEST])
    messages = [request]
    await strategy.compact_before(messages, options={})
    padded = request.text
    assert padded.startswith(PRESSURE_REQUEST) and len(padded) > len(PRESSURE_REQUEST)
    await strategy.compact_before(messages, options={})
    assert request.text == padded


@pytest.mark.parametrize(
    "name,value",
    [
        ("record_budget_share", 0),
        ("record_budget_share", 1.1),
        ("record_budget_share", True),
        ("record_budget_share", float("nan")),
        ("background_chain_seconds", -1),
        ("over_budget_target_fraction", 1.1),
        ("max_parallel_summary_requests", 0),
        ("summary_tokens_per_minute", 0),
        ("record_write_seconds", 0),
        ("worker_record_write_seconds", float("nan")),
        ("result_token_cache_bytes", -1),
        ("repeated_result_min_chars", 0),
        ("resource_max_reread_ratio", -0.5),
        ("merge_cache_seconds", 0),
        ("chain_seconds", 0),
        ("chain_seconds", float("inf")),
        ("record_merge_split_depth", -1),
        ("record_merge_split_depth", 1.5),
        ("record_merge_split_depth", True),
        ("record_merge_max_records", 1),
        ("record_merge_max_records", True),
        ("record_request_input_tokens", 0),
        ("pending_record_share", 0),
        ("pending_record_share", 1.1),
        ("pending_record_share", float("nan")),
        ("view_mode", "other"),
        ("rewrite_gain_fraction", -0.1),
        ("rewrite_gain_fraction", 1),
        ("rewrite_gain_fraction", True),
        ("rewrite_gain_fraction", float("nan")),
        ("tool_delay_seconds", -1),
        ("tool_delay_seconds", float("nan")),
    ],
)
def test_invalid_record_controls_are_rejected(name, value):
    with pytest.raises(ValueError, match=name):
        CompactionOptions(**{name: value})


@pytest.mark.parametrize("background", [False, True])
async def test_live_lookup_delay_is_recorded_without_changing_tool_results(background):
    delays = []

    async def pause(seconds):
        delays.append(seconds)

    scenario = build_live_scenario(salt="delay", filler_turns=1, filler_tokens=20, tool_turns=1)
    scope = next(iter(scenario.tool_lookups))
    model = Model(tool=f"lookup_{scope}")
    outcome = await run_live(
        ProviderRuntime(model, "stub", {}),
        strategy_name="tool_and_user_summary_anchored" if background else "none",
        options=StrategyOptions(
            tokenizer=CharacterEstimatorTokenizer(),
            max_context_window_tokens=100_000,
            max_output_tokens=1000,
            summarizer=cast(Any, Summarizer()),
            compaction=CompactionOptions(
                background_record_merges=background,
                tool_delay_seconds=0.25,
                summary_tokens_per_minute=10000000,
                max_parallel_summary_requests=2,
                summary_options_json='{"max_tokens": 400}',
            ),
        ),
        scenario=scenario,
        force_tool_calls=False,
        probe_repeats=1,
        combined_repeats=1,
        sleep=pause,
    )
    assert outcome.error is None
    if background:
        assert outcome.compaction_diagnostics["summary_limiter"]["concurrency_limit"] == 2
    else:
        assert "summary_limiter" not in outcome.compaction_diagnostics
    assert delays == [0.25]
    assert outcome.tool_calls_made == 1
    assert outcome.scopes_called == (scope,)
    tool_results = [
        str(content.result)
        for messages, _ in model.requests
        for message in messages
        for content in message.contents
        if content.type == "function_result"
    ]
    assert any(
        all(code in result for code in scenario.tool_lookups[scope]) for result in tool_results
    )


def _history():
    messages = [Message("user", ["Keep the deployment codes."], message_id="task")]
    for index in range(4):
        body = f"CODE-{index:06d} " + "deployment details " * 200
        messages.extend(
            [
                Message(
                    "assistant",
                    [
                        {
                            "type": "function_call",
                            "call_id": f"rec{index}",
                            "name": maf_compaction.RECALL_TOOL_NAME,
                            "arguments": json.dumps({"values": body}),
                        }
                    ],
                    message_id=f"call{index}",
                ),
                Message(
                    "tool",
                    [
                        {
                            "type": "function_result",
                            "call_id": f"rec{index}",
                            "result": maf_compaction.make_recall_tool()(body),
                        }
                    ],
                    message_id=f"result{index}",
                ),
            ]
        )
    messages.append(Message("user", ["Compare the deployments."], message_id="last"))
    return messages


async def test_live_cell_accounts_for_an_unfinished_request_before_returning(monkeypatch):
    entered = asyncio.Event()
    create_session = Agent.create_session

    def seeded(agent, *args, **kwargs):
        session = create_session(agent, *args, **kwargs)
        session.state["in_memory"] = {"messages": _history()}
        return session

    class Waiting:
        async def get_response(self, *args, **kwargs):
            entered.set()
            await asyncio.Future()

    async def during_tool(_):
        await entered.wait()

    monkeypatch.setattr(Agent, "create_session", seeded)
    scenario = build_live_scenario(salt="late", filler_turns=1, filler_tokens=20, tool_turns=1)
    scope = next(iter(scenario.tool_lookups))
    summarizer = MeteredClient(Waiting())
    async with asyncio.timeout(10):
        outcome = await run_live(
            ProviderRuntime(Model(tool=f"lookup_{scope}"), "stub", {}),
            strategy_name="tool_and_user_summary_anchored",
            options=StrategyOptions(
                tokenizer=CharacterEstimatorTokenizer(),
                max_context_window_tokens=100_000,
                max_output_tokens=1000,
                summarizer=cast(Any, summarizer),
                compaction=CompactionOptions(
                    background_record_merges=True, record_budget_share=0.001, tool_delay_seconds=1
                ),
            ),
            scenario=scenario,
            force_tool_calls=False,
            probe_repeats=1,
            combined_repeats=1,
            sleep=during_tool,
        )
    assert outcome.summarizer_calls == summarizer.cancelled == 1
    assert outcome.error == "Incomplete pricing: cancelled summarizer requests have no usage."


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("kind", ["plain", "harness"])
@pytest.mark.parametrize("mode", ["memory", "roundtrip", "restart"])
@pytest.mark.parametrize("ready", [False, True])
@pytest.mark.parametrize("history", ["incremental", "replay"])
async def test_background_merges_follow_the_cached_session_across_runs(
    stream, kind, mode, ready, history
):
    entered, release, prepared, cancelled = (asyncio.Event() for _ in range(4))

    def observe(phase, event, counts):
        if phase == "background" and event == "answer_prepared":
            prepared.set()

    class Waiting:
        async def get_response(self, messages, **kwargs):
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise
            text = " ".join(sorted(set(re.findall(r"CODE-\d+", messages[-1].text))))
            return ChatResponse(
                messages=Message("assistant", [text]),
                usage_details={"input_token_count": 100, "output_token_count": 20},
            )

    async def lookup() -> str:
        """Look up one deployment."""
        await asyncio.wait_for(entered.wait(), 5)
        if ready:
            release.set()
            await asyncio.wait_for(prepared.wait(), 5)
        return "lookup complete"

    model = Model(tool="lookup")
    summarizer = MeteredClient(Waiting())
    controls = CompactionOptions(
        background_record_merges=True,
        record_budget_share=0.001,
        session_mode=mode,
        stream=stream,
        history_mode=history,
    )
    build = binding_factory(
        model,
        UsageRecorder(),
        kind=kind,
        options=controls,
        strategy_name="tool_and_user_summary_anchored",
        summarizer=summarizer,
        tools=[lookup],
    )
    experiment = SessionExperiment(build, controls, session_build=build)
    session = experiment.binding.agent.create_session()
    session.state["in_memory"] = {"messages": _history()}
    if history == "replay":
        session.state["cachebench_original_history"] = [message.to_dict() for message in _history()]
    with maf_compaction.observe_record_merges(observe):
        response, session = await asyncio.wait_for(experiment.run(session, "Continue.", {}), 15)
    assert response.text == "answer"
    assert entered.is_set()
    assert not cancelled.is_set()
    assert len(summarizer.usage) == int(ready)
    assert experiment.totals["records_merged"] == int(ready)
    assert experiment.binding.strategy._background is None
    assert not experiment.registry._merge_work
    sent = json.dumps([message.to_dict() for message in model.requests[-1][0]])
    assert all(f"CODE-{index:06d}" in sent for index in range(4))
    previous_calls = summarizer.calls
    if not ready and mode != "restart":
        release.set()
        await asyncio.wait_for(prepared.wait(), 5)
    await asyncio.wait_for(experiment.run(session, "What remains?", {}), 15)
    await asyncio.wait_for(summarizer.wait_for_idle(), 5)
    assert summarizer.calls == previous_calls
    discarded = not ready and mode == "restart"
    assert summarizer.cancelled == int(discarded)
    assert len(summarizer.usage) == int(not discarded)
    assert experiment.totals["records_merged"] == int(not discarded)


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("kind", ["plain", "harness"])
async def test_background_task_is_cancelled_when_run_is_cancelled(stream, kind):
    entered, tool_entered, cancelled = (asyncio.Event() for _ in range(3))

    class Waiting:
        async def get_response(self, messages, **kwargs):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

    async def lookup() -> str:
        """Wait for a deployment."""
        await entered.wait()
        tool_entered.set()
        await asyncio.Event().wait()
        return "unreachable"

    controls = CompactionOptions(
        background_record_merges=True, record_budget_share=0.001, stream=stream
    )
    summarizer = MeteredClient(Waiting())
    build = binding_factory(
        Model(tool="lookup"),
        UsageRecorder(),
        options=controls,
        kind=kind,
        strategy_name="tool_and_user_summary_anchored",
        summarizer=summarizer,
        tools=[lookup],
    )
    experiment = SessionExperiment(build, controls, session_build=build)
    session = experiment.binding.agent.create_session()
    session.state["in_memory"] = {"messages": _history()}
    task = asyncio.create_task(experiment.run(session, "Continue.", {}))
    try:
        await asyncio.wait_for(tool_entered.wait(), 5)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert cancelled.is_set()
    assert summarizer.cancelled == 1
    assert not experiment.registry._merge_work
