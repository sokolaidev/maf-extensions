"""An observing prompt policy reuses answered summarizer requests; an enforcing one asks again."""

import json
import threading
from copy import deepcopy

import pytest
from agent_framework import Message
from test_prompt_judging import IDENTITY, OPERATIONS, Judge
from test_record_answer_parts import CappedModel, history, strategy_for
from test_summary_input import BoundedClient, size, summaries, users, visible

from maf_compaction import PromptJudging, PromptPolicy
from maf_compaction._composed import _ChainStart
from maf_compaction._summary_limiter import SummaryRateLimited

pytestmark = pytest.mark.anyio
MODES = ("observe", "enforce")


def judging(judge, mode, **bounds):
    policy = (
        PromptPolicy(**bounds)
        if mode == "observe"
        else PromptPolicy(
            mode="enforce",
            qualification_id="offline-contract-only",
            qualified_operations=OPERATIONS,
            **bounds,
        )
    )
    controller = PromptJudging(judge, identity=IDENTITY, policy=policy)
    publish, loop = controller.reused, threading.get_ident()

    def on_the_loop(*args):
        # A host may read ``observations`` on the loop while a row is published.
        assert threading.get_ident() == loop
        return publish(*args)

    setattr(controller, "reused", on_the_loop)  # noqa: B010
    return controller


def reused(controller, operation):
    return [
        row
        for row in controller.observations
        if (row.operation, row.reason, row.action) == (operation, "reused", "reuse")
    ]


@pytest.mark.parametrize("mode", MODES)
async def test_a_remembered_summary_is_asked_once_under_observation(mode):
    judge = Judge()
    client = BoundedClient(1_000)
    strategy = users(client, summary_mode="boundary", min_band_share=0, remembered_requests=8)
    strategy.prompt_judging = judging(judge, mode)
    messages = [Message("user", ["u" * 1_500], message_id=f"u{i}") for i in range(8)]
    stored = deepcopy(messages)
    # Each round's band has the text of the one before it, so only the first is a new request.
    for _ in range(3):
        assert await strategy(messages)
        assert await strategy(stored)
    rows = reused(strategy.prompt_judging, "summary")
    if mode == "observe":
        assert (len(client.requests), len(judge.calls)) == (1, 1)
        assert visible(stored) == visible(messages)
        assert rows and all(row.requests == 0 and row.outcome == "accepted" for row in rows)
    else:
        assert len(client.requests) > 1
        assert not rows


@pytest.mark.parametrize("mode", MODES)
async def test_a_remembered_fold_is_asked_once_under_observation(mode):
    judge = Judge()
    body = "same summary " * 100
    client = BoundedClient(1_000, body)
    strategy = users(
        client, max_summary_input_tokens=1_000, summary_mode="fold", remembered_requests=8
    )
    strategy.prompt_judging = judging(judge, mode)
    messages = summaries(body=body)
    size(messages)
    stored = deepcopy(messages)
    assert await strategy.fold_if_smaller(messages) == "folded"
    assert (len(client.requests), len(judge.calls)) == (1, 1)
    assert await strategy.fold_if_smaller(stored) == "folded"
    rows = reused(strategy.prompt_judging, "fold")
    if mode == "observe":
        assert (len(client.requests), len(judge.calls)) == (1, 1)
        assert visible(stored) == visible(messages)
        assert len(rows) == 1 and rows[0].requests == 0
    else:
        assert len(client.requests) == 2
        assert not rows


@pytest.mark.parametrize("mode", MODES)
async def test_an_answered_chunk_is_asked_once_under_observation(mode):
    judge = Judge()
    client = BoundedClient(140, answer="fact123 " * 12)
    strategy = users(
        client,
        summary_input_policy="chunk",
        max_summary_input_tokens=140,
        prompt="Summarize.",
        fold_prompt="Merge.",
    )
    strategy.prompt_judging = judging(judge, mode, max_requests=64)
    units = [f"{i}. " + "x" * 240 for i in range(12)]

    async def summarize():
        # A pass holds one scope around its requests.
        with strategy.prompt_judging.scope():
            return await strategy._summarize("\n".join(units), prompt=strategy.prompt, units=units)

    first = await summarize()
    asked, judged = len(client.requests), len(judge.calls)
    assert asked > 12 and judged
    seen = len(strategy.prompt_judging.observations)
    assert await summarize() == first
    rows = strategy.prompt_judging.observations[seen:]
    if mode == "observe":
        assert (len(client.requests), len(judge.calls)) == (asked, judged)
        assert len(rows) >= asked
        assert all((row.reason, row.action, row.requests) == ("reused", "reuse", 0) for row in rows)
        assert {row.operation for row in rows} == {"summary", "fold"}
    else:
        assert len(client.requests) == 2 * asked
        assert all(row.reason != "reused" for row in rows)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("operation", ["merge", "rewrite"])
async def test_an_interrupted_request_keeps_its_answered_parts_under_observation(
    monkeypatch, mode, operation
):
    judge = Judge()
    model = CappedModel()
    get_response = model.get_response
    allowance = 1

    async def limited(*args, **kwargs):
        nonlocal allowance
        if not allowance:
            raise SummaryRateLimited
        allowance -= 1
        return await get_response(*args, **kwargs)

    monkeypatch.setattr(model, "get_response", limited)
    strategy = strategy_for(model)
    strategy.chain_seconds = None
    strategy.user_turns.prompt_judging = judging(judge, mode)
    messages = history(1 if operation == "rewrite" else 3)
    start = _ChainStart.take(messages)

    async def reduce_records():
        # A pass holds one scope around its requests.
        with strategy.user_turns.prompt_judging.scope():
            if operation == "rewrite":
                return await strategy._rewrite_records(messages, start)
            return await strategy._merge_records(messages)

    assert not await reduce_records()
    assert len(model.requests) == 1
    state = json.loads(json.dumps(strategy.session_state()))
    assert bool(state.get("partial_answers", {}).get(operation)) == (mode == "observe")
    strategy.restore_session_state(state)

    allowance = 10
    assert await reduce_records()
    bodies = [body for _, body in model.requests]
    rows = reused(strategy.user_turns.prompt_judging, operation)
    if mode == "observe":
        assert bodies.count(bodies[0]) == 1
        assert len(rows) == 1 and rows[0].outcome == "accepted"
        # The fixture's requests carry the output cap sentence; the reuse names the same request.
        assert rows[0].binding == strategy.user_turns.prompt_judging.observations[0].binding
    else:
        assert bodies.count(bodies[0]) == 2
        assert not rows
