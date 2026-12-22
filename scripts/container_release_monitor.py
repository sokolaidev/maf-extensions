"""Persist monitoring attempts before scanning every active published-image digest."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import shutil
import subprocess
import urllib.error
import uuid
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any

from container_release import (
    PREFIX,
    REPOSITORY,
    SUPERSEDED_DAYS,
    decode,
    digest,
    empty_catalogue,
    key,
    monitoring_end,
    monitoring_exceptions,
    monitoring_health,
    now,
    observe,
    read,
    recorded_exceptions,
    require_digest,
    scan_result,
    timestamp,
    unexpected_end,
    validate_identity,
    write,
)
from container_release_assets import Evidence, image_tag
from container_release_history import History, positive_id, sha256
from container_release_oci import MANIFEST
from container_release_publish import context, outputs
from container_release_registry import anonymous_pull, manifest
from container_release_status import MONITOR
from image_security_evidence import (
    APPLICATION_INVENTORIES,
    verify_inventory,
    verify_profile_inventory,
)
from prepare_container_release import assess

BATCH_SIZE = 6


def failure_details(stage: str, error: BaseException | None) -> dict[str, Any]:
    """Retain bounded error metadata without URLs, arguments, output or credentials."""
    errors = []
    seen: set[int] = set()
    while error is not None and id(error) not in seen and len(errors) < 4:
        seen.add(id(error))
        detail: dict[str, Any] = {"type": type(error).__name__}
        for field in ("code", "errno", "returncode", "timeout"):
            value = getattr(error, field, None)
            if type(value) in (int, float):
                detail[field] = value
        frames = []
        tb = error.__traceback__
        while tb is not None:
            code = tb.tb_frame.f_code
            frames.append(
                {
                    "file": Path(code.co_filename).name,
                    "function": code.co_name,
                    "line": tb.tb_lineno,
                }
            )
            frames = frames[-8:]
            tb = tb.tb_next
        detail["frames"] = frames
        errors.append(detail)
        cause = error.__cause__
        if cause is None and isinstance(error, urllib.error.URLError):
            cause = error.reason if isinstance(error.reason, BaseException) else None
        if cause is None and not error.__suppress_context__:
            cause = error.__context__
        error = cause
    return {"stage": stage, "errors": errors}


def failure_reason(diagnostic: dict[str, Any]) -> str:
    """Keep notification identity independent of source lines and workflow attempts."""
    errors = []
    for error in diagnostic["errors"]:
        codes = ", ".join(
            f"{key}={error[key]}"
            for key in ("code", "errno", "returncode", "timeout")
            if key in error
        )
        errors.append(error["type"] + (f" ({codes})" if codes else ""))
    return f"{diagnostic['stage']} failed: " + " caused by ".join(errors)


def assessment_details(
    status: str,
    attempt: dict[str, Any],
    image: tuple[str, str],
    evidence_links: dict[tuple[str, str], str] | None,
) -> tuple[str, list[str]]:
    """Keep finding identities in full diagnostics and direct issue readers to their evidence."""
    label = f"assessment: {status}"
    details = [attempt["reason"]] if attempt.get("reason") else []
    findings = {(item["severity"], item["id"]) for item in attempt.get("findings", [])}
    if evidence_links is None:
        if findings:
            identifiers = sorted(f"{severity} {identifier}" for severity, identifier in findings)
            details.append("findings: " + ", ".join(identifiers))
        return label, details

    counts = Counter(severity for severity, _ in findings)
    summary = ", ".join(f"{count} {severity}" for severity, count in sorted(counts.items()))
    if status == "vulnerable":
        label = f"scanner reported {summary or 'findings'}"
    elif summary:
        details.append(f"scanner reported {summary}")
    if link := evidence_links.get(image):
        details.append(link)
    return label, details


def notification_rows(
    catalogue: dict[str, Any],
    health: dict[str, Any],
    evidence_links: dict[tuple[str, str], str] | None,
) -> list[str]:
    """Render actionable digests in stable order for issue updates and full diagnostics."""
    rows = []
    for scope in ("current", "historical", "publication"):
        for name, status in sorted(health[scope].items()):
            monitoring_problem = name in health["monitoringProblems"]
            if not monitoring_problem and (
                scope == "historical" or (scope == "current" and status == "clean")
            ):
                continue
            record = catalogue["releases"][name]
            label, details = assessment_details(
                status,
                record.get("latestAttempt", {}),
                (name, record["registryDigest"]),
                evidence_links,
            )
            reasons = [
                f"scope: {scope}",
                label,
                f"publication: {record['state']}",
                f"delivery: {record['delivery']}",
            ]
            if monitoring_problem:
                reasons.append("monitoring evidence incomplete, stale or undelivered")
            reasons.extend(details)
            if record.get("registryDiscovery", {}).get("outcome") == "unavailable":
                reasons.append("registry discovery unavailable")
            for entry_digest, entry in sorted(record.get("unexpectedDigests", {}).items()):
                if unexpected_end(entry) is None:
                    unexpected_attempt = entry.get("latestAttempt", {})
                    label, details = assessment_details(
                        unexpected_attempt.get("outcome", "unavailable"),
                        unexpected_attempt,
                        (name, entry_digest),
                        evidence_links,
                    )
                    reasons.append(
                        f"unexpected registry digest: {entry_digest} ({'; '.join([label, *details])})"
                    )
            rows.append(f"- **{name}** (`{record['registryDigest']}`): " + "; ".join(reasons) + ".")
    return rows


def notification(
    catalogue: dict[str, Any],
    health: dict[str, Any],
    *,
    evidence_links: dict[tuple[str, str], str] | None = None,
) -> str:
    """Deduplicate on full findings even when the public counts stay the same."""
    rows = notification_rows(catalogue, health, None)
    identity = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()
    if evidence_links is not None:
        rows = notification_rows(catalogue, health, evidence_links)
    warnings = sum(state != "clean" for state in health["historical"].values())
    summary = (
        f"Current images tracked: {len(health['current'])}. "
        f"Historical warnings: {warnings} (historical findings alone do not fail the gate)."
    )
    if rows:
        summary += "\n\nAffected images and reasons:\n\n" + "\n".join(rows)
    if evidence_links is not None and len(summary) > 32000:
        summary = (
            summary[:32000]
            + "\n\nDetails truncated; see the finish job log, which retains full diagnostics "
            "even if the monitor-diagnostics artifact upload fails."
        )
    return json.dumps(
        {
            "attention": health["attention"],
            "operationalAttention": bool(health["monitoringProblems"] or health["publication"]),
            "problems": identity,
            "summary": summary,
        }
    )


def target_name(target: dict[str, Any]) -> str:
    """Keep unexpected registry bytes separate from the approved candidate's evidence."""
    candidate = target["candidate"]
    suffix = (
        "-" + target["unexpectedDigest"].removeprefix("sha256:")
        if "unexpectedDigest" in target
        else ""
    )
    return f"{candidate['profile']}-{candidate['version']}{suffix}"


def target_digest(target: dict[str, Any]) -> str:
    """Select an independently monitored digest without changing the approved identity."""
    return require_digest(target.get("unexpectedDigest", target["candidate"]["registryDigest"]))


def monitored(record: dict[str, Any], at: str, exceptions: frozenset[str] = frozenset()) -> bool:
    """Incomplete and abandoned candidates stay active until retirement is independently proven."""
    end = monitoring_end(record, exceptions)
    return end is None or timestamp(at) < end


def begin(directory: Path) -> None:
    """Record running outcomes before starting scanners so an interruption cannot preserve green."""
    source, run_id, attempt = context(MONITOR)
    at = now()
    targets: list[dict[str, Any]] = []

    def start(catalogue: dict[str, Any]) -> dict[str, Any]:
        result = copy.deepcopy(catalogue)
        result["monitoringPolicy"] = {
            "monitorRunId": run_id,
            "monitorRunAttempt": int(attempt),
            "supersededDays": SUPERSEDED_DAYS,
            "exceptions": sorted(monitoring_exceptions()),
        }
        exceptions = recorded_exceptions(result, run_id, int(attempt))
        for name, record in sorted(catalogue["releases"].items()):
            if not monitored(record, at, exceptions):
                continue
            candidate = record["candidate"]
            validate_identity(candidate)
            current = result["releases"][name]
            if (
                record["state"] != "completed"
                or record.get("registryDiscovery", {}).get("outcome") == "unavailable"
            ):
                try:
                    raw = manifest(candidate["profile"], candidate["version"])
                    current["registryDiscovery"] = {"checkedAt": at, "outcome": "checked"}
                    if raw is not None and sha256(raw) != candidate["registryDigest"]:
                        if record["state"] == "completed":
                            raise ValueError(
                                "Completed release tag differs from its approved digest"
                            )
                        found = sha256(raw)
                        entry = current.setdefault("unexpectedDigests", {}).setdefault(
                            found, {"digest": found, "discoveredAt": at}
                        )
                        entry.pop("absenceProof", None)
                except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
                    current["registryDiscovery"] = {"checkedAt": at, "outcome": "unavailable"}
            targets.append({"candidate": candidate, "state": record["state"]})
            for found, entry in sorted(current.get("unexpectedDigests", {}).items()):
                if unexpected_end(entry) is not None:
                    continue
                targets.append(
                    {"candidate": candidate, "state": record["state"], "unexpectedDigest": found}
                )
                entry["latestAttempt"] = {
                    "digest": found,
                    "assessedAt": at,
                    "outcome": "running",
                    "monitorRunId": run_id,
                    "monitorRunAttempt": int(attempt),
                }
            result = observe(
                result,
                name,
                {
                    "digest": record["registryDigest"],
                    "assessedAt": at,
                    "outcome": "running",
                    "monitorRunId": run_id,
                    "monitorRunAttempt": int(attempt),
                },
            )
        if len(targets) > 256 * BATCH_SIZE:
            raise ValueError("Monitored set exceeds the qualified workflow batch limit")
        return result

    snapshot = History().append(
        start, operation=f"{run_id}/{attempt}/monitor-start", source=source, at=at
    )
    plan = {
        "runId": run_id,
        "runAttempt": int(attempt),
        "startedAt": at,
        "targets": targets,
        "catalogue": snapshot.reference if snapshot else None,
    }
    write(directory / "plan.json", plan)
    batches = [{"batch": n} for n in range((len(targets) + BATCH_SIZE - 1) // BATCH_SIZE)]
    outputs({"has_targets": str(bool(targets)).lower(), "matrix": json.dumps({"include": batches})})


def plan(directory: Path) -> dict[str, Any]:
    """Bind transferred scan inputs to this protected monitor workflow attempt."""
    _, run_id, attempt = context(MONITOR)
    value = read(directory / "plan.json")
    if value.get("runId") != run_id or value.get("runAttempt") != int(attempt):
        raise ValueError("Monitor plan belongs to another workflow attempt")
    targets = value.get("targets")
    if not isinstance(targets, list) or len(targets) > 256 * BATCH_SIZE:
        raise ValueError("Invalid monitor target set")
    seen = set()
    for target in targets:
        candidate = target["candidate"]
        validate_identity(candidate)
        target_digest(target)
        if "unexpectedDigest" in target and (
            target["unexpectedDigest"] == candidate["registryDigest"]
            or target.get("state") == "completed"
        ):
            raise ValueError("Unexpected monitor target cannot claim approved identity")
        name = target_name(target)
        if name in seen or target.get("state") not in {"incomplete", "completed", "abandoned"}:
            raise ValueError("Ambiguous monitor target")
        seen.add(name)
    return value


def application_inventory(
    directory: Path, candidate: dict[str, Any], image_id: str, *, restore: bool = False
) -> dict[str, Any] | None:
    """Bind the expected application packages to the approved preparation and image bytes."""
    if candidate["profile"] != "drawio-export" and candidate.get("bicepRoute") != "source":
        return None
    if image_id != candidate["imageId"]:
        raise ValueError("No approved application inventory for this image")
    evidence = Evidence() if restore else None
    assets = []
    if evidence is not None:
        release = evidence.find(image_tag(candidate))
        if release is None:
            raise ValueError("Approved application inventory is unavailable")
        assets = evidence.github.assets(positive_id(release["id"]))
    expected = require_digest(candidate.get("preparationEvidenceSha256"))
    for name in ("preparation-index.json", "runtime.json"):
        path = directory / name
        if evidence is not None:
            matches = [asset for asset in assets if asset.get("name") == name]
            if len(matches) != 1 or path.exists() or path.is_symlink():
                raise ValueError("Ambiguous application inventory evidence")
            evidence.download(matches[0], path, expected)
        if path.is_symlink() or digest(path) != expected:
            raise ValueError("Application inventory differs from approved preparation")
        if name == "preparation-index.json":
            expected = require_digest(read(path).get("runtime.json"))
    runtime = read(directory / "runtime.json")
    if runtime.get("profile") != candidate["profile"] or runtime.get("imageId") != image_id:
        raise ValueError("Application inventory identifies another image or profile")
    if candidate.get("bicepRoute") == "source":
        build = runtime.get("bicepAvm", runtime.get("bicep", {})).get("build", {})
        if build.get("route") != "source":
            raise ValueError("Approved Bicep source inventory is missing")
    return runtime


def scan(directory: Path, batch: int) -> None:
    """Scan exact anonymous registry bytes without executing the image's entrypoint."""
    value = plan(directory)
    if not 0 <= batch < (len(value["targets"]) + BATCH_SIZE - 1) // BATCH_SIZE:
        raise ValueError("Unknown monitor batch")
    for target in value["targets"][batch * BATCH_SIZE : (batch + 1) * BATCH_SIZE]:
        candidate = target["candidate"]
        root = directory / "reports" / target_name(target)
        root.mkdir(parents=True)
        selected = target_digest(target)
        image = f"{PREFIX}/{candidate['profile']}@{selected}"
        image_id = None
        result: dict[str, Any] = {
            "digest": selected,
            "monitorRunId": value["runId"],
            "monitorRunAttempt": value["runAttempt"],
            "outcome": "unavailable",
            "assessedAt": now(),
        }
        stage = "registry manifest lookup"
        try:
            absent = False
            selected_candidate = candidate
            if "unexpectedDigest" in target:
                raw = manifest(candidate["profile"], selected)
                absent = raw is None
                if raw is not None:
                    if sha256(raw) != selected:
                        raise ValueError("Unexpected registry digest changed bytes")
                    (root / "manifest.json").write_bytes(raw)
                    document = decode(raw)
                    if document.get("mediaType") != MANIFEST:
                        raise ValueError("Unexpected image is not a supported single manifest")
                    config = require_digest(document.get("config", {}).get("digest"))
                    result["imageId"] = config
                    selected_candidate = candidate | {
                        "registryDigest": selected,
                        "assessedManifestDigest": selected,
                        "imageId": config,
                    }
            elif target["state"] == "abandoned":
                absent = (
                    manifest(candidate["profile"], candidate["registryDigest"]) is None
                    and manifest(candidate["profile"], candidate["version"]) is None
                )
            if absent:
                result["absenceProof"] = {
                    "digest": selected,
                    "digestMissing": True,
                    **({"versionTagMissing": True} if "unexpectedDigest" not in target else {}),
                    "checkedAt": now(),
                }
            else:
                stage = "anonymous image pull"
                image_id = anonymous_pull(selected_candidate)
                stage = "application inventory restore"
                application_inventory(root, candidate, image_id, restore=True)
                stage = "vulnerability assessment"
                assessment = assess(root, image_id, require_clean=False)
                if candidate["profile"] in APPLICATION_INVENTORIES:
                    stage = "application inventory validation"
                    verify_profile_inventory(read(root / "sbom.syft.json"), candidate["profile"])
                result.update(assessment)
        except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as error:
            diagnostic = failure_details(stage, error)
            result.update(
                outcome="unavailable",
                assessedAt=now(),
                reason=failure_reason(diagnostic),
                diagnostic=diagnostic,
            )
            print(json.dumps({"target": target_name(target), "diagnostic": diagnostic}), flush=True)
        finally:
            if image_id:
                try:
                    subprocess.run(
                        ["docker", "image", "rm", image],
                        capture_output=True,
                        check=False,
                        timeout=60,
                    )
                except (OSError, subprocess.SubprocessError):
                    # Best-effort cleanup must not discard the completed assessment.
                    pass
        write(root / "observation.json", {"candidate": candidate, "assessment": result})


def finish(directory: Path) -> None:
    """Retain reports before recording outcomes; missing worker results become explicit failures."""
    source, run_id, attempt = context(MONITOR)
    value = plan(directory)
    retained = directory / "retained"
    retained.mkdir(parents=True, exist_ok=True)
    assessments: dict[str, dict[str, Any]] = {}
    members: dict[str, str] = {}
    evidence_tag = f"image-monitor-{run_id}-{attempt}"
    evidence_links: dict[tuple[str, str], str] = {}
    for number, target in enumerate(value["targets"]):
        candidate = target["candidate"]
        name = target_name(target)
        root = directory / "reports" / name
        observation = root / "observation.json"
        if observation.is_file() and not observation.is_symlink():
            result = read(observation)
            assessment = result["assessment"]
            if (
                result.get("candidate") != candidate
                or assessment.get("digest") != target_digest(target)
                or assessment.get("monitorRunId") != run_id
                or assessment.get("monitorRunAttempt") != int(attempt)
                or timestamp(assessment.get("assessedAt")) < timestamp(value["startedAt"])
                or timestamp(assessment["assessedAt"]) > timestamp(now())
            ):
                raise ValueError("Monitor result differs from its planned attempt")
        else:
            assessment = {
                "digest": target_digest(target),
                "monitorRunId": run_id,
                "monitorRunAttempt": int(attempt),
                "outcome": "unavailable",
                "assessedAt": now(),
                "reason": "Monitor worker did not deliver an observation",
            }
            root.mkdir(parents=True, exist_ok=True)
            write(observation, {"candidate": candidate, "assessment": assessment})
        if assessment.get("outcome") in {"clean", "vulnerable"}:
            image_id = candidate["imageId"]
            if "unexpectedDigest" in target:
                raw_manifest = root / "manifest.json"
                if raw_manifest.is_symlink() or digest(raw_manifest) != target_digest(target):
                    raise ValueError("Unexpected image evidence differs from its digest")
                document = read(raw_manifest)
                image_id = require_digest(document.get("config", {}).get("digest"))
                if document.get("mediaType") != MANIFEST or assessment.get("imageId") != image_id:
                    raise ValueError("Unexpected image configuration differs from its assessment")
            verify_inventory(read(root / "sbom.syft.json"), image_id)
            if candidate["profile"] in APPLICATION_INVENTORIES:
                verify_profile_inventory(read(root / "sbom.syft.json"), candidate["profile"])
            runtime = application_inventory(root, candidate, image_id)
            if runtime is not None:
                if candidate.get("bicepRoute") == "source":
                    from bicep_source import verify_inventory as verify_application
                else:
                    from drawio_export_qualification import verify_inventory as verify_application

                verify_application(read(root / "sbom.syft.json"), runtime)
            verified = scan_result(
                read(root / "grype.json"),
                image_id,
                assessment["assessedAt"],
                sbom=read(root / "sbom.syft.json"),
            )
            if any(assessment.get(field) != expected for field, expected in verified.items()):
                raise ValueError("Monitor result differs from its retained scanner report")
            if read(root / "assessment.json") != verified:
                raise ValueError("Monitor assessment differs from its scanner evidence")
        elif assessment.get("outcome") != "unavailable":
            raise ValueError("Monitor worker did not finish its assessment")
        assessments[name] = assessment
        archive = retained / f"reports-{number // BATCH_SIZE:04d}.zip"
        url = f"https://github.com/{REPOSITORY}/releases/download/{evidence_tag}/{archive.name}"
        evidence_links[key(candidate), target_digest(target)] = (
            f"[Scan archive]({url}), directory `{name}/`"
        )
        with zipfile.ZipFile(
            archive, "w" if number % BATCH_SIZE == 0 else "a", zipfile.ZIP_DEFLATED
        ) as bundle:
            for path in sorted(root.iterdir()):
                if (
                    path.is_symlink()
                    or not path.is_file()
                    or path.name
                    not in {
                        "observation.json",
                        "assessment.json",
                        "sbom.syft.json",
                        "sbom.raw.syft.json",
                        "sbom.spdx.json",
                        "grype.json",
                        "grype.yaml",
                        "manifest.json",
                        "preparation-index.json",
                        "runtime.json",
                    }
                ):
                    raise ValueError("Unexpected monitor evidence file")
                member = f"{name}/{path.name}"
                members[member] = digest(path)
                info = zipfile.ZipInfo(member, date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o644 << 16
                with (
                    path.open("rb") as source_file,
                    bundle.open(info, "w", force_zip64=True) as target_file,
                ):
                    shutil.copyfileobj(source_file, target_file)
    if assessments:
        write(
            retained / "monitor-index.json",
            {"runId": run_id, "runAttempt": int(attempt), "files": members},
        )
        files = {path.name: digest(path) for path in retained.iterdir() if path.is_file()}
        evidence = Evidence()
        release = evidence.ensure(evidence_tag, source)
        evidence.retain(release, retained, files)
        evidence.publish(release, source)
    at = now()

    def record(catalogue: dict[str, Any]) -> dict[str, Any]:
        result = copy.deepcopy(catalogue)
        recorded_exceptions(catalogue, run_id, int(attempt))
        for name, assessment in assessments.items():
            target = next(t for t in value["targets"] if target_name(t) == name)
            expected = target["candidate"]
            current = result["releases"][key(expected)]
            if current["candidate"] != expected:
                raise ValueError("Release identity changed during monitoring")
            assessment = assessment | {"evidenceRelease": evidence_tag}
            proof = assessment.get("absenceProof")
            if "unexpectedDigest" in target:
                entry = current["unexpectedDigests"][target["unexpectedDigest"]]
                entry["latestAttempt"] = assessment
                if assessment["outcome"] == "vulnerable":
                    entry["lastKnownVulnerable"] = copy.deepcopy(assessment)
                if proof:
                    entry["absenceProof"] = proof
                continue
            if proof and current["state"] == "abandoned":
                current.update(publicExposure="absent", absenceProof=proof)
            result = observe(result, key(expected), assessment)
        return result

    snapshot = History().append(
        record, operation=f"{run_id}/{attempt}/monitor-finish", source=source, at=at
    )
    catalogue = snapshot.catalogue if snapshot else empty_catalogue()
    exceptions = recorded_exceptions(catalogue, run_id, int(attempt))
    health = monitoring_health(catalogue, at, exceptions)
    diagnostics = json.loads(notification(catalogue, health))
    # Keep a safe fallback in the producer log even when artifact storage is unavailable.
    token = uuid.uuid4().hex
    print(f"::stop-commands::{token}", flush=True)
    print(diagnostics["summary"], flush=True)
    print(f"::{token}::", flush=True)
    write(directory / "diagnostics.json", diagnostics)
    warnings = {name: state for name, state in health["historical"].items() if state != "clean"}
    summary = ["## Current release health", ""]
    for scope, heading in (
        ("current", "Current releases"),
        ("historical", "Historical releases (7-day window and digest exceptions)"),
        ("publication", "Incomplete or abandoned publications"),
    ):
        summary.extend([f"### {heading}", ""])
        for name, state in health[scope].items():
            release_record = catalogue["releases"][name]
            end = monitoring_end(release_record, exceptions)
            replacement = catalogue["current"].get(release_record["profile"])
            detail = (
                f"; replacement: {replacement}; monitoring ends: {end.isoformat()}" if end else ""
            )
            if scope == "historical" and end is None:
                detail = f"; replacement: {replacement}; monitoring extended by digest exception"
            summary.append(f"- {name}: **{state}**; delivery: {release_record['delivery']}{detail}")
        if not health[scope]:
            summary.append("None.")
        summary.append("")
    if health["monitoringProblems"]:
        summary.append(
            "Monitoring or delivery needs attention: " + ", ".join(health["monitoringProblems"])
        )
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(path).open("a", encoding="utf-8") as stream:
            stream.write("\n".join(summary) + "\n")
    outputs(
        {
            "attention": str(health["attention"]).lower(),
            "historical_warnings": str(len(warnings)),
            "notification": notification(catalogue, health, evidence_links=evidence_links),
        }
    )


def main() -> None:
    """Keep catalogue mutation jobs separate from scanner jobs without write credentials."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("begin", "scan", "finish"))
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--batch", type=int)
    args = parser.parse_args()
    if args.stage == "scan":
        if args.batch is None:
            raise ValueError("A scan requires its planned batch number")
        scan(args.directory, args.batch)
    else:
        {"begin": begin, "finish": finish}[args.stage](args.directory)


if __name__ == "__main__":
    main()
