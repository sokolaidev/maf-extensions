"""The re-read limit: a new edit is held while it would cost more cached prompt than it saves."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest
from agent_framework import Message
from agent_framework._compaction import EXCLUDED_KEY
from test_superseded import (
    CEILING,
    _composed,
    _on,
    _read,
    _result_of,
    _size,
    _stale,
    _strategy,
    _write,
)

pytestmark = pytest.mark.anyio

RATIO = 10.0
LONG = "value=" + "v" * 5_000


def _filler(chars: int, message_id: str = "filler") -> Message:
    return Message(role="assistant", contents=["f" * chars], message_id=message_id)


def _early(*, following: int = 50_000) -> list[Message]:
    """A read a write made stale, then enough later text that re-reading it costs far more."""
    return [*_read("r1"), *_write("w1"), _filler(following)]


def _whole(messages: list[Message], call_id: str) -> bool:
    return _result_of(messages, call_id).result.startswith("value=")


def test_an_early_stale_read_is_held_while_much_follows_it() -> None:
    strategy, messages = _strategy(max_reread_ratio=RATIO), _early()

    assert not strategy.apply(messages)
    assert _whole(messages, "r1")
    assert strategy.accepted_edits == {}
    assert strategy.resource_results_shortened == 0


def test_without_the_limit_the_same_read_is_shortened() -> None:
    strategy, messages = _strategy(), _early()

    assert strategy.apply(messages)
    assert _stale(messages, "r1", by="w1")


def test_a_recent_stale_read_is_shortened() -> None:
    strategy = _strategy(max_reread_ratio=RATIO)
    messages = [_filler(50_000), *_read("r1"), *_write("w1")]

    assert strategy.apply(messages)
    assert _stale(messages, "r1", by="w1")


def test_a_caller_about_to_cut_the_prompt_lifts_the_limit() -> None:
    strategy, messages = _strategy(max_reread_ratio=RATIO), _early()

    assert strategy.apply(messages, hold_for_cache=False)
    assert _stale(messages, "r1", by="w1")


def test_a_held_edit_is_made_once_the_limit_is_lifted_and_put_back_under_it() -> None:
    strategy = _strategy(max_reread_ratio=RATIO)
    held = _early()
    strategy.apply(held)
    assert _whole(held, "r1")

    over = _early()
    strategy.apply(over, hold_for_cache=False)
    assert _stale(over, "r1", by="w1")

    # An accepted edit is a decision already sent: the limit is about new edits only.
    again = _early()
    assert strategy.apply(again)
    assert _stale(again, "r1", by="w1")


def _three_files(following: int) -> list[Message]:
    reads = [m for name in "abc" for m in _read(f"r-{name}", f"{name}.txt", LONG)]
    writes = [m for name in "abc" for m in _write(f"w-{name}", f"{name}.txt")]
    return [*reads, *writes, _filler(following)]


def test_early_edits_that_pay_for_one_re_read_together_are_made_together() -> None:
    strategy, messages = _strategy(max_reread_ratio=2.0), _three_files(15_000)

    assert strategy.apply(messages)
    assert all(_stale(messages, f"r-{name}", by=f"w-{name}") for name in "abc")


def test_one_such_edit_alone_does_not_pay_and_is_held() -> None:
    strategy = _strategy(max_reread_ratio=2.0)
    messages = [*_read("r-a", "a.txt", LONG), *_write("w-a", "a.txt"), _filler(15_000)]

    assert not strategy.apply(messages)
    assert _whole(messages, "r-a")


def test_the_later_edits_are_made_when_the_earliest_does_not_pay() -> None:
    strategy = _strategy(max_reread_ratio=RATIO)
    messages = [
        *_read("r-a", "a.txt"),
        *_write("w-a", "a.txt"),
        _filler(50_000),
        *_read("r-b", "b.txt"),
        *_write("w-b", "b.txt"),
    ]

    assert strategy.apply(messages)
    assert _whole(messages, "r-a")
    assert _stale(messages, "r-b", by="w-b")


def test_excluded_messages_are_not_counted_as_following() -> None:
    strategy, messages = _strategy(max_reread_ratio=RATIO), _early()
    messages[-1].additional_properties[EXCLUDED_KEY] = True

    assert strategy.apply(messages)
    assert _stale(messages, "r1", by="w1")


@pytest.mark.parametrize("invalid", [-1.0, True, float("nan")])
def test_the_limit_is_validated(invalid: Any) -> None:
    with pytest.raises(ValueError, match="max_reread_ratio"):
        _strategy(max_reread_ratio=invalid)


def test_the_limit_is_a_setting_only_when_given() -> None:
    assert "max_reread_ratio" not in _strategy().settings()
    assert _strategy(max_reread_ratio=RATIO).settings()["max_reread_ratio"] == RATIO


# --- the composed integration ------------------------------------------------------------


def _under_budget_over_trigger() -> list[Message]:
    return [
        Message(role="system", contents=["You edit files."], message_id="sys"),
        Message(role="user", contents=["Edit a.txt."], message_id="u0"),
        *_read("r1"),
        *_write("w1"),
        _filler(5_000),
        Message(role="assistant", contents=["Done."], message_id="a0"),
    ]


async def test_the_composition_holds_an_early_edit_under_budget() -> None:
    strategy = _on(resource_max_reread_ratio=RATIO)
    messages = _under_budget_over_trigger()
    entry = _size(deepcopy(messages))
    assert int(CEILING * strategy.tool_results.trigger_fraction) < entry <= CEILING

    await strategy(messages)

    assert strategy.resources_latched
    assert _whole(messages, "r1")
    assert strategy.resource_results_shortened == 0


async def test_the_composition_makes_it_without_the_limit() -> None:
    strategy, messages = _on(), _under_budget_over_trigger()

    await strategy(messages)

    assert _stale(messages, "r1", by="w1")


async def test_the_composition_makes_it_once_the_pass_starts_over_budget() -> None:
    """The stale read alone takes the prompt over, so the limit would hold it for good."""
    strategy = _on(resource_max_reread_ratio=0.1)
    messages = [
        Message(role="user", contents=["Edit a.txt."], message_id="u0"),
        *_read("r1", body="value=" + "v" * 6_000),
        *_write("w1"),
        _filler(3_000),
    ]
    assert _size(deepcopy(messages)) > CEILING
    assert not _strategy(max_reread_ratio=0.1).apply(deepcopy(messages))

    await strategy(messages)

    assert _stale(messages, "r1", by="w1")
    assert _size(deepcopy(messages)) <= CEILING


def test_the_limit_changes_the_fingerprint_only_when_given() -> None:
    assert (
        _on().configuration_fingerprint()
        != _on(resource_max_reread_ratio=RATIO).configuration_fingerprint()
    )
    assert (
        _on(resource_max_reread_ratio=RATIO).configuration_fingerprint()
        == _on(resource_max_reread_ratio=RATIO).configuration_fingerprint()
    )


def test_the_limit_needs_the_stage() -> None:
    with pytest.raises(ValueError, match="resource_max_reread_ratio"):
        _composed(resource_max_reread_ratio=RATIO)
