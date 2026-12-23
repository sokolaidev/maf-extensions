"""Exercise guest prerequisites on an explicitly disposable Bubblewrap runtime."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import platform
import shutil
import socket
import subprocess
import sys
import zlib
from importlib.metadata import version
from importlib.resources import files
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from maf_sandbox import Sandbox, SandboxRouter, make_file_system_sink
from maf_sandbox.maf import COMPLETED_TEXT, list_no_files, make_caller_context
from maf_sandbox_bubblewrap import BubblewrapSandboxBackend, BubblewrapSandboxConfig
from maf_sandbox_diagram import make_azure_diagram_tools
from maf_sandbox_drawio import make_drawio_tools
from PIL import Image


def require(condition: bool, message: str) -> None:
    """Keep live checks active when Python assertions are disabled."""
    if not condition:
        raise ValueError(message)


def host_graphviz() -> str:
    """Verify that a working host layout engine cannot mask missing guest dependencies."""
    dot = shutil.which("dot")
    if not dot:
        raise ValueError("Install Graphviz on the outer host for the isolation control")
    version = subprocess.run([dot, "-V"], capture_output=True, text=True, timeout=5, check=True)
    layout = subprocess.run(
        [dot, "-Tplain"],
        input="digraph { a -> b }",
        capture_output=True,
        text=True,
        timeout=5,
        check=True,
    )
    require("edge a b " in layout.stdout, "Host Graphviz failed the positive control")
    return (version.stderr or version.stdout).strip()


async def check(args: argparse.Namespace) -> dict[str, Any]:
    """Restore faulted runtime files between calls; never change a serving shared runtime."""
    host_version = host_graphviz()
    root = args.disposable_runtime.resolve()
    require((root / ".maf-diagrams-qualification").is_file(), "Disposable runtime marker required")
    args.output.mkdir(parents=True, exist_ok=False)
    manifest_path = root / "opt/maf-azure-diagrams/runtime.json"
    original_manifest = manifest_path.read_bytes()
    manifest = json.loads(original_manifest)
    dot = root / "usr/bin/dot"
    font = root / manifest["font"]["file"].lstrip("/")
    icon = root / next(
        path.lstrip("/") for path in manifest["files"] if path.endswith("app-services.png")
    )
    plugin = next(
        path
        for path in root.glob("usr/lib/graphviz/libgvplugin_pango.so.*")
        if not path.is_symlink()
    )
    dependency = next(root.glob("usr/lib/python*/site-packages/diagrams/__init__.py"))
    scope = "diagrams-native-" + uuid4().hex
    backend = await BubblewrapSandboxBackend.create(
        BubblewrapSandboxConfig(
            runtime_root=root,
            state_root=args.state,
            cgroup_root=args.cgroup,
            runtime_id="diagrams-native",
        )
    )
    network_checks = 0
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]
    with socket.create_connection(("127.0.0.1", port), timeout=2):
        pass

    staged: list[str] = []

    class ObservedSandbox:
        def __init__(self, sandbox: Sandbox) -> None:
            self.sandbox = sandbox

        def __getattr__(self, name: str) -> Any:
            return getattr(self.sandbox, name)

        async def write_file(
            self, path: str, content: str | bytes, *, working_directory: str
        ) -> None:
            if path == "graph.json":
                staged.append(path)
            await self.sandbox.write_file(path, content, working_directory=working_directory)

    class Router(SandboxRouter):
        async def acquire(self, key, spec, **kwargs):
            nonlocal network_checks
            sandbox = await super().acquire(key, spec, **kwargs)
            probe = (
                "import socket,sys\n"
                "try:\n socket.create_connection(('127.0.0.1',int(sys.argv[1])),timeout=1)\n"
                "except OSError:\n print('denied')\n"
                "else:\n sys.exit(1)\n"
            )
            result = await sandbox.exec(
                ["python3", "-I", "-c", probe, str(port)], working_directory=".", timeout=3
            )
            require(
                result.exit_code == 0 and result.stdout.strip() == "denied",
                "Guest reached host loopback",
            )
            network_checks += 1
            return cast(Sandbox, ObservedSandbox(sandbox))

    router = Router([backend], min_isolation=backend.isolation)
    context = make_caller_context(list_no_files, lambda: scope, lambda: "qualification")
    graph = json.loads(
        files("maf_sandbox_diagram").joinpath("examples", "web.json").read_text("utf-8")
    )
    cases = []
    drawio_cases = []
    try:
        for case in (
            "prepared",
            "missing-dot",
            "non-executable-dot",
            "broken-dot",
            "missing-icon",
            "undecodable-icon",
            "missing-font",
            "missing-import",
            "missing-manifest",
            "corrupt-manifest",
            "empty-charset",
            "malformed-charset",
            "mismatched-charset",
            "missing-png-plugin",
            "probe-timeout",
            "probe-flood",
            "restored",
        ):
            path = {
                "missing-icon": icon,
                "undecodable-icon": icon,
                "missing-font": font,
                "missing-png-plugin": plugin,
                "missing-import": dependency,
                "missing-manifest": manifest_path,
                "corrupt-manifest": manifest_path,
                "empty-charset": manifest_path,
                "malformed-charset": manifest_path,
                "mismatched-charset": manifest_path,
            }.get(case, dot)
            require(
                path.resolve().is_relative_to(root) and not path.is_symlink(),
                "Fault target escapes disposable runtime",
            )
            data, mode = path.read_bytes(), path.stat().st_mode
            try:
                if case.startswith("missing-"):
                    path.unlink()
                    if case == "missing-dot":
                        require(host_graphviz() == host_version, "Host Graphviz changed")
                elif case == "undecodable-icon":
                    broken = bytearray(data)
                    start = broken.index(b"IDAT")
                    end = start + 4 + int.from_bytes(broken[start - 4 : start])
                    broken[start + 4] = 0
                    broken[end : end + 4] = zlib.crc32(broken[start:end]).to_bytes(4)
                    path.write_bytes(broken)
                    with Image.open(path) as picture:
                        picture.verify()
                    key = "/" + path.relative_to(root).as_posix()
                    manifest["files"][key] = hashlib.sha256(broken).hexdigest()
                    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                elif case == "corrupt-manifest":
                    path.write_bytes(b"not JSON")
                elif case.endswith("-charset"):
                    manifest["font"]["charset"] = {
                        "empty-charset": "",
                        "malformed-charset": "7e-20",
                        "mismatched-charset": "20-7e",
                    }[case]
                    path.write_text(json.dumps(manifest), encoding="utf-8")
                elif case == "non-executable-dot":
                    path.chmod(0o644)
                elif case in {"broken-dot", "probe-timeout", "probe-flood"}:
                    body = {
                        "broken-dot": "raise SystemExit(1)",
                        "probe-timeout": "import time; time.sleep(30)",
                        "probe-flood": "import sys; sys.stdout.write('x' * 100000)",
                    }[case]
                    path.write_text("#!/usr/bin/python3\n" + body + "\n", encoding="utf-8")
                    manifest["files"]["/usr/bin/dot"] = hashlib.sha256(
                        path.read_bytes()
                    ).hexdigest()
                    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                output = args.output / case
                [tool] = make_azure_diagram_tools(
                    router,
                    "designer",
                    context,
                    make_file_system_sink(output),
                    image="diagrams-native",
                    exec_timeout_seconds=6,
                )
                staged.clear()
                result = await tool.invoke(arguments={"graph": graph})
                text = [item.text or "" for item in result]
                success = case in {"prepared", "restored"}
                require(
                    (text[:2] == [COMPLETED_TEXT, "Result: created"]) == success, "\n".join(text)
                )
                require(
                    staged == (["graph.json"] if success else []),
                    f"{case}: unexpected graph staging",
                )
                if not success:
                    if case in {"missing-dot", "non-executable-dot", "broken-dot"}:
                        require(
                            "Provision these outside tool calls" in " ".join(text),
                            "Missing provisioning advice",
                        )
                    require(
                        text[0] != COMPLETED_TEXT, "Prerequisite failure became a content refusal"
                    )
                if case.endswith("-charset"):
                    require("charset" in " ".join(text), "Missing font provisioning diagnostic")
                if case == "undecodable-icon":
                    require("Catalog icon" in " ".join(text), "Failed to decode a catalog icon")
                artifact = output / "azure-diagram.png"
                require(artifact.exists() == success, "Unexpected artifact")
                require(not list(args.state.glob("*.json")), "Sandbox ownership survived the call")
                require(not list(args.cgroup.glob("maf-*")), "Guest cgroup survived the call")
                digest = None
                if success:
                    with Image.open(artifact) as picture:
                        require(
                            picture.format == "PNG"
                            and max(picture.size) <= 4096
                            and picture.width * picture.height <= 12_000_000,
                            "Expected a bounded PNG",
                        )
                        picture.verify()
                    with Image.open(artifact) as picture:
                        picture.load()
                    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
                cases.append(
                    {
                        "case": case,
                        "result": "created" if success else "incomplete",
                        "graphStaged": bool(staged),
                        "pngSha256": digest,
                        "cleanup": "complete",
                    }
                )
                if case in {
                    "prepared",
                    "missing-dot",
                    "non-executable-dot",
                    "broken-dot",
                    "missing-png-plugin",
                    "probe-timeout",
                    "probe-flood",
                    "restored",
                }:
                    drawio_output = args.output / (case + "-drawio")
                    [editable] = make_drawio_tools(
                        router,
                        "designer",
                        context,
                        make_file_system_sink(drawio_output),
                        image="diagrams-native",
                        preserve_layout=False,
                        exec_timeout_seconds=6,
                    )
                    xml = (
                        '<mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/>'
                        '<mxCell id="a" parent="1" vertex="1" value="Ready">'
                        '<mxGeometry as="geometry" width="120" height="80"/>'
                        "</mxCell></root></mxGraphModel>"
                    )
                    answer = await editable.invoke(arguments={"xml": xml})
                    if case in {"missing-dot", "non-executable-dot"}:
                        require(
                            any(
                                "Provision native Graphviz" in (item.text or "") for item in answer
                            ),
                            "Missing Graphviz provisioning diagnostic",
                        )
                    require(
                        (answer[0].text == COMPLETED_TEXT) == success,
                        f"{case}: " + "\n".join(item.text or "" for item in answer),
                    )
                    require(
                        (drawio_output / "diagram.drawio").exists() == success,
                        "Unexpected draw.io artifact",
                    )
                    require(
                        not list(args.state.glob("*.json")) and not list(args.cgroup.glob("maf-*")),
                        "Draw.io cleanup incomplete",
                    )
                    drawio_cases.append(
                        {
                            "case": case,
                            "result": "created" if success else "incomplete",
                            "cleanup": "complete",
                        }
                    )
            finally:
                path.write_bytes(data)
                path.chmod(mode)
                manifest_path.write_bytes(original_manifest)
                manifest = json.loads(original_manifest)
    finally:
        listener.close()
        purge = await router.dispose_scope(scope, "qualification")
        require(not purge.undisposed, "Scope cleanup incomplete")
    report = {
        "backend": "bubblewrap",
        "backendVersion": version("maf-sandbox-bubblewrap"),
        "hostPython": sys.version.split()[0],
        "kernel": platform.release(),
        "runtime": manifest,
        "outerHostDotPresent": True,
        "outerHostGraphviz": host_version,
        "outerHostLayout": "passed",
        "cases": cases,
        "reachableHostLoopbackControl": True,
        "guestLoopbackDeniedCalls": network_checks,
        "networkLimits": "loopback isolation only; other bypass surfaces not qualified",
        "drawioNativeFaultMatrix": drawio_cases,
        "modelSelection": "not run",
    }
    (args.output / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable-runtime", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--cgroup", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    print(json.dumps(asyncio.run(check(parser.parse_args())), indent=2))
