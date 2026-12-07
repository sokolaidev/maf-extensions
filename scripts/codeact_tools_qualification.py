"""Exercise the CodeAct tools profile through Docker or a digest imported into ACAS."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any, cast
from uuid import uuid4

from container_release import require_digest
from maf_sandbox import (
    CallerContext,
    Egress,
    Sandbox,
    SandboxBackend,
    SandboxKey,
    SandboxRouter,
    SandboxSpec,
    make_file_system_sink,
)
from maf_sandbox.maf import COMPLETED_TEXT
from maf_sandbox.testing import InMemoryStore
from maf_sandbox_codeact import CodeactOutputs, make_codeact_tools

if TYPE_CHECKING:
    from agent_framework import AgentFileStore

PROGRAM = """\
import os
import subprocess
from pathlib import Path

def read(*argv):
    return subprocess.run(argv, check=True, capture_output=True, text=True, timeout=30).stdout.strip()

if os.geteuid() != 0:
    raise RuntimeError("ACAS file output needs the root image user")
read("nohup", "sh", "-c", "exit 0")
values = [
    read("bash", "-ec", "jq -er .value fixture.json"),
    read("jq", "-er", ".value", "fixture.json"),
    read("pwsh", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command",
         "(Get-Content -Raw -LiteralPath fixture.json | ConvertFrom-Json).value"),
]
Path("result.txt").write_bytes("\\n".join(values).encode())
"""


async def exercise(
    backend: SandboxBackend,
    image: str,
    scope: str,
    instances: list[str],
    *,
    disk_image: str | None = None,
) -> dict[str, Any]:
    """Run one tool call and verify the bytes delivered by its declared output sink."""

    class Router(SandboxRouter):
        async def acquire(self, key: SandboxKey, spec: SandboxSpec, **kwargs: Any) -> Sandbox:
            if spec.egress != Egress.CLOSED:
                raise ValueError("CodeAct qualification requires closed egress")
            sandbox = await super().acquire(key, spec, **kwargs)
            instances.append(sandbox.instance_id)
            return sandbox

    router = Router([backend], min_isolation=backend.isolation)
    context = CallerContext(
        current_scope=lambda: scope, current_thread_id=lambda: "test", list_files=InMemoryStore.list
    )
    value = uuid4().hex
    store = InMemoryStore({"fixture.json": json.dumps({"value": value})})
    with TemporaryDirectory() as temporary:
        output = Path(temporary)
        try:
            [tool] = make_codeact_tools(
                router,
                "tools-test",
                context,
                image=image,
                image_id=disk_image,
                file_store=cast("AgentFileStore", store),
                output_sink=make_file_system_sink(output),
                outputs=CodeactOutputs.DECLARED,
            )
            result = await tool.func(code=PROGRAM, files=["fixture.json"], outputs=["result.txt"])
            texts = [item.text for item in result]
            if texts[:2] != [COMPLETED_TEXT, "Result: ok"]:
                raise ValueError(f"CodeAct tool failed: {texts}")
            received = (output / "result.txt").read_bytes()
            if received != "\n".join([value] * 3).encode():
                raise ValueError("Declared output differs from the staged fixture")
            if len(instances) != 1:
                raise ValueError("Expected one acquired CodeAct sandbox")
            return {"output": "result.txt", "sha256": hashlib.sha256(received).hexdigest()}
        finally:
            purge = await router.dispose_scope(scope, "test")
            if purge.undisposed is not None:
                raise ValueError(f"CodeAct scope cleanup failed: {purge.undisposed}")


async def check_docker(image_id: str) -> dict[str, Any]:
    """Qualify the immutable local image and check for surviving containers."""
    from maf_sandbox_docker import DockerSandboxBackend, DockerSandboxConfig

    require_digest(image_id)
    backend = await DockerSandboxBackend.create(DockerSandboxConfig(memory="1g", cpus=2))
    scope = "codeact-tools-" + uuid4().hex
    instances: list[str] = []
    result = await exercise(backend, image_id, scope, instances)
    remaining = subprocess.check_output(
        ["docker", "ps", "-aq", "--filter", f"label=maf-sandbox.scope={scope}"],
        text=True,
        timeout=30,
    ).split()
    if remaining:
        raise ValueError("CodeAct containers remain after disposal")
    return {"instance": instances[0], **result, "containersRemaining": remaining}


def require_codeact_digest(reference: str) -> None:
    """Require the full CodeAct registry digest for ACAS import and qualification."""
    if not re.fullmatch(
        r"ghcr\.io/sokolaidev/maf-extensions/codeact-tools@sha256:[0-9a-f]{64}", reference
    ):
        raise ValueError("Expected a codeact-tools registry digest")


async def check_acas(reference: str) -> dict[str, Any]:
    """Qualify the exact registry digest mapped to a disk image in the configured group."""
    from acas_qualification import require_absent
    from azure.containerapps.sandbox.aio import SandboxGroupClient
    from azure.identity.aio import AzureCliCredential
    from maf_sandbox_acas import AcasSandboxBackend, AcasSandboxConfig, resolve_disk_image_id

    require_codeact_digest(reference)
    config = AcasSandboxConfig(
        endpoint=os.environ["ACAS_SANDBOX_ENDPOINT"],
        subscription_id=os.environ["ACAS_SANDBOX_SUBSCRIPTION_ID"],
        resource_group=os.environ["ACAS_SANDBOX_RESOURCE_GROUP"],
        sandbox_group=os.environ["ACAS_SANDBOX_GROUP"],
    )
    async with (
        AzureCliCredential() as credential,
        SandboxGroupClient(
            endpoint=config.endpoint,
            subscription_id=config.subscription_id,
            resource_group=config.resource_group,
            sandbox_group=config.sandbox_group,
            credential=credential,
        ) as client,
    ):
        disk_image = await resolve_disk_image_id(client, None, reference)
        backend = AcasSandboxBackend(config)
        instances: list[str] = []
        try:
            result = await exercise(
                backend, reference, "codeact-tools-" + uuid4().hex, instances, disk_image=disk_image
            )
        finally:
            try:
                if instances:
                    await require_absent(client, instances)
            finally:
                await backend.aclose()
    return {
        "image": reference,
        "diskImage": disk_image,
        "instance": instances[0],
        **result,
        "sandboxesRemaining": [],
    }


def main() -> None:
    """Write the successful backend qualification for the selected image."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", choices=("docker", "acas"), required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    check = check_docker if args.backend == "docker" else check_acas
    report = asyncio.run(check(args.image))
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
