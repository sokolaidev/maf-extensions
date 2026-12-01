"""A record is asked for on a prompt the pending tool groups push over its budget.

The recall middleware asks for nothing on a prompt already over the sending budget, because a
record there is only an addition when records fill the budget. When the unrecorded tool groups
after the newest record are what push it over, a record covering them is what brings it back,
and without one each group is shed whole, unrecorded, once it leaves the fallback's anchored
tail. ``pending_record_share`` is that exception.
"""

from __future__ import annotations

from typing import Any

import pytest
from agent_framework import (
    CharacterEstimatorTokenizer,
    ChatContext,
    ChatResponse,
    Content,
    Message,
)
from agent_framework._compaction import included_token_count

from maf_compaction import DEFAULT_PENDING_RECORD_SHARE
from maf_compaction._preserve import set_preserved
from maf_compaction._toolsummary import (
    RECALL_TOOL_NAME,
    RecallGate,
    ToolResultRecallMiddleware,
    _annotate_for_pass,
    _releasable_tokens,
    build_record_message,
    find_record_index,
    make_recall_tool,
)

pytestmark = pytest.mark.anyio

TOKENIZER = CharacterEstimatorTokenizer()
#: The record allowance the middleware is configured with in these tests.
RECORD_MAX = 500
#: Filler in each pending tool result, and in the preserved context the rest of the prompt holds.
RESULT_CHARS = 8_000
CONTEXT_CHARS = 20_000


def _tool_turn(index: int) -> list[Message]:
    call_id = f"call_{index}"
    return [
        Message(
            role="assistant",
            contents=[Content.from_function_call(call_id=call_id, name=f"lookup_{index}")],
            message_id=f"c{index}",
        ),
        Message(
            role="tool",
            contents=[
                Content.from_function_result(
                    call_id=call_id, result=f"code_{index}=CODE-{index} " + "x" * RESULT_CHARS
                )
            ],
            message_id=f"r{index}",
        ),
    ]


def _conversation(pending: int, *, recorded: int = 0) -> list[Message]:
    """A host-preserved context, ``recorded`` turns behind a record, then ``pending`` turns."""
    context = Message(role="user", contents=["context " + "y" * CONTEXT_CHARS], message_id="ctx")
    set_preserved(context, preserved=True, reason="host_context")
    messages = [
        Message(role="system", contents=["You are an assistant."], message_id="sys"),
        context,
    ]
    for index in range(recorded):
        messages.extend(_tool_turn(index))
    if recorded:
        messages.append(build_record_message("lookup_0: CODE-0."))
    for index in range(recorded, recorded + pending):
        messages.extend(_tool_turn(index))
    _annotate_for_pass(messages, TOKENIZER)
    return messages


def _middleware(**kwargs: Any) -> ToolResultRecallMiddleware:
    gate = RecallGate()
    return ToolResultRecallMiddleware(
        max_input_tokens=1_000_000,
        tokenizer=TOKENIZER,
        arm=gate.arm,
        disarm=gate.disarm,
        record_max_tokens=RECORD_MAX,
        **kwargs,
    )


def _sizes(messages: list[Message]) -> tuple[int, int]:
    """The prompt's included tokens and the share of them a record would release."""
    releasable = _releasable_tokens(messages, find_record_index(messages))
    return included_token_count(messages), releasable


def test_the_pending_groups_pushing_a_prompt_over_its_budget_get_a_record_asked_for() -> None:
    messages = _conversation(pending=3)
    total, releasable = _sizes(messages)
    budget = total - releasable + RECORD_MAX + 100
    assert total > budget, "the fixture must be over the budget because of its pending groups"

    asked = _middleware()._record_due(
        messages, find_record_index(messages), max_input_tokens=budget
    )

    assert asked


def test_turning_the_share_off_restores_no_ask_on_a_full_prompt() -> None:
    messages = _conversation(pending=3)
    total, releasable = _sizes(messages)
    budget = total - releasable + RECORD_MAX + 100

    asked = _middleware(pending_record_share=None)._record_due(
        messages, find_record_index(messages), max_input_tokens=budget
    )

    assert not asked


def test_a_prompt_over_its_budget_without_the_pending_groups_still_gets_no_ask() -> None:
    # What the over-budget rule is for: the rest of the prompt fills the budget by itself, so a
    # record covering the pending groups cannot bring it back.
    messages = _conversation(pending=3)
    total, releasable = _sizes(messages)
    budget = total - releasable - 1

    assert not _middleware()._record_due(
        messages, find_record_index(messages), max_input_tokens=budget
    )


def test_no_ask_when_the_record_allowance_does_not_fit_beside_the_rest() -> None:
    messages = _conversation(pending=3)
    total, releasable = _sizes(messages)
    budget = total - releasable + RECORD_MAX - 1

    assert not _middleware()._record_due(
        messages, find_record_index(messages), max_input_tokens=budget
    )


def test_pending_groups_below_the_share_of_the_budget_get_no_ask() -> None:
    messages = _conversation(pending=1)
    total, releasable = _sizes(messages)
    budget = total - releasable + RECORD_MAX + 100
    assert releasable < 0.9 * budget

    assert not _middleware(pending_record_share=0.9)._record_due(
        messages, find_record_index(messages), max_input_tokens=budget
    )
    assert _middleware()._record_due(messages, find_record_index(messages), max_input_tokens=budget)


def test_fewer_pending_groups_than_a_repeat_needs_still_get_a_record_over_the_budget() -> None:
    # The fallback keeps a tail of four groups by default, so a repeat waiting for four pending
    # groups never comes once the prompt is full; the share is what decides here.
    messages = _conversation(pending=2, recorded=1)
    total, releasable = _sizes(messages)
    budget = total - releasable + RECORD_MAX + 100

    middleware = _middleware(min_groups_before_repeat=4)

    assert middleware._record_due(messages, find_record_index(messages), max_input_tokens=budget)


def test_only_the_groups_after_the_newest_record_count_as_releasable() -> None:
    behind = _conversation(pending=0, recorded=3)
    ahead = _conversation(pending=2, recorded=3)

    assert _releasable_tokens(behind, find_record_index(behind)) == 0
    assert _releasable_tokens(ahead, find_record_index(ahead)) == included_token_count(ahead) - (
        included_token_count(behind)
    )


def test_a_group_another_hold_protects_is_not_releasable() -> None:
    messages = _conversation(pending=2)
    before = _releasable_tokens(messages, None)
    set_preserved(messages[2], preserved=True, reason="host_context")
    set_preserved(messages[3], preserved=True, reason="host_context")

    assert _releasable_tokens(messages, None) < before


def test_the_share_must_be_a_fraction_of_the_budget() -> None:
    assert 0.0 < DEFAULT_PENDING_RECORD_SHARE <= 1.0
    for share in (0.0, -0.1, 1.5):
        with pytest.raises(ValueError, match="pending_record_share"):
            _middleware(pending_record_share=share)


async def test_the_asked_record_is_sent_although_the_prompt_is_over_its_budget() -> None:
    # End to end through ``process``: the first call's exit asks, and the second call goes out
    # pinned to the recall tool instead of being dropped as a full prompt.
    history = _conversation(pending=3)
    total, releasable = _sizes(history)
    budget = total - releasable + RECORD_MAX + 100
    gate = RecallGate()
    options = {"tools": [make_recall_tool(gate)]}
    middleware = ToolResultRecallMiddleware(
        max_input_tokens=1_000_000,
        tokenizer=TOKENIZER,
        arm=gate.arm,
        disarm=gate.disarm,
        record_max_tokens=RECORD_MAX,
    )
    sent: list[bool] = []

    async def keep(messages: list[Message]) -> bool:
        return False

    async def call(reply: list[Content]) -> None:
        context = ChatContext(None, [*history], options, kwargs={"compaction_strategy": keep})

        async def send() -> None:
            await context.kwargs["compaction_strategy"](context.messages)
            sent.append(context.options is not options)
            context.result = ChatResponse(messages=Message("assistant", reply))

        await middleware.process(context, send, request_budget=lambda: budget)

    await call([Content.from_text("answer")])
    await call(
        [
            Content.from_function_call(
                call_id="record",
                name=RECALL_TOOL_NAME,
                arguments={"values": "CODE-0 CODE-1 CODE-2"},
            )
        ]
    )

    assert sent == [False, True]
    assert middleware.forced_calls == 1
