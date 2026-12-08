"""Record edits are stored with their shed state as what changed since the edit before.

Each edit holds the shed state of the whole conversation when it was accepted, so storing each
whole grows as edits times sheds: hundreds of megabytes on a long conversation, all of it written
and read again with the session.
"""

from __future__ import annotations

import json
from dataclasses import replace
from itertools import pairwise
from typing import Any

import pytest
from agent_framework._compaction import annotate_message_groups
from test_record_budget import _history, _strategy, _Summarizer

from maf_compaction import _composed as composed_module
from maf_compaction._composed import _Kept, _numbering_chars, _view_decisions
from maf_compaction._record_parts import numbered_records
from maf_compaction._record_replay import (
    RecordEdit,
    edit_state,
    journal_edit_states,
    journal_texts,
)
from maf_compaction._saved_view import _layout_digest
from maf_compaction._toolsummary import build_record_message
from maf_compaction._view_digest import json_digest

EDITS = 120
SHED_PER_EDIT = 25


def _edits(count: int = EDITS) -> list[RecordEdit]:
    """Edits accepted one after another while the conversation keeps shedding, a few released."""
    edits: list[RecordEdit] = []
    for index in range(count):
        shed = {f"msg_{n:05d}" for n in range((index + 1) * SHED_PER_EDIT)}
        shed.discard(f"msg_{index:05d}")
        groups = [f"group-{n:04d}" for n in range(index // 2 + 1)]
        edits.append(
            RecordEdit(
                f"v2:sources-{index}",
                3,
                f"record {index}" if index % 7 else None,
                ["summary-0"] if index > EDITS // 2 else [],
                sorted(shed),
                list(reversed(groups)),
                [f"member-{index}-{n}" for n in range(3)],
            )
        )
    return edits


def _round_trip(edits: list[RecordEdit]) -> tuple[dict, list[RecordEdit]]:
    strategy = _strategy(_Summarizer(), budget=100_000)
    strategy._record_order.extend(edits)
    state = json.loads(json.dumps(strategy.session_state()))
    cold = _strategy(_Summarizer(), budget=100_000)
    cold.restore_session_state(state)
    return state, cold._record_order


def test_record_edits_come_back_whole_from_what_changed_between_them() -> None:
    edits = _edits()

    state, restored = _round_trip(edits)

    assert "record_order" not in state
    assert [(e.sources, e.text, e.summaries, e.members) for e in restored] == [
        (e.sources, e.text, e.summaries, e.members) for e in edits
    ]
    assert [e.shed_ids for e in restored] == [e.shed_ids for e in edits]
    assert [e.shed_groups for e in restored] == [sorted(e.shed_groups) for e in edits]


def test_stored_shed_state_grows_with_the_changes_not_with_edits_times_sheds() -> None:
    edits = _edits()

    state, _ = _round_trip(edits)

    stored = sum(
        len(entry["shed_ids_added"]) + len(entry["shed_ids_dropped"])
        for entry in journal_edit_states(state["record_journal"])
    )
    whole = sum(len(edit.shed_ids) for edit in edits)
    # Each edit adds its new sheds and releases one, and takes back the one released before.
    assert stored <= EDITS * (SHED_PER_EDIT + 2)
    assert whole > 50 * stored


def _put_back(times: int, text: str) -> list[RecordEdit]:
    """One replacement journaled again each time it was put back under other prerequisites."""
    return [
        RecordEdit(
            "v2:sources",
            3,
            [text, "second part"] if index % 2 else text,
            [f"summary-{index}"],
            [f"msg_{index:05d}"],
            [],
            ["member-a", "member-b"],
        )
        for index in range(times)
    ]


def test_a_text_journaled_many_times_is_stored_once() -> None:
    text = "a record of what the tools returned. " * 400
    edits = _put_back(40, text)

    state, restored = _round_trip(edits)

    journal = state["record_journal"]
    assert journal["texts"] == [text, [text, "second part"]]
    assert journal["members"] == [["member-a", "member-b"]]
    assert len(json.dumps(journal)) < 3 * len(text)
    assert restored == edits
    assert all(first.members is not second.members for first, second in pairwise(restored))


@pytest.mark.parametrize("field", ["text", "members"])
@pytest.mark.parametrize("position", [-1, 2, True, "0", 0.0])
def test_a_journal_that_names_an_entry_it_lacks_is_refused_and_changes_nothing(
    field: str, position: object
) -> None:
    strategy = _strategy(_Summarizer(), budget=100_000)
    strategy._record_order.extend(_put_back(2, "a record"))
    before = json.loads(json.dumps(strategy.session_state()))
    state = json.loads(json.dumps(before))
    assert len(state["record_journal"]["texts"]) == 2
    state["record_journal"]["members"].append(["another"])
    state["record_journal"]["edits"][0][field] = position
    state["shed_ids"] = ["msg_00009"]

    with pytest.raises(ValueError, match="record journal names an entry"):
        strategy.restore_session_state(state)

    assert strategy.session_state() == before


@pytest.mark.parametrize(
    ("table", "held"),
    [
        ("texts", "a record"),
        ("texts", [None, "a record"]),
        ("texts", [7, "a record"]),
        ("texts", [["a part", 7], "a record"]),
        ("texts", {"0": "a record"}),
        ("members", "ab"),
        ("members", ["member-a"]),
        ("members", [["member-a", None]]),
        ("members", [None]),
    ],
)
def test_a_journal_whose_tables_hold_something_else_is_refused_and_changes_nothing(
    table: str, held: object
) -> None:
    strategy = _strategy(_Summarizer(), budget=100_000)
    strategy._record_order.extend(_put_back(2, "a record"))
    before = json.loads(json.dumps(strategy.session_state()))
    state = json.loads(json.dumps(before))
    state["record_journal"][table] = held
    state["shed_ids"] = ["msg_00009"]

    with pytest.raises(ValueError, match=f"record journal holds {table}"):
        strategy.restore_session_state(state)

    assert strategy.session_state() == before


@pytest.mark.parametrize("bodies", [[], [""], ["one"], ["a\nb", "", "c" * 40] * 5])
def test_the_length_of_a_transcript_is_told_from_its_bodies(bodies: list[str]) -> None:
    told = sum(len(body) for body in bodies) + _numbering_chars(len(bodies))
    assert told == len(numbered_records(bodies))


@pytest.mark.parametrize("count", [9, 10, 11, 99, 100, 101, 999, 1000, 5000, 123_456])
def test_the_numbering_of_a_long_run_is_counted_without_a_step_a_record(count: int) -> None:
    """A history of thousands of records is tried from its whole length down (review of #3267)."""
    assert _numbering_chars(count) == len(numbered_records([""] * count))


@pytest.mark.anyio
async def test_a_run_no_kept_record_has_the_length_of_is_not_read(monkeypatch) -> None:
    """Records that share a first line are told apart by count and length, each in one step:
    no run is rendered, and none of its lengths is read again (review of #3267)."""
    strategy = _strategy(_Summarizer(), budget=100_000, share=0.001, cap=None)
    assert await strategy._merge_batches(_history(4), None, 0.001)
    strategy._record_order.clear()
    kept = next(iter(strategy._kept_records.values()))
    shared = [
        build_record_message(f"same first line\n{index} " + "x" * index) for index in range(60)
    ]
    annotate_message_groups(shared)
    head = composed_module._head("1. same first line")
    bodies = [(f"same first line\n{index} " + "x" * index).strip() for index in range(2)]
    strategy._kept_records = {
        (f"digest-{count}", count): replace(kept, head=head, chars=1) for count in range(1, 30)
    }
    # One kept record with the length of the first two records, and another transcript.
    strategy._kept_records[("digest-2", 2)] = replace(
        kept, head=head, chars=len(numbered_records(bodies))
    )
    rendered: list[int] = []
    transcript = composed_module._transcript

    def counted(messages, groups, **options):
        rendered.append(len(groups))
        return transcript(messages, groups, **options)

    monkeypatch.setattr(composed_module, "_transcript", counted)

    assert not strategy._keep_records(shared)

    assert rendered == [2]


def test_the_texts_of_a_journal_are_checked_once_for_every_kept_record(monkeypatch) -> None:
    strategy = _strategy(_Summarizer(), budget=100_000)
    strategy._record_order.extend(
        RecordEdit(f"v2:sources-{n}", 1, f"text-{n}", [], [], [], [f"member-{n}"]) for n in range(3)
    )
    strategy._kept_records = {(f"digest-{n}", 1): _Kept(f"text-{n}", "head", 9) for n in range(3)}
    state = json.loads(json.dumps(strategy.session_state()))
    assert all("journal_text" in entry for entry in state["kept_records"])
    checks: list[int] = []

    def checked(journal: dict[str, Any]) -> list[Any]:
        checks.append(len(journal["texts"]))
        return journal_texts(journal)

    monkeypatch.setattr(composed_module, "journal_texts", checked)
    restored = _strategy(_Summarizer(), budget=100_000)
    restored.restore_session_state(state)
    assert restored._kept_records == strategy._kept_records
    assert checks == [3]


def test_a_view_bound_to_whole_edits_is_bound_to_the_same_edits_journaled() -> None:
    """A stored view is bound to a digest of the decisions; the journal must not move it."""
    strategy = _strategy(_Summarizer(), budget=100_000)
    strategy._record_order.extend(_put_back(6, "a record"))
    state = strategy.session_state()
    whole = dict(state)
    whole["record_edits"] = journal_edit_states(whole.pop("record_journal"))
    assert whole["record_edits"] == [
        edit_state(edit, previous) for previous, edit in pairwise([None, *strategy._record_order])
    ]

    assert json_digest(_view_decisions(whole)) == strategy.view_decisions_digest()
    assert _view_decisions(whole) == _view_decisions(state)
    # A portable view is bound to the whole state.
    assert _layout_digest(whole, "layout") == _layout_digest(state, "layout")


def test_state_written_before_keeps_its_edits() -> None:
    edits = _edits(5)
    legacy = {
        "record_order": [
            {
                "sources": e.sources,
                "count": e.count,
                "text": e.text,
                "summaries": e.summaries,
                "shed_ids": e.shed_ids,
                "shed_groups": e.shed_groups,
                "members": e.members,
            }
            for e in edits
        ]
    }
    strategy = _strategy(_Summarizer(), budget=100_000)
    state = strategy.session_state()
    state.pop("record_journal")
    state.update(legacy)

    strategy.restore_session_state(state)

    assert [e.shed_ids for e in strategy._record_order] == [e.shed_ids for e in edits]
    assert [e.shed_groups for e in strategy._record_order] == [sorted(e.shed_groups) for e in edits]
    assert journal_edit_states(strategy.session_state()["record_journal"])


def test_an_edit_appended_after_a_read_is_stored_after_the_ones_before() -> None:
    edits = _edits(6)
    strategy = _strategy(_Summarizer(), budget=100_000)
    strategy._record_order.extend(edits[:4])
    first = journal_edit_states(strategy.session_state()["record_journal"])
    strategy._record_order.extend(edits[4:])

    second = journal_edit_states(strategy.session_state()["record_journal"])

    assert second[:4] == first
    cold = _strategy(_Summarizer(), budget=100_000)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    assert [e.shed_ids for e in cold._record_order] == [e.shed_ids for e in edits]


def test_a_change_to_one_read_of_session_state_reaches_no_later_read() -> None:
    edits = _edits(4)
    strategy = _strategy(_Summarizer(), budget=100_000)
    strategy._record_order.extend(edits)
    journal = strategy.session_state()["record_journal"]
    for entry in [*journal["edits"], *journal["members"], *journal["texts"]]:
        for value in entry.values() if isinstance(entry, dict) else [entry]:
            if isinstance(value, list):
                value.append("changed by a host")

    cold = _strategy(_Summarizer(), budget=100_000)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))

    assert [e.shed_ids for e in cold._record_order] == [e.shed_ids for e in edits]
    assert [e.members for e in cold._record_order] == [e.members for e in edits]
