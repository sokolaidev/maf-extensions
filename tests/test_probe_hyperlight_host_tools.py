"""Offline checks for the native-channel research harness and its evidence decisions."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "probe_hyperlight_host_tools.py"
_spec = importlib.util.spec_from_file_location("probe_host_tools", _SCRIPT)
assert _spec and _spec.loader
probe = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(probe)


@pytest.mark.parametrize("raw", [b"{}", b"[]\n", b'{"n":NaN}\n', b'{"n":Infinity}\n'])
def test_invalid_wire_data_is_rejected(raw: bytes) -> None:
    with pytest.raises(ValueError):
        probe.decode(raw)


def test_ipc_limit_counts_escaping_and_delimiter(monkeypatch: pytest.MonkeyPatch) -> None:
    message = {"value": 'é\n"\\'}
    encoded = probe.encode(message)
    monkeypatch.setattr(probe, "WIRE_LIMIT", len(encoded))
    assert probe.decode(encoded) == message
    monkeypatch.setattr(probe, "WIRE_LIMIT", len(encoded) - 1)
    with pytest.raises(ValueError, match="limit"):
        probe.encode(message)
    with pytest.raises(ValueError, match="oversized"):
        probe.decode(encoded)


def test_stale_and_duplicate_requests_never_spend_policy_authority() -> None:
    async def exercise() -> None:
        policy = probe.Policy("current")
        request = {
            "op": "callback",
            "run": "old",
            "seq": 1,
            "payload": '{"name":"echo","arguments":{"value":1}}',
        }
        with pytest.raises(ValueError, match="stale"):
            await policy.service(request)
        assert not policy.events
        request["run"] = "current"
        response = await policy.service(request)
        assert json.loads(response["response"]) == {"value": 1}
        events = list(policy.events)
        with pytest.raises(ValueError, match="duplicate"):
            await policy.service(request)
        assert policy.events == events
        assert probe.CONTEXT.get() == "unbound"
        await policy.cleanup()

    asyncio.run(exercise())


def test_request_limit_precedes_policy_and_stale_prepared_is_rejected() -> None:
    async def exercise() -> None:
        policy = probe.Policy("current")
        policy.request_limit = 1
        response = await policy.service(
            {"op": "callback", "run": "current", "seq": 1, "payload": "{}"}
        )
        assert "refusal" in json.loads(response["response"])
        assert not any(e["stage"] == "policy_enter" for e in policy.events)
        with pytest.raises(ValueError, match="stale"):
            await policy.service({"op": "prepared", "run": "old", "seq": 1})
        await policy.cleanup()

    asyncio.run(exercise())


@pytest.mark.parametrize("name", ["native-request-20000", "policy-response-8193", "response-cap"])
def test_unrelated_refusal_cannot_satisfy_response_cap(name, monkeypatch, tmp_path):
    def refuse(*args, **kwargs):
        if kwargs.get("value") == "alive":
            return "alive"
        raise RuntimeError("unrelated refusal")

    tools = SimpleNamespace(HostToolError=RuntimeError, echo=refuse, call=refuse)
    monkeypatch.setitem(sys.modules, "maf_host_tools", tools)
    source = next(code for case, code, _ in probe.case_specs() if case == name)
    script = tmp_path / "guest.py"
    script.write_text(source, encoding="utf-8")
    with pytest.raises(RuntimeError, match="unrelated refusal"):
        runpy.run_path(str(script))


def test_callback_rejects_unrelated_type_error(monkeypatch):
    class Sandbox:
        def register_tool(self, name, reply):
            self.reply = reply
            self.valid = True

        def run(self, code):
            if code == "print(outcome)":
                stdout = "value\n" if self.valid else "TypeError: internal transport failure\n"
                self.valid = False
            else:
                self.reply(self.valid)
                stdout = ""
            return SimpleNamespace(exit_code=0, stdout=stdout, stderr="")

    sdk = SimpleNamespace(Sandbox=lambda **kwargs: Sandbox())
    monkeypatch.setitem(sys.modules, "hyperlight_sandbox", sdk)
    monkeypatch.setenv("HYPERLIGHT_MAX_SURROGATES", "0")
    with pytest.raises(RuntimeError, match="unexpected conversion result"):
        runpy.run_path(
            str(_SCRIPT.parent / "experiments/hyperlight_callback.py"), run_name="__main__"
        )


@pytest.mark.parametrize("kind", ["response", "refusal"])
@pytest.mark.parametrize("character", ["x", "y", "é"])
def test_guest_checks_synthetic_payload_before_reporting_length(
    kind, character, tmp_path, monkeypatch, capsys
):
    name = f"native-{kind}-8000"
    source = next(code for case, code, _ in probe.case_specs() if case == name)
    script = tmp_path / "guest.py"
    script.write_text(source, encoding="utf-8")
    payload = character * 8000

    def refuse(**kwargs):
        raise RuntimeError(payload)

    tools = SimpleNamespace(HostToolError=RuntimeError, echo=refuse)
    monkeypatch.setitem(sys.modules, "maf_host_tools", tools)
    guest = {"call_tool": lambda *args, **kwargs: payload}
    if character == "x":
        runpy.run_path(str(script), init_globals=guest)
        assert capsys.readouterr().out == "8000\n"
    else:
        with pytest.raises(ValueError, match="unexpected synthetic"):
            runpy.run_path(str(script), init_globals=guest)
        assert not capsys.readouterr().out


def test_delivery_counterexample_requires_both_observation_and_later_failure() -> None:
    report = {
        "case": "handoff-failure",
        "reaped": True,
        "result": {"exit_code": 1, "stderr": "synthetic failure before native marshalling"},
        "events": [{"outcome": "delivery_uncertain"}, {"stage": "worker_prepared"}],
    }
    assert probe.validate_reports([report]) == []
    report["events"] = [{"stage": "worker_prepared"}]
    assert probe.validate_reports([report]) == ["handoff-failure"]


@pytest.mark.parametrize(
    "name", ["program-timeout", "stubborn-callback", "stale-generation", "native-request-16300"]
)
def test_initialization_failure_is_not_a_negative_case_pass(name: str) -> None:
    report = {
        "case": name,
        "reaped": True,
        "error": "TimeoutError",
        "error_detail": "cleanup budget",
        "events": [],
    }
    assert probe.validate_reports([report]) == [name]


@pytest.mark.parametrize(
    "size", [8000, 12000, 16000, 16100, 16200, 16300, 20000, 64000, 256000, 400000]
)
def test_request_eof_is_not_qualified_by_the_previous_runtime_boundary(size: int) -> None:
    name = f"native-request-{size}"
    report = {
        "case": name,
        "initialized": True,
        "reaped": True,
        "error": "EOFError",
        "events": [],
    }
    assert probe.validate_reports([report]) == [name]
    report["events"] = [{"stage": "policy_enter"}]
    assert probe.validate_reports([report]) == [name]
    report["events"] = []
    report["initialized"] = False
    assert probe.validate_reports([report]) == [name]
    report["initialized"] = True
    report["reaped"] = False
    assert probe.validate_reports([report]) == [name]


@pytest.mark.parametrize("size", [8191, 8192, 8193])
def test_request_policy_counts_encoded_bytes_before_dispatch(size):
    allowed = size <= probe.APPLICATION_LIMIT
    name = f"policy-request-{size}"
    events = [{"stage": "request_bytes", "utf8": size}, {"stage": "worker_prepared"}]
    if allowed:
        events.insert(1, {"stage": "policy_enter"})
        events.append({"stage": "core_observation", "outcome": "delivery_uncertain", "bytes": 0})
    stdout = "accepted\n" if allowed else "Error: request exceeds transport limit\n"
    report = {
        "case": name,
        "initialized": True,
        "reaped": True,
        "events": events,
        "result": {"exit_code": 0, "stdout": stdout},
    }
    assert probe.validate_reports([report]) == []
    events.append({"stage": "policy_enter"})
    assert probe.validate_reports([report]) == [name]
    events.pop()
    events[0]["utf8"] = size - 1
    assert probe.validate_reports([report]) == [name]


@pytest.mark.parametrize("size", [8191, 8192, 8193])
def test_response_budget_requires_matching_core_decision(size):
    name = f"policy-response-{size}"
    allowed = size <= probe.APPLICATION_LIMIT
    events = [
        {"stage": "core_prepared", "ok": allowed},
        {"stage": "worker_prepared"},
        {"stage": "core_observation", "outcome": "delivery_uncertain", "bytes": 0},
    ]
    report = {
        "case": name,
        "initialized": True,
        "reaped": True,
        "events": events,
        "result": {"exit_code": 0, "stdout": "accepted\n" if allowed else "response-capped\n"},
    }
    assert probe.validate_reports([report]) == []
    events[0]["ok"] = not allowed
    assert probe.validate_reports([report]) == [name]


@pytest.mark.parametrize("kind", ["response", "refusal"])
def test_raw_reply_requires_complete_envelope_and_uncertain_delivery(kind):
    name = f"native-{kind}-8000"
    options = next(options for case, _, options in probe.case_specs() if case == name)
    size = len(options["raw_response"].encode())
    events = [
        {"stage": "response_bytes", "utf8": size},
        {"stage": "worker_prepared"},
        {"stage": "core_observation", "outcome": "delivery_uncertain", "bytes": 0},
    ]
    report = {
        "case": name,
        "initialized": True,
        "reaped": True,
        "bypasses_response_policy": True,
        "events": events,
        "result": {"exit_code": 0, "stdout": "8000\n"},
    }
    assert probe.validate_reports([report]) == []
    events[-1]["outcome"] = "delivered"
    assert probe.validate_reports([report]) == [name]
    events[-1]["outcome"] = "delivery_uncertain"
    events.pop()
    assert probe.validate_reports([report]) == [name]


def test_cli_saves_failed_evidence_and_exits_nonzero_for_request_regression(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def reports(selected: list[str], docker: bool) -> list[dict[str, object]]:
        return [
            {
                "case": "native-request-16100",
                "initialized": True,
                "reaped": True,
                "error": "EOFError",
                "events": [],
            }
        ]

    output = tmp_path / "probe.json"
    monkeypatch.setattr(probe, "run_probes", reports)
    monkeypatch.setattr(probe, "version", lambda name: probe.SDK_VERSION)
    monkeypatch.setattr(probe.subprocess, "check_output", lambda *args, **kwargs: "baseline")
    monkeypatch.setattr(probe.sys, "argv", [str(_SCRIPT), "--live", "--output", str(output)])
    with pytest.raises(SystemExit, match="unexpected probe results: native-request-16100"):
        probe.main()
    assert json.loads(output.read_text(encoding="utf-8"))["unexpected_results"] == [
        "native-request-16100"
    ]


def test_timeout_refusal_requires_confirmed_host_stop() -> None:
    report = {
        "case": "callback-timeout",
        "reaped": True,
        "result": {"exit_code": 0, "stdout": "timeout\nalive\n"},
        "events": [],
    }
    assert probe.validate_reports([report]) == ["callback-timeout"]
    report["events"] = [{"stage": "timeout_refusal", "stopped": True}]
    assert probe.validate_reports([report]) == []
    report["reaped"] = False
    assert probe.validate_reports([report]) == ["callback-timeout"]


@pytest.mark.parametrize(
    "failure", [None, "reuse", "late_registration", "retirement", "policy_cleanup", "both_cleanup"]
)
def test_reuse_policies_are_closed_and_drained_after_worker_retirement(monkeypatch, failure):
    policies = []
    workers = []

    class Worker:
        def __init__(self, config):
            self.process = self
            self._drainer = self
            self._stderr = b""
            self.retired = False
            workers.append(self)

        def poll(self):
            return 0 if self.retired else None

        def is_alive(self):
            return not self.retired

        def close(self):
            self.exit_before_cleanup = self.poll()
            self.retired = True
            if failure in {"retirement", "both_cleanup"}:
                raise OSError("worker retirement failed")

        async def exchange(self, message, policy, timeout):
            service = policy.service
            if message["op"] == "init":
                return {"op": "ready"}
            if message["op"] == "run":
                await service(
                    {
                        "op": "callback",
                        "run": message["run"],
                        "seq": 1,
                        "payload": '{"name":"echo","arguments":{"value":1}}',
                    }
                )
                if failure == "reuse" and message["run"].endswith("-next"):
                    raise RuntimeError("reuse failed after callback preparation")
            if message["op"] == failure:
                raise RuntimeError("post-reuse operation failed")
            return {"op": "result", "exit_code": 0}

    class Policy(probe.Policy):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            policies.append(self)

        async def cleanup(self):
            assert workers[0].retired
            await super().cleanup()
            if failure in {"policy_cleanup", "both_cleanup"} and self is policies[0]:
                raise ValueError("policy cleanup failed")

    monkeypatch.setattr(probe, "ProbeWorker", Worker)
    monkeypatch.setattr(probe, "Policy", Policy)

    async def publish(result):
        pytest.fail("closed probe policy must not publish")

    async def exercise():
        if failure in {"retirement", "policy_cleanup", "both_cleanup"}:
            expected = {
                "retirement": OSError,
                "policy_cleanup": ValueError,
                "both_cleanup": ExceptionGroup,
            }[failure]
            with pytest.raises(expected) as error:
                await probe.probe_case("reuse-check", "pass", reuse=True)
            if failure == "both_cleanup":
                assert [type(e) for e in error.value.exceptions] == [OSError, ValueError]
            assert len(policies) == 2 and workers[0].retired
            for policy in policies:
                assert policy.closed and not policy.pending
                with pytest.raises(RuntimeError, match="closed"):
                    await policy.run.call("echo", {"value": 1}, publish=publish)
            return
        report = await probe.probe_case("reuse-check", "pass", reuse=True)
        assert report["reaped"] and len(policies) == 2
        assert all(not policy.pending for policy in policies)
        for policy in policies:
            with pytest.raises(RuntimeError, match="closed"):
                await policy.run.call("echo", {"value": 1}, publish=publish)
        for key in ("events", "reuse_events"):
            assert [
                event["outcome"] for event in report[key] if event["stage"] == "core_observation"
            ] == ["delivery_uncertain"]
        assert (report.get("error") == "RuntimeError") is (failure is not None)

    asyncio.run(exercise())
