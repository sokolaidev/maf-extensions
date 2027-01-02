"""Compact tool results, then user turns, then run the last-resort chain.

The record phase runs first. The user phase reads the remaining prompt at the
record trigger unless overridden, and waits for a pending record for at most
two model responses. The caller supplies its summary mode and wires the recall
tool and middleware; ``repeat_records`` requests repeated recording.

If the prompt still exceeds the budget, the chain rewrites model-made records
losslessly as written records, merges the oldest records in bounded batches
while they exceed ``record_budget_share``, merges records, folds user
summaries, tries harder record rewrites, then runs the anchored fallback with
unrecorded tool groups held. It aims to remove ``chain_gain_fraction`` of the
tokens behind its earliest edit, accepting only non-empty, smaller replacements.
If still over budget, the overflow policy sheds unrecorded groups or raises locally.
Without a record, the overflow policy also owns shedding; tool results are not shortened
as they leave the tail.

Each instance belongs to one conversation. It keeps record-wait state,
accepted record replacements, shed-message ids, refusals and counters; the
user half remembers summaries and folds. Kept decisions replay on loaded
copies and stored history before new decisions, regardless of that list's
size. Unchanged refused requests are skipped. The user half's summarizer
writes the chain's records as preserved assistant messages, never tool calls.

See ``docs/compaction/strategies.md`` for defaults, replay and design rationale.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import re
import threading
from collections import Counter
from collections.abc import (
    AsyncGenerator,
    Callable,
    Collection,
    Generator,
    Iterable,
    Mapping,
    Sequence,
)
from contextlib import AbstractContextManager, asynccontextmanager, contextmanager, nullcontext
from contextvars import ContextVar, copy_context
from copy import copy, deepcopy
from dataclasses import asdict, dataclass, replace
from enum import StrEnum
from functools import WRAPPER_ASSIGNMENTS, partial
from itertools import accumulate, islice, takewhile
from math import ceil, inf, isfinite
from pathlib import PurePath
from time import monotonic, time
from types import CodeType, ModuleType
from typing import TYPE_CHECKING, Any, Final, Literal, cast
from uuid import uuid4
from weakref import ReferenceType, ref

from agent_framework import Content, Message
from agent_framework._compaction import (
    EXCLUDE_REASON_KEY,
    EXCLUDED_KEY,
    GROUP_ANNOTATION_KEY,
    annotate_message_groups,
    group_messages,
    included_token_count,
    set_excluded,
)

from ._anchored import (
    DEFAULT_MIN_GAIN_FRACTION,
    EXCLUDE_REASON,
    AnchoredCompactionStrategy,
    ShedLayout,
    _is_marker,  # pyright: ignore[reportPrivateUsage]
)
from ._artifacts import coalesce_shed_notes, normalize_compaction_artifacts
from ._background_records import (
    BackgroundRecords,
    counted_history,
    earlier_turn_records,
    has_records,
    member_key,
    write_snapshot,
)
from ._carryover import (
    CarriedView,
    CarryDecline,
    Handed,
    LayoutGap,
    Resumed,
    _is_transient,  # pyright: ignore[reportPrivateUsage]
)
from ._carryover import logger as _carryover_logger
from ._earlier_layout import EarlierLayout
from ._handed_form import handed_form
from ._host_exclusions import HostDecisions, host_exclusions, replay_exclusions
from ._host_sources import host_source_keys, pass_host_sources
from ._judge_policy import RecordRoleIdentity, RecordRolePolicy
from ._media import MediaTokenEstimator, annotate_token_counts, structural_counter
from ._merge_coverage import LossyMerge, MergeCoverage
from ._offload import off_loop, steps_locked
from ._pass_seconds import (
    WALK_MISSES_NAMED,
    PassSeconds,
    PassStage,
    WalkCount,
    WalkMiss,
    walk_misses_summary,
    walk_summary,
)
from ._persisted_view import (
    join_layouts,
    names_sources,
    source_turn_boundary,
    source_turn_start,
    split_layout_data,
)
from ._preserve import (
    PRESERVE_REASON_KEY,
    PRESERVED_KEY,
    STANDS_IN_KEY,
    SupersedeKey,
    is_host_excluded,
    is_preserved,
    pending_result_messages,
    set_preserved,
    stands_in,
    superseding,
)
from ._prompt_judging import (
    PromptJudgmentRefused,
    PromptObservation,
    apply_if_current,
    background_prompt_host,
    configured,
    current_prompt_attempt,
    include_prompt_observations,
    prompt_attempt,
    prompt_host_current,
    prompt_observations,
    prompt_operation,
    prompt_pass,
    prompt_sources,
    renew_background_budget,
    source_guard,
)
from ._record_diagnostics import (
    RecordMergePhase,
    RecordReduction,
    record_merge_identity,
    record_merge_observer,
    tracked_merge_values,
)
from ._record_parts import PartitionPaused, PartitionSearch, numbered_records, record_parts
from ._record_replay import (
    JOURNAL_WINDOWS,
    LINEAGE_KEY,
    RECORD_EDITS,
    RECORD_JOURNAL,
    MessageKeyCache,
    RecordEdit,
    RecordReplayIndex,
    RecordText,
    ReplayUndo,
    ReplayView,
    _message_key,  # pyright: ignore[reportPrivateUsage]
    edit_state,
    edits_from_state,
    journal_edit_states,
    journal_state,
    journal_text,
    journal_text_positions,
    journal_texts,
    journal_windows,
    keeps_state_in_dict,
    match_edit,
    match_members,
    miss_reason,
    repeated_edits,
    repeats_built_on,
    replacement_identity,
    source_key,
    source_key_lineage,
    source_lineage,
    source_members,
    window_key,
    with_whole_edits,
)
from ._record_role_cache import RecordRoleCache
from ._record_roles import RecordRoleJudge, RecordRolePass, RecordRoleReport
from ._refetchable import NoticeEdit, RefetchableNotice, notice_plan, notice_settings
from ._request import RequestOverhead
from ._rewrite_estimate import RewriteCost, RewritePlay, RewriteRecord
from ._saved_view import _VERSION as SAVED_VIEW_VERSION  # pyright: ignore[reportPrivateUsage]
from ._saved_view import (
    _layout_data,  # pyright: ignore[reportPrivateUsage]
    _layout_digest,  # pyright: ignore[reportPrivateUsage]
    resume_saved_view,
    save_view,
)
from ._shed import durable_message_id, positional_shed_sources, unique_shed_groups
from ._split_record_roles import DecisionTransport, SplitRoleScorer, split_role_policy
from ._stored_replay import StoredRecords, prepare_stored_records
from ._summarizer_records import (
    RECORD_WRITE,
    UNWRITTEN_GROUPS_STATE,
    WRITTEN_RECORDS_STATE,
    PreparedWrite,
    SummarizerRecord,
    WriteSources,
    marked_occurrence_key,
    passed_over_key,
    pending_tool_group_keys,
    plain_markers,
    read_citations,
    record_prompt,
    request_code,
    tool_transcript,
    unique_tool_groups,
    write_transcript,
)
from ._summary_input import (
    async_bounded_prefix_extent,
    bounded_prefix,
    fits_summary_input,
    summary_input_tokens,
    versioned_prompt,
)
from ._summary_limiter import SummaryRateLimited
from ._summary_links import (
    StagedBindings,
    bind_record,
    bind_summary,
    collecting_inputs,
    replay_copy,
)
from ._superseded import (
    ResourceKey,
    ResourceResultKeys,
    ResourceSucceeded,
    ResourceTool,
    SupersededResourceCompactionStrategy,
)
from ._superseded_records import SUPERSEDED_RECORDS_LOG, superseded_record_reads
from ._tool_rounds import ROUND_SHAPES, SettledDecline, SettledTools, round_properties
from ._toolsummary import (
    _TEXT_IDENTITY,  # pyright: ignore[reportPrivateUsage]
    CONSOLIDATE_EXCLUDE_REASON,
    PRESERVE_REASON_UNCOVERED,
    PRESERVE_REASON_UNRECORDED,
    REASONING_PREFIX_EXCLUSION,
    RECALL_TOOL_NAME,
    RECORD_CITES_KEY,
    RECORD_DROP_EXCLUDE_REASON,
    REFETCHABLE_HOLD,
    CoverageSources,
    HostBudget,
    RecordDecisions,
    RecordGap,
    RecordVerdict,
    ToolResultAnchoredSummarizationCompactionStrategy,
    _call_identity,  # pyright: ignore[reportPrivateUsage]
    _consolidatable_record_groups,  # pyright: ignore[reportPrivateUsage]
    _distinctive_tokens,  # pyright: ignore[reportPrivateUsage]
    _is_written_record,  # pyright: ignore[reportPrivateUsage]
    _last_reasoning_index,  # pyright: ignore[reportPrivateUsage]
    _newest_record_identity,  # pyright: ignore[reportPrivateUsage]
    _reasoning_prefix_guard_on,  # pyright: ignore[reportPrivateUsage]
    _reasoning_prefix_guarded,  # pyright: ignore[reportPrivateUsage]
    _reasoning_prefix_yields_to_budget,  # pyright: ignore[reportPrivateUsage]
    _record_has_external_hold,  # pyright: ignore[reportPrivateUsage]
    active_coverage,
    active_record_groups,
    build_record_message,
    consolidatable_record_groups,
    covered_tools,
    drop_record_groups,
    drop_records,
    droppable_records,
    dropped_record_groups,
    find_record_index,
    host_budget_limit,
    host_over_budget,
    merged_record_messages,
    pass_coverage,
    record_anchor_position,
    record_bodies,
    record_drop_order,
    records_in,
    reshape_payloads,
    reshape_replacements,
    reshapeable_record_groups,
    restore_record_group,
    settled_recall_counts,
    tool_group_key,
)
from ._toolsummary import _tokens as _record_tokens  # pyright: ignore[reportPrivateUsage]
from ._usersummary import (
    PROMPT_VERDICTS_STATE,
    SUMMARY_MODE_RECOMPACT,
    SummaryWorkStopped,
    UserTurnAnchoredSummarizationCompactionStrategy,
    _SummaryProgress,  # pyright: ignore[reportPrivateUsage]
    summary_request_admission,
)
from ._usersummary import (
    _linked_ids as _summary_source_ids,  # pyright: ignore[reportPrivateUsage]
)
from ._usersummary import (
    _release_sources as _release_user_sources,  # pyright: ignore[reportPrivateUsage]
)
from ._value_free import ValueFreeJudge, ValueFreePass, ValueFreeReport
from ._view_digest import canonical_json, json_digest, layout_text_digest, streamed_layout_digest

if TYPE_CHECKING:
    from agent_framework import ChatResponse, CompactionStrategy, TokenizerProtocol

__all__ = [
    "CompactionBudgetExceeded",
    "CompactionPendingResultBudgetExceeded",
    "DEFAULT_CHAIN_GAIN_FRACTION",
    "DEFAULT_CHAIN_SECONDS",
    "DEFAULT_HARDER_ATTEMPTS",
    "DEFAULT_RECORD_BUDGET_SHARE",
    "DEFAULT_RECORD_MERGE_PROMPT",
    "DEFAULT_REWRITE_GAIN_FRACTION",
    "RECORD_ANSWER_BUDGET_SHARE",
    "RECORD_VALUES_HEADING",
    "RECORD_VALUES_INSTRUCTION",
    "SameAs",
    "ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy",
    "harder_record_prompt",
    "record_answer_budget",
]

logger = logging.getLogger(__name__)


#: Logged at INFO when a summarizer's record leaves groups of its batch uncovered: how many
#: for each reason, and for a group judged by its values, how many it quotes of how many,
#: against how many it needed. Counts only, never a value.
RECORD_GAPS_LOG: Final[str] = (
    "Compaction's summarizer-written record left %d of %d tool groups uncovered: "
    "values=%d (%s) account=%d unchecked=%d; the answer marked %d."
)
#: Logged at INFO in place of it when the answer was empty.
RECORD_EMPTY_LOG: Final[str] = (
    "Compaction's summarizer-written record for %d tool groups was empty once read."
)
#: Logged at INFO when a record covers groups and is refused for being no smaller than them.
RECORD_NO_SMALLER_LOG: Final[str] = (
    "Compaction's summarizer-written record covers %d tool groups and is no smaller than "
    "them: saved_tokens=%d."
)
#: How :data:`RECORD_GAPS_LOG` shows one group's values: quoted, held, needed.
_VALUES_GAP: Final[str] = "{quoted}/{values}<{needed}"


def _log_record_gaps(asked: int, marked: int, verdicts: list[RecordVerdict]) -> None:
    """Say why a summarizer's record leaves groups of its batch uncovered, if it does."""
    if not verdicts:
        logger.info(RECORD_EMPTY_LOG, asked)
        return
    gaps = Counter(verdict.gap for verdict in verdicts if verdict.gap is not None)
    if not gaps:
        return
    logger.info(
        RECORD_GAPS_LOG,
        sum(gaps.values()),
        asked,
        gaps[RecordGap.VALUES],
        " ".join(
            _VALUES_GAP.format(quoted=verdict.quoted, values=verdict.values, needed=verdict.needed)
            for verdict in verdicts
            if verdict.gap is RecordGap.VALUES
        ),
        gaps[RecordGap.ACCOUNT],
        gaps[RecordGap.UNCHECKED],
        marked,
    )


class ListEdit(StrEnum):
    """A part of a pass that changed the list, named on the next pass's log line.

    In the order a pass reaches them, which is the order a line names them in.
    """

    PREPARE = "prepare"
    REPLAY = "replay"
    REFETCHABLE = "refetchable"
    SUPERSEDED = "superseded"
    HOST = "host"
    RECORDS = "records"
    #: An earlier pass's user-turn summary was put back.
    USER_SUMMARIES = "user_summaries"
    USER_TURNS = "user_turns"
    #: The background worker's ready answers were applied, at the start of the chain stage.
    BACKGROUND = "background"
    CHAIN = "chain"
    BUDGET = "budget"


class ViewReleaseReason(StrEnum):
    """Why a carried view was let go outside the pass that would decline it."""

    HOST = "the host let it go"
    DECISIONS_RESTORED = "decisions other than the ones in force were restored"
    STATE_RESTORED = "a session snapshot other than the one in force was restored"
    SAVED_OFFERED = "a saved layout was offered in its place"
    OVER_BUDGET_UNSETTLED = "the pass ran over budget before its phases settled"
    PASS_FAILED = "the pass that continued it failed or was cancelled"
    CAPTURE_FAILED = "capturing the list the pass left failed or was cancelled"
    TURN_ENDED = "the turn ended"
    SESSION_RELEASED = "the host released the session"
    EVICTED = "its session's stack was evicted from the cache"
    OVER_CAP = "more sessions carry a view than max_carried_views allows"
    VERSIONS_UNOBSERVED = "the stored view versions were not observed before the pass"
    NEWER_STORED = "another writer's stored view is newer"
    INVALIDATED = "the host invalidated the session's view"


class SavedLayoutOutcome(StrEnum):
    """What became of a released view's layout, apart from why the view was released."""

    RETURNED = "its layout was returned for saving"
    MOVED = "the decisions moved past its storing pass, so no layout was returned"
    UNREPRESENTABLE = "its layout cannot be represented"


class ViewWriteSkip(StrEnum):
    """Why a pass left the stored view as it was (#3094)."""

    NO_CARRIED_VIEW = "the pass carries no view"
    DECISIONS_MOVED = "the decisions moved past its storing pass"
    UNREPRESENTABLE = "its layout cannot be represented"
    PRODUCED_ACROSS_CUT = "a message the run produced stands for sources the host handed"
    NO_TURN_SPLIT = "its layout does not split at the turn boundary"
    NOT_SERIALIZABLE = "its layout cannot be serialized"
    NO_FINGERPRINT = "the settings cannot be fingerprinted"
    EARLIER_UNCOUNTED = "the unchanged earlier part's source count is not known"
    TURN_UNMAPPED = "the turn's carried view was lost or declined after a pass carried one"


#: Keys of a current part's recorded binding inputs (#3094).
VIEW_INPUT_SETTINGS: Final[str] = "settings"
VIEW_INPUT_EARLIER: Final[str] = "earlier"
VIEW_INPUT_DECISIONS: Final[str] = "decisions"
#: The decision entries whose own entries are fingerprinted one by one: their keys are names
#: this package chose, never a host's ids, so a refused view can name them.
_NAMED_DECISION_ENTRIES: Final[frozenset[str]] = frozenset({"decisions"})
#: Added to a pass's note when it reuses settled rounds the pass before left over the budget.
_OVER_BUDGET_NOTE: Final = ", over the budget"
#: What each entry of the composed strategy's round policy holds, in order, so a pass that
#: cannot reuse its settled rounds names what moved.
_ROUND_POLICY_NAMES: Final[tuple[str, ...]] = (
    "record_journal",
    "kept_records",
    "reshaped_records",
    "shed_ids",
    "shed_groups",
    "written_records",
    "record_decisions",
    "user_decisions",
    "tokenizer",
    "coverage_share",
    "keep_head_groups",
    "record_target_tokens",
    "keep_head_user_turns",
    "keep_tail_user_turns",
    "summary_mode",
)


def _marks_for_one_occurrence(records: Iterable[SummarizerRecord]) -> set[str]:
    """Return the keys ``records`` mark for one occurrence between them."""
    occurrences: dict[str, set[str]] = {}
    for record in records:
        for key, occurrence in record.cites:
            occurrences.setdefault(key, set()).add(occurrence)
    return {key for key, marked in occurrences.items() if len(marked) == 1}


_RECORD_WRITE_DEADLINES_STATE: Final[str] = "record_write_deadlines"
_TIMED_OUT_MERGES_STATE: Final[str] = "timed_out_merges"
_ROLE_VERDICTS_STATE: Final[str] = "record_role_verdicts"
_USER_TURNS_STATE: Final[str] = "user_turns"
#: Entries :meth:`session_state` writes only once set, so a snapshot can hold one it lacks.
_CONDITIONAL_STATE: Final[frozenset[str]] = frozenset(
    {
        WRITTEN_RECORDS_STATE,
        UNWRITTEN_GROUPS_STATE,
        _RECORD_WRITE_DEADLINES_STATE,
        _TIMED_OUT_MERGES_STATE,
        _ROLE_VERDICTS_STATE,
    }
)
_ABSENT: Final[object] = object()


def _without_prompt_verdicts(state: dict[str, Any]) -> dict[str, Any]:
    """``state`` without the prompt verdicts remembered in its user-turn entry.

    A verdict is bound to its request, not to the list a pass left, and a background worker's
    judge adds one between two phases: a snapshot that differs only there is the one in force,
    and a layout saved before the verdict arrived is still bound to these decisions.
    """
    user_turns = state.get(_USER_TURNS_STATE)
    if not isinstance(user_turns, dict) or PROMPT_VERDICTS_STATE not in user_turns:
        return state
    kept = _without(cast(dict[str, Any], user_turns), PROMPT_VERDICTS_STATE)
    return {**state, _USER_TURNS_STATE: kept}


def _differing_state(held: dict[str, Any], restored: dict[str, Any]) -> list[str]:
    """Name the state entries the two hold differently, by this package's names only.

    An entry one side lacks differs, a None one included. An entry only ``restored`` holds is
    named when it is one the strategy writes once set; any other is counted, not named, since
    its name is the snapshot's own text.
    """
    names = sorted(
        key
        for key in held.keys() | (_CONDITIONAL_STATE & restored.keys())
        if held.get(key, _ABSENT) != restored.get(key, _ABSENT)
    )
    unknown = len(restored.keys() - held.keys() - _CONDITIONAL_STATE)
    return [*names, f"{unknown} unknown to this strategy"] if unknown else names


def log_view_release(
    reason: ViewReleaseReason,
    outcome: SavedLayoutOutcome | None = None,
    *,
    session_id: str | None = None,
    state_keys: Sequence[str] | None = None,
) -> None:
    """Log at DEBUG on the carryover logger, which every carried-view line shares.

    Only the two enums are accepted as text, so a caller cannot write arbitrary text to the log.
    ``state_keys`` names the entries of the strategy's own session state that a restored
    snapshot held differently (:func:`_differing_state`): names this package writes, never a
    snapshot's own.
    ``session_id`` names the session whose view is released when that is not the session whose
    phase is running, as when the registry evicts or caps another session's view. It is a host's
    string, so it is logged as its ``repr``: quoted, with line breaks and other control
    characters escaped, so it cannot end the line or forge another.
    """
    details = [reason.value]
    if outcome is not None:
        details.append(outcome.value)
    if session_id is not None:
        details.append(f"session={session_id!r}")
    if state_keys is not None:
        details.append(f"differing state: {', '.join(state_keys)}")
    _carryover_logger.debug("Compaction released the carried view: %s.", "; ".join(details))


type _PassResult = tuple[bool, list[tuple[str, list[Message]]], int]
type _ReplayedRecords = list[tuple[Message, SummarizerRecord]]


def _preserved_reshape(message: Message) -> bool:
    return (
        _is_written_record(message)
        and bool(message.additional_properties.get(STANDS_IN_KEY))
        and is_preserved(message)
    )


#: Methods a host may override without replacing a phase: they wrap or advise a pass.
_HOST_SEAMS: Final = frozenset({"compact_before", "sending_budget", "records_drop_allowed"})


def _inherits_phases(part: object, stock: type) -> bool:
    """A host can specialize construction, wrap the call or use a seam without replacing a phase."""
    for cls in type(part).__mro__:
        if cls is stock:
            return True
        for name in vars(cls):
            if name in {"__call__", "__getattribute__"} or (
                not name.startswith("__") and name not in _HOST_SEAMS and name in vars(stock)
            ):
                return False
    return False


def _first_batch_with_sources(
    messages: list[Message], groups: list[dict[str, Any]], count: int, sources: str | None
) -> list[dict[str, Any]] | None:
    """The first ``count`` consecutive groups whose source key is ``sources``, off the loop."""
    for index in range(len(groups) - count + 1):
        batch = groups[index : index + count]
        if source_key(messages, batch) == sources:
            return batch
    return None


def _record_identities(
    records: BackgroundRecords, messages: list[Message], groups: list[dict[str, Any]]
) -> tuple[tuple[str, ...], tuple[tuple[int, tuple[tuple[int, str], ...]], ...]] | None:
    """A projected batch's records by their own lineage, and how to find each one's span again.

    None when a record has no lineage of its own: one the worker inserted, or one whose source
    cannot be fingerprinted.
    """
    lineages: list[str] = []
    spans: list[tuple[int, tuple[tuple[int, str], ...]]] = []
    for group in groups:
        identity = records.identities.get(id(messages[int(group["end_index"])]))
        if identity is None:
            return None
        lineage, length, keyed = identity
        lineages.append(lineage)
        spans.append((length, keyed))
    return tuple(lineages), tuple(spans)


def _background_batch_with_records(
    messages: list[Message],
    record_lineages: tuple[str, ...],
    *,
    captured_guarded: bool | None = None,
    searched_guarded: bool | None = None,
    reshapes: dict[str, str] | None = None,
) -> list[dict[str, Any]] | None:
    """Find a background answer's batch by its records' own lineages, in order (#3001).

    The records are chosen as the snapshot and its search chose them: which are eligible
    depends on the reasoning-prefix guard. What follows the batch -- reasoning a later pass
    excluded, a turn the run added -- no longer moves the match, and neither does a record that
    has become eligible between two of the batch's (:func:`_in_order`); an edited record does.
    """
    if not record_lineages:
        return None
    return _guarded_batch(
        _guarded_lineages(messages, captured_guarded, searched_guarded), record_lineages, reshapes
    )


def _guarded_lineages(
    messages: list[Message], captured_guarded: bool | None, searched_guarded: bool | None
) -> tuple[BackgroundRecords, list[dict[str, Any]], list[str | None]]:
    """The records eligible under a snapshot's guards, with each one's own lineage."""
    with _guard_as(captured_guarded):
        records = BackgroundRecords.capture(messages)
    with _guard_as(searched_guarded):
        groups = consolidatable_record_groups(records.messages)
    lineages = [
        identity[0] if (identity := records.identities.get(id(records.messages[end]))) else None
        for end in (int(group["end_index"]) for group in groups)
    ]
    return records, groups, lineages


def _guarded_batch(
    found: tuple[BackgroundRecords, list[dict[str, Any]], list[str | None]],
    record_lineages: tuple[str, ...],
    reshapes: dict[str, str] | None = None,
) -> list[dict[str, Any]] | None:
    """The live groups of the batch ``record_lineages`` names, None where one is not there."""
    records, groups, lineages = found
    positions = _in_order(lineages, record_lineages, reshapes)
    if positions is None:
        return None
    return [
        records.originals[id(records.messages[int(groups[position]["end_index"])])]
        for position in positions
    ]


def _in_order(
    lineages: list[str | None], wanted: tuple[str, ...], reshapes: dict[str, str] | None = None
) -> list[int] | None:
    """Where ``wanted`` occurs in ``lineages`` in order, other records allowed between them.

    A record between two of the batch's may be eligible now and not when the worker captured
    the batch: reasoning in the turn then running, say, which a new turn completes. It sat in
    the batch's gap then, as it does now, so the merge leaves it where it is (PR #3066 review).
    """
    positions: list[int] = []
    start = 0
    for lineage in wanted:
        while start < len(lineages):
            live = lineages[start]
            if live == lineage or (reshapes and live and reshapes.get(live) == lineage):
                break
            start += 1
        else:
            return None
        positions.append(start)
        start += 1
    return positions


def _changed_records(
    messages: list[Message],
    record_lineages: tuple[str, ...],
    record_spans: tuple[tuple[int, tuple[tuple[int, str], ...]], ...],
) -> tuple[int, int, int]:
    """How many of a batch's records are gone, how many changed, and how many cannot be told.

    Each record is placed where all its keyed members sit at their offsets in its span, so a
    member without a key (positional reasoning before the record, say) is inside the span again,
    and fingerprinted there whether or not it is eligible to merge. A record placed more than
    one way -- two occurrences sharing a call id behind positional message ids -- is counted as
    undetermined, never as edited.
    """
    positions: dict[str, set[int]] = {}
    for index, message in enumerate(messages):
        key = member_key(message)
        if key is not None:
            positions.setdefault(key, set()).add(index)
    missing = edited = undetermined = 0
    for lineage, (length, keyed) in zip(record_lineages, record_spans, strict=True):
        if not keyed:
            missing += 1
            continue
        last_offset, last_key = keyed[-1]
        starts = {
            anchor - last_offset
            for anchor in positions.get(last_key, set())
            if all(
                anchor - last_offset + offset in positions.get(key, set()) for offset, key in keyed
            )
        }
        starts = {start for start in starts if start >= 0 and start + length <= len(messages)}
        if not starts:
            # Every key still there yet no placement fits: the record's own span was changed,
            # something put between its members, say. A key that is gone is a missing record.
            if all(key in positions for _, key in keyed):
                edited += 1
            else:
                missing += 1
        elif len(starts) > 1:
            undetermined += 1
        else:
            (start,) = starts
            group = {"start_index": start, "end_index": start + length - 1}
            if source_lineage(messages, [group]) != lineage:
                edited += 1
    return missing, edited, undetermined


def _expected_record_groups(
    messages: list[Message], expected: Collection[int]
) -> list[dict[str, Any]]:
    """The consolidatable record groups whose last message is one of ``expected`` (by id)."""
    return [
        group
        for group in consolidatable_record_groups(messages)
        if id(messages[int(group["end_index"])]) in expected
    ]


def _worker_copy[T](part: T, *keep: str) -> T:
    """Own mutable containers, carrying only the state used by record search and requests."""
    owned = copy(part)
    for name, value in vars(part).items():
        if isinstance(value, (dict, list, set)):
            container = cast("dict[Any, Any] | list[Any] | set[Any]", value)
            setattr(owned, name, copy(container) if name in keep else type(container)())
    return owned


class _BatchProbesSpent(Exception):
    """A record-merge sweep has rendered :data:`_MAX_BATCH_PROBES` batch prefixes."""


class _ChainTimeSpent(SummaryWorkStopped):
    """The current pass has spent its summarizer deadline."""


class _AnswerReady(_ChainTimeSpent):
    """A background answer became ready before a rewrite of its records was sent."""


class _RunFinished(_ChainTimeSpent):
    """A retained worker may finish admitted requests only."""


class _RetainedRequestExpired(_RunFinished):
    """An admitted request reached its deadline after the run ended."""


_RETAINED_MERGE_SECONDS: Final[float] = 120.0


class _BackgroundRequests:
    """Arm each outstanding request's timeout when its run finishes.

    ``admits_after_run`` keeps admission open past the run, for the worker a stored pass handed
    its chain to: the chain deadline bounds what it starts, and each request it starts after
    the run is timed from its start.
    """

    def __init__(self, timeout_seconds: float | None, *, admits_after_run: bool = False) -> None:
        self.closed = False
        self.admits_after_run = admits_after_run
        self._finished = False
        self._seconds = timeout_seconds
        self._deadlines: dict[asyncio.Timeout, float] = {}

    def stop_admitting(self) -> None:
        """Start no further request: someone now waits for the worker."""
        self.closed = True

    def finish_run(self) -> None:
        if not self._finished:
            self._finished = True
            self.closed = not self.admits_after_run
            for timeout, deadline in self._deadlines.items():
                timeout.reschedule(deadline)

    @asynccontextmanager
    async def request(self, *, fallback_seconds: float) -> AsyncGenerator[None]:
        if self.closed:
            raise _RunFinished
        deadline = asyncio.get_running_loop().time() + (
            fallback_seconds if self._seconds is None else self._seconds
        )
        timeout = asyncio.timeout_at(deadline if self._finished else None)
        self._deadlines[timeout] = deadline
        try:
            async with timeout:
                yield
        except TimeoutError:
            if not timeout.expired():
                raise
        finally:
            del self._deadlines[timeout]
        if timeout.expired():
            raise _RetainedRequestExpired


#: The last whitespace of a text and the word after it, which a cut can end inside.
_CUT_WORD: Final[re.Pattern[str]] = re.compile(r"\s\S*\Z")


def _before_cut(text: str) -> str:
    """``text`` without what follows its last whitespace: a cut can end inside a value."""
    cut = _CUT_WORD.search(text)
    return text[: cut.start()].rstrip() if cut else ""


@dataclass(frozen=True)
class _RecordRequest:
    key: tuple[str, int, str]
    #: ``key`` as a merge refusal is kept (:func:`_refusal_key`), made where the request is.
    refusal: tuple[str, int, str]
    part_limit: int | None
    resumable: bool = False
    stale: bool = False
    #: The values a merge's answer is checked for, to list with the request. None lists none, and
    #: is what a merge refused already has, since it is not asked.
    values: frozenset[str] | None = None


@dataclass(frozen=True)
class _RecordAnswer:
    """Record text and the provider's output-limit verdict."""

    text: RecordText
    incomplete: bool = False
    prompt_policy: str | None = None
    prompt_rows: tuple[PromptObservation, ...] = ()
    output_tokens: int | None = None

    def usable_text(self) -> RecordText:
        # Multipart answers have already discarded the cut word of each unfinished part.
        if self.incomplete and isinstance(self.text, str):
            return _before_cut(self.text)
        return self.text


@dataclass
class _PreparedMerge:
    sources: str
    count: int
    transcript: str
    answer: _RecordAnswer
    prompt: str
    #: The batch's records by their own lineage, which later history does not move (#3001),
    #: and the durable ids of the messages they stand for, which tell an edit from a removal.
    record_lineages: tuple[str, ...] = ()
    record_spans: tuple[tuple[int, tuple[tuple[int, str], ...]], ...] = ()
    #: The reasoning-prefix guard when the snapshot was captured and when the worker keyed the
    #: batch; None where the answer was prepared without a snapshot of its own.
    captured_guarded: bool | None = None
    searched_guarded: bool | None = None


#: The detail field a merge event names its reason in.
MERGE_EVENT_REASON_FIELD: Final[str] = "reason"
PASS_MODE_CARRIED: Final[str] = "carried view"
PASS_MODE_SAVED: Final[str] = "saved view"
#: A view read back from the host's view store (#2995).
PASS_MODE_PERSISTED: Final[str] = "persisted view"
#: Where a persisted view's binding carries the configuration fingerprint.
_VIEW_CONFIGURATION_KEY: Final[str] = "configuration"


#: The configuration fingerprint's entry for a strategy whose summarizer writes no records.
_SUMMARIZER_RECORDS_SETTING: Final[str] = "summarizer_records"


def _without(state: dict[str, Any], *keys: str) -> dict[str, Any]:
    return {key: value for key, value in state.items() if key not in keys}


def _view_decisions(state: dict[str, Any]) -> dict[str, Any]:
    """Bind applied edits and policy. A later pass can advance a search or wait on its own.

    A verdict a judge returns, for a record's role or for a prompt, is no decision either: it
    can arrive after the view was written and changes nothing the view lays out.
    """
    kept = _without(
        with_whole_edits(_without_prompt_verdicts(state)),
        "searched_records",
        "search_prompt",
        "record_input_fits",
        "batch_resume",
        "pending_merges",
        "partial_answers",
        "partition_searches",
        "refused_merges",
        "split_merges",
        _TIMED_OUT_MERGES_STATE,
        _ROLE_VERDICTS_STATE,
        _RECORD_WRITE_DEADLINES_STATE,
        UNWRITTEN_GROUPS_STATE,
    )
    if isinstance(coverage := state.get("merge_coverage"), dict):
        kept["merge_coverage"] = _without(cast(dict[str, Any], coverage), "current", "answers")
    if isinstance(decisions := state.get("decisions"), dict):
        chain = _without(
            cast(dict[str, Any], decisions),
            "wait_since",
            "anchor",
            "quiet_through",
            "declined_behind",
        )
        if isinstance(records := chain.get("records"), dict):
            chain["records"] = _without(
                cast(dict[str, Any], records),
                "value_targets",
                "value_sources",
                "value_target_anchor",
                "value_target_groups",
            )
        kept["decisions"] = chain
    return kept


def _code_shape(code: CodeType) -> list[Any]:
    """A code object's instructions, names and constants, stable across processes.

    Nested code objects are taken apart the same way, since their repr holds an address; a
    frozenset's members are sorted, since their order follows string hash randomization. The
    file name and line numbers are left out, so moving a function does not change it.
    """

    def constant(value: Any) -> Any:
        if isinstance(value, CodeType):
            return _code_shape(value)
        if isinstance(value, frozenset):
            return sorted(repr(member) for member in cast(frozenset[Any], value))
        if isinstance(value, tuple):
            return [constant(member) for member in cast(tuple[Any, ...], value)]
        return repr(value)

    return [code.co_code.hex(), list(code.co_names), [constant(c) for c in code.co_consts]]


#: Where a ``supersede_key`` is fingerprinted among the composition's settings.
_SUPERSEDE_KEY_SETTING: Final[str] = "supersede_key"


def _captured(item: Any) -> Any:
    """A plain value as itself, any other object by its type."""
    if item is None or isinstance(item, (str, int, float, bool)):
        return item
    return f"{type(item).__module__}.{type(item).__qualname__}"


def _callable_fingerprint(value: Any) -> Any:
    """A callable setting by qualified name and, for a Python function, its code and captures.

    Two lambdas share the name ``<lambda>``, so the name alone would let a view written under
    one prompt rewriter resume under another. A function's defaults and the plain values its
    closure captures count too; a captured object counts by its type. A ``functools.partial``
    counts by its function and bound arguments, and a callable object, which has no qualified
    name of its own, by its class and that class's ``__call__``.
    """
    if isinstance(value, partial):
        bound = cast("partial[Any]", value)
        return {
            "partial": _callable_fingerprint(bound.func),
            "args": [_captured(item) for item in bound.args],
            "keywords": {key: _captured(item) for key, item in sorted(bound.keywords.items())},
        }
    owner = cast(Any, value if hasattr(value, "__qualname__") else type(value))
    name = f"{owner.__module__}.{owner.__qualname__}"
    function = getattr(value, "__func__", value)
    if owner is not value:
        function = getattr(owner, "__call__", None)
    code = getattr(function, "__code__", None)
    if not isinstance(code, CodeType):
        return name
    cells = cast(tuple[Any, ...] | None, getattr(function, "__closure__", None)) or ()
    defaults = cast(tuple[Any, ...] | None, getattr(function, "__defaults__", None)) or ()
    return {
        "name": name,
        "code": _code_shape(code),
        "defaults": [_captured(item) for item in defaults],
        "closure": [_captured(cell.cell_contents) for cell in cells],
    }


# Resource hooks decide which resource a call names, so their fingerprint counts everything
# that can change that answer. Every other callable setting keeps the fingerprint above,
# unchanged, so a configuration without resource tools binds the views it always did.
def _hook_captured(item: Any) -> Any:
    """A value a function carries: by value when representable, otherwise by its type.

    A closure cell or default holding a list, set or plain-keyed dict is a setting, such as an
    alias map, so it counts by its contents (:func:`_represent`). Any other object counts by
    its type's qualified name, as it always has.
    """
    try:
        return _represent(item)
    except _Unfingerprintable:
        return f"{type(item).__module__}.{type(item).__qualname__}"


def _bound(item: Any, *, strict: bool = False) -> Any:
    """A partial's bound argument or a method's receiver, which must be fully representable.

    Unlike a closure cell, these are the hook's settings, so an object is described by its
    type and state, a callable by its own fingerprint, and anything else declines the view.
    A bound list, tuple, set, plain-keyed dict or compiled pattern counts by value, and with
    ``strict`` a path does too: its own attributes include caches that fill in as it is used.
    ``strict`` also declines a class, which :func:`_hook_fingerprint` counts by its name alone.
    """
    if strict and inspect.isclass(item):
        raise _Unfingerprintable(f"holds the class {item.__qualname__}")
    if strict and isinstance(item, PurePath):
        return ["path", type(item).__name__, str(item)]
    if item is None or isinstance(item, (str, int, float, bool)):
        return item
    if isinstance(item, (list, tuple, set, frozenset, dict, re.Pattern)):
        return _represent(item)
    if callable(item):
        return _hook_fingerprint(item, strict=strict)
    kind = cast(type, type(cast(object, item)))
    return {
        "instance": f"{kind.__module__}.{kind.__qualname__}",
        "class_state": _class_state(kind),
        "state": _instance_state(item, strict=strict),
    }


class _Unfingerprintable(TypeError):
    """A callable setting whose behaviour-affecting state cannot be represented."""


def _mangled(kind: type, name: str) -> str:
    """The attribute a slot named ``name`` declared on ``kind`` is stored under.

    Python's private-name rule: ``__x`` not ending in ``__`` becomes ``_Kind__x``, the class
    name stripped of leading underscores, unless that leaves nothing.
    """
    owner = kind.__name__.lstrip("_")
    if name.startswith("__") and not name.endswith("__") and owner:
        return f"_{owner}{name}"
    return name


def _is_function(value: Any) -> bool:
    """A function, method, builtin or class: fingerprinted by its name and code, not state.

    Decided by type and never by ``__qualname__``, which ``functools.update_wrapper`` gives a
    callable instance too.
    """
    return (
        inspect.isfunction(value)
        or inspect.ismethod(value)
        or inspect.isbuiltin(value)
        or inspect.isclass(value)
    )


def _represent(item: Any) -> Any:
    """Data a hook holds, as JSON-safe values; anything else raises :class:`_Unfingerprintable`.

    Plain values stay as they are, so a hook holding only those keeps its fingerprint. Lists,
    tuples, sets and dicts with plain keys are described by their contents, and a compiled
    pattern by its pattern and flags, so an alias map or a matcher counts as the policy it is.
    """
    if item is None or isinstance(item, (str, int, float, bool)):
        return item
    if isinstance(item, (list, tuple)):
        kind = type(cast(object, item)).__name__
        return [kind, [_represent(member) for member in cast(Sequence[Any], item)]]
    if isinstance(item, (set, frozenset)):
        members = [_represent(member) for member in cast(Collection[Any], item)]
        return ["set", sorted(members, key=json.dumps)]
    if isinstance(item, dict):
        entries: list[list[Any]] = []
        for key, member in cast(dict[Any, Any], item).items():
            if not (key is None or isinstance(key, (str, int, float, bool))):
                raise _Unfingerprintable(f"a dict keyed by {type(key).__qualname__}")
            entries.append([key, _represent(member)])
        return ["dict", sorted(entries, key=lambda entry: json.dumps(entry[0]))]
    if isinstance(item, re.Pattern):
        pattern = cast("re.Pattern[Any]", item)
        return ["pattern", pattern.pattern, pattern.flags]
    raise _Unfingerprintable(f"holds a {type(item).__qualname__}")


def _class_state(kind: type) -> dict[str, Any]:
    """A class's data settings, by name, the nearest definition along its MRO first.

    A hook can read its settings from its class, so they count beside its own state. Methods
    and descriptors are behaviour, not settings, and are left out; any other class data must be
    representable (:func:`_represent`), or the strategy declines persisted views.
    """
    found: dict[str, Any] = {}
    for owner in kind.__mro__:
        if owner is object:
            continue
        for name, item in vars(owner).items():
            if name.startswith("__") or name in found:
                continue
            if callable(item) or hasattr(type(cast(object, item)), "__get__"):
                continue
            found[name] = _represent(item)
    return dict(sorted(found.items()))


def _instance_state(value: Any, *, strict: bool = False) -> dict[str, Any]:
    """A callable instance's attributes and slots, by name, each plain or itself a callable.

    A callable attribute, such as the ``__wrapped__`` that ``functools.update_wrapper`` sets,
    counts by its own fingerprint, and the attributes that call copies from it are left to
    that fingerprint.
    """
    state: dict[str, Any] = {}
    readable = False
    attributes = getattr(value, "__dict__", None)
    if isinstance(attributes, dict):
        readable = True
        state.update(cast(dict[str, Any], attributes))
    for kind in type(cast(object, value)).__mro__:
        slots = kind.__dict__.get("__slots__", ())
        names = (slots,) if isinstance(slots, str) else tuple(cast(tuple[str, ...], slots))
        for name in names:
            if name in ("__dict__", "__weakref__"):
                continue
            readable = True
            stored = _mangled(kind, name)
            if hasattr(value, stored):
                state[stored] = getattr(value, stored)
    if not readable:
        raise _Unfingerprintable(f"{type(cast(object, value)).__qualname__} has no readable state")
    if "__wrapped__" in state:
        for name in WRAPPER_ASSIGNMENTS:
            state.pop(name, None)
    described: dict[str, Any] = {}
    for name, item in sorted(state.items()):
        if item is None or isinstance(item, (str, int, float, bool)):
            described[name] = item
        elif callable(item) or (strict and isinstance(item, PurePath)):
            described[name] = _bound(item, strict=strict)
        else:
            described[name] = _represent(item)
    return described


def _hook_fingerprint(value: Any, *, strict: bool = False) -> Any:
    """A callable setting by qualified name and, for a Python function, its code and captures.

    Two lambdas share the name ``<lambda>``, so the name alone would let a view written under
    one prompt rewriter resume under another. A function's defaults and the plain values its
    closure captures count too; a captured object counts by its type. A ``functools.partial``
    counts by its function and the arguments it binds, a bound method by its function and its
    receiver, and a callable instance -- anything callable that is not a function, method,
    builtin or class, whatever its ``__qualname__`` says -- by its type, its class's
    ``__call__``, its class's data attributes and its state, which must be representable
    (:func:`_represent`) or callables: an instance whose state cannot be read, or holds an
    object only its type could describe, raises :class:`_Unfingerprintable`, and the strategy
    then declines persisted views rather than bind one to settings it could not see. With
    ``strict``, a closure cell or default is held to that rule too instead of counting an
    object by its type, here and in every callable this one holds.
    """
    if isinstance(value, partial):
        bound = cast("partial[Any]", value)
        return {
            "partial": _hook_fingerprint(bound.func, strict=strict),
            "args": [_bound(item, strict=strict) for item in bound.args],
            "keywords": {
                key: _bound(item, strict=strict) for key, item in sorted(bound.keywords.items())
            },
        }
    receiver = getattr(value, "__self__", None)
    if isinstance(receiver, type):
        return {
            "method": _hook_fingerprint(
                getattr(value, "__func__", None) or type(value), strict=strict
            ),
            "name": getattr(value, "__qualname__", None),
            "class": f"{receiver.__module__}.{receiver.__qualname__}",
            "class_state": _class_state(receiver),
        }
    if receiver is not None and not isinstance(receiver, ModuleType):
        return {
            "method": _hook_fingerprint(
                getattr(value, "__func__", None) or type(value), strict=strict
            ),
            "name": getattr(value, "__qualname__", None),
            "receiver": _bound(receiver, strict=strict),
        }
    qualname = getattr(value, "__qualname__", None)
    if not _is_function(value) or not isinstance(qualname, str):
        kind = cast(type, type(cast(object, value)))
        return {
            "instance": f"{kind.__module__}.{kind.__qualname__}",
            # Two classes of one name can still differ in what they call.
            "call": _hook_fingerprint(kind.__call__, strict=strict)
            if _is_function(kind.__call__)
            else None,
            "class_state": _class_state(kind),
            "state": _instance_state(value, strict=strict),
        }
    name = f"{getattr(value, '__module__', None)}.{qualname}"
    function = getattr(value, "__func__", value)
    code = getattr(function, "__code__", None)
    if not isinstance(code, CodeType):
        return name
    captured = partial(_bound, strict=True) if strict else _hook_captured
    cells = cast(tuple[Any, ...] | None, getattr(function, "__closure__", None)) or ()
    defaults = cast(tuple[Any, ...] | None, getattr(function, "__defaults__", None)) or ()
    shape: dict[str, Any] = {
        "name": name,
        "code": _code_shape(code),
        "defaults": [captured(item) for item in defaults],
        "closure": [captured(cell.cell_contents) for cell in cells],
    }
    keyword_defaults = cast(dict[str, Any] | None, getattr(function, "__kwdefaults__", None))
    # Added only when present, so a function without them keeps the fingerprint it had.
    if keyword_defaults:
        shape["kwdefaults"] = {
            key: captured(item) for key, item in sorted(keyword_defaults.items())
        }
    return shape


PASS_MODE_RESTORED: Final[str] = "restored"
PASS_MODE_CONTINUED: Final[str] = "continued"
PASS_MODE_FULL: Final[str] = "full"
#: A pass that stopped before choosing what to start from.
PASS_MODE_UNDECIDED: Final[str] = "undecided"


def _pass_mode(
    *, carried: bool, saved: bool, resumed: Any, saved_source: str = PASS_MODE_SAVED
) -> str:
    """How a pass came by the list it starts from, for the pass's summary line.

    ``carried`` is the view the previous call's pass left in memory, ``saved`` a turn's saved
    layout. A pass that could use neither starts from the stored history and puts every earlier
    decision back.
    """
    if resumed is not None:
        source = PASS_MODE_CARRIED if carried else saved_source
        return f"{source} {PASS_MODE_RESTORED if resumed.restored else PASS_MODE_CONTINUED}"
    if carried:
        return f"{PASS_MODE_FULL} ({PASS_MODE_CARRIED} declined)"
    if saved:
        return f"{PASS_MODE_FULL} ({saved_source} declined)"
    return f"{PASS_MODE_FULL} (nothing carried or saved)"


def _source_at(messages: list[Message], sources: int | None) -> Message | None:
    """The message after the first ``sources`` a host handed, the recall prompt not counted."""
    if sources is None:
        return None
    for message in messages:
        if _is_transient(message):
            continue
        if sources == 0:
            return message
        sources -= 1
    return None


def _before(messages: list[Message], message: Message) -> list[Message]:
    """``messages`` up to ``message``; all of them where it is not found.

    Found as itself, as a copy a replay put in its place, which shares its contents list, or
    by its id where that is durable.
    """
    for index, candidate in enumerate(messages):
        if candidate is message or candidate.contents is message.contents:
            return messages[:index]
    if durable_message_id(message.message_id):
        for index, candidate in enumerate(messages):
            if candidate.message_id == message.message_id:
                return messages[:index]
    return messages


@dataclass(frozen=True)
class _WorkerWrites:
    """One worker's side of the record writes it shares with the foreground's shed (#3358).

    Bound to the generation the worker started in, as its answers are: a worker retired by
    :meth:`_RecordMergeWork.cancel` can still run its cleanup after its replacement has a
    batch out, and must not clear it.
    """

    work: _RecordMergeWork
    generation: int

    def shed_groups(self) -> frozenset[str]:
        """Tool groups the foreground has shed since the worker took its list."""
        return self.work._shed  # pyright: ignore[reportPrivateUsage]

    def ask(self, groups: frozenset[str]) -> bool:
        """Name the batch about to be requested; False when the foreground has shed from it.

        Checked and registered under the shed's lock: a group is either shed before this, and
        the batch is chosen again without it, or spared after it.
        """
        work = self.work
        with work._shedding:  # pyright: ignore[reportPrivateUsage]
            if self.generation != work._generation:  # pyright: ignore[reportPrivateUsage]
                return True
            if groups & work._shed:  # pyright: ignore[reportPrivateUsage]
                return False
            work._asked = (self.generation, groups)  # pyright: ignore[reportPrivateUsage]
            return True

    def done(self) -> None:
        """No request is out: every answer is published or refused.

        Called on the event loop, so it does not wait for a shed: it clears only a batch this
        worker's generation registered, and a shed that already read the batch spares it once.
        """
        work = self.work
        if work._asked[0] == self.generation:  # pyright: ignore[reportPrivateUsage]
            work._asked = (self.generation, frozenset())  # pyright: ignore[reportPrivateUsage]


class _RecordMergeRun:
    """One run's identity and bindings, shared by its workers and their held answers."""

    def __init__(self) -> None:
        self.context = copy_context()

    def call[**P, R](self, callback: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs) -> R:
        """Isolate each hook's bindings from other callbacks and the worker task."""
        return self.context.copy().run(callback, *args, **kwargs)

    def closed(
        self,
        strategy: ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
        pending: int,
        discarded: int,
    ) -> None:
        self.call(
            strategy._merge_event,  # pyright: ignore[reportPrivateUsage]
            "worker_closed",
            phase="background",
            pending=pending,
            discarded=discarded,
        )
        if pending or discarded:
            # Without an observer this line is the only trace of batches asked again later.
            self.call(
                logger.info,
                "Background record merge closed with work unapplied: discarded=%d "
                "pending=%d; those batches are asked again later.",
                discarded,
                pending,
            )


class _RecordMergeWork:
    """Prepare isolated record answers; only a foreground pass may accept them."""

    def __init__(self) -> None:
        # Stream result and cleanup hooks can run in different readers' tasks.
        self._run = _RecordMergeRun()
        self._worker_run: _RecordMergeRun | None = None
        self._held_runs: dict[int, _RecordMergeRun] = {}
        self.strategy: ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy | None = None
        self.expected_state: dict[str, Any] | None = None
        self.defer_merges = False
        #: Leave an over-budget stored pass's summarizer work to a worker that outlives the run.
        self.defer_stored_chain = False
        # The running worker was handed a stored pass's chain; the next pass waits for it.
        self._stored = False
        self._history: list[Message] | None = None
        self._budget = 0
        self._generation = 0
        self._ready: list[_PreparedMerge | PreparedWrite] = []
        self._task: asyncio.Task[None] | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._worker: ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy | None = None
        self._worker_captured_guarded: bool | None = None
        # A retired worker whose completed merge sweep waits with the held merges.
        self._held_sweep: (
            tuple[ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy, bool | None] | None
        ) = None
        # Held by each of the worker's steps on its thread (_offload.steps_locked).
        self._worker_steps = threading.Lock()
        # Tool groups of the record write the worker has out, and those the foreground has shed
        # since the worker took its list. The two sides run on different threads: a shed and a
        # batch's registration each hold the lock, so neither sees half of the other. The batch
        # is kept with the generation that registered it and read only in that generation, so
        # one a cancelled worker left, or registers late, spares nothing.
        self._asked: tuple[int, frozenset[str]] = (0, frozenset())
        self._shed: frozenset[str] = frozenset()
        self._shedding = threading.Lock()
        # Merge batches the running worker has asked for, by record lineage, with the guards its
        # snapshot was taken and searched with. Appended on the worker's threads, read only.
        self._merging: list[tuple[tuple[str, ...], bool | None, bool | None]] = []
        # Only the foreground translates a lossless replacement back to its snapshot source.
        self.reshapes: dict[str, str] = {}
        self._merge_lock = threading.Lock()
        self._rewriting: frozenset[str] = frozenset()
        self._rewritten: set[str] = set()

    def bind(
        self,
        strategy: ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
        state: dict[str, Any] | None,
    ) -> bool:
        """Bind the work to ``strategy``; return whether ``state`` is what that strategy last saved.

        True only for the strategy already bound, whose own last snapshot this work remembers:
        the strategy then holds ``state`` already.
        """
        bound = self.strategy is strategy
        saved = self.expected_state is not None and state == self.expected_state
        if not bound or (self.expected_state is not None and not saved):
            self.cancel()
            if self.strategy is not None:
                self.strategy._background = None  # pyright: ignore[reportPrivateUsage]
        self.strategy = strategy
        strategy._background = self  # pyright: ignore[reportPrivateUsage]
        return bound and saved

    def remember(self, messages: list[Message], budget: int) -> None:
        self._history = messages
        self._budget = budget

    def cancel(self) -> None:
        if self.strategy is not None and (self._task is not None or self._ready):
            owner = self._worker_run or self._run
            discarded = Counter(self._held_runs.get(id(item), owner) for item in self._ready)
            if self._task is not None:
                discarded.setdefault(owner, 0)
            for run, count in discarded.items():
                pending = int(run is owner and self._task is not None and not self._task.done())
                run.closed(self.strategy, pending, count)
        self._generation += 1
        for task in self._tasks:
            task.cancel()
        self._task = None
        self._worker = None
        self._held_sweep = None
        self._history = None
        self._ready.clear()
        self._worker_run = None
        self._held_runs.clear()
        self.reshapes.clear()
        self.defer_merges = False
        self._stored = False

    async def close(self) -> None:
        if self.strategy is not None and self._worker is not None:
            self.strategy._remember_merge_outcomes(self._worker)  # pyright: ignore[reportPrivateUsage]
        self.cancel()
        if self.strategy is not None:
            self.strategy._background = None  # pyright: ignore[reportPrivateUsage]
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)

    def resume(self) -> None:
        """Capture the new run's context for its hooks and workers."""
        self._run = _RecordMergeRun()

    def retain(self) -> bool:
        """Detach this run's answers; a worker a stored pass did not start admits no more."""
        self._history = None
        if self.strategy is None or (
            self._task is None and not self._ready and self._held_sweep is None
        ):
            return False
        self.strategy._background = None  # pyright: ignore[reportPrivateUsage]
        self.defer_merges = self._task is not None and not self._task.done()
        if self._worker and (requests := self._worker._background_requests):  # pyright: ignore[reportPrivateUsage]
            requests.finish_run()
        return True

    async def start(self, response: list[Message]) -> None:
        if not any(c.type == "function_call" for m in response for c in m.contents):
            # The end-of-run pass can still consume a ready answer.
            self._history = None
            if self._task is None or self._task.done():
                self.defer_merges = False
            return
        if self._history is None or self.strategy is None:
            # No worker can start, so the foreground keeps its merges.
            return
        if self.strategy._host_strategies:  # pyright: ignore[reportPrivateUsage]
            # The next host pass can exclude any group once this call has a result.
            self._history = None
            self.defer_merges = False
            return
        self.defer_merges = True
        if self._task is not None:
            self._history = None
            return
        await self._start_worker(response)

    def reshape_lineages(
        self,
        messages: list[Message],
        groups: list[dict[str, Any]],
        plans: list[tuple[dict[str, Any], Message]] | None = None,
    ) -> dict[str, str]:
        """Pair each exact written replacement with the model-made span it replaces."""
        if self._task is None and not self._holds_merges():
            return {}
        if plans is None:
            plans = reshape_replacements(messages, groups)
        single = [{"start_index": 0, "end_index": 0}]
        return {
            written: original
            for group, replacement in plans
            if (original := source_lineage(messages, [group]))
            and (written := source_lineage([replacement], single))
        }

    def held_records(self, messages: list[Message]) -> frozenset[int]:
        """``end_index`` of each record a merge answer the next pass applies is made of.

        Those are the batches of ready answers and, while a worker runs or an answer of it waits,
        every batch it has asked for. A pass over its budget leaves them out of its rewrites: a
        record rewritten in between makes the paid-for answer unusable (``sources_edited``,
        #3618). A batch the worker refused stays held as long, and is rewritten on a later pass.
        """
        # Read first: a worker publishes its answer before it is done, so one of the two holds it.
        working = self._task is not None and not self._task.done()
        batches = [
            (item.record_lineages, item.captured_guarded, item.searched_guarded)
            for item in list(self._ready)
            if isinstance(item, _PreparedMerge) and item.record_lineages
        ]
        if working or self._holds_merges():
            batches.extend(list(self._merging))
        held: set[int] = set()
        for guards in dict.fromkeys(batch[1:] for batch in batches):
            found = _guarded_lineages(messages, *guards)
            for lineages, *batch_guards in batches:
                if tuple(batch_guards) == guards and (
                    groups := _guarded_batch(found, lineages, self.reshapes)
                ):
                    held.update(int(group["end_index"]) for group in groups)
        return frozenset(held)

    def reserve_rewrite(
        self,
        messages: list[Message],
        select: Callable[[], tuple[list[dict[str, Any]], list[str]]],
        *,
        held: bool,
    ) -> tuple[list[dict[str, Any]], list[str]]:
        """Retry selection if a worker claimed a source while the foreground sized its batch."""
        if self._task is None or self._task.done():
            return select()
        while True:
            since = len(self._merging)
            groups, bodies = select()
            if not groups:
                return groups, bodies
            sources = {key for group in groups if (key := source_lineage(messages, [group]))}
            sources |= {self.reshapes[key] for key in sources if key in self.reshapes}
            with self._merge_lock:
                if held or all(sources.isdisjoint(batch) for batch, _, _ in self._merging[since:]):
                    self._rewriting = frozenset(sources)
                    return groups, bodies

    def finish_rewrite(self, accepted: bool) -> None:
        with self._merge_lock:
            if accepted:
                self._rewritten.update(self._rewriting)
            self._rewriting = frozenset()

    def takes_stored_chain(self) -> bool:
        """Whether a stored pass may leave its chain to a worker started when it returns."""
        return self.defer_stored_chain and self._task is None

    async def start_stored(self, *, until: Message | None = None) -> None:
        """Start the worker a stored pass handed its chain to, on the list that pass left.

        ``until`` is the first message of that list the next run is not handed as it is, on a
        host that hands the finished run back in another form: the worker is given the list
        before it. No answer about what follows could be matched, so none is asked for.
        """
        if self._history is None or self.strategy is None or self._task is not None:
            return
        if until is not None:
            self._history = _before(self._history, until)
        self.defer_merges = True
        await self._start_worker([], stored=True)
        self._stored = self._task is not None
        if not self._stored:
            self.defer_merges = False

    async def _start_worker(self, response: list[Message], *, stored: bool = False) -> None:
        if self._history is None or self.strategy is None:
            return
        # A late answer still belongs to the run that started this worker.
        run = self._run
        generation = self._generation
        history, self._history = self._history, None
        strategy = self.strategy
        budget = self._budget
        # While merges are held, the worker only writes: a search would ask their batches again.
        search = not self.merges_ready()
        # Nor does it write the groups a held write covers.
        held = self._held_write_calls()

        def snapshot() -> tuple[BackgroundRecords, list[Message] | None, bool]:
            merges = search and (has_records(history) or has_records(response))
            strategy._note_model_record(history)  # pyright: ignore[reportPrivateUsage]
            writes = strategy._can_prepare_records()  # pyright: ignore[reportPrivateUsage]
            records = BackgroundRecords([], {}, 0, {})
            if not merges and not writes:
                return records, None, _reasoning_prefix_guard_on()
            messages = counted_history(history, response, strategy.tokenizer)
            tokens = included_token_count(messages)
            with _yielding_when(over_budget=tokens > budget, policy=strategy.overflow_policy):
                # Lifted even with no record yet: the worker's own writes are captured so too.
                with strategy._merge_guard():  # pyright: ignore[reportPrivateUsage]
                    guarded = _reasoning_prefix_guard_on()
                    if merges:
                        records = BackgroundRecords.capture(messages)
                write_history = (
                    write_snapshot(messages)
                    if writes and tokens > int(budget * strategy.tool_results.trigger_fraction)
                    else None
                )
                return records, write_history, guarded

        try:
            records, write_history, captured_guarded = await off_loop(run.call, snapshot)
        except Exception as error:
            self.defer_merges = False
            run.call(strategy._merge_event, "worker_failed", phase="background")  # pyright: ignore[reportPrivateUsage]
            run.call(
                logger.warning,
                "Background record snapshot failed (%s).",
                type(error).__name__,
            )
            return
        if generation != self._generation or self._task is not None:
            return
        prompt = self.strategy.merge_prompt
        run.call(strategy._merge_event, "worker_started", phase="background")  # pyright: ignore[reportPrivateUsage]

        def ready(
            sources: str,
            count: int,
            transcript: str,
            answer: _RecordAnswer,
            record_lineages: tuple[str, ...],
            record_spans: tuple[tuple[int, tuple[tuple[int, str], ...]], ...],
            searched_guarded: bool,
        ) -> None:
            if generation == self._generation:
                self._ready.append(
                    _PreparedMerge(
                        sources,
                        count,
                        transcript,
                        answer,
                        prompt,
                        record_lineages=record_lineages,
                        record_spans=record_spans,
                        captured_guarded=captured_guarded,
                        searched_guarded=searched_guarded,
                    )
                )
                if record_merge_observer.get() is not None:
                    worker._merge_event(  # pyright: ignore[reportPrivateUsage]
                        "answer_prepared", records=count, batch=_digest(f"{sources}:{answer.text}")
                    )

        def written(item: PreparedWrite) -> None:
            if generation == self._generation:
                self._ready.append(item)

        def asked(lineages: tuple[str, ...], searched_guarded: bool) -> bool:
            with self._merge_lock:
                if generation != self._generation or any(
                    key in self._rewriting or key in self._rewritten for key in lineages
                ):
                    return False
                self._merging.append((lineages, captured_guarded, searched_guarded))
                return True

        worker = self.strategy._record_worker(  # pyright: ignore[reportPrivateUsage]
            budget,
            partial(run.call, ready),
            lambda: generation == self._generation,
            admits_after_run=stored,
            asked=asked,
        )
        worker._background_records = records  # pyright: ignore[reportPrivateUsage]
        self._worker = worker
        self._worker_run = run
        self._asked = (self._generation, frozenset())
        self._shed = frozenset()
        self._merging = []
        self._rewriting = frozenset()
        self._rewritten.clear()
        if search:
            self.reshapes.clear()
        self._worker_captured_guarded = captured_guarded
        self._worker_steps = threading.Lock()
        self._task = asyncio.create_task(
            self._run_worker(
                strategy,
                worker,
                records.messages,
                self._worker_steps,
                write_history,
                written,
                search=search,
                held=held,
                writes=self.writes(),
            ),
            context=run.context.copy(),
        )
        self._tasks.add(self._task)
        self._task.add_done_callback(self._tasks.discard)

    @staticmethod
    async def _run_worker(
        host: ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
        worker: ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
        messages: list[Message],
        steps: threading.Lock,
        write_history: list[Message] | None,
        written: Callable[[PreparedWrite], None],
        *,
        search: bool = True,
        held: frozenset[str] = frozenset(),
        writes: _WorkerWrites | None = None,
    ) -> None:
        try:
            with steps_locked(steps), background_prompt_host(host, worker):
                if prompt_host_current():
                    await worker._prepare_record_merges(  # pyright: ignore[reportPrivateUsage]
                        messages, write_history, written, search=search, held=held, writes=writes
                    )
        finally:
            if writes is not None:
                writes.done()
            worker._log_merge_events("Compaction background worker finished")  # pyright: ignore[reportPrivateUsage]
            worker._background_records = None  # pyright: ignore[reportPrivateUsage]
            worker._record_answer_ready = None  # pyright: ignore[reportPrivateUsage]
            worker._record_batch_asked = None  # pyright: ignore[reportPrivateUsage]
            worker._record_work_current = None  # pyright: ignore[reportPrivateUsage]

    def _holds_merges(self) -> bool:
        return any(isinstance(item, _PreparedMerge) for item in self._ready)

    def _swept(self) -> bool:
        worker = self._worker
        return (
            self._task is not None
            and self._task.done()
            and worker is not None
            and worker._completed_merge_sweep is not None  # pyright: ignore[reportPrivateUsage]
        )

    def merges_ready(self) -> bool:
        """Whether :meth:`apply_ready` has a merge answer or a finished merge sweep to take in."""
        return self._holds_merges() or self._held_sweep is not None or self._swept()

    def writes_ready(self) -> int:
        """How many prepared record writes :meth:`apply_ready` has to take in."""
        return sum(isinstance(item, PreparedWrite) for item in self._ready)

    def _held_write_calls(self) -> frozenset[str]:
        return frozenset(
            call for item in self._ready if isinstance(item, PreparedWrite) for call in item.calls
        )

    def writes(self) -> _WorkerWrites:
        """What the worker started next reads and reports about its record writes."""
        return _WorkerWrites(self, self._generation)

    @contextmanager
    def shedding(self) -> Generator[None]:
        """Hold off a batch's registration while the foreground reads, sheds and reports."""
        with self._shedding:
            yield

    def awaited_writes(self) -> frozenset[str]:
        """Tool groups a record write is out for, or is ready for and not yet taken in."""
        generation, asked = self._asked
        current = asked if generation == self._generation else frozenset[str]()
        return current | self._held_write_calls()

    def shed(self, groups: frozenset[str]) -> None:
        """Tell a running worker the tool groups shed, inside :meth:`shedding` (#3358)."""
        if self._task is not None and not self._task.done():
            self._shed = self._shed | groups

    async def _apply_prepared(
        self,
        strategy: ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
        messages: list[Message],
        hold: bool,
        reason: str | None,
        over: bool,
        waiting: set[int],
    ) -> tuple[bool, bool]:
        """Apply what is ready unless held; also say whether a merge answer was among it.

        A write prepared ahead of recall stopping stays for a later pass while the prompt is
        within the budget: the model may yet write its own record of those groups (#3358).
        """
        if hold:
            return False, False
        prepared, self._ready = self._ready, []
        if not over and strategy._writes_wait_for_recall():  # pyright: ignore[reportPrivateUsage]
            self._ready = [item for item in prepared if isinstance(item, PreparedWrite)]
            prepared = [item for item in prepared if not isinstance(item, PreparedWrite)]
            for item in self._ready:
                if id(item) not in waiting:
                    waiting.add(id(item))
                    strategy._merge_event("write_deferred", reason="recall_unanswered")  # pyright: ignore[reportPrivateUsage]
        for item in prepared:
            self._held_runs.pop(id(item), None)
            if reason is not None and isinstance(item, PreparedWrite):
                strategy._merge_event("write_applied", reason=reason)  # pyright: ignore[reportPrivateUsage]
        merged = any(isinstance(item, _PreparedMerge) for item in prepared)
        changed = await strategy._apply_record_answers(messages, prepared)  # pyright: ignore[reportPrivateUsage]
        return changed, merged

    async def apply_ready(
        self,
        messages: list[Message],
        *,
        hold: bool = False,
        reason: str | None = None,
        over: bool = False,
    ) -> bool:
        """Take in ready answers; ``hold`` keeps them, and a finished sweep, for a later pass.

        ``over`` says the prompt is over its budget, which takes in a write prepared ahead of
        recall stopping.

        With ``reason``, each write taken in is counted ``write_applied[reason]`` and a pass
        that takes in a merge answer or sweep ``ready_applied[reason]``, as they are drained,
        so a chain that takes in later answers too is counted more than once:
        the worker can publish more while this waits for it or applies the first batch.
        """
        strategy = self.strategy
        if strategy is None:
            return False
        if self._stored and self._task is not None and not self._task.done():
            # The stored pass left its list over the budget for these answers, so a pass that
            # sends waits for those in flight. What is left is its own chain's, under
            # chain_seconds rather than the worker's longer deadline.
            if self._worker is not None and self._worker._background_requests is not None:  # pyright: ignore[reportPrivateUsage]
                self._worker._background_requests.stop_admitting()  # pyright: ignore[reportPrivateUsage]
            waited = monotonic()
            await asyncio.wait({self._task})
            logger.info(
                "Compaction waited %.3f seconds for the record work the previous run's stored "
                "pass handed over.",
                monotonic() - waited,
            )
        waiting: set[int] = set()
        changed, merged = await self._apply_prepared(
            strategy, messages, hold, reason, over, waiting
        )
        # A worker step still writing what the search found is not read half way: the next
        # pass reads it instead. A finished worker holds no step, so its search is always read.
        if self._worker is not None and self._worker_steps.acquire(blocking=False):
            try:
                strategy._remember_record_search(self._worker)  # pyright: ignore[reportPrivateUsage]
            finally:
                self._worker_steps.release()
        if self._task is not None and self._task.done():
            worker = self._worker
            self._worker = None
            self._task = None
            if self._worker_run is not None:
                # A warm cache can hold answers across several workers and runs.
                for item in self._ready:
                    self._held_runs.setdefault(id(item), self._worker_run)
                self._worker_run = None
            if worker is not None:
                # The worker can publish its last answers while the foreground applies the first.
                if self._ready:
                    late, late_merged = await self._apply_prepared(
                        strategy, messages, hold, reason, over, waiting
                    )
                    changed = late or changed
                    merged = merged or late_merged
                if self._stored or (
                    worker._background_requests and worker._background_requests.closed  # pyright: ignore[reportPrivateUsage]
                ):
                    self.defer_merges = False
                self._stored = False
                if worker._lossy_lineages:  # pyright: ignore[reportPrivateUsage]
                    await off_loop(
                        strategy._remember_lossy_merges,  # pyright: ignore[reportPrivateUsage]
                        messages,
                        worker,
                        self._worker_captured_guarded,
                    )
                if worker._completed_merge_sweep is not None:  # pyright: ignore[reportPrivateUsage]
                    # A later worker writes only, so this stays the sweep to apply.
                    self._held_sweep = (worker, self._worker_captured_guarded)
        if not hold and self._held_sweep is not None:
            (worker, guarded), self._held_sweep = self._held_sweep, None
            merged = True
            changed = (
                await strategy._apply_completed_merge_sweep(  # pyright: ignore[reportPrivateUsage]
                    messages, worker, captured_guarded=guarded
                )
                or changed
            )
        if merged and reason is not None:
            strategy._merge_event("ready_applied", reason=reason)  # pyright: ignore[reportPrivateUsage]
        return changed


class CompactionBudgetExceeded(ValueError):
    """The composed strategy could not fit the prompt without removing protected material."""

    def __init__(self, tokens: int, budget: int) -> None:
        self.tokens = tokens
        self.budget = budget
        super().__init__(
            f"Compacted prompt has {tokens} tokens, exceeding max_input_tokens={budget}."
        )


class CompactionPendingResultBudgetExceeded(CompactionBudgetExceeded):
    """Budget refusal with unstored results for calls already in history.

    ``pending_results`` retains the input message objects. The host must persist those results
    or roll back their stored calls before retrying the conversation.
    """

    def __init__(self, tokens: int, budget: int, pending_results: tuple[Message, ...]) -> None:
        self.pending_results = pending_results
        super().__init__(tokens, budget)


@contextmanager
def _release_shed_holds(messages: list[Message]) -> Generator[None]:
    """Temporarily release record and refetch notice holds for whole-group shedding."""
    held = [
        message
        for message in messages
        if is_preserved(message)
        and message.additional_properties.get(PRESERVE_REASON_KEY)
        in {PRESERVE_REASON_UNCOVERED, PRESERVE_REASON_UNRECORDED, REFETCHABLE_HOLD}
    ]
    for message in held:
        set_preserved(message, preserved=False)
    try:
        yield
    finally:
        for message in held:
            set_preserved(message, preserved=True)


@contextmanager
def _sparing_awaited_writes(
    messages: list[Message], awaited: frozenset[str]
) -> Generator[list[list[Message]]]:
    """Keep the tool groups a record write is out for from the shed; yield those groups (#3358).

    The shed takes the oldest unrecorded groups, which are the ones the worker writes first, so
    without this an answer that takes longer than a tool round finds its groups gone. Each
    message is left exactly as it was found.
    """
    spared: list[list[Message]] = []
    restore: list[tuple[Message, bool, Any]] = []
    if awaited:
        for key, group in unique_tool_groups(messages).items():
            members = messages[group["start_index"] : group["end_index"] + 1]
            if key not in awaited or any(_is_excluded(message) for message in members):
                continue
            spared.append(members)
            for message in members:
                if not is_preserved(message):
                    properties = message.additional_properties
                    restore.append(
                        (message, PRESERVED_KEY in properties, properties.get(PRESERVED_KEY))
                    )
                    properties[PRESERVED_KEY] = True
    try:
        yield spared
    finally:
        for message, present, value in restore:
            if present:
                message.additional_properties[PRESERVED_KEY] = value
            else:
                message.additional_properties.pop(PRESERVED_KEY, None)


#: One of the two phases, which is what walking :attr:`.strategies` hands back.
_Phase = (
    ToolResultAnchoredSummarizationCompactionStrategy
    | UserTurnAnchoredSummarizationCompactionStrategy
)

#: What one attempt to replace the records ended as.
_Consolidation = Literal[
    "accepted", "rejected", "lossy", "incomplete", "failed", "skipped", "rate_limited"
]
_MergeStop = Literal["failed", "rate_limited"]

#: Shared time allowance for the chain's merges, user fold and record rewrites.
DEFAULT_CHAIN_SECONDS: Final[float] = 30.0


class SameAs(StrEnum):
    """A setting that takes the value of another setting of the same strategy."""

    CHAIN_SECONDS = "chain_seconds"


_DEFAULT_RECORD_WRITE_SECONDS: Final[float] = 5.0
_DEFAULT_WORKER_RECORD_WRITE_SECONDS: Final[float] = 120.0


# Start near 39k transcript tokens for an 8k cap, leaving room for reasoning.
_INITIAL_WRITE_RATIO: Final[float] = 1 / 6


@dataclass
class _RecordWriteDeadlines:
    """A session's record batch sizing and deadline warning history."""

    max_groups: int | None = None
    empty_stops: int = 0
    warned: bool = False
    output_ratio: float = _INITIAL_WRITE_RATIO

    def observe(self, transcript_tokens: int, output_tokens: int) -> None:
        """Smooth the output cost of a complete write over changes in result density."""
        self.output_ratio = 0.75 * self.output_ratio + 0.25 * output_tokens / transcript_tokens

    def halve(self, groups: int) -> bool:
        """Make the next batch half of this one; False when one group cannot be split.

        Never larger than a limit already learned: the requests of one wave differ in size, and
        a larger one judged after a smaller one must not raise it.
        """
        if groups <= 1:
            return False
        half = (groups + 1) // 2
        self.max_groups = half if self.max_groups is None else min(half, self.max_groups)
        return True

    def expired(self, groups: int, *, progress: bool, worker: bool) -> None:
        if worker:
            self.halve(groups)
        if not progress:
            self.empty_stops += 1
        if self.empty_stops >= 2 and not self.warned:
            self.warned = True
            logger.warning(
                "Compaction repeatedly reached the record write deadline without writing a "
                "record; uncovered tool groups remain eligible for shedding."
            )
        else:
            logger.info("Compaction stopped writing records at this pass's write deadline.")


#: Rewrites of the record the chain may try on one pass, each asking for more compression.
#:
#: **Two.** Each attempt costs a summarizer call and, if kept, rewrites a preserved message the
#: cached prefix runs through, so the number is a bound on spend and on breaks rather than a
#: patience setting. One is the rewrite that pays most: the first request is the one that finds
#: the wording a record can lose. The second is there because the first may be kept and still not
#: be enough, and the second asks for markedly less. A third would ask a record of values to fall
#: to about a fifth of its length while keeping every value verbatim, which is below the floor the
#: values themselves set on a record written to carry them; beyond that point attempts are
#: rejected as no smaller, or kept by dropping what the instruction says to keep, and neither is
#: worth a call. Zero switches the step off. The bound is per pass: a prompt that stays over the
#: budget meets the chain again on the next one, where an attempt already refused on the same
#: record is skipped rather than asked again -- see ``_rewrite_records``.
DEFAULT_HARDER_ATTEMPTS: Final[int] = 2

#: The least time one rewrite is taken to need when counting how many a chain has time for.
_MIN_REWRITE_SECONDS: Final[float] = 0.001

#: Records the rewrite estimate may render for each record and attempt before it gives up. Sizing a
#: batch reads about three times what it holds, unless no prefix of it fits a request.
_ESTIMATE_READS_PER_RECORD: Final[int] = 64

#: How much shorter each successive rewrite is asked to be, as a share of the record's length.
#:
#: Attempt ``k`` asks for about ``0.6 ** k`` of it: 60%, then 36%. A share rather than a token
#: count, because the summarizer can judge a proportion of the text in front of it and cannot
#: count tokens; and stated as an aim, because a record that meets it by dropping values is the
#: failure the instruction beside it is there to forbid.
_HARDER_RATIO: Final[float] = 0.6

#: Share of the records a harder rewrite replaces that it must remove to be kept.
#:
#: **A tenth, a quarter of what the mildest attempt asks for.** A kept rewrite is a new record
#: with every attempt open again, so on a prompt that stays over the budget an answer that
#: trims a hundredth buys ``harder_attempts`` more requests on the next pass, and on the one
#: after. When each kept rewrite removes a tenth, the first attempt's aim is met in five
#: requests; when each removes a hundredth, it takes fifty. An answer under the floor is refused
#: like one that is no smaller, and the record stands until it changes. Zero keeps any smaller
#: answer.
DEFAULT_REWRITE_GAIN_FRACTION: Final[float] = 0.1

#: Share of the tokens behind the chain's earliest edit that a firing of the chain must remove.
#:
#: **The chain's hysteresis, and derived from the break-even every other threshold here comes
#: from.** The chain starts only when the prompt is over the input budget. Stopping as soon as
#: the prompt fits leaves it just under the budget, where the next turn's growth puts it back
#: over and the chain fires again. Every firing edits early in the prompt -- a record sits where
#: the earliest tool results were, a user summary straight after the first user turn, narration
#: in the oldest part of the band -- so every firing re-bills nearly the whole prompt, and a chain
#: without hysteresis fires on nearly every call: measured, a 38% cache hit rate against the
#: uncompacted control's 98%.
#:
#: A firing is an edit, and :data:`~._anchored.DEFAULT_MIN_GAIN_FRACTION` already prices one:
#: an edit that re-bills the ``B`` tokens behind it repays itself over ``T`` further calls only
#: when it removes ``R > B * (p - c) / (p + T * c)``, where ``p`` and ``c`` are the uncached
#: and cached prices -- its docstring carries the derivation. The chain has no choice about
#: *whether* to edit, since the prompt is over the budget, but it does choose *how much* to
#: remove once it has, and the re-bill of ``B`` is paid either way. So a firing is made to
#: pass the same test: it goes on, past the budget, until it has removed at least this share
#: of the tokens behind the earliest edit it made -- ``B`` measured on the pass, from where the
#: first changed message sat in the prompt the chain started from. A firing that stopped at the
#: budget removed the few hundred tokens of one turn's growth for a re-bill of the whole prompt,
#: which is the loss that inequality exists to refuse, and bought another such firing on the
#: next call. One removing ``R`` leaves room for about ``R`` tokens of growth before the next.
#:
#: **The same number as the anchored floor, on purpose**: the same prices and the same twenty
#: remaining calls give the same share, and a second constant would be a second place for them to
#: drift apart. At a tenth of the uncached rate for a cached token, the formula reads 0.30 at twenty
#: calls -- the default's rounding -- 0.45 at ten and 0.18 at forty.
#:
#: **A target, not a promise.** The steps are what they are: a record merge runs once per set
#: of records, a user fold once, the harder rewrites a bounded number of times, and the
#: fallback sheds narration and nothing else. When they cannot reach the target the chain stops
#: where they left the prompt, exactly as it stops over the budget when they cannot reach that;
#: ``CHAINSHORT`` counts those firings and ``CHAINTARGET`` the ones that reached it. Zero is the
#: old behaviour: the target is the budget.
DEFAULT_CHAIN_GAIN_FRACTION: Final[float] = DEFAULT_MIN_GAIN_FRACTION

#: Rounds the chain's fallback may run on one pass, when its own shedding moves the target.
#:
#: The target is a share of the tokens behind the earliest edit, and the fallback may make an
#: edit earlier than any before it, so the target it was handed can move below where it
#: stopped. It is handed the new one and runs again, which it may do this many times in all.
#: Bounded so a termination mistake cannot loop inside a chat client; in practice the second
#: round is the last, because the fallback sheds oldest first and its first shed is its
#: earliest.
_MAX_FALLBACK_ROUNDS: Final[int] = 3

#: Batch prefixes one record-merge sweep may render and count while looking for batches.
#:
#: Finding a batch of ``k`` records takes about ``2 * log2(k)`` of them, so this is some sixteen
#: batches of eight, more than a sweep that stops at the record share needs. What it bounds is
#: a search over longer runs from a start whose pair does not fit, which runs only with
#: ``run_past_limit_factor`` above one or ``None``: token counts need not grow with text, so
#: there one failed prefix proves nothing. A sweep that spends them stops, and the next one
#: resumes each start where this one left it, so it goes on from where the last left off. A
#: record that does not fit alone is passed over without a search and costs none of them.
_MAX_BATCH_PROBES: Final[int] = 128

#: How far past the request cap a run may count and still be searched over longer runs.
#:
#: **One: a run over the cap ends the search from its start**, which goes on to the runs starting
#: at the next record. Appending a record adds its text, so with an ordinary tokenizer no longer
#: run from the same start fits once one does not, and searching on would cost one probe per
#: remaining record: a front of records too large to merge in pairs then spent every sweep before
#: the search reached the records behind it.
DEFAULT_RUN_PAST_LIMIT_FACTOR: Final[float] = 1.0

#: Share of the sending budget the active records may hold once the chain has started.
#:
#: **Nothing else bounds their total.** Every record is preserved for the run and
#: ``record_target_tokens`` sizes one record, not how many there are, so on a long tool-heavy run
#: the records alone can outgrow the budget; the overflow shed may take only unrecorded history,
#: and every pass then ends over the budget. Past this share the chain merges the oldest records
#: in batches; see ``_merge_batches``. **Half**, leaving the rest for what no merge can shrink:
#: the head and tail, user turns, and the tool work the next record will cover. A judgment rather
#: than a measurement. ``None`` switches the bound off, and with it the batch limit on record
#: requests.
DEFAULT_RECORD_BUDGET_SHARE: Final[float] = 0.5

#: Model responses the user half waits through for a record that is due, before acting anyway.
#:
#: **Two, and it is the re-force layer's number for the re-force layer's reason**, counted in a
#: different unit. The wait begins on the pass that finds the prompt over the line with a record
#: due. The recall middleware decides on the exit of that pass's call and pins the call after
#: it, so the first response the wait sees is the deciding call's own, and it cannot be the
#: record. The second is the pinned call's. If the model wrote the record, the follow-up call's
#: pass finds it and ends the wait as a completed cycle before the count is read. If the model
#: did anything else -- ignored the pin, was cut off, had the option refused -- the count
#: reaches two on the next pass, the record was not written, and the user half acts. Waiting
#: longer would keep the prompt over the line on the evidence of an ask that has already failed;
#: waiting less would give up on a pass that could not have seen the record. See
#: ``_toolsummary._REFORCE_ARRIVAL_PASSES``, whose argument this is.
#:
#: **Responses rather than passes, because the live path runs two passes per call.** The
#: strategy runs over the copies sent on a call and again over the store after the turn, so a
#: bound of two *passes* would be spent on the crossing turn's own two lists and expire on the
#: pinned call's pass, before the model had written anything. A response is counted off the
#: conversation itself -- an assistant message, see :func:`_responses` -- so the store pass and
#: the next call's copy pass read the same number for the same point in the conversation, and
#: one crossing cannot be counted twice.
_RECORD_WAIT_RESPONSES: Final[int] = 2

#: What the summarizer is asked when the chain merges the active records into one.
#:
#: Generic on purpose, in the sense the acceptance rule is: nothing in it names any workload's
#: codes or scopes. Values are to be copied verbatim because a record is exactly the place where a
#: value that cannot be reconstructed survives; wording is to be cut because that is what a merge
#: can remove without losing anything a later question could need.
DEFAULT_RECORD_MERGE_PROMPT: Final[str] = (
    "The numbered texts below are compaction records: each is an account of tool results an "
    "agent received earlier in a conversation, written so those results could be removed. "
    "Write one record that replaces all of them. Copy every identifier, code, number, date, "
    "name and other exact value verbatim, from every record; do not paraphrase, round, "
    "abbreviate or drop any of them. Remove what the records repeat and cut wording, not "
    "values. Reply with the record text only."
)


def _rewrite_percent(attempt: int) -> int:
    return round(100 * _HARDER_RATIO**attempt)


def harder_record_prompt(attempt: int) -> str:
    """Return what the summarizer is asked on the ``attempt``-th rewrite of the record.

    Each attempt asks for a smaller share of the record's length -- see :data:`_HARDER_RATIO` --
    and keeps the same generic rule about what may not be cut. Several records are handed over
    together when an earlier merge was refused, and the instruction covers that case rather than
    leaving a rewrite of several to be read as a rewrite of the first.

    Args:
        attempt: One for the first rewrite on a pass, two for the second, and so on.

    Returns:
        The system prompt.
    """
    percent = _rewrite_percent(attempt)
    return (
        "Rewrite the compaction record below so that it is at most about "
        f"{percent}% of its current length. Keep every identifier, code, number, date, name and "
        "other exact value verbatim: do not paraphrase, round, abbreviate or drop any of them. "
        "Cut wording instead -- repetition, explanation, connecting prose and formatting. If "
        "several numbered records are given, write one record that carries the values of all of "
        "them. Reply with the record text only."
    )


#: Share of the output cap a record answer is asked to stay within. Reasoning spends part of the
#: same allowance on providers that count it as output, and a model's sense of its own length is
#: approximate.
RECORD_ANSWER_BUDGET_SHARE: Final[float] = 0.8
#: Words per token for stating the budget in words too: a model judges words better than tokens,
#: and record text, dense with identifiers and numbers, runs below the prose rate of 0.75.
_RECORD_WORDS_PER_TOKEN: Final[float] = 0.6

#: Why a merge batch is not asked when its required values cannot fit the answer budget.
_SKIP_NO_ANSWER_ROOM: Final[str] = "required_values_over_budget"
#: A batch's distinct values, the values its merge must keep, their tokens and the answer budget.
_AnswerOverflow = tuple[int, int, int, int]


def _source_keys(contents: Iterable[Content]) -> list[tuple[str, ...]]:
    """What a message is told by in the two forms a host can hold it in: its results or text."""
    contents = [*contents]
    results = [("result", str(c.call_id)) for c in contents if c.type == "function_result"]
    text = tuple(c.text for c in contents if c.type == "text" and c.text)
    return [*results] or ([("text", *text)] if text else [])


def _was_sent(messages: list[Message], sources: Iterable[Iterable[Content]]) -> bool:
    """Whether a call that was sent ``sources`` was sent the last of ``messages``, so all of them.

    Occurrences are compared, as a call id and a user's words can both be used again.
    """
    last = set(_source_keys(messages[-1].contents))

    def occurrences(lists: Iterable[Iterable[Content]]) -> Counter[tuple[str, ...]]:
        return Counter(key for contents in lists for key in _source_keys(contents) if key in last)

    return bool(last) and occurrences(m.contents for m in messages) == occurrences(sources)


def _without_sent(answer: list[Message], carried: CarriedView) -> list[Message]:
    """The assistant messages ``answer`` adds to those the last call's input already ended with."""
    sent: list[list[tuple[str, ...]]] = []
    for standing, contents in zip(
        reversed(carried.standing), reversed(carried.contents), strict=True
    ):
        if standing is None or standing.role != "assistant":
            break
        sent.insert(0, _source_keys(contents))
    known = [_source_keys(message.contents) for message in answer[: len(sent)]]
    # One told by neither results nor text could be another message: count it again.
    return answer[len(sent) :] if all(sent) and sent == known else answer


def _record_answer_tokens(max_tokens: int) -> int:
    return int(max_tokens * RECORD_ANSWER_BUDGET_SHARE)


def _record_part_limit(max_tokens: int) -> int:
    """Source tokens whose expected 90% answer fits the target output budget."""
    return _record_answer_tokens(max_tokens) * 10 // 9


def record_answer_budget(max_tokens: int) -> str:
    """Return the sentence that tells the summarizer how long its record may be.

    ``max_tokens`` is a hard stop the provider applies and never shows the model, so without
    this a model writes the record its prompt asks for and is cut off, losing every value past
    the cut. Told the budget, the model can fit the record to it, and keeping most values is
    better than keeping none: an answer, cut off or not, that keeps the coverage share is
    accepted, and one that does not is split.

    Args:
        max_tokens: The output cap the request is sent with.

    Returns:
        A sentence to append to a merge or rewrite prompt.
    """
    budget = _record_answer_tokens(max_tokens)
    return (
        f" Your reply is cut off after {max_tokens:,} tokens, and whatever does not fit is "
        f"lost. Keep the record within about {budget:,} tokens, roughly "
        f"{int(budget * _RECORD_WORDS_PER_TOKEN):,} words; if every value cannot fit, keep as "
        "many as fit and cut everything else first, rather than run past it."
    )


#: Heads the values a merge request lists behind its records.
RECORD_VALUES_HEADING: Final[str] = "Values to keep:"
#: What a merge prompt says of that list. The values are the records' text, so they stay out of it.
RECORD_VALUES_INSTRUCTION: Final[str] = (
    f' Behind the records, under "{RECORD_VALUES_HEADING}", are exact values taken from them, one '
    "to a line. The record must contain every one of them exactly as written there. Do not copy "
    "the list itself or its heading into the record."
)


def _values_list(values: Iterable[str]) -> str:
    return "\n".join(["\n", RECORD_VALUES_HEADING, *sorted(values)])


def _values_by_part(values: frozenset[str], parts: list[str]) -> list[frozenset[str]]:
    """Which of the records' ``values`` each part of their text holds.

    A value reads otherwise in a part than in its record where the record is JSON, decoded only
    when whole. One no part reads as a value is looked for as written, and as JSON escapes it.
    """
    held = [values & _distinctive_tokens(part) for part in parts]
    for value in values.difference(*held):
        forms = {value, json.dumps(value)[1:-1], json.dumps(value, ensure_ascii=False)[1:-1]}
        for index, part in enumerate(parts):
            if any(form in part for form in forms):
                held[index] |= {value}
    return held


def _meets_gain_floor(saved: int, replaced: int, fraction: float) -> bool:
    """Return whether ``saved`` of ``replaced`` tokens is at least ``fraction`` of them.

    Compared as a ratio. The product ``fraction * replaced`` can round up past a saving that
    meets the floor exactly, as ``0.14 * 100`` does, and would refuse it.
    """
    return saved / replaced >= fraction


#: Where a round that is not plain tool calls stood, for the pass line.
_LAST_ROUND: Final[str] = "last round of the pass before"
_ADDED_ROUND: Final[str] = "added round"


def _refused_round(where: str, last: list[Message]) -> tuple[str, ...]:
    """Name where a refused round stood and the extra properties it carries."""
    keys = round_properties(last[0], last[1]) if len(last) == 2 else ()
    return (where, *(f"property {key}" for key in keys))


def _responses(messages: list[Message]) -> int:
    """Count the model's responses in the conversation: the clock the user half's wait runs on.

    Excluded messages count too, because the clock measures how far the conversation has gone
    and not what is sent. A record the model writes is an assistant message, but the pass that
    sees it ends the wait as an arrival before the count is read.

    **A compaction's own insertions are not responses, and are subtracted.** The anchored
    fallback's notes and the records the chain writes are assistant messages the model never
    sent. The chain keeps its decisions on every list
    (:meth:`ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy._keep_decisions`), so a
    merged record or a shed note is put back on a pass under the budget, which a held pass is,
    and counted as a response it would end a wait a response early.
    """
    return sum(
        1
        for message in messages
        if message.role == "assistant"
        and not _is_marker(message)
        and not _is_written_record(message)
    )


_numbered_records = numbered_records


def _transcript(
    messages: list[Message], groups: list[dict[str, Any]], *, bodies: list[str] | None = None
) -> str:
    """Return the numbered record bodies a merge or rewrite of ``groups`` hands the summarizer.

    Also the key a refusal is remembered by. It is the records' content and nothing else -- no
    position, no object, no pass -- so the copies sent on a call and the store after it, which
    hold the same records at different positions in different objects, give the same key, as
    they must for a kept answer to be put back at all.
    """
    return _numbered_records(record_bodies(messages, groups) if bodies is None else bodies)


def _same_tool_segment_ends(tools: list[frozenset[str]]) -> list[int]:
    """Return, per record, where the run a merge batch from it may take ends.

    Two or more adjacent records covering the same tools form a run of their own; the records
    between such runs form one together. A batch never crosses from one run into another.
    """
    ends = [0] * len(tools)
    start = 0
    while start < len(tools):
        end = start + 1
        while end < len(tools) and tools[end] == tools[start]:
            end += 1
        if end - start < 2:
            end = start + 1
            while end < len(tools) and not (end + 1 < len(tools) and tools[end] == tools[end + 1]):
                end += 1
        for index in range(start, end):
            ends[index] = end
        start = end
    return ends


def _included_key(base: ReplayView, message: Message) -> str:
    """Fingerprint an excluded ``message`` as it would read included, without a copy of it."""
    if base.key_cache is None:
        return _message_key(message, as_included=True)
    return base.key_cache.key(message, as_included=True, retain=False)


def _may_be_record(message: Message) -> bool:
    return _is_written_record(message) or any(
        content.type == "function_call" and content.name == RECALL_TOOL_NAME
        for content in message.contents
    )


def _written_keys(edit: RecordEdit) -> set[str]:
    """Fingerprint the records a merge writes."""
    assert edit.text is not None
    records = merged_record_messages(edit.text, source_key_lineage(edit.sources))
    return {ReplayView([record]).message_key(0) for record in records}


def _record_values(bodies: list[str]) -> set[str]:
    return {value for body in bodies for value in _distinctive_tokens(body)}


def _digest(text: str) -> str:
    """Key a decision by a record's text without storing the text in session state."""
    return hashlib.sha256(text.encode()).hexdigest()


#: Keeps what was remembered of merges asked without their values listed apart from the others.
_LISTED_VALUES_POLICY: Final[str] = "\0values listed"

_REFUSAL_DIGEST: Final[str] = "digest"
_REFUSAL_COUNT: Final[str] = "count"
_REFUSAL_POLICY: Final[str] = "policy"


_KEPT_HEAD: Final[str] = "head"
_KEPT_CHARS: Final[str] = "chars"
_KEPT_JOURNAL_TEXT: Final[str] = "journal_text"


@dataclass(frozen=True)
class _Kept:
    """A kept replacement of a run of records, found again by the digest of its transcript.

    ``head`` and ``chars`` are the transcript's first line, digested, and its length. Both
    can be told of a run of records from its bodies alone, so a run is rendered and digested
    only when a kept replacement has its first line, its count and its length.
    """

    text: RecordText
    head: str
    chars: int

    @classmethod
    def of(cls, text: RecordText, transcript: str) -> _Kept:
        return cls(text, _head(transcript), len(transcript))


def _head(transcript: str) -> str:
    """The digest of a transcript's first line, which is the first line of its first record.

    Not of the whole first record: where it ends cannot be read back from a transcript stored
    without it, since a record can hold a line that reads as the next record's number.
    """
    return _digest(transcript.partition("\n")[0])


def _numbering_chars(count: int) -> int:
    """What ``numbered_records`` adds to ``count`` bodies: each one's number and the joins.

    Counted by how many numbers have each width, so a long history costs a few steps.
    """
    if count < 1:
        return 0
    digits, lowest, width = 0, 1, 1
    while lowest <= count:
        digits += (min(count, lowest * 10 - 1) - lowest + 1) * width
        lowest *= 10
        width += 1
    return digits + len(". ") * count + count - 1


def _refusal_key(key: tuple[str, int, str]) -> tuple[str, int, str]:
    """A record request's key with its transcript as a digest.

    A refused merge or rewrite is only ever compared with a later request, never read back,
    and the transcript is the whole batch: kept whole, each refusal is stored and loaded with
    every save of the session.
    """
    transcript, count, policy = key
    return _digest(transcript), count, policy


def _refusal_states(refusals: set[tuple[str, int, str]]) -> list[dict[str, Any]]:
    return [
        {_REFUSAL_DIGEST: digest, _REFUSAL_COUNT: count, _REFUSAL_POLICY: policy}
        for digest, count, policy in sorted(refusals)
    ]


def _stored_refusal(entry: dict[str, Any] | str) -> tuple[str, int, str] | None:
    """A refusal in session state, as it is compared (:func:`_refusal_key`), or None.

    An entry written with its transcript is digested here. One without its source count and
    prompt cannot suppress another request.
    """
    if isinstance(entry, str):
        return None
    if _REFUSAL_DIGEST in entry:
        return entry[_REFUSAL_DIGEST], entry[_REFUSAL_COUNT], entry[_REFUSAL_POLICY]
    if "source_count" in entry and "prompt" in entry:
        return _refusal_key((entry["transcript"], entry["source_count"], entry["prompt"]))
    return None


def _stored_refusals(entries: list[dict[str, Any] | str]) -> set[tuple[str, int, str]]:
    """The merge refusals in session state (:func:`_stored_refusal`)."""
    return {key for entry in entries if (key := _stored_refusal(entry)) is not None}


#: A Mersenne prime and a fixed base for the polynomial hash a batch sweep combines record
#: digests with: shared prefix sums give the digest of any run of records in constant time, so
#: a start checks what it searched against the records standing without hashing them again.
_RUN_MODULUS: Final[int] = (1 << 521) - 1
_RUN_BASE: Final[int] = int(hashlib.sha256(b"maf-compaction record runs").hexdigest(), 16)


def _is_excluded(message: Message) -> bool:
    """Return whether ``message`` carries the exclusion flag."""
    return bool(message.additional_properties.get(EXCLUDED_KEY, False))


def _guard_as(guarded: bool | None) -> AbstractContextManager[None]:
    """Hold the reasoning-prefix guard at ``guarded``; None leaves the current scope's."""
    return nullcontext() if guarded is None else _reasoning_prefix_guarded(guarded)


def _lifted_if(guarded: bool | None) -> AbstractContextManager[None]:
    """Lift the guard for work judged with it lifted; otherwise keep the current scope's.

    For judging an edit and matching cached answers, which only need the batch eligible. Repeating
    a snapshot needs :func:`_guard_as`: its gaps depend on the exact set of eligible records.
    """
    return _reasoning_prefix_guarded(False) if guarded is False else nullcontext()


def _yielding_when(*, over_budget: bool, policy: str) -> AbstractContextManager[None]:
    """The reasoning-prefix guard yields only over budget under the ``"shed"`` policy.

    That shed edits the prefix anyway. Under ``"raise"`` the host keeps its local refusal.
    """
    return (
        _reasoning_prefix_yields_to_budget() if over_budget and policy == "shed" else nullcontext()
    )


@dataclass(frozen=True, slots=True)
class _Searched:
    """How far a batch search from one start record got, and what it found there."""

    #: Records from the start the search's answer was decided on.
    covered: int
    #: The digest of those records' run, so the answer holds only while they stand unchanged.
    records: str
    #: The batch found, in records, or 0 for no run within ``covered`` that fits.
    batch: int = 0
    #: Whether where the records ended decided the answer too, so a record appended reopens it.
    ended: bool = False
    #: The ``run_past_limit_factor`` the run of ``covered`` records counted past, so no longer
    #: run from this start is searched while they stand and the factor is no larger; None if not.
    past_limit: float | None = None


@dataclass(frozen=True, slots=True)
class _PendingMerge:
    """A smaller batch still awaiting its result after an interrupted split."""

    count: int
    records: str
    depth: int
    prompt: str
    limit: int


@dataclass(frozen=True, slots=True)
class _ChainStart:
    """The prompt the chain started from on one pass, which its target is measured against.

    Held by identity and exclusion flag rather than copied, because what the target needs from
    it is *where* the chain first changed the prompt, and every step changes it in one of two
    ways a walk from the front can see: it excludes a message that was included, or it inserts
    one where another stood. ``behind`` is read in the prompt as it was, because the re-bill an
    edit costs is of the tokens that stood behind it when it was made.
    """

    messages: tuple[Message, ...]
    excluded: tuple[bool, ...]
    #: Included tokens at each position and every one after it, with a zero at the end.
    behind: tuple[int, ...]

    @classmethod
    def take(cls, messages: list[Message]) -> _ChainStart:
        """Read ``messages``, already token-annotated, as the chain finds them."""
        behind = [0] * (len(messages) + 1)
        for index in range(len(messages) - 1, -1, -1):
            behind[index] = behind[index + 1] + included_token_count([messages[index]])
        return cls(
            tuple(messages), tuple(_is_excluded(message) for message in messages), tuple(behind)
        )

    @property
    def tokens(self) -> int:
        """The prompt's included tokens when the chain started."""
        return self.behind[0]

    def tokens_behind_first_edit(self, messages: list[Message]) -> int | None:
        """Return the tokens that stood behind the earliest change to ``messages``, or None.

        None when nothing has changed: the lists agree message for message and flag for flag.
        """
        for index, message in enumerate(messages):
            if index >= len(self.messages):
                return 0
            if message is not self.messages[index] or _is_excluded(message) != self.excluded[index]:
                return self.behind[index]
        return None if len(messages) == len(self.messages) else self.behind[len(messages)]


_RESOURCES_LATCHED_KEY: Final[str] = "resources_latched"
REFETCHABLE_EDITS_KEY: Final[str] = "refetchable_edits"
DROPPED_RECORDS_KEY: Final[str] = "dropped_records"
#: The merge event sent once for each record an over-budget pass drops.
RECORDS_DROPPED_EVENT: Final[str] = "records_dropped"
#: A dropped record taken while an older one it could have taken was kept for its use.
RECORDS_DROPPED_AHEAD_EVENT: Final[str] = "records_dropped_ahead"
RESTORED_RECORDS_KEY: Final[str] = "restored_records"
#: The merge event sent once for each dropped record a pass with room sends again.
RECORDS_RESTORED_EVENT: Final[str] = "records_restored"
_DROP_RECORDS_SETTING: Final[str] = "drop_records_over_budget"
_OVER_BUDGET_TARGET_SETTING: Final[str] = "over_budget_target_fraction"
_OVER_BUDGET_TARGET_OFF: Final[float] = 1.0
RESOURCE_EDITS_KEY: Final[str] = "resource_edits"
COVERAGE_ORIGINS_KEY: Final[str] = "coverage_origins"


@dataclass(frozen=True, slots=True)
class ChainDecisions:
    """The composed chain's carried decisions, with the record half's, as one restorable value.

    The user half's wait is clocked on the conversation but kept on the instance: when it
    started, which record it is keyed to, the response it is quiet through, and the record it
    declined to wait behind. Re-entering a conversation from a snapshot without putting these
    back lets the wait expire on the first re-entry and act on every one after, which is a
    different prompt from the first re-entry's. The chain's other decisions -- kept merges and
    rewrites, shed ids, refusals -- are keyed by the records' content, so every re-entry from
    one snapshot replays them alike, and they are not part of this value.
    """

    wait_since: int | None
    anchor: str
    quiet_through: int
    declined_behind: str | None
    records: RecordDecisions
    #: The superseded-resource stage has fired for this conversation and stays on.
    resources_latched: bool = False
    #: The replacements that stage made, by source-bound key, so a pass over the stored history
    #: puts them back before reasoning generated on the shortened prefix.
    resource_edits: tuple[tuple[str, str], ...] = ()
    refetchable_edits: tuple[str, ...] = ()
    host: HostDecisions = HostDecisions()
    #: The records an over-budget pass dropped, each by identity with the count of record edits
    #: accepted before it, so no later pass sends them again and each leaves where it left.
    dropped_records: tuple[tuple[str, int], ...] = ()
    #: The dropped records sent again since, each with the counts of record edits accepted before
    #: its drop and before its return: the edits between were made without it.
    restored_records: tuple[tuple[str, int, int], ...] = ()
    coverage_origins: tuple[tuple[str | None, str, str | None], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Return the wait and record decisions as independent JSON-safe values."""
        data: dict[str, Any] = {
            "record_identity_version": 2,
            "wait_since": self.wait_since,
            "anchor": self.anchor,
            "quiet_through": self.quiet_through,
            "declined_behind": self.declined_behind,
            "records": self.records.to_dict(),
        }
        # Written only once set, so a conversation that never latched keeps its earlier shape.
        if self.resources_latched:
            data[_RESOURCES_LATCHED_KEY] = True
        if self.refetchable_edits:
            data[REFETCHABLE_EDITS_KEY] = list(self.refetchable_edits)
        if self.dropped_records:
            data[DROPPED_RECORDS_KEY] = [list(dropped) for dropped in self.dropped_records]
        if self.restored_records:
            data[RESTORED_RECORDS_KEY] = [list(restored) for restored in self.restored_records]
        if self.host.keys:
            data["host_exclusions"] = self.host.to_dict()
        if self.resource_edits:
            data[RESOURCE_EDITS_KEY] = [list(edit) for edit in self.resource_edits]
        if self.coverage_origins:
            data[COVERAGE_ORIGINS_KEY] = [list(origin) for origin in self.coverage_origins]
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ChainDecisions:
        """Restore decisions serialized by :meth:`to_dict`."""
        identity_version = data.get("record_identity_version", 1)
        if identity_version not in (1, 2):
            raise ValueError("Unsupported compaction record identity version.")
        if identity_version == 1 and any(
            (data[key] or "").startswith("call:") for key in ("anchor", "declined_behind")
        ):
            raise ValueError(
                "Cannot restore compaction state with legacy recall identities; "
                "resume with the original reader or explicitly rebuild from retained history."
            )
        return cls(
            data["wait_since"],
            data["anchor"],
            data["quiet_through"],
            data["declined_behind"],
            RecordDecisions.from_dict(data["records"]),
            data.get(_RESOURCES_LATCHED_KEY, False) is True,
            tuple(
                (str(key), str(by)) for key, by in cast(list[Any], data.get(RESOURCE_EDITS_KEY, []))
            ),
            tuple(data.get(REFETCHABLE_EDITS_KEY, ())),
            HostDecisions.from_dict(data["host_exclusions"])
            if "host_exclusions" in data
            else HostDecisions(),
            tuple(
                (str(identity), int(edits))
                for identity, edits in cast(list[Any], data.get(DROPPED_RECORDS_KEY, []))
            ),
            tuple(
                (str(identity), int(dropped), int(restored))
                for identity, dropped, restored in cast(
                    list[Any], data.get(RESTORED_RECORDS_KEY, [])
                )
            ),
            tuple(
                (mid, after, before) for mid, after, before in data.get(COVERAGE_ORIGINS_KEY, ())
            ),
        )


class ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy:
    """Run the record strategy, then the user-turn strategy, then a last-resort chain.

    Keyword Args:
        tokenizer: Token counter, and it must be the one both phases were given. Every size this
            class reads -- the entry reading, the post-record reading the user half is judged
            against, and the live readings the chain runs on -- is taken with it.
        tool_results: The record-then-drop strategy, configured as its own row configures it.
            Its recall middleware is wired by the caller and is not optional: without it the
            model is never pinned to the recall tool, no record is written, and this phase can
            only ever wait and then fall back. :func:`~._nested.find_nested_strategy` is how
            the wiring discovers this object inside this one, and it reads
            :attr:`repeat_records` off this one to switch the middleware's repeats on.
        user_turns: The user-band summarising strategy, summarizer client included. Its client
            also writes the chain's merged and rewritten records; see
            ``docs/compaction/strategies.md`` for the rationale. In boundary or fold mode it
            must remember two requests: a pass can ask for a band and then the chain's fold,
            and the store pass replays both.
        user_trigger_fraction: Fraction of the shared ceiling the user half is judged at *inside
            this composition*. None, the default, means ``tool_results.trigger_fraction``: one
            line for both halves, moving with whatever the record row's trigger was swept to.
            The object handed in is not reconfigured either way.
        harder_attempts: Rewrites of the record the chain may try on one pass once merging has
            not brought the prompt under the budget. See :data:`DEFAULT_HARDER_ATTEMPTS`; zero
            switches the step off.
        rewrite_gain_fraction: Share of the records a harder rewrite replaces that it must
            remove to be kept, in ``[0.0, 1.0)``. See :data:`DEFAULT_REWRITE_GAIN_FRACTION`;
            zero keeps any smaller answer.
        merge_prompt: What the summarizer is asked when the records are merged. Defaults to
            :data:`DEFAULT_RECORD_MERGE_PROMPT` with the version captured by ``user_turns``.
        rewrite_prompt: A pure function of the one-based attempt, returning a nonempty system
            prompt with progressively stronger shortening requests. Defaults to
            :func:`harder_record_prompt` with the version captured by ``user_turns``.
            Custom prompts own their data/instruction boundary.
        overflow_policy: ``"shed"`` (default) releases the record phase's holds as a last
            resort and removes whole unrecorded groups, logging their message IDs at WARNING.
            ``"raise"`` retains those groups. Both raise :class:`CompactionBudgetExceeded`
            if the prompt still exceeds the budget; anchors, records and external holds
            are never released, except the records ``drop_records_over_budget`` drops. The
            budget measures messages with the supplied tokenizer;
            :meth:`compact_before` also reserves the call's instructions and tool schemas.
        estimate_margin: Fraction of the sending budget left unused for tokenizer estimate
            error, in ``[0.0, 1.0)``. Direct history-storage passes do not apply this margin.
        chain_gain_fraction: Share of the tokens behind the chain's earliest edit on a pass that
            the chain, once started, goes on removing until it has removed -- past the budget
            if need be. Overflow shedding reserves the same share behind its own earliest
            edit below the budget, capped at that share of the budget, when groups permit. See
            :data:`DEFAULT_CHAIN_GAIN_FRACTION`; zero stops both at the budget.
        record_budget_share: Share of the sending budget, in ``(0.0, 1.0]``, the active records
            may hold once the chain has started; past it the oldest records are merged in
            batches no larger than the summarizer's output cap where ``summary_options`` gives
            one, and every record merge or rewrite is held to that cap. See
            :data:`DEFAULT_RECORD_BUDGET_SHARE`. ``None`` keeps record requests bounded by
            ``max_summary_input_tokens`` alone.
        chain_seconds: Positive finite seconds shared by the last-resort chain's merge,
            fold and rewrite requests, including retries. Defaults to 30; ``None`` disables
            the admission deadline. In-flight requests may finish after it. Earlier user-turn
            summaries and local fallback work are outside it.
        background_chain_seconds: The same admission deadline for a background worker: the
            one a tool round starts and the one a stored pass hands its chain to. Positive
            finite seconds, ``None`` for none, or :attr:`SameAs.CHAIN_SECONDS`, the default,
            for ``chain_seconds``. A background worker blocks no call, so it can be given
            longer than the foreground chain. A pass that sends while the stored pass's worker
            is still running stops that worker starting requests, waits for those in flight,
            and runs its own chain under ``chain_seconds``.
        record_merge_split_depth: Maximum recursive halvings of a lossy or truncated merge
            batch, or of one not asked because its required values cannot fit the answer
            budget, default two. Zero disables smaller retries. Every child holds at least
            two records and shares the chain deadline.
        run_past_limit_factor: How many times the request cap a run of records may count and
            still be searched over longer runs from the same start. The default, one, ends the
            search from a start at its first run over the cap and goes on to the next record.
            ``None`` searches every longer run, for a tokenizer whose count can fall as records
            are appended.
        merge_same_tool_first: Merge adjacent records that cover the same tools apart from
            their neighbours, so two or three records of one tool's results merge into one
            before records of different tools are merged together. Default on.
        record_request_input_tokens: The tokens one record merge or rewrite request may hold,
            in place of ``summary_options["max_tokens"]``, which otherwise bounds both the
            answer and the request. A batch that is estimated to need more than one answer
            gets a separate request per part. Never more than ``max_summary_input_tokens``.
        record_merge_max_records: Most records one merge or rewrite request may hold, at least two.
            ``None``, the default, bounds a batch by its request tokens alone. A batch of many
            small records fits the request limit yet holds more values than one answer keeps,
            so it is refused and split; the cap asks for the batches the summarizer can keep.
            Pending splits larger than the cap are dropped and searched again.
        merge_coverage_share: Starting value coverage for merges and rewrites, defaulting to
            ``tool_results.coverage_share`` without changing tool-group grounding.
        merge_coverage_floor: Lowest merge coverage, defaulting to the starting bar (no
            relaxation). Smaller splits are tried before relaxing under record-share pressure.
        merge_coverage_step: Coverage decrement after an exhausted sweep, default 0.05.
        state_record_budget: Tell the summarizer the output cap a merge or rewrite request is
            sent with, by appending :func:`record_answer_budget` to its prompt. Default on: the
            cap is a hard stop the model never sees, so without it a record longer than the cap
            is cut off and loses every value past the cut. Requests sent without a cap are
            unchanged, a retry that drops the options included, and so is one the sentence
            would take over ``max_summary_input_tokens``.
        state_record_values: List the source records' distinctive values behind the records of a
            merge request, and say so in its prompt (:data:`RECORD_VALUES_INSTRUCTION`). Default
            on: an answer is refused when it quotes too few of them, and without the list the
            model does not know which they are. Rewrites are unchanged, and so is a merge the
            list would take over ``max_summary_input_tokens``. A merge refused without it is
            asked again once it is sent.
        summarizer_records: Have the summarizer write the record once the bound recall
            middleware has stopped asking the model for one, under ``overflow_policy="shed"``
            during tools above the record trigger or on an over-budget pass. Default on, since the
            alternative is the shed removing those tool groups with nothing in their place.
        record_write_seconds: Time shared by foreground writes without session record merge
            middleware. Defaults to five seconds, capped by the remaining chain time.
        worker_record_write_seconds: Time for each background record write, including batch
            preparation. Defaults to 120 seconds, independently of the foreground chain.
        merge_cache_seconds: How long the provider keeps a prompt cached after a model call.
            Set, a background record merge answer or prepared record write is applied only once
            that long has passed since the session's last model call, when the re-read it
            causes is paid anyway, or on a pass whose prompt is over the budget. Until then it
            stays ready and the pass logs it as ``ready_deferred[warm_cache]`` or
            ``write_deferred[warm_cache]``, and a worker does not write the groups a held write
            covers. Only :meth:`compact_before` records the call time. It counts a pass refused
            by the closing budget check, since the host may still send the list. A wiring that
            compacts only at run boundaries applies every answer, counted ``ready_applied[no_call]``
            or ``write_applied[no_call]``.
            None, the default, applies a ready answer on the next pass, as before. Not part of
            the view fingerprint.
        merges_across_reasoning: Let the background worker merge records that end before the
            last retained reasoning block while the prompt is within the budget. Off, the
            reasoning-prefix guard bars those records under the budget, and once a tool loop
            carries reasoning that is every record, so ``record_budget_share`` merges nothing
            until a pass runs over the budget; a search that finds records barred this way
            counts ``guard_excluded``. Set it for a provider whose retained reasoning does not
            depend on the exact messages before it. An answer is applied as any other, under
            :attr:`merge_cache_seconds`. Default off. Not part of the view fingerprint.
        merge_answer_cache_bytes: Maximum serialized UTF-8 bytes of refused merge answers,
            default 1 MiB. Oldest answers are evicted first; zero disables retention.
        supersede_key: Names the state a preserved message holds
            (:data:`~._preserve.SupersedeKey`). For each pass, a preserved message is read as
            not preserved while a later preserved message in the same list has the same key, so
            an outdated copy of a host's per-run state can be summarized or shed like any other
            message; no message is changed. Default None: every mark holds.
        refetchable_tools: Names of tools whose older results can be fetched again, or a
            mapping from tool names to fixed notices. Mixed batches retain ordinary record behavior.
            A prompt still over its budget at the end of a pass, before any shedding, gets a
            notice in every qualifying group wherever it sits, oldest first, until it fits. The
            rounds the model has not answered are left, and so is everything at or before the
            last retained reasoning block unless ``overflow_policy`` is ``"shed"``.
        refetchable_notice: Writes the notice for one result of those tools, for example to
            name the file the host saved it to (:data:`~._refetchable.RefetchableNotice`).
            ``None`` from it keeps the tool's fixed notice. A result that already holds the
            returned notice must get the same text again, or the pass raises ``ValueError``.
            Default None: every result gets its tool's fixed notice.
        drop_records_over_budget: Off by default. On, a prompt still over its budget after
            those notices and the shed excludes whole records until it fits, the older half
            of them first and, within a half, the one whose values later messages quote
            least, oldest first among equals (``records_dropped_ahead`` counts each taken
            while an older one was kept):
            :attr:`records_dropped` counts them, each sends a
            ``records_dropped`` merge event, and their message IDs are logged at WARNING. Only a
            record a merge could replace is taken, so never one held by the host or another
            strategy, and never the newest record, a record in the fallback's head or tail, or,
            unless ``overflow_policy`` is ``"shed"``, one at or before the last retained
            reasoning block. The dropped records are kept in :meth:`decision_state` and stay
            dropped until a pass that decides a new edit ends with room for them under the record
            trigger, which sends them again and counts them in :attr:`records_restored`. A
            conversation that stays near its budget never has that room, so treat a drop there
            as permanent. The dropped messages stay in the list, excluded and with their text
            unchanged, so a host can save them when :attr:`records_dropped` grows.
            :meth:`records_drop_allowed` lets a host choose the passes that may drop.
        skip_record_work_that_cannot_fit: Off by default. On, once a record answer has been
            accepted, a chain skips record work that even at its best would leave the prompt
            over its budget. A foreground merge counts every record the chain may hand over,
            shrunk by the best share an accepted answer has saved this session. Rewrites count
            only the requests ``chain_seconds`` leaves time to start, each of ``harder_attempts``
            on a batch being one, at the best share an accepted rewrite has saved, or any accepted
            answer before the first one. It reads before the merges, before the rewrites on the
            prompt the fold and the worker's ready answers left, and before each further rewrite.
            :attr:`chain_stops_cannot_fit` counts such chains once each, and each sends one
            ``chain_stopped`` merge event with reason ``cannot_fit``. The estimate is kept in
            :attr:`reachable_savings` either way.
        over_budget_target_fraction: The share of the budget an over-budget step works
            down to once it has to edit. 1.0, the default, stops at the budget. Lower, the
            refetch notices and the record drop of a prompt over its budget go on until the
            prompt is at or under that share, so the turns after it fit without another
            edit. A step still starts only while the prompt is over its budget, never for
            room alone, and dropped records come back only while the prompt stays within
            the lower of this mark and the record trigger. The shed keeps its own reserve.
        resource_tools: Tool specs for a
            :class:`~._superseded.SupersededResourceCompactionStrategy` stage. Empty, the
            default, switches it off unless a result hook is supplied. When enabled it runs as
            the first stage before the record request, and the prompt is measured again before
            the record phase decides. Once it has fired it stays on for the conversation, kept in
            :meth:`decision_state`, so a later summary that brings the prompt back under the
            trigger does not bring the stale copies back and break the cached prefix again.
            A new resource edit invalidates the settled record phase for that pass.
            New edits stay behind the last retained reasoning block, except in a pass that
            begins over its sending budget under ``overflow_policy="shed"``, which is
            about to edit that prefix anyway.
        resource_key: That stage's ``resource_key`` hook.
        resource_succeeded: That stage's ``succeeded`` hook for argument-based specs.
        resources_read: That stage's result hook for the resource slices a result carries.
        resources_changed: That stage's result hook for the resources a call actually changed.
        host_strategies: Ordered, host-versioned exclusion strategies to run after resource edits
            and before judging records. Each may exclude complete groups.
        resource_max_reread_ratio: That stage's ``max_reread_ratio``: under the sending
            budget, a new resource edit or repeated-result notice that would leave more
            characters after it than this many per character reclaimed is held, since a
            provider's prompt cache reads nothing after an edit. A pass over its sending
            budget, measured with the edits already accepted put back, makes held edits
            whatever the limit. Off by default.

    Raises:
        ValueError: If the two phases measure against different ceilings or with different
            tokenizer objects, if an explicit
            ``user_trigger_fraction`` is outside ``(0.0, 1.0]``, or if ``harder_attempts`` is
            negative, or if ``chain_gain_fraction`` or ``rewrite_gain_fraction`` is outside
            ``[0.0, 1.0)``, or
            ``record_budget_share`` outside ``(0.0, 1.0]``, or if a user half
            outside the recompacting mode remembers fewer than two requests. Each phase's
            trigger is a fraction of its own ``max_input_tokens``, and one shared line is a line
            only while the two fractions are fractions of one number;
            the chain's budget is that number too. A fraction of zero would fire the user half on
            an empty conversation and one above one could never fire it, which are the bounds
            :class:`~._usersummary.UserTurnAnchoredSummarizationCompactionStrategy` sets on its
            own trigger for the same two reasons.
    """

    def __init__(
        self,
        *,
        tokenizer: TokenizerProtocol,
        tool_results: ToolResultAnchoredSummarizationCompactionStrategy,
        user_turns: UserTurnAnchoredSummarizationCompactionStrategy,
        user_trigger_fraction: float | None = None,
        harder_attempts: int = DEFAULT_HARDER_ATTEMPTS,
        merge_prompt: str | None = None,
        rewrite_prompt: Callable[[int], str] | None = None,
        chain_gain_fraction: float = DEFAULT_CHAIN_GAIN_FRACTION,
        overflow_policy: Literal["shed", "raise"] = "shed",
        estimate_margin: float = 0.0,
        record_budget_share: float | None = DEFAULT_RECORD_BUDGET_SHARE,
        chain_seconds: float | None = DEFAULT_CHAIN_SECONDS,
        background_chain_seconds: float | SameAs | None = SameAs.CHAIN_SECONDS,
        record_merge_split_depth: int = 2,
        run_past_limit_factor: float | None = DEFAULT_RUN_PAST_LIMIT_FACTOR,
        record_request_input_tokens: int | None = None,
        record_merge_max_records: int | None = None,
        merge_same_tool_first: bool = True,
        rewrite_gain_fraction: float = DEFAULT_REWRITE_GAIN_FRACTION,
        merge_coverage_share: float | None = None,
        merge_coverage_floor: float | None = None,
        merge_coverage_step: float = 0.05,
        merge_answer_cache_bytes: int = 1_048_576,
        state_record_budget: bool = True,
        state_record_values: bool = True,
        summarizer_records: bool = True,
        record_write_seconds: float = _DEFAULT_RECORD_WRITE_SECONDS,
        worker_record_write_seconds: float = _DEFAULT_WORKER_RECORD_WRITE_SECONDS,
        merge_cache_seconds: float | None = None,
        merges_across_reasoning: bool = False,
        supersede_key: SupersedeKey | None = None,
        refetchable_tools: Sequence[str] | Mapping[str, str] = (),
        refetchable_notice: RefetchableNotice | None = None,
        drop_records_over_budget: bool = False,
        skip_record_work_that_cannot_fit: bool = False,
        over_budget_target_fraction: float = _OVER_BUDGET_TARGET_OFF,
        resource_tools: Sequence[ResourceTool] = (),
        resource_key: ResourceKey | None = None,
        resource_succeeded: ResourceSucceeded | None = None,
        resources_read: ResourceResultKeys | None = None,
        resources_changed: ResourceResultKeys | None = None,
        resource_max_reread_ratio: float | None = None,
        host_strategies: Mapping[str, CompactionStrategy] | None = None,
    ) -> None:
        """Validate the pair and store it."""
        if tool_results.max_input_tokens != user_turns.max_input_tokens:
            raise ValueError(
                "tool_results and user_turns must share one max_input_tokens: "
                f"{tool_results.max_input_tokens} and {user_turns.max_input_tokens} are two "
                "ceilings, "
                "and the trigger fractions are then not comparable."
            )
        if tool_results.tokenizer is not tokenizer or user_turns.tokenizer is not tokenizer:
            raise ValueError(
                "tool_results, user_turns and the composition must share one tokenizer: the "
                "phases' cached counts drive each other's thresholds, so two counters disagree "
                "about one ceiling."
            )
        if user_trigger_fraction is not None and not 0.0 < user_trigger_fraction <= 1.0:
            raise ValueError("user_trigger_fraction must be in (0.0, 1.0].")
        if harder_attempts < 0:
            raise ValueError("harder_attempts must be >= 0.")
        if user_turns.summary_mode != SUMMARY_MODE_RECOMPACT and user_turns.remembered_requests < 2:
            raise ValueError(
                f"user_turns in the {user_turns.summary_mode!r} mode must have "
                "remembered_requests >= 2: one pass can ask for a band and a fold, and the store "
                "pass must replay both rather than summarise again."
            )
        # One is refused as well as anything above it: a firing asked to remove everything behind
        # its earliest edit would be asked to empty the prompt from there on.
        if not 0.0 <= chain_gain_fraction < 1.0:
            raise ValueError("chain_gain_fraction must be in [0.0, 1.0).")
        if isinstance(rewrite_gain_fraction, bool) or not 0.0 <= rewrite_gain_fraction < 1.0:
            raise ValueError("rewrite_gain_fraction must be in [0.0, 1.0).")
        if overflow_policy not in {"shed", "raise"}:
            raise ValueError("overflow_policy must be 'shed' or 'raise'.")
        if type(drop_records_over_budget) is not bool:
            raise ValueError("drop_records_over_budget must be a bool.")
        if type(skip_record_work_that_cannot_fit) is not bool:
            raise ValueError("skip_record_work_that_cannot_fit must be a bool.")
        if (
            isinstance(over_budget_target_fraction, bool)
            or not 0.0 < over_budget_target_fraction <= 1.0
        ):
            raise ValueError("over_budget_target_fraction must be in (0.0, 1.0].")
        if isinstance(estimate_margin, bool) or not 0.0 <= estimate_margin < 1.0:
            raise ValueError("estimate_margin must be in [0.0, 1.0).")
        if record_budget_share is not None and (
            isinstance(record_budget_share, bool) or not 0.0 < record_budget_share <= 1.0
        ):
            raise ValueError("record_budget_share must be in (0.0, 1.0] or None.")
        self.record_budget_share = record_budget_share
        if chain_seconds is not None and (
            isinstance(chain_seconds, bool) or not isfinite(chain_seconds) or chain_seconds <= 0
        ):
            raise ValueError("chain_seconds must be positive and finite or None.")
        if (
            background_chain_seconds is not None
            and background_chain_seconds is not SameAs.CHAIN_SECONDS
        ) and (
            isinstance(background_chain_seconds, (bool, str))
            or not isfinite(background_chain_seconds)
            or background_chain_seconds <= 0
        ):
            raise ValueError(
                "background_chain_seconds must be positive and finite, None or "
                "SameAs.CHAIN_SECONDS."
            )
        if (
            isinstance(record_write_seconds, bool)
            or not isfinite(record_write_seconds)
            or record_write_seconds <= 0
        ):
            raise ValueError("record_write_seconds must be positive and finite.")
        if (
            isinstance(worker_record_write_seconds, bool)
            or not isfinite(worker_record_write_seconds)
            or worker_record_write_seconds <= 0
        ):
            raise ValueError("worker_record_write_seconds must be positive and finite.")
        if merge_cache_seconds is not None and (
            isinstance(merge_cache_seconds, bool)
            or not isfinite(merge_cache_seconds)
            or merge_cache_seconds <= 0
        ):
            raise ValueError("merge_cache_seconds must be positive and finite or None.")
        if type(record_merge_split_depth) is not int or record_merge_split_depth < 0:
            raise ValueError("record_merge_split_depth must be a non-negative integer.")
        if run_past_limit_factor is not None and (
            isinstance(run_past_limit_factor, bool)
            or not isfinite(run_past_limit_factor)
            or run_past_limit_factor < 1
        ):
            raise ValueError("run_past_limit_factor must be finite and at least 1, or None.")
        if record_request_input_tokens is not None and (
            type(record_request_input_tokens) is not int or record_request_input_tokens <= 0
        ):
            raise ValueError("record_request_input_tokens must be a positive integer or None.")
        if record_merge_max_records is not None and (
            type(record_merge_max_records) is not int or record_merge_max_records < 2
        ):
            raise ValueError("record_merge_max_records must be an integer of at least 2, or None.")
        self.record_merge_max_records = record_merge_max_records
        self.chain_seconds = chain_seconds
        self.background_chain_seconds = background_chain_seconds
        self.record_write_seconds = record_write_seconds
        self.worker_record_write_seconds = worker_record_write_seconds
        self.merge_cache_seconds = merge_cache_seconds
        self.merges_across_reasoning = merges_across_reasoning
        # Wall-clock time of the session's last per-call pass, carried in the stack snapshot.
        self.last_call_at: float | None = None
        self._write_deadlines = _RecordWriteDeadlines()
        self.record_merge_split_depth = record_merge_split_depth
        self.run_past_limit_factor = run_past_limit_factor
        self.record_request_input_tokens = record_request_input_tokens
        self.merge_same_tool_first = merge_same_tool_first
        self.state_record_budget = state_record_budget
        self.state_record_values = state_record_values
        # Private, and fingerprinted only when off, so the default keeps the digest it had.
        self._summarizer_records = summarizer_records
        self._written_records: dict[str, SummarizerRecord] = {}
        #: Records this pass put back whose marks wait for its result edits to be back, and
        #: the ids of the marked records the list held before them.
        self._marks_due: list[SummarizerRecord] = []
        self._marks_standing: set[str] = set()
        self._unwritten_groups: set[str] = set()
        self._records_written = 0
        # Private so a strategy without one keeps the configuration fingerprint it had.
        self._supersede_key = supersede_key
        self._chain_deadline: ContextVar[float | None] = ContextVar("chain_deadline", default=None)
        self._role_measurement: ContextVar[ReferenceType[RecordRolePass] | None] = ContextVar(
            "record_role_measurement", default=None
        )
        self._chain_timeouts = 0
        self.estimate_margin = estimate_margin
        self._request_overhead = RequestOverhead(tokenizer)
        self._request_budget: ContextVar[int | None] = ContextVar("request_budget", default=None)
        self.overflow_policy = overflow_policy
        self.tokenizer = tokenizer
        self.tool_results = tool_results
        self.user_turns = user_turns
        self.max_input_tokens = tool_results.max_input_tokens
        #: The line the user half is judged at in this composition, defaulted to the record
        #: half's so that the two cannot drift apart under a sweep of the record row's trigger.
        self.user_trigger_fraction = (
            tool_results.trigger_fraction
            if user_trigger_fraction is None
            else user_trigger_fraction
        )
        self.harder_attempts = harder_attempts
        self.rewrite_gain_fraction = rewrite_gain_fraction
        prompt_version = user_turns.prompt_version
        self.merge_prompt = merge_prompt or versioned_prompt(
            DEFAULT_RECORD_MERGE_PROMPT, prompt_version
        )
        self.rewrite_prompt: Callable[[int], str] = (
            (lambda attempt: versioned_prompt(harder_record_prompt(attempt), prompt_version))
            if rewrite_prompt is None
            else rewrite_prompt
        )
        self.chain_gain_fraction = chain_gain_fraction
        self._inherit_merge_coverage = merge_coverage_share is None
        self._inherit_merge_floor = merge_coverage_floor is None
        coverage = (
            tool_results.coverage_share if merge_coverage_share is None else merge_coverage_share
        )
        self._merge_coverage = MergeCoverage(
            coverage,
            coverage if merge_coverage_floor is None else merge_coverage_floor,
            merge_coverage_step,
            merge_answer_cache_bytes,
        )
        self._merge_coverage.bind(_digest(self.merge_prompt))
        self._record_consolidations_by_coverage: dict[float, int] = {}
        self._record_values_omitted = 0
        self._merge_sweep_complete = False
        self._completed_merge_sweep: str | None = None
        self._completed_merge_sweep_guarded: bool | None = None
        self._removed_by_record = 0
        self._records_reshaped = 0
        self._records_merged = 0
        self._record_merges_rejected = 0
        self._user_summaries_merged = 0
        self._user_merges_rejected = 0
        self._record_rewrites = 0
        self._record_rewrites_rejected = 0
        self._record_consolidations_lossy = 0
        self._record_merges_skipped = 0
        self._record_rewrites_skipped = 0
        self._record_summary_failures = 0
        self._last_resort_fallbacks = 0
        self._chain_targets_reached = 0
        self._chain_targets_missed = 0
        self._chain_stops_cannot_fit = 0
        # The largest share of what it replaced an accepted record answer has saved this session.
        self._best_record_shrink: float | None = None
        self._best_rewrite_shrink: float | None = None
        self._fastest_rewrite: float | None = None
        self._rewrite_responses = 0
        #: Waves of parts the rewrites asked, and how many requests the limiter lets one hold.
        self._rewrite_waves = 0
        self._rewrite_wave_size = 1
        #: The requests of a rewrite, which gives way to a ready answer until one of them is sent.
        self._unsent_rewrite: list[_SummaryProgress] | None = None
        self._reachable_savings: int | None = None
        self._chain_stopped = False
        self._unfit_prompt = 0
        self._decisions_kept = 0
        # The user half's wait for the record half; see ``_holds_for_record``. All of it is read
        # off the conversation or kept here, never in message annotations, because the copies'
        # annotations do not reach the store the next pass runs over.
        self._user_passes_waited = 0
        # The response count the current wait began at, or None when none is running.
        self._wait_since: int | None = None
        # The newest record's identity as the last pass saw it -- see ``_newest_record_identity``;
        # a change is a record arriving.
        self._anchor = ""
        # Model-made records seen arriving: a merged or rewritten one the anchor reads a pass late
        # is the chain's own edit, already counted.
        self._model_records_arrived = 0
        # No new wait may begin at or before this response count: set when a record arrives.
        self._quiet_through = -1
        # The anchor a wait ran out behind, or None. No new wait begins behind it.
        self._declined_behind: str | None = None
        # What the chain decided, kept for the whole run and put back on every list it applies
        # to, whatever that list's size: the records a merge or rewrite replaced, by their
        # transcript and source count, with their replacement text; and the ids of the messages
        # its fallback shed. See ``_keep_decisions``. The user half keeps its fold decisions.
        # By the digest of the transcript and the source count (_Kept).
        self._kept_records: dict[tuple[str, int | None], _Kept] = {}
        # Content caches can be reused only where current reasoning guards permit edits.
        self._reshaped: set[str] = set()
        # Merge events sent since the last summary line, by name and reason code.
        self._merge_event_counts: Counter[str] = Counter()
        self._merge_event_lock = threading.Lock()
        self._pass_mode = PASS_MODE_UNDECIDED
        self._pass_outcome = PASS_MODE_UNDECIDED
        self._carry_decline = None
        self._settled_note = ""
        self._list_edits: tuple[ListEdit, ...] = ()
        self._rebuild_reason: str | None = None
        self._ready_applied = self._ready_only = False
        self._require_all_sources = False
        self._pass_continued = False
        self._pass_resumed_saved = False
        # Only source-bound decisions may replay across retained reasoning.
        self._record_order: list[RecordEdit] = []
        # Session state is read several times a pass; edits are only appended, so each is
        # encoded once.
        self._edit_states: list[tuple[RecordEdit, dict[str, Any]]] = []
        self._shed_ids: set[str] = set()
        self._shed_groups: set[str] = set()
        # Refusals apply to the same sources and prompt; accepted edits retain their history.
        # A merge refusal holds its transcript as a digest (_refusal_key).
        self._refused_merges: set[tuple[str, int, str]] = set()
        self._split_merges: set[tuple[str, int, str]] = set()
        self._timed_out_merges: dict[tuple[str, int, str], float] = {}
        self._lossy_lineages: dict[str, tuple[str, ...]] = {}
        # Per start record (body digest, cap): how far the batch search from it got, so a later
        # sweep resumes it, or takes the batch it found, only while those records stand.
        self._searched: dict[tuple[str, int], _Searched] = {}
        self._search_prompt: str | None = None
        self._record_input_fits: dict[tuple[str, str, int], bool] = {}
        self._batch_resume: tuple[str, int, int, str, int] | None = None
        self._pending_merges: list[_PendingMerge] = []
        self._partition_searches: dict[RecordReduction, dict[str, PartitionSearch]] = {
            "merge": {},
            "rewrite": {},
        }
        self._partition_tokenizer: tuple[TokenizerProtocol, str] | None = None
        self._partial_answers: dict[RecordReduction, dict[str, tuple[tuple[str, ...], bool]]] = {
            "merge": {},
            "rewrite": {},
        }
        self._refused_rewrites: dict[tuple[str, int, str], int] = {}
        self._background_records: BackgroundRecords | None = None
        self._background: _RecordMergeWork | None = None
        self._role_verdicts = RecordRoleCache()
        self._record_answer_ready: (
            Callable[
                [
                    str,
                    int,
                    str,
                    _RecordAnswer,
                    tuple[str, ...],
                    tuple[tuple[int, tuple[tuple[int, str], ...]], ...],
                ],
                None,
            ]
            | None
        ) = None
        #: Set on a background worker: told each merge batch's record lineages as it is asked.
        self._record_batch_asked: Callable[[tuple[str, ...]], bool] | None = None
        #: The last message of each record this pass's rewrites left to a background merge.
        self._rewrites_deferred: list[Message] = []
        #: The records this chain's rewrites are not asked for again, by identity, and up to which
        #: attempt: those they wrote, and those refused before an answer moved the records.
        self._rewrites_asked: dict[int, tuple[Message, int]] = {}
        #: Those refused since. A smaller batch of them may still be asked at the same attempt.
        self._rewrites_refused: dict[int, tuple[Message, int]] = {}
        #: Whether the last rewrite step had a request fail or refused by a rate limit.
        self._rewrites_stopped = self._rewrites_interrupted = False
        self._record_work_current: Callable[[], bool] | None = None
        self._background_requests: _BackgroundRequests | None = None
        # The list the last per-call pass left, for the next call to start from; see
        # ``_carryover``. Process-local, and never part of ``session_state``.
        self._carried: CarriedView | None = None
        # Private, so the settings fingerprint never reads it.
        self._view_layout_gap: LayoutGap | None = None
        self._carry_decline: CarryDecline | None = None
        self._pass_handed: Handed | None = None
        #: How many sources the host handed the running turn, set by the registry for one pass.
        self._run_sources: int | None = None
        self._coverage_origins: dict[tuple[str | None, str], str | None] = {}
        # Set while compact_stored runs, and when that pass left its chain to a worker.
        self._stored_pass = False
        self._stored_chain_handed = False
        self._pass_seconds: PassSeconds | None = None
        # What the walks of the record edits did in the pass in hand, for its log line.
        self._walk_counts: Counter[WalkCount] = Counter()
        # The edits those walks tried and did not find, by journal position, for a line of its own.
        self._walk_misses: dict[int, WalkMiss] = {}
        # Whether the last edit compared was compared again with its excluded records put back.
        self._compared_released = False
        # The edits a walk in hand found by their records: keyed for good only once it stands.
        self._rekeyed: list[RecordEdit] = []
        # Journal positions the walk in hand compared as one of a batch of merges.
        self._batch_compared: set[int] = set()
        self._saved_view: dict[str, Any] | None = None
        self._saved_view_source = PASS_MODE_SAVED
        self._calls_resumed = 0
        # Every phase of the pass in hand has run, and only the budget verdict is left.
        self._settled = False
        # What the journal held when the pass's entry walked every record edit and found
        # nothing to put back; None when the entry made no such walk.
        self._entry_walk: tuple[object, ...] | None = None
        # Whether any part of the pass in hand has edited the list.
        self._pass_edited = False
        # What the record-band notices the pass in hand wrote took off the prompt.
        self._band_notice_savings = 0
        # What a pass the closing check refused without an edit leaves for the next to reuse.
        self._refused: tuple[SettledTools | None, list[tuple[str, list[Message]]], int] | None = (
            None
        )
        self._host_strategies = dict(host_strategies or {})
        self.tool_results._track_host_targets = bool(self._host_strategies)  # pyright: ignore[reportPrivateUsage]
        if any(not key.strip() for key in self._host_strategies):
            raise ValueError("Host strategy keys must be nonempty.")
        self._host_decisions = HostDecisions()
        self._host_groups = 0
        # Private, so the configuration fingerprint reads it only through its own settings.
        self._superseded = (
            SupersededResourceCompactionStrategy(
                resource_tools,
                resource_key=resource_key,
                succeeded=resource_succeeded,
                resources_read=resources_read,
                resources_changed=resources_changed,
                max_reread_ratio=resource_max_reread_ratio,
            )
            if resource_tools or resources_read is not None or resources_changed is not None
            else None
        )
        if self._superseded is None and resource_max_reread_ratio is not None:
            raise ValueError("resource_max_reread_ratio needs resource tools or a result hook.")
        self._refetch_notices = notice_settings(refetchable_tools)
        if RECALL_TOOL_NAME in self._refetch_notices:
            raise ValueError("The recall tool cannot be refetchable.")
        if refetchable_notice is not None and not self._refetch_notices:
            raise ValueError("refetchable_notice needs refetchable_tools.")
        self._refetch_notice_of = refetchable_notice
        self.tool_results.refetchable_tools = frozenset(self._refetch_notices)
        self._refetchable_edits: set[str] = set()
        self._refetchable_results = 0
        # Private, so the configuration fingerprint names it only when it is on.
        self._drop_records = drop_records_over_budget
        # It changes which requests are asked, not what a replay puts back.
        self._skip_unfittable = skip_record_work_that_cannot_fit
        self._over_budget_target = float(over_budget_target_fraction)
        self._dropped_records: dict[str, int] = {}
        self._records_dropped = 0
        self._restored_records: tuple[tuple[str, int, int], ...] = ()
        self._records_restored = 0
        self._resources_latched = False

    def _merge_guard(self) -> AbstractContextManager[None]:
        """Lift the reasoning-prefix guard for merges, with ``merges_across_reasoning`` on."""
        return (
            _reasoning_prefix_yields_to_budget() if self.merges_across_reasoning else nullcontext()
        )

    def _record_worker(
        self,
        budget: int,
        ready: Callable[
            [
                str,
                int,
                str,
                _RecordAnswer,
                tuple[str, ...],
                tuple[tuple[int, tuple[tuple[int, str], ...]], ...],
                bool,
            ],
            None,
        ],
        current: Callable[[], bool],
        *,
        admits_after_run: bool = False,
        asked: Callable[[tuple[str, ...], bool], bool] | None = None,
    ) -> ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy:
        worker = _worker_copy(
            self,
            "_refused_merges",
            "_split_merges",
            "_timed_out_merges",
            "_searched",
            "_record_input_fits",
            "_pending_merges",
            "_unwritten_groups",
        )
        # Every container it can write is its own, so its steps and the foreground's run on
        # worker threads side by side (_offload).
        worker._merge_event_lock = threading.Lock()
        worker._record_merges_rejected = worker._record_consolidations_lossy = 0
        worker._write_deadlines = copy(self._write_deadlines)
        worker._partial_answers = {"merge": self._partial_answers["merge"].copy(), "rewrite": {}}
        worker._partition_searches = {
            "merge": self._partition_searches["merge"].copy(),
            "rewrite": {},
        }
        worker.tool_results = _worker_copy(self.tool_results)
        worker.tool_results._observe_record_values = None  # pyright: ignore[reportPrivateUsage]
        worker.tool_results.fallback = _worker_copy(self.tool_results.fallback)
        worker.user_turns = _worker_copy(self.user_turns)
        worker.user_turns.summary_options = deepcopy(self.user_turns.summary_options)
        worker._background = None
        worker._merge_coverage = copy(self._merge_coverage)
        worker._merge_coverage.answers = []
        worker._carried = None
        worker._pass_seconds = None
        worker._walk_counts = Counter()
        worker._walk_misses = {}
        worker._saved_view = None
        worker._request_budget = ContextVar("background_record_budget", default=budget)
        worker._chain_deadline = ContextVar("background_record_deadline", default=None)
        # Read where the worker keys the batch: ``ready`` itself runs in the run's context.
        worker._record_answer_ready = (
            lambda sources, count, transcript, answer, record_lineages, record_spans: ready(
                sources,
                count,
                transcript,
                answer,
                record_lineages,
                record_spans,
                _reasoning_prefix_guard_on(),
            )
        )
        worker._record_batch_asked = (
            None
            if asked is None
            else lambda lineages: asked(lineages, _reasoning_prefix_guard_on())
        )
        worker._record_work_current = current
        worker._background_requests = _BackgroundRequests(
            self.user_turns.summary_timeout_seconds, admits_after_run=admits_after_run
        )
        return worker

    def _stage(self, stage: PassStage) -> AbstractContextManager[None]:
        """Count what runs inside as ``stage`` of the pass being timed, when one is."""
        seconds = self._pass_seconds
        return nullcontext() if seconds is None else seconds.stage(stage)

    @contextmanager
    def _timed_stored_pass(self) -> Generator[None]:
        """Time the stored-history pass run inside and log its stages on one INFO line."""
        seconds = self._pass_seconds = PassSeconds()
        self._walk_counts = Counter()
        self._walk_misses = {}
        try:
            yield
        finally:
            self._pass_seconds = None
            walked = self._walk_note().removeprefix("; ")
            logger.info(
                "Compaction stored pass: %sseconds: %s",
                f"{walked}; " if walked else "",
                seconds.summary(),
            )
            self._log_walk_misses()

    def _log_walk_misses(self) -> None:
        """Log, at INFO, the record edits the pass's walks tried and did not find.

        The pass line counts them. This names each by its place in the journal with what the
        walk saw of it, so a host can tell an edit that is retried on every pass from one a
        rebuild has yet to reach. Positions, counts and flags only, never values.
        """
        missed = walk_misses_summary(self._walk_misses, len(self._record_order))
        self._walk_misses = {}
        if missed:
            logger.info("Compaction record edits tried and not found: %s", missed)

    def _note_walk_miss(
        self,
        base: ReplayView,
        view: ReplayView,
        position: int,
        edit: RecordEdit,
        *,
        released: bool,
    ) -> None:
        # What is noted only feeds a line at INFO, and saying why reads the groups again.
        if not logger.isEnabledFor(logging.INFO):
            return
        earlier = self._walk_misses.get(position)
        # The line names the lowest positions and counts the rest, so the rest need no reason.
        lower = (other for other in self._walk_misses if other < position)
        named = sum(1 for _ in islice(lower, WALK_MISSES_NAMED)) < WALK_MISSES_NAMED
        # Before the count below, which can fingerprint messages the comparison had not.
        reshape = edit.text is None
        why = miss_reason(view, view.record_groups.get(reshape, []), edit, reshape) if named else ""
        # The walk built the set to get this far with members, so counting them reads nothing.
        available = self._available_record_members(base) if edit.members else set[str]()
        # Two records that read the same keep one fingerprint between them.
        members = set(edit.members)
        self._walk_misses[position] = WalkMiss(
            "reshape" if edit.text is None else "merge",
            edit.count,
            len(available & members),
            len(members),
            edit.window is not None,
            view is not base,
            released,
            1 if earlier is None else earlier.tries + 1,
            why,
        )

    def _walk_note(self) -> str:
        """What the pass's walks of the record edits did, as its log line names it."""
        walked = walk_summary(self._walk_counts)
        return f"; record edits: {walked}" if walked else ""

    def _log_merge_events(
        self,
        prefix: str,
        *,
        mode: str | None = None,
        resource_edits: tuple[int, int, int] = (0, 0, 0),
        refetchable: int = 0,
        seconds: PassSeconds | None = None,
    ) -> None:
        """Log, at INFO, how many of each merge event this pass or worker sent, by reason code.

        The events reach only an observer, so without this a host cannot see why background
        merges stall: how many batches a worker selected, skipped and why, or whether it ran out
        of time. Names and reason codes only, never values. ``resource_edits`` are the results
        and arguments the superseded-resource stage shortened in the pass and the edits it held,
        named when any.
        ``seconds`` are the pass's stages, named after its mode and outcome.
        """
        with self._merge_event_lock:
            counts = sorted(self._merge_event_counts.items())
            self._merge_event_counts.clear()
        events = " ".join(f"{name}={count}" for name, count in counts) or "none"
        if any(resource_edits):
            results, arguments, held = resource_edits
            events += f"; resource edits: results={results} arguments={arguments}"
            if held:
                events += f" held={held}"
        if refetchable:
            events += f"; refetchable={refetchable}"
        if mode is not None and self._host_groups:
            events += f"; host edits: groups={self._host_groups}"
        if mode is not None:
            events += self._walk_note()
        if mode is None:
            logger.info("%s: merge events: %s.", prefix, events)
        else:
            timed = "" if seconds is None else f"; seconds: {seconds.summary()}"
            logger.info(
                "%s: mode=%s; merge events: %s. %s%s%s",
                prefix,
                mode,
                events,
                self._pass_outcome,
                self._settled_note,
                timed,
            )
            self._log_walk_misses()

    def _merge_event(
        self,
        event: str,
        *,
        phase: RecordMergePhase | None = None,
        details: Mapping[str, int | str] | None = None,
        **counts: int | str,
    ) -> None:
        reason = (details or {}).get(MERGE_EVENT_REASON_FIELD, counts.get(MERGE_EVENT_REASON_FIELD))
        key = f"{event}[{reason}]" if isinstance(reason, str) else event
        with self._merge_event_lock:
            self._merge_event_counts[key] += 1
        observer = record_merge_observer.get()
        if observer is not None:
            try:
                observer(
                    phase
                    or ("background" if self._record_answer_ready is not None else "foreground"),
                    event,
                    counts if details is None else {**counts, **details},
                )
            except Exception as error:
                logger.warning("Record merge observer failed (%s).", type(error).__name__)

    @prompt_pass
    async def _prepare_record_merges(
        self,
        messages: list[Message],
        write_history: list[Message] | None,
        written: Callable[[PreparedWrite], None],
        *,
        search: bool = True,
        held: frozenset[str] = frozenset(),
        writes: _WorkerWrites | None = None,
    ) -> None:
        self._completed_merge_sweep = None
        token = self._chain_deadline.set(None)
        # A tool round's worker stops admitting when its run ends, so its writes need no chain
        # deadline. One that admits after the run has only this to end what it starts.
        requests = self._background_requests
        outlives_run = requests is not None and requests.admits_after_run
        try:
            if outlives_run and (seconds := self._background_seconds()) is not None:
                self._chain_deadline.set(monotonic() + seconds)
            if write_history is not None:
                with _yielding_when(
                    over_budget=await off_loop(included_token_count, write_history) > self._budget,
                    policy=self.overflow_policy,
                ):
                    # A merge of records a pass holds or drops would find them missing.
                    if (
                        await self._write_records(
                            write_history, None, ready=written, held=held, writes=writes
                        )
                        and self._can_write_records()
                    ):
                        # Under the guard the snapshot was taken with, which answers report.
                        with self._merge_guard():
                            self._background_records = await off_loop(
                                BackgroundRecords.capture, write_history
                            )
                        messages = self._background_records.messages
            if not search:
                return
            if not outlives_run and (seconds := self._background_seconds()) is not None:
                self._chain_deadline.set(monotonic() + seconds)
            await off_loop(self._annotate_messages, messages)
            start = _ChainStart.take(messages) if await off_loop(self._over, messages) else None
            if start is None and self.record_budget_share is None:
                self._merge_event("no_pressure")
                return
            with (
                _yielding_when(over_budget=start is not None, policy=self.overflow_policy),
                self._merge_guard(),
            ):
                await self._merge_records(messages, start)
                if self._merge_coverage.adaptive and self._merge_sweep_complete:
                    records = self._background_records
                    self._completed_merge_sweep = self._merge_sweep_key(
                        messages,
                        records if records is not None and records.messages is messages else None,
                    )
                    self._completed_merge_sweep_guarded = _reasoning_prefix_guard_on()
        except _RunFinished:
            # Closing admission is expected. Prepared answers still belong to the foreground.
            return
        except PartitionPaused:
            return
        except _ChainTimeSpent:
            # Ready answers remain available to the next foreground pass.
            self._merge_event("deadline")
            logger.info(
                "Background record merge stopped at its %.3f-second deadline; ready answers "
                "stay for the next pass and the search resumes on the next tool round.",
                self._background_seconds(),
            )
        except Exception as error:
            self._merge_event("worker_failed")
            logger.warning("Background record merge stopped (%s).", type(error).__name__)
        finally:
            self._chain_deadline.reset(token)

    def _background_seconds(self) -> float | None:
        if self.background_chain_seconds is SameAs.CHAIN_SECONDS:
            return self.chain_seconds
        return self.background_chain_seconds

    def _discard_ready_answer(self, item: _PreparedMerge, reason: str, detail: str = "") -> None:
        """Drop a ready background answer the pass cannot apply, and say so in the log.

        The batch is asked again on a later sweep, so a host without an observer needs the line
        to see that a summarizer answer was paid for and not kept.
        """
        self._merge_event("answer_discarded", phase="apply", reason=reason)
        logger.info(
            "Compaction discarded a ready background merge of %d records: %s%s.",
            item.count,
            reason,
            f" ({detail})" if detail else "",
        )

    def _discard_prepared_write(self, item: PreparedWrite, reason: str, groups: int) -> None:
        """Drop a prepared record write the pass cannot apply, and say so in the log (#3453).

        ``write_applied`` counts a write as taken in, before it is matched, so without this
        event and line a summarizer answer paid for and not kept reads as applied.
        """
        self._merge_event("write_discarded", phase="apply", reason=reason)
        logger.info(
            "Compaction discarded a prepared record write for %d tool groups: %s "
            "(groups=%d of %d).",
            len(item.calls),
            reason,
            groups,
            len(item.calls),
        )

    @staticmethod
    def _unavailable_detail(messages: list[Message], item: _PreparedMerge) -> str:
        """Counts only: how the answer's guard compares with the pass's, and what is eligible."""
        applying_guarded = _reasoning_prefix_guard_on()
        with _guard_as(item.captured_guarded):
            eligible = len(consolidatable_record_groups(messages))
        return (
            f"guard captured={item.captured_guarded} searched={item.searched_guarded} "
            f"pass={applying_guarded}; eligible records={eligible}"
        )

    async def _apply_record_answers(
        self, messages: list[Message], prepared: Sequence[_PreparedMerge | PreparedWrite]
    ) -> bool:
        changed = False
        writes: list[PreparedWrite] = []
        for item in (*prepared, None):
            if isinstance(item, PreparedWrite):
                writes.append(item)
                continue
            if writes:
                changed = await off_loop(self._apply_prepared_writes, messages, writes) or changed
                writes = []
            if item is None:
                break
            if item.prompt != self.merge_prompt:
                self._discard_ready_answer(item, "prompt_changed")
                continue
            batch = await off_loop(
                partial(
                    _background_batch_with_records,
                    captured_guarded=item.captured_guarded,
                    searched_guarded=item.searched_guarded,
                    reshapes=self._background.reshapes if self._background else None,
                ),
                messages,
                item.record_lineages,
            )
            if batch is None:
                detail = await off_loop(self._unavailable_detail, messages, item)
                missing, edited, undetermined = await off_loop(
                    _changed_records, messages, item.record_lineages, item.record_spans
                )
                total = len(item.record_lineages)
                if missing:
                    reason, extent = "sources_unavailable", f"missing records={missing} of {total}"
                elif edited:
                    reason = "sources_edited"
                    extent = f"records={edited} of {total} edited since asked"
                else:
                    # Every record is here unchanged: what moved is whether they may merge.
                    reason = "sources_ineligible"
                    told = f", {undetermined} undetermined" if undetermined else ""
                    extent = (
                        f"records={total - undetermined} unchanged{told}, not eligible together"
                    )
                self._discard_ready_answer(item, reason, f"{extent}; {detail}")
                continue
            # A batch the snapshot found eligible with the guard lifted stays eligible here.
            with _lifted_if(item.captured_guarded):
                outcome = await self._consolidate(
                    messages,
                    batch,
                    prompt=self.merge_prompt,
                    transcript=item.transcript,
                    answer=item.answer,
                    remember_lossy=True,
                    merge_phase="apply",
                    prepared_sources=item.sources,
                )
            if outcome == "accepted":
                self._records_merged += 1
                changed = True
            elif outcome in {"rejected", "lossy", "incomplete"}:
                request = await off_loop(
                    self._merge_request,
                    messages,
                    batch,
                    item.transcript,
                    item.prompt,
                )
                key = request.refusal
                self._record_merges_rejected += 1
                self._refused_merges.add(key)
                if outcome in {"lossy", "incomplete"}:
                    self._split_merges.add(key)
        return changed

    def _remember_lossy_merges(
        self,
        messages: list[Message],
        worker: ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
        captured_guarded: bool | None,
    ) -> None:
        """Bind cached candidates to live sources before a later coverage step can use them."""
        self._sync_merge_coverage()
        coverage, prior = self._merge_coverage, worker._merge_coverage
        if (coverage.prompt, coverage.start, coverage.floor, coverage.step) != (
            prior.prompt,
            prior.start,
            prior.floor,
            prior.step,
        ):
            return
        for answer in prior.answers:
            batch = _background_batch_with_records(
                messages,
                worker._lossy_lineages[answer.sources],
                captured_guarded=captured_guarded,
                searched_guarded=answer.guarded,
            )
            if batch and (sources := source_key(messages, batch)) is not None:
                coverage.remember(replace(answer, sources=sources, guarded=captured_guarded))

    def _remember_merge_outcomes(
        self, worker: ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
    ) -> None:
        # These keys already include the prompt. A later prompt change cannot invalidate them.
        self._refused_merges.update(worker._refused_merges)
        self._split_merges.update(worker._split_merges)
        for key, seconds in worker._timed_out_merges.items():
            self._timed_out_merges[key] = max(seconds, self._timed_out_merges.get(key, 0))
        self._record_merges_rejected += worker._record_merges_rejected
        self._record_consolidations_lossy += worker._record_consolidations_lossy
        worker._record_merges_rejected = worker._record_consolidations_lossy = 0

    def _remember_record_search(
        self, worker: ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
    ) -> None:
        self._remember_merge_outcomes(worker)
        self._unwritten_groups.update(worker._unwritten_groups)
        self._write_deadlines = copy(worker._write_deadlines)
        if worker.merge_prompt != self.merge_prompt:
            return
        if worker.user_turns._summary_options_disabled:  # pyright: ignore[reportPrivateUsage]
            self.user_turns._summary_options_disabled = True  # pyright: ignore[reportPrivateUsage]
        if self._search_prompt != worker._search_prompt:
            self._searched.clear()
        self._search_prompt = worker._search_prompt
        self._searched.update(worker._searched)
        self._record_input_fits.update(worker._record_input_fits)
        self._batch_resume = worker._batch_resume
        self._pending_merges = list(worker._pending_merges)
        self._partial_answers["merge"] = worker._partial_answers["merge"].copy()
        self._partition_searches["merge"] = worker._partition_searches["merge"].copy()
        if worker.tokenizer is self.tokenizer and worker._partition_tokenizer is not None:
            self._partition_tokenizer = worker._partition_tokenizer

    @property
    def strategies(self) -> tuple[_Phase, ...]:
        """The phases, in the order :meth:`__call__` runs them.

        One source of truth for the order, and the attribute name is
        :class:`~agent_framework._compaction.TokenBudgetComposedStrategy`'s so that anything
        walking a composition to find a part -- :func:`~._nested.find_nested_strategy`, which
        the middleware wiring relies on -- reads one name rather than a name per composing class.
        """
        return (self.tool_results, self.user_turns)

    @property
    def repeat_records(self) -> bool:
        """Whether the recall middleware should ask again for new tool work. Always True here.

        The first part of this composition's design: every new batch of tool results is
        recorded, and the covered results dropped, rather than one record being written and the
        rest of the run's tool work left to the fallback. The setting belongs to the middleware,
        which the caller builds; this is how the composition says it wants it, and the code
        wiring the middleware turns it on for any strategy reporting True here. The standalone
        record strategy reports nothing, so its default is untouched.
        """
        return True

    @property
    def records_found(self) -> int:
        """:attr:`~._toolsummary.ToolResultAnchoredSummarizationCompactionStrategy.records_found`."""
        return self.tool_results.records_found

    @property
    def records_in_conversation(self) -> int:
        """:attr:`~._toolsummary.ToolResultAnchoredSummarizationCompactionStrategy.records_in_conversation`."""
        return self.tool_results.records_in_conversation

    @property
    def fallbacks_used(self) -> int:
        """:attr:`~._toolsummary.ToolResultAnchoredSummarizationCompactionStrategy.fallbacks_used`."""
        return self.tool_results.fallbacks_used

    @property
    def fallbacks_after_record(self) -> int:
        """:attr:`~._toolsummary.ToolResultAnchoredSummarizationCompactionStrategy.fallbacks_after_record`."""
        return self.tool_results.fallbacks_after_record

    @property
    def fallbacks_held_after_record(self) -> int:
        """:attr:`~._toolsummary.ToolResultAnchoredSummarizationCompactionStrategy.fallbacks_held_after_record`."""
        return self.tool_results.fallbacks_held_after_record

    @property
    def records_without_values(self) -> int:
        """Observed records quoting no distinctive value from eligible targets."""
        return self.tool_results.records_without_values

    @property
    def groups_held_unreachable_coverage(self) -> int:
        """Groups whose estimated value coverage exceeds the record target on the last pass."""
        return self.tool_results.groups_held_unreachable_coverage

    @property
    def groups_kept_uncovered(self) -> int:
        """:attr:`~._toolsummary.ToolResultAnchoredSummarizationCompactionStrategy.groups_kept_uncovered`."""
        return self.tool_results.groups_kept_uncovered

    @property
    def groups_preserved_uncovered(self) -> int:
        """:attr:`~._toolsummary.ToolResultAnchoredSummarizationCompactionStrategy.groups_preserved_uncovered`."""
        return self.tool_results.groups_preserved_uncovered

    @property
    def user_compactions(self) -> int:
        """:attr:`~._usersummary.UserTurnAnchoredSummarizationCompactionStrategy.user_compactions`."""
        return self.user_turns.user_compactions

    @property
    def user_messages_replaced(self) -> int:
        """:attr:`~._usersummary.UserTurnAnchoredSummarizationCompactionStrategy.user_messages_replaced`."""
        return self.user_turns.user_messages_replaced

    @property
    def user_summaries_in_conversation(self) -> int:
        """:attr:`~._usersummary.UserTurnAnchoredSummarizationCompactionStrategy.user_summaries_in_conversation`."""
        return self.user_turns.user_summaries_in_conversation

    @property
    def user_summary_tokens(self) -> int:
        """:attr:`~._usersummary.UserTurnAnchoredSummarizationCompactionStrategy.user_summary_tokens`."""
        return self.user_turns.user_summary_tokens

    @property
    def user_folds(self) -> int:
        """:attr:`~._usersummary.UserTurnAnchoredSummarizationCompactionStrategy.user_folds`.

        A user half in the boundary mode never folds on its own, so there every fold counted
        here is one the chain asked for -- :attr:`user_summaries_merged` -- or a replay of one
        on the other list. In the fold mode it also counts the user half's own folds.
        """
        return self.user_turns.user_folds

    @property
    def user_summaries_replayed(self) -> int:
        """:attr:`~._usersummary.UserTurnAnchoredSummarizationCompactionStrategy.user_summaries_replayed`."""
        return self.user_turns.user_summaries_replayed

    @property
    def user_summary_skips(self) -> int:
        """User-summary or fold requests skipped during the user half's cooldown."""
        return self.user_turns.user_summary_skips

    @property
    def user_summary_failures(self) -> int:
        """:attr:`~._usersummary.UserTurnAnchoredSummarizationCompactionStrategy.user_summary_failures`."""
        return self.user_turns.user_summary_failures

    @property
    def user_passes_below_trigger(self) -> int:
        """:attr:`~._usersummary.UserTurnAnchoredSummarizationCompactionStrategy.user_passes_below_trigger`.

        On this row it includes every pass where the record half alone brought the prompt under
        the shared line, which is the user half staying idle by design rather than starved; see
        the module docstring.
        """
        return self.user_turns.user_passes_below_trigger

    @property
    def user_passes_declined(self) -> int:
        """:attr:`~._usersummary.UserTurnAnchoredSummarizationCompactionStrategy.user_passes_declined`."""
        return self.user_turns.user_passes_declined

    @property
    def resources_latched(self) -> bool:
        """Whether the superseded-resource stage has fired for this conversation."""
        return self._resources_latched

    @property
    def refetchable_results_shortened(self) -> int:
        """Result notices applied across passes, including replays over original history."""
        return self._refetchable_results

    @property
    def drop_records_over_budget(self) -> bool:
        """Whether a prompt nothing else fits loses its oldest records."""
        return self._drop_records

    @property
    def skip_record_work_that_cannot_fit(self) -> bool:
        """Whether a chain skips record merges and rewrites that cannot fit even at best."""
        return self._skip_unfittable

    @property
    def over_budget_target_fraction(self) -> float:
        """The share of the budget an over-budget step works down to once it edits."""
        return self._over_budget_target

    @property
    def records_dropped(self) -> int:
        """Records dropped to fit the budget, each counted on the pass that decided it.

        Their content is not sent again until a pass has room for it, so a count that grew over
        a pass is the host's cue to tell the user that earlier context is missing.
        """
        return self._records_dropped

    @property
    def records_restored(self) -> int:
        """Dropped records sent again, each counted on the pass that brought it back."""
        return self._records_restored

    @property
    def reachable_savings(self) -> int | None:
        """The most tokens the next chain's record merges and rewrites could save, at best.

        What a foreground merge of every record it may hand over could save, and harder rewrites
        that ``chain_seconds`` has time to ask for, each at the best share an accepted answer has
        saved this session. Read again at the end of every chain, a deadline's included.
        ``None`` before any answer was accepted. A host still over its budget by more than this
        can go to its last resort at once.
        """
        return self._reachable_savings

    @property
    def chain_stops_cannot_fit(self) -> int:
        """Chains that skipped record merges and rewrites, as even their best case left it over."""
        return self._chain_stops_cannot_fit

    @property
    def resource_results_shortened(self) -> int:
        """Results the superseded-resource stage replaced with a stand-in."""
        return 0 if self._superseded is None else self._superseded.resource_results_shortened

    @property
    def resource_read_hook_results_shortened(self) -> int:
        """New result edits whose read identities came from the result hook."""
        return (
            0 if self._superseded is None else self._superseded.resource_read_hook_results_shortened
        )

    @property
    def resource_change_hook_results_shortened(self) -> int:
        """New result edits for which the change hook retired a resource."""
        return (
            0
            if self._superseded is None
            else self._superseded.resource_change_hook_results_shortened
        )

    @property
    def resource_arguments_shortened(self) -> int:
        """Call arguments the superseded-resource stage replaced with a stand-in."""
        return 0 if self._superseded is None else self._superseded.resource_arguments_shortened

    @property
    def resource_chars_reclaimed(self) -> int:
        """Characters the superseded-resource stage's replacements removed."""
        return 0 if self._superseded is None else self._superseded.resource_chars_reclaimed

    @property
    def resource_edits_held(self) -> int:
        """New edits and notices the superseded-resource re-read limit kept back."""
        return 0 if self._superseded is None else self._superseded.resource_edits_held

    def decision_state(self) -> ChainDecisions:
        """Return the chain's carried decisions and the record half's, independent of both."""
        return ChainDecisions(
            wait_since=self._wait_since,
            anchor=self._anchor,
            quiet_through=self._quiet_through,
            declined_behind=self._declined_behind,
            records=self.tool_results.decision_state(),
            host=self._host_decisions,
            resources_latched=self._resources_latched,
            refetchable_edits=tuple(sorted(self._refetchable_edits)),
            coverage_origins=tuple(
                (mid, after, before)
                for (mid, after), before in sorted(
                    self._coverage_origins.items(), key=lambda item: (item[0][0] or "", item[0][1])
                )
            ),
            dropped_records=tuple(sorted(self._dropped_records.items())),
            restored_records=self._restored_records,
            resource_edits=()
            if self._superseded is None
            else tuple(sorted(self._superseded.accepted_edits.items())),
        )

    def restore_decisions(self, decisions: ChainDecisions) -> None:
        """Put back decisions taken with :meth:`decision_state`, chain and record half alike.

        Decisions other than the ones in force let go of the list the last per-call pass left.
        """
        if self._carried is not None and decisions != self.decision_state():
            self._carried = None
            log_view_release(ViewReleaseReason.DECISIONS_RESTORED)
        self._put_decisions(decisions)

    def _put_decisions(self, decisions: ChainDecisions) -> None:
        self._coverage_origins = {
            (mid, after): before for mid, after, before in decisions.coverage_origins
        }
        self._host_decisions = (
            decisions.host
            if decisions.host.keys == tuple(self._host_strategies)
            else HostDecisions()
        )
        self._wait_since = decisions.wait_since
        self._anchor = decisions.anchor
        self._quiet_through = decisions.quiet_through
        self._declined_behind = decisions.declined_behind
        self._refetchable_edits = set(decisions.refetchable_edits)
        self._dropped_records = dict(decisions.dropped_records)
        self._restored_records = decisions.restored_records
        self._resources_latched = decisions.resources_latched
        if self._superseded is not None:
            self._superseded.restore_accepted_edits(dict(decisions.resource_edits))
        self.tool_results.restore_decisions(decisions.records)

    def _record_journal(self) -> dict[str, Any]:
        """The record edits for session state, each encoded once and copied out, lists too.

        A caller may change the state it is handed; the cached encoding must not change with it.
        Each text and member list is written once (:func:`~._record_replay.journal_state`).
        """
        states = self._edit_states
        edits = self._record_order
        kept = 0
        while kept < min(len(states), len(edits)) and states[kept][0] is edits[kept]:
            kept += 1
        del states[kept:]
        for index in range(kept, len(edits)):
            previous = edits[index - 1] if index else None
            states.append((edits[index], edit_state(edits[index], previous)))
        journal = journal_state(state for _, state in states)
        # Written only once an edit holds one, so a journal without any keeps its earlier shape.
        if any(edit.window for edit in edits):
            journal[JOURNAL_WINDOWS] = [edit.window for edit in edits]
        return journal

    def _merge_outcome_state(self) -> dict[str, Any]:
        """Search decisions that can arrive after the last phase saved the session."""
        state: dict[str, Any] = {
            "refused_merges": _refusal_states(self._refused_merges),
            "split_merges": _refusal_states(self._split_merges),
        }
        if self._timed_out_merges:
            state[_TIMED_OUT_MERGES_STATE] = [
                [*key, seconds] for key, seconds in sorted(self._timed_out_merges.items())
            ]
        return state

    def session_state(self) -> dict[str, Any]:
        """Return JSON-safe behavioral state for session persistence.

        The state carries no version of its own. Its shape changes between releases, and
        :meth:`restore_session_state` of an earlier release reads a later state without what
        it does not know: without its record edits, for one. A host that keeps state across
        releases stores :meth:`CompactionStack.to_dict`, whose version an earlier release
        refuses.
        """
        self._sync_merge_coverage()
        journal = self._record_journal()
        # Written only once set, so a conversation that never had one keeps its earlier shape.
        written: dict[str, Any] = {}
        if self._written_records:
            written[WRITTEN_RECORDS_STATE] = [
                record.to_dict() for record in self._written_records.values()
            ]
        if self._unwritten_groups:
            written[UNWRITTEN_GROUPS_STATE] = sorted(self._unwritten_groups)
        if self._write_deadlines != _RecordWriteDeadlines():
            written[_RECORD_WRITE_DEADLINES_STATE] = asdict(self._write_deadlines)
        return {
            **written,
            "decisions": self.decision_state().to_dict(),
            _USER_TURNS_STATE: self.user_turns.session_state(),
            "merge_coverage": self._merge_coverage.snapshot(),
            **self._role_verdicts.session_state(),
            "kept_records": self._kept_states(journal),
            "reshaped_records": sorted(self._reshaped),
            RECORD_JOURNAL: journal,
            "searched_records": [
                [
                    start,
                    limit,
                    found.covered,
                    found.records,
                    found.batch,
                    found.ended,
                    found.past_limit,
                ]
                for (start, limit), found in sorted(self._searched.items())
            ],
            "search_prompt": self._search_prompt,
            "record_input_fits": [
                [prompt, record, limit, fits]
                for (prompt, record, limit), fits in sorted(self._record_input_fits.items())
            ],
            "batch_resume": list(self._batch_resume) if self._batch_resume is not None else None,
            "pending_merges": [
                [pending.count, pending.records, pending.depth, pending.prompt, pending.limit]
                for pending in self._pending_merges
            ],
            "partition_searches": {
                operation: [
                    [key, search.start, search.candidate, [list(link) for link in search.links]]
                    for key, search in entries.items()
                ]
                for operation, entries in self._partition_searches.items()
                if entries
            },
            "partial_answers": {
                operation: [[key, list(parts), cut] for key, (parts, cut) in entries.items()]
                for operation, entries in self._partial_answers.items()
                if entries
            },
            "shed_ids": sorted(self._shed_ids),
            "shed_groups": sorted(self._shed_groups),
            **self._merge_outcome_state(),
            "refused_rewrites": [
                {
                    _REFUSAL_DIGEST: digest,
                    _REFUSAL_COUNT: count,
                    _REFUSAL_POLICY: policy,
                    "attempt": attempt,
                }
                for (digest, count, policy), attempt in self._refused_rewrites.items()
            ],
        }

    def _kept_states(self, journal: dict[str, Any]) -> list[dict[str, Any]]:
        """The kept replacements for session state, none with its transcript.

        A kept text is nearly always an edit's too, and is then named by where ``journal``
        holds it, not written a second time.
        """
        positions = journal_text_positions(journal)
        states: list[dict[str, Any]] = []
        for (digest, count), kept in self._kept_records.items():
            state: dict[str, Any] = {
                _REFUSAL_DIGEST: digest,
                "source_count": count,
                _KEPT_HEAD: kept.head,
                _KEPT_CHARS: kept.chars,
            }
            position = positions.get(tuple(kept.text) if isinstance(kept.text, list) else kept.text)
            if position is None:
                state["text"] = copy(kept.text)
            else:
                state[_KEPT_JOURNAL_TEXT] = position
            states.append(state)
        return states

    @staticmethod
    def _stored_kept(data: dict[str, Any]) -> dict[tuple[str, int | None], _Kept]:
        """The kept replacements in session state, keyed as they are found again.

        One written with its transcript is digested here.

        Raises:
            ValueError: An entry names a journal text the state does not hold.
        """
        kept_records = data["kept_records"]
        if isinstance(kept_records, dict):
            counts = data.get("kept_record_counts", {})
            return {
                (_digest(transcript), counts.get(transcript)): _Kept.of(text, transcript)
                for transcript, text in cast(dict[str, str], kept_records).items()
            }
        found: dict[tuple[str, int | None], _Kept] = {}
        texts: list[Any] | None = None
        for entry in kept_records:
            if "transcript" in entry:
                transcript = entry["transcript"]
                key = (_digest(transcript), entry["source_count"])
                found[key] = _Kept.of(copy(entry["text"]), transcript)
                continue
            if _KEPT_JOURNAL_TEXT not in entry:
                text = copy(entry["text"])
            elif RECORD_JOURNAL in data:
                if texts is None:
                    texts = journal_texts(data[RECORD_JOURNAL])
                text = journal_text(texts, entry[_KEPT_JOURNAL_TEXT])
            else:
                raise ValueError("Compaction kept record names a text of a journal that is absent.")
            found[(entry[_REFUSAL_DIGEST], entry["source_count"])] = _Kept(
                text, entry[_KEPT_HEAD], entry[_KEPT_CHARS]
            )
        return found

    def restore_session_state(self, data: dict[str, Any]) -> None:
        """Replace behavioral state with a snapshot from :meth:`session_state`.

        A snapshot other than the one the strategy would write now lets go of the list the last
        per-call pass left: that list belongs to the decisions that made it.
        """
        # Read before anything is replaced: a journal that names an entry it lacks is refused.
        journal = (
            edits_from_state(journal_edit_states(data[RECORD_JOURNAL]))
            if RECORD_JOURNAL in data
            else None
        )
        kept = self._stored_kept(data)
        if self._carried is not None and (restored := _without_prompt_verdicts(data)) != (
            held := _without_prompt_verdicts(self.session_state())
        ):
            self._carried = None
            log_view_release(
                ViewReleaseReason.STATE_RESTORED,
                state_keys=_differing_state(held, restored),
            )
        self._role_verdicts.restore(data)
        self._put_decisions(ChainDecisions.from_dict(data["decisions"]))
        self.user_turns.restore_session_state(data[_USER_TURNS_STATE])
        self._sync_merge_coverage()
        self._merge_coverage.restore(data.get("merge_coverage", {}))
        self._kept_records = kept
        self._reshaped = set(data.get("reshaped_records", []))
        if journal is not None:
            windows = journal_windows(data[RECORD_JOURNAL], len(journal))
            for edit, window in zip(journal, windows, strict=True):
                edit.window = window
            self._record_order = journal
        elif RECORD_EDITS in data:
            # Written before each text and member list was kept once.
            self._record_order = edits_from_state(data[RECORD_EDITS])
        else:
            # Written before an edit's shed state was kept as what changed since the one before.
            self._record_order = [
                replace(edit, shed_groups=sorted(edit.shed_groups))
                for edit in (RecordEdit(**entry) for entry in data.get("record_order", []))
            ]
        self._edit_states = []
        # Earlier snapshots of this schema kept only searches that found nothing.
        searched = data.get("searched_records", data.get("unpaired_records", []))
        self._searched = {}
        for entry in searched:
            if len(entry) not in (4, 6, 7):
                continue
            fields = list(entry[2:])
            if len(fields) == 5 and not (
                fields[4] is None
                or (isinstance(fields[4], (int, float)) and not isinstance(fields[4], bool))
            ):
                # A stop saved without the factor that made it cannot say when it still holds.
                fields[4] = None
            self._searched[(entry[0], entry[1])] = _Searched(*fields)
        self._search_prompt = data.get("search_prompt")
        self._record_input_fits = {
            (entry[0], entry[1], entry[2]): entry[3] for entry in data.get("record_input_fits", [])
        }
        resume = data.get("batch_resume")
        self._batch_resume = cast(tuple[str, int, int, str, int], tuple(resume)) if resume else None
        self._pending_merges = [_PendingMerge(*entry) for entry in data.get("pending_merges", [])]
        for operation in self._partition_searches:
            self._partition_searches[operation] = {
                key: PartitionSearch(start, candidate, [(a, b) for a, b in links])
                for key, start, candidate, links in data.get("partition_searches", {}).get(
                    operation, []
                )
            }
        for operation in self._partial_answers:
            self._partial_answers[operation] = {
                key: (tuple(parts), cut)
                for key, parts, cut in data.get("partial_answers", {}).get(operation, [])
            }
        self._shed_ids = {value for value in data["shed_ids"] if durable_message_id(value)}
        self._shed_groups = set(data.get("shed_groups", []))
        self._written_records = {
            record.anchor: record
            for record in map(SummarizerRecord.from_dict, data.get(WRITTEN_RECORDS_STATE, []))
        }
        self._unwritten_groups = set(data.get(UNWRITTEN_GROUPS_STATE, []))
        deadlines = data.get(_RECORD_WRITE_DEADLINES_STATE, {})
        ratio = deadlines.get("output_ratio")
        if type(ratio) is not float or not isfinite(ratio) or ratio <= 0:
            ratio = _INITIAL_WRITE_RATIO
        self._write_deadlines = _RecordWriteDeadlines(
            deadlines.get("max_groups"),
            deadlines.get("empty_stops", 0),
            deadlines.get("warned", False),
            ratio,
        )
        self._timed_out_merges = {
            (digest, count, policy): seconds
            for digest, count, policy, seconds in data.get(_TIMED_OUT_MERGES_STATE, [])
        }
        self._refused_merges = _stored_refusals(data["refused_merges"])
        self._split_merges = (
            _stored_refusals(data["split_merges"]) & self._refused_merges
            if "split_merges" in data
            else set(self._refused_merges)
        )
        rewrites: dict[str, int] | list[dict[str, Any]] = data["refused_rewrites"]
        self._refused_rewrites = (
            {}
            if isinstance(rewrites, dict)
            else {
                key: entry["attempt"]
                for entry in rewrites
                if (key := _stored_refusal(entry)) is not None
            }
        )

    @property
    def merge_coverage_share(self) -> float:
        """Starting coverage for record merges and rewrites."""
        self._sync_merge_coverage()
        return self._merge_coverage.start

    @property
    def merge_coverage_floor(self) -> float:
        """Lowest coverage allowed under record-share pressure."""
        self._sync_merge_coverage()
        return self._merge_coverage.floor

    @property
    def merge_coverage_step(self) -> float:
        """Size of one coverage decrement."""
        return self._merge_coverage.step

    @property
    def merge_answer_cache_bytes(self) -> int:
        """Maximum serialized UTF-8 bytes retained for refused merge answers."""
        return self._merge_coverage.cache_bytes

    @property
    def current_merge_coverage_share(self) -> float:
        """Current acceptance bar, persisted with the session."""
        self._sync_merge_coverage()
        return self._merge_coverage.current

    @property
    def record_consolidations_by_coverage(self) -> dict[float, int]:
        """Newly accepted merges and rewrites at each bar on this instance, excluding replay."""
        return dict(self._record_consolidations_by_coverage)

    @property
    def record_values_omitted(self) -> int:
        """Sum of distinctive source values omitted by newly accepted merges and rewrites."""
        return self._record_values_omitted

    @property
    def user_passes_waited(self) -> int:
        """Passes where the user half was over the line and held back for a record that was due.

        This row's own count, not the user half's: on these passes the user half was not asked
        at all, so none of its counters moved. Counted per pass, as ``USERUNDER`` is, so one
        wait on the live path usually reads three or four -- the copy and store passes of the
        crossing turn and the pinned call's pass -- and a wait that ended in a record reads
        beside a ``RECORDS`` that grew, where one that ran out reads beside the ``USERCOMPACT``
        that followed it. ``USERWAIT`` in the flags. See :meth:`_holds_for_record`.
        """
        return self._user_passes_waited

    @property
    def tokens_removed_by_record_phase(self) -> int:
        """Tokens the record phase has removed from the prompt over this run.

        A running total of per-pass drops in the included token count, taken straight after the
        record phase and before the user phase or the chain, so it is the record phase's own work:
        the fallback runs at the end of the chain and is not in it. Read beside
        :attr:`user_messages_replaced` it says how the two halves divided the work. Floored at zero
        per pass, because removal markers can leave a pass larger than it started.

        Not a flag: it is a token count rather than an event count, and it moves with the
        workload rather than with the strategy.
        """
        return self._removed_by_record

    @property
    def summarizer_records(self) -> bool:
        """Whether the summarizer writes the record once recall has stopped for the session."""
        return self._summarizer_records

    @property
    def records_written(self) -> int:
        """Records the summarizer wrote for tool groups the model never recorded.

        Each is a summarizer call. Counted when accepted, not when put back on another list.
        """
        return self._records_written

    @property
    def records_reshaped(self) -> int:
        """Model-made records the chain rewrote as written records, paying their values once.

        The chain's first step, lossless and with no summarizer call: see :meth:`_reshape_records`.
        Counted when decided, not when put back on another list.
        """
        return self._records_reshaped

    @property
    def records_merged(self) -> int:
        """Record merges the chain kept in step a: one a pass, or one a batch with a record budget.

        Each is a summarizer call and a rewrite of the prompt from the oldest record it replaced,
        and a floor under the prompt lowered from several records to one. ``RECMERGE`` in the
        flags.
        """
        return self._records_merged

    @property
    def record_merges_rejected(self) -> int:
        """Merges of the records that came back no smaller, or lossy, and were discarded.

        Step a refused on the generic rule: the old records stayed and the chain moved on. Counted
        once per refusal: the same records met again, on the other list or on a later pass, are
        skipped and counted under :attr:`record_merges_skipped`. ``RECMERGEREJ``.
        """
        return self._record_merges_rejected

    @property
    def user_summaries_merged(self) -> int:
        """Passes where the chain folded the standing user summaries into one, and kept it.

        Step b. Also counted by the user half as a fold, which is what the machinery is.
        ``USERMERGE`` in the flags.
        """
        return self._user_summaries_merged

    @property
    def user_merges_rejected(self) -> int:
        """Folds the chain asked for that came back no smaller, discarded. ``USERMERGEREJ``."""
        return self._user_merges_rejected

    @property
    def record_rewrites(self) -> int:
        """Harder rewrites of the record the chain tried, kept or not. ``RECHARDER`` in the flags.

        Step c, counted per attempt, so a row reading ``RECHARDER:2`` on a pass-bounded
        ``harder_attempts`` of two used every attempt it had. A summarizer that did not answer
        still used an attempt.
        """
        return self._record_rewrites

    @property
    def record_consolidations_lossy(self) -> int:
        """Of the refused merges and rewrites, those that were smaller but dropped values.

        Counted inside :attr:`record_merges_rejected` and :attr:`record_rewrites_rejected`
        rather than beside them: a lossy answer is refused exactly like one that is no smaller.
        See :meth:`_keeps_values`. ``RECLOSSY``.
        """
        return self._record_consolidations_lossy

    @property
    def record_rewrites_rejected(self) -> int:
        """Of :attr:`record_rewrites`, those refused as no smaller, as saving too little, or lossy.

        ``RECHARDERREJ`` in the flags.

        Counted once per refusal, as :attr:`record_merges_rejected` is: the attempt met again on
        the same record is skipped, under :attr:`record_rewrites_skipped`.
        """
        return self._record_rewrites_rejected

    @property
    def record_merges_skipped(self) -> int:
        """Merges skipped after refusal, retained request timeout or for lack of answer room.

        Step a skipped for :meth:`_merge_records`'s reason, per pass, or because the shortest
        text holding the values a batch must keep exceeds the answer budget of its capped
        request; see :meth:`_merge_batch`. On the live path the store pass skips what the copies
        pass refused, so :attr:`record_merges_rejected` counts each refusal once.
        ``RECMERGESKIP`` in the flags.
        """
        return self._record_merges_skipped

    @property
    def record_rewrites_skipped(self) -> int:
        """Harder rewrite attempts skipped after a refusal or for lack of room for required values.

        Step c, per attempt, as :attr:`record_rewrites` is: an attempt skipped here is neither
        tried nor refused, and costs nothing. See :meth:`_rewrite_records` for which attempts a
        refusal forecloses. The store pass skips what its copies pass refused rather than
        replaying it, so a refusal is counted once under :attr:`record_rewrites` and
        :attr:`record_rewrites_rejected`. ``RECHARDERSKIP`` in the flags.
        """
        return self._record_rewrites_skipped

    @property
    def record_summary_failures(self) -> int:
        """Record merges and rewrites where the summarizer raised or answered with nothing.

        The conversation is left as it was, exactly as on the user half's failures, and the chain
        moves on. ``RECSUMMFAIL`` in the flags; not a seed-record column, because the run-level
        summarizer failure count already carries the calls.
        """
        return self._record_summary_failures

    @property
    def last_resort_fallbacks(self) -> int:
        """Passes on which the chain reached step d and ran the record half's fallback.

        Counts the fallback being *run*, where ``RECFALLBACK`` counts it changing something and
        ``RECHELD`` counts tool groups being held from it: non-zero says everything above it in
        the chain was tried and was not enough. Beside ``DQ`` it is step e, the intended loud
        failure. ``LASTFALLBACK`` in the flags.
        """
        return self._last_resort_fallbacks

    @property
    def chain_targets_reached(self) -> int:
        """Passes on which the chain started and brought the prompt down to its target.

        The target is the budget less :attr:`chain_gain_fraction` of the tokens behind the
        chain's earliest edit on that pass -- see :data:`DEFAULT_CHAIN_GAIN_FRACTION` -- or the
        budget itself at a fraction of zero. ``CHAINTARGET`` in the flags. Counted per pass, so
        one firing on the live path can read twice: once on a call's copies and once on the
        store.
        """
        return self._chain_targets_reached

    @property
    def chain_timeouts(self) -> int:
        """Passes whose last-resort summarizer work exhausted its shared deadline."""
        return self._chain_timeouts

    @property
    def chain_targets_missed(self) -> int:
        """Passes on which the chain started and every step it had left the prompt above its target.

        Under the budget or over it: a firing that fitted but fell short of the target counts
        here, and so does one that ended over the budget, which the row also reads as ``DQ`` if a
        model call went out that way. ``CHAINSHORT`` in the flags.
        """
        return self._chain_targets_missed

    @property
    def chain_decisions_kept(self) -> int:
        """Passes on which a decision the chain made earlier was put back on the list in hand.

        A merged or rewritten record, a user fold, or narration the chain's fallback shed, made
        on one of the live path's two lists and missing from the other -- see
        :meth:`_keep_decisions`. Nothing is asked or decided on these passes, so a high count is
        not spend: it is how often the two lists would otherwise have disagreed, and the model
        been sent back what it had already been sent without. ``CHAINKEPT`` in the flags.
        """
        return self._decisions_kept

    @property
    def calls_resumed(self) -> int:
        """Per-call passes that started from the list the previous call's pass left.

        A host that hands every model call a rebuilt list -- copies of its stored messages, or
        the tool loop's list without what a pass inserted -- would otherwise have every
        decision put back on every call; see :mod:`._carryover`. A pass that resumes finds its
        records, notes and exclusions standing, so it does not add to
        :attr:`chain_decisions_kept`.
        """
        return self._calls_resumed

    @property
    def carries_view(self) -> bool:
        """Whether the list the last per-call pass left is being kept for the next call."""
        return self._carried is not None

    @property
    def has_saved_view(self) -> bool:
        """Whether a saved layout waits for the next pass to match it to history."""
        return self._saved_view is not None

    def forget_carried_view(
        self,
        *,
        reason: ViewReleaseReason = ViewReleaseReason.HOST,
        outcome: SavedLayoutOutcome | None = None,
        session_id: str | None = None,
    ) -> None:
        """Release the list kept for the next call; the next pass puts its decisions back.

        The strategy's own restore methods do this for a state other than the one it holds. A
        host that restores one half on its own, through ``tool_results`` or ``user_turns``,
        calls this itself. ``reason`` and ``outcome`` are logged at DEBUG when a view was held,
        with ``session_id`` when the caller releases a view on behalf of another session.
        To end a registry-managed turn, call ``registry.release_carried_view(session_id)``.
        """
        if self._carried is not None:
            log_view_release(reason, outcome, session_id=session_id)
        self._carried = None
        self._saved_view = None

    def restore_saved_view(self, saved: dict[str, Any], *, source: str = PASS_MODE_SAVED) -> None:
        """Offer a layout from trusted session storage for the next pass to match to history.

        ``source`` names where it came from in the pass's summary line.
        """
        if self._carried is not None:
            log_view_release(ViewReleaseReason.SAVED_OFFERED)
        self._carried = None
        self._saved_view = saved
        self._saved_view_source = source

    def rebuild_view(self, reason: str) -> None:
        """Discard any pending view and attribute the next full pass to this reason."""
        self.forget_carried_view(reason=ViewReleaseReason.INVALIDATED)
        self._rebuild_reason = reason

    @property
    def pass_decided(self) -> bool:
        """Whether the last pass chose what to start from, before it failed or finished (#3094).

        False for one that stopped earlier, as when the call's overhead alone exceeds the budget:
        it never matched a layout it was offered.
        """
        return self._pass_mode != PASS_MODE_UNDECIDED

    @property
    def pass_resumed_saved_view(self) -> bool:
        """Whether the last pass began from a saved or persisted layout it was offered (#3094).

        False when it had none, declined the offered layout and rebuilt, or began from a view an
        earlier pass carried.
        """
        return self._pass_resumed_saved

    @property
    def pass_continued_view(self) -> bool:
        """Whether the last pass began from the view an earlier pass carried, restored or not.

        False for a pass that declined the carried view and rebuilt from the list, and for one
        that stopped before choosing what to start from.
        """
        return self._pass_continued

    @property
    def carried_source_count(self) -> int | None:
        """How many handed messages the carried view accounts for, or None when it holds none."""
        return None if self._carried is None else len(self._carried.contents)

    def persisted_view_parts(
        self, *, unchanged_earlier: str | None = None, handed_sources: int | None = None
    ) -> tuple[str | None, str, str, str] | None:
        """The carried view cut at the turn boundary, keeping the view (#2995).

        Returns the earlier-turns layout, its digest, the current-turn layout and the current
        part's binding (:meth:`persisted_view_binding`), or None when the view cannot be
        represented, as :meth:`take_saved_view` would refuse it. The earlier layout is None when
        its digest is ``unchanged_earlier``. A continued view reuses that digest when its earlier
        inputs still match. A full comparison hashes the layout as a stream, so an unchanged
        earlier part never needs to be serialized in full.

        ``handed_sources`` limits the view to the first that many sources: the messages the
        host handed the run, which it has stored. A message the run produced reaches the next
        turn as the host stored it, which can differ from what the pass saw (another message
        id, an argument written differently), and would make the whole view misfit; left out,
        it is simply new history after the view. When an inserted message would stand for
        sources on both sides of that cut, the view is cut at the turn's user message instead;
        None when that cut cannot be made either.
        """
        parts = self.persisted_view_parts_or_skip(
            unchanged_earlier=unchanged_earlier, handed_sources=handed_sources
        )
        return None if isinstance(parts, ViewWriteSkip) else parts[:4]

    @property
    def carry_decline(self) -> CarryDecline | None:
        """Why the last pass could not continue the carried view; None when it did or had none."""
        return self._carry_decline

    @property
    def view_layout_gap(self) -> LayoutGap | None:
        """Why the last :meth:`persisted_view_parts_or_skip` found the layout unrepresentable."""
        return self._view_layout_gap

    def persisted_view_parts_or_skip(
        self, *, unchanged_earlier: str | None = None, handed_sources: int | None = None
    ) -> tuple[str | None, str, str, str, dict[str, Any]] | ViewWriteSkip:
        """:meth:`persisted_view_parts` with the binding's inputs, or why there is no view.

        The inputs (:meth:`view_binding_inputs`) are stored with the current part, so a later
        process that refuses the view can say which of them moved (#3094).
        """
        self._view_layout_gap = None
        carried = self._carried
        if carried is None:
            return ViewWriteSkip.NO_CARRIED_VIEW
        decisions = self.session_state()
        if carried.decisions_before_storage is not None and _view_decisions(
            carried.decisions_before_storage
        ) != _view_decisions(decisions):
            return ViewWriteSkip.DECISIONS_MOVED
        boundary = source_turn_boundary(carried.states)
        cached = carried.earlier_layout
        if cached is not None and cached.digest == unchanged_earlier and cached.count == boundary:
            current_data = cached.current(carried, handed_sources)
            if current_data is not None:
                try:
                    current = canonical_json(current_data)
                except (TypeError, ValueError, RecursionError):
                    return ViewWriteSkip.NOT_SERIALIZABLE
                return self._bound_parts(decisions, None, cached.digest, current)

        data = _layout_data(carried)
        if isinstance(data, LayoutGap):
            self._view_layout_gap = data
            return ViewWriteSkip.UNREPRESENTABLE
        required = data["required"]
        if handed_sources is not None and handed_sources < len(data["sources"]):
            handed = split_layout_data(data, handed_sources)
            # The split refuses an insert that names sources on both sides. One that names none
            # is a written record, which a merge of handed and produced records would leave in
            # the part left out while the kept part shows the handed one excluded: kept without
            # it, the view would lose those facts. A record stands for records on its own side
            # of the turn boundary only, so that can happen only when the host handed part of
            # the current turn (#3115), or no turn has started and every record is on one side.
            turn_start = source_turn_start(carried.states, carried.contents, carried.links)
            if handed is None or (
                (turn_start is None or handed_sources > turn_start + 1)
                and any(
                    "insert" in entry and not names_sources(entry["insert"])
                    for entry in handed[1]["order"]
                )
            ):
                # Cut at the turn's user message instead, which no record crosses, so the next
                # turn redoes the current turn rather than the whole history (#3241). A stored
                # user summary after that message would put the turn's start in the earlier
                # part; then, as with no turn, the turn's earlier write stays the stored view.
                handed = (
                    split_layout_data(data, turn_start + 1)
                    if turn_start is not None
                    and turn_start + 1 < handed_sources
                    and source_turn_boundary(carried.states) == turn_start
                    else None
                )
                if handed is None:
                    return ViewWriteSkip.PRODUCED_ACROSS_CUT
            data = handed[0]
        boundary = min(boundary, len(data["sources"]))
        parts = split_layout_data(data, boundary)
        del data
        if parts is None:
            return ViewWriteSkip.NO_TURN_SPLIT
        try:
            if unchanged_earlier is None:
                earlier = canonical_json(parts[0])
                earlier_digest = layout_text_digest(earlier)
            else:
                earlier_digest = streamed_layout_digest(parts[0])
                earlier = None if earlier_digest == unchanged_earlier else canonical_json(parts[0])
            current = canonical_json(parts[1])
        except (TypeError, ValueError, RecursionError):
            return ViewWriteSkip.NOT_SERIALIZABLE
        carried.earlier_layout = EarlierLayout.capture(carried, parts[0], earlier_digest, required)
        return self._bound_parts(decisions, earlier, earlier_digest, current)

    def _bound_parts(
        self, decisions: dict[str, Any], earlier: str | None, earlier_digest: str, current: str
    ) -> tuple[str | None, str, str, str, dict[str, Any]] | ViewWriteSkip:
        binding = self._view_binding(decisions, earlier_digest, current)
        inputs = self.view_binding_inputs(earlier_digest, decisions)
        if binding is None or inputs is None:
            return ViewWriteSkip.NO_FINGERPRINT
        return earlier, earlier_digest, current, binding, inputs

    def view_binding_inputs(
        self, earlier_digest: str, decisions: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        """Digests of what a current part's binding covers, one per input (#3094).

        The binding is one digest of the decisions, the settings and the earlier part; these
        keep them apart, each decision entry on its own, so a view refused as bound to other
        decisions or settings can be told by what. None when the settings cannot be
        fingerprinted, as the binding is.
        """
        fingerprint = self.configuration_fingerprint()
        if fingerprint is None:
            return None
        bound = _view_decisions(self.session_state() if decisions is None else decisions)
        entries: dict[str, str] = {}
        for name, value in bound.items():
            if name in _NAMED_DECISION_ENTRIES and isinstance(value, dict):
                for inner, part in cast(dict[str, Any], value).items():
                    entries[f"{name}.{inner}"] = json_digest(part)
            else:
                entries[name] = json_digest(value)
        return {
            VIEW_INPUT_SETTINGS: fingerprint,
            VIEW_INPUT_EARLIER: earlier_digest,
            VIEW_INPUT_DECISIONS: entries,
        }

    def _view_binding(
        self, decisions: dict[str, Any], earlier_digest: str, current: str
    ) -> str | None:
        fingerprint = self.configuration_fingerprint()
        if fingerprint is None:
            return None
        bound = {**_view_decisions(decisions), _VIEW_CONFIGURATION_KEY: fingerprint}
        return _layout_digest(bound, f"{earlier_digest}\n{current}")

    def configuration_fingerprint(self) -> str | None:
        """A digest of the settings and prompts that shape a view, for binding a persisted one.

        Every public setting of this strategy, its two halves and the tool-result half's
        fallback that is a plain value, a mapping or a sequence (nested values included), the
        qualified name and code of a callable one (:func:`_callable_fingerprint`), and the
        fallback's type; clients and tokenizers are not
        settings of a view. None when a setting holds a value JSON cannot represent: such a
        strategy neither writes nor accepts a persisted view, rather than bind it to settings
        that were left out. Decisions are snapshots of what was done, so a process configured
        differently can restore the same decisions: the fingerprint is what refuses a view
        written under other prompts or limits.
        """

        def plain(value: Any) -> bool:
            return value is None or isinstance(value, (str, int, float, bool))

        def settings(part: Any) -> dict[str, Any]:
            found: dict[str, Any] = {}
            attributes = cast(dict[str, Any], vars(part))
            for name, value in attributes.items():
                if name.startswith("_") or (part is self.user_turns and name == "prompt_judging"):
                    continue
                if plain(value):
                    found[name] = value
                elif isinstance(value, Mapping):
                    found[name] = dict(cast(Mapping[Any, Any], value))
                elif isinstance(value, (list, tuple)):
                    found[name] = list(cast(list[Any], value))
                elif callable(value) and hasattr(value, "__qualname__"):
                    found[name] = _callable_fingerprint(value)
            return found

        fallback = self.tool_results.fallback
        superseded = self._superseded
        # Every callable setting is fingerprinted inside the boundary, so one that cannot be
        # represented declines persisted views rather than failing the call.
        try:
            composed = settings(self)
            if self._refetch_notices:
                composed["refetchable_tools"] = self._refetch_notices
            if self._refetch_notice_of is not None:
                composed["refetchable_notice"] = _hook_fingerprint(
                    self._refetch_notice_of, strict=True
                )
            if self._drop_records:
                composed[_DROP_RECORDS_SETTING] = True
            if self._over_budget_target != _OVER_BUDGET_TARGET_OFF:
                composed[_OVER_BUDGET_TARGET_SETTING] = self._over_budget_target
            if self._host_strategies:
                composed["host_strategies"] = list(self._host_strategies)
            if self.record_write_seconds == _DEFAULT_RECORD_WRITE_SECONDS:
                del composed["record_write_seconds"]
            # A stored view stays valid: its records are what they are, however they were asked for.
            if self.state_record_values:
                del composed["state_record_values"]
            if self.worker_record_write_seconds == _DEFAULT_WORKER_RECORD_WRITE_SECONDS:
                del composed["worker_record_write_seconds"]
            # When a ready merge lands changes no view a pass writes, and the clock moves.
            del composed["merge_cache_seconds"], composed["last_call_at"]
            # Which answers a worker prepares; an applied one is a decision like any other.
            del composed["merges_across_reasoning"], composed["background_chain_seconds"]
            if not self._summarizer_records:
                composed[_SUMMARIZER_RECORDS_SETTING] = False
            if self._supersede_key is not None:
                composed[_SUPERSEDE_KEY_SETTING] = _callable_fingerprint(self._supersede_key)
            # Added only when on, so a configuration without it keeps the digest it had.
            resources = (
                {}
                if superseded is None
                else {
                    "superseded": {
                        **superseded.settings(),
                        **{
                            name: None if hook is None else _hook_fingerprint(hook)
                            for name, hook in (
                                ("resource_key", superseded.resource_key),
                                ("succeeded", superseded.succeeded),
                                ("resources_read", superseded.resources_read),
                                ("resources_changed", superseded.resources_changed),
                            )
                            if hook is not None or name in ("resource_key", "succeeded")
                        },
                    }
                }
            )
            judging = configured(self)
            return json_digest(
                {
                    **resources,
                    **({"prompt_judging": judging.fingerprint} if judging else {}),
                    "composed": composed,
                    "tool_results": settings(self.tool_results),
                    "fallback": {
                        "type": f"{type(fallback).__module__}.{type(fallback).__qualname__}",
                        **settings(fallback),
                    },
                    "user_turns": settings(self.user_turns),
                }
            )
        except (AttributeError, TypeError, ValueError, RecursionError):
            return None

    def persisted_view_binding(self, earlier_digest: str, current: str) -> str | None:
        """What binds a current-turn part to these decisions and to its earlier-turns part.

        The current part binds the layout decisions, configuration and earlier part's digest.
        None when the settings cannot be fingerprinted (:meth:`configuration_fingerprint`).
        """
        return self._view_binding(self.session_state(), earlier_digest, current)

    def persisted_view_offer(self, earlier: str, current: str) -> dict[str, Any] | None:
        """The two parts joined into one saved layout, bound to these decisions, or None."""
        joined = join_layouts(earlier, current)
        if joined is None:
            return None
        return {
            "version": SAVED_VIEW_VERSION,
            "layout": joined,
            "digest": _layout_digest(_without_prompt_verdicts(self.session_state()), joined),
        }

    async def compact_stored(
        self,
        messages: list[Message],
        *,
        bound: str | None = None,
        handed_sources: int | None = None,
    ) -> tuple[bool, bool]:
        """Compact stored history as calling the strategy does, keeping a view of what it left.

        Returns whether the list changed, and whether the pass now carries the list it left as
        the view. It does when the decisions it leaves differ from ``bound``
        (:meth:`view_decisions_digest`), those the stored view is bound to, which the next turn
        would decline it for (#3067). They move after the last per-call write too: a pass that
        writes nothing, or this pass deciding on what the run produced. The list this pass
        leaves is what the host stores and hands the next turn. Without ``bound``, the decisions
        this pass began with stand in for it.

        An item a host rewrote in place on a call of the run, noted with
        :func:`~._handed_form.handed_form`, is recorded in the form it was first handed, as the
        per-call passes record it and the next turn matches it.

        With the record-merge bundle's ``defer_stored_chain``, a list over the budget is left
        over it: the chain's summarizer work goes to a worker started as this pass returns, and
        nothing is shed or refused here. The next pass that sends applies the answers and holds
        the list to the budget. ``handed_sources`` is how many of the list's first messages the
        host handed the turn, for a host that hands the run's own back in another form: the
        worker is then given those alone (:meth:`stored_call`).
        """
        with self._timed_stored_pass():
            with self._stage(PassStage.HANDED):
                async with handed_form(messages):
                    handed = await off_loop(Handed.take, messages)
            if bound is None:
                with self._stage(PassStage.DECISIONS):
                    bound = await off_loop(self.view_decisions_digest)
            self._pass_handed = handed
            try:
                changed = await self.stored_call(messages, handed_sources=handed_sources)
            finally:
                self._pass_handed = None
            with self._stage(PassStage.DECISIONS):
                unmoved = await off_loop(self.view_decisions_digest) == bound
            if unmoved:
                return changed, False
            with self._stage(PassStage.CARRY):
                self._carried = await off_loop(CarriedView, handed, messages)
            self._saved_view = None
            return changed, True

    def stored_pass_adds_nothing(self, messages: list[Message], *, bound: str) -> bool:
        """Whether the last per-call pass left a stored-history pass nothing to do.

        For a host that rebuilds its history, which never reads the list that pass leaves. The
        view must still be held and the decisions be those the stored view is bound to
        (``bound``), so the next turn resumes from it. Only the model's answer may follow what
        the last call was sent: the stored pass decides on anything else no pass has read. With
        the answer the prompt must fit the input budget: over it, the stored pass has a chain to
        run or to hand to a worker. A host strategy or a replaced phase can act on the answer
        itself, so neither may be present.
        """
        carried = self._carried
        if carried is None or self._host_strategies or not self._stock_phases():
            return False
        answer = [*takewhile(lambda message: message.role == "assistant", reversed(messages))]
        before = messages[: len(messages) - len(answer)]
        if not before or not _was_sent(before, carried.contents):
            return False
        # Counted on copies: the stored messages are the host's.
        new = _without_sent(answer[::-1], carried)
        prompt = counted_history(carried.view, new, self.tokenizer)
        return (
            included_token_count(prompt) <= self._budget and self.view_decisions_digest() == bound
        )

    async def stored_call(
        self, messages: list[Message], *, handed_sources: int | None = None
    ) -> bool:
        """Call the strategy on stored history, which nothing is sent from.

        With the record-merge bundle's ``defer_stored_chain``, a list over the budget is left
        over it and its chain goes to a worker started as this returns; see
        :meth:`compact_stored`.

        ``handed_sources`` is for a host that hands the next run the finished run's messages in
        another form: how many of the list's first messages it handed the turn. The worker is
        given the list up to there. Its answers are matched against the list the next run is
        handed, and one about the run's own messages would match nothing there (#3498).
        """
        run_start = _source_at(messages, handed_sources)
        self._stored_pass = True
        self._stored_chain_handed = False
        self.user_turns._run_start = run_start  # pyright: ignore[reportPrivateUsage]
        try:
            changed = await self(messages)
        finally:
            self._stored_pass = False
            self.user_turns._run_start = None  # pyright: ignore[reportPrivateUsage]
        if self._stored_chain_handed:
            self._stored_chain_handed = False
            if self._background is not None:
                await self._background.start_stored(until=run_start)
        with self._stage(PassStage.SUPERSEDED):
            await off_loop(self._log_superseded_record_reads, messages)
        return changed

    def _log_superseded_record_reads(self, messages: list[Message]) -> None:
        """Log, at INFO, how much of the standing records covers superseded reads (#3429)."""
        if self._superseded is None or not logger.isEnabledFor(logging.INFO):
            return
        try:
            found = superseded_record_reads(
                messages, self._superseded, self.tokenizer, self._record_order
            )
        except Exception as error:
            # A host's resource hook runs in here, and a measurement never fails a run's end.
            logger.warning(
                "Compaction could not measure superseded record reads (%s).", type(error).__name__
            )
            return
        if found is not None:
            logger.info(
                SUPERSEDED_RECORDS_LOG,
                found.records,
                found.standing,
                found.reads,
                found.covered,
                found.record_tokens,
                found.estimated_tokens,
            )

    def view_decisions_digest(self) -> str:
        """A digest of the decisions a persisted view written now is bound to, settings aside."""
        return json_digest(_view_decisions(self.session_state()))

    def take_saved_view(
        self, *, reason: ViewReleaseReason = ViewReleaseReason.TURN_ENDED
    ) -> dict[str, Any] | None:
        """Release the kept list and return its portable layout when it can be represented.

        ``reason`` says why the list is released. It is logged at DEBUG with what became of the
        layout, when a list was held.
        """
        carried, self._carried = self._carried, None
        self._saved_view = None
        if carried is None:
            return None
        decisions = self.session_state()
        if carried.decisions_before_storage is not None and _without_prompt_verdicts(
            carried.decisions_before_storage
        ) != _without_prompt_verdicts(decisions):
            log_view_release(reason, SavedLayoutOutcome.MOVED)
            return None
        saved = save_view(carried, _without_prompt_verdicts(decisions))
        log_view_release(
            reason,
            SavedLayoutOutcome.UNREPRESENTABLE if saved is None else SavedLayoutOutcome.RETURNED,
        )
        return saved

    @property
    def _budget(self) -> int:
        budget = self._request_budget.get()
        return self.max_input_tokens if budget is None else budget

    def sending_budget(self, options: Mapping[str, Any]) -> int:
        """Return the message ceiling after reserving this call's overhead and headroom."""
        available = int(self.max_input_tokens * (1.0 - self.estimate_margin))
        overhead = self._request_overhead.count(options)
        if overhead > available:
            raise CompactionBudgetExceeded(overhead, available)
        return available - overhead

    def records_drop_allowed(self) -> bool:
        """Whether this pass may drop records under ``drop_records_over_budget``; always, here.

        A host overrides it to choose the passes that may, such as the last of its own rounds
        over budget, without replacing a phase or changing :meth:`configuration_fingerprint`,
        as long as the state it reads is held in private attributes: a public one is a setting
        the fingerprint reads. A pass it declines sheds and then raises
        :class:`CompactionBudgetExceeded` as without the setting. Drops already decided are
        replayed whatever it returns.
        """
        return True

    @prompt_pass
    async def compact_before(self, messages: list[Message], *, options: Mapping[str, Any]) -> bool:
        """Compact outgoing messages, optionally starting a turn from a previously saved view.

        Every pass logs its summary line, a pass that fails or is cancelled included: one that
        stops before choosing what to start from is logged as undecided. The line ends with the
        seconds the pass took and each stage that took measurable time (:class:`PassStage`).
        """
        self._pass_mode = PASS_MODE_UNDECIDED
        self._pass_outcome = PASS_MODE_UNDECIDED
        self._carry_decline = None
        self._settled_note = ""
        self._list_edits: tuple[ListEdit, ...] = ()
        self._ready_applied = self._ready_only = False
        self._pass_continued = False
        self._pass_resumed_saved = False
        refetchable = self.refetchable_results_shortened
        self._host_groups = 0
        results, arguments = self.resource_results_shortened, self.resource_arguments_shortened
        held = self.resource_edits_held
        seconds = self._pass_seconds = PassSeconds()
        self._walk_counts = Counter()
        self._walk_misses = {}
        try:
            # Bound before a view is resumed, which reads the marks of what it hides.
            async with handed_form(messages) if self._host_strategies else nullcontext():
                with superseding(messages, self._supersede_key):
                    changed = await self._compact_before(messages, options=options)
            # The call this pass prepares is about to be sent: it is what warms the cache.
            self.last_call_at = time()
            return changed
        finally:
            self._pass_seconds = None
            self._log_merge_events(
                "Compaction pass",
                mode=self._pass_mode,
                refetchable=self.refetchable_results_shortened - refetchable,
                resource_edits=(
                    self.resource_results_shortened - results,
                    self.resource_arguments_shortened - arguments,
                    self.resource_edits_held - held,
                ),
                seconds=seconds,
            )

    async def _compact_before(self, messages: list[Message], *, options: Mapping[str, Any]) -> bool:
        saved_view, self._saved_view = self._saved_view, None
        run_sources, self._run_sources = self._run_sources, None
        try:
            budget = self.sending_budget(options)
        except CompactionBudgetExceeded as exc:
            if pending := pending_result_messages(messages):
                raise CompactionPendingResultBudgetExceeded(
                    exc.tokens, exc.budget, pending
                ) from exc
            raise
        with self._stage(PassStage.HANDED):
            handed = await off_loop(Handed.take, messages)
        handed.require_all_sources = self._require_all_sources or (
            saved_view is not None and self._saved_view_source == PASS_MODE_PERSISTED
        )
        carried, self._carried = self._carried, None
        with self._stage(PassStage.RESUME):
            resumed = (
                await off_loop(carried.resume, messages, handed) if carried is not None else None
            )
            if carried is None and saved_view is not None:
                resumed = await off_loop(
                    resume_saved_view,
                    saved_view,
                    _without_prompt_verdicts(self.session_state()),
                    messages,
                    handed,
                )
        if resumed is not None and resumed.restored:
            self._calls_resumed += 1
        mode = _pass_mode(
            carried=carried is not None,
            saved=saved_view is not None,
            resumed=resumed,
            saved_source=self._saved_view_source,
        )
        self._pass_mode = mode
        reason = (
            self._rebuild_reason
            or handed.rebuild_reason
            or ("history_mismatch" if carried is not None or saved_view is not None else "missing")
        )
        self._pass_outcome = "incremental" if resumed is not None else f"rebuild reason={reason}"
        if carried is not None and resumed is None and handed.declined is not None:
            self._carry_decline = handed.declined
            at = f" ({handed.declined_at})" if handed.declined_at else ""
            self._pass_outcome += f"; carried view declined: {handed.declined.value}{at}"
        self._rebuild_reason = None
        self._pass_continued = carried is not None and resumed is not None
        self._pass_resumed_saved = carried is None and resumed is not None
        self._settled = False
        token = self._request_budget.set(budget)
        steady = carried.settled_tools if resumed is not None and carried is not None else None
        declined = carried.settled_decline if carried is not None else SettledDecline.RESTORED
        settled: SettledTools | SettledDecline | None = None
        self._pass_handed = handed
        self.user_turns._run_start = (  # pyright: ignore[reportPrivateUsage]
            _source_at(handed.stood, run_sources)
            if carried is None or resumed is None or run_sources is None
            else _source_at(*carried.sources_in(handed, run_sources))
        )
        ineligible = self._settled_ineligible() if messages and resumed is not None else None
        if ineligible is not None:
            self._settled_note = f"; settled rounds not reused: {ineligible}"
        continued = bool(messages) and resumed is not None and ineligible is None
        try:
            if continued:
                edits = carried.settled_edits if carried is not None else ()
                changed, settled = await self._continued(messages, steady, declined, edits)
            else:
                changed = await self(messages)
                settled = SettledDecline.REBUILT if resumed is None else ineligible
        except CompactionBudgetExceeded:
            # The closing budget check refuses a list every phase has already worked on.
            if self._settled:
                refused, self._refused = self._refused, None
                if continued and refused is not None:
                    settled = await self._settle(messages, *refused)
                kept = await self._carry(handed, messages, previous=carried, resumed=resumed)
                self._carried = kept
                if settled is not None:
                    self._leave_settled(kept, settled, messages)
                # The host may still send the list the closing check refused.
                self.last_call_at = time()
            elif resumed is not None:
                log_view_release(ViewReleaseReason.OVER_BUDGET_UNSETTLED)
            raise
        except BaseException:
            if resumed is not None:
                log_view_release(ViewReleaseReason.PASS_FAILED)
            raise
        finally:
            self._pass_handed = None
            self.user_turns._run_start = None  # pyright: ignore[reportPrivateUsage]
            self._request_budget.reset(token)
        if changed or resumed is not None:
            carried = await self._carry(handed, messages, previous=carried, resumed=resumed)
            self._carried = carried
            self._leave_settled(carried, settled, messages)
        return changed or (resumed is not None and resumed.changed)

    def _leave_settled(
        self,
        carried: CarriedView,
        settled: SettledTools | SettledDecline | None,
        messages: list[Message],
    ) -> None:
        if not isinstance(settled, SettledTools):
            if settled is not None:
                carried.settled_decline = settled
            if settled is SettledDecline.CHANGED:
                carried.settled_edits = self._list_edits
            elif settled in ROUND_SHAPES:
                carried.settled_edits = _refused_round(_LAST_ROUND, messages[-2:])
        elif len(carried.view) == len(messages):
            carried.settled_tools = settled
        else:
            carried.settled_decline = SettledDecline.VIEW_LENGTH

    async def _carry(
        self,
        handed: Handed,
        messages: list[Message],
        *,
        previous: CarriedView | None,
        resumed: Resumed | None,
    ) -> CarriedView:
        """Capture the list this pass left; a failed capture loses the view the pass continued."""
        try:
            with self._stage(PassStage.CARRY):
                # A list handed back as the pass left it cannot describe the stored sources.
                continuing = previous if resumed is not None and not resumed.restored else None
                view = await off_loop(CarriedView, handed, messages, continuing=continuing)
                if resumed is not None and previous is not None:
                    view.earlier_layout = previous.earlier_layout
                return view
        except BaseException:
            if resumed is not None:
                log_view_release(ViewReleaseReason.CAPTURE_FAILED)
            raise

    def _settled_ineligible(self) -> SettledDecline | None:
        """Why no carried pass of this strategy can reuse settled rounds, if it cannot."""
        if not self._stock_phases():
            return SettledDecline.OVERRIDDEN_PHASE
        if self.tool_results.rewrite_result_text is not None:
            return SettledDecline.RESULT_REWRITE
        if (
            self.tool_results.tokenizer is not self.tokenizer
            or structural_counter(self.tokenizer) is not None
        ):
            return SettledDecline.TOKENIZER
        return None

    def _stock_phases(self) -> bool:
        return (
            _inherits_phases(self, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy)
            and _inherits_phases(
                self.tool_results, ToolResultAnchoredSummarizationCompactionStrategy
            )
            and _inherits_phases(self.user_turns, UserTurnAnchoredSummarizationCompactionStrategy)
            and _inherits_phases(self.tool_results.fallback, AnchoredCompactionStrategy)
        )

    def _round_policy(self) -> tuple[Any, ...]:
        tool = self.tool_results
        user = self.user_turns
        # The journal and shed sets only grow between restores. Restoring different state
        # releases the entire carried view.
        return (
            len(self._record_order),
            self._kept_records.copy(),
            len(self._reshaped),
            len(self._shed_ids),
            len(self._shed_groups),
            len(self._written_records),
            tool.decision_state(),
            user.session_state(),
            self.tokenizer,
            tool.coverage_share,
            tool.keep_head_groups,
            tool.record_target_tokens,
            user.keep_head_user_turns,
            user.keep_tail_user_turns,
            user.summary_mode,
        )

    async def _continued(
        self,
        messages: list[Message],
        steady: SettledTools | None,
        declined: SettledDecline,
        edits: tuple[str, ...] = (),
    ) -> tuple[bool, SettledTools | SettledDecline | None]:
        """Reuse a settled prefix across independent tool rounds and assistant/user exchanges.

        ``declined`` is why the pass before left no settled prefix, and ``edits`` the parts of
        that pass that changed the list. Returns whether the pass changed the list, and the
        settled prefix it leaves or why it leaves none.
        """
        tokens: int | SettledDecline = declined
        if steady is not None:
            with self._stage(PassStage.PREPARE):
                tokens = await off_loop(
                    steady.measure,
                    messages,
                    self._round_policy(),
                    tokenizer=self.tokenizer,
                    budget=self._budget,
                    trigger=int(self._budget * self.tool_results.trigger_fraction),
                    shed_ids=self._shed_ids,
                    shed_groups=self._shed_groups,
                    host_exclusions=bool(self._host_decisions.excluded),
                )
        if isinstance(tokens, SettledDecline):
            named: tuple[str, ...] = ()
            if steady is not None and tokens is SettledDecline.POLICY:
                named = tuple(
                    name
                    for name, before, now in zip(
                        _ROUND_POLICY_NAMES, steady.policy, self._round_policy(), strict=True
                    )
                    if before != now
                )
            elif steady is not None and tokens in ROUND_SHAPES:
                named = (_ADDED_ROUND, *(f"property {key}" for key in steady.refused_properties))
            elif tokens is SettledDecline.CHANGED or tokens in ROUND_SHAPES:
                named = edits
            moved = f" ({', '.join(named)})" if named else ""
            steady = None
            self._settled_note = f"; settled rounds not reused: {tokens}{moved}"
        else:
            over = _OVER_BUDGET_NOTE if tokens > self._budget else ""
            self._settled_note = f"; settled rounds reused{over}"
        changed, sources, entry_tokens = await self._compact_annotated(
            messages, steady=steady, tokens=0 if isinstance(tokens, SettledDecline) else tokens
        )
        if changed:
            notices_only = self._list_edits == (ListEdit.REFETCHABLE,)
            if tokens is not SettledDecline.OVER_BUDGET or not notices_only:
                return True, SettledDecline.CHANGED
            # Every phase after the notices saw the remeasured list. Positional shed keys
            # still describe the original results, so capture them again with the notices.
            with self._stage(PassStage.CARRY):
                sources = await off_loop(positional_shed_sources, messages)
        return changed, await self._settle(messages, steady, sources, entry_tokens)

    async def _settle(
        self,
        messages: list[Message],
        steady: SettledTools | None,
        sources: list[tuple[str, list[Message]]],
        tokens: int,
    ) -> SettledTools | SettledDecline:
        """Capture a fully processed prefix or extend one that stayed unchanged."""
        if steady is None:
            with self._stage(PassStage.CARRY):
                return await off_loop(self._settled_tools, messages, sources, tokens)
        steady.extend(messages, tokens, self._round_policy(), over_budget=tokens > self._budget)
        return steady

    def _settled_tools(
        self, messages: list[Message], sources: list[tuple[str, list[Message]]], tokens: int
    ) -> SettledTools | SettledDecline:
        if included_token_count(messages) != tokens:
            return SettledDecline.COUNT_DRIFT
        return SettledTools.capture(
            messages,
            tokens=tokens,
            policy=self._round_policy(),
            responses=_responses(messages),
            triggered=tokens > int(self._budget * self.tool_results.trigger_fraction),
            over_budget=tokens > self._budget,
            head=self.tool_results.keep_head_groups,
            shed_sources=sources,
        )

    async def measure_value_free_records(
        self,
        messages: list[Message],
        *,
        judge: ValueFreeJudge | None = None,
        identity: RecordRoleIdentity | None = None,
        max_requests: int = 16,
        max_text_bytes: int = 32_768,
        min_probability: float = 0.8,
        timeout_seconds: float = 5.0,
        options: Mapping[str, Any] | None = None,
    ) -> ValueFreeReport:
        """Run an ordinary pass and disclose covered prose results and records to the judge.

        Supply an identity with the judge. Without a judge no evidence is collected.
        Judgments follow the edits. They never authorize or undo a removal.
        """
        if judge is not None and identity is None:
            raise ValueError("supply the expected identity with the value-free judge")
        measurement = ValueFreePass(
            self.tool_results, max_requests, max_text_bytes, min_probability, timeout_seconds
        )
        with measurement.capture() if judge is not None else nullcontext():
            changed = (
                await self(messages)
                if options is None
                else await self.compact_before(messages, options=options)
            )
        if judge is None or identity is None:
            return ValueFreeReport(changed, identity, (), 0, 0)
        return await measurement.finish(changed, judge, identity)

    async def measure_record_roles(
        self,
        messages: list[Message],
        *,
        task: str,
        judge: RecordRoleJudge,
        task_role: str | None = None,
        max_requests: int = 1,
        batch_size: int = 16,
        max_text_bytes: int = 32_768,
        policy: RecordRolePolicy | None = None,
        identity: RecordRoleIdentity | None = None,
        use_final_user_witness: bool = False,
        options: Mapping[str, Any] | None = None,
    ) -> RecordRoleReport:
        """Run one real compaction pass, then measure its record decisions in bounded batches.

        Supply the task and optional field label from the host. Passing sending options runs
        the normal before-send path. An opt-in final user field can corroborate an omission
        locally if it survives projection. An explicit model/configuration identity enables
        bounded session reuse of observational verdicts; judgments never authorize edits.
        """
        measurement = RecordRolePass(
            task,
            task_role,
            max_requests,
            batch_size,
            max_text_bytes,
            policy=policy,
            identity=identity,
            cache=self._role_verdicts,
            closing_user=messages[-1]
            if use_final_user_witness and task_role and messages
            else None,
        )
        changed = await self._measure_record_pass(messages, measurement, options)
        return await measurement.finish(changed, judge, messages=messages)

    async def measure_split_record_roles(
        self,
        messages: list[Message],
        *,
        task: str,
        deployment: str,
        send: DecisionTransport,
        task_role: str | None = None,
        max_requests: int = 3,
        max_text_bytes: int = 32_768,
        timeout_seconds: float = 5.0,
        use_final_user_witness: bool = True,
        options: Mapping[str, Any] | None = None,
    ) -> RecordRoleReport:
        """Measure field and prose vetoes after compaction with singleton Decision-1.1 requests.

        The budget counts physical sends. A refusal in the report is observational.
        """
        measurement = RecordRolePass(
            task,
            task_role,
            max_requests,
            1,
            max_text_bytes,
            policy=split_role_policy(timeout_seconds),
            cache=self._role_verdicts,
            preserve_cached_verdicts=True,
            closing_user=messages[-1]
            if use_final_user_witness and task_role and messages
            else None,
        )
        scorer = SplitRoleScorer(measurement, deployment, send)
        changed = await self._measure_record_pass(messages, measurement, options)
        return await measurement.finish_with(changed, scorer.score, messages)

    async def _measure_record_pass(
        self,
        messages: list[Message],
        measurement: RecordRolePass,
        options: Mapping[str, Any] | None,
    ) -> bool:
        # Tasks started during compaction may outlive the measured pass.
        token = self._role_measurement.set(ref(measurement))
        try:
            return (
                await self(messages)
                if options is None
                else await self.compact_before(messages, options=options)
            )
        finally:
            self._role_measurement.reset(token)

    @prompt_pass
    async def __call__(self, messages: list[Message]) -> bool:
        """Run the record phase, then the user phase on what it left, then the chain if still over.

        The record phase is judged against the size the pass began with, at the record half's
        trigger. The user phase is judged against the size the record phase left, at the shared
        line, so it acts only when tool compaction was not enough -- and not at all while a record
        is due and still has time to arrive, because the record half compacts in two steps and a
        pass that only asked for one has not yet shown what tool compaction can do: see
        :meth:`_holds_for_record`. What either does once it has decided to act -- the band's
        share of the prompt, and so on -- is read off the conversation as it now stands. The
        chain then puts back what it decided on earlier passes, starts if the prompt is still
        over the input budget, and reads the live size against its target before each step.

        Args:
            messages: The conversation, mutated in place.

        Returns:
            True if anything changed the outgoing messages. A successful return fits the budget;
            an irreducible overflow raises CompactionBudgetExceeded.
        """
        stored = None
        if self._carried is not None:
            if (
                self._pass_handed is not None
                and self._carried.settled_tools is not None
                and self._stock_phases()
            ):
                stored = copy(self._carried)
            if self._carried.settled_tools is not None:
                self._carried.settled_decline = SettledDecline.STORED_PASS
            self._carried.settled_tools = None
            # A separate stored-history pass can advance the decisions after the last model call.
            if self._carried.decisions_before_storage is None:
                self._carried.decisions_before_storage = self.session_state()
        if not messages:
            self._merge_coverage.current = self._merge_coverage.start
            self._merge_coverage.answers = []
            return False
        async with handed_form(messages) if self._host_strategies else nullcontext():
            with superseding(messages, self._supersede_key):
                if stored is None:
                    changed, _, _ = await self._compact_annotated(messages)
                else:
                    changed, _, _ = await self._compact_annotated(messages, stored=stored)
        return changed

    @property
    def requires_client_managed_history(self) -> bool:
        """Whether a host strategy requires local ownership of the conversation."""
        return any(
            getattr(stage, "requires_client_managed_history", False) is True
            for stage in self._host_strategies.values()
        )

    @property
    def supersede_key(self) -> SupersedeKey | None:
        """The ``supersede_key`` this strategy was built with."""
        return self._supersede_key

    def _prepare_pass(self, messages: list[Message]) -> bool:
        changed = normalize_compaction_artifacts(messages)
        self._annotate_messages(messages)
        return replay_exclusions(messages, self._host_decisions, self._pass_handed) or changed

    async def _compact_annotated(
        self,
        messages: list[Message],
        *,
        steady: SettledTools | None = None,
        tokens: int = 0,
        stored: CarriedView | None = None,
    ) -> _PassResult:
        with self._stage(PassStage.PREPARE):
            normalized = steady is None and await off_loop(self._prepare_pass, messages)
        with self._stage(PassStage.REPLAY):
            refusals = await off_loop(self.user_turns.invalid_replay_summaries, messages)
            records = None
            if stored is not None and not normalized and not refusals:
                records = await off_loop(self._stored_records, messages, stored)
        originals = None
        if self._host_strategies:
            originals = await off_loop(host_source_keys, messages, self._pass_handed)
        source_token = pass_host_sources.set(originals)
        coverage = CoverageSources(self._pass_handed, self._coverage_origins)
        coverage_token = pass_coverage.set(coverage)
        try:
            with self.user_turns.replay_scope(messages, refusals=frozenset(refusals)):
                if records is None:
                    changed, sources, entry_tokens = await self._compact(
                        messages, steady=steady, tokens=tokens
                    )
                else:
                    changed, sources, entry_tokens = await self._compact(messages, stored=records)
                if coverage.edits:
                    await off_loop(coverage.remember, messages)
        except CompactionBudgetExceeded:
            # A refusal leaves the accepted edits on the list a caller can reuse.
            if coverage.edits:
                await off_loop(coverage.remember, messages)
            if normalized:
                self._refused = None
            raise
        finally:
            pass_host_sources.reset(source_token)
            pass_coverage.reset(coverage_token)
            coverage.release()
        if normalized:
            self._list_edits = (ListEdit.PREPARE, *self._list_edits)
        return changed or normalized, sources, entry_tokens

    async def _compact(
        self,
        messages: list[Message],
        *,
        steady: SettledTools | None = None,
        tokens: int = 0,
        stored: StoredRecords | None = None,
    ) -> _PassResult:
        """Apply all phases within the caller's replay-refusal scope."""
        self._refused = None
        self._entry_walk = None
        decisions_kept = self._decisions_kept
        entered_drops = self._records_dropped
        written: _ReplayedRecords = []
        if stored is not None or steady is not None:
            self._marks_due, self._marks_standing = [], set()
        if stored is not None:
            replayed = True
            shed_sources = await off_loop(positional_shed_sources, messages)
            entry_tokens = included_token_count(messages)
        elif steady is None:
            with self._stage(PassStage.REPLAY):
                replayed, shed_sources, entry_tokens, written = await off_loop(
                    self._enter_pass, messages
                )
        else:
            replayed, entry_tokens = False, tokens
            with self._stage(PassStage.RECORDS):
                shed_sources = await off_loop(steady.shed_sources, messages)
        # Replay can journal a different batch of already accepted reshapes.
        entered_marks = self._edit_marks()
        trigger_tokens = int(self._budget * self.tool_results.trigger_fraction)
        refetched = refetch_replayed = False
        refetch_due = bool(
            self._refetch_notices and (entry_tokens > trigger_tokens or self._refetchable_edits)
        )
        ordinary = (
            host_budget_limit(self._budget)
            if self._host_strategies or self._superseded or refetch_due
            else None
        )
        self._band_notice_savings = 0
        if refetch_due:
            with self._stage(PassStage.RECORDS):
                refetched, refetch_replayed, entry_tokens = await off_loop(
                    self._apply_refetchable, messages, entry_tokens, trigger_tokens, ordinary
                )
            if refetched:
                steady = None
        over_budget = (
            host_over_budget(messages, entry_tokens, self._budget, ordinary)
            if self._superseded is not None
            else entry_tokens > self._budget
        )
        across_reasoning = over_budget and self.overflow_policy == "shed"
        superseded = False
        if steady is None or self._superseded is not None:
            with self._stage(PassStage.SUPERSEDED):
                superseded, entry_tokens = await off_loop(
                    self._supersede, messages, entry_tokens, trigger_tokens, across_reasoning
                )
            if superseded:
                # A new change can retire a read anywhere in the measured prefix.
                steady = None
        if written and collecting_inputs():
            # The writer saw the results after refetch and resource edits.
            await off_loop(self._bind_replayed_records, messages, written)
        if self._marks_due:
            with self._stage(PassStage.RECORDS):
                await off_loop(self._check_replayed_marks, messages)
        host_changed = False
        if self._host_strategies:
            with (
                self._stage(PassStage.HOST),
                _yielding_when(
                    over_budget=host_over_budget(messages, entry_tokens, self._budget, ordinary),
                    policy=self.overflow_policy,
                ),
            ):
                decisions, groups = await host_exclusions(
                    messages,
                    self._host_strategies,
                    self._host_decisions,
                    pass_host_sources.get() or {},
                )
                host_changed = decisions != self._host_decisions or groups > 0
                self._host_decisions = decisions
                self._host_groups += groups
                if groups or decisions.excluded:
                    prompt_changed = await self.tool_results._apply_host_targets(messages)  # pyright: ignore[reportPrivateUsage]
                    if groups or prompt_changed:
                        steady = None
                        entry_tokens = included_token_count(messages)
        if steady is None:
            with self._stage(PassStage.RECORDS):
                changed = await self.tool_results.compact_against(
                    messages,
                    prompt_tokens=entry_tokens,
                    trigger_tokens=trigger_tokens,
                    fallback_after_record=False,
                    fallback_without_record=False,
                    ceiling=self._request_budget.get(),
                )
        else:
            with self._stage(PassStage.RECORDS):
                with settled_recall_counts(messages, steady, entry_tokens):
                    await self.tool_results._resume_record_scan(  # pyright: ignore[reportPrivateUsage]
                        messages,
                        steady=steady,
                        budget=self._budget,
                    )
            changed = False
        compacted = False
        with self._stage(PassStage.USER_TURNS):
            replay, prompt_tokens, holding = await off_loop(
                self._after_record_phase,
                messages,
                changed=changed,
                entry_tokens=entry_tokens,
                steady=steady,
            )
            if (not replay.changed or replay.new_turns) and not holding:
                compacted = await self.user_turns.compact_against(
                    messages,
                    prompt_tokens=prompt_tokens,
                    trigger_tokens=int(self._budget * self.user_trigger_fraction),
                )
        # A settled prefix holds every earlier decision, over the budget as within it.
        decided = steady is not None and not (replay.changed or compacted)
        known_fit = decided and entry_tokens <= self._budget
        if stored is not None and not (
            changed or replay.changed or compacted or superseded or refetched
        ):
            with self._stage(PassStage.REPLAY):
                known_fit = await off_loop(self._finish_stored_records, messages, stored)
        # A walk of the record edits is a fixpoint: on the list and the journal the entry's
        # walk left, with no phase having edited either, the chain's walk would find nothing.
        walked = self._entry_walk_stands() and not (
            refetched or superseded or host_changed or changed or replay.changed or compacted
        )
        with self._stage(PassStage.CHAIN):
            chained = await self._last_resort(
                messages,
                replayed_user_fold=replay.chain_fold,
                known_fit=known_fit,
                decided=decided,
                walked=walked,
            )
        if replayed and self._decisions_kept == decisions_kept:
            self._decisions_kept += 1
        later_edits = host_changed or changed or replay.changed or compacted or chained
        self._settled = True
        self._pass_edited = replayed or refetched or superseded or later_edits
        try:
            with self._stage(PassStage.BUDGET):
                fitted = (
                    False
                    if known_fit and not chained
                    else await off_loop(
                        self._fit_resource_notices,
                        messages,
                        later_edits=later_edits,
                        across_reasoning=across_reasoning,
                        enforce=not (self._stored_pass and self._stored_chain_handed),
                    )
                )
                # Only on a pass that decided a new edit, so its return costs the provider's
                # cache no miss of its own and a rebuild that replays the edit returns nothing.
                # Never on one that dropped: a smaller record dropped first would come back.
                if (
                    self._dropped_records
                    and not self._stored_pass
                    and self._records_dropped == entered_drops
                    and self._edit_marks() != entered_marks
                ):
                    fitted = (
                        await off_loop(
                            self._restore_dropped, messages, trigger_tokens, across_reasoning
                        )
                        or fitted
                    )
        except CompactionBudgetExceeded:
            if self._pass_handed is not None and stored is None and not self._pass_edited:
                self._refused = (steady, shed_sources, entry_tokens)
            raise
        finally:
            self._shed_groups.update(
                key
                for key, members in shed_sources
                if all(
                    _is_excluded(message)
                    and message.additional_properties.get(EXCLUDE_REASON_KEY) == EXCLUDE_REASON
                    for message in members
                )
            )
            # In the finally: a pass still over budget raises here, and that list is the one the
            # next request carries, so the worker must start from it all the same.
            if self._background is not None:
                self._background.remember(messages, self._budget)
        made = {
            ListEdit.REPLAY: replayed or refetch_replayed,
            ListEdit.REFETCHABLE: refetched,
            ListEdit.SUPERSEDED: superseded,
            ListEdit.HOST: host_changed,
            ListEdit.RECORDS: changed,
            ListEdit.USER_SUMMARIES: replay.changed,
            ListEdit.USER_TURNS: compacted,
            ListEdit.BACKGROUND: self._ready_applied,
            ListEdit.CHAIN: chained and not self._ready_only,
            ListEdit.BUDGET: fitted,
        }
        self._list_edits = tuple(edit for edit in ListEdit if made.get(edit))
        return (
            replayed or refetched or superseded or later_edits or fitted,
            shed_sources,
            entry_tokens,
        )

    def _enter_pass(self, messages: list[Message]) -> tuple[*_PassResult, _ReplayedRecords]:
        """Put back earlier passes' decisions and measure the entry, off the loop.

        Returns whether anything was put back, the shed groups this pass may lose, and the
        prompt's size as the pass began and the records awaiting verification.
        """
        replayed_inputs = False

        def restore_inputs() -> bool:
            nonlocal replayed_inputs
            replayed_inputs, _ = self._replay_result_edits(messages, plan_new=False)
            if replayed_inputs:
                self._remeasured(messages)
            return replayed_inputs

        # A writer's marks and input labels need the edited form. Once covered, a group
        # is no longer visible to either edit planner.
        written = self._replay_written_records(messages, restore_inputs=restore_inputs)
        if written and not replayed_inputs and self.tool_results.has_coverage_exclusions:
            restore_inputs()
        sources = active_coverage()
        replayed = (
            bool(written) or replayed_inputs or (sources is not None and sources.citations_changed)
        )

        def verify_before_trim() -> None:
            if written:
                self._bind_replayed_records(messages, written, before_trim=True)

        def restore_coverage() -> bool:
            verify = verify_before_trim if collecting_inputs() else None
            changed = self.tool_results.replay_coverage(messages, before_trim=verify)
            while sources is not None and sources.retry_after_trim:
                sources.retry_after_trim = False
                written.extend(self._replay_written_records(messages, after_trim=True))
                self.tool_results.replay_coverage(messages, before_trim=verify)
            return changed

        replayed = restore_coverage() or replayed
        # Those dropped before any edit; a walk drops the rest where each edit found them.
        dropped = self._keep_dropped(messages, before_edit=0, returned=False)
        # A saved coverage prefix can include a merge carrying the translated marks.
        migrated = (
            sources is not None
            and bool(sources.legacy_cites)
            and self.tool_results.has_coverage_exclusions
        )
        edited, settled = (
            self._walk_record_edits(messages)
            if migrated or _last_reasoning_index(messages) >= 0
            else (False, False)
        )
        shed = self._keep_shedding(messages)
        replayed = replayed or edited or shed or dropped
        # Before the record phase counts records, so a stand-in and the pair it replaced are
        # never both counted. A walk of every edit that changed nothing, on a list nothing
        # has changed since, has already found no reshape to put back.
        reshaped = self._reshape_records(messages, replay=True, walked=settled and not shed)
        # A later batch can have been judged with earlier stand-ins already in place.
        if reshaped or edited or dropped:
            replayed = restore_coverage() or replayed
        if settled and not (shed or reshaped):
            self._entry_walk = self._journal_sizes()
        replayed = reshaped or replayed
        return replayed, positional_shed_sources(messages), included_token_count(messages), written

    def _entry_walk_stands(self) -> bool:
        """Whether the entry's walk found nothing to put back on the journal as it is now."""
        return self._entry_walk == self._journal_sizes()

    def _journal_sizes(self) -> tuple[object, ...]:
        """What a record-edit walk reads of the decisions, cheaply enough to compare in a pass.

        The journal and the shed sets only grow between restores, so their sizes tell them
        apart; the kept and dropped records are told apart by their keys.
        """
        return (
            len(self._record_order),
            len(self._reshaped),
            len(self._shed_ids),
            len(self._shed_groups),
            len(self._written_records),
            frozenset(self._kept_records),
            frozenset(self._dropped_records.items()),
        )

    def _before_edit(self) -> Callable[[Message], None] | None:
        sources = active_coverage()
        if sources is not None:
            return sources.editing
        return None if self._pass_handed is None else self._pass_handed.editing

    def _replay_result_edits(
        self, messages: list[Message], *, plan_new: bool
    ) -> tuple[bool, list[NoticeEdit]]:
        """Restore accepted edits in order, optionally planning fresh notices in the band."""
        before_edit = self._before_edit()
        stage = self._superseded
        changed = False
        if stage is not None and stage.has_accepted_edits:
            changed = stage.apply(messages, before_edit=before_edit, replay_only=True)
        fresh: list[NoticeEdit] = []
        if plan_new or self._refetchable_edits:
            band = (
                self.tool_results.unrecorded_groups(messages, refetchable=True) if plan_new else []
            )
            replay, fresh = notice_plan(
                messages,
                self._refetch_notices,
                band,
                self._refetchable_edits,
                notice_of=self._refetch_notice_of,
            )
            edits = sum(edit.apply(before_edit) for edit in replay)
            self._refetchable_results += edits
            changed = changed or bool(edits)
        if self._pass_handed is not None:
            self._pass_handed.edited()
        return changed, fresh

    def _apply_refetchable(
        self,
        messages: list[Message],
        entry_tokens: int,
        trigger_tokens: int,
        ordinary: HostBudget = None,
    ) -> tuple[bool, bool, int]:
        """Return whether the list changed, whether any edit was replayed, and the new size."""
        # Measure the prompt as last sent before deciding to edit across retained reasoning.
        replayed, fresh = self._replay_result_edits(messages, plan_new=True)
        if replayed:
            entry_tokens = self._remeasured(messages)
        new = 0
        if fresh and entry_tokens > trigger_tokens:
            before_edit = self._before_edit()
            yielding = self.overflow_policy == "shed" and host_over_budget(
                messages, entry_tokens, self._budget, ordinary
            )
            barrier = -1 if yielding else _last_reasoning_index(messages)
            for edit in fresh:
                if edit.start > barrier and edit.shrinks(self.tokenizer):
                    written = edit.apply(before_edit)
                    if written:
                        self._refetchable_edits.add(edit.key)
                        new += written
            if new:
                self._refetchable_results += new
                if self._pass_handed is not None:
                    self._pass_handed.edited()
                noticed = self._remeasured(messages)
                # They can bring the prompt under the budget before the last resorts run, and the
                # drop to a lower mark must still follow such a crossing.
                self._band_notice_savings = entry_tokens - noticed
                entry_tokens = noticed
        return bool(new) or replayed, replayed, entry_tokens

    def _supersede(
        self, messages: list[Message], entry_tokens: int, trigger_tokens: int, yielding: bool
    ) -> tuple[bool, int]:
        """Run the superseded-resource stage once over the trigger, and from then on.

        Returns whether it changed anything and the prompt's size the record phase decides on.
        """
        stage = self._superseded
        if stage is None or not (self._resources_latched or entry_tokens > trigger_tokens):
            return False, entry_tokens
        self._resources_latched = True
        # Its edits follow the handing, and are told from a host's by the list as handed.
        handed = self._pass_handed
        before_edit = self._before_edit()
        # Over budget the prompt must shrink whatever the cache holds.
        hold = entry_tokens <= self._budget
        replayed = False
        if not hold and stage.max_reread_ratio is not None:
            # Stored originals can be over by no more than the edits already accepted, and
            # then the prompt as last sent fits and the limit still applies.
            replayed = stage.apply(
                messages, across_reasoning=yielding, before_edit=before_edit, replay_only=True
            )
            hold = replayed and self._remeasured(messages) <= self._budget
        edited = stage.apply(
            messages, across_reasoning=yielding, before_edit=before_edit, hold_for_cache=hold
        )
        if handed is not None:
            handed.edited()
        if not (edited or replayed):
            return False, entry_tokens
        return True, self._remeasured(messages)

    def _check_replayed_marks(self, messages: list[Message]) -> None:
        """Take back each mark a record put back this pass carries for another occurrence.

        After the pass has put its result edits back, so a marked group reads as it did when
        its record was accepted. A merge replayed since carries the same marks, so every
        record is read but those the list held before the pass put any back: their marks are
        their own, whatever occurrence a record put back names under the same key.
        """
        due, self._marks_due = self._marks_due, []
        standing, self._marks_standing = self._marks_standing, set()
        stale = _marks_for_one_occurrence(due) - {
            key for record in due for key in record.marks_on(messages)
        }
        if not stale:
            return
        for message in messages:
            cites = message.additional_properties.get(RECORD_CITES_KEY)
            if not cites or message.message_id in standing:
                continue
            if (kept := [key for key in cites if key not in stale]) != list(cites):
                if kept:
                    message.additional_properties[RECORD_CITES_KEY] = kept
                else:
                    del message.additional_properties[RECORD_CITES_KEY]

    def _remeasured(self, messages: list[Message]) -> int:
        annotate_message_groups(messages)
        annotate_token_counts(messages, tokenizer=self.tokenizer, force_retokenize=True)
        return included_token_count(messages)

    def _after_record_phase(
        self,
        messages: list[Message],
        *,
        changed: bool,
        entry_tokens: int,
        steady: SettledTools | None = None,
    ) -> tuple[Any, int, bool]:
        """Re-measure what the record phase left and decide whether the user half holds."""
        if changed:
            # Record compaction can rewrite results whose token counts are already cached.
            annotate_message_groups(messages)
            annotate_token_counts(messages, tokenizer=self.tokenizer, force_retokenize=True)
            self._removed_by_record += max(entry_tokens - included_token_count(messages), 0)
        replay = self.user_turns.replay_summaries(messages)
        if steady is not None and not replay.changed:
            with settled_recall_counts(messages, steady, entry_tokens):
                holding = self._holds_for_record(
                    messages,
                    entry_tokens=entry_tokens,
                    prompt_tokens=entry_tokens,
                    clock=steady.responses + steady.added_responses(messages),
                )
            return replay, entry_tokens, holding
        prompt_tokens = included_token_count(messages)
        holding = (not replay.changed or replay.new_turns) and self._holds_for_record(
            messages, entry_tokens=entry_tokens, prompt_tokens=prompt_tokens
        )
        return replay, prompt_tokens, holding

    def _fit_resource_notices(
        self,
        messages: list[Message],
        *,
        later_edits: bool,
        across_reasoning: bool,
        enforce: bool = True,
    ) -> bool:
        stage = self._superseded
        if stage is None or not self._resources_latched or not stage.has_repeated_result_decisions:
            return self._enforce_budget(messages, enforce=enforce)
        handed = self._pass_handed
        changed = False
        while True:
            if later_edits:
                repaired = stage.repair_repeated_results(
                    messages,
                    across_reasoning=across_reasoning,
                    before_edit=self._before_edit(),
                )
                if handed is not None and repaired:
                    handed.edited()
                changed = changed or repaired
                self._pass_edited = self._pass_edited or repaired
            # Shedding can remove a notice's target. A repaired notice must still fit.
            if not self._enforce_budget(messages, enforce=enforce):
                return changed
            changed = later_edits = True

    def _enforce_budget(self, messages: list[Message], *, enforce: bool = True) -> bool:
        """Fit an oversized prompt by its last resorts, in order, or refuse it.

        Refetch notices wherever a group qualifies, then the shed of unrecorded groups, then,
        when the host opts in, the oldest records, each only while the prompt is still over. A
        prompt that would be over without the record-band notices this pass wrote, or that is
        over here, has its records dropped on down to :meth:`_over_budget_mark`, even once those
        notices, these or the shed have brought it under the budget itself.

        Without ``enforce`` the list is left at its size: a stored pass that handed its chain
        to a worker sends nothing, and the next pass that sends enforces the budget.
        """
        changed = coalesce_shed_notes(messages)
        if not enforce:
            return changed
        started_over = self._over_before_notices(messages)
        # A notice keeps the call to repeat, where the shed below loses the whole group.
        if self._refetch_notices and self._over(messages):
            changed = self._refetch_over_budget(messages) or changed
        if self._over(messages) and self.overflow_policy == "shed":
            included = [message for message in messages if not _is_excluded(message)]
            start = _ChainStart.take(messages)

            def shed_rounds() -> bool:
                ceiling, any_shed = self._budget, False
                for _ in range(_MAX_FALLBACK_ROUNDS):
                    shed = self.tool_results.fallback.shed_to(messages, ceiling=ceiling)
                    any_shed = shed or any_shed
                    behind = start.tokens_behind_first_edit(messages)
                    reserve = ceil(self.chain_gain_fraction * min(behind or 0, self._budget))
                    target = self._budget - reserve
                    if not shed or target >= ceiling:
                        break
                    ceiling = target
                return any_shed

            background = self._background
            # The worker registers no batch between the read of what is awaited and the report
            # of what was shed.
            with nullcontext() if background is None else background.shedding():
                awaited = frozenset[str]() if background is None else background.awaited_writes()
                with _release_shed_holds(messages):
                    # A record is on its way for these groups; shed them only if nothing else
                    # fits.
                    with _sparing_awaited_writes(messages, awaited) as spared:
                        changed = shed_rounds() or changed
                    if spared and self._over(messages):
                        changed = shed_rounds() or changed
                lost = [message for message in included if _is_excluded(message)]
                if lost and background is not None:
                    gone = {id(message) for message in lost}
                    background.shed(
                        frozenset(
                            key
                            for key, group in unique_tool_groups(messages).items()
                            if any(
                                id(message) in gone
                                for message in messages[
                                    group["start_index"] : group["end_index"] + 1
                                ]
                            )
                        )
                    )
            if spared:
                taken = sum(all(_is_excluded(message) for message in group) for group in spared)
                # One event a group, so the pass line's counts are groups.
                for _ in range(taken):
                    self._merge_event("write_shed")
                for _ in range(len(spared) - taken):
                    self._merge_event("write_spared")
            self._shed_ids.update(
                message.message_id
                for message in lost
                if message.message_id and durable_message_id(message.message_id)
            )
            if lost:
                logger.warning(
                    "Compaction shed unrecorded history to fit max_input_tokens=%s; "
                    "lost message IDs: %s",
                    self._budget,
                    [message.message_id for message in lost],
                )
        if self._may_drop_records(messages, started_over=started_over):
            changed = self._drop_oldest_records(messages) or changed
        if self._over(messages):
            self._pass_edited = self._pass_edited or changed
            if pending := pending_result_messages(messages):
                raise CompactionPendingResultBudgetExceeded(
                    included_token_count(messages), self._budget, pending
                )
            raise CompactionBudgetExceeded(included_token_count(messages), self._budget)
        return changed

    def _over_before_notices(self, messages: list[Message]) -> bool:
        """Whether the prompt is over, or was but for this pass's record-band notices."""
        return (
            self._over(messages)
            or included_token_count(messages) + self._band_notice_savings > self._budget
        )

    def _may_drop_records(
        self, messages: list[Message], *, started_over: bool | None = None
    ) -> bool:
        """Whether the budget steps drop records from the prompt as it stands.

        ``started_over`` is :meth:`_over_before_notices` as read before any of those steps.
        """
        return (
            self._drop_records
            and (self._over_before_notices(messages) if started_over is None else started_over)
            and included_token_count(messages) > self._over_budget_mark()
            and self.records_drop_allowed()
        )

    def _refetch_over_budget(self, messages: list[Message]) -> bool:
        """Write refetch notices wherever a group qualifies, oldest first, down to the mark.

        The record band is where a notice is cheap for the cache; over the budget the prompt
        must shrink whatever the cache holds, and a result that can be fetched again is the
        one thing here that loses nothing. Runs under either overflow policy, and only
        ``"shed"`` lets it edit at or before the last retained reasoning block.
        """
        handed = self._pass_handed
        before_edit = self._before_edit()
        _, fresh = notice_plan(
            messages,
            self._refetch_notices,
            [],
            self._refetchable_edits,
            anywhere=True,
            notice_of=self._refetch_notice_of,
        )
        with _yielding_when(over_budget=True, policy=self.overflow_policy):
            barrier = _last_reasoning_index(messages)
        mark = self._over_budget_mark()
        excess = included_token_count(messages) - mark
        written = 0
        for edit in fresh:
            if edit.start <= barrier or (saving := edit.saving(self.tokenizer)) <= 0:
                continue
            if not (results := edit.apply(before_edit)):
                continue
            self._refetchable_edits.add(edit.key)
            written += results
            excess -= saving
            # The saving is priced on a preview, so the prompt is measured before stopping.
            if excess <= 0 and (excess := self._remeasured(messages) - mark) <= 0:
                break
        if handed is not None:
            handed.edited()
        if not written:
            return False
        self._refetchable_results += written
        self._remeasured(messages)
        return True

    def _record_drop_bounds(self, messages: list[Message]) -> tuple[int, int] | None:
        """Return the first and last index a record drop may reach: the fallback's middle band."""
        spans = group_messages(messages)
        band = self.tool_results.fallback._middle_band(messages, spans)  # pyright: ignore[reportPrivateUsage]
        if not band:
            return None
        first, last = int(band[0]["start_index"]), int(band[-1]["end_index"])
        # A reshaped record's stand-in sits behind the original that holds its place in the band.
        for group in spans:
            if int(group["start_index"]) == last + 1 and stands_in(
                messages[group["start_index"] : group["end_index"] + 1]
            ):
                last = int(group["end_index"])
        return first, last

    def _drop_oldest_records(self, messages: list[Message]) -> bool:
        """Exclude whole records, the least used of the older ones first, down to the mark.

        The order is :func:`record_drop_order`'s: oldest first unless later messages quote a
        record's values. Stops at the first record that brings the prompt to
        :meth:`_over_budget_mark`, which is the budget unless the host set a lower one: the
        caller runs this only in a step that started over the budget. Each is decided once,
        kept with the count of record edits accepted before it, and dropped again on every
        later list until :meth:`_restore_dropped` brings it back.
        """
        bounds = self._record_drop_bounds(messages)
        if bounds is None:
            return False
        first, last = bounds
        with _yielding_when(over_budget=True, policy=self.overflow_policy):
            candidates = [
                (identity, group)
                for identity, group in droppable_records(messages)
                if int(group["start_index"]) >= first and int(group["end_index"]) <= last
            ]
        included = included_token_count(messages)
        mark = self._over_budget_mark()
        chosen: list[tuple[str, dict[str, Any]]] = []
        for identity, group in record_drop_order(messages, candidates):
            if included <= mark:
                break
            included -= included_token_count(
                messages[group["start_index"] : group["end_index"] + 1]
            )
            chosen.append((identity, group))
        if not chosen:
            return False
        chosen.sort(key=lambda item: int(item[1]["start_index"]))
        # Taken ahead: every dropped record behind the oldest candidate that was kept.
        taken = {id(group) for _, group in chosen}
        kept = next(
            (at for at, (_, group) in enumerate(candidates) if id(group) not in taken),
            len(candidates),
        )
        ahead = [group for _, group in candidates[kept:] if id(group) in taken]
        # Counted before the drop excludes them: a round of parallel recalls loses each record.
        groups = [group for _, group in chosen]
        taken_ahead = records_in(messages, ahead)
        records = records_in(messages, groups)
        lost = drop_record_groups(messages, groups)
        edits = len(self._record_order)
        for identity, _ in chosen:
            self._dropped_records[identity] = edits
        for _ in range(records):
            self._merge_event(RECORDS_DROPPED_EVENT)
        for _ in range(taken_ahead):
            self._merge_event(RECORDS_DROPPED_AHEAD_EVENT)
        self._records_dropped += records
        logger.warning(
            "Compaction dropped its oldest records to fit max_input_tokens=%s; "
            "%d taken ahead of an older record that later messages quote; "
            "lost message IDs: %s",
            self._budget,
            taken_ahead,
            [message.message_id for message in lost],
        )
        return True

    def _edit_marks(self) -> tuple[Any, ...]:
        """How many prompt edits each journal holds: a pass that replays them adds none.

        A new model record is one too: the pass it arrives on drops the groups it covers, and a
        restored session holds it already. A merged or rewritten one is not, though the anchor
        reads it a pass late. Only accepted summaries and folds count, not attempts.
        """
        user = self.user_turns
        return (
            len(self._record_order),
            len(self._shed_ids),
            len(self._shed_groups),
            len(self._written_records),
            len(self._refetchable_edits),
            0 if self._superseded is None else len(self._superseded.accepted_edits),
            self._host_decisions.excluded,
            self._user_summaries_merged,
            user._compactions,  # pyright: ignore[reportPrivateUsage]
            user._folds,  # pyright: ignore[reportPrivateUsage]
            self._model_records_arrived,
        )

    def _restore_dropped(
        self, messages: list[Message], trigger_tokens: int, across_reasoning: bool
    ) -> bool:
        """Send dropped records again, newest first, while the prompt stays within the trigger.

        The budget is above that line, so a return is not what makes the next pass drop. The
        records come back as they were: a later chain can merge them like any other.
        """
        # Never above the mark a drop works down to, or the two would alternate.
        trigger_tokens = min(trigger_tokens, self._over_budget_mark())
        annotate_message_groups(messages)
        annotate_token_counts(messages, tokenizer=self.tokenizer)
        included = included_token_count(messages)
        if included >= trigger_tokens:
            return False
        barrier = -1 if across_reasoning else _last_reasoning_index(messages)
        edits = len(self._record_order)
        restored: list[dict[str, Any]] = []
        for identity, group in reversed(dropped_record_groups(messages)):
            if identity not in self._dropped_records or int(group["start_index"]) <= barrier:
                continue
            members = messages[group["start_index"] : group["end_index"] + 1]
            restore_record_group(messages, group)
            tokens = included_token_count(members)
            if included + tokens > trigger_tokens:
                drop_record_groups(messages, [group])
                continue
            included += tokens
            restored.append(group)
            # Kept with no edit between too: a list that already carries the drop is put back by it.
            dropped_at = self._dropped_records.pop(identity)
            self._restored_records = (*self._restored_records, (identity, dropped_at, edits))
        if not restored:
            return False
        records = records_in(messages, restored)
        for _ in range(records):
            self._merge_event(RECORDS_RESTORED_EVENT)
        self._records_restored += records
        logger.info("Compaction sent %d dropped records again: the prompt has room.", records)
        return True

    def _holds_for_record(
        self,
        messages: list[Message],
        *,
        entry_tokens: int,
        prompt_tokens: int,
        clock: int | None = None,
    ) -> bool:
        """Return whether the user half must stay idle on this pass because a record is on its way.

        **Why there is a wait at all.** The record half compacts in two steps and the user half
        in one. On the pass where the prompt first crosses the line, the record half can only
        ask: its middleware pins a later call, the model writes the record there, and only the
        pass after that drops what the record covers. The user half, judged on that first pass,
        sees a prompt the record half has not yet touched, acts at once, and -- when summarising
        the user turns alone gets back under the line -- takes the prompt below the trigger the
        middleware reads, so the record is never asked for and the cache-breaking half does all
        the work.

        **The rule.** The user half holds on a pass where the prompt, as the record phase left
        it, is over the shared line and the wired recall middleware can request a record or
        already has one outstanding --
        :meth:`~._toolsummary.ToolResultAnchoredSummarizationCompactionStrategy.record_pending`,
        which shares the middleware's size, repeat and group-bound decision without consuming
        a re-force ask. It stops holding when either

        - the record arrives -- the newest record changes, which on the pass that sees it means
          ``_drop_before`` has just applied it -- and the user half is then judged, on that pass,
          against the prompt the record left; or
        - :data:`_RECORD_WAIT_RESPONSES` responses pass without one, and the user half is judged
          as though there had been no wait. No new wait then begins behind the same newest
          record: the model has had its chance at it, and a model that never records must not
          leave the user half idling one bound in every three responses.

        A group bound or an outstanding request can justify waiting below the recall size
        trigger. A wait is one unbroken run of held passes: any pass that does not hold ends it.

        **Two more guards, each for a way the wait could do harm.** None at or past the record
        half's give-up line, read on the pass-entry size the record half itself judged: that line is
        how long this row may wait for a record at all, and past it the record half has stopped
        waiting and shed tool results, so the user half must not wait longer than it does. It
        also keeps every held pass under the input budget, so the chain never runs on one. And
        none for one response after a record arrives: the live path runs this over a call's
        copies and then over the store, and a user half that acted on the copies must act on the
        store too -- where it replays the same summary -- or the store keeps the band the model
        was already sent without, and the next call is sent it again.

        **State that survives the two lists.** Everything is read off the conversation -- the
        response count, the newest record's identity (:func:`_newest_record_identity`) -- or kept
        on this object, and nothing in a
        message annotation, because the copies' annotations never reach the store. A
        conversation that has gone backwards past the wait's start, which is what restoring a
        snapshot for a probe looks like, drops the wait rather than reading a negative count.

        Args:
            messages: The conversation, grouped and token-annotated.

        Keyword Args:
            entry_tokens: The prompt as the pass began, which the record half judged.
            prompt_tokens: The prompt as the record phase left it, which the user half is judged on.

        Returns:
            True to keep the user half idle on this pass.
        """
        if clock is None:
            clock = _responses(messages)
        anchor = _newest_record_identity(messages)
        if anchor != self._anchor:
            previous = record_anchor_position(messages, self._anchor)
            newest = record_anchor_position(messages, anchor)
            if anchor and (
                not self._anchor
                or (previous is not None and newest is not None and newest > previous)
            ):
                self._anchor = anchor
                self._quiet_through = clock + 1
                if not anchor.startswith(_TEXT_IDENTITY):
                    self._model_records_arrived += 1
            else:
                # Losing an anchor or exposing an older one does not complete a pending recall.
                anchor = self._anchor
        if self._wait_since is not None and clock < self._wait_since:
            self._wait_since = None
        holding = (
            prompt_tokens > int(self._budget * self.user_trigger_fraction)
            and entry_tokens < int(self._budget * self.tool_results.fallback_fraction)
            and clock > self._quiet_through
            and anchor != self._declined_behind
            and self.tool_results.record_pending(messages, max_input_tokens=self._budget)
        )
        if not holding:
            self._wait_since = None
            return False
        if self._wait_since is None:
            self._wait_since = clock
        if clock - self._wait_since >= _RECORD_WAIT_RESPONSES:
            self._wait_since = None
            self._declined_behind = anchor
            return False
        self._user_passes_waited += 1
        return True

    async def _last_resort(
        self,
        messages: list[Message],
        *,
        replayed_user_fold: bool = False,
        known_fit: bool = False,
        decided: bool = False,
        walked: bool = False,
    ) -> bool:
        """Put back the chain's earlier decisions, then run its steps if the prompt is over.

        The chain starts only on a prompt over the input budget. Once started, each step runs
        only while the prompt is still over the chain's target -- :meth:`_short_of_target` --
        which is below the budget by :data:`DEFAULT_CHAIN_GAIN_FRACTION`'s argument. A pass that
        started is counted as reaching the target or missing it.

        **A record the model never wrote.** Once recall has stopped for the session, the
        summarizer writes the record for the tool groups the shed would otherwise take --
        :meth:`_write_records`, ahead of every other request the chain makes, because those
        groups are what the pass loses if the chain runs out of time.

        **Records first.** Model-made records are reshaped into written ones, which pays their
        values once at no summarizer cost -- :meth:`_reshape_records`, run whenever the chain
        does. The merge then runs while the prompt is short of its target and, with
        :attr:`record_budget_share` set, also while the records exceed their share, so they
        leave room for the turns after this firing -- :meth:`_merge_records`.

        **Which steps reach the target.** Each is as bounded as it was: the merge runs once per
        set of records or batch, the fold once, the harder rewrites up to :attr:`harder_attempts`
        times (the second is asked while the prompt is short of the target, not only while it is
        over the budget), and the fallback sheds narration, and only narration, down to the
        target it is handed -- see :meth:`_fall_back`. Measured offline with a fuzzed model, the
        fallback does about two thirds of the removal, the record merge and the user fold about a
        third between them, and the rewrites almost nothing, a record dense with codes having
        little else to lose.

        Args:
            messages: The conversation, mutated in place.

        Returns:
            True if anything changed the outgoing messages.
        """
        changed = over = ready = False
        if not known_fit:
            if not decided:
                with self._stage(PassStage.REPLAY):
                    changed = await off_loop(
                        self._keep_decisions,
                        messages,
                        replayed_user_fold=replayed_user_fold,
                        walked=walked,
                    )
            over = await off_loop(self._over, messages)
        with _yielding_when(over_budget=over, policy=self.overflow_policy):
            await off_loop(self._refresh_merge_coverage, messages)
            if self._background is not None:
                await off_loop(self._note_model_record, messages)
                ready = await self._apply_ready_merges(messages, over=over)
        self._ready_applied = ready
        if (known_fit and not (changed or ready)) or not await off_loop(self._over, messages):
            self._merge_event("under_budget")
            if not known_fit:
                ready = await self._take_ready_answers(messages) or ready
            self._ready_only = ready and not changed
            return changed or ready
        start = _ChainStart.take(messages)
        background = self._background
        if self._stored_pass and background is not None and background.takes_stored_chain():
            # Nothing is sent from this list, so nothing has to fit now: the worker asks the
            # summarizer after the run, and the next pass that sends applies the answers and
            # runs the chain on what is still over.
            self._stored_chain_handed = True
            self._merge_event("stored_deferred", prompt_tokens=start.tokens, budget=self._budget)
            self._ready_only = ready and not changed
            return changed or ready
        self._merge_event("chain_started", prompt_tokens=start.tokens, budget=self._budget)
        logger.info(
            "Compaction chain started %d tokens over max_input_tokens=%s.",
            start.tokens - self._budget,
            self._budget,
        )
        self._rewrites_deferred = []
        self._rewrites_asked, self._rewrites_refused = {}, {}
        # A run's later calls carry its loop's reasoning after every record; under "shed" the
        # shed below edits that prefix anyway, so the record steps are not barred from it here.
        with _yielding_when(over_budget=True, policy=self.overflow_policy):
            changed = await off_loop(self._reshape_records, messages) or changed
            kept = len(self._kept_records), self._user_summaries_merged
            deadline = None if self.chain_seconds is None else monotonic() + self.chain_seconds
            token = self._chain_deadline.set(deadline)
            self._reachable_savings = None
            self._chain_stopped = False
            try:
                if self._background is None or self._host_strategies:
                    changed = await self._write_records(messages, start) or changed
                if not self._merges_in_foreground():
                    self._merge_event("foreground_deferred")
                else:
                    while (skip := await self._cannot_fit(messages, merges=True)) is None:
                        ready = True
                    # Merges that cannot close the gap only delay the last resort.
                    if not skip:
                        changed = await self._merge_records(messages, start) or changed
                self._check_chain_deadline()
                if self._short_of_target(messages, start):
                    changed = await self._merge_user_summaries(messages) or changed
                self._check_chain_deadline()
                while self._short_of_target(messages, start):
                    # Answers already paid for first: they may leave nothing to rewrite.
                    if await self._take_ready_answers(messages):
                        ready = True
                        continue
                    if (skip := await self._cannot_fit(messages)) is None:
                        ready = True
                        continue
                    if skip:
                        break
                    changed = await self._rewrite_records(messages, start) or changed
                    if not self._rewrites_interrupted:
                        break
            except PartitionPaused:
                changed = kept != (len(self._kept_records), self._user_summaries_merged) or changed
            except _ChainTimeSpent:
                self._note_chain_timeout()
                changed = kept != (len(self._kept_records), self._user_summaries_merged) or changed
            finally:
                self._chain_deadline.reset(token)
                await off_loop(self._refresh_merge_coverage, messages)
        if self._short_of_target(messages, start):
            ready = await self._take_ready_answers(messages) or ready
        if self._short_of_target(messages, start) and find_record_index(messages) is not None:
            # With no record, budget enforcement owns unrecorded shedding and its headroom.
            self._last_resort_fallbacks += 1
            if record_merge_observer.get() is not None:
                self._merge_event("fallback", target=self._target(messages, start))
            changed = await self._fall_back(messages, start) or changed
        changed = await self._rewrite_held_records(messages, start, deadline) or changed
        self._rewrites_deferred = []
        self._rewrites_asked, self._rewrites_refused = {}, {}
        # What the next chain's record work could save, however this one ended.
        await self._estimate_next(messages)
        # The budget steps after this drop records, which a ready answer may still save.
        # An unusable one can still change which work the next chain may do.
        while (taken := await self._take_ready_answers(messages)) is not None:
            ready = taken or ready
            await self._estimate_next(messages)
        if self._short_of_target(messages, start):
            self._chain_targets_missed += 1
        else:
            self._chain_targets_reached += 1
        self._ready_only = ready and not changed
        return changed or ready

    async def _estimate_next(self, messages: list[Message]) -> None:
        self._rewrite_wave_size = self._summary_parallelism()
        await off_loop(
            self._estimate_reachable,
            messages,
            merges=self._merges_in_foreground(),
            seconds=self.chain_seconds,
        )

    async def _take_ready_answers(self, messages: list[Message]) -> bool | None:
        """Take in what the background worker finished meanwhile, when the prompt must shrink.

        The chain's own requests can take minutes, and the steps after them rewrite, shed or drop
        the records such an answer is made of, which leaves it unusable. On a prompt that fits,
        an answer waits for the next pass and its own rules. Answers that become ready while
        others are checked are taken in too.

        Returns:
            Whether an answer changed the prompt, or None when there was none to take in.
        """
        background = self._background
        changed: bool | None = None
        # Each round takes in everything ready, so only a new answer makes another.
        while (
            background is not None
            and (background.merges_ready() or background.writes_ready())
            and await off_loop(self._must_shrink, messages)
        ):
            # Nothing is asked of the summarizer here, so a spent chain deadline does not stop it.
            token = self._chain_deadline.set(None)
            try:
                with _yielding_when(over_budget=True, policy=self.overflow_policy):
                    applied = await self._apply_ready_merges(messages, over=True)
                    await off_loop(self._refresh_merge_coverage, messages)
            finally:
                self._chain_deadline.reset(token)
            changed = bool(changed) or applied
        if changed:
            # The next batches are cut anew, so a refusal remembered for one does not cover them.
            for record, attempt in self._rewrites_refused.values():
                self._note_asked(self._rewrites_asked, [record], attempt)
            self._rewrites_refused = {}
        self._ready_applied = self._ready_applied or bool(changed)
        return changed

    def _must_shrink(self, messages: list[Message]) -> bool:
        """Whether the budget steps would shed or drop something from the prompt as it stands."""
        return self._over(messages) or self._may_drop_records(messages)

    async def _apply_ready_merges(self, messages: list[Message], *, over: bool) -> bool:
        """Take in the background worker's ready answers, unless the prompt cache is warm.

        A merge rewrites earlier records and a prepared write replaces tool groups, so the next
        request shares the provider's cache only up to the first message either changed. With
        :attr:`merge_cache_seconds` set, ready answers wait while the session's last model call
        is more recent than that, and the prompt is within the budget. They are applied on the
        first pass after the cache has lapsed, when the re-read is paid anyway, or on a pass that
        needs the room.
        """
        background = self._background
        if background is None:
            return False
        if self.merge_cache_seconds is None:
            return await background.apply_ready(messages, over=over)
        warm = (
            self.last_call_at is not None and time() - self.last_call_at < self.merge_cache_seconds
        )
        hold = warm and not over
        if hold:
            # Counted after: a finishing worker can publish while the pass takes in nothing.
            changed = await background.apply_ready(messages, hold=True)
            if background.merges_ready():
                self._merge_event("ready_deferred", reason="warm_cache")
            for _ in range(background.writes_ready()):
                self._merge_event("write_deferred", reason="warm_cache")
            return changed
        reason = "over_budget" if warm else "no_call" if self.last_call_at is None else "cold_cache"
        return await background.apply_ready(messages, reason=reason, over=over)

    @staticmethod
    def _bind_replayed_records(
        messages: list[Message], written: _ReplayedRecords, *, before_trim: bool = False
    ) -> None:
        """Bind each writer at the input form it saw, leaving later writers for the next check."""
        groups = unique_tool_groups(messages)
        pending: _ReplayedRecords = []
        for output, record in written:
            inputs = tuple(record.verified_inputs(messages, groups))
            if before_trim and not inputs:
                pending.append((output, record))
            else:
                bind_summary(output, inputs)
        written[:] = pending

    def _rekey_unwritten_groups(
        self, messages: list[Message], record: SummarizerRecord, legacy: dict[str, dict[str, Any]]
    ) -> None:
        """Carry saved refusals forward only for the verified batch that contained them."""
        if not self._unwritten_groups:
            return
        for key in record.source_calls:
            group = legacy[key]
            old = passed_over_key(messages, group, legacy=True)
            if old is not None and old in self._unwritten_groups:
                self._unwritten_groups.remove(old)
                self._unwritten_groups.add(str(passed_over_key(messages, group)))

    def _upgrade_written_records(
        self,
        messages: list[Message],
        groups: dict[str, dict[str, Any]],
        restore_inputs: Callable[[], bool] | None,
    ) -> None:
        candidates = [
            record
            for record in self._written_records.values()
            if record.anchor not in groups and not record.occurrences and record.source_digest
        ]
        if not candidates:
            return
        legacy = unique_tool_groups(messages, legacy=True)

        def upgrade(record: SummarizerRecord) -> bool:
            upgraded = record.rekeyed(messages, legacy, groups)
            if upgraded is None:
                return False
            if upgraded.anchor not in self._written_records:
                self._rekey_unwritten_groups(messages, record, legacy)
                del self._written_records[record.anchor]
                self._written_records[upgraded.anchor] = upgraded
            return True

        # Writers can have seen either side of an accepted in-place result edit.
        retry = [record for record in candidates if record.anchor in legacy and not upgrade(record)]
        if retry and restore_inputs is not None and restore_inputs():
            retry = [record for record in retry if not upgrade(record)]
        if (sources := active_coverage()) is not None:
            sources.pending_upgrades = {record.anchor for record in retry}

    def _replay_written_records(
        self,
        messages: list[Message],
        *,
        restore_inputs: Callable[[], bool] | None = None,
        after_trim: bool = False,
    ) -> _ReplayedRecords:
        """Put back each summarizer-written record a list lacks, behind the group it follows.

        The chain writes one on the list a call sends, and the stored history is then passed
        without it. Found again by its anchor group's calls, where that group still holds the
        values it was accepted on, and told present by its own id or lineage, so
        a list is given each record once. Coverage replay needs these records in place.
        """
        sources = active_coverage()
        retry = sources.pending_upgrades if after_trim and sources is not None else None
        if not after_trim:
            self._marks_due, self._marks_standing = [], set()
        if not self._written_records:
            return []
        # By its lineage as well, for a host that stores a record without the id it was given.
        # Never by its text: two batches can be answered alike.
        present = {message.message_id: message for message in messages}
        present.update(
            (message.additional_properties[LINEAGE_KEY], message)
            for message in messages
            if _is_written_record(message) and LINEAGE_KEY in message.additional_properties
        )
        groups = unique_tool_groups(messages)
        self._upgrade_written_records(messages, groups, restore_inputs)
        missing: list[SummarizerRecord] = []
        for record in self._written_records.values():
            if retry is not None and record.output_anchor not in retry:
                continue
            if record.output_anchor and record.cites and sources is not None:
                sources.legacy_cites[record.lineage] = {
                    key: old
                    for key, _ in record.cites
                    if (group := groups.get(key)) is not None
                    and (old := tool_group_key(messages, group, legacy=True)) is not None
                }
            output = present.get(record.record_id) or present.get(record.lineage)
            if output is None:
                missing.append(record)
            elif record.output_anchor and _is_written_record(output):
                if record.translate_stored_marks(output, messages, groups) and sources is not None:
                    sources.citations_changed = True
        if not missing:
            return []
        # A later call can carry the calls of a group this list no longer holds. A group whose
        # calls carry other ids than the anchor's did, or that the record does not quote,
        # counting the values others quoted for its anchor when it was accepted, is another
        # occurrence, and gets no record.
        insertions = sorted(
            (
                (int(group["end_index"]) + 1, record)
                for record in missing
                if (group := groups.get(record.anchor)) is not None
                and not record.another_occurrence(messages, group)
                and self.tool_results.quotes_group(
                    messages, group, record.text, shared=record.shared
                )
            ),
            key=lambda found: found[0],
            reverse=True,
        )
        # With its marks unchecked: a mark is for the occurrence the record was accepted on,
        # results as this strategy had rewritten them, and those edits are not back yet
        # (#3404). A key these records mark for more than one occurrence is checked now
        # instead: a merge replayed before the later check could not tell whose mark it holds.
        waiting = _marks_for_one_occurrence(record for _, record in insertions)
        # By id, which a replay that commits copies of the list keeps and a merge does not.
        standing = {
            str(message.message_id)
            for message in messages
            if message.message_id and RECORD_CITES_KEY in message.additional_properties
        }
        outputs: _ReplayedRecords = []
        for index, record in insertions:
            checked = set(record.marks_on(messages)) if record.cites else set[str]()
            marks = [key for key, _ in record.cites if key in waiting or key in checked]
            output = record.message(marks)
            outputs.append((output, record))
            messages.insert(index, output)
        if waiting:
            if not self._marks_due:
                self._marks_standing = standing
            self._marks_due.extend(record for _, record in insertions if record.cites)
        if insertions:
            annotate_message_groups(messages)
            annotate_token_counts(messages, tokenizer=self.tokenizer)
        return outputs

    def _unrecorded_batch(
        self, messages: list[Message], pending: set[str]
    ) -> tuple[list[dict[str, Any]], int, str]:
        """Return the oldest fitting groups, their estimated plain transcript tokens and the code
        their request's labels are to carry, which the sizes were counted with.

        A group that does not fit a request alone is passed over for good, as one an answer
        left uncovered is; so is a group whose calls do not identify it.
        """
        limit = self.user_turns.max_summary_input_tokens
        unique = unique_tool_groups(messages)
        code = request_code()
        prompt = record_prompt(code)

        cap = self._record_output_cap()
        room = limit
        sizes: list[int] = []
        batch: list[dict[str, Any]] = []
        for group in self.tool_results.unrecorded_groups(messages):
            key = tool_group_key(messages, group)
            if key is None or key not in unique or key in pending:
                continue
            passed = str(passed_over_key(messages, group))
            if passed in self._unwritten_groups:
                continue
            transcript = tool_transcript(messages, [group], code)
            tokens = self.tokenizer.count_tokens(transcript)
            if batch:
                if tokens > room:
                    break
                room -= tokens
            else:
                cost = summary_input_tokens(prompt, transcript, tokenizer=self.tokenizer)
                if cost > limit:
                    logger.warning(
                        "Compaction skipped a tool group too large for a summarizer-written "
                        "record: group_tokens=%d request_tokens=%d limit=%d.",
                        tokens,
                        cost,
                        limit,
                    )
                    self._unwritten_groups.add(passed)
                    continue
                room = limit - cost
                # Only the hard input limit can disqualify a group on its own.
                if cap is not None:
                    target = _record_answer_tokens(cap) / self._write_deadlines.output_ratio
                    room = int(min(room, target - tokens))
            batch.append(group)
            sizes.append(tokens)
            if len(batch) == self._write_deadlines.max_groups:
                break
        # Separators and numbering can make the complete request larger than the estimate.
        while len(batch) > 1 and not fits_summary_input(
            prompt, tool_transcript(messages, batch, code), tokenizer=self.tokenizer, limit=limit
        ):
            batch.pop()
            sizes.pop()
        return batch, sum(sizes), code

    def _accept_written_record(
        self,
        messages: list[Message],
        batch: list[dict[str, Any]],
        text: str,
        *,
        incomplete: bool,
        remember_refusal: bool = True,
    ) -> tuple[int, int]:
        """Judge a summarizer's record against its batch and put it in place, off the loop.

        Kept when it covers at least one group of the batch by the record half's own rule and
        is smaller than what it covers. It then stands directly behind the newest group it
        covers. A group it leaves uncovered is not asked for again, unless the answer was cut
        off at the output limit: that group goes into a later batch, which the caller makes
        smaller. The caller passes ``remember_refusal`` for a cut answer to a single group.

        Returns:
            The groups it covers and the tokens that saves, both zero when it is refused.
        """
        keys = {
            (int(group["start_index"]), int(group["end_index"])): tool_group_key(messages, group)
            for group in batch
        }

        def span(group: dict[str, Any]) -> tuple[int, int]:
            return int(group["start_index"]), int(group["end_index"])

        # Taken before the record goes in: a group is passed over as the occurrence it is now.
        passed = {span(group): str(passed_over_key(messages, group)) for group in batch}
        marked = {span(group): str(marked_occurrence_key(messages, group)) for group in batch}

        def refused() -> tuple[int, int]:
            if remember_refusal:
                self._unwritten_groups.update(passed.values())
            return 0, 0

        cites, text = read_citations(messages, batch, text, incomplete=incomplete)
        verdicts = self.tool_results.judge_record(messages, batch, text, cites) if text else []
        covered = [verdict.group for verdict in verdicts if verdict.covered]
        _log_record_gaps(len(batch), len(cites), verdicts)
        if not covered:
            return refused()
        anchor = covered[-1]
        members = [
            member
            for group in covered
            for member in messages[group["start_index"] : group["end_index"] + 1]
        ]
        names = {
            str(content.name)
            for member in members
            for content in member.contents
            if content.type == "function_call" and content.name
        }
        shared = (
            ()
            if self.tool_results.quotes_group(messages, anchor, text)
            else self.tool_results.shared_quotes(messages, anchor, text)
        )
        record = SummarizerRecord(
            str(keys[span(anchor)]),
            text,
            tuple(sorted(names)),
            shared,
            tuple(
                (key, marked[span(group)])
                for group in covered
                if (key := str(keys[span(group)])) in cites
            ),
        )
        message = record.message()
        annotate_token_counts([message], tokenizer=self.tokenizer, force_retokenize=True)
        saved = included_token_count(members) - included_token_count([message])
        if saved <= 0:
            logger.info(RECORD_NO_SMALLER_LOG, len(covered), saved)
            return refused()
        if not incomplete:
            recorded = {span(group) for group in covered}
            self._unwritten_groups.update(
                key for place, key in passed.items() if place not in recorded
            )
        record.remember_inputs(messages, batch)
        self._written_records[record.anchor] = record
        self._records_written += 1
        bind_record(message, messages, batch)
        self.tool_results.insert_record(messages, anchor, message)
        return len(covered), saved

    def _can_write_records(self) -> bool:
        return (
            self._summarizer_records
            and self.overflow_policy == "shed"
            and self.tool_results.recall_stopped
        )

    def _can_prepare_records(self) -> bool:
        """Whether a worker may write records: also ahead of recall stopping (#3358).

        Where the provider cannot pin the recall call and the model has answered no ask yet,
        two ignored asks are all that stand before the shed, and the first shed then comes
        before a record could be ready. The worker writes from the record trigger on; a pass
        takes its answers in once recall has stopped or the prompt is over the budget.
        """
        return (
            self._summarizer_records
            and self.overflow_policy == "shed"
            and (self.tool_results.recall_stopped or self.tool_results.recall_unanswered)
        )

    def _writes_wait_for_recall(self) -> bool:
        return not self._can_write_records() and self._can_prepare_records()

    def _note_model_record(self, messages: list[Message]) -> None:
        """End the early start at a model's record before this list's writes are decided.

        The recall middleware notes one as its call returns, which is after the pass that first
        holds it.
        """
        if self.tool_results.recall_unanswered:
            self.tool_results.observe_model_record(messages)

    def _apply_prepared_writes(self, messages: list[Message], items: list[PreparedWrite]) -> bool:
        """Apply a run of prepared writes in order, grouping the list once for all of them."""
        changed = False
        sources: WriteSources | None = None
        for item in items:
            if not self._can_prepare_records():
                self._discard_prepared_write(item, "writes_stopped", len(item.calls))
                continue
            if sources is None:
                sources = WriteSources.of(messages, self.tool_results.unrecorded_groups(messages))
            batch = item.matching_batch(messages, sources.eligible, sources.unique)
            if not batch:
                reason, groups = item.mismatch(messages, sources.eligible, sources.unique)
                self._discard_prepared_write(item, reason, groups)
                continue
            covered, _ = self._accept_written_record(
                messages, batch, item.text, incomplete=item.incomplete, remember_refusal=False
            )
            if covered:
                changed = True
                sources = sources.moved(messages)
        return changed

    async def _write_wave(
        self, messages: list[Message], pending: set[str], size: int
    ) -> list[tuple[list[dict[str, Any]], int, str]]:
        """Choose up to ``size`` batches of different groups, oldest first, for one wave."""
        taken = set(pending)
        wave: list[tuple[list[dict[str, Any]], int, str]] = []
        while len(wave) < size:
            batch, tokens, code = await off_loop(self._unrecorded_batch, messages, taken)
            if not batch:
                break
            wave.append((batch, tokens, code))
            taken.update(
                key for group in batch if (key := tool_group_key(messages, group)) is not None
            )
        return wave

    async def _write_records(
        self,
        messages: list[Message],
        start: _ChainStart | None,
        *,
        ready: Callable[[PreparedWrite], None] | None = None,
        held: frozenset[str] = frozenset(),
        writes: _WorkerWrites | None = None,
    ) -> bool:
        """Have the summarizer write the record the model never will, before the shed runs.

        **When.** Under the ``"shed"`` policy, once the bound recall middleware has stopped
        asking this session's model for records -- its provider cannot pin a tool call and the
        prompted ask went unanswered, or its forced calls failed. No record is coming then, the
        chain has none to merge, and the shed that closes the pass removes whole tool groups
        with nothing standing in for them, on every pass over the budget.

        A worker also prepares while that provider's prompted ask has had no answer yet
        (:meth:`_can_prepare_records`), so a record is ready when the first shed is due.

        A worker prepares eligible batches on its snapshot with a fresh deadline for each
        wave of requests: as many batches of different groups as the summary limiter lets out
        at once, one without a limiter, asked together and judged oldest first. Only the
        foreground accepts a prepared answer into session history. The worker names each
        wave's groups to ``writes`` before its requests go out, so the foreground's shed
        takes other groups first, and leaves out of a batch any group the foreground has shed
        since the snapshot, choosing again when one was shed while it chose: an answer about
        one could not be applied (#3358).

        **What.** The oldest tool groups that shed would take, sized for the expected answer
        within ``max_summary_input_tokens``, sent with the guidance the recall tool gives the model.
        The answer is a written record, judged by the rule a model-made record is: each group
        whose values it quotes at the coverage share is dropped behind it, and the others stay
        for the shed. A refusal or an expired write deadline ends this pass's requests once the
        wave it came in is judged. An answer cut off at the output limit halves the batch for
        the requests that follow, and its uncovered groups are asked for again in those; cut
        for a single group, it is a refusal.

        **Remembered.** An accepted record is kept with the calls of the group it stands
        behind, so :meth:`_replay_written_records` puts it on every later list that lacks it.
        A group a complete answer did not cover is not asked for twice.

        Returns:
            True if a record was written.
        """
        if not (self._can_write_records() if ready is None else self._can_prepare_records()):
            return False
        seconds = self.record_write_seconds
        chain_deadline = self._chain_deadline.get()
        if chain_deadline is not None:
            seconds = min(seconds, chain_deadline - monotonic())
        loop = asyncio.get_running_loop()
        deadline = loop.time() + seconds
        pending = set(held)
        if ready is not None:
            pending |= await off_loop(pending_tool_group_keys, messages)
        changed = False
        while start is None or self._short_of_target(messages, start):
            wave: list[tuple[list[dict[str, Any]], int, str]] = []
            tasks: list[asyncio.Task[_RecordAnswer | None]] = []
            if ready is not None:
                if not self._can_prepare_records():
                    break
                deadline = loop.time() + self.worker_record_write_seconds
            timed_out = False
            try:
                async with asyncio.timeout_at(deadline):
                    wave = await self._write_wave(
                        messages,
                        pending if writes is None else pending | writes.shed_groups(),
                        self._summary_parallelism() if ready is not None else 1,
                    )
                    if not wave:
                        break
                    if writes is not None and not await off_loop(
                        writes.ask,
                        frozenset(
                            key
                            for batch, _, _ in wave
                            for group in batch
                            if (key := tool_group_key(messages, group)) is not None
                        ),
                    ):
                        continue
                    transcripts = [
                        await off_loop(
                            write_transcript,
                            messages,
                            batch,
                            self.tokenizer,
                            self.user_turns.max_summary_input_tokens,
                            code,
                        )
                        for batch, _, code in wave
                    ]
                    if loop.time() >= deadline:
                        raise TimeoutError
                    tasks = [
                        asyncio.create_task(
                            self._ask(
                                prompt=record_prompt(code),
                                transcript=transcript,
                                operation=RECORD_WRITE,
                            )
                        )
                        for transcript, (_, _, code) in zip(transcripts, wave, strict=True)
                    ]
                    await asyncio.wait(tasks)
            except TimeoutError:
                timed_out = True
            finally:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
            if not tasks:
                self._write_deadlines.expired(
                    max((len(batch) for batch, _, _ in wave), default=0),
                    progress=changed,
                    worker=ready is not None,
                )
                break
            # Every answer is bound to its sources before one is accepted and moves the others.
            stop = False
            # The largest request that ran out of time: the next batch is half of one request.
            expired = 0
            answered: list[
                tuple[list[dict[str, Any]], int, _RecordAnswer, str, PreparedWrite | None]
            ] = []
            for (batch, transcript_tokens, code), task in zip(wave, tasks, strict=True):
                error = None if task.cancelled() else task.exception()
                if task.cancelled() or isinstance(error, (TimeoutError, _RetainedRequestExpired)):
                    expired = max(expired, len(batch))
                    stop = True
                elif isinstance(error, (_ChainTimeSpent, SummaryRateLimited)):
                    # The chain's next step reads the deadline itself; what was written stands.
                    stop = True
                elif error is not None:
                    raise error
                elif (answer := task.result()) is None:
                    stop = True
                else:
                    text = answer.usable_text()
                    assert isinstance(text, str)
                    text = plain_markers(text, code).strip()
                    prepared = (
                        await off_loop(
                            PreparedWrite.capture, messages, batch, text, answer.incomplete
                        )
                        if ready is not None
                        else None
                    )
                    answered.append((batch, transcript_tokens, answer, text, prepared))
            moved = False
            for batch, transcript_tokens, answer, text, prepared in answered:
                if moved and prepared is not None:
                    batch = await off_loop(
                        prepared.matching_batch,
                        messages,
                        await off_loop(self.tool_results.unrecorded_groups, messages),
                    )
                    if not batch:
                        continue
                # A cut answer says the batch was too large, not what its groups hold.
                retry = answer.incomplete and self._write_deadlines.halve(len(batch))
                covered, saved = await off_loop(
                    self._accept_written_record,
                    messages,
                    batch,
                    text,
                    incomplete=answer.incomplete,
                    remember_refusal=not retry,
                )
                if retry:
                    logger.info(
                        "Compaction's summarizer-written record for %d tool groups was cut off at "
                        "the output limit, covering %d; the next request takes at most %d.",
                        len(batch),
                        covered,
                        self._write_deadlines.max_groups,
                    )
                if not covered:
                    if retry:
                        continue
                    logger.warning(
                        "Compaction refused a summarizer-written record for %d tool groups: it "
                        "covers none of them in fewer tokens; they stay for the overflow policy.",
                        len(batch),
                    )
                    stop = True
                    continue
                changed = moved = True
                self._write_deadlines.empty_stops = 0
                if answer.output_tokens is not None and transcript_tokens > 0:
                    self._write_deadlines.observe(transcript_tokens, answer.output_tokens)
                if ready is not None and prepared is not None:
                    ready(prepared)
                logger.info(
                    "Compaction %s a record with its summarizer, recall %s: "
                    "groups=%d covered=%d saved_tokens=%d.",
                    "prepared" if ready is not None else "wrote",
                    "having stopped" if self.tool_results.recall_stopped else "unanswered so far",
                    len(batch),
                    covered,
                    saved,
                )
            if timed_out or expired:
                self._write_deadlines.expired(expired, progress=changed, worker=ready is not None)
            if stop or timed_out:
                break
        if writes is not None:
            # A refused group is the shed's again.
            writes.done()
        return changed

    def _chain_expired(self) -> bool:
        deadline = self._chain_deadline.get()
        return deadline is not None and monotonic() >= deadline

    def _check_chain_deadline(self) -> None:
        if self._record_work_current is not None and not self._record_work_current():
            raise asyncio.CancelledError
        if self._background_requests is not None and self._background_requests.closed:
            raise _RunFinished
        if self._chain_expired():
            raise _ChainTimeSpent

    def _keep_decisions(
        self, messages: list[Message], *, replayed_user_fold: bool = False, walked: bool = False
    ) -> bool:
        """Put back on ``messages`` every decision the chain made on an earlier pass.

        **Why.** The framework runs this strategy over the copies a model call sends and then
        over the stored history, and the chain runs only on a list over the budget -- which the
        two need not agree on. The record phase on the next list can drop a tool group the
        copies still had to carry, and take the prompt under the budget without the chain.
        Without this, a record rewrite kept on a call's copies never reaches the store, the next
        call is sent the old record -- an early edit undone -- and when the prompt next goes
        over, the chain asks the summarizer the identical request again. Narration the fallback
        shed and a user fold go the same way, silently, since neither asks anything a repeat
        would show.

        **What.** Whatever the chain changes on one list is put on every list that holds what it
        changed, whatever that list's size, before the chain decides anything new:

        - a reshape, by its complete accepted batch of identified sources, put back by
          :meth:`__call__` before the record phase so no record is counted in both forms;
        - a record merge or rewrite, by the transcript of the records it replaced -- the one
          thing both lists present identically -- replacing any run of the records that
          matches one, as often as one does, since a merge followed by a rewrite is two.
          Bypassing a retained-reasoning guard additionally requires exact source identities
          and the accepted source window, including written-record lineage. Record edits
          replay in acceptance order with their prerequisite user edits and shedding;
        - a user fold, through
          :meth:`~._usersummary.UserTurnAnchoredSummarizationCompactionStrategy.refold`;
        - narration the chain's fallback shed, by message id, through
          :meth:`~._toolsummary.ToolResultAnchoredSummarizationCompactionStrategy.shed_again_after_record`.

        Nothing is asked and nothing is judged: each was judged when it was made, on the same
        content. A record whose content changed has a new transcript and is not touched, and a
        group that gained a message is not shed. The halves' own decisions are not here: they
        run on every pass and re-derive them.

        Args:
            messages: The conversation, mutated in place.
            replayed_user_fold: A user fold was already put back on this list.
            walked: The pass's entry walked every record edit, found nothing to put back, and
                nothing has edited the list or the journal since, so the walk is not repeated.

        Returns:
            True if anything was put back.
        """
        annotate_message_groups(messages)
        annotate_token_counts(messages, tokenizer=self.tokenizer)
        changed = (not walked and self._replay_record_edits(messages)) or replayed_user_fold
        changed = self._keep_shedding(messages) or changed
        changed = self._keep_records(messages) or changed
        if changed:
            annotate_message_groups(messages)
            annotate_token_counts(messages, tokenizer=self.tokenizer)
        changed = self.user_turns.refold(messages) or changed
        if changed:
            self._decisions_kept += 1
        return changed

    def _keep_shedding(
        self,
        messages: list[Message],
        *,
        edit: RecordEdit | None = None,
        group_lookup: dict[str, set[str]] | None = None,
        view: ReplayView | None = None,
    ) -> bool:
        """Replay prior removals before their contents can trigger new compaction work.

        ``view`` is the replay view holding ``messages``: what one edit's removals read off the
        list serves the next edit's, until the view is invalidated.
        """
        shed = None if edit is None else (tuple(edit.shed_ids), tuple(edit.shed_groups))
        if view is not None and shed in view.shed_noops:
            return False
        message_ids = set(self._shed_ids if edit is None else edit.shed_ids)
        group_keys = self._shed_groups if edit is None else set(edit.shed_groups)
        if group_keys:
            if group_lookup is None:
                group_lookup = ReplayView(messages).shed_lookup()
            for key in group_keys:
                message_ids.update(group_lookup.get(key, set()))
        with _release_shed_holds(
            [message for message in messages if message.message_id in message_ids]
        ):
            if view is None:
                return self.tool_results.shed_again_after_record(messages, message_ids)
            if view.shed_layout is None:
                view.shed_layout = ShedLayout(
                    counts=None if view.key_cache is None else view.key_cache.counts,
                    leave_uncounted=view.summary_preview is not None,
                )
            changed = self.tool_results.shed_again_after_record(
                messages, message_ids, layout=view.shed_layout
            )
        if not changed and shed is not None:
            view.shed_noops.add(shed)
        return changed

    def _record_edit(
        self,
        messages: list[Message],
        groups: list[dict[str, Any]],
        text: RecordText | None,
        *,
        keys: MessageKeyCache | None = None,
    ) -> RecordEdit | None:
        """Capture the accepted window's replay prerequisites without copying their contents.

        ``keys`` shares fingerprints between the edits one :meth:`_keep_records` call captures.
        """
        sources = source_key(messages, groups, keys=keys)
        if sources is None:
            return None
        excluded = {message.message_id for message in messages if _is_excluded(message)}
        # Sorted, as a restored edit's are, so the same edit compares equal after a restore.
        shed_groups = (
            sorted(
                key
                for key, members in unique_shed_groups(
                    messages, keys=None if keys is None else keys.shed_groups
                )
                if key in self._shed_groups and all(_is_excluded(message) for message in members)
            )
            if self._shed_groups
            else []
        )
        return RecordEdit(
            sources,
            len(groups),
            text,
            self.user_turns.replay_summary_ids(messages),
            sorted(self._shed_ids & excluded),
            shed_groups,
            source_members(messages, groups, keys=keys),
            window_key(messages, groups, keys=keys, sources=sources),
        )

    def _replay_record_edits(self, messages: list[Message], *, reshape_only: bool = False) -> bool:
        """Restore each accepted record window before applying edits that followed it.

        A history that holds package-written records can refuse a chain of staged edits part
        of the way through, and must then be left as it was handed. The traversal that finds
        that out is the one that commits: it runs on the history itself, and a traversal that
        refuses, changes nothing or raises is taken back from what
        :class:`~._record_replay.ReplayUndo` and :meth:`_replay_state` kept. It used to run
        twice, once on copies to learn the answer and again on the history, which doubled
        the cost of putting every edit back on a history handed without them.
        """
        return self._walk_record_edits(messages, reshape_only=reshape_only)[0]

    def _keep_dropped(
        self, messages: list[Message], *, before_edit: int | None = None, returned: bool = True
    ) -> bool:
        """Drop again the records an over-budget pass dropped, found by identity.

        ``before_edit`` gives the records out when that record edit was accepted: an edit is put
        back on the records it was accepted on, so a record dropped after it, or sent again
        before it, must stand when it is matched. Without ``returned``, a record sent again
        since is left as the list has it.
        """
        identities = {
            identity
            for identity, edits in self._dropped_records.items()
            if before_edit is None or edits <= before_edit
        }
        back: set[str] = set()
        if returned:
            for identity, dropped, restored in self._restored_records:
                if before_edit is None or restored <= before_edit:
                    back.add(identity)
                elif dropped <= before_edit:
                    identities.add(identity)
        back -= identities
        if not identities and not back:
            return False
        annotate_message_groups(messages)
        changed = False
        if back:
            for identity, group in dropped_record_groups(messages):
                if identity in back:
                    restore_record_group(messages, group)
                    changed = True
        # A list pruned since can bring a dropped record into the head or tail, which keep it.
        bounds = self._record_drop_bounds(messages)
        if bounds is None:
            return changed
        return bool(drop_records(messages, identities, within=bounds)) or changed

    def _walk_record_edits(
        self, messages: list[Message], *, reshape_only: bool = False
    ) -> tuple[bool, bool]:
        """:meth:`_replay_record_edits`, and whether the walk ended with nothing to put back.

        The second is False for a walk that put something back, for one that was refused
        part of the way and taken back, and for one made on copies first: none of them says
        what a walk of fewer edits would do.
        """
        changed, settled = self._walk_accepted_edits(messages, reshape_only=reshape_only)
        # After the walk whatever it did: a refused one is taken back with its drops.
        dropped = self._keep_dropped(messages)
        return changed or dropped, settled and not dropped

    def _walk_accepted_edits(
        self, messages: list[Message], *, reshape_only: bool = False
    ) -> tuple[bool, bool]:
        self._rekeyed.clear()
        try:
            return self._walk_taken_back_if_refused(messages, reshape_only=reshape_only)
        except BaseException:
            self._forget_rekeyed()
            raise

    def _forget_rekeyed(self, edit: RecordEdit | None = None) -> None:
        """Take back the window key a match by records gave, for a replay that did not stand.

        The key was read off a list the edit was then not put back on, and an edit with a
        key is no longer looked for by its records.
        """
        for found in self._rekeyed if edit is None else [edit]:
            if any(found is kept for kept in self._rekeyed):
                found.window = None
        if edit is None:
            self._rekeyed.clear()

    def _walk_taken_back_if_refused(
        self, messages: list[Message], *, reshape_only: bool = False
    ) -> tuple[bool, bool]:
        key_cache = MessageKeyCache()
        if not self._record_order or not any(replacement_identity(message) for message in messages):
            walked = self._replay_record_candidates(
                messages, reshape_only=reshape_only, key_cache=key_cache
            )
            return bool(walked), walked is False
        undo = ReplayUndo.take(messages)
        state = self._replay_state()
        if undo is None or state is None:
            return self._replay_record_edits_previewed(messages, reshape_only, key_cache), False
        bindings = StagedBindings()
        with bindings.capture():
            try:
                committed = self._replay_record_candidates(
                    messages, reshape_only=reshape_only, required_outputs=set(), key_cache=key_cache
                )
            except BaseException:
                undo.restore()
                state()
                raise
        if not committed:
            undo.restore()
            state()
            self._forget_rekeyed()
        else:
            bindings.commit()
        return bool(committed), committed is False

    def _replay_record_edits_previewed(
        self, messages: list[Message], reshape_only: bool, key_cache: MessageKeyCache
    ) -> bool:
        """Replay on copies first, for a history or a strategy that cannot be taken back."""
        preview = copy(self)
        preview.user_turns = copy(self.user_turns)
        preview.tool_results = copy(self.tool_results)
        preview.tool_results.restore_decisions(self.tool_results.decision_state())
        # The preview's copies share their contents with the history, and so its fingerprints.
        with StagedBindings().capture():
            candidate = ReplayView(messages).fork().messages
            if not preview._replay_record_candidates(
                candidate, reshape_only=reshape_only, required_outputs=set(), key_cache=key_cache
            ):
                self._forget_rekeyed()
                return False
        return bool(
            self._replay_record_candidates(messages, reshape_only=reshape_only, key_cache=key_cache)
        )

    def _replay_state(self) -> Callable[[], None] | None:
        """Keep what a replay changes on this strategy, and return how to put it back.

        What a copy of the strategy and of each half would have had of its own: every
        attribute as it is bound, and the record half's decisions by value, since a replayed
        merge moves an outstanding ask's record count in place. None for a strategy or a half
        whose state is not all in its ``__dict__``.
        """
        halves = (self, self.user_turns, self.tool_results)
        if not all(keeps_state_in_dict(type(half)) for half in halves):
            return None
        kept = [(half, dict(vars(half))) for half in halves]
        decisions = self.tool_results.decision_state()

        def restore() -> None:
            for half, attributes in kept:
                current = vars(half)
                current.clear()
                current.update(attributes)
            if self.tool_results.decision_state() != decisions:
                self.tool_results.restore_decisions(decisions)

        return restore

    def _replay_record_candidates(
        self,
        messages: list[Message],
        *,
        reshape_only: bool,
        required_outputs: set[tuple[str, str]] | None = None,
        key_cache: MessageKeyCache | None = None,
    ) -> bool | None:
        changed = False
        restored_view = False
        counts = self._walk_counts
        counts[WalkCount.WALKS] += 1
        counts[WalkCount.EDITS] += len(self._record_order)
        base = ReplayView(messages, key_cache=MessageKeyCache() if key_cache is None else key_cache)
        base.invalid_summary_ids = self.user_turns.invalid_replay_summaries(
            messages, cache=base.summary_cache
        )
        candidates: dict[
            tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], tuple[int, ...]], ReplayView
        ] = {}
        restored_summaries: set[tuple[str, ...]] = set()
        applied_until = 0
        drops_due = sorted(
            {
                *self._dropped_records.values(),
                *(edits for _, *between in self._restored_records for edits in between),
            },
            reverse=True,
        )
        # A record that went and came back is taken out and put back by the walk: no change.
        entered = [_is_excluded(m) for m in messages] if self._restored_records else None
        moved = False
        repeated = (
            frozenset[int]() if reshape_only else repeated_edits(self._record_order, drops_due)
        )
        built_on: frozenset[int] | None = None
        self._batch_compared.clear()
        for edit_index, edit in enumerate(self._record_order):
            if edit_index < applied_until or (reshape_only and edit.text is not None):
                continue
            if drops_due and drops_due[-1] <= edit_index:
                while drops_due and drops_due[-1] <= edit_index:
                    drops_due.pop()
                if self._keep_dropped(messages, before_edit=edit_index):
                    base.invalidate()
                    candidates.clear()
                    restored_summaries.clear()
                    moved = True
                    changed = changed or entered is None
            summaries = tuple(edit.summaries)
            if summaries not in restored_summaries:
                restored = self.user_turns.replay_summaries(
                    messages,
                    summary_ids=edit.summaries,
                    cache=base.summary_cache,
                    invalid_summary_ids=base.invalid_summary_ids,
                ).changed
                if restored:
                    base.invalidate()
                    candidates.clear()
                    restored_summaries.clear()
                    changed = True
                restored_summaries.add(summaries)
            record_indices = self._held_record_replacements(base, edit_index)
            if record_indices is None:
                counts[WalkCount.HELD] += 1
                continue
            # Answers what _match_record_edit's staged-replacement refusal would, without the view.
            if (
                record_indices
                and edit.members
                and not self._available_record_members(base).intersection(edit.members)
            ):
                counts[WalkCount.UNAVAILABLE] += 1
                continue
            # A window matches only with every member in it, so one gone rules the edit out.
            if edit.members and not self._possible_record_members(base).issuperset(edit.members):
                counts[WalkCount.GONE] += 1
                continue
            prerequisites = (
                tuple(edit.summaries),
                tuple(edit.shed_ids),
                tuple(edit.shed_groups),
                tuple(sorted(record_indices)),
            )
            view = candidates.get(prerequisites)
            # A repeated merge is left to its later copy. What it restores and sheds on the
            # list itself still runs here; a copy of the list is not made for it. One that
            # would set held outputs aside is compared where an edit built on it is not repeated
            # after its last copy: the walk has to check that edit's output is written again.
            repeat = edit_index in repeated
            if repeat and record_indices:
                if built_on is None:
                    built_on = repeats_built_on(self._record_order, repeated, _written_keys)
                repeat = edit_index not in built_on
            # So is one no copy could be found on.
            left_out = WalkCount.REPEATED if repeat else None
            if (
                left_out is None
                and edit.text is not None
                and self._record_stands_between(base, edit, record_indices)
            ):
                left_out = WalkCount.SEPARATED
            if left_out is not None and view is None and prerequisites != base.needs_copy:
                if self._replay_staging(base, edit, record_indices) is None:
                    view = candidates[prerequisites] = base
                else:
                    base.needs_copy = prerequisites
            if left_out is not None and view is not base:
                counts[left_out] += edit_index not in self._batch_compared
                continue
            if view is None:
                # A staged view is a copy of the list, so one is kept; the base costs nothing.
                for staged in [key for key, kept in candidates.items() if kept is not base]:
                    del candidates[staged]
                view = self._record_replay_view(base, edit, record_indices)
                candidates[prerequisites] = view
                counts[WalkCount.STAGED] += view is not base
            with view.bindings.capture() if view is not base else nullcontext():
                if self._keep_shedding(
                    view.messages,
                    edit=edit,
                    group_lookup=view.shed_lookup() if edit.shed_groups else None,
                    view=view,
                ):
                    counts[WalkCount.SHED] += 1
                    view.invalidate()
                    if view is base:
                        candidates.clear()
                        restored_summaries.clear()
                        changed = True
            if left_out is not None:
                counts[left_out] += edit_index not in self._batch_compared
                continue
            counts[WalkCount.TRIED] += 1
            matched = self._match_record_edit(view, edit)
            if matched is None:
                self._note_walk_miss(base, view, edit_index, edit, released=self._compared_released)
                continue
            counts[WalkCount.MATCHED] += 1
            view, groups = matched
            plans = self._record_replacement_plans(view, edit, groups)
            if not self._record_replacement_positions(view, plans):
                self._forget_rekeyed(edit)
                if required_outputs is not None:
                    return None
                continue
            if required_outputs is not None:
                outputs = {
                    identity
                    for _, replacement in plans
                    if (identity := replacement_identity(replacement)) is not None
                }
                affected = set(outputs)
                fingerprints = {
                    ReplayView([replacement]).message_key(0) for _, replacement in plans
                }
                # Unrelated held outputs can outlive their pruned source windows.
                for later in self._record_order[edit_index + 1 :]:
                    if (
                        later.text is None
                        or not later.sources.startswith("v2:")
                        or (later.members and not fingerprints.intersection(later.members))
                    ):
                        continue
                    for replacement in merged_record_messages(
                        later.text, later.sources.split(":")[1]
                    ):
                        affected.add((LINEAGE_KEY, replacement.additional_properties[LINEAGE_KEY]))
                        fingerprints.add(ReplayView([replacement]).message_key(0))
                required_outputs.update(
                    identity
                    for message, _ in view.deferred
                    if id(message) in view.record_replacements
                    and (identity := replacement_identity(message)) is not None
                    and identity in affected
                )
                required_outputs.difference_update(outputs)
            if edit.text is not None and not required_outputs and not record_indices:
                applied_until = (
                    self._replay_independent_merges(view, edit_index, groups, stop=drops_due[-1])
                    if drops_due
                    else self._replay_independent_merges(view, edit_index, groups)
                )
            if edit.text is None:
                work = self._background
                aliases = work.reshape_lineages(view.messages, groups, plans) if work else {}
                self.tool_results.reshape_records(view.messages, groups, replay=True)
                if work:
                    work.reshapes.update(aliases)
            elif applied_until <= edit_index:
                # The groups were found in this layout, and the view has not changed since. An
                # overridden phase is handed what it always was.
                known = (
                    {"layout": view.record_layout}
                    if view.record_layout is not None
                    and self._stock_phases()
                    and "consolidate_records" not in vars(self.tool_results)
                    else {}
                )
                self.tool_results.consolidate_records(
                    view.messages,
                    groups,
                    edit.text,
                    replay=True,
                    keys=view.key_cache,
                    lineage=edit.sources.split(":")[1] if edit.sources.startswith("v2:") else None,
                    **known,
                )
            view.invalidate()
            if view is not base:
                if view.summary_preview is not None:
                    view.summary_preview.replay_summaries(
                        view.messages,
                        restore_held_sources=True,
                        invalid_summary_ids=view.invalid_summary_ids,
                        cache=view.summary_cache,
                        skip_summary_ids={
                            message.message_id
                            for message, _ in view.deferred
                            if message.message_id is not None
                        },
                    )
                view.restore_later()
                self._walk_counts[WalkCount.UNANCHORED] += view.unanchored
                if view.summary_preview is not None:
                    view.summary_preview.replay_summaries(
                        view.messages,
                        restore_held_sources=True,
                        invalid_summary_ids=view.invalid_summary_ids,
                        cache=view.summary_cache,
                    )
                messages[:] = view.messages
                if view.summary_preview is not None:
                    self.user_turns.accept_replay_preview(messages, view.summary_preview)
                restored_view = True
            base.invalidate()
            candidates.clear()
            restored_summaries.clear()
            changed = True
        if restored_view:
            self.user_turns.replay_summaries(messages, invalid_summary_ids=base.invalid_summary_ids)
            # Still inside the replay call, so its group fingerprints serve this lookup too.
            self._keep_shedding(
                messages,
                group_lookup=ReplayView(messages, key_cache=base.key_cache).shed_lookup()
                if self._shed_groups
                else None,
            )
        if entered is not None:
            moved = self._keep_dropped(messages) or moved
            changed = changed or (moved and entered != [_is_excluded(m) for m in messages])
        return None if required_outputs else changed

    def _stored_records(
        self, messages: list[Message], carried: CarriedView
    ) -> StoredRecords | None:
        if (
            self._pass_handed is None
            or not self._record_order
            or self._host_strategies
            or self._supersede_key is not None
            or self._background is not None
            or self._written_records
            or self._shed_groups
            or self._dropped_records
            or self._restored_records
            or self.tool_results.rewrite_result_text is not None
            or self.tool_results.tokenizer is not self.tokenizer
            or structural_counter(self.tokenizer) is not None
        ):
            return None
        summaries = self.user_turns.replay_summary_ids(carried.view)
        stored = prepare_stored_records(
            messages,
            self._pass_handed,
            carried,
            self._record_order,
            self._shed_ids,
            summaries,
            self.tool_results,
            self._round_policy(),
            self._budget,
        )
        if stored is not None:
            self.user_turns.accept_replayed_summary(messages, summaries[0])
        return stored

    def _finish_stored_records(self, messages: list[Message], stored: StoredRecords) -> bool:
        """Merge only after the record and user phases have seen the unmerged records."""
        view = ReplayView(messages[stored.start : stored.end])
        self._rekeyed.clear()
        match = self._match_record_edit(view, self._record_order[1])
        if match is None or match[0] is not view:
            self._forget_rekeyed()
            return False
        groups = match[1]
        if not self._replay_independent_merges(view, 1, groups, require_all=True):
            self._forget_rekeyed()
            return False
        stored.commit(messages, view.messages, int(groups[-1]["end_index"]) + 1)
        return included_token_count(messages) <= self._budget

    def _replay_independent_merges(
        self,
        view: ReplayView,
        start: int,
        groups: list[dict[str, Any]],
        *,
        require_all: bool = False,
        stop: int | None = None,
    ) -> int:
        """Commit consecutive independent merges on one staged view, or return zero.

        ``stop`` is the journal position the run ends before: the next one a dropped record is
        dropped or put back before, which the walk does on the list between two edits.

        A merge writes lineage, never a reshaped call's identity. It cannot create another
        match for a window made solely of reshaped calls, or change a later disjoint window.
        A recovered exclusion, held output or different prerequisite needs its own view.
        """
        eligible = view.record_groups.get(False)
        if (
            eligible is None
            or start + 1 == len(self._record_order)
            or not self._stock_phases()
            or "consolidate_records" in vars(self.tool_results)
            or structural_counter(self.tool_results.tokenizer) is not None
        ):
            return 0
        merges: list[tuple[list[dict[str, Any]], list[Message]]] = []
        found: list[tuple[RecordEdit, list[dict[str, Any]]]] = []
        end = -1
        end_of_run = len(self._record_order) if stop is None else min(stop, len(self._record_order))
        for index in range(start, end_of_run):
            edit = self._record_order[index]
            lineage = source_key_lineage(edit.sources)
            if (
                not isinstance(edit.text, str)
                or not lineage
                or edit.summaries
                or edit.shed_ids
                or edit.shed_groups
            ):
                break
            if index != start:
                # The first was compared and counted by the walk that found its window.
                self._walk_counts[WalkCount.TRIED] += 1
                self._batch_compared.add(index)
                match = match_edit(
                    view.messages,
                    eligible,
                    edit,
                    message_keys=view.message_keys,
                    key_cache=view.key_cache,
                    windows=view.windows,
                    kind=False,
                )
                if match is None:
                    break
                groups = match
            if groups[0]["start_index"] <= end or not all(
                group["start_index"] == group["end_index"]
                and _preserved_reshape(view.messages[int(group["start_index"])])
                for group in groups
            ):
                break
            end = groups[-1]["end_index"]
            merges.append((groups, merged_record_messages(edit.text, lineage)))
            found.append((edit, groups))
        if len(merges) < 2 or (require_all and start + len(merges) != len(self._record_order)):
            return 0
        for edit, groups in found:
            self._keep_window(view, edit, groups)
        self.tool_results._apply_merges(  # pyright: ignore[reportPrivateUsage]
            view.messages, merges, active_record_groups(view.messages), {}, view.key_cache
        )
        self._walk_counts[WalkCount.MATCHED] += len(merges) - 1
        return start + len(merges)

    @staticmethod
    def _owned_record_exclusions(messages: list[Message]) -> set[int]:
        return {
            index
            for index, message in enumerate(messages)
            if _is_excluded(message)
            and message.additional_properties.get(EXCLUDE_REASON_KEY) == CONSOLIDATE_EXCLUDE_REASON
            and not is_host_excluded(message)
            and not _record_has_external_hold(message)
        }

    def _match_record_edit(
        self, view: ReplayView, edit: RecordEdit
    ) -> tuple[ReplayView, list[dict[str, Any]]] | None:
        groups_for = (
            reshapeable_record_groups if edit.text is None else consolidatable_record_groups
        )
        reshape = edit.text is None
        self._compared_released = False
        if not reshape:
            groups = self._mergeable_groups(view)
        elif (groups := view.record_groups.get(True)) is None:
            groups = view.record_groups[True] = groups_for(view.messages, replay=True)
        matched = match_edit(
            view.messages,
            groups,
            edit,
            message_keys=view.message_keys,
            key_cache=view.key_cache,
            windows=view.windows,
            kind=reshape,
        )
        if matched is None:
            matched = match_members(view, groups, edit, reshape)
            if matched is not None:
                self._walk_counts[WalkCount.REKEYED] += 1
                self._rekeyed.append(edit)
        if matched is not None:
            self._keep_window(view, edit, matched)
            return view, matched
        if view.owned_exclusions is None:
            view.owned_exclusions = self._owned_record_exclusions(view.messages)
        owned = view.owned_exclusions
        if not owned or not edit.members:
            return None
        members = set(edit.members)
        # The member skip in _replay_record_candidates is sound only while this refusal holds.
        if view.record_replacements and not any(
            not _is_excluded(message) and view.message_key(index) in members
            for index, message in enumerate(view.messages)
        ):
            return None
        self._walk_counts[WalkCount.RECOVERED] += 1
        candidate = view.fork()
        released = False
        for index in owned:
            message = candidate.messages[index]
            set_excluded(message, excluded=False)
            candidate.message_keys.pop(index, None)
            if candidate.message_key(index) in members:
                released = True
            else:
                set_excluded(message, excluded=True)
                candidate.message_keys.pop(index, None)
        if not released:
            return None
        self._compared_released = True
        annotate_message_groups(candidate.messages)
        # Not by its records here: another edit may have excluded the ones put back.
        matched = match_edit(
            candidate.messages,
            groups_for(candidate.messages, replay=True),
            edit,
            message_keys=candidate.message_keys,
            key_cache=candidate.key_cache,
        )
        if matched is None:
            return None
        self._keep_window(candidate, edit, matched)
        return candidate, matched

    @staticmethod
    def _mergeable_groups(view: ReplayView) -> list[dict[str, Any]]:
        """The groups a merge may be put back on, keeping the record layout read for them."""
        groups = view.record_groups.get(False)
        if groups is None:
            groups, recalls, active = _consolidatable_record_groups(view.messages, replay=True)
            view.record_groups[False] = groups
            view.record_layout = recalls, active
        return groups

    @staticmethod
    def _keep_window(view: ReplayView, edit: RecordEdit, groups: list[dict[str, Any]]) -> None:
        """Give an edit matched by its source key the window key later replays find it by.

        An edit accepted before windows were kept has none. The list it has just been found
        on holds its window as it was accepted, so the key read here is the one it would
        have been given then, and a result edited between its records later no longer loses it.
        """
        if edit.window is None:
            edit.window = window_key(
                view.messages, groups, keys=view.key_cache, sources=edit.sources
            )

    @staticmethod
    def _available_record_members(base: ReplayView) -> set[str]:
        """Bound members a candidate can include before partial record-exclusion recovery.

        Candidate staging can release shed and user-summary exclusions, but never record
        exclusions: neither a record a merge replaced nor one an over-budget pass dropped,
        which only the walk itself puts back, on the list. Newly inserted user summaries and
        shed notes cannot be record members.
        """
        if base.available_members is None:
            base.available_members = set()
            for index, message in enumerate(base.messages):
                if not _is_excluded(message):
                    base.available_members.add(base.message_key(index, retain=False))
                elif message.additional_properties.get(EXCLUDE_REASON_KEY) not in (
                    CONSOLIDATE_EXCLUDE_REASON,
                    RECORD_DROP_EXCLUDE_REASON,
                ):
                    base.available_members.add(_included_key(base, message))
        return base.available_members

    def _possible_record_members(self, base: ReplayView) -> set[str]:
        """Bound the members any candidate of ``base`` can include, record exclusions released.

        :meth:`_available_record_members` and, for the exclusions :meth:`_match_record_edit`
        can release on a fork, each excluded record's fingerprint as included. A dropped
        record is in neither: no copy releases it, so an edit that needs one is ruled out.
        """
        if base.possible_members is None:
            base.possible_members = set(self._available_record_members(base))
            for message in base.messages:
                if (
                    _is_excluded(message)
                    and message.additional_properties.get(EXCLUDE_REASON_KEY)
                    == CONSOLIDATE_EXCLUDE_REASON
                ):
                    base.possible_members.add(_included_key(base, message))
        return base.possible_members

    @staticmethod
    def _member_positions(base: ReplayView) -> dict[str, list[int]]:
        """Where each member :meth:`_possible_record_members` allows stands."""
        if base.member_positions is None:
            base.member_positions = {}
            for index, message in enumerate(base.messages):
                if not _is_excluded(message):
                    key = base.message_key(index, retain=False)
                elif (
                    message.additional_properties.get(EXCLUDE_REASON_KEY)
                    == RECORD_DROP_EXCLUDE_REASON
                ):
                    continue
                else:
                    key = _included_key(base, message)
                base.member_positions.setdefault(key, []).append(index)
        return base.member_positions

    def _record_stands_between(
        self, base: ReplayView, edit: RecordEdit, record_indices: set[int]
    ) -> bool:
        """Whether a record that is not one of a merge's stands between the merge's own.

        A window is a run of mergeable records with nothing else mergeable among them, and no
        candidate of ``base`` takes an included record off the list but the held outputs in
        ``record_indices``. So the merge cannot be found, and no copy is needed to tell. False
        where that is not certain: a member that stands in two places or none, or a record
        between them that is excluded in part or that a merge may not take.
        """
        if len(edit.members) < 2:
            return False
        standing_at = self._member_positions(base)
        own: set[int] = set()
        for member in edit.members:
            standing = [
                index for index in standing_at.get(member, ()) if index not in record_indices
            ]
            if len(standing) != 1:
                return False
            own.update(standing)
        first, last = min(own), max(own)
        # Reading the records costs a grouping of the list, so only where one can be there.
        if not any(
            index not in own
            and index not in record_indices
            and not _is_excluded(base.messages[index])
            and _may_be_record(base.messages[index])
            for index in range(first, last)
        ):
            return False
        groups = self._mergeable_groups(base)
        return any(
            first < group["start_index"]
            and group["end_index"] < last
            and all(
                index not in own
                and index not in record_indices
                and not _is_excluded(base.messages[index])
                for index in range(group["start_index"], group["end_index"] + 1)
            )
            for group in groups
        )

    def _index_record_replacements(self, base: ReplayView) -> RecordReplayIndex:
        messages = base.messages
        held = [
            (index, message)
            for index, message in enumerate(messages)
            if replacement_identity(message) is not None
        ]
        if not held:
            return RecordReplayIndex(held, set(), {}, {}, -1)
        known = {
            (STANDS_IN_KEY, _call_identity(message, position))
            for message in messages
            for position, content in enumerate(message.contents)
            if content.type == "function_call" and content.name == RECALL_TOOL_NAME
        }
        merges: dict[tuple[str, str], tuple[int, Message]] = {}
        last_reshape = max(
            (index for index, edit in enumerate(self._record_order) if edit.text is None),
            default=-1,
        )
        for index, edit in enumerate(self._record_order):
            if edit.text is not None and edit.sources.startswith("v2:"):
                for replacement in merged_record_messages(edit.text, edit.sources.split(":")[1]):
                    identity = (LINEAGE_KEY, replacement.additional_properties[LINEAGE_KEY])
                    known.add(identity)
                    merges[identity] = (index, replacement)
        return RecordReplayIndex(held, known, None, merges, last_reshape)

    def _index_reshape_replacements(self, base: ReplayView) -> dict[tuple[str, str], Message]:
        """Build the written record each model-made record of ``base`` reshapes into."""
        source_view = base
        owned = self._owned_record_exclusions(base.messages)
        if owned:
            self._walk_counts[WalkCount.INDEXED] += 1
            source_view = base.fork()
            for index in owned:
                set_excluded(source_view.messages[index], excluded=False)
            annotate_message_groups(source_view.messages)
        reshapes: dict[tuple[str, str], Message] = {}
        for _, replacement in reshape_replacements(
            source_view.messages, reshapeable_record_groups(source_view.messages, replay=True)
        ):
            identity = replacement_identity(replacement)
            if identity is not None:
                reshapes[identity] = replacement
        return reshapes

    def _held_record_replacements(self, base: ReplayView, edit_index: int) -> set[int] | None:
        if base.record_index is None:
            base.record_index = self._index_record_replacements(base)
        indexed = base.record_index
        if not indexed.held:
            return set()
        expected: dict[tuple[str, str], Message] = {}
        if edit_index <= indexed.last_reshape:
            if indexed.reshapes is None:
                indexed.reshapes = self._index_reshape_replacements(base)
            expected.update(indexed.reshapes)
        expected.update(
            (identity, replacement)
            for identity, (index, replacement) in indexed.merges.items()
            if index >= edit_index
        )
        expected_texts = {message.text for message in expected.values()}
        indices: set[int] = set()
        seen: set[tuple[str, str]] = set()
        for index, message in indexed.held:
            identity = replacement_identity(message)
            replacement = expected.get(identity) if identity is not None else None
            if replacement is None:
                if identity not in indexed.known and message.text in expected_texts:
                    return None
                continue
            if (
                identity in seen
                or not _is_written_record(message)
                or _record_has_external_hold(message)
                or not base.matches_replacement(index, replacement)
                or (
                    _is_excluded(message)
                    # A dropped output is still this edit's: the drop is put back after it.
                    and message.additional_properties.get(EXCLUDE_REASON_KEY)
                    not in (CONSOLIDATE_EXCLUDE_REASON, RECORD_DROP_EXCLUDE_REASON)
                )
            ):
                return None
            assert identity is not None
            seen.add(identity)
            indices.add(index)
        return indices

    @staticmethod
    def _record_replacement_plans(
        view: ReplayView, edit: RecordEdit, groups: list[dict[str, Any]]
    ) -> list[tuple[dict[str, Any], Message]]:
        if edit.text is None:
            return reshape_replacements(view.messages, groups)
        return [
            (groups[-1], record)
            for record in merged_record_messages(edit.text, edit.sources.split(":")[1])
        ]

    @staticmethod
    def _record_replacement_positions(
        view: ReplayView, plans: list[tuple[dict[str, Any], Message]]
    ) -> bool:
        if not view.record_replacements:
            return True
        following = {id(message): after for message, after in view.deferred}
        # Sibling outputs share an insertion point and must also agree in relative order.
        if len(plans) > 1:
            order = {replacement_identity(record): index for index, (_, record) in enumerate(plans)}
            held = [
                order[identity]
                for message, _ in view.deferred
                if id(message) in view.record_replacements
                and (identity := replacement_identity(message)) in order
            ]
            if held != sorted(held):
                return False
        for group, replacement in plans:
            for message, after in view.deferred:
                if id(message) not in view.record_replacements or (
                    replacement_identity(message) != replacement_identity(replacement)
                ):
                    continue
                while after is not None and id(after) in following:
                    after = following[id(after)]
                end = int(group["end_index"]) + 1
                while end < len(view.messages) and (
                    view.messages[end].message_id in view.restored_summary_ids
                    and (after is None or view.messages[end].message_id != after.message_id)
                ):
                    end += 1
                next_message = view.messages[end] if end < len(view.messages) else None
                if after is not next_message and (
                    after is None
                    or next_message is None
                    or not after.message_id
                    or after.message_id != next_message.message_id
                ):
                    return False
        return True

    def _replay_staging(
        self, base: ReplayView, edit: RecordEdit, record_indices: set[int]
    ) -> tuple[set[str], list[int], set[int]] | None:
        """What a copy of ``base`` has to undo for ``edit``, or None where ``base`` serves as is.

        The user sources to release, the shed messages to include again, and the later
        summaries and notes to set aside.
        """
        user_exclusions = self.user_turns.replay_source_exclusions(base.messages, edit.summaries)
        later_summaries = set(self.user_turns.replay_summary_ids(base.messages)) - set(
            edit.summaries
        )
        later_shed = self._shed_ids - set(edit.shed_ids)
        if self._shed_groups:
            lookup = base.shed_lookup()
            for key in self._shed_groups - set(edit.shed_groups):
                later_shed.update(lookup.get(key, set()))
        shed_indices = [
            index
            for index, message in enumerate(base.messages)
            if message.message_id in later_shed
            and not is_host_excluded(message)
            and _is_excluded(message)
            and message.additional_properties.get(EXCLUDE_REASON_KEY) == EXCLUDE_REASON
        ]
        later_indices = {
            index
            for index, message in enumerate(base.messages)
            if message.message_id in later_summaries
            or (
                _is_marker(message)
                and bool(sources := _summary_source_ids(message))
                and set(sources) <= later_shed
            )
        }
        prerequisite_sources = {
            source
            for message in base.messages
            if message.message_id in edit.summaries
            for source in _summary_source_ids(message)
        }
        missing_exclusions = any(
            message.message_id in prerequisite_sources and not _is_excluded(message)
            for message in base.messages
        )
        missing_summaries = set(edit.summaries) - {message.message_id for message in base.messages}
        if (
            not user_exclusions
            and not shed_indices
            and not later_indices
            and not missing_exclusions
            and not missing_summaries
            and not record_indices
        ):
            return None
        return user_exclusions, shed_indices, later_indices

    def _record_replay_view(
        self, base: ReplayView, edit: RecordEdit, record_indices: set[int]
    ) -> ReplayView:
        """Undo later owned exclusions on copies; the source certificate still authorizes edits."""
        staging = self._replay_staging(base, edit, record_indices)
        if staging is None:
            return base
        user_exclusions, shed_indices, later_indices = staging
        invalid_summaries = (
            self.user_turns.invalid_replay_summaries(base.messages, cache=base.summary_cache)
            | base.invalid_summary_ids
        )
        bindings = base.bindings.fork()
        with bindings.capture():
            messages = [replay_copy(message) for message in base.messages]
        for message in messages:
            message.additional_properties = dict(message.additional_properties)
            annotation = message.additional_properties.get(GROUP_ANNOTATION_KEY)
            if isinstance(annotation, dict):
                message.additional_properties[GROUP_ANNOTATION_KEY] = dict(
                    cast(dict[str, Any], annotation)
                )
        originals = [(message, dict(message.additional_properties)) for message in messages]
        _release_user_sources(messages, user_exclusions)
        for index in shed_indices:
            messages[index].additional_properties.pop(EXCLUDE_REASON_KEY, None)
            set_excluded(messages[index], excluded=False)
        exclusions = [
            (message, properties)
            for message, properties in originals
            if properties.get(EXCLUDED_KEY) and not _is_excluded(message)
        ]
        staged_indices = later_indices | record_indices
        staged_record_ids = {id(messages[index]) for index in record_indices}
        deferred = [
            (messages[index], messages[index + 1] if index + 1 < len(messages) else None)
            for index in sorted(staged_indices)
        ]
        past_notes: dict[int, Message] = {}
        for index in staged_indices:
            note = index + 1
            while (
                note + 1 < len(messages)
                and note not in staged_indices
                and _is_marker(messages[note])
            ):
                past_notes[id(messages[note])] = messages[note + 1]
                note += 1
        messages[:] = [
            message for index, message in enumerate(messages) if index not in staged_indices
        ]
        if staged_indices:
            annotate_message_groups(messages)
        preview = copy(self.user_turns)
        held_summary_ids = {message.message_id for message in messages}
        summary_cache = base.summary_cache.fork()
        with bindings.capture():
            restored = preview.replay_summaries(
                messages,
                summary_ids=edit.summaries,
                restore_held_sources=True,
                invalid_summary_ids=invalid_summaries,
                cache=summary_cache,
            ).changed
        return ReplayView(
            messages,
            summary_cache=summary_cache,
            bindings=bindings,
            shed_groups=base.shed_groups if not staged_indices and not restored else None,
            exclusions=exclusions,
            deferred=deferred,
            past_notes=past_notes,
            summary_preview=preview,
            invalid_summary_ids=invalid_summaries,
            record_replacements=staged_record_ids,
            restored_summary_ids={
                message.message_id
                for message in messages
                if message.message_id is not None and message.message_id not in held_summary_ids
            },
            key_cache=base.key_cache,
        )

    def _keep_records(self, messages: list[Message]) -> bool:
        """Replace every run of records the chain has already replaced, as it did.

        The earliest run first, and at one start the longest. A batch merge need not start at the
        oldest record, so any start is tried; an entry from a legacy snapshot, which has no
        source count, only at the oldest, as it was taken.

        By transcript only. Replaying accepted windows exactly is the entry points' work:
        :meth:`_keep_decisions` does it before calling this, and one replay is a fixpoint, so
        another here would walk every accepted edit to change nothing. After a merge the chain
        has just accepted, a kept replacement of the new record is found here by its transcript,
        under the reasoning-prefix guard the merge itself was accepted under.
        """
        changed = False
        # A history handed without its merges takes every one of them here when the exact
        # replay matches none. Nothing between two of them rewrites a message in place, so
        # the fingerprints, group keys and token counts of one are the next one's too.
        keys = MessageKeyCache()
        # A record's head, by its body: the same records are read on every round.
        heads: dict[str, str] = {}
        while self._kept_records:
            groups = consolidatable_record_groups(messages)
            source_counts = {count for _, count in self._kept_records}
            counted = sorted((count for count in source_counts if count is not None), reverse=True)
            # Legacy snapshots need a search until their source counts have been learned.
            legacy = range(len(groups), 0, -1) if None in source_counts else counted
            bodies = record_bodies(messages, groups)
            # The length of any run of them, without reading the run.
            lengths = list(accumulate((len(body) for body in bodies), initial=0))
            shapes = {
                (kept.head, count, kept.chars) for (_, count), kept in self._kept_records.items()
            }
            kept_heads = {head for head, _, _ in shapes}
            found = None
            for start in range(len(groups)):
                # Every kept run opens with its first record's first line, which skips most
                # starts, and has its count and length, which skips most runs from the rest.
                body = bodies[start]
                head = heads.get(body)
                if head is None:
                    head = heads[body] = _head(_numbered_records([body]))
                if head not in kept_heads:
                    continue
                for count in legacy if start == 0 else counted:
                    if not 1 <= count <= len(groups) - start:
                        continue
                    chars = lengths[start + count] - lengths[start] + _numbering_chars(count)
                    if (head, count, chars) not in shapes and (
                        start or (head, None, chars) not in shapes
                    ):
                        continue
                    run = groups[start : start + count]
                    transcript = _transcript(messages, run, bodies=bodies[start : start + count])
                    key = (_digest(transcript), count)
                    kept = self._kept_records.get(key)
                    if kept is None and start == 0:
                        kept = self._kept_records.pop((key[0], None), None)
                        if kept is not None:
                            self._kept_records[key] = kept
                    if kept is not None:
                        found = (run, kept.text)
                        break
                if found is not None:
                    break
            if found is None:
                break
            edit = self._record_edit(messages, found[0], found[1], keys=keys)
            self.tool_results.consolidate_records(messages, *found, keys=keys)
            if edit is not None and edit not in self._record_order:
                self._record_order.append(edit)
            changed = True
        return changed

    def _annotate_messages(self, messages: list[Message]) -> None:
        if self._background_records is not None and messages is self._background_records.messages:
            self._background_records.annotate(self.tokenizer)
        else:
            annotate_message_groups(messages)
            annotate_token_counts(messages, tokenizer=self.tokenizer)

    def _over_budget_mark(self) -> int:
        """Return the included tokens an over-budget step works down to once it edits."""
        return int(self._budget * self._over_budget_target)

    def _over(self, messages: list[Message]) -> bool:
        """Return whether the prompt, as it now stands, is over the input budget."""
        self._annotate_messages(messages)
        return included_token_count(messages) > self._budget

    def _target(self, messages: list[Message], start: _ChainStart) -> int:
        """Return the included tokens the chain is working down to on this pass.

        The budget until the chain has edited anything -- until then the prompt is over the
        budget and every step runs whatever the target is -- and after that the lower of the
        budget and the chain's starting size less :attr:`chain_gain_fraction` of the tokens
        behind its earliest edit so far. Re-read before every step, because a later step may
        edit earlier than any before it and so raise what the firing has to remove.
        """
        behind = start.tokens_behind_first_edit(messages)
        if behind is None or not self.chain_gain_fraction:
            return self._budget
        return min(self._budget, start.tokens - ceil(self.chain_gain_fraction * behind))

    def _short_of_target(self, messages: list[Message], start: _ChainStart) -> bool:
        """Return whether the prompt, as it now stands, is over the chain's target."""
        self._annotate_messages(messages)
        return included_token_count(messages) > self._target(messages, start)

    async def _fall_back(self, messages: list[Message], start: _ChainStart) -> bool:
        """Step d: the record half's fallback, shedding down to the target, and remembered.

        Handed the target as its ceiling. Its own first shed may be the chain's earliest edit,
        which moves the target lower; it is then run again against the new one, up to
        :data:`_MAX_FALLBACK_ROUNDS` times in all, and only while each round both shed something
        and moved the target. What it shed is remembered by message id for
        :meth:`_keep_decisions`.
        """
        changed = False
        for _ in range(_MAX_FALLBACK_ROUNDS):
            ceiling = self._target(messages, start)
            included = [message for message in messages if not _is_excluded(message)]
            shed = await self.tool_results.fall_back_after_record(messages, ceiling=ceiling)
            self._shed_ids.update(
                message.message_id
                for message in included
                if message.message_id
                and durable_message_id(message.message_id)
                and _is_excluded(message)
                and message.additional_properties.get(EXCLUDE_REASON_KEY) == EXCLUDE_REASON
            )
            changed = shed or changed
            if not shed or self._target(messages, start) >= ceiling:
                break
        return changed

    def _reshape_records(
        self, messages: list[Message], *, replay: bool = False, walked: bool = False
    ) -> bool:
        """Rewrite each model-made record as a written record holding the same payload, losslessly.

        A record the model made is paid twice, once in the recall call's arguments and again in
        its result; the written form (:func:`~._toolsummary.build_record_message`) carries it
        once, and is the form a merge would write anyway. No summarizer is asked and no value
        can be lost: the payload after the record's framing moves byte for byte, whitespace
        included (:func:`~._toolsummary.reshapeable_record_groups`). A record whose
        span holds unrelated content or active-turn reasoning, whose result carries metadata
        or non-text items, or whose result this model call carried in is left as it is.
        Reasoning attached only to completed-turn records leaves with their whole groups in one
        batch, so later retained reasoning never sees its prefix edited. Merges spare the same
        protected spans.

        **Only when the chain fires, not whenever the written form is cheaper.** A reshape
        rewrites the prompt from the record it replaces. Inside a firing it is one more edit the
        firing's target is measured from, so the firing goes on until it has removed its share of
        what that edit re-bills -- the rule every other step answers to -- and the merge it
        precedes edits at the same record. Reshaping each record as soon as it could be would
        break the cache once per record, on prompts that fit. Replay across retained reasoning
        requires the complete accepted batch and its exact identified source window. Legacy
        payload-only decisions remain subject to the current reasoning guards.

        Args:
            messages: The conversation, mutated in place.

        Keyword Args:
            replay: Reshape only records an earlier pass reshaped.
            walked: A walk of every accepted edit has just left this list as it found it,
                so the accepted reshapes are not walked again.

        Returns:
            True if any record was reshaped.
        """
        changed = (
            self._replay_record_edits(messages, reshape_only=True)
            if replay and not walked
            else False
        )
        groups = reshapeable_record_groups(messages)
        digests = [_digest(payload) for payload in reshape_payloads(messages, groups)]
        chosen = [
            (group, digest)
            for group, digest in zip(groups, digests, strict=True)
            if not replay or digest in self._reshaped
        ]
        if not chosen:
            return changed
        selected = [group for group, _ in chosen]
        edit = self._record_edit(messages, selected, None)
        work = self._background
        aliases = work.reshape_lineages(messages, selected) if work else {}
        try:
            self.tool_results.reshape_records(messages, selected)
        except ValueError:
            if not replay:
                raise
            return changed
        if work:
            work.reshapes.update(aliases)
        if edit is not None and edit not in self._record_order:
            self._record_order.append(edit)
        if not replay:
            self._records_reshaped += len(chosen)
            self._reshaped.update(digest for _, digest in chosen)
        return True

    async def _merge_batches(
        self, messages: list[Message], start: _ChainStart | None, share: float | None
    ) -> bool:
        """Merge the oldest records in batches while they exceed ``share`` or the prompt its target.

        Batches are taken oldest first and do not overlap, each the longest run of whole records
        whose request fits :meth:`_record_request_limit`, so a batch the summarizer can answer
        whole replaces a few records rather than all of them. The history is read once, and
        again only after a merge changes it; passing a record over moves on to the next.
        An interrupted batch expansion retains its fitting pair for the next sweep.
        An interrupted sweep resumes its position while the record layout, prompt and cap stand.
        A changed merge prompt invalidates cached batch searches too.
        Pending smaller batches resume before a new sweep and retain their split depth.
        Without a share, pending work resumes before the single input-bounded merge.

        Single-record fit results persist while their record, prompt and cap stand unchanged.
        A record whose own request exceeds the cap is passed over without a search from it. One
        whose two-record request does not fit is searched over longer runs, since token counts
        need not grow with text, until a run counts past ``run_past_limit_factor`` times the
        cap. What a search from a record found -- its batch, or how far it
        got with nothing fitting -- is remembered with a digest of the records that decided it,
        and a later sweep takes that batch, or resumes the search past those records, while
        they stand unchanged: an appended record is tried without searching again what was
        searched, and a changed one, or one appended where the end of the records decided the
        answer, has the search start afresh. The search spends at most
        :data:`_MAX_BATCH_PROBES` prefixes a sweep and a remembered batch costs none, so a run of
        refused batches longer than one sweep can search does not hold every later sweep short
        of the batches after it. A batch already refused on the same records is passed over
        too, and stays as it is until it changes; a refusal is remembered, logged at WARNING with
        counts and never values while the records exceed their share, and the sweep goes on to
        the next batch. A summarizer that fails ends the sweep, since the next batch would be
        asked of it too, and a record a batch writes is not merged again on the same pass.

        Returns:
            True if any batch was merged.
        """
        self._merge_sweep_complete = False
        self._merge_sweep_skipped_rewrite = False
        bound = None if share is None else int(self._budget * share)
        limit = self._record_request_limit()
        prompt_digest = _digest(self.merge_prompt)
        if self._search_prompt != prompt_digest:
            self._searched.clear()
            self._search_prompt = prompt_digest
        handled: set[int] = set()
        # Exclusion can replace message instances; keep cache identities alive for this sweep.
        seen_messages = {id(message): message for message in messages}
        bodies: dict[int, str] = {}
        digests: dict[int, str] = {}
        runs: list[int] = [0]
        powers: list[int] = [1]
        # Per record, where the run a batch from it may take ends (``merge_same_tool_first``).
        ends: list[int] = []
        # Per record, where its side of the turn boundary ends: a limit, never a preference.
        sides: list[int] = []
        probes = 0
        changed = False

        def last(group: dict[str, Any]) -> int:
            return id(messages[int(group["end_index"])])

        def render(prefix: list[dict[str, Any]]) -> str:
            nonlocal probes
            self._check_chain_deadline()
            probes += 1
            if probes > _MAX_BATCH_PROBES:
                raise _BatchProbesSpent
            return _numbered_records([bodies[last(group)] for group in prefix])

        def survey() -> tuple[list[dict[str, Any]], int, bool]:
            observed = record_merge_observer.get() is not None
            exclusions: dict[str, int] = {}
            groups, _, active = _consolidatable_record_groups(messages, exclusions=exclusions)
            if self._background_records is not None:
                # The snapshot left out what was not eligible when it was taken.
                exclusions.update(self._background_records.exclusions)
            if guarded := exclusions.get(REASONING_PREFIX_EXCLUSION, 0):
                self._merge_event("guard_excluded", records=guarded)
            missing = [group for group in groups if last(group) not in bodies]
            if missing:
                for group, body in zip(missing, record_bodies(messages, missing), strict=True):
                    bodies[last(group)] = body
                    digests[last(group)] = _digest(body)
            runs[:] = [0]
            for group in groups:
                value = int(digests[last(group)], 16)
                runs.append((runs[-1] * _RUN_BASE + value) % _RUN_MODULUS)
            while len(powers) <= len(groups):
                powers.append(powers[-1] * _RUN_BASE % _RUN_MODULUS)
            earlier = earlier_turn_records(messages, groups)
            sides[:] = [earlier if index < earlier else len(groups) for index in range(len(groups))]
            ends[:] = (
                _same_tool_segment_ends(covered_tools(messages, groups, active))
                if self.merge_same_tool_first
                else [len(groups)] * len(groups)
            )
            ends[:] = [min(end, side) for end, side in zip(ends, sides, strict=True)]
            inputs = {(prompt_digest, digests[last(group)], limit) for group in groups}
            self._record_input_fits = {
                key: fits for key, fits in self._record_input_fits.items() if key in inputs
            }
            held = self._record_tokens(messages)
            over = (
                (bound is not None and held > bound)
                or (start is not None and self._short_of_target(messages, start))
                or (bound is None and start is None)
            )
            if observed:
                self._merge_event(
                    "survey",
                    details=exclusions,
                    prompt_tokens=included_token_count(messages),
                    budget=self._budget,
                    target=self._target(messages, start) if start is not None else "none",
                    record_tokens=held,
                    record_limit=bound if bound is not None else "none",
                    request_limit=limit,
                    records=len(groups) + sum(exclusions.values()),
                    eligible=len(groups),
                    pressure=int(over),
                )
            return groups, held, over

        def size(run: list[dict[str, Any]]) -> int:
            return summary_input_tokens(self.merge_prompt, render(run), tokenizer=self.tokenizer)

        factor = self.run_past_limit_factor

        def past_limit(tokens: int) -> bool:
            return factor is not None and tokens > limit * factor

        def chain(first: int, count: int) -> str:
            run = (runs[first + count] - runs[first] * powers[count]) % _RUN_MODULUS
            return format(run, "x")

        def remember(
            first: int,
            covered: int,
            batch: int = 0,
            *,
            ended: bool = False,
            past_limit: float | None = None,
        ) -> None:
            key = (digests[last(groups[first])], limit)
            self._searched[key] = _Searched(
                covered, chain(first, covered), batch, ended, past_limit
            )

        async def search(first: int) -> list[dict[str, Any]]:
            """Return the batch from ``first``, resuming a search of the same records."""
            remaining = len(groups) - first
            checked = 1
            known = self._searched.get((digests[last(groups[first])], limit))
            if (
                known is not None
                and known.covered <= remaining
                and (not known.ended or known.covered == remaining)
                and chain(first, known.covered) == known.records
            ):
                if known.batch:
                    return groups[first : first + known.batch]
                if (
                    known.past_limit is not None
                    and factor is not None
                    and factor <= known.past_limit
                ):
                    return []
                checked = known.covered
            if checked < 2:
                pair = await off_loop(size, groups[first : first + 2])
                if pair <= limit:
                    remember(first, 2, 2)
                    batch, extent = await async_bounded_prefix_extent(
                        groups[first:],
                        render=render,
                        prompt=self.merge_prompt,
                        tokenizer=self.tokenizer,
                        limit=limit,
                        min_items=2,
                        cooperative=self._record_answer_ready is not None,
                    )
                    if extent is None:
                        remember(first, remaining, len(batch), ended=True)
                    else:
                        remember(first, extent, len(batch))
                    return batch
                checked = 2
                if past_limit(pair):
                    remember(first, checked, past_limit=factor)
                    return []
            # Token counts need not grow with text, so a longer run may fit where two do not.
            for count in range(checked + 1, remaining + 1):
                if self._record_answer_ready is not None:
                    await asyncio.sleep(0)
                try:
                    tokens = await off_loop(size, groups[first : first + count])
                except (_BatchProbesSpent, _ChainTimeSpent):
                    remember(first, checked)
                    raise
                if tokens <= limit:
                    remember(first, count, count)
                    return groups[first : first + count]
                checked = count
                if past_limit(tokens):
                    remember(first, checked, past_limit=factor)
                    return []
            remember(first, checked)
            return []

        async def capped(batch: list[dict[str, Any]]) -> list[dict[str, Any]]:
            """``batch`` cut to ``record_merge_max_records``; empty if the cut does not fit."""
            cap = self.record_merge_max_records
            if cap is None or len(batch) <= cap:
                return batch
            batch = batch[:cap]
            # A shorter run need not fit where a longer one did.
            return batch if await off_loop(size, batch) <= limit else []

        def pending_batch(
            selected: set[int],
        ) -> tuple[_PendingMerge, list[dict[str, Any]]] | None:
            matches: list[tuple[int, _PendingMerge]] = []
            cap = self.record_merge_max_records
            for pending in self._pending_merges:
                if (
                    pending.prompt != prompt_digest
                    or pending.limit != limit
                    or pending.depth > self.record_merge_split_depth
                    or (cap is not None and pending.count > cap)
                ):
                    continue
                for first in range(len(groups) - pending.count + 1):
                    if chain(first, pending.count) == pending.records:
                        # One saved before batches stopped at the turn boundary can cross it:
                        # dropped, so fresh selection takes each side apart.
                        if first + pending.count <= sides[first]:
                            matches.append((first, pending))
                        break
            self._pending_merges = [pending for _, pending in matches]
            matches = [
                (first, pending)
                for first, pending in matches
                if not any(
                    last(group) in selected for group in groups[first : first + pending.count]
                )
            ]
            if not matches:
                return None
            first, pending = min(matches, key=lambda match: (match[0], -match[1].depth))
            return pending, groups[first : first + pending.count]

        groups, _, over = await off_loop(survey)
        resumed = False
        while over and (selected := await off_loop(pending_batch, set())) is not None:
            if self._record_answer_ready is not None:
                await asyncio.sleep(0)
            self._check_chain_deadline()
            pending, batch = selected
            transcript = await off_loop(_numbered_records, [bodies[last(group)] for group in batch])
            if not await off_loop(
                fits_summary_input,
                self.merge_prompt,
                transcript,
                tokenizer=self.tokenizer,
                limit=limit,
            ):
                self._pending_merges.remove(pending)
                continue
            resumed = True
            pending_wave = [pending]
            batches = [(batch, transcript, pending.depth)]
            selected_ids = {last(group) for group in batch}
            while len(batches) < self._summary_parallelism():
                next_pending = await off_loop(pending_batch, selected_ids)
                if next_pending is None:
                    break
                item, child = next_pending
                selected_ids.update(last(group) for group in child)
                body = await off_loop(_numbered_records, [bodies[last(group)] for group in child])
                if not await off_loop(
                    fits_summary_input,
                    self.merge_prompt,
                    body,
                    tokenizer=self.tokenizer,
                    limit=limit,
                ):
                    self._pending_merges.remove(item)
                    continue
                pending_wave.append(item)
                batches.append((child, body, item.depth))
            if len(batches) == 1:
                merged, failed = await self._merge_batch(
                    messages, batch, transcript=transcript, depth=pending.depth
                )
            else:
                merged, failed = await self._merge_parallel_batches(messages, batches)
            changed = merged or changed
            if failed:
                return changed
            for item in pending_wave:
                if item in self._pending_merges:
                    self._pending_merges.remove(item)
            if merged:
                groups, _, over = await off_loop(survey)
                renew_background_budget()
        if resumed:
            self._batch_resume = None
            return changed
        if share is None:
            if not over:
                return False
            # One side of the turn boundary: the earlier turns' records when two or more stand
            # there, else the current turn's.
            earlier = sides[0] if sides else 0
            groups = groups[:earlier] if earlier >= 2 else groups[earlier:]
            groups, _ = await async_bounded_prefix_extent(
                groups[: self.record_merge_max_records],
                render=lambda prefix: _numbered_records([bodies[last(group)] for group in prefix]),
                prompt=self.merge_prompt,
                tokenizer=self.tokenizer,
                limit=limit,
                min_items=2,
                cooperative=self._record_answer_ready is not None,
            )
            if len(groups) < 2:
                return False
            changed, _ = await self._merge_batch(
                messages, groups, transcript=await off_loop(_transcript, messages, groups)
            )
            return changed
        layout = prompt_digest, limit, len(groups), chain(0, len(groups))
        cursor = 0
        if self._batch_resume is not None and self._batch_resume[:4] == layout:
            cursor = self._batch_resume[4]
        self._batch_resume = None
        batches: list[tuple[list[dict[str, Any]], str, int]] = []
        # The first batch the same-tool runs cut below two records, for a sweep that merges none.
        across: list[dict[str, Any]] | None = None
        exhausted = False
        interrupted = False
        while over:
            if self._record_answer_ready is not None:
                await asyncio.sleep(0)
            while cursor < len(groups) and last(groups[cursor]) in handled:
                cursor += 1
            if len(groups) - cursor < 2:
                self._batch_resume = None
                exhausted = True
            if not exhausted:
                if not batches:
                    self._batch_resume = (*layout, cursor)
                self._check_chain_deadline()
                oldest = last(groups[cursor])
                key = prompt_digest, digests[oldest], limit
                if key not in self._record_input_fits:
                    self._record_input_fits[key] = await off_loop(
                        lambda: fits_summary_input(
                            self.merge_prompt,
                            _numbered_records([bodies[oldest]]),
                            tokenizer=self.tokenizer,
                            limit=limit,
                        )
                    )
                if not self._record_input_fits[key]:
                    self._merge_event("single_over_limit")
                    handled.add(oldest)
                    continue
                try:
                    batch = await capped(await search(cursor))
                    run = ends[cursor] - cursor
                    if len(batch) > run:
                        # Across same-tool runs at most, never across the turn boundary.
                        side = sides[cursor] - cursor
                        found = batch[:side]
                        if len(found) < len(batch) and (
                            len(found) < 2 or await off_loop(size, found) > limit
                        ):
                            found = []
                        batch = batch[:run] if run >= 2 else []
                        # A shorter run need not fit where a longer one did.
                        if batch and await off_loop(size, batch) > limit:
                            batch = []
                        if not batch and across is None and found:
                            across = found
                except _BatchProbesSpent:
                    interrupted = True
                    self._merge_event("search_limit", remaining=len(groups) - cursor)
                    logger.info(
                        "Compaction stopped looking for record batches after %d prefixes; "
                        "%d records were left unsearched.",
                        _MAX_BATCH_PROBES,
                        len(groups) - cursor,
                    )
                    exhausted = True
                else:
                    if len(batch) < 2:
                        self._merge_event("no_fitting_batch")
                        handled.add(oldest)
                        continue
                    handled.update(last(group) for group in batch)
                    transcript = await off_loop(
                        _numbered_records, [bodies[last(group)] for group in batch]
                    )
                    batches.append((batch, transcript, 0))
                    if len(batches) < self._summary_parallelism():
                        continue
            if not batches and across is not None and not changed:
                # Same-tool runs are a preference: when no batch within them merges, the first
                # batch across them the search found is taken rather than none.
                transcript = await off_loop(
                    _numbered_records, [bodies[last(group)] for group in across]
                )
                batches.append((across, transcript, 0))
                across = None
            if not batches:
                break
            seen_messages.update((id(message), message) for message in messages)
            if len(batches) == 1:
                batch, transcript, _ = batches[0]
                merged, failed = await self._merge_batch(messages, batch, transcript=transcript)
            else:
                merged, failed = await self._merge_parallel_batches(messages, batches)
            batches.clear()
            if merged:
                fresh = {
                    id(message): message for message in messages if id(message) not in seen_messages
                }
                handled.update(fresh)
                seen_messages.update(fresh)
                changed = True
                across = None
                groups, _, over = await off_loop(survey)
                renew_background_budget()
                layout = prompt_digest, limit, len(groups), chain(0, len(groups))
                self._batch_resume = None
                cursor = 0
            if failed:
                # A rate-limited or unstarted batch must be considered on the next sweep.
                self._batch_resume = None
                interrupted = True
                break
            if exhausted:
                break
        # Kept only while its start record stands, so it stays one entry a record.
        starts = {(digests[last(group)], limit) for group in groups}
        self._searched = {key: found for key, found in self._searched.items() if key in starts}
        self._merge_sweep_complete = (
            exhausted and not interrupted and not changed and not self._merge_sweep_skipped_rewrite
        )
        return changed

    def _summary_parallelism(self) -> int:
        limiter = self.user_turns.summary_limiter
        if limiter is None:
            return 1
        return limiter.configure_request(
            self.user_turns.max_summary_input_tokens,
            {} if self.user_turns._summary_options_disabled else self.user_turns.summary_options,  # pyright: ignore[reportPrivateUsage]
        )

    def _merge_timed_out(self, request: _RecordRequest) -> bool:
        # chain_seconds only limits admission. Retained requests have their own timeout.
        seconds = self.user_turns.summary_timeout_seconds or _RETAINED_MERGE_SECONDS
        return self._timed_out_merges.get(request.refusal, 0) >= seconds

    async def _merge_parallel_batches(
        self,
        messages: list[Message],
        batches: list[tuple[list[dict[str, Any]], str, int]],
    ) -> tuple[bool, _MergeStop | None]:
        """Ask independently, then validate sources and apply answers in selection order."""
        prompt = self.merge_prompt
        sources = [source_key(messages, groups) for groups, _, _ in batches]
        if any(source is None for source in sources):
            # Object identities reattach sequential batches without authorizing persisted replay.
            identities = [
                {id(messages[int(group["end_index"])]) for group in groups}
                for groups, _, _ in batches
            ]
            changed = False
            for (_, body, depth), expected in zip(batches, identities, strict=True):
                if self.merge_prompt != prompt:
                    break
                groups = await off_loop(_expected_record_groups, messages, expected)
                if (
                    len(groups) != len(expected)
                    or await off_loop(_transcript, messages, groups) != body
                ):
                    continue
                merged, failed = await self._merge_batch(
                    messages, groups, transcript=body, depth=depth
                )
                changed = merged or changed
                if failed:
                    return changed, failed
            return changed, None
        # A batch not asked here reaches ``_merge_batch`` without an answer, to be split there.
        requests = [
            await off_loop(self._merge_request, messages, groups, body, prompt)
            for groups, body, _ in batches
        ]
        overflows = [
            await off_loop(self._merge_answer_overflow, body, len(groups))
            if request.part_limit is None
            else None
            for (groups, body, _), request in zip(batches, requests, strict=True)
        ]
        tasks = [
            asyncio.create_task(self._ask_records(messages, groups, prompt, body, "merge", request))
            if not request.stale
            and request.refusal not in self._refused_merges
            and not self._merge_timed_out(request)
            and overflow is None
            else None
            for (groups, body, _), overflow, request in zip(
                batches, overflows, requests, strict=True
            )
        ]
        active = [task for task in tasks if task is not None]
        changed = False
        stopped: _ChainTimeSpent | PartitionPaused | None = None
        rate_limited = False
        try:
            await asyncio.gather(*active, return_exceptions=True)
            for (original, body, depth), expected, task, overflow, request in zip(
                batches, sources, tasks, overflows, requests, strict=True
            ):
                answer = None
                if task is not None:
                    try:
                        answer = task.result()
                    except PromptJudgmentRefused:
                        return changed, "failed"
                    except SummaryRateLimited:
                        rate_limited = True
                        continue
                    except (_ChainTimeSpent, PartitionPaused) as error:
                        stopped = error
                        continue
                    if answer is None:
                        if self._background_requests and self._background_requests.closed:
                            stopped = _RunFinished()
                            continue
                        if self._chain_expired():
                            stopped = _ChainTimeSpent()
                            continue
                        return changed, "failed"
                if expected is None or self.merge_prompt != prompt:
                    continue
                standing = await off_loop(consolidatable_record_groups, messages)
                groups = await off_loop(
                    _first_batch_with_sources, messages, standing, len(original), expected
                )
                if groups is None:
                    continue
                try:
                    merged, failed = await self._merge_batch(
                        messages,
                        groups,
                        transcript=body,
                        depth=depth,
                        answer=answer,
                        room_checked=True,
                        overflow=overflow,
                        request=request,
                    )
                except (_ChainTimeSpent, PartitionPaused) as error:
                    stopped = error
                    continue
                changed = merged or changed
                if failed == "failed":
                    return changed, failed
                rate_limited = rate_limited or failed == "rate_limited"
            if stopped is not None:
                raise stopped
            return changed, "rate_limited" if rate_limited else None
        finally:
            for task in active:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*active, return_exceptions=True)

    async def _merge_batch(
        self,
        messages: list[Message],
        groups: list[dict[str, Any]],
        *,
        transcript: str,
        depth: int = 0,
        answer: _RecordAnswer | None = None,
        room_checked: bool = False,
        overflow: _AnswerOverflow | None = None,
        request: _RecordRequest | None = None,
    ) -> tuple[bool, _MergeStop | None]:
        """Merge a batch or its smaller halves; return progress and any reason to stop asking.

        A batch whose required values cannot fit the answer budget is not asked, and is split
        as a truncated answer would have it split. ``room_checked`` says the caller made that
        check, with ``overflow`` its result. Unfinished smaller batches are retained
        independently of their parent.
        """
        if answer is None:
            self._check_chain_deadline()
        self._merge_event("batch_selected", records=len(groups), depth=depth)
        if self._record_answer_ready is not None and source_key(messages, groups) is None:
            # Background answers need durable sources to be applied by the foreground.
            self._merge_event("batch_skipped", reason="sources_not_durable")
            return False, None
        if request is None:
            request = await off_loop(
                self._merge_request, messages, groups, transcript, self.merge_prompt
            )
        if request.stale:
            self._merge_sweep_skipped_rewrite = True
            self._merge_event("batch_skipped", reason="rewrite")
            return False, None
        key = request.refusal
        checked, overflow = overflow, None
        if key in self._refused_merges:
            self._merge_event("batch_skipped", reason="previous_refusal")
            self._record_merges_skipped += 1
        elif answer is None and self._merge_timed_out(request):
            self._merge_event("batch_skipped", reason="previous_timeout")
            self._record_merges_skipped += 1
            return False, None
        elif (
            answer is None
            and request.part_limit is None
            and (
                overflow := checked
                if room_checked
                else await off_loop(self._merge_answer_overflow, transcript, len(groups))
            )
        ):
            self._merge_event("batch_skipped", reason=_SKIP_NO_ANSWER_ROOM)
            self._record_merges_skipped += 1
            logger.info(
                "Compaction did not ask to merge a batch of %d records: its required values "
                "cannot fit the answer budget; values_total=%d required=%d required_tokens=%d "
                "answer_tokens=%d.",
                len(groups),
                *overflow,
            )
        else:
            outcome = await self._consolidate(
                messages,
                groups,
                prompt=self.merge_prompt,
                transcript=transcript,
                answer=answer,
                remember_lossy=True,
                request=request,
            )
            if outcome == "failed" or outcome == "rate_limited":
                return False, outcome
            if outcome == "skipped":
                return False, None
            if outcome == "accepted":
                self._records_merged += 1
                return True, None
            self._record_merges_rejected += 1
            self._refused_merges.add(key)
            if outcome in {"lossy", "incomplete"}:
                self._split_merges.add(key)
        if (
            (overflow is None and key not in self._split_merges)
            or depth >= self.record_merge_split_depth
            or len(groups) < 3
        ):
            return False, None
        midpoint = len(groups) // 2
        changed = False
        children = groups[:midpoint], groups[midpoint:]
        identities = [
            {id(messages[int(group["end_index"])]) for group in child} for child in children
        ]
        queued: list[_PendingMerge] = []
        for child in children:
            records = 0
            for body in await off_loop(record_bodies, messages, child):
                records = (records * _RUN_BASE + int(_digest(body), 16)) % _RUN_MODULUS
            pending = _PendingMerge(
                len(child),
                format(records, "x"),
                depth + 1,
                _digest(self.merge_prompt),
                self._record_request_limit(),
            )
            queued.append(pending)
            if len(child) >= 2 and pending not in self._pending_merges:
                self._pending_merges.append(pending)
        if self._summary_parallelism() > 1:

            def fitting() -> list[tuple[list[dict[str, Any]], str, int]]:
                return [
                    (child, _transcript(messages, child), depth + 1)
                    for child in children
                    if len(child) >= 2
                    and fits_summary_input(
                        self.merge_prompt,
                        _transcript(messages, child),
                        tokenizer=self.tokenizer,
                        limit=self._record_request_limit(),
                    )
                ]

            batches = await off_loop(fitting)
            changed, failed = await self._merge_parallel_batches(messages, batches)
            if not failed:
                for pending in queued:
                    if pending in self._pending_merges:
                        self._pending_merges.remove(pending)
            return changed, failed
        for child, expected, pending in zip(children, identities, queued, strict=True):
            self._check_chain_deadline()
            if len(child) < 2:
                continue
            if changed:
                child = await off_loop(_expected_record_groups, messages, expected)
                if len(child) != len(expected):
                    if pending in self._pending_merges:
                        self._pending_merges.remove(pending)
                    continue
            child_transcript = await off_loop(_transcript, messages, child)
            if not await off_loop(
                fits_summary_input,
                self.merge_prompt,
                child_transcript,
                tokenizer=self.tokenizer,
                limit=self._record_request_limit(),
            ):
                if pending in self._pending_merges:
                    self._pending_merges.remove(pending)
                continue
            merged, failed = await self._merge_batch(
                messages, child, transcript=child_transcript, depth=depth + 1
            )
            changed = merged or changed
            if failed:
                return changed, failed
            if pending in self._pending_merges:
                self._pending_merges.remove(pending)
        return changed, None

    def _record_tokens(self, messages: list[Message]) -> int:
        """Return the included tokens of every record still being sent."""
        self._annotate_messages(messages)
        held = self._background_records.held_tokens if self._background_records is not None else 0
        return held + included_token_count(
            [
                message
                for group in active_record_groups(messages)
                for message in messages[group["start_index"] : group["end_index"] + 1]
            ]
        )

    def _record_request_limit(self) -> int:
        """Return the tokens one record merge or rewrite request may hold.

        ``record_request_input_tokens`` when set, never more than ``max_summary_input_tokens``.
        Otherwise, with a record share, the lesser of ``max_summary_input_tokens`` and an active
        ``summary_options.max_tokens`` cap. Reasoning also consumes the output allowance,
        so this limits batch size without promising an untruncated answer.
        """
        limit = self.user_turns.max_summary_input_tokens
        if self.record_request_input_tokens is not None:
            return min(limit, self.record_request_input_tokens)
        if self.record_budget_share is None:
            return limit
        cap = self._record_output_cap()
        return limit if cap is None else min(limit, cap)

    def _budgeted_prompt(self, prompt: str, request_tokens: int) -> str | None:
        """``prompt`` with :func:`record_answer_budget` for the request's cap, or None for none.

        None when the budget is switched off, the request has no cap, or the sentence would push
        the request over ``max_summary_input_tokens``: the plain request, ``request_tokens``, was
        checked against that ceiling, and it then goes out without the sentence rather than not
        at all. A request counts the sum of its messages, so only the two prompts are measured
        here, not the transcript again. Kept apart from the batch search, which sizes and
        remembers batches by the plain prompt.
        """
        cap = self._record_output_cap()
        if not self.state_record_budget or cap is None:
            return None
        budgeted = prompt + record_answer_budget(cap)
        added = summary_input_tokens(budgeted, "", tokenizer=self.tokenizer) - summary_input_tokens(
            prompt, "", tokenizer=self.tokenizer
        )
        fits = request_tokens + added <= self.user_turns.max_summary_input_tokens
        return budgeted if fits else None

    def _sent_request(
        self,
        prompt: str,
        transcript: str,
        request_tokens: int,
        values: frozenset[str] | None = None,
    ) -> tuple[str, str | None, str]:
        """The prompt a record request goes out with, its form for a request with an output cap
        (None for none), and the transcript."""
        if values is not None and (listed := self._listed_request(prompt, transcript, values)):
            return listed
        return prompt, self._budgeted_prompt(prompt, request_tokens), transcript

    def _listed_request(
        self, prompt: str, transcript: str, values: frozenset[str]
    ) -> tuple[str, str | None, str] | None:
        """A merge request with ``values`` listed behind the records, as :meth:`_sent_request`
        returns it, or None when it goes out without them.

        Counted whole, since a tokenizer need not count joined text as the sum of its parts, and
        in both forms: a retry without options is sent the prompt without its cap.
        """
        if not values:
            return None
        cap = self._record_output_cap() if self.state_record_budget else None
        plain = prompt + RECORD_VALUES_INSTRUCTION
        capped = (
            None if cap is None else prompt + record_answer_budget(cap) + RECORD_VALUES_INSTRUCTION
        )
        body = transcript + _values_list(values)
        tokens = summary_input_tokens(plain, body, tokenizer=self.tokenizer)
        if capped is not None:
            # A request counts the sum of its messages, so only the prompts are measured again.
            added = summary_input_tokens(capped, "", tokenizer=self.tokenizer)
            added -= summary_input_tokens(plain, "", tokenizer=self.tokenizer)
            tokens += max(added, 0)
        return (plain, capped, body) if tokens <= self.user_turns.max_summary_input_tokens else None

    def _record_output_cap(self) -> int | None:
        """The ``max_tokens`` a summarizer request is sent with now, or None when it has none.

        None too once the options are retired after a failure, since the request then goes out
        without them.
        """
        options = (
            {}
            if self.user_turns._summary_options_disabled  # pyright: ignore[reportPrivateUsage]
            else self.user_turns.summary_options
        )
        cap = options.get("max_tokens")
        if isinstance(cap, bool) or not isinstance(cap, int) or cap <= 0:
            return None
        return cap

    def _merge_answer_overflow(self, transcript: str, records: int) -> _AnswerOverflow | None:
        """Return values, required values, their tokens and the answer budget, if over it.

        The required values are the shortest ones, written once each with a space between, and
        that text is counted whole, as an answer carries them: a value counted alone can cost
        more than it does among others. Read from the batch's own transcript, whose numbering
        is left out, so the check reads no history. None for a request without an output cap.
        """
        cap = self._record_output_cap()
        if cap is None:
            return None
        self._sync_merge_coverage()
        numbering = {str(number) for number in range(1, records + 1)}
        values = _distinctive_tokens(transcript) - numbering
        required = self._merge_coverage.required(len(values))
        shortest = " ".join(sorted(values, key=len)[:required])
        tokens = self.tokenizer.count_tokens(shortest) if shortest else 0
        budget = _record_answer_tokens(cap)
        return (len(values), required, tokens, budget) if tokens > budget else None

    async def _merge_records(
        self, messages: list[Message], start: _ChainStart | None = None
    ) -> bool:
        """Step a: merge the oldest records that fit, when at least two fit.

        Only records :func:`~._toolsummary.consolidatable_record_groups` offers: a record whose
        result this model call carried in waits for the next pass, and is not counted towards the
        two.

        **Not asked again on records it was refused on.** A refused merge leaves the records as
        they were, and if step c is refused too they are still as they were when the prompt next
        goes over the budget -- possibly passes later, long after the request was made. The same
        records give the same transcript and source count, and a merge refused on that pair is
        skipped. Changing either makes the merge eligible again.

        **In batches, with a record budget.** With :attr:`record_budget_share` set, the records
        are merged in bounded batches -- :meth:`_merge_batches` -- while the prompt is short of
        its target or the records exceed their share, rather than in one request of every record
        that fits ``max_summary_input_tokens``, which a summarizer whose answer is capped below
        that cannot answer without dropping values. Without it, one such merge while the prompt is
        short of its target. Without ``start`` there is no target, only the share.
        """
        await off_loop(self._refresh_merge_coverage, messages)
        changed = await self._merge_batches(messages, start, self.record_budget_share)
        await off_loop(self._refresh_merge_coverage, messages)
        # Worker histories cannot decide whether the foreground still needs a lower bar.
        if (
            not self._merge_coverage.adaptive
            or self._record_answer_ready is not None
            or not self._merge_sweep_complete
        ):
            return changed
        return await self._relax_merge_coverage(messages) or changed

    def _merge_sweep_key(
        self, messages: list[Message], records: BackgroundRecords | None = None
    ) -> str | None:
        """What a completed sweep covered: its eligible records and the coverage policy.

        Over a background projection, ``records`` names each record by its own lineage. A
        projected record's id also carries the excluded reasoning after it, which must not void a
        completed sweep, as it would not a ready answer (#3001); a record the worker wrote has
        no lineage of its own, and such a sweep has no key.
        """
        groups = consolidatable_record_groups(messages)
        if not groups:
            return None
        if records is None:
            sources = source_lineage(messages, groups)
        else:
            identities = [
                records.identities.get(id(messages[int(group["end_index"])])) for group in groups
            ]
            sources = (
                None
                if any(identity is None for identity in identities)
                else _digest(json.dumps([identity[0] for identity in identities if identity]))
            )
        if sources is None:
            return None
        self._sync_merge_coverage()
        coverage = self._merge_coverage
        return _digest(
            json.dumps(
                [
                    sources,
                    coverage.prompt,
                    coverage.start,
                    coverage.floor,
                    coverage.step,
                    coverage.current,
                    self.record_merge_split_depth,
                    self._record_request_limit(),
                    self._record_output_cap(),
                ]
            )
        )

    async def _apply_completed_merge_sweep(
        self,
        messages: list[Message],
        worker: ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
        *,
        captured_guarded: bool | None = None,
    ) -> bool:
        def sweep_key() -> str | None:
            # As the worker saw it: its snapshot's guard, then the guard its sweep ended under.
            with _guard_as(captured_guarded):
                records = BackgroundRecords.capture(messages)
            with _guard_as(worker._completed_merge_sweep_guarded):
                return self._merge_sweep_key(records.messages, records)

        if worker._completed_merge_sweep is None or worker._completed_merge_sweep != await off_loop(
            sweep_key
        ):
            return False
        return await self._relax_merge_coverage(messages)

    async def _relax_merge_coverage(self, messages: list[Message]) -> bool:
        if not self._merge_coverage.adaptive:
            return False
        if await self._apply_lossy_merges(messages):
            await off_loop(self._refresh_merge_coverage, messages)
            return True
        changed = False
        while await off_loop(self._records_over_share, messages) and self._merge_coverage.adaptive:
            self._check_chain_deadline()
            if not self._merge_coverage.lower_to_next_answer():
                break
            if await self._apply_lossy_merges(messages):
                changed = True
                break
        await off_loop(self._refresh_merge_coverage, messages)
        return changed

    def _records_over_share(self, messages: list[Message]) -> bool:
        return self.record_budget_share is not None and self._record_tokens(messages) > int(
            self._budget * self.record_budget_share
        )

    def _lossy_merge_matches(
        self, messages: list[Message]
    ) -> list[tuple[list[dict[str, Any]], LossyMerge]]:
        # An answer judged with the guard lifted is matched with it lifted; others as the pass is.
        keys = MessageKeyCache()
        windows: dict[tuple[bool | None, int, str], list[dict[str, Any]] | None] = {}
        for guarded in {answer.guarded for answer in self._merge_coverage.answers}:
            with _lifted_if(guarded):
                groups = consolidatable_record_groups(messages)
            # Matched by the batch's own lineage, as a ready background answer is: excluded
            # reasoning after the batch moves its source key but not what the answer says. The
            # merge, when applied, records the history as it stands then (#3001).
            lineages: dict[int, set[str]] = {}
            for answer in self._merge_coverage.answers:
                lineage = source_key_lineage(answer.sources)
                if answer.guarded == guarded and lineage is not None:
                    lineages.setdefault(answer.count, set()).add(lineage)
            earlier = earlier_turn_records(messages, groups)
            for count, wanted_lineages in lineages.items():
                for first in range(len(groups) - count + 1):
                    if first < earlier < first + count:
                        # Remembered before batches stopped at the turn boundary.
                        continue
                    batch = groups[first : first + count]
                    lineage = source_lineage(messages, batch, keys=keys)
                    if lineage is not None and lineage in wanted_lineages:
                        key = guarded, count, lineage
                        windows[key] = None if key in windows else batch
        matches: list[tuple[list[dict[str, Any]], LossyMerge]] = []
        for answer in self._merge_coverage.answers:
            lineage = source_key_lineage(answer.sources)
            batch = (
                None if lineage is None else windows.get((answer.guarded, answer.count, lineage))
            )
            if batch is not None:
                matches.append((batch, answer))
        self._merge_coverage.answers = [answer for _, answer in matches]
        return sorted(matches, key=lambda item: (item[0][0]["start_index"], -item[1].count))

    def _sync_merge_coverage(self) -> None:
        coverage = self._merge_coverage
        start = self.tool_results.coverage_share if self._inherit_merge_coverage else coverage.start
        floor = start if self._inherit_merge_floor else coverage.floor
        if (start, floor) != (coverage.start, coverage.floor):
            self._merge_coverage = MergeCoverage(start, floor, coverage.step, coverage.cache_bytes)
        self._merge_coverage.bind(_digest(self.merge_prompt))

    def _refresh_merge_coverage(self, messages: list[Message]) -> None:
        self._sync_merge_coverage()
        if not self._merge_coverage.adaptive:
            return
        if not self._records_over_share(messages):
            self._merge_coverage.current = self._merge_coverage.start
        if self._merge_coverage.answers:
            self._lossy_merge_matches(messages)

    async def _apply_lossy_merges(self, messages: list[Message]) -> bool:
        changed = False
        while await off_loop(self._records_over_share, messages):
            self._check_chain_deadline()
            matches = await off_loop(self._lossy_merge_matches, messages)
            candidate = next(
                (
                    (groups, answer)
                    for groups, answer in matches
                    if answer.kept >= self._merge_coverage.required(answer.total)
                ),
                None,
            )
            if candidate is None:
                break
            groups, answer = candidate
            self._merge_coverage.answers.remove(answer)
            with _lifted_if(answer.guarded):
                outcome = await self._consolidate(
                    messages,
                    groups,
                    prompt=self.merge_prompt,
                    transcript=await off_loop(_transcript, messages, groups),
                    answer=_RecordAnswer(answer.text, prompt_policy=answer.prompt_policy),
                    remember_lossy=True,
                )
            # Scores from a snapshot are hints; consolidation rechecks every acceptance guard.
            if outcome == "accepted":
                self._records_merged += 1
                changed = True
            elif answer in self._merge_coverage.answers:
                self._merge_coverage.answers.remove(answer)
        return changed

    async def _merge_user_summaries(self, messages: list[Message]) -> bool:
        """Step b: fold the oldest user summaries that fit, when at least two fit."""
        with summary_request_admission(self._check_chain_deadline):
            outcome = await self.user_turns.fold_if_smaller(messages)
        if outcome == "folded":
            self._user_summaries_merged += 1
            return True
        if outcome == "rejected":
            self._user_merges_rejected += 1
        return False

    async def _rewrite_held_records(
        self, messages: list[Message], start: _ChainStart, deadline: float | None
    ) -> bool:
        """Rewrite records left to a background merge, on a pass nothing else brought into budget.

        Losing the worker's answer costs a summarizer request; the only steps left after this
        one drop whole records or refuse the call.
        """
        if (
            self._background is None
            or not self.harder_attempts
            or (deadline is not None and monotonic() >= deadline)
        ):
            return False
        changed = False
        kept = len(self._kept_records)
        first = 0
        token = self._chain_deadline.set(deadline)
        try:
            with _yielding_when(over_budget=True, policy=self.overflow_policy):
                while await off_loop(self._over, messages):
                    if await self._take_ready_answers(messages):
                        # The records moved. A refused batch ahead is remembered, not asked again.
                        changed, first = True, 0
                        continue
                    if (skip := await self._cannot_fit(messages, first=first)) is None:
                        changed, first = True, 0
                        continue
                    if skip:
                        break
                    found = await off_loop(self._next_held_batch, messages, first)
                    if found is None:
                        break
                    first, size, records = found
                    if not size:
                        first += 1
                        continue
                    changed = await self._rewrite_records(messages, start, first=first) or changed
                    if self._rewrites_interrupted:
                        first = 0
                        continue
                    if self._rewrites_stopped:
                        # The next batch would be asked of the same summarizer.
                        break
                    left = len(await off_loop(consolidatable_record_groups, messages))
                    first = max(first + 1, first + size - (records - left))
        except PartitionPaused:
            # The search is out of probes for this pass; what was accepted before it stands.
            pass
        except _ChainTimeSpent:
            self._note_chain_timeout()
        finally:
            self._chain_deadline.reset(token)
        return changed or kept != len(self._kept_records)

    def _next_held_batch(self, messages: list[Message], first: int) -> tuple[int, int, int] | None:
        """The next held record from ``first`` on, its batch's size and how many records there are.

        The batch starts at the held record, so unheld ones before it, whose rewrites this pass
        already had its chance at, cannot fill it. A record left out earlier in the pass counts
        though its worker has since refused it and holds nothing. The size is the smallest any
        attempt fits, so the next batch starts at the first record one of them did not reach; zero
        when none fits.
        """
        if self._background is None:
            return None
        held = self._background.held_records(messages)
        deferred = {id(message) for message in self._rewrites_deferred}
        groups = consolidatable_record_groups(messages)
        for index in range(first, len(groups)):
            end = int(groups[index]["end_index"])
            if end in held or id(messages[end]) in deferred:
                sizes = (
                    len(
                        self._bounded_records(
                            messages, self.rewrite_prompt(attempt), first=index, attempt=attempt
                        )[0]
                    )
                    for attempt in range(1, self.harder_attempts + 1)
                )
                return index, min((size for size in sizes if size), default=0), len(groups)
        return None

    def _merges_in_foreground(self) -> bool:
        return self._background is None or not self._background.defer_merges

    def _rewrite_starts(self, seconds: float | None) -> float:
        """How many waves of rewrite requests could start within ``seconds``, one after another.

        A rewrite is one request, or its parts in waves of as many as the limiter admits at once.
        Each wave takes at least as long as the fastest one answered this session. One is assumed
        before any was timed.
        """
        if seconds is None:
            return inf
        if self._fastest_rewrite is None:
            return 1
        return max(1, ceil(seconds / max(self._fastest_rewrite, _MIN_REWRITE_SECONDS)))

    def _rewrite_savings(
        self,
        messages: list[Message],
        groups: list[dict[str, Any]],
        sizes: list[int],
        *,
        share: float,
        starts: float,
        first: int | None,
        attempt: int,
    ) -> float:
        """The most ``starts`` waves of rewrite requests could save, each ``share`` of its records.

        :class:`~._rewrite_estimate.RewritePlay` plays :meth:`_rewrite_records` and
        :meth:`_rewrite_held_records` out on the records' sizes, from ``attempt`` of the batch
        they are at.
        """
        background = self._background
        held = frozenset[int]() if background is None else background.held_records(messages)
        deferred = {id(message) for message in self._rewrites_deferred}
        earlier = earlier_turn_records(messages, groups)
        bodies = record_bodies(messages, groups)
        ends = [int(group["end_index"]) for group in groups]
        prompts = [self.rewrite_prompt(number) for number in range(1, self.harder_attempts + 1)]
        policy = _digest(json.dumps(prompts))
        limit = self._record_request_limit()
        cap = self._record_output_cap()

        def chosen(batch: list[RewriteRecord]) -> list[int] | None:
            sources = [record.source for record in batch if record.source is not None]
            return sources if len(sources) == len(batch) else None

        def fits(run: list[RewriteRecord], number: int) -> bool:
            prompt = prompts[number - 1]
            if (sources := chosen(run)) is None:
                room = limit - summary_input_tokens(prompt, "", tokenizer=self.tokenizer)
                return sum(record.body for record in run) <= room
            transcript = _numbered_records([bodies[index] for index in sources])
            return fits_summary_input(prompt, transcript, tokenizer=self.tokenizer, limit=limit)

        def cost(batch: list[RewriteRecord], number: int) -> RewriteCost | None:
            part_limit = None if cap is None else _record_part_limit(cap)
            left: int | None = None
            parts = 1
            tokens = sum(record.body for record in batch)
            if (sources := chosen(batch)) is not None:
                texts = [bodies[index] for index in sources]
                request = self._record_request(
                    messages, [groups[index] for index in sources], _numbered_records(texts), policy
                )
                if self._refused_rewrites.get(
                    request.refusal, 0
                ) >= number or not self._rewrite_target_fits(texts, number, prompts[number - 1]):
                    return None
                part_limit = request.part_limit
                # A body sent in parts is sent once, however many records have it.
                distinct = {
                    bodies[index]: record.body for index, record in zip(sources, batch, strict=True)
                }
                tokens = sum(distinct.values())
                if part_limit is not None and self._partial_answers["rewrite"]:
                    # Only the partition itself tells whether an answered part still counts.
                    try:
                        transcripts, key = self._request_parts(
                            texts,
                            prompts[number - 1],
                            "rewrite",
                            request,
                            self._rewrite_wave_size,
                            remember=False,
                        )
                    except (PartitionPaused, _ChainTimeSpent):
                        pass
                    else:
                        if not transcripts:
                            return None
                        answered, _ = self._partial_answers["rewrite"].get(key or "", ((), False))
                        parts = len(transcripts)
                        left = parts - len(answered)
            if part_limit == 0:
                # No part can hold anything, so nothing would be sent.
                return None
            if part_limit is not None and left is None:
                # The fewest parts the partition could find.
                parts = max(1, ceil(tokens / part_limit))
            if self._fastest_rewrite is None:
                # Untimed, one rewrite is assumed, however many parts it has.
                return RewriteCost(1, parts)
            waves = max(1, ceil((parts if left is None else left) / self._rewrite_wave_size))
            return RewriteCost(waves, parts)

        play = RewritePlay(
            [
                RewriteRecord(
                    sent=sent,
                    body=self.tokenizer.count_tokens(body),
                    earlier=index < earlier,
                    held=end in held,
                    left_out=end in held or id(messages[end]) in deferred,
                    source=index,
                    spent=self._rewrite_spent(messages[end]),
                )
                for index, (sent, body, end) in enumerate(zip(sizes, bodies, ends, strict=True))
            ],
            attempts=self.harder_attempts,
            share=share,
            starts=starts,
            most=self.record_merge_max_records,
            fits=fits,
            cost=cost,
            reads=len(groups) * self.harder_attempts * _ESTIMATE_READS_PER_RECORD,
        )
        saved = play.run(first=first, attempt=attempt, held=background is not None)
        if saved is None:
            # Not known, so every record may have every attempt.
            return sum(sizes) * (1 - (1 - share) ** self.harder_attempts)
        return saved

    def _rewrite_spent(self, record: Message) -> int:
        """The last attempt this chain is done with for ``record``, or zero."""
        _, attempt = self._rewrites_asked.get(id(record), (record, 0))
        return attempt

    def _estimate_reachable(
        self,
        messages: list[Message],
        *,
        merges: bool,
        seconds: float | None,
        first: int | None = None,
        attempt: int = 1,
    ) -> int | None:
        """The most a chain's record answers could save, kept as reachable_savings.

        With ``merges``, every record the chain may hand over shrinks by the best share an
        accepted answer has saved this session. Rewrites count only the requests there is time to
        start in the ``seconds`` left (``None`` for no deadline), at the best share an accepted
        rewrite has saved or, before one, any answer. ``first`` is the record the held batches
        have reached, and ``attempt`` the next one on the current batch. ``None`` without an
        accepted answer to read a share off.
        """
        if self._best_record_shrink is None:
            return None
        self._annotate_messages(messages)
        share = (
            self._best_record_shrink
            if self._best_rewrite_shrink is None
            else self._best_rewrite_shrink
        )
        starts = self._rewrite_starts(seconds)
        # As the record work sees them: under "shed" it may edit in front of retained reasoning.
        with _yielding_when(over_budget=True, policy=self.overflow_policy):
            groups = consolidatable_record_groups(messages)
            sizes = [
                included_token_count(
                    messages[int(group["start_index"]) : int(group["end_index"]) + 1]
                )
                for group in groups
            ]
            if not merges:
                saved = (
                    self._rewrite_savings(
                        messages,
                        groups,
                        sizes,
                        share=share,
                        starts=starts,
                        first=first,
                        attempt=attempt,
                    )
                    if self.harder_attempts
                    else 0.0
                )
            else:
                # The batches the merges will leave are not known, only what one request may hold.
                saved = sum(sizes) * self._best_record_shrink
                if self._background is None:
                    starts = min(starts, self.harder_attempts)
                # A request is limited in the records' bodies, which take more in the prompt.
                framing = max(
                    (
                        sent / max(1, self.tokenizer.count_tokens(body))
                        for sent, body in zip(sizes, record_bodies(messages, groups), strict=True)
                    ),
                    default=1.0,
                )
                saved += min(
                    (sum(sizes) - saved) * (1 - (1 - share) ** self.harder_attempts),
                    starts * self._record_request_limit() * max(1.0, framing) * share,
                )
        # Rounded up: this is the most the work could save.
        self._reachable_savings = ceil(saved)
        return self._reachable_savings

    def _records_cannot_fit(
        self,
        messages: list[Message],
        *,
        merges: bool = False,
        first: int | None = None,
        attempt: int = 1,
    ) -> bool:
        """Whether the record answers left, at their best, would still leave the prompt over.

        ``merges`` counts a foreground merge before the rewrites; ``first`` and ``attempt`` are
        where those are, as in :meth:`_estimate_reachable`. Only under
        ``skip_record_work_that_cannot_fit``, and only with work left to skip. Read on
        the prompt and the time as they stand, so a fold that made room lets the rewrites run.
        """
        if not self._skip_unfittable or not (merges or self.harder_attempts):
            return False
        deadline = self._chain_deadline.get()
        reachable = self._estimate_reachable(
            messages,
            merges=merges,
            seconds=None if deadline is None else max(0.0, deadline - monotonic()),
            first=first,
            attempt=attempt,
        )
        if reachable is None:
            return False
        prompt = included_token_count(messages)
        if prompt - reachable <= self._budget:
            return False
        self._unfit_prompt = prompt
        return True

    async def _cannot_fit(
        self,
        messages: list[Message],
        *,
        merges: bool = False,
        first: int | None = None,
        attempt: int = 1,
    ) -> bool | None:
        """Whether to skip the record work left, or None once a ready answer changed the prompt.

        The estimate can take long enough for an answer to become ready, which may leave a gap
        the work can close, so the work is skipped only on an estimate with none behind it.
        """
        check = partial(
            self._records_cannot_fit, messages, merges=merges, first=first, attempt=attempt
        )
        # Read on the event loop, and again each time, as other stacks share the limiter.
        self._rewrite_wave_size = self._summary_parallelism()
        while await off_loop(check):
            taken = await self._take_ready_answers(messages)
            if taken:
                return None
            if taken is None:
                self._note_cannot_fit()
                return True
            self._rewrite_wave_size = self._summary_parallelism()
        return False

    def _note_cannot_fit(self) -> None:
        """Count a chain stopped by its estimate once, however many of its steps that skips."""
        if self._chain_stopped:
            return
        self._chain_stopped = True
        self._chain_stops_cannot_fit += 1
        reachable, prompt = self._reachable_savings or 0, self._unfit_prompt
        self._merge_event(
            "chain_stopped",
            reason="cannot_fit",
            prompt_tokens=prompt,
            reachable_tokens=reachable,
            budget=self._budget,
        )
        logger.info(
            "Compaction skipped record work: at its best it saves %d of the %d tokens over "
            "max_input_tokens=%s.",
            reachable,
            prompt - self._budget,
            self._budget,
        )

    def _note_chain_timeout(self) -> None:
        self._merge_event("deadline")
        self._chain_timeouts += 1
        logger.warning(
            "Compaction stopped starting last-resort summary work after %.3f seconds; "
            "completed reductions are retained and remaining batches stay eligible.",
            self.chain_seconds,
        )

    async def _rewrite_records(
        self, messages: list[Message], start: _ChainStart, *, first: int | None = None
    ) -> bool:
        """Step c: rewrite the record harder, up to :attr:`harder_attempts` times on this pass.

        The oldest whole records within both request limits are handed over. With several,
        a rewrite is a harder merge, and the prompt says so. Each attempt is judged against the
        records as they stand when it is made, so a kept attempt raises the bar for the next.
        A record whose result this model call carried in is not handed over, as step a does
        not merge it. Nor is one a background merge holds: see
        :meth:`_RecordMergeWork.held_records`. ``first`` has the batch start at that record
        instead, held or not.

        **A refusal forecloses its own attempt and every milder one, on that record, for the
        run under the same prompts.** Remembered by transcript, source count and the complete
        rewrite prompt sequence as the harshest attempt refused
        on it; an attempt at or below that is skipped rather than asked, and the loop goes on to
        the next attempt, and the chain to step d, exactly as after a refusal. The two directions
        are decided apart:

        - *Milder refused, harsher still open.* The pass that refuses attempt one goes straight on
          to attempt two, which is the escalation this step exists for, so a record is never
          written off on its milder refusal alone. It leaves a pass with one refused and two
          unanswered only when the summarizer failed on two, and a failure is not remembered: two
          is asked on the next pass, one is skipped.
        - *Harsher refused, milder foreclosed.* A refusal means the answer was not smaller, or
          smaller by less than :attr:`rewrite_gain_fraction` of what it replaced: told to keep
          every value and cut the rest to about a third, the summarizer cut next to nothing.
          Asking it to cut less is weaker pressure towards the same outcome. The case is common --
          attempt one kept, attempt two refused on the kept record -- and without this every such
          record would buy one more refusal on the next pass. A rewrite refused as lossy
          (:meth:`_keeps_values`) is foreclosed the same way: the milder attempt was asked first on
          this pass, so the record it would revisit is one the chain already had its chance at,
          and the record simply stands at its size until it changes.

        A new transcript or rewrite prompt sequence permits every attempt again. Multipart
        refusals also depend on the partition search mode, merge prompt and effective request limit.
        """
        changed = False
        prompts = [self.rewrite_prompt(attempt) for attempt in range(1, self.harder_attempts + 1)]
        if any(
            not isinstance(prompt, str) or not prompt.strip()  # pyright: ignore[reportUnnecessaryIsInstance]
            for prompt in prompts
        ):
            raise ValueError("rewrite_prompt must return a nonempty string for each attempt.")
        policy = _digest(json.dumps(prompts))
        self._rewrites_stopped = self._rewrites_interrupted = False
        #: What the last attempt wrote, or was refused on.
        handled: list[Message] = []
        for attempt, prompt in enumerate(prompts, 1):
            self._check_chain_deadline()
            if attempt > 1:
                if not self._short_of_target(messages, start):
                    break
                skip = await self._cannot_fit(messages, first=first, attempt=attempt)
                if skip is None:
                    self._rewrites_interrupted = True
                    self._rewrites_deferred.extend(handled)
                    return True
                if skip:
                    break
            work = self._background
            outcome: _Consolidation = "skipped"
            try:
                select = partial(
                    self._bounded_records, messages, prompt, first=first, attempt=attempt
                )
                if work is None:
                    groups, bodies = await off_loop(select)
                else:
                    groups, bodies = await off_loop(
                        work.reserve_rewrite, messages, select, held=first is not None
                    )
                if not groups:
                    continue
                transcript = await off_loop(_numbered_records, bodies)
                request = await off_loop(self._record_request, messages, groups, transcript, policy)
                key = request.refusal
                # A batch that starts with a record this chain asked about goes on from there.
                oldest = messages[int(groups[0]["end_index"])]
                if (
                    self._rewrite_spent(oldest) >= attempt
                    or self._refused_rewrites.get(key, 0) >= attempt
                    or not await off_loop(self._rewrite_target_fits, bodies, attempt, prompt)
                ):
                    self._record_rewrites_skipped += 1
                    continue
                before, answered = tuple(messages), self._rewrite_responses
                asked = await self._ask_rewrite(
                    messages, groups, attempt, prompt, transcript, request
                )
                if asked is None:
                    # The records moved: the caller chooses the next batch on what is left.
                    self._rewrites_interrupted = True
                    self._rewrites_deferred.extend(handled)
                    return True
                outcome = asked
            finally:
                if work is not None:
                    work.finish_rewrite(outcome == "accepted")
            if outcome == "accepted":
                changed = True
                known = {id(message) for message in before}
                handled = [message for message in messages if id(message) not in known]
                self._note_asked(self._rewrites_asked, handled, attempt)
            elif outcome in {"rejected", "lossy", "incomplete"}:
                self._record_rewrites_rejected += 1
                self._refused_rewrites[key] = max(self._refused_rewrites.get(key, 0), attempt)
                if self._rewrite_responses > answered:
                    handled = [messages[int(group["end_index"])] for group in groups]
                    self._note_asked(self._rewrites_refused, handled, attempt)
            elif outcome == "failed":
                self._rewrites_stopped = True
            elif outcome == "rate_limited":
                self._rewrites_stopped = True
                break
        return changed

    @staticmethod
    def _note_asked(
        asked: dict[int, tuple[Message, int]], records: list[Message], attempt: int
    ) -> None:
        for record in records:
            _, last = asked.get(id(record), (record, 0))
            asked[id(record)] = record, max(last, attempt)

    async def _ask_rewrite(
        self,
        messages: list[Message],
        groups: list[dict[str, Any]],
        attempt: int,
        prompt: str,
        transcript: str,
        request: _RecordRequest,
    ) -> _Consolidation | None:
        """Ask for one rewrite and time it, or return None once a ready answer moved the records.

        Ready answers are taken in last before the request, which can take a minute and rewrite
        the same records, and again when one arrives while it waits for the limiter.
        """
        taken = await self._take_ready_answers(messages)
        yields = True
        while not taken:
            started, answered, waves = monotonic(), self._rewrite_responses, self._rewrite_waves
            self._unsent_rewrite = [] if yields else None
            self._record_rewrites += 1
            try:
                with prompt_attempt(attempt):
                    outcome = await self._consolidate(
                        messages,
                        groups,
                        prompt=prompt,
                        transcript=transcript,
                        min_gain_fraction=self.rewrite_gain_fraction,
                        operation="rewrite",
                        request=request,
                    )
            except _AnswerReady:
                self._record_rewrites -= 1
                taken = await self._take_ready_answers(messages)
                # An answer that has to wait for the next pass does not hold this request.
                yields = taken is not None
                continue
            finally:
                self._unsent_rewrite = None
            # A batch refused before it was sent says nothing of the summarizer's speed.
            if self._rewrite_responses > answered and outcome not in {"failed", "rate_limited"}:
                took = (monotonic() - started) / max(1, self._rewrite_waves - waves)
                self._fastest_rewrite = min(took, self._fastest_rewrite or took)
            return outcome
        return None

    def _bounded_records(
        self, messages: list[Message], prompt: str, *, first: int | None = None, attempt: int = 1
    ) -> tuple[list[dict[str, Any]], list[str]]:
        groups = consolidatable_record_groups(messages)
        if first is not None:
            groups = groups[first:]
        elif self._background is not None and (held := self._background.held_records(messages)):
            # The oldest run of records no background merge holds, so the batch stays consecutive.
            free = [int(group["end_index"]) not in held for group in groups]
            self._rewrites_deferred.extend(
                messages[int(group["end_index"])]
                for group, is_free in zip(groups, free, strict=True)
                if not is_free
            )
            start = next((index for index, is_free in enumerate(free) if is_free), len(free))
            stop = next((i for i in range(start, len(free)) if not free[i]), len(free))
            groups = groups[start:stop]
        # The oldest record's side of the turn boundary, as a merge batch stays on one.
        earlier = earlier_turn_records(messages, groups)
        groups = (groups[:earlier] if earlier else groups)[: self.record_merge_max_records]
        # A record this attempt was already made on ends the batch, or it would be asked again.
        spent = (
            index
            for index, group in enumerate(groups)
            if index and self._rewrite_spent(messages[int(group["end_index"])]) >= attempt
        )
        groups = groups[: next(spent, len(groups))]
        bodies = record_bodies(messages, groups)
        batch = bounded_prefix(
            groups,
            render=lambda prefix: _numbered_records(bodies[: len(prefix)]),
            prompt=prompt,
            tokenizer=self.tokenizer,
            limit=self._record_request_limit(),
        )
        return batch, bodies[: len(batch)]

    def _rewrite_target_fits(self, bodies: list[str], attempt: int, prompt: str) -> bool:
        """A built-in multi-record target must fit the shortest required distinct values."""
        if len(bodies) == 1 or prompt != versioned_prompt(
            harder_record_prompt(attempt), self.user_turns.prompt_version
        ):
            return True
        self._sync_merge_coverage()
        values = _record_values(bodies)
        required = self._merge_coverage.required(len(values))
        lengths = sorted(map(len, values))
        minimum = sum(lengths[:required]) + max(0, required - 1)
        return 100 * minimum <= _rewrite_percent(attempt) * sum(map(len, bodies))

    @prompt_operation
    async def _consolidate(
        self,
        messages: list[Message],
        groups: list[dict[str, Any]],
        *,
        prompt: str,
        transcript: str,
        answer: _RecordAnswer | None = None,
        min_gain_fraction: float = 0.0,
        remember_lossy: bool = False,
        merge_phase: RecordMergePhase | None = None,
        prepared_sources: str | None = None,
        operation: RecordReduction = "merge",
        request: _RecordRequest | None = None,
    ) -> _Consolidation:
        """Replace ``groups`` once every answer part is available and the batch passes its checks.

        A replacement must be non-empty -- a
        summarizer that answers with nothing is a failure -- fewer tokens than the records it
        replaces, and it must keep their values (:meth:`_keeps_values`). Both sizes are measured in
        the form the replacement is inserted in: the
        candidate as built, and each replaced record rebuilt from its body the same way, rather
        than the replaced messages themselves. A record the model made carries its text twice,
        once in the call's arguments, and a candidate measured against that would come out at
        about half the size with its text unchanged -- see
        :func:`~._toolsummary.build_record_message`.

        Args:
            messages: The conversation, mutated in place when the replacement is kept.
            groups: The active records, oldest first.

        Keyword Args:
            prompt: What the summarizer is asked.
            transcript: ``groups`` as :func:`_transcript` numbers them.
            min_gain_fraction: Share of the replaced records' tokens the replacement must
                remove; an answer that keeps the values and removes less is refused though
                it is smaller. One that drops values is refused as lossy first, and counted.
            remember_lossy: Retain an eligible merge answer for adaptive acceptance.

        Returns:
            Whether it was kept, refused, unavailable, or its sources became ineligible.
        """
        sources = [
            message
            for group in groups
            for message in messages[group["start_index"] : group["end_index"] + 1]
        ]
        current = await source_guard(
            self,
            messages,
            groups,
            externally_preserved=_record_has_external_hold,
            matches_request=lambda: _transcript(messages, groups) == transcript,
        )
        merge = operation == "merge" and len(groups) >= 2
        if any(_record_has_external_hold(message) for message in sources):
            if merge:
                self._merge_event("answer_discarded", phase=merge_phase, reason="external_hold")
            return "skipped"
        self._sync_merge_coverage()
        cache_sources = (
            source_key(messages, groups)
            if self._merge_coverage.adaptive and remember_lossy
            else None
        )
        if answer is None:
            try:
                if request is None:
                    request = await (
                        off_loop(self._merge_request, messages, groups, transcript, prompt)
                        if operation == "merge"
                        else off_loop(
                            self._record_request, messages, groups, transcript, _digest(prompt)
                        )
                    )
                answer = await self._ask_records(
                    messages, groups, prompt, transcript, operation, request
                )
            except PromptJudgmentRefused:
                return "failed"
            except SummaryRateLimited:
                return "rate_limited"
        if answer is None:
            return "failed"
        include_prompt_observations(answer.prompt_rows)
        judging = configured(self)
        if answer.prompt_policy != (judging.fingerprint if judging else None):
            return "skipped"
        if not await off_loop(current):
            return "skipped"
        identity = None
        if self._record_answer_ready is not None:
            prepared_sources = source_key(messages, groups)
            identity = (
                _record_identities(self._background_records, messages, groups)
                if self._background_records is not None
                and messages is self._background_records.messages
                else None
            )
        if any(_record_has_external_hold(message) for message in sources):
            if merge:
                self._merge_event("answer_discarded", phase=merge_phase, reason="external_hold")
            return "skipped"
        record_text = answer.usable_text()
        parts = [record_text] if isinstance(record_text, str) else record_text
        text = "\n".join(parts)
        bodies, total, kept, required, replaced_tokens, saved = await off_loop(
            self._assess_answer, messages, groups, parts
        )
        outcome: _Consolidation = "accepted"
        reason = ""
        acceptable = (
            bool(parts)
            and all(parts)
            and saved > 0
            and kept >= required
            and _meets_gain_floor(saved, replaced_tokens, min_gain_fraction)
        )
        if not parts:
            outcome, reason = "incomplete", "source exceeds part budget"
        elif answer.incomplete and not acceptable:
            # Refused for any reason, a cut-off answer is split like one that kept too little.
            outcome, reason = "incomplete", "output limit"
        elif len(parts) > 1 and not await off_loop(self._parts_fit_requests, parts):
            outcome = "incomplete" if answer.incomplete else "rejected"
            reason = "record pair over request limit"
        elif saved <= 0:
            outcome, reason = "rejected", "no smaller"
        elif kept < required:
            self._record_consolidations_lossy += 1
            outcome, reason = "lossy", "dropping values"
        elif not _meets_gain_floor(saved, replaced_tokens, min_gain_fraction):
            outcome, reason = "rejected", "saving too little"
        if self._record_answer_ready is None and (active := self._role_measurement.get()):
            if (measurement := active()) is not None:
                await off_loop(measurement.observe, operation, outcome, bodies, text)
        if outcome != "accepted":
            if (
                outcome == "lossy"
                and len(groups) >= 2
                and cache_sources is not None
                and cache_sources == source_key(messages, groups)
                and _meets_gain_floor(saved, replaced_tokens, min_gain_fraction)
            ):
                if identity is not None:
                    self._lossy_lineages[cache_sources] = identity[0]
                self._merge_coverage.remember(
                    LossyMerge(
                        cache_sources,
                        len(groups),
                        record_text,
                        total,
                        kept,
                        guarded=_reasoning_prefix_guard_on(),
                        prompt_policy=answer.prompt_policy,
                    )
                )
            if merge:
                self._merge_event("answer_rejected", phase=merge_phase, reason=reason)
            logger.warning(
                "Compaction kept a batch of %d records unmerged: the %s was refused as %s; "
                "values_total=%d kept=%d missing=%d required=%d.",
                len(groups),
                operation,
                reason,
                total,
                kept,
                total - kept,
                required,
            )
            return outcome
        bar = self.current_merge_coverage_share
        applied, edit = await off_loop(
            apply_if_current,
            current,
            self._accept_record,
            messages,
            groups,
            record_text,
            transcript,
        )
        if not applied:
            return "skipped"
        if (
            self._record_answer_ready is not None
            and prepared_sources is not None
            and identity is not None
        ):
            self._record_answer_ready(prepared_sources, len(groups), transcript, answer, *identity)
        self._record_consolidations_by_coverage[bar] = (
            self._record_consolidations_by_coverage.get(bar, 0) + 1
        )
        self._record_values_omitted += total - kept
        if replaced_tokens > 0:
            shrink = saved / replaced_tokens
            if self._best_record_shrink is None or shrink > self._best_record_shrink:
                self._best_record_shrink = shrink
            if operation == "rewrite":
                self._best_rewrite_shrink = max(shrink, self._best_rewrite_shrink or 0.0)
        if operation == "rewrite":
            logger.info(
                "Compaction accepted a rewrite of %d records: saved_tokens=%d of %d.",
                len(groups),
                saved,
                replaced_tokens,
            )
        if kept < total:
            logger.warning(
                "Compaction accepted a batch of %d records at coverage=%g; "
                "values_total=%d kept=%d missing=%d required=%d.",
                len(groups),
                bar,
                total,
                kept,
                total - kept,
                required,
            )
        if answer.incomplete:
            logger.info(
                "Compaction accepted a %s cut off at the output limit: it keeps enough values; "
                "values_total=%d kept=%d required=%d.",
                operation,
                total,
                kept,
                required,
            )
        if merge and record_merge_observer.get() is not None:
            tracked = set(tracked_merge_values.get())
            kept_tracked = 0
            if tracked:
                source_values = {
                    value for body in bodies for value in _record_tokens(body, fold_case=False)
                }
                tracked.intersection_update(source_values)
                kept_tracked = len(tracked.intersection(_record_tokens(text, fold_case=False)))
            if prepared_sources is None and edit is not None:
                prepared_sources = edit.sources
            insertion = int(groups[-1]["end_index"]) + 1
            # A single output identity may certify only the tracked values in that record.
            replacement = next(
                (
                    record_merge_identity(messages[insertion + index]) or ""
                    for index, part in enumerate(parts)
                    if len(parts) == 1
                    or (tracked and tracked.issubset(_record_tokens(part, fold_case=False)))
                ),
                "",
            )
            self._merge_event(
                "answer_accepted",
                phase=merge_phase,
                records=len(groups),
                replacement=replacement,
                batch=_digest(f"{prepared_sources}:{answer.text}") if prepared_sources else "",
                values=total,
                kept_values=kept,
                tracked_values=len(tracked),
                kept_tracked_values=kept_tracked,
                saved_tokens=saved,
            )
        await off_loop(self._settle_accepted_record, messages)
        return "accepted"

    def _assess_answer(
        self, messages: list[Message], groups: list[dict[str, Any]], parts: list[str]
    ) -> tuple[list[str], int, int, int, int, int]:
        """Measure a record answer against the records it would replace, off the loop.

        Returns the source bodies, the values they hold, kept and required, the tokens the
        sources count, and how many the answer saves.
        """
        bodies = record_bodies(messages, groups)
        total, kept, required = self._value_coverage(bodies, "\n".join(parts))
        candidate = [build_record_message(part) for part in parts]
        replaced = [build_record_message(body) for body in bodies]
        annotate_token_counts(candidate, tokenizer=self.tokenizer, force_retokenize=True)
        annotate_token_counts(replaced, tokenizer=self.tokenizer, force_retokenize=True)
        replaced_tokens = included_token_count(replaced)
        return (
            bodies,
            total,
            kept,
            required,
            replaced_tokens,
            replaced_tokens - included_token_count(candidate),
        )

    def _accept_record(
        self, messages: list[Message], groups: Any, text: RecordText, transcript: str
    ) -> Any:
        """Put an accepted record in place of the records it merges, off the loop.

        Returns the edit recorded for replay, or None when there is none.
        """
        if self._background_records is not None:
            # Only the foreground journals an edit against the authoritative history.
            replacements = merged_record_messages(text, source_lineage(messages, groups))
            for group in groups:
                set_excluded(messages[int(group["end_index"])], excluded=True)
            insertion = int(groups[-1]["end_index"]) + 1
            messages[insertion:insertion] = replacements
            self._annotate_messages(messages)
            return None
        edit = self._record_edit(messages, groups, text)
        self.tool_results.consolidate_records(messages, groups, text)
        self._kept_records[(_digest(transcript), len(groups))] = _Kept.of(text, transcript)
        if edit is not None and edit not in self._record_order:
            self._record_order.append(edit)
        return edit

    def _settle_accepted_record(self, messages: list[Message]) -> None:
        """Take decided replacements of the new record and refresh coverage, off the loop."""
        # The new record may read exactly as one an earlier pass went on to replace -- a merge of
        # new material can come back as the record an earlier rewrite started from -- and that
        # replacement is already decided, so it is taken here rather than asked for again.
        if self._background_records is None:
            self._keep_records(messages)
        self._refresh_merge_coverage(messages)

    def _keeps_values(self, bodies: list[str], text: str) -> bool:
        """Whether ``text`` meets the current merge coverage for distinctive source values.

        The rule a record meets before it may stand in for a tool group (see
        :meth:`~._toolsummary.ToolResultAnchoredSummarizationCompactionStrategy._is_covered`),
        applied to a record that replaces records. Records holding no distinctive value pass.
        """
        _, kept, required = self._value_coverage(bodies, text)
        return kept >= required

    def _value_coverage(self, bodies: list[str], text: str) -> tuple[int, int, int]:
        """Return distinct source values, matched values and the required match count."""
        self._sync_merge_coverage()
        values = _record_values(bodies)
        quoted = set(_record_tokens(text, fold_case=False))
        return (
            len(values),
            len(values & quoted),
            self._merge_coverage.required(len(values)),
        )

    def _merge_request(
        self, messages: list[Message], groups: list[dict[str, Any]], transcript: str, prompt: str
    ) -> _RecordRequest:
        return self._record_request(messages, groups, transcript, _digest(prompt), prompt)

    def _record_request(
        self,
        messages: list[Message],
        groups: list[dict[str, Any]],
        transcript: str,
        policy: str,
        merge_prompt: str | None = None,
    ) -> _RecordRequest:
        cap = self._record_output_cap()
        part_limit = None
        resumable = False
        records = self._background_records
        identity = (
            _record_identities(records, messages, groups)
            if records is not None and messages is records.messages
            else None
        )
        stale = False
        if self._record_batch_asked is not None and records is not None:
            # A record the worker wrote has no lineage; the ones beside it are still held.
            found = [records.identities.get(id(messages[int(g["end_index"])])) for g in groups]
            stale = not self._record_batch_asked(
                tuple(entry[0] for entry in found if entry is not None)
            )
        # None too for a rewrite, which lists no values.
        listed_policy = unlisted_policy = None
        if merge_prompt is not None and self.state_record_values:
            listed_policy = _digest(f"{merge_prompt}{_LISTED_VALUES_POLICY}")
            # Whether a list fits turns on these, so a refusal without one holds until they change.
            ceiling = self.user_turns.max_summary_input_tokens
            room = [listed_policy, ceiling, cap if self.state_record_budget else None]
            unlisted_policy = _digest(json.dumps(room))
        if cap is not None and self.tokenizer.count_tokens(transcript) > _record_part_limit(cap):
            part_limit = _record_part_limit(cap)
            if records is not None and messages is records.messages:
                lineages = identity[0] if identity is not None else ()
            else:
                lineages = tuple(source_lineage(messages, [group]) for group in groups)
            resumable = bool(lineages) and all(lineages)
            # Each part lists its own values where they fit.
            policy = unlisted_policy or policy
            # A greedy refusal can still have an exhaustive partition.
            policy = _digest(
                json.dumps(
                    [
                        "parts",
                        cap,
                        policy,
                        lineages,
                        self.run_past_limit_factor is None,
                        self._record_request_limit(),
                        self.merge_prompt,
                    ]
                )
            )
        policies = [policy]
        if part_limit is None and listed_policy and unlisted_policy:
            policies = [listed_policy, unlisted_policy]
        keys = [(transcript, len(groups), policy) for policy in policies]
        refusals = [_refusal_key(key) for key in keys]
        values = None
        asked_as = next((i for i, key in enumerate(refusals) if key in self._refused_merges), None)
        if asked_as is None:
            asked_as = 0
            if merge_prompt is not None and listed_policy and not stale:
                # From the records themselves: numbered, their text can read otherwise. This walks
                # the history, so not for a merge that is not sent.
                values = frozenset(_record_values(record_bodies(messages, groups)))
                if part_limit is None and not self._listed_request(
                    merge_prompt, transcript, values
                ):
                    asked_as = 1
        key, refusal = keys[asked_as], refusals[asked_as]
        return _RecordRequest(key, refusal, part_limit, resumable, stale, values)

    def _parts_fit_requests(self, parts: list[str]) -> bool:
        limit = self._record_request_limit()

        def fits(bodies: list[str]) -> bool:
            return fits_summary_input(
                self.merge_prompt, _numbered_records(bodies), tokenizer=self.tokenizer, limit=limit
            )

        if not all(fits([part]) for part in parts):
            return False
        # The next sweep can start a pair on either side of an interior output.
        fits_left = False
        for index in range(len(parts) - 1):
            fits_right = fits(parts[index : index + 2])
            if not (fits_left or fits_right):
                return False
            fits_left = fits_right
        return fits_left

    def _request_parts(
        self,
        bodies: list[str],
        prompt: str,
        operation: RecordReduction,
        request: _RecordRequest,
        search_capacity: int,
        *,
        remember: bool = True,
    ) -> tuple[list[str], str | None]:
        """The parts a request over its part limit is sent in, and the key of those answered.

        The key is None when parts answered on an earlier pass may not be reused. ``remember``
        keeps the partition search for the next request, in place of an older one.
        """
        assert request.part_limit is not None
        transcripts = self._partition_records(
            list(dict.fromkeys(bodies)),
            request.part_limit,
            operation,
            search_capacity=search_capacity if self.run_past_limit_factor is None else 1,
            remember=remember,
        )
        judging = configured(self)
        if (
            len(transcripts) < 2
            or not request.resumable
            # Unapplied historical parts have no prompt-judgment provenance.
            or (judging is not None and not judging.reuses_answers)
        ):
            return transcripts, None
        settings = self.configuration_fingerprint()
        key = json_digest([request.key, prompt, settings, transcripts]) if settings else None
        return transcripts, key

    def _partition_records(
        self,
        bodies: list[str],
        limit: int,
        operation: RecordReduction,
        *,
        search_capacity: int,
        remember: bool = True,
    ) -> list[str]:
        def count(text: str) -> int:
            self._check_chain_deadline()
            return self.tokenizer.count_tokens(text)

        if self.run_past_limit_factor is not None:
            return record_parts(bodies, count, limit)
        # Media costs do not affect the plain text used to choose partition boundaries.
        text_tokenizer = self.tokenizer
        while (
            isinstance(text_tokenizer, MediaTokenEstimator)
            and getattr(text_tokenizer.count_tokens, "__func__", None)
            is MediaTokenEstimator.count_tokens
        ):
            text_tokenizer = text_tokenizer.tokenizer
        cached = self._partition_tokenizer
        if cached is None or cached[0] is not text_tokenizer:
            try:
                signature = json_digest(_hook_fingerprint(text_tokenizer.count_tokens))
            except (AttributeError, TypeError, ValueError, RecursionError):
                signature = uuid4().hex
            self._partition_tokenizer = (text_tokenizer, signature)
        else:
            signature = cached[1]
        key = json_digest([bodies, limit, signature])
        searches = self._partition_searches[operation]
        prior = searches.get(key)
        search = replace(prior, links=prior.links.copy()) if prior else PartitionSearch()
        try:
            return record_parts(bodies, count, limit, search=search, probes=_MAX_BATCH_PROBES)
        finally:
            if search.links and remember:
                # A completed plan can be needed again if a later request hits its deadline.
                with self._merge_event_lock:
                    searches.pop(key, None)
                    searches[key] = search
                    while len(searches) > search_capacity:
                        del searches[next(iter(searches))]

    async def _ask_records(
        self,
        messages: list[Message],
        groups: list[dict[str, Any]],
        prompt: str,
        transcript: str,
        operation: RecordReduction,
        request: _RecordRequest,
    ) -> _RecordAnswer | None:
        current = await source_guard(
            self,
            messages,
            groups,
            externally_preserved=_record_has_external_hold,
            matches_request=lambda: _transcript(messages, groups) == transcript,
        )
        with prompt_sources(current):
            try:
                answer = await self._ask_bound_records(
                    messages, groups, prompt, transcript, operation, request
                )
            except _RetainedRequestExpired:
                if operation == "merge":
                    self._timed_out_merges[request.refusal] = (
                        self.user_turns.summary_timeout_seconds or _RETAINED_MERGE_SECONDS
                    )
                    self._merge_event("deadline")
                raise
            return answer if await off_loop(current) else None

    async def _ask_bound_records(
        self,
        messages: list[Message],
        groups: list[dict[str, Any]],
        prompt: str,
        transcript: str,
        operation: RecordReduction,
        request: _RecordRequest,
    ) -> _RecordAnswer | None:
        limit = request.part_limit
        if limit is None:
            return await self._ask(
                prompt=prompt, transcript=transcript, operation=operation, values=request.values
            )

        # Reading the shared limiter can advance its cooldown on the event loop.
        search_capacity = self._summary_parallelism()

        def partition() -> tuple[list[str], str | None]:
            bodies = record_bodies(messages, groups)
            return self._request_parts(bodies, prompt, operation, request, search_capacity)

        transcripts, key = await off_loop(partition)
        if not transcripts:
            return _RecordAnswer([])
        input_limit = self._record_request_limit()
        listed: list[frozenset[str] | None] = [None] * len(transcripts)
        if request.values is not None:
            listed = [*await off_loop(_values_by_part, request.values, transcripts)]
        if len(transcripts) == 1:
            return await self._ask(
                prompt=prompt,
                transcript=transcripts[0],
                operation=operation,
                input_limit=input_limit,
                values=listed[0],
            )
        judging = configured(self)
        pending = self._partial_answers[operation]
        prefix, incomplete = pending.pop(key, ((), False)) if key is not None else ((), False)
        parts = list(prefix)
        rows: list[PromptObservation] = []
        if judging is not None and parts:
            attempt = current_prompt_attempt()
            answered = transcripts[: len(parts)]

            def bindings() -> list[str]:
                # A part was judged under the instructions it was sent with, cap sentence included.
                found: list[str] = []
                for part, values in zip(answered, listed, strict=False):
                    tokens = summary_input_tokens(prompt, part, tokenizer=self.tokenizer)
                    plain, capped, source = self._sent_request(prompt, part, tokens, values)
                    sent = capped or plain
                    found.append(judging.binding(operation, attempt, sent, source))
                return found

            for binding in await off_loop(bindings):
                rows.append(judging.reused(operation, attempt, binding))

        def discard() -> None:
            for row in rows:
                row.outcome = "not_applied"
            include_prompt_observations(tuple(rows))

        try:
            while len(parts) < len(transcripts):
                # Parts are independent requests, so one wave shares the limiter's capacity.
                rest = zip(transcripts, listed, strict=True)
                wave = list(rest)[len(parts) :][: self._summary_parallelism()]
                if operation == "rewrite":
                    self._rewrite_waves += 1
                tasks = [
                    asyncio.create_task(
                        self._ask(
                            prompt=prompt,
                            transcript=part,
                            operation=operation,
                            input_limit=input_limit,
                            values=values,
                        )
                    )
                    for part, values in wave
                ]
                try:
                    for task in tasks:
                        # The first part to fail decides, and the parts before it stay resumable.
                        answer = await task
                        if answer is None:
                            discard()
                            return None
                        usable = answer.usable_text()
                        assert isinstance(usable, str)
                        parts.append(usable)
                        rows.extend(answer.prompt_rows)
                        incomplete |= answer.incomplete
                finally:
                    # Nothing waits for a part whose answer the failure has already discarded.
                    for task in tasks:
                        if not task.done():
                            task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
        except (_ChainTimeSpent, SummaryRateLimited, PromptJudgmentRefused):
            discard()
            if key is not None and parts:
                # A pass may pause one batch per concurrent request.
                pending[key] = (tuple(parts), incomplete)
                while len(pending) > self._summary_parallelism():
                    del pending[next(iter(pending))]
            raise
        policy = rows[-1].policy_fingerprint if rows else None
        return _RecordAnswer(parts, incomplete, policy, tuple(rows))

    async def _ask(
        self,
        *,
        prompt: str,
        transcript: str,
        operation: RecordReduction | Literal["write"] = "merge",
        input_limit: int | None = None,
        values: frozenset[str] | None = None,
    ) -> _RecordAnswer | None:
        """Return the summarizer's answer to one merge or rewrite request.

        Asked every time it is reached, because nothing reaches it twice for the same records: a
        kept answer is put back by :meth:`_keep_decisions` before the chain starts, so the second
        list the live path runs on holds the text the first was given -- the model is sent one
        merged record, the store holds the same one, and :func:`_newest_record_identity` reads
        the same name off both -- and a request refused as no smaller is skipped by its caller
        (see :meth:`_rewrite_records`). A failure is not remembered, for the reason the user half
        gives: the next view should ask again.

        Keyword Args:
            prompt: The system prompt.
            transcript: The numbered records.
            input_limit: The input ceiling for a partition of the source records.
            values: The values to list behind the records (:meth:`_listed_request`).

        Returns:
            The text, or None when the summarizer raised or said nothing.
        """
        request_tokens = await off_loop(
            summary_input_tokens, prompt, transcript, tokenizer=self.tokenizer
        )
        if request_tokens > (input_limit or self.user_turns.max_summary_input_tokens):
            logger.warning("Skipping record consolidation: summary input exceeds its token limit.")
            self._record_summary_failures += 1
            return None
        self._check_chain_deadline()
        started = monotonic()
        incomplete = False
        output_tokens: int | None = None
        merge = operation == "merge"
        if merge:
            self._merge_event("request_prepared")

        def observe(response: ChatResponse) -> None:
            nonlocal incomplete, output_tokens
            finish = (
                str(response.finish_reason) if response.finish_reason is not None else "unknown"
            )
            incomplete = finish == "length"
            if finish not in {"stop", "length", "content_filter", "tool_calls"}:
                finish = "unknown"
            usage = response.usage_details or {}
            output = usage.get("output_token_count")
            output_tokens = None
            if (
                operation == RECORD_WRITE
                and (finish == "stop" or response.finish_reason is None)
                and self._record_output_cap() is not None
                and type(output) is int
                and output > 0
            ):
                output_tokens = output
            if merge:
                self._merge_event("response_received", finish=finish)
            elif operation == "rewrite":
                self._rewrite_responses += 1
            logger.info(
                "Compaction record %s response: seconds=%.3f finish_reason=%s "
                "input_tokens=%s output_tokens=%s reasoning_tokens=%s.",
                operation,
                monotonic() - started,
                finish,
                usage.get("input_token_count"),
                usage.get("output_token_count"),
                usage.get("reasoning_output_token_count"),
            )

        prompt, capped_prompt, transcript = await off_loop(
            self._sent_request, prompt, transcript, request_tokens, values
        )
        rows: list[PromptObservation] = []
        progress = _SummaryProgress()
        unsent = self._unsent_rewrite
        if unsent is not None:
            unsent.append(progress)

        def admit() -> None:
            self._check_chain_deadline()
            background = self._background
            if (
                unsent is not None
                and background is not None
                and (background.merges_ready() or background.writes_ready())
                and not any(request.sent for request in unsent)
            ):
                raise _AnswerReady

        try:
            requests = self._background_requests
            with prompt_observations() as rows:
                fallback = (
                    self.worker_record_write_seconds
                    if operation == RECORD_WRITE
                    else _RETAINED_MERGE_SECONDS
                )
                async with (
                    requests.request(fallback_seconds=fallback)
                    if requests is not None
                    else nullcontext()
                ):
                    text = await self.user_turns._generate(  # pyright: ignore[reportPrivateUsage]
                        transcript,
                        prompt=prompt,
                        observe=observe,
                        progress=progress,
                        allow_empty_on_length=True,
                        before_request=admit,
                        capped_prompt=capped_prompt,
                        prompt_operation=None if operation == "write" else operation,
                        prompt_attempt=current_prompt_attempt(),
                    )
            # A parallel wave can discard this response before it reaches consolidation.
            for row in rows:
                if row.outcome == "generated":
                    row.outcome = "not_applied"
            policy = rows[-1].policy_fingerprint if rows else None
            return _RecordAnswer(text, incomplete, policy, tuple(rows), output_tokens)
        except _RetainedRequestExpired:
            if merge and not progress.in_flight:
                # A wait for limiter capacity spent the deadline without asking this batch.
                raise _RunFinished from None
            raise
        except PromptJudgmentRefused:
            include_prompt_observations(tuple(rows))
            raise
        except asyncio.CancelledError:
            if merge:
                self._merge_event("request_cancelled")
            raise
        except (_ChainTimeSpent, SummaryRateLimited):
            raise
        except Exception as error:
            if merge:
                self._merge_event("request_failed")
            # Broad on purpose, as the user half's is: this runs inside the chat client's own
            # call path, so anything not caught here fails the user's turn.
            logger.warning(
                "Skipping record consolidation: summary generation failed (%s).",
                type(error).__name__,
            )
            self._record_summary_failures += 1
            return None
