"""Host exclusion strategies in the composed pass and the harness tool loop."""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import threading
from typing import Any

import pytest
from agent_framework import (
    AgentTriggeredCompactionStrategy,
    BaseChatClient,
    ChatContext,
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
from agent_framework._compaction import (
    EXCLUDE_REASON_KEY,
    EXCLUDED_KEY,
    GROUP_ANNOTATION_KEY,
    SUMMARY_OF_GROUP_IDS_KEY,
    SUMMARY_OF_MESSAGE_IDS_KEY,
    group_messages,
    set_excluded,
)
from agent_framework._types import SKILL_CONTEXT_NAME_KEY
from agent_framework.exceptions import ChatClientInvalidRequestException
from test_call_carryover import _read
from test_pass_seconds import _ticking
from test_persisted_view_passes import _modes
from test_record_instruction import record
from test_refetchable import history as refetch_history
from test_superseded import TOKENIZER, _composed, _exchange, _file_conversation, _on, _stale
from test_toolsummary import _TABLE_HEADER, _conversation, _quota_rows, _record_messages

from maf_compaction import (
    CompactionMiddlewareProvider,
    CompactionStack,
    InMemoryViewStore,
    RecallGate,
    RecordAwareUnloadSkillsCompactionStrategy,
    SessionCompactionRegistry,
    SessionToolResultRecallMiddleware,
    ToolResultRecallMiddleware,
    _artifacts,
    _usersummary,
    make_recall_tool,
    make_session_recall_tool,
    set_preserved,
)
from maf_compaction._handed_form import handed_form
from maf_compaction._host_exclusions import HostDecisions, host_exclusions, replay_exclusions
from maf_compaction._pass_seconds import PassSeconds
from maf_compaction._preserve import HOST_EXCLUSION, is_host_excluded
from maf_compaction._record_replay import RECORD_ANCHOR_EXCLUDE_REASON, window_message_key
from maf_compaction._request import RECALL_PROMPT_KEY
from maf_compaction._tool_rounds import SettledTools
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
            context_providers=[
                CompactionMiddlewareProvider(
                    [SessionToolResultRecallMiddleware(registry, compact_before=True)]
                )
            ],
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


@pytest.mark.parametrize("record_aware", [False, True])
async def test_harness_skill_unload_after_record_loss(
    record_aware: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    selector = (
        RecordAwareUnloadSkillsCompactionStrategy
        if record_aware
        else UnloadSkillsCompactionStrategy
    )
    trigger = AgentTriggeredCompactionStrategy(selector())
    first = _composed(host_strategies={"unload": trigger})
    gate = RecallGate()
    stack = CompactionStack(
        first,
        gate,
        ToolResultRecallMiddleware(
            trigger_fraction=1.0, max_input_tokens=2000, tokenizer=TOKENIZER, arm=gate.arm
        ),
    )
    registry = SessionCompactionRegistry(lambda: stack)
    before = first.compact_before
    raw: list[Message] = []
    state: dict[str, Any] = {}

    async def with_record(messages: list[Message], *, options: dict[str, Any]) -> bool:
        if not any(
            c.type == "function_result" and c.call_id == "call-2" for c in messages[-1].contents
        ):
            return await before(messages, options=options)
        raw.extend(copy.deepcopy(messages))
        trigger_at = next(
            i for i, m in enumerate(messages) if any(c.call_id == "call-2" for c in m.contents)
        )
        prefix = messages[:trigger_at] + _record_messages("load_skill: " + _BODY)
        first.tool_results.keep_head_groups = 0
        first.tool_results.trigger_fraction = 0.001
        await first.tool_results(prefix)
        hidden = [m for m in prefix if any(c.call_id == "call-1" for c in m.contents)]
        assert len(hidden) == 2 and all(
            m.additional_properties.get(EXCLUDE_REASON_KEY) == RECORD_ANCHOR_EXCLUDE_REASON
            for m in hidden
        )
        messages[:trigger_at] = prefix
        changed = await before(messages, options=options)
        state.update(json.loads(json.dumps(first.session_state())))
        assert all(is_host_excluded(m) == record_aware for m in hidden)
        return changed

    monkeypatch.setattr(first, "compact_before", with_record)
    client = _Client()
    skill = InlineSkill(
        frontmatter=SkillFrontmatter(name="inventory", description="Inventory lookup"),
        instructions=_BODY,
    )
    agent = create_harness_agent(
        client,
        name="unloader",
        disable_compaction=True,
        disable_todo=True,
        disable_web_search=True,
        disable_mode=True,
        disable_file_memory=True,
        skills_provider=SkillsProvider(skill, disable_load_skill_approval=True),
        tools=[trigger.tool, _read],
        middleware=[SessionToolResultRecallMiddleware(registry, compact_before=True)],
    )
    await agent.run("Inspect inventory.", session=agent.create_session())
    assert _BODY in str([m.to_dict() for m in client.sent[1]])
    assert not any(c.call_id == "call-1" for m in client.sent[2] for c in m.contents)
    assert state["decisions"]["host_exclusions"]["consumed"]
    restored = _composed(host_strategies={"unload": AgentTriggeredCompactionStrategy(selector())})
    restored.restore_session_state(state)
    raw.append(Message("user", ["Load inventory again."]))
    reloaded = _exchange("again", "load_skill", {"skill_name": "inventory"}, _BODY)
    reloaded[-1].contents[0].additional_properties[SKILL_CONTEXT_NAME_KEY] = "inventory"
    raw.extend(reloaded)
    await restored.compact_before(raw, options={})
    assert not any(m.additional_properties.get(EXCLUDED_KEY) for m in reloaded)
    load = [m for m in raw if any(c.call_id == "call-1" for c in m.contents)]
    assert len(load) == 2 and all(
        bool(m.additional_properties.get(EXCLUDED_KEY)) == record_aware for m in load
    )


async def test_record_aware_unload_matches_provenance_and_respects_other_owners() -> None:
    trigger = AgentTriggeredCompactionStrategy(
        RecordAwareUnloadSkillsCompactionStrategy(tool_name="forget")
    )
    groups = {
        name: _exchange(name, "read_skill_resource", {"skill_name": "inventory"}, "resource")
        for name in ("matching", "other", "missing", "failed", "partial", "external", "held")
    }
    for name, members in groups.items():
        result = members[-1].contents[0]
        if name != "missing":
            result.additional_properties[SKILL_CONTEXT_NAME_KEY] = (
                "other" if name == "other" else "inventory"
            )
        for message in members:
            set_excluded(message, excluded=True, reason=RECORD_ANCHOR_EXCLUDE_REASON)
    groups["failed"][-1].contents[0].exception = "failed"
    set_excluded(groups["partial"][0], excluded=False)
    set_excluded(groups["external"][0], excluded=True, reason="external")
    set_preserved(groups["held"][0], preserved=True, reason="application")
    unload = _exchange("u", "forget", {"skill_name": "inventory"}, "done")
    unload[0].contents.insert(0, Content.from_text_reasoning(text="think", protected_data="signed"))
    unload[-1].contents[0].items = await trigger.tool.invoke(arguments={"skill_name": "inventory"})
    messages = [m for members in groups.values() for m in members] + unload
    strategy = _composed(host_strategies={"unload": trigger})
    await strategy(messages)
    assert all(is_host_excluded(m) for m in groups["matching"])
    for name, members in groups.items():
        if name != "matching":
            assert not any(is_host_excluded(m) for m in members), name
    assert groups["external"][0].additional_properties[EXCLUDE_REASON_KEY] == "external"
    assert not groups["partial"][0].additional_properties.get(EXCLUDED_KEY)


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
    assert snapshot["version"] == 16
    restored = build()
    restored.restore(snapshot)
    assert restored.to_dict() == snapshot


@pytest.mark.parametrize("direct", [True, False])
async def test_later_trigger_excludes_the_original_resource_on_rebuild(direct: bool) -> None:
    async def exclude(messages: list[Message]) -> bool:
        for message in messages[2:4]:
            set_excluded(message, excluded=True)
        return True

    def build() -> Any:
        return _on(host_strategies={"reads": AgentTriggeredCompactionStrategy(exclude)})

    async def run(strategy: Any, history: list[Message]) -> None:
        if direct:
            await strategy(history)
        else:
            await strategy.compact_before(history, options={})

    strategy = build()
    raw = _file_conversation()
    carried = copy.deepcopy(raw)
    await run(strategy, carried)
    assert _stale(carried, "r1", by="w1")
    trigger = _exchange("c", "compact_context", {}, "done")
    carried.extend(copy.deepcopy(trigger))
    await run(strategy, carried)
    assert all(m.additional_properties[EXCLUDED_KEY] for m in carried[2:4])
    rebuilt = build()
    rebuilt.restore_session_state(strategy.session_state())
    raw.extend(trigger)
    await run(rebuilt, raw)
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


def test_record_gap_key_survives_host_exclusion_only_without_reasoning() -> None:
    message = _exchange("c", "read", {}, "value")[0]
    before = window_message_key(message)
    set_excluded(message, excluded=True, reason=HOST_EXCLUSION)
    assert window_message_key(message) == before
    assert window_message_key(message, users=True) == before
    message.contents.append(Content.from_text_reasoning(text="thinking", protected_data="signed"))
    hidden = window_message_key(message)
    set_excluded(message, excluded=False)
    assert window_message_key(message) != hidden


async def test_handed_rewrite_without_resources_matches_original_and_later_rewrite() -> None:
    async def exclude(messages: list[Message]) -> bool:
        for message in messages[:2]:
            set_excluded(message, excluded=True)
        return True

    def build() -> Any:
        return _composed(host_strategies={"unload": AgentTriggeredCompactionStrategy(exclude)})

    original = [*_exchange("r", "read", {}, "raw"), *_exchange("t", "compact_context", {}, "ok")]
    strategy = build()
    rewritten = copy.deepcopy(original)
    async with handed_form(rewritten):
        rewritten[1].contents[0].result = "first rewrite"
        await strategy.compact_before(rewritten, options={})
    for new_form in ("raw", "different rewrite"):
        later = copy.deepcopy(original)
        restored = build()
        restored.restore_session_state(strategy.session_state())
        async with handed_form(later):
            later[1].contents[0].result = new_form
            await restored.compact_before(later, options={})
        assert all(m.additional_properties.get(EXCLUDED_KEY) for m in later[:2])


async def test_appended_duplicate_keeps_first_exclusion_and_second_visible() -> None:
    async def exclude(messages: list[Message]) -> bool:
        set_excluded(messages[0], excluded=True)
        return True

    strategy = _composed(host_strategies={"remove": AgentTriggeredCompactionStrategy(exclude)})
    raw = [Message("user", ["same"]), *_exchange("c", "compact_context", {}, "done")]
    await strategy(copy.deepcopy(raw))
    raw.append(Message("user", ["same"]))
    await strategy(raw)
    assert raw[0].additional_properties.get(EXCLUDED_KEY)
    assert not raw[-1].additional_properties.get(EXCLUDED_KEY)


async def test_opaque_history_defers_host_without_consuming_trigger() -> None:
    seen: list[bool] = []

    async def stage(messages: list[Message]) -> bool:
        seen.append(True)
        return False

    strategy = _composed(host_strategies={"stage": AgentTriggeredCompactionStrategy(stage)})
    messages = [*_exchange("r", "read", {}, "raw"), *_exchange("c", "compact_context", {}, "done")]
    messages[1].contents[0].result = threading.Lock()
    await strategy(messages)
    assert not seen
    messages[1].contents[0].result = "portable"
    await strategy(messages)
    assert seen == [True]


@pytest.mark.parametrize("replacement", [True, 1.0])
async def test_host_argument_types_cannot_change(replacement: object) -> None:
    async def stage(messages: list[Message]) -> bool:
        messages[0].contents[0].arguments = {"count": replacement}
        return False

    messages = _exchange("r", "read", {"count": 1}, "raw")
    messages[1].contents[0].result = float("nan")
    with pytest.raises(ValueError, match="only exclude"):
        await _composed(host_strategies={"stage": stage})(messages)


async def test_excluding_last_reasoning_group_preserves_the_remaining_prefix() -> None:
    async def stage(messages: list[Message]) -> bool:
        for m in messages[:2]:
            set_excluded(m, excluded=True)
        return True

    messages = _exchange("r", "read", {}, "raw")
    messages[0].contents.insert(
        0, Content.from_text_reasoning(text="thinking", protected_data="signed")
    )
    await _composed(host_strategies={"stage": stage})(messages)
    assert all(m.additional_properties.get(EXCLUDED_KEY) for m in messages)


@pytest.mark.parametrize("remaining", [0, 1])
async def test_coverage_reask_names_only_remaining_host_targets(remaining: int) -> None:
    async def exclude(messages: list[Message]) -> bool:
        for msg in messages:
            if any(c.call_id == "call_0" for c in msg.contents):
                set_excluded(msg, excluded=True)
        return True

    strategy = _composed(host_strategies={"hide": exclude})
    gate = RecallGate()
    middleware = ToolResultRecallMiddleware(
        max_input_tokens=2000,
        tokenizer=TOKENIZER,
        arm=gate.arm,
        disarm=gate.disarm,
        reforce=strategy.tool_results.take_reforce,
    )
    CompactionStack(strategy, gate, middleware)
    messages = _conversation(1 + remaining, payload_chars=0)

    def targets() -> set[str]:
        spans = group_messages(messages)
        keys = strategy.tool_results._coverage_keys(messages, spans)
        return {keys[g["start_index"]] for g in spans if g["kind"] == "tool_call"}

    strategy.tool_results._uncovered = targets()
    strategy.tool_results._reforce_or_settle(0)
    if remaining == 0:
        messages.extend(_conversation(1, first_turn=1, payload_chars=0)[-3:])
        strategy.tool_results._uncovered.update(targets())
    middleware._force_next = middleware._reforce_next = True
    middleware._feedback = strategy.tool_results.recall_feedback(messages)
    assert "lookup_0" in middleware._feedback
    ctx = ChatContext(None, messages, {"tools": [make_recall_tool(gate)]}, stream=False)
    ctx.kwargs["compaction_strategy"] = strategy
    sent: list[str] = []

    async def send() -> None:
        await ctx.kwargs["compaction_strategy"](ctx.messages)
        instructions = [
            m.text for m in ctx.messages if m.additional_properties.get(RECALL_PROMPT_KEY)
        ]
        pinned = "required" in str(ctx.options.get("tool_choice"))
        sent.append(str(instructions) if pinned else "ordinary")
        ctx.result = ChatResponse(
            messages=[Message("assistant", [record() if pinned else "answer"])]
        )

    await middleware.process(ctx, send)
    if remaining == 0:
        assert not strategy.tool_results.record_pending(messages)
    assert len(sent) == 1
    assert "lookup_0" not in sent[0]
    assert ("lookup_1" in sent[0]) == bool(remaining)
    assert (sent == ["ordinary"]) == (remaining == 0)


@pytest.mark.parametrize("renumber", [False, True])
async def test_host_targets_keep_values_shed_before_a_later_unload(renumber: bool) -> None:
    async def exclude(messages: list[Message]) -> bool:
        for msg in messages:
            if any(c.call_id == "call_1" for c in msg.contents):
                set_excluded(msg, excluded=True)
        return True

    def build() -> Any:
        return _composed(host_strategies={"hide": exclude})

    first = build()
    original = _conversation(2, payload_chars=0)
    rebuilt = _conversation(1, first_turn=1, payload_chars=0)
    if renumber:
        for history in (original, rebuilt):
            for message in history:
                message.message_id = None
    first.tool_results._capture_value_targets(original)
    assert first.tool_results.decision_state().value_targets == frozenset({"CODE-0", "CODE-1"})
    restored = build()
    restored.restore_session_state(first.session_state())
    await restored(rebuilt)
    assert restored.tool_results.decision_state().value_targets == frozenset({"CODE-0"})


async def test_rewritten_group_cannot_claim_an_unrelated_original() -> None:
    async def exclude(messages: list[Message]) -> bool:
        set_excluded(messages[0], excluded=True)
        return True

    def build() -> Any:
        return _composed(host_strategies={"hide": AgentTriggeredCompactionStrategy(exclude)})

    raw = [
        Message("user", ["A"]),
        Message("assistant", ["ok"]),
        Message("user", ["B"]),
        *_exchange("trigger", "compact_context", {}, "done"),
    ]
    strategy = build()
    rewritten = copy.deepcopy(raw)
    async with handed_form(rewritten):
        rewritten[0].contents[0].text = "B"
        await strategy.compact_before(rewritten, options={})
    rebuilt = build()
    rebuilt.restore_session_state(strategy.session_state())
    await rebuilt.compact_before(raw, options={})
    assert raw[0].additional_properties.get(EXCLUDED_KEY)
    assert not raw[2].additional_properties.get(EXCLUDED_KEY)


async def test_mixed_exclusion_reasons_retire_recall_targets() -> None:
    async def exclude(messages: list[Message]) -> bool:
        set_excluded(messages[-1], excluded=True)
        return True

    strategy = _composed(host_strategies={"hide": exclude})
    messages = _conversation(1, payload_chars=0)
    strategy.tool_results._capture_value_targets(messages)
    assert strategy.tool_results.decision_state().value_targets == frozenset({"CODE-0"})
    set_excluded(messages[-2], excluded=True, reason="external")
    await strategy(messages)
    assert not strategy.tool_results.decision_state().value_targets


def test_host_capture_keeps_settled_results_attributable() -> None:
    async def keep(messages: list[Message]) -> bool:
        return False

    strategy = _composed(host_strategies={"keep": keep}).tool_results
    steady = SettledTools([], set(), 0, (), None, "", 0, 0, 0, False, [])
    history = _conversation(1, payload_chars=0)
    strategy._capture_value_targets(history, steady=steady)
    assert steady.target_end == 0
    history.extend(_conversation(1, first_turn=1, payload_chars=0)[-2:])
    strategy._capture_value_targets(history, steady=steady)
    assert {v for _, values in strategy.decision_state().value_sources for v in values} == {
        "CODE-0",
        "CODE-1",
    }


@pytest.mark.parametrize("exclude_tool", [True, False])
async def test_obsolete_recall_never_enters_record_compaction(
    monkeypatch: pytest.MonkeyPatch, exclude_tool: bool
) -> None:
    async def exclude(messages: list[Message]) -> bool:
        for msg in messages:
            if (exclude_tool and any(c.call_id == "call_0" for c in msg.contents)) or (
                not exclude_tool and msg.message_id == "u_0"
            ):
                set_excluded(msg, excluded=True)
        return True

    strategy = _composed(host_strategies={"hide": exclude}, overflow_policy="shed")
    gate = RecallGate()
    middleware = ToolResultRecallMiddleware(
        max_input_tokens=2000,
        tokenizer=TOKENIZER,
        trigger_fraction=1.0,
        record_instruction="Write a record. " * 600,
        arm=gate.arm,
        disarm=gate.disarm,
    )
    CompactionStack(strategy, gate, middleware)
    middleware._force_next = True
    messages = _conversation(2, payload_chars=0)
    ctx = ChatContext(None, messages, {"tools": [make_recall_tool(gate)]}, stream=False)
    ctx.kwargs["compaction_strategy"] = strategy
    record_passes: list[bool] = []
    original = strategy.tool_results.compact_against

    async def observe(history: list[Message], **kwargs: Any) -> bool:
        record_passes.append(any(m.additional_properties.get(RECALL_PROMPT_KEY) for m in history))
        return await original(history, **kwargs)

    monkeypatch.setattr(strategy.tool_results, "compact_against", observe)

    async def send() -> None:
        await ctx.kwargs["compaction_strategy"](ctx.messages)
        assert "required" not in str(ctx.options.get("tool_choice"))
        assert any(
            c.call_id == "call_1"
            for m in ctx.messages
            if not m.additional_properties.get(EXCLUDED_KEY)
            for c in m.contents
        )
        ctx.result = ChatResponse(messages=[Message("assistant", ["answer"])])

    await middleware.process(ctx, send)
    assert record_passes == [False]


@pytest.mark.parametrize("resource", [False, True])
async def test_queued_recall_keeps_signed_prefix_on_the_ordinary_retry(resource: bool) -> None:
    async def exclude_first(history: list[Message]) -> bool:
        set_excluded(history[1], excluded=True)
        return True

    async def unload_last(history: list[Message]) -> bool:
        for message in history[-2:]:
            set_excluded(message, excluded=True)
        return True

    strategy = _composed(
        host_strategies={"first": exclude_first, "last": unload_last}, overflow_policy="shed"
    )
    if resource:
        strategy = _on(host_strategies={"last": unload_last}, overflow_policy="shed")
    gate = RecallGate()
    middleware = ToolResultRecallMiddleware(
        max_input_tokens=2000,
        tokenizer=TOKENIZER,
        trigger_fraction=1.0,
        record_instruction="Write a record. " * 600,
        arm=gate.arm,
        disarm=gate.disarm,
    )
    CompactionStack(strategy, gate, middleware)
    middleware._force_next = True
    messages = _conversation(1, payload_chars=0)
    messages[2].contents.insert(
        0, Content.from_text_reasoning(text="think", protected_data="signed")
    )
    if resource:
        messages = _file_conversation(large=False)
        messages[-1].contents.append(
            Content.from_text_reasoning(text="think", protected_data="signed")
        )
        messages.extend(_exchange("unload", "other", {}, "ok"))
    ctx = ChatContext(None, messages, {"tools": [make_recall_tool(gate)]}, stream=False)
    ctx.kwargs["compaction_strategy"] = strategy

    async def send() -> None:
        await ctx.kwargs["compaction_strategy"](ctx.messages)
        assert "required" not in str(ctx.options.get("tool_choice"))
        assert not ctx.messages[1].additional_properties.get(EXCLUDED_KEY)
        if resource:
            assert not _stale(ctx.messages, "r1", by="w1")
        ctx.result = ChatResponse(messages=[Message("assistant", ["answer"])])

    await middleware.process(ctx, send)


@pytest.mark.parametrize("before_send", [False, True])
async def test_record_edit_preserves_the_original_for_a_later_unload(
    monkeypatch: pytest.MonkeyPatch,
    before_send: bool,
) -> None:
    async def exclude(history: list[Message]) -> bool:
        for message in history[:2]:
            set_excluded(message, excluded=True)
        return True

    def build() -> Any:
        return _composed(host_strategies={"unload": AgentTriggeredCompactionStrategy(exclude)})

    async def run(strategy: Any, history: list[Message]) -> None:
        if before_send:
            await strategy.compact_before(history, options={})
        else:
            await strategy(history)

    original = _exchange("r", "read", {}, "raw result")
    messages = copy.deepcopy(original)
    first = build()

    async def trim(history: list[Message], **kwargs: Any) -> bool:
        history[1].contents[0].result = "retained rows"
        return True

    monkeypatch.setattr(first.tool_results, "compact_against", trim)
    await run(first, messages)
    trigger = _exchange("t", "compact_context", {}, "done")
    messages.extend(copy.deepcopy(trigger))
    await run(first, messages)
    restored = build()
    restored.restore_session_state(first.session_state())
    original.extend(trigger)
    await run(restored, original)
    assert all(m.additional_properties.get(EXCLUDED_KEY) for m in original[:2])


async def test_explicit_host_reason_survives_loss_of_record_exclusion() -> None:
    async def select(history: list[Message]) -> bool:
        for message in history[:2]:
            set_excluded(message, excluded=True, reason="unload")
        return True

    def build() -> Any:
        return _composed(host_strategies={"select": AgentTriggeredCompactionStrategy(select)})

    raw = [*_exchange("r", "read", {}, "raw"), *_exchange("t", "compact_context", {}, "ok")]
    recorded = copy.deepcopy(raw)
    for message in recorded[:2]:
        set_excluded(message, excluded=True, reason="record")
    first = build()
    await first(recorded)
    restored = build()
    restored.restore_session_state(first.session_state())
    await restored(raw)
    assert all(m.additional_properties.get(EXCLUDED_KEY) for m in raw[:2])


@pytest.mark.parametrize("replace_copy", [False, True])
async def test_rebuilt_duplicates_cannot_inherit_a_missing_exclusion(replace_copy: bool) -> None:
    async def select(history: list[Message]) -> bool:
        set_excluded(history[0], excluded=True)
        return True

    def build() -> Any:
        return _composed(host_strategies={"select": AgentTriggeredCompactionStrategy(select)})

    raw = [
        Message("user", ["same"]),
        Message("user", ["same"]),
        *_exchange("t", "compact_context", {}, "ok"),
    ]
    first = build()
    await first(copy.deepcopy(raw))
    restored = build()
    restored.restore_session_state(first.session_state())
    shorter = raw[1:]
    if replace_copy:
        shorter.append(Message("user", ["same"]))
    await restored(shorter)
    assert not shorter[0].additional_properties.get(EXCLUDED_KEY)


async def test_restored_coverage_feedback_follows_renumbered_tool_results() -> None:
    async def keep(history: list[Message]) -> bool:
        return False

    def build() -> Any:
        strategy = _composed(host_strategies={"keep": keep})
        strategy.tool_results.trigger_fraction = 0.001
        return strategy

    raw = _conversation(2, payload_chars=0, record="OTHER-999")
    for message in raw:
        message.message_id = None
    strategy = build()
    initial = copy.deepcopy(raw)
    await strategy(initial)
    assert "lookup_1" in strategy.tool_results.recall_feedback(initial)
    restored = build()
    restored.restore_session_state(strategy.session_state())
    rebuilt = [Message("user", ["new prefix"]), *raw]
    feedback = restored.tool_results.recall_feedback(rebuilt)
    assert "lookup_0" in feedback and "lookup_1" in feedback
    for message in rebuilt:
        if any(c.call_id == "call_0" for c in message.contents):
            set_excluded(message, excluded=True, reason=HOST_EXCLUSION)
    await restored.tool_results._apply_host_targets(rebuilt)
    feedback = restored.tool_results.recall_feedback(rebuilt)
    assert "lookup_1" in feedback and "lookup_0" not in feedback


async def test_hidden_claim_before_signed_reasoning_commits_and_retires_feedback() -> None:
    async def claim(messages: list[Message]) -> bool:
        for message in messages[:2]:
            set_excluded(message, excluded=True, reason="host unload")
        return True

    strategy = _composed(host_strategies={"claim": AgentTriggeredCompactionStrategy(claim)})
    raw = [*_exchange("r", "read", {}, "value"), *_exchange("c", "compact_context", {}, "done")]
    raw[2].contents.insert(0, Content.from_text_reasoning(text="think", protected_data="signed"))
    for message in raw[:2]:
        set_excluded(message, excluded=True, reason="prior owner")
    tools = strategy.tool_results
    tools._uncovered = {tools._coverage_keys(raw, group_messages(raw))[0]}
    await strategy(raw)
    decisions = strategy.session_state()["decisions"]["host_exclusions"]
    assert decisions["excluded"] and decisions["consumed"]
    assert all(is_host_excluded(m) for m in raw[:2])
    assert not tools.recall_feedback(raw)


async def test_restored_feedback_for_shortened_and_raw_table() -> None:
    async def keep(messages: list[Message]) -> bool:
        return False

    strategy = _composed(host_strategies={"keep": keep})
    tools = strategy.tool_results
    tools.trigger_fraction = 0.001
    tools.record_target_tokens = 2000
    rows = _quota_rows()
    result = _TABLE_HEADER + "".join(rows)
    raw = _conversation(
        1,
        payload_chars=0,
        result_values=lambda _: result,
        record="\n" + _TABLE_HEADER + "".join(rows[:90]),
    )
    messages = copy.deepcopy(raw)
    await tools(messages)
    assert len(messages[5].contents[0].result) < len(result)
    gate = RecallGate()
    stack = CompactionStack(
        strategy,
        gate,
        ToolResultRecallMiddleware(max_input_tokens=2000, tokenizer=TOKENIZER, arm=gate.arm),
    )
    snapshot = stack.to_dict()
    assert snapshot["version"] == 16
    stack.restore(snapshot)
    assert stack.to_dict() == snapshot
    for history in (messages, raw):
        assert "lookup_0" in tools.recall_feedback(history)


async def test_user_summary_release_keeps_replayed_host_claim() -> None:
    async def claim(messages: list[Message]) -> bool:
        set_excluded(messages[0], excluded=True, reason="independent claim")
        return True

    raw = [Message("user", ["summarized"]), *_exchange("c", "compact_context", {}, "done")]
    set_excluded(raw[0], excluded=True, reason=_usersummary.EXCLUDE_REASON)
    _usersummary._mark_summarized_by(raw[0], "summary")
    first = copy.deepcopy(raw)
    decisions, _ = await host_exclusions(first, {"claim": claim}, HostDecisions(), {})
    replay_exclusions(raw, decisions, None)
    for messages in (first, raw):
        assert _usersummary._release_sources(messages, {"summary"})
        assert is_host_excluded(messages[0])
        assert _usersummary._excluded_for(messages[0]) is None


async def test_coverage_only_snapshot_requires_host_version() -> None:
    async def keep(messages: list[Message]) -> bool:
        return False

    strategy = _composed(host_strategies={"keep": keep})
    gate = RecallGate()
    stack = CompactionStack(
        strategy,
        gate,
        ToolResultRecallMiddleware(max_input_tokens=2000, tokenizer=TOKENIZER, arm=gate.arm),
    )
    strategy.tool_results.trigger_fraction = 0.001
    await strategy(_conversation(2, payload_chars=0, record="OTHER-999"))
    snapshot = stack.to_dict()
    decisions = snapshot["strategy"]["decisions"]
    assert "host_exclusions" not in decisions
    records = decisions["records"]
    records.pop("value_sources", None)
    records["value_targets"] = None
    assert records["uncovered"] and records["source_coverage"]
    stack.restore(snapshot)
    assert stack.to_dict()["version"] == 16


async def test_carried_capture_retires_original_value_target() -> None:
    async def claim(history: list[Message]) -> bool:
        for message in history:
            if any(part.call_id == "call_0" for part in message.contents):
                set_excluded(message, excluded=True)
        return True

    strategy = _composed(host_strategies={"claim": claim})
    messages = _conversation(2, payload_chars=0)
    async with handed_form(messages):
        result = next(
            part
            for message in messages
            for part in message.contents
            if part.type == "function_result" and part.call_id == "call_0"
        )
        result.result = "VALUE-900"
    tools = strategy.tool_results
    tools._capture_value_targets(messages)
    assert tools.decision_state().value_targets == frozenset({"VALUE-900", "CODE-1"})
    await strategy(messages)
    assert tools.decision_state().value_targets == frozenset({"CODE-1"})


async def test_queued_recall_keeps_refetchable_prefix_on_the_ordinary_retry() -> None:
    async def unload_last(history: list[Message]) -> bool:
        for message in history[-2:]:
            set_excluded(message, excluded=True)
        return True

    strategy = _composed(
        host_strategies={"last": unload_last},
        overflow_policy="shed",
        refetchable_tools={"search": "Refetch."},
    )
    gate = RecallGate()
    middleware = ToolResultRecallMiddleware(
        max_input_tokens=2000,
        tokenizer=TOKENIZER,
        trigger_fraction=1.0,
        record_instruction="Write a record. " * 600,
        arm=gate.arm,
        disarm=gate.disarm,
    )
    CompactionStack(strategy, gate, middleware)
    middleware._force_next = True
    messages = refetch_history(body="sample " * 22)
    messages[-1].contents.append(Content.from_text_reasoning(text="think", protected_data="signed"))
    messages.extend(_exchange("unload", "other", {}, "ok"))
    ctx = ChatContext(None, messages, {"tools": [make_recall_tool(gate)]}, stream=False)
    ctx.kwargs["compaction_strategy"] = strategy

    async def send() -> None:
        await ctx.kwargs["compaction_strategy"](ctx.messages)
        assert "required" not in str(ctx.options.get("tool_choice"))
        assert strategy.refetchable_results_shortened == 0
        ctx.result = ChatResponse(messages=[Message("assistant", ["answer"])])

    middleware_task = asyncio.current_task()
    budget_calls = []

    def request_budget() -> int:
        budget_calls.append(asyncio.current_task() is middleware_task)
        return 2000

    await middleware.process(ctx, send, request_budget=request_budget)
    assert budget_calls and all(budget_calls)
    assert not middleware.recall_disabled


@pytest.mark.parametrize("kind", ["record", "summary", "note"])
async def test_generated_message_before_unidentified_exclusion_is_not_a_rebuild_anchor(
    kind: str,
) -> None:
    async def claim(history: list[Message]) -> bool:
        set_excluded(next(m for m in history if m.text == "selected"), excluded=True)
        return True

    if kind == "record":
        inserted = Message(
            "assistant",
            [_artifacts.WRITTEN_RECORD_PREFIX],
            message_id="rec_ab",
            additional_properties={_artifacts.WRITTEN_RECORD_KEY: True},
        )
    else:
        summary = kind == "summary"
        inserted = Message(
            "user" if summary else "assistant",
            [_artifacts.USER_SUMMARY_MARKER if summary else _artifacts.ANSWERED_NOTE],
            message_id="summary_1" if summary else "anchored_1",
            additional_properties={
                GROUP_ANNOTATION_KEY: {
                    SUMMARY_OF_GROUP_IDS_KEY: ["group_earlier"],
                    SUMMARY_OF_MESSAGE_IDS_KEY: ["earlier"],
                }
            },
        )
    original = [
        Message("user", ["earlier"], message_id="earlier"),
        Message("user", ["selected"]),
        *_exchange("t", "compact_context", {}, "done"),
    ]
    annotated = copy.deepcopy(original)
    annotated.insert(1, inserted)
    stage = AgentTriggeredCompactionStrategy(claim)
    strategy = _composed(host_strategies={"select": stage})
    await strategy(annotated)
    decisions = HostDecisions.from_dict(strategy.session_state()["decisions"]["host_exclusions"])
    assert decisions.consumed and is_host_excluded(annotated[2])
    replay_exclusions(original, HostDecisions.from_dict(decisions.to_dict()), None)
    assert is_host_excluded(original[1])


def test_settled_value_targets_skip_refetchable_rounds_as_a_full_capture_does() -> None:
    def capture(steady: SettledTools | None) -> tuple[frozenset[str] | None, int]:
        tools = _composed(refetchable_tools=("search",)).tool_results
        history = _conversation(1, payload_chars=0)
        tools._capture_value_targets(history, steady=steady)
        history.extend(_exchange("fetched", "search", {}, "code=CODE-77"))
        history.extend(_conversation(1, first_turn=1, payload_chars=0)[-2:])
        tools._capture_value_targets(history, steady=steady)
        return tools.decision_state().value_targets, tools._value_target_groups

    settled = capture(SettledTools([], set(), 0, (), None, "", 0, 0, 0, False, []))
    assert settled == capture(None)
    assert settled[0] == frozenset({"CODE-0", "CODE-1"})
