"""Qualify direct PNG creation through Docker, retaining artifacts and bounded runtime evidence."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import subprocess
import time
from contextlib import ExitStack
from importlib.metadata import version
from importlib.resources import files
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from maf_sandbox import (
    Isolation,
    Sandbox,
    SandboxKey,
    SandboxObserver,
    SandboxRouter,
    SandboxSpec,
    ToolCallEnded,
    make_file_system_sink,
)
from maf_sandbox.maf import COMPLETED_TEXT, list_no_files, make_caller_context
from maf_sandbox_diagram import make_azure_diagram_tools
from maf_sandbox_docker import DockerSandboxBackend, DockerSandboxConfig
from PIL import Image


def require(condition: bool, message: str) -> None:
    """Keep qualification assertions active under optimized Python."""
    if not condition:
        raise ValueError(message)


def docker(*args: str) -> str:
    """Run host-owned engine commands with a deadline."""
    return subprocess.run(
        ["docker", *args], check=True, capture_output=True, text=True, encoding="utf-8", timeout=60
    ).stdout.strip()


def owned(scope: str) -> list[str]:
    """Include stopped instances when verifying task-scoped cleanup."""
    return docker("ps", "-aq", "--filter", f"label=maf-sandbox.scope={scope}").split()


def png(path: Path) -> dict[str, Any]:
    """Read and decode retained PNG bytes after guest disposal."""
    data = path.read_bytes()
    require(0 < len(data) <= 8 * 1024 * 1024, "PNG byte budget exceeded")
    with Image.open(path) as picture:
        require(picture.format == "PNG", "Output is not PNG")
        picture.verify()
    with Image.open(path) as picture:
        picture.load()
        width, height = picture.size
        require(0 < min(width, height) <= max(width, height) <= 4096, "PNG dimensions invalid")
        require(width * height <= 12_000_000, "PNG pixel budget exceeded")
        extrema = cast(tuple[tuple[int, int], ...], picture.convert("RGB").getextrema())
        require(any(low != high for low, high in extrema), "PNG is blank")
    return {
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
        "width": width,
        "height": height,
    }


async def check(image: str, output: Path) -> dict[str, Any]:
    """Verify fixture rendering, negative network control, identity and per-call disposal."""
    output.mkdir(parents=True, exist_ok=False)
    image_id = docker("image", "inspect", image, "--format", "{{.Id}}")
    scope = "azure-diagrams-check-" + uuid4().hex
    events: list[ToolCallEnded] = []
    observations: list[dict[str, Any]] = []
    runtime: dict[str, Any] = {}
    backend = await DockerSandboxBackend.create(DockerSandboxConfig(memory="512m", cpus=1))

    class Observer(SandboxObserver):
        def tool_call_ended(self, event: ToolCallEnded) -> None:
            events.append(event)

    class Router(SandboxRouter):
        async def acquire(self, key: SandboxKey, spec: SandboxSpec, **kwargs: Any) -> Sandbox:
            sandbox = await super().acquire(key, spec, **kwargs)
            inspection = json.loads(
                await asyncio.to_thread(docker, "inspect", str(sandbox.instance_id))
            )[0]
            require(inspection["Image"] == image_id, "Runtime image identity changed")
            require(inspection["HostConfig"]["NetworkMode"] == "none", "Guest egress is not closed")
            require(
                set(inspection["NetworkSettings"]["Networks"]) <= {"none"},
                "Unexpected guest network",
            )
            identity = await sandbox.exec("id -u && id -g", working_directory="/", timeout=10)
            require(
                identity.exit_code == 0 and identity.stdout.splitlines() == ["10001", "10001"],
                "Expected Azure Diagrams guest UID and GID 10001",
            )
            observations.append(
                {"instance": str(sandbox.instance_id), "network": "none", "image": image_id}
            )
            if not runtime:
                result = await sandbox.exec(
                    [
                        "python3",
                        "-I",
                        "-c",
                        "from pathlib import Path; print(Path('/opt/maf-azure-diagrams/runtime.json').read_text())",
                    ],
                    working_directory=".",
                    timeout=10,
                )
                require(result.exit_code == 0, "Cannot read runtime manifest")
                runtime.update(json.loads(result.stdout))
            result = await sandbox.exec(
                ["python3", "-I", "-c", network_probe, address],
                working_directory=".",
                timeout=10,
            )
            require(
                result.exit_code == 0 and result.stdout.strip() == "denied",
                "Outbound TCP reached the controlled endpoint",
            )
            return sandbox

    router = Router([backend], min_isolation=Isolation.CONTAINER, observer=Observer())
    context = make_caller_context(list_no_files, lambda: scope, lambda: "diagrams")
    network_probe = (
        "import socket,sys\n"
        "try:\n s=socket.create_connection((sys.argv[1],8080),timeout=2)\n"
        "except OSError:\n print('denied')\n"
        "else:\n s.close(); print('reachable'); sys.exit(1)\n"
    )
    reports = []
    controls = ExitStack()
    try:
        network = docker("network", "create", "--internal", scope)
        controls.callback(docker, "network", "rm", network)
        endpoint = docker(
            "run",
            "-d",
            "--network",
            scope,
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            image_id,
            "python3",
            "-I",
            "-m",
            "http.server",
            "8080",
            "--directory",
            "/maf-sandbox/work",
        )
        controls.callback(docker, "rm", "-f", endpoint)
        address = json.loads(docker("inspect", endpoint))[0]["NetworkSettings"]["Networks"][scope][
            "IPAddress"
        ]
        for attempt in range(10):
            control = docker(
                "run",
                "--rm",
                "--network",
                scope,
                image_id,
                "python3",
                "-I",
                "-c",
                network_probe.replace("sys.exit(1)", "sys.exit(0)"),
                address,
            )
            if control == "reachable":
                break
            if attempt == 9:
                raise ValueError("Positive network control did not reach the endpoint")
            await asyncio.sleep(0.2)
        examples = files("maf_sandbox_diagram").joinpath("examples")
        for case in ("web", "nested", "fanout", "web-repeat", "unsupported-glyph"):
            source = "web" if case in {"web-repeat", "unsupported-glyph"} else case
            graph = json.loads(examples.joinpath(source + ".json").read_text(encoding="utf-8"))
            refused = case == "unsupported-glyph"
            if refused:
                graph["title"] = "Unsupported \U0001f984"
            destination = output / case
            [tool] = make_azure_diagram_tools(
                router,
                "diagram-check",
                context,
                make_file_system_sink(destination),
                image=image_id,
            )
            started = time.monotonic()
            reply = await tool.invoke(arguments={"graph": graph})
            text = [item.text or "" for item in reply]
            expected = "refused" if refused else "created"
            require(text[:2] == [COMPLETED_TEXT, f"Result: {expected}"], "\n".join(text))
            require(
                len(events) == len(reports) + 1 and events[-1].unclean == 0,
                "Call cleanup incomplete",
            )
            require(not owned(scope), "A guest survived its completed call")
            artifact = destination / "azure-diagram.png"
            require(artifact.exists() != refused, "Output ownership does not match the result")
            reports.append(
                {
                    "case": case,
                    "verdict": expected,
                    "seconds": time.monotonic() - started,
                    "png": None if refused else png(artifact),
                }
            )
            (output / (case + ".json")).write_text(
                json.dumps(graph, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
    finally:
        try:
            purge = await router.dispose_scope(scope, "diagrams")
            require(not purge.undisposed and not owned(scope), "Scope cleanup incomplete")
        finally:
            controls.close()
    require(
        len({item["instance"] for item in observations}) == len(observations) == len(reports),
        "Expected one distinct instance per call",
    )
    report = {
        "source": "checkout",
        "imageId": image_id,
        "docker": docker("version", "--format", "{{.Server.Version}}"),
        "packages": {
            name: version(name)
            for name in ("maf-sandbox", "maf-sandbox-docker", "maf-sandbox-diagram")
        },
        "runtime": runtime,
        "cases": reports,
        "closedNetworkInstances": len(observations),
        "positiveNetworkControl": "reachable",
        "negativeNetworkProbe": "denied",
        "guestUser": "10001:10001",
        "containersRemaining": owned(scope),
        "networksRemaining": docker("network", "ls", "-q", "--filter", f"id={network}").split(),
        "cleanup": "complete",
        "visualReview": "pending",
        "modelSelection": "not run",
        "nativeBackends": "not qualified",
    }
    require(not report["networksRemaining"], "Network cleanup incomplete")
    (output / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> None:
    """Select an existing prepared image and a new host evidence directory."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(asyncio.run(check(args.image, args.output)), indent=2))


if __name__ == "__main__":
    main()
