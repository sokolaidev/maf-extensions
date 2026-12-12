"""Host exclusion strategies in the composed pass and the harness tool loop."""

from __future__ import annotations

import copy
import logging
from typing import Any

import pytest
from agent_framework import (
    AgentTriggeredCompactionStrategy,
    BaseChatClient,
    ChatMiddlewareLayer,
    ChatResponse,
    Content,
    FunctionInvocationLayer,
    InlineSkill,
    Message,
    SkillFrontmatter,
    SkillsProvider,
    UnloadSkillsCompactionStrategy,
    create_harness_agent,
)
from agent_framework._compaction import EXCLUDED_KEY, set_excluded
from agent_framework.exceptions import ChatClientInvalidRequestException
from test_call_carryover import _read
from test_pass_seconds import _ticking
from test_persisted_view_passes import _modes
from test_superseded import TOKENIZER, _composed, _exchange, _file_conversation, _on, _stale

from maf_compaction import (
    CompactionStack,
    InMemoryViewStore,
    RecallGate,
    SessionCompactionRegistry,
    SessionToolResultRecallMiddleware,
    ToolResultRecallMiddleware,
    make_session_recall_tool,
)
from maf_compaction._pass_seconds import PassSeconds
from maf_compaction._toolsummary import _reasoning_prefix_guarded

pytestmark = pytest.mark.anyio
_BODY = "The inventory skill body appears only while loaded."


class _Client(FunctionInvocationLayer, ChatMiddlewareLayer, BaseChatClient):
    def __init__(self) -> None:
        super().__init__()
        self.sent: list[list[Message]] = []
        self.choices: list[Any] = []

    async def _inner_get_response(
        self, *, messages: Any, stream: bool, options: Any, **kwargs: Any
    ) -> Any:
        self.sent.append(copy.deepcopy(messages))
        self.choices.append(options.get("tool_choice"))
        script = [
            ("load_skill", {"skill_name": "inventory"}),
            ("unload_skill", {"skill_name": "inventory"}),
            ("read", {}),
        ]
        call = len(self.sent)
        if call <= len(script):
            name, args = script[call - 1]
            response = Content.from_function_call(call_id=f"call-{call}", name=name, arguments=args)
        else:
            response = Content.from_text("Done.")
        return ChatResponse(messages=[Message("assistant", [response])])


@pytest.mark.parametrize("large_skill", [False, True])
async def test_harness_unloads_skill_before_next_request_and_restores_the_stored_view(
    large_skill: bool,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("maf_compaction._composed.PassSeconds", lambda: PassSeconds(_ticking()))
    trigger = AgentTriggeredCompactionStrategy(UnloadSkillsCompactionStrategy())
    store = InMemoryViewStore()
    client = _Client()
    skill = InlineSkill(
        frontmatter=SkillFrontmatter(name="inventory", description="Inventory lookup"),
        instructions=_BODY * (14 if large_skill else 1),
    )

    def build() -> CompactionStack:
        gate = RecallGate()
        return CompactionStack(
            _composed(host_strategies={"unload-v1": trigger}),
            gate,
            ToolResultRecallMiddleware(
                trigger_fraction=0.78 if large_skill else 1.0,
                max_input_tokens=2000,
                max_groups_before_record=3,
                tokenizer=TOKENIZER,
                arm=gate.arm,
                disarm=gate.disarm,
            ),
        )

    def harness() -> Any:
        registry = SessionCompactionRegistry(build, view_store=store)
        return create_harness_agent(
            client,
            name="unloader",
            disable_compaction=True,
            disable_todo=True,
            disable_web_search=True,
            disable_mode=True,
            disable_file_memory=True,
            skills_provider=SkillsProvider(skill, disable_load_skill_approval=True),
            tools=[trigger.tool, _read, make_session_recall_tool(registry)],
            middleware=[SessionToolResultRecallMiddleware(registry, compact_before=True)],
        )

    agent = harness()
    session = agent.create_session()
    with caplog.at_level(logging.INFO, logger="maf_compaction"):
        await agent.run("Inspect inventory.", session=session)
        await harness().run("Continue.", session=session)
    assert len(client.sent) == 5

    def skill_text(messages: list[Message]) -> bool:
        return any(_BODY in str(m.to_dict()) for m in messages)

    assert [skill_text(sent) for sent in client.sent] == [False, True, False, False, False]
    assert all(c.call_id != "call-1" for sent in client.sent[2:] for m in sent for c in m.contents)
    prefix = [[c.to_dict() for c in m.contents] for m in client.sent[2]]
    for later in client.sent[3:]:
        assert [[c.to_dict() for c in m.contents] for m in later[: len(prefix)]] == prefix
    assert any(" host=" in r.getMessage() for r in caplog.records)
    assert _modes(caplog)[-1] == "persisted view restored"
    assert sum("host edits: groups=1" in r.getMessage() for r in caplog.records) == 1
    assert all("recall" not in str(choice) for choice in client.choices[:4]), client.choices
    assert ("recall" in str(client.choices[-1])) == large_skill
    with pytest.raises(ChatClientInvalidRequestException, match="requires client-managed history"):
        await agent.run("Continue.", session=session, options={"store": True})


@pytest.mark.parametrize("bad", ["partial", "content", "insert", "reinclude"])
async def test_invalid_host_edit_cannot_leak_into_the_prompt(bad: str) -> None:
    async def stage(messages: list[Message]) -> bool:
        if bad == "partial":
            set_excluded(messages[1], excluded=True)
        elif bad == "content":
            messages[1].contents[0].arguments = {"changed": True}
        elif bad == "insert":
            messages.append(Message("user", ["other"]))
        else:
            set_excluded(messages[0], excluded=False)
        return True

    messages = [Message("user", ["hello"]), *_exchange("r", "read", {}, "result")]
    set_excluded(messages[0], excluded=True, reason="external")
    with pytest.raises(ValueError, match="Host compaction"):
        await _composed(host_strategies={"test": stage})(messages)
    assert len(messages) == 3 and messages[0].additional_properties[EXCLUDED_KEY]
    assert not messages[1].additional_properties.get(EXCLUDED_KEY)
    assert messages[1].contents[0].arguments == {}


async def test_consumed_trigger_with_no_exclusions_survives_session_restore() -> None:
    calls: list[int] = []

    async def observe(messages: list[Message]) -> bool:
        calls.append(len(messages))
        return False

    def strategy(key: str) -> Any:
        return _composed(host_strategies={key: AgentTriggeredCompactionStrategy(observe)})

    original = [Message("user", ["hello"]), *_exchange("trigger", "compact_context", {}, "done")]
    first = strategy("v1")
    assert await first.compact_before(copy.deepcopy(original), options={})
    same = strategy("v1")
    fingerprint = first.configuration_fingerprint()
    assert fingerprint is not None
    assert same.configuration_fingerprint() == fingerprint
    same.restore_session_state(first.session_state())
    assert not await same.compact_before(copy.deepcopy(original), options={})
    assert len(calls) == 1

    changed = strategy("v2")
    assert changed.configuration_fingerprint() != fingerprint
    changed.restore_session_state(first.session_state())
    assert await changed.compact_before(copy.deepcopy(original), options={})
    assert len(calls) == 2


async def test_resource_edit_precedes_host_exclusion_and_replay_skips_the_original() -> None:
    observed: list[bool] = []

    async def exclude_shortened(messages: list[Message]) -> bool:
        if messages[2].additional_properties.get(EXCLUDED_KEY):
            return False
        observed.append(_stale(messages, "r1", by="w1"))
        for message in messages[2:4]:
            set_excluded(message, excluded=True)
        return True

    strategy = _on(host_strategies={"reads": exclude_shortened})
    raw = _file_conversation()
    first = copy.deepcopy(raw)
    await strategy.compact_before(first, options={})
    assert observed == [True]
    restored = _on(host_strategies={"reads": exclude_shortened})
    restored.restore_session_state(strategy.session_state())
    await restored.compact_before(raw, options={})
    assert observed == [True]
    assert all(m.additional_properties[EXCLUDED_KEY] for m in raw[2:4])
    assert not _stale(raw, "r1", by="w1")


async def test_replay_does_not_hide_a_different_result_reusing_the_same_call_id() -> None:
    async def exclude_original(messages: list[Message]) -> bool:
        if messages[-1].contents[0].result == "original":
            for message in messages[-2:]:
                set_excluded(message, excluded=True)
            return True
        return False

    strategy = _composed(host_strategies={"original": exclude_original})
    original = _exchange("r", "read", {}, "original")
    await strategy(original)
    changed = _exchange("r", "read", {}, "changed")
    await strategy(changed)
    assert not any(m.additional_properties.get(EXCLUDED_KEY) for m in changed)


async def test_host_snapshot_version_is_required_only_after_the_trigger() -> None:
    trigger = AgentTriggeredCompactionStrategy(UnloadSkillsCompactionStrategy())

    def build() -> CompactionStack:
        gate = RecallGate()
        return CompactionStack(
            _composed(host_strategies={"unload": trigger}),
            gate,
            ToolResultRecallMiddleware(
                trigger_fraction=1, max_input_tokens=2000, tokenizer=TOKENIZER, arm=gate.arm
            ),
        )

    stack = build()
    assert stack.to_dict()["version"] == 11
    await stack.strategy(_exchange("u", "unload_skill", {"skill_name": "inventory"}, "done"))
    snapshot = stack.to_dict()
    assert snapshot["version"] == 15
    restored = build()
    restored.restore(snapshot)
    assert restored.to_dict() == snapshot


async def test_later_trigger_excludes_the_original_resource_on_rebuild() -> None:
    async def exclude(messages: list[Message]) -> bool:
        for message in messages[2:4]:
            set_excluded(message, excluded=True)
        return True

    def build() -> Any:
        return _on(host_strategies={"reads": AgentTriggeredCompactionStrategy(exclude)})

    strategy = build()
    raw = _file_conversation()
    carried = copy.deepcopy(raw)
    await strategy.compact_before(carried, options={})
    assert _stale(carried, "r1", by="w1")
    trigger = _exchange("c", "compact_context", {}, "done")
    carried.extend(copy.deepcopy(trigger))
    await strategy.compact_before(carried, options={})
    assert all(m.additional_properties[EXCLUDED_KEY] for m in carried[2:4])
    rebuilt = build()
    rebuilt.restore_session_state(strategy.session_state())
    raw.extend(trigger)
    await rebuilt.compact_before(raw, options={})
    assert all(m.additional_properties.get(EXCLUDED_KEY) for m in raw[2:4])
    assert not _stale(raw, "r1", by="w1")


async def test_nonportable_group_can_stay_but_cannot_be_excluded() -> None:
    async def stage(messages: list[Message]) -> bool:
        if len(messages) == 2:
            return False
        for message in messages[:2]:
            set_excluded(message, excluded=True)
        return True

    strategy = _composed(host_strategies={"test": stage})
    messages = _exchange("r", "read", {}, "value")
    messages[1].contents[0].result = float("nan")
    await strategy(messages)
    messages.append(Message("user", ["Continue"]))
    with pytest.raises(ValueError, match="uniquely identified"):
        await strategy(messages)


async def test_signed_reasoning_defers_new_exclusion_and_trigger_consumption() -> None:
    async def exclude(messages: list[Message]) -> bool:
        for message in messages[:2]:
            set_excluded(message, excluded=True)
        return True

    strategy = _composed(host_strategies={"test": AgentTriggeredCompactionStrategy(exclude)})
    raw = [*_exchange("r", "read", {}, "value"), *_exchange("c", "compact_context", {}, "done")]
    raw[2].contents.insert(0, Content.from_text_reasoning(text="thinking", protected_data="signed"))
    guarded = copy.deepcopy(raw)
    await strategy(guarded)
    assert not guarded[0].additional_properties.get(EXCLUDED_KEY)
    assert "host_exclusions" not in strategy.session_state()["decisions"]
    with _reasoning_prefix_guarded(False):
        await strategy(copy.deepcopy(raw))
    await strategy(raw)
    assert raw[0].additional_properties.get(EXCLUDED_KEY)
