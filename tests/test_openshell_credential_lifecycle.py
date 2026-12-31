"""Continuous credential evidence rejects process replacement, replay and expiry ambiguity."""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
import os
import subprocess
import sys
import threading
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace as NS

import pytest


@pytest.fixture
def probe(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts/experiments"))
    return importlib.import_module("openshell_credential_lifecycle")


def identity():
    return {"pid": 123, "start": "456", "nonce": "owned-process"}


def test_protobuf_evidence_keeps_only_digest_and_byte_length(probe):
    payload = b"synthetic-secret-material\x00\xff"
    result = probe.protobuf_evidence(NS(SerializeToString=lambda: payload), "profile")
    assert result == {
        "profile_sha256": hashlib.sha256(payload).hexdigest(),
        "profile_size": len(payload),
    }


@pytest.mark.parametrize(
    "fault",
    [None, "old", "late", "owner", "host", "port", "generation", "message", "malformed"],
)
def test_generation_evidence_is_exact_scoped_and_secret_free(probe, fault):
    from datetime import datetime

    stamp = int(datetime.fromisoformat("2026-11-15T13:38:46+00:00").timestamp()) * 10**9
    event = {
        "container": {"uid": "owned"},
        "dst_endpoint": {"domain": "owned.test", "port": 8443},
        "message": "L7 tunnel closed before inspection because policy changed: "
        "policy generation is stale [captured_generation:2 current_generation:3]",
        "unmapped": {"authorization": "Bearer private-token", "hostname": "internal.example"},
    }
    if fault == "owner":
        event["container"]["uid"] = "replacement"
    elif fault == "host":
        event["dst_endpoint"]["domain"] = "other.test"
    elif fault == "port":
        event["dst_endpoint"]["port"] = 443
    elif fault == "generation":
        event["message"] = event["message"].replace("current_generation:3", "current_generation:2")
    elif fault == "message":
        event["message"] += " private-token"
    elif fault == "malformed":
        event["container"] = None
    log = "2026-11-15T13:38:46.662804935Z 2026-11-15T13:38:46.662Z OCSF-JSON " + json.dumps(event)
    started = stamp + (700_000_000 if fault == "old" else 600_000_000)
    ended = stamp + (650_000_000 if fault == "late" else 800_000_000)
    signals = probe.generation_closures(log, "owned", "owned.test", started, ended)
    assert bool(signals) is (fault is None)
    if fault is None:
        assert signals == [
            {
                "signal": "relay_closed_for_policy_generation_change",
                "time_unix_ns": stamp + 662_804_935,
                "captured_generation": 2,
                "current_generation": 3,
            }
        ]
    assert "private-token" not in json.dumps(signals)
    assert "internal.example" not in json.dumps(signals)
    assert probe.generation_closures("OCSF-JSON {bad}", "owned", "owned.test", started, ended) == []


@pytest.mark.parametrize("fault", [None, "replacement", "missing", "duplicate", "exit", "timeout"])
def test_generation_capture_requires_owned_supervisor_and_redacts_failures(
    probe, monkeypatch, fault
):
    owner = {"sandbox_id": "owned", "containers": ["supervisor"]}
    container = {
        "Id": "replacement" if fault == "replacement" else "supervisor",
        "Labels": {"openshell.ai/isolation-role": "supervisor"},
    }
    monkeypatch.setattr(
        probe,
        "snapshot",
        lambda identity: {
            "containers": []
            if fault == "missing"
            else [container] * (2 if fault == "duplicate" else 1)
        },
    )
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if fault == "timeout":
            raise subprocess.TimeoutExpired(command, 10, output="private-token")
        return NS(returncode=1 if fault == "exit" else 0, stdout="private-token", stderr="")

    monkeypatch.setattr(probe.subprocess, "run", run)
    if fault is None:
        assert probe.generation_interruption(owner, "owned.test", 0, 1) == []
    else:
        with pytest.raises(RuntimeError) as caught:
            probe.generation_interruption(owner, "owned.test", 0, 1)
        assert "private-token" not in str(caught.value)
    assert len(calls) == (0 if fault in ("replacement", "missing", "duplicate") else 1)


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "missing",
        "extra",
        "auth_style",
        "header",
        "strategy",
        "issuer",
        "material",
        "lifetime",
    ],
)
def test_refresh_configuration_refuses_unexpected_declarations(probe, monkeypatch, fault):
    expected = NS(
        id="profile",
        credentials=[
            NS(
                name="api_token",
                auth_style="bearer",
                header_name="authorization",
                refresh=NS(
                    strategy="client_credentials",
                    token_url="https://issuer.test/token",
                    material=["client_id", "client_secret"],
                    max_lifetime=300,
                ),
            )
        ],
    )
    stored = deepcopy(expected)
    stored.resource_version = 7
    stored.source, stored.scope = "user", "workspace"
    stored.description = "synthetic-secret-material"
    credential = stored.credentials[0]
    if fault == "missing":
        stored.credentials.clear()
    elif fault == "extra":
        stored.credentials.append(deepcopy(credential))
    elif fault == "auth_style":
        credential.auth_style = "basic"
    elif fault == "header":
        credential.header_name = "x-api-key"
    elif fault == "strategy":
        credential.refresh.strategy = "refresh_token"
    elif fault == "issuer":
        credential.refresh.token_url = "https://other.test/token"
    elif fault == "material":
        credential.refresh.material.append("other")
    elif fault == "lifetime":
        credential.refresh.max_lifetime += 1

    def rpc(method, request):
        assert method == "GetProviderProfile"
        return NS(profile=stored)

    client = NS(pb=NS(GetProviderProfileRequest=NS), scope=NS(workspace="owned"), rpc=rpc)
    profile = object.__new__(probe.HTTPSRefreshProfile)
    profile.profile_id = expected.id
    monkeypatch.setattr(profile, "build_profile", lambda _: deepcopy(expected))
    if fault is None:
        monkeypatch.setattr(probe.RefreshProfile, "configure_refresh", lambda self, client: "ok")
        assert profile.configure_refresh(client) == "ok"
        return
    with pytest.raises(RuntimeError, match="^unsupported HTTPS credential profile$"):
        profile.configure_refresh(client)


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "baseline",
        "credential",
        "scope",
        "rejected",
        "version",
        "changed",
        "readback",
        "readback_scope",
        "lost_ack",
        "first_wins",
        "second_wins",
        "both_ok",
        "wrong_conflict",
        "other_abort",
        "unknown_outcome",
        "no_overlap",
        "wrong_winner_readback",
        "description",
    ],
)
def test_profile_path_edit_is_conditional_exact_and_never_replayed(probe, monkeypatch, fault):
    class Message(NS):
        def CopyFrom(self, other):
            vars(self).update(deepcopy(vars(other)))

        def SerializeToString(self):
            return repr(self).encode()

    before = Message(
        id="profile",
        description="synthetic-secret-material",
        resource_version=7,
        source="user",
        scope="workspace",
        endpoints=[NS(path="/provider/**", rules=[NS(allow=NS(path="/provider/**"))])],
        credentials=[NS(name="synthetic", auth_style="bearer")],
    )
    concurrent = fault in {
        "first_wins",
        "second_wins",
        "both_ok",
        "wrong_conflict",
        "other_abort",
        "unknown_outcome",
        "no_overlap",
        "wrong_winner_readback",
    }
    barrier = threading.Barrier(2, timeout=5)
    if fault == "no_overlap":
        intervals = iter(((10, 11), (20, 21)))
        clock = threading.local()

        def timestamp():
            if not hasattr(clock, "times"):
                clock.times = iter(next(intervals))
            return next(clock.times)

        monkeypatch.setattr(probe.time, "monotonic_ns", timestamp)
    winner = probe.PROFILE_EDIT_PATHS[1] if fault == "second_wins" else probe.PROFILE_EDIT_PATHS[0]

    class RpcError(Exception):
        def code(self):
            return NS(name="UNAVAILABLE" if fault == "unknown_outcome" else "ABORTED")

        def details(self):
            if fault == "other_abort":
                return "unrelated abort"
            version = 9 if fault == "wrong_conflict" else 8
            return (
                f"provider profile was modified concurrently (current resource_version: {version})"
            )

    state = NS(stored=deepcopy(before), calls=[], records=[])
    if fault == "baseline":
        state.stored.endpoints[0].path = "/replacement"
    if fault == "credential":
        state.stored.credentials[0].auth_style = "basic"
    if fault == "scope":
        state.stored.scope = "platform"

    def rpc(method, request):
        state.calls.append((method, deepcopy(request)))
        if method == "GetProviderProfile":
            result = deepcopy(state.stored)
            result.source = "user"
            result.scope = "platform" if fault == "scope" else "workspace"
            if fault == "readback" and len(state.calls) > 1:
                result.resource_version += 1
            if fault == "wrong_winner_readback" and len(state.calls) > 1:
                result.endpoints[0].path = "/provider/second"
            if fault == "readback_scope" and len(state.calls) > 1:
                result.scope = "platform"
            return NS(profile=result)
        assert method == "UpdateProviderProfiles"
        assert request.expected_resource_version == 7
        assert request.id == request.profile.profile.id == "profile"
        assert request.request_id
        assert request.workspace_scope.workspace == "owned"
        if concurrent:
            barrier.wait()
            if request.profile.profile.endpoints[0].path != winner and fault != "both_ok":
                raise RpcError()
            if fault == "both_ok":
                return Message(updated=True, profile=deepcopy(request.profile.profile))
        assert request.profile.profile.source == request.profile.profile.scope == ""
        state.stored = deepcopy(request.profile.profile)
        state.stored.resource_version = 7 if fault == "version" else 8
        if fault == "changed":
            state.stored.credentials[0].auth_style = "basic"
        if fault == "lost_ack":
            raise ConnectionError("committed edit acknowledgement lost")
        return Message(updated=fault != "rejected", profile=deepcopy(state.stored))

    client = NS(
        pb=NS(
            GetProviderProfileRequest=Message,
            UpdateProviderProfilesRequest=Message,
            ProviderProfileImportItem=Message,
        ),
        scope=NS(workspace="owned"),
        rpc=rpc,
        image="fixture",
        token="fixture",
    )
    profile = object.__new__(probe.HTTPSRefreshProfile)
    profile.profile_id, profile.endpoint_path = "profile", "/provider/**"
    monkeypatch.setattr(profile, "build_profile", lambda _: deepcopy(before))

    def record(kind, row):
        state.records.append((kind, deepcopy(row)))

    if fault == "description":
        profile.update_description(client, record)
        expected = deepcopy(before)
        expected.source = expected.scope = ""
        expected.resource_version = 8
        expected.description += " (transport observation)"
        assert state.stored == expected
        assert state.records[-1][1]["stored_profile_revision"] == 8
        return

    if concurrent:
        monkeypatch.setattr(
            probe,
            "Client",
            lambda *args: NS(rpc=rpc, grpc=NS(RpcError=RpcError), close=lambda: None),
        )
        acknowledged = None
        if fault in ("first_wins", "second_wins"):
            acknowledged = profile.competing_path_edits(client, record)
            assert profile.endpoint_path == winner
            assert state.records[-1][1]["stored_profile_revision"] == 8
        else:
            with pytest.raises(RuntimeError):
                profile.competing_path_edits(client, record)
            assert profile.endpoint_path == "/provider/**"
            assert not any("stored_profile_revision" in row for _, row in state.records)
        requests = [r for method, r in state.calls if method == "UpdateProviderProfiles"]
        assert len(requests) == len({r.request_id for r in requests}) == 2
        assert {r.profile.profile.endpoints[0].path for r in requests} == set(
            probe.PROFILE_EDIT_PATHS
        )
        measured = state.records[1][1]
        assert (measured["rpc_overlap_ns"] > 0) == (fault != "no_overlap")
        outcomes = measured["profile_edit_outcomes"]
        assert len(outcomes) == 2
        if fault in ("first_wins", "second_wins"):
            assert next(o for o in outcomes if o["path"] == winner)["ended_ns"] == acknowledged
        assert "synthetic-secret-material" not in json.dumps(state.records)
        assert "_hex" not in json.dumps(state.records)
        return

    if fault is None:
        profile.update_path(client, "/provider/other", record)
        assert state.stored.endpoints[0].path == "/provider/other"
        assert state.stored.endpoints[0].rules[0].allow.path == "/provider/other"
        assert state.stored.credentials == before.credentials
        assert before.endpoints[0].path == "/provider/**"
        assert profile.endpoint_path == "/provider/other"
        assert state.records[-1][1]["stored_profile_revision"] == 8
        assert not state.records[-1][1]["guest_installation_confirmed"]
    else:
        with pytest.raises((RuntimeError, ConnectionError)):
            profile.update_path(client, "/provider/other", record)
        assert profile.endpoint_path == "/provider/**"
        assert not any("stored_profile_revision" in row for _, row in state.records)
    assert sum(method == "UpdateProviderProfiles" for method, _ in state.calls) == (
        0 if fault in ("baseline", "credential", "scope") else 1
    )
    retained = json.dumps(state.records)
    assert "synthetic-secret-material" not in retained
    assert b"synthetic-secret-material".hex() not in retained
    assert "_hex" not in retained
    if fault is None:
        pending, acknowledged, stored = (row for _, row in state.records)
        request = state.calls[1][1].SerializeToString()
        assert pending["request_sha256"] == hashlib.sha256(request).hexdigest()
        assert pending["request_size"] == len(request)
        assert len(acknowledged["profile_update_acknowledged"]["response_sha256"]) == 64
        assert acknowledged["profile_update_acknowledged"]["response_size"] > 0
        assert len(stored["profile_sha256"]) == 64
        assert stored["profile_size"] > 0


@pytest.mark.parametrize("change", ["pid", "start", "nonce", "sequence", "reference_sha256"])
def test_replacement_replay_or_reference_change_cannot_prove_continuity(probe, change):
    ready = {"identity": identity(), "reference_sha256": "old-reference"}
    result = {**ready, "identity": identity(), "sequence": 3}
    assert probe.continuous_result(ready, result, 3, "old-reference")
    if change in identity():
        result["identity"][change] = "replacement"
    else:
        result[change] = "replacement"
    assert not probe.continuous_result(ready, result, 3, "old-reference")


@pytest.mark.parametrize("remaining", [-1, 0, 34, 35])
def test_expiry_cannot_be_misattributed_to_revocation(probe, remaining):
    with pytest.raises(RuntimeError, match="expiry"):
        probe.unexpired({"expires_at": 100 + remaining}, now=100)
    probe.unexpired({"expires_at": 136}, now=100)


@pytest.mark.parametrize(
    "after", [[], [{"path": "replacement"}], [{"path": "new"}, {"path": "old"}]]
)
def test_truncated_or_reordered_origin_journal_never_proves_no_hit(probe, after):
    with pytest.raises(RuntimeError, match="continuity"):
        probe.journal_delta([{"path": "old"}], after)


def test_propagation_only_accepts_attributed_issuer_generations(probe):
    request = {"method": "GET", "path": "/provider/ok?case=1", "host": "owned:8443", "port": 8443}
    event = {**request, "authorization_sha256": "old-generation"}
    observed = {"status": 200, "body": json.dumps(event)}
    minted = [{"mode": "ok", "authorization_sha256": "old-generation"}]
    assert probe.propagation_observation(observed, [event], request, minted)
    assert not probe.propagation_observation(observed, [event], request, [])
    assert not probe.propagation_observation(observed, [event, event], request, minted)
    assert not probe.propagation_observation(
        observed, [{**event, "path": "/wrong"}], request, minted
    )
    refused = {"status": 500, "body": '{"error":"credential_unavailable"}'}
    assert probe.propagation_observation(refused, [], request, minted)
    assert not probe.propagation_observation(refused, [event], request, minted)
    assert not probe.propagation_observation({"error": "TimeoutError"}, [], request, minted)


def test_failure_correlates_each_generation_without_disclosing_guest_data(probe):
    request = dict(
        method="GET",
        path="/private?case=one",
        host="private",
        port=8443,
        authorization_sha256="secret-new",
    )
    old = {**request, "authorization_sha256": "secret-old"}
    issuer = [
        dict(mode="ok", generation=1, authorization_sha256="secret-old"),
        dict(mode="temporarily_unavailable"),
        dict(mode="ok", generation=2, authorization_sha256="secret-new"),
    ]
    body = json.dumps(request)
    attempt = {
        "started_unix_ns": 10,
        "ended_unix_ns": 20,
        "observation": {"sequence": 7, "guest": {"status": 200, "body": body}},
        "origin_events": [
            old,
            {**old, "path": "/wrong"},
            {**old, "authorization_sha256": "secret-unknown"},
            {**old, "authorization_sha256": None},
            request,
        ],
        "generation_interruptions": [],
    }
    details = probe.credential_failure_details(attempt, request, issuer)
    assert details["sequence"] == 7
    assert details["latest_minted_generation"] == 2
    assert details["body_sha256"] == hashlib.sha256(body.encode()).hexdigest()
    assert details["response"] == {"target_matches": True, "generation": 2}
    assert not details["echo_matches_origin"]
    assert details["origin_count"] == 5
    assert details["origin"] == [
        {"target_matches": True, "generation": 1},
        {"target_matches": False, "generation": 1},
        {"target_matches": True, "generation": "unknown"},
        {"target_matches": True, "generation": "anonymous"},
    ]
    assert "secret" not in json.dumps(details)
    assert "private" not in json.dumps(details)
    attempt["origin_events"] = [request]
    details = probe.credential_failure_details(attempt, request, issuer + [issuer[-1]])
    assert details["echo_matches_origin"]
    assert details["response"]["generation"] == "ambiguous"


@pytest.mark.parametrize(
    ("guest", "expected"),
    [
        ({"error": "URLError", "errno": -5}, {"transport_error": "URLError", "errno": -5}),
        ({"error": "secret", "errno": "secret"}, {"transport_error": "other", "errno": None}),
        ({"status": 500, "body": '{"error":"secret"}'}, {"status": 500, "response": "other"}),
        (
            {"status": 500, "body": '{"error":"credential_unavailable","message":"secret"}'},
            {"status": 500, "response": "credential_unavailable"},
        ),
    ],
)
def test_failure_logs_only_known_errors(probe, guest, expected):
    attempt = {
        "started_unix_ns": 10,
        "ended_unix_ns": 20,
        "observation": {"sequence": 3, "guest": guest},
        "origin_events": [],
        "generation_interruptions": [],
    }
    details = probe.credential_failure_details(attempt, {}, [])
    assert {key: details[key] for key in expected} == expected
    assert "secret" not in json.dumps(details)


@pytest.mark.parametrize("uncertain_write", [False, True])
@pytest.mark.parametrize("saved", [False, True])
def test_real_guest_keeps_original_reference_across_new_launches(
    probe, tmp_path, uncertain_write, saved
):
    """Exercise generated guest code and file controls in a real subprocess, without OpenShell."""
    events = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            digest = hashlib.sha256(self.headers.get("Authorization", "").encode()).hexdigest()
            events.append(digest)
            body = json.dumps({"authorization_sha256": digest}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    launch = {**os.environ, "QUALIFICATION_TOKEN": "openshell:resolve:first"}
    processes = []
    failures = []
    retries = []

    class LocalSandbox:
        async def exec(self, command, **kwargs):
            code = command[-1]
            # This checks the file protocol on Windows, not Linux process attestation.
            if sys.platform == "win32":
                code = code.replace(
                    "Path('/proc/self/stat').read_text().rsplit(')', 1)[1].split()[19]",
                    "'local-test-start'",
                )
            process = subprocess.Popen(
                [sys.executable, "-c", code],
                env=dict(launch),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            processes.append(process)
            try:
                out, err = await asyncio.to_thread(process.communicate, timeout=20)
                return NS(exit_code=process.returncode, stdout=out.decode(), stderr=err.decode())
            finally:
                if process.poll() is None:
                    process.kill()
                    await asyncio.to_thread(process.communicate)

        async def read_file(self, path, **kwargs):
            return Path(path).read_bytes()

        async def write_file(self, path, content, **kwargs):
            Path(path).write_text(content, encoding="utf-8")
            if uncertain_write and not failures:
                failures.append(content)
                raise EOFError("write acknowledgement lost")

    async def scenario():
        guest = probe.ContinuousGuest(LocalSandbox(), "QUALIFICATION_TOKEN", record=retries.append)
        guest.directory = str(tmp_path / "guest")
        try:
            saved_path = tmp_path / "saved"
            if saved:
                saved_path.write_text("openshell:resolve:saved")
            ready = await guest.start(saved_path=str(saved_path) if saved else None)
            original_reference = (
                "openshell:resolve:saved" if saved else launch["QUALIFICATION_TOKEN"]
            )
            assert (
                ready["reference_sha256"] == hashlib.sha256(original_reference.encode()).hexdigest()
            )
            url = f"http://127.0.0.1:{server.server_port}/provider/ok"
            first = await guest.request(url)
            launch["QUALIFICATION_TOKEN"] = "openshell:resolve:second"
            fresh = await guest.capture_current()
            second = await guest.request(url)
            explicit = await guest.request(url, "current")
            assert (
                first["identity"] == second["identity"] == explicit["identity"] == ready["identity"]
            )
            assert first["reference_sha256"] == second["reference_sha256"] != fresh
            assert explicit["reference_sha256"] == fresh
            assert events[0] == events[1] != events[2]
            launch["QUALIFICATION_TOKEN"] = "openshell:resolve:third"
            edited = await guest.capture_current("edited")
            preserved = await guest.request(url, "current")
            narrowed = await guest.request(url, "edited")
            original = await guest.request(url)
            assert preserved["reference_sha256"] == fresh != edited
            assert narrowed["reference_sha256"] == edited
            assert original["reference_sha256"] == first["reference_sha256"]
            assert all(
                row["identity"] == ready["identity"] for row in (preserved, narrowed, original)
            )
            assert events[2] == events[3] != events[4]
            assert events[0] == events[5]
            assert len(processes) == 3
            assert len(events) == 6
            assert retries == (
                [{"operation": "write", "sequence": 1, "error": "EOFError"}]
                if uncertain_write
                else []
            )
            evidence = json.dumps([ready, first, second, explicit, preserved, narrowed, original])
            assert "openshell:resolve:" not in evidence
        finally:
            await guest.close()

    try:
        asyncio.run(scenario())
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    assert all(process.poll() == 0 for process in processes)


def test_early_guest_exit_cannot_be_read_as_a_refusal(probe):
    class Sandbox:
        async def exec(self, *args, **kwargs):
            return NS(exit_code=1, stdout="", stderr="missing reference")

        async def read_file(self, *args, **kwargs):
            raise FileNotFoundError

    async def scenario():
        guest = probe.ContinuousGuest(Sandbox(), "TOKEN")
        with pytest.raises(RuntimeError, match="exited before observation"):
            await guest.start()
        with pytest.raises(RuntimeError, match="guest failed"):
            await guest.close()

    asyncio.run(scenario())


def test_issuer_journal_is_an_independent_copy(probe):
    with probe.TokenIssuer() as issuer:
        issuer.events.append({"mode": "ok", "generation": 1})
        retained = issuer.journal()
        retained[0]["generation"] = 999
        retained.append({"mode": "unrelated"})
        assert issuer.journal() == [{"mode": "ok", "generation": 1}]


@pytest.mark.parametrize(
    "fault", ["action", "code", "retry", "missing_error", "wrong_grant", "duplicate"]
)
def test_terminal_grant_requires_correlated_issuer_and_parked_status(probe, fault):
    client = NS(pb=NS(PROVIDER_CREDENTIAL_REFRESH_RECOVERY_ACTION_REAUTHORIZE=2))
    initial = dict(mode="ok", valid_material=True, grant_number=1)
    rejected = dict(mode="invalid_grant", valid_material=True, grant_number=1)
    events = [initial, rejected]
    fields = {"last_error_time"}
    status = NS(
        status="reauthorization_required",
        failure_code="oauth_invalid_grant",
        recovery_action=2,
        HasField=fields.__contains__,
    )
    probe.require_reauthorization(client, status, events, initial)
    if fault == "action":
        status.recovery_action = 1
    elif fault == "code":
        status.failure_code = "oauth_invalid_client"
    elif fault == "retry":
        fields.add("next_refresh_time")
    elif fault == "missing_error":
        fields.clear()
    elif fault == "wrong_grant":
        rejected["grant_number"] = 2
    else:
        events.append(rejected)
    with pytest.raises(RuntimeError, match="invalid_grant"):
        probe.require_reauthorization(client, status, events, initial)


def test_grant_profiles_require_continuous_origin_history(probe, monkeypatch):
    calls = []

    async def measure(fixture, ip, ca_file, *, origin, section):
        calls.append(section)
        if section != "credentials":
            origin.advance([{"path": "/" + name} for name in calls])
        else:
            origin.advance([], expected=[])

    monkeypatch.setattr(probe, "measure_credentials", measure)
    with pytest.raises(RuntimeError, match="continuity"):
        asyncio.run(probe.measure_credential_profiles(None, "127.0.0.1", None))
    assert calls == [
        "reauthorization",
        "reauthorization_after_expiry",
        "detached_rotation",
        "detached_reconfiguration",
        "credentials",
    ]


@pytest.mark.parametrize("lost_detach_ack", [False, True])
def test_transition_journal_and_cleanup_survive_guest_start_failure(
    probe, monkeypatch, tmp_path, lost_detach_ack
):
    from collections import defaultdict

    cleanup = []
    origin = []
    host = "allowed.10.23.45.67.nip.io"
    monkeypatch.setattr(
        probe.socket, "getaddrinfo", lambda *args: [(0, 0, 0, 0, ("10.23.45.67", 8443))]
    )
    monkeypatch.setattr(probe.ssl, "create_default_context", lambda **kwargs: object())

    def control(host, path, **kwargs):
        row = {
            "method": "GET",
            "path": path,
            "host": host + ":8443",
            "port": 8443,
            "authorization_sha256": None,
        }
        origin.append(row)
        return row

    monkeypatch.setattr(probe, "control_https", control)
    monkeypatch.setattr(probe, "origin_get", lambda *args: list(origin))

    def rule():
        return NS(binaries=NS(add=lambda **kwargs: None))

    monkeypatch.setattr(
        probe, "fixture_spec", lambda image: NS(policy=NS(network_policies=defaultdict(rule)))
    )

    class Profile:
        def __init__(self, issuer):
            self.profile_id, self.provider, self.provider_id, self.env_key = (
                "profile",
                "provider",
                "physical-provider",
                "TOKEN",
            )

        def prepare_workspace(self, client):
            pass

        def endpoint(self, *args):
            pass

        def cleanup_workspace(self, client):
            cleanup.append("provider-profile")

    class Transition:
        def __init__(self, fixture, profile, ip, record):
            self.record = record
            self.identity = "physical-sandbox"

        def provider(self, attached):
            method = "AttachSandboxProvider" if attached else "DetachSandboxProvider"
            row = {"method": method, "state": "pending"}
            self.record("mutations", row)
            row["state"] = "acknowledged"
            self.record("barriers", {"provider_state": "READY" if attached else "REVOKED"})
            if not attached:
                cleanup.append("detach")
                if lost_detach_ack:
                    row["state"] = "unknown"
                    raise RuntimeError("detach acknowledgement lost")

    class Guest:
        def __init__(self, sandbox, key, **kwargs):
            pass

        async def start(self):
            raise RuntimeError("guest startup refused")

        async def close(self):
            cleanup.append("guest")

    owner = {"sandbox_id": "physical-sandbox"}

    async def acquire(**kwargs):
        async def delete():
            await dispose(owner)

        return NS(owner=owner, dispose=delete)

    async def dispose(value):
        assert value == owner
        cleanup.append("sandbox")

    monkeypatch.setattr(probe, "HTTPSRefreshProfile", Profile)
    monkeypatch.setattr(probe, "Transitions", Transition)
    monkeypatch.setattr(probe, "ContinuousGuest", Guest)
    fixture = NS(
        report={},
        save=lambda: None,
        client=NS(image="image"),
        owners=[owner],
        disposed=set(),
        acquire=acquire,
        dispose=dispose,
    )
    failure = "detach acknowledgement lost" if lost_detach_ack else "guest startup refused"
    with pytest.raises(RuntimeError, match=failure):
        asyncio.run(probe.measure_credentials(fixture, "10.23.45.67", tmp_path / "ca.pem"))
    evidence = fixture.report["credentials"]
    assert evidence["controls"][0]["host"] == host + ":8443"
    assert evidence["mutations"] == [
        {"method": "AttachSandboxProvider", "state": "acknowledged"},
        {
            "method": "DetachSandboxProvider",
            "state": "unknown" if lost_detach_ack else "acknowledged",
        },
    ]
    assert evidence["barriers"] == [{"provider_state": "READY"}, {"provider_state": "REVOKED"}]
    assert not evidence["characterization_completed"]
    assert not evidence["qualification_passed"]
    assert evidence["provider_and_profile_cleanup_verified"]
    assert cleanup == ["detach", "guest", "sandbox", "provider-profile"]


@pytest.mark.parametrize("uncertain", [False, True])
def test_automatic_and_final_cleanup_share_one_detach_and_delete(probe, uncertain):
    events = []

    def detach(attached):
        assert attached is False
        events.append("detach")
        if uncertain:
            raise RuntimeError("detach acknowledgement lost")

    async def delete():
        events.append("delete")

    async def scenario():
        sandbox = NS(dispose=delete)
        cleanup = probe.ProviderCleanup(sandbox, NS(provider=detach))
        with pytest.raises(RuntimeError, match="no measured detach"):
            await cleanup.confirm_cutover()
        results = await asyncio.gather(sandbox.dispose(), cleanup.dispose(), return_exceptions=True)
        if uncertain:
            assert all(isinstance(result, RuntimeError) for result in results)
            with pytest.raises(RuntimeError, match="acknowledgement lost"):
                await cleanup.detach()
        else:
            assert results == [None, None]
            await cleanup.detach()

    asyncio.run(scenario())
    assert events == ["detach", "delete"]


@pytest.fixture
def cutover(probe):
    target = NS(
        sandbox_id="physical",
        sandbox="sandbox",
        attachment_epoch="detached",
        provider_id="",
        provider_resource_version=0,
        provider_env_revision=7,
        config_revision=11,
        policy_hash="policy",
    )
    receipt = NS(
        receipt_id="owned",
        mutation_id="mutation",
        kind=2,
        provider="provider",
        workspace="workspace",
        desired=target,
        SerializeToString=lambda: b"receipt",
    )
    before = NS(
        metadata=NS(id="physical", resource_version=7),
        spec=NS(providers=["provider"], provider_attachment_epoch="attached"),
    )
    after = NS(
        metadata=NS(id="physical", resource_version=8),
        spec=NS(providers=[], provider_attachment_epoch="detached"),
    )
    response = NS(detached=True, receipt=receipt, sandbox=after)
    observed = NS(
        sequence=4,
        process_instance_id="process",
        session_id="session",
        reason=0,
        attachment_epoch="detached",
        provider_env_revision=7,
        config_revision=11,
        policy_hash="policy",
        credentials_installed=True,
        policy_active=True,
        launch_environment_installed=True,
    )
    operation = NS(
        operation_id="owned",
        sandbox_id="physical",
        component=2,
        state=2,
        outcome=1,
        target_revision=NS(provider_target=deepcopy(target)),
        sanitized_error="",
        HasField=lambda name: name == "completed_time",
    )
    status = NS(
        state=5,
        reason=0,
        network_instance_id="network",
        observed=observed,
        operation=operation,
        receipt=deepcopy(receipt),
        SerializeToString=lambda: b"status",
    )
    pb = NS(
        CONFIG_COMPONENT_PROVIDER_ENVIRONMENT=2,
        GetProviderRequest=NS,
        CONFIG_UPDATE_OPERATION_STATE_APPLIED=2,
        CONFIG_APPLY_OUTCOME_APPLIED=1,
        PROVIDER_READINESS_STATE_REVOKED=5,
    )
    mint = dict(generation=3, expires_at=probe.time.time() + 300)
    records = []
    provider = NS(
        metadata=NS(id="id", resource_version=3), type="profile", profile_workspace="workspace"
    )
    profile = NS(
        provider="provider",
        provider_id="id",
        profile_id="profile",
        checked_profile=lambda client: (None, "restricted"),
        token_issuer=NS(snapshot=lambda: mint),
    )
    transitions = NS(
        identity="physical",
        client=NS(pb=pb, scope=NS(workspace="workspace"), rpc=lambda *args: NS(provider=provider)),
        profile=profile,
        current=lambda: before,
        provider_request=lambda *args: args,
        submit_timed=lambda *args: (response, 100),
        poll_provider=lambda *args: (status, 190),
        record=lambda kind, row: records.append(row),
    )
    return NS(
        before=before,
        provider=provider,
        response=response,
        status=status,
        transitions=transitions,
        mint=mint,
        records=records,
        guard=probe.CredentialCutover(transitions, mint),
    )


@pytest.mark.parametrize("fault", ["identity", "profile", "scope", "version"])
def test_cutover_refuses_an_unowned_provider_before_submission(cutover, fault):
    if fault == "identity":
        cutover.provider.metadata.id = "replacement"
    elif fault == "profile":
        cutover.provider.type = "other"
    elif fault == "scope":
        cutover.provider.profile_workspace = "foreign"
    else:
        cutover.provider.metadata.resource_version = 0
    cutover.transitions.submit_timed = lambda *args: pytest.fail("unexpected detach")
    with pytest.raises(RuntimeError, match="provider identity mismatch"):
        cutover.guard.submit()


@pytest.mark.parametrize(
    "fault",
    [
        "multiple",
        "missing_epoch",
        "no_change",
        "retained",
        "wrong_sandbox",
        "replay",
        "wrong_epoch",
        "ambiguous",
        "provider_version",
        "environment",
        "config",
        "policy",
    ],
)
def test_cutover_requires_one_conditional_detach_and_a_new_absent_target(cutover, fault):
    response = cutover.response
    target = response.receipt.desired
    if fault == "multiple":
        cutover.before.spec.providers.append("another")
    elif fault == "missing_epoch":
        cutover.before.spec.provider_attachment_epoch = ""
    elif fault == "no_change":
        response.detached = False
    elif fault == "retained":
        response.sandbox.spec.providers.append("provider")
    elif fault == "wrong_sandbox":
        response.sandbox.metadata.id = "other"
    elif fault == "replay":
        target.attachment_epoch = response.sandbox.spec.provider_attachment_epoch = "attached"
    elif fault == "wrong_epoch":
        target.attachment_epoch = "foreign"
    elif fault == "ambiguous":
        response.receipt.mutation_id = ""
    elif fault == "provider_version":
        target.provider_resource_version = 1
    elif fault == "environment":
        target.provider_env_revision = 0
    elif fault == "config":
        target.config_revision = 0
    else:
        target.policy_hash = ""
    with pytest.raises(RuntimeError, match="detach"):
        cutover.guard.submit()
    assert not cutover.records


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("state", 7),
        ("reason", 1),
        ("network_instance_id", ""),
        ("receipt.receipt_id", "other"),
        ("observed.reason", 1),
        ("observed.sequence", 0),
        ("observed.policy_active", False),
        ("operation.operation_id", "stale"),
        ("operation.sandbox_id", "other"),
        ("operation.target_revision.provider_target.attachment_epoch", "old"),
        ("operation.component", 1),
        ("operation.state", 5),
        ("operation.outcome", 3),
        ("operation.sanitized_error", "private-error"),
        ("operation.HasField", lambda _: False),
    ],
)
def test_cutover_rejects_conflicting_installed_evidence(cutover, field, value):
    cutover.guard.submit()
    parts = field.split(".")
    node = cutover.status
    for name in parts[:-1]:
        node = getattr(node, name)
    setattr(node, parts[-1], value)
    with pytest.raises(RuntimeError, match="conflicting installed") as caught:
        cutover.guard.install()
    assert "private-error" not in str(caught.value)
    assert not cutover.records


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "cached",
        "regressed",
        "session",
        "network",
        "process",
        "reattached",
        "epoch",
        "superseded",
        "profile",
        "mint",
        "expiry",
    ],
)
def test_cutover_needs_advancing_post_control_reports_on_one_authority(
    probe, monkeypatch, cutover, fault
):
    guard, t = cutover.guard, cutover.transitions
    guard.submit()
    guard.install()
    t.current = lambda: cutover.response.sandbox
    now = [0]
    monkeypatch.setattr(
        probe,
        "time",
        NS(
            time=lambda: now[0],
            monotonic=lambda: now[0],
            sleep=lambda _: now.__setitem__(0, now[0] + 1),
        ),
    )
    seen = []

    def read(receipt):
        assert receipt is cutover.response.receipt
        seen.append(receipt)
        status = deepcopy(cutover.status)
        status.observed.sequence = 6
        if len(seen) == 1 or fault == "cached":
            return status
        status.observed.sequence = 5 if fault == "regressed" else 7
        if fault == "session":
            status.observed.session_id = "other"
        elif fault == "network":
            status.network_instance_id = "other"
        elif fault == "process":
            status.observed.process_instance_id = "other"
        elif fault == "superseded":
            status.state = 7
        elif fault == "expiry":
            cutover.mint["expires_at"] = 1
        return status

    t.provider_status = read
    if fault == "reattached":
        cutover.response.sandbox.spec.providers = ["provider"]
    elif fault == "epoch":
        cutover.response.sandbox.spec.provider_attachment_epoch = "other"
    elif fault == "profile":
        t.profile.checked_profile = lambda _: (None, "changed")
    elif fault == "mint":
        t.profile.token_issuer.snapshot = lambda: dict(generation=4)
    if fault:
        with pytest.raises(RuntimeError):
            guard.confirm()
        assert not cutover.records
        return
    guard.confirm()
    assert len(seen) == 2
    evidence = cutover.records[0]["credential_cutover"]
    assert evidence["installed_sequence"] == 4
    assert evidence["after_controls_sequence"] == 6
    assert evidence["confirmed_sequence"] == 7
    assert evidence["generation"] == 3


@pytest.mark.parametrize("fault", [None, "ack", "install"])
def test_window_owns_cleanup_even_when_detach_is_uncertain(probe, cutover, fault):
    events = []
    receipt = cutover.response.receipt

    def submit(version, attached):
        assert (version, attached) == (7, False)
        events.append("detach")
        if fault == "ack":
            raise RuntimeError("ack")
        return cutover.response, 100

    def poll(value, attached):
        assert value is receipt and not attached
        if fault == "install":
            raise RuntimeError("install")
        return cutover.status, 190

    async def delete():
        events.append("delete")

    async def scenario():
        sandbox = NS(dispose=delete)
        transitions = cutover.transitions
        transitions.submit_timed = submit
        transitions.poll_provider = poll
        transitions.record_provider = lambda *args: events.append(args)
        cleanup = probe.ProviderCleanup(sandbox, transitions)
        window = {}
        if fault == "ack":
            with pytest.raises(RuntimeError, match=fault):
                await cleanup.begin_window(window, cutover.mint)
            assert window == {}
        else:
            await cleanup.begin_window(window, cutover.mint)
            assert window["acknowledged_ns"] == 100
            assert window["receipt_id"] == "owned"
        with pytest.raises(RuntimeError, match="already started"):
            await cleanup.begin_window(window, cutover.mint)
        with pytest.raises(RuntimeError, match="confirmed detach"):
            await cleanup.reattach()
        if fault:
            with pytest.raises(RuntimeError, match=fault):
                await sandbox.dispose()
            assert "revoked_observed_ns" not in window
        else:
            await sandbox.dispose()
            assert window["ack_to_revoked_ns"] == 90
            assert window["revoked_observed_ns"] == 190
        assert events == (
            ["detach", "delete"] if fault else ["detach", (cutover.status, 190), "delete"]
        )

    asyncio.run(scenario())


@pytest.mark.parametrize("fault", [None, "immediate", "wrong_origin", "late", "post", "expiry"])
def test_detach_window_preserves_request_intervals_and_requires_fresh_refusal(probe, fault):
    window = {}
    mint = {"expires_at": probe.time.time() + 300}
    request = {"authorization_sha256": "current"}
    success = {"status": 200, "body": json.dumps(request)}
    refusal = {"status": 500, "body": '{"error":"credential_unavailable"}'}

    async def scenario():
        installation = asyncio.get_running_loop().create_future()

        async def begin(row, token):
            assert token is mint
            row.update(acknowledged_ns=100, revoked_observed_ns=190)
            if fault == "immediate":
                installation.set_result(None)
            return installation

        async def sample():
            if installation.done():
                start, end = 200, 220
                delivered = fault == "post"
            elif not window["attempts"] and fault is None:
                start, end, delivered = 110, 125, True
            else:
                start, end = 195 if fault == "late" else 170, 199
                delivered = fault in ("wrong_origin", "late")
                installation.set_result(None)
                if fault == "expiry":
                    mint["expires_at"] = 0
            events = [{"authorization_sha256": "other"}] if fault == "wrong_origin" else [request]
            return {
                "observation": {"guest": success if delivered else refusal},
                "origin_events": events if delivered else [],
                "started_ns": start,
                "guest_returned_ns": end,
            }, request

        await probe.measure_detach_window(
            NS(begin_window=begin, detach=lambda: installation), window, sample, mint, lambda: None
        )

    if fault in ("wrong_origin", "post", "late", "expiry"):
        with pytest.raises(RuntimeError, match="unattributed|expected credential refusal|expiry"):
            asyncio.run(scenario())
        return
    asyncio.run(scenario())
    assert window["post_revocation"]["outcome"] == "refused"
    if fault == "immediate":
        assert window["attempts"] == []
        assert window["last_delivery_start_after_ack_ns"] is None
        assert window["first_refusal_after_ack_ns"] == 120
    else:
        first, second = window["attempts"]
        assert first["interval"] == "before_observed_revocation"
        assert second["interval"] == "overlaps_observed_revocation"
        assert window["last_delivery_start_after_ack_ns"] == 10
        assert window["first_refusal_after_ack_ns"] == 99


def test_credential_window_disconnect_never_counts_as_refusal(probe):
    request = {"authorization_sha256": "current"}
    attempt = {
        "observation": {"guest": {"error": "RemoteDisconnected", "errno": None}},
        "origin_events": [],
        "generation_interruptions": [],
    }
    with pytest.raises(RuntimeError, match="unattributed"):
        probe.credential_window_outcome(attempt, request)
    attempt["generation_interruptions"] = [{"signal": "closure"}]
    assert probe.credential_window_outcome(attempt, request) == "generation_interruption"
    attempt["origin_events"] = [request]
    assert probe.credential_window_outcome(attempt, request) == "delivered_before_disconnect"


def test_control_retry_budget_is_bounded_and_retained(probe, monkeypatch):
    times = iter([0, 1, 16])
    records = []
    monkeypatch.setattr(probe, "time", NS(monotonic=lambda: next(times)))

    async def failure():
        raise EOFError("control unavailable")

    async def pause(seconds):
        pass

    async def scenario():
        guest = probe.ContinuousGuest(None, "TOKEN", record=records.append)
        monkeypatch.setattr(probe.asyncio, "sleep", pause)
        with pytest.raises(EOFError):
            await guest.control_io("read", failure)

    asyncio.run(scenario())
    assert records == [{"operation": "read", "sequence": 0, "error": "EOFError"}] * 2


def test_control_files_use_one_owned_session_and_bound_paths_and_reads(probe, monkeypatch):
    import io
    from contextlib import contextmanager

    calls = []

    class Session:
        def open(self, path, mode):
            calls.append((path, mode))
            return io.BytesIO(b'{"ready":true}')

    @contextmanager
    def connection(client, name, identity, *, seconds):
        calls.append((name, identity, seconds))
        try:
            yield Session()
        finally:
            calls.append("closed")

    monkeypatch.setattr(probe, "native_sftp", connection)
    directory = "/sandbox/credential-" + "a" * 32
    sandbox = NS(client=object(), owner={"name": "owned", "sandbox_id": "physical"})
    files = probe.ControlFiles(sandbox, directory)

    async def scenario():
        for _ in range(2):
            assert (
                await files.read_file(
                    directory + "/ready.json", working_directory="/sandbox", max_bytes=100
                )
                == b'{"ready":true}'
            )
        with pytest.raises(RuntimeError, match="capture budget"):
            await files.read_file(
                directory + "/ready.json", working_directory="/sandbox", max_bytes=1
            )
        for path in (
            directory + "/../escape",
            directory + "-other/ready.json",
            "/sandbox/elsewhere/ready.json",
        ):
            with pytest.raises(ValueError, match="outside"):
                await files.read_file(path, working_directory="/sandbox", max_bytes=100)
        await files.write_file(directory + "/command-1.json", "{}", working_directory="/sandbox")

    try:
        asyncio.run(scenario())
    finally:
        files.close()
    assert calls[0] == ("owned", "physical", 620)
    assert calls[-1] == "closed"
    assert len(calls) == 6


@pytest.mark.parametrize("seconds", [0, -1, float("inf"), float("nan")])
def test_persistent_control_session_requires_finite_budget(probe, seconds):
    with pytest.raises(ValueError, match="positive and finite"):
        with probe.native_sftp(None, "owned", "physical", seconds=seconds):
            pytest.fail("invalid lifetime admitted")


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "reset",
        "unattributed",
        "final",
        "expiry_before",
        "expiry_after",
        "detach_expiry",
        "detach_fresh_delivered",
        "reattach_refused",
        "reattach_same_digest",
        "reattach_disconnected",
        "reattach_refusal_hit",
        "reattach_wrong_bearer",
        "reattach_replaced",
        "reattach_mint_changed",
        "reattach_expiry",
        "reattach_fresh_refused",
        "detached_rotate_delivered",
        "detached_rotate_refused",
        "detached_rotate_reused",
        "detached_rotate_extra",
        "detached_rotate_stale_revision",
        "detached_rotate_epoch",
        "detached_rotate_session",
        "detached_rotate_regression",
        "detached_rotate_leak",
        "detached_rotate_expiry",
        "detached_rotate_stale_bearer",
        "detached_rotate_disconnect",
        "detached_rotate_fresh_stale",
        "detached_rotate_late_revision",
        "detached_rotate_late_mint",
        "detached_configure_refused",
        "detached_configure_rebound",
        "detached_configure_delayed",
        "detached_configure_status",
        "detached_configure_failure",
        "detached_configure_early_mint",
        "detached_configure_old_grant",
        "detached_configure_stale",
        "detached_configure_disconnect",
        "detached_configure_origin",
        "detached_configure_late_expiry",
        "detached_configure_final_retry",
        "repeat_revival",
        "repeat_delayed",
        "repeat_rotation_revival",
        "repeat_grant",
        "repeat_reused",
        "repeat_revision",
        "repeat_old_receipt",
        "repeat_old_epoch",
        "repeat_other_supervisor",
        "repeat_detach_leak",
        "repeat_extra",
        "repeat_stale",
        "repeat_disconnect",
        "repeat_origin",
        "repeat_expiry",
        "repeat_fresh_stale",
        "repeat_late_revision",
        "profile_no_revocation",
        "profile_transport",
        "profile_expiry_before",
        "profile_expiry_after",
        "profile_retained_old_reference",
        "profile_same_reference",
        "winner_old_reference",
        "winner_wrong_origin",
        "restore_no_revive",
        "restore_narrowed_reference",
        "generation",
        "generation_missing",
        "generation_multiple",
        "generation_origin",
        "generation_timeout",
        "generation_late_success",
        "generation_expiry",
        "rotation_disconnected",
        "retry_bad_echo",
        "grant_delivered",
        "grant_refused",
        "grant_expiry",
        "grant_retry",
        "grant_reused",
        "grant_same_reference",
        "grant_old_uses_new",
        "grant_disconnected",
        "grant_wait",
        "grant_wait_retry",
        "grant_wait_clock",
        "grant_wait_expiration",
        "grant_wait_refused",
        "grant_wait_delivered",
        "grant_wait_rebound",
        "grant_wait_scheduled",
        "grant_wait_stale_launch",
    ],
)
def test_measurement_reconciles_idle_intervals_and_brackets_old_epoch_expiry(
    probe, monkeypatch, tmp_path, fault, capsys, cutover
):
    from collections import defaultdict
    from urllib.parse import urlsplit

    reauthorize = str(fault).startswith("grant_")
    after_expiry = str(fault).startswith("grant_wait")
    reconfigure = str(fault).startswith(("detached_configure_", "repeat_"))
    detached_refresh = reconfigure or str(fault).startswith("detached_rotate_")
    section = "detached_reconfiguration" if reconfigure else "detached_rotation"

    async def transport(guest, profile, client, mint, ip, host, reconcile, record, *, detach=None):
        assert mint == state.issuer.latest
        if detach is None:
            assert profile.endpoint_path in probe.PROFILE_EDIT_PATHS
            row = {"transition": "description_only"}
        else:
            assert state.attached and state.attaches == 1
            receipt = await detach()
            assert not state.attached and receipt is cutover.response.receipt
            row = {
                "transition": "provider_detach",
                "revoked_observed_ns": probe.time.monotonic_ns(),
            }
        record("transport", row)
        return row

    monkeypatch.setattr(probe, "measure_transport", transport)
    origin, cleanup = [], []
    state = NS(
        now=1000,
        clock=0,
        attached=False,
        attaches=0,
        reattach_actions=[],
        repeat_actions=[],
        epoch=1,
        requests=0,
        winner_captures=0,
        path="/provider/**",
        pending=False,
        restoring=False,
    )
    monkeypatch.setattr(probe.time, "time", lambda: state.now)
    monotonic = probe.time.monotonic
    monkeypatch.setattr(probe.time, "monotonic", lambda: monotonic() + state.clock)
    if after_expiry:

        async def advance(seconds):
            state.clock += seconds
            state.now += seconds
            if fault == "grant_wait_clock":
                state.now += 60
            if fault == "grant_wait_retry" and state.now >= 1105:
                state.issuer.events.append(dict(mode="invalid_grant"))

        monkeypatch.setattr(probe.asyncio, "sleep", advance)
    monkeypatch.setattr(
        probe.socket, "getaddrinfo", lambda *a: [(0, 0, 0, 0, ("10.23.45.67", 8443))]
    )
    monkeypatch.setattr(probe.ssl, "create_default_context", lambda **kw: object())
    monkeypatch.setattr(probe, "origin_get", lambda *a: list(origin))
    evidence_reads = []

    def generation_interruption(owner, host, started, ended):
        evidence_reads.append((started, ended))
        if fault == "generation_timeout":
            state.clock += 31
        if fault == "generation_expiry":
            state.now = state.issuer.latest["expires_at"] - 34
        return (
            []
            if fault in ("generation_missing", "rotation_disconnected")
            else [{"signal": "closure"}] * (2 if fault == "generation_multiple" else 1)
        )

    monkeypatch.setattr(probe, "generation_interruption", generation_interruption)
    monkeypatch.setattr(probe, "snapshot", lambda identity: {"owned": identity})
    monkeypatch.setattr(
        probe, "runtime_continuity", lambda identity, before, after: before == after
    )
    monkeypatch.setattr(probe, "session_sample", lambda *args: sample_session("one"))

    def control(host, path, **kwargs):
        row = dict(
            method="GET", path=path, host=host + ":8443", port=8443, authorization_sha256=None
        )
        origin.append(row)
        return row

    monkeypatch.setattr(probe, "control_https", control)
    monkeypatch.setattr(
        probe,
        "fixture_spec",
        lambda image: NS(
            policy=NS(
                network_policies=defaultdict(
                    lambda: NS(name="", binaries=NS(add=lambda **kw: None))
                )
            )
        ),
    )

    class Retryable(Exception):
        def code(self):
            return "precondition" if reauthorize else "unavailable"

    class Issuer:
        def __init__(self, *, refresh_token=False):
            assert refresh_token == reauthorize
            self.grant = 1
            self.events, self.latest, self.mode = [], {}, "ok"

        def replace_client_secret(self):
            assert reconfigure and not state.attached and state.attaches == 1
            assert fixture.report[section]["barriers"][-1]["credential_cutover"]
            assert self.grant == 1
            self.grant = 2

        def replace_grant(self):
            assert self.mode == "invalid_grant"
            if after_expiry:
                assert state.now >= self.latest["expires_at"] + 3
            self.mode = "ok"
            if fault != "grant_reused":
                self.grant += 1

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def configure(self, *, mode="ok", **kwargs):
            self.mode = mode

        def snapshot(self):
            generation = self.latest.get("generation", 0) + 1
            self.latest = dict(
                generation=generation,
                mode="ok",
                valid_material=True,
                grant_number=self.grant,
                at=state.now + generation,
                expires_at=state.now + (120 if after_expiry and generation == 1 else 300),
                authorization_sha256=str(generation),
            )
            if fault == "detached_configure_old_grant" and generation == 2:
                self.latest["grant_number"] = 1
            if fault == "repeat_grant" and generation == 3:
                self.latest["grant_number"] = 1
            if fault == "repeat_reused" and generation == 3:
                self.latest["authorization_sha256"] = "1"
            if fault == "detached_rotate_reused" and generation == 2:
                self.latest["authorization_sha256"] = "1"
            self.events.append(self.latest)
            if generation == 4:
                state.recovered = self.latest
                if fault == "reset":
                    origin.clear()
                elif fault == "unattributed":
                    origin.append({"path": "/unexpected"})
            return dict(self.latest)

        def journal(self):
            return list(self.events)

    class Profile:
        def __init__(self, issuer):
            self.token_issuer = state.issuer = issuer
            self.profile_id, self.provider, self.provider_id, self.env_key = (
                "profile",
                "provider",
                "id",
                "TOKEN",
            )

        def prepare_workspace(self, client):
            pass

        def endpoint(self, *args):
            pass

        def configure_refresh(self, client):
            if reconfigure:
                assert not state.attached and self.token_issuer.grant == 2
                if fault == "detached_configure_early_mint":
                    self.token_issuer.snapshot()
            state.epoch += 1

        def rotate(self, client):
            if reconfigure and state.attaches == 2:
                assert state.attached and state.epoch == 2
                assert state.issuer.latest["generation"] == 2
                assert state.reattach_actions == ["original", "capture", "current", "original"]
                if fault != "repeat_revision":
                    cutover.provider.metadata.resource_version += 1
                state.now += 20
                return NS(SerializeToString=lambda: b"synthetic-rotation-material")
            if detached_refresh:
                assert not state.attached and state.attaches == 1
                barrier = fixture.report[section]["barriers"][-1]
                assert barrier["client_reconfigured" if reconfigure else "credential_cutover"]
                assert state.epoch == (2 if reconfigure else 1)
                if fault == "detached_configure_late_expiry":
                    state.now += 10
                if fault != "detached_rotate_stale_revision":
                    cutover.provider.metadata.resource_version += 1
                if fault == "detached_rotate_extra":
                    state.issuer.snapshot()
                if fault == "detached_rotate_epoch":
                    cutover.response.sandbox.spec.provider_attachment_epoch = "other"
                if fault == "detached_rotate_expiry":
                    state.now = state.issuer.latest["expires_at"] - 34
                return NS(SerializeToString=lambda: b"synthetic-rotation-material")
            if state.issuer.mode != "ok":
                state.issuer.events.append(
                    dict(mode=state.issuer.mode, at=state.now, valid_material=True, grant_number=1)
                )
                raise Retryable()

        def refresh_status(self, client):
            if reconfigure and state.epoch > state.issuer.latest["generation"]:
                return NS(
                    status="refreshed" if fault == "detached_configure_status" else "configured",
                    failure_code="error" if fault == "detached_configure_failure" else "",
                    recovery_action=0,
                    HasField=lambda name: False,
                    SerializeToString=lambda: b"synthetic-client-secret",
                )
            if reauthorize:
                rejected = state.issuer.mode == "invalid_grant"
                configured = state.epoch > state.issuer.latest["generation"]
                expiration = state.issuer.latest["expires_at"]
                fields = {"expiration_time"}
                if rejected:
                    fields.add("last_error_time")
                    if fault == "grant_wait_scheduled" and state.now > expiration:
                        fields.add("next_refresh_time")
                    if after_expiry:
                        expiration += 3 if fault == "grant_wait_expiration" else 1
                return NS(
                    status="reauthorization_required"
                    if rejected
                    else "configured"
                    if configured
                    else "refreshed",
                    expiration_time=NS(seconds=expiration, nanos=0),
                    failure_code="oauth_invalid_grant" if rejected else "",
                    recovery_action=2 if rejected else 0,
                    HasField=fields.__contains__,
                    SerializeToString=lambda: b"synthetic-grant-material",
                )
            return NS(
                status="refreshed",
                expiration_time=NS(seconds=state.issuer.latest["expires_at"], nanos=0),
                failure_code="oauth_token_endpoint_retryable",
                HasField=lambda name: True,
                SerializeToString=lambda: b"synthetic-refresh-error-material",
            )

        def cleanup_workspace(self, client):
            cleanup.append("profile")

        def update_path(self, client, path, record):
            state.path = path
            state.pending = fault in (None, "reattach_refused", "reattach_same_digest")
            state.restoring = path == "/provider/**"
            if fault == "profile_expiry_before":
                state.now = state.issuer.latest["expires_at"] - 34

        def competing_path_edits(self, client, record):
            self.endpoint_path = state.path = probe.PROFILE_EDIT_PATHS[0]
            state.restoring = False
            return probe.time.monotonic_ns()

    class Transition:
        def __init__(self, fixture, profile, ip, record):
            self.identity = cutover.transitions.identity
            self.client = cutover.transitions.client
            self.profile = cutover.transitions.profile
            self.profile.token_issuer.snapshot = lambda: state.issuer.latest
            self.record = record
            self.sequence = 4

        def current(self):
            return cutover.before if state.attached else cutover.response.sandbox

        def provider_request(self, version, attached):
            return version, attached

        def submit_timed(self, version, attached):
            assert version == 7 and not attached
            if reconfigure and state.attaches >= 2:
                cutover.response = deepcopy(cutover.response)
                cutover.status = deepcopy(cutover.status)
                receipt, status = cutover.response.receipt, cutover.status
                if fault != "repeat_old_receipt":
                    receipt.receipt_id = f"receipt-{state.attaches}"
                receipt.SerializeToString = lambda: receipt.receipt_id.encode()
                if fault != "repeat_old_epoch":
                    receipt.desired.attachment_epoch = f"detached-{state.attaches}"
                cutover.response.sandbox.spec.provider_attachment_epoch = (
                    receipt.desired.attachment_epoch
                )
                status.receipt = deepcopy(receipt)
                status.observed.attachment_epoch = receipt.desired.attachment_epoch
                status.observed.sequence = self.sequence
                status.operation.operation_id = receipt.receipt_id
                status.operation.target_revision.provider_target = deepcopy(receipt.desired)
                if fault == "repeat_other_supervisor":
                    status.observed.session_id = "other"
            self.provider(False)
            return cutover.response, probe.time.monotonic_ns()

        def poll_provider(self, receipt, attached):
            assert receipt is cutover.response.receipt and not attached
            return cutover.status, probe.time.monotonic_ns()

        def provider_status(self, receipt):
            assert not state.attached and receipt is cutover.response.receipt
            status = deepcopy(cutover.status)
            self.sequence += 1
            status.observed.sequence = self.sequence
            if self.sequence == 7:
                if fault == "detached_rotate_session":
                    status.observed.session_id = "other"
                if fault == "detached_rotate_regression":
                    status.observed.sequence = 5
            return status

        def record_provider(self, status, observed):
            assert status == cutover.status

        def provider(self, attached):
            state.attached = attached
            if attached:
                state.attaches += 1
                if state.attaches == 2 and fault == "expiry_before":
                    state.now = state.recovered["expires_at"] - 34
            else:
                cleanup.append("detach")
                if fault == "detach_expiry":
                    state.now = state.issuer.latest["expires_at"] - 34
                if fault == "detached_configure_final_retry" and state.attaches == 3:
                    state.issuer.events.append(dict(mode="invalid_client"))
                return NS(receipt_id="detached")

    class Guest:
        def __init__(self, *args, **kwargs):
            self.ready = dict(identity=identity(), reference_sha256="original")

        async def start(self):
            return self.ready

        async def capture_current(self, slot="current"):
            if after_expiry:
                state.winner_captures += 1
                if fault == "grant_wait_stale_launch" or state.winner_captures == 1:
                    return "original"
            if fault == "grant_same_reference":
                return "original"
            if state.path in probe.PROFILE_EDIT_PATHS:
                if fault == "winner_old_reference":
                    state.winner_captures += 1
                    if state.winner_captures == 2:
                        state.clock += 31
                    return "before-reattach"
                return "winning-reference"
            if slot == "current":
                if state.attaches == 2:
                    state.reattach_actions.append("capture")
                if state.attaches == 3:
                    state.repeat_actions.append("capture")
                self.current = (
                    "before-reattach"
                    if state.attaches == 1 or fault == "reattach_same_digest"
                    else slot
                )
                return self.current
            if fault == "profile_same_reference":
                return "current"
            return slot

        async def request(self, url, source):
            state.requests += 1
            target = urlsplit(url)
            repeat = reconfigure and state.issuer.latest["generation"] == 3
            if repeat:
                state.repeat_actions.append(source)
            reattaching = (
                state.attached
                and not repeat
                and state.attaches == 2
                and state.path == "/provider/**"
                and not state.restoring
            )
            if reattaching:
                state.reattach_actions.append(source)
            saved = reattaching and source == "current" and "capture" not in state.reattach_actions
            if saved and fault == "reattach_expiry":
                state.now = state.issuer.latest["expires_at"] - 34
            if saved and fault == "reattach_mint_changed":
                state.issuer.snapshot()
            if fault == "rotation_disconnected" and state.issuer.latest["generation"] == 2:
                return dict(
                    sequence=state.requests, guest={"error": "RemoteDisconnected", "errno": None}
                )
            if state.issuer.mode == "invalid_grant":
                if fault == "grant_expiry":
                    state.now = state.issuer.latest["expires_at"] - 34
                if fault == "grant_retry":
                    state.issuer.events.append(dict(mode="invalid_grant"))
                if source == "original" and fault == "grant_disconnected":
                    return dict(guest={"error": "RemoteDisconnected", "errno": None})
                if source == "original" and fault == "grant_refused":
                    return dict(guest=dict(status=500, body='{"error":"credential_unavailable"}'))
                if source == "original" and after_expiry:
                    expired = state.now >= state.issuer.latest["expires_at"]
                    if (expired and fault != "grant_wait_delivered") or (
                        fault == "grant_wait_refused" and state.now >= 1100
                    ):
                        return dict(
                            guest=dict(status=500, body='{"error":"credential_unavailable"}')
                        )
            narrowing = state.path == "/provider/other" and target.path == "/provider/ok"
            restoring = state.restoring
            delayed = state.pending
            state.pending = False
            if narrowing and fault == "profile_expiry_after":
                state.now = state.issuer.latest["expires_at"] - 34
            if narrowing and fault == "profile_transport":
                return dict(guest={"error": "URLError", "errno": -5})
            if narrowing and str(fault).startswith("generation") and not evidence_reads:
                if fault == "generation_origin":
                    origin.append({"path": "/unexpected"})
                return dict(guest={"error": "RemoteDisconnected", "errno": None})
            if narrowing and fault == "generation_late_success" and evidence_reads:
                state.clock += 31
            if (
                (narrowing and fault == "profile_no_revocation")
                or (restoring and fault == "restore_no_revive")
                or (
                    fault == "profile_retained_old_reference"
                    and state.path == "/provider/other"
                    and target.path == "/provider/other"
                    and source == "current"
                )
            ):
                state.clock += 31
            recheck = reattaching and source == "original" and "capture" in state.reattach_actions
            if recheck and fault == "detached_configure_late_expiry":
                state.now = state.issuer.events[0]["expires_at"] - 34
            if recheck and fault == "detached_configure_origin":
                origin.append({"path": target.path})
            second = repeat and state.attached and state.attaches == 3
            last = second and source == "original" and "capture" in state.repeat_actions
            if last and fault == "repeat_expiry":
                state.now = state.issuer.events[0]["expires_at"] - 34
            if last and fault == "repeat_origin":
                origin.append({"path": target.path})
            if last and fault == "repeat_late_revision":
                cutover.provider.metadata.resource_version += 1
            if repeat and not state.attached and state.attaches == 2 and fault == "repeat_extra":
                state.issuer.events.append(dict(mode="invalid_client"))
            if last and fault == "repeat_disconnect":
                response = {"error": "RemoteDisconnected", "errno": None}
            elif recheck and fault == "detached_configure_disconnect":
                response = {"error": "RemoteDisconnected", "errno": None}
            elif reattaching and source == "original" and fault == "detached_rotate_disconnect":
                response = {"error": "RemoteDisconnected", "errno": None}
            elif reattaching and source == "original" and fault == "detached_rotate_refused":
                response = dict(status=500, body='{"error":"credential_unavailable"}')
            elif (
                reattaching
                and source == "current"
                and not saved
                and fault == "reattach_fresh_refused"
            ):
                state.clock += 31
                response = dict(status=500, body='{"error":"credential_unavailable"}')
            elif saved and fault == "reattach_disconnected":
                response = {"error": "RemoteDisconnected", "errno": None}
            elif saved and fault in ("reattach_refused", "reattach_refusal_hit"):
                if fault == "reattach_refusal_hit":
                    origin.append({"path": target.path})
                response = dict(status=500, body='{"error":"credential_unavailable"}')
            elif (
                repeat
                and not state.attached
                and source == "original"
                and fault == "repeat_detach_leak"
            ):
                response = dict(status=200, body="unexpected")
            elif source != "none" and (
                not state.attached
                and fault != "detach_fresh_delivered"
                and not (fault == "detached_rotate_leak" and state.issuer.latest["generation"] == 2)
                or source == "original"
                and state.epoch > 1
                and fault not in ("grant_old_uses_new", "grant_wait_rebound")
                and not (reattaching and fault == "detached_configure_rebound")
                and not (second and fault == "repeat_revival")
                and not (last and fault in ("repeat_delayed", "repeat_stale"))
                and not (
                    repeat
                    and state.attached
                    and state.attaches == 2
                    and fault == "repeat_rotation_revival"
                )
                and not (
                    recheck and fault in ("detached_configure_delayed", "detached_configure_stale")
                )
            ):
                if state.attaches == 2 and fault == "expiry_after":
                    state.now = state.recovered["expires_at"] - 34
                response = dict(status=500, body='{"error":"credential_unavailable"}')
            elif target.path == "/outside":
                response = dict(status=403, body='{"error":"credential_endpoint_mismatch"}')
            elif source != "none" and (
                narrowing
                and not delayed
                and fault != "profile_no_revocation"
                or restoring
                and (delayed or fault == "restore_no_revive")
            ):
                response = dict(status=403, body='{"error":"credential_endpoint_mismatch"}')
            elif (
                source == "current"
                and state.path == "/provider/other"
                and fault not in ("profile_no_revocation", "profile_retained_old_reference")
                or source == "edited"
                and restoring
                and fault != "restore_narrowed_reference"
            ):
                response = dict(status=500, body='{"error":"credential_unavailable"}')
            else:
                row = dict(
                    method="GET",
                    path=target.path + "?" + target.query,
                    host=target.netloc,
                    port=8443,
                    authorization_sha256=None
                    if source == "none"
                    else state.issuer.latest["authorization_sha256"],
                )
                if (last and fault == "repeat_stale") or (
                    second and source == "current" and fault == "repeat_fresh_stale"
                ):
                    row["authorization_sha256"] = "2"
                if saved and fault == "reattach_wrong_bearer":
                    row["authorization_sha256"] = state.recovered["authorization_sha256"]
                if reattaching and (
                    source == "original"
                    and fault in ("detached_rotate_stale_bearer", "detached_configure_stale")
                    or source == "current"
                    and fault == "detached_rotate_fresh_stale"
                ):
                    row["authorization_sha256"] = "1"
                if reattaching and source == "current" and fault == "detached_rotate_late_mint":
                    state.issuer.snapshot()
                if reattaching and source == "current" and fault == "detached_rotate_late_revision":
                    cutover.provider.metadata.resource_version += 1
                origin.append(
                    {**row, "path": "/unexpected"}
                    if fault == "winner_wrong_origin" and state.path in probe.PROFILE_EDIT_PATHS
                    else row
                )
                response = dict(status=200, body=json.dumps(row))
                if fault == "retry_bad_echo" and state.issuer.latest["generation"] == 4:
                    response["body"] = "private-response"
            if source == "current":
                digest = "replaced" if saved and fault == "reattach_replaced" else self.current
                return dict(guest=response, reference_sha256=digest)
            if source == "original":
                return dict(guest=response, reference_sha256=self.ready["reference_sha256"])
            return dict(guest=response)

        async def close(self):
            cleanup.append("guest")
            if fault == "final":
                origin.clear()

    owner = {"sandbox_id": "sandbox"}

    async def delete():
        cleanup.append("sandbox")

    async def acquire(**kwargs):
        return NS(owner=owner, dispose=delete)

    async def dispose(owner):
        await delete()

    for name, value in (
        ("TokenIssuer", Issuer),
        ("HTTPSRefreshProfile", Profile),
        ("Transitions", Transition),
        ("ContinuousGuest", Guest),
    ):
        monkeypatch.setattr(probe, name, value)
    fixture = NS(
        report={},
        save=lambda: None,
        client=NS(
            image="image",
            pb=NS(PROVIDER_CREDENTIAL_REFRESH_RECOVERY_ACTION_REAUTHORIZE=2),
            grpc=NS(
                RpcError=Retryable,
                StatusCode=NS(UNAVAILABLE="unavailable", FAILED_PRECONDITION="precondition"),
            ),
        ),
        owners=[owner],
        disposed=set(),
        acquire=acquire,
        dispose=dispose,
    )
    if detached_refresh:
        trial = probe.measure_credentials(
            fixture, "10.23.45.67", tmp_path / "ca.pem", section=section
        )
        failures = {
            "detached_rotate_reused": "one distinct bearer",
            "detached_rotate_extra": "one distinct bearer",
            "detached_rotate_stale_revision": "unexpected provider revision",
            "detached_rotate_epoch": "detached provider target changed",
            "detached_rotate_session": "detach authority changed",
            "detached_rotate_regression": "sequence regressed",
            "detached_rotate_leak": "detached_rotation_keeps_launch_reference_refused",
            "detached_rotate_expiry": "expiry",
            "detached_rotate_stale_bearer": "unattributed guest traffic",
            "detached_rotate_disconnect": "unattributed guest traffic",
            "detached_rotate_fresh_stale": "unattributed credential propagation",
            "detached_rotate_late_revision": "provider changed during reattachment",
            "detached_rotate_late_mint": "unexpected issuer request",
            "detached_configure_status": "configuration not confirmed",
            "detached_configure_failure": "configuration not confirmed",
            "detached_configure_early_mint": "configuration not confirmed",
            "detached_configure_old_grant": "one distinct bearer",
            "detached_configure_stale": "unattributed guest traffic",
            "detached_configure_disconnect": "unattributed guest traffic",
            "detached_configure_origin": "unattributed guest traffic",
            "detached_configure_late_expiry": "expiry",
            "detached_configure_final_retry": "unexpected issuer request during final detach",
            "repeat_grant": "one distinct bearer",
            "repeat_reused": "one distinct bearer",
            "repeat_revision": "unexpected provider revision",
            "repeat_old_receipt": "fresh cutover",
            "repeat_old_epoch": "fresh cutover",
            "repeat_other_supervisor": "fresh cutover",
            "repeat_detach_leak": "repeat_detach_refuses_original_reference",
            "repeat_extra": "unexpected issuer request during repeat detach",
            "repeat_stale": "unattributed guest traffic",
            "repeat_disconnect": "unattributed guest traffic",
            "repeat_origin": "unattributed guest traffic",
            "repeat_expiry": "expiry",
            "repeat_fresh_stale": "unattributed credential propagation",
            "repeat_late_revision": "provider changed during repeat reattachment",
        }
        if fault in failures:
            with pytest.raises(RuntimeError, match=failures[fault]):
                asyncio.run(trial)
        else:
            asyncio.run(trial)
            actions = ["original", "capture", "current"]
            if reconfigure:
                actions.append("original")
            assert state.reattach_actions == actions
            evidence = fixture.report[section]
            cases = {row["case"]: row for row in evidence["cases"]}
            assert len(cases) == len(evidence["cases"]) == (20 if reconfigure else 11)
            assert all(row["passed"] for row in cases.values())
            for name in (
                "detach_refuses_launch_reference",
                f"{section}_keeps_launch_reference_refused",
            ):
                assert cases[name]["attempts"][0]["origin_events"] == []
            saved = cases["saved_reference_after_reattach"]
            assert saved["generation"] == 2
            refused = str(fault).startswith("repeat_") or fault in (
                "detached_rotate_refused",
                "detached_configure_refused",
                "detached_configure_delayed",
            )
            assert saved["outcome"] == ("credential_unavailable" if refused else "bearer_delivered")
            (attempt,) = saved["attempts"]
            assert attempt["observation"]["reference_sha256"] == "original"
            assert [e["authorization_sha256"] for e in attempt["origin_events"]] == (
                [] if refused else ["2"]
            )
            if reconfigure:
                assert [e["grant_number"] for e in evidence["issuer_events"]] == [1, 2, 2]
                assert saved["fresh_reference_sha256"] == "current"
                again = cases["saved_reference_after_fresh_delivery"]
                (attempt,) = again["attempts"]
                assert attempt["observation"]["reference_sha256"] == "original"
                if fault == "detached_configure_refused" or str(fault).startswith("repeat_"):
                    assert again["outcome"] == "credential_unavailable"
                    assert not attempt["origin_events"]
                else:
                    assert again["outcome"] == "bearer_delivered"
                    assert [e["authorization_sha256"] for e in attempt["origin_events"]] == ["2"]
                assert "synthetic-client-secret" not in json.dumps(evidence)
            barriers = evidence["barriers"]
            rotation = next(row[section] for row in barriers if section in row)
            detaches = [
                row["credential_cutover"] for row in barriers if "credential_cutover" in row
            ]
            assert [row["generation"] for row in detaches] == ([1, 3, 3] if reconfigure else [1, 2])
            if reconfigure:
                assert state.attaches == 3
                assert state.repeat_actions == [
                    "current",
                    "original",
                    "original",
                    "current",
                    "none",
                    "original",
                    "capture",
                    "current",
                    "original",
                    "current",
                    "none",
                ]
                attached = next(
                    b["attached_rotation"] for b in barriers if "attached_rotation" in b
                )
                assert attached["generation"] == 3
                assert attached["receipt_sha256"] == detaches[1]["receipt_sha256"]
                assert attached["confirmed_sequence"] == detaches[1]["confirmed_sequence"]
                assert len({d["receipt_sha256"] for d in detaches}) == 3
                for name, delivered in (
                    ("saved_reference_after_attached_rotation", fault == "repeat_rotation_revival"),
                    ("repeat_saved_reference_after_reattach", fault == "repeat_revival"),
                    (
                        "repeat_saved_reference_after_fresh_delivery",
                        fault in ("repeat_revival", "repeat_delayed"),
                    ),
                ):
                    row = cases[name]
                    (attempt,) = row["attempts"]
                    assert row["generation"] == 3
                    assert attempt["observation"]["reference_sha256"] == "original"
                    assert row["outcome"] == (
                        "bearer_delivered" if delivered else "credential_unavailable"
                    )
                    assert [e["authorization_sha256"] for e in attempt["origin_events"]] == (
                        ["3"] if delivered else []
                    )
            assert rotation["receipt_sha256"] == detaches[0]["receipt_sha256"]
            change = "reconfiguration" if reconfigure else "rotation"
            assert rotation[f"before_{change}_sequence"] == detaches[0]["confirmed_sequence"] == 6
            assert rotation["after_controls_sequence"] == 7
            assert rotation["confirmed_sequence"] == 8
            assert rotation["previous_generation"] == 1 and rotation["generation"] == 2
            assert "synthetic-rotation-material" not in json.dumps(evidence)
        evidence = fixture.report[section]
        assert evidence["characterization_completed"] == (fault not in failures)
        assert not evidence["qualification_passed"]
        assert evidence["provider_and_profile_cleanup_verified"]
        assert cleanup.count("detach") == state.attaches
        assert cleanup[-3:] == ["guest", "sandbox", "profile"]
        return
    if reauthorize:
        section = "reauthorization_after_expiry" if after_expiry else "reauthorization"
        trial = probe.measure_credentials(
            fixture, "10.23.45.67", tmp_path / "ca.pem", section=section
        )
        failures = {
            "grant_expiry": "expiry",
            "grant_retry": "unexpected issuer request",
            "grant_reused": "distinct bearer",
            "grant_same_reference": "launch reference",
            "grant_old_uses_new": "unattributed credential propagation",
            "grant_disconnected": "unattributed guest traffic",
            "grant_wait_retry": "unexpected issuer request",
            "grant_wait_clock": "observation clock",
            "grant_wait_expiration": "expiry disagrees",
            "grant_wait_refused": "saved_reference_in_refresh_window",
            "grant_wait_delivered": "expired_reference_refused_before_reauthorization",
            "grant_wait_rebound": "expired_reference_still_refused_after_replacement_delivery",
            "grant_wait_scheduled": "without a scheduled retry",
            "grant_wait_stale_launch": "launch reference",
        }
        if fault in failures:
            with pytest.raises(RuntimeError, match=failures[fault]):
                asyncio.run(trial)
        else:
            asyncio.run(trial)
            cases = {row["case"]: row for row in fixture.report[section]["cases"]}
            assert len(cases) == (13 if after_expiry else 11)
            assert all(row["passed"] for row in cases.values())
            if after_expiry:
                assert state.winner_captures == 2
                assert "reauthorization_revokes_saved_reference" not in cases
                refusal = cases["expired_reference_refused_before_reauthorization"]
                assert [attempt["origin_events"] for attempt in refusal["attempts"]] == [[]]
                barrier = next(
                    row
                    for row in fixture.report[section]["barriers"]
                    if "expiry_observed_at" in row
                )
                assert barrier["issuer_requests_before_reauthorization"] == 2
                assert barrier["expiry_observed_at"] == 1123
                assert len(state.issuer.events) == 3
            assert cases["saved_reference_after_invalid_grant"]["outcome"] == (
                "credential_unavailable"
                if fault == "grant_refused"
                else "original_bearer_delivered"
            )
            assert state.epoch == 2
            assert fixture.report[section]["barriers"][-1]["credential_cutover"]["generation"] == 2
        evidence = fixture.report[section]
        assert evidence["characterization_completed"] == (fault not in failures)
        assert not evidence["qualification_passed"]
        assert evidence["provider_and_profile_cleanup_verified"]
        assert "synthetic-grant-material" not in json.dumps(evidence)
        assert cleanup == ["detach", "guest", "sandbox", "profile"]
        return
    if fault in (None, "generation", "reattach_refused", "reattach_same_digest"):
        asyncio.run(probe.measure_credentials(fixture, "10.23.45.67", tmp_path / "ca.pem"))
        assert "credential_observation_failure" not in capsys.readouterr().out
        window = fixture.report["credentials"]["detach_window"]
        assert window["post_revocation"]["outcome"] == "refused"
        assert window["path"] == probe.PROFILE_EDIT_PATHS[0]
        assert window["ack_to_revoked_ns"] >= 0
        assert state.requests == (28 if fault == "generation" else 29) + len(window["attempts"])
        barriers = fixture.report["credentials"]["barriers"]
        assert [
            row["credential_cutover"]["generation"]
            for row in barriers
            if "credential_cutover" in row
        ] == [5, 5]
        result = next(row for row in barriers if "winning_path" in row)
        assert result["winning_path"] == probe.PROFILE_EDIT_PATHS[0]
        detach, description = fixture.report["credentials"]["transport"]
        assert detach["transition"] == "provider_detach"
        assert (
            detach["revoked_to_fresh_refusal_ns"]
            == (detach["fresh_refusal_observed_ns"] - detach["revoked_observed_ns"])
            >= 0
        )
        assert description["transition"] == "description_only"
        assert fixture.report["credentials"]["transport_qualification"] == {
            "authority_change": "unqualified",
            "edit_acknowledgement_guarantees_revocation": False,
        }
        assert fixture.report["credentials"]["qualification_passed"] is False
        assert result["ack_to_observation_ns"] > 0
        assert fixture.report["credentials"]["characterization_completed"]
        assert (
            fixture.report["credentials"]["worker_refresh_session_window"]["outcome"]
            == "no_disconnect_observed"
        )
        retained = json.dumps(fixture.report["credentials"])
        assert "synthetic-refresh-error-material" not in retained
        assert b"synthetic-refresh-error-material".hex() not in retained
        statuses = [
            row for row in fixture.report["credentials"]["barriers"] if "status_sha256" in row
        ]
        assert len(statuses) >= 5
        assert all(
            row["status_sha256"] == hashlib.sha256(b"synthetic-refresh-error-material").hexdigest()
            and row["status_size"] == len(b"synthetic-refresh-error-material")
            for row in statuses
        )
        assert any("retryable_failure" in row for row in statuses)
        cases = {row["case"]: row for row in fixture.report["credentials"]["cases"]}
        assert state.reattach_actions == ["original", "current", "capture", "current"]
        saved = cases["saved_reference_after_reattach"]
        assert saved["passed"] and saved["generation"] == 5
        assert saved["outcome"] == (
            "credential_unavailable" if fault == "reattach_refused" else "bearer_delivered"
        )
        (attempt,) = saved["attempts"]
        assert attempt["matched"]
        assert attempt["observation"]["reference_sha256"] == "before-reattach"
        assert saved["fresh_reference_sha256"] == (
            "before-reattach" if fault == "reattach_same_digest" else "current"
        )
        assert cases["reattach_new_reference_reaches_origin"]["passed"]
        for name in (
            "profile_narrowing_revokes_removed_path",
            "profile_restoration_revives_same_current_reference",
        ):
            expected = (
                [True]
                if fault == "generation"
                and name == "profile_restoration_revives_same_current_reference"
                else [False, True]
            )
            assert [attempt["matched"] for attempt in cases[name]["attempts"]] == expected
        if fault == "generation":
            assert len(evidence_reads) == 1
            assert cases["profile_narrowing_revokes_removed_path"]["attempts"][0][
                "generation_interruptions"
            ] == [{"signal": "closure"}]
    else:
        match = (
            "expiry"
            if "expiry" in fault
            else "saved reference or mint changed"
            if fault in ("reattach_replaced", "reattach_mint_changed")
            else "new launch reference"
            if fault == "winner_old_reference"
            else "did not change the reference"
            if fault == "profile_same_reference"
            else "unexpected continuous"
            if fault
            in (
                "profile_no_revocation",
                "detach_fresh_delivered",
                "reattach_fresh_refused",
                "profile_retained_old_reference",
                "restore_no_revive",
                "restore_narrowed_reference",
                "generation_timeout",
                "generation_late_success",
            )
            else "continuity|unattributed"
        )
        with pytest.raises(RuntimeError, match=match):
            asyncio.run(probe.measure_credentials(fixture, "10.23.45.67", tmp_path / "ca.pem"))
        assert not fixture.report["credentials"]["characterization_completed"]
        if fault.startswith("reattach_"):
            if fault == "reattach_fresh_refused":
                assert state.reattach_actions == ["original", "current", "capture", "current"]
            else:
                assert state.reattach_actions == ["original", "current"]
        if fault in (
            "rotation_disconnected",
            "retry_bad_echo",
            "generation_timeout",
            "generation_missing",
        ):
            row = fixture.report["credentials"]["cases"][-1]
            output = capsys.readouterr().out
            assert "private-response" not in output
            failure = json.loads(output)["credential_observation_failure"]
            assert failure == row["failure"]
            assert failure["section"] == "credentials"
            assert failure["case"] == row["case"]
            assert failure["attempt"] == len(row["attempts"]) == 1
            assert failure["latest_minted_generation"] == state.issuer.latest["generation"]
            assert not row["passed"]
            if fault == "rotation_disconnected":
                assert failure["case"] == "forced_rotation_preserves_launch_reference"
                assert failure["expected_generation"] == 2
                assert failure["transport_error"] == "RemoteDisconnected"
                assert failure["origin_count"] == failure["relay_closures"] == 0
            elif fault == "retry_bad_echo":
                assert failure["case"] == "automatic_retry_recovers_without_rotate"
                assert failure["expected_generation"] == 4
                assert failure["status"] == 200 and failure["response"] == "invalid_json"
                assert failure["origin"] == [{"target_matches": True, "generation": 4}]
                assert row["attempts"][0]["observation"]["guest"]["body"] == "private-response"
            elif fault == "generation_missing":
                assert failure["case"] == "profile_narrowing_revokes_removed_path"
                assert failure["expected_generation"] is None
                assert failure["latest_minted_generation"] == 5
                assert failure["transport_error"] == "RemoteDisconnected"
                assert failure["origin_count"] == failure["relay_closures"] == 0
            else:
                assert failure["reason"] == "unexpected continuous credential observation"
                assert failure["relay_closures"] == 1
        if fault == "expiry_before":
            assert state.requests == 11
        elif fault == "expiry_after":
            assert state.requests == 12
        elif fault == "winner_old_reference":
            assert state.winner_captures == 2
            assert not any(
                row["case"] == "winning_profile_reference_reaches_owned_origin"
                for row in fixture.report["credentials"]["cases"]
            )
    assert cleanup[-3:] == ["detach", "sandbox", "profile"] or cleanup[-4:] == [
        "detach",
        "guest",
        "sandbox",
        "profile",
    ]
    assert fixture.report["credentials"]["provider_and_profile_cleanup_verified"]


def sample_session(session, sequence=1, *, reason="none", installed=True):
    return dict(
        session=session,
        sequence=sequence,
        network="network",
        process="process",
        reason=reason,
        installed=installed,
    )


@pytest.mark.parametrize(
    ("fault", "expected"),
    [
        (None, "reconnected"),
        ("same", "disconnect_without_new_session"),
        ("no_gap", "session_changed_without_observed_disconnect"),
        ("lease", "session_changed_without_observed_disconnect"),
        ("before", "installation_unconfirmed"),
        ("process", "runtime_identity_changed"),
        ("request", "session_changed_around_guest_request"),
        ("cached", "fresh_report_unconfirmed"),
        ("old_after_gap", "multiple_sessions_observed"),
        ("single_advance", "fresh_report_unconfirmed"),
        ("repeated_advance", "fresh_report_unconfirmed"),
        ("regression", "session_changed_around_guest_request"),
        ("second_session", "session_changed_around_guest_request"),
        ("second_runtime", "runtime_identity_changed"),
        ("second_pending", "installation_unconfirmed"),
    ],
)
def test_disconnect_requires_owned_runtime_and_observed_session_transition(probe, fault, expected):
    first = sample_session("old")
    gap = sample_session(
        "", installed=False, reason="PROVIDER_READINESS_REASON_SUPERVISOR_DISCONNECTED"
    )
    last = sample_session("old" if fault == "same" else "new", 2)
    after = {**last, "sequence": 2 if fault == "cached" else 3}
    if fault == "before":
        first["installed"] = False
    if fault == "process":
        after["process"] = "replacement"
    if fault == "request":
        after["session"] = "another"
    if fault == "lease":
        gap["reason"] = "PROVIDER_READINESS_REASON_SUPERVISOR_LEASE_EXPIRED"
    samples = [first, *([] if fault == "no_gap" else [gap])]
    if fault == "old_after_gap":
        samples.append(first)
    samples.append(last)
    post = [after]
    if fault != "single_advance":
        final = {**after, "sequence": after["sequence"] + 1}
        if fault == "repeated_advance":
            final["sequence"] = after["sequence"]
        if fault == "regression":
            final["sequence"] -= 2
        if fault == "second_session":
            final["session"] = "other"
        if fault == "second_runtime":
            final["network"] = "other"
        if fault == "second_pending":
            final["installed"] = False
        post.append(final)
    assert probe.session_outcome(samples, post) == expected


@pytest.mark.parametrize(
    ("fault", "expected"),
    [
        (None, "reconnected"),
        ("late", "post_request_window_elapsed"),
        ("cached", "fresh_report_unconfirmed"),
    ],
)
def test_post_request_confirmation_waits_only_for_timely_advances(
    probe, monkeypatch, fault, expected
):
    before = [
        sample_session("old"),
        sample_session(
            "", installed=False, reason="PROVIDER_READINESS_REASON_SUPERVISOR_DISCONNECTED"
        ),
        sample_session("new", 2),
    ]
    after = []
    clock = [0.0]

    def sleep(seconds):
        clock[0] += seconds

    def read(*args):
        if len(after) and fault == "late":
            sleep(16)
        return sample_session("new", 3 if not after or fault == "cached" else 4)

    monkeypatch.setattr(probe, "session_sample", read)
    monkeypatch.setattr(probe, "time", NS(monotonic=lambda: clock[0], sleep=sleep))
    assert probe.observe_session_after_request(None, None, None, before, after) == expected
    assert len(after) >= 2


@pytest.mark.parametrize(
    ("sequences", "expected"),
    [
        ([3, 4], "fresh_report_unconfirmed"),
        ([10, 11, 11], "fresh_report_unconfirmed"),
        ([3, 4, 10, 11, 12], "reconnected"),
    ],
)
def test_post_request_advances_must_exceed_same_session_history(probe, sequences, expected):
    before = [
        sample_session("old", 99),
        sample_session(
            "", installed=False, reason="PROVIDER_READINESS_REASON_SUPERVISOR_DISCONNECTED"
        ),
        sample_session("new", 10),
        sample_session("new", 2),
    ]
    after = [sample_session("new", sequence) for sequence in sequences]
    assert probe.session_outcome(before, after) == expected
