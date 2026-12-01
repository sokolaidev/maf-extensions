"""The ready-made view stores honour the store protocol's version fence (#3077).

One conformance suite runs over every store the package ships, :class:`InMemoryViewStore`
included as the reference. The Blob store runs against a fake container that raises the Azure
SDK's own exceptions for the conditions the store sends.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import threading
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from agent_framework import AgentSession
from azure.core import MatchConditions
from azure.core.exceptions import ResourceExistsError, ResourceModifiedError, ResourceNotFoundError
from test_call_carryover import _budget, _Rebuilding, _registry, _transcript
from test_persisted_view_passes import _modes, _pass

from maf_compaction import (
    VIEW_PREFIX,
    BlobViewStore,
    FileViewStore,
    InMemoryViewStore,
    ViewKey,
    ViewPart,
    ViewWriteConflict,
    _view_stores,
    view_name,
)

pytestmark = pytest.mark.anyio

PART: dict[str, Any] = {"version": 1, "layout": "{}"}
OTHER: dict[str, Any] = {"version": 1, "layout": "[]"}


def _key(conversation: str = "c1", agent: str = "advisor", part: ViewPart = ViewPart.EARLIER):
    return ViewKey(conversation, agent, part)


@dataclass
class _Blob:
    data: bytes
    etag: str


class _FakeBlobClient:
    def __init__(self, container: _FakeContainer, name: str) -> None:
        self._container = container
        self._name = name

    async def download_blob(self) -> Any:
        blob = self._container.blobs.get(self._name)
        if blob is None:
            raise ResourceNotFoundError(f"{self._name} not found")

        async def readall() -> bytes:
            return blob.data

        return SimpleNamespace(properties=SimpleNamespace(etag=blob.etag), readall=readall)

    async def upload_blob(
        self,
        data: bytes,
        *,
        overwrite: bool = False,
        etag: str | None = None,
        match_condition: MatchConditions | None = None,
    ) -> dict[str, Any]:
        existing = self._container.blobs.get(self._name)
        if match_condition is MatchConditions.IfNotModified:
            if existing is None:
                raise ResourceNotFoundError(f"{self._name} not found")
            if existing.etag != etag:
                raise ResourceModifiedError("the condition specified is not met")
        elif not overwrite and existing is not None:
            raise ResourceExistsError("the blob already exists")
        self._container.versions += 1
        new = f'"0x{self._container.versions}"'
        self._container.blobs[self._name] = _Blob(data, new)
        return {"etag": new}

    async def delete_blob(
        self, *, etag: str | None = None, match_condition: MatchConditions | None = None
    ) -> None:
        existing = self._container.blobs.get(self._name)
        if existing is None:
            raise ResourceNotFoundError(f"{self._name} not found")
        if match_condition is MatchConditions.IfNotModified and existing.etag != etag:
            raise ResourceModifiedError("the condition specified is not met")
        del self._container.blobs[self._name]


class _FakeContainer:
    def __init__(self) -> None:
        self.blobs: dict[str, _Blob] = {}
        self.versions = 0

    def get_blob_client(self, name: str) -> _FakeBlobClient:
        return _FakeBlobClient(self, name)

    async def list_blobs(self, *, name_starts_with: str) -> AsyncIterator[Any]:
        for name in sorted(self.blobs):
            if name.startswith(name_starts_with):
                yield SimpleNamespace(name=name)

    async def delete_blob(self, name: str) -> None:
        await self.get_blob_client(name).delete_blob()


def _blob_store(container: _FakeContainer | None = None) -> BlobViewStore:
    return BlobViewStore(container or _FakeContainer())  # pyright: ignore[reportArgumentType]


@pytest.fixture(params=["memory", "file", "blob"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> Any:
    if request.param == "file":
        return FileViewStore(tmp_path)
    if request.param == "blob":
        return _blob_store()
    return InMemoryViewStore()


@pytest.fixture(params=["file", "blob"])
def purgeable(request: pytest.FixtureRequest, tmp_path: Path) -> Any:
    return FileViewStore(tmp_path) if request.param == "file" else _blob_store()


async def test_a_missing_part_reads_as_none(store: Any) -> None:
    assert await store.read(_key()) is None


async def test_a_create_over_an_existing_part_conflicts(store: Any) -> None:
    await store.write(_key(), PART, etag=None)

    with pytest.raises(ViewWriteConflict):
        await store.write(_key(), OTHER, etag=None)

    stored = await store.read(_key())
    assert stored is not None and stored.data == PART


async def test_a_write_replaces_only_the_version_it_read(store: Any) -> None:
    first = await store.write(_key(), PART, etag=None)
    stored = await store.read(_key())
    assert stored is not None and (stored.data, stored.etag) == (PART, first)

    second = await store.write(_key(), OTHER, etag=first)
    assert second != first
    with pytest.raises(ViewWriteConflict):
        await store.write(_key(), PART, etag=first)

    stored = await store.read(_key())
    assert stored is not None and (stored.data, stored.etag) == (OTHER, second)


async def test_rewriting_the_same_data_still_changes_the_version(store: Any) -> None:
    first = await store.write(_key(), PART, etag=None)
    second = await store.write(_key(), PART, etag=first)

    assert second != first
    with pytest.raises(ViewWriteConflict):
        await store.write(_key(), OTHER, etag=first)
    with pytest.raises(ViewWriteConflict):
        await store.delete(_key(), etag=first)


async def test_a_part_deleted_and_created_again_fences_out_the_first_version(store: Any) -> None:
    first = await store.write(_key(), PART, etag=None)
    await store.delete(_key(), etag=first)
    again = await store.write(_key(), PART, etag=None)

    assert again != first
    with pytest.raises(ViewWriteConflict):
        await store.write(_key(), PART, etag=first)
    with pytest.raises(ViewWriteConflict):
        await store.delete(_key(), etag=first)


async def test_a_write_back_to_earlier_data_still_fences_out_the_middle_version(store: Any) -> None:
    first = await store.write(_key(), PART, etag=None)
    middle = await store.write(_key(), OTHER, etag=first)
    await store.write(_key(), PART, etag=middle)

    with pytest.raises(ViewWriteConflict):
        await store.write(_key(), OTHER, etag=first)
    with pytest.raises(ViewWriteConflict):
        await store.write(_key(), OTHER, etag=middle)


async def test_a_write_naming_a_vanished_part_conflicts(store: Any) -> None:
    etag = await store.write(_key(), PART, etag=None)
    await store.delete(_key(), etag=etag)

    with pytest.raises(ViewWriteConflict):
        await store.write(_key(), PART, etag=etag)
    assert await store.read(_key()) is None


async def test_a_delete_removes_only_the_version_it_read(store: Any) -> None:
    first = await store.write(_key(), PART, etag=None)
    second = await store.write(_key(), OTHER, etag=first)

    with pytest.raises(ViewWriteConflict):
        await store.delete(_key(), etag=first)
    assert await store.read(_key()) is not None

    await store.delete(_key(), etag=second)
    assert await store.read(_key()) is None


async def test_deleting_a_missing_part_is_no_error(store: Any) -> None:
    await store.delete(_key(), etag="never-stored")


async def test_parts_are_kept_apart_by_conversation_agent_and_part(store: Any) -> None:
    keys = [
        _key(conversation, agent, part)
        for conversation in ("c1", "c2")
        for agent in ("advisor", "subagent:x")
        for part in ViewPart
    ]
    for index, key in enumerate(keys):
        await store.write(key, {"index": index}, etag=None)

    for index, key in enumerate(keys):
        stored = await store.read(key)
        assert stored is not None and stored.data == {"index": index}


@pytest.mark.parametrize(
    "keys",
    [
        [_key("SessionA"), _key("sessiona"), _key("SESSIONA")],
        [_key("c1", "Agent"), _key("c1", "agent")],
        [_key(""), _key("%"), _key("%25")],
        [_key("", "a"), _key("a", "")],
        [_key("con"), _key("CON"), _key("%63on")],
    ],
    ids=["case-conversation", "case-agent", "empty", "empty-swapped", "device-name"],
)
async def test_ids_kept_apart_by_the_protocol_stay_apart_in_the_store(
    store: Any, keys: list[ViewKey]
) -> None:
    for index, key in enumerate(keys):
        await store.write(key, {"index": index}, etag=None)

    for index, key in enumerate(keys):
        stored = await store.read(key)
        assert stored is not None and stored.data == {"index": index}


async def test_a_read_hands_back_a_copy(store: Any) -> None:
    await store.write(_key(), {"nested": {"value": 1}}, etag=None)
    stored = await store.read(_key())
    assert stored is not None
    stored.data["nested"]["value"] = 2

    again = await store.read(_key())
    assert again is not None and again.data == {"nested": {"value": 1}}


async def test_a_purge_removes_one_conversation_and_keeps_the_rest(purgeable: Any) -> None:
    mine = [_key("c1", agent, part) for agent in ("advisor", "subagent:x") for part in ViewPart]
    # "c1x" starts with "c1", so a purge that matched by bare prefix would take it too.
    others = [_key(conversation) for conversation in ("c2", "c1x", "c1/x")]
    for key in mine + others:
        await purgeable.write(key, PART, etag=None)

    await purgeable.purge_conversation("c1")
    await purgeable.purge_conversation("never-stored")
    await purgeable.purge_conversation("C1")

    assert [await purgeable.read(key) for key in mine] == [None] * len(mine)
    assert all([await purgeable.read(key) is not None for key in others])


def test_a_view_name_escapes_every_segment_in_lowercase() -> None:
    name = view_name(ViewKey("T1::a/b", "subagent:x.y", ViewPart.CURRENT))

    assert name == f"{VIEW_PREFIX}/%541%3a%3aa%2fb/subagent%3ax%2ey/current.json"
    assert name == name.lower()


async def test_purging_an_empty_conversation_keeps_every_other(purgeable: Any) -> None:
    keys = [_key(""), _key("c1"), _key("c2", "")]
    for key in keys:
        await purgeable.write(key, PART, etag=None)

    await purgeable.purge_conversation("")

    assert await purgeable.read(keys[0]) is None
    assert all([await purgeable.read(key) is not None for key in keys[1:]])


@pytest.mark.parametrize("value", ["con", "CON", "nul", "com1", "LPT9", "aux"])
def test_no_segment_is_a_windows_device_name(value: str) -> None:
    segment = view_name(ViewKey(value, "a", ViewPart.EARLIER)).split("/")[1]

    assert segment.lower() not in {"con", "prn", "aux", "nul"} | {
        f"{d}{n}" for d in ("com", "lpt") for n in "0123456789"
    }


@pytest.mark.parametrize("value", [".", "..", "a/../b", ""])
def test_no_segment_leaves_the_store_root(value: str) -> None:
    segments = view_name(ViewKey(value, value, ViewPart.EARLIER)).split("/")

    assert len(segments) == 4
    assert not {".", "..", ""} & set(segments)


def test_an_overlong_segment_keeps_its_start_and_ends_with_a_digest() -> None:
    long = "x" * 300
    other = "x" * 299 + "y"

    segment = view_name(ViewKey(long, "a", ViewPart.EARLIER)).split("/")[1]

    assert len(segment) == 240
    assert segment.startswith("x" * 200)
    digest = hashlib.sha256(long.encode()).hexdigest()[:32]
    assert segment.endswith(f"@{digest}")
    assert segment != view_name(ViewKey(other, "a", ViewPart.EARLIER)).split("/")[1]


async def test_an_overlong_conversation_still_stores_and_purges(tmp_path: Path) -> None:
    store = FileViewStore(tmp_path)
    key = _key("é" * 400)

    await store.write(key, PART, etag=None)
    assert await store.read(key) is not None

    await store.purge_conversation(key.conversation)
    assert await store.read(key) is None


async def test_the_file_store_keeps_the_version_beside_the_part_and_leaves_no_temporary(
    tmp_path: Path,
) -> None:
    store = FileViewStore(tmp_path)

    etag = await store.write(_key(), PART, etag=None)

    path = tmp_path / view_name(_key())
    assert json.loads(path.read_bytes()) == {"etag": etag, "data": PART}
    assert [p.name for p in path.parent.iterdir()] == ["earlier.json"]


async def test_concurrent_file_creates_let_exactly_one_win(tmp_path: Path) -> None:
    store = FileViewStore(tmp_path)

    async def create(index: int) -> str | None:
        try:
            return await store.write(_key(), {"index": index}, etag=None)
        except ViewWriteConflict:
            return None

    results = await asyncio.gather(*(create(index) for index in range(16)))

    assert sum(result is not None for result in results) == 1


async def test_two_file_stores_over_one_root_fence_each_other(tmp_path: Path) -> None:
    stores = [FileViewStore(tmp_path), FileViewStore(tmp_path)]

    async def create(index: int) -> str | None:
        try:
            return await stores[index % 2].write(_key(), {"index": index}, etag=None)
        except ViewWriteConflict:
            return None

    results = await asyncio.gather(*(create(index) for index in range(32)))

    assert sum(result is not None for result in results) == 1


@pytest.mark.parametrize("kind", ["file", "blob"])
async def test_encoding_and_decoding_run_off_the_event_loop(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loop_thread = threading.get_ident()
    threads: dict[str, set[int]] = {"encode": set(), "decode": set()}
    encode, decode = _view_stores._encode, _view_stores._decode  # pyright: ignore[reportPrivateUsage]

    def recorded_encode(data: dict[str, Any]) -> bytes:
        threads["encode"].add(threading.get_ident())
        return encode(data)

    def recorded_decode(body: bytes) -> Any:
        threads["decode"].add(threading.get_ident())
        return decode(body)

    monkeypatch.setattr(_view_stores, "_encode", recorded_encode)
    monkeypatch.setattr(_view_stores, "_decode", recorded_decode)
    store: Any = FileViewStore(tmp_path) if kind == "file" else _blob_store()

    await store.write(_key(), PART, etag=None)
    assert await store.read(_key()) is not None

    assert threads["encode"] and threads["decode"]
    assert loop_thread not in threads["encode"] | threads["decode"]


async def test_a_cancelled_write_finishes_before_the_caller_moves_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = FileViewStore(tmp_path)
    entered, release = threading.Event(), threading.Event()
    encode = _view_stores._encode  # pyright: ignore[reportPrivateUsage]

    def slow_encode(data: dict[str, Any]) -> bytes:
        entered.set()
        release.wait(5)
        return encode(data)

    monkeypatch.setattr(_view_stores, "_encode", slow_encode)
    writing = asyncio.ensure_future(store.write(_key(), PART, etag=None))
    while not entered.is_set():
        await asyncio.sleep(0.01)
    writing.cancel()
    asyncio.get_running_loop().call_later(0.2, release.set)

    with pytest.raises(asyncio.CancelledError):
        await writing
    # The caller saw the cancellation only once the write was done, so this purge follows it.
    await store.purge_conversation("c1")
    await asyncio.sleep(0.5)

    assert await store.read(_key()) is None


async def test_a_store_prefix_places_every_part_under_it(tmp_path: Path) -> None:
    container = _FakeContainer()
    await _blob_store(container).write(_key(), PART, etag=None)
    await BlobViewStore(container, prefix="views").write(  # pyright: ignore[reportArgumentType]
        _key(), OTHER, etag=None
    )

    assert sorted(container.blobs) == [view_name(_key()), view_name(_key(), prefix="views")]
    await FileViewStore(tmp_path, prefix="views").write(_key(), PART, etag=None)
    assert (tmp_path / view_name(_key(), prefix="views")).is_file()


@pytest.mark.parametrize(
    "prefix",
    [
        "",
        "/",
        "/abs",
        "views/",
        "/views",
        "..",
        "a/../b",
        "a/./b",
        ".",
        "...",
        "a//b",
        "a\\b",
        "c:/x",
    ],
)
def test_a_prefix_that_could_leave_the_root_is_refused(prefix: str, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="prefix"):
        FileViewStore(tmp_path, prefix=prefix)
    with pytest.raises(ValueError, match="prefix"):
        BlobViewStore(_FakeContainer(), prefix=prefix)  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize("prefix", ["views", "a/b", "v1.2", ".hidden", "a-b_c~d"])
async def test_a_relative_prefix_stays_below_the_root(prefix: str, tmp_path: Path) -> None:
    store = FileViewStore(tmp_path, prefix=prefix)
    await store.write(_key(), PART, etag=None)

    path = (tmp_path / view_name(_key(), prefix=prefix)).resolve()
    assert path.is_file() and path.is_relative_to(tmp_path.resolve())


async def test_file_paths_resolve_off_the_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loop_thread = threading.get_ident()
    threads: set[int] = set()
    long_path = _view_stores._long_path  # pyright: ignore[reportPrivateUsage]

    def recorded(path: Path) -> Path:
        threads.add(threading.get_ident())
        return long_path(path)

    monkeypatch.setattr(_view_stores, "_long_path", recorded)
    store = FileViewStore(tmp_path)

    etag = await store.write(_key(), PART, etag=None)
    await store.read(_key())
    await store.delete(_key(), etag=etag)
    await store.purge_conversation("c1")

    assert threads and loop_thread not in threads


async def test_a_missing_container_is_raised_not_read_as_an_absent_view() -> None:
    class _NoContainer(_FakeContainer):
        def get_blob_client(self, name: str) -> Any:
            async def missing(*_args: Any, **_kwargs: Any) -> Any:
                error = ResourceNotFoundError("container not found")
                error.error_code = "ContainerNotFound"  # pyright: ignore[reportAttributeAccessIssue]
                raise error

            return SimpleNamespace(download_blob=missing, upload_blob=missing, delete_blob=missing)

    store = _blob_store(_NoContainer())

    with pytest.raises(ResourceNotFoundError):
        await store.read(_key())
    with pytest.raises(ResourceNotFoundError):
        await store.write(_key(), PART, etag=None)
    with pytest.raises(ResourceNotFoundError):
        await store.write(_key(), PART, etag="e")
    with pytest.raises(ResourceNotFoundError):
        await store.delete(_key(), etag="e")


async def test_another_process_resumes_from_a_file_store(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    transcript = _transcript(14, 10, 6)
    budget = _budget(transcript, 0.6)
    session = AgentSession(session_id="moved")
    host = _Rebuilding(transcript)
    await _pass(_registry(budget, [], view_store=FileViewStore(tmp_path)), session, host.hand())
    host.answered(1)

    kept_registry = _registry(budget, [], view_store=InMemoryViewStore())
    kept_session = AgentSession(session_id="kept")
    kept_host = _Rebuilding(transcript)
    await _pass(kept_registry, kept_session, kept_host.hand())
    kept_host.answered(1)
    expected = await _pass(kept_registry, kept_session, kept_host.hand())

    second = _registry(budget, [], view_store=FileViewStore(tmp_path))
    with caplog.at_level(logging.INFO, logger="maf_compaction"):
        sent = await _pass(second, session, host.hand())

    assert sent == expected
    assert _modes(caplog) == ["persisted view restored"]
