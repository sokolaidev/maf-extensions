"""Run the installed backend's persistent startup and replay acceptance on native assets."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest
from maf_sandbox import ProgramRequirements, SandboxKey, SandboxSpec

from maf_sandbox_mxc import MxcSandboxBackend


@pytest.mark.skipif(not os.environ.get("MXC_SETUP_BUNDLE"), reason="requires native setup bundle")
def test_prepared_backend_recovers_without_the_bundle(tmp_path):
    async def verify():
        root = tmp_path / "managed"
        key = SandboxKey("setup", "restart", "agent")
        spec = SandboxSpec(
            kind="native",
            work_dir=None,
            requires=frozenset(),
            program=ProgramRequirements(max_program_bytes=65536),
        )
        program = "counter = globals().get('counter', 0) + 1\nprint(counter)"
        first = await MxcSandboxBackend.prepare(
            root=root, bundle=Path(os.environ["MXC_SETUP_BUNDLE"]), persistent=True
        )
        try:
            async with first.call_admission(key, spec, owner="first", timeout=90):
                session = await first.acquire(key, spec)
                result = await session.run_call("first", program, guest_call_path="one", timeout=90)
                assert result.stdout == "1\n"
                instance = session.instance_id
        finally:
            await first.aclose()
        second = await MxcSandboxBackend.prepare(root=root, persistent=True)
        try:
            async with second.call_admission(key, spec, owner="second", timeout=90):
                restored = await second.acquire(key, spec)
                assert restored.instance_id == instance
                replay = await restored.run_call(
                    "first", program, guest_call_path="one", timeout=90
                )
                assert replay == result
                next_result = await restored.run_call(
                    "second", program, guest_call_path="two", timeout=90
                )
                assert next_result.stdout == "2\n"
        finally:
            await second.aclose()

    asyncio.run(verify())
