"""Acceptance must come from the Gateway's tool results, never assistant claims."""

from __future__ import annotations

import argparse
import copy
import http.client
import importlib.util
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

SAMPLE = Path(__file__).resolve().parents[1] / "samples/experimental/openclaw_bicep_e2e"


def load_sample() -> Any:
    saved = {
        name: sys.modules.get(name)
        for name in ("_evidence", "_fork", "_provider", "_windows_job", "_worker_restart")
    }
    sys.path.insert(0, str(SAMPLE))
    try:
        for name in saved:
            sys.modules.pop(name, None)
        spec = importlib.util.spec_from_file_location("openclaw_e2e_agent", SAMPLE / "agent.py")
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(SAMPLE))
        for name, previous in saved.items():
            sys.modules.pop(name, None)
            if previous is not None:
                sys.modules[name] = previous


agent = load_sample()
evidence = agent.check_turn.__globals__
TURN = "a" * 32
IMAGE = "sha256:" + "b" * 64
CONFIG = "c" * 64


def record(*, repaired: bool = False) -> dict[str, Any]:
    source = evidence["VALID"] if repaired else evidence["INVALID"]
    return {
        "turn": TURN,
        "arguments": {"files": [{"path": "main.bicep", "content": source}]},
        "projected": {
            "tool": {
                "id": "mcp:bicep:bicep__bicep_validate",
                "name": "bicep__bicep_validate",
                "source": "mcp",
            },
            "result": {
                "content": [{"type": "text", "text": "Compiler diagnostics"}],
                "details": {
                    "structuredContent": {
                        "completed": True,
                        "status": "ok",
                        "verdict": "valid" if repaired else "invalid",
                        "cleanup": "confirmed",
                        "image": IMAGE,
                        "config_sha256": CONFIG,
                        "source_sha256": evidence["digest"](source),
                    }
                },
            },
        },
    }


def check(records: list[dict[str, Any]], *, repaired: bool = False) -> dict[str, Any]:
    return agent.check_turn(records, TURN, repaired=repaired, image=IMAGE, config_hash=CONFIG)


def model_visible_record(*, repaired: bool = False) -> dict[str, Any]:
    item = record(repaired=repaired)
    result = item["projected"]["result"]
    structured = result.pop("details")["structuredContent"]
    result["content"] = [{"type": "text", "text": "structuredContent:\n" + json.dumps(structured)}]
    return item


@pytest.mark.parametrize("repaired", [False, True])
def test_model_visible_projection_accepts_expected_turn(repaired: bool) -> None:
    item = model_visible_record(repaired=repaired)
    assert check([item], repaired=repaired)["calls"] == 1


@pytest.mark.parametrize(
    "field,value",
    [
        ("completed", False),
        ("status", "error"),
        ("verdict", "valid"),
        ("cleanup", "unknown"),
        ("image", "wrong"),
        ("config_sha256", "wrong"),
        ("source_sha256", "wrong"),
    ],
)
def test_model_visible_projection_refuses_wrong_evidence(field: str, value: Any) -> None:
    item = model_visible_record()
    content = item["projected"]["result"]["content"][0]
    structured = json.loads(content["text"].split("\n", 1)[1])
    structured[field] = value
    content["text"] = "structuredContent:\n" + json.dumps(structured)
    with pytest.raises(RuntimeError):
        check([item])


@pytest.mark.parametrize(
    "text",
    [
        "It passed. Cleanup confirmed.",
        "structuredContent:\ninvalid",
        "structuredContent:\n[]",
        "structuredContent:\n{} extra prose",
    ],
)
def test_model_visible_projection_refuses_unstructured_text(text: str) -> None:
    item = model_visible_record()
    item["projected"]["result"]["content"][0]["text"] = text
    with pytest.raises((RuntimeError, ValueError)):
        check([item])


def test_model_visible_projection_does_not_override_present_details() -> None:
    item = model_visible_record()
    item["projected"]["result"]["details"] = {"structuredContent": {"cleanup": "unknown"}}
    with pytest.raises(RuntimeError, match="Cleanup was not confirmed"):
        check([item])


@pytest.mark.parametrize("repaired", [False, True])
def test_compiler_evidence_accepts_expected_turn(repaired: bool) -> None:
    assert check([record(repaired=repaired)], repaired=repaired)["calls"] == 1


@pytest.mark.parametrize(
    "field,value",
    [
        ("completed", False),
        ("status", "error"),
        ("verdict", "valid"),
        ("cleanup", "unknown"),
        ("image", "wrong"),
        ("config_sha256", "wrong"),
        ("source_sha256", "wrong"),
    ],
)
def test_refuse_wrong_compiler_evidence(field: str, value: Any) -> None:
    item = record()
    item["projected"]["result"]["details"]["structuredContent"][field] = value
    with pytest.raises(RuntimeError):
        check([item])


@pytest.mark.parametrize("mutation", ["other_turn", "other_tool", "error", "missing", "prose"])
def test_no_success_without_this_tools_result(mutation: str) -> None:
    item = record()
    if mutation == "other_turn":
        item["turn"] = "d" * 32
    elif mutation == "other_tool":
        item["projected"]["tool"]["name"] = "exec"
    elif mutation == "error":
        item["projected"]["result"]["isError"] = True
    elif mutation == "prose":
        item["projected"]["result"] = {"content": [{"text": "It passed. Cleanup confirmed."}]}
    with pytest.raises((RuntimeError, KeyError)):
        check([] if mutation == "missing" else [item])


@pytest.mark.parametrize(
    "source",
    [
        "",
        "output greeting int = 1",
        "output other string = 'hello'",
        "output greeting string = 'bye'",
        "output greeting int = 'hello'",
    ],
)
def test_repair_must_preserve_requested_value(source: str) -> None:
    item = record(repaired=True)
    item["arguments"]["files"][0]["content"] = source
    item["projected"]["result"]["details"]["structuredContent"]["source_sha256"] = evidence[
        "digest"
    ](source)
    with pytest.raises(RuntimeError):
        check([item], repaired=True)


def test_last_repair_must_validate() -> None:
    failed = record(repaired=True)
    failed["projected"]["result"]["details"]["structuredContent"]["verdict"] = "invalid"
    with pytest.raises(RuntimeError, match="Last repair"):
        check([record(repaired=True), failed], repaired=True)


def messages(item: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {"role": "user", "content": "Validate sample-turn=" + item["turn"]},
        {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": "call_" + item["turn"],
                    "function": {
                        "name": "tool_call",
                        "arguments": json.dumps(
                            {"id": evidence["TOOL"], "args": item["arguments"]}
                        ),
                    },
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "call_" + item["turn"],
            "content": "Tool result:\n" + json.dumps(item["projected"]),
        },
    ]


@pytest.fixture
def provider(tmp_path: Path):
    instance = agent.Provider(tmp_path / "evidence.jsonl", "", "", "")
    instance.start()
    try:
        yield instance
    finally:
        instance.close()


def test_observe_deduplicates_history_and_keeps_original_turn(provider: Any) -> None:
    first = record()
    second = record(repaired=True)
    second["turn"] = "e" * 32
    provider.observe({"messages": messages(first) + messages(second)})
    provider.observe({"messages": messages(first) + messages(second)})
    assert provider.records == [first, second]
    assert len(provider.evidence.read_text().splitlines()) == 2
    altered = copy.deepcopy(first)
    altered["arguments"]["files"][0]["content"] = "changed"
    with pytest.raises(RuntimeError, match="identity was reused"):
        provider.observe({"messages": messages(altered)})


def test_observe_recognizes_the_canonical_mcp_tool_identity(provider: Any) -> None:
    first = record()
    history = messages(first)
    function = history[1]["tool_calls"][0]["function"]
    arguments = json.loads(function["arguments"])
    arguments["id"] = "mcp:bicep:" + evidence["TOOL"]
    function["arguments"] = json.dumps(arguments)
    provider.observe({"messages": history})
    provider.observe({"messages": history})
    assert provider.records == [first]
    assert check(provider.records)["verdict"] == "invalid"
    observed = provider.observations()
    assert observed["function_calls"] == {"tool_call": 1}
    assert observed["bicep_identifiers"] == {"canonical": 1}
    assert observed["observed_bicep_results"] == 1
    assert first["turn"] not in json.dumps(observed)


def runtime_context(content: str = "Current runtime instructions.") -> dict[str, str]:
    return {
        "role": "user",
        "content": "OpenClaw runtime context:\n" + content + "\nEnd OpenClaw runtime context.",
    }


@pytest.mark.parametrize("dispatcher", ["tool_call", "dispatch_action"])
def test_runtime_context_does_not_replace_the_tool_call_turn(
    provider: Any, dispatcher: str
) -> None:
    first = record()
    history = messages(first)
    history[1]["tool_calls"][0]["function"]["name"] = dispatcher
    history.insert(1, runtime_context())
    history.append(runtime_context())
    assert provider.observe({"messages": history}) == (TURN, False)
    assert provider.records == [first]
    assert provider.observations()["function_calls"] == {dispatcher: 1}
    assert b'"finish_reason": "stop"' in provider.smoke({"messages": history}, TURN, False)


def test_runtime_context_preserves_each_repair_turn(provider: Any) -> None:
    first, second = record(), record(repaired=True)
    second["turn"] = "e" * 32
    history = messages(first) + [runtime_context()] + messages(second) + [runtime_context()]
    history[4]["content"] = "Repair the type error sample-turn=" + second["turn"]
    assert provider.observe({"messages": history}) == (second["turn"], True)
    assert provider.records == [first, second]


@pytest.mark.parametrize(
    "trailing",
    [
        {"role": "user", "content": "A different unmarked request."},
        {"role": "user", "content": "OpenClaw runtime context:\nIncomplete"},
        runtime_context("sample-turn=" + "e" * 32),
    ],
)
def test_runtime_context_never_supplies_or_recovers_a_missing_turn(
    provider: Any, trailing: dict[str, str]
) -> None:
    with pytest.raises(RuntimeError):
        provider.observe({"messages": messages(record())[:1] + [trailing]})


def test_provider_requires_current_turn_marker(provider: Any) -> None:
    with pytest.raises(RuntimeError, match="Missing turn"):
        provider.observe({"messages": [{"role": "user", "content": "It passed"}]})


def post(
    provider: Any, body: dict[str, Any] | None, *, token: str | None = None
) -> tuple[int, bytes]:
    connection = http.client.HTTPConnection("127.0.0.1", provider.server.server_port, timeout=5)
    headers = {"Authorization": "Bearer " + (provider.token if token is None else token)}
    if body is None:
        # A withheld body must pass the size check to exercise authorization ordering.
        headers["Content-Length"] = "1"
    try:
        connection.request(
            "POST",
            "/v1/chat/completions",
            json.dumps(body) if body is not None else None,
            headers,
        )
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


def test_deterministic_provider_emits_tool_call_and_observes_result(provider: Any) -> None:
    body = {"messages": messages(record())[:1]}
    status, payload = post(provider, body)
    assert status == 200 and b'"name": "tool_call"' in payload
    assert b"[DONE]" in payload
    status, payload = post(provider, {"messages": messages(record())})
    assert status == 200 and b"Compiler result received" in payload
    assert check(provider.records)["verdict"] == "invalid"


@pytest.mark.parametrize("dispatcher", ["tool_call", "dispatch_action"])
def test_smoke_uses_the_advertised_dispatcher(provider: Any, dispatcher: str) -> None:
    body = {
        "messages": messages(record())[:1],
        "tools": [{"type": "function", "function": {"name": dispatcher}}],
    }
    status, payload = post(provider, body)
    assert status == 200
    assert ('"name": "' + dispatcher + '"').encode() in payload


@pytest.mark.parametrize("tools", [[], [{"function": {"name": "unrelated"}}]])
def test_smoke_refuses_a_missing_dispatcher(provider: Any, tools: list[dict[str, Any]]) -> None:
    body = {"messages": messages(record())[:1], "tools": tools}
    status, _ = post(provider, body)
    assert status == 502
    assert provider.records == []


@pytest.mark.parametrize("with_runtime_context", [False, True])
@pytest.mark.parametrize("reasoning_effort", ["provider-default", "none"])
def test_relay_forwards_to_configured_model_with_its_own_credentials(
    provider: Any, tmp_path: Path, reasoning_effort: str, with_runtime_context: bool
) -> None:
    relay = agent.Provider(
        tmp_path / "relay.jsonl", provider.url, "chosen-model", provider.token, reasoning_effort
    )
    relay.start()
    captured = []
    original = provider.smoke

    def capture(body: dict[str, Any], turn: str, repair: bool) -> bytes:
        captured.append(body)
        return original(body, turn, repair)

    provider.smoke = capture
    history = messages(record())[:1] + ([runtime_context()] if with_runtime_context else [])
    try:
        status, payload = post(
            relay,
            {
                "model": "sample",
                "max_tokens": 100000,
                "reasoning_effort": "high",
                "messages": history,
            },
        )
        assert status == 200 and b"tool_calls" in payload
        assert captured[0]["messages"] == history
        assert captured[0]["model"] == "chosen-model"
        assert captured[0]["max_completion_tokens"] == 4096
        assert "max_tokens" not in captured[0]
        if reasoning_effort == "none":
            assert captured[0]["reasoning_effort"] == "none"
        else:
            assert "reasoning_effort" not in captured[0]
        observed = relay.observations()
        assert observed["reasoning_effort"] == reasoning_effort
        assert observed["requests"] == observed["forwarded_responses"] == 1
        assert observed["error_count"] == 0 and len(observed["response_model_sha256"]) == 1
        assert "chosen-model" not in json.dumps(observed)
        assert provider.token not in json.dumps(observed)
        assert not relay.errors
    finally:
        relay.close()


@pytest.mark.parametrize("change", ["done", "finish", "model", "error"])
def test_model_forwarding_refuses_incomplete_streams(provider: Any, change: str) -> None:
    payload = provider.smoke({"messages": messages(record())[:1]}, TURN, False)
    if change == "done":
        payload = payload.replace(b"data: [DONE]\n\n", b"")
    elif change == "finish":
        payload = payload.replace(b'"finish_reason": "tool_calls"', b'"finish_reason": null')
    elif change == "model":
        payload = payload.replace(b'"model": "sample"', b'"model": ""')
    else:
        payload = b'data: {"error": "refused"}\n\ndata: [DONE]\n\n'
    with pytest.raises(RuntimeError):
        provider.observe_response(payload)
    assert provider.forwarded == 0 and not provider.response_models


def test_upstream_failure_diagnostics_exclude_private_values(provider: Any):
    provider.record_failure(
        400,
        json.dumps(
            {
                "error": {
                    "code": "unsupported_value",
                    "param": "temperature",
                    "message": "PRIVATE_SENTINEL",
                }
            }
        ).encode(),
    )
    provider.record_failure(
        401,
        json.dumps({"error": {"code": "PRIVATE_SENTINEL", "param": "PRIVATE_SENTINEL"}}).encode(),
    )
    provider.record_failure(502, b"PRIVATE_SENTINEL")
    public = provider.observations()
    assert public["upstream_failures"] == [
        {"status": 400, "code": "unsupported_value", "param": "temperature"},
        {"status": 401, "code": "other", "param": "other"},
        {"status": 502, "code": "unrecognized"},
    ]
    assert "PRIVATE_SENTINEL" not in json.dumps(public)


def test_multiple_repairs_require_every_calls_cleanup():
    first, last = record(), record(repaired=True)
    assert check([first, last], repaired=True)["calls"] == 2
    first["projected"]["result"]["details"]["structuredContent"]["cleanup"] = "unknown"
    with pytest.raises(RuntimeError, match="Cleanup"):
        check([first, last], repaired=True)


def test_worker_never_inherits_model_credentials(monkeypatch):
    for key in agent.MODEL_ENV:
        monkeypatch.setenv(key, "PRIVATE_SENTINEL")
    env = agent.worker_environment()
    assert not agent.MODEL_ENV.intersection(env)


def test_provider_refuses_bad_auth_and_exhausted_budget(provider: Any) -> None:
    body = {"messages": messages(record())[:1]}
    # Authorization is rejected before a body upload can complete.
    assert post(provider, None, token="wrong")[0] == 502
    assert provider.requests == 0
    provider.requests = 32
    assert post(provider, body)[0] == 502
    assert not provider.records


@pytest.mark.parametrize(
    "url",
    [
        "http://remote.example/v1",
        "https://user:secret@example.test/v1",
        "https://example.test/v1?key=secret",
        "https://example.test/v1#secret",
    ],
)
def test_model_configuration_refuses_unsafe_urls(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", url)
    monkeypatch.setenv("OPENAI_MODEL", "model")
    monkeypatch.setenv("OPENAI_API_KEY", "key")
    with pytest.raises(RuntimeError):
        agent.model_settings("model")
    assert agent.model_settings("smoke") == ("", "", "")


def test_cleanup_continues_when_provider_shutdown_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class BrokenProvider:
        def __init__(self, *args: Any):
            pass

        def start(self) -> None:
            raise RuntimeError("startup failed")

        def close(self) -> None:
            raise RuntimeError("shutdown failed")

    monkeypatch.setattr(agent, "Provider", BrokenProvider)
    monkeypatch.setattr(agent, "program", lambda name: name)
    monkeypatch.setattr(agent, "install", lambda *args: (tmp_path / "python", tmp_path, {}))
    monkeypatch.setattr(agent, "execute", lambda *args, **kwargs: json.dumps([{"Id": IMAGE}]))
    args = argparse.Namespace(
        mode="smoke", output=tmp_path / "private", image=IMAGE, reasoning_effort="provider-default"
    )
    result = agent.run(args)
    assert not result["passed"]
    assert result["cleanup_errors"] == ["Provider cleanup: RuntimeError"]
    assert result["owned_empty"] is True
    assert json.loads((args.output / "report.json").read_text())["error"] == "startup failed"


def test_provider_cleanup_before_thread_start_does_not_wait(tmp_path: Path) -> None:
    instance = agent.Provider(tmp_path / "evidence.jsonl", "", "", "")
    closer = threading.Thread(target=instance.close, daemon=True)
    closer.start()
    try:
        closer.join(timeout=2)
        assert not closer.is_alive()
        assert instance.server.socket.fileno() == -1
    finally:
        instance.server.server_close()


def test_worker_does_not_inherit_source_path_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PYTHONPATH", "source-tree")
    monkeypatch.setenv("PYTHONHOME", "other-runtime")
    monkeypatch.setenv("DOCKER_CONTEXT", "selected-daemon")
    environment = agent.worker_environment()
    assert "PYTHONPATH" not in environment
    assert "PYTHONHOME" not in environment
    assert environment["PYTHONNOUSERSITE"] == "1"
    assert environment["DOCKER_CONTEXT"] == "selected-daemon"


@pytest.mark.parametrize("prefix,suffix", [(" ", ""), ("", "\n"), ("\n", "\t")])
def test_first_turn_must_match_prompt_bytes(prefix: str, suffix: str) -> None:
    item = record()
    source = prefix + evidence["INVALID"] + suffix
    item["arguments"]["files"][0]["content"] = source
    item["projected"]["result"]["details"]["structuredContent"]["source_sha256"] = evidence[
        "digest"
    ](source)
    with pytest.raises(RuntimeError, match="First turn changed"):
        check([item])


def test_repair_may_change_whitespace() -> None:
    item = record(repaired=True)
    source = "\n  output greeting string = 'hello'\n"
    item["arguments"]["files"][0]["content"] = source
    item["projected"]["result"]["details"]["structuredContent"]["source_sha256"] = evidence[
        "digest"
    ](source)
    assert check([item], repaired=True)["verdict"] == "valid"


def wait_file(path: Path) -> str:
    end = time.monotonic() + 15
    while time.monotonic() < end:
        if path.exists() and path.read_text():
            return path.read_text()
        time.sleep(0.02)
    raise AssertionError("Child did not publish readiness")


def alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes
        import ctypes.wintypes

        api = ctypes.WinDLL("kernel32", use_last_error=True)
        api.OpenProcess.argtypes = [
            ctypes.wintypes.DWORD,
            ctypes.wintypes.BOOL,
            ctypes.wintypes.DWORD,
        ]
        api.OpenProcess.restype = ctypes.wintypes.HANDLE
        api.WaitForSingleObject.argtypes = [ctypes.wintypes.HANDLE, ctypes.wintypes.DWORD]
        api.WaitForSingleObject.restype = ctypes.wintypes.DWORD
        api.CloseHandle.argtypes = [ctypes.wintypes.HANDLE]
        handle = api.OpenProcess(0x100000, False, pid)
        if not handle:
            assert ctypes.get_last_error() == 87
            return False
        try:
            return api.WaitForSingleObject(handle, 0) == 258
        finally:
            api.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.mark.parametrize("leader_exits", [False, True])
def test_owned_descendant_is_removed_even_if_leader_exits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, leader_exits: bool
) -> None:
    controller = agent.Processes(tmp_path)
    original_wait = controller.wait_empty
    monkeypatch.setattr(
        controller,
        "wait_empty",
        lambda child, timeout: original_wait(child, 0.3 if timeout == 30 else 5),
    )
    marker = tmp_path / "descendant"
    child_code = (
        "import os,signal,time; from pathlib import Path; signal.signal(signal.SIGTERM,signal.SIG_IGN); Path("
        + repr(str(marker))
        + ").write_text(str(os.getpid())); time.sleep(120)"
    )
    leader_code = (
        "import subprocess,sys,time; from pathlib import Path; p=subprocess.Popen([sys.executable,'-c',"
        + repr(child_code)
        + "]); marker=Path("
        + repr(str(marker))
        + ");\nwhile not marker.exists(): time.sleep(.01)\n"
        + ("" if leader_exits else "time.sleep(120)")
    )
    sentinel = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(120)"], creationflags=agent.FLAGS
    )
    try:
        controller.start("tree", [sys.executable, "-c", leader_code])
        descendant = int(wait_file(marker))
        assert alive(descendant)
        leader = controller.children[0][0]
        if leader_exits:
            leader.wait(timeout=15)
        assert controller.group_exists(leader)
        close_errors = controller.close()
        assert close_errors == []
        assert controller.stopped
        assert not alive(descendant)
        assert sentinel.poll() is None
    finally:
        sentinel.kill()
        sentinel.wait(timeout=10)
        if not controller.stopped:
            controller.close()
        if os.name == "nt":
            for job in controller.jobs.values():
                if job.handle:
                    job.terminate()
                    job.close()
        if os.name != "nt" and controller.children:
            try:
                os.killpg(controller.children[0][0].pid, signal.SIGKILL)
            except ProcessLookupError:
                pass  # Successful cleanup already removed the process group.


def test_failed_group_observation_never_confirms_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = agent.Processes(tmp_path)
    controller.start("short", [sys.executable, "-c", "pass"])
    controller.children[0][0].wait(timeout=15)

    def refused(child: Any) -> bool:
        raise OSError("Cannot inspect owned processes")

    monkeypatch.setattr(controller, "group_exists", refused)
    close_errors = controller.close()
    assert close_errors == ["OSError"]
    assert not controller.stopped


@pytest.mark.skipif(os.name != "nt", reason="Windows job admission")
def test_failed_job_assignment_never_starts_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = agent.Processes(tmp_path)
    marker = tmp_path / "must-not-start"

    def refuse(*args: Any) -> None:
        raise OSError("Job assignment refused")

    monkeypatch.setattr(agent.Job, "assign", refuse)
    with pytest.raises(OSError, match="assignment refused"):
        controller.start(
            "gated",
            [
                sys.executable,
                "-c",
                "from pathlib import Path; Path(" + repr(str(marker)) + ").touch()",
            ],
        )
    close_errors = controller.close()
    assert close_errors == []
    assert controller.stopped
    assert not marker.exists()


def test_missing_docker_retains_failure_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agent.shutil, "which", lambda name: None)
    args = argparse.Namespace(mode="smoke", output=tmp_path / "private")
    result = agent.run(args)
    retained = json.loads((args.output / "report.json").read_text())
    assert retained == result
    assert not result["passed"]
    assert result["error"] == "Install docker and place it on PATH"
    assert result["cleanup_errors"] == []


def test_gateway_temp_is_private(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    captured = {}
    root = tmp_path / "private"
    for name in ("TEMP", "TMP", "TMPDIR"):
        monkeypatch.setenv(name, str(tmp_path / "shared"))

    class Services:
        stopped = True

        def __init__(self, directory: Path) -> None:
            pass

        def start(self, name: str, command: list[str], env: dict[str, str]) -> None:
            if name == "worker":
                (root / "owner").mkdir()
                (root / "owner/owner").write_text("a" * 32)
                return
            captured.update(env)
            raise RuntimeError("captured gateway environment")

        def ready(self, *args: Any) -> None:
            pass

        def close(self) -> list[str]:
            return []

    monkeypatch.setattr(agent, "Processes", Services)
    monkeypatch.setattr(agent, "program", lambda name: name)
    monkeypatch.setattr(agent, "install", lambda *args: (tmp_path / "python", tmp_path, {}))
    monkeypatch.setattr(
        agent,
        "execute",
        lambda command, *args, **kwargs: (
            json.dumps([{"Id": IMAGE}]) if "inspect" in command else ""
        ),
    )
    args = argparse.Namespace(
        mode="smoke", output=root, image=IMAGE, reasoning_effort="provider-default"
    )
    result = agent.run(args)
    assert result["error"] == "captured gateway environment"
    private_temp = root / "temp"
    assert private_temp.is_dir()
    assert {captured[name] for name in ("TEMP", "TMP", "TMPDIR")} == {str(private_temp)}
    if os.name != "nt":
        assert private_temp.stat().st_mode & 0o777 == 0o700
    resolved = subprocess.run(
        [sys.executable, "-I", "-c", "import tempfile; print(tempfile.gettempdir())"],
        env=captured,
        check=True,
        capture_output=True,
        text=True,
        creationflags=agent.FLAGS,
    )
    assert Path(resolved.stdout.strip()) == private_temp


@pytest.mark.skipif(os.name != "nt", reason="Windows process supervisor")
def test_supervisor_does_not_add_installed_bytecode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original_python = sys.executable
    environment = tmp_path / "environment"
    subprocess.run(
        [original_python, "-I", "-B", "-m", "venv", "--without-pip", str(environment)],
        check=True,
        timeout=60,
    )
    site = environment / "Lib/site-packages"
    (site / "bytecode_probe.py").write_text("VALUE = 1\n", encoding="utf-8")
    (site / "probe.pth").write_text("import bytecode_probe\n", encoding="utf-8")
    controller = agent.Processes(tmp_path)
    monkeypatch.setattr(agent.sys, "executable", str(environment / "Scripts/python.exe"))
    try:
        controller.start(
            "probe",
            [original_python, "-I", "-B", "-c", "pass"],
            {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        assert controller.children[0][0].wait(timeout=15) == 0
    finally:
        errors = controller.close()
    assert errors == []
    assert not list(site.rglob("*.pyc"))


@pytest.mark.parametrize("selection", ["parent", "fix", "both", "early", "ping", "main"])
def test_openclaw_fork_binds_source_catalog_and_runtime(tmp_path, monkeypatch, selection):
    helper = agent.verified.__globals__
    revision = agent.REVISIONS[selection]
    upstream = selection in ("ping", "main")
    owner = "openclaw" if upstream else "antsok"
    repo = f"https://github.com/{owner}/openclaw.git"
    version = "2026.12.23" if upstream else "2026.12.21"
    source = {"remote": repo, "rev-parse": revision, "status": ""}
    monkeypatch.setitem(helper, "git", lambda _root, command, *args: source[command])
    dist = tmp_path / "dist"
    dist.mkdir()
    (tmp_path / ".git").mkdir()
    (tmp_path / "package.json").write_text(json.dumps({"name": "openclaw", "version": version}))
    (tmp_path / "openclaw.mjs").write_text("launcher")
    (tmp_path / "pnpm-lock.yaml").write_text("lock")
    (dist / "entry.js").write_text("entry")
    runtime = dist / "mcp.mjs"
    runtime.write_text("before")
    info = dist / "build-info.json"
    info.write_text(json.dumps({"commit": revision, "version": version}))
    digest = helper["identity"](tmp_path, selection)["build_sha256"]
    (tmp_path / ".git/openclaw.sha256").write_text(digest)
    assert agent.verified(tmp_path, selection) == {
        "repository": repo,
        "version": version,
        "commit": revision,
        "build_sha256": digest,
    }
    other = "fix" if selection == "parent" else "parent"
    with pytest.raises(ValueError, match="source"):
        agent.verified(tmp_path, other)
    for key, changed in (("remote", "other"), ("rev-parse", "a" * 40), ("status", "M file")):
        previous, source[key] = source[key], changed
        with pytest.raises(ValueError, match="source"):
            agent.verified(tmp_path, selection)
        source[key] = previous
    runtime.write_text("after")
    with pytest.raises(ValueError, match="changed"):
        agent.verified(tmp_path, selection)
    info.write_text(json.dumps({"commit": agent.REVISIONS[other], "version": version}))
    with pytest.raises(ValueError, match="build"):
        agent.verified(tmp_path, selection)


def test_scripted_retry_issues_one_distinct_call_after_the_failed_result(provider, tmp_path):
    wire = tmp_path / "wire.log"
    wire.touch()
    provider.scripted_retry = lambda: agent.select_scripted_retry(tmp_path, "earlyrepeat")
    body = {"messages": messages(record())}
    provider.requests = 1
    first = provider.smoke({"messages": body["messages"][:1]}, TURN, False)
    assert not wire.read_text()
    provider.requests = 2
    wire.write_text("1 notification held\n2 notification closed\n")
    with pytest.raises(RuntimeError, match="hold ended"):
        agent.select_scripted_retry(tmp_path, "earlyrepeat")
    wire.write_text("1 notification held\n")
    retry = provider.smoke(body, TURN, False)
    assert b"tool_calls" in first and b"tool_calls" in retry and first != retry
    provider.requests = 3
    assert b'"finish_reason": "stop"' in provider.smoke(body, TURN, False)
    assert wire.read_text().startswith("1 notification held\n")
    assert wire.read_text().count("scripted retry selected") == 1


@pytest.mark.parametrize("source", ["ping", "main", "early"])
def test_diagnostic_builds_refuse_real_model_access(source):
    with pytest.raises(RuntimeError, match="diagnostic only"):
        agent.run(argparse.Namespace(mode="model", fork=source))


def test_scripted_retry_rejects_live_credentials_before_startup():
    with pytest.raises(RuntimeError, match="pinned smoke"):
        agent.run(argparse.Namespace(mode="model", fork="both", scripted_retry="immediate"))


def test_openclaw_fork_build_uses_frozen_dependencies_without_credentials(tmp_path, monkeypatch):
    helper = agent.verified.__globals__
    commands = []
    monkeypatch.setitem(helper, "identity", lambda *_args: {"build_sha256": "a" * 64})
    monkeypatch.setenv("OPENAI_API_KEY", "private")
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "private")
    assert agent.gateway_environment(fork=True) == {
        "PATH": os.environ["PATH"],
        "SHELL": "/bin/bash",
    }

    def capture(command, **kwargs):
        commands.append(command)
        assert set(kwargs["env"]) == {"HOME", "PATH", "CI"}
        assert kwargs["check"] is True

    monkeypatch.setattr(subprocess, "run", capture)
    root = tmp_path / "checkout"
    monkeypatch.setitem(helper, "git", lambda root, *args: (root / ".git").mkdir(exist_ok=True))
    helper["build"](root, "fix")
    assert ["pnpm", "install", "--frozen-lockfile"] in commands
    assert commands[-1] == ["pnpm", "build:runtime"]
    with pytest.raises(FileExistsError):
        helper["build"](root, "fix")


@pytest.mark.parametrize("fork", [False, True])
def test_fork_uses_directory_dispatch_for_the_single_bicep_tool(provider, tmp_path, fork):
    provider.fork = fork
    config = agent.configuration(tmp_path, provider, 10001, 10002, "worker", "gateway", fork=fork)
    expected: dict[str, Any] = {"allow": ["bicep__bicep_validate"]}
    if fork:
        expected["toolSearch"] = {"mode": "directory"}
    assert config["tools"] == expected
    body = {
        "messages": messages(record())[:1],
        "tools": [{"function": {"name": "dispatch_action"}}],
    }
    payload = provider.smoke(body, TURN, False)
    delta = json.loads(payload.splitlines()[0].removeprefix(b"data: "))["choices"][0]["delta"]
    arguments = json.loads(delta["tool_calls"][0]["function"]["arguments"])
    assert arguments["id"] == ("mcp:bicep:" if fork else "") + "bicep__bicep_validate"


def test_direct_smoke_uses_the_advertised_tool_without_a_dispatcher(provider, tmp_path):
    provider.fork = provider.direct = True
    config = agent.configuration(tmp_path, provider, 10001, 10002, "worker", "gateway", fork=True)
    assert config["tools"] == {"allow": [evidence["TOOL"]], "toolSearch": False}
    item = record()
    body = {"messages": messages(item)[:1], "tools": [{"function": {"name": "dispatch_action"}}]}
    with pytest.raises(RuntimeError, match="Missing direct Bicep"):
        provider.smoke(body, TURN, False)
    assert provider.observations()["direct_offered"] == {"bicep": False, "dispatcher": True}
    body["tools"] = [{"function": {"name": evidence["TOOL"]}}]
    payload = provider.smoke(body, TURN, False)
    delta = json.loads(payload.splitlines()[0].removeprefix(b"data: "))["choices"][0]["delta"]
    function = delta["tool_calls"][0]["function"]
    assert function["name"] == evidence["TOOL"]
    assert json.loads(function["arguments"]) == item["arguments"]
    with pytest.raises(RuntimeError, match="used the dispatcher"):
        provider.observe({"messages": messages(item)})


@pytest.mark.parametrize(
    ("direct", "warning"),
    [(True, ""), (False, ""), (False, ";" * 65536 + "\n\n\n")],
    ids=["direct", "bare", "long-warning"],
)
def test_fork_binds_content_to_the_matching_tool(provider: Any, warning: str, direct: bool) -> None:
    provider.fork = True
    provider.direct = direct
    item = record()
    history = messages(item)
    function = history[1]["tool_calls"][0]["function"]
    function["name"] = evidence["TOOL"] if direct else "dispatch_action"
    if direct:
        function["arguments"] = json.dumps(item["arguments"])
    data = item["projected"]["result"]["details"]["structuredContent"]
    frame = warning + (
        '<<<EXTERNAL_UNTRUSTED_CONTENT id="0123456789abcdef">>>\n'
        "Source: API\n---\nstructuredContent:\n"
        + json.dumps(data)
        + '\n<<<END_EXTERNAL_UNTRUSTED_CONTENT id="0123456789abcdef">>>'
    )
    unwrapped = "structuredContent:\n" + json.dumps(data)
    expected = unwrapped if direct else frame
    history[-1]["content"] = expected
    history[-1]["tool_call_id"] = "different"
    provider.observe({"messages": history})
    assert not provider.records
    history[-1]["tool_call_id"] = history[1]["tool_calls"][0]["id"]
    for bad in (
        frame if direct else unwrapped,
        unwrapped + "\n",
        unwrapped + unwrapped,
        "structuredContent:\n[]",
        frame + frame,
        frame.replace("0123", "9999", 1),
        frame.replace("Source: API", "Source: Other"),
        frame.replace(json.dumps(data), ""),
        frame + "\n",
        "bad<warning\n\n\n" + frame,
        ";" * 65536,
        json.dumps(data),
    ):
        history[-1]["content"] = bad
        with pytest.raises((ValueError, RuntimeError)):
            provider.observe({"messages": history})
    history[-1]["content"] = expected
    provider.observe({"messages": history})
    provider.observe({"messages": history})
    assert len(provider.records) == 1
    with pytest.raises(RuntimeError, match="another tool"):
        check(provider.records)
    result = agent.check_turn(
        provider.records, TURN, repaired=False, image=IMAGE, config_hash=CONFIG, fork=True
    )
    assert result["verdict"] == "invalid"
    provider.records[0]["projected"]["dispatch_id"] = "other"
    with pytest.raises(RuntimeError, match="another tool"):
        agent.check_turn(
            provider.records, TURN, repaired=False, image=IMAGE, config_hash=CONFIG, fork=True
        )
