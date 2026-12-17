"""Validate immutable image identities and monotonic release catalogue transitions."""

from __future__ import annotations

import copy
import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlite_vulnerability import not_affected

ROOT = Path(__file__).resolve().parents[1]
SUPERSEDED_DAYS = 7
REPOSITORY = "sokolaidev/maf-extensions"
PREFIX = f"ghcr.io/{REPOSITORY}"
SIGNER = (
    f"https://github.com/{REPOSITORY}/.github/workflows/container-image-release.yml@refs/heads/main"
)
ISSUER = "https://token.actions.githubusercontent.com"
PROVENANCE = "https://slsa.dev/provenance/v1"
SPDX = "https://spdx.dev/Document/v2.3"
COMPLETION = f"https://github.com/{REPOSITORY}/blob/main/docs/security/container-image-releases.md#release-completion-v1"
IDENTITY_FIELDS = (
    "profile",
    "version",
    "sourceCommit",
    "sourceRef",
    "registryDigest",
    "assessedManifestDigest",
    "imageId",
    "attemptId",
)
OPTIONAL_IDENTITY_FIELDS = ("buildInputsSha256", "preparationEvidenceSha256", "bicepRoute")


def decode(raw: str | bytes) -> Any:
    """Decode JSON with no duplicate keys or non-finite numbers."""

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                raise ValueError(f"Duplicate JSON key: {key}")
            result[key] = value
        return result

    def constant(value: str) -> Any:
        raise ValueError(f"Invalid JSON constant: {value}")

    return json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)


def read(path: Path) -> Any:
    """Read an original JSON evidence file without accepting ambiguous values."""
    return decode(path.read_text(encoding="utf-8-sig"))


def write(path: Path, value: Any) -> None:
    """Write deterministic public evidence bytes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def digest(path: Path) -> str:
    """Hash the original file bytes without loading image layers into memory."""
    with path.open("rb") as stream:
        return "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()


def require_digest(value: Any) -> str:
    """Require an explicit SHA-256 identity."""
    if not isinstance(value, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", value):
        raise ValueError("Expected a SHA-256 digest")
    return value


def timestamp(value: Any) -> datetime:
    """Require a timezone-aware UTC observation time."""
    if not isinstance(value, str):
        raise ValueError("Expected an observation timestamp")
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None or result.utcoffset() != timedelta(0):
        raise ValueError("Observation time must be UTC")
    return result


def now() -> str:
    """Return an explicit UTC timestamp for durable evidence."""
    return datetime.now(UTC).isoformat()


def profiles() -> tuple[str, ...]:
    """Load the reviewed publication scope."""
    value = read(ROOT / "images/release-profiles.json")
    if (
        value["schemaVersion"] != 1
        or value["platform"] != "linux/amd64"
        or value["registryPrefix"] != PREFIX
    ):
        raise ValueError("Unsupported image release scope")
    names = value["profiles"]
    if (
        not isinstance(names, list)
        or not names
        or any(not isinstance(n, str) or not re.fullmatch(r"[a-z][a-z0-9-]*", n) for n in names)
        or len(set(names)) != len(names)
    ):
        raise ValueError("Invalid image profile catalogue")
    return tuple(names)


def version(value: Any) -> tuple[int, int, int]:
    """Accept stable image SemVer numbers at or above the initial 0.1.0 release."""
    if not isinstance(value, str) or not re.fullmatch(
        r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)", value
    ):
        raise ValueError("Expected a stable image SemVer")
    major, minor, patch = value.split(".")
    parsed = int(major), int(minor), int(patch)
    if parsed < (0, 1, 0):
        raise ValueError("Image release versions must be at least 0.1.0")
    return parsed


def validate_request(candidate: dict[str, Any]) -> None:
    """Require a reviewed profile, stable version and protected dispatch identity."""
    if candidate.get("profile") not in profiles():
        raise ValueError("Unrecognized release profile")
    version(candidate.get("version"))
    if not isinstance(candidate.get("sourceCommit"), str) or not re.fullmatch(
        r"[0-9a-f]{40}", candidate["sourceCommit"]
    ):
        raise ValueError("Expected a full source commit")
    if candidate.get("sourceRef") != "refs/heads/main":
        raise ValueError("Only protected main can publish images")
    if not isinstance(candidate.get("attemptId"), str) or not re.fullmatch(
        r"[1-9][0-9]*", candidate["attemptId"]
    ):
        raise ValueError("Expected the originating workflow run ID")


def validate_identity(candidate: dict[str, Any]) -> None:
    """Refuse unreviewed scope, mutable references and ambiguous source identities."""
    validate_request(candidate)
    for field in ("registryDigest", "assessedManifestDigest", "imageId"):
        require_digest(candidate.get(field))
    for field in OPTIONAL_IDENTITY_FIELDS:
        if field in candidate:
            if field == "bicepRoute":
                if candidate["profile"] not in {
                    "bicep",
                    "bicep-avm",
                    "bicep-docker-sbx",
                } or candidate[field] not in {"upstream", "source"}:
                    raise ValueError("Invalid Bicep acquisition route")
            else:
                require_digest(candidate[field])


def key(candidate: dict[str, Any]) -> str:
    """Name a permanently reserved profile/version pair."""
    validate_identity(candidate)
    return f"{candidate['profile']}/{candidate['version']}"


def empty_catalogue() -> dict[str, Any]:
    """Create the initial release history with no implied successful assessments."""
    return {"schemaVersion": 1, "releases": {}, "current": {}}


def validate_catalogue(value: Any) -> None:
    """Require complete release identities and consistent current/superseded pointers."""
    if (
        not isinstance(value, dict)
        or type(value.get("schemaVersion")) is not int
        or value["schemaVersion"] != 1
        or not isinstance(value.get("releases"), dict)
        or not isinstance(value.get("current"), dict)
    ):
        raise ValueError("Invalid release catalogue")
    completed_by_profile: dict[str, list[dict[str, Any]]] = {}
    for name, record in value["releases"].items():
        if not isinstance(record, dict) or key(record) != name:
            raise ValueError("Catalogue release key differs from its identity")
        created = timestamp(record.get("createdAt"))
        if "candidate" in record:
            saved = record["candidate"]
            if not isinstance(saved, dict) or any(
                saved.get(field) != record[field] for field in IDENTITY_FIELDS
            ):
                raise ValueError("Retained candidate differs from its catalogue identity")
            validate_identity(saved)
        if record.get("state") not in {"incomplete", "completed", "abandoned"}:
            raise ValueError("Invalid publication state")
        unexpected = record.get("unexpectedDigests", {})
        if not isinstance(unexpected, dict) or (unexpected and record["state"] == "completed"):
            raise ValueError("Unexpected public digests cannot belong to a completed release")
        for found, entry in unexpected.items():
            require_digest(found)
            if (
                not isinstance(entry, dict)
                or found == record["registryDigest"]
                or entry.get("digest") != found
            ):
                raise ValueError("Unexpected digest identity conflicts with its reservation")
            if timestamp(entry.get("discoveredAt")) < created:
                raise ValueError("Unexpected digest discovery predates reservation")
            unexpected_end(entry)
            for field in ("latestAttempt", "lastKnownVulnerable"):
                attempt = entry.get(field)
                if attempt is not None:
                    if (
                        not isinstance(attempt, dict)
                        or attempt.get("digest") != found
                        or attempt.get("outcome")
                        not in (
                            {"vulnerable"}
                            if field == "lastKnownVulnerable"
                            else {"running", "unavailable", "clean", "vulnerable"}
                        )
                    ):
                        raise ValueError(
                            "Unexpected digest assessment has invalid identity or outcome"
                        )
                    if timestamp(attempt.get("assessedAt")) < timestamp(entry["discoveredAt"]):
                        raise ValueError("Unexpected digest assessment predates discovery")
        discovery = record.get("registryDiscovery")
        if discovery is not None and (
            not isinstance(discovery, dict)
            or discovery.get("outcome") not in {"checked", "unavailable"}
            or timestamp(discovery.get("checkedAt")) < created
        ):
            raise ValueError("Invalid registry discovery attempt")
        if record.get("delivery") not in {"pending", "complete"}:
            raise ValueError("Invalid evidence delivery state")
        if record.get("publicExposure") not in {"unknown", "public", "absent"}:
            raise ValueError("Invalid registry exposure state")
        if record["state"] == "completed":
            completion_predicate(record)
            if timestamp(record["completedAt"]) < created:
                raise ValueError("Completion precedes reservation")
            completed_by_profile.setdefault(record["profile"], []).append(record)
        elif record["delivery"] != "pending" or any(
            field in record for field in ("completedAt", "supersededAt", "evidenceIndexSha256")
        ):
            raise ValueError("Uncompleted release claims completed evidence")
        if record["state"] == "abandoned":
            if (
                timestamp(record.get("abandonedAt")) < created
                or not isinstance(record.get("reason"), str)
                or not record["reason"].strip()
            ):
                raise ValueError("Invalid abandonment record")
        if record["publicExposure"] == "absent":
            proof = record.get("absenceProof", {})
            if (
                record["state"] != "abandoned"
                or not isinstance(proof, dict)
                or proof.get("digest") != record["registryDigest"]
                or proof.get("digestMissing") is not True
                or proof.get("versionTagMissing") is not True
                or timestamp(proof.get("checkedAt")) < timestamp(record["abandonedAt"])
            ):
                raise ValueError("Only confirmed absence can retire an abandoned public candidate")
        for field in ("latestAttempt", "lastKnownVulnerable"):
            attempt = record.get(field)
            if attempt is None:
                continue
            if not isinstance(attempt, dict) or attempt.get("digest") != record["registryDigest"]:
                raise ValueError("Assessment belongs to another digest")
            timestamp(attempt.get("assessedAt"))
            outcomes = (
                {"vulnerable"}
                if field == "lastKnownVulnerable"
                else {"clean", "vulnerable", "unavailable", "running"}
            )
            if attempt.get("outcome") not in outcomes:
                raise ValueError("Invalid assessment outcome")
    if set(value["current"]) != set(completed_by_profile):
        raise ValueError("Current pointers do not cover completed profiles")
    for profile, records in completed_by_profile.items():
        ordered = sorted(records, key=lambda r: version(r["version"]))
        latest = ordered[-1]
        if value["current"][profile] != key(latest) or "supersededAt" in latest:
            raise ValueError("Current pointer does not identify the newest completed release")
        for previous, following in zip(ordered, ordered[1:], strict=False):
            if previous.get("supersededAt") != following["completedAt"] or timestamp(
                previous["completedAt"]
            ) > timestamp(following["completedAt"]):
                raise ValueError("Inconsistent release supersession history")


def validate_transition(before: dict[str, Any], after: dict[str, Any]) -> None:
    """Prevent storage writes from deleting reservations or rewriting committed identities."""
    validate_catalogue(before)
    validate_catalogue(after)
    for name in after["releases"].keys() - before["releases"].keys():
        if after["releases"][name]["state"] != "incomplete":
            raise ValueError("New releases require a prior durable incomplete reservation")
    for name, old in before["releases"].items():
        new = after["releases"].get(name)
        if new is None or any(new.get(field) != old[field] for field in IDENTITY_FIELDS):
            raise ValueError("Release reservations and identities are permanent")
        permanent = ["createdAt"]
        if "candidate" in old:
            permanent.append("candidate")
        if old["state"] == "completed":
            permanent.extend(("state", "completedAt", "evidenceIndexSha256"))
        elif old["state"] == "abandoned":
            permanent.extend(("state", "abandonedAt", "reason"))
        if old["delivery"] == "complete":
            permanent.append("delivery")
        if "supersededAt" in old:
            permanent.append("supersededAt")
        if any(new.get(field) != old[field] for field in permanent):
            raise ValueError("Committed release history cannot be rewritten")
        for found, entry in old.get("unexpectedDigests", {}).items():
            replacement = new.get("unexpectedDigests", {}).get(found)
            if replacement is None or any(
                replacement.get(field) != entry[field] for field in ("digest", "discoveredAt")
            ):
                raise ValueError("Unexpected public digest history is permanent")
            for field in ("latestAttempt", "lastKnownVulnerable"):
                previous = entry.get(field)
                following = replacement.get(field)
                if previous and (
                    not following
                    or timestamp(following["assessedAt"]) < timestamp(previous["assessedAt"])
                ):
                    raise ValueError("Unexpected digest assessment history cannot be erased")
                if (
                    previous
                    and following
                    and timestamp(previous["assessedAt"]) == timestamp(following["assessedAt"])
                    and previous != following
                ):
                    raise ValueError(
                        "Conflicting unexpected digest assessments have the same timestamp"
                    )
        if old.get("latestAttempt") and (
            not new.get("latestAttempt")
            or timestamp(new["latestAttempt"]["assessedAt"])
            < timestamp(old["latestAttempt"]["assessedAt"])
        ):
            raise ValueError("Assessment history cannot move backwards")
        if (
            old.get("latestAttempt")
            and new.get("latestAttempt")
            and timestamp(new["latestAttempt"]["assessedAt"])
            == timestamp(old["latestAttempt"]["assessedAt"])
            and new["latestAttempt"] != old["latestAttempt"]
        ):
            raise ValueError("Conflicting assessments have the same timestamp")
        if old.get("lastKnownVulnerable") and (
            not new.get("lastKnownVulnerable")
            or timestamp(new["lastKnownVulnerable"]["assessedAt"])
            < timestamp(old["lastKnownVulnerable"]["assessedAt"])
        ):
            raise ValueError("Known vulnerability history cannot be erased")


def reservation_origin(record: dict[str, Any]) -> str:
    """Identify the workflow and source that own immutable candidate bytes."""
    return (
        f"Original run: https://github.com/{REPOSITORY}/actions/runs/{record['attemptId']}; "
        f"source: {record['sourceCommit']} ({record['sourceRef']})."
    )


def validate_eligibility(catalogue: dict[str, Any], request: dict[str, Any]) -> None:
    """Check catalogue-dependent rules without reserving a version or requiring built bytes."""
    validate_request(request)
    profile, requested = request["profile"], request["version"]
    label = f"{profile}:{requested}"
    existing = catalogue["releases"].get(f"{profile}/{requested}")
    current = catalogue["current"].get(profile)
    overtaken = current and version(requested) <= version(catalogue["releases"][current]["version"])
    if existing:
        origin = reservation_origin(existing)
        if existing.get("unexpectedDigests"):
            raise ValueError(
                f"{label}: Unexpected public bytes permanently retire the reserved version. "
                f"{origin} Investigate the unexpected registry digests and use an unused version "
                "for a replacement. Retrying this version cannot make it eligible."
            )
        if existing["state"] == "abandoned":
            raise ValueError(
                f"{label}: An abandoned version is permanently retired. {origin} "
                "Use an unused version for a replacement; this version cannot be resumed or rebuilt."
            )
        if existing["state"] == "incomplete" and overtaken:
            raise ValueError(
                f"{label}: Incomplete release was overtaken by completed {current}. {origin} "
                "Abandon this incomplete reservation through the protected release workflow. "
                "Use the current image, or an unused version newer than the current release."
            )
        if any(
            existing.get(field) != request[field]
            for field in ("sourceCommit", "sourceRef", "attemptId")
        ):
            if existing["state"] == "completed":
                raise ValueError(
                    f"{label}: This image version is already published; evidence delivery is "
                    f"{existing['delivery']}. {origin} A different run or source cannot overwrite it. "
                    "Use the existing image, or start a new dispatch with an unused version for an "
                    "updated image. For unfinished signing or evidence delivery, recover the "
                    "original run. Retrying this conflicting dispatch will not help."
                )
            raise ValueError(
                f"{label}: This version is reserved by an incomplete publication. {origin} "
                "Resume the original run with its retained candidate; do not rebuild this version. "
                "If that candidate cannot be recovered, abandon the reservation through the "
                "protected release workflow and start a new dispatch with an unused version. "
                "Retrying this conflicting dispatch will not help."
            )
        if existing["state"] == "completed":
            return
    if overtaken:
        raise ValueError(
            f"{label}: Requested version is not newer than completed {current}. "
            "Start a new dispatch with an unused version newer than the current release."
        )
    if (
        not current
        and not any(r["profile"] == profile for r in catalogue["releases"].values())
        and requested != "0.1.0"
    ):
        raise ValueError(
            f"{label}: The first reserved version must be 0.1.0. "
            "Start a new dispatch with version 0.1.0 for this profile."
        )


def reserve(catalogue: dict[str, Any], candidate: dict[str, Any], at: str) -> dict[str, Any]:
    """Reserve a version before registry writes; retries must retain every identity."""
    timestamp(at)
    result = copy.deepcopy(catalogue)
    name = key(candidate)
    validate_eligibility(catalogue, candidate)
    retained = {field: candidate[field] for field in IDENTITY_FIELDS}
    retained.update(
        {field: candidate[field] for field in OPTIONAL_IDENTITY_FIELDS if field in candidate}
    )
    existing = result["releases"].get(name)
    if existing:
        changed = [
            field for field in IDENTITY_FIELDS if existing.get(field) != candidate.get(field)
        ]
        if changed:
            raise ValueError(
                f"{name}: Retained candidate identity differs in {', '.join(changed)}. "
                f"{reservation_origin(existing)} Reuse the original retained OCI candidate; "
                "a rebuild requires a new dispatch and unused version."
            )
        if existing.get("candidate", retained) != retained:
            raise ValueError(
                f"{name}: Reserved preparation evidence cannot change. "
                f"{reservation_origin(existing)} Recover the original candidate and evidence; "
                "a rebuild requires a new dispatch and unused version."
            )
        if existing["state"] == "completed":
            return result
    if not existing:
        result["releases"][name] = {field: candidate[field] for field in IDENTITY_FIELDS} | {
            "state": "incomplete",
            "createdAt": at,
            "publicExposure": "unknown",
            "delivery": "pending",
            "candidate": retained,
        }
    return result


def complete(
    catalogue: dict[str, Any], candidate: dict[str, Any], evidence_hash: str, at: str
) -> dict[str, Any]:
    """Commit completion and supersession atomically before authorizing a signature."""
    require_digest(evidence_hash)
    result = reserve(catalogue, candidate, at)
    name = key(candidate)
    record = result["releases"][name]
    if record["state"] == "completed":
        if record["evidenceIndexSha256"] != evidence_hash:
            raise ValueError("Completed evidence is immutable")
        return result
    if name not in catalogue["releases"]:
        raise ValueError("Completion requires a prior durable reservation")
    previous = result["current"].get(candidate["profile"])
    if previous:
        result["releases"][previous]["supersededAt"] = at
    record.update(
        state="completed",
        completedAt=at,
        evidenceIndexSha256=evidence_hash,
        publicExposure="public",
    )
    result["current"][candidate["profile"]] = name
    return result


def completion_predicate(record: dict[str, Any]) -> dict[str, Any]:
    """Derive the signed statement only from a committed completion record."""
    validate_identity(record)
    if record.get("state") != "completed":
        raise ValueError("Only committed completion authorizes signing")
    require_digest(record.get("evidenceIndexSha256"))
    timestamp(record.get("completedAt"))
    return {"schemaVersion": 1, "state": "completed"} | {
        field: record[field]
        for field in (
            "profile",
            "version",
            "sourceCommit",
            "sourceRef",
            "registryDigest",
            "assessedManifestDigest",
            "evidenceIndexSha256",
        )
    }


def abandon(catalogue: dict[str, Any], name: str, reason: str, at: str) -> dict[str, Any]:
    """Retire an incomplete version without assuming its public image disappeared."""
    timestamp(at)
    if not reason.strip():
        raise ValueError("Abandonment requires a reason")
    result = copy.deepcopy(catalogue)
    record = result["releases"][name]
    if record["state"] == "completed":
        raise ValueError("Completion is irreversible")
    if record["state"] != "abandoned":
        record.update(state="abandoned", abandonedAt=at, reason=reason)
    return result


def unexpected_end(entry: dict[str, Any]) -> datetime | None:
    """Retire an unexpected digest only after explicit registry absence is recorded."""
    proof = entry.get("absenceProof")
    if proof is None:
        return None
    if (
        not isinstance(proof, dict)
        or proof.get("digest") != entry["digest"]
        or proof.get("digestMissing") is not True
        or timestamp(proof.get("checkedAt")) < timestamp(entry["discoveredAt"])
    ):
        raise ValueError("Invalid unexpected digest absence proof")
    return timestamp(proof["checkedAt"])


def monitoring_exceptions() -> frozenset[str]:
    """Only exact registry digests with a reviewed reason extend monitoring."""
    entries = read(ROOT / "docs/security/monitoring-exceptions.json")
    if not isinstance(entries, dict) or any(
        not isinstance(reason, str) or not reason.strip() for reason in entries.values()
    ):
        raise ValueError("Monitoring exceptions must map SHA-256 digests to nonempty reasons")
    return frozenset(require_digest(value) for value in entries)


def recorded_exceptions(catalogue: dict[str, Any], run_id: str, attempt: int) -> frozenset[str]:
    """Only the immutable snapshot for this attempt can establish the historical cutoff."""
    policy = catalogue.get("monitoringPolicy")
    if (
        not isinstance(policy, dict)
        or policy.get("monitorRunId") != run_id
        or type(policy.get("monitorRunAttempt")) is not int
        or policy["monitorRunAttempt"] != attempt
        or policy.get("supersededDays") != SUPERSEDED_DAYS
        or not isinstance(policy.get("exceptions"), list)
    ):
        raise ValueError("Monitoring policy unavailable for this workflow attempt")
    entries = policy["exceptions"]
    exceptions = frozenset(require_digest(value) for value in entries)
    completed = {
        r["registryDigest"] for r in catalogue["releases"].values() if r["state"] == "completed"
    }
    if unknown := exceptions - completed:
        raise ValueError(f"Unknown monitoring exception digests: {sorted(unknown)}")
    if len(exceptions) != len(entries):
        raise ValueError("Duplicate monitoring exception digest")
    return exceptions


def monitoring_end(record: dict[str, Any], exceptions: frozenset[str]) -> datetime | None:
    """Only superseded completed releases outside the exception list age out."""
    if record["state"] == "completed" and record.get("supersededAt"):
        if record["registryDigest"] in exceptions:
            return None
        return timestamp(record["supersededAt"]) + timedelta(days=SUPERSEDED_DAYS)
    if record["state"] == "abandoned" and record.get("publicExposure") == "absent":
        proof = record.get("absenceProof", {})
        if (
            proof.get("digest") == record["registryDigest"]
            and proof.get("digestMissing") is True
            and proof.get("versionTagMissing") is True
        ):
            ends = [unexpected_end(entry) for entry in record.get("unexpectedDigests", {}).values()]
            if all(end is not None for end in ends):
                return (
                    max(
                        timestamp(proof.get("checkedAt")), *(end for end in ends if end is not None)
                    )
                    if ends
                    else timestamp(proof.get("checkedAt"))
                )
    return None


def assessment_status(
    record: dict[str, Any], at: str, exceptions: frozenset[str] = frozenset()
) -> str:
    """Evaluate freshness on read, preserving failed attempts over older passing scans."""
    clock = timestamp(at)
    end = monitoring_end(record, exceptions)
    if end is not None and clock >= end:
        return "no-longer-monitored"
    attempt = record.get("latestAttempt")
    if not isinstance(attempt, dict) or attempt.get("digest") != record["registryDigest"]:
        return "unavailable"
    if attempt.get("outcome") == "vulnerable":
        return "vulnerable"
    if any(unexpected_end(entry) is None for entry in record.get("unexpectedDigests", {}).values()):
        return "unavailable"
    if record.get("registryDiscovery", {}).get("outcome") == "unavailable":
        return "unavailable"
    if attempt.get("outcome") != "clean":
        return "unavailable"
    age = clock - timestamp(attempt.get("assessedAt"))
    if age < timedelta(0):
        return "unavailable"
    decisions = attempt.get("notAffected", [])
    if not isinstance(decisions, list):
        return "unavailable"
    try:
        expiries = [timestamp(decision["expiresAt"]) for decision in decisions]
    except (KeyError, TypeError, ValueError):
        return "unavailable"
    return (
        "stale" if age >= timedelta(hours=48) or any(clock >= end for end in expiries) else "clean"
    )


def release_scope(catalogue: dict[str, Any], name: str) -> str:
    """Separate completed release history from current releases and unfinished publications."""
    record = catalogue["releases"][name]
    if record["state"] != "completed":
        return "publication"
    if catalogue["current"].get(record["profile"]) == name:
        return "current"
    if record.get("supersededAt"):
        return "historical"
    raise ValueError("Completed release has no current or historical scope")


def monitoring_health(
    catalogue: dict[str, Any], at: str, exceptions: frozenset[str] = frozenset()
) -> dict[str, Any]:
    """Keep historical findings visible without masking failed monitoring or publication delivery."""
    validate_catalogue(catalogue)
    groups: dict[str, dict[str, str]] = {"current": {}, "historical": {}, "publication": {}}
    problems = []
    for name, record in sorted(catalogue["releases"].items()):
        status = assessment_status(record, at, exceptions)
        if status == "no-longer-monitored":
            continue
        groups[release_scope(catalogue, name)][name] = (
            "incomplete" if status == "clean" and record["delivery"] != "complete" else status
        )
        attempt = record.get("latestAttempt", {})
        age = timestamp(at) - timestamp(attempt["assessedAt"]) if attempt else None
        if (
            status not in {"clean", "vulnerable"}
            or age is None
            or not timedelta(0) <= age < timedelta(hours=48)
            or record["delivery"] != "complete"
            or record.get("registryDiscovery", {}).get("outcome") == "unavailable"
        ):
            problems.append(name)
    return {
        **groups,
        "monitoringProblems": problems,
        "attention": bool(
            problems
            or groups["publication"]
            or any(status != "clean" for status in groups["current"].values())
        ),
    }


def observe(catalogue: dict[str, Any], name: str, assessment: dict[str, Any]) -> dict[str, Any]:
    """Append an assessment outcome without erasing previously known vulnerabilities."""
    at = timestamp(assessment.get("assessedAt"))
    if assessment.get("outcome") not in {"clean", "vulnerable", "unavailable", "running"}:
        raise ValueError("Unknown assessment outcome")
    result = copy.deepcopy(catalogue)
    record = result["releases"][name]
    if assessment.get("digest") != record["registryDigest"]:
        raise ValueError("Assessment belongs to another digest")
    previous = record.get("latestAttempt")
    if previous and at < timestamp(previous["assessedAt"]):
        raise ValueError("Assessment history cannot move backwards")
    record["latestAttempt"] = copy.deepcopy(assessment)
    if assessment["outcome"] == "vulnerable":
        record["lastKnownVulnerable"] = copy.deepcopy(assessment)
    return result


def release_scan_passes(assessment: dict[str, Any]) -> bool:
    """Apply the Critical publication threshold to a validated scan, retaining High warnings."""
    findings = assessment.get("findings")
    return (
        isinstance(findings, list)
        and assessment.get("outcome") == ("vulnerable" if findings else "clean")
        and all(isinstance(item, dict) and item.get("severity") == "High" for item in findings)
    )


def scan_result(
    report: dict[str, Any], image_id: str, at: str, *, sbom: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Require an identified Grype assessment with a valid database and no ignored matches."""
    require_digest(image_id)
    timestamp(at)
    source = report.get("source", {})
    if source.get("type") != "image" or source.get("target", {}).get("imageID") != image_id:
        raise ValueError("Vulnerability report identifies another image")
    descriptor = report.get("descriptor", {})
    metadata = descriptor.get("db")
    database = metadata.get("status") if isinstance(metadata, dict) else None
    if (
        not isinstance(database, dict)
        or database.get("valid") is not True
        or bool(database.get("error"))
        or not database.get("built")
        or not database.get("schemaVersion")
        or not database.get("from")
    ):
        raise ValueError("Vulnerability database is unavailable or invalid")
    if timestamp(database["built"]) > timestamp(at):
        raise ValueError("Vulnerability database is dated in the future")
    matches = report.get("matches")
    if not isinstance(matches, list) or report.get("ignoredMatches", []) != []:
        raise ValueError("Incomplete or filtered vulnerability report")
    high = []
    decisions = []
    for match in matches:
        vuln = match["vulnerability"]
        severity = vuln["severity"]
        if severity not in {"Negligible", "Low", "Medium", "High", "Critical", "Unknown"}:
            raise ValueError("Unknown vulnerability severity")
        if severity in {"High", "Critical"}:
            fix = vuln.get("fix") or {}
            state = fix.get("state", "unknown")
            if state not in {"fixed", "not-fixed", "wont-fix", "unknown"}:
                state = "unknown"
            versions = fix.get("versions") or []
            if not isinstance(versions, list) or any(not isinstance(v, str) for v in versions):
                raise ValueError("Invalid vulnerability fix versions")
            decision = not_affected(match, sbom, image_id, at)
            if decision is not None:
                decisions.append(decision)
                continue
            high.append(
                {
                    "id": vuln["id"],
                    "severity": severity,
                    "fix": {"state": state, "versions": sorted(set(versions))},
                }
            )
    return {
        "assessedAt": at,
        "outcome": "vulnerable" if high else "clean",
        "database": database,
        "findings": high,
        **({"notAffected": decisions} if decisions else {}),
    }
