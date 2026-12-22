"""Exercise permission boundaries, interruption recovery and durable monitor delivery offline."""

from __future__ import annotations

import copy
import hashlib
import io
import json
import subprocess
import sys
import tarfile
import urllib.error
import zipfile
from email.message import Message
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import container_release_monitor as monitor  # noqa: E402
import container_release_publish as publisher  # noqa: E402
import container_release_registry as registry  # noqa: E402
import install_container_scanners as scanners  # noqa: E402
import prepare_container_release_dispatch as dispatcher  # noqa: E402
from container_release import (  # noqa: E402
    abandon,
    assessment_status,
    complete,
    digest,
    empty_catalogue,
    profiles,
    read,
    reserve,
    scan_result,
    validate_transition,
    write,
)
from container_release_assets import Evidence  # noqa: E402
from container_release_history import GitHub, encode, sha256  # noqa: E402
from export_container_security_page import export  # noqa: E402
from install_container_scanners import executable  # noqa: E402

AT = "2026-01-01T00:00:00Z"
LATER = "2026-01-02T00:00:00Z"
DONE = "2026-01-02T01:00:00Z"
CANDIDATE = {
    "profile": "bicep",
    "version": "0.1.0",
    "sourceCommit": "a" * 40,
    "sourceRef": "refs/heads/main",
    "registryDigest": "sha256:" + "b" * 64,
    "assessedManifestDigest": "sha256:" + "b" * 64,
    "imageId": "sha256:" + "c" * 64,
    "attemptId": "123",
}


def scan_report():
    return {
        "source": {"type": "image", "target": {"imageID": CANDIDATE["imageId"]}},
        "descriptor": {
            "db": {
                "status": {
                    "valid": True,
                    "built": AT,
                    "from": "test-db",
                    "schemaVersion": "v6.1.10",
                },
                "providers": {},
            }
        },
        "matches": [],
    }


class MemoryHistory:
    def __init__(self):
        self.catalogue = reserve(empty_catalogue(), CANDIDATE, AT)
        self.calls = []

    def head(self):
        return SimpleNamespace(catalogue=copy.deepcopy(self.catalogue), reference={"sequence": 1})

    def append(self, transform, **kwargs):
        result = transform(copy.deepcopy(self.catalogue))
        validate_transition(self.catalogue, result)
        self.catalogue = result
        self.calls.append(kwargs["operation"])
        return self.head()


@pytest.fixture
def monitor_context(monkeypatch):
    history = MemoryHistory()
    monkeypatch.setattr(monitor, "monitoring_exceptions", frozenset)
    monkeypatch.setattr(monitor, "History", lambda: history)
    monkeypatch.setattr(monitor, "context", lambda *a: (CANDIDATE["sourceCommit"], "456", "1"))
    monkeypatch.setattr(monitor, "now", lambda: LATER)
    monkeypatch.setattr(monitor, "outputs", lambda value: None)
    monkeypatch.setattr(monitor, "manifest", lambda *args: None)
    return history


def test_unexpected_public_digest_is_reserved_before_scanning_and_survives_tag_movement(
    monkeypatch, tmp_path, monitor_context
):
    raw = (
        b'{"mediaType":"application/vnd.oci.image.manifest.v1+json","config":{"digest":"sha256:'
        + b"d" * 64
        + b'"}}'
    )
    wrong = sha256(raw)
    monkeypatch.setattr(monitor, "manifest", lambda *args: raw)
    monitor.begin(tmp_path)
    record = monitor_context.catalogue["releases"]["bicep/0.1.0"]
    assert record["unexpectedDigests"][wrong]["latestAttempt"]["outcome"] == "running"
    assert record["candidate"] == CANDIDATE
    with pytest.raises(ValueError, match="[Uu]nexpected"):
        complete(monitor_context.catalogue, CANDIDATE, CANDIDATE["imageId"], DONE)
    monkeypatch.setattr(monitor, "manifest", lambda *args: None)
    monkeypatch.setattr(monitor, "now", lambda: DONE)
    monitor.begin(tmp_path)
    targets = read(tmp_path / "plan.json")["targets"]
    assert {t.get("unexpectedDigest") for t in targets} == {None, wrong}


@pytest.mark.parametrize("registry_error", [False, True])
def test_unexpected_image_is_scanned_and_retained_until_its_own_confirmed_absence(
    monkeypatch, tmp_path, monitor_context, registry_error
):
    raw = encode({"mediaType": registry.MANIFEST, "config": {"digest": "sha256:" + "d" * 64}})
    wrong = sha256(raw)
    monkeypatch.setattr(
        monitor,
        "manifest",
        lambda profile, ref: raw if ref != CANDIDATE["registryDigest"] else None,
    )
    monkeypatch.setattr(
        monitor,
        "Evidence",
        lambda: SimpleNamespace(
            ensure=lambda *args: {},
            retain=lambda *args: None,
            publish=lambda *args: None,
        ),
    )
    pulls = []

    def pull(candidate):
        pulls.append(candidate["registryDigest"])
        if candidate["registryDigest"] != wrong:
            raise ValueError("Expected image was never published")
        return candidate["imageId"]

    def assess(directory, image_id, **kwargs):
        assert kwargs == {"require_clean": False}
        report = scan_report()
        report["source"]["target"]["imageID"] = image_id
        report["matches"] = [{"vulnerability": {"id": "CVE-unexpected", "severity": "High"}}]
        result = scan_result(report, image_id, DONE)
        write(directory / "grype.json", report)
        write(directory / "assessment.json", result)
        write(
            directory / "sbom.syft.json",
            {"artifacts": [{}], "source": {"type": "image", "metadata": {"imageID": image_id}}},
        )
        return result

    monkeypatch.setattr(monitor, "anonymous_pull", pull)
    monkeypatch.setattr(monitor, "assess", assess)
    monkeypatch.setattr(monitor.subprocess, "run", lambda *a, **k: None)
    emitted = []
    monkeypatch.setattr(monitor, "outputs", emitted.append)
    monitor.begin(tmp_path)
    monkeypatch.setattr(monitor, "now", lambda: DONE)
    monitor.scan(tmp_path, 0)
    monitor.finish(tmp_path)
    record = monitor_context.catalogue["releases"]["bicep/0.1.0"]
    entry = record["unexpectedDigests"][wrong]
    notice = json.loads(emitted[-1]["notification"])["summary"]
    assert f"unexpected registry digest: {wrong} (scanner reported 1 High" in notice
    archive_url = "https://github.com/sokolaidev/maf-extensions/releases/download/image-monitor-456-1/reports-0000.zip"
    assert f"[Scan archive]({archive_url}), directory `bicep-0.1.0-{wrong[7:]}/`" in notice
    assert "CVE-unexpected" not in notice
    assert "High CVE-unexpected" in read(tmp_path / "diagnostics.json")["summary"]
    assert wrong in pulls
    assert entry["latestAttempt"]["outcome"] == "vulnerable"
    assert entry["lastKnownVulnerable"]["findings"][0]["id"] == "CVE-unexpected"
    assert record["registryDigest"] == CANDIDATE["registryDigest"]
    with zipfile.ZipFile(tmp_path / "retained/reports-0000.zip") as archive:
        assert any(
            wrong[7:] in name and name.endswith("manifest.json") for name in archive.namelist()
        )
    monitor_context.catalogue = abandon(
        monitor_context.catalogue, "bicep/0.1.0", "unexpected publication", DONE
    )
    next_directory = tmp_path / "next"
    monkeypatch.setattr(monitor, "now", lambda: "2026-01-03T00:00:00Z")

    def missing(profile, ref):
        if ref == wrong and registry_error:
            raise TimeoutError("registry unavailable")
        return None

    monkeypatch.setattr(monitor, "manifest", missing)
    monitor.begin(next_directory)
    monkeypatch.setattr(monitor, "now", lambda: "2026-01-03T01:00:00Z")
    monitor.scan(next_directory, 0)
    monitor.finish(next_directory)
    record = monitor_context.catalogue["releases"]["bicep/0.1.0"]
    assert monitor.monitored(record, "2026-01-04T00:00:00Z") is registry_error
    assert (
        record["unexpectedDigests"][wrong]["lastKnownVulnerable"]["findings"][0]["id"]
        == "CVE-unexpected"
    )


@pytest.mark.parametrize(
    "missing",
    [
        ("apk", "graphviz"),
        ("apk", "fontconfig"),
        ("apk", "ttf-dejavu"),
        ("python", "diagrams"),
        ("python", "graphviz"),
        ("python", "pillow"),
    ],
)
def test_diagram_inventory_distinguishes_native_graphviz_from_python(missing):
    from image_security_evidence import DIAGRAM_COMPONENTS, verify_profile_inventory

    artifacts = [
        {"type": kind, "name": name, "version": "1.0"} for kind, name in sorted(DIAGRAM_COMPONENTS)
    ]
    verify_profile_inventory({"artifacts": artifacts}, "azure-diagrams")
    incomplete = [a for a in artifacts if (a["type"], a["name"]) != missing]
    with pytest.raises(ValueError, match="Azure Diagrams inventory"):
        verify_profile_inventory({"artifacts": incomplete}, "azure-diagrams")


@pytest.mark.parametrize("profile", ["document-export", "azure-diagrams"])
def test_missing_application_inventory_is_isolated_without_runtime_evidence(
    monkeypatch, tmp_path, monitor_context, profile
):
    candidate = CANDIDATE | {"profile": profile}
    shell = CANDIDATE | {"profile": "shell"}
    monitor_context.catalogue = reserve(reserve(empty_catalogue(), candidate, AT), shell, AT)
    published = []
    monkeypatch.setattr(
        monitor,
        "Evidence",
        lambda: SimpleNamespace(
            ensure=lambda *a: {}, retain=lambda *a: None, publish=lambda *a: published.append(a)
        ),
    )
    monkeypatch.setattr(monitor, "anonymous_pull", lambda candidate: candidate["imageId"])
    monkeypatch.setattr(monitor.subprocess, "run", lambda *a, **k: None)
    scanned = []

    def assess(directory, image_id, **kwargs):
        assert not (directory / "runtime.json").exists()
        scanned.append(directory.name)
        report = scan_report()
        result = scan_result(report, image_id, DONE)
        write(directory / "grype.json", report)
        write(directory / "assessment.json", result)
        write(
            directory / "sbom.syft.json",
            {
                "artifacts": [{"name": "python"}],
                "source": {"type": "image", "metadata": {"imageID": image_id}},
            },
        )
        return result

    monkeypatch.setattr(monitor, "assess", assess)
    monitor.begin(tmp_path)
    monkeypatch.setattr(monitor, "now", lambda: DONE)
    monitor.scan(tmp_path, 0)
    assert scanned == [f"{profile}-0.1.0", "shell-0.1.0"]
    observation = read(tmp_path / f"reports/{profile}-0.1.0/observation.json")
    assert observation["assessment"]["outcome"] == "unavailable"
    assert observation["assessment"]["diagnostic"]["stage"] == "application inventory validation"
    monitor.finish(tmp_path)
    assert published
    releases = monitor_context.catalogue["releases"]
    assert releases[f"{profile}/0.1.0"]["latestAttempt"]["outcome"] == "unavailable"
    assert releases["shell/0.1.0"]["latestAttempt"]["outcome"] == "clean"
    with zipfile.ZipFile(tmp_path / "retained/reports-0000.zip") as archive:
        assert f"{profile}-0.1.0/observation.json" in archive.namelist()
        assert "shell-0.1.0/observation.json" in archive.namelist()


def test_failed_registry_discovery_cannot_report_clean(monkeypatch, tmp_path, monitor_context):
    def unavailable(*args):
        raise TimeoutError("registry unavailable")

    monkeypatch.setattr(monitor, "manifest", unavailable)
    monitor.begin(tmp_path)
    record = monitor_context.catalogue["releases"]["bicep/0.1.0"]
    record["latestAttempt"].update(outcome="clean")
    assert assessment_status(record, DONE) == "unavailable"


@pytest.mark.parametrize("lookup", ["matching", "missing", "unexpected", "unavailable"])
def test_completed_release_retries_failed_discovery_before_reporting_clean(
    monkeypatch, tmp_path, monitor_context, lookup
):
    raw = b"approved manifest"
    candidate = CANDIDATE | {
        "registryDigest": sha256(raw),
        "assessedManifestDigest": sha256(raw),
    }
    monitor_context.catalogue = reserve(empty_catalogue(), candidate, AT)

    def unavailable(*args):
        raise TimeoutError("registry unavailable")

    monkeypatch.setattr(monitor, "manifest", unavailable)
    monitor.begin(tmp_path / "before-publication")
    monitor_context.catalogue = complete(
        monitor_context.catalogue, candidate, CANDIDATE["imageId"], DONE
    )
    calls = []

    def manifest(profile, reference):
        calls.append((profile, reference))
        if lookup == "unavailable":
            raise TimeoutError("registry unavailable")
        return {"matching": raw, "missing": None, "unexpected": b"other manifest"}[lookup]

    monkeypatch.setattr(monitor, "manifest", manifest)
    monkeypatch.setattr(monitor, "now", lambda: DONE)
    directory = tmp_path / "after-publication"
    monitor.begin(directory)
    record = monitor_context.catalogue["releases"]["bicep/0.1.0"]
    assert calls == [("bicep", "0.1.0")]
    assert record["candidate"] == candidate
    assert record["state"] == "completed"
    assert record["registryDiscovery"] == {
        "checkedAt": DONE,
        "outcome": "unavailable" if lookup in {"unexpected", "unavailable"} else "checked",
    }
    assert assessment_status(record, DONE) == "unavailable"
    assert not record.get("unexpectedDigests")
    assert read(directory / "plan.json")["targets"] == [
        {"candidate": candidate, "state": "completed"}
    ]
    observation = copy.deepcopy(record)
    observation["latestAttempt"].update(outcome="clean")
    assert assessment_status(observation, DONE) == (
        "clean" if lookup in {"matching", "missing"} else "unavailable"
    )


@pytest.mark.parametrize("previous", [None, "checked"])
def test_completed_release_without_failed_discovery_keeps_digest_only_monitoring(
    monkeypatch, tmp_path, monitor_context, previous
):
    monitor_context.catalogue = complete(
        monitor_context.catalogue, CANDIDATE, CANDIDATE["imageId"], AT
    )
    if previous:
        monitor_context.catalogue["releases"]["bicep/0.1.0"]["registryDiscovery"] = {
            "checkedAt": AT,
            "outcome": previous,
        }
    monkeypatch.setattr(monitor, "manifest", lambda *a: pytest.fail("unneeded tag lookup"))
    monitor.begin(tmp_path)
    assert len(read(tmp_path / "plan.json")["targets"]) == 1


@pytest.mark.parametrize(
    "media_type",
    [
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
    ],
)
def test_unsupported_registry_content_is_retained_without_false_absence(
    monkeypatch, tmp_path, monitor_context, media_type
):
    raw = encode({"schemaVersion": 2, "mediaType": media_type})
    unexpected = sha256(raw)

    def request(url, headers):
        if "/token?" in url:
            return b'{"token":"scoped"}'
        if url.endswith(CANDIDATE["registryDigest"]) or media_type not in headers["Accept"].split(
            ", "
        ):
            raise urllib.error.HTTPError(
                url,
                404,
                "manifest unknown",
                {},
                io.BytesIO(encode({"errors": [{"code": "MANIFEST_UNKNOWN"}]})),
            )
        return raw

    monkeypatch.setattr(registry, "request", request)
    monkeypatch.setattr(monitor, "manifest", registry.manifest)
    monkeypatch.setattr(
        monitor,
        "Evidence",
        lambda: SimpleNamespace(
            ensure=lambda *args: {},
            retain=lambda *args: None,
            publish=lambda *args: None,
        ),
    )
    pulls = []
    monkeypatch.setattr(monitor, "anonymous_pull", lambda candidate: pulls.append(candidate))
    monkeypatch.setattr(monitor.subprocess, "run", lambda *a, **k: None)
    monitor.begin(tmp_path)
    monkeypatch.setattr(monitor, "now", lambda: DONE)
    monitor.scan(tmp_path, 0)
    monitor.finish(tmp_path)
    record = monitor_context.catalogue["releases"]["bicep/0.1.0"]
    entry = record["unexpectedDigests"][unexpected]
    assert entry["latestAttempt"]["outcome"] == "unavailable"
    assert "absenceProof" not in entry
    assert all(c["registryDigest"] != unexpected for c in pulls)
    assert record["candidate"] == CANDIDATE
    with zipfile.ZipFile(tmp_path / "retained/reports-0000.zip") as archive:
        manifests = [
            name
            for name in archive.namelist()
            if unexpected[7:] in name and name.endswith("manifest.json")
        ]
        assert len(manifests) == 1
        assert archive.read(manifests[0]) == raw


@pytest.mark.parametrize("mutation", ["delete", "time", "assessment"])
def test_discovered_public_digest_history_cannot_be_erased(
    monkeypatch, tmp_path, monitor_context, mutation
):
    monkeypatch.setattr(monitor, "manifest", lambda *args: b"unexpected bytes")
    monitor.begin(tmp_path)
    changed = copy.deepcopy(monitor_context.catalogue)
    discoveries = changed["releases"]["bicep/0.1.0"]["unexpectedDigests"]
    entry = next(iter(discoveries.values()))
    if mutation == "delete":
        discoveries.clear()
    elif mutation == "time":
        entry["discoveredAt"] = AT
    else:
        entry["latestAttempt"]["outcome"] = "clean"
    with pytest.raises(ValueError):
        validate_transition(monitor_context.catalogue, changed)


def test_monitor_commits_running_before_workers_and_missing_worker_is_unavailable(
    monkeypatch, tmp_path, monitor_context
):
    events = []

    class Storage:
        def ensure(self, *args):
            return {}

        def retain(self, *args):
            events.append("retained")

        def publish(self, *args):
            events.append("published")
            assert (
                monitor_context.catalogue["releases"]["bicep/0.1.0"]["latestAttempt"]["outcome"]
                == "running"
            )

    monkeypatch.setattr(monitor, "Evidence", Storage)
    monitor.begin(tmp_path)
    record = monitor_context.catalogue["releases"]["bicep/0.1.0"]
    assert record["latestAttempt"]["outcome"] == "running"
    monkeypatch.setattr(monitor, "now", lambda: DONE)
    monitor.finish(tmp_path)
    assert events == ["retained", "published"]
    record = monitor_context.catalogue["releases"]["bicep/0.1.0"]
    assert record["latestAttempt"]["outcome"] == "unavailable"
    assert record["latestAttempt"]["evidenceRelease"] == "image-monitor-456-1"


@pytest.mark.parametrize("missing_history", [False, True])
def test_monitor_keeps_historical_scans_and_warns_without_failing_current_health(
    monkeypatch, tmp_path, monitor_context, missing_history
):
    history = monitor_context
    history.catalogue = complete(history.catalogue, CANDIDATE, CANDIDATE["imageId"], AT)
    replacement = CANDIDATE | {"version": "0.1.1", "attemptId": "124"}
    history.catalogue = complete(
        reserve(history.catalogue, replacement, LATER), replacement, CANDIDATE["imageId"], LATER
    )
    for record in history.catalogue["releases"].values():
        record["delivery"] = "complete"
    monkeypatch.setattr(
        monitor,
        "Evidence",
        lambda: SimpleNamespace(
            ensure=lambda *a: {}, retain=lambda *a: None, publish=lambda *a: None
        ),
    )
    emitted = []
    monkeypatch.setattr(monitor, "outputs", emitted.append)
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monitor.begin(tmp_path)
    targets = read(tmp_path / "plan.json")["targets"]
    assert {t["candidate"]["version"] for t in targets} == {"0.1.0", "0.1.1"}
    for target in targets:
        selected = target["candidate"]
        old = selected["version"] == "0.1.0"
        if old and missing_history:
            continue
        root = tmp_path / "reports" / monitor.target_name(target)
        raw = scan_report()
        if old:
            raw["matches"] = [{"vulnerability": {"id": "CVE-test", "severity": "High"}}]
        assessment = scan_result(raw, selected["imageId"], DONE)
        write(root / "grype.json", raw)
        write(root / "assessment.json", assessment)
        write(root / "sbom.raw.syft.json", {"raw": "original inventory"})
        write(
            root / "sbom.syft.json",
            {
                "artifacts": [{}],
                "source": {"type": "image", "metadata": {"imageID": selected["imageId"]}},
            },
        )
        write(
            root / "observation.json",
            {
                "candidate": selected,
                "assessment": assessment
                | {
                    "digest": selected["registryDigest"],
                    "monitorRunId": "456",
                    "monitorRunAttempt": 1,
                },
            },
        )
    monkeypatch.setattr(monitor, "now", lambda: DONE)
    monitor.finish(tmp_path)
    assert emitted[-1]["attention"] == str(missing_history).lower()
    with zipfile.ZipFile(tmp_path / "retained/reports-0000.zip") as archive:
        assert json.loads(archive.read("bicep-0.1.1/sbom.raw.syft.json")) == {
            "raw": "original inventory"
        }
    assert emitted[-1]["historical_warnings"] == "1"
    notification = json.loads(emitted[-1]["notification"])
    assert notification["attention"] is missing_history
    assert ("bicep/0.1.0" in notification["summary"]) is missing_history
    assert ("Monitor worker did not deliver" in notification["summary"]) is missing_history
    text = summary.read_text()
    assert "bicep/0.1.1: **clean**" in text
    assert "replacement: bicep/0.1.1; monitoring ends: 2026-01-09" in text
    assert history.catalogue["releases"]["bicep/0.1.0"]["latestAttempt"]["outcome"] == (
        "unavailable" if missing_history else "vulnerable"
    )
    old = copy.deepcopy(history.catalogue["releases"]["bicep/0.1.0"])
    monkeypatch.setattr(monitor, "now", lambda: "2026-01-09T00:00:00Z")
    monitor.begin(tmp_path / "expired")
    remaining = read(tmp_path / "expired/plan.json")["targets"]
    assert [target["candidate"]["version"] for target in remaining] == ["0.1.1"]
    assert history.catalogue["releases"]["bicep/0.1.0"] == old

    extended = frozenset({old["registryDigest"]})
    monkeypatch.setattr(monitor, "monitoring_exceptions", lambda: extended)
    monitor.begin(tmp_path / "extended")
    assert history.catalogue["monitoringPolicy"] == {
        "monitorRunId": "456",
        "monitorRunAttempt": 1,
        "supersededDays": 7,
        "exceptions": [old["registryDigest"]],
    }
    resumed = read(tmp_path / "extended/plan.json")["targets"]
    assert [target["candidate"]["version"] for target in resumed] == ["0.1.0", "0.1.1"]
    assert history.catalogue["releases"]["bicep/0.1.0"]["latestAttempt"]["outcome"] == "running"
    monkeypatch.setattr(monitor, "monitoring_exceptions", lambda: pytest.fail("policy reloaded"))
    monkeypatch.setattr(monitor, "now", lambda: "2026-01-09T01:00:00Z")
    monitor.finish(tmp_path / "extended")
    assert emitted[-1]["historical_warnings"] == "1"
    assert "monitoring extended by digest exception" in summary.read_text()


def test_monitor_refuses_an_unknown_digest_exception(monkeypatch, tmp_path, monitor_context):
    monkeypatch.setattr(monitor, "monitoring_exceptions", lambda: {"sha256:" + "f" * 64})
    with pytest.raises(ValueError, match="Unknown monitoring exception"):
        monitor.begin(tmp_path)
    assert not (tmp_path / "plan.json").exists()


def test_monitor_delivery_failure_keeps_running_instead_of_clean(
    monkeypatch, tmp_path, monitor_context
):
    class Storage:
        def ensure(self, *args):
            raise TimeoutError("publication uncertain")

    monkeypatch.setattr(monitor, "Evidence", Storage)
    monitor.begin(tmp_path)
    monkeypatch.setattr(monitor, "now", lambda: DONE)
    with pytest.raises(TimeoutError):
        monitor.finish(tmp_path)
    assert (
        monitor_context.catalogue["releases"]["bicep/0.1.0"]["latestAttempt"]["outcome"]
        == "running"
    )


def test_finish_preserves_diagnostics_beyond_issue_notification_limit(
    monkeypatch, tmp_path, monitor_context, capsys
):
    from test_check_container_monitor_result import run_gate

    history = monitor_context
    second = CANDIDATE | {
        "profile": "shell",
        "registryDigest": "sha256:" + "e" * 64,
        "assessedManifestDigest": "sha256:" + "e" * 64,
    }
    history.catalogue = reserve(history.catalogue, second, AT)
    monkeypatch.setattr(
        monitor,
        "Evidence",
        lambda: SimpleNamespace(
            ensure=lambda *a: {}, retain=lambda *a: None, publish=lambda *a: None
        ),
    )
    emitted = []
    monkeypatch.setattr(monitor, "outputs", emitted.append)
    monitor.begin(tmp_path)
    for target in read(tmp_path / "plan.json")["targets"]:
        candidate = target["candidate"]
        reason = (
            "\n::error::embedded finding\n" + "Earlier diagnostic " * 2000
            if candidate["profile"] == "bicep"
            else "Final image failure reason"
        )
        write(
            tmp_path / "reports" / monitor.target_name(target) / "observation.json",
            {
                "candidate": candidate,
                "assessment": {
                    "digest": candidate["registryDigest"],
                    "monitorRunId": "456",
                    "monitorRunAttempt": 1,
                    "outcome": "unavailable",
                    "assessedAt": DONE,
                    "reason": reason,
                },
            },
        )
    monkeypatch.setattr(monitor, "now", lambda: DONE)
    monitor.finish(tmp_path)
    finish_log = capsys.readouterr().out
    bounded = json.loads(emitted[-1]["notification"])
    assert "Final image failure reason" not in bounded["summary"]
    diagnostics = read(tmp_path / "diagnostics.json")
    assert diagnostics["summary"] in finish_log
    stop = finish_log.splitlines()[0]
    assert stop.startswith("::stop-commands::")
    resume = "::" + stop.removeprefix("::stop-commands::") + "::"
    assert (
        finish_log.index(stop)
        < finish_log.index("::error::embedded finding")
        < finish_log.index(resume)
    )
    assert "finish job log" in bounded["summary"]
    assert diagnostics["problems"] == bounded["problems"]
    result, summary = run_gate(tmp_path, diagnostics["summary"], ATTENTION="true")
    assert result.returncode == 1
    for value in ("shell/0.1.0", second["registryDigest"], "Final image failure reason"):
        assert value in result.stdout and value in summary
    failed, _ = run_gate(
        tmp_path, "", FINISH="failure", MONITOR_DIAGNOSTICS=str(tmp_path / "missing.json")
    )
    assert failed.returncode == 1
    assert "Image assessment details are unavailable" in failed.stdout
    assert "Final image failure reason" in finish_log


def test_monitor_notification_identifies_findings_and_ignores_scan_timestamps():
    catalogue = complete(
        reserve(empty_catalogue(), CANDIDATE, AT), CANDIDATE, CANDIDATE["imageId"], AT
    )
    record = catalogue["releases"]["bicep/0.1.0"]
    record["delivery"] = "complete"
    record["latestAttempt"] = {
        "digest": CANDIDATE["registryDigest"],
        "assessedAt": LATER,
        "outcome": "vulnerable",
        "findings": [
            {"id": "CVE-first", "severity": "High"},
            {"id": "CVE-second", "severity": "Critical"},
        ],
    }

    def details():
        return json.loads(
            monitor.notification(catalogue, monitor.monitoring_health(catalogue, DONE))
        )

    original = details()
    assert original["attention"] is True
    assert original["operationalAttention"] is False
    for expected in (
        "bicep/0.1.0",
        CANDIDATE["registryDigest"],
        "High CVE-first",
        "Critical CVE-second",
        "delivery: complete",
    ):
        assert expected in original["summary"]
    record["latestAttempt"]["assessedAt"] = DONE
    record["latestAttempt"]["findings"].reverse()
    record["latestAttempt"]["monitorRunId"] = "789"
    assert details() == original
    record["latestAttempt"]["findings"].append({"id": "CVE-third", "severity": "High"})
    assert details()["problems"] != original["problems"]

    def public(link):
        return json.loads(
            monitor.notification(
                catalogue,
                monitor.monitoring_health(catalogue, DONE),
                evidence_links={("bicep/0.1.0", CANDIDATE["registryDigest"]): link},
            )
        )

    notice = public("first archive")
    assert "scanner reported 1 Critical, 2 High" in notice["summary"]
    assert "CVE-" not in notice["summary"] and "assessment: vulnerable" not in notice["summary"]
    assert "first archive" in notice["summary"]
    assert public("next archive")["problems"] == notice["problems"] == details()["problems"]
    findings = record["latestAttempt"]["findings"]
    findings.append(findings[-1].copy())
    assert public("first archive") == notice
    findings[0]["id"] = "CVE-replacement"
    changed = public("first archive")
    assert changed["summary"] == notice["summary"] and changed["problems"] != notice["problems"]


def test_monitor_notification_includes_a_candidate_reserved_during_the_scan():
    catalogue = reserve(empty_catalogue(), CANDIDATE, AT)
    report = json.loads(monitor.notification(catalogue, monitor.monitoring_health(catalogue, DONE)))
    assert report["attention"] is True
    assert report["operationalAttention"] is True
    assert "bicep/0.1.0" in report["summary"]
    assert "publication: incomplete" in report["summary"]
    assert "delivery: pending" in report["summary"]


@pytest.mark.parametrize("retired", [False, True])
@pytest.mark.parametrize("change", ["outcome", "reason", "finding", "severity"])
def test_notification_tracks_each_active_unexpected_assessment(change, retired):
    catalogue = reserve(empty_catalogue(), CANDIDATE, AT)
    record = catalogue["releases"]["bicep/0.1.0"]
    record["latestAttempt"] = {
        "digest": CANDIDATE["registryDigest"],
        "assessedAt": LATER,
        "outcome": "unavailable",
    }
    changed_digest = "sha256:" + "d" * 64
    other_digest = "sha256:" + "e" * 64
    record["unexpectedDigests"] = {
        selected: {
            "digest": selected,
            "discoveredAt": AT,
            "latestAttempt": {
                "digest": selected,
                "assessedAt": LATER,
                "outcome": "clean" if change == "outcome" else "vulnerable",
                "findings": []
                if change == "outcome"
                else [{"id": "CVE-first", "severity": "High"}],
            },
        }
        for selected in (other_digest, changed_digest)
    }
    entry = record["unexpectedDigests"][changed_digest]
    if retired:
        entry["absenceProof"] = {
            "digest": changed_digest,
            "digestMissing": True,
            "checkedAt": LATER,
        }

    def details():
        return json.loads(
            monitor.notification(catalogue, monitor.monitoring_health(catalogue, DONE))
        )

    before = details()
    attempt = entry["latestAttempt"]
    if change == "outcome":
        attempt["outcome"] = "vulnerable"
        expected = "assessment: vulnerable"
    elif change == "reason":
        attempt["reason"] = "Registry or scanner assessment unavailable"
        expected = attempt["reason"]
    elif change == "finding":
        attempt["findings"].append({"id": "CVE-new", "severity": "Critical"})
        expected = "Critical CVE-new"
    else:
        attempt["findings"][0]["severity"] = "Critical"
        expected = "Critical CVE-first"
    after = details()
    if retired:
        assert after == before
        assert changed_digest not in after["summary"]
    else:
        assert after["problems"] != before["problems"]
        assert after["summary"] != before["summary"]
        assert changed_digest in after["summary"] and other_digest in after["summary"]
        assert expected in after["summary"]
    attempt["assessedAt"] = DONE
    attempt["monitorRunId"] = "789"
    attempt["findings"].reverse()
    record["unexpectedDigests"] = dict(reversed(list(record["unexpectedDigests"].items())))
    assert details() == after


@pytest.mark.parametrize(
    "state,missing,error,proof",
    [
        ("incomplete", True, False, False),
        ("abandoned", True, False, True),
        ("abandoned", False, False, False),
        ("abandoned", True, True, False),
    ],
)
def test_absence_retirement_requires_abandonment_and_two_confirmed_absences(
    monkeypatch, tmp_path, monitor_context, state, missing, error, proof
):
    if state == "abandoned":
        monitor_context.catalogue = abandon(
            monitor_context.catalogue, "bicep/0.1.0", "retained candidate lost", AT
        )
    calls = []

    def manifest(profile, reference):
        calls.append(reference)
        if error:
            raise TimeoutError("registry unavailable")
        return None if missing else b"manifest"

    def unavailable(candidate):
        raise ValueError("image is unavailable")

    monkeypatch.setattr(monitor, "manifest", manifest)
    monkeypatch.setattr(monitor, "anonymous_pull", unavailable)
    monitor.begin(tmp_path)
    monitor.scan(tmp_path, 0)
    result = read(tmp_path / "reports/bicep-0.1.0/observation.json")["assessment"]
    assert ("absenceProof" in result) == proof
    if proof:
        assert calls == [CANDIDATE["version"], CANDIDATE["registryDigest"], CANDIDATE["version"]]


def test_monitor_rejects_forged_clean_observation(monkeypatch, tmp_path, monitor_context):
    monitor.begin(tmp_path)
    directory = tmp_path / "reports/bicep-0.1.0"
    raw = scan_report()
    raw["matches"] = [{"vulnerability": {"id": "CVE-test", "severity": "High"}}]
    assessment = scan_result(raw, CANDIDATE["imageId"], DONE)
    write(directory / "grype.json", raw)
    write(directory / "assessment.json", assessment)
    write(
        directory / "sbom.syft.json",
        {
            "artifacts": [{}],
            "source": {"type": "image", "metadata": {"imageID": CANDIDATE["imageId"]}},
        },
    )
    write(
        directory / "observation.json",
        {
            "candidate": CANDIDATE,
            "assessment": assessment
            | {
                "outcome": "clean",
                "digest": CANDIDATE["registryDigest"],
                "monitorRunId": "456",
                "monitorRunAttempt": 1,
            },
        },
    )
    monkeypatch.setattr(monitor, "now", lambda: DONE)
    with pytest.raises(ValueError, match="scanner report"):
        monitor.finish(tmp_path)
    assert monitor_context.calls == ["456/1/monitor-start"]


@pytest.mark.parametrize(
    "operation,stage,error,fields",
    [
        (
            "anonymous_pull",
            "anonymous image pull",
            urllib.error.HTTPError(
                "https://example.invalid/secret", 403, "secret", Message(), None
            ),
            {"type": "HTTPError", "code": 403},
        ),
        (
            "manifest",
            "registry manifest lookup",
            urllib.error.HTTPError(
                "https://example.invalid/secret", 429, "secret", Message(), None
            ),
            {"type": "HTTPError", "code": 429},
        ),
        (
            "anonymous_pull",
            "anonymous image pull",
            urllib.error.URLError(ConnectionResetError(104, "secret")),
            {"type": "URLError"},
        ),
        (
            "application_inventory",
            "application inventory restore",
            ValueError("secret"),
            {"type": "ValueError"},
        ),
        (
            "assess",
            "vulnerability assessment",
            subprocess.CalledProcessError(17, ["grype", "secret"], "secret", "secret"),
            {"type": "CalledProcessError", "returncode": 17},
        ),
        (
            "assess",
            "vulnerability assessment",
            subprocess.TimeoutExpired(["syft", "secret"], 30, "secret", "secret"),
            {"type": "TimeoutExpired", "timeout": 30},
        ),
    ],
)
def test_monitor_retains_failure_diagnostics_without_credentials(
    monkeypatch, tmp_path, monitor_context, capsys, operation, stage, error, fields
):
    monkeypatch.setattr(monitor, "anonymous_pull", lambda value: value["imageId"])
    monkeypatch.setattr(monitor, "application_inventory", lambda *a, **k: None)
    monkeypatch.setattr(monitor.subprocess, "run", lambda *a, **k: None)
    monkeypatch.setattr(
        monitor,
        "Evidence",
        lambda: SimpleNamespace(
            ensure=lambda *a: {}, retain=lambda *a: None, publish=lambda *a: None
        ),
    )

    def fail(*args, **kwargs):
        raise error

    if operation == "manifest":
        monitor_context.catalogue = abandon(
            monitor_context.catalogue, "bicep/0.1.0", "retained candidate lost", AT
        )
    emitted = []
    monkeypatch.setattr(monitor, "outputs", emitted.append)
    monitor.begin(tmp_path)
    monkeypatch.setattr(monitor, operation, fail)
    monkeypatch.setattr(monitor, "now", lambda: DONE)
    monitor.scan(tmp_path, 0)
    scan_log = capsys.readouterr().out
    monitor.finish(tmp_path)
    attempt = monitor_context.catalogue["releases"]["bicep/0.1.0"]["latestAttempt"]
    diagnostic = attempt["diagnostic"]
    assert attempt["outcome"] == "unavailable"
    assert emitted[-1]["attention"] == "true"
    assert diagnostic["stage"] == stage
    assert diagnostic["errors"][0].items() >= fields.items()
    assert diagnostic["errors"][0]["frames"][-1]["function"] == "fail"
    if isinstance(error, urllib.error.URLError) and not isinstance(error, urllib.error.HTTPError):
        assert diagnostic["errors"][1]["type"] == "ConnectionResetError"
        assert diagnostic["errors"][1]["errno"] == 104
    with zipfile.ZipFile(tmp_path / "retained/reports-0000.zip") as archive:
        retained = json.loads(archive.read("bicep-0.1.0/observation.json"))
    assert retained["assessment"]["diagnostic"] == diagnostic
    logged = json.loads(scan_log)
    assert logged == {"target": "bicep-0.1.0", "diagnostic": diagnostic}
    assert attempt["reason"] in json.loads(emitted[-1]["notification"])["summary"]
    serialized = json.dumps([retained, logged, emitted, capsys.readouterr().out])
    assert "secret" not in serialized
    assert str(tmp_path) not in serialized
    assert str(ROOT).replace("\\", "\\\\") not in serialized


def test_monitor_diagnostic_bounds_chains_and_frames():
    error = ValueError("unretained details")
    error.__cause__ = error
    assert len(monitor.failure_details("test", error)["errors"]) == 1
    for _ in range(10):
        outer = ValueError("unretained details")
        outer.__cause__ = error
        error = outer

    def nested(depth):
        if depth:
            nested(depth - 1)
        else:
            raise error

    with pytest.raises(ValueError) as caught:
        nested(20)
    diagnostic = monitor.failure_details("test", caught.value)
    assert len(diagnostic["errors"]) == 4
    assert len(diagnostic["errors"][0]["frames"]) == 8
    reason = monitor.failure_reason(diagnostic)
    diagnostic["errors"][0]["frames"] = []
    assert monitor.failure_reason(diagnostic) == reason


def test_failed_jobs_only_monitor_retry_cannot_claim_a_new_scan(
    monkeypatch, tmp_path, monitor_context
):
    monitor.begin(tmp_path)
    monkeypatch.setattr(monitor, "context", lambda *a: (CANDIDATE["sourceCommit"], "456", "2"))
    with pytest.raises(ValueError, match="another workflow attempt"):
        monitor.scan(tmp_path, 0)


@pytest.mark.parametrize(
    "code,error,absent",
    [
        (404, "MANIFEST_UNKNOWN", True),
        (404, "NAME_UNKNOWN", False),
        (401, "UNAUTHORIZED", False),
        (500, "UNKNOWN", False),
    ],
)
def test_registry_absence_does_not_confuse_authentication_or_server_errors(
    monkeypatch, code, error, absent
):
    def request(url, headers):
        if "/token?" in url:
            return b'{"token":"scoped"}'
        raise urllib.error.HTTPError(
            url, code, "error", {}, io.BytesIO(encode({"errors": [{"code": error}]}))
        )

    monkeypatch.setattr(registry, "request", request)
    if absent:
        assert registry.manifest("bicep", "0.1.0") is None
    else:
        with pytest.raises((ValueError, urllib.error.HTTPError)):
            registry.manifest("bicep", "0.1.0")


@pytest.mark.parametrize(
    "media_type",
    [
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
    ],
)
@pytest.mark.parametrize("reference", ["0.1.0", "sha256:" + "d" * 64])
@pytest.mark.parametrize("authenticated", [False, True])
@pytest.mark.parametrize("profile", ["bicep", "graphviz"])
def test_registry_negotiation_retains_existing_manifest_bytes(
    monkeypatch, media_type, reference, authenticated, profile
):
    raw = encode({"schemaVersion": 2, "mediaType": media_type})
    monkeypatch.setenv("GITHUB_ACTOR", "publisher")
    monkeypatch.setenv("GH_TOKEN", "test-token")

    def request(url, headers):
        if "/token?" in url:
            assert f"repository%3Asokolaidev%2Fmaf-extensions%2F{profile}%3A" in url
            return b'{"token":"scoped"}'
        if media_type not in headers["Accept"].split(", "):
            raise urllib.error.HTTPError(
                url,
                404,
                "unsupported media type",
                {},
                io.BytesIO(encode({"errors": [{"code": "MANIFEST_UNKNOWN"}]})),
            )
        assert f"/maf-extensions/{profile}/manifests/" in url
        return raw

    monkeypatch.setattr(registry, "request", request)
    assert registry.manifest(profile, reference, authenticated=authenticated) == raw


@pytest.mark.parametrize("browser_inventory", [False, True])
def test_freshness_refresh_preserves_approval_reports_and_uses_same_image(
    monkeypatch, tmp_path, browser_inventory
):
    raw = scan_report()
    write(tmp_path / "grype.json", raw)
    write(tmp_path / "assessment.json", scan_result(raw, CANDIDATE["imageId"], AT))
    for name in ("grype.yaml", "sbom.syft.json", "sbom.spdx.json"):
        write(tmp_path / name, {})
    if browser_inventory:
        write(tmp_path / "sbom.raw.syft.json", {"original": "browser package inventory"})
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    calls = []
    monkeypatch.setattr(registry, "now", lambda: LATER)

    def refresh(directory, image):
        calls.append(image)
        for name in before:
            write(directory / name, {"refreshed": name})

    monkeypatch.setattr(registry, "assess", refresh)
    registry.fresh_assessment(tmp_path, CANDIDATE)
    assert calls == [CANDIDATE["imageId"]]
    for name, raw_bytes in before.items():
        assert (tmp_path / f"approval-{name}").read_bytes() == raw_bytes
        assert read(tmp_path / name) == {"refreshed": name}


@pytest.mark.parametrize("severity", ["High", "Critical"])
def test_only_critical_findings_prevent_registry_publication(monkeypatch, tmp_path, severity):
    raw = scan_report()
    raw["matches"] = [
        {
            "vulnerability": {
                "id": "CVE-example",
                "severity": severity,
                "fix": {"state": "not-fixed"},
            }
        }
    ]
    write(tmp_path / "candidate.json", CANDIDATE)
    write(tmp_path / "manifest.json", {})
    write(tmp_path / "grype.json", raw)
    write(tmp_path / "sbom.syft.json", {})
    write(tmp_path / "assessment.json", scan_result(raw, CANDIDATE["imageId"], AT))
    monkeypatch.setattr(registry, "validate_preparation", lambda *a: None)
    monkeypatch.setattr(registry, "validate_layout", lambda *a: {})
    monkeypatch.setattr(registry, "verify_registry_manifest", lambda *a: None)
    monkeypatch.setattr(registry, "load_retained", lambda *a: None)
    monkeypatch.setattr(registry, "manifest", lambda *a, **kw: pytest.fail("registry reached"))
    monkeypatch.setattr(registry, "run", lambda *a, **kw: pytest.fail("registry push reached"))
    monkeypatch.setattr(registry, "now", lambda: AT)
    if severity == "Critical":
        with pytest.raises(ValueError, match="complete passing scan"):
            registry.promote(tmp_path, MemoryHistory())
    else:

        class RegistryReached(Exception):
            pass

        def reached(*args, **kwargs):
            raise RegistryReached

        monkeypatch.setattr(registry, "manifest", reached)
        with pytest.raises(RegistryReached):
            registry.promote(tmp_path, MemoryHistory())
        assert read(tmp_path / "assessment.json")["outcome"] == "vulnerable"


@pytest.mark.parametrize("completed", [False, True])
def test_rerun_never_rebuilds_when_original_artifact_is_lost(monkeypatch, tmp_path, completed):
    history = MemoryHistory()
    if completed:
        history.catalogue = complete(history.catalogue, CANDIDATE, "sha256:" + "d" * 64, LATER)
    monkeypatch.setattr("container_release_preflight.History", lambda: history)
    monkeypatch.setattr(dispatcher, "context", lambda: (CANDIDATE["sourceCommit"], "123", "2"))
    monkeypatch.setattr(dispatcher, "retained_available", lambda run_id: False)
    monkeypatch.setattr(dispatcher, "prepare", lambda *a: pytest.fail("rerun must never rebuild"))
    outputs = []
    monkeypatch.setattr(dispatcher, "outputs", outputs.append)
    if completed:
        dispatcher.dispatch("bicep", "0.1.0", tmp_path / "build", tmp_path / "selection")
        assert outputs[-1]["mode"] == "delivery"
        assert read(tmp_path / "selection/candidate.json") == CANDIDATE
    else:
        with pytest.raises(ValueError, match="rebuild requires"):
            dispatcher.dispatch("bicep", "0.1.0", tmp_path / "build", tmp_path / "selection")
        assert outputs == [{"lost": "true"}]


def test_uncertain_artifact_listing_does_not_abandon_version(monkeypatch):
    def request(*args, **kwargs):
        raise TimeoutError("GitHub unavailable")

    monkeypatch.setattr(GitHub, "request", request)
    with pytest.raises(TimeoutError):
        dispatcher.retained_available("123")


def test_failed_preparation_reports_cannot_resume_publication(monkeypatch):
    workflow = yaml.safe_load((ROOT / ".github/workflows/container-image-release.yml").read_text())
    step = next(
        s
        for s in workflow["jobs"]["prepare"]["steps"]
        if s.get("name") == "Retain failed preparation reports"
    )
    assert step["if"] == "failure() && steps.candidate.outcome == 'failure'"
    assert step["with"]["path"] == "${{ runner.temp }}/candidate/*.json"
    name = (
        step["with"]["name"]
        .replace("${{ github.run_id }}", "123")
        .replace("${{ github.run_attempt }}", "1")
    )
    monkeypatch.setattr(
        GitHub,
        "request",
        lambda *args: encode({"total_count": 1, "artifacts": [{"name": name, "expired": False}]}),
    )
    assert not dispatcher.retained_available("123")


def test_qualification_authenticates_before_pull_or_execution(monkeypatch, tmp_path):
    monkeypatch.setattr(publisher, "selected", lambda directory: CANDIDATE)
    events = []

    def reject(*args):
        events.append("verify")
        raise ValueError("untrusted signer")

    monkeypatch.setattr(publisher, "verify_candidate", reject)
    monkeypatch.setattr(publisher, "anonymous_pull", lambda *a: pytest.fail("must not pull"))
    monkeypatch.setattr(publisher, "check", lambda *a: pytest.fail("must not execute"))
    with pytest.raises(ValueError, match="untrusted signer"):
        publisher.qualify(tmp_path)
    assert events == ["verify"]


@pytest.mark.parametrize("recovery_writer", [False, True])
def test_completion_is_committed_only_after_durable_evidence_and_retry_keeps_identity(
    monkeypatch, tmp_path, recovery_writer
):
    history = MemoryHistory()
    head_reads = []
    read_head = history.head

    def counted_head():
        head_reads.append(None)
        return read_head()

    monkeypatch.setattr(history, "head", counted_head)
    stored = {}
    events = []

    class Storage:
        def find(self, tag):
            return None

        def ensure(self, tag, source):
            assert source == CANDIDATE["sourceCommit"]
            return {"id": 1}

        def retain(self, release, directory, files):
            assert history.catalogue["releases"]["bicep/0.1.0"]["state"] == "incomplete"
            for name in files:
                stored[name] = (directory / name).read_bytes()
            events.append("retained")

        def fetch(self, tag, directory):
            directory.mkdir(parents=True)
            for name, raw in stored.items():
                (directory / name).write_bytes(raw)
            events.append("recovered")

    monkeypatch.setattr(publisher, "History", lambda: history)
    monkeypatch.setattr(publisher, "Evidence", Storage)
    monkeypatch.setattr(publisher, "context", lambda: (CANDIDATE["sourceCommit"], "123", "1"))
    monkeypatch.setattr(publisher, "now", lambda: LATER)
    monkeypatch.setattr(publisher, "outputs", lambda values: None)
    monkeypatch.setattr(
        publisher, "verify_candidate", lambda *args: {"candidateIdentityVerified": True}
    )
    initial = tmp_path / "initial"
    write(initial / "candidate.json", CANDIDATE)
    monkeypatch.setenv("APPROVED_CANDIDATE_SHA256", digest(initial / "candidate.json"))
    for name in (
        "manifest.json",
        "build.json",
        "sbom.syft.json",
        "sbom.spdx.json",
        "grype.json",
        "runtime.json",
        "provenance.jsonl",
        "sbom.jsonl",
    ):
        write(initial / name, {})
    write(
        initial / "qualification.json",
        {
            "candidate": CANDIDATE,
            "runId": "123",
            "anonymousPullVerified": True,
            "identity": {"candidateIdentityVerified": True},
        },
    )
    if recovery_writer:
        publisher.complete_candidate(initial, CANDIDATE, source="d" * 40, run_id="789", attempt="1")
    else:
        publisher.retain_and_complete(initial)
    completed = copy.deepcopy(history.catalogue)
    assert len(head_reads) == 2  # Reservation and the snapshot returned by append.
    assert events == ["retained"]
    assert history.calls == ["789/1/complete" if recovery_writer else "123/1/complete"]
    assert completed["releases"]["bicep/0.1.0"]["delivery"] == "pending"
    retry = tmp_path / "retry"
    write(retry / "candidate.json", CANDIDATE)
    monkeypatch.setattr(publisher, "now", lambda: DONE)
    publisher.retain_and_complete(retry)
    assert history.catalogue == completed
    assert len(head_reads) == 3
    assert events == ["retained", "recovered"]
    assert read(retry / "retained/completion-predicate.json") == read(
        initial / "completion-predicate.json"
    )


def test_candidate_hash_is_checked_before_publication(monkeypatch, tmp_path):
    write(tmp_path / "candidate.json", CANDIDATE)
    monkeypatch.setattr(publisher, "context", lambda: (CANDIDATE["sourceCommit"], "123", "1"))
    monkeypatch.setenv("APPROVED_CANDIDATE_SHA256", "sha256:" + "e" * 64)
    with pytest.raises(ValueError, match="presented for approval"):
        publisher.selected(tmp_path)


@pytest.mark.parametrize("change", ["none", "candidate", "assessment", "missing"])
def test_promotion_reuses_only_exact_protected_approval(tmp_path, monkeypatch, change):
    protected = tmp_path / "protected"
    retry = tmp_path / "retry"
    for directory in (protected, retry):
        write(directory / "candidate.json", CANDIDATE)
    write(retry / "assessment.json", {"outcome": "clean"})
    monkeypatch.setenv("DISPLAYED_ASSESSMENT_SHA256", digest(retry / "assessment.json"))
    monkeypatch.setenv("APPROVED_CANDIDATE_SHA256", digest(protected / "candidate.json"))
    monkeypatch.setattr(publisher, "context", lambda: (CANDIDATE["sourceCommit"], "123", "1"))
    reviews = [{"state": "approved", "environments": [{"name": "container-release"}]}]
    monkeypatch.setattr(GitHub, "request", lambda *a: encode(reviews))
    publisher.approval(protected)

    record = protected / "approval.json"
    if change == "candidate":
        write(retry / "candidate.json", {**CANDIDATE, "version": "0.1.1"})
        monkeypatch.setenv("APPROVED_CANDIDATE_SHA256", digest(retry / "candidate.json"))
    elif change == "assessment":
        write(retry / "assessment.json", {"outcome": "vulnerable"})
    elif change == "missing":
        record.unlink()
    monkeypatch.setattr(publisher, "context", lambda: (CANDIDATE["sourceCommit"], "123", "2"))
    monkeypatch.setattr(GitHub, "request", lambda *a: pytest.fail("retry queried live approvals"))
    monkeypatch.setattr(
        sys,
        "argv",
        ["publish", "promote", "--directory", str(retry), "--approval-record", str(record)],
    )
    if change == "none":

        def promote(directory):
            assert read(directory / "approval.json") == read(record)
            return CANDIDATE

        monkeypatch.setattr(publisher, "promote", promote)
        monkeypatch.setattr(publisher, "outputs", lambda values: None)
        publisher.main()
    else:
        monkeypatch.setattr(
            publisher, "promote", lambda *a: pytest.fail("unexpected registry write")
        )
        with pytest.raises((ValueError, FileNotFoundError)):
            publisher.main()


def test_capture_requires_a_live_protected_review(tmp_path, monkeypatch):
    monkeypatch.setattr(publisher, "selected", lambda path: CANDIDATE)
    monkeypatch.setattr(GitHub, "request", lambda *a: encode([]))
    with pytest.raises(ValueError, match="No protected container-release approval"):
        publisher.approval(tmp_path)
    assert not (tmp_path / "approval.json").exists()


class AssetGitHub(GitHub):
    def __init__(self):
        self.inventory = []
        self.blobs = {}
        self.fail_after_upload = False

    def assets(self, release_id):
        return copy.deepcopy(self.inventory)

    def request(self, endpoint, **kwargs):
        name = endpoint.split("?name=")[-1]
        raw = kwargs["payload"].read_bytes()
        aid = len(self.inventory) + 1
        self.inventory.append(
            {"id": aid, "name": name, "state": "uploaded", "digest": sha256(raw), "size": len(raw)}
        )
        self.blobs[aid] = raw
        if self.fail_after_upload:
            self.fail_after_upload = False
            raise TimeoutError("upload acknowledgement lost")
        return b"{}"

    def download_file(self, asset_id, destination):
        with destination.open("xb") as stream:
            stream.write(self.blobs[asset_id])


def test_asset_upload_uncertainty_is_reconciled_without_replacement(tmp_path):
    github = AssetGitHub()
    github.fail_after_upload = True
    evidence = Evidence(github)
    write(tmp_path / "report.json", {"evidence": True})
    files = {"report.json": digest(tmp_path / "report.json")}
    release = {"id": 1, "draft": True}
    with pytest.raises(TimeoutError):
        evidence.retain(release, tmp_path, files)
    evidence.retain(release, tmp_path, files)
    assert len(github.inventory) == 1
    write(tmp_path / "report.json", {"evidence": False})
    with pytest.raises(ValueError, match="retained evidence"):
        evidence.retain(release, tmp_path, {"report.json": digest(tmp_path / "report.json")})


def test_downloaded_asset_bytes_must_match_metadata(tmp_path):
    github = AssetGitHub()
    github.blobs[1] = b"substituted"
    asset = {"id": 1, "state": "uploaded", "size": 8, "digest": sha256(b"original")}
    with pytest.raises(ValueError, match="differs"):
        Evidence(github).download(asset, tmp_path / "report", asset["digest"])


@pytest.mark.parametrize("kind", ["regular", "symlink", "corrupt"])
def test_scanner_install_authenticates_bytes_before_extracting_executable(kind):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        entry = tarfile.TarInfo("syft")
        entry.size = 4
        if kind == "symlink":
            entry.type = tarfile.SYMTYPE
            entry.linkname = "elsewhere"
        archive.addfile(entry, io.BytesIO(b"tool"))
    raw = buffer.getvalue()
    expected = hashlib.sha256(raw).hexdigest() if kind != "corrupt" else "0" * 64
    if kind == "regular":
        assert executable(raw, "syft", expected) == b"tool"
    else:
        with pytest.raises(ValueError):
            executable(raw, "syft", expected)


@pytest.mark.parametrize("token", ["GH_TOKEN", "GITHUB_TOKEN"])
def test_scanner_api_download_uses_fixed_repository_and_bounded_asset(monkeypatch, token):
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setenv(token, "test-token")
    release = {
        "tag_name": "v1.54.0",
        "assets": [{"id": 123, "name": "syft_1.54.0_linux_amd64.tar.gz", "size": 7}],
    }

    def metadata(command, *, timeout):
        assert command == [
            "gh",
            "api",
            "--hostname",
            "github.com",
            "repos/anchore/syft/releases/tags/v1.54.0",
        ]
        assert timeout == 120
        return json.dumps(release).encode()

    def asset(command, *, stdout, check, timeout):
        assert command == [
            "gh",
            "api",
            "--hostname",
            "github.com",
            "repos/anchore/syft/releases/assets/123",
            "-H",
            "Accept: application/octet-stream",
        ]
        assert check and timeout == 120
        stdout.write(b"archive")

    monkeypatch.setattr(scanners.subprocess, "check_output", metadata)
    monkeypatch.setattr(scanners.subprocess, "run", asset)
    assert scanners.download("syft", "1.54.0") == b"archive"


@pytest.mark.parametrize("kind", ["tag", "missing", "duplicate", "id", "size", "truncated", "http"])
def test_scanner_api_download_rejects_invalid_assets(monkeypatch, kind):
    monkeypatch.setenv("GH_TOKEN", "test-token")
    asset = {"id": 123, "name": "syft_1.54.0_linux_amd64.tar.gz", "size": 7}
    release = {"tag_name": "v1.54.0", "assets": [asset]}
    if kind == "tag":
        release["tag_name"] = "v0.0.0"
    elif kind == "missing":
        release["assets"] = []
    elif kind == "duplicate":
        release["assets"] = [asset, asset]
    elif kind == "id":
        asset["id"] = "https://example.com"
    elif kind == "size":
        asset["size"] = scanners.LIMIT + 1

    def download_asset(command, *, stdout, check, timeout):
        assert kind in {"truncated", "http"}
        if kind == "http":
            raise subprocess.CalledProcessError(1, command)
        stdout.write(b"short")

    monkeypatch.setattr(scanners.subprocess, "check_output", lambda *a, **kw: json.dumps(release))
    monkeypatch.setattr(scanners.subprocess, "run", download_asset)
    with pytest.raises(subprocess.CalledProcessError if kind == "http" else ValueError):
        scanners.download("syft", "1.54.0")


def test_scanner_public_download_remains_bounded_without_credentials(monkeypatch):
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)

    def public(url, *, timeout):
        assert url == (
            "https://github.com/anchore/syft/releases/download/v1.54.0/"
            "syft_1.54.0_linux_amd64.tar.gz"
        )
        assert timeout == 120
        return io.BytesIO(b"archive")

    monkeypatch.setattr(scanners.urllib.request, "urlopen", public)
    assert scanners.download("syft", "1.54.0") == b"archive"


def test_empty_pages_export_has_no_security_success_claim(tmp_path):
    class Empty(HistoryStub):
        pass

    export(tmp_path, Empty())
    assert not (tmp_path / "monitoring-exceptions.json").exists()
    assert read(tmp_path / "catalogue.json")["catalogue"]["releases"] == {}
    assert "view report" in (tmp_path / "badge.svg").read_text()
    assert "passing" not in (tmp_path / "badge.svg").read_text()


class HistoryStub:
    def head(self):
        return None


def test_release_dispatch_lists_profiles_alphabetically():
    release = yaml.safe_load((ROOT / ".github/workflows/container-image-release.yml").read_text())
    options = release[True]["workflow_dispatch"]["inputs"]["profile"]["options"]
    assert options == sorted(profiles())


def test_workflow_writer_locks_and_privilege_separation():
    release = yaml.safe_load((ROOT / ".github/workflows/container-image-release.yml").read_text())
    monitor_workflow = yaml.safe_load(
        (ROOT / ".github/workflows/container-image-monitor.yml").read_text()
    )
    recovery = yaml.safe_load((ROOT / ".github/workflows/container-image-recover.yml").read_text())
    tracking = yaml.safe_load((ROOT / ".github/workflows/reconcile-image-requests.yml").read_text())
    for workflow, jobs in [
        (release, ("reserve", "complete", "deliver", "abandon", "retire-lost-candidate")),
        (monitor_workflow, ("begin", "finish")),
        (recovery, ("write",)),
        (tracking, ("reconcile",)),
    ]:
        for name in jobs:
            assert workflow["jobs"][name]["concurrency"] == {
                "group": "container-security-catalogue",
                "queue": "max",
                "cancel-in-progress": False,
            }
    assert release["jobs"]["approve"]["environment"]["name"] == "container-release"
    assert release["jobs"]["qualify"]["permissions"] == {"contents": "read", "attestations": "read"}
    assert "permissions" not in monitor_workflow["jobs"]["scan"]
    assert monitor_workflow["permissions"] == {"contents": "read"}
    assert release["jobs"]["promote"]["permissions"]["actions"] == "read"
    assert {
        name
        for name, job in release["jobs"].items()
        if job.get("permissions", {}).get("artifact-metadata") == "write"
    } == {"promote", "sign-completion"}


def test_page_status_boundary_in_node():
    import shutil

    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is needed for the browser status boundary check")
    subprocess.run(
        [node, "--test", "tests/container_security_page.cjs"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )


def test_recovery_delivery_keeps_original_evidence_source_and_new_writer_identity(
    monkeypatch, tmp_path
):
    history = MemoryHistory()
    write(tmp_path / "evidence-index.json", {})
    write(tmp_path / "completion.jsonl", {})
    evidence_hash = digest(tmp_path / "evidence-index.json")
    history.catalogue = complete(history.catalogue, CANDIDATE, evidence_hash, LATER)
    calls = []
    original_append = history.append

    def append(transform, **kwargs):
        assert kwargs["source"] == "d" * 40
        return original_append(transform, **kwargs)

    class Storage:
        github = SimpleNamespace(assets=lambda _id: [])

        def ensure(self, tag, source):
            assert source == CANDIDATE["sourceCommit"]
            return {"id": 1}

        def retain(self, release, directory, files):
            assert "completion.jsonl" in files
            calls.append("retained")

        def publish(self, release, source):
            assert source == CANDIDATE["sourceCommit"]
            calls.append("published")

    def verify(expected, directory, *, bundles):
        assert expected == CANDIDATE | {"evidenceIndexSha256": evidence_hash}
        assert bundles
        calls.append("verified")

    monkeypatch.setattr(history, "append", append)
    monkeypatch.setattr(publisher, "History", lambda: history)
    monkeypatch.setattr(publisher, "Evidence", Storage)
    monkeypatch.setattr(publisher, "verify_identity", verify)
    monkeypatch.setattr(publisher, "now", lambda: DONE)
    publisher.deliver_candidate(tmp_path, CANDIDATE, source="d" * 40, run_id="789", attempt="1")
    assert calls == ["verified", "retained", "published"]
    assert history.calls == ["789/1/deliver"]
    assert history.catalogue["releases"]["bicep/0.1.0"]["delivery"] == "complete"


@pytest.fixture
def drawio_monitor(monkeypatch, tmp_path, monitor_context):
    import prepare_container_release as preparation

    packages = [
        {"name": name, "version": "1.0.0"} for name in ("draw.io", "electron", "dependency")
    ]
    runtime = {
        "profile": "drawio-export",
        "imageId": CANDIDATE["imageId"],
        "drawio": {"versions": {"packageInventory": packages}},
    }
    remote = {"runtime.json": encode(runtime)}
    remote["preparation-index.json"] = encode({"runtime.json": sha256(remote["runtime.json"])})
    candidate = CANDIDATE | {
        "profile": "drawio-export",
        "preparationEvidenceSha256": sha256(remote["preparation-index.json"]),
    }
    state = {"missing": None, "unavailable": False, "duplicates": False}

    def assets(_):
        result = [
            {"id": i, "name": name, "state": "uploaded", "size": len(raw), "digest": sha256(raw)}
            for i, (name, raw) in enumerate(remote.items(), 1)
        ]
        return result + result if state["duplicates"] else result

    def download(asset_id, destination):
        destination.write_bytes(list(remote.values())[asset_id - 1])

    class DownloadGitHub(GitHub):
        def assets(self, release_id):
            return assets(release_id)

        def download_file(self, asset_id, destination):
            download(asset_id, destination)

    class Storage(Evidence):
        def __init__(self):
            super().__init__(DownloadGitHub())

        def find(self, tag):
            assert tag == "image-drawio-export-v0.1.0"
            return None if state["unavailable"] else {"id": 1}

        def ensure(self, tag, source):
            return {}

        def retain(self, release, directory, files):
            pass

        def publish(self, release, source):
            return {}

    def run(command, **kwargs):
        if command[0] == "syft":
            destination = Path(
                next(arg.split("=", 1)[1] for arg in command if arg.startswith("syft-json="))
            )
            present = [p for p in packages if state["missing"] not in (p["name"], "all")]
            write(
                destination,
                {
                    "artifacts": [{"name": "os-package", "version": "1"}] + present,
                    "source": {"type": "image", "metadata": {"imageID": candidate["imageId"]}},
                },
            )

    def subprocess_run(command, **kwargs):
        if command[0] == "grype":
            write(Path(command[command.index("--file") + 1]), scan_report())
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(monitor, "Evidence", Storage)
    monkeypatch.setattr(monitor, "anonymous_pull", lambda value: value["imageId"])
    monkeypatch.setattr(preparation, "run", run)
    monkeypatch.setattr(preparation, "now", lambda: DONE)
    monkeypatch.setattr(preparation.subprocess, "run", subprocess_run)
    monitor_context.catalogue = reserve(empty_catalogue(), candidate, AT)
    monitor.begin(tmp_path)
    monkeypatch.setattr(monitor, "now", lambda: DONE)
    return SimpleNamespace(
        state=state,
        remote=remote,
        candidate=candidate,
        history=monitor_context,
        reports=tmp_path / "reports/drawio-export-0.1.0",
    )


@pytest.mark.parametrize("missing", [None, "draw.io", "electron", "dependency", "all"])
def test_drawio_monitor_requires_approved_application_packages(tmp_path, drawio_monitor, missing):
    drawio_monitor.state["missing"] = missing
    monitor.scan(tmp_path, 0)
    monitor.finish(tmp_path)
    result = drawio_monitor.history.catalogue["releases"]["drawio-export/0.1.0"]["latestAttempt"]
    assert result["outcome"] == ("clean" if missing is None else "unavailable")
    with zipfile.ZipFile(tmp_path / "retained/reports-0000.zip") as archive:
        for name, raw in drawio_monitor.remote.items():
            assert archive.read(f"drawio-export-0.1.0/{name}") == raw


@pytest.mark.parametrize("fault", ["unavailable", "duplicates", "index", "runtime", "image"])
def test_drawio_monitor_rejects_unbound_application_inventory(
    monkeypatch, tmp_path, drawio_monitor, fault
):
    if fault in {"unavailable", "duplicates"}:
        drawio_monitor.state[fault] = True
    elif fault == "index":
        drawio_monitor.remote["preparation-index.json"] = encode({})
    elif fault == "runtime":
        drawio_monitor.remote["runtime.json"] = encode({})
    else:
        monkeypatch.setattr(monitor, "anonymous_pull", lambda _: "sha256:" + "d" * 64)
    monitor.scan(tmp_path, 0)
    assert (
        read(drawio_monitor.reports / "observation.json")["assessment"]["outcome"] == "unavailable"
    )
    assert not (drawio_monitor.reports / "grype.json").exists()


@pytest.mark.parametrize("fault", ["sbom", "index", "runtime", "missing-runtime"])
def test_drawio_monitor_finish_rechecks_transferred_inventory(tmp_path, drawio_monitor, fault):
    monitor.scan(tmp_path, 0)
    root = drawio_monitor.reports
    if fault == "sbom":
        sbom = read(root / "sbom.syft.json")
        sbom["artifacts"] = [{"name": "os-package", "version": "1"}]
        write(root / "sbom.syft.json", sbom)
    elif fault == "missing-runtime":
        (root / "runtime.json").unlink()
    else:
        write(root / ("preparation-index.json" if fault == "index" else "runtime.json"), {})
    with pytest.raises((ValueError, OSError)):
        monitor.finish(tmp_path)
    assert drawio_monitor.history.calls == ["456/1/monitor-start"]
