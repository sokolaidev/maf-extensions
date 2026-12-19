"""Fixed POSIX guest program; never execute model-supplied Python or DOT."""

from __future__ import annotations

import argparse
import hashlib
import html
import importlib
import importlib.metadata
import json
import math
import os
import re
import runpy
import shutil
import signal
import subprocess
import sys
import threading
import time
from contextlib import suppress
from pathlib import Path
from typing import Any

_CONTRACT = runpy.run_path(str(Path(__file__).with_name("_graph.py")))
_MANIFEST = Path("/opt/maf-azure-diagrams/runtime.json")
_MAX_CAPTURE = 1024 * 1024
_PACKAGES = ("diagrams", "graphviz", "pillow")


class RuntimeFailure(RuntimeError):
    """The provisioned guest cannot faithfully render the requested graph."""


def _run(command: list[str], deadline: float, limit: int = _MAX_CAPTURE) -> str:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise RuntimeFailure("Graphviz deadline expired")
    with subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True
    ) as process:
        assert process.stdout is not None and process.stderr is not None
        buffers = [bytearray(), bytearray()]
        overflow = threading.Event()

        def terminate() -> None:
            # The process group can exit between draining a pipe and cleanup.
            with suppress(ProcessLookupError):
                getattr(os, "killpg")(process.pid, getattr(signal, "SIGKILL"))

        def drain(stream: Any, buffer: bytearray) -> None:
            while chunk := stream.read(4096):
                available = limit - len(buffer)
                buffer.extend(chunk[:available])
                if len(chunk) > available:
                    overflow.set()
                    terminate()
                    break

        threads = [
            threading.Thread(target=drain, args=(stream, buffer), daemon=True)
            for stream, buffer in zip((process.stdout, process.stderr), buffers, strict=True)
        ]
        for thread in threads:
            thread.start()
        try:
            process.wait(timeout=remaining)
        except subprocess.TimeoutExpired as exc:
            terminate()
            process.wait()
            raise RuntimeFailure("Graphviz deadline expired") from exc
        finally:
            terminate()
            for thread in threads:
                thread.join(timeout=1)
        if overflow.is_set() or any(thread.is_alive() for thread in threads):
            raise RuntimeFailure("Graphviz diagnostics exceeded their capture budget")
        stdout, stderr = (buffer.decode("utf-8", errors="replace") for buffer in buffers)
        if process.returncode != 0:
            raise RuntimeFailure(f"Graphviz failed: {stderr[:1000]}")
        if command[1:] == ["-V"]:
            return (stdout + stderr).strip()
        if stderr.strip():
            raise RuntimeFailure(f"Graphviz reported incomplete rendering: {stderr[:1000]}")
        return stdout


def _sha(path: Path) -> str:
    if not path.is_file() or path.stat().st_size > 32 * 1024 * 1024:
        raise RuntimeFailure("A required runtime asset is missing or oversized")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _classes() -> dict[str, Any]:
    if importlib.metadata.version("diagrams") != _CONTRACT["DIAGRAMS_VERSION"]:
        raise RuntimeFailure("Provision diagrams==" + _CONTRACT["DIAGRAMS_VERSION"])
    return {
        identifier: getattr(importlib.import_module(f"diagrams.azure.{module}"), name)
        for identifier, (module, name) in _CONTRACT["CATALOG"].items()
    }


def _resource_root() -> Path:
    diagrams = importlib.import_module("diagrams")
    if diagrams.__file__ is None:
        raise RuntimeFailure("The diagrams distribution has no installed resource directory")
    return Path(diagrams.__file__).resolve().parent.parent


def _assets(classes: dict[str, Any]) -> list[Path]:
    root = _resource_root()
    assets = [root / cls._icon_dir / cls._icon for cls in classes.values()]
    image = importlib.import_module("PIL.Image")
    for path in assets:
        try:
            with image.open(path) as icon:
                if icon.format != "PNG" or max(icon.size) > 1024 or icon.is_animated:
                    raise RuntimeFailure("Catalog icon must be a static, bounded PNG")
                icon.verify()
            # PNG chunk checksums alone do not establish that the pixels decode.
            with image.open(path) as icon:
                icon.load()
        except (OSError, SyntaxError, ValueError) as exc:
            raise RuntimeFailure(f"Catalog icon could not be decoded: {path.name}") from exc
    return assets


def _coverage(charset: object) -> list[tuple[int, int]]:
    if not isinstance(charset, str) or not charset.strip():
        raise RuntimeFailure("The font charset is empty or missing")
    ranges: list[tuple[int, int]] = []
    for entry in charset.split():
        if not re.fullmatch(r"[0-9a-fA-F]{1,6}(-[0-9a-fA-F]{1,6})?", entry):
            raise RuntimeFailure("Invalid Fontconfig charset entry")
        first, _, last = entry.partition("-")
        low, high = int(first, 16), int(last or first, 16)
        if low > high or high > 0x10FFFF or (ranges and low <= ranges[-1][1]):
            raise RuntimeFailure("Invalid Fontconfig charset range")
        ranges.append((low, high))
    return ranges


def prepare_manifest(destination: Path = _MANIFEST) -> None:
    """Record provisioned dependencies and assets during image/native-runtime preparation."""
    classes = _classes()
    deadline = time.monotonic() + 30
    dot = shutil.which("dot")
    if dot is None:
        raise RuntimeFailure("Install native Graphviz in this runtime")
    font = _run(["fc-match", "--format", "%{file}", "DejaVu Sans"], deadline).strip()
    family = _run(["fc-query", "--format", "%{family}", font], deadline).strip()
    if "DejaVu Sans" not in family:
        raise RuntimeFailure("Provision the DejaVu Sans font")
    charset = _run(["fc-query", "--format", "%{charset}", font], deadline).strip()
    _coverage(charset)
    assets = [*_assets(classes), Path(font), Path(dot)]
    manifest = {
        "schema": 1,
        "python": sys.version.split()[0],
        "packages": {
            distribution.metadata["Name"]: distribution.version
            for distribution in importlib.metadata.distributions()
        },
        "graphviz": _run([dot, "-V"], deadline, 4096),
        "files": {str(path.resolve()): _sha(path) for path in assets},
        "font": {"file": font, "family": "DejaVu Sans", "charset": charset},
    }
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(manifest, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def _runtime(deadline: float) -> tuple[dict[str, Any], dict[str, Any], list[tuple[int, int]]]:
    if _MANIFEST.stat().st_size > 64 * 1024:
        raise RuntimeFailure("Runtime manifest exceeds its limit")
    manifest = json.loads(_MANIFEST.read_text(encoding="utf-8"))
    if manifest["schema"] != 1 or manifest["python"] != sys.version.split()[0]:
        raise RuntimeFailure("Re-prepare the runtime manifest after changing Python")
    if not set(_PACKAGES) <= {name.lower() for name in manifest["packages"]}:
        raise RuntimeFailure("Runtime manifest omits renderer dependencies")
    for name in manifest["packages"]:
        if importlib.metadata.version(name) != manifest["packages"][name]:
            raise RuntimeFailure("Re-prepare the runtime after changing Python dependencies")
    classes = _classes()
    dot = shutil.which("dot")
    if dot is None:
        raise RuntimeFailure("Native Graphviz dot is absent from the sandbox PATH")
    required = [*_assets(classes), Path(manifest["font"]["file"]), Path(dot)]
    for path in required:
        if _sha(path) != manifest["files"].get(str(path.resolve())):
            raise RuntimeFailure("Runtime asset differs from the prepared manifest")
    font = manifest["font"]
    if font.get("family") != "DejaVu Sans":
        raise RuntimeFailure("Provision the DejaVu Sans font")
    coverage = _coverage(font.get("charset"))
    actual = _run(["fc-query", "--format", "%{charset}", font["file"]], deadline)
    if coverage != _coverage(actual):
        raise RuntimeFailure("Font charset differs from the prepared runtime")
    return manifest, classes, coverage


def _png(path: Path) -> tuple[int, int]:
    if not path.is_file() or not 0 < path.stat().st_size <= _CONTRACT["MAX_OUTPUT_BYTES"]:
        raise RuntimeFailure("PNG is missing or exceeds the 8 MiB limit")
    image = importlib.import_module("PIL.Image")
    with image.open(path) as picture:
        width, height = picture.size
        if (
            picture.format != "PNG"
            or min(width, height) < 1
            or max(width, height) > _CONTRACT["MAX_AXIS"]
            or width * height > _CONTRACT["MAX_PIXELS"]
        ):
            raise _CONTRACT["GraphError"]("PNG exceeds the 4096-axis or 12-megapixel limit")
        picture.verify()
    with image.open(path) as picture:
        picture.load()
        if all(low == high for low, high in picture.convert("RGB").getextrema()):
            raise RuntimeFailure("Graphviz produced a blank PNG")
    return width, height


def _check_glyphs(graph: dict[str, Any], ranges: list[tuple[int, int]]) -> None:
    labels = [graph["title"], *(node["label"] for node in graph["nodes"])]
    labels.extend(group["label"] for group in graph.get("groups", []))
    labels.extend(edge["label"] for edge in graph["edges"] if "label" in edge)
    for character in set("".join(labels)) - {"\n"}:
        code = ord(character)
        if not any(low <= code <= high for low, high in ranges):
            raise _CONTRACT["GraphError"](f"The provisioned font lacks U+{code:04X}")


def _node_label(value: str, icon: Path) -> str:
    # Separate table rows reserve label space without stretching or covering the service icon.
    text = "<BR/>".join(html.escape(line.replace("\\", "\\\\")) for line in value.split("\n"))
    return (
        '< <TABLE BORDER="0" CELLBORDER="0" CELLSPACING="0" CELLPADDING="6">'
        f"<TR><TD>{text}</TD></TR>"
        '<TR><TD FIXEDSIZE="TRUE" WIDTH="100" HEIGHT="100">'
        f'<IMG SRC="{html.escape(str(icon), quote=True)}" SCALE="TRUE"/>'
        "</TD></TR></TABLE> >"
    )


def _source(graph: dict[str, Any], classes: dict[str, Any], direction: str) -> str:
    diagrams = importlib.import_module("diagrams")
    graphviz = importlib.import_module("graphviz")
    resource_root = _resource_root()

    def label(value: str) -> Any:
        # Literal labels must never become HTML labels, escapes or image/resource attributes.
        return graphviz.escape(value)

    diagram = diagrams.Diagram(
        "architecture",
        filename="render",
        show=False,
        outformat="png",
        direction=direction,
        graph_attr={
            "label": label(graph["title"]),
            "fontname": "DejaVu Sans",
            "fontsize": "16",
            "bgcolor": "white",
            "pad": "0.5",
            "nodesep": "0.9",
            "ranksep": "1.1",
            "splines": "spline",
            "dpi": "144",
        },
        node_attr={"fontname": "DejaVu Sans", "fontsize": "11", "labelloc": "t"},
        edge_attr={"color": "#526779"},
    )
    nodes: dict[str, Any] = {}
    diagrams.setdiagram(diagram)
    try:

        def populate(parent: str | None) -> None:
            for node in graph["nodes"]:
                if node.get("group") == parent:
                    service = classes[node["service"]]
                    icon = resource_root / service._icon_dir / service._icon
                    nodes[node["id"]] = service(
                        _node_label(node["label"], icon),
                        nodeid="node_" + node["id"],
                        image="",
                        fixedsize="false",
                        width="0",
                        height="0",
                    )
            for group in graph.get("groups", []):
                if group.get("parent") == parent:
                    with diagrams.Cluster(
                        "group_" + group["id"],
                        direction=direction,
                        graph_attr={
                            "label": label(group["label"]),
                            "fontname": "DejaVu Sans",
                            "fontsize": "13",
                            "margin": "30",
                        },
                    ):
                        populate(group["id"])

        populate(None)
        for edge in graph["edges"]:
            diagram.connect(
                nodes[edge["source"]],
                nodes[edge["target"]],
                diagrams.Edge(
                    forward=True,
                    fontname="DejaVu Sans",
                    fontsize="10",
                    label=label(edge.get("label", "")),
                    style=edge.get("style", "solid"),
                ),
            )
        return str(diagram.dot.source)
    finally:
        diagrams.setcluster(None)
        diagrams.setdiagram(None)


def render(graph: dict[str, Any], classes: dict[str, Any], direction: str, deadline: float) -> None:
    """Use actual Diagrams objects and supervise native Graphviz's layout and PNG render."""
    Path("graph.dot").write_text(_source(graph, classes, direction), encoding="utf-8")
    plain = _run(["dot", "-Tplain", "graph.dot"], deadline)
    header = plain.splitlines()[0].split()
    if len(header) != 4 or header[0] != "graph":
        raise RuntimeFailure("Graphviz did not return layout dimensions")
    width, height = (float(value) for value in header[2:])
    # Include the configured half-inch padding on each side before raster allocation.
    if any(not math.isfinite(value) or value <= 0 for value in (width, height)):
        raise RuntimeFailure("Graphviz returned invalid dimensions")
    if max(width + 1, height + 1) * 144 > _CONTRACT["MAX_AXIS"] or (
        (width + 1) * (height + 1) * 144**2 > _CONTRACT["MAX_PIXELS"]
    ):
        raise _CONTRACT["GraphError"]("Split this graph: its layout exceeds the PNG size budget")
    _run(["dot", "-Tpng", "graph.dot", "-o", "render.png"], deadline, 4096)
    _png(Path("render.png"))


def main() -> int:
    """Probe prerequisites or render fixed call-local graph data, with bounded diagnostics."""
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=("probe", "render"))
    parser.add_argument("--direction", choices=("TB", "LR"), default="LR")
    parser.add_argument("--timeout", type=float, required=True)
    args = parser.parse_args()
    try:
        if not math.isfinite(args.timeout) or not 0 < args.timeout <= 300:
            raise RuntimeFailure("Invalid execution deadline")
        resource = importlib.import_module("resource")
        resource.setrlimit(resource.RLIMIT_FSIZE, (_CONTRACT["MAX_OUTPUT_BYTES"],) * 2)
        # Fontconfig must remain writable when the prepared root filesystem is read-only.
        cache = Path.cwd() / ".cache"
        cache.mkdir(exist_ok=True)
        os.environ["XDG_CACHE_HOME"] = str(cache)
        deadline = time.monotonic() + args.timeout
        manifest, classes, coverage = _runtime(deadline)
        if args.phase == "probe":
            if _run(["dot", "-V"], deadline, 4096) != manifest["graphviz"]:
                raise RuntimeFailure("Graphviz version differs from the prepared runtime")
            font = _run(["fc-match", "--format", "%{file}", "DejaVu Sans"], deadline).strip()
            if font != manifest["font"]["file"]:
                raise RuntimeFailure("DejaVu Sans resolves differently from the prepared runtime")
            graph = {
                "version": 1,
                "title": "Runtime probe",
                "nodes": [{"id": "probe", "service": "app-service", "label": "Ready"}],
                "edges": [],
            }
            render(graph, classes, "LR", deadline)
            for name in ("render.png", "graph.dot"):
                Path(name).unlink()
            print("Diagrams and native Graphviz PNG prerequisites verified")
        else:
            with Path("graph.json").open("rb") as source:
                data = source.read(_CONTRACT["MAX_INPUT_BYTES"] + 1)
            if len(data) > _CONTRACT["MAX_INPUT_BYTES"]:
                raise _CONTRACT["GraphError"]("Graph exceeds the input limit")
            graph = _CONTRACT["validate_graph"](json.loads(data))
            _check_glyphs(graph, coverage)
            render(graph, classes, args.direction, deadline)
            os.replace("render.png", "azure-diagram.png")
    except _CONTRACT["GraphError"] as exc:
        print(str(exc)[:2000], file=sys.stderr)
        return 2 if args.phase == "render" else 3
    except Exception as exc:  # noqa: BLE001
        print(f"Prepared Diagrams/Graphviz runtime failed: {exc}"[:2000], file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
