"""Hosted evidence excludes private state and refuses incomplete cleanup."""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize("published", [False, True])
def test_collector_identifies_numbered_launcher_without_replacing_harness(
    tmp_path, monkeypatch, published
):
    root = Path(__file__).resolve().parents[1]
    output = tmp_path / "evidence.md"
    args = ["report", "--output", str(output)] + (["--published"] if published else [])
    monkeypatch.setattr(sys, "argv", args)
    monkeypatch.chdir(root)
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setattr(report, "command", lambda *args: "{}" if args[0] == "docker" else "version")
    monkeypatch.setattr(report, "collect", lambda *args, **kwargs: ({}, True))
    assert report.main() == 0
    evidence = json.loads(output.read_text().split("```json\n")[1].split("\n```")[0])
    assert evidence["sample_sha256"] == report.digest(
        root / "samples/experimental/openclaw_bicep_e2e/agent.py"
    )
    if published:
        assert evidence["launcher_sha256"] == report.digest(
            root / "samples/24_openclaw_bicep/agent.py"
        )
        assert evidence["profile"] == "published-smoke-v1"
    else:
        assert "launcher_sha256" not in evidence and "profile" not in evidence


_spec = importlib.util.spec_from_file_location(
    "report_openclaw_hosted",
    Path(__file__).resolve().parents[1] / "scripts/report_openclaw_hosted.py",
)
assert _spec and _spec.loader
report = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(report)


def sample():
    return {
        "passed": True,
        "openclaw": "2026.11.10",
        "owned_empty": True,
        "owner_lock_released": True,
        "processes_stopped": True,
        "mode": "smoke",
        "actual_model": False,
        "cleanup_errors": [],
        "turns": [
            {"calls": 1, "completed": True, "verdict": verdict, "cleanup": "confirmed"}
            for verdict in ("invalid", "valid")
        ],
        "artifact": {
            "versions": {"maf-sandbox-mcp": "0.2.0"},
            "modules": {"server.py": "a" * 64},
            "wheel_sha256": "b" * 64,
        },
    }


def test_only_allowlisted_evidence_is_published():
    value = sample()
    value["worker_token"] = "PRIVATE_SENTINEL"
    value["error"] = "PRIVATE_SENTINEL"
    value["artifact"]["private_path"] = "PRIVATE_SENTINEL"
    value["turns"][0]["source"] = "PRIVATE_SENTINEL"
    public, accepted = report.observations(value)
    assert accepted
    assert "PRIVATE_SENTINEL" not in json.dumps(public)


@pytest.mark.parametrize(
    "field", ["passed", "owned_empty", "owner_lock_released", "processes_stopped"]
)
def test_missing_cleanup_evidence_refuses(field):
    value = sample()
    value.pop(field)
    assert not report.observations(value)[1]


@pytest.mark.parametrize("change", ["model", "cleanup", "turn", "verdict", "wheel"])
def test_non_smoke_or_incomplete_results_refuse(change):
    value = copy.deepcopy(sample())
    if change == "model":
        value["actual_model"] = True
    elif change == "cleanup":
        value["cleanup_errors"] = ["PRIVATE_SENTINEL"]
    elif change == "turn":
        value["turns"].pop()
    elif change == "verdict":
        value["turns"][0]["verdict"] = "valid"
    else:
        value["artifact"].pop("wheel_sha256")
    public, accepted = report.observations(value)
    assert not accepted
    assert "PRIVATE_SENTINEL" not in json.dumps(public)


def test_independent_inventory_refuses_leftovers(tmp_path: Path, monkeypatch):
    (tmp_path / "report.json").write_text(json.dumps(sample()))
    (tmp_path / "tool-evidence.jsonl").write_text("private evidence")
    (tmp_path / "owner").mkdir()
    (tmp_path / "owner/owner").write_text("a" * 32)
    commands = []

    def command(*args):
        commands.append(args)
        return "owned-container"

    monkeypatch.setattr(report, "command", command)
    public, accepted = report.collect(tmp_path)
    assert not accepted
    assert public["independent_owned_container_count"] == 1
    assert commands == [
        ("docker", "ps", "-aq", "--filter", "label=maf-sandbox.scope=openclaw-bicep-" + "a" * 32)
    ]


def model_sample():
    value = sample()
    value.update(mode="model", actual_model=True)
    value["turns"][1]["calls"] = 3
    value["provider"] = {
        "requests": 6,
        "forwarded_responses": 6,
        "error_count": 0,
        "upstream_failures": [],
        "endpoint_sha256": "c" * 64,
        "requested_model_sha256": "d" * 64,
        "response_model_sha256": ["e" * 64],
        "max_requests": 32,
        "max_completion_tokens": 4096,
        "reasoning_effort": "none",
    }
    return value


def test_setup_failure_preserves_bounded_diagnostics_without_owner(tmp_path: Path):
    value = {
        "passed": False,
        "phase": "worker-install",
        "error_type": "CalledProcessError",
        "setup_exit_code": 1,
        "setup_error_codes": ["No solution found"],
        "error": "PRIVATE_SENTINEL",
    }
    (tmp_path / "report.json").write_text(json.dumps(value))
    public, accepted = report.collect(tmp_path, "model")
    assert not accepted
    assert public["phase"] == "worker-install"
    assert public["setup_exit_code"] == 1
    assert public["collection_error_type"] == "FileNotFoundError"
    assert "PRIVATE_SENTINEL" not in json.dumps(public)


def test_model_profile_allows_verified_repairs_without_weakening_smoke():
    value = model_sample()
    value["provider"]["key"] = "PRIVATE_SENTINEL"
    value["provider"]["endpoint"] = "PRIVATE_SENTINEL"
    public, accepted = report.observations(value, "model")
    assert accepted and public["turns"][1]["calls"] == 3
    assert "PRIVATE_SENTINEL" not in json.dumps(public)
    assert not report.observations(value)[1]
    assert not report.observations(sample(), "model")[1]
    value = sample()
    value["turns"][1]["calls"] = 3
    assert not report.observations(value)[1]


@pytest.mark.parametrize(
    "field,value",
    [
        ("requests", 0),
        ("requests", 33),
        ("requests", True),
        ("forwarded_responses", 5),
        ("error_count", 1),
        ("upstream_failures", [{"status": 400}]),
        ("max_requests", 64),
        ("max_completion_tokens", 8192),
        ("reasoning_effort", "provider-default"),
        ("response_model_sha256", []),
        ("requested_model_sha256", None),
        ("endpoint_sha256", None),
    ],
)
def test_model_profile_requires_complete_bounded_forwarding(field, value):
    result = model_sample()
    result["provider"][field] = value
    assert not report.observations(result, "model")[1]


@pytest.mark.parametrize(
    "field,value",
    [
        ("calls", 0),
        ("calls", True),
        ("calls", -1),
        ("calls", 33),
        ("completed", False),
        ("cleanup", "unknown"),
        ("verdict", "invalid"),
    ],
)
def test_model_profile_refuses_incomplete_turns(field, value):
    result = model_sample()
    result["turns"][1][field] = value
    assert not report.observations(result, "model")[1]


@pytest.mark.parametrize("projection", ["details", "text"])
@pytest.mark.parametrize(
    "diagnostic,signals",
    [
        ("PRIVATE_SENTINEL", []),
        ("Error: timed out after 120s PRIVATE_SENTINEL", ["timeout"]),
        ("Request deadline exceeded. PRIVATE_SENTINEL", ["timeout"]),
        ("Error: exec failed PRIVATE_SENTINEL", ["exec-failed"]),
        ("Error: could not parse SARIF output PRIVATE_SENTINEL", ["sarif-unparseable"]),
        ("Validation failed. PRIVATE_SENTINEL", ["validation-failed"]),
    ],
)
def test_incomplete_compiler_observations_keep_only_fixed_signals(projection, diagnostic, signals):
    value = {"completed": False, "status": "incomplete", "diagnostics": diagnostic}
    result = (
        {"details": {"structuredContent": value}}
        if projection == "details"
        else {"content": [{"text": "structuredContent:\n" + json.dumps(value)}]}
    )
    public = report.compiler_observation(json.dumps({"projected": {"result": result}}))
    assert public == {
        "projection": "structured",
        "completed": "false",
        "status": "incomplete",
        "diagnostics_format": "text",
        "failure_signals": signals,
    }
    assert "PRIVATE_SENTINEL" not in json.dumps(public)


@pytest.mark.parametrize(
    "line",
    [
        "PRIVATE_SENTINEL",
        "null",
        "[]",
        '{"projected": {"result": null}}',
        '{"projected": {"result": {"content": []}}}',
        '{"projected": {"result": {"content": [{"text": "PRIVATE_SENTINEL"}]}}}',
        '{"projected": {"result": {"details": {"structuredContent": "PRIVATE_SENTINEL"}}}}',
    ],
)
def test_malformed_compiler_projection_remains_unknown(line):
    assert report.compiler_observation(line) == {"projection": "unavailable"}


def test_compiler_observation_does_not_copy_untrusted_fields():
    value = {
        "completed": 1,
        "status": "PRIVATE_SENTINEL",
        "diagnostics": {"secret": "PRIVATE_SENTINEL"},
        "private": "PRIVATE_SENTINEL",
    }
    public = report.compiler_observation(
        json.dumps({"projected": {"result": {"details": {"structuredContent": value}}}})
    )
    assert public["completed"] == public["status"] == "unknown"
    assert public["diagnostics_format"] == "unavailable"
    assert public["failure_signals"] == []
    assert "PRIVATE_SENTINEL" not in json.dumps(public)


@pytest.mark.parametrize("mode", ["smoke", "model"])
def test_failed_compiler_diagnostics_are_bounded_and_do_not_qualify(tmp_path, monkeypatch, mode):
    value = sample() if mode == "smoke" else model_sample()
    value.update(passed=False, turns=[], error_code="compiler-incomplete")
    (tmp_path / "report.json").write_text(json.dumps(value))
    (tmp_path / "owner").mkdir()
    (tmp_path / "owner/owner").write_text("a" * 32)
    result = {
        "completed": False,
        "status": "incomplete",
        "diagnostics": "exec failed PRIVATE_SENTINEL",
    }
    line = json.dumps({"projected": {"result": {"details": {"structuredContent": result}}}})
    path = tmp_path / "tool-evidence.jsonl"
    path.write_text((line + "\n") * 40)
    monkeypatch.setattr(report, "command", lambda *args: "")
    public, accepted = report.collect(tmp_path, mode)
    assert not accepted
    assert public["error_code"] == "compiler-incomplete"
    assert public["tool_evidence_sha256"] == report.digest(path)
    assert len(public["compiler_diagnostics"]) == 32
    assert all(
        item["failure_signals"] == ["exec-failed"] for item in public["compiler_diagnostics"]
    )
    assert "PRIVATE_SENTINEL" not in json.dumps(public)


def test_collector_requires_the_independently_verified_build_and_filters_untrusted_fields():
    value = sample()
    build = {
        "version": "2026.12.21",
        "commit": "a" * 40,
        "repository": "https://github.com/antsok/openclaw.git",
        "build_sha256": "b" * 64,
    }
    assert not report.observations(value, build=build)[1]
    value.update(openclaw=build["version"], openclaw_build=build.copy())
    public, accepted = report.observations(value, build=build)
    assert accepted and public["openclaw_build"] == build
    assert not report.observations(value)[1]
    for key in (*build, "extra"):
        value["openclaw_build"] = {**build, key: "private-sentinel"}
        public, accepted = report.observations(value, build=build)
        assert not accepted and "private-sentinel" not in json.dumps(public)
    value["openclaw_build"] = build
    value["openclaw"] = "2026.11.10"
    assert not report.observations(value, build=build)[1]
    assert not report.observations(value)[1]
