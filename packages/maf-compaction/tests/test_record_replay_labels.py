"""Compacted records must trace back to the current providers across replay."""

import gc
import json
import weakref

import pytest
from agent_framework import Agent, AgentSession, CompactionProvider, ContextProvider, Message
from agent_framework.security import ContentLabel, IntegrityLabel, SecureAgentConfig
from test_recall_occurrences import call, result
from test_record_budget import _size, _Summarizer, _tool_group
from test_session import Model
from test_summarizer_records import _stopped, _written
from test_toolsummary import _TABLE_HEADER, _quota_rows

from maf_compaction._record_replay import RecordEdit, ReplayView
from maf_compaction._summarizer_records import unique_tool_groups
from maf_compaction._toolsummary import consolidatable_record_groups

pytestmark = pytest.mark.anyio


async def _check_labels(history, compact):
    originals = []
    labeled = []

    class History(ContextProvider):
        async def before_run(self, *, agent, session, context, state):
            context.extend_messages(self.source_id, history)
            originals.extend(context.get_messages())

    def label(source, message):
        assert source == "history"
        labeled.append(message)
        return ContentLabel(
            integrity=IntegrityLabel.UNTRUSTED
            if message is originals[0]
            else IntegrityLabel.TRUSTED
        )

    security = SecureAgentConfig(message_labeler=label)
    agent = Agent(
        client=Model(),
        context_providers=[
            History("history"),
            CompactionProvider(before_strategy=compact),
            security,
        ],
    )
    session = AgentSession()
    await agent.run("continue", session=session)
    assert {id(m) for m in labeled} == {id(m) for m in originals}
    assert security._scope_for_session(session).context_label.integrity == IntegrityLabel.UNTRUSTED


@pytest.mark.parametrize("restore", [False, True])
async def test_written_record_replay_verifies_even_the_uncovered_group(restore):
    strategy = _stopped(_Summarizer(), budget=5000)

    async def write(messages):
        _size(messages)
        batch = list(unique_tool_groups(messages).values())
        covered, _ = strategy._accept_written_record(
            messages, batch, "lookup_1 returned CODE-0001.", incomplete=False
        )
        assert covered == 1
        messages[:] = _written(messages)
        assert len(messages) == 1
        return True

    async def replay(messages):
        _size(messages)
        await strategy(messages)
        messages[:] = _written(messages)
        assert len(messages) == 1
        return True

    await _check_labels(_tool_group(0) + _tool_group(1), write)
    if restore:
        state = json.loads(json.dumps(strategy.session_state()))
        strategy = _stopped(_Summarizer(), budget=5000)
        strategy.restore_session_state(state)
    await _check_labels(_tool_group(0) + _tool_group(1), replay)
    changed = _tool_group(0) + _tool_group(1)
    changed[0].contents[0].arguments = '{"changed":true}'
    for history in (
        changed,
        _tool_group(1),
        _tool_group(1) + _tool_group(0),
        _tool_group(0) + _tool_group(0) + _tool_group(1),
    ):
        with pytest.raises(ValueError, match="verified context provider inputs"):
            await _check_labels(history, replay)

    state = json.loads(json.dumps(strategy.session_state()))
    (record,) = state["written_records"]
    del record["source_digest"]
    strategy.restore_session_state(state)
    with pytest.raises(ValueError, match="verified context provider inputs"):
        await _check_labels(_tool_group(0) + _tool_group(1), replay)


async def test_written_record_verifies_the_table_before_replaying_its_trim():
    rows = _quota_rows(count=140)
    table = _TABLE_HEADER + "".join(rows)

    def history():
        messages = [
            Message("system", "Compare.", message_id="sys"),
            *_tool_group(0),
            *_tool_group(1, chars=4000),
        ]
        messages[2].contents[0].result = table
        messages.append(Message("user", "Compare the results.", message_id="next"))
        return messages

    answer = "lookup_1 returned CODE-0001.\n" + _TABLE_HEADER + "".join(rows[:5])
    first = _stopped(_Summarizer(rewrite=lambda _: answer), budget=_size(history()) - 50)
    first.user_turns.max_summary_input_tokens = 10_000
    live = history()
    await first(live)
    assert _written(live)
    assert len(next(iter(first._written_records.values())).source_calls) == 2
    assert rows[0] not in live[2].contents[0].result
    snapshot = json.loads(json.dumps(first.session_state()))

    async def replay(messages):
        restored = _stopped(_Summarizer(), budget=500_000)
        restored.restore_session_state(snapshot)
        unchanged = messages[2].contents[0].result == table
        await restored(messages)
        assert len(_written(messages)) == 1
        if unchanged:
            assert messages[2].contents[0].result == live[2].contents[0].result
        return True

    await _check_labels(history(), replay)
    changed = history()
    changed[2].contents[0].result += "Changed footer."
    with pytest.raises(ValueError, match="verified context provider inputs"):
        await _check_labels(changed, replay)


@pytest.mark.parametrize("fork", [False, True])
async def test_staged_record_replay_labels_both_held_output_and_regenerated_sources(fork):
    strategy = _stopped(_Summarizer(), budget=5000)

    def merge(messages):
        _size(messages)
        groups = consolidatable_record_groups(messages)
        strategy.tool_results.consolidate_records(messages, groups, "CODE-123")

    def sources():
        return [call("first", message_id="call"), result("first")]

    earlier = sources()
    merge(earlier)
    (held,) = _written(earlier)

    async def replay(messages):
        _size(messages)
        edit = RecordEdit("staged", 1, "CODE-123", [], [], [])
        view = strategy._record_replay_view(ReplayView(messages), edit, {2})
        if fork:
            view = view.fork()
        merge(view.messages)
        view.restore_later()
        messages[:] = _written(view.messages)
        assert len(messages) == 1
        return True

    await _check_labels([*sources(), Message.from_json(held.to_json())], replay)


async def test_discarded_replay_views_release_their_copies_during_compaction():
    strategy = _stopped(_Summarizer(), budget=5000)

    async def stage(messages):
        _size(messages)
        base = ReplayView(messages)
        edit = RecordEdit("staged", 1, "CODE-123", [], [], [])
        copies = []
        for _ in range(3):
            view = strategy._record_replay_view(base, edit, {2})
            fork = view.fork()
            copies.extend(weakref.ref(m) for m in [*view.messages, *fork.messages])
            del view, fork
        gc.collect()
        assert all(ref() is None for ref in copies)
        return False

    await _check_labels([call("a"), result("a"), Message("user", "later")], stage)
