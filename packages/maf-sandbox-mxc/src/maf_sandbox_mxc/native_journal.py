"""Conservative process-crash recovery for a private, same-machine scratch tree."""

from __future__ import annotations

import re
import sqlite3
import stat
import subprocess
import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from . import idle, physical
from .host_store import Refused
from .private_root import prepare as verify_private_directory
from .process_identity import Identity, capture, stopped, terminate

if TYPE_CHECKING:
    from .shared_store import SharedStore


def audit_root(store: SharedStore) -> Path:
    """Refuse unowned scratch; callers hold the database transaction and session lock."""
    root = store.root / "scratch"
    if root.is_symlink() or root.is_junction():
        raise Refused("scratch root is not private")
    records = store.db.execute("SELECT token FROM launches").fetchall()
    tokens = {row[0] for row in records}
    if any(
        not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{32}", token) for token in tokens
    ):
        raise Refused("invalid scratch token")
    if root.exists():
        for path in root.iterdir():
            if (
                path.name not in tokens
                or path.is_symlink()
                or path.is_junction()
                or not path.is_dir()
            ):
                raise Refused("unknown or nonprivate scratch blocks admission and cleanup")
    return root


class NativeJournal:
    """Keep temporary capacity charged until the recorded helper and its files are gone."""

    def __init__(self, store: SharedStore):
        self.store = store

    def _row(self, call: str) -> sqlite3.Row:
        self.store._owner()  # pyright: ignore[reportPrivateUsage]
        row = self.store.db.execute(
            (
                "SELECT l.*,c.status,c.generation FROM launches l JOIN calls c ON "
                "c.session=l.session AND c.id=l.call WHERE l.session=? AND l.call=?"
            ),
            (self.store.session, call),
        ).fetchone()
        if row is None:
            raise Refused("call has no scratch reservation")
        return row

    def prepare(self, call: str) -> Path:
        """Create scratch only after admission; an existing directory is never reused."""
        with self.store._transaction():  # pyright: ignore[reportPrivateUsage]
            row = self._row(call)
            if (
                self.store._owner()["state"] != "active"  # pyright: ignore[reportPrivateUsage]
                or row["status"] != "pending"
                or row["generation"] != self.store.generation
                or row["state"] != "prepared"
            ):
                raise Refused("call is not prepared for this owner")
            root = audit_root(self.store)
            physical.check_headroom(self.store)
            path = root / row["token"]
            if path.exists():
                raise Refused("reserved workspace already exists")
            self.store.workspaces.reserve(path)
            if not path.is_dir() or path.is_symlink() or path.is_junction() or any(path.iterdir()):
                raise Refused("reserved workspace must be an empty private directory")
            audit_root(self.store)
            verify_private_directory(path)
            return path

    def start(self, call: str, boundary: Callable[[str], None] = lambda _: None) -> None:
        """Commit launch intent before spawning; legacy roots retain their existing protocol."""
        if not self.store.prelaunch_recovery:
            return
        with self.store._transaction():  # pyright: ignore[reportPrivateUsage]
            row = self._row(call)
            if (
                self.store._owner()["state"] != "active"  # pyright: ignore[reportPrivateUsage]
                or row["status"] != "pending"
                or row["generation"] != self.store.generation
                or row["state"] != "prepared"
                or row["identity"] is not None
            ):
                raise Refused("launch intent is not prepared for this owner")
            if not (audit_root(self.store) / row["token"]).is_dir():
                raise Refused("reserved scratch is unavailable")
            self.store.db.execute(
                "UPDATE launches SET state='starting' WHERE session=? AND call=?",
                (self.store.session, call),
            )
            boundary("before_spawn_intent")
        boundary("after_spawn_intent")

    def arm(
        self,
        call: str,
        child: subprocess.Popen[bytes],
        boundary: Callable[[str], None] = lambda _: None,
    ) -> None:
        """Persist identity before the header; format-7 callers must start before spawning."""
        boundary("after_spawn")
        identity = capture(child.pid)
        with self.store._transaction():  # pyright: ignore[reportPrivateUsage]
            row = self._row(call)
            if (
                self.store._owner()["state"] != "active"  # pyright: ignore[reportPrivateUsage]
                or row["status"] != "pending"
                or row["generation"] != self.store.generation
                or row["state"] != ("starting" if self.store.prelaunch_recovery else "prepared")
                or row["identity"] is not None
            ):
                raise Refused("launch is not prepared for this owner")
            path = audit_root(self.store) / row["token"]
            if not path.is_dir() or child.poll() is not None:
                raise Refused("helper or reserved scratch is unavailable")
            self.store.db.execute(
                "UPDATE launches SET identity=?,state='armed' WHERE session=? AND call=?",
                (identity.encode(), self.store.session, call),
            )
            boundary("before_launch_commit")
        boundary("after_launch_commit")

    def reclaim(self, call: str, boundary: Callable[[str], None] = lambda _: None) -> None:
        """Record cleanup intent, remove verified private entries, then release allowances."""
        with self.store._transaction():  # pyright: ignore[reportPrivateUsage]
            row = self._row(call)
            root = audit_root(self.store)
            if row["identity"] is None:
                if not self.store.prelaunch_recovery or row["state"] not in (
                    "prepared",
                    "cleaning",
                ):
                    raise Refused("unidentified launch requires explicit reconciliation")
                if row["status"] != "interrupted" or row["generation"] >= self.store.generation:
                    raise Refused("pre-launch cleanup requires a new owner")
            elif row["state"] not in ("armed", "cleaning"):
                raise Refused("unidentified launch requires explicit reconciliation")
            elif not stopped(Identity.decode(row["identity"])):
                raise Refused("helper is still alive")
            path = root / row["token"]
            self._inventory(path, row["charge"], row["entries"])
            self.store.db.execute(
                "UPDATE launches SET state='cleaning' WHERE session=? AND call=?",
                (self.store.session, call),
            )
            boundary("before_cleanup_intent")
        boundary("after_cleanup_intent")
        # The session lock excludes another supervisor; this experiment assumes no external writer.
        files, directories = self._inventory(path, row["charge"], row["entries"])
        self.store.workspaces.release(path, files=files, directories=directories)
        boundary("after_scratch_removal")
        with self.store._transaction():  # pyright: ignore[reportPrivateUsage]
            current = self._row(call)
            root = audit_root(self.store)
            if current["state"] != "cleaning" or current["identity"] != row["identity"]:
                raise Refused("cleanup identity changed")
            if (root / row["token"]).exists():
                raise Refused("scratch reclamation is incomplete")
            self.store.db.execute(
                (
                    "UPDATE calls SET status='interrupted' WHERE session=? AND id=? AND "
                    "status='pending'"
                ),
                (self.store.session, call),
            )
            self.store.db.execute(
                "DELETE FROM reservations WHERE session=? AND call=?", (self.store.session, call)
            )
            self.store.db.execute(
                "DELETE FROM launches WHERE session=? AND call=?", (self.store.session, call)
            )
            idle.finish(self.store)
            boundary("before_cleanup_release")
        boundary("after_cleanup_release")

    def expire_idle(self, boundary: Callable[[str], None] = lambda _: None) -> bool:
        """Finish retirement cleanup when the idle deadline is due or already retired."""
        if self.store.retire_idle(boundary) or self.store._owner()["state"] == "retired":  # pyright: ignore[reportPrivateUsage]
            self.delete(boundary)
            return True
        return False

    def delete(self, boundary: Callable[[str], None] = lambda _: None) -> None:
        """Retire before stopping recorded helpers; preserve retries and unresolved charges."""
        self.store.retire(boundary)
        calls = self.store.db.execute(
            "SELECT call,identity FROM launches WHERE session=? ORDER BY call",
            (self.store.session,),
        ).fetchall()
        for row in calls:
            if row["identity"] is not None:
                terminate(Identity.decode(row["identity"]))
                boundary("after_helper_termination")
            self.reclaim(row["call"], boundary)
        if self.store.db.execute(
            "SELECT 1 FROM reservations WHERE session=?", (self.store.session,)
        ).fetchone():
            raise Refused("outstanding reservation requires explicit recovery")

    @contextmanager
    def deletion(
        self,
        requested: threading.Event | None,
        boundary: Callable[[str], None] = lambda _: None,
    ) -> Generator[Callable[[], None]]:
        """Observe a host request on the owner thread; cleanup follows transport shutdown."""
        observed = False

        def check() -> None:
            nonlocal observed
            if observed or (requested is not None and requested.is_set()):
                observed = True
                self.store.retire(boundary)
                raise Refused("session deletion requested")

        try:
            check()
            yield check
            check()
        finally:
            if observed or (requested is not None and requested.is_set()):
                self.delete(boundary)

    def _inventory(
        self, path: Path, byte_limit: int, entry_limit: int
    ) -> tuple[list[Path], list[Path]]:
        root = self.store.root / "scratch"
        if path.parent != root or path.resolve().parent != root.resolve():
            raise Refused("scratch target escaped its managed root")
        if path.is_symlink() or path.is_junction():
            raise Refused("scratch target is not private")
        if not path.exists():
            return [], []
        files: list[Path] = []
        directories = [path]
        pending = [path]
        total = 0
        while pending:
            directory = pending.pop()
            for entry in directory.iterdir():
                info = entry.lstat()
                if entry.is_symlink() or entry.is_junction():
                    raise Refused("scratch contains links")
                if stat.S_ISDIR(info.st_mode):
                    directories.append(entry)
                    pending.append(entry)
                elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    files.append(entry)
                    total += info.st_size
                else:
                    raise Refused("scratch contains nonprivate entries")
                if total > byte_limit or len(files) + len(directories) > entry_limit:
                    raise Refused("scratch exceeds its reserved bounds")
        return files, directories
