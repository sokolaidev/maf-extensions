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
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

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
    return _load(SCRIPT)


def _load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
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
        assert set(report["packages"]) == {"maf-sandbox", "maf-sandbox-acas", "maf-sandbox-diagram"}
        assert report["call"] == backend.keys[0].call_id
        assert report["backend"] == "acas" and report["disposal"] == "gone"
        assert report["readAfterDisposal"] and backend.disposed == backend.keys
        assert report["sha256"] == hashlib.sha256(Path(report["artifact"]).read_bytes()).hexdigest()
    [spec] = backend.specs
    assert spec.image == IMAGE and spec.isolation_scope == IsolationScope.CALL
    assert spec.egress == Egress.CLOSED and not spec.egress_allow
    assert backend.purged == [(backend.keys[0].scope, "sample")]
    closed.assert_awaited_once()


@pytest.mark.parametrize("fixture", ["web", "nested", "fanout"])
@pytest.mark.parametrize("backend", ["docker", "acas"])
def test_live_diagram_sample(sample, tmp_path, capsys, backend, fixture, monkeypatch):
    prefix = f"MAF_{backend.upper()}_DIAGRAM"
    if os.getenv(f"{prefix}_LIVE") != "1":
        pytest.skip(f"Set {prefix}_LIVE=1 to opt in to a real {backend} call")
    from maf_sandbox_docker import DockerSandboxBackend

    backend_type = (
        maf_sandbox_acas.AcasSandboxBackend if backend == "acas" else DockerSandboxBackend
    )
    acquired = backend_type.acquire
    identities = []
    observed = []
    args = sample.parse_args(
        [
            "--backend",
            backend,
            "--image",
            os.environ[f"{prefix}_IMAGE"],
            "--output",
            str(tmp_path),
            "--fixture",
            fixture,
        ]
    )

    async def render(group=None):
        async def check_identity(instance, *args, **kwargs):
            sandbox = await acquired(instance, *args, **kwargs)
            observed.append(sandbox.instance_id)
            identity = await sandbox.exec("id -u && id -g", working_directory="/", timeout=15)
            identities.append((identity.exit_code, identity.stdout.splitlines()))
            if group is not None:
                from qualify_diagram_acas import check_closed_egress

                await check_closed_egress(sandbox, group)
            return sandbox

        monkeypatch.setattr(backend_type, "acquire", check_identity)
        await sample.run(args)

    async def run_azure():
        from azure.containerapps.sandbox.aio import SandboxGroupClient
        from azure.identity.aio import DefaultAzureCredential

        monkeypatch.syspath_prepend(str(ROOT / "scripts"))
        from acas_qualification import require_absent

        async with (
            DefaultAzureCredential() as credential,
            SandboxGroupClient(
                endpoint=os.environ["ACAS_SANDBOX_ENDPOINT"],
                subscription_id=os.environ["ACAS_SANDBOX_SUBSCRIPTION_ID"],
                resource_group=os.environ["ACAS_SANDBOX_RESOURCE_GROUP"],
                sandbox_group=os.environ["ACAS_SANDBOX_GROUP"],
                credential=credential,
            ) as group,
        ):
            try:
                await render(group)
            finally:
                if observed:
                    await require_absent(group, observed)

    asyncio.run(run_azure() if backend == "acas" else render())
    report = json.loads(capsys.readouterr().out)
    assert identities == [(0, ["10001", "10001"])]
    assert report["backend"] == backend and report["disposal"] == "gone"
    assert report["fixture"] == fixture and report["call"] and report["readAfterDisposal"]
    [artifact] = tmp_path.glob("*/azure-diagram.png")
    assert Path(report["artifact"]) == artifact
    data = artifact.read_bytes()
    assert len(data) == report["bytes"] and hashlib.sha256(data).hexdigest() == report["sha256"]
    with Image.open(artifact) as png:
        png.load()
        assert png.format == "PNG" and png.size == (report["width"], report["height"])
        assert png.convert("RGB").getcolors(maxcolors=1) is None


@pytest.mark.parametrize(
    "failure", [None, "root", "policy", "allow", "network", "proxy", "deletion", "png"]
)
def test_acas_promotion_checks_rendering_guest_and_retained_png(monkeypatch, failure, capsys):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import qualify_diagram_acas as check
    from azure.core.exceptions import ResourceNotFoundError

    image = "ghcr.io/sokolaidev/maf-extensions/azure-diagrams@sha256:" + "a" * 64
    deleted = []

    class Guest(GraphGuest):
        async def exec(self, command, *, working_directory, timeout):
            if command == "id -u && id -g":
                user = "0" if failure == "root" else "10001"
                return ExecResult(exit_code=0, stdout=f"{user}\n{user}\n")
            if command[:3] == ["python3", "-I", "-c"]:
                assert "x-deny-reason" in command[3]
                return ExecResult(
                    exit_code=int(failure == "network"),
                    stdout="403 False" if failure == "proxy" else "403 True",
                )
            return await super().exec(command, working_directory=working_directory, timeout=timeout)

    class Backend(InProcessSandboxBackend):
        observed: list[str]
        aclose: AsyncMock

        async def acquire(self, key, spec):
            assert spec.image == image and spec.egress == Egress.CLOSED
            self.sandbox = Guest()
            guest = await super().acquire(key, spec)
            self.observed.append(guest.instance_id)
            return guest

    backend = Backend(
        isolation=Isolation.MICROVM,
        declarations=replace(
            FAKE_BACKEND_DECLARATIONS,
            capabilities=DEFAULT_CAPABILITIES | {Capability.FILES_OUT},
            isolation_scopes=frozenset(IsolationScope),
            os_families=frozenset({OsFamily.POSIX}),
        ),
    )
    backend.observed = []
    backend.purge_count = 0
    backend.aclose = AsyncMock()
    monkeypatch.setattr(check, "ObservedBackend", lambda *args: backend)
    policy = SimpleNamespace(
        http=None,
        default_action="Allow" if failure == "policy" else "Deny",
        rules=["allowed"] if failure == "allow" else [],
        host_rules=[],
    )

    def client(identity):
        async def get():
            if failure == "deletion":
                raise PermissionError("could not confirm deletion")
            assert len(backend.disposed) == len(backend.observed)
            deleted.append(identity)
            raise ResourceNotFoundError()

        return SimpleNamespace(get=get, get_egress_policy=AsyncMock(return_value=policy))

    read = check.png

    def png(path):
        assert deleted == backend.observed
        if failure == "png":
            Image.new("RGB", (20, 20), "white").save(path)
        return read(path)

    monkeypatch.setattr(check, "png", png)
    operation = check.qualify_snapshot(
        MagicMock(), MagicMock(get_sandbox_client=client), image, "id"
    )
    if failure:
        with pytest.raises(PermissionError if failure == "deletion" else ValueError):
            asyncio.run(operation)
        assert not capsys.readouterr().out
    else:
        asyncio.run(operation)
        cases = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        assert [row["case"] for row in cases] == ["web", "nested", "fanout"]
        assert all(row["disposed"] and row["png"]["bytes"] for row in cases)
        assert len(set(deleted)) == 3
    assert backend.observed and backend.purged
    backend.aclose.assert_awaited_once()


@pytest.fixture
def selection():
    return _load(SCRIPT.with_name("evaluate_selection.py"))


def test_installed_interfaces_match_the_selection_experiment(selection, tmp_path):
    tools = [item["function"] for item in selection.definitions(tmp_path)]
    assert [(item["name"], list(item["parameters"]["properties"])) for item in tools] == [
        ("create_azure_diagram", ["graph"]),
        ("create_drawio", ["xml"]),
        ("export_drawio", ["file"]),
    ]
    assert "one call" in tools[0]["description"]
    assert all(item["description"] for item in tools)
    report = json.loads(
        (ROOT / "docs/sandbox/assets/azure-diagrams/selection-report.json").read_text("utf-8")
    )
    assert report["instructions"] == selection.INSTRUCTIONS
    assert (
        report["drawioValidation"]
        == "page structure, cells, geometry, edge endpoints and automatic layout eligibility"
    )
    assert [(row["case"], row["prompt"], row["expected"]) for row in report["cases"]] == list(
        selection.CASES
    )
    assert all(row["observed"] == [row["expected"]] and row["passed"] for row in report["cases"])


def test_selection_rejects_an_intermediate_or_a_wrong_file(selection):
    export = ("export_drawio", json.dumps({"file": "orders.drawio"}))
    assert selection.matches("export", export[0], [export])
    assert not selection.matches("export", export[0], [(export[0], '{"file":"other.drawio"}')])
    graph = {
        "version": 1,
        "title": "Orders",
        "nodes": [
            {"id": "a", "label": "A", "service": "app-service"},
            {"id": "b", "label": "B", "service": "sql-database"},
        ],
        "edges": [{"source": "a", "target": "b"}],
    }
    direct = ("create_azure_diagram", json.dumps({"graph": graph}))
    assert selection.matches("png", direct[0], [direct])
    assert not selection.matches("png", direct[0], [direct, export])
    assert not selection.matches("png", direct[0], [export])
    graph["nodes"][0]["service"] = "invented"
    assert not selection.matches("png", direct[0], [(direct[0], json.dumps({"graph": graph}))])


def _drawio_matches(selection, case, xml):
    return selection.matches(case, "create_drawio", [("create_drawio", json.dumps({"xml": xml}))])


def test_selection_checks_native_geometry_and_rejects_invalid_xml(selection):
    xml = (
        '<mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/>'
        '<mxCell id="api" parent="1" vertex="1" value="API" style="fillColor=#0000ff;">'
        '<mxGeometry as="geometry" x="40" y="80" width="160" height="60"/>'
        "</mxCell></root></mxGraphModel>"
    )
    assert _drawio_matches(selection, "geometry", xml)
    assert _drawio_matches(selection, "geometry", f"<mxfile><diagram>{xml}</diagram></mxfile>")
    for invalid in (
        "<mxGraphModel>",
        xml.replace('x="40"', 'x="4"'),
        xml.replace('id="api"', ""),
        xml.replace("</root>", '<mxCell id="b" vertex="1" parent="1"/></root>'),
        xml.replace('as="geometry"', ""),
        xml.replace('<mxCell id="0"/>', ""),
        xml.replace("mxGraphModel", "unknown"),
        f"<mxfile><diagram>{xml}</diagram><diagram><mxGraphModel/></diagram></mxfile>",
    ):
        assert not _drawio_matches(selection, "geometry", invalid)


@pytest.mark.parametrize("case", ["editable", "outside"])
def test_selection_checks_every_drawio_page_without_running_layout(selection, case, monkeypatch):
    from maf_sandbox_drawio import _renderer

    monkeypatch.setattr(_renderer, "_layout", lambda *args: pytest.fail("unexpected layout"))
    xml = (
        '<mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/>'
        '<mxCell id="a" parent="1" vertex="1"/><mxCell id="b" parent="1" vertex="1"/>'
        '<mxCell id="e" parent="1" edge="1" source="a" target="b"/></root></mxGraphModel>'
    )
    assert _drawio_matches(selection, case, xml)
    page = f"<diagram>{xml}</diagram>"
    assert _drawio_matches(selection, case, f"<mxfile>{page}{page}</mxfile>")
    for invalid in (
        xml.replace('target="b"', 'target="missing"'),
        xml.replace('target="b"', ""),
        xml.replace('id="b"', 'id="a"'),
        f"<mxfile>{page}<diagram><mxGraphModel/></diagram></mxfile>",
        f"<mxfile>{page}<invalid/></mxfile>",
    ):
        assert not _drawio_matches(selection, case, invalid)


@pytest.mark.parametrize("case", ["editable", "outside"])
def test_selection_rejects_pages_ineligible_for_automatic_layout(selection, case, monkeypatch):
    from maf_sandbox_drawio import _renderer

    monkeypatch.setattr(_renderer, "_dot", lambda *args: pytest.fail("unexpected Graphviz"))
    vertex = '<mxCell id="a" parent="1" vertex="1"/>'
    edge = '<mxCell id="e" parent="1" edge="1" source="a" target="b"/>'
    flat = (
        '<mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/>'
        f'{vertex}<mxCell id="b" parent="1" vertex="1"/>{edge}</root></mxGraphModel>'
    )
    grouped = flat.replace('parent="1"', 'parent="g"').replace(
        "</root>", '<mxCell id="g" parent="1" vertex="1"/></root>'
    )
    complete = grouped.replace(
        'vertex="1"/>', 'vertex="1"><mxGeometry as="geometry" width="100" height="50"/></mxCell>'
    )
    assert _renderer.convert(complete)
    assert _drawio_matches(selection, case, complete)
    for invalid in (
        grouped,
        f"<mxfile><diagram>{complete}</diagram><diagram>{grouped}</diagram></mxfile>",
        flat.replace(vertex, vertex.replace("/>", ' collapsed="1"/>')),
        flat.replace(vertex, vertex.replace("/>", ' style="rotation=bad;"/>')),
        flat.replace(vertex, vertex[:-2] + '><mxGeometry as="geometry" relative="1"/></mxCell>'),
        flat.replace(
            edge,
            '<mxCell id="e" parent="1" edge="1" source="a">'
            '<mxGeometry as="geometry"><mxPoint as="targetPoint" x="0" y="0"/></mxGeometry></mxCell>',
        ),
        flat.replace(
            "</root>",
            "".join(f'<mxCell id="v{i}" parent="1" vertex="1"/>' for i in range(199)) + "</root>",
        ),
        flat.replace(edge, "".join(edge.replace('id="e"', f'id="e{i}"') for i in range(601))),
    ):
        with pytest.raises(_renderer.DiagramError):
            _renderer.convert(invalid)
        assert not _drawio_matches(selection, case, invalid)


def test_native_control_requires_a_working_host_layout(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import check_azure_diagrams_native as native

    monkeypatch.setattr(native.shutil, "which", lambda _: None)
    with pytest.raises(ValueError, match="outer host"):
        native.host_graphviz()
    monkeypatch.setattr(native.shutil, "which", lambda _: "dot")
    run = MagicMock(return_value=SimpleNamespace(stdout="", stderr="dot -V"))
    monkeypatch.setattr(native.subprocess, "run", run)
    with pytest.raises(ValueError, match="positive control"):
        native.host_graphviz()
    run.return_value.stdout = "edge a b 4"
    assert native.host_graphviz() == "dot -V"
