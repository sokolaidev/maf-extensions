"""Refetchable tool results in composed passes, recall decisions and session replay."""

import logging
import re
from copy import deepcopy
from functools import partial
from pathlib import Path

import pytest
from agent_framework import AgentSession, Content, Message
from test_pending_record_relief import _middleware
from test_persisted_view_passes import _modes, _pass
from test_superseded import _arguments_of, _composed, _exchange, _reasoning, _result_of, _size

from maf_compaction import (
    CompactionStack,
    InMemoryViewStore,
    RecallGate,
    SessionCompactionRegistry,
    ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
    set_preserved,
)

NOTICE = "Search output removed. Repeat this search if needed."


def history(body: str = "value " * 80) -> list[Message]:
    return [
        message for n in range(10) for message in _exchange(str(n), "search", {"query": n}, body)
    ]


def stack():
    middleware = _middleware()
    gate = RecallGate()
    middleware.arm, middleware.disarm = gate.arm, gate.disarm
    return CompactionStack(_composed(refetchable_tools={"search": NOTICE}), gate, middleware)


@pytest.mark.anyio
async def test_notices_keep_call_arguments_tail_labels_and_replay_across_reasoning(caplog):
    original = history()
    labelled = original[7].contents[0].items
    assert labelled
    labelled[0].additional_properties["integrity"] = "untrusted"
    first = stack()
    strategy = first.strategy
    assert isinstance(strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy)
    messages = deepcopy(original)
    with caplog.at_level(logging.INFO):
        await strategy.compact_before(messages, options={})
    assert strategy.refetchable_results_shortened == 3
    assert "refetchable=3" in caplog.text
    for n in range(10):
        result = _result_of(messages, str(n))
        expected = NOTICE if 3 <= n <= 5 else _result_of(original, str(n)).result
        assert result.result == expected
        assert [item.text for item in result.items or []] == [expected]
        assert _arguments_of(messages, str(n)) == {"query": n}
    shortened = _result_of(messages, "3").items
    assert shortened
    assert shortened[0].additional_properties["integrity"] == "untrusted"
    await strategy.compact_before(messages, options={})
    assert strategy.refetchable_results_shortened == 3

    snapshot = first.to_dict()
    assert snapshot["version"] == 20
    legacy = deepcopy(snapshot)
    del legacy["strategy"]["decisions"]["coverage_origins"]
    legacy["version"] = 15
    older = stack()
    older.restore(legacy)
    assert older.to_dict() == legacy
    restored = stack()
    restored.restore(snapshot)
    rebuilt = [*deepcopy(original), _reasoning("signed")]
    await restored.strategy(rebuilt)
    assert _result_of(rebuilt, "3").to_dict() == _result_of(messages, "3").to_dict()
    assert _result_of(rebuilt, "6").result == _result_of(original, "6").result


@pytest.mark.anyio
async def test_default_notice_and_mixed_batches_use_separate_record_paths():
    strategy = _composed(refetchable_tools=("search", "fetch"))
    messages = history()
    for n, tool in [(3, "write"), (4, "fetch")]:
        call, result = _exchange(f"extra{n}", tool, {}, "returned")
        messages[n * 2].contents.extend(call.contents)
        messages[n * 2 + 1].contents.extend(result.contents)
    _size(messages)
    worker = strategy._record_worker(2_000, lambda *_: None, lambda: True)
    batch, _, _ = worker._unrecorded_batch(messages, set())
    assert [g["start_index"] for g in batch] == [6]
    await strategy(messages)
    assert _result_of(messages, "3").result == _result_of(history(), "3").result
    assert _result_of(messages, "extra3").result == "returned"
    for call_id, tool in [("4", "search"), ("extra4", "fetch")]:
        assert f"Call {tool} again with the same arguments" in _result_of(messages, call_id).result


@pytest.mark.anyio
async def test_below_trigger_and_host_preserved_results_stay_intact():
    strategy = _composed(refetchable_tools={"search": NOTICE})
    messages = history("small")
    await strategy(messages)
    assert not strategy.refetchable_results_shortened
    messages = history()
    set_preserved(messages[7], preserved=True, reason="host")
    await strategy(messages)
    assert _result_of(messages, "3").result != NOTICE
    assert _result_of(messages, "4").result == NOTICE


def test_recall_ignores_refetchable_groups_for_size_count_and_overflow_relief():
    messages = history()
    size = _size(messages)
    strategy = _composed(refetchable_tools=("search",))
    middleware = _middleware(max_groups_before_record=2, pending_record_share=0.1)
    strategy.tool_results.bind_recall(middleware)
    assert not middleware.record_due(messages, max_input_tokens=size + 1)
    assert not middleware._record_due(messages, None, max_input_tokens=size - 1)
    assert not strategy.tool_results.record_pending(messages, max_input_tokens=size + 1)
    messages[6].contents.append(Content.from_function_call(call_id="write", name="write"))
    messages[7].contents.append(Content.from_function_result(call_id="write", result="saved"))
    _size(messages)
    assert not middleware.record_due(messages, max_input_tokens=size * 2)
    assert middleware.record_due(messages, max_input_tokens=size + 1)


@pytest.mark.anyio
async def test_restored_view_reuses_notices_on_the_next_turn(caplog):
    store = InMemoryViewStore()
    session = AgentSession(session_id="refetchable")
    original = [Message("user", ["Search"], message_id="request"), *history()]
    first = deepcopy(original)
    await _pass(SessionCompactionRegistry(stack, view_store=store), session, first)
    assert _result_of(first, "3").result == NOTICE
    later = [*deepcopy(original), Message("user", ["Next"], message_id="next")]
    with caplog.at_level(logging.INFO):
        await _pass(SessionCompactionRegistry(stack, view_store=store), session, later)
    assert _modes(caplog) == ["persisted view restored"]
    assert _result_of(later, "3").to_dict() == _result_of(first, "3").to_dict()


def _pointer(tool: str, result: Content) -> str | None:
    found = re.search(r"saved at (\S+)", str(result.result))
    return f"Removed. The {tool} result is saved at {found[1]}" if found else None


def _saved_history() -> list[Message]:
    """Every result but call 4's names a saved copy."""
    messages = history()
    for n in range(10):
        if n != 4:
            result = _result_of(messages, str(n))
            result.result = f"{result.result} saved at copies/{n}.md"
            assert result.items
            result.items[0].text = result.result
    _size(messages)
    return messages


def _pointing(**kwargs):
    return _composed(refetchable_tools={"search": NOTICE}, refetchable_notice=_pointer, **kwargs)


@pytest.mark.anyio
async def test_a_host_notice_keeps_the_reference_on_carried_and_stored_lists():
    original = _saved_history()
    strategy = _pointing()
    messages = deepcopy(original)
    await strategy(messages)
    expected = {
        "3": "Removed. The search result is saved at copies/3.md",
        "4": NOTICE,
        "5": "Removed. The search result is saved at copies/5.md",
    }
    for call_id, text in expected.items():
        result = _result_of(messages, call_id)
        assert result.result == text
        assert [item.text for item in result.items or []] == [text]

    # A host that stores the list may drop the hold: the reference must survive without it.
    for message in messages:
        set_preserved(message, preserved=False)
    carried = [_result_of(messages, call_id).to_dict() for call_id in expected]
    strategy._apply_refetchable(messages, _size(messages), 0)
    assert [_result_of(messages, call_id).to_dict() for call_id in expected] == carried

    restored = _pointing()
    restored.restore_session_state(deepcopy(strategy.session_state()))
    stored = deepcopy(original)
    _, replayed, _ = restored._apply_refetchable(stored, 0, 1)
    assert replayed
    assert {call_id: _result_of(stored, call_id).result for call_id in expected} == expected


@pytest.mark.anyio
async def test_notices_accepted_before_the_host_notice_still_replay():
    original = _saved_history()
    earlier = _composed(refetchable_tools={"search": NOTICE})
    await earlier(deepcopy(original))
    strategy = _pointing()
    strategy.restore_session_state(deepcopy(earlier.session_state()))
    stored = deepcopy(original)
    _, replayed, _ = strategy._apply_refetchable(stored, 0, 1)
    assert replayed
    assert [_result_of(stored, str(n)).result for n in (3, 4, 5)] == [NOTICE] * 3


@pytest.mark.anyio
async def test_a_carried_fixed_notice_is_not_replaced_by_a_shorter_host_notice():
    original = history()
    earlier = _composed(refetchable_tools={"search": NOTICE})
    messages = deepcopy(original)
    await earlier(messages)
    # A host that stores the list may drop the hold.
    for message in messages:
        set_preserved(message, preserved=False)

    strategy = _composed(
        refetchable_tools={"search": NOTICE}, refetchable_notice=lambda tool, result: "Short"
    )
    strategy.restore_session_state(deepcopy(earlier.session_state()))
    strategy._apply_refetchable(messages, _size(messages), 0)
    assert [_result_of(messages, str(n)).result for n in (3, 4, 5)] == [NOTICE] * 3


def test_a_fixed_notice_stays_when_the_host_notice_would_change_its_mind():
    def notice(tool: str, result: Content) -> str | None:
        return "Short" if len(str(result.result)) <= len(NOTICE) else None

    strategy = _composed(refetchable_tools={"search": NOTICE}, refetchable_notice=notice)
    messages = history()
    strategy._apply_refetchable(messages, _size(messages), 0)
    assert _result_of(messages, "3").result == NOTICE
    for message in messages:
        set_preserved(message, preserved=False)
    strategy._apply_refetchable(messages, _size(messages), 0)
    assert _result_of(messages, "3").result == NOTICE


@pytest.mark.parametrize(
    ("notice", "message"),
    [
        (lambda tool, result: f"Removed {len(str(result.result))}", "must return the same text"),
        (lambda tool, result: " ", "must be non-empty"),
    ],
)
def test_a_host_notice_that_cannot_be_kept_is_refused(notice, message):
    strategy = _composed(refetchable_tools=("search",), refetchable_notice=notice)
    messages = history()
    with pytest.raises(ValueError, match=message):
        strategy._apply_refetchable(messages, _size(messages), 0)


def test_a_host_notice_needs_tools_and_binds_persisted_views():
    with pytest.raises(ValueError, match="needs refetchable_tools"):
        _composed(refetchable_notice=_pointer)
    without = _composed(refetchable_tools={"search": NOTICE}).configuration_fingerprint()
    assert without and without != _pointing().configuration_fingerprint()


class _Pointer:
    def __init__(self, root: object) -> None:
        self.root = root

    def __call__(self, tool: str, result: Content) -> str | None:
        return f"See {self.root}"

    def notice(self, tool: str, result: Content) -> str | None:
        return f"See {self.root}"


def _keyword_pointer(root: object):
    def notice(tool: str, result: Content, *, folder: object = root) -> str | None:
        return f"See {folder}"

    return notice


def _default_pointer(root: object):
    def notice(tool: str, result: Content, folder: object = root) -> str | None:
        return f"See {folder}"

    return notice


def _closure_pointer(root: object):
    def notice(tool: str, result: Content) -> str | None:
        return f"See {root}"

    return notice


def _nested_pointer(root: object):
    inner = _closure_pointer(root)

    def notice(tool: str, result: Content) -> str | None:
        return inner(tool, result)

    return notice


_POINTERS = [
    _Pointer,
    lambda root: _Pointer(root).notice,
    lambda root: partial(_default_pointer(root)),
    _keyword_pointer,
    _default_pointer,
    _closure_pointer,
    _nested_pointer,
    lambda root: _Pointer(_closure_pointer(root)),
]


def _binding(notice) -> str | None:
    return _composed(
        refetchable_tools={"search": NOTICE}, refetchable_notice=notice
    ).configuration_fingerprint()


@pytest.mark.parametrize("kind", [str, Path])
@pytest.mark.parametrize("pointer", _POINTERS)
def test_the_settings_a_host_notice_carries_bind_persisted_views(pointer, kind):
    root = kind("old")
    first = _binding(pointer(root))
    # Using a path fills its caches, which are not a setting.
    assert str(root) == "old" and hash(root)
    assert first and first == _binding(pointer(root)) == _binding(pointer(kind("old")))
    assert first != _binding(pointer(kind("new")))


@pytest.mark.parametrize("pointer", _POINTERS)
def test_a_host_notice_with_unreadable_settings_declines_persisted_views(pointer):
    assert _binding(pointer(object())) is None
