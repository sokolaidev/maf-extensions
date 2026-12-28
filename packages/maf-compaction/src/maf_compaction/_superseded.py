"""Shorten tool results and call arguments that a later call made out of date.

A read of a resource is stale once a later call changes that resource, and the body a write
call sent goes on being re-sent as input on every later request. Only the host knows which
tools read or change which resource, so it declares them as :class:`ResourceTool` specs, and
:class:`SupersededResourceCompactionStrategy` applies these rules over the included messages
in order (#3031):

- a call counts for the resources its result hook reports, or by its argument spec when the
  host confirms it succeeded;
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

A superseded result is replaced with a short stand-in naming the superseding call. Call
arguments stay intact unless the host permits omitting superseded content fields on replay.
For tools opting into repeated results, earlier identical bodies point to the newest full
copy and editable notices follow it when the included results change.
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
from bisect import bisect_right
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from itertools import accumulate
from typing import Any, Final, cast

from agent_framework import Content, FileAccessProvider, Message
from agent_framework._compaction import EXCLUDED_KEY

from ._carryover import (
    REPLACED_SOURCES_KEY,
    SUPERSEDED_ARGUMENTS_KEY,
    SUPERSEDED_RESULTS_KEY,
    _drop_token_count,  # pyright: ignore[reportPrivateUsage]
)
from ._occurrences import function_result_candidates
from ._offload import off_loop
from ._preserve import _marked as _host_preserved  # pyright: ignore[reportPrivateUsage]
from ._record_replay import source_content_digest
from ._repeated_results import (
    REPEAT_KEY,
    RepeatCandidate,
    RepeatHold,
    RepeatNotice,
    is_repeat_key,
    is_repeated_notice,
    protected_repeat_targets,
    repeated_edits,
)
from ._shed import durable_message_id
from ._tool_result import can_replace_with_stand_in
from ._toolsummary import (  # pyright: ignore[reportPrivateUsage]
    _last_reasoning_index,  # pyright: ignore[reportPrivateUsage]
    _reasoning_prefix_guard_on,  # pyright: ignore[reportPrivateUsage]
)
from ._view_digest import is_per_call, item_digest, json_digest, occurrence_slot

__all__ = [
    "MAF_FILE_ACCESS_TOOLS",
    "SUPERSEDED_ARGUMENT_TEMPLATE",
    "SUPERSEDED_RESULTS_KEY",
    "SUPERSEDED_RESULT_TEMPLATE",
    "FileAccessArgument",
    "ResourceKey",
    "ResourceResultKeys",
    "ResourceSucceeded",
    "ResourceTool",
    "SupersededResourceCompactionStrategy",
    "is_superseded_stand_in",
    "maf_file_access_resources_read",
    "maf_file_access_succeeded",
]

#: What a superseded result reads as. Kept short: it is what the model sees in place of the
#: content, and the call id is enough to find the newer copy.
SUPERSEDED_RESULT_TEMPLATE: Final[str] = (
    "[Out of date: superseded by call {call_id}. Read the resource again for its content.]"
)
#: The placeholder in argument edits recorded by older versions.
SUPERSEDED_ARGUMENT_TEMPLATE: Final[str] = "[Superseded by call {call_id}.]"

_STAND_IN_PATTERNS = tuple(
    re.compile(re.escape(template).replace(re.escape("{call_id}"), r"[^\s\[\]]+"))
    for template in (SUPERSEDED_ARGUMENT_TEMPLATE, SUPERSEDED_RESULT_TEMPLATE)
)


def is_superseded_stand_in(value: object) -> bool:
    """Match an entire compaction notice with a single unbracketed call-id token.

    Hosts can reject this value before executing a write. Text alone cannot establish
    whether the strategy edited a message.
    """
    return isinstance(value, str) and (
        is_repeated_notice(value) or any(pattern.fullmatch(value) for pattern in _STAND_IN_PATTERNS)
    )


#: ``resource_key(tool, argument, value)``: the resource identity a value names, or None.
type ResourceKey = Callable[[str, str, Any], str | None]
#: ``succeeded(tool, arguments, result_text)``: whether a change call took effect.
type ResourceSucceeded = Callable[[str, Mapping[str, Any], str], bool]
type ResourceResultKeys = Callable[[str, Mapping[str, Any], str], Collection[str] | None]


@dataclass(frozen=True, slots=True)
class ResourceTool:
    """How one tool reads or changes resources, by argument name.

    Attributes:
        name: The tool's function name as it appears on its calls.
        reads: Arguments naming a resource whose content the call's result carries.
        changes: Arguments naming a resource the call changes.
        content_args: Arguments carrying the content written, excluded from result hooks.
        whole: Whether the call reads or writes the whole resource or a slice of it.
        omit_content_args: Allow replay without these fields once their content is superseded.
            Enable only if the provider accepts the remaining historical arguments.
        repeated_results: Allow identical plain-text results of this read-only tool to share a copy.
        repeated_result_min_chars: Minimum size in characters for a full result to qualify.
    """

    name: str
    reads: tuple[str, ...] = ()
    changes: tuple[str, ...] = ()
    content_args: tuple[str, ...] = ()
    whole: bool = True
    omit_content_args: bool = False
    repeated_results: bool = False
    repeated_result_min_chars: int = 2_000

    def __post_init__(self) -> None:
        """Normalise sequences to tuples and refuse a spec that could never act."""
        for attribute in ("reads", "changes", "content_args"):
            names = cast(Sequence[str], getattr(self, attribute))
            object.__setattr__(self, attribute, tuple(str(name) for name in names))
        if not self.name:
            raise ValueError("ResourceTool.name must be non-empty.")
        if not self.reads and not self.changes and not self.repeated_results:
            raise ValueError(f"ResourceTool {self.name!r} must read or change a resource.")
        if self.repeated_results and self.changes:
            raise ValueError("Repeated results require a read-only tool.")
        if self.repeated_result_min_chars < 1:
            raise ValueError("repeated_result_min_chars must be positive.")
        if self.content_args and not self.changes:
            raise ValueError(f"ResourceTool {self.name!r} has content_args but changes nothing.")
        if self.omit_content_args and set(self.content_args).intersection(
            (*self.reads, *self.changes)
        ):
            raise ValueError("A resource identity cannot be omitted from replay.")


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


def maf_file_access_resources_read(
    tool: str, arguments: Mapping[str, Any], result_text: str
) -> tuple[str, ...] | None:
    """Return all file identities in a provider grep or listing, or None for incomplete coverage."""
    if tool not in (FileAccessProvider.GREP_TOOL_NAME, FileAccessProvider.LS_TOOL_NAME):
        return None
    try:
        entries = json.loads(result_text)
    except ValueError:
        return None
    if not isinstance(entries, list):
        return None
    directory = arguments.get("directory")
    if directory is not None and not isinstance(directory, str):
        return None
    prefix = "/".join(filter(None, (directory or "").strip().replace("\\", "/").split("/")))
    names: dict[str, None] = {}
    for entry in cast(list[Any], entries):
        if not isinstance(entry, dict):
            return None
        fields = cast(dict[str, Any], entry)
        name = fields.get("file_name")
        if tool == FileAccessProvider.LS_TOOL_NAME and fields.get("type", "file") != "file":
            return None
        if tool == FileAccessProvider.LS_TOOL_NAME and name is None:
            if fields.get("type") != "file":
                return None
            name = fields.get("name")
            if not isinstance(name, str) or not name:
                return None
            name = f"{prefix}/{name}" if prefix else name
        if not isinstance(name, str) or not name:
            return None
        names[name] = None
    return tuple(names)


def _reported_keys(
    hook: ResourceResultKeys | None, tool: str, arguments: Mapping[str, Any], text: str
) -> tuple[str, ...] | None:
    if hook is None:
        return None
    try:
        keys = hook(tool, arguments, text)
        if not isinstance(keys, Collection) or isinstance(keys, (str, bytes, bytearray, Mapping)):
            return None
        valid: set[str] = set()
        for key in cast(Collection[object], keys):
            if not isinstance(key, str):
                return None
            valid.add(key)
        return tuple(sorted(valid))
    except Exception:
        # A host parser can decline a result by raising as well as by returning None.
        return None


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


@dataclass(frozen=True, slots=True)
class _Access:
    """One side of a call's resource access and whether its entire payload is accounted for."""

    keys: tuple[str, ...]
    whole: bool
    succeeded: bool
    complete: bool
    reported: bool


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
    changed_by_hook: bool = False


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
    read_by_hook: bool = False


#: A read result and the message that holds it.
type _Read = tuple[Message, Content]

_STAND_IN_PREFIX, _STAND_IN_SUFFIX = SUPERSEDED_RESULT_TEMPLATE.split("{call_id}")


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
    slot = occurrence_slot(message.contents, result)
    return None if slot is None else f"{slot}:{result.call_id}"


def has_resource_edit(message: Message) -> bool:
    """Whether the handed contents still carry a resource replacement."""
    return any(resource_replaced(message, part) for part in message.contents)


def resource_replaced(message: Message, content: Content) -> bool:
    """Whether ``content`` still holds this stage's replacement: a stand-in or a repeat notice
    for a result, superseded content arguments left out of a call.

    Recognised by the provenance the replacement recorded on ``message``, as
    :func:`_is_stand_in` does, so a genuine result that reads like a notice is not taken for one.
    A result counts only while its items hold that notice too, as one text item, as the stage
    leaves them.
    """
    if content.type == "function_result":
        marks = message.additional_properties.get(SUPERSEDED_RESULTS_KEY)
        items = content.items or []
        return (
            isinstance(marks, list)
            and _marked_occurrence(message, content) in marks
            and is_superseded_stand_in(content.result)
            and (not items or [(i.type, i.text) for i in items] == [("text", content.result)])
        )
    if content.type == "function_call":
        marks = message.additional_properties.get(SUPERSEDED_ARGUMENTS_KEY)
        occurrence = _marked_occurrence(message, content)
        if not isinstance(marks, dict) or occurrence is None:
            return False
        digests = cast(dict[str, str], marks)
        return occurrence in digests and digests[occurrence] == item_digest(content)
    return False


def replaced_sources(message: Message, content: Content) -> tuple[str, ...]:
    """What ``content`` held through this stage's replacements, by :func:`source_content_digest`.

    The content before the first of them, then each replacement in turn, the last being what
    the stage left in place. Empty where the stage recorded nothing, as on a message a host
    stored without the record.
    """
    chains = message.additional_properties.get(REPLACED_SOURCES_KEY)
    occurrence = _marked_occurrence(message, content)
    if not isinstance(chains, dict) or occurrence is None:
        return ()
    chain = cast(dict[str, object], chains).get(occurrence)
    if not isinstance(chain, list):
        return ()
    digests = cast(list[object], chain)
    if not all(isinstance(digest, str) for digest in digests):
        return ()
    return tuple(cast(list[str], digests))


def _record_replacement(message: Message, content: Content, before: str) -> None:
    """Extend ``content``'s :func:`replaced_sources` from ``before`` to what it holds now.

    A replacement of the stage's own last replacement, as a notice pointed at another call,
    continues the chain. Anything else held before it, a host's edit, starts a new one.
    """
    occurrence = _marked_occurrence(message, content)
    if occurrence is None:
        return
    chains = message.additional_properties.get(REPLACED_SOURCES_KEY)
    known = cast(dict[str, list[str]], chains) if isinstance(chains, dict) else {}
    chain = list(replaced_sources(message, content))
    if not chain or chain[-1] != before:
        chain = [before]
    after = source_content_digest(content)
    if after != chain[-1]:
        chain.append(after)
    message.additional_properties[REPLACED_SOURCES_KEY] = {**known, occurrence: chain}


def _edit_key(owner: _Owner, accepted: Mapping[str, str] | None = None) -> str | None:
    """What binds a replacement to one occurrence and its source.

    The owning message's durable id and the content's position in it name the occurrence,
    since providers reuse call ids; the half, the call id and a digest of the call's tool, its
    full original arguments and, for a result, its text name the source. None when the message
    has no durable id or a result no single call, so nothing unidentifiable is replayed.
    """
    message_id = owner.message.message_id
    if not durable_message_id(message_id):
        return None
    slot = occurrence_slot(owner.message.contents, owner.content)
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
    source_fields = [message_id, slot, owner.content.call_id, digest]
    if not owner.is_result and accepted:
        legacy = json.dumps([_EditHalf.ARGUMENTS, *source_fields])
        if legacy in accepted:
            return legacy
    half = _EditHalf.RESULT if owner.is_result else _EditHalf.OMITTED_ARGUMENTS
    return json.dumps([half, *source_fields])


def _occurrence_of(key: str) -> str:
    """An edit key without its source digest: the one occurrence it names."""
    occurrence = json.loads(key)[:-1]
    if occurrence and occurrence[0] == _EditHalf.OMITTED_ARGUMENTS:
        occurrence[0] = _EditHalf.ARGUMENTS
    if occurrence and occurrence[0] == REPEAT_KEY:
        occurrence[0] = _EditHalf.RESULT
    return json.dumps(occurrence)


class _EditHalf(StrEnum):
    RESULT = "result"
    ARGUMENTS = "arguments"
    OMITTED_ARGUMENTS = "omitted_arguments"


def _overlap(first: _Copy, second: _Copy) -> bool:
    """Whether two exchanges ran at once: each call issued before the other's result."""
    return first.call < second.result and second.call < first.result


def _slot(owner: _Owner) -> int:
    return next(i for i, content in enumerate(owner.message.contents) if content is owner.content)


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


_COMPACT: Final[tuple[str, str]] = (",", ":")


def _content_chars(content: Content) -> int:
    """The text an item sends: a result, a call's arguments or plain text."""
    if content.type == "function_result":
        return len(_result_text(content))
    if content.type == "function_call":
        arguments = content.arguments
        return len(arguments) if isinstance(arguments, str) else _arguments_chars(arguments)
    return len(getattr(content, "text", None) or "")


def _arguments_chars(arguments: Mapping[str, Any] | None) -> int:
    """A size for any mapping a call may carry: a measurement never fails a pass."""
    plain = dict(arguments or {})
    try:
        return len(json.dumps(plain, ensure_ascii=False, separators=_COMPACT, default=str))
    except (TypeError, ValueError, RecursionError):
        return len(str(plain))


def _chars_after(messages: Sequence[Message]) -> list[int]:
    """For each position, the characters the included messages after it send."""
    after = [0] * len(messages)
    total = 0
    for index in range(len(messages) - 1, -1, -1):
        after[index] = total
        if not _is_excluded(messages[index]):
            total += sum(_content_chars(content) for content in messages[index].contents)
    return after


def _chars_behind(owner: _Owner) -> int:
    """The characters the owner's message sends after the owner's own item."""
    contents = owner.message.contents
    index = next(i for i, content in enumerate(contents) if content is owner.content)
    return sum(_content_chars(content) for content in contents[index + 1 :])


def _paying_reach(costs: Sequence[tuple[int, int]], ratio: float) -> int:
    """The most characters an edit made may leave after it, -1 when none pays.

    ``costs`` pairs each planned edit's following characters with the characters it reclaims,
    in any order. Everything after the earliest edit made is read again whichever later
    edits are made too, so the edits are taken from the least following to the most, each
    judged with what it and the ones behind it reclaim together. What those behind it
    reclaim is no longer sent, so it comes off what the edit leaves to be read again.
    """
    return _paying_rank([(following, following, saving) for following, saving in costs], ratio)


def _paying_rank(costs: Sequence[tuple[int, int, int]], ratio: float) -> int:
    """The latest start an edit made may have, by rank, -1 when none pays.

    Each edit is ``(rank, following, saving)``: ``rank`` orders the edits by where they start,
    a larger rank further back, and ``following`` is what the edit leaves from its start on. An
    edit that changes several items is ranked by its first, so the edits that start after it
    are the ones behind it, whichever of its own items come later.
    """
    reach = -1
    behind = 0
    for rank, following, saving in sorted(costs):
        if (behind + saving) * ratio >= following - behind:
            reach = rank
        behind += saving
    return reach


_ACCEPTED_EDITS_KEY: Final[str] = "accepted_edits"


def _value_text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


class SupersededResourceCompactionStrategy:
    """Replace tool results and content arguments a later call made out of date.

    Args:
        tools: Argument-based resource specs. A result hook can also identify resources for
            a tool without a spec. Such changes count as partial.

    Keyword Args:
        resource_key: ``resource_key(tool, argument, value)`` normalises an argument value into
            a resource identity; None means the value is not tracked. The default takes a
            string value as it is and tracks nothing else.
        succeeded: ``succeeded(tool, arguments, result_text)`` says whether a call took
            effect: a change that changed its resource, or a read that returned its content.
            ``arguments`` are the call's arguments without its ``content_args``, so the answer
            cannot move once those are replaced.
        resources_read: Identities carried by a result, always as slices.
        resources_changed: Identities actually changed, overriding the per-call verdict.
            Both result hooks receive the same arguments as ``succeeded``. An empty collection
            is authoritative. None, an invalid collection or an exception uses the spec.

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
        resources_read: ResourceResultKeys | None = None,
        resources_changed: ResourceResultKeys | None = None,
        max_reread_ratio: float | None = None,
    ) -> None:
        """Index the specs by tool name.

        Args:
            tools: The host's resource tools.
            resource_key: Normalises an argument value into a resource identity.
            succeeded: Says whether a call took effect.
            resources_read: Reports the resource slices a result carries.
            resources_changed: Reports the resources a call actually changed.
            max_reread_ratio: The most characters a new edit may leave after it, per character
                the new edits from there on reclaim. An edit changes the prompt where it
                stands, so a provider's prompt cache reads nothing after it on the next
                request; an edit over the limit is held until later edits make up the
                difference or the caller lifts the limit. ``None``, the default, never holds.

        Raises:
            ValueError: If two specs share a tool name, or the limit is not a number of at
                least zero.
        """
        # A NaN compares false, so it is refused with the negatives.
        if max_reread_ratio is not None and (
            isinstance(max_reread_ratio, bool) or not max_reread_ratio >= 0
        ):
            raise ValueError("max_reread_ratio must be a number of at least zero, or None.")
        self.max_reread_ratio = max_reread_ratio
        self.tools: tuple[ResourceTool, ...] = tuple(tools)
        self._by_name = {tool.name: tool for tool in self.tools}
        if len(self._by_name) != len(self.tools):
            raise ValueError("ResourceTool names must be unique.")
        self.resource_key = resource_key
        self.succeeded = succeeded
        self.resources_read = resources_read
        self.resources_changed = resources_changed
        self._read_hook_results = 0
        self._change_hook_results = 0
        self._results_shortened = 0
        self._arguments_shortened = 0
        self._chars_reclaimed = 0
        self._edits_held = 0
        self._copies_visited = 0
        self._accepted: dict[str, str] = {}
        self._repeats_enabled = any(tool.repeated_results for tool in self.tools)

    @property
    def resource_results_shortened(self) -> int:
        """Tool results this strategy replaced with a stand-in, over every pass."""
        return self._results_shortened

    @property
    def resource_read_hook_results_shortened(self) -> int:
        """New result edits whose read identities came from the host's result hook."""
        return self._read_hook_results

    @property
    def resource_change_hook_results_shortened(self) -> int:
        """New result edits with at least one resource retired by the change hook."""
        return self._change_hook_results

    @property
    def resource_arguments_shortened(self) -> int:
        """Content fields shortened across all passes, including replayed edits."""
        return self._arguments_shortened

    @property
    def resource_chars_reclaimed(self) -> int:
        """Characters of result text and argument values those replacements removed."""
        return self._chars_reclaimed

    @property
    def resource_edits_held(self) -> int:
        """New edits and notices ``max_reread_ratio`` kept from being made, once per pass."""
        return self._edits_held

    def settings(self) -> dict[str, Any]:
        """The specs as plain values, for fingerprinting a configuration."""
        specs = [asdict(tool) for tool in self.tools]
        for spec in specs:
            if not spec["repeated_results"]:
                # Preserve the configuration fingerprint of hosts using only resource identity.
                del spec["repeated_results"], spec["repeated_result_min_chars"]
        # Named only when given, so a configuration without it keeps its fingerprint.
        limit = {} if self.max_reread_ratio is None else {"max_reread_ratio": self.max_reread_ratio}
        return {"tools": specs, **limit}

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

    @property
    def has_accepted_edits(self) -> bool:
        return bool(self._accepted)

    def restore_accepted_edits(self, edits: Mapping[str, str]) -> None:
        """Put back replacements taken from :attr:`accepted_edits`."""
        self._accepted = dict(edits)

    def apply(
        self,
        messages: list[Message],
        *,
        across_reasoning: bool = False,
        before_edit: Callable[[Message], None] | None = None,
        hold_for_cache: bool = True,
        replay_only: bool = False,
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
        from anyone else's. With ``max_reread_ratio`` set, a new edit that would cost more
        cached prompt than the limit allows is held, and stays planned for a later pass: a
        resource edit, or a repeated-result notice weighed with the resource edits made, from
        the earliest notice it would move; ``hold_for_cache=False`` lifts that for the pass,
        for a caller whose prompt must shrink whatever the cache holds. ``replay_only`` puts
        the accepted edits back, notices included, and makes nothing new, for a caller that
        measures the prompt as last sent before it decides to lift the limit.
        """
        barrier = -1 if across_reasoning else _last_reasoning_index(messages)
        positions = {id(message): index for index, message in enumerate(messages)}
        repeat_sources: list[RepeatCandidate] | None = None
        if self.has_repeated_result_decisions and (
            barrier >= 0 or any(_host_preserved(message) for message in messages)
        ):
            repeat_sources = []
        occurrences = self._occurrences(messages, repeat_sources)
        pinned: set[int] = (
            protected_repeat_targets(
                repeat_sources,
                messages,
                self._accepted,
                barrier=barrier,
                is_stand_in=is_superseded_stand_in,
            )
            if repeat_sources
            else set()
        )
        counts = Counter(key for _, key in occurrences)
        changed = False
        # An accepted edit is a decision already sent, so it is put back wherever its source
        # still stands, whatever the current plan says about the call that superseded it.
        for owner, key in occurrences:
            if id(owner.content) in pinned:
                self._accepted.pop(key, None)
                continue
            recorded = self._accepted.get(key)
            if recorded is not None and counts[key] == 1 and not _host_preserved(owner.message):
                legacy = not owner.is_result and json.loads(key)[0] == _EditHalf.ARGUMENTS
                changed = (
                    self._replace(owner, recorded, before_edit, legacy_arguments=legacy) or changed
                )
        if replay_only:
            if self.has_repeated_result_decisions:
                changed = (
                    self.repair_repeated_results(
                        messages, across_reasoning=across_reasoning, before_edit=before_edit
                    )
                    or changed
                )
            return changed
        # An accepted edit is final: editing its stand-in again would record a second step that
        # replay over the originals, blocked by later reasoning, could not take.
        edited = {_occurrence_of(key) for key in self._accepted}
        repeats: list[RepeatCandidate] = []
        planned: list[tuple[int, _Owner, str, str | None]] = []
        for owner, superseded_by in self._plan(messages, repeats):
            position = positions[id(owner.message)]
            if position <= barrier or id(owner.content) in pinned:
                continue
            key = _edit_key(owner)
            if key is not None and _occurrence_of(key) in edited:
                continue
            # Unrecorded, a later pass over stored originals would undo it under reasoning
            # produced on the shortened prefix.
            if (key is None or counts[key] != 1) and _reasoning_prefix_guard_on():
                continue
            planned.append((position, owner, superseded_by, key))
        limited = hold_for_cache and self.max_reread_ratio is not None
        held, costs = self._held_for_cache(messages, planned) if limited else (frozenset[int](), [])
        # An edit that reclaims nothing would not be made without the limit either.
        self._edits_held += sum(1 for index in held if costs[index][1] > 0)
        made: list[tuple[tuple[int, int], int, int]] = []
        for index, (position, owner, superseded_by, key) in enumerate(planned):
            if index in held or not self._replace(owner, superseded_by, before_edit):
                continue
            changed = True
            if costs:
                made.append(((position, _slot(owner)), *costs[index]))
            if owner.is_result:
                self._read_hook_results += owner.read_by_hook
                self._change_hook_results += any(copy.changed_by_hook for copy in owner.copies)
            if key is not None and counts[key] == 1:
                self._accepted[key] = superseded_by
        if repeats:

            def hold(notices: list[RepeatNotice]) -> frozenset[int]:
                held = self._held_notices(messages, notices, made)
                self._edits_held += len(held)
                return held

            changed = (
                self._apply_repeats(
                    messages, repeats, barrier, before_edit, hold if limited else None
                )
                or changed
            )
        return changed

    def _held_for_cache(
        self, messages: list[Message], planned: list[tuple[int, _Owner, str, str | None]]
    ) -> tuple[frozenset[int], list[tuple[int, int]]]:
        """The planned edits ``max_reread_ratio`` holds this pass, by their place in ``planned``.

        Returned with each planned edit's cost: everything sent from its item on, what the edit
        leaves of the item (the stand-in, or the arguments kept, which a removed field moves),
        the rest of its own message, then the included messages after it, with the characters
        it reclaims.
        """
        ratio = self.max_reread_ratio
        if ratio is None or not planned:
            return frozenset(), []
        after = _chars_after(messages)
        savings = [self._reclaimable(owner, by) for _, owner, by, _ in planned]
        following = [
            _content_chars(owner.content) - saving + _chars_behind(owner) + after[position]
            for (position, owner, _, _), saving in zip(planned, savings, strict=True)
        ]
        costs = list(zip(following, savings, strict=True))
        reach = _paying_reach(costs, ratio)
        return frozenset(index for index, chars in enumerate(following) if chars > reach), costs

    def _held_notices(
        self,
        messages: list[Message],
        notices: list[RepeatNotice],
        made: list[tuple[tuple[int, int], int, int]],
    ) -> frozenset[int]:
        """The new repeated-result notices ``max_reread_ratio`` holds, by their place in the list.

        ``made`` is the resource edits this pass made, by place, with their costs measured
        before them. A notice is measured after them from the earliest item it changes, its copy
        or a notice it moves, with its own later items as it leaves them, and what they
        reclaimed behind that item is added back, so every cost is in one measure. It is ranked
        from that item with its items whole, so it sorts by where it starts. A notice whose moves
        grow the prompt more than its copy saves is always held: it adds to what every edit
        before it leaves, so it would only ride on their savings.
        """
        ratio = cast(float, self.max_reread_ratio)
        positions = {id(message): index for index, message in enumerate(messages)}
        after = _chars_after(messages)
        made_at = sorted((at, saving) for at, _, saving in made)
        places = [at for at, _ in made_at]
        # What the edits made from each one on reclaimed, so a notice finds its share by bisection.
        reclaimed = list(accumulate((saving for _, saving in reversed(made_at)), initial=0))[::-1]
        costs: list[tuple[int, int, int]] = []
        for notice in notices:
            items = [notice.copy, *notice.moved]
            first = min(items, key=lambda item: (positions[id(item.message)], item.slot))
            place = (positions[id(first.message)], first.slot)
            owner = _Owner(first.message, first.result, is_result=True)
            rest = _chars_behind(owner) + after[place[0]]
            rest += reclaimed[bisect_right(places, place)]
            # Ranked as its items stand, since a moved notice can grow, and measured as it
            # leaves them.
            rank = _content_chars(first.result) + rest
            following = len(notice.text) + rest
            following -= sum(
                len(_result_text(item.result)) - len(notice.text)
                for item in items
                if item is not first
            )
            costs.append((rank, following, notice.saving))
        resource = [(following, following, saving) for _, following, saving in made]
        paying = [cost for cost in costs if cost[2] >= 0]
        # Everything after the earliest edit made is read again anyway, and without a growing
        # notice what is made behind it only reclaims more.
        reach = max(
            _paying_rank(resource + paying, ratio),
            max((rank for rank, _, _ in resource), default=-1),
        )
        return frozenset(
            index for index, (rank, _, saving) in enumerate(costs) if saving < 0 or rank > reach
        )

    def _reclaimable(self, owner: _Owner, superseded_by: str) -> int:
        """The characters a new edit of this piece would remove, zero for one not made."""
        if owner.is_result:
            if not can_replace_with_stand_in(owner.content):
                return 0
            stand_in = SUPERSEDED_RESULT_TEMPLATE.format(call_id=superseded_by)
            return max(len(_result_text(owner.content)) - len(stand_in), 0)
        parsed = _arguments(owner.content)
        if parsed is None:
            return 0
        arguments, _ = parsed
        kept = {name: value for name, value in arguments.items() if name not in owner.content_args}
        if len(kept) == len(arguments):
            return 0
        # In the units what follows an edit is counted in. A string is measured whole, as the
        # edit itself measures it: re-serialized, it can grow.
        return max(_content_chars(owner.content) - _arguments_chars(kept), 0)

    def _apply_repeats(
        self,
        messages: list[Message],
        repeats: list[RepeatCandidate],
        barrier: int,
        before_edit: Callable[[Message], None] | None,
        hold: RepeatHold | None = None,
        *,
        repair_only: bool = False,
    ) -> bool:
        changed = False
        for candidate, text in repeated_edits(
            repeats,
            messages,
            self._accepted,
            barrier=barrier,
            is_stand_in=is_superseded_stand_in,
            repair_only=repair_only,
            hold=hold,
        ):
            owner = _Owner(candidate.message, candidate.result, is_result=True)
            self._write_result(owner, text, before_edit, current=candidate.result.result)
            changed = True
        return changed

    def repair_repeated_results(
        self,
        messages: list[Message],
        *,
        across_reasoning: bool,
        before_edit: Callable[[Message], None] | None = None,
    ) -> bool:
        """Refresh accepted notices after a later stage changed the included results."""
        repeats: list[RepeatCandidate] = []
        self._plan(messages, repeats, repair_only=True)
        barrier = -1 if across_reasoning else _last_reasoning_index(messages)
        return self._apply_repeats(messages, repeats, barrier, before_edit, repair_only=True)

    @property
    def has_repeated_result_decisions(self) -> bool:
        """Whether a later compaction phase may need to repair a repeated-result notice."""
        return self._repeats_enabled and any(is_repeat_key(key) for key in self._accepted)

    def _replace(
        self,
        owner: _Owner,
        superseded_by: str,
        before_edit: Callable[[Message], None] | None,
        *,
        legacy_arguments: bool = False,
    ) -> bool:
        if owner.is_result:
            return self._replace_result(owner, superseded_by, before_edit)
        legacy_text = (
            SUPERSEDED_ARGUMENT_TEMPLATE.format(call_id=superseded_by) if legacy_arguments else None
        )
        return self._replace_arguments(owner, legacy_text, before_edit)

    def _occurrences(
        self, messages: list[Message], repeat_sources: list[RepeatCandidate] | None = None
    ) -> list[tuple[_Owner, str]]:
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
            unmarked = (c for c in message.contents if not is_per_call(c))
            for slot, content in enumerate(unmarked):
                if content.type == "function_result":
                    call = calls_of.get(id(content))
                    if call is None:
                        continue
                    spec = self._by_name.get(call.name or "")
                    if self.resources_read is None and (
                        spec is None or (spec.repeated_results and not spec.reads)
                    ):
                        continue
                    if (
                        repeat_sources is not None
                        and spec is not None
                        and spec.repeated_results
                        and not call.hosted
                        and not call.informational_only
                        and call.call_id
                        and (parsed := _arguments(call)) is not None
                    ):
                        repeat_sources.append(
                            RepeatCandidate(
                                message,
                                content,
                                slot,
                                spec.name,
                                parsed[0],
                                spec.repeated_result_min_chars,
                            )
                        )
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
                if (key := _edit_key(owner, self._accepted)) is not None:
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

    def _argument_keys(
        self, tool: str, arguments: Mapping[str, Any], names: tuple[str, ...]
    ) -> tuple[tuple[str, ...], bool]:
        keys: dict[str, None] = {}
        complete = True
        for name in names:
            if name in arguments and (key := self._key(tool, name, arguments[name])) is not None:
                keys[key] = None
            else:
                # An omitted argument may still name a resource by default.
                complete = False
        return tuple(keys), complete

    def _access(
        self,
        name: str,
        spec: ResourceTool | None,
        arguments: Mapping[str, Any],
        text: str,
        stand_in: bool,
    ) -> tuple[_Access, _Access]:
        """Resolve reads and changes independently, retaining full coverage for payload edits."""
        reads = spec.reads if spec else ()
        changes = spec.changes if spec else ()
        whole = spec is not None and spec.whole
        hook_args = {k: v for k, v in arguments.items() if not spec or k not in spec.content_args}
        reported_read = (
            None if stand_in else _reported_keys(self.resources_read, name, hook_args, text)
        )
        reported_change = (
            None if stand_in else _reported_keys(self.resources_changed, name, hook_args, text)
        )
        needs_verdict = (reported_read is None and reads) or (reported_change is None and changes)
        succeeded = bool(
            needs_verdict
            and self.succeeded is not None
            and ((stand_in and not changes) or self.succeeded(name, hook_args, text))
        )

        if reported_read is None:
            keys, complete = self._argument_keys(name, arguments, reads)
            read = _Access(keys if succeeded else (), whole, succeeded, complete, reported=False)
        else:
            read = _Access(reported_read, False, True, True, reported=True)

        if reported_change is None:
            keys, complete = self._argument_keys(name, arguments, changes)
            change = _Access(keys, whole, succeeded, complete, reported=False)
        else:
            # Even a successful batch may have carried write content for a skipped resource.
            complete = True
            if spec and spec.content_args:
                keys, complete = self._argument_keys(name, arguments, changes)
                complete = complete and set(keys).issubset(reported_change)
            change = _Access(reported_change, whole, True, complete, reported=True)
        return read, change

    def superseded_reads(self, messages: list[Message]) -> tuple[list[_Read], list[_Read]]:
        """Return every read in ``messages``, and those a later call made out of date.

        Excluded messages count, both as reads and as the calls that supersede them. A result
        this stage already replaced is left out: nothing after it could copy its content.
        Nothing is edited.
        """
        owners: list[_Owner] = []
        planned = self._plan(messages, [], excluded_too=True, owners=owners)
        stale = {id(owner) for owner, _ in planned}
        reads = [
            owner
            for owner in owners
            if owner.is_result
            and not _is_stand_in(owner.message, owner.content, _result_text(owner.content))
        ]
        return (
            [(owner.message, owner.content) for owner in reads],
            [(owner.message, owner.content) for owner in reads if id(owner) in stale],
        )

    def _plan(
        self,
        messages: list[Message],
        repeats: list[RepeatCandidate],
        *,
        repair_only: bool = False,
        excluded_too: bool = False,
        owners: list[_Owner] | None = None,
    ) -> list[tuple[_Owner, str]]:
        """Return each piece to replace with the call that superseded it, in message order.

        ``owners`` receives every piece considered. ``excluded_too`` judges excluded messages
        as well, for a measurement: an edit is planned on included messages alone.
        """
        included = [message for message in messages if excluded_too or not _is_excluded(message)]
        # Copies not yet superseded, per resource: a supersession visits only these, so each
        # copy is retired once rather than rescanned by every later change.
        pending_results: dict[str, list[_Copy]] = {}
        pending_arguments: dict[str, list[_Copy]] = {}
        # The newest whole copy per resource, the one the protection below may keep.
        newest_whole: dict[str, _Copy] = {}
        owners = [] if owners is None else owners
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
            name = call.name or ""
            spec = self._by_name.get(name)
            if repair_only and not (spec and spec.repeated_results):
                continue
            if call.hosted or call.informational_only or not call.call_id:
                continue
            if spec is None and self.resources_read is None and self.resources_changed is None:
                continue
            parsed = _arguments(call)
            if parsed is None:
                continue
            arguments = parsed[0]
            text = _result_text(result)
            stand_in = _is_stand_in(included[result_index], result, text)
            if stand_in and self.resources_read is not None:
                # A stand-in for a reported slice cannot establish a whole read.
                continue
            repeat_notice = bool(spec and spec.repeated_results and is_repeated_notice(text))
            read, change = self._access(name, spec, arguments, text, stand_in or repeat_notice)
            if (
                spec
                and spec.repeated_results
                and not stand_in
                and not change.keys
                and (not spec.reads or self.succeeded is None or read.succeeded)
                and (slot := occurrence_slot(included[result_index].contents, result)) is not None
            ):
                repeats.append(
                    RepeatCandidate(
                        included[result_index],
                        result,
                        slot,
                        name,
                        arguments,
                        spec.repeated_result_min_chars,
                    )
                )
            if repair_only or repeat_notice:
                continue
            if change.succeeded:
                for key in change.keys:
                    self._retire(
                        pending_results, key, call.call_id, issued, changed_by_hook=change.reported
                    )
                    if change.whole:
                        self._retire(pending_arguments, key, call.call_id, issued)
                        whole_changes[key] = max(whole_changes.get(key, issued), issued)
            if read.whole:
                for key in read.keys:
                    self._retire(pending_arguments, key, call.call_id, issued)
            if read.keys and read.complete and not (spec and spec.changes) and not change.keys:
                owner = _Owner(
                    included[result_index],
                    result,
                    is_result=True,
                    call=call,
                    read_by_hook=read.reported,
                )
                owners.append(owner)
                for key in read.keys:
                    copy = _Copy(len(owners) - 1, issued, answered, read.whole, current=True)
                    owner.copies.append(copy)
                    pending_results.setdefault(key, []).append(copy)
                    if copy.whole:
                        newest_whole[key] = copy
                        whole_copies.setdefault(key, []).append(copy)
            if spec and spec.content_args and change.keys and change.complete and read.complete:
                owner = _Owner(
                    included[call_index],
                    call,
                    is_result=False,
                    content_args=spec.content_args,
                    call=call,
                )
                owners.append(owner)
                for key in change.keys:
                    copy = _Copy(
                        len(owners) - 1,
                        issued,
                        answered,
                        change.whole,
                        current=change.succeeded,
                    )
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
            if not ids or not all(ids) or _host_preserved(owner.message):
                continue
            if owner.is_result or self._by_name[owner.content.name or ""].omit_content_args:
                planned.append((owner, cast(str, ids[-1])))
        return planned

    def _retire(
        self,
        pending: dict[str, list[_Copy]],
        key: str,
        call_id: str,
        issued: tuple[int, int],
        *,
        changed_by_hook: bool = False,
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
                copy.changed_by_hook = changed_by_hook
        if kept:
            pending[key] = kept
        else:
            del pending[key]

    def _replace_result(
        self, owner: _Owner, superseded_by: str, before_edit: Callable[[Message], None] | None
    ) -> bool:
        content = owner.content
        if not can_replace_with_stand_in(content):
            return False
        text = SUPERSEDED_RESULT_TEMPLATE.format(call_id=superseded_by)
        items = content.items or []
        current = _result_text(content)
        synced = content.result == text and (not items or [i.text for i in items] == [text])
        if synced or len(text) >= len(current):
            return False
        self._write_result(owner, text, before_edit, current=current)
        return True

    def _write_result(
        self,
        owner: _Owner,
        text: str,
        before_edit: Callable[[Message], None] | None,
        *,
        current: str,
    ) -> None:
        content = owner.content
        items = content.items or []
        properties = dict(items[0].additional_properties or {}) if items else {}
        if before_edit is not None:
            before_edit(owner.message)
        before = source_content_digest(content)
        content.result = text
        if content.items is not None:
            content.items = [Content.from_text(text, additional_properties=properties or None)]
        _record_replacement(owner.message, content, before)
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

    def _replace_arguments(
        self, owner: _Owner, legacy_text: str | None, before_edit: Callable[[Message], None] | None
    ) -> bool:
        parsed = _arguments(owner.content)
        if parsed is None:
            return False
        arguments, as_string = parsed
        replaced = 0
        reclaimed = 0
        for name in owner.content_args:
            if name not in arguments:
                continue
            current = _value_text(arguments[name])
            if legacy_text is None:
                del arguments[name]
                reclaimed += len(current)
            else:
                if len(legacy_text) >= len(current):
                    continue
                arguments[name] = legacy_text
                reclaimed += len(current) - len(legacy_text)
            replaced += 1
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
        before = source_content_digest(owner.content)
        owner.content.arguments = candidate
        _record_replacement(owner.message, owner.content, before)
        occurrence = _marked_occurrence(owner.message, owner.content)
        if occurrence is not None and (digest := item_digest(owner.content)) is not None:
            marks = owner.message.additional_properties.get(SUPERSEDED_ARGUMENTS_KEY)
            owner.message.additional_properties[SUPERSEDED_ARGUMENTS_KEY] = {
                **(marks if isinstance(marks, dict) else {}),
                occurrence: digest,
            }
        self._arguments_shortened += replaced
        self._chars_reclaimed += reclaimed
        _drop_token_count(owner.message)
        return True
