"""MAF contracts for connected workload tools and persisted tool results."""

import json
from unittest.mock import AsyncMock

import pytest
from agent_framework import AgentSession, Content, MCPStreamableHTTPTool, Message
from agent_framework._middleware import FunctionMiddlewarePipeline
from agent_framework._tools import (
    _auto_invoke_function,
    normalize_function_invocation_configuration,
)
from agent_framework.security import ConfidentialityLabel, IntegrityLabel, apply_mcp_security_labels
from maf_sandbox.maf import sandbox_label_tracking_middleware
from mcp import types


def listing(description, properties):
    return types.ListToolsResult(
        tools=[
            types.Tool(
                name="inspect",
                description=description,
                input_schema={"type": "object", "properties": properties},
                annotations=types.ToolAnnotations(read_only_hint=True, open_world_hint=False),
            )
        ]
    )


@pytest.mark.anyio
async def test_retained_workload_tool_uses_refreshed_schema_and_preserves_caller_policy():
    tool = MCPStreamableHTTPTool(name="workload", url="https://example.com/mcp")
    session = AsyncMock()
    tool.session = session
    try:
        session.list_tools.return_value = listing("Inspect", {})
        await tool.load_tools()
        retained = tool.functions[0]
        retained.approval_mode = "always_require"
        session.list_tools.return_value = listing("Inspect a path", {"path": {"type": "string"}})
        await tool.load_tools()

        assert tool.functions[0] is retained
        assert retained.description == "Inspect a path"
        assert retained.parameters()["properties"] == {"path": {"type": "string"}}
        assert retained.approval_mode == "always_require"
    finally:
        await tool.close()


@pytest.mark.anyio
async def test_mcp_result_restrictions_survive_parser_sandbox_tracking_and_history():
    tool = MCPStreamableHTTPTool(name="workload", url="https://example.com/mcp")
    session = AsyncMock()
    tool.session = session
    tool.is_connected = True
    try:
        session.list_tools.return_value = listing("Inspect", {})
        await tool.load_tools()
        await apply_mcp_security_labels(tool, default_integrity=IntegrityLabel.TRUSTED)
        function = tool.functions[0]
        function.result_parser = lambda items: items[0].text
        session.call_tool.return_value = types.CallToolResult(
            content=[types.TextContent(type="text", text="restricted result")],
            _meta={"ifc": {"integrity": "untrusted", "confidentiality": "private"}},
        )
        tracker = sandbox_label_tracking_middleware()
        agent_session = AgentSession()
        result = await _auto_invoke_function(
            Content.from_function_call(call_id="inspect-1", name=function.name, arguments={}),
            config=normalize_function_invocation_configuration(None),
            tool_map={function.name: function},
            invocation_session=agent_session,
            middleware_pipeline=FunctionMiddlewarePipeline(tracker),
        )
        reference = json.loads(result.result)
        assert reference["type"] == "variable_reference"
        assert "restricted result" not in result.result
        restored_session = AgentSession.from_dict(json.loads(json.dumps(agent_session.to_dict())))
        value, stored_label = tracker.get_variable_store(restored_session).retrieve(
            reference["variable_id"]
        )
        assert value == "restricted result"
        assert stored_label.integrity == IntegrityLabel.UNTRUSTED
        assert stored_label.confidentiality == ConfidentialityLabel.PRIVATE
        message = Message("tool", [result])
        restored = Message.from_dict(json.loads(json.dumps(message.to_dict())))
        for item in (result, restored.contents[0]):
            assert item.items
            label = item.items[0].additional_properties["security_label"]
            assert (label["integrity"], label["confidentiality"]) == ("untrusted", "private")
    finally:
        await tool.close()
