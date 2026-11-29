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
from typing import IO, Any

import image_security_issue as image_issue
from chrome_repository import MAX_PACKAGE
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
}
REBUILD = {"rebuild-required", "source-pin-sufficient", "override-already-sufficient"}
MAX_ARTIFACT = 150 * 1024**2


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
    prefix = "platform-remediation" if kind == "platform" else "remediation"
    return [
        f"{prefix}-plan",
        *(["remediation-inputs"] if kind == "go" else []),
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


def collect(kind: str, repo: str, run_id: str, attempt: str) -> tuple[dict, dict]:
    """Use artifacts from this trusted default-branch attempt only."""
    run = json.loads(gh(f"repos/{repo}/actions/runs/{run_id}/attempts/{attempt}"))
    if (
        run["head_branch"] != "main"
        or run["head_repository"]["full_name"] != repo
        or run["event"] not in {"schedule", "workflow_dispatch", "workflow_run"}
        or run["path"] != f".github/workflows/{WORKFLOWS[kind]}"
    ):
        raise ValueError("Notification source must be the expected trusted main workflow")
    started = datetime.fromisoformat(run["run_started_at"])
    pages = json.loads(
        gh(f"repos/{repo}/actions/runs/{run_id}/artifacts?per_page=100", "--paginate", "--slurp")
    )
    available = {}
    for page in pages:
        for item in page["artifacts"]:
            if not item["expired"] and datetime.fromisoformat(item["created_at"]) >= started:
                name = item["name"]
                if name in available:
                    raise ValueError("Ambiguous artifact for this attempt")
                available[name] = item
    result: dict[str, Any] = {}
    for name in artifact_names(kind, run_id, attempt, available):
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
            result[name.removeprefix("image-security-")] = values
        else:
            result.update(values)
    if kind == "scan":
        pages = json.loads(
            gh(
                f"repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100",
                "--paginate",
                "--slurp",
            )
        )
        for page in pages:
            for job in page["jobs"]:
                matched = re.fullmatch(r"Image security \(([a-z0-9-]+)\)", job["name"])
                if matched and any(
                    step["name"] == "Enforce image vulnerability applicability"
                    and step["conclusion"] == "failure"
                    for step in job["steps"]
                ):
                    assessment = result.get(matched[1], {}).get("assessment.json", {})
                    if assessment.get("outcome") != "vulnerable" or not assessment.get("findings"):
                        raise ValueError("Failed vulnerability gate has no retained findings")
                    if result[matched[1]].get("build.json", {}).get("profile") != matched[1]:
                        raise ValueError("Retained findings belong to another profile")
    return run, result


def scan_rows(values: dict, run_id: str, attempt: str) -> list[dict]:
    """Preserve reviewed non-applicability when explaining a failing build scan."""
    assessment = values.get("assessment.json", {})
    if assessment.get("outcome") not in {"clean", "vulnerable"}:
        return []
    build = values["build.json"]
    if str(build["run_id"]) != run_id or str(build["run_attempt"]) != attempt:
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


def pending(values: dict, kind: str) -> list[dict]:
    """A delivered partial proposal covers only its update decisions."""
    publication = values.get("publication.json", {})
    delivered = publication.get("status") in {"created", "updated", "unchanged"} and bool(
        publication.get("url")
    )
    qualified = values.get("qualified.json", {}).get("status", "not-qualified")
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
                        "security eligibility has not been established. Monitor completion "
                        "and the daily schedule retry automatically. Inspect repeated deferrals."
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


def retire_linked(endpoint: str, tracker: dict, profile: str, issues: list[dict]) -> None:
    """Retry consolidation only after the saved canonical body links the earlier report."""
    for previous in image_issue.matches(issues, profile):
        reference = (
            f"Earlier report: #{previous['number']} (retained evidence and maintainer discussion)."
        )
        if reference not in (tracker.get("body") or ""):
            continue
        retired = image_issue.retirement(previous, tracker, profile)
        if retired:
            gh(f"{endpoint}/{previous['number']}", "--method", "PATCH", body=retired)


def notify(kind: str, run: dict, values: dict, repo: str, run_id: str, attempt: str) -> None:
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
    endpoint = f"repos/{repo}/issues"
    run_url = f"https://github.com/{repo}/actions/runs/{run_id}/attempts/{attempt}"
    for profile, findings in sorted(grouped.items()):
        if not re.fullmatch(r"[a-z0-9-]+", profile):
            raise ValueError("Invalid image profile")
        marker = f"<!-- image-remediation-attention:{profile} -->"
        lane = f"<!-- image-remediation-workflow:{kind} -->"
        pages = json.loads(
            gh(
                f"{endpoint}?state=all&sort=created&direction=asc&per_page=100",
                "--paginate",
                "--slurp",
            )
        )
        issues = [issue for page in pages for issue in page]
        tracker = image_issue.select(issues, profile)
        observation = None
        if kind == "scan":
            collected = datetime.fromisoformat(values[profile]["assessment.json"]["assessedAt"])
            if collected.tzinfo is None:
                raise ValueError("Scan ordering requires a timezone-aware observation")
            observation = (collected.astimezone(UTC).isoformat(), int(run_id), int(attempt))
            previous = max(
                (
                    tuple(saved)
                    for candidate in image_issue.matches(issues, profile)
                    if (saved := image_issue.lanes(candidate).get(kind, {}).get("observation"))
                    is not None
                ),
                default=None,
            )
            if previous is not None and observation <= previous:
                if tracker is not None:
                    retire_linked(endpoint, tracker, profile, issues)
                continue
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
        replacement = (
            values.get("publication.json", {}).get("replacementRequests", {}).get(profile, {})
        )
        url = replacement.get("url", "")
        if replacement.get("status") in {"created", "updated", "unchanged"} and re.fullmatch(
            rf"https://github\.com/{re.escape(repo)}/pull/[1-9][0-9]*", url
        ):
            context = f"\n\n[Replacement release PR]({url})"
        for name in ("deferral.json", "competing-pulls.json", "publication.json"):
            if name in values:
                context += f"\n\n{cell(name)}: {cell(json.dumps(values[name], sort_keys=True))}"
        status = "needs maintainer action" if findings else "has no pending action in this workflow"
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
            related=image_issue.matches(issues, profile),
            observation=observation,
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
            retire_linked(endpoint, tracker | (payload or {}), profile, issues)


def main() -> None:
    """Report the current attempt using its retained notification documents."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind", choices=WORKFLOWS, required=True)
    args = parser.parse_args()
    repo = os.environ["GITHUB_REPOSITORY"]
    run_id, attempt = os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"]
    run, values = collect(args.kind, repo, run_id, attempt)
    notify(args.kind, run, values, repo, run_id, attempt)


if __name__ == "__main__":
    main()
