"""Check Gateway-projected compiler evidence independently of assistant prose."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

INVALID = "output greeting int = 'hello'"
VALID = "output greeting string = 'hello'"
TOOL = "bicep__bicep_validate"


def require(condition: Any, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def digest(source: str) -> str:
    return hashlib.sha256(
        json.dumps([["main.bicep", source]], separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


def structured_result(result: dict[str, Any]) -> dict[str, Any]:
    """Read the selected Gateway's structured result projection without accepting prose."""
    if "details" in result:
        structured = result["details"]["structuredContent"]
    else:
        block = result["content"][0]
        text = block.get("text")
        prefix = "structuredContent:\n"
        require(
            block.get("type") == "text" and isinstance(text, str) and text.startswith(prefix),
            "Missing structured result projection",
        )
        structured = json.loads(text[len(prefix) :])
    require(isinstance(structured, dict), "Expected a structured result object")
    return structured


def projection_observation(projected: Any) -> dict[str, str]:
    """Describe result shape and identity without retaining arbitrary values or error text."""

    def shape(parent: dict[str, Any], key: str) -> str:
        if key not in parent:
            return "missing"
        value = parent[key]
        return (
            "object"
            if isinstance(value, dict)
            else "array"
            if isinstance(value, list)
            else "string"
            if isinstance(value, str)
            else "null"
            if value is None
            else "other"
        )

    envelope = projected if isinstance(projected, dict) else {}
    tool = envelope.get("tool")
    identity = tool if isinstance(tool, dict) else {}
    result = envelope.get("result")
    result = result if isinstance(result, dict) else {}
    observed = {
        "envelope": "object" if isinstance(projected, dict) else "other",
        "tool": shape(envelope, "tool"),
        "result": shape(envelope, "result"),
        "error": shape(envelope, "error"),
        "identity": "match"
        if tool == {"id": "mcp:bicep:" + TOOL, "name": TOOL, "source": "mcp"}
        or envelope.get("dispatch_id") in (TOOL, "mcp:bicep:" + TOOL)
        else "mismatch",
        "result_error": (
            "missing"
            if "isError" not in result
            else "true"
            if result["isError"] is True
            else "false"
            if result["isError"] is False
            else "invalid"
        ),
    }
    for key, expected in (("id", "mcp:bicep:" + TOOL), ("name", TOOL), ("source", "mcp")):
        observed["tool_" + key] = (
            "missing"
            if key not in identity
            else "wrong-type"
            if not isinstance(identity[key], str)
            else "match"
            if identity[key] == expected
            else "mismatch"
        )
    error = envelope.get("error")
    message = error.get("message") if isinstance(error, dict) else error
    message = message.casefold() if isinstance(message, str) else ""
    for name, fragments in (
        (
            "session",
            ("session not found", "invalid session", "session expired", "session terminated"),
        ),
        ("http_404", ("404",)),
        ("connection", ("econnrefused", "connection refused", "not connected", "fetch failed")),
        ("refused", ("econnrefused", "connection refused")),
        ("not_connected", ("not connected",)),
        ("fetch_failed", ("fetch failed",)),
        ("catalog", ("unknown tool", "tool not found", "not in the catalog")),
    ):
        observed["error_" + name] = "present" if any(p in message for p in fragments) else "absent"
    return observed


def check_turn(
    records: list[dict[str, Any]],
    turn: str,
    *,
    repaired: bool,
    image: str,
    config_hash: str,
    fork: bool = False,
) -> dict[str, Any]:
    selected = [record for record in records if record["turn"] == turn]
    require(bool(selected), "No observed Bicep tool result for this turn")
    for record in selected:
        files = record["arguments"].get("files")
        require(isinstance(files, list) and len(files) == 1, "Expected one inline source")
        require(files[0].get("path") == "main.bicep", "Unexpected source path")
        source = files[0].get("content")
        require(isinstance(source, str), "Missing submitted source")
        projected = record["projected"]
        if fork:
            require(
                projected.get("dispatch_id") in {TOOL, "mcp:bicep:" + TOOL},
                "Result belongs to another tool",
            )
            require("error" not in projected, "Tool returned an error")
        else:
            require(
                projected.get("tool") == {"id": "mcp:bicep:" + TOOL, "name": TOOL, "source": "mcp"},
                "Result belongs to another tool",
            )
        result = projected["result"]
        require(not result.get("isError", False), "Tool returned an error")
        require(len(result["content"]) == 1, "Expected one projected result item")
        structured = structured_result(result)
        require(structured.get("cleanup") == "confirmed", "Cleanup was not confirmed")
        require(structured.get("image") == image, "Wrong compiler image")
        require(structured.get("config_sha256") == config_hash, "Wrong compiler configuration")
        require(structured.get("source_sha256") == digest(source), "Result/source mismatch")
        require(structured.get("completed") is True, "Compiler did not complete")
        require(structured.get("status") == "ok", "Compiler result is not authoritative")
        if not repaired:
            require(source == INVALID, "First turn changed the supplied source")
            require(structured.get("verdict") == "invalid", "Expected an invalid first verdict")
    last = selected[-1]
    source = last["arguments"]["files"][0]["content"]
    result = structured_result(last["projected"]["result"])
    if repaired:
        require(result["verdict"] == "valid", "Last repair did not validate")
        require(
            re.fullmatch(r"\s*output\s+greeting\s+string\s*=\s*'hello'\s*", source),
            "Expected the minimal greeting-preserving repair",
        )
        require(digest(source) != digest(INVALID), "Repair did not change the source")
    return {
        "calls": len(selected),
        **{
            key: result[key]
            for key in (
                "completed",
                "verdict",
                "cleanup",
                "source_sha256",
                "config_sha256",
                "image",
            )
        },
    }
