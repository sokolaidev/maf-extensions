"""Render a packaged graph through the unreleased kind without model credentials."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from importlib.resources import files
from pathlib import Path
from uuid import uuid4

from maf_sandbox import SandboxRouter, make_file_system_sink
from maf_sandbox.maf import COMPLETED_TEXT, list_no_files, make_caller_context
from maf_sandbox_azure_diagrams import make_azure_diagram_tools
from PIL import Image


async def run(args: argparse.Namespace) -> None:
    """Keep runtime selection and destination under host control, then read the saved artifact."""
    if args.backend == "docker":
        from maf_sandbox_docker import DockerSandboxBackend, DockerSandboxConfig

        backend = await DockerSandboxBackend.create(DockerSandboxConfig())
    else:
        from maf_sandbox_bubblewrap import BubblewrapSandboxBackend, BubblewrapSandboxConfig

        backend = await BubblewrapSandboxBackend.create(
            BubblewrapSandboxConfig(
                runtime_root=args.runtime,
                state_root=args.state,
                cgroup_root=args.cgroup,
                runtime_id=args.image,
            )
        )
    router = SandboxRouter([backend], min_isolation=backend.isolation)
    scope = "azure-diagrams-sample-" + uuid4().hex
    output = args.output.resolve() / scope
    context = make_caller_context(list_no_files, lambda: scope, lambda: "sample")
    graph = json.loads(
        files("maf_sandbox_azure_diagrams")
        .joinpath("examples", args.fixture + ".json")
        .read_text(encoding="utf-8")
    )
    try:
        [tool] = make_azure_diagram_tools(
            router,
            "designer",
            context,
            make_file_system_sink(output),
            image=args.image,
        )
        result = await tool.invoke(arguments={"graph": graph})
        if [item.text for item in result[:2]] != [COMPLETED_TEXT, "Result: created"]:
            raise RuntimeError("\n".join(item.text or "" for item in result))
    finally:
        purge = await router.dispose_scope(scope, "sample")
        if purge.undisposed:
            raise RuntimeError("Sandbox cleanup incomplete")
    path = output / "azure-diagram.png"
    with Image.open(path) as picture:
        if (
            picture.format != "PNG"
            or max(picture.size) > 4096
            or picture.width * picture.height > 12_000_000
        ):
            raise ValueError("Expected a bounded PNG")
        picture.verify()
    with Image.open(path) as picture:
        picture.load()
    print(
        json.dumps(
            {
                "artifact": str(path),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "bytes": path.stat().st_size,
                "readAfterDisposal": True,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", choices=("docker", "bubblewrap"), default="docker")
    parser.add_argument("--image", required=True, help="Prepared image or native runtime ID")
    parser.add_argument("--output", type=Path, default=Path("out/azure-diagrams-sample"))
    parser.add_argument("--fixture", choices=("web", "nested", "fanout"), default="web")
    parser.add_argument("--runtime", type=Path)
    parser.add_argument("--state", type=Path)
    parser.add_argument("--cgroup", type=Path)
    options = parser.parse_args()
    if options.backend == "bubblewrap" and not all(
        (options.runtime, options.state, options.cgroup)
    ):
        parser.error("Bubblewrap requires --runtime, --state and --cgroup")
    asyncio.run(run(options))
