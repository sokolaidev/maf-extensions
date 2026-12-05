"""Partition numbered record input without cutting a value across requests."""

from __future__ import annotations

import re
from bisect import bisect_left
from collections.abc import Callable

from ._toolsummary import RECORD_VALUE_SEPARATORS

_DELIMITERS = re.escape(RECORD_VALUE_SEPARATORS)
_UNITS = re.compile(rf"[^\s{_DELIMITERS}]+[{_DELIMITERS}]*|[{_DELIMITERS}]+")


def numbered_records(bodies: list[str]) -> str:
    return "\n".join(f"{number}. {body}" for number, body in enumerate(bodies, 1))


def record_parts(
    bodies: list[str], count: Callable[[str], int], limit: int, *, search_all: bool = False
) -> list[str]:
    """Pack consecutive record text, cutting only at whitespace or a value separator.

    With ``search_all``, retry failed cuts across all boundaries for nonmonotonic tokenizers.
    """
    if limit <= 0:
        return []
    words: list[tuple[int, int, int]] = []
    record_ends: list[int] = []
    for index, body in enumerate(bodies):
        words.extend((index, word.start(), word.end()) for word in _UNITS.finditer(body))
        record_ends.append(len(words))

    def render(start: int, end: int) -> str:
        first, left, _ = words[start]
        last, _, right = words[end - 1]
        if first == last:
            return numbered_records([bodies[first][left:right]])
        return numbered_records(
            [bodies[first][left:], *bodies[first + 1 : last], bodies[last][:right]]
        )

    parts: list[str] = []
    start = 0
    while start < len(words):
        remaining = render(start, len(words))
        size = count(remaining)
        if size <= limit:
            parts.append(remaining)
            return parts
        answers = (size + limit - 1) // limit
        target = (size + answers - 1) // answers
        low, high = start + 1, len(words)
        while low < high:
            middle = (low + high) // 2
            if count(render(start, middle)) < target:
                low = middle + 1
            else:
                high = middle
        end = low if count(render(start, low)) <= limit else low - 1
        if end == start:
            break
        boundary = bisect_left(record_ends, end)
        nearby = record_ends[max(0, boundary - 1) : boundary + 1]
        for whole in sorted(nearby, key=lambda index: abs(index - end)):
            if start < whole < len(words) and count(render(start, whole)) <= limit:
                if count(render(whole, len(words))) <= (answers - 1) * limit:
                    end = whole
                    break
        part = render(start, end)
        if count(part) > limit:
            break
        parts.append(part)
        start = end
    if not search_all:
        return []

    # A fitting cut can lead to a dead end. Each stored boundary reaches the end of the source.
    following = {len(words): len(words)}
    for start in reversed(range(len(words))):
        next_cut = next((end for end in following if count(render(start, end)) <= limit), None)
        if next_cut is not None:
            following[start] = next_cut
    parts = []
    start = 0
    while start < len(words) and start in following:
        end = following[start]
        parts.append(render(start, end))
        start = end
    return parts
