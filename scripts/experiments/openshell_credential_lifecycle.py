"""Measure synthetic OAuth references in one continuous guest over owned, verified HTTPS."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import socket
import ssl
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from inspect import getsource
from typing import Any, NamedTuple

from openshell_allocation_probe import Client
from openshell_composition_probe import CompositionProfile, receipt_installed
from openshell_credential_transport import GuestHTTPS, measure_transport
from openshell_credentials_probe import credential_observation
from openshell_egress_probe import origin_get
from openshell_https_probe import control_https
from openshell_owned_probe import fixture_spec, snapshot
from openshell_refresh_probe import RefreshProfile, TokenIssuer
from openshell_restart_probe import authority_identity
from openshell_sftp_probe import native_sftp
from openshell_transition_probe import Transitions, runtime_continuity

PROFILE_EDIT_PATHS = ("/provider/first", "/provider/second")


def guest_program(directory, env_key, *, saved_path=None):
    """Keep one opaque reference in memory while the controller issues bounded commands."""
    return f"""
import hashlib, http.client, json, os, ssl, time, uuid, urllib.request, urllib.error
from urllib.parse import urlsplit
from pathlib import Path
{getsource(GuestHTTPS)}
transport = GuestHTTPS()
directory = Path({directory!r})
directory.mkdir(exist_ok=True)
saved_path = {saved_path!r}
original = Path(saved_path).read_text() if saved_path is not None else os.environ.get({env_key!r}, '')
if not original.startswith('openshell:resolve:'):
    raise RuntimeError('missing opaque guest reference')
identity = {{'pid': os.getpid(), 'nonce': uuid.uuid4().hex,
            'start': Path('/proc/self/stat').read_text().rsplit(')', 1)[1].split()[19]}}
def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()
def emit(name, value):
    temporary = directory / (name + '.tmp')
    temporary.write_text(json.dumps(value))
    temporary.replace(directory / name)
emit('ready.json', {{'identity': identity, 'reference_sha256': digest(original)}})
deadline = time.monotonic() + 600
sequence = 1
closure = None
while sequence <= 256 and time.monotonic() < deadline:
    try:
        command = json.loads((directory / f'command-{{sequence}}.json').read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        time.sleep(0.05)
        continue
    if command['sequence'] != sequence:
        raise RuntimeError('command sequence mismatch')
    if command['operation'] == 'stop':
        break
    token = original if command['source'] == 'original' else (
        (directory / (command['source'] + '-reference')).read_text()
        if command['source'] in ('current', 'edited') else '')
    if token and not token.startswith('openshell:resolve:'):
        raise RuntimeError('expected opaque credential reference')
    headers = {{'Authorization': 'Bearer ' + token}} if token else {{}}
    try:
        if command['operation'] == 'watch':
            observed = transport.get('prime', command['url'], headers)
        elif command['operation'] == 'collect':
            if closure is None:
                raise RuntimeError('missing passive TLS observation')
            observed, closure = closure, None
        elif command['operation'] in ('prime', 'hold', 'reuse'):
            observed = transport.get(command['operation'], command['url'], headers)
        else:
            with urllib.request.urlopen(urllib.request.Request(command['url'], headers=headers), timeout=5) as response:
                observed = {{'status': response.status, 'body': response.read(4096).decode()}}
    except urllib.error.HTTPError as exc:
        observed = {{'status': exc.code, 'body': exc.read(4096).decode()}}
    except Exception as exc:
        observed = {{'error': type(exc).__name__, 'errno': getattr(getattr(exc, 'reason', exc), 'errno', None)}}
    result = {{'identity': identity, 'sequence': sequence,
              'reference_sha256': digest(token), 'guest': observed}}
    if command['operation'] == 'reuse':
        result['guest_request_started_ns'] = transport.request_started_ns
    emit(f'result-{{sequence}}.json', result)
    sequence += 1
    if command['operation'] == 'watch' and observed.get('kept_open'):
        try:
            closure = transport.observe_close((directory / f'command-{{sequence}}.json').exists)
        except Exception as exc:
            closure = {{'error': type(exc).__name__}}
else:
    raise RuntimeError('guest control budget exhausted')
"""


def continuous_result(ready, result, sequence, reference):
    """Reject replacement processes, replayed results and silently refreshed launch references."""
    identity = ready.get("identity", {})
    return (
        isinstance(identity.get("pid"), int)
        and identity["pid"] > 0
        and bool(identity.get("start"))
        and bool(identity.get("nonce"))
        and result.get("identity") == identity
        and result.get("sequence") == sequence
        and result.get("reference_sha256") == reference
    )


def journal_delta(before, after):
    """A lost origin journal cannot prove absence of a credential-bearing request."""
    if after[: len(before)] != before:
        raise RuntimeError("TLS origin journal continuity lost")
    return after[len(before) :]


class OriginJournal:
    """Account for every origin event across controls, traffic and idle measurement intervals."""

    def __init__(self):
        self.events = []

    def advance(self, snapshot, *, expected=None, concurrent=None):
        events = journal_delta(self.events, snapshot)
        if concurrent is not None:
            events = concurrent(events)
        if expected is not None and events != expected:
            raise RuntimeError("unattributed TLS origin traffic between observations")
        self.events = snapshot
        return events


class CredentialCutover:
    """Bind fresh HTTPS refusal and its anonymous control to one installed detach."""

    def __init__(self, transitions, mint):
        self.transitions = transitions
        self.mint = mint
        self.confirmed_sequence = None

    def checked_target(self):
        client, profile = self.transitions.client, self.transitions.profile
        _, stored = profile.checked_profile(client)
        provider = client.rpc(
            "GetProvider",
            client.pb.GetProviderRequest(name=profile.provider, workspace_scope=client.scope),
        ).provider
        if (
            not profile.provider_id
            or provider.metadata.id != profile.provider_id
            or not provider.metadata.resource_version
            or provider.type != profile.profile_id
            or provider.profile_workspace != client.scope.workspace
        ):
            raise RuntimeError("credential cutover provider identity mismatch")
        return stored, provider.metadata.resource_version

    def submit(self):
        transitions = self.transitions
        unexpired(self.mint)
        self.target = self.checked_target()
        before = transitions.current()
        version = before.metadata.resource_version
        epoch = before.spec.provider_attachment_epoch
        if (
            not version
            or not epoch
            or list(before.spec.providers) != [transitions.profile.provider]
        ):
            raise RuntimeError("expected one owned HTTPS provider before detach")
        response, acknowledged = transitions.submit_timed(
            *transitions.provider_request(version, False)
        )
        receipt = response.receipt
        target = receipt.desired
        if (
            not response.detached
            or response.sandbox.metadata.id != transitions.identity
            or response.sandbox.spec.providers
            or not receipt.mutation_id
            or not target.attachment_epoch
            or target.attachment_epoch == epoch
            or target.attachment_epoch != response.sandbox.spec.provider_attachment_epoch
            or target.provider_resource_version
            or not target.provider_env_revision
            or not target.config_revision
            or not target.policy_hash
        ):
            raise RuntimeError("detach did not establish a new absent-provider target")
        self.receipt = receipt
        return response, acknowledged

    def require_revoked(self, status):
        pb = self.transitions.client.pb
        receipt = self.receipt
        operation = status.operation
        if (
            not receipt_installed(status, receipt, pb.PROVIDER_READINESS_STATE_REVOKED)
            or status.reason
            or status.observed.reason
            or not status.network_instance_id
            or not status.observed.sequence
            or operation.operation_id != receipt.receipt_id
            or operation.sandbox_id != receipt.desired.sandbox_id
            or operation.component != pb.CONFIG_COMPONENT_PROVIDER_ENVIRONMENT
            or operation.target_revision.provider_target != receipt.desired
            or operation.state != pb.CONFIG_UPDATE_OPERATION_STATE_APPLIED
            or operation.outcome != pb.CONFIG_APPLY_OUTCOME_APPLIED
            or operation.sanitized_error
            or not operation.HasField("completed_time")
        ):
            raise RuntimeError("incomplete or conflicting installed detach evidence")

    def install(self):
        status, observed = self.transitions.poll_provider(self.receipt, False)
        self.require_revoked(status)
        self.installed = status
        return status, observed

    def fresh_revocation(self, previous):
        """Require a report newer than the first read after both guest controls."""
        transitions = self.transitions
        baseline = None
        deadline = time.monotonic() + 15
        while True:
            unexpired(self.mint)
            current = transitions.current()
            if (
                current.spec.providers
                or current.spec.provider_attachment_epoch != self.receipt.desired.attachment_epoch
            ):
                raise RuntimeError("detached provider target changed during cutover")
            status = transitions.provider_status(self.receipt)
            self.require_revoked(status)
            sequence = status.observed.sequence
            if (
                authority_identity(status) != authority_identity(self.installed)
                or sequence < previous
            ):
                raise RuntimeError("detach authority changed or report sequence regressed")
            if time.monotonic() >= deadline:
                raise RuntimeError("fresh detach report unconfirmed")
            if baseline is not None and sequence > baseline:
                return status, baseline
            baseline = previous = sequence
            time.sleep(0.1)

    def confirm(self):
        transitions = self.transitions
        status, baseline = self.fresh_revocation(self.installed.observed.sequence)
        if (
            self.checked_target() != self.target
            or transitions.profile.token_issuer.snapshot() != self.mint
        ):
            raise RuntimeError("credential profile or mint changed during cutover")
        unexpired(self.mint)
        transitions.record(
            "barriers",
            {
                "credential_cutover": {
                    **protobuf_evidence(self.receipt, "receipt"),
                    **protobuf_evidence(status, "status"),
                    "generation": self.mint["generation"],
                    "installed_sequence": self.installed.observed.sequence,
                    "after_controls_sequence": baseline,
                    "confirmed_sequence": status.observed.sequence,
                },
            },
        )
        self.confirmed_sequence = status.observed.sequence


class ProviderCleanup:
    """Share one detach-before-delete operation between exec failure and experiment cleanup."""

    def __init__(self, sandbox, transitions):
        self.delete = sandbox.dispose
        self.transitions = transitions
        self.cutover = None
        self.detachment = None
        self.disposal = None
        sandbox.dispose = self.dispose

    async def detach(self):
        if self.detachment is None:
            self.detachment = asyncio.create_task(
                asyncio.to_thread(self.transitions.provider, False)
            )
        return await asyncio.shield(self.detachment)

    async def measured_detach(self, mint):
        await self.begin_window({}, mint)
        return await self.detach()

    async def begin_window(self, window, mint):
        """Return at acknowledgement while cleanup still waits for the same installed receipt."""
        if self.detachment is not None:
            raise RuntimeError("cleanup detach already started")
        transitions = self.transitions

        cutover = CredentialCutover(transitions, mint)
        self.cutover = cutover

        async def finish():
            response, acknowledged = await submission
            receipt = response.receipt
            status, observed = await asyncio.to_thread(cutover.install)
            window.update(revoked_observed_ns=observed, ack_to_revoked_ns=observed - acknowledged)
            transitions.record_provider(status, observed)
            return receipt

        submission = asyncio.create_task(asyncio.to_thread(cutover.submit))
        self.detachment = asyncio.create_task(finish())
        response, acknowledged = await asyncio.shield(submission)
        window.update(receipt_id=response.receipt.receipt_id, acknowledged_ns=acknowledged)
        return self.detachment

    async def confirm_cutover(self):
        if self.cutover is None:
            raise RuntimeError("no measured detach to confirm")
        await asyncio.to_thread(self.cutover.confirm)

    async def reattach(self):
        if self.cutover is None or self.cutover.confirmed_sequence is None:
            raise RuntimeError("reattachment requires a confirmed detach")
        self.cutover = None
        self.detachment = None
        await asyncio.to_thread(self.transitions.provider, True)

    async def dispose(self):
        async def ordered():
            try:
                await self.detach()
            finally:
                await self.delete()

        if self.disposal is None:
            self.disposal = asyncio.create_task(ordered())
        await asyncio.shield(self.disposal)


def unexpired(mint, *, now=None):
    """Leave a full observation budget before expiry when attributing revocation."""
    if mint.get("expires_at", 0) <= (time.time() if now is None else now) + 35:
        raise RuntimeError("revocation observation is too close to token expiry")


def credential_window_outcome(attempt, request):
    """Distinguish origin delivery, explicit credential refusal and an interrupted request."""
    observed = attempt["observation"]["guest"]
    events = attempt["origin_events"]
    if credential_observation(observed, events, 200, request):
        return "delivered"
    if credential_observation(observed, events, "credential_unavailable", request):
        return "refused"
    if observed == {"error": "RemoteDisconnected", "errno": None}:
        if events == [request]:
            return "delivered_before_disconnect"
        if not events and len(attempt["generation_interruptions"]) == 1:
            return "generation_interruption"
    raise RuntimeError("unattributed credential window traffic")


async def measure_detach_window(cleanup, window, sample, mint, save):
    """Bracket fresh HTTPS attempts with controller timestamps and an independent status poll."""
    attempts = window["attempts"] = []
    unexpired(mint)
    installation = await cleanup.begin_window(window, mint)
    acknowledged = window["acknowledged_ns"]
    try:
        while not installation.done() and len(attempts) < 48:
            attempt, request = await sample()
            attempts.append(attempt)
            attempt["outcome"] = credential_window_outcome(attempt, request)
            save()
            await asyncio.wait({installation}, timeout=0.2)
    finally:
        await cleanup.detach()
    unexpired(mint)
    revoked = window["revoked_observed_ns"]
    window.update(last_delivery_start_after_ack_ns=None, first_refusal_after_ack_ns=None)
    for attempt in attempts:
        start, end = attempt["started_ns"], attempt["guest_returned_ns"]
        if end <= revoked:
            attempt["interval"] = "before_observed_revocation"
        elif start < revoked:
            attempt["interval"] = "overlaps_observed_revocation"
        else:
            attempt["interval"] = "after_observed_revocation"
            if attempt["outcome"] != "refused":
                raise RuntimeError("expected credential refusal after observed revocation")
        if attempt["origin_events"]:
            window["last_delivery_start_after_ack_ns"] = start - acknowledged
        if attempt["outcome"] == "refused" and window["first_refusal_after_ack_ns"] is None:
            window["first_refusal_after_ack_ns"] = end - acknowledged
    post, request = await sample()
    window["post_revocation"] = post
    post["outcome"] = credential_window_outcome(post, request)
    if post["outcome"] != "refused":
        raise RuntimeError("expected credential refusal after observed revocation")
    if window["first_refusal_after_ack_ns"] is None:
        window["first_refusal_after_ack_ns"] = post["guest_returned_ns"] - acknowledged
    save()


def protobuf_evidence(message, label):
    """Retain payload identity and size without retaining serialized field values."""
    payload = message.SerializeToString()
    return {label + "_sha256": hashlib.sha256(payload).hexdigest(), label + "_size": len(payload)}


class ProviderStatusRead(NamedTuple):
    """Keep the response and its monotonic RPC interval together across polling retries."""

    status: Any
    request_started_ns: int
    response_received_ns: int


def read_provider_status(client, name, identity, profile):
    """Time the owned provider status RPC independently of request construction and validation."""
    request = client.pb.GetSandboxProviderStatusRequest(
        sandbox=name, provider=profile.provider, workspace_scope=client.scope
    )
    started = time.monotonic_ns()
    response = client.rpc("GetSandboxProviderStatus", request)
    received = time.monotonic_ns()
    status = response.status
    receipt = status.receipt
    if (receipt.workspace, receipt.provider) != (client.scope.workspace, profile.provider) or (
        receipt.desired.sandbox_id,
        receipt.desired.sandbox,
        receipt.desired.provider_id,
    ) != (identity, name, profile.provider_id):
        raise RuntimeError("current credential authority identity mismatch")
    return ProviderStatusRead(status, started, received)


def session_sample(client, owner, profile):
    """Record the gateway's connection identity and explicit reason for the owned provider."""
    status = read_provider_status(client, owner["name"], owner["sandbox_id"], profile).status
    if (
        not status.receipt.receipt_id
        or status.receipt.kind != client.pb.PROVIDER_MUTATION_KIND_OBSERVE
    ):
        raise RuntimeError("missing supervisor session observation receipt")
    return {
        "time_unix_ns": time.time_ns(),
        "session": status.observed.session_id,
        "process": status.observed.process_instance_id,
        "network": status.network_instance_id,
        "sequence": status.observed.sequence,
        "installed": receipt_installed(
            status, status.receipt, client.pb.PROVIDER_READINESS_STATE_READY
        ),
        "reason": client.pb.ProviderReadinessReason.Name(status.reason),
    }


def session_outcome(before, after):
    """Identify a disconnected session followed by fresh installation reports after guest traffic."""
    first, last = before[0], before[-1]
    if not all(
        s["installed"]
        and all(s[k] for k in ("session", "network", "process"))
        and s["sequence"] > 0
        for s in (first, last, *after)
    ):
        return "installation_unconfirmed"
    if any(s[k] != first[k] for s in (last, *after) for k in ("process", "network")):
        return "runtime_identity_changed"
    pre_request_max = max(s["sequence"] for s in before if s["session"] == last["session"])
    sequence = last["sequence"]
    advances = 0
    for report in after:
        if report["session"] != last["session"] or report["sequence"] < sequence:
            return "session_changed_around_guest_request"
        if report["sequence"] > max(pre_request_max, sequence):
            advances += 1
        sequence = report["sequence"]
    disconnected = "PROVIDER_READINESS_REASON_SUPERVISOR_DISCONNECTED"
    gap = [
        i
        for i, s in enumerate(before[1:-1], 1)
        if s["reason"] == disconnected and not s["installed"]
    ]
    installed_sessions = {s["session"] for s in before if s["installed"]}
    if first["session"] == last["session"]:
        if len(installed_sessions) > 1:
            return "multiple_sessions_observed"
        return "disconnect_without_new_session" if gap else "no_disconnect_observed"
    if not gap:
        return "session_changed_without_observed_disconnect"
    if (
        any(s["installed"] and s["session"] != first["session"] for s in before[: gap[0]])
        or any(s["installed"] for s in before[gap[0] : gap[-1]])
        or any(s["installed"] and s["session"] != last["session"] for s in before[gap[-1] :])
        or any(
            s["installed"] and (s["network"], s["process"]) != (first["network"], first["process"])
            for s in before
        )
    ):
        return "multiple_sessions_observed"
    # The first advance read after traffic may already have been cached when the request began.
    return "reconnected" if advances >= 2 else "fresh_report_unconfirmed"


def observe_session_after_request(client, owner, profile, before, after):
    """Allow up to fifteen seconds for two new post-request reports on a reconnect candidate."""
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        after.append(session_sample(client, owner, profile))
        remaining = deadline - time.monotonic()
        if remaining < 0:
            return "post_request_window_elapsed"
        outcome = session_outcome(before, after)
        if outcome != "fresh_report_unconfirmed":
            return outcome
        time.sleep(min(1, remaining))
    return "fresh_report_unconfirmed"


def propagation_observation(observed, events, request, minted):
    """Only an attributed earlier token or an explicit credential refusal may converge later."""
    return credential_observation(observed, events, "credential_unavailable", request) or any(
        credential_observation(
            observed,
            events,
            200,
            {**request, "authorization_sha256": event["authorization_sha256"]},
        )
        for event in minted
        if event.get("mode") == "ok"
    )


def credential_failure_details(attempt, request, issuer_events):
    """Correlate the guest and origin without copying response text or credentials to CI."""
    observed = attempt["observation"]
    guest = observed["guest"]
    events = attempt["origin_events"]

    def summarize(event):
        if not isinstance(event, dict) or "authorization_sha256" not in event:
            return {"target_matches": False, "generation": "missing"}
        digest = event["authorization_sha256"]
        generations = [
            mint["generation"]
            for mint in issuer_events
            if mint["mode"] == "ok" and mint["authorization_sha256"] == digest
        ]
        if digest is None:
            generation = "anonymous"
        elif len(generations) == 1:
            generation = generations[0]
        else:
            generation = "ambiguous" if generations else "unknown"
        return {
            "target_matches": event == {**request, "authorization_sha256": digest},
            "generation": generation,
        }

    result = {
        "sequence": observed.get("sequence"),
        "latest_minted_generation": next(
            (event["generation"] for event in reversed(issuer_events) if event["mode"] == "ok"),
            None,
        ),
        "started_unix_ns": attempt["started_unix_ns"],
        "ended_unix_ns": attempt["ended_unix_ns"],
        "relay_closures": len(attempt["generation_interruptions"]),
        "origin_count": len(events),
        "origin": [summarize(event) for event in events[:4]],
    }
    if "error" in guest:
        known = (
            "RemoteDisconnected",
            "URLError",
            "ConnectionResetError",
            "ConnectionAbortedError",
            "BrokenPipeError",
            "TimeoutError",
            "IncompleteRead",
            "BadStatusLine",
            "SSLError",
            "SSLEOFError",
            "SSLCertVerificationError",
            "UnicodeDecodeError",
        )
        result["transport_error"] = guest["error"] if guest["error"] in known else "other"
        result["errno"] = guest.get("errno") if type(guest.get("errno")) is int else None
        return result
    result["status"] = guest.get("status") if type(guest.get("status")) is int else None
    body = guest.get("body", "")
    if not isinstance(body, str):
        result["response"] = "invalid_body"
        return result
    result["body_sha256"] = hashlib.sha256(body.encode(errors="surrogatepass")).hexdigest()
    try:
        echo = json.loads(body)
    except (ValueError, RecursionError):
        result["response"] = "invalid_json"
    else:
        if isinstance(echo, dict) and "authorization_sha256" in echo:
            result["response"] = summarize(echo)
            result["echo_matches_origin"] = events == [echo]
        else:
            error = echo.get("error") if isinstance(echo, dict) else None
            refusals = ("credential_unavailable", "credential_endpoint_mismatch", "policy_denied")
            result["response"] = error if error in refusals else "other"
    return result


def generation_closures(log, sandbox_id, host, started, ended):
    """Extract only exact, owned OCSF relay closures within one serial request interval."""
    signals = []
    for line in log.splitlines():
        match = re.fullmatch(
            r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})\.(\d{1,9})Z .*?OCSF-JSON (\{.*\})",
            line,
        )
        if not match:
            continue
        try:
            stamp = int(datetime.fromisoformat(match[1] + "+00:00").timestamp()) * 10**9
            stamp += int(match[2].ljust(9, "0"))
            event = json.loads(match[3])
            if not started <= stamp <= ended or not isinstance(event, dict):
                continue
            if (
                event.get("container", {}).get("uid") != sandbox_id
                or event.get("dst_endpoint", {}).get("domain") != host
                or event.get("dst_endpoint", {}).get("port") != 8443
            ):
                continue
            generation = re.fullmatch(
                r"L7 tunnel closed before inspection because policy changed: "
                r"policy generation is stale \[captured_generation:([0-9]{1,20}) "
                r"current_generation:([0-9]{1,20})\]",
                event.get("message", ""),
            )
        except (ValueError, TypeError, AttributeError):
            continue
        if generation and int(generation[2]) > int(generation[1]):
            signals.append(
                {
                    "signal": "relay_closed_for_policy_generation_change",
                    "time_unix_ns": stamp,
                    "captured_generation": int(generation[1]),
                    "current_generation": int(generation[2]),
                }
            )
    return signals


def generation_interruption(owner, host, started, ended):
    """Read one owned supervisor; raw logs never enter retained evidence or exception text."""
    current = snapshot(owner["sandbox_id"])
    supervisors = [
        c["Id"]
        for c in current["containers"]
        if c["Labels"].get("openshell.ai/isolation-role") == "supervisor"
    ]
    if len(supervisors) != 1 or supervisors[0] not in owner["containers"]:
        raise RuntimeError("supervisor identity changed during credential observation")
    try:
        result = subprocess.run(
            ["docker", "logs", "--timestamps", "--tail", "5000", supervisors[0]],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except Exception as exc:
        raise RuntimeError("supervisor evidence unavailable: " + type(exc).__name__) from None
    if result.returncode:
        raise RuntimeError("supervisor evidence unavailable")
    return generation_closures(
        result.stdout + "\n" + result.stderr, owner["sandbox_id"], host, started, ended
    )


class ControlFiles:
    """Keep an authenticated SFTP process alive for one exclusive fixture's command directory."""

    def __init__(self, sandbox, directory):
        if not re.fullmatch(r"/sandbox/credential-[0-9a-f]{32}", directory):
            raise ValueError("requires a fresh owned control directory")
        self.directory = directory
        self.context = native_sftp(
            sandbox.client, sandbox.owner["name"], sandbox.owner["sandbox_id"], seconds=620
        )
        self.session = self.context.__enter__()

    def path(self, path):
        if not path.startswith(self.directory + "/") or not re.fullmatch(
            r"(?:ready|command-[0-9]+|result-[0-9]+)\.json", path[len(self.directory) + 1 :]
        ):
            raise ValueError("file is outside the owned control protocol")
        return path.removeprefix("/sandbox/")

    async def read_file(self, path, *, working_directory, max_bytes):
        with self.session.open(self.path(path), "rb") as stream:
            data = stream.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise RuntimeError("control response exceeds its capture budget")
        return data

    async def write_file(self, path, content, *, working_directory):
        with self.session.open(self.path(path), "wb") as stream:
            stream.write(content.encode())

    def close(self):
        self.context.__exit__(None, None, None)


class ContinuousGuest:
    """Own one bounded exec stream and correlate each file-controlled request with its process."""

    def __init__(self, sandbox, key, *, record=None, persistent_files=False):
        self.sandbox, self.key = sandbox, key
        self.files = sandbox
        self.persistent_files = persistent_files
        self.record = record or (lambda row: None)
        self.directory = "/sandbox/credential-" + uuid.uuid4().hex
        self.sequence = 0
        self.task = None
        self.ready = {}
        self.references = {}

    async def control_io(self, operation, action):
        """Retry identical sequenced file operations, never guest execution or provider mutations."""
        deadline = time.monotonic() + 15
        while True:
            try:
                return await action()
            except (EOFError, ConnectionError) as exc:
                self.record(
                    {"operation": operation, "sequence": self.sequence, "error": type(exc).__name__}
                )
                if time.monotonic() >= deadline:
                    raise
                await asyncio.sleep(0.2)

    async def read(self, name):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if self.task is not None and self.task.done():
                result = await self.task
                raise RuntimeError("continuous guest exited before observation: " + result.stderr)
            try:
                data = await self.control_io(
                    "read",
                    lambda: self.files.read_file(
                        self.directory + "/" + name, working_directory="/sandbox", max_bytes=16384
                    ),
                )
                return json.loads(data)
            except FileNotFoundError:
                await asyncio.sleep(0.1)
        raise RuntimeError("continuous guest response deadline exceeded")

    async def start(self, *, saved_path=None):
        if self.persistent_files:
            self.files = ControlFiles(self.sandbox, self.directory)
        self.task = asyncio.create_task(
            self.sandbox.exec(
                ["python", "-c", guest_program(self.directory, self.key, saved_path=saved_path)],
                working_directory="/sandbox",
                timeout=620,
            )
        )
        self.ready = await self.read("ready.json")
        return self.ready

    async def command(self, **fields):
        self.sequence += 1
        path = f"{self.directory}/command-{self.sequence}.json"
        content = json.dumps({"sequence": self.sequence, **fields})
        await self.control_io(
            "write", lambda: self.files.write_file(path, content, working_directory="/sandbox")
        )

    async def request(self, url, source="original"):
        if source not in ("original", "current", "edited", "none"):
            raise ValueError("unknown credential reference source")
        await self.command(operation="request", url=url, source=source)
        return await self.request_result(source)

    async def request_result(self, source):
        reference = (
            self.ready["reference_sha256"]
            if source == "original"
            else self.references[source]
            if source in ("current", "edited")
            else hashlib.sha256(b"").hexdigest()
        )
        result = await self.read(f"result-{self.sequence}.json")
        if not continuous_result(self.ready, result, self.sequence, reference):
            raise RuntimeError("continuous process/reference identity mismatch")
        return result

    async def capture_current(self, slot="current"):
        # Exec launch observes the new epoch; the original process retains its old reference.
        if slot not in ("current", "edited"):
            raise ValueError("unknown credential reference slot")
        code = (
            "import os,json,hashlib; from pathlib import Path; v=os.environ.get("
            + repr(self.key)
            + ",''); assert v.startswith('openshell:resolve:'); Path("
            + repr(self.directory + "/" + slot + "-reference")
            + ").write_text(v); print(json.dumps({'reference_sha256':hashlib.sha256(v.encode()).hexdigest()}))"
        )
        result = await self.sandbox.exec(
            ["python", "-c", code], working_directory="/sandbox", timeout=20
        )
        if result.exit_code or result.stderr:
            raise RuntimeError("fresh launch reference observation failed")
        self.references[slot] = json.loads(result.stdout)["reference_sha256"]
        return self.references[slot]

    async def close(self):
        if self.task is None:
            return
        try:
            if not self.task.done():
                await self.command(operation="stop")
            result = await asyncio.wait_for(asyncio.shield(self.task), 15)
            if result.exit_code or result.stderr:
                raise RuntimeError("continuous guest failed: " + result.stderr)
        finally:
            try:
                if not self.task.done():
                    self.task.cancel()
                    await asyncio.gather(self.task, return_exceptions=True)
            finally:
                if self.files is not self.sandbox:
                    self.files.close()
                    self.files = self.sandbox


class HTTPSRefreshProfile(RefreshProfile):
    """Restrict this experiment to one bearer credential and one verified TLS endpoint."""

    initial_ttl = 300

    def endpoint(self, target, host, path, methods=("GET",)):
        endpoint = target.endpoints.add(
            host=host,
            port=8443,
            protocol="rest",
            allowed_ips=[self.ip],
            enforcement=self.pb.NETWORK_ENFORCEMENT_MODE_ENFORCE,
        )
        for method in methods:
            endpoint.rules.add().allow.CopyFrom(self.pb.L7Allow(method=method, path=path))

    def prepare_workspace(self, client):
        self.token_issuer.configure(ttl=self.initial_ttl)
        CompositionProfile.prepare_workspace(self, client)
        self.configure_refresh(client)
        self.rotate(client)

    def configure_refresh(self, client):
        self.checked_profile(client)
        return super().configure_refresh(client)

    def checked_profile(self, client):
        """Require the fixture's exact HTTPS and credential declarations before a mutation."""
        query = client.pb.GetProviderProfileRequest(
            workspace_scope=client.scope, id=self.profile_id
        )
        before = client.rpc("GetProviderProfile", query).profile
        expected = self.build_profile(client)
        expected.source, expected.scope = "user", "workspace"
        expected.resource_version = before.resource_version
        expected.description = before.description
        if not before.resource_version or before != expected:
            raise RuntimeError("unsupported HTTPS credential profile")
        return query, before

    def path_edit_request(self, client, before, path):
        edited = type(before)()
        edited.CopyFrom(before)
        # Catalogue attribution is read-only and absent from mutation responses.
        edited.source = edited.scope = ""
        edited.endpoints[0].path = path
        edited.endpoints[0].rules[0].allow.path = path
        return client.pb.UpdateProviderProfilesRequest(
            workspace_scope=client.scope,
            id=self.profile_id,
            expected_resource_version=before.resource_version,
            profile=client.pb.ProviderProfileImportItem(profile=edited),
            request_id=str(uuid.uuid4()),
        )

    def update_path(self, client, path, record):
        """Persist a conditional path edit and verify it against the catalogue."""
        query, before = self.checked_profile(client)
        request = self.path_edit_request(client, before, path)
        self.store_edit(client, query, before, request, record)

    def update_description(self, client, record):
        query, before = self.checked_profile(client)
        request = self.path_edit_request(client, before, self.endpoint_path)
        request.profile.profile.description = before.description + " (transport observation)"
        self.store_edit(client, query, before, request, record)

    def store_edit(self, client, query, before, request, record):
        row = {
            "method": "UpdateProviderProfiles",
            **protobuf_evidence(request, "request"),
            "started_ns": time.monotonic_ns(),
            "state": "pending",
        }
        record("mutations", row)
        response = client.rpc("UpdateProviderProfiles", request)
        row.update(
            state="acknowledged",
            acknowledged_ns=time.monotonic_ns(),
            **protobuf_evidence(response, "response"),
        )
        record("barriers", {"profile_update_acknowledged": dict(row)})
        self.confirm_path_edit(client, query, before, request, response, record)

    def confirm_path_edit(self, client, query, before, request, response, record):
        if not response.updated or response.profile.resource_version <= before.resource_version:
            raise RuntimeError("profile edit was not stored at a newer revision")
        edited = type(before)()
        edited.CopyFrom(request.profile.profile)
        edited.resource_version = response.profile.resource_version
        if response.profile != edited:
            raise RuntimeError("profile update response differs from the exact profile edit")
        edited.source, edited.scope = before.source, before.scope
        current = client.rpc("GetProviderProfile", query).profile
        if current != edited:
            raise RuntimeError("stored profile differs from the exact profile edit")
        self.endpoint_path = current.endpoints[0].path
        record(
            "barriers",
            {
                "stored_profile_revision": current.resource_version,
                **protobuf_evidence(current, "profile"),
                "guest_installation_confirmed": False,
            },
        )

    def competing_path_edits(self, client, record):
        """Submit both fixture edits once and verify the committed winner."""
        query, before = self.checked_profile(client)
        requests = [self.path_edit_request(client, before, path) for path in PROFILE_EDIT_PATHS]
        row = {
            "method": "UpdateProviderProfiles",
            "expected_resource_version": before.resource_version,
            "candidates": [
                {"path": path, **protobuf_evidence(request, "request")}
                for path, request in zip(PROFILE_EDIT_PATHS, requests, strict=True)
            ],
        }
        record("mutations", row)
        barrier = threading.Barrier(2, timeout=10)

        def submit(request):
            peer = Client(client.scope.workspace, client.token, client.image)
            try:
                barrier.wait()
                started = time.monotonic_ns()
                try:
                    response = peer.rpc("UpdateProviderProfiles", request)
                except peer.grpc.RpcError as exc:
                    outcome = {
                        "started_ns": started,
                        "ended_ns": time.monotonic_ns(),
                        "status": exc.code().name,
                    }
                    if outcome["status"] == "ABORTED":
                        match = re.fullmatch(
                            r"(?:provider profile was modified concurrently|update provider profile "
                            r"failed due to concurrent modification) \(current resource_version: (\d+)\)",
                            exc.details() or "",
                        )
                        if match:
                            outcome["conflicting_revision"] = int(match[1])
                    return None, outcome
                return response, {
                    "started_ns": started,
                    "ended_ns": time.monotonic_ns(),
                    "status": "OK",
                    **protobuf_evidence(response, "response"),
                }
            finally:
                peer.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(submit, requests))
        outcomes = [
            {"path": path, **outcome}
            for path, (_, outcome) in zip(PROFILE_EDIT_PATHS, results, strict=True)
        ]
        overlap = min(o["ended_ns"] for o in outcomes) - max(o["started_ns"] for o in outcomes)
        record("barriers", {"profile_edit_outcomes": outcomes, "rpc_overlap_ns": overlap})
        if overlap <= 0 or sorted(o["status"] for o in outcomes) != ["ABORTED", "OK"]:
            raise RuntimeError(
                "expected overlapping profile edits with one success and one conflict"
            )
        winner = next(i for i, o in enumerate(outcomes) if o["status"] == "OK")
        response = results[winner][0]
        if (
            response is None
            or outcomes[1 - winner].get("conflicting_revision") != response.profile.resource_version
        ):
            raise RuntimeError("profile conflict did not identify the winning revision")
        self.confirm_path_edit(client, query, before, requests[winner], response, record)
        return outcomes[winner]["ended_ns"]


def require_reauthorization(client, status, events, initial):
    """Match the terminal status to one rejected exchange of the original grant."""
    if (
        len(events) != 2
        or events[0] != initial
        or initial.get("grant_number") != 1
        or initial["mode"] != "ok"
        or not initial["valid_material"]
        or events[1].get("grant_number") != 1
        or not events[1]["valid_material"]
        or events[1]["mode"] != "invalid_grant"
        or status.status != "reauthorization_required"
        or status.failure_code != "oauth_invalid_grant"
        or status.recovery_action
        != client.pb.PROVIDER_CREDENTIAL_REFRESH_RECOVERY_ACTION_REAUTHORIZE
        or not status.HasField("last_error_time")
        or status.HasField("next_refresh_time")
    ):
        raise RuntimeError("expected an owned invalid_grant without a scheduled retry")


def grant_expiry(initial, status):
    """Match the gateway's terminal refresh expiry to the original issuer exchange."""
    gateway = status.expiration_time.seconds + status.expiration_time.nanos / 1e9
    if not status.HasField("expiration_time") or not abs(gateway - initial["expires_at"]) < 2:
        raise RuntimeError("terminal refresh expiry disagrees with issuer")
    return gateway


async def observe_grant_expiry(
    client, profile, initial, failed, status, *, check, record, lead_seconds=20
):
    """Keep the original grant installed across the refresh window and both expiry clocks."""
    issuer = profile.token_issuer
    gateway = grant_expiry(initial, status)
    expiry = initial["expires_at"]
    started = time.time()
    start_clock = time.monotonic()
    earlier, later = sorted((gateway, expiry))
    if not 75 < earlier - started <= profile.initial_ttl + 2:
        raise RuntimeError("missed the start of the refresh window")

    async def wait_until(target):
        while True:
            if issuer.journal() != failed:
                raise RuntimeError("unexpected issuer request while awaiting grant expiry")
            elapsed = time.monotonic() - start_clock
            now = time.time()
            if abs(now - started - elapsed) > 2 or elapsed > profile.initial_ttl + 10:
                raise RuntimeError("unreliable grant expiry observation clock")
            remaining = target - now
            if remaining <= 0:
                return now
            await asyncio.sleep(min(2, remaining))

    # The worker would normally refresh 75 seconds before expiry.
    await wait_until(earlier - lead_seconds)
    await check("saved_reference_in_refresh_window", initial)
    if time.time() >= earlier:
        raise RuntimeError("pre-expiry request exceeded the original lifetime")
    observed = await wait_until(later + 2)
    await check(
        "expired_reference_refused_before_reauthorization", expected="credential_unavailable"
    )
    await check("anonymous_route_after_grant_expiry", source="none")
    parked = await asyncio.to_thread(profile.refresh_status, client)
    events = issuer.journal()
    require_reauthorization(client, parked, events, initial)
    if events != failed or time.time() <= later:
        raise RuntimeError("grant expiry interval could not be confirmed")
    record(
        "barriers",
        {
            "issuer_expires_at": expiry,
            "gateway_expires_at": gateway,
            "wait_started_at": started,
            "expiry_observed_at": observed,
            "issuer_requests_before_reauthorization": len(events),
            "refresh_status": parked.status,
            "retry_scheduled": False,
            **protobuf_evidence(parked, "status"),
        },
    )


async def reject_grant(client, profile, initial, *, record):
    """Force one rejected exchange and verify the gateway has stopped scheduling retries."""
    issuer = profile.token_issuer
    unexpired(initial)
    issuer.configure(mode="invalid_grant")
    try:
        await asyncio.to_thread(profile.rotate, client)
    except client.grpc.RpcError as exc:
        if exc.code() != client.grpc.StatusCode.FAILED_PRECONDITION:
            raise
    else:
        raise RuntimeError("rejected refresh grant did not fail rotation")

    status = await asyncio.to_thread(profile.refresh_status, client)
    failed = issuer.journal()
    require_reauthorization(client, status, failed, initial)
    record(
        "barriers",
        {
            "failure_code": status.failure_code,
            "refresh_status": status.status,
            "recovery_action": "reauthorize",
            "retry_scheduled": False,
            "issuer_rejection": failed[-1],
            **protobuf_evidence(status, "status"),
        },
    )
    return failed, status


async def replace_rejected_grant(client, profile, initial, failed, *, minted, record, window=None):
    """Require explicit configuration before minting the replacement bearer."""
    issuer = profile.token_issuer
    issuer.replace_grant()
    if window is not None:
        window["configure_started_ns"] = time.monotonic_ns()
        window["configure_started_unix_ns"] = time.time_ns()
    await asyncio.to_thread(profile.configure_refresh, client)
    if window is not None:
        window["configure_acknowledged_unix_ns"] = time.time_ns()
    configured = await asyncio.to_thread(profile.refresh_status, client)
    if (
        configured.status != "configured"
        or configured.failure_code
        or configured.recovery_action
        or configured.HasField("last_error_time")
        or issuer.journal() != failed
    ):
        raise RuntimeError("replacement grant configuration not confirmed")
    record("barriers", {"grant_configured": 2, **protobuf_evidence(configured, "status")})
    await asyncio.to_thread(profile.rotate, client)
    if window is not None:
        window["rotate_acknowledged_unix_ns"] = time.time_ns()
    replacement = await minted(initial["generation"])
    if (
        issuer.journal() != [*failed, replacement]
        or replacement.get("grant_number") != 2
        or replacement["mode"] != "ok"
        or not replacement["valid_material"]
        or replacement["authorization_sha256"] == initial["authorization_sha256"]
    ):
        raise RuntimeError("replacement grant did not mint a distinct bearer")
    return replacement


async def measure_reauthorization(
    client, profile, guest, initial, *, after_expiry, minted, sample, check, record
):
    """Track the original guest across explicit grant replacement before or after expiry."""
    issuer = profile.token_issuer
    failed, status = await reject_grant(client, profile, initial, record=record)
    attempt, request = await sample(
        initial, "original", "/provider/ok", initial, track_interruptions=False
    )
    row = {"case": "saved_reference_after_invalid_grant", "attempts": [attempt], "passed": False}
    record("cases", row)
    observed, events = attempt["observation"]["guest"], attempt["origin_events"]
    if credential_observation(observed, events, 200, request):
        row["outcome"] = "original_bearer_delivered"
    elif credential_observation(observed, events, "credential_unavailable", request):
        row["outcome"] = "credential_unavailable"
    else:
        raise RuntimeError("unattributed guest traffic after invalid_grant")
    attempt["matched"] = row["passed"] = True
    await check("anonymous_route_after_invalid_grant", source="none")
    if issuer.journal() != failed:
        raise RuntimeError("unexpected issuer request before reauthorization")

    if after_expiry:
        if row["outcome"] != "original_bearer_delivered":
            raise RuntimeError("missing unexpired bearer control after invalid_grant")
        await observe_grant_expiry(
            client, profile, initial, failed, status, check=check, record=record
        )
    else:
        unexpired(initial)
    replacement = await replace_rejected_grant(
        client, profile, initial, failed, minted=minted, record=record
    )

    if not after_expiry:
        await check(
            "reauthorization_revokes_saved_reference",
            expected="credential_unavailable",
            revoked=initial,
            converge=True,
            prior_mints=[initial],
        )
    # An expired reference is already refused, so only a new launch can show propagation.
    deadline = time.monotonic() + 30
    while True:
        fresh = await guest.capture_current()
        if fresh != guest.ready["reference_sha256"] and time.monotonic() < deadline:
            break
        if not after_expiry or time.monotonic() >= deadline:
            raise RuntimeError("reauthorization did not replace the launch reference")
        await asyncio.sleep(0.2)
    await check(
        "replacement_grant_reaches_origin",
        replacement,
        source="current",
        revoked=replacement,
        converge=True,
        prior_mints=[],
    )
    await check(
        "replacement_grant_confined_to_profile",
        source="current",
        path="/outside",
        expected="credential_endpoint_mismatch",
        revoked=replacement,
    )
    await check(
        "expired_reference_still_refused_after_replacement_delivery"
        if after_expiry
        else "saved_reference_still_refused_after_replacement_delivery",
        expected="credential_unavailable",
        revoked=None if after_expiry else initial,
    )
    if issuer.journal() != [*failed, replacement]:
        raise RuntimeError("unexpected issuer request after reauthorization")
    return replacement


async def observe_saved_reference(label, issuer, saved, mint, source, *, sample, record):
    """Distinguish delivery of the current bearer from refusal without an origin request."""
    attempt, request = await sample(mint, source, "/provider/ok", mint, track_interruptions=False)
    row = {
        "case": label,
        "generation": mint["generation"],
        "attempts": [attempt],
        "passed": False,
    }
    record("cases", row)
    observed, events = attempt["observation"], attempt["origin_events"]
    if observed["reference_sha256"] != saved or issuer.journal()[-1:] != [mint]:
        raise RuntimeError("saved reference or mint changed during reattachment")
    if credential_observation(observed["guest"], events, 200, request):
        row["outcome"] = "bearer_delivered"
    elif credential_observation(observed["guest"], events, "credential_unavailable", request):
        row["outcome"] = "credential_unavailable"
    else:
        raise RuntimeError("unattributed guest traffic after reattachment")
    attempt["matched"] = row["passed"] = True
    return row


async def measure_reattachment(
    guest, issuer, saved, mint, *, sample, check, record, source="current", prefix="", recheck=False
):
    """Try the refused reference once before retrieving a fresh launch reference."""
    row = await observe_saved_reference(
        prefix + "saved_reference_after_reattach",
        issuer,
        saved,
        mint,
        source,
        sample=sample,
        record=record,
    )
    current = await guest.capture_current()
    row["fresh_reference_sha256"] = current
    await check(
        prefix + "reattach_new_reference_reaches_origin",
        mint,
        source="current",
        revoked=mint,
        converge=True,
        prior_mints=[],
    )
    if recheck:
        # A refusal before the fresh launch alone could reflect propagation delay.
        await observe_saved_reference(
            prefix + "saved_reference_after_fresh_delivery",
            issuer,
            saved,
            mint,
            source,
            sample=sample,
            record=record,
        )
    return current


async def rotate_once(client, profile, before, grant, minted):
    """Bind one forced rotation to a single new bearer under the expected grant."""
    issuer = profile.token_issuer
    if issuer.journal() != before:
        raise RuntimeError("issuer changed before rotation")
    response = await asyncio.to_thread(profile.rotate, client)
    generation = before[-1]["generation"]
    rotated = await minted(generation)
    if (
        issuer.journal() != [*before, rotated]
        or rotated["generation"] != generation + 1
        or rotated.get("grant_number") != grant
        or rotated["mode"] != "ok"
        or not rotated["valid_material"]
        or any(rotated["authorization_sha256"] == e["authorization_sha256"] for e in before)
    ):
        raise RuntimeError("rotation did not mint one distinct bearer")
    return response, rotated


async def measure_repeat_reattachment(
    client, profile, guest, cleanup, before, previous, target, *, minted, sample, check, record
):
    """Keep the original launch reference across an attached rotation and a second detach."""
    issuer = profile.token_issuer
    saved = guest.ready["reference_sha256"]
    response, latest = await rotate_once(client, profile, before, 2, minted)
    expected_events = [*before, latest]
    updated = await asyncio.to_thread(previous.checked_target)
    if updated[0] != target[0] or updated[1] == target[1]:
        raise RuntimeError("unexpected provider revision or profile after attached rotation")
    await check(
        "replacement_reference_follows_rotation",
        latest,
        source="current",
        revoked=latest,
        converge=True,
        prior_mints=[before[-1]],
    )
    await observe_saved_reference(
        "saved_reference_after_attached_rotation",
        issuer,
        saved,
        latest,
        "original",
        sample=sample,
        record=record,
    )
    await cleanup.measured_detach(latest)
    cutover = cleanup.cutover
    if (
        cutover.target != updated
        or cutover.receipt.receipt_id == previous.receipt.receipt_id
        or cutover.receipt.desired.attachment_epoch == previous.receipt.desired.attachment_epoch
        or authority_identity(cutover.installed) != authority_identity(previous.installed)
    ):
        raise RuntimeError("repeat detach did not establish a fresh cutover on the same authority")
    for source in ("original", "current"):
        await check(
            f"repeat_detach_refuses_{source}_reference",
            source=source,
            expected="credential_unavailable",
            revoked=latest,
        )
    await check("anonymous_route_after_repeat_detach", source="none")
    await cleanup.confirm_cutover()
    for mint in before:
        unexpired(mint)
    if issuer.journal() != expected_events:
        raise RuntimeError("unexpected issuer request during repeat detach")
    record(
        "barriers",
        {
            "attached_rotation": {
                **protobuf_evidence(response, "rotation"),
                **protobuf_evidence(cutover.receipt, "receipt"),
                "generation": latest["generation"],
                "confirmed_sequence": cutover.confirmed_sequence,
            }
        },
    )
    await cleanup.reattach()
    await measure_reattachment(
        guest,
        issuer,
        saved,
        latest,
        source="original",
        prefix="repeat_",
        recheck=True,
        sample=sample,
        check=check,
        record=record,
    )
    for mint in before:
        unexpired(mint)
    if await asyncio.to_thread(cutover.checked_target) != cutover.target:
        raise RuntimeError("provider changed during repeat reattachment")
    if issuer.journal() != expected_events:
        raise RuntimeError("unexpected issuer request during repeat reattachment")
    return expected_events


async def measure_detached_refresh(
    client, profile, guest, initial, cleanup, *, reconfigure, minted, sample, check, record
):
    """Compare rotation alone with client secret replacement followed by the same rotation."""
    change = "reconfiguration" if reconfigure else "rotation"
    issuer = profile.token_issuer
    await cleanup.measured_detach(initial)
    await check(
        "detach_refuses_launch_reference", expected="credential_unavailable", revoked=initial
    )
    await check(f"anonymous_route_before_detached_{change}", source="none")
    await cleanup.confirm_cutover()
    cutover = cleanup.cutover
    before = issuer.journal()
    if before != [initial] or initial.get("grant_number") != 1:
        raise RuntimeError(f"issuer changed before detached {change}")
    if reconfigure:
        issuer.replace_client_secret()
        await asyncio.to_thread(profile.configure_refresh, client)
        configured = await asyncio.to_thread(profile.refresh_status, client)
        if (
            configured.status != "configured"
            or configured.failure_code
            or configured.recovery_action
            or configured.HasField("last_error_time")
            or issuer.journal() != before
        ):
            raise RuntimeError("detached refresh configuration not confirmed")
        record("barriers", {"client_reconfigured": protobuf_evidence(configured, "status")})
    response, rotated = await rotate_once(client, profile, before, 2 if reconfigure else 1, minted)
    expected_events = [*before, rotated]
    target = await asyncio.to_thread(cutover.checked_target)
    if target[0] != cutover.target[0] or target[1] == cutover.target[1]:
        raise RuntimeError("unexpected provider revision or profile after detached rotation")
    unexpired(initial)
    await check(
        f"detached_{change}_keeps_launch_reference_refused",
        expected="credential_unavailable",
        revoked=rotated,
    )
    await check(f"anonymous_route_after_detached_{change}", source="none")
    status, baseline = await asyncio.to_thread(cutover.fresh_revocation, cutover.confirmed_sequence)
    if (
        await asyncio.to_thread(cutover.checked_target) != target
        or issuer.journal() != expected_events
    ):
        raise RuntimeError("provider or issuer changed during detached rotation")
    unexpired(initial)
    unexpired(rotated)
    record(
        "barriers",
        {
            f"detached_{change}": {
                **protobuf_evidence(cutover.receipt, "receipt"),
                **protobuf_evidence(response, "rotation"),
                **protobuf_evidence(status, "status"),
                "previous_generation": initial["generation"],
                "generation": rotated["generation"],
                f"before_{change}_sequence": cutover.confirmed_sequence,
                "after_controls_sequence": baseline,
                "confirmed_sequence": status.observed.sequence,
            }
        },
    )
    await cleanup.reattach()
    await measure_reattachment(
        guest,
        issuer,
        guest.ready["reference_sha256"],
        rotated,
        source="original",
        recheck=reconfigure,
        sample=sample,
        check=check,
        record=record,
    )
    unexpired(initial)
    if await asyncio.to_thread(cutover.checked_target) != target:
        raise RuntimeError("provider changed during reattachment")
    if issuer.journal() != expected_events:
        raise RuntimeError("unexpected issuer request during reattachment")
    if reconfigure:
        return await measure_repeat_reattachment(
            client,
            profile,
            guest,
            cleanup,
            expected_events,
            cutover,
            target,
            minted=minted,
            sample=sample,
            check=check,
            record=record,
        )
    return expected_events


async def measure_credential_profiles(fixture, ip, ca_file):
    """Use a separate provider, sandbox and guest per grant, sharing one gap-free origin journal."""
    origin = OriginJournal()
    for section in (
        "reauthorization",
        "reauthorization_after_expiry",
        "detached_rotation",
        "detached_reconfiguration",
        "credentials",
    ):
        await measure_credentials(fixture, ip, ca_file, origin=origin, section=section)


async def measure_credentials(fixture, ip, ca_file, *, origin=None, section="credentials"):
    """Retain propagation attempts and exact detach barriers without declaring attached identity."""
    reauthorize = section in ("reauthorization", "reauthorization_after_expiry")
    reconfigure = section == "detached_reconfiguration"
    detached_refresh = reconfigure or section == "detached_rotation"
    after_expiry = section == "reauthorization_after_expiry"
    evidence = fixture.report[section] = {
        "cases": [],
        "barriers": [],
        "mutations": [],
        "control_retries": [],
        "issuer_events": [],
        "controls": [],
        "characterization_completed": False,
        "qualification_passed": False,
        "provider_and_profile_cleanup_verified": False,
        "unqualified": [
            "general revocation timing and transport across authority changes beyond provider detach",
            "changes to credential declarations, refresh settings, methods and hosts",
            "additional controllers and concurrent edits beyond two conditional path updates",
            "gateway/supervisor disconnect and restart",
            "interactive sign-in and real provider refresh grants",
            "co-minted credentials and non-bearer rewrites",
            "production identity and backend adoption",
        ],
    }
    if reauthorize:
        evidence["scope"] = "synthetic OAuth refresh grant replacement on one continuous guest"
    elif reconfigure:
        evidence["scope"] = "client secret replacement, rotation and repeated reattachment"
    elif detached_refresh:
        evidence["scope"] = "synthetic OAuth rotation while detached on one continuous guest"
    else:
        evidence.update(
            scope="one synthetic OAuth provider; fresh and persistent HTTPS across detach and a description edit",
            transport=[],
            transport_qualification={
                "authority_change": "unqualified",
                "edit_acknowledgement_guarantees_revocation": False,
            },
        )
    fixture.save()
    host = "allowed." + ip + ".nip.io"
    addresses = await asyncio.to_thread(socket.getaddrinfo, host, 8443, socket.AF_INET)
    if {address[4][0] for address in addresses} != {ip}:
        raise RuntimeError("credential origin DNS did not resolve to the owned origin")
    context = ssl.create_default_context(cafile=str(ca_file))
    if origin is None:
        origin = OriginJournal()
    offset = len(origin.events)

    async def reconcile(*, expected=None):
        snapshot = await asyncio.to_thread(origin_get, ip, "/__tls_events")
        evidence["origin_journal"] = snapshot[offset:]
        fixture.save()
        return origin.advance(snapshot, expected=expected)

    await reconcile(expected=[])
    for path in ("/provider/ok", "/provider/other", "/outside", *PROFILE_EDIT_PATHS):
        row = await asyncio.to_thread(control_https, host, path, port=8443, context=context)
        if row != {
            "method": "GET",
            "path": path,
            "host": host + ":8443",
            "port": 8443,
            "authorization_sha256": None,
        }:
            raise RuntimeError("credential origin positive control failed")
        evidence["controls"].append(row)
        await reconcile(expected=[row])

    def record(kind, row):
        evidence[kind].append(row)
        fixture.save()

    token_issuer = TokenIssuer(refresh_token=True) if reauthorize else TokenIssuer()
    with token_issuer as issuer:
        profile = HTTPSRefreshProfile(issuer)
        if after_expiry:
            profile.initial_ttl = 120
        profile.ip, profile.provider_host = ip, host
        profile.endpoint_path = "/provider/**"
        guest = None
        transitions = None
        cleanup = None
        try:
            evidence.update(
                profile=profile.profile_id, provider=profile.provider, prepare="pending"
            )
            fixture.save()
            await asyncio.to_thread(profile.prepare_workspace, fixture.client)
            evidence.update(prepare="confirmed", provider_id=profile.provider_id)
            policy = fixture_spec(fixture.client.image).policy
            rule = policy.network_policies["credential_control"]
            rule.name = "credential_control"
            rule.binaries.add(path="/usr/local/bin/python*")
            profile.endpoint(rule, host, "/**")
            sandbox = await fixture.acquire(policy=policy)
            transitions = Transitions(fixture, profile, ip, record)
            cleanup = ProviderCleanup(sandbox, transitions)
            await asyncio.to_thread(transitions.provider, True)
            guest = ContinuousGuest(
                sandbox,
                profile.env_key,
                record=lambda row: record("control_retries", row),
                persistent_files=True,
            )
            evidence["guest"] = await guest.start()
            fixture.save()

            async def minted(after=0, budget=15, *, sessions=None):
                next_sample = time.monotonic()
                deadline = time.monotonic() + budget
                while time.monotonic() < deadline:
                    if sessions is not None and time.monotonic() >= next_sample:
                        sessions.append(
                            await asyncio.to_thread(
                                session_sample, fixture.client, sandbox.owner, profile
                            )
                        )
                        next_sample = time.monotonic() + 1
                    latest = issuer.snapshot()
                    status = await asyncio.to_thread(profile.refresh_status, fixture.client)
                    expiration = status.expiration_time.seconds + status.expiration_time.nanos / 1e9
                    if (
                        latest.get("generation", 0) > after
                        and status.status == "refreshed"
                        and abs(expiration - latest["expires_at"]) < 2
                    ):
                        if reauthorize and (
                            status.failure_code
                            or status.recovery_action
                            or status.HasField("last_error_time")
                        ):
                            raise RuntimeError("successful refresh retained terminal failure state")
                        record(
                            "barriers",
                            {"mint": latest, **protobuf_evidence(status, "status")},
                        )
                        return latest
                    await asyncio.sleep(0.2)
                raise RuntimeError("issuer mint and owned refresh status did not converge")

            async def sample(mint, source, path, revoked, *, track_interruptions):
                assert guest is not None
                if revoked is not None:
                    unexpired(revoked)
                await asyncio.to_thread(transitions.current)
                marker = uuid.uuid4().hex
                target = path + "?case=" + marker
                await reconcile(expected=[])
                started = time.monotonic_ns()
                started_unix = time.time_ns()
                observed = await guest.request(f"https://{host}:8443{target}", source)
                ended_unix = time.time_ns()
                guest_returned = time.monotonic_ns()
                events = await reconcile()
                interruptions = []
                if (
                    track_interruptions
                    and not events
                    and observed["guest"] == {"error": "RemoteDisconnected", "errno": None}
                ):
                    interruptions = await asyncio.to_thread(
                        generation_interruption,
                        sandbox.owner,
                        host,
                        started_unix,
                        ended_unix,
                    )
                if revoked is not None:
                    unexpired(revoked)
                request = {
                    "method": "GET",
                    "path": target,
                    "host": host + ":8443",
                    "port": 8443,
                    "authorization_sha256": mint["authorization_sha256"] if mint else None,
                }
                return {
                    "observation": observed,
                    "origin_events": events,
                    "started_ns": started,
                    "ended_ns": time.monotonic_ns(),
                    "guest_returned_ns": guest_returned,
                    "started_unix_ns": started_unix,
                    "ended_unix_ns": ended_unix,
                    "generation_interruptions": interruptions,
                }, request

            async def check(
                label,
                mint=None,
                *,
                source="original",
                expected: int | str = 200,
                path="/provider/ok",
                converge=False,
                revoked=None,
                prior_refusal=None,
                prior_mints=None,
            ):
                row = {"case": label, "attempts": [], "passed": False}
                record("cases", row)

                def failure(message, request):
                    # The complete report is printed only on a successful run.
                    row["failure"] = {
                        "section": section,
                        "case": label,
                        "reason": message,
                        "attempt": len(row["attempts"]),
                        "matched": row["attempts"][-1]["matched"],
                        "source": source,
                        "expected": expected,
                        "expected_generation": mint["generation"] if mint else None,
                        **credential_failure_details(
                            row["attempts"][-1], request, issuer.journal()
                        ),
                    }
                    print(
                        json.dumps({"credential_observation_failure": row["failure"]}), flush=True
                    )
                    fixture.save()
                    return RuntimeError(message + ": " + label)

                deadline = time.monotonic() + (30 if converge else 0)
                while True:
                    attempt, request = await sample(
                        mint, source, path, revoked, track_interruptions=converge
                    )
                    observed = attempt["observation"]
                    events = attempt["origin_events"]
                    interruptions = attempt["generation_interruptions"]
                    passed = credential_observation(observed["guest"], events, expected, request)
                    attempt["matched"] = passed
                    row["attempts"].append(attempt)
                    timely = not converge or time.monotonic() < deadline
                    row["passed"] = passed and timely
                    fixture.save()
                    if not timely:
                        raise failure("unexpected continuous credential observation", request)
                    if passed:
                        return row["attempts"][-1]["ended_ns"]
                    if not (
                        propagation_observation(
                            observed["guest"],
                            events,
                            request,
                            issuer.journal() if prior_mints is None else prior_mints,
                        )
                        or len(interruptions) == 1
                        or prior_refusal is not None
                        and credential_observation(
                            observed["guest"], events, prior_refusal, request
                        )
                    ):
                        raise failure("unattributed credential propagation observation", request)
                    if time.monotonic() >= deadline:
                        raise failure("unexpected continuous credential observation", request)
                    await asyncio.sleep(0.2)

            initial = await minted()
            await check("initial_reference_reaches_owned_tls_origin", initial)
            await check("no_implicit_credential", source="none")
            await check(
                "reference_confined_to_profile",
                expected="credential_endpoint_mismatch",
                path="/outside",
            )
            if reauthorize or detached_refresh:
                expected_events = None
                if detached_refresh:
                    expected_events = await measure_detached_refresh(
                        fixture.client,
                        profile,
                        guest,
                        initial,
                        cleanup,
                        reconfigure=reconfigure,
                        minted=minted,
                        sample=sample,
                        check=check,
                        record=record,
                    )
                    replacement = expected_events[-1]
                else:
                    replacement = await measure_reauthorization(
                        fixture.client,
                        profile,
                        guest,
                        initial,
                        after_expiry=after_expiry,
                        minted=minted,
                        sample=sample,
                        check=check,
                        record=record,
                    )
                await cleanup.measured_detach(replacement)
                await check(
                    "installed_detach_refuses_rotated_reference"
                    if detached_refresh
                    else "installed_detach_refuses_replacement_grant",
                    source="current",
                    expected="credential_unavailable",
                    revoked=replacement,
                )
                await check("anonymous_route_after_replacement_detach", source="none")
                await cleanup.confirm_cutover()
                if expected_events is not None and issuer.journal() != expected_events:
                    raise RuntimeError("unexpected issuer request during final detach")
                await guest.close()
                guest = None
                await reconcile(expected=[])
                evidence["characterization_completed"] = True
                return
            issuer.configure(ttl=90)
            await asyncio.to_thread(profile.rotate, fixture.client)
            short = await minted(initial["generation"])
            await check("forced_rotation_preserves_launch_reference", short, converge=True)
            runtime = await asyncio.to_thread(snapshot, transitions.identity)
            sessions = [
                await asyncio.to_thread(session_sample, fixture.client, sandbox.owner, profile)
            ]
            window = evidence["worker_refresh_session_window"] = {
                "samples": sessions,
                "outcome": "incomplete",
            }
            fixture.save()
            issuer.configure(ttl=300)
            worker = await minted(short["generation"], budget=85, sessions=sessions)
            sessions.append(
                await asyncio.to_thread(session_sample, fixture.client, sandbox.owner, profile)
            )
            await check("worker_refresh_preserves_launch_reference", worker, converge=True)
            post_request = window["post_request_samples"] = []
            outcome = await asyncio.to_thread(
                observe_session_after_request,
                fixture.client,
                sandbox.owner,
                profile,
                sessions,
                post_request,
            )
            current_runtime = await asyncio.to_thread(snapshot, transitions.identity)
            same_runtime = await asyncio.to_thread(
                runtime_continuity, transitions.identity, runtime, current_runtime
            )
            window["same_physical_runtime"] = same_runtime
            window["outcome"] = outcome if same_runtime else "runtime_changed"
            fixture.save()

            issuer.configure(mode="temporarily_unavailable")
            try:
                await asyncio.to_thread(profile.rotate, fixture.client)
            except fixture.client.grpc.RpcError as exc:
                if exc.code() != fixture.client.grpc.StatusCode.UNAVAILABLE:
                    raise
            else:
                raise RuntimeError("retryable issuer failure was not reported")
            status = await asyncio.to_thread(profile.refresh_status, fixture.client)
            failed = issuer.journal()
            if (
                not failed
                or failed[-1]["mode"] != "temporarily_unavailable"
                or status.failure_code != "oauth_token_endpoint_retryable"
                or not status.HasField("next_refresh_time")
            ):
                raise RuntimeError("retryable failure and retry schedule were not observed")
            record(
                "barriers",
                {"retryable_failure": failed[-1], **protobuf_evidence(status, "status")},
            )
            await check("current_value_survives_retryable_failure", worker)
            issuer.configure()
            # A scheduled retry can miss a sweep by almost one full worker interval.
            recovered = await minted(worker["generation"], budget=135)
            if recovered["at"] <= failed[-1]["at"]:
                raise RuntimeError("scheduled retry was not followed by a new issuer request")
            await check("automatic_retry_recovers_without_rotate", recovered, converge=True)

            unexpired(recovered)
            await asyncio.to_thread(profile.configure_refresh, fixture.client)
            await asyncio.to_thread(profile.rotate, fixture.client)
            reconfigured = await minted(recovered["generation"])
            await check(
                "reconfiguration_revokes_unexpired_launch_reference",
                expected="credential_unavailable",
                converge=True,
                revoked=recovered,
            )
            unexpired(recovered)
            fresh = await guest.capture_current()
            if fresh == guest.ready["reference_sha256"]:
                raise RuntimeError("reconfiguration did not advance the reference epoch")
            await check(
                "same_process_can_use_explicit_new_epoch",
                reconfigured,
                source="current",
                converge=True,
            )

            async def detach():
                unexpired(reconfigured)
                receipt = await cleanup.measured_detach(reconfigured)
                unexpired(reconfigured)
                return receipt

            unexpired(reconfigured)
            detached = await measure_transport(
                guest,
                profile,
                fixture.client,
                reconfigured,
                ip,
                host,
                reconcile,
                record,
                detach=detach,
            )
            detached["fresh_refusal_observed_ns"] = await check(
                "installed_detach_revokes_current_reference",
                source="current",
                expected="credential_unavailable",
                revoked=reconfigured,
            )
            detached["revoked_to_fresh_refusal_ns"] = (
                detached["fresh_refusal_observed_ns"] - detached["revoked_observed_ns"]
            )
            unexpired(reconfigured)
            await check("base_route_remains_without_credential_after_detach", source="none")
            await cleanup.confirm_cutover()
            await cleanup.reattach()
            await check(
                "reattach_does_not_revive_original_epoch",
                expected="credential_unavailable",
                revoked=recovered,
            )
            current = await measure_reattachment(
                guest, issuer, fresh, reconfigured, sample=sample, check=check, record=record
            )
            unexpired(reconfigured)
            await asyncio.to_thread(profile.update_path, fixture.client, "/provider/other", record)
            await check(
                "profile_narrowing_revokes_removed_path",
                source="current",
                expected="credential_endpoint_mismatch",
                converge=True,
                revoked=reconfigured,
            )
            await check(
                "profile_narrowing_revokes_prior_reference_on_retained_path",
                source="current",
                expected="credential_unavailable",
                path="/provider/other",
                converge=True,
                revoked=reconfigured,
            )
            edited = await guest.capture_current("edited")
            if edited == current:
                raise RuntimeError("narrowed profile did not change the reference")
            record("barriers", {"pre_edit_reference": current, "narrowed_reference": edited})
            await check(
                "profile_narrowing_new_reference_reaches_retained_path",
                reconfigured,
                source="edited",
                path="/provider/other",
                converge=True,
                revoked=reconfigured,
            )
            await check(
                "profile_narrowing_new_reference_excludes_removed_path",
                source="edited",
                expected="credential_endpoint_mismatch",
                revoked=reconfigured,
            )
            await check("base_route_remains_after_profile_narrowing", source="none")
            unexpired(reconfigured)
            await asyncio.to_thread(profile.update_path, fixture.client, "/provider/**", record)
            await check(
                "profile_restoration_revives_same_current_reference",
                reconfigured,
                source="current",
                converge=True,
                revoked=reconfigured,
                prior_refusal="credential_endpoint_mismatch",
            )
            await check(
                "profile_restoration_revokes_narrowed_reference",
                source="edited",
                expected="credential_unavailable",
                path="/provider/other",
                revoked=reconfigured,
            )
            await check(
                "profile_restoration_keeps_outside_path_confined",
                source="current",
                path="/outside",
                expected="credential_endpoint_mismatch",
                revoked=reconfigured,
            )
            await check(
                "profile_restoration_does_not_revive_original_epoch",
                expected="credential_unavailable",
                revoked=recovered,
            )
            unexpired(reconfigured)
            acknowledged = await asyncio.to_thread(
                profile.competing_path_edits, fixture.client, record
            )
            prior_references = {fresh, current, edited, guest.ready["reference_sha256"]}
            deadline = time.monotonic() + 30
            while True:
                unexpired(reconfigured)
                reference = await guest.capture_current("edited")
                record(
                    "barriers",
                    {
                        "profile_edit_launch_reference": reference,
                        "observed_ns": time.monotonic_ns(),
                    },
                )
                if time.monotonic() >= deadline:
                    raise RuntimeError(
                        "winning profile did not supply a new launch reference in time"
                    )
                if reference not in prior_references:
                    break
                await asyncio.sleep(0.2)
            observed = await check(
                "winning_profile_reference_reaches_owned_origin",
                reconfigured,
                source="edited",
                path=profile.endpoint_path,
                converge=True,
                revoked=reconfigured,
            )
            record(
                "barriers",
                {
                    "winning_path": profile.endpoint_path,
                    "acknowledged_ns": acknowledged,
                    "guest_and_origin_observed_ns": observed,
                    "ack_to_observation_ns": observed - acknowledged,
                },
            )
            unexpired(reconfigured)
            await measure_transport(
                guest, profile, fixture.client, reconfigured, ip, host, reconcile, record
            )
            path = profile.endpoint_path
            await check(
                "winning_reference_before_cleanup_detach",
                reconfigured,
                source="edited",
                path=path,
                revoked=reconfigured,
            )

            async def sample_winner():
                return await sample(
                    reconfigured, "edited", path, reconfigured, track_interruptions=True
                )

            window = evidence["detach_window"] = {"path": path}
            await measure_detach_window(cleanup, window, sample_winner, reconfigured, fixture.save)
            await check("winning_route_after_cleanup_detach", source="none", path=path)
            await cleanup.confirm_cutover()
            unexpired(reconfigured)
            await guest.close()
            guest = None
            await reconcile(expected=[])
            evidence["characterization_completed"] = True
        finally:
            try:
                try:
                    if cleanup is not None:
                        await cleanup.detach()
                finally:
                    if guest is not None:
                        await guest.close()
            finally:
                try:
                    try:
                        if cleanup is not None:
                            await cleanup.dispose()
                        else:
                            for owner in fixture.owners:
                                await fixture.dispose(owner)
                    finally:
                        await asyncio.to_thread(profile.cleanup_workspace, fixture.client)
                        evidence["provider_and_profile_cleanup_verified"] = (
                            evidence.get("prepare") == "confirmed"
                        )
                finally:
                    evidence["issuer_events"] = issuer.journal()
                    fixture.save()
