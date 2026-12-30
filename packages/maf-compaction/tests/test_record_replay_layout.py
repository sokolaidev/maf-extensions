"""A walk applies a merge from the record layout the merge was found in, and reads it once."""

from __future__ import annotations

from collections import Counter
from typing import Any

import pytest
from agent_framework import Message
from test_record_replay_counts import _MERGES, _journal, _restored

from maf_compaction import ToolResultAnchoredSummarizationCompactionStrategy, _toolsummary
from maf_compaction._pass_seconds import WalkCount
from maf_compaction._preserve import is_preserved
from maf_compaction._toolsummary import active_record_groups

pytestmark = pytest.mark.anyio

_Records = ToolResultAnchoredSummarizationCompactionStrategy


def _state(messages: list[Message]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    return [(message.to_dict(), message.additional_properties) for message in messages]


async def test_a_merge_put_back_reads_the_record_layout_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    edits, shed = await _journal()
    cold, messages = _restored(edits, shed)
    reads: Counter[str] = Counter()
    recall_results = _toolsummary._recall_results

    def counted(*args: Any) -> dict[int, str]:
        reads["layout"] += 1
        return recall_results(*args)

    monkeypatch.setattr(_toolsummary, "_recall_results", counted)

    assert cold._replay_record_edits(messages)

    assert cold._walk_counts[WalkCount.MATCHED] == _MERGES
    # Where each merge is looked for, and neither where it is checked nor behind it.
    assert reads["layout"] == _MERGES


async def test_a_merge_applied_from_the_layout_is_the_one_read_afresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    edits, shed = await _journal()
    cold, messages = _restored(edits, shed)
    control, afresh = _restored(edits, shed)
    consolidate = _Records.consolidate_records
    handed: list[bool] = []

    def without_layout(self: _Records, *args: Any, layout: Any = None, **kwargs: Any) -> None:
        handed.append(layout is not None)
        consolidate(self, *args, **kwargs)

    assert cold._replay_record_edits(messages)
    monkeypatch.setattr(_Records, "consolidate_records", without_layout)
    assert control._replay_record_edits(afresh)

    assert handed == [True] * _MERGES
    assert _state(messages) == _state(afresh)
    records = active_record_groups(messages)
    assert all(
        is_preserved(message)
        for group in records
        for message in messages[group["start_index"] : group["end_index"] + 1]
    )
    assert (
        cold.tool_results._records_in_conversation == control.tool_results._records_in_conversation
    )


async def test_an_overridden_record_phase_is_handed_what_it_always_was() -> None:
    """A host's override need not know of the layout."""
    edits, shed = await _journal()
    stock, messages = _restored(edits, shed)
    cold, overridden = _restored(edits, shed)
    applied: list[int] = []

    class _Host(_Records):
        def consolidate_records(  # type: ignore[override]
            self,
            messages: list[Message],
            groups: list[dict[str, Any]],
            text: Any,
            *,
            replay: bool = False,
            keys: Any = None,
            lineage: str | None = None,
        ) -> None:
            applied.append(len(groups))
            super().consolidate_records(
                messages, groups, text, replay=replay, keys=keys, lineage=lineage
            )

    cold.tool_results.__class__ = _Host

    assert stock._replay_record_edits(messages)
    assert cold._replay_record_edits(overridden)

    assert len(applied) == _MERGES
    assert _state(messages) == _state(overridden)


async def test_an_override_on_the_instance_is_handed_what_it_always_was(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One set on the strategy itself is no class's, so the check of the phases misses it."""
    edits, shed = await _journal()
    stock, messages = _restored(edits, shed)
    cold, overridden = _restored(edits, shed)
    consolidate = cold.tool_results.consolidate_records
    applied: list[int] = []

    def host(
        messages: list[Message],
        groups: list[dict[str, Any]],
        text: Any,
        *,
        replay: bool = False,
        keys: Any = None,
        lineage: str | None = None,
    ) -> None:
        applied.append(len(groups))
        consolidate(messages, groups, text, replay=replay, keys=keys, lineage=lineage)

    monkeypatch.setattr(cold.tool_results, "consolidate_records", host)

    assert stock._replay_record_edits(messages)
    assert cold._replay_record_edits(overridden)

    assert len(applied) == _MERGES
    assert _state(messages) == _state(overridden)
