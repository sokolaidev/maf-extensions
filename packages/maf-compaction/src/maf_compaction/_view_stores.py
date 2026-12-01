"""Ready-made :class:`CompactedViewStore` implementations: local files and Azure Blob Storage.

Both lay a part out at ``{prefix}/{conversation}/{agent}/{part}.json``. Each segment keeps
lowercase ASCII letters, digits, ``-``, ``_`` and ``~`` and writes every other UTF-8 byte as
``%xx`` in lowercase hex, so ids that differ only by case stay apart on a case-insensitive
filesystem and no segment is ``.``, ``..`` or a Windows device name. An empty id is ``%``. A
segment longer than a file or blob name allows keeps its escaped start and ends with a digest of
the whole value (:func:`view_name`).

:class:`FileViewStore` serves one process. :class:`BlobViewStore` is shared by any number of
processes through blob ETags; it needs the ``azure-blob`` extra.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import string
import tempfile
import threading
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from ._offload import off_loop
from ._persisted_view import StoredView, ViewKey, ViewWriteConflict

if TYPE_CHECKING:
    from azure.core.exceptions import HttpResponseError
    from azure.storage.blob.aio import ContainerClient

#: The blob-name prefix, and directory under a file store's root, every part lives under.
VIEW_PREFIX: Final = "compaction-views"
_PART_SUFFIX: Final = ".json"
_SEPARATOR: Final = "/"
#: Characters a segment keeps as they are: none differs from another by case alone.
_PLAIN: Final = frozenset(string.ascii_lowercase + string.digits + "-_~")
_ESCAPE: Final = "%"
#: The segment of an empty id. Every other escape is ``%`` and two hex digits.
_EMPTY_SEGMENT: Final = _ESCAPE
#: Names Windows reserves for devices in any directory; a segment that spells one is escaped.
_WINDOWS_DEVICES: Final = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"{device}{digit}" for device in ("com", "lpt") for digit in string.digits}
)
#: The longest name segment either store writes: a file name may hold 255 bytes.
_MAX_SEGMENT: Final = 240
#: Starts the digest that stands in for what does not fit. No escaped segment holds an ``@``.
_DIGEST_MARKER: Final = "@"
_DIGEST_CHARS: Final = 32
#: A stored file's fields: the version its write minted, and the part.
_FILE_ETAG: Final = "etag"
_FILE_DATA: Final = "data"
#: A store prefix: one or more relative segments of plain characters, none of them ``.``-only.
_PREFIX_PATTERN: Final = re.compile(
    r"(?!\.+(?:/|$))[A-Za-z0-9_.~-]+(?:/(?!\.+(?:/|$))[A-Za-z0-9_.~-]+)*"
)
_WINDOWS_LONG_PATH: Final = "\\\\?\\"
_WINDOWS_LONG_UNC: Final = "\\\\?\\UNC\\"
_UNC_PREFIX: Final = "\\\\"


def _escaped_char(char: str) -> str:
    return "".join(f"{_ESCAPE}{byte:02x}" for byte in char.encode("utf-8", "surrogatepass"))


def _escaped(value: str) -> str:
    if not value:
        return _EMPTY_SEGMENT
    escaped = "".join(char if char in _PLAIN else _escaped_char(char) for char in value)
    if escaped in _WINDOWS_DEVICES:
        return f"{_escaped_char(escaped[0])}{escaped[1:]}"
    return escaped


def _segment(value: str) -> str:
    escaped = _escaped(value)
    if len(escaped) <= _MAX_SEGMENT:
        return escaped
    digest = hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()[:_DIGEST_CHARS]
    kept = escaped[: _MAX_SEGMENT - len(_DIGEST_MARKER) - _DIGEST_CHARS]
    return f"{kept}{_DIGEST_MARKER}{digest}"


def _checked_prefix(prefix: str) -> str:
    """``prefix``, or ValueError unless it is a relative path that stays below a store's root."""
    if _PREFIX_PATTERN.fullmatch(prefix) is None:
        raise ValueError(
            f"prefix {prefix!r} must be nonempty relative segments of letters, digits and ._~-, "
            "none of them '.' or '..'"
        )
    return prefix


def view_name(key: ViewKey, *, prefix: str = VIEW_PREFIX) -> str:
    """The blob name, or path under a file store's root, of one stored part."""
    return _SEPARATOR.join(
        (prefix, _segment(key.conversation), _segment(key.agent), f"{key.part}{_PART_SUFFIX}")
    )


def _conversation_prefix(conversation: str, prefix: str) -> str:
    return f"{prefix}{_SEPARATOR}{_segment(conversation)}{_SEPARATOR}"


def _encode(data: dict[str, Any]) -> bytes:
    return json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode()


def _decode(body: bytes) -> Any:
    return json.loads(body)


def _changed(key: ViewKey) -> ViewWriteConflict:
    return ViewWriteConflict(f"{key.part} view of {key.agent!r} changed since it was read")


def _long_path(path: Path) -> Path:
    # Escaped ids make deep paths, which pass Windows' MAX_PATH without the long-path prefix.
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
    stored = _decode(body)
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


#: One lock for every file store in the process, so two stores over the same files fence each
#: other. It is held inside the worker thread: a cancelled caller cannot release it while its
#: worker still replaces the file.
_FILE_LOCK: Final = threading.Lock()


class FileViewStore:
    """A :class:`CompactedViewStore` in local files, for one process.

    Every write mints a new version and replaces the file atomically, so a write of the same
    bytes still makes a writer holding the older version conflict. The compare-and-replace holds
    a lock shared by every file store in the process and seen by no other process, so processes
    that share a view need :class:`BlobViewStore` or a store of their own. Encoding, decoding and
    file access, path resolution included, run off the event loop. A cancelled write, delete or
    purge that has started finishes before the cancellation reaches the caller, so no abandoned
    worker changes the files after the caller has moved on; one not yet started never runs.
    ``prefix`` must be a relative path that stays below ``root``; anything else raises
    ValueError.
    """

    def __init__(self, root: Path | str, *, prefix: str = VIEW_PREFIX) -> None:
        self._root = Path(root)
        self._prefix = _checked_prefix(prefix)

    def _path(self, key: ViewKey) -> Path:
        return _long_path(self._root / view_name(key, prefix=self._prefix))

    async def read(self, key: ViewKey) -> StoredView | None:
        """Return the stored part, or None when there is none."""
        return await asyncio.to_thread(self._read, key)

    async def write(self, key: ViewKey, data: dict[str, Any], *, etag: str | None) -> str:
        """Store ``data`` if the stored version is ``etag``; raise ViewWriteConflict otherwise."""
        return await off_loop(self._write, key, data, etag)

    async def delete(self, key: ViewKey, *, etag: str) -> None:
        """Remove the part if the stored version is ``etag``; a part already gone is no error."""
        await off_loop(self._delete, key, etag)

    async def purge_conversation(self, conversation: str) -> None:
        """Delete every agent's parts of ``conversation``, whatever their versions."""
        await off_loop(self._purge, conversation)

    def _read(self, key: ViewKey) -> StoredView | None:
        return _read_stored(self._path(key))

    def _write(self, key: ViewKey, data: dict[str, Any], etag: str | None) -> str:
        path = self._path(key)
        new = uuid.uuid4().hex
        body = _encode({_FILE_ETAG: new, _FILE_DATA: data})
        with _FILE_LOCK:
            stored = _read_stored(path)
            if (None if stored is None else stored.etag) != etag:
                raise _changed(key)
            _replace(path, body)
        return new

    def _delete(self, key: ViewKey, etag: str) -> None:
        path = self._path(key)
        with _FILE_LOCK:
            stored = _read_stored(path)
            if stored is None:
                return
            if stored.etag != etag:
                raise _changed(key)
            path.unlink(missing_ok=True)

    def _purge(self, conversation: str) -> None:
        directory = _long_path(self._root / _conversation_prefix(conversation, self._prefix))
        with _FILE_LOCK:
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
    against a store that never holds anything. Encoding and decoding run off the event loop.
    ``prefix`` follows the file store's rule. Needs the ``azure-blob`` extra.
    """

    def __init__(self, container: ContainerClient, *, prefix: str = VIEW_PREFIX) -> None:
        self._container = container
        self._prefix = _checked_prefix(prefix)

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
        return StoredView(await asyncio.to_thread(_decode, body), str(download.properties.etag))

    async def write(self, key: ViewKey, data: dict[str, Any], *, etag: str | None) -> str:
        """Store ``data`` if the stored version is ``etag``; raise ViewWriteConflict otherwise."""
        from azure.core import MatchConditions
        from azure.core.exceptions import (
            ResourceExistsError,
            ResourceModifiedError,
            ResourceNotFoundError,
        )

        blob = self._blob(key)
        body = await asyncio.to_thread(_encode, data)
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
