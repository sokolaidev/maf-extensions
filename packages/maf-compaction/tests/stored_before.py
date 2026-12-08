"""Session state as releases before the record journal wrote it, for tests of reading it back."""

from __future__ import annotations

from typing import Any

from maf_compaction import _composed as composed
from maf_compaction._record_replay import journal_edit_states

Transcripts = dict[tuple[str, int], str]


def remember_transcripts(strategy: Any) -> Transcripts:
    """The transcript of each record ``strategy`` accepts from here on, by how it is kept."""
    transcripts: Transcripts = {}
    accept = strategy._accept_record

    def remembering(messages: Any, groups: Any, text: Any, transcript: str) -> Any:
        transcripts[(composed._digest(transcript), len(groups))] = transcript
        return accept(messages, groups, text, transcript)

    strategy._accept_record = remembering
    return transcripts


def inline_kept_texts(state: dict[str, Any]) -> None:
    """Give each kept record its own text, so ``state`` can lose its journal."""
    for entry in state["kept_records"]:
        if "journal_text" in entry:
            entry["text"] = state["record_journal"]["texts"][entry.pop("journal_text")]


def whole_kept_records(state: dict[str, Any], transcripts: Transcripts) -> list[dict[str, Any]]:
    """The kept records of ``state`` as they were stored with their transcripts."""
    inline_kept_texts(state)
    return [
        {
            "transcript": transcripts[(entry["digest"], entry["source_count"])],
            "source_count": entry["source_count"],
            "text": entry["text"],
        }
        for entry in state["kept_records"]
    ]


def whole_record_edits(state: dict[str, Any]) -> list[dict[str, Any]]:
    """Take the journal out of ``state`` and return its edits, each whole."""
    inline_kept_texts(state)
    return journal_edit_states(state.pop("record_journal"))
