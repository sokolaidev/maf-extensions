"""The re-read limit over repeated-result notices: a new notice is held while it costs more
cached prompt than it reclaims, weighed with the resource edits a pass made."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest
from agent_framework import Message
from test_repeated_results import BODY, TOOL, _points_to, _read
from test_superseded import (
    CEILING,
    OMIT_TOOLS,
    _composed,
    _result_of,
    _size,
    _stale,
    _write,
)
from test_superseded import _read as _file_read

from maf_compaction import (
    ResourceTool,
    SupersededResourceCompactionStrategy,
    maf_file_access_succeeded,
)
from maf_compaction._repeated_results import (
    _notice,  # pyright: ignore[reportPrivateUsage]
)

pytestmark = pytest.mark.anyio

RATIO = 10.0
LONG = "value=" + "v" * 5_000


def _filler(chars: int, message_id: str = "filler") -> Message:
    return Message(role="assistant", contents=["f" * chars], message_id=message_id)


def _stage(**kwargs: Any) -> SupersededResourceCompactionStrategy:
    return SupersededResourceCompactionStrategy([TOOL], **kwargs)


def _whole(messages: list[Message], call_id: str) -> bool:
    return _result_of(messages, call_id).result == BODY


def _early(following: int = 50_000) -> list[Message]:
    return [*_read("a"), _filler(following), *_read("b")]


def test_an_early_repeat_is_held_while_much_follows_it() -> None:
    stage, messages = _stage(max_reread_ratio=RATIO), _early()

    assert not stage.apply(messages)
    assert _whole(messages, "a")
    assert not stage.has_repeated_result_decisions
    assert stage.resource_results_shortened == 0
    assert stage.resource_edits_held == 1


def test_without_the_limit_the_same_repeat_becomes_a_notice() -> None:
    stage, messages = _stage(), _early()

    assert stage.apply(messages)
    assert _points_to(messages, "a", "b")
    assert stage.resource_edits_held == 0


def test_a_recent_repeat_becomes_a_notice() -> None:
    stage = _stage(max_reread_ratio=RATIO)
    messages = [_filler(50_000), *_read("a"), *_read("b")]

    assert stage.apply(messages)
    assert _points_to(messages, "a", "b")


def test_a_caller_about_to_cut_the_prompt_lifts_the_limit_for_notices() -> None:
    stage, messages = _stage(max_reread_ratio=RATIO), _early()

    assert stage.apply(messages, hold_for_cache=False)
    assert _points_to(messages, "a", "b")


def test_a_notice_made_once_the_limit_was_lifted_is_put_back_under_it() -> None:
    stage = _stage(max_reread_ratio=RATIO)
    stage.apply(_early(), hold_for_cache=False)

    originals = _early()
    assert stage.apply(originals)
    assert _points_to(originals, "a", "b")


def _named_then_repeated(stage: SupersededResourceCompactionStrategy, *, originals: bool):
    """A notice early on names a copy; a newer identical copy then arrives at the end."""
    first = _early()
    stage.apply(first, hold_for_cache=False)
    assert _points_to(first, "a", "b")
    return [*(_early() if originals else first), *_read("c")]


@pytest.mark.parametrize("originals", [False, True])
def test_a_new_copy_does_not_move_an_early_notice_that_would_not_pay(originals: bool) -> None:
    """Making b's notice would rewrite a's to name c, so its cost counts from a."""
    stage = _stage(max_reread_ratio=RATIO)
    messages = _named_then_repeated(stage, originals=originals)

    # Over stored originals, a's notice is put back as it was sent.
    assert stage.apply(messages) is originals
    assert _points_to(messages, "a", "b")
    assert _whole(messages, "b") and _whole(messages, "c")


@pytest.mark.parametrize("originals", [False, True])
def test_without_the_limit_every_older_copy_names_the_newest(originals: bool) -> None:
    stage = _stage()
    messages = _named_then_repeated(stage, originals=originals)

    assert stage.apply(messages)
    assert _points_to(messages, "a", "c") and _points_to(messages, "b", "c")


def test_once_the_limit_is_lifted_the_moved_notice_follows() -> None:
    """A held copy keeps the notice naming it until its own notice is made."""
    stage = _stage(max_reread_ratio=RATIO)
    messages = _named_then_repeated(stage, originals=False)
    stage.apply(messages)

    assert stage.apply(messages, hold_for_cache=False)
    assert _points_to(messages, "a", "c") and _points_to(messages, "b", "c")


def _mixed(**kwargs: Any) -> SupersededResourceCompactionStrategy:
    return SupersededResourceCompactionStrategy(
        [*OMIT_TOOLS, TOOL], succeeded=maf_file_access_succeeded, **kwargs
    )


def _stale_read_then_repeat(*, with_read: bool) -> list[Message]:
    early = [*_file_read("r1", body=LONG), *_write("w1")] if with_read else []
    return [*early, *_read("a"), _filler(20_000), *_read("b")]


def test_a_notice_behind_a_resource_edit_made_costs_nothing_more() -> None:
    """Everything after the earlier stale read is read again anyway, so a's notice is made."""
    stage, messages = _mixed(max_reread_ratio=RATIO), _stale_read_then_repeat(with_read=True)

    assert stage.apply(messages)
    assert _stale(messages, "r1", by="w1")
    assert _points_to(messages, "a", "b")


def test_alone_the_same_notice_is_held() -> None:
    stage, messages = _mixed(max_reread_ratio=RATIO), _stale_read_then_repeat(with_read=False)

    assert not stage.apply(messages)
    assert _whole(messages, "a")


def test_replay_only_puts_the_accepted_notices_back() -> None:
    """A caller measuring the prompt as last sent counts the notices it held."""
    stage = _stage()
    stage.apply(_early())
    originals = _early()

    assert stage.apply(originals, replay_only=True)
    assert _points_to(originals, "a", "b")


# --- the composed integration ------------------------------------------------------------

SPEC = ResourceTool(TOOL.name, repeated_results=True, repeated_result_min_chars=200)


def _repeat_conversation(body: str, following: int) -> list[Message]:
    return [
        Message(role="user", contents=["Load the skill twice."], message_id="u0"),
        *_read("a", body),
        _filler(following),
        *_read("b", body),
    ]


async def test_the_composition_holds_an_early_notice_under_budget() -> None:
    strategy = _composed(resource_tools=[SPEC], resource_max_reread_ratio=RATIO)
    messages = _repeat_conversation("z" * 400, 5_000)
    entry = _size(deepcopy(messages))
    assert int(CEILING * strategy.tool_results.trigger_fraction) < entry <= CEILING

    await strategy(messages)

    assert strategy.resources_latched
    assert _result_of(messages, "a").result == "z" * 400


async def test_the_composition_makes_it_without_the_limit() -> None:
    strategy = _composed(resource_tools=[SPEC])
    messages = _repeat_conversation("z" * 400, 5_000)

    await strategy(messages)

    assert _points_to(messages, "a", "b")


async def test_the_composition_makes_it_once_the_pass_starts_over_budget() -> None:
    strategy = _composed(resource_tools=[SPEC], resource_max_reread_ratio=0.1)
    messages = _repeat_conversation("z" * 3_500, 1_500)
    assert _size(deepcopy(messages)) > CEILING
    assert not _stage(max_reread_ratio=0.1).apply(deepcopy(messages))

    await strategy(messages)

    assert _points_to(messages, "a", "b")
    assert _size(deepcopy(messages)) <= CEILING


def test_moving_an_early_notice_pays_when_the_copy_it_names_is_large() -> None:
    """From a's notice on, b is counted as the notice it becomes, not as its whole text."""
    body = "é" * 20_000
    stage = _stage(max_reread_ratio=2.0)
    first = [*_read("a", body), _filler(10_000), *_read("b", body)]
    stage.apply(first, hold_for_cache=False)
    assert _points_to(first, "a", "b")
    messages = [*first, *_read("c", body)]

    assert stage.apply(messages)
    assert _points_to(messages, "a", "c") and _points_to(messages, "b", "c")


def _interleaved(ratio: float) -> tuple[SupersededResourceCompactionStrategy, list[Message]]:
    stage = _stage(max_reread_ratio=ratio)
    first = [*_read("a0", BIG), _filler(1_000), *_read("b1", SMALL), *_read("a1", BIG)]
    stage.apply(first, hold_for_cache=False)
    assert _points_to(first, "a0", "a1")
    return stage, [*first, *_read("b2", SMALL), *_read("a2", BIG)]


BIG, SMALL = "y" * 10_000, "x" * 2_000


def test_interleaved_groups_are_weighed_from_where_each_notice_starts() -> None:
    """a's notice starts at a0, before b1, so b's saving counts behind it and not the reverse."""
    stage, messages = _interleaved(1.05)

    assert not stage.apply(messages)
    assert _points_to(messages, "a0", "a1")
    assert _result_of(messages, "b1").result == SMALL
    assert _result_of(messages, "a1").result == BIG


def test_interleaved_groups_are_both_made_once_together_they_pay() -> None:
    stage, messages = _interleaved(1.2)

    assert stage.apply(messages)
    assert _points_to(messages, "a0", "a2") and _points_to(messages, "a1", "a2")
    assert _points_to(messages, "b1", "b2")


GROWN = "a" + "9" * 400
SKILL = ResourceTool(TOOL.name, repeated_results=True, repeated_result_min_chars=200)


def _near(extra: int) -> str:
    """A body that much longer than the notice naming the call with the long id."""
    return "x" * (len(_notice(GROWN)) + extra)


def _growing(
    ratio: float, extra: int
) -> tuple[SupersededResourceCompactionStrategy, list[Message]]:
    """b1 starts first; a1's notice moves a0's to name a call with a much longer id."""
    stage = SupersededResourceCompactionStrategy([SKILL], max_reread_ratio=ratio)
    near = _near(extra)
    first = [*_read("b1", "b" * 3_000), _filler(200), *_read("a0", near), *_read("a1", near)]
    stage.apply(first, hold_for_cache=False)
    assert _points_to(first, "a0", "a1")
    return stage, [*first, *_read("b2", "b" * 3_000), *_read(GROWN, near)]


def test_a_notice_that_grows_the_prompt_is_held_while_the_limit_is_on() -> None:
    """b's notice pays alone and is made; a's would add to what b's leaves, so it is held."""
    stage, messages = _growing(2.5, extra=10)

    assert stage.apply(messages)
    assert _points_to(messages, "b1", "b2")
    assert _points_to(messages, "a0", "a1") and _result_of(messages, "a1").result == _near(10)


def test_once_the_limit_is_lifted_a_growing_notice_is_made() -> None:
    stage, messages = _growing(2.5, extra=10)

    assert stage.apply(messages, hold_for_cache=False)
    assert _points_to(messages, "a0", GROWN) and _points_to(messages, "a1", GROWN)


def test_a_notice_is_ranked_from_its_first_item_as_it_stands() -> None:
    """a's notice saves on net but grows a0, so ranked by what it leaves it sorted behind b's."""
    stage, messages = _growing(1.2, extra=500)

    assert not stage.apply(messages)
    assert _points_to(messages, "a0", "a1")
    assert not _points_to(messages, "b1", "b2")


def test_a_growing_notice_does_not_ride_on_a_resource_edit_made_before_it() -> None:
    """The stale read only just pays, so the growth behind it would break the limit."""
    stage = SupersededResourceCompactionStrategy(
        [*OMIT_TOOLS, SKILL], succeeded=maf_file_access_succeeded, max_reread_ratio=0.75
    )
    near = _near(10)
    first = [*_file_read("r1", body="value=" + "v" * 3_000), *_read("a0", near), *_read("a1", near)]
    stage.apply(first, hold_for_cache=False)
    messages = [*first[:2], *_write("w1"), *first[2:], *_read(GROWN, near)]

    assert stage.apply(messages)
    assert _stale(messages, "r1", by="w1")
    assert _points_to(messages, "a0", "a1") and _result_of(messages, "a1").result == near
