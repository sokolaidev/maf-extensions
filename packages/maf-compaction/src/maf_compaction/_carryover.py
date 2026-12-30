"""Resume a per-call pass from the list the previous call's pass left.

A host that compacts before every model call rarely hands the strategy the list it compacted
last time. The framework's chat-middleware layer compacts a copy of the tool loop's list, and
per-service-call history persistence rebuilds each call's list as fresh copies of the stored
messages. Either way the records, notes and exclusions a pass left are gone on the next call,
and putting every decision back costs as much as a long conversation holds.

What does survive is each stored message's contents: a rebuilt list holds shallow copies, and a
shared one holds the messages themselves. So a pass keeps the list it left together with what
it was handed, and the next call, handed the same messages in the same order and state plus
new ones at the end, starts from the kept list and those new messages. Anything else is a
different conversation as far as this module can tell, and the pass runs as it always has.

The live list belongs to one strategy instance. A turn can save its layout separately from
the session's decisions; losing either form of the cache costs one full replay.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Iterable, Sequence
from copy import copy
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final, cast

from agent_framework import Content, Message
from agent_framework._compaction import (
    EXCLUDE_REASON_KEY,
    EXCLUDED_KEY,
    GROUP_ANNOTATION_KEY,
    GROUP_HAS_REASONING_KEY,
    GROUP_ID_KEY,
    GROUP_INDEX_KEY,
    GROUP_KIND_KEY,
    GROUP_TOKEN_COUNT_BASIS_KEY,
    GROUP_TOKEN_COUNT_KEY,
    SUMMARIZED_BY_SUMMARY_ID_KEY,
    SUMMARY_OF_GROUP_IDS_KEY,
    SUMMARY_OF_MESSAGE_IDS_KEY,
    group_messages,
)

from ._anchored import AnchoredCompactionStrategy, _is_marker  # pyright: ignore[reportPrivateUsage]
from ._artifacts import shed_note_text
from ._handed_form import handed_digest, noting
from ._media import COUNTED_PER_CALL_KEY, MESSAGE_COUNTED
from ._preserve import (
    _ATTRIBUTION_KEY,  # pyright: ignore[reportPrivateUsage]
    HOST_CLAIM_KEY,
    removal_blocks,
)
from ._request import RECALL_PROMPT_KEY
from ._shed import durable_message_id
from ._tool_rounds import SettledDecline
from ._view_digest import content_digest, is_per_call

if TYPE_CHECKING:
    from ._earlier_layout import EarlierLayout
    from ._tool_rounds import SettledTools

logger = logging.getLogger(__name__)

#: Written anew on every list a call is handed, so no evidence that a stored message changed.
_PER_CALL_PROPERTIES: Final[frozenset[str]] = frozenset(
    {GROUP_ANNOTATION_KEY, _ATTRIBUTION_KEY, HOST_CLAIM_KEY, MESSAGE_COUNTED}
)
_EXCLUSION_PROPERTIES: Final[frozenset[str]] = frozenset({EXCLUDED_KEY, EXCLUDE_REASON_KEY})
#: On a tool message: the call ids whose results the superseded-resource stage replaced with a
#: stand-in. Message-level, as the package's other markers are, and never part of what a provider
#: is sent.
SUPERSEDED_RESULTS_KEY: Final[str] = "maf_compaction_superseded_results"
SUPERSEDED_ARGUMENTS_KEY: Final[str] = "maf_compaction_superseded_arguments"
#: On the same messages: per replaced call or result, a digest of what it held before the stage
#: first replaced it, so a record write prepared on that content can still be matched (#3735).
REPLACED_SOURCES_KEY: Final[str] = "maf_compaction_replaced_sources"
_PER_CALL_ANNOTATIONS: Final[frozenset[str]] = frozenset(
    {
        GROUP_ID_KEY,
        GROUP_KIND_KEY,
        GROUP_INDEX_KEY,
        GROUP_HAS_REASONING_KEY,
        GROUP_TOKEN_COUNT_KEY,
        GROUP_TOKEN_COUNT_BASIS_KEY,
        COUNTED_PER_CALL_KEY,
    }
)


#: Where a member state (:meth:`CarriedView._member_state`) holds the message's links.
_LINKS_AT: Final[int] = 2
_NO_ANNOTATION: Final[object] = object()
_FIELD_ID: Final[str] = "id"
_FIELD_ROLE: Final[str] = "role"
_FIELD_AUTHOR: Final[str] = "author"
_FIELD_PROPERTY: Final[str] = "property"
_FIELD_LINKS: Final[str] = "links"
_FIELD_CONTENTS: Final[str] = "contents"


def _frozen(value: Any) -> Any:
    """Return a value that later in-place edits of ``value`` cannot change."""
    if isinstance(value, dict):
        mapping = cast(dict[Any, Any], value)
        pairs = [(str(key), _frozen(item)) for key, item in mapping.items()]
        return tuple(sorted(pairs, key=lambda pair: pair[0]))
    if isinstance(value, (list, tuple, set, frozenset)):
        return tuple(_frozen(item) for item in cast(Iterable[Any], value))
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return repr(value)


def _annotation(message: Message) -> dict[str, Any] | None:
    annotation = message.additional_properties.get(GROUP_ANNOTATION_KEY)
    return cast(dict[str, Any], annotation) if isinstance(annotation, dict) else None


def _host_state(message: Message, *, lifted: bool = False) -> tuple[Any, ...]:
    """Return what a host can change on a message between calls, besides its contents.

    A positional ``msg_N`` id is assigned afresh to each list and is no part of it. Neither is
    the group annotation: see :func:`_links`. A pass writes an included message's flag out as
    false, which says no more than its absence. ``lifted`` leaves out the exclusion flag and
    its reason, as the framework's summary reconciliation leaves a message.
    """
    left_out = _PER_CALL_PROPERTIES | _EXCLUSION_PROPERTIES if lifted else _PER_CALL_PROPERTIES
    properties = {
        key: item
        for key, item in message.additional_properties.items()
        if key not in left_out and (key != EXCLUDED_KEY or item)
    }
    return (
        message.role,
        message.author_name,
        message.message_id if durable_message_id(message.message_id) else None,
        _frozen(properties),
    )


def _links(message: Message) -> Any:
    """Return the summary links in a message's group annotation.

    The framework hands a loaded message as a shallow copy, so the copy's own flags stay on it
    while the annotation it shares with the stored message does not: a link a pass writes on a
    copy can show on the store. Links are therefore no evidence of a host's change, and are
    compared only to tell whether two messages are interchangeable.
    """
    annotation = _annotation(message)
    if annotation is None:
        return ()
    return _frozen(
        {key: item for key, item in annotation.items() if key not in _PER_CALL_ANNOTATIONS}
    )


def _token_count(message: Message) -> int | None:
    annotation = _annotation(message)
    count = None if annotation is None else annotation.get(GROUP_TOKEN_COUNT_KEY)
    return count if isinstance(count, int) else None


def _drop_token_count(message: Message) -> None:
    annotation = _annotation(message)
    if annotation is not None:
        annotation.pop(GROUP_TOKEN_COUNT_KEY, None)


def _same_contents(handed: Sequence[Content], stored: Sequence[Content]) -> bool:
    """Return whether a handed message carries the contents a stored one was handed with.

    Usually the very items: a loaded copy shares its list. A host can hand a stored message under
    a new list on every load -- the framework rebuilds one that mixes a resolved approval with
    other content -- and then the items are the same objects, or equal ones the host wrote in.
    """
    if handed is stored:
        return True
    return len(handed) == len(stored) and all(
        new is old or (new.type == old.type and new.to_dict() == old.to_dict())
        for new, old in zip(handed, stored, strict=True)
    )


def _unmarked(items: Sequence[Content]) -> list[Content]:
    return [item for item in items if not is_per_call(item)]


def _same_but_per_call(handed: Sequence[Content], stored: Sequence[Content]) -> bool:
    """Return whether the two differ in nothing but the items a host marked per call."""
    return _same_contents(_unmarked(handed), _unmarked(stored))


def _is_transient(message: Message) -> bool:
    """Return whether a message is the recall prompt, which is handed for one call only."""
    return bool(message.additional_properties.get(RECALL_PROMPT_KEY))


def _sent(messages: list[Message], handed: dict[int, Message] | None = None) -> list[int]:
    """Identify what a list sends: its included messages, in order.

    Args:
        messages: The list.
        handed: For a message standing in for a handed one, the handed one, by identity.
    """
    stands_for = handed or {}
    return [
        id(stands_for.get(id(message), message))
        for message in messages
        if not message.additional_properties.get(EXCLUDED_KEY, False)
    ]


class LayoutGap(StrEnum):
    """Why a carried view's layout cannot be represented, for the view-store turn line."""

    UNDIGESTED = "a handed message has no portable digest"
    EDITED_IN_PASS = "a source or its stand-in changed during the pass"
    KEPT_VIEW_CHANGED = "the kept view changed after compaction"
    KEPT_SOURCE_EDITED = "a source in the kept list was edited between calls"
    SHARED_EDIT = "a stored source changed between calls while the view still shows its edit"
    LAYOUT_CHANGED = "the kept messages no longer carry the layout the pass left"
    SHARED_MEMBER = "one kept message stands for two sources"
    UNRECORDED = "a source has no recorded digest"
    REWRITTEN = "a source was rewritten after it was recorded"
    MEMBER_CONTENTS = "a kept message's contents differ from its source"
    FOREIGN = "the view holds a message the pass did not write"
    ORDER = "the view holds its sources out of order"
    UNREADABLE = "a source cannot be read"


class CarryDecline(StrEnum):
    """Why a call could not continue the view the call before it carried."""

    KEPT_VIEW_CHANGED = "the kept view changed after compaction"
    KEPT_SOURCE_EDITED = "a source in the kept list was edited between calls"
    DEPARTS = "the list departs from the stored messages"
    STORED_CHANGED = "a stored message changed between calls"
    STORED_SOURCE_CHANGED = "a stored source changed between calls"
    REBUILT_SOURCE_CHANGED = "a rebuilt source changed between calls"
    SUMMARY_SOURCE_CHANGED = "a summary source changed between calls"
    REWRITTEN = "a stored message was rewritten after it was kept"
    SHORT = "fewer messages were handed than the last call stored"
    UNFIT = "the kept view could not be applied to the list"


@dataclass
class Handed:
    """A list as a call handed it, before its pass changed anything."""

    messages: list[Message]
    #: Each message's items as handed: a list edited in place afterwards no longer matches.
    contents: list[tuple[Content, ...]]
    digests: list[str | None]
    states: list[tuple[Any, ...]]
    links: list[Any]
    #: The message put in the list for each one handed: itself, unless a kept one stood in.
    stood: list[Message]
    #: Why a view built from this list cannot be represented; None while it can.
    unportable: LayoutGap | None = None
    #: Each message's digest as the host was handed it (:func:`~._handed_form.handed_form`),
    #: which a persisted view records and matches; ``digests`` is the list this call handed.
    forms: list[str | None] | None = None
    #: Persisted views must account for every covered source, including the unmodified tail.
    require_all_sources: bool = False
    rebuild_reason: str | None = None
    #: Why this list could not continue the carried view, and where, by position only.
    declined: CarryDecline | None = None
    declined_at: str = ""
    #: By position, the digest the package's own in-place edit left a message with after it was
    #: handed. ``digests`` follows such an edit while ``forms`` keeps the message as handed, so
    #: the edit reads as a host rewrite noted before handing does, and no other edit does.
    staged: dict[int, str] = field(default_factory=dict[int, str])
    #: By position, the digest a source was handed with, where a package edit reached only the
    #: stand-in, which then shares neither its source's contents nor the items edited;
    #: ``digests`` then follows the stand-in.
    _apart: dict[int, str] = field(default_factory=dict[int, str], repr=False)
    _editing: dict[int, str | None] = field(default_factory=dict[int, str | None], repr=False)
    _by_contents: dict[int, int] | None = field(default=None, repr=False)

    @classmethod
    def take(cls, messages: list[Message]) -> Handed:
        digests = [content_digest(message.contents) for message in messages]
        return cls(
            list(messages),
            [tuple(message.contents) for message in messages],
            digests,
            [_host_state(message) for message in messages],
            [_links(message) for message in messages],
            list(messages),
            # Only a host that noted its list can hand a form other than the contents.
            forms=[
                handed_digest(message, current=digest)
                for message, digest in zip(messages, digests, strict=True)
            ]
            if noting()
            else None,
        )

    def form(self, index: int) -> str | None:
        """The digest a persisted view records and matches for the message at ``index``."""
        return self.digests[index] if self.forms is None else self.forms[index]

    def items(self, index: int) -> tuple[Content, ...]:
        """The items a kept view holds for the message at ``index``, which ``digests`` reads."""
        if index in self._apart:
            return tuple(self.stood[index].contents)
        return self.contents[index]

    def editing(self, message: Message) -> None:
        """Note ``message`` as it stands, before the package edits one of its items in place."""
        if self._by_contents is None:
            # Built once the list is resumed, from what it then holds: a pass's copies share the
            # contents list of the message they stand for, and a source set aside is not edited.
            self._by_contents = {
                id(member.contents): index for index, member in enumerate(self.stood)
            }
        index = self._by_contents.get(id(message.contents))
        if index is not None and index not in self._editing:
            self._editing[index] = content_digest(message.contents)

    def edited(self) -> None:
        """Take the edits made since :meth:`editing` as the package's own.

        Only for a message that stood as it was handed until the edit, so a change by anyone
        else, before or after, still shows in :meth:`sources_gap`. The source tells
        whether the edit reached it: it does through a contents list or items the stand-in
        shares, and otherwise the stand-in is edited alone and the source stays as handed.
        """
        editing, self._editing = self._editing, {}
        for index, before in editing.items():
            if before is None or before != self.digests[index]:
                continue
            if self.forms is None:
                self.forms = list(self.digests)
            after = content_digest(self.stood[index].contents)
            # A source left in neither form was changed by someone else, and stays unaccounted.
            if (
                index not in self._apart
                and after != before
                and content_digest(self.messages[index].contents) == before
            ):
                self._apart[index] = before
            self.digests[index] = after
            if after is None:
                self.staged.pop(index, None)
            else:
                self.staged[index] = after

    def adopt(self, forms: dict[int, str | None]) -> None:
        """Read each message at these positions in the form given, left there by a package edit."""
        for index, form in forms.items():
            digest = self.digests[index]
            if digest is None:
                continue
            if self.forms is None:
                self.forms = list(self.digests)
            self.forms[index] = form
            self.staged[index] = digest

    @property
    def portable(self) -> bool:
        return self.unportable is None

    def sources_gap(self) -> LayoutGap | None:
        """Check the sources and their stand-ins before the completed pass releases either."""
        for index, (source, used, expected) in enumerate(
            zip(self.messages, self.stood, self.digests, strict=True)
        ):
            if _is_transient(source):
                continue
            if expected is None:
                return LayoutGap.UNDIGESTED
            if content_digest(source.contents) != self._apart.get(index, expected):
                return LayoutGap.EDITED_IN_PASS
            if used.contents is not source.contents and content_digest(used.contents) != expected:
                return LayoutGap.EDITED_IN_PASS
        return None


@dataclass(frozen=True)
class Resumed:
    """How a later call's list took up a kept view."""

    #: The view replaced the stored messages; False when the list already began with it.
    restored: bool
    #: The list now sends something else than the call handed.
    changed: bool


class CarriedView:
    """The list a pass left, and the list that pass was handed."""

    def __init__(
        self, handed: Handed, view: list[Message], *, continuing: CarriedView | None = None
    ) -> None:
        """Keep ``view`` for the next call.

        Args:
            handed: The list as the call handed it.
            view: The list as the pass left it.
            continuing: The view the handed list already began with. A list handed back as the
                last pass left it holds that pass's records and notes, which no rebuilt list
                will, so what was handed before it stays the account of the stored messages.
        """
        self.view = [message for message in view if not _is_transient(message)]
        self.settled_tools: SettledTools | None = None
        #: Why :attr:`settled_tools` is empty, for the next pass's log line.
        self.settled_decline = SettledDecline.UNSETTLED
        #: The parts of the pass that left this view that changed the list.
        self.settled_edits: tuple[str, ...] = ()
        self.earlier_layout: EarlierLayout | None = None
        #: Why this view's layout cannot be represented; None while it can.
        self.unportable = (
            handed.unportable
            or (continuing.unportable if continuing is not None else None)
            or handed.sources_gap()
        )
        self.decisions_before_storage: dict[str, Any] | None = None
        self._members = {id(message) for message in self.view}
        # A pass puts a shallow copy in a message's place and never rebinds a contents list, so
        # the copy is found by the list it shares.
        by_contents = {id(message.contents): message for message in self.view}
        self.contents: list[tuple[Content, ...]] = []
        self.digests: list[str | None] = []
        self.forms: list[str | None] = []
        self.states: list[tuple[Any, ...]] = []
        self.links: list[Any] = []
        self.standing: list[Message | None] = []
        # A summary can still name a source that has disappeared from the view.
        self.source_ids: list[str | None] = []
        # A handed message the pass replaced is not in the view, so nothing shows what a host
        # does to it afterwards. The state the pass left it in is kept to tell the two apart.
        self.replaced: dict[int, tuple[Any, ...]] = {}
        # By position, the digest a package edit left a source with (:attr:`Handed.staged`): a
        # later call handing it so hands the source this view recorded in ``forms``.
        self.staged: dict[int, str] = {}
        start = 0
        if continuing is not None:
            self.contents.extend(continuing.contents)
            self.digests.extend(continuing.digests)
            self.forms.extend(continuing.forms)
            self.states.extend(continuing.states)
            self.links.extend(continuing.links)
            self.replaced.update(continuing.replaced)
            for standing, mid in zip(continuing.standing, continuing.source_ids, strict=True):
                self.standing.append(self._member(standing, by_contents))
                self.source_ids.append(standing.message_id if standing is not None else mid)
            start = len(continuing.view)
            self.staged.update(continuing.staged)
            if handed.staged:
                # The handed list began with the kept one, so its messages are that view's.
                positions = {
                    id(member): position
                    for position, member in enumerate(continuing.standing)
                    if member is not None
                }
                for index, digest in handed.staged.items():
                    position = positions.get(id(handed.messages[index])) if index < start else None
                    if position is not None:
                        self.digests[position] = self.staged[position] = digest
        for index in range(start, len(handed.messages)):
            message = handed.messages[index]
            if _is_transient(message):
                continue
            if id(message) not in self._members:
                self.replaced[len(self.contents)] = _host_state(message)
            if index in handed.staged:
                self.staged[len(self.contents)] = handed.staged[index]
            self.contents.append(handed.items(index))
            self.digests.append(handed.digests[index])
            self.forms.append(handed.form(index))
            self.states.append(handed.states[index])
            self.links.append(handed.links[index])
            self.standing.append(self._member(handed.stood[index], by_contents))
            self.source_ids.append(handed.stood[index].message_id)
        self._inserted = self._members.difference(id(m) for m in self.standing if m is not None)
        self.completed = [self._member_state(message) for message in self.view]

    @property
    def portable(self) -> bool:
        return self.unportable is None

    def _member_state(self, message: Message) -> tuple[Any, ...]:
        inserted = content_digest(message.contents) if id(message) in self._inserted else None
        return message.message_id, _host_state(message), _links(message), inserted

    def matches_completed_view(self, start: int = 0) -> bool:
        """Return whether the kept messages still carry the layout the pass produced."""
        return len(self.view) == len(self.completed) and all(
            self._member_state(self.view[i]) == self.completed[i]
            for i in range(start, len(self.view))
        )

    def restore_shared_links(self) -> list[tuple[Message, Any]]:
        """Put back each kept message's summarized-by link that changed since the pass.

        A loaded message shares its annotation with the stored one (:func:`_links`), so the
        framework's summary reconciliation, run on a loaded copy, removes or retargets the link
        on the kept message too while the copy alone loses its flag. The pass's own link is put
        back on an annotation the kept message then owns, so the stored one stays as it is.
        All or nothing: where any kept message differs in something else, none is touched.

        Returns:
            Each kept message given an annotation of its own, with what it held before, for
            :meth:`return_links`.
        """
        if len(self.view) != len(self.completed):
            return []
        mended: list[tuple[Message, dict[str, Any]]] = []
        for message, then in zip(self.view, self.completed, strict=True):
            now = self._member_state(message)
            if now == then:
                continue
            kept, held = dict(then[_LINKS_AT]), dict(now[_LINKS_AT])
            link = kept.pop(SUMMARIZED_BY_SUMMARY_ID_KEY, None)
            held.pop(SUMMARIZED_BY_SUMMARY_ID_KEY, None)
            if (
                kept != held
                or not (link is None or isinstance(link, str))
                or (*now[:_LINKS_AT], *now[_LINKS_AT + 1 :])
                != (*then[:_LINKS_AT], *then[_LINKS_AT + 1 :])
            ):
                return []
            annotation = dict(_annotation(message) or {})
            if link is None:
                annotation.pop(SUMMARIZED_BY_SUMMARY_ID_KEY, None)
            else:
                annotation[SUMMARIZED_BY_SUMMARY_ID_KEY] = link
            mended.append((message, annotation))
        replaced: list[tuple[Message, Any]] = []
        for message, annotation in mended:
            properties = message.additional_properties
            replaced.append((message, properties.get(GROUP_ANNOTATION_KEY, _NO_ANNOTATION)))
            properties[GROUP_ANNOTATION_KEY] = annotation
        return replaced

    @staticmethod
    def return_links(replaced: list[tuple[Message, Any]]) -> None:
        """Give each message back the annotation :meth:`restore_shared_links` took from it."""
        for message, annotation in replaced:
            if annotation is _NO_ANNOTATION:
                message.additional_properties.pop(GROUP_ANNOTATION_KEY, None)
            else:
                message.additional_properties[GROUP_ANNOTATION_KEY] = annotation

    def completed_view_change(self) -> str:
        """Where the kept messages first differ from that layout: a position and field names."""
        kept, recorded = len(self.view), len(self.completed)
        if kept != recorded:
            return f"{kept} kept messages, {recorded} recorded"
        for index, (message, then) in enumerate(zip(self.view, self.completed, strict=True)):
            now = self._member_state(message)
            if now != then:
                return f"kept message {index} of {kept}: {', '.join(_changed_fields(now, then))}"
        return ""

    def _member(self, standing: Message | None, by_contents: dict[int, Message]) -> Message | None:
        if standing is None or id(standing) in self._members:
            return standing
        return by_contents.get(id(standing.contents))

    def _unchanged(self, position: int, state: tuple[Any, ...]) -> bool:
        """Return whether a stored message is in a state this view accounts for."""
        if state == self.states[position]:
            return True
        standing = self.standing[position]
        # The host stores the very message the view holds, changed by a pass or by the host.
        if standing is not None and state == _host_state(standing):
            return True
        if standing is not None and self._lifted_by_reconciliation(standing, state):
            return True
        return state == self.replaced.get(position)

    @staticmethod
    def _lifted_by_reconciliation(standing: Message, state: tuple[Any, ...]) -> bool:
        """Whether a handed copy is the kept message with only its exclusion taken off.

        The framework reconciles a call's list ahead of the pass, and takes the flag, its reason
        and the link off every message whose summary that list does not hold. A summary the
        package wrote is in the view alone, so each message it covers is handed that way when a
        call is handed the stored list, as a run restarted after an approval is. The view stands
        in for the handed list either way, so the copy is the message the view excluded.
        """
        return (
            standing.additional_properties.get(EXCLUDED_KEY) is True
            and isinstance((_annotation(standing) or {}).get(SUMMARIZED_BY_SUMMARY_ID_KEY), str)
            and state == _host_state(standing, lifted=True)
        )

    def begins(self, messages: list[Message]) -> bool:
        """Return whether a list is handed back as the pass left it, with or without more."""
        view = self.view
        return len(messages) >= len(view) and all(
            message is kept for message, kept in zip(messages, view, strict=False)
        )

    def resume(self, messages: list[Message], current: Handed) -> Resumed | None:
        """Replace the messages this view was built from with the view, keeping what is new.

        The list a call is handed says which messages are loaded copies and which the call
        carried in, by the framework's attribution mark, and the package reads that mark to
        know where an exclusion flag lasts (see ``removable_whole``). So the view is brought
        to what this call was handed before it stands in: where the store holds what the view
        holds, this call's own message takes the view's place, and every other message of the
        view takes this call's mark. A pass that resumes then sets its flags where a pass over
        the handed list would have.

        Args:
            messages: The list a later call was handed, mutated in place when it resumes.
            current: That list as handed.

        Returns:
            None when the list does not continue the one this view was built from, in which
            case nothing was changed.
        """
        matches = self.matches_completed_view()
        restored = [] if matches else self.restore_shared_links()
        resumed = self._resume(messages, current, matches=matches or bool(restored))
        if resumed is None:
            self.return_links(restored)
        elif restored:
            logger.info(
                "Compaction put back the summarized-by link of %d kept message(s), changed "
                "through an annotation shared with a loaded copy.",
                len(restored),
            )
        return resumed

    def _resume(self, messages: list[Message], current: Handed, *, matches: bool) -> Resumed | None:
        begins = self.begins(messages)
        if not matches:
            if begins:
                current.unportable = self.unportable or LayoutGap.KEPT_VIEW_CHANGED
            _departed(current, CarryDecline.KEPT_VIEW_CHANGED, self.completed_view_change())
            return None
        if begins:
            # As this call was handed them: a host rewrite inside the call is no edit between calls.
            handed_at = {id(message): index for index, message in enumerate(self.view)}
            adopted: dict[int, str | None] = {}
            for position, (member, form) in enumerate(zip(self.standing, self.forms, strict=True)):
                if member is None:
                    continue
                index = handed_at[id(member)]
                if self._left_staged(position, current.digests[index]):
                    adopted[index] = form
                elif current.form(index) != form:
                    current.unportable = self.unportable or LayoutGap.KEPT_SOURCE_EDITED
                    _departed(current, CarryDecline.KEPT_SOURCE_EDITED, f"kept source {position}")
                    return None
            current.adopt(adopted)
            return Resumed(restored=False, changed=False)
        members = self._members
        stored = len(self.contents)
        position = 0
        tail_start = len(messages)
        paired: list[tuple[Message, Message, int]] = []
        refresh: set[int] = set()
        adopted: dict[int, str | None] = {}
        unportable = self.unportable
        for index, message in enumerate(messages):
            if position == stored:
                tail_start = index
                break
            same_form = (
                self.portable
                and current.forms is not None
                and current.forms[index] is not None
                and current.forms[index] == self.forms[position]
                and current.digests[index] is not None
            )
            same = same_form or _same_contents(message.contents, self.contents[position])
            per_call = not same and _same_but_per_call(message.contents, self.contents[position])
            if not same and not per_call:
                if id(message) in members:
                    # The host kept something the pass inserted, and the view already holds it.
                    continue
                _departed(current, CarryDecline.DEPARTS, f"stored message {position} of {stored}")
                return None
            if not self._unchanged(position, current.states[index]):
                _departed(
                    current, CarryDecline.STORED_CHANGED, f"stored message {position} of {stored}"
                )
                return None
            standing = self.standing[position]
            if self._left_staged(position, current.digests[index]):
                adopted[index] = self.forms[position]
            elif self.forms[position] != current.form(index):
                if current.require_all_sources:
                    _departed(
                        current, CarryDecline.STORED_SOURCE_CHANGED, f"stored source {position}"
                    )
                    return None
                handed_items = _unmarked(message.contents)
                kept_items = _unmarked(self.contents[position])
                if current.forms is not None and (
                    len(handed_items) != len(kept_items)
                    or any(
                        new is not old for new, old in zip(handed_items, kept_items, strict=True)
                    )
                ):
                    _departed(
                        current, CarryDecline.REBUILT_SOURCE_CHANGED, f"rebuilt source {position}"
                    )
                    return None
                if standing is None or (_annotation(standing) or {}).get(
                    SUMMARIZED_BY_SUMMARY_ID_KEY
                ):
                    _departed(
                        current, CarryDecline.SUMMARY_SOURCE_CHANGED, f"summary source {position}"
                    )
                    return None
                # A shared edit can still be visible in this live view. A later turn
                # must rebuild decisions whose sources no longer match the original pass.
                unportable = unportable or LayoutGap.SHARED_EDIT
            if standing is not None:
                if same_form and message.contents is not standing.contents:
                    refresh.add(index)
                elif not _same_contents(message.contents, standing.contents):
                    if not _same_but_per_call(message.contents, standing.contents):
                        _departed(
                            current,
                            CarryDecline.REWRITTEN,
                            f"stored message {position} of {stored}",
                        )
                        return None
                    # This call's per-call items are sent, and the last call's are not.
                    refresh.add(index)
                paired.append((standing, message, index))
            position += 1
        if position < stored:
            _departed(current, CarryDecline.SHORT, f"{position} of {stored} handed")
            return None
        resumed = apply_view(self.view, messages, current, paired, tail_start, refresh=refresh)
        if resumed is None:
            _departed(current, CarryDecline.UNFIT)
            return None
        current.unportable = unportable
        current.adopt(adopted)
        return resumed

    def sources_in(self, handed: Handed, count: int) -> tuple[list[Message], int]:
        """The sources of a list this view resumed on, and how many of its first ``count`` it holds.

        A host that hands back the list a pass left also hands what that pass inserted, and not
        the sources it removed.
        """
        standing = {id(message) for message in self.standing if message is not None}
        inserted = {id(message) for message in self.view} - standing
        sources = [
            stood
            for message, stood in zip(handed.messages, handed.stood, strict=True)
            if id(message) not in inserted
        ]
        if self.begins(handed.messages):
            count -= sum(message is None for message in self.standing[:count])
        return sources, count

    def _left_staged(self, position: int, digest: str | None) -> bool:
        """Whether a source is handed as the package's own edit left it, so in a form known."""
        return digest is not None and self.staged.get(position) == digest


def _changed_fields(now: tuple[Any, ...], then: tuple[Any, ...]) -> list[str]:
    """Name what differs between two member states, never a value."""
    (now_id, now_host, now_links, now_inserted) = now
    (then_id, then_host, then_links, then_inserted) = then
    (now_role, now_author, now_durable, now_properties) = now_host
    (then_role, then_author, then_durable, then_properties) = then_host
    fields: list[str] = []
    if now_id != then_id or now_durable != then_durable:
        fields.append(_FIELD_ID)
    if now_role != then_role:
        fields.append(_FIELD_ROLE)
    if now_author != then_author:
        fields.append(_FIELD_AUTHOR)
    before, after = dict(then_properties), dict(now_properties)
    fields.extend(
        f"{_FIELD_PROPERTY} {key}"
        for key in sorted(before.keys() | after.keys())
        if (key in before) != (key in after) or before.get(key) != after.get(key)
    )
    if now_links != then_links:
        fields.append(_FIELD_LINKS)
    if now_inserted != then_inserted:
        fields.append(_FIELD_CONTENTS)
    return fields


def _departed(current: Handed, reason: CarryDecline, at: str = "") -> None:
    current.declined, current.declined_at = reason, at
    logger.debug(
        "Compaction put its decisions back in full: %s%s.", reason.value, f" at {at}" if at else ""
    )


def apply_view(
    view: list[Message],
    messages: list[Message],
    current: Handed,
    paired: list[tuple[Message, Message, int]],
    tail_start: int,
    *,
    omitted: Iterable[int] = (),
    refresh: Collection[int] = (),
) -> Resumed | None:
    """Commit a matched prefix, respecting this call's attribution, token counts and tail IDs."""
    excluded = {index for kept, _, index in paired if kept.additional_properties.get(EXCLUDED_KEY)}
    excluded.update(omitted)
    unfit = _removals_unfit(view, current.messages, excluded, messages[tail_start:])
    if unfit is not None:
        # Only this check knows why; the caller sees only that nothing resumed.
        logger.debug("Compaction view does not fit this call's history: %s.", unfit)
        return None
    tail = messages[tail_start:]
    replacements: dict[int, Message] = {}
    stands_for: dict[int, Message] = {}
    before = _sent(messages)
    for standing, message, index in paired:
        if standing is message:
            continue
        if current.states[index] == _host_state(standing) and current.links[index] == _links(
            standing
        ):
            # A positional id is this list's own; the view's is the one its notes refer to.
            message.message_id = standing.message_id
            replacements[id(standing)] = message
            continue
        if index in refresh:
            # Keep the compaction annotations on this call's rewritten contents.
            fresh = copy(standing)
            fresh.contents = message.contents
            fresh.additional_properties = dict(standing.additional_properties)
            if (group := _annotation(standing)) is not None:
                fresh.additional_properties[GROUP_ANNOTATION_KEY] = dict(group)
            _drop_token_count(fresh)
            replacements[id(standing)] = fresh
            standing = fresh
        current.stood[index] = standing
        stands_for[id(standing)] = message
        if _ATTRIBUTION_KEY in message.additional_properties:
            standing.additional_properties[_ATTRIBUTION_KEY] = message.additional_properties[
                _ATTRIBUTION_KEY
            ]
        else:
            standing.additional_properties.pop(_ATTRIBUTION_KEY, None)
        # A count the host dropped is one it wants taken again.
        if _token_count(message) is None:
            _drop_token_count(standing)
    resumed = [replacements.get(id(message), message) for message in view]
    taken = {message.message_id for message in resumed if message.message_id}
    for message in tail:
        if _taken_by_view(message, taken):
            message.message_id = None
    messages[:] = [*resumed, *tail]
    return Resumed(restored=True, changed=_sent(messages, stands_for) != before)


def _taken_by_view(message: Message, taken: Collection[str]) -> bool:
    """Whether a message handed after the view carries a positional id the view already holds.

    This list's positional ids were assigned without the view's, so they can collide. Such a
    message gives its id up once it follows the view, and grouping numbers it afresh.
    """
    return message.message_id in taken and not durable_message_id(message.message_id)


def _positions(indices: Iterable[int]) -> str:
    """Positions as runs, ``1, 4-6``."""
    runs: list[list[int]] = []
    for index in sorted(indices):
        if runs and index == runs[-1][1] + 1:
            runs[-1][1] = index
        else:
            runs.append([index, index])
    return ", ".join(str(first) if first == last else f"{first}-{last}" for first, last in runs)


def _named(group: dict[str, Any], holding: dict[str, list[dict[str, Any]]]) -> str:
    """A group by its id, kind and positions, and how many groups of the list share that id."""
    group_id = group["group_id"]
    named = f"{group_id} ({group['kind']} {group['start_index']}-{group['end_index']}"
    if (shared := len(holding[group_id])) > 1:
        named += f", one of {shared} groups with that id"
    return f"{named})"


def _removals_unfit(
    view: list[Message],
    messages: list[Message],
    excluded: set[int],
    tail: Sequence[Message] = (),
) -> str | None:
    """Why whole-group exclusions or their notes do not fit the history this call received.

    None when they fit. The reason names positions, group kinds and group ids, never content.

    Args:
        view: The kept view.
        messages: The list this call was handed.
        excluded: Positions in ``messages`` the view leaves out.
        tail: What this call adds after the view.
    """
    notes = [message for message in view if _is_marker(message)]
    if not excluded and not notes:
        return None
    # Grouping assigns missing positional IDs. A rejected layout must leave the input untouched.
    history = [message if message.message_id else copy(message) for message in messages]
    groups = group_messages(history)
    blocked = removal_blocks(history, groups)
    # A note is read off its neighbours in the list it was written into. The view still holds
    # the records and notes the loaded history may lack, so notes are checked as the call sends:
    # with the tail's colliding positional ids given up, as ``apply_view`` gives them up.
    taken = {message.message_id for message in view if message.message_id}
    sent = [message if message.message_id else copy(message) for message in view]
    for message in tail:
        sending = message if message.message_id else copy(message)
        if _taken_by_view(message, taken):
            sending = copy(message)
            sending.message_id = None
        sent.append(sending)
    # The framework gives a tool result it links to an earlier call its call's group id, so one
    # id can name several groups.
    holding: dict[str, list[dict[str, Any]]] = {}
    for group in group_messages(sent):
        holding.setdefault(group["group_id"], []).append(group)
    by_id = {group_id: groups[-1] for group_id, groups in holding.items()}
    for group in groups:
        start, end = group["start_index"], group["end_index"]
        members = range(start, end + 1)
        if not excluded.intersection(members):
            continue
        where = f"the {group['kind']} group of messages {start}-{end}"
        cut = _positions(excluded.intersection(members))
        if (why := blocked.get((start, end))) is not None:
            return f"{where}, excluded at {cut}, cannot be removed whole: it {why}"
        if not excluded.issuperset(members):
            return f"{where} is only partly excluded, at {cut}"
    for note in notes:
        links = note.additional_properties[GROUP_ANNOTATION_KEY]
        group_ids = links[SUMMARY_OF_GROUP_IDS_KEY]
        source_ids: list[str | None] = []
        texts: list[str] = []
        previous: dict[str, Any] | None = None
        for group_id in group_ids:
            group = by_id.get(group_id)
            if group is None:
                return "a note stands for a group this call's history does not hold"
            start, end = group["start_index"], group["end_index"]
            if group["kind"] not in {"tool_call", "assistant_text"}:
                return f"a note stands for messages {start}-{end}, a {group['kind']} group"
            if previous is not None and start <= previous["end_index"]:
                return (
                    f"a note's groups overlap at message {start}: "
                    f"{_named(previous, holding)}, then {_named(group, holding)}"
                )
            previous = group
            text = AnchoredCompactionStrategy._note_for(sent, group)  # pyright: ignore[reportPrivateUsage]
            if text is None:
                return f"a note stands for messages {start}-{end}, which no note describes"
            texts.append(text)
            source_ids.extend(m.message_id for m in sent[start : end + 1])
        if links[SUMMARY_OF_MESSAGE_IDS_KEY] != source_ids:
            return "a note's source ids differ from this call's messages"
        if note.text != shed_note_text(texts, len(group_ids)):
            return "a note's text differs from the note its groups give"
    return None
