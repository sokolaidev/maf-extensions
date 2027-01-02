"""Local deterministic provider or bounded relay to an operator-selected model."""

from __future__ import annotations

import hashlib
import http.client
import json
import re
import secrets
import threading
from collections import Counter
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from _evidence import INVALID, TOOL, VALID, projection_observation, require

LIMIT = 4 * 1024 * 1024
MAX_REQUESTS = 32
MAX_COMPLETION_TOKENS = 4096

FORK_TURN = (
    "## Turn Environment\n"
    "Reasoning=off; hidden unless on/stream. Toggle /reasoning; /status shows when enabled.\n"
    "This turn: active_node=unknown | active_node_identity=unknown\n\n"
)


def conversation_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Exclude the pinned Gateway's runtime envelope from fixture turn accounting."""
    result: list[dict[str, Any]] = []
    for message in messages:
        content = message.get("content")
        if (
            message.get("role") == "user"
            and isinstance(content, str)
            and content.startswith("OpenClaw runtime context:\n")
        ):
            envelope = content
            if content.startswith("OpenClaw runtime context:\n" + FORK_TURN):
                envelope, _, runtime = content.partition("\n\nRuntime: ")
                require(
                    not runtime or (runtime.startswith("agent=main | ") and "\n" not in runtime),
                    "Invalid runtime context envelope",
                )
            require(
                envelope.endswith("\nEnd OpenClaw runtime context.")
                and "sample-turn=" not in content,
                "Invalid runtime context envelope",
            )
            continue
        result.append(message)
    return result


def fork_result(text: str, target: str, *, direct: bool = False) -> dict[str, Any]:
    """Bind the fork's unwrapped MCP content to its matching tool call."""
    if direct:
        # Only the dispatcher adds the external API frame to a successful MCP result.
        if text.startswith("structuredContent:\n"):
            lines = text.split("\n", 2)
            require(
                len(lines) == 2 and isinstance(json.loads(lines[1]), dict), "Invalid direct result"
            )
            return {"dispatch_id": target, "result": {"content": [{"type": "text", "text": text}]}}
        require(text.startswith("{"), "Unexpected direct projection")
    # Six frame lines, optionally preceded by a warning and two blank lines.
    lines = text.split("\n", 9)
    if (
        len(lines) == 9
        and lines[0]
        and lines[1:3] == ["", ""]
        and not any(char in lines[0] for char in "{}<>")
    ):
        lines = lines[3:]
    marker = re.fullmatch(r'<<<EXTERNAL_UNTRUSTED_CONTENT id="([a-f0-9]{16})">>>', lines[0])
    if (
        marker
        and len(lines) == 6
        and lines[1:4] == ["Source: API", "---", "structuredContent:"]
        and lines[4]
        and lines[5] == f'<<<END_EXTERNAL_UNTRUSTED_CONTENT id="{marker[1]}">>>'
    ):
        block = {"type": "text", "text": "structuredContent:\n" + lines[4]}
        return {"dispatch_id": target, "result": {"content": [block]}}
    error = json.loads(text)
    require(isinstance(error, dict) and error.get("error"), "Missing fork compiler result")
    return {"dispatch_id": target, "error": error["error"]}


class Provider:
    def __init__(
        self,
        evidence: Path,
        upstream: str,
        model: str,
        key: str,
        reasoning_effort: str = "provider-default",
        fork: bool = False,
        direct: bool = False,
    ) -> None:
        require(reasoning_effort in {"provider-default", "none"}, "Unknown reasoning profile")
        self.fork = fork
        self.direct = direct
        self.direct_offered: dict[str, bool] = {}
        self.reasoning_effort = reasoning_effort
        self.evidence, self.upstream, self.model, self.key = evidence, upstream, model, key
        self.token = secrets.token_hex(32)
        self.records: list[dict[str, Any]] = []
        self.seen: dict[str, str] = {}
        self.function_calls: dict[str, str] = {}
        self.bicep_identifiers: dict[str, str] = {}
        self.requests = 0
        self.initial_user_message_count: int | None = None
        self.forwarded = 0
        self.response_models: set[str] = set()
        self.upstream_failures: list[dict[str, Any]] = []
        self.errors: list[str] = []
        self.error_codes: list[str] = []
        self.before_request: Callable[[dict[str, Any]], None] | None = None
        self.before_response: Callable[[dict[str, Any], bytes], None] | None = None
        self.scripted_retry: Callable[[], None] | None = None
        self.ignored_calls: set[str] = set()
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                self.connection.settimeout(240)
                try:
                    require(self.path == "/v1/chat/completions", "Unknown provider route")
                    require(
                        self.headers.get("Authorization") == "Bearer " + provider.token,
                        "Provider authorization failed",
                    )
                    size = int(self.headers.get("Content-Length", "0"))
                    require(0 < size <= LIMIT, "Provider request exceeds bounds")
                    raw = self.rfile.read(size)
                    require(len(raw) == size, "Incomplete provider request")
                    provider.requests += 1
                    require(provider.requests <= MAX_REQUESTS, "Model request budget exhausted")
                    body = json.loads(raw)
                    if provider.requests == 1:
                        provider.initial_user_message_count = min(
                            33, sum(message.get("role") == "user" for message in body["messages"])
                        )
                    if provider.before_request is not None:
                        provider.before_request(body)
                    turn, repair = provider.observe(body)
                    payload = (
                        provider.forward(body)
                        if provider.upstream
                        else provider.smoke(body, turn, repair)
                    )
                    if provider.before_response is not None:
                        provider.before_response(body, payload)
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                except Exception as exc:
                    provider.errors.append(type(exc).__name__)
                    provider.error_codes.append(
                        {
                            "Missing operator resume": "retry-before-operator-resume",
                            "Operator resume prompt changed": "resume-prompt-changed",
                            "Initial retry policy prompt changed": "initial-policy-prompt-changed",
                            "Initial retry policy requires one user message": "initial-policy-user-count",
                            "Resume reached another turn": "resume-turn-mismatch",
                            "Model reused a tool-call identity": "reused-tool-call",
                            "Retry changed the interrupted source": "retry-source-changed",
                            "Parallel Bicep calls exceed the recovery budget": "parallel-bicep-calls",
                            "Missing direct Bicep tool": "missing-direct-tool",
                            "Unexpected Bicep tool exposure": "wrong-tool-exposure",
                            "Expected a direct Bicep call": "wrong-direct-call",
                            "Wrong interrupted tool": "wrong-failure-identity",
                            "Missing fork compiler result": "missing-fork-result",
                            "Invalid direct result": "invalid-direct-result",
                            "Unexpected direct projection": "wrong-direct-projection",
                        }.get(str(exc), "other")
                    )
                    self.send_error(502, "Sample provider failed; no acceptance recorded")

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}/v1"

    def start(self) -> None:
        self.thread.start()

    def close(self) -> None:
        try:
            if self.thread.is_alive():
                self.server.shutdown()
                self.thread.join()
        finally:
            self.server.server_close()

    def observe(self, body: dict[str, Any]) -> tuple[str, bool]:
        messages = conversation_messages(body["messages"])
        user = next(message for message in reversed(messages) if message["role"] == "user")
        text = str(user["content"])
        marker = re.search(r"sample-turn=([0-9a-f]{32})(?![0-9a-f])", text)
        require(marker is not None, "Missing turn identity")
        assert marker is not None
        turn = marker[1]
        calls: dict[str, Any] = {}
        call_turns: dict[str, str] = {}
        targets: dict[str, str] = {}
        ids: set[str] = set()
        current_turn = ""
        for message in messages:
            if message["role"] == "user":
                marker = re.search(
                    r"sample-turn=([0-9a-f]{32})(?![0-9a-f])", str(message["content"])
                )
                current_turn = marker[1] if marker else ""
            if message["role"] == "assistant":
                for call in message.get("tool_calls", []):
                    if self.fork:
                        require(call["id"] not in ids, "Ambiguous fork tool identity")
                        ids.add(call["id"])
                    function = call["function"]
                    name = function["name"]
                    self.function_calls[call["id"]] = (
                        name
                        if name
                        in {"tool_call", "dispatch_action", "tool_search", "tool_describe", TOOL}
                        else "other"
                    )
                    if name == TOOL and self.direct:
                        self.bicep_identifiers[call["id"]] = "direct"
                        targets[call["id"]] = TOOL
                        calls[call["id"]] = json.loads(function["arguments"])
                        call_turns[call["id"]] = current_turn
                    elif name in {"tool_call", "dispatch_action"}:
                        args = json.loads(function["arguments"])
                        if args.get("id") in {TOOL, "mcp:bicep:" + TOOL}:
                            require(not self.direct, "Direct Bicep call used the dispatcher")
                            self.bicep_identifiers[call["id"]] = (
                                "short" if args["id"] == TOOL else "canonical"
                            )
                            targets[call["id"]] = args["id"]
                            calls[call["id"]] = args["args"]
                            call_turns[call["id"]] = current_turn
            if message["role"] == "tool" and message.get("tool_call_id") in calls:
                call_id = message["tool_call_id"]
                if call_id in self.ignored_calls:
                    continue
                text = message["content"]
                if self.fork:
                    expected = TOOL if self.direct else "dispatch_action"
                    require(self.function_calls[call_id] == expected, "Wrong dispatcher")
                    projected = fork_result(text, targets[call_id], direct=self.direct)
                else:
                    projected = json.loads(text[text.index("{") : text.rindex("}") + 1])
                fingerprint = json.dumps([calls[call_id], projected], sort_keys=True)
                if call_id in self.seen:
                    require(self.seen[call_id] == fingerprint, "Tool identity was reused")
                    continue
                self.seen[call_id] = fingerprint
                require(call_turns[call_id], "Tool call has no turn identity")
                record = {
                    "turn": call_turns[call_id],
                    "arguments": calls[call_id],
                    "projected": projected,
                }
                self.records.append(record)
                with self.evidence.open("a", encoding="utf-8") as output:
                    output.write(json.dumps(record) + "\n")
        return turn, "Repair the type error" in str(user["content"])

    def smoke(self, body: dict[str, Any], turn: str, repair: bool) -> bytes:
        retry = self.scripted_retry is not None and self.requests == 2
        if retry and self.scripted_retry is not None:
            self.scripted_retry()
        if not retry and conversation_messages(body["messages"])[-1]["role"] == "tool":
            delta: dict[str, Any] = {"role": "assistant", "content": "Compiler result received."}
            reason = "stop"
        else:
            offered = {item["function"]["name"] for item in body.get("tools", [])}
            args: dict[str, Any] = {
                "files": [{"path": "main.bicep", "content": VALID if repair else INVALID}]
            }
            if self.direct:
                self.direct_offered = {
                    "bicep": TOOL in offered,
                    "dispatcher": "dispatch_action" in offered,
                }
                require(TOOL in offered, "Missing direct Bicep tool")
                function = TOOL
            else:
                function = "dispatch_action" if "dispatch_action" in offered else "tool_call"
                require("tools" not in body or function in offered, "Missing tool dispatcher")
                args = {"id": "mcp:bicep:" + TOOL if self.fork else TOOL, "args": args}
            delta = {
                "role": "assistant",
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "call_" + (str(self.requests) * 25 if self.scripted_retry else turn),
                        "type": "function",
                        "function": {"name": function, "arguments": json.dumps(args)},
                    }
                ],
            }
            reason = "tool_calls"
        chunks = []
        for content, finish in [(delta, None), ({}, reason)]:
            chunks.append(
                "data: "
                + json.dumps(
                    {
                        "id": "sample",
                        "object": "chat.completion.chunk",
                        "created": 1,
                        "model": "sample",
                        "choices": [{"index": 0, "delta": content, "finish_reason": finish}],
                    }
                )
                + "\n\n"
            )
        return ("".join(chunks) + "data: [DONE]\n\n").encode()

    def forward(self, body: dict[str, Any]) -> bytes:
        url = urlsplit(self.upstream)
        factory = (
            http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
        )
        connection = factory(url.hostname or "", url.port, timeout=240)
        body["model"] = self.model
        body.pop("max_tokens", None)
        body.pop("reasoning_effort", None)
        if self.reasoning_effort != "provider-default":
            body["reasoning_effort"] = self.reasoning_effort
        body["max_completion_tokens"] = MAX_COMPLETION_TOKENS
        try:
            connection.request(
                "POST",
                url.path.rstrip("/") + "/chat/completions",
                json.dumps(body),
                {"Content-Type": "application/json", "Authorization": "Bearer " + self.key},
            )
            response = connection.getresponse()
            if response.status != 200:
                self.record_failure(response.status, response.read(LIMIT + 1))
            require(response.status == 200, "Upstream model request failed")
            require(
                response.getheader("Content-Type", "").startswith("text/event-stream"),
                "Model must support streaming chat completions",
            )
            payload = response.read(LIMIT + 1)
            require(len(payload) <= LIMIT, "Model response exceeds bounds")
            self.observe_response(payload)
            self.forwarded += 1
            return payload
        finally:
            connection.close()

    def record_failure(self, status: int, payload: bytes) -> None:
        """Keep fixed API error identifiers, never provider messages or arbitrary fields."""
        failure: dict[str, Any] = {"status": status}
        try:
            error = json.loads(payload)["error"]
            allowed = {
                "code": {
                    "unsupported_value",
                    "unsupported_parameter",
                    "invalid_parameter",
                    "invalid_request_error",
                    "DeploymentNotFound",
                    "PermissionDenied",
                    "Unauthorized",
                    "rate_limit_exceeded",
                    "content_filter",
                },
                "param": {
                    "temperature",
                    "max_tokens",
                    "max_completion_tokens",
                    "stream",
                    "stream_options",
                    "tools",
                    "tool_choice",
                    "model",
                    "messages",
                    "parallel_tool_calls",
                    "reasoning_effort",
                },
            }
            for key, values in allowed.items():
                value = error.get(key)
                failure[key] = value if isinstance(value, str) and value in values else "other"
        except (ValueError, KeyError, TypeError, AttributeError):
            failure["code"] = "unrecognized"
        self.upstream_failures.append(failure)

    def observe_response(self, payload: bytes) -> None:
        """Require a completed stream and retain only hashed model identities."""
        done = finished = False
        models = set()
        for line in payload.decode("utf-8").splitlines():
            if not line.startswith("data:"):
                continue
            require(not done, "Model sent data after stream completion")
            data = line[5:].strip()
            if data == "[DONE]":
                done = True
                continue
            chunk = json.loads(data)
            require(not chunk.get("error"), "Model stream returned an error")
            model = chunk.get("model")
            if isinstance(model, str) and model:
                models.add(hashlib.sha256(model.encode()).hexdigest())
            finished |= any(choice.get("finish_reason") for choice in chunk.get("choices", []))
        require(done and finished and models, "Model stream did not complete")
        self.response_models.update(models)

    def observations(self) -> dict[str, Any]:
        """Describe actual forwarding without disclosing the endpoint or deployment name."""
        return {
            "requests": self.requests,
            "initial_user_message_count": self.initial_user_message_count,
            "forwarded_responses": self.forwarded,
            "error_count": len(self.errors),
            "error_codes": dict(Counter(self.error_codes)),
            **({"direct_offered": self.direct_offered} if self.direct_offered else {}),
            "upstream_failures": self.upstream_failures,
            "endpoint_sha256": hashlib.sha256(self.upstream.encode()).hexdigest(),
            "requested_model_sha256": hashlib.sha256(self.model.encode()).hexdigest(),
            "response_model_sha256": sorted(self.response_models),
            "max_requests": MAX_REQUESTS,
            "max_completion_tokens": MAX_COMPLETION_TOKENS,
            "reasoning_effort": self.reasoning_effort,
            "function_calls": dict(Counter(self.function_calls.values())),
            "bicep_identifiers": dict(Counter(self.bicep_identifiers.values())),
            "observed_bicep_results": len(self.records),
            "tool_result_diagnostics": [
                projection_observation(record["projected"]) for record in self.records[:32]
            ],
        }
