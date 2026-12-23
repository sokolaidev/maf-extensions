"""Notify maintainers when retained image findings have no delivered source remedy."""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import subprocess
import tempfile
import zipfile
from collections import Counter
from collections.abc import Collection
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any

import image_security_issue as image_issue
from chrome_repository import MAX_PACKAGE
from container_release import version
from container_release_history import History
from report_workflow_failure import gh, notification_marker

WORKFLOWS = {
    "platform": "platform-image-remediation.yml",
    "go": "image-remediation.yml",
    "chrome": "chrome-image-update.yml",
    "scan": "image-security.yml",
}
DOCUMENTS = {
    "plan.json",
    "receipt.json",
    "qualified.json",
    "publication.json",
    "deferral.json",
    "competing-pulls.json",
    "delivery-requirement.json",
    "discovery.json",
    "build.json",
    "assessment.json",
    "grype.json",
    "scan-order.json",
}
REBUILD = {"rebuild-required", "source-pin-sufficient", "override-already-sufficient"}
MAX_ARTIFACT = 150 * 1024**2
Observation = tuple[str, int, int]


def order_artifact(kind: str) -> str:
    """Keep each workflow's cumulative observations separate."""
    return f"image-security-{kind}-order"


def artifact_names(kind: str, run_id: str, attempt: str, available: Collection[str]) -> list[str]:
    """Order acquisition, qualification and delivery snapshots by authority."""
    if kind == "scan":
        return sorted(
            name for name in available if re.fullmatch(r"image-security-[a-z0-9-]+", name)
        )
    if kind == "chrome":
        snapshot = f"chrome-update-attention-{run_id}-{attempt}"
        if snapshot in available:
            return [snapshot]
        preparation = f"chrome-update-preparation-{run_id}-{attempt}"
        if preparation in available:
            return [preparation, f"chrome-update-delivery-{run_id}-{attempt}"]
        return [f"chrome-update-{run_id}-{attempt}", f"chrome-update-delivery-{run_id}-{attempt}"]
    if kind == "go":
        return [
            "remediation-plan",
            f"remediation-preparation-summary-{run_id}-{attempt}",
            f"remediation-qualification-summary-{run_id}-{attempt}",
            f"remediation-delivery-{run_id}-{attempt}",
        ]
    prefix = "platform-remediation"
    return [
        f"{prefix}-plan",
        f"{prefix}-qualification-{run_id}-{attempt}",
        f"{prefix}-delivery-{run_id}-{attempt}",
    ]


def documents(raw: IO[bytes]) -> dict[str, Any]:
    """Read only notification documents; never extract or execute archive content."""
    result = {}
    with zipfile.ZipFile(raw) as archive:
        for entry in archive.infolist():
            name = entry.filename.removeprefix("remediation/")
            if name not in DOCUMENTS:
                continue
            if name in result or entry.file_size > 32 * 1024 * 1024:
                raise ValueError("Duplicate or oversized notification document")
            result[name] = json.loads(archive.read(entry))
    return result


def scan_jobs(endpoint: str, attempt: str, started: datetime) -> dict[str, tuple[dict, str]]:
    """Identify the producing attempt of each effective matrix job on a partial rerun."""
    pages = json.loads(gh(f"{endpoint}/{attempt}/jobs?per_page=100", "--paginate", "--slurp"))
    pending = {}
    for page in pages:
        for job in page["jobs"]:
            match = re.fullmatch(r"Image security \(([a-z0-9-]+)\)", job["name"])
            if not match or job.get("conclusion") == "skipped":
                continue
            if not job["started_at"] or not job["completed_at"]:
                raise ValueError("Image scan job has no execution window")
            if match[1] in pending:
                raise ValueError("Ambiguous image scan job")
            pending[match[1]] = job

    jobs = {}
    # GitHub relabels carried-over jobs with the requested attempt but keeps their timestamps.
    for number in range(int(attempt), 0, -1):
        if not pending:
            break
        if str(number) != attempt:
            started = datetime.fromisoformat(
                json.loads(gh(f"{endpoint}/{number}"))["run_started_at"]
            )
        for profile, job in list(pending.items()):
            if datetime.fromisoformat(job["started_at"]) >= started:
                jobs[profile] = (pending.pop(profile), str(number))
    if pending:
        raise ValueError("Image scan job predates its workflow run")
    return jobs


def collect(kind: str, repo: str, run_id: str, attempt: str) -> tuple[dict, dict]:
    """Collect trusted workflow evidence for the jobs represented in this attempt."""
    endpoint = f"repos/{repo}/actions/runs/{run_id}/attempts"
    run = json.loads(gh(f"{endpoint}/{attempt}"))
    if (
        run["head_branch"] != "main"
        or run["head_repository"]["full_name"] != repo
        or run["event"] not in {"schedule", "workflow_dispatch", "workflow_run"}
        or run["path"] != f".github/workflows/{WORKFLOWS[kind]}"
    ):
        raise ValueError("Notification source must be the expected trusted main workflow")
    started = datetime.fromisoformat(run["run_started_at"])
    jobs = scan_jobs(endpoint, attempt, started) if kind == "scan" else {}
    pages = json.loads(
        gh(f"repos/{repo}/actions/runs/{run_id}/artifacts?per_page=100", "--paginate", "--slurp")
    )
    available = {}
    for page in pages:
        for item in page["artifacts"]:
            if item["expired"]:
                continue
            name = item["name"]
            created = datetime.fromisoformat(item["created_at"])
            if kind == "scan":
                profile = name.removeprefix("image-security-")
                if not name.startswith("image-security-") or profile not in jobs:
                    continue
                job, _ = jobs[profile]
                job_start = datetime.fromisoformat(job["started_at"])
                job_end = datetime.fromisoformat(job["completed_at"])
                if not job_start <= created <= job_end:
                    continue
            elif created < started and not (
                kind == "platform"
                and name.startswith(
                    ("platform-remediation-qualification-", "platform-remediation-delivery-")
                )
            ):
                continue
            if name in available:
                raise ValueError("Ambiguous artifact for this attempt")
            available[name] = item
    names = artifact_names(kind, run_id, attempt, available)
    shards: dict[str, str] = {}
    if kind == "platform":
        names, shards = platform_artifacts(run_id, attempt, started, available)
    result: dict[str, Any] = {}
    for name in names:
        if name not in available:
            continue
        artifact = available[name]
        limit = MAX_ARTIFACT
        if name in {
            f"chrome-update-{run_id}-{attempt}",
            f"chrome-update-delivery-{run_id}-{attempt}",
        }:
            # Full Chrome qualification archives include the authenticated Debian package.
            limit += MAX_PACKAGE
        if artifact["size_in_bytes"] > limit:
            raise ValueError("Notification artifact exceeds size limit")
        with tempfile.TemporaryFile() as raw:
            subprocess.run(
                ["gh", "api", f"repos/{repo}/actions/artifacts/{int(artifact['id'])}/zip"],
                stdout=raw,
                check=True,
            )
            if raw.seek(0, os.SEEK_END) > limit:
                raise ValueError("Notification artifact exceeds size limit")
            values = documents(raw)
        if kind == "scan":
            profile = name.removeprefix("image-security-")
            values["source_attempt"] = jobs[profile][1]
            result[profile] = values
        elif profile := shards.get(name):
            delivery = values["publication.json"]
            if profile == "source":
                result.setdefault("publication.json", {}).update(delivery)
            else:
                requests = delivery["replacementRequests"]
                if set(requests) != {profile}:
                    raise ValueError("Delivery artifact identifies another image")
                result.setdefault("publication.json", {}).setdefault(
                    "replacementRequests", {}
                ).update(requests)
        else:
            result.update(values)
    for profile, (job, _) in jobs.items():
        if any(
            step["name"] == "Enforce image vulnerability applicability"
            and step["conclusion"] == "failure"
            for step in job["steps"]
        ):
            assessment = result.get(profile, {}).get("assessment.json", {})
            if assessment.get("outcome") != "vulnerable" or not assessment.get("findings"):
                raise ValueError("Failed vulnerability gate has no retained findings")
            if result[profile].get("build.json", {}).get("profile") != profile:
                raise ValueError("Retained findings belong to another profile")
    return run, result


def platform_artifacts(
    run_id: str, attempt: str, started: datetime, available: dict
) -> tuple[list[str], dict[str, str]]:
    """Include carried-over siblings only when a delivery uses their exact qualification."""
    current = {
        name
        for name, item in available.items()
        if datetime.fromisoformat(item["created_at"]) >= started
    }
    names = [
        name for name in artifact_names("platform", run_id, attempt, current) if name in current
    ]
    for number in range(int(attempt), 0, -1):
        qualification = f"platform-remediation-qualification-{run_id}-{number}"
        if qualification not in available:
            continue
        prefix = f"platform-remediation-delivery-{available[qualification]['id']}-"
        shards = {
            name: name.removeprefix(prefix)
            for name in available
            if name.startswith(prefix)
            and re.fullmatch(r"[a-z][a-z0-9-]*", name.removeprefix(prefix))
        }
        if qualification in current or current.intersection(shards) or not current:
            if qualification not in names:
                names.append(qualification)
            return [*names, *sorted(shards)], shards
    return names, {}


def scan_rows(values: dict, run_id: str, attempt: str) -> list[dict]:
    """Preserve reviewed non-applicability when explaining a failing build scan."""
    assessment = values.get("assessment.json", {})
    if assessment.get("outcome") not in {"clean", "vulnerable"}:
        return []
    build = values["build.json"]
    source_attempt = values.get("source_attempt", attempt)
    if str(build["run_id"]) != run_id or str(build["run_attempt"]) != source_attempt:
        raise ValueError("Scan belongs to another attempt")
    excluded = {(row["id"], row["artifactId"]) for row in assessment.get("notAffected", [])}
    rows = []
    for match in values["grype.json"]["matches"]:
        vulnerability, component = match["vulnerability"], match["artifact"]
        if (
            vulnerability["severity"] not in {"High", "Critical"}
            or (vulnerability["id"], component["id"]) in excluded
        ):
            continue
        rows.append(
            {
                "profile": build["profile"],
                "id": vulnerability["id"],
                "component": component["name"],
                "installed": component["version"],
                "fix": vulnerability.get("fix") or {},
                "severity": vulnerability["severity"],
                "reason": "Build scan has no PR delivery stage. Check remediation coverage and deliver a fix or document the blocker.",
            }
        )
    if Counter((r["id"], r["severity"]) for r in rows) != Counter(
        (r["id"], r["severity"]) for r in assessment["findings"]
    ):
        raise ValueError("Findings differ from the retained applicability assessment")
    if (assessment["outcome"] == "clean") != (not rows):
        raise ValueError("Scan outcome differs from the retained findings")
    return rows


def scan_observation(values: dict, run_id: str, attempt: str) -> tuple[str, int, int]:
    """Order validated scan assessments consistently across workflow attempts."""
    return observed_at(
        values["assessment.json"]["assessedAt"], run_id, values.get("source_attempt", attempt)
    )


def observed_at(at: str, run_id: str, attempt: str) -> Observation:
    """Use evidence time first, breaking ties by workflow run and attempt."""
    collected = datetime.fromisoformat(at)
    if collected.tzinfo is None:
        raise ValueError("Scan ordering requires a timezone-aware observation")
    return (
        collected.astimezone(UTC).isoformat(),
        int(run_id),
        int(attempt),
    )


def retained_order(repo: str, kind: str) -> dict[str, Observation]:
    """Read the newest cumulative checkpoint from this reporter on trusted main."""
    name = order_artifact(kind)
    pages = json.loads(
        gh(
            f"repos/{repo}/actions/artifacts?name={name}&per_page=100",
            "--paginate",
            "--slurp",
        )
    )
    artifacts = sorted(
        (item for page in pages for item in page["artifacts"] if not item["expired"]),
        key=lambda item: (item["created_at"], item["id"]),
        reverse=True,
    )
    for artifact in artifacts:
        if artifact["name"] != name:
            continue
        producer = artifact.get("workflow_run", {}).get("id")
        if producer is None:
            continue
        source = json.loads(gh(f"repos/{repo}/actions/runs/{int(producer)}"))
        if (
            source["head_branch"] != "main"
            or source["head_repository"]["full_name"] != repo
            or source["event"] not in {"schedule", "workflow_dispatch", "workflow_run"}
            or source["path"] != f".github/workflows/{WORKFLOWS[kind]}"
        ):
            continue
        if artifact["size_in_bytes"] > 1024 * 1024:
            raise ValueError("Scan ordering checkpoint exceeds size limit")
        with tempfile.TemporaryFile() as raw:
            subprocess.run(
                ["gh", "api", f"repos/{repo}/actions/artifacts/{int(artifact['id'])}/zip"],
                stdout=raw,
                check=True,
            )
            if raw.seek(0, os.SEEK_END) > 1024 * 1024:
                raise ValueError("Scan ordering checkpoint exceeds size limit")
            checkpoint = documents(raw)["scan-order.json"]
        if (
            not isinstance(checkpoint, dict)
            or checkpoint.get("schemaVersion") != 1
            or checkpoint.get("repository") != repo
            or checkpoint.get("runId") != producer
            or type(checkpoint.get("runAttempt")) is not int
            or not 1 <= checkpoint["runAttempt"] <= source["run_attempt"]
            or not isinstance(checkpoint.get("observations"), dict)
        ):
            raise ValueError("Invalid scan ordering checkpoint identity")
        result = {}
        for profile, observation in checkpoint["observations"].items():
            if (
                not re.fullmatch(r"[a-z0-9-]+", profile)
                or not isinstance(observation, list)
                or len(observation) != 3
                or not isinstance(observation[0], str)
                or any(type(value) is not int or value < 1 for value in observation[1:])
            ):
                raise ValueError("Invalid scan ordering checkpoint observation")
            result[profile] = observed_at(
                observation[0],
                str(observation[1]),
                str(observation[2]),
            )
        return result
    return {}


def retain_scan_order(
    repo: str, values: dict, run_id: str, attempt: str, output: Path
) -> dict[str, tuple[str, int, int]]:
    """Checkpoint clean and vulnerable scans before notification; equal observations may retry."""
    observations = retained_order(repo, "scan")
    for profile, evidence in values.items():
        if evidence.get("assessment.json", {}).get("outcome") not in {"clean", "vulnerable"}:
            continue
        scan_rows(evidence, run_id, attempt)
        if not re.fullmatch(r"[a-z0-9-]+", profile) or evidence["build.json"]["profile"] != profile:
            raise ValueError("Retained findings belong to another profile")
        observed = scan_observation(evidence, run_id, attempt)
        observations[profile] = max(observations.get(profile, observed), observed)
    write_order(repo, run_id, attempt, output, observations)
    return observations


def write_order(
    repo: str, run_id: str, attempt: str, output: Path, observations: dict[str, Observation]
) -> None:
    """Keep clean observations even when there is no issue to update."""
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "repository": repo,
                "runId": int(run_id),
                "runAttempt": int(attempt),
                "observations": observations,
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )


def pending(values: dict, kind: str) -> list[dict]:
    """A delivered partial proposal covers only its update decisions."""
    publication = values.get("publication.json", {})
    delivered = publication.get("status") in {"created", "updated", "unchanged"} and bool(
        publication.get("url")
    )
    qualification = values.get("qualified.json", {})
    qualified = qualification.get("status", "not-qualified")
    floors = {(f["profile"], f["id"], f["component"]) for f in qualification.get("apkFloors", [])}
    rows = []
    for finding in values.get("plan.json", {}).get("findings", []):
        fix = finding.get("fix", {})
        if vendor_fixed := finding.get("vendorFix", {}).get("fixedVersion"):
            fix = {
                **fix,
                "state": "fixed",
                "versions": sorted({*(fix.get("versions") or []), vendor_fixed}),
            }
        decisions = finding.get("decisions", [{"status": finding.get("status", "unknown")}])
        statuses = {d["status"] for d in decisions} or {"unknown"}
        if (finding["profile"], finding["id"], finding.get("component")) in floors:
            statuses = {"update"}
        if delivered and qualified == "ready":
            statuses.discard("update")
        if not statuses:
            continue
        reasons = []
        for status in sorted(statuses):
            if (status in REBUILD or status == "update") and qualified in {
                "release-needed",
                "source-already-fixed",
            }:
                reason = "Qualification found no source edit needed for the targeted finding. Publish a replacement image after release qualification; other findings may remain."
            elif status in REBUILD:
                reason = "Publish a replacement image after release qualification; the recipe may already contain the targeted fix."
            elif status == "update":
                reason = f"Source update planned but no qualified PR was delivered (qualification: {qualified})."
            elif status == "no-compatible-fix":
                reason = "No compatible fix identified in retained evidence. Check vendor advisories and package availability; this does not prove no upstream fix exists."
            elif status == "no-compatible-owner-fix" and finding.get("owner") == "azmcp":
                bundled = finding.get("checkedDependency") or "unverified"
                reason = (
                    f"Checked Azure MCP {finding['checkedOwner']} (bundled version {bundled}). "
                    "The worker needs a compatible Azure MCP release that adds this fix and preserves existing fixes."
                )
            else:
                reason = "Automation cannot deliver this finding's fix; investigate the component or extend remediation coverage."
            reasons.append(f"{status}: {reason}")
        rows.append(
            {
                "profile": finding["profile"],
                "id": finding["id"],
                "severity": finding.get("severity", "unknown"),
                "component": finding.get("component", finding.get("module", "unknown")),
                "installed": finding["installed"],
                "fix": fix,
                "reason": " ".join(reasons),
            }
        )
    if kind == "chrome" and not delivered:
        requirement = values.get("delivery-requirement.json", {})
        receipt = values.get("receipt.json", {})
        if requirement.get("kind") != "security" and values.get("deferral.json"):
            rows.append(
                {
                    "profile": "document-export",
                    "id": "Chrome update pending",
                    "severity": "unknown",
                    "component": "chrome",
                    "installed": receipt.get("before", "see evidence"),
                    "fix": {"versions": []},
                    "reason": (
                        "Delivery is pending fresh source and monitoring evidence; "
                        "security eligibility has not been established. Delivery will retry "
                        "automatically after the next monitor run. Inspect repeated deferrals."
                    ),
                }
            )
        if requirement.get("kind") == "security":
            advisories = requirement.get("findings") or [
                {
                    "id": identifier,
                    "fixedVersion": receipt.get("package", {}).get("version", "see evidence"),
                }
                for identifier in sorted(
                    set(re.findall(r"CVE-[\w-]+", requirement.get("reason", "")))
                )
                or ["Chrome security update"]
            ]
            for advisory in advisories:
                rows.append(
                    {
                        "profile": "document-export",
                        "id": advisory["id"],
                        "severity": advisory.get("severity", "unknown"),
                        "component": "chrome",
                        "installed": receipt.get("before", "see evidence"),
                        "fix": {"versions": [advisory["fixedVersion"]]},
                        "reason": f"{requirement.get('reason', 'A security update was authorized')} PR delivery did not complete. Inspect delivery settings, credentials and logs.",
                    }
                )
    return rows


def cell(value: Any) -> str:
    """Keep evidence text inert in issue tables and avoid accidental mentions."""
    text = " ".join(str(value).split())
    if len(text) > 240:
        text = text[:237] + "..."
    escaped = html.escape(text).replace("|", "&#124;").replace("@", "&#64;").replace("`", "&#96;")
    return escaped if len(escaped) <= 240 else escaped[:237] + "..."


def publication_context(publication: dict, profile: str, repo: str) -> str:
    """Keep shared delivery details and only this image's replacement request."""
    if not publication:
        return ""
    delivery = publication.copy()
    requests = delivery.pop("replacementRequests", {})
    replacement = requests.get(profile, {})
    if replacement:
        delivery["replacementRequests"] = {profile: replacement}
    elif "replacementRequests" in publication and delivery.keys() <= {"status"}:
        return ""

    url = replacement.get("url", "")
    context = ""
    if replacement.get("status") in {"created", "updated", "unchanged"} and re.fullmatch(
        rf"https://github\.com/{re.escape(repo)}/pull/[1-9][0-9]*", url
    ):
        context = f"\n\n[Replacement release PR]({url})"
    return f"{context}\n\npublication.json: {cell(json.dumps(delivery, sort_keys=True))}"


def retire_recorded(endpoint: str, tracker: dict, profile: str, issues: list[dict]) -> None:
    """Retry only duplicate closures already recorded on the canonical issue."""
    body = tracker.get("body") or ""
    recorded = set(image_issue.RETIREMENT.findall(body)) | set(
        image_issue.EARLIER_REPORT.findall(body)
    )
    for previous in image_issue.matches(issues, profile):
        if str(previous["number"]) not in recorded:
            continue
        retired = image_issue.retirement(previous, tracker, profile)
        if retired:
            gh(f"{endpoint}/{previous['number']}", "--method", "PATCH", body=retired)


def published_plan(
    values: dict, kind: str, profile: str, latest: dict | None, findings: list[dict]
) -> tuple[list[dict] | None, list[dict], str | None]:
    """Keep delayed plans from reporting a superseded digest, including after closure."""
    plan = values.get("plan.json", {})
    records = [r for r in plan.get("evidence", []) if r["profile"] == profile]
    if not records:
        return findings, [], None
    if latest:
        current = [
            r
            for r in records
            if version(r["version"]) > version(latest["version"])
            or (
                latest["delivery"] == "complete" and r["registryDigest"] == latest["registryDigest"]
            )
        ]
        if not current:
            return None, [], None
        records = current
    selected, images = [], []
    for r in records:
        source = [
            f for f in plan["findings"] if f["profile"] == profile and f["imageId"] == r["imageId"]
        ]
        rows = pending(values | {"plan.json": plan | {"findings": source}}, kind)
        if rows:
            selected.extend(rows)
            images.append(
                {
                    "registryDigest": r["registryDigest"],
                    "version": r["version"],
                    "findings": sorted({row["id"] for row in rows}),
                }
            )
    # A failed release candidate may accompany the published scan. It must not
    # advance the published digest's observation time.
    published = [r for r in records if latest and r["registryDigest"] == latest["registryDigest"]]
    assessed = max((r["assessedAt"] for r in published or records), key=datetime.fromisoformat)
    return selected, images, assessed


def notify(
    kind: str,
    run: dict,
    values: dict,
    repo: str,
    run_id: str,
    attempt: str,
    *,
    scan_order: dict[str, Observation] | None = None,
    checkpoint: Path | None = None,
) -> None:
    """Deduplicate notifications without treating source delivery as published recovery."""
    rows = (
        [row for data in values.values() for row in scan_rows(data, run_id, attempt)]
        if kind == "scan"
        else pending(values, kind)
    )
    grouped: dict[str, list[dict]] = {}
    for row in rows:
        row["fix"] = {
            "state": row["fix"].get("state", "unknown"),
            "versions": sorted(set(row["fix"].get("versions") or [])),
        }
        grouped.setdefault(row["profile"], []).append(row)
    if kind == "scan":
        for profile, data in values.items():
            if data.get("assessment.json", {}).get("outcome") in {"clean", "vulnerable"}:
                if data["build.json"]["profile"] != profile:
                    raise ValueError("Retained findings belong to another profile")
                grouped.setdefault(profile, [])
    elif kind in {"platform", "go"}:
        plan = values.get("plan.json", {})
        if plan.get("schemaVersion") == 1 and isinstance(plan.get("findings"), list):
            for record in plan.get("evidence", []):
                grouped.setdefault(record["profile"], [])
    elif (
        kind == "chrome"
        and values.get("receipt.json", {}).get("package", {}).get("version")
        and not values.get("deferral.json")
        and (
            values.get("delivery-requirement.json", {}).get("status") == "no-security-fix"
            or (
                values.get("discovery.json", {}).get("status") == "unchanged"
                and values["discovery.json"].get("before")
                == values["discovery.json"].get("after")
                == values["receipt.json"].get("before")
                == values["receipt.json"]["package"]["version"]
            )
            or (
                values.get("delivery-requirement.json", {}).get("kind") in {"security", "package"}
                and values.get("publication.json", {}).get("status")
                in {"created", "updated", "unchanged"}
                and values.get("publication.json", {}).get("url")
            )
        )
    ):
        grouped.setdefault("document-export", [])
    if not grouped:
        print("No retained findings require a new maintainer notification.")
        return
    published = {}
    if kind in {"go", "platform"} and values.get("plan.json", {}).get("evidence"):
        snapshot = History().head()
        if snapshot is None:
            raise ValueError("No current release catalogue for remediation evidence")
        published = {
            profile: snapshot.catalogue["releases"][key]
            for profile, key in snapshot.catalogue["current"].items()
        }
    endpoint = f"repos/{repo}/issues"

    def list_issues(query: str) -> list[dict]:
        pages = json.loads(gh(f"{query}&per_page=100", "--paginate", "--slurp"))
        return [issue for page in pages for issue in page]

    order = retained_order(repo, kind) if checkpoint else (scan_order or {})
    trackers = image_issue.TrackerIssues(repo, list_issues)
    for profile, findings in sorted(grouped.items()):
        if not re.fullmatch(r"[a-z0-9-]+", profile):
            raise ValueError("Invalid image profile")
        marker = f"<!-- image-remediation-attention:{profile} -->"
        lane = f"<!-- image-remediation-workflow:{kind} -->"
        images = []
        if kind == "scan":
            observation = scan_observation(values[profile], run_id, attempt)
        else:
            at = values.get("receipt.json", {}).get("acquiredAt")
            if kind in {"platform", "go"}:
                selected, images, at = published_plan(
                    values, kind, profile, published.get(profile), findings
                )
                if selected is None:
                    continue
                findings = selected
            observation = observed_at(
                at if at is not None else run["run_started_at"], run_id, attempt
            )
        if observation < order.get(profile, observation):
            continue
        issues = trackers.refresh()
        tracker = image_issue.select(issues, profile)
        related = image_issue.matches(issues, profile)
        previous = max(
            (
                tuple(saved)
                for candidate in related
                if (saved := image_issue.lanes(candidate).get(kind, {}).get("observation"))
                is not None
            ),
            default=None,
        )
        if previous is not None and observation <= previous:
            if tracker is not None:
                retire_recorded(endpoint, tracker, profile, issues)
            continue
        if checkpoint:
            order[profile] = observation
            write_order(repo, run_id, attempt, checkpoint, order)
        if not findings and (tracker is None or kind not in image_issue.lanes(tracker)):
            continue
        stable = sorted({json.dumps(row, sort_keys=True) for row in findings})
        state = notification_marker(json.dumps(stable))
        lines = [
            "| Finding | Component | Installed | Reported fixes | Why maintainer action is needed |",
            "|---|---|---|---|---|",
        ]
        for raw in stable[:40]:
            row = json.loads(raw)
            fixes = (
                ", ".join(row["fix"].get("versions") or []) or "Not identified in retained evidence"
            )
            lines.append(
                "| "
                + " | ".join(
                    cell(v)
                    for v in (row["id"], row["component"], row["installed"], fixes, row["reason"])
                )
                + " |"
            )
        details = "\n".join(lines)
        if not findings:
            details = "No pending findings in this workflow's retained evidence. A delivered source PR does not establish published-image recovery; other reporter sections remain independent."
        if len(stable) > 40:
            details += f"\n\nShowing 40 of {len(stable)} finding/component records; the linked artifacts retain all findings."
        context = ""
        for name in ("deferral.json", "competing-pulls.json"):
            if name in values:
                context += f"\n\n{cell(name)}: {cell(json.dumps(values[name], sort_keys=True))}"
        context += publication_context(values.get("publication.json", {}), profile, repo)
        status = "needs maintainer action" if findings else "has no pending action in this workflow"
        evidence_attempt = observation[2]
        run_url = f"https://github.com/{repo}/actions/runs/{run_id}/attempts/{evidence_attempt}"
        message = (
            f"{marker}\n{lane}\n\n**Describe the bug**\nImage `{profile}` {status} after {cell(run['name'])}. "
            f"[Run, logs and retained evidence]({run_url}).\n\n{details}{context}\n\n"
            "**To Reproduce**\nInspect the linked attempt's plan, qualification and delivery artifacts, or its build inventory and applicability assessment.\n\n"
            "**Expected behavior**\nDeliver a qualified source fix, publish a qualified replacement when only a rebuild is needed, or record the remaining blocker and follow-up.\n\n"
            f"**Environment**\n- Image profile: {profile}\n- Workflow commit: {cell(run['head_sha'])}\n"
            "- Image/package versions: shown above and in the retained evidence.\n- Python version: see the source workflow setup logs and inventory.\n\n"
            "**Additional context**\nThis notification does not publish images, waive findings, or establish recovery. "
            "A PR may cover only some findings. Maintainers close this issue after verifying the appropriate recovery evidence.\n\n"
            f"{state}"
        )
        signals = image_issue.findings_signals(findings)
        for row in findings:
            if "Publish a replacement image" in row["reason"]:
                signals.add(f"publish:{row['id']}")
        payload = image_issue.update(
            tracker,
            profile,
            kind,
            message,
            signals,
            active=bool(findings),
            related=related,
            observation=observation,
            images=images,
        )
        message = image_issue.notice(tracker, signals, lane=kind)
        if message and tracker is not None:
            comment_endpoint = f"{endpoint}/{tracker['number']}/comments"
            comments = json.loads(gh(f"{comment_endpoint}?per_page=100", "--paginate", "--slurp"))
            if not image_issue.already_notified(
                [item for page in comments for item in page], message
            ):
                gh(comment_endpoint, body={"body": message})
        if payload is not None:
            if tracker is None:
                gh(endpoint, body=payload)
            else:
                gh(f"{endpoint}/{tracker['number']}", "--method", "PATCH", body=payload)
        if tracker is not None:
            retire_recorded(endpoint, tracker | (payload or {}), profile, issues)


def main() -> None:
    """Report the current attempt using its retained notification documents."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind", choices=WORKFLOWS, required=True)
    args = parser.parse_args()
    repo = os.environ["GITHUB_REPOSITORY"]
    run_id, attempt = os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"]
    run, values = collect(args.kind, repo, run_id, attempt)
    checkpoint = Path(os.environ["RUNNER_TEMP"]) / order_artifact(args.kind) / "scan-order.json"
    if args.kind == "scan":
        order = retain_scan_order(repo, values, run_id, attempt, checkpoint)
        notify(args.kind, run, values, repo, run_id, attempt, scan_order=order)
    else:
        notify(args.kind, run, values, repo, run_id, attempt, checkpoint=checkpoint)


if __name__ == "__main__":
    main()
