"""Portable runner and cross-kind contracts; native qualification is opt-in and separate."""

import asyncio
import dataclasses
import importlib.metadata
import json
import shutil
import sys
import zlib
from importlib.resources import files
from pathlib import Path
from types import SimpleNamespace

import pytest
from maf_sandbox import (
    Capability,
    ExecResult,
    Isolation,
    IsolationScope,
    OsFamily,
    SandboxRouter,
    make_file_system_sink,
)
from maf_sandbox.maf import COMPLETED_TEXT, list_no_files, make_caller_context
from maf_sandbox.testing import FAKE_BACKEND_DECLARATIONS, InProcessSandbox, InProcessSandboxBackend
from maf_sandbox_diagram import _runner as runner
from maf_sandbox_diagram import azure_diagram_sandbox_spec, make_azure_diagram_tools
from maf_sandbox_drawio import drawio_sandbox_spec, make_drawio_tools
from PIL import Image


def test_release_probe_binds_nonroot_artifacts_and_cleanup_to_the_candidate(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import check_azure_diagrams
    import check_container_release_image
    import consumer_qualification

    image = "sha256:" + "a" * 64
    profile = "azure-diagrams"
    report = {
        "imageId": image,
        "guestUser": "10001:10001",
        "closedNetworkInstances": 1,
        "positiveNetworkControl": "reachable",
        "negativeNetworkProbe": "denied",
        "cases": [{"case": "nested", "verdict": "created", "png": {"sha256": "c" * 64}}],
        "networksRemaining": [],
        "containersRemaining": [],
        "cleanup": "complete",
    }

    async def probe(image_id, output):
        assert image_id == image and not output.exists()
        return report.copy()

    monkeypatch.setattr(check_azure_diagrams, "check", probe)
    result = check_container_release_image.check(profile, image, tmp_path)
    assert result["azureDiagrams"] == report and result["liveDeploymentVerified"] is False
    expected = {"profile": profile, "imageId": image}
    consumer_qualification.validate_runtime(result, expected)
    for invalid in (
        {"guestUser": "0:0"},
        {"negativeNetworkProbe": "reachable"},
        {"cases": []},
        {"closedNetworkInstances": 0},
        {"cleanup": "incomplete"},
        {"networksRemaining": ["test"]},
    ):
        with pytest.raises(ValueError, match="Azure Diagrams|resources"):
            consumer_qualification.validate_runtime(
                result | {"azureDiagrams": report | invalid}, expected
            )
    for invalid in ({"imageId": "sha256:" + "b" * 64}, {"containersRemaining": ["guest"]}):
        with monkeypatch.context() as patch:
            for key, value in invalid.items():
                patch.setitem(report, key, value)
            with pytest.raises(ValueError, match="Azure Diagrams|cleanup"):
                check_container_release_image.check(profile, image, tmp_path)


def test_both_kinds_deliver_distinct_artifacts_to_one_destination(tmp_path):
    class Guest(InProcessSandbox):
        async def exec(self, command, *, working_directory, timeout):
            directory = self._working_directory(working_directory)
            if command[2] == "renderer.py":
                self.contents[f"{directory}/diagram.drawio"] = self.contents[
                    f"{directory}/input.xml"
                ]
            elif command[3] == "render":
                self.contents[f"{directory}/azure-diagram.png"] = png_bytes
            return ExecResult(exit_code=0)

    png_bytes = (
        Path(__file__).resolve().parents[1] / "docs/sandbox/assets/azure-diagrams/web.png"
    ).read_bytes()
    xml = '<mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/></root></mxGraphModel>'
    graph = json.loads(
        files("maf_sandbox_diagram").joinpath("examples", "web.json").read_text("utf-8")
    )
    backend = InProcessSandboxBackend(
        Guest(),
        declarations=dataclasses.replace(
            FAKE_BACKEND_DECLARATIONS,
            capabilities=FAKE_BACKEND_DECLARATIONS.capabilities | {Capability.FILES_OUT},
            isolation_scopes=frozenset(IsolationScope),
            os_families=frozenset({OsFamily.POSIX}),
        ),
    )
    router = SandboxRouter([backend], min_isolation=Isolation.NONE)
    context = make_caller_context(list_no_files, lambda: "scope", lambda: "thread")
    sink = make_file_system_sink(tmp_path, existing="refuse")
    [png] = make_azure_diagram_tools(router, "designer", context, sink)
    [editable] = make_drawio_tools(router, "designer", context, sink)

    assert png.name == "create_azure_diagram" and editable.name == "create_drawio"
    assert azure_diagram_sandbox_spec().kind != drawio_sandbox_spec().kind
    assert "graph" in png.parameters()["properties"]
    assert "xml" in editable.parameters()["properties"]
    assert not {"image", "direction", "timeout", "sink"} & png.parameters()["properties"].keys()
    assert "one call" in png.description and "Draw.io also has Azure icons" in png.description
    assert "export_drawio" in png.description and "editable" in png.description

    async def create():
        try:
            for tool, arguments, name in (
                (png, {"graph": graph}, "azure-diagram.png"),
                (editable, {"xml": xml}, "diagram.drawio"),
            ):
                result = await tool.invoke(arguments=arguments)
                assert [item.text for item in result[:2]] == [COMPLETED_TEXT, "Result: created"]
                assert any(name in (item.text or "") for item in result[2:])
        finally:
            await router.dispose_scope("scope", "thread")

    asyncio.run(create())
    assert (tmp_path / "azure-diagram.png").read_bytes() == png_bytes
    assert (tmp_path / "diagram.drawio").read_text("utf-8") == xml


def test_internal_html_is_escaped_and_icon_source_is_host_owned():
    label = runner._node_label(
        '<IMG SRC="https://example.test/x">\nA&B\\N', Path("/icons/known.png")
    )
    assert label.count("<IMG ") == 1
    assert "&lt;IMG SRC=&quot;https://example.test/x&quot;&gt;" in label
    assert "A&amp;B\\\\N" in label
    assert f'<IMG SRC="{Path("/icons/known.png")}"' in label


@pytest.mark.parametrize("fixture", ["web", "nested", "fanout"])
def test_packaged_fixtures_obey_the_public_contract(fixture):
    graph = json.loads(
        files("maf_sandbox_diagram").joinpath("examples", fixture + ".json").read_text("utf-8")
    )
    runner._CONTRACT["validate_graph"](graph)


def test_catalog_requires_decodable_pixels_even_when_png_checksums_pass(tmp_path, monkeypatch):
    icon = tmp_path / "icon.png"
    Image.new("RGBA", (16, 16), "blue").save(icon)
    monkeypatch.setattr(runner, "_resource_root", lambda: tmp_path)
    classes = {"service": SimpleNamespace(_icon_dir="", _icon=icon.name)}
    assert runner._assets(classes) == [icon]
    data = bytearray(icon.read_bytes())
    start = data.index(b"IDAT")
    end = start + 4 + int.from_bytes(data[start - 4 : start])
    data[start + 4] = 0
    data[end : end + 4] = zlib.crc32(data[start:end]).to_bytes(4)
    icon.write_bytes(data)
    with Image.open(icon) as picture:
        picture.verify()
    with pytest.raises(runner.RuntimeFailure, match="Catalog icon"):
        runner._assets(classes)


def test_png_validation_refuses_blank_corrupt_and_oversized_images(tmp_path):
    path = tmp_path / "image.png"
    Image.new("RGB", (40, 40), "white").save(path)
    with pytest.raises(runner.RuntimeFailure, match="blank"):
        runner._png(path)
    path.write_bytes(b"not a PNG")
    with pytest.raises(OSError):
        runner._png(path)
    Image.new("RGB", (4097, 1), "white").save(path)
    with pytest.raises(runner._CONTRACT["GraphError"], match="4096"):
        runner._png(path)
    picture = Image.new("RGB", (40, 40), "white")
    picture.putpixel((20, 20), (0, 0, 0))
    picture.save(path)
    assert runner._png(path) == (40, 40)


def test_layout_limit_refuses_before_raster_allocation(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(runner, "_source", lambda *args: "digraph {}")
    commands = []

    def run(command, *args):
        commands.append(command)
        return "graph 1 200 200\n"

    monkeypatch.setattr(runner, "_run", run)
    with pytest.raises(runner._CONTRACT["GraphError"], match="Split this graph"):
        runner.render({}, {}, "LR", 30)
    assert commands == [["dot", "-Tplain", "graph.dot"]]
    assert not (tmp_path / "render.png").exists()


def test_runtime_requires_guest_dot_and_detects_asset_replacement(tmp_path, monkeypatch):
    manifest_path = tmp_path / "runtime.json"
    font = tmp_path / "font"
    dot = tmp_path / "dot"
    font.write_bytes(b"font")
    dot.write_bytes(b"binary")
    manifest = {
        "schema": 1,
        "python": sys.version.split()[0],
        "packages": {name: "test" for name in ("diagrams", "graphviz", "pillow")},
        "font": {"file": str(font), "family": "DejaVu Sans", "charset": "20-7e a0"},
        "files": {str(path.resolve()): runner._sha(path) for path in (font, dot)},
    }
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setattr(runner, "_MANIFEST", manifest_path)
    monkeypatch.setattr(importlib.metadata, "version", lambda name: "test")
    monkeypatch.setattr(runner, "_classes", lambda: {})
    monkeypatch.setattr(runner, "_assets", lambda classes: [])
    monkeypatch.setattr(runner, "_run", lambda *args: "20-7e a0")
    monkeypatch.setattr(shutil, "which", lambda name: None)
    with pytest.raises(runner.RuntimeFailure, match="sandbox PATH"):
        runner._runtime(30)
    monkeypatch.setattr(shutil, "which", lambda name: str(dot))
    runner._runtime(30)
    for charset in ("", " ", None, "20-7e", "7e-20", "20-21-22", "110000", "xyz"):
        manifest["font"]["charset"] = charset
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        with pytest.raises(runner.RuntimeFailure, match="charset"):
            runner._runtime(30)
    manifest["font"]["charset"] = "20-7e a0"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    dot.write_bytes(b"replacement")
    with pytest.raises(runner.RuntimeFailure, match="differs"):
        runner._runtime(30)
    font.unlink()
    with pytest.raises(runner.RuntimeFailure, match="missing"):
        runner._runtime(30)
