"""Measure what standing records still say about resources a later call changed (#3429)."""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from agent_framework._compaction import EXCLUDE_REASON_KEY

from ._record_replay import RECORD_ANCHOR_EXCLUDE_REASON
from ._superseded import (
    SupersededResourceCompactionStrategy,
    _arguments,  # pyright: ignore[reportPrivateUsage]
    _result_text,  # pyright: ignore[reportPrivateUsage]
)
from ._toolsummary import (
    RECORD_DROP_EXCLUDE_REASON,
    RECORD_VALUE_SEPARATORS,
    active_record_groups,
    record_bodies,
)

if TYPE_CHECKING:
    from agent_framework import Content, Message, TokenizerProtocol

SUPERSEDED_RECORDS_LOG: Final[str] = (
    "Compaction superseded record reads: records=%d of %d, reads=%d of %d, "
    "record_tokens=%d, estimated_tokens=%d"
)

_SEPARATORS_TO_SPACES: Final = str.maketrans(dict.fromkeys(RECORD_VALUE_SEPARATORS, " "))


@dataclass(frozen=True, slots=True)
class SupersededRecordReads:
    """How much of the standing records comes from reads a later call made out of date.

    Attributes:
        records: Standing records covering at least one superseded read.
        standing: All standing records.
        reads: Superseded reads those records cover.
        covered: All reads a standing record covers.
        record_tokens: Tokens of the counted records, the most an edit could free.
        estimated_tokens: The share of ``record_tokens`` whose words appear in a superseded
            read and in no other call or result the same record covers.
    """

    records: int
    standing: int
    reads: int
    covered: int
    record_tokens: int
    estimated_tokens: int


def _is_covered(message: Message) -> bool:
    return message.additional_properties.get(EXCLUDE_REASON_KEY) == RECORD_ANCHOR_EXCLUDE_REASON


def _words(text: str) -> list[str]:
    return text.translate(_SEPARATORS_TO_SPACES).split()


def _content_text(content: Content) -> str:
    if content.type == "function_result":
        return _result_text(content)
    if content.type == "function_call":
        parsed = _arguments(content)
        if parsed is None:
            return str(content.arguments)
        return "\n".join(str(value) for value in parsed[0].values())
    return content.text or ""


def superseded_record_reads(
    messages: list[Message],
    stage: SupersededResourceCompactionStrategy,
    tokenizer: TokenizerProtocol,
) -> SupersededRecordReads | None:
    """Judge the reads behind each standing record by the stage's own rules, editing nothing.

    A covered group stays in the list, excluded, in front of its record. Each is counted for
    the first record after it, and for none when that record was dropped. None when no
    standing record covers a read.
    """
    records = {int(group["start_index"]): group for group in active_record_groups(messages)}
    if not records:
        return None
    ends = sorted(
        {
            *records,
            *(
                index
                for index, message in enumerate(messages)
                if message.additional_properties.get(EXCLUDE_REASON_KEY)
                == RECORD_DROP_EXCLUDE_REASON
            ),
        }
    )
    behind: dict[int, int] = {}
    members: defaultdict[int, list[Message]] = defaultdict(list)
    for index, message in enumerate(messages):
        if not _is_covered(message):
            continue
        after = bisect_right(ends, index)
        if after < len(ends) and ends[after] in records:
            behind[id(message)] = ends[after]
            members[ends[after]].append(message)
    reads, superseded = stage.superseded_reads(messages)
    covered = sum(id(message) in behind for message, _ in reads)
    if not covered:
        return None
    stale: defaultdict[int, list[Content]] = defaultdict(list)
    for message, content in superseded:
        if (record := behind.get(id(message))) is not None:
            stale[record].append(content)
    record_tokens = estimated = 0
    bodies = record_bodies(messages, [records[record] for record in stale])
    for (record, contents), body in zip(stale.items(), bodies, strict=True):
        tokens = tokenizer.count_tokens(body)
        record_tokens += tokens
        words = _words(body)
        only_stale = set(words).intersection(
            word for content in contents for word in _words(_result_text(content))
        )
        dropped = {id(content) for content in contents}
        for message in members[record]:
            for content in message.contents:
                if only_stale and id(content) not in dropped:
                    only_stale.difference_update(_words(_content_text(content)))
        if only_stale:
            freed = sum(len(word) for word in words if word in only_stale)
            estimated += tokens * freed // sum(len(word) for word in words)
    return SupersededRecordReads(
        records=len(stale),
        standing=len(records),
        reads=sum(len(contents) for contents in stale.values()),
        covered=covered,
        record_tokens=record_tokens,
        estimated_tokens=estimated,
    )
