"""Pin snapshots and confirm physical cleanup in live ACAS qualification."""

import asyncio
from dataclasses import replace
from typing import Any

from azure.containerapps.sandbox.aio import SandboxGroupClient
from azure.core.exceptions import ResourceNotFoundError
from maf_sandbox import SandboxKey, SandboxSpec
from maf_sandbox_acas import AcasSandboxBackend, AcasSandboxConfig, disk_image_base


async def require_absent(client: Any, identities: list[str]) -> None:
    """Only a service 404 establishes deletion; authorization and transport errors fail."""
    if not identities:
        raise ValueError("No acquired sandbox was observed")
    for identity in identities:
        for attempt in range(12):
            try:
                await client.get_sandbox_client(identity).get()
            except ResourceNotFoundError:
                break
            if attempt == 11:
                raise ValueError("An acquired sandbox remains after disposal")
            await asyncio.sleep(5)


async def snapshot_id(client: SandboxGroupClient, image: str) -> str | None:
    """Reject ambiguous snapshots even when one has no identifier."""
    matches = [
        item.id async for item in client.list_disk_images() if disk_image_base(item) == image
    ]
    if not matches:
        return None
    if len(matches) != 1 or not matches[0]:
        raise ValueError("ACAS digest has no unique snapshot ID")
    return matches[0]


class ObservedBackend(AcasSandboxBackend):
    """Record acquired sandbox IDs for independent deletion checks."""

    def __init__(self, config: AcasSandboxConfig, image: str, identity: str) -> None:
        super().__init__(config)
        self.image = image
        self.identity = identity
        self.observed: list[str] = []

    async def acquire(self, key: SandboxKey, spec: SandboxSpec) -> Any:
        if spec.image != self.image or spec.image_id not in (None, self.identity):
            raise ValueError("ACAS tool requested a different image")
        # Some tools accept only a registry reference.
        sandbox = await super().acquire(key, replace(spec, image_id=self.identity))
        self.observed.append(sandbox.instance_id)
        return sandbox
