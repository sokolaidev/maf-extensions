"""The file workspace counts lines as the framework's file tools do (#3031)."""

from __future__ import annotations

import pytest
from agent_framework._harness import _file_access as provider

from maf_cachebench._file_edits import FileWorkspace, _split_lines

CONTENTS = ["", "a", "a\n", "a\nb", "a\r\nb\n", "\n\n"]


@pytest.mark.parametrize("content", CONTENTS)
def test_lines_are_split_as_the_provider_splits_them(content: str) -> None:
    expected = provider._split_lines_keepends(content)  # pyright: ignore[reportPrivateUsage]
    assert _split_lines(content) == expected
    assert "".join(_split_lines(content)) == content


def test_a_read_to_the_end_includes_the_final_empty_line() -> None:
    workspace = FileWorkspace()
    write, _read, read_lines, _replace_text, _replace_lines = workspace.tools()
    write("a.txt", "one\ntwo\n", True)
    assert read_lines("a.txt", 1) == "1\tone\n2\ttwo\n3\t"
    assert read_lines("a.txt", 1, 3) == "1\tone\n2\ttwo\n3\t"


def test_the_final_empty_line_can_be_edited_as_the_provider_allows() -> None:
    workspace = FileWorkspace()
    write, read, _read_lines, _replace_text, replace_lines = workspace.tools()
    write("a.txt", "a\n", True)
    edited = replace_lines("a.txt", [{"line_number": 2, "new_line": "b\n"}])
    assert edited == "Replaced 1 line(s) in 'a.txt'."
    assert read("a.txt") == "a\nb\n"
