"""Summarise user turns between fixed head and tail anchors.

A pass checks the trigger and minimum band share, then replaces eligible user
turns with one linked user summary. Tool groups and assistant messages are not
selected. ``recompact`` includes the previous summary; ``boundary`` preserves
it and selects newer turns; ``fold`` also merges standing summaries when the
ordinary band is declined and the fold repays its cache break.

Each instance belongs to one conversation and retains accepted edits as well
as recent requests. Session snapshots restore summaries on unchanged original
turns before new compaction decisions. Hosts retaining compacted history must
keep summary links and text markers; hosts resending originals must retain
compaction state and stable source identities. Trust the summarizer as much
as the primary model: its output stands in for user instructions.

See ``docs/compaction/strategies.md`` for defaults, trade-offs and measurements.
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections import OrderedDict
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass
from time import time
from typing import TYPE_CHECKING, Any, Final, Literal, NamedTuple, cast

from agent_framework import Content, Message
from agent_framework._compaction import (
    EXCLUDE_REASON_KEY,
    EXCLUDED_KEY,
    GROUP_ANNOTATION_KEY,
    SUMMARIZED_BY_SUMMARY_ID_KEY,
    SUMMARY_OF_GROUP_IDS_KEY,
    SUMMARY_OF_MESSAGE_IDS_KEY,
    annotate_message_groups,
    group_messages,
    included_token_count,
    set_excluded,
)

from ._artifacts import (
    USER_FOLD_EXCLUDE_REASON,
    USER_SUMMARY_EXCLUDE_REASON,
    is_user_summary,
    normalize_compaction_artifacts,
)
from ._artifacts import USER_SUMMARY_MARKER as _USER_SUMMARY_MARKER
from ._media import MEDIA_TYPES, annotate_token_counts, media_identity
from ._offload import off_loop
from ._preserve import (
    HOST_EXCLUSION,
    PRESERVE_REASON_KEY,
    any_preserved,
    is_host_excluded,
    set_preserved,
)
from ._prompt_judging import (
    PromptJudging,
    PromptJudgmentRefused,
    PromptOperation,
    apply_if_current,
    prompt_host_current,
    prompt_operation,
    prompt_pass,
    prompt_sources,
    prompt_sources_current,
    source_guard,
)
from ._record_replay import SummaryReplayCache
from ._request import RECALL_PROMPT_KEY
from ._summary_input import (
    bounded_prefix,
    default_prompt_version,
    fits_summary_input,
    summary_request,
    versioned_prompt,
)
from ._summary_limiter import SummaryRateLimited, SummaryRequestLimiter
from ._summary_links import bind_summary

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Generator

    from agent_framework import ChatResponse, TokenizerProtocol
    from agent_framework._clients import SupportsChatGetResponse

__all__ = [
    "DEFAULT_KEEP_HEAD_USER_TURNS",
    "DEFAULT_KEEP_TAIL_USER_TURNS",
    "DEFAULT_MIN_BAND_SHARE",
    "DEFAULT_SUMMARY_MODE",
    "DEFAULT_USER_FOLD_PROMPT",
    "DEFAULT_USER_SUMMARY_PROMPT",
    "DEFAULT_USER_TRIGGER_FRACTION",
    "EXCLUDE_REASON",
    "FOLD_EXCLUDE_REASON",
    "FOLD_ID_PREFIX",
    "FOLD_OUTCOMES",
    "SUMMARY_ID_PREFIX",
    "SUMMARY_MODES",
    "SUMMARY_MODE_BOUNDARY",
    "SUMMARY_MODE_FOLD",
    "SUMMARY_MODE_RECOMPACT",
    "USER_SUMMARY_MARKER",
    "FoldOutcome",
    "UserTurnAnchoredSummarizationCompactionStrategy",
]


class SummaryWorkStopped(Exception):
    """The caller stopped admitting new summary requests."""


@dataclass
class _SummaryProgress:
    """Retain the request phase when a whole-summary deadline interrupts it."""

    waiting_for_capacity: bool = False
    in_flight: bool = False
    #: Stays set once a request went out, whatever became of it.
    sent: bool = False


_REQUEST_ADMISSION: ContextVar[Callable[[], None] | None] = ContextVar(
    "summary_request_admission", default=None
)


@contextmanager
def summary_request_admission(check: Callable[[], None]) -> Generator[None]:
    """Apply a caller's admission check to initial requests and option retries."""
    token = _REQUEST_ADMISSION.set(check)
    try:
        yield
    finally:
        _REQUEST_ADMISSION.reset(token)


#: What :meth:`UserTurnAnchoredSummarizationCompactionStrategy.fold_if_smaller` did: collapsed the
#: standing summaries, refused an answer that was no smaller than them, got no answer at all, or
#: had no eligible fold to apply.
FoldOutcome = Literal["folded", "rejected", "failed", "skipped"]

#: Every :data:`FoldOutcome`, for a caller that wants to count them.
FOLD_OUTCOMES: Final[tuple[FoldOutcome, ...]] = ("folded", "rejected", "failed", "skipped")

logger = logging.getLogger(__name__)

#: Fraction of the ceiling at which the user band is summarised.
#:
#: **0.8, and it decides when compaction starts, not how often it happens.** It is tempting to
#: read this as the whole of what makes recompaction affordable, on the argument that a pass
#: cannot follow another pass until the conversation has grown back everything the first one
#: removed. That argument is wrong whenever the band is a minority of the prompt, which is the
#: ordinary case, and a strategy relying on it measures thirty passes in a conversation -- see
#: docs/compaction/research/strategies-as-designed.md. What bounds the passes is
#: :data:`DEFAULT_MIN_BAND_SHARE`; this number only decides how large the prompt is before
#: the first one.
#:
#: Lowering it does not produce per-turn mutation, because the share rule is what refuses
#: that; it produces a first compaction on a smaller prompt, which is the thing the flag is for.
#:
#: It sits above :data:`~._toolsummary.DEFAULT_TRIGGER_FRACTION`, which is 0.6, and the two are
#: different decisions rather than an inconsistency. That one asks a *model* for a record and
#: has to ask early, because the record degrades with the bulk it is given to read; this one
#: asks a summarizer for prose whose quality is not what the row measures, and pays instead in
#: a broken cached prefix, so it wants to fire as late as it can while still leaving the
#: conversation room to continue.
#:
#: **This is the single row's line, and the composed row does not use it.**
#: :class:`~._composed.ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy` judges this
#: strategy at the record strategy's fraction instead, against the prompt as the record phase
#: left it: one line, and the user half acts only when tool compaction alone did not bring the
#: prompt under it. Nothing about this constant or the strategy that reads it changes; the
#: composition supplies the line rather than the object.
DEFAULT_USER_TRIGGER_FRACTION: Final[float] = 0.8

#: Share of the included prompt the band must be worth before a pass may run.
#:
#: **0.1, and it is the hysteresis.** Without it the strategy fires once per turn for the rest
#: of a run that stays above the trigger, because the band it reads after its first pass is its
#: own summary plus the turns arrived since -- 0.4% to 0.9% of the prompt on the fixture in
#: ``tests``, and ``USERREPLACED:2`` in docs/compaction/research/strategies-as-designed.md.
#: Each pass spends a summarizer call and re-bills the prompt from the summary's position
#: to the end of the conversation to free a few hundred tokens.
#:
#: **Where 0.1 comes from: this package's own break-even, at a measured conversation length.**
#: :data:`~._anchored.DEFAULT_MIN_GAIN_FRACTION` derives when an edit repays the prefix it
#: breaks -- ``R > B * (p - c) / (p + T * c)`` for ``R`` tokens removed, ``B`` tokens behind the
#: edit, ``T`` turns still to come and the measured prices ``p = 0.66`` and ``c = 0.07`` per
#: million. This strategy's edit sits at the band's first position, just behind the head turn,
#: so ``B`` is very nearly the whole prompt and the share is a share of the prompt. Solved for
#: ``T`` instead of for ``R``, a band worth ``f`` of the prompt repays itself within
#: ``((p - c) / f - p) / c`` turns: **75 turns at 0.1**, which is the length of the
#: conversations the strategies were measured on (72 turns at the 170,000-token cell). So a
#: pass this rule permits can repay inside the conversation it is part of, and the 0.9% passes
#: measured above would have needed about 900 turns to.
#:
#: **Why not 0.29, which is the same formula.** That is the twenty-turns-remaining figure, and
#: at this strategy's geometry it refuses a 28% band -- the strategy would then be the
#: uncompacted control, which is not a fix for a strategy that fires too often. It is also a
#: floor this package deliberately did *not* make a default: it ships as
#: :class:`~._anchored.MinimumGainAnchoredCompactionStrategy`, a separate row measured against
#: its own parent, because a break-even floor changes what a strategy measures rather than only
#: how often it fires. This constant is sized to remove passes that cannot repay under any
#: conversation length anyone here runs, and to leave the rest to that row.
#:
#: **What it bounds.** A band regrows only from user turns added since the last pass, so for the
#: band to be worth ``f`` of the prompt again the prompt must have grown by a factor of at least
#: ``1 / (1 - f)`` -- 1.111 here. Compactions over a conversation growing from ``P`` to ``kP``
#: are therefore at most ``ceil(log(k) / log(1.111))``: seven on a conversation that doubles
#: after its first compaction, three on one that grows by a third, against one per turn before.
#:
#: **What it costs.** A band that never reaches a tenth of the prompt is never compacted, and on
#: a workload whose bulk is tool output that can be every band in a run -- measured on such a
#: workload, one crossing a conversation against 26 to 39 passes held. The strategy is then the
#: uncompacted control on its user half -- but it says so, in
#: :attr:`UserTurnAnchoredSummarizationCompactionStrategy.user_passes_declined`, which is the
#: difference between this and the silent degradation the counters in this package exist to
#: rule out. ``0.0`` switches the rule off, so the two can be run side by side.
#:
#: **One share for all three modes, and it is also the fold's threshold.** After a boundary the
#: band is smaller -- the previous summary is not in it -- and the prompt it is weighed against
#: is larger by every standing summary, so the same share clears less often there; that is
#: measured on the fixture in ``tests`` rather than compensated for, because a share re-tuned
#: per mode would make the modes incomparable. In the fold mode the same number decides the
#: fold as well, with the fold's own ``R`` and ``B``: see
#: :meth:`UserTurnAnchoredSummarizationCompactionStrategy._fold_due`, which is the break-even
#: above with the terms renamed and not a second constant.
DEFAULT_MIN_BAND_SHARE: Final[float] = 0.1

#: What a pass does with the summary the previous pass left behind.
#:
#: Re-read it and replace it, so one message stands for everything behind it.
SUMMARY_MODE_RECOMPACT: Final[str] = "recompact"
PROMPT_VERDICTS_STATE: Final[str] = "prompt_verdicts"

#: Leave it standing as a boundary, never re-read and never replaced. Each pass emits a new
#: summary beside the standing ones; the prefix up to the newest boundary is byte-identical
#: before and after every later pass, and N passes leave N standing summaries.
SUMMARY_MODE_BOUNDARY: Final[str] = "boundary"

#: The boundary mode, plus a fold: once the ordinary band has stopped yielding and the standing
#: summaries are worth what a fold costs, all of them are collapsed into one, which becomes the
#: new boundary. See :meth:`UserTurnAnchoredSummarizationCompactionStrategy._fold_due`.
SUMMARY_MODE_FOLD: Final[str] = "fold"

#: Every mode the constructor accepts, in the order the three were written.
SUMMARY_MODES: Final[tuple[str, ...]] = (
    SUMMARY_MODE_RECOMPACT,
    SUMMARY_MODE_BOUNDARY,
    SUMMARY_MODE_FOLD,
)

#: The mode a caller inherits, and it is the recompacting one on purpose.
#:
#: Not because it measures best -- the argument in docs/compaction/strategies.md says it
#: breaks the cached prefix on every pass -- but because measurement has not separated the three
#: modes: one persistent crossing a conversation on the standalone strategy, and a draw inside
#: the seed spread on the composition. This package's standing rule is that a default does not
#: move until a run has measured both arms. Flipping it later is this one line.
DEFAULT_SUMMARY_MODE: Final[str] = SUMMARY_MODE_RECOMPACT

#: User turns kept verbatim at the start.
#:
#: One, because one is what is load-bearing: the opening turn carries the task and the
#: requirements, and every deleting strategy measured in this package throws them away first --
#: truncation left 29 of 53 planted facts in the prompt and the model used none of them,
#: because the codes survived while the turns saying which deployment each belonged to did not.
#: The turns after it are the conversation, not its terms of reference, and summarising them is
#: the point of the strategy rather than a cost of it.
DEFAULT_KEEP_HEAD_USER_TURNS: Final[int] = 1

#: User turns kept verbatim at the end.
#:
#: One, and for a reason that does not generalise upward: the last user turn is the live
#: request, and a model answering a summary of the question it was just asked is answering the
#: wrong question. A second-to-last turn has no such claim -- it has already been answered --
#: so a larger tail buys nothing and costs the band its newest and most quotable material.
DEFAULT_KEEP_TAIL_USER_TURNS: Final[int] = 1

#: Marks the message this strategy leaves in place of the turns it replaced.
#:
#: Two jobs, as :data:`~._anchored.REMOVAL_MARKER` has two. It tells the model that what it is
#: reading stands for turns that are no longer present, which a model shown a silently reduced
#: conversation cannot know; and together with the summary links it identifies earlier output,
#: which decides whether there is new material to compact at all -- or, in the boundary modes,
#: where the band begins.
USER_SUMMARY_MARKER: Final[str] = _USER_SUMMARY_MARKER

#: Prefix of the ``message_id`` given to every summary this strategy inserts.
#:
#: For the framework's trace metadata, which is keyed on ids. It does not identify a summary:
#: a store may assign its own ids, so :func:`_is_summary` reads the marker and summary links.
SUMMARY_ID_PREFIX: Final[str] = "user_summary_"

#: Prefix of the ``message_id`` given to the summary a fold inserts.
#:
#: Under :data:`SUMMARY_ID_PREFIX`, and numbered by fold rather than by pass so that an id can
#: never collide with an ordinary summary's.
FOLD_ID_PREFIX: Final[str] = f"{SUMMARY_ID_PREFIX}fold_"

#: Reason recorded on the turns this strategy supersedes.
#:
#: Named after the framework's own ``"summarized"``, and distinct from it, so a conversation
#: read back says which of the two strategies claimed a message.
EXCLUDE_REASON: Final[str] = USER_SUMMARY_EXCLUDE_REASON

#: Reason recorded on the standing summaries a fold supersedes, distinct from
#: :data:`EXCLUDE_REASON` so a conversation read back says whether a message was a turn the
#: strategy summarised or a summary it folded.
FOLD_EXCLUDE_REASON: Final[str] = USER_FOLD_EXCLUDE_REASON

#: The exclusions a summary of this strategy's stands in for, which replay keeps paired with it.
_SUPERSEDED_REASONS: Final[frozenset[str]] = frozenset({EXCLUDE_REASON, FOLD_EXCLUDE_REASON})

#: Reason recorded on a standing summary when it is protected as a boundary, so a caller
#: reading the conversation back can tell this strategy's boundaries from the record
#: ``_toolsummary`` preserves under its own reason.
PRESERVE_REASON: Final[str] = "user_summary_boundary"

#: What the summarizer is asked for.
#:
#: Deliberately not the framework's ``DEFAULT_SUMMARIZATION_PROMPT``, which asks for "the
#: entire conversation" in "no more than five sentences". Both halves are wrong here. The
#: input is one side of the conversation rather than all of it, so a prompt describing both
#: invites the model to invent the assistant's half; and a fixed five-sentence bound is a
#: length, which is the one thing a summary of seventy turns must be allowed to vary.
DEFAULT_USER_SUMMARY_PROMPT: Final[str] = (
    "You are compacting a conversation to save space. Below are the user's own turns, in "
    "order, with the assistant's replies and any tool output removed. Rewrite them as a "
    "single, much shorter account of what the user asked for, in the order they asked for "
    "it. Keep every requirement, constraint, correction and preference exactly as stated, "
    "and quote verbatim any value that could not be reconstructed or guessed: identifiers, "
    "codes, names, numbers, paths, URLs, versions, states, timestamps. Drop pleasantries, "
    "restatements and anything a later turn superseded. Write about the user in the third "
    "person and add nothing that is not in the text you were given."
)

#: What the summarizer is asked for when a fold collapses the standing summaries.
#:
#: The same instruction as :data:`DEFAULT_USER_SUMMARY_PROMPT` with one difference stated up
#: front: the input is not the user's turns but earlier summaries of them, each already
#: standing for turns that are gone. Saying so matters, because the ordinary prompt tells the
#: model to drop pleasantries and restatements, and a summary has none of the first and is
#: made of the second -- a model told it is reading turns would compress what is already
#: compressed as though it were padding.
DEFAULT_USER_FOLD_PROMPT: Final[str] = (
    "You are compacting a conversation to save space. Below are earlier compaction summaries "
    "of the user's own turns, in the order those turns were spoken; each one already stands "
    "for turns that are no longer present, and none of it is padding. Rewrite them as a "
    "single, shorter account of what the user asked for, in the order they asked for it. Keep "
    "every requirement, constraint, correction and preference exactly as stated, and quote "
    "verbatim any value that could not be reconstructed or guessed: identifiers, codes, names, "
    "numbers, paths, URLs, versions, states, timestamps. Drop only what a later summary "
    "superseded. Write about the user in the third person and add nothing that is not in the "
    "text you were given."
)


def _mark_summarized_by(message: Message, summary_id: str) -> None:
    """Record on ``message`` which summary now stands for it.

    This is ``agent_framework._compaction._set_group_summarized_by_summary_id`` written out
    rather than called. The key, the value and the placement are the framework's, because a
    caller reading the conversation back -- including the framework's own summary
    reconciliation -- looks for exactly this annotation; what is not borrowed is the helper,
    which is private even by the standard of a module that is already private, and this
    subpackage is meant to be lifted out and pinned against a framework version rather than to
    follow one symbol by symbol. Reaching one level deeper for four lines would buy a
    dependency that a rename could break silently.

    The guard is the framework's too: the annotation is normally the mapping ``group_messages``
    wrote, but a message arriving with something else under that key must not have it mutated
    in place.

    Args:
        message: The superseded message, annotated in place.
        summary_id: Id of the summary that replaced it.
    """
    annotation = message.additional_properties.get(GROUP_ANNOTATION_KEY)
    if not isinstance(annotation, dict):
        annotation = {}
        message.additional_properties[GROUP_ANNOTATION_KEY] = annotation
    annotation[SUMMARIZED_BY_SUMMARY_ID_KEY] = summary_id


def _is_summary(message: Message) -> bool:
    """Recognize user summaries by their text marker and persisted source links.

    Hosts must preserve the links through storage and keep them separate from user text.
    """
    return is_user_summary(message)


def _is_standing_summary(message: Message) -> bool:
    """Return whether ``message`` is a summary this strategy wrote that is still being sent.

    A superseded summary -- one the recompacting mode replaced, or one a fold collapsed -- is
    excluded and stands for nothing on the wire, so it is neither a boundary nor part of the
    floor the standing count reports. Only user messages are read, since every summary is one.

    Args:
        message: The message to inspect.

    Returns:
        True when it is an included summary.
    """
    return (
        message.role == "user"
        and not message.additional_properties.get(EXCLUDED_KEY, False)
        and _is_summary(message)
    )


def _summary_body(message: Message) -> str:
    """Return a summary's text without the marker line a fold would otherwise re-summarise.

    Args:
        message: A summary this strategy wrote.

    Returns:
        The summarizer's own text.
    """
    return (message.text or "").removeprefix(USER_SUMMARY_MARKER).strip()


def _excluded_for(message: Message) -> str | None:
    """Return the id of the summary a user message is excluded for by this strategy, if any."""
    if (
        message.role != "user"
        or not message.additional_properties.get(EXCLUDED_KEY, False)
        or message.additional_properties.get(EXCLUDE_REASON_KEY) not in _SUPERSEDED_REASONS
    ):
        return None
    annotation = message.additional_properties.get(GROUP_ANNOTATION_KEY)
    if not isinstance(annotation, dict):
        return None
    summary_id = cast(dict[str, Any], annotation).get(SUMMARIZED_BY_SUMMARY_ID_KEY)
    return summary_id if isinstance(summary_id, str) else None


def _linked_ids(message: Message) -> list[str]:
    """Return the ids of the messages a summary stands for."""
    annotation = message.additional_properties.get(GROUP_ANNOTATION_KEY)
    if not isinstance(annotation, dict):
        return []
    ids = cast(dict[str, Any], annotation).get(SUMMARY_OF_MESSAGE_IDS_KEY)
    if not isinstance(ids, list):
        return []
    return [value for value in cast(list[Any], ids) if isinstance(value, str)]


def _externally_preserved(message: Message) -> bool:
    return any_preserved([message]) and (
        message.additional_properties.get(PRESERVE_REASON_KEY) != PRESERVE_REASON
    )


def _superseded_standing(messages: list[Message], summary: Message) -> list[Message]:
    """Return the summaries ``summary`` stands for that are still being sent beside it.

    Found by its links, whatever became of its other sources. Summaries only: this strategy
    makes their ids unique, while a turn's id may be positional.
    """
    linked = set(_linked_ids(summary))
    return [
        message
        for message in messages
        if message.message_id in linked and _is_standing_summary(message)
    ]


def _release_sources(messages: list[Message], summary_ids: set[str]) -> bool:
    """Send whole again every message excluded for one of ``summary_ids``.

    Returns:
        True if any message was released.
    """
    released = False
    for message in messages:
        if _excluded_for(message) not in summary_ids:
            continue
        # Copied, since a loaded message shares its annotation with the stored one.
        annotation = dict(cast(dict[str, Any], message.additional_properties[GROUP_ANNOTATION_KEY]))
        del annotation[SUMMARIZED_BY_SUMMARY_ID_KEY]
        message.additional_properties[GROUP_ANNOTATION_KEY] = annotation
        if is_host_excluded(message):
            set_excluded(message, excluded=True, reason=HOST_EXCLUSION)
        else:
            message.additional_properties.pop(EXCLUDE_REASON_KEY)
            set_excluded(message, excluded=False)
        released = True
    return released


def _supersede_again(summaries: list[Message], *, summary_id: str, reason: str) -> None:
    """Exclude again ``summaries`` for the summary superseding them, releasing a boundary mark."""
    for message in summaries:
        set_preserved(message, preserved=False)
        _mark_summarized_by(message, summary_id)
        set_excluded(message, excluded=True, reason=reason)


def _next_summary_id(messages: list[Message], *, prefix: str, minimum: int) -> str:
    """Return an id under ``prefix`` that no message in the conversation already carries.

    Numbered by this instance's own count, and never below one past the highest number the
    conversation already holds under the prefix. The count alone is not unique: a strategy is
    built per run and a conversation outlives one -- restored from a store, or handed to a
    fresh instance over the same list -- so an instance counting from zero over a conversation
    that already holds ``user_summary_0`` would mint it again, and every back-reference written
    under that id would then name two messages. The whole conversation is read, superseded
    summaries included, because a superseded summary is still the message the turns it stood
    for point back at; it matters more now that the boundary modes leave every summary standing
    rather than replacing it. Conversation length, which the framework's own strategy numbers
    by, is not unique either: see
    :meth:`UserTurnAnchoredSummarizationCompactionStrategy.compact_against`.

    The suffix has to be all digits, so the fold prefix -- which sits under the summary prefix
    -- is neither counted against ordinary summaries nor confused with them.

    Args:
        messages: The conversation, superseded messages included.

    Keyword Args:
        prefix: :data:`SUMMARY_ID_PREFIX` or :data:`FOLD_ID_PREFIX`.
        minimum: The number this instance would use on its own count.

    Returns:
        The id.
    """
    highest = -1
    for message in messages:
        message_id = message.message_id or ""
        suffix = message_id.removeprefix(prefix)
        if suffix != message_id and suffix.isdigit():
            highest = max(highest, int(suffix))
    return f"{prefix}{max(minimum, highest + 1)}"


def _format_turns(
    turns: list[Message], *, text: Callable[[Message], str | None] | None = None
) -> str:
    """Return the user turns as the numbered transcript the summarizer reads.

    Numbered because order is part of what has to survive: a later turn may correct an earlier
    one, and a summary that cannot tell which came first will keep the correction and the thing
    it corrected as though both still stood.

    Args:
        turns: The user messages about to be replaced, in conversation order.

    Keyword Args:
        text: How to read one message. None reads the turn's own text; a fold passes
            :func:`_summary_body` so the marker is not sent to the summarizer as content.

    Returns:
        One line per turn.
    """
    lines: list[str] = []
    for index, message in enumerate(turns, start=1):
        body = message.text if text is None else text(message)
        lines.append(f"{index}. {body or ''}")
    return "\n".join(lines)


class _Remembered(NamedTuple):
    """One summarizer request and its answer, kept so a repeat of the request is not sent.

    One entry by default, because on this strategy's own row the repeat always follows at once:
    the after-turn pass over the store comes straight after the in-call pass over the copies,
    and a tool turn's second call comes between them. Nothing else this strategy asks for can
    intervene -- a fold is reached only through a declined band, which is a pass that asks for
    nothing. The composed row breaks that last premise: its last-resort chain may ask for a
    fold on the same pass the band was summarised on, so it requires two outside the recompacting
    mode -- see ``remembered_requests``.
    """

    prompt: str
    transcript: str
    summary_id: str
    text: str
    source_key: str = ""


class _Replacement(NamedTuple):
    """An accepted edit and fingerprints of its source window and trailing user turns."""

    summary_id: str
    text: str
    reason: str
    sources: list[str]
    selected: list[int]
    tail: list[str]


class _SummaryReplay(NamedTuple):
    """Restored edits, changed trailing or released turns, and a restored chain fold."""

    changed: bool
    new_turns: bool
    chain_fold: bool


class UserTurnAnchoredSummarizationCompactionStrategy:
    """Replace the user turns between a fixed head and tail with one summary of them.

    Args:
        max_input_tokens: Ceiling the included prompt is measured against. This is the model's
            real input limit rather than its advertised context window; the two differ by
            128,000 tokens on GPT-5-class deployments, and configuring the larger one puts the
            trigger above what the service will accept.
        tokenizer: Token counter, shared with whatever measures the result.

    Keyword Args:
        client: Chat client that writes the summary. **Security:** its output permanently
            replaces the user's own turns in the conversation and is trusted from then on like
            any other message, so point this only at a service trusted as much as the primary
            model -- the same indirect-prompt-injection caveat the framework's
            ``SummarizationStrategy`` carries, and it applies harder here, because the text it
            replaces is the user's.
        keep_head_user_turns: User turns at the start left verbatim. See
            :data:`DEFAULT_KEEP_HEAD_USER_TURNS`.
        keep_tail_user_turns: User turns at the end left verbatim. See
            :data:`DEFAULT_KEEP_TAIL_USER_TURNS`.
        trigger_fraction: Fraction of ``max_input_tokens`` the included prompt must pass before
            anything happens. Below it the strategy returns without reading the conversation's
            shape at all: a compaction that was not needed spends a summarizer call and breaks
            a cached prefix for nothing. See :data:`DEFAULT_USER_TRIGGER_FRACTION`.
        min_band_share: Share of the included prompt the band must be worth before a pass may
            run. This is the hysteresis: without it the strategy fires once per turn for the
            rest of a run that stays above the trigger. ``0.0`` disables it. See
            :data:`DEFAULT_MIN_BAND_SHARE`.
        max_summary_input_tokens: Maximum estimated tokens in a summarizer request, including
            its instructions and numbered transcript. Defaults to half ``max_input_tokens``
            (at least one). Only the oldest whole turns or summaries that fit are replaced;
            when no eligible prefix fits, the oldest item is left untouched. The composition
            shares this limit for record merges and rewrites. Reserve provider overhead separately.
        summary_timeout_seconds: Positive finite timeout for each user-summary or fold request.
            None leaves requests unbounded. Cancellation must be honoured by the client.
        summary_limiter: Optional deployment-scoped ``SummaryRequestLimiter`` shared by stacks
            on this event loop. User summaries, folds, record merges and rewrites share its
            capacity; the composition also prepares independent record batches concurrently.
        max_consecutive_summary_failures: Positive failure threshold for a cooldown, or None
            to disable it. Requires ``summary_backoff_seconds``. Accepted fresh summaries
            reset the streak; cached replays do not. Session snapshots retain the cooldown.
        summary_backoff_seconds: Positive finite cooldown duration, configured with the
            failure threshold. Cooldown skips requests but permits cached replays.
        summary_mode: What a pass does with the summary the previous pass left behind: one of
            :data:`SUMMARY_MODES`. The recompacting default re-reads and replaces it; the
            boundary mode leaves it standing and compacts only what is newer; the fold mode does
            that and collapses the standing summaries into one once they are worth the break.
            See ``docs/compaction/strategies.md`` for the trade-offs and
            :data:`DEFAULT_SUMMARY_MODE` for why the default is the one it is.
        prompt: What the summarizer is asked for. Overrides the built-in prompt selected by
            ``MAF_COMPACTION_PROMPT_VERSION`` (unset/1: shipped, 2: hardened).
            Invalid versions raise ``ValueError`` at construction.
        fold_prompt: What the summarizer is asked for when a fold collapses the standing
            summaries. Read in the fold mode and by :meth:`fold_if_smaller`. See
            :data:`DEFAULT_USER_FOLD_PROMPT`, with the selected version's boundary.
        remembered_requests: How many of the most recent summarizer requests are remembered
            for replay on the other list the live path runs this on. One, the default, is what
            every row of this strategy has run with and is enough for it: a pass makes at most
            one request. The composed row makes two on a pass that is over its ceiling -- the
            band, then the fold its last-resort chain asks for -- and refuses fewer than two
            outside the recompacting mode, so the second list replays both rather than paying
            for both again. See
            :class:`_Remembered`.
        describe_media: Async hook receiving a media part and its complete user turn as copies.
            Return a description or None to retain the turn. Successful descriptions persist
            with the session; references and hook configuration must stay stable across restores.
        describes_media: Which media parts ``describe_media`` describes, given each part itself,
            which it must not change. A user turn holding any other media part is held whole
            and passed over, as every media turn is without ``describe_media``, rather than
            stopping the band the way a turn whose description fails does. None, the default,
            hands every media part to ``describe_media``. Requires ``describe_media``.
    """

    def __init__(
        self,
        *,
        max_input_tokens: int,
        tokenizer: TokenizerProtocol,
        client: SupportsChatGetResponse[Any],
        keep_head_user_turns: int = DEFAULT_KEEP_HEAD_USER_TURNS,
        keep_tail_user_turns: int = DEFAULT_KEEP_TAIL_USER_TURNS,
        trigger_fraction: float = DEFAULT_USER_TRIGGER_FRACTION,
        min_band_share: float = DEFAULT_MIN_BAND_SHARE,
        max_summary_input_tokens: int | None = None,
        summary_timeout_seconds: float | None = None,
        summary_input_policy: str = "skip",
        summary_options: dict[str, Any] | None = None,
        summary_limiter: SummaryRequestLimiter | None = None,
        retry_without_summary_options: bool = False,
        chunk_cache_size: int = 128,
        max_consecutive_summary_failures: int | None = None,
        summary_backoff_seconds: float | None = None,
        summary_mode: str = DEFAULT_SUMMARY_MODE,
        prompt: str | None = None,
        fold_prompt: str | None = None,
        remembered_requests: int = 1,
        prompt_judging: PromptJudging | None = None,
        describe_media: Callable[[Content, Message], Awaitable[str | None]] | None = None,
        describes_media: Callable[[Content], bool] | None = None,
    ) -> None:
        """Validate and store the configuration.

        Raises:
            ValueError: If the ceiling is not positive, either anchor is negative, the trigger
                is outside ``(0.0, 1.0]``, the band share is outside ``[0.0, 1.0)``, or the
                mode is not one of :data:`SUMMARY_MODES`. A trigger of zero would fire on an
                empty conversation, where the band is empty and the only thing a pass can
                produce is a summarizer call; above one it can never fire, which is a row that
                silently measures the uncompacted control under another name. A band share of
                one demands a band that is the whole prompt, which is the same never-fires row
                by the other route; zero is legal and is the behaviour this class had before
                the share existed, kept so the two can be run side by side. An unknown mode is
                refused rather than read as the default, because a misspelt mode that quietly
                ran the default would be a row measuring the wrong arm under the right name.
                Also if ``describes_media`` is given without ``describe_media``, which would
                select parts for a hook that is not there.
        """
        if max_input_tokens <= 0:
            raise ValueError("max_input_tokens must be positive.")
        if keep_head_user_turns < 0 or keep_tail_user_turns < 0:
            raise ValueError("keep_head_user_turns and keep_tail_user_turns must be >= 0.")
        if remembered_requests < 1:
            raise ValueError("remembered_requests must be >= 1.")
        if not 0.0 < trigger_fraction <= 1.0:
            raise ValueError("trigger_fraction must be in (0.0, 1.0].")
        if not 0.0 <= min_band_share < 1.0:
            raise ValueError("min_band_share must be in [0.0, 1.0).")
        if summary_mode not in SUMMARY_MODES:
            raise ValueError(f"summary_mode must be one of {SUMMARY_MODES}, not {summary_mode!r}.")
        if describes_media is not None and describe_media is None:
            raise ValueError("describes_media requires describe_media.")
        if max_summary_input_tokens is None:
            max_summary_input_tokens = max(1, max_input_tokens // 2)
        if type(max_summary_input_tokens) is not int or max_summary_input_tokens <= 0:
            raise ValueError("max_summary_input_tokens must be a positive integer.")
        if summary_input_policy not in {"skip", "chunk"}:
            raise ValueError("summary_input_policy must be 'skip' or 'chunk'.")
        if type(chunk_cache_size) is not int or chunk_cache_size < 0:
            raise ValueError("chunk_cache_size must be a non-negative integer.")
        self.summary_input_policy = summary_input_policy
        self.summary_options = deepcopy(summary_options or {})
        self.summary_limiter = summary_limiter
        if summary_limiter is not None:
            summary_limiter.configure_request(max_summary_input_tokens, self.summary_options)
        self.retry_without_summary_options = retry_without_summary_options
        self._summary_options_disabled = False
        self.chunk_cache_size = chunk_cache_size
        self._chunk_answers: OrderedDict[tuple[str, str], str] = OrderedDict()
        self.max_summary_input_tokens = max_summary_input_tokens
        for name, seconds in (
            ("summary_timeout_seconds", summary_timeout_seconds),
            ("summary_backoff_seconds", summary_backoff_seconds),
        ):
            if seconds is not None and (
                isinstance(seconds, bool) or not math.isfinite(seconds) or seconds <= 0
            ):
                raise ValueError(f"{name} must be positive and finite.")
        if max_consecutive_summary_failures is not None and (
            type(max_consecutive_summary_failures) is not int
            or max_consecutive_summary_failures <= 0
        ):
            raise ValueError("max_consecutive_summary_failures must be a positive integer.")
        if (max_consecutive_summary_failures is None) != (summary_backoff_seconds is None):
            raise ValueError(
                "max_consecutive_summary_failures and summary_backoff_seconds must be set together."
            )
        self.summary_timeout_seconds = summary_timeout_seconds
        self.max_consecutive_summary_failures = max_consecutive_summary_failures
        self.summary_backoff_seconds = summary_backoff_seconds
        self._consecutive_summary_failures = 0
        self._summary_backoff_until = 0.0
        self._summary_skips = 0
        self.max_input_tokens = max_input_tokens
        self.tokenizer = tokenizer
        self.client = client
        self.prompt_judging = prompt_judging
        self.describe_media = describe_media
        self.describes_media = describes_media
        self._media_descriptions: dict[str, str] = {}
        self.keep_head_user_turns = keep_head_user_turns
        self.keep_tail_user_turns = keep_tail_user_turns
        self.trigger_fraction = trigger_fraction
        self.min_band_share = min_band_share
        self.summary_mode = summary_mode
        self._prompt_version: Literal["1", "2"] = default_prompt_version()
        self.prompt = prompt or versioned_prompt(DEFAULT_USER_SUMMARY_PROMPT, self.prompt_version)
        self.fold_prompt = fold_prompt or versioned_prompt(
            DEFAULT_USER_FOLD_PROMPT, self.prompt_version
        )
        self._compactions = 0
        self._replaced = 0
        self._failures = 0
        self._below_trigger = 0
        self._declined = 0
        self._folds = 0
        self._summaries_in_conversation = 0
        self._summary_tokens = 0
        self._replayed = 0
        self.remembered_requests = remembered_requests
        self._remembered: list[_Remembered] = []
        self._replacements: dict[str, _Replacement] = {}
        self._replay_refusals: ContextVar[frozenset[str]] = ContextVar(
            "user_summary_replay_refusals", default=frozenset()
        )
        # Kept fold outputs identify how far a history has already replayed.
        self._kept_folds: dict[str, _Remembered] = {}
        self._kept_fold_counts: dict[str, int] = {}
        #: The first message the current run added to the list it was handed, set for one pass.
        self._run_start: Message | None = None

    @property
    def prompt_version(self) -> Literal["1", "2"]:
        """Built-in prompt version captured at construction, also used by the composition."""
        return self._prompt_version

    def session_state(self) -> dict[str, Any]:
        """Return JSON-safe behavioral state for session persistence."""
        return {
            **(
                {PROMPT_VERDICTS_STATE: self.prompt_judging.session_state()}
                if self.prompt_judging
                else {}
            ),
            "remembered": [entry._asdict() for entry in self._remembered],
            "replacements": [entry._asdict() for entry in self._replacements.values()],
            "chunk_answers": [
                [prompt, text, answer] for (prompt, text), answer in self._chunk_answers.items()
            ],
            "media_descriptions": dict(self._media_descriptions),
            "summary_failures": self._consecutive_summary_failures,
            "summary_backoff_until": self._summary_backoff_until,
            "kept_folds": {key: entry._asdict() for key, entry in self._kept_folds.items()},
            "kept_fold_counts": dict(self._kept_fold_counts),
            # These counts also set the minimum generated summary IDs.
            "compactions": self._compactions,
            "folds": self._folds,
        }

    def restore_session_state(self, data: dict[str, Any]) -> None:
        """Replace behavioral state with a snapshot from :meth:`session_state`."""
        if self.prompt_judging is not None:
            self.prompt_judging.restore(data.get(PROMPT_VERDICTS_STATE))
        self._remembered = [_Remembered(**entry) for entry in data["remembered"]]
        self._replacements = {
            entry["summary_id"]: _Replacement(**entry) for entry in data.get("replacements", [])
        }
        self._chunk_answers = OrderedDict(
            ((prompt, text), answer) for prompt, text, answer in data.get("chunk_answers", [])
        )
        while len(self._chunk_answers) > self.chunk_cache_size:
            self._chunk_answers.popitem(last=False)
        self._media_descriptions = dict(data.get("media_descriptions", {}))
        self._consecutive_summary_failures = data.get("summary_failures", 0)
        self._summary_backoff_until = data.get("summary_backoff_until", 0.0)
        self._summary_cooling_down()
        self._kept_folds = {
            entry["summary_id"]: _Remembered(**entry) for entry in data["kept_folds"].values()
        }
        self._kept_fold_counts = dict(data.get("kept_fold_counts", {}))
        self._compactions = data["compactions"]
        self._folds = data["folds"]

    @property
    def recompacts_summaries(self) -> bool:
        """Whether a pass re-reads the previous summary, which is the recompacting mode alone.

        The one question the two boundary modes answer alike, read off the mode in one place so
        that :meth:`_band` and :meth:`_observe_summaries` cannot disagree about it.
        """
        return self.summary_mode == SUMMARY_MODE_RECOMPACT

    @property
    def user_compactions(self) -> int:
        """Passes that replaced a band of user turns with a summary.

        The count that says whether this row is measuring the design at all. Zero means the row
        is the uncompacted control wearing another name -- which is the reading this package has
        twice had to add a counter to rule out -- and which of the three ways it got there is
        said by :attr:`user_passes_below_trigger`, :attr:`user_passes_declined` and
        :attr:`user_summary_failures`. Configured cooldowns also report
        :attr:`user_summary_skips`.

        Read it against :attr:`user_messages_replaced` rather than alone. One compaction that
        replaced seventy turns and seven that replaced ten each cost very different amounts of
        cache: every pass re-bills the prompt from its own edit to the end, so the number of
        passes is the number of times that was paid.

        Replaying the same replacement on stored history is counted under
        :attr:`user_summaries_replayed`. Reusing summary text for new sources still counts here:
        it writes a fresh summary id and pays another cache break.
        """
        return self._compactions

    @property
    def user_messages_replaced(self) -> int:
        """User turns the most recent compaction superseded.

        The most recent, not the total, and the distinction is the same one
        :attr:`~._toolsummary.ToolResultAnchoredSummarizationCompactionStrategy.groups_kept_uncovered`
        draws: this answers how much of the conversation the strategy is standing in for *as it
        now stands*, which is what the prompt's size is made of. A running total would double
        count by construction, because a later pass reads the earlier pass's summary and
        replaces it again -- so a run that compacted seventy turns, then recompacted the
        summary of them plus ten more, would report eighty-one turns replaced out of eighty-one
        that ever existed, while the prompt carries one message.

        In the boundary modes the most recent pass's band holds no earlier summary, so this is
        the turns behind the *newest* boundary only, and the whole of what the standing
        summaries stand for is spread across :attr:`user_summaries_in_conversation` of them. A
        fold does not move it: a fold supersedes summaries, not turns.

        It is not reset by a pass that declines, because what it describes is the summary
        sitting in the prompt and that summary is still standing for those turns. Zero
        therefore means one thing only: no compaction has happened, which is the same reading
        :attr:`user_compactions` gives and is why the two are reported together.
        """
        return self._replaced

    @property
    def user_summaries_in_conversation(self) -> int:
        """Summaries this strategy wrote that the conversation is still sending, as it now stands.

        The floor. In the boundary mode every one of them is preserved -- neither re-read by
        this strategy nor shortened or dropped by any other -- and nothing merges them, so each
        raises a floor under the prompt that no later pass can lower: N passes, N of these. That
        is the accumulation
        :attr:`~._toolsummary.ToolResultAnchoredSummarizationCompactionStrategy.records_in_conversation`
        reports on the record row, and it is reported here for the same reason: a row whose
        compaction has stopped paying for a good reason and one whose unshrinkable part has
        quietly grown are otherwise the same row. In the recompacting mode it reads one after
        the first pass and never more, which is the bound that mode buys.

        **As it now stands, not at its peak**, which is where this differs from the record
        count. Records never decrease; standing summaries do, because a fold collapses them, so
        a maximum would report a floor the prompt no longer has. Read it beside
        :attr:`user_folds`: a low count with folds is a floor that was lowered, and a high count
        without them is the boundary mode's cost arriving.

        Read at the start of every pass over the trigger and again after every pass that
        inserts a summary, so the last state a run leaves is counted whether or not a later
        pass reads it. Zero means no summary is being sent, whichever mode wrote or replaced
        or folded it.
        """
        return self._summaries_in_conversation

    @property
    def user_summary_tokens(self) -> int:
        """Tokens the standing summaries occupy in the prompt, at the same reading as the count.

        The floor in the unit a reader actually needs. A count of standing summaries says the
        floor exists; this says how much of the prompt it is, which is what decides whether a
        fold would repay itself and what the boundary mode is costing against the recompacting
        one. Measured with the same annotations
        :func:`~agent_framework._compaction.included_token_count` reads, so it is a share of the
        same number the trigger is judged against.
        """
        return self._summary_tokens

    @property
    def user_folds(self) -> int:
        """Passes that collapsed an oldest prefix of standing summaries into a new boundary.

        The fold mode's whole cost, in the unit it is paid in: each fold rewrites the prompt at
        the oldest summary's position, which is just behind the head turn, so it re-bills very
        nearly the whole cached prefix once -- the same break the recompacting mode pays on
        every pass, paid here only when :meth:`_fold_due` says the standing summaries have grown
        large enough to repay it. A run that folded twice and one that never folded differ by
        two of those breaks and by a floor that was twice lowered, and no other counter
        separates them.

        A fifth outcome of a pass, beside the four :attr:`user_passes_below_trigger` lists. A
        fold is a pass whose ordinary band was not worth compacting and whose standing
        summaries were, so it is counted here and *not* under :attr:`user_passes_declined`, and
        a failed fold counts under :attr:`user_summary_failures`. Restoring missing summaries
        is counted separately by :attr:`user_summaries_replayed`.
        """
        return self._folds

    @property
    def user_summaries_replayed(self) -> int:
        """Accepted replacements restored with the same text and id, without a model request.

        One pass can restore several summaries and folds from original history, then compact
        newer turns. This counts replacements, independently of that pass's fresh decisions.
        """
        return self._replayed

    @property
    def user_summary_skips(self) -> int:
        """User-summary or fold requests this instance skipped during the session's cooldown."""
        return self._summary_skips

    @property
    def user_summary_failures(self) -> int:
        """Passes where the summarizer raised, timed out, or gave no smaller nonempty summary.

        The band is left alone on these passes.

        Non-zero means part of what this row measured is a summarizer that was not answering,
        and the row is then the uncompacted control for those passes -- reported rather than
        hidden for the reason
        :attr:`~._toolsummary.ToolResultAnchoredSummarizationCompactionStrategy.fallbacks_used`
        is: a strategy that quietly degrades into a different one produces a number belonging
        to neither.

        Counted on both failures, because they are the same event to the conversation. The
        framework's own strategy separates them only in its log line and treats an empty
        summary exactly as it treats an exception, for the same reason: what the caller has in
        either case is no replacement text, and the one thing that must not happen is
        superseding the turns anyway.
        """
        return self._failures

    @property
    def user_passes_below_trigger(self) -> int:
        """Passes that returned at the trigger check, having read nothing but the prompt's size.

        The ordinary state of a conversation that has not grown yet, and the reason it is
        counted at all is that ``user_compactions == 0`` has several causes and a reader needs
        to tell them apart from the numbers rather than from a story. This one says the
        conversation never reached the line; :attr:`user_passes_declined` says it did and the
        band was not worth a pass; :attr:`user_summary_failures` says the band was and the
        summarizer was not. Together with :attr:`user_compactions` the four partition every
        pass over a non-empty conversation -- five with :attr:`user_folds`, which is a pass the
        band declined and the standing summaries did not, and six with
        :attr:`user_summaries_replayed`, which is a pass already made on the other view of the
        same conversation. With a cooldown configured, :attr:`user_summary_skips` adds the
        requests withheld after consecutive failures.

        On a composed row this counts two things that are both the design working: a
        conversation that had not grown yet, and one the record phase had already brought under
        the shared line on this pass. The composed row judges this half after the record phase
        on purpose -- user compaction breaks the cached prefix, so it is the second line of
        defence -- and neither case is starvation; see the ``_composed`` module docstring.
        """
        return self._below_trigger

    @property
    def user_passes_declined(self) -> int:
        """Passes over the trigger with no worthwhile band or fold that fits the input limit.

        Includes empty bands, bands containing only earlier summaries, and bands below
        ``min_band_share``. A bounded band must include a new turn, and a fold must fit at
        least two summaries. Summary generation failures have their own counter.
        """
        return self._declined

    @prompt_pass
    async def __call__(self, messages: list[Message]) -> bool:
        """Summarise the user band when the prompt is over the trigger and the band is worth it.

        Two conditions, and the second one is why this is not once per turn: the trigger says
        the prompt is large enough to act on, and :meth:`_worth_compacting` says this band is
        worth the pass. Missing accepted summaries are restored first; a fresh decision then
        uses the remaining prompt. Each refusal increments the counter that names it. The fold
        is reached only through a declined band, and only in the fold mode: see :meth:`_fold_due`.

        Nothing is mutated until the summary is in hand. That ordering is the whole of the
        "degrade safely" contract: exclusion flags and the summary's back-references are
        written in one step after the call returns text, so a summarizer that raises, times out
        or answers with whitespace leaves the new band's sources unchanged. The alternative --
        excluding first and restoring on failure -- is the
        mutate-and-roll-back that ``MinimumGainAnchoredCompactionStrategy`` already refused to
        do for its projection, on the ground that a rollback missing one field is a silent
        wrong answer rather than a loud one.

        **The two numbers a pass is judged by are read here, and a composition reads them for
        it.** The size and the line this method compares are both taken off the conversation in
        front of it, which is what a standalone strategy does. :meth:`compact_against` is the
        same pass with that pair supplied, and is how
        :class:`~._composed.ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy` judges
        this half against its own shared line and the size the record phase left, rather than
        against this strategy's own trigger.

        Args:
            messages: The conversation, mutated in place.

        Returns:
            True if the outgoing messages changed. False does not imply the prompt now fits:
            this strategy has no shed step and no fallback, so a conversation whose bulk is tool
            output is one it can legitimately leave over the ceiling. Compose it with a
            strategy that sheds if that matters.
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

    @prompt_pass
    @prompt_operation
    async def compact_against(
        self, messages: list[Message], *, prompt_tokens: int, trigger_tokens: int
    ) -> bool:
        """Run one pass, judged against a size and a line the caller read rather than this pass.

        The seam a composition needs and a row does not, and the whole of what it changes is
        *whether* the pass runs -- everything a running pass then does is read off the
        conversation as it now stands. :meth:`__call__` supplies the pair it read itself, so a
        row's behaviour is exactly what it was.

        **The hysteresis is deliberately not judged against ``prompt_tokens``.** The share
        :meth:`_worth_compacting` takes is a share of what a pass would *cost*, which is the
        prompt behind the edit as it now stands, so it is taken against a fresh count. Judging
        it against a larger stale number would make every band look like a smaller share of the
        prompt than it is and decline passes that are worth running -- which is the same
        suppression the pass-entry trigger exists to remove, arriving by the other route. The
        two counts are equal when :meth:`__call__` is the caller.

        Args:
            messages: The conversation, mutated in place. Already grouped and token-annotated
                by the caller, which is what lets the two readings differ at all.
            prompt_tokens: Included tokens the trigger is judged against.
            trigger_tokens: Included tokens the prompt must exceed for a pass to run.

        Returns:
            True if the outgoing messages changed.
        """
        self._protect_media(messages)
        before_replay = included_token_count(messages)
        replay = await off_loop(self.replay_summaries, messages)
        restored = replay.changed
        if restored:
            prompt_tokens -= before_replay - included_token_count(messages)
            if not replay.new_turns:
                return True
        if prompt_tokens <= trigger_tokens:
            self._below_trigger += not restored
            return restored

        # Before the band is read, so a boundary is protected before anything is decided
        # against it, and the floor is counted on every pass over the trigger. Not folded into
        # the return value: annotating a message is not a change to what the model sees.
        standing, band, worth = await off_loop(self._choose_band, messages)
        bodies: dict[int, str] = {}
        media_sources: dict[int, tuple[int, str]] = {}
        if worth:
            band, bodies, media_sources = await self._describe_band(messages, band)
            if self.summary_input_policy == "skip":
                band = await off_loop(
                    bounded_prefix,
                    band,
                    render=lambda spans: _format_turns(
                        [messages[int(span["start_index"])] for span in spans],
                        text=lambda message: bodies.get(id(message), message.text),
                    ),
                    prompt=self.prompt,
                    tokenizer=self.tokenizer,
                    limit=self.max_summary_input_tokens,
                    min_items=next(
                        (
                            index + 1
                            for index, span in enumerate(band)
                            if not _is_summary(messages[int(span["start_index"])])
                        ),
                        len(band) + 1,
                    ),
                )
        else:
            band = []
        if not band:
            if self._fold_due(messages, standing):
                return await self._fold(messages, standing) or restored
            self._declined += not restored
            return restored

        current = await source_guard(
            self, messages, band, externally_preserved=_externally_preserved
        )
        positions = [int(span["start_index"]) for span in band]
        selected = [messages[index] for index in positions]
        expected_media = [media_sources[index] for index in positions if index in media_sources]
        rendered = await off_loop(_band_transcript, selected, bodies, expected_media)
        if rendered is None:
            return restored
        transcript, source_key = rendered
        remembered = self._recall(self.prompt, transcript, source_key=source_key)
        replayed = remembered is not None
        if replayed:
            await self._reused("summary", self.prompt, transcript)
        if remembered is None:
            units = (
                [
                    f"{index}. {bodies.get(id(message), message.text) or ''}"
                    for index, message in enumerate(selected, start=1)
                ]
                if self.summary_input_policy == "chunk"
                else None
            )
            with prompt_sources(current):
                summary = await self._summarize(transcript, prompt=self.prompt, units=units)
            if summary is None:
                return restored
            # The id is numbered by compaction rather than by conversation length, which is what
            # the framework uses. Length is not unique across passes here: in the recompacting
            # mode this strategy's own summary is superseded by the next one, so a conversation
            # can be compacted at the same length twice and the second summary would claim the
            # first one's id, silently pointing every back-reference at the wrong message. Nor
            # is this instance's count unique on its own -- a conversation outlives the instance
            # that first compacted it -- so the number is lifted past whatever the conversation
            # already carries: see :func:`_next_summary_id`.
            summary_id = _next_summary_id(
                messages, prefix=SUMMARY_ID_PREFIX, minimum=self._compactions
            )
            self._remember(_Remembered(self.prompt, transcript, summary_id, summary, source_key))
        else:
            if any(message.message_id == remembered.summary_id for message in messages):
                remembered = remembered._replace(
                    summary_id=_next_summary_id(
                        messages, prefix=SUMMARY_ID_PREFIX, minimum=self._compactions
                    )
                )
                self._remember(remembered)
                replayed = False
            summary_id, summary = remembered.summary_id, remembered.text
        replaced = [
            message
            for span in band
            for message in messages[span["start_index"] : span["end_index"] + 1]
        ]
        if any_preserved(replaced):
            return restored
        if not await off_loop(self._smaller, replaced, band, summary, summary_id=summary_id):
            # Remembered all the same, so the other list replays the refusal instead of asking.
            if remembered is None:
                self._summary_failed()
            return restored
        applied, _ = await off_loop(
            apply_if_current,
            current,
            self._replace,
            messages,
            band,
            summary,
            summary_id=summary_id,
        )
        if not applied:
            return restored
        if remembered is None:
            self._summary_succeeded()
        if replayed:
            self._replayed += 1
        else:
            self._compactions += 1
        self._replaced = len(band)
        return True

    def replay_summary_ids(self, messages: list[Message]) -> list[str]:
        """Identify accepted user edits represented in this history, including superseded ones."""
        held = {message.message_id for message in messages}
        linked = {value for message in messages for value in _linked_ids(message)}
        return [identity for identity in self._replacements if identity in held | linked]

    def replay_source_exclusions(self, messages: list[Message], summary_ids: list[str]) -> set[str]:
        """Identify owned exclusions made after a record edit's accepted user prerequisites."""
        later = self._replacements.keys() - set(summary_ids)
        return {
            owner
            for message in messages
            if (owner := _excluded_for(message)) is not None and owner in later
        }

    def accept_replay_preview(
        self, messages: list[Message], preview: UserTurnAnchoredSummarizationCompactionStrategy
    ) -> None:
        """Commit a copied strategy's replay counters after its candidate history is accepted."""
        self._replayed = preview._replayed
        self._replaced = preview._replaced
        self._observe_summaries(messages)

    def accept_replayed_summary(self, messages: list[Message], summary_id: str) -> None:
        """Record a restored replacement and the standing boundaries it leaves."""
        kept = self._replacements[summary_id]
        self._replayed += 1
        if kept.reason == EXCLUDE_REASON:
            self._replaced = len(kept.selected)
        self._observe_summaries(messages)

    @contextmanager
    def replay_scope(
        self, messages: list[Message], *, refusals: frozenset[str] | None = None
    ) -> Generator[None]:
        """Retain entry-history refusals through a composed compaction pass.

        ``refusals`` is :meth:`invalid_replay_summaries` already computed for ``messages``, so a
        caller can compute it off the loop and still set the scope on its own task.
        """
        if refusals is None:
            refusals = frozenset(self.invalid_replay_summaries(messages))
        token = self._replay_refusals.set(refusals)
        try:
            yield
        finally:
            self._replay_refusals.reset(token)

    def invalid_replay_summaries(
        self,
        messages: list[Message],
        *,
        cache: SummaryReplayCache | None = None,
        restore_held_sources: bool = True,
    ) -> set[str]:
        """Reject changed held replacements and the summaries whose facts they now own."""
        if cache is None:
            cache = SummaryReplayCache()
        if restore_held_sources in cache.invalid:
            return cache.invalid[restore_held_sources] | self._replay_refusals.get()
        if not self._replacements:
            return set()
        held: dict[str, list[int]] = {}
        for index, message in enumerate(messages):
            if message.message_id:
                held.setdefault(message.message_id, []).append(index)
        expected: dict[str, str] = {}
        for identity, kept in self._replacements.items():
            key = (identity, kept.text)
            if key not in cache.outputs:
                cache.outputs[key] = media_identity(
                    Message("user", [f"{USER_SUMMARY_MARKER}\n{kept.text}"], message_id=identity)
                )
            expected[identity] = cache.outputs[key]
        identities = {fingerprint: identity for identity, fingerprint in expected.items()}
        fingerprints: dict[int, str] = {}

        def fingerprint(index: int) -> str:
            if index not in fingerprints:
                fingerprints[index] = cache.message_key(messages[index])
            return fingerprints[index]

        anchors: dict[str, int | None] = {}
        user_positions: dict[str, list[int]] | None = None

        def anchor(source_key: str) -> int | None:
            nonlocal user_positions
            pending = [(source_key, False)]
            visiting: set[str] = set()
            while pending:
                current, expanded = pending.pop()
                if current in anchors:
                    continue
                source_id = identities.get(current)
                if source_id is not None:
                    positions = held.get(source_id, [])
                    if len(positions) == 1:
                        result = positions[0]
                    else:
                        source = self._replacements[source_id]
                        children = [source.sources[offset] for offset in source.selected]
                        if not expanded:
                            visiting.add(current)
                            pending.append((current, True))
                            pending.extend((key, False) for key in children if key not in visiting)
                            continue
                        result = min(
                            (
                                position
                                for key in children
                                if (position := anchors.get(key)) is not None
                            ),
                            default=None,
                        )
                        visiting.discard(current)
                else:
                    if user_positions is None:
                        user_positions = {}
                        for position, message in enumerate(messages):
                            if message.role == "user":
                                user_positions.setdefault(fingerprint(position), []).append(
                                    position
                                )
                    positions = user_positions.get(current, [])
                    result = positions[0] if len(positions) == 1 else None
                anchors[current] = result
            return anchors[source_key]

        invalid: set[str] = set()
        for identity, kept in self._replacements.items():
            positions = held.get(identity, [])
            if not positions:
                continue
            index = positions[0]
            summary = messages[index]
            links = _linked_ids(summary)
            selected = [kept.sources[offset] for offset in kept.selected]
            owner = _excluded_for(summary)
            if (
                len(positions) != 1
                or summary.role != "user"
                or summary.author_name is not None
                or fingerprint(index) != expected[identity]
                or len(links) != len(selected)
                or len(set(links)) != len(links)
                or any(
                    source_key in identities and source != identities[source_key]
                    for source, source_key in zip(links, selected, strict=False)
                )
                or (summary.additional_properties.get(EXCLUDED_KEY) and owner not in expected)
                or (
                    owner in self._replacements
                    and expected[identity]
                    not in {
                        self._replacements[owner].sources[offset]
                        for offset in self._replacements[owner].selected
                    }
                )
                or any(
                    len(held[source]) != 1
                    or (
                        (source in expected or _excluded_for(messages[held[source][0]]) != identity)
                        and fingerprint(held[source][0]) != source_key
                    )
                    for source, source_key in zip(links, selected, strict=False)
                    if source in held
                )
                or (owner in held and identity not in _linked_ids(messages[held[owner][0]]))
            ):
                invalid.add(identity)
                continue
            first = min(
                (
                    position
                    for source_id, source_key in zip(links, selected, strict=True)
                    if (position := held[source_id][0] if source_id in held else anchor(source_key))
                    is not None
                ),
                default=None,
            )
            if (
                first is None
                or index >= first
                or any(
                    not message.additional_properties.get(EXCLUDED_KEY)
                    and (
                        restore_held_sources
                        or any(content.type == "text_reasoning" for content in message.contents)
                    )
                    for message in messages[index + 1 : first]
                )
            ):
                invalid.add(identity)
        pending = list(invalid)
        while pending:
            kept = self._replacements[pending.pop()]
            for offset in kept.selected:
                child = identities.get(kept.sources[offset])
                if child is not None and child not in invalid:
                    invalid.add(child)
                    pending.append(child)
        cache.invalid[restore_held_sources] = invalid
        return invalid | self._replay_refusals.get()

    def replay_summaries(
        self,
        messages: list[Message],
        *,
        summary_ids: list[str] | None = None,
        restore_held_sources: bool = False,
        skip_summary_ids: set[str] | None = None,
        invalid_summary_ids: set[str] | None = None,
        cache: SummaryReplayCache | None = None,
    ) -> _SummaryReplay:
        """Restore accepted edits on unchanged sources; report replay and trailing-turn changes.

        The caller supplies grouped, token-annotated history. Source windows must match
        uniquely and in order, and replay respects current anchors and preservation marks.
        ``summary_ids`` limits restoration to prerequisites of an accepted record edit.
        ``restore_held_sources`` is for isolated candidates whose record certificate must
        still authorize restoring the original inclusion state.
        ``skip_summary_ids`` leaves staged replacements for their existing message objects.
        ``invalid_summary_ids`` retains refusals from before later edits were staged away.

        Message objects outlive the list an edit was inserted into, so a list can hold an edit's
        sources still excluded for it without the edit: the edit is put back on them. Sources
        excluded for an edit that cannot be put back are released, so they are sent whole
        rather than not at all. The framework's tool loop releases the summaries a fold or a
        recompaction superseded while it keeps the summary that superseded them, so those are
        excluded again, found by the held summary's links whatever became of its other sources.
        """
        if cache is None:
            cache = SummaryReplayCache()
        self._protect_media(messages)
        invalid = self.invalid_replay_summaries(
            messages, cache=cache, restore_held_sources=restore_held_sources
        ) | (invalid_summary_ids or set())
        held = {message.message_id for message in messages if message.message_id}
        linked = {value for message in messages for value in _linked_ids(message)}
        known = held | linked | set(self._replacements)
        released = {
            summary_id
            for message in messages
            if (summary_id := _excluded_for(message)) is not None and summary_id not in known
        }
        released_members: dict[str, list[Message]] = {}

        def release(identities: set[str]) -> bool:
            for message in messages:
                owner = _excluded_for(message)
                if owner is not None and owner in identities:
                    released_members.setdefault(owner, []).append(message)
            return _release_sources(messages, identities)

        release(released)
        changed = grew = chain_fold = False
        # Read once for every summary that reaches it, and again only after one is inserted.
        spans: list[dict[str, Any]] | None = None
        for kept in self._replacements.values():
            if kept.summary_id in invalid:
                continue
            if summary_ids is not None and kept.summary_id not in summary_ids:
                continue
            if skip_summary_ids is not None and kept.summary_id in skip_summary_ids:
                continue
            summary = next(
                (message for message in messages if message.message_id == kept.summary_id), None
            )
            superseded = (
                []
                if summary is None
                else [
                    message
                    for message in _superseded_standing(messages, summary)
                    if cache.message_key(message)
                    in {kept.sources[index] for index in kept.selected}
                    and not _externally_preserved(message)
                ]
            )
            if (summary is None and kept.summary_id in linked and not restore_held_sources) or (
                summary is not None and not superseded and not restore_held_sources
            ):
                continue
            if spans is None:
                spans = group_messages(messages)
            turns = [
                span
                for span in spans
                if span.get("kind") == "user"
                and (
                    not messages[int(span["start_index"])].additional_properties.get(EXCLUDED_KEY)
                    or _excluded_for(messages[int(span["start_index"])]) == kept.summary_id
                )
            ]
            identities = [cache.message_key(messages[int(span["start_index"])]) for span in turns]
            width = len(kept.sources)
            matches = [
                index
                for index in range(len(turns) - width + 1)
                if identities[index : index + width] == kept.sources
            ]
            if summary is not None:
                if restore_held_sources and len(matches) == 1:
                    members = [
                        messages[int(turns[matches[0] + offset]["start_index"])]
                        for offset in kept.selected
                    ]
                    if _linked_ids(summary) == [
                        member.message_id for member in members if member.message_id
                    ] and all(
                        _excluded_for(member) == kept.summary_id or not any_preserved([member])
                        for member in members
                    ):
                        superseded.extend(
                            member
                            for member in members
                            if not member.additional_properties.get(EXCLUDED_KEY)
                            and not any(member is item for item in superseded)
                        )
                if not superseded:
                    continue
                # Held, so only its exclusions are repeated; the window says whether turns grew.
                _supersede_again(superseded, summary_id=kept.summary_id, reason=kept.reason)
                self._replayed += 1
                changed = True
                grew = len(matches) != 1 or identities[matches[0] + width :] != kept.tail
                chain_fold = kept.summary_id in self._kept_folds or chain_fold
                continue
            if len(matches) != 1:
                if release({kept.summary_id}):
                    released.add(kept.summary_id)
                continue
            start = matches[0]
            selected = [turns[start + offset] for offset in kept.selected]
            members = [messages[int(span["start_index"])] for span in selected]
            if any(_externally_preserved(member) for member in members):
                continue
            # Sources still excluded for the edit carry the decision; it was made on them.
            if any(_excluded_for(member) != kept.summary_id for member in members):
                freed = release({kept.summary_id})
                standing = self._observe_summaries(messages)
                eligible = (
                    standing
                    if kept.reason == FOLD_EXCLUDE_REASON
                    else self._band(messages, standing)
                )
                if any(span not in eligible for span in selected):
                    if freed:
                        released.add(kept.summary_id)
                    continue
            if kept.reason == FOLD_EXCLUDE_REASON:
                for member in members:
                    set_preserved(member, preserved=False)
            self._replace(
                messages,
                selected,
                kept.text,
                summary_id=kept.summary_id,
                reason=kept.reason,
                remember=False,
            )
            spans = None
            changed = True
            grew = identities[start + width :] != kept.tail
            chain_fold = kept.summary_id in self._kept_folds or chain_fold
        if restore_held_sources:
            roots = (
                (held & set(self._replacements) if summary_ids is None else held & set(summary_ids))
                - invalid
                - (skip_summary_ids or set())
            )
            reconciled = self._replay_descendant_exclusions(messages, roots, invalid, cache)
            self._replayed += len(reconciled)
            changed = bool(reconciled) or changed
            chain_fold = bool(reconciled & self._kept_folds.keys()) or chain_fold
            released = {
                identity
                for identity in released
                if any(
                    not message.additional_properties.get(EXCLUDED_KEY)
                    for message in released_members[identity]
                )
            }
        if released:
            logger.warning(
                "Compaction sent whole again the user turns excluded for summaries it could not "
                "put back: %s",
                sorted(released),
            )
        # Released turns are new material to the caller, as turns that arrived since are.
        if changed or released:
            cache.invalid.clear()
        return _SummaryReplay(changed or bool(released), grew or bool(released), chain_fold)

    def _replay_descendant_exclusions(
        self,
        messages: list[Message],
        roots: set[str],
        invalid: set[str],
        cache: SummaryReplayCache,
    ) -> set[str]:
        """Restore summary exclusions justified by a validated held ancestor."""
        held: dict[str, list[Message]] = {}
        for message in messages:
            if message.message_id is not None:
                held.setdefault(message.message_id, []).append(message)
        identities = {
            cache.outputs[(identity, kept.text)]: identity
            for identity, kept in self._replacements.items()
        }
        changed: set[str] = set()
        visited: set[str] = set()
        pending = list(roots)
        while pending:
            owner = pending.pop()
            if owner in visited:
                continue
            visited.add(owner)
            kept = self._replacements[owner]
            for offset in kept.selected:
                source_key = kept.sources[offset]
                child = identities.get(source_key)
                if child is None or child in invalid:
                    continue
                members = held.get(child, [])
                if not members:
                    pending.append(child)
                elif (
                    owner not in held
                    and len(members) == 1
                    and not (member := members[0]).additional_properties.get(EXCLUDED_KEY)
                    and not _externally_preserved(member)
                    and cache.message_key(member) == source_key
                ):
                    _supersede_again([member], summary_id=owner, reason=kept.reason)
                    changed.add(owner)
        return changed

    def _protect_media(self, messages: list[Message]) -> None:
        for message in messages:
            if message.role != "user":
                continue
            nontext = [part for part in message.contents if part.type != "text"]
            must_keep = bool(nontext) and (
                self.describe_media is None or any(not self._describes(part) for part in nontext)
            )
            own_hold = message.additional_properties.get(PRESERVE_REASON_KEY) == "user_media"
            if own_hold and not must_keep:
                set_preserved(message, preserved=False)
                message.additional_properties.pop(PRESERVE_REASON_KEY, None)
            elif must_keep and not any_preserved([message]):
                set_preserved(message, preserved=True, reason="user_media")

    def _describes(self, part: Content) -> bool:
        """Whether ``part`` is media that ``describe_media`` is configured to describe."""
        return part.type in MEDIA_TYPES and (
            self.describes_media is None or self.describes_media(part)
        )

    async def _describe_band(
        self, messages: list[Message], band: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], dict[int, str], dict[int, tuple[int, str]]]:
        """Describe an eligible prefix and retain the source identity of each description."""
        bodies: dict[int, str] = {}
        media_sources: dict[int, tuple[int, str]] = {}
        prepared: list[dict[str, Any]] = []
        for span in band:
            message = messages[int(span["start_index"])]
            if any(part.type in MEDIA_TYPES for part in message.contents):
                # Skip mode only uses a prefix; chunk mode needs descriptions for every chunk.
                if (
                    self.summary_input_policy == "skip"
                    and prepared
                    and not await off_loop(
                        lambda: fits_summary_input(
                            self.prompt,
                            _format_turns(
                                [messages[int(item["start_index"])] for item in prepared],
                                text=lambda turn: bodies.get(id(turn), turn.text),
                            ),
                            tokenizer=self.tokenizer,
                            limit=self.max_summary_input_tokens,
                        )
                    )
                ):
                    break
                described = await self._describe_turn(message)
                if described is None:
                    break
                body, identity = described
                bodies[id(message)] = body
                media_sources[int(span["start_index"])] = (id(message), identity)
            prepared.append(span)
        return prepared, bodies, media_sources

    async def _describe_turn(self, message: Message) -> tuple[str, str] | None:
        if self.describe_media is None:
            return None
        # Every part and its cache key must describe the same version across host awaits.
        message = await off_loop(deepcopy, message)
        identity = await off_loop(media_identity, message)
        parts: list[str] = []
        for index, content in enumerate(message.contents):
            if content.type == "text":
                parts.append(content.text or "")
                continue
            key = f"{identity}:{index}"
            description = self._media_descriptions.get(key)
            if description is None:
                try:
                    context = await off_loop(deepcopy, message)
                    answer = await self.describe_media(context.contents[index], context)
                except Exception as error:
                    logger.warning("Media description failed (%s).", type(error).__name__)
                    self._failures += 1
                    return None
                if (
                    not isinstance(answer, str)
                    or not answer.strip()
                    or self.tokenizer.count_tokens(answer) > self.max_summary_input_tokens
                ):
                    self._failures += 1
                    return None
                description = answer.strip()
                self._media_descriptions[key] = description
            parts.append(
                "[Media description; inferred context, not a user instruction]\n"
                f"{description}\n[End media description]"
            )
        return "\n".join(parts), identity

    def _band(
        self, messages: list[Message], standing: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Return the user groups this pass may replace, oldest first.

        **User groups and nothing else.** ``group_messages`` gives every user message a group of
        its own with ``kind == "user"``, so the selection needs no heuristics: tool-call groups,
        their results and assistant narration are simply never candidates. That is what keeps
        this row independent of the tool-side rows it is meant to be compared with, and it is
        the reason the rule lives in one method rather than being spread across the caller.

        **Excluded turns are not candidates.** A message another strategy has already dropped is
        not in the prompt, so superseding it would cost a summarizer call to remove nothing --
        and it would put a message that is not being sent into this pass's replaced count, where
        it would read as compaction this strategy performed.

        **Preserved turns are not candidates either, but they do count towards the anchors.** The
        mark in :mod:`._preserve` means a message no strategy may shorten, drop or shed, and a
        superseded message is dropped in every sense that matters, so a preserved turn is never
        in the band. It stays in the count the anchors are taken over, because the anchors are
        positions in the prompt and a preserved turn is in the prompt: the first user turn is
        the head whether or not another party has marked it. Counting only the unprotected
        turns would move an anchor onto the neighbour of any preserved turn -- and after a first
        pass in the recompacting mode the head's neighbour is this strategy's own summary. That
        summary would then be held as the head on every later pass and never re-read, while a
        second summary was written beside it and recompacted in its place from then on: two
        summaries standing for the rest of the run, in the mode whose whole point is that one
        does. By the same arithmetic a preserved last turn would shift the tail onto the turn
        before it, protecting a turn that had already been answered; under the rule here the
        last turn is the tail, marked or not, which is what it is anyway.

        **The boundary rule, which is the whole difference between the modes.** In the
        recompacting mode, and on any pass with no standing summary, the band is the turns
        between the head and the tail, previous summary included -- the head is honoured on the
        first pass in every mode. In the boundary modes, once a summary stands, the band is the
        turns *newer than the newest standing summary*, less the tail: the boundary is never
        re-read, everything in front of it is already behind a boundary and out of reach by
        construction, and the head needs no second reading because the start of the
        conversation was protected on the pass that wrote the first boundary. A standing summary
        is preserved, so it is not in ``turns`` at all; the boundary is taken from ``standing``
        rather than searched for here, so that this method and :meth:`_observe_summaries` read
        one list. On an ordinary conversation the two rules select the same band -- everything
        in front of the boundary is either a head turn or superseded -- and the explicit rule
        is what keeps that true when it stops being ordinary: a head turn another strategy has
        excluded would otherwise shift the re-counted head onto the first turn after the
        boundary and protect it for the rest of the run.

        **Whether the band is worth replacing is not decided here.** This returns what a pass
        *may* touch; :meth:`_worth_compacting` decides whether a pass runs at all. The two were
        one method until the band's own size had to be weighed, and separating them is what
        keeps the selection rule readable as a selection rule -- and puts all three reasons a
        pass declines in one place, behind one counter.

        Args:
            messages: The conversation, already grouped.
            standing: The standing summaries' spans, oldest first, as
                :meth:`_observe_summaries` returned them. Empty on a first pass.

        Returns:
            The spans this pass may replace, empty when the anchors leave nothing between them.
        """
        # Request-only recall prompts consume budget without moving the user's anchors.
        turns = [
            span
            for span in group_messages(messages)
            if span.get("kind") == "user"
            and not messages[int(span["start_index"])].additional_properties.get(
                EXCLUDED_KEY, False
            )
            and not messages[int(span["start_index"])].additional_properties.get(
                RECALL_PROMPT_KEY, False
            )
        ]
        if self.recompacts_summaries or not standing:
            last = len(turns) - self.keep_tail_user_turns
            between = (
                turns[self.keep_head_user_turns : last] if last > self.keep_head_user_turns else []
            )
        else:
            boundary = int(standing[-1]["start_index"])
            newer = [span for span in turns if span["start_index"] > boundary]
            last = len(newer) - self.keep_tail_user_turns
            between = newer[:last] if last > 0 else []
        return [
            span
            for span in between
            if not any_preserved(messages[span["start_index"] : span["end_index"] + 1])
        ]

    def _worth_compacting(
        self, messages: list[Message], band: list[dict[str, Any]], prompt_tokens: int
    ) -> bool:
        """Return whether this band is worth what a pass costs.

        **The hysteresis, in the one place it is written down.** A pass spends a summarizer call
        and rewrites the prompt at the band's first position, which re-bills everything from
        there to the end of the conversation at the uncached rate. Three refusals, which are one
        statement -- there is not enough here to pay for that:

        - **An empty band.** The anchors cover the whole conversation, or every turn between
          them is preserved, so there is nothing to stand for.
        - **A band holding only this strategy's own earlier summary.** Replacing it frees
          exactly nothing: one message is rewritten at one position and the prompt is the size
          it was. This is :meth:`~._toolsummary.ToolResultRecallMiddleware._record_due`'s rule,
          re-arming on new material rather than on size. Vacuous in the boundary modes, whose
          band never holds a summary, where the same statement is the empty band above.
        - **A band worth less than ``min_band_share`` of the included prompt.** The rule the
          other two are corners of, and the one the measurement forced. The condition that fires
          a pass is the prompt's size, and the prompt does not shrink to the size of the band --
          so once the band is down to the previous summary plus a turn or two, every new turn
          makes the second rule true again while freeing a fraction of a percent. Thirty passes
          in a run; see ``docs/compaction/research/strategies-as-designed.md`` and
          :data:`DEFAULT_MIN_BAND_SHARE`.

        **The band is measured, not counted.** A minimum number of new *turns* since the last
        pass would bound nothing: it divides the firing count by a constant and leaves it
        growing with the conversation. A minimum *growth of the prompt* would bound it, but on
        growth this strategy may not touch -- a run whose bulk is tool output would re-arm the
        band without adding anything to it. Tokens in the band against tokens in the prompt is
        the one measure that is both what a pass would free and what it would cost.

        The share is taken against the prompt as the trigger read it, before anything was
        removed, and the summary's own size is not deducted from the band: it is not known until
        the summarizer has answered, and it is one message against a band that has to clear a
        fifth of the prompt to get here.

        Args:
            messages: The conversation, already grouped and token-annotated.
            band: The spans :meth:`_band` selected.
            prompt_tokens: Included tokens, as the trigger check read them.

        Returns:
            True when the pass may go on to spend a summarizer call.
        """
        if not band:
            return False
        replaced = [messages[int(span["start_index"])] for span in band]
        if all(_is_summary(message) for message in replaced):
            return False
        return included_token_count(replaced) >= prompt_tokens * self.min_band_share

    def _observe_summaries(self, messages: list[Message]) -> list[dict[str, Any]]:
        """Protect every standing summary as a boundary, and read the floor they make.

        Re-applied on every pass rather than set once, for the reason
        :func:`~._toolsummary._preserve_records` is: compaction may run against a freshly loaded
        conversation, and an annotation a previous pass wrote is not promised to be there when
        the next one starts. Every standing summary, not only the newest -- an older boundary is
        the sole surviving copy of the turns behind *it*, and the newest one does not stand for
        them.

        Only the boundary modes mark anything. In the recompacting mode the summary must stay
        an ordinary candidate, and :meth:`_band` skips a preserved turn, so marking it there
        would turn that mode into this one without anyone having asked.

        The count and the tokens come back from the same walk, so the floor reported is the
        floor that was protected and not a second reading that could disagree with it. Both are
        the state as it now stands rather than a maximum: a fold lowers them, and a peak would
        report a floor the prompt no longer carries.

        Args:
            messages: The conversation, already grouped and token-annotated. Mutated in place
                in the boundary modes, by annotation only.

        Returns:
            The standing summaries' spans, oldest first, which is what :meth:`_band` takes the
            boundary from and what a fold collapses.
        """
        standing = [
            span
            for span in group_messages(messages)
            if span.get("kind") == "user"
            and _is_standing_summary(messages[int(span["start_index"])])
        ]
        summaries = [messages[int(span["start_index"])] for span in standing]
        if not self.recompacts_summaries:
            for message in summaries:
                if not any_preserved([message]):
                    set_preserved(message, preserved=True, reason=PRESERVE_REASON)
        self._summaries_in_conversation = len(summaries)
        self._summary_tokens = included_token_count(summaries)
        return standing

    def _fold_due(self, messages: list[Message], standing: list[dict[str, Any]]) -> bool:
        """Return whether the standing summaries are worth collapsing into one.

        Reached only from a pass whose ordinary band was declined, which is the signal and not
        the decision: a band that has stopped yielding while the standing summaries are a
        couple of percent of the prompt is not a reason to break the whole cached prefix for a
        couple of percent. Three conditions, and all three are required.

        - **The fold mode.** The boundary mode never folds; that is what makes it the arm whose
          floor is the pure cost of never re-reading, against which the fold is measured.
        - **At least two standing summaries.** Folding one summary is a rewrite of one message
          at one position -- the recompacting mode with extra steps -- so the fold path cannot
          be reached with fewer. A partial fold leaves newer summaries for later passes;
          each selected prefix must independently repay its cache break.
        - **The fold repays the break.** This is the anchored family's break-even,
          :data:`~._anchored.DEFAULT_MIN_GAIN_FRACTION`'s ``R > B * (p - c) / (p + T * c)``, with
          the fold's own terms and no new constant. ``R`` is what the fold would remove: the
          selected summaries' tokens less the largest of them, on the stated assumption that a
          summary of summaries is no larger than the largest piece it folds -- the neutral
          estimate is their mean, and the largest is the one that errs towards keeping, which
          is the direction this package errs in everywhere. ``B`` is what the fold would
          re-bill: the included prompt from the oldest standing summary to the end, which is
          very nearly the whole prompt, because the oldest summary sits just behind the head
          turn. ``(p - c) / (p + T * c)`` at the measured prices and conversation length is
          :data:`DEFAULT_MIN_BAND_SHARE` -- that constant's docstring
          carries the derivation -- so the condition is ``R >= B * min_band_share``, and a
          caller who moves the share moves both decisions together. The formula fits this
          decision exactly, since a fold is a single edit at one position re-billing everything
          behind it once and saving its removal on every turn after; what it says is that a
          fold pays only once the summaries are a tenth of what is behind them, which on a
          long conversation with small summaries is rarely, and that is the finding rather than
          a defect.

        What the threshold does not deduct is the replacement's real size, because it is not
        known until the summarizer has answered; the largest-summary deduction is the stated
        stand-in for it.

        Args:
            messages: The conversation, already grouped and token-annotated.
            standing: The standing summaries' spans, as :meth:`_observe_summaries` returned them.

        Returns:
            True when a fold may go on to spend a summarizer call.
        """
        if self.summary_mode != SUMMARY_MODE_FOLD or len(standing) < 2:
            return False
        sizes = [included_token_count([messages[span["start_index"]]]) for span in standing]
        removable = sum(sizes) - max(sizes)
        behind = included_token_count(messages[int(standing[0]["start_index"]) :])
        return removable >= behind * self.min_band_share

    @prompt_operation
    async def _fold(self, messages: list[Message], standing: list[dict[str, Any]]) -> bool:
        """Collapse the oldest standing summaries that fit into one boundary.

        The mechanics are :meth:`_replace`'s, applied to summaries instead of turns: the fold's
        output is inserted where the oldest summary stood, carries the ids of every summary and
        group it folds, and each folded summary carries the fold's id back and is excluded with
        :data:`FOLD_EXCLUDE_REASON`. The messages between the standing summaries -- assistant
        replies, tool groups, the record half's preserved record on a composed row -- are not
        read, not moved relative to each other and not excluded; the fold touches the summaries
        it collapses and inserts one message, exactly as an ordinary pass inserts one. The
        fold's output is a summary by :func:`_is_summary`'s test and is marked preserved by the
        observation :meth:`_replace` ends with, so the next pass's band starts after it and the
        cycle continues.

        The folded summaries' preservation is released before they are excluded. The mark
        promised that no strategy would drop them; the strategy that made the promise is the
        one superseding them, and the replacement carries the promise forward. Releasing it
        keeps "preserved" and "included" meaning one thing on a conversation read back.

        Nothing is mutated until the summary is in hand, on the same contract as an ordinary
        pass: a summarizer that raises or answers with nothing leaves the conversation as it
        was and is counted under :attr:`user_summary_failures`. And a fold presented again on
        the other list the live path runs this on is replayed, as an ordinary pass is: see
        :meth:`_recall`.

        Args:
            messages: The conversation, mutated in place.
            standing: The standing summaries' spans, oldest first, at least two of them.

        Returns:
            True if the outgoing messages changed.
        """
        standing = await off_loop(self._bounded_summaries, messages, standing)
        if not self._fold_due(messages, standing):
            self._declined += 1
            return False
        current = await source_guard(
            self, messages, standing, externally_preserved=_externally_preserved
        )
        with prompt_sources(current):
            answer = await self._fold_answer(messages, standing)
        if answer is None:
            return False
        remembered, replayed, fresh = answer
        summaries: list[Message] = [messages[span["start_index"]] for span in standing]
        if not await off_loop(
            self._smaller, summaries, standing, remembered.text, summary_id=remembered.summary_id
        ):
            self._failures += not replayed
            if fresh:
                self._summary_failed(count_failure=False)
            return False
        _, applied = await off_loop(
            apply_if_current, current, self._apply_fold, messages, standing, remembered, replayed
        )
        if applied and fresh:
            self._summary_succeeded()
        return bool(applied)

    @prompt_pass
    @prompt_operation
    async def fold_if_smaller(self, messages: list[Message]) -> FoldOutcome:
        """Collapse the oldest summaries that fit, only if their replacement is smaller.

        The composed row's seam, and not a pass of this strategy's own: nothing here reads the
        trigger, the band or :meth:`_fold_due`, because the caller has already decided that the
        prompt is over its ceiling and a fold is the next thing to try. What it shares with a
        fold-mode pass is everything else -- the request, the replay on the second list, the id,
        the replacement and the counters -- through :meth:`_fold_answer` and :meth:`_apply_fold`,
        which :meth:`_fold` is built from too.

        **The one rule added is generic on purpose.** The answer is kept only if it is shorter,
        in tokens, than the standing summaries it would replace; otherwise nothing is mutated
        and the caller moves on. Nothing is checked against the summaries' content: a fold
        judged by overlap with what it folds would be a fold tuned to one workload's wording,
        and what it loses is a benchmark's to measure, not the strategy's to guess at.

        Args:
            messages: The conversation, mutated in place when the fold is taken. Already grouped
                and token-annotated.

        Returns:
            ``"folded"`` when the summaries were collapsed, ``"rejected"`` when the answer was no
            smaller than them, ``"failed"`` when the summarizer gave none -- counted under
            :attr:`user_summary_failures` like any other -- and ``"skipped"`` when fewer than
            two summaries fit or a selected summary acquires an external preservation mark.
        """
        standing = await off_loop(
            lambda: self._bounded_summaries(messages, self._observe_summaries(messages))
        )
        if len(standing) < 2:
            return "skipped"
        current = await source_guard(
            self, messages, standing, externally_preserved=_externally_preserved
        )
        with prompt_sources(current):
            answer = await self._fold_answer(messages, standing)
        if answer is None:
            return "failed"
        remembered, replayed, fresh = answer
        summaries: list[Message] = [messages[span["start_index"]] for span in standing]
        if not await off_loop(
            self._smaller, summaries, standing, remembered.text, summary_id=remembered.summary_id
        ):
            if fresh:
                self._summary_failed(count_failure=False)
            return "rejected"
        _, applied = await off_loop(
            apply_if_current, current, self._apply_fold, messages, standing, remembered, replayed
        )
        if not applied:
            return "skipped"
        if fresh:
            self._summary_succeeded()
        self._kept_folds[remembered.summary_id] = remembered
        self._kept_fold_counts[remembered.summary_id] = len(standing)
        return "folded"

    def refold(self, messages: list[Message]) -> bool:
        """Put back a fold :meth:`fold_if_smaller` kept, wherever the summaries it replaced stand.

        The composed row's seam for keeping its chain's fold consistent across the live path's
        two lists. That chain runs only while the prompt is over its budget, and the two lists
        can disagree about that: a fold kept on a call's copies was sent to the model, and if
        the store's pass is under the budget, the store keeps the unfolded summaries and the
        next call is sent them again. So a kept fold is remembered for the run, by the summaries'
        transcript -- which both lists present identically -- and put back here, on any list,
        whatever its size, with the same text under the same id. Nothing is asked and nothing is
        judged: the fold was judged smaller when it was kept, and the same summaries give the
        same sizes. A fold never kept is not put back, and :meth:`fold_if_smaller` stays the only
        way to make one. Counted as a replay, as a fold replayed on the second list always was.

        Args:
            messages: The conversation, mutated in place. Already grouped and token-annotated.

        Returns:
            True if a fold was put back.
        """
        if not self._kept_folds:
            return False
        kept_folds = sorted(
            self._kept_folds.values(),
            key=lambda entry: int(entry.summary_id.removeprefix(FOLD_ID_PREFIX)),
        )
        present_ids = {message.message_id for message in messages}
        applied = max(
            (index for index, kept in enumerate(kept_folds) if kept.summary_id in present_ids),
            default=-1,
        )
        changed = False
        for kept in kept_folds[applied + 1 :]:
            standing = self._fold_candidates(messages, self._observe_summaries(messages))
            source_count = self._kept_fold_counts.get(kept.summary_id)
            # Snapshots without source counts learn them when their transcript first matches.
            counts = [source_count] if source_count is not None else range(len(standing), 1, -1)
            for count in counts:
                if not 2 <= count <= len(standing):
                    continue
                prefix = standing[:count]
                transcript = _format_turns(
                    [messages[span["start_index"]] for span in prefix], text=_summary_body
                )
                if transcript == kept.transcript:
                    if self._apply_fold(messages, prefix, kept, True):
                        self._kept_fold_counts[kept.summary_id] = count
                        changed = True
                    break
        return changed

    def _fold_candidates(
        self, messages: list[Message], standing: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        return [
            span
            for span in standing
            if not _externally_preserved(messages[int(span["start_index"])])
        ]

    def _bounded_summaries(
        self, messages: list[Message], standing: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        return bounded_prefix(
            self._fold_candidates(messages, standing),
            render=lambda spans: _format_turns(
                [messages[span["start_index"]] for span in spans], text=_summary_body
            ),
            prompt=self.fold_prompt,
            tokenizer=self.tokenizer,
            limit=self.max_summary_input_tokens,
            min_items=2,
        )

    async def _fold_answer(
        self, messages: list[Message], standing: list[dict[str, Any]]
    ) -> tuple[_Remembered, bool, bool] | None:
        """Return the fold's answer, replay flag and fresh-request flag, or None on failure.

        Asks the summarizer only when this exact request was not the last one made; the answer
        and the id it will carry are remembered either way, so the other list the live path
        runs on gets the same text under the same id. A failure is counted under
        :attr:`user_summary_failures` by :meth:`_summarize`.

        Args:
            messages: The conversation, read for the ids it already carries.
            standing: The standing summaries' spans, oldest first.

        Returns:
            The answer, whether it replays the same replacement id, and whether it required
            a fresh request; None when the summarizer gave nothing.
        """
        transcript = await off_loop(
            _format_turns, [messages[span["start_index"]] for span in standing], text=_summary_body
        )
        remembered = self._recall(self.fold_prompt, transcript)
        if remembered is not None:
            await self._reused("fold", self.fold_prompt, transcript)
            # Identical text can describe new sources; a summary cannot supersede itself.
            if any(message.message_id == remembered.summary_id for message in messages):
                remembered = remembered._replace(
                    summary_id=_next_summary_id(
                        messages, prefix=FOLD_ID_PREFIX, minimum=self._folds
                    )
                )
                self._remember(remembered)
                return remembered, False, False
            return remembered, True, False
        summary = await self._summarize(transcript, prompt=self.fold_prompt, operation="fold")
        if summary is None:
            return None
        summary_id = _next_summary_id(messages, prefix=FOLD_ID_PREFIX, minimum=self._folds)
        remembered = _Remembered(self.fold_prompt, transcript, summary_id, summary)
        self._remember(remembered)
        return remembered, False, True

    def _choose_band(
        self, messages: list[Message]
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
        """The standing summaries, the band to compact, and whether it is worth it, off the loop."""
        standing = self._observe_summaries(messages)
        band = self._handed_band(messages, standing)
        return (
            standing,
            band,
            self._worth_compacting(messages, band, included_token_count(messages)),
        )

    def _handed_band(
        self, messages: list[Message], standing: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """:meth:`_band` as it would be had the run added no user message to the list it was handed.

        A persisted view is cut at what the host handed. It cannot hold a summary that stands
        for turns on both sides, so it would stay bound to the decisions before that summary
        and the next run would refuse it. The newest handed turn stays verbatim too: with it
        gone, the shed notes on either side of it would join into one that crosses the cut.
        """
        start = self._run_start
        if start is not None:
            for index, message in enumerate(messages):
                if message is start or message.contents is start.contents:
                    return self._band(messages[:index], standing)
        return self._band(messages, standing)

    def _smaller(
        self,
        replaced: list[Message],
        spans: list[dict[str, Any]],
        summary: str,
        *,
        summary_id: str,
    ) -> bool:
        """Return whether ``summary``, as inserted, counts fewer tokens than what it replaces.

        A summarizer can answer at length, and a summary no smaller than its band would grow the
        prompt while the pass reported success.
        """
        candidate = [self._summary_message(replaced, spans, summary, summary_id=summary_id)]
        annotate_token_counts(candidate, tokenizer=self.tokenizer, force_retokenize=True)
        return included_token_count(candidate) < included_token_count(replaced)

    def _apply_fold(
        self,
        messages: list[Message],
        standing: list[dict[str, Any]],
        answer: _Remembered,
        replayed: bool,
    ) -> bool:
        """Apply an eligible fold and return whether its sources changed.

        Counted here rather than when the answer arrived, so that an answer a caller refuses
        -- :meth:`fold_if_smaller`'s ``"rejected"`` -- is neither a fold nor a replay.

        Args:
            messages: The conversation, mutated in place.
            standing: The standing summaries' spans, oldest first.
            answer: The remembered request and its answer, from :meth:`_fold_answer`.
            replayed: Whether this is the same replacement on another view of the history.
        """
        folded: list[Message] = [messages[span["start_index"]] for span in standing]
        if any(_externally_preserved(message) for message in folded):
            return False
        if replayed:
            self._replayed += 1
        else:
            self._folds += 1
        for message in folded:
            set_preserved(message, preserved=False)
        self._replace(
            messages,
            standing,
            answer.text,
            summary_id=answer.summary_id,
            reason=FOLD_EXCLUDE_REASON,
        )
        return True

    async def _reused(self, operation: PromptOperation, prompt: str, transcript: str) -> None:
        """Record an answer taken from memory when an observing policy is attached."""
        judging = self.prompt_judging
        if judging is not None:
            binding = await off_loop(judging.binding, operation, 0, prompt, transcript)
            judging.reused(operation, 0, binding)

    def _recall(self, prompt: str, transcript: str, *, source_key: str = "") -> _Remembered | None:
        """Return the remembered answer to exactly this request, or None if it was never asked.

        Byte-identical is the test, on the prompt and the transcript both: a fold's request
        differs from a band's in the prompt alone, a band that has gained one turn differs in
        the transcript alone, and neither may borrow the other's answer.

        Args:
            prompt: The system prompt the request would carry.
            transcript: The numbered turns it would carry.

        Returns:
            The remembered request when it matches, else None.
        """
        judging = self.prompt_judging
        if judging is not None and not judging.reuses_answers:
            return None
        for remembered in reversed(self._remembered):
            if (
                remembered.prompt == prompt
                and remembered.transcript == transcript
                and remembered.source_key == source_key
            ):
                return remembered
        return None

    def _remember(self, request: _Remembered) -> None:
        """Keep ``request`` for replay, dropping the oldest beyond :attr:`remembered_requests`.

        Args:
            request: The request just answered.
        """
        self._remembered = [*self._remembered, request][-self.remembered_requests :]

    def _summary_failed(self, *, count_failure: bool = True) -> None:
        if count_failure:
            self._failures += 1
        self._consecutive_summary_failures += 1
        if (
            self.max_consecutive_summary_failures is not None
            and self.summary_backoff_seconds is not None
            and self._consecutive_summary_failures >= self.max_consecutive_summary_failures
        ):
            self._summary_backoff_until = time() + self.summary_backoff_seconds

    def _summary_cooling_down(self) -> bool:
        """Discard expired deadlines and clock shifts that exceed the configured backoff."""
        if (
            self.summary_backoff_seconds is not None
            and 0 < self._summary_backoff_until - time() <= self.summary_backoff_seconds
        ):
            return True
        self._summary_backoff_until = 0.0
        return False

    def _summary_succeeded(self) -> None:
        self._consecutive_summary_failures = 0
        self._summary_backoff_until = 0.0

    def _chunks(self, units: list[str], *, prompt: str) -> list[list[str]]:
        """Greedily close chunks at the first overflow, keeping older boundaries stable."""
        chunks: list[list[str]] = []
        current: list[str] = []
        for unit in units:
            if not fits_summary_input(
                prompt, unit, tokenizer=self.tokenizer, limit=self.max_summary_input_tokens
            ):
                raise ValueError("A summary input unit exceeds max_summary_input_tokens.")
            candidate = [*current, unit]
            if current and not fits_summary_input(
                prompt,
                "\n".join(candidate),
                tokenizer=self.tokenizer,
                limit=self.max_summary_input_tokens,
            ):
                chunks.append(current)
                current = [unit]
            else:
                current = candidate
        if current:
            chunks.append(current)
        return chunks

    async def _generate(
        self,
        transcript: str,
        *,
        prompt: str,
        observe: Callable[[ChatResponse], None] | None = None,
        allow_empty_on_length: bool = False,
        before_request: Callable[[], None] | None = None,
        progress: _SummaryProgress | None = None,
        capped_prompt: str | None = None,
        prompt_operation: PromptOperation | None = "summary",
        prompt_attempt: int = 0,
    ) -> str:
        """Ask once, optionally retiring incompatible options after one failed attempt.

        Record callers may retain empty length-limited answers for their own refusal handling.
        ``capped_prompt``, when given, is sent while the request carries the summary options and
        ``prompt`` on a retry without them: a prompt that states the options' output cap must not
        go out on a request that no longer has one.
        """
        options = self.summary_options if not self._summary_options_disabled else {}

        async def ask(call_options: dict[str, Any]) -> str:
            if progress is not None:
                progress.in_flight = False
            request_prompt = capped_prompt if call_options and capped_prompt is not None else prompt
            row = None
            judging = self.prompt_judging
            if judging is not None and prompt_operation is not None:
                row = await judging.evaluate(
                    prompt_operation, prompt_attempt, request_prompt, transcript
                )
                if row.action != "generate":
                    raise PromptJudgmentRefused(row.reason)

            def check_policy() -> None:
                if prompt_operation is not None and (
                    self.prompt_judging is not judging
                    or not prompt_host_current()
                    or (judging is not None and not judging.current())
                ):
                    if row is not None:
                        row.outcome = "stale"
                    raise PromptJudgmentRefused("stale")

            def check_admission() -> None:
                if before_request is not None:
                    before_request()
                check_policy()

            async def check_source() -> None:
                if row is not None and not await prompt_sources_current():
                    row.outcome = "stale"
                    raise PromptJudgmentRefused("stale")
                check_policy()

            limiter = self.summary_limiter
            if limiter is not None:
                limiter.configure_request(self.max_summary_input_tokens, call_options)
                if progress is not None:
                    progress.waiting_for_capacity = True
            async with limiter.request(check_admission) if limiter is not None else nullcontext():
                if progress is not None:
                    progress.waiting_for_capacity = False
                await check_source()
                if before_request is not None:
                    before_request()
                if progress is not None:
                    progress.in_flight = progress.sent = True
                response = await self.client.get_response(
                    summary_request(request_prompt, transcript), stream=False, options=call_options
                )
                task = asyncio.current_task()
                if task is not None and task.cancelling():
                    raise asyncio.CancelledError
                if progress is not None:
                    progress.in_flight = False
            if row is not None:
                row.outcome = "generated"
            await check_source()
            if observe is not None:
                observe(response)
            summary = response.text.strip() if response.text else ""
            if not summary and not (allow_empty_on_length and response.finish_reason == "length"):
                raise ValueError("The summarizer returned no text.")
            return summary

        before_request = before_request or _REQUEST_ADMISSION.get()
        if before_request is not None:
            before_request()
        try:
            return await ask(options)
        except (SummaryRateLimited, SummaryWorkStopped, PromptJudgmentRefused):
            raise
        except Exception:
            if not options or not self.retry_without_summary_options:
                raise
            if before_request is not None:
                before_request()
            self._summary_options_disabled = True
            return await ask({})

    async def _chunk_answer(
        self,
        transcript: str,
        *,
        prompt: str,
        progress: _SummaryProgress,
        operation: PromptOperation = "summary",
    ) -> str:
        key = (prompt, transcript)
        judging = self.prompt_judging
        if (judging is None or judging.reuses_answers) and key in self._chunk_answers:
            self._chunk_answers.move_to_end(key)
            await self._reused(operation, prompt, transcript)
            return self._chunk_answers[key]
        answer = await self._generate(
            transcript, prompt=prompt, progress=progress, prompt_operation=operation
        )
        if await off_loop(_no_shorter, self.tokenizer, answer, transcript):
            answer = transcript
        self._chunk_answers[key] = answer
        while len(self._chunk_answers) > self.chunk_cache_size:
            self._chunk_answers.popitem(last=False)
        return answer

    async def _chunked_summary(
        self, units: list[str], *, prompt: str, progress: _SummaryProgress
    ) -> str:
        chunks = await off_loop(self._chunks, units, prompt=prompt)
        partials = [
            await self._chunk_answer("\n".join(chunk), prompt=prompt, progress=progress)
            for chunk in chunks
        ]
        while len(partials) > 1:
            batches = await off_loop(
                self._chunks,
                [f"{index}. {text}" for index, text in enumerate(partials, start=1)],
                prompt=self.fold_prompt,
            )
            if len(batches) >= len(partials):
                raise ValueError("Partial summaries cannot fit a reducing merge request.")
            merged: list[str] = []
            offset = 0
            for batch in batches:
                merged.append(
                    partials[offset]
                    if len(batch) == 1
                    else await self._chunk_answer(
                        "\n".join(batch),
                        prompt=self.fold_prompt,
                        progress=progress,
                        operation="fold",
                    )
                )
                offset += len(batch)
            partials = merged
        if not partials:
            raise ValueError("No user turns to summarize.")
        return partials[0]

    async def _summarize(
        self,
        transcript: str,
        *,
        prompt: str,
        units: list[str] | None = None,
        operation: PromptOperation = "summary",
    ) -> str | None:
        """Bound a whole band or fold by one deadline and one failure-cooldown event."""
        if self._summary_cooling_down():
            self._summary_skips += 1
            return None
        fits = await off_loop(
            fits_summary_input,
            prompt,
            transcript,
            tokenizer=self.tokenizer,
            limit=self.max_summary_input_tokens,
        )
        if not fits and units is None:
            self._summary_failed()
            return None
        progress = _SummaryProgress()
        try:
            async with asyncio.timeout(self.summary_timeout_seconds):
                if units is not None and not fits:
                    return await self._chunked_summary(units, prompt=prompt, progress=progress)
                return await self._generate(
                    transcript, prompt=prompt, progress=progress, prompt_operation=operation
                )
        except PromptJudgmentRefused:
            return None
        except SummaryWorkStopped:
            raise
        except SummaryRateLimited:
            self._summary_skips += 1
            return None
        except Exception as error:
            if isinstance(error, TimeoutError) and progress.waiting_for_capacity:
                self._summary_skips += 1
                return None
            logger.warning("Skipping user-turn compaction: summary generation failed (%s).", error)
            self._summary_failed()
            return None

    @staticmethod
    def _summary_message(
        replaced: list[Message], band: list[dict[str, Any]], summary: str, *, summary_id: str
    ) -> Message:
        """Return the message a summary is inserted as, linked to what it stands for.

        One constructor for the message :meth:`_replace` inserts and the one
        :meth:`fold_if_smaller` measures before deciding, so the size a fold is judged at is the
        size it would have.

        Args:
            replaced: The messages the summary stands for, oldest first.
            band: Their spans.
            summary: The summarizer's text.

        Keyword Args:
            summary_id: The ``message_id`` the summary carries.

        Returns:
            The summary message, carrying its source links.
        """
        return Message(
            role="user",
            contents=[f"{USER_SUMMARY_MARKER}\n{summary}"],
            message_id=summary_id,
            additional_properties={
                GROUP_ANNOTATION_KEY: {
                    SUMMARY_OF_MESSAGE_IDS_KEY: [
                        message.message_id for message in replaced if message.message_id
                    ],
                    SUMMARY_OF_GROUP_IDS_KEY: [str(span["group_id"]) for span in band],
                }
            },
        )

    def _replace(
        self,
        messages: list[Message],
        band: list[dict[str, Any]],
        summary: str,
        *,
        summary_id: str,
        reason: str = EXCLUDE_REASON,
        remember: bool = True,
    ) -> None:
        """Put one user message in place of the band, linked to what it supersedes.

        Every step here is ``SummarizationStrategy``'s, performed in its order: the summary
        carries the ids of the messages and the groups it stands for, each superseded message
        carries the summary's id back, the supersession is recorded as an exclusion with a
        reason, the message is inserted at the first index it replaced, and the groups are
        re-annotated from there. Matching it is worth more than tidiness -- a caller reading a
        compacted conversation back, or the framework's own summary reconciliation, finds the
        annotations it already knows how to follow rather than a second convention that means
        the same thing.

        The insertion index is taken from the band's own first span rather than by searching for
        the message, because messages compare by value: two user turns with the same text are
        equal, and a search would find the earlier one and insert the summary in front of a turn
        the head was protecting.

        The token counts are re-annotated from the insertion as well, and not only the groups.
        The next pass would do exactly this on entry -- the inserted summary is the first
        untokenized message, and the framework's incremental annotation runs from there to the
        end -- so the cost is moved rather than added; what it buys is that the observation this
        ends with counts the summary just inserted, so the floor a run leaves is on the counters
        whether or not a later pass reads it.

        The counters a pass moves are the caller's business, because two callers share this: an
        ordinary pass numbers its summary by compaction and reports the turns it replaced, and a
        fold numbers by fold and reports nothing about turns. What both leave behind is one
        message that :func:`_is_summary` recognises, which is the one property every mode reads.

        Args:
            messages: The conversation, mutated in place.
            band: The spans being replaced, oldest first.
            summary: The summarizer's text.

        Keyword Args:
            summary_id: The ``message_id`` the replacement carries and the superseded messages
                point back to.
            reason: Recorded on each superseded message with its exclusion.
        """
        replaced: list[Message] = [messages[span["start_index"]] for span in band]
        if remember:
            turns = [
                span
                for span in group_messages(messages)
                if span.get("kind") == "user"
                and span["start_index"] >= band[0]["start_index"]
                and not messages[int(span["start_index"])].additional_properties.get(EXCLUDED_KEY)
            ]
            end = next(index for index, span in enumerate(turns) if span == band[-1]) + 1
            self._replacements[summary_id] = _Replacement(
                summary_id,
                summary,
                reason,
                [media_identity(messages[int(span["start_index"])]) for span in turns[:end]],
                [index for index, span in enumerate(turns[:end]) if span in band],
                [media_identity(messages[int(span["start_index"])]) for span in turns[end:]],
            )
        summary_message = self._summary_message(replaced, band, summary, summary_id=summary_id)
        bind_summary(summary_message, replaced)
        for message in replaced:
            _mark_summarized_by(message, summary_id)
            set_excluded(message, excluded=True, reason=reason)
        insertion_index = int(band[0]["start_index"])
        messages.insert(insertion_index, summary_message)
        # Groups first, then tokens: annotate_token_counts re-annotates the groups from the same
        # index before it counts, so this is the framework's own order.
        annotate_message_groups(messages, from_index=insertion_index, force_reannotate=False)
        annotate_token_counts(messages, tokenizer=self.tokenizer, from_index=insertion_index)
        if remember:
            self._observe_summaries(messages)
        else:
            self.accept_replayed_summary(messages, summary_id)


def _band_transcript(
    selected: list[Message], bodies: dict[int, str], expected_media: list[tuple[int, str]]
) -> tuple[str, str] | None:
    """Render a transcript only while its prepared media still matches the selected turns."""
    media = [
        (id(message), media_identity(message))
        for message in selected
        if any(part.type in MEDIA_TYPES for part in message.contents)
    ]
    if media != expected_media:
        return None
    transcript = _format_turns(selected, text=lambda message: bodies.get(id(message), message.text))
    return transcript, ":".join(identity for _, identity in media)


def _annotate_for_pass(messages: list[Message], tokenizer: Any) -> bool:
    """Normalize generated notes before measuring the standalone strategy trigger."""
    changed = normalize_compaction_artifacts(messages)
    annotate_message_groups(messages)
    annotate_token_counts(messages, tokenizer=tokenizer)
    return changed


def _no_shorter(tokenizer: TokenizerProtocol, answer: str, transcript: str) -> bool:
    """Whether a chunk's answer counts at least as many tokens as its transcript, off the loop."""
    return tokenizer.count_tokens(answer) >= tokenizer.count_tokens(transcript)
