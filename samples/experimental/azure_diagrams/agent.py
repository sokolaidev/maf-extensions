"""Render a packaged Azure graph through Docker, ACAS or Bubblewrap without a model."""

# /// script
# requires-python = ">=3.13,<3.15"
# dependencies = [
#   "maf-sandbox>=0.57",
#   "maf-sandbox-acas>=0.35",
#   "maf-sandbox-bubblewrap>=0.8; sys_platform == 'linux'",
#   "maf-sandbox-diagram>=0.2",
#   "maf-sandbox-docker>=0.33",
#   "pillow>=13,<14",
# ]
# ///

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from contextlib import AsyncExitStack
from importlib.metadata import version
from importlib.resources import files
from io import BytesIO
from pathlib import Path
from uuid import uuid4

from maf_sandbox import (
    Egress,
    Isolation,
    SandboxBackend,
    SandboxDisposed,
    SandboxObserver,
    SandboxRouter,
    ToolCallEnded,
    make_file_system_sink,
)
from maf_sandbox.maf import COMPLETED_TEXT, list_no_files, make_caller_context
from maf_sandbox_diagram import azure_diagram_sandbox_spec, make_azure_diagram_tools
from PIL import Image

ACAS_SETTINGS = (
    "ACAS_SANDBOX_ENDPOINT",
    "ACAS_SANDBOX_SUBSCRIPTION_ID",
    "ACAS_SANDBOX_RESOURCE_GROUP",
    "ACAS_SANDBOX_GROUP",
)


class RenderObserver(SandboxObserver):
    """Distinguish per-call disposal from a later scope purge."""

    def __init__(self) -> None:
        self.calls: list[ToolCallEnded] = []
        self.disposals: list[SandboxDisposed] = []

    def sandbox_disposed(self, event: SandboxDisposed) -> None:
        self.disposals.append(event)

    def tool_call_ended(self, event: ToolCallEnded) -> None:
        self.calls.append(event)

    def clean_call(self) -> str:
        """Return the call ID only after the backend reported its sandbox gone."""
        if len(self.calls) != 1:
            raise RuntimeError("Expected one diagram call")
        [call] = self.calls
        disposed = [event for event in self.disposals if event.call == call.call]
        if (
            call.failure is not None
            or call.unclean
            or len(disposed) != 1
            or disposed[0].outcome != "gone"
            or disposed[0].failure is not None
            or disposed[0].key.call_id != call.call
            or call.keys != (disposed[0].key,)
        ):
            raise RuntimeError("Diagram call or per-call disposal was incomplete")
        return call.call


async def make_backend(args: argparse.Namespace, cleanup: AsyncExitStack) -> SandboxBackend:
    """Open only the requested backend and keep ACAS clients alive through scope cleanup."""
    if args.backend == "docker":
        from maf_sandbox_docker import DockerSandboxBackend, DockerSandboxConfig

        return await DockerSandboxBackend.create(DockerSandboxConfig(memory="512m", cpus=1))
    if args.backend == "acas":
        from maf_sandbox_acas import AcasSandboxBackend, AcasSandboxConfig

        missing = [key for key in ACAS_SETTINGS if not os.getenv(key, "").strip()]
        if missing:
            raise ValueError("Missing ACAS settings: " + ", ".join(missing))
        backend = AcasSandboxBackend(
            AcasSandboxConfig(
                endpoint=os.environ["ACAS_SANDBOX_ENDPOINT"],
                subscription_id=os.environ["ACAS_SANDBOX_SUBSCRIPTION_ID"],
                resource_group=os.environ["ACAS_SANDBOX_RESOURCE_GROUP"],
                sandbox_group=os.environ["ACAS_SANDBOX_GROUP"],
                registry=os.getenv("ACAS_SANDBOX_REGISTRY", ""),
            )
        )
        cleanup.push_async_callback(backend.aclose)
        return backend

    from maf_sandbox_bubblewrap import BubblewrapSandboxBackend, BubblewrapSandboxConfig

    return await BubblewrapSandboxBackend.create(
        BubblewrapSandboxConfig(
            runtime_root=args.runtime,
            state_root=args.state,
            cgroup_root=args.cgroup,
            runtime_id=args.image,
        )
    )


async def run(args: argparse.Namespace) -> None:
    """Keep runtime selection and destination under host control, then read the saved artifact."""
    spec = azure_diagram_sandbox_spec(args.image)
    if spec.egress != Egress.CLOSED or spec.egress_allow:
        raise RuntimeError("This sample requires closed guest egress")
    scope = "azure-diagrams-sample-" + uuid4().hex
    output = args.output.resolve() / scope
    context = make_caller_context(list_no_files, lambda: scope, lambda: "sample")
    graph = json.loads(
        files("maf_sandbox_diagram")
        .joinpath("examples", args.fixture + ".json")
        .read_text(encoding="utf-8")
    )
    observer = RenderObserver()
    floor = Isolation.MICROVM if args.backend == "acas" else Isolation.CONTAINER
    async with AsyncExitStack() as cleanup:
        backend = await make_backend(args, cleanup)
        router = SandboxRouter([backend], min_isolation=floor, observer=observer)
        async with router.scope(scope, "sample") as disposal:
            [tool] = make_azure_diagram_tools(
                router, "designer", context, make_file_system_sink(output), image=args.image
            )
            result = await tool.invoke(arguments={"graph": graph})
            if [item.text for item in result[:2]] != [COMPLETED_TEXT, "Result: created"]:
                raise RuntimeError("\n".join(item.text or "" for item in result))
            call = observer.clean_call()
        if disposal.undisposed is not None:
            raise RuntimeError("Sandbox cleanup incomplete")

    path = output / "azure-diagram.png"
    data = path.read_bytes()
    with Image.open(BytesIO(data), formats=["PNG"]) as picture:
        if max(picture.size) > 4096 or picture.width * picture.height > 12_000_000:
            raise ValueError("Expected a bounded PNG")
        width, height = picture.size
        picture.verify()
    with Image.open(BytesIO(data), formats=["PNG"]) as picture:
        picture.load()
    print(
        json.dumps(
            {
                "backend": args.backend,
                "packages": {
                    name: version(name)
                    for name in (
                        "maf-sandbox",
                        "maf-sandbox-diagram",
                        f"maf-sandbox-{args.backend}",
                    )
                },
                "fixture": args.fixture,
                "call": call,
                "disposal": "gone",
                "artifact": str(path),
                "sha256": hashlib.sha256(data).hexdigest(),
                "bytes": len(data),
                "width": width,
                "height": height,
                "readAfterDisposal": True,
            },
            indent=2,
        )
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Validate the backend's runtime settings before starting a sandbox."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", choices=("docker", "acas", "bubblewrap"), default="docker")
    parser.add_argument("--image", required=True, help="Prepared image or native runtime ID")
    parser.add_argument("--output", type=Path, default=Path("out/azure-diagrams-sample"))
    parser.add_argument("--fixture", choices=("web", "nested", "fanout"), default="web")
    parser.add_argument("--runtime", type=Path)
    parser.add_argument("--state", type=Path)
    parser.add_argument("--cgroup", type=Path)
    options = parser.parse_args(argv)
    if options.backend == "bubblewrap" and not all(
        (options.runtime, options.state, options.cgroup)
    ):
        parser.error("Bubblewrap requires --runtime, --state and --cgroup")
    if options.backend == "acas" and ":" not in options.image.rsplit("/", 1)[-1]:
        parser.error("ACAS requires an imported image reference with a tag or digest")
    return options


if __name__ == "__main__":
    asyncio.run(run(parse_args()))
