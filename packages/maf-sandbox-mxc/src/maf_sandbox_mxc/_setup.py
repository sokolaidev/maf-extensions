"""Prepare the qualified local MXC file profile and its private journal."""

from __future__ import annotations

import ctypes
import os
import platform
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import replace
from http.client import HTTPMessage
from pathlib import Path
from typing import IO
from urllib.parse import urlsplit

from . import private_root
from ._config import MxcSandboxConfig, startup_identity
from ._state import Catalog
from .host_call import digest
from .host_store import Refused, _lock  # pyright: ignore[reportPrivateUsage]
from .shared_store import Limits, ScratchLimits

PROFILE = "mxc-1.0.1-directory-closed-v1"
RELEASE = "https://github.com/sokolaidev/maf-extensions/releases/download/mxc-runtime-files-v1"
# Immutable archive and executable identities, in that order.
PINS = {
    "linux-x86_64": (
        "c6496f461e1db271bb23328e4b35d3ec19dc15227b823ba27756c1c9800ea7e7",
        "f63afaf85a7b3020c4555e053db5bda5c754370f4a83e8fa05cea34fc5b9df2f",
    ),
    "windows-x86_64": (
        "8340eaae6b0b4e0ae56d13ea9e951aa1a7188c077cf2b9dbe2358776b77f1636",
        "281cf35ef0273ac75e4e7cd6189e74e3881b5beda003039b6036934206159a32",
    ),
}
INITRD = "0fe48a092e5d7810ad883c204786270ba49e15058451e0871d5d1075102a80cd"
MAX_ARCHIVE = 512 * 1024**2
DEFAULT_LIMITS = Limits(32 * 1024**3, 64 * 1024**3, result_bytes=32 * 1024**2)
DEFAULT_SCRATCH = ScratchLimits(6 * 1024**3, 100_000, 12 * 1024**3)


def _platform() -> str:
    if platform.machine().lower() not in ("amd64", "x86_64"):
        raise Refused("MXC requires x86-64")
    if sys.platform == "linux":
        import fcntl

        with Path("/dev/kvm").open("rb+", buffering=0) as device:
            if fcntl.ioctl(device.fileno(), 0xAE00) != 12:
                raise Refused("MXC requires KVM API 12")
        return "linux-x86_64"
    if sys.platform == "win32":
        present, size = ctypes.c_int32(), ctypes.c_uint32()
        query = ctypes.WinDLL("WinHvPlatform.dll").WHvGetCapability
        query.argtypes = (ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p)
        query.restype = ctypes.c_long
        if (
            query(0, ctypes.byref(present), 4, ctypes.byref(size))
            or size.value != 4
            or not present.value
        ):
            raise Refused("MXC requires Windows Hypervisor Platform")
        return "windows-x86_64"
    raise Refused("MXC requires Linux/KVM or Windows/WHP")


class _ReleaseRedirect(urllib.request.HTTPRedirectHandler):
    """Keep anonymous release downloads on GitHub's HTTPS asset hosts."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        url = urlsplit(newurl)
        if url.scheme != "https" or url.netloc not in {
            "github.com",
            "release-assets.githubusercontent.com",
            "objects.githubusercontent.com",
        }:
            raise Refused("unexpected MXC runtime redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _copy(source: IO[bytes], dest: Path, limit: int, deadline: float) -> None:
    remaining = limit
    with dest.open("xb") as out:
        while chunk := source.read(min(remaining + 1, 1024 * 1024)):
            remaining -= len(chunk)
            if remaining < 0 or time.monotonic() > deadline:
                raise Refused("MXC asset exceeds setup limits")
            out.write(chunk)


def _bootstrap(stage: Path, platform_id: str, bundle: Path | None) -> None:
    archive = stage / "download.zip"
    deadline = time.monotonic() + 600
    if bundle is None:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _ReleaseRedirect())
        url = f"{RELEASE}/mxc-{platform_id}.zip"
        try:
            with opener.open(url, timeout=30) as response:
                _copy(response, archive, MAX_ARCHIVE, deadline)
        except urllib.error.URLError:
            raise Refused("MXC runtime download failed; supply the pinned offline bundle") from None
    else:
        _require_local_volume(bundle)
        if sys.platform == "win32":
            _ordinary_path(bundle.absolute())
        if not bundle.is_file() or bundle.is_symlink() or bundle.is_junction():
            raise Refused("expected an offline MXC bundle file")
        with bundle.open("rb") as source:
            _copy(source, archive, MAX_ARCHIVE, deadline)
    bundle_hash, helper_hash = PINS[platform_id]
    if digest(archive) != bundle_hash:
        raise Refused("MXC runtime bundle checksum differs")
    agent = stage / "agent"
    agent.mkdir(mode=0o700)
    executable = stage / ("helper.exe" if sys.platform == "win32" else "helper")
    initrd = agent / "initrd.cpio"
    with zipfile.ZipFile(archive) as zip_file:
        if sorted(zip_file.namelist()) != ["helper", "initrd.cpio"]:
            raise Refused("unexpected runtime bundle inventory")
        for member, target, maximum in (
            ("helper", executable, 256 * 1024**2),
            ("initrd.cpio", initrd, 419319296),
        ):
            with zip_file.open(member) as stream:
                _copy(stream, target, maximum, deadline)
    archive.unlink()
    if digest(executable) != helper_hash or digest(initrd) != INITRD:
        raise Refused("native helper or initrd checksum differs")
    executable.chmod(0o700)
    (agent / "VERSION").write_text(
        "rootfs: ghcr.io/hyperlight-dev/hyperlight-unikraft/agent:initrd-v0.17.0\n",
        encoding="utf-8",
    )
    env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR") if k in os.environ}
    with tempfile.TemporaryDirectory(dir=stage) as scratch:
        env.update(
            dict.fromkeys(
                ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TMP", "TEMP", "TMPDIR"), scratch
            )
        )
        env["MXC_HYPERLIGHT_HOME"] = str(stage)
        subprocess.run(
            [str(executable), "prepare-startup"],
            cwd=scratch,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=180,
            check=True,
        )
    initrd.unlink()
    (stage / "startup.sha256").write_text(startup_identity(agent / "snapshot"), encoding="ascii")


def _require_local_volume(path: Path) -> None:
    if sys.platform == "win32":
        drive = path.absolute().anchor
        if drive.startswith("\\\\"):
            raise Refused("managed MXC setup requires a local volume")
        drive_type = ctypes.WinDLL("kernel32").GetDriveTypeW
        drive_type.argtypes = (ctypes.c_wchar_p,)
        drive_type.restype = ctypes.c_uint
        if drive_type(drive) not in (2, 3, 6):  # removable, fixed or RAM disk
            raise Refused("managed MXC setup requires a local volume")


def _ordinary_path(path: Path) -> None:
    if ".." in path.parts:
        raise Refused("managed MXC paths must not be redirected")
    for part in (*reversed(path.parents), path):
        try:
            metadata = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(metadata.st_mode) or (
            getattr(metadata, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise Refused("managed MXC paths must not be redirected")
        if sys.platform == "linux":
            if metadata.st_uid not in (0, os.geteuid()):
                raise Refused("managed MXC paths require trusted owners")
            if metadata.st_mode & 0o022 and not (
                metadata.st_uid == 0 and metadata.st_mode & stat.S_ISVTX
            ):
                raise Refused("managed MXC path can be replaced by another user")


def _config(
    root: Path, platform_id: str, persistent: bool, limits: Limits, scratch: ScratchLimits
) -> MxcSandboxConfig:
    private_root.prepare(root)
    executable = root / ("helper.exe" if sys.platform == "win32" else "helper")
    startup = root / "agent" / "snapshot"
    _ordinary_path(startup)
    receipt = root / "startup.sha256"
    private_root.check_file(executable)
    private_root.check_file(receipt)
    if receipt.stat().st_size != 64:
        raise Refused("invalid MXC startup identity")
    return MxcSandboxConfig(
        executable,
        startup,
        root / "journal",
        PROFILE,
        PINS[platform_id][1],
        receipt.read_text(encoding="ascii"),
        limits,
        scratch,
        persistent=persistent,
    )


def prepare_local(
    root: Path | None, bundle: Path | None, persistent: bool, limits: Limits, scratch: ScratchLimits
) -> MxcSandboxConfig:
    """Atomically install pristine assets and a journal; existing installations are reopen-only."""
    if type(persistent) is not bool:
        raise ValueError("persistent must be a boolean")
    platform_id = _platform()
    base = (root if root is not None else Path.home() / ".maf-sandbox-mxc").absolute()
    _require_local_volume(base)
    _ordinary_path(base)
    private_root.prepare(base)
    installed = base / ("persistent" if persistent else "fresh")
    lock_path = base / "setup.lock"
    private_root.check_file(lock_path)
    with lock_path.open("a+b") as lock:
        if lock.seek(0, 2) == 0:
            lock.write(b"0")
            lock.flush()
        _lock(lock, True)
        _ordinary_path(installed)
        if not installed.exists():
            with tempfile.TemporaryDirectory(dir=base, prefix=".setup-") as work:
                stage = Path(work) / "installation"
                stage.mkdir(mode=0o700)
                _bootstrap(stage, platform_id, bundle)
                config = _config(stage, platform_id, persistent, limits, scratch)
                catalog = Catalog(config, initialize=True)
                catalog.close()
                stage.rename(installed)
                return replace(
                    config,
                    root=installed / "journal",
                    helper=installed / config.helper.name,
                    startup=installed / "agent/snapshot",
                )
        config = _config(installed, platform_id, persistent, limits, scratch)
        _ordinary_path(config.root)
        if not (config.root / "shared.sqlite").is_file():
            raise Refused("managed MXC journal is missing")
        config.verify()
        return config
