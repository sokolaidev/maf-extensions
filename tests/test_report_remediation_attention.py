"""Unmapped findings and rebuild-only fixes must reach maintainers without notification spam."""

from __future__ import annotations

import io
import json
import sys
import zipfile
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import report_remediation_attention as report  # noqa: E402


def test_partial_platform_rerun_recovers_siblings_from_the_same_qualification():
    old, new = "2026-12-01T10:00:00Z", "2026-12-01T11:00:00Z"
    artifacts = {
        "platform-remediation-qualification-123-1": {"id": 41, "created_at": old},
        "platform-remediation-qualification-123-2": {"id": 42, "created_at": old},
        "platform-remediation-delivery-41-source": {"created_at": old},
        "platform-remediation-delivery-42-source": {"created_at": old},
        "platform-remediation-delivery-42-bicep": {"created_at": new},
    }
    names, shards = report.platform_artifacts("123", "3", datetime.fromisoformat(new), artifacts)
    assert set(shards.values()) == {"source", "bicep"}
    assert set(names) == {"platform-remediation-qualification-123-2", *shards}
    reporter_only = datetime.fromisoformat("2026-12-01T12:00:00Z")
    assert report.platform_artifacts("123", "4", reporter_only, artifacts) == (names, shards)


def test_reporter_only_rerun_uses_the_newest_qualification_without_deliveries():
    old = "2026-12-01T10:00:00Z"
    newest = "platform-remediation-qualification-123-2"
    artifacts = {
        "platform-remediation-qualification-123-1": {"id": 41, "created_at": old},
        "platform-remediation-delivery-41-source": {"created_at": old},
        newest: {"id": 42, "created_at": "2026-12-01T11:00:00Z"},
    }
    started = datetime.fromisoformat("2026-12-01T12:00:00Z")
    assert report.platform_artifacts("123", "3", started, artifacts) == ([newest], {})


def finding(status="unsupported-component", component="python", **extra):
    return {
        "profile": "antivirus",
        "id": "CVE-test",
        "component": component,
        "installed": "3.14.10",
        "fix": {"versions": ["3.14.11"]},
        "status": status,
        **extra,
    }


def source_run(**extra):
    return {
        "name": "Platform image remediation",
        "head_branch": "main",
        "head_repository": {"full_name": "example/repo"},
        "event": "schedule",
        "path": ".github/workflows/platform-image-remediation.yml",
        "head_sha": "a" * 40,
        "run_started_at": "2026-11-21T15:00:00Z",
        **extra,
    }


def test_delivered_apk_floor_covers_only_its_qualified_finding():
    rows = [finding("rebuild-required", name) for name in ("libssl", "libcrypto")]
    values = {
        "plan.json": {"findings": rows},
        "qualified.json": {"status": "ready", "apkFloors": [rows[0]]},
        "publication.json": {"status": "created", "url": "https://example.org/pull/1"},
    }
    assert [row["component"] for row in report.pending(values, "platform")] == ["libcrypto"]


def archive(**entries):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as output:
        for name, value in entries.items():
            output.writestr(name, json.dumps(value))
    return stream.getvalue()


@pytest.mark.parametrize(
    "status",
    [
        "unsupported-component",
        "unsupported-vendor",
        "no-compatible-fix",
        "unmapped-binary",
        "incompatible-source-policy",
    ],
)
def test_findings_are_reported_even_without_planned_edits(status):
    rows = report.pending({"plan.json": {"findings": [finding(status)], "updates": []}}, "platform")
    assert len(rows) == 1
    assert status in rows[0]["reason"]
    assert rows[0]["fix"]["versions"] == ["3.14.11"]


def test_missing_fix_is_not_reported_as_proof_no_upstream_fix_exists():
    row = report.pending(
        {"plan.json": {"findings": [finding("no-compatible-fix", fix={})]}}, "platform"
    )[0]
    assert "does not prove no upstream fix exists" in row["reason"]


def test_azure_pricing_reports_the_checked_executable_and_bundled_version():
    row = finding(
        "no-compatible-owner-fix",
        "YamlDotNet",
        profile="azure-pricing",
        owner="azmcp",
        installed="18.1.0",
        fix={"versions": ["18.1.2"]},
        checkedOwner="4.0.0-beta.14",
        checkedDependency="18.1.0",
    )
    pending = report.pending({"plan.json": {"findings": [row]}}, "platform")
    assert "Azure MCP 4.0.0-beta.14 (bundled version 18.1.0)" in pending[0]["reason"]
    assert pending[0]["fix"]["versions"] == ["18.1.2"]


def test_vendor_fixed_version_is_visible_when_scanner_has_none():
    row = finding("rebuild-required", fix={"versions": []}, vendorFix={"fixedVersion": "2.13.9-r3"})
    pending = report.pending({"plan.json": {"findings": [row]}}, "platform")
    assert pending[0]["fix"] == {"versions": ["2.13.9-r3"], "state": "fixed"}


@pytest.mark.parametrize("status", sorted(report.REBUILD))
def test_rebuild_is_a_release_action_even_after_a_partial_pr(status):
    values = {
        "plan.json": {"findings": [finding(status)]},
        "qualified.json": {"status": "release-needed"},
        "publication.json": {"status": "created", "url": "https://github.com/example/repo/pull/1"},
    }
    reason = report.pending(values, "platform")[0]["reason"]
    assert "Publish a replacement image" in reason
    assert "other findings may remain" in reason


def test_delivered_pr_does_not_hide_unrelated_or_partially_supported_findings():
    values = {
        "plan.json": {
            "findings": [
                finding("update", component="fixed"),
                finding(),
                finding(
                    component="partial",
                    decisions=[{"status": "update"}, {"status": "unmapped-binary"}],
                ),
            ]
        },
        "qualified.json": {"status": "ready"},
        "publication.json": {"status": "updated", "url": "https://github.com/example/repo/pull/1"},
    }
    rows = report.pending(values, "go")
    assert {row["component"] for row in rows} == {"python", "partial"}
    assert "unmapped-binary" in rows[1]["reason"]


@pytest.mark.parametrize("qualification", ["not-qualified", "unresolved", "ready", "deferred"])
def test_planned_update_without_delivery_notifies(qualification):
    values = {
        "plan.json": {"findings": [finding("update")]},
        "qualified.json": {"status": qualification},
    }
    assert qualification in report.pending(values, "platform")[0]["reason"]


@pytest.mark.parametrize(
    "kind,qualification", [("platform", "release-needed"), ("go", "source-already-fixed")]
)
@pytest.mark.parametrize("status", ["update", *sorted(report.REBUILD)])
def test_qualified_rebuild_reports_publication_and_preserves_unsupported(
    kind, qualification, status
):
    values = {
        "plan.json": {"findings": [finding(status), finding("unsupported-component")]},
        "qualified.json": {"status": qualification},
    }
    rows = report.pending(values, kind)
    assert "Publish a replacement image" in rows[0]["reason"]
    assert "other findings may remain" in rows[0]["reason"]
    assert "no qualified PR" not in rows[0]["reason"]
    assert "Automation cannot deliver" in rows[1]["reason"]


def test_chrome_advisory_changes_notify_again_with_unchanged_versions(monkeypatch):
    tracker = None
    comments = []
    writes = []

    def gh(endpoint, *args, body=None):
        nonlocal tracker
        if body:
            writes.append(body["body"])
            record = {"body": body["body"], "user": {"login": "github-actions[bot]"}}
            if tracker is None:
                tracker = {**record, "number": 7}
            elif endpoint.endswith("/comments"):
                comments.append(record)
            else:
                tracker.update(body)
            return "{}"
        return json.dumps([comments if "/comments?" in endpoint else [tracker] if tracker else []])

    monkeypatch.setattr(report, "gh", gh)
    values = {
        "delivery-requirement.json": {"kind": "security", "reason": "High finding CVE-first"},
        "receipt.json": {"before": "157", "package": {"version": "158"}},
    }
    report.notify("chrome", source_run(), values, "example/repo", "123", "1")
    report.notify("chrome", source_run(), values, "example/repo", "124", "1")
    assert len(comments) == 0
    values["delivery-requirement.json"]["reason"] = "High finding CVE-second"
    report.notify("chrome", source_run(), values, "example/repo", "125", "1")
    assert len(comments) == 1
    assert "CVE-first" in writes[0]
    assert "CVE-second" in comments[0]["body"]
    report.notify("chrome", source_run(), values, "example/repo", "126", "1")
    assert len(comments) == 1
    values["delivery-requirement.json"]["reason"] = "Updated vendor advisory for CVE-second"
    report.notify("chrome", source_run(), values, "example/repo", "127", "1")
    report.notify("chrome", source_run(), values, "example/repo", "128", "1")
    assert len(comments) == 1


def test_chrome_authorized_security_update_without_pr_notifies():
    values = {
        "delivery-requirement.json": {"kind": "security"},
        "receipt.json": {"before": "157", "package": {"version": "158"}},
    }
    assert report.pending(values, "chrome")[0]["fix"]["versions"] == ["158"]
    values["publication.json"] = {
        "status": "unchanged",
        "url": "https://github.com/example/repo/pull/1",
    }
    assert report.pending(values, "chrome") == []


@pytest.mark.parametrize(
    "values",
    [
        {},
        {"plan.json": {"findings": []}},
        {"delivery-requirement.json": {"status": "no-security-fix"}},
    ],
)
def test_no_findings_or_no_chrome_security_requirement_does_not_invent_an_issue(values):
    assert report.pending(values, "chrome") == []


def scan():
    match = {
        "vulnerability": {"id": "CVE-test", "severity": "High", "fix": {"versions": ["2"]}},
        "artifact": {"id": "pkg", "name": "openssl", "version": "1"},
    }
    return {
        "build.json": {"profile": "hyperlight-aks-probe", "run_id": "123", "run_attempt": "2"},
        "assessment.json": {
            "outcome": "vulnerable",
            "findings": [{"id": "CVE-test", "severity": "High"}],
        },
        "grype.json": {"matches": [match]},
    }


def test_scan_only_profile_notifies_and_preserves_non_applicability():
    values = scan()
    values["grype.json"]["matches"].append(
        {"vulnerability": {"id": "CVE-excluded", "severity": "High"}, "artifact": {"id": "other"}}
    )
    values["assessment.json"]["notAffected"] = [{"id": "CVE-excluded", "artifactId": "other"}]
    rows = report.scan_rows(values, "123", "2")
    assert len(rows) == 1 and rows[0]["profile"] == "hyperlight-aks-probe"


def test_stale_or_inconsistent_scan_refuses_reporting():
    with pytest.raises(ValueError, match="another attempt"):
        report.scan_rows(scan(), "123", "3")
    values = scan()
    values["assessment.json"]["findings"] = []
    with pytest.raises(ValueError, match="differ"):
        report.scan_rows(values, "123", "2")


def scan_job(profile, hour, conclusion):
    return {
        "name": f"Image security ({profile})",
        "started_at": f"2026-11-21T{hour}:01:00Z",
        "completed_at": f"2026-11-21T{hour}:05:00Z",
        "steps": [{"name": "Enforce image vulnerability applicability", "conclusion": conclusion}],
    }


@pytest.mark.parametrize("hour", ["14", "15"])
def test_failed_scan_cannot_report_success_without_retained_findings(monkeypatch, hour):
    run = source_run(path=".github/workflows/image-security.yml")

    def api(endpoint, *args):
        if "/artifacts?" in endpoint:
            return json.dumps([{"artifacts": []}])
        if "/jobs?" in endpoint:
            return json.dumps([{"jobs": [scan_job("antivirus", hour, "failure")]}])
        if endpoint.endswith("/attempts/1"):
            return json.dumps({**run, "run_started_at": "2026-11-21T14:00:00Z"})
        return json.dumps(run)

    monkeypatch.setattr(report, "gh", api)
    with pytest.raises(ValueError, match="no retained findings"):
        report.collect("scan", "example/repo", "123", "2")


@pytest.mark.parametrize("attempt", ["2", "3"])
def test_partial_scan_rerun_reports_each_producing_attempt(monkeypatch, tmp_path, attempt):
    probe = scan()
    probe["build.json"]["run_attempt"] = "1"
    probe["assessment.json"]["assessedAt"] = "2026-11-21T14:03:00Z"
    pricing = {
        "build.json": {"profile": "azure-pricing", "run_id": "123", "run_attempt": "2"},
        "assessment.json": {
            "outcome": "clean",
            "findings": [],
            "assessedAt": "2026-11-21T15:03:00Z",
        },
        "grype.json": {"matches": []},
    }
    jobs = [
        scan_job("hyperlight-aks-probe", "14", "failure"),
        scan_job("azure-pricing", "15", "success"),
    ]
    artifacts = [
        {
            "name": f"image-security-{profile}",
            "id": artifact_id,
            "created_at": f"2026-11-21T{hour}:04:00Z",
            "expired": False,
            "size_in_bytes": 1000,
        }
        for profile, artifact_id, hour in [
            ("azure-pricing", 1, "14"),
            ("hyperlight-aks-probe", 2, "14"),
            ("azure-pricing", 3, "15"),
        ]
    ]
    notices = []

    def api(endpoint, *args, body=None):
        if "/jobs?" in endpoint:
            return json.dumps([{"jobs": jobs}])
        if "/artifacts?" in endpoint:
            return json.dumps([{"artifacts": artifacts}])
        if "/issues?" in endpoint:
            return "[[]]"
        if body is not None:
            notices.append(body["body"])
            return "{}"
        hour = 13 + int(endpoint.rsplit("/", 1)[1])
        return json.dumps(
            source_run(
                path=".github/workflows/image-security.yml",
                run_started_at=f"2026-11-21T{hour}:00:00Z",
            )
        )

    def download(args, *, stdout, check):
        artifact_id = int(args[-1].split("/")[-2])
        stdout.write(archive(**{2: probe, 3: pricing}[artifact_id]))

    monkeypatch.setattr(report, "gh", api)
    monkeypatch.setattr(report.subprocess, "run", download)
    monkeypatch.setattr(report, "retained_order", lambda repo, kind: {})
    run, values = report.collect("scan", "example/repo", "123", attempt)
    order = report.retain_scan_order(
        "example/repo", values, "123", attempt, tmp_path / "order.json"
    )
    assert order == {
        "azure-pricing": ("2026-11-21T15:03:00+00:00", 123, 2),
        "hyperlight-aks-probe": ("2026-11-21T14:03:00+00:00", 123, 1),
    }
    report.notify("scan", run, values, "example/repo", "123", attempt, scan_order=order)
    assert len(notices) == 1
    assert "CVE-test" in notices[0] and "/runs/123/attempts/1)" in notices[0]

    values["hyperlight-aks-probe"]["build.json"]["run_attempt"] = attempt
    with pytest.raises(ValueError, match="another attempt"):
        report.retain_scan_order("example/repo", values, "123", attempt, tmp_path / "order.json")


@pytest.mark.parametrize("delivery", ["pending", "complete"])
def test_delayed_plan_skips_superseded_images_and_keeps_new_candidate_findings(delivery):
    current = {"version": "0.3.9", "registryDigest": "published", "delivery": delivery}
    old = {
        "profile": "antivirus",
        "version": "0.3.8",
        "registryDigest": "old",
        "imageId": "old-id",
        "assessedAt": "2026-01-01T00:00:00Z",
    }
    new = old | {"version": "0.3.10", "registryDigest": "candidate", "imageId": "new-id"}
    rows = [finding() | {"imageId": i, "id": i} for i in ("old-id", "new-id")]
    plan = {"evidence": [old], "findings": rows}
    assert report.published_plan({"plan.json": plan}, "go", "antivirus", current, []) == (
        None,
        [],
        None,
    )
    plan["evidence"].append(new)
    pending, images, assessed = report.published_plan(
        {"plan.json": plan}, "go", "antivirus", current, []
    )
    assert assessed == new["assessedAt"]
    assert pending is not None
    assert [row["id"] for row in pending] == ["new-id"]
    assert images == [{"version": "0.3.10", "registryDigest": "candidate", "findings": ["new-id"]}]


@pytest.mark.parametrize("kind", ["go", "platform"])
@pytest.mark.parametrize("closed", [True, False])
def test_catalogue_suppresses_predecessor_without_an_updated_issue(monkeypatch, kind, closed):
    profile = "antivirus"
    old = {"profile": profile, "version": "0.3.8", "registryDigest": "old"}
    current = old | {"version": "0.3.9", "registryDigest": "published", "delivery": "complete"}
    catalogue = {"current": {profile: "antivirus/0.3.9"}, "releases": {"antivirus/0.3.9": current}}
    monkeypatch.setattr(report.History, "head", lambda _: SimpleNamespace(catalogue=catalogue))
    previous = {"currentVersion": old["version"], "currentDigest": old["registryDigest"]}
    historical = {
        "number": 7,
        "state": "closed",
        "user": {"login": "github-actions[bot]"},
        "body": report.image_issue.marker(profile)
        + "\n<!-- image-release-state\n"
        + json.dumps(previous)
        + "\n-->",
    }

    def gh(endpoint, *args, **kwargs):
        assert "?state=all" in endpoint and not kwargs, "a superseded plan wrote to GitHub"
        return json.dumps([[historical] if closed else []])

    monkeypatch.setattr(report, "gh", gh)
    values = {"plan.json": {"schemaVersion": 1, "evidence": [old], "findings": [finding()]}}
    report.notify(kind, source_run(), values, "example/repo", "123", "1")


def test_archive_reader_ignores_nested_evidence_and_traversal():
    raw = archive(
        **{
            "remediation/plan.json": {"findings": []},
            "remediation/attempts/1/plan.json": {"stale": True},
            "../publication.json": {"status": "created"},
            "results/candidate/qualification.json": {"status": "ready"},
        }
    )
    assert report.documents(io.BytesIO(raw)) == {"plan.json": {"findings": []}}


def test_archive_reader_refuses_ambiguous_roots():
    with pytest.raises(ValueError, match="Duplicate"):
        report.documents(io.BytesIO(archive(**{"plan.json": {}, "remediation/plan.json": {}})))


def test_collection_filters_old_attempts_and_prefers_delivery_snapshot(monkeypatch):
    names = [
        "platform-remediation-plan",
        "platform-remediation-qualification-123-2",
        "platform-remediation-delivery-123-2",
    ]
    artifacts = [
        {
            "id": i,
            "name": name,
            "created_at": "2026-11-21T15:10:00Z",
            "expired": False,
            "size_in_bytes": 100,
        }
        for i, name in enumerate(names, 1)
    ]
    artifacts.append({**artifacts[0], "id": 9, "created_at": "2026-11-21T14:00:00Z"})
    monkeypatch.setattr(
        report,
        "gh",
        lambda endpoint, *args: (
            json.dumps([{"artifacts": artifacts}])
            if "/artifacts?" in endpoint
            else json.dumps(source_run())
        ),
    )
    downloads = []

    def download(args, *, stdout, check):
        downloads.append(args[-1])
        stdout.write(archive(**{"publication.json": {"stage": args[-1]}}))

    monkeypatch.setattr(report.subprocess, "run", download)
    _, values = report.collect("platform", "example/repo", "123", "2")
    assert len(downloads) == 3
    assert values["publication.json"]["stage"].endswith("/3/zip")
    assert not any("/9/" in path for path in downloads)


@pytest.mark.parametrize("compact", [False, True])
@pytest.mark.parametrize("delivered", [False, True])
def test_chrome_collects_the_final_notification_from_current_or_legacy_artifacts(
    monkeypatch, compact, delivered
):
    receipt = {"before": "157", "package": {"version": "158"}}
    requirement = {"kind": "security", "reason": "High finding"}
    data = {"receipt.json": receipt, "delivery-requirement.json": requirement}
    full = archive(**data, **{"upstream/chrome.deb": "x" * 2000})
    snapshots = [("chrome-update-123-2", full)]
    if delivered:
        publication = {"publication.json": {"status": "created", "url": "https://example.com/pr/1"}}
        data.update(publication)
        if not compact:
            snapshots.append(("chrome-update-delivery-123-2", archive(**publication)))
    if compact:
        snapshots.append(("chrome-update-attention-123-2", archive(**data)))
    artifacts = [
        {
            "id": i,
            "name": name,
            "size_in_bytes": len(raw),
            "expired": False,
            "created_at": "2026-11-21T15:10:00Z",
        }
        for i, (name, raw) in enumerate(snapshots, 1)
    ]
    run = source_run(path=".github/workflows/chrome-image-update.yml")
    monkeypatch.setattr(report, "MAX_ARTIFACT", 1000)
    monkeypatch.setattr(
        report,
        "gh",
        lambda endpoint, *args: json.dumps(
            [{"artifacts": artifacts}] if "/artifacts?" in endpoint else run
        ),
    )
    downloads = []

    def download(args, *, stdout, check):
        artifact_id = int(args[-1].split("/")[-2])
        downloads.append(artifact_id)
        stdout.write(snapshots[artifact_id - 1][1])

    monkeypatch.setattr(report.subprocess, "run", download)
    _, values = report.collect("chrome", "example/repo", "123", "2")
    assert downloads == ([2] if compact else list(range(1, len(snapshots) + 1)))
    assert values == data
    assert len(report.pending(values, "chrome")) == (0 if delivered else 1)

    if compact:
        artifacts[-1]["size_in_bytes"] = 1001
        with pytest.raises(ValueError, match="exceeds size limit"):
            report.collect("chrome", "example/repo", "123", "2")
        assert downloads == [2]


def test_chrome_notification_snapshot_includes_evidence_even_when_delivery_is_skipped():
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/chrome-image-update.yml").read_text("utf-8")
    )
    steps = workflow["jobs"]["delivery"]["steps"]
    snapshot = next(
        step
        for step in steps
        if step.get("with", {}).get("name")
        == "chrome-update-attention-${{ github.run_id }}-${{ github.run_attempt }}"
    )
    assert steps.index(snapshot) > next(
        i for i, step in enumerate(steps) if step.get("id") == "deliver"
    )
    assert snapshot["if"] == "always()"
    assert snapshot["with"]["if-no-files-found"] == "error"
    assert set(snapshot["with"]["path"].splitlines()) == {
        "${{ runner.temp }}/chrome-update/" + name
        for name in (
            "receipt.json",
            "publication.json",
            "deferral.json",
            "delivery-requirement.json",
        )
    }


@pytest.mark.parametrize(
    "change",
    [
        {"event": "pull_request"},
        {"head_branch": "topic"},
        {"head_repository": {"full_name": "attacker/repo"}},
        {"path": ".github/workflows/other.yml"},
    ],
)
def test_collection_refuses_untrusted_workflow_before_reading_artifacts(monkeypatch, change):
    monkeypatch.setattr(report, "gh", lambda *args: json.dumps(source_run(**change)))
    with pytest.raises(ValueError, match="trusted main"):
        report.collect("platform", "example/repo", "123", "2")


@pytest.mark.parametrize("existing", [False, True])
def test_notifications_create_or_update_only_the_owned_profile_tracker(monkeypatch, existing):
    marker = "<!-- image-remediation-attention:antivirus -->"
    tracker = {"number": 7, "body": marker, "user": {"login": "github-actions[bot]"}}
    issues = [
        [
            {**tracker, "number": 1, "pull_request": {}},
            {**tracker, "number": 2, "user": {"login": "human"}},
        ],
        [tracker] if existing else [],
    ]
    calls = []

    def gh(endpoint, *args, body=None):
        calls.append((endpoint, body))
        return json.dumps(issues) if "?state=all" in endpoint else "{}"

    monkeypatch.setattr(report, "gh", gh)
    values = {"plan.json": {"findings": [finding()]}, "deferral.json": {"reason": "main advanced"}}
    values["publication.json"] = {
        "replacementRequests": {
            "antivirus": {"status": "created", "url": "https://github.com/example/repo/pull/42"},
            "hyperlight-aks-probe": {"status": "already-requested", "version": "0.2.12"},
        }
    }
    report.notify("platform", source_run(), values, "example/repo", "123", "2")
    endpoint, body = calls[-1]
    assert endpoint == ("repos/example/repo/issues/7" if existing else "repos/example/repo/issues")
    assert "3.14.11" in body["body"] and "unsupported-component" in body["body"]
    assert "/runs/123/attempts/2" in body["body"] and "main advanced" in body["body"]
    assert "does not publish images" in body["body"]
    assert "[Replacement release PR](https://github.com/example/repo/pull/42)" in body["body"]
    assert "hyperlight-aks-probe" not in body["body"]


@pytest.mark.parametrize("source_pr", [False, True])
def test_replacement_request_is_reported_only_for_its_image(monkeypatch, source_pr):
    bodies = {}
    listings = []

    def gh(*args, body=None):
        if "?state=all" in args[0]:
            listings.append(args[0])
        if body:
            bodies[body["title"]] = body["body"]
        return "[]"

    monkeypatch.setattr(report, "gh", gh)
    probe = "hyperlight-aks-probe"
    source_url = "https://github.com/example/repo/pull/42"
    values = {
        "plan.json": {"findings": [finding(), finding("rebuild-required", profile=probe)]},
        "publication.json": {
            **(
                {"status": "created", "url": source_url}
                if source_pr
                else {"status": "release-needed"}
            ),
            "replacementRequests": {probe: {"status": "already-requested", "version": "0.2.12"}},
        },
    }

    report.notify("platform", source_run(), values, "example/repo", "123", "1")

    assert len(listings) == 2
    assert "&since=" not in listings[0] and "&since=" in listings[1]
    antivirus = bodies["Image security needs attention: antivirus"]
    assert "unsupported-component" in antivirus and "/runs/123/attempts/1" in antivirus
    assert probe not in antivirus and "already-requested" not in antivirus
    assert ("publication.json" in antivirus) == source_pr
    assert (source_url in antivirus) == source_pr
    probe_body = bodies[f"Image security needs attention: {probe}"]
    assert "already-requested" in probe_body and "0.2.12" in probe_body


def test_identical_findings_across_runs_do_not_comment_again(monkeypatch):
    issue = {
        "number": 7,
        "body": "<!-- image-remediation-attention:antivirus -->",
        "user": {"login": "github-actions[bot]"},
    }
    comments = []

    def api(endpoint, *args, body=None):
        if body is None:
            return json.dumps([comments if "/comments?" in endpoint else [issue]])
        if endpoint.endswith("/comments"):
            comments.append(body | {"user": {"login": "github-actions[bot]"}})
        else:
            issue.update(body)
        return "{}"

    monkeypatch.setattr(report, "gh", api)
    values = {"plan.json": {"findings": [finding()]}}
    report.notify("platform", source_run(), values, "example/repo", "123", "1")
    report.notify("platform", source_run(), values, "example/repo", "124", "1")
    assert not comments
    assert "/runs/124/" in issue["body"]
    values["plan.json"]["findings"][0]["fix"]["versions"] = ["3.14.12"]
    report.notify("platform", source_run(), values, "example/repo", "125", "1")
    report.notify("platform", source_run(), values, "example/repo", "126", "1")
    assert len(comments) == 1
    assert "3.14.12" in comments[0]["body"]


@pytest.mark.parametrize("kind,filename", report.WORKFLOWS.items())
def test_attention_runs_after_all_evidence_jobs_even_when_they_succeed(kind, filename):
    workflow = yaml.safe_load((ROOT / ".github/workflows" / filename).read_text(encoding="utf-8"))
    job = workflow["jobs"]["report-attention"]
    assert (
        ("always()" if kind == "scan" else "!cancelled()") in job["if"]
        and "pull_request" in job["if"]
        and "refs/heads/main" in job["if"]
    )
    assert "failure" not in job["if"]
    assert job["permissions"] == {"contents": "read", "actions": "read", "issues": "write"}
    assert job["concurrency"] == {
        "group": "image-remediation-attention",
        "queue": "max",
        "cancel-in-progress": False,
    }
    reporter = next(step for step in job["steps"] if step.get("run", "").endswith(f"--kind {kind}"))
    assert "report_remediation_attention.py" in reporter["run"]
    checkpoint = job["steps"][-1]
    assert checkpoint["if"] == "always()"
    assert checkpoint["with"]["name"] == report.order_artifact(kind)
    assert (
        checkpoint["with"]["path"]
        == "${{ runner.temp }}/" + report.order_artifact(kind) + "/scan-order.json"
    )
    assert checkpoint["with"]["overwrite"] is True
    assert checkpoint["with"]["retention-days"] == 30
    assert (
        "publish" if kind in {"platform", "go"} else "check" if kind == "scan" else "update"
    ) in job["needs"]


def test_evidence_cannot_inject_mentions_or_table_markup():
    assert report.cell("@maintainer\n| <script>`") == "&#64;maintainer &#124; &lt;script&gt;&#96;"
    assert len(report.cell("<" * 400)) <= 240


def test_large_plans_fit_in_an_issue_and_point_to_complete_artifacts(monkeypatch):
    writes = []

    def gh(*args, body=None):
        if body:
            writes.append(body)
        return "[]"

    monkeypatch.setattr(report, "gh", gh)
    values = {
        "plan.json": {"findings": [finding(component=str(i) + "<" * 400) for i in range(100)]}
    }
    report.notify("platform", source_run(), values, "example/repo", "123", "1")
    assert len(writes) == 1
    assert len(writes[0]["body"]) < 65000
    assert "Showing 40 of 100" in writes[0]["body"]


def test_go_report_reads_only_small_snapshots_and_delivery():
    workflow = yaml.safe_load((ROOT / ".github/workflows/image-remediation.yml").read_text())
    uploads = {
        step["with"]["name"]
        .replace("${{ github.run_id }}", "123")
        .replace("${{ github.run_attempt }}", "2"): step["with"]["path"]
        for job in workflow["jobs"].values()
        for step in job["steps"]
        if step.get("uses", "").startswith("actions/upload-artifact@")
    }
    selected = report.artifact_names("go", "123", "2", uploads)
    assert selected == [
        "remediation-plan",
        "remediation-preparation-summary-123-2",
        "remediation-qualification-summary-123-2",
        "remediation-delivery-123-2",
    ]
    assert {"remediation-inputs", "remediation-qualification-123-2"} <= uploads.keys()
    for name in selected[1:]:
        assert all(Path(path).name in report.DOCUMENTS for path in uploads[name].splitlines())
    for name in selected[1:3]:
        assert all(
            "/" + doc in uploads[name] for doc in ("plan.json", "receipt.json", "deferral.json")
        )
    assert "/qualified.json" in uploads[selected[2]]


def test_go_notification_skips_oversized_build_archives(monkeypatch):
    run = source_run(path=".github/workflows/image-remediation.yml")
    names = [
        "remediation-inputs",
        "remediation-qualification-123-2",
        "remediation-qualification-summary-123-2",
    ]
    artifacts = [
        {
            "id": index,
            "name": name,
            "created_at": run["run_started_at"],
            "expired": False,
            "size_in_bytes": 1000 if index == 3 else report.MAX_ARTIFACT + 1,
        }
        for index, name in enumerate(names, 1)
    ]
    monkeypatch.setattr(
        report,
        "gh",
        lambda endpoint, *args: json.dumps(
            [{"artifacts": artifacts}] if "/artifacts?" in endpoint else run
        ),
    )

    def download(args, *, stdout, check):
        assert args[-1].endswith("/3/zip")
        stdout.write(archive(**{"qualified.json": {"status": "ready"}}))

    monkeypatch.setattr(report.subprocess, "run", download)
    _, values = report.collect("go", "example/repo", "123", "2")
    assert values == {"qualified.json": {"status": "ready"}}
