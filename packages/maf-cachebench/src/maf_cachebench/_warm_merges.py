"""Compare application of a prepared merge before and during a warm-cache interval."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from copy import deepcopy
from typing import Any, cast

from agent_framework import CharacterEstimatorTokenizer, ChatResponse, Content, Message
from maf_compaction import (
    RecallGate,
    SessionCompactionRegistry,
    ToolResultRecallMiddleware,
    make_session_recall_tool,
    observe_record_merges,
)

from ._capability_fixtures import FixtureClient
from ._configuration import CompactionOptions
from ._lifecycle import LiveBinding, SessionExperiment
from ._live import UsageRecorder, build_live_agent
from ._providers import ProviderRuntime
from ._record_fixtures import Comparison, RecordWriter, records, sent_text
from ._strategies import StrategyOptions, build_composed


class _LookupClient(FixtureClient):
    def _inner_get_response(
        self, *, messages: Sequence[Message], stream: bool, options: Any, **kwargs: Any
    ) -> Any:
        async def respond() -> ChatResponse:
            return self._answer(messages)

        return respond()

    def _answer(self, messages: Sequence[Message]) -> ChatResponse:
        self.requests.append(deepcopy(list(messages)))
        if len(self.requests) == 1:
            call = Content.from_function_call(call_id="lookup", name="lookup", arguments={})
            return ChatResponse(messages=[Message("assistant", [call])], finish_reason="tool_calls")
        return ChatResponse(messages=[Message("assistant", ["Answer."])])


async def _arm(seconds: float | None) -> dict[str, Any]:
    prepared = asyncio.Event()
    client = _LookupClient()
    codes = [f"SKU-{index:04d}" for index in range(4)]
    writer = RecordWriter(" ".join(codes))
    controls = CompactionOptions(
        background_record_merges=True, merge_cache_seconds=seconds, record_budget_share=0.001
    )
    events: list[str] = []

    def observe(phase: str, event: str, data: Mapping[str, int | str]) -> None:
        if phase == "background" and event == "answer_prepared":
            prepared.set()
        if event == "ready_deferred":
            events.append(str(data.get("reason")))

    async def lookup() -> str:
        """Check inventory."""
        await asyncio.wait_for(prepared.wait(), timeout=10)
        return "Complete."

    def build(registry: SessionCompactionRegistry | None = None) -> LiveBinding:
        tokenizer = CharacterEstimatorTokenizer()
        strategy = build_composed(
            StrategyOptions(
                tokenizer=tokenizer,
                max_context_window_tokens=100000,
                max_output_tokens=1000,
                compaction=controls,
                summarizer=cast(Any, writer),
            )
        )
        gate = RecallGate()
        recall = ToolResultRecallMiddleware(
            max_input_tokens=99000,
            tokenizer=tokenizer,
            arm=gate.arm,
            disarm=gate.disarm,
            reforce=strategy.tool_results.take_reforce,
        )
        assert registry is not None
        agent = build_live_agent(
            ProviderRuntime(client, "fixture", {}),
            kind="plain",
            strategy=strategy,
            tokenizer=tokenizer,
            tools=[lookup, make_session_recall_tool(registry)],
            recorder=UsageRecorder(),
            max_context_window_tokens=100000,
            max_output_tokens=1000,
            registry=registry,
        )
        return LiveBinding(agent, strategy, recall, gate)

    experiment = SessionExperiment(build, controls, session_build=build)
    session = experiment.binding.agent.create_session()
    messages = records([code + " inventory details" * 200 for code in codes])
    session.state["in_memory"] = {"messages": messages[1:-1]}
    try:
        with observe_record_merges(observe):
            await experiment.run(session, "Check inventory.", {})
        sent = sent_text(client.requests[-1])
        return {
            "prepared": prepared.is_set(),
            "merged": experiment.totals["records_merged"],
            "deferrals": events,
            "retained": sum(code in sent for code in codes),
            "sent_tokens_local": CharacterEstimatorTokenizer().count_tokens(sent),
        }
    finally:
        experiment.release_session()


async def warm_merges() -> Comparison:
    """Hold tool completion until the same merge is ready in each arm."""
    cold = await _arm(None)
    warm = await _arm(3600)
    return (
        {"merge_cache_seconds": [None, 3600]},
        {"immediate": cold, "warm": warm},
        {
            "prepared": cold["prepared"] and warm["prepared"],
            "cache_hold": cold["merged"] == 1
            and not warm["merged"]
            and "warm_cache" in warm["deferrals"],
            "values": cold["retained"] == warm["retained"] == 4,
            "prompt_size": cold["sent_tokens_local"] < warm["sent_tokens_local"],
        },
    )
