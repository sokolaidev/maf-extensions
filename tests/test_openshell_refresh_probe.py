"""Refresh evidence must bind the owned credential and exclude synthetic secret values."""

from __future__ import annotations

import hashlib
import importlib
import json
from pathlib import Path
from types import SimpleNamespace as NS
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

import pytest


@pytest.fixture
def probe(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts/experiments"))
    return importlib.import_module("openshell_refresh_probe")


def status_fixture():
    return NS(provider="provider", provider_id="physical-id", credential_key="TOKEN", strategy=4)


@pytest.mark.parametrize("count", [0, 2])
def test_ambiguous_refresh_status_is_refused(probe, count):
    with pytest.raises(RuntimeError):
        probe.select_refresh_status(
            NS(credentials=[status_fixture()] * count), "provider", "physical-id", "TOKEN", 4
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("provider", "other"),
        ("provider_id", "replacement"),
        ("credential_key", "OTHER"),
        ("strategy", 1),
    ],
)
def test_unrelated_status_never_proves_refresh(probe, field, value):
    status = status_fixture()
    setattr(status, field, value)
    with pytest.raises(RuntimeError):
        probe.select_refresh_status(NS(credentials=[status]), "provider", "physical-id", "TOKEN", 4)


def test_exact_credential_status_is_selected(probe):
    status = status_fixture()
    assert (
        probe.select_refresh_status(NS(credentials=[status]), "provider", "physical-id", "TOKEN", 4)
        is status
    )


def request_token(issuer, secret=None):
    body = urlencode(
        {
            "grant_type": "client_credentials",
            "client_id": "spike1797",
            "client_secret": secret or issuer.client_secret,
        }
    ).encode()
    with build_opener(ProxyHandler({})).open(Request(issuer.url, data=body), timeout=3) as response:
        return json.load(response)


def test_issuer_rotates_tokens_but_records_only_digests(probe, capsys):
    with probe.TokenIssuer() as issuer:
        first = request_token(issuer)
        second = request_token(issuer)
        assert first["access_token"] != second["access_token"]
        assert issuer.snapshot()["generation"] == 2
        assert (
            issuer.snapshot()["authorization_sha256"]
            == hashlib.sha256(("Bearer " + second["access_token"]).encode()).hexdigest()
        )
        assert all(event["valid_material"] for event in issuer.events)
        assert [event["grant_number"] for event in issuer.journal()] == [1, 1]
    evidence = json.dumps(issuer.events) + capsys.readouterr().out
    for secret in (issuer.client_secret, first["access_token"], second["access_token"]):
        assert secret not in evidence


@pytest.mark.parametrize("mode,code", [("temporarily_unavailable", 503), ("invalid_client", 400)])
def test_failed_refresh_never_changes_the_last_minted_value(probe, mode, code):
    with probe.TokenIssuer() as issuer:
        request_token(issuer)
        before = issuer.snapshot()
        issuer.configure(mode=mode)
        with pytest.raises(HTTPError) as exc:
            request_token(issuer)
        assert exc.value.code == code
        assert json.load(exc.value) == {"error": mode}
        assert issuer.snapshot() == before
        assert issuer.events[-1]["mode"] == mode


def test_wrong_client_material_never_mints_a_token(probe):
    with probe.TokenIssuer() as issuer:
        with pytest.raises(HTTPError) as exc:
            request_token(issuer, "wrong-secret")
        assert exc.value.code == 400
        assert issuer.snapshot() == {}
        assert issuer.events[-1]["valid_material"] is False


def test_reconfigured_client_rejects_the_previous_secret_and_redacts_both(probe, capsys):
    with probe.TokenIssuer() as issuer:
        original = issuer.client_secret
        first = request_token(issuer)
        before = issuer.snapshot()
        issuer.replace_client_secret()
        with pytest.raises(HTTPError) as rejected:
            request_token(issuer, original)
        assert json.load(rejected.value) == {"error": "invalid_client"}
        assert issuer.snapshot() == before
        second = request_token(issuer)
        assert issuer.snapshot()["generation"] == 2
        assert [event["valid_material"] for event in issuer.journal()] == [True, False, True]
        assert [event["grant_number"] for event in issuer.journal()] == [1, None, 2]
    evidence = json.dumps(issuer.journal()) + capsys.readouterr().out
    for secret in (original, issuer.client_secret, first["access_token"], second["access_token"]):
        assert secret not in evidence


def test_refresh_grant_replacement_rejects_stale_material_and_redacts_evidence(probe, capsys):
    with probe.TokenIssuer(refresh_token=True) as issuer:
        with pytest.raises(RuntimeError, match="client credentials"):
            issuer.replace_client_secret()

        def exchange(token):
            body = urlencode(
                {"grant_type": "refresh_token", "client_id": "spike1797", "refresh_token": token}
            ).encode()
            with build_opener(ProxyHandler({})).open(
                Request(issuer.url, data=body), timeout=3
            ) as response:
                return json.load(response)["access_token"]

        original = issuer.refresh_token
        first = exchange(original)
        with pytest.raises(RuntimeError, match="no rejected"):
            issuer.replace_grant()
        issuer.configure(mode="invalid_grant")
        with pytest.raises(HTTPError) as rejected:
            exchange(original)
        assert rejected.value.code == 400
        assert json.load(rejected.value) == {"error": "invalid_grant"}
        assert issuer.snapshot()["generation"] == 1
        issuer.replace_grant()
        replacement = issuer.refresh_token
        assert replacement != original
        with pytest.raises(HTTPError) as stale:
            exchange(original)
        assert json.load(stale.value) == {"error": "invalid_client"}
        with pytest.raises(HTTPError):
            request_token(issuer)
        second = exchange(replacement)
        assert first != second
        assert [row["grant_number"] for row in issuer.journal()] == [1, 1, None, None, 2]
        assert issuer.snapshot()["generation"] == 2
    evidence = json.dumps(issuer.journal()) + capsys.readouterr().out
    for secret in (original, replacement, first, second, issuer.client_secret):
        assert secret and secret not in evidence


@pytest.mark.parametrize("refresh_token", [False, True])
def test_refresh_profile_binds_declaration_configuration_and_status(
    probe, monkeypatch, refresh_token
):
    declared = []
    refresh = NS(
        material=NS(add=lambda **kwargs: declared.append(kwargs)),
        refresh_before=NS(),
        max_lifetime=NS(),
    )
    monkeypatch.setattr(
        probe.CredentialProfile,
        "build_profile",
        lambda *_: NS(credentials=[NS(refresh=refresh)]),
    )
    client = NS(
        scope="owned",
        pb=NS(
            PROVIDER_CREDENTIAL_REFRESH_STRATEGY_OAUTH2_REFRESH_TOKEN=3,
            PROVIDER_CREDENTIAL_REFRESH_STRATEGY_OAUTH2_CLIENT_CREDENTIALS=4,
            ConfigureProviderRefreshRequest=NS,
            GetProviderRefreshStatusRequest=NS,
        ),
    )
    monkeypatch.setattr(probe.CredentialProfile, "__init__", lambda self: None)
    with probe.TokenIssuer(refresh_token=refresh_token) as issuer:
        profile = probe.RefreshProfile(issuer)
        profile.provider, profile.provider_id, profile.env_key = "provider", "physical-id", "TOKEN"
        profile.build_profile(client)
        client.rpc = lambda method, request: request
        configured = profile.configure_refresh(client)
        key = "refresh_token" if refresh_token else "client_secret"
        assert declared == [
            {"name": "client_id", "required": True},
            {"name": key, "required": True, "secret": True},
        ]
        assert configured.secret_material_keys == [key]
        assert configured.material == {"client_id": "spike1797", key: getattr(issuer, key)}
        assert refresh.strategy == configured.strategy == (3 if refresh_token else 4)
        status = status_fixture()
        status.strategy = configured.strategy
        client.rpc = lambda *_: NS(credentials=[status])
        assert profile.refresh_status(client) is status
        status.strategy = 4 if refresh_token else 3
        with pytest.raises(RuntimeError, match="identity mismatch"):
            profile.refresh_status(client)
