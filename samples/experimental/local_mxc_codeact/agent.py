"""Compute a sales total through CodeAct on the local MXC Python runtime."""

from __future__ import annotations

import argparse
import asyncio
from contextlib import AsyncExitStack
from pathlib import Path
from uuid import uuid4

from _scaffold import evidence, installed_versions, quoted, result_text, tool_results
from maf_sandbox import ProgramRequirements, SandboxRouter
from maf_sandbox.maf import COMPLETED_TEXT, list_no_files, make_caller_context
from maf_sandbox_codeact import make_codeact_tools
from maf_sandbox_mxc import LocalMxcWorkspaces, MxcSandboxBackend

SCOPE = "local-mxc-sample"
PROGRAM = """import pandas as pd
sales = pd.DataFrame({"quantity": [2, 3, 4], "unit_price": [7, 5, 11]})
print((sales["quantity"] * sales["unit_price"]).sum())"""
TASK = (
    "Use execute_code to run Python with pandas. The sales rows (quantity, unit_price) "
    "are (2, 7), (3, 5), (4, 11). Print just the integer total revenue, then report it."
)


async def dispose(router: SandboxRouter, thread_id: str) -> None:
    """Dispose this run's scope while the backend still owns its journal."""
    purge = await router.dispose_scope(SCOPE, thread_id)
    if purge.undisposed is not None:
        raise RuntimeError(f"MXC scope disposal incomplete: {purge.undisposed}")


async def run(root: Path, bundle: Path | None, model: str | None) -> None:
    """Execute the same task through a host-injected local backend in either mode."""
    root = root.expanduser().absolute()
    thread_id = uuid4().hex
    async with AsyncExitStack() as cleanup:
        backend = await MxcSandboxBackend.prepare(
            root=root / "state",
            workspaces=LocalMxcWorkspaces(root / "workspaces"),
            bundle=bundle,
        )
        cleanup.push_async_callback(backend.aclose)
        router = SandboxRouter([backend])
        cleanup.push_async_callback(dispose, router, thread_id)
        context = make_caller_context(list_no_files, lambda: SCOPE, lambda: thread_id)
        tools = make_codeact_tools(
            router,
            "analyst",
            context,
            exec_timeout_seconds=90,
            program=ProgramRequirements(max_program_bytes=65536),
            host_tools_enabled=False,
        )
        if not tools:
            raise RuntimeError("The router could not attach execute_code to MXC.")

        if model is None:
            results = [result_text(await tools[0].invoke(arguments={"code": PROGRAM}))]
        else:
            from agent_framework import Agent
            from agent_framework.openai import OpenAIChatCompletionClient

            client = OpenAIChatCompletionClient(
                model=model, base_url="http://127.0.0.1:11434/v1", api_key="local"
            )
            async with Agent(client=client, name="analyst", tools=tools) as agent:
                response = await agent.run(TASK)
                print(quoted(response.text))
                results = tool_results(response, "execute_code")

        print(evidence("CodeAct tool results", results, "CodeAct results returned"))
        expected = f"{COMPLETED_TEXT}\nResult: ok\nstdout:\n73"
        if not any(result.strip() == expected for result in results):
            raise RuntimeError("Expected execute_code to complete with 73 on stdout.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="Private host data directory.")
    parser.add_argument("--bundle", type=Path, help="Pinned native runtime ZIP for this platform.")
    parser.add_argument("--model", help="Installed Ollama model with tool calling enabled.")
    args = parser.parse_args()
    print(installed_versions())
    asyncio.run(run(args.root, args.bundle, args.model))
