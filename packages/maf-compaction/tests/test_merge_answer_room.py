"""Record merges check single-answer value budgets and divide oversized batches."""

from __future__ import annotations

import logging
import re
from typing import Any

import pytest
from agent_framework import CharacterEstimatorTokenizer, Message
from test_record_budget import _record_pair, _sent_text, _strategy, _Summarizer
from test_record_merge_limits import _batch_size

from maf_compaction import SummaryRequestLimiter
from maf_compaction import _composed as composed_module
from maf_compaction._composed import ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
from maf_compaction._record_replay import journal_edit_states

pytestmark = pytest.mark.anyio

#: Ten tokens each under the character estimator, so a batch's required values are easy to price.
_VALUE_CHARS = 40
_VALUES_PER_RECORD = 10
_LONG_VALUE = re.compile(r"VAL-\d{3}-\d-x+")

#: Room for every batch these tests build, above the output cap, as the reported deployment had.
_REQUEST_TOKENS = 10_000
#: An answer budget of 200 tokens: a pair's 16 required values, 163 tokens as one text, fit;
#: four records' 32, at 327, do not.
_CAP_FOR_PAIRS = 250
_PARALLEL = 3
#: A token rate no request here comes near, so the limiter allows ``_PARALLEL`` at once.
_LIMITER_TOKENS = 10_000_000
#: What the tokenizer below charges every text it counts, over the character estimate.
_PER_TEXT_TOKENS = 4


class _PerTextTokenizer(CharacterEstimatorTokenizer):
    """Counts a text as the estimator does plus a fixed charge, as a tokenizer whose count of
    a text alone carries boundary tokens: a value counted alone costs more than among others."""

    def count_tokens(self, text: str) -> int:
        return super().count_tokens(text) + _PER_TEXT_TOKENS


def _values(index: int) -> list[str]:
    return [
        f"VAL-{index:03d}-{part}-".ljust(_VALUE_CHARS, "x") for part in range(_VALUES_PER_RECORD)
    ]


def _all_values(records: int) -> set[str]:
    return {value for index in range(records) for value in _values(index)}


def _history(records: int, *, detailed: bool = True) -> list[Message]:
    messages = [
        Message(role="system", contents=["You are an assistant."], message_id="sys"),
        Message(role="user", contents=["Look everything up."], message_id="task"),
    ]
    for index in range(records):
        body = " ".join(
            f"{value}. The lookup succeeded and its findings are listed above."
            if detailed
            else value
            for value in _values(index)
        )
        messages += _record_pair(index, body=body)
    messages.append(Message(role="user", contents=["Now compare them."], message_id="last"))
    return messages


def _quote_values(body: str) -> str:
    return " ".join(sorted(set(_LONG_VALUE.findall(body))))


def _sent_values(messages: list[Message]) -> set[str]:
    return set(_LONG_VALUE.findall(_sent_text(messages)))


def _capped(
    model: _Summarizer,
    *,
    cap: int | None,
    share: float | None = 0.001,
    tokenizer: CharacterEstimatorTokenizer | None = None,
) -> ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy:
    strategy = (
        _strategy(model, budget=100_000, share=share, cap=cap)
        if tokenizer is None
        else _strategy(model, budget=100_000, share=share, cap=cap, tokenizer=tokenizer)
    )
    strategy.record_request_input_tokens = _REQUEST_TOKENS
    return strategy


@pytest.mark.parametrize("share", [0.001, None])
async def test_a_batch_whose_values_need_several_answers_is_kept_as_one_edit(
    share: float | None,
) -> None:
    """The parts have separate output allowances and share the original batch's coverage test."""
    model = _Summarizer(merge=_quote_values)
    strategy = _capped(model, cap=_CAP_FOR_PAIRS, share=share)
    messages = _history(4)

    assert await strategy._merge_batches(messages, None, share)

    assert len(model.merges) > 1
    assert all(strategy.tokenizer.count_tokens(body) * 9 <= 200 * 10 for body in model.merges)
    (edit,) = journal_edit_states(strategy.session_state()["record_journal"])
    assert edit["count"] == 4 and len(edit["text"]) == len(model.merges)
    assert (strategy.record_merges_skipped, strategy.record_merges_rejected) == (0, 0)
    assert _sent_values(messages) == _all_values(4)


@pytest.mark.parametrize("why", ["no cap", "options retired"])
async def test_a_request_without_an_output_cap_is_asked_as_before(why: str) -> None:
    model = _Summarizer(merge=_quote_values)
    strategy = _capped(model, cap=None if why == "no cap" else _CAP_FOR_PAIRS)
    if why == "options retired":
        strategy.user_turns._summary_options_disabled = True
    messages = _history(4)

    assert await strategy._merge_batches(messages, None, 0.001)

    assert [_batch_size(body) for body in model.merges] == [4]
    assert strategy.record_merges_skipped == 0
    assert _sent_values(messages) == _all_values(4)


async def test_a_pair_without_answer_room_is_skipped_and_counted_until_coverage_admits_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A pair cannot be split, so it is only skipped; the test is made again on every attempt,
    and a lower coverage share admits it."""
    model = _Summarizer(merge=_quote_values)
    strategy = _capped(model, cap=245)
    strategy.tool_results.coverage_share = 1.0
    messages = _history(2, detailed=False)

    with caplog.at_level(logging.INFO, logger=composed_module.logger.name):
        assert not await strategy._merge_batches(messages, None, 0.001)

    assert model.requests == []
    assert (strategy.record_merges_skipped, strategy.record_merges_rejected) == (1, 0)
    assert "values_total=20 required=20" in caplog.text
    assert _sent_values(messages) == _all_values(2)

    strategy.tool_results.coverage_share = 0.5
    assert await strategy._merge_batches(messages, None, 0.001)
    assert [_batch_size(body) for body in model.merges] == [2]
    assert _sent_values(messages) == _all_values(2)


async def test_parallel_batches_without_answer_room_are_split_rather_than_asked() -> None:
    """Each parallel batch of three keeps all its parts as one replacement."""
    model = _Summarizer(merge=_quote_values)
    strategy = _capped(model, cap=_CAP_FOR_PAIRS)
    strategy.record_merge_max_records = 3
    strategy.user_turns.summary_limiter = SummaryRequestLimiter(
        _LIMITER_TOKENS, max_parallel_summary_requests=_PARALLEL
    )
    messages = _history(6)
    assert strategy._summary_parallelism() == _PARALLEL, "the premise: batches are asked at once"

    assert await strategy._merge_batches(messages, None, 0.001)

    edits = journal_edit_states(strategy.session_state()["record_journal"])
    assert [edit["count"] for edit in edits] == [3, 3]
    assert all(isinstance(edit["text"], list) and len(edit["text"]) > 1 for edit in edits)
    assert strategy.record_merges_rejected == 0
    assert _sent_values(messages) == _all_values(6)


async def test_values_are_priced_as_one_text_so_a_pair_that_fits_is_asked() -> None:
    """Counted alone, a pair's 16 required values cost 224 tokens under this tokenizer, over the
    budget of 200; written as one text they cost 167 and fit, so the pair is asked."""
    model = _Summarizer(merge=_quote_values)
    strategy = _capped(model, cap=_CAP_FOR_PAIRS, tokenizer=_PerTextTokenizer())
    messages = _history(2, detailed=False)

    assert await strategy._merge_batches(messages, None, 0.001)

    assert [_batch_size(body) for body in model.merges] == [2]
    assert strategy.record_merges_skipped == 0
    assert _sent_values(messages) == _all_values(2)


async def test_parallel_batches_are_checked_for_answer_room_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The parallel path's check before asking is the one the batch's merge goes by."""
    model = _Summarizer(merge=_quote_values)
    strategy = _capped(model, cap=1_000)
    strategy.record_merge_max_records = 3
    strategy.user_turns.summary_limiter = SummaryRequestLimiter(
        _LIMITER_TOKENS, max_parallel_summary_requests=_PARALLEL
    )
    checked: list[tuple[Any, int]] = []
    check = strategy._merge_answer_overflow

    # Any: the check took the history and the batch's groups before it took the transcript.
    def counted(*args: Any) -> Any:
        first, second = args
        if isinstance(first, str):
            checked.append((first, second))
        else:
            groups = second
            checked.append((tuple(group["group_id"] for group in groups), len(groups)))
        return check(*args)

    monkeypatch.setattr(strategy, "_merge_answer_overflow", counted)
    messages = _history(6)

    assert await strategy._merge_batches(messages, None, 0.001)

    whole = [batch for batch, records in checked if records == 3]
    assert len(whole) == 2, "the premise: both batches of three were checked"
    assert len(set(whole)) == len(whole), checked
