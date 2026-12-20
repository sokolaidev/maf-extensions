"""Prepare the qualified local MXC file profile and its private journal."""

from __future__ import annotations

import asyncio
import ctypes
import os
import platform
import subprocess
import sys
import time
import zipfile
from dataclasses import replace
from pathlib import Path
from typing import IO
from urllib.parse import urlsplit

import httpx

from . import private_root
from ._config import MxcSandboxConfig, startup_identity
from ._state import Catalog
from .host_call import digest
from .host_store import Refused, _lock  # pyright: ignore[reportPrivateUsage]
from .shared_store import Limits, ScratchLimits
from .workspaces import MxcWorkspaces, temporary_workspace

PROFILE = "mxc-1.0.1-directory-closed-v1"
RELEASE = "https://github.com/sokolaidev/maf-extensions/releases/download/mxc-runtime-files-v2"
# Immutable archive and executable identities, in that order.
PINS = {
    "linux-x86_64": (
        "08729900827b9d95337456cd6f7502c5685d743049dcea1a91eea88c0a6f1258",
        "efe0351faf2c75b9fe1127f501cfcddb71adb11629ea7aee1762eefda651b149",
    ),
    "windows-x86_64": (
        "a59e1c8148f4781a15748d5046f5825e688c31d624c1fefc4ce9f7231c30700d",
        "9cf1243e48d6a4dbba60309185dc8f706a240486c3f59c88906375e87bb090fb",
    ),
}
V1_PINS = {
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
MAX_HELPER = 256 * 1024**2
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


async def _download(url: str, dest: Path, deadline: float) -> None:
    remaining = MAX_ARCHIVE
    try:
        # The outer timeout also interrupts a pending header or body read between chunks.
        async with (
            asyncio.timeout(deadline - time.monotonic()),
            httpx.AsyncClient(
                trust_env=False, timeout=30, headers={"Accept-Encoding": "identity"}
            ) as client,
        ):
            for _ in range(11):  # Initial GET plus at most ten redirects.
                target = urlsplit(url)
                if target.scheme != "https" or target.netloc not in {
                    "github.com",
                    "release-assets.githubusercontent.com",
                    "objects.githubusercontent.com",
                }:
                    raise Refused("unexpected MXC runtime redirect")
                async with client.stream("GET", url) as response:
                    if response.next_request is not None:
                        url = str(response.next_request.url)
                        client.cookies.clear()
                        continue
                    response.raise_for_status()
                    with dest.open("xb") as out:
                        async for chunk in response.aiter_raw():
                            remaining -= len(chunk)
                            if remaining < 0 or time.monotonic() >= deadline:
                                raise Refused("MXC asset exceeds setup limits")
                            out.write(chunk)
                    return
            raise Refused("too many MXC runtime redirects")
    except TimeoutError:
        raise Refused("MXC runtime download exceeded the setup deadline") from None
    except (httpx.HTTPError, httpx.InvalidURL):
        raise Refused("MXC runtime download failed; supply the pinned offline bundle") from None


def _copy(source: IO[bytes], dest: Path, limit: int, deadline: float) -> None:
    remaining = limit
    with dest.open("xb") as out:
        while chunk := source.read(min(remaining + 1, 1024 * 1024)):
            remaining -= len(chunk)
            if remaining < 0 or time.monotonic() > deadline:
                raise Refused("MXC asset exceeds setup limits")
            out.write(chunk)


def _bootstrap(
    stage: Path, platform_id: str, bundle: Path | None, workspaces: MxcWorkspaces
) -> None:
    archive = stage / "download.zip"
    deadline = time.monotonic() + 600
    if bundle is None:
        asyncio.run(_download(f"{RELEASE}/mxc-{platform_id}.zip", archive, deadline))
    else:
        private_root.require_local_volume(bundle)
        if sys.platform == "win32":
            private_root.ordinary_path(bundle.absolute())
        if not bundle.is_file() or bundle.is_symlink() or bundle.is_junction():
            raise Refused("expected an offline MXC bundle file")
        with bundle.open("rb") as source:
            _copy(source, archive, MAX_ARCHIVE, deadline)
    archive_hash = digest(archive)
    bundle_hash, helper_hash = PINS[platform_id]
    if bundle is not None and archive_hash == V1_PINS[platform_id][0]:
        bundle_hash, helper_hash = V1_PINS[platform_id]
    if archive_hash != bundle_hash:
        raise Refused("MXC runtime bundle checksum differs")
    agent = stage / "agent"
    agent.mkdir(mode=0o700)
    executable = stage / ("helper.exe" if sys.platform == "win32" else "helper")
    initrd = agent / "initrd.cpio"
    with zipfile.ZipFile(archive) as zip_file:
        if sorted(zip_file.namelist()) != ["helper", "initrd.cpio"]:
            raise Refused("unexpected runtime bundle inventory")
        for member, target, maximum in (
            ("helper", executable, MAX_HELPER),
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
    with temporary_workspace(workspaces, stage, "bootstrap") as scratch:
        env.update(
            dict.fromkeys(
                ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TMP", "TEMP", "TMPDIR"),
                str(scratch),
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


def _config(
    root: Path,
    platform_id: str,
    persistent: bool,
    limits: Limits,
    scratch: ScratchLimits,
    workspaces: MxcWorkspaces,
) -> MxcSandboxConfig:
    private_root.prepare(root)
    executable = root / ("helper.exe" if sys.platform == "win32" else "helper")
    startup = root / "agent" / "snapshot"
    private_root.ordinary_path(startup)
    receipt = root / "startup.sha256"
    private_root.check_file(executable)
    private_root.check_file(receipt)
    if not executable.is_file() or executable.stat().st_size > MAX_HELPER:
        raise Refused("invalid MXC helper")
    # SQLite binds the journal to exactly one of the platform's pinned helpers.
    helper_hash = digest(executable)
    if helper_hash not in (PINS[platform_id][1], V1_PINS[platform_id][1]):
        raise Refused("helper identity differs from configuration")
    if receipt.stat().st_size != 64:
        raise Refused("invalid MXC startup identity")
    return MxcSandboxConfig(
        executable,
        startup,
        root / "journal",
        PROFILE,
        helper_hash,
        receipt.read_text(encoding="ascii"),
        limits,
        scratch,
        persistent=persistent,
        workspaces=workspaces,
    )


def prepare_local(
    root: Path,
    workspaces: MxcWorkspaces,
    bundle: Path | None,
    persistent: bool,
    limits: Limits,
    scratch: ScratchLimits,
) -> MxcSandboxConfig:
    """Atomically install pristine assets and a journal; existing installations are reopen-only."""
    if type(persistent) is not bool:
        raise ValueError("persistent must be a boolean")
    platform_id = _platform()
    if not root.is_absolute():
        raise Refused("host installation root must be absolute")
    base = root
    private_root.require_local_volume(base)
    private_root.ordinary_path(base)
    private_root.prepare(base)
    installed = base / ("persistent" if persistent else "fresh")
    lock_path = base / "setup.lock"
    private_root.check_file(lock_path)
    with lock_path.open("a+b") as lock:
        if lock.seek(0, 2) == 0:
            lock.write(b"0")
            lock.flush()
        _lock(lock, True)
        private_root.ordinary_path(installed)
        if not installed.exists():
            with temporary_workspace(workspaces, base, "installation") as work:
                if work == installed or work.is_relative_to(installed):
                    raise Refused("workspace overlaps the installation destination")
                stage = work / "installation"
                stage.mkdir(mode=0o700)
                _bootstrap(stage, platform_id, bundle, workspaces)
                config = _config(stage, platform_id, persistent, limits, scratch, workspaces)
                catalog = Catalog(config, initialize=True)
                catalog.close()
                stage.rename(installed)
                return replace(
                    config,
                    root=installed / "journal",
                    helper=installed / config.helper.name,
                    startup=installed / "agent/snapshot",
                )
        config = _config(installed, platform_id, persistent, limits, scratch, workspaces)
        private_root.ordinary_path(config.root)
        if not (config.root / "shared.sqlite").is_file():
            raise Refused("managed MXC journal is missing")
        config.verify()
        return config
