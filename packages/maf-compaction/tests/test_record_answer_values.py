"""Name the values a record merge is held to in the request that asks for it."""

from __future__ import annotations

import json

import pytest
from test_record_budget import _history, _strategy, _Summarizer
from test_summary_prompt_boundary import record_attempt

from maf_compaction import _composed as composed
from maf_compaction._composed import (
    DEFAULT_RECORD_MERGE_PROMPT,
    RECORD_VALUES_HEADING,
    RECORD_VALUES_INSTRUCTION,
)
from maf_compaction._summary_input import summary_input_tokens
from maf_compaction._toolsummary import _distinctive_tokens

pytestmark = pytest.mark.anyio

_LIST = f"\n\n{RECORD_VALUES_HEADING}\n"


def _uncapped(model: _Summarizer, *, listed: bool = True):
    strategy = _strategy(model, budget=100_000, cap=None)
    strategy.harder_attempts = 1
    strategy.state_record_values = listed
    return strategy


async def _plain_request() -> tuple[str, str]:
    model = _Summarizer()
    assert await record_attempt(_uncapped(model, listed=False), _history(2), "merge")
    return model.raw_requests[0]


async def test_a_merge_lists_every_checked_value_behind_its_records() -> None:
    plain_prompt, plain = await _plain_request()
    assert plain_prompt == DEFAULT_RECORD_MERGE_PROMPT and _LIST not in plain

    model = _Summarizer()
    assert await record_attempt(_uncapped(model), _history(2), "merge")

    prompt, sent = model.raw_requests[0]
    records, _, listed = sent.partition(_LIST)
    assert records == plain
    assert listed.split("\n") == sorted(_distinctive_tokens(plain))
    assert prompt == DEFAULT_RECORD_MERGE_PROMPT + RECORD_VALUES_INSTRUCTION
    assert not any(value in prompt for value in listed.split("\n"))


async def test_a_rewrite_is_sent_without_the_list() -> None:
    sent = []
    for listed in (False, True):
        model = _Summarizer()
        model.rewrite = model.merge
        assert await record_attempt(_uncapped(model, listed=listed), _history(2), "rewrite")
        sent.append(model.raw_requests)
    assert sent[0] == sent[1]


@pytest.mark.parametrize("room", [False, True])
async def test_the_list_never_takes_a_merge_over_its_input_ceiling(room: bool) -> None:
    prompt, plain = await _plain_request()
    model = _Summarizer()
    strategy = _uncapped(model)
    ceiling = summary_input_tokens(prompt, plain, tokenizer=strategy.tokenizer)
    ceiling += 1_000 if room else 0
    strategy.user_turns.max_summary_input_tokens = ceiling

    assert await record_attempt(strategy, _history(2), "merge")

    assert (model.raw_requests[0] == (prompt, plain)) is not room
    assert summary_input_tokens(*model.raw_requests[0], tokenizer=strategy.tokenizer) <= ceiling


@pytest.mark.parametrize("before", [False, True])
async def test_a_merge_refused_without_the_list_is_asked_again_with_it(before: bool) -> None:
    refusing = _Summarizer(merge=lambda body: "Nothing kept.")
    messages = _history(2)
    strategy = _uncapped(refusing, listed=before)
    assert not await record_attempt(strategy, messages, "merge")
    assert refusing.raw_requests
    state = json.loads(json.dumps(strategy.session_state()))

    model = _Summarizer()
    restored = _uncapped(model)
    restored.restore_session_state(state)

    assert await record_attempt(restored, messages, "merge") is not before
    assert len(model.raw_requests) == (0 if before else 1)


def test_the_default_keeps_the_fingerprint_stored_views_were_saved_under() -> None:
    strategy = _uncapped(_Summarizer())
    before = strategy.configuration_fingerprint()
    # Any other value that is on reads the same only because the setting is left out.
    vars(strategy)["state_record_values"] = "on"
    assert strategy.configuration_fingerprint() == before
    strategy.state_record_values = False
    assert strategy.configuration_fingerprint() != before


def test_the_package_exports_the_heading_and_the_instruction() -> None:
    assert {"RECORD_VALUES_HEADING", "RECORD_VALUES_INSTRUCTION"} <= set(composed.__all__)
