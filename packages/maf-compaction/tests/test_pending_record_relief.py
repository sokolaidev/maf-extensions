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

from maf_compaction import (
    DEFAULT_PENDING_RECORD_SHARE,
    CompactionBudgetExceeded,
    ToolResultAnchoredSummarizationCompactionStrategy,
    ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
    UserTurnAnchoredSummarizationCompactionStrategy,
)
from maf_compaction._preserve import _ATTRIBUTION_KEY, set_preserved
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


def test_a_group_in_the_record_strategys_protected_head_is_not_releasable() -> None:
    # The record strategy never offers a head group to a record, so a record covering it would
    # release nothing; crediting it could ask for a record that leaves the prompt over.
    messages = _conversation(pending=3)
    everything = _releasable_tokens(messages, None)
    # Groups: system, context, then the three tool turns; a head of three takes the first turn.
    first_turn = included_token_count(messages[2:4])

    assert _releasable_tokens(messages, None, keep_head_groups=3) == everything - first_turn


def test_a_group_that_cannot_leave_whole_is_not_releasable() -> None:
    messages = _conversation(pending=3)
    everything = _releasable_tokens(messages, None)
    # A call loaded from history beside a result that was not: they would not leave together.
    messages[2].additional_properties[_ATTRIBUTION_KEY] = "history"

    assert _releasable_tokens(messages, None) == everything - included_token_count(messages[2:4])


class _Summarizer:
    async def get_response(self, messages: list[Message], **kwargs: Any) -> ChatResponse:
        return ChatResponse(messages=[Message(role="assistant", contents=["summary"])])


#: The composed fixture's ceiling, and its host context's share of it.
COMPOSED_CEILING = 20_000
COMPOSED_CONTEXT_CHARS = 32_000
COMPOSED_RESULT_CHARS = 12_000


def _composed_strategy() -> ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy:
    return ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy(
        tokenizer=TOKENIZER,
        tool_results=ToolResultAnchoredSummarizationCompactionStrategy(
            max_input_tokens=COMPOSED_CEILING, tokenizer=TOKENIZER
        ),
        user_turns=UserTurnAnchoredSummarizationCompactionStrategy(
            max_input_tokens=COMPOSED_CEILING,
            tokenizer=TOKENIZER,
            client=_Summarizer(),
            max_summary_input_tokens=100_000,
        ),
    )


def _composed_history() -> list[Message]:
    """A host-preserved context and six large tool rounds: over the budget after any shed."""
    context = Message(
        role="user", contents=["context " + "y" * COMPOSED_CONTEXT_CHARS], message_id="ctx"
    )
    set_preserved(context, preserved=True, reason="host_context")
    history = [
        Message(role="system", contents=["You are an assistant."], message_id="sys"),
        context,
    ]
    for index in range(6):
        call_id = f"call_{index}"
        history += [
            Message(
                role="assistant",
                contents=[Content.from_function_call(call_id=call_id, name=f"lookup_{index}")],
                message_id=f"c{index}",
            ),
            Message(
                role="tool",
                contents=[
                    Content.from_function_result(
                        call_id=call_id,
                        result=f"code_{index}=CODE-{index} " + "x" * COMPOSED_RESULT_CHARS,
                    )
                ],
                message_id=f"r{index}",
            ),
        ]
    return history


def _record_reply() -> list[Content]:
    return [
        Content.from_function_call(
            call_id="record",
            name=RECALL_TOOL_NAME,
            arguments={"values": " ".join(f"lookup_{i}: CODE-{i}." for i in range(6))},
        )
    ]


async def test_a_host_tolerating_an_over_budget_composed_pass_gets_the_record_it_needs() -> None:
    # The shape of a host that sends over the budget rather than fail a run: its own wrapper
    # swallows ``CompactionBudgetExceeded``. The first call's exit asks; the second goes out
    # pinned because the pre-send check credits what the record will release.
    strategy = _composed_strategy()

    async def tolerant(messages: list[Message]) -> bool:
        try:
            return await strategy(messages)
        except CompactionBudgetExceeded:
            return True

    gate = RecallGate()
    options = {"tools": [make_recall_tool(gate)]}
    middleware = ToolResultRecallMiddleware(
        max_input_tokens=COMPOSED_CEILING, tokenizer=TOKENIZER, arm=gate.arm, disarm=gate.disarm
    )
    strategy.tool_results.bind_recall(middleware)
    budget = strategy.sending_budget({})
    sent: list[bool] = []
    sizes: list[int] = []

    async def call(reply: list[Content]) -> None:
        context = ChatContext(
            None, _composed_history(), options, kwargs={"compaction_strategy": tolerant}
        )

        async def send() -> None:
            await context.kwargs["compaction_strategy"](context.messages)
            sizes.append(included_token_count(context.messages))
            sent.append(context.options is not options)
            context.result = ChatResponse(messages=Message("assistant", reply))

        await middleware.process(context, send, request_budget=lambda: budget)

    await call([Content.from_text("answer")])
    await call(_record_reply())

    assert sizes[0] > budget, "the fixture must leave the composed pass over its budget"
    assert sent == [False, True]
    assert middleware.forced_calls == 1
    assert middleware.failed_forced_calls == 0


async def test_an_owed_record_goes_out_pinned_although_the_composed_pass_raises() -> None:
    # Nothing in the host catches: the composed strategy is the call's own, and its pass raises
    # over the budget. The ask owed from an earlier run must not fail on that raise when a
    # record covering the pending groups is what brings the prompt back.
    strategy = _composed_strategy()
    gate = RecallGate()
    options = {"tools": [make_recall_tool(gate)]}
    middleware = ToolResultRecallMiddleware(
        max_input_tokens=COMPOSED_CEILING, tokenizer=TOKENIZER, arm=gate.arm, disarm=gate.disarm
    )
    saved = middleware.session_state()
    saved["force_next"] = True
    middleware.restore_session_state(saved)
    sent: list[bool] = []
    context = ChatContext(
        None, _composed_history(), options, kwargs={"compaction_strategy": strategy}
    )

    async def send() -> None:
        await context.kwargs["compaction_strategy"](context.messages)
        sent.append(context.options is not options)
        context.result = ChatResponse(messages=Message("assistant", _record_reply()))

    await middleware.process(context, send)

    assert sent == [True]
    assert middleware.forced_calls == 1
    assert middleware.failed_forced_calls == 0
    assert not middleware.recall_disabled
