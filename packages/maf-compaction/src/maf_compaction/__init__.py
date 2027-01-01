"""Compaction strategies that keep the prompt cache.

Provider prompt caches match on exact prefixes, and compaction rewrites history by
construction. Each strategy here is shaped to break the cached prefix as rarely and as late
as it can:

- :class:`AnchoredCompactionStrategy` keeps a fixed head and tail verbatim and collapses the
  band between them by a rule that reads a group's *position* and nothing else, so the same
  prefix compacts to the same bytes on every later turn and stays cached.
- :class:`MinimumGainAnchoredCompactionStrategy` adds a floor: it projects the reduction
  before mutating anything and declines a collapse too small to repay the prompt cache it
  would invalidate.
- :class:`ToolResultAnchoredSummarizationCompactionStrategy` has the agent write the facts
  from its tool results into a record, then drops the tool groups that record covers.
  :func:`make_recall_tool` is the tool the model writes the record with, :class:`RecallGate`
  keeps that tool inert until it is asked for, and :class:`ToolResultRecallMiddleware` asks.
- :class:`UserTurnAnchoredSummarizationCompactionStrategy` summarises the *user's* turns
  between a fixed head and tail, in one of three modes: recompact its earlier summary once the
  band is worth a pass again, leave it standing as a boundary the next pass compacts only
  behind, or do that and fold the standing summaries into one.
- :class:`ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy` runs those two over
  one conversation, the record phase first, with the user half judged against the prompt the
  record phase left. While the prompt is still over the input budget it runs a last-resort
  chain: merge the records, merge the user summaries, rewrite the record harder, then the
  record phase's fallback. Every replacement is kept only if it is smaller than what it
  replaces, and nothing is checked against content.
- :class:`SupersededResourceCompactionStrategy` replaces tool results and write arguments a
  later call made out of date, from tool specs the host declares (:class:`ResourceTool`,
  :data:`MAF_FILE_ACCESS_TOOLS`); the composed strategy runs it once over its trigger.
- :func:`set_preserved` and :func:`is_preserved` mark a message no strategy may shorten, drop
  or shed, which is how a record survives the fallback that trims tool results. The composed
  strategy's ``supersede_key`` reads an outdated copy of a host's per-run state as not
  preserved for a pass while a newer preserved copy follows it (:func:`superseding`).
- :func:`mark_per_call` marks a content item a host adds for one call or run only
  (:data:`PER_CALL_CONTENT_KEY`): the item is sent, and no stored view reads it.
- :func:`find_nested_strategy` and :func:`record_text` are for the code that wires a strategy
  up: finding the record half inside a composition, and reading the record it wrote.

The docstrings keep the vocabulary of the benchmark the strategies were measured with: a *row*
is one strategy run over one conversation, a row reads *DQ* when its prompt went out over the
window, and the *flags* are the counters each strategy reports about its own run.

**This depends on ``agent_framework._compaction``, which is private API.** Grouping, token
annotation and the exclusion flags all come from there; nothing public exposes them. The
dependency is pinned to one minor of the framework for that reason, and each new minor is
read against before the pin moves.

What each strategy does, why it is shaped that way and where it fails is in the compaction
documentation of the maf-extensions repository.
"""

from ._anchored import (
    DEFAULT_BAND_SHARE,
    DEFAULT_KEEP_TOKENS,
    DEFAULT_MIN_GAIN_FRACTION,
    MARKER_ID_PREFIX,
    REMOVAL_MARKER,
    AnchoredCompactionStrategy,
    MinimumGainAnchoredCompactionStrategy,
)
from ._artifacts import is_compaction_echo
from ._composed import (
    DEFAULT_CHAIN_GAIN_FRACTION,
    DEFAULT_CHAIN_SECONDS,
    DEFAULT_HARDER_ATTEMPTS,
    DEFAULT_RECORD_BUDGET_SHARE,
    DEFAULT_REWRITE_GAIN_FRACTION,
    ChainDecisions,
    CompactionBudgetExceeded,
    CompactionPendingResultBudgetExceeded,
    SameAs,
    ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
)
from ._decision_roles import make_decision_role_judge
from ._handed_form import handed_form
from ._host_exclusions import RecordAwareUnloadSkillsCompactionStrategy
from ._judge_policy import RecordRoleIdentity, RecordRolePolicy, RecordRoleRubric
from ._media import MediaTokenEstimator
from ._middleware_provider import CompactionMiddlewareProvider
from ._nested import find_nested_strategy
from ._persisted_view import (
    CompactedViewStore,
    InMemoryViewStore,
    StoredView,
    ViewInvalidationReason,
    ViewKey,
    ViewMetadata,
    ViewPart,
    ViewWriteConflict,
)
from ._persistence import SessionPersistence, SessionResponseStream
from ._preserve import (
    PRESERVE_REASON_KEY,
    PRESERVED_KEY,
    SupersedeKey,
    any_preserved,
    is_preserved,
    set_preserved,
    superseded_messages,
    superseding,
)
from ._prompt_adapters import make_systemone_prompt_judge
from ._prompt_judging import (
    PromptDecision,
    PromptInput,
    PromptJudge,
    PromptJudging,
    PromptObservation,
    PromptOperation,
    PromptPolicy,
    PromptRubric,
    PromptVerdict,
)
from ._record_diagnostics import observe_record_merges, record_merge_identity
from ._record_roles import (
    RecordRoleBatch,
    RecordRoleCandidate,
    RecordRoleJudge,
    RecordRoleObservation,
    RecordRoleReport,
    RecordRoleRequest,
    RecordRoleResponse,
    RecordRoleVerdict,
)
from ._refetchable import RefetchableNotice
from ._session import (
    DEFAULT_MAX_CARRIED_VIEWS,
    CompactionStack,
    SessionCompactionProvider,
    SessionCompactionRegistry,
    SessionToolResultRecallMiddleware,
    make_session_recall_tool,
    make_session_record_merge_middleware,
)
from ._summary_limiter import SummaryRequestLimiter, SummaryRequestStats
from ._superseded import (
    MAF_FILE_ACCESS_TOOLS,
    SUPERSEDED_ARGUMENT_TEMPLATE,
    SUPERSEDED_RESULT_TEMPLATE,
    SUPERSEDED_RESULTS_KEY,
    FileAccessArgument,
    ResourceKey,
    ResourceResultKeys,
    ResourceSucceeded,
    ResourceTool,
    SupersededResourceCompactionStrategy,
    is_superseded_stand_in,
    maf_file_access_resources_read,
    maf_file_access_succeeded,
)
from ._tool_result import ResultTextRewriter
from ._toolsummary import (
    DEFAULT_COVERAGE_SHARE,
    DEFAULT_FALLBACK_FRACTION,
    DEFAULT_PENDING_RECORD_SHARE,
    DEFAULT_RECORD_INSTRUCTION,
    DEFAULT_RECORD_MAX_TOKENS,
    DEFAULT_RECORD_TARGET_TOKENS,
    DEFAULT_RESULT_TOKEN_CACHE_BYTES,
    DEFAULT_TRIGGER_FRACTION,
    MAX_REJECTED_RECORD_STREAK,
    PRESERVE_REASON_UNCOVERED,
    PRESERVE_REASON_UNRECORDED,
    RECALL_TOOL_NAME,
    RECORD_MARKER,
    ForcedRecordRejected,
    RecallGate,
    RecordDecisions,
    ResultTokenStore,
    ToolResultAnchoredSummarizationCompactionStrategy,
    ToolResultRecallMiddleware,
    find_record_index,
    make_recall_tool,
    record_text,
)
from ._usersummary import (
    DEFAULT_KEEP_HEAD_USER_TURNS,
    DEFAULT_KEEP_TAIL_USER_TURNS,
    DEFAULT_MIN_BAND_SHARE,
    DEFAULT_SUMMARY_MODE,
    DEFAULT_USER_FOLD_PROMPT,
    DEFAULT_USER_SUMMARY_PROMPT,
    DEFAULT_USER_TRIGGER_FRACTION,
    FOLD_EXCLUDE_REASON,
    FOLD_ID_PREFIX,
    SUMMARY_MODE_BOUNDARY,
    SUMMARY_MODE_FOLD,
    SUMMARY_MODE_RECOMPACT,
    SUMMARY_MODES,
    USER_SUMMARY_MARKER,
    UserTurnAnchoredSummarizationCompactionStrategy,
)
from ._value_free import (
    ValueFreeInput,
    ValueFreeJudge,
    ValueFreeObservation,
    ValueFreeReport,
    ValueFreeVerdict,
    make_systemone_value_free_judge,
)
from ._view_digest import PER_CALL_CONTENT_KEY, is_per_call, mark_per_call
from ._view_stores import VIEW_PREFIX, BlobViewStore, FileViewStore, view_name

__all__ = [
    "RecordAwareUnloadSkillsCompactionStrategy",
    "make_systemone_prompt_judge",
    "make_systemone_value_free_judge",
    "ValueFreeInput",
    "ValueFreeJudge",
    "ValueFreeObservation",
    "ValueFreeReport",
    "ValueFreeVerdict",
    "PromptDecision",
    "PromptInput",
    "PromptJudge",
    "PromptJudging",
    "PromptObservation",
    "PromptOperation",
    "PromptPolicy",
    "PromptRubric",
    "PromptVerdict",
    "CompactionMiddlewareProvider",
    "DEFAULT_BAND_SHARE",
    "DEFAULT_CHAIN_GAIN_FRACTION",
    "DEFAULT_CHAIN_SECONDS",
    "DEFAULT_COVERAGE_SHARE",
    "DEFAULT_FALLBACK_FRACTION",
    "DEFAULT_HARDER_ATTEMPTS",
    "DEFAULT_KEEP_HEAD_USER_TURNS",
    "DEFAULT_KEEP_TAIL_USER_TURNS",
    "DEFAULT_KEEP_TOKENS",
    "DEFAULT_MAX_CARRIED_VIEWS",
    "DEFAULT_MIN_BAND_SHARE",
    "DEFAULT_MIN_GAIN_FRACTION",
    "DEFAULT_PENDING_RECORD_SHARE",
    "DEFAULT_RECORD_INSTRUCTION",
    "DEFAULT_RECORD_BUDGET_SHARE",
    "DEFAULT_RECORD_MAX_TOKENS",
    "DEFAULT_RECORD_TARGET_TOKENS",
    "DEFAULT_RESULT_TOKEN_CACHE_BYTES",
    "DEFAULT_REWRITE_GAIN_FRACTION",
    "DEFAULT_SUMMARY_MODE",
    "DEFAULT_TRIGGER_FRACTION",
    "DEFAULT_USER_FOLD_PROMPT",
    "DEFAULT_USER_SUMMARY_PROMPT",
    "DEFAULT_USER_TRIGGER_FRACTION",
    "FOLD_EXCLUDE_REASON",
    "FOLD_ID_PREFIX",
    "MAF_FILE_ACCESS_TOOLS",
    "MARKER_ID_PREFIX",
    "PER_CALL_CONTENT_KEY",
    "PRESERVED_KEY",
    "PRESERVE_REASON_KEY",
    "PRESERVE_REASON_UNCOVERED",
    "PRESERVE_REASON_UNRECORDED",
    "RECALL_TOOL_NAME",
    "RECORD_MARKER",
    "REMOVAL_MARKER",
    "SUMMARY_MODES",
    "SUMMARY_MODE_BOUNDARY",
    "SUMMARY_MODE_FOLD",
    "SUMMARY_MODE_RECOMPACT",
    "SUPERSEDED_ARGUMENT_TEMPLATE",
    "SUPERSEDED_RESULTS_KEY",
    "SUPERSEDED_RESULT_TEMPLATE",
    "USER_SUMMARY_MARKER",
    "VIEW_PREFIX",
    "AnchoredCompactionStrategy",
    "BlobViewStore",
    "ChainDecisions",
    "CompactedViewStore",
    "CompactionStack",
    "CompactionBudgetExceeded",
    "CompactionPendingResultBudgetExceeded",
    "FileAccessArgument",
    "FileViewStore",
    "ForcedRecordRejected",
    "InMemoryViewStore",
    "MAX_REJECTED_RECORD_STREAK",
    "MafCompactionExperimentalWarning",
    "MinimumGainAnchoredCompactionStrategy",
    "MediaTokenEstimator",
    "RecallGate",
    "RecordDecisions",
    "RecordRoleBatch",
    "RecordRoleCandidate",
    "RecordRoleIdentity",
    "RecordRoleJudge",
    "RecordRoleObservation",
    "RecordRolePolicy",
    "RecordRoleReport",
    "RecordRoleRequest",
    "RecordRoleResponse",
    "RecordRoleRubric",
    "RecordRoleVerdict",
    "RefetchableNotice",
    "ResourceKey",
    "ResourceResultKeys",
    "ResourceSucceeded",
    "ResourceTool",
    "ResultTextRewriter",
    "ResultTokenStore",
    "SameAs",
    "SessionCompactionProvider",
    "SessionCompactionRegistry",
    "SessionPersistence",
    "SessionResponseStream",
    "SessionToolResultRecallMiddleware",
    "StoredView",
    "ViewInvalidationReason",
    "SummaryRequestLimiter",
    "SummaryRequestStats",
    "SupersedeKey",
    "SupersededResourceCompactionStrategy",
    "ToolResultAnchoredSummarizationCompactionStrategy",
    "ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy",
    "ToolResultRecallMiddleware",
    "UserTurnAnchoredSummarizationCompactionStrategy",
    "ViewKey",
    "ViewMetadata",
    "ViewPart",
    "ViewWriteConflict",
    "any_preserved",
    "find_nested_strategy",
    "handed_form",
    "find_record_index",
    "is_compaction_echo",
    "is_per_call",
    "is_preserved",
    "is_superseded_stand_in",
    "make_decision_role_judge",
    "mark_per_call",
    "make_recall_tool",
    "make_session_recall_tool",
    "maf_file_access_resources_read",
    "maf_file_access_succeeded",
    "make_session_record_merge_middleware",
    "observe_record_merges",
    "record_merge_identity",
    "record_text",
    "set_preserved",
    "superseded_messages",
    "superseding",
    "view_name",
]

# Experimental package: importing it emits a warning, and catches it when `python -W error`
# promotes it, so such a host can still import the package.
import warnings as _warnings


class MafCompactionExperimentalWarning(UserWarning):
    """Warning category for maf-compaction's experimental-package notice."""


def _warn_experimental() -> None:
    message = (
        "maf_compaction is experimental and may change or be removed in future versions "
        "without notice."
    )
    try:
        _warnings.warn(message, category=MafCompactionExperimentalWarning, stacklevel=2)
    except MafCompactionExperimentalWarning:
        # Deliberate: under `-W error` an informational notice must not fail the import.
        pass


_warn_experimental()
