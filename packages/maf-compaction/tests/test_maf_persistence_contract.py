"""Check the persistence adapter against the installed MAF run and history contracts."""

import ast
import asyncio
from pathlib import Path

import pytest
from agent_framework import ChatContext, ChatResponse, Content, Message, SessionContext
from agent_framework._agents import _PREPARED_PER_SERVICE_CALL_HISTORY_CONTEXT_KEY
from agent_framework._sessions import (
    _defer_run_persistence,
    _response_contains_follow_up_request,
    _run_identity_scope,
    _RunPersistenceGate,
    _split_service_call_messages,
)

from maf_compaction import _maf_persistence as compat


def test_private_persistence_imports_stay_in_the_adapter():
    adapter = Path(compat.__file__)
    private = {"agent_framework._agents", "agent_framework._sessions"}
    for path in adapter.parent.rglob("*.py"):
        if path == adapter:
            continue
        for node in ast.walk(ast.parse(path.read_bytes())):
            if isinstance(node, ast.Import):
                assert not private.intersection(name.name for name in node.names), path
            elif isinstance(node, ast.ImportFrom):
                assert node.module not in private, path
                if node.module == "agent_framework":
                    assert not private.intersection(
                        f"agent_framework.{name.name}" for name in node.names
                    ), path


@pytest.mark.anyio
@pytest.mark.parametrize("release", [False, True])
async def test_nested_attempt_waits_for_its_owner_only(release):
    owner = object()
    outer = _RunPersistenceGate()
    outer.bind_owner(owner)
    writes = []

    async def attempt():
        run = compat.current_run_identity()

        async def write():
            writes.append("owner" if run is owner else "sibling")

        assert _defer_run_persistence(write)
        assert not writes

    with _run_identity_scope(owner), outer:
        assert compat.current_run_identity() is owner
        await compat.run_with_deferred_persistence(attempt, restore=None)
        assert not writes
        with _run_identity_scope(object()):
            assert compat.deferred_history_for(SessionContext(input_messages=[])) is None
            await compat.run_with_deferred_persistence(attempt, restore=None)
            assert writes == ["sibling"]
        assert compat.current_run_identity() is owner
    if not release:
        outer.drop()
    await outer.flush()
    await outer.flush()
    assert writes == (["sibling", "owner"] if release else ["sibling"])


@pytest.mark.anyio
@pytest.mark.parametrize("error", [ValueError, asyncio.CancelledError])
async def test_rejection_restores_the_request_and_leaves_the_outer_gate_active(error):
    events = []
    outer = _RunPersistenceGate()

    async def rejected():
        events.append("rejected")

    async def accepted():
        events.append("accepted")

    async def attempt():
        assert _defer_run_persistence(rejected)
        raise error

    with outer:
        with pytest.raises(error):
            await compat.run_with_deferred_persistence(
                attempt, restore=lambda: events.append("restore")
            )
        assert _defer_run_persistence(accepted)
        assert events == ["restore"]
    await outer.flush()
    assert events == ["restore", "accepted"]


@pytest.mark.anyio
async def test_store_failure_after_acceptance_does_not_restore_the_request():
    async def persist():
        raise OSError("store unavailable")

    async def attempt():
        assert _defer_run_persistence(persist)

    with pytest.raises(OSError, match="store unavailable"):
        await compat.run_with_deferred_persistence(
            attempt, restore=lambda: pytest.fail("rolled back")
        )


@pytest.mark.parametrize(
    ("part", "expected"),
    [
        (Content.from_text("done"), False),
        (Content.from_function_call("a", "lookup", informational_only=True), False),
        (Content.from_function_call("b", "lookup"), True),
        (
            Content.from_function_approval_request(
                "c", Content.from_function_call("c", "lookup", id="c")
            ),
            True,
        ),
    ],
)
def test_public_follow_up_predicate_agrees_with_maf(part, expected):
    response = ChatResponse(messages=[Message("assistant", "first"), Message("assistant", [part])])
    assert compat.requires_follow_up(response) is expected
    assert _response_contains_follow_up_request(response) is expected


def test_history_split_preserves_origins_and_the_original_input():
    original = Message("user", "current")
    replay = compat.as_compaction_context(original)
    assert replay is not original and replay.contents is original.contents
    summary = Message("assistant", "summary")
    summary.additional_properties["_attribution"] = {
        "source_id": "prior",
        "origin_session_ids": ["one"],
    }
    compat.mark_compaction_context(summary)
    assert summary.additional_properties["_attribution"]["origin_session_ids"] == ["one"]
    inputs, context = _split_service_call_messages([summary, replay, original])
    assert inputs == [original]
    assert context == {"maf_compaction_context": [summary, replay]}


@pytest.mark.anyio
async def test_replay_requires_prepared_local_history_and_the_same_run_and_gate():
    owner = object()
    gate = _RunPersistenceGate()
    gate.bind_owner(owner)
    run = SessionContext(input_messages=[])
    assert compat.deferred_history_for(run) is None
    with _run_identity_scope(owner), gate:
        middleware = compat.deferred_history_for(run)
        assert middleware is not None
        run.extend_middleware("first", [middleware])
        assert compat.deferred_history_for(run) is None

        async def send(text):
            chat = ChatContext(None, [Message("user", text)], {})
            seen = []

            async def answer():
                seen.extend(m.text for m in chat.messages)
                call = Content.from_function_call(text, "lookup")
                chat.result = ChatResponse(messages=Message("assistant", [call]))

            await middleware.process(chat, answer)
            assert [m.text for m in chat.messages] == [text]
            return seen

        assert await send("remote") == ["remote"]
        run.metadata[_PREPARED_PER_SERVICE_CALL_HISTORY_CONTEXT_KEY] = SessionContext(
            input_messages=[]
        )
        assert await send("local") == ["local"]
        with _run_identity_scope(object()):
            assert await send("sibling") == ["sibling"]
        other = _RunPersistenceGate()
        other.bind_owner(owner)
        with other:
            assert await send("different gate") == ["different gate"]
        assert await send("next") == ["local", "", "next"]
    gate.drop()
