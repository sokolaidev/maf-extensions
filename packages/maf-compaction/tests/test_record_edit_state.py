"""Record edits are stored with their shed state as what changed since the edit before.

Each edit holds the shed state of the whole conversation when it was accepted, so storing each
whole grows as edits times sheds: hundreds of megabytes on a long conversation, all of it written
and read again with the session.
"""

from __future__ import annotations

import json

from test_record_budget import _strategy, _Summarizer

from maf_compaction._record_replay import RecordEdit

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
        for entry in state["record_edits"]
    )
    whole = sum(len(edit.shed_ids) for edit in edits)
    # Each edit adds its new sheds and releases one, and takes back the one released before.
    assert stored <= EDITS * (SHED_PER_EDIT + 2)
    assert whole > 50 * stored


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
    state.pop("record_edits")
    state.update(legacy)

    strategy.restore_session_state(state)

    assert [e.shed_ids for e in strategy._record_order] == [e.shed_ids for e in edits]
    assert [e.shed_groups for e in strategy._record_order] == [sorted(e.shed_groups) for e in edits]
    assert strategy.session_state()["record_edits"]


def test_an_edit_appended_after_a_read_is_stored_after_the_ones_before() -> None:
    edits = _edits(6)
    strategy = _strategy(_Summarizer(), budget=100_000)
    strategy._record_order.extend(edits[:4])
    first = strategy.session_state()["record_edits"]
    strategy._record_order.extend(edits[4:])

    second = strategy.session_state()["record_edits"]

    assert second[:4] == first
    cold = _strategy(_Summarizer(), budget=100_000)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    assert [e.shed_ids for e in cold._record_order] == [e.shed_ids for e in edits]


def test_a_change_to_one_read_of_session_state_reaches_no_later_read() -> None:
    edits = _edits(4)
    strategy = _strategy(_Summarizer(), budget=100_000)
    strategy._record_order.extend(edits)
    read = strategy.session_state()["record_edits"]
    for entry in read:
        for value in entry.values():
            if isinstance(value, list):
                value.append("changed by a host")

    cold = _strategy(_Summarizer(), budget=100_000)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))

    assert [e.shed_ids for e in cold._record_order] == [e.shed_ids for e in edits]
    assert [e.members for e in cold._record_order] == [e.members for e in edits]
