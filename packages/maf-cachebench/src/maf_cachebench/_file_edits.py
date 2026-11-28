"""A scripted file-editing conversation, and the check that asks for each file's current value.

The agent writes, reads and edits a few files with the framework's ``FileAccessProvider`` tools
(#3031): whole reads, ``read_lines`` slices, whole writes, partial replaces and a failed write,
so every copy of a file goes stale at a known point. Each file's first line carries a value
marker, and every version has its own, so an answer can be scored three ways per file: the
current value, a stale one (an earlier version, or the body of the write that failed), or none.
A strategy that keeps a stale read in context invites the stale answer; one that drops the
current copy produces the missing one. The two are different failures and are counted apart.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Final

from agent_framework import (
    CharacterEstimatorTokenizer,
    Content,
    FileAccessProvider,
    Message,
    TokenizerProtocol,
)
from maf_compaction import FileAccessArgument

from ._transcripts import DEFAULT_SYSTEM_TOKENS, FILE_EDITS_PRESET, sized_text
from ._types import Transcript, TranscriptTurn

__all__ = [
    "FILE_EDITS_PRESET",
    "FileEditScenario",
    "FileEditScore",
    "FileFact",
    "FileOutcome",
    "FileVerdict",
    "build_file_edit_scenario",
    "file_question",
    "score_file_answer",
]


_VALUE_KEY: Final[str] = "current_value"
_VALUE_PREFIX: Final[str] = "VAL"
_MARKER_DIGITS: Final[int] = 6
_SLICE_END: Final[int] = 3
_FAILED_WRITE_REASON: Final[str] = "disk quota exceeded"
_FILES: Final[tuple[str, ...]] = ("service/config.yaml", "notes/plan.md", "src/limits.py")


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


@dataclass(frozen=True, slots=True)
class FileFact:
    """One file's value as the conversation left it, and the values that stopped being true."""

    file_name: str
    current: str
    stale: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class FileOutcome:
    """How one file fared: what the final prompt still held, and what the answer said."""

    fact: FileFact
    current_in_prompt: bool
    stale_in_prompt: bool
    verdict: FileVerdict


@dataclass(frozen=True, slots=True)
class FileEditScore:
    """The three-way score of one answer over every file."""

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


def _numbered(text: str, start: int, end: int) -> str:
    lines = text.splitlines(keepends=True)[start - 1 : end]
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


class _Script:
    """Builds the turns, one tool exchange each, and remembers what each file now holds."""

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
            ),
            Message(
                role="tool",
                contents=[Content.from_function_result(call_id=call_id, result=result)],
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


def build_file_edit_scenario(
    *,
    salt: str,
    body_tokens: int = 350,
    user_tokens: int = 60,
    assistant_tokens: int = 60,
    system_tokens: int = DEFAULT_SYSTEM_TOKENS,
    tokenizer: TokenizerProtocol | None = None,
) -> FileEditScenario:
    """Build the file-editing conversation for one cell.

    Three files, three versions each, in twenty model calls, the last of them the question.
    The first file is written, read, edited, sliced, read again and overwritten; the second is
    edited by line number after its read; the third's last write fails, so the body that call
    sent is a stale value as much as its earlier versions are.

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
    fixed_salt = hashlib.sha256(salt.encode("utf-8")).hexdigest()[:16]
    system = Message(
        role="system",
        contents=[
            sized_text(
                f"[cachebench:{fixed_salt}] You are a coding assistant with file tools. Notes: ",
                seed=0,
                token_target=system_tokens,
            )
        ],
    )
    script = _Script(user_tokens=user_tokens, assistant_tokens=assistant_tokens)
    name = FileAccessArgument.FILE_NAME.value
    content = FileAccessArgument.CONTENT.value
    values = [_values(salt, index, 3) for index in range(len(_FILES))]
    bodies = [
        [
            _body(value, seed=100 * index + version, body_tokens=body_tokens)
            for version, value in enumerate(file_values)
        ]
        for index, file_values in enumerate(values)
    ]

    def write(index: int, version: int, *, ok: bool = True) -> None:
        file_name = _FILES[index]
        result = (
            f"File '{file_name}' written."
            if ok
            else f"Could not write file '{file_name}': {_FAILED_WRITE_REASON}"
        )
        script.exchange(
            f"Write {file_name}.",
            FileAccessProvider.WRITE_TOOL_NAME,
            {name: file_name, content: bodies[index][version], _Argument.OVERWRITE.value: True},
            result,
        )

    def read(index: int, version: int) -> None:
        file_name = _FILES[index]
        script.exchange(
            f"Read {file_name}.",
            FileAccessProvider.READ_TOOL_NAME,
            {name: file_name},
            bodies[index][version],
        )

    def replace(index: int, old: int, new: int) -> None:
        file_name = _FILES[index]
        script.exchange(
            f"Change the value in {file_name}.",
            FileAccessProvider.REPLACE_TOOL_NAME,
            {
                name: file_name,
                FileAccessArgument.OLD_STRING.value: _value_line(values[index][old]),
                FileAccessArgument.NEW_STRING.value: _value_line(values[index][new]),
                _Argument.REPLACE_ALL.value: False,
            },
            f"Replaced 1 occurrence(s) in '{file_name}'.",
        )

    def replace_line(index: int, old: int, new: int) -> None:
        file_name = _FILES[index]
        edit = {
            _Argument.LINE_NUMBER.value: 1,
            _Argument.NEW_LINE.value: _value_line(values[index][new]),
            _Argument.EXPECTED_LINE.value: _value_line(values[index][old]),
        }
        script.exchange(
            f"Edit the first line of {file_name}.",
            FileAccessProvider.REPLACE_LINES_TOOL_NAME,
            {name: file_name, FileAccessArgument.EDITS.value: [edit]},
            f"Replaced 1 line(s) in '{file_name}'.",
        )

    def read_slice(index: int, version: int) -> None:
        file_name = _FILES[index]
        script.exchange(
            f"Show the top of {file_name}.",
            FileAccessProvider.READ_LINES_TOOL_NAME,
            {name: file_name, _Argument.START_LINE.value: 1, _Argument.END_LINE.value: _SLICE_END},
            _numbered(bodies[index][version], 1, _SLICE_END),
        )

    write(0, 0)
    write(1, 0)
    write(2, 0)
    read(0, 0)
    read(1, 0)
    replace(0, 0, 1)
    read(2, 0)
    read_slice(0, 1)
    replace_line(1, 0, 1)
    replace(2, 0, 1)
    read(0, 1)
    read_slice(1, 1)
    read(1, 1)
    write(0, 2)
    read(2, 1)
    replace_line(1, 1, 2)
    write(2, 2, ok=False)
    read_slice(2, 1)
    read(0, 2)

    facts = (
        FileFact(_FILES[0], values[0][2], (values[0][0], values[0][1])),
        FileFact(_FILES[1], values[1][2], (values[1][0], values[1][1])),
        FileFact(_FILES[2], values[2][1], (values[2][0], values[2][2])),
    )
    question = Message(role="user", contents=[file_question(facts)])
    turns = (*script.turns, TranscriptTurn(request=(question,), reply=()))
    messages = (
        system,
        *(message for turn in turns[:-1] for message in (*turn.request, *turn.reply)),
        question,
    )
    approx = (tokenizer or CharacterEstimatorTokenizer()).count_tokens(
        "".join(
            str(part.text or part.result or part.arguments or "")
            for message in messages
            for part in message.contents
        )
    )
    transcript = Transcript(
        name=FILE_EDITS_PRESET,
        system=system,
        turns=turns,
        approx_final_prompt_tokens=approx,
    )
    return FileEditScenario(transcript=transcript, facts=facts)


def score_file_answer(
    answer: str, facts: Sequence[FileFact], final_prompt: str, *, error: str | None = None
) -> FileEditScore:
    """Score each file: its current value, a stale value, or neither.

    An answer giving the current value scores current even if it names a stale one beside it,
    as ``Contradiction`` reads a correction mentioned with the claim it retracts.

    Args:
        answer: The model's final answer.
        facts: Every file's facts.
        final_prompt: The serialized prompt the answer was written from, for the survival check.

    Keyword Args:
        error: The call's error, if it failed.

    Returns:
        The score.
    """
    folded = answer.casefold()
    prompt = final_prompt.casefold()
    outcomes: list[FileOutcome] = []
    for fact in facts:
        if fact.current.casefold() in folded:
            verdict = FileVerdict.CURRENT
        elif any(value.casefold() in folded for value in fact.stale):
            verdict = FileVerdict.STALE
        else:
            verdict = FileVerdict.MISSING
        outcomes.append(
            FileOutcome(
                fact=fact,
                current_in_prompt=fact.current.casefold() in prompt,
                stale_in_prompt=any(value.casefold() in prompt for value in fact.stale),
                verdict=verdict,
            )
        )
    return FileEditScore(outcomes=tuple(outcomes), answer=answer, error=error)
