"""Tests for the superseded-resource strategy, standalone and inside the composition (#3031)."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import replace
from functools import partial, update_wrapper
from typing import Any

import pytest
from agent_framework import (
    AgentSession,
    CharacterEstimatorTokenizer,
    ChatResponse,
    Content,
    FileAccessProvider,
    InMemoryAgentFileStore,
    Message,
    SessionContext,
)
from agent_framework._compaction import (
    EXCLUDED_KEY,
    GROUP_ANNOTATION_KEY,
    GROUP_TOKEN_COUNT_KEY,
    annotate_message_groups,
    annotate_token_counts,
    included_token_count,
)

from maf_compaction import (
    MAF_FILE_ACCESS_TOOLS,
    SUPERSEDED_ARGUMENT_TEMPLATE,
    SUPERSEDED_RESULT_TEMPLATE,
    SUPERSEDED_RESULTS_KEY,
    ChainDecisions,
    CompactionBudgetExceeded,
    ResourceTool,
    SupersededResourceCompactionStrategy,
    ToolResultAnchoredSummarizationCompactionStrategy,
    ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
    UserTurnAnchoredSummarizationCompactionStrategy,
    is_superseded_stand_in,
    maf_file_access_resources_read,
    maf_file_access_succeeded,
    set_preserved,
)

pytestmark = pytest.mark.anyio

TOKENIZER = CharacterEstimatorTokenizer()
READ = "file_access_read"
READ_LINES = "file_access_read_lines"
WRITE = "file_access_write"
REPLACE = "file_access_replace"
REPLACE_LINES = "file_access_replace_lines"
DELETE = "file_access_delete"
BODY = "value=" + "v" * 400
OMIT_TOOLS = tuple(replace(tool, omit_content_args=True) for tool in MAF_FILE_ACCESS_TOOLS)


def _call(call_id: str, name: str, arguments: Any) -> Message:
    return Message(
        role="assistant",
        contents=[Content.from_function_call(call_id=call_id, name=name, arguments=arguments)],
        message_id=f"call-{call_id}",
    )


def _result(call_id: str, text: str) -> Message:
    return Message(
        role="tool",
        contents=[Content.from_function_result(call_id=call_id, result=text)],
        message_id=f"result-{call_id}",
    )


def _exchange(call_id: str, name: str, arguments: Any, text: str) -> list[Message]:
    return [_call(call_id, name, arguments), _result(call_id, text)]


def _read(call_id: str, file_name: str = "a.txt", body: str = BODY) -> list[Message]:
    return _exchange(call_id, READ, {"file_name": file_name}, body)


def _slice(call_id: str, file_name: str = "a.txt") -> list[Message]:
    arguments = {"file_name": file_name, "start_line": 1, "end_line": 2}
    return _exchange(call_id, READ_LINES, arguments, "1\t" + BODY)


def _write(call_id: str, file_name: str = "a.txt", *, ok: bool = True) -> list[Message]:
    arguments = {"file_name": file_name, "content": BODY, "overwrite": True}
    text = f"File '{file_name}' written." if ok else f"Could not write file '{file_name}': no."
    return _exchange(call_id, WRITE, arguments, text)


def _replace(call_id: str, file_name: str = "a.txt") -> list[Message]:
    arguments = {"file_name": file_name, "old_string": "v" * 200, "new_string": "w" * 200}
    return _exchange(call_id, REPLACE, arguments, f"Replaced 1 occurrence(s) in '{file_name}'.")


def _strategy(**kwargs: Any) -> SupersededResourceCompactionStrategy:
    kwargs.setdefault("succeeded", maf_file_access_succeeded)
    return SupersededResourceCompactionStrategy(OMIT_TOOLS, **kwargs)


def _result_of(messages: list[Message], call_id: str) -> Content:
    return next(
        content
        for message in messages
        for content in message.contents
        if content.type == "function_result" and content.call_id == call_id
    )


def _arguments_of(messages: list[Message], call_id: str) -> dict[str, Any]:
    arguments = next(
        content.arguments
        for message in messages
        for content in message.contents
        if content.type == "function_call" and content.call_id == call_id
    )
    return json.loads(arguments) if isinstance(arguments, str) else dict(arguments or {})


def _stale(messages: list[Message], call_id: str, by: str) -> bool:
    content = _result_of(messages, call_id)
    text = SUPERSEDED_RESULT_TEMPLATE.format(call_id=by)
    return content.result == text and [item.text for item in content.items or []] == [text]


async def test_read_write_read_keeps_only_the_newest_copy() -> None:
    messages = [*_read("r1"), *_write("w1"), *_read("r2")]
    strategy = _strategy()
    assert await strategy(messages)
    assert _stale(messages, "r1", by="w1")
    assert "content" not in _arguments_of(messages, "w1")
    assert _arguments_of(messages, "w1")["file_name"] == "a.txt"
    assert _result_of(messages, "r2").result == BODY
    assert strategy.resource_results_shortened == 1
    assert strategy.resource_arguments_shortened == 1
    assert strategy.resource_chars_reclaimed > 0


async def test_a_slice_after_an_edit_supersedes_nothing_and_earlier_slices_go() -> None:
    messages = [*_read("r1"), *_slice("s1"), *_replace("e1"), *_slice("s2")]
    assert await _strategy()(messages)
    # The whole read is the newest whole copy, the base the edit applies to.
    assert _result_of(messages, "r1").result == BODY
    assert _stale(messages, "s1", by="e1")
    assert _result_of(messages, "s2").result.startswith("1\t")
    assert _arguments_of(messages, "e1")["new_string"] == "w" * 200


async def test_a_later_whole_read_retires_a_stale_whole_read_and_the_edit_arguments() -> None:
    messages = [*_read("r1"), *_replace("e1"), *_read("r2")]
    assert await _strategy()(messages)
    assert _stale(messages, "r1", by="e1")
    arguments = _arguments_of(messages, "e1")
    assert arguments == {"file_name": "a.txt"}
    assert _result_of(messages, "r2").result == BODY


async def test_write_content_is_superseded_by_a_later_write() -> None:
    messages = [*_write("w1"), *_write("w2")]
    assert await _strategy()(messages)
    assert "content" not in _arguments_of(messages, "w1")
    # The newest whole copy is the second write's body.
    assert _arguments_of(messages, "w2")["content"] == BODY


@pytest.mark.parametrize("as_string", [False, True])
async def test_file_preset_preserves_required_arguments_verbatim(as_string: bool) -> None:
    history = [*_read("r0"), *_write("w1"), *_replace("e1"), *_read("r2")]
    calls = [c for m in history for c in m.contents if c.type == "function_call"]
    if as_string:
        for call in calls:
            call.arguments = json.dumps(call.arguments, indent=2)
    original = deepcopy([c.arguments for c in calls])
    strategy = SupersededResourceCompactionStrategy(
        MAF_FILE_ACCESS_TOOLS, succeeded=maf_file_access_succeeded
    )
    assert await strategy(history)
    assert _stale(history, "r0", by="w1")
    assert [c.arguments for c in calls] == original
    assert strategy.resource_arguments_shortened == 0


def test_legacy_argument_edits_replay_the_exact_signed_prefix() -> None:
    original = [*_write("w1"), *_read("r2")]
    digest = "3e406fc61972309d35912198a5d7b9605421ad7db148de59156d4c91b5aee1b8"
    key = json.dumps(["arguments", "call-w1", 0, "w1", digest])
    restored = SupersededResourceCompactionStrategy(
        MAF_FILE_ACCESS_TOOLS, succeeded=maf_file_access_succeeded
    )
    restored.restore_session_state({"accepted_edits": [[key, "r2"]]})
    original.append(_reasoning("signed"))
    assert restored.apply(original)
    assert _arguments_of(original, "w1")["content"] == SUPERSEDED_ARGUMENT_TEMPLATE.format(
        call_id="r2"
    )


@pytest.mark.parametrize("template", [SUPERSEDED_ARGUMENT_TEMPLATE, SUPERSEDED_RESULT_TEMPLATE])
def test_host_guard_matches_only_an_entire_notice(template: str) -> None:
    marker = template.format(call_id="call-12_3")
    assert is_superseded_stand_in(marker)
    for ordinary in [None, 42, [marker], "", f"literal {marker}", marker + "\n", marker + marker]:
        assert not is_superseded_stand_in(ordinary)
    assert not is_superseded_stand_in(template.format(call_id=""))


async def test_the_newest_whole_copy_is_never_shortened() -> None:
    messages = [*_write("w1"), *_replace("e1")]
    assert not await _strategy()(messages)
    assert _arguments_of(messages, "w1")["content"] == BODY


async def test_a_delete_lets_the_last_copy_go() -> None:
    messages = [
        *_read("r1"),
        *_exchange("d1", DELETE, {"file_name": "a.txt"}, "File 'a.txt' deleted."),
    ]
    assert await _strategy()(messages)
    assert _stale(messages, "r1", by="d1")


async def test_a_failed_write_supersedes_nothing() -> None:
    messages = [*_read("r1"), *_write("w1", ok=False), *_read("r0", file_name="b.txt")]
    before = deepcopy(messages)
    assert not await _strategy()(messages)
    assert [m.to_dict() for m in messages] == [m.to_dict() for m in before]


async def test_a_failed_write_body_still_goes_once_a_whole_read_follows() -> None:
    messages = [*_write("w1", ok=False), *_read("r1")]
    assert await _strategy()(messages)
    assert "content" not in _arguments_of(messages, "w1")


async def test_disjoint_partial_edits_keep_both_arguments() -> None:
    first = {"file_name": "a.txt", "old_string": "v" * 200, "new_string": "w" * 200}
    second = {"file_name": "a.txt", "old_string": "x" * 200, "new_string": "y" * 200}
    done = "Replaced 1 occurrence(s) in 'a.txt'."
    messages = [
        *_read("r1"),
        *_exchange("e1", REPLACE, first, done),
        *_exchange("e2", REPLACE, second, done),
    ]
    assert not await _strategy()(messages)
    assert _arguments_of(messages, "e1") == first
    assert _arguments_of(messages, "e2") == second
    assert _result_of(messages, "r1").result == BODY


async def test_a_failed_read_is_no_copy() -> None:
    failure = "Could not read file 'a.txt': " + "denied " * 80
    messages = [*_write("w1"), *_exchange("r1", READ, {"file_name": "a.txt"}, failure)]
    assert not await _strategy()(messages)
    assert _arguments_of(messages, "w1")["content"] == BODY
    # Nor is it shortened when a later change supersedes the file.
    messages += _write("w2")
    assert await _strategy()(messages)
    assert _result_of(messages, "r1").result == failure
    assert _arguments_of(messages, "w2")["content"] == BODY


async def test_without_a_success_hook_a_read_supersedes_nothing() -> None:
    messages = [*_write("w1"), *_read("r1")]
    assert not await SupersededResourceCompactionStrategy(MAF_FILE_ACCESS_TOOLS)(messages)
    assert _arguments_of(messages, "w1")["content"] == BODY


async def test_without_a_success_hook_no_change_supersedes() -> None:
    messages = [*_read("r1"), *_write("w1")]
    strategy = SupersededResourceCompactionStrategy(MAF_FILE_ACCESS_TOOLS)
    assert not await strategy(messages)
    assert _result_of(messages, "r1").result == BODY


async def test_untracked_tools_are_untouched() -> None:
    messages = [
        *_exchange("x1", "fetch", {"file_name": "a.txt"}, BODY),
        *_write("w1"),
    ]
    before = deepcopy(messages)
    assert not await _strategy()(messages)
    assert [m.to_dict() for m in messages] == [m.to_dict() for m in before]


async def test_a_resource_key_of_none_is_not_tracked_and_keys_normalise() -> None:
    def key(tool: str, argument: str, value: Any) -> str | None:
        return None if value == "skip.txt" else str(value).lower()

    messages = [
        *_read("r1", file_name="skip.txt"),
        *_write("w1", file_name="skip.txt"),
        *_read("r2", file_name="B.TXT"),
        *_write("w2", file_name="b.txt"),
    ]
    succeeded = lambda tool, arguments, text: tool == READ or text.endswith("written.")  # noqa: E731
    assert await _strategy(resource_key=key, succeeded=succeeded)(messages)
    assert _result_of(messages, "r1").result == BODY
    assert _stale(messages, "r2", by="w2")


@pytest.mark.parametrize("as_string", [True, False])
async def test_arguments_keep_their_form(as_string: bool) -> None:
    arguments = {"file_name": "a.txt", "content": BODY, "overwrite": True}
    messages = [
        *_exchange(
            "w1",
            WRITE,
            json.dumps(arguments) if as_string else arguments,
            "File 'a.txt' written.",
        ),
        *_write("w2"),
    ]
    assert await _strategy()(messages)
    call = messages[0].contents[0]
    assert isinstance(call.arguments, str) is as_string
    assert call.call_id == "w1" and call.name == WRITE
    rewritten = _arguments_of(messages, "w1")
    assert rewritten["overwrite"] is True and rewritten["file_name"] == "a.txt"


def _minified_write(call_id: str, content: str, extra: str = "") -> list[Message]:
    arguments = f'{{"file_name":"a.txt","content":"{content}","overwrite":true{extra}}}'
    return _exchange(call_id, WRITE, arguments, "File 'a.txt' written.")


async def test_a_string_argument_is_replaced_only_when_the_whole_string_shrinks() -> None:
    # Expanding the other numbers costs more bytes than dropping the content field saves.
    messages = [*_minified_write("w1", "c", ',"n":[1E5,1E5,1E5,1E5]'), *_write("w2")]
    original = messages[0].contents[0].arguments
    strategy = _strategy()
    assert not await strategy(messages)
    assert messages[0].contents[0].arguments == original
    assert strategy.resource_arguments_shortened == 0
    assert strategy.resource_chars_reclaimed == 0


async def test_a_string_argument_reports_what_its_string_lost() -> None:
    messages = [*_minified_write("w1", BODY), *_write("w2")]
    original = str(messages[0].contents[0].arguments)
    strategy = _strategy()
    assert await strategy(messages)
    rewritten = str(messages[0].contents[0].arguments)
    assert len(rewritten) < len(original)
    assert strategy.resource_chars_reclaimed == len(original) - len(rewritten)
    assert strategy.resource_arguments_shortened == 1
    assert "content" not in json.loads(rewritten)


async def test_many_writes_to_one_resource_retire_each_copy_once() -> None:
    writes = 40
    messages = [m for index in range(writes) for m in _write(f"w{index}")]
    strategy = _strategy()
    assert await strategy(messages)
    for index in range(writes - 1):
        assert "content" not in _arguments_of(messages, f"w{index}")
    assert _arguments_of(messages, f"w{writes - 1}")["content"] == BODY
    # Each earlier write is superseded once, by the next, and never visited again.
    assert strategy._copies_visited == writes - 1  # pyright: ignore[reportPrivateUsage]


async def test_items_and_result_are_both_rewritten_and_labels_kept() -> None:
    messages = [*_read("r1"), *_write("w1")]
    items = _result_of(messages, "r1").items
    assert items is not None
    item = items[0]
    item.additional_properties["security_label"] = {"integrity": "untrusted"}
    assert await _strategy()(messages)
    content = _result_of(messages, "r1")
    assert _stale(messages, "r1", by="w1")
    assert content.items is not None
    assert content.items[0].additional_properties["security_label"] == {"integrity": "untrusted"}


async def test_a_media_result_and_a_preserved_message_are_left_alone() -> None:
    messages = [
        *_read("r1"),
        *_read("r2", file_name="b.txt"),
        *_write("w1"),
        *_write("w2", "b.txt"),
    ]
    _result_of(messages, "r1").items = [
        Content.from_uri("https://example.com/a.png", media_type="image/png")
    ]
    set_preserved(messages[3], preserved=True, reason="test")
    assert not await _strategy()(messages)


async def test_text_items_with_differing_labels_are_left_alone() -> None:
    messages = [*_read("r1"), *_write("w1")]
    trusted, untrusted = Content.from_text(BODY), Content.from_text(BODY)
    trusted.additional_properties["security_label"] = {"integrity": "trusted"}
    untrusted.additional_properties["security_label"] = {"integrity": "untrusted"}
    _result_of(messages, "r1").items = [trusted, untrusted]
    assert not await _strategy()(messages)


async def test_a_second_pass_changes_nothing() -> None:
    messages = [*_read("r1"), *_slice("s1"), *_replace("e1"), *_write("w1"), *_read("r2")]
    strategy = _strategy()
    assert await strategy(messages)
    once = [m.to_dict() for m in messages]
    counts = (strategy.resource_results_shortened, strategy.resource_arguments_shortened)
    assert not await strategy(messages)
    assert [m.to_dict() for m in messages] == once
    assert counts == (strategy.resource_results_shortened, strategy.resource_arguments_shortened)


async def test_excluded_messages_are_not_read_and_token_counts_are_dropped() -> None:
    messages = [*_read("r1"), *_write("w1"), *_read("r2")]
    for message in messages[4:]:
        message.additional_properties[EXCLUDED_KEY] = True
    annotate_message_groups(messages)
    annotate_token_counts(messages, tokenizer=TOKENIZER)
    assert await _strategy()(messages)
    # Without r2 the write's body is the newest copy, and r1's count is stale.
    assert _arguments_of(messages, "w1")["content"] == BODY
    assert GROUP_TOKEN_COUNT_KEY not in messages[1].additional_properties[GROUP_ANNOTATION_KEY]


def test_specs_are_validated() -> None:
    with pytest.raises(ValueError, match="read or change"):
        ResourceTool("noop")
    with pytest.raises(ValueError, match="changes nothing"):
        ResourceTool("odd", reads=("f",), content_args=("c",))
    with pytest.raises(ValueError, match="unique"):
        SupersededResourceCompactionStrategy([ResourceTool("a", reads=("f",))] * 2)
    with pytest.raises(ValueError, match="resource identity"):
        ResourceTool("write", changes=("path",), content_args=("path",), omit_content_args=True)


@pytest.mark.parametrize(
    ("tool", "arguments", "entries", "expected"),
    [
        ("file_access_grep", {"directory": "src"}, [{"file_name": "src/a"}] * 2, ("src/a",)),
        ("file_access_ls", {"directory": "src/"}, [{"name": "a", "type": "file"}], ("src/a",)),
        ("file_access_ls", {}, [{"name": "a", "type": "file"}], ("a",)),
        (
            "file_access_ls",
            {},
            [{"name": "a", "type": "file"}, {"name": "b", "type": "directory"}],
            None,
        ),
        ("file_access_grep", {}, [{"file_name": "a"}, {"snippet": "unknown"}], None),
        ("file_access_ls", {}, [], ()),
        ("other", {}, [{"file_name": "a"}], None),
    ],
)
def test_provider_results_require_complete_file_coverage(
    tool: str, arguments: Any, entries: Any, expected: Any
) -> None:
    assert maf_file_access_resources_read(tool, arguments, json.dumps(entries)) == expected
    assert maf_file_access_resources_read(tool, arguments, "Could not read the store.") is None


def _batch_changed(tool: str, arguments: Any, text: str) -> set[str] | None:
    return (
        {path for path, status in json.loads(text).items() if status == "updated"}
        if tool == "batch"
        else None
    )


async def test_preset_tracks_files_reported_by_the_framework_provider() -> None:
    store = InMemoryAgentFileStore()
    name = "src/" + "sample" * 20 + ".txt"
    await store.write(name, BODY)
    provider = FileAccessProvider(store)
    context = SessionContext(input_messages=[])
    await provider.before_run(agent=None, session=AgentSession(), context=context, state={})
    tools = {tool.name: tool for tool in context.tools}
    messages = []
    for tool, args in [
        ("file_access_ls", {"directory": "src"}),
        ("file_access_grep", {"directory": "src", "regex_pattern": "value"}),
    ]:
        result = await tools[tool].invoke(arguments=args)
        messages.extend(
            [
                _call(tool, tool, args),
                Message(
                    role="tool",
                    contents=[Content.from_function_result(call_id=tool, result=result)],
                    message_id=tool,
                ),
            ]
        )
    messages.extend(_replace("edit", name))
    strategy = _strategy(resources_read=maf_file_access_resources_read)
    assert strategy.apply(messages)
    assert all(_stale(messages, tool, by="edit") for tool in ("file_access_ls", "file_access_grep"))


def test_read_and_change_hooks_can_each_report_an_empty_set() -> None:
    strategy = SupersededResourceCompactionStrategy(
        (),
        resources_read=lambda tool, args, text: {"a"} if tool == "search" else set(),
        resources_changed=lambda tool, args, text: {"a"} if tool == "batch" else set(),
    )
    messages = [*_exchange("r", "search", {}, BODY), *_exchange("w", "batch", {}, BODY)]
    assert strategy.apply(messages) and _stale(messages, "r", by="w")
    assert _result_of(messages, "w").result == BODY


def test_search_survives_until_every_match_changes_and_replays_against_its_source() -> None:
    text = json.dumps([{"file_name": name, "snippet": BODY} for name in ("a.txt", "b.txt")])
    messages = [
        *_exchange("s", "file_access_grep", {"regex_pattern": "value"}, text),
        *_exchange("c", "batch", {}, '{"a.txt":"updated","b.txt":"identical"}'),
    ]
    strategy = _strategy(
        resources_read=maf_file_access_resources_read, resources_changed=_batch_changed
    )
    assert not strategy.apply(messages)
    messages += _replace("b", "b.txt")
    originals = deepcopy(messages)
    assert strategy.apply(messages) and _stale(messages, "s", by="b")
    assert (
        strategy.resource_read_hook_results_shortened,
        strategy.resource_change_hook_results_shortened,
    ) == (1, 1)
    assert not strategy.apply(messages)
    restored = _strategy(
        resources_read=maf_file_access_resources_read, resources_changed=_batch_changed
    )
    restored.restore_session_state(strategy.session_state())
    altered = [
        *_exchange("s", "file_access_grep", {"regex_pattern": "value"}, text + " "),
        *originals[2:4],
    ]
    assert not restored.apply(altered)
    replay = originals[:2]
    assert restored.apply(replay) and _stale(replay, "s", by="b")
    assert (
        restored.resource_read_hook_results_shortened,
        restored.resource_change_hook_results_shortened,
    ) == (0, 0)


def test_a_reported_read_is_a_slice_even_for_a_whole_read_spec() -> None:
    strategy = _strategy(
        resources_read=lambda tool, args, text: ["a.txt"] if tool == READ else None
    )
    messages = [*_write("w"), *_read("r"), *_replace("c")]
    assert strategy.apply(messages)
    assert _stale(messages, "r", by="c")
    assert _arguments_of(messages, "w")["content"] == BODY
    assert not strategy.apply(messages)


@pytest.mark.parametrize("whole", [False, True])
def test_reported_changes_use_the_spec_and_bypass_the_call_verdict(whole: bool) -> None:
    def succeeded(tool: str, args: Any, text: str) -> bool:
        assert tool != "batch"
        return maf_file_access_succeeded(tool, args, text)

    strategy = SupersededResourceCompactionStrategy(
        (*OMIT_TOOLS, ResourceTool("batch", changes=("paths",), whole=whole)),
        succeeded=succeeded,
        resources_changed=_batch_changed,
    )
    messages = [
        *_write("w"),
        *_slice("a"),
        *_slice("b", "b.txt"),
        *_exchange(
            "c", "batch", {"paths": ["a.txt", "b.txt"]}, '{"a.txt":"updated","b.txt":"skipped"}'
        ),
    ]
    assert strategy.apply(messages)
    assert _stale(messages, "a", by="c") and not _stale(messages, "b", by="c")
    assert ("content" not in _arguments_of(messages, "w")) == whole


@pytest.mark.parametrize(
    "invalid", ["text", b"bytes", {"a.txt": 1}, [1, "a.txt"], 42, None, ValueError()]
)
def test_invalid_result_hooks_fall_back_to_the_spec(invalid: Any) -> None:
    def hook(tool: str, args: Any, text: str) -> Any:
        if isinstance(invalid, Exception):
            raise invalid
        return invalid

    messages = [*_read("r"), *_write("w")]
    strategy = _strategy(resources_read=hook, resources_changed=hook)
    assert strategy.apply(messages) and _stale(messages, "r", by="w")
    assert not strategy.resource_read_hook_results_shortened
    assert not strategy.resource_change_hook_results_shortened


def test_an_empty_change_report_overrides_even_a_successful_declared_write() -> None:
    def changed(tool: str, args: Any, text: str) -> tuple[()] | None:
        assert "content" not in args
        return () if tool == WRITE else None

    messages = [*_slice("r"), *_write("w")]
    assert not _strategy(resources_changed=changed).apply(messages)


@pytest.mark.parametrize("setting", ["resources_read", "resources_changed"])
def test_result_hooks_enable_the_stage_and_bind_its_configuration(setting: str) -> None:
    def build(path: str) -> Any:
        return lambda tool, args, text: [path]

    def fingerprint(hook: Any) -> str | None:
        return _composed(**{setting: hook}).configuration_fingerprint()

    first = fingerprint(build("a"))
    assert first is not None and first == fingerprint(build("a"))
    assert first != fingerprint(build("b")) and first != _composed().configuration_fingerprint()
    assert fingerprint(_ClassHoldingAClient()) is None


@pytest.mark.parametrize(
    ("tool", "text", "expected"),
    [
        (WRITE, "File 'a.txt' written.", True),
        (WRITE, "File 'a.txt' already exists. To replace it, write again.", False),
        (WRITE, "Could not write file 'a.txt': denied", False),
        (DELETE, "File 'a.txt' deleted.", True),
        (DELETE, "File 'a.txt' not found.", False),
        (REPLACE, "Replaced 3 occurrence(s) in 'a.txt'.", True),
        (REPLACE, "Could not replace in file 'a.txt': old_string not found", False),
        (REPLACE_LINES, "Replaced 2 line(s) in 'a.txt'.", True),
        (REPLACE_LINES, "Replaced 0 line(s) in 'a.txt'.", False),
        (REPLACE, "Replaced 1 occurrence(s) in 'b.txt'.", False),
        (READ, "anything", True),
        (READ, "File 'a.txt' not found.", False),
        (READ, "Could not read file 'a.txt': denied", False),
        (READ, "Error: Tool call invocation was rejected by user.", False),
        (READ_LINES, "1\tline", True),
        (READ_LINES, "Could not read lines from file 'a.txt': bad range", False),
        (READ_LINES, "File 'a.txt' not found.", False),
    ],
)
def test_the_file_access_success_hook(tool: str, text: str, expected: bool) -> None:
    assert maf_file_access_succeeded(tool, {"file_name": "a.txt"}, text) is expected


# --- the composed integration ------------------------------------------------------------

CEILING = 2_000


class _Summarizer:
    async def get_response(self, messages: list[Message], **kwargs: Any) -> ChatResponse:
        return ChatResponse(messages=[Message(role="assistant", contents=["summary"])])


def _composed(**kwargs: Any) -> ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy:
    return ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy(
        tokenizer=TOKENIZER,
        tool_results=ToolResultAnchoredSummarizationCompactionStrategy(
            max_input_tokens=CEILING, tokenizer=TOKENIZER
        ),
        user_turns=UserTurnAnchoredSummarizationCompactionStrategy(
            max_input_tokens=CEILING,
            tokenizer=TOKENIZER,
            client=_Summarizer(),
            max_summary_input_tokens=100_000,
        ),
        **kwargs,
    )


def _on(
    *, tools: tuple[ResourceTool, ...] = OMIT_TOOLS, **kwargs: Any
) -> ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy:
    return _composed(
        resource_tools=tools,
        resource_succeeded=maf_file_access_succeeded,
        **kwargs,
    )


def _file_conversation(*, large: bool = True) -> list[Message]:
    return [
        Message(role="system", contents=["You edit files."], message_id="sys"),
        Message(role="user", contents=["Edit a.txt."], message_id="u0"),
        *_read("r1", body="value=" + "v" * (3_000 if large else 400)),
        *_write("w1"),
        *_read("r2"),
        Message(role="assistant", contents=["Done."], message_id="a0"),
    ]


def _size(messages: list[Message]) -> int:
    annotate_message_groups(messages)
    annotate_token_counts(messages, tokenizer=TOKENIZER, force_retokenize=True)
    return included_token_count(messages)


async def test_off_by_default_the_composition_is_unchanged() -> None:
    plain, configured = _composed(), _composed(resource_tools=())
    first, second = _file_conversation(), _file_conversation()
    assert await plain(first) == await configured(second)
    assert [m.to_dict() for m in first] == [m.to_dict() for m in second]
    assert plain.configuration_fingerprint() == configured.configuration_fingerprint()
    assert plain.session_state() == configured.session_state()
    assert "resources_latched" not in plain.decision_state().to_dict()
    assert configured.resource_results_shortened == 0


async def test_below_the_trigger_the_stage_does_nothing() -> None:
    strategy = _on()
    messages = _file_conversation(large=False)
    assert _size(deepcopy(messages)) < int(CEILING * strategy.tool_results.trigger_fraction)
    await strategy(messages)
    assert _result_of(messages, "r1").result.startswith("value=")
    assert not strategy.resources_latched
    assert strategy.resource_results_shortened == 0


@pytest.mark.parametrize("tools,omits", [(MAF_FILE_ACCESS_TOOLS, False), (OMIT_TOOLS, True)])
async def test_over_the_trigger_it_runs_first_and_the_record_phase_sees_the_shorter_prompt(
    tools: tuple[ResourceTool, ...], omits: bool
) -> None:
    strategy = _on(tools=tools)
    messages = _file_conversation()
    seen: list[int] = []
    original = strategy.tool_results.compact_against

    async def spy(history: list[Message], **kwargs: Any) -> bool:
        seen.append(kwargs["prompt_tokens"])
        return await original(history, **kwargs)

    strategy.tool_results.compact_against = spy  # type: ignore[method-assign]
    entry = _size(deepcopy(messages))
    assert entry > int(CEILING * strategy.tool_results.trigger_fraction)
    assert await strategy(messages)
    assert _stale(messages, "r1", by="w1")
    assert strategy.resources_latched
    assert seen and seen[0] < entry
    assert seen[0] == _size(deepcopy(messages))
    assert strategy.resource_results_shortened == 1
    assert strategy.resource_arguments_shortened == int(omits)
    if omits:
        assert "content" not in _arguments_of(messages, "w1")
    else:
        assert _arguments_of(messages, "w1")["content"] == BODY


async def test_the_latch_holds_under_the_trigger_and_survives_a_restore() -> None:
    strategy = _on()
    await strategy(_file_conversation())
    assert strategy.resources_latched
    small = [*_read("q1", body=BODY), *_write("q2"), *_read("q3")]
    assert await strategy(small)
    assert _stale(small, "q1", by="q2")
    state = strategy.session_state()
    assert state["decisions"]["resources_latched"] is True
    restored = _on()
    restored.restore_session_state(state)
    assert restored.resources_latched
    again = [*_read("q1", body=BODY), *_write("q2"), *_read("q3")]
    assert await restored(again)
    assert _stale(again, "q1", by="q2")
    decisions = ChainDecisions.from_dict(state["decisions"])
    assert decisions.resources_latched
    assert ChainDecisions.from_dict(decisions.to_dict()) == decisions


def test_the_fingerprint_names_the_stage_when_on() -> None:
    assert _on().configuration_fingerprint() != _composed().configuration_fingerprint()
    assert _on().configuration_fingerprint() == _on().configuration_fingerprint()


def _keyed(prefix: str, tool: str, argument: str, value: Any) -> str | None:
    return f"{prefix}{value}" if isinstance(value, str) else None


class _Succeeded:
    def __call__(self, tool: str, arguments: Any, text: str) -> bool:
        return maf_file_access_succeeded(tool, arguments, text)


def test_partial_and_instance_hooks_are_fingerprinted() -> None:
    def build(prefix: str) -> ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy:
        return _composed(
            resource_tools=MAF_FILE_ACCESS_TOOLS,
            resource_key=partial(_keyed, prefix),
            resource_succeeded=_Succeeded(),
        )

    first = build("a/").configuration_fingerprint()
    assert isinstance(first, str)
    assert first == build("a/").configuration_fingerprint()
    assert first != build("b/").configuration_fingerprint(), "the bound argument counts"
    assert build("a/").persisted_view_binding("earlier", "current") is not None


class _Key:
    def __init__(self, fold: bool, helper: object = None) -> None:
        self.fold = fold
        self.helper = helper

    def __call__(self, tool: str, argument: str, value: Any) -> str | None:
        return value.casefold() if self.fold and isinstance(value, str) else value


class _SlottedKey:
    __slots__ = ("fold",)

    def __init__(self, fold: bool) -> None:
        self.fold = fold

    def __call__(self, tool: str, argument: str, value: Any) -> str | None:
        return value


def _keyed_by(key: Any) -> ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy:
    return _composed(
        resource_tools=MAF_FILE_ACCESS_TOOLS,
        resource_key=key,
        resource_succeeded=maf_file_access_succeeded,
    )


def test_a_hook_instance_is_fingerprinted_by_its_state() -> None:
    folding = _keyed_by(_Key(True)).configuration_fingerprint()
    assert isinstance(folding, str)
    assert folding == _keyed_by(_Key(True)).configuration_fingerprint()
    assert folding != _keyed_by(_Key(False)).configuration_fingerprint()
    slotted = _keyed_by(_SlottedKey(True)).configuration_fingerprint()
    assert isinstance(slotted, str)
    assert slotted != _keyed_by(_SlottedKey(False)).configuration_fingerprint()


def test_a_hook_instance_holding_an_object_declines_persisted_views() -> None:
    strategy = _keyed_by(_Key(True, helper=object()))
    assert strategy.configuration_fingerprint() is None
    assert strategy.persisted_view_binding("earlier", "current") is None


async def test_a_change_whose_result_looks_like_a_stand_in_must_pass_the_hook() -> None:
    tools = (
        ResourceTool(READ, reads=("file_name",)),
        ResourceTool("put", changes=("file_name",), content_args=("content",)),
    )
    looks_done = SUPERSEDED_RESULT_TEMPLATE.format(call_id="anything")
    messages = [
        *_read("r1"),
        *_exchange("p1", "put", {"file_name": "a.txt", "content": BODY}, looks_done),
    ]
    rejecting = SupersededResourceCompactionStrategy(
        tools, succeeded=lambda tool, arguments, text: tool == READ
    )
    assert not await rejecting(messages)
    assert _result_of(messages, "r1").result == BODY


async def test_text_items_with_other_metadata_are_left_alone() -> None:
    from agent_framework import Annotation

    for marked in ("annotations", "raw_representation"):
        messages = [*_read("r1"), *_write("w1")]
        item = Content.from_text(BODY)
        if marked == "annotations":
            item.annotations = [Annotation(type="citation", title="source")]
        else:
            item.raw_representation = {"provider": "text"}
        _result_of(messages, "r1").items = [item]
        before = deepcopy(messages[1].to_dict())
        assert not await _strategy()(messages), marked
        assert messages[1].to_dict() == before, marked


class _PrivateKey:
    __slots__ = ("__fold",)

    def __init__(self, fold: bool) -> None:
        self.__fold = fold

    def __call__(self, tool: str, argument: str, value: Any) -> str | None:
        return value.casefold() if self.__fold and isinstance(value, str) else value


def test_a_private_slot_is_read_under_its_mangled_name() -> None:
    folding = _keyed_by(_PrivateKey(True)).configuration_fingerprint()
    assert isinstance(folding, str)
    assert folding == _keyed_by(_PrivateKey(True)).configuration_fingerprint()
    assert folding != _keyed_by(_PrivateKey(False)).configuration_fingerprint()


def _reads_unless_stand_in(tool: str, arguments: Any, text: str) -> bool:
    if tool in (READ, READ_LINES):
        return not text.startswith("[Out of date")
    return maf_file_access_succeeded(tool, arguments, text)


async def test_a_read_that_only_looks_like_a_stand_in_must_pass_the_hook() -> None:
    looks_stale = SUPERSEDED_RESULT_TEMPLATE.format(call_id="elsewhere")
    messages = [*_write("w1"), *_read("r1", body=looks_stale)]
    strategy = _strategy(succeeded=_reads_unless_stand_in)
    assert not await strategy(messages)
    assert _arguments_of(messages, "w1")["content"] == BODY


async def test_a_real_stand_in_replays_after_a_round_trip() -> None:
    messages = [*_write("w1"), *_read("read_one"), *_write("w2")]
    strategy = _strategy(succeeded=_reads_unless_stand_in)
    assert await strategy(messages)
    assert _stale(messages, "read_one", by="w2")
    stored = [Message.from_dict(message.to_dict()) for message in messages]
    assert stored[3].additional_properties[SUPERSEDED_RESULTS_KEY] == ["0:read_one"]
    once = [message.to_dict() for message in stored]
    assert not await strategy(stored)
    assert [message.to_dict() for message in stored] == once


def _reasoning(message_id: str) -> Message:
    return Message(
        role="assistant",
        contents=[Content.from_text_reasoning(text="thinking", protected_data="signed")],
        message_id=message_id,
    )


async def test_nothing_at_or_before_retained_reasoning_is_rewritten() -> None:
    before = [*_read("r1"), _reasoning("think"), *_write("w1")]
    assert not await _strategy()(before)
    assert _result_of(before, "r1").result == BODY
    after = [_reasoning("think"), *_read("r1"), *_write("w1")]
    assert await _strategy()(after)
    assert _stale(after, "r1", by="w1")


async def test_the_composed_stage_respects_reasoning_once_latched_and_below_budget() -> None:
    strategy = _on()
    strategy.restore_decisions(replace(strategy.decision_state(), resources_latched=True))
    messages = [*_read("q1"), _reasoning("think"), *_write("q2")]
    await strategy(messages)
    assert _result_of(messages, "q1").result == BODY
    assert strategy.resource_results_shortened == 0


async def test_an_edit_made_before_the_reasoning_is_put_back_on_the_stored_history() -> None:
    strategy = _on()
    strategy.restore_decisions(replace(strategy.decision_state(), resources_latched=True))
    original = [*_read("q1"), *_write("q2")]
    first = deepcopy(original)
    await strategy(first)
    assert _stale(first, "q1", by="q2")
    # The model then reasons over the shortened prefix; the host stores the originals.
    stored = [*deepcopy(original), _reasoning("think")]
    restored = _on()
    restored.restore_session_state(strategy.session_state())
    await restored(stored)
    assert _stale(stored, "q1", by="q2"), "the prefix the reasoning was generated on"
    fresh = [*deepcopy(original), _reasoning("think")]
    latched = _on()
    latched.restore_decisions(replace(latched.decision_state(), resources_latched=True))
    await latched(fresh)
    assert _result_of(fresh, "q1").result == BODY, "with no accepted edit, nothing before it"


def _occurrence(message_id: str, call_id: str, file_name: str) -> list[Message]:
    return [
        Message(
            role="assistant",
            contents=[
                Content.from_function_call(
                    call_id=call_id, name=READ, arguments={"file_name": file_name}
                )
            ],
            message_id=f"{message_id}-call",
        ),
        Message(
            role="tool",
            contents=[Content.from_function_result(call_id=call_id, result=BODY)],
            message_id=f"{message_id}-result",
        ),
    ]


async def test_a_reused_call_id_replays_only_the_occurrence_that_was_superseded() -> None:
    strategy = _strategy()
    first = [*_occurrence("ra", "call_0", "a.txt"), *_write("w1", "a.txt")]
    assert await strategy(deepcopy(first))
    later = [
        *deepcopy(first),
        *_occurrence("rb", "call_0", "b.txt"),
        _reasoning("think"),
        *_write("w2", "b.txt"),
    ]
    await strategy(later)
    results = [c for m in later for c in m.contents if c.type == "function_result"]
    assert results[0].result == SUPERSEDED_RESULT_TEMPLATE.format(call_id="w1")
    assert results[2].result == BODY, "the other resource's read sits before the reasoning"


async def test_an_ambiguous_occurrence_replays_nothing() -> None:
    strategy = _strategy()
    first = [*_occurrence("ra", "call_0", "a.txt"), *_write("w1", "a.txt")]
    assert await strategy(deepcopy(first))
    # The host's history now holds two messages under one id, with one call id and one text.
    twice = [
        *deepcopy(first[:2]),
        *deepcopy(first[:2]),
        _reasoning("think"),
        *_write("w1", "a.txt"),
    ]
    await strategy(twice)
    results = [c for m in twice for c in m.contents if c.type == "function_result"]
    assert results[0].result == BODY and results[1].result == BODY


async def test_an_accepted_edit_returns_after_its_superseder_is_excluded() -> None:
    strategy = _strategy()
    original = [*_read("r1"), *_write("w1")]
    assert await strategy(deepcopy(original))
    stored = [*deepcopy(original), _reasoning("think")]
    for message in stored[2:4]:
        message.additional_properties[EXCLUDED_KEY] = True
    assert await strategy(stored)
    assert _stale(stored, "r1", by="w1")


async def test_the_standalone_strategy_carries_its_accepted_edits_in_session_state() -> None:
    strategy = _strategy()
    original = [*_read("r1"), *_write("w1")]
    assert await strategy(deepcopy(original))
    state = json.loads(json.dumps(strategy.session_state()))
    rebuilt = _strategy()
    rebuilt.restore_session_state(state)
    assert rebuilt.accepted_edits == strategy.accepted_edits
    stored = [*deepcopy(original), _reasoning("think")]
    assert await rebuilt(stored)
    assert _stale(stored, "r1", by="w1")


async def test_an_edit_no_pass_could_put_back_is_not_made_while_reasoning_is_guarded() -> None:
    from maf_compaction._toolsummary import (  # pyright: ignore[reportPrivateUsage]
        _reasoning_prefix_yields_to_budget,  # pyright: ignore[reportPrivateUsage]
    )

    original = [*_read("r1"), *_write("w1")]
    for message in original:
        message.message_id = None
    guarded = deepcopy(original)
    assert not await _strategy()(guarded)
    assert not _stale(guarded, "r1", by="w1")
    unguarded = deepcopy(original)
    with _reasoning_prefix_yields_to_budget():
        assert await _strategy()(unguarded)
    assert _stale(unguarded, "r1", by="w1")


async def test_an_accepted_edit_is_final_so_replay_rebuilds_the_last_prefix_sent() -> None:
    strategy = _strategy()
    history = [*_write("w1"), *_write("w2-longer-call-id")]
    sent = deepcopy(history)
    assert await strategy(sent)
    for message in sent[2:4]:
        message.additional_properties[EXCLUDED_KEY] = True
    sent += _read("r9")
    await strategy(sent)
    last_sent = _arguments_of(sent, "w1")
    stored = deepcopy(history)
    for message in stored[2:4]:
        message.additional_properties[EXCLUDED_KEY] = True
    stored += [*_read("r9"), _reasoning("think")]
    await strategy(stored)
    assert _arguments_of(stored, "w1") == last_sent


class _Policy:
    def __init__(self, fold: bool) -> None:
        self.fold = fold

    def key(self, tool: str, argument: str, value: Any) -> str | None:
        return value.casefold() if self.fold and isinstance(value, str) else value


def _policy_key(policy: _Policy, tool: str, argument: str, value: Any) -> str | None:
    return policy.key(tool, argument, value)


def test_a_bound_method_hook_is_fingerprinted_by_its_receiver_state() -> None:
    folding = _keyed_by(_Policy(True).key).configuration_fingerprint()
    assert isinstance(folding, str)
    assert folding == _keyed_by(_Policy(True).key).configuration_fingerprint()
    assert folding != _keyed_by(_Policy(False).key).configuration_fingerprint()


def test_a_partial_binding_an_object_is_fingerprinted_by_its_state() -> None:
    folding = _keyed_by(partial(_policy_key, _Policy(True))).configuration_fingerprint()
    assert isinstance(folding, str)
    assert folding == _keyed_by(partial(_policy_key, _Policy(True))).configuration_fingerprint()
    assert folding != _keyed_by(partial(_policy_key, _Policy(False))).configuration_fingerprint()


def test_a_partial_binding_an_unrepresentable_object_declines_persisted_views() -> None:
    policy = _Policy(True)
    policy.helper = object()  # type: ignore[attr-defined]
    strategy = _keyed_by(partial(_policy_key, policy))
    assert strategy.configuration_fingerprint() is None
    assert strategy.persisted_view_binding("earlier", "current") is None


def _parallel(
    *calls: tuple[str, str, dict[str, Any]], results: list[tuple[str, str]]
) -> list[Message]:
    """One assistant message issuing ``calls`` at once, then their results in ``results`` order."""
    issued = Message(
        role="assistant",
        contents=[
            Content.from_function_call(call_id=call_id, name=name, arguments=arguments)
            for call_id, name, arguments in calls
        ],
        message_id="parallel",
    )
    return [issued, *(_result(call_id, text) for call_id, text in results)]


async def test_a_read_answered_after_a_parallel_write_supersedes_nothing() -> None:
    old = "value=" + "o" * 400
    messages = _parallel(
        ("r1", READ, {"file_name": "a.txt"}),
        ("w1", WRITE, {"file_name": "a.txt", "content": BODY, "overwrite": True}),
        results=[("w1", "File 'a.txt' written."), ("r1", old)],
    )
    assert not await _strategy()(messages)
    assert _arguments_of(messages, "w1")["content"] == BODY
    assert _result_of(messages, "r1").result == old


async def test_two_parallel_writes_of_one_file_both_keep_their_content() -> None:
    other = "value=" + "x" * 400
    messages = _parallel(
        ("w1", WRITE, {"file_name": "a.txt", "content": BODY, "overwrite": True}),
        ("w2", WRITE, {"file_name": "a.txt", "content": other, "overwrite": True}),
        results=[("w1", "File 'a.txt' written."), ("w2", "File 'a.txt' written.")],
    )
    assert not await _strategy()(messages)
    assert _arguments_of(messages, "w1")["content"] == BODY
    assert _arguments_of(messages, "w2")["content"] == other
    # A read issued once both had answered still supersedes both.
    messages += _read("r2")
    assert await _strategy()(messages)
    assert "content" not in _arguments_of(messages, "w1")
    assert "content" not in _arguments_of(messages, "w2")


def _plain_key(tool: str, argument: str, value: Any) -> str | None:
    return value if isinstance(value, str) else None


class _WrappedKey:
    def __init__(self, fold: bool) -> None:
        update_wrapper(self, _plain_key)
        self.fold = fold

    def __call__(self, tool: str, argument: str, value: Any) -> str | None:
        key = _plain_key(tool, argument, value)
        return key.casefold() if self.fold and key is not None else key


def test_a_wrapped_hook_instance_is_fingerprinted_by_its_state() -> None:
    assert getattr(_WrappedKey(True), "__qualname__", None) == _plain_key.__qualname__
    folding = _keyed_by(_WrappedKey(True)).configuration_fingerprint()
    assert isinstance(folding, str)
    assert folding == _keyed_by(_WrappedKey(True)).configuration_fingerprint()
    assert folding != _keyed_by(_WrappedKey(False)).configuration_fingerprint()


def _folding_key(fold: bool) -> Any:
    def key(tool: str, argument: str, value: Any, *, fold: bool = fold) -> str | None:
        return value.casefold() if fold and isinstance(value, str) else value

    return key


def test_a_hook_is_fingerprinted_by_its_keyword_only_defaults() -> None:
    folding = _keyed_by(_folding_key(True)).configuration_fingerprint()
    assert isinstance(folding, str)
    assert folding == _keyed_by(_folding_key(True)).configuration_fingerprint()
    assert folding != _keyed_by(_folding_key(False)).configuration_fingerprint()


_PAIR_READ = "read_pair"
_PAIR_WRITE = "write_pair"
_PAIR_TOOLS = (
    *MAF_FILE_ACCESS_TOOLS,
    ResourceTool(_PAIR_READ, reads=("first", "second")),
    ResourceTool(
        _PAIR_WRITE, changes=("first", "second"), content_args=("content",), omit_content_args=True
    ),
)


def _first_only(tool: str, argument: str, value: Any) -> str | None:
    return None if argument == "second" else value


def _pair_succeeded(tool: str, arguments: Any, text: str) -> bool:
    if tool in (_PAIR_READ, _PAIR_WRITE):
        return True
    return maf_file_access_succeeded(tool, arguments, text)


def _pair_strategy() -> SupersededResourceCompactionStrategy:
    return SupersededResourceCompactionStrategy(
        _PAIR_TOOLS, resource_key=_first_only, succeeded=_pair_succeeded
    )


async def test_a_result_holding_an_untracked_resource_is_never_shortened() -> None:
    write = {"file_name": "a.txt", "content": BODY, "overwrite": True}
    messages = [
        *_exchange("p1", _PAIR_READ, {"first": "a.txt", "second": "b.txt"}, BODY + BODY),
        *_exchange("w1", WRITE, write, "File 'a.txt' written."),
    ]
    await _pair_strategy()(messages)
    assert _result_of(messages, "p1").result == BODY + BODY


async def test_content_holding_an_untracked_resource_is_never_shortened() -> None:
    pair = {"first": "a.txt", "second": "b.txt", "content": BODY}
    write = {"file_name": "a.txt", "content": BODY, "overwrite": True}
    messages = [
        *_exchange("p1", _PAIR_WRITE, pair, "ok"),
        *_exchange("w1", WRITE, write, "File 'a.txt' written."),
    ]
    await _pair_strategy()(messages)
    assert _arguments_of(messages, "p1")["content"] == BODY


async def test_a_tracked_pair_is_still_shortened_once_both_change() -> None:
    write_a = {"file_name": "a.txt", "content": BODY, "overwrite": True}
    write_b = {"file_name": "b.txt", "content": BODY, "overwrite": True}
    messages = [
        *_exchange("p1", _PAIR_READ, {"first": "a.txt", "second": "b.txt"}, BODY + BODY),
        *_exchange("w1", WRITE, write_a, "File 'a.txt' written."),
        *_exchange("w2", WRITE, write_b, "File 'b.txt' written."),
    ]
    strategy = SupersededResourceCompactionStrategy(_PAIR_TOOLS, succeeded=_pair_succeeded)
    assert await strategy(messages)
    assert _stale(messages, "p1", by="w2")


async def test_a_result_that_leaves_a_resource_to_its_default_is_never_shortened() -> None:
    write = {"file_name": "a.txt", "content": BODY, "overwrite": True}
    messages = [
        *_exchange("p1", _PAIR_READ, {"first": "a.txt"}, BODY + BODY),
        *_exchange("w1", WRITE, write, "File 'a.txt' written."),
    ]
    strategy = SupersededResourceCompactionStrategy(_PAIR_TOOLS, succeeded=_pair_succeeded)
    await strategy(messages)
    assert _result_of(messages, "p1").result == BODY + BODY


async def test_a_stored_history_pass_reports_the_view_moved_when_the_stage_edits() -> None:
    strategy = _on()
    messages = _file_conversation()
    bound = strategy.view_decisions_digest()
    changed, carried = await strategy.compact_stored(messages, bound=bound)
    assert changed and strategy.resources_latched and strategy.resource_results_shortened
    assert carried
    assert strategy.view_decisions_digest() != bound


def _call_upper(self: Any, tool: str, argument: str, value: Any) -> str | None:
    return value.upper() if isinstance(value, str) else None


def _call_lower(self: Any, tool: str, argument: str, value: Any) -> str | None:
    return value.lower() if isinstance(value, str) else None


def test_two_hook_classes_of_one_name_differ_by_what_they_call() -> None:
    upper = type("SameKey", (), {"__call__": _call_upper})()
    lower = type("SameKey", (), {"__call__": _call_lower})()
    assert type(upper).__qualname__ == type(lower).__qualname__
    by_upper = _keyed_by(upper).configuration_fingerprint()
    assert isinstance(by_upper, str)
    assert by_upper != _keyed_by(lower).configuration_fingerprint()


async def test_a_preserved_result_a_newer_copy_releases_is_still_never_shortened() -> None:
    from maf_compaction._preserve import PRESERVED_KEY, superseding

    messages = [*_read("r1"), *_write("w1"), *_read("r2")]
    held, newer = messages[1], messages[5]
    for message in (held, newer):
        message.additional_properties[PRESERVED_KEY] = True

    def state_key(message: Message) -> str | None:
        return "a.txt" if message in (held, newer) else None

    with superseding(messages, state_key):
        await _strategy()(messages)
    assert _result_of(messages, "r1").result == BODY


class _StateKeyWithClient:
    def __init__(self) -> None:
        self.client = object()

    def __call__(self, message: Message) -> str | None:
        return None


def test_a_supersede_key_object_keeps_the_fingerprint_it_had_before_resource_hooks() -> None:
    strategy = _composed(supersede_key=_StateKeyWithClient())
    fingerprint = strategy.configuration_fingerprint()
    assert isinstance(fingerprint, str)
    assert fingerprint == _composed(supersede_key=_StateKeyWithClient()).configuration_fingerprint()


def _state_key_capturing(table: dict[str, str]) -> Any:
    def key(message: Message) -> str | None:
        return table.get("state")

    return key


def test_settings_other_than_resource_hooks_keep_their_fingerprint_across_the_upgrade() -> None:
    held = _composed(supersede_key=_state_key_capturing({"state": "a"}))
    other = _composed(supersede_key=_state_key_capturing({}))
    assert isinstance(held.configuration_fingerprint(), str)
    assert held.configuration_fingerprint() == other.configuration_fingerprint()


async def test_a_result_of_an_untracked_tool_is_never_keyed() -> None:
    strategy = _strategy()
    messages = [*_exchange("x1", "search_web", {"query": "q"}, BODY), *_read("r1"), *_write("w1")]
    keyed = [owner.content.call_id for owner, _ in strategy._occurrences(messages)]  # pyright: ignore[reportPrivateUsage]
    assert "x1" not in keyed and "r1" in keyed


async def test_a_mark_covers_only_the_result_it_was_made_on() -> None:
    stand_in_text = SUPERSEDED_RESULT_TEMPLATE.format(call_id="w9")
    batched_calls = Message(
        role="assistant",
        contents=[
            Content.from_function_call(
                call_id="call_0", name=READ, arguments={"file_name": "a.txt"}, id="x1"
            ),
            Content.from_function_call(
                call_id="call_0", name=READ, arguments={"file_name": "b.txt"}, id="x2"
            ),
        ],
        message_id="batched-calls",
    )
    batched_results = Message(
        role="tool",
        contents=[
            Content.from_function_result(call_id="call_0", result=BODY, id="x1"),
            Content.from_function_result(call_id="call_0", result=stand_in_text, id="x2"),
        ],
        message_id="batched-results",
    )
    messages = [*_write("w0", "b.txt"), batched_calls, batched_results, *_write("w1", "a.txt")]
    strategy = _strategy(succeeded=_reads_unless_stand_in)
    await strategy(messages)
    await strategy(messages)
    assert _arguments_of(messages, "w0")["content"] == BODY


def _renamed(messages: list[Message], call_id: str, file_name: str) -> list[Message]:
    edited = deepcopy(messages)
    for message in edited:
        for content in message.contents:
            if content.type == "function_call" and content.call_id == call_id:
                arguments = _arguments_of(edited, call_id)
                arguments["file_name"] = file_name
                content.arguments = arguments
    return edited


async def test_a_write_whose_resource_the_history_changed_is_not_replayed() -> None:
    strategy = _strategy()
    original = [*_write("w1"), *_write("w2")]
    assert await strategy(deepcopy(original))
    edited = _renamed(original, "w1", "b.txt")
    await strategy(edited)
    assert _arguments_of(edited, "w1")["content"] == BODY


async def test_a_read_whose_resource_the_history_changed_is_not_replayed() -> None:
    strategy = _strategy()
    original = [*_read("r1"), *_write("w1")]
    assert await strategy(deepcopy(original))
    edited = _renamed(original, "r1", "b.txt")
    await strategy(edited)
    assert _result_of(edited, "r1").result == BODY


class _ClassPolicy:
    fold = True
    aliases = {"a": "b"}

    def __call__(self, tool: str, argument: str, value: Any) -> str | None:
        return value.casefold() if self.fold and isinstance(value, str) else value

    @classmethod
    def key(cls, tool: str, argument: str, value: Any) -> str | None:
        return value.casefold() if cls.fold and isinstance(value, str) else value


def test_a_hook_instance_is_fingerprinted_by_its_class_settings_too() -> None:
    try:
        folding = _keyed_by(_ClassPolicy()).configuration_fingerprint()
        assert isinstance(folding, str)
        _ClassPolicy.fold = False
        assert _keyed_by(_ClassPolicy()).configuration_fingerprint() != folding
    finally:
        _ClassPolicy.fold = True


def test_a_classmethod_hook_is_fingerprinted_by_its_class_settings() -> None:
    try:
        folding = _keyed_by(_ClassPolicy.key).configuration_fingerprint()
        assert isinstance(folding, str)
        assert folding == _keyed_by(_ClassPolicy.key).configuration_fingerprint()
        _ClassPolicy.fold = False
        assert _keyed_by(_ClassPolicy.key).configuration_fingerprint() != folding
    finally:
        _ClassPolicy.fold = True


class _AliasPolicy:
    aliases: dict[str, str] = {"a.txt": "b.txt"}

    def __call__(self, tool: str, argument: str, value: Any) -> str | None:
        return self.aliases.get(value, value) if isinstance(value, str) else value

    @classmethod
    def key(cls, tool: str, argument: str, value: Any) -> str | None:
        return cls.aliases.get(value, value) if isinstance(value, str) else value


def test_a_class_alias_map_counts_in_the_fingerprint() -> None:
    try:
        aliased = _keyed_by(_AliasPolicy()).configuration_fingerprint()
        aliased_method = _keyed_by(_AliasPolicy.key).configuration_fingerprint()
        assert isinstance(aliased, str) and isinstance(aliased_method, str)
        _AliasPolicy.aliases = {}
        assert _keyed_by(_AliasPolicy()).configuration_fingerprint() != aliased
        assert _keyed_by(_AliasPolicy.key).configuration_fingerprint() != aliased_method
    finally:
        _AliasPolicy.aliases = {"a.txt": "b.txt"}


class _InstanceAliases:
    def __init__(self, aliases: dict[str, str]) -> None:
        self.aliases = aliases

    def __call__(self, tool: str, argument: str, value: Any) -> str | None:
        return self.aliases.get(value, value) if isinstance(value, str) else value


def test_an_instance_alias_map_is_fingerprinted_rather_than_declined() -> None:
    aliased = _keyed_by(_InstanceAliases({"a.txt": "b.txt"})).configuration_fingerprint()
    assert isinstance(aliased, str)
    assert aliased == _keyed_by(_InstanceAliases({"a.txt": "b.txt"})).configuration_fingerprint()
    assert aliased != _keyed_by(_InstanceAliases({})).configuration_fingerprint()


class _ClassHoldingAClient:
    client = object()

    def __call__(self, tool: str, argument: str, value: Any) -> str | None:
        return value if isinstance(value, str) else None


def test_class_data_that_cannot_be_represented_declines_persisted_views() -> None:
    strategy = _keyed_by(_ClassHoldingAClient())
    assert strategy.configuration_fingerprint() is None
    assert strategy.persisted_view_binding("earlier", "current") is None


def _reasoned_run(rounds: int = 4) -> list[Message]:
    messages = [Message(role="user", contents=["Edit a.txt."], message_id="u0")]
    for number in range(rounds):
        for call_id, exchange in ((f"r{number}", _read), (f"w{number}", _write)):
            call, result = exchange(call_id)
            call.contents.insert(
                0, Content.from_text_reasoning(text="thinking", protected_data="signed")
            )
            messages += [call, result]
    return messages


def _reasoned_stack(
    ceiling: int, policy: str
) -> ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy:
    return ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy(
        tokenizer=TOKENIZER,
        tool_results=ToolResultAnchoredSummarizationCompactionStrategy(
            max_input_tokens=ceiling, tokenizer=TOKENIZER
        ),
        user_turns=UserTurnAnchoredSummarizationCompactionStrategy(
            max_input_tokens=ceiling,
            tokenizer=TOKENIZER,
            client=_Summarizer(),
            max_summary_input_tokens=100_000,
        ),
        resource_tools=OMIT_TOOLS,
        resource_succeeded=maf_file_access_succeeded,
        overflow_policy=policy,  # type: ignore[arg-type]
    )


async def test_over_budget_under_shed_the_stage_edits_across_reasoning_before_any_shed() -> None:
    messages = _reasoned_run()
    strategy = _reasoned_stack(int(_size(_reasoned_run()) * 0.8), "shed")
    await strategy(messages)
    assert strategy.resource_results_shortened and strategy.resource_arguments_shortened
    assert not any(message.additional_properties.get(EXCLUDED_KEY) for message in messages)
    assert _stale(messages, "r0", by="w0")


async def test_under_budget_or_under_raise_the_stage_stays_behind_reasoning() -> None:
    full = _size(_reasoned_run())
    under = _reasoned_stack(int(full * 1.25), "shed")
    await under(_reasoned_run())
    assert under.resources_latched and not under.resource_results_shortened
    refusing = _reasoned_stack(int(full * 0.8), "raise")
    with pytest.raises(CompactionBudgetExceeded):
        await refusing(_reasoned_run())
    assert not refusing.resource_results_shortened


async def test_an_edit_made_across_reasoning_is_put_back_once_under_budget_again() -> None:
    full = _size(_reasoned_run())
    pressed = _reasoned_stack(int(full * 0.8), "shed")
    sent = _reasoned_run()
    await pressed(sent)
    roomy = _reasoned_stack(int(full * 1.25), "shed")
    roomy.restore_session_state(json.loads(json.dumps(pressed.session_state())))
    stored = _reasoned_run()
    await roomy(stored)
    assert _stale(stored, "r0", by="w0")
    assert _result_of(stored, "r0").result == _result_of(sent, "r0").result
    assert "content" not in _arguments_of(stored, "w0")
    assert _arguments_of(stored, "w0") == _arguments_of(sent, "w0")


def _closure_key(aliases: dict[str, str]) -> Any:
    def key(tool: str, argument: str, value: Any) -> str | None:
        return aliases.get(value, value) if isinstance(value, str) else value

    return key


def _default_key(aliases: dict[str, str]) -> Any:
    def key(tool: str, argument: str, value: Any, table: dict[str, str] = aliases) -> str | None:
        return table.get(value, value) if isinstance(value, str) else value

    return key


@pytest.mark.parametrize("build", [_closure_key, _default_key])
def test_a_function_hook_is_fingerprinted_by_the_containers_it_captures(build: Any) -> None:
    aliased = _keyed_by(build({"a.txt": "b.txt"})).configuration_fingerprint()
    assert isinstance(aliased, str)
    assert aliased == _keyed_by(build({"a.txt": "b.txt"})).configuration_fingerprint()
    assert aliased != _keyed_by(build({})).configuration_fingerprint()


def test_a_function_hook_capturing_an_object_still_counts_it_by_type() -> None:
    helper = object()

    def key(tool: str, argument: str, value: Any) -> str | None:
        return value if helper and isinstance(value, str) else None

    assert isinstance(_keyed_by(key).configuration_fingerprint(), str)


async def test_the_shed_the_stage_replaces_already_changed_retained_reasonings_prefix() -> None:
    messages = _reasoned_run()
    without = _reasoned_stack(int(_size(_reasoned_run()) * 0.8), "shed")
    without._superseded = None  # pyright: ignore[reportPrivateUsage]
    await without(messages)
    shed = [i for i, m in enumerate(messages) if m.additional_properties.get(EXCLUDED_KEY)]
    assert shed
    assert any(
        index > shed[0]
        and not message.additional_properties.get(EXCLUDED_KEY)
        and any(content.type == "text_reasoning" for content in message.contents)
        for index, message in enumerate(messages)
    )


def _aliased_key(tool: str, argument: str, value: Any, *, aliases: dict[str, str]) -> str | None:
    return aliases.get(value, value) if isinstance(value, str) else value


def test_a_partial_bound_to_an_alias_map_is_fingerprinted_by_its_contents() -> None:
    def fingerprint(aliases: dict[str, str]) -> str | None:
        return _keyed_by(partial(_aliased_key, aliases=aliases)).configuration_fingerprint()

    aliased = fingerprint({"a.txt": "b.txt"})
    assert isinstance(aliased, str)
    assert aliased == fingerprint({"a.txt": "b.txt"})
    assert aliased != fingerprint({})
