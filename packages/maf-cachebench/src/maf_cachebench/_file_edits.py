"""A scripted file-editing conversation, and the check that asks for each file's current value.

The agent writes, reads and edits a few files with the framework's ``FileAccessProvider`` tools
(#3031): whole reads, ``read_lines`` slices, whole writes, partial replaces and a failed write,
so every copy of a file goes stale at a known point. Each file's first line carries a value
marker, and every version has its own. Each answer scores current, stale or missing for each
file. A file containing a compaction placeholder scores corrupted regardless of the answer.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from fnmatch import fnmatchcase
from typing import Any, Final, NotRequired, TypedDict, cast

from agent_framework import (
    CharacterEstimatorTokenizer,
    Content,
    FileAccessProvider,
    Message,
    TokenizerProtocol,
)
from maf_compaction import FileAccessArgument, is_superseded_stand_in

from ._recall import PlantedFact, RecallScenario
from ._transcripts import DEFAULT_SYSTEM_TOKENS, FILE_EDITS_PRESET, sized_text
from ._types import Transcript, TranscriptTurn

__all__ = [
    "FILES_SCOPE",
    "FILE_EDITS_PRESET",
    "FILE_FACT_KIND",
    "FILE_TOOL_CALLS",
    "FileEditScenario",
    "FileEditScore",
    "FileFact",
    "FileOutcome",
    "FileVerdict",
    "FileWorkspace",
    "LineEdit",
    "build_file_edit_scenario",
    "build_live_file_scenario",
    "file_question",
    "file_tool_target",
    "score_file_answer",
    "file_resources_changed",
]


_VALUE_KEY: Final[str] = "current_value"
_VALUE_PREFIX: Final[str] = "VAL"
_MARKER_DIGITS: Final[int] = 6
_SLICE_END: Final[int] = 3
#: The scope the live closing question and its facts carry.
FILES_SCOPE: Final[str] = "files"
#: The ``PlantedFact.kind`` of a file's current value.
FILE_FACT_KIND: Final[str] = "file_current"
# FileAccessProvider's result texts, successes and failures.
_WRITTEN: Final[str] = "File '{name}' written."
_EXISTS: Final[str] = (
    "File '{name}' already exists. To replace it, write again with overwrite set to true."
)
_NOT_FOUND: Final[str] = "File '{name}' not found."
_REPLACED: Final[str] = "Replaced {count} occurrence(s) in '{name}'."
_LINES_REPLACED: Final[str] = "Replaced {count} line(s) in '{name}'."
_NOT_REPLACED: Final[str] = (
    "Could not replace in file '{name}': old_string not found, or found more than once."
)
_NOT_EDITED: Final[str] = (
    "Could not edit file '{name}': a line number or expected line did not match."
)
_FILES: Final[tuple[str, ...]] = ("service/config.yaml", "notes/plan.md", "src/limits.py")
_BATCH_TOOL: Final[str] = "file_ensure_suffixes"


def file_resources_changed(
    tool: str, arguments: Mapping[str, Any], result_text: str
) -> tuple[str, ...] | None:
    """Return only the files updated by the benchmark's batch tool."""
    if tool != _BATCH_TOOL:
        return None
    outcomes = json.loads(result_text)
    if not isinstance(outcomes, dict):
        return None
    return tuple(
        name for name, status in cast(dict[str, Any], outcomes).items() if status == "updated"
    )


class _Argument(StrEnum):
    """The ``FileAccessProvider`` argument and line-edit keys ``FileAccessArgument`` leaves out."""

    OVERWRITE = "overwrite"
    REPLACE_ALL = "replace_all"
    START_LINE = "start_line"
    END_LINE = "end_line"
    LINE_NUMBER = "line_number"
    NEW_LINE = "new_line"
    EXPECTED_LINE = "expected_line"


class FileVerdict(StrEnum):
    """What an answer said about one file's value."""

    CURRENT = "current"
    STALE = "stale"
    MISSING = "missing"
    CORRUPTED = "corrupted"


@dataclass(frozen=True, slots=True)
class FileFact:
    """One file's value as the conversation left it, and the values that stopped being true.

    ``current`` is None when the file is missing or its first line holds none of the planted
    values: no answer can then be current, and every planted value is stale.
    """

    file_name: str
    current: str | None
    stale: tuple[str, ...]
    corrupted: bool = False


@dataclass(frozen=True, slots=True)
class FileOutcome:
    """How one file fared: what the final prompt still held, and what the answer said."""

    fact: FileFact
    current_in_prompt: bool
    stale_in_prompt: bool
    verdict: FileVerdict


@dataclass(frozen=True, slots=True)
class FileEditScore:
    """The score of one answer over every file."""

    outcomes: tuple[FileOutcome, ...]
    answer: str
    error: str | None = None

    def count(self, verdict: FileVerdict) -> int:
        """Files the answer scored ``verdict`` on."""
        return sum(1 for outcome in self.outcomes if outcome.verdict is verdict)

    @property
    def correctness(self) -> float:
        """Share of files answered with their current value."""
        return self.count(FileVerdict.CURRENT) / len(self.outcomes) if self.outcomes else 0.0


@dataclass(frozen=True, slots=True)
class FileEditScenario:
    """The scripted conversation, its final question included, and the facts it is scored on."""

    transcript: Transcript
    facts: tuple[FileFact, ...]


def _values(salt: str, file_index: int, versions: int) -> list[str]:
    return [
        f"{_VALUE_PREFIX}-"
        + hashlib.sha256(f"{salt}:{file_index}:{version}".encode())
        .hexdigest()[:_MARKER_DIGITS]
        .upper()
        for version in range(versions)
    ]


def _value_line(value: str) -> str:
    return f"{_VALUE_KEY}={value}\n"


def _body(value: str, seed: int, body_tokens: int) -> str:
    return _value_line(value) + sized_text("", seed=seed, token_target=body_tokens) + "\n"


def _split_lines(text: str) -> list[str]:
    """Lines as the framework's file tools count them: split on a newline only, terminator kept.

    Content ending in a newline has a final empty line, and empty content is one empty line.
    """
    segments = text.split(chr(10))
    return [*(segment + chr(10) for segment in segments[:-1]), segments[-1]]


def _numbered(text: str, start: int, end: int) -> str:
    lines = _split_lines(text)[start - 1 : end]
    return "".join(f"{number}\t{line}" for number, line in enumerate(lines, start))


def _user(index: int, text: str, user_tokens: int) -> Message:
    return Message(
        role="user",
        contents=[sized_text(f"[turn {index}] {text} ", seed=index * 7, token_target=user_tokens)],
    )


def file_question(facts: Sequence[FileFact]) -> str:
    """Return the closing question: each file's current value, by name."""
    names = ", ".join(fact.file_name for fact in facts)
    return (
        f"Final question. For each of these files, {names}, give the {_VALUE_KEY} it holds now, "
        "after every change made in this conversation, one per line as `file: value`. A change "
        "that failed did not happen. If you cannot tell a file's current value, say so for that "
        "file rather than guessing."
    )


class _Op(StrEnum):
    """One scripted file operation."""

    WRITE = "write"
    FAILED_WRITE = "failed_write"
    READ = "read"
    SLICE = "slice"
    REPLACE = "replace"
    REPLACE_LINE = "replace_line"
    SEARCH = "search"
    BATCH = "batch"


#: The script: (operation, file index, version). An edit's version is the one it writes, from
#: the one before it; a read's is the one it returns. Each copy goes stale at a known turn.
_PLAN: Final[tuple[tuple[_Op, int, int], ...]] = (
    (_Op.WRITE, 0, 0),
    (_Op.WRITE, 1, 0),
    (_Op.WRITE, 2, 0),
    (_Op.READ, 0, 0),
    (_Op.READ, 1, 0),
    (_Op.SEARCH, 0, 0),
    (_Op.BATCH, 0, 0),
    (_Op.REPLACE, 0, 1),
    (_Op.READ, 2, 0),
    (_Op.SLICE, 0, 1),
    (_Op.REPLACE_LINE, 1, 1),
    (_Op.REPLACE, 2, 1),
    (_Op.READ, 0, 1),
    (_Op.SLICE, 1, 1),
    (_Op.READ, 1, 1),
    (_Op.WRITE, 0, 2),
    (_Op.READ, 2, 1),
    (_Op.REPLACE_LINE, 1, 2),
    (_Op.FAILED_WRITE, 2, 2),
    (_Op.SLICE, 2, 1),
    (_Op.READ, 0, 2),
)
FILE_TOOL_CALLS: Final[int] = len(_PLAN)
_VERSIONS: Final[int] = 3
_FUNCTIONS: Final[dict[_Op, str]] = {
    _Op.SEARCH: FileAccessProvider.GREP_TOOL_NAME,
    _Op.BATCH: _BATCH_TOOL,
    _Op.WRITE: FileAccessProvider.WRITE_TOOL_NAME,
    _Op.FAILED_WRITE: FileAccessProvider.WRITE_TOOL_NAME,
    _Op.READ: FileAccessProvider.READ_TOOL_NAME,
    _Op.SLICE: FileAccessProvider.READ_LINES_TOOL_NAME,
    _Op.REPLACE: FileAccessProvider.REPLACE_TOOL_NAME,
    _Op.REPLACE_LINE: FileAccessProvider.REPLACE_LINES_TOOL_NAME,
}


@dataclass(frozen=True, slots=True)
class _Planted:
    """Every file's planted values and bodies, and the facts the script leaves true."""

    values: list[list[str]]
    bodies: list[list[str]]

    @classmethod
    def plant(cls, salt: str, body_tokens: int) -> _Planted:
        values = [_values(salt, index, _VERSIONS) for index in range(len(_FILES))]
        bodies = [
            [
                _body(value, seed=100 * index + version, body_tokens=body_tokens)
                for version, value in enumerate(file_values)
            ]
            for index, file_values in enumerate(values)
        ]
        return cls(values, bodies)

    def facts(self) -> tuple[FileFact, ...]:
        current = [0] * len(_FILES)
        for op, index, version in _PLAN:
            if op in (_Op.WRITE, _Op.REPLACE, _Op.REPLACE_LINE):
                current[index] = version
        return tuple(
            FileFact(
                _FILES[index],
                self.values[index][current[index]],
                tuple(v for n, v in enumerate(self.values[index]) if n != current[index]),
            )
            for index in range(len(_FILES))
        )


def _system(salt: str, system_tokens: int) -> Message:
    fixed_salt = hashlib.sha256(salt.encode("utf-8")).hexdigest()[:16]
    return Message(
        role="system",
        contents=[
            sized_text(
                f"[cachebench:{fixed_salt}] You are a coding assistant with file tools. Notes: ",
                seed=0,
                token_target=system_tokens,
            )
        ],
    )


def _arguments(planted: _Planted, op: _Op, index: int, version: int) -> dict[str, Any]:
    file_name = _FILES[index]
    values = planted.values[index]
    if op is _Op.SEARCH:
        return {"regex_pattern": _VALUE_KEY}
    if op is _Op.BATCH:
        return {"suffixes": {_FILES[0]: "# reviewed\n", _FILES[1]: "# reviewed\n", _FILES[2]: "\n"}}
    if op in (_Op.WRITE, _Op.FAILED_WRITE):
        return {
            FileAccessArgument.FILE_NAME.value: file_name,
            FileAccessArgument.CONTENT.value: planted.bodies[index][version],
            _Argument.OVERWRITE.value: op is _Op.WRITE,
        }
    if op is _Op.READ:
        return {FileAccessArgument.FILE_NAME.value: file_name}
    if op is _Op.SLICE:
        return {
            FileAccessArgument.FILE_NAME.value: file_name,
            _Argument.START_LINE.value: 1,
            _Argument.END_LINE.value: _SLICE_END,
        }
    if op is _Op.REPLACE:
        return {
            FileAccessArgument.FILE_NAME.value: file_name,
            FileAccessArgument.OLD_STRING.value: _value_line(values[version - 1]),
            FileAccessArgument.NEW_STRING.value: _value_line(values[version]),
            _Argument.REPLACE_ALL.value: False,
        }
    edit = {
        _Argument.LINE_NUMBER.value: 1,
        _Argument.NEW_LINE.value: _value_line(values[version]),
        _Argument.EXPECTED_LINE.value: _value_line(values[version - 1]),
    }
    return {FileAccessArgument.FILE_NAME.value: file_name, FileAccessArgument.EDITS.value: [edit]}


#: What the prerecorded preset's user turns ask, naming the file and nothing it holds, so
#: every planted value lives in tool data and its survival measures what compaction kept.
_OPERATIONS: Final[dict[_Op, str]] = {
    _Op.SEARCH: "Search the workspace for current_value.",
    _Op.BATCH: "Ensure the requested file endings across the workspace.",
    _Op.WRITE: "Write the new version of `{name}`, overwriting it.",
    _Op.FAILED_WRITE: "Write the new version of `{name}` without overwriting it.",
    _Op.READ: "Read `{name}`.",
    _Op.SLICE: "Read the first lines of `{name}`.",
    _Op.REPLACE: "Update the value in `{name}`.",
    _Op.REPLACE_LINE: "Update the first line of `{name}`.",
}


def _operation(op: _Op, index: int) -> str:
    """The prerecorded user turn: the operation and the file, never a body or a value."""
    return _OPERATIONS[op].format(name=_FILES[index])


def _instruction(planted: _Planted, op: _Op, index: int, version: int) -> str:
    """The user turn that directs the live model to make exactly this call."""
    file_name = _FILES[index]
    tool = _FUNCTIONS[op]
    if op in (_Op.SEARCH, _Op.BATCH, _Op.REPLACE, _Op.REPLACE_LINE):
        arguments = _arguments(planted, op, index, version)
        return f"Call {tool} with these arguments: {json.dumps(arguments)}."
    if op in (_Op.WRITE, _Op.FAILED_WRITE):
        overwrite = "true" if op is _Op.WRITE else "false"
        return (
            f"Call {tool} with file_name `{file_name}`, overwrite set to {overwrite}, and content "
            "exactly the text between the markers, nothing added:\n<<<CONTENT\n"
            f"{planted.bodies[index][version]}CONTENT>>>"
        )
    if op is _Op.READ:
        return f"Call {tool} to read `{file_name}`."
    return f"Call {tool} to read lines 1 to {_SLICE_END} of `{file_name}`."


class _Script:
    """Builds the turns, one tool exchange each."""

    def __init__(self, *, user_tokens: int, assistant_tokens: int) -> None:
        self.turns: list[TranscriptTurn] = []
        self.user_tokens = user_tokens
        self.assistant_tokens = assistant_tokens

    def exchange(self, ask: str, tool: str, arguments: dict[str, Any], result: str) -> None:
        index = len(self.turns) + 1
        call_id = f"call_{index}"
        reply = (
            Message(
                role="assistant",
                contents=[
                    Content.from_function_call(
                        call_id=call_id, name=tool, arguments=json.dumps(arguments)
                    )
                ],
                # Durable ids, as a host's stored history carries, so accepted edits replay.
                message_id=f"{FILE_EDITS_PRESET}-{index}-call",
            ),
            Message(
                role="tool",
                contents=[Content.from_function_result(call_id=call_id, result=result)],
                message_id=f"{FILE_EDITS_PRESET}-{index}-result",
            ),
            Message(
                role="assistant",
                contents=[
                    sized_text(
                        f"[turn {index}] Done: ",
                        seed=index * 13,
                        token_target=self.assistant_tokens,
                    )
                ],
            ),
        )
        self.turns.append(
            TranscriptTurn(request=(_user(index, ask, self.user_tokens),), reply=reply)
        )


def _transcript(
    system: Message,
    turns: Sequence[TranscriptTurn],
    facts: Sequence[FileFact],
    tokenizer: TokenizerProtocol | None,
) -> Transcript:
    question = Message(role="user", contents=[file_question(facts)])
    closed = (*turns, TranscriptTurn(request=(question,), reply=()))
    messages = (
        system,
        *(message for turn in closed[:-1] for message in (*turn.request, *turn.reply)),
        question,
    )
    approx = (tokenizer or CharacterEstimatorTokenizer()).count_tokens(
        "".join(
            str(part.text or part.result or part.arguments or "")
            for message in messages
            for part in message.contents
        )
    )
    return Transcript(
        name=FILE_EDITS_PRESET, system=system, turns=closed, approx_final_prompt_tokens=approx
    )


def build_file_edit_scenario(
    *,
    salt: str,
    body_tokens: int = 350,
    user_tokens: int = 60,
    assistant_tokens: int = 60,
    system_tokens: int = DEFAULT_SYSTEM_TOKENS,
    tokenizer: TokenizerProtocol | None = None,
) -> FileEditScenario:
    """Build the scripted file-editing conversation for one cell.

    Three files, three versions each, in twenty-two model calls, the last of them the question.
    The first file is written, read, edited, sliced, read again and overwritten; the second is
    edited by line number after its read; the third's last write is refused because it does not
    overwrite, so the body that call sent is a stale value as much as its earlier versions are.

    Keyword Args:
        salt: Cache-namespace salt; the value markers are derived from it.
        body_tokens: Approximate size of each file body, and so of each whole read and write.
        user_tokens: Approximate size of each user message.
        assistant_tokens: Approximate size of each assistant reply after a tool result.
        system_tokens: Approximate size of the system anchor.
        tokenizer: Counter for the reported final prompt size; the estimator by default.

    Returns:
        The scenario.
    """
    planted = _Planted.plant(salt, body_tokens)
    script = _Script(user_tokens=user_tokens, assistant_tokens=assistant_tokens)
    # Each result is what the live tools return for that call, so a partial edit changes only
    # its line and the prerecorded and live conversations agree by construction.
    workspace = FileWorkspace()
    tools = {tool.__name__: tool for tool in workspace.tools()}
    for op, index, version in _PLAN:
        arguments = _arguments(planted, op, index, version)
        script.exchange(
            _operation(op, index),
            _FUNCTIONS[op],
            arguments,
            tools[_FUNCTIONS[op]](**arguments),
        )
    facts = planted.facts()
    transcript = _transcript(_system(salt, system_tokens), script.turns, facts, tokenizer)
    return FileEditScenario(transcript=transcript, facts=facts)


def build_live_file_scenario(
    *, salt: str, body_tokens: int, system_tokens: int = DEFAULT_SYSTEM_TOKENS
) -> RecallScenario:
    """Build the file-editing scenario in the shape ``run_live`` drives.

    The user turns direct the model to make each call of the script, and each turn pins the
    file tool it names, so the conversation stays the one the facts describe. The closing
    question asks every file's current value; the live run scores it against what its
    :class:`FileWorkspace` actually holds at the snapshot, so a call the model made differently
    is scored as what it did.

    Keyword Args:
        salt: Cell-unique string; the value markers derive from it.
        body_tokens: Approximate size of each file body.
        system_tokens: Approximate size of the system anchor the transcript carries.

    Returns:
        A scenario with no lookups, one pinned file tool per seed turn and the file facts.
    """
    planted = _Planted.plant(salt, body_tokens)
    turns = tuple(
        TranscriptTurn(
            request=(
                Message(
                    role="user",
                    contents=[
                        (
                            f"[turn {number}] {_instruction(planted, op, index, version)} "
                            "Then reply with one short sentence."
                        )
                    ],
                ),
            ),
            reply=(),
        )
        for number, (op, index, version) in enumerate(_PLAN, start=1)
    )
    facts = planted.facts()
    return RecallScenario(
        transcript=_transcript(_system(salt, system_tokens), turns, facts, None),
        facts=tuple(
            PlantedFact(
                # Planted facts always hold a value; only observed ones may not.
                marker=cast(str, fact.current),
                kind=FILE_FACT_KIND,
                turn=len(_PLAN),
                description=f"current {_VALUE_KEY} of {fact.file_name}",
                scope=FILES_SCOPE,
            )
            for fact in facts
        ),
        answer_turn_count=1,
        answer_scopes=(FILES_SCOPE,),
        forced_functions={index: _FUNCTIONS[op] for index, (op, _, _) in enumerate(_PLAN)},
        file_facts=facts,
    )


class LineEdit(TypedDict):
    """A single literal line replacement for ``file_access_replace_lines``."""

    line_number: int
    new_line: str
    expected_line: NotRequired[str | None]


def _search_prefix(directory: str | None) -> str:
    return directory.strip("/") + "/" if directory else ""


def _search_term(pattern: str, facts: Sequence[FileFact]) -> str | tuple[int, int, str]:
    # The identifier after the hyphen varies by row even for the same file version.
    term = pattern.casefold()
    for index, fact in enumerate(facts):
        for version, value in enumerate((fact.current, *fact.stale)):
            if value is not None:
                marker = value.casefold()
                if term == marker:
                    return index, version, "marker"
                if term == marker.removeprefix(f"{_VALUE_PREFIX}-".casefold()):
                    return index, version, "identifier"
    return term


def _expected_line(edit: LineEdit) -> str | None:
    expected = edit.get("expected_line")
    return None if expected is None else expected.rstrip("\n")


def _edit_target(
    arguments: Mapping[str, Any], facts: Sequence[FileFact]
) -> list[str | tuple[int, int]]:
    # Keep literal text distinct from a planted value's stable file and version.
    values = {
        value: (index, version)
        for index, fact in enumerate(facts)
        for version, value in enumerate((fact.current, *fact.stale))
        if value is not None
    }
    normalized = dict(arguments)
    if "edits" in arguments:
        # The tool checks all lines before replacing any and rejects duplicate targets.
        normalized["edits"] = [
            (edit["line_number"], _expected_line(edit), edit["new_line"])
            for edit in sorted(arguments["edits"], key=lambda edit: edit["line_number"])
        ]
    encoded = json.dumps(normalized, sort_keys=True)
    parts = re.split(rf"({_VALUE_PREFIX}-[0-9A-F]{{{_MARKER_DIGITS}}})", encoded)
    return [values.get(part, part) for part in parts]


def file_tool_target(tool: str, arguments: Mapping[str, Any], facts: Sequence[FileFact]) -> str:
    """Identify file work without persisting arbitrary model-supplied strings."""
    name = arguments.get("file_name")
    if tool == FileAccessProvider.GREP_TOOL_NAME:
        target = (
            arguments["regex_pattern"].isidentifier(),
            _search_term(arguments["regex_pattern"], facts),
            arguments.get("glob_pattern") or "*",
            _search_prefix(arguments.get("directory")),
        )
    elif tool == FileAccessProvider.READ_LINES_TOOL_NAME:
        target = (name, arguments["start_line"], arguments.get("end_line"))
    elif tool == FileAccessProvider.READ_TOOL_NAME:
        target = (name,)
    else:
        target = _edit_target(arguments, facts)
    digest = hashlib.sha256(json.dumps(target).encode()).hexdigest()
    if any(f.file_name == name for f in facts):
        return f"{name}@{digest}"
    return digest


class FileWorkspace:
    """An in-memory file store behind tools named and worded as ``FileAccessProvider``'s.

    Same names, argument shapes and result texts, successes and failures alike, so the
    superseded-resource preset and its success hook read them as they read the framework's.
    One per live run; :meth:`snapshot` and :meth:`restore` go with the session's own, so a
    re-sent turn starts from the files its first attempt saw.
    """

    def __init__(self) -> None:
        """Start with no files."""
        self.files: dict[str, str] = {}

    def snapshot(self) -> dict[str, str]:
        """Return a copy of every file."""
        return dict(self.files)

    def restore(self, files: dict[str, str]) -> None:
        """Put back a copy taken by :meth:`snapshot`."""
        self.files = dict(files)

    def facts(self, planted: Sequence[FileFact]) -> tuple[FileFact, ...]:
        """Return the planted facts re-read against what each file holds now."""
        found: list[FileFact] = []
        for fact in planted:
            values = (*((fact.current,) if fact.current is not None else ()), *fact.stale)
            text = self.files.get(fact.file_name, "")
            first = text.splitlines()[0] if text else ""
            held = next((value for value in values if first == f"{_VALUE_KEY}={value}"), None)
            found.append(
                FileFact(
                    fact.file_name,
                    held,
                    tuple(value for value in values if value != held),
                    corrupted=is_superseded_stand_in(text),
                )
            )
        return tuple(found)

    def tools(self) -> list[Callable[..., str]]:
        """Return the file tools the script calls, bound to this store."""

        def file_access_write(file_name: str, content: str, overwrite: bool = False) -> str:
            """Write a file, replacing it only when overwrite is true."""
            if file_name in self.files and not overwrite:
                return _EXISTS.format(name=file_name)
            self.files[file_name] = content
            return _WRITTEN.format(name=file_name)

        def file_access_read(file_name: str) -> str:
            """Read a whole file."""
            return self.files.get(file_name, _NOT_FOUND.format(name=file_name))

        def file_access_read_lines(
            file_name: str, start_line: int, end_line: int | None = None
        ) -> str:
            """Read a 1-based, inclusive range of a file's lines, numbered."""
            if file_name not in self.files:
                return _NOT_FOUND.format(name=file_name)
            text = self.files[file_name]
            last = end_line if end_line is not None else len(_split_lines(text))
            return _numbered(text, start_line, last)

        def file_access_replace(
            file_name: str, old_string: str, new_string: str, replace_all: bool = False
        ) -> str:
            """Replace a literal string in a file; it must occur once unless replace_all."""
            if file_name not in self.files:
                return _NOT_FOUND.format(name=file_name)
            text = self.files[file_name]
            count = text.count(old_string) if old_string else 0
            if count == 0 or (count > 1 and not replace_all):
                return _NOT_REPLACED.format(name=file_name)
            self.files[file_name] = text.replace(old_string, new_string)
            return _REPLACED.format(count=count, name=file_name)

        def file_access_replace_lines(file_name: str, edits: list[LineEdit]) -> str:
            """Replace whole lines of a file by 1-based line number."""
            if file_name not in self.files:
                return _NOT_FOUND.format(name=file_name)
            lines = _split_lines(self.files[file_name])
            numbers = [edit["line_number"] for edit in edits]
            # The provider refuses an empty list and a line targeted twice, whole.
            if not numbers or len(set(numbers)) != len(numbers):
                return _NOT_EDITED.format(name=file_name)
            for edit in edits:
                number, expected = edit["line_number"], _expected_line(edit)
                if not 1 <= number <= len(lines) or (
                    expected is not None and lines[number - 1].rstrip("\n") != expected
                ):
                    return _NOT_EDITED.format(name=file_name)
            for edit in edits:
                lines[edit["line_number"] - 1] = edit["new_line"]
            self.files[file_name] = "".join(lines)
            return _LINES_REPLACED.format(count=len(edits), name=file_name)

        def file_access_grep(
            regex_pattern: str, glob_pattern: str | None = None, directory: str | None = None
        ) -> str:
            """Search for a literal identifier and return the matching lines in provider format."""
            if not regex_pattern.isidentifier():
                return "Could not search files: the benchmark supports literal identifiers."
            entries: list[dict[str, Any]] = []
            prefix = _search_prefix(directory)
            for name, body in self.files.items():
                if not name.startswith(prefix) or not fnmatchcase(
                    name[len(prefix) :], glob_pattern or "*"
                ):
                    continue
                matches = [
                    {"line_number": number, "line": line}
                    for number, line in enumerate(_split_lines(body), 1)
                    if regex_pattern.casefold() in line.casefold()
                ]
                if matches:
                    entries.append(
                        {
                            "file_name": name,
                            "snippet": matches[0]["line"],
                            "matching_lines": matches,
                        }
                    )
            return json.dumps(entries)

        def file_ensure_suffixes(suffixes: dict[str, str]) -> str:
            """Append each file's requested suffix if missing and report the outcome per file."""
            outcomes: dict[str, str] = {}
            for name, suffix in suffixes.items():
                if name not in self.files:
                    outcomes[name] = "skipped"
                elif self.files[name].endswith(suffix):
                    outcomes[name] = "identical"
                else:
                    self.files[name] += suffix
                    outcomes[name] = "updated"
            return json.dumps(outcomes)

        tools: list[Callable[..., str]] = [
            file_access_write,
            file_access_read,
            file_access_read_lines,
            file_access_replace,
            file_access_replace_lines,
            file_access_grep,
            file_ensure_suffixes,
        ]
        return tools


def _mentions(answer: str, file_name: str) -> list[int]:
    """Where ``file_name`` is named in a casefolded answer, by path or else by base name."""
    for name in (file_name.casefold(), file_name.rsplit("/", 1)[-1].casefold()):
        found = [index for index in range(len(answer)) if answer.startswith(name, index)]
        if found:
            return found
    return []


def _answer_parts(answer: str, file_names: Sequence[str]) -> list[str]:
    """Each file's part of the answer: every span from its mention to the next file's."""
    mentions = [
        (index, owner) for owner, name in enumerate(file_names) for index in _mentions(answer, name)
    ]
    mentions.sort()
    parts = [""] * len(file_names)
    ends = [index for index, _ in mentions[1:]] + [len(answer)] if mentions else []
    for (start, owner), end in zip(mentions, ends, strict=True):
        parts[owner] += answer[start:end] + "\n"
    return parts


def score_file_answer(
    answer: str, facts: Sequence[FileFact], final_prompt: str, *, error: str | None = None
) -> FileEditScore:
    """Score each file's answer, or report a copied placeholder in the file itself.

    Each file is scored on its own part of the answer: from each mention of its name (its path,
    or its base name when the path is never written) to the next mention of another file, the
    ``file: value`` lines the question asks for. A value given under another file's name does
    not count for this one. Within its own part, the current value scores current even beside a
    stale one, as ``Contradiction`` reads a correction mentioned with the claim it retracts.

    Args:
        answer: The model's final answer.
        facts: Every file's facts.
        final_prompt: The serialized prompt the answer was written from, for the survival check.

    Keyword Args:
        error: The call's error, if it failed.

    Returns:
        The score.
    """
    prompt = final_prompt.casefold()
    parts = _answer_parts(answer.casefold(), [fact.file_name for fact in facts])
    outcomes: list[FileOutcome] = []
    for fact, part in zip(facts, parts, strict=True):
        current = None if fact.current is None else fact.current.casefold()
        if fact.corrupted:
            verdict = FileVerdict.CORRUPTED
        elif current is not None and current in part:
            verdict = FileVerdict.CURRENT
        elif any(value.casefold() in part for value in fact.stale):
            verdict = FileVerdict.STALE
        else:
            verdict = FileVerdict.MISSING
        outcomes.append(
            FileOutcome(
                fact=fact,
                current_in_prompt=current is not None and current in prompt,
                stale_in_prompt=any(value.casefold() in prompt for value in fact.stale),
                verdict=verdict,
            )
        )
    return FileEditScore(outcomes=tuple(outcomes), answer=answer, error=error)
