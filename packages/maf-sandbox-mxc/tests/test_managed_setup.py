"""Managed runtime installation, journal recovery and router boundary checks."""

from __future__ import annotations

import asyncio
import hashlib
import io
import subprocess
import sys
import threading
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
from maf_sandbox import Egress, SandboxRouter, SandboxSpec

from maf_sandbox_mxc import LocalMxcWorkspaces, MxcSandboxBackend, _setup, private_root
from maf_sandbox_mxc._config import startup_identity
from maf_sandbox_mxc.host_store import Refused


@pytest.fixture
def prepared_assets(monkeypatch):
    platform_id = "windows-x86_64" if sys.platform == "win32" else "linux-x86_64"
    monkeypatch.setattr(_setup, "_platform", lambda: platform_id)
    monkeypatch.setitem(
        _setup.PINS, platform_id, ("0" * 64, hashlib.sha256(b"fixture").hexdigest())
    )
    builds = []

    def bootstrap(stage, platform_id, bundle, workspaces):
        builds.append(stage)
        (stage / ("helper.exe" if sys.platform == "win32" else "helper")).write_bytes(b"fixture")
        snapshot = stage / "agent/snapshot"
        snapshot.mkdir(parents=True)
        (snapshot / "index.json").write_bytes(b"{}")
        (stage / "startup.sha256").write_text(startup_identity(snapshot), encoding="ascii")

    monkeypatch.setattr(_setup, "_bootstrap", bootstrap)
    return builds


def test_setup_reopens_and_preserves_router_contract(tmp_path, prepared_assets):
    async def verify():
        root = tmp_path / "host"
        first = await MxcSandboxBackend.prepare(
            workspaces=LocalMxcWorkspaces(), root=root, persistent=True
        )
        try:
            SandboxRouter([first])
            assert first.config.persistent
            assert first.declarations.egress_modes == frozenset({Egress.CLOSED})
            with pytest.raises(ValueError, match="CLOSED"):
                first.validate(
                    SandboxSpec(
                        kind="test",
                        work_dir=None,
                        requires=frozenset(),
                        egress=Egress.ALLOWLIST,
                        egress_allow=("example.org",),
                    )
                )
            with pytest.raises(Refused):
                await MxcSandboxBackend.prepare(
                    workspaces=LocalMxcWorkspaces(), root=root, persistent=True
                )
        finally:
            await first.aclose()
        again = await MxcSandboxBackend.prepare(
            workspaces=LocalMxcWorkspaces(), root=root, persistent=True
        )
        await again.aclose()
        assert len(prepared_assets) == 1
        db = again.config.root / "shared.sqlite"
        db.unlink()
        with pytest.raises(Refused, match="journal is missing"):
            await MxcSandboxBackend.prepare(
                workspaces=LocalMxcWorkspaces(), root=root, persistent=True
            )
        assert not db.exists()

    asyncio.run(verify())


@pytest.mark.parametrize("file", ["helper", "snapshot"])
def test_cache_tampering_refused(tmp_path, prepared_assets, file):
    async def verify():
        backend = await MxcSandboxBackend.prepare(workspaces=LocalMxcWorkspaces(), root=tmp_path)
        await backend.aclose()
        config = backend.config
        target = config.helper if file == "helper" else config.startup / "index.json"
        target.write_bytes(b"changed")
        with pytest.raises(Refused, match="identity differs"):
            await MxcSandboxBackend.prepare(workspaces=LocalMxcWorkspaces(), root=tmp_path)
        assert len(prepared_assets) == 1

    asyncio.run(verify())


def test_upgrade_preserves_the_journal_helper_binding(tmp_path, prepared_assets, monkeypatch):
    async def verify():
        workspaces = LocalMxcWorkspaces()
        backend = await MxcSandboxBackend.prepare(root=tmp_path, workspaces=workspaces)
        await backend.aclose()
        platform_id = _setup._platform()
        monkeypatch.setitem(_setup.V1_PINS, platform_id, _setup.PINS[platform_id])
        updated = b"new platform helper"
        monkeypatch.setitem(
            _setup.PINS, platform_id, ("1" * 64, hashlib.sha256(updated).hexdigest())
        )
        reopened = await MxcSandboxBackend.prepare(root=tmp_path, workspaces=workspaces)
        await reopened.aclose()
        assert reopened.config.identity() == backend.config.identity()
        backend.config.helper.write_bytes(updated)
        with pytest.raises(Refused, match="session profile"):
            await MxcSandboxBackend.prepare(root=tmp_path, workspaces=workspaces)
        assert len(prepared_assets) == 1

    asyncio.run(verify())


@pytest.mark.parametrize("source", ["offline", "online", "mismatched"])
def test_v1_archive_requires_offline_input_and_its_own_helper(tmp_path, monkeypatch, source):
    platform_id = "windows-x86_64" if sys.platform == "win32" else "linux-x86_64"
    monkeypatch.setattr(_setup, "_platform", lambda: platform_id)
    bundle = tmp_path / "v1.zip"
    with zipfile.ZipFile(bundle, "x") as archive:
        archive.writestr("helper", b"legacy")
        archive.writestr("initrd.cpio", b"rootfs")
    helper = hashlib.sha256(b"legacy").hexdigest()
    monkeypatch.setitem(
        _setup.V1_PINS,
        platform_id,
        (
            hashlib.sha256(bundle.read_bytes()).hexdigest(),
            "0" * 64 if source == "mismatched" else helper,
        ),
    )
    if source == "mismatched":
        monkeypatch.setitem(_setup.PINS, platform_id, ("1" * 64, helper))
    monkeypatch.setattr(_setup, "INITRD", hashlib.sha256(b"rootfs").hexdigest())

    async def download(url, dest, deadline):
        dest.write_bytes(bundle.read_bytes())

    def initialize(args, *, env, **kwargs):
        assert source == "offline"
        snapshot = Path(env["MXC_HYPERLIGHT_HOME"]) / "agent/snapshot"
        snapshot.mkdir()
        (snapshot / "index").write_bytes(b"baseline")

    monkeypatch.setattr(_setup, "_download", download)
    monkeypatch.setattr(subprocess, "run", initialize)
    root = tmp_path / "state"

    async def verify():
        backend = await MxcSandboxBackend.prepare(
            root=root,
            workspaces=LocalMxcWorkspaces(),
            bundle=None if source == "online" else bundle,
        )
        await backend.aclose()
        assert backend.config.helper_sha256 == helper

    if source == "offline":
        asyncio.run(verify())
    else:
        with pytest.raises(Refused, match="checksum differs"):
            asyncio.run(verify())
        assert not (root / "fresh").exists()


def test_untrusted_bundle_never_starts_helper_or_creates_journal(tmp_path, monkeypatch):
    monkeypatch.setattr(_setup, "_platform", lambda: "linux-x86_64")
    bundle = tmp_path / "substituted.zip"
    bundle.write_bytes(b"not the runtime")
    root = tmp_path / "root"
    with pytest.raises(Refused, match="checksum differs"):
        asyncio.run(
            MxcSandboxBackend.prepare(workspaces=LocalMxcWorkspaces(), root=root, bundle=bundle)
        )
    assert sorted(p.name for p in root.iterdir()) == ["setup.lock"]


def test_setup_refuses_redirected_installation(tmp_path, prepared_assets):
    destination = tmp_path / "elsewhere"
    destination.mkdir()
    target = tmp_path / "fresh"
    try:
        target.symlink_to(destination, target_is_directory=True)
    except OSError:
        pytest.skip("directory links unavailable")
    with pytest.raises(Refused, match="redirected"):
        asyncio.run(MxcSandboxBackend.prepare(workspaces=LocalMxcWorkspaces(), root=tmp_path))
    assert not list(destination.iterdir())


def mock_download_client(monkeypatch, handler):
    client_type = httpx.AsyncClient

    def anonymous_client(**options):
        assert options["trust_env"] is False
        return client_type(**options, transport=httpx.MockTransport(handler))

    monkeypatch.setattr(httpx, "AsyncClient", anonymous_client)


@pytest.mark.parametrize(
    "target",
    [
        "http://release-assets.githubusercontent.com/asset",
        "https://github.com.evil.example/asset",
        "https://user@github.com/asset",
        "https://127.0.0.1/asset",
        "file:///etc/hosts",
    ],
)
def test_download_rejects_unexpected_redirect(tmp_path, monkeypatch, target):
    requested = []

    def redirect(request):
        requested.append(str(request.url))
        return httpx.Response(302, headers={"Location": target})

    mock_download_client(monkeypatch, redirect)
    with pytest.raises(Refused, match="unexpected MXC runtime redirect"):
        asyncio.run(_setup._download(_setup.RELEASE, tmp_path / "asset", time.monotonic() + 10))
    assert requested == [_setup.RELEASE]


@pytest.mark.parametrize("stall", ["headers", "body"])
def test_download_deadline_interrupts_pending_io(tmp_path, monkeypatch, stall):
    entered = []

    class PartialBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"partial"
            entered.append("body")
            await asyncio.Event().wait()

    async def serve(request):
        if stall == "headers":
            entered.append("headers")
            await asyncio.Event().wait()
        return httpx.Response(200, stream=PartialBody())

    mock_download_client(monkeypatch, serve)

    async def verify():
        dest = tmp_path / "asset"
        with pytest.raises(Refused, match="deadline"):
            download = _setup._download(_setup.RELEASE, dest, time.monotonic() + 0.3)
            await asyncio.wait_for(download, 5)
        assert entered == [stall]
        if stall == "body":
            assert dest.read_bytes() == b"partial"

    asyncio.run(verify())


def test_archive_inventory_prevents_path_escape(tmp_path, monkeypatch):
    platform_id = "linux-x86_64"
    monkeypatch.setattr(_setup, "_platform", lambda: platform_id)
    bundle = tmp_path / "hostile.zip"
    with zipfile.ZipFile(bundle, "x") as archive:
        archive.writestr("../../escaped", b"untrusted")
    monkeypatch.setitem(
        _setup.PINS, platform_id, (hashlib.sha256(bundle.read_bytes()).hexdigest(), "0" * 64)
    )
    root = tmp_path / "root"
    with pytest.raises(Refused, match="inventory"):
        asyncio.run(
            MxcSandboxBackend.prepare(workspaces=LocalMxcWorkspaces(), root=root, bundle=bundle)
        )
    assert not (tmp_path / "escaped").exists()
    assert sorted(p.name for p in root.iterdir()) == ["setup.lock"]


def test_overlapping_first_use_has_one_installer(tmp_path, prepared_assets, monkeypatch):
    bootstrap = _setup._bootstrap
    entered, finish = threading.Event(), threading.Event()

    def pause(*args):
        entered.set()
        assert finish.wait(15)
        bootstrap(*args)

    monkeypatch.setattr(_setup, "_bootstrap", pause)

    async def verify():
        first = asyncio.create_task(
            MxcSandboxBackend.prepare(workspaces=LocalMxcWorkspaces(), root=tmp_path)
        )
        try:
            assert await asyncio.to_thread(entered.wait, 10)
            with pytest.raises((Refused, OSError)):
                await MxcSandboxBackend.prepare(workspaces=LocalMxcWorkspaces(), root=tmp_path)
        finally:
            finish.set()
            backend = await first
            await backend.aclose()
        assert len(prepared_assets) == 1

    asyncio.run(verify())


def test_first_download_and_native_bootstrap_do_not_forward_host_credentials(tmp_path, monkeypatch):
    platform_id = "windows-x86_64" if sys.platform == "win32" else "linux-x86_64"
    monkeypatch.setattr(_setup, "_platform", lambda: platform_id)
    monkeypatch.setenv("GITHUB_TOKEN", "test-only-canary")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:8080")
    content = io.BytesIO()
    with zipfile.ZipFile(content, "w") as archive:
        archive.writestr("helper", b"fixture executable")
        archive.writestr("initrd.cpio", b"pristine rootfs")

    def pin(value):
        return hashlib.sha256(value).hexdigest()

    monkeypatch.setitem(
        _setup.PINS, platform_id, (pin(content.getvalue()), pin(b"fixture executable"))
    )
    monkeypatch.setattr(_setup, "INITRD", pin(b"pristine rootfs"))
    fetched, seeded, leases = [], [], []
    host_root = tmp_path / "host-leases"

    class HostWorkspaces(LocalMxcWorkspaces):
        @contextmanager
        def temporary(self, near, purpose):
            with super().temporary(near, purpose) as work:
                leases.append((purpose, work))
                yield work

    storage = HostWorkspaces(host_root)

    redirect = f"{_setup.RELEASE}/redirect"
    asset = "https://release-assets.githubusercontent.com/pinned.zip"

    def serve(request):
        fetched.append(str(request.url))
        assert not {"authorization", "cookie", "proxy-authorization"}.intersection(request.headers)
        assert request.headers["accept-encoding"] == "identity"
        if len(fetched) == 1:
            return httpx.Response(
                302, headers={"Location": redirect, "Set-Cookie": "session=canary"}
            )
        if len(fetched) == 2:
            return httpx.Response(302, headers={"Location": asset})
        return httpx.Response(200, stream=httpx.ByteStream(content.getvalue()))

    def initialize(args, *, cwd, env, stdin, stdout, stderr, timeout, check):
        stage = Path(env["MXC_HYPERLIGHT_HOME"])
        assert Path(args[0]).parent == stage
        assert args[1:] == ["prepare-startup"]
        assert set(env) <= {
            "SystemRoot",
            "WINDIR",
            "HOME",
            "USERPROFILE",
            "APPDATA",
            "LOCALAPPDATA",
            "TMP",
            "TEMP",
            "TMPDIR",
            "MXC_HYPERLIGHT_HOME",
        }
        assert Path(cwd).parent == host_root and Path(env["HOME"]) == Path(cwd)
        assert stage.parent.parent == host_root
        assert stdin == stdout == stderr == subprocess.DEVNULL
        assert timeout > 0 and check
        snapshot = stage / "agent/snapshot"
        snapshot.mkdir()
        (snapshot / "index").write_bytes(b"baseline")
        seeded.append(stage)

    mock_download_client(monkeypatch, serve)
    monkeypatch.setattr(subprocess, "run", initialize)

    async def verify():
        first = await MxcSandboxBackend.prepare(workspaces=storage, root=tmp_path / "state")
        await first.aclose()
        again = await MxcSandboxBackend.prepare(workspaces=storage, root=tmp_path / "state")
        await again.aclose()
        assert not list(tmp_path.rglob("*.zip"))
        assert not list(tmp_path.rglob("*.cpio"))
        assert fetched == [f"{_setup.RELEASE}/mxc-{platform_id}.zip", redirect, asset]
        assert len(seeded) == 1
        assert [purpose for purpose, _ in leases] == ["installation", "bootstrap"]
        assert not list(host_root.iterdir())

    asyncio.run(verify())


@pytest.mark.skipif(sys.platform != "win32", reason="Windows network paths")
def test_windows_rejects_unc_before_filesystem_access():
    with pytest.raises(Refused, match="local volume"):
        private_root.require_local_volume(Path(r"\\mxc.invalid\share\bundle.zip"))


def test_cancelled_install_waits_for_failure_cleanup(tmp_path, prepared_assets, monkeypatch):
    entered, finish = threading.Event(), threading.Event()

    def interrupt(*args):
        entered.set()
        assert finish.wait(15)
        raise Refused("bootstrap interrupted")

    monkeypatch.setattr(_setup, "_bootstrap", interrupt)

    async def verify():
        task = asyncio.create_task(
            MxcSandboxBackend.prepare(workspaces=LocalMxcWorkspaces(), root=tmp_path)
        )
        try:
            assert await asyncio.to_thread(entered.wait, 10)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
        finally:
            finish.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert sorted(path.name for path in tmp_path.iterdir()) == ["setup.lock"]

    asyncio.run(verify())


@pytest.mark.parametrize("invalid", ["missing", "occupied", "relative"])
def test_backend_validates_provider_lease_before_writing(tmp_path, prepared_assets, invalid):
    work = tmp_path / "lease"
    if invalid == "occupied":
        work.mkdir(mode=0o700)
        (work / "keep").write_text("host data")

    class HostWorkspaces(LocalMxcWorkspaces):
        @contextmanager
        def temporary(self, near, purpose):
            yield Path("relative") if invalid == "relative" else work

    root = tmp_path / "state"
    with pytest.raises(Refused, match="workspace lease"):
        asyncio.run(MxcSandboxBackend.prepare(root=root, workspaces=HostWorkspaces()))
    assert not prepared_assets
    assert not (root / "fresh").exists()
    if invalid == "occupied":
        assert (work / "keep").read_text() == "host data"


def test_failed_install_returns_host_lease(tmp_path, monkeypatch):
    platform_id = "windows-x86_64" if sys.platform == "win32" else "linux-x86_64"
    monkeypatch.setattr(_setup, "_platform", lambda: platform_id)
    host_root = tmp_path / "leases"
    bundle = tmp_path / "invalid.zip"
    bundle.write_bytes(b"bad")
    with pytest.raises(Refused, match="checksum"):
        asyncio.run(
            MxcSandboxBackend.prepare(
                root=tmp_path / "state", workspaces=LocalMxcWorkspaces(host_root), bundle=bundle
            )
        )
    assert not list(host_root.iterdir())
