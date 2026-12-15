"""One annotation that says a message must survive compaction intact.

**A strategy must not destroy its own output.**
:class:`~._toolsummary.ToolResultAnchoredSummarizationCompactionStrategy` asks the model to
write everything that matters from the earlier tool results into one tool result of its own,
deletes the groups that record replaced, and hands what is left to a fallback strategy that
shortens and sheds tool results. The record is a tool result. Every deletion it licences is
safe only because the record is there, so trimming it afterwards discards the sole surviving
copy of everything already deleted, at the moment the conversation is under most pressure.
This flag is what stops the fallback treating the record as ordinary trimmable bulk.

**Preserved is not excluded, and the difference is the whole design.** ``EXCLUDED_KEY`` in
``agent_framework._compaction`` says "this message is not being sent", so an excluded message
costs nothing and every token count skips it. A preserved message *is* being sent, is counted
in full, and pays for itself like anything else; the flag says only that no strategy may buy
budget by making it smaller. The two are orthogonal, and a strategy consulting the wrong one
would either send a message it meant to drop or price the prompt as though the record were
free.

**A strategy that cannot reach its ceiling must stop, not spin.** Because a preserved message
still counts, protecting it can leave a conversation over budget with nothing left that may be
removed. The contract in that case is to stop and let the caller see the prompt is over the
ceiling -- the same thing the anchored strategy already does when the anchors alone exceed it.
A shed step that kept re-examining a band it is no longer allowed to touch would loop, and a
step that silently gave up while reporting success would hand the provider a prompt it will
reject. Both are worse than an honest overflow.

**Why a module of its own.** ``_toolsummary`` marks the record and ``_anchored`` honours the
mark, and ``_toolsummary`` already imports ``_anchored`` for its default fallback. Putting the
key in either of them would either invert that dependency or create a cycle. The naming and
the annotate/read pattern follow ``EXCLUDED_KEY``, ``EXCLUDE_REASON_KEY`` and ``set_excluded``
deliberately: a reader who knows the framework's convention should not have to learn a second
one to read this.

**The mark does not survive storage, and must be re-applied.** Compaction runs against a
freshly loaded conversation on every turn and ``additional_properties`` set by a previous pass
is not there when the next one starts -- which is why the framework's own exclusion flags are
re-derived each time too. Whoever owns a message that must be protected therefore re-marks it
on every pass, as ``_toolsummary`` does when it observes a record, rather than marking it once
and trusting it to persist. The one exception is a message a model call carries in rather than
loads, whose flags are stored with it; :func:`removable_whole` is what that costs an exclusion.

**A newer copy of the same state supersedes the older one, for one pass.** A host that keeps
per-run state in a message (a task list, say) appends a new copy, preserved, each time the
state changes, and must store every copy with the marks it had: a stored view records them,
so releasing an old copy's mark would decline that view. A :data:`SupersedeKey` names the
state a preserved message holds; :func:`superseding` binds, for the pass in hand, the copies a
later preserved copy of the same state replaces, and :func:`is_preserved` reads those as not
preserved. Nothing on any message changes: the release is a property of the list, recomputed
from it on every pass, so the sending pass, the storing pass and a resumed view agree.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from agent_framework import Message
from agent_framework._compaction import EXCLUDE_REASON_KEY, EXCLUDED_KEY

from ._maf_persistence import ATTRIBUTION_KEY
from ._occurrences import ContentPosition, function_result_candidates

if TYPE_CHECKING:
    from collections.abc import Generator, Iterable, Mapping, Sequence

__all__ = [
    "PRESERVED_KEY",
    "PRESERVE_REASON_KEY",
    "SupersedeKey",
    "any_preserved",
    "is_preserved",
    "removable_whole",
    "set_preserved",
    "superseded_messages",
    "superseding",
]

#: Names the state a preserved message holds, or None when it holds none. Called only on
#: preserved messages, the package's own records included, so it returns None for any message
#: the host did not mark. Must be deterministic: every pass over the same list must agree.
type SupersedeKey = Callable[[Message], str | None]


@dataclass(frozen=True, slots=True)
class _Superseded:
    ids: frozenset[int]
    # Held so no id in ``ids`` can be reused by another object while the overlay is bound.
    messages: tuple[Message, ...]
    # A pass copies messages (replay views, their forks); a copy keeps its message id.
    message_ids: frozenset[str]

    def releases(self, message: Message) -> bool:
        return id(message) in self.ids or (
            message.message_id is not None and message.message_id in self.message_ids
        )


_NONE_SUPERSEDED: Final = _Superseded(frozenset(), (), frozenset())
_SUPERSEDED: ContextVar[_Superseded] = ContextVar(
    "maf_compaction_superseded", default=_NONE_SUPERSEDED
)

#: The key ``SessionContext.extend_messages`` stamps on the copy of every message a history
#: provider loads. Read here to tell a message loaded for this call from one the call itself
#: carries; see :func:`removable_whole`. :mod:`._carryover` keeps it true of a list it resumes.
_ATTRIBUTION_KEY: Final[str] = ATTRIBUTION_KEY

#: Marks a message no strategy may shorten, drop or shed. Named after ``EXCLUDED_KEY``, and
#: read the same way: absent means false, so an unannotated conversation behaves exactly as it
#: did before this existed.
PRESERVED_KEY: Final[str] = "_preserved"

#: Why a message was preserved, so a caller inspecting a conversation can tell which strategy
#: claimed it. Mirrors ``EXCLUDE_REASON_KEY``.
PRESERVE_REASON_KEY: Final[str] = "_preserve_reason"

HOST_CLAIM_KEY: Final[str] = "maf_host_claim"
HOST_EXCLUSION: Final[str] = "maf_host_exclusion"

#: On a written record that losslessly replaced one model-made record: that record's identity.
#: Stored with the message, like the written-record mark, so the record keeps its identity, and
#: positional rules count the excluded original in its place rather than both.
STANDS_IN_KEY: Final[str] = "maf_compaction_record_identity"


def set_preserved(message: Message, *, preserved: bool, reason: str | None = None) -> bool:
    """Mark ``message`` as protected from removal, or release it.

    Args:
        message: The message to annotate, mutated in place.

    Keyword Args:
        preserved: True to protect it, False to release it.
        reason: Recorded alongside the flag when given, so a conversation can be read back and
            the protecting strategy named. Left untouched when None, which keeps an earlier
            reason rather than blanking it.

    Returns:
        True if the flag's value changed, matching ``set_excluded``'s contract so a caller can
        fold it into a "did anything change" tally without a special case. Always False for a
        message superseded in the pass in hand (:func:`superseding`), which is never written.
    """
    if _SUPERSEDED.get().releases(message):
        return False
    changed = bool(message.additional_properties.get(PRESERVED_KEY, False)) != preserved
    if changed:
        message.additional_properties[PRESERVED_KEY] = preserved
    if reason is not None:
        message.additional_properties[PRESERVE_REASON_KEY] = reason
    return changed


def is_host_excluded(message: Message) -> bool:
    return bool(message.additional_properties.get(EXCLUDED_KEY)) and (
        message.additional_properties.get(HOST_CLAIM_KEY) is True
        or message.additional_properties.get(EXCLUDE_REASON_KEY) == HOST_EXCLUSION
    )


def is_preserved(message: Message) -> bool:
    """Return whether ``message`` may not be shortened, dropped or shed.

    Args:
        message: The message to inspect.

    Returns:
        True when the message carries the protection and no later copy of the same state
        supersedes it in the pass in hand (:func:`superseding`).
    """
    return _marked(message) and not _SUPERSEDED.get().releases(message)


def _marked(message: Message) -> bool:
    return bool(message.additional_properties.get(PRESERVED_KEY, False))


def superseded_messages(messages: Sequence[Message], key: SupersedeKey) -> tuple[Message, ...]:
    """Return the preserved messages a later preserved message with the same key supersedes.

    Only preserved messages are keyed, so an unpreserved later copy releases nothing, and a later
    copy that is excluded is not sent and releases nothing either. Read off the stored marks, not
    any overlay already bound.

    Args:
        messages: The conversation, in order.
        key: Names the state each preserved message holds.

    Returns:
        The superseded messages, in conversation order.
    """
    # The newest copy per key, by identity: one object can sit at several places in a list, and
    # the overlay releases by identity, so an earlier occurrence of the newest copy stays held.
    newest: dict[str, int] = {}
    released: dict[int, Message] = {}
    for message in reversed(messages):
        if not _marked(message) or (name := key(message)) is None:
            continue
        if name in newest:
            if id(message) != newest[name]:
                released.setdefault(id(message), message)
        elif not message.additional_properties.get(EXCLUDED_KEY, False):
            newest[name] = id(message)
    return tuple(m for m in messages if released.pop(id(m), None) is not None)


@contextmanager
def superseding(messages: Sequence[Message], key: SupersedeKey | None) -> Generator[None]:
    """Read superseded copies in ``messages`` as not preserved while the block runs.

    Nested scopes add to the enclosing one, so a step handed part of the list keeps every
    release the whole list made. With ``key`` None nothing changes. A host can wrap its own
    accounting in the same scope to see what a pass sees. A copy the pass makes of a released
    message (a replay view, say) stays released by its message id; a released message with no
    id is recognised only as the object itself. An id any other preserved message carries, keyed
    or not, is never released by id, so neither a copy of the newest state nor a message the
    host never keyed loses its protection through a shared id.
    """
    if key is None:
        yield
        return
    outer = _SUPERSEDED.get()
    released = superseded_messages(messages, key)
    added = tuple(message for message in released if id(message) not in outer.ids)
    if not added:
        yield
        return
    released_ids = {id(message) for message in released}
    held_ids = {
        message.message_id
        for message in messages
        if message.message_id is not None and id(message) not in released_ids and _marked(message)
    }
    added_message_ids = {
        message.message_id
        for message in added
        if message.message_id is not None and message.message_id not in held_ids
    }
    token = _SUPERSEDED.set(
        _Superseded(
            outer.ids.union(id(message) for message in added),
            (*outer.messages, *added),
            outer.message_ids | added_message_ids,
        )
    )
    try:
        yield
    finally:
        _SUPERSEDED.reset(token)


def any_preserved(messages: Iterable[Message]) -> bool:
    """Return whether any of ``messages`` is protected.

    Group-level removal is all-or-nothing -- a tool call without its result is a malformed
    conversation on most providers -- so a group is protected as soon as one of its members is,
    rather than only when all of them are. That is also the direction this package errs in
    everywhere else: keeping too much costs tokens a reader can see on the bill, and keeping
    too little costs a fact with no trace of where it went.

    Args:
        messages: The messages to inspect, typically one group's span.

    Returns:
        True when at least one is protected.
    """
    return any(is_preserved(message) for message in messages)


def stands_in(messages: Iterable[Message]) -> bool:
    """Return whether ``messages`` are only stand-ins for records excluded beside them."""
    members = list(messages)
    return bool(members) and all(
        isinstance(message.additional_properties.get(STANDS_IN_KEY), str) for message in members
    )


def removable_whole(
    messages: Sequence[Message], spans: Sequence[Mapping[str, Any]], span: Mapping[str, Any]
) -> bool:
    """Return whether excluding ``span`` removes its calls and their outputs together, everywhere.

    The rule every exclusion site in this package answers to: a function call and its output are
    removed together or not at all. Excluding a group's whole span keeps them together in the
    list the strategy is given, and that is not enough, for two reasons -- in each the removal
    would reach one half and not the other, and the provider refuses the call left without its
    output (``No tool output found for function call``) or the output left without its call.

    **A span whose members will not all keep the flag.** On the harness's live path each model
    call is compacted over a list built from two sources: the history provider's messages, which
    ``SessionContext.extend_messages`` loads as copies carrying ``_attribution``, and the messages
    the call itself carries in -- after a tool call, its result -- which are the very objects the
    history stores once the call returns. An exclusion flag set on a copy lasts for that call; one
    set on a carried-in message is stored with it. A group whose call was loaded and whose result
    was carried in therefore loses only its result for good, and the next call sends the call
    alone, which the provider refuses; merging a record on the call that carried the record's
    result in produces exactly that. Such a group is not removable on that call;
    on the next one its result has been stored and is loaded like the rest, and the group is
    removable whole again. The mark in :mod:`agent_framework._sessions` is read rather than any
    position, because it is what decides whether a flag lasts.

    **A span linked to another.** ``group_messages`` gives a call and an output that are not
    adjacent one ``group_id`` over two spans; excluding one span leaves the other. Nothing in this
    package separates a call from its output -- every insertion lands on a group boundary -- so
    this is refused rather than handled, and a caller that meets it keeps the group.

    Args:
        messages: The conversation ``spans`` index into.
        spans: Every span of the conversation, from ``group_messages``.
        span: The span a caller means to exclude.

    Returns:
        True when excluding the span's messages removes each call with its output, in the list
        the call is sent and in the stored history alike.
    """
    return (span["start_index"], span["end_index"]) in removable_spans(messages, spans)


#: Why a span cannot be removed whole (:func:`removal_blocks`).
IN_LINKED_GROUP: Final[str] = "belongs to a linked group"
MIXED_ATTRIBUTION: Final[str] = "mixes loaded and carried-in messages"
SPLIT_FROM_RESULT: Final[str] = "holds a call or a result whose partner is in another span"


def removable_spans(
    messages: Sequence[Message],
    spans: Sequence[Mapping[str, Any]],
    *,
    matches: Mapping[ContentPosition, tuple[ContentPosition, ...]] | None = None,
) -> set[tuple[int, int]]:
    """Compute whole-removal eligibility once for a pass whose message positions stay fixed."""
    blocked = removal_blocks(messages, spans, matches=matches)
    return {(span["start_index"], span["end_index"]) for span in spans}.difference(blocked)


def removal_blocks(
    messages: Sequence[Message],
    spans: Sequence[Mapping[str, Any]],
    *,
    matches: Mapping[ContentPosition, tuple[ContentPosition, ...]] | None = None,
) -> dict[tuple[int, int], str]:
    """Why each span that cannot be removed whole is blocked; a span left out can be."""
    if matches is None:
        matches = function_result_candidates(messages)
    counts = Counter(span["group_id"] for span in spans)
    containing: dict[int, tuple[int, int]] = {}
    blocked: dict[tuple[int, int], str] = {}
    for span in spans:
        key = (span["start_index"], span["end_index"])
        loaded: set[bool] = set()
        for index in range(key[0], key[1] + 1):
            containing[index] = key
            loaded.add(_ATTRIBUTION_KEY in messages[index].additional_properties)
        if counts[span["group_id"]] != 1:
            blocked[key] = IN_LINKED_GROUP
        elif len(loaded) > 1:
            blocked[key] = MIXED_ATTRIBUTION
    for result, candidates in matches.items():
        result_span = containing.get(result[0])
        for call in candidates:
            call_span = containing.get(call[0])
            if call_span != result_span:
                for key in (result_span, call_span):
                    if key is not None:
                        blocked.setdefault(key, SPLIT_FROM_RESULT)
    return blocked


def pending_result_messages(messages: Sequence[Message]) -> tuple[Message, ...]:
    """Return carried-in results answering calls loaded from history."""
    indices = {
        result[0]
        for result, candidates in function_result_candidates(messages).items()
        if _ATTRIBUTION_KEY not in messages[result[0]].additional_properties
        and any(_ATTRIBUTION_KEY in messages[call[0]].additional_properties for call in candidates)
    }
    return tuple(messages[index] for index in sorted(indices))
