"""Why a summarizer's record leaves a tool group of its batch uncovered.

The refusal line says only that a record covers none of its groups in fewer tokens. These pin
the reason behind each uncovered group, as the verdict gives it and as the log line counts it.
"""

from __future__ import annotations

import copy
import logging

import pytest
from test_cited_calls import _MARKED, _TOOL, _account, _half, _history, _search, _searches
from test_record_budget import _coded, _size, _Summarizer
from test_summarizer_records import _stopped

from maf_compaction._composed import RECORD_EMPTY_LOG, RECORD_GAPS_LOG, RECORD_NO_SMALLER_LOG
from maf_compaction._toolsummary import RecordGap, tool_group_key

pytestmark = pytest.mark.anyio

_LOGGER = "maf_compaction._composed"
_CODES = [f"CODE-{index:04d}" for index in range(10)]


def test_a_group_whose_values_are_quoted_too_seldom_is_left_for_its_values() -> None:
    messages = _history(_search(0, "scale rules", result=f"The codes are {' '.join(_CODES)}."))
    half = _half(messages)
    groups = half.unrecorded_groups(messages)

    (short,) = half.judge_record(messages, groups, f"{_TOOL} returned {' '.join(_CODES[:3])}.")
    (full,) = half.judge_record(messages, groups, f"{_TOOL} returned {' '.join(_CODES)}.")

    assert (short.gap, short.values, short.quoted) == (RecordGap.VALUES, len(_CODES), 3)
    assert short.quoted < short.needed <= short.values
    assert not short.covered
    assert full.covered and full.gap is None


def test_a_group_with_no_value_and_no_marked_account_is_left_for_its_account() -> None:
    messages = _history(_search(0, "scale rules"), _search(1, "storage mounts"))
    half = _half(messages)
    groups = half.unrecorded_groups(messages)
    marked = [str(tool_group_key(messages, groups[0]))]

    first, second = half.judge_record(messages, groups, f"{_TOOL} returned an overview.", marked)

    assert first.covered
    assert (second.gap, second.values) == (RecordGap.ACCOUNT, 0)
    assert [verdict.group for verdict in (first, second)] == groups
    assert half.groups_covered_by(messages, groups, f"{_TOOL} returned an overview.", marked) == [
        first.group
    ]


async def test_a_pass_says_why_its_record_left_groups_uncovered(
    caplog: pytest.LogCaptureFixture,
) -> None:
    original = _searches()
    budget = _size(original) * 2 // 3

    def answer(body: str) -> str:
        numbers = [int(number) for number in _MARKED.findall(body)]
        return _coded(body, " ".join(_account(number) for number in numbers if number != 1))

    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _stopped(_Summarizer(rewrite=answer), budget=budget)(copy.deepcopy(original))

    lines = [record for record in caplog.records if record.msg == RECORD_GAPS_LOG]
    assert lines, "a record that skips a call leaves that call's group uncovered"
    args = lines[0].args
    assert isinstance(args, tuple)
    left, asked, values, shown, account, unchecked, marked = args
    assert (left, values, shown, account, unchecked) == (1, 0, "", 1, 0)
    assert int(str(marked)) == int(str(asked)) - 1


async def test_a_pass_shows_the_values_a_record_missed_as_counts_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    original = _history(
        *(
            _search(index, f"query {index}", result=f"The codes are {' '.join(_CODES)}. " * 20)
            for index in range(12)
        )
    )

    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _stopped(
            _Summarizer(rewrite=lambda body: f"{_TOOL} returned {_CODES[0]}."),
            budget=_size(original) * 2 // 3,
        )(copy.deepcopy(original))

    needed = (
        _half(original)
        .judge_record(
            original,
            _half(original).unrecorded_groups(original)[:1],
            f"{_TOOL} returned {_CODES[0]}.",
        )[0]
        .needed
    )
    lines = [record for record in caplog.records if record.msg == RECORD_GAPS_LOG]
    assert lines
    args = lines[0].args
    assert isinstance(args, tuple)
    left, asked, values, shown, account, _, _ = args
    assert left == asked == values and account == 0
    assert set(str(shown).split()) == {f"1/{len(_CODES)}<{needed}"}
    assert len(str(shown).split()) == asked
    assert not any(code in caplog.text for code in _CODES), "counts only, never a value"


async def test_a_pass_says_when_an_answer_was_empty_or_no_smaller(
    caplog: pytest.LogCaptureFixture,
) -> None:
    original = _searches()
    budget = _size(original) * 2 // 3

    def padded(body: str) -> str:
        numbers = [int(number) for number in _MARKED.findall(body)]
        accounts = (_account(number) + " More of the same." * 400 for number in numbers)
        return _coded(body, " ".join(accounts))

    def markers_only(body: str) -> str:
        return _coded(body, " ".join(f"[call {number}]" for number in _MARKED.findall(body)))

    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _stopped(_Summarizer(rewrite=markers_only), budget=budget)(copy.deepcopy(original))
        assert any(record.msg == RECORD_EMPTY_LOG for record in caplog.records)
        caplog.clear()
        await _stopped(_Summarizer(rewrite=padded), budget=budget)(copy.deepcopy(original))
        assert any(record.msg == RECORD_NO_SMALLER_LOG for record in caplog.records)
