"""A context copied during a pass or a handed-form block keeps none of its list (#3707)."""

from __future__ import annotations

import contextvars
import copy
import gc
import weakref

import pytest
from agent_framework import Content, Message
from test_superseded import _file_conversation, _on

from maf_compaction import _toolsummary, handed_form
from maf_compaction._handed_form import handed_digest, noting

pytestmark = pytest.mark.anyio


async def test_a_context_copied_inside_a_handed_form_block_keeps_no_message() -> None:
    messages = [Message("user", [Content.from_text(f"message {index}")]) for index in range(100)]
    first = weakref.ref(messages[0])
    async with handed_form(messages):
        assert handed_digest(messages[0], current="now") != "now"
        kept = contextvars.copy_context()
    del messages
    gc.collect()

    assert first() is None
    assert not kept.run(noting)


async def test_a_context_copied_during_a_pass_keeps_no_message() -> None:
    copied: list[contextvars.Context] = []

    async def copy_inside(messages: list[Message]) -> bool:
        copied.append(contextvars.copy_context())
        return False

    strategy = _on(host_strategies={"copies": copy_inside})
    history = copy.deepcopy(_file_conversation())
    first = weakref.ref(history[0])
    await strategy.compact_before(history, options={})
    assert copied
    assert copied[0].get(_toolsummary.pass_coverage) is not None
    del history, strategy
    gc.collect()

    assert first() is None
    assert copied[0].run(_toolsummary.active_coverage) is None
