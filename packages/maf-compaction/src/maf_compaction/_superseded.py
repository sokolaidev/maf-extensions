"""Shorten tool results and call arguments that a later call made out of date.

A read of a resource is stale once a later call changes that resource, and the body a write
call sent goes on being re-sent as input on every later request. Only the host knows which
tools read or change which resource, so it declares them as :class:`ResourceTool` specs, and
:class:`SupersededResourceCompactionStrategy` applies these rules over the included messages
in order (#3031):

- only a call the ``succeeded`` hook accepts counts, reads included: a failed read is no
  copy, supersedes nothing and is never shortened;
- a successful change to a resource supersedes every earlier result that read it, whole or
  slice;
- a successful whole read or a successful whole change supersedes an earlier call's
  ``content_args`` for that resource; a partial change does not, since two edits to different
  parts of a resource are both still current;
- a call supersedes only copies whose result was already in the conversation when it was
  issued; two exchanges that overlap, each call issued before the other's result, supersede
  neither one another, and every whole copy overlapping the newest is kept, since which took
  effect first is unknown;
- a slice supersedes nothing;
- the newest whole copy of a resource is never shortened, unless a successful whole change
  (a write or a delete) came after it.

A superseded result is replaced with a short stand-in naming the superseding call; a
superseded argument is replaced in place, so every call keeps its id, its name, its resource
arguments and a JSON object of arguments. Nothing is excluded and no message is removed.
Nothing at or before the last retained reasoning block is edited anew, since a signed
reasoning block is bound to the prefix it was produced on; a replacement accepted before that
reasoning existed is put back there from the strategy's accepted edits, whatever the current
plan says, and the composition keeps them in its decisions and the strategy alone in
``session_state()``. A stand-in is recognised by the provenance recorded on its message
(:data:`SUPERSEDED_RESULTS_KEY`, per result: its position and call id), never by its text
alone. Every other decision is a pure function of the messages, so a second pass over its
own output changes nothing.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any, Final, cast

from agent_framework import Content, FileAccessProvider, Message
from agent_framework._compaction import EXCLUDED_KEY

from ._carryover import _drop_token_count  # pyright: ignore[reportPrivateUsage]
from ._occurrences import function_result_candidates
from ._offload import off_loop
from ._preserve import _marked as _host_preserved  # pyright: ignore[reportPrivateUsage]
from ._shed import durable_message_id
from ._toolsummary import (  # pyright: ignore[reportPrivateUsage]
    _last_reasoning_index,  # pyright: ignore[reportPrivateUsage]
    _reasoning_prefix_guard_on,  # pyright: ignore[reportPrivateUsage]
)
from ._view_digest import json_digest

__all__ = [
    "MAF_FILE_ACCESS_TOOLS",
    "SUPERSEDED_ARGUMENT_TEMPLATE",
    "SUPERSEDED_RESULTS_KEY",
    "SUPERSEDED_RESULT_TEMPLATE",
    "FileAccessArgument",
    "ResourceKey",
    "ResourceSucceeded",
    "ResourceTool",
    "SupersededResourceCompactionStrategy",
    "maf_file_access_succeeded",
]

#: What a superseded result reads as. Kept short: it is what the model sees in place of the
#: content, and the call id is enough to find the newer copy.
SUPERSEDED_RESULT_TEMPLATE: Final[str] = (
    "[Out of date: superseded by call {call_id}. Read the resource again for its content.]"
)
#: What a superseded content argument reads as.
SUPERSEDED_ARGUMENT_TEMPLATE: Final[str] = "[Superseded by call {call_id}.]"

#: ``resource_key(tool, argument, value)``: the resource identity a value names, or None.
type ResourceKey = Callable[[str, str, Any], str | None]
#: ``succeeded(tool, arguments, result_text)``: whether a change call took effect.
type ResourceSucceeded = Callable[[str, Mapping[str, Any], str], bool]


@dataclass(frozen=True, slots=True)
class ResourceTool:
    """How one tool reads or changes resources, by argument name.

    Attributes:
        name: The tool's function name as it appears on its calls.
        reads: Arguments naming a resource whose content the call's result carries.
        changes: Arguments naming a resource the call changes.
        content_args: Arguments carrying the content written, replaced once superseded.
        whole: Whether the call reads or writes the whole resource or a slice of it.
    """

    name: str
    reads: tuple[str, ...] = ()
    changes: tuple[str, ...] = ()
    content_args: tuple[str, ...] = ()
    whole: bool = True

    def __post_init__(self) -> None:
        """Normalise sequences to tuples and refuse a spec that could never act."""
        for attribute in ("reads", "changes", "content_args"):
            names = cast(Sequence[str], getattr(self, attribute))
            object.__setattr__(self, attribute, tuple(str(name) for name in names))
        if not self.name:
            raise ValueError("ResourceTool.name must be non-empty.")
        if not self.reads and not self.changes:
            raise ValueError(f"ResourceTool {self.name!r} must read or change a resource.")
        if self.content_args and not self.changes:
            raise ValueError(f"ResourceTool {self.name!r} has content_args but changes nothing.")


class FileAccessArgument(StrEnum):
    """Argument names of the framework's ``FileAccessProvider`` tools."""

    FILE_NAME = "file_name"
    CONTENT = "content"
    OLD_STRING = "old_string"
    NEW_STRING = "new_string"
    EDITS = "edits"


_FILE: Final[tuple[str, ...]] = (FileAccessArgument.FILE_NAME,)

#: The ``FileAccessProvider`` tools, unprefixed. Pass with :func:`maf_file_access_succeeded`.
MAF_FILE_ACCESS_TOOLS: Final[tuple[ResourceTool, ...]] = (
    ResourceTool(FileAccessProvider.READ_TOOL_NAME, reads=_FILE),
    ResourceTool(FileAccessProvider.READ_LINES_TOOL_NAME, reads=_FILE, whole=False),
    ResourceTool(
        FileAccessProvider.WRITE_TOOL_NAME,
        changes=_FILE,
        content_args=(FileAccessArgument.CONTENT,),
    ),
    ResourceTool(
        FileAccessProvider.REPLACE_TOOL_NAME,
        changes=_FILE,
        content_args=(FileAccessArgument.OLD_STRING, FileAccessArgument.NEW_STRING),
        whole=False,
    ),
    ResourceTool(
        FileAccessProvider.REPLACE_LINES_TOOL_NAME,
        changes=_FILE,
        content_args=(FileAccessArgument.EDITS,),
        whole=False,
    ),
    ResourceTool(FileAccessProvider.DELETE_TOOL_NAME, changes=_FILE),
)

# The provider's change success texts; every failure it reports is worded differently.
_FILE_ACCESS_SUCCESS: Final[dict[str, str]] = {
    FileAccessProvider.WRITE_TOOL_NAME: "File '{name}' written.",
    FileAccessProvider.DELETE_TOOL_NAME: "File '{name}' deleted.",
    FileAccessProvider.REPLACE_TOOL_NAME: r"Replaced [1-9]\d* occurrence\(s\) in '{name}'\.",
    FileAccessProvider.REPLACE_LINES_TOOL_NAME: r"Replaced [1-9]\d* line\(s\) in '{name}'\.",
}
_FILE_ACCESS_PATTERNS: Final[frozenset[str]] = frozenset(
    {FileAccessProvider.REPLACE_TOOL_NAME, FileAccessProvider.REPLACE_LINES_TOOL_NAME}
)
# A read succeeds with the content itself, so a read is judged by the failures the provider
# reports: these, and the framework's own ``Error: ...`` results (a rejected approval, a tool
# that raised).
_FILE_ACCESS_READ_FAILURES: Final[dict[str, tuple[str, ...]]] = {
    FileAccessProvider.READ_TOOL_NAME: ("Could not read file '{name}':",),
    FileAccessProvider.READ_LINES_TOOL_NAME: ("Could not read lines from file '{name}':",),
}
_FILE_NOT_FOUND: Final[str] = "File '{name}' not found."
_FRAMEWORK_ERROR_PREFIX: Final[str] = "Error: "


def maf_file_access_succeeded(tool: str, arguments: Mapping[str, Any], result_text: str) -> bool:
    """Return whether a ``FileAccessProvider`` call reported success.

    The provider returns plain strings for failures as well as successes. A change succeeds only
    on its exact success text, so a refusal or an approval rejection is not a success. A read
    returns the content itself, so it succeeds unless its result is one of the provider's read
    failures (not found, could not read) or a framework ``Error: ...`` result.
    """
    name = arguments.get(FileAccessArgument.FILE_NAME)
    if not isinstance(name, str):
        return False
    text = result_text.strip()
    failures = _FILE_ACCESS_READ_FAILURES.get(tool)
    if failures is not None:
        return not (
            text.startswith(_FRAMEWORK_ERROR_PREFIX)
            or text == _FILE_NOT_FOUND.format(name=name)
            or any(text.startswith(failure.format(name=name)) for failure in failures)
        )
    template = _FILE_ACCESS_SUCCESS.get(tool)
    if template is None:
        return False
    if tool in _FILE_ACCESS_PATTERNS:
        return re.fullmatch(template.format(name=re.escape(name)), text) is not None
    return text == template.format(name=name)


@dataclass(slots=True)
class _Copy:
    """A result that read a resource, or a call's content arguments for one.

    ``call`` and ``result`` are where its exchange's call and result sit, as (message, slot),
    so ordering is read from the conversation and not from the order results were delivered.
    """

    owner: int
    call: tuple[int, int]
    result: tuple[int, int]
    whole: bool
    current: bool
    superseded_by: str | None = None


@dataclass(slots=True)
class _Owner:
    """One rewritable piece: a result's text, or a call's content arguments."""

    message: Message
    content: Content
    is_result: bool
    content_args: tuple[str, ...] = ()
    copies: list[_Copy] = field(default_factory=lambda: [])
    #: The call this piece belongs to: a result's call, or the call holding the arguments.
    call: Content | None = None


_STAND_IN_PREFIX, _STAND_IN_SUFFIX = SUPERSEDED_RESULT_TEMPLATE.split("{call_id}")
#: On a tool message: the call ids whose results this strategy replaced with a stand-in.
#: Message-level, as the package's other markers are, so it travels with saved and persisted
#: views and is never part of what a provider is sent.
SUPERSEDED_RESULTS_KEY: Final[str] = "maf_compaction_superseded_results"


def _is_stand_in(message: Message, result: Content, text: str) -> bool:
    """A result this strategy replaced: it was a successful read when it was.

    Recognised by the provenance recorded when it was replaced, never by its text alone, so a
    genuine read that happens to read like a stand-in still has to pass the hook.
    """
    marked = message.additional_properties.get(SUPERSEDED_RESULTS_KEY)
    occurrence = _marked_occurrence(message, result)
    return (
        isinstance(marked, list)
        and occurrence is not None
        and occurrence in cast(list[str], marked)
        and text.startswith(_STAND_IN_PREFIX)
        and text.endswith(_STAND_IN_SUFFIX)
    )


def _marked_occurrence(message: Message, result: Content) -> str | None:
    """One result within its message, by position and call id: providers reuse call ids."""
    slot = next(
        (index for index, content in enumerate(message.contents) if content is result), None
    )
    return None if slot is None else f"{slot}:{result.call_id}"


def _edit_key(owner: _Owner) -> str | None:
    """What binds a replacement to one occurrence and its source.

    The owning message's durable id and the content's position in it name the occurrence,
    since providers reuse call ids; the half, the call id and a digest of the call's tool, its
    full original arguments and, for a result, its text name the source. None when the message
    has no durable id or a result no single call, so nothing unidentifiable is replayed.
    """
    message_id = owner.message.message_id
    if not durable_message_id(message_id):
        return None
    slot = next(
        (index for index, content in enumerate(owner.message.contents) if content is owner.content),
        None,
    )
    if slot is None:
        return None
    # Bound to the call's tool and every original argument, not only what is replaced, so a
    # history edit to the tool or a resource argument cannot inherit an earlier edit.
    call = owner.call
    parsed = None if call is None else _arguments(call)
    if call is None or parsed is None:
        return None
    source: Any = {"tool": call.name, "arguments": parsed[0]}
    if owner.is_result:
        source["result"] = _result_text(owner.content)
    try:
        digest = json_digest(source)
    except (TypeError, ValueError):
        return None
    half = _EditHalf.RESULT if owner.is_result else _EditHalf.ARGUMENTS
    return json.dumps([half.value, message_id, slot, owner.content.call_id, digest])


def _occurrence_of(key: str) -> str:
    """An edit key without its source digest: the one occurrence it names."""
    return json.dumps(json.loads(key)[:-1])


class _EditHalf(StrEnum):
    RESULT = "result"
    ARGUMENTS = "arguments"


def _overlap(first: _Copy, second: _Copy) -> bool:
    """Whether two exchanges ran at once: each call issued before the other's result."""
    return first.call < second.result and second.call < first.result


def _is_excluded(message: Message) -> bool:
    return bool(message.additional_properties.get(EXCLUDED_KEY, False))


def _arguments(content: Content) -> tuple[dict[str, Any], bool] | None:
    """Return a call's arguments as a dict, and whether they arrived as a JSON string."""
    raw = content.arguments
    if raw is None or raw == "":
        return {}, isinstance(raw, str)
    if isinstance(raw, Mapping):
        return dict(raw), False
    try:
        parsed = json.loads(raw)
    except ValueError:
        return None
    return (cast(dict[str, Any], parsed), True) if isinstance(parsed, dict) else None


def _result_text(content: Content) -> str:
    texts = [item.text or "" for item in content.items or [] if item.type == "text"]
    if texts:
        return "\n".join(texts)
    return content.result if isinstance(content.result, str) else str(content.result or "")


def _rewritable_result(content: Content) -> bool:
    """Plain text items sharing one set of properties, all a stand-in can carry unchanged.

    The stand-in keeps a text item's ``additional_properties`` and nothing else, so an item
    with annotations, a provider representation or any other field is left as it is.
    """
    items = content.items or []
    plain = Content.from_text("").to_dict(exclude=_STAND_IN_FIELDS)
    if any(
        item.type != "text"
        or item.raw_representation is not None
        or item.to_dict(exclude=_STAND_IN_FIELDS) != plain
        for item in items
    ):
        return False
    return all(item.additional_properties == items[0].additional_properties for item in items)


_COMPACT: Final[tuple[str, str]] = (",", ":")
_ACCEPTED_EDITS_KEY: Final[str] = "accepted_edits"
#: The text item fields a stand-in carries over: its text and its properties.
_STAND_IN_FIELDS: Final[set[str]] = {"text", "additional_properties"}


def _value_text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


class SupersededResourceCompactionStrategy:
    """Replace tool results and content arguments a later call made out of date.

    Args:
        tools: How each tracked tool reads or changes resources. Calls to any other tool, and
            their results, are never touched.

    Keyword Args:
        resource_key: ``resource_key(tool, argument, value)`` normalises an argument value into
            a resource identity; None means the value is not tracked. The default takes a
            string value as it is and tracks nothing else.
        succeeded: ``succeeded(tool, arguments, result_text)`` says whether a call took
            effect: a change that changed its resource, or a read that returned its content.
            ``arguments`` are the call's arguments without its ``content_args``, so the answer
            cannot move once those are replaced. Without it nothing supersedes anything, so a
            failed or declined call cannot hide the last good copy.

    Results of calls that change a resource are never replaced, since the success hook reads
    them on every pass, and only a read's own stand-in counts as its success. A result holding
    media, text items with differing additional properties, or text items carrying anything
    else (annotations, a provider representation) is left as it is; otherwise the stand-in
    keeps those properties.
    """

    def __init__(
        self,
        tools: Sequence[ResourceTool],
        *,
        resource_key: ResourceKey | None = None,
        succeeded: ResourceSucceeded | None = None,
    ) -> None:
        """Index the specs by tool name.

        Raises:
            ValueError: If two specs share a tool name.
        """
        self.tools: tuple[ResourceTool, ...] = tuple(tools)
        self._by_name = {tool.name: tool for tool in self.tools}
        if len(self._by_name) != len(self.tools):
            raise ValueError("ResourceTool names must be unique.")
        self.resource_key = resource_key
        self.succeeded = succeeded
        self._results_shortened = 0
        self._arguments_shortened = 0
        self._chars_reclaimed = 0
        self._copies_visited = 0
        self._accepted: dict[str, str] = {}

    @property
    def resource_results_shortened(self) -> int:
        """Tool results this strategy replaced with a stand-in, over every pass."""
        return self._results_shortened

    @property
    def resource_arguments_shortened(self) -> int:
        """Call arguments this strategy replaced with a stand-in, over every pass."""
        return self._arguments_shortened

    @property
    def resource_chars_reclaimed(self) -> int:
        """Characters of result text and argument values those replacements removed."""
        return self._chars_reclaimed

    def settings(self) -> dict[str, Any]:
        """The specs as plain values, for fingerprinting a configuration."""
        return {"tools": [asdict(tool) for tool in self.tools]}

    async def __call__(self, messages: list[Message]) -> bool:
        """Replace what later calls superseded, in place, on a worker thread.

        Returns:
            True if any result or argument was replaced.
        """
        return await off_loop(self.apply, messages)

    @property
    def accepted_edits(self) -> dict[str, str]:
        """Every replacement made, by its source-bound key, with the call that superseded it."""
        return dict(self._accepted)

    def restore_accepted_edits(self, edits: Mapping[str, str]) -> None:
        """Put back replacements taken from :attr:`accepted_edits`."""
        self._accepted = dict(edits)

    def apply(
        self,
        messages: list[Message],
        *,
        across_reasoning: bool = False,
        before_edit: Callable[[Message], None] | None = None,
    ) -> bool:
        """Replace what later calls superseded, in place, and report whether anything changed.

        Accepted edits are put back first, wherever their source still stands, whatever the
        current plan now says: each is a decision already sent, keyed to one occurrence (the
        message's durable id and the content's position) and to the digest of what it
        replaced, and a key two occurrences share is neither replayed nor recorded. Then new
        edits are made, never at or before the last retained reasoning block, whose signature
        is bound to the prefix it was produced on. ``across_reasoning`` lifts that boundary for
        the pass, for a caller about to shed that prefix anyway; such an edit must still be
        recordable, so later passes put it back. ``before_edit`` is called with a message just
        before one of its items is rewritten, for a caller that tells this strategy's edits
        from anyone else's.
        """
        barrier = -1 if across_reasoning else _last_reasoning_index(messages)
        positions = {id(message): index for index, message in enumerate(messages)}
        occurrences = self._occurrences(messages)
        counts = Counter(key for _, key in occurrences)
        changed = False
        # An accepted edit is a decision already sent, so it is put back wherever its source
        # still stands, whatever the current plan says about the call that superseded it.
        for owner, key in occurrences:
            recorded = self._accepted.get(key)
            if recorded is not None and counts[key] == 1 and not _host_preserved(owner.message):
                changed = self._replace(owner, recorded, before_edit) or changed
        # An accepted edit is final: editing its stand-in again would record a second step that
        # replay over the originals, blocked by later reasoning, could not take.
        edited = {_occurrence_of(key) for key in self._accepted}
        for owner, superseded_by in self._plan(messages):
            if positions[id(owner.message)] <= barrier:
                continue
            key = _edit_key(owner)
            if key is not None and _occurrence_of(key) in edited:
                continue
            # Unrecorded, a later pass over stored originals would undo it under reasoning
            # produced on the shortened prefix.
            if (key is None or counts[key] != 1) and _reasoning_prefix_guard_on():
                continue
            if not self._replace(owner, superseded_by, before_edit):
                continue
            changed = True
            if key is not None and counts[key] == 1:
                self._accepted[key] = superseded_by
        return changed

    def _replace(
        self, owner: _Owner, superseded_by: str, before_edit: Callable[[Message], None] | None
    ) -> bool:
        if owner.is_result:
            return self._replace_result(owner, superseded_by, before_edit)
        return self._replace_arguments(owner, superseded_by, before_edit)

    def _occurrences(self, messages: list[Message]) -> list[tuple[_Owner, str]]:
        """Every included result and tracked call's content arguments, with its edit key."""
        found: list[tuple[_Owner, str]] = []
        included = [message for message in messages if not _is_excluded(message)]
        # A result is keyed with the one call it answers; without exactly one it has no key.
        calls_of: dict[int, Content] = {}
        for (result_index, result_slot), calls in function_result_candidates(included).items():
            if len(calls) == 1:
                call_index, call_slot = calls[0]
                result = included[result_index].contents[result_slot]
                calls_of[id(result)] = included[call_index].contents[call_slot]
        for message in included:
            for content in message.contents:
                if content.type == "function_result":
                    call = calls_of.get(id(content))
                    # A tool without a spec is never rewritten, so its result is not hashed.
                    if call is None or (call.name or "") not in self._by_name:
                        continue
                    owner = _Owner(message, content, is_result=True, call=call)
                elif content.type == "function_call" and (
                    spec := self._by_name.get(content.name or "")
                ):
                    if not spec.content_args:
                        continue
                    owner = _Owner(
                        message,
                        content,
                        is_result=False,
                        content_args=spec.content_args,
                        call=content,
                    )
                else:
                    continue
                if (key := _edit_key(owner)) is not None:
                    found.append((owner, key))
        return found

    def session_state(self) -> dict[str, Any]:
        """The accepted edits as JSON-safe state, for a host that rebuilds the strategy."""
        return {_ACCEPTED_EDITS_KEY: [[key, by] for key, by in sorted(self._accepted.items())]}

    def restore_session_state(self, data: Mapping[str, Any]) -> None:
        """Put back state taken by :meth:`session_state`."""
        edits = cast(list[list[str]], data.get(_ACCEPTED_EDITS_KEY, []))
        self._accepted = {str(key): str(by) for key, by in edits}

    def _key(self, tool: str, argument: str, value: Any) -> str | None:
        if self.resource_key is not None:
            return self.resource_key(tool, argument, value)
        return value if isinstance(value, str) and value else None

    def _keys(self, tool: str, arguments: Mapping[str, Any], names: tuple[str, ...]) -> list[str]:
        keys: list[str] = []
        for name in names:
            if name in arguments and (key := self._key(tool, name, arguments[name])) is not None:
                if key not in keys:
                    keys.append(key)
        return keys

    def _untracked(self, tool: str, arguments: Mapping[str, Any], names: tuple[str, ...]) -> bool:
        """Whether a resource argument names nothing tracked, or is left to the tool's default.

        A left-out argument may still name a resource the tool resolves by default, which the
        payload then carries untracked.
        """
        return any(
            name not in arguments or self._key(tool, name, arguments[name]) is None
            for name in names
        )

    def _plan(self, messages: list[Message]) -> list[tuple[_Owner, str]]:
        """Return each piece to replace with the call that superseded it, in message order."""
        included = [message for message in messages if not _is_excluded(message)]
        # Copies not yet superseded, per resource: a supersession visits only these, so each
        # copy is retired once rather than rescanned by every later change.
        pending_results: dict[str, list[_Copy]] = {}
        pending_arguments: dict[str, list[_Copy]] = {}
        # The newest whole copy per resource, the one the protection below may keep.
        newest_whole: dict[str, _Copy] = {}
        owners: list[_Owner] = []
        self._copies_visited = 0
        # The latest call position of a successful whole change per resource.
        whole_changes: dict[str, tuple[int, int]] = {}
        # Every whole copy that may be current, per resource, for the protection below.
        whole_copies: dict[str, list[_Copy]] = {}
        candidates = function_result_candidates(included)
        for (result_index, result_slot), calls in candidates.items():
            if len(calls) != 1:
                continue
            call_index, call_slot = calls[0]
            issued, answered = (call_index, call_slot), (result_index, result_slot)
            call = included[call_index].contents[call_slot]
            result = included[result_index].contents[result_slot]
            spec = self._by_name.get(call.name or "")
            if spec is None or call.hosted or call.informational_only or not call.call_id:
                continue
            parsed = _arguments(call)
            if parsed is None:
                continue
            arguments = parsed[0]
            read_keys = self._keys(spec.name, arguments, spec.reads)
            change_keys = self._keys(spec.name, arguments, spec.changes)
            text = _result_text(result)
            # Only a read's result is ever replaced, so only a read may stand on its stand-in;
            # a changing call always has to pass the hook.
            succeeded = self.succeeded is not None and (
                (not spec.changes and _is_stand_in(included[result_index], result, text))
                or self.succeeded(
                    spec.name,
                    {k: v for k, v in arguments.items() if k not in spec.content_args},
                    text,
                )
            )
            if not succeeded:
                read_keys = []
            if succeeded:
                for key in change_keys:
                    self._retire(pending_results, key, call.call_id, issued)
                    # A partial change leaves an earlier edit's content current.
                    if spec.whole:
                        self._retire(pending_arguments, key, call.call_id, issued)
                        whole_changes[key] = max(whole_changes.get(key, issued), issued)
            if spec.whole and read_keys:
                for key in read_keys:
                    self._retire(pending_arguments, key, call.call_id, issued)
            # A payload that also holds an untracked resource may be its only current copy.
            untracked = self._untracked(spec.name, arguments, (*spec.reads, *spec.changes))
            if read_keys and not change_keys and not untracked:
                owner = _Owner(included[result_index], result, is_result=True, call=call)
                owners.append(owner)
                for key in read_keys:
                    copy = _Copy(len(owners) - 1, issued, answered, spec.whole, current=True)
                    owner.copies.append(copy)
                    pending_results.setdefault(key, []).append(copy)
                    if copy.whole:
                        newest_whole[key] = copy
                        whole_copies.setdefault(key, []).append(copy)
            if spec.content_args and change_keys and not untracked:
                owner = _Owner(
                    included[call_index],
                    call,
                    is_result=False,
                    content_args=spec.content_args,
                    call=call,
                )
                owners.append(owner)
                for key in change_keys:
                    copy = _Copy(len(owners) - 1, issued, answered, spec.whole, current=succeeded)
                    owner.copies.append(copy)
                    pending_arguments.setdefault(key, []).append(copy)
                    if copy.whole and copy.current:
                        newest_whole[key] = copy
                        whole_copies.setdefault(key, []).append(copy)
        for key, newest in newest_whole.items():
            # Kept unless a whole change was issued after it had answered.
            later = whole_changes.get(key)
            if later is not None and later > newest.result:
                continue
            # With their order unknown, every whole copy overlapping it may be the current one.
            for copy in whole_copies[key]:
                if copy is newest or _overlap(copy, newest):
                    copy.superseded_by = None
        planned: list[tuple[_Owner, str]] = []
        for owner in owners:
            ids = [copy.superseded_by for copy in owner.copies]
            # The host's mark, not a pass's release of it: an edit here is final and replayed.
            if ids and all(ids) and not _host_preserved(owner.message):
                planned.append((owner, cast(str, ids[-1])))
        return planned

    def _retire(
        self, pending: dict[str, list[_Copy]], key: str, call_id: str, issued: tuple[int, int]
    ) -> None:
        """Supersede the pending copies of ``key`` that had answered before ``call_id`` was issued.

        A copy whose exchange overlaps this one, each call issued before the other's result,
        stays pending: which took effect first is unknown, so it may still be current.
        """
        waiting = pending.get(key)
        if not waiting:
            return
        kept = [copy for copy in waiting if copy.result > issued]
        self._copies_visited += len(waiting) - len(kept)
        for copy in waiting:
            if copy.result < issued:
                copy.superseded_by = call_id
        if kept:
            pending[key] = kept
        else:
            del pending[key]

    def _replace_result(
        self, owner: _Owner, superseded_by: str, before_edit: Callable[[Message], None] | None
    ) -> bool:
        content = owner.content
        if not _rewritable_result(content):
            return False
        text = SUPERSEDED_RESULT_TEMPLATE.format(call_id=superseded_by)
        items = content.items or []
        current = _result_text(content)
        synced = content.result == text and (not items or [i.text for i in items] == [text])
        if synced or len(text) >= len(current):
            return False
        properties = dict(items[0].additional_properties or {}) if items else {}
        if before_edit is not None:
            before_edit(owner.message)
        content.result = text
        if content.items is not None:
            content.items = [Content.from_text(text, additional_properties=properties or None)]
        marked = cast(
            list[str], owner.message.additional_properties.get(SUPERSEDED_RESULTS_KEY, [])
        )
        occurrence = _marked_occurrence(owner.message, content)
        if occurrence is not None:
            owner.message.additional_properties[SUPERSEDED_RESULTS_KEY] = sorted(
                {*marked, occurrence}
            )
        self._results_shortened += 1
        self._chars_reclaimed += len(current) - len(text)
        _drop_token_count(owner.message)
        return True

    def _replace_arguments(
        self, owner: _Owner, superseded_by: str, before_edit: Callable[[Message], None] | None
    ) -> bool:
        parsed = _arguments(owner.content)
        if parsed is None:
            return False
        arguments, as_string = parsed
        text = SUPERSEDED_ARGUMENT_TEMPLATE.format(call_id=superseded_by)
        replaced = 0
        reclaimed = 0
        for name in owner.content_args:
            if name not in arguments:
                continue
            current = _value_text(arguments[name])
            if arguments[name] == text or len(text) >= len(current):
                continue
            arguments[name] = text
            replaced += 1
            reclaimed += len(current) - len(text)
        if not replaced:
            return False
        candidate: Any = arguments
        if as_string:
            # Re-serializing can lengthen what the call sent, so the whole string must shrink.
            original = cast(str, owner.content.arguments)
            candidate = json.dumps(arguments, ensure_ascii=False, separators=_COMPACT)
            if len(candidate) >= len(original):
                return False
            reclaimed = len(original) - len(candidate)
        if before_edit is not None:
            before_edit(owner.message)
        owner.content.arguments = candidate
        self._arguments_shortened += replaced
        self._chars_reclaimed += reclaimed
        _drop_token_count(owner.message)
        return True
