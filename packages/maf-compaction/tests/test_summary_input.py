"""Whole-unit request budgets, partial replacement, and replay."""

import asyncio
import itertools
import json
from copy import deepcopy

import pytest
from agent_framework import CharacterEstimatorTokenizer, ChatResponse, Message
from agent_framework._compaction import (
    EXCLUDED_KEY,
    annotate_message_groups,
    annotate_token_counts,
    included_token_count,
    project_included_messages,
)
from stored_before import remember_transcripts, whole_kept_records

import maf_compaction._composed as composed_module
import maf_compaction._usersummary as users_module
from maf_compaction import (
    ToolResultAnchoredSummarizationCompactionStrategy,
    ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
    UserTurnAnchoredSummarizationCompactionStrategy,
)
from maf_compaction._summary_input import (
    async_bounded_prefix_extent,
    bounded_prefix,
    bounded_prefix_extent,
)
from maf_compaction._toolsummary import active_record_groups, build_record_message

pytestmark = pytest.mark.anyio
TOKENIZER = CharacterEstimatorTokenizer()


def size(messages):
    annotate_token_counts(messages, tokenizer=TOKENIZER, force_retokenize=True)
    return included_token_count(messages)


class BoundedClient:
    def __init__(self, limit, answer="Earlier facts."):
        self.limit = limit
        self.answer = answer
        self.requests = []

    async def get_response(self, messages, **kwargs):
        assert size(messages) <= self.limit
        self.requests.append(messages)
        if isinstance(self.answer, Exception):
            raise self.answer
        return ChatResponse(messages=Message("assistant", [self.answer]))


def users(client, **kwargs):
    # Fixed prompts keep these request-size boundaries independent of default wording.
    kwargs.setdefault("prompt", "Summarize the user's requirements.")
    kwargs.setdefault("fold_prompt", "Combine the earlier user summaries.")
    kwargs.setdefault("max_input_tokens", 2_000)
    kwargs.setdefault("trigger_fraction", 0.01)
    return UserTurnAnchoredSummarizationCompactionStrategy(
        tokenizer=TOKENIZER, client=client, **kwargs
    )


def conversation():
    return [
        Message("user", [f"Turn {index}: " + "u" * 1_500], message_id=f"u{index}")
        for index in range(8)
    ]


def visible(messages):
    return [(m.message_id, m.text) for m in project_included_messages(messages)]


@pytest.mark.parametrize("limit", [0, -1, True, 1.5])
def test_invalid_limit(limit):
    with pytest.raises(ValueError, match="max_summary_input_tokens"):
        users(BoundedClient(1_000), max_summary_input_tokens=limit)


def test_default_is_half_the_input_ceiling_with_a_positive_minimum():
    assert users(BoundedClient(1_000)).max_summary_input_tokens == 1_000
    assert users(BoundedClient(1), max_input_tokens=1).max_summary_input_tokens == 1


@pytest.mark.parametrize("mode", ["recompact", "boundary", "fold"])
async def test_default_bounds_oldest_turns_and_replays_then_advances(mode):
    client = BoundedClient(1_000)
    strategy = users(client, summary_mode=mode)
    loaded = conversation()
    stored = deepcopy(loaded)
    originals = list(loaded)

    assert await strategy(loaded)
    assert len(client.requests) == 1
    transcript = client.requests[0][-1].text
    assert "Turn 1:" in transcript and "Turn 3:" not in transcript
    assert all(m.additional_properties.get(EXCLUDED_KEY) for m in originals[1:3])
    assert all(not m.additional_properties.get(EXCLUDED_KEY) for m in originals[3:])
    assert not originals[0].additional_properties.get(EXCLUDED_KEY)
    assert await strategy(stored)
    assert len(client.requests) == 1
    assert visible(stored) == visible(loaded)

    assert await strategy(loaded)
    assert "Turn 3:" in client.requests[-1][-1].text
    assert "Turn 7:" not in client.requests[-1][-1].text


async def test_eligible_large_band_can_make_progress_below_the_share_in_one_batch():
    client = BoundedClient(1_000)
    strategy = users(client)
    messages = conversation()
    messages.extend(
        Message("user", [f"Extra {i}: " + "u" * 1_500], message_id=f"extra{i}") for i in range(50)
    )
    assert size(messages) * strategy.min_band_share > client.limit
    assert await strategy(messages)
    assert len(client.requests) == 1


@pytest.mark.parametrize("obstacle", ["turn", "prompt", "summary_only"])
async def test_unfittable_oldest_unit_never_skips_ahead(obstacle):
    client = BoundedClient(1_000)
    strategy = users(client, min_band_share=0)
    messages = conversation()
    if obstacle == "turn":
        messages[1] = Message("user", ["x" * 8_000], message_id="large")
    elif obstacle == "prompt":
        strategy.prompt = "x" * 8_000
    else:
        messages[1] = strategy._summary_message(
            [messages[1]], [{"group_id": "old"}], "s" * 3_000, summary_id="user_summary_0"
        )
    before = visible(messages)
    assert not await strategy(messages)
    assert not client.requests
    assert visible(messages) == before


@pytest.mark.parametrize("answer", [RuntimeError("offline"), " ", "x" * 8_000])
async def test_failed_or_nonshrinking_partial_band_preserves_every_turn(answer):
    client = BoundedClient(1_000, answer)
    strategy = users(client)
    messages = conversation()
    before = visible(messages)
    assert not await strategy(messages)
    assert len(client.requests) == 1
    assert visible(messages) == before


def summaries(count=5, body=None):
    return [
        UserTurnAnchoredSummarizationCompactionStrategy._summary_message(
            [Message("user", ["source"], message_id=f"source{i}")],
            [{"group_id": f"group{i}"}],
            body if body is not None else f"Summary {i}: " + "s" * 1_500,
            summary_id=f"user_summary_{i}",
        )
        for i in range(count)
    ]


@pytest.mark.parametrize("ordinary", [False, True])
async def test_partial_fold_preserves_newer_summaries_and_replays(ordinary):
    client = BoundedClient(1_000)
    strategy = users(client, summary_mode="fold", min_band_share=0)
    messages = summaries()
    size(messages)
    stored = deepcopy(messages)
    newer = messages[2:]
    if ordinary:
        assert await strategy(messages)
        assert await strategy(stored)
    else:
        assert await strategy.fold_if_smaller(messages) == "folded"
        restored = users(client, summary_mode="fold")
        restored.restore_session_state(strategy.session_state())
        assert restored.refold(stored)
    assert len(client.requests) == 1
    assert all(not m.additional_properties.get(EXCLUDED_KEY) for m in newer)
    assert all(m in messages for m in newer)
    assert visible(stored) == visible(messages)


@pytest.mark.parametrize("ordinary", [False, True])
async def test_a_fold_needs_two_whole_summaries_to_fit(ordinary):
    client = BoundedClient(500)
    strategy = users(client, max_summary_input_tokens=500, summary_mode="fold", min_band_share=0)
    messages = summaries()
    before = visible(messages)
    size(messages)
    if ordinary:
        assert not await strategy(messages)
        assert strategy.user_passes_declined == 1
    else:
        assert await strategy.fold_if_smaller(messages) == "skipped"
    assert not client.requests
    assert visible(messages) == before


@pytest.mark.parametrize(
    ("ordinary", "share", "folded"),
    [(True, 0.1, False), (True, 0.01, True), (False, 0.1, True)],
)
async def test_partial_fold_uses_only_selected_summaries_for_profitability(ordinary, share, folded):
    client = BoundedClient(1_000)
    strategy = users(client, summary_mode="fold", min_band_share=share)
    messages = [*summaries(), Message("user", ["tail " * 2_000], message_id="tail")]
    size(messages)
    standing = strategy._observe_summaries(messages)
    assert strategy._fold_due(messages, standing)
    selected = strategy._bounded_summaries(messages, standing)
    assert len(selected) == 2
    assert strategy._fold_due(messages, selected) is (share < 0.1)
    before = visible(messages)
    stored = deepcopy(messages)

    if ordinary:
        assert await strategy(messages) is folded
        assert strategy.user_passes_declined == int(not folded)
    else:
        assert await strategy.fold_if_smaller(messages) == "folded"
    assert strategy.user_folds == int(folded)
    assert len(client.requests) == int(folded)
    if folded:
        assert "Summary 2:" not in client.requests[0][-1].text
        if ordinary:
            assert await strategy(stored)
        else:
            assert strategy.refold(stored)
        assert visible(stored) == visible(messages)
        assert len(client.requests) == 1
    else:
        assert visible(messages) == before


@pytest.mark.parametrize(
    ("mode", "limit", "count", "folded"),
    [
        ("fold", 1_000, 2, True),
        ("boundary", 1_000, 2, False),
        ("fold", 500, 2, False),
        ("fold", 1_000, 1, False),
    ],
)
async def test_oversized_user_band_can_fall_back_to_an_eligible_fold(mode, limit, count, folded):
    client = BoundedClient(limit)
    strategy = users(client, summary_mode=mode, max_summary_input_tokens=limit, min_band_share=0.1)
    oversized = Message("user", ["new turn " * 1_000], message_id="oversized")
    messages = [
        Message("user", ["head"], message_id="head"),
        *summaries(count=count),
        oversized,
        Message("user", ["tail"], message_id="tail"),
    ]
    stored = deepcopy(messages)
    before = visible(messages)
    assert await strategy(messages) is folded
    assert not oversized.additional_properties.get(EXCLUDED_KEY)
    assert strategy.user_compactions == 0
    if folded:
        assert len(client.requests) == 1
        assert client.requests[0][0].text == strategy.fold_prompt
        assert strategy.user_folds == 1
        assert strategy.user_passes_declined == 0
        assert await strategy(stored)
        assert visible(stored) == visible(messages)
        assert strategy.user_summaries_replayed == 1
        assert len(client.requests) == 1
    else:
        assert not client.requests
        assert visible(messages) == before
        assert strategy.user_passes_declined == 1


def composed(client, **kwargs):
    # These pin the max_summary_input_tokens bound; the record budget's batches have their own.
    kwargs.setdefault("record_budget_share", None)
    kwargs.setdefault("merge_prompt", "Combine the records, preserving their values.")
    kwargs.setdefault("rewrite_prompt", lambda attempt: f"Shorten the records further: {attempt}.")
    return ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy(
        tokenizer=TOKENIZER,
        tool_results=ToolResultAnchoredSummarizationCompactionStrategy(
            max_input_tokens=2_000, tokenizer=TOKENIZER
        ),
        user_turns=users(client, max_summary_input_tokens=client.limit),
        **kwargs,
    )


def records():
    messages = [build_record_message(f"Record {i}: " + "r" * 1_500) for i in range(5)]
    annotate_message_groups(messages)
    size(messages)
    return messages


async def test_record_merge_replaces_only_the_bounded_prefix_and_replays():
    client = BoundedClient(1_000)
    strategy = composed(client)
    messages = records()
    stored = deepcopy(messages)
    newer = messages[2:]
    assert await strategy._merge_records(messages)
    assert len(active_record_groups(messages)) == 4
    assert "Record 0:" in client.requests[0][-1].text
    assert "Record 2:" not in client.requests[0][-1].text
    assert all(not m.additional_properties.get(EXCLUDED_KEY) for m in newer)
    assert strategy._keep_records(stored)
    assert visible(stored) == visible(messages)
    assert len(client.requests) == 1


@pytest.mark.parametrize("legacy", [False, True])
async def test_harder_rewrite_bounds_the_request_when_merge_cannot_fit_two(legacy):
    client = BoundedClient(650)
    strategy = composed(client, harder_attempts=1)
    transcripts = remember_transcripts(strategy)
    messages = records()
    stored = deepcopy(messages)
    newer = messages[1:]
    assert not await strategy._merge_records(messages)
    assert await strategy._rewrite_records(messages, composed_module._ChainStart.take(messages))
    assert len(client.requests) == 1
    assert "Record 0:" in client.requests[0][-1].text
    assert "Record 1:" not in client.requests[0][-1].text
    assert all(not m.additional_properties.get(EXCLUDED_KEY) for m in newer)
    restored = composed(client, harder_attempts=1)
    snapshot = json.loads(json.dumps(strategy.session_state()))
    if legacy:
        entries = whole_kept_records(snapshot, transcripts)
        snapshot["kept_records"] = {entry["transcript"]: entry["text"] for entry in entries}
        snapshot["kept_record_counts"] = {
            entry["transcript"]: entry["source_count"] for entry in entries
        }
    restored.restore_session_state(snapshot)
    assert restored._keep_records(stored)
    assert visible(stored) == visible(messages)
    assert {entry["source_count"] for entry in restored.session_state()["kept_records"]} == {1}
    assert len(client.requests) == 1


async def test_oversized_record_is_retained_without_any_summary_request():
    client = BoundedClient(100)
    strategy = composed(client)
    messages = records()
    before = visible(messages)
    assert not await strategy._merge_records(messages)
    assert not await strategy._rewrite_records(messages, composed_module._ChainStart.take(messages))
    assert not client.requests
    assert visible(messages) == before


@pytest.mark.parametrize("answer", [RuntimeError("offline"), " ", "x" * 8_000])
async def test_failed_or_nonshrinking_record_merge_keeps_every_record(answer):
    client = BoundedClient(1_000, answer)
    strategy = composed(client)
    messages = records()
    before = visible(messages)
    assert not await strategy._merge_records(messages)
    assert len(client.requests) == 1
    assert visible(messages) == before


def test_large_prefix_selection_avoids_quadratic_tokenization():
    class CountingTokenizer:
        def __init__(self):
            self.calls = 0

        def count_tokens(self, text):
            self.calls += 1
            return len(text)

    tokenizer = CountingTokenizer()
    items = ["x" * 100] * 10_000
    selected = bounded_prefix(
        items, render="\n".join, prompt="instructions", tokenizer=tokenizer, limit=400_000
    )
    assert 3_900 < len(selected) < 4_000
    assert tokenizer.calls < 100
    assert len("instructions") + len("\n".join(selected)) <= 400_000


def test_nonmonotonic_tokenizer_finds_a_prefix_after_an_oversized_first_item():
    class NonmonotonicTokenizer:
        def count_tokens(self, text):
            body = json.loads(text)["contents"][0]["text"]
            return 1 if body in {"instructions", "abc"} else 100

    assert bounded_prefix(
        list("abcd"),
        render="".join,
        prompt="instructions",
        tokenizer=NonmonotonicTokenizer(),
        limit=10,
    ) == list("abc")


@pytest.mark.parametrize("kind", ["fold", "merge", "batch", "rewrite", "recompact"])
async def test_nonmonotonic_counts_respect_each_operations_minimum_prefix(kind):
    class NonmonotonicTokenizer:
        def count_tokens(self, text):
            payload = json.loads(text)
            body = payload["contents"][0]["text"]
            if payload["role"] == "system":
                return 1
            if body.startswith("1. "):
                fitting = {3} if kind == "rewrite" else {1, 3}
                return 10 if len(body.splitlines()) in fitting else 10_000
            return TOKENIZER.count_tokens(text)

    client = BoundedClient(10_000)
    strategy = users(client, max_summary_input_tokens=1_000, min_band_share=0)
    strategy.tokenizer = NonmonotonicTokenizer()
    if kind == "fold":
        messages = summaries()
        size(messages)
        assert await strategy.fold_if_smaller(messages) == "folded"
    elif kind == "recompact":
        messages = conversation()
        messages[1] = summaries()[0]
        assert await strategy(messages)
    else:
        chain = composed(client, record_budget_share=0.5 if kind == "batch" else None)
        # This tokenizer counts a pair far past the cap and a triple under it.
        chain.run_past_limit_factor = None
        chain.user_turns = strategy
        chain.tokenizer = strategy.tokenizer
        messages = records()
        if kind in {"merge", "batch"}:
            assert await chain._merge_records(messages)
        else:
            assert await chain._rewrite_records(
                messages, composed_module._ChainStart.take(messages)
            )
    assert len(client.requests) == 1
    assert len(client.requests[0][-1].text.splitlines()) == 3
    annotate_token_counts(client.requests[0], tokenizer=strategy.tokenizer, force_retokenize=True)
    assert included_token_count(client.requests[0]) <= 1_000


@pytest.mark.parametrize("mode", ["boundary", "fold"])
@pytest.mark.parametrize("remembered_requests", [1, 8])
async def test_identical_user_chunks_get_distinct_ids_and_replay_the_latest(
    mode, remembered_requests
):
    client = BoundedClient(1_000)
    strategy = users(
        client, summary_mode=mode, min_band_share=0, remembered_requests=remembered_requests
    )
    messages = [Message("user", ["u" * 1_500], message_id=f"u{i}") for i in range(8)]
    stored = deepcopy(messages)
    for index in range(3):
        assert await strategy(messages)
        ids = [message.message_id for message in messages]
        assert len(ids) == len(set(ids))
        assert (strategy.user_compactions, strategy.user_summaries_replayed) == (index + 1, index)
        assert await strategy(stored)
        assert visible(stored) == visible(messages)
    assert strategy.user_summaries_replayed == 3
    assert len(client.requests) == 1


async def test_refold_never_uses_its_own_output_as_a_source(monkeypatch):
    body = "same summary " * 100
    client = BoundedClient(2_000, body)
    strategy = users(client, max_summary_input_tokens=2_000, summary_mode="fold")

    def summary(index):
        return strategy._summary_message(
            [Message("user", ["source"], message_id=f"source{index}")],
            [{"group_id": f"source_group{index}"}],
            body,
            summary_id=f"user_summary_{index}",
        )

    messages = [summary(0), summary(1)]
    size(messages)
    assert await strategy.fold_if_smaller(messages) == "folded"
    messages.append(summary(2))
    size(messages)
    before = visible(messages)

    def reject_self_reference(*args):
        pytest.fail("a standing fold output must not be replayed over itself")

    monkeypatch.setattr(strategy, "_apply_fold", reject_self_reference)
    assert not strategy.refold(messages)
    assert visible(messages) == before
    assert len(client.requests) == 1


@pytest.mark.parametrize("remembered_requests", [1, 32])
async def test_repeated_partial_folds_with_identical_bodies_replay_in_order(remembered_requests):
    body = "same summary " * 100
    client = BoundedClient(1_000, body)
    strategy = users(
        client,
        max_summary_input_tokens=1_000,
        summary_mode="fold",
        remembered_requests=remembered_requests,
    )
    messages = summaries(count=15, body=body)
    size(messages)
    stored = deepcopy(messages)
    for _ in range(12):
        assert await strategy.fold_if_smaller(messages) == "folded"
    assert len(visible(messages)) == 3
    assert (strategy.user_folds, strategy.user_summaries_replayed) == (12, 0)
    restored = users(client, max_summary_input_tokens=1_000, summary_mode="fold")
    restored.restore_session_state(json.loads(json.dumps(strategy.session_state(), sort_keys=True)))
    assert restored.refold(stored)
    assert visible(stored) == visible(messages)
    assert not restored.refold(stored)
    assert not restored.refold(project_included_messages(stored))
    assert len(client.requests) == 1


async def test_identical_fold_requests_replay_the_latest_id_with_a_larger_memory():
    body = "same summary " * 100
    client = BoundedClient(1_000, body)
    strategy = users(
        client, max_summary_input_tokens=1_000, summary_mode="fold", remembered_requests=8
    )
    messages = summaries(body=body)
    size(messages)
    stored = deepcopy(messages)
    for _ in range(3):
        assert await strategy.fold_if_smaller(messages) == "folded"
        assert await strategy.fold_if_smaller(stored) == "folded"
        assert visible(stored) == visible(messages)
    assert (strategy.user_folds, strategy.user_summaries_replayed) == (3, 3)
    assert len(client.requests) == 1


@pytest.mark.parametrize("kind", ["fold", "record"])
@pytest.mark.parametrize("legacy", [False, True])
async def test_partial_replay_renders_only_saved_prefix_sizes(kind, legacy, monkeypatch):
    body = "same summary " * 100
    client = BoundedClient(1_000, body)
    strategy = users(client, summary_mode="fold") if kind == "fold" else composed(client)
    transcripts = {} if kind == "fold" else remember_transcripts(strategy)
    messages = (
        summaries(count=48, body=body)
        if kind == "fold"
        else [build_record_message(f"Record {index}: {body}") for index in range(48)]
    )
    annotate_message_groups(messages)
    size(messages)
    stored = deepcopy(messages)
    original_history = deepcopy(messages)
    for _ in range(32):
        if isinstance(strategy, UserTurnAnchoredSummarizationCompactionStrategy):
            assert await strategy.fold_if_smaller(messages) == "folded"
        else:
            assert await strategy._merge_records(messages)
    assert len(visible(messages)) == 16
    snapshot = json.loads(json.dumps(strategy.session_state(), sort_keys=True))
    if legacy:
        if kind == "fold":
            snapshot.pop("kept_fold_counts", None)
        else:
            snapshot["kept_records"] = {
                entry["transcript"]: entry["text"]
                for entry in whole_kept_records(snapshot, transcripts)
            }
    restored = users(client, summary_mode="fold") if kind == "fold" else composed(client)
    restored.restore_session_state(snapshot)
    rendered = []
    module = users_module if kind == "fold" else composed_module
    name = "_format_turns" if kind == "fold" else "_transcript"
    original = getattr(module, name)

    def counted(*args, **kwargs):
        rendered.append(len(args[0] if kind == "fold" else args[1]))
        return original(*args, **kwargs)

    monkeypatch.setattr(module, name, counted)
    requests = len(client.requests)
    replay = (
        restored.refold
        if isinstance(restored, UserTurnAnchoredSummarizationCompactionStrategy)
        else restored._keep_records
    )
    assert replay(stored)
    assert visible(stored) == visible(messages)
    if not legacy:
        assert max(rendered) == 2
        assert len(rendered) <= 33
    assert not replay(stored)
    assert len(client.requests) == requests
    state = restored.session_state()
    counts = (
        set(state["kept_fold_counts"].values())
        if kind == "fold"
        else {entry["source_count"] for entry in state["kept_records"]}
    )
    assert counts == {2}
    rendered.clear()
    assert replay(original_history)
    assert visible(original_history) == visible(messages)
    assert max(rendered) == 2
    assert len(rendered) <= 33


@pytest.mark.parametrize("counts", [(1, 2), (2, 1)])
async def test_record_replay_preserves_colliding_transcripts_with_different_counts(counts):
    client = BoundedClient(1_000)
    strategy = composed(client)
    first, second = "a" * 400, "b" * 400
    transcripts = []
    histories = []
    for count in counts:
        bodies = [f"{first}\n2. {second}"] if count == 1 else [first, second]
        messages = [build_record_message(body) for body in bodies]
        annotate_message_groups(messages)
        size(messages)
        groups = active_record_groups(messages)
        transcript = composed_module._transcript(messages, groups)
        transcripts.append(transcript)
        stored = deepcopy(messages)
        client.answer = f"Kept {count} source records."
        assert (
            await strategy._consolidate(
                messages, groups, prompt=strategy.merge_prompt, transcript=transcript
            )
            == "accepted"
        )
        histories.append((stored, visible(messages)))
    assert transcripts[0] == transcripts[1]

    restored = composed(client)
    restored.restore_session_state(json.loads(json.dumps(strategy.session_state(), sort_keys=True)))
    for stored, expected in histories:
        assert restored._keep_records(stored)
        assert visible(stored) == expected
        assert not restored._keep_records(stored)
    assert len(client.requests) == 2


@pytest.mark.parametrize("operation", ["merge", "rewrite"])
@pytest.mark.parametrize("legacy", [False, True])
async def test_refusal_does_not_cross_colliding_record_counts(operation, legacy):
    first, second, third = "a" * 100, "b" * 100, "c" * 100
    fewer = [build_record_message(body) for body in [first, f"{second}\n3. {third}"]]
    more = [build_record_message(body) for body in [first, second, third]]
    for messages in (fewer, more):
        annotate_message_groups(messages)
        size(messages)
    transcript = composed_module._transcript(fewer, active_record_groups(fewer))
    assert transcript == composed_module._transcript(more, active_record_groups(more))
    lower, upper = size(fewer), size(more)
    assert lower < upper
    answer = next(
        "x" * count
        for count in range(1, upper * 4)
        if lower <= size([build_record_message("x" * count)]) < upper
    )
    client = BoundedClient(10_000, answer)
    strategy = composed(client, harder_attempts=1)

    async def attempt(chain, messages):
        if operation == "merge":
            return await chain._merge_records(messages)
        return await chain._rewrite_records(messages, composed_module._ChainStart.take(messages))

    assert not await attempt(strategy, fewer)
    assert len(client.requests) == 1
    snapshot = json.loads(json.dumps(strategy.session_state()))
    if legacy:
        snapshot["refused_merges"] = [transcript] if operation == "merge" else []
        snapshot["refused_rewrites"] = {transcript: 1} if operation == "rewrite" else {}
    restored = composed(client, harder_attempts=1)
    restored.restore_session_state(snapshot)
    assert not await attempt(restored, fewer)
    assert len(client.requests) == 1 + int(legacy)
    assert await attempt(restored, more)
    assert len(client.requests) == 2 + int(legacy)


async def test_chunked_band_covers_every_eligible_turn_and_replays():
    client = BoundedClient(1000)
    strategy = users(client, summary_input_policy="chunk", max_summary_input_tokens=1000)
    messages = conversation()
    stored = deepcopy(messages)
    originals = list(messages)
    assert await strategy(messages)
    maps = [request[-1].text for request in client.requests if request[0].text == strategy.prompt]
    for index in range(1, 6):
        assert sum(f"Turn {index}:" in text for text in maps) == 1
        assert originals[index].additional_properties[EXCLUDED_KEY]
    assert len(client.requests) > len(maps), "partials are merged"
    count = len(client.requests)
    assert await strategy(stored)
    assert len(client.requests) == count
    assert visible(messages) == visible(stored)


async def test_growing_band_reuses_closed_chunks_even_after_restore():
    client = BoundedClient(1000)
    strategy = users(client, summary_input_policy="chunk", max_summary_input_tokens=1000)
    assert await strategy(conversation())
    first_maps = [r[-1].text for r in client.requests if r[0].text == strategy.prompt]
    state = json.loads(json.dumps(strategy.session_state()))
    next_client = BoundedClient(1000)
    restored = users(next_client, summary_input_policy="chunk", max_summary_input_tokens=1000)
    restored.restore_session_state(state)
    growing = conversation() + [Message("user", ["new turn " + "u" * 1500], message_id="u8")]
    assert await restored(growing)
    next_maps = [r[-1].text for r in next_client.requests if r[0].text == restored.prompt]
    assert all(text not in next_maps for text in first_maps[:-1])
    assert len(next_maps) == 1


async def test_chunking_refuses_an_oversized_single_turn_without_truncation():
    client = BoundedClient(350)
    strategy = users(client, summary_input_policy="chunk", max_summary_input_tokens=350)
    messages = conversation()
    before = visible(messages)
    assert not await strategy(messages)
    assert not client.requests
    assert visible(messages) == before
    assert strategy.user_summary_failures == 1


async def test_chunk_merge_makes_bounded_progress_through_multiple_levels():
    client = BoundedClient(140, answer="fact123 " * 12)
    strategy = users(
        client,
        summary_input_policy="chunk",
        max_summary_input_tokens=140,
        prompt="Summarize.",
        fold_prompt="Merge.",
    )
    units = [f"{i}. " + "x" * 240 for i in range(12)]
    answer = await strategy._summarize("\n".join(units), prompt=strategy.prompt, units=units)
    assert answer == client.answer.strip()
    maps = [r for r in client.requests if r[0].text == "Summarize."]
    merges = [r for r in client.requests if r[0].text == "Merge."]
    assert len(maps) == 12
    assert len(merges) >= 3


async def test_unmergeable_partials_leave_the_source_intact_and_fail_once():
    client = BoundedClient(140, answer="x" * 240)
    strategy = users(
        client,
        summary_input_policy="chunk",
        max_summary_input_tokens=140,
        prompt="Summarize.",
        fold_prompt="Merge.",
    )
    units = [f"{i}. " + "u" * 300 for i in range(3)]
    assert await strategy._summarize("\n".join(units), prompt=strategy.prompt, units=units) is None
    assert strategy.user_summary_failures == 1
    assert len(client.requests) == 3


async def test_chunk_deadline_and_cooldown_cover_the_whole_pass():
    class HangingClient(BoundedClient):
        async def get_response(self, messages, **kwargs):
            if self.requests:
                await asyncio.Event().wait()
            return await super().get_response(messages, **kwargs)

    client = HangingClient(1000)
    strategy = users(
        client,
        summary_input_policy="chunk",
        max_summary_input_tokens=1000,
        summary_timeout_seconds=0.01,
        max_consecutive_summary_failures=1,
        summary_backoff_seconds=60,
    )
    messages = conversation()
    before = visible(messages)
    assert not await strategy(messages)
    assert visible(messages) == before
    assert strategy.user_summary_failures == 1
    assert not await strategy(messages)
    assert strategy.user_summary_failures == 1
    assert strategy.user_summary_skips == 1


@pytest.mark.parametrize("failure", ["empty", "length", "exception"])
async def test_summary_options_retry_once_and_stay_disabled(failure):
    class OptionsClient(BoundedClient):
        def __init__(self):
            super().__init__(1000)
            self.options = []

        async def get_response(self, messages, **kwargs):
            options = kwargs.get("options", {})
            self.options.append(dict(options))
            if options:
                if failure == "exception":
                    raise ValueError("unsupported options")
                return ChatResponse(
                    messages=Message("assistant", [""]),
                    finish_reason="length" if failure == "length" else None,
                )
            return await super().get_response(messages, **kwargs)

    client = OptionsClient()
    strategy = users(client, summary_options={"max_tokens": 10}, retry_without_summary_options=True)
    assert await strategy._summarize("user text", prompt="Summarize.")
    assert await strategy._summarize("more text", prompt="Summarize.")
    assert client.options == [{"max_tokens": 10}, {}, {}]
    assert strategy.user_summary_failures == 0


async def test_summary_options_failure_without_retry_is_one_failure():
    class RefusingClient:
        async def get_response(self, messages, **kwargs):
            raise ValueError("unsupported")

    strategy = users(RefusingClient(), summary_options={"max_tokens": 10})
    assert await strategy._summarize("text", prompt="Summarize.") is None
    assert strategy.user_summary_failures == 1


@pytest.mark.parametrize("operation", ["merge", "rewrite"])
@pytest.mark.parametrize("failure", [None, "empty", "exception", "cancel"])
@pytest.mark.parametrize("retry", [False, True])
async def test_consolidation_shares_summary_options_and_retirement(operation, failure, retry):
    class OptionsClient(BoundedClient):
        def __init__(self):
            super().__init__(1000 if operation == "merge" else 650)
            self.options = []

        async def get_response(self, messages, **kwargs):
            options = kwargs.get("options", {})
            self.options.append(dict(options))
            if options and failure:
                if failure == "cancel":
                    raise asyncio.CancelledError
                if failure == "exception":
                    raise ValueError("unsupported options")
                return ChatResponse(messages=Message("assistant", [""]))
            return await super().get_response(messages, **kwargs)

    client = OptionsClient()
    strategy = composed(client, harder_attempts=1)
    strategy.user_turns.summary_options = {"max_tokens": 1_000, "reasoning_effort": "low"}
    strategy.user_turns.retry_without_summary_options = retry
    messages = records()
    original = visible(messages)

    async def consolidate():
        if operation == "merge":
            return await strategy._merge_records(messages)
        return await strategy._rewrite_records(messages, composed_module._ChainStart.take(messages))

    configured = dict(strategy.user_turns.summary_options)
    if failure == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await consolidate()
        assert client.options == [configured]
        assert not strategy.user_turns._summary_options_disabled
        assert visible(messages) == original
        return
    succeeds = failure is None or retry
    assert await consolidate() == succeeds
    assert strategy.record_summary_failures == (0 if succeeds else 1)
    if not succeeds:
        assert client.options == [configured]
        assert visible(messages) == original
        return
    assert await strategy.user_turns._summarize("More user material.", prompt="Summarize.")
    if failure:
        assert client.options == [configured, {}, {}]
    else:
        assert client.options == [configured, configured]


@pytest.mark.parametrize("min_items", [1, 2])
def test_a_prefix_is_the_same_on_any_list_that_keeps_the_items_its_extent_names(min_items):
    """However a list goes on past the items an extent names, it gets the same prefix."""

    def select(fitting):
        class PatternTokenizer:
            def count_tokens(self, text):
                body = json.loads(text)["contents"][0]["text"]
                return 1 if body == "instructions" or fitting[int(body) - 1] else 100

        return bounded_prefix_extent(
            list(range(len(fitting))),
            render=lambda prefix: str(len(prefix)),
            prompt="instructions",
            tokenizer=PatternTokenizer(),
            limit=10,
            min_items=min_items,
        )

    decided = ended = 0
    for length in range(1, 9):
        for fitting in itertools.product((False, True), repeat=length):
            prefix, extent = select(fitting)
            if extent is None:
                ended += 1
                continue
            decided += 1
            assert len(prefix) <= extent <= length
            for longer in range(extent, extent + 4):
                for rest in itertools.product((False, True), repeat=longer - extent):
                    assert len(select(fitting[:extent] + rest)[0]) == len(prefix), (fitting, rest)
    assert decided > ended > 0, "the premise: most prefixes are decided short of the end"


@pytest.mark.parametrize("cooperative", [False, True])
@pytest.mark.parametrize("min_items", [1, 2])
async def test_async_prefix_search_keeps_the_same_prefix_and_extent(cooperative, min_items):
    for length in range(7):
        for fitting in itertools.product((False, True), repeat=length):

            class PatternTokenizer:
                def count_tokens(self, text):
                    body = json.loads(text)["contents"][0]["text"]
                    return 1 if body == "instructions" or fitting[int(body) - 1] else 100

            items = list(range(length))
            tokenizer = PatternTokenizer()
            expected = bounded_prefix_extent(
                items,
                render=lambda prefix: str(len(prefix)),
                prompt="instructions",
                tokenizer=tokenizer,
                limit=10,
                min_items=min_items,
            )
            assert (
                await async_bounded_prefix_extent(
                    items,
                    render=lambda prefix: str(len(prefix)),
                    prompt="instructions",
                    tokenizer=tokenizer,
                    limit=10,
                    min_items=min_items,
                    cooperative=cooperative,
                )
                == expected
            )
