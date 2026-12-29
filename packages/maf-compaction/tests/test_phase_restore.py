"""A phase restores saved state only when it is not what the cached stack last wrote."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest
from agent_framework import Agent, AgentContext, AgentSession
from test_record_budget import _history, _Summarizer
from test_session import Model, build_stack

from maf_compaction import SessionCompactionRegistry
from maf_compaction._session import CompactionStack, _RecordMergeRunMiddleware

pytestmark = pytest.mark.anyio


async def test_a_phase_under_background_merging_restores_only_state_the_stack_did_not_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    restores: list[dict[str, Any]] = []
    restore = CompactionStack.restore

    def counted(self: CompactionStack, data: dict[str, Any]) -> None:
        restores.append(data)
        restore(self, data)

    monkeypatch.setattr(CompactionStack, "restore", counted)
    registry = SessionCompactionRegistry(lambda: build_stack(_Summarizer(), budget=100_000))
    session = AgentSession()
    messages = _history(2)
    context = AgentContext(agent=Agent(client=Model()), messages=messages, session=session)
    key = registry.state_key

    async def run() -> None:
        with registry.activate(session) as stack:
            await stack.strategy(messages)
        first = stack
        for _ in range(3):
            with registry.activate(session) as stack:
                assert stack is first
        assert restores == []

        # A host's edit in place is read, as is a snapshot put in the saved one's place.
        session.state[key]["strategy"]["shed_ids"].append("edited")
        with registry.activate(session) as stack:
            assert stack.strategy._shed_ids == {"edited"}  # pyright: ignore[reportAttributeAccessIssue, reportPrivateUsage]
        assert len(restores) == 1
        replaced = deepcopy(session.state[key])
        replaced["strategy"]["shed_ids"] = ["replaced"]
        session.state[key] = replaced
        with registry.activate(session) as stack:
            assert stack.strategy._shed_ids == {"replaced"}  # pyright: ignore[reportAttributeAccessIssue, reportPrivateUsage]
        assert len(restores) == 2

        # An equal copy of the stack's own snapshot is still the state it holds.
        session.state[key] = deepcopy(session.state[key])
        with registry.activate(session):
            pass
        assert len(restores) == 2

    await _RecordMergeRunMiddleware(registry, defer_stored_chain=False).process(context, run)


async def test_a_phase_without_background_merging_restores_every_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    restores: list[dict[str, Any]] = []
    restore = CompactionStack.restore

    def counted(self: CompactionStack, data: dict[str, Any]) -> None:
        restores.append(data)
        restore(self, data)

    monkeypatch.setattr(CompactionStack, "restore", counted)
    registry = SessionCompactionRegistry(lambda: build_stack(_Summarizer(), budget=100_000))
    session = AgentSession()
    with registry.activate(session) as stack:
        await stack.strategy(_history(2))
    for _ in range(2):
        with registry.activate(session):
            pass
    assert len(restores) == 2
