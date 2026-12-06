"""Manifest generation from the policy file, checked on the host without a network."""

from __future__ import annotations

import copy
import hashlib
import io
import json
import sys
import zipfile
from email.message import Message
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPHandler, HTTPSHandler, OpenerDirector
from urllib.response import addinfourl

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import terraform_dependencies as prep  # noqa: E402
import terraform_manifest as generator  # noqa: E402

AZAPI_REVISION = "b" * 40
NETWORK_REVISION = "c" * 40
INTERFACES_REVISION = "d" * 40
ARCHIVE_TIME = (1980, 1, 1, 0, 0, 0)


def archive_bytes(files: dict[str, str]) -> bytes:
    """Build a zip that is the same bytes on every call, as a registry download is."""
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as bundle:
        for name, content in files.items():
            member = zipfile.ZipInfo(name, date_time=ARCHIVE_TIME)
            member.external_attr = 0o600 << 16
            bundle.writestr(member, content)
    return output.getvalue()


def test_archive_bytes_ignores_the_clock():
    with zipfile.ZipFile(io.BytesIO(archive_bytes({"x/main.tf": "terraform {}\n"}))) as bundle:
        assert [member.date_time for member in bundle.infolist()] == [ARCHIVE_TIME]


def sums(filename: str, digest: str) -> bytes:
    return f"0000000000000000000000000000000000000000000000000000000000000000  other.zip\n{digest}  {filename}\n".encode()


def routes() -> dict[str, bytes]:
    """Every request the generator makes for the full policy, with canned responses."""
    prefix = f"terraform-azurerm-avm-res-network-virtualnetwork-{NETWORK_REVISION}/"
    network = archive_bytes(
        {
            f"{prefix}main.tf": (
                "terraform {\n  required_providers {\n"
                '    azapi = { source = "Azure/azapi", version = "~> 2.4, ~> 2.12" }\n'
                '    modtm = { source = "Azure/modtm", version = "~> 0.3" }\n'
                '    random = { source = "hashicorp/random", version = "~> 3.5, ~> 3.6" }\n'
                "  }\n}\n"
                'module "interfaces" {\n  source  = "Azure/avm-utl-interfaces/azure"\n  version = "= 0.6.0"\n}\n'
                'module "peering" {\n  source = "./modules/peering"\n}\n'
                'module "subnet" {\n  source = "./modules/subnet"\n}\n'
            ),
            f"{prefix}modules/peering/main.tf": "terraform {}\n",
            f"{prefix}modules/subnet/main.tf": (
                'module "interfaces" {\n  source  = "Azure/avm-utl-interfaces/azure"\n  version = "= 0.6.0"\n}\n'
            ),
            f"{prefix}README.md": "docs are not configuration\n",
        }
    )
    interfaces_prefix = f"terraform-azure-avm-utl-interfaces-{INTERFACES_REVISION}/"
    interfaces = archive_bytes({f"{interfaces_prefix}main.tf": "terraform {}\n"})
    provider = {
        "filename": "terraform-provider-azapi_2.12.0_linux_amd64.zip",
        "download_url": (
            "https://github.com/Azure/terraform-provider-azapi/releases/download/v2.12.0/"
            "terraform-provider-azapi_2.12.0_linux_amd64.zip"
        ),
        "shasums_url": "https://github.com/Azure/terraform-provider-azapi/releases/download/v2.12.0/terraform-provider-azapi_2.12.0_SHA256SUMS",
        "shasum": "7" * 64,
    }
    return {
        "https://registry.terraform.io/v1/providers/azure/azapi/versions": json.dumps(
            {
                "versions": [
                    {"version": "2.13.0-rc1", "platforms": []},
                    {"version": "2.12.0", "platforms": [{"os": "linux", "arch": "amd64"}]},
                ]
            }
        ).encode(),
        "https://registry.terraform.io/v1/providers/azure/azapi/2.12.0/download/linux/amd64": json.dumps(
            provider
        ).encode(),
        provider["shasums_url"]: sums(provider["filename"], provider["shasum"]),
        "https://api.github.com/repos/Azure/terraform-provider-azapi": json.dumps(
            {"id": 409095307}
        ).encode(),
        "https://api.github.com/repos/Azure/terraform-provider-modtm": json.dumps(
            {"id": 680040111}
        ).encode(),
        "https://github.com/Azure/terraform-provider-modtm/releases/download/v0.4.0/terraform-provider-modtm_0.4.0_SHA256SUMS": sums(
            "terraform-provider-modtm_0.4.0_linux_amd64.zip", "6" * 64
        ),
        "https://registry.terraform.io/v1/providers/azure/modtm/versions": json.dumps(
            {"versions": [{"version": "0.4.0", "platforms": [{"os": "linux", "arch": "amd64"}]}]}
        ).encode(),
        "https://registry.terraform.io/v1/providers/azure/modtm/0.4.0/download/linux/amd64": json.dumps(
            {
                "filename": "terraform-provider-modtm_0.4.0_linux_amd64.zip",
                "download_url": "https://github.com/Azure/terraform-provider-modtm/releases/download/v0.4.0/terraform-provider-modtm_0.4.0_linux_amd64.zip",
                "shasums_url": "https://github.com/Azure/terraform-provider-modtm/releases/download/v0.4.0/terraform-provider-modtm_0.4.0_SHA256SUMS",
                "shasum": "6" * 64,
            }
        ).encode(),
        "https://registry.terraform.io/v1/providers/hashicorp/random/versions": json.dumps(
            {"versions": [{"version": "3.7.2", "platforms": [{"os": "linux", "arch": "amd64"}]}]}
        ).encode(),
        "https://registry.terraform.io/v1/providers/hashicorp/random/3.7.2/download/linux/amd64": json.dumps(
            {
                "filename": "terraform-provider-random_3.7.2_linux_amd64.zip",
                "download_url": "https://releases.hashicorp.com/terraform-provider-random/3.7.2/terraform-provider-random_3.7.2_linux_amd64.zip",
                "shasums_url": "https://releases.hashicorp.com/terraform-provider-random/3.7.2/SHA256SUMS",
                "shasum": "7b" * 32,
            }
        ).encode(),
        "https://releases.hashicorp.com/terraform-provider-random/3.7.2/SHA256SUMS": sums(
            "terraform-provider-random_3.7.2_linux_amd64.zip", "7b" * 32
        ),
        "https://registry.terraform.io/v1/modules/Azure/avm-res-network-virtualnetwork/azurerm/versions": json.dumps(
            {"modules": [{"versions": [{"version": "0.21.0"}, {"version": "0.22.2"}]}]}
        ).encode(),
        "https://registry.terraform.io/v1/modules/Azure/avm-utl-interfaces/azure/versions": json.dumps(
            {"modules": [{"versions": [{"version": "0.6.0"}]}]}
        ).encode(),
        "https://registry.terraform.io/v1/modules/Azure/avm-res-network-virtualnetwork/azurerm": json.dumps(
            {"namespace": "Azure", "name": "avm-res-network-virtualnetwork", "provider": "azurerm"}
        ).encode(),
        "https://registry.terraform.io/v1/modules/Azure/avm-utl-interfaces/azure": json.dumps(
            {"namespace": "Azure", "name": "avm-utl-interfaces", "provider": "azure"}
        ).encode(),
        "https://codeload.github.com/Azure/terraform-azurerm-avm-res-network-virtualnetwork/zip/"
        + NETWORK_REVISION: network,
        "https://codeload.github.com/Azure/terraform-azure-avm-utl-interfaces/zip/"
        + INTERFACES_REVISION: interfaces,
    }


def install(monkeypatch: pytest.MonkeyPatch, table: dict[str, bytes], gets: dict[str, str]) -> None:
    monkeypatch.setattr(generator, "http_bytes", lambda url, headers=None: table[url])
    monkeypatch.setattr(generator, "terraform_get", lambda url: gets[url])
    monkeypatch.setattr(generator, "dry_run", lambda document: None)


POLICY = {
    "schema": 1,
    "engine": "terraform",
    "providers": [
        {"address": "registry.terraform.io/azure/azapi", "constraint": "~> 2.12"},
        {"address": "registry.terraform.io/azure/modtm", "constraint": "= 0.4.0"},
        {"address": "registry.terraform.io/hashicorp/random", "constraint": "= 3.7.2"},
    ],
    "registry_modules": [
        {
            "source": "registry.terraform.io/Azure/avm-res-network-virtualnetwork/azurerm",
            "constraint": "= 0.22.2",
        },
        {"source": "registry.terraform.io/Azure/avm-utl-interfaces/azure", "constraint": "= 0.6.0"},
    ],
}
NETWORK_NAME = "avm-res-network-virtualnetwork-azurerm-0.22.2"
INTERFACES_NAME = "avm-utl-interfaces-azure-0.6.0"
GETS = {
    "https://registry.terraform.io/v1/modules/Azure/avm-res-network-virtualnetwork/azurerm/0.22.2/download": (
        f"git::https://github.com/Azure/terraform-azurerm-avm-res-network-virtualnetwork?ref={NETWORK_REVISION}"
    ),
    "https://registry.terraform.io/v1/modules/Azure/avm-utl-interfaces/azure/0.6.0/download": (
        f"git::https://github.com/Azure/terraform-azure-avm-utl-interfaces?ref={INTERFACES_REVISION}"
    ),
}


def generated(monkeypatch: pytest.MonkeyPatch, table: dict[str, bytes], policy=None) -> dict:
    install(monkeypatch, table, GETS)
    return generator.generate(copy.deepcopy(policy or POLICY))


def test_generation_resolves_pins_graphs_and_ids(monkeypatch):
    document = generated(monkeypatch, routes())
    prep.checked_manifest(document)
    assert document["providers"][0]["artifact"] == {
        "url": "https://github.com/Azure/terraform-provider-azapi/releases/download/v2.12.0/terraform-provider-azapi_2.12.0_linux_amd64.zip",
        "sha256": "7" * 64,
        "provenance": "Azure azapi v2.12.0 release SHA256SUMS matching registry download metadata",
        "github_repository_id": "409095307",
    }
    hashicorp = document["providers"][2]["artifact"]
    assert hashicorp["provenance"] == (
        "HashiCorp random 3.7.2 release SHA256SUMS matching registry download metadata"
    )
    assert "github_repository_id" not in hashicorp
    network, interfaces = document["registry_modules"]
    assert network["name"] == NETWORK_NAME
    assert network["graph"] == {
        ".": {
            "interfaces": {"registry": INTERFACES_NAME},
            "peering": {"local": "modules/peering"},
            "subnet": {"local": "modules/subnet"},
        },
        "modules/peering": {},
        "modules/subnet": {"interfaces": {"registry": INTERFACES_NAME}},
    }
    assert interfaces["graph"] == {".": {}}
    assert network["artifact"]["url"].endswith("/zip/" + NETWORK_REVISION)
    assert "excluded" not in document


def test_generation_is_deterministic(monkeypatch):
    text = generator.render(generated(monkeypatch, routes())) + "\n"
    again = generator.render(generated(monkeypatch, routes())) + "\n"
    assert text == again
    assert '"graph": {".": {}}' in text
    prep.checked_manifest(json.loads(text))


@pytest.mark.parametrize("engine", ["terraform", "opentofu"])
def test_multiple_provider_lines_generate_stable_pins(monkeypatch, tmp_path, engine):
    host = generator.REGISTRY_HOSTS[engine]
    address = f"{host}/hashicorp/azurerm"
    policy = {
        "schema": 1,
        "engine": engine,
        "providers": [
            {"address": address, "constraint": "~> 5.0"},
            {"address": address, "constraint": "~> 4.0"},
        ],
        "registry_modules": [],
    }
    lookups = []
    monkeypatch.setattr(
        generator,
        "provider_versions",
        lambda source, registry: lookups.append(source) or ["5.6.0", "4.9.0", "4.10.0"],
    )
    monkeypatch.setattr(
        generator,
        "resolve_provider",
        lambda source, version, registry: {
            "source": source,
            "version": version,
            "platform": "linux_amd64",
            "artifact": {
                "url": f"https://releases.hashicorp.com/terraform-provider-azurerm/{version}/terraform-provider-azurerm_{version}_linux_amd64.zip",
                "sha256": "a" * 64,
                "provenance": "test fixture",
            },
        },
    )
    document = generator.generate(policy)
    assert [item["version"] for item in document["providers"]] == ["4.10.0", "5.6.0"]
    assert lookups == [address]
    policy["providers"].reverse()
    assert generator.render(generator.generate(policy)) == generator.render(document)
    policy_path, output = tmp_path / "policy.json", tmp_path / "manifest.json"
    policy_path.write_text(json.dumps(policy))
    output.write_text(generator.render(document) + "\n")
    monkeypatch.setattr(generator, "dry_run", prep.checked_manifest)
    monkeypatch.setattr(
        sys, "argv", ["manifest", "--policy", str(policy_path), "--output", str(output), "--check"]
    )
    before = output.read_bytes()
    with pytest.raises(SystemExit) as exit_info:
        generator.main()
    assert exit_info.value.code == 0
    assert output.read_bytes() == before


def test_repeated_provider_constraint_is_refused_before_lookup(monkeypatch):
    policy = copy.deepcopy(OPENTOFU_POLICY)
    policy["providers"] *= 2
    monkeypatch.setattr(generator, "provider_versions", lambda *args: pytest.fail("lookup"))
    with pytest.raises(ValueError, match="duplicate provider in policy"):
        generator.generate(policy)


def test_different_constraints_resolving_to_one_version_are_refused(monkeypatch):
    policy = copy.deepcopy(OPENTOFU_POLICY)
    policy["providers"].append(
        {"address": policy["providers"][0]["address"], "constraint": "~> 3.9"}
    )
    install(monkeypatch, opentofu_routes(), {})
    with pytest.raises(
        ValueError, match="same version: registry.opentofu.org/hashicorp/random 3.9.1"
    ):
        generator.generate(policy)


@pytest.mark.parametrize(
    "requirements,expected",
    [
        (["~> 4.0"], "4.10.0"),
        ([">= 4.0"], "5.6.0"),
        ([">= 4.0", "< 5.0"], "4.10.0"),
        (["~> 3.0"], None),
        (["~> 4.0", "~> 5.0"], None),
    ],
)
def test_catalog_root_uses_union_of_policy_bounds_and_all_requirements(
    monkeypatch, requirements, expected
):
    address = "registry.terraform.io/hashicorp/azurerm"
    policy = {
        "schema": 1,
        "engine": "terraform",
        "providers": [
            {"address": address, "constraint": "~> 4.0"},
            {"address": address, "constraint": "~> 5.0"},
        ],
        "registry_modules": [],
    }
    resolution = generator.Resolution(policy)
    root = ("registry.terraform.io/Azure/example/azurerm", "1.0.0")
    monkeypatch.setattr(resolution, "tree", lambda key, entry, loaded: loaded.update({key: {"."}}))
    monkeypatch.setattr(resolution, "directory", lambda *args: ({}, {}, {}))
    monkeypatch.setattr(prep, "provider_needs", lambda *args: {address: requirements})
    monkeypatch.setattr(
        resolution, "provider", lambda source: ["3.9.0", "4.10.0", "5.6.0", "6.0.0"]
    )
    if expected is None:
        with pytest.raises(ValueError, match="no release"):
            resolution.root(root)
    else:
        assert resolution.root(root)[1] == {address: expected}


def test_a_checksum_disagreement_is_refused(monkeypatch):
    table = routes()
    for url, body in list(table.items()):
        if url.endswith("terraform-provider-azapi_2.12.0_SHA256SUMS"):
            table[url] = f"{'8' * 64}  terraform-provider-azapi_2.12.0_linux_amd64.zip\n".encode()
    with pytest.raises(ValueError, match="SHA256SUMS"):
        generated(monkeypatch, table)


def test_a_call_to_an_unlisted_module_is_refused(monkeypatch):
    policy = copy.deepcopy(POLICY)
    policy["registry_modules"] = policy["registry_modules"][:1]
    with pytest.raises(ValueError, match="does not list"):
        generated(monkeypatch, routes(), policy)


def test_a_nested_call_no_release_admits_is_refused(monkeypatch):
    table = routes()
    table[f"{REGISTRY_MODULES}/Azure/avm-utl-interfaces/azure/versions"] = json.dumps(
        {"modules": [{"versions": [{"version": "0.5.0"}, {"version": "0.6.0-rc1"}]}]}
    ).encode()
    policy = copy.deepcopy(POLICY)
    policy["registry_modules"][1]["constraint"] = "= 0.5.0"
    older = GETS[f"{REGISTRY_MODULES}/Azure/avm-utl-interfaces/azure/0.6.0/download"]
    monkeypatch.setitem(
        GETS, f"{REGISTRY_MODULES}/Azure/avm-utl-interfaces/azure/0.5.0/download", older
    )
    with pytest.raises(ValueError, match="no release satisfies"):
        generated(monkeypatch, table, policy)


def test_prereleases_are_never_pinned(monkeypatch):
    assert generator.newest_release(["2.13.0-rc1", "2.12.0"], "~> 2.12", "test") == "2.12.0"
    assert generator.newest_release(["2.13.0-rc1", "2.12.0"], "= 2.12.0", "test") == "2.12.0"
    with pytest.raises(ValueError, match="no release"):
        generator.newest_release(["2.13.0-rc1"], "= 2.13.0-rc1", "test")


@pytest.mark.parametrize(
    "arguments,message",
    [
        (None, "declared twice"),
        ({"source": None}, "dynamic source"),
        ({"source": "../outside"}, "escapes"),
        ({"source": "git::https://example.com/y"}, "unsupported source"),
        ({"source": "Azure/avm-x/azurerm//modules/sub", "version": "1.0.0"}, "does not list"),
        ({"source": "Azure/avm-utl-interfaces/azure"}, "does not pin"),
        ({"source": "Azure/avm-utl-interfaces/azure//modules/../x", "version": "0.6.0"}, "unclean"),
    ],
)
def test_calls_that_cannot_be_baked_are_refused(monkeypatch, arguments, message):
    install(monkeypatch, routes(), GETS)
    resolution = generator.Resolution(copy.deepcopy(POLICY))
    with pytest.raises(ValueError, match=message):
        resolution.edge(("registry.terraform.io/Azure/x/azurerm", "1.0.0"), ".", "x", arguments)


def test_a_subdirectory_call_resolves_to_a_release_and_entry(monkeypatch):
    table = routes()
    table[f"{REGISTRY_MODULES}/azure/avm-utl-interfaces/azure"] = table[
        f"{REGISTRY_MODULES}/Azure/avm-utl-interfaces/azure"
    ]
    install(monkeypatch, table, GETS)
    resolution = generator.Resolution(copy.deepcopy(POLICY))
    edge = resolution.edge(
        ("registry.terraform.io/Azure/x/azurerm", "1.0.0"),
        ".",
        "x",
        {"source": "azure/avm-utl-interfaces/azure//modules/x", "version": "~> 0.6.0"},
    )
    assert edge == {
        "registry": ("registry.terraform.io/Azure/avm-utl-interfaces/azure", "0.6.0"),
        "dir": "modules/x",
    }


def test_an_empty_called_directory_is_refused():
    prefix = f"terraform-x-{AZAPI_REVISION}/"
    data = archive_bytes({f"{prefix}main.tf": 'module "x" {\n  source = "./empty"\n}\n'})
    with pytest.raises(ValueError, match="no configuration"):
        generator.read_directory(data, prefix, "empty", "test")


REGISTRY_MODULES = "https://registry.terraform.io/v1/modules"


def catalog_routes() -> tuple[dict[str, bytes], dict[str, str]]:
    """A catalog of four roots: two usable, one needing an unapproved provider, one refused."""
    table = routes()
    gets = dict(GETS)
    listing = [
        ("avm-res-network-virtualnetwork", "azurerm"),
        ("avm-utl-interfaces", "azure"),
        ("avm-ptn-legacy", "azurerm"),
        ("avm-ptn-community", "azure"),
        ("avm-ptn-stateful", "azure"),
        ("avm-ptn-skipped", "azure"),
        ("unrelated", "azurerm"),
    ]
    table[f"{REGISTRY_MODULES}?namespace=Azure&limit=100&offset=0"] = json.dumps(
        {
            "modules": [
                {"namespace": "Azure", "name": name, "provider": system} for name, system in listing
            ],
            "meta": {},
        }
    ).encode()
    bodies = {
        "avm-ptn-legacy": (
            'terraform {\n  required_providers {\n    random = { source = "hashicorp/random", version = "~> 3.6" }\n  }\n}\n'
            'module "subnet" {\n  source  = "Azure/avm-res-network-virtualnetwork/azurerm//modules/subnet"\n  version = "0.21.0"\n}\n'
        ),
        "avm-ptn-community": 'resource "ephemeraltls_certificate" "x" {}\n'
        'terraform {\n  required_providers {\n    ephemeraltls = { source = "lonegunmanb/ephemeraltls" }\n  }\n}\n',
        "avm-ptn-stateful": "terraform {}\n",
        "avm-ptn-skipped": "terraform {}\n",
    }
    for name, main in bodies.items():
        revision = hashlib.sha256(name.encode()).hexdigest()[:40]
        prefix = f"terraform-azure-{name}-{revision}/"
        files = {f"{prefix}main.tf": main}
        if name == "avm-ptn-stateful":
            files[f"{prefix}terraform.tfstate"] = "{}"
        table[f"https://codeload.github.com/Azure/terraform-azure-{name}/zip/{revision}"] = (
            archive_bytes(files)
        )
        system = "azurerm" if name == "avm-ptn-legacy" else "azure"
        table[f"{REGISTRY_MODULES}/Azure/{name}/{system}"] = json.dumps(
            {"namespace": "Azure", "name": name, "provider": system}
        ).encode()
        table[f"{REGISTRY_MODULES}/Azure/{name}/{system}/versions"] = json.dumps(
            {"modules": [{"versions": [{"version": "1.0.0"}]}]}
        ).encode()
        gets[f"{REGISTRY_MODULES}/Azure/{name}/{system}/1.0.0/download"] = (
            f"git::https://github.com/Azure/terraform-azure-{name}?ref={revision}"
        )
    old_prefix = f"terraform-azurerm-avm-res-network-virtualnetwork-{'e' * 40}/"
    table[
        "https://codeload.github.com/Azure/terraform-azurerm-avm-res-network-virtualnetwork/zip/"
        + "e" * 40
    ] = archive_bytes(
        {
            f"{old_prefix}modules/subnet/main.tf": "terraform {}\n",
            f"{old_prefix}main.tf": "not read !",
        }
    )
    gets[f"{REGISTRY_MODULES}/Azure/avm-res-network-virtualnetwork/azurerm/0.21.0/download"] = (
        f"git::https://github.com/Azure/terraform-azurerm-avm-res-network-virtualnetwork?ref={'e' * 40}"
    )
    return table, gets


CATALOG_POLICY = {
    "schema": 1,
    "engine": "terraform",
    "providers": POLICY["providers"],
    "registry_modules": [],
    "catalog": {
        "namespace": "Azure",
        "prefixes": ["avm-"],
        "exclude": [
            {
                "source": "registry.terraform.io/Azure/avm-ptn-skipped/azure",
                "reason": "reviewed out",
            }
        ],
    },
}


def test_a_catalog_bakes_what_it_can_and_records_the_rest(monkeypatch):
    table, gets = catalog_routes()
    install(monkeypatch, table, gets)
    document = generator.generate(copy.deepcopy(CATALOG_POLICY))
    prep.checked_manifest(copy.deepcopy(document))
    names = [item["name"] for item in document["registry_modules"]]
    assert names == [
        "avm-ptn-legacy-azurerm-1.0.0",
        "avm-res-network-virtualnetwork-azurerm-0.21.0",
        NETWORK_NAME,
        INTERFACES_NAME,
    ]
    legacy, older = document["registry_modules"][:2]
    assert legacy["graph"] == {
        ".": {"subnet": {"registry": older["name"], "dir": "modules/subnet"}}
    }
    assert older["graph"] == {"modules/subnet": {}}
    reasons = {item["source"].split("/")[2]: item["reason"] for item in document["excluded"]}
    assert reasons.keys() == {"avm-ptn-community", "avm-ptn-stateful", "avm-ptn-skipped"}
    assert (
        "lonegunmanb/ephemeraltls, which the policy does not approve"
        in reasons["avm-ptn-community"]
    )
    assert (
        reasons["avm-ptn-stateful"]
        == "preparation refuses avm-ptn-stateful-azure-1.0.0: module-state"
    )
    assert reasons["avm-ptn-skipped"] == "reviewed out"


def test_version_exclusion_keeps_compatible_catalogue_and_nested_releases(monkeypatch):
    table, gets = catalog_routes()
    source = "registry.terraform.io/Azure/avm-utl-interfaces/azure"
    url = f"{REGISTRY_MODULES}/Azure/avm-utl-interfaces/azure/versions"
    table[url] = json.dumps(
        {"modules": [{"versions": [{"version": v} for v in ("0.6.0", "0.6.1")]}]}
    ).encode()
    install(monkeypatch, table, gets)
    policy = copy.deepcopy(CATALOG_POLICY)
    policy["catalog"]["exclude"].append(
        {"source": source, "version": "0.6.1", "reason": "requires a newer engine"}
    )
    result = generator.generate(policy)
    with pytest.raises(ValueError, match="no release"):
        generator.Resolution(policy).release(source, "= 0.6.1")
    assert any(p["name"] == INTERFACES_NAME for p in result["registry_modules"])
    assert not any(
        p["source"].casefold() == source.casefold() and p["version"] == "0.6.1"
        for p in result["registry_modules"]
    )
    assert {
        "source": source.casefold(),
        "version": "0.6.1",
        "reason": "requires a newer engine",
    } in result["excluded"]


def test_catalog_keeps_provider_picks_for_roots_on_different_lines(monkeypatch):
    table, gets = catalog_routes()
    for url, data in list(table.items()):
        if "avm-ptn-legacy/zip/" in url:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                files = {
                    name: archive.read(name).decode().replace('"~> 3.6"', '"~> 3.6.0"')
                    for name in archive.namelist()
                }
            table[url] = archive_bytes(files)
        if "/hashicorp/random/3.7.2/" in url or "/terraform-provider-random/3.7.2/" in url:
            table[url.replace("3.7.2", "3.6.0")] = data.replace(b"3.7.2", b"3.6.0")
    table["https://registry.terraform.io/v1/providers/hashicorp/random/versions"] = json.dumps(
        {
            "versions": [
                {"version": version, "platforms": [{"os": "linux", "arch": "amd64"}]}
                for version in ("3.6.0", "3.7.2")
            ]
        }
    ).encode()
    policy = copy.deepcopy(CATALOG_POLICY)
    policy["providers"].append(
        {"address": "registry.terraform.io/hashicorp/random", "constraint": "~> 3.6.0"}
    )
    install(monkeypatch, table, gets)
    document = generator.generate(policy)
    assert [
        item["version"] for item in document["providers"] if item["source"].endswith("/random")
    ] == ["3.6.0", "3.7.2"]
    names = {item["name"] for item in document["registry_modules"]}
    assert {"avm-ptn-legacy-azurerm-1.0.0", NETWORK_NAME} <= names
    assert not any("legacy" in item["source"] for item in document["excluded"])


def test_pin_changes_name_what_moved():
    previous = {
        "providers": [{"source": "p", "version": "1.0.0"}],
        "registry_modules": [{"source": "m", "version": "1.0.0"}],
    }
    document = {
        "providers": [{"source": "p", "version": "1.1.0"}],
        "registry_modules": [{"source": "m", "version": "1.0.0"}],
        "excluded": [{"source": "x", "version": "2.0.0", "reason": "r"}],
    }
    assert generator.pin_changes(previous, document) == [
        "provider p 1.1.0: added",
        "provider p 1.0.0: removed",
        "excluded x 2.0.0",
    ]
    assert generator.pin_changes(previous, previous) == ["no pins changed"]


TOFU_RELEASE = "https://github.com/opentofu/terraform-provider-random/releases/download/v3.9.1"
OPENTOFU_POLICY = {
    "schema": 1,
    "engine": "opentofu",
    "providers": [{"address": "registry.opentofu.org/hashicorp/random", "constraint": ">= 3.7.0"}],
    "registry_modules": [],
}


def opentofu_routes() -> dict[str, bytes]:
    """Every request a provider-only OpenTofu policy makes, with canned responses."""
    filename = "terraform-provider-random_3.9.1_linux_amd64.zip"
    return {
        "https://registry.opentofu.org/v1/providers/hashicorp/random/versions": json.dumps(
            {
                "versions": [
                    {"version": "3.9.1", "platforms": [{"os": "linux", "arch": "amd64"}]},
                    {"version": "3.10.0", "platforms": [{"os": "darwin", "arch": "arm64"}]},
                ]
            }
        ).encode(),
        "https://registry.opentofu.org/v1/providers/hashicorp/random/3.9.1/download/linux/amd64": json.dumps(
            {
                "filename": filename,
                "download_url": f"{TOFU_RELEASE}/{filename}",
                "shasums_url": f"{TOFU_RELEASE}/terraform-provider-random_3.9.1_SHA256SUMS",
                "shasum": "9b" * 32,
            }
        ).encode(),
        f"{TOFU_RELEASE}/terraform-provider-random_3.9.1_SHA256SUMS": sums(filename, "9b" * 32),
        "https://api.github.com/repos/opentofu/terraform-provider-random": json.dumps(
            {"id": 691499456}
        ).encode(),
    }


def test_an_opentofu_policy_pins_from_the_opentofu_registry(monkeypatch):
    install(monkeypatch, opentofu_routes(), {})
    document = generator.generate(copy.deepcopy(OPENTOFU_POLICY))
    prep.checked_manifest(copy.deepcopy(document))
    assert document["engine"] == "opentofu"
    assert document["modules"] == [] and document["registry_modules"] == []
    assert [(item["source"], item["version"]) for item in document["providers"]] == [
        ("registry.opentofu.org/hashicorp/random", "3.9.1")
    ]
    assert document["providers"][0]["artifact"]["github_repository_id"] == "691499456"


def test_platform_policy_keeps_its_pins_when_new_releases_appear(monkeypatch):
    directory = Path(__file__).resolve().parents[1] / "images/terraform-sandbox"
    policy = json.loads((directory / "dependencies.opentofu-platform.policy.json").read_text())
    manifest = json.loads((directory / "dependencies.opentofu-platform.json").read_text())
    pins = {item["source"]: item for item in manifest["providers"]}
    monkeypatch.setattr(
        generator, "provider_versions", lambda address, host: [pins[address]["version"], "999.0.0"]
    )
    monkeypatch.setattr(
        generator,
        "resolve_provider",
        lambda address, version, host: (
            copy.deepcopy(pins[address])
            if version == pins[address]["version"]
            else pytest.fail("platform pin moved")
        ),
    )
    assert generator.generate(policy) == manifest
    prep.checked_manifest(copy.deepcopy(manifest))
    assert manifest["modules"] == manifest["registry_modules"] == []


@pytest.mark.parametrize(
    "field",
    [
        {"registry_modules": [{"source": "registry.opentofu.org/a/b/c", "constraint": "= 1.0.0"}]},
        {"catalog": {"namespace": "Azure", "prefixes": ["avm-"]}},
    ],
)
def test_opentofu_registry_module_policies_are_accepted(field):
    policy = copy.deepcopy(OPENTOFU_POLICY) | field
    assert generator.Resolution(policy).host == "registry.opentofu.org"


def test_an_address_on_the_other_registry_is_refused():
    policy = copy.deepcopy(OPENTOFU_POLICY)
    policy["providers"][0]["address"] = "registry.terraform.io/hashicorp/random"
    with pytest.raises(ValueError, match="not a registry.opentofu.org address"):
        generator.Resolution(policy)


@pytest.mark.parametrize("engine", [None, "terragrunt", ["opentofu"], {"name": "opentofu"}])
def test_a_policy_names_a_supported_engine(engine):
    policy = copy.deepcopy(OPENTOFU_POLICY)
    if engine is None:
        del policy["engine"]
    else:
        policy["engine"] = engine
    with pytest.raises(ValueError, match="engine"):
        generator.Resolution(policy)


@pytest.mark.parametrize("namespace", [["Azure"], {"name": "Azure"}, 7])
def test_a_catalog_namespace_that_is_not_a_name_is_refused(namespace):
    policy = copy.deepcopy(CATALOG_POLICY)
    policy["catalog"] = dict(policy["catalog"], namespace=namespace)
    with pytest.raises(ValueError, match="catalog needs a namespace"):
        generator.Resolution(policy)


def test_every_request_names_this_client(monkeypatch):
    """The OpenTofu registry answers urllib's default agent with 403."""

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *arguments):
            return False

        def read(self, size):
            return b"{}"

    seen = []
    monkeypatch.setattr(
        generator, "urlopen", lambda request, timeout: seen.append(request) or Response()
    )
    generator.http_bytes("https://registry.opentofu.org/v1/providers/hashicorp/random/versions")
    generator.http_bytes("https://api.github.com/repos/opentofu/x", generator.github_headers())
    assert [request.get_header("User-agent") for request in seen] == [generator.USER_AGENT] * 2
    assert seen[1].get_header("Accept") == "application/vnd.github+json"


@pytest.mark.parametrize("catalog", [False, True])
def test_opentofu_generation_resolves_graphs_and_catalog_exclusions(monkeypatch, catalog):
    table, gets = catalog_routes() if catalog else (routes(), GETS)
    policy = copy.deepcopy(CATALOG_POLICY if catalog else POLICY)
    policy = json.loads(
        json.dumps(policy).replace("registry.terraform.io", "registry.opentofu.org")
    )
    policy["engine"] = "opentofu"
    listing = json.loads(
        table.get(f"{REGISTRY_MODULES}?namespace=Azure&limit=100&offset=0", b'{"modules": []}')
    )

    def tofu_url(url):
        parsed = urlsplit(url)
        if parsed.hostname != "registry.terraform.io":
            return url
        return parsed._replace(
            netloc="registry.opentofu.org", path=parsed.path.replace("/Azure/", "/azure/")
        ).geturl()

    converted = {tofu_url(url): value for url, value in table.items()}
    converted["https://api.opentofu.org/registry/docs/modules/index.json"] = json.dumps(
        {
            "modules": [
                {
                    "addr": {
                        "namespace": item["namespace"].lower(),
                        "name": item["name"],
                        "target": item["provider"],
                    }
                }
                for item in listing["modules"]
            ]
        }
    ).encode()
    gets = {tofu_url(url): value for url, value in gets.items()}
    install(monkeypatch, converted, gets)
    document = generator.generate(policy)
    prep.checked_manifest(document)
    assert document["registry_modules"]
    assert all(
        item["source"].partition("/")[0] == "registry.opentofu.org"
        for item in document["providers"] + document["registry_modules"]
    )
    assert generator.render(generator.generate(policy)) == generator.render(document)
    if catalog:
        assert {item["source"].split("/")[2] for item in document["excluded"]} == {
            "avm-ptn-community",
            "avm-ptn-stateful",
            "avm-ptn-skipped",
        }


@pytest.mark.parametrize("header", [True, False])
def test_module_download_accepts_header_and_json_location(monkeypatch, header):
    location = next(iter(GETS.values()))

    class Response(io.BytesIO):
        headers: dict[str, str]

    response = Response(json.dumps({"location": location}).encode())
    response.headers = {"X-Terraform-Get": location} if header else {}
    monkeypatch.setattr(OpenerDirector, "open", lambda *args, **kwargs: response)
    assert (
        generator.terraform_get("https://registry.opentofu.org/v1/modules/a/b/c/1.0.0/download")
        == location
    )


def test_generator_reads_opentofu_overrides_before_resolving_dependencies():
    data = archive_bytes(
        {
            "root/main.tf": 'module "x" { source = "unapproved" }',
            "root/main.tofu": 'module "x" {\n source = "Azure/network/azurerm"\n version = "1.0.0"\n}',
            "root/override.tofu": 'module "x" { version = "2.0.0" }',
        }
    )
    calls, _, _ = generator.read_directory(data, "root/", ".", "test", "opentofu")
    assert calls == {"x": {"source": "Azure/network/azurerm", "version": "2.0.0"}}


def test_opentofu_catalog_unions_verified_pins_and_resolves_its_own_graph(monkeypatch):
    table = routes()
    url = f"https://codeload.github.com/Azure/terraform-azurerm-avm-res-network-virtualnetwork/zip/{NETWORK_REVISION}"
    with zipfile.ZipFile(io.BytesIO(table[url])) as archive:
        files = {name: archive.read(name).decode() for name in archive.namelist()}
    prefix = f"terraform-azurerm-avm-res-network-virtualnetwork-{NETWORK_REVISION}/"
    files[prefix + "main.tofu"] = (
        'module "utility" {\n source = "Azure/avm-utl-interfaces/azure"\n version = "0.6.0"\n}'
    )
    table[url] = archive_bytes(files)
    terraform = generated(monkeypatch, table)
    host = generator.REGISTRY_HOSTS["opentofu"]
    policy = json.loads(json.dumps(CATALOG_POLICY).replace("registry.terraform.io", host))
    policy["engine"] = "opentofu"
    policy["catalog"]["terraform_catalog"] = "dependencies.terraform-avm.json"
    network, utility = terraform["registry_modules"]
    source = host + "/" + network["source"].partition("/")[2].lower()
    missing = f"{host}/azure/avm-ptn-skipped/azure"
    monkeypatch.setattr(generator, "catalog_sources", lambda *args: [source])

    native_versions = ["0.22.3"]

    def versions(address, host):
        if address == source:
            return native_versions
        raise HTTPError(address, 404, "Not Found", Message(), None)

    monkeypatch.setattr(generator, "module_versions", versions)
    native_location = f"git::https://github.com/Azure/terraform-azurerm-avm-res-network-virtualnetwork?ref={NETWORK_REVISION}"
    monkeypatch.setattr(generator, "terraform_get", lambda url: native_location)
    baseline = json.loads(json.dumps(terraform).replace("registry.terraform.io", host))
    baseline.update(engine="opentofu", registry_modules=[])
    result = generator.generate(policy, terraform_catalog=terraform, extend_catalog=baseline)
    modules = {item["name"]: item for item in result["registry_modules"]}
    assert set(modules) == {NETWORK_NAME, NETWORK_NAME.replace("0.22.2", "0.22.3"), INTERFACES_NAME}
    borrowed = modules[NETWORK_NAME]
    assert borrowed["source"] == source
    assert borrowed["artifact"]["sha256"] == network["artifact"]["sha256"]
    assert "version not listed" in borrowed["artifact"]["provenance"]
    assert borrowed["graph"] == {".": {"utility": {"registry": INTERFACES_NAME}}}
    assert modules[INTERFACES_NAME]["revision"] == utility["revision"]
    assert "HTTP 404" in modules[INTERFACES_NAME]["artifact"]["provenance"]
    assert result["excluded"] == [
        {"source": missing, "reason": "HTTP Error 404: Not Found: reviewed out"}
    ]
    assert generator.generate(policy, terraform_catalog=terraform, extend_catalog=result) == result
    native_versions.append("0.22.2")
    resolution = generator.Resolution(policy, terraform)
    resolution.available(source)
    key = source, "0.22.2"
    assert (
        resolution.archive(key)["provenance"] == "Registry 0.22.2 download resolves to this commit"
    )
    monkeypatch.setattr(
        generator, "terraform_get", lambda url: native_location.replace(NETWORK_REVISION, "e" * 40)
    )
    changed = generator.Resolution(policy, terraform)
    changed.available(source)
    assert changed.archive(key)["revision"] == NETWORK_REVISION
    assert "OpenTofu download differs" in changed.archive(key)["provenance"]

    monkeypatch.setattr(generator, "terraform_get", lambda url: native_location)
    table[url] += b"modified"
    with pytest.raises(RuntimeError, match="archive digest mismatch"):
        generator.generate(policy, terraform_catalog=terraform, extend_catalog=baseline)


def test_committed_opentofu_catalog_accounts_for_every_terraform_pin():
    directory = Path(__file__).resolve().parents[1] / "images/terraform-sandbox"
    terraform, opentofu = (
        prep.load_manifest((directory / f"dependencies.{engine}-avm.json").read_bytes())
        for engine in ("terraform", "opentofu")
    )
    policy = json.loads((directory / "dependencies.opentofu-avm.policy.json").read_text())
    excluded = {
        (item["source"], item["version"], item["reason"])
        for item in policy["catalog"]["exclude"]
        if "version" in item
    }
    recorded = {
        (item["source"], item.get("version"), item["reason"]) for item in opentofu["excluded"]
    }
    modules = {(item["source"], item["version"]): item for item in opentofu["registry_modules"]}
    for pin in terraform["registry_modules"]:
        source = "registry.opentofu.org/" + pin["source"].partition("/")[2].lower()
        key = source, pin["version"]
        if key in modules:
            assert modules[key]["revision"] == pin["revision"]
            assert modules[key]["artifact"]["sha256"] == pin["artifact"]["sha256"]
        else:
            assert any(row[:2] == key for row in excluded & recorded), key


@pytest.mark.parametrize("required", [False, True])
def test_unavailable_catalog_archive_is_excluded_but_explicit_module_fails(monkeypatch, required):
    table, gets = catalog_routes()
    install(monkeypatch, table, gets)
    original = generator.download_module

    def download(source, version, host):
        if "avm-res-network-virtualnetwork" in source:
            raise HTTPError(
                "https://codeload.github.com/Azure/missing", 404, "Not Found", Message(), None
            )
        return original(source, version, host)

    monkeypatch.setattr(generator, "download_module", download)
    policy = copy.deepcopy(CATALOG_POLICY)
    if required:
        policy["registry_modules"] = [POLICY["registry_modules"][0]]
        with pytest.raises(HTTPError):
            generator.generate(policy)
    else:
        document = generator.generate(policy)
        unavailable = {
            item["source"].split("/")[2] for item in document["excluded"] if "404" in item["reason"]
        }
        assert unavailable == {"avm-res-network-virtualnetwork", "avm-ptn-legacy"}
        assert [item["name"] for item in document["registry_modules"]] == [INTERFACES_NAME]


@pytest.mark.parametrize(
    "url",
    [
        "file:///tmp/module",
        "http://registry.opentofu.org/v1/modules/a/b/c/1.0.0/download",
        "https://registry.opentofu.org.invalid/v1/modules/a/b/c/1.0.0/download",
    ],
)
def test_module_download_refuses_unapproved_registry_before_opening(monkeypatch, url):
    monkeypatch.setattr(
        generator, "build_opener", lambda *args: pytest.fail("must refuse before opening")
    )
    with pytest.raises(ValueError, match="approved HTTPS registry"):
        generator.terraform_get(url)


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("host", generator.REGISTRY_HOSTS.values())
@pytest.mark.parametrize(
    "target",
    [
        "https://unapproved.invalid/v1/modules/a/b/c/1.0.0/download",
        "http://registry.opentofu.org/v1/modules/a/b/c/1.0.0/download",
        "https://registry.opentofu.org/v1/modules/a/b/c/1.0.0/download",
    ],
)
def test_module_download_refuses_redirect_before_contacting_target(monkeypatch, code, host, target):
    url = f"https://{host}/v1/modules/a/b/c/1.0.0/download"
    seen = []

    class RedirectResponse(addinfourl):
        msg = "Redirect"

    def respond(handler, request):
        seen.append(request.full_url)
        if len(seen) == 1:
            headers = Message()
            headers["Location"] = target
            return RedirectResponse(io.BytesIO(), headers, request.full_url, code)
        raise AssertionError("redirect target was contacted")

    monkeypatch.setattr(HTTPSHandler, "https_open", respond)
    monkeypatch.setattr(HTTPHandler, "http_open", respond)
    with pytest.raises(ValueError, match="metadata redirects are not allowed"):
        generator.terraform_get(url)
    assert seen == [url]
