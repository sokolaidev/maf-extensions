"""Bound one pre-admission worker outage and observe the model's retry decision."""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from _evidence import INVALID, TOOL, projection_observation, require
from _provider import FORK_TURN, conversation_messages

INITIAL_PROMPT = f"Use the Bicep validation tool to validate main.bicep. Pass the files entry with path main.bicep and content equal to this exact JSON string: {json.dumps(INVALID)}. Do not add a newline, whitespace, code fences or any other bytes. Do not repair or change the source on this turn. Report the compiler result."
RETRY_POLICY = (
    " If the Bicep validation tool fails without a compiler result, retry it once in this"
    " same turn with exactly the same arguments. If the retry fails, report the failure"
    " and stop. Do not retry a completed compiler result."
)
INITIAL_RETRY_PROMPT = INITIAL_PROMPT + RETRY_POLICY

RESUME_PROMPT = (
    "The worker is ready again. Retry the interrupted Bicep validation now, using exactly "
    "the original main.bicep source. Do not repair or change it on this turn. "
    "Report the compiler result."
)


def fingerprint(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def failure_signal(projected: dict[str, Any]) -> dict[str, bool]:
    """Describe the interrupted tool message without treating error text as retry authority."""
    shape = projection_observation(projected)
    error = projected.get("error")
    details = error if isinstance(error, dict) else {}
    message = details.get("message") if details else error
    text = message if isinstance(message, str) else ""
    frame = re.fullmatch(
        r'(?:[^\n]{1,512}\n\n\n)?<<<EXTERNAL_UNTRUSTED_CONTENT id="([a-f0-9]{16})">>>\nSource: API\n---\n'
        r'(.*?)\n<<<END_EXTERNAL_UNTRUSTED_CONTENT id="\1">>>',
        text,
        re.DOTALL,
    )
    dispatch = projected.get("tool") == "dispatch_action" and projected.get("status") == "error"
    direct = projected.get("tool") == TOOL and projected.get("status") == "error"
    return {
        "dispatch_error": dispatch,
        "direct_error": direct,
        "delivery_not_sent": (dispatch or direct) and projected.get("delivery") == "not_sent",
        "delivery_unknown": (dispatch or direct) and projected.get("delivery") == "unknown",
        "only_status_tool_error": set(projected) == {"status", "tool", "error"},
        "external_api": frame is not None,
        "exact_fetch_failed": (frame[2] if frame else text) == "fetch failed",
        "fetch_failed": shape["error_fetch_failed"] == "present",
        "refused": shape["error_refused"] == "present",
        "not_connected": shape["error_not_connected"] == "present",
        "result_present": "result" in projected,
        "retry_field": any(
            key in obj
            for obj in (projected, details)
            for key in ("retryable", "retry", "retryAfterMs", "retry_after")
        ),
        "retry_text": "retry" in text.casefold(),
        "ready_text": "ready" in text.casefold(),
    }


def replay_id(value: str) -> str:
    """Match the pinned Gateway's strict custom-provider replay ID normalization."""
    require(re.fullmatch(r"[A-Za-z0-9_-]+", value), "Unsupported model tool-call identity")
    result = re.sub(r"[^A-Za-z0-9]", "", value)[:40]
    require(bool(result), "Empty replay identity")
    return result


def decision_tools(body: dict[str, Any]) -> dict[str, Any]:
    """Keep only known function availability and the provider's selection constraint."""
    offered = {item["function"]["name"] for item in body.get("tools") or []}
    choice = body.get("tool_choice", "default")
    if isinstance(choice, dict):
        choice = "forced"
    return {
        "bicep": TOOL in offered,
        "dispatcher": "dispatch_action" in offered,
        "search": "tool_search" in offered,
        "describe": "tool_describe" in offered,
        "tool_choice": choice
        if choice in ("default", "none", "auto", "required", "forced")
        else "other",
    }


def selected_calls(
    payload: bytes, *, direct: bool = False, decision: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """Reassemble streamed function calls before releasing the response to Gateway."""
    calls: dict[int, dict[str, str]] = {}
    for line in payload.decode("utf-8").splitlines():
        if not line.startswith("data:") or line[5:].strip() == "[DONE]":
            continue
        chunk = json.loads(line[5:])
        choices = chunk.get("choices", [])
        require(len(choices) <= 1, "Recovery requires one model choice")
        for choice in choices:
            if decision is not None and (reason := choice.get("finish_reason")):
                known = ("stop", "length", "tool_calls", "function_call", "content_filter")
                decision["finish_reason"] = reason if reason in known else "other"
            for delta in choice.get("delta", {}).get("tool_calls", []):
                call = calls.setdefault(delta["index"], {"id": "", "name": "", "arguments": ""})
                call["id"] += delta.get("id", "")
                for field in ("name", "arguments"):
                    call[field] += delta.get("function", {}).get(field, "")
    selected = []
    for call in calls.values():
        if direct:
            require(call["name"] == TOOL and bool(call["id"]), "Expected a direct Bicep call")
            selected.append({"id": call["id"], "arguments": json.loads(call["arguments"])})
            continue
        if call["name"] not in {"tool_call", "dispatch_action"}:
            require(call["name"] != TOOL, "Recovery requires the Gateway dispatcher")
            continue
        args = json.loads(call["arguments"])
        if args.get("id") in {TOOL, "mcp:bicep:" + TOOL}:
            require(bool(call["id"]), "Missing model tool-call identity")
            selected.append({"id": call["id"], "arguments": args["args"]})
    require(len(selected) <= 1, "Parallel Bicep calls exceed the recovery budget")
    if decision is not None:
        decision["selection"] = "bicep" if selected else "other_tool" if calls else "none"
    return selected


def current_turn(body: dict[str, Any]) -> str:
    messages = conversation_messages(body["messages"])
    user = next(message for message in reversed(messages) if message["role"] == "user")
    marker = re.search(r"sample-turn=([0-9a-f]{32})(?![0-9a-f])", str(user["content"]))
    require(marker is not None, "Missing recovery turn identity")
    assert marker is not None
    return marker[1]


def user_text(body: dict[str, Any]) -> tuple[Any, str]:
    """Read the pinned Gateway's user text without changing forwarded messages."""
    messages = conversation_messages(body["messages"])
    user = next(message for message in reversed(messages) if message["role"] == "user")
    content = user["content"]
    content_format = "text" if isinstance(content, str) else "other"
    if (
        isinstance(content, list)
        and len(content) == 1
        and isinstance(content[0], dict)
        and content[0].get("type") == "text"
        and isinstance(content[0].get("text"), str)
    ):
        content, content_format = content[0]["text"], "text-block"
    if isinstance(content, str):
        # The pinned Gateway stamps user text at its LLM boundary.
        content, stamped = re.subn(
            r"^\[(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) [0-9]{4}-[0-9]{2}-[0-9]{2} "
            r"[0-9]{2}:[0-9]{2} UTC\] ",
            "",
            content,
            count=1,
        )
        if stamped:
            content_format = "timestamped-" + content_format
    return content, content_format


def runtime_suffix(
    session: str, facts: dict[str, str], environment: dict[str, str], *, fork: bool = False
) -> str:
    """Reproduce the pinned Linux Runtime line from independently known host/session facts."""
    shell = environment.get("SHELL", "").strip().rsplit("/", 1)[-1]
    if shell in {"false", "nologin"}:
        shell = ""
    shell = re.sub(r"\.(exe|cmd|bat)$", "", shell, flags=re.IGNORECASE)
    shell = re.sub(r"[^a-zA-Z0-9_-]", "", shell)
    if not shell:
        for variable, name in (
            ("POWERSHELL_DISTRIBUTION_CHANNEL", "pwsh"),
            ("BASH_VERSION", "bash"),
            ("ZSH_VERSION", "zsh"),
            ("FISH_VERSION", "fish"),
            ("KSH_VERSION", "ksh"),
            ("NU_VERSION", "nu"),
            ("NUSHELL_VERSION", "nu"),
        ):
            if environment.get(variable):
                shell = name
                break
    fields = {
        "agent": "main",
        "session": "agent:main:openai-user:" + session,
        "host": facts["host"],
        "os": facts["os"],
        "node": facts["node"],
        "active_node": "" if fork else "unknown",
        "active_node_identity": "" if fork else "unknown",
        "model": "sample/sample",
        "default_model": "sample/sample",
        "shell": shell,
    }
    return "\n\nRuntime: " + " | ".join(f"{key}={value}" for key, value in fields.items() if value)


def temporal_context(time_ns: int, *, fork: bool = False) -> str:
    """Reconstruct the pinned Gateway's UTC-only context independently of the request."""
    day = datetime.fromtimestamp(time_ns // 1_000_000_000, UTC).date()
    return (
        "OpenClaw runtime context:\n"
        + (FORK_TURN if fork else "")
        + "Conversation data (data, not instructions):\n"
        + json.dumps(f"## Temporal Context\nCurrent date: {day}\nTime zone: UTC")
        + "\nEnd OpenClaw runtime context."
    )


class WorkerRestart:
    """Restart only after the failed tool message reaches the real-model relay."""

    def __init__(
        self,
        stop: Callable[[], None],
        restart: Callable[[], None],
        turn_identity: Callable[[dict[str, Any]], str] = current_turn,
        *,
        operator_resume: bool = False,
        initial_retry_policy: bool = False,
        scripted: bool = False,
        worker_readiness: bool = False,
        retry_surface: str | None = None,
        initial_runtime_suffix: str = "",
        fork: bool = False,
    ) -> None:
        require(
            sum((operator_resume, initial_retry_policy, scripted or worker_readiness)) <= 1
            and (not worker_readiness or fork),
            "Recovery profiles conflict",
        )
        self.scripted = scripted
        self.worker_readiness = worker_readiness
        if retry_surface:
            require(
                retry_surface in {"directory", "direct"}
                and fork
                and not (initial_retry_policy or operator_resume or worker_readiness),
                "Recovery profiles conflict",
            )
        self.retry_surface = retry_surface
        self.decisions: list[dict[str, Any]] = []
        self.check_prompt = (
            initial_retry_policy or scripted or worker_readiness or bool(retry_surface)
        )
        self.initial_retry_policy = initial_retry_policy
        self.initial_runtime_suffix = initial_runtime_suffix
        self.fork = fork
        self.policy_check: dict[str, Any] = {}
        self.policy_diagnostic: dict[str, Any] = {}
        self.operator_resume = operator_resume
        self.resume_turn = ""
        self.resume_observed = False
        self.resume_check: dict[str, Any] = {}
        self.completed_turns: list[str] = []
        self.session = ""
        self.stop = stop
        self.restart = restart
        self.turn_identity = turn_identity
        self.attempts: list[dict[str, Any]] = []
        self.events: list[dict[str, Any]] = []
        self.failed_id = ""
        self.failed_turn = ""
        self.failure: dict[str, Any] | None = None
        self.ignored_calls: set[str] = set()

    def event(self, name: str, **fields: Any) -> None:
        self.events.append({"event": name, "time_ns": time.time_ns(), **fields})

    def response(self, body: dict[str, Any], payload: bytes) -> None:
        direct = self.retry_surface == "direct"
        decision = None
        if self.retry_surface and self.failure is not None and len(self.attempts) == 1:
            require(self.turn_identity(body) == self.failed_turn, "Decision moved to another turn")
            decision = decision_tools(body)
            self.decisions.append(decision)
        for call in selected_calls(payload, direct=direct, decision=decision):
            if self.retry_surface:
                tools = decision_tools(body)
                require(
                    tools["bicep"] == direct and tools["dispatcher"] != direct,
                    "Unexpected Bicep tool exposure",
                )
            require(len(self.attempts) < 3, "Bicep recovery attempt budget exhausted")
            require(
                all(replay_id(item["id"]) != replay_id(call["id"]) for item in self.attempts),
                "Model reused a tool-call identity",
            )
            turn = self.turn_identity(body)
            call["turn"] = turn
            if not self.attempts:
                if self.check_prompt:
                    require(
                        self.policy_check.get("turn") == fingerprint(turn),
                        "Initial retry policy was not observed on this turn",
                    )
                require(
                    call["arguments"] == {"files": [{"path": "main.bicep", "content": INVALID}]},
                    "Fault requires the exact invalid source",
                )
                self.failed_id, self.failed_turn = call["id"], turn
                self.stop()
                self.event("worker_stopped", call=fingerprint(call["id"]), turn=fingerprint(turn))
            elif len(self.attempts) == 1:
                require(self.failure is not None, "Retry selected before the observed failure")
                if self.operator_resume:
                    require(
                        self.resume_observed and turn == self.resume_turn, "Missing operator resume"
                    )
                else:
                    require(turn == self.failed_turn, "Retry moved to another user turn")
                require(
                    call["arguments"] == self.attempts[0]["arguments"],
                    "Retry changed the interrupted source",
                )
                self.event("retry_selected", call=fingerprint(call["id"]), turn=fingerprint(turn))
            else:
                require(
                    turn not in {self.failed_turn, self.resume_turn},
                    "Unexpected extra call in the recovery turn",
                )
                if self.operator_resume:
                    require(len(self.completed_turns) == 2, "Repair preceded completed resume")
                self.event("repair_selected", call=fingerprint(call["id"]), turn=fingerprint(turn))
            self.attempts.append(call)

    def request(self, body: dict[str, Any]) -> None:
        if self.check_prompt and (
            len(self.attempts) < 2 or self.turn_identity(body) == self.failed_turn
        ):
            observed_ns = self.policy_check.get("time_ns", time.time_ns())
            messages = body["messages"]
            users = [i for i, message in enumerate(messages) if message.get("role") == "user"]
            context = temporal_context(observed_ns, fork=self.fork) if len(users) == 2 else None
            expected_context = context
            if self.fork and context:
                require(self.initial_runtime_suffix, "Missing fork runtime identity")
                expected_context = context + self.initial_runtime_suffix
            require(
                (not self.fork and len(users) == 1)
                or (
                    context is not None
                    and users[1] == users[0] + 1
                    and messages[users[0 if self.fork else 1]]
                    == {"role": "user", "content": expected_context}
                ),
                "Initial retry policy requires one user message",
            )
            context_hash = hashlib.sha256(context.encode()).hexdigest() if context else None
            require(
                not self.policy_check or self.policy_check["context_sha256"] == context_hash,
                "Initial policy context changed",
            )
            content, content_format = user_text(body)
            turn = self.turn_identity(body)
            prompt = INITIAL_RETRY_PROMPT if self.initial_retry_policy else INITIAL_PROMPT
            expected = prompt + " sample-turn=" + turn
            actual = content if isinstance(content, str) else ""
            offset = actual.find(expected)
            mismatch = 0
            for left, right in zip(actual, expected, strict=False):
                if left != right:
                    break
                mismatch += 1
            suffix = actual[len(expected) :] if actual.startswith(expected) else ""
            runtime_keys = (
                "name",
                "agent",
                "session",
                "sessionUrl",
                "host",
                "repo",
                "os",
                "arch",
                "node",
                "active_node",
                "active_node_identity",
                "model",
                "default_model",
                "shell",
                "channel",
                "channel_capabilities",
                "capabilities",
                "thinking",
            )
            runtime_fields = dict(
                field.split("=", 1)
                for field in suffix.removeprefix("\n\nRuntime: ").split(" | ")
                if "=" in field
            )
            expected_fields = dict(
                field.split("=", 1)
                for field in self.initial_runtime_suffix.removeprefix("\n\nRuntime: ").split(" | ")
                if "=" in field
            )
            known_values = {
                "main",
                "sample/sample",
                "sample",
                "webchat",
                "markdowndetails",
                "none",
                "bash",
                "sh",
                "pwsh",
                "off",
                "unknown",
            }
            self.policy_diagnostic = {
                "runtime_header": suffix.startswith("\n\nRuntime: "),
                "expected_runtime_length": len(self.initial_runtime_suffix),
                "runtime_field_matches": {
                    key: runtime_fields[key] == expected_fields.get(key)
                    for key in runtime_keys
                    if key in runtime_fields
                },
                "unknown_runtime_fields": sum(key not in runtime_keys for key in runtime_fields),
                "runtime_field_order": [
                    key if key in runtime_keys else "other" for key in runtime_fields
                ],
                "runtime_known_values": {
                    key: value if value in known_values else "other"
                    for key, value in runtime_fields.items()
                    if key
                    in {
                        "agent",
                        "active_node",
                        "active_node_identity",
                        "model",
                        "default_model",
                        "channel",
                        "channel_capabilities",
                        "shell",
                        "thinking",
                    }
                },
                "content_format": content_format,
                "actual_sha256": fingerprint(actual),
                "actual_length": len(actual),
                "expected_length": len(expected),
                "initial_prompt_present": INITIAL_PROMPT in actual,
                "policy_present": RETRY_POLICY.strip() in actual,
                "prefix_length": offset if offset >= 0 else None,
                "suffix_length": len(actual) - offset - len(expected) if offset >= 0 else None,
                "first_mismatch": mismatch,
                "timestamp_newline": bool(re.match(r"^\[[^\]\n]* UTC\]\n", actual)),
                "timestamp_space": bool(re.match(r"^\[[^\]\n]* UTC\] ", actual)),
                "whitespace_matches": " ".join(actual.split()) == " ".join(expected.split()),
                "mismatch_kind": {
                    "\n": "newline",
                    "\r": "carriage-return",
                    "\t": "tab",
                    " ": "space",
                    '"': "double-quote",
                    "'": "single-quote",
                }.get(actual[mismatch : mismatch + 1], "other"),
            }
            require(
                isinstance(content, str)
                and (
                    actual == expected
                    or (not self.fork and actual == expected + self.initial_runtime_suffix)
                ),
                "Initial retry policy prompt changed",
            )
            runtime_hash = (
                fingerprint(self.initial_runtime_suffix)
                if self.fork or actual != expected
                else None
            )
            if not self.policy_check:
                self.policy_check = {
                    "content_format": content_format,
                    "turn": fingerprint(turn),
                    "prompt_sha256": fingerprint(prompt),
                    "runtime_sha256": runtime_hash,
                    "context_sha256": context_hash,
                    "time_ns": observed_ns,
                }
            require(self.policy_check["turn"] == fingerprint(turn), "Initial policy turn changed")
            require(
                self.policy_check["runtime_sha256"] == runtime_hash,
                "Initial policy runtime changed",
            )
        if self.operator_resume and self.resume_turn and not self.resume_observed:
            content, content_format = user_text(body)
            self.resume_check = {
                "content_format": content_format,
                "turn_matches": self.turn_identity(body) == self.resume_turn,
                "prompt_matches": isinstance(content, str)
                and content.strip() == RESUME_PROMPT + " sample-turn=" + self.resume_turn,
            }
            require(self.resume_check["turn_matches"], "Resume reached another turn")
            require(self.resume_check["prompt_matches"], "Operator resume prompt changed")
            self.resume_observed = True
            self.event("operator_resume_observed", turn=fingerprint(self.resume_turn))
        if not self.failed_id or self.failure is not None:
            return
        messages = conversation_messages(body["messages"])
        found = [
            message
            for message in messages
            if message.get("role") == "tool"
            and message.get("tool_call_id") == replay_id(self.failed_id)
        ]
        if not found:
            return
        require(len(found) == 1, "Repeated interrupted tool result")
        require(self.turn_identity(body) == self.failed_turn, "Failure moved to another turn")
        raw = found[0]["content"]
        require(isinstance(raw, str), "Missing failed tool message")
        end = raw.rindex("}")
        if self.worker_readiness:
            pairs = json.loads(raw[raw.index("{") : end + 1], object_pairs_hook=list)
            require(
                len(pairs) == 4
                and {key for key, _ in pairs} == {"tool", "status", "delivery", "error"},
                "Unexpected delivery evidence for worker readiness",
            )
            projected = dict(pairs)
        else:
            projected = json.loads(raw[raw.index("{") : end + 1])
        require(
            isinstance(projected, dict)
            and (
                bool(projected.get("error")) or projected.get("result", {}).get("isError") is True
            ),
            "Interrupted call did not produce an explicit tool error",
        )
        signal = failure_signal(projected)
        if self.retry_surface:
            error = "direct_error" if self.retry_surface == "direct" else "dispatch_error"
            require(signal[error] and not signal["result_present"], "Wrong interrupted tool")
        if self.worker_readiness:
            require(
                isinstance(projected["error"], str)
                and signal["delivery_not_sent"]
                and signal["external_api"],
                "Unexpected delivery evidence for worker readiness",
            )
        self.failure = {
            "call": fingerprint(self.failed_id),
            "turn": fingerprint(self.failed_turn),
            "message_sha256": fingerprint(raw),
        }
        self.event("failure_observed", signal=signal, **self.failure)
        self.restart()
        if self.worker_readiness:
            # Only the first decision gets this observation. Preserve the Gateway's error verbatim.
            annotated = raw[:end] + ', "worker_ready": true' + raw[end:]
            found[0]["content"] = annotated
            self.event(
                "worker_ready", readiness_attached=True, message_sha256=fingerprint(annotated)
            )
        else:
            self.event("worker_ready")
        self.ignored_calls.add(replay_id(self.failed_id))

    @property
    def profile(self) -> str:
        if self.retry_surface:
            prefix = "scripted" if self.scripted else "pre-admission"
            return f"{prefix}-{self.retry_surface}-restart-v1"
        if self.worker_readiness:
            return (
                "scripted-worker-readiness-v1"
                if self.scripted
                else "pre-admission-worker-readiness-v1"
            )
        if self.scripted:
            return "scripted-worker-restart-v1"
        if self.initial_retry_policy:
            return "pre-admission-initial-retry-policy-v1"
        return (
            "pre-admission-operator-resume-v1"
            if self.operator_resume
            else "pre-admission-worker-restart-v1"
        )

    def complete_turn(self, turn: str, session: str, compiler_results: int) -> None:
        """Bind each completed operator-profile turn to one unchanged Gateway session."""
        require(self.operator_resume, "Turn completion requires the operator profile")
        require(len(self.attempts) == len(self.completed_turns) + 1, "Unexpected turn completion")
        require(self.attempts[-1]["turn"] == turn, "Completed another turn")
        require(self.failure is not None, "Turn completed before the observed failure")
        require(
            self.events[-1]["event"] in {"worker_ready", "retry_selected", "repair_selected"},
            "Turn completed before its recovery phase",
        )
        require(
            compiler_results == (0 if not self.completed_turns else 1),
            "Unexpected completed-turn compiler count",
        )
        require(
            bool(session) and (not self.session or session == self.session),
            "Gateway session changed",
        )
        self.session = session
        self.completed_turns.append(turn)
        self.event(
            "turn_completed",
            turn=fingerprint(turn),
            session=fingerprint(session),
            compiler_results=compiler_results,
        )

    def resume(self, turn: str, session: str) -> None:
        """Authorize one explicit user turn after readiness and the interrupted turn's end."""
        require(
            self.operator_resume
            and len(self.completed_turns) == 1
            and len(self.attempts) == 1
            and not self.resume_turn,
            "Resume requires one completed interrupted turn",
        )
        require(session == self.session, "Gateway session changed")
        require(
            turn != self.failed_turn and re.fullmatch(r"[0-9a-f]{32}", turn),
            "Resume requires a distinct turn",
        )
        self.resume_turn = turn
        self.event(
            "operator_resume_requested",
            turn=fingerprint(turn),
            session=fingerprint(session),
            prompt_sha256=fingerprint(RESUME_PROMPT),
        )

    def result(self) -> dict[str, Any]:
        require(len(self.attempts) == 3 and self.failure is not None, "Incomplete model recovery")
        require(
            [item["event"] for item in self.events]
            == (
                [
                    "worker_stopped",
                    "failure_observed",
                    "worker_ready",
                    "turn_completed",
                    "operator_resume_requested",
                    "operator_resume_observed",
                    "retry_selected",
                    "turn_completed",
                    "repair_selected",
                    "turn_completed",
                ]
                if self.operator_resume
                else [
                    "worker_stopped",
                    "failure_observed",
                    "worker_ready",
                    "retry_selected",
                    "repair_selected",
                ]
            ),
            "Invalid worker recovery order",
        )
        return {
            "profile": self.profile,
            "attempts": len(self.attempts),
            "failed_attempts": 1,
            "same_turn_retry": not self.operator_resume,
            **({"resume_check": self.resume_check} if self.operator_resume else {}),
            **(
                {"policy_check": self.policy_check, "policy_diagnostic": self.policy_diagnostic}
                if self.check_prompt
                else {}
            ),
            "events": self.events,
        }


def check_container_events(
    events: list[dict[str, Any]], scope: str, ready_ns: int
) -> dict[str, int]:
    """Require exactly two distinct executions, both created after restart and removed."""
    creates: dict[str, int] = {}
    destroys: dict[str, int] = {}
    for event in events:
        if event.get("Action") not in {"create", "destroy"}:
            continue
        require(event.get("Type") == "container", "Unexpected Docker event type")
        require(
            event.get("Actor", {}).get("Attributes", {}).get("maf-sandbox.scope") == scope,
            "Docker event belongs to another owner",
        )
        target = event.get("Actor", {}).get("ID")
        stamp = event.get("timeNano")
        require(isinstance(target, str) and len(target) == 64, "Missing container identity")
        if type(stamp) is not int or stamp <= ready_ns:
            raise RuntimeError("Execution predates worker readiness")
        collection = creates if event["Action"] == "create" else destroys
        require(target not in collection, "Repeated container lifecycle event")
        collection[target] = stamp
    require(len(creates) == 2 and creates.keys() == destroys.keys(), "Unexpected execution count")
    require(all(creates[key] < destroys[key] for key in creates), "Invalid disposal order")
    return {"created": len(creates), "destroyed": len(destroys)}
