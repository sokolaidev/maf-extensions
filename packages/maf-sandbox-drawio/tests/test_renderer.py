"""Native XML preservation, automatic placement, and bounded converter failures."""

from __future__ import annotations

import shutil
import struct
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
import zlib
from math import cos, radians, sin
from pathlib import Path

import pytest

from maf_sandbox_drawio import _renderer as renderer
from maf_sandbox_drawio._renderer import DiagramError, convert


def model(*, positioned: bool = False) -> ET.Element:
    graph = ET.Element("mxGraphModel")
    root = ET.SubElement(graph, "root")
    ET.SubElement(root, "mxCell", id="0")
    ET.SubElement(root, "mxCell", {"id": "1", "parent": "0"})
    for identifier in ("a", "b"):
        cell = ET.SubElement(
            root, "mxCell", {"id": identifier, "parent": "1", "vertex": "1", "value": identifier}
        )
        if positioned:
            ET.SubElement(cell, "mxGeometry", {"as": "geometry", "width": "160", "height": "80"})
    ET.SubElement(
        root, "mxCell", {"id": "e", "parent": "1", "edge": "1", "source": "a", "target": "b"}
    )
    return graph


def xml(graph: ET.Element) -> str:
    return ET.tostring(graph, encoding="unicode")


def cell(graph: ET.Element, identifier: str) -> ET.Element:
    result = graph.find(f".//mxCell[@id='{identifier}']")
    assert result is not None
    return result


def geometry(graph: ET.Element, identifier: str) -> ET.Element:
    result = cell(graph, identifier).find("mxGeometry")
    assert result is not None
    return result


@pytest.fixture
def dot(monkeypatch: pytest.MonkeyPatch):
    calls: list[str] = []

    def layout(source: str, deadline: float) -> str:
        assert deadline > time.monotonic()
        calls.append(source)
        return (
            'graph 1 2 3\nnode n0 1 2.5 1.66667 0.83333 "" solid box black lightgrey\n'
            'node n1 1 0.5 1.66667 0.83333 "" solid box black lightgrey\n'
            "edge n0 n1 2 1 2 1 1 solid black\nstop\n"
        )

    monkeypatch.setattr(renderer, "_dot", layout)
    return calls


@pytest.mark.parametrize(
    "preserve,positioned,expected",
    [(True, True, 0), (True, False, 1), (False, True, 1), (False, False, 1)],
)
def test_layout_policy(preserve: bool, positioned: bool, expected: int, dot: list[str]):
    source = model(positioned=positioned)
    result = ET.fromstring(convert(xml(source), preserve_layout=preserve))
    assert len(dot) == expected
    assert geometry(result, "a").get("width") == "160"
    assert geometry(result, "e").get("relative") == "1"
    if expected:
        assert float(geometry(result, "a").attrib["y"]) < float(geometry(result, "b").attrib["y"])
        assert geometry(result, "e").find("Array/mxPoint") is not None
    else:
        assert geometry(result, "a").attrib == geometry(source, "a").attrib


def test_zero_defaults_overlap_and_waypoints_are_preserved(dot: list[str]):
    source = model(positioned=True)
    geometry(source, "a").set("x", "0.000")
    geometry(source, "a").set("y", "-10")
    edge_geometry = ET.SubElement(
        cell(source, "e"), "mxGeometry", {"as": "geometry", "relative": "1", "x": "0.25"}
    )
    points = ET.SubElement(edge_geometry, "Array", {"as": "points"})
    ET.SubElement(points, "mxPoint", x="350", y="42.5")
    result = ET.fromstring(convert(xml(source)))
    assert not dot
    for identifier in ("a", "b", "e"):
        assert xml(geometry(source, identifier)) == xml(geometry(result, identifier))


@pytest.mark.parametrize("missing", ["geometry", "width", "height"])
def test_partial_layout_is_automatic(missing: str, dot: list[str]):
    source = model(positioned=True)
    if missing == "geometry":
        cell(source, "b").remove(geometry(source, "b"))
    else:
        del geometry(source, "b").attrib[missing]
    convert(xml(source))
    assert len(dot) == 1


def test_mixed_pages_only_layout_the_missing_page(dot: list[str]):
    document = ET.Element("mxfile", host="example", custom="keep")
    for identifier, positioned in (("placed", True), ("missing", False)):
        ET.SubElement(document, "diagram", id=identifier, name=identifier).append(
            model(positioned=positioned)
        )
    result = ET.fromstring(convert(xml(document)))
    assert len(dot) == 1
    assert result.attrib == {"host": "example", "custom": "keep", "compressed": "false"}
    assert geometry(result[0], "a").get("x") is None
    assert geometry(result[1], "a").get("x") is not None


def test_unknown_metadata_and_labels_never_enter_dot(dot: list[str]):
    source = model()
    a = cell(source, "b")
    source[0].remove(a)
    wrapper = ET.SubElement(
        source[0], "object", id="b", label="<b>Résumé & 中文</b>", custom="keep"
    )
    del a.attrib["id"]
    wrapper.append(a)
    a.set(
        "style", "shape=document;fillColor=#dae8fc;image=file:///private;childLayout=stackLayout;"
    )
    cell(source, "e").set(
        "style", "endArrow=block;strokeColor=#123456;exitX=0;edgeStyle=orthogonalEdgeStyle;"
    )
    result = ET.fromstring(convert(xml(source)))
    saved = result.find(".//object")
    assert saved is not None and saved.attrib == wrapper.attrib
    assert "fillColor=#dae8fc" in saved[0].attrib["style"]
    assert "childLayout" not in saved[0].attrib["style"]
    assert "exitX" not in cell(result, "e").attrib["style"]
    assert "strokeColor=#123456" in cell(result, "e").attrib["style"]
    assert not any(value in dot[0] for value in ("private", "Résumé", "document", "#dae8fc"))


@pytest.mark.parametrize("wrapper_tag", ["object", "UserObject"])
@pytest.mark.parametrize("preserve", [True, False])
@pytest.mark.skipif(shutil.which("dot") is None, reason="Graphviz is not installed")
def test_wrapped_cell_has_one_xml_id(wrapper_tag: str, preserve: bool):
    source = model(positioned=True)
    vertex = cell(source, "a")
    source[0].remove(vertex)
    wrapper = ET.SubElement(source[0], wrapper_tag, id="a", label="A", custom="keep")
    wrapper.append(vertex)
    result = ET.fromstring(convert(xml(source), preserve_layout=preserve))
    saved = result.find(f".//{wrapper_tag}")
    assert saved is not None and saved.attrib == wrapper.attrib
    assert saved[0].get("id") is None
    assert len(result.findall(".//mxCell[@vertex='1']")) == 2
    assert cell(result, "e").get("source") == "a"
    saved_model = result.find(".//mxGraphModel")
    assert saved_model is not None
    identifiers = [element.get("id") for element in saved_model.iter()]
    identifiers = [identifier for identifier in identifiers if identifier is not None]
    assert len(identifiers) == len(set(identifiers)) == 5


@pytest.mark.parametrize("location", ["model", "root", "geometry", "point"])
@pytest.mark.parametrize("preserve", [True, False])
def test_duplicate_xml_ids_outside_cells_are_rejected(location: str, preserve: bool, dot):
    source = model(positioned=True)
    if location == "model":
        element = source
    elif location == "root":
        element = source[0]
    elif location == "geometry":
        element = geometry(source, "a")
    else:
        element = ET.SubElement(geometry(source, "a"), "mxPoint", {"as": "offset"})
    element.set("id", "b")
    with pytest.raises(DiagramError, match="Duplicate XML ID"):
        convert(xml(source), preserve_layout=preserve)
    assert not dot


@pytest.mark.parametrize(
    "tag,role,attribute,value",
    [
        ("Array", "points", "length", "1000000000"),
        ("Array", "points", "x", "1"),
        ("mxGeometry", "geometry", "points", "metadata"),
        ("mxGeometry", "geometry", "sourcePoint", "metadata"),
        ("mxGeometry", "geometry", "id", "geometry-id"),
        ("mxPoint", "offset", "id", "point-id"),
        ("mxPoint", "offset", "width", "160"),
        ("mxRectangle", "alternateBounds", "id", "bounds-id"),
        ("mxRectangle", "alternateBounds", "relative", "1"),
    ],
)
@pytest.mark.parametrize("preserve", [True, False])
def test_structural_geometry_attributes_are_restricted(tag, role, attribute, value, preserve, dot):
    source = model(positioned=True)
    element = geometry(source, "a")
    if tag != "mxGeometry":
        element = ET.SubElement(element, tag, {"as": role})
    element.set(attribute, value)
    with pytest.raises(DiagramError, match="unsupported .* attributes"):
        convert(xml(source), preserve_layout=preserve)
    assert not dot


@pytest.mark.parametrize("role", ["sourcePoint", "1000000000", "length"])
def test_waypoints_cannot_address_array_properties(role: str, dot):
    source = model(positioned=True)
    edge_geometry = ET.SubElement(cell(source, "e"), "mxGeometry", {"as": "geometry"})
    points = ET.SubElement(edge_geometry, "Array", {"as": "points"})
    ET.SubElement(points, "mxPoint", {"as": role, "x": "150", "y": "150"})
    with pytest.raises(DiagramError, match="invalid or duplicate geometry child"):
        convert(xml(source))
    assert not dot


def test_supported_geometry_children_are_preserved(dot):
    source = model(positioned=True)
    node_geometry = geometry(source, "a")
    ET.SubElement(node_geometry, "mxPoint", {"as": "offset", "x": "10", "y": "20"})
    ET.SubElement(
        node_geometry,
        "mxRectangle",
        {"as": "alternateBounds", "x": "0", "y": "0", "width": "100", "height": "40"},
    )
    edge_geometry = ET.SubElement(
        cell(source, "e"), "mxGeometry", {"as": "geometry", "relative": "1"}
    )
    for role in ("sourcePoint", "targetPoint", "offset"):
        ET.SubElement(edge_geometry, "mxPoint", {"as": role, "x": "150", "y": "150"})
    points = ET.SubElement(edge_geometry, "Array", {"as": "points"})
    ET.SubElement(points, "mxPoint", x="200", y="200")
    result = ET.fromstring(convert(xml(source)))
    assert not dot
    for identifier in ("a", "b", "e"):
        assert xml(geometry(result, identifier)) == xml(geometry(source, identifier))


@pytest.mark.parametrize("value", ["1_60", "١٦٠", "１６０", "160\u00a0"])
@pytest.mark.parametrize("location", ["vertex", "point", "bounds"])
@pytest.mark.parametrize("preserve", [True, False])
def test_non_xml_numeric_syntax_is_rejected(value: str, location: str, preserve: bool, dot):
    source = model(positioned=True)
    element = geometry(source, "a")
    field = "width"
    if location == "point":
        element = ET.SubElement(element, "mxPoint", {"as": "offset"})
        field = "x"
    elif location == "bounds":
        element = ET.SubElement(element, "mxRectangle", {"as": "alternateBounds"})
    element.set(field, value)
    with pytest.raises(DiagramError, match="ASCII decimal"):
        convert(xml(source), preserve_layout=preserve)
    assert not dot


@pytest.mark.parametrize("value", ["160", "+160", "160.", ".160e3", " 1.6E+2\t"])
def test_xml_numeric_syntax_keeps_supplied_format(value: str, dot):
    source = model(positioned=True)
    geometry(source, "a").set("width", value)
    result = ET.fromstring(convert(xml(source)))
    assert not dot
    assert geometry(result, "a").get("width") == value


@pytest.mark.parametrize("preserve,positioned", [(True, True), (True, False), (False, True)])
def test_port_styles_follow_layout_policy(preserve: bool, positioned: bool, dot):
    source = model(positioned=positioned)
    original = "sourcePort=b;targetPort=a;sourcePort=b;strokeColor=#123456;endArrow=block;"
    cell(source, "e").set("style", original)
    result = ET.fromstring(convert(xml(source), preserve_layout=preserve))
    edge = cell(result, "e")
    assert edge.get("source") == "a" and edge.get("target") == "b"
    if preserve and positioned:
        assert edge.get("style") == original
    else:
        assert "sourcePort" not in edge.attrib["style"]
        assert "targetPort" not in edge.attrib["style"]
        assert "strokeColor=#123456" in edge.attrib["style"]
        assert "endArrow=block" in edge.attrib["style"]


def test_nested_geometry_is_preserved_but_auto_refuses_it(dot: list[str]):
    source = model(positioned=True)
    cell(source, "b").set("parent", "a")
    geometry(source, "b").set("relative", "1")
    saved = ET.fromstring(convert(xml(source)))
    assert cell(saved, "b").get("parent") == "a"
    assert xml(geometry(saved, "b")) == xml(geometry(source, "b"))
    with pytest.raises(DiagramError, match="flat graphs"):
        convert(xml(source), preserve_layout=False)
    cell(source, "b").remove(geometry(source, "b"))
    with pytest.raises(DiagramError, match="flat graphs"):
        convert(xml(source))
    assert not dot


def test_detached_edge_requires_points_and_preservation(dot: list[str]):
    source = model(positioned=True)
    del cell(source, "e").attrib["source"]
    with pytest.raises(DiagramError, match="sourcePoint"):
        convert(xml(source))
    edge_geometry = ET.SubElement(
        cell(source, "e"), "mxGeometry", {"as": "geometry", "relative": "1"}
    )
    ET.SubElement(edge_geometry, "mxPoint", {"as": "sourcePoint", "x": "5", "y": "5"})
    convert(xml(source))
    with pytest.raises(DiagramError, match="source and target"):
        convert(xml(source), preserve_layout=False)
    assert not dot


@pytest.mark.parametrize(
    "field,value",
    [
        ("width", "0"),
        ("height", "-1"),
        ("x", "NaN"),
        ("y", "inf"),
        ("width", "one"),
        ("x", "1000001"),
    ],
)
@pytest.mark.parametrize("preserve", [True, False])
def test_invalid_supplied_geometry_is_never_repaired(
    field: str, value: str, preserve: bool, dot: list[str]
):
    source = model(positioned=True)
    geometry(source, "a").set(field, value)
    with pytest.raises(DiagramError, match="Page 1"):
        convert(xml(source), preserve_layout=preserve)
    assert not dot


@pytest.mark.parametrize(
    "mutation,message",
    [
        (lambda g: cell(g, "b").set("id", "a"), "Duplicate cell"),
        (lambda g: cell(g, "e").set("target", "missing"), "target must reference"),
        (lambda g: cell(g, "a").set("parent", "missing"), "valid parent"),
        (lambda g: cell(g, "a").set("parent", "a"), "cyclic parent"),
        (lambda g: cell(g, "a").set("edge", "1"), "invalid vertex/edge"),
        (lambda g: cell(g, "1").set("parent", "a"), "Structural cells"),
        (lambda g: cell(g, "0").set("parent", "1"), "must not have a parent"),
        (lambda g: cell(g, "1").set("vertex", "1"), "layer cells"),
    ],
)
def test_invalid_graphs_are_rejected(mutation, message: str, dot: list[str]):
    source = model()
    mutation(source)
    with pytest.raises(DiagramError, match=message):
        convert(xml(source))
    assert not dot


@pytest.mark.parametrize(
    "source,message",
    [
        ("", "Invalid XML"),
        ("<mxfile>", "Invalid XML"),
        ('<!DOCTYPE x [<!ENTITY e SYSTEM "file:///private">]><mxfile/>', "DTD"),
        ("<mxfile><diagram>compressed</diagram></mxfile>", "uncompressed"),
        ("<mxGraphModel><root/><root/></mxGraphModel>", "one root"),
        ("<x>" * 65 + "</x>" * 65, "depth"),
        ("x" * (renderer.MAX_INPUT_BYTES + 1), "1 MiB"),
    ],
    ids=["empty", "truncated", "dtd", "compressed", "roots", "depth", "size"],
)
def test_invalid_xml(source: str, message: str):
    with pytest.raises(DiagramError, match=message):
        convert(source)


@pytest.mark.skipif(shutil.which("dot") is None, reason="Graphviz is not installed")
@pytest.mark.parametrize("direction", ["TB", "LR"])
def test_real_graphviz_cycles_layers_self_loops_parallel_and_disconnected_nodes(direction: str):
    source = model()
    root = source[0]
    ET.SubElement(root, "mxCell", {"id": "layer2", "parent": "0"})
    ET.SubElement(
        root,
        "mxCell",
        {"id": "isolated", "parent": "layer2", "vertex": "1", "value": "Disconnected"},
    )
    for identifier, start, end in (("cycle", "b", "a"), ("self", "a", "a"), ("parallel", "a", "b")):
        ET.SubElement(
            root,
            "mxCell",
            {"id": identifier, "parent": "1", "edge": "1", "source": start, "target": end},
        )
    result = ET.fromstring(convert(xml(source), direction=direction))
    rectangles = [geometry(result, identifier) for identifier in ("a", "b", "isolated")]
    for i, first in enumerate(rectangles):
        for second in rectangles[i + 1 :]:
            assert any(
                float(first.attrib[axis]) + float(first.attrib[size]) <= float(second.attrib[axis])
                or float(second.attrib[axis]) + float(second.attrib[size])
                <= float(first.attrib[axis])
                for axis, size in (("x", "width"), ("y", "height"))
            )
    assert cell(result, "isolated").get("parent") == "layer2"
    for identifier in ("e", "cycle", "self", "parallel"):
        assert len(geometry(result, identifier).findall("Array/mxPoint")) >= 2
        for endpoint in ("source", "target"):
            assert cell(result, identifier).get(endpoint) == cell(source, identifier).get(endpoint)


@pytest.mark.skipif(shutil.which("dot") is None, reason="Graphviz is not installed")
@pytest.mark.parametrize("direction", ["TB", "LR"])
@pytest.mark.parametrize("angle", [45, 90, -90, 135])
def test_real_graphviz_separates_rotated_vertices(direction: str, angle: float):
    source = model(positioned=True)
    width, height = (500, 80) if direction == "TB" else (80, 500)
    for identifier in ("a", "b"):
        geometry(source, identifier).set("width", str(width))
        geometry(source, identifier).set("height", str(height))
        cell(source, identifier).set("style", f"rotation={angle};fillColor=#dae8fc;")
    result = ET.fromstring(convert(xml(source), preserve_layout=False, direction=direction))
    bounds: list[tuple[float, float, float, float]] = []
    for identifier in ("a", "b"):
        saved = geometry(result, identifier)
        assert saved.get("width") == str(width) and saved.get("height") == str(height)
        assert cell(result, identifier).get("style") == cell(source, identifier).get("style")
        cx = float(saved.attrib["x"]) + width / 2
        cy = float(saved.attrib["y"]) + height / 2
        corners = [
            (
                cx + x * cos(radians(angle)) - y * sin(radians(angle)),
                cy + x * sin(radians(angle)) + y * cos(radians(angle)),
            )
            for x in (-width / 2, width / 2)
            for y in (-height / 2, height / 2)
        ]
        bounds.append(
            (
                min(x for x, _ in corners),
                min(y for _, y in corners),
                max(x for x, _ in corners),
                max(y for _, y in corners),
            )
        )
    first, second = bounds
    assert (
        first[2] <= second[0]
        or second[2] <= first[0]
        or first[3] <= second[1]
        or second[3] <= first[1]
    )


@pytest.mark.parametrize(
    "style", ["rotation=90;rotation=none;", "rotation=90;rotation=0;", "rotation=;"]
)
@pytest.mark.skipif(shutil.which("dot") is None, reason="Graphviz is not installed")
def test_rotation_uses_last_style_value(style: str):
    source = model()
    cell(source, "a").set("style", style)
    result = ET.fromstring(convert(xml(source)))
    unrotated = ET.fromstring(convert(xml(model())))
    for identifier in ("a", "b"):
        assert geometry(result, identifier).attrib == geometry(unrotated, identifier).attrib


@pytest.mark.parametrize("value", ["NaN", "inf", "9_0", "９０"])
def test_automatic_rotation_needs_an_ascii_finite_number(value: str, dot):
    source = model()
    cell(source, "a").set("style", f"rotation={value};")
    with pytest.raises(DiagramError, match="Vertex rotation"):
        convert(xml(source))
    assert not dot


def test_layout_timeout_and_output_flood_are_bounded(monkeypatch: pytest.MonkeyPatch):
    popen = subprocess.Popen

    def process_for(code: str):
        def launch(_args, **kwargs):
            return popen([sys.executable, "-u", "-c", code], **kwargs)

        monkeypatch.setattr(subprocess, "Popen", launch)

    process_for("import time; time.sleep(30)")
    started = time.monotonic()
    with pytest.raises(renderer.ConversionError, match="timed out"):
        renderer._dot("x" * 100_000, time.monotonic() + 0.2)
    assert time.monotonic() - started < 5
    for stream in ("stdout", "stderr"):
        process_for(f"import sys; sys.{stream}.buffer.write(b'x' * 4000000)")
        with pytest.raises(renderer.ConversionError, match="output limit"):
            renderer._dot("", time.monotonic() + 5)


def _probe_png(data: bytes = zlib.compress(b"\0\xff\xff\xff\xff")) -> bytes:
    def chunk(name: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + name
            + payload
            + struct.pack(">I", zlib.crc32(name + payload))
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", data)
        + chunk(b"IEND", b"")
    )


@pytest.mark.parametrize(
    "png",
    [
        b"\x89PNG\r\n\x1a\ncontentIEND\xaeB`\x82",
        _probe_png().replace(b"IDAT", b"IdAT"),
        _probe_png(b"invalid"),
        _probe_png(zlib.compress(b"\0" * 5)[:-1]),
        _probe_png(zlib.compress(b"\0" * 5) + b"extra"),
        _probe_png(zlib.compress(b"\0" * 4)),
        _probe_png(zlib.compress(b"\0" * 1000000)),
        _probe_png(zlib.compress(b"\5" * 5)),
    ],
)
def test_undecodable_png_stops_before_layout(monkeypatch, png):
    commands = []

    def capture(descriptor, deadline, command):
        commands.append(command[-1])
        return (b"", b"graphviz") if command[-1] == "-V" else (png, b"")

    monkeypatch.setattr(renderer, "_capture_graphviz", capture)
    with pytest.raises(renderer.ConversionError, match="PNG libraries/plugins"):
        renderer._dot("digraph {}", time.monotonic() + 5)
    assert commands == ["-V", "-Tpng"]


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        ("-V", "Provision native Graphviz"),
        ("-Tpng", "Provision Graphviz PNG libraries/plugins"),
        ("-Tplain", "Graphviz could not lay out this graph"),
    ],
)
def test_nonzero_graphviz_exit_identifies_the_failed_phase(monkeypatch, failure, message):
    popen = subprocess.Popen
    commands = []

    def launch(command, **kwargs):
        flag = command[-1]
        commands.append(flag)
        code = {
            "-V": "print('dot - graphviz version test')",
            "-Tpng": f"import sys; sys.stdout.buffer.write({_probe_png()!r})",
        }
        return popen([sys.executable, "-c", "exit(1)" if flag == failure else code[flag]], **kwargs)

    monkeypatch.setattr(subprocess, "Popen", launch)
    with pytest.raises(renderer.ConversionError, match=message):
        renderer._dot("digraph {}", time.monotonic() + 5)
    assert commands[-1] == failure


@pytest.mark.parametrize("error", [PermissionError, FileNotFoundError, OSError])
def test_graphviz_launch_failure_names_the_missing_prerequisite(monkeypatch, error):
    def unavailable(*args, **kwargs):
        raise error("dot")

    monkeypatch.setattr(subprocess, "Popen", unavailable)
    with pytest.raises(renderer.ConversionError, match="Provision native Graphviz"):
        renderer._probe_graphviz(time.monotonic() + 5)


def test_graphviz_preflight_checks_native_png_before_layout(monkeypatch):
    commands = []

    def capture(descriptor, deadline, command):
        commands.append(command)
        if command[-1] == "-V":
            return b"", b"dot - graphviz version test"
        return _probe_png(), b""

    monkeypatch.setattr(renderer, "_capture_graphviz", capture)
    renderer._probe_graphviz(time.monotonic() + 5)
    assert commands == [["dot", "-V"], ["dot", "-Tpng"]]
    monkeypatch.setattr(renderer, "_capture_graphviz", lambda *args: (b"", b"graphviz"))
    with pytest.raises(renderer.ConversionError, match="PNG libraries/plugins"):
        renderer._probe_graphviz(time.monotonic() + 5)
    monkeypatch.setattr(
        renderer,
        "_capture_graphviz",
        lambda *args: (
            _probe_png(),
            b"graphviz: required plugin unavailable",
        ),
    )
    with pytest.raises(renderer.ConversionError, match="PNG libraries/plugins"):
        renderer._probe_graphviz(time.monotonic() + 5)


def test_cli_never_writes_a_partial_file(tmp_path: Path):
    document = ET.Element("mxfile")
    ET.SubElement(document, "diagram", id="good").append(model(positioned=True))
    ET.SubElement(document, "diagram", id="bad").append(ET.Element("mxGraphModel"))
    (tmp_path / "input.xml").write_text(xml(document), encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            renderer.__file__,
            "--preserve-layout",
            "true",
            "--direction",
            "TB",
            "--timeout",
            "5",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 2
    assert "Page 2" in result.stderr
    assert not (tmp_path / "diagram.drawio").exists()


@pytest.mark.parametrize(
    "failure",
    [
        FileNotFoundError("dot"),
        renderer.ConversionError("Automatic layout timed out"),
        renderer.ConversionError("Graphviz could not lay out this graph"),
        "not a layout",
        "graph 1 2 NaN\nstop\n",
        "graph 1 2 3\nnode n0 NaN 2 1 1\nstop\n",
    ],
)
def test_cli_operational_failure_is_not_source_rejection(tmp_path, monkeypatch, failure):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        ["renderer.py", "--preserve-layout", "true", "--direction", "TB", "--timeout", "5"],
    )
    (tmp_path / "input.xml").write_text(xml(model()), encoding="utf-8")

    def fail(source, deadline):
        if isinstance(failure, Exception):
            raise failure
        return failure

    monkeypatch.setattr(renderer, "_dot", fail)
    assert renderer.main() == 3
    assert not (tmp_path / "diagram.drawio").exists()


@pytest.mark.parametrize("export", [False, True])
def test_missing_runtime_diagnostic_matches_requested_mode(tmp_path, monkeypatch, capsys, export):
    monkeypatch.chdir(tmp_path)
    argv = ["renderer.py", "--preserve-layout", "true", "--direction", "TB", "--timeout", "5"]
    if export:
        argv += ["--export-config", "export.json"]
    monkeypatch.setattr(sys, "argv", argv)
    (tmp_path / "input.xml").write_text(xml(model()), encoding="utf-8")

    def missing(source, deadline):
        raise FileNotFoundError("dot")

    monkeypatch.setattr(renderer, "_dot", missing)
    assert renderer.main() == 3
    diagnostic = capsys.readouterr().err
    assert "Python 3, Graphviz dot" in diagnostic
    assert ("export runtime" in diagnostic) is export
