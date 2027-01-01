"""Observe idle and in-flight requests across changes to owned HTTPS credentials."""

from __future__ import annotations

import asyncio
import http.client
import json
import re
import ssl
import time
import uuid
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from openshell_credentials_probe import credential_observation
from openshell_egress_probe import origin_get


class GuestHTTPS:
    """Keep the primed TLS socket for one follow-up from the same guest."""

    def __init__(self):
        self.idle_connection: http.client.HTTPSConnection | None = None
        self.idle_socket = None
        self.idle_target = None
        self.request_started_ns: int | None = None

    def observe_close(self, finished):
        """Read only the primed socket until the next command or the first terminal read."""
        connection = self.idle_connection
        sock = self.idle_socket
        if connection is None or sock is None or connection.sock is not sock:
            raise RuntimeError("missing passive TLS socket")
        try:
            sock.settimeout(0.1)
            started = time.monotonic_ns()
            while not finished():
                if time.monotonic_ns() - started > 45_000_000_000:
                    raise RuntimeError("passive TLS observation deadline exceeded")
                try:
                    if sock.recv(1):
                        raise RuntimeError("unexpected data on idle TLS socket")
                    outcome = "eof"
                except TimeoutError:
                    continue
                except (ConnectionAbortedError, ConnectionResetError, ssl.SSLEOFError) as exc:
                    outcome = type(exc).__name__
                break
            else:
                outcome = "not_observed"
            return {"started_ns": started, "ended_ns": time.monotonic_ns(), "outcome": outcome}
        finally:
            connection.close()

    def get(self, operation, url, headers):
        self.request_started_ns = None
        target = urlsplit(url)
        if target.scheme != "https" or target.hostname is None or target.port is None:
            raise ValueError("expected the owned HTTPS origin")
        if operation == "reuse":
            connection = self.idle_connection
            if connection is None or self.idle_target != (target.netloc, target.path):
                raise ValueError("transport target changed")
            if connection.sock is None:
                return {"closed_before_request": True}
            if connection.sock is not self.idle_socket:
                raise RuntimeError("guest TLS socket replaced")
        elif operation in ("prime", "hold"):
            connection = http.client.HTTPSConnection(target.hostname, target.port, timeout=30)
            connection.connect()
            connection.auto_open = 0
            if operation == "prime":
                self.idle_connection, self.idle_socket = connection, connection.sock
                self.idle_target = (target.netloc, target.path)
        else:
            raise ValueError("unknown transport operation")
        try:
            self.request_started_ns = time.monotonic_ns()
            connection.request("GET", target.path + "?" + target.query, headers=headers)
            with connection.getresponse() as response:
                expected = response.length
                body = response.read(4097)
                if len(body) > 4096:
                    connection.close()
                    raise ValueError("transport response exceeds 4096 bytes")
                if expected is not None and len(body) < expected:
                    raise http.client.IncompleteRead(body, expected - len(body))
                result = {"status": response.status, "body": body.decode()}
            if operation == "prime":
                result["kept_open"] = (
                    connection.sock is self.idle_socket and self.idle_socket is not None
                )
            return result
        except (
            http.client.RemoteDisconnected,
            http.client.IncompleteRead,
            ConnectionAbortedError,
            ConnectionResetError,
            BrokenPipeError,
            ssl.SSLEOFError,
        ) as exc:
            connection.close()
            return {"closed_during_request": type(exc).__name__}
        finally:
            if operation != "prime":
                connection.close()


def attributed_event(events, expected):
    """Match one HTTPS receipt including the connection assigned at the origin."""
    if len(events) != 1:
        raise RuntimeError("expected one TLS transport origin event")
    event = events[0]
    connection = event.get("origin_connection")
    if not isinstance(connection, str) or not re.fullmatch("[0-9a-f]{32}", connection):
        raise RuntimeError("missing origin TLS connection identity")
    if event != {**expected, "origin_connection": connection}:
        raise RuntimeError("TLS transport origin attribution mismatch")
    return event


def transport_outcome(observed, event, *, followup):
    """Distinguish an attributed response, an already closed socket and an interrupted request."""
    if (
        observed.get("status") == 200
        and event is not None
        and json.loads(observed["body"]) == event
    ):
        return "response_received"
    if observed == {"closed_before_request": True} and followup and event is None:
        return "socket_closed_before_request"
    if observed.get("closed_during_request") in (
        "RemoteDisconnected",
        "IncompleteRead",
        "ConnectionAbortedError",
        "ConnectionResetError",
        "BrokenPipeError",
        "SSLEOFError",
    ) and set(observed) == {"closed_during_request"}:
        return (
            "closed_after_origin_receipt" if event is not None else "closed_without_origin_receipt"
        )
    raise RuntimeError("unattributed TLS transport response")


async def measure_transport(
    guest, profile, client, mint, ip, host, reconcile, record, *, detach=None
):
    """Keep the origin response pending until exact profile readback or installed detach."""
    source = "current" if detach is not None else "edited"
    endpoint = "/provider/ok" if detach is not None else profile.endpoint_path
    row = {
        "transition": "provider_detach" if detach is not None else "description_only",
        "complete": False,
    }
    if detach is None:
        row["profile_edit"] = "description_only"
    else:
        row["fresh_refusal_observed_ns"] = None
    record("transport", row)
    async with held_transport(
        guest, mint, ip, host, reconcile, row, source=source, endpoint=endpoint
    ):
        if detach is None:
            await asyncio.to_thread(profile.update_description, client, record)
            row["exact_readback_ns"] = time.monotonic_ns()
        else:
            row["detach_started_ns"] = time.monotonic_ns()
            receipt = await detach()
            row["revoked_observed_ns"] = time.monotonic_ns()
            row["detach_receipt_id"] = receipt.receipt_id
    return row


class IdleTLS:
    """Bind one follow-up to the guest socket and the tagged origin control that primed it."""

    def __init__(self, guest, mint, host, row, *, source, endpoint):
        self.guest, self.row, self.source = guest, row, source
        marker = uuid.uuid4().hex
        row.update(case=marker, path=endpoint)
        self.path = endpoint + "?case=" + marker + "&transport="
        self.base = {
            "method": "GET",
            "host": host + ":8443",
            "port": 8443,
            "authorization_sha256": mint["authorization_sha256"],
        }
        self.url = "https://" + host + ":8443" + self.path

    def request(self, tag):
        return {**self.base, "path": self.path + tag}

    async def prime(self, reconcile, *, watch=False):
        await reconcile(expected=[])
        await self.guest.command(
            operation="watch" if watch else "prime", url=self.url + "prime", source=self.source
        )
        primed = await self.guest.request_result(self.source)
        idle = attributed_event(await reconcile(), self.request("prime"))
        if (
            transport_outcome(primed["guest"], idle, followup=False) != "response_received"
            or type(primed["guest"].get("kept_open")) is not bool
        ):
            raise RuntimeError("idle HTTPS connection did not return its control response")
        self.row.update(idle_guest=primed, idle_origin=idle)

    async def reuse(self):
        self.row["followup_started_ns"] = time.monotonic_ns()
        await self.guest.command(operation="reuse", url=self.url + "reuse", source=self.source)
        self.row["followup_guest"] = await self.guest.request_result(self.source)
        self.row["followup_observed_ns"] = time.monotonic_ns()

    def classify(self, arrivals):
        row = self.row
        observed = row["followup_guest"]["guest"]
        request = self.request("reuse")
        event = attributed_event(arrivals, request) if arrivals else None
        row["followup_origin"] = event
        allow_refusal = row["transition"] in ("provider_detach", "reauthorization")
        if allow_refusal and credential_observation(
            observed, arrivals, "credential_unavailable", request
        ):
            row["followup"] = "credential_unavailable"
        else:
            row["followup"] = transport_outcome(observed, event, followup=True)
        row["same_origin_connection"] = (
            event["origin_connection"] == row["idle_origin"]["origin_connection"]
            if event is not None
            else None
        )
        if (
            not row["idle_guest"]["guest"]["kept_open"]
            and row["followup"] != "socket_closed_before_request"
        ):
            raise RuntimeError("closed idle TLS connection was replaced")
        if allow_refusal:
            row["followup_credential_reached_origin"] = event is not None


@asynccontextmanager
async def held_transport(guest, mint, ip, host, reconcile, row, *, source, endpoint):
    """Bracket a transition with an admitted request and one follow-up on the primed socket."""
    idle = IdleTLS(guest, mint, host, row, source=source, endpoint=endpoint)
    row["guest_continuity_observed"] = None
    await idle.prime(reconcile)
    try:
        await guest.command(operation="hold", url=idle.url + "held", source=source)
        deadline = time.monotonic() + 10
        while True:
            arrivals = await reconcile()
            if arrivals:
                held = attributed_event(arrivals, idle.request("held"))
                break
            if time.monotonic() >= deadline:
                raise RuntimeError("TLS origin did not receive the held request")
            await asyncio.sleep(0.1)
        row["held_origin"] = held
        row["receipt_observed_ns"] = time.monotonic_ns()
        yield
    finally:
        row["release_started_ns"] = time.monotonic_ns()
        release = await asyncio.to_thread(
            origin_get, ip, "/__release_tls?case=" + row["case"], method="POST"
        )
        row["origin_released"] = release == {"released": True}
    if not row["origin_released"]:
        raise RuntimeError("TLS response was no longer held at the transition barrier")
    first = await guest.request_result(source)
    row["held_guest"] = first
    row["in_flight"] = transport_outcome(first["guest"], held, followup=False)
    await reconcile(expected=[])
    await idle.reuse()
    idle.classify(await reconcile())
    row.update(
        complete=True,
        guest_continuity_observed=row["in_flight"] == "response_received"
        and row["followup"] in ("response_received", "credential_unavailable"),
    )
