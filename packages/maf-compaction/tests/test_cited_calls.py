"""A record covers a tool group with no distinctive values by citing its calls.

Prose results give the value rule nothing to check, and counting a tool's name over every
group in front of the record cannot say which call a mention accounts for. A record that
names the tool and quotes a call's string arguments has said which, so each such group is
judged on its own calls.
"""

from __future__ import annotations

import json
from typing import Any

from agent_framework import Content, Message
from agent_framework._compaction import EXCLUDED_KEY, annotate_message_groups
from test_record_budget import _size, _Summarizer
from test_summarizer_records import _stopped

from maf_compaction._artifacts import SUPERSEDED_ARGUMENTS_KEY
from maf_compaction._preserve import set_preserved
from maf_compaction._toolsummary import (
    CALL_ARGUMENTS_CHARS,
    RECORD_MARKER,
    ToolResultAnchoredSummarizationCompactionStrategy,
    _argument_phrases,
    _record_texts,
    build_record_message,
    find_record_index,
)

_TOOL = "search_docs"
_PROSE = "The service scales on demand and bills for what runs. "


def _search(
    index: int,
    query: str | None,
    *,
    result: str = _PROSE * 8,
    tool: str = _TOOL,
    **more: str,
) -> list[Message]:
    arguments: dict[str, Any] = {"top": 5} if query is None else {"query": query, "top": 5}
    arguments.update(more)
    return [
        Message(
            role="assistant",
            contents=[
                {
                    "type": "function_call",
                    "call_id": f"call{index}",
                    "name": tool,
                    "arguments": json.dumps(arguments),
                }
            ],
            message_id=f"c{index}",
        ),
        Message(
            role="tool",
            contents=[{"type": "function_result", "call_id": f"call{index}", "result": result}],
            message_id=f"r{index}",
        ),
    ]


def _history(*groups: list[Message]) -> list[Message]:
    messages = [
        Message(role="system", contents=["You are an assistant."], message_id="sys"),
        Message(role="user", contents=["Look everything up."], message_id="task"),
    ]
    for group in groups:
        messages += group
    messages.append(Message(role="user", contents=["Now compare them."], message_id="last"))
    annotate_message_groups(messages)
    return messages


def _half(messages: list[Message]) -> ToolResultAnchoredSummarizationCompactionStrategy:
    return _stopped(_Summarizer(), budget=_size(messages)).tool_results


def _covered(messages: list[Message], text: str, batch: slice = slice(None)) -> list[str]:
    half = _half(messages)
    groups = half.unrecorded_groups(messages)[batch]
    return [
        str(messages[group["start_index"]].message_id)
        for group in half.groups_covered_by(messages, groups, text)
    ]


def _cite(query: str) -> str:
    return f"{_TOOL} for '{query}' returned an overview of how the service scales."


def test_a_record_cut_short_covers_the_calls_it_cites() -> None:
    queries = ["scale rules", "storage mounts", "health probes"]
    messages = _history(*(_search(i, query) for i, query in enumerate(queries)))

    assert _covered(messages, " ".join(map(_cite, queries))) == ["c0", "c1", "c2"]
    assert _covered(messages, " ".join(map(_cite, queries[:2]))) == ["c0", "c1"]


def test_an_older_uncovered_group_does_not_refuse_a_record_of_a_later_call() -> None:
    messages = _history(_search(0, "scale rules"), _search(1, "storage mounts"))

    assert _covered(messages, _cite("storage mounts"), slice(1, None)) == ["c1"]


def test_a_call_made_twice_needs_two_accounts() -> None:
    messages = _history(_search(0, "scale rules"), _search(1, "scale rules"))

    assert _covered(messages, _cite("scale rules")) == []
    assert _covered(messages, _cite("scale rules") + " " + _cite("scale rules")) == ["c0", "c1"]


def test_the_arguments_are_quoted_as_a_phrase_beside_the_tools_name() -> None:
    messages = _history(_search(0, "scale rules"), _search(1, "storage mounts"))

    assert _covered(messages, "A search for 'scale rules' returned an overview.") == []
    assert _covered(messages, f"{_TOOL} returned rules about how to scale.") == []
    assert _covered(messages, f"{_TOOL} returned the rules of scale.") == []


def test_a_call_with_no_string_argument_is_left_to_the_name_count() -> None:
    messages = _history(_search(0, None), _search(1, None))

    assert _covered(messages, f"{_TOOL} returned an overview.") == []
    assert _covered(messages, f"{_TOOL} returned an overview. {_TOOL} did again.") == ["c0", "c1"]


def test_a_group_holding_values_is_still_judged_by_its_values() -> None:
    messages = _history(
        _search(0, "scale rules", result="Limit ACA-104857 applies. " + _PROSE * 8),
        _search(1, "storage mounts"),
    )
    text = _cite("scale rules") + " " + _cite("storage mounts")

    assert _covered(messages, text) == ["c1"]
    assert _covered(messages, text + " Limit ACA-104857.") == ["c0", "c1"]


def test_a_pass_drops_only_the_groups_whose_calls_the_record_cites() -> None:
    messages = _history(
        _search(0, "scale rules"), _search(1, "storage mounts"), _search(2, "health probes")
    )
    messages.insert(-1, build_record_message(_cite("scale rules") + " " + _cite("health probes")))
    annotate_message_groups(messages)
    anchor = find_record_index(messages)
    assert anchor is not None

    assert _half(messages)._drop_before(messages, anchor)

    dropped = {
        message.message_id
        for message in messages
        if message.additional_properties.get(EXCLUDED_KEY, False)
    }
    assert dropped == {"c0", "r0", "c2", "r2"}


def test_an_account_of_one_call_does_not_cover_a_call_whose_query_it_contains() -> None:
    messages = _history(_search(0, "scale rules"), _search(1, "scale rules examples"))

    assert _covered(messages, _cite("scale rules examples")) == ["c1"]
    assert _covered(messages, _cite("scale rules")) == ["c0"]


def test_a_phrase_and_a_name_from_two_accounts_cite_nothing() -> None:
    messages = _history(
        _search(0, "scale rules", tool="search_a"),
        _search(1, "scale rules", tool="search_b"),
        _search(2, "storage mounts", tool="search_b"),
    )
    text = "search_a for 'scale rules' returned an overview. search_b for 'storage mounts' did."

    assert _covered(messages, text) == ["c0", "c2"]


def test_a_call_beside_one_that_cannot_be_cited_still_counts_as_a_repeat() -> None:
    parallel = _search(0, "scale rules")
    parallel[0].contents.append(
        Content.from_function_call(call_id="status0", name="status", arguments='{"top": 5}')
    )
    parallel.append(
        Message(
            role="tool",
            contents=[Content.from_function_result(call_id="status0", result=_PROSE)],
            message_id="s0",
        )
    )
    messages = _history(parallel, _search(1, "scale rules"))

    assert _covered(messages, _cite("scale rules")) == []


def test_a_query_met_again_in_what_another_call_returned_is_not_a_second_account() -> None:
    messages = _history(_search(0, "scale rules"), _search(1, "scale rules"))
    text = _cite("scale rules") + " It said scale rules apply per revision."

    assert _covered(messages, text) == []


def test_a_tool_no_call_of_which_can_be_cited_still_ends_an_account() -> None:
    messages = _history(
        _search(0, "scale rules", tool="search_a"),
        _search(1, "storage mounts", tool="search_a"),
        _search(2, None, tool="status"),
    )
    text = "search_a returned an overview. status returned 'scale rules'."

    assert _covered(messages, text) == ["c2"]


def test_a_tool_called_after_the_record_still_ends_an_account() -> None:
    messages = _history(
        _search(0, "scale rules", tool="search_a"),
        _search(1, "storage mounts", tool="search_a"),
        _search(2, "health probes", tool="lookup"),
    )
    text = "search_a returned an overview. lookup returned 'scale rules'."

    assert _covered(messages, text, slice(0, 2)) == []


def test_an_account_does_not_run_from_one_record_into_the_next() -> None:
    messages = _history(_search(0, "scale rules"), _search(1, "storage mounts"))
    messages.insert(2, build_record_message(f"{_TOOL} returned an overview."))
    annotate_message_groups(messages)

    assert _covered(messages, "The storage section says scale rules apply per revision.") == []


def test_accounts_in_two_records_count_towards_a_call_made_twice() -> None:
    messages = _history(_search(0, "scale rules"), _search(1, "scale rules"))
    messages.insert(2, build_record_message(_cite("scale rules")))
    annotate_message_groups(messages)

    assert _covered(messages, _cite("scale rules")) == ["c0", "c1"]


def test_an_account_of_a_call_held_elsewhere_is_not_one_of_a_candidate() -> None:
    messages = _history(
        _search(0, "scale rules examples"), _search(1, "scale rules"), _search(2, "health probes")
    )
    for message in messages[2:4]:
        set_preserved(message, preserved=True, reason="test")

    assert _covered(messages, _cite("scale rules examples")) == []


def test_a_call_with_two_arguments_is_not_passed_over_for_one_its_query_contains() -> None:
    messages = _history(
        _search(0, "scale rules"),
        _search(1, "scale rules examples", filter="storage mounts"),
    )
    text = f"{_TOOL} for 'scale rules examples' with filter 'storage mounts' returned an overview."

    assert _covered(messages, text) == ["c1"]


def test_an_account_quoting_two_calls_cites_neither() -> None:
    messages = _history(_search(0, "scale rules"), _search(1, "storage mounts"))

    assert _covered(messages, f"{_TOOL} for 'scale rules' and 'storage mounts' did.") == []


def test_records_returned_together_are_read_one_by_one() -> None:
    first = f"{RECORD_MARKER} {_TOOL} returned an overview."
    second = f"{RECORD_MARKER} The storage section says scale rules apply per revision."
    batched = Message(
        role="tool",
        contents=[
            Content.from_function_result(call_id="recall0", result=first),
            Content.from_function_result(call_id="recall1", result=second),
        ],
    )

    assert _record_texts(batched, None) == [first, second]


def test_a_record_placed_before_a_longer_query_does_not_cover_the_shorter() -> None:
    messages = _history(
        _search(0, "scale rules"),
        _search(1, "storage mounts"),
        _search(2, "health probes"),
        _search(3, "scale rules examples", result="Limit ACA-104857 applies. " + _PROSE * 8),
    )
    text = _cite("health probes") + " " + _cite("scale rules examples")
    assert _covered(messages, text) == ["c2"]

    messages.insert(8, build_record_message(text))
    annotate_message_groups(messages)
    anchor = find_record_index(messages)
    assert anchor == 8
    _half(messages)._drop_before(messages, anchor)

    dropped = {
        message.message_id
        for message in messages
        if message.additional_properties.get(EXCLUDED_KEY, False)
    }
    assert dropped == {"c2", "r2"}


def test_a_call_made_again_behind_the_record_does_not_uncover_the_one_in_front() -> None:
    messages = _history(_search(0, "scale rules"), _search(1, "scale rules"))

    assert _covered(messages, _cite("scale rules"), slice(0, 1)) == ["c0"]


def test_arguments_longer_than_a_record_request_shows_are_not_read_as_phrases() -> None:
    assert _argument_phrases({"query": "scale rules"}) == (("scale", "rules"),)
    assert _argument_phrases({"top": 5}) == ()
    assert _argument_phrases({"path": "a.md", "content": "word " * CALL_ARGUMENTS_CHARS}) is None
    fits = "a" * (CALL_ARGUMENTS_CHARS - 2)
    assert _argument_phrases({"query": fits}) is None
    assert _argument_phrases(json.dumps({"query": fits})) is None
    assert _argument_phrases('{"query": "scale') is None


def test_a_longer_query_quoted_without_its_other_argument_does_not_cite_the_shorter() -> None:
    messages = _history(
        _search(0, "scale rules"),
        _search(1, "scale rules examples", filter="storage mounts"),
    )

    assert _covered(messages, _cite("scale rules examples")) == []


def test_a_tool_with_a_call_too_long_to_read_is_left_to_the_name_count() -> None:
    long = "scale rules examples " + "word " * CALL_ARGUMENTS_CHARS
    messages = _history(_search(0, "scale rules"), _search(1, "storage mounts"), _search(2, long))

    assert _covered(messages, f"{_TOOL} for '{long}' returned an overview.") == []
    assert _covered(messages, _cite("scale rules")) == []


def test_an_assignment_among_the_arguments_is_quoted_whole() -> None:
    messages = _history(_search(0, "tenant=alpha"), _search(1, "storage mounts"))

    assert _covered(messages, f"{_TOOL} for 'alpha' returned an overview.") == []
    assert _covered(messages, f"{_TOOL} for 'tenant=alpha' returned an overview.") == ["c0"]


def test_a_call_whose_arguments_a_pass_shortened_is_left_to_the_name_count() -> None:
    def writes() -> list[Message]:
        return _history(
            _search(0, "a.txt", tool="file_write"),
            _search(1, "b.txt", tool="file_write", content="a short note"),
        )

    text = "file_write for 'a.txt' succeeded."
    assert _covered(writes(), text) == ["c0"]

    shortened = writes()
    shortened[2].additional_properties[SUPERSEDED_ARGUMENTS_KEY] = {"0": "digest"}
    assert _covered(shortened, text) == []


def test_a_tool_with_a_call_that_has_no_phrase_is_left_to_the_name_count() -> None:
    messages = _history(_search(0, None), _search(1, "scale rules"))
    text = f"{_TOOL}(top=5, no query) returned an overview mentioning 'scale rules'."

    assert _covered(messages, text) == []


def test_calls_sharing_an_argument_are_told_apart_by_the_one_they_do_not_share() -> None:
    queries = [f"topic {name}" for name in ("scale", "storage", "probes", "ingress")]
    messages = _history(
        *(_search(i, query, repo="contoso widgets") for i, query in enumerate(queries))
    )

    def account(query: str) -> str:
        return f"{_TOOL} in 'contoso widgets' for '{query}' returned an overview."

    assert _covered(messages, " ".join(map(account, queries[1:3]))) == ["c1", "c2"]
    assert _covered(messages, f"{_TOOL} in 'contoso widgets' returned an overview.") == []


def test_a_backslash_the_call_sent_is_not_read_as_an_escape() -> None:
    messages = _history(_search(0, r"scale\nrules"), _search(1, "storage mounts"))

    assert _covered(messages, _cite("scale rules")) == []
    assert _covered(messages, _cite(r"scale\\nrules")) == ["c0"]


def test_two_arguments_quoted_apart_are_not_one_longer_query() -> None:
    messages = _history(
        _search(0, "scale rules examples"),
        _search(1, "scale rules", filter="examples"),
    )

    assert _covered(messages, f"{_TOOL} for 'scale rules', 'examples' returned a page.") == ["c1"]
    assert _covered(messages, _cite("scale rules examples")) == ["c0"]


def test_a_tools_name_inside_a_quoted_argument_is_not_a_mention_of_it() -> None:
    for query in ("status scale rules", "scale rules status examples"):
        messages = _history(
            _search(0, query),
            _search(1, "storage mounts"),
            _search(2, "deploy", tool="status"),
        )

        assert _covered(messages, _cite(query), slice(0, 2)) == ["c0"]


def test_a_tools_name_that_is_also_a_whole_argument_is_still_a_mention() -> None:
    messages = _history(
        _search(0, "scale rules", tool="search_a"),
        _search(1, "storage mounts", tool="search_a"),
        _search(2, "status", tool="status"),
    )
    text = "search_a returned an overview. status returned 'scale rules'."

    assert _covered(messages, text, slice(0, 2)) == []


def test_a_name_quoted_in_an_argument_too_long_to_cite_is_not_a_mention() -> None:
    messages = _history(
        _search(0, "scale rules", tool="search_a"),
        _search(1, "storage mounts", tool="search_a"),
        _search(2, "search_a scale rules", tool="status", content="x " * CALL_ARGUMENTS_CHARS),
    )
    text = "status for 'search_a scale rules' returned an overview."

    assert _covered(messages, text, slice(0, 2)) == []


def test_a_mention_and_the_word_after_it_are_not_a_quoted_argument() -> None:
    messages = _history(
        _search(0, "scale rules", tool="search_a"),
        _search(1, "storage mounts", tool="search_a"),
        _search(2, "status returned", tool="status"),
    )
    text = "search_a returned an overview. status returned 'scale rules'."

    assert _covered(messages, text, slice(0, 2)) == []


def test_a_name_opening_a_quotation_too_long_to_know_earns_no_account() -> None:
    query = "search_a scale rules " + "word " * 90
    assert len(query) > CALL_ARGUMENTS_CHARS
    messages = _history(
        _search(0, "scale rules", tool="search_a"),
        _search(1, "storage mounts", tool="search_a"),
        _search(2, query, tool="status"),
    )

    assert _covered(messages, f"status for '{query}' returned a page.", slice(0, 2)) == []


def test_a_quoted_name_that_some_call_was_made_with_earns_no_account() -> None:
    messages = _history(
        _search(0, "status", tool="search_a"),
        _search(1, "scale rules", tool="status"),
        _search(2, "storage mounts", tool="status"),
    )
    text = "search_a for 'status' returned an overview of 'scale rules'."

    assert _covered(messages, text, slice(1, 3)) == []


def test_a_tools_name_set_in_quotation_marks_is_still_a_mention() -> None:
    messages = _history(_search(0, "scale rules"), _search(1, "storage mounts"))

    assert _covered(messages, f"`{_TOOL}` for 'scale rules' returned a page.") == ["c0"]


def test_typographic_quotation_marks_quote_an_argument_as_plain_ones_do() -> None:
    messages = _history(_search(0, "scale rules"), _search(1, "storage mounts"))

    assert _covered(messages, f"{_TOOL} for \u201cscale rules\u201d returned a page.") == ["c0"]
    assert _covered(messages, f"{_TOOL} for \u2018scale rules\u2019 returned a page.") == ["c0"]
