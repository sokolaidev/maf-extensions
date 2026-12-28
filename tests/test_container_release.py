"""Release history must survive interruption without reusing versions or hiding failures."""

from __future__ import annotations

import copy
import hashlib
import json
import runpy
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import prepare_container_release as preparation  # noqa: E402
from container_release import (  # noqa: E402
    abandon,
    assessment_status,
    complete,
    completion_predicate,
    empty_catalogue,
    monitoring_exceptions,
    monitoring_health,
    observe,
    profiles,
    read,
    release_scan_passes,
    reserve,
    scan_result,
    version,
)
from container_release_oci import CONFIG, INDEX, MANIFEST, validate_layout  # noqa: E402

AT = "2026-01-01T00:00:00+00:00"
LATER = "2026-01-02T00:00:00+00:00"
DIGEST = "sha256:" + "a" * 64
EVIDENCE = "sha256:" + "b" * 64


def candidate(ver="0.1.0", run="123"):
    return {
        "profile": "bicep",
        "version": ver,
        "sourceCommit": "c" * 40,
        "sourceRef": "refs/heads/main",
        "registryDigest": DIGEST,
        "assessedManifestDigest": DIGEST,
        "imageId": "sha256:" + "d" * 64,
        "attemptId": run,
    }


def completed():
    selected = candidate()
    return complete(reserve(empty_catalogue(), selected, AT), selected, EVIDENCE, AT)


def health_catalogue():
    catalogue = completed()
    second = candidate("0.2.0", "124")
    catalogue = complete(reserve(catalogue, second, LATER), second, EVIDENCE, LATER)
    for record in catalogue["releases"].values():
        record["delivery"] = "complete"
    for name, record in catalogue["releases"].items():
        catalogue = observe(
            catalogue,
            name,
            {
                "digest": record["registryDigest"],
                "assessedAt": LATER,
                "outcome": "clean" if name == "bicep/0.2.0" else "vulnerable",
            },
        )
    return catalogue


def test_current_health_excludes_historical_findings_without_rewriting_them():
    catalogue = health_catalogue()
    before = copy.deepcopy(catalogue)
    health = monitoring_health(catalogue, LATER)
    assert health["current"] == {"bicep/0.2.0": "clean"}
    assert health["historical"] == {"bicep/0.1.0": "vulnerable"}
    assert health["attention"] is False
    assert catalogue == before


@pytest.mark.parametrize(
    "fault",
    [
        "current-vulnerable",
        "historical-missing",
        "historical-stale",
        "historical-delivery",
        "publication",
    ],
)
def test_current_health_keeps_scan_and_publication_failures_blocking(fault):
    catalogue = health_catalogue()
    old = catalogue["releases"]["bicep/0.1.0"]
    if fault == "current-vulnerable":
        catalogue["releases"]["bicep/0.2.0"]["latestAttempt"]["outcome"] = "vulnerable"
    elif fault == "historical-missing":
        old["latestAttempt"]["outcome"] = "unavailable"
    elif fault == "historical-stale":
        old["latestAttempt"]["assessedAt"] = "2025-12-31T00:00:00Z"
    elif fault == "historical-delivery":
        old["delivery"] = "pending"
    else:
        catalogue = reserve(catalogue, candidate("0.3.0", "125"), LATER)
        catalogue = observe(
            catalogue, "bicep/0.3.0", {"digest": DIGEST, "assessedAt": LATER, "outcome": "clean"}
        )
    assert monitoring_health(catalogue, LATER)["attention"] is True


def test_historical_warnings_expire_at_7_days_and_keep_known_findings():
    catalogue = health_catalogue()
    current = catalogue["releases"]["bicep/0.2.0"]
    current["latestAttempt"]["assessedAt"] = "2026-01-08T23:59:59Z"
    old = catalogue["releases"]["bicep/0.1.0"]
    old["latestAttempt"]["assessedAt"] = "2026-01-08T23:59:59Z"
    assert monitoring_health(catalogue, "2026-01-08T23:59:59Z")["historical"] == {
        "bicep/0.1.0": "vulnerable"
    }
    result = monitoring_health(catalogue, "2026-01-09T00:00:00Z")
    assert result["historical"] == {} and result["attention"] is False
    assert old["lastKnownVulnerable"]["outcome"] == "vulnerable"


@pytest.mark.parametrize("entries", [[], {"latest": "rollbacks"}, {DIGEST: " "}, {DIGEST: 1}])
def test_digest_exception_requires_an_exact_digest_and_reason(monkeypatch, entries):
    monkeypatch.setattr("container_release.read", lambda _: entries)
    with pytest.raises(ValueError):
        monitoring_exceptions()
    monkeypatch.setattr("container_release.read", lambda _: {DIGEST: "rollbacks"})
    assert monitoring_exceptions() == {DIGEST}


def test_release_scope_matches_every_candidate_scan():
    workflow = yaml.safe_load((ROOT / ".github/workflows/image-security.yml").read_text())
    matrix = workflow["jobs"]["scan"]["strategy"]["matrix"]
    if "include" in matrix:
        scanned = {row["profile"] for row in matrix["include"]}
    else:
        assert matrix == {"profile": "${{ fromJSON(needs.select.outputs.profiles) }}"}
        scanned = set(runpy.run_path(str(ROOT / "scripts/select_image_security.py"))["PROFILES"])
    assert set(profiles()) == scanned


def test_legacy_diagram_cannot_prepare_a_new_release(tmp_path):
    with pytest.raises(ValueError, match="Unrecognized release profile"):
        preparation.prepare("diagram", "0.1.0", "a" * 40, "123", tmp_path / "candidate")
    assert not (tmp_path / "candidate").exists()


@pytest.mark.parametrize(
    "invalid", ["latest", "0.01.0", "1.0", "1.0.0-rc1", "1.0.0+other", None, True]
)
def test_release_versions_are_not_aliases(invalid):
    with pytest.raises(ValueError):
        version(invalid)


@pytest.mark.parametrize(
    "field,new",
    [
        ("registryDigest", EVIDENCE),
        ("imageId", EVIDENCE),
        ("sourceCommit", "f" * 40),
        ("attemptId", "456"),
    ],
)
def test_reserved_version_cannot_change_bytes_source_or_owner(field, new):
    before = reserve(empty_catalogue(), candidate(), AT)
    with pytest.raises(ValueError):
        reserve(before, candidate() | {field: new}, LATER)
    assert before["releases"]["bicep/0.1.0"][field] == candidate()[field]


def test_crash_before_completion_cannot_authorize_consumer():
    before = reserve(empty_catalogue(), candidate(), AT)
    with pytest.raises(ValueError):
        completion_predicate(before["releases"]["bicep/0.1.0"])
    with pytest.raises(ValueError):
        complete(empty_catalogue(), candidate(), EVIDENCE, AT)


def test_completion_retry_preserves_history_after_newer_release():
    first = completed()
    second = candidate("0.2.0", "124")
    updated = complete(reserve(first, second, LATER), second, EVIDENCE, LATER)
    retry = complete(updated, candidate(), EVIDENCE, "2026-01-03T00:00:00Z")
    assert retry == updated
    assert retry["current"]["bicep"] == "bicep/0.2.0"
    assert retry["releases"]["bicep/0.1.0"]["supersededAt"] == LATER
    assert completion_predicate(retry["releases"]["bicep/0.1.0"])["evidenceIndexSha256"] == EVIDENCE


def test_incomplete_overtaken_candidate_cannot_replace_current():
    history = reserve(empty_catalogue(), candidate(), AT)
    second = candidate("0.2.0", "124")
    history = complete(reserve(history, second, LATER), second, EVIDENCE, LATER)
    with pytest.raises(ValueError, match="overtaken"):
        complete(history, candidate(), EVIDENCE, LATER)


def test_abandonment_burns_version_and_does_not_hide_exposure():
    history = reserve(empty_catalogue(), candidate(), AT)
    retired = abandon(history, "bicep/0.1.0", "retained bytes expired", LATER)
    assert retired["releases"]["bicep/0.1.0"]["publicExposure"] == "unknown"
    with pytest.raises(ValueError, match="retired"):
        reserve(retired, candidate(), LATER)
    with pytest.raises(ValueError, match="irreversible"):
        abandon(completed(), "bicep/0.1.0", "upload failed", LATER)


@pytest.mark.parametrize("release_version", ["0.0.0", "0.0.1", "0.0.999"])
@pytest.mark.parametrize("abandoned", [False, True])
def test_existing_reservation_cannot_remove_the_image_version_floor(release_version, abandoned):
    history = reserve(empty_catalogue(), candidate(), AT)
    if abandoned:
        history = abandon(history, "bicep/0.1.0", "retained bytes expired", LATER)
    with pytest.raises(ValueError, match="0.1.0"):
        reserve(history, candidate(release_version, "456"), LATER)
    with pytest.raises(ValueError, match="0.1.0"):
        version(release_version)


def test_abandoned_first_version_can_advance_to_a_new_patch():
    history = abandon(reserve(empty_catalogue(), candidate(), AT), "bicep/0.1.0", "expired", LATER)
    following = candidate("0.1.1", "456")
    result = complete(reserve(history, following, LATER), following, EVIDENCE, LATER)
    assert result["current"]["bicep"] == "bicep/0.1.1"


def test_completed_evidence_cannot_change_on_retry():
    with pytest.raises(ValueError, match="immutable"):
        complete(completed(), candidate(), DIGEST, LATER)


def assessment(outcome="clean", at=AT):
    return {
        "digest": DIGEST,
        "assessedAt": at,
        "outcome": outcome,
        "database": {"checksum": EVIDENCE},
    }


def test_age_is_computed_without_scheduler_and_new_failure_overrides_clean():
    history = observe(completed(), "bicep/0.1.0", assessment())
    record = history["releases"]["bicep/0.1.0"]
    assert assessment_status(record, "2026-01-02T23:59:59Z") == "clean"
    assert assessment_status(record, "2026-01-03T00:00:00Z") == "stale"
    failure = observe(history, "bicep/0.1.0", assessment("unavailable", LATER))
    assert assessment_status(failure["releases"]["bicep/0.1.0"], LATER) == "unavailable"


def test_scanner_failure_does_not_erase_known_vulnerability():
    history = observe(completed(), "bicep/0.1.0", assessment("vulnerable"))
    failed = observe(history, "bicep/0.1.0", assessment("unavailable", LATER))
    assert failed["releases"]["bicep/0.1.0"]["lastKnownVulnerable"]["outcome"] == "vulnerable"


@pytest.mark.parametrize(
    "at, expected",
    [
        ("2026-12-03T23:59:59Z", "clean"),
        ("2026-12-04T00:00:00Z", "stale"),
        ("2026-12-04T00:00:01Z", "stale"),
    ],
)
def test_monitoring_health_expires_a_clean_exception_without_another_scan(at, expected):
    attempt = assessment(at="2026-12-03T23:59:59Z") | {
        "notAffected": [
            {"expiresAt": "2026-12-05T00:00:00Z"},
            {"expiresAt": "2026-12-04T00:00:00Z"},
        ]
    }
    history = observe(completed(), "bicep/0.1.0", attempt)
    record = history["releases"]["bicep/0.1.0"]
    record["delivery"] = "complete"
    before = copy.deepcopy(history)
    assert assessment_status(record, at) == expected
    health = monitoring_health(history, at)
    assert health["current"] == {"bicep/0.1.0": expected}
    assert health["monitoringProblems"] == ([] if expected == "clean" else ["bicep/0.1.0"])
    assert health["attention"] is (expected != "clean")
    assert history == before


@pytest.mark.parametrize(
    "decisions",
    [None, {}, [None], [{}], [{"expiresAt": "invalid"}], [{"expiresAt": "2026-12-04"}]],
)
def test_invalid_exception_expiry_cannot_produce_clean_status(decisions):
    history = observe(completed(), "bicep/0.1.0", assessment() | {"notAffected": decisions})
    assert assessment_status(history["releases"]["bicep/0.1.0"], AT) == "unavailable"


def test_every_superseded_release_gets_7_days_but_incomplete_has_no_expiry():
    first = completed()
    second = candidate("0.2.0", "124")
    history = complete(reserve(first, second, LATER), second, EVIDENCE, LATER)
    old = history["releases"]["bicep/0.1.0"]
    assert assessment_status(old, "2026-01-09T00:00:00Z") == "no-longer-monitored"
    incomplete = reserve(empty_catalogue(), candidate(), AT)["releases"]["bicep/0.1.0"]
    assert assessment_status(incomplete, "2027-01-01T00:00:00Z") == "unavailable"


def test_stale_or_foreign_observation_is_refused():
    history = observe(completed(), "bicep/0.1.0", assessment(at=LATER))
    with pytest.raises(ValueError):
        observe(history, "bicep/0.1.0", assessment())
    with pytest.raises(ValueError):
        observe(history, "bicep/0.1.0", assessment(at=LATER) | {"digest": EVIDENCE})


def test_duplicate_json_keys_cannot_hide_an_identity(tmp_path):
    file = tmp_path / "record.json"
    file.write_text('{"state":"incomplete","state":"completed"}')
    with pytest.raises(ValueError, match="Duplicate"):
        read(file)


def scan():
    return {
        "source": {"type": "image", "target": {"imageID": candidate()["imageId"]}},
        "descriptor": {
            "db": {
                "status": {
                    "valid": True,
                    "schemaVersion": "v6.1.10",
                    "from": "https://grype.anchore.io/databases/example.tar.zst",
                    "built": AT,
                },
                "providers": {"wolfi": {"captured": AT, "input": "xxh64:130aeb09c153f524"}},
            }
        },
        "matches": [],
        "ignoredMatches": [],
    }


def test_unfixed_high_finding_fails_assessment():
    report = scan()
    report["matches"] = [
        {"vulnerability": {"id": "CVE-example", "severity": "High", "fix": {"state": "not-fixed"}}}
    ]
    assert scan_result(report, candidate()["imageId"], AT)["outcome"] == "vulnerable"


def test_nested_grype_database_status_is_preserved_in_assessment():
    report = scan()
    result = scan_result(report, candidate()["imageId"], AT)
    assert result["outcome"] == "clean"
    assert result["database"] == report["descriptor"]["db"]["status"]


@pytest.mark.parametrize("database", [None, [], {}, {"status": None}, {"status": []}])
def test_missing_or_malformed_grype_database_status_is_rejected(database):
    report = scan()
    report["descriptor"]["db"] = database
    with pytest.raises(ValueError, match="database is unavailable or invalid"):
        scan_result(report, candidate()["imageId"], AT)


def test_flat_valid_flag_cannot_override_nested_invalid_status():
    report = scan()
    report["descriptor"]["db"]["valid"] = True
    report["descriptor"]["db"]["status"]["valid"] = False
    with pytest.raises(ValueError, match="database is unavailable or invalid"):
        scan_result(report, candidate()["imageId"], AT)


@pytest.mark.parametrize("state", ["fixed", "not-fixed", "wont-fix", "unknown", "future-state"])
def test_findings_retain_normalized_fix_availability(state):
    report = scan()
    report["matches"] = [
        {
            "vulnerability": {
                "id": "CVE-example",
                "severity": "High",
                "fix": {"state": state, "versions": ["2.0", "1.9"]},
            }
        }
    ]
    assessment = scan_result(report, candidate()["imageId"], AT)
    assert assessment["outcome"] == "vulnerable"
    assert assessment["findings"][0]["fix"] == {
        "state": state if state != "future-state" else "unknown",
        "versions": ["1.9", "2.0"],
    }


@pytest.mark.parametrize(
    "change",
    [
        lambda r: r["descriptor"]["db"]["status"].update(valid=False),
        lambda r: r["descriptor"]["db"]["status"].update(valid="true"),
        lambda r: r["descriptor"]["db"]["status"].update(error="checksum mismatch"),
        lambda r: r["descriptor"]["db"]["status"].pop("built"),
        lambda r: r["descriptor"]["db"]["status"].pop("schemaVersion"),
        lambda r: r["descriptor"]["db"]["status"].pop("from"),
        lambda r: r["descriptor"]["db"]["status"].update(built=LATER),
        lambda r: r.update(ignoredMatches=[{}]),
        lambda r: r["source"]["target"].update(imageID=DIGEST),
    ],
)
def test_incomplete_or_filtered_scan_is_not_clean(change):
    report = scan()
    change(report)
    with pytest.raises(ValueError):
        scan_result(report, candidate()["imageId"], AT)


def put_blob(root, data, media):
    raw = json.dumps(data).encode() if isinstance(data, dict) else data
    sha = hashlib.sha256(raw).hexdigest()
    path = root / "blobs" / "sha256" / sha
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return {"mediaType": media, "digest": "sha256:" + sha, "size": len(raw)}


def layout(root):
    config = put_blob(root, {"os": "linux", "architecture": "amd64"}, CONFIG)
    layer = put_blob(root, b"filesystem", "application/vnd.oci.image.layer.v1.tar")
    image = put_blob(
        root,
        {"schemaVersion": 2, "mediaType": MANIFEST, "config": config, "layers": [layer]},
        MANIFEST,
    )
    (root / "oci-layout").write_text('{"imageLayoutVersion":"1.0.0"}')
    (root / "index.json").write_text(json.dumps({"schemaVersion": 2, "manifests": [image]}))
    return config, image, layer


def test_retained_layout_binds_manifest_to_scanned_configuration(tmp_path):
    config, image, _ = layout(tmp_path)
    assert validate_layout(tmp_path, config["digest"])["registryDigest"] == image["digest"]
    with pytest.raises(ValueError, match="assessed configuration"):
        validate_layout(tmp_path, DIGEST)


@pytest.mark.parametrize("wrong_load", [False, True])
def test_retention_uses_converted_configuration_and_checks_reload(
    tmp_path, monkeypatch, wrong_load
):
    config, image, _ = layout(tmp_path / "converted")
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        if command[:4] == ["skopeo", "copy", "--format", "oci"]:
            (tmp_path / "converted").rename(tmp_path / "oci")
        loaded_id = DIGEST if wrong_load else config["digest"]
        return subprocess.CompletedProcess(command, 0, json.dumps([{"Id": loaded_id}]))

    monkeypatch.setattr(preparation, "run", run)
    if wrong_load:
        with pytest.raises(ValueError, match="Loaded image differs"):
            preparation.retain(DIGEST, tmp_path)
        assert not (tmp_path / "manifest.json").exists()
    else:
        result = preparation.retain(DIGEST, tmp_path)
        assert result["imageId"] == config["digest"] != DIGEST
        assert result["registryDigest"] == image["digest"]
        assert read(tmp_path / "manifest.json")["config"]["digest"] == result["imageId"]
    assert commands[0][:3] == ["docker", "save", "--output"]
    assert commands[0][-1] == DIGEST
    assert commands[2][:4] == ["skopeo", "copy", "--format", "v2s2"]
    assert commands[3][:3] == ["docker", "load", "--input"]


def test_nonroot_release_checks_the_selected_image_and_records_guest_identity(
    tmp_path, monkeypatch
):
    import check_container_release_image as runtime
    import python_nonroot

    report = {
        "python": "3.14.11",
        "uid": 10001,
        "gid": 10001,
        "rootWritable": False,
        "workDirWritable": True,
    }

    def smoke(profile, image_id, command):
        assert (profile, image_id) == ("python-nonroot", DIGEST)
        assert command == ["python3", "-I", "-c", python_nonroot.PROBE]
        return json.dumps(report).encode()

    monkeypatch.setattr(runtime, "_run_smoke", smoke)
    result = runtime.check("python-nonroot", DIGEST, tmp_path)
    assert result["pythonNonroot"] == report
    assert result["liveDeploymentVerified"] is False
    report["uid"] = 0
    with pytest.raises(ValueError, match="non-root Python"):
        runtime.check("python-nonroot", DIGEST, tmp_path)


@pytest.mark.parametrize("profile", ["graphviz", "azure-diagrams", "python-nonroot"])
def test_preparation_scans_and_tests_reloaded_image(tmp_path, monkeypatch, profile):
    output = tmp_path / "candidate"
    retained_id = "sha256:" + "c" * 64
    revision = "d" * 40
    inspected = []
    assessed = []
    checked = []

    def run(command, **kwargs):
        if command[:3] != ["docker", "image", "inspect"]:
            return subprocess.CompletedProcess(command, 0, "")
        inspected.append(command[-1])
        details = {
            "Id": retained_id if command[-1] == retained_id else DIGEST,
            "Os": "linux",
            "Architecture": "amd64",
            "Config": {"Labels": preparation.labels(profile, "0.1.0", revision)},
        }
        return subprocess.CompletedProcess(command, 0, json.dumps([details]))

    def retain(image_id, directory, *, acas):
        assert acas is True
        assert image_id == DIGEST
        return {
            "imageId": retained_id,
            "registryDigest": EVIDENCE,
            "assessedManifestDigest": EVIDENCE,
        }

    monkeypatch.setattr(preparation, "run", run)
    monkeypatch.setattr(preparation, "require_source", lambda revision: None)
    monkeypatch.setattr("container_release_preflight.History.head", lambda self: None)
    monkeypatch.setattr(preparation, "retain", retain)
    monkeypatch.setattr(
        preparation, "check", lambda profile, image, directory: checked.append(image)
    )
    monkeypatch.setattr(preparation, "assess", lambda directory, image: assessed.append(image))
    result = preparation.prepare(profile, "0.1.0", revision, "123", output)
    if profile == "azure-diagrams":
        from image_profile_inputs import reported_inputs

        inputs = read(output / "build-inputs.json")
        for path in reported_inputs(profile, None):
            assert inputs[path] == preparation.digest(ROOT / path)
    assert inspected == ["maf-image-release:candidate", retained_id]
    assert assessed == checked == [retained_id]
    assert result["imageId"] == retained_id
    assert read(output / "build.json")["local_image_id"] == retained_id
    assert read(output / "build.json")["builtImageId"] == DIGEST


def test_changed_layer_cannot_be_promoted(tmp_path):
    config, _, layer = layout(tmp_path)
    (tmp_path / "blobs" / "sha256" / layer["digest"].split(":")[1]).write_bytes(b"substituted")
    with pytest.raises(ValueError, match="differs"):
        validate_layout(tmp_path, config["digest"])


@pytest.mark.parametrize("nested", [False, True])
def test_unassessed_sibling_and_nested_index_are_rejected(tmp_path, nested):
    config, image, _ = layout(tmp_path)
    entry = (
        put_blob(
            tmp_path,
            {"schemaVersion": 2, "mediaType": INDEX, "manifests": [image, copy.deepcopy(image)]},
            INDEX,
        )
        if nested
        else image
    )
    (tmp_path / "index.json").write_text(
        json.dumps({"schemaVersion": 2, "manifests": [entry] if nested else [entry, entry]})
    )
    with pytest.raises(ValueError):
        validate_layout(tmp_path, config["digest"])


@pytest.mark.parametrize("severity,allowed", [("High", True), ("Critical", False)])
@pytest.mark.parametrize("state", ["fixed", "not-fixed", "wont-fix", "unknown"])
def test_release_threshold_preserves_monitoring_findings(severity, allowed, state):
    report = scan()
    report["matches"] = [
        {"vulnerability": {"id": "CVE-example", "severity": severity, "fix": {"state": state}}}
    ]
    assessment = scan_result(report, candidate()["imageId"], AT)
    assert release_scan_passes(assessment) is allowed
    assert assessment["outcome"] == "vulnerable"
    assert assessment["findings"] == [
        {"id": "CVE-example", "severity": severity, "fix": {"state": state, "versions": []}}
    ]


@pytest.mark.parametrize(
    "assessment",
    [
        {},
        {"outcome": "clean"},
        {"outcome": "unavailable", "findings": []},
        {"outcome": "running", "findings": []},
        {"outcome": "vulnerable", "findings": []},
        {"outcome": "clean", "findings": [{"severity": "Critical"}]},
        {"outcome": "vulnerable", "findings": [{"severity": "unexpected"}]},
        {"outcome": "vulnerable", "findings": [None]},
    ],
)
def test_release_threshold_refuses_incomplete_assessments(assessment):
    assert not release_scan_passes(assessment)
