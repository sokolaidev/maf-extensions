"""Proxy remediation qualifies one shared binary and two identical package recipes."""

from __future__ import annotations

import hashlib
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import image_remediation as remediation  # noqa: E402
import image_remediation_pr as publication  # noqa: E402
import plan_go_remediation as planner  # noqa: E402
import prepare_go_remediation as preparation  # noqa: E402
import proxy_go_remediation as proxy  # noqa: E402
from container_release import read, scan_result, write  # noqa: E402
from test_go_remediation import AT, IMAGE, MODULE, finding, retained  # noqa: E402

pytestmark = pytest.mark.workflow
SOURCE = "c" * 40
PROFILE = planner.PROXY
GUEST = planner.PROXY_BINARY
MOD = planner.PROXY_MANIFEST


@pytest.fixture
def mirrors(tmp_path):
    root = tmp_path / "source"
    for prefix in planner.PROXY_ROOTS:
        path = root / prefix
        (path / "dependencies").mkdir(parents=True)
        for name in (
            "iron.patch",
            "entrypoint.sh",
            "credential_gate.go",
            "credential_gate_test.go",
            "dependencies/imports.go",
            "dependencies/go.sum",
        ):
            (path / name).write_bytes(b"fixture\n")
        (path / "Dockerfile").write_bytes(
            b"FROM golang:1.26.10-alpine@sha256:" + b"a" * 64 + b" AS build\n"
            b"RUN git clone --branch v0.50.0 upstream\n"
        )
        (path / "dependencies/go.mod").write_bytes(
            b"module github.com/ironsh/iron-proxy\n\ngo 1.26.1\n\nrequire (\n"
            b"\tgolang.org/x/net v0.62.0\n\tgolang.org/x/text v0.43.0 // indirect\n"
            b"\texample.org/original v1.0.0\n)\n\n"
            b"replace example.org/original => example.org/fork v1.1.0\n"
        )
    return root


def matches():
    return [
        finding(GUEST, "stdlib", "go1.26.10", "1.26.12", "GO-2026-7037", "compiler"),
        finding(GUEST, MODULE, "v0.62.0", "0.64.0", "GO-2026-7051"),
        finding(GUEST, MODULE, "v0.62.0", "0.64.0", "GO-2026-7052"),
    ]


def resolve(root, requested):
    assert requested == {MODULE: "v0.64.0"}
    raw = (root / MOD).read_bytes().replace(b"v0.62.0", b"v0.64.0")
    return {"go.mod": raw.replace(b"v0.43.0", b"v0.44.0"), "go.sum": b"resolved\n"}


@pytest.fixture
def proposal(mirrors, tmp_path, monkeypatch):
    work = tmp_path / "work"
    directory = retained(work / "evidence", matches(), PROFILE)
    plan = planner.plan(mirrors, [directory])
    assert plan["affectedProfiles"] == [PROFILE]
    assert len(plan["updates"]) == 2
    assert not preparation.provider_requests(mirrors, plan)
    assert remediation.go_version(mirrors, plan) == ""
    write(work / "plan.json", plan)
    write(work / "receipt.json", {"source": SOURCE, "directories": [directory.name]})
    monkeypatch.setattr(proxy, "resolve", resolve)
    preparation.prepare(mirrors, [directory], plan, work / "proposal")
    return work


def test_replayed_fixes_are_mirrored_and_idempotent(mirrors, proposal):
    files = remediation.proposal_files(mirrors, proposal / "proposal")
    assert len(files) == 6
    for prefix in planner.PROXY_ROOTS:
        assert planner.GO_BUILDERS["1.26.12"].encode() in files[f"{prefix}/Dockerfile"]
        assert files[f"{prefix}/dependencies/go.mod"] == files[MOD]
        assert b"v0.44.0" in files[MOD]
        assert files[f"{prefix}/dependencies/go.sum"] == b"resolved\n"
    remediation.apply(mirrors, proposal / "proposal")
    plan = planner.plan(mirrors, [proposal / "evidence/evidence"])
    assert plan["updates"] == []
    assert {d["status"] for f in plan["findings"] for d in f["decisions"]} == {
        "override-already-sufficient"
    }


@pytest.mark.parametrize(
    "filename",
    ["Dockerfile", "dependencies/go.mod", "dependencies/go.sum", "dependencies/imports.go"],
)
def test_mirror_drift_refuses_planning(mirrors, tmp_path, filename):
    (mirrors / planner.PROXY_ROOTS[1] / filename).write_bytes(b"other")
    with pytest.raises(ValueError, match="mirrors differ"):
        planner.plan(mirrors, [retained(tmp_path, matches(), PROFILE)])


def test_wrong_binary_unknown_pin_and_unapproved_compiler_do_not_edit_sources(mirrors, tmp_path):
    items = [
        finding("/usr/local/bin/terraform"),
        finding(GUEST, "unused.invalid/go", artifact_id="unknown"),
        finding(GUEST, "stdlib", "go1.26.10", "1.26.99", artifact_id="compiler"),
    ]
    directory = retained(tmp_path, items, PROFILE)
    assert planner.plan(mirrors, [directory])["updates"] == []
    with pytest.raises(ValueError, match="independent"):
        planner.plan(mirrors, [directory, retained(tmp_path, name="terraform")])


@pytest.mark.parametrize("filename", ["Dockerfile", "dependencies/go.mod", "dependencies/go.sum"])
def test_rehashed_artifact_cannot_add_edits(mirrors, proposal, filename):
    path = f"{planner.PROXY_ROOTS[1]}/{filename}"
    directory = proposal / "proposal"
    metadata = read(directory / "proposal.json")
    (directory / "files" / path).write_bytes(b"unplanned")
    metadata["files"][path] = hashlib.sha256(b"unplanned").hexdigest()
    write(directory / "proposal.json", metadata)
    with pytest.raises(ValueError, match="Unexpected Go"):
        remediation.apply(mirrors, directory)
    assert b"v0.62.0" in (mirrors / MOD).read_bytes()


def test_resolver_cannot_change_go_directives_or_downgrade_companions(
    mirrors, proposal, monkeypatch
):
    for before, after in ((b"go 1.26.1", b"go 1.27.0"), (b"v0.44.0", b"v0.42.0")):

        def unsafe(root, requested, old=before, new=after):
            files = resolve(root, requested)
            files["go.mod"] = files["go.mod"].replace(old, new)
            return files

        monkeypatch.setattr(proxy, "resolve", unsafe)
        with pytest.raises(ValueError, match="proxy"):
            remediation.proposal_files(mirrors, proposal / "proposal")


def test_bot_defers_to_competing_pull(monkeypatch):
    client = publication.ProxyGitHub({MOD})
    assert client.branch != publication.BRANCH and client.title.startswith("fix:")
    monkeypatch.setattr(publication, "competing_source_pulls", lambda *_: [123])
    with pytest.raises(publication.EvidenceChanging, match="Competing proxy"):
        client.request("graphql", method="POST")


@pytest.fixture
def scans(mirrors, proposal, tmp_path, monkeypatch):
    results = tmp_path / "results"
    monkeypatch.setattr(remediation, "git", lambda *_: SOURCE)
    main = "github.com/ironsh/iron-proxy"
    for variant in ("baseline", "candidate"):
        directory = results / f"{variant}-{PROFILE}"
        baseline = variant == "baseline"
        compiler = "go1.26.10" if baseline else "go1.26.12"
        version = "v0.62.0" if baseline else "v0.64.0"
        source = tmp_path / variant
        shutil.copytree(mirrors, source)
        if not baseline:
            remediation.apply(source, proposal / "proposal")
        hashes = planner.proxy_inputs(source)[1]
        write(
            directory / "qualification.json",
            {
                "schemaVersion": 1,
                "source": SOURCE,
                "profile": PROFILE,
                "variant": variant,
                "plan": planner.digest(proposal / "plan.json"),
                "inputs": hashes,
            },
        )
        write(
            directory / "build.json",
            {"profile": PROFILE, "source_commit": SOURCE, "local_image_id": IMAGE},
        )
        write(
            directory / "runtime.json",
            {
                "profile": PROFILE,
                "imageId": IMAGE,
                "passed": True,
                "containersRemaining": [],
                "kind": "controlled-docker-consumer",
                "egressProxy": {
                    "networksRemaining": [],
                    "containersRemaining": [],
                    "observation": {"proxyImageId": IMAGE},
                    "runtime": {
                        "goVersion": compiler,
                        "modules": {MODULE: version, "example.org/original": "v1.0.0"},
                        "dependencyManifests": {
                            f"dependencies/{name}": hashes[
                                f"{planner.PROXY_ROOTS[0]}/dependencies/{name}"
                            ]
                            for name in planner.PROXY_DEPENDENCIES
                        },
                    },
                },
            },
        )
        evidence = proposal / "evidence/evidence"
        sbom = read(evidence / "sbom.syft.json")
        for item in sbom["artifacts"]:
            item["version"] = compiler if item["name"] == "stdlib" else version
        sbom["artifacts"].append(
            {
                "name": main,
                "version": "v0.50.0+dirty",
                "type": "go-module",
                "id": "main",
                "locations": [{"path": GUEST}],
                "metadata": {"mainModule": main, "goCompiledVersion": compiler},
            }
        )
        sbom["artifacts"].append(
            {
                "name": "example.org/fork",
                "version": "v1.1.0",
                "type": "go-module",
                "id": "fork",
                "locations": [{"path": GUEST}],
            }
        )
        report = read(evidence / "grype.json")
        if not baseline:
            report["matches"] = []
        write(directory / "grype.json", report)
        write(directory / "sbom.syft.json", sbom)
        write(directory / "assessment.json", scan_result(report, IMAGE, AT, sbom=sbom))

    return results


@pytest.mark.parametrize(
    ("runtime_pin", "sbom_pin"),
    [
        ("v0.43.0", "v0.43.0"),
        ("v0.43.0", "v0.44.0"),
        ("v0.44.0", "v0.43.0"),
        (None, "v0.44.0"),
        ("v0.44.0", None),
    ],
)
def test_inventoried_companions_must_match_both_sources(
    mirrors, proposal, scans, runtime_pin, sbom_pin
):
    directory = scans / f"candidate-{PROFILE}"
    runtime = read(directory / "runtime.json")
    sbom = read(directory / "sbom.syft.json")
    text = "golang.org/x/text"
    if runtime_pin:
        runtime["egressProxy"]["runtime"]["modules"][text] = runtime_pin
    if sbom_pin:
        sbom["artifacts"].append(
            {"name": text, "version": sbom_pin, "type": "go-module", "locations": [{"path": GUEST}]}
        )
    payload = remediation.proposal_files(mirrors, proposal / "proposal")
    hashes = read(directory / "qualification.json")["inputs"]
    plan = read(proposal / "plan.json")
    with pytest.raises(ValueError, match="module inventory"):
        proxy.verify_proxy(mirrors, payload, hashes, runtime, sbom, plan)


def test_proxy_qualification_requires_both_scans_and_exact_inventory(mirrors, proposal, scans):
    results = scans
    result = remediation.qualify(mirrors, proposal, results)
    assert result["kind"] == PROFILE and result["status"] == "ready"
    assert [row["targetedFindings"] for row in result["scans"]] == [3, 0]
    candidate = results / f"candidate-{PROFILE}"
    sbom = read(candidate / "sbom.syft.json")
    report = read(candidate / "grype.json")
    write(candidate / "grype.json", report | {"ignoredMatches": matches()})
    with pytest.raises(ValueError, match="filtered vulnerability report"):
        remediation.qualify(mirrors, proposal, results)
    retained_report = report | {"matches": matches()}
    write(candidate / "grype.json", retained_report)
    write(candidate / "assessment.json", scan_result(retained_report, IMAGE, AT, sbom=sbom))
    with pytest.raises(ValueError, match="Targeted findings"):
        remediation.qualify(mirrors, proposal, results)
    write(candidate / "grype.json", report)
    write(candidate / "assessment.json", scan_result(report, IMAGE, AT, sbom=sbom))
    runtime = read(candidate / "runtime.json")
    runtime["egressProxy"]["networksRemaining"] = ["leak"]
    write(candidate / "runtime.json", runtime)
    with pytest.raises(ValueError, match="runtime"):
        remediation.qualify(mirrors, proposal, results)
    runtime["egressProxy"]["networksRemaining"] = []
    write(candidate / "runtime.json", runtime)
    fork = next(a for a in sbom["artifacts"] if a["name"] == "example.org/fork")
    fork["version"] = "v1.0.0"
    write(candidate / "sbom.syft.json", sbom)
    with pytest.raises(ValueError, match="module inventory"):
        remediation.qualify(mirrors, proposal, results)
    fork["version"] = "v1.1.0"
    sbom["artifacts"] = [a for a in sbom["artifacts"] if a["name"] != MODULE]
    write(candidate / "sbom.syft.json", sbom)
    with pytest.raises(ValueError, match="module inventory"):
        remediation.qualify(mirrors, proposal, results)
