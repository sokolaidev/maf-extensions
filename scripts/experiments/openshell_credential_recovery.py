"""Measure saved OAuth reference authority after an orderly, retained-state gateway restart."""

from __future__ import annotations

import asyncio
import hashlib
import json
import socket
import ssl
import time
import uuid
from contextlib import asynccontextmanager
from functools import partial

from openshell_composition_probe import receipt_installed
from openshell_credential_lifecycle import (
    ContinuousGuest,
    HTTPSRefreshProfile,
    OriginJournal,
    ProviderCleanup,
    credential_window_outcome,
    generation_interruption,
    grant_expiry,
    observe_grant_expiry,
    protobuf_evidence,
    read_provider_status,
    reject_grant,
    replace_rejected_grant,
    require_reauthorization,
    unexpired,
)
from openshell_credential_transport import IdleTLS, held_transport
from openshell_credentials_probe import credential_observation
from openshell_egress_probe import origin_get
from openshell_https_probe import control_https
from openshell_owned_probe import fixture_spec, snapshot
from openshell_refresh_probe import TokenIssuer
from openshell_replay_probe import wait_gateway
from openshell_restart_probe import (
    RestartAuthority,
    authority_identity,
    boundary_descriptor,
    fresh_authority,
)
from openshell_transition_probe import runtime_continuity


def reference_program(key, path, *, capture=False, url=None, allow_absent=False):
    """Persist only an opaque guest reference; emit its digest and a bounded HTTP result."""
    return f"""
import hashlib, json, os, urllib.request, urllib.error
from pathlib import Path
path = {path!r}
url = {url!r}
if {capture!r}:
    value = os.environ.get({key!r}, '')
    if value.startswith('openshell:resolve:'):
        with open(path, 'x') as target:
            target.write(value)
    elif not value and {allow_absent!r}:
        path = None
    else:
        raise RuntimeError('missing opaque launch reference')
value = Path(path).read_text() if path else ''
if path and not value.startswith('openshell:resolve:'):
    raise RuntimeError('saved reference is not opaque')
result = {{'reference_sha256': hashlib.sha256(value.encode()).hexdigest()}}
if url is not None:
    headers = {{'Authorization': 'Bearer ' + value}} if path else {{}}
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=5) as response:
            result['guest'] = {{'status': response.status, 'body': response.read(4096).decode()}}
    except urllib.error.HTTPError as exc:
        result['guest'] = {{'status': exc.code, 'body': exc.read(4096).decode()}}
    except Exception as exc:
        result['guest'] = {{'error': type(exc).__name__, 'errno': getattr(getattr(exc, 'reason', exc), 'errno', None)}}
print(json.dumps(result))
"""


def fingerprint_rows(value):
    """Inherited authority observers expose protobuf identity without retaining field values."""
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if key.endswith("_hex"):
                payload = bytes.fromhex(item)
                result[key[:-4] + "_sha256"] = hashlib.sha256(payload).hexdigest()
                result[key[:-4] + "_size"] = len(payload)
            else:
                result[key] = fingerprint_rows(item)
        return result
    if isinstance(value, list):
        return [fingerprint_rows(item) for item in value]
    return value


def classify(observed, events, request, mints):
    """Accept only an exact issued token at the origin or a specific credential refusal."""
    for mint in mints:
        if mint.get("mode") == "ok" and credential_observation(
            observed, events, 200, {**request, "authorization_sha256": mint["authorization_sha256"]}
        ):
            unexpired(mint)
            return mint["authorization_sha256"]
    for refusal in ("credential_unavailable", "credential_endpoint_mismatch"):
        if credential_observation(observed, events, refusal, request):
            return refusal
    if request["authorization_sha256"] is None and credential_observation(
        observed, events, 200, request
    ):
        return "anonymous"
    raise RuntimeError("unattributed credential recovery traffic")


def expired_target(status, target, pb):
    """Expiry withdraws credential and launch readiness while the same policy remains active."""
    observed = status.observed
    return (
        status.state == pb.PROVIDER_READINESS_STATE_WITHHELD
        and status.reason == observed.reason == pb.PROVIDER_READINESS_REASON_CREDENTIAL_EXPIRED
        and observed.attachment_epoch == target.attachment_epoch
        and observed.provider_env_revision == target.provider_env_revision
        and observed.config_revision == target.config_revision
        and observed.policy_hash == target.policy_hash
        and observed.policy_active
        and not observed.credentials_installed
        and not observed.launch_environment_installed
    )


class CredentialRecovery(RestartAuthority):
    """Restore the same owned policy and bind credential traffic to replacement authority."""

    def submit_timed(self, method, request):
        row = {"method": method, "state": "pending", **protobuf_evidence(request, "request")}
        self.record("mutations", row)
        response = self.client.rpc(method, request)
        acknowledged = time.monotonic_ns()
        self.record(
            "mutations",
            {
                "method": method,
                "state": "acknowledged",
                **protobuf_evidence(request, "request"),
                **protobuf_evidence(response, "response"),
            },
        )
        return response, acknowledged

    def read_status(self):
        self.current()
        return read_provider_status(self.client, self.name, self.identity, self.profile)

    def refresh_target(self, previous, *, failed=False):
        """Pin the environment after a refresh state change, including a recorded failure."""
        return self.refresh_observation(previous, failed=failed).status.receipt.desired

    def refresh_observation(self, previous, *, failed=False):
        deadline = time.monotonic() + 30
        while True:
            observation = self.read_status()
            target = observation.status.receipt.desired
            unchanged = (
                "sandbox_id",
                "sandbox",
                "provider_id",
                "attachment_epoch",
                "config_revision",
                "policy_hash",
            )
            if failed:
                unchanged += ("provider_resource_version",)
            if any(getattr(target, field) != getattr(previous, field) for field in unchanged):
                raise RuntimeError("refresh changed authority outside the provider environment")
            if (
                target.provider_env_revision
                and target.provider_env_revision != previous.provider_env_revision
            ):
                self.record(
                    "barriers",
                    {
                        "failure_target" if failed else "rotation_target": protobuf_evidence(
                            target, "desired"
                        ),
                        "previous_env_revision": previous.provider_env_revision,
                        "current_env_revision": target.provider_env_revision,
                    },
                )
                return observation
            if time.monotonic() >= deadline:
                raise RuntimeError("refresh environment target did not change")
            time.sleep(0.1)

    def observe_before_restoration(self, before, runtime, spec, boundary):
        """Look for two advancing installed reports before resubmitting any intent."""
        window = 15
        started = time.monotonic()
        previous = None
        samples = 0
        accepted = None
        while time.monotonic() - started < window:
            status = self.read_status().status
            receipt = status.receipt
            if (
                not receipt.receipt_id
                or receipt.kind != self.client.pb.PROVIDER_MUTATION_KIND_OBSERVE
            ):
                raise RuntimeError("current provider status lacks an observation receipt")
            self.stable(runtime, spec)
            if boundary_descriptor(self.identity, runtime) != boundary:
                raise RuntimeError("replacement boundary descriptor changed")
            installed = receipt_installed(
                status, receipt, self.client.pb.PROVIDER_READINESS_STATE_READY
            )
            fresh = fresh_authority(before, status, None, boundary_session=boundary["session_id"])
            advancing = False
            if (
                installed
                and fresh
                and previous is not None
                and authority_identity(status) == authority_identity(previous)
            ):
                if status.observed.sequence < previous.observed.sequence:
                    raise RuntimeError("replacement provider report sequence regressed")
                advancing = (
                    receipt.desired == previous.receipt.desired
                    and status.observed.sequence > previous.observed.sequence
                )
            elapsed = time.monotonic() - started
            self.record(
                "pre_restoration_status",
                {
                    "elapsed_seconds": elapsed,
                    "state": self.client.pb.ProviderReadinessState.Name(status.state),
                    "reason": self.client.pb.ProviderReadinessReason.Name(status.reason),
                    **protobuf_evidence(status, "status"),
                    **protobuf_evidence(receipt.desired, "target"),
                    "same_target_as_before_restart": receipt.desired == before.receipt.desired,
                    "authority_identity": list(authority_identity(status)),
                    "sequence": status.observed.sequence,
                    "installed": installed,
                    "fresh_replacement_report": fresh,
                    "advancing": advancing,
                },
            )
            if elapsed > window:
                break
            samples += 1
            if advancing:
                accepted = status
                break
            previous = status if installed and fresh else None
            time.sleep(min(1, window - elapsed))
        if not samples:
            raise RuntimeError("no provider status sampled within the pre-restoration window")
        return {
            "outcome": "confirmed" if accepted is not None else "not_confirmed_within_window",
            "window_seconds": window,
            "samples_within_window": samples,
        }, accepted

    def confirm_reauthorization(self, previous, replacement):
        """Keep the first changed-target report eligible for installation confirmation."""
        before, runtime, spec, boundary, accepted = replacement
        started = time.monotonic_ns()
        first = self.refresh_observation(previous)
        target = first.status.receipt.desired
        read = self.attest_current(
            target, before, runtime, spec, accepted, boundary=boundary, first_read=first
        )
        status = read.status
        if (
            not status.receipt.receipt_id
            or status.receipt.kind != self.client.pb.PROVIDER_MUTATION_KIND_OBSERVE
        ):
            raise RuntimeError("installed provider status lacks an observation receipt")
        confirmed = time.monotonic_ns()
        confirmed_unix = time.time_ns()
        if not started <= read.request_started_ns <= read.response_received_ns <= confirmed:
            raise RuntimeError("invalid reauthorization status timing")
        return (
            target,
            status,
            {
                "poll_started_ns": started,
                "status_request_started_ns": read.request_started_ns,
                "status_response_received_ns": read.response_received_ns,
                "confirmed_ns": confirmed,
                "confirmed_unix_ns": confirmed_unix,
                "validation_ns": confirmed - read.response_received_ns,
                "previous_sequence": accepted.observed.sequence,
                "sequence": status.observed.sequence,
                "authority_identity": list(authority_identity(status)),
                "provider_env_revision": target.provider_env_revision,
                **protobuf_evidence(target, "target"),
                **protobuf_evidence(status, "status"),
            },
        )

    def attest_current(
        self, target, before, runtime, spec, accepted, *, boundary, expired=False, first_read=None
    ):
        """Bracket traffic against one pinned reconstructed target and advancing runtime reports."""
        deadline = time.monotonic() + 30
        while True:
            read = first_read if first_read is not None else self.read_status()
            first_read = None
            status = read.status
            self.record(
                "attestations",
                {
                    **protobuf_evidence(status, "status"),
                    "status_request_started_ns": read.request_started_ns,
                    "status_response_received_ns": read.response_received_ns,
                    "state": status.state,
                    "reason": status.reason,
                    "expect_expired": expired,
                    "authority_identity": list(authority_identity(status)),
                    "accepted_identity": list(authority_identity(accepted)),
                    "sequence": status.observed.sequence,
                    "accepted_sequence": accepted.observed.sequence,
                },
            )
            if status.receipt.desired != target:
                raise RuntimeError("current credential target changed during observation")
            self.stable(runtime, spec)
            if boundary_descriptor(self.identity, runtime) != boundary:
                raise RuntimeError("replacement boundary descriptor changed")
            identity, previous = authority_identity(status), authority_identity(accepted)
            pending_process = (
                status.state == self.client.pb.PROVIDER_READINESS_STATE_PENDING
                and identity[:2] == previous[:2]
                and not identity[2]
                and not status.observed.launch_environment_installed
            )
            if identity != previous and not pending_process:
                raise RuntimeError("replacement authority identity changed")
            pb = self.client.pb
            confirmed = (
                expired_target(status, target, pb)
                if expired
                else receipt_installed(status, status.receipt, pb.PROVIDER_READINESS_STATE_READY)
            )
            if confirmed and fresh_authority(
                before, status, accepted, boundary_session=boundary["session_id"]
            ):
                return read
            if time.monotonic() >= deadline:
                if expired:
                    raise RuntimeError("credential expiry unconfirmed on the replacement")
                raise RuntimeError("current credential target installation unconfirmed")
            time.sleep(0.1)

    def wait_failed_installation(self, receipt):
        """Use an observation receipt because the failure supersedes the attach target."""
        target = self.refresh_target(receipt.desired, failed=True)
        deadline = time.monotonic() + 30
        while True:
            status = self.read_status().status
            observation = status.receipt
            if (
                observation.desired != target
                or not observation.receipt_id
                or observation.kind != self.client.pb.PROVIDER_MUTATION_KIND_OBSERVE
            ):
                raise RuntimeError("failed refresh target changed before shutdown")
            if receipt_installed(
                status, observation, self.client.pb.PROVIDER_READINESS_STATE_READY
            ):
                return status
            if time.monotonic() >= deadline:
                raise RuntimeError("failed refresh installation unconfirmed before shutdown")
            time.sleep(0.1)

    def replace(self, gateway, receipt, *, failed_refresh=None):
        before = (
            self.wait_provider(receipt, True)
            if failed_refresh is None
            else self.wait_failed_installation(receipt)
        )
        runtime = snapshot(self.identity)
        boundary = boundary_descriptor(self.identity, runtime)
        if before.observed.process_instance_id != boundary["session_id"]:
            raise RuntimeError("original authority does not match its runtime descriptor")
        spec = self.current().spec
        expected = spec.SerializeToString(deterministic=True)
        row = {
            "before": runtime,
            "before_boundary": boundary,
            **protobuf_evidence(spec, "spec"),
            **protobuf_evidence(before, "before_status"),
            "completed": False,
            "graceful_shutdown": False,
        }
        self.record("restarts", row)
        if failed_refresh is not None:
            row["shutdown_requested_at"] = time.time()
            retry_at = failed_refresh.get("retry_at")
            if retry_at is not None and row["shutdown_requested_at"] >= retry_at:
                raise RuntimeError("retry already due before gateway shutdown")
        try:
            if gateway.process.poll() is not None:
                raise RuntimeError("gateway exited before requested shutdown")
            gateway.stop()
            row["stopped_returncode"] = gateway.process.poll()
            row["graceful_shutdown"] = row["stopped_returncode"] == 0
            if not row["graceful_shutdown"]:
                raise RuntimeError("gateway shutdown was not graceful")
        finally:
            self.record("restarts", dict(row))
            gateway.start()
            wait_gateway(self.client)
            if failed_refresh is not None:
                row["gateway_ready_at"] = time.time()
        if self.current().spec.SerializeToString(deterministic=True) != expected:
            raise RuntimeError("restart changed sandbox intent")
        after = snapshot(self.identity)
        continuity = runtime_continuity(self.identity, runtime, after)
        row.update(after=after, runtime_continuity=continuity)
        self.record("restarts", dict(row))
        if continuity:
            raise RuntimeError("credential recovery requires verified runtime replacement")
        boundary = boundary_descriptor(self.identity, after)
        row.update(
            replacement_boundary=boundary,
            original_processes_retired=True,
            original_supervisor_absent=True,
        )
        self.record("restarts", dict(row))
        retained = self.client.rpc(
            "GetSandboxProviderStatus",
            self.client.pb.GetSandboxProviderStatusRequest(
                sandbox=self.name,
                provider=self.profile.provider,
                workspace_scope=self.client.scope,
                receipt_id=receipt.receipt_id,
            ),
        ).status
        self.record(
            "barriers",
            {
                "retained_receipt_state": self.client.pb.ProviderReadinessState.Name(
                    retained.state
                ),
                **protobuf_evidence(retained, "status"),
            },
        )
        row["pre_restoration_readiness"], accepted = self.observe_before_restoration(
            before, after, expected.hex(), boundary
        )
        self.record("restarts", dict(row))
        return before, after, expected.hex(), boundary, accepted, row

    def restore(self, receipt, before, runtime, spec, boundary, row):
        """Restore intent only on the replacement whose pre-restoration window just ended."""
        current = self.current()
        if current.spec.SerializeToString(deterministic=True).hex() != spec:
            raise RuntimeError("sandbox intent changed before explicit restoration")
        self.stable(runtime, spec)
        if boundary_descriptor(self.identity, runtime) != boundary:
            raise RuntimeError("replacement boundary changed before explicit restoration")
        request = self.client.pb.UpdateConfigRequest(
            sandbox=self.name,
            workspace_scope=self.client.scope,
            expected_resource_version=current.metadata.resource_version,
            request_id=str(uuid.uuid4()),
            policy=current.spec.policy,
        )
        self.wait_policy(self.submit("UpdateConfig", request))
        restored = self.provider(True)
        if not restored.receipt_id or restored.receipt_id == receipt.receipt_id:
            raise RuntimeError("restoration requires a new provider receipt")
        restored_spec = self.current().spec.SerializeToString(deterministic=True).hex()
        accepted = self.attest(restored, True, before, runtime, restored_spec, boundary=boundary)
        row["completed"] = True
        self.record("restarts", dict(row))
        return restored, restored_spec, accepted


class RestartWorkerProfile(HTTPSRefreshProfile):
    """Leave both pre-restart bearers unexpired through the worker sweep and guest checks."""

    def build_profile(self, client):
        profile = super().build_profile(client)
        refresh = profile.credentials[0].refresh
        refresh.max_lifetime.seconds = self.initial_ttl
        refresh.refresh_before.seconds = self.initial_ttl - 120
        return profile


class RestartRetryProfile(RestartWorkerProfile):
    """Allow another retry interval and worker sweep before either original bearer expires."""

    initial_ttl = 420


async def wait_for_retry_schedule(issuer, profile, client, baseline, window):
    """Bind the retry status to the single failed issuer request."""
    deadline = time.monotonic() + window["wait_budget_seconds"]
    while time.monotonic() < deadline:
        events = issuer.journal()
        if events == baseline:
            await asyncio.sleep(0.2)
            continue
        if (
            events[:-1] != baseline
            or events[-1]["mode"] != "temporarily_unavailable"
            or not events[-1]["valid_material"]
            or events[-1]["grant_number"] != baseline[-1]["grant_number"]
            or events[-1]["at"] < window["started_at"]
        ):
            raise RuntimeError("unexpected issuer history before worker retry")
        status = await asyncio.to_thread(profile.refresh_status, client)
        if status.status != "error":
            await asyncio.sleep(0.2)
            continue
        if (
            status.failure_code != "oauth_token_endpoint_retryable"
            or status.recovery_action != client.pb.PROVIDER_CREDENTIAL_REFRESH_RECOVERY_ACTION_RETRY
            or not status.HasField("last_error_time")
            or not status.HasField("next_refresh_time")
        ):
            raise RuntimeError("worker did not schedule a retry")
        error = status.last_error_time
        retry = status.next_refresh_time
        failed_at = error.seconds + error.nanos / 1e9
        retry_at = retry.seconds + retry.nanos / 1e9
        if (
            abs(failed_at - events[-1]["at"]) >= 2
            or retry_at <= failed_at
            or time.monotonic() > deadline
        ):
            raise RuntimeError("worker retry schedule does not match the failure")
        return {
            "retryable_failure": events[-1],
            "failure_code": status.failure_code,
            "failed_at": failed_at,
            "retry_at": retry_at,
            **protobuf_evidence(status, "status"),
        }
    raise RuntimeError("worker failure and retry schedule did not converge")


@asynccontextmanager
async def saved_guest(sandbox, key, saved_path, reference, row):
    """Keep the saved reference and one command stream bound to the same guest."""
    row.update(transition="reauthorization", complete=False, control_retries=[])
    guest = ContinuousGuest(
        sandbox, key, persistent_files=True, record=row["control_retries"].append
    )
    try:
        identity = await guest.start(saved_path=saved_path)
        if identity["reference_sha256"] != reference:
            raise RuntimeError("transport guest loaded a different saved reference")
        row["guest"] = identity
        yield guest
    finally:
        await guest.close()


class ReadyReuse(IdleTLS):
    """Use a separate guest so neither the held response nor fresh requests block dispatch."""

    def __init__(self, guest, initial, host, row):
        super().__init__(guest, initial, host, row, source="original", endpoint="/provider/ok")
        self.arrivals = []

    def separate(self, events):
        """Reserve only this socket's tagged receipts from the shared journal."""
        if "followup_started_ns" not in self.row:
            return events
        remaining = []
        for event in events:
            if event["path"] == self.path + "reuse":
                self.arrivals.append(event)
            else:
                remaining.append(event)
        return remaining

    async def at_ready(self, ready):
        row = self.row
        row["ready_confirmed_ns"] = ready["confirmed_ns"]
        row["ready_status_sha256"] = ready["status_sha256"]
        await self.reuse()
        attempted = row["followup_guest"].get("guest_request_started_ns")
        if type(attempted) is not int or not (
            ready["confirmed_ns"]
            <= row["followup_started_ns"]
            <= attempted
            <= row["followup_observed_ns"]
        ):
            raise RuntimeError("idle TLS attempt outside confirmed READY interval")
        row["guest_attempt_after_ready_ns"] = attempted - ready["confirmed_ns"]


async def collect_idle_close(guest, row, window):
    """Compare the first guest-observed closure with installation and fresh refusal evidence."""
    row["collect_started_ns"] = time.monotonic_ns()
    await guest.command(operation="collect", source="original")
    result = row["watch_guest"] = await guest.request_result("original")
    row["collected_ns"] = time.monotonic_ns()
    observation = result["guest"]
    started, ended = observation.get("started_ns"), observation.get("ended_ns")
    outcome = observation.get("outcome")
    if outcome not in (
        "eof",
        "ConnectionAbortedError",
        "ConnectionResetError",
        "SSLEOFError",
        "not_observed",
    ):
        raise RuntimeError("unattributed passive TLS observation")
    if (
        type(started) is not int
        or type(ended) is not int
        or not (
            row["watch_dispatched_ns"]
            <= started
            <= window["attempts"][0]["started_ns"]
            <= window["configure_started_ns"]
            <= ended
            <= row["collected_ns"]
        )
        or (outcome == "not_observed" and ended < row["collect_started_ns"])
    ):
        raise RuntimeError("passive TLS observation outside reauthorization window")
    ready = window["ready"]
    refusal = window["attempts"][window["first_refusal"]]
    closed = outcome != "not_observed"
    row.update(
        ready_confirmed_ns=ready["confirmed_ns"],
        ready_status_sha256=ready["status_sha256"],
        closure_minus_status_request_ns=ended - ready["status_request_started_ns"]
        if closed
        else None,
        closure_minus_status_response_ns=ended - ready["status_response_received_ns"]
        if closed
        else None,
        closure_minus_ready_ns=ended - ready["confirmed_ns"] if closed else None,
        closure_minus_first_refusal_ns=ended - refusal["ended_ns"] if closed else None,
        complete=True,
    )


def classify_ready_intervals(window):
    """Only guest commands started after confirmation can test post-installation admission."""
    ready = window["ready"]
    confirmed = ready["confirmed_ns"]
    post = []
    deliveries = []
    for index, row in enumerate(window["attempts"]):
        if row["started_ns"] >= confirmed:
            row["ready_interval"] = "after_ready"
            post.append(index)
            if row["origin_events"]:
                deliveries.append(index)
        elif row["ended_ns"] <= confirmed:
            row["ready_interval"] = "before_ready"
        else:
            row["ready_interval"] = "overlaps_ready"
    ready.update(
        first_post_ready=post[0] if post else None,
        post_ready_requests=len(post),
        deliveries_after_ready=deliveries,
    )


async def measure_grant_cutover(window, initial, replace, sample, save):
    """Sample the saved file across grant replacement, including a refusal after the mint."""
    attempts = window["attempts"] = []
    window.update(last_delivery=None, first_refusal=None, revival=None)

    async def observe():
        unexpired(initial)
        attempt, request = await sample(window, "saved", "/provider/ok", track_interruptions=True)
        request["authorization_sha256"] = initial["authorization_sha256"]
        result = credential_window_outcome(attempt, request)
        attempt["outcome"] = result
        index = len(attempts) - 1
        if result == "refused" and window["first_refusal"] is None:
            window["first_refusal"] = index
        if attempt["origin_events"]:
            if window["first_refusal"] is not None:
                window["revival"] = index
                save()
                raise RuntimeError("saved reference revived during reauthorization")
            window["last_delivery"] = index
        save()
        return result

    if await observe() != "delivered":
        raise RuntimeError("missing saved delivery immediately before reauthorization")
    started = time.monotonic()
    wall = time.time()
    replacement = asyncio.create_task(replace())
    try:
        while time.monotonic() - started < 30:
            result = await observe()
            elapsed = time.monotonic() - started
            if elapsed > 30 or abs(time.time() - wall - elapsed) > 2:
                raise RuntimeError("unreliable reauthorization window timing")
            if replacement.done():
                fresh = replacement.result()
                minted = round(fresh["at"] * 1e9)
                last = attempts[-1]
                if (
                    result == "refused"
                    and attempts[-2]["started_ns"] >= window["ready"]["confirmed_ns"]
                    and last["started_unix_ns"] >= minted + 15_000_000_000
                ):
                    break
            await asyncio.sleep(0.2)
        else:
            raise RuntimeError("saved refusal not confirmed within reauthorization window")
    finally:
        # A failed sample must not race a controller mutation against provider teardown.
        await replacement
        classify_ready_intervals(window)
        save()

    if not (
        window["configure_started_unix_ns"]
        <= window["configure_acknowledged_unix_ns"]
        <= minted
        <= window["rotate_acknowledged_unix_ns"]
    ):
        raise RuntimeError("replacement mint outside controller interval")
    if not any(minted < row["started_unix_ns"] < minted + 15_000_000_000 for row in attempts):
        raise RuntimeError("missed the reauthorization window")
    delivery = attempts[window["last_delivery"]]
    refusal = attempts[window["first_refusal"]]
    ready = window["ready"]
    ready["confirmed_after_mint_ns"] = ready["confirmed_unix_ns"] - minted
    ready["first_refusal_minus_ready_ns"] = refusal["ended_ns"] - ready["confirmed_ns"]
    window.update(
        minted_at=fresh["at"],
        last_delivery_start_after_mint_ns=delivery["started_unix_ns"] - minted,
        first_refusal_after_mint_ns=refusal["ended_unix_ns"] - minted,
    )
    save()
    if ready["deliveries_after_ready"]:
        raise RuntimeError("saved reference delivered after confirmed READY")
    if ready["post_ready_requests"] < 2 or any(
        row["outcome"] != "refused" for row in attempts if row["ready_interval"] == "after_ready"
    ):
        raise RuntimeError("saved refusal unconfirmed after READY")
    return fresh


async def measure_credential_recovery(fixture, ip, ca_file, gateway, *, admin_token):
    """Use a separate provider and sandbox for each recovery trial."""
    origin = OriginJournal()
    for section in (
        "credential_recovery",
        "restart_worker_refresh",
        "restart_worker_retry",
        "restart_pending_retry",
        "restart_reauthorization",
        "restart_reauthorization_before_expiry",
    ):
        # The trials together can outlast the controller's 15-minute fixture token.
        fixture.client.token = await asyncio.to_thread(admin_token)
        await measure_recovery_trial(fixture, ip, ca_file, gateway, origin=origin, section=section)


async def measure_recovery_trial(fixture, ip, ca_file, gateway, *, origin, section):
    """Bind guest-saved references to one verified runtime replacement."""
    profile_type = {
        "credential_recovery": HTTPSRefreshProfile,
        "restart_worker_refresh": RestartWorkerProfile,
        "restart_worker_retry": RestartRetryProfile,
        "restart_pending_retry": RestartRetryProfile,
        "restart_reauthorization": HTTPSRefreshProfile,
        "restart_reauthorization_before_expiry": HTTPSRefreshProfile,
    }[section]
    before_expiry = section == "restart_reauthorization_before_expiry"
    reauthorize = before_expiry or section == "restart_reauthorization"
    worker_refresh = section != "credential_recovery" and not reauthorize
    pending = section == "restart_pending_retry"
    post_restart_failure = section == "restart_worker_retry"
    evidence = fixture.report[section] = {
        "cases": [],
        "controls": [],
        "mutations": [],
        "barriers": [],
        "restarts": [],
        "pre_restoration_status": [],
        "attestations": [],
        "references": {},
        "characterization_completed": False,
        "qualification_passed": False,
        "provider_and_profile_cleanup_verified": False,
        "unqualified": [
            "continuous process or transport survival across gateway restart",
            "crash, database loss and network partitions",
            "persistent/in-flight traffic beyond the saved-reference trial"
            if before_expiry
            else "persistent/in-flight traffic",
            "interactive reauthorization and production identity"
            if reauthorize
            else "refresh-token reauthorization and production identity",
            "backend adoption",
        ],
    }

    if before_expiry:
        evidence["scope"] = "synthetic grant replacement after restart with an unexpired bearer"
    elif reauthorize:
        evidence["scope"] = "synthetic refresh grant rejection across restart and bearer expiry"
    elif pending:
        evidence["scope"] = "synthetic OAuth retry scheduled before gateway restart"
    elif post_restart_failure:
        evidence["scope"] = "synthetic OAuth worker retry after a post-restart HTTP 503"
    elif worker_refresh:
        evidence["scope"] = (
            "synthetic OAuth worker refresh after restart without intent resubmission"
        )
    else:
        evidence["scope"] = (
            "synthetic OAuth; saved guest references; explicit restoration after orderly gateway restart"
        )
        evidence["pre_restoration_guest"] = {
            "outcome": "not_started",
            "saved": "not_tested",
            "retired": "not_tested",
            "outside": "not_tested",
            "without_reference": "not_tested",
        }

    def record(kind, row):
        evidence[kind].append(fingerprint_rows(row))
        fixture.save()

    host = "allowed." + ip + ".nip.io"
    addresses = await asyncio.to_thread(socket.getaddrinfo, host, 8443, socket.AF_INET)
    if {address[4][0] for address in addresses} != {ip}:
        raise RuntimeError("credential origin DNS did not resolve to the owned origin")
    context = ssl.create_default_context(cafile=str(ca_file))
    offset = len(origin.events)

    async def reconcile(*, expected=None, concurrent=None):
        events = await asyncio.to_thread(origin_get, ip, "/__tls_events")
        evidence["origin_journal"] = events[offset:]
        fixture.save()
        return origin.advance(events, expected=expected, concurrent=concurrent)

    await reconcile(expected=[])
    for path in ("/provider/ok", "/outside"):
        control = await asyncio.to_thread(control_https, host, path, port=8443, context=context)
        expected = {
            "method": "GET",
            "path": path,
            "host": host + ":8443",
            "port": 8443,
            "authorization_sha256": None,
        }
        if control != expected:
            raise RuntimeError("owned TLS positive control mismatch")
        record("controls", control)
        await reconcile(expected=[control])

    with TokenIssuer(refresh_token=reauthorize) as issuer:
        profile = profile_type(issuer)
        if reauthorize and not before_expiry:
            profile.initial_ttl = 180
        profile.ip, profile.provider_host = ip, host
        cleanup = None
        try:
            await asyncio.to_thread(profile.prepare_workspace, fixture.client)
            evidence["provider_prepared"] = True
            policy = fixture_spec(fixture.client.image).policy
            rule = policy.network_policies["credential_control"]
            rule.name = "credential_control"
            rule.binaries.add(path="/usr/local/bin/python*")
            profile.endpoint(rule, host, "/**")
            sandbox = await fixture.acquire(policy=policy)
            authority = CredentialRecovery(fixture, profile, ip, record)
            cleanup = ProviderCleanup(sandbox, authority)
            interruption_owner = sandbox.owner
            receipt = await asyncio.to_thread(authority.provider, True)
            replacement = None
            current_target = None
            attached = True
            prefix = "/sandbox/recovery-" + uuid.uuid4().hex
            paths = {}
            guarded_mints = []

            async def execute(code):
                result = await sandbox.exec(
                    ["python", "-c", code], working_directory="/sandbox", timeout=15
                )
                if result.exit_code or result.stderr:
                    raise RuntimeError("credential recovery guest observation failed")
                return json.loads(result.stdout)

            async def capture(slot, *, allow_absent=False):
                paths[slot] = prefix + "-" + slot
                result = await execute(
                    reference_program(
                        profile.env_key, paths[slot], capture=True, allow_absent=allow_absent
                    )
                )
                if allow_absent and result == {"reference_sha256": hashlib.sha256(b"").hexdigest()}:
                    return None
                digest = result.get("reference_sha256", "")
                if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
                    raise RuntimeError("invalid reference fingerprint")
                evidence["references"][slot] = digest
                fixture.save()
                return digest

            async def mint(after=0, *, budget: float = 30):
                deadline = time.monotonic() + budget
                while time.monotonic() < deadline:
                    value = issuer.snapshot()
                    if value.get("generation", 0) <= after:
                        await asyncio.sleep(0.2)
                        continue
                    status = await asyncio.to_thread(profile.refresh_status, fixture.client)
                    expires = status.expiration_time.seconds + status.expiration_time.nanos / 1e9
                    if (
                        status.status == "refreshed"
                        and abs(expires - value["expires_at"]) < 2
                        and time.monotonic() <= deadline
                    ):
                        unexpired(value)
                        guarded_mints.append(value)
                        record("barriers", {"mint": value, **protobuf_evidence(status, "status")})
                        return value
                    await asyncio.sleep(0.2)
                raise RuntimeError("issuer and refresh status did not converge")

            async def attest(*, expired=False):
                if replacement is None:
                    await asyncio.to_thread(authority.current)
                else:
                    before, runtime, spec, boundary, accepted = replacement
                    if current_target is not None and attached:
                        read = await asyncio.to_thread(
                            authority.attest_current,
                            current_target,
                            before,
                            runtime,
                            spec,
                            accepted,
                            boundary=boundary,
                            expired=expired,
                        )
                        replacement[-1] = read.status
                    else:
                        replacement[-1] = await asyncio.to_thread(
                            authority.attest,
                            receipt,
                            attached,
                            before,
                            runtime,
                            spec,
                            accepted,
                            boundary=boundary,
                        )

            async def sample(
                row, slot, path, *, track_interruptions, concurrent=None
            ) -> tuple[dict, dict]:
                await reconcile(expected=[], concurrent=concurrent)
                target = path + "?case=" + uuid.uuid4().hex
                started_ns = time.monotonic_ns()
                started = time.time_ns()
                observed = await execute(
                    reference_program(
                        profile.env_key, paths.get(slot), url=f"https://{host}:8443{target}"
                    )
                )
                ended = time.time_ns()
                ended_ns = time.monotonic_ns()
                events = await reconcile(concurrent=concurrent)
                attempt = {
                    "observation": observed,
                    "origin_events": events,
                    "started_ns": started_ns,
                    "ended_ns": ended_ns,
                    "started_unix_ns": started,
                    "ended_unix_ns": ended,
                }
                row["attempts"].append(attempt)
                fixture.save()
                digest = evidence["references"][slot] if slot else hashlib.sha256(b"").hexdigest()
                if observed.get("reference_sha256") != digest:
                    raise RuntimeError("saved credential reference changed")
                for value in guarded_mints:
                    unexpired(value)
                request = {
                    "method": "GET",
                    "path": target,
                    "host": host + ":8443",
                    "port": 8443,
                    "authorization_sha256": "" if slot else None,
                }
                if (
                    track_interruptions
                    and not events
                    and observed["guest"] == {"error": "RemoteDisconnected", "errno": None}
                ):
                    attempt["generation_interruptions"] = await asyncio.to_thread(
                        generation_interruption, interruption_owner, host, started, ended
                    )
                    fixture.save()
                return attempt, request

            async def check(
                label, slot, expected, *, path="/provider/ok", converge=False, expired=False
            ):
                row = {"case": label, "attempts": [], "passed": False}
                evidence["cases"].append(row)
                fixture.save()
                deadline = time.monotonic() + 30
                while True:
                    for value in guarded_mints:
                        unexpired(value)
                    await attest(expired=expired)
                    attempt, request = await sample(row, slot, path, track_interruptions=converge)
                    attempt["matched"] = False
                    if len(attempt.get("generation_interruptions", [])) == 1:
                        actual = "generation_interruption"
                    else:
                        actual = classify(
                            attempt["observation"]["guest"],
                            attempt["origin_events"],
                            request,
                            issuer.journal(),
                        )
                    attempt["result"] = actual
                    # Two advancing post-traffic reports exclude a cached pre-traffic receipt.
                    await attest(expired=expired)
                    await attest(expired=expired)
                    timely = time.monotonic() <= deadline
                    attempt["matched"] = actual in expected and timely
                    row["passed"] = attempt["matched"]
                    fixture.save()
                    if row["passed"]:
                        return actual
                    if not converge or not timely:
                        raise RuntimeError("credential recovery case failed: " + label)
                    await asyncio.sleep(0.2)

            def replacement_owner(runtime):
                return {
                    "sandbox_id": sandbox.owner["sandbox_id"],
                    "containers": [
                        container["Id"]
                        for container in runtime["containers"]
                        if container["Labels"].get("openshell.ai/isolation-role") == "supervisor"
                    ],
                }

            initial = await mint()
            if reauthorize:
                client = fixture.client
                await capture("saved")
                await check("saved_before_rejection", "saved", [initial["authorization_sha256"]])
                failed, status = await reject_grant(client, profile, initial, record=record)
                failure = protobuf_evidence(status, "status")
                before, runtime, spec, boundary, accepted, restart = await asyncio.to_thread(
                    authority.replace, gateway, receipt, failed_refresh=failure
                )
                interruption_owner = replacement_owner(runtime)
                if accepted is None or accepted.receipt.desired != before.receipt.desired:
                    raise RuntimeError("rejected grant target unconfirmed after restart")
                replacement = [before, runtime, spec, boundary, accepted]
                current_target = accepted.receipt.desired
                retained = await asyncio.to_thread(profile.refresh_status, client)
                journal = issuer.journal()
                require_reauthorization(client, retained, journal, initial)
                observed = protobuf_evidence(retained, "status")
                if journal != failed or observed != failure:
                    raise RuntimeError("rejected grant status changed across restart")
                record("barriers", {"retained_rejection": observed, "observed_at": time.time()})
                await check("saved_after_restart", "saved", [initial["authorization_sha256"]])

                async def expiry_check(label, mint=None, *, expected=None, source="original"):
                    if mint is not None:
                        await check(label, "saved", [mint["authorization_sha256"]])
                    elif source == "none":
                        await check(label, None, ["anonymous"], expired=True)
                    else:
                        guarded_mints.remove(initial)
                        await check(label, "saved", [expected], expired=True)

                gateway_expiry = grant_expiry(initial, retained) if before_expiry else None
                if gateway_expiry is not None:
                    unexpired(initial)
                else:
                    # Leave room for advancing runtime reports and the 35-second expiry guard.
                    await observe_grant_expiry(
                        client,
                        profile,
                        initial,
                        failed,
                        retained,
                        check=expiry_check,
                        record=record,
                        lead_seconds=65,
                    )
                window = {} if before_expiry else None

                async def replace_grant(on_ready):
                    nonlocal current_target
                    if issuer.journal() != failed:
                        raise RuntimeError("unexpected issuer request before grant replacement")
                    fresh = await replace_rejected_grant(
                        client, profile, initial, failed, minted=mint, record=record, window=window
                    )
                    if window is not None:
                        # Keep fixture writes on the sampling thread while status polling runs.
                        records = []
                        observer = CredentialRecovery(
                            fixture, profile, ip, lambda kind, row: records.append((kind, row))
                        )
                        try:
                            (
                                current_target,
                                replacement[-1],
                                window["ready"],
                            ) = await asyncio.to_thread(
                                observer.confirm_reauthorization, current_target, replacement
                            )
                            unexpired(initial)
                            await on_ready(window["ready"])
                        finally:
                            for kind, row in records:
                                evidence[kind].append(fingerprint_rows(row))
                            fixture.save()
                    return fresh

                if window is None:
                    fresh = await replace_grant(None)
                    current_target = await asyncio.to_thread(
                        authority.refresh_target, current_target
                    )
                else:
                    evidence["reauthorization_window"] = window
                    transport = evidence["reauthorization_transport"] = {}
                    early = evidence["idle_at_ready"] = {}
                    passive = evidence["idle_close"] = {}
                    saved = (
                        sandbox,
                        profile.env_key,
                        paths["saved"],
                        evidence["references"]["saved"],
                    )
                    async with (
                        saved_guest(*saved, transport) as guest,
                        saved_guest(*saved, early) as probe,
                        saved_guest(*saved, passive) as watcher,
                    ):
                        watch = IdleTLS(
                            watcher,
                            initial,
                            host,
                            passive,
                            source="original",
                            endpoint="/provider/ok",
                        )
                        unexpired(initial)
                        passive["watch_dispatched_ns"] = time.monotonic_ns()
                        await watch.prime(reconcile, watch=True)
                        if not passive["idle_guest"]["guest"]["kept_open"]:
                            raise RuntimeError("no passive TLS socket before reauthorization")
                        idle = ReadyReuse(probe, initial, host, early)
                        unexpired(initial)
                        await idle.prime(reconcile)
                        if not early["idle_guest"]["guest"]["kept_open"]:
                            raise RuntimeError("no idle TLS socket before reauthorization")
                        async with held_transport(
                            guest,
                            initial,
                            ip,
                            host,
                            reconcile,
                            transport,
                            source="original",
                            endpoint="/provider/ok",
                        ):
                            if not transport["idle_guest"]["guest"]["kept_open"]:
                                raise RuntimeError("no idle TLS socket before reauthorization")
                            fresh = await measure_grant_cutover(
                                window,
                                initial,
                                lambda: replace_grant(idle.at_ready),
                                partial(sample, concurrent=idle.separate),
                                fixture.save,
                            )
                            await reconcile(expected=[], concurrent=idle.separate)
                            idle.classify(idle.arrivals)
                            early["complete"] = True
                            transport["ready_confirmed_ns"] = window["ready"]["confirmed_ns"]
                            transport["ready_status_sha256"] = window["ready"]["status_sha256"]
                            unexpired(initial)
                        await collect_idle_close(watcher, passive, window)
                        unexpired(initial)
                    await reconcile(expected=[])
                await attest()
                if await capture("replacement") == evidence["references"]["saved"]:
                    raise RuntimeError("reauthorization reused the saved reference")
                if before_expiry:
                    await check(
                        "saved_refused_before_delivery", "saved", ["credential_unavailable"]
                    )
                await check(
                    "replacement_grant_reaches_origin",
                    "replacement",
                    [fresh["authorization_sha256"]],
                )
                await check(
                    "replacement_grant_confined_to_profile",
                    "replacement",
                    ["credential_endpoint_mismatch"],
                    path="/outside",
                )
                if before_expiry:
                    await check("anonymous_after_reauthorization", None, ["anonymous"])
                    await check("saved_refused_after_delivery", "saved", ["credential_unavailable"])
                else:
                    await check(
                        "expired_after_reauthorization", "saved", ["credential_unavailable"]
                    )
                await reconcile(expected=[])
                if issuer.journal() != [*failed, fresh]:
                    raise RuntimeError("unexpected issuer request after reauthorization")
                if gateway_expiry is not None:
                    earlier = min(gateway_expiry, initial["expires_at"])
                    confirmed_at = time.time()
                    unexpired({"expires_at": earlier}, now=confirmed_at)
                    record(
                        "barriers",
                        {
                            "issuer_expires_at": initial["expires_at"],
                            "gateway_expires_at": gateway_expiry,
                            "refusal_confirmed_at": confirmed_at,
                            "remaining_seconds": earlier - confirmed_at,
                        },
                    )
                restart["completed"] = True
                evidence["characterization_completed"] = True
                record("restarts", dict(restart))
                return

            await capture("retired")
            await check("initial_reference", "retired", [initial["authorization_sha256"]])
            await asyncio.to_thread(profile.configure_refresh, fixture.client)
            await asyncio.to_thread(profile.rotate, fixture.client)
            current = await mint(initial["generation"])
            await check(
                "reconfiguration_retires_old_reference",
                "retired",
                ["credential_unavailable"],
                converge=True,
            )
            await capture("saved")
            if evidence["references"]["saved"] == evidence["references"]["retired"]:
                raise RuntimeError("reconfiguration did not change reference epoch")
            await check(
                "saved_reference_before_restart",
                "saved",
                [current["authorization_sha256"]],
                converge=True,
            )

            expected_events = [initial, current]
            window = {}

            def start_window():
                evidence["worker_refresh"] = window
                window.update(
                    {
                        "started_at": time.time(),
                        "wait_budget_seconds": 180,
                        "previous_generation": current["generation"],
                    }
                )
                fixture.save()

            async def fail_refresh():
                issuer.configure(mode="temporarily_unavailable", ttl=profile.initial_ttl)
                schedule = await wait_for_retry_schedule(
                    issuer, profile, fixture.client, expected_events, window
                )
                expected_events.append(schedule["retryable_failure"])
                record("barriers", schedule)
                return schedule

            def restore_issuer(schedule):
                issuer.configure(ttl=profile.initial_ttl)
                window["issuer_restored_at"] = time.time()
                window["retry_budget_seconds"] = 135
                deadline = time.monotonic() + window["retry_budget_seconds"]
                fixture.save()
                return max(window["issuer_restored_at"], schedule["retry_at"]), deadline

            receipt = await asyncio.to_thread(authority.provider, True)
            schedule = None
            retry_window = None
            if pending:
                start_window()
                schedule = await fail_refresh()
            before, runtime, spec, boundary, accepted, restart = await asyncio.to_thread(
                authority.replace, gateway, receipt, failed_refresh=schedule
            )
            interruption_owner = replacement_owner(runtime)
            if worker_refresh:
                if accepted is None or accepted.receipt.desired != before.receipt.desired:
                    raise RuntimeError("original provider target unconfirmed before worker refresh")
                replacement = [before, runtime, spec, boundary, accepted]
                current_target = accepted.receipt.desired
                if schedule is not None:
                    status = await asyncio.to_thread(profile.refresh_status, fixture.client)
                    retained = protobuf_evidence(status, "status")
                    observed_at = time.time()
                    if (
                        retained["status_sha256"] != schedule["status_sha256"]
                        or observed_at >= schedule["retry_at"]
                        or issuer.journal() != expected_events
                    ):
                        raise RuntimeError("original pending retry unconfirmed after restart")
                    window["pending_confirmed_at"] = observed_at
                    record("barriers", {"retained_retry": retained})
                    retry_window = restore_issuer(schedule)
                await check(
                    "saved_before_worker_refresh", "saved", [current["authorization_sha256"]]
                )
                await check("retired_before_worker_refresh", "retired", ["credential_unavailable"])
                if issuer.journal() != expected_events:
                    raise RuntimeError("issuer changed before the replacement baseline")
                if not pending:
                    start_window()
                if post_restart_failure:
                    schedule = await fail_refresh()
                    current_target = await asyncio.to_thread(
                        authority.refresh_target, current_target, failed=True
                    )
                    await check(
                        "saved_during_worker_failure", "saved", [current["authorization_sha256"]]
                    )
                    await check(
                        "retired_during_worker_failure", "retired", ["credential_unavailable"]
                    )
                    if issuer.journal() != expected_events:
                        raise RuntimeError("issuer changed during worker failure checks")
                    retry_window = restore_issuer(schedule)
                if retry_window is None:
                    earliest = window["started_at"]
                    budget = window["wait_budget_seconds"]
                else:
                    earliest, retry_deadline = retry_window
                    budget = retry_deadline - time.monotonic()
                worker = await mint(current["generation"], budget=budget)
                expected_events.append(worker)
                mints = [initial, current, worker]
                if (
                    worker["at"] < earliest
                    or worker["generation"] != current["generation"] + 1
                    or issuer.journal() != expected_events
                    or len({event["authorization_sha256"] for event in mints}) != 3
                    or any(event["grant_number"] != 1 for event in mints)
                ):
                    raise RuntimeError("unexpected issuer history during restart worker refresh")
                window.update(generation=worker["generation"], minted_at=worker["at"])
                current_target = await asyncio.to_thread(authority.refresh_target, current_target)
                await check("saved_after_worker_refresh", "saved", [worker["authorization_sha256"]])
                await check("retired_after_worker_refresh", "retired", ["credential_unavailable"])
                await reconcile(expected=[])
                if issuer.journal() != expected_events:
                    raise RuntimeError("issuer changed during worker delivery checks")
                restart["completed"] = True
                evidence["characterization_completed"] = True
                record("restarts", dict(restart))
                return

            guest = evidence["pre_restoration_guest"]
            if accepted is None:
                guest["outcome"] = "readiness_unconfirmed"
            elif accepted.receipt.desired != before.receipt.desired:
                guest["outcome"] = "target_changed"
            else:
                replacement = [before, runtime, spec, boundary, accepted]
                current_target = accepted.receipt.desired
                active = await mint()
                bearer = active["authorization_sha256"]
                saved = await check(
                    "saved_reference_before_restoration",
                    "saved",
                    [bearer, "credential_unavailable"],
                )
                guest["saved"] = "delivered" if saved == bearer else saved
                guest["retired"] = await check(
                    "retired_reference_before_restoration", "retired", ["credential_unavailable"]
                )
                refusals = ["credential_endpoint_mismatch"]
                if saved == "credential_unavailable":
                    refusals.append("credential_unavailable")
                guest["outside"] = await check(
                    "saved_reference_outside_before_restoration", "saved", refusals, path="/outside"
                )
                guest["without_reference"] = await check(
                    "no_implicit_credential_before_restoration", None, ["anonymous"]
                )
                await attest()
                if await capture("pre_restoration", allow_absent=True) is None:
                    await attest()
                    guest["outcome"] = "no_launch_reference"
                else:
                    result = await check(
                        "launch_reference_before_restoration",
                        "pre_restoration",
                        [bearer, "credential_unavailable", "credential_endpoint_mismatch"],
                    )
                    guest["outcome"] = "delivered" if result == bearer else result
                if issuer.journal()[-1:] != [active]:
                    raise RuntimeError("issuer changed during pre-restoration observations")
            fixture.save()
            receipt, spec, accepted = await asyncio.to_thread(
                authority.restore, receipt, before, runtime, spec, boundary, restart
            )
            replacement = [before, runtime, spec, boundary, accepted]
            current_target = None
            recovered = await mint()
            await check(
                "saved_reference_after_restoration",
                "saved",
                [recovered["authorization_sha256"], "credential_unavailable"],
            )
            await check(
                "retired_reference_after_restoration", "retired", ["credential_unavailable"]
            )
            await capture("replacement")
            await check(
                "replacement_reference_reaches_origin",
                "replacement",
                [recovered["authorization_sha256"]],
                converge=True,
            )
            await check(
                "replacement_reference_confined",
                "replacement",
                ["credential_endpoint_mismatch"],
                path="/outside",
            )
            await check("no_implicit_credential", None, ["anonymous"])
            await asyncio.to_thread(profile.rotate, fixture.client)
            rotated = await mint(recovered["generation"])
            current_target = await asyncio.to_thread(authority.refresh_target, receipt.desired)
            await check(
                "rotation_after_recovery",
                "replacement",
                [rotated["authorization_sha256"]],
                converge=True,
            )
            receipt = await cleanup.measured_detach(rotated)
            attached = False
            replacement[2] = authority.current().spec.SerializeToString(deterministic=True).hex()
            await check("detached_saved_reference", "saved", ["credential_unavailable"])
            await check("detached_replacement_reference", "replacement", ["credential_unavailable"])
            await check("detached_base_route", None, ["anonymous"])
            await cleanup.confirm_cutover()
            await reconcile(expected=[])
            evidence["characterization_completed"] = True
            fixture.save()
        finally:
            try:
                if cleanup is not None:
                    await cleanup.dispose()
                else:
                    for owner in fixture.owners:
                        await fixture.dispose(owner)
            finally:
                try:
                    await asyncio.to_thread(profile.cleanup_workspace, fixture.client)
                    evidence["provider_and_profile_cleanup_verified"] = (
                        evidence.get("provider_prepared") is True
                    )
                finally:
                    evidence["issuer_events"] = issuer.journal()
                    fixture.save()
