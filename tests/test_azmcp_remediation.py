"""Exercise Azure MCP selection, offline replay and exact-image qualification."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import struct
import sys
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import azmcp_remediation as az  # noqa: E402
import plan_platform_remediation as planner  # noqa: E402
import platform_remediation as worker  # noqa: E402
from container_release import read, scan_result, write  # noqa: E402
from test_go_remediation import AT, IMAGE, finding, retained  # noqa: E402
from test_image_remediation import SOURCE  # noqa: E402
from test_platform_remediation import copy_checkout  # noqa: E402
from test_vendor_fix_evidence import feeds  # noqa: E402

pytestmark = pytest.mark.workflow
OLD, NEW = "4.0.0-beta.4", "4.0.0-beta.14"


def archive(value, version):
    name = f"YamlDotNet/{version}"
    project = f"azmcp/{value}"
    deps = json.dumps(
        {
            "runtimeTarget": {"name": "linux-x64"},
            "targets": {"linux-x64": {name: {}, project: {}}},
            "libraries": {name: {"type": "package"}, project: {"type": "project"}},
        }
    ).encode()
    binary = (
        struct.pack("<Q", 40 + len(deps))
        + az.SIGNATURE
        + deps
        + struct.pack("<IIIB12sQQ", 6, 0, 2, 12, b"example-id12", 40, len(deps))
    )
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as bundle:
        member = tarfile.TarInfo("package/dist/azmcp")
        member.size = len(binary)
        bundle.addfile(member, io.BytesIO(binary))
    return out.getvalue(), hashlib.sha256(binary).hexdigest()


def artifact(name, version, kind):
    return {
        "id": name,
        "name": name,
        "type": "dotnet",
        "version": version,
        "locations": [{"path": az.BINARY}],
        "metadata": {"type": kind},
        "purl": f"pkg:nuget/{name}@{version}",
    }


@pytest.fixture
def setup(tmp_path, monkeypatch):
    root, work = tmp_path / "source", tmp_path / "work"
    copy_checkout(ROOT, root)
    match = finding(az.BINARY, "YamlDotNet", "18.1.0", "18.1.2", "GHSA-r5w3-c3gf-w53h")
    match["artifact"] = artifact("YamlDotNet", "18.1.0", "package")
    path = retained(work / "evidence", [match], profile=az.PROFILE)
    sbom = read(path / "sbom.syft.json")
    sbom["artifacts"].append(artifact("azmcp", OLD, "project"))
    write(path / "sbom.syft.json", sbom)
    write(work / "receipt.json", {"source": SOURCE, "directories": [path.name]})
    monkeypatch.setattr(worker, "git", lambda *_: SOURCE)
    vendor = feeds(monkeypatch, work / "vendor-security")
    monkeypatch.setattr(planner.vendor_fix_evidence, "acquire", lambda _: vendor)
    return root, work, path


def prepare(setup, monkeypatch, *, current="18.1.0", candidate="18.1.2", corrupt=False):
    root, work, path = setup
    documents, versions, binaries = {}, {}, {}
    for value, package in [(OLD, current), (NEW, candidate)]:
        raw, binaries[value] = archive(value, package)
        url = f"{az.ARCHIVE}{value}.tgz"
        documents[url] = raw
        sha = hashlib.sha512(raw)
        versions[value] = {
            "name": az.PACKAGE,
            "version": value,
            "os": ["linux"],
            "cpu": ["x64"],
            "dist": {
                "tarball": url,
                "integrity": "sha512-" + base64.b64encode(sha.digest()).decode(),
            },
        }
        if value == OLD:
            write(root / az.MANIFEST, {"version": OLD, "url": url, "sha512": sha.hexdigest()})
    if corrupt:
        documents[f"{az.ARCHIVE}{NEW}.tgz"] += b"tampered"
    documents[az.INDEX] = json.dumps({"name": az.PACKAGE, "versions": versions}).encode()
    monkeypatch.setattr(az, "download", lambda url, limit: documents[url])
    expected = planner.acquire_plan(root, [path])
    write(work / "plan.json", expected)
    documents.clear()
    return binaries


def test_update_verifies_archive_and_replays_without_network(setup, monkeypatch):
    root, work, _ = setup
    binaries = prepare(setup, monkeypatch)
    expected, files = worker.validate(root, work)
    assert expected["affectedProfiles"] == [az.PROFILE]
    assert set(files) == {az.MANIFEST}
    assert az.pin(files[az.MANIFEST])["version"] == NEW
    (row,) = expected["findings"]
    assert row["owner"] == "azmcp" and row["target"] == "18.1.2"
    assert row["binarySha256"] == binaries[NEW]
    assert row["status"] == "update"
    (work / "azmcp-security" / f"{NEW}.json").write_bytes(b"{}")
    with pytest.raises(ValueError, match="hash changed"):
        worker.validate(root, work)


@pytest.mark.parametrize("candidate", ["18.1.0", "18.1.1", "18.2.0", "18.1.2-rc.1"])
def test_newer_owner_is_insufficient_without_compatible_fix(setup, monkeypatch, candidate):
    root, work, _ = setup
    prepare(setup, monkeypatch, candidate=candidate)
    expected, files = worker.validate(root, work)
    assert not files and not expected["affectedProfiles"]
    (row,) = expected["findings"]
    assert row["status"] == "no-compatible-owner-fix"
    assert row["checkedOwner"] == NEW and row["checkedDependency"] == candidate


def test_pinned_fix_selects_rebuild_without_repinning(setup, monkeypatch):
    root, work, path = setup
    sbom = read(path / "sbom.syft.json")
    sbom["artifacts"][1] = artifact("azmcp", "4.0.0-beta.3", "project")
    write(path / "sbom.syft.json", sbom)
    prepare(setup, monkeypatch, current="18.1.2", candidate="18.1.1")
    expected, files = worker.validate(root, work)
    assert not files and expected["affectedProfiles"] == [az.PROFILE]
    assert expected["findings"][0]["status"] == "source-pin-sufficient"


@pytest.mark.parametrize("change", ["duplicate", "path", "purl", "missing"])
def test_unmapped_component_never_contacts_registry(setup, monkeypatch, change):
    root, _, path = setup
    sbom = read(path / "sbom.syft.json")
    project = sbom["artifacts"][1]
    if change == "duplicate":
        sbom["artifacts"].append(project | {"id": "second"})
    elif change == "path":
        project["locations"].append({"path": "/other"})
    elif change == "purl":
        project["purl"] = "pkg:nuget/bicep@1.2.3"
    else:
        sbom["artifacts"].pop()
    write(path / "sbom.syft.json", sbom)
    monkeypatch.setattr(az, "download", lambda *_: pytest.fail("unexpected registry request"))
    expected = planner.acquire_plan(root, [path])
    assert expected["findings"][0]["status"] == "unmapped-azmcp-component"
    assert not expected["updates"] and "azmcpEvidence" not in expected


def test_corrupt_archive_fails_before_inspection(setup, monkeypatch):
    with pytest.raises(ValueError, match="integrity mismatch"):
        prepare(setup, monkeypatch, corrupt=True)


def test_dependency_text_outside_the_bundle_header_is_not_evidence():
    with pytest.raises(ValueError, match="signature"):
        az.dependencies(b'{"libraries":{"YamlDotNet/18.1.2":{}}}')
    with pytest.raises(ValueError, match="header"):
        az.dependencies(struct.pack("<Q", 2**63) + az.SIGNATURE)


def test_owner_must_preserve_existing_fixes_when_adding_coverage():
    rows = [
        {"publishedOwner": "4.0.0-beta.3", "component": name, "target": "1.2.3"}
        for name in ("One", "Two")
    ]
    metadata = {
        "receipt": {
            "before": {"version": OLD},
            "records": {OLD: {"binary": "a" * 64}, NEW: {"binary": "b" * 64}},
        },
        "after": {"version": NEW, "sha512": "f" * 128},
        "packages": {OLD: {"One": "1.2.3"}, NEW: {"Two": "1.2.4"}},
    }
    assert az.plan(rows, metadata) is None
    assert [row["status"] for row in rows] == ["source-pin-sufficient", "no-compatible-owner-fix"]
    metadata["packages"][NEW]["One"] = "1.2.4"
    update = az.plan(rows, metadata)
    assert update and update["after"] == NEW
    assert [row["status"] for row in rows] == ["source-pin-sufficient", "update"]
    assert all(row["ownerVersion"] == NEW for row in rows)


def test_registry_cannot_select_another_source_or_upgrade_line():
    before = {"version": OLD}
    index = {
        "name": az.PACKAGE,
        "versions": {
            "4.1.0": {},
            "5.0.0": {},
            "4.0.1-beta.1": {},
            "4.0.0-rc.1": {},
            NEW: {"deprecated": "old"},
        },
    }
    assert az.select(index, before) == before
    assert az.compatible(NEW, "4.0.0")
    assert not az.compatible("4.0.0", NEW)
    assert not az.compatible(NEW, OLD)
    index["versions"][NEW] = {
        "name": az.PACKAGE,
        "version": NEW,
        "cpu": ["x64"],
        "os": ["linux"],
        "dist": {"tarball": "https://example.com/other.tgz", "integrity": "sha512-abcd"},
    }
    with pytest.raises(ValueError, match="distribution"):
        az.select(index, before)


def runtime():
    return {
        "profile": az.PROFILE,
        "imageId": IMAGE,
        "passed": True,
        "containersRemaining": [],
        "azurePricing": {
            "backend": "docker",
            "imageId": IMAGE,
            "proxyImageId": IMAGE,
            "livePricingVerified": True,
            "containersRemaining": [],
            "networksRemaining": [],
            "checks": [{"probe": p, "denied": True} for p in ("unlisted-host", "post-method")]
            + [
                {
                    "priceType": p,
                    "checkedPricesIntegrity": "trusted",
                    "reportIntegrity": "untrusted",
                    "rows": 2,
                }
                for p in ("Reservation", "Consumption")
            ],
        },
    }


@pytest.mark.parametrize(
    "change", ["none", "digest", "package", "pricing", "new-finding", "database"]
)
def test_delivery_requires_fixed_inventory_live_pricing_and_rescan(setup, monkeypatch, change):
    root, work, path = setup
    binaries = prepare(setup, monkeypatch)
    expected, files = worker.validate(root, work)
    output = work / "results"
    for variant in ("baseline", "candidate"):
        directory = output / f"{variant}-{az.PROFILE}"
        inputs = expected["inputs"].copy()
        sbom = read(path / "sbom.syft.json")
        report = read(path / "grype.json")
        checks = runtime()
        if variant == "candidate":
            inputs.update(planner.file_hashes(files))
            version = "18.1.0" if change == "package" else "18.1.2"
            sbom["artifacts"] = [
                artifact("YamlDotNet", version, "package"),
                artifact("azmcp", NEW, "project"),
            ]
            sha = binaries[OLD if change == "digest" else NEW]
            sbom["files"] = [
                {
                    "location": {"path": az.BINARY},
                    "digests": [{"algorithm": "sha256", "value": sha}],
                }
            ]
            if change == "pricing":
                checks["azurePricing"]["checks"] = []
            if change == "new-finding":
                report["matches"][0]["vulnerability"]["id"] = "CVE-new"
                report["matches"][0]["artifact"] = sbom["artifacts"][0]
            else:
                report["matches"] = []
            if change == "database":
                report["descriptor"]["db"]["status"]["schemaVersion"] = "v6.1.11"
        write(directory / "sbom.syft.json", sbom)
        write(directory / "grype.json", report)
        write(directory / "assessment.json", scan_result(report, IMAGE, AT, sbom=sbom))
        write(directory / "runtime.json", checks)
        write(
            directory / "build.json",
            {"source_commit": SOURCE, "profile": az.PROFILE, "local_image_id": IMAGE},
        )
        write(directory / "vendor.json", [])
        write(
            directory / "qualification.json",
            {
                "schemaVersion": 1,
                "source": SOURCE,
                "profile": az.PROFILE,
                "variant": variant,
                "route": "upstream",
                "plan": planner.digest(work / "plan.json"),
                "inputs": inputs,
            },
        )
    if change in {"digest", "package", "pricing", "database"}:
        with pytest.raises(
            ValueError, match="Azure MCP inventory|pricing or enforcement|same scanner database"
        ):
            worker.qualify(root, work, output)
    else:
        result = worker.qualify(root, work, output)
        assert result["status"] == ("ready" if change == "none" else "unresolved")
