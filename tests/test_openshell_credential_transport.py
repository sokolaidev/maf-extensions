"""Check TLS keep-alive, the origin response barrier and attribution independently."""

from __future__ import annotations

import asyncio
import importlib
import json
import socket
import ssl
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest


@pytest.fixture
def probe(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts/experiments"))
    return importlib.import_module("openshell_credential_transport")


@pytest.fixture
def tls_origin(probe, monkeypatch, tmp_path):
    https = importlib.import_module("openshell_https_probe")
    tls_dir = tmp_path / "tls"
    https.prepare_native_tls(tls_dir, "10.23.45.67")
    host = "allowed.10.23.45.67.nip.io"
    original = socket.getaddrinfo
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda name, *args: original("127.0.0.1" if name == host else name, *args),
    )
    monkeypatch.setenv("SSL_CERT_FILE", str(tls_dir / "ca.pem"))
    return https, tls_dir, host


@pytest.mark.parametrize("path", ["/provider/first", "/provider/ok"])
def test_owned_tls_holds_one_response_while_a_separate_socket_stays_idle(probe, tls_origin, path):
    https, tls_dir, host = tls_origin
    gate = https.HeldTLSResponse()
    servers, events = https.native_tls_servers(tls_dir, ports=(0, 0, 0, 0), held_response=gate)
    port = servers[0].server_port
    transport = probe.GuestHTTPS()
    get = transport.get
    marker = "a" * 32
    url = f"https://{host}:{port}{path}?case={marker}&transport="
    try:
        prime = get("prime", url + "prime", {})
        assert prime["status"] == 200 and prime["kept_open"]
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(get, "hold", url + "held", {})
            try:
                deadline = time.monotonic() + 5
                while len(events) < 2 and not pending.done() and time.monotonic() < deadline:
                    time.sleep(0.01)
                assert len(events) == 2
                assert not gate.release("wrong")
                # Keep the idle TLS connection unused beyond the handshake timeout.
                with pytest.raises(TimeoutError):
                    pending.result(timeout=https.NATIVE_TLS_SOCKET_TIMEOUT + 0.5)
                assert not pending.done()
            finally:
                gate.release(marker)
            assert json.loads(pending.result(timeout=5)["body"]) == events[1]
        started = time.monotonic_ns()
        assert json.loads(get("reuse", url + "reuse", {})["body"]) == events[2]
        assert started <= transport.request_started_ns <= time.monotonic_ns()
        assert events[0]["origin_connection"] == events[2]["origin_connection"]
        assert events[0]["origin_connection"] != events[1]["origin_connection"]
    finally:
        if transport.idle_connection is not None:
            transport.idle_connection.close()
        for server in servers:
            server.shutdown()
            server.server_close()


def test_aborted_response_is_attributed_by_origin_receipt(probe, monkeypatch):
    connection = Mock()
    connection.getresponse.side_effect = ConnectionAbortedError
    monkeypatch.setattr(probe.http.client, "HTTPSConnection", Mock(return_value=connection))
    result = probe.GuestHTTPS().get("hold", "https://owned.test:8443/provider/first", {})
    assert result == {"closed_during_request": "ConnectionAbortedError"}
    assert probe.transport_outcome(result, None, followup=False) == "closed_without_origin_receipt"
    assert probe.transport_outcome(result, {"path": "/provider/first"}, followup=False) == (
        "closed_after_origin_receipt"
    )


@pytest.mark.parametrize(
    ("reads", "outcome"),
    [
        ([TimeoutError(), b""], "eof"),
        ([ConnectionResetError()], "ConnectionResetError"),
        ([ssl.SSLEOFError()], "SSLEOFError"),
        ([TimeoutError()], "not_observed"),
    ],
)
def test_passive_observer_stops_at_terminal_read_or_collection(probe, reads, outcome):
    transport = probe.GuestHTTPS()
    sock = Mock()
    transport.idle_socket = sock
    connection = transport.idle_connection = Mock(sock=sock)
    sock.recv.side_effect = reads
    before = time.monotonic_ns()
    result = transport.observe_close(lambda: sock.recv.call_count >= len(reads))
    assert before <= result["started_ns"] <= result["ended_ns"] <= time.monotonic_ns()
    assert result["outcome"] == outcome
    assert sock.recv.call_count == len(reads)
    connection.close.assert_called_once_with()
    connection.request.assert_not_called()


def test_passive_observer_rejects_replacement_and_unexpected_data(probe):
    transport = probe.GuestHTTPS()
    connection = transport.idle_connection = Mock()
    with pytest.raises(RuntimeError, match="missing passive TLS socket"):
        transport.observe_close(lambda: False)
    transport.idle_socket = connection.sock
    connection.sock.recv.return_value = b"x"
    with pytest.raises(RuntimeError, match="unexpected data"):
        transport.observe_close(lambda: False)
    connection.close.assert_called_once_with()


@pytest.mark.parametrize(
    "mode", ["announced_close", "idle_eof", "passive_eof", "truncated", "oversize"]
)
def test_real_guest_connection_faults(probe, tls_origin, mode):
    _, tls_dir, host = tls_origin
    requests = []
    accepted = []
    closed = threading.Event()

    class Server(HTTPServer):
        def get_request(self):
            sock, address = super().get_request()
            accepted.append(address)
            return sock, address

        def shutdown_request(self, request):
            super().shutdown_request(request)
            closed.set()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            requests.append(self.path)
            followup = len(requests) == 2
            truncated = followup and mode == "truncated"
            body = b"x" * 4097 if followup and mode == "oversize" else b"{}"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body) + int(truncated)))
            if mode == "announced_close":
                self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
            self.close_connection = (
                mode in ("announced_close", "idle_eof", "passive_eof") or followup
            )

        def log_message(self, format, *args):
            pass

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(tls_dir / "valid.pem", tls_dir / "valid.key")
    transport = probe.GuestHTTPS()
    with Server(("127.0.0.1", 0), Handler) as server:
        server.socket = context.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"https://{host}:{server.server_port}/provider/first"
        try:
            first = transport.get("prime", url + "?prime", {})
            assert first == {"status": 200, "body": "{}", "kept_open": mode != "announced_close"}
            if mode in ("announced_close", "idle_eof"):
                assert closed.wait(5)
            if mode == "passive_eof":
                deadline = time.monotonic() + 5
                observed = transport.observe_close(lambda: time.monotonic() >= deadline)
                assert observed["outcome"] in ("eof", "SSLEOFError", "ConnectionResetError")
            elif mode == "oversize":
                with pytest.raises(ValueError, match="4096"):
                    transport.get("reuse", url + "?reuse", {})
            else:
                started = time.monotonic_ns()
                result = transport.get("reuse", url + "?reuse", {})
                if mode == "announced_close":
                    assert result == {"closed_before_request": True}
                    assert transport.request_started_ns is None
                elif mode == "idle_eof":
                    assert started <= transport.request_started_ns <= time.monotonic_ns()
                    assert (
                        probe.transport_outcome(result, None, followup=True)
                        == "closed_without_origin_receipt"
                    )
                else:
                    assert result == {"closed_during_request": "IncompleteRead"}
                    assert (
                        probe.transport_outcome(result, {"path": requests[-1]}, followup=True)
                        == "closed_after_origin_receipt"
                    )
        finally:
            if transport.idle_connection is not None:
                transport.idle_connection.close()
            server.shutdown()
            thread.join(5)
    assert len(accepted) == 1
    expected = ["/provider/first?prime"]
    if mode in ("truncated", "oversize"):
        expected.append("/provider/first?reuse")
    assert requests == expected


@pytest.mark.parametrize("detaching", [False, True])
@pytest.mark.parametrize(
    "mode",
    [
        "reused",
        "refused",
        "refused_with_receipt",
        "wrong_refusal",
        "interrupted_before_receipt",
        "interrupted_after_receipt",
        "different_upstream",
        "closed",
        "early_close",
        "lost_response",
        "bad_receipt",
        "hold_write_failed",
        "edit_failed",
        "expired_hold",
        "extra_event",
    ],
)
def test_transition_is_bracketed_by_receipt_and_release(probe, monkeypatch, mode, detaching):
    order, events, rows = [], [], []
    current = {}
    first_id, other_id = "a" * 32, "b" * 32
    host = "owned.test"
    path = "/provider/ok" if detaching else "/provider/first"
    reference = "current" if detaching else "edited"
    change = "detach" if detaching else "edit"

    class Guest:
        async def command(self, *, operation, url, source):
            assert source == reference
            target = urlsplit(url)
            assert target.path == path
            marker = parse_qs(target.query)["case"][0]
            if current:
                assert marker == current["marker"]
            row = {
                "method": "GET",
                "path": target.path + "?" + target.query,
                "host": host + ":8443",
                "port": 8443,
                "authorization_sha256": "issuer",
                "origin_connection": other_id
                if operation == "hold" or mode == "different_upstream" and operation == "reuse"
                else first_id,
            }
            current.update(marker=marker, operation=operation, row=row)
            order.append(operation)
            if operation == "hold" and mode == "bad_receipt":
                row["authorization_sha256"] = "other"
            if operation != "reuse" or mode not in (
                "closed",
                "early_close",
                "refused",
                "wrong_refusal",
                "interrupted_before_receipt",
            ):
                events.append(row)
            if operation == "hold" and mode == "hold_write_failed":
                raise OSError("control stream close failed")
            if operation == "reuse" and mode == "extra_event":
                events.append(dict(row))

        async def request_result(self, source):
            assert source == reference
            op = current["operation"]
            if op == "hold":
                assert "release" in order
            if op == "reuse" and mode in ("closed", "early_close"):
                return {"guest": {"closed_before_request": True}}
            if op == "reuse" and mode in ("refused", "refused_with_receipt", "wrong_refusal"):
                error = "other" if mode == "wrong_refusal" else "credential_unavailable"
                return {"guest": {"status": 500, "body": json.dumps({"error": error})}}
            if op == "reuse" and mode.startswith("interrupted"):
                return {"guest": {"closed_during_request": "ConnectionResetError"}}
            if op == "hold" and mode == "lost_response":
                return {"guest": {"closed_during_request": "RemoteDisconnected"}}
            result = {"status": 200, "body": json.dumps(current["row"])}
            if op == "prime":
                result["kept_open"] = mode != "early_close"
            return {"guest": result}

    def edit(client, record):
        assert not detaching
        assert order == ["prime", "hold"]
        order.append("edit")
        if mode == "edit_failed":
            raise RuntimeError("write failed")

    async def detach():
        assert order == ["prime", "hold"]
        order.append("detach")
        if mode == "edit_failed":
            raise RuntimeError("detach unconfirmed")
        return NS(receipt_id="installed-detach")

    def release(ip, path, *, method):
        assert path == "/__release_tls?case=" + current["marker"] and method == "POST"
        order.append("release")
        return {"released": mode != "expired_hold"}

    async def reconcile(*, expected=None):
        out = list(events)
        events.clear()
        if expected is not None:
            assert out == expected
        return out

    monkeypatch.setattr(probe, "origin_get", release)
    profile = NS(endpoint_path="/provider/**" if detaching else path, update_description=edit)
    run = probe.measure_transport(
        Guest(),
        profile,
        None,
        {"authorization_sha256": "issuer"},
        "127.0.0.1",
        host,
        reconcile,
        lambda group, row: rows.append(row),
        detach=detach if detaching else None,
    )
    if mode == "hold_write_failed":
        with pytest.raises(OSError, match="control stream close failed"):
            asyncio.run(run)
        assert order == ["prime", "hold", "release"]
        assert rows[0]["origin_released"] and not rows[0]["complete"]
        return
    if mode in (
        "bad_receipt",
        "edit_failed",
        "expired_hold",
        "extra_event",
        "refused_with_receipt",
        "wrong_refusal",
    ) or (mode == "refused" and not detaching):
        with pytest.raises(RuntimeError):
            asyncio.run(run)
        assert "release" in order
        assert not rows[0]["complete"]
        assert rows[0]["guest_continuity_observed"] is None
        if mode == "bad_receipt":
            assert change not in order
        return
    assert asyncio.run(run) is rows[0]
    assert order == ["prime", "hold", change, "release", "reuse"]
    (row,) = rows
    assert row["complete"] and row["path"] == path
    if detaching:
        assert row["transition"] == "provider_detach" and "profile_edit" not in row
        assert row["detach_receipt_id"] == "installed-detach"
        assert row["receipt_observed_ns"] <= row["detach_started_ns"] <= row["revoked_observed_ns"]
        assert (
            row["revoked_observed_ns"] <= row["followup_started_ns"] <= row["followup_observed_ns"]
        )
        assert row["followup_credential_reached_origin"] is (row["followup_origin"] is not None)
    else:
        assert row["transition"] == row["profile_edit"] == "description_only"
        assert row["receipt_observed_ns"] <= row["exact_readback_ns"]
        assert "revoked_observed_ns" not in row
    assert row["guest_continuity_observed"] is (mode in ("reused", "different_upstream", "refused"))
    assert row["in_flight"] == (
        "closed_after_origin_receipt" if mode == "lost_response" else "response_received"
    )
    if mode == "refused":
        assert row["followup"] == "credential_unavailable" and row["followup_origin"] is None
        assert row["same_origin_connection"] is None
    elif mode == "interrupted_before_receipt":
        assert row["followup"] == "closed_without_origin_receipt"
        assert row["same_origin_connection"] is None
    elif mode == "interrupted_after_receipt":
        assert row["followup"] == "closed_after_origin_receipt"
        assert row["same_origin_connection"] is True
    elif mode in ("closed", "early_close"):
        assert row["followup"] == "socket_closed_before_request"
        assert row["same_origin_connection"] is None
    else:
        assert row["followup"] == "response_received"
        assert row["same_origin_connection"] == (mode != "different_upstream")
