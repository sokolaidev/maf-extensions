"""Verify the diagram tool on an imported ACAS digest without a model."""

# /// script
# requires-python = ">=3.13,<3.15"
# dependencies = [
#   "maf-sandbox>=0.57",
#   "maf-sandbox-acas>=0.35",
#   "maf-sandbox-diagram>=0.2",
#   "azure-containerapps-sandbox",
#   "azure-core",
#   "azure-identity",
#   "pillow>=13,<14",
# ]
# ///

from __future__ import annotations

import asyncio
import json
import os
import re
import tempfile
from importlib.metadata import version
from importlib.resources import files
from pathlib import Path
from typing import Any
from uuid import uuid4

from acas_qualification import ObservedBackend, require_absent, snapshot_id
from azure.containerapps.sandbox.aio import SandboxGroupClient
from azure.identity.aio import AzureCliCredential
from check_azure_diagrams import png
from maf_sandbox import (
    Egress,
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
from maf_sandbox_acas import AcasSandboxConfig
from maf_sandbox_diagram import make_azure_diagram_tools


async def check_closed_egress(sandbox: Sandbox, group: SandboxGroupClient) -> None:
    """Require both the configured deny policy and an explicit proxy refusal."""
    policy = await group.get_sandbox_client(sandbox.instance_id).get_egress_policy()
    http = policy.http or policy
    if http.default_action != "Deny" or http.rules or http.host_rules:
        raise ValueError("Expected default-deny egress without exceptions")
    # A transport error alone would also pass on a broken network.
    command = (
        "import http.client; "
        "conn = http.client.HTTPSConnection('mcr.microsoft.com', timeout=15); "
        "conn.request('GET', '/v2/'); response = conn.getresponse(); "
        "print(response.status, bool(response.getheader('x-deny-reason')))"
    )
    probe = await sandbox.exec(
        ["python3", "-I", "-c", command],
        working_directory="/",
        timeout=30,
    )
    if probe.exit_code != 0 or probe.stdout.strip() != "403 True":
        raise ValueError("ACAS did not explicitly deny guest HTTPS")


async def qualify_snapshot(
    config: AcasSandboxConfig, client: SandboxGroupClient, image: str, identity: str
) -> None:
    """Check each rendering sandbox before reading its output after deletion."""
    scope = "diagram-qualification-" + uuid4().hex
    context = make_caller_context(list_no_files, lambda: scope, lambda: "check")
    events: list[ToolCallEnded] = []

    class Observer(SandboxObserver):
        def tool_call_ended(self, event: ToolCallEnded) -> None:
            events.append(event)

    class Router(SandboxRouter):
        async def acquire(self, key: SandboxKey, spec: SandboxSpec, **kwargs: Any) -> Sandbox:
            if spec.egress != Egress.CLOSED or spec.egress_allow:
                raise ValueError("Diagram qualification requires closed egress")
            sandbox = await super().acquire(key, spec, **kwargs)
            user = await sandbox.exec("id -u && id -g", working_directory="/", timeout=15)
            if user.exit_code or user.stdout.splitlines() != ["10001", "10001"]:
                raise ValueError("Expected diagram UID/GID 10001")
            await check_closed_egress(sandbox, client)
            return sandbox

    backend = ObservedBackend(config, image, identity)
    router = Router([backend], min_isolation=Isolation.MICROVM, observer=Observer())
    examples = files("maf_sandbox_diagram").joinpath("examples")
    verified = 0
    try:
        for case in ("web", "nested", "fanout"):
            graph = json.loads(examples.joinpath(case + ".json").read_text("utf-8"))
            with tempfile.TemporaryDirectory() as output:
                [tool] = make_azure_diagram_tools(
                    router, "designer", context, make_file_system_sink(Path(output)), image=image
                )
                result = await tool.invoke(arguments={"graph": graph})
                if (
                    [item.text for item in result[:2]] != [COMPLETED_TEXT, "Result: created"]
                    or len(events) != verified + 1
                    or events[-1].failure is not None
                    or events[-1].unclean
                    or len(backend.observed) != verified + 1
                    or backend.observed[-1] in backend.observed[:-1]
                ):
                    raise ValueError(f"{case}: expected one clean diagram call in a fresh sandbox")
                await require_absent(client, backend.observed[verified:])
                verified += 1
                artifact = png(Path(output) / "azure-diagram.png")
                print(json.dumps({"case": case, "png": artifact, "disposed": True}))
    finally:
        try:
            purge = await router.dispose_scope(scope, "check")
            if backend.observed[verified:]:
                await require_absent(client, backend.observed[verified:])
            if purge.undisposed is not None or purge.disposed:
                raise ValueError("ACAS per-call cleanup failed")
        finally:
            await backend.aclose()


async def qualify() -> None:
    """Verify an existing pin without importing or changing any disk images."""
    image = os.environ["MAF_ACAS_DIAGRAM_IMAGE"]
    if not re.fullmatch(
        r"ghcr\.io/sokolaidev/maf-extensions/azure-diagrams@sha256:[0-9a-f]{64}", image
    ):
        raise ValueError("Expected the published Azure Diagrams registry digest")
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
        identity = await snapshot_id(client, image)
        if not identity:
            raise ValueError("Run Publish ACAS image for azure-diagrams on main")
        print(f"Checking {image}")
        await qualify_snapshot(config, client, image, identity)
        if await snapshot_id(client, image) != identity:
            raise ValueError("ACAS snapshot changed during validation")


if __name__ == "__main__":
    packages = (
        "maf-sandbox",
        "maf-sandbox-acas",
        "maf-sandbox-diagram",
        "azure-containerapps-sandbox",
    )
    print("[measured] installed: " + ", ".join(f"{name} {version(name)}" for name in packages))
    asyncio.run(qualify())
