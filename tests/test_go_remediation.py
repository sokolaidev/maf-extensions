"""Image fixes bind binary ownership, source inputs and regenerated provider packages."""

from __future__ import annotations

import copy
import hashlib
import importlib.machinery
import io
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "images/terraform-sandbox"))
import build_providers as builder  # noqa: E402
import failed_release_remediation as failed  # noqa: E402
import go_remediation_worker as worker  # noqa: E402
import plan_go_remediation as planner  # noqa: E402
import prepare_go_remediation as preparation  # noqa: E402
from container_release import read, scan_result, write  # noqa: E402

pytestmark = pytest.mark.workflow
AT = "2026-11-06T12:00:00Z"
IMAGE = "sha256:" + "a" * 64
DIGEST = "sha256:" + "b" * 64
MODULE = "golang.org/x/net"


@pytest.fixture
def checkout(tmp_path):
    return copy_checkout(tmp_path / "checkout", ROOT)


def copy_checkout(root, source_root):
    directory = root / planner.CONTEXT
    directory.mkdir(parents=True)
    source = source_root / planner.CONTEXT
    shared = root / "images/wolfi-runtime"
    shared.mkdir()
    for name in ("APKBUILD", "package.sh"):
        shutil.copyfile(source_root / "images/wolfi-runtime" / name, shared / name)
    for path in [
        source / "image.json",
        source / "Dockerfile",
        source / "prepared.Dockerfile",
        *source.glob("dependencies.*.json"),
    ]:
        shutil.copyfile(path, directory / path.name)
    for path in directory.glob("*.json"):
        document = read(path)
        components = (
            document["engines"].values() if path.name == "image.json" else document["providers"]
        )
        for component in components:
            modules = component.get("source_build", {}).get("modules", {})
            for module, version in {
                MODULE: "v0.60.0",
                "github.com/klauspost/compress": "v1.19.1",
            }.items():
                if module in modules:
                    modules[module] = version
        write(path, document)
    return root


def finding(
    guest_path="/usr/local/bin/terraform",
    module=MODULE,
    installed="v0.60.0",
    fixed="0.62.0",
    identifier="GO-2026-6860",
    artifact_id="module-1",
):
    return {
        "artifact": {
            "id": artifact_id,
            "name": module,
            "version": installed,
            "type": "go-module",
            "locations": [{"path": guest_path}],
        },
        "vulnerability": {
            "id": identifier,
            "severity": "High",
            "fix": {"state": "fixed", "versions": [fixed]},
        },
    }


def retained(tmp_path, matches=None, profile="terraform-random", name="evidence"):
    directory = tmp_path / name
    matches = matches if matches is not None else [finding()]
    artifacts = {item["artifact"]["id"]: item["artifact"] for item in matches}
    sbom = {
        "source": {"type": "image", "metadata": {"imageID": IMAGE}},
        "artifacts": list(artifacts.values()),
    }
    report = {
        "source": {"type": "image", "target": {"imageID": IMAGE}},
        "descriptor": {
            "db": {
                "status": {
                    "valid": True,
                    "schemaVersion": "v6.1.10",
                    "built": AT,
                    "from": "https://grype.anchore.io/databases/example.tar.zst",
                }
            }
        },
        "matches": matches,
        "ignoredMatches": [],
    }
    assessment = scan_result(report, IMAGE, AT, sbom=sbom) | {"digest": DIGEST}
    candidate = {
        "profile": profile,
        "version": "0.2.3",
        "sourceCommit": "c" * 40,
        "sourceRef": "refs/heads/main",
        "attemptId": "123",
        "registryDigest": DIGEST,
        "assessedManifestDigest": DIGEST,
        "imageId": IMAGE,
    }
    write(directory / "grype.json", report)
    write(directory / "sbom.syft.json", sbom)
    write(directory / "observation.json", {"candidate": candidate, "assessment": assessment})
    return directory


@pytest.mark.parametrize("mismatch", [None, "sourceCommit", "manifest", "archive", "stale"])
def test_failed_preparation_authenticates_the_candidate_before_planning(
    checkout, tmp_path, monkeypatch, mismatch
):
    match = finding()
    match["vulnerability"]["severity"] = "Critical"
    original = retained(tmp_path, [match])
    observation = read(original / "observation.json")
    candidate, assessment = observation["candidate"], observation["assessment"]
    manifest = json.dumps({"config": {"digest": IMAGE}}).encode()
    candidate["assessedManifestDigest"] = candidate["registryDigest"] = (
        "sha256:" + hashlib.sha256(manifest).hexdigest()
    )
    run = {
        "id": 123,
        "run_attempt": 2,
        "status": "completed",
        "conclusion": "failure",
        "head_sha": candidate["sourceCommit"],
        "updated_at": "2026-11-09T12:00:00Z" if mismatch == "stale" else AT,
        "display_title": "Publish terraform-random:0.2.3 to public GHCR",
    }
    if mismatch == "sourceCommit":
        candidate["sourceCommit"] = "e" * 40
    with io.BytesIO() as raw:
        with zipfile.ZipFile(raw, "w") as archive:
            for name in ("sbom.syft.json", "grype.json"):
                archive.write(original / name, name)
            archive.writestr(
                "assessment.json",
                json.dumps({k: v for k, v in assessment.items() if k != "digest"}),
            )
            archive.writestr("candidate.json", json.dumps(candidate))
            archive.writestr("manifest.json", manifest + (b" " if mismatch == "manifest" else b""))
        data = raw.getvalue()
    artifact = {
        "name": "failed-preparation-123-2",
        "id": 7,
        "workflow_run": {"id": 123},
        "expired": False,
        "size_in_bytes": len(data),
        "digest": DIGEST if mismatch == "archive" else "sha256:" + hashlib.sha256(data).hexdigest(),
    }
    monkeypatch.setattr(failed, "run_artifacts", lambda *_: [artifact])
    monkeypatch.setattr(failed, "changed_inputs", lambda *_: [])
    monkeypatch.setattr(
        failed, "now", lambda: "2026-11-09T12:00:00Z" if mismatch == "stale" else AT
    )

    class Client:
        def request(self, endpoint):
            assert endpoint.endswith("/artifacts/7/zip")
            return data

    def restore():
        return failed.restore_candidate(
            Client(), checkout, "d" * 40, tmp_path, "terraform-random", run
        )

    if mismatch == "stale":
        assert restore() is None
    elif mismatch:
        with pytest.raises(ValueError, match="archive digest mismatch|differs from"):
            restore()
    else:
        restored = restore()
        assert restored is not None
        directory, identity = restored
        assert identity["attempt"] == 2 and identity["digest"] == artifact["digest"]
        assert planner.plan(checkout, [directory])["updates"][0]["after"] == "v0.62.0"


def test_failed_release_selection_ignores_forks_and_superseded_failures(monkeypatch):
    row = {
        "id": 123,
        "run_number": 10,
        "run_attempt": 1,
        "conclusion": "failure",
        "event": "workflow_dispatch",
        "head_branch": "main",
        "path": f".github/workflows/{failed.WORKFLOW}",
        "head_repository": {"full_name": failed.REPOSITORY},
        "display_title": "Publish opentofu-avm:0.4.2 to public GHCR",
    }
    newer = row | {"id": 124, "run_number": 11, "conclusion": "success"}
    fork = row | {"id": 125, "run_number": 12, "head_repository": {"full_name": "other/repo"}}
    proxy = row | {"id": 126, "display_title": "Publish egress-proxy:0.2.3 to public GHCR"}
    monkeypatch.setattr(failed, "action_listing", lambda *_: [fork, newer, row, proxy])
    assert failed.release_runs(failed.GitHub()) == {"opentofu-avm": newer, "egress-proxy": proxy}


def test_a_recent_rerun_cannot_supersede_a_later_dispatch_outside_the_lookback(monkeypatch):
    profile = "opentofu-avm"
    rerun = {
        "id": 123,
        "run_number": 10,
        "run_attempt": 2,
        "conclusion": "failure",
        "event": "workflow_dispatch",
        "head_branch": "main",
        "path": f".github/workflows/{failed.WORKFLOW}",
        "head_repository": {"full_name": failed.REPOSITORY},
        "display_title": f"Publish {profile}:0.4.2 to public GHCR",
        "created_at": "2026-11-01T00:00:00Z",
        "updated_at": AT,
    }
    newer = rerun | {
        "id": 124,
        "run_number": 11,
        "run_attempt": 1,
        "conclusion": "success",
        "created_at": "2026-11-02T00:00:00Z",
        "updated_at": "2026-11-02T00:05:00Z",
    }
    client = failed.GitHub()

    def request(endpoint):
        if endpoint.endswith("/runs/123"):
            return json.dumps(rerun).encode()
        cutoff = endpoint.partition("created=%3E%3D")[2].partition("&")[0]
        runs = [run for run in (newer, rerun) if run["created_at"] >= cutoff]
        return json.dumps({"total_count": len(runs), "workflow_runs": runs}).encode()

    monkeypatch.setattr(failed, "now", lambda: AT)
    monkeypatch.setattr(client, "request", request)
    assert failed.release_runs(client, "123")[profile] == newer


def test_missing_trigger_is_rejected_before_selecting_a_release(monkeypatch):
    monkeypatch.setattr(failed, "action_listing", lambda *_: [])
    with pytest.raises(ValueError, match="missing from release workflow history"):
        failed.release_runs(failed.GitHub(), "123")


def test_old_failed_release_does_not_restore_expired_artifacts(tmp_path, monkeypatch):
    run = {"status": "completed", "conclusion": "failure", "updated_at": "2026-11-01T12:00:00Z"}
    monkeypatch.setattr(failed, "now", lambda: AT)
    assert (
        failed.restore_candidate(failed.GitHub(), tmp_path, "d" * 40, tmp_path, "opentofu-avm", run)
        is None
    )


def provider_path(provider):
    return (
        f"/opt/maf-terraform/mirror/{provider['source']}/{provider['version']}/"
        f"{provider['platform']}/terraform-provider-{provider['source'].rsplit('/', 1)[-1]}"
        f"_v{provider['version']}_x5"
    )


def provider(root):
    return read(root / planner.CONTEXT / "dependencies.terraform.json")["providers"][0]


def built(provider, work):
    files = {
        "go.mod": json.dumps(provider["source_build"]["modules"], sort_keys=True).encode(),
        "go.sum": b"verified-module-checksums",
        "LICENSE": b"license",
        "terraform-provider-random_v3.9.1": b"compiled-provider",
    }
    hashes = {name: hashlib.sha256(raw).hexdigest() for name, raw in files.items()}
    record = {
        "builder": "SOKOLAI",
        "source": provider["source"],
        "version": provider["version"],
        "upstream_artifact": provider["artifact"],
        "inputs": {
            key: value
            for key, value in provider["source_build"].items()
            if key not in {"sha256", "module_files"}
        },
        "files": hashes,
    }
    files["build.json"] = json.dumps(record).encode()
    return builder.package(files), {name: hashes[name] for name in ("go.mod", "go.sum")}


def test_engine_and_provider_occurrences_are_updated_independently(checkout, tmp_path):
    item = provider(checkout)
    match = finding()
    match["artifact"]["locations"].append({"path": provider_path(item)})
    directory = retained(tmp_path, [match])
    proposal = planner.plan(checkout, [directory])
    assert {update["path"] for update in proposal["updates"]} >= {
        planner.RECIPE,
        f"{planner.CONTEXT}/dependencies.terraform.json",
    }
    assert all(update["after"] == "v0.62.0" for update in proposal["updates"])
    assert proposal["affectedProfiles"] == sorted(planner.PROVIDER_MANIFESTS)
    assert planner.plan(checkout, [directory, directory]) == proposal


def test_multiple_findings_take_the_highest_required_fix(checkout, tmp_path):
    matches = [finding(fixed="0.61.0", identifier="GO-first"), finding(fixed="0.62.0")]
    directory = retained(tmp_path, matches)
    proposal = planner.plan(checkout, [directory])
    assert proposal["updates"][0]["after"] == "v0.62.0"
    assert len(proposal["findings"]) == 2


@pytest.mark.parametrize(
    "installed,versions,wanted",
    [
        ("v0.60.0", ["0.62.0", "0.61.0", "1.0.0"], "v0.62.0"),
        ("v1.19.2", ["1.20.2"], "v1.20.2"),
        ("v1.19.2", ["2.0.0", "1.20.0-rc.1", "1.19.1"], None),
        ("v1.19.2", [], None),
    ],
)
def test_stable_fix_selection_does_not_cross_major_or_downgrade(installed, versions, wanted):
    assert planner.fixed_version(installed, {"state": "fixed", "versions": versions}) == wanted


@pytest.mark.parametrize(
    "change,status",
    [
        (lambda m: m["vulnerability"]["fix"].update(state="unknown"), "no-compatible-fix"),
        (lambda m: m["vulnerability"]["fix"].update(versions=None), "no-compatible-fix"),
        (lambda m: m["vulnerability"]["fix"].update(versions=["1.0.0"]), "no-compatible-fix"),
        (
            lambda m: m["artifact"].update(version="v0.60.1-0.20260101000000-abcdef"),
            "unsupported-version",
        ),
        (lambda m: m["artifact"].update(name="stdlib"), "unsupported-component"),
        (lambda m: m["artifact"].update(type="apk"), "unsupported-component"),
        (lambda m: m["artifact"].update(name="-exec/attack"), "unsupported-component"),
        (lambda m: m["artifact"].update(locations=[]), "unmapped-binary"),
        (
            lambda m: m["artifact"].update(locations=[{"path": "/usr/local/bin/tofu"}]),
            "unmapped-binary",
        ),
    ],
)
def test_unsupported_findings_are_retained_without_changes(checkout, tmp_path, change, status):
    match = finding()
    change(match)
    proposal = planner.plan(checkout, [retained(tmp_path, [match])])
    assert proposal["updates"] == []
    assert proposal["findings"][0]["decisions"][0]["status"] == status


@pytest.mark.parametrize(
    "fault",
    [
        "image",
        "sbom",
        "digest",
        "assessed-manifest",
        "database",
        "ignored",
        "observation",
        "component",
        "location",
        "duplicate-id",
    ],
)
def test_inconsistent_evidence_is_refused(checkout, tmp_path, fault):
    directory = retained(tmp_path)
    report, sbom, observation = (
        read(directory / name) for name in ("grype.json", "sbom.syft.json", "observation.json")
    )
    if fault == "image":
        report["source"]["target"]["imageID"] = DIGEST
    elif fault == "sbom":
        sbom["source"]["metadata"]["imageID"] = DIGEST
    elif fault == "digest":
        observation["assessment"]["digest"] = IMAGE
    elif fault == "assessed-manifest":
        observation["candidate"]["assessedManifestDigest"] = IMAGE
    elif fault == "database":
        report["descriptor"]["db"]["status"]["valid"] = False
    elif fault == "ignored":
        report["ignoredMatches"] = report["matches"]
    elif fault == "observation":
        observation["assessment"]["findings"] = []
    elif fault == "component":
        sbom["artifacts"][0]["version"] = "v0.1.0"
    elif fault == "location":
        sbom["artifacts"][0]["locations"] = [{"path": "/somewhere/else"}]
    elif fault == "duplicate-id":
        sbom["artifacts"].append(copy.deepcopy(sbom["artifacts"][0]))
    for name, value in (
        ("grype.json", report),
        ("sbom.syft.json", sbom),
        ("observation.json", observation),
    ):
        write(directory / name, value)
    with pytest.raises(ValueError):
        planner.plan(checkout, [directory])


def test_evidence_preserves_the_complete_validated_identity(tmp_path):
    directory = retained(tmp_path)
    observation = read(directory / "observation.json")
    observation["candidate"].update(buildInputsSha256=IMAGE, preparationEvidenceSha256=DIGEST)
    write(directory / "observation.json", observation)
    identity, _, _ = planner.evidence(directory)
    assert all(identity[key] == value for key, value in observation["candidate"].items())


def test_existing_override_is_not_downgraded_or_called_a_verified_fix(checkout, tmp_path):
    recipe = read(checkout / planner.RECIPE)
    recipe["engines"]["terraform"]["source_build"]["modules"][MODULE] = "v0.63.0"
    write(checkout / planner.RECIPE, recipe)
    proposal = planner.plan(checkout, [retained(tmp_path)])
    assert proposal["updates"] == []
    assert proposal["findings"][0]["decisions"][0]["status"] == "override-already-sufficient"


def test_existing_override_on_another_minor_line_still_receives_its_fix(checkout, tmp_path):
    recipe = read(checkout / planner.RECIPE)
    recipe["engines"]["terraform"]["source_build"]["modules"][MODULE] = "v1.20.1"
    write(checkout / planner.RECIPE, recipe)
    match = finding(installed="v1.19.1")
    match["vulnerability"]["fix"]["versions"] = ["1.19.2", "1.20.2"]
    proposal = planner.plan(checkout, [retained(tmp_path, [match])])
    assert proposal["updates"][0]["after"] == "v1.20.2"


@pytest.mark.parametrize("reverse", [False, True])
def test_conflicting_target_majors_are_refused(checkout, tmp_path, reverse):
    directories = [
        retained(tmp_path, [finding(module="example.com/dep", installed=old, fixed=new)], name=name)
        for old, new, name in [("v0.9.0", "0.10.0", "zero"), ("v1.0.0", "1.1.0", "one")]
    ]
    with pytest.raises(ValueError, match="Conflicting target majors"):
        planner.plan(checkout, list(reversed(directories)) if reverse else directories)


def test_required_companion_updates_propagate_to_shared_locks(checkout, tmp_path, monkeypatch):
    original = read(checkout / planner.CONTEXT / "dependencies.terraform.json")
    original["providers"][0]["source_build"]["modules"]["golang.org/x/crypto"] = "v0.57.0"
    for name in ("dependencies.terraform.json", "dependencies.terraform-avm.json"):
        document = read(checkout / planner.CONTEXT / name)
        for item in document["providers"]:
            if item["source"] == original["providers"][0]["source"]:
                item["source_build"]["modules"]["golang.org/x/crypto"] = "v0.57.0"
        write(checkout / planner.CONTEXT / name, document)
    write(checkout / planner.CONTEXT / "dependencies.shared.json", original)
    directory = retained(tmp_path, [finding(provider_path(provider(checkout)))])
    expected = planner.plan(checkout, [directory])
    calls = []

    def build(item, work, tooling):
        calls.append(item)
        item["source_build"]["modules"]["golang.org/x/crypto"] = "v0.58.0"
        return built(item, work)

    monkeypatch.setattr(preparation, "rebuild", build)
    destination = tmp_path / "proposal"
    preparation.prepare(checkout, [directory], expected, destination)
    assert len(calls) == 1
    report = read(destination / "proposal.json")
    assert len(report["companionUpdates"]) == 3
    for change in report["companionUpdates"]:
        assert change["before"] == "v0.57.0"
        assert change["after"] == "v0.58.0"
        item = read(destination / "files" / change["path"])["providers"][int(change["owner"])]
        assert item["source_build"]["modules"][change["module"]] == change["after"]


@pytest.mark.parametrize("fault", [None, "downgrade", "major", "replacement", "missing"])
def test_companion_resolution_uses_go_graph_and_refuses_unsafe_changes(
    tmp_path, monkeypatch, fault
):
    requested = {MODULE: "v0.62.0", "golang.org/x/crypto": "v0.57.0"}
    selected = {MODULE: "v0.62.0", "golang.org/x/crypto": "v0.58.0"}
    if fault == "downgrade":
        selected[MODULE] = "v0.60.0"
    if fault == "major":
        selected[MODULE] = "v1.0.0"
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        assert kwargs["cwd"] == tmp_path
        assert kwargs["env"]["GOTOOLCHAIN"] == "local"

    def output(command, **kwargs):
        commands.append(command)
        if len(commands) == 1:
            return json.dumps({"Path": MODULE, "Version": "v0.60.0"})
        rows: list[dict[str, object]] = [
            {"Path": name, "Version": version} for name, version in sorted(selected.items())
        ]
        if fault == "replacement":
            rows[0]["Replace"] = {"Dir": "/other"}
        if fault == "missing":
            rows.pop()
        return "\n".join(json.dumps(row) for row in rows)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(subprocess, "check_output", output)
    if fault is None:
        assert (
            preparation.resolve_modules(requested, tmp_path, {"GOTOOLCHAIN": "local"}) == selected
        )
        assert commands[1] == [
            "go",
            "mod",
            "edit",
            *[f"-require={n}@{v}" for n, v in sorted(requested.items())],
        ]
        assert commands[0] == commands[2] == ["go", "list", "-m", "-json", "all"]
    else:
        with pytest.raises(ValueError):
            preparation.resolve_modules(requested, tmp_path, {"GOTOOLCHAIN": "local"})


def test_remediation_build_resolves_companions_before_exact_pin_verification(tmp_path, monkeypatch):
    item = provider(ROOT)
    item["source_build"]["modules"] = {MODULE: "v0.62.0", "golang.org/x/crypto": "v0.57.0"}
    calls = []

    def output(command, **kwargs):
        if command == ["go", "env", "GOVERSION"]:
            return item["source_build"]["go_version"]
        if command[-1] == "all":
            return "\n".join(
                json.dumps({"Path": name, "Version": version})
                for name, version in {MODULE: "v0.62.0", "golang.org/x/crypto": "v0.58.0"}.items()
            )
        return json.dumps({"Version": "v0.1.0"})

    def run(command, **kwargs):
        calls.append(command)
        if command[:2] == ["go", "get"]:
            assert "golang.org/x/crypto@v0.58.0" in command
        assert command[:2] != ["go", "build"]

    monkeypatch.setattr(builder.subprocess, "check_output", output)
    monkeypatch.setattr(builder.subprocess, "run", run)
    monkeypatch.setattr(builder.prep, "fetch", lambda *a, **kw: b"source")
    monkeypatch.setattr(builder, "unpack", lambda *a: None)
    monkeypatch.setattr(worker.importlib.util, "module_from_spec", lambda *_: builder)
    monkeypatch.setattr(importlib.machinery.SourceFileLoader, "exec_module", lambda *_: None)
    with pytest.raises(ValueError, match="security dependency mismatch"):
        worker.build(item, tmp_path)
    assert calls[0][:3] == ["go", "mod", "edit"]
    assert ["go", "mod", "verify"] in calls


@pytest.mark.parametrize("source_version", ["v0.63.0", "v1.0.0"])
def test_remediation_preserves_source_graph_requirements(tmp_path, monkeypatch, source_version):
    selected = {MODULE: source_version}
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        for flag in command[3:]:
            name, version = flag.removeprefix("-require=").split("@")
            selected[name] = version

    def output(command, **kwargs):
        commands.append(command)
        return json.dumps({"Path": MODULE, "Version": selected[MODULE]})

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(subprocess, "check_output", output)
    if source_version == "v1.0.0":
        with pytest.raises(ValueError, match="Unsafe"):
            preparation.resolve_modules({MODULE: "v0.62.0"}, tmp_path, {})
        assert all(command[:3] != ["go", "mod", "edit"] for command in commands)
    else:
        assert preparation.resolve_modules({MODULE: "v0.62.0"}, tmp_path, {}) == selected
        assert selected[MODULE] == source_version


@pytest.mark.parametrize("sum_exists", [False, True])
@pytest.mark.parametrize("fail", [False, True])
def test_resolver_restores_module_files_for_builder_replay(tmp_path, monkeypatch, sum_exists, fail):
    original = {"go.mod": b"original module bytes\r\n", "go.sum": b"original sums\r\n"}
    (tmp_path / "go.mod").write_bytes(original["go.mod"])
    if sum_exists:
        (tmp_path / "go.sum").write_bytes(original["go.sum"])
    selected = "v0.60.0"

    def output(command, **kwargs):
        (tmp_path / "go.sum").write_bytes(b"extra graph checksums")
        return json.dumps({"Path": MODULE, "Version": selected})

    def run(command, **kwargs):
        nonlocal selected
        (tmp_path / "go.mod").write_bytes(b"resolved requirements")
        selected = "v0.62.0"
        if fail:
            raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(subprocess, "check_output", output)
    if fail:
        with pytest.raises(subprocess.CalledProcessError):
            preparation.resolve_modules({MODULE: "v0.62.0"}, tmp_path, {})
    else:
        assert preparation.resolve_modules({MODULE: "v0.62.0"}, tmp_path, {}) == {MODULE: "v0.62.0"}
    assert (tmp_path / "go.mod").read_bytes() == original["go.mod"]
    if sum_exists:
        assert (tmp_path / "go.sum").read_bytes() == original["go.sum"]
    else:
        assert not (tmp_path / "go.sum").exists()


def test_shared_provider_locks_are_rebuilt_once_and_keep_upstream_identity(
    checkout, tmp_path, monkeypatch
):
    original = read(checkout / planner.CONTEXT / "dependencies.terraform.json")
    duplicate = checkout / planner.CONTEXT / "dependencies.shared.json"
    write(duplicate, original)
    directory = retained(tmp_path, [finding(provider_path(provider(checkout)))])
    expected = planner.plan(checkout, [directory])
    calls = []

    def build(item, work, tooling):
        calls.append(copy.deepcopy(item))
        return built(item, work)

    monkeypatch.setattr(preparation, "rebuild", build)
    destination = tmp_path / "proposal"
    preparation.prepare(checkout, [directory], expected, destination)
    assert len(calls) == 1
    proposed = read(destination / "files" / planner.CONTEXT / "dependencies.terraform.json")
    assert read(destination / "files" / planner.CONTEXT / "dependencies.shared.json") == proposed
    before, after = original["providers"][0], proposed["providers"][0]
    assert before["artifact"] == after["artifact"]
    assert before["source_build"]["revision"] == after["source_build"]["revision"]
    assert after["source_build"]["modules"][MODULE] == "v0.62.0"
    assert after["source_build"]["sha256"] != before["source_build"]["sha256"]
    assert after["source_build"]["module_files"] != before["source_build"]["module_files"]
    assert read(checkout / planner.CONTEXT / "dependencies.terraform.json") == original
    assert read(destination / "proposal.json")["qualification"] == "pending-image-build-and-rescan"


@pytest.fixture
def sharded_proposal(checkout, tmp_path, monkeypatch):
    original = read(checkout / planner.CONTEXT / "dependencies.terraform.json")
    write(checkout / planner.CONTEXT / "dependencies.shared.json", original)
    directory = retained(tmp_path, [finding(provider_path(provider(checkout)))])
    expected = planner.plan(checkout, [directory])
    calls = []

    def rebuild(item, work, tooling):
        calls.append(copy.deepcopy(item))
        return built(item, work)

    monkeypatch.setattr(preparation, "rebuild", rebuild)
    requests = preparation.provider_requests(checkout, expected)
    assert len(requests) == 1
    shards = tmp_path / "shards"
    for shard in requests:
        preparation.build_shard(checkout, [directory], expected, shard, shards)
    return checkout, directory, expected, shards, calls


def test_sharded_assembly_matches_local_preparation(sharded_proposal, tmp_path):
    checkout, directory, expected, shards, calls = sharded_proposal
    assembled, local = tmp_path / "assembled", tmp_path / "local"
    preparation.prepare(checkout, [directory], expected, assembled, shards=shards)
    assert len(calls) == 1
    preparation.prepare(checkout, [directory], expected, local)
    assert len(calls) == 2
    for path in local.rglob("*"):
        if path.is_file():
            assert (assembled / path.relative_to(local)).read_bytes() == path.read_bytes()


@pytest.mark.parametrize(
    "fault",
    [
        "missing",
        "extra",
        "duplicate",
        "plan",
        "request",
        "archive",
        "modules",
        "downgrade",
        "major",
        "hashes",
        "stale-source",
    ],
)
def test_sharded_assembly_refuses_incomplete_or_changed_results(sharded_proposal, tmp_path, fault):
    checkout, directory, expected, shards, calls = sharded_proposal
    shard = next(shards.iterdir())
    record = read(shard / "result.json")
    if fault == "missing":
        shutil.rmtree(shard)
    elif fault == "extra":
        (shards / "unexpected").mkdir()
    elif fault == "duplicate":
        shutil.copytree(shard, shards / "duplicate")
    elif fault == "archive":
        (shard / "provider.zip").write_bytes(b"changed")
    elif fault == "stale-source":
        path = checkout / planner.RECIPE
        path.write_bytes(path.read_bytes() + b"\n")
    else:
        if fault in {"plan", "request"}:
            record[fault] = "0" * 64
        elif fault == "modules":
            record["modules"]["example.com/unplanned"] = "v1.0.0"
        elif fault in {"downgrade", "major"}:
            record["modules"][MODULE] = "v0.1.0" if fault == "downgrade" else "v1.0.0"
        else:
            record["moduleFiles"]["go.mod"] = "0" * 64
        write(shard / "result.json", record)
    destination = tmp_path / "proposal"
    with pytest.raises((ValueError, builder.prep.Refused)):
        preparation.prepare(checkout, [directory], expected, destination, shards=shards)
    assert not destination.exists() and len(calls) == 1


def test_engine_only_proposal_assembles_without_workers(checkout, tmp_path, monkeypatch):
    monkeypatch.setattr(
        preparation, "resolve_engine", lambda _, config, __: config["source_build"]["modules"]
    )
    directory = retained(tmp_path)
    expected = planner.plan(checkout, [directory])
    assert preparation.provider_requests(checkout, expected) == {}
    shards = tmp_path / "shards"
    shards.mkdir()
    monkeypatch.setattr(preparation, "rebuild", lambda *_: pytest.fail("unexpected compilation"))
    destination = tmp_path / "proposal"
    preparation.prepare(checkout, [directory], expected, destination, shards=shards)
    assert read(destination / "proposal.json")["providers"] == []


def test_workers_preserve_distinct_build_inputs_and_companions(checkout, tmp_path, monkeypatch):
    duplicate = read(checkout / planner.CONTEXT / "dependencies.terraform.json")
    duplicate["providers"][0]["source_build"]["modules"]["golang.org/x/crypto"] = "v0.57.0"
    name = f"{planner.CONTEXT}/dependencies.shared.json"
    write(checkout / name, duplicate)
    directory = retained(tmp_path, [finding(provider_path(provider(checkout)))])
    expected = planner.plan(checkout, [directory])
    requests = preparation.provider_requests(checkout, expected)
    assert len(requests) == 2

    def rebuild(item, work, tooling):
        modules = item["source_build"]["modules"]
        if "golang.org/x/crypto" in modules:
            modules["golang.org/x/crypto"] = "v0.58.0"
        return built(item, work)

    monkeypatch.setattr(preparation, "rebuild", rebuild)
    shards, destination = tmp_path / "shards", tmp_path / "proposal"
    for shard in reversed(requests):
        preparation.build_shard(checkout, [directory], expected, shard, shards)
    preparation.prepare(checkout, [directory], expected, destination, shards=shards)
    shared = read(destination / "files" / name)["providers"][0]
    assert shared["source_build"]["modules"]["golang.org/x/crypto"] == "v0.58.0"
    assert read(destination / "proposal.json")["companionUpdates"] == [
        {
            "path": name,
            "owner": "0",
            "module": "golang.org/x/crypto",
            "before": "v0.57.0",
            "after": "v0.58.0",
        }
    ]


def test_workers_recompute_plan_and_reject_unknown_requests(checkout, tmp_path):
    directory = retained(tmp_path, [finding(provider_path(provider(checkout)))])
    expected = planner.plan(checkout, [directory])
    with pytest.raises(ValueError, match="Unknown provider shard"):
        preparation.build_shard(checkout, [directory], expected, "../other", tmp_path / "shards")
    expected["updates"][0]["after"] = "v0.63.0"
    with pytest.raises(ValueError, match="stale or modified"):
        preparation.build_shard(checkout, [directory], expected, "unused", tmp_path / "shards")


@pytest.mark.parametrize(
    "changed", ["build_providers.py", "terraform_dependencies.py", "runner.py"]
)
def test_builder_uses_verified_tooling_despite_transient_checkout_edits(
    checkout, tmp_path, monkeypatch, changed
):
    tooling = tmp_path / "tooling"
    for name in (*planner.TOOLING, f"{planner.CONTEXT}/runner.py"):
        target = tooling / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)
    item = provider(checkout)
    item["source_build"]["modules"][MODULE] = "v0.62.0"
    data, hashes = built(item, tmp_path)
    builder_path = tooling / planner.CONTEXT / "build_providers.py"
    builder_path.write_text(
        "import sys\nfrom pathlib import Path\n"
        "sys.path.insert(0, str(Path(__file__).resolve().parents[2]))\n"
        "from scripts import terraform_dependencies\n"
        "def build(provider, work, **kwargs):\n"
        f"    return {data!r}, {hashes!r}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(planner, "ROOT", tooling)
    monkeypatch.setattr(preparation, "ROOT", tooling)
    directory = retained(tmp_path, [finding(provider_path(item))])
    expected = planner.plan(checkout, [directory])
    actual_rebuild = preparation.rebuild
    path = tooling / (
        f"scripts/{changed}"
        if changed == "terraform_dependencies.py"
        else f"{planner.CONTEXT}/{changed}"
    )
    original = path.read_bytes()

    def build(*args):
        monkeypatch.delitem(sys.modules, "scripts", raising=False)
        monkeypatch.delitem(sys.modules, "scripts.terraform_dependencies", raising=False)
        path.write_text("raise AssertionError('transient tooling executed')\n", encoding="utf-8")
        try:
            return actual_rebuild(*args)
        finally:
            path.write_bytes(original)

    monkeypatch.setattr(preparation, "rebuild", build)
    destination = tmp_path / "proposal"
    preparation.prepare(checkout, [directory], expected, destination)
    package = read(destination / "proposal.json")["providers"][0]["package"]
    assert (destination / package).read_bytes() == data


def test_tooling_snapshot_hashes_the_bytes_it_copies(tmp_path, monkeypatch):
    expected = {name: planner.digest(ROOT / name) for name in planner.TOOLING}
    original_read = Path.read_bytes
    target = ROOT / planner.CONTEXT / "build_providers.py"

    def read_bytes(path):
        raw = original_read(path)
        return raw + b"\nraise AssertionError('different tooling')\n" if path == target else raw

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    with pytest.raises(ValueError, match="tooling snapshot"):
        preparation.snapshot_tooling(expected, tmp_path / "snapshot")
    assert not (tmp_path / "snapshot").exists()


def test_shared_provider_source_drift_is_not_silently_overwritten(checkout, tmp_path):
    duplicate = read(checkout / planner.CONTEXT / "dependencies.terraform.json")
    duplicate["providers"][0]["source_build"]["go_version"] = "go1.27.3"
    write(checkout / planner.CONTEXT / "dependencies.shared.json", duplicate)
    directory = retained(tmp_path, [finding(provider_path(provider(checkout)))])
    with pytest.raises(ValueError, match="different source"):
        planner.plan(checkout, [directory])


def test_upstream_archives_are_not_converted_to_source_builds(checkout, tmp_path):
    duplicate = read(checkout / planner.CONTEXT / "dependencies.terraform.json")
    del duplicate["providers"][0]["source_build"]
    path = f"{planner.CONTEXT}/dependencies.upstream.json"
    write(checkout / path, duplicate)
    directory = retained(tmp_path, [finding(provider_path(provider(checkout)))])
    proposal = planner.plan(checkout, [directory])
    assert proposal["updates"]
    assert all(update["path"] != path for update in proposal["updates"])
    assert path in proposal["inputs"]


def test_opentofu_compress_fix_maps_engine_and_all_provider_source_locks(checkout, tmp_path):
    fixture = "dependencies.opentofu-avm-network.json"
    catalogue = "dependencies.opentofu-avm.json"
    directory = checkout / planner.CONTEXT
    item = read(directory / fixture)["providers"][0]
    index = read(directory / catalogue)["providers"].index(item)
    match = finding(
        "/usr/local/bin/tofu",
        module="github.com/klauspost/compress",
        installed="v1.19.1",
        fixed="1.20.2",
    )
    match["artifact"]["locations"].append({"path": provider_path(item)})
    proposal = planner.plan(checkout, [retained(tmp_path, [match], profile="opentofu-avm")])
    assert {(update["path"], update["owner"]) for update in proposal["updates"]} == {
        (planner.RECIPE, "opentofu"),
        (f"{planner.CONTEXT}/{fixture}", "0"),
        (f"{planner.CONTEXT}/{catalogue}", str(index)),
    }
    assert all(update["after"] == "v1.20.2" for update in proposal["updates"])


@pytest.mark.parametrize("fault", ["source", "evidence", "plan", "new-manifest", "toolchain"])
def test_stale_plan_is_refused_before_building(checkout, tmp_path, monkeypatch, fault):
    directory = retained(tmp_path)
    expected = planner.plan(checkout, [directory])
    if fault == "source":
        with (checkout / planner.RECIPE).open("a") as stream:
            stream.write("\n")
    elif fault == "evidence":
        with (directory / "grype.json").open("a") as stream:
            stream.write("\n")
    elif fault == "plan":
        expected["updates"][0]["after"] = "v9.0.0"
    elif fault == "new-manifest":
        shutil.copyfile(
            checkout / planner.CONTEXT / "dependencies.terraform.json",
            checkout / planner.CONTEXT / "dependencies.new.json",
        )
    elif fault == "toolchain":
        with (checkout / planner.CONTEXT / "prepared.Dockerfile").open("a") as stream:
            stream.write("\n")
    monkeypatch.setattr(preparation, "rebuild", lambda *_: pytest.fail("must not build"))
    with pytest.raises(ValueError, match="stale"):
        preparation.prepare(checkout, [directory], expected, tmp_path / "proposal")
    assert not (tmp_path / "proposal").exists()


@pytest.mark.parametrize("fault", ["builder", "invalid-package", "concurrent-source"])
def test_failed_preparation_does_not_publish_partial_files(checkout, tmp_path, monkeypatch, fault):
    directory = retained(tmp_path, [finding(provider_path(provider(checkout)))])
    expected = planner.plan(checkout, [directory])

    def build(item, work, tooling):
        if fault == "builder":
            raise RuntimeError("build failed")
        data, hashes = built(item, work)
        if fault == "invalid-package":
            hashes["go.sum"] = "f" * 64
        if fault == "concurrent-source":
            with (checkout / planner.RECIPE).open("a") as stream:
                stream.write("\n")
        return data, hashes

    monkeypatch.setattr(preparation, "rebuild", build)
    with pytest.raises((ValueError, RuntimeError)):
        preparation.prepare(checkout, [directory], expected, tmp_path / "proposal")
    assert not (tmp_path / "proposal").exists()
    assert provider(checkout)["source_build"]["modules"][MODULE] == "v0.60.0"


def test_concurrent_output_directory_is_never_replaced(checkout, tmp_path, monkeypatch):
    monkeypatch.setattr(
        preparation, "resolve_engine", lambda _, config, __: config["source_build"]["modules"]
    )
    directory = retained(tmp_path)
    expected = planner.plan(checkout, [directory])
    destination = tmp_path / "proposal"
    original_plan = preparation.plan
    calls = 0
    identity = None

    def replan(root, directories):
        nonlocal calls, identity
        result = original_plan(root, directories)
        calls += 1
        if calls == 2:
            destination.mkdir()
            identity = destination.stat().st_ino
        return result

    monkeypatch.setattr(preparation, "plan", replan)
    with pytest.raises(FileExistsError):
        preparation.prepare(checkout, [directory], expected, destination)
    assert list(destination.iterdir()) == []
    assert destination.stat().st_ino == identity


def test_publication_without_exclusive_rename_support_fails_closed(tmp_path, monkeypatch):
    source, destination = tmp_path / "source", tmp_path / "destination"
    source.mkdir()
    monkeypatch.setattr(preparation.sys, "platform", "unsupported")
    with pytest.raises(OSError, match="Exclusive proposal publication"):
        preparation.publish(source, destination)
    assert source.is_dir()
    assert not destination.exists()


def test_commands_prepare_reviewable_files_and_replanning_is_idempotent(checkout, tmp_path):
    directory = retained(tmp_path, [finding(module="stdlib", installed="go1.27.3", fixed="1.27.5")])
    builder = checkout / planner.ENGINE_BUILD
    builder.write_text(f"FROM golang:1.27.3-alpine@sha256:{'a' * 64} AS terraform-build\n")
    planned, output = tmp_path / "plan.json", tmp_path / "proposal"
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/plan_go_remediation.py"),
            "--root",
            str(checkout),
            "--evidence",
            str(directory),
            "--output",
            str(planned),
        ],
        check=True,
    )
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/prepare_go_remediation.py"),
            "--root",
            str(checkout),
            "--evidence",
            str(directory),
            "--plan",
            str(planned),
            "--output",
            str(output),
        ],
        check=True,
    )
    assert read(output / "proposal.json")["files"].keys() == {planner.ENGINE_BUILD}
    shutil.copyfile(output / "files" / planner.ENGINE_BUILD, builder)
    assert planner.plan(checkout, [directory])["updates"] == []


@pytest.mark.parametrize("inside", [True, False])
def test_proposal_never_overwrites_checkout_or_existing_output(checkout, tmp_path, inside):
    directory = retained(tmp_path)
    output = checkout / "proposal" if inside else tmp_path / "existing"
    if not inside:
        output.mkdir()
    with pytest.raises(ValueError):
        preparation.prepare(checkout, [directory], planner.plan(checkout, [directory]), output)


@pytest.mark.parametrize("destination", ["source", "new-source", "symlink", "hardlink", "evidence"])
def test_plan_output_cannot_overwrite_inputs(checkout, tmp_path, monkeypatch, destination):
    directory = retained(tmp_path)
    original = (checkout / planner.RECIPE).read_bytes()
    report = (directory / "grype.json").read_bytes()
    output = tmp_path / "plan.json"
    if destination == "source":
        output = checkout / planner.RECIPE
    elif destination == "new-source":
        output = checkout / "new" / "plan.json"
    elif destination == "evidence":
        output = directory / "grype.json"
    else:
        try:
            if destination == "symlink":
                output.symlink_to(checkout / planner.RECIPE)
            else:
                output.hardlink_to(checkout / planner.RECIPE)
        except OSError:
            pytest.skip("Filesystem links unavailable")
    monkeypatch.setattr(
        sys,
        "argv",
        ["plan", "--root", str(checkout), "--evidence", str(directory), "--output", str(output)],
    )
    with pytest.raises((ValueError, FileExistsError)):
        planner.main()
    assert (checkout / planner.RECIPE).read_bytes() == original
    assert (directory / "grype.json").read_bytes() == report
    assert not (checkout / "new").exists()


@pytest.mark.parametrize("component", ["terraform", "opentofu", "provider"])
def test_main_module_requires_source_upgrade_using_inventory_metadata(
    checkout, tmp_path, component
):
    module = "github.com/hashicorp/terraform"
    guest_path = "/usr/local/bin/terraform"
    profile = "terraform-random"
    if component == "opentofu":
        module, guest_path, profile = (
            "github.com/opentofu/opentofu",
            "/usr/local/bin/tofu",
            "opentofu-random",
        )
    elif component == "provider":
        module, guest_path = (
            "github.com/hashicorp/terraform-provider-random",
            provider_path(provider(checkout)),
        )
    match = finding(guest_path, module=module, installed="v1.2.0", fixed="1.2.1")
    directory = retained(tmp_path, [match], profile=profile)
    sbom = read(directory / "sbom.syft.json")
    sbom["artifacts"][0]["metadata"] = {"mainModule": module}
    write(directory / "sbom.syft.json", sbom)
    result = planner.plan(checkout, [directory])
    assert result["updates"] == []
    assert result["findings"][0]["decisions"] == [{"status": "source-version-upgrade"}]


def restore_on_read(monkeypatch, path, original):
    read_bytes, read_text = Path.read_bytes, Path.read_text

    def bytes_and_restore(target):
        result = read_bytes(target)
        if target == path:
            target.write_bytes(original)
        return result

    def text_and_restore(target, *args, **kwargs):
        result = read_text(target, *args, **kwargs)
        if target == path:
            target.write_bytes(original)
        return result

    monkeypatch.setattr(Path, "read_bytes", bytes_and_restore)
    monkeypatch.setattr(Path, "read_text", text_and_restore)


@pytest.mark.parametrize("filename", ["image.json", "dependencies.terraform.json"])
def test_source_documents_and_hashes_use_the_same_bytes(checkout, monkeypatch, filename):
    path = checkout / planner.CONTEXT / filename
    original = path.read_bytes()
    changed = read(path)
    source = (
        changed["engines"]["terraform"] if filename == "image.json" else changed["providers"][0]
    )
    source["source_build"]["modules"][MODULE] = "v0.61.0"
    raw = (json.dumps(changed) + "\n").encode()
    path.write_bytes(raw)
    restore_on_read(monkeypatch, path, original)
    documents, hashes = planner.inputs(checkout)
    name = path.relative_to(checkout).as_posix()
    assert documents[name] == changed
    assert hashes[name] == hashlib.sha256(raw).hexdigest()
    assert path.read_bytes() == original


def test_preparation_rejects_a_transient_snapshot_before_building(checkout, tmp_path, monkeypatch):
    directory = retained(tmp_path, [finding(provider_path(provider(checkout)))])
    expected = planner.plan(checkout, [directory])
    path = checkout / planner.CONTEXT / "dependencies.terraform.json"
    original = path.read_bytes()
    changed = read(path)
    changed["providers"][0]["source_build"]["modules"][MODULE] = "v0.61.0"
    original_inputs = planner.inputs

    def transient_inputs(root):
        write(path, changed)
        try:
            return original_inputs(root)
        finally:
            path.write_bytes(original)

    monkeypatch.setattr(preparation, "inputs", transient_inputs)
    monkeypatch.setattr(
        preparation, "rebuild", lambda *_: pytest.fail("must reject before building")
    )
    with pytest.raises(ValueError, match="snapshot"):
        preparation.prepare(checkout, [directory], expected, tmp_path / "proposal")
    assert not (tmp_path / "proposal").exists()


@pytest.mark.parametrize("filename", ["observation.json", "sbom.syft.json", "grype.json"])
def test_evidence_hashes_bind_the_parsed_snapshot(tmp_path, monkeypatch, filename):
    directory = retained(tmp_path)
    path = directory / filename
    original = path.read_bytes()
    changed = read(path)
    changed["transient"] = True
    raw = (json.dumps(changed) + "\n").encode()
    path.write_bytes(raw)
    restore_on_read(monkeypatch, path, original)
    _, _, hashes = planner.evidence(directory)
    assert hashes[filename] == hashlib.sha256(raw).hexdigest()
    assert path.read_bytes() == original


@pytest.mark.parametrize("drift", [False, True])
def test_engine_graph_uses_verified_source_and_resolves_indirect_pin(
    checkout, tmp_path, monkeypatch, drift
):
    config = read(checkout / planner.RECIPE)["engines"]["opentofu"]
    modules = config["source_build"]["modules"]
    modules[MODULE] = "v0.64.0"
    modules["golang.org/x/mod"] = "v0.41.0"
    calls = []

    def resolve(requested, directory, env):
        assert directory == tmp_path
        assert env["GOTOOLCHAIN"] == "local" and env["GOFLAGS"] == "-mod=mod"
        assert requested == modules
        calls.append("resolve")
        return requested | {"golang.org/x/mod": "v0.42.0"}

    monkeypatch.setattr(preparation, "resolve_modules", resolve)
    monkeypatch.setattr(subprocess, "run", lambda command, **kw: calls.append(command))
    revision = "0" * 40 if drift else config["source_build"]["revision"]
    monkeypatch.setattr(subprocess, "check_output", lambda *args, **kw: revision)
    if drift:
        with pytest.raises(ValueError, match="revision"):
            preparation.resolve_engine("opentofu", config, tmp_path)
        assert len(calls) == 1
    else:
        result = preparation.resolve_engine("opentofu", config, tmp_path)
        assert result["golang.org/x/mod"] == "v0.42.0"
        assert calls[-1] == "resolve"
    assert calls[0][:2] == ["git", "clone"]
    assert "v" + config["version"] in calls[0]


@pytest.mark.parametrize(
    "installed,fix", [("go1.26.10", "1.27.5"), ("go1.27.2", "1.27.99"), ("go1.27.5", "1.27.5")]
)
def test_compiler_requires_reviewed_patch_on_installed_line(checkout, tmp_path, installed, fix):
    report = retained(tmp_path, [finding(module="stdlib", installed=installed, fixed=fix)])
    result = planner.plan(checkout, [report])
    assert not result["updates"]
    assert result["findings"][0]["decisions"] == [{"status": "no-compatible-fix"}]


@pytest.mark.parametrize("name", ["APKBUILD", "package.sh"])
def test_changed_shared_runtime_invalidates_go_plan(checkout, tmp_path, name):
    plan = planner.plan(checkout, [retained(tmp_path)])
    path = checkout / "images/wolfi-runtime" / name
    path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="source snapshot differs"):
        preparation.proposed_inputs(checkout, plan)
