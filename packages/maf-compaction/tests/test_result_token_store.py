"""A shared token store can accelerate a pass without changing its decisions."""

import asyncio
import hashlib
import logging
from unittest.mock import patch

import pytest
from agent_framework import AgentSession, Message
from test_call_carryover import _budget, _Rebuilding, _registry
from test_persisted_view_passes import _run_pass
from test_record_budget import TOKENIZER, _record_pair, _tool_group
from test_session import build_stack

from maf_compaction import (
    InMemoryViewStore,
    SessionCompactionRegistry,
    ToolResultAnchoredSummarizationCompactionStrategy,
)
from maf_compaction._toolsummary import _RESULT_TOKEN_VERSION, _ResultTokenCache

pytestmark = pytest.mark.anyio


class Store:
    def __init__(self):
        self.data = {}
        self.reads = []
        self.writes = []

    async def get_many(self, version, digests):
        self.reads.append((version, list(digests)))
        return {key: self.data[version, key] for key in digests if (version, key) in self.data}

    async def put_many(self, version, entries):
        self.writes.append((version, dict(entries)))
        self.data.update({(version, key): value for key, value in entries.items()})


def strategy(**options):
    return ToolResultAnchoredSummarizationCompactionStrategy(
        max_input_tokens=100_000, tokenizer=TOKENIZER, keep_head_groups=0, **options
    )


def messages():
    history = []
    for index, value in enumerate(("SKU-100", "SKU-100", "prose")):
        group = _tool_group(index)
        group[-1].contents[0].result = value
        history.extend(group)
    return history + _record_pair(99, body="SKU-100")


def test_negative_budget_rejected_at_construction():
    with pytest.raises(ValueError, match="result_token_cache_bytes"):
        strategy(result_token_cache_bytes=-1)
    with pytest.raises(ValueError, match="result_token_cache_bytes"):
        SessionCompactionRegistry(build_stack, result_token_cache_bytes=-1)


@pytest.mark.parametrize("registered", [False, True])
async def test_zero_disables_local_retention(registered):
    if registered:
        registry = SessionCompactionRegistry(
            lambda: build_stack(composed=False), result_token_cache_bytes=0
        )
        with registry.activate(AgentSession(session_id="test")) as stack:
            cache = stack._record_strategy._result_tokens
    else:
        cache = strategy(result_token_cache_bytes=0)._result_tokens
    with patch("maf_compaction._toolsummary._result_digest", side_effect=AssertionError):
        assert cache.tokens("SKU-100") == cache.tokens("SKU-100") == {"SKU-100"}
    assert not cache._entries


@pytest.mark.parametrize("budget", [0, 4096])
async def test_cold_store_round_trip_deduplicates_digests_and_preserves_empty_hits(budget):
    store = Store()
    options = dict(result_token_cache_bytes=budget, result_token_store=store)
    await strategy(**options)(messages())
    keys = [hashlib.sha256(text).digest() for text in (b"SKU-100", b"prose")]
    assert store.reads == [(_RESULT_TOKEN_VERSION, keys)]
    assert store.writes == [
        (_RESULT_TOKEN_VERSION, dict(zip(keys, [frozenset({"SKU-100"}), frozenset()], strict=True)))
    ]
    cold = strategy(**options)
    with patch("maf_compaction._toolsummary._distinctive_tokens", side_effect=AssertionError):
        await cold(messages())
        await cold(messages())
    assert store.reads == [(_RESULT_TOKEN_VERSION, keys)] * (3 if budget == 0 else 2)
    assert len(store.writes) == 1


async def test_store_errors_fall_back_and_only_log_counts(caplog):
    class Broken(Store):
        async def get_many(self, version, digests):
            raise OSError("private result SKU-100")

        async def put_many(self, version, entries):
            raise OSError("private result SKU-100")

    source = messages()
    expected = messages()
    local = strategy()
    replica = strategy(result_token_store=Broken())
    with caplog.at_level(logging.WARNING):
        assert await replica(source) == await local(expected)
    assert replica.decision_state() == local.decision_state()
    assert [message.to_dict() for message in source] == [message.to_dict() for message in expected]
    assert "errors=2" in caplog.text
    assert "SKU-100" not in caplog.text
    assert "private result" not in caplog.text


async def test_new_registry_restores_view_and_reuses_the_first_registrys_entries():
    store = Store()
    views = InMemoryViewStore()
    session = AgentSession(session_id="moved")
    # Give the composed strategy's protected head its own groups.
    history = [
        Message("user", ["Begin."], message_id="task"),
        *_tool_group(51),
        *_tool_group(52),
        *messages(),
        Message("user", ["Compare the results."], message_id="last"),
    ]
    host = _Rebuilding(history)
    built = []
    budget = _budget(history, 0.6)
    first = _registry(budget, built, view_store=views, result_token_store=store)
    await _run_pass(first, session, host.hand())
    [(_, first_write)] = store.writes
    assert first_write
    before = len(store.reads)
    host.answered(1)
    replica = _registry(budget, built, view_store=views, result_token_store=store)
    await _run_pass(replica, session, host.hand())
    assert built[-1].pass_resumed_saved_view
    assert len(store.reads) == before + 1
    assert first_write.keys() <= set(store.reads[-1][1])
    assert all(first_write.keys().isdisjoint(entries) for _, entries in store.writes[1:])


async def test_malformed_store_entry_is_a_local_miss(caplog):
    store = Store()
    key = hashlib.sha256(b"SKU-100").digest()
    store.data[_RESULT_TOKEN_VERSION - 1, key] = frozenset({"OLD-VALUE"})
    store.data[_RESULT_TOKEN_VERSION, key] = ["broken"]
    await strategy(result_token_store=store)(messages())
    assert store.data[_RESULT_TOKEN_VERSION, key] == frozenset({"SKU-100"})
    assert "errors=1" in caplog.text
    assert "broken" not in caplog.text


async def test_concurrent_batches_keep_writes_separate_and_propagate_cancellation():
    barrier = asyncio.Barrier(2)
    reading = asyncio.Event()

    class Concurrent(Store):
        async def get_many(self, version, digests):
            reading.set()
            await barrier.wait()
            return {}

    store = Concurrent()
    cache = _ResultTokenCache(0, store)

    async def scan(value):
        return await cache.run(lambda: [value], cache.tokens, value)

    assert await asyncio.gather(scan("SKU-100"), scan("SKU-200")) == [{"SKU-100"}, {"SKU-200"}]
    assert len(store.writes) == 2
    assert all(len(entries) == 1 for _, entries in store.writes)
    assert {next(iter(entries.values())) for _, entries in store.writes} == {
        frozenset({"SKU-100"}),
        frozenset({"SKU-200"}),
    }
    reading.clear()
    task = asyncio.create_task(scan("SKU-300"))
    await reading.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(store.writes) == 2
