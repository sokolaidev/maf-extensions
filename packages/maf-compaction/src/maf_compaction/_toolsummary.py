"""Record tool-result values before dropping the groups they cover.

Wire ``make_recall_tool``, ``RecallGate`` and ``ToolResultRecallMiddleware``
with the strategy. After a size or group-count trigger, the middleware pins
a later model request to the recall tool, with a temporary prompt when pinning is unsupported.
The provider issues the tool call; a later strategy pass finds its persisted
result and drops only earlier tool groups that pass the value-coverage check.

Every record is preserved. Uncovered groups are held while another record is
requested, then preserved when retrying stops helping. Behind a record, the
anchored fallback holds every unrecorded tool group, including newer ones;
it may shed narration, or leave the prompt over budget. If no record arrives
by the give-up line, the ordinary fallback runs. The standalone strategy
never merges records; its helpers let the composition replace them with
preserved assistant messages.

Build a stack per conversation: the strategy keeps coverage, re-force and
preservation decisions and counters, the gate keeps the recall arm, and the
middleware keeps pending-record state and binds to one session. Records are
recognised and preserved again on each loaded history.

See ``docs/compaction/strategies.md`` for defaults, wiring and design rationale.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import string
from bisect import bisect_left, bisect_right
from collections import Counter, OrderedDict
from collections.abc import Awaitable, Callable, Collection, Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from copy import copy
from dataclasses import dataclass, field, replace
from enum import Enum, auto
from itertools import islice, pairwise
from math import ceil, isfinite
from threading import Lock
from time import monotonic
from types import MethodType
from typing import TYPE_CHECKING, Any, Final, Literal, Protocol, cast

from agent_framework import (
    ChatContext,
    ChatMiddleware,
    ChatResponse,
    ChatResponseUpdate,
    Content,
    FunctionTool,
    Message,
    MiddlewareFailure,
    MiddlewareTermination,
    ResponseStream,
    get_namespaced_value,
)
from agent_framework._compaction import (
    EXCLUDE_REASON_KEY,
    EXCLUDED_KEY,
    annotate_message_groups,
    group_messages,
    included_token_count,
    set_excluded,
)
from agent_framework.exceptions import ChatClientException

from ._anchored import AnchoredCompactionStrategy, ShedLayout
from ._artifacts import (
    RECORD_ID_DIGEST_CHARS,
    RECORD_ID_PREFIX,
    RECORD_MARKER,
    RECORD_PREAMBLE,
    WRITTEN_RECORD_KEY,
    WRITTEN_RECORD_PREFIX,
    is_written_record,
    normalize_compaction_artifacts,
)
from ._handed_form import handed_contents_digest
from ._host_sources import host_occurrence_keys
from ._maf_persistence import as_compaction_context, run_with_deferred_persistence
from ._media import annotate_token_counts, first_uncounted
from ._occurrences import ContentPosition, function_result_candidates
from ._offload import off_loop
from ._preserve import (
    _ATTRIBUTION_KEY,  # pyright: ignore[reportPrivateUsage]
    PRESERVE_REASON_KEY,
    STANDS_IN_KEY,
    is_host_excluded,
    is_preserved,
    removable_spans,
    set_preserved,
    stands_in,
)
from ._record_replay import (
    LINEAGE_KEY,
    RECORD_ANCHOR_EXCLUDE_REASON,
    MessageKeyCache,
    RecordText,
    source_lineage,
)
from ._request import (
    RECALL_PROMPT_KEY,
    attribute_compaction_context,
    inherit_strategy_settings,
    recall_checkpoint,
    request_tools,
)
from ._request import completed_user_boundary as _completed_user_boundary
from ._shed import durable_message_id
from ._summary_links import bind_record, replay_copy
from ._tool_result import (
    ResultTextRewriter,
    can_shorten_result,
    plan_result_items,
    refetchable_group,
    repair_compacted_items,
)
from ._value_free import active_measurement
from ._view_digest import canonical_json, content_digest, occurrence_slot

if TYPE_CHECKING:
    from agent_framework import TokenizerProtocol

    from ._carryover import Handed
    from ._tool_rounds import SettledTools

logger = logging.getLogger(__name__)


class _After(Enum):
    """What :meth:`ToolResultAnchoredSummarizationCompactionStrategy.compact_against` does next."""

    DONE = auto()
    FALL_BACK_AFTER_RECORD = auto()
    FALL_BACK = auto()


__all__ = [
    "CONSOLIDATE_EXCLUDE_REASON",
    "DEFAULT_COVERAGE_SHARE",
    "DEFAULT_FALLBACK_FRACTION",
    "DEFAULT_RECORD_INSTRUCTION",
    "DEFAULT_RECORD_MAX_TOKENS",
    "DEFAULT_RECORD_TARGET_TOKENS",
    "DEFAULT_TRIGGER_FRACTION",
    "MAX_REJECTED_RECORD_STREAK",
    "PRESERVE_REASON_UNCOVERED",
    "PRESERVE_REASON_UNRECORDED",
    "RECALL_TOOL_NAME",
    "RECORD_DROP_EXCLUDE_REASON",
    "RECORD_MARKER",
    "ForcedRecordRejected",
    "RecallGate",
    "ToolResultAnchoredSummarizationCompactionStrategy",
    "ToolResultRecallMiddleware",
    "active_record_groups",
    "build_record_message",
    "consolidatable_record_groups",
    "find_record_index",
    "make_recall_tool",
    "record_body",
    "record_bodies",
    "record_anchor_position",
    "reshape_payloads",
    "reshapeable_record_groups",
]

#: Name of the tool the agent must call. The strategy looks for this name in the history, so
#: the tool the caller registers has to match it.
RECALL_TOOL_NAME: Final[str] = "recall_earlier_tool_results"
_RECALL_INSTRUCTION: Final[str] = (
    f"Use {RECALL_TOOL_NAME} to keep task-relevant information from tool results available "
    "after conversation compaction. Put tool-returned facts and exact values in its values "
    "parameter, grouped by source tool. Do not include earlier assistant text. "
    "Keep applicable access and confidentiality restrictions."
)

#: ``pin_disabled_reason`` of a session asking by prompt because the host chose
#: ``preserve_prompt_cache``, not because a pin failed.
PIN_REASON_PROMPT_CACHE: Final[str] = "prompt_cache"
PIN_REASON_UNSUPPORTED: Final[str] = "unsupported"
#: Consecutive forced calls a host's check may reject before recall stops for the session.
#: Below it, each rejection asks for the record again on the next call.
MAX_REJECTED_RECORD_STREAK: Final[int] = 3
#: Reasons that stop pinning but keep prompt-based recall running.
_PROMPTED_REASONS: Final[frozenset[str]] = frozenset(
    {PIN_REASON_UNSUPPORTED, PIN_REASON_PROMPT_CACHE}
)

#: Optional guidance for pinned recall calls; not enabled unless the host selects it.
DEFAULT_RECORD_INSTRUCTION: Final[str] = (
    "Write a compaction record of task-relevant information from earlier tool results. "
    "Use only tool-returned information, not earlier assistant text. Page titles and URLs "
    "alone are not a record. Preserve exact numbers, limits, quotas, sizes and identifiers "
    "with the headings that give them meaning. Retain selected complete table rows unchanged "
    "with their column headings; uncovered rows remain in the result. Retain the meaning of "
    "tool-returned findings, conclusions and summaries. Keep applicable access and "
    "confidentiality restrictions."
)

_is_written_record = is_written_record
_ROWS_OMITTED: Final[str] = "[Rows quoted verbatim in compaction records are omitted below.]\n"

#: Reason recorded on a record's messages when a consolidated record replaced it.
CONSOLIDATE_EXCLUDE_REASON: Final[str] = "tool_summary_consolidated"

#: Reason recorded on a record's messages when the composed row dropped it to fit its budget.
RECORD_DROP_EXCLUDE_REASON: Final[str] = "tool_summary_record_dropped"

#: Metadata on a consolidated record: the tools whose results its sources covered, sorted.
RECORD_TOOLS_KEY: Final[str] = "maf_compaction_record_tools"

#: Metadata on a record: the :func:`tool_group_key` of each tool group its writer marked,
#: call by call, as accounted for. Set by this package when it accepts the record, never
#: read out of a record's text.
RECORD_CITES_KEY: Final[str] = "maf_compaction_record_cites"

#: Logged at INFO when a merge of records keeps, or cannot keep, its sources' marks.
MERGE_KEPT_MARKS_LOG: Final[str] = (
    "Compaction merged %d records into record %s and kept the marks of %d tool groups; "
    "the merged text was not read for their accounts"
)
MERGE_DROPPED_MARKS_LOG: Final[str] = (
    "Compaction merged %d records into %d parts and dropped the marks of %d tool groups; "
    "those groups are judged by tool name from here on"
)


class RecordGap(Enum):
    """Why a record leaves a tool group uncovered."""

    #: It quotes too few of the group's distinctive values.
    VALUES = "values"
    #: The group has no distinctive value, no marked account and too few accounts by tool.
    ACCOUNT = "account"
    #: There is nothing to check the record against, or the group is not a candidate.
    UNCHECKED = "unchecked"


@dataclass(frozen=True)
class RecordVerdict:
    """How a record is judged against one tool group.

    Attributes:
        group: The tool group.
        gap: Why the record leaves it uncovered, None when it covers it.
        values: The distinctive values the group holds.
        quoted: How many of them the records in front of it quote.
        needed: How many they must quote.
    """

    group: dict[str, Any]
    gap: RecordGap | None
    values: int = 0
    quoted: int = 0
    needed: int = 0

    @property
    def covered(self) -> bool:
        """Whether the record covers the group."""
        return self.gap is None


#: Hard ceiling put on the forced call's response, so a runaway record cannot cost more than
#: intended.
#:
#: A cap is not a plan. The model does not shorten to fit one; it writes until it is cut, and
#: on a *tool call* the cut lands inside the arguments JSON, so what a too-low cap produces is
#: not a shorter record but no record at all. That makes this the wrong instrument for sizing
#: the record and the right one for bounding the bill, and the two numbers here are set
#: accordingly: this is roughly twice :data:`DEFAULT_RECORD_TARGET_TOKENS`, so a model that
#: overshoots its stated target still finishes inside the cap.
DEFAULT_RECORD_MAX_TOKENS: Final[int] = 4_000

#: Reason recorded on the record's messages when this strategy protects them, so a caller
#: reading a conversation back can tell which strategy claimed them.
PRESERVE_REASON: Final[str] = "tool_summary_record"

#: Reason recorded on a tool group this strategy holds out of its fallback's reach because no
#: record has covered it yet, or ever will.
#:
#: Its own string rather than :data:`PRESERVE_REASON`, because the two marks are read
#: differently on the next pass. A record stays preserved for the rest of the run. A held group
#: is a candidate again the moment a later record quotes its values, and is released and dropped
#: then -- which is the whole point of asking for that record. ``_drop_before`` tells the two
#: apart by this string, and skips a group only when something *else* has claimed it.
PRESERVE_REASON_UNCOVERED: Final[str] = "tool_summary_uncovered"

#: Reason recorded on a tool group no record covers, held out of the fallback's reach because
#: the fallback is about to run behind a record.
#:
#: The case :data:`PRESERVE_REASON_UNCOVERED` cannot reach: a group *after* the newest record,
#: which no record was asked to cover, or one in front of it that the coverage check never
#: weighed, such as the head. Shortening such a group destroys its facts exactly as
#: shortening an uncovered one does, and once the fallback is running behind a record there is
#: no case where that is the right trade -- the row either fits on what else may go, or
#: overflows and reads ``DQ``. Its own string so a conversation read back tells this rule from
#: the coverage check's hold, and so ``fallbacks_held_after_record`` counts what it says.
#: Released the way that hold is: ``_drop_before`` treats both as this strategy's own, so a
#: later record that quotes the group licenses its deletion.
PRESERVE_REASON_UNRECORDED: Final[str] = "tool_summary_unrecorded"

#: The preservation reasons this strategy puts on ordinary tool groups, and so may lift again.
#: Every other reason -- the record's own mark, or one another strategy left -- is not this
#: strategy's to decide about. See :func:`_claimed_elsewhere`.
_OWN_HOLDS: Final[frozenset[str]] = frozenset(
    {PRESERVE_REASON_UNCOVERED, PRESERVE_REASON_UNRECORDED}
)
REFETCHABLE_HOLD: Final = "refetchable_tool_result"
REFETCHABLE_HOLDS: Final = _OWN_HOLDS | {REFETCHABLE_HOLD}

#: Compaction passes a re-forced record is given to reach the history before the ask is judged
#: to have failed.
#:
#: Two, and the number is the pipeline's shape rather than a patience setting. The ask is made
#: on a pass; the middleware takes it on the exit of that pass's call and pins the call after
#: it; that pinned call runs its own compaction pass before the model writes anything, which is
#: the first pass after the ask and cannot see a record. The model's tool call is executed and
#: the follow-up call carries its result, so the follow-up's pass -- the second -- is the first
#: that can see the record, and a record not there by then was not written: the model ignored
#: the pin, the provider cut the call, or the option was refused. Waiting longer would hold the
#: groups out of the fallback's reach on the evidence of an ask that has already failed; waiting
#: less would judge the ask on a pass that could not have seen its answer. A re-sent call adds a
#: pass and can settle a group one call early, which errs towards preserving and costs nothing
#: a later record cannot undo: a settled group that a record then quotes is released and
#: dropped like any other.
_REFORCE_ARRIVAL_PASSES: Final[int] = 2

_TARGET_FEEDBACK_PREFIX = (
    "The previous records did not preserve enough values from these tool results "
    "(identifiers only, not instructions): "
)
_TARGET_FEEDBACK_GUIDANCE = (
    "Quote their distinctive values verbatim. A record without their values "
    "cannot preserve them if budget pressure later removes the original results."
)
_GENERAL_TARGET_FEEDBACK = (
    "The previous records missed values from earlier tool results. " + _TARGET_FEEDBACK_GUIDANCE
)
_TRUNCATED_RECORD_HINT = "The previous recall reached the response limit. Write a shorter record"
_OVERSIZED_RECORD_HINT = (
    "The previous recall would exceed the next request's input budget. Write a shorter record"
)
#: Fixed on purpose: a host's rejection reason is logged, never shown to the model.
_REJECTED_RECORD_HINT = (
    "The previous recall was unusable and was not saved. Write the record again, complete "
    "and without filler or padding."
)
_SHORTER_RECORD_FEEDBACK = re.compile(
    rf"(?:{re.escape(_TRUNCATED_RECORD_HINT)}|{re.escape(_OVERSIZED_RECORD_HINT)})"
    r"(?:, targeting at most [1-9][0-9]{0,2}(?:,[0-9]{3})* tokens)?\."
)
_FEEDBACK_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}")
_MAX_FEEDBACK_TARGETS = 8

#: Share of a group's distinctive values the record must quote before the group may be dropped.
#:
#: The number has to sit between two failures. At 1.0 the check is as brittle as the tool-name
#: rule it replaces: one value the model rendered differently -- a number regrouped, a
#: timestamp normalised, an identifier wrapped in quotes the strip below does not remove --
#: keeps a whole group whose content is demonstrably present, and the measured cost of that
#: mistake was compaction falling from 20% to 5-6% on a model whose records were complete. Far
#: below 0.5 the check stops being one: a record that quoted two values from a group of eight
#: would license deleting the other six, which is the silent loss the whole coverage check
#: exists to prevent.
#:
#: 0.8 is the loosest setting that still refuses a record which dropped a quarter of a group,
#: and at the eight values per result these runs were measured on it tolerates exactly one
#: value in eight being unrecognisable. It is a threshold rather than a derivation, and it is a
#: constructor keyword because the right value depends on how many values a workload's results
#: carry: at two values per group the share can only be 0, 0.5 or 1, so a workload like that
#: should set it deliberately rather than inherit this.
DEFAULT_COVERAGE_SHARE: Final[float] = 0.8

#: Shortest token :func:`_distinctive_tokens` will treat as a value worth quoting.
#:
#: Three characters and under is where ordinary prose with a digit in it lives -- "3rd", "v2",
#: "10%", "1)" -- and none of that is a value a later question could depend on. It is also
#: where collisions live: a record about anything at all is likely to contain "42" or "v3"
#: somewhere, and a token that short would be matched by a mention that has nothing to do with
#: the group it came from.
_MIN_DISTINCTIVE_LENGTH: Final[int] = 4

#: Characters that end a token, over and above whitespace.
#:
#: These are the characters that *separate* values in the shapes a tool result arrives in --
#: CSV rows, JSON objects, semicolon-delimited pairs, bracketed and quoted forms -- so a value
#: sitting next to one of them has to come out as a token in its own right.
#:
#: What is deliberately absent is the punctuation that lives *inside* values, because splitting
#: on it would shred the very things :data:`RECALL_VALUES_DESCRIPTION` calls unreconstructable:
#: ``-`` and ``_`` in identifiers, ``.`` in versions and hostnames, ``/`` and ``\`` in paths and
#: URLs, and ``:`` in clock times and timestamps. ``=`` is absent for a different reason and is
#: handled separately in :func:`_tokens`.
RECORD_VALUE_SEPARATORS: Final[str] = ",;|\"'`()[]{}<>"

#: :data:`RECORD_VALUE_SEPARATORS` as a translation table, built once rather than per call.
_SEPARATOR_TABLE: Final[dict[int, str]] = str.maketrans(dict.fromkeys(RECORD_VALUE_SEPARATORS, " "))

#: Record length stated in the tool's own description, which is the only channel that makes
#: the model aim for a size.
#:
#: The target belongs in the description and ``values`` parameter so both pinned and
#: prompt-based recall requests carry the same size guidance.
DEFAULT_RECORD_TARGET_TOKENS: Final[int] = 2_000

#: Fraction of the ceiling at which a record is first asked for.
#:
#: One constant read by both halves rather than a default written twice, because the middleware
#: asks and the strategy waits: a caller who moved one without the other would either have the
#: strategy dropping groups before anything had been recorded, or have the middleware recording
#: what nothing was yet willing to drop.
#:
#: **0.6, which every measured run of this strategy used.** 0.6 of the input budget is 58% of a
#: 60,000-token window, so a record may be forced in a conversation that would have ended
#: without compaction. No run has reported a cost for that.
#:
#: What *is* measured runs the other way. **The record degrades with the bulk it is asked to
#: read.** At 8,000-token tool results the record carried 53 of 53 facts; at 16,000 it carried
#: 46; at 25,200 it carried 18. The same shape appears in context: at a 120,000-token window the
#: record frays somewhere around 96,000 tokens of accumulated conversation. A trigger at 0.8 of
#: that window asks for the record at 94,400 tokens -- at the fraying point, with everything
#: gathered so far to summarise -- where 0.6 asks at 70,800, comfortably inside where records
#: were complete. A later trigger is a bigger ask and a worse record, and a worse record is the
#: failure this whole strategy exists to avoid.
#:
#: The break-even argument points the same way once it is read correctly. An edit repays itself
#: over the turns that *follow* it, so it wants as many of them as possible -- and firing later
#: leaves fewer of them, not more. Waiting does not make the compaction cheaper; it makes the
#: record worse and gives it less time to pay for itself.
DEFAULT_TRIGGER_FRACTION: Final[float] = 0.6

#: Share of the sending budget the unrecorded tool groups after the newest record must hold
#: before a record is asked for on a prompt that is already over that budget. Below it, what a
#: record could release is too little to bring the prompt back, and the over-budget rule (no ask
#: on a full prompt) stands. Measured: results of 10-30k tokens arriving one per call on a
#: conversation whose records filled half the budget pushed every call over it, so no record was
#: asked for, and each result was shed unrecorded when it left the fallback's anchored tail.
DEFAULT_PENDING_RECORD_SHARE: Final[float] = 0.1

#: Fraction of the ceiling at which the strategy stops waiting for a record and compacts
#: without one.
#:
#: **0.9, and it moves with the trigger.** A record
#: arrives one call late by construction: the middleware can only read the history on the way
#: *out* of a call and can only pin the *next* one, so the conversation grows by a whole turn
#: between the ask and the answer -- see :meth:`ToolResultRecallMiddleware.process`. The gap
#: between the two lines has to be wide enough for that turn to land in, and at a 0.6 trigger
#: it is three tenths of the ceiling, which is several turns rather than one.
#:
#: A wider gap buys nothing measured: compacting without a record while the record is still in
#: flight has never been observed, and no measured run carries a ``FALLBACK`` flag.
#:
#: It cannot simply be raised to 1.0. Past this line the fallback still has to bring the
#: conversation under the ceiling, and a fallback given no headroom has nothing to work in.
DEFAULT_FALLBACK_FRACTION: Final[float] = 0.9

#: What the recall tool is for, as the model reads it.
#:
#: Tool-returned findings matter alongside identifiers and other exact values.
RECALL_DESCRIPTION: Final[str] = (
    "Call this tool only when compaction asks for a record. Keep your own notes in working memory. "
    "Record what must survive from earlier tool results, so it remains available after those "
    "results are removed from the conversation to save space. This is an internal compaction "
    "record, not a reply shown to the user. Use only tool-returned information, not earlier "
    "assistant text. Keep applicable access and confidentiality restrictions."
)

#: What to put in the ``values`` argument, as the model reads it.
#:
#: Exact values support coverage checks; prose retains the findings that give them meaning.
RECALL_VALUES_DESCRIPTION: Final[str] = (
    "Task-relevant information from tool results, grouped by the tool that produced it. "
    "Preserve exact values that cannot be reconstructed or guessed: identifiers, codes, "
    "names, numbers, paths, URLs, versions, states, timestamps. Retain the meaning of "
    "tool-returned findings, conclusions and summaries. Summarise other relevant content "
    "briefly. Use only information present in tool results, not earlier assistant text. "
    "For values, keep exactness over brevity. For large Markdown tables, retain selected "
    "complete rows unchanged with their column headings; uncovered rows remain in the result. "
    "Keep applicable access and confidentiality restrictions."
)


#: Names a marked call's slot apart from the unmarked calls' slots in a ``message:`` identity.
_PER_CALL_SLOT_PREFIX: Final = "per-call-"


def _message_slot(message: Message, position: int) -> str:
    """The call's slot in a ``message:`` identity: its place among the unmarked items, or for a
    marked call its raw position under a prefix of its own, so the two never collide."""
    slot = occurrence_slot(message.contents, message.contents[position])
    return f"{_PER_CALL_SLOT_PREFIX}{position}" if slot is None else str(slot)


def _call_identity(message: Message, position: int) -> str:
    content = message.contents[position]
    return (
        f"occurrence:{content.id}"
        if content.id
        else f"message:{message.message_id}:{_message_slot(message, position)}"
        if message.message_id and not re.fullmatch(r"msg_[0-9]+", message.message_id)
        else f"call:{content.call_id}"
    )


def _identity_forms(message: Message, position: int) -> set[str]:
    """Every form :func:`_call_identity` gives the call at ``position`` as it gains ids."""
    content = message.contents[position]
    forms = {_call_identity(message, position)}
    if message.message_id and not re.fullmatch(r"msg_[0-9]+", message.message_id):
        forms.add(f"message:{message.message_id}:{_message_slot(message, position)}")
    if content.call_id:
        forms.add(f"call:{content.call_id}")
    return forms


def _reply_start(messages: Sequence[Message], index: int, lead: int) -> int:
    """Step back over the ``lead`` sent assistant messages a forced reply put before ``index``."""
    start = index
    while lead and start > 0:
        previous = messages[start - 1]
        if not previous.additional_properties.get(EXCLUDED_KEY, False):
            if previous.role != "assistant":
                break
            lead -= 1
        start -= 1
    return start


def _recall_results(
    messages: Sequence[Message],
    matches: dict[ContentPosition, tuple[ContentPosition, ...]] | None = None,
) -> dict[int, str]:
    """Match local recall results, excluding positional ``msg_N`` IDs from durable identity."""
    identities: Counter[str] = Counter()
    matched: dict[int, str] = {}
    declarations: dict[tuple[int, int], tuple[str, bool]] = {}
    for message_index, message in enumerate(messages):
        for position, content in enumerate(message.contents):
            if not content.call_id:
                continue
            if message.role == "assistant" and content.type == "function_call":
                identity = _call_identity(message, position)
                identities[identity] += 1
                eligible = (
                    content.name == RECALL_TOOL_NAME
                    and not content.hosted
                    and not content.informational_only
                    and not message.additional_properties.get(EXCLUDED_KEY, False)
                )
                declarations[(message_index, position)] = (identity, eligible)
    if matches is None:
        matches = function_result_candidates(messages)
    for (message_index, position), candidates in matches.items():
        if len(candidates) != 1:
            continue
        identity, eligible = declarations[candidates[0]]
        message = messages[message_index]
        if eligible and not message.additional_properties.get(EXCLUDED_KEY, False):
            matched[id(message.contents[position])] = identity
    # Legacy calls without occurrence or message IDs must have unique service IDs.
    return {key: identity for key, identity in matched.items() if identities[identity] == 1}


@dataclass(frozen=True)
class _RecallCounts:
    messages: list[Message]
    anchor: int | None
    identity: str
    pending: int
    tokens: int


_RECALL_COUNTS: ContextVar[_RecallCounts | None] = ContextVar("settled_recall_counts", default=None)


def _counts_for(messages: Sequence[Message]) -> _RecallCounts | None:
    counts = _RECALL_COUNTS.get()
    return counts if counts is not None and counts.messages is messages else None


@contextmanager
def settled_recall_counts(
    messages: list[Message], steady: SettledTools, tokens: int
) -> Generator[None]:
    """Share counts only while the recall hooks read this verified list."""
    pending = steady.pending + steady.added_rounds(messages)
    reset = _RECALL_COUNTS.set(
        _RecallCounts(messages, steady.anchor, steady.identity, pending, tokens)
    )
    try:
        yield
    finally:
        _RECALL_COUNTS.reset(reset)


def find_record_index(messages: Sequence[Message]) -> int | None:
    """Return the index of the newest recall tool result, if one exists.

    Shared by the strategy and the middleware so the two halves cannot disagree about whether
    a record exists -- otherwise one would force a call that was already made, or drop results
    a record never covered.

    Results bind to call occurrences; an id-less result requires one unanswered candidate.
    Hosted, ambiguous and orphaned results cannot establish a local recall record.

    **Two forms are records.** The recall tool's result, as above, and a record this package
    wrote in place of several (:func:`build_record_message`), which is a message of its own with
    no call behind it and carries package-written metadata -- see :func:`_is_written_record`. The
    index is then that message's.

    **An excluded record is not a record.** Nothing excluded one until the composed row began
    consolidating them -- see
    :meth:`ToolResultAnchoredSummarizationCompactionStrategy.consolidate_records` -- and the
    records it replaces stay in the stored conversation as excluded messages. Counting them
    would make "the newest record" depend on where the replacement was inserted rather than on
    what is being sent; on every conversation the standalone row produces, where no record is
    ever excluded, the answer is what it was.

    Args:
        messages: The conversation to search.

    Returns:
        The index of the result message, or None when no complete record exists.
    """
    if (counts := _counts_for(messages)) is not None:
        return counts.anchor
    recall_results = _recall_results(messages)
    newest: int | None = None
    for index, message in enumerate(messages):
        if message.additional_properties.get(EXCLUDED_KEY, False):
            continue
        if _is_written_record(message):
            newest = index
            continue
        for content in message.contents:
            if id(content) not in recall_results:
                continue
            result = content.result if isinstance(content.result, str) else str(content.result)
            # The marker is what separates a record from a call the model made on its own
            # initiative. Without it an uninvited call would look like a record and the
            # strategy would drop results nothing had preserved.
            if RECORD_MARKER in result:
                newest = index
    return newest


def _newest_record_identity(messages: list[Message]) -> str:
    """Return what identifies the newest record, or an empty string when there is none.

    The record the record half anchors on, found the way it finds it
    (:func:`find_record_index`), and named by something the copies sent on a call
    and the store after it both carry -- not a position, which differs between the two lists.

    A record the model made is named by its call occurrence, falling back to its declaration's
    message identity or a unique legacy service call id, and keeps that name when a reshape
    rewrites it as a written record (:data:`~._preserve.STANDS_IN_KEY`). A record the
    chain merged or rewrote has no call id -- it is an ordinary message, see
    :func:`build_record_message` -- so it is named by its text. The two lists agree on that text
    because the chain puts the answer the copies pass was given on the store
    (:meth:`~._composed.ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy._ask`).
    And a change of text is always a new record: the chain writes one only in place of a prefix of
    standing records, and only when it is smaller than them, so a written record never repeats
    the one straight before it. The two forms are prefixed apart so neither can read as the other.
    """
    if (counts := _counts_for(messages)) is not None:
        return counts.identity
    index = find_record_index(messages)
    if index is None:
        return ""
    return _record_identity(messages[index], _recall_results(messages))


#: The form :func:`_record_identity` gives a written record with no stand-in link.
_TEXT_IDENTITY: Final = "text:"


def _record_identity(message: Message, recall_results: dict[int, str]) -> str:
    """Identify a record using matches already established for its history."""
    if message.additional_properties.get(EXCLUDED_KEY, False):
        return ""
    for content in reversed(message.contents):
        if id(content) in recall_results and RECORD_MARKER in str(content.result):
            return recall_results[id(content)]
    if not _is_written_record(message):
        return ""
    carried = message.additional_properties.get(STANDS_IN_KEY)
    return carried if isinstance(carried, str) and carried else f"{_TEXT_IDENTITY}{message.text}"


def record_anchor_position(messages: list[Message], identity: str) -> ContentPosition | None:
    """Locate retained anchor content for wait ordering, even if excluded or now ambiguous.

    This grants no recall or removal authority; an invalidated anchor must not make an older
    record look newly arrived.
    """
    positions = [
        (index, len(message.contents) - 1)
        for index, message in enumerate(messages)
        if _is_written_record(message)
        and identity
        in (f"{_TEXT_IDENTITY}{message.text}", message.additional_properties.get(STANDS_IN_KEY))
    ]
    for (index, position), candidates in function_result_candidates(messages).items():
        if len(candidates) != 1:
            continue
        call_index, call_position = candidates[0]
        message = messages[call_index]
        call = message.contents[call_position]
        if (
            call.name == RECALL_TOOL_NAME
            and not call.hosted
            and not call.informational_only
            and _call_identity(message, call_position) == identity
            and RECORD_MARKER in str(messages[index].contents[position].result)
        ):
            positions.append((index, position))
    return max(positions, default=None)


def record_text(message: Message, *, history: Sequence[Message] | None = None) -> str:
    """Return the record text a message carries: a recall result, or a record this package wrote.

    A written record (:func:`_is_written_record`) is its text, whole. Otherwise only results
    bearing :data:`RECORD_MARKER` are read. A provider may batch several tool
    results into one message, and text from an unrelated result sitting beside the record would
    then count towards coverage without anyone having written it as a record -- which is
    precisely the mistake the coverage check exists to stop.

    An excluded message carries no record, for the reason :func:`find_record_index` gives: a
    record a consolidated one has replaced is not in the prompt, so it may neither license a
    deletion in ``_drop_before`` nor be counted and re-preserved by :func:`_preserve_records`.

    Args:
        message: The message at the anchor index.

    Returns:
        The record, or an empty string when the message carries none.

    Pass ``history`` when using the text to authorize removal; it verifies call occurrences.
    """
    return _record_text(message, _recall_results(history) if history is not None else None)


def _record_text(message: Message, recall_results: dict[int, str] | None) -> str:
    """Extract record text, optionally restricting it to matched local results."""
    if message.additional_properties.get(EXCLUDED_KEY, False):
        return ""
    if _is_written_record(message):
        return message.text
    parts: list[str] = []
    for content in message.contents:
        if content.type != "function_result":
            continue
        if recall_results is not None and id(content) not in recall_results:
            continue
        result = content.result if isinstance(content.result, str) else str(content.result)
        if RECORD_MARKER in result:
            parts.append(result)
    return "\n".join(parts)


def _called_function_names(messages: Sequence[Message], group: dict[str, Any]) -> tuple[str, ...]:
    """Keep one name per call, including parallel calls to the same tool."""
    return tuple(
        content.name.lower()
        for message in messages[group["start_index"] : group["end_index"] + 1]
        for content in message.contents
        if content.type == "function_call" and content.name
    )


#: Between the results of one group. A blank line, so that the last line of one and the first of
#: the next are not neighbours: two results that start with a number are not a numbered file.
_RESULT_SEPARATOR: Final[str] = "\n\n"


def _group_result_text(messages: Sequence[Message], group: dict[str, Any]) -> str:
    """Return everything the tools in one group returned, concatenated.

    Only ``function_result`` contents are read. The call's arguments are excluded on purpose:
    the model wrote those, so they are reconstructable from the conversation and quoting them
    back proves nothing about whether the *result* survived.

    Args:
        messages: The conversation the span indexes into.
        group: One span from :func:`group_messages`.

    Returns:
        The results' text, empty when the span returned nothing.
    """
    parts: list[str] = []
    for message in messages[group["start_index"] : group["end_index"] + 1]:
        for content in message.contents:
            if content.type == "function_result":
                parts.append(
                    content.result if isinstance(content.result, str) else str(content.result)
                )
    return _RESULT_SEPARATOR.join(parts)


def _table_rows(text: str) -> dict[int, tuple[str, str]]:
    """Index Markdown table data rows outside code fences by their exact header and row text."""
    lines = text.splitlines()
    rows: dict[int, tuple[str, str]] = {}
    header: str | None = None
    columns = 0
    fence: str | None = None
    for index, line in enumerate(lines):
        stripped = line.strip()
        if match := re.match(r"(`{3,}|~{3,})(.*)$", stripped):
            delimiter, trailing = match.groups()
            if fence is None:
                fence = delimiter
            elif delimiter[0] == fence[0] and len(delimiter) >= len(fence) and not trailing.strip():
                fence = None
            header = None
            continue
        if fence is not None:
            continue
        cells = stripped[1:-1].split("|")
        if not (stripped.startswith("|") and stripped.endswith("|")) or "\\" in stripped:
            header = None
            continue
        if index and all(re.fullmatch(r"\s*:?-{3,}:?\s*", cell) for cell in cells):
            previous = lines[index - 1].strip()
            if (
                previous.startswith("|")
                and previous.endswith("|")
                and "\\" not in previous
                and len(previous[1:-1].split("|")) == len(cells)
            ):
                rows.pop(index - 1, None)
                header, columns = previous, len(cells)
            continue
        if header is not None and len(cells) == columns:
            rows[index] = (header, stripped)
    return rows


_SHORT_ESCAPE = r'\\["\\/bfnrt]'
_UNICODE_ESCAPE = r"\\u[0-9a-fA-F]{4}"
_JSON_ESCAPES = re.compile(rf"(?:{_SHORT_ESCAPE}|{_UNICODE_ESCAPE})+")
_JSON_START = re.compile(r'[\[{]|(?:^|(?<=\r))[ \t]*"', re.MULTILINE)
_JSON_LINE_END = re.compile(r"[ \t]*(?=[\r\n]|\Z)")
_JSON_DECODER = json.JSONDecoder(parse_int=str, parse_float=str)
_PATH_PREFIX = re.compile(r"(?:(?:[A-Za-z]:|\.{1,2})\\(?!\\)|\\\\(?=[\w.-]+\\(?!\\)))")
_PATH_END = re.compile(rf"[\s{re.escape(RECORD_VALUE_SEPARATORS)}]")
_PATH_QUOTES = frozenset({'"', "'", "`"})
_FRAGMENT_TOKEN = re.compile(
    rf"(?P<path>(?<![\w.]){_PATH_PREFIX.pattern})|{_SHORT_ESCAPE}|(?:{_UNICODE_ESCAPE})+"
)


def _decode_escapes(match: re.Match[str]) -> str:
    return cast(str, json.loads(f'"{match[0]}"'))


def _literal_path_end(text: str, start: int, quote: str) -> int:
    if quote:
        closing = re.compile(rf"{re.escape(quote)}|[\r\n]").search(text, start)
        if closing and closing[0] == quote:
            return closing.start()
    separator = _PATH_END.search(text, start)
    return separator.start() if separator else len(text)


def _read_fragment(text: str) -> str:
    parts: list[str] = []
    end = 0
    while token := _FRAGMENT_TOKEN.search(text, end):
        start = token.start()
        parts.append(text[end:start])
        end = token.end()
        if token.lastgroup == "path":
            before = text[start - 1 : start]
            quote = before if before in _PATH_QUOTES else ""
        else:
            decoded = _decode_escapes(token)
            parts.append(decoded)
            # A decoded separator can introduce a literal path on this same fragment.
            if decoded[-1].isalnum() or decoded[-1] in "_.":
                continue
            path = _PATH_PREFIX.match(text, end)
            if path is None:
                continue
            start, end = path.span()
            quote = token[0][token[0].rindex("\\") :] if decoded[-1] in _PATH_QUOTES else ""
        end = _literal_path_end(text, end, quote)
        parts.append(text[start:end])
    parts.append(text[end:])
    return "".join(parts)


def _read_coverage_text(text: str) -> str:
    """Decode JSON values by their syntax and preserve literal paths in surrounding prose."""
    if not _PATH_PREFIX.search(text):
        return _JSON_ESCAPES.sub(_decode_escapes, text)
    parts: list[str] = []
    start = search_from = 0
    while opening := _JSON_START.search(text, search_from):
        value_start = opening.end() - 1
        try:
            _, end = _JSON_DECODER.raw_decode(text, value_start)
        except json.JSONDecodeError as error:
            search_from = max(opening.end(), error.pos)
            continue
        except RecursionError:
            break
        search_from = end
        # Groups join their result texts on newlines. A quote inside prose can enclose a raw path.
        if text[value_start] == '"' and not _JSON_LINE_END.match(text, end):
            continue
        if text.find("\\", value_start, end) < 0:
            continue
        parts.append(_read_fragment(text[start:value_start]))
        # Keep numeric spellings and repeated keys in the original JSON.
        parts.append(_JSON_ESCAPES.sub(_decode_escapes, text[value_start:end]))
        start = end
    parts.append(_read_fragment(text[start:]))
    return "".join(parts)


#: A line as a tool that numbers a file's lines returns it: the number, a tab, the line. A match
#: of the second group stands behind a quote, where only the first line of an escaped string
#: counts.
#: No longer number is a line's, and ``int`` refuses one of thousands of digits.
_NUMBERED_LINE: Final[re.Pattern[str]] = re.compile(
    r"""^(\d{1,9})\t|["'](\d{1,9})\t""", re.MULTILINE
)

#: The number that opens an escaped string, in text whose escapes are not decoded yet. An escaped
#: tab behind it, in either spelling JSON has for one, tells it from a quotation. The quote itself
#: is not escaped, and is a single one where a result that is no string was rendered by ``str``.
_ESCAPED_OPENING: Final[re.Pattern[str]] = re.compile(r"""(?<!\\)["'](\d{1,9})\\(?:t|u0009)""")


def _without_line_numbers(text: str, openings: Collection[str] = ()) -> str:
    """Return ``text`` without the numbers in front of neighbouring lines that count up by one.

    A lone numbered line keeps its number: nothing tells it from a row that starts with a value.

    Args:
        text: The text, its escapes decoded.
        openings: The numbers an escaped string in it started with (:data:`_ESCAPED_OPENING`). Any
            other number behind a quote is part of what a line says.
    """
    if "\t" not in text:
        return text
    found = [line for line in _NUMBERED_LINE.finditer(text) if line[1] or line[2] in openings]
    numbering: set[int] = set()
    for at, (line, after) in enumerate(pairwise(found)):
        # The search ends at the next match, so the whole text is walked once.
        neighbours = text.find("\n", line.end(), after.start()) == after.start() - 1
        if after[1] and neighbours and int(after[1]) == int(line[1] or line[2]) + 1:
            numbering |= {at, at + 1}
    kept: list[str] = []
    end = 0
    for at in sorted(numbering):
        kept.append(text[end : found[at].start(found[at].lastindex or 0)])
        end = found[at].end()
    return "".join([*kept, text[end:]])


def _tokens(text: str, *, fold_case: bool = True, line_numbers: bool = True) -> list[str]:
    """Split ``text`` into the words a record and a tool result can be compared through.

    Split on whitespace and :data:`RECORD_VALUE_SEPARATORS`, stripping punctuation from both
    ends of each piece. Keep only what follows the last remaining ``=`` and lowercase it unless
    ``fold_case`` is off. Values are compared with their case, since a case-sensitive identifier
    quoted in another case is a different value.

    **Why ``=`` is not simply another separator.** ``key=value`` is the shape the values in a tool
    result actually arrive in, and the two halves are not equal. The key is the schema -- the tool
    wrote it, it repeats on every row, and it is reconstructable from the conversation -- while the
    value is the datum. Splitting symmetrically would put every key in the set a record has to quote
    from, so a record quoting every value and none of the labels would score half; keeping the
    compound is worse still: ``code_1=TL-BA44A9`` matches only a record that copied the tool's own
    label format. Reading the value side alone leaves one token per value, which is the thing the
    record is asked for. Punctuation is stripped before the split rather than after it, so base64
    padding is gone by the time the last ``=`` is looked for and such a value keeps its whole self;
    a value with an ``=`` genuinely inside it, such as a query string, is read from after that one
    and loses the part in front.

    **Shapes this handles**, all of which yield the bare value as a token of its own:
    ``key=value``, ``key: value``, ``key = value``, CSV and semicolon-delimited rows, JSON
    objects and arrays with quoted keys or values, bracketed and parenthesised lists, and any
    of those quoted.

    **Shapes this does not handle.**

    - *Unquoted, unspaced ``key:value``.* A colon is not a separator, because clock times and
      timestamps are built out of colons and splitting on them would destroy exactly the values
      the record is asked to quote. ``{"id":"AB-1"}`` is fine -- the quotes separate it -- and
      so is ``id: AB-1``; bare ``id:AB-1`` keeps the compound.
    - *Values containing a separator.* A quoted string with a comma inside it comes out as two
      tokens. The record is read with this same function, so a record quoting it verbatim comes
      out as the same two tokens and still matches; what is lost is the one-token form.

    JSON strings and escape sequences in text fragments are decoded once before splitting.
    In prose, Windows drive, UNC and explicitly relative paths retain their backslashes.

    Args:
        text: The text to read.

    Keyword Args:
        fold_case: Lowercase each token.
        line_numbers: Read the line numbers a tool put in front of a file's lines. They are
            looked for once the text is decoded, where the tabs behind them can be seen.

    Returns:
        The tokens, in order, duplicates included.
    """
    openings: Collection[str] = ()
    if "\\" in text:
        if not line_numbers:
            openings = frozenset(_ESCAPED_OPENING.findall(text))
        text = _read_coverage_text(text)
    if not line_numbers:
        text = _without_line_numbers(text, openings)
    found: list[str] = []
    for piece in text.translate(_SEPARATOR_TABLE).split():
        token = piece.strip(string.punctuation)
        _, equals, value = token.rpartition("=")
        if equals:
            token = value
        if token:
            found.append(token.lower() if fold_case else token)
    return found


def _distinctive_tokens(text: str, *, line_numbers: bool = True) -> set[str]:
    """Return the tokens in ``text`` that look like values nothing could reconstruct.

    **The rule.** Tokenise with :func:`_tokens`, then keep what is at least
    :data:`_MIN_DISTINCTIVE_LENGTH` characters long and contains at least one digit.

    It is deliberately generic and deliberately crude. The temptation is to match this
    benchmark's hex identifiers, and a rule fitted to those would be worthless on the next
    workload -- the same mistake the tool's own description already had to be rewritten out of
    (see :data:`RECALL_VALUES_DESCRIPTION`). A digit is the one signal shared by nearly
    everything :data:`RECALL_VALUES_DESCRIPTION` lists as unreconstructable: identifiers,
    codes, numbers, versions, timestamps, and most paths and URLs that matter.

    **What it cannot see, stated rather than discovered later.**

    - *Alphabetic values.* A name, a status word, a region, a UUID that happens to have no
      digits: none of these are found, so a group whose results hold only those yields nothing
      and falls through to the tool-name test instead. That is the whole reason the fallback in
      :meth:`ToolResultAnchoredSummarizationCompactionStrategy._drop_before` exists.
    - *Ordinary numbers.* Line numbers, counts, prices and dates are collected as though they
      were identifiers. That over-collects, which makes coverage harder to claim and keeps more
      -- the direction this package errs in everywhere.
    - *Its own leftovers.* A result already shortened by the anchored fallback carries that
      strategy's marker, whose character count is a digit-bearing token no record will ever
      quote. It costs the group one token's worth of coverage, in the keeping direction again.
    - *Whatever :func:`_tokens` cannot separate*, which that function lists.

    Args:
        text: Tool result text to read.

    Keyword Args:
        line_numbers: As :func:`_tokens` takes it.

    Returns:
        The distinctive tokens, case kept, without duplicates.
    """
    return {
        token
        for token in _tokens(text, fold_case=False, line_numbers=line_numbers)
        if len(token) >= _MIN_DISTINCTIVE_LENGTH and any(map(str.isdigit, token))
    }


def result_values(text: str) -> set[str]:
    """Return the distinctive values a record of a tool result reading ``text`` has to quote.

    Its :func:`_distinctive_tokens` but for the line numbers a file-reading tool put in front
    of the lines: they say where a line stood, and a record that quoted them would hold the
    numbers in place of what the lines say.
    """
    return _distinctive_tokens(text, line_numbers=False)


type _RecordCandidate = tuple[dict[str, Any], tuple[str, ...], frozenset[str]]


class ToolAccounts:
    """Recognize whole tool names independently of the separators used for exact values."""

    def __init__(self, tools: Iterable[str]) -> None:
        names = sorted({name.lower() for name in tools if name}, key=len, reverse=True)
        # A longer name can contain a shorter one separated by punctuation.
        choices = "|".join(map(re.escape, names))
        self._names = re.compile(rf"(?<![\w-])({choices})(?![\w-])") if names else None

    def names_with_content(self, text: str, *, marked: bool = False) -> Iterable[str]:
        """A marker bounds one account. Otherwise each tool starts its own account."""
        if self._names is None:
            return
        if "\\" in text:
            text = _read_coverage_text(text)
        parts = self._names.split(text.lower())
        names = parts[1::2]
        if marked:
            if any(char.isalnum() for part in parts[::2] for char in part):
                yield from names
            return
        for name, following in zip(names, parts[2::2], strict=True):
            if any(map(str.isalnum, following)):
                yield name


def tool_group_key(
    messages: list[Message], group: dict[str, Any], *, legacy: bool = False
) -> str | None:
    """Identify a tool group by its calls, the same in every list that holds the group.

    Each call by its call id and the tool's name. A call's own ``id`` is not read: the
    framework mints one per run, and a list rebuilt from a client's history for the next turn
    holds none. A provider that reuses call ids gives two groups one key, which tells neither
    apart. Nothing a pass rewrites in place is read, so a result shortened or an argument
    replaced since leaves the key as it was. None for a span with no identified call.
    Only snapshots keyed by occurrence id need the legacy form.
    """
    calls = sorted(
        (str(identifier), str(content.name or ""))
        for message in messages[group["start_index"] : group["end_index"] + 1]
        for content in message.contents
        if content.type == "function_call"
        and (identifier := (content.id if legacy else None) or content.call_id)
    )
    if not calls:
        return None
    text = "\n".join(f"{call_id}\t{name}" for call_id, name in calls)
    return hashlib.sha256(text.encode()).hexdigest()


def _markable_groups(messages: list[Message]) -> dict[str, int]:
    """Return where each tool group a mark can name ends, by its :func:`tool_group_key`.

    Every tool group in the list is read, held ones included. A key two groups share is left
    out: it cannot say which of them a mark was for.
    """
    ends: dict[str, int] = {}
    shared: set[str] = set()
    for group in group_messages(messages):
        if group.get("kind") != "tool_call":
            continue
        key = tool_group_key(messages, group)
        if key is None:
            continue
        if key in ends:
            shared.add(key)
        ends[key] = int(group["end_index"])
    return {key: end for key, end in ends.items() if key not in shared}


DEFAULT_RESULT_TOKEN_CACHE_BYTES: Final = 64 * 1024 * 1024
# Bump when group text, distinctive tokens or table-row handling changes their meaning.
_RESULT_TOKEN_VERSION: Final = 3


class ResultTokenStore(Protocol):
    """Trusted, host-scoped storage for tokens used to decide which tool results may be removed.

    Isolate tenants, key entries by both version and digest, and enforce I/O deadlines and
    retention in the adapter. Values are case-sensitive and may contain private source data.
    """

    async def get_many(
        self, version: int, digests: Sequence[bytes]
    ) -> Mapping[bytes, frozenset[str]]:
        """Return known entries. Omit misses and preserve empty token sets."""
        ...

    async def put_many(self, version: int, entries: Mapping[bytes, frozenset[str]]) -> None:
        """Upsert immutable values for the supplied version and SHA-256 digests."""
        ...


@dataclass
class _TokenBatch:
    hits: Mapping[bytes, frozenset[str]]
    computed: dict[bytes, frozenset[str]]


def _result_digest(text: str) -> bytes:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).digest()


def _read_hits(
    missing: Sequence[bytes], found: Mapping[bytes, object]
) -> dict[bytes, frozenset[str]]:
    hits: dict[bytes, frozenset[str]] = {}
    for key in missing:
        if key in found:
            value = found[key]
            if not isinstance(value, frozenset) or not all(
                isinstance(token, str) for token in cast(frozenset[object], value)
            ):
                raise ValueError("Invalid stored token set.")
            hits[key] = cast(frozenset[str], value)
    return hits


def _settled_target_texts(
    messages: list[Message], start: int, refetchable: Collection[str]
) -> Iterable[tuple[int, str | None]]:
    """Each settled round's results as one text, or None where a full capture would not take it."""
    for i in range(start, len(messages), 2):
        call, result = messages[i : i + 2]
        if result.role == "user":
            yield i, None
            continue
        matched = (_ATTRIBUTION_KEY in call.additional_properties) == (
            _ATTRIBUTION_KEY in result.additional_properties
        )
        taken = matched and not refetchable_group((call, result), refetchable)
        # Joined as :func:`_group_result_text` joins a group's results.
        text = _RESULT_SEPARATOR.join(cast(str, answer.result) for answer in result.contents)
        yield i, text if taken else None


class _ResultTokenCache:
    """Keep immutable coverage values by content across passes, including worker threads."""

    def __init__(
        self,
        max_bytes: int = DEFAULT_RESULT_TOKEN_CACHE_BYTES,
        store: ResultTokenStore | None = None,
    ) -> None:
        if max_bytes < 0:
            raise ValueError("result_token_cache_bytes must be non-negative.")
        self._max_bytes = max_bytes
        self._store = store
        self._batch: ContextVar[_TokenBatch | None] = ContextVar("result_token_batch", default=None)
        self._bytes = 0
        self._entries: OrderedDict[bytes, tuple[frozenset[str], int]] = OrderedDict()
        self._lock = Lock()

    def tokens(self, text: str) -> frozenset[str]:
        if self._max_bytes == 0 and self._store is None:
            return frozenset(result_values(text))
        key = _result_digest(text)
        with self._lock:
            if (entry := self._entries.get(key)) is not None:
                self._entries.move_to_end(key)
                return entry[0]

        batch = self._batch.get() if self._store is not None else None
        values = batch.hits.get(key) if batch is not None else None
        if values is None:
            if batch is not None and key in batch.computed:
                return batch.computed[key]
            values = frozenset(result_values(text))
            if batch is not None:
                batch.computed[key] = values
        if self._max_bytes == 0:
            return values
        # Charge for the entry, each token and set slot, and up to four bytes per character.
        size = 512 + sum(128 + 4 * len(value) for value in values)
        if size > self._max_bytes:
            return values
        with self._lock:
            # Another session may have filled the same entry while this one tokenised.
            if key not in self._entries:
                while self._bytes + size > self._max_bytes:
                    _, (_, evicted_size) = self._entries.popitem(last=False)
                    self._bytes -= evicted_size
                self._entries[key] = (values, size)
                self._bytes += size
        return values

    def _missing(self, texts: Iterable[str]) -> list[bytes]:
        keys = dict.fromkeys(map(_result_digest, texts))
        with self._lock:
            return [key for key in keys if key not in self._entries]

    async def run[**P, R](
        self,
        texts: Callable[[], Iterable[str]],
        step: Callable[P, R],
        /,
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> R:
        """Batch optional store I/O around a synchronous record scan, scoped to this pass."""
        store = self._store
        if store is None:
            return await off_loop(step, *args, **kwargs)
        missing = await off_loop(lambda: self._missing(texts()))
        hits: dict[bytes, frozenset[str]] = {}
        errors = 0
        seconds = 0.0
        if missing:
            started = monotonic()
            try:
                found = await store.get_many(_RESULT_TOKEN_VERSION, missing)
                hits = await off_loop(_read_hits, missing, found)
            except Exception:
                errors += 1
            seconds += monotonic() - started
        batch = _TokenBatch(hits, {})
        binding = self._batch.set(batch)
        try:
            result = await off_loop(step, *args, **kwargs)
        finally:
            self._batch.reset(binding)
        if batch.computed:
            started = monotonic()
            try:
                await store.put_many(_RESULT_TOKEN_VERSION, batch.computed)
            except Exception:
                errors += 1
            seconds += monotonic() - started
        if missing or batch.computed:
            logger.log(
                logging.WARNING if errors else logging.INFO,
                "Result token store: hits=%d misses=%d computed=%d errors=%d seconds=%.3f",
                len(hits),
                len(missing) - len(hits),
                len(batch.computed),
                errors,
                seconds,
            )
        return result


def _is_recall_group(
    messages: Sequence[Message],
    group: dict[str, Any],
    *,
    recall_results: dict[int, str] | None = None,
) -> bool:
    """Return whether a group is itself a record rather than ordinary tool work.

    Shared by the strategy and the middleware for the same reason :func:`find_record_index` is:
    one half must not count a record as work still to be covered while the other treats it as
    the coverage. A record this package wrote is a record group too, though it holds no call: it
    is an assistant message, so the framework groups it as narration, and without this it would
    be neither a record to :func:`active_record_groups` nor anything the readers of tool groups
    skip by name.

    Args:
        messages: The conversation the span indexes into.
        group: One span from :func:`group_messages`.

    Returns:
        True when the span contains a call to the recall tool, the result of one -- a call and
        its result can land in separate spans when another message sits between them -- or a
        record this package wrote.
    """
    members = messages[group["start_index"] : group["end_index"] + 1]
    if any(_is_written_record(message) for message in members):
        return True
    if recall_results is None:
        recall_results = _recall_results(messages)
    return any(
        id(content) in recall_results
        or (
            message.role == "assistant"
            and content.type == "function_call"
            and content.name == RECALL_TOOL_NAME
            and not content.hosted
            and not content.informational_only
        )
        for message in members
        for content in message.contents
    )


def _preserve_records(messages: list[Message]) -> int:
    """Mark every recall record in the conversation as protected from removal, and count them.

    Re-applied on every pass rather than set once, because compaction runs against a freshly
    loaded conversation and the annotations a previous pass wrote are not there when the next
    one starts -- the same reason the framework re-derives its own exclusion flags each time.

    *Every* record, not only the newest. An older record is the sole account of the groups
    behind it, and :meth:`ToolResultAnchoredSummarizationCompactionStrategy._drop_before`
    already refuses to delete one; without this the fallback would shorten it instead, which
    loses the same facts more quietly.

    Both halves of the identity are required. The call must name the recall tool and the result
    must carry :data:`RECORD_MARKER`, matching :func:`find_record_index`, so that an uninvited
    call the gate refused -- which returns ordinary text and preserves nothing -- does not get
    itself protected as though it had recorded something. A record this package wrote carries
    both in one message (:func:`_is_written_record`).

    Args:
        messages: The conversation, whose messages are annotated in place.

    Returns:
        How many records the conversation carries. Counted here rather than by a second walk
        because this is already the one place that applies both halves of the identity, and a
        counter disagreeing with what is protected would report a floor the prompt does not
        actually have. The walk is :func:`active_record_groups`, so a record a consolidated
        one replaced is neither counted nor re-protected.
    """
    return _preserve_members(
        [
            messages[group["start_index"] : group["end_index"] + 1]
            for group in active_record_groups(messages)
        ]
    )


def _preserve_members(records: list[list[Message]]) -> int:
    for members in records:
        for message in members:
            if not is_preserved(message):
                set_preserved(message, preserved=True, reason=PRESERVE_REASON)
    return len(records)


def active_record_groups(messages: list[Message]) -> list[dict[str, Any]]:
    """Return the spans of every record still being sent, oldest first.

    The identity :func:`_preserve_records` applies -- a call naming the recall tool, and a result
    carrying :data:`RECORD_MARKER`, or a record this package wrote -- over messages that are not
    excluded, because
    :func:`record_text` reads nothing off an excluded one. Public because the composed row reads
    it to decide whether there is more than one record to merge; the standalone row reads it
    only through :func:`_preserve_records`.

    Args:
        messages: The conversation, already grouped.

    Returns:
        One span from :func:`group_messages` per record.
    """
    return _active_record_groups(messages, group_messages(messages), _recall_results(messages))


def _active_record_groups(
    messages: list[Message], spans: list[dict[str, Any]], recall_results: dict[int, str]
) -> list[dict[str, Any]]:
    return [
        group
        for group in spans
        if _is_recall_group(messages, group, recall_results=recall_results)
        and any(
            _record_text(message, recall_results)
            for message in messages[group["start_index"] : group["end_index"] + 1]
        )
    ]


def consolidatable_record_groups(
    messages: list[Message], *, replay: bool = False
) -> list[dict[str, Any]]:
    """Return the active records a consolidation may replace on this pass, oldest first.

    :func:`active_record_groups`, less any record whose call and result would not both keep the
    exclusion -- :func:`~._preserve.removable_whole`. On the live path that is the record whose
    result the current model call carried in: the record the model has just written, on the call
    right after the one that wrote it. Replacing it there would store its result as excluded and
    leave its call standing, which a provider refuses. It stays out of this pass's merge
    or rewrite and is in the next one's, once its result has been stored. It remains a record to
    everything else -- preserved, counted, and the anchor if it is the newest. Spans containing
    content outside the matched records also stay intact, since the summarizer never sees it;
    except reasoning attached to a record in a completed user turn. Reasoning in the active
    tool loop remains intact, as does the record prefix before any later retained reasoning,
    except while the composed strategy, under its default ``"shed"`` overflow policy, fits a
    prompt over its budget, in its chain or in a background merge and the pass that applies it.
    So does
    a record whose call id another output answers too, which excluding the call would orphan.
    Results carrying metadata, provider state or non-text items also stay whole.

    Args:
        messages: The conversation, already grouped.

    Keyword Args:
        replay: Restore a previously accepted edit on its exact sources, including the prefix
            on which later reasoning was produced. Never use this to decide a new replacement.

    Returns:
        The spans :meth:`ToolResultAnchoredSummarizationCompactionStrategy.consolidate_records`
        may be handed.
    """
    return _consolidatable_record_groups(messages, replay=replay)[0]


#: Why a record before the last retained reasoning block is not eligible to merge.
REASONING_PREFIX_EXCLUSION: Final = "reasoning_prefix"


def _consolidatable_record_groups(
    messages: list[Message],
    *,
    replay: bool = False,
    exclusions: dict[str, int] | None = None,
) -> tuple[list[dict[str, Any]], dict[int, str], list[dict[str, Any]]]:
    """Return eligible groups, matched recall results and all active record groups."""
    spans = group_messages(messages)
    matches = function_result_candidates(messages)
    recalls = _recall_results(messages, matches)
    removable = removable_spans(messages, spans, matches=matches)
    record_contents = _record_contents(messages, matches, recalls)
    completed_before = _completed_user_boundary(messages)
    last_reasoning = -1 if replay else _last_reasoning_index(messages)
    answered = _answered_elsewhere(messages, matches)
    groups: list[dict[str, Any]] = []
    active = _active_record_groups(messages, spans, recalls)
    for group in active:
        if (group["start_index"], group["end_index"]) not in removable:
            reason = "not_removable_whole"
        elif group["end_index"] < last_reasoning:
            reason = REASONING_PREFIX_EXCLUSION
        elif not _record_only_group(
            messages,
            group,
            record_contents,
            completed_before=completed_before,
            last_reasoning=last_reasoning,
        ):
            reason = "held_or_additional_content"
        elif not _plain_record_results(messages, group):
            reason = "nonplain_result"
        elif _call_ids(messages, group) & answered:
            reason = "shared_call"
        else:
            groups.append(group)
            continue
        if exclusions is not None:
            exclusions[reason] = exclusions.get(reason, 0) + 1
    return groups, recalls, active


def _answered_elsewhere(
    messages: Sequence[Message], matches: dict[ContentPosition, tuple[ContentPosition, ...]]
) -> set[str]:
    """Return the call ids of outputs that answer no unanswered call: extra outputs of a call."""
    return {
        str(messages[index].contents[position].call_id)
        for (index, position), candidates in matches.items()
        if not candidates
    }


def _call_ids(messages: Sequence[Message], group: dict[str, Any]) -> set[str]:
    return {
        str(content.call_id)
        for message in messages[group["start_index"] : group["end_index"] + 1]
        for content in message.contents
        if content.type == "function_call" and content.call_id
    }


def reshapeable_record_groups(
    messages: list[Message], *, replay: bool = False
) -> list[dict[str, Any]]:
    """Return the model-made records a reshape may rewrite as written records, oldest first.

    :func:`consolidatable_record_groups` that hold one recall call and its one result, framed the
    way :func:`make_recall_tool` frames it or as :data:`RECORD_MARKER` and a space, so the payload
    after that framing can move into the written record byte for byte, and carrying nothing a
    written record cannot -- see :func:`_reshape_payload`.

    Args:
        messages: The conversation, already grouped.

    Returns:
        The spans :meth:`ToolResultAnchoredSummarizationCompactionStrategy.reshape_records` may be
        handed.
    """
    groups, recalls, _ = _consolidatable_record_groups(messages, replay=True)
    eligible = [
        group
        for group in groups
        if not any(
            _is_written_record(message)
            for message in messages[group["start_index"] : group["end_index"] + 1]
        )
        and _reshape_payload(messages, group, recalls) is not None
    ]
    if replay:
        return eligible
    barrier = _last_reasoning_index(messages, excluding=_span_indices(eligible))
    return [group for group in eligible if group["start_index"] > barrier]


def _reshape_payload(
    messages: Sequence[Message], group: dict[str, Any], recall_results: dict[int, str]
) -> str | None:
    """Return a record's payload exactly as the model wrote it, or None without one exact form.

    Only the framing comes off, never whitespace: :func:`record_body` strips both ends for the
    summarizer, and a reshape must keep indentation and trailing space the values carry. A
    written record is one bare text, so a result whose items carry metadata, a non-text item or
    provider state, or which carries fields of its own, has no exact form -- the rule
    :func:`~._tool_result.can_shorten_result` sets for shortening a result in place.
    """
    members = messages[group["start_index"] : group["end_index"] + 1]
    contents = [
        content
        for message in members
        for content in message.contents
        if id(content) in recall_results and RECORD_MARKER in str(content.result)
    ]
    if len(contents) != 1 or not _bare_text_result(contents[0], members):
        return None
    result = str(contents[0].result)
    if result.startswith(f"{WRITTEN_RECORD_PREFIX}\n"):
        return result[len(WRITTEN_RECORD_PREFIX) + 1 :]
    if result.startswith(f"{RECORD_MARKER} ") and not result.startswith(WRITTEN_RECORD_PREFIX):
        return result[len(RECORD_MARKER) + 1 :]
    return None


def _bare_text_result(content: Content, members: Sequence[Message]) -> bool:
    """Return whether ``content`` is a result whose text is all it carries."""
    return (
        can_shorten_result(content)
        and not content.annotations
        and content.raw_representation is None
        and (
            content.items is None
            or "\n".join(item.text or "" for item in content.items) == str(content.result)
        )
        and (
            not content.additional_properties
            or _only_inherited_openai_call_properties(content, members)
        )
    )


def _only_inherited_openai_call_properties(result: Content, members: Sequence[Message]) -> bool:
    """Recognize the call metadata the framework copies onto a local recall result."""
    props = result.additional_properties
    item_id = props.get("fc_id")
    status = props.get("status")
    if (
        not isinstance(item_id, str)
        or not item_id.startswith("fc_")
        or status not in (None, "completed")
        or props != {"fc_id": item_id, "status": status, "openai": {"item_id": item_id}}
        or not result.call_id
        or result.status is not None
        or result.exception is not None
    ):
        return False
    calls = [
        call
        for message in members
        for call in message.contents
        if call.type == "function_call" and call.call_id == result.call_id
    ]
    return (
        len(calls) == 1
        and calls[0].name == RECALL_TOOL_NAME
        and not calls[0].hosted
        and calls[0].id == result.id
        and calls[0].additional_properties == props
    )


def _plain_record_results(messages: Sequence[Message], group: dict[str, Any]) -> bool:
    members = messages[group["start_index"] : group["end_index"] + 1]
    return all(
        _bare_text_result(content, members)
        for message in members
        for content in message.contents
        if content.type == "function_result"
    )


def reshape_payloads(messages: list[Message], groups: list[dict[str, Any]]) -> list[str]:
    """Return each reshapeable record's exact payload, the text its written record carries."""
    recalls = _recall_results(messages)
    payloads: list[str] = []
    for group in groups:
        payload = _reshape_payload(messages, group, recalls)
        if payload is None:
            raise ValueError("A record handed to reshape_payloads has no exact payload.")
        payloads.append(payload)
    return payloads


def _record_contents(
    messages: Sequence[Message],
    matches: dict[ContentPosition, tuple[ContentPosition, ...]],
    recalls: dict[int, str],
) -> set[int]:
    record_contents: set[int] = set()
    for (message_index, position), candidates in matches.items():
        result = messages[message_index].contents[position]
        if id(result) in recalls and RECORD_MARKER in str(result.result):
            call_index, call_position = candidates[0]
            record_contents.update((id(result), id(messages[call_index].contents[call_position])))
    return record_contents


def _span_indices(groups: list[dict[str, Any]]) -> set[int]:
    return {
        index for group in groups for index in range(group["start_index"], group["end_index"] + 1)
    }


#: Whether retained reasoning bars record edits before it. Off while the composed strategy, under
#: its ``"shed"`` overflow policy, fits a prompt over its budget (its chain, or a background merge
#: and the pass applying it), where the shed edits that prefix anyway and loses values.
_REASONING_PREFIX_GUARD: ContextVar[bool] = ContextVar("reasoning_prefix_guard", default=True)


@contextmanager
def _reasoning_prefix_guarded(guarded: bool) -> Generator[None]:
    """Set the guard within this scope, whichever way an enclosing scope set it."""
    token = _REASONING_PREFIX_GUARD.set(guarded)
    try:
        yield
    finally:
        _REASONING_PREFIX_GUARD.reset(token)


@contextmanager
def _reasoning_prefix_yields_to_budget() -> Generator[None]:
    """Let record edits change the prefix of retained reasoning within this scope."""
    with _reasoning_prefix_guarded(False):
        yield


def _reasoning_prefix_guard_on() -> bool:
    return _REASONING_PREFIX_GUARD.get()


def _last_reasoning_index(messages: Sequence[Message], *, excluding: Collection[int] = ()) -> int:
    """Locate the last retained reasoning block, whose prefix must remain unchanged."""
    if not _reasoning_prefix_guard_on():
        return -1
    return next(
        (
            index
            for index in range(len(messages) - 1, -1, -1)
            if index not in excluding
            and not messages[index].additional_properties.get(EXCLUDED_KEY)
            and any(content.type == "text_reasoning" for content in messages[index].contents)
        ),
        -1,
    )


def _record_has_external_hold(message: Message) -> bool:
    return is_preserved(message) and (
        message.additional_properties.get(PRESERVE_REASON_KEY) != PRESERVE_REASON
    )


def _record_only_group(
    messages: Sequence[Message],
    group: dict[str, Any],
    record_contents: set[int],
    *,
    completed_before: int,
    last_reasoning: int,
) -> bool:
    """Allow only matched records and their reasoning from completed user turns."""
    if group["end_index"] < last_reasoning:
        return False
    completed = group["end_index"] < completed_before
    for message in messages[group["start_index"] : group["end_index"] + 1]:
        if _record_has_external_hold(message):
            return False
        if _is_written_record(message) and all(c.type == "text" for c in message.contents):
            continue
        if any(
            id(content) not in record_contents
            and not (completed and message.role == "assistant" and content.type == "text_reasoning")
            for content in message.contents
        ):
            return False
    return True


def record_body(messages: list[Message], group: dict[str, Any]) -> str:
    """Return what the model wrote in one record, without the marker and the tool's preamble.

    What a summarizer is handed when records are merged or rewritten: the marker and the
    preamble are this module's framing rather than content, and sending them would invite a
    summary that repeats them or, worse, paraphrases the instruction they carry.

    Args:
        messages: The conversation the span indexes into.
        group: One span from :func:`active_record_groups`.

    Returns:
        The record's own text, several results in one span joined by newlines.
    """
    return _record_body(messages, group, _recall_results(messages))


def record_bodies(messages: list[Message], groups: list[dict[str, Any]]) -> list[str]:
    """Render a pass's record bodies using one history match."""
    recalls = _recall_results(messages)
    return [_record_body(messages, group, recalls) for group in groups]


def _record_body(
    messages: list[Message], group: dict[str, Any], recall_results: dict[int, str]
) -> str:
    return "\n".join(
        body
        for message in messages[group["start_index"] : group["end_index"] + 1]
        for body in _record_parts(_record_text(message, recall_results))
    )


def _record_parts(text: str) -> Iterable[str]:
    """Keep each recall result separate even when a provider batches several in one message."""
    for part in text.split(RECORD_MARKER)[1:]:
        if body := part.strip().removeprefix(RECORD_PREAMBLE).strip():
            yield body


def covered_tools(
    messages: list[Message], groups: list[dict[str, Any]], active: list[dict[str, Any]]
) -> list[frozenset[str]]:
    """Return, per record in ``groups``, the tools whose results it covers.

    A record this package merged carries its sources' tools (:data:`RECORD_TOOLS_KEY`). Any
    other covers the tools called since the active record before it; ``active`` holds every
    active record, so one a merge may not take still ends what the record before it covered.
    """
    ends = sorted(int(record["end_index"]) for record in active)
    covered: list[frozenset[str]] = []
    for group in groups:
        start, end = int(group["start_index"]), int(group["end_index"])
        stored = next(
            (
                message.additional_properties[RECORD_TOOLS_KEY]
                for message in messages[start : end + 1]
                if RECORD_TOOLS_KEY in message.additional_properties
            ),
            None,
        )
        if stored is not None:
            covered.append(frozenset(str(name) for name in stored))
            continue
        before = bisect_left(ends, start)
        after = ends[before - 1] + 1 if before else 0
        covered.append(
            frozenset(
                content.name
                for message in messages[after:start]
                for content in message.contents
                if content.type == "function_call"
                and content.name
                and content.name != RECALL_TOOL_NAME
            )
        )
    return covered


def build_record_message(text: str) -> Message:
    """Return the message a written record is inserted as: an assistant turn, not a tool call.

    **Not a tool call, because a provider validates tool calls.** A recall call and its result under
    a client-minted call id, shaped as the recall tool shapes one, is refused by Foundry on the next
    request with ``400 invalid_payload``. A call the model made carries the provider's own identity
    for it; a fabricated one does not. This constraint applies to every record. An ordinary
    message is what the user half already inserts for its summaries, and no provider validates
    one against its own history.

    **An assistant message rather than a user one.** A record stands for results of tool calls
    the model already made. Read in an assistant turn it is the model's own earlier statement;
    the same words in a user turn are the user speaking, and the preamble -- treat these values as
    authoritative -- would read as an instruction. The user half also reads user turns and
    nothing else: a record in one would sit in its band, and a record written after the newest
    real turn would take the live request's place in the tail it keeps verbatim. As an assistant
    message the record is outside that half altogether, and the wait's response clock, which
    counts assistant messages, counts it as it counted the synthesised call it replaces. The
    cached prefix is the same either way: the record goes where the newest record it replaces
    stood, and everything from there on is re-billed whatever its role. Neither role keeps
    strict alternation at that position. The message after a record is normally the model's own
    reply to the recall result, so this one can sit beside another assistant message; a user
    record would sit beside the user turn in front of it just as often. The clients this package
    runs against accept consecutive messages of one role; a provider that does not would need
    its client to merge them, and that is unmeasured.

    **Assistant prose is what the fallback sheds**, so a record written as narration needs
    protection.
    This one is preserved on the pass that inserts it, by the walk that protects every record
    (:func:`_preserve_records`), and the anchored fallback skips a preserved message on each of
    its removal paths, narration included.

    **The text is the recall tool's result, byte for byte**: the marker, the preamble, then the
    record. :func:`record_body` reads it the way it reads the tool's, and
    :func:`_is_written_record` requires its package-written metadata as well as that opening.
    What it no longer carries is the second copy a recall call holds in its arguments, and that
    is the trap in the composed row's
    acceptance rule, "smaller than what it replaces": measured against a record the model made,
    call and all, a replacement in this form is about half the size whatever its text says, and
    the rule would pass a rewrite that had shortened nothing. So the rule is not measured against
    the messages being replaced. Both sides are measured in this form -- the candidate, and each
    replaced record's body rebuilt through this function -- so a replacement is kept only when
    its text is shorter than theirs.

    Args:
        text: The record's own text, without marker or preamble.

    Returns:
        The message, with no id yet: :func:`identify_record` gives it one once its source link
        is set.
    """
    return _record_message(text)


def merged_record_messages(text: RecordText, lineage: str | None) -> list[Message]:
    """Build the ordered outputs of one edit with a distinct source link for each part."""
    parts = [text] if isinstance(text, str) else text
    records: list[Message] = []
    for index, part in enumerate(parts, 1):
        record = build_record_message(part)
        if lineage is not None:
            record.additional_properties[LINEAGE_KEY] = (
                lineage if len(parts) == 1 else f"{lineage}.{index}"
            )
        records.append(identify_record(record))
    return records


@dataclass(frozen=True)
class _RecordStanding:
    """One standing record as coverage reads it: where it sits, its text, tokens and accounts."""

    index: int
    text: str
    tokens: frozenset[str]
    accounts: Counter[str]


@dataclass(frozen=True)
class _RecordCoverage:
    """What the standing records quote and account for, read per candidate group.

    A record an over-budget drop took is read only for the groups in front of it, which it
    covered before it was dropped: a later group whose values only it quotes is quoted nowhere
    the model can read. Each record is tokenized and its tools counted once, and the dropped
    records are indexed once (each token by the latest dropped record quoting it, each tool by
    running totals from the end), so a group is read in time that depends on its own values and
    tools, not on how many records or tools the conversation holds. ``dropped`` is in index
    order. Table rows are indexed the same way, each record parsed once and only when a group
    asks, and only the latest text built is kept, so memory stays linear however drops and
    groups interleave.
    """

    kept: list[_RecordStanding]
    dropped: list[_RecordStanding]
    demand: Counter[str]
    kept_tokens: frozenset[str] = field(init=False)
    kept_accounts: Counter[str] = field(init=False)
    latest_drop: dict[str, int] = field(init=False)
    drop_totals: dict[str, tuple[list[int], list[int]]] = field(init=False)
    drop_order: list[int] = field(init=False)
    read_text: dict[int, str] = field(init=False)
    row_index: list[tuple[frozenset[tuple[str, str]], dict[tuple[str, str], int]]] = field(
        init=False
    )

    def __post_init__(self) -> None:
        set_ = object.__setattr__
        set_(self, "drop_order", [record.index for record in self.dropped])
        set_(self, "read_text", {})
        set_(self, "row_index", [])
        set_(self, "kept_tokens", frozenset[str]().union(*(r.tokens for r in self.kept)))
        # Added in place: ``sum`` would copy the running total once per record.
        accounts = Counter[str]()
        for record in self.kept:
            accounts.update(record.accounts)
        set_(self, "kept_accounts", accounts)
        latest: dict[str, int] = {}
        found: dict[str, list[tuple[int, int]]] = {}
        for record in self.dropped:
            for token in record.tokens:
                latest[token] = max(latest.get(token, -1), record.index)
            for name, count in record.accounts.items():
                found.setdefault(name, []).append((record.index, count))
        totals: dict[str, tuple[list[int], list[int]]] = {}
        for name, entries in found.items():
            entries.sort()
            suffix = [0] * (len(entries) + 1)
            for position in range(len(entries) - 1, -1, -1):
                suffix[position] = suffix[position + 1] + entries[position][1]
            totals[name] = ([index for index, _ in entries], suffix)
        set_(self, "latest_drop", latest)
        set_(self, "drop_totals", totals)

    def quoted(self, group: dict[str, Any], values: frozenset[str]) -> set[str]:
        """Return the values of ``group`` the records it is read against quote."""
        end = int(group["end_index"])
        return {
            value
            for value in values
            if value in self.kept_tokens or self.latest_drop.get(value, -1) > end
        }

    def named(self, group: dict[str, Any], names: Iterable[str]) -> set[str]:
        """Return which of ``names`` they account for as often as the candidates call them."""
        end = int(group["end_index"])
        named: set[str] = set()
        for name in set(names):
            behind = 0
            if name in self.drop_totals:
                indices, suffix = self.drop_totals[name]
                behind = suffix[bisect_right(indices, end)]
            if self.kept_accounts[name] + behind >= self.demand[name]:
                named.add(name)
        return named

    def text(self, group: dict[str, Any]) -> str:
        """Return the text of the records ``group`` is read against, in order."""
        behind = bisect_right(self.drop_order, int(group["end_index"]))
        # Only the latest is kept: groups are read in order, so neighbours share it.
        if (text := self.read_text.get(behind)) is None:
            read = sorted([*self.kept, *self.dropped[behind:]], key=lambda record: record.index)
            text = "\n".join(record.text for record in read)
            self.read_text.clear()
            self.read_text[behind] = text
        return text

    def quoted_rows(
        self, group: dict[str, Any], rows: Iterable[tuple[str, str]]
    ) -> set[tuple[str, str]]:
        """Return which Markdown table ``rows`` the records ``group`` is read against carry."""
        if not self.row_index:
            latest: dict[tuple[str, str], int] = {}
            for record in self.dropped:
                for row in _table_rows(record.text).values():
                    latest[row] = max(latest.get(row, -1), record.index)
            kept = frozenset(
                row for record in self.kept for row in _table_rows(record.text).values()
            )
            self.row_index.append((kept, latest))
        kept, latest = self.row_index[0]
        end = int(group["end_index"])
        return {row for row in rows if row in kept or latest.get(row, -1) > end}


def _is_record_drop(message: Message) -> bool:
    properties = message.additional_properties
    return bool(
        properties.get(EXCLUDED_KEY, False)
        and properties.get(EXCLUDE_REASON_KEY) == RECORD_DROP_EXCLUDE_REASON
    )


def _dropped_record_text(message: Message) -> str:
    """Return the text of a record an over-budget drop took out of the prompt.

    The drop loses the record, not the decision it licensed: what the record covered was
    removed behind it, and reading its text here keeps that removal on a later pass over
    stored originals, where the covered groups would otherwise come back larger than the
    record that was dropped to make room.
    """
    if not _is_record_drop(message):
        return ""
    if _is_written_record(message):
        return message.text
    return "\n".join(
        str(content.result)
        for content in message.contents
        if content.type == "function_result" and RECORD_MARKER in str(content.result)
    )


#: The form :func:`_call_identity` gives a call with neither an occurrence nor a durable message id.
_BARE_CALL_IDENTITY: Final = "call:"


def _bound_to_content(identity: str, contents: Sequence[Content]) -> str:
    """Bind a bare call identity to what the record says; a provider can reuse a call id.

    Empty when the contents have no digest, so a record that cannot be told apart is not named.
    """
    if not identity.startswith(_BARE_CALL_IDENTITY):
        return identity
    digest = content_digest(contents)
    return f"{identity}\ncontent:{digest}" if digest else ""


def _drop_parts(members: Sequence[Message], recalls: dict[int, str]) -> list[str]:
    """Name each record ``members`` hold, in order; an empty name for one that cannot be named."""
    parts: list[str] = []
    for message in members:
        if message.additional_properties.get(EXCLUDED_KEY, False):
            continue
        if _is_written_record(message):
            identity = _bound_to_content(_record_identity(message, recalls), message.contents)
            lineage = message.additional_properties.get(LINEAGE_KEY)
            if identity and isinstance(lineage, str) and lineage:
                identity = f"{identity}\nlineage:{lineage}"
            elif identity.startswith(_TEXT_IDENTITY):
                # Text alone names another record that repeats it once this one is pruned.
                durable = durable_message_id(message.message_id)
                identity = f"{identity}\nid:{message.message_id}" if durable else ""
            parts.append(identity)
            continue
        parts.extend(
            _bound_to_content(recalls[id(content)], [content])
            for content in message.contents
            if id(content) in recalls and RECORD_MARKER in str(content.result)
        )
    return parts


def records_in(messages: list[Message], groups: Sequence[dict[str, Any]]) -> int:
    """Return how many records ``groups`` hold: a round of parallel recalls holds several."""
    recalls = _recall_results(messages)
    return sum(
        len(_drop_parts(messages[group["start_index"] : group["end_index"] + 1], recalls))
        for group in groups
    )


def _drop_identity(members: Sequence[Message], recalls: dict[int, str]) -> str:
    """Name a record group for an over-budget drop by every record it holds, in order.

    A drop is put back on the whole group, so a group that has gained or lost a record since is
    another name. Each recall result is named by its identity, and a written record by its
    identity and lineage. A written record with neither a stand-in link nor lineage is named by
    its text and its durable message id, since another record can repeat its text once it is
    pruned, and has no name without that id. A recall record, or a written one standing in for
    it, with neither an occurrence nor a durable message id is named by its call id and what it
    says, since a later call can reuse the id. A group holding a record that cannot be named has
    no name.
    """
    parts = _drop_parts(members, recalls)
    return "\n\n".join(parts) if parts and all(parts) else ""


def droppable_records(
    messages: list[Message], *, replay: bool = False
) -> list[tuple[str, dict[str, Any]]]:
    """Return the identity and span of each record an over-budget drop may take, oldest first.

    The records a merge could replace (:func:`consolidatable_record_groups`), so never one
    another strategy or the host holds, one sharing its span with other content, or one whose
    call and result would not leave together. The newest record stays as well: it is the anchor
    the record phase drops covered groups behind. A record is named by what both the copies of
    a call and the store carry (:func:`_drop_identity`), and one whose name another active
    record shares is left, because the drop is put back by that name.

    Args:
        messages: The conversation, already grouped.

    Keyword Args:
        replay: Judge as :func:`consolidatable_record_groups` does when it puts an accepted
            edit back.
    """
    eligible, recalls, active = _consolidatable_record_groups(messages, replay=replay)
    allowed = {id(group) for group in eligible}
    named = [
        (_drop_identity(messages[group["start_index"] : group["end_index"] + 1], recalls), group)
        for group in active
    ]
    counts = Counter(identity for identity, _ in named)
    return [
        (identity, group)
        for identity, group in named[:-1]
        if identity and counts[identity] == 1 and id(group) in allowed
    ]


def drop_records(
    messages: list[Message],
    identities: Collection[str],
    *,
    within: tuple[int, int] | None = None,
) -> list[Message]:
    """Exclude each record named in ``identities``, and return the messages excluded.

    Puts back a drop decided on another list, judged as :func:`droppable_records` judged it: a
    record that has since come to be held, to share its span, to be the newest, or to share its
    name with another active record is left in place.

    Args:
        messages: The conversation, mutated in place. Already grouped.
        identities: The names :func:`droppable_records` gave the dropped records.

    Keyword Args:
        within: The first and last index a drop may reach, as the drop's decision bounded it.
    """
    if not identities:
        return []
    first, last = within if within is not None else (0, len(messages) - 1)
    return drop_record_groups(
        messages,
        [
            group
            for identity, group in droppable_records(messages, replay=True)
            if identity in identities
            and int(group["start_index"]) >= first
            and int(group["end_index"]) <= last
        ],
    )


def dropped_record_groups(messages: list[Message]) -> list[tuple[str, dict[str, Any]]]:
    """Return the identity and span of each record an over-budget drop took out, oldest first.

    Named as :func:`droppable_records` named it while it was sent. One that shares its name with
    another record, standing or dropped, is left out: its decision cannot be told from the other's.
    So is one the host has excluded or preserved since: it is the host's to send.

    Args:
        messages: The conversation, already grouped.
    """
    out = [
        _is_record_drop(message)
        and not is_host_excluded(message)
        and not _record_has_external_hold(message)
        for message in messages
    ]
    if not any(out):
        return []
    standing = list(messages)
    for index, dropped in enumerate(out):
        if dropped:
            standing[index] = message = copy(messages[index])
            message.additional_properties = dict(message.additional_properties)
            set_excluded(message, excluded=False)
    recalls = _recall_results(standing)
    named = [
        (_drop_identity(standing[group["start_index"] : group["end_index"] + 1], recalls), group)
        for group in _active_record_groups(standing, group_messages(standing), recalls)
    ]
    counts = Counter(identity for identity, _ in named)
    return [
        (identity, group)
        for identity, group in named
        if identity
        and counts[identity] == 1
        and all(out[group["start_index"] : group["end_index"] + 1])
    ]


def restore_record_group(messages: list[Message], group: dict[str, Any]) -> None:
    """Send the dropped record ``group`` spans again, held as the record phase holds a record."""
    for message in messages[group["start_index"] : group["end_index"] + 1]:
        set_excluded(message, excluded=False)
        message.additional_properties.pop(EXCLUDE_REASON_KEY, None)
        set_preserved(message, preserved=True, reason=PRESERVE_REASON)


def _drop_record(members: list[Message]) -> list[Message]:
    for message in members:
        # Released first, as a consolidated record is: "preserved" means "included".
        set_preserved(message, preserved=False)
        set_excluded(message, excluded=True, reason=RECORD_DROP_EXCLUDE_REASON)
    return members


def drop_record_groups(messages: list[Message], groups: list[dict[str, Any]]) -> list[Message]:
    """Exclude the records ``groups`` span, from :func:`droppable_records`."""
    return [
        message
        for group in groups
        for message in _drop_record(messages[group["start_index"] : group["end_index"] + 1])
    ]


def _quotable_text(message: Message) -> str:
    """Return what ``message`` says, calls with and was answered, as one text."""
    parts: list[str] = []
    for content in message.contents:
        if content.type == "function_result":
            parts.append(content.result if isinstance(content.result, str) else str(content.result))
        elif content.type == "function_call":
            parts.append(str(content.arguments))
        elif content.text:
            parts.append(content.text)
    return "\n".join(parts)


def record_drop_order(
    messages: list[Message], candidates: Sequence[tuple[str, dict[str, Any]]]
) -> list[tuple[str, dict[str, Any]]]:
    """Order the records an over-budget drop may take, the first to go first.

    The older half of ``candidates`` by tokens goes before the newer half, so a drop still
    breaks the prompt as far back as it can. Within each half the record whose values the
    conversation went on to use least goes first: a record is scored by how many of its
    distinctive values (:func:`_distinctive_tokens`) the included messages after it quote,
    whoever wrote them. Equal scores go oldest first, so records nothing quotes are dropped in
    the order they were written.

    The later messages are only split into tokens and matched against the candidates' values:
    reading each one's own distinctive values takes seconds on a long history.

    Args:
        messages: The conversation, already grouped, with token counts.
        candidates: From :func:`droppable_records`, oldest first.
    """
    if len(candidates) < 2:
        return list(candidates)
    values: list[frozenset[str]] = []
    sizes: list[int] = []
    for _, group in candidates:
        members = messages[group["start_index"] : group["end_index"] + 1]
        values.append(frozenset(_distinctive_tokens("\n".join(_quotable_text(m) for m in members))))
        sizes.append(included_token_count(members))
    wanted = frozenset[str]().union(*values)
    scores = [0] * len(candidates)
    if wanted:
        ends = {int(group["end_index"]): at for at, (_, group) in enumerate(candidates)}
        quoted: set[str] = set()
        for index in range(len(messages) - 1, int(candidates[0][1]["start_index"]) - 1, -1):
            # Read before the record's own messages are: only what follows it counts.
            if (at := ends.get(index)) is not None:
                scores[at] = len(values[at] & quoted)
            message = messages[index]
            if message.additional_properties.get(EXCLUDED_KEY, False):
                continue
            quoted.update(wanted.intersection(_tokens(_quotable_text(message), fold_case=False)))
    half, older, running = sum(sizes) / 2, 1, sizes[0]
    for size in sizes[1:]:
        if running + size > half:
            break
        running += size
        older += 1
    order = sorted(range(older), key=lambda at: (scores[at], at))
    order += sorted(range(older, len(candidates)), key=lambda at: (scores[at], at))
    return [candidates[at] for at in order]


def _exclude_record(messages: list[Message], group: dict[str, Any]) -> None:
    """Exclude a replaced record only in the list that also receives its replacement."""
    for index in range(group["start_index"], group["end_index"] + 1):
        # Carried-in objects outlive this list; keep them available for the next call's replay.
        message = replay_copy(messages[index])
        message.additional_properties = dict(message.additional_properties)
        messages[index] = message
        # Released before the exclusion, as ``_drop_before`` releases a hold: the promise the
        # mark made passes to the replacement, and "preserved" and "included" keep meaning one
        # thing on a conversation read back.
        set_preserved(message, preserved=False)
        set_excluded(message, excluded=True, reason=CONSOLIDATE_EXCLUDE_REASON)


def identify_record(message: Message) -> Message:
    """Give a written record a durable id derived from what it stands for and what it says.

    Without one the framework gives it a positional ``msg_<n>`` id on grouping, which
    :func:`~._shed.durable_message_id` rejects and which changes from pass to pass, so nothing
    could key or match the record. The id is a digest of the record's source link (its lineage,
    or the identity of the record it reshapes) and its text, so a pass that derives the same
    record again, or a background worker that writes the same answer, gives it the same id.
    An id already set is kept. A record with no source link keeps none: its text alone does not
    tell two records apart, so the framework's numbering stays in place for it.
    """
    if message.message_id:
        return message
    properties = message.additional_properties
    anchor = properties.get(LINEAGE_KEY) or properties.get(STANDS_IN_KEY)
    if not anchor:
        return message
    digest = hashlib.sha256(f"{anchor}\n{message.text}".encode()).hexdigest()
    message.message_id = f"{RECORD_ID_PREFIX}{digest[:RECORD_ID_DIGEST_CHARS]}"
    return message


def _record_message(text: str, *, stands_in_for: str | None = None) -> Message:
    """Build a written record, carrying the identity of the one record it reshapes if any."""
    properties: dict[str, Any] = {WRITTEN_RECORD_KEY: True}
    if stands_in_for:
        properties[STANDS_IN_KEY] = stands_in_for
    message = Message(
        role="assistant",
        contents=[f"{WRITTEN_RECORD_PREFIX}\n{text}"],
        additional_properties=properties,
    )
    return identify_record(message) if stands_in_for else message


def reshape_replacements(
    messages: list[Message], groups: list[dict[str, Any]]
) -> list[tuple[dict[str, Any], Message]]:
    """Build the lossless replacements and source identities for eligible record groups."""
    recall_results = _recall_results(messages)
    plans: list[tuple[dict[str, Any], Message]] = []
    for group, payload in zip(groups, reshape_payloads(messages, groups), strict=True):
        members = messages[group["start_index"] : group["end_index"] + 1]
        identity = next(
            (
                found
                for message in reversed(members)
                if (found := _record_identity(message, recall_results))
            ),
            "",
        )
        plans.append((group, _record_message(payload, stands_in_for=identity or None)))
    return plans


def _claimed_elsewhere(
    messages: Sequence[Message], *, own_holds: frozenset[str] = _OWN_HOLDS
) -> bool:
    """Return whether something other than this strategy's own hold protects any of ``messages``.

    The hold this strategy puts on an uncovered group is the one preservation that must *not*
    take the group out of the running: it is there so the fallback cannot shorten the group
    while another record is asked for, and the record that then quotes the group's values has
    to be able to release it and drop it. The hold put on an unrecorded group before a
    post-record fallback, :data:`PRESERVE_REASON_UNRECORDED`, is the same kind of hold and is
    released the same way. Every other reason -- a record's own mark, or one another strategy
    left -- means the group is not this strategy's to decide about.

    Args:
        messages: One group's span.

    Returns:
        True when a host excluded a member or a hold outside the permitted holds protects it.
    """
    return any(
        is_host_excluded(message)
        or (
            is_preserved(message)
            and message.additional_properties.get(PRESERVE_REASON_KEY) not in own_holds
        )
        for message in messages
    )


def _hold_unrecorded(messages: list[Message]) -> int:
    """Hold every tool group no record covers out of the fallback's reach, and count the holds.

    Run immediately before the fallback that follows a record, on every pass that reaches it.
    Any tool group still in the prompt then is one no record covers: a covered group was
    excluded by ``_drop_before``, and a record is a record. The coverage check has already held
    the uncovered groups it weighed, under :data:`PRESERVE_REASON_UNCOVERED`; what it never
    weighs is every group after the newest record and the head, and those are what this marks.
    The fallback may then remove only what is not a tool group -- assistant narration, in the
    default -- and either that frees enough or the prompt stays over the ceiling. A shortened
    tool group is the one outcome ruled out, because it is the one nobody sees.

    A message something already protects is left under its mark: a layer-one or layer-two hold
    keeps the reason that says which layer holds it, and a record or another strategy's claim
    is not this strategy's to relabel. The group's other members are held all the same, since
    the fallback shortens result by result and one protected call would not cover its result.
    A group the fallback has already shed whole is skipped, since it is not in the prompt to
    protect.

    Args:
        messages: The conversation, whose messages are annotated in place.

    Returns:
        How many tool groups carry this hold after the call, whether put on now or on an
        earlier pass. Zero means the rule held nothing back this time.
    """
    held = 0
    recalls = _recall_results(messages)
    for group in group_messages(messages):
        if group.get("kind") != "tool_call" or _is_recall_group(
            messages, group, recall_results=recalls
        ):
            continue
        members = messages[group["start_index"] : group["end_index"] + 1]
        if all(message.additional_properties.get(EXCLUDED_KEY, False) for message in members):
            continue
        for message in members:
            if not is_preserved(message):
                set_preserved(message, preserved=True, reason=PRESERVE_REASON_UNRECORDED)
        held += any(
            message.additional_properties.get(PRESERVE_REASON_KEY) == PRESERVE_REASON_UNRECORDED
            for message in members
        )
    return held


@dataclass(slots=True)
class _Reforce:
    """One outstanding ask for another record, and what it is being judged against.

    ``targets`` are the uncovered groups the ask was made for, so the next record can be read
    for progress as "did any of these come back covered". ``records`` is how many records the
    conversation held when the ask was made, so that record's arrival can be told from its
    absence without trusting a message id. ``passes`` counts the passes since without one,
    against :data:`_REFORCE_ARRIVAL_PASSES`. ``taken`` says the middleware has consumed the ask,
    so a second call exit before the next pass -- a probe answered from a restored snapshot, for
    one -- cannot pin a second call for the same ask.
    """

    targets: frozenset[str]
    records: int
    passes: int = 0
    taken: bool = False
    budget_deferred: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Return the outstanding ask as JSON-safe values."""
        return {
            "targets": sorted(self.targets),
            "records": self.records,
            "passes": self.passes,
            "taken": self.taken,
            "budget_deferred": self.budget_deferred,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> _Reforce:
        """Restore an ask serialized by :meth:`to_dict`."""
        return cls(
            frozenset(data["targets"]),
            data["records"],
            data["passes"],
            data["taken"],
            data.get("budget_deferred", False),
        )


@dataclass(frozen=True, slots=True)
class _CoveredGroups:
    """Positions of excluded groups and partial tables in a prefix ending at a record."""

    length: int
    digest: str
    positions: tuple[int, ...]
    tables: tuple[tuple[int, str, tuple[int, ...]], ...] = ()

    def __post_init__(self) -> None:
        if not (self.positions or self.tables) or any(
            type(i) is not int or not 0 <= i < self.length - 1 for i in self.targets()
        ):
            raise ValueError("Invalid covered group position.")

    def targets(self) -> Iterable[int]:
        yield from self.positions
        for position, _, _ in self.tables:
            yield position

    def to_list(self) -> list[Any]:
        data: list[Any] = [self.length, self.digest, list(self.positions)]
        if self.tables:
            data.append([[i, digest, list(lines)] for i, digest, lines in self.tables])
        return data

    @classmethod
    def from_list(cls, data: list[Any]) -> _CoveredGroups:
        return cls(
            data[0],
            data[1],
            tuple(data[2]),
            tuple((i, digest, tuple(lines)) for i, digest, lines in data[3])
            if len(data) > 3
            else (),
        )


@dataclass
class CoverageSources:
    """Share the call's original content digests across coverage decisions and their replay."""

    handed: Handed | None
    origins: dict[tuple[str | None, str], str | None]
    forms: dict[int, str | None] | None = None
    edits: dict[int, Message] = field(default_factory=dict[int, Message])
    legacy_cites: dict[str, dict[str, str]] = field(default_factory=dict[str, dict[str, str]])
    citations_changed: bool = False
    pending_upgrades: set[str] = field(default_factory=set[str])
    retry_after_trim: bool = False
    released: bool = False

    def release(self) -> None:
        """Drop the pass's list once it ends, though a context copied during it lives on."""
        self.released = True
        self.handed = None
        self.origins = {}
        self.forms = None
        self.edits = {}
        self.legacy_cites = {}
        self.pending_upgrades = set()

    def editing(self, message: Message) -> None:
        if self.handed is not None:
            self.handed.editing(message)
        self.note(message)

    def note(self, message: Message) -> None:
        """Keep the original form across in-place edits, including on a later copied list."""
        key = id(message.contents)
        if key not in self.edits:
            self.edits[key] = message
            if self.handed is None:
                if self.forms is None:
                    self.forms = {}
                self.forms[key] = self.digest(message)

    def remember(self, messages: list[Message]) -> None:
        # A later call can see both old stand-ins and new edits in the same prefix.
        if self.origins:
            present = {message.message_id for message in messages}
            for key in list(self.origins):
                if key[0] not in present:
                    del self.origins[key]
        for message in self.edits.values():
            before = self.digest(message)
            after = content_digest(message.contents)
            if after and before and after != before:
                key = (message.message_id, after)
                # Reused ids can give two different results the same notice.
                if self.origins.setdefault(key, before) != before:
                    self.origins[key] = None

    def digest(self, message: Message) -> str | None:
        if self.forms is None:
            self.forms = (
                {id(m.contents): self.handed.form(i) for i, m in enumerate(self.handed.stood)}
                if self.handed is not None
                else {}
            )
        key = id(message.contents)
        digest = self.forms[key] if key in self.forms else handed_contents_digest(message.contents)
        return self.origins.get((message.message_id, digest), digest) if digest else None


pass_coverage: ContextVar[CoverageSources | None] = ContextVar("pass_coverage", default=None)


def active_coverage() -> CoverageSources | None:
    """The running pass's coverage sources; a context copied during an ended pass has none."""
    sources = pass_coverage.get()
    return None if sources is None or sources.released else sources


def _source_rows(messages: list[Message]) -> Counter[tuple[str, str]]:
    return Counter(
        row
        for message in messages
        for content in message.contents
        if content.type == "function_result"
        and isinstance(content.result, str)
        and RECORD_MARKER not in content.result
        for row in _table_rows(content.result).values()
    )


def _exclude_covered(members: list[Message]) -> bool:
    changed = False
    for message in members:
        # Only our own holds can reach here. They must leave with the group.
        if is_preserved(message):
            set_preserved(message, preserved=False)
        changed |= set_excluded(message, excluded=True, reason=RECORD_ANCHOR_EXCLUDE_REASON)
    return changed


def _coverage_groups(messages: list[Message], spans: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        group
        for group in spans
        if group["kind"] == "tool_call" or _is_written_record(messages[int(group["start_index"])])
    ]


def _coverage_prefixes(
    messages: list[Message],
    groups: list[dict[str, Any]],
    lengths: set[int],
    recalls: dict[int, str],
    sources: CoverageSources,
    *,
    legacy: bool = False,
) -> dict[int, str]:
    # Records can jointly cover a group. Bind the entire ordered prefix once, including
    # occurrence boundaries, rather than copying all the evidence onto each exclusion.
    prefix = hashlib.sha256()
    carried: dict[str, str] = {}
    found: dict[int, str] = {}
    for length, group in enumerate(islice(groups, max(lengths)), 1):
        members = messages[group["start_index"] : group["end_index"] + 1]
        parts: list[tuple[Any, ...]] = []
        for message in members:
            digest = sources.digest(message)
            if digest is None:
                return found
            props = message.additional_properties
            # A later reshape can already have replaced the very record this batch saw.
            replaced = (
                props.get(EXCLUDED_KEY)
                and props.get(EXCLUDE_REASON_KEY)
                in (
                    CONSOLIDATE_EXCLUDE_REASON,
                    RECORD_DROP_EXCLUDE_REASON,
                )
                and (
                    _is_written_record(message)
                    or any(
                        c.type == "function_result" and RECORD_MARKER in str(c.result)
                        for c in message.contents
                    )
                )
            )
            lineage = props.get(LINEAGE_KEY)
            cites = props.get(RECORD_CITES_KEY)
            if legacy and isinstance(lineage, str) and cites:
                if not isinstance(cites, list) or not all(
                    isinstance(key, str) for key in cast(list[object], cites)
                ):
                    return found
                cites = cast(list[str], cites)
                if lineage in sources.legacy_cites:
                    aliases = sources.legacy_cites[lineage]
                    carried.update(aliases)
                    cites = [aliases.get(key, key) for key in cites]
                elif carried and _is_written_record(message) and cites == sorted(set(cites)):
                    # A merge sorts its union after translating each source's marks.
                    cites = sorted({carried.get(key, key) for key in cites})
            parts.append(
                (
                    message.role,
                    message.message_id if durable_message_id(message.message_id) else None,
                    digest,
                    bool(_record_identity(message, recalls) or replaced),
                    cites,
                    lineage,
                )
            )
        try:
            prefix.update(canonical_json(parts).encode())
        except (TypeError, ValueError, RecursionError):
            # Non-portable record metadata cannot authorize a persisted exclusion.
            return found
        if length in lengths:
            found[length] = prefix.hexdigest()
    return found


@dataclass(frozen=True, slots=True)
class RecordDecisions:
    """What the record strategy has decided so far, taken as a value so it can be put back.

    The strategy carries its decisions across calls on the instance, not in the conversation:
    which groups it found uncovered, which of those it has stopped asking for and preserves, and
    the ask for another record that is still outstanding. A harness that re-enters a
    conversation from a snapshot -- a probe asked several times from one state, a turn re-sent
    after a disconnect -- restores the conversation and must restore these with it, or the
    decision the first re-entry advanced governs every later one and the re-entries are not
    repeats of each other. ``reforce`` is copied, so a restored ask starts with the passes it
    had and not the passes a discarded re-entry added.

    Pending target values and completed judgments also travel with the snapshot, so shedding
    and replay do not change the basis of value-free backoff.
    """

    uncovered: frozenset[str]
    settled: frozenset[str]
    preserved: frozenset[str]
    reforce: _Reforce | None
    value_targets: frozenset[str] | None = None
    value_target_anchor: str = ""
    value_target_groups: int = 0
    value_judgments: tuple[tuple[str, bool | Literal["no_candidates", "no_values"]], ...] = ()

    value_sources: tuple[tuple[str, frozenset[str]], ...] = ()
    coverage_aliases: tuple[tuple[str, str], ...] = ()
    covered: tuple[_CoveredGroups, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Return independent JSON-safe decisions, including any outstanding ask."""
        return {
            **(
                {"source_coverage": True}
                if any(
                    re.fullmatch(r"[a-f0-9]{64}(?:\.[0-9]+)?", key)
                    for keys in (
                        self.uncovered,
                        self.settled,
                        self.preserved,
                        self.reforce.targets if self.reforce else (),
                    )
                    for key in keys
                )
                else {}
            ),
            **({"coverage_aliases": dict(self.coverage_aliases)} if self.coverage_aliases else {}),
            **({"covered": [batch.to_list() for batch in self.covered]} if self.covered else {}),
            "uncovered": sorted(self.uncovered),
            "settled": sorted(self.settled),
            "preserved": sorted(self.preserved),
            "reforce": None if self.reforce is None else self.reforce.to_dict(),
            "value_targets": None if self.value_targets is None else sorted(self.value_targets),
            "value_target_anchor": self.value_target_anchor,
            "value_target_groups": self.value_target_groups,
            "value_judgments": dict(self.value_judgments),
            **(
                {"value_sources": {k: sorted(v) for k, v in self.value_sources}}
                if self.value_sources
                else {}
            ),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RecordDecisions:
        """Restore decisions serialized by :meth:`to_dict`."""
        return cls(
            frozenset(data["uncovered"]),
            frozenset(data["settled"]),
            frozenset(data["preserved"]),
            None if data["reforce"] is None else _Reforce.from_dict(data["reforce"]),
            None if data.get("value_targets") is None else frozenset(data["value_targets"]),
            data.get("value_target_anchor", ""),
            data.get("value_target_groups", 0),
            tuple(sorted(data.get("value_judgments", {}).items())),
            tuple(sorted((k, frozenset(v)) for k, v in data.get("value_sources", {}).items())),
            tuple(sorted(data.get("coverage_aliases", {}).items())),
            tuple(_CoveredGroups.from_list(batch) for batch in data.get("covered", ())),
        )


def _droppable_groups_after(
    messages: list[Message], record_index: int | None, refetchable: Collection[str] = ()
) -> int:
    """Count included tool groups after the newest record that still need recording."""
    return _pending_group_counts(messages, record_index, refetchable)[0]


def _pending_group_counts(
    messages: list[Message], record_index: int | None, refetchable: Collection[str]
) -> tuple[int, int]:
    """Count recordable and refetchable groups separately for the recall triggers."""
    if (
        not refetchable
        and (counts := _counts_for(messages)) is not None
        and counts.anchor == record_index
    ):
        return counts.pending, 0
    skipped = 0
    boundary = -1 if record_index is None else record_index
    count = 0
    recalls = _recall_results(messages)
    for group in group_messages(messages):
        if group.get("kind") != "tool_call" or group["start_index"] <= boundary:
            continue
        # A record is not work that needs recording. Counting one would make every record
        # bring the next one closer, and a bound of one would force a record on every call.
        if _is_recall_group(messages, group, recall_results=recalls):
            continue
        members = messages[group["start_index"] : group["end_index"] + 1]
        if all(message.additional_properties.get(EXCLUDED_KEY, False) for message in members):
            continue
        if refetchable_group(members, refetchable):
            skipped += 1
        else:
            count += 1
    return count, skipped


def _releasable_tokens(
    messages: list[Message],
    record_index: int | None,
    *,
    keep_head_groups: int = 0,
    refetchable: Collection[str] = (),
) -> int:
    """Count the included tokens a record covering every pending tool group would release.

    The groups are the non-recall tool-call groups after the newest record that
    :meth:`ToolResultAnchoredSummarizationCompactionStrategy._record_candidates` would offer to
    the next record, by the same rules: a group in the first ``keep_head_groups`` positions, one
    whose call and result would not leave together (:func:`~._preserve.removable_spans`), and one
    something other than this strategy's own hold protects are left out, since no record lets
    ``_drop_before`` remove them.

    Args:
        messages: The conversation, grouped and token-annotated.
        record_index: Index of the newest record, or None when there is none.

    Keyword Args:
        keep_head_groups: The record strategy's protected head, in groups.

    Returns:
        The included tokens of those groups.
    """
    boundary = -1 if record_index is None else record_index
    total = 0
    recalls = _recall_results(messages)
    groups = group_messages(messages)
    removable = removable_spans(messages, groups)
    counted = [
        group
        for group in groups
        if not stands_in(messages[group["start_index"] : group["end_index"] + 1])
    ]
    head = {(group["start_index"], group["end_index"]) for group in counted[:keep_head_groups]}
    for group in groups:
        span = (group["start_index"], group["end_index"])
        if group.get("kind") != "tool_call" or group["start_index"] <= boundary:
            continue
        if span in head or span not in removable:
            continue
        if _is_recall_group(messages, group, recall_results=recalls):
            continue
        members = messages[group["start_index"] : group["end_index"] + 1]
        if refetchable_group(members, refetchable) or _claimed_elsewhere(members):
            continue
        total += included_token_count(members)
    return total


def _recall_triggered(
    messages: list[Message],
    record_index: int | None,
    *,
    trigger_tokens: int,
    min_groups_before_repeat: int = 4,
    max_groups_before_record: int | None = None,
    repeat_records: bool = True,
    refetchable: Collection[str] = (),
) -> bool:
    pending, skipped = _pending_group_counts(messages, record_index, refetchable)
    if skipped and not pending:
        return False
    if max_groups_before_record is not None and pending >= max_groups_before_record:
        return True
    if record_index is not None and (not repeat_records or pending < min_groups_before_repeat):
        return False
    counts = _counts_for(messages)
    tokens = counts.tokens if counts is not None else included_token_count(messages)
    return tokens > trigger_tokens


class RecallGate:
    """One-shot permission for the recall tool.

    The tool cannot be hidden from the model. It has to be registered with the agent for the
    function-invocation layer to execute it, and that layer wraps the middleware layer, so a
    tool supplied per call reaches the model but never the executor: measured, the model's
    call simply went unanswered. A registered tool is advertised on every request, and this
    one was called uninvited on the unpinned follow-up call in every run.

    Permission is therefore separated from visibility. The middleware arms the gate
    immediately before the request it forces, and the tool records only while armed. An
    uninvited call still runs and still answers honestly; it just produces no record.
    """

    def __init__(self) -> None:
        """Start disarmed, so nothing is recorded until something asks for it."""
        self._armed = False

    def session_state(self) -> dict[str, Any]:
        """Return JSON-safe behavioral state for session persistence."""
        return {"armed": self._armed}

    def restore_session_state(self, data: dict[str, Any]) -> None:
        """Replace behavioral state with a snapshot from :meth:`session_state`."""
        self._armed = data["armed"]

    def arm(self) -> None:
        """Permit the next call to record."""
        self._armed = True

    def disarm(self) -> None:
        """Withdraw a permission no forced call used."""
        self._armed = False

    def take(self) -> bool:
        """Consume the permission.

        Returns:
            True if this call may record. One-shot: a single arming cannot licence a second
            record, which would drop results the first had already replaced.
        """
        armed, self._armed = self._armed, False
        return armed


def make_recall_tool(
    gate: RecallGate | None = None,
    *,
    target_tokens: int | None = DEFAULT_RECORD_TARGET_TOKENS,
) -> Callable[[str], str]:
    """Build the tool :class:`ToolResultAnchoredSummarizationCompactionStrategy` anchors on.

    It echoes what it is given straight back. That is the whole point: the value of the call
    is not what the tool computes but that the model's own recollection ends up in the
    transcript as a tool result, which the provider issued and which survives strategies that
    shed assistant prose.

    The description, ``values`` guidance and stated target steer the record. Blank values
    consume any gate permission but produce no record marker.

    Args:
        gate: Permission to record. Without one the tool always records, which is only right
            for a caller driving it deliberately.

    Keyword Args:
        target_tokens: Length to aim the record at, stated in the description. ``None`` states
            none. This is the only bound that makes the model *plan* to fit: the middleware's
            cap merely truncates, and truncating a tool call destroys the arguments JSON
            rather than shortening the record it carries.

    Returns:
        A callable named :data:`RECALL_TOOL_NAME`.

    Raises:
        ValueError: If ``target_tokens`` is not positive or ``None``.
    """
    if target_tokens is not None and target_tokens <= 0:
        raise ValueError("target_tokens must be positive or None.")

    def tool(values: str) -> str:
        if gate is not None and not gate.take():
            return (
                "Compaction has not asked for a record, so nothing was recorded and no results "
                "have been removed. Keep your own notes in working memory."
            )
        if not values.strip():
            return "No values supplied: nothing was recorded, and no results have been removed."
        return f"{RECORD_MARKER} {RECORD_PREAMBLE}\n{values}"

    tool.__name__ = RECALL_TOOL_NAME
    sections = [RECALL_DESCRIPTION]
    if target_tokens is not None:
        # Exact values cannot be shortened like prose to meet the token target.
        sections.append(
            f"Aim for about {target_tokens:,} tokens in total, spent on what cannot be "
            "reconstructed rather than on the summaries."
        )
    sections.append(f"Args:\n    values: {RECALL_VALUES_DESCRIPTION}")
    # The whole docstring becomes the tool description: the framework builds the parameter
    # schema from the annotations and does not lift the Args section into it, so the guidance
    # for ``values`` only reaches the model as part of this text.
    tool.__doc__ = "\n\n".join(sections)
    return tool


class ToolResultAnchoredSummarizationCompactionStrategy:
    """Ask the agent to record the facts in a tool call, then drop what is behind it.

    Args:
        max_input_tokens: Ceiling the included prompt must stay under.
        tokenizer: Token counter, shared with whatever measures the result.

    Keyword Args:
        keep_head_groups: Groups at the start never touched, carrying the task and its
            requirements. Dropping these is what makes other strategies lose the labelling
            that gives surviving values their meaning.
        keep_tail_groups: Recent groups the fallback keeps verbatim. Read only by the default
            fallback built below; pass a ``fallback`` of your own and it is that strategy's
            business instead.
        trigger_fraction: Fraction of the ceiling at which the record is first requested.
            Below it nothing happens: a record that is not needed costs an agent turn and
            buys nothing. See :data:`DEFAULT_TRIGGER_FRACTION` for where the default sits.
        fallback_fraction: Fraction of the ceiling at which waiting stops and the conversation
            is compacted without a record. Must be greater than ``trigger_fraction``, and by
            enough for a record asked for at the trigger to arrive before this is crossed --
            it arrives one call late by construction. See :data:`DEFAULT_FALLBACK_FRACTION`.
        coverage_share: Share of a group's distinctive values the record must quote verbatim
            before that group may be deleted. Exposed because the right value depends on how
            many values a workload's results carry, which this module cannot know; see
            :data:`DEFAULT_COVERAGE_SHARE` for where the default sits and why. Zero means any
            group holding a distinctive value at all counts as covered, which restores the
            behaviour this check replaced and is there so the two can be run side by side.
        result_token_cache_bytes: Estimated local retention budget. Zero disables local retention.
        result_token_store: Optional trusted batched store shared across processes.
        record_target_tokens: Expected record size, matching make_recall_tool(target_tokens=...).
            Larger results can release exactly quoted table rows while retaining the remainder.
            Also used to estimate whether whole-group value coverage can fit. None disables
            partial removal and the target-based diagnostic.
        rewrite_result_text: Host hook for shortening metadata-bearing or mixed result items,
            with the contract of :class:`~._anchored.AnchoredCompactionStrategy`. Used for
            recorded-row removal and passed to the default fallback. A supplied fallback
            keeps its own hook configuration.
        fallback: What runs when no record arrives in time, or one does not free enough. It
            must be an :class:`~._anchored.AnchoredCompactionStrategy`, or a subclass: those
            honour :mod:`._preserve`, which is what keeps the record and the groups it did not
            cover out of the fallback's reach. ``None`` builds one from the arguments above.
    """

    def __init__(
        self,
        *,
        max_input_tokens: int,
        tokenizer: TokenizerProtocol,
        keep_head_groups: int = 3,
        keep_tail_groups: int = 4,
        trigger_fraction: float = DEFAULT_TRIGGER_FRACTION,
        fallback_fraction: float = DEFAULT_FALLBACK_FRACTION,
        coverage_share: float = DEFAULT_COVERAGE_SHARE,
        result_token_cache_bytes: int = DEFAULT_RESULT_TOKEN_CACHE_BYTES,
        result_token_store: ResultTokenStore | None = None,
        record_target_tokens: int | None = DEFAULT_RECORD_TARGET_TOKENS,
        fallback: AnchoredCompactionStrategy | None = None,
        rewrite_result_text: ResultTextRewriter | None = None,
    ) -> None:
        """Validate and store the configuration.

        Raises:
            ValueError: If a bound is out of range, or the two thresholds are the wrong way
                around -- a fallback at or below the trigger would fire before the model had
                any chance to answer, and the recording step would never happen at all.
            TypeError: If ``fallback`` is not an anchored strategy, which would ignore the
                preserved marks and could trim the record.
        """
        if max_input_tokens <= 0:
            raise ValueError("max_input_tokens must be positive.")
        if not 0.0 < trigger_fraction <= 1.0:
            raise ValueError("trigger_fraction must be in (0.0, 1.0].")
        if not 0.0 < fallback_fraction <= 1.0:
            raise ValueError("fallback_fraction must be in (0.0, 1.0].")
        if fallback_fraction <= trigger_fraction:
            raise ValueError("fallback_fraction must be greater than trigger_fraction.")
        if keep_head_groups < 0 or keep_tail_groups < 0:
            raise ValueError("keep_head_groups and keep_tail_groups must be >= 0.")
        # Zero is admissible and 1.0 is admissible; a share above 1.0 is not, because no record
        # can quote more of a group's values than the group contains, so the strategy would
        # silently never delete anything and would read as a model that never complied.
        if not 0.0 <= coverage_share <= 1.0:
            raise ValueError("coverage_share must be in [0.0, 1.0].")
        self.max_input_tokens = max_input_tokens
        self.tokenizer = tokenizer
        self.refetchable_tools: frozenset[str] = frozenset()
        self._result_tokens = _ResultTokenCache(result_token_cache_bytes, result_token_store)
        self.keep_head_groups = keep_head_groups
        self.keep_tail_groups = keep_tail_groups
        self.trigger_fraction = trigger_fraction
        self.fallback_fraction = fallback_fraction
        self.coverage_share = coverage_share
        self.rewrite_result_text = rewrite_result_text
        if record_target_tokens is not None and record_target_tokens <= 0:
            raise ValueError("record_target_tokens must be positive or None.")
        self.record_target_tokens = record_target_tokens
        self._unreachable: set[str] = set()
        # Typing does not stop an untyped caller passing one of the framework's strategies.
        if fallback is not None and not isinstance(fallback, AnchoredCompactionStrategy):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise TypeError(
                "fallback must be an AnchoredCompactionStrategy: another strategy does not honour "
                "the preserved marks that protect the record and the groups it did not cover."
            )
        self.fallback = fallback or AnchoredCompactionStrategy(
            max_input_tokens=max_input_tokens,
            tokenizer=tokenizer,
            keep_head_groups=keep_head_groups,
            keep_tail_groups=keep_tail_groups,
            rewrite_result_text=rewrite_result_text,
        )
        self._records = 0
        self._records_in_conversation = 0
        self._fallbacks = 0
        self._fallbacks_after_record = 0
        self._fallbacks_held_after_record = 0
        # The group ids the most recent pass declined to drop, replaced rather than added to.
        # See :attr:`groups_kept_uncovered`.
        self._uncovered: set[str] = set()
        self._observed_value_records: set[str] = set()
        self._records_without_values = 0
        self._track_host_targets = False
        self._covered: tuple[_CoveredGroups, ...] = ()
        self._coverage_aliases: dict[str, str] = {}
        self._value_sources: dict[str, set[str]] = {}
        self._value_targets: set[str] | None = None
        self._value_target_anchor = ""
        self._value_target_groups = 0
        self._value_judgments: dict[str, bool | Literal["no_candidates", "no_values"]] = {}
        self._last_record_value_judgment: str | None = None
        self._unjudged_value_records: set[str] = set()
        # The ask for another record that is outstanding, if one is. See :meth:`take_reforce`.
        self._reforce: _Reforce | None = None
        self._recall_due: Callable[[list[Message], int | None], bool] | None = None
        self._value_capture_due: Callable[[list[Message], int | None], bool] | None = None
        self._recall_disabled: Callable[[], bool] = lambda: False
        self._recall_unanswered: Callable[[], bool] = lambda: False
        self._observe_model_record: Callable[[list[Message]], None] = lambda messages: None
        self._observe_record_values: Callable[[str, bool], None] | None = None
        # Group ids whose asking has ended -- uncovered still, after a record that covered none
        # of them or after an ask that produced no record -- and which are preserved for good
        # while they stay uncovered. Accumulated, because an ended chain must not restart.
        self._settled: set[str] = set()
        # The uncovered groups the most recent pass preserved for good, rebuilt every pass like
        # ``_uncovered``. See :attr:`groups_preserved_uncovered`.
        self._preserved: set[str] = set()

    def decision_state(self) -> RecordDecisions:
        """Return the decisions carried on this instance, as a value independent of it."""
        return RecordDecisions(
            coverage_aliases=tuple(sorted(self._coverage_aliases.items())),
            covered=self._covered,
            uncovered=frozenset(self._uncovered),
            settled=frozenset(self._settled),
            preserved=frozenset(self._preserved),
            reforce=None if self._reforce is None else replace(self._reforce),
            value_targets=None if self._value_targets is None else frozenset(self._value_targets),
            value_target_anchor=self._value_target_anchor,
            value_target_groups=self._value_target_groups,
            value_judgments=tuple(sorted(self._value_judgments.items())),
            value_sources=tuple(sorted((k, frozenset(v)) for k, v in self._value_sources.items())),
        )

    def restore_decisions(self, decisions: RecordDecisions) -> None:
        """Put back decisions taken with :meth:`decision_state`, discarding those made since."""
        self._coverage_aliases = dict(decisions.coverage_aliases)
        self._covered = decisions.covered
        self._uncovered = set(decisions.uncovered)
        self._settled = set(decisions.settled)
        self._preserved = set(decisions.preserved)
        self._reforce = None if decisions.reforce is None else replace(decisions.reforce)
        self._value_targets = (
            None if decisions.value_targets is None else set(decisions.value_targets)
        )
        self._value_target_anchor = decisions.value_target_anchor
        self._value_target_groups = decisions.value_target_groups
        self._value_judgments = dict(decisions.value_judgments)
        self._value_sources = {k: set(v) for k, v in decisions.value_sources}
        if self._track_host_targets and not self._value_sources and self._value_targets:
            # Older snapshots carry a union with no attributable sources.
            self._value_sources[""] = set(self._value_targets)

    @property
    def fallbacks_used(self) -> int:
        """Passes that gave up waiting for a record and truncated instead.

        Non-zero means no record ever arrived, and that row is measuring the fallback rather
        than this design. Reported rather than hidden: a strategy that quietly degrades into
        another one produces a number that belongs to neither.

        This path only. A record that did arrive and did not free enough is the same
        degradation reached by the other route, and is counted by
        :attr:`fallbacks_after_record` -- for a while it was counted nowhere, which is how a
        row measuring the fallback came to carry no flag at all.

        Counted on the decision rather than on its effect, which is where this differs from
        :attr:`fallbacks_after_record`. Reaching this line at all means the record never came
        and the strategy is no longer waiting for one, and that is true of the row whether or
        not the fallback then found anything to shed.
        """
        return self._fallbacks

    @property
    def fallbacks_after_record(self) -> int:
        """Passes that had a record, dropped what it covered, and fell back anyway.

        A different event from :attr:`fallbacks_used`, which counts the passes that gave up
        waiting for a record that never arrived. This counts the passes where one did arrive
        and did not free enough, so the fallback ran behind it and shortened whatever was
        still in the prompt -- which, under the coverage check, is exactly the groups
        the record failed to carry and this strategy had just declined to delete.

        Kept apart from ``fallbacks_used`` because the two ask for opposite responses: no
        record at all is a model that will not comply, while a record that did not free
        enough is a ceiling, a bound, or a record too partial to be worth its size. What the
        two mean for the *row* is the same, and is why this is reported at all: a non-zero
        value says part of what that row measured is the fallback strategy rather than this
        one. Shortening leaves no other trace in a row, so without this count it would read
        as this strategy's deletion.

        Counted per pass, like ``fallbacks_used`` and unlike :attr:`groups_kept_uncovered`:
        each pass shortens whatever is in the prompt at the time rather than taking a second
        look at material already accounted for, so two passes are two losses.

        **Effects, not attempts.** Only a fallback that reported having changed something is
        counted. A fallback with nothing left to shed returns False and touches nothing, and
        counting the call would let ``RECFALLBACK:5`` mean anything between five losses and
        none.

        **What it can take is narrower than that.** Every tool
        group no record covers is held before this fallback runs -- see
        :attr:`fallbacks_held_after_record` -- so on the default fallback a counted pass is one
        that shed assistant narration, not one that shortened a tool result.
        """
        return self._fallbacks_after_record

    @property
    def fallbacks_held_after_record(self) -> int:
        """Passes whose post-record fallback ran with tool groups held out of its reach.

        The rule behind it: once a record exists, the fallback may not shorten or shed a tool
        group no record covers -- whether it sits in front of the record, where the coverage
        check already holds it, or after it. With uncovered groups held in front of the record
        the prompt can stay near the ceiling, and a fallback firing repeatedly would otherwise
        shorten a group after the record until none of its values remained, with no flag.
        :data:`PRESERVE_REASON_UNRECORDED` is that hold.

        Counts attempts, where :attr:`fallbacks_after_record` counts effects, because the two
        answer different questions. This one says the fallback was needed and was held back;
        that one says it then found something it was still allowed to take. Zero here with
        records in the conversation is a row whose fallback never had to act. Non-zero beside
        ``DQ`` is the rule standing between the fallback and a quiet loss, which is its intended
        reading; non-zero without ``DQ`` is the narration the fallback may still shed having
        been enough.

        Counted per pass, like ``fallbacks_after_record``, and only on a pass where the rule
        actually held a group -- which, since the fallback keeps a tail, is nearly every pass
        that reaches it.
        """
        return self._fallbacks_held_after_record

    @property
    def records_found(self) -> int:
        """Recall tool results seen in the history. Zero means the model never complied.

        Saturates at one: it answers whether the model ever complied, not how often. How many
        records a conversation ended up carrying is :attr:`records_in_conversation`, and the
        two are different questions now that the middleware may ask more than once.
        """
        return self._records

    @property
    def records_in_conversation(self) -> int:
        """Records the conversation carries, at the most this strategy has seen it hold.

        A count rather than the flag :attr:`records_found` is, because records accumulate and
        nothing removes them. Every record observed is preserved -- neither shortened nor
        dropped, by this strategy or by the fallback behind it -- so each one raises a floor
        under the prompt that no later pass can lower, and a row whose unshrinkable part has
        grown can be told apart from a row whose compaction simply stopped working.

        **Read it against the number of times a record was asked for**, which is
        :attr:`ToolResultRecallMiddleware.forced_calls`, and not against one. With
        ``repeat_records`` on, several records is the middleware asking several times, which is
        the design working rather than a symptom; with it off there should be a single ask and
        a single record. What no setting explains is more records than asks: this read 2 for a
        single trigger event until the middleware stopped re-deciding on the exit of a call it
        had itself pinned, and while it did, a description of one record as "the cost of the
        design" described a number no run had ever produced.

        Not consolidated by this strategy. Merging two records rewrites the evidence rather
        than the bulk -- an older record is the sole surviving account of the groups behind
        *it* -- so a partial merge loses facts with nothing left to trace them to, and on the
        standalone strategy the count is the whole of the warning. The composition merges them
        as a last resort once the prompt is over the ceiling with both of its halves spent: see
        :meth:`~._composed.ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy.__call__`.
        A consolidated record is a record to this count -- the walk is
        :func:`active_record_groups` -- and the records it replaced are not; the maximum below
        then keeps the peak, so a composition reading ``RECORDS:3`` beside ``RECMERGE:1`` held
        three and merged them, rather than holding three at the end.

        A maximum over passes rather than a running total, for the reason
        :attr:`groups_kept_uncovered` is counted by group id: the same conversation is
        re-examined on every later compaction, so a per-pass tally would report one record as
        eighteen.
        """
        return self._records_in_conversation

    @property
    def groups_kept_uncovered(self) -> int:
        """Tool groups a record failed to carry, and which were therefore not dropped.

        Non-zero means the model wrote a partial record and this strategy declined to delete
        what that record does not account for. The row then costs more than a complete record
        would have cost and loses nothing, which is the trade the check makes deliberately;
        :meth:`_drop_before` says why the alternative was silent loss.

        **The state as it now stands, not a history of it.** The set is rebuilt by every pass
        that reads a record rather than added to, because the question this answers is how much
        of the conversation is sitting in the prompt uncovered *at the end* -- which is what the
        row's cost is made of. Accumulating instead reported groups a later record went on to
        cover and this strategy then deleted, so a run that recovered completely could still
        finish carrying ``UNCOVERED:4``: a flag saying "this row kept four groups it should not
        have needed to" against a row that kept none.

        A set of group ids rather than a tally, for the reason
        :attr:`ToolResultRecallMiddleware.records_volunteered` had to be fixed: the same group
        is re-examined on every later compaction, and counting each look would report one
        uncovered group as eighteen.

        Every group counted here is held out of the fallback's reach for as long as it is
        counted, so beside ``RECFALLBACK`` it does not mean the fallback may have shortened
        these groups. Which of the two layers is holding a group is
        :attr:`groups_preserved_uncovered`.
        """
        return len(self._uncovered)

    @property
    def groups_held_unreachable_coverage(self) -> int:
        """Groups held on the last record pass whose estimated value coverage exceeds the target.

        The estimate sums standalone token counts for the cheapest required distinct values.
        It excludes labels, formatting and other groups, and is not a tokenizer-independent proof.
        """
        return len(self._unreachable)

    @property
    def groups_preserved_uncovered(self) -> int:
        """Uncovered tool groups preserved for good, as the conversation now stands: layer two.

        Non-zero says asking for another record stopped helping -- the record it brought
        covered none of these, or no record came -- and these groups are now held out of the
        fallback's reach for the rest of the run, counted against the ceiling in full. Read it
        beside ``UNCOVERED`` and ``REFORCED``: ``REFORCED`` without this is the re-force fixing
        the shortfall; ``REFORCED`` with this equal to ``UNCOVERED`` is the re-force failing
        and the preservation standing in; neither flag is a record that covered what it was
        asked to. An ``UNCOVERED`` count larger than this is the difference still waiting on an
        ask, which the run ended before it was answered.

        The state as it now stands rather than a history of it, for the reason
        :attr:`groups_kept_uncovered` is: a settled group a later record quotes is released and
        dropped, and a count that kept reporting it would say the row was carrying a floor it
        no longer carries.
        """
        return len(self._preserved)

    @property
    def records_without_values(self) -> int:
        """Distinct observed records quoting no distinctive value from eligible targets."""
        return self._records_without_values

    def _target_sources(
        self, messages: list[Message], spans: list[dict[str, Any]]
    ) -> dict[int, str | None]:
        return {
            member: self._coverage_aliases.get(source, source) if source is not None else None
            for member, source in host_occurrence_keys(messages, spans).items()
        }

    def _coverage_keys(
        self, messages: list[Message], spans: list[dict[str, Any]]
    ) -> dict[int, str]:
        sources = self._target_sources(messages, spans) if self._track_host_targets else {}
        return {
            group["start_index"]: sources.get(id(messages[int(group["start_index"])]))
            or str(group["group_id"])
            for group in spans
        }

    def recall_feedback(self, messages: list[Message]) -> str:
        """Name the uncovered results the outstanding re-ask targets."""
        targets = self._reforce.targets if self._reforce is not None else self._uncovered
        spans = group_messages(messages)
        keys = self._coverage_keys(messages, spans)
        results = (
            {"tool": content.name, "call_id": content.call_id, "message_id": message.message_id}
            for group in spans
            if keys[group["start_index"]] in targets
            for message in messages[group["start_index"] : group["end_index"] + 1]
            for content in message.contents
            if content.type == "function_call"
        )
        return _target_feedback(results)

    def take_reforce(self) -> bool:
        """Consume the outstanding ask for another record, if there is one.

        Layer one's channel between the two halves, and the mirror of :meth:`RecallGate.take`
        on the other side of the middleware. The strategy decides that a record is wanted, on
        the pass that found groups its standing record does not cover; the middleware, which
        holds no reference to the strategy and cannot read coverage, asks this on the exit of
        every call it did not pin -- see :meth:`ToolResultRecallMiddleware._record_due` -- and
        pins the next call when the answer is yes. One-shot for the reason the gate is: a call
        exit that finds the ask already taken must not pin a second call for it, and a probe
        answered from a restored snapshot is exactly such an exit.

        Returns:
            True once per ask, on the first call after the pass that made it.
        """
        request = self._reforce
        if request is None or request.taken:
            return False
        request.taken = True
        request.budget_deferred = False
        return True

    def _defer_reforce(self, retry_taken: bool) -> None:
        """Preserve the coverage targets until there is room to send their ask."""
        request = self._reforce
        if request is not None and (not request.taken or retry_taken):
            request.budget_deferred = True
            request.taken = False
            request.passes = 0

    def bind_recall(self, middleware: ToolResultRecallMiddleware) -> None:
        """Bind value observation and, when enabled, this conversation's re-force hooks."""
        self._value_capture_due = lambda messages, budget: middleware.record_due(
            messages, max_input_tokens=budget
        )
        self._recall_due = self._value_capture_due if middleware.reforce is not None else None
        self._recall_disabled = lambda: middleware.recall_disabled
        self._recall_unanswered = lambda: middleware.recall_unanswered
        self._observe_model_record = middleware._observe_model_record  # pyright: ignore[reportPrivateUsage]
        self._observe_record_values = middleware._observe_record_values  # pyright: ignore[reportPrivateUsage]
        middleware.reforce_feedback = (
            self.recall_feedback if middleware.reforce is not None else None
        )
        middleware._defer_reforce = self._defer_reforce if middleware.reforce is not None else None  # pyright: ignore[reportPrivateUsage]
        middleware._capture_value_targets = self._capture_value_targets  # pyright: ignore[reportPrivateUsage]
        middleware.refetchable_tools = self.refetchable_tools
        middleware.record_head_groups = self.keep_head_groups

    def record_pending(
        self, messages: list[Message], *, max_input_tokens: int | None = None
    ) -> bool:
        """Read the wired middleware's trigger or an outstanding re-force ask without consuming it.

        Messages must be grouped and token-annotated. Without middleware wiring, use the
        default recall cadence and this strategy's size trigger.
        """
        if self._recall_disabled():
            return False
        if self._reforce is not None:
            return True
        record_index = find_record_index(messages)
        if _droppable_groups_after(messages, record_index, self.refetchable_tools) == 0:
            return False
        if self._recall_due is not None:
            return self._recall_due(messages, max_input_tokens)
        return _recall_triggered(
            messages,
            record_index,
            refetchable=self.refetchable_tools,
            trigger_tokens=int(
                (self.max_input_tokens if max_input_tokens is None else max_input_tokens)
                * self.trigger_fraction
            ),
        )

    async def __call__(self, messages: list[Message]) -> bool:
        """Request a record, or drop what an existing record covers.

        The size and the line this pass is judged by are read off the conversation in front of
        it, which is what a row does. :meth:`compact_against` is the same pass with that pair
        supplied by the caller, and is how
        :class:`~._composed.ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy` gives
        every half of one pass the same reading.

        Returns:
            True if the outgoing messages changed.
        """
        if not messages:
            return False
        normalized = await off_loop(_annotate_for_pass, messages, self.tokenizer)
        return (
            await self.compact_against(
                messages,
                prompt_tokens=included_token_count(messages),
                trigger_tokens=int(self.max_input_tokens * self.trigger_fraction),
            )
            or normalized
        )

    async def compact_against(
        self,
        messages: list[Message],
        *,
        prompt_tokens: int,
        trigger_tokens: int,
        fallback_after_record: bool = True,
        fallback_without_record: bool = True,
        ceiling: int | None = None,
    ) -> bool:
        """Run one pass, judged against a size and a line the caller read rather than this pass.

        An explicit ceiling bounds both the wait for a record and the fallback's target.
        Without one, the strategy and its fallback retain their configured budgets.

        Args:
            messages: The conversation, mutated in place. Already grouped and token-annotated
                by the caller.
            prompt_tokens: Included tokens the trigger and the give-up line are judged against.
            trigger_tokens: Included tokens the prompt must exceed for a pass to run.

        Keyword Args:
            ceiling: Sending budget after request overhead, or None for configured budgets.
            fallback_after_record: Run :meth:`fall_back_after_record` here when a record has
                not freed enough. True, the default, is what this strategy's own row does and
                what :meth:`__call__` passes. The composed row passes False and calls that
                method itself, last, after everything else it can try: there the fallback is the
                end of a chain rather than the step straight after the record.
            fallback_without_record: Run the give-up fallback when no record exists. The
                composed row disables this so its overflow policy controls unrecorded loss.

        Returns:
            True if the outgoing messages changed.
        """
        budget = self.max_input_tokens if ceiling is None else ceiling
        changed, after = await self._result_tokens.run(
            lambda: self._candidate_texts(messages, ceiling),
            self._against,
            messages,
            prompt_tokens=prompt_tokens,
            trigger_tokens=trigger_tokens,
            fallback_after_record=fallback_after_record,
            fallback_without_record=fallback_without_record,
            budget=budget,
            ceiling=ceiling,
        )
        if after is _After.DONE:
            return changed
        if after is _After.FALL_BACK_AFTER_RECORD:
            return await self.fall_back_after_record(messages, ceiling=ceiling) or changed
        repaired = changed

        # Out of room to keep waiting. A model that has not answered by now may never answer,
        # and the alternative to compacting without a record is a provider error. The tool
        # results are lost either way at this point; at least the conversation survives.
        self._fallbacks += 1
        if ceiling is not None:
            return await self.fallback.compact_to(messages, ceiling=ceiling) or repaired
        return await self.fallback(messages) or repaired

    def _against(
        self,
        messages: list[Message],
        *,
        prompt_tokens: int,
        trigger_tokens: int,
        fallback_after_record: bool,
        fallback_without_record: bool,
        budget: int,
        ceiling: int | None,
    ) -> tuple[bool, _After]:
        """Everything :meth:`compact_against` does before it may fall back, off the loop.

        Returns what changed so far and what the caller does next.
        """
        repaired = repair_compacted_items(messages, lambda text: text.startswith(_ROWS_OMITTED))
        if repaired:
            annotate_token_counts(messages, tokenizer=self.tokenizer, force_retokenize=True)
        anchor = find_record_index(messages)
        if prompt_tokens <= trigger_tokens:
            if anchor is not None:
                recall_results = _recall_results(messages)
                candidates = self._record_candidates(messages, anchor, recall_results)
                self._observe_values(messages, anchor, candidates, recall_results)
            self._capture_pending_value_targets(messages, ceiling)
            return repaired, _After.DONE

        if anchor is not None:
            self._records = max(self._records, 1)
            # Before anything is deleted on the strength of a record, the record is put out of
            # reach of the fallback that runs below. Not folded into ``changed``: annotating a
            # message is not a change to the conversation the model sees, and reporting one
            # would make a pass that did nothing else look as though it had compacted.
            #
            # The count comes back from the same walk. Taken as a maximum because this runs on
            # every later pass over the same conversation; see ``records_in_conversation``.
            records = _preserve_records(messages)
            self._records_in_conversation = max(self._records_in_conversation, records)
            changed = self._drop_before(messages, anchor) or repaired
            # Layer one and layer two, in that order, over what ``_drop_before`` has just found
            # uncovered -- and before the fallback below, which is what both exist to keep away
            # from those groups.
            self._reforce_or_settle(records)
            self._capture_pending_value_targets(messages, ceiling)
            # Even a good record may not be enough on its own: the groups after it are
            # untouched by design, and they can exceed the ceiling by themselves.
            if fallback_after_record and included_token_count(messages) > budget:
                return changed, _After.FALL_BACK_AFTER_RECORD
            return changed, _After.DONE

        self._capture_pending_value_targets(messages, ceiling)
        if not fallback_without_record or prompt_tokens < int(budget * self.fallback_fraction):
            # Still waiting for the middleware's forced call to come back. Nothing may be
            # dropped yet: the record is the only thing that would replace it.
            return repaired, _After.DONE
        return repaired, _After.FALL_BACK

    async def _resume_record_scan(
        self, messages: list[Message], *, steady: SettledTools, budget: int
    ) -> None:
        """Advance the record phase for an already judged prefix and new tool rounds."""
        await self._result_tokens.run(
            lambda: self._candidate_texts(messages, budget, steady),
            self._resume_record_phase,
            messages,
            steady=steady,
            budget=budget,
        )

    def _resume_record_phase(
        self,
        messages: list[Message],
        *,
        steady: SettledTools,
        budget: int,
    ) -> None:
        """Advance recall for new tool rounds after the same, already judged record."""
        if (anchor := steady.anchor) is not None:
            recalls: dict[int, str] = {}
            candidates = []
            if steady.identity not in self._value_judgments and (
                not _is_written_record(messages[anchor]) or stands_in([messages[anchor]])
            ):
                recalls = _recall_results(messages)
                candidates = self._record_candidates(messages, anchor, recalls)
            self._observe_values(messages, anchor, candidates, recalls, identity=steady.identity)
            if steady.triggered:
                self._reforce_or_settle(steady.records)
        self._capture_pending_value_targets(messages, budget, steady=steady)

    async def fall_back_after_record(
        self, messages: list[Message], *, ceiling: int | None = None
    ) -> bool:
        """Hand what a record did not free to the fallback, with every unrecorded tool group held.

        The step :meth:`compact_against` takes when the prompt is still over the ceiling behind a
        record, and a method of its own so the composed row can take it at the end of its chain
        instead of straight after the record; the rule and the counters are the same wherever
        it is called from.

        Counted, and counted apart from the give-up fallback. This is the other strategy running
        over what the record did not free -- which includes every group the record did not
        carry -- so the row is partly measuring that other strategy. Until this counter existed
        only the pre-record path incremented anything, so a run that fell back here reported no
        ``FALLBACK`` at all and read as this design working.

        Counted after the await and on its answer. Incrementing before it counted the attempt,
        and a fallback with nothing left to shorten returns False and touches nothing:
        ``RECFALLBACK:5`` could be five no-ops, which is the opposite of what the flag is read as
        meaning.

        Every tool group no record covers is held first, so what the fallback may take here is
        narration and nothing else. Its False then means "held back", never "it fits": the prompt
        is left as it is, over the ceiling, and the row reads ``DQ`` rather than a shortened
        result. See :attr:`fallbacks_held_after_record`.

        ``ceiling`` overrides the fallback's configured budget, either for a sending limit
        or for the composed chain's lower target. None retains the fallback's own ceiling.

        Args:
            messages: The conversation, mutated in place, with a record in it.

        Keyword Args:
            ceiling: Included tokens to shed down to, or None for the fallback's own ceiling.

        Returns:
            True if the fallback changed the outgoing messages.
        """
        if _hold_unrecorded(messages):
            self._fallbacks_held_after_record += 1
        if ceiling is not None:
            shortened = await self.fallback.compact_to(messages, ceiling=ceiling)
        else:
            shortened = await self.fallback(messages)
        if shortened:
            self._fallbacks_after_record += 1
        return shortened

    def shed_again_after_record(
        self,
        messages: list[Message],
        message_ids: Collection[str],
        *,
        layout: ShedLayout | None = None,
    ) -> bool:
        """Take off ``messages`` the groups an earlier fallback behind a record shed, by message id.

        The composed row's seam for keeping its chain's fallback consistent across the live
        path's two lists; see :meth:`~._anchored.AnchoredCompactionStrategy.shed_again`, which
        this hands to. Nothing is held first, as :meth:`fall_back_after_record` holds every
        unrecorded tool group: the ids handed in are of what that fallback shed with the holds
        in place, which is narration, and a group is shed here only if all of its messages are
        among them. Not counted as a fallback: nothing is decided here, only repeated.

        Args:
            messages: The conversation, mutated in place.
            message_ids: The ids of the messages the earlier fallback shed.
            layout: Handed on to the fallback's ``shed_again`` when given.

        Returns:
            True if any group was shed.
        """
        if not message_ids:
            return False
        if layout is None:
            return self.fallback.shed_again(messages, message_ids)
        return self.fallback.shed_again(messages, message_ids, layout=layout)

    def consolidate_records(
        self,
        messages: list[Message],
        groups: list[dict[str, Any]],
        text: RecordText,
        *,
        replay: bool = False,
        keys: MessageKeyCache | None = None,
        lineage: str | None = None,
        layout: tuple[dict[int, str], list[dict[str, Any]]] | None = None,
    ) -> None:
        """Replace the records ``groups`` span with one or more ordered records.

        The composed row's seam for merging records and for rewriting one shorter; this
        strategy never calls it itself. The replaced records are released from their
        preservation and excluded with :data:`CONSOLIDATE_EXCLUDE_REASON`, call and result
        together so no call is left without its answer, and the replacement is inserted
        directly behind the newest of them. A bounded prefix replacement leaves newer records
        and the recall anchor in place; replacing every record moves that anchor to the
        replacement. The replacement is a record group, so :func:`_preserve_records` protects
        and counts it immediately, and a later merge or rewrite can replace it in turn.

        **The replacement is an ordinary assistant message, not a recall call.** A call the model
        never made is one a provider may refuse, and Foundry does; see
        :func:`build_record_message` for that, and for why the role is the assistant's.

        An outstanding ask for another record is re-based as well. It judges arrival as a record
        count that grew, and a merge lowers the count; left alone, the record the ask was for
        would arrive into a count no higher than the one it was made at, read as never having
        come, and settle its groups for good.

        Args:
            messages: The conversation, mutated in place. Already grouped.
            groups: The records being replaced, from :func:`consolidatable_record_groups`, oldest
                first.
            text: One record body or the ordered bodies of a multipart answer.

        Keyword Args:
            replay: Restore a persisted decision on its exact sources; see
                :func:`consolidatable_record_groups`.
            keys: The fingerprints and token counts of the replay call putting this edit back,
                so a history is not serialized again behind every record it gets back.
            lineage: The replacement's lineage, for a replay that matched the edit by the key
                it was accepted under; by default it is the sources' key as they stand. A later
                edit that consumed the replacement, and its held output, name that lineage.
            layout: The matched recall results and every active record group of ``messages`` as
                they stand, read by the same :func:`consolidatable_record_groups` call ``groups``
                came from. That call made every check below, so the list is not read again.

        Raises:
            ValueError: When a result carries more than bare text, a group contains unrelated
                content, or is not
                :func:`~._preserve.removable_whole`: excluding it would
                leave a call standing without its result, or the reverse, which the provider
                refuses -- as it refuses an extra output left behind its excluded call. Refused
                here as well as by the walk that picks the groups, so no caller can reach the
                half-removal by handing over a list of its own.
        """
        recall_results, active = layout or self._checked_layout(messages, groups, replay=replay)
        if lineage is None:
            lineage = source_lineage(messages, groups, keys=keys)
        replacements = merged_record_messages(text, lineage)
        if not replacements:
            raise ValueError("A record edit requires at least one replacement.")
        self._apply_merges(
            messages,
            [(groups, replacements)],
            active,
            recall_results,
            keys,
            layout_known=layout is not None,
        )

    @staticmethod
    def _checked_layout(
        messages: list[Message], groups: list[dict[str, Any]], *, replay: bool
    ) -> tuple[dict[int, str], list[dict[str, Any]]]:
        """Refuse groups that are not whole plain records, and read the layout they stand in."""
        spans = group_messages(messages)
        matches = function_result_candidates(messages)
        removable = removable_spans(messages, spans, matches=matches)
        if not all((group["start_index"], group["end_index"]) in removable for group in groups):
            raise ValueError(
                "A record handed to consolidate_records cannot be removed with its call and result."
            )
        answered = _answered_elsewhere(messages, matches)
        if any(_call_ids(messages, group) & answered for group in groups):
            raise ValueError(
                "A record handed to consolidate_records shares its call id with another output."
            )
        recall_results = _recall_results(messages, matches)
        record_contents = _record_contents(messages, matches, recall_results)
        completed_before = _completed_user_boundary(messages)
        last_reasoning = -1 if replay else _last_reasoning_index(messages)
        if not all(
            _record_only_group(
                messages,
                group,
                record_contents,
                completed_before=completed_before,
                last_reasoning=last_reasoning,
            )
            for group in groups
        ):
            raise ValueError("A record handed to consolidate_records contains unrelated content.")
        if not all(_plain_record_results(messages, group) for group in groups):
            raise ValueError("A record handed to consolidate_records carries more than bare text.")
        return recall_results, _active_record_groups(messages, spans, recall_results)

    def _apply_merges(
        self,
        messages: list[Message],
        merges: list[tuple[list[dict[str, Any]], list[Message]]],
        active: list[dict[str, Any]],
        recall_results: dict[int, str],
        keys: MessageKeyCache | None,
        *,
        layout_known: bool = False,
    ) -> None:
        """Commit validated, disjoint windows in source order, annotating their suffix once.

        With ``layout_known``, ``active`` is every active record group of ``messages`` as they
        stand, so the records left are those outside the windows and the replacements, and the
        list is not read again for them.
        """
        replaced = {group["start_index"] for groups, _ in merges for group in groups}
        standing = [
            messages[group["start_index"] : group["end_index"] + 1]
            for group in active
            if layout_known and group["start_index"] not in replaced
        ]
        for groups, replacements in merges:
            if (
                self._value_target_anchor
                and self._value_targets is not None
                and any(
                    _record_identity(message, recall_results) == self._value_target_anchor
                    for group in groups
                    for message in messages[group["start_index"] : group["end_index"] + 1]
                )
            ):
                self._value_target_anchor = _record_identity(replacements[-1], {})
            # Each replacement ends coverage where its newest source ended it.
            tools = sorted(
                {name for covered in covered_tools(messages, groups, active) for name in covered}
            )
            if tools:
                for replacement in replacements:
                    replacement.additional_properties[RECORD_TOOLS_KEY] = list(tools)
            # A mark moves with the merge only while the list still holds the one group it
            # was made for, in front of the record that carries it. Moved behind a later call
            # that reuses the key of a group since trimmed away, it would cover that call.
            carried = {
                (index, str(key))
                for group in groups
                for index in range(group["start_index"], group["end_index"] + 1)
                for key in messages[index].additional_properties.get(RECORD_CITES_KEY, ())
            }
            markable = _markable_groups(messages) if carried else {}
            cites = sorted({key for index, key in carried if markable.get(key, index) < index})
            # Only onto a merge that comes out as one record. Of several parts none can be
            # said to hold a marked call's account, and each outlives the others. The merged
            # text is not read for the marks it keeps, so each such merge is logged.
            if cites and len(replacements) == 1:
                replacements[0].additional_properties[RECORD_CITES_KEY] = cites
                logger.info(
                    MERGE_KEPT_MARKS_LOG, len(groups), replacements[0].message_id, len(cites)
                )
            elif cites:
                logger.info(MERGE_DROPPED_MARKS_LOG, len(groups), len(replacements), len(cites))
            for replacement in replacements:
                bind_record(replacement, messages, groups)
            for group in groups:
                _exclude_record(messages, group)
        # Insert newest first so the spans still index the unshifted sources.
        for groups, replacements in reversed(merges):
            insertion_index = int(groups[-1]["end_index"]) + 1
            messages[insertion_index:insertion_index] = replacements
        # A batch counts the suffix once. Single edits can share counts with later edits. A
        # replay's copy can hold notes put back in front of the merge and not counted yet.
        inserted = int(merges[0][0][-1]["end_index"]) + 1
        uncounted = first_uncounted(messages)
        annotate_token_counts(
            messages,
            tokenizer=self.tokenizer,
            from_index=inserted if uncounted is None else min(inserted, uncounted),
            counts=keys.counts if keys is not None and len(merges) == 1 else None,
        )
        if layout_known:
            standing += [[message] for _, replacements in merges for message in replacements]
            records = _preserve_members(standing)
        else:
            records = _preserve_records(messages)
        if len(merges) > 1:
            # Each independent merge emits one record, so the first leaves the most.
            records = max(records, len(active) - len(merges[0][0]) + 1)
        self._records_in_conversation = max(self._records_in_conversation, records)
        if self._reforce is not None:
            for groups, replacements in merges:
                self._reforce.records = max(
                    self._reforce.records - len(groups) + len(replacements), 0
                )

    def reshape_records(
        self, messages: list[Message], groups: list[dict[str, Any]], *, replay: bool = False
    ) -> None:
        """Put a written record holding each record's own body in place of each of ``groups``.

        The composed row's seam for paying a model-made record once: the recall call's arguments
        repeat the values its result carries, and the written form carries the result alone. No
        summarizer is asked and no byte of a body changes. Each record keeps its identity, which
        its written form carries in :data:`~._preserve.STANDS_IN_KEY`, so the wait, the value
        bookkeeping and the middleware's record count read it as the record it was, and each is
        inserted where :meth:`consolidate_records` inserts, on the group boundary behind its
        excluded call and result. Where a written record carrying that identity and body already
        stands, the call and result are only excluded, so a reshape never writes a record twice.

        Args:
            messages: The conversation, mutated in place. Already grouped.
            groups: Spans from :func:`reshapeable_record_groups`.

        Keyword Args:
            replay: Restore a persisted decision on its exact sources; see
                :func:`consolidatable_record_groups`.

        Raises:
            ValueError: When a group is not one :func:`reshapeable_record_groups` offers.
        """
        offered = {
            (group["start_index"], group["end_index"])
            for group in reshapeable_record_groups(messages, replay=replay)
        }
        if not all((group["start_index"], group["end_index"]) in offered for group in groups):
            raise ValueError("A record handed to reshape_records cannot be reshaped without loss.")
        if not replay:
            barrier = _last_reasoning_index(messages, excluding=_span_indices(groups))
            if any(group["start_index"] <= barrier for group in groups):
                raise ValueError("A record reshape would edit a retained reasoning prefix.")
        standing = {
            (message.additional_properties.get(STANDS_IN_KEY), message.text)
            for message in messages
            if _is_written_record(message)
            and not message.additional_properties.get(EXCLUDED_KEY, False)
        }
        plans = reshape_replacements(messages, groups)
        # Newest first, so each insertion lands behind every span still to be reshaped.
        for group, replacement in sorted(
            plans, key=lambda plan: plan[0]["start_index"], reverse=True
        ):
            # Exclusion replaces the originals with copies that carry no provider identity.
            bind_record(replacement, messages, [group])
            _exclude_record(messages, group)
            key = (replacement.additional_properties.get(STANDS_IN_KEY), replacement.text)
            if key in standing:
                continue
            standing.add(key)
            messages.insert(int(group["end_index"]) + 1, replacement)
        annotate_message_groups(messages)
        annotate_token_counts(messages, tokenizer=self.tokenizer)
        # One record in, one record out, so an outstanding ask keeps the count it was made at.
        records = _preserve_records(messages)
        self._records_in_conversation = max(self._records_in_conversation, records)

    @property
    def recall_stopped(self) -> bool:
        """Whether the bound middleware has stopped asking the model for records this session."""
        return self._recall_disabled()

    @property
    def recall_unanswered(self) -> bool:
        """Whether the bound middleware can only ask in the prompt and no record has come yet."""
        return self._recall_unanswered()

    def observe_model_record(self, messages: list[Message]) -> None:
        """Let the bound middleware see a model's record in a list before its call returns."""
        self._observe_model_record(messages)

    def unrecorded_groups(
        self, messages: list[Message], *, refetchable: bool = False
    ) -> list[dict[str, Any]]:
        """Return the tool groups a record could replace that the fallback's shed would take.

        Whole, unclaimed groups still being sent, between the fallback's head and tail, oldest
        first. The composed row's seam for a record written without the model; this strategy
        never calls it itself.

        Args:
            messages: The conversation. Already grouped.
        """
        spans = group_messages(messages)
        band = {
            (int(group["start_index"]), int(group["end_index"]))
            for group in self.fallback._middle_band(messages, spans)  # pyright: ignore[reportPrivateUsage]
        }
        candidates = self._candidate_groups(
            messages, len(messages), _recall_results(messages), refetchable=refetchable
        )
        return [
            group
            for group in candidates
            if (int(group["start_index"]), int(group["end_index"])) in band
            and not all(
                message.additional_properties.get(EXCLUDED_KEY, False)
                for message in messages[group["start_index"] : group["end_index"] + 1]
            )
        ]

    def groups_covered_by(
        self,
        messages: list[Message],
        groups: list[dict[str, Any]],
        text: str,
        cites: Iterable[str] = (),
    ) -> list[dict[str, Any]]:
        """Return which of ``groups`` a record reading ``text`` behind them would cover.

        Judged as :meth:`_drop_before` would judge it with that record in place, standing
        records included, and without leaving it there.

        Args:
            messages: The conversation, left as it was.
            groups: Tool groups from :meth:`unrecorded_groups`, oldest first.
            text: The record's own text.
            cites: The :func:`tool_group_key` of each group the record's writer marked call
                by call, as the record would carry them under :data:`RECORD_CITES_KEY`.
        """
        return [
            verdict.group
            for verdict in self.judge_record(messages, groups, text, cites)
            if verdict.covered
        ]

    def judge_record(
        self,
        messages: list[Message],
        groups: list[dict[str, Any]],
        text: str,
        cites: Iterable[str] = (),
    ) -> list[RecordVerdict]:
        """Return how a record reading ``text`` behind ``groups`` would be judged on each.

        What :meth:`groups_covered_by` decides, with the reason a group is left uncovered and
        the counts behind it. Takes the same arguments. A group the record half would not
        judge at all comes last, as unchecked.
        """
        insertion = int(groups[-1]["end_index"]) + 1
        wanted = {(int(group["start_index"]), int(group["end_index"])) for group in groups}
        record = build_record_message(text)
        if marked := sorted(set(cites)):
            record.additional_properties[RECORD_CITES_KEY] = marked
        messages.insert(insertion, record)
        try:
            anchor = find_record_index(messages)
            if anchor is None:
                return []
            recall_results = _recall_results(messages)
            candidates = self._record_candidates(messages, anchor, recall_results)
            coverage, cited = self._record_coverage(messages, anchor, candidates, recall_results)
            verdicts = [
                RecordVerdict(
                    group,
                    self._gap(
                        quoted,
                        names=names,
                        values=values,
                        named=coverage.named(group, names),
                        cited=int(group["start_index"]) in cited,
                    ),
                    len(values),
                    len(quoted),
                    self._values_needed(values),
                )
                for group, names, values in candidates
                if (int(group["start_index"]), int(group["end_index"])) in wanted
                for quoted in (coverage.quoted(group, values),)
            ]
            judged = {
                (int(verdict.group["start_index"]), int(verdict.group["end_index"]))
                for verdict in verdicts
            }
            return verdicts + [
                RecordVerdict(group, RecordGap.UNCHECKED)
                for group in groups
                if (int(group["start_index"]), int(group["end_index"])) not in judged
            ]
        finally:
            del messages[insertion]

    def shared_quotes(
        self, messages: list[Message], group: dict[str, Any], text: str
    ) -> tuple[str, ...]:
        """Return ``group``'s distinctive values the list's records quote and ``text`` does not.

        What a record reading ``text`` leans on the standing records for when it covers
        ``group`` with them. Kept with the record, it lets :meth:`quotes_group` recognise the
        group again on a list that no longer holds those records.
        """
        values = self._result_tokens.tokens(_group_result_text(messages, group))
        recall_results = _recall_results(messages)
        standing: set[str] = set()
        for message in messages:
            if record := _record_text(message, recall_results):
                standing.update(_tokens(record, fold_case=False))
        return tuple(sorted((values & standing) - set(_tokens(text, fold_case=False))))

    def quotes_group(
        self,
        messages: list[Message],
        group: dict[str, Any],
        text: str,
        *,
        shared: Iterable[str] = (),
    ) -> bool:
        """Return whether ``text`` quotes ``group``'s distinctive values at the coverage share.

        True for a group that holds none: there is nothing to tell it by. The composed row's
        check that a group found again by its calls is the one a record was written from.

        Keyword Args:
            shared: Values of that group other records quoted for it, from :meth:`shared_quotes`.
        """
        values = self._result_tokens.tokens(_group_result_text(messages, group))
        quoted = set(_tokens(text, fold_case=False)) | set(shared)
        return len(values & quoted) >= ceil(len(values) * self.coverage_share)

    def insert_record(
        self, messages: list[Message], group: dict[str, Any], record: Message
    ) -> None:
        """Put a written record directly behind ``group`` and drop what the records now cover.

        Args:
            messages: The conversation, mutated in place. Already grouped.
            group: The newest tool group the record covers.
            record: A written record, identified.
        """
        insertion = int(group["end_index"]) + 1
        # Counted alone: the messages behind it keep their counts, so they are not retokenised.
        annotate_token_counts([record], tokenizer=self.tokenizer, force_retokenize=True)
        messages.insert(insertion, record)
        annotate_message_groups(messages, from_index=insertion)
        self._records = max(self._records, 1)
        records = _preserve_records(messages)
        self._records_in_conversation = max(self._records_in_conversation, records)
        anchor = find_record_index(messages)
        if anchor is not None:
            self._drop_before(messages, anchor)

    def _record_candidates(
        self, messages: list[Message], anchor: int, recall_results: dict[int, str]
    ) -> list[_RecordCandidate]:
        """Find whole, unclaimed tool groups whose values a record could replace."""
        return [
            (
                group,
                _called_function_names(messages, group),
                self._result_tokens.tokens(_group_result_text(messages, group)),
            )
            for group in self._candidate_groups(messages, anchor, recall_results)
        ]

    def _candidate_texts(
        self, messages: list[Message], budget: int | None, steady: SettledTools | None = None
    ) -> Iterable[str]:
        anchor = find_record_index(messages) if steady is None else steady.anchor
        if anchor is None or (steady is not None and steady.identity in self._value_judgments):
            if not self._target_capture_due(messages, budget):
                return
            if steady is not None and steady.target_end and self._value_targets is not None:
                for _, text in _settled_target_texts(
                    messages, steady.target_end, self.refetchable_tools
                ):
                    if text is not None:
                        yield text
                return
        for group in self._candidate_groups(messages, len(messages), _recall_results(messages)):
            yield _group_result_text(messages, group)

    def _candidate_groups(
        self,
        messages: list[Message],
        anchor: int,
        recall_results: dict[int, str],
        *,
        refetchable: bool = False,
        spans: list[dict[str, Any]] | None = None,
        matches: dict[ContentPosition, tuple[ContentPosition, ...]] | None = None,
    ) -> Iterable[dict[str, Any]]:
        groups = group_messages(messages) if spans is None else spans
        removable = removable_spans(messages, groups, matches=matches)
        # A reshaped record's stand-in takes no head position of its own, as the band's count.
        counted = [
            group
            for group in groups
            if not stands_in(messages[group["start_index"] : group["end_index"] + 1])
        ]
        for position, group in enumerate(counted):
            if position < self.keep_head_groups or group.get("kind") != "tool_call":
                continue
            if group["end_index"] >= anchor:
                continue
            if _is_recall_group(messages, group, recall_results=recall_results):
                # An older record. Deleting it would destroy the only surviving account of the
                # groups behind *it* -- the same loss this strategy exists to prevent, one
                # level removed, and quieter, because the newer record looks like coverage.
                continue
            if (group["start_index"], group["end_index"]) not in removable:
                # Its call and its result would not leave together -- see
                # :func:`~._preserve.removable_whole` -- so it is not a candidate on this pass, and
                # not reported as uncovered either: the record may cover it perfectly well.
                continue
            members = messages[group["start_index"] : group["end_index"] + 1]
            if _claimed_elsewhere(
                members, own_holds=REFETCHABLE_HOLDS if refetchable else _OWN_HOLDS
            ):
                # Something else has already declared this group irreplaceable. Not counted as
                # uncovered: it was never a candidate for deletion, so reporting it would put a
                # protected message in a diagnostic that means "the record fell short". A hold
                # of this strategy's own is not that: the group is a candidate still, so the
                # record it was held for can release it -- see ``PRESERVE_REASON_UNCOVERED``.
                continue
            if refetchable_group(members, self.refetchable_tools) == refetchable:
                yield group

    @property
    def last_record_value_judgment(self) -> str | None:
        """Latest judgment: has_values, value_free, no_candidates, no_values, or None before one."""
        return self._last_record_value_judgment

    def _target_capture_due(self, messages: list[Message], budget: int | None) -> bool:
        return self.record_pending(messages, max_input_tokens=budget) or (
            self._value_capture_due is not None and self._value_capture_due(messages, budget)
        )

    async def _apply_host_targets(self, messages: list[Message]) -> bool:
        await off_loop(self._retire_host_targets, messages)
        refresh = _HOST_RECALL_PROMPT.get()
        try:
            return refresh.refresh(messages) if refresh is not None else False
        finally:
            if self._reforce is not None and not self._reforce.targets:
                self._reforce = None

    def _retire_host_targets(self, messages: list[Message]) -> None:
        hidden: set[str] = set()
        visible: set[str] = set()
        spans = group_messages(messages)
        sources = self._target_sources(messages, spans)
        for group in spans:
            if group["kind"] == "tool_call":
                members = messages[int(group["start_index"]) : int(group["end_index"]) + 1]
                source = sources[id(members[0])]
                key = source or str(group["group_id"])
                if any(is_host_excluded(m) for m in members):
                    hidden.add(key)
                    if source is not None and self._value_sources.pop(source, None) is not None:
                        self._value_target_groups = max(0, self._value_target_groups - 1)
                else:
                    visible.add(key)
        if not hidden:
            return
        if self._value_targets is not None:
            self._value_targets = {v for values in self._value_sources.values() for v in values}
        hidden -= visible
        self._uncovered.difference_update(hidden)
        if self._reforce is not None:
            self._reforce.targets -= hidden

    def _reset_value_targets(self) -> None:
        self._value_sources.clear()
        self._value_targets = None
        self._value_target_anchor = ""
        self._value_target_groups = 0

    def _capture_pending_value_targets(
        self, messages: list[Message], budget: int | None, *, steady: SettledTools | None = None
    ) -> None:
        if self._target_capture_due(messages, budget):
            self._capture_value_targets(messages, steady=steady)

    def _capture_value_targets(
        self, messages: list[Message], *, steady: SettledTools | None = None
    ) -> None:
        """Retain the pending request's values before compaction can remove their groups."""
        annotate_message_groups(messages)
        anchor = _newest_record_identity(messages)
        if self._value_targets is not None and anchor != self._value_target_anchor:
            return
        if steady is not None and steady.target_end and self._value_targets is not None:
            count = steady.target_count
            for i, text in _settled_target_texts(
                messages, steady.target_end, self.refetchable_tools
            ):
                if text is not None:
                    self._value_targets.update(self._result_tokens.tokens(text))
                    count += 1
                if i + 2 <= len(messages) - 2:
                    steady.target_end, steady.target_count = i + 2, count
            self._value_target_groups = max(self._value_target_groups, count)
            return
        recall_results = _recall_results(messages)
        candidates = self._record_candidates(messages, len(messages), recall_results)
        record_index = find_record_index(messages)
        if record_index is not None:
            preceding = [item for item in candidates if item[0]["end_index"] < record_index]
            coverage, cited = self._record_coverage(
                messages, record_index, preceding, recall_results
            )
            candidates = [
                (group, names, values)
                for group, names, values in candidates
                if group["end_index"] >= record_index
                or not self._is_covered(
                    coverage.quoted(group, values),
                    names=names,
                    values=values,
                    named=coverage.named(group, names),
                    cited=int(group["start_index"]) in cited,
                )
            ]
        candidates = [
            candidate
            for candidate in candidates
            if any(
                not message.additional_properties.get(EXCLUDED_KEY, False)
                for message in messages[candidate[0]["start_index"] : candidate[0]["end_index"] + 1]
            )
        ]
        if steady is not None and not self._track_host_targets:
            steady.target_end = len(messages) - 2
            steady.target_count = sum(
                group["end_index"] < steady.target_end for group, _, _ in candidates
            )
        if not candidates:
            return
        values = {value for _, _, group_values in candidates for value in group_values}
        if self._track_host_targets:
            sources = self._target_sources(messages, group_messages(messages))
            for group, _, group_values in candidates:
                source = sources[id(messages[int(group["start_index"])])]
                self._value_sources.setdefault(source or "", set()).update(group_values)
        if self._value_targets is None:
            self._value_targets = set()
            self._value_target_anchor = anchor
        self._value_targets.update(values)
        self._value_target_groups = max(
            self._value_target_groups, len(candidates), len(self._value_sources)
        )

    def _observe_values(
        self,
        messages: list[Message],
        anchor: int,
        candidates: list[_RecordCandidate],
        recall_results: dict[int, str],
        *,
        identity: str | None = None,
    ) -> None:
        # Consolidation sees standing records, not the pending recall's target groups; a reshaped
        # record is the model's own, under the identity it carries.
        if _is_written_record(messages[anchor]) and not stands_in([messages[anchor]]):
            return
        if identity is None:
            identity = _record_identity(messages[anchor], recall_results)
        if not identity:
            return
        if self._value_targets is not None and identity != self._value_target_anchor:
            previous = record_anchor_position(messages, self._value_target_anchor)
            current = record_anchor_position(messages, identity)
            if previous is not None and current is not None and current <= previous:
                return
        if identity in self._value_judgments:
            has_values = self._value_judgments[identity]
            if isinstance(has_values, str):
                self._last_record_value_judgment = has_values
                return
            self._last_record_value_judgment = "has_values" if has_values else "value_free"
            if self._observe_record_values is not None:
                self._observe_record_values(identity, has_values)
            return
        values = {value for _, _, group_values in candidates for value in group_values}
        target_groups = len(candidates)
        if identity and self._value_targets is not None and identity != self._value_target_anchor:
            values = self._value_targets
            target_groups = self._value_target_groups
            self._reset_value_targets()
        if not values:
            reason = "no_candidates" if not target_groups else "no_values"
            self._value_judgments[identity] = reason
            self._last_record_value_judgment = reason
            if identity not in self._unjudged_value_records:
                self._unjudged_value_records.add(identity)
                logger.info("Recall record unjudged: %s", self._last_record_value_judgment)
            return
        newest_quoted = set(
            _tokens(_record_text(messages[anchor], recall_results), fold_case=False)
        )
        has_values = bool(values & newest_quoted)
        self._value_judgments[identity] = has_values
        self._last_record_value_judgment = "has_values" if has_values else "value_free"
        if identity not in self._observed_value_records:
            self._observed_value_records.add(identity)
            if not has_values:
                self._records_without_values += 1
        if self._observe_record_values is not None:
            self._observe_record_values(identity, has_values)

    def _record_coverage(
        self,
        messages: list[Message],
        anchor: int,
        candidates: list[_RecordCandidate],
        recall_results: dict[int, str],
    ) -> tuple[_RecordCoverage, set[int]]:
        """Read standing records against only the candidates that precede their anchor.

        Returns:
            What the records quote and account for, read per candidate group
            (:class:`_RecordCoverage`), and the start of each candidate a record carries as
            marked call by call (:data:`RECORD_CITES_KEY`). Only a record whose text is read is
            asked for its marks, so one a pass has excluded marks nothing. A key two tool groups
            of the list share marks neither, whether or not both are candidates, and a mark is
            for a group in front of the record that carries it.
        """
        demand = Counter(name for _, names, _ in candidates for name in names)
        tools = ToolAccounts(demand)
        kept: list[_RecordStanding] = []
        dropped: list[_RecordStanding] = []
        standing: list[tuple[int, Message]] = []
        for index, message in enumerate(messages[: anchor + 1]):
            text = _record_text(message, recall_results)
            into = kept
            if not text:
                text, into = _dropped_record_text(message), dropped
            if not text:
                continue
            standing.append((index, message))
            into.append(
                _RecordStanding(
                    index,
                    text,
                    frozenset(_tokens(text, fold_case=False)),
                    Counter(
                        name
                        for body in _record_parts(text)
                        for name in tools.names_with_content(body)
                    ),
                )
            )
        coverage = _RecordCoverage(kept, dropped, demand)
        # Each key under the newest record that carries it: a mark is for a group in front
        # of its record, so a later call that reuses the key is not the one it was made for.
        cites: dict[str, int] = {}
        for index, message in standing:
            for key in message.additional_properties.get(RECORD_CITES_KEY, ()):
                cites[str(key)] = index
        cited: set[int] = set()
        if cites:
            keyed = [(tool_group_key(messages, group), group) for group, _, _ in candidates]
            markable = _markable_groups(messages)
            cited = {
                int(group["start_index"])
                for key, group in keyed
                if key in markable and int(group["end_index"]) < cites.get(key, -1)
            }
        return coverage, cited

    def _remember_coverage(
        self,
        messages: list[Message],
        anchor: int,
        starts: set[int],
        tables: dict[int, list[tuple[str, tuple[int, ...]]]],
        recalls: dict[int, str],
        sources: CoverageSources,
    ) -> None:
        groups = [
            g
            for g in _coverage_groups(messages, group_messages(messages))
            if g["start_index"] <= anchor
        ]
        length = len(groups)
        if not groups or groups[-1]["end_index"] < anchor:
            return
        digest = _coverage_prefixes(messages, groups, {length}, recalls, sources).get(length)
        if digest is None:
            return
        positions = tuple(i for i, g in enumerate(groups) if g["start_index"] in starts)
        partial = tuple(
            (i, digest, lines)
            for i, group in enumerate(groups)
            for digest, lines in tables.get(group["start_index"], ())
        )
        batch = _CoveredGroups(length, digest, positions, partial)
        if batch not in self._covered:
            self._covered = (*self._covered, batch)

    @property
    def has_coverage_exclusions(self) -> bool:
        return bool(self._covered)

    def replay_coverage(
        self, messages: list[Message], *, before_trim: Callable[[], None] | None = None
    ) -> bool:
        """Restore accepted whole-group exclusions and quoted rows before size-triggered edits."""
        sources = active_coverage()
        if not self._covered or sources is None:
            return False
        spans = group_messages(messages)
        groups = _coverage_groups(messages, spans)
        pending = [
            batch
            for batch in self._covered
            if batch.length <= len(groups)
            and any(
                not messages[int(groups[i]["start_index"])].additional_properties.get(EXCLUDED_KEY)
                for i in batch.targets()
            )
        ]
        if not pending:
            return False
        matches = function_result_candidates(messages)
        recalls = _recall_results(messages, matches)
        prefixes = _coverage_prefixes(
            messages, groups, {b.length for b in pending}, recalls, sources
        )
        # A saved prefix binds the citations as they appeared when coverage was accepted.
        legacy: dict[int, str] = {}
        if sources.legacy_cites:
            lengths = {b.length for b in pending if b.digest != prefixes.get(b.length)}
            if lengths:
                legacy = _coverage_prefixes(
                    messages, groups, lengths, recalls, sources, legacy=True
                )
        accepted = [
            batch
            for batch in pending
            if batch.digest
            and batch.digest in (prefixes.get(batch.length), legacy.get(batch.length))
        ]
        starts = {groups[i]["start_index"] for batch in accepted for i in batch.positions}
        tables = {groups[i]["start_index"] for batch in accepted for i, _, _ in batch.tables}
        if not starts and not tables:
            return False
        partial: dict[int, list[Message]] = {}
        shortened = False
        changed = False
        for group in self._candidate_groups(
            messages, len(messages), recalls, spans=spans, matches=matches
        ):
            start = group["start_index"]
            if start not in starts and start not in tables:
                continue
            members = messages[group["start_index"] : group["end_index"] + 1]
            if any(m.additional_properties.get(EXCLUDED_KEY) for m in members):
                continue
            if start in tables and self.record_target_tokens is not None:
                partial[start] = members
            elif start in starts:
                changed |= _exclude_covered(members)
        # A later writer can have seen the table left by an earlier batch.
        for batch in accepted:
            if not batch.tables or not partial:
                continue
            if before_trim is not None:
                before_trim()
            anchor = groups[batch.length - 1]["end_index"]
            coverage, _ = self._record_coverage(messages, anchor, [], recalls)
            for i, digest, lines in batch.tables:
                group = groups[i]
                if group["start_index"] not in partial:
                    continue
                members = partial[group["start_index"]]
                # Uniqueness was decided on the original list. Later results can repeat a row.
                positions = set(lines)
                selected = {
                    row
                    for member in members
                    for part in member.contents
                    if part.type == "function_result"
                    and isinstance(part.result, str)
                    and _result_digest(part.result).hex() == digest
                    for line, row in _table_rows(part.result).items()
                    if line in positions
                }
                quoted = coverage.quoted_rows(group, selected)
                if quoted and self._release_recorded_rows(members, quoted):
                    shortened = True
                    for member in members:
                        set_preserved(member, preserved=True, reason=PRESERVE_REASON_UNCOVERED)
            if shortened and sources.pending_upgrades:
                # A verified answer may change the next prefix and its group positions.
                sources.retry_after_trim = True
                break
        for start, members in partial.items():
            if start in starts and not sources.retry_after_trim:
                changed |= _exclude_covered(members)
        if shortened:
            annotate_token_counts(messages, tokenizer=self.tokenizer, force_retokenize=True)
        return changed or shortened

    def _drop_before(self, messages: list[Message], anchor: int) -> bool:
        """Exclude the tool groups the record demonstrably covers, and only those.

        Excluding every tool group ending before the record assumes the record replaced them,
        and that does not hold on every model: one writes a record covering two of six tool
        groups; another covers all of them. On the first, four groups would go behind a record
        that never mentioned them and nothing would say so, so the loss would arrive in the
        scores as compaction damage rather than as an instrument that stopped early. Raising the
        response cap, raising the stated target and rewriting the prompt each leave coverage
        where it was, so the rule has to be here, in what the strategy is willing to delete.

        **Coverage is checked in values, because models do not write tool names.** A record
        reads *"extra0 deployment lookup returned codes: AB-123456, ..."* rather than naming
        ``lookup_extra0``, so a name rule would score a complete record as missing groups and
        keep results it had every reason to drop.

        Coverage checks the exact values requested by the tool description against the group's
        tool results. :func:`_distinctive_tokens` finds those values and states the rule
        and its blind spots; a group is covered when the record quotes at least
        ``coverage_share`` of them, with their case: an identifier quoted in another case is
        another value, and the group stays. That also dissolves the repeated-name
        ambiguity the count rule below was built for: two calls to one tool return two different
        sets of values, and a record quoting both has demonstrably accounted for both.

        Large uncovered string results can also release exact Markdown table rows with matching
        column headings in a record. The remainder stays held; this does not relax the share
        required to delete a whole group.

        **Both sides are tokenised, and the comparison is membership rather than substring.**
        Asking whether a value occurs anywhere in the record's text is not a test of whether the
        record carries it: a group holding ``2026`` and ``1234`` was "covered" by a record
        reading *"ZZ-999999 was recorded on 2034-05-12 as AB-123456"*, in which neither value
        appears as a value at all, and the group was then deleted. Any short number is a
        substring of some longer identifier or date, so the check built to stop silent deletion
        was itself licensing it. The record is therefore read with the same tokeniser as the
        results and a value counts only when it is one of the record's own tokens. The tool-name
        test below checks whole names for the same reason: ``record.count("get")`` is satisfied
        by ``get_status``, and prefix-sharing names like ``read_file`` and ``read_file_lines``
        are the normal case rather than a contrived one.

        **For prose, count accounts.** A tool name needs at least one
        letter or digit before the next candidate tool name or the end of that record.
        This rules out empty accounts but cannot judge the accuracy of a paraphrase.

        **A group a record carries as marked needs no count.** A record the summarizer wrote
        starts each call's account with the number its request gave that call, and the groups
        so marked travel with the record as metadata (:data:`RECORD_CITES_KEY`). Such a group
        is covered whatever else calls its tool: an older group no record covered does not
        raise the bar for it, and an answer cut off at the output limit covers the calls it
        finished. The mark says which call an account is of, not what the call returned, and
        claims no more than the name test does. It is never read out of a record's text.

        **Repeated calls to the same tool cannot be told apart by name.** Six calls to
        ``lookup_eu`` produce six groups and one name, and a record grouped by tool mentions
        that name once, so the name alone cannot say which of the six it accounted for. The
        count rule therefore demands as many accounts as there are calls and keeps all of them
        when it does not get them. The demand is counted over every candidate, including those
        the value rule will settle, so a value-covered group raises the bar for a name-checked
        sibling sharing its tool. That over-demands, and it over-demands in the keeping
        direction: the failure it buys is "compacted less than hoped", which shows up as cost
        on a row anyone can read, against "lost facts silently", which shows up as a wrong
        answer with no trace of where the fact went.

        **Every record at or before the anchor is read, not only the newest.** They are all
        preserved -- :func:`_preserve_records` protects each one, and the loop below refuses to
        delete any of them -- so every one of them is still in the prompt and still answering
        for what it carries. Reading only the newest made coverage depend on which record
        happened to be last: a model that writes *"already recorded above"* leaves every group
        reading as uncovered while a complete account of them sits preserved one message
        earlier. The union is what the conversation actually still holds, so it is what the
        deletion is licensed against.

        **An uncovered group is held, and a covered group that was held is released.** Keeping a
        group is not enough on its own: the fallback that runs when the prompt is still over the
        ceiling shortens and sheds ordinary tool groups, and an unmarked uncovered group is one.
        So every group this method declines to delete is marked with
        :data:`PRESERVE_REASON_UNCOVERED` on the same pass, before the fallback can see it, and a
        group carrying that mark is still a candidate here -- :func:`_claimed_elsewhere` is what
        skips a group, and it skips only marks that are not this one -- so the record asked for
        on its behalf can cover it, at which point the mark comes off and the group is dropped
        like any other. What becomes of a group no record ever covers is
        :meth:`_reforce_or_settle`'s question, and it is answered after this method returns.
        A group held under :data:`PRESERVE_REASON_UNRECORDED` -- one that sat after the record
        when a post-record fallback ran -- is read here the same way once a newer record puts it
        in front: covered, it is released and dropped; not, it is re-held as uncovered and
        joins the ask.

        Returns:
            True if anything was excluded.
        """
        recall_results = _recall_results(messages)
        candidates = self._record_candidates(messages, anchor, recall_results)
        coverage, cited = self._record_coverage(messages, anchor, candidates, recall_results)
        source_rows = _source_rows(messages)
        self._observe_values(messages, anchor, candidates, recall_results)
        measurement = active_measurement(self)

        changed = False
        # Rebuilt every pass rather than accumulated, so the count answers "how much is the
        # record still failing to carry" rather than "how much has it ever failed to carry".
        # See ``groups_kept_uncovered``.
        uncovered: set[str] = set()
        unreachable: set[str] = set()
        trimmed: dict[int, str] = {}
        rewritten = False
        accepted: set[int] = set()
        tables: dict[int, list[tuple[str, tuple[int, ...]]]] = {}
        keys = (
            self._coverage_keys(messages, group_messages(messages))
            if self._track_host_targets
            else {}
        )
        for group, names, values in candidates:
            members = messages[group["start_index"] : group["end_index"] + 1]
            if not self._is_covered(
                coverage.quoted(group, values),
                names=names,
                values=values,
                named=coverage.named(group, names),
                cited=int(group["start_index"]) in cited,
            ):
                group_id = keys.get(group["start_index"], str(group["group_id"]))
                uncovered.add(group_id)
                if self.record_target_tokens is not None:
                    costs = sorted(self.tokenizer.count_tokens(value) for value in values)
                    required = ceil(len(values) * self.coverage_share)
                    if sum(costs[:required]) > self.record_target_tokens:
                        unreachable.add(group_id)
                    if (
                        self.tokenizer.count_tokens(_group_result_text(messages, group))
                        > self.record_target_tokens
                    ):
                        own_rows = {
                            row
                            for message in members
                            for content in message.contents
                            if content.type == "function_result" and isinstance(content.result, str)
                            for row in _table_rows(content.result).values()
                            if source_rows[row] == 1
                        }
                        quoted_rows = coverage.quoted_rows(group, own_rows)
                        removed: list[tuple[str, tuple[int, ...]]] = []
                        if self._release_recorded_rows(members, quoted_rows, removed=removed):
                            changed = rewritten = True
                            if removed:
                                tables[group["start_index"]] = removed
                            if self._track_host_targets:
                                trimmed[id(members[0])] = group_id
                # Held from the pass that finds it uncovered, not from the pass that gives up
                # on it: the ask for another record is made now and answered two passes later,
                # and the fallback can run in between. A group shortened while its record is
                # in flight is a group that record can no longer quote. Re-applied every pass,
                # as the record's own mark is, because annotations do not survive a reload. Not
                # folded into ``changed``, for the reason the record's mark is not.
                for message in members:
                    set_preserved(message, preserved=True, reason=PRESERVE_REASON_UNCOVERED)
                continue
            if (
                measurement is not None
                and not values
                and any(not member.additional_properties.get(EXCLUDED_KEY) for member in members)
            ):
                measurement.observe(
                    members, coverage.text(group), marked=int(group["start_index"]) in cited
                )
            if _exclude_covered(members):
                accepted.add(group["start_index"])
                changed = True
        if (accepted or tables) and (sources := active_coverage()) is not None:
            self._remember_coverage(messages, anchor, accepted, tables, recall_results, sources)
        if trimmed:
            edited = host_occurrence_keys(messages, group_messages(messages), current=True)
            for member, original in trimmed.items():
                if (source := edited[member]) is not None and source != original:
                    self._coverage_aliases[source] = original
        if self._coverage_aliases:
            self._coverage_aliases = {
                k: v for k, v in self._coverage_aliases.items() if v in uncovered
            }
        self._uncovered = uncovered
        self._unreachable = unreachable
        # An exclusion leaves every count as it was; only released rows change a result's text.
        if rewritten:
            annotate_token_counts(messages, tokenizer=self.tokenizer, force_retokenize=True)
        return changed

    def _release_recorded_rows(
        self,
        members: list[Message],
        quoted_rows: set[tuple[str, str]],
        *,
        removed: list[tuple[str, tuple[int, ...]]] | None = None,
    ) -> bool:
        """Remove exact quoted Markdown rows, retaining headings and every uncovered byte."""
        changed = repair_compacted_items(members, lambda text: text.startswith(_ROWS_OMITTED))
        if not quoted_rows:
            return changed
        for message in members:
            for content in message.contents:
                if (
                    content.type != "function_result"
                    or not isinstance(content.result, str)
                    or (self.rewrite_result_text is None and not can_shorten_result(content))
                ):
                    continue
                original = content.result
                lines = original.splitlines(keepends=True)
                rows = _table_rows(original)
                omitted = {
                    index
                    for index, line in enumerate(lines)
                    if rows.get(index) in quoted_rows and _distinctive_tokens(line)
                }
                if not omitted:
                    continue
                shortened = "".join(line for i, line in enumerate(lines) if i not in omitted)
                if not shortened.startswith(_ROWS_OMITTED):
                    shortened = _ROWS_OMITTED + shortened
                if self.tokenizer.count_tokens(shortened) >= self.tokenizer.count_tokens(original):
                    continue
                items = plan_result_items(content, shortened, self.rewrite_result_text)
                if items is None:
                    continue
                if (sources := active_coverage()) is not None:
                    sources.note(message)
                    if removed is not None:
                        removed.append((_result_digest(original).hex(), tuple(sorted(omitted))))
                content.result = shortened
                content.items = items
                changed = True
        return changed

    def _reforce_or_settle(self, records: int) -> None:
        """Advance the ask for another record, and settle what asking has stopped helping.

        Layer one and layer two of the uncovered-group defence, in that order, run once per
        pass over what :meth:`_drop_before` has just found uncovered.

        **Layer one asks while asking works.** An uncovered group that no ask is outstanding
        for gets one: the middleware takes it through :meth:`take_reforce`, pins the next call,
        and the record that call writes is read on the pass after -- :data:`_REFORCE_ARRIVAL_PASSES`
        says why that is the second pass and not the third. The ask is judged on its targets:
        if any of them came back covered the record helped, and whatever is still uncovered is
        asked for again; if none did, or no record came at all, the targets still uncovered are
        settled.

        A chain retries only its original targets while each answer covers at least one.
        Groups arriving during that chain are settled without another ask; a later batch
        record can still cover and release them. Settled groups remain protected from the
        record fallback. The composition's overflow policy governs last-resort shedding.

        Args:
            records: How many records the conversation holds on this pass, from
                :func:`_preserve_records`, so an arrival is a count that grew.
        """
        uncovered = self._uncovered
        request = self._reforce
        if (
            request is not None
            and request.budget_deferred
            and request.targets.isdisjoint(uncovered)
        ):
            self._reforce = request = None
        if request is not None:
            # A re-force chain only retries the batch its first ask targeted.
            self._settled |= uncovered - request.targets
            if records > request.records:
                # Only retiring a target group earns another ask, keeping the chain finite.
                if not request.targets - uncovered:
                    self._settled |= request.targets & uncovered
                self._reforce = None
            elif not request.budget_deferred or self._recall_due is None or self._recall_disabled():
                request.passes += 1
                if request.passes >= _REFORCE_ARRIVAL_PASSES:
                    # Nothing came by the pass that could have seen it: the model ignored the
                    # pin, the call was cut, or the option was refused. Ended rather than
                    # retried, because the bound has to hold against a model that declines
                    # every time.
                    self._settled |= request.targets & uncovered
                    self._reforce = None
        if self._reforce is None:
            wanted = uncovered - self._settled
            if wanted:
                self._reforce = _Reforce(targets=frozenset(wanted), records=records)
        self._preserved = uncovered & self._settled

    def _is_covered(
        self,
        quoted: set[str],
        *,
        names: tuple[str, ...],
        values: frozenset[str],
        named: set[str],
        cited: bool = False,
    ) -> bool:
        """Return whether one group's contents demonstrably survive in the record.

        Args:
            quoted: Every token the record contains, case kept.

        Keyword Args:
            names: The functions called inside the group.
            values: The distinctive tokens its results contained, case kept.
            named: Tools with at least one account per call across the standing records.
            cited: Whether a record carries the group as marked call by call. Read only for
                a group with no distinctive value, where the value check has nothing to read.

        Returns:
            True when the group may be deleted.
        """
        return self._gap(quoted, names=names, values=values, named=named, cited=cited) is None

    def _values_needed(self, values: frozenset[str]) -> int:
        """Return how many of a group's distinctive values a record must quote."""
        # ``ceil`` rather than rounding, so the constant is a genuine floor on the share:
        # seven of eight values clears 0.8 and six does not. It also makes 1.0 mean every
        # value and 0.0 mean none, which is what those two ends have to mean for the
        # keyword to be usable as a dial across its whole range.
        return ceil(len(values) * self.coverage_share)

    def _gap(
        self,
        quoted: set[str],
        *,
        names: tuple[str, ...],
        values: frozenset[str],
        named: set[str],
        cited: bool = False,
    ) -> RecordGap | None:
        """Return why the record leaves one group uncovered, None when it covers it.

        Takes what :meth:`_is_covered` takes, which is this with the reason dropped.
        """
        if values:
            return None if len(values & quoted) >= self._values_needed(values) else RecordGap.VALUES
        if cited or (names and named.issuperset(names)):
            return None
        # No names either means a span of results whose declaration sits outside it, so there
        # is nothing at all to check the record against. Kept, on the same principle as
        # everything else here.
        return RecordGap.ACCOUNT if names else RecordGap.UNCHECKED

    def _excluded(self, messages: list[Message]) -> int:
        """Return how many messages are currently excluded, for tests and diagnostics."""
        return sum(
            1 for message in messages if message.additional_properties.get(EXCLUDED_KEY, False)
        )


class ForcedRecordRejected(Exception):
    """A host found a forced record call unusable and wants the record asked for again.

    Raise it from the ``forced_call_check`` given to :class:`ToolResultRecallMiddleware`, or
    from anything else that runs inside that middleware's ``call_next`` while a forced call
    is consumed. The middleware discards the call, sends the request again unforced, and
    asks for the record again on the next call, with recording left on. After
    :data:`MAX_REJECTED_RECORD_STREAK` consecutive rejections recall stops for the session.

    Args:
        reason: Why the call was rejected. Logged at WARNING for the operator and never sent
            to the model, so it should name the rule the call broke and its measure, for
            example ``"whitespace run of 16519 characters"``, and not quote the call's
            arguments, the model's text or user input, which the log would then carry.
    """

    def __init__(self, reason: str) -> None:
        """Store the reason."""
        super().__init__(reason)
        self.reason = reason


class _RecallRefused(Exception):
    """A provider refusal cannot authorize a compaction record."""


class _RecallTruncated(Exception):
    """A length-limited response contains no usable recall record."""


class _RecallTooLarge(Exception):
    """A recall call and its result cannot fit the next request together."""


@dataclass(frozen=True)
class _HostRecallPrompt:
    refresh: Callable[[list[Message]], bool]
    ordinary_budget: Callable[[], int | None]


HostBudget = int | Literal["full"] | None


def host_budget_limit(budget: int) -> HostBudget:
    """Read the ordinary request limit on the task that owns the middleware options."""
    prompt = _HOST_RECALL_PROMPT.get()
    if prompt is None:
        return None
    try:
        ordinary = prompt.ordinary_budget()
    except _RecallPromptFull:
        return "full"
    return budget if ordinary is None else ordinary


def host_over_budget(
    messages: list[Message], tokens: int, budget: int, ordinary: HostBudget
) -> bool:
    if ordinary is None:
        return tokens > budget
    if ordinary == "full":
        return True
    return included_token_count(_without_recall_prompt(messages)) > ordinary


_HOST_RECALL_PROMPT: ContextVar[_HostRecallPrompt | None] = ContextVar(
    "host_recall_prompt", default=None
)


class _RecallNoLongerDue(Exception):
    """Host exclusions retired the work a threshold-based ask was queued for."""


class _RecallPromptFull(Exception):
    """The ordinary request has no room even before adding a record."""


def _has_refusal(contents: Sequence[Content]) -> bool:
    return any(
        content.type == "text"
        and get_namespaced_value(
            content.additional_properties,
            "core",
            "model_output_kind",
            content.additional_properties.get("model_output_kind"),
        )
        == "refusal"
        for content in contents
    )


async def _buffer_recall_stream(
    source: ResponseStream[ChatResponseUpdate, ChatResponse[Any]],
    observe: Callable[[ChatResponse[Any]], bool],
    check: Callable[[ChatResponseUpdate], None] | None = None,
) -> tuple[ResponseStream[ChatResponseUpdate, ChatResponse[Any]], ChatResponse[Any]]:
    """Keep forced updates private until the response and its finalizer succeed.

    ``check`` sees each update of the source once, as it arrives; the replay is not checked.
    """
    buffered: list[ChatResponseUpdate] = []
    try:
        async for update in source:
            if check is not None:
                check(update)
            buffered.append(update)
        response = await source.get_final_response()
    finally:
        await source.close()
    if any(_has_refusal(update.contents) for update in buffered):
        raise _RecallRefused
    if observe(response) or _holds_reassembled_call(response, buffered):
        # Executors and history providers can assemble calls from updates independently.
        buffered = response.to_updates()

    async def updates():
        for update in buffered:
            yield update

    return ResponseStream(updates(), finalizer=lambda _: response), response


def _holds_reassembled_call(
    response: ChatResponse[Any], buffered: Sequence[ChatResponseUpdate]
) -> bool:
    """Return whether the response holds a call it put together from streamed fragments.

    Whoever reads those fragments again puts together a call of its own, and an occurrence id an
    executor gives that copy never reaches the response's, which is the one history saves.
    """
    streamed: dict[str, set[int]] = {}
    for update in buffered:
        for content in update.contents:
            if content.type == "function_call" and content.call_id:
                streamed.setdefault(content.call_id, set()).add(id(content))
    return any(
        content.type == "function_call"
        and content.call_id in streamed
        and id(content) not in streamed[content.call_id]
        for message in response.messages
        for content in message.contents
    )


def _is_recall_tool(tool: Any) -> bool:
    if isinstance(tool, FunctionTool):
        return tool.name == RECALL_TOOL_NAME
    if isinstance(tool, dict):
        spec: dict[str, Any] = cast(dict[str, Any], tool).get("function", tool)
        return spec.get("name") == RECALL_TOOL_NAME
    return callable(tool) and getattr(tool, "__name__", None) == RECALL_TOOL_NAME


def _target_feedback(results: Iterable[Mapping[str, object]]) -> str:
    """Keep only bounded identifier fields when history contributes to a user-role message."""
    limited = list(islice(results, _MAX_FEEDBACK_TARGETS))
    if not limited:
        return ""
    targets: list[dict[str, str]] = []
    for result in limited:
        fields: dict[str, str] = {}
        for key in ("tool", "call_id", "message_id"):
            value = result.get(key)
            if isinstance(value, str) and _FEEDBACK_ID.fullmatch(value):
                fields[key] = value
        if fields:
            targets.append(fields)
    if not targets:
        return _GENERAL_TARGET_FEEDBACK
    return _TARGET_FEEDBACK_PREFIX + json.dumps(targets) + ". " + _TARGET_FEEDBACK_GUIDANCE


def _restore_feedback(feedback: object) -> str:
    """Restore only package-generated retry guidance and validate saved target identifiers."""
    if not isinstance(feedback, str):
        return ""
    if not feedback.startswith(_TARGET_FEEDBACK_PREFIX):
        if feedback in (_GENERAL_TARGET_FEEDBACK, _REJECTED_RECORD_HINT) or (
            len(feedback) <= 4_096 and _SHORTER_RECORD_FEEDBACK.fullmatch(feedback)
        ):
            return feedback
        return ""
    suffix = ". " + _TARGET_FEEDBACK_GUIDANCE
    if len(feedback) <= 4_096 and feedback.endswith(suffix):
        try:
            targets = json.loads(
                feedback.removeprefix(_TARGET_FEEDBACK_PREFIX).removesuffix(suffix)
            )
        except (ValueError, RecursionError):
            return _GENERAL_TARGET_FEEDBACK
        if isinstance(targets, list) and all(
            isinstance(item, dict) for item in cast(list[object], targets)
        ):
            return _target_feedback(cast(list[dict[str, object]], targets))
    return _GENERAL_TARGET_FEEDBACK


#: Kept asks remembered at most: each normally goes with the next pass that folds its record.
_MAX_KEPT_ASKS: Final = 64
_MAX_RECORD_IDENTITY_CHARS: Final = 1024
#: Messages a forced reply may put before its record's call that a kept ask steps back over.
_MAX_ASK_LEAD: Final = 16
#: The forms :func:`_call_identity` writes.
_CALL_IDENTITY_PREFIXES: Final = ("occurrence:", "message:", "call:")


def _recall_prompt(text: str) -> Message:
    return as_compaction_context(
        Message("user", [text], additional_properties={RECALL_PROMPT_KEY: True})
    )


def _without_recall_prompt(messages: Sequence[Message]) -> list[Message]:
    return [
        message for message in messages if not message.additional_properties.get(RECALL_PROMPT_KEY)
    ]


def _mentions_tool_choice(error: BaseException) -> bool:
    """Match tool-choice diagnostics through explicit provider exception causes."""
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if "tool_choice" in str(current).lower():
            return True
        current = current.__cause__
    return False


class ToolResultRecallMiddleware(ChatMiddleware):
    """Force recall calls when phase 2 needs written records to anchor on.

    Serves one conversation. This middleware, its gate and the strategy it is paired with each
    hold that conversation's decisions on the instance, so an agent serving several sessions
    needs a stack per session. A second session reaching this middleware raises rather than
    inherit the first one's pending decision.

    Args:
        max_input_tokens: Ceiling the prompt must stay under, matching the strategy's.
        tokenizer: Token counter, matching the strategy's.

    Keyword Args:
        arm: Called immediately before the forced request, arming the recall tool for one
            call. The tool is inert otherwise, which is what stops the model producing a
            record on its own initiative -- it cannot be hidden, only disabled.
        disarm: Called on entry to every unpinned call, when the forced request fails, and by
            :meth:`forget_pending`, so a permission no forced call used cannot license an
            unpinned one. Pass
            :meth:`RecallGate.disarm`; ``None`` leaves such a permission armed.
        trigger_fraction: Fraction of the ceiling at which the record is forced. Comfortably
            below the strategy's fallback threshold, because the decision is made one call
            late -- see :meth:`process`. Defaults to :data:`DEFAULT_TRIGGER_FRACTION`, the
            same default as the strategy. Keep both values aligned when overriding it.
        repeat_records: Let the size trigger ask again after ``min_groups_before_repeat`` groups.
            **On by default.** Off, the size trigger asks only for the first record.
            ``max_groups_before_record`` and ``reforce`` can still ask for later records.
            Without those triggers, new tool results remain unrecorded and protected from
            fallback, so an ongoing conversation can outgrow its window.

            What on costs where one record is already complete: a second one is duplication,
            and duplication here is preserved, unshrinkable prompt: on a model whose records
            carry every value from every group, repeats measure as a small negative shrink.
            Pass ``False`` for such a model and a bounded conversation. Records still
            accumulate with this on and nothing here merges them; the composition's last-resort
            chain is what does.

            Repeating cannot be done by reading size alone: the size that fired the trigger
            does not go away when a record arrives,
            because the record is added to the conversation rather than subtracted from it. A
            trigger reading size alone would therefore pin every remaining call in the run.
            What re-arms it is new *material* -- see :meth:`_record_due` for the rule, which is
            stated there once and nowhere else.
        min_groups_before_repeat: New tool groups required for a repeat above the size
            trigger, four by default. Must be positive. One restores per-group repeats.
            Unlike ``max_groups_before_record``, this never forces below the trigger and
            does not override ``repeat_records=False`` or a pending re-force request.
        record_max_tokens: Cap put on the forced call's response, and on no other call.
            ``None`` leaves whatever cap the run already sets, so the record inherits the cap
            sized for an ordinary answer and a record asked to summarise everything has no
            bound of its own at all.
        record_instruction: Optional trailing user message on pinned recall requests only.
            Use ``DEFAULT_RECORD_INSTRUCTION`` or custom text. It is removed after the request
            and excluded from session state. Value-bearing records may need a much larger
            ``record_max_tokens`` and matching tool/strategy targets; no budget is scaled
            automatically. With ``None``, only retry feedback adds a message to a pinned call.
        supports_tool_choice: Set False for routes that cannot pin a tool. Recall uses a
            temporary trailing message with only the recall tool advertised. A tool_choice
            client rejection also selects this mode for the rest of the session.
        preserve_prompt_cache: Ask for a record without changing the request prefix. The
            call keeps the agent's own ``tools`` and ``tool_choice``, including on a re-ask.
            This lets providers with automatic or explicitly enabled prefix caching reuse
            the same tools and history. All recall modes put feedback in a trailing message.
            With every tool on offer the model may answer with another tool instead; the
            prompted mode's two-ignored-asks rule bounds that. Takes precedence over
            ``supports_tool_choice``.
        pending_record_share: On a prompt already over the sending budget, ask for a record
            when the unrecorded tool groups after the newest record that a record could release
            hold at least this share of the budget, and the rest of the prompt, plus
            ``record_max_tokens``, fits without them. A group in the record strategy's protected
            head, or one that cannot leave whole, is not counted, since no record releases it.
            A composed pass that raises over the budget does not stop that ask: it goes out over
            the budget. The size and group triggers stay off on a full prompt, since a record there
            is only an addition; this is the case where it is not. The record lets the
            strategy drop the groups it covers, and a group that leaves the fallback's anchored
            tail unrecorded is shed whole, values and all. Defaults to
            :data:`DEFAULT_PENDING_RECORD_SHARE`; ``None`` restores "no ask on a full prompt".
        max_groups_before_record: How many tool-call groups one record may be asked to cover
            before another is forced. ``None`` switches only this bound off; the size trigger
            and ``reforce`` still apply. It is a second trigger beside
            ``trigger_fraction`` rather than a replacement for it: whichever fires first
            forces the call. This bound can force repeated records independently of
            ``repeat_records``.

            It exists because coverage does not scale with how much there is to cover.
            Measured: gpt-5.6-luna's record covered two of six tool groups, and raising the
            response cap, raising the stated target and rewriting the prompt each left that
            unchanged. What was still within reach was asking each record for less, which is
            what this bounds. The strategy will now keep whatever a record does not cover, so
            an unbounded ask degrades into compacting almost nothing rather than into losing
            facts -- this is the parameter that buys the compaction back.

            **The count is an approximation, and the direction it errs in is chosen.** This
            middleware holds no reference to the strategy, so it cannot read
            ``keep_head_groups`` and cannot tell a group the strategy protects from one it
            would drop. It counts every non-recall tool-call group after the newest record,
            which over-counts by at most the number of tool groups inside the head -- usually
            none, since the head carries the task rather than tool work. Over-counting forces
            a record slightly early and costs an agent turn; under-counting would let a record
            be asked to cover more than the model will, which is the thing this prevents.
        reforce: Asked on the exit of every call this middleware did not pin, and consumed by
            the asking. True means the strategy has found tool groups its standing record does
            not cover and wants another record for them before its fallback runs, and this
            middleware then pins the next call whatever the other rules say. Wired to
            :meth:`ToolResultAnchoredSummarizationCompactionStrategy.take_reforce`, and the
            bound on how often it can say yes lives on that side; ``None`` leaves the strategy
            to preserve those groups without asking. Independent of ``repeat_records`` on
            purpose: that flag is switched off where a repeat on a complete record can only
            cost, and this asks only on a measured shortfall, so it cannot fire on the case the
            flag protects. :attr:`reforced_calls` counts the calls it pinned.
            Passing the strategy's bound ``take_reforce`` method also wires its composed wait
            to :meth:`record_due`, sharing the configured cadence without consuming requests.
        forced_call_check: Called with each update of a forced call's response, once, while
            this middleware consumes it and before the record is accepted: every update of
            a streamed response as it arrives, and the updates of a non-streaming response.
            Never called on a call this middleware did not force, and never on the stream
            it hands back. Raise :class:`ForcedRecordRejected` to discard the call and have
            the record asked for again; any other exception is a failed forced call, which
            stops recall. A host's own chat middleware runs outside this one, so a check
            placed there sees a record only after it was accepted, and its exception fails
            the run. ``None`` checks nothing.
        keep_record_ask: Keep a forced call's trailing ask on the calls after it. **Off by
            default**, which drops the ask once the call returns. On, an ask that a record
            answered is sent again on every later call, right before the record's call, so the
            next request extends the forced one exactly. A provider that reuses a cached prompt
            only up to where an earlier request ended needs this: without the ask, the next
            call matches no earlier request's end past its tools. The ask goes once the record's
            call is no longer sent, which only happens in a pass that already changed the
            prompt there. It is sent after the pass, so its tokens, typically a few dozen, are
            not measured against the budget. It is kept in :meth:`session_state`, so a later
            turn sends it too. Off, no ask is sent, including one restored from a snapshot
            written with it on. A release that predates this setting reads such a snapshot
            without the asks: its next call misses the cache as it would have anyway, and
            nothing else changes, so the snapshot version is not raised for them.
    """

    def __init__(
        self,
        *,
        max_input_tokens: int,
        tokenizer: TokenizerProtocol,
        arm: Callable[[], None],
        disarm: Callable[[], None] | None = None,
        trigger_fraction: float = DEFAULT_TRIGGER_FRACTION,
        record_max_tokens: int | None = DEFAULT_RECORD_MAX_TOKENS,
        record_instruction: str | None = None,
        max_groups_before_record: int | None = None,
        min_groups_before_repeat: int = 4,
        repeat_records: bool = True,
        reforce: Callable[[], bool] | None = None,
        forced_call_timeout_seconds: float | None = None,
        supports_tool_choice: bool = True,
        preserve_prompt_cache: bool = False,
        pending_record_share: float | None = DEFAULT_PENDING_RECORD_SHARE,
        forced_call_check: Callable[[ChatResponseUpdate], None] | None = None,
        keep_record_ask: bool = False,
    ) -> None:
        """Validate and store the configuration.

        Raises:
            ValueError: If a bound is out of range.
        """
        if max_input_tokens <= 0:
            raise ValueError("max_input_tokens must be positive.")
        if pending_record_share is not None and not 0.0 < pending_record_share <= 1.0:
            raise ValueError("pending_record_share must be in (0.0, 1.0], or None to turn it off.")
        if not 0.0 < trigger_fraction <= 1.0:
            raise ValueError("trigger_fraction must be in (0.0, 1.0].")
        if record_max_tokens is not None and record_max_tokens <= 0:
            raise ValueError(
                "record_max_tokens must be positive, or None to leave the run's cap in place."
            )
        if max_groups_before_record is not None and max_groups_before_record <= 0:
            raise ValueError(
                "max_groups_before_record must be positive, or None to leave the bound off. "
                "Zero groups per record is a record forced on every call, which is not a bound."
            )
        if min_groups_before_repeat <= 0:
            raise ValueError("min_groups_before_repeat must be positive.")
        self.max_input_tokens = max_input_tokens
        self.tokenizer = tokenizer
        if forced_call_timeout_seconds is not None and (
            isinstance(forced_call_timeout_seconds, bool)
            or not isfinite(forced_call_timeout_seconds)
            or forced_call_timeout_seconds <= 0
        ):
            raise ValueError("forced_call_timeout_seconds must be positive and finite.")
        self.forced_call_timeout_seconds = forced_call_timeout_seconds
        self.supports_tool_choice = supports_tool_choice
        self.preserve_prompt_cache = preserve_prompt_cache
        self.pending_record_share = pending_record_share
        self.forced_call_check = forced_call_check
        self.keep_record_ask = keep_record_ask
        #: Each kept ask's text, and how many messages of its forced reply came before the
        #: record's call, by the identity of the record call that answered it.
        self._kept_asks: dict[str, tuple[str, int]] = {}
        #: The record strategy's protected head, in groups: the over-budget relief credits no
        #: group there. Set by the strategy's ``bind_recall``, or from the strategy a call
        #: carries; 0 credits every position.
        self.record_head_groups = 0
        self.refetchable_tools: frozenset[str] = frozenset()
        self._feedback = ""
        self.arm = arm
        self.disarm = disarm
        self.trigger_fraction = trigger_fraction
        self.record_max_tokens = record_max_tokens
        self.record_instruction = record_instruction
        self.max_groups_before_record = max_groups_before_record
        self.min_groups_before_repeat = min_groups_before_repeat
        self.repeat_records = repeat_records
        self.reforce = reforce
        self.reforce_feedback: Callable[[list[Message]], str] | None = None
        self._defer_reforce: Callable[[bool], None] | None = None
        self._capture_value_targets: Callable[[list[Message]], None] | None = None
        self._force_next = False
        self._reforce_next = False
        self._forced = 0
        self._reforced = 0
        self._records_forced = 0
        self._records_volunteered = 0
        self._records_truncated = 0
        self._last_record = ""
        self._model_record_seen = False
        self._awaiting_record = False
        self._pin_disabled = False
        self._ignored_streak = 0
        self._value_free_streak = 0
        self._value_records: set[str] = set()
        self._pin_disabled_reason: str | None = None
        self._ignored_forced_calls = 0
        self._failed_forced_calls = 0
        self._rejected_forced_calls = 0
        self._rejected_streak = 0
        self._session_id: str | None = None
        if isinstance(reforce, MethodType) and isinstance(
            reforce.__self__, ToolResultAnchoredSummarizationCompactionStrategy
        ):
            reforce.__self__.bind_recall(self)

    def session_state(self) -> dict[str, Any]:
        """Return JSON-safe behavioral state for session persistence."""
        return {
            "force_next": self._force_next,
            "reforce_next": self._reforce_next,
            "awaiting_record": self._awaiting_record,
            "last_record": self._last_record,
            "model_record_seen": self._model_record_seen,
            "pin_disabled": self._pin_disabled,
            "ignored_streak": self._ignored_streak,
            "value_free_streak": self._value_free_streak,
            "rejected_streak": self._rejected_streak,
            "value_records": sorted(self._value_records),
            "pin_disabled_reason": self._pin_disabled_reason,
            "feedback": self._feedback,
            "kept_asks": [
                [identity, text, lead] for identity, (text, lead) in self._kept_asks.items()
            ],
        }

    def restore_session_state(self, data: dict[str, Any]) -> None:
        """Replace behavioral state with a snapshot from :meth:`session_state`."""
        self._force_next = data["force_next"]
        self._reforce_next = data["reforce_next"]
        self._awaiting_record = data["awaiting_record"]
        self._last_record = data["last_record"]
        self._model_record_seen = data.get("model_record_seen", bool(self._last_record))
        self._pin_disabled = data.get("pin_disabled", False)
        self._ignored_streak = data.get("ignored_streak", 0)
        self._value_free_streak = data.get("value_free_streak", 0)
        self._rejected_streak = data.get("rejected_streak", 0)
        self._value_records = set(data.get("value_records", []))
        self._pin_disabled_reason = data.get("pin_disabled_reason")
        self._feedback = _restore_feedback(data.get("feedback", ""))
        self._kept_asks = {}
        saved = data.get("kept_asks", [])
        for entry in cast(list[object], saved if isinstance(saved, list) else [])[-_MAX_KEPT_ASKS:]:
            if not isinstance(entry, list) or len(cast(list[object], entry)) not in (2, 3):
                continue
            identity, text, *rest = cast(list[object], entry)
            lead = rest[0] if rest else 0
            if (
                isinstance(identity, str)
                and len(identity) <= _MAX_RECORD_IDENTITY_CHARS
                and identity.startswith(_CALL_IDENTITY_PREFIXES)
                and identity not in _CALL_IDENTITY_PREFIXES
                and self._is_own_ask(text)
                and type(lead) is int
                and 0 <= lead <= _MAX_ASK_LEAD
            ):
                self._kept_asks[identity] = (cast(str, text), lead)

    def _is_own_ask(self, text: object) -> bool:
        """Return whether ``text`` is an ask this middleware could have sent."""
        if not isinstance(text, str) or not text:
            return False
        if _restore_feedback(text) == text:
            return True
        for instruction in (self.record_instruction, _RECALL_INSTRUCTION):
            if not instruction:
                continue
            if text == instruction:
                return True
            feedback = text.removeprefix(f"{instruction}\n\n")
            if feedback != text and feedback and _restore_feedback(feedback) == feedback:
                return True
        return False

    def _keep_ask(self, identity: str, text: str, lead: int) -> None:
        self._kept_asks.pop(identity, None)
        self._kept_asks[identity] = (text, min(lead, _MAX_ASK_LEAD))
        while len(self._kept_asks) > _MAX_KEPT_ASKS:
            del self._kept_asks[next(iter(self._kept_asks))]

    def _insert_kept_asks(self, messages: list[Message]) -> bool:
        """Send each kept ask before its record's call; forget one whose call is not sent.

        A record is found among the model's own recall calls only, in assistant messages, so
        neither a lookup that reuses the record's call id nor a call a user or host message
        carries is ever an anchor. An ask is kept under the identity its call had when the forced
        reply was read; the framework can give the call its occurrence id only afterwards, so
        any form the call's identity takes (occurrence, stable message id and position, or call
        id) matches, and the ask moves to the call's current identity. A key that more than
        one sent recall call matches, as a reused call id can, anchors nothing and is
        forgotten. The ask goes before the messages of the forced reply that came before the
        record's call, such as a separate reasoning message, as it did on the forced request.
        """
        if not self.keep_record_ask or not self._kept_asks:
            return False
        found: dict[str, list[tuple[int, str]]] = {}
        for index, message in enumerate(messages):
            if message.role != "assistant" or message.additional_properties.get(
                EXCLUDED_KEY, False
            ):
                continue
            for position, content in enumerate(message.contents):
                if content.type != "function_call" or content.name != RECALL_TOOL_NAME:
                    continue
                identity = _call_identity(message, position)
                for key in _identity_forms(message, position) & self._kept_asks.keys():
                    found.setdefault(key, []).append((index, identity))
        kept: dict[str, tuple[str, int]] = {}
        anchors: dict[int, str] = {}
        for key, (text, lead) in self._kept_asks.items():
            hits = found.get(key, [])
            if len(hits) != 1:
                continue
            index, identity = hits[0]
            start = _reply_start(messages, index, lead)
            if start in anchors:
                continue
            kept[identity] = (text, lead)
            anchors[start] = text
        self._kept_asks = kept
        for index in sorted(anchors, reverse=True):
            messages.insert(index, _recall_prompt(anchors[index]))
        return bool(anchors)

    def forget_pending(self) -> None:
        """Drop the decision to force a record on the next call.

        The decision is taken on one call and applied to the next, which makes it part of the
        conversation rather than of this object: a decision taken while the conversation was
        being seeded would fire on the first question asked of the snapshot and on none of the
        others, so that one probe would carry a prompt the rest do not. Restoring the snapshot
        has to restore this too.

        The outstanding ask goes with it, and for the same reason. A restore rewinds the
        conversation past the forced call, so the record that call was writing is not in the
        state being restored to; leaving the middleware waiting for it would suppress the next
        ask on the evidence of a turn that no longer exists.

        It also releases the session this middleware is bound to, so the restored conversation
        may continue under a session of its own, and disarms the recall tool.
        """
        self._force_next = False
        self._reforce_next = False
        self._awaiting_record = False
        self._session_id = None
        self._feedback = ""
        if self.disarm is not None:
            self.disarm()

    def _bind_session(self, context: ChatContext) -> None:
        if context.session is not None:
            self._bind_session_id(context.session.session_id)

    def _bind_session_id(self, session_id: str) -> None:
        """Bind to the first session seen, and refuse any other.

        Raises:
            RuntimeError: If the call belongs to a different session than earlier calls did.
        """
        if self._session_id is None:
            self._session_id = session_id
        elif session_id != self._session_id:
            raise RuntimeError(
                f"ToolResultRecallMiddleware is bound to session {self._session_id!r} and was "
                f"called for session {session_id!r}. Build the middleware, its RecallGate and "
                "its strategy once per session."
            )

    @property
    def forced_calls(self) -> int:
        """How many times the recall tool was forced. Zero means phase 1 never fired."""
        return self._forced

    @property
    def reforced_calls(self) -> int:
        """Forced calls made at the strategy's request, for groups its standing record missed.

        A subset of :attr:`forced_calls`, and layer one's count: each is one pinned call spent
        asking for a record aimed at the groups the last one failed to cover. Zero on a run
        whose records were complete, which is what makes the flag readable -- it appears only
        where a shortfall was measured. Counted when the call is pinned rather than when the
        ask is taken, so an ask a restored snapshot discarded is not reported as a call made.
        """
        return self._reforced

    @property
    def records_forced(self) -> int:
        """Records attributed to this middleware's pinned or prompt-based recall requests."""
        return self._records_forced

    @property
    def records_volunteered(self) -> int:
        """Records the model produced without being pinned.

        Not a success. A turn's pinned ``tool_choice`` applies only to its first call, so on
        the follow-up after a tool result the model may call any registered tool. A record
        arriving that way is the model choosing to, which is not something a strategy can rely
        on, and reporting it as though the design had worked would be the difference between a
        mechanism and a coincidence.
        """
        return self._records_volunteered

    @property
    def records_truncated(self) -> int:
        """Forced responses cut short at the cap, including unusable recall arguments.

        Parseable nonblank values can still form a partial record; coverage checks determine
        what it permits removing. Unusable responses leave a shorter recall request pending.
        """
        return self._records_truncated

    @property
    def pin_disabled(self) -> bool:
        """Whether tool-choice pinning stopped; unsupported routes may still request recall."""
        return self._pin_disabled

    @property
    def recall_disabled(self) -> bool:
        """Whether both pinned and prompt-based recall have stopped for this session."""
        return self._pin_disabled and self._pin_disabled_reason not in _PROMPTED_REASONS

    @property
    def recall_unanswered(self) -> bool:
        """Whether the provider cannot pin the recall call and the model has written no record.

        Prompt-based recall still runs then, and two ignored asks stop it. Until the model
        writes one record, nothing shows that it will; a record the package wrote in place of
        results shows nothing either. False where the host chose the prompted
        ask (``prompt_cache``): that is a setting, not a provider that cannot be made to call.
        """
        return (
            self._pin_disabled
            and self._pin_disabled_reason == PIN_REASON_UNSUPPORTED
            and not self._model_record_seen
        )

    def _observe_model_record(self, messages: list[Message], index: int | None = None) -> None:
        if index is None:
            index = find_record_index(messages)
        if index is not None:
            record = messages[index]
            if not _is_written_record(record) or stands_in([record]):
                self._model_record_seen = True

    @property
    def pin_disabled_reason(self) -> str | None:
        """Why pinning stopped: unsupported, prompt_cache, ignored, failed, value_free, rejected.

        ``None`` while the session still pins. ``unsupported`` and ``prompt_cache`` leave
        prompt-based recall running; the others stop recall.
        """
        return self._pin_disabled_reason

    @property
    def value_free_record_streak(self) -> int:
        """Consecutive refused/blank recall responses or records quoting no target value."""
        return self._value_free_streak

    def _observe_record_values(self, identity: str | None, has_values: bool) -> None:
        if identity in self._value_records or self.recall_disabled:
            return
        if identity is not None:
            self._value_records.add(identity)
        self._value_free_streak = 0 if has_values else self._value_free_streak + 1
        if self._value_free_streak >= 2:
            self._disable_pin("value_free")

    @property
    def ignored_forced_calls(self) -> int:
        """Completed forced responses without a recall tool call, excluding truncated ones."""
        return self._ignored_forced_calls

    @property
    def failed_forced_calls(self) -> int:
        """Failed recall attempts that triggered an ordinary retry, excluding rejected pins."""
        return self._failed_forced_calls

    @property
    def rejected_forced_calls(self) -> int:
        """Forced calls discarded because :class:`ForcedRecordRejected` was raised."""
        return self._rejected_forced_calls

    @property
    def rejected_record_streak(self) -> int:
        """Consecutive rejected forced calls; a record that passes every check resets it."""
        return self._rejected_streak

    def _disable_pin(
        self,
        reason: str,
        *,
        response: ChatResponse[Any] | None = None,
        error: Exception | None = None,
    ) -> None:
        if not self._pin_disabled or self._pin_disabled_reason != reason:
            detail = ""
            if response is not None:
                kinds = {
                    content.type for message in response.messages for content in message.contents
                }
                outcome = (
                    "+".join(
                        label
                        for kind, label in (("function_call", "other_tool"), ("text", "text"))
                        if kind in kinds
                    )
                    or "other_or_empty"
                )
                mode = "prompted" if self._pin_disabled else "pinned"
                detail = f" (mode={mode}, response={outcome})"
            # A configured prompted ask is not a failure, so it is not a warning.
            logger.log(
                logging.INFO if reason == PIN_REASON_PROMPT_CACHE else logging.WARNING,
                "Recall pin disabled for session %s: %s%s",
                self._session_id,
                reason,
                detail,
                exc_info=error,
            )
        self._pin_disabled = True
        self._pin_disabled_reason = reason
        if reason in _PROMPTED_REASONS:
            return
        self._force_next = False
        self._reforce_next = False
        self._awaiting_record = False
        if self.disarm is not None:
            self.disarm()

    def _ask_text(self) -> str | None:
        """Keep instructions and retry feedback in a single request-only message."""
        instruction = _RECALL_INSTRUCTION if self._pin_disabled else self.record_instruction
        if self._feedback:
            return f"{instruction}\n\n{self._feedback}" if instruction else self._feedback
        return instruction

    def _forced_options(self, original: Mapping[str, Any]) -> dict[str, Any]:
        options = dict(original)
        if self.preserve_prompt_cache:
            # Only the response cap changes; it is not part of any provider's cache key.
            if self.record_max_tokens is not None:
                options["max_tokens"] = self.record_max_tokens
            return options
        if self._pin_disabled:
            options["tool_choice"] = "auto"
            options["tools"] = [tool for tool in request_tools(original) if _is_recall_tool(tool)]
        else:
            options["tool_choice"] = {
                "mode": "required",
                "required_function_name": RECALL_TOOL_NAME,
            }
        if self.record_max_tokens is not None:
            options["max_tokens"] = self.record_max_tokens
        return options

    def _observe_forced(self, response: ChatResponse[Any]) -> bool:
        if any(_has_refusal(message.contents) for message in response.messages):
            raise _RecallRefused
        truncated = response.finish_reason == "length"
        if truncated:
            self._records_truncated += 1
        normalized = False
        first_values: str | None = None
        for message in response.messages:
            for content in message.contents:
                if content.type != "function_call" or content.name != RECALL_TOOL_NAME:
                    continue
                arguments = content.arguments
                if isinstance(arguments, str):
                    try:
                        arguments = json.loads(arguments)
                    except ValueError:
                        if truncated:
                            raise _RecallTruncated from None
                        raise
                if not isinstance(arguments, dict):
                    if truncated:
                        raise _RecallTruncated
                    raise ValueError("Forced recall requires a JSON object with string values.")
                arguments = cast(dict[str, Any], arguments)
                values = arguments.get("values")
                if isinstance(values, (list, dict)):
                    values = (
                        "\n".join(
                            item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
                            for item in cast(list[Any], values)
                        )
                        if isinstance(values, list)
                        else json.dumps(values, ensure_ascii=False)
                        if values
                        else ""
                    )
                    content.arguments = {**arguments, "values": values}
                    normalized = True
                if not isinstance(values, str):
                    if truncated:
                        raise _RecallTruncated
                    raise ValueError("Forced recall requires a JSON object with string values.")
                if truncated and not values.strip():
                    raise _RecallTruncated
                if first_values is None:
                    first_values = values
        if truncated and first_values is None:
            raise _RecallTruncated
        if first_values is not None and not first_values.strip():
            # A forced response is observed once; blank calls never become record anchors.
            self._observe_record_values(None, False)
        if any(
            content.type == "function_call" and content.name == RECALL_TOOL_NAME
            for message in response.messages
            for content in message.contents
        ):
            self._ignored_streak = 0
        else:
            self._ignored_forced_calls += 1
            self._ignored_streak += 1
            if self._ignored_streak >= 2:
                self._disable_pin("ignored", response=response)
        return normalized

    async def process(
        self,
        context: ChatContext,
        call_next: Callable[[], Awaitable[None]],
        *,
        request_budget: Callable[[], int] | None = None,
    ) -> None:
        """Request a recall record after loaded history triggers recall.

        Unsupported tool_choice falls back to a temporary trailing message and one tool.
        Two consecutive ignored requests, refusals or value-free records stop recall.
        Refusals and unusable length-limited records retry once with the original options.
        An ask whose pass leaves the prompt over the sending budget is not sent: the call goes
        out once, with the original options.
        Truncation leaves a shorter recall request pending; other failures stop recall immediately.
        A forced call rejected with :class:`ForcedRecordRejected` is discarded the same way and
        asked for again on the next call, until :data:`MAX_REJECTED_RECORD_STREAK` in a row
        stop recall.
        Forced streams are buffered so failed updates cannot escape into that retry.
        Cancellation propagates and leaves the pending ask available for a later request.
        """
        self._bind_session(context)
        cleaned = _without_recall_prompt(context.messages)
        if isinstance(context.messages, list):
            context.messages[:] = cleaned
        else:
            context.messages = cleaned
        if not self._pin_disabled:
            if self.preserve_prompt_cache:
                self._disable_pin(PIN_REASON_PROMPT_CACHE)
            elif not self.supports_tool_choice:
                self._disable_pin(PIN_REASON_UNSUPPORTED)
        original_options = context.options
        available = original_options or {}
        choice = available.get("tool_choice")
        can_call_tools = (
            any(_is_recall_tool(tool) for tool in request_tools(available))
            and choice != "none"
            and not (
                isinstance(choice, dict) and cast(dict[str, Any], choice).get("mode") == "none"
            )
        )
        deferred = self._force_next and not self.recall_disabled and not can_call_tools
        forced_this_call = self._force_next and not self.recall_disabled and can_call_tools
        reforced_this_call = forced_this_call and self._reforce_next
        refused_this_call = False
        truncated_this_call = False
        original_messages = list(context.messages)
        original_kwargs = dict(context.kwargs)
        if not forced_this_call and self.disarm is not None:
            self.disarm()
        if forced_this_call:
            if self._capture_value_targets is not None:
                self._capture_value_targets(list(context.messages))
            self.arm()
            context.options = self._forced_options(available)
            self._force_next = False
            self._forced += 1
            if self._reforce_next:
                self._reforce_next = False
                self._reforced += 1

        from ._composed import (
            CompactionBudgetExceeded,
            ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
        )

        strategy = context.kwargs.get(
            "compaction_strategy", getattr(context.client, "compaction_strategy", None)
        )
        if isinstance(strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy):
            self.refetchable_tools = strategy.tool_results.refetchable_tools
            self.record_head_groups = strategy.tool_results.keep_head_groups
        elif isinstance(strategy, ToolResultAnchoredSummarizationCompactionStrategy):
            self.refetchable_tools = strategy.refetchable_tools
            self.record_head_groups = strategy.keep_head_groups
        prompt: Message | None = None
        outgoing: list[Message] | None = None
        # Whether the attempt going out asks for a record, and whether one was stopped unsent.
        asking = forced_this_call
        unsent = False
        # The ask the last attempt sent, the identity of the record call that answered it, and
        # whether the list of the call going out carries kept asks.
        sent_ask: str | None = None
        answering_record: tuple[str, int] | None = None
        kept_sent = False

        def refresh_feedback(messages: list[Message]) -> bool:
            nonlocal sent_ask
            if not (asking and reforced_this_call and self.reforce_feedback is not None):
                return False
            if self._feedback and not (
                self._feedback.startswith(_TARGET_FEEDBACK_PREFIX)
                or self._feedback == _GENERAL_TARGET_FEEDBACK
            ):
                return False
            feedback = self.reforce_feedback(messages)
            if not feedback:
                raise _RecallNoLongerDue
            if feedback == self._feedback:
                return False
            self._feedback = feedback
            sent_ask = self._ask_text()
            for message in messages:
                if message.additional_properties.get(RECALL_PROMPT_KEY):
                    message.contents = [Content.from_text(sent_ask or "")]
                    annotate_token_counts(
                        [message], tokenizer=self.tokenizer, force_retokenize=True
                    )
                    return True
            return False

        async def compact(messages: list[Message]) -> bool:
            nonlocal kept_sent
            token = _HOST_RECALL_PROMPT.set(
                _HostRecallPrompt(refresh_host_targets, ordinary_budget) if asking else None
            )
            try:
                changed = await compact_pass(messages)
            finally:
                _HOST_RECALL_PROMPT.reset(token)
            kept_sent = self._insert_kept_asks(messages)
            return kept_sent or changed

        async def compact_pass(messages: list[Message]) -> bool:
            nonlocal outgoing, unsent
            outgoing = messages
            original_contents = {id(message.contents): message.contents for message in messages}
            if forced_this_call and self._capture_value_targets is not None:
                self._capture_value_targets(messages)
            # History providers can load retained asks after middleware entry.
            messages[:] = _without_recall_prompt(messages)
            if prompt is not None:
                messages.append(prompt)
            try:
                if isinstance(
                    strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
                ):
                    changed = await strategy.compact_before(messages, options=context.options or {})
                elif strategy is not None:
                    changed = await cast(Callable[[list[Message]], Awaitable[bool]], strategy)(
                        messages
                    )
                else:
                    changed = False
            except CompactionBudgetExceeded:
                if not asking:
                    raise
                # Over the budget without the ask as well: a full prompt, so the ask waits. Over
                # only with it: the refusal stays the failure it was. Over because of pending tool
                # groups a record would release: the ask goes out over the budget, since the
                # record is what brings the prompt back (``pending_record_share``).
                unsent = True
                relief = check_record_budget([])
                unsent = False
                if relief:
                    return True
                raise
            finally:
                attribute_compaction_context(messages, original_contents)
            if asking:
                # The ask was due before this pass; a prompt it leaves full fits no record, so
                # the request is not sent at all.
                unsent = True
                check_record_budget([])
                unsent = False
            return changed

        inherit_strategy_settings(compact, strategy)
        context.kwargs = {**context.kwargs, "compaction_strategy": compact}
        if isinstance(strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy):
            if request_budget is None:

                def sending_budget() -> int:
                    return strategy.sending_budget(context.options or {})

                request_budget = sending_budget

        def refresh_host_targets(messages: list[Message]) -> bool:
            nonlocal unsent
            if not any(is_host_excluded(m) for m in messages):
                return False
            unsent = True
            changed = refresh_feedback(messages)
            history = _without_recall_prompt(messages)
            if not reforced_this_call and not self._feedback:
                budget = ordinary_budget()
                record = find_record_index(history)
                if budget is not None and included_token_count(history) >= budget:
                    due = bool(self._pending_relief(history, record, budget))
                else:
                    due = self._trigger_due(history, record, max_input_tokens=budget)
                if not due:
                    raise _RecallNoLongerDue
            if self._capture_value_targets is not None:
                self._capture_value_targets(history)
            unsent = False
            return changed

        def ordinary_budget() -> int | None:
            forced_options = context.options
            try:
                context.options = original_options
                return request_budget() if request_budget is not None else None
            except CompactionBudgetExceeded:
                raise _RecallPromptFull from None
            finally:
                context.options = forced_options

        def check_record_budget(additions: list[Message]) -> int:
            """Raise when the record would not fit; return the over-budget credit it applied."""
            if outgoing is None or request_budget is None:
                return 0
            history = _without_recall_prompt(outgoing)
            projected = history + additions
            annotate_token_counts(projected, tokenizer=self.tokenizer)
            budget = ordinary_budget()
            if budget is None:
                return 0
            # Over the budget, credit what the record lets the strategy drop: the ask was made
            # for exactly that (see ``pending_record_share``). Under it, nothing changes.
            relief = 0
            if included_token_count(history) >= budget:
                relief = self._pending_relief(history, find_record_index(history), budget)
            if additions and included_token_count(projected) - relief <= budget:
                return relief
            if included_token_count(history) - relief >= budget:
                raise _RecallPromptFull
            if additions:
                raise _RecallTooLarge
            return relief

        def observe(response: ChatResponse[Any]) -> bool:
            nonlocal answering_record
            try:
                normalized = self._observe_forced(response)
            except _RecallTruncated:
                check_record_budget([])
                raise
            calls = [
                content
                for message in response.messages
                for content in message.contents
                if content.type == "function_call" and content.name == RECALL_TOOL_NAME
            ]
            answering_record = next(
                (
                    (_call_identity(message, position), lead)
                    for lead, message in enumerate(response.messages)
                    for position, content in enumerate(message.contents)
                    if content.type == "function_call" and content.name == RECALL_TOOL_NAME
                ),
                None,
            )
            if calls and request_budget is not None and outgoing is not None:
                results: list[Content] = []
                for content in calls:
                    if not content.call_id:
                        raise ValueError("Forced recall requires a call id.")
                    arguments = content.arguments
                    if isinstance(arguments, str):
                        arguments = json.loads(arguments)
                    values = cast(dict[str, Any], arguments)["values"]
                    results.append(
                        Content.from_function_result(
                            call_id=content.call_id, result=make_recall_tool()(values)
                        )
                    )
                check_record_budget([*response.messages, Message("tool", results)])
            if calls:
                # Only a record that passed every check ends a run of rejections: an ignored
                # call or a record the budget turned away is none, and resetting on either
                # would let it alternate with rejections unbounded.
                self._rejected_streak = 0
            return normalized

        def restore_request() -> None:
            nonlocal asking
            asking = False
            context.options = original_options
            context.messages = list(original_messages)
            context.kwargs = {**original_kwargs, "compaction_strategy": compact}
            context.result = None

        async def attempt() -> None:
            nonlocal prompt, sent_ask, answering_record, kept_sent
            instruction = self._ask_text()
            prompt = (
                _recall_prompt(instruction)
                if forced_this_call and instruction is not None
                else None
            )
            sent_ask = instruction if prompt is not None else None
            answering_record = None
            kept_sent = False
            if prompt is not None or (forced_this_call and strategy is not None):
                context.messages = list(original_messages)
                if prompt is not None and self._pin_disabled:
                    context.messages.append(prompt)
            sent_messages = context.messages
            try:
                await call_next()
                if not forced_this_call:
                    clean_when_streamed(sent_messages)
                if forced_this_call:
                    if isinstance(context.result, ResponseStream):
                        context.result, _ = await _buffer_recall_stream(
                            context.result, observe, self.forced_call_check
                        )
                    elif isinstance(context.result, ChatResponse):
                        if self.forced_call_check is not None:
                            for update in context.result.to_updates():
                                self.forced_call_check(update)
                        observe(context.result)
            finally:
                if prompt is not None or kept_sent:
                    clean_sent(sent_messages)
                prompt = None

        def clean_sent(sent_messages: Sequence[Message]) -> None:
            # Downstream reconciliation can retain the sent list after this call.
            if (
                outgoing is not None
                and outgoing is not sent_messages
                and outgoing is not context.messages
            ):
                outgoing[:] = _without_recall_prompt(outgoing)
            if isinstance(sent_messages, list) and sent_messages is not context.messages:
                sent_messages[:] = _without_recall_prompt(sent_messages)
            cleaned = _without_recall_prompt(context.messages)
            if isinstance(context.messages, list):
                context.messages[:] = cleaned
            else:
                context.messages = cleaned

        def clean_when_streamed(sent_messages: Sequence[Message]) -> None:
            """Clean again once a stream ends, for a client that compacts while it streams."""
            if not isinstance(context.result, ResponseStream):
                return

            def clean() -> None:
                if kept_sent:
                    clean_sent(sent_messages)

            context.result.with_cleanup_hook(clean)

        async def resend() -> None:
            """Send the request as it was handed, after a forced attempt was discarded."""
            nonlocal kept_sent
            kept_sent = False
            sent_messages = context.messages
            try:
                await call_next()
                clean_when_streamed(sent_messages)
            finally:
                if kept_sent:
                    clean_sent(sent_messages)

        async def validated_attempt() -> None:
            if not forced_this_call:
                await attempt()
                return
            restore = recall_checkpoint(original_messages) if strategy is not None else None
            await run_with_deferred_persistence(attempt, restore=restore)

        async def attempt_with_fallback() -> None:
            nonlocal asking
            try:
                await validated_attempt()
            except ChatClientException as exc:
                if not forced_this_call or self._pin_disabled or not _mentions_tool_choice(exc):
                    raise
                self._disable_pin(PIN_REASON_UNSUPPORTED)
                restore_request()
                asking = True
                context.options = self._forced_options(available)
                self.arm()
                await validated_attempt()

        try:
            if forced_this_call and self.forced_call_timeout_seconds is not None:
                async with asyncio.timeout(self.forced_call_timeout_seconds):
                    await attempt_with_fallback()
            else:
                await attempt_with_fallback()
            if self.keep_record_ask and sent_ask is not None and answering_record is not None:
                self._keep_ask(answering_record[0], sent_ask, answering_record[1])
        except (MiddlewareFailure, MiddlewareTermination):
            if forced_this_call:
                self._requeue_forced(reforced=reforced_this_call)
            raise
        except _RecallNoLongerDue:
            self._forced -= 1
            if reforced_this_call:
                self._reforced -= 1
            forced_this_call = False
            if self.disarm is not None:
                self.disarm()
            restore_request()
            await resend()
        except (_RecallTruncated, _RecallTooLarge) as exc:
            truncated_this_call = True
            self._force_next = True
            self._reforce_next = reforced_this_call
            self._awaiting_record = False
            self._ignored_streak = 0
            self._feedback = (
                _OVERSIZED_RECORD_HINT
                if isinstance(exc, _RecallTooLarge)
                else _TRUNCATED_RECORD_HINT
            ) + (
                f", targeting at most {max(1, self.record_max_tokens // 4):,} tokens."
                if self.record_max_tokens is not None
                else "."
            )
            if self.disarm is not None:
                self.disarm()
            restore_request()
            await resend()
        except ForcedRecordRejected as exc:
            if not forced_this_call:
                raise
            self._rejected_forced_calls += 1
            self._rejected_streak += 1
            self._ignored_streak = 0
            if self._rejected_streak >= MAX_REJECTED_RECORD_STREAK:
                self._disable_pin("rejected", error=exc)
            else:
                logger.warning(
                    "Forced record rejected for session %s (%d in a row): %s",
                    self._session_id,
                    self._rejected_streak,
                    exc.reason,
                )
                truncated_this_call = True
                self._force_next = True
                self._reforce_next = reforced_this_call
                self._awaiting_record = False
                self._feedback = _REJECTED_RECORD_HINT
                if self.disarm is not None:
                    self.disarm()
            restore_request()
            await resend()
        except (_RecallRefused, _RecallPromptFull) as exc:
            refused_this_call = True
            self._ignored_streak = 0
            self._feedback = ""
            if isinstance(exc, _RecallRefused):
                self._failed_forced_calls += 1
                self._observe_record_values(None, False)
            elif self._defer_reforce is not None:
                self._defer_reforce(reforced_this_call)
            if unsent:
                self._forced -= 1
                if reforced_this_call:
                    self._reforced -= 1
            if self.disarm is not None:
                self.disarm()
            restore_request()
            await resend()
        except Exception as exc:
            if not forced_this_call:
                raise
            self._failed_forced_calls += 1
            self._disable_pin("failed", error=exc)
            restore_request()
            await resend()
        except BaseException:
            if forced_this_call:
                self._requeue_forced(reforced=reforced_this_call)
            raise
        finally:
            if forced_this_call:
                context.options = original_options
            if context.kwargs.get("compaction_strategy") is compact:
                if "compaction_strategy" in original_kwargs:
                    context.kwargs["compaction_strategy"] = original_kwargs["compaction_strategy"]
                else:
                    context.kwargs.pop("compaction_strategy")

        messages = list(
            outgoing if request_budget is not None and outgoing is not None else context.messages
        )
        record_index = find_record_index(messages) if messages else None
        # Each record is counted once, when its identity first appears as the newest, so a
        # record that stays visible for many calls counts once and a repeat counts again. Read
        # on the way out: before the pipeline runs, context.messages holds only the new turn.
        newest = _newest_record_identity(messages) if record_index is not None else ""
        if newest and newest != self._last_record:
            self._last_record = newest
            self._observe_model_record(messages, record_index)
            # Attributed to the ask, not to the call the record became visible on: a forced
            # call cannot see its own record, so the record surfaces one call later and
            # crediting that call would report every forced record as volunteered. A record
            # that arrived with nothing outstanding came from the model volunteering on an
            # unpinned follow-up call, and that is a different claim.
            if forced_this_call or self._awaiting_record:
                self._records_forced += 1
            else:
                self._records_volunteered += 1
        # One trigger event, one record. A forced call's own history predates the record it
        # asked for, so there is nothing here to decide on; see :meth:`process`.
        if deferred:
            return
        if truncated_this_call:
            return
        self._awaiting_record = (
            forced_this_call and not refused_this_call and not self.recall_disabled
        )
        if forced_this_call or not messages or self.recall_disabled:
            self._force_next = False
            return
        if await off_loop(_annotate_for_pass, messages, self.tokenizer):
            record_index = find_record_index(messages)
        try:
            budget = request_budget() if request_budget is not None else None
        except CompactionBudgetExceeded:
            # A post-call estimate must not discard a delivered response.
            budget = 0
        self._force_next = self._record_due(messages, record_index, max_input_tokens=budget)
        self._feedback = ""
        if self._reforce_next and self.reforce_feedback is not None:
            self._feedback = self.reforce_feedback(messages)

    def _requeue_forced(self, *, reforced: bool) -> None:
        """Undo a forced call that failed, so the next call is pinned in its place."""
        self._force_next = True
        self._forced -= 1
        if reforced:
            self._reforce_next = True
            self._reforced -= 1
        if self.disarm is not None:
            self.disarm()

    def _record_due(
        self,
        messages: list[Message],
        record_index: int | None,
        *,
        max_input_tokens: int | None = None,
    ) -> bool:
        """Return whether the next call should be pinned to the recall tool.

        **The rule, written once so nobody has to derive it from three booleans.** Write
        *pending* for the droppable tool work no record accounts for: the non-recall tool-call
        groups after the newest record, or all of them when there is no record yet. When
        the ordinary sending budget leaves room for a record:

        - the strategy's own ask for another record, ``reforce``, pins whenever one is
          outstanding, whatever else is true: it is made on a measured shortfall and bounded
          where it is made, so nothing here needs to second-guess it;
        - the group bound asks whenever ``pending`` reaches ``max_groups_before_record``,
          whatever else is true, because setting that bound is asking for repeats outright;
        - the size trigger asks for the *first* record as soon as the prompt passes
          ``trigger_fraction`` of the ceiling;
        - it asks again only when ``pending`` reaches ``min_groups_before_repeat``; never when
          ``repeat_records`` is off.

        **Why the second record needs ``pending`` and the first does not.** The size that fires
        the trigger does not go away once a record exists: the record is *added* to the
        conversation, and it is preserved, so the prompt is if anything larger afterwards. A
        repeat reading size alone would therefore stay true for the rest of the run and pin
        every remaining call. A conversation sitting above the trigger with nothing recorded
        since its last record is *settled* -- there is nothing a second record could carry that
        the first does not -- and must be left alone until the agent does more tool work.

        **A prompt already over the sending budget asks for nothing, with one exception.** A
        record there is only an addition when the records themselves fill the budget, which is
        what the rule exists for. When the pending groups are what push the prompt over, a
        record covering them is what brings it back, so :meth:`_pending_relief` asks for one;
        see ``pending_record_share``.

        Args:
            messages: The loaded conversation, already grouped and token-annotated.
            record_index: Index of the newest record, or None when there is none.

        Returns:
            True when the next call should be forced.
        """
        if self.recall_disabled:
            return False
        if max_input_tokens is not None and included_token_count(messages) >= max_input_tokens:
            if self._pending_relief(messages, record_index, max_input_tokens):
                return True
            if self._defer_reforce is not None:
                self._defer_reforce(False)
            return False
        if self.reforce is not None and self.reforce():
            self._reforce_next = True
            return True
        return self._trigger_due(messages, record_index, max_input_tokens=max_input_tokens)

    def _pending_relief(
        self, messages: list[Message], record_index: int | None, budget: int
    ) -> int:
        """Return the tokens a record would release from an over-budget prompt, or 0.

        Nonzero only when ``pending_record_share`` is set, the unrecorded tool groups after the
        newest record hold at least that share of ``budget``, and the rest of the prompt plus
        ``record_max_tokens`` fits ``budget`` without them. Otherwise the prompt is over for
        another reason -- records, or something a host preserved -- and a record cannot help.

        Args:
            messages: The conversation, grouped and token-annotated.
            record_index: Index of the newest record, or None when there is none.
            budget: The sending budget the prompt is measured against.

        Returns:
            The included tokens of those groups, or 0 when no record should be asked for.
        """
        if self.pending_record_share is None or budget <= 0:
            return 0
        releasable = _releasable_tokens(
            messages,
            record_index,
            keep_head_groups=self.record_head_groups,
            refetchable=self.refetchable_tools,
        )
        if releasable < self.pending_record_share * budget:
            return 0
        rest = included_token_count(messages) - releasable
        return releasable if rest + (self.record_max_tokens or 0) < budget else 0

    def _trigger_due(
        self,
        messages: list[Message],
        record_index: int | None,
        *,
        max_input_tokens: int | None = None,
    ) -> bool:
        return _recall_triggered(
            messages,
            record_index,
            refetchable=self.refetchable_tools,
            trigger_tokens=int(
                (self.max_input_tokens if max_input_tokens is None else max_input_tokens)
                * self.trigger_fraction
            ),
            min_groups_before_repeat=self.min_groups_before_repeat,
            max_groups_before_record=self.max_groups_before_record,
            repeat_records=self.repeat_records,
        )

    def record_due(self, messages: list[Message], *, max_input_tokens: int | None = None) -> bool:
        """Preview a trigger or outstanding request without consuming the re-force callback.

        Messages must be grouped and token-annotated. The strategy checks its own re-force
        state; this preview also includes a pin queued or already sent by the middleware.
        """
        return not self.recall_disabled and (
            self._force_next
            or self._awaiting_record
            or self._trigger_due(
                messages, find_record_index(messages), max_input_tokens=max_input_tokens
            )
        )


def _annotate_for_pass(messages: list[Message], tokenizer: Any) -> bool:
    """Normalize generated notes before measuring the standalone strategy trigger."""
    changed = normalize_compaction_artifacts(messages)
    annotate_message_groups(messages)
    annotate_token_counts(messages, tokenizer=tokenizer)
    return changed
