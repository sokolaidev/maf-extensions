"""Name the values a record merge is held to in the request that asks for it."""

from __future__ import annotations

import json

import pytest
from agent_framework import CharacterEstimatorTokenizer
from test_record_budget import _CAP, TOKENIZER, _history, _record_pair, _strategy, _Summarizer
from test_summary_prompt_boundary import record_attempt

from maf_compaction import _composed as composed
from maf_compaction._composed import (
    DEFAULT_RECORD_MERGE_PROMPT,
    RECORD_VALUES_HEADING,
    RECORD_VALUES_INSTRUCTION,
)
from maf_compaction._record_parts import record_parts
from maf_compaction._summary_input import summary_input_tokens
from maf_compaction._toolsummary import _distinctive_tokens, consolidatable_record_groups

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


@pytest.mark.parametrize("fits", [False, True])
async def test_a_known_refusal_reads_no_history_and_counts_nothing(
    fits: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    ceiling = summary_input_tokens(*await _plain_request(), tokenizer=TOKENIZER)
    strategy = _uncapped(_Summarizer(merge=lambda body: "Nothing kept."))
    strategy.user_turns.max_summary_input_tokens = ceiling + (1_000 if fits else 0)
    messages = _history(2)
    assert not await record_attempt(strategy, messages, "merge")
    groups = consolidatable_record_groups(messages)
    transcript = composed._transcript(messages, groups)

    def unexpected(*args: object, **kwargs: object) -> None:
        raise AssertionError("work for a request that is not sent")

    monkeypatch.setattr(composed, "record_bodies", unexpected)
    monkeypatch.setattr(composed, "summary_input_tokens", unexpected)
    request = strategy._merge_request(messages, groups, transcript, strategy.merge_prompt)

    assert request.refusal in strategy._refused_merges


@pytest.mark.parametrize(
    ("records", "last", "holds"),
    [
        (999, "", False),
        (1_000, "", False),
        (1_000, " 1000 units", True),
        (999, "\nChecklist:\n1000. Inventory is available.", True),
    ],
)
def test_only_the_records_own_values_are_listed(records: int, last: str, holds: bool) -> None:
    """From the thousandth on, the number a record is sent under reads as a value too."""
    bodies = [f"VAL-{index:04}-X" for index in range(records)]
    bodies[-1] += last

    listed = _listed_with(bodies)

    assert listed == composed._record_values(bodies)
    assert ("1000" in listed) is holds


@pytest.mark.parametrize(
    "visible", ["C:\nID-123", "path C:\\logs\\ID-123", 'caf\u00e9-123 "AB-12"']
)
def test_a_json_record_lists_its_values_as_they_are_checked(visible: str) -> None:
    """Numbered, its text is no longer JSON on its own and reads otherwise."""
    bodies = [json.dumps(visible), "VAL-0001-X"]
    assert _listed_with(bodies) == composed._record_values(bodies)


def test_a_json_record_sent_in_parts_lists_each_value_with_the_part_that_holds_it() -> None:
    codes = [f"caf\u00e9-{index:03}" for index in range(40)]
    bodies = [json.dumps("C:\nID-123 " + "\n".join(f"{code} row" for code in codes))]
    values = frozenset(composed._record_values(bodies))
    assert values == {"ID-123", *codes}
    parts = record_parts(bodies, TOKENIZER.count_tokens, 60)
    assert len(parts) > 2

    held = composed._values_by_part(values, parts)

    assert frozenset().union(*held) == values
    assert sum(map(len, held)) == len(values), "each with one part"
    assert "ID-123" in held[0] and codes[-1] in held[-1]


def _listed_with(bodies: list[str]) -> set[str]:
    """The values listed with a merge of records holding ``bodies``."""
    messages = _history(0)
    for index, body in enumerate(bodies):
        messages[-1:-1] = _record_pair(index, body=body)
    groups = consolidatable_record_groups(messages)
    strategy = _uncapped(_Summarizer())
    strategy.user_turns.max_summary_input_tokens = 1_000_000

    transcript = composed._transcript(messages, groups)
    request = strategy._merge_request(messages, groups, transcript, strategy.merge_prompt)
    _, _, sent = strategy._sent_request(strategy.merge_prompt, transcript, 0, request.values)

    return set(sent.partition(_LIST)[2].split("\n"))


class _JoinedCostsMore(CharacterEstimatorTokenizer):
    """Counts records joined with their list above the sum of the two."""

    def count_tokens(self, text: str) -> int:
        joined = '"text": "1. ' in text and RECORD_VALUES_HEADING in text
        return super().count_tokens(text) + (50 if joined else 0)


@pytest.mark.parametrize("cap", [None, _CAP])
async def test_the_ceiling_is_checked_against_the_whole_request(cap: int | None) -> None:
    def strategy_for(model: _Summarizer):
        return _strategy(model, budget=100_000, cap=cap, tokenizer=_JoinedCostsMore())

    model = _Summarizer()
    assert await record_attempt(strategy_for(model), _history(2), "merge")
    assert _LIST in model.raw_requests[0][1]
    whole = summary_input_tokens(*model.raw_requests[0], tokenizer=_JoinedCostsMore())

    for ceiling, listed in ((whole, True), (whole - 1, False)):
        model = _Summarizer()
        strategy = strategy_for(model)
        strategy.user_turns.max_summary_input_tokens = ceiling
        assert await record_attempt(strategy, _history(2), "merge")
        assert (_LIST in model.raw_requests[0][1]) is listed


@pytest.mark.parametrize("raised", [False, True])
async def test_a_merge_refused_while_its_list_did_not_fit_is_asked_again_once_it_does(
    raised: bool,
) -> None:
    ceiling = summary_input_tokens(*await _plain_request(), tokenizer=TOKENIZER)
    refusing = _Summarizer(merge=lambda body: "Nothing kept.")
    messages = _history(2)
    strategy = _uncapped(refusing)
    strategy.user_turns.max_summary_input_tokens = ceiling
    assert not await record_attempt(strategy, messages, "merge")
    assert _LIST not in refusing.raw_requests[0][1]

    model = _Summarizer()
    restored = _uncapped(model)
    restored.user_turns.max_summary_input_tokens = ceiling + (1_000 if raised else 0)
    restored.restore_session_state(json.loads(json.dumps(strategy.session_state())))

    assert await record_attempt(restored, messages, "merge") is raised
    assert [_LIST in sent for _, sent in model.raw_requests] == ([True] if raised else [])


def test_a_view_saved_before_the_setting_keeps_its_binding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Earlier releases bound a view to the digest of the merge prompt alone."""
    with monkeypatch.context() as released:
        released.setattr(composed, "_LISTED_VALUES_POLICY", "")
        earlier = _uncapped(_Summarizer())
        state = json.loads(json.dumps(earlier.session_state()))
        binding = earlier.persisted_view_binding("earlier", "current")
    assert binding is not None
    assert state["merge_coverage"]["policy"][-1] == composed._digest(earlier.merge_prompt)

    strategy = _uncapped(_Summarizer())
    strategy.restore_session_state(state)

    assert strategy.persisted_view_binding("earlier", "current") == binding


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
