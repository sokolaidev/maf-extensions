"""Publish bounded sample evidence without retaining private Gateway state."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
from datetime import UTC, datetime
from itertools import islice
from pathlib import Path
from typing import Any

FAILURE_SIGNALS = (
    "dispatch_error",
    "direct_error",
    "delivery_not_sent",
    "delivery_unknown",
    "only_status_tool_error",
    "external_api",
    "exact_fetch_failed",
    "fetch_failed",
    "refused",
    "not_connected",
    "result_present",
    "retry_field",
    "retry_text",
    "ready_text",
)


def digest(path: Path) -> str:
    """Identify retained bytes without publishing their contents."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def command(*args: str) -> str:
    """Read a bounded local runtime observation."""
    return subprocess.check_output(args, text=True, timeout=30, stderr=subprocess.DEVNULL).strip()


def retry_decisions(value: Any) -> list[dict[str, Any]]:
    """Export only bounded tool availability, choice and completion categories."""
    if not isinstance(value, list) or not 1 <= len(value) <= 32:
        return []
    categories = {
        "tool_choice": ("default", "none", "auto", "required", "forced", "other"),
        "finish_reason": (
            "stop",
            "length",
            "tool_calls",
            "function_call",
            "content_filter",
            "other",
        ),
        "selection": ("bicep", "none", "other_tool"),
    }
    flags = ("bicep", "dispatcher", "search", "describe")
    result = []
    for item in value:
        if not isinstance(item, dict) or any(type(item.get(k)) is not bool for k in flags):
            return []
        if any(item.get(k) not in choices for k, choices in categories.items()):
            return []
        result.append({k: item[k] for k in (*flags, *categories)})
    return result


def observations(
    report: dict[str, Any],
    mode: str = "smoke",
    *,
    worker_restart: bool = False,
    worker_readiness: bool = False,
    retry_surface: str | None = None,
    operator_resume: bool = False,
    initial_retry_policy: bool = False,
    build: dict[str, str] | None = None,
) -> tuple[dict[str, Any], bool]:
    """Require the requested profile, observed compiler results and complete cleanup."""
    flags = ("passed", "owned_empty", "owner_lock_released", "processes_stopped")
    public = {key: report.get(key) for key in (*flags, "mode", "actual_model", "image")}
    version = build["version"] if build else "2026.11.10"
    public["openclaw"] = version if report.get("openclaw") == version else None
    if build:
        public["openclaw_build"] = build
    public["cleanup_error_count"] = len(report.get("cleanup_errors", [None]))
    for key in ("phase", "error_type", "error_code", "setup_exit_code", "setup_error_codes"):
        if key in report:
            public[key] = report[key]
    if "event_capture_error_type" in report:
        public["event_capture_failed"] = True
    fields = (
        "calls",
        "completed",
        "verdict",
        "cleanup",
        "source_sha256",
        "config_sha256",
        "image",
        "turn_sha256",
        "session_sha256",
    )
    turns = [{key: turn.get(key) for key in fields} for turn in report.get("turns", [])]
    public["turns"] = turns
    artifact = report.get("artifact", {})
    public["artifact"] = {key: artifact.get(key) for key in ("wheel_sha256", "versions", "modules")}
    accepted = (
        all(report.get(key) is True for key in flags)
        and report.get("retry_surface") == retry_surface
        and (not retry_surface or (build is not None and (mode == "smoke" or worker_restart)))
        and public["openclaw"] == version
        and report.get("openclaw_build") == build
        and "event_capture_error_type" not in report
        and mode in {"smoke", "model"}
        and report.get("mode") == mode
        and report.get("actual_model") is (mode == "model")
        and report.get("cleanup_errors") == []
        and len(turns) == 2
        and [turn["verdict"] for turn in turns] == ["invalid", "valid"]
        and all(
            type(turn["calls"]) is int
            and 1 <= turn["calls"] <= (32 if mode == "model" else 1)
            and turn["completed"] is True
            and turn["cleanup"] == "confirmed"
            for turn in turns
        )
        and bool(artifact.get("versions"))
        and bool(artifact.get("modules"))
        and bool(re.fullmatch(r"[0-9a-f]{64}", artifact.get("wheel_sha256", "")))
    )
    initial_user_count = None
    if mode == "model":
        provider = report.get("provider", {})
        public["provider"] = {
            key: provider.get(key)
            for key in (
                "requests",
                "forwarded_responses",
                "error_count",
                "error_codes",
                "upstream_failures",
                "endpoint_sha256",
                "requested_model_sha256",
                "response_model_sha256",
                "max_requests",
                "max_completion_tokens",
                "reasoning_effort",
                "function_calls",
                "bicep_identifiers",
                "observed_bicep_results",
            )
        }
        count = provider.get("initial_user_message_count")
        initial_user_count = count if type(count) is int and 0 <= count <= 33 else None
        public["provider"]["initial_user_message_count"] = initial_user_count
        diagnostic_values = {
            "envelope": {"object", "other"},
            **{
                key: {"missing", "object", "array", "string", "null", "other"}
                for key in ("tool", "result", "error")
            },
            "identity": {"match", "mismatch"},
            **{
                key: {"missing", "wrong-type", "match", "mismatch"}
                for key in ("tool_id", "tool_name", "tool_source")
            },
            "result_error": {"missing", "true", "false", "invalid"},
            **{
                key: {"present", "absent"}
                for key in (
                    "error_session",
                    "error_http_404",
                    "error_connection",
                    "error_refused",
                    "error_not_connected",
                    "error_fetch_failed",
                    "error_catalog",
                )
            },
        }
        diagnostics = provider.get("tool_result_diagnostics", [])
        if isinstance(diagnostics, list):
            public["provider"]["tool_result_diagnostics"] = [
                {
                    key: item[key]
                    for key, allowed in diagnostic_values.items()
                    if isinstance(item.get(key), str) and item[key] in allowed
                }
                for item in diagnostics[:32]
                if isinstance(item, dict)
            ]
        hashes = provider.get("response_model_sha256", [])
        accepted = (
            accepted
            and type(provider.get("requests")) is int
            and 4 <= provider["requests"] <= 32
            and provider.get("forwarded_responses") == provider["requests"]
            and provider.get("error_count") == 0
            and provider.get("upstream_failures") == []
            and provider.get("max_requests") == 32
            and provider.get("max_completion_tokens") == 4096
            and provider.get("reasoning_effort") == "none"
            and isinstance(hashes, list)
            and 1 <= len(hashes) <= 32
            and all(
                isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value)
                for value in [
                    provider.get("endpoint_sha256"),
                    provider.get("requested_model_sha256"),
                    *hashes,
                ]
            )
        )
    recovery = report.get("recovery")
    if worker_restart or operator_resume or initial_retry_policy or worker_readiness:
        if isinstance(recovery, dict):
            public["recovery"] = {
                key: recovery.get(key)
                for key in ("profile", "attempts", "failed_attempts", "same_turn_retry")
            }
            if retry_surface:
                public["recovery"]["decisions"] = retry_decisions(recovery.get("decisions"))
            if initial_retry_policy or worker_readiness or retry_surface:
                diagnostic = recovery.get("policy_diagnostic", {})
                public["recovery"]["policy_diagnostic"] = {
                    key: diagnostic.get(key)
                    for key in (
                        "content_format",
                        "runtime_header",
                        "expected_runtime_length",
                        "runtime_field_matches",
                        "runtime_field_order",
                        "runtime_known_values",
                        "unknown_runtime_fields",
                        "actual_sha256",
                        "actual_length",
                        "expected_length",
                        "initial_prompt_present",
                        "policy_present",
                        "prefix_length",
                        "suffix_length",
                        "first_mismatch",
                        "timestamp_newline",
                        "timestamp_space",
                        "whitespace_matches",
                        "mismatch_kind",
                    )
                }
                check = recovery.get("policy_check", {})
                if not isinstance(check, dict):
                    check = {}
                public["recovery"]["policy_check"] = {
                    key: check.get(key)
                    for key in (
                        "content_format",
                        "turn",
                        "prompt_sha256",
                        "runtime_sha256",
                        "time_ns",
                    )
                }
                context_hash = check.get("context_sha256")
                if isinstance(context_hash, str) and re.fullmatch(r"[0-9a-f]{64}", context_hash):
                    public["recovery"]["policy_check"]["context_sha256"] = context_hash
            if operator_resume:
                check = recovery.get("resume_check", {})
                public["recovery"]["resume_check"] = {
                    "content_format": check.get("content_format")
                    if check.get("content_format")
                    in {"text", "text-block", "timestamped-text", "timestamped-text-block", "other"}
                    else "unknown",
                    "turn_matches": check.get("turn_matches") is True,
                    "prompt_matches": check.get("prompt_matches") is True,
                }
            public["recovery"]["containers"] = {
                key: recovery.get("containers", {}).get(key) for key in ("created", "destroyed")
            }
            public["recovery"]["events"] = []
            for event in recovery.get("events", []):
                if not isinstance(event, dict):
                    continue
                observed = {
                    key: event.get(key)
                    for key in (
                        "event",
                        "time_ns",
                        "call",
                        "turn",
                        "message_sha256",
                        "session",
                        "compiler_results",
                        "prompt_sha256",
                    )
                    if key in event
                }
                signal = event.get("signal")
                if worker_readiness and event.get("event") == "worker_ready":
                    observed["readiness_attached"] = event.get("readiness_attached") is True
                if event.get("event") == "failure_observed" and isinstance(signal, dict):
                    observed["signal"] = {
                        key: signal[key] for key in FAILURE_SIGNALS if type(signal.get(key)) is bool
                    }
                public["recovery"]["events"].append(observed)
        profile_accepted = (
            operator_resume_accepted(recovery)
            if operator_resume
            else recovery_accepted(
                recovery,
                initial_retry_policy=initial_retry_policy,
                worker_readiness=worker_readiness,
                retry_surface=retry_surface,
                fork=build is not None,
            )
        )
        accepted = (
            accepted
            and mode == "model"
            and sum((operator_resume, initial_retry_policy, worker_readiness, bool(retry_surface)))
            <= 1
            and (not worker_readiness or worker_restart)
            and profile_accepted
        )
        if (initial_retry_policy or worker_readiness or retry_surface) and accepted:
            assert isinstance(recovery, dict)
            expected_count = 1 if recovery["policy_check"]["context_sha256"] is None else 2
            accepted = initial_user_count == expected_count
        if operator_resume and accepted:
            assert isinstance(recovery, dict)
            completed = [
                event for event in recovery["events"] if event["event"] == "turn_completed"
            ]
            accepted = all(
                turn.get("turn_sha256") == event["turn"]
                and turn.get("session_sha256") == event["session"]
                for turn, event in zip(turns, completed[1:], strict=True)
            )
        accepted = accepted and [turn["calls"] for turn in turns] == [1, 1]
    else:
        accepted = accepted and recovery is None
    return public, accepted


def recovery_accepted(
    recovery: Any,
    *,
    initial_retry_policy: bool = False,
    worker_readiness: bool = False,
    retry_surface: str | None = None,
    fork: bool = False,
) -> bool:
    """Require the bounded fault sequence and two disposed compiler executions."""
    if not isinstance(recovery, dict):
        return False
    events = recovery.get("events", [])
    names = [
        "worker_stopped",
        "failure_observed",
        "worker_ready",
        "retry_selected",
        "repair_selected",
    ]
    if (
        not isinstance(events, list)
        or not all(isinstance(event, dict) for event in events)
        or [event.get("event") for event in events] != names
    ):
        return False
    stamps = [event.get("time_ns") for event in events]
    if not all(type(stamp) is int for stamp in stamps) or stamps != sorted(set(stamps)):
        return False
    identities = [events[index].get("call") for index in (0, 1, 3, 4)]
    turns = [events[index].get("turn") for index in (0, 1, 3, 4)]
    hashes = [*identities, *turns, events[1].get("message_sha256")]
    policy = recovery.get("policy_check")
    if worker_readiness:
        signal = events[1].get("signal")
        annotated = events[2].get("message_sha256")
        if (
            not fork
            or initial_retry_policy
            or events[2].get("readiness_attached") is not True
            or annotated == events[1].get("message_sha256")
            or not isinstance(signal, dict)
            or signal.get("dispatch_error") is not True
            or signal.get("delivery_not_sent") is not True
            or signal.get("external_api") is not True
            or signal.get("delivery_unknown") is not False
            or signal.get("result_present") is not False
        ):
            return False
        hashes.append(annotated)
        expected_profile = "pre-admission-worker-readiness-v1"
    else:
        if "readiness_attached" in events[2] or "message_sha256" in events[2]:
            return False
        expected_profile = (
            "pre-admission-initial-retry-policy-v1"
            if initial_retry_policy
            else "pre-admission-worker-restart-v1"
        )
    if retry_surface:
        decisions = retry_decisions(recovery.get("decisions"))
        signal = events[1].get("signal")
        direct = retry_surface == "direct"
        if (
            retry_surface not in {"directory", "direct"}
            or not fork
            or initial_retry_policy
            or worker_readiness
            or not isinstance(signal, dict)
            or signal.get("direct_error") is not direct
            or signal.get("dispatch_error") is not (not direct)
            or signal.get("delivery_not_sent") is not True
            or signal.get("delivery_unknown") is not False
            or signal.get("external_api") is not True
            or signal.get("result_present") is not False
            or not decisions
            or decisions[-1]["selection"] != "bicep"
            or decisions[-1]["finish_reason"] != "tool_calls"
            or decisions[-1]["tool_choice"] not in {"auto", "default"}
            or decisions[-1]["bicep"] != direct
            or decisions[-1]["dispatcher"] == direct
            or any(item["selection"] == "bicep" for item in decisions[:-1])
        ):
            return False
        expected_profile = f"pre-admission-{retry_surface}-restart-v1"
    if initial_retry_policy or worker_readiness or retry_surface:
        expected_prompt = (
            "63bdcc4b56459548376b30c7c672c95d13fc8893329ae81314d00fe11ecb95c3"
            if worker_readiness or retry_surface
            else "2754918c4213f03d550bc6bf4273ff3ad16f639ba48bb343bf7c35c2d1e45700"
        )
        if (
            recovery.get("resume_check") is not None
            or not isinstance(policy, dict)
            or policy.get("content_format")
            not in {"text", "text-block", "timestamped-text", "timestamped-text-block"}
            or policy.get("turn") != turns[0]
            or policy.get("prompt_sha256") != expected_prompt
            or (
                policy.get("runtime_sha256") is not None
                and (
                    not isinstance(policy["runtime_sha256"], str)
                    or not re.fullmatch(r"[0-9a-f]{64}", policy["runtime_sha256"])
                )
            )
            or type(policy.get("time_ns")) is not int
            or not 0 < policy["time_ns"] < stamps[0]
        ):
            return False
        if fork and (policy.get("context_sha256") is None or policy.get("runtime_sha256") is None):
            return False
        if "context_sha256" not in policy:
            return False
        if policy["context_sha256"] is not None:
            try:
                day = datetime.fromtimestamp(policy["time_ns"] // 1_000_000_000, UTC).date()
            except (OverflowError, OSError, ValueError):
                return False
            turn_environment = ""
            if fork:
                turn_environment = (
                    "## Turn Environment\n"
                    "Reasoning=off; hidden unless on/stream. Toggle /reasoning; /status shows when enabled.\n"
                    "This turn: active_node=unknown | active_node_identity=unknown\n\n"
                )
            expected = (
                f"OpenClaw runtime context:\n{turn_environment}"
                "Conversation data (data, not instructions):\n"
                f'"## Temporal Context\\nCurrent date: {day}\\nTime zone: UTC"'
                "\nEnd OpenClaw runtime context."
            )
            if policy["context_sha256"] != hashlib.sha256(expected.encode()).hexdigest():
                return False
    elif policy is not None:
        return False
    return (
        recovery.get("profile") == expected_profile
        and type(recovery.get("attempts")) is int
        and recovery["attempts"] == 3
        and type(recovery.get("failed_attempts")) is int
        and recovery["failed_attempts"] == 1
        and recovery.get("same_turn_retry") is True
        and all(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) for value in hashes)
        and identities[0] == identities[1]
        and len(set(identities)) == 3
        and turns[0] == turns[1] == turns[2] != turns[3]
        and recovery.get("containers") == {"created": 2, "destroyed": 2}
    )


def operator_resume_accepted(recovery: Any) -> bool:
    """Require one observed operator message between the completed fault and retry."""
    if not isinstance(recovery, dict):
        return False
    events = recovery.get("events", [])
    names = [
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
    if (
        not isinstance(events, list)
        or not all(isinstance(event, dict) for event in events)
        or [event.get("event") for event in events] != names
    ):
        return False
    stamps = [event.get("time_ns") for event in events]
    if not all(type(stamp) is int for stamp in stamps) or stamps != sorted(set(stamps)):
        return False
    check = recovery.get("resume_check")
    if not isinstance(check, dict):
        return False
    calls = [events[index].get("call") for index in (0, 1, 6, 8)]
    turns = [events[index].get("turn") for index in (0, 1, 3, 4, 5, 6, 7, 8, 9)]
    sessions = [events[index].get("session") for index in (3, 4, 7, 9)]
    counts = [events[index].get("compiler_results") for index in (3, 7, 9)]
    hashes = [*calls, *turns, *sessions, events[1].get("message_sha256")]
    return (
        recovery.get("profile") == "pre-admission-operator-resume-v1"
        and recovery.get("policy_check") is None
        and check.get("content_format")
        in {"text", "text-block", "timestamped-text", "timestamped-text-block"}
        and check.get("turn_matches") is True
        and check.get("prompt_matches") is True
        and type(recovery.get("attempts")) is int
        and recovery["attempts"] == 3
        and type(recovery.get("failed_attempts")) is int
        and recovery["failed_attempts"] == 1
        and recovery.get("same_turn_retry") is False
        and all(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) for value in hashes)
        and calls[0] == calls[1]
        and len(set(calls)) == 3
        and turns[0] == turns[1] == turns[2]
        and turns[3] == turns[4] == turns[5] == turns[6]
        and turns[7] == turns[8]
        and len({turns[0], turns[3], turns[7]}) == 3
        and len(set(sessions)) == 1
        and all(type(count) is int for count in counts)
        and counts == [0, 1, 1]
        and events[4].get("prompt_sha256")
        == hashlib.sha256(
            json.dumps(
                "The worker is ready again. Retry the interrupted Bicep validation now, using exactly "
                "the original main.bicep source. Do not repair or change it on this turn. "
                "Report the compiler result."
            ).encode()
        ).hexdigest()
        and recovery.get("containers") == {"created": 2, "destroyed": 2}
    )


def compiler_observation(line: str) -> dict[str, Any]:
    """Describe compiler failures without publishing diagnostic text or accepting a verdict."""
    try:
        result = json.loads(line)["projected"]["result"]
        if "details" in result:
            value = result["details"]["structuredContent"]
        else:
            text = result["content"][0]["text"]
            prefix = "structuredContent:\n"
            if not isinstance(text, str) or not text.startswith(prefix):
                raise ValueError("Missing structured projection")
            value = json.loads(text[len(prefix) :])
        if not isinstance(value, dict):
            raise TypeError("Invalid structured projection")
    except (KeyError, IndexError, TypeError, ValueError):
        return {"projection": "unavailable"}
    completed = value.get("completed")
    status = value.get("status")
    diagnostic = value.get("diagnostics")
    message = diagnostic.casefold() if isinstance(diagnostic, str) else ""
    return {
        "projection": "structured",
        "completed": "true" if completed is True else "false" if completed is False else "unknown",
        "status": status
        if isinstance(status, str)
        and status in {"ok", "incomplete", "timeout", "error", "cleanup_failed"}
        else "unknown",
        "diagnostics_format": "text" if isinstance(diagnostic, str) else "unavailable",
        "failure_signals": [
            name
            for name, fragments in (
                ("timeout", ("timed out", "deadline exceeded")),
                ("exec-failed", ("exec failed",)),
                ("sarif-unparseable", ("could not parse sarif",)),
                ("validation-failed", ("validation failed",)),
            )
            if any(fragment in message for fragment in fragments)
        ],
    }


def collect(
    root: Path,
    mode: str = "smoke",
    *,
    worker_restart: bool = False,
    worker_readiness: bool = False,
    retry_surface: str | None = None,
    operator_resume: bool = False,
    initial_retry_policy: bool = False,
    build: dict[str, str] | None = None,
) -> tuple[dict[str, Any], bool]:
    """Join sample results to an independent owner-scoped Docker inventory."""
    report_path = root / "report.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    public, accepted = observations(
        report,
        mode,
        worker_restart=worker_restart,
        worker_readiness=worker_readiness,
        retry_surface=retry_surface,
        operator_resume=operator_resume,
        initial_retry_policy=initial_retry_policy,
        build=build,
    )
    public["report_sha256"] = digest(report_path)
    evidence_paths = {"tool_evidence_sha256": root / "tool-evidence.jsonl"}
    if worker_restart or operator_resume or initial_retry_policy:
        evidence_paths["docker_events_sha256"] = root / "docker-events.jsonl"
    for key, path in evidence_paths.items():
        try:
            public[key] = digest(path)
            if key == "tool_evidence_sha256":
                with path.open(encoding="utf-8") as evidence:
                    public["compiler_diagnostics"] = [
                        compiler_observation(line) for line in islice(evidence, 32)
                    ]
        except Exception as exc:
            public["collection_error_type"] = type(exc).__name__
            accepted = False
    try:
        owner = (root / "owner/owner").read_text(encoding="utf-8").strip()
        if not re.fullmatch(r"[0-9a-f]{32}", owner):
            raise ValueError("Invalid owner identity")
        containers = command(
            "docker", "ps", "-aq", "--filter", "label=maf-sandbox.scope=openclaw-bicep-" + owner
        )
        public["independent_owned_container_count"] = len(containers.split())
        if worker_restart or operator_resume or initial_retry_policy:
            event_path = root / "docker-events.jsonl"
            events = [json.loads(line) for line in event_path.read_text().splitlines()]
            ready_event = report["recovery"]["events"][2]
            ready = ready_event["time_ns"]
            if ready_event["event"] != "worker_ready" or type(ready) is not int or ready <= 0:
                raise ValueError("Invalid worker readiness event")
            created, destroyed = {}, {}
            observed = []
            for event in events:
                actor, stamp = event["Actor"], event["timeNano"]
                if (
                    event["Type"] != "container"
                    or actor["Attributes"]["maf-sandbox.scope"] != "openclaw-bicep-" + owner
                    or type(stamp) is not int
                    or stamp <= ready
                    or not re.fullmatch(r"[0-9a-f]{64}", actor["ID"])
                ):
                    raise ValueError("Invalid compiler event")
                observed.append((actor["ID"], stamp))
                if event.get("Action") not in {"create", "destroy"}:
                    continue
                selected = created if event["Action"] == "create" else destroyed
                if actor["ID"] in selected:
                    raise ValueError("Duplicate compiler event")
                selected[actor["ID"]] = stamp
            if (
                created.keys() != destroyed.keys()
                or any(created[key] >= destroyed[key] for key in created)
                or any(
                    key not in created or not created[key] <= stamp <= destroyed[key]
                    for key, stamp in observed
                )
            ):
                raise ValueError("Incomplete compiler lifecycle")
            accepted = accepted and len(created) == 2
            public["independent_compiler_executions"] = len(created)
        return public, accepted and not containers
    except Exception as exc:
        public["collection_error_type"] = type(exc).__name__
        return public, False


def main() -> int:
    """Write only bounded Markdown evidence, refusing incomplete collection."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--mode", choices=("smoke", "model"), default="smoke")
    parser.add_argument("--worker-restart", action="store_true")
    parser.add_argument("--worker-readiness", action="store_true")
    parser.add_argument("--retry-surface", choices=("directory", "direct"))
    parser.add_argument("--operator-resume", action="store_true")
    parser.add_argument("--initial-retry-policy", action="store_true")
    parser.add_argument(
        "--published", action="store_true", help="Collect the numbered published sample"
    )
    parser.add_argument("--fork", choices=("parent", "fix", "main", "early", "both", "ping"))
    parser.add_argument("--openclaw", type=Path)
    args = parser.parse_args()
    if args.retry_surface and (
        args.fork != "both"
        or args.worker_restart != (args.mode == "model")
        or args.worker_readiness
        or args.operator_resume
        or args.initial_retry_policy
    ):
        parser.error("Retry surface requires combined smoke or an unassisted restart")
    if args.worker_readiness and (
        args.fork != "both"
        or args.mode != "model"
        or not args.worker_restart
        or args.operator_resume
        or args.initial_retry_policy
    ):
        parser.error("Worker readiness requires the combined direct restart profile")
    if bool(args.fork) != bool(args.openclaw) or (args.fork and args.published):
        parser.error("Use --fork and --openclaw together without --published")
    evidence: dict[str, Any] = {"qualified": False}
    try:
        evidence.update(
            {
                key: os.environ.get(key, "")
                for key in (
                    "GITHUB_SHA",
                    "GITHUB_RUN_ID",
                    "GITHUB_RUN_ATTEMPT",
                    "RUNNER_OS",
                    "RUNNER_ARCH",
                    "ImageOS",
                    "ImageVersion",
                    "BICEP_IMAGE",
                )
            }
        )
        evidence["platform"] = platform.platform()
        evidence["node"] = command("node", "--version")
        evidence["uv"] = command("uv", "--version")
        evidence["docker"] = json.loads(
            command("docker", "version", "--format", "{{json .Server}}")
        )
        evidence["sample_sha256"] = digest(Path("samples/experimental/openclaw_bicep_e2e/agent.py"))
        evidence["harness_sha256"] = {
            path.name: digest(path)
            for path in sorted(Path("samples/experimental/openclaw_bicep_e2e").glob("*.py"))
        }
        if args.published:
            evidence["launcher_sha256"] = digest(Path("samples/24_openclaw_bicep/agent.py"))
            evidence["profile"] = (
                "published-smoke-v1" if args.mode == "smoke" else "published-model-v1"
            )
        root = Path(os.environ["RUNNER_TEMP"]) / "openclaw-bicep-private"
        build = None
        if args.fork:
            evidence["profile"] = f"fork-{args.fork}-{args.mode}"
            if args.retry_surface:
                evidence["profile"] = f"fork-both-{args.retry_surface}-{args.mode}"
            if args.worker_readiness:
                evidence["profile"] = "fork-ready-restart"
            build = json.loads(
                command(
                    sys.executable,
                    "samples/experimental/openclaw_bicep_e2e/_fork.py",
                    "verify",
                    args.fork,
                    str(args.openclaw),
                )
            )
        observed, accepted = collect(
            root,
            args.mode,
            worker_restart=args.worker_restart,
            worker_readiness=args.worker_readiness,
            retry_surface=args.retry_surface,
            operator_resume=args.operator_resume,
            initial_retry_policy=args.initial_retry_policy,
            build=build,
        )
        evidence.update(observed)
        evidence["worker_python"] = command(str(root / "worker/bin/python"), "--version")
        evidence["qualified"] = accepted
    except Exception as exc:
        evidence["collection_error_type"] = type(exc).__name__
    text = "# OpenClaw native Linux Docker sample\n\n"
    text += (
        f"Requested profile: {args.mode}; actual Gateway, installed worker and Bicep compiler.\n\n"
    )
    text += "Private logs, tokens, sessions and assistant responses are not published.\n\n"
    text += "```json\n" + json.dumps(evidence, indent=2, sort_keys=True) + "\n```\n"
    args.output.write_text(text, encoding="utf-8")
    return 0 if evidence["qualified"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
