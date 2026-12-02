"""Measure the pending-record rule over the same oversized tool history."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from agent_framework import CharacterEstimatorTokenizer, ChatContext, ChatResponse, Content, Message
from agent_framework._compaction import apply_compaction, included_token_count
from maf_compaction import (
    DEFAULT_PENDING_RECORD_SHARE,
    AnchoredCompactionStrategy,
    RecallGate,
    ToolResultAnchoredSummarizationCompactionStrategy,
    ToolResultRecallMiddleware,
    make_recall_tool,
)

from ._capability_fixtures import FixtureClient
from ._metrics import serialize_message


async def pending_record_pressure() -> tuple[dict[str, Any], dict[str, Any], dict[str, bool]]:
    """Record the requests and surviving lookup values with the rule enabled and disabled."""
    tokenizer = CharacterEstimatorTokenizer()
    budget = 5_000
    facts = ["CODE-3017", "CODE-4729", "CODE-5903"]
    raw = [Message("user", ["Keep the deployment codes."], message_id="task")]
    for index, value in enumerate(facts):
        identity = f"lookup-{index}"
        raw.extend(
            [
                Message(
                    "assistant",
                    [Content.from_function_call(call_id=identity, name="lookup")],
                    message_id=f"call-{index}",
                ),
                Message(
                    "tool",
                    [Content.from_function_result(call_id=identity, result=value + " x" * 6_000)],
                    message_id=f"result-{index}",
                ),
            ]
        )

    arms: dict[str, Any] = {}
    for mode, share in (("enabled", DEFAULT_PENDING_RECORD_SHARE), ("disabled", None)):
        history = deepcopy(raw)
        gate = RecallGate()
        recall = make_recall_tool(gate)
        options = {"tools": [recall]}
        strategy = ToolResultAnchoredSummarizationCompactionStrategy(
            max_input_tokens=budget,
            tokenizer=tokenizer,
            keep_head_groups=1,
            keep_tail_groups=0,
            fallback=AnchoredCompactionStrategy(
                max_input_tokens=budget, tokenizer=tokenizer, keep_tail_groups=10
            ),
        )
        middleware = ToolResultRecallMiddleware(
            max_input_tokens=budget,
            tokenizer=tokenizer,
            arm=gate.arm,
            disarm=gate.disarm,
            record_max_tokens=500,
            pending_record_share=share,
            reforce=strategy.take_reforce,
        )
        requests: list[dict[str, Any]] = []

        async def run_call() -> None:
            context = ChatContext(
                FixtureClient(),
                deepcopy(history),
                options,
                kwargs={"compaction_strategy": strategy},
            )

            async def send() -> None:
                sent = await apply_compaction(
                    list(context.messages),
                    strategy=context.kwargs["compaction_strategy"],
                    tokenizer=tokenizer,
                )
                serialized = [serialize_message(message) for message in sent]
                visible = [fact for fact in facts if any(fact in text for text in serialized)]
                requests.append(
                    {"sent_tokens_local": included_token_count(sent), "retained_facts": visible}
                )
                if isinstance((context.options or {}).get("tool_choice"), dict):
                    values = " ".join(visible)
                    answer = Message(
                        "assistant",
                        [
                            Content.from_function_call(
                                call_id="record", name=recall.__name__, arguments={"values": values}
                            )
                        ],
                        message_id="record-call",
                    )
                else:
                    answer = Message("assistant", ["Acknowledged."])
                context.result = ChatResponse(messages=[answer])

            await middleware.process(context, send, request_budget=lambda: budget)
            assert isinstance(context.result, ChatResponse)
            answer = context.result.messages[0]
            history.append(answer)
            if answer.contents[0].type == "function_call":
                contents = answer.contents[0]
                arguments = contents.parse_arguments()
                assert arguments is not None and isinstance(values := arguments["values"], str)
                history.append(
                    Message(
                        "tool",
                        [Content.from_function_result(call_id="record", result=recall(values))],
                        message_id="record-result",
                    )
                )

        for _ in range(3):
            await run_call()
        arms[mode] = {
            "pending_record_share": share,
            "forced_calls": middleware.forced_calls,
            "requests": requests,
        }
    first = arms["enabled"]["requests"][0]
    checks = {
        "same_over_budget_input": first == arms["disabled"]["requests"][0]
        and first["sent_tokens_local"] > budget,
        "forced_only_when_enabled": arms["enabled"]["forced_calls"] == 1
        and arms["disabled"]["forced_calls"] == 0,
        "record_keeps_facts": arms["enabled"]["requests"][-1]["retained_facts"] == facts,
        "record_relieves_pressure": arms["enabled"]["requests"][-1]["sent_tokens_local"]
        < arms["disabled"]["requests"][-1]["sent_tokens_local"],
    }
    return {"sending_budget": budget, "record_max_tokens": 500}, arms, checks
