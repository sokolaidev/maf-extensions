# Sharing tool-result tokens across registries

The long tabular conversation in [the restored-view benchmark](../../../packages/maf-compaction/tests/benchmark_restored_tool_results.py) contains 8,547 handed messages and about 6.39 million estimated tokens. On this fixture a cold registry can recover 3,072 distinctive-token sets with a single Redis read. That made the median restored pass 1.67 seconds faster in three paired trials. A host whose conversations seldom return on a different replica also pays for populating the store on first use.

## What the store can look up

One cache entry describes the text of a whole eligible tool group. Its key is the SHA-256 of the UTF-8 text with surrogate pass-through. Multiple results in a group are joined with a newline in source order. The record strategy knows the current group text before its synchronous coverage scan. It can therefore ask for all eligible digests missing from the local LRU in one async call. A continued pass with an already judged prefix and pending targets can limit the lookup to the new tool rounds. Some candidates are never consumed, and repair or row removal can change a digest during the scan. Locally computed misses, including those new digests, go into one write after the scan.

Adapters choose their encoding and own the namespace, capacity, deadlines and TTL. Both operations take the tokeniser version. A change to token boundaries, group text or row handling that affects stored values requires a new version. Identical results in conversations sharing a namespace can reuse one entry. A host with per-conversation erasure requirements can instead scope the namespace and registry to a conversation. A store read or write failure leaves the local compaction decision path available.

## Measurements

The client ran on Windows x64, CPython 3.13.12, with Redis 8.6 in a local Docker container reached over loopback TCP. Each trial built a persisted view in one registry and asserted that a fresh registry restored it. Each Redis trial used a fresh namespace, populated by the first pass. Values were JSON arrays of case-sensitive strings. The adapter included network transfer and conversion to `frozenset` in its read timing. Each restored read returned 2,752,512 bytes of values.

| Trial | Restored pass, local only | Restored pass, populated Redis | Redis read and decode |
| --- | ---: | ---: | ---: |
| 1 | 6.55 s | 7.53 s | 0.081 s |
| 2 | 9.32 s | 6.93 s | 0.070 s |
| 3 | 8.71 s | 7.04 s | 0.073 s |

First-pass medians were 7.16 s locally and 7.60 s with an empty Redis namespace. Encoding and writing the 3,072 entries took 0.064–0.077 s per trial. Full-pass timings include grouping, digest collection, tokenisation and work on the persisted view. The spread includes one slower Redis restore. A deployment with different bandwidth, group sizes or hit rates needs its own end-to-end measurement.

In three fresh processes, filling an empty local LRU from the fixture's 3,072 table results took 1.60–2.27 s (median 1.84 s), including hashing, tokenisation and insertion. The transcript was already resident. The budget charged 31,850,496 bytes, or 30.4 MiB. The process working set grew by 14.6–17.7 MiB after collection, or 48–58% of that charge. Other token lengths, character widths and allocator states can change this ratio. Temporary storage for a remote batch also lives until the record scan completes.

Run the following from the repository root with a disposable Redis server listening on loopback. The benchmark removes its own keys on exit.

```sh
uv run python packages/maf-compaction/tests/benchmark_restored_tool_results.py --cold-registry
uv run --with redis python packages/maf-compaction/tests/benchmark_restored_tool_results.py --cold-registry --redis-url redis://127.0.0.1:6379
uv run --with psutil python packages/maf-compaction/tests/benchmark_restored_tool_results.py --cache-rss
```
