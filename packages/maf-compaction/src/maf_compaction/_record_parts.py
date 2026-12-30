"""Partition numbered record input without cutting a value across requests."""

from __future__ import annotations

import itertools
import re
from bisect import bisect_left
from collections.abc import Callable
from dataclasses import dataclass, field

from ._toolsummary import RECORD_VALUE_SEPARATORS

_DELIMITERS = re.escape(RECORD_VALUE_SEPARATORS)
_UNITS = re.compile(rf"[^\s{_DELIMITERS}]+[{_DELIMITERS}]*|[{_DELIMITERS}]+")


def numbered_records(bodies: list[str]) -> str:
    return "\n".join(f"{number}. {body}" for number, body in enumerate(bodies, 1))


def without_numbers(transcript: str) -> str:
    """:func:`numbered_records`' text without the numbers it wrote, which are no record's own."""
    texts: list[str] = []
    rest = "\n" + transcript
    for number in itertools.count(1):
        text, mark, rest = rest.partition(f"\n{number}. ")
        texts.append(text)
        if not mark:
            break
    return "\n".join(texts)


class PartitionPaused(Exception):
    """The exhaustive partition search has used its probes for this pass."""


@dataclass
class PartitionSearch:
    """Cursor and links from fitting word boundaries to an already reachable suffix."""

    start: int = 0
    candidate: int = 0
    links: list[tuple[int, int]] = field(default_factory=list[tuple[int, int]])

    def finish(
        self,
        length: int,
        render: Callable[[int, int], str],
        fits: Callable[[str], bool],
        probes: int,
    ) -> list[str]:
        if not self.links:
            self.links.append((length, 0))
            self.start = length - 1
        while self.start >= 0:
            while self.candidate < len(self.links):
                if probes == 0:
                    raise PartitionPaused
                probes -= 1
                end = self.links[self.candidate][0]
                if fits(render(self.start, end)):
                    self.links.append((self.start, self.candidate))
                    break
                self.candidate += 1
            self.start -= 1
            self.candidate = 0
        if self.links[-1][0] != 0:
            return []
        parts: list[str] = []
        link = len(self.links) - 1
        while link:
            start, link = self.links[link]
            parts.append(render(start, self.links[link][0]))
        return parts


def record_parts(
    bodies: list[str],
    count: Callable[[str], int],
    limit: int,
    *,
    search: PartitionSearch | None = None,
    probes: int = 128,
) -> list[str]:
    """Pack consecutive record text, cutting only at whitespace or a value separator.

    With a search cursor, retry failed cuts across all boundaries in bounded passes.
    A paused cursor resumes at the next unmeasured candidate.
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
    while start < len(words) and not (search and search.links):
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
    if search is None:
        return []
    return search.finish(len(words), render, lambda text: count(text) <= limit, probes)
