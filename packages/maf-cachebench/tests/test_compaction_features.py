"""Exercise current compaction through the benchmark's real middleware and lifecycle."""

from __future__ import annotations

import asyncio
import logging
from copy import deepcopy
from dataclasses import replace
from typing import Any, cast

import maf_compaction
import pytest
from agent_framework import (
    AgentSession,
    BaseChatClient,
    CharacterEstimatorTokenizer,
    ChatMiddlewareLayer,
    ChatResponse,
    ChatResponseUpdate,
    Content,
    FunctionInvocationLayer,
    Message,
    ResponseStream,
)

from maf_cachebench import (
    CompactionOptions,
    ProviderRuntime,
    StrategyOptions,
    UsageRecorder,
    build_live_agent,
    build_live_scenario,
    build_strategy,
    restore_state,
    run_live,
)
from maf_cachebench._configuration import compaction_options
from maf_cachebench._lifecycle import LiveBinding, SessionExperiment
from maf_cachebench._live import snapshot_decisions
from maf_cachebench._live_cli import (
    _strategy_options,
    _strategy_settings,
    build_parser,
    run_live_comparison,
)
from maf_cachebench._records import _settings_from_dict

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


class Model(FunctionInvocationLayer[Any], ChatMiddlewareLayer[Any], BaseChatClient[Any]):
    def __init__(
        self, *, refusal=False, truncated=False, failure=False, record=False, tool=None, reasoning=0
    ):
        super().__init__()
        self.requests = []
        self.refusal = refusal
        self.truncated = truncated
        self.failure = failure
        self.record = record
        self.tool = tool
        self.reasoning = reasoning
        self.closed = 0

    def _inner_get_response(self, *, messages, stream, options, **kwargs):
        self.requests.append((deepcopy(list(messages)), dict(options)))
        index = len(self.requests)
        content = Content.from_text("answer")
        finish = "stop"
        if index == 1 and self.refusal:
            content = Content.from_text(
                "refused", additional_properties={"core": {"model_output_kind": "refusal"}}
            )
        elif index == 1 and self.truncated:
            content = Content.from_function_call(
                call_id="cut",
                name=maf_compaction.RECALL_TOOL_NAME,
                arguments='{"values": "unfinished',
            )
            finish = "length"
        elif index == 1 and self.tool:
            content = Content.from_function_call(call_id="payload", name=self.tool, arguments="{}")
            finish = "tool_calls"
        elif index == 1 and self.record:
            content = Content.from_function_call(
                call_id="record",
                name=maf_compaction.RECALL_TOOL_NAME,
                arguments='{"values":"CODE-123456"}',
            )
            finish = "tool_calls"
        contents = [content]
        if self.reasoning:
            contents.insert(
                0,
                Content.from_text_reasoning(
                    id=f"reasoning_{index}", text="", protected_data="encrypted"
                ),
            )
        response = ChatResponse(
            messages=Message("assistant", contents),
            finish_reason=finish,
            usage_details={
                "reasoning_output_token_count": self.reasoning,
                "input_token_count": index * 100,
                "output_token_count": index * 10,
                "cache_read_input_token_count": index * 50,
            },
        )
        if stream:

            async def updates():
                try:
                    yield ChatResponseUpdate(role="assistant", contents=contents)
                    if self.failure:
                        raise asyncio.CancelledError()
                finally:
                    self.closed += 1

            return ResponseStream(updates(), finalizer=lambda _: response)

        async def answer():
            if self.failure:
                raise RuntimeError("model unavailable")
            return response

        return answer()


def binding_factory(
    model,
    recorder,
    *,
    kind="plain",
    force=False,
    options=None,
    built=None,
    strategy_name="tool_summary_anchored",
    summarizer=None,
    budget=100_000,
    trigger_fraction=0.6,
    tools=(),
):
    tokenizer = CharacterEstimatorTokenizer()
    controls = options or CompactionOptions()

    def build(registry=None):
        strategy = build_strategy(
            strategy_name,
            StrategyOptions(
                tokenizer=tokenizer,
                max_context_window_tokens=budget,
                trigger_fraction=trigger_fraction,
                max_output_tokens=1000,
                compaction=controls,
                summarizer=summarizer,
                keep_head_user_turns=0,
                user_min_band_share=0,
            ),
        )
        gate = maf_compaction.RecallGate()
        recording = maf_compaction.find_nested_strategy(
            strategy, maf_compaction.ToolResultAnchoredSummarizationCompactionStrategy
        )
        assert recording is not None
        recall = maf_compaction.ToolResultRecallMiddleware(
            max_input_tokens=budget - 1000,
            tokenizer=tokenizer,
            arm=gate.arm,
            disarm=gate.disarm,
            reforce=recording.take_reforce,
            preserve_prompt_cache=controls.preserve_prompt_cache,
            record_instruction=controls.record_instruction,
        )
        if force:
            state = recall.session_state()
            state["force_next"] = True
            recall.restore_session_state(state)
        runtime = ProviderRuntime(model, "stub", {})
        agent = build_live_agent(
            runtime,
            kind=kind,
            strategy=strategy,
            tokenizer=tokenizer,
            tools=[
                *tools,
                maf_compaction.make_recall_tool(gate)
                if registry is None
                else maf_compaction.make_session_recall_tool(registry),
            ],
            recorder=recorder,
            extra_middleware=[recall] if registry is None else [],
            max_context_window_tokens=budget,
            max_output_tokens=1000,
            registry=registry,
        )
        binding = LiveBinding(agent, strategy, recall, gate)
        if built is not None:
            built.append(binding)
        return binding

    return build


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("kind", ["plain", "harness"])
@pytest.mark.parametrize("failure", ["refusal", "truncated"])
async def test_every_recall_attempt_is_metered_and_gate_is_disarmed(stream, kind, failure):
    model = Model(**{failure: True})
    recorder = UsageRecorder()
    binding = binding_factory(model, recorder, kind=kind, force=True)()
    response = binding.agent.run("question", session=AgentSession(), stream=stream)
    if stream:
        assert isinstance(response, ResponseStream)
        try:
            response = await response.get_final_response()
        finally:
            # The final response has already closed the provider stream.
            assert model.closed == 2
    else:
        response = await response
    assert response.text == "answer"
    assert len(model.requests) == len(recorder.calls) == 2
    assert sum(call.input_tokens for call in recorder.calls) == 300
    assert sum(call.output_tokens for call in recorder.calls) == 30
    assert sum(call.cached_tokens for call in recorder.calls) == 150
    assert binding.gate is not None
    assert binding.gate.session_state() == {"armed": False}


def test_probe_restore_rewinds_backoff_gate_and_record_identity():
    binding = binding_factory(Model(), UsageRecorder())()
    assert binding.recall is not None and binding.gate is not None
    snapshot = snapshot_decisions(binding.strategy, binding.recall)
    changed = binding.recall.session_state()
    changed.update(
        pin_disabled=True,
        pin_disabled_reason="value_free",
        value_free_streak=2,
        value_records=["later-probe"],
        last_record="later-record",
    )
    binding.recall.restore_session_state(changed)
    binding.gate.arm()
    restore_state(AgentSession(), {}, binding.recall, binding.strategy, snapshot)
    assert binding.recall.session_state() == snapshot.recall
    assert binding.gate.session_state() == snapshot.gate


@pytest.mark.parametrize("mode", ["memory", "roundtrip", "restart"])
@pytest.mark.parametrize("history", ["incremental", "replay"])
@pytest.mark.parametrize("stream", [False, True])
async def test_lifecycle_restores_history_and_counts_both_requests(mode, history, stream):
    if mode != "memory" and not hasattr(maf_compaction, "SessionPersistence"):
        pytest.skip("Installed compaction predates SessionPersistence")
    model = Model()
    recorder = UsageRecorder()
    built = []
    options = CompactionOptions(session_mode=mode, history_mode=history, stream=stream)
    experiment = SessionExperiment(binding_factory(model, recorder, built=built), options)
    session = AgentSession()
    for text in ("Remember CODE-123456.", "Continue.", "Continue again."):
        response, session = await experiment.run(session, text, {})
        assert response.text == "answer"
    assert len(recorder.calls) == len(model.requests) == 3
    assert any("CODE-123456" in message.text for message in model.requests[-1][0])
    assert sum("CODE-123456" in message.text for message in model.requests[-1][0]) == 1
    assert sum(message.text == "answer" for message in model.requests[-1][0]) == 2
    if history == "replay":
        ids = [
            message["message_id"]
            for message in session.to_dict()["state"]["cachebench_original_history"]
        ]
        assert len(ids) == len(set(ids))
    if mode == "restart":
        assert len(built) == 4
    if mode != "memory":
        assert (
            session.state[experiment.registry.state_key]["version"]
            == (experiment.registry.build().to_dict()["version"])
        )


@pytest.mark.parametrize("stream", [False, True])
async def test_completed_recall_record_survives_restart_and_original_history_replay(stream):
    if not hasattr(maf_compaction, "SessionPersistence"):
        pytest.skip("Installed compaction predates SessionPersistence")
    model = Model(record=True)
    recorder = UsageRecorder()
    experiment = SessionExperiment(
        binding_factory(model, recorder, force=True, trigger_fraction=0.001),
        CompactionOptions(session_mode="restart", history_mode="replay", stream=stream),
    )
    _, session = await experiment.run(AgentSession(), "Remember CODE-123456.", {})
    assert experiment.binding.recall is not None
    first = experiment.binding.recall.session_state()
    assert first["last_record"]
    assert not first["force_next"]
    _, session = await experiment.run(session, "Continue.", {})
    assert experiment.binding.recall is not None
    assert experiment.binding.recall.session_state()["last_record"] == first["last_record"]
    assert experiment.totals["records_forced"] == 1
    assert experiment.totals["records_found"] == 1
    assert len(model.requests) == len(recorder.calls) == 3
    assert model.requests[-1][1].get("tool_choice") in (None, "auto")
    assert any("CODE-123456" in message.text for message in model.requests[-1][0])


@pytest.mark.parametrize("stream", [False, True])
async def test_replayed_history_is_in_the_committed_snapshot(monkeypatch, stream):
    if not hasattr(maf_compaction, "SessionPersistence"):
        pytest.skip("Installed compaction predates SessionPersistence")
    persistence_type = maf_compaction.SessionPersistence
    snapshots = []

    def persistence(*args, **kwargs):
        save = kwargs["save"]

        async def capture(session_id, data):
            snapshots.append(deepcopy(data))
            await save(session_id, data)

        return persistence_type(*args, **{**kwargs, "save": capture})

    monkeypatch.setattr(maf_compaction, "SessionPersistence", persistence)
    experiment = SessionExperiment(
        binding_factory(Model(), UsageRecorder()),
        CompactionOptions(session_mode="restart", history_mode="replay", stream=stream),
    )
    session = AgentSession()
    for text in ("Remember CODE-123456.", "Continue."):
        _, session = await experiment.run(session, text, {})
    histories = [snapshot["state"]["cachebench_original_history"] for snapshot in snapshots]
    assert [len(history) for history in histories] == [2, 4]
    assert histories[-1] == session.to_dict()["state"]["cachebench_original_history"]


@pytest.mark.parametrize("stream", [False, True])
async def test_failed_persistent_request_does_not_commit_history(stream):
    if not hasattr(maf_compaction, "SessionPersistence"):
        pytest.skip("Installed compaction predates SessionPersistence")
    model = Model(failure=True)
    experiment = SessionExperiment(
        binding_factory(model, UsageRecorder()),
        CompactionOptions(session_mode="restart", stream=stream),
    )
    session = AgentSession()
    with pytest.raises(asyncio.CancelledError if stream else RuntimeError):
        await experiment.run(session, "must not be saved", {})
    assert "must not be saved" not in str(session.to_dict())
    assert not experiment.lock.locked()
    if stream:
        assert model.closed == 1


@pytest.mark.parametrize("mode", ["memory", "roundtrip", "restart"])
@pytest.mark.parametrize(
    "strategy", ["none", "tool_summary_anchored", "tool_and_user_summary_anchored"]
)
@pytest.mark.parametrize("background", [False, True])
async def test_run_live_exposes_modes_and_reproduces_costs(mode, strategy, background):
    if (
        mode != "memory"
        and strategy != "none"
        and not hasattr(maf_compaction, "SessionPersistence")
    ):
        pytest.skip("Installed compaction predates SessionPersistence")
    model = Model()
    options = StrategyOptions(
        tokenizer=CharacterEstimatorTokenizer(),
        max_context_window_tokens=100_000,
        max_output_tokens=1000,
        compaction=CompactionOptions(
            session_mode=mode,
            history_mode="replay",
            stream=True,
            background_record_merges=background,
        ),
        summarizer=cast(Any, Summarizer()),
    )
    scenario = build_live_scenario(salt="modes", filler_turns=1, filler_tokens=20, tool_turns=1)
    outcome = await run_live(
        ProviderRuntime(model, "stub", {}),
        strategy_name=strategy,
        options=options,
        scenario=scenario,
        force_tool_calls=False,
        probe_repeats=2,
        combined_repeats=2,
    )
    assert outcome.error is None
    assert len(outcome.calls) == len(model.requests)
    assert outcome.input_tokens == sum((i + 1) * 100 for i in range(len(model.requests)))
    assert outcome.compaction_diagnostics["background_record_merges"] == (
        background and strategy == "tool_and_user_summary_anchored"
    )
    assert outcome.compaction_diagnostics["chain_timeouts"] == 0
    assert outcome.compaction_diagnostics["summarizer_requests_cancelled"] == 0


@pytest.mark.parametrize("kind", ["plain", "harness"])
@pytest.mark.parametrize("view_mode", ["carried", "persisted"])
async def test_composed_view_modes_reach_repeated_probes(caplog, kind, view_mode):
    options = StrategyOptions(
        tokenizer=CharacterEstimatorTokenizer(),
        max_context_window_tokens=5000,
        max_output_tokens=1000,
        trigger_fraction=0.05,
        user_min_band_share=0,
        summarizer=cast(Any, Summarizer()),
        compaction=CompactionOptions(
            view_mode=view_mode, session_mode="restart", history_mode="replay"
        ),
    )
    scenario = build_live_scenario(
        salt="views", filler_turns=3, filler_tokens=150, tool_turns=1, subset_questions=False
    )
    with caplog.at_level(logging.INFO, logger="maf_compaction"):
        outcome = await run_live(
            ProviderRuntime(Model(), "stub", {}),
            strategy_name="tool_and_user_summary_anchored",
            agent_kind=kind,
            options=options,
            scenario=scenario,
            force_tool_calls=False,
            combined_repeats=2,
        )
    assert outcome.error is None
    assert len(outcome.probes) == 2
    assert outcome.probes[0].prompt_text == outcome.probes[1].prompt_text
    diagnostics = outcome.compaction_diagnostics
    assert diagnostics["view_mode"] == view_mode
    assert diagnostics["background_record_merges"] is False
    if view_mode == "persisted":
        assert "mode=persisted view restored" in caplog.text
        assert all(diagnostics["view_store"]["writes"][part] > 0 for part in ("earlier", "current"))
        assert diagnostics["view_store"]["read_seconds"] >= 0
        assert diagnostics["view_store"]["write_seconds"] >= 0
    else:
        assert "view_store" not in diagnostics


def test_cli_controls_reach_settings_and_distinguish_cells():
    args = build_parser().parse_args(
        [
            "azure",
            "--preserve-prompt-cache",
            "--record-instruction",
            "Retain identifiers.",
            "--no-supports-tool-choice",
            "--forced-call-timeout-seconds",
            "4",
            "--summary-input-policy",
            "chunk",
            "--max-summary-input-tokens",
            "500",
            "--summary-options-json",
            '{"max_tokens": 100}',
            "--retry-without-summary-options",
            "--session-mode",
            "restart",
            "--history-mode",
            "replay",
            "--stream",
        ]
    )
    controls = compaction_options(args)
    options = _strategy_options(args, CharacterEstimatorTokenizer(), summarizer=None)
    settings = _strategy_settings(args, options, summarizer=None)
    assert settings.compaction == options.compaction == controls
    assert _settings_from_dict(settings.to_dict()) == settings
    assert settings != replace(settings, compaction=replace(controls, preserve_prompt_cache=False))
    assert settings.package_versions
    older = settings.to_dict()
    del older["compaction"]
    del older["package_versions"]
    assert _settings_from_dict(older).compaction is None


@pytest.mark.parametrize(
    "kwargs",
    [
        {"forced_call_timeout_seconds": 0},
        {"summary_options_json": "[]"},
        {"summary_options_json": '{"max_tokens": NaN}'},
        {"estimate_margin": float("nan")},
        {"session_mode": "unknown"},
        {"summary_backoff_seconds": -1},
    ],
)
def test_bad_configuration_is_rejected(kwargs):
    with pytest.raises(ValueError):
        CompactionOptions(**kwargs)


@pytest.mark.parametrize("dry_run", [False, True])
async def test_unsupported_persistence_is_rejected_before_any_comparison_row(monkeypatch, dry_run):
    monkeypatch.delattr(maf_compaction, "SessionPersistence", raising=False)
    args = build_parser().parse_args(
        ["azure", "--strategies", "none,tool_summary_anchored", "--session-mode", "restart"]
        + (["--dry-run"] if dry_run else [])
    )
    with pytest.raises(SystemExit, match="SessionPersistence"):
        await run_live_comparison(args)


class Summarizer:
    def __init__(self):
        self.requests = []

    async def get_response(self, messages, *, options, **kwargs):
        self.requests.append((deepcopy(messages), dict(options)))
        return ChatResponse(messages=Message("assistant", ["Remember the user's requirements."]))


@pytest.mark.parametrize("stream", [False, True])
async def test_composed_summaries_replay_after_restart_without_repaying_same_summary(stream):
    if not hasattr(maf_compaction, "SessionPersistence"):
        pytest.skip("Installed compaction predates SessionPersistence")
    summarizer = Summarizer()
    model = Model()
    controls = CompactionOptions(
        session_mode="restart",
        history_mode="replay",
        stream=stream,
        summary_options_json='{"max_tokens": 111}',
    )
    experiment = SessionExperiment(
        binding_factory(
            model,
            UsageRecorder(),
            options=controls,
            strategy_name="tool_and_user_summary_anchored",
            summarizer=summarizer,
            budget=5000,
        ),
        controls,
    )
    session = AgentSession()
    for index in range(7):
        _, session = await experiment.run(session, f"Requirement {index}: " + "x " * 1800, {})
    assert summarizer.requests
    assert all(options == {"max_tokens": 111} for _, options in summarizer.requests)
    _, session = await experiment.run(session, "Continue.", {})
    count = len(summarizer.requests)
    _, session = await experiment.run(session, "Continue again.", {})
    assert len(summarizer.requests) == count
    assert experiment.totals["user_summaries_replayed"] > 0
    assert experiment.totals["user_compactions"] > 0
    assert "Remember the user's requirements." in " ".join(
        message.text for message in model.requests[-1][0]
    )


def test_summary_and_overflow_controls_reach_both_strategy_halves():
    controls = CompactionOptions(
        max_summary_input_tokens=1234,
        summary_timeout_seconds=3,
        summary_input_policy="chunk",
        chunk_cache_size=0,
        summary_options_json='{"max_tokens": 111}',
        retry_without_summary_options=True,
        max_consecutive_summary_failures=2,
        summary_backoff_seconds=5,
        overflow_policy="raise",
        estimate_margin=0.1,
        user_summary_prompt="Summarize requirements.",
        user_fold_prompt="Fold requirements.",
        record_merge_prompt="Merge records.",
    )
    strategy = build_strategy(
        "tool_and_user_summary_anchored",
        StrategyOptions(
            tokenizer=CharacterEstimatorTokenizer(),
            max_context_window_tokens=100_000,
            max_output_tokens=1000,
            summarizer=cast(Any, Summarizer()),
            compaction=controls,
        ),
    )
    assert isinstance(
        strategy, maf_compaction.ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
    )
    assert strategy.overflow_policy == "raise"
    assert strategy.estimate_margin == 0.1
    assert strategy.user_turns.max_summary_input_tokens == 1234
    assert strategy.user_turns.summary_input_policy == "chunk"
    assert strategy.user_turns.chunk_cache_size == 0
    assert strategy.user_turns.retry_without_summary_options
    assert strategy.user_turns.summary_options == {"max_tokens": 111}
    assert strategy.user_turns.summary_timeout_seconds == 3
    assert strategy.user_turns.max_consecutive_summary_failures == 2
    assert strategy.user_turns.summary_backoff_seconds == 5


def test_missing_persistence_api_is_refused_before_contacting_model(monkeypatch):
    monkeypatch.delattr(maf_compaction, "SessionPersistence", raising=False)
    model = Model()
    with pytest.raises(ValueError, match="SessionPersistence"):
        SessionExperiment(
            binding_factory(model, UsageRecorder()), CompactionOptions(session_mode="restart")
        )
    assert model.requests == []


@pytest.mark.parametrize("mode", ["memory", "roundtrip", "restart"])
@pytest.mark.parametrize("kind", ["plain", "harness"])
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("failure", [False, True])
async def test_replay_archives_original_tool_payload_before_compaction(mode, kind, stream, failure):
    model = Model(tool="payload")
    original = "ORIGINAL-PAYLOAD " * 1000

    def payload() -> str:
        model.failure = failure
        return original

    tokenizer = CharacterEstimatorTokenizer()

    def build():
        strategy = build_strategy(
            "anchored",
            StrategyOptions(
                tokenizer=tokenizer,
                max_context_window_tokens=100_000,
                max_output_tokens=1000,
                keep_head_groups=0,
                keep_tail_groups=0,
                keep_tokens=10,
            ),
        )
        agent = build_live_agent(
            ProviderRuntime(model, "stub", {}),
            kind=kind,
            strategy=strategy,
            tokenizer=tokenizer,
            tools=[payload],
            recorder=UsageRecorder(),
            max_context_window_tokens=100_000,
            max_output_tokens=1000,
        )
        return LiveBinding(agent, strategy, None, None)

    experiment = SessionExperiment(
        build, CompactionOptions(session_mode=mode, history_mode="replay", stream=stream)
    )
    session = AgentSession()
    if failure:
        before = deepcopy(session.to_dict())
        with pytest.raises(asyncio.CancelledError if stream else RuntimeError):
            await experiment.run(session, "Read the payload.", {})
        assert session.to_dict() == before
        model.failure = False
        _, session = await experiment.run(session, "A fresh request.", {})
        assert original not in str(session.to_dict())
        assert "Read the payload." not in str(session.to_dict())
        return
    _, session = await experiment.run(session, "Read the payload.", {})
    archive = deepcopy(session.to_dict()["state"]["cachebench_original_history"])
    assert original in str(archive)
    assert original not in str(session.to_dict()["state"]["in_memory"])
    _, session = await experiment.run(session, "Continue.", {})
    assert session.to_dict()["state"]["cachebench_original_history"][: len(archive)] == archive
    ids = [
        message["message_id"]
        for message in session.to_dict()["state"]["cachebench_original_history"]
    ]
    assert all(ids) and len(ids) == len(set(ids))


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "strategy_name", ["user_summary_anchored", "tool_and_user_summary_anchored"]
)
async def test_restart_outcome_retains_latest_user_replacement_observation(stream, strategy_name):
    scenario = build_live_scenario(salt="replaced", filler_turns=7, filler_tokens=400, tool_turns=0)
    outcome = await run_live(
        ProviderRuntime(Model(), "stub", {}),
        strategy_name=strategy_name,
        options=StrategyOptions(
            tokenizer=CharacterEstimatorTokenizer(),
            max_context_window_tokens=5000,
            max_output_tokens=1000,
            keep_head_user_turns=0,
            user_min_band_share=0,
            user_trigger_fraction=0.2,
            keep_tail_user_turns=1,
            compaction=CompactionOptions(session_mode="restart", stream=stream),
            summarizer=Summarizer(),
        ),
        scenario=scenario,
        force_tool_calls=False,
        probe_repeats=1,
        combined_repeats=1,
    )
    assert outcome.error is None
    assert outcome.user_compactions > 0
    assert outcome.user_messages_replaced > 0
    assert outcome.user_summaries_in_conversation > 0
    assert outcome.user_summary_tokens > 0
    assert (
        outcome.compaction_diagnostics["user_messages_replaced"] == outcome.user_messages_replaced
    )
    assert f"USERREPLACED:{outcome.user_messages_replaced}" in outcome.strategy_notes


@pytest.mark.parametrize("kind", ["plain", "harness"])
@pytest.mark.parametrize("mode", ["memory", "roundtrip", "restart"])
@pytest.mark.parametrize("stream", [False, True])
async def test_replay_retains_billed_reasoning_stamps(kind, mode, stream):
    from maf_cachebench._tokenizers import REASONING_TOKENS_KEY, build_tokenizer

    model = Model(reasoning=300)
    tokenizer = build_tokenizer("estimator")

    def build():
        agent = build_live_agent(
            ProviderRuntime(model, "stub", {}),
            kind=kind,
            strategy=None,
            tokenizer=tokenizer,
            tools=[],
            recorder=UsageRecorder(),
            max_context_window_tokens=100_000,
            max_output_tokens=1000,
        )
        return LiveBinding(agent, None, None, None)

    experiment = SessionExperiment(
        build, CompactionOptions(session_mode=mode, history_mode="replay", stream=stream)
    )
    _, session = await experiment.run(AgentSession(), "First question.", {})
    archive = session.to_dict()["state"]["cachebench_original_history"]
    reasoning = [
        part for item in archive for part in item["contents"] if part.get("protected_data")
    ]
    assert len(reasoning) == 1
    assert reasoning[0]["additional_properties"][REASONING_TOKENS_KEY] == 300
    _, session = await experiment.run(session, "Second question.", {})
    retained = [
        part for item in model.requests[-1][0] for part in item.contents if part.protected_data
    ]
    assert len(retained) == 1
    assert retained[0].additional_properties[REASONING_TOKENS_KEY] == 300

    from maf_cachebench._metrics import serialize_message

    replayed = next(
        item for item in model.requests[-1][0] if any(c.protected_data for c in item.contents)
    )
    unstamped = deepcopy(replayed)
    for part in unstamped.contents:
        part.additional_properties.pop(REASONING_TOKENS_KEY, None)
    assert (
        tokenizer.count_tokens(serialize_message(replayed))
        == tokenizer.count_tokens(serialize_message(unstamped)) + 300
    )


def test_standing_summary_measurements_decrease_after_fold_and_removal():
    from agent_framework._compaction import (
        EXCLUDED_KEY,
        GROUP_ANNOTATION_KEY,
        SUMMARY_OF_GROUP_IDS_KEY,
        SUMMARY_OF_MESSAGE_IDS_KEY,
    )

    from maf_cachebench._diagnostics import summary_measurements

    def summary(identity, text):
        return Message(
            "user",
            [maf_compaction.USER_SUMMARY_MARKER + "\n" + text],
            message_id=identity,
            additional_properties={
                GROUP_ANNOTATION_KEY: {
                    SUMMARY_OF_GROUP_IDS_KEY: ["source_group"],
                    SUMMARY_OF_MESSAGE_IDS_KEY: ["source_message"],
                }
            },
        )

    messages = [summary("one", "long summary " * 100), summary("two", "another summary " * 100)]
    before = deepcopy([item.to_dict() for item in messages])
    tokenizer = CharacterEstimatorTokenizer()
    measured = summary_measurements(messages, tokenizer)
    assert measured["user_summaries_in_conversation"] == 2
    assert [item.to_dict() for item in messages] == before
    for item in messages:
        item.additional_properties[EXCLUDED_KEY] = True
    messages.append(summary("fold", "short folded summary"))
    folded = summary_measurements(messages, tokenizer)
    assert folded["user_summaries_in_conversation"] == 1
    assert 0 < folded["user_summary_tokens"] < measured["user_summary_tokens"]
    messages[-1].additional_properties[EXCLUDED_KEY] = True
    messages.append(Message("user", [maf_compaction.USER_SUMMARY_MARKER + " ordinary user text"]))
    assert summary_measurements(messages, tokenizer) == {
        "user_summaries_in_conversation": 0,
        "user_summary_tokens": 0,
    }


@pytest.mark.parametrize("stream", [False, True])
async def test_restart_retains_peak_record_count_below_trigger(stream):
    factory = binding_factory(Model(record=True), UsageRecorder(), force=True)
    built = 0

    def build():
        nonlocal built
        binding = factory()
        binding.strategy.trigger_fraction = 0.001 if built < 2 else 0.9
        built += 1
        return binding

    experiment = SessionExperiment(build, CompactionOptions(session_mode="restart", stream=stream))
    _, session = await experiment.run(AgentSession(), "Remember CODE-123456.", {})
    assert experiment.binding.strategy.records_in_conversation == 1
    _, session = await experiment.run(session, "Continue below the trigger.", {})
    assert experiment.binding.strategy.records_in_conversation == 0
    assert experiment.observations["records_in_conversation"] == 1
