"""Profile a composed pass on a persisted view of a long tabular conversation.

Run this file directly from the repository environment. Pass --profile for cumulative timings.
"""

from __future__ import annotations

import argparse
import asyncio
import cProfile
import gc
import json
import pstats
from importlib import import_module
from time import perf_counter
from uuid import uuid4

from agent_framework import AgentSession, Content, Message
from test_call_carryover import _Composed, _Rebuilding, _registry
from test_persisted_view_passes import _run_pass
from test_record_budget import _record_pair, _size, _tool_group

from maf_compaction import InMemoryViewStore, ResultTokenStore
from maf_compaction._offload import steps_inline
from maf_compaction._toolsummary import _ResultTokenCache


class _RedisStore:
    def __init__(self, client):
        self.client = client
        self.namespace = uuid4().bytes
        self.keys = set()
        self.hits = self.writes = 0

    def key(self, version, digest):
        return self.namespace + version.to_bytes(4) + digest

    async def get_many(self, version, digests):
        started = perf_counter()
        blobs = await self.client.mget([self.key(version, digest) for digest in digests])
        found = {
            key: frozenset(json.loads(blob))
            for key, blob in zip(digests, blobs, strict=True)
            if blob is not None
        }
        self.hits += len(found)
        size = sum(len(blob) for blob in blobs if blob is not None)
        print(
            f"Redis read {len(found)}/{len(digests)}, {size:,} bytes in {perf_counter() - started:.3f} s"
        )
        return found

    async def put_many(self, version, entries):
        started = perf_counter()
        values = {self.key(version, k): json.dumps(sorted(v)).encode() for k, v in entries.items()}
        self.keys.update(values)
        await self.client.mset(values)
        self.writes += len(values)
        print(f"Redis wrote {len(values)} entries in {perf_counter() - started:.3f} s")


def measure_rss():
    """Measure incremental resident bytes with the input already allocated."""
    transcript = _transcript()
    texts = [
        item.result
        for message in transcript
        for item in message.contents
        if item.type == "function_result"
        and isinstance(item.result, str)
        and item.result.startswith("| Item |")
    ]
    cache = _ResultTokenCache()
    process = import_module("psutil").Process()
    gc.collect()
    before = process.memory_info().rss
    started = perf_counter()
    for text in texts:
        cache.tokens(text)
    elapsed = perf_counter() - started
    gc.collect()
    print(
        f"{len(cache._entries)} entries in {elapsed:.3f} s, estimate {cache._bytes:,} bytes, "
        f"RSS delta {process.memory_info().rss - before:,} bytes"
    )


def _transcript() -> list[Message]:
    messages = [
        Message("system", ["Compare the inventory."], message_id="system"),
        Message("user", ["Begin."], message_id="task"),
    ]
    header = "| Item | Notes |\n| --- | --- |\n"
    detail = (
        "The inventory check returned the following measurements for this item. "
        "Expected range and available capacity verified."
    )
    for index in range(3_072):
        if index < 1_151:
            messages.extend(
                [
                    Message("user", ["Check the next item."], message_id=f"q{index}"),
                    Message("assistant", ["OK."], message_id=f"a{index}"),
                ]
            )
        call, result = _tool_group(index)
        row_count = 14 if index % 8 == 7 else 62
        rows = [f"| ITEM-{index:04d}-{row:02d} | {detail} |\n" for row in range(row_count)]
        result.contents[0] = Content.from_function_result(
            call_id=f"call{index}", result=header + "".join(rows)
        )
        messages.extend([call, result])
        if index % 64 == 63:
            partial = f"| ITEM-{index - 8:04d}-00 | {detail} |\n"
            messages.extend(_record_pair(index, body=header + "".join(rows) + partial))
    messages.append(Message("user", ["Compare the results."], message_id="last"))
    return messages


async def measure(
    *, profile: bool, cold_registry: bool, token_store: ResultTokenStore | None
) -> None:
    """Measure a full pass and a fresh stack restoring the same persisted view."""
    transcript = _transcript()
    tokens = _size(transcript)
    built: list[_Composed] = []
    store = InMemoryViewStore()
    registry = _registry(tokens * 2, built, view_store=store, result_token_store=token_store)
    session = AgentSession(session_id="inventory")
    host = _Rebuilding(transcript)
    with steps_inline():
        started = perf_counter()
        await _run_pass(registry, session, host.hand())
        print(f"Full pass: {perf_counter() - started:.2f} s", flush=True)
        registry.release(session.session_id)
        if cold_registry:
            registry = _registry(
                tokens * 2, built, view_store=store, result_token_store=token_store
            )
        host.answered(1)
        messages = host.hand()
        print(f"Restoring {len(messages):,} handed messages (~{tokens:,} tokens)", flush=True)
        profiler = cProfile.Profile()
        started = perf_counter()
        if profile:
            profiler.enable()
        await _run_pass(registry, session, messages)
        profiler.disable()
        print(f"Restored pass: {perf_counter() - started:.2f} s", flush=True)
        assert len(built) == 2 and built[-1].pass_resumed_saved_view, built[-1]._pass_mode
        if profile:
            stats = pstats.Stats(profiler).strip_dirs().sort_stats("cumulative")
            stats.print_stats(24)
            stats.print_stats(
                "_distinctive_tokens|_release_recorded_rows|_record_candidates|annotate_token_counts|_replay_record_edits"
            )


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", action="store_true")
    parser.add_argument("--cold-registry", action="store_true", help="restore with an empty cache")
    parser.add_argument(
        "--redis-url", help="benchmark a Redis store (install redis with uv --with)"
    )
    parser.add_argument(
        "--cache-rss", action="store_true", help="measure local retention (requires psutil)"
    )
    args = parser.parse_args()
    if args.cache_rss:
        measure_rss()
    elif args.redis_url:
        Redis = import_module("redis.asyncio").Redis
        async with Redis.from_url(args.redis_url, socket_timeout=5) as client:
            store = _RedisStore(client)
            try:
                await measure(
                    profile=args.profile, cold_registry=args.cold_registry, token_store=store
                )
                assert store.writes and (store.hits or not args.cold_registry)
            finally:
                if store.keys:
                    await client.delete(*store.keys)
    else:
        await measure(profile=args.profile, cold_registry=args.cold_registry, token_store=None)


if __name__ == "__main__":
    asyncio.run(main())
