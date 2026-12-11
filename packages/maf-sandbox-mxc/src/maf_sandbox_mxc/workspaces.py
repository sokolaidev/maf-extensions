"""Host ports and a local filesystem adapter for short-lived and recoverable MXC workspaces."""

from __future__ import annotations

import tempfile
from collections.abc import Generator, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from . import private_root
from .host_store import Refused

Purpose = Literal["installation", "bootstrap", "transfer"]


class MxcWorkspaces(Protocol):
    """Supply private filesystem storage usable by the native helper and SQLite recovery."""

    def temporary(self, near: Path, purpose: Purpose) -> AbstractContextManager[Path]:
        """Lease an existing, empty private directory; clean it up on context exit."""
        raise NotImplementedError

    def reserve(self, path: Path) -> None:
        """Create a new private workspace at the journal's exclusive recovery address."""
        raise NotImplementedError

    def release(self, path: Path, *, files: Sequence[Path], directories: Sequence[Path]) -> None:
        """Remove the audited inventory, including the reserved directory, after helper exit."""
        raise NotImplementedError


@dataclass(frozen=True)
class LocalMxcWorkspaces:
    """Lease directories under a host-selected root, or beside the host-supplied destination."""

    temporary_root: Path | None = None

    @contextmanager
    def temporary(self, near: Path, purpose: Purpose) -> Generator[Path]:
        """Allocate and release a unique local workspace under the configured parent."""
        parent = near if self.temporary_root is None else self.temporary_root
        if not parent.is_absolute():
            raise Refused("workspace parent must be absolute")
        private_root.require_local_volume(parent)
        private_root.ordinary_path(parent)
        if self.temporary_root is not None:
            private_root.prepare(parent)
        with tempfile.TemporaryDirectory(dir=parent, prefix=f"mxc-{purpose}-") as work:
            yield Path(work)

    def reserve(self, path: Path) -> None:
        """Create the recorded recovery address exclusively after journal admission."""
        path.parent.mkdir(mode=0o700, exist_ok=True)
        path.mkdir(mode=0o700)

    def release(self, path: Path, *, files: Sequence[Path], directories: Sequence[Path]) -> None:
        """Remove verified files before their directories, without following unknown entries."""
        if any(not entry.is_relative_to(path) for entry in (*files, *directories)):
            raise Refused("workspace inventory escapes the reserved directory")
        for file in files:
            file.unlink()
        for directory in reversed(directories):
            directory.rmdir()


@contextmanager
def temporary_workspace(provider: MxcWorkspaces, near: Path, purpose: Purpose) -> Generator[Path]:
    """Validate a host lease before writing data or launching a native process."""
    near = near.absolute()
    with provider.temporary(near, purpose) as work:
        if not work.is_absolute():
            raise Refused("workspace lease must be absolute")
        private_root.require_local_volume(work)
        private_root.ordinary_path(work)
        if near.is_relative_to(work):
            raise Refused("workspace lease overlaps its owner directory")
        if not work.is_dir() or any(work.iterdir()):
            raise Refused("workspace lease must be an existing empty directory")
        private_root.prepare(work)
        if purpose != "bootstrap" and work.stat().st_dev != near.stat().st_dev:
            raise Refused("workspace lease must support same-volume publication")
        yield work
