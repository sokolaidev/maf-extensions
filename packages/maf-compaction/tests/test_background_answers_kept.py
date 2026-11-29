"""A background merge answer that is ready when the run ends is applied, not asked again."""

import asyncio
import json
import logging
from collections import Counter

import pytest
from agent_framework import (
    AgentSession,
    ChatResponse,
    ChatResponseUpdate,
    Content,
    Message,
    ResponseStream,
    tool,
)
from agent_framework._compaction import EXCLUDED_KEY
from test_background_record_merges import background_harness, prepared, running, tool_reply
from test_record_budget import _history, _Summarizer
from test_session import Model, build_stack

from maf_compaction import (
    SessionCompactionRegistry,
    ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy,
    observe_record_merges,
)

pytestmark = pytest.mark.anyio

#: Tool rounds per run before the run's final reply.
ROUNDS = 3
RUNS = 4
RECORDS = 12
CAP = 3


def final_reply() -> list[Message]:
    return [Message("assistant", ["done"], message_id="final")]


async def test_a_reply_without_tool_calls_keeps_what_is_ready_for_the_next_pass():
    strategy, work, messages = await prepared()
    await work.start(tool_reply())
    await running(work)
    assert len(work._ready) == 1, "the premise: one answer is ready"

    await work.start(final_reply())

    assert len(work._ready) == 1, "the run's last reply keeps it"
    assert not work.defer_merges, "with nothing running, the foreground may merge again"
    assert await work.apply_ready(messages)
    assert strategy.records_merged == 1
    await work.close()


async def test_worker_finishing_during_application_commits_both_batches(monkeypatch):
    second_request = asyncio.Event()
    applying = asyncio.Event()

    class Summarizer(_Summarizer):
        async def get_response(self, messages, **kwargs):
            if len(self.merges) == 1:
                second_request.set()
                await applying.wait()
            return await super().get_response(messages, **kwargs)

    model = Summarizer()
    strategy, work, messages = await prepared(model)
    strategy.record_merge_max_records = 2
    try:
        await work.start(tool_reply())
        worker = running(work)
        await asyncio.wait_for(second_request.wait(), timeout=10)
        assert len(work._ready) == 1
        apply = strategy._apply_record_answers

        async def apply_after_worker_finishes(history, answers):
            applying.set()
            await worker
            return await apply(history, answers)

        monkeypatch.setattr(strategy, "_apply_record_answers", apply_after_worker_finishes)
        assert await work.apply_ready(messages)
        assert strategy.records_merged == len(model.merges) == 2
        assert not work._ready
    finally:
        await work.close()


async def test_closing_with_work_unapplied_says_so_in_the_log(caplog):
    _, work, _ = await prepared()
    await work.start(tool_reply())
    await running(work)
    with caplog.at_level(logging.INFO, logger="maf_compaction._composed"):
        await work.close()
    assert "Background record merge closed with work unapplied: discarded=1 pending=0" in (
        caplog.text
    )


async def test_an_answer_whose_record_was_edited_is_discarded_naming_the_edit(caplog):
    """#3001: every record is still there under its id, so the discard says one was edited."""
    strategy, work, messages = await prepared()
    await work.start(tool_reply())
    await running(work)
    messages[3].contents = [Content.from_text("changed under the worker")]
    with caplog.at_level(logging.INFO, logger="maf_compaction._composed"):
        assert not await work.apply_ready(messages)
    assert "discarded a ready background merge of" in caplog.text
    assert "sources_edited (records=1 of 4 edited since asked" in caplog.text
    assert strategy.records_merged == 0
    await work.close()


async def test_an_answer_whose_record_is_gone_is_discarded_as_unavailable(caplog):
    strategy, work, messages = await prepared()
    await work.start(tool_reply())
    await running(work)
    del messages[2:4]  # a record's call and result, no longer in the history
    with caplog.at_level(logging.INFO, logger="maf_compaction._composed"):
        assert not await work.apply_ready(messages)
    assert "sources_unavailable (missing records=1 of 4" in caplog.text
    assert strategy.records_merged == 0
    await work.close()


@pytest.mark.parametrize("where", ["after_the_batch", "at_the_end"])
async def test_an_answer_is_applied_after_a_later_pass_excludes_reasoning_after_its_batch(where):
    """#3001: the old ``sources_unavailable`` loop. The batch's key folded in the excluded
    reasoning after it, so the run's next call, whose pass excluded more, never matched it.
    The answer is now applied by its records' own lineage, which later history does not move."""
    strategy, work, messages = await prepared()
    await work.start(tool_reply())
    await running(work)
    assert len(work._ready) == 1, "the premise: one answer is ready"
    reasoning = Message(
        "assistant", [Content.from_text_reasoning(text="the next step")], message_id="r-later"
    )
    reasoning.additional_properties[EXCLUDED_KEY] = True
    handed = list(messages)
    handed.insert(len(handed) - 1 if where == "after_the_batch" else len(handed), reasoning)

    assert await work.apply_ready(handed)
    assert strategy.records_merged == 1
    await work.close()


class _LoopModel(Model):
    """ROUNDS tool calls a run, then a text reply; a pinned recall is answered as Model does."""

    def __init__(self, before_final_reply):
        super().__init__()
        self.in_run = 0
        self.before_final_reply = before_final_reply

    def _inner_get_response(self, *, messages, stream, options, **kwargs):
        choice = options.get("tool_choice")
        if isinstance(choice, dict) and choice.get("required_function_name"):
            return super()._inner_get_response(
                messages=messages, stream=stream, options=options, **kwargs
            )
        self.in_run += 1
        if self.in_run <= ROUNDS:
            contents = [
                Content.from_function_call(
                    call_id=f"lookup-{len(self.prompts)}-{self.in_run}", name="lookup", arguments={}
                )
            ]
        else:
            self.in_run = 0
            contents = [Content.from_text("answer")]
        self.prompts.append(len(messages))
        response = ChatResponse(
            messages=Message("assistant", contents, message_id=f"reply-{len(self.prompts)}")
        )
        if stream:

            async def updates():
                yield ChatResponseUpdate(role="assistant", contents=contents)

            return ResponseStream(updates(), finalizer=lambda _: response)

        async def answer():
            if self.in_run == 0:
                await self.before_final_reply()
            return response

        return answer()


@pytest.mark.parametrize("roundtrip", [False, True], ids=["same session", "saved and loaded"])
async def test_no_accepted_background_merge_is_asked_again_in_a_later_run(roundtrip):
    """Answers ready at the final reply survive later runs, including a session round trip."""
    release = asyncio.Event()
    ready_at_final = 0

    class Summarizer(_Summarizer):
        async def get_response(self, messages, **kwargs):
            await release.wait()
            return await super().get_response(messages, **kwargs)

    summarizer = Summarizer()

    def build():
        stack = build_stack(summarizer, budget=100_000)
        assert isinstance(
            stack.strategy, ToolResultAndUserTurnAnchoredSummarizationCompactionStrategy
        )
        stack.strategy.record_budget_share = 0.001
        stack.strategy.record_merge_max_records = CAP
        return stack

    registry = SessionCompactionRegistry(build)
    session = AgentSession()
    session.state["in_memory"] = {"messages": _history(RECORDS)}

    @tool
    async def lookup() -> str:
        """Look up one fact."""
        return "lookup complete"

    async def finish_background():
        nonlocal ready_at_final
        work = registry._merge_work[session.session_id][1]
        release.set()
        if work._task is not None:
            await asyncio.wait_for(running(work), timeout=10)
        ready_at_final += len(work._ready)

    agent = background_harness(registry, _LoopModel(finish_background), lookup)
    events = []
    with observe_record_merges(
        lambda phase, event, details: events.append((phase, event, details))
    ):
        for run in range(RUNS):
            release.clear()
            await asyncio.wait_for(agent.run(f"Continue {run}.", session=session), timeout=10)
            if roundtrip:
                session = AgentSession.from_dict(json.loads(json.dumps(session.to_dict())))

    assert ready_at_final, "the premise: answers were ready before a final reply"
    prepared_batches = Counter(d["batch"] for _, e, d in events if e == "answer_prepared")
    accepted_batches = Counter(
        d["batch"] for p, e, d in events if p == "apply" and e == "answer_accepted"
    )
    assert accepted_batches == prepared_batches
    assert sum(accepted_batches.values()) == len(summarizer.merges)
    asked = Counter(summarizer.merges)
    assert asked, "the premise: the runs merged records"
    assert max(asked.values()) == 1, {body[:40]: n for body, n in asked.items() if n > 1}


async def test_a_record_now_eligible_between_two_of_the_batchs_does_not_discard_the_answer():
    """PR #3066 review: a record between two of the batch's sat in its gap when the worker
    captured it -- reasoning in the then running turn, say, that a new turn made eligible. The
    answer still applies, and the record in between is left where it is."""
    from test_record_budget import _record_pair

    strategy, work, messages = await prepared()
    await work.start(tool_reply())
    await running(work)
    assert len(work._ready) == 1, "the premise: one answer is ready"
    between = _record_pair(90, body="a record that became eligible after the batch was captured")
    position = next(i for i, m in enumerate(messages) if m.message_id == "rec2_call")
    handed = [*messages[:position], *between, *messages[position:]]

    assert await work.apply_ready(handed)
    assert strategy.records_merged == 1
    assert [m.message_id for m in handed if m.message_id in {"rec90_call", "rec90_res"}] == [
        "rec90_call",
        "rec90_res",
    ]
    await work.close()


def test_a_batchs_records_are_found_in_order_with_others_between():
    from maf_compaction._composed import _in_order

    assert _in_order(["a", "b", "c"], ("a", "c")) == [0, 2]
    assert _in_order(["a", None, "c"], ("a", "c")) == [0, 2]
    assert _in_order(["c", "a"], ("a", "c")) is None, "out of order is no match"
    assert _in_order(["a", "b"], ("a", "c")) is None
    assert _in_order(["a", "a", "c"], ("a", "c")) == [0, 2]


async def test_unchanged_records_the_guard_now_protects_are_not_reported_edited(caplog):
    """PR #3066 review: retained reasoning after the batch makes its records ineligible through
    the reasoning-prefix guard, though none changed; the discard says so, not that one was edited."""
    strategy, work, messages = await prepared()
    await work.start(tool_reply())
    await running(work)
    messages.append(Message("assistant", [Content.from_text_reasoning(text="later thought")]))
    with caplog.at_level(logging.INFO, logger="maf_compaction._composed"):
        assert not await work.apply_ready(messages)
    assert "sources_ineligible (records=4 unchanged, not eligible together" in caplog.text
    assert "sources_edited" not in caplog.text
    assert strategy.records_merged == 0
    await work.close()


@pytest.mark.parametrize("positional", ["calls", "all"])
async def test_records_with_positional_ids_are_found_by_their_calls(caplog, positional):
    """PR #3066 review: a record whose message ids are positional is identified by its call and
    result, so unchanged records the guard now protects are found whole, not edited or gone."""
    strategy, work, messages = await prepared()
    for index, message in enumerate(messages):
        mid = message.message_id or ""
        if mid.endswith("_call") or (positional == "all" and mid.endswith("_res")):
            message.message_id = f"msg_{index}"
    await work.start(tool_reply())
    await running(work)
    assert len(work._ready) == 1, "the premise: one answer is ready"
    messages.append(Message("assistant", [Content.from_text_reasoning(text="later thought")]))
    with caplog.at_level(logging.INFO, logger="maf_compaction._composed"):
        assert not await work.apply_ready(messages)
    assert "sources_ineligible (records=4 unchanged" in caplog.text, caplog.text
    await work.close()


async def test_the_discard_diagnostic_reads_the_history_off_the_event_loop(monkeypatch):
    import threading

    from maf_compaction import _composed

    loop_thread = threading.get_ident()
    threads: list[int] = []
    original = _composed._changed_records

    def recorded(*args):
        threads.append(threading.get_ident())
        return original(*args)

    monkeypatch.setattr(_composed, "_changed_records", recorded)
    strategy, work, messages = await prepared()
    await work.start(tool_reply())
    await running(work)
    messages[3].contents = [Content.from_text("changed under the worker")]
    assert not await work.apply_ready(messages)
    assert threads and all(thread != loop_thread for thread in threads)
    await work.close()


def _positional_record(call_id: str, at: int, *, reasoning: bool = False) -> list[Message]:
    """A record whose message ids are positional, optionally after unkeyed reasoning."""
    members = []
    if reasoning:
        members.append(
            Message(
                "assistant",
                [Content.from_text_reasoning(text="Keep these facts.")],
                message_id=f"msg_{at}",
            )
        )
    members += [
        Message(
            "assistant",
            [Content.from_function_call(call_id=call_id, name="recall", arguments={"values": "v"})],
            message_id=f"msg_{at + len(members)}",
        ),
        Message(
            "tool",
            [Content.from_function_result(call_id=call_id, result="v")],
            message_id=f"msg_{at + len(members) + 1}",
        ),
    ]
    return members


def _span(
    messages: list[Message], start: int, end: int
) -> tuple[str, tuple[int, tuple[tuple[int, str], ...]]]:
    from maf_compaction._background_records import member_key
    from maf_compaction._record_replay import source_lineage

    span = messages[start : end + 1]
    keyed = tuple((o, k) for o, m in enumerate(span) if (k := member_key(m)) is not None)
    lineage = source_lineage(messages, [{"start_index": start, "end_index": end}])
    assert lineage is not None
    return lineage, (len(span), keyed)


def test_a_record_is_found_whole_with_its_unkeyed_preceding_reasoning():
    """PR #3066 review: positional reasoning before a record has no key; the span is rebuilt
    from its keyed members' offsets, so the unchanged record is not reported edited."""
    from maf_compaction._composed import _changed_records

    messages = [
        Message("user", ["task"], message_id="task"),
        *_positional_record("c1", 1, reasoning=True),
    ]
    lineage, span = _span(messages, 1, 3)
    later = [*messages, Message("assistant", [Content.from_text_reasoning(text="later thought")])]

    assert _changed_records(later, (lineage,), (span,)) == (0, 0, 0)
    later[1].contents = [Content.from_text_reasoning(text="changed")]
    assert _changed_records(later, (lineage,), (span,)) == (0, 1, 0), "an edit there still counts"


def test_records_sharing_a_call_id_behind_positional_ids_are_undetermined_not_edited():
    """PR #3066 review: two occurrences may reuse one service call id; their keys collide, so
    the record cannot be placed one way and is never taken as edited."""
    from maf_compaction._composed import _changed_records

    messages = [
        Message("user", ["task"], message_id="task"),
        *_positional_record("shared", 1),
        Message("user", ["between"], message_id="between"),
        *_positional_record("shared", 4),
    ]
    lineage, span = _span(messages, 4, 5)

    assert _changed_records(messages, (lineage,), (span,)) == (0, 0, 1)
    assert _changed_records(messages[:4], (lineage,), (span,)) == (0, 0, 0), (
        "with one occurrence left it is placed one way, and found unchanged"
    )


def test_a_message_put_between_a_records_members_is_an_edit_not_a_removal():
    """PR #3066 review: both members survive, but no placement fits their offsets any more."""
    from maf_compaction._composed import _changed_records

    messages = [Message("user", ["task"], message_id="task"), *_positional_record("c1", 1)]
    lineage, span = _span(messages, 1, 2)
    between = Message(
        "assistant", [Content.from_text_reasoning(text="inserted")], message_id="msg_9"
    )
    changed = [*messages[:2], between, *messages[2:]]

    assert _changed_records(changed, (lineage,), (span,)) == (0, 1, 0)
    assert _changed_records(messages[:2], (lineage,), (span,)) == (1, 0, 0), (
        "a result gone is missing"
    )
