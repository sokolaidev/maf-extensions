"""Bound record reduction without losing accepted work, values or cancellation."""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
from typing import Any

import pytest
from agent_framework import (
    CharacterEstimatorTokenizer,
    ChatResponse,
    Content,
    Message,
    UsageDetails,
)
from test_record_budget import (
    _VALUE,
    _body,
    _CountingTokenizer,
    _history,
    _record_pair,
    _record_size,
    _sent,
    _sent_text,
    _sent_values,
    _size,
    _strategy,
    _Summarizer,
    _values,
)
from test_summary_input import summaries

from maf_compaction import DEFAULT_CHAIN_SECONDS, CompactionBudgetExceeded
from maf_compaction import _composed as composed_module
from maf_compaction._composed import (
    ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
    _numbered_records,
)
from maf_compaction._summary_input import summary_input_tokens
from maf_compaction._toolsummary import RECORD_TOOLS_KEY

pytestmark = pytest.mark.anyio


def _batch_size(body: str) -> int:
    return len(re.findall(r"^\d+\. ", body, re.MULTILINE))


@pytest.mark.parametrize("seconds", [0, -1, float("inf"), float("nan"), True])
def test_invalid_chain_seconds_are_refused(seconds: float) -> None:
    original = _strategy(_Summarizer(), budget=1000)
    with pytest.raises(ValueError, match="chain_seconds"):
        ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy(
            tokenizer=original.tokenizer,
            tool_results=original.tool_results,
            user_turns=original.user_turns,
            chain_seconds=seconds,
        )


@pytest.mark.parametrize("depth", [-1, True, 1.5])
def test_invalid_split_depth_is_refused(depth: Any) -> None:
    original = _strategy(_Summarizer(), budget=1000)
    with pytest.raises(ValueError, match="record_merge_split_depth"):
        ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy(
            tokenizer=original.tokenizer,
            tool_results=original.tool_results,
            user_turns=original.user_turns,
            record_merge_split_depth=depth,
        )


@pytest.mark.parametrize("tokens", [0, -1, True, 1.5])
def test_invalid_record_request_input_tokens_are_refused(tokens: Any) -> None:
    original = _strategy(_Summarizer(), budget=1000)
    with pytest.raises(ValueError, match="record_request_input_tokens"):
        ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy(
            tokenizer=original.tokenizer,
            tool_results=original.tool_results,
            user_turns=original.user_turns,
            record_request_input_tokens=tokens,
        )


def test_the_record_request_input_limit_replaces_the_output_cap() -> None:
    """Set, it bounds merge requests whatever the output cap, and never past the input limit."""
    strategy = _strategy(_Summarizer(), budget=100_000, share=0.25, cap=1_200)
    assert strategy._record_request_limit() == 1_200, "the premise: the output cap bounds it"

    strategy.record_request_input_tokens = 2_400
    assert strategy._record_request_limit() == 2_400
    strategy.user_turns._summary_options_disabled = True
    assert strategy._record_request_limit() == 2_400, "retired options do not change it"
    strategy.record_request_input_tokens = strategy.user_turns.max_summary_input_tokens + 1
    assert strategy._record_request_limit() == strategy.user_turns.max_summary_input_tokens


async def test_records_over_the_output_cap_merge_within_the_request_input_limit() -> None:
    """A pair the output cap alone would refuse merges once the request has its own limit."""
    messages = _history(2)
    pair = len(_numbered_records([_body(0), _body(1)])) // 4
    for cap, merged in ((pair // 2, False), (pair // 2, True)):
        summarizer = _Summarizer(
            merge=lambda body: " ".join(_VALUE.findall(body)) or "Lookup succeeded."
        )
        strategy = _strategy(summarizer, budget=100_000, share=0.001, cap=cap)
        if merged:
            strategy.record_request_input_tokens = 4 * pair
        assert await strategy._merge_batches(copy.deepcopy(messages), None, 0.001) is merged
        assert bool(summarizer.merges) is merged


def _tool_then_record(index: int, tool: str, body: str | None = None) -> list[Message]:
    """A call of ``tool`` and its result, then the record the model wrote of it."""
    return [
        Message(
            role="assistant",
            contents=[Content.from_function_call(call_id=f"t{index}", name=tool, arguments={})],
            message_id=f"t{index}_call",
        ),
        Message(
            role="tool",
            contents=[Content.from_function_result(call_id=f"t{index}", result=f"{tool} output")],
            message_id=f"t{index}_res",
        ),
        *_record_pair(index, body=body),
    ]


def _tooled_history(tools: list[str]) -> list[Message]:
    messages = _history(0)
    closing = messages.pop()
    for index, tool in enumerate(tools):
        messages += _tool_then_record(index, tool)
    return [*messages, closing]


@pytest.mark.parametrize(
    ("same_tool_first", "expected"),
    [(True, [[0, 1], [2, 3, 4]]), (False, [[0, 1, 2, 3, 4]])],
)
async def test_records_of_the_same_tool_merge_apart_from_their_neighbours(
    same_tool_first: bool, expected: list[list[int]]
) -> None:
    """Three Learn records merge into one, and the two records before them into another."""
    messages = _tooled_history(
        ["file_write", "file_read", "docs_search", "docs_search", "docs_search"]
    )
    summarizer = _Summarizer()
    strategy = _strategy(summarizer, budget=100_000, share=0.001, cap=None)
    strategy.merge_same_tool_first = same_tool_first

    assert await strategy._merge_batches(messages, None, 0.001)

    merged = [
        sorted(int(index) for index in re.findall(r"lookup_(\d+) ", body))
        for body in summarizer.merges
    ]
    assert merged == expected


async def test_a_record_no_merge_may_take_still_ends_what_the_record_before_it_covered() -> None:
    """A held write record keeps its call off the first search record, so the searches merge."""
    messages = _tooled_history(
        ["file_read", "file_write", "docs_search", "docs_search", "docs_search"]
    )
    (held,) = (message for message in messages if message.message_id == "rec1_res")
    held.contents[0].additional_properties = {"note": "kept as written"}
    summarizer = _Summarizer()
    strategy = _strategy(summarizer, budget=100_000, share=0.001, cap=None)

    assert await strategy._merge_batches(messages, None, 0.001)

    merged = [
        sorted(int(index) for index in re.findall(r"lookup_(\d+) ", body))
        for body in summarizer.merges
    ]
    assert merged == [[2, 3, 4]]


async def test_a_sweep_merges_across_same_tool_runs_when_none_of_them_can_merge() -> None:
    """Two search records too large to share a request, then a write: the second search and the
    write fit, so they merge rather than nothing."""
    large = _body(0) + " and its full listing" * 200
    messages = _history(0)
    closing = messages.pop()
    for index, tool in enumerate(["docs_search", "docs_search", "file_write"]):
        messages += _tool_then_record(
            index,
            tool,
            None if tool == "file_write" else large.replace("lookup_0", f"lookup_{index}"),
        )
    messages.append(closing)
    summarizer = _Summarizer()
    strategy = _strategy(summarizer, budget=1_000_000, share=0.001, cap=None)
    fits = summary_input_tokens(
        strategy.merge_prompt,
        _numbered_records([large.replace("lookup_0", "lookup_1"), _body(2)]),
        tokenizer=strategy.tokenizer,
    )
    strategy.record_request_input_tokens = fits

    assert await strategy._merge_batches(messages, None, 0.001)

    merged = [
        sorted(int(index) for index in re.findall(r"lookup_(\d+) ", body))
        for body in summarizer.merges
    ]
    assert merged == [[1, 2]]


async def test_a_record_merged_across_a_held_one_keeps_what_both_sources_covered() -> None:
    """Read and search merge past a held write; the merged record still covers the read, so it
    does not join the search records written after it."""
    messages = _tooled_history(["file_read", "file_write", "docs_search"])
    (held,) = (message for message in messages if message.message_id == "rec1_res")
    held.contents[0].additional_properties = {"note": "kept as written"}
    summarizer = _Summarizer()
    strategy = _strategy(summarizer, budget=100_000, share=0.001, cap=None)

    assert await strategy._merge_batches(messages, None, 0.001)
    (written,) = (m for m in messages if RECORD_TOOLS_KEY in m.additional_properties)
    assert written.additional_properties[RECORD_TOOLS_KEY] == ["docs_search", "file_read"]

    closing = messages.pop()
    for index in (3, 4):
        messages += _tool_then_record(index, "docs_search")
    messages.append(closing)
    assert await strategy._merge_batches(messages, None, 0.001)

    assert _batch_size(summarizer.merges[-1]) == 2, "only the two search records"


def _tool_pairs(pairs: int, body: Any) -> list[Message]:
    """Records in same-tool pairs, ``body(index)`` each, then the closing turn."""
    messages = _history(0)
    closing = messages.pop()
    for index in range(2 * pairs):
        messages += _tool_then_record(index, f"tool_{index // 2}", body(index))
    return [*messages, closing]


async def test_a_sweep_spends_one_probe_budget_with_same_tool_runs() -> None:
    """Pairs that fit alone and never together: one sweep renders no more than its limit allows,
    with the runs and the batches across them searched by the same probes."""
    tokenizer = _CountingTokenizer()
    pairs = composed_module._MAX_BATCH_PROBES
    messages = _tool_pairs(pairs, lambda index: _body(index) + " and its full listing" * 115)
    budget = _record_size(copy.deepcopy(messages)) - 200
    strategy = _strategy(_Summarizer(), budget=budget, share=0.25, tokenizer=tokenizer)

    assert not await strategy._merge_batches(messages, None, 0.25), "no two records fit"

    records = 2 * pairs
    assert tokenizer.transcripts <= records + composed_module._MAX_BATCH_PROBES, (
        f"{tokenizer.transcripts} transcripts rendered"
    )


async def test_sweeps_restored_between_them_reach_a_batch_across_same_tool_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exhaustive search over same-tool pairs that never fit inside: each sweep goes on from where
    the last stopped, until the pair that fits across two runs is merged.

    With eight probes a sweep, the scan from the first record is cut off on every sweep, so the
    search state one sweep leaves must be the state the next one resumes.
    """
    monkeypatch.setattr(composed_module, "_MAX_BATCH_PROBES", 8)
    small = _body
    large = lambda index: _body(index) + " and its full listing" * 18  # noqa: E731
    front = 6
    # Large then small, small then large: each run's pair is over the limit, the two smalls
    # across the last boundary fit.
    sizes = ["large"] * (2 * front) + ["large", "small", "small", "large"]
    messages = _history(0)
    closing = messages.pop()
    for index, size in enumerate(sizes):
        messages += _tool_then_record(
            index, f"tool_{index // 2}", (large if size == "large" else small)(index)
        )
    messages.append(closing)
    summarizer = _Summarizer()
    strategy = _strategy(summarizer, budget=1_000_000, share=0.001, cap=None)
    limit = summary_input_tokens(
        strategy.merge_prompt,
        _numbered_records([small(0), small(1)]),
        tokenizer=strategy.tokenizer,
    )

    def configured(target: Any) -> Any:
        target.run_past_limit_factor = None
        target.record_request_input_tokens = limit
        return target

    strategy = configured(strategy)
    for _ in range(60):
        if await strategy._merge_batches(messages, None, 0.001):
            break
        restored = configured(_strategy(summarizer, budget=1_000_000, share=0.001, cap=None))
        restored.restore_session_state(json.loads(json.dumps(strategy.session_state())))
        strategy = restored

    (merged,) = summarizer.merges
    smalls = [2 * front + 1, 2 * front + 2]
    assert sorted(int(index) for index in re.findall(r"lookup_(\d+) ", merged)) == smalls


class _TripleFitsTokenizer(CharacterEstimatorTokenizer):
    """Count a record request by its records alone: one 100, two 1,200, three 900."""

    def count_tokens(self, text: str) -> int:
        payload = json.loads(text) if text.startswith("{") else None
        if payload is None:
            return super().count_tokens(text)
        if payload.get("role") == "system":
            return 0
        body = (payload.get("contents") or [{}])[0].get("text") or ""
        if payload.get("role") == "user" and body.startswith("1. "):
            records = len(re.findall(r"^\d+\. ", body, flags=re.MULTILINE))
            return {1: 100, 2: 1_200, 3: 900}.get(records, 100_000)
        return super().count_tokens(text)


async def test_a_batch_cut_back_to_its_run_is_checked_against_the_request_limit() -> None:
    """The search takes a triple that fits; cut back to its same-tool pair it would not, so the
    pair is not sent, and the triple is merged as the batch across runs."""
    messages = _tooled_history(["docs_search", "docs_search", "file_write"])
    tokenizer = _TripleFitsTokenizer()
    summarizer = _Summarizer()
    strategy = _strategy(summarizer, budget=1_000_000, share=0.001, cap=None, tokenizer=tokenizer)
    strategy.run_past_limit_factor = 2.0
    strategy.record_request_input_tokens = 1_000

    assert await strategy._merge_batches(messages, None, 0.001)

    (merged,) = summarizer.merges
    assert _batch_size(merged) == 3, "the triple, not the pair over the limit"


async def test_a_merged_run_merges_with_its_neighbours_on_a_later_sweep() -> None:
    """Once a same-tool run is one record, it has no same-tool neighbour left to wait for."""
    messages = _tooled_history(["file_write", "docs_search", "docs_search"])
    summarizer = _Summarizer()
    strategy = _strategy(summarizer, budget=100_000, share=0.001, cap=None)

    assert await strategy._merge_batches(messages, None, 0.001)
    assert [sorted(re.findall(r"lookup_(\d+) ", body)) for body in summarizer.merges] == [
        ["1", "2"]
    ]
    assert await strategy._merge_batches(messages, None, 0.001)
    assert len(summarizer.merges) == 2
    assert "lookup_0 " in summarizer.merges[1], "the write's record merged with the Learn one"


def test_same_tool_runs_split_the_records_into_segments() -> None:
    learn, write, read = frozenset({"docs_search"}), frozenset({"file_write"}), frozenset({"read"})
    assert composed_module._same_tool_segment_ends([write, read, learn, learn, learn]) == [
        2,
        2,
        5,
        5,
        5,
    ]
    assert composed_module._same_tool_segment_ends([learn, learn, write, learn, learn]) == [
        2,
        2,
        3,
        5,
        5,
    ]
    assert composed_module._same_tool_segment_ends([frozenset()] * 3) == [3, 3, 3]


async def test_lossy_parent_retries_halves_and_replays_both_accepted_children() -> None:
    summarizer = _Summarizer(
        merge=lambda body: (
            _VALUE.findall(body)[0]
            if _batch_size(body) > 2
            else " ".join(sorted(set(_VALUE.findall(body))))
        )
    )
    messages = _history(4)
    original = copy.deepcopy(messages)
    strategy = _strategy(summarizer, budget=_record_size(messages) - 200, share=0.01, cap=None)
    assert strategy.chain_seconds == DEFAULT_CHAIN_SECONDS == 30
    strategy.user_turns.max_summary_input_tokens = 10_000

    await strategy(messages)

    assert [_batch_size(body) for body in summarizer.merges] == [4, 2, 2]
    assert strategy.records_merged == 2
    assert _sent_values(messages) == {value for i in range(4) for value in _values(i)}
    restored = _strategy(summarizer, budget=100_000, cap=None)
    restored.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    await restored(original)
    assert _sent(original) == _sent(messages)
    assert len(summarizer.requests) == 3


async def test_refused_children_are_remembered_through_restore_and_split_depth_is_bounded() -> None:
    summarizer = _Summarizer(merge=lambda body: _VALUE.findall(body)[0])
    messages = _history(16)
    strategy = _strategy(summarizer, budget=_record_size(messages) - 200, share=0.01, cap=None)
    await strategy(messages)
    assert [_batch_size(body) for body in summarizer.merges] == [16, 8, 4, 4, 8, 4, 4]
    restored = _strategy(summarizer, budget=100_000, cap=None)
    restored.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    await restored._merge_batches(messages, None, 0.001)
    assert len(summarizer.merges) == 7
    assert restored.record_merges_skipped == 7


#: Every value the records of ``_history`` hold: their lookup names and their codes.
_KEPT = re.compile(r"lookup_\d+|VAL-\d{3}-\d")


class _CutOff(_Summarizer):
    """Answers a merge of more than two records as cut off at the output limit."""

    async def get_response(self, messages: list[Message], **kwargs: Any) -> ChatResponse:
        response = await super().get_response(messages, **kwargs)
        response.finish_reason = "length" if _batch_size(self.merges[-1]) > 2 else "stop"
        response.usage_details = UsageDetails(
            input_token_count=500,
            output_token_count=100,
            reasoning_output_token_count=80,
        )
        return response


async def test_truncated_answer_that_keeps_enough_values_is_accepted_without_its_cut_word(
    caplog: pytest.LogCaptureFixture,
) -> None:
    summarizer = _CutOff(merge=lambda body: " ".join(sorted(set(_KEPT.findall(body)))) + " VAL-00")
    messages = _history(4)
    values = {value for index in range(4) for value in _values(index)}
    strategy = _strategy(summarizer, budget=_record_size(messages) - 200, share=0.01, cap=None)
    strategy.user_turns.max_summary_input_tokens = 10_000
    with caplog.at_level(logging.INFO, logger="maf_compaction._composed"):
        await strategy(messages)
    assert [_batch_size(body) for body in summarizer.merges] == [4]
    assert _sent_values(messages) == values
    assert not re.search(r"VAL-00(?!\d)", _sent_text(messages))
    assert "cut off at the output limit" in caplog.text
    assert "values_total=20 kept=20 required=16" in caplog.text
    assert not _VALUE.search(caplog.text)


async def test_truncated_answer_that_drops_too_many_values_is_split(
    caplog: pytest.LogCaptureFixture,
) -> None:
    summarizer = _CutOff(merge=lambda body: " ".join(sorted(set(_VALUE.findall(body)))[:6]))
    messages = _history(4)
    strategy = _strategy(summarizer, budget=_record_size(messages) - 200, share=0.01, cap=None)
    strategy.user_turns.max_summary_input_tokens = 10_000
    with caplog.at_level(logging.INFO, logger="maf_compaction._composed"):
        await strategy(messages)
    assert [_batch_size(body) for body in summarizer.merges][:3] == [4, 2, 2]
    assert "refused as output limit; values_total=20 kept=5" in caplog.text
    assert "cut off at the output limit" not in caplog.text
    assert "finish_reason=length" in caplog.text
    assert "input_tokens=500 output_tokens=100 reasoning_tokens=80" in caplog.text
    assert not _VALUE.search(caplog.text)


async def test_truncated_answer_that_keeps_every_value_but_saves_nothing_is_split(
    caplog: pytest.LogCaptureFixture,
) -> None:
    summarizer = _CutOff(merge=lambda body: " ".join([body] * 3) + " x")
    messages = _history(4)
    strategy = _strategy(summarizer, budget=_record_size(messages) - 200, share=0.01, cap=None)
    strategy.user_turns.max_summary_input_tokens = 10_000
    with caplog.at_level(logging.INFO, logger="maf_compaction._composed"):
        await strategy(messages)
    assert [_batch_size(body) for body in summarizer.merges][:3] == [4, 2, 2]
    assert "refused as output limit; values_total=20 kept=20" in caplog.text
    assert "refused as no smaller" in caplog.text
    assert "cut off at the output limit" not in caplog.text


@pytest.mark.parametrize(
    ("text", "kept"),
    [("VAL-001-0 VAL-001-1 VAL-0", "VAL-001-0 VAL-001-1"), ("a b\n", "a b"), ("VAL-001", "")],
)
def test_a_cut_answer_loses_what_follows_its_last_whitespace(text: str, kept: str) -> None:
    assert composed_module._before_cut(text) == kept  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize("retry", [False, True])
@pytest.mark.parametrize("output", ["empty", "whitespace", "reasoning_only"])
async def test_empty_length_response_splits_without_retiring_options(
    retry: bool,
    output: str,
) -> None:
    class Limited(_Summarizer):
        def __init__(self) -> None:
            super().__init__()
            self.options: list[dict[str, Any]] = []

        async def get_response(self, messages: list[Message], **kwargs: Any) -> ChatResponse:
            self.options.append(dict(kwargs.get("options", {})))
            response = await super().get_response(messages, **kwargs)
            if _batch_size(self.merges[-1]) <= 2:
                return response
            contents = (
                [Content.from_text_reasoning(text="Still deciding.")]
                if output == "reasoning_only"
                else [Content.from_text(" \n\t " if output == "whitespace" else "")]
            )
            return ChatResponse(messages=[Message("assistant", contents)], finish_reason="length")

    summarizer = Limited()
    messages = _history(4)
    values = _sent_values(messages)
    strategy = _strategy(summarizer, budget=100_000, share=0.001, cap=10_000)
    strategy.user_turns.retry_without_summary_options = retry
    configured = dict(strategy.user_turns.summary_options)

    assert await strategy._merge_batches(messages, None, 0.001)

    assert [_batch_size(body) for body in summarizer.merges] == [4, 2, 2]
    assert summarizer.options == [configured] * 3
    assert not strategy.user_turns._summary_options_disabled
    assert strategy.record_summary_failures == 0
    assert strategy.records_merged == 2
    assert _sent_values(messages) == values


@pytest.mark.parametrize("retry", [False, True])
async def test_empty_length_rewrite_is_refused_without_retiring_options(retry: bool) -> None:
    class Limited(_Summarizer):
        async def get_response(self, messages: list[Message], **kwargs: Any) -> ChatResponse:
            response = await super().get_response(messages, **kwargs)
            response.finish_reason = "length"
            return response

    summarizer = Limited(rewrite=lambda _: " \n\t ")
    messages = _history(2)
    original = _sent(messages)
    strategy = _strategy(summarizer, budget=100_000, cap=10_000)
    strategy.harder_attempts = 1
    strategy.user_turns.retry_without_summary_options = retry

    assert not await strategy._rewrite_records(messages, composed_module._ChainStart.take(messages))
    assert len(summarizer.requests) == 1
    assert strategy.record_rewrites_rejected == 1
    assert strategy.record_summary_failures == 0
    assert not strategy.user_turns._summary_options_disabled
    assert _sent(messages) == original


async def test_refusal_reports_exact_distinct_value_counts(
    caplog: pytest.LogCaptureFixture,
) -> None:
    messages = _history(2)
    summarizer = _Summarizer(merge=lambda _: "VAL-000-0")
    strategy = _strategy(summarizer, budget=100_000, share=0.001, cap=None)
    with caplog.at_level(logging.WARNING, logger="maf_compaction._composed"):
        await strategy._merge_batches(messages, None, 0.001)
    assert "values_total=10 kept=1 missing=9 required=8" in caplog.text
    assert not _VALUE.search(caplog.text)
    assert strategy._keeps_values(["VAL-001 VAL-002"], "VAL-002 VAL-001")
    assert not strategy._keeps_values(["VAL-001 VAL-002"], "val-002 val-001")
    values = [f"VAL-{i:03}" for i in range(200)]
    assert strategy._value_coverage([" ".join(values)], " ".join(values[:-1])) == (200, 199, 160)


async def test_deadline_retains_accepted_merge_and_never_starts_fold_or_rewrite(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 0.0
    monkeypatch.setattr(composed_module, "monotonic", lambda: now)

    class Waiting(_Summarizer):
        async def get_response(self, messages: list[Message], **kwargs: Any) -> ChatResponse:
            nonlocal now
            answer = await super().get_response(messages, **kwargs)
            now = 31.0
            return answer

    summarizer = Waiting()
    messages = _history(16)
    strategy = _strategy(summarizer, budget=_record_size(messages) - 200, share=0.01)
    strategy.harder_attempts = 2
    strategy.user_turns.retry_without_summary_options = True

    await strategy(messages)

    assert len(summarizer.requests) == 1
    assert strategy.chain_timeouts == 1
    assert strategy.records_merged == 1
    assert strategy.user_summaries_merged == strategy.record_rewrites == 0
    assert not strategy.user_turns._summary_options_disabled
    assert _size(messages) < strategy.max_input_tokens
    assert _sent_values(messages) == {value for i in range(16) for value in _values(i)}
    assert strategy._refused_merges == set(), "deadline expiry is not a refusal"


async def test_caller_cancellation_propagates_without_retiring_options() -> None:
    entered = asyncio.Event()

    class Waiting(_Summarizer):
        async def get_response(self, messages: list[Message], **kwargs: Any) -> ChatResponse:
            entered.set()
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

    messages = _history(4)
    strategy = _strategy(Waiting(), budget=_record_size(messages) - 200, share=0.01)
    strategy.user_turns.retry_without_summary_options = True
    task = asyncio.create_task(strategy(messages))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert strategy.chain_timeouts == 0
    assert strategy._refused_merges == set()
    assert not strategy.user_turns._summary_options_disabled


async def test_inflight_merge_outlives_the_admission_window(monkeypatch):
    entered, release, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()
    now = 0.0
    monkeypatch.setattr(composed_module, "monotonic", lambda: now)

    class Waiting(_Summarizer):
        async def get_response(self, messages, **kwargs):
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise
            return await super().get_response(messages, **kwargs)

    model = Waiting()
    messages = _history(4)
    strategy = _strategy(model, budget=_record_size(messages) - 200, share=0.01, cap=None)
    strategy.chain_seconds = 0.02
    task = asyncio.create_task(strategy(messages))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        now = 1.0
        await asyncio.sleep(0.05)
        assert not cancelled.is_set()
        assert not task.done()
        release.set()
        await asyncio.wait_for(task, 2)
        assert strategy.records_merged == 1
        assert len(model.requests) == 1
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)


async def test_timeout_before_a_child_resumes_halves_after_restore(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 0.0
    monkeypatch.setattr(composed_module, "monotonic", lambda: now)

    class Waiting(_Summarizer):
        async def get_response(self, messages: list[Message], **kwargs: Any) -> ChatResponse:
            nonlocal now
            answer = await super().get_response(messages, **kwargs)
            now = 31.0
            return answer

    summarizer = Waiting(merge=lambda body: _VALUE.findall(body)[0])
    messages = _history(4)
    strategy = _strategy(summarizer, budget=_record_size(messages) - 200, share=0.01, cap=None)
    strategy.user_turns.max_summary_input_tokens = 10_000
    await strategy(messages)
    assert strategy.chain_timeouts == 1
    assert len(strategy._refused_merges) == len(strategy._split_merges) == 1
    resumed = _Summarizer()
    restored = _strategy(resumed, budget=100_000, cap=None)
    restored.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    await restored._merge_batches(messages, None, 0.001)
    assert [_batch_size(body) for body in resumed.merges] == [2, 2]
    assert restored.records_merged == 2


@pytest.mark.parametrize("records", [4, 8])
@pytest.mark.parametrize("restore", [False, True])
@pytest.mark.parametrize("rebuild", [False, True])
@pytest.mark.parametrize("share", [None, 0.001])
async def test_pending_sibling_resumes_after_an_accepted_child(
    records: int, restore: bool, rebuild: bool, share: float | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 0.0
    monkeypatch.setattr(composed_module, "monotonic", lambda: now)

    class Interrupting(_Summarizer):
        async def get_response(self, messages: list[Message], **kwargs: Any) -> ChatResponse:
            nonlocal now
            response = await super().get_response(messages, **kwargs)
            if len(self.requests) == (2 if records == 4 else 3):
                now = 31.0
            return response

    summarizer = Interrupting(
        merge=lambda body: (
            _VALUE.findall(body)[0]
            if _batch_size(body) > 2
            else " ".join(sorted(set(_VALUE.findall(body))))
        )
    )
    messages = _history(records)
    original = copy.deepcopy(messages)
    strategy = _strategy(summarizer, budget=100_000, share=share, cap=None)
    token = strategy._chain_deadline.set(30.0)
    try:
        with pytest.raises(composed_module._ChainTimeSpent):
            await strategy._merge_records(messages)
    finally:
        strategy._chain_deadline.reset(token)
    assert strategy.records_merged == 1
    pending = _numbered_records([_body(2).strip(), _body(3).strip()])

    resumed = _Summarizer(
        merge=lambda body: (
            " ".join(sorted(set(_VALUE.findall(body))))
            if _batch_size(body) == 2
            else _VALUE.findall(body)[0]
            if _batch_size(body) == 4 and records == 8
            else body + " padding" * 2000
        )
    )
    if restore:
        restored = _strategy(resumed, budget=100_000, share=share, cap=None)
        restored.restore_session_state(json.loads(json.dumps(strategy.session_state())))
        strategy = restored
    else:
        monkeypatch.setattr(strategy.user_turns, "client", resumed)
    if rebuild:
        messages = original
        assert strategy._keep_decisions(messages)
    before = strategy.records_merged

    assert await strategy._merge_records(messages)
    assert resumed.merges[0] == pending
    assert strategy.records_merged - before == records // 2 - 1
    assert _sent_values(messages) == {value for index in range(records) for value in _values(index)}


@pytest.mark.parametrize("share", [None, 0.001])
async def test_resumed_batch_retains_partial_success_when_a_later_child_fails(
    share: float | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 0.0
    monkeypatch.setattr(composed_module, "monotonic", lambda: now)

    class Interrupting(_Summarizer):
        async def get_response(self, messages: list[Message], **kwargs: Any) -> ChatResponse:
            nonlocal now
            response = await super().get_response(messages, **kwargs)
            if len(self.requests) == 2:
                now = 31.0
            return response

    first = Interrupting(
        merge=lambda body: (
            _VALUE.findall(body)[0]
            if _batch_size(body) > 4
            else " ".join(sorted(set(_VALUE.findall(body))))
        )
    )
    messages = _history(8)
    strategy = _strategy(first, budget=100_000, share=share, cap=None)
    token = strategy._chain_deadline.set(30.0)
    try:
        with pytest.raises(composed_module._ChainTimeSpent):
            await strategy._merge_records(messages)
    finally:
        strategy._chain_deadline.reset(token)
    assert strategy.records_merged == 1

    class Failing(_Summarizer):
        async def get_response(self, messages: list[Message], **kwargs: Any) -> ChatResponse:
            if len(self.requests) == 2:
                raise ConnectionError("temporarily unavailable")
            return await super().get_response(messages, **kwargs)

    resumed = _strategy(
        Failing(
            merge=lambda body: (
                _VALUE.findall(body)[0]
                if _batch_size(body) > 2
                else " ".join(sorted(set(_VALUE.findall(body))))
            )
        ),
        budget=100_000,
        share=share,
        cap=None,
    )
    resumed.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    assert await resumed._merge_records(messages)
    assert resumed.records_merged == 1
    assert resumed.record_summary_failures == 1

    final_model = _Summarizer()
    final = _strategy(final_model, budget=100_000, share=share, cap=None)
    final.restore_session_state(json.loads(json.dumps(resumed.session_state())))
    assert await final._merge_records(messages)
    assert [_batch_size(body) for body in final_model.merges] == [2]
    assert _sent_values(messages) == {value for index in range(8) for value in _values(index)}


async def test_expired_deadline_still_enforces_the_sending_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    messages = _history(2)
    strategy = _strategy(_Summarizer(), budget=50, share=0.01)
    clock = iter([0.0, 31.0])
    monkeypatch.setattr(composed_module, "monotonic", lambda: next(clock, 31.0))
    with pytest.raises(CompactionBudgetExceeded):
        await strategy(messages)
    assert strategy.chain_timeouts == 1
    assert strategy._refused_merges == set()


async def test_share_alone_does_not_start_a_chain() -> None:
    messages = _history(4)
    summarizer = _Summarizer()
    strategy = _strategy(summarizer, budget=_size(messages) * 2, share=0.01)
    await strategy(messages)
    assert summarizer.requests == []


async def test_missing_split_state_loads_as_no_pending_children() -> None:
    strategy = _strategy(_Summarizer(), budget=1000)
    state = strategy.session_state()
    state.pop("split_merges")
    strategy.restore_session_state(state)
    assert strategy._split_merges == set()


@pytest.mark.parametrize("whole", [False, True])
async def test_a_refused_merge_is_stored_by_digest_and_one_stored_whole_still_holds(whole):
    """A refusal is only compared with a later request, so its transcript is not stored (#3259)."""
    asked = _Summarizer(merge=lambda body: _VALUE.findall(body)[0])
    original = _strategy(asked, budget=100_000, share=0.001, cap=None)
    original.record_merge_split_depth = 0
    await original._merge_batches(_history(4), None, 0.001)
    (transcript,) = asked.merges
    state = json.loads(json.dumps(original.session_state()))
    (refused,) = state["refused_merges"]
    assert refused == state["split_merges"][0]
    assert refused["digest"] == composed_module._digest(transcript)
    assert _values(0)[0] in transcript
    assert _values(0)[0] not in json.dumps([state["refused_merges"], state["split_merges"]])
    stored = [refused]
    if whole:
        stored = [
            {
                "transcript": transcript,
                "source_count": refused["count"],
                "prompt": refused["policy"],
            }
        ]
    model = _Summarizer()
    restored = _strategy(model, budget=100_000, share=0.001, cap=None)
    restored.record_merge_split_depth = 0
    restored.restore_session_state(state | {"refused_merges": stored, "split_merges": stored})

    await restored._merge_batches(_history(4), None, 0.001)

    assert model.merges == []
    assert restored.session_state()["refused_merges"] == [refused]
    assert restored.session_state()["split_merges"] == [refused]


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("lossy", [False, True])
async def test_legacy_refused_batch_retries_halves_but_explicit_empty_state_does_not(legacy, lossy):
    original = _strategy(
        _Summarizer(merge=lambda body: _VALUE.findall(body)[0] if lossy else body * 3),
        budget=100_000,
        share=0.001,
        cap=None,
    )
    original.record_merge_split_depth = 0
    await original._merge_batches(_history(4), None, 0.001)
    state = json.loads(json.dumps(original.session_state()))
    assert len(state["refused_merges"]) == 1
    if legacy:
        state.pop("split_merges")
        state.pop("pending_merges")
    else:
        state["split_merges"] = []
    model = _Summarizer()
    restored = _strategy(model, budget=100_000, share=0.001, cap=None)
    restored.restore_session_state(state)
    messages = _history(4)
    await restored._merge_batches(messages, None, 0.001)
    assert [_batch_size(body) for body in model.merges] == ([2, 2] if legacy else [])
    assert restored.records_merged == (2 if legacy else 0)
    assert _sent_values(messages) == {value for i in range(4) for value in _values(i)}


async def test_expired_chain_does_not_start_an_option_retry(monkeypatch):
    now = 0.0
    monkeypatch.setattr(composed_module, "monotonic", lambda: now)

    class Failing(_Summarizer):
        async def get_response(self, messages, **kwargs):
            nonlocal now
            await super().get_response(messages, **kwargs)
            now = 31.0
            raise ValueError("Unsupported option")

    model = Failing()
    messages = _history(16)
    strategy = _strategy(model, budget=_record_size(messages) - 200, share=0.01)
    strategy.user_turns.retry_without_summary_options = True
    await strategy(messages)
    assert len(model.requests) == 1
    assert strategy.chain_timeouts == 1
    assert not strategy.user_turns._summary_options_disabled


@pytest.mark.parametrize("fail", [False, True])
async def test_fold_finishes_after_deadline_without_starting_option_retry(monkeypatch, fail):
    now = 0.0
    monkeypatch.setattr(composed_module, "monotonic", lambda: now)

    class Late(_Summarizer):
        async def get_response(self, messages, **kwargs):
            nonlocal now
            answer = await super().get_response(messages, **kwargs)
            now = 31.0
            if fail:
                raise ValueError("Unsupported option")
            return answer

    model = Late()
    strategy = _strategy(model, budget=100_000, cap=10_000)
    strategy.user_turns.retry_without_summary_options = True
    messages = summaries(2)
    _size(messages)
    token = strategy._chain_deadline.set(30.0)
    try:
        if fail:
            with pytest.raises(composed_module._ChainTimeSpent):
                await strategy._merge_user_summaries(messages)
        else:
            assert await strategy._merge_user_summaries(messages)
    finally:
        strategy._chain_deadline.reset(token)
    assert len(model.requests) == 1
    assert strategy.user_summaries_merged == int(not fail)
    assert strategy.user_summary_failures == 0
    assert not strategy.user_turns._summary_options_disabled
