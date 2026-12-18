"""The re-read limit: a new edit is held while it would cost more cached prompt than it saves."""

from __future__ import annotations

import logging
from collections import UserDict
from copy import deepcopy
from typing import Any

import pytest
from agent_framework import Content, Message
from agent_framework._compaction import EXCLUDED_KEY
from test_superseded import (
    CEILING,
    READ,
    WRITE,
    _composed,
    _exchange,
    _minified_write,
    _on,
    _read,
    _result_of,
    _size,
    _stale,
    _strategy,
    _write,
)

from maf_compaction._superseded import (
    _paying_reach,  # pyright: ignore[reportPrivateUsage]
)

pytestmark = pytest.mark.anyio

RATIO = 10.0
_LOGGER = "maf_compaction"
_PASS_LINE = "Compaction pass:"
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


def test_a_held_edit_counts_once_for_each_pass_that_holds_it() -> None:
    strategy = _strategy(max_reread_ratio=RATIO)

    strategy.apply(_early())
    assert strategy.resource_edits_held == 1
    strategy.apply(_early())
    assert strategy.resource_edits_held == 2


def test_a_read_shorter_than_its_stand_in_is_not_counted_as_held() -> None:
    strategy = _strategy(max_reread_ratio=RATIO)
    messages = [*_read("r1", body="ok"), *_write("w1"), _filler(50_000)]

    assert not strategy.apply(messages)
    assert strategy.resource_edits_held == 0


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
    assert strategy.resource_edits_held == 1

    # An accepted edit is a decision already sent: the limit is about new edits only.
    again = _early()
    assert strategy.apply(again)
    assert _stale(again, "r1", by="w1")
    assert strategy.resource_edits_held == 1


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


def test_the_rest_of_the_edited_message_counts_as_following() -> None:
    """A stale result that shares its tool message with a large current one."""
    strategy = _strategy(max_reread_ratio=RATIO)
    calls = Message(
        role="assistant",
        contents=[
            Content.from_function_call(call_id="r1", name=READ, arguments={"file_name": "a.txt"}),
            Content.from_function_call(call_id="x1", name=READ, arguments={"file_name": "b.txt"}),
        ],
        message_id="calls",
    )
    results = Message(
        role="tool",
        contents=[
            Content.from_function_result(call_id="r1", result="value=" + "v" * 400),
            Content.from_function_result(call_id="x1", result="value=" + "x" * 50_000),
        ],
        message_id="results",
    )
    messages = [calls, results, *_write("w1")]

    assert not strategy.apply(messages)
    assert _whole(messages, "r1")


def test_an_argument_edit_that_would_not_shrink_its_string_pays_for_nothing() -> None:
    """Dropping the content field saves less than re-serializing the numbers adds."""
    numbers = ',"n":[' + ",".join(["1E5"] * 120) + "]"
    messages = [
        *_read("r-b", "b.txt"),
        *_write("w-b", "b.txt"),
        *_minified_write("w1", "c" * 400, numbers),
        *_write("w2"),
    ]
    original = messages[4].contents[0].arguments
    strategy = _strategy(max_reread_ratio=3.0)

    assert not strategy.apply(messages)
    assert _whole(messages, "r-b")
    assert messages[4].contents[0].arguments == original


def test_a_mapping_argument_edit_counts_in_the_units_of_what_follows() -> None:
    """Spaced, the list reads 3,000 characters; sent compact, dropping it saves about 2,000."""
    call = {"file_name": "a.txt", "content": [0] * 1_000, "overwrite": True}
    messages = [
        *_exchange("w1", WRITE, dict(call), "File 'a.txt' written."),
        _filler(2_000),
        *_write("w2"),
    ]
    strategy = _strategy(max_reread_ratio=1.0)

    assert not strategy.apply(messages)
    assert messages[0].contents[0].arguments == call


def test_the_arguments_an_edit_keeps_count_as_following() -> None:
    """Dropping the content moves the long field kept beside it, which is then read again."""
    call = {"file_name": "a.txt", "content": "c" * 400, "overwrite": True, "note": "n" * 5_000}
    messages = [*_exchange("w1", WRITE, dict(call), "File 'a.txt' written."), *_write("w2")]
    strategy = _strategy(max_reread_ratio=RATIO)

    assert not strategy.apply(messages)
    assert messages[0].contents[0].arguments == call


class _Opaque:
    """A value JSON cannot write."""


@pytest.mark.parametrize(
    "arguments",
    [
        UserDict({"file_name": "a.txt", "content": "c" * 400, "overwrite": True}),
        {"file_name": "a.txt", "content": "c" * 400, "extra": _Opaque()},
        {"file_name": "a.txt", "content": "c" * 400, 7: {"nested": UserDict({"k": b"bytes"})}},
    ],
)
def test_arguments_json_cannot_write_are_still_measured(arguments: Any) -> None:
    """Any mapping a call may carry, in the edited call and in one that only follows."""
    messages = [
        *_exchange("w1", WRITE, arguments, "File 'a.txt' written."),
        *_exchange("other", "search", arguments, "nothing"),
        *_write("w2"),
        _filler(50_000),
    ]
    strategy = _strategy(max_reread_ratio=RATIO)

    assert not strategy.apply(messages)
    # Whether the stage can then make the edit is its own rule; measuring must not raise.
    strategy.apply(messages, hold_for_cache=False)


def test_edits_are_judged_by_what_follows_them_whatever_order_they_are_planned_in() -> None:
    earlier_large, later_small = (1_000, 500), (900, 30)

    assert _paying_reach([earlier_large, later_small], 1.5) == -1
    assert _paying_reach([later_small, earlier_large], 1.5) == -1
    assert _paying_reach([earlier_large, later_small], 2.0) == 1_000
    assert _paying_reach([(100, 10), (1_000, 990)], 1.0) == 1_000
    assert _paying_reach([(100, 100), (1_000, 10)], 1.0) == 100


def test_what_later_edits_remove_is_not_counted_as_read_again() -> None:
    """The 300 characters the later edit removes are not behind the earlier one any more."""
    assert _paying_reach([(1_000, 500), (900, 300)], 1.0) == 1_000
    assert _paying_reach([(1_000, 500), (900, 100)], 1.0) == -1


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
    assert strategy.resource_edits_held == 1


async def test_the_pass_line_names_the_edits_the_stage_held(
    caplog: pytest.LogCaptureFixture,
) -> None:
    strategy = _on(resource_max_reread_ratio=RATIO)
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await strategy.compact_before(_under_budget_over_trigger(), options={})

    (line,) = [r.getMessage() for r in caplog.records if r.getMessage().startswith(_PASS_LINE)]
    assert "; resource edits: results=0 arguments=0 held=1." in line, line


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


def _two_files(*, second_changed: bool) -> list[Message]:
    return [
        Message(role="user", contents=["Edit the files."], message_id="u0"),
        *_read("r1", body="value=" + "v" * 6_000),
        *_write("w1"),
        *_read("r2", "b.txt"),
        _filler(3_000),
        *(_write("w2", "b.txt") if second_changed else []),
    ]


@pytest.mark.parametrize("stored_originals", [True, False])
async def test_originals_over_budget_only_by_accepted_edits_keep_the_limit(
    stored_originals: bool,
) -> None:
    """The prompt as last sent fits, whichever list the host hands the next pass."""
    strategy = _on(resource_max_reread_ratio=0.1)
    first = _two_files(second_changed=False)
    await strategy(first)
    assert _stale(first, "r1", by="w1")
    assert _size(deepcopy(first)) <= CEILING

    compacted = [*first, *_write("w2", "b.txt")]
    later = _two_files(second_changed=True) if stored_originals else compacted
    assert (_size(deepcopy(later)) > CEILING) is stored_originals
    await strategy(later)

    assert _stale(later, "r1", by="w1")
    assert _whole(later, "r2")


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
