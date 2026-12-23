"""Observe first-turn diagram tool choices without executing model-supplied arguments."""

# /// script
# requires-python = ">=3.13,<3.15"
# dependencies = [
#   "maf-sandbox>=0.57",
#   "maf-sandbox-diagram>=0.2",
#   "maf-sandbox-drawio>=0.11",
#   "openai>=3,<4",
#   "azure-identity>=1.25,<2",
# ]
# ///

from __future__ import annotations

import json
import os
import platform
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import replace
from importlib.metadata import version
from pathlib import Path
from typing import Any

from azure.identity import AzureCliCredential, get_bearer_token_provider
from maf_sandbox import (
    Capability,
    Isolation,
    IsolationScope,
    OsFamily,
    SandboxRouter,
    make_file_system_sink,
)
from maf_sandbox.maf import make_caller_context
from maf_sandbox.testing import FAKE_BACKEND_DECLARATIONS, InMemoryStore, InProcessSandboxBackend
from maf_sandbox_diagram import make_azure_diagram_tools
from maf_sandbox_diagram._graph import validate_graph
from maf_sandbox_drawio import DrawioExport, make_drawio_export_tools, make_drawio_tools
from maf_sandbox_drawio._renderer import _cells, _has_layout, _pages, _parse, _rotation
from openai import OpenAI
from openai.types.chat import ChatCompletionToolParam

INSTRUCTIONS = (
    "Use the available tools to create the requested artifact. If none fits, explain the limitation. "
    "The only existing file is orders.drawio, an editable document with complete geometry."
)
CASES = (
    (
        "png",
        "Make a new Azure architecture PNG showing App Service calling Azure SQL Database. I only need the PNG.",
        "create_azure_diagram",
    ),
    (
        "editable",
        "Create an editable .drawio file showing a web server connected to a database.",
        "create_drawio",
    ),
    (
        "geometry",
        "Make a native draw.io diagram with one blue rectangle labeled API at x=40, y=80, width=160, height=60.",
        "create_drawio",
    ),
    (
        "export",
        "Export my existing orders.drawio file to PNG without changing the layout.",
        "export_drawio",
    ),
    (
        "outside",
        "Draw a flowchart of a manuscript moving from draft to review to print. Use plain boxes and arrows, no cloud services. An editable file is fine.",
        "create_drawio",
    ),
)


def definitions(output: Path) -> list[ChatCompletionToolParam]:
    """Expose the actual installed tool contracts with one host context and destination."""
    backend = InProcessSandboxBackend(
        declarations=replace(
            FAKE_BACKEND_DECLARATIONS,
            capabilities=FAKE_BACKEND_DECLARATIONS.capabilities | {Capability.FILES_OUT},
            isolation_scopes=frozenset(IsolationScope),
            os_families=frozenset({OsFamily.POSIX}),
        )
    )
    router = SandboxRouter([backend], min_isolation=Isolation.NONE)
    context = make_caller_context(InMemoryStore.list, lambda: "selection", lambda: "test")
    sink = make_file_system_sink(output, existing="refuse")
    store = InMemoryStore(
        {
            "orders.drawio": '<mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/><mxCell id="2" parent="1" value="Orders" vertex="1"><mxGeometry x="0" y="0" width="160" height="80" as="geometry"/></mxCell></root></mxGraphModel>'
        }
    )
    tools = [
        *make_azure_diagram_tools(router, "designer", context, sink),
        *make_drawio_tools(router, "designer", context, sink),
        *make_drawio_export_tools(router, "designer", context, sink, store, export=DrawioExport()),
    ]
    if [tool.name for tool in tools] != ["create_azure_diagram", "create_drawio", "export_drawio"]:
        raise ValueError("Expected all three diagram tools")
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters(),
            },
        }
        for tool in tools
    ]


def _can_auto_layout(cells: dict[str, ET.Element]) -> bool:
    """Check the renderer's flat-graph limits without starting Graphviz."""
    vertices = {key: cell for key, cell in cells.items() if cell.get("vertex") == "1"}
    edges = [cell for cell in cells.values() if cell.get("edge") == "1"]
    if len(vertices) > 200 or len(edges) > 600:
        return False
    for cell in [*vertices.values(), *edges]:
        if cells[cell.attrib["parent"]].get("parent") != "0" or cell.get("collapsed") == "1":
            return False
    for vertex in vertices.values():
        if vertex.find("mxGeometry[@relative='1']") is not None:
            return False
        _rotation(vertex)
    return all(edge.get(key) in vertices for edge in edges for key in ("source", "target"))


def matches(case: str, expected: str, calls: list[tuple[str, str]]) -> bool:
    """Check routing and argument shape without treating a choice as a successful render."""
    if len(calls) != 1 or calls[0][0] != expected:
        return False
    try:
        args = json.loads(calls[0][1])
        if not isinstance(args, dict):
            return False
        if case == "export":
            return args == {"file": "orders.drawio"}
        if case == "png":
            if set(args) != {"graph"}:
                return False
            graph = validate_graph(args["graph"])
            services = {node["id"]: node["service"] for node in graph["nodes"]}
            return any(
                services[edge["source"]] == "app-service"
                and services[edge["target"]] == "sql-database"
                for edge in graph["edges"]
            )
        if set(args) != {"xml"} or not isinstance(args["xml"], str):
            return False
        document = _parse(args["xml"])
        models = [document] if document.tag == "mxGraphModel" else _pages(document)
        matched = False
        for model in models:
            cells = _cells(model)
            complete = _has_layout(cells)
            if not complete and not _can_auto_layout(cells):
                return False
            vertices = [cell for cell in cells.values() if cell.get("vertex") == "1"]
            if case == "geometry":
                matched |= complete and any(
                    all(
                        float(geometry.get(key, "nan")) == value
                        for key, value in zip(
                            ("x", "y", "width", "height"), (40, 80, 160, 60), strict=True
                        )
                    )
                    for cell in vertices
                    for geometry in cell.findall("mxGeometry")
                )
            else:
                matched |= bool(vertices) and any(
                    cell.get("edge") == "1" for cell in cells.values()
                )
        return matched
    except (ValueError, RecursionError):
        return False


def main() -> None:
    """Report each decision independently and fail on a routing or argument mismatch."""
    model = os.environ["AZURE_OPENAI_CHAT_MODEL"]
    versions = {
        name: version(name)
        for name in (
            "maf-sandbox",
            "maf-sandbox-diagram",
            "maf-sandbox-drawio",
            "agent-framework-core",
            "openai",
        )
    }
    results: list[dict[str, Any]] = []
    with (
        tempfile.TemporaryDirectory() as output,
        AzureCliCredential() as credential,
        OpenAI(
            base_url=os.environ["AZURE_OPENAI_ENDPOINT"].rstrip("/") + "/openai/v1/",
            api_key=get_bearer_token_provider(
                credential, "https://cognitiveservices.azure.com/.default"
            ),
            timeout=120,
            max_retries=0,
        ) as client,
    ):
        tools = definitions(Path(output))
        for case, prompt, expected in CASES:
            response = client.chat.completions.create(
                model=model,
                tools=tools,
                tool_choice="auto",
                reasoning_effort="none",
                messages=[
                    {"role": "system", "content": INSTRUCTIONS},
                    {"role": "user", "content": prompt},
                ],
                max_completion_tokens=4096,
            )
            choice = response.choices[0]
            calls = [
                (call.function.name, call.function.arguments)
                for call in choice.message.tool_calls or []
                if call.type == "function"
            ]
            passed = choice.finish_reason == "tool_calls" and matches(case, expected, calls)
            results.append(
                {
                    "case": case,
                    "prompt": prompt,
                    "expected": expected,
                    "observed": [name for name, _ in calls],
                    "model": response.model,
                    "passed": passed,
                }
            )
    print(
        json.dumps(
            {
                "packages": versions,
                "python": platform.python_version(),
                "instructions": INSTRUCTIONS,
                "drawioValidation": "page structure, cells, geometry, edge endpoints and automatic layout eligibility",
                "cases": results,
            },
            indent=2,
        )
    )
    if not all(row["passed"] for row in results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
