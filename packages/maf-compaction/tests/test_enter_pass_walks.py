"""A pass's entry walks the accepted record edits once when the walk changes nothing."""

from __future__ import annotations

import copy
import json
from collections import Counter
from typing import Any

import pytest
from agent_framework import Message
from agent_framework._compaction import set_excluded
from test_pass_cost import _applied, _counting, _state
from test_record_budget import _size, _strategy, _Summarizer

from maf_compaction._composed import ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
from maf_compaction._record_replay import replacement_identity

pytestmark = pytest.mark.anyio

_Composed = ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
_HISTORIES = ["applied", "one-source", "all-sources", "lost-outputs", "rebuilt", "no-reasoning"]


def _restored(strategy: _Composed) -> _Composed:
    cold = _strategy(_Summarizer(), budget=1_000_000, cap=None)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    return cold


def _varied(history: str, messages: list[Message], handed: list[Message]) -> list[Message]:
    if history == "rebuilt":
        messages = copy.deepcopy(handed)
    elif history == "lost-outputs":
        messages = [message for message in messages if not replacement_identity(message)]
    elif history == "no-reasoning":
        messages = [
            message
            for message in messages
            if not any(content.type == "text_reasoning" for content in message.contents)
        ]
    elif history != "applied":
        for message in messages:
            if message.message_id == "rec0_call" or (
                history == "all-sources" and (message.message_id or "").startswith("rec")
            ):
                set_excluded(message, excluded=False)
    _size(messages)
    return messages


def _walking_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    original = _Composed._reshape_records

    def reshape(self: _Composed, messages: list[Message], **kwargs: Any) -> bool:
        kwargs.pop("walked", None)
        return original(self, messages, **kwargs)

    monkeypatch.setattr(_Composed, "_reshape_records", reshape)


@pytest.mark.parametrize("history", _HISTORIES)
async def test_an_entry_leaves_what_two_walks_left(
    monkeypatch: pytest.MonkeyPatch, history: str
) -> None:
    strategy, _, applied, handed = await _applied(records=12, narration=8)
    messages = _varied(history, applied, handed)
    twice, once = _restored(strategy), _restored(strategy)
    expected_list, actual_list = copy.deepcopy(messages), copy.deepcopy(messages)

    with monkeypatch.context() as patch:
        _walking_twice(patch)
        expected = twice._enter_pass(expected_list)
    actual = once._enter_pass(actual_list)

    assert (actual[0], actual[2]) == (expected[0], expected[2])
    assert [key for key, _ in actual[1]] == [key for key, _ in expected[1]]
    assert _state(once, actual_list) == _state(twice, expected_list)
    # A second entry finds the same list either way.
    again = once._enter_pass(actual_list)
    assert not again[0]
    assert _state(once, actual_list) == _state(twice, expected_list)


@pytest.mark.parametrize(
    ("history", "walks"),
    [("applied", 1), ("no-reasoning", 1), ("rebuilt", 2), ("all-sources", 2)],
)
async def test_an_entry_walks_again_only_after_a_walk_that_changed_the_list(
    monkeypatch: pytest.MonkeyPatch, history: str, walks: int
) -> None:
    strategy, summarizer, applied, handed = await _applied(records=12, narration=8)
    messages = _varied(history, applied, handed)
    cold = _restored(strategy)
    asked = len(summarizer.requests)
    calls: Counter[str] = Counter()
    _counting(monkeypatch, _Composed, "_replay_record_candidates", calls)

    cold._enter_pass(messages)

    assert calls["_replay_record_candidates"] == walks
    assert len(summarizer.requests) == asked
    with monkeypatch.context() as patch:
        _walking_twice(patch)
        calls.clear()
        cold._enter_pass(messages)
        expected = 1 if history == "no-reasoning" else 2
        assert calls["_replay_record_candidates"] == expected
