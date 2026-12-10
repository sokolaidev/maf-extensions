"""Managed runtime installation, journal recovery and router boundary checks."""

from __future__ import annotations

import asyncio
import hashlib

import pytest
from maf_sandbox import Egress, SandboxRouter, SandboxSpec

from maf_sandbox_mxc import MxcSandboxBackend, _setup
from maf_sandbox_mxc._config import startup_identity
from maf_sandbox_mxc.host_store import Refused


@pytest.fixture
def prepared_assets(monkeypatch):
    platform_id = "windows-x86_64" if _setup.sys.platform == "win32" else "linux-x86_64"
    monkeypatch.setattr(_setup, "_platform", lambda: platform_id)
    monkeypatch.setitem(_setup.PINS, platform_id, ("0" * 64, hashlib.sha256(b"fixture").hexdigest()))
    builds = []

    def bootstrap(stage, platform_id, bundle):
        builds.append(stage)
        (stage / ("helper.exe" if _setup.sys.platform == "win32" else "helper")).write_bytes(b"fixture")
        snapshot = stage / "agent/snapshot"
        snapshot.mkdir(parents=True)
        (snapshot / "index.json").write_bytes(b"{}")
        (stage / "startup.sha256").write_text(startup_identity(snapshot), encoding="ascii")

    monkeypatch.setattr(_setup, "_bootstrap", bootstrap)
    return builds


def test_setup_reopens_and_preserves_router_contract(tmp_path, prepared_assets):
    async def verify():
        root = tmp_path / "host"
        first = await MxcSandboxBackend.prepare(root=root, persistent=True)
        try:
            SandboxRouter([first])
            assert first.config.persistent
            assert first.declarations.egress_modes == frozenset({Egress.CLOSED})
            with pytest.raises(ValueError, match="CLOSED"):
                first.validate(SandboxSpec(kind="test", work_dir=None, requires=frozenset(), egress=Egress.ALLOWLIST, egress_allow=("example.org",)))
            with pytest.raises(Refused):
                await MxcSandboxBackend.prepare(root=root, persistent=True)
        finally:
            await first.aclose()
        again = await MxcSandboxBackend.prepare(root=root, persistent=True)
        await again.aclose()
        assert len(prepared_assets) == 1
        db = again.config.root / "shared.sqlite"
        db.unlink()
        with pytest.raises(Refused, match="journal is missing"):
            await MxcSandboxBackend.prepare(root=root, persistent=True)
        assert not db.exists()

    asyncio.run(verify())


@pytest.mark.parametrize("file", ["helper", "snapshot"])
def test_cache_tampering_refused(tmp_path, prepared_assets, file):
    async def verify():
        backend = await MxcSandboxBackend.prepare(root=tmp_path)
        await backend.aclose()
        config = backend.config
        target = config.helper if file == "helper" else config.startup / "index.json"
        target.write_bytes(b"changed")
        with pytest.raises(Refused, match="identity differs"):
            await MxcSandboxBackend.prepare(root=tmp_path)
        assert len(prepared_assets) == 1

    asyncio.run(verify())


def test_untrusted_bundle_never_starts_helper_or_creates_journal(tmp_path, monkeypatch):
    monkeypatch.setattr(_setup, "_platform", lambda: "linux-x86_64")
    bundle = tmp_path / "substituted.zip"
    bundle.write_bytes(b"not the runtime")
    root = tmp_path / "root"
    with pytest.raises(Refused, match="checksum differs"):
        asyncio.run(MxcSandboxBackend.prepare(root=root, bundle=bundle))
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
        asyncio.run(MxcSandboxBackend.prepare(root=tmp_path))
    assert not list(destination.iterdir())
