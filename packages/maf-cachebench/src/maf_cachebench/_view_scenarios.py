"""Measure reconstructed prompts at a local fixture client's input."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Any, cast

from agent_framework import AgentSession, CharacterEstimatorTokenizer, ChatContext, Content, Message
from agent_framework._compaction import apply_compaction
from maf_compaction import (
    CompactionStack,
    FileViewStore,
    RecallGate,
    SessionCompactionRegistry,
    SessionToolResultRecallMiddleware,
    ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
    ToolResultRecallMiddleware,
    handed_form,
    mark_per_call,
    set_preserved,
)

from ._capability_fixtures import FixtureClient, FixtureSummarizer
from ._metrics import common_message_prefix, serialize_message
from ._persistence_scenarios import snapshot
from ._strategies import StrategyOptions, build_composed


def _options() -> StrategyOptions:
    return StrategyOptions(
        tokenizer=CharacterEstimatorTokenizer(),
        max_context_window_tokens=10_000,
        max_output_tokens=500,
        trigger_fraction=0.01,
        keep_head_user_turns=1,
        keep_tail_user_turns=1,
        user_min_band_share=0,
        summarizer=cast(Any, FixtureSummarizer()),
    )


def _registry(root: Path) -> SessionCompactionRegistry:
    def stack() -> CompactionStack:
        options = _options()
        strategy = build_composed(options)
        gate = RecallGate()
        recall = ToolResultRecallMiddleware(
            max_input_tokens=strategy.tool_results.max_input_tokens,
            tokenizer=options.tokenizer,
            arm=gate.arm,
            disarm=gate.disarm,
        )
        return CompactionStack(strategy, gate, recall)

    return SessionCompactionRegistry(stack, view_store=FileViewStore(root), view_agent="cachebench")


async def file_view_rollback() -> tuple[dict[str, Any], dict[str, Any], dict[str, bool]]:
    """Resume a file-backed view, then roll back the history under its warm reader."""
    model = FixtureClient()
    tokenizer = CharacterEstimatorTokenizer()
    session = AgentSession(session_id="file-rollback")
    raw = [
        Message("user", ["Opening request."], message_id="head"),
        Message("assistant", ["Ready."], message_id="ack"),
        Message("user", ["Keep CODE-2466. " * 400], message_id="detail"),
        Message("assistant", ["Recorded."], message_id="done"),
        Message("user", ["Original request."], message_id="request"),
    ]
    rows: list[dict[str, Any]] = []
    previous: list[str] = []

    async def run(registry: SessionCompactionRegistry, phase: str, *, rewrite: bool) -> None:
        context = ChatContext(model, deepcopy(raw), {}, session=session)
        if phase == "seed":
            context.messages[0].contents.append(
                mark_per_call(Content.from_text("Only on this call."))
            )

        async def send() -> None:
            async def compact(messages: list[Message]) -> bool:
                async with handed_form(messages):
                    if rewrite:
                        messages[1].contents[0].text = "Ready for lookup."
                    return await context.kwargs["compaction_strategy"](messages)

            start = perf_counter()
            sent = await apply_compaction(
                list(context.messages), strategy=compact, tokenizer=tokenizer
            )
            elapsed = perf_counter() - start
            strategy = registry.current_stack().strategy
            assert isinstance(
                strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
            )
            if strategy.pass_resumed_saved_view:
                outcome = "restored"
            elif strategy.pass_continued_view:
                outcome = "carried"
            elif strategy.pass_decided:
                outcome = "rebuilt"
            else:
                outcome = "undecided"
            context.result = await model.get_response(sent)
            serialized = [serialize_message(m) for m in model.requests[-1]]
            prefix = common_message_prefix(previous, serialized)
            rows.append(
                {
                    "phase": phase,
                    "outcome": outcome,
                    "compaction_seconds": elapsed,
                    "sent_messages": len(serialized),
                    "shared_prefix_messages": prefix,
                    "shared_prefix_tokens_local": sum(
                        tokenizer.count_tokens(text) for text in serialized[:prefix]
                    ),
                }
            )
            previous[:] = serialized

        await SessionToolResultRecallMiddleware(registry, compact_before=True).process(
            context, send
        )

    with TemporaryDirectory() as directory:
        writer, reader = _registry(Path(directory)), _registry(Path(directory))
        await run(writer, "seed", rewrite=False)
        writer.release(session.session_id)
        session = AgentSession.from_dict(snapshot(session.to_dict()))
        await run(reader, "restart_and_rewrite", rewrite=True)
        await run(reader, "warm", rewrite=True)
        await writer.invalidate_view(session.session_id, reason="rollback")
        # Identical input isolates the shared invalidation marker from history mismatch.
        await run(reader, "invalidation_only", rewrite=True)
        await writer.invalidate_view(session.session_id, reason="rollback")
        raw[-1] = Message("user", ["Rolled back request."], message_id="replacement")
        await run(reader, "after_rollback", rewrite=True)
        reader.release(session.session_id)
        session = AgentSession.from_dict(snapshot(session.to_dict()))
        await run(writer, "restart_after_rollback", rewrite=True)
        writer.release(session.session_id)

    final = [message.text for message in model.requests[-1]]
    checks = {
        "per_call_only": "Only on this call." in model.requests[0][0].text
        and all("Only on this call." not in request[0].text for request in model.requests[1:]),
        "pass_outcomes": [row["outcome"] for row in rows]
        == ["rebuilt", "restored", "carried", "rebuilt", "rebuilt", "restored"],
        "handed_rewrite_sent": any(m.text == "Ready for lookup." for m in model.requests[1]),
        "stable_warm_prompt": rows[2]["shared_prefix_messages"]
        == rows[2]["sent_messages"]
        == rows[1]["sent_messages"],
        "rollback_visible": "Rolled back request." in final and "Original request." not in final,
        "rebuilt_prompt_restores": rows[-1]["shared_prefix_messages"]
        == rows[-1]["sent_messages"]
        == rows[-2]["sent_messages"],
    }
    return {"store": "local_file", "registries": 2}, {"passes": rows}, checks


def _state_key(message: Message) -> str | None:
    return "tasks" if message.additional_properties.get("cachebench_tasks") is True else None


async def superseded_state() -> tuple[dict[str, Any], dict[str, Any], dict[str, bool]]:
    """Compare sent tokens for old copies of the same host-preserved task list."""
    history = [Message("user", ["Track these tasks."], message_id="head")]
    states: list[str] = []
    for index in range(5):
        state = Message(
            "user",
            [f"STATE-{index}: " + "pending task " * 100],
            message_id=f"state-{index}",
            additional_properties={"cachebench_tasks": True},
        )
        states.append(serialize_message(state))
        set_preserved(state, preserved=True, reason="host")
        history.extend([state, Message("assistant", ["Updated."], message_id=f"ack-{index}")])
    history.append(Message("user", ["Which state is current?"], message_id="tail"))
    arms: dict[str, Any] = {}
    for mode in ("unkeyed", "keyed"):
        options = _options()
        strategy = build_composed(options, supersede_key=_state_key if mode == "keyed" else None)
        projected = await apply_compaction(
            deepcopy(history), strategy=strategy, tokenizer=options.tokenizer
        )
        model = FixtureClient()
        await model.get_response(projected)
        sent = [serialize_message(message) for message in model.requests[-1]]
        old = [text for text in sent if any(f"STATE-{i}:" in text for i in range(4))]
        arms[mode] = {
            "latest_sent": states[-1] in sent,
            "obsolete_messages": len(old),
            "obsolete_tokens_local": sum(options.tokenizer.count_tokens(text) for text in old),
            "sent_tokens_local": sum(options.tokenizer.count_tokens(text) for text in sent),
        }
    checks = {
        "latest_sent_in_both": all(arm["latest_sent"] for arm in arms.values()),
        "control_keeps_all_copies": arms["unkeyed"]["obsolete_messages"] == 4,
        "key_reduces_obsolete_tokens": arms["keyed"]["obsolete_tokens_local"]
        < arms["unkeyed"]["obsolete_tokens_local"],
    }
    return {"state_copies": 5}, arms, checks
