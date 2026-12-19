"""An unchanged earlier layout can be reused without trusting live messages (#3299)."""

from __future__ import annotations

from typing import Any

import pytest
from agent_framework import AgentSession, Content, Message
from agent_framework._compaction import (
    EXCLUDED_KEY,
    GROUP_ANNOTATION_KEY,
    SUMMARY_OF_MESSAGE_IDS_KEY,
)
from test_call_carryover import _budget, _Composed, _Rebuilding, _registry, _transcript
from test_persisted_view_passes import _run_pass
from test_record_budget import _strategy, _Summarizer

from maf_compaction import InMemoryViewStore, _composed
from maf_compaction._carryover import CarriedView, CarryDecline, Handed, LayoutGap
from maf_compaction._composed import ViewWriteSkip
from maf_compaction._toolsummary import build_record_message


@pytest.mark.anyio
async def test_a_continued_turn_builds_only_the_current_layout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transcript = _transcript(14, 10, 6)
    host = _Rebuilding(transcript)
    built: list[_Composed] = []
    registry = _registry(_budget(transcript, 0.6), built, view_store=InMemoryViewStore())
    session = AgentSession(session_id="continued")
    for call in (1, 2):
        await _run_pass(registry, session, host.hand())
        host.answered(call)

    def unexpected(*args: Any, **kwargs: Any) -> None:
        pytest.fail("the complete layout was rebuilt or hashed")

    with monkeypatch.context() as patch:
        patch.setattr(_composed, "_layout_data", unexpected)
        patch.setattr(_composed, "streamed_layout_digest", unexpected)
        await _run_pass(registry, session, host.hand())

    strategy = built[0]
    full = strategy.persisted_view_parts_or_skip(handed_sources=len(transcript))
    assert not isinstance(full, ViewWriteSkip)
    _, digest, current, binding, inputs = full
    assert strategy.persisted_view_parts_or_skip(
        unchanged_earlier=digest, handed_sources=len(transcript)
    ) == (None, digest, current, binding, inputs)


def test_a_first_save_hashes_the_text_it_already_needs(monkeypatch: pytest.MonkeyPatch) -> None:
    def unexpected(*args: Any) -> None:
        pytest.fail("the first write encoded the earlier layout twice")

    monkeypatch.setattr(_composed, "streamed_layout_digest", unexpected)
    strategy, _, _, digest = _view()
    assert strategy.persisted_view_parts(unchanged_earlier=digest) is not None


def _view(*, rich: bool = False) -> tuple[_Composed, list[Message], Message, str]:
    strategy = _strategy(_Summarizer(), budget=6000, policy="shed")
    messages = [
        Message("user", ["First"], message_id="first"),
        Message("assistant", ["Answer"], message_id="answer"),
        Message("user", ["Next"], message_id="next"),
    ]
    if rich:
        messages[1].contents = [
            Content.from_function_result("lookup", result="ok", additional_properties={"value": 1})
        ]
    record = build_record_message("A record.")
    strategy._carried = CarriedView(Handed.take(messages), [*messages[:2], record, messages[2]])
    full = strategy.persisted_view_parts()
    assert full is not None
    return strategy, messages, record, full[1]


def test_a_view_continued_from_an_unrepresentable_one_keeps_its_gap() -> None:
    """The turn line then names the edit that cost the view, not whatever a later pass sees."""
    strategy, messages, record, _ = _view(rich=False)
    first = strategy._carried
    assert first is not None
    first.unportable = LayoutGap.SHARED_EDIT
    view = [*messages[:2], record, messages[2]]
    later = [*view, Message("user", ["Next."], message_id="u-next")]
    strategy._carried = CarriedView(Handed.take(later), later, continuing=first)

    assert strategy.persisted_view_parts_or_skip() is ViewWriteSkip.UNREPRESENTABLE
    assert strategy.view_layout_gap is LayoutGap.SHARED_EDIT


def test_recording_a_layout_gap_leaves_the_settings_fingerprint_as_it_was() -> None:
    strategy, messages, _, _ = _view(rich=False)
    before = strategy.configuration_fingerprint()
    messages[0].contents[0].text = "Changed"
    assert strategy.persisted_view_parts_or_skip() is ViewWriteSkip.UNREPRESENTABLE
    assert strategy.view_layout_gap is not None
    assert strategy.configuration_fingerprint() == before


@pytest.mark.parametrize("change", ["flag", "contents"])
def test_a_declined_resume_keeps_the_gap_the_kept_view_already_had(change: str) -> None:
    strategy, messages, record, _ = _view(rich=False)
    carried = strategy._carried
    assert carried is not None
    carried.unportable = LayoutGap.SHARED_EDIT
    if change == "flag":
        messages[0].additional_properties[EXCLUDED_KEY] = True
    else:
        messages[0].contents[0].text = "Changed"
    later = [*messages[:2], record, messages[2], Message("user", ["Next."], message_id="u-next")]
    current = Handed.take(later)

    assert carried.resume(later, current) is None
    assert current.unportable is LayoutGap.SHARED_EDIT
    assert current.declined is (
        CarryDecline.KEPT_VIEW_CHANGED if change == "flag" else CarryDecline.KEPT_SOURCE_EDITED
    )


def test_a_kept_view_change_names_the_first_changed_message_and_its_fields() -> None:
    strategy, messages, record, _ = _view(rich=False)
    carried = strategy._carried
    assert carried is not None
    changed = carried.view[1]
    position = f"kept message 1 of {len(carried.view)}"
    changed.additional_properties[EXCLUDED_KEY] = True
    changed.additional_properties["host_mark"] = "private value"
    later = [*messages[:2], record, messages[2], Message("user", ["Next."], message_id="u-next")]
    current = Handed.take(later)

    assert carried.resume(later, current) is None
    assert current.declined is CarryDecline.KEPT_VIEW_CHANGED
    assert current.declined_at == f"{position}: property {EXCLUDED_KEY}, property host_mark"

    changed.additional_properties.pop("host_mark")
    changed.additional_properties.pop(EXCLUDED_KEY)
    changed.role, changed.author_name, changed.message_id = "tool", "other", "renamed"
    assert carried.completed_view_change() == f"{position}: id, role, author"

    carried.view.pop()
    kept = len(carried.view)
    assert carried.completed_view_change() == f"{kept} kept messages, {kept + 1} recorded"


@pytest.mark.parametrize(
    ("change", "gap"),
    [
        ("contents", LayoutGap.REWRITTEN),
        ("result", LayoutGap.REWRITTEN),
        ("flag", LayoutGap.LAYOUT_CHANGED),
        ("links", LayoutGap.LAYOUT_CHANGED),
        ("insert", LayoutGap.LAYOUT_CHANGED),
        ("insert properties", LayoutGap.LAYOUT_CHANGED),
    ],
)
def test_a_warm_save_still_refuses_edits_after_the_pass(change: str, gap: LayoutGap) -> None:
    strategy, messages, record, digest = _view(rich=change == "result")
    if change == "result":
        messages[1].contents[0].additional_properties["value"] = True
    elif change == "contents":
        messages[0].contents[0].text = "Changed"
    elif change == "flag":
        messages[0].additional_properties[EXCLUDED_KEY] = True
    elif change == "links":
        messages[0].additional_properties[GROUP_ANNOTATION_KEY] = {
            SUMMARY_OF_MESSAGE_IDS_KEY: ["another"]
        }
    elif change == "insert":
        record.contents[0].text = "Changed"
    else:
        record.additional_properties["host"] = True
    assert (
        strategy.persisted_view_parts_or_skip(unchanged_earlier=digest)
        is ViewWriteSkip.UNREPRESENTABLE
    )
    assert strategy.view_layout_gap is gap


@pytest.mark.parametrize(
    "change", ["earlier", "required", "turn", "collision", "current insert", "current"]
)
def test_reuse_matches_a_full_split_when_the_view_moves(change: str) -> None:
    strategy, messages, record, digest = _view()
    previous = strategy._carried
    assert previous is not None and previous.earlier_layout is not None
    if change == "earlier":
        messages[0].additional_properties["host"] = "new"
    if change == "turn":
        messages.append(Message("user", ["Another turn"], message_id="later"))
    else:
        mid = "first" if change == "collision" else "new"
        messages.append(Message("assistant", ["More"], message_id=mid))
    handed = Handed.take(messages)
    view = [*messages[:2], record, *messages[2:]]
    if change == "required":
        messages[-1].additional_properties[EXCLUDED_KEY] = True
    if change == "current insert":
        view.append(build_record_message("Another record."))
    carried = strategy._carried = CarriedView(handed, view)
    carried.earlier_layout = previous.earlier_layout
    warm = strategy.persisted_view_parts_or_skip(unchanged_earlier=digest)
    carried.earlier_layout = None
    cold = strategy.persisted_view_parts_or_skip(unchanged_earlier=digest)
    assert warm == cold
    assert not isinstance(warm, ViewWriteSkip)
    if change in {"earlier", "turn"}:
        assert warm[0] is not None
