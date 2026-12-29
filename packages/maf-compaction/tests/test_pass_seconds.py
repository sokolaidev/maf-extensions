"""A pass says how long each of its stages took, so a slow one is read from the log (#3268)."""

from __future__ import annotations

import copy
import dataclasses
import logging
import re
from collections import Counter
from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import asynccontextmanager

import pytest
from agent_framework import AgentSession, Content, Message, create_harness_agent
from agent_framework._compaction import EXCLUDED_KEY
from test_call_carryover import (
    _HARNESS_CALLS,
    _budget,
    _compact,
    _read,
    _Rebuilding,
    _registry,
    _Scripted,
    _transcript,
)
from test_pass_cost import _applied
from test_record_budget import TOKENIZER, _history, _strategy, _Summarizer

from maf_compaction import (
    CompactionBudgetExceeded,
    CompactionMiddlewareProvider,
    InMemoryViewStore,
    SessionCompactionProvider,
    SessionToolResultRecallMiddleware,
    _composed,
    _session,
)
from maf_compaction._pass_seconds import (
    WALK_MISSES_NAMED,
    PassSeconds,
    PassStage,
    WalkCount,
    WalkMiss,
    walk_misses_summary,
    walk_summary,
)
from maf_compaction._record_replay import (
    MISS_NO_WINDOW,
    MessageKeyCache,
    RecordEdit,
    ReplayView,
    miss_reason,
)

pytestmark = pytest.mark.anyio

_LOGGER = "maf_compaction"
_PASS = "Compaction pass: mode="
_STORED_PASS = "Compaction stored pass: "
_TURN = "Compaction persisted view turn:"
_MISSED = "Compaction record edits tried and not found: "
_SECONDS = re.compile(r"total=\d+\.\d( [a-z_]+=\d+\.\d)*")
_WALKED = re.compile(r"; record edits: ((?:[a-z]+=\d+ ?)+)[.;]")
_STAGES = [stage.value for stage in PassStage]
#: What a per-call pass goes through when it starts from the handed list and changes it.
_FULL_PASS = [
    stage.value for stage in PassStage if stage not in (PassStage.DECISIONS, PassStage.HOST)
]


class _Clock:
    """A clock a test moves by hand."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def _ticking() -> Callable[[], float]:
    """A clock that moves one second every time it is read, so every stage entered is measured."""
    read = iter(range(1_000_000))
    return lambda: float(next(read))


def _lines(caplog: pytest.LogCaptureFixture, prefix: str) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith(prefix)]


def _timed(line: str) -> dict[str, float]:
    """The seconds a line ends with, by name and in the order the line gives them."""
    seconds = line.rpartition("seconds: ")[2]
    assert _SECONDS.fullmatch(seconds), line
    return {name: float(value) for name, value in (part.split("=") for part in seconds.split())}


def _walked(line: str) -> dict[str, int]:
    """What a line says its walks of the record edits did, by name; empty when it says nothing."""
    found = _WALKED.search(line)
    if found is None:
        return {}
    return {name: int(value) for name, value in (part.split("=") for part in found[1].split())}


def test_walks_are_named_with_the_edits_and_each_count_above_zero() -> None:
    counts = Counter({WalkCount.WALKS: 2, WalkCount.MATCHED: 1, WalkCount.UNAVAILABLE: 7})
    counts[WalkCount.TRIED] += 1
    counts[WalkCount.EDITS] += 10
    counts[WalkCount.INDEXED] += 2
    counts[WalkCount.RECOVERED] += 1

    assert walk_summary(counts) == (
        "walks=2 edits=10 indexed=2 unavailable=7 tried=1 recovered=1 matched=1"
    )
    counts[WalkCount.UNANCHORED] += 3
    assert walk_summary(counts).endswith(" matched=1 unanchored=3")
    assert walk_summary(Counter({WalkCount.WALKS: 2})) == ""
    assert walk_summary(Counter({WalkCount.TRIED: 1})) == ""


async def test_a_pass_line_counts_what_its_walks_of_the_record_edits_did(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """On a list that holds every edit, each walk skips each edit; on one without, it matches."""
    strategy, _, applied, handed = await _applied()
    edits = len(strategy._record_order)

    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await strategy.compact_before(applied, options={})
        await strategy.compact_before(handed, options={})

    steady, put_back = (_walked(line) for line in _lines(caplog, _PASS))
    assert steady[WalkCount.WALKS] >= 1
    assert steady[WalkCount.EDITS] == steady[WalkCount.WALKS] * edits
    assert steady[WalkCount.UNAVAILABLE] == steady[WalkCount.EDITS]
    assert put_back[WalkCount.EDITS] == put_back[WalkCount.WALKS] * edits
    assert WalkCount.TRIED not in steady and WalkCount.MATCHED not in steady
    assert put_back[WalkCount.MATCHED] >= 1
    assert put_back[WalkCount.TRIED] >= put_back[WalkCount.MATCHED]


def test_unmatched_edits_are_named_by_position_with_what_the_walk_saw() -> None:
    misses = {
        7: WalkMiss("reshape", 30, 0, 60, keyed=False, staged=False, released=False),
        2: WalkMiss("merge", 5, 4, 5, keyed=True, staged=True, released=True, tries=3, why="w=1"),
    }

    assert walk_misses_summary(misses, 210) == (
        "2 of 210: 2 merge:5 4/5 ksr x3 w=1, 7 reshape:30 0/60 -"
    )
    assert walk_misses_summary({}, 210) == ""


def test_unmatched_edits_past_the_named_ones_are_counted() -> None:
    miss = WalkMiss("merge", 2, 2, 2, keyed=True, staged=False, released=False)
    misses = dict.fromkeys(range(WALK_MISSES_NAMED + 3), miss)

    line = walk_misses_summary(misses, 100)

    assert line.count(" merge:2 2/2 k") == WALK_MISSES_NAMED
    assert line.endswith(f", {WALK_MISSES_NAMED - 1} merge:2 2/2 k, +3 more")


async def test_an_edit_tried_and_not_found_is_named_after_the_pass_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An edit whose records are all on the list but whose window is not: tried on every walk."""
    strategy, _, _, handed = await _applied()
    edits = len(strategy._record_order)
    lost = strategy._record_order[0]
    # A fingerprint kept twice is one record to find, not two.
    strategy._record_order[0] = dataclasses.replace(
        lost, sources="v2:none:", window="w1:none:", members=[*lost.members, lost.members[0]]
    )

    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await strategy.compact_before(copy.deepcopy(handed), options={})
        await strategy.compact_stored(copy.deepcopy(handed))

    messages = [r.getMessage() for r in caplog.records]
    after = [at for at, message in enumerate(messages) if message.startswith(_MISSED)]
    for prefix, at in zip((_PASS, _STORED_PASS), after, strict=True):
        (line,) = _lines(caplog, prefix)
        assert messages[at - 1] == line
        missed = messages[at]
        tries = _walked(line.replace("pass: ", "pass: ; "))[WalkCount.TRIED]
        kind = "reshape" if lost.text is None else "merge"
        members = len(set(lost.members))
        again = f" x{tries}" if tries > 1 else ""
        assert (
            missed == f"{_MISSED}1 of {edits}: 0 {kind}:{lost.count} {members}/{members} ks{again}"
            f" groups={lost.count}/{lost.count}"
        )
    assert strategy._walk_misses == {}


def _lost(sources: str, members: list[str], window: str | None = None) -> RecordEdit:
    return RecordEdit(sources, 2, "merged", [], [], [], members, window)


def test_an_edit_whose_key_several_windows_share_is_said_to_be_ambiguous() -> None:
    view = ReplayView([])
    groups = [{"start_index": index, "end_index": index} for index in range(9)]
    view.windows.current[(False, 2)] = {"key": [0, 3, 7]}

    assert miss_reason(view, groups, _lost("v2:key:", ["a"]), False) == "ambiguous=3"
    # Another group list's windows, or another width's, are not this edit's, and an edit
    # that keeps no fingerprints has nothing to place.
    assert miss_reason(view, [], _lost("v2:key:", []), True) == MISS_NO_WINDOW


async def test_an_edit_the_line_only_counts_is_given_no_reason(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    strategy, _, applied, _ = await _applied()
    view = ReplayView(applied)
    edit = strategy._record_order[0]
    asked: list[RecordEdit] = []

    order: list[str] = []
    counted = type(strategy)._available_record_members

    def reason(view: ReplayView, groups: object, edit: RecordEdit, kind: object) -> str:
        asked.append(edit)
        order.append("reason")
        return "asked"

    def count(base: ReplayView) -> set[str]:
        order.append("count")
        return counted(base)

    assert edit.members
    monkeypatch.setattr(_composed, "miss_reason", reason)
    monkeypatch.setattr(type(strategy), "_available_record_members", staticmethod(count))
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        for position in range(WALK_MISSES_NAMED + 2):
            strategy._note_walk_miss(view, view, position, edit, released=False)
        assert len(asked) == WALK_MISSES_NAMED
        # The reason reads what the comparison cached, so it is asked before the count adds to it.
        assert order[:2] == ["reason", "count"]
        assert [miss.why for miss in strategy._walk_misses.values()].count("") == 2
        # A lower position tried again is still one of those named.
        strategy._note_walk_miss(view, view, 3, edit, released=False)
    assert len(asked) == WALK_MISSES_NAMED + 1 and strategy._walk_misses[3].tries == 2


def test_windows_refused_over_reasoning_are_not_counted_as_ambiguous() -> None:
    """Two windows hold the key and reasoning the edit excluded is included behind both."""
    view = ReplayView([])
    groups = [{"start_index": index, "end_index": index} for index in range(8)]
    view.windows.current[(False, 2)] = {"key": [0, 3]}
    view.windows.included_reasoning = {6: "thought"}

    assert miss_reason(view, groups, _lost("v2:key:thought", ["a"]), False) == "reasoning"
    # Behind the first of three only, the other two stand.
    view.windows.current[(False, 2)] = {"key": [0, 3, 6]}
    view.windows.included_reasoning = {2: "thought"}
    assert miss_reason(view, groups, _lost("v2:key:thought", ["a"]), False) == "ambiguous=2"
    # Reasoning the edit did not exclude refuses nothing.
    view.windows.included_reasoning = {7: "another"}
    assert miss_reason(view, groups, _lost("v2:key:thought", ["a"]), False) == "ambiguous=3"


def test_an_older_key_is_counted_only_when_no_window_stood() -> None:
    view = ReplayView([])
    groups = [{"start_index": index, "end_index": index} for index in range(8)]
    view.windows.current[(False, 2)] = {"key": [0, 3]}
    view.windows.legacy[(False, 2)] = {"key": [5, 6]}

    assert miss_reason(view, groups, _lost("v2:key:", ["a"]), False) == "ambiguous=2"
    del view.windows.current[(False, 2)]
    view.windows.legacy[(False, 2)]["key"].append(1)
    assert miss_reason(view, groups, _lost("v2:key:", ["a"]), False) == "ambiguous=3"


async def test_nothing_is_collected_for_the_line_when_info_is_off(
    caplog: pytest.LogCaptureFixture,
) -> None:
    strategy, _, _, handed = await _applied()
    lost = strategy._record_order[0]
    strategy._record_order[0] = dataclasses.replace(lost, sources="v2:none:", window="w1:none:")
    strategy._walk_counts.clear()

    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        strategy._replay_record_edits(copy.deepcopy(handed))

    assert strategy._walk_counts[WalkCount.TRIED] > strategy._walk_counts[WalkCount.MATCHED]
    assert strategy._walk_misses == {}


def test_an_edit_no_window_holds_says_how_its_records_lie() -> None:
    """Fingerprints are read from what the comparison cached: an unread message is not looked at."""
    messages = [Message("assistant", [f"record {index}"]) for index in range(6)]
    messages[1] = Message("tool", [Content.from_function_result(call_id="call", result="read")])
    for hidden in (messages[1], messages[5]):
        hidden.additional_properties[EXCLUDED_KEY] = True
    view = ReplayView(messages)
    view.message_keys.update({0: "a", 1: "other", 2: "b", 3: "a", 5: "b"})
    groups = [{"start_index": index, "end_index": index} for index in range(6)]

    said = miss_reason(view, groups, _lost("v2:key:", ["a", "b", "gone"]), False)

    assert said == "groups=3/2 span=4 outside=1 copies=1 between=1 hidden=1 calls=1"
    assert set(view.message_keys) == {0, 1, 2, 3, 5}
    assert miss_reason(view, groups[2:3], _lost("v2:key:", ["b"]), False) == "groups=1/2"


async def test_only_a_second_comparison_is_flagged_as_one() -> None:
    """A copy made to put an edit's excluded records back is counted either way.

    It is a second comparison only when one of them is the edit's own.
    """
    strategy, _, applied, _ = await _applied()
    merge = next(edit for edit in strategy._record_order if edit.text is not None)
    view = ReplayView(applied)
    on_the_list = strategy._available_record_members(view)
    replaced = strategy._possible_record_members(view) - on_the_list
    flagged: list[bool] = []

    for member in (min(on_the_list), min(replaced)):
        lost = dataclasses.replace(merge, sources="v2:none:", window="w1:none:", members={member})
        strategy._walk_counts.clear()
        assert strategy._match_record_edit(ReplayView(applied), lost) is None
        assert strategy._walk_counts[WalkCount.RECOVERED] == 1
        flagged.append(strategy._compared_released)

    assert flagged == [False, True]


async def test_a_pass_whose_tried_edits_were_all_found_names_none(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A merge a batch stopped at is tried again on its own, so only that try can miss."""
    strategy, _, applied, handed = await _applied()

    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await strategy.compact_before(applied, options={})
        await strategy.compact_before(handed, options={})
        await strategy.compact_stored(handed)

    put_back = _walked(_lines(caplog, _PASS)[1])
    assert put_back[WalkCount.MATCHED] >= 1
    assert not _lines(caplog, _MISSED)


async def test_a_pass_with_no_record_edit_says_nothing_of_walks(
    caplog: pytest.LogCaptureFixture,
) -> None:
    strategy = _strategy(_Summarizer(), budget=100_000)

    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await strategy.compact_before(_history(2), options={})

    (line,) = _lines(caplog, _PASS)
    assert "record edits" not in line


async def test_a_stored_pass_counts_its_walks_before_its_seconds(
    caplog: pytest.LogCaptureFixture,
) -> None:
    strategy, _, applied, _ = await _applied()

    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await strategy.compact_stored(applied)

    (line,) = _lines(caplog, _STORED_PASS)
    walked = _walked(line.replace("pass: ", "pass: ; "))
    assert walked[WalkCount.EDITS] == walked[WalkCount.WALKS] * len(strategy._record_order)
    assert _timed(line)


async def test_the_edits_counted_are_those_a_walk_began_with() -> None:
    """A pass accepts edits after its walks, which the walks did not go through."""
    strategy, _, applied, _ = await _applied()
    walked = len(strategy._record_order)
    strategy._walk_counts.clear()

    strategy._replay_record_edits(applied)
    strategy._record_order.extend(strategy._record_order[:1])

    # One copy of the list to index the reshapes, then every edit skipped.
    assert strategy._walk_note() == (
        f"; record edits: walks=1 edits={walked} indexed=1 unavailable={walked}"
    )


async def test_a_replay_made_on_copies_first_counts_both_of_its_walks() -> None:
    strategy, _, _, handed = await _applied()
    edits = len(strategy._record_order)
    strategy._walk_counts.clear()

    assert strategy._replay_record_edits_previewed(handed, False, MessageKeyCache())

    counts = strategy._walk_counts
    assert counts[WalkCount.WALKS] == 2
    assert counts[WalkCount.EDITS] == 2 * edits
    assert counts[WalkCount.MATCHED] >= 2 and counts[WalkCount.MATCHED] % 2 == 0


def test_stages_are_named_in_pass_order_and_an_inner_one_is_not_counted_twice() -> None:
    clock = _Clock()
    seconds = PassSeconds(clock)
    with seconds.stage(PassStage.CARRY):
        clock.now = 2.0
    with seconds.stage(PassStage.CHAIN):
        clock.now = 3.0
        with seconds.stage(PassStage.REPLAY):
            clock.now = 7.0
        clock.now = 7.5
    clock.now = 9.0

    assert seconds.summary() == "total=9.0 replay=4.0 chain=1.5 carry=2.0"


def test_a_stage_too_short_to_measure_is_left_out() -> None:
    clock = _Clock()
    seconds = PassSeconds(clock)
    with seconds.stage(PassStage.HANDED):
        clock.now = 0.04

    assert seconds.summary() == "total=0.0"


def test_a_stage_that_fails_keeps_its_time() -> None:
    clock = _Clock()
    seconds = PassSeconds(clock)

    def fail() -> None:
        clock.now = 5.0
        raise RuntimeError

    with pytest.raises(RuntimeError), seconds.stage(PassStage.RECORDS):
        fail()

    assert seconds.summary() == "total=5.0 records=5.0"


async def test_each_pass_line_ends_with_its_seconds_by_stage(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_composed, "PassSeconds", lambda: PassSeconds(_ticking()))
    transcript = _transcript(14, 10, 6)
    strategy = _strategy(_Summarizer(), budget=_budget(transcript, 0.6), policy="shed")
    host = _Rebuilding(transcript)

    with caplog.at_level(logging.INFO, logger=_LOGGER):
        for call in (1, 2):
            await _compact(strategy, host.hand())
            host.answered(call)

    first, second = (_timed(line) for line in _lines(caplog, _PASS))
    assert list(first) == ["total", *_FULL_PASS]
    assert first["total"] > sum(first[stage] for stage in _FULL_PASS)
    resumed = [name for name in second if name != "total"]
    assert resumed == [stage for stage in _STAGES if stage in resumed]
    assert PassStage.RESUME in resumed


async def test_a_pass_that_fails_still_says_how_long_it_took(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    strategy = _strategy(_Summarizer(), budget=100_000)

    def over(options: object) -> int:
        raise CompactionBudgetExceeded(10, 1)

    monkeypatch.setattr(strategy, "sending_budget", over)
    with caplog.at_level(logging.INFO, logger=_LOGGER), pytest.raises(CompactionBudgetExceeded):
        await strategy.compact_before(_history(2), options={})

    (line,) = _lines(caplog, _PASS)
    assert list(_timed(line)) == ["total"]
    assert strategy._pass_seconds is None


async def test_a_background_worker_keeps_out_of_the_pass_it_runs_beside() -> None:
    strategy = _strategy(_Summarizer(), budget=100_000)
    strategy._pass_seconds = PassSeconds()

    worker = strategy._record_worker(100_000, lambda *answer: None, lambda: True)

    assert worker._pass_seconds is None
    assert worker._walk_counts is not strategy._walk_counts
    assert worker._walk_misses is not strategy._walk_misses


async def test_a_stored_pass_logs_its_stages_on_one_line(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_composed, "PassSeconds", lambda: PassSeconds(_ticking()))
    transcript = _transcript(14, 10, 6)
    strategy = _strategy(_Summarizer(), budget=_budget(transcript, 0.6), policy="shed")

    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await strategy.compact_stored(copy.deepcopy(transcript))

    (line,) = _lines(caplog, _STORED_PASS)
    stages = _timed(line)
    assert {PassStage.HANDED, PassStage.DECISIONS, PassStage.REPLAY} <= set(stages)
    assert not _lines(caplog, _PASS)


async def test_a_stored_pass_counts_noting_the_handed_form_as_handed(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _Clock()

    @asynccontextmanager
    async def noting(messages: Sequence[Message]) -> AsyncGenerator[None]:
        clock.now += 2.0
        yield
        clock.now += 3.0

    monkeypatch.setattr(_composed, "PassSeconds", lambda: PassSeconds(clock))
    monkeypatch.setattr(_composed, "handed_form", noting)
    strategy = _strategy(_Summarizer(), budget=100_000)

    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await strategy.compact_stored(_history(2))

    (line,) = _lines(caplog, _STORED_PASS)
    assert _timed(line) == {"total": 5.0, PassStage.HANDED: 5.0}


async def test_a_stored_pass_with_no_stored_view_logs_its_stages_too(
    caplog: pytest.LogCaptureFixture,
) -> None:
    transcript = _transcript(14, 10, 6)
    registry = _registry(_budget(transcript, 0.6), [])
    session = AgentSession(session_id="plain")
    session.state["in_memory"] = {"messages": copy.deepcopy(transcript)}
    provider = SessionCompactionProvider(registry, tokenizer=TOKENIZER, before=False)

    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await provider.after_run(agent=None, session=session, context=None, state={})

    (line,) = _lines(caplog, _STORED_PASS)
    assert "total" in _timed(line)


async def test_a_turn_line_says_what_the_view_store_cost_its_passes(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_session, "monotonic", _ticking())
    transcript = _transcript(14, 10, 6)
    registry = _registry(_budget(transcript, 0.6), [], view_store=InMemoryViewStore())
    agent = create_harness_agent(
        client=_Scripted(),
        name="timed",
        tools=[_read],
        disable_compaction=True,
        disable_web_search=True,
        disable_file_memory=True,
        disable_todo=True,
        disable_mode=True,
        context_providers=[
            CompactionMiddlewareProvider(
                [SessionToolResultRecallMiddleware(registry, compact_before=True)]
            )
        ],
    )
    session = agent.create_session()

    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await agent.run(transcript, session=session)
        registry.release_carried_view(session.session_id)

    assert (
        _lines(caplog, "Compaction view save:")
        == ["Compaction view save: seconds=1.000"] * _HARNESS_CALLS
    )
    (line,) = _lines(caplog, _TURN)
    assert line.endswith(f". seconds: read={_HARNESS_CALLS}.0 write={_HARNESS_CALLS}.0"), line
