"""Measure what standing records still say about resources a later call changed (#3429)."""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from agent_framework._compaction import EXCLUDE_REASON_KEY, group_messages

from ._record_replay import (
    LINEAGE_KEY,
    RECORD_ANCHOR_EXCLUDE_REASON,
    RecordEdit,
    _message_key,  # pyright: ignore[reportPrivateUsage]
)
from ._superseded import (
    SupersededResourceCompactionStrategy,
    _arguments,  # pyright: ignore[reportPrivateUsage]
    _result_text,  # pyright: ignore[reportPrivateUsage]
)
from ._toolsummary import (
    CONSOLIDATE_EXCLUDE_REASON,
    RECORD_CITES_KEY,
    RECORD_DROP_EXCLUDE_REASON,
    RECORD_VALUE_SEPARATORS,
    _distinctive_tokens,  # pyright: ignore[reportPrivateUsage]
    _group_result_text,  # pyright: ignore[reportPrivateUsage]
    active_record_groups,
    record_bodies,
    tool_group_key,
)

if TYPE_CHECKING:
    from agent_framework import Content, Message, TokenizerProtocol

SUPERSEDED_RECORDS_LOG: Final[str] = (
    "Compaction superseded record reads: records=%d of %d, reads=%d of %d, "
    "record_tokens=%d, estimated_tokens=%d"
)

_SEPARATORS_TO_SPACES: Final = str.maketrans(dict.fromkeys(f"{RECORD_VALUE_SEPARATORS}=", " "))


#: How a merge's source key starts when its second field is the lineage of what it wrote.
_LINEAGE_SOURCES: Final[str] = "v2:"
_NONE: Final[frozenset[int]] = frozenset()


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


def _record_owners(
    messages: list[Message], edits: Iterable[RecordEdit], standing: Collection[int]
) -> dict[int, frozenset[int]]:
    """Return, for each record the list holds, the standing records that now carry its text.

    A merge can pass over a held record, so its output is found by the lineage the accepted edit
    gave it and not by position. A replaced record no edit names was reshaped, and its new form
    follows it directly. Every part of a merge that came out as several carries its sources. A
    dropped record has no owner.
    """
    merged = {
        member: edit.sources.split(":")[1]
        for edit in edits
        if edit.text is not None and edit.sources.startswith(_LINEAGE_SOURCES)
        for member in edit.members
    }
    outputs: defaultdict[str, list[int]] = defaultdict(list)
    replaced: list[int] = []
    held = set(standing)
    for index, message in enumerate(messages):
        reason = message.additional_properties.get(EXCLUDE_REASON_KEY)
        if reason == CONSOLIDATE_EXCLUDE_REASON:
            replaced.append(index)
        elif reason != RECORD_DROP_EXCLUDE_REASON and index not in standing:
            continue
        held.add(index)
        lineage = message.additional_properties.get(LINEAGE_KEY)
        if isinstance(lineage, str):
            # The parts of one merge are numbered behind its lineage.
            outputs[lineage].append(index)
            if (whole := lineage.rpartition(".")[0]) and whole != lineage:
                outputs[whole].append(index)
    order = sorted(held)
    owners = {index: frozenset({index}) if index in standing else _NONE for index in held}
    # A replacement always stands behind its sources, so it is settled before they are.
    for index in reversed(replaced):
        lineage = merged.get(_message_key(messages[index], as_included=True))
        after = (
            order[bisect_right(order, index) :][:1]
            if lineage is None
            else [output for output in outputs[lineage] if output > index]
        )
        owners[index] = _NONE.union(*(owners[output] for output in after))
    return owners


def _record_text(message: Message) -> str:
    """The text of a record a merge replaced or a drop took, call results included."""
    return "\n".join(
        [
            message.text,
            *(
                _result_text(content)
                for content in message.contents
                if content.type == "function_result"
            ),
        ]
    )


def _first_records(
    messages: list[Message],
    standing: Mapping[int, dict[str, Any]],
    held: Collection[int],
) -> dict[int, int]:
    """Return, for each covered message, the record the group it belongs to went behind.

    A group the next record leaves uncovered can be covered by a later one. So the evidence a
    group is covered by is read, as the record phase reads it: the first record behind it that
    marks it, else the one quoting most of its distinctive values, the first of several. A group
    no record marks or quotes was covered by name, and is taken as the next record's.

    Results are only split into words and matched against the values the records quote: reading
    each one's own distinctive values takes seconds on a long history, and would push the
    entries the passes need out of their token cache.
    """
    order = sorted(held)
    texts = dict(zip(standing, record_bodies(messages, list(standing.values())), strict=True))
    marking: defaultdict[str, list[int]] = defaultdict(list)
    quoting: defaultdict[str, list[int]] = defaultdict(list)
    for index in order:
        text = texts[index] if index in texts else _record_text(messages[index])
        for value in _distinctive_tokens(text):
            quoting[value].append(index)
        for key in messages[index].additional_properties.get(RECORD_CITES_KEY, ()):
            marking[str(key)].append(index)
    first: dict[int, int] = {}
    for group in group_messages(messages):
        start, end = int(group["start_index"]), int(group["end_index"])
        covered = [index for index in range(start, end + 1) if _is_covered(messages[index])]
        after = bisect_right(order, end)
        if not covered or after == len(order):
            continue
        marks = marking.get(tool_group_key(messages, group) or "", [])
        quotes = Counter(
            index
            for value in quoting.keys() & set(_words(_group_result_text(messages, group)))
            for index in quoting[value]
            if index > end
        )
        record = next((index for index in marks if index > end), None)
        if record is None:
            record = min(quotes, key=lambda index: (-quotes[index], index), default=order[after])
        first.update(dict.fromkeys(covered, record))
    return first


def superseded_record_reads(
    messages: list[Message],
    stage: SupersededResourceCompactionStrategy,
    tokenizer: TokenizerProtocol,
    edits: Iterable[RecordEdit] = (),
) -> SupersededRecordReads | None:
    """Judge the reads behind each standing record by the stage's own rules, editing nothing.

    A covered group stays in the list, excluded, in front of the record that covers it. Its
    reads count for the standing records that carry that record's text now, by the accepted
    ``edits``, and for none once it was dropped. None when no standing record covers a read.
    """
    records = {int(group["start_index"]): group for group in active_record_groups(messages)}
    if not records:
        return None
    owners = _record_owners(messages, edits, records.keys())
    behind: dict[int, frozenset[int]] = {}
    members: defaultdict[int, list[Message]] = defaultdict(list)
    first = _first_records(messages, records, owners)
    for index, record in first.items():
        if owned := owners[record]:
            behind[id(messages[index])] = owned
            for owner in owned:
                members[owner].append(messages[index])
    reads, superseded = stage.superseded_reads(messages)
    covered = sum(id(message) in behind for message, _ in reads)
    if not covered:
        return None
    stale: defaultdict[int, list[Content]] = defaultdict(list)
    stale_reads = 0
    for message, content in superseded:
        owned = behind.get(id(message), _NONE)
        stale_reads += bool(owned)
        for record in owned:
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
        reads=stale_reads,
        covered=covered,
        record_tokens=record_tokens,
        estimated_tokens=estimated,
    )
