"""Saved references and replacement authority must remain independently attributable."""

from __future__ import annotations

import asyncio
import contextlib
import copy
import hashlib
import http.client
import importlib
import io
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace as NS
from urllib.parse import urlsplit

import pytest


@pytest.fixture
def probe(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts/experiments"))
    return importlib.import_module("openshell_credential_recovery")


class Message(NS):
    def SerializeToString(self, **kwargs):
        return repr(vars(self)).encode()


def test_saved_reference_survives_launch_environment_change_without_disclosure(probe, tmp_path):
    saved = tmp_path / "reference"
    old = "openshell:resolve:synthetic-original"
    new = "openshell:resolve:synthetic-replacement"

    def run(value, **kwargs):
        return subprocess.run(
            [sys.executable, "-c", probe.reference_program("TEST_REFERENCE", str(saved), **kwargs)],
            env={**os.environ, "TEST_REFERENCE": value},
            capture_output=True,
            text=True,
            timeout=10,
        )

    captured = run(old, capture=True)
    assert captured.returncode == 0 and not captured.stderr
    assert json.loads(captured.stdout) == {
        "reference_sha256": hashlib.sha256(old.encode()).hexdigest()
    }
    observed = run(new)
    assert observed.returncode == 0 and observed.stdout == captured.stdout
    assert old not in observed.stdout and new not in observed.stdout
    overwritten = run(new, capture=True)
    assert overwritten.returncode != 0
    assert saved.read_text() == old
    saved.write_text("unwrapped-secret")
    invalid = run(new)
    assert invalid.returncode != 0
    assert "unwrapped-secret" not in invalid.stdout + invalid.stderr


@pytest.mark.parametrize(
    "fault", [None, "missing", "extra", "host", "token", "body", "expired", "transport"]
)
def test_only_exact_unexpired_issuer_token_and_origin_echo_can_pass(probe, fault):
    request = {
        "host": "owned.test:8443",
        "port": 8443,
        "method": "GET",
        "path": "/provider?case=owned",
        "authorization_sha256": "",
    }
    mint = {"mode": "ok", "authorization_sha256": "issued", "expires_at": time.time() + 300}
    hit = {**request, "authorization_sha256": "issued"}
    observed = {"status": 200, "body": json.dumps(hit)}
    events = [dict(hit)]
    if fault == "missing":
        events.clear()
    elif fault == "extra":
        events.append(dict(hit))
    elif fault == "host":
        events[0]["host"] = "foreign.test:8443"
    elif fault == "token":
        events[0]["authorization_sha256"] = "unknown"
    elif fault == "body":
        observed["body"] = "{}"
    elif fault == "expired":
        mint["expires_at"] = time.time() + 10
    elif fault == "transport":
        observed = {"error": "URLError", "errno": -5}
    if fault:
        with pytest.raises(RuntimeError):
            probe.classify(observed, events, request, [mint])
    else:
        assert probe.classify(observed, events, request, [mint]) == "issued"


@pytest.mark.parametrize("refusal", ["credential_unavailable", "credential_endpoint_mismatch"])
def test_explicit_refusal_requires_empty_origin(probe, refusal):
    response = {
        "status": 500 if refusal == "credential_unavailable" else 403,
        "body": json.dumps({"error": refusal}),
    }
    request = {"authorization_sha256": ""}
    assert probe.classify(response, [], request, []) == refusal
    with pytest.raises(RuntimeError):
        probe.classify(response, [{"unexpected": "traffic"}], request, [])
    with pytest.raises(RuntimeError):
        probe.classify({"status": 500, "body": "{}"}, [], request, [])


def test_raw_authority_payloads_are_fingerprinted_recursively(probe):
    secret = b"synthetic-material"
    raw = {"request_hex": secret.hex(), "items": [{"status_hex": secret.hex()}]}
    result = probe.fingerprint_rows(raw)
    assert result["request_sha256"] == hashlib.sha256(secret).hexdigest()
    assert result["items"][0]["status_size"] == len(secret)
    assert secret.decode() not in json.dumps(result)
    assert secret.hex() not in json.dumps(result)
    assert raw["request_hex"] == secret.hex()


@pytest.mark.parametrize(
    "failure",
    [
        None,
        "preexited",
        "retry_due",
        "shutdown",
        "intent",
        "continuity",
        "replacement",
        "original_descriptor",
        "descriptor",
        "status_read",
        "intent_before_restore",
        "boundary_before_restore",
        "policy",
        "receipt",
        "attest",
    ],
)
def test_restart_requires_physical_replacement_before_new_authority(probe, monkeypatch, failure):
    events, records = [], []
    original = {"runtime": "old"}
    replacement = {"runtime": "new"}
    spec = Message(policy="owned-policy")
    before = Message(observed=NS(process_instance_id="old-boundary"))
    receipt = NS(receipt_id="old-receipt")
    restored = NS(receipt_id="old-receipt" if failure == "receipt" else "new-receipt")
    state = {"restarted": False, "code": 1 if failure == "preexited" else None}
    fixture = NS(owners=[{"sandbox_id": "owned", "name": "owned-name"}], save=lambda: None)
    client = fixture.client = NS(
        scope="workspace",
        pb=NS(
            UpdateConfigRequest=Message,
            GetSandboxProviderStatusRequest=Message,
            ProviderReadinessState=NS(Name=lambda state: state),
        ),
    )
    client.rpc = lambda *args: NS(status=Message(state="PENDING", synthetic="private-payload"))
    authority = probe.CredentialRecovery(
        fixture,
        NS(provider="provider"),
        "192.0.2.1",
        lambda kind, row: records.append((kind, probe.fingerprint_rows(row))),
    )
    authority.wait_provider = lambda *args: before
    authority.wait_failed_installation = lambda receipt: before

    def current():
        value = Message(policy="foreign") if failure == "intent" and state["restarted"] else spec
        return NS(spec=value, metadata=NS(resource_version=2))

    authority.current = current

    def stop():
        events.append("stop")
        state["code"] = 9 if failure == "shutdown" else 0

    def start():
        events.append("start")
        state["restarted"] = True
        state["code"] = None

    gateway = NS(stop=stop, start=start, process=NS(poll=lambda: state["code"]))
    monkeypatch.setattr(probe, "wait_gateway", lambda client: events.append("ready"))
    monkeypatch.setattr(
        probe, "snapshot", lambda identity: replacement if state["restarted"] else original
    )

    def descriptor(identity, runtime):
        if runtime == replacement and failure == "descriptor":
            raise RuntimeError("descriptor mismatch")
        return {
            "session_id": "invalid"
            if failure == "original_descriptor"
            else runtime["runtime"] + "-boundary"
        }

    monkeypatch.setattr(probe, "boundary_descriptor", descriptor)

    def continuity(identity, old, new):
        events.append("physical-proof")
        assert (identity, old, new) == ("owned", original, replacement)
        if failure == "replacement":
            raise RuntimeError("old process survived")
        return failure == "continuity"

    monkeypatch.setattr(probe, "runtime_continuity", continuity)

    def observe(previous, runtime, serialized_spec, boundary):
        assert events[-1] == "physical-proof"
        assert (previous, runtime, serialized_spec) == (
            before,
            replacement,
            spec.SerializeToString().hex(),
        )
        assert boundary == {"session_id": "new-boundary"}
        events.append("status-read")
        if failure == "status_read":
            raise RuntimeError("status unavailable")
        return {"outcome": "not_confirmed_within_window"}, None

    authority.observe_before_restoration = observe
    authority.stable = lambda runtime, spec: None

    def submit(method, request):
        events.append("policy")
        assert request.policy == "owned-policy"
        if failure == "policy":
            raise RuntimeError("policy failed")
        return "response"

    authority.submit = submit
    authority.wait_policy = lambda response: events.append("policy-installed")
    authority.provider = lambda attached: (events.append("provider"), restored)[1]

    def attest(*args, **kwargs):
        events.append("attest")
        assert args[:4] == (restored, True, before, replacement)
        assert kwargs["boundary"] == {"session_id": "new-boundary"}
        if failure == "attest":
            raise RuntimeError("stale authority")
        return "accepted"

    authority.attest = attest

    def run():
        schedule = {"retry_at": time.time() - 1} if failure == "retry_due" else None
        previous, runtime, expected, boundary, accepted, row = authority.replace(
            gateway, receipt, failed_refresh=schedule
        )
        assert accepted is None and "policy" not in events
        if failure == "intent_before_restore":
            spec.policy = "changed"
        elif failure == "boundary_before_restore":
            monkeypatch.setattr(probe, "boundary_descriptor", lambda *args: {"session_id": "newer"})
        return authority.restore(receipt, previous, runtime, expected, boundary, row)

    if failure:
        with pytest.raises(RuntimeError):
            run()
        assert not any(row.get("completed") for _, row in records)
    else:
        result = run()
        assert result[-1] == "accepted"
        assert events == [
            "stop",
            "start",
            "ready",
            "physical-proof",
            "status-read",
            "policy",
            "policy-installed",
            "provider",
            "attest",
        ]
        assert records[-1][1]["completed"]
        assert (
            records[-1][1]["pre_restoration_readiness"]["outcome"] == "not_confirmed_within_window"
        )
    if failure == "retry_due":
        assert not events
    if failure in ("preexited", "shutdown"):
        assert "start" in events and "policy" not in events
    if failure in (
        "intent",
        "continuity",
        "replacement",
        "descriptor",
        "original_descriptor",
        "status_read",
        "intent_before_restore",
        "boundary_before_restore",
    ):
        assert "policy" not in events
    text = json.dumps(records)
    assert "private-payload" not in text and b"private-payload".hex() not in text


@pytest.mark.parametrize("failure", [False, True])
def test_mutation_evidence_has_no_serialized_fields_even_on_rpc_failure(probe, failure):
    records = []
    secret = "synthetic-sensitive-field"
    request, response = Message(material=secret), Message(material=secret)

    def rpc(*args):
        if failure:
            raise RuntimeError("RPC failed")
        return response

    fixture = NS(client=NS(rpc=rpc), owners=[{"name": "owned", "sandbox_id": "identity"}])
    authority = probe.CredentialRecovery(
        fixture, NS(), "192.0.2.1", lambda kind, row: records.append(copy.deepcopy(row))
    )
    if failure:
        with pytest.raises(RuntimeError):
            authority.submit("mutation", request)
    else:
        assert authority.submit("mutation", request) is response
    assert records[0]["state"] == "pending"
    assert len(records) == (1 if failure else 2)
    assert secret not in json.dumps(records)
    assert secret.encode().hex() not in json.dumps(records)


def test_only_restart_worker_uses_the_earlier_refresh_window(probe, monkeypatch):
    base = importlib.import_module("openshell_refresh_probe").CredentialProfile

    def declaration(*args):
        refresh = NS(
            material=NS(add=lambda **kwargs: None),
            refresh_before=NS(),
            max_lifetime=NS(),
        )
        return NS(credentials=[NS(refresh=refresh)])

    monkeypatch.setattr(base, "__init__", lambda self: None)
    monkeypatch.setattr(base, "build_profile", declaration)
    client = NS(pb=NS(PROVIDER_CREDENTIAL_REFRESH_STRATEGY_OAUTH2_CLIENT_CREDENTIALS=4))
    issuer = NS(refresh_token=False, url="https://issuer.test/token")
    for profile, window, lifetime in (
        (probe.HTTPSRefreshProfile(issuer), 75, 300),
        (probe.RestartWorkerProfile(issuer), 180, 300),
        (probe.RestartRetryProfile(issuer), 300, 420),
    ):
        refresh = profile.build_profile(client).credentials[0].refresh
        assert refresh.refresh_before.seconds == window
        assert refresh.max_lifetime.seconds == profile.initial_ttl == lifetime


def test_recovery_profiles_share_one_origin_journal_and_renew_controller_auth(probe, monkeypatch):
    trials = []
    fixture = NS(client=NS())
    identities = iter(range(6))

    async def trial(current, *args, origin, section):
        assert current is fixture
        assert current.client.token == len(trials)
        trials.append((origin, section))

    monkeypatch.setattr(probe, "measure_recovery_trial", trial)
    asyncio.run(
        probe.measure_credential_recovery(
            fixture, "192.0.2.1", "ca.pem", object(), admin_token=lambda: next(identities)
        )
    )
    assert fixture.client.token == 5
    assert [section for _, section in trials] == [
        "credential_recovery",
        "restart_worker_refresh",
        "restart_worker_retry",
        "restart_pending_retry",
        "restart_reauthorization",
        "restart_reauthorization_before_expiry",
    ]
    assert all(origin is trials[0][0] for origin, _ in trials)


INTERRUPTED_CASES = {"saved_reference_before_restart", "replacement_reference_reaches_origin"}


def run_trial(probe, monkeypatch, tmp_path, fault, *, section, expected_error):
    before_expiry = section == "restart_reauthorization_before_expiry"
    reauthorize = before_expiry or section == "restart_reauthorization"
    worker_refresh = section != "credential_recovery" and not reauthorize
    pending = section == "restart_pending_retry"
    retry = pending or section == "restart_worker_retry"
    failures = []
    state = {"epoch": 0, "attached": True, "replaced": False, "restored": False, "sequence": 0}
    events, hits, mints, snapshots = [], [], [], []
    owner = {"name": "owned", "sandbox_id": "identity", "containers": ["launch-supervisor"]}
    pb = NS(PROVIDER_CREDENTIAL_REFRESH_RECOVERY_ACTION_RETRY=1)
    fixture = NS(client=NS(image="image", pb=pb), owners=[owner], report={})
    detach_receipt = NS(receipt_id="detached")
    fixture.save = lambda: snapshots.append(copy.deepcopy(fixture.report))

    def issue_token():
        generation = len(mints) + 1
        mints.append(
            {
                "mode": "ok",
                "at": clock.time(),
                "grant_number": 1,
                "generation": generation,
                "authorization_sha256": f"token-{generation}",
                "expires_at": clock.time() + (420 if retry else 300),
            }
        )

    clock = NS(
        time=time.time,
        time_ns=time.time_ns,
        monotonic=time.monotonic,
        monotonic_ns=time.monotonic_ns,
    )
    monkeypatch.setattr(probe, "time", clock)

    class Issuer:
        mode = "ok"

        def __init__(self, *, refresh_token=False):
            assert refresh_token == reauthorize

        def __enter__(self):
            return self

        def __exit__(self, *args):
            events.append("issuer-closed")

        def configure(self, *, mode="ok", ttl):
            assert retry and ttl == 420 and len(mints) == 2
            assert state["replaced"] == (mode == "ok" or not pending)
            if mode == "ok":
                assert self.mode == "temporarily_unavailable" and len(failures) == 1
                events.append("issuer-restored")
            self.mode = mode

        def snapshot(self):
            if worker_refresh and state["replaced"] and len(mints) == 2:
                if fault == "no_refresh":
                    clock.monotonic = lambda: time.monotonic() + 181
                else:
                    if retry:
                        assert "issuer-restored" in events
                        if fault != "early_retry":
                            clock.time = lambda: time.time() + 61
                            clock.time_ns = lambda: time.time_ns() + 61_000_000_000
                    events.append("worker-mint")
                    issue_token()
                    if fault == "reused_bearer":
                        mints[-1]["authorization_sha256"] = "token-2"
                    if fault == "wrong_grant":
                        mints[-1]["grant_number"] = 2
            return dict(mints[-1])

        def journal(self):
            if self.mode == "temporarily_unavailable" and not failures:
                if fault == "missing_failure":
                    clock.monotonic = lambda: time.monotonic() + 181
                    return list(mints)
                events.append("worker-failure")
                failures.append(
                    {
                        "mode": self.mode,
                        "valid_material": True,
                        "grant_number": 2 if fault == "failed_grant" else 1,
                        "at": clock.time(),
                    }
                )
            return [*mints[:2], *failures, *mints[2:]]

    class FailureStatus(Message):
        def HasField(self, name):
            return not (name == "next_refresh_time" and fault == "no_schedule")

    class Profile:
        initial_ttl = 420 if retry else 300
        env_key = "TEST_RECOVERY_REFERENCE"

        def __init__(self, issuer):
            self.issuer = issuer

        def prepare_workspace(self, client):
            self.configure_refresh(client)
            self.rotate(client)

        def configure_refresh(self, client):
            assert not failures and not (worker_refresh and state["replaced"])
            state["epoch"] += 1
            monkeypatch.setenv(self.env_key, "openshell:resolve:epoch-" + str(state["epoch"]))

        def rotate(self, client):
            assert not failures and not (worker_refresh and state["replaced"])
            issue_token()

        def refresh_status(self, client):
            if retry and failures and len(mints) == 2:
                at = int(failures[0]["at"])
                retained = pending and state["replaced"]
                if retained:
                    events.append("retry-readback")
                return FailureStatus(
                    status="refreshed" if retained and fault == "cleared_error" else "error",
                    failure_code="oauth_token_endpoint_retryable",
                    recovery_action=0 if fault == "permanent_failure" else 1,
                    last_error_time=NS(
                        seconds=at - (60 if fault == "stale_failure" else 0), nanos=0
                    ),
                    next_refresh_time=NS(
                        seconds=at + (90 if retained and fault == "rescheduled" else 60), nanos=0
                    ),
                )
            expires = mints[-1]["expires_at"]
            if fault == "stale_status" and len(mints) == 3:
                expires -= 60
                clock.monotonic = lambda: time.monotonic() + 181
            return Message(status="refreshed", expiration_time=NS(seconds=int(expires), nanos=0))

        def endpoint(self, *args):
            pass

        def cleanup_workspace(self, client):
            events.append("provider-cleanup")
            if fault == "cleanup":
                raise RuntimeError("cleanup failed")

    class Rejected(Exception):
        def code(self):
            return "FAILED_PRECONDITION"

    class GrantIssuer(Issuer):
        def configure(self, *, mode="ok", ttl=300):
            assert mode == "invalid_grant" and not state["replaced"]
            self.mode = mode

        def replace_grant(self):
            assert self.mode == "invalid_grant" and state["replaced"]
            if before_expiry:
                assert clock.time() + 35 < mints[0]["expires_at"]
            else:
                assert clock.time() > mints[0]["expires_at"]
            events.append("replace-grant")
            self.mode = "ok"

        def journal(self):
            return [*mints[:1], *failures, *mints[1:]]

    class GrantStatus(Message):
        def HasField(self, name):
            return hasattr(self, name)

    class GrantProfile(Profile):
        def __init__(self, issuer):
            super().__init__(issuer)
            self.token_issuer = issuer

        def configure_refresh(self, client):
            if state["replaced"]:
                assert "replace-grant" in events
                if fault == "same_reference":
                    return
            state["epoch"] += 1
            monkeypatch.setenv(self.env_key, "openshell:resolve:epoch-" + str(state["epoch"]))

        def rotate(self, client):
            if self.issuer.mode == "invalid_grant":
                assert not state["replaced"]
                events.append("reject-grant")
                failures.append(
                    dict(mode="invalid_grant", valid_material=True, grant_number=1, at=clock.time())
                )
                raise Rejected
            if state["replaced"]:
                assert "replace-grant" in events
                events.append("replacement-mint")
            issue_token()
            mints[-1].update(
                valid_material=True,
                grant_number=1 if fault == "original_grant" else len(mints),
                expires_at=clock.time() + self.initial_ttl,
            )

        def refresh_status(self, client):
            if not failures or len(mints) == 2:
                return super().refresh_status(client)
            if self.issuer.mode == "ok":
                return GrantStatus(status="configured", failure_code="", recovery_action=0)
            status = GrantStatus(
                status="reauthorization_required",
                failure_code="oauth_invalid_grant",
                recovery_action=2,
                last_error_time=NS(seconds=1000, nanos=0),
                expiration_time=NS(seconds=int(mints[0]["expires_at"]), nanos=0),
            )
            if fault == "mismatched_expiry":
                status.expiration_time.seconds -= 5
            if fault == "earlier_gateway_expiry":
                status.expiration_time.seconds -= 1
            if state["replaced"]:
                events.append("rejection-readback")
                if fault == "lost_status":
                    status.status = "refreshed"
                if fault == "changed_error":
                    status.last_error_time.seconds += 1
                if fault == "scheduled":
                    status.next_refresh_time = NS(seconds=1120, nanos=0)
            return status

    class Response:
        status = 200

        def __init__(self, hit):
            self.hit = hit

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self, size):
            return json.dumps(self.hit).encode()

    def urlopen(request, **kwargs):
        report = fixture.report[section]
        case = report["cases"][-1]
        if case["case"] == "saved_after_restart" and "reauthorization_window" in report:
            case = {"case": "cutover", "attempts": report["reauthorization_window"]["attempts"]}
        if fault == "interruption" and case["case"] in INTERRUPTED_CASES and not case["attempts"]:
            raise http.client.RemoteDisconnected("supervisor disconnected")
        url = urlsplit(request.full_url)
        reference = request.get_header("Authorization", "").removeprefix("Bearer ")
        refusal = None
        if case["case"].endswith("_before_restoration"):
            assert state["replaced"] and not state["restored"]
            label = case["case"]
            outside = label == "saved_reference_outside_before_restoration"
            assert url.path == ("/outside" if outside else "/provider/ok")
            if label == "no_implicit_credential_before_restoration":
                assert not request.has_header("Authorization")
            else:
                slot = label.split("_")[0]
                epoch = {"saved": 2, "retired": 1, "launch": state["epoch"]}[slot]
                assert reference == f"openshell:resolve:epoch-{epoch}"
            if label != "launch_reference_before_restoration":
                assert not list(tmp_path.glob("*-pre_restoration"))
            events.append(label)
        if reference:
            if fault == "launch_refused" and case["case"] == "launch_reference_before_restoration":
                refusal = "credential_unavailable"
            elif not state["attached"] or reference != "openshell:resolve:epoch-" + str(
                state["epoch"]
            ):
                refusal = "credential_unavailable"
            elif url.path == "/outside":
                refusal = "credential_endpoint_mismatch"
        if reauthorize and state["replaced"]:
            events.append(case["case"])
            if reference and len(mints) == 1 and clock.time() >= mints[0]["expires_at"]:
                if fault != "expired_delivered":
                    refusal = "credential_unavailable"
            if fault == "early_refusal" and case["case"] == "saved_reference_in_refresh_window":
                refusal = "credential_unavailable"
            if fault == "revived" and case["case"] == "expired_after_reauthorization":
                refusal = None
            if case["case"] == "cutover":
                assert reference == "openshell:resolve:epoch-1" and url.path == "/provider/ok"
                baseline = not case["attempts"]
                since = clock.time() - mints[1]["at"] if len(mints) == 2 else -1
                refusal = None
                if baseline and fault == "no_baseline":
                    refusal = "credential_unavailable"
                if since >= 3 and fault != "no_cutover":
                    refusal = "credential_unavailable"
                    if fault == "window_revival" and since >= 9:
                        refusal = None
                    if fault == "window_leak":
                        hits.append({"path": url.path})
                    if fault == "other_refusal":
                        refusal = "credential_endpoint_mismatch"
                if (since == 2 and fault in ("window_interrupted", "unknown_disconnect")) or (
                    since == 6 and fault == "ready_interrupted"
                ):
                    raise http.client.RemoteDisconnected("disconnected")
                if since == 1 and fault == "window_expired":
                    clock.time = lambda: mints[0]["expires_at"]
            if case["case"] == "saved_after_restart":
                if fault == "saved_unavailable":
                    refusal = "credential_unavailable"
                if fault == "retry_before_replacement":
                    failures.append(dict(failures[0]))
            if case["case"] in ("saved_refused_before_delivery", "saved_refused_after_delivery"):
                assert reference == "openshell:resolve:epoch-1"
                if fault == case["case"]:
                    refusal = None
                if fault == "origin_leak":
                    hits.append({"path": url.path})
                if fault == "wrong_refusal":
                    refusal = "credential_endpoint_mismatch"
                if case["case"] == "saved_refused_after_delivery":
                    if fault == "expired_during_refusal":
                        clock.time = lambda: mints[0]["expires_at"] + 1
                    if fault == "earlier_gateway_expiry":
                        clock.time = lambda: mints[0]["expires_at"] - 35.5
        if case["case"].endswith("_during_worker_failure"):
            assert failures and "issuer-restored" not in events
            events.append(case["case"])
            if reference.endswith("epoch-2") and fault == "saved_lost":
                refusal = "credential_unavailable"
            if reference.endswith("epoch-1") and fault == "retired_revived":
                refusal = None
            if fault == "second_failure" and case["case"] == "retired_during_worker_failure":
                failures.append(dict(failures[0]))
        if case["case"].endswith("_worker_refresh"):
            assert state["replaced"] and not state["restored"]
            events.append(case["case"])
            if fault == "early_mint" and case["case"] == "retired_before_worker_refresh":
                issue_token()
            if fault == "worker_revived" and case["case"] == "retired_after_worker_refresh":
                refusal = None
            if fault == "extra_mint" and case["case"] == "retired_after_worker_refresh":
                issue_token()
        if fault == "retired_delivered" and case["case"] == "retired_reference_before_restoration":
            refusal = None
        if case["case"] == "saved_reference_outside_before_restoration":
            if fault == "outside_delivered":
                refusal = None
            elif fault == "outside_unavailable":
                refusal = "credential_unavailable"
        if refusal:
            raise urllib.error.HTTPError(
                request.full_url,
                500 if refusal == "credential_unavailable" else 403,
                "refused",
                {},
                io.BytesIO(json.dumps({"error": refusal}).encode()),
            )
        hit = {
            "method": "GET",
            "host": url.netloc,
            "port": url.port,
            "path": url.path + "?" + url.query,
            "authorization_sha256": mints[-1]["authorization_sha256"] if reference else None,
        }
        if case["case"] == "cutover":
            if fault != "fresh_on_saved":
                hit["authorization_sha256"] = mints[0]["authorization_sha256"]
            if fault == "disconnect_after_hit" and len(mints) == 2:
                hits.append(hit)
                raise http.client.RemoteDisconnected("disconnected")
        if fault == "implicit_bearer" and case["case"] == "anonymous_after_reauthorization":
            hit["authorization_sha256"] = mints[-1]["authorization_sha256"]
        if case["case"] == "replacement_grant_reaches_origin":
            if fault == "wrong_bearer":
                hit["authorization_sha256"] = "unknown"
            if fault == "original_bearer":
                hit["authorization_sha256"] = mints[0]["authorization_sha256"]
            if fault == "extra_exchange":
                failures.append(dict(failures[0]))
        if fault == "worker_stale" and case["case"] == "saved_after_worker_refresh":
            hit["authorization_sha256"] = "token-2"
        if fault == "saved_stale_bearer" and case["case"] == "saved_reference_before_restoration":
            hit["authorization_sha256"] = mints[0]["authorization_sha256"]
        if (
            fault == "implicit_credential"
            and case["case"] == "no_implicit_credential_before_restoration"
        ):
            hit["authorization_sha256"] = mints[-1]["authorization_sha256"]
        if fault == "issuer_changed" and case["case"] == "launch_reference_before_restoration":
            Profile(None).rotate(fixture.client)
        hits.append(hit)
        if fault == "origin" and state["replaced"]:
            hits.append(dict(hit))
        return Response(hit)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)

    class TransportGuest:
        def __init__(self, sandbox, key, *, persistent_files, record):
            assert before_expiry and state["replaced"] and persistent_files
            self.watcher = "start-early" in events
            self.early = "start-transport" in events and not self.watcher
            self.label = "watch" if self.watcher else "early" if self.early else "transport"

        async def start(self, *, saved_path):
            events.append("start-" + self.label)
            saved = (tmp_path / Path(saved_path).name).read_bytes()
            digest = hashlib.sha256(saved).hexdigest()
            wrong = fault == f"wrong_{self.label}_file"
            return {"reference_sha256": "wrong" if wrong else digest}

        async def command(self, *, operation, source, url=None):
            assert source == "original"
            if self.watcher:
                assert operation in ("watch", "collect")
                if operation == "collect":
                    assert url is None and self.operation == "watch" and "reuse" in events
                    self.operation = operation
                    events.append("collect")
                    return
                self.watch_started = clock.monotonic_ns()
            assert url is not None
            target = urlsplit(url)
            assert target.path == "/provider/ok"
            events.append("early-" + operation if self.early else operation)
            self.operation = operation
            self.hit = {
                "method": "GET",
                "host": target.netloc,
                "port": target.port,
                "path": target.path + "?" + target.query,
                "origin_connection": ("b" if operation == "hold" else "a") * 32,
                "authorization_sha256": mints[0]["authorization_sha256"],
            }
            if self.watcher:
                self.hit["origin_connection"] = "c" * 32
                if fault == "watch_new_bearer":
                    self.hit["authorization_sha256"] = "other"
            if operation == "reuse":
                if self.early:
                    row = fixture.report[section]["idle_at_ready"]
                    assert row["ready_status_sha256"] == "installed-report"
                    assert "rotation-target" in events and "release" not in events
                    if fault == "early_new_bearer":
                        self.hit["authorization_sha256"] = mints[1]["authorization_sha256"]
                    elif fault == "early_duplicate":
                        hits.append(self.hit)
                    elif fault not in ("early_delivery", "early_delivery_disconnect"):
                        return
                else:
                    assert "release" in events
                    if fault == "idle_new_bearer":
                        self.hit["authorization_sha256"] = mints[1]["authorization_sha256"]
                    elif fault not in ("idle_delivery", "idle_delivery_disconnect"):
                        return
            hits.append(self.hit)

        async def request_result(self, source):
            if self.operation == "collect":
                ready = fixture.report[section]["reauthorization_window"]["ready"]["confirmed_ns"]
                offset = {"watch_late": 1, "watch_during": -15, "watch_before": -21}
                ended = ready + offset.get(fault, -1)
                outcome = "eof"
                if fault == "watch_error":
                    return {"guest": {"error": "SSLError"}}
                if fault == "watch_clock":
                    ended = self.watch_started - 1
                if fault == "watch_survived":
                    ended = clock.monotonic_ns()
                    outcome = "not_observed"
                if fault == "watch_short":
                    outcome = "not_observed"
                return {
                    "guest": {
                        "started_ns": self.watch_started,
                        "ended_ns": ended,
                        "outcome": outcome,
                    }
                }
            if self.operation == "hold":
                assert "release" in events
                if fault == "held_disconnect":
                    return {"guest": {"closed_during_request": "RemoteDisconnected"}}
            if self.operation == "reuse":
                prefix = "early_" if self.early else "idle_"
                if fault in (prefix + "disconnect", prefix + "delivery_disconnect"):
                    response = {"closed_during_request": "RemoteDisconnected"}
                elif fault in (prefix + "delivery", prefix + "new_bearer", "early_duplicate"):
                    response = {"status": 200, "body": json.dumps(self.hit)}
                else:
                    response = {"status": 500, "body": '{"error":"credential_unavailable"}'}
                attempted = transport.time.monotonic_ns()
                if self.early and fault == "early_clock":
                    attempted -= 1
                return {"guest": response, "guest_request_started_ns": attempted}
            response = {"status": 200, "body": json.dumps(self.hit)}
            if self.operation == "watch":
                response["kept_open"] = fault != "no_watch_socket"
            if self.operation == "prime":
                response["kept_open"] = fault != (
                    "no_early_socket" if self.early else "no_idle_socket"
                )
            return {"guest": response}

        async def close(self):
            events.append("stop-" + self.label)

    def release(ip, path, *, method):
        row = fixture.report[section]["reauthorization_transport"]
        assert path == "/__release_tls?case=" + row["case"] and method == "POST"
        events.append("release")
        return {"released": fault != "hold_expired"}

    transport = importlib.import_module("openshell_credential_transport")
    monkeypatch.setattr(transport, "origin_get", release)

    def transport_ns():
        # The controller reports its simulated confirmation independently of sampler ticks.
        early = fixture.report[section].get("idle_at_ready", {})
        return max(clock.monotonic_ns(), early.get("ready_confirmed_ns", 0))

    monkeypatch.setattr(transport, "time", NS(monotonic=time.monotonic, monotonic_ns=transport_ns))
    monkeypatch.setattr(probe, "ContinuousGuest", TransportGuest)

    class Sandbox:
        owner = fixture.owners[0]

        async def exec(self, command, **kwargs):
            code = command[-1].replace("/sandbox/", tmp_path.as_posix() + "/")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                exec(code, {})  # nosec B102 - repository-generated fixture program only
            return NS(exit_code=0, stderr="", stdout=output.getvalue())

        async def dispose(self):
            assert self.owner["containers"] == ["launch-supervisor"]
            events.append("physical-cleanup")

    sandbox = Sandbox()

    async def acquire(**kwargs):
        return sandbox

    fixture.acquire = acquire

    class Authority:
        def __init__(self, *args):
            pass

        def current(self):
            return NS(spec=Message(policy="owned"))

        def provider(self, attached):
            assert not (worker_refresh and attached and (failures or state["replaced"]))
            state["attached"] = attached
            events.append("attach" if attached else "detach")
            if not attached and fault == "detach":
                raise RuntimeError("detach failed")
            return NS(receipt_id="receipt") if attached else detach_receipt

        def replace(self, *args, failed_refresh: dict | None = None):
            target = "original-target"
            if pending:
                assert failed_refresh is not None
                assert failed_refresh["retryable_failure"] == failures[0]
                target = self.refresh_target(target, failed=True)
                if fault == "retry_during_restart":
                    failures.append(dict(failures[0]))
                if fault == "late_restart":
                    retry_at = failed_refresh["retry_at"]
                    clock.time = lambda: retry_at
            elif reauthorize:
                assert failed_refresh is not None
                assert "status_sha256" in failed_refresh and "retry_at" not in failed_refresh
                target = self.refresh_target(target, failed=True)
                if fault == "retry_restart":
                    failures.append(dict(failures[0]))
            else:
                assert failed_refresh is None
            events.append("replace")
            state["replaced"] = True
            if fault == "replacement":
                raise RuntimeError("replacement not proved")
            if fault == "saved_retired":
                state["epoch"] += 1
                monkeypatch.setenv(
                    Profile.env_key, "openshell:resolve:epoch-" + str(state["epoch"])
                )
            if fault == "reference_changed":
                next(tmp_path.glob("*-saved")).write_text("openshell:resolve:foreign")
            if fault == "expired":
                mints[-1]["expires_at"] = time.time() + 1
            runtime = {
                "containers": [
                    {"Id": role, "Labels": {"openshell.ai/isolation-role": role}}
                    for role in ("sandbox", "supervisor")
                ]
            }
            before = NS(receipt=NS(desired=target))
            current = NS(receipt=NS(desired="changed" if fault == "target_changed" else target))
            if fault == "no_launch_reference":
                monkeypatch.delenv(Profile.env_key)
            return (
                before,
                runtime,
                "spec",
                "boundary",
                None if fault == "no_readiness" else current,
                {},
            )

        def restore(self, *args):
            assert not worker_refresh
            events.append("restore")
            state["restored"] = True
            if fault == "no_launch_reference":
                monkeypatch.setenv(
                    Profile.env_key, "openshell:resolve:epoch-" + str(state["epoch"])
                )
            return NS(receipt_id="new", desired="restored-target"), "spec", state["sequence"]

        def attest(self, receipt, attached, before, runtime, spec, accepted, **kwargs):
            events.append("attest")
            if not attached:
                assert receipt is detach_receipt
            assert accepted == state["sequence"]
            state["sequence"] += 1
            if fault == "attestation":
                raise RuntimeError("stale authority")
            return state["sequence"]

        def refresh_target(self, previous, *, failed=False):
            if failed:
                assert (
                    (retry or reauthorize) and previous == "original-target" and len(failures) == 1
                )
                events.append("failure-target")
                return "failed-target"
            if worker_refresh or reauthorize:
                assert previous == ("failed-target" if retry or reauthorize else "original-target")
            events.append("rotation-target")
            return "pinned-target"

        def confirm_reauthorization(self, previous, replacement):
            assert before_expiry
            target = self.refresh_target(previous)
            before, runtime, spec, boundary, accepted = replacement
            read = self.attest_current(
                target, before, runtime, spec, accepted, boundary=boundary, expired=False
            )
            if fault == "ready_timeout":
                raise RuntimeError("current credential target installation unconfirmed")
            delay = {"ready_early": 0.5, "ready_late": 14.5}.get(fault, 4.5)
            confirmed = int((mints[-1]["at"] + delay) * 1e9)
            return (
                target,
                read.status,
                {
                    "poll_started_ns": int(mints[-1]["at"] * 1e9),
                    "status_request_started_ns": confirmed - 20,
                    "status_response_received_ns": confirmed - 10,
                    "validation_ns": 10,
                    "confirmed_ns": confirmed,
                    "status_sha256": "installed-report",
                    "confirmed_unix_ns": confirmed,
                },
            )

        def attest_current(self, target, before, runtime, spec, accepted, **kwargs):
            assert kwargs["expired"] == (reauthorize and clock.time() >= mints[-1]["expires_at"])
            if state["restored"] or "rotation-target" in events:
                assert target == "pinned-target"
            elif failures:
                assert target == "failed-target"
            else:
                assert target == before.receipt.desired
            if isinstance(accepted, NS):
                accepted = 0
            return NS(status=self.attest(None, True, before, runtime, spec, accepted, **kwargs))

    def control(host, path, **kwargs):
        hit = {
            "method": "GET",
            "path": path,
            "host": host + ":8443",
            "port": 8443,
            "authorization_sha256": None,
        }
        hits.append(hit)
        return hit

    def interruption(observer, host, started, ended):
        assert observer["sandbox_id"] == owner["sandbox_id"]
        if fault == "unknown_disconnect":
            return []
        expected = "supervisor" if state["replaced"] else "launch-supervisor"
        assert observer["containers"] == [expected]
        return [{"signal": "relay_closed_for_policy_generation_change"}]

    class Cutover:
        def __init__(self, authority, mint):
            self.authority = authority
            assert mint == mints[-1]

        def submit(self):
            return NS(receipt=self.authority.provider(False)), 100

        def install(self):
            return NS(), 200

        def confirm(self):
            cases = fixture.report["credential_recovery"]["cases"]
            assert [row["case"] for row in cases[-3:]] == [
                "detached_saved_reference",
                "detached_replacement_reference",
                "detached_base_route",
            ]
            assert all(row["passed"] for row in cases[-3:])
            events.append("cutover")

    monkeypatch.setattr(Authority, "record_provider", lambda *_: None, raising=False)
    monkeypatch.setattr(
        importlib.import_module("openshell_credential_lifecycle"), "CredentialCutover", Cutover
    )
    monkeypatch.setattr(probe, "generation_interruption", interruption)
    if reauthorize:
        pb.PROVIDER_CREDENTIAL_REFRESH_RECOVERY_ACTION_REAUTHORIZE = 2
        fixture.client.grpc = NS(
            RpcError=Rejected, StatusCode=NS(FAILED_PRECONDITION="FAILED_PRECONDITION")
        )
        now = 1000.0
        clock.time = clock.monotonic = lambda: now
        clock.monotonic_ns = clock.time_ns = lambda: int(now * 1e9)

        async def advance(seconds):
            nonlocal now
            now += 1 if before_expiry else seconds
            if fault == "window_gap" and len(mints) == 2 and now == mints[-1]["at"] + 1:
                now += 15
            if fault == "window_clock":
                clock.time = lambda: now - 5
            if fault == "retry_wait" and now > 1120:
                failures.append(dict(failures[0]))

        monkeypatch.setattr(
            importlib.import_module("openshell_credential_lifecycle"), "time", clock
        )
        monkeypatch.setattr(probe.asyncio, "sleep", advance)
    monkeypatch.setattr(probe, "TokenIssuer", GrantIssuer if reauthorize else Issuer)
    monkeypatch.setattr(probe, "HTTPSRefreshProfile", GrantProfile if reauthorize else Profile)
    monkeypatch.setattr(probe, "RestartWorkerProfile", Profile)
    monkeypatch.setattr(probe, "RestartRetryProfile", Profile)
    monkeypatch.setattr(probe, "CredentialRecovery", Authority)
    monkeypatch.setattr(
        probe.socket, "getaddrinfo", lambda *args: [(None, None, None, None, ("192.0.2.1", 8443))]
    )
    monkeypatch.setattr(probe.ssl, "create_default_context", lambda **kwargs: object())
    monkeypatch.setattr(probe, "control_https", control)
    monkeypatch.setattr(probe, "origin_get", lambda *args: list(hits))

    def rule():
        return NS(binaries=NS(add=lambda **kwargs: None))

    monkeypatch.setattr(
        probe, "fixture_spec", lambda image: NS(policy=NS(network_policies=defaultdict(rule)))
    )
    origin = probe.OriginJournal()
    if worker_refresh:
        hits.append({"path": "/previous-trial"})
        origin.advance(list(hits))
    trial = probe.measure_recovery_trial(
        fixture, "192.0.2.1", "ca.pem", object(), origin=origin, section=section
    )
    if expected_error is not None:
        with pytest.raises(RuntimeError, match=expected_error):
            asyncio.run(trial)
    else:
        asyncio.run(trial)
    report = fixture.report[section]
    assert report["qualification_passed"] is False
    if "start-transport" in events:
        assert events.index("stop-transport") < events.index("detach")
    if "start-watch" in events:
        assert events.index("stop-watch") < events.index("stop-early")
    if "start-early" in events:
        assert events.index("stop-early") < events.index("stop-transport")
    if "hold" in events:
        assert events.index("hold") < events.index("release") < events.index("stop-transport")
        assert events.count("release") == 1
    assert (
        "physical-cleanup" in events
        and "provider-cleanup" in events
        and events[-1] == "issuer-closed"
    )
    assert events.count("detach") == events.count("physical-cleanup") == 1
    assert events.index("physical-cleanup") > events.index("detach")
    assert report["provider_and_profile_cleanup_verified"] is (fault != "cleanup")
    if fault not in ("cleanup",):
        assert report["characterization_completed"] is (expected_error is None)
    assert "openshell:resolve:" not in json.dumps(snapshots)
    return report, events


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "saved_retired",
        "no_readiness",
        "target_changed",
        "no_launch_reference",
        "launch_refused",
        "saved_stale_bearer",
        "retired_delivered",
        "outside_delivered",
        "outside_unavailable",
        "implicit_credential",
        "issuer_changed",
        "interruption",
        "reference_changed",
        "expired",
        "origin",
        "replacement",
        "attestation",
        "detach",
        "cleanup",
    ],
)
def test_complete_matrix_preserves_reference_binding_and_cleanup(
    probe, monkeypatch, tmp_path, fault
):
    expected_failure = fault not in (
        None,
        "saved_retired",
        "interruption",
        "no_readiness",
        "target_changed",
        "no_launch_reference",
        "launch_refused",
    )
    report, events = run_trial(
        probe,
        monkeypatch,
        tmp_path,
        fault,
        section="credential_recovery",
        expected_error="." if expected_failure else None,
    )
    failed_case = {
        "saved_stale_bearer": "saved_reference_before_restoration",
        "retired_delivered": "retired_reference_before_restoration",
        "outside_delivered": "saved_reference_outside_before_restoration",
        "outside_unavailable": "saved_reference_outside_before_restoration",
        "implicit_credential": "no_implicit_credential_before_restoration",
        "issuer_changed": "launch_reference_before_restoration",
        "reference_changed": "saved_reference_before_restoration",
    }.get(fault)
    if failed_case:
        assert "restore" not in events
        assert report["cases"][-1]["case"] == failed_case
    if not expected_failure:
        assert events.count("cutover") == 1
        expected_outcome = {
            None: "delivered",
            "no_readiness": "readiness_unconfirmed",
            "target_changed": "target_changed",
            "no_launch_reference": "no_launch_reference",
            "launch_refused": "credential_unavailable",
        }.get(fault, "delivered")
        ready = fault not in ("no_readiness", "target_changed")
        sent = ready and fault != "no_launch_reference"
        saved_outcome = "credential_unavailable" if fault == "saved_retired" else "delivered"
        outside = (
            "credential_unavailable" if fault == "saved_retired" else "credential_endpoint_mismatch"
        )
        assert report["pre_restoration_guest"] == {
            "outcome": expected_outcome,
            "saved": saved_outcome if ready else "not_tested",
            "retired": "credential_unavailable" if ready else "not_tested",
            "outside": outside if ready else "not_tested",
            "without_reference": "anonymous" if ready else "not_tested",
        }
        requests = []
        if ready:
            requests = [
                "saved_reference_before_restoration",
                "retired_reference_before_restoration",
                "saved_reference_outside_before_restoration",
                "no_implicit_credential_before_restoration",
            ]
        if sent:
            requests.append("launch_reference_before_restoration")
        window = events[events.index("replace") + 1 : events.index("restore")]
        assert [event for event in window if event.endswith("_before_restoration")] == requests
        assert len(report["cases"]) == 12 + len(requests)
        assert all(row["passed"] for row in report["cases"])
        saved = next(
            row for row in report["cases"] if row["case"] == "saved_reference_after_restoration"
        )
        expected_saved = "credential_unavailable" if fault == "saved_retired" else "token-2"
        assert saved["attempts"][0]["result"] == expected_saved
        if fault == "interruption":
            for row in report["cases"]:
                if row["case"] in INTERRUPTED_CASES:
                    results = [attempt["result"] for attempt in row["attempts"]]
                    assert results == ["generation_interruption", "token-2"]
        assert len(report["references"]) == 3 + int(sent)


@pytest.mark.parametrize(
    ("fault", "error"),
    [
        (None, None),
        ("no_readiness", "original provider target unconfirmed"),
        ("target_changed", "original provider target unconfirmed"),
        ("early_mint", "issuer changed before"),
        ("no_refresh", "issuer and refresh status did not converge"),
        ("stale_status", "issuer and refresh status did not converge"),
        ("reused_bearer", "unexpected issuer history"),
        ("wrong_grant", "unexpected issuer history"),
        ("worker_stale", "saved_after_worker_refresh"),
        ("worker_revived", "retired_after_worker_refresh"),
        ("extra_mint", "issuer changed during worker delivery"),
    ],
)
def test_restart_worker_requires_independent_mint_and_both_saved_files(
    probe, monkeypatch, tmp_path, fault, error
):
    report, events = run_trial(
        probe, monkeypatch, tmp_path, fault, section="restart_worker_refresh", expected_error=error
    )
    assert "restore" not in events
    assert {"path": "/previous-trial"} not in report["origin_journal"]
    if error is None:
        window = events[events.index("replace") + 1 : events.index("detach")]
        assert [event for event in window if event != "attest"] == [
            "saved_before_worker_refresh",
            "retired_before_worker_refresh",
            "worker-mint",
            "rotation-target",
            "saved_after_worker_refresh",
            "retired_after_worker_refresh",
        ]
        assert report["restarts"][-1]["completed"]
        assert report["worker_refresh"]["generation"] == 3
        assert set(report["references"]) == {"saved", "retired"}
        assert [case["attempts"][0]["result"] for case in report["cases"][-4:]] == [
            "token-2",
            "credential_unavailable",
            "token-3",
            "credential_unavailable",
        ]


@pytest.mark.parametrize(
    ("fault", "error"),
    [
        (None, None),
        ("missing_failure", "worker failure and retry schedule did not converge"),
        ("failed_grant", "unexpected issuer history before worker retry"),
        ("permanent_failure", "worker did not schedule a retry"),
        ("no_schedule", "worker did not schedule a retry"),
        ("stale_failure", "schedule does not match the failure"),
        ("saved_lost", "saved_during_worker_failure"),
        ("retired_revived", "retired_during_worker_failure"),
        ("second_failure", "issuer changed during worker failure checks"),
        ("early_retry", "unexpected issuer history during restart worker refresh"),
        ("no_refresh", "issuer and refresh status did not converge"),
        ("wrong_grant", "unexpected issuer history during restart worker refresh"),
        ("worker_stale", "saved_after_worker_refresh"),
        ("worker_revived", "retired_after_worker_refresh"),
    ],
)
def test_restart_retry_requires_one_failure_and_fresh_delivery(
    probe, monkeypatch, tmp_path, fault, error
):
    report, events = run_trial(
        probe, monkeypatch, tmp_path, fault, section="restart_worker_retry", expected_error=error
    )
    if error is None:
        window = events[events.index("replace") + 1 : events.index("detach")]
        assert [event for event in window if event != "attest"] == [
            "saved_before_worker_refresh",
            "retired_before_worker_refresh",
            "worker-failure",
            "failure-target",
            "saved_during_worker_failure",
            "retired_during_worker_failure",
            "issuer-restored",
            "worker-mint",
            "rotation-target",
            "saved_after_worker_refresh",
            "retired_after_worker_refresh",
        ]
        assert [event["mode"] for event in report["issuer_events"]] == [
            "ok",
            "ok",
            "temporarily_unavailable",
            "ok",
        ]
        (schedule,) = [b for b in report["barriers"] if "retryable_failure" in b]
        assert schedule["retryable_failure"] == report["issuer_events"][2]
        assert schedule["retry_at"] <= report["worker_refresh"]["minted_at"]
        assert [case["attempts"][0]["result"] for case in report["cases"][-4:]] == [
            "token-2",
            "credential_unavailable",
            "token-3",
            "credential_unavailable",
        ]


@pytest.mark.parametrize(
    ("fault", "error"),
    [
        (None, None),
        ("missing_failure", "worker failure and retry schedule did not converge"),
        ("no_schedule", "worker did not schedule a retry"),
        ("no_readiness", "original provider target unconfirmed"),
        ("target_changed", "original provider target unconfirmed"),
        ("late_restart", "original pending retry unconfirmed"),
        ("rescheduled", "original pending retry unconfirmed"),
        ("cleared_error", "original pending retry unconfirmed"),
        ("retry_during_restart", "original pending retry unconfirmed"),
        ("early_retry", "unexpected issuer history"),
        ("no_refresh", "issuer and refresh status did not converge"),
        ("wrong_grant", "unexpected issuer history"),
        ("worker_stale", "saved_after_worker_refresh"),
        ("worker_revived", "retired_after_worker_refresh"),
    ],
)
def test_pending_retry_requires_the_same_schedule_and_a_later_mint(
    probe, monkeypatch, tmp_path, fault, error
):
    report, events = run_trial(
        probe, monkeypatch, tmp_path, fault, section="restart_pending_retry", expected_error=error
    )
    if error is None:
        window = events[events.index("worker-failure") : events.index("detach")]
        assert [event for event in window if event != "attest"] == [
            "worker-failure",
            "failure-target",
            "replace",
            "retry-readback",
            "issuer-restored",
            "saved_before_worker_refresh",
            "retired_before_worker_refresh",
            "worker-mint",
            "rotation-target",
            "saved_after_worker_refresh",
            "retired_after_worker_refresh",
        ]
        (schedule,) = [b for b in report["barriers"] if "retryable_failure" in b]
        (retained,) = [b["retained_retry"] for b in report["barriers"] if "retained_retry" in b]
        assert retained["status_sha256"] == schedule["status_sha256"]
        worker = report["worker_refresh"]
        assert worker["pending_confirmed_at"] < schedule["retry_at"] <= worker["minted_at"]
        assert [case["attempts"][0]["result"] for case in report["cases"][-4:]] == [
            "token-2",
            "credential_unavailable",
            "token-3",
            "credential_unavailable",
        ]


@pytest.mark.parametrize(
    ("fault", "error"),
    [
        (None, None),
        ("target_changed", "rejected grant target"),
        ("no_readiness", "rejected grant target"),
        ("retry_restart", "without a scheduled retry"),
        ("scheduled", "without a scheduled retry"),
        ("lost_status", "without a scheduled retry"),
        ("changed_error", "status changed across restart"),
        ("retry_wait", "unexpected issuer request"),
        ("early_refusal", "saved_reference_in_refresh_window"),
        ("expired_delivered", "too close to token expiry"),
        ("original_grant", "distinct bearer"),
        ("same_reference", "reused the saved reference"),
        ("wrong_bearer", "unattributed credential"),
        ("revived", "expired_after_reauthorization"),
        ("extra_exchange", "unexpected issuer request"),
    ],
)
def test_rejected_grant_survives_restart_until_explicit_reauthorization(
    probe, monkeypatch, tmp_path, fault, error
):
    report, events = run_trial(
        probe, monkeypatch, tmp_path, fault, section="restart_reauthorization", expected_error=error
    )
    if error is None:
        assert events.count("attach") == 1
        window = events[events.index("reject-grant") : events.index("detach")]
        assert [e for e in window if e != "attest"] == [
            "reject-grant",
            "failure-target",
            "replace",
            "rejection-readback",
            "saved_after_restart",
            "saved_reference_in_refresh_window",
            "expired_reference_refused_before_reauthorization",
            "anonymous_route_after_grant_expiry",
            "rejection-readback",
            "replace-grant",
            "replacement-mint",
            "rotation-target",
            "replacement_grant_reaches_origin",
            "replacement_grant_confined_to_profile",
            "expired_after_reauthorization",
        ]
        barriers = report["barriers"]
        (failed,) = [b for b in barriers if "issuer_rejection" in b]
        (retained,) = [b["retained_rejection"] for b in barriers if "retained_rejection" in b]
        (expiry,) = [b for b in barriers if "expiry_observed_at" in b]
        assert retained["status_sha256"] == failed["status_sha256"] == expiry["status_sha256"]
        assert expiry["expiry_observed_at"] == 1182
        assert [case["attempts"][0]["result"] for case in report["cases"]] == [
            "token-1",
            "token-1",
            "token-1",
            "credential_unavailable",
            "anonymous",
            "token-2",
            "credential_endpoint_mismatch",
            "credential_unavailable",
        ]


@pytest.mark.parametrize(
    ("fault", "error"),
    [
        (None, None),
        ("target_changed", "rejected grant target"),
        ("scheduled", "without a scheduled retry"),
        ("mismatched_expiry", "expiry disagrees"),
        ("saved_unavailable", "saved_after_restart"),
        ("retry_before_replacement", "unexpected issuer request before"),
        ("wrong_transport_file", "different saved reference"),
        ("no_idle_socket", "no idle TLS socket"),
        ("hold_expired", "no longer held"),
        ("idle_new_bearer", "TLS transport origin attribution mismatch"),
        ("early_clock", "outside confirmed READY interval"),
        ("wrong_early_file", "different saved reference"),
        ("wrong_watch_file", "different saved reference"),
        ("no_watch_socket", "no passive TLS socket"),
        ("watch_new_bearer", "TLS transport origin attribution mismatch"),
        ("watch_error", "unattributed passive TLS observation"),
        ("watch_clock", "passive TLS observation outside"),
        ("watch_short", "passive TLS observation outside"),
        ("no_early_socket", "no idle TLS socket"),
        ("early_duplicate", "expected one TLS transport origin event"),
        ("early_new_bearer", "TLS transport origin attribution mismatch"),
        ("original_grant", "distinct bearer"),
        ("no_baseline", "missing saved delivery"),
        ("fresh_on_saved", "unattributed credential window"),
        ("other_refusal", "unattributed credential window"),
        ("window_leak", "unattributed credential window"),
        ("unknown_disconnect", "unattributed credential window"),
        ("window_expired", "too close to token expiry"),
        ("window_clock", "unreliable reauthorization window"),
        ("window_gap", "missed the reauthorization window"),
        ("window_revival", "saved reference revived"),
        ("no_cutover", "saved refusal not confirmed"),
        ("ready_early", "delivered after confirmed READY"),
        ("ready_interrupted", "saved refusal unconfirmed after READY"),
        ("ready_timeout", "target installation unconfirmed"),
        ("same_reference", "reused the saved reference"),
        ("saved_refused_before_delivery", "saved_refused_before_delivery"),
        ("original_bearer", "replacement_grant_reaches_origin"),
        ("implicit_bearer", "anonymous_after_reauthorization"),
        ("saved_refused_after_delivery", "saved_refused_after_delivery"),
        ("wrong_refusal", "saved_refused_before_delivery"),
        ("origin_leak", "unattributed credential"),
        ("expired_during_refusal", "too close to token expiry"),
        ("earlier_gateway_expiry", "too close to token expiry"),
        ("extra_exchange", "unexpected issuer request after"),
    ],
)
def test_restart_reauthorization_refuses_saved_reference_while_unexpired(
    probe, monkeypatch, tmp_path, fault, error
):
    report, events = run_trial(
        probe,
        monkeypatch,
        tmp_path,
        fault,
        section="restart_reauthorization_before_expiry",
        expected_error=error,
    )
    if error is not None:
        if fault in ("ready_timeout", "ready_early", "hold_expired", "no_idle_socket"):
            assert "reuse" not in events
            assert not report["reauthorization_transport"]["complete"]
        if fault in ("ready_timeout", "no_early_socket", "wrong_early_file"):
            assert "early-reuse" not in events
        if fault == "ready_early":
            assert "early-reuse" in events
        if fault == "window_revival":
            measurement = report["reauthorization_window"]
            assert measurement["revival"] > measurement["first_refusal"]
            assert measurement["attempts"][measurement["revival"]]["outcome"] == "delivered"
        if fault == "ready_early":
            measurement = report["reauthorization_window"]
            assert [
                measurement["attempts"][i]["started_unix_ns"] - measurement["minted_at"] * 1e9
                for i in measurement["ready"]["deliveries_after_ready"]
            ] == [1_000_000_000, 2_000_000_000]
        return
    assert events.count("attach") == 1
    window = events[events.index("reject-grant") : events.index("detach")]
    assert (
        window.index("saved_after_restart")
        < window.index("cutover")
        < window.index("replace-grant")
    )
    assert [event for event in window if event not in ("attest", "cutover")] == [
        "reject-grant",
        "failure-target",
        "replace",
        "rejection-readback",
        "saved_after_restart",
        "start-transport",
        "start-early",
        "start-watch",
        "watch",
        "early-prime",
        "prime",
        "hold",
        "replace-grant",
        "replacement-mint",
        "rotation-target",
        "early-reuse",
        "release",
        "reuse",
        "collect",
        "stop-watch",
        "stop-early",
        "stop-transport",
        "saved_refused_before_delivery",
        "replacement_grant_reaches_origin",
        "replacement_grant_confined_to_profile",
        "anonymous_after_reauthorization",
        "saved_refused_after_delivery",
    ]
    assert [case["attempts"][0]["result"] for case in report["cases"]] == [
        "token-1",
        "token-1",
        "credential_unavailable",
        "token-2",
        "credential_endpoint_mismatch",
        "anonymous",
        "credential_unavailable",
    ]
    measurement = report["reauthorization_window"]
    attempts = measurement["attempts"]
    assert attempts[0]["ended_unix_ns"] <= measurement["configure_started_unix_ns"]
    assert measurement["configure_started_unix_ns"] <= measurement["configure_acknowledged_unix_ns"]
    minted = measurement["minted_at"] * 1e9
    assert (
        measurement["configure_acknowledged_unix_ns"]
        <= minted
        <= measurement["rotate_acknowledged_unix_ns"]
    )
    assert measurement["last_delivery_start_after_mint_ns"] == 2_000_000_000
    assert measurement["first_refusal_after_mint_ns"] == 3_000_000_000
    ready = measurement["ready"]
    assert ready["confirmed_after_mint_ns"] == 4_500_000_000
    assert ready["first_refusal_minus_ready_ns"] == -1_500_000_000
    assert ready["deliveries_after_ready"] == []
    assert ready["post_ready_requests"] == len(attempts) - ready["first_post_ready"] >= 2
    assert attempts[ready["first_post_ready"]]["started_ns"] == minted + 5_000_000_000
    assert all(row["outcome"] == "refused" for row in attempts[ready["first_post_ready"] :])
    assert measurement["revival"] is None
    assert attempts[measurement["last_delivery"]]["outcome"] == "delivered"
    assert attempts[measurement["first_refusal"]]["outcome"] == "refused"
    assert attempts[-1]["started_unix_ns"] >= minted + 15_000_000_000
    assert attempts[-1]["outcome"] == "refused"
    passive = report["idle_close"]
    assert passive["complete"] and passive["watch_guest"]["guest"]["outcome"] == "eof"
    assert passive["ready_confirmed_ns"] == ready["confirmed_ns"]
    assert passive["ready_status_sha256"] == ready["status_sha256"]
    assert passive["closure_minus_status_request_ns"] == 19
    assert passive["closure_minus_status_response_ns"] == 9
    assert passive["closure_minus_ready_ns"] == -1
    assert passive["closure_minus_first_refusal_ns"] == 1_499_999_999
    assert passive["case"] not in (
        report["idle_at_ready"]["case"],
        report["reauthorization_transport"]["case"],
    )
    early = report["idle_at_ready"]
    assert early["complete"] and early["followup"] == "credential_unavailable"
    assert early["followup_credential_reached_origin"] is False
    assert early["ready_status_sha256"] == ready["status_sha256"]
    assert early["guest_attempt_after_ready_ns"] == 0
    assert early["followup_started_ns"] == ready["confirmed_ns"]
    assert early["followup_observed_ns"] < attempts[-1]["started_ns"]
    row = report["reauthorization_transport"]
    assert row["complete"] and row["origin_released"]
    assert row["ready_status_sha256"] == ready["status_sha256"]
    assert row["receipt_observed_ns"] <= attempts[0]["started_ns"]
    assert early["case"] != row["case"]
    assert (
        ready["confirmed_ns"]
        == row["ready_confirmed_ns"]
        <= attempts[-1]["ended_ns"]
        <= row["release_started_ns"]
        <= row["followup_started_ns"]
    )
    assert row["in_flight"] == "response_received"
    assert row["followup"] == "credential_unavailable"
    assert row["followup_origin"] is None
    assert row["followup_credential_reached_origin"] is False
    (expiry,) = [row for row in report["barriers"] if "refusal_confirmed_at" in row]
    assert expiry["issuer_expires_at"] == expiry["gateway_expires_at"] == 1300
    assert 35 < expiry["remaining_seconds"] <= 285
    assert report["references"]["saved"] != report["references"]["replacement"]


@pytest.mark.parametrize(
    ("fault", "in_flight", "followup", "delivered"),
    [
        ("held_disconnect", "closed_after_origin_receipt", "credential_unavailable", False),
        ("idle_disconnect", "response_received", "closed_without_origin_receipt", False),
        ("idle_delivery", "response_received", "response_received", True),
        ("idle_delivery_disconnect", "response_received", "closed_after_origin_receipt", True),
    ],
)
def test_reauthorization_separates_idle_delivery_from_held_response(
    probe, monkeypatch, tmp_path, fault, in_flight, followup, delivered
):
    report, _ = run_trial(
        probe,
        monkeypatch,
        tmp_path,
        fault,
        section="restart_reauthorization_before_expiry",
        expected_error=None,
    )
    row = report["reauthorization_transport"]
    assert row["in_flight"] == in_flight
    assert row["followup"] == followup
    assert row["followup_credential_reached_origin"] is delivered
    assert row["same_origin_connection"] is (True if delivered else None)
    assert report["reauthorization_window"]["ready"]["deliveries_after_ready"] == []


@pytest.mark.parametrize(
    ("fault", "outcome", "delivered"),
    [
        ("early_disconnect", "closed_without_origin_receipt", False),
        ("early_delivery", "response_received", True),
        ("early_delivery_disconnect", "closed_after_origin_receipt", True),
    ],
)
def test_ready_socket_is_independent_of_fresh_and_delayed_traffic(
    probe, monkeypatch, tmp_path, fault, outcome, delivered
):
    report, events = run_trial(
        probe,
        monkeypatch,
        tmp_path,
        fault,
        section="restart_reauthorization_before_expiry",
        expected_error=None,
    )
    row = report["idle_at_ready"]
    assert row["followup"] == outcome
    assert row["followup_credential_reached_origin"] is delivered
    assert events.count("early-reuse") == 1
    assert events.index("early-reuse") < events.index("release") < events.index("reuse")
    assert report["reauthorization_transport"]["followup"] == "credential_unavailable"
    ready = report["reauthorization_window"]["ready"]
    assert ready["deliveries_after_ready"] == [] and ready["post_ready_requests"] >= 2


@pytest.mark.parametrize(
    ("fault", "outcome"),
    [
        ("window_interrupted", "generation_interruption"),
        ("disconnect_after_hit", "delivered_before_disconnect"),
    ],
)
def test_cutover_disconnect_is_never_refusal(probe, monkeypatch, tmp_path, fault, outcome):
    report, _ = run_trial(
        probe,
        monkeypatch,
        tmp_path,
        fault,
        section="restart_reauthorization_before_expiry",
        expected_error=None,
    )
    window = report["reauthorization_window"]
    assert window["attempts"][window["first_refusal"] - 1]["outcome"] == outcome
    assert window["first_refusal_after_mint_ns"] == 3_000_000_000
    expected = 1 if fault == "window_interrupted" else 2
    assert window["last_delivery_start_after_mint_ns"] == expected * 1_000_000_000


@pytest.mark.parametrize(
    ("fault", "offset"),
    [("watch_before", -21), ("watch_during", -15), ("watch_late", 1), ("watch_survived", None)],
)
def test_idle_close_does_not_determine_fresh_refusal(probe, monkeypatch, tmp_path, fault, offset):
    report, _ = run_trial(
        probe,
        monkeypatch,
        tmp_path,
        fault,
        section="restart_reauthorization_before_expiry",
        expected_error=None,
    )
    passive = report["idle_close"]
    assert passive["complete"]
    assert passive["closure_minus_ready_ns"] == offset
    if offset is not None:
        assert passive["closure_minus_status_request_ns"] == offset + 20
        assert passive["closure_minus_status_response_ns"] == offset + 10
        assert passive["closure_minus_first_refusal_ns"] == offset + 1_500_000_000
    else:
        assert passive["closure_minus_status_request_ns"] is None
        assert passive["closure_minus_status_response_ns"] is None
        assert passive["closure_minus_first_refusal_ns"] is None
    assert report["reauthorization_window"]["ready"]["post_ready_requests"] >= 2


def test_late_installation_needs_two_fresh_requests(probe, monkeypatch, tmp_path):
    report, _ = run_trial(
        probe,
        monkeypatch,
        tmp_path,
        "ready_late",
        section="restart_reauthorization_before_expiry",
        expected_error=None,
    )
    window = report["reauthorization_window"]
    assert window["ready"]["post_ready_requests"] == 2
    assert window["attempts"][-1]["started_ns"] == (window["minted_at"] + 16) * 1e9


def test_idle_receipt_cannot_hide_fresh_or_unrelated_origin_traffic(probe):
    row = {}
    idle = probe.ReadyReuse(None, {"authorization_sha256": "issuer"}, "owned.test", row)
    journal = probe.OriginJournal()
    reuse = idle.request("reuse")
    fresh = {"path": "/provider/ok?case=other"}
    with pytest.raises(RuntimeError, match="unattributed TLS origin"):
        journal.advance([reuse], expected=[], concurrent=idle.separate)
    assert idle.arrivals == []
    row["followup_started_ns"] = 1
    assert journal.advance([reuse, fresh], concurrent=idle.separate) == [fresh]
    assert idle.arrivals == [reuse]
    with pytest.raises(RuntimeError, match="journal continuity"):
        journal.advance([fresh], concurrent=idle.separate)
    with pytest.raises(RuntimeError, match="unattributed TLS origin"):
        journal.advance(
            [reuse, fresh, idle.request("prime")], expected=[], concurrent=idle.separate
        )


def test_ready_intervals_do_not_count_in_flight_delivery_as_fresh(probe):
    window = {
        "ready": {"confirmed_ns": 10},
        "attempts": [
            {"started_ns": 1, "ended_ns": 9, "origin_events": [{}]},
            {"started_ns": 9, "ended_ns": 11, "origin_events": [{}]},
            {
                "started_ns": 12,
                "ended_ns": 14,
                "origin_events": [{}],
                "outcome": "delivered_before_disconnect",
            },
            {"started_ns": 15, "ended_ns": 16, "origin_events": []},
        ],
    }
    probe.classify_ready_intervals(window)
    assert [row["ready_interval"] for row in window["attempts"]] == [
        "before_ready",
        "overlaps_ready",
        "after_ready",
        "after_ready",
    ]
    assert window["ready"]["first_post_ready"] == 2
    assert window["ready"]["deliveries_after_ready"] == [2]


def desired(revision=2):
    return Message(
        sandbox_id="owned",
        sandbox="owned-name",
        provider_id="provider-id",
        attachment_epoch="epoch",
        provider_env_revision=revision,
        provider_resource_version=revision,
        config_revision=7,
        policy_hash="policy",
    )


def readiness_status(receipt, prefix, sequence):
    target = receipt.desired
    return Message(
        receipt=receipt,
        state="READY",
        reason="NONE",
        network_instance_id=prefix + "-network",
        observed=NS(
            session_id=prefix + "-session",
            process_instance_id="boundary",
            sequence=sequence,
            attachment_epoch=target.attachment_epoch,
            provider_env_revision=target.provider_env_revision,
            config_revision=target.config_revision,
            policy_hash=target.policy_hash,
            credentials_installed=True,
            policy_active=True,
            launch_environment_installed=True,
        ),
    )


@pytest.mark.parametrize(
    "poll", ["first", "unchanged", "pending", "wrong_kind", "clock_regression"]
)
def test_reauthorization_times_only_the_accepted_status_rpc(probe, monkeypatch, poll):
    old = Message(desired=desired(), workspace="workspace", provider="provider")
    before = readiness_status(old, "old", 20)
    accepted = readiness_status(old, "new", 5)
    receipt = Message(
        desired=desired(3),
        kind="ATTACH" if poll == "wrong_kind" else "OBSERVE",
        receipt_id="observation",
        workspace="workspace",
        provider="provider",
    )
    installed = readiness_status(receipt, "new", 6)
    pending = readiness_status(receipt, "new", 5)
    pending.state = "PENDING"
    prior = {"pending": [pending], "unchanged": [accepted]}
    statuses = iter([*prior.get(poll, []), installed])
    now = 100

    def advance(delta):
        nonlocal now
        now += delta

    class Response:
        @property
        def status(self):
            advance(3)
            return next(statuses)

    def rpc(method, request):
        assert method == "GetSandboxProviderStatus"
        advance(-1 if poll == "clock_regression" else 10)
        return Response()

    pb = NS(
        GetSandboxProviderStatusRequest=NS,
        PROVIDER_MUTATION_KIND_OBSERVE="OBSERVE",
        PROVIDER_READINESS_STATE_READY="READY",
        PROVIDER_READINESS_STATE_PENDING="PENDING",
    )
    client = NS(pb=pb, rpc=rpc, scope=NS(workspace="workspace"))
    records = []
    authority = probe.CredentialRecovery(
        NS(client=client, owners=[{"name": "owned-name", "sandbox_id": "owned"}]),
        NS(provider="provider", provider_id="provider-id"),
        "192.0.2.1",
        lambda kind, row: records.append(row),
    )
    boundary = {"session_id": "boundary"}
    monkeypatch.setattr(probe, "boundary_descriptor", lambda *args: boundary)
    monkeypatch.setattr(probe.time, "monotonic_ns", lambda: now)
    monkeypatch.setattr(probe.time, "sleep", lambda _: None)
    authority.current = lambda: advance(5)
    authority.stable = lambda *_: advance(30)
    replacement = [before, {}, "spec", boundary, accepted]
    if poll in ("wrong_kind", "clock_regression"):
        error = "observation receipt" if poll == "wrong_kind" else "status timing"
        with pytest.raises(RuntimeError, match=error):
            authority.confirm_reauthorization(old.desired, replacement)
        return
    target, status, ready = authority.confirm_reauthorization(old.desired, replacement)
    assert target == receipt.desired and status is installed
    assert ready["provider_env_revision"] == 3
    assert ready["poll_started_ns"] == 100
    start = {"first": 105, "unchanged": 123, "pending": 153}[poll]
    assert ready["status_request_started_ns"] == records[-1]["status_request_started_ns"] == start
    assert (
        ready["status_response_received_ns"]
        == records[-1]["status_response_received_ns"]
        == start + 10
    )
    assert ready["confirmed_ns"] == start + 43
    assert ready["validation_ns"] == 33
    assert ready["status_sha256"] == records[-1]["status_sha256"]
    assert (ready["previous_sequence"], ready["sequence"]) == (5, 6)


@pytest.mark.parametrize(
    ("fault", "expected"),
    [
        (None, "confirmed"),
        ("new-target", "confirmed"),
        ("pending", "not_confirmed_within_window"),
        ("cached", "not_confirmed_within_window"),
        ("incomplete", "not_confirmed_within_window"),
        ("old-runtime", "not_confirmed_within_window"),
        ("foreign-boundary", "not_confirmed_within_window"),
        ("target-changed", "not_confirmed_within_window"),
        ("session-changed", "not_confirmed_within_window"),
        ("intervening-pending", "not_confirmed_within_window"),
        ("late", "not_confirmed_within_window"),
        ("regression", "sequence regressed"),
        ("receipt", "observation receipt"),
        ("mutation", "observation receipt"),
        ("descriptor", "boundary descriptor changed"),
        ("no-timely-read", "no provider status sampled"),
    ],
)
def test_pre_restoration_requires_two_timely_reports_for_one_installed_target(
    probe, monkeypatch, fault, expected
):
    receipt = Message(desired=desired(), kind="OBSERVE", receipt_id="observation")
    before = readiness_status(receipt, "old", 20)
    pb = NS(
        PROVIDER_MUTATION_KIND_OBSERVE="OBSERVE",
        PROVIDER_READINESS_STATE_READY="READY",
        ProviderReadinessState=NS(Name=str),
        ProviderReadinessReason=NS(Name=str),
    )
    records = []
    authority = probe.CredentialRecovery(
        NS(client=NS(pb=pb), owners=[{"name": "owned-name", "sandbox_id": "owned"}]),
        NS(),
        "192.0.2.1",
        lambda kind, row: records.append(row),
    )
    elapsed = 0.0

    def sleep(seconds):
        nonlocal elapsed
        elapsed += seconds

    def current():
        index = len(records)
        seq = 2 if index and fault != "cached" else 1
        sample = readiness_status(
            copy.deepcopy(receipt), "old" if fault == "old-runtime" else "new", seq
        )
        if fault == "new-target" or (fault == "target-changed" and index):
            sample.receipt.desired = desired(3)
            sample.observed.provider_env_revision = 3
        if fault == "pending" or (fault == "intervening-pending" and index == 1):
            sample.state = "PENDING"
        if fault == "incomplete":
            sample.observed.policy_active = False
        if fault == "session-changed" and index:
            sample.observed.session_id = "another-session"
        if fault == "foreign-boundary":
            sample.observed.process_instance_id = "foreign"
        if fault == "regression":
            sample.observed.sequence = 2 if not index else 1
        if fault == "receipt":
            sample.receipt.receipt_id = ""
        if fault == "mutation":
            sample.receipt.kind = "ATTACH"
        if fault == "no-timely-read" or (fault == "late" and index):
            sleep(16)
        return sample

    authority.read_status = lambda: NS(status=current())
    authority.stable = lambda runtime, spec: None
    boundary = {"session_id": "boundary"}
    monkeypatch.setattr(
        probe, "boundary_descriptor", lambda *args: {} if fault == "descriptor" else boundary
    )
    monkeypatch.setattr(probe, "time", NS(monotonic=lambda: elapsed, sleep=sleep))
    if expected not in ("confirmed", "not_confirmed_within_window"):
        with pytest.raises(RuntimeError, match=expected):
            authority.observe_before_restoration(before, {}, "spec", boundary)
        return
    result, accepted = authority.observe_before_restoration(before, {}, "spec", boundary)
    assert (accepted is not None) is (expected == "confirmed")
    assert result["outcome"] == expected
    assert result["samples_within_window"] == sum(r["elapsed_seconds"] <= 15 for r in records)
    if expected == "confirmed":
        assert result["samples_within_window"] == 2
        assert records[-1]["advancing"]
        assert records[-1]["same_target_as_before_restart"] is (fault != "new-target")


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "attachment_epoch",
        "config_revision",
        "policy_hash",
        "provider_id",
        "unchanged",
        "provider_resource_version",
    ],
)
@pytest.mark.parametrize("failed", [False, True])
def test_refresh_pins_only_a_new_environment_target(probe, monkeypatch, fault, failed):
    records = []
    authority = probe.CredentialRecovery(
        NS(client=NS(), owners=[{"name": "owned-name", "sandbox_id": "owned"}]),
        NS(),
        "192.0.2.1",
        lambda kind, row: records.append(row),
    )
    previous, current = desired(1), desired(1 if fault == "unchanged" else 2)
    if failed and fault != "provider_resource_version":
        current.provider_resource_version = previous.provider_resource_version
    if fault in ("attachment_epoch", "config_revision", "policy_hash", "provider_id"):
        setattr(current, fault, "foreign")
    authority.read_status = lambda: NS(status=NS(receipt=NS(desired=current)))
    ticks = iter([0, 31])
    monkeypatch.setattr(probe.time, "monotonic", lambda: next(ticks))
    if fault and (failed or fault != "provider_resource_version"):
        with pytest.raises(RuntimeError):
            authority.refresh_target(previous, failed=failed)
    else:
        assert authority.refresh_target(previous, failed=failed) == current
        assert ("failure_target" if failed else "rotation_target") in records[0]
        assert records[0]["previous_env_revision"] == 1
        assert records[0]["current_env_revision"] == 2


@pytest.mark.parametrize("fault", [None, "target", "receipt", "kind", "timeout"])
def test_failed_refresh_requires_observed_installation_before_restart(probe, monkeypatch, fault):
    target = desired()
    receipt = NS(
        desired=desired(3) if fault == "target" else target,
        receipt_id="" if fault == "receipt" else "observation",
        kind="ATTACH" if fault == "kind" else "OBSERVE",
    )
    status = readiness_status(receipt, "old", 2)
    if fault == "timeout":
        status.state = "PENDING"
    pb = NS(PROVIDER_MUTATION_KIND_OBSERVE="OBSERVE", PROVIDER_READINESS_STATE_READY="READY")
    authority = probe.CredentialRecovery(
        NS(client=NS(pb=pb), owners=[{"name": "owned-name", "sandbox_id": "owned"}]),
        NS(),
        "192.0.2.1",
        lambda *_: None,
    )
    authority.refresh_target = lambda previous, *, failed: target if failed else previous
    authority.read_status = lambda: NS(status=status)
    ticks = iter([0, 31])
    monkeypatch.setattr(probe.time, "monotonic", lambda: next(ticks))
    attach = NS(desired=desired(1))
    if fault:
        with pytest.raises(RuntimeError, match="before shutdown"):
            authority.wait_failed_installation(attach)
    else:
        assert authority.wait_failed_installation(attach) is status


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "pending-process",
        "pending-timeout",
        "pending-network",
        "pending-session",
        "pending-installed",
        "pending-foreign-process",
        "ready-missing-process",
        "target",
        "receipt",
        "sequence",
        "identity",
        "descriptor",
        "runtime",
    ],
)
@pytest.mark.parametrize("expired", [False, True])
def test_current_target_requires_exact_advancing_evidence(probe, monkeypatch, fault, expired):
    target = desired()
    receipt = NS(desired=target)

    before = readiness_status(receipt, "old", 1)
    accepted = readiness_status(receipt, "new", 2)
    current = readiness_status(receipt, "new", 3)
    if expired:
        current.state = "WITHHELD"
        current.reason = current.observed.reason = "CREDENTIAL_EXPIRED"
        current.observed.credentials_installed = False
        current.observed.launch_environment_installed = False
    current.receipt = copy.deepcopy(receipt)
    if fault == "target":
        current.receipt.desired.provider_env_revision = 9
        current.observed.provider_env_revision = 9
    elif fault == "receipt":
        current.observed.provider_env_revision = 1
    elif fault == "sequence":
        current.observed.sequence = 2
    elif fault == "identity":
        current.network_instance_id = "foreign"
    fixture = NS(
        client=NS(
            pb=NS(
                PROVIDER_READINESS_STATE_READY="READY",
                PROVIDER_READINESS_STATE_PENDING="PENDING",
                PROVIDER_READINESS_STATE_WITHHELD="WITHHELD",
                PROVIDER_READINESS_REASON_CREDENTIAL_EXPIRED="CREDENTIAL_EXPIRED",
            )
        ),
        owners=[{"name": "owned-name", "sandbox_id": "owned"}],
    )
    records = []
    authority = probe.CredentialRecovery(
        fixture, NS(), "192.0.2.1", lambda kind, row: records.append(row)
    )
    if fault and (fault.startswith("pending-") or fault == "ready-missing-process"):
        pending = copy.deepcopy(current)
        pending.state = "PENDING"
        pending.observed.process_instance_id = ""
        pending.observed.launch_environment_installed = False
        if fault == "pending-network":
            pending.network_instance_id = "foreign"
        elif fault == "pending-session":
            pending.observed.session_id = "foreign"
        elif fault == "pending-installed":
            pending.observed.launch_environment_installed = True
        elif fault == "pending-foreign-process":
            pending.observed.process_instance_id = "foreign"
        elif fault == "ready-missing-process":
            pending.state = "READY"
        current.observed.sequence = 4
        statuses = iter([pending, current])
    else:
        statuses = iter([current])
    authority.read_status = lambda: NS(
        status=next(statuses), request_started_ns=10, response_received_ns=20
    )

    def stable(*args):
        if fault == "runtime":
            raise RuntimeError("replacement changed")

    authority.stable = stable
    boundary = {"session_id": "boundary"}
    monkeypatch.setattr(
        probe, "boundary_descriptor", lambda *args: {} if fault == "descriptor" else boundary
    )
    ticks = iter([0, 1] if fault == "pending-process" else [0, 31])
    monkeypatch.setattr(probe.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(probe.time, "monotonic", lambda: next(ticks))

    def attest():
        return authority.attest_current(
            target, before, {}, "spec", accepted, boundary=boundary, expired=expired
        ).status

    if fault not in (None, "pending-process"):
        with pytest.raises(RuntimeError):
            attest()
    else:
        assert attest() is current
    assert records and "status_hex" not in records[0]
    assert records[0]["accepted_sequence"] == 2
    assert records[0]["expect_expired"] == expired


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("state", "READY"),
        ("reason", "CREDENTIALS_WITHHELD"),
        ("observed.reason", "CREDENTIALS_WITHHELD"),
        ("observed.attachment_epoch", "foreign"),
        ("observed.config_revision", 8),
        ("observed.policy_hash", "foreign"),
        ("observed.policy_active", False),
        ("observed.credentials_installed", True),
        ("observed.launch_environment_installed", True),
    ],
)
def test_expiry_requires_specific_withholding_on_the_active_policy(probe, field, value):
    target = desired()
    status = readiness_status(NS(desired=target), "new", 3)
    status.state = "WITHHELD"
    status.reason = status.observed.reason = "CREDENTIAL_EXPIRED"
    status.observed.credentials_installed = status.observed.launch_environment_installed = False
    pb = NS(
        PROVIDER_READINESS_STATE_WITHHELD="WITHHELD",
        PROVIDER_READINESS_REASON_CREDENTIAL_EXPIRED="CREDENTIAL_EXPIRED",
    )
    assert probe.expired_target(status, target, pb)
    if field.startswith("observed."):
        setattr(status.observed, field.removeprefix("observed."), value)
    else:
        setattr(status, field, value)
    assert not probe.expired_target(status, target, pb)


@pytest.mark.parametrize(
    "fault", [None, "workspace", "provider", "sandbox_id", "sandbox", "provider_id"]
)
def test_current_status_selector_binds_owned_identity(probe, fault):
    target = desired()
    receipt = NS(workspace="workspace", provider="provider", desired=target)
    if fault:
        setattr(receipt if fault in ("workspace", "provider") else target, fault, "foreign")

    def rpc(method, request):
        assert method == "GetSandboxProviderStatus"
        assert vars(request) == {
            "sandbox": "owned-name",
            "provider": "provider",
            "workspace_scope": scope,
        }
        return NS(status=NS(receipt=receipt))

    scope = NS(workspace="workspace")
    fixture = NS(
        client=NS(rpc=rpc, scope=scope, pb=NS(GetSandboxProviderStatusRequest=NS)),
        owners=[{"name": "owned-name", "sandbox_id": "owned"}],
    )
    authority = probe.CredentialRecovery(
        fixture, NS(provider="provider", provider_id="provider-id"), "192.0.2.1", lambda *args: None
    )
    authority.current = lambda: None
    if fault:
        with pytest.raises(RuntimeError):
            authority.read_status()
    else:
        assert authority.read_status().status.receipt is receipt
