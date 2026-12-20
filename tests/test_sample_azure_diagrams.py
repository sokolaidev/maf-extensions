"""Exercise the diagram sample's real tool and storage with controlled guest responses."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import os
from contextlib import AsyncExitStack
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

import maf_sandbox_acas
import pytest
from maf_sandbox import (
    DEFAULT_CAPABILITIES,
    Capability,
    DisposalFailure,
    Egress,
    ExecResult,
    Isolation,
    IsolationScope,
    OsFamily,
)
from maf_sandbox.testing import (
    FAKE_BACKEND_DECLARATIONS,
    InProcessSandbox,
    InProcessSandboxBackend,
)
from maf_sandbox_diagram import azure_diagram_sandbox_spec
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "samples/experimental/azure_diagrams/agent.py"
IMAGE = "registry.example.invalid/diagram:revision"


@pytest.fixture
def sample():
    spec = importlib.util.spec_from_file_location("azure_diagram_sample", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def acas(sample, monkeypatch):
    for key in sample.ACAS_SETTINGS:
        monkeypatch.setenv(key, "test")
    monkeypatch.setenv("ACAS_SANDBOX_ENDPOINT", "https://management.example.invalid")
    monkeypatch.setenv("ACAS_SANDBOX_REGISTRY", "registry.example.invalid")
    return sample.parse_args(["--backend", "acas", "--image", IMAGE])


def test_acas_policy_and_client_cleanup(sample, acas, monkeypatch):
    closed = AsyncMock()
    monkeypatch.setattr(maf_sandbox_acas.AcasSandboxBackend, "aclose", closed)

    async def check():
        async with AsyncExitStack() as cleanup:
            backend = await sample.make_backend(acas, cleanup)
            assert backend.isolation == Isolation.MICROVM
            assert backend._config.registry == "registry.example.invalid"
            policy = backend._egress_policy(azure_diagram_sandbox_spec(acas.image))
            assert policy.default_action == "Deny" and not policy.host_rules and policy.rules == []
            closed.assert_not_awaited()
        closed.assert_awaited_once()

    asyncio.run(check())


def test_acas_requires_imported_image_and_configuration(sample, acas, monkeypatch):
    for image in ("python-3.13", "registry.example.invalid:5000/diagram"):
        with pytest.raises(SystemExit):
            sample.parse_args(["--backend", "acas", "--image", image])
    monkeypatch.delenv("ACAS_SANDBOX_GROUP")
    with pytest.raises(ValueError, match="ACAS_SANDBOX_GROUP"):
        asyncio.run(sample.run(acas))


class GraphGuest(InProcessSandbox):
    async def exec(self, command, *, working_directory, timeout):
        await super().exec(command, working_directory=working_directory, timeout=timeout)
        if command[3] == "render":
            directory = self._working_directory(working_directory)
            assert f"{directory}/graph.json" in self.contents
            png = ROOT / "docs/sandbox/assets/azure-diagrams/web.png"
            self.contents[f"{directory}/azure-diagram.png"] = png.read_bytes()
        return ExecResult(exit_code=0)


@pytest.mark.parametrize("failure", [None, "call", "scope"])
def test_acas_call_and_cleanup(sample, acas, tmp_path, monkeypatch, capsys, failure):
    error = DisposalFailure("refused", "test")
    backend = InProcessSandboxBackend(
        GraphGuest(),
        isolation=Isolation.MICROVM,
        declarations=replace(
            FAKE_BACKEND_DECLARATIONS,
            capabilities=DEFAULT_CAPABILITIES | {Capability.FILES_OUT},
            isolation_scopes=frozenset(IsolationScope),
            os_families=frozenset({OsFamily.POSIX}),
        ),
        dispose_failure=error if failure == "call" else None,
        purge_failure=error if failure == "scope" else None,
    )
    closed = AsyncMock()
    monkeypatch.setattr(backend, "aclose", closed, raising=False)
    monkeypatch.setattr(maf_sandbox_acas, "AcasSandboxBackend", lambda config: backend)
    acas.output = tmp_path
    if failure:
        with pytest.raises(RuntimeError, match="disposal|cleanup"):
            asyncio.run(sample.run(acas))
        assert not capsys.readouterr().out
    else:
        asyncio.run(sample.run(acas))
        report = json.loads(capsys.readouterr().out)
        assert report["call"] == backend.keys[0].call_id
        assert report["backend"] == "acas" and report["disposal"] == "gone"
        assert report["readAfterDisposal"] and backend.disposed == backend.keys
        assert report["sha256"] == hashlib.sha256(Path(report["artifact"]).read_bytes()).hexdigest()
    [spec] = backend.specs
    assert spec.image == IMAGE and spec.isolation_scope == IsolationScope.CALL
    assert spec.egress == Egress.CLOSED and not spec.egress_allow
    assert backend.purged == [(backend.keys[0].scope, "sample")]
    closed.assert_awaited_once()


@pytest.mark.parametrize("backend", ["docker", "acas"])
def test_live_diagram_sample(sample, tmp_path, capsys, backend, monkeypatch):
    prefix = f"MAF_{backend.upper()}_DIAGRAM"
    if os.getenv(f"{prefix}_LIVE") != "1":
        pytest.skip(f"Set {prefix}_LIVE=1 to opt in to a real {backend} call")
    from maf_sandbox_docker import DockerSandboxBackend

    backend_type = (
        maf_sandbox_acas.AcasSandboxBackend if backend == "acas" else DockerSandboxBackend
    )
    acquired = backend_type.acquire
    identities = []

    async def check_identity(instance, *args, **kwargs):
        sandbox = await acquired(instance, *args, **kwargs)
        identity = await sandbox.exec("id -u && id -g", working_directory="/", timeout=15)
        identities.append((identity.exit_code, identity.stdout.splitlines()))
        return sandbox

    monkeypatch.setattr(backend_type, "acquire", check_identity)
    key = f"{prefix}_IMAGE"
    args = sample.parse_args(
        ["--backend", backend, "--image", os.environ[key], "--output", str(tmp_path)]
    )
    asyncio.run(sample.run(args))
    report = json.loads(capsys.readouterr().out)
    assert identities == [(0, ["10001", "10001"])]
    assert report["backend"] == backend and report["disposal"] == "gone"
    assert report["call"] and report["readAfterDisposal"]
    [artifact] = tmp_path.glob("*/azure-diagram.png")
    assert Path(report["artifact"]) == artifact
    assert hashlib.sha256(artifact.read_bytes()).hexdigest() == report["sha256"]
    with Image.open(artifact) as png:
        png.load()
        assert png.format == "PNG" and png.size == (report["width"], report["height"])
        assert png.convert("RGB").getcolors(maxcolors=1) is None
