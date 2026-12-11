"""Run one agent turn that writes Python and executes it through CodeAct on local MXC."""

from __future__ import annotations

import argparse
import asyncio
import os
from contextlib import AsyncExitStack
from pathlib import Path
from uuid import uuid4

from _scaffold import evidence, installed_versions, quoted, tool_results
from agent_framework import Agent
from agent_framework.openai import OpenAIChatCompletionClient
from maf_sandbox import ProgramRequirements, SandboxRouter
from maf_sandbox.maf import COMPLETED_TEXT, list_no_files, make_caller_context
from maf_sandbox_codeact import make_codeact_tools
from maf_sandbox_mxc import LocalMxcWorkspaces, MxcSandboxBackend

SCOPE = "local-mxc-sample"
AGENT_ID = "analyst"
CODEACT_TOOL = "execute_code"
DEFAULT_MODEL = "qwen3:4b-instruct-2507-q4_K_M"
TASK = (
    "Use pandas to analyze three sales rows (quantity, unit_price): (2, 7), (3, 5), (4, 11). "
    "Create a revenue column by multiplying the two values in each row. "
    "Sum the revenue column across all rows and print that one integer on its own line."
)


def build_client(model: str | None) -> OpenAIChatCompletionClient:
    """Use the host's configured chat endpoint or a local Ollama server."""
    return OpenAIChatCompletionClient(
        model=model or os.environ.get("OPENAI_CHAT_MODEL") or DEFAULT_MODEL,
        base_url=os.environ.get("OPENAI_BASE_URL") or "http://127.0.0.1:11434/v1",
        api_key="local",
    )


async def dispose(router: SandboxRouter, thread_id: str) -> None:
    """Dispose this run's scope while the backend still owns its journal."""
    purge = await router.dispose_scope(SCOPE, thread_id)
    if purge.undisposed is not None:
        raise RuntimeError(f"MXC scope disposal incomplete: {purge.undisposed}")


async def run(root: Path, bundle: Path | None, model: str | None) -> None:
    """Attach CodeAct to the agent, run one turn, and dispose its MXC scope."""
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
            AGENT_ID,
            context,
            exec_timeout_seconds=90,
            program=ProgramRequirements(max_program_bytes=65536),
            host_tools_enabled=False,
        )
        if not tools:
            raise RuntimeError("The router could not attach execute_code to MXC.")

        async with Agent(
            client=build_client(model),
            name=AGENT_ID,
            instructions=(
                "Write a Python program for the user's calculation and call execute_code with it. "
                "If stdout does not contain a single integer, fix the program and call the tool "
                "again. Return only the integer from the successful tool result."
            ),
            tools=tools,
        ) as agent:
            response = await agent.run(TASK)

        programs: list[str] = []
        for message in response.messages:
            for content in message.contents:
                if content.type == "function_call" and content.name == CODEACT_TOOL:
                    arguments = content.parse_arguments()
                    if arguments and isinstance(code := arguments.get("code"), str):
                        programs.append(code)
        print(evidence("Python submitted by the model", programs, "programs submitted"))
        print(quoted(response.text))
        results = tool_results(response, CODEACT_TOOL)
        print(evidence("CodeAct tool results", results, "CodeAct results returned"))
        expected = f"{COMPLETED_TEXT}\nResult: ok\nstdout:\n73"
        if not programs or not results or results[-1].strip() != expected:
            raise RuntimeError("Expected the final execute_code call to print 73 on stdout.")
        if response.text.strip() != "73":
            raise RuntimeError("The agent's reply must match the integer printed by MXC.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="Private host data directory.")
    parser.add_argument("--bundle", type=Path, help="Pinned native runtime ZIP for this platform.")
    parser.add_argument("--model", help="Override OPENAI_CHAT_MODEL for this run.")
    args = parser.parse_args()
    print(installed_versions())
    asyncio.run(run(args.root, args.bundle, args.model))
