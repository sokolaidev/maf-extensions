"""Ready-made :class:`CompactedViewStore` implementations: local files and Azure Blob Storage.

Both lay a part out at ``{prefix}/{conversation}/{agent}/{part}.json``. Each segment is
percent-quoted with dots included, so no segment is ``.`` or ``..``, and quoting character by
character keeps a quoted prefix a prefix. A segment longer than a file or blob name allows keeps
its quoted start and ends with a digest of the whole value (:func:`view_name`).

:class:`FileViewStore` serves one process. :class:`BlobViewStore` is shared by any number of
processes through blob ETags; it needs the ``azure-blob`` extra.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import tempfile
import threading
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import quote

from ._persisted_view import StoredView, ViewKey, ViewWriteConflict

if TYPE_CHECKING:
    from azure.core.exceptions import HttpResponseError
    from azure.storage.blob.aio import ContainerClient

#: The blob-name prefix, and directory under a file store's root, every part lives under.
VIEW_PREFIX: Final = "compaction-views"
_PART_SUFFIX: Final = ".json"
_SEPARATOR: Final = "/"
_DOT: Final = "."
_QUOTED_DOT: Final = "%2E"
#: The longest name segment either store writes: a file name may hold 255 bytes.
_MAX_SEGMENT: Final = 240
#: Starts the digest that stands in for what does not fit. ``quote`` never leaves an ``@``.
_DIGEST_MARKER: Final = "@"
_DIGEST_CHARS: Final = 32
#: A stored file's fields: the version its write minted, and the part.
_FILE_ETAG: Final = "etag"
_FILE_DATA: Final = "data"
_WINDOWS_LONG_PATH: Final = "\\\\?\\"
_WINDOWS_LONG_UNC: Final = "\\\\?\\UNC\\"
_UNC_PREFIX: Final = "\\\\"


def _quoted(value: str) -> str:
    return quote(value, safe="").replace(_DOT, _QUOTED_DOT)


def _segment(value: str) -> str:
    quoted = _quoted(value)
    if len(quoted) <= _MAX_SEGMENT:
        return quoted
    digest = hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()[:_DIGEST_CHARS]
    kept = quoted[: _MAX_SEGMENT - len(_DIGEST_MARKER) - _DIGEST_CHARS]
    return f"{kept}{_DIGEST_MARKER}{digest}"


def view_name(key: ViewKey, *, prefix: str = VIEW_PREFIX) -> str:
    """The blob name, or path under a file store's root, of one stored part."""
    return _SEPARATOR.join(
        (prefix, _segment(key.conversation), _segment(key.agent), f"{key.part}{_PART_SUFFIX}")
    )


def _conversation_prefix(conversation: str, prefix: str) -> str:
    return f"{prefix}{_SEPARATOR}{_segment(conversation)}{_SEPARATOR}"


def _encode(data: dict[str, Any]) -> bytes:
    return json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode()


def _changed(key: ViewKey) -> ViewWriteConflict:
    return ViewWriteConflict(f"{key.part} view of {key.agent!r} changed since it was read")


def _long_path(path: Path) -> Path:
    # Quoted ids make deep paths, which pass Windows' MAX_PATH without the long-path prefix.
    raw = str(path.resolve())
    if os.name != "nt" or raw.startswith(_WINDOWS_LONG_PATH):
        return Path(raw)
    if raw.startswith(_UNC_PREFIX):
        return Path(f"{_WINDOWS_LONG_UNC}{raw[len(_UNC_PREFIX) :]}")
    return Path(f"{_WINDOWS_LONG_PATH}{raw}")


def _read_stored(path: Path) -> StoredView | None:
    try:
        body = path.read_bytes()
    except FileNotFoundError:
        return None
    stored = json.loads(body)
    return StoredView(stored[_FILE_DATA], str(stored[_FILE_ETAG]))


def _replace(path: Path, body: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, suffix=_PART_SUFFIX)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(body)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def _missing_ok(function: object, path: str, error: BaseException) -> None:
    if not isinstance(error, FileNotFoundError):
        raise error


class FileViewStore:
    """A :class:`CompactedViewStore` in local files, for one process.

    Every write mints a new version and replaces the file atomically, so a write of the same
    bytes still makes a writer holding the older version conflict. The
    compare-and-replace holds a lock no other process sees, so processes that share a view
    need :class:`BlobViewStore` or a store of their own.
    """

    def __init__(self, root: Path | str, *, prefix: str = VIEW_PREFIX) -> None:
        self._root = Path(root)
        self._prefix = prefix
        # A thread lock held inside the worker: a cancelled caller cannot release it while its
        # worker still replaces the file.
        self._lock = threading.Lock()

    def _path(self, key: ViewKey) -> Path:
        return _long_path(self._root / view_name(key, prefix=self._prefix))

    async def read(self, key: ViewKey) -> StoredView | None:
        """Return the stored part, or None when there is none."""
        return await asyncio.to_thread(_read_stored, self._path(key))

    async def write(self, key: ViewKey, data: dict[str, Any], *, etag: str | None) -> str:
        """Store ``data`` if the stored version is ``etag``; raise ViewWriteConflict otherwise."""
        new = uuid.uuid4().hex
        body = _encode({_FILE_ETAG: new, _FILE_DATA: data})
        await asyncio.to_thread(self._write, key, body, etag)
        return new

    async def delete(self, key: ViewKey, *, etag: str) -> None:
        """Remove the part if the stored version is ``etag``; a part already gone is no error."""
        await asyncio.to_thread(self._delete, key, etag)

    async def purge_conversation(self, conversation: str) -> None:
        """Delete every agent's parts of ``conversation``, whatever their versions."""
        await asyncio.to_thread(self._purge, conversation)

    def _write(self, key: ViewKey, body: bytes, etag: str | None) -> None:
        path = self._path(key)
        with self._lock:
            stored = _read_stored(path)
            if (None if stored is None else stored.etag) != etag:
                raise _changed(key)
            _replace(path, body)

    def _delete(self, key: ViewKey, etag: str) -> None:
        path = self._path(key)
        with self._lock:
            stored = _read_stored(path)
            if stored is None:
                return
            if stored.etag != etag:
                raise _changed(key)
            path.unlink(missing_ok=True)

    def _purge(self, conversation: str) -> None:
        directory = _long_path(self._root / _conversation_prefix(conversation, self._prefix))
        with self._lock:
            shutil.rmtree(directory, onexc=_missing_ok)


def _container_missing(error: HttpResponseError) -> bool:
    from azure.storage.blob import StorageErrorCode

    code: object = getattr(error, "error_code", None)
    if isinstance(code, StorageErrorCode):
        code = code.value
    return code == StorageErrorCode.CONTAINER_NOT_FOUND.value


class BlobViewStore:
    """A :class:`CompactedViewStore` on an Azure Blob Storage container, shared by processes.

    Versions are the blobs' ETags: a first write sends ``If-None-Match: *`` and a replace or
    delete sends ``If-Match``. A missing part reads as None and deletes as done. A missing
    container is raised, never read as an absent view, so a misprovisioned host does not run
    against a store that never holds anything. Needs the ``azure-blob`` extra.
    """

    def __init__(self, container: ContainerClient, *, prefix: str = VIEW_PREFIX) -> None:
        self._container = container
        self._prefix = prefix

    def _blob(self, key: ViewKey) -> Any:
        return self._container.get_blob_client(view_name(key, prefix=self._prefix))

    async def read(self, key: ViewKey) -> StoredView | None:
        """Return the stored part, or None when there is none."""
        from azure.core.exceptions import ResourceNotFoundError

        try:
            download = await self._blob(key).download_blob()
            body = await download.readall()
        except ResourceNotFoundError as exc:
            if _container_missing(exc):
                raise
            return None
        return StoredView(json.loads(body), str(download.properties.etag))

    async def write(self, key: ViewKey, data: dict[str, Any], *, etag: str | None) -> str:
        """Store ``data`` if the stored version is ``etag``; raise ViewWriteConflict otherwise."""
        from azure.core import MatchConditions
        from azure.core.exceptions import (
            ResourceExistsError,
            ResourceModifiedError,
            ResourceNotFoundError,
        )

        blob = self._blob(key)
        body = _encode(data)
        try:
            if etag is None:
                result = await blob.upload_blob(body, overwrite=False)
            else:
                result = await blob.upload_blob(
                    body, overwrite=True, etag=etag, match_condition=MatchConditions.IfNotModified
                )
        except ResourceNotFoundError as exc:
            if _container_missing(exc) or etag is None:
                raise
            raise ViewWriteConflict(f"{key.part} view of {key.agent!r} was removed") from exc
        except (ResourceExistsError, ResourceModifiedError) as exc:
            raise _changed(key) from exc
        return str(result["etag"])

    async def delete(self, key: ViewKey, *, etag: str) -> None:
        """Remove the part if the stored version is ``etag``; a part already gone is no error."""
        from azure.core import MatchConditions
        from azure.core.exceptions import ResourceModifiedError, ResourceNotFoundError

        try:
            await self._blob(key).delete_blob(
                etag=etag, match_condition=MatchConditions.IfNotModified
            )
        except ResourceNotFoundError as exc:
            if _container_missing(exc):
                raise
        except ResourceModifiedError as exc:
            raise _changed(key) from exc

    async def purge_conversation(self, conversation: str) -> None:
        """Delete every agent's parts of ``conversation``, whatever their versions."""
        from azure.core.exceptions import ResourceNotFoundError

        prefix = _conversation_prefix(conversation, self._prefix)
        names = [item.name async for item in self._container.list_blobs(name_starts_with=prefix)]
        for name in names:
            try:
                await self._container.delete_blob(name)
            except ResourceNotFoundError as exc:
                if _container_missing(exc):
                    raise


__all__ = ["VIEW_PREFIX", "BlobViewStore", "FileViewStore", "view_name"]
