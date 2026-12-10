"""Completed recall reasoning leaves atomically without editing retained reasoning's prefix."""

from __future__ import annotations

import copy
import json

import pytest
from agent_framework import Content, Message
from agent_framework._compaction import (
    EXCLUDE_REASON_KEY,
    EXCLUDED_KEY,
    GROUP_ANNOTATION_KEY,
    SUMMARIZED_BY_SUMMARY_ID_KEY,
    SUMMARY_OF_GROUP_IDS_KEY,
    SUMMARY_OF_MESSAGE_IDS_KEY,
    annotate_message_groups,
    group_messages,
    project_included_messages,
)
from stored_before import whole_record_edits
from test_record_budget import (
    _history,
    _record_pair,
    _record_size,
    _sent,
    _sent_values,
    _size,
    _strategy,
    _Summarizer,
    _tool_group,
    _values,
)

from maf_compaction import CompactionBudgetExceeded
from maf_compaction import _toolsummary as toolsummary_module
from maf_compaction._anchored import _is_marker
from maf_compaction._composed import DEFAULT_RECORD_MERGE_PROMPT, _transcript, harder_record_prompt
from maf_compaction._request import RECALL_PROMPT_KEY
from maf_compaction._toolsummary import (
    active_record_groups,
    consolidatable_record_groups,
    reshapeable_record_groups,
)
from maf_compaction._usersummary import _is_summary


def _reasoned(records: int, shape: str = "preceding") -> list[Message]:
    messages = _history(records)
    for index in reversed(range(records)):
        reasoning = Content.from_text_reasoning(text="Keep these facts.")
        reasoning.additional_properties["signature"] = f"signature-{index}"
        if shape == "preceding":
            messages.insert(
                2 + index * 2,
                Message(role="assistant", contents=[reasoning], message_id=f"think{index}"),
            )
        else:
            messages[2 + index * 2].contents.insert(0, reasoning)
    annotate_message_groups(messages)
    return messages


def _hold_later_user_edits(
    original: list[Message], messages: list[Message], *, include_records: bool = False
) -> None:
    held = {message.message_id for message in original}
    for index, message in enumerate(messages):
        if message.message_id in held or not (
            _is_summary(message)
            or _is_marker(message)
            or (include_records and toolsummary_module._is_written_record(message))
        ):
            continue
        following = next(
            (later.message_id for later in messages[index + 1 :] if later.message_id in held),
            None,
        )
        insertion = next(
            (i for i, item in enumerate(original) if item.message_id == following), len(original)
        )
        original.insert(insertion, message)
        held.add(message.message_id)


@pytest.mark.parametrize("shape", ["preceding", "co-located"])
@pytest.mark.parametrize("later_reasoning", [False, True])
def test_completed_reasoning_reshapes_losslessly_and_replays(
    shape: str, later_reasoning: bool
) -> None:
    messages = _reasoned(4, shape)
    original = copy.deepcopy(messages)
    values = _sent_values(messages)
    strategy = _strategy(_Summarizer(), budget=100_000)

    assert strategy._reshape_records(messages)
    assert strategy.records_reshaped == 4
    assert _sent_values(messages) == values
    assert not any(
        content.type in {"text_reasoning", "function_call", "function_result"}
        for message in project_included_messages(messages)
        for content in message.contents
    )
    if later_reasoning:
        later = _tool_group(20)
        later[0].contents.insert(
            0, Content.from_text_reasoning(text="Reasoned on compacted input.")
        )
        messages.extend(later)
        original.extend(copy.deepcopy(later))
    cold = _strategy(_Summarizer(), budget=100_000)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    assert cold._reshape_records(original, replay=True)
    assert cold.records_reshaped == 0
    assert _sent(original) == _sent(messages)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "operation", ["reshape", "merge", "rewrite", "reshape-merge", "merge-rewrite"]
)
@pytest.mark.parametrize("shape", ["preceding", "co-located"])
@pytest.mark.parametrize("all_flags", [False, True])
async def test_flagless_record_replacements_replay_before_retained_reasoning(
    operation: str, shape: str, all_flags: bool
) -> None:
    messages = _reasoned(1 if operation == "rewrite" else 3, shape)
    originals = {m.message_id for m in messages}
    text = " ".join(sorted(_sent_values(messages)))
    answers = iter([text + " Additional details." * 20, text])
    strategy = _strategy(_Summarizer(merge=lambda _: next(answers)), budget=100_000, cap=None)
    if operation.startswith("reshape"):
        assert strategy._reshape_records(messages)
    if operation != "reshape":
        for _ in range(2 if operation == "merge-rewrite" else 1):
            groups = consolidatable_record_groups(messages)
            assert (
                await strategy._consolidate(
                    messages,
                    groups,
                    prompt=DEFAULT_RECORD_MERGE_PROMPT,
                    transcript=_transcript(messages, groups),
                )
                == "accepted"
            )
    _retain_later_reasoning(messages)
    expected = _sent(messages)
    flagless = copy.deepcopy(messages)
    for message in flagless:
        if all_flags or message.message_id in originals:
            message.additional_properties.pop(EXCLUDED_KEY, None)
    cold = _strategy(_Summarizer(), budget=100_000, cap=None)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    assert cold._replay_record_edits(flagless)
    assert _sent(flagless) == expected
    assert _sent(messages) == expected
    assert len(flagless) == len(messages)
    assert not cold._replay_record_edits(flagless)


@pytest.mark.anyio
@pytest.mark.parametrize("operation", ["reshape", "merge", "reshape-merge", "merge-rewrite"])
@pytest.mark.parametrize(
    ("shape", "lost"),
    [
        (shape, lost)
        for shape in ("plain", "preceding", "co-located")
        for lost in ("first", "last", "call", "result", "reasoning")
        if shape != "plain" or lost != "reasoning"
    ],
)
async def test_partial_record_exclusions_replay_complete_batches(
    operation: str, lost: str, shape: str
) -> None:
    messages = _history(3) if shape == "plain" else _reasoned(3, shape)
    groups = reshapeable_record_groups(messages)
    selected = groups[-1] if lost == "last" else groups[0]
    members = messages[selected["start_index"] : selected["end_index"] + 1]
    lost_ids = {
        message.message_id
        for message in members
        if lost in {"first", "last"}
        or any(
            content.type
            == {
                "call": "function_call",
                "result": "function_result",
                "reasoning": "text_reasoning",
            }[lost]
            for content in message.contents
        )
    }
    text = " ".join(sorted(_sent_values(messages)))
    answers = iter([text + " Extra details." * 30, text])
    strategy = _strategy(_Summarizer(merge=lambda _: next(answers)), budget=100_000, cap=None)
    if operation.startswith("reshape"):
        assert strategy._reshape_records(messages)
    if operation != "reshape":
        for _ in range(2 if operation == "merge-rewrite" else 1):
            groups = consolidatable_record_groups(messages)
            assert (
                await strategy._consolidate(
                    messages,
                    groups,
                    prompt=DEFAULT_RECORD_MERGE_PROMPT,
                    transcript=_transcript(messages, groups),
                )
                == "accepted"
            )
    _retain_later_reasoning(messages)
    expected = _sent(messages)
    rebuilt = copy.deepcopy(messages)
    for message in rebuilt:
        if message.message_id in lost_ids:
            message.additional_properties.pop(EXCLUDED_KEY, None)
    annotate_message_groups(rebuilt)
    cold = _strategy(_Summarizer(), budget=100_000, cap=None)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    cold._replay_record_edits(rebuilt)
    assert _sent(rebuilt) == expected
    assert _sent(messages) == expected
    assert len(rebuilt) == len(messages)
    assert not cold._replay_record_edits(rebuilt)


@pytest.mark.anyio
@pytest.mark.parametrize("operation", ["reshape", "merge"])
@pytest.mark.parametrize("tamper", ["excluded", "preserved", "content", "identity"])
async def test_partial_record_exclusions_respect_changed_sources(
    operation: str, tamper: str
) -> None:
    from maf_compaction._preserve import set_preserved

    messages = _history(2)
    groups = reshapeable_record_groups(messages)
    revived = {
        m.message_id for m in messages[groups[0]["start_index"] : groups[0]["end_index"] + 1]
    }
    protected = messages[groups[1]["start_index"]].message_id
    text = " ".join(sorted(_sent_values(messages)))
    strategy = _strategy(_Summarizer(merge=lambda _: text), budget=100_000, cap=None)
    if operation == "reshape":
        assert strategy._reshape_records(messages)
    else:
        assert (
            await strategy._consolidate(
                messages,
                groups,
                prompt=DEFAULT_RECORD_MERGE_PROMPT,
                transcript=_transcript(messages, groups),
            )
            == "accepted"
        )
    for message in messages:
        if message.message_id in revived:
            message.additional_properties.pop(EXCLUDED_KEY, None)
        if message.message_id == protected:
            if tamper == "excluded":
                message.additional_properties[EXCLUDE_REASON_KEY] = "host"
            elif tamper == "preserved":
                set_preserved(message, preserved=True, reason="host")
            elif tamper == "content":
                message.contents[0].arguments = '{"values": "changed"}'
            else:
                message.message_id = "different-source"
    _retain_later_reasoning(messages)
    before = [m.to_dict() for m in messages]
    cold = _strategy(_Summarizer(), budget=100_000, cap=None)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    assert not cold._replay_record_edits(messages)
    assert [m.to_dict() for m in messages] == before


@pytest.mark.anyio
@pytest.mark.parametrize("forget_reason", [False, True])
@pytest.mark.parametrize("legacy", [False, True])
async def test_partial_intermediate_record_exclusions_replay_in_order(
    forget_reason: bool, legacy: bool
) -> None:
    messages = _reasoned(3)
    strategy = _strategy(
        _Summarizer(merge=lambda _: " ".join(sorted(_sent_values(messages)))),
        budget=100_000,
        cap=None,
    )
    assert strategy._reshape_records(messages)
    revived = next(m.message_id for m in messages if toolsummary_module._is_written_record(m))
    groups = consolidatable_record_groups(messages)
    assert (
        await strategy._consolidate(
            messages,
            groups,
            prompt=DEFAULT_RECORD_MERGE_PROMPT,
            transcript=_transcript(messages, groups),
        )
        == "accepted"
    )
    _retain_later_reasoning(messages)
    expected = _sent(messages)
    for message in messages:
        if message.message_id == revived:
            message.additional_properties.pop(EXCLUDED_KEY, None)
            if forget_reason:
                message.additional_properties.pop(EXCLUDE_REASON_KEY, None)
    before = [m.to_dict() for m in messages]
    state = json.loads(json.dumps(strategy.session_state()))
    if legacy:
        state["record_edits"] = whole_record_edits(state)
        for edit in state["record_edits"]:
            edit.pop("members", None)
    cold = _strategy(_Summarizer(), budget=100_000, cap=None)
    cold.restore_session_state(state)
    if legacy:
        assert not cold._replay_record_edits(messages)
        assert [m.to_dict() for m in messages] == before
    else:
        assert cold._replay_record_edits(messages)
        assert _sent(messages) == expected
        assert not cold._replay_record_edits(messages)


@pytest.mark.anyio
@pytest.mark.parametrize("operation", ["reshape-merge", "merge-rewrite"])
@pytest.mark.parametrize("position", ["before", "after"])
async def test_invalid_later_record_output_rolls_back_the_chain(
    operation: str, position: str
) -> None:
    messages = _reasoned(3)
    text = " ".join(sorted(_sent_values(messages)))
    answers = iter([text + " Extra details." * 30, text])
    strategy = _strategy(_Summarizer(merge=lambda _: next(answers)), budget=100_000, cap=None)
    if operation == "reshape-merge":
        assert strategy._reshape_records(messages)
    for _ in range(2 if operation == "merge-rewrite" else 1):
        groups = consolidatable_record_groups(messages)
        assert (
            await strategy._consolidate(
                messages,
                groups,
                prompt=DEFAULT_RECORD_MERGE_PROMPT,
                transcript=_transcript(messages, groups),
            )
            == "accepted"
        )
    final = next(
        m
        for m in messages
        if toolsummary_module._is_written_record(m)
        and not m.additional_properties.get(EXCLUDED_KEY)
    )
    for message in messages:
        message.additional_properties.pop(EXCLUDED_KEY, None)
    _retain_later_reasoning(messages)
    messages.remove(final)
    messages.insert(2 if position == "before" else len(messages), final)
    annotate_message_groups(messages)
    cold = _strategy(_Summarizer(), budget=100_000, cap=None)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    before = [m.to_dict() for m in messages]
    decisions = cold.tool_results.decision_state()
    records = cold.tool_results.records_in_conversation
    assert not cold._replay_record_edits(messages)
    assert [m.to_dict() for m in messages] == before
    assert cold.tool_results.decision_state() == decisions
    assert cold.tool_results.records_in_conversation == records


@pytest.mark.anyio
@pytest.mark.parametrize("operation", ["reshape", "merge"])
@pytest.mark.parametrize("position", ["before", "after"])
@pytest.mark.parametrize("partial", [False, True])
async def test_unrelated_pruned_record_does_not_block_replay(
    operation: str, position: str, partial: bool
) -> None:
    messages = _history(2)
    groups = reshapeable_record_groups(messages)
    originals = (
        {
            message.message_id
            for group in groups[:1]
            if partial
            for message in messages[group["start_index"] : group["end_index"] + 1]
        }
        if partial
        else {message.message_id for message in messages}
    )
    strategy = _strategy(_Summarizer(), budget=100_000, cap=None)
    if operation == "reshape":
        assert strategy._reshape_records(messages)
    else:
        assert (
            await strategy._consolidate(
                messages,
                groups,
                prompt=DEFAULT_RECORD_MERGE_PROMPT,
                transcript=_transcript(messages, groups),
            )
            == "accepted"
        )
    later = _record_pair(2) + _record_pair(3)
    later_ids = {message.message_id for message in later}
    insertion = 2 if position == "before" else len(messages) - 1
    messages[insertion:insertion] = later
    annotate_message_groups(messages)
    groups = [
        g
        for g in consolidatable_record_groups(messages)
        if messages[g["start_index"]].message_id in later_ids
    ]
    assert (
        await strategy._consolidate(
            messages,
            groups,
            prompt=DEFAULT_RECORD_MERGE_PROMPT,
            transcript=_transcript(messages, groups),
        )
        == "accepted"
    )
    messages[:] = [message for message in messages if message.message_id not in later_ids]
    _retain_later_reasoning(messages)
    expected = _sent(messages)
    retained = copy.deepcopy(messages)
    for message in messages:
        if message.message_id in originals:
            message.additional_properties.pop(EXCLUDED_KEY, None)
    annotate_message_groups(messages)
    cold = _strategy(_Summarizer(), budget=100_000, cap=None)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    assert cold._replay_record_edits(messages)
    assert _sent(messages) == expected
    assert _sent(retained) == expected
    assert len(messages) == len(retained)
    assert not cold._replay_record_edits(messages)


@pytest.mark.parametrize("timing", ["before", "after"])
@pytest.mark.parametrize("tamper", ["body", "links", "metadata", "duplicate"])
def test_edited_held_summary_outside_record_window_keeps_originals(
    timing: str, tamper: str
) -> None:
    messages = _reasoned(2)
    messages.insert(
        -1, Message("user", ["Important original facts. " * 100], message_id="outside-user")
    )
    original = copy.deepcopy(messages)
    strategy = _strategy(_Summarizer(), budget=100_000, cap=None)
    _size(messages)
    if timing == "after":
        assert strategy._reshape_records(messages)
    group = next(
        g
        for g in group_messages(messages)
        if messages[g["start_index"]].message_id == "outside-user"
    )
    strategy.user_turns._replace(messages, [group], "Saved facts.", summary_id="outside-summary")
    if timing == "before":
        assert strategy._reshape_records(messages)
    _hold_later_user_edits(original, messages)
    held = next(m for m in original if _is_summary(m))
    if tamper == "body":
        held.contents[0].text = (held.contents[0].text or "").replace(
            "Saved facts.", "Different facts."
        )
    elif tamper == "links":
        held.additional_properties[GROUP_ANNOTATION_KEY][SUMMARY_OF_MESSAGE_IDS_KEY] = [
            "other-user"
        ]
    elif tamper == "metadata":
        held.contents[0].additional_properties["provider_state"] = "changed"
    else:
        original.insert(original.index(held), copy.deepcopy(held))
    _retain_later_reasoning(original)
    cold = _strategy(_Summarizer(), budget=100_000, cap=None)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    cold._replay_record_edits(original)
    source = next(m for m in original if m.message_id == "outside-user")
    assert not source.additional_properties.get(EXCLUDED_KEY)


@pytest.mark.anyio
@pytest.mark.parametrize("operation", ["reshape", "merge"])
@pytest.mark.parametrize("part", ["function_call", "function_result", "text_reasoning"])
@pytest.mark.parametrize("public", [False, True])
@pytest.mark.parametrize("hold_output", [False, True])
async def test_rebuilt_record_sources_keep_new_host_preservation(
    operation: str, part: str, public: bool, hold_output: bool
) -> None:
    from maf_compaction._preserve import PRESERVE_REASON_KEY, is_preserved, set_preserved

    messages = _reasoned(2)
    original = copy.deepcopy(messages)
    strategy = _strategy(_Summarizer(), budget=100_000, cap=None)
    selected = (
        reshapeable_record_groups(messages)
        if operation == "reshape"
        else consolidatable_record_groups(messages)
    )[0]
    selected_ids = {
        m.message_id for m in messages[selected["start_index"] : selected["end_index"] + 1]
    }
    if operation == "reshape":
        assert strategy._reshape_records(messages)
    else:
        groups = consolidatable_record_groups(messages)
        assert (
            await strategy._consolidate(
                messages,
                groups,
                prompt=DEFAULT_RECORD_MERGE_PROMPT,
                transcript=_transcript(messages, groups),
            )
            == "accepted"
        )
    if hold_output:
        _hold_later_user_edits(original, messages, include_records=True)
    protected = next(
        m
        for m in original
        if m.message_id in selected_ids and any(c.type == part for c in m.contents)
    )
    set_preserved(protected, preserved=True, reason="host")
    protected_id = protected.message_id
    _retain_later_reasoning(original)
    before = _sent(original)
    cold = _strategy(_Summarizer(), budget=100_000, cap=None)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    if public:
        await cold(original)
    else:
        cold._replay_record_edits(original)
    protected = next(m for m in original if m.message_id == protected_id)
    assert not protected.additional_properties.get(EXCLUDED_KEY)
    assert is_preserved(protected)
    assert protected.additional_properties[PRESERVE_REASON_KEY] == "host"
    assert _sent(original) == before


@pytest.mark.parametrize("reason", [None, "host"])
def test_record_holds_keep_the_existing_preservation_owner(reason: str | None) -> None:
    from maf_compaction._preserve import PRESERVE_REASON_KEY, set_preserved

    messages = _reasoned(2)
    protected = messages[2]
    set_preserved(protected, preserved=True, reason=reason)
    toolsummary_module._preserve_records(messages)
    assert protected.additional_properties.get(PRESERVE_REASON_KEY) == reason
    assert all(
        group["start_index"] > 2 for group in reshapeable_record_groups(messages, replay=True)
    )


@pytest.mark.anyio
@pytest.mark.parametrize("timing", ["before", "after"])
@pytest.mark.parametrize("folds", [1, 2])
@pytest.mark.parametrize("keep_intermediate", [False, True])
@pytest.mark.parametrize(
    "tamper", ["body", "links", "same-size-links", "metadata", "duplicate", "excluded", "moved"]
)
async def test_invalid_owning_fold_keeps_flagless_original_facts(
    timing: str, folds: int, keep_intermediate: bool, tamper: str
) -> None:
    messages = _reasoned(2)
    messages[-1:-1] = [
        Message("user", [f"Original facts {index}. " * 100], message_id=f"outside-{index}")
        for index in range(folds + 1)
    ]
    original = copy.deepcopy(messages)
    strategy = _strategy(_Summarizer(), budget=100_000, cap=None)
    _size(messages)
    for index in range(2):
        group = next(
            g
            for g in group_messages(messages)
            if messages[g["start_index"]].message_id == f"outside-{index}"
        )
        strategy.user_turns._replace(
            messages, [group], f"Saved facts {index}. " * 40, summary_id=f"outside-summary-{index}"
        )
    if timing == "after":
        assert strategy._reshape_records(messages)
    for index in range(folds):
        if index:
            group = next(
                g
                for g in group_messages(messages)
                if messages[g["start_index"]].message_id == f"outside-{index + 1}"
            )
            strategy.user_turns._replace(
                messages,
                [group],
                f"Extra facts {index}. " * 40,
                summary_id=f"extra-summary-{index}",
            )
        assert await strategy.user_turns.fold_if_smaller(messages) == "folded"
    if timing == "before":
        assert strategy._reshape_records(messages)
    _hold_later_user_edits(
        original,
        copy.deepcopy(
            [
                m
                for m in messages
                if keep_intermediate
                or not (_is_summary(m) and m.additional_properties.get(EXCLUDED_KEY))
            ]
        ),
    )
    fold = next(
        m for m in original if _is_summary(m) and not m.additional_properties.get(EXCLUDED_KEY)
    )
    if tamper == "body":
        fold.contents[0].text = (fold.contents[0].text or "") + " Changed."
    elif tamper in {"links", "same-size-links"}:
        fold.additional_properties[GROUP_ANNOTATION_KEY][SUMMARY_OF_MESSAGE_IDS_KEY] = (
            ["other"] if tamper == "links" else ["other-0", "other-1"]
        )
    elif tamper == "metadata":
        fold.contents[0].additional_properties["provider_state"] = "changed"
    elif tamper == "duplicate":
        original.insert(original.index(fold), copy.deepcopy(fold))
    elif tamper == "excluded":
        fold.additional_properties[EXCLUDED_KEY] = True
        fold.additional_properties[EXCLUDE_REASON_KEY] = "host"
    _retain_later_reasoning(original)
    if tamper == "moved":
        original.remove(fold)
        original.append(fold)
    cold = _strategy(_Summarizer(), budget=100_000, cap=None)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    cold._replay_record_edits(original)
    assert all(
        not m.additional_properties.get(EXCLUDED_KEY)
        for m in original
        if m.message_id in {"outside-0", "outside-1"}
    )


@pytest.mark.parametrize("position", ["before", "after"])
@pytest.mark.parametrize("hold_output", [False, True])
def test_moved_prerequisite_summary_keeps_its_original_prefix(
    position: str, hold_output: bool
) -> None:
    messages = _reasoned(2)
    messages.insert(-1, Message("user", ["Original outside facts. " * 100], message_id="outside"))
    original = copy.deepcopy(messages)
    strategy = _strategy(_Summarizer(), budget=100_000, cap=None)
    _size(messages)
    group = next(
        g for g in group_messages(messages) if messages[g["start_index"]].message_id == "outside"
    )
    strategy.user_turns._replace(
        messages, [group], "Saved outside facts.", summary_id="outside-summary"
    )
    assert strategy._reshape_records(messages)
    _hold_later_user_edits(original, copy.deepcopy(messages), include_records=hold_output)
    _retain_later_reasoning(original)
    summary = next(m for m in original if m.message_id == "outside-summary")
    original.remove(summary)
    original.insert(1 if position == "before" else len(original), summary)
    annotate_message_groups(original)
    cold = _strategy(_Summarizer(), budget=100_000, cap=None)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    cold._replay_record_edits(original)
    source = next(m for m in original if m.message_id == "outside")
    assert not source.additional_properties.get(EXCLUDED_KEY)


@pytest.mark.anyio
@pytest.mark.parametrize("entrypoint", ["direct", "public"])
@pytest.mark.parametrize("branch", ["direct", "nested-leaf", "nested-branch"])
@pytest.mark.parametrize("record_timing", ["before", "after"])
@pytest.mark.parametrize("keep_intermediate", [False, True])
@pytest.mark.parametrize("hold_output", [False, True])
@pytest.mark.parametrize("move", ["before", "after", "unchanged"])
async def test_pruned_first_fold_branch_retains_surviving_prefix(
    entrypoint: str,
    branch: str,
    record_timing: str,
    keep_intermediate: bool,
    hold_output: bool,
    move: str,
) -> None:
    count = 2 if branch == "direct" else 3
    messages = _reasoned(2)
    messages[-1:-1] = [
        Message("user", [f"Original facts {index}. " * 100], message_id=f"outside-{index}")
        for index in range(count)
    ]
    original = copy.deepcopy(messages)
    strategy = _strategy(_Summarizer(), budget=100_000, cap=None)
    _size(messages)
    for index in range(count):
        group = next(
            g
            for g in group_messages(messages)
            if messages[g["start_index"]].message_id == f"outside-{index}"
        )
        strategy.user_turns._replace(
            messages, [group], f"Saved facts {index}. " * 40, summary_id=f"outside-summary-{index}"
        )
        if index == 1:
            if record_timing == "before":
                assert strategy._reshape_records(messages)
            assert await strategy.user_turns.fold_if_smaller(messages) == "folded"
    if count == 3:
        assert await strategy.user_turns.fold_if_smaller(messages) == "folded"
    if record_timing == "after":
        assert strategy._reshape_records(messages)
    _hold_later_user_edits(original, copy.deepcopy(messages), include_records=hold_output)
    pruned = {"outside-0", "outside-summary-0"}
    if count == 3:
        pruned.add("user_summary_fold_0")
    if branch == "nested-branch":
        pruned.update({"outside-1", "outside-summary-1"})
    original[:] = [
        m
        for m in original
        if m.message_id not in pruned
        and (
            keep_intermediate or not (_is_summary(m) and m.additional_properties.get(EXCLUDED_KEY))
        )
    ]
    messages[:] = [m for m in messages if m.message_id not in pruned]
    for history in (original, messages):
        _retain_later_reasoning(history)
    expected = _sent(messages)
    fold = next(
        m for m in original if _is_summary(m) and not m.additional_properties.get(EXCLUDED_KEY)
    )
    unchanged = copy.deepcopy(original)
    if move != "unchanged":
        original.remove(fold)
        original.insert(1 if move == "before" else len(original), fold)
    annotate_message_groups(original)
    cold = _strategy(_Summarizer(), budget=100_000, cap=None)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    if entrypoint == "public":
        cold.user_trigger_fraction = 1.0
        cold.tool_results.trigger_fraction = 1.0
        await cold(original)
    else:
        cold._replay_record_edits(original)
    if move == "unchanged":
        assert _sent(original) == expected
        assert not cold._replay_record_edits(original)
    else:
        assert all(
            not m.additional_properties.get(EXCLUDED_KEY)
            for m in original
            if m.message_id in {f"outside-{index}" for index in range(count)} - pruned
        )
        if entrypoint == "public":
            await cold(unchanged)
            assert _sent(unchanged) == expected


@pytest.mark.parametrize("count", [10, 40])
def test_distinct_summary_prerequisites_share_unchanged_fingerprints(
    monkeypatch: pytest.MonkeyPatch, count: int
) -> None:
    from maf_compaction._toolsummary import build_record_message

    messages = [
        build_record_message(f"Record {index}: " + "detail " * 100) for index in range(count)
    ]
    for index, message in enumerate(messages):
        message.message_id = f"record-{index}"
    messages.extend(
        Message("user", [f"Facts {index}. " * 1000], message_id=f"source-{index}")
        for index in range(count)
    )
    strategy = _strategy(_Summarizer(), budget=100_000)
    _size(messages)
    for index in range(count):
        group = next(
            g
            for g in group_messages(messages)
            if messages[g["start_index"]].message_id == f"source-{index}"
        )
        strategy.user_turns._replace(
            messages, [group], f"Summary {index}. " * 100, summary_id=f"summary-{index}"
        )
        record = consolidatable_record_groups(messages)[index]
        edit = strategy._record_edit(messages, [record], "replacement")
        assert edit is not None
        strategy._record_order.append(edit)
    for message in messages[:count]:
        message.contents[0].text = (message.contents[0].text or "") + " changed"
    original = Content.to_dict
    serializations = 0

    def counted(self, *args, **kwargs):
        nonlocal serializations
        serializations += 1
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Content, "to_dict", counted)
    assert not strategy._replay_record_edits(messages)
    assert serializations <= len(messages) * 2


@pytest.mark.anyio
@pytest.mark.parametrize("public", [False, True])
@pytest.mark.parametrize(
    "protection",
    ["summary-host", "summary-unowned", "source-host", "edited-summary", "duplicate-summary"],
)
async def test_pruned_fold_descendants_retain_external_changes(
    public: bool, protection: str
) -> None:
    from maf_compaction._preserve import PRESERVE_REASON_KEY, is_preserved, set_preserved

    messages = _reasoned(2)
    messages[-1:-1] = [
        Message("user", [f"Original facts {index}. " * 100], message_id=f"outside-{index}")
        for index in range(3)
    ]
    original = copy.deepcopy(messages)
    strategy = _strategy(_Summarizer(), budget=100_000, cap=None)
    _size(messages)
    for index in range(3):
        group = next(
            g
            for g in group_messages(messages)
            if messages[g["start_index"]].message_id == f"outside-{index}"
        )
        strategy.user_turns._replace(
            messages, [group], f"Saved facts {index}. " * 40, summary_id=f"outside-summary-{index}"
        )
        if index == 1:
            assert strategy._reshape_records(messages)
            assert await strategy.user_turns.fold_if_smaller(messages) == "folded"
    assert await strategy.user_turns.fold_if_smaller(messages) == "folded"
    _hold_later_user_edits(original, copy.deepcopy(messages))
    original[:] = [
        m
        for m in original
        if m.message_id not in {"outside-0", "outside-summary-0", "user_summary_fold_0"}
    ]
    source = next(m for m in original if m.message_id == "outside-1")
    summary = next(m for m in original if m.message_id == "outside-summary-1")
    if protection == "source-host":
        protected = source
    else:
        protected = summary
        summary.additional_properties[EXCLUDED_KEY] = False
    reason = None if protection == "summary-unowned" else "host"
    if protection == "edited-summary":
        summary.contents[0].text = (summary.contents[0].text or "") + " Changed."
    elif protection == "duplicate-summary":
        original.insert(original.index(summary), copy.deepcopy(summary))
    else:
        protected.additional_properties.pop(PRESERVE_REASON_KEY, None)
        set_preserved(protected, preserved=True, reason=reason)
    _retain_later_reasoning(original)
    cold = _strategy(_Summarizer(), budget=100_000, cap=None)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    if public:
        cold.user_trigger_fraction = 1.0
        cold.tool_results.trigger_fraction = 1.0
        await cold(original)
    else:
        cold._replay_record_edits(original)
    retained = next(m for m in original if m.message_id == protected.message_id)
    assert not retained.additional_properties.get(EXCLUDED_KEY)
    if protection in {"edited-summary", "duplicate-summary"}:
        assert not next(
            m for m in original if m.message_id == source.message_id
        ).additional_properties.get(EXCLUDED_KEY)
    else:
        assert is_preserved(retained)
        assert retained.additional_properties.get(PRESERVE_REASON_KEY) == reason


def test_deep_pruned_summary_chain_retains_placement_anchor() -> None:
    from maf_compaction._media import media_identity
    from maf_compaction._usersummary import EXCLUDE_REASON, USER_SUMMARY_MARKER, _Replacement

    strategy = _strategy(_Summarizer(), budget=100_000)
    leaf = Message("user", ["Original facts."], message_id="original")
    previous = leaf
    for index in range(1100):
        identity, text = f"summary-{index}", f"Saved facts {index}."
        strategy.user_turns._replacements[identity] = _Replacement(
            identity, text, EXCLUDE_REASON, [media_identity(previous)], [0], []
        )
        summary = Message("user", [f"{USER_SUMMARY_MARKER}\n{text}"], message_id=identity)
        summary.additional_properties[GROUP_ANNOTATION_KEY] = {
            SUMMARY_OF_MESSAGE_IDS_KEY: [previous.message_id]
        }
        previous = summary
    messages = [previous, leaf]
    annotate_message_groups(messages)
    assert not strategy.user_turns.invalid_replay_summaries(messages)


@pytest.mark.anyio
@pytest.mark.parametrize("move", ["before", "after", "unchanged"])
async def test_ordinary_fold_replay_checks_surviving_branch_placement(move: str) -> None:
    messages = _reasoned(2)
    messages[-1:-1] = [
        Message("user", [f"Original facts {index}. " * 100], message_id=f"outside-{index}")
        for index in range(2)
    ]
    strategy = _strategy(_Summarizer(), budget=100_000, cap=None)
    _size(messages)
    for index in range(2):
        group = next(
            g
            for g in group_messages(messages)
            if messages[g["start_index"]].message_id == f"outside-{index}"
        )
        strategy.user_turns._replace(
            messages, [group], f"Saved facts {index}. " * 40, summary_id=f"outside-summary-{index}"
        )
    assert await strategy.user_turns.fold_if_smaller(messages) == "folded"
    messages[:] = [m for m in messages if m.message_id not in {"outside-0", "outside-summary-0"}]
    source = next(m for m in messages if m.message_id == "outside-summary-1")
    source.additional_properties[GROUP_ANNOTATION_KEY].pop(SUMMARIZED_BY_SUMMARY_ID_KEY)
    source.additional_properties.pop(EXCLUDE_REASON_KEY)
    source.additional_properties[EXCLUDED_KEY] = False
    _retain_later_reasoning(messages)
    fold = next(m for m in messages if m.message_id == "user_summary_fold_0")
    if move != "unchanged":
        messages.remove(fold)
        messages.insert(1 if move == "before" else len(messages), fold)
    annotate_message_groups(messages)
    cold = _strategy(_Summarizer(), budget=100_000, cap=None)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    cold.user_turns.replay_summaries(messages)
    assert bool(source.additional_properties.get(EXCLUDED_KEY)) == (move == "unchanged")


@pytest.mark.anyio
@pytest.mark.parametrize("entry", ["fresh", "held", "missing", "refold", "public"])
@pytest.mark.parametrize("reason", [None, "host"])
async def test_summary_replay_and_folds_keep_host_preservation(
    entry: str, reason: str | None
) -> None:
    from maf_compaction._preserve import PRESERVE_REASON_KEY, is_preserved, set_preserved

    messages = _history(2)
    messages[-1:-1] = [
        Message("user", [f"Facts {index}. " * 100], message_id=f"outside-{index}")
        for index in range(2)
    ]
    strategy = _strategy(_Summarizer(), budget=100_000, cap=None)
    _size(messages)
    for index in range(2):
        group = next(
            g
            for g in group_messages(messages)
            if messages[g["start_index"]].message_id == f"outside-{index}"
        )
        strategy.user_turns._replace(
            messages, [group], f"Summary {index}. " * 40, summary_id=f"summary-{index}"
        )
    if entry != "fresh":
        assert await strategy.user_turns.fold_if_smaller(messages) == "folded"
        for message in messages:
            if message.message_id in {"summary-0", "summary-1"}:
                message.additional_properties.pop(EXCLUDED_KEY, None)
        if entry in {"missing", "refold", "public"}:
            messages[:] = [
                m for m in messages if not (m.message_id or "").startswith("user_summary_fold_")
            ]
    protected = next(m for m in messages if m.message_id == "summary-0")
    protected.additional_properties.pop(PRESERVE_REASON_KEY, None)
    set_preserved(protected, preserved=True, reason=reason)
    if entry == "fresh":
        assert await strategy.user_turns.fold_if_smaller(messages) == "skipped"
    elif entry == "refold":
        strategy.user_turns.refold(messages)
    elif entry == "public":
        strategy.user_trigger_fraction = 1.0
        strategy.tool_results.trigger_fraction = 1.0
        await strategy(messages)
    else:
        strategy.user_turns.replay_summaries(messages)
    assert not protected.additional_properties.get(EXCLUDED_KEY)
    assert is_preserved(protected)
    assert protected.additional_properties.get(PRESERVE_REASON_KEY) == reason


@pytest.mark.anyio
@pytest.mark.parametrize("entry", ["manual", "automatic"])
@pytest.mark.parametrize("reason", [None, "host"])
async def test_fresh_fold_rechecks_preservation_after_summary(
    entry: str, reason: str | None
) -> None:
    from maf_compaction._preserve import PRESERVE_REASON_KEY, is_preserved, set_preserved

    messages = [
        Message("user", [f"Facts {index}. " * 100], message_id=f"source-{index}")
        for index in range(2)
    ]
    summarizer = _Summarizer()
    strategy = _strategy(summarizer, budget=100_000, cap=None)
    _size(messages)
    for index in range(2):
        group = next(
            g
            for g in group_messages(messages)
            if messages[g["start_index"]].message_id == f"source-{index}"
        )
        strategy.user_turns._replace(
            messages, [group], f"Saved facts {index}. " * 40, summary_id=f"summary-{index}"
        )
    protected = next(m for m in messages if m.message_id == "summary-0")

    def hold(_body: str) -> str:
        protected.additional_properties.pop(PRESERVE_REASON_KEY, None)
        set_preserved(protected, preserved=True, reason=reason)
        return "Folded facts."

    summarizer.rewrite = hold
    before = _sent(messages)
    if entry == "manual":
        assert await strategy.user_turns.fold_if_smaller(messages) == "skipped"
    else:
        strategy.user_turns.summary_mode = "fold"
        assert not await strategy.user_turns._fold(
            messages, strategy.user_turns._observe_summaries(messages)
        )
    assert len(summarizer.requests) == 1
    assert _sent(messages) == before
    assert is_preserved(protected)
    assert protected.additional_properties.get(PRESERVE_REASON_KEY) == reason
    assert not strategy.user_turns._kept_folds


@pytest.mark.anyio
@pytest.mark.parametrize("operation", ["merge", "rewrite"])
@pytest.mark.parametrize("member", ["reasoning", "call", "result", "written"])
@pytest.mark.parametrize("reason", [None, "host"])
@pytest.mark.parametrize("answer", ["valid", "lossy"])
async def test_record_summary_rechecks_transient_preservation(
    operation: str, member: str, reason: str | None, answer: str
) -> None:
    from maf_compaction._composed import _ChainStart
    from maf_compaction._preserve import PRESERVE_REASON_KEY, is_preserved, set_preserved

    messages = _reasoned(3 if operation == "merge" else 1)
    messages[:] = [
        m
        for m in messages
        if m.message_id == "think0" or not (m.message_id or "").startswith("think")
    ]
    annotate_message_groups(messages)
    summarizer = _Summarizer()
    strategy = _strategy(summarizer, budget=100_000, share=None, cap=None)
    strategy.harder_attempts = 1
    if member == "written":
        assert strategy._reshape_records(messages)
    _size(messages)
    groups = consolidatable_record_groups(messages)
    first = messages[groups[0]["start_index"] : groups[0]["end_index"] + 1]
    kind = {"reasoning": "text_reasoning", "call": "function_call", "result": "function_result"}
    protected = (
        first[0]
        if member == "written"
        else next(m for m in first if any(c.type == kind[member] for c in m.contents))
    )
    valid = " ".join(sorted(_sent_values(messages)))

    def hold(_body: str) -> str:
        protected.additional_properties.pop(PRESERVE_REASON_KEY, None)
        set_preserved(protected, preserved=True, reason=reason)
        return valid if answer == "valid" else "No saved values."

    summarizer.merge = summarizer.rewrite = hold

    async def compact() -> bool:
        if operation == "merge":
            return await strategy._merge_records(messages)
        return await strategy._rewrite_records(messages, _ChainStart.take(messages))

    before = _sent(messages)
    assert not await compact()
    assert len(summarizer.requests) == 1
    assert _sent(messages) == before
    assert is_preserved(protected)
    assert protected.additional_properties.get(PRESERVE_REASON_KEY) == reason
    assert not strategy._refused_merges
    assert not strategy._refused_rewrites
    assert not strategy._kept_records
    set_preserved(protected, preserved=False)
    summarizer.merge = summarizer.rewrite = lambda _: valid
    assert await compact()
    assert len(summarizer.requests) == 2
    assert _sent_values(messages) == set(valid.split())


@pytest.mark.anyio
@pytest.mark.parametrize("operation", ["merge", "rewrite"])
@pytest.mark.parametrize("reason", [None, "host"])
async def test_public_record_summary_keeps_late_host_hold(
    operation: str, reason: str | None
) -> None:
    from maf_compaction._preserve import PRESERVE_REASON_KEY, is_preserved, set_preserved

    messages = _reasoned(3 if operation == "merge" else 1)
    summarizer = _Summarizer()
    strategy = _strategy(summarizer, budget=100_000, share=None, cap=None)
    assert strategy._reshape_records(messages)
    protected = next(m for m in messages if toolsummary_module._is_written_record(m))
    strategy.max_input_tokens = _size(messages) + 100
    strategy.user_trigger_fraction = strategy.tool_results.trigger_fraction = 1.0
    strategy.harder_attempts = int(operation == "rewrite")
    narration = Message("assistant", ["Unrecorded narration. " * 1000], message_id="narration")
    messages.insert(len(messages) - 1, narration)
    valid = " ".join(sorted(_sent_values(messages)))

    def hold(_body: str) -> str:
        protected.additional_properties.pop(PRESERVE_REASON_KEY, None)
        set_preserved(protected, preserved=True, reason=reason)
        return valid

    summarizer.merge = summarizer.rewrite = hold
    assert await strategy(messages)
    assert len(summarizer.requests) == 1
    assert is_preserved(protected)
    assert protected.additional_properties.get(PRESERVE_REASON_KEY) == reason
    assert not protected.additional_properties.get(EXCLUDED_KEY)
    assert narration.additional_properties.get(EXCLUDED_KEY)
    assert not strategy._refused_merges
    assert not strategy._refused_rewrites
    assert _sent_values(messages) == set(valid.split())


@pytest.mark.anyio
@pytest.mark.parametrize("resume", [False, True])
@pytest.mark.parametrize("reason", [None, "host"])
@pytest.mark.parametrize("share", [None, 0.001])
async def test_split_record_summary_rechecks_transient_preservation(
    resume: bool, reason: str | None, share: float | None
) -> None:
    from maf_compaction._preserve import PRESERVE_REASON_KEY, is_preserved, set_preserved

    messages = _history(4)
    summarizer = _Summarizer()
    compress = summarizer.merge
    strategy = _strategy(summarizer, budget=100_000, share=share, cap=None)
    protected = next(m for m in messages if m.message_id == "rec0_call")
    values = _sent_values(messages)

    def hold(body: str) -> str:
        if "VAL-000-0" in body:
            protected.additional_properties.pop(PRESERVE_REASON_KEY, None)
            set_preserved(protected, preserved=True, reason=reason)
        return compress(body)

    def split(body: str) -> str:
        if len(summarizer.requests) == 1:
            return "No saved values."
        if resume and len(summarizer.requests) == 2:
            raise RuntimeError("Temporarily unavailable")
        return hold(body)

    summarizer.merge = split
    if resume:
        assert not await strategy._merge_records(messages)
        assert len(strategy._pending_merges) == 2
        restored = _strategy(summarizer, budget=100_000, share=share, cap=None)
        restored.restore_session_state(json.loads(json.dumps(strategy.session_state())))
        strategy = restored
        summarizer.merge = hold
    assert await strategy._merge_records(messages)
    assert strategy.records_merged == 1
    assert not strategy._pending_merges
    assert len(strategy._refused_merges) == 1
    assert is_preserved(protected)
    assert protected.additional_properties.get(PRESERVE_REASON_KEY) == reason
    assert not protected.additional_properties.get(EXCLUDED_KEY)
    assert _sent_values(messages) == values
    set_preserved(protected, preserved=False)
    summarizer.merge = compress
    assert await strategy._merge_records(messages)
    assert _sent_values(messages) == values


@pytest.mark.anyio
@pytest.mark.parametrize("position", [0, 1, 2])
@pytest.mark.parametrize("reason", [None, "host"])
@pytest.mark.parametrize("restore", [False, True])
@pytest.mark.parametrize("counts", [False, True])
@pytest.mark.parametrize("public", [False, True])
async def test_fold_round_trip_with_protected_summary(
    position: int, reason: str | None, restore: bool, counts: bool, public: bool
) -> None:
    from maf_compaction._preserve import PRESERVE_REASON_KEY, is_preserved, set_preserved

    messages = [
        Message("user", [f"Original facts {index}. " * 100], message_id=f"source-{index}")
        for index in range(3)
    ]
    summarizer = _Summarizer()
    strategy = _strategy(summarizer, budget=100_000, cap=None)
    _size(messages)
    for index in range(3):
        group = next(
            g
            for g in group_messages(messages)
            if messages[g["start_index"]].message_id == f"source-{index}"
        )
        strategy.user_turns._replace(
            messages, [group], f"Saved facts {index}. " * 40, summary_id=f"summary-{index}"
        )
    protected = next(m for m in messages if m.message_id == f"summary-{position}")
    protected.additional_properties.pop(PRESERVE_REASON_KEY, None)
    set_preserved(protected, preserved=True, reason=reason)
    original = copy.deepcopy(messages)
    assert await strategy.user_turns.fold_if_smaller(messages) == "folded"
    if restore:
        cold = _strategy(summarizer, budget=100_000, cap=None)
        cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
        strategy = cold
    if not counts:
        strategy.user_turns._kept_fold_counts.clear()
    if public:
        strategy.user_trigger_fraction = strategy.tool_results.trigger_fraction = 1.0
        assert await strategy(original)
    else:
        assert strategy.user_turns.refold(original)
    assert _sent(original) == _sent(messages)
    retained = next(m for m in original if m.message_id == protected.message_id)
    assert is_preserved(retained)
    assert retained.additional_properties.get(PRESERVE_REASON_KEY) == reason
    assert len(summarizer.requests) == 1


@pytest.mark.anyio
@pytest.mark.parametrize("reason", [None, "host"])
async def test_user_summary_rechecks_transient_preservation(reason: str | None) -> None:
    from maf_compaction._preserve import PRESERVE_REASON_KEY, is_preserved, set_preserved

    messages = [
        Message("user", [text], message_id=f"user-{index}")
        for index, text in enumerate(["Head", "Original facts. " * 1000, "Tail"])
    ]
    summarizer = _Summarizer()
    strategy = _strategy(summarizer, budget=100_000, cap=None).user_turns
    protected = messages[1]

    def hold(_body: str) -> str:
        set_preserved(protected, preserved=True, reason=reason)
        return "Saved facts."

    summarizer.rewrite = hold
    before = _sent(messages)
    assert not await strategy(messages)
    assert len(summarizer.requests) == 1
    assert _sent(messages) == before
    assert is_preserved(protected)
    assert protected.additional_properties.get(PRESERVE_REASON_KEY) == reason
    assert not strategy._replacements
    set_preserved(protected, preserved=False)
    assert await strategy(messages)
    assert len(summarizer.requests) == 1


@pytest.mark.anyio
@pytest.mark.parametrize("operation", ["reshape", "merge", "rewrite"])
@pytest.mark.parametrize(
    "tamper", ["body", "metadata", "identity", "duplicate", "moved", "excluded", "preserved"]
)
async def test_invalid_held_record_cannot_authorize_flagless_replay(
    operation: str, tamper: str
) -> None:
    from maf_compaction._preserve import STANDS_IN_KEY, set_preserved
    from maf_compaction._record_replay import LINEAGE_KEY

    messages = _reasoned(1 if operation == "rewrite" else 3)
    text = " ".join(sorted(_sent_values(messages)))
    strategy = _strategy(_Summarizer(merge=lambda _: text), budget=100_000, cap=None)
    if operation == "reshape":
        assert strategy._reshape_records(messages)
    else:
        groups = consolidatable_record_groups(messages)
        assert (
            await strategy._consolidate(
                messages,
                groups,
                prompt=DEFAULT_RECORD_MERGE_PROMPT,
                transcript=_transcript(messages, groups),
            )
            == "accepted"
        )
    for message in messages:
        message.additional_properties.pop(EXCLUDED_KEY, None)
    held = [m for m in messages if toolsummary_module._is_written_record(m)][-1]
    if tamper == "body":
        held.contents[0].text += " Changed."
    elif tamper == "metadata":
        held.contents[0].additional_properties["provider_state"] = "protected"
    elif tamper == "identity":
        identity_key = STANDS_IN_KEY if operation == "reshape" else LINEAGE_KEY
        held.additional_properties[identity_key] = "different-source"
    elif tamper == "duplicate":
        messages.insert(messages.index(held), copy.deepcopy(held))
    elif tamper == "moved":
        messages.remove(held)
        messages.insert(2, held)
    elif tamper == "excluded":
        held.additional_properties[EXCLUDED_KEY] = True
        held.additional_properties[EXCLUDE_REASON_KEY] = "host"
    else:
        set_preserved(held, preserved=True, reason="host")
    _retain_later_reasoning(messages)
    cold = _strategy(_Summarizer(), budget=100_000, cap=None)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    before = _sent(messages)
    assert not cold._replay_record_edits(messages)
    assert _sent(messages) == before


@pytest.mark.anyio
async def test_flagless_merge_replays_after_original_recall_sources_were_pruned() -> None:
    messages = _reasoned(3)
    text = " ".join(sorted(_sent_values(messages)))
    strategy = _strategy(_Summarizer(merge=lambda _: text), budget=100_000, cap=None)
    assert strategy._reshape_records(messages)
    messages[:] = [m for m in messages if not m.additional_properties.get(EXCLUDED_KEY)]
    annotate_message_groups(messages)
    groups = consolidatable_record_groups(messages)
    assert (
        await strategy._consolidate(
            messages,
            groups,
            prompt=DEFAULT_RECORD_MERGE_PROMPT,
            transcript=_transcript(messages, groups),
        )
        == "accepted"
    )
    _retain_later_reasoning(messages)
    expected = _sent(messages)
    for message in messages:
        message.additional_properties.pop(EXCLUDED_KEY, None)
    cold = _strategy(_Summarizer(), budget=100_000, cap=None)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    assert cold._replay_record_edits(messages)
    assert _sent(messages) == expected


def test_held_record_misses_reuse_content_fingerprints(monkeypatch) -> None:
    from maf_compaction._record_replay import LINEAGE_KEY
    from maf_compaction._toolsummary import build_record_message

    messages = [build_record_message(f"Record {index}: " + "detail " * 100) for index in range(40)]
    for index, message in enumerate(messages):
        message.message_id = f"source-{index}"
    annotate_message_groups(messages)
    strategy = _strategy(_Summarizer(), budget=100_000)
    for group in consolidatable_record_groups(messages):
        edit = strategy._record_edit(messages, [group], "replacement")
        assert edit is not None
        strategy._record_order.append(edit)
    for index, edit in reversed(list(enumerate(strategy._record_order))):
        replacement = build_record_message(edit.text or "")
        replacement.additional_properties[LINEAGE_KEY] = edit.sources.split(":")[1]
        messages[index].contents[0].text += " changed"
        messages.insert(index + 1, replacement)
    annotate_message_groups(messages)
    original = Content.to_dict
    serializations = 0

    def counted(self, *args, **kwargs):
        nonlocal serializations
        serializations += 1
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Content, "to_dict", counted)
    assert not strategy._replay_record_edits(messages)
    assert serializations <= len(messages) * 3


@pytest.mark.anyio
@pytest.mark.parametrize("operation", ["reshape", "merge"])
@pytest.mark.parametrize("later_edit", ["fold", "shed", "fold-and-shed"])
@pytest.mark.parametrize(
    "history_kind",
    [
        "original",
        "shared",
        "serialized-shared",
        "changed-shared",
        "held-shared",
        "held-later",
        "serialized-held-later",
        "held-later-no-summaries",
        "changed-shared-held-later",
        "held-shared-held-later",
        "held-later-no-sources",
        "changed-record-held-later-no-summaries",
    ],
)
async def test_record_replay_preserves_intermediate_edit_windows(
    operation: str, later_edit: str, history_kind: str
) -> None:
    messages = _history(2)
    middle = [
        Message("user", ["First facts. " * 100], message_id="middle0"),
        Message("assistant", ["Intervening narration."], message_id="narration"),
        Message("user", ["Second facts. " * 100], message_id="middle1"),
    ]
    messages[4:4] = middle
    original = copy.deepcopy(messages)
    text = " ".join(sorted(_sent_values(messages)))
    strategy = _strategy(_Summarizer(merge=lambda _: text), budget=100_000, cap=None)
    _size(messages)
    for index in range(2):
        group = next(
            group
            for group in group_messages(messages)
            if messages[group["start_index"]].message_id == f"middle{index}"
        )
        strategy.user_turns._replace(
            messages,
            [group],
            f"Summary {index}. " * 40,
            summary_id=f"summary_{index}",
        )
    if history_kind != "original":
        original = list(messages)
    if operation == "reshape":
        assert strategy._reshape_records(messages)
    else:
        groups = consolidatable_record_groups(messages)
        assert (
            await strategy._consolidate(
                messages,
                groups,
                prompt=DEFAULT_RECORD_MERGE_PROMPT,
                transcript=_transcript(messages, groups),
            )
            == "accepted"
        )
    if "fold" in later_edit:
        assert await strategy.user_turns.fold_if_smaller(messages) == "folded"
    if "shed" in later_edit:
        strategy._shed_ids.add("narration")
        assert strategy._keep_shedding(messages)
    if "held-later" in history_kind:
        _hold_later_user_edits(original, messages)
        if history_kind.endswith("held-later-no-summaries") and "fold" in later_edit:
            original[:] = [m for m in original if m.message_id not in {"summary_0", "summary_1"}]
        if history_kind == "held-later-no-sources":
            original[:] = [
                m
                for m in original
                if m.message_id not in {"summary_0", "summary_1", "middle0", "middle1"}
            ]
    for history in (messages, original):
        _retain_later_reasoning(history)
    expected = _sent(messages)
    if history_kind in {"serialized-shared", "serialized-held-later"}:
        original = [
            Message.from_dict(item)
            for item in json.loads(json.dumps([m.to_dict() for m in original]))
        ]
    cold = _strategy(_Summarizer(), budget=100_000, cap=None)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    if history_kind == "changed-record-held-later-no-summaries":
        original = [copy.deepcopy(m) if m.message_id == "rec0_res" else m for m in original]
        next(m for m in original if m.message_id == "rec0_res").contents[0].result += " changed"
        before = _sent(original)
        assert not cold._replay_record_edits(original)
        assert cold.user_summaries_replayed == 0
        assert _sent(original) == before
        assert _sent(messages) == expected
        return
    if history_kind == "held-later-no-sources":
        before = _sent(original)
        assert not cold._replay_record_edits(original)
        assert _sent(original) == before
        assert _sent(messages) == expected
        return
    if history_kind.startswith(("changed-shared", "held-shared")):
        original = [copy.deepcopy(m) if m.message_id == "summary_0" else m for m in original]
        summary = next(m for m in original if m.message_id == "summary_0")
        if history_kind.startswith("changed-shared"):
            summary.contents[0].text += " changed"
        else:
            summary.additional_properties[EXCLUDED_KEY] = True
            summary.additional_properties[EXCLUDE_REASON_KEY] = "external-owner"
        before = _sent(original)
        assert not cold._replay_record_edits(original)
        assert _sent(original) == before
        assert _sent(messages) == expected
        return
    assert await cold(original)
    assert _sent(original) == expected
    assert _sent(messages) == expected
    assert not cold._replay_record_edits(original)
    assert _sent(original) == expected
    assert _sent(messages) == expected


@pytest.mark.anyio
@pytest.mark.parametrize("operation", ["reshape", "merge"])
@pytest.mark.parametrize("serialized", [False, True])
async def test_replay_preserves_later_held_summary_outside_record_window(
    operation: str, serialized: bool
) -> None:
    messages = _history(2)
    messages.insert(-1, Message("user", ["Later facts. " * 100], message_id="later-user"))
    original = list(messages)
    text = " ".join(sorted(_sent_values(messages)))
    strategy = _strategy(_Summarizer(merge=lambda _: text), budget=100_000, cap=None)
    if operation == "reshape":
        assert strategy._reshape_records(messages)
    else:
        groups = consolidatable_record_groups(messages)
        assert (
            await strategy._consolidate(
                messages,
                groups,
                prompt=DEFAULT_RECORD_MERGE_PROMPT,
                transcript=_transcript(messages, groups),
            )
            == "accepted"
        )
    group = next(
        g for g in group_messages(messages) if messages[g["start_index"]].message_id == "later-user"
    )
    strategy.user_turns._replace(messages, [group], "Later facts.", summary_id="later-summary")
    summary = next(m for m in messages if m.message_id == "later-summary")
    original.insert(
        next(i for i, m in enumerate(original) if m.message_id == "later-user"), summary
    )
    for history in (messages, original):
        _retain_later_reasoning(history)
    expected = _sent(messages)
    if serialized:
        original = [
            Message.from_dict(m) for m in json.loads(json.dumps([m.to_dict() for m in original]))
        ]
    cold = _strategy(_Summarizer(), budget=100_000, cap=None)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    assert await cold(original)
    assert _sent(original) == expected
    assert _sent(messages) == expected
    assert not cold._replay_record_edits(original)


@pytest.mark.anyio
@pytest.mark.parametrize("operation", ["reshape", "merge"])
@pytest.mark.parametrize("folds", [0, 1, 2, 3])
@pytest.mark.parametrize("keep_intermediate", [False, True])
@pytest.mark.parametrize("record_timing", ["before", "between", "after"])
@pytest.mark.parametrize("hold_records", [False, True])
async def test_replay_restores_held_prerequisites_through_successive_folds(
    operation: str, folds: int, keep_intermediate: bool, record_timing: str, hold_records: bool
) -> None:
    messages = _history(2)
    messages[4:4] = [
        Message("user", ["First facts. " * 100], message_id="middle0"),
        Message("assistant", ["Narration."], message_id="narration"),
        Message("user", ["Second facts. " * 100], message_id="middle1"),
    ]
    original = copy.deepcopy(messages)
    text = " ".join(sorted(_sent_values(messages)))
    answers = iter(text + " Additional details." * count for count in (40, 30, 20, 10, 0))
    strategy = _strategy(
        _Summarizer(merge=lambda _: next(answers) if record_timing == "between" else text),
        budget=100_000,
        cap=None,
    )
    _size(messages)
    for index in range(2):
        group = next(
            g
            for g in group_messages(messages)
            if messages[g["start_index"]].message_id == f"middle{index}"
        )
        strategy.user_turns._replace(
            messages, [group], f"Summary {index}. " * 40, summary_id=f"summary_{index}"
        )

    async def edit_records(*, reshape: bool) -> None:
        if reshape:
            assert strategy._reshape_records(messages)
        else:
            groups = consolidatable_record_groups(messages)
            assert (
                await strategy._consolidate(
                    messages,
                    groups,
                    prompt=DEFAULT_RECORD_MERGE_PROMPT,
                    transcript=_transcript(messages, groups),
                )
                == "accepted"
            )

    if record_timing != "after":
        await edit_records(reshape=operation == "reshape")
    for index in range(folds):
        if index:
            user = Message("user", ["Additional facts. " * 100], message_id=f"extra{index}")
            messages.insert(-1, user)
            original.insert(-1, copy.deepcopy(user))
            _size(messages)
            group = next(
                g
                for g in group_messages(messages)
                if messages[g["start_index"]].message_id == user.message_id
            )
            strategy.user_turns._replace(
                messages,
                [group],
                f"Extra summary {index}. " * 40,
                summary_id=f"extra_summary_{index}",
            )
        assert await strategy.user_turns.fold_if_smaller(messages) == "folded"
        if record_timing == "between":
            await edit_records(reshape=False)
    if record_timing == "after":
        await edit_records(reshape=operation == "reshape")
    retained = [
        m
        for m in messages
        if keep_intermediate or not (_is_summary(m) and m.additional_properties.get(EXCLUDED_KEY))
    ]
    _hold_later_user_edits(original, retained, include_records=hold_records)
    for history in (messages, original):
        _retain_later_reasoning(history)
    expected = _sent(messages)
    cold = _strategy(_Summarizer(), budget=100_000, cap=None)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    assert await cold(original)
    assert _sent(original) == expected
    assert _sent(messages) == expected
    assert not cold._replay_record_edits(original)


@pytest.mark.anyio
@pytest.mark.parametrize("shed_first", [False, True])
@pytest.mark.parametrize("durable_shed", [False, True])
@pytest.mark.parametrize("held_later", [False, True])
async def test_replay_keeps_chained_record_edits_between_fold_and_shed(
    shed_first: bool, durable_shed: bool, held_later: bool
) -> None:
    from maf_compaction._shed import unique_shed_groups

    messages = _history(2)
    narration = Message(
        "assistant",
        ["Intervening narration."],
        message_id="narration" if durable_shed else "msg_20",
    )
    messages[4:4] = [
        Message("user", ["First facts. " * 100], message_id="middle0"),
        narration,
        Message("user", ["Second facts. " * 100], message_id="middle1"),
    ]
    original = copy.deepcopy(messages)
    text = " ".join(sorted(_sent_values(messages)))
    answers = iter([text + ". Extra explanation. " * 12, text])
    summarizer = _Summarizer(merge=lambda _: next(answers))
    strategy = _strategy(summarizer, budget=100_000, cap=None)
    _size(messages)
    for index in range(2):
        group = next(
            group
            for group in group_messages(messages)
            if messages[group["start_index"]].message_id == f"middle{index}"
        )
        strategy.user_turns._replace(
            messages,
            [group],
            f"Summary {index}. " * 40,
            summary_id=f"summary_{index}",
        )
    assert strategy._reshape_records(messages)

    async def shed_or_fold(shed: bool) -> None:
        if not shed:
            assert await strategy.user_turns.fold_if_smaller(messages) == "folded"
        else:
            if durable_shed:
                strategy._shed_ids.add("narration")
            else:
                key = next(
                    key
                    for key, members in unique_shed_groups(messages)
                    if any(message is narration for message in members)
                )
                strategy._shed_groups.add(key)
            assert strategy._keep_shedding(messages)

    for shed in (shed_first, not shed_first):
        await shed_or_fold(shed)
        groups = consolidatable_record_groups(messages)
        assert (
            await strategy._consolidate(
                messages,
                groups,
                prompt=DEFAULT_RECORD_MERGE_PROMPT,
                transcript=_transcript(messages, groups),
            )
            == "accepted"
        )
    for history in (messages, original):
        _retain_later_reasoning(history)
    if held_later:
        _hold_later_user_edits(original, messages)
    cold_summarizer = _Summarizer()
    cold = _strategy(cold_summarizer, budget=100_000, cap=None)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    assert await cold(original)
    assert _sent(original) == _sent(messages)
    assert not cold_summarizer.requests
    assert not cold._reshape_records(original, replay=True)


@pytest.mark.anyio
@pytest.mark.parametrize("operation", ["merge", "rewrite"])
@pytest.mark.parametrize("later_reasoning", [False, True])
async def test_completed_reasoning_can_be_consolidated_and_replayed(
    operation: str,
    later_reasoning: bool,
) -> None:
    messages = _reasoned(1)
    if operation == "merge":
        messages[-1:-1] = _record_pair(1)
        annotate_message_groups(messages)
    original = copy.deepcopy(messages)
    text = " ".join(sorted(_sent_values(messages)))
    strategy = _strategy(_Summarizer(merge=lambda _: text, rewrite=lambda _: text), budget=100_000)
    groups = consolidatable_record_groups(messages)
    assert len(groups) == (2 if operation == "merge" else 1)
    outcome = await strategy._consolidate(
        messages,
        groups,
        prompt=DEFAULT_RECORD_MERGE_PROMPT if operation == "merge" else harder_record_prompt(1),
        transcript=_transcript(messages, groups),
    )
    assert outcome == "accepted"
    assert all(
        message.additional_properties.get(EXCLUDED_KEY)
        for message in messages
        if message.message_id in {"think0", "rec0_call", "rec0_res"}
    )
    assert not any(
        content.type == "text_reasoning"
        for message in project_included_messages(messages)
        for content in message.contents
    )
    assert _sent_values(messages) == _sent_values(original)
    if later_reasoning:
        later = _tool_group(20)
        later[0].contents.insert(
            0, Content.from_text_reasoning(text="Reasoned on compacted input.")
        )
        messages.extend(later)
        original.extend(copy.deepcopy(later))
    cold = _strategy(_Summarizer(), budget=100_000)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    assert cold._keep_decisions(original)
    assert _sent(original) == _sent(messages)


@pytest.mark.parametrize(
    "boundary", ["none", "tool_result", "recall_prompt", "summary", "excluded"]
)
def test_active_tool_loop_and_synthetic_users_do_not_complete_a_record(boundary: str) -> None:
    messages = _reasoned(1)[:-1]
    if boundary != "none":
        user = Message(role="user", contents=["Synthetic boundary"], message_id="fake")
        if boundary == "tool_result":
            user.contents = [Content.from_function_result(call_id="other", result="result")]
        elif boundary == "recall_prompt":
            user.additional_properties[RECALL_PROMPT_KEY] = True
        elif boundary == "summary":
            user.additional_properties[GROUP_ANNOTATION_KEY] = {
                SUMMARY_OF_MESSAGE_IDS_KEY: ["old-user"],
                SUMMARY_OF_GROUP_IDS_KEY: ["old-group"],
            }
        else:
            user.additional_properties[EXCLUDED_KEY] = True
        messages.append(user)
    annotate_message_groups(messages)
    before = _sent(messages)
    groups = active_record_groups(messages)
    assert groups
    assert not consolidatable_record_groups(messages)
    assert not reshapeable_record_groups(messages)
    strategy = _strategy(_Summarizer(), budget=100_000)
    with pytest.raises(ValueError):
        strategy.tool_results.consolidate_records(messages, groups, "replacement")
    with pytest.raises(ValueError):
        strategy.tool_results.reshape_records(messages, groups)
    assert _sent(messages) == before


def test_later_retained_reasoning_protects_its_entire_record_prefix() -> None:
    messages = _reasoned(2)
    later = _tool_group(20)
    later[0].contents.insert(0, Content.from_text_reasoning(text="A later decision."))
    messages[-1:-1] = later
    annotate_message_groups(messages)
    before = _sent(messages)
    assert not consolidatable_record_groups(messages)
    assert not reshapeable_record_groups(messages)
    strategy = _strategy(_Summarizer(), budget=100_000)
    assert not strategy._reshape_records(messages)
    with pytest.raises(ValueError):
        strategy.tool_results.consolidate_records(messages, active_record_groups(messages), "short")
    assert _sent(messages) == before


@pytest.mark.parametrize(
    "change",
    ["none", "extra_property", "different_item", "different_occurrence", "raw_result", "status"],
)
def test_responses_recall_record_allows_only_the_paired_calls_mirrored_properties(change):
    messages = _reasoned(1)
    groups = active_record_groups(messages)
    assert len(groups) == 1
    call = next(c for m in messages for c in m.contents if c.type == "function_call")
    result = next(c for m in messages for c in m.contents if c.type == "function_result")
    props = {
        "fc_id": "fc_recall",
        "openai": {"item_id": "fc_recall"},
        "status": "completed",
    }
    call.id = result.id = "recall-occurrence"
    call.additional_properties = copy.deepcopy(props)
    result.additional_properties = copy.deepcopy(props)
    if change == "extra_property":
        # Equality with the source call does not authorize unrelated properties.
        call.additional_properties["provider_state"] = True
        result.additional_properties["provider_state"] = True
    elif change == "different_item":
        call.additional_properties["fc_id"] = "fc_other"
    elif change == "different_occurrence":
        result.id = "other-occurrence"
    elif change == "raw_result":
        result.raw_representation = object()
    elif change == "status":
        result.status = "completed"

    strategy = _strategy(_Summarizer(), budget=100_000)
    if change == "none":
        assert consolidatable_record_groups(messages) == groups
        assert reshapeable_record_groups(messages) == groups
        assert strategy._reshape_records(messages)
        assert result.additional_properties == props
    else:
        assert not consolidatable_record_groups(messages)
        assert not reshapeable_record_groups(messages)
        with pytest.raises(ValueError):
            strategy.tool_results.consolidate_records(messages, groups, "replacement")


@pytest.mark.anyio
async def test_an_over_budget_chain_merges_records_behind_the_active_loops_reasoning() -> None:
    """A run's later model calls carry the loop's reasoning; past the budget the chain still merges.

    A host that rebuilds each run's history without reasoning hands the first call none, and
    every later call of the run the reasoning of the call before it, after every record. The
    shed edits that prefix anyway, so the chain must not leave it the only reduction.
    """
    messages = _history(16)
    messages += [
        Message(
            role="assistant",
            contents=[
                Content.from_text_reasoning(text="Compare the lookups."),
                Content.from_function_call("run1", "lookup_run", arguments="{}"),
            ],
            message_id="run_call",
        ),
        Message(
            role="tool",
            contents=[Content.from_function_result("run1", result="code=RUN-0001 compared")],
            message_id="run_result",
        ),
    ]
    budget = _record_size(messages) - 200
    summarizer = _Summarizer()
    strategy = _strategy(summarizer, budget=budget, share=0.25, policy="shed")
    loop = copy.deepcopy(messages[-2:])

    await strategy(messages)

    assert summarizer.merges, "the chain asked for record merges"
    assert _record_size(messages) <= budget // 4, "the records fit their share"
    assert _sent_values(messages) == {value for index in range(16) for value in _values(index)}
    assert _sent(messages)[-2:] == _sent(loop), "the active loop and its reasoning stay intact"
    assert _size(messages) <= budget


@pytest.mark.anyio
async def test_under_the_raise_policy_records_behind_retained_reasoning_stay_whole() -> None:
    """A host that refuses an over-budget prompt locally never sends a record edit a provider
    binding the reasoning's prefix would reject: the guard holds and the refusal stands."""
    messages = _history(16)
    messages += [
        Message(
            role="assistant",
            contents=[
                Content.from_text_reasoning(text="Compare the lookups."),
                Content.from_function_call("run1", "lookup_run", arguments="{}"),
            ],
            message_id="run_call",
        ),
        Message(
            role="tool",
            contents=[Content.from_function_result("run1", result="code=RUN-0001 compared")],
            message_id="run_result",
        ),
    ]
    budget = _record_size(messages) - 200
    summarizer = _Summarizer()
    strategy = _strategy(summarizer, budget=budget, share=0.25, policy="raise")
    before = _sent(copy.deepcopy(messages))

    with pytest.raises(CompactionBudgetExceeded):
        await strategy(messages)

    assert summarizer.merges == [], "no record behind the reasoning was merged"
    assert _sent(messages) == before, "nothing was edited before the reasoning"


def test_a_partial_reshape_cannot_edit_reasoning_left_out_of_its_plan() -> None:
    messages = _reasoned(2)
    groups = reshapeable_record_groups(messages)
    assert len(groups) == 2
    before = _sent(messages)
    strategy = _strategy(_Summarizer(), budget=100_000)
    with pytest.raises(ValueError, match="retained reasoning prefix"):
        strategy.tool_results.reshape_records(messages, groups[:1])
    assert _sent(messages) == before


def test_reasoned_records_do_not_rescan_history_once_per_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scan = toolsummary_module._consolidatable_record_groups
    scans = 0

    def counted(messages: list[Message], *, replay: bool = False):
        nonlocal scans
        scans += 1
        return scan(messages, replay=replay)

    monkeypatch.setattr(toolsummary_module, "_consolidatable_record_groups", counted)
    messages = _reasoned(80)
    strategy = _strategy(_Summarizer(), budget=100_000)
    assert strategy._reshape_records(messages)
    assert strategy.records_reshaped == 80
    assert scans <= 4


def test_current_carried_result_still_protects_completed_reasoning() -> None:
    messages = _reasoned(1)
    for message in messages:
        if message.message_id != "rec0_res":
            message.additional_properties["_attribution"] = "history"
    assert not consolidatable_record_groups(messages)
    assert not reshapeable_record_groups(messages)


@pytest.mark.parametrize("extra", ["text", "call", "result"])
def test_completed_reasoning_does_not_license_unrelated_content(extra: str) -> None:
    messages = _reasoned(1, "co-located")
    call = messages[2]
    if extra == "text":
        call.contents.append(Content.from_text("Separate assistant output"))
    elif extra == "call":
        other = _tool_group(20)
        call.contents.extend(other[0].contents)
        messages[3].contents.extend(other[1].contents)
    else:
        messages[3].contents.extend(_record_pair(0)[1].contents)
    annotate_message_groups(messages)
    assert not consolidatable_record_groups(messages)
    assert not reshapeable_record_groups(messages)


def _different_sources(messages: list[Message]) -> list[Message]:
    other = copy.deepcopy(messages)
    for message in other:
        if message.message_id:
            message.message_id = f"other-{message.message_id}"
        for content in message.contents:
            if content.call_id:
                content.call_id = f"other-{content.call_id}"
    annotate_message_groups(other)
    return other


def _retain_later_reasoning(messages: list[Message]) -> None:
    later = _tool_group(20)
    later[0].contents.insert(0, Content.from_text_reasoning(text="Retain this prefix."))
    messages[-1:-1] = later
    annotate_message_groups(messages)


@pytest.mark.parametrize("restore", [False, True])
def test_reshape_replay_does_not_authorize_duplicate_bodies(restore: bool) -> None:
    messages = _reasoned(1)
    duplicate = _different_sources(messages)
    strategy = _strategy(_Summarizer(), budget=100_000)
    assert strategy._reshape_records(messages)
    if restore:
        cold = _strategy(_Summarizer(), budget=100_000)
        cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
        strategy = cold
    _retain_later_reasoning(duplicate)
    before = _sent(duplicate)
    assert not strategy._reshape_records(duplicate, replay=True)
    assert _sent(duplicate) == before


@pytest.mark.parametrize("shape", ["preceding", "co-located"])
def test_reshape_replay_requires_the_complete_accepted_batch(shape: str) -> None:
    messages = _reasoned(2, shape)
    original = copy.deepcopy(messages)
    strategy = _strategy(_Summarizer(), budget=100_000)
    assert strategy._reshape_records(messages)
    next(message for message in original if message.message_id == "rec1_res").contents[
        0
    ].additional_properties["classification"] = "changed"
    cold = _strategy(_Summarizer(), budget=100_000)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    before = _sent(original)
    assert not cold._reshape_records(original, replay=True)
    assert _sent(original) == before


@pytest.mark.anyio
@pytest.mark.parametrize("operation", ["merge", "rewrite"])
async def test_consolidation_replay_does_not_authorize_duplicate_bodies(operation: str) -> None:
    messages = _reasoned(1)
    if operation == "merge":
        messages[-1:-1] = _record_pair(1)
        annotate_message_groups(messages)
    duplicate = _different_sources(messages)
    text = " ".join(sorted(_sent_values(messages)))
    strategy = _strategy(_Summarizer(merge=lambda _: text), budget=100_000)
    groups = consolidatable_record_groups(messages)
    assert (
        await strategy._consolidate(
            messages,
            groups,
            prompt=DEFAULT_RECORD_MERGE_PROMPT,
            transcript=_transcript(messages, groups),
        )
        == "accepted"
    )
    cold = _strategy(_Summarizer(), budget=100_000)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    _retain_later_reasoning(duplicate)
    before = _sent(duplicate)
    assert not cold._keep_decisions(duplicate)
    assert _sent(duplicate) == before


@pytest.mark.anyio
async def test_rewritten_record_replay_preserves_consolidated_source_lineage() -> None:
    messages = _history(2)
    duplicate = _different_sources(messages)
    text = " ".join(sorted(_sent_values(messages)))
    intermediate = text + ". Additional record explanation. " * 12
    strategy = _strategy(_Summarizer(merge=lambda _: text), budget=100_000)
    for history in (messages, duplicate):
        strategy.tool_results.consolidate_records(
            history, consolidatable_record_groups(history), intermediate
        )
    groups = consolidatable_record_groups(messages)
    assert (
        await strategy._consolidate(
            messages,
            groups,
            prompt=DEFAULT_RECORD_MERGE_PROMPT,
            transcript=_transcript(messages, groups),
        )
        == "accepted"
    )
    cold = _strategy(_Summarizer(), budget=100_000)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    _retain_later_reasoning(duplicate)
    before = _sent(duplicate)
    assert not cold._keep_decisions(duplicate)
    assert _sent(duplicate) == before


@pytest.mark.parametrize("change", ["reasoning", "interleaved", "missing"])
def test_reshape_batch_replay_requires_unchanged_source_window(change: str) -> None:
    messages = _reasoned(2)
    original = copy.deepcopy(messages)
    strategy = _strategy(_Summarizer(), budget=100_000)
    assert strategy._reshape_records(messages)
    if change == "reasoning":
        original[2].contents[0].protected_data = "changed-reasoning"
    elif change == "interleaved":
        original.insert(5, Message("assistant", ["A different intervening answer."]))
    else:
        original[:] = [
            m for m in original if m.message_id not in {"think1", "rec1_call", "rec1_res"}
        ]
    _retain_later_reasoning(original)
    cold = _strategy(_Summarizer(), budget=100_000)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    before = _sent(original)
    assert not cold._reshape_records(original, replay=True)
    assert _sent(original) == before


@pytest.mark.anyio
@pytest.mark.parametrize("operation", ["reshape", "rewrite"])
@pytest.mark.parametrize("certificate", ["missing", "v1"])
async def test_legacy_record_decisions_do_not_bypass_retained_reasoning(
    operation: str, certificate: str
) -> None:
    messages = _reasoned(1)
    original = copy.deepcopy(messages)
    text = " ".join(sorted(_sent_values(messages)))
    strategy = _strategy(_Summarizer(merge=lambda _: text), budget=100_000)
    if operation == "reshape":
        assert strategy._reshape_records(messages)
    else:
        groups = consolidatable_record_groups(messages)
        assert (
            await strategy._consolidate(
                messages,
                groups,
                prompt=DEFAULT_RECORD_MERGE_PROMPT,
                transcript=_transcript(messages, groups),
            )
            == "accepted"
        )
    state = json.loads(json.dumps(strategy.session_state()))
    edits = whole_record_edits(state)
    if certificate != "missing":
        state["record_edits"] = [
            entry | {"sources": entry["sources"].removeprefix("v2:")} for entry in edits
        ]
    cold = _strategy(_Summarizer(), budget=100_000)
    cold.restore_session_state(state)
    _retain_later_reasoning(original)
    before = _sent(original)
    assert not cold._reshape_records(original, replay=True)
    assert not cold._keep_decisions(original)
    assert _sent(original) == before


@pytest.mark.anyio
@pytest.mark.parametrize("operation", ["reshape", "merge"])
@pytest.mark.parametrize("restore_exclusions", [False, True])
@pytest.mark.parametrize("placement", ["between", "after"])
async def test_replay_checks_original_reasoning_exclusion_state(
    operation: str, restore_exclusions: bool, placement: str
) -> None:
    messages = _history(2)
    between = _tool_group(19)
    between[0].contents.insert(0, Content.from_text_reasoning(text="Protect this prefix."))
    insertion = 4 if placement == "between" else len(messages) - 1
    messages[insertion:insertion] = between
    original = copy.deepcopy(messages)
    text = " ".join(sorted(_sent_values(messages)))
    strategy = _strategy(_Summarizer(merge=lambda _: text), budget=100_000)
    if restore_exclusions:
        strategy._shed_ids.update(message.message_id for message in between if message.message_id)
        assert strategy._keep_shedding(messages)
    else:
        for message in between:
            message.additional_properties[EXCLUDED_KEY] = True
    annotate_message_groups(messages)
    if operation == "reshape":
        assert strategy._reshape_records(messages)
    else:
        groups = consolidatable_record_groups(messages)
        assert len(groups) == 2
        assert (
            await strategy._consolidate(
                messages,
                groups,
                prompt=DEFAULT_RECORD_MERGE_PROMPT,
                transcript=_transcript(messages, groups),
            )
            == "accepted"
        )
    cold = _strategy(_Summarizer(), budget=100_000)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    _retain_later_reasoning(original)
    if restore_exclusions:
        _retain_later_reasoning(messages)
        if operation == "reshape":
            assert await cold(original)
        else:
            assert cold._keep_decisions(original)
        assert _sent(original) == _sent(messages)
    else:
        before = _sent(original)
        assert not cold._reshape_records(original, replay=True)
        assert not cold._keep_decisions(original)
        assert _sent(original) == before


def test_replay_miss_serializes_each_message_at_most_once(monkeypatch: pytest.MonkeyPatch) -> None:
    from maf_compaction._record_replay import replay_match, source_key
    from maf_compaction._toolsummary import build_record_message

    messages = [
        build_record_message(f"Record {index}: " + "detail " * 2_000) for index in range(80)
    ]
    for index, message in enumerate(messages):
        message.message_id = f"record-{index}"
    annotate_message_groups(messages)
    groups = consolidatable_record_groups(messages)
    accepted = source_key(messages, groups[:40])
    assert accepted is not None
    messages[0].contents[0].text += " changed"
    serializations = 0
    original = Content.to_dict

    def counted(self, *args, **kwargs):
        nonlocal serializations
        serializations += 1
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Content, "to_dict", counted)
    assert replay_match(messages, groups, {(accepted, 40)}) is None
    assert serializations <= len(messages)


@pytest.mark.parametrize("shedding", [False, True])
@pytest.mark.parametrize("user_summary", [False, True])
def test_ordered_replay_misses_share_message_fingerprints(
    monkeypatch: pytest.MonkeyPatch, shedding: bool, user_summary: bool
) -> None:
    from maf_compaction._shed import unique_shed_groups
    from maf_compaction._toolsummary import build_record_message

    messages = [build_record_message(f"Record {index}: " + "detail " * 100) for index in range(40)]
    for index, message in enumerate(messages):
        message.message_id = f"record-{index}"
    annotate_message_groups(messages)
    strategy = _strategy(_Summarizer(), budget=100_000)
    if user_summary:
        messages.append(Message("user", ["Facts. " * 1000], message_id="source-user"))
        annotate_message_groups(messages)
        group = next(
            g
            for g in group_messages(messages)
            if messages[g["start_index"]].message_id == "source-user"
        )
        strategy.user_turns._replace(messages, [group], "Facts.", summary_id="held-summary")
    if shedding:
        narration = Message("assistant", ["Narration."], message_id="msg_50")
        messages.append(narration)
        annotate_message_groups(messages)
        strategy._shed_groups.add(
            next(
                key
                for key, members in unique_shed_groups(messages)
                if any(message is narration for message in members)
            )
        )
        assert strategy._keep_shedding(messages)
    for group in consolidatable_record_groups(messages):
        edit = strategy._record_edit(messages, [group], "replacement")
        assert edit is not None
        # Without members every edit goes on to look for its window.
        edit.members.clear()
        strategy._record_order.append(edit)
    for message in messages[:40]:
        message.contents[0].text += " changed"
    serializations = 0
    restorations = 0
    original = Content.to_dict
    replay_summaries = type(strategy.user_turns).replay_summaries

    def restore(self, *args, **kwargs):
        nonlocal restorations
        restorations += 1
        return replay_summaries(self, *args, **kwargs)

    def counted(self, *args, **kwargs):
        nonlocal serializations
        serializations += 1
        return original(self, *args, **kwargs)

    matched = 0
    match = type(strategy)._match_record_edit

    def matching(self, *args, **kwargs):
        nonlocal matched
        matched += 1
        return match(self, *args, **kwargs)

    monkeypatch.setattr(Content, "to_dict", counted)
    monkeypatch.setattr(type(strategy.user_turns), "replay_summaries", restore)
    monkeypatch.setattr(type(strategy), "_match_record_edit", matching)
    assert not strategy._replay_record_edits(messages)
    assert restorations <= 1
    assert matched == len(strategy._record_order)
    assert serializations <= len(messages) * (2 if shedding else 1)


@pytest.mark.anyio
@pytest.mark.parametrize("operation", ["reshape", "merge", "rewrite"])
@pytest.mark.parametrize("kind", ["text", "uri", "data", "hosted_file"])
async def test_user_media_only_turn_completes_recall_reasoning(operation: str, kind: str) -> None:
    messages = _reasoned(1)
    if operation == "merge":
        messages[-1:-1] = _record_pair(1)
    contents = {
        "text": Content.from_text("Next request."),
        "uri": Content.from_uri("https://example.org/image.png", media_type="image/png"),
        "data": Content.from_data(b"image", media_type="image/png"),
        "hosted_file": Content.from_hosted_file("file-a", media_type="image/png"),
    }
    messages[-1].contents = [contents[kind]]
    annotate_message_groups(messages)
    text = " ".join(sorted(_sent_values(messages)))
    strategy = _strategy(_Summarizer(merge=lambda _: text), budget=100_000)
    if operation == "reshape":
        assert strategy._reshape_records(messages)
    else:
        groups = consolidatable_record_groups(messages)
        assert len(groups) == (2 if operation == "merge" else 1)
        assert (
            await strategy._consolidate(
                messages,
                groups,
                prompt=DEFAULT_RECORD_MERGE_PROMPT,
                transcript=_transcript(messages, groups),
            )
            == "accepted"
        )
    assert not any(
        part.type == "text_reasoning"
        for m in project_included_messages(messages)
        for part in m.contents
    )
    assert messages[-1].contents == [contents[kind]]


@pytest.mark.anyio
async def test_consolidated_lineage_does_not_depend_on_later_excluded_reasoning() -> None:
    messages = _history(2)
    original = copy.deepcopy(messages)
    text = " ".join(sorted(_sent_values(messages)))
    answers = iter([text + ". Additional explanation. " * 12, text])
    strategy = _strategy(_Summarizer(merge=lambda _: next(answers)), budget=100_000)
    for _ in range(2):
        groups = consolidatable_record_groups(messages)
        assert (
            await strategy._consolidate(
                messages,
                groups,
                prompt=DEFAULT_RECORD_MERGE_PROMPT,
                transcript=_transcript(messages, groups),
            )
            == "accepted"
        )
    excluded = Message(
        "assistant",
        [Content.from_text_reasoning(text="Later excluded thought.")],
        message_id="later-excluded",
    )
    excluded.additional_properties[EXCLUDED_KEY] = True
    retained = _tool_group(20)
    retained[0].contents.insert(0, Content.from_text_reasoning(text="Used the compacted prefix."))
    for history in (messages, original):
        history.extend(copy.deepcopy([excluded, *retained]))
        annotate_message_groups(history)
    cold = _strategy(_Summarizer(), budget=100_000)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    assert cold._keep_decisions(original)
    assert _sent(original) == _sent(messages)


@pytest.mark.anyio
@pytest.mark.parametrize("operation", ["reshape", "merge"])
@pytest.mark.parametrize("message_id", [None, "msg_5"])
async def test_anonymous_excluded_reasoning_cannot_gain_replay_authority(
    operation: str, message_id: str | None
) -> None:
    messages = _history(2)
    reasoning = Content.from_text_reasoning(text="Keep the original prefix.")
    reasoning.additional_properties["signature"] = "original-signature"
    later = Message("assistant", [reasoning], message_id=message_id)
    messages.append(later)
    original = copy.deepcopy(messages)
    later.additional_properties[EXCLUDED_KEY] = True
    annotate_message_groups(messages)
    text = " ".join(sorted(_sent_values(messages)))
    strategy = _strategy(_Summarizer(merge=lambda _: text), budget=100_000)
    if operation == "reshape":
        assert strategy._reshape_records(messages)
    else:
        groups = consolidatable_record_groups(messages)
        assert (
            await strategy._consolidate(
                messages,
                groups,
                prompt=DEFAULT_RECORD_MERGE_PROMPT,
                transcript=_transcript(messages, groups),
            )
            == "accepted"
        )
    original[-1].contents[0].additional_properties["classification"] = "changed"
    cold = _strategy(_Summarizer(), budget=100_000)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    before = _sent(original)
    assert not cold._reshape_records(original, replay=True)
    assert not cold._keep_decisions(original)
    assert _sent(original) == before


@pytest.mark.anyio
@pytest.mark.parametrize("operation", ["reshape", "merge"])
@pytest.mark.parametrize("summary_first", [False, True])
@pytest.mark.parametrize("user_edit", ["summary", "fold"])
async def test_record_replay_restores_interleaved_user_summary(
    operation: str, summary_first: bool, user_edit: str
) -> None:
    messages = _history(2)
    messages.insert(4, Message("user", ["Additional facts. " * 1_000], message_id="middle"))
    if user_edit == "fold":
        messages.insert(5, Message("user", ["More facts. " * 1_000], message_id="middle2"))
    original = copy.deepcopy(messages)
    text = " ".join(sorted(_sent_values(messages)))
    strategy = _strategy(_Summarizer(merge=lambda _: text), budget=100_000, cap=None)

    async def summarize() -> None:
        if user_edit == "fold":
            _size(messages)
            for index, identity in enumerate(("middle", "middle2")):
                group = next(
                    group
                    for group in group_messages(messages)
                    if messages[group["start_index"]].message_id == identity
                )
                strategy.user_turns._replace(
                    messages,
                    [group],
                    f"Summary {index}. " * 100,
                    summary_id=f"summary_{index}",
                )
            assert await strategy.user_turns.fold_if_smaller(messages) == "folded"
            return
        assert await strategy.user_turns.compact_against(
            messages,
            prompt_tokens=_size(messages),
            trigger_tokens=1,
        )

    if summary_first:
        await summarize()
    if operation == "reshape":
        assert strategy._reshape_records(messages)
    else:
        groups = consolidatable_record_groups(messages)
        assert (
            await strategy._consolidate(
                messages,
                groups,
                prompt=DEFAULT_RECORD_MERGE_PROMPT,
                transcript=_transcript(messages, groups),
            )
            == "accepted"
        )
    if not summary_first:
        await summarize()
    for history in (messages, original):
        _retain_later_reasoning(history)
    cold = _strategy(_Summarizer(), budget=100_000, cap=None)
    cold.restore_session_state(json.loads(json.dumps(strategy.session_state())))
    assert await cold(original)
    assert _sent(original) == _sent(messages)
