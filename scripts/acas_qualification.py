"""Confirm physical cleanup in live ACAS qualification."""

import asyncio
from typing import Any

from azure.core.exceptions import ResourceNotFoundError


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
