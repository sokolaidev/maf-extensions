"""Restore Go remediation inputs from failed protected image preparations."""

from __future__ import annotations

import hashlib
import io
import re
import zipfile
from datetime import timedelta
from pathlib import Path
from typing import Any

from container_release import REPOSITORY, decode, now, timestamp, validate_identity, write
from container_release_history import MAX_BYTES, GitHub, positive_id
from image_release_needed import action_listing, changed_inputs, run_artifacts
from image_security_evidence import PROVIDER_MANIFESTS
from plan_go_remediation import PROXY, evidence

WORKFLOW = "container-image-release.yml"
MEMBERS = {"manifest.json", "candidate.json", "assessment.json", "sbom.syft.json", "grype.json"}


def release_runs(client: GitHub, *triggers: str) -> dict[str, dict[str, Any]]:
    """Keep the newest dispatch for each profile, including a newly retried older run."""
    requested = set(filter(None, triggers))
    if any(not re.fullmatch(r"[1-9][0-9]*", trigger) for trigger in requested):
        raise ValueError("Invalid candidate release run")
    endpoint = f"repos/{REPOSITORY}/actions/workflows/{WORKFLOW}/runs"
    # Creation-time filters miss old reruns and cap GitHub searches at 1,000 runs.
    runs = action_listing(client, endpoint, "workflow_runs")
    if not requested.issubset(str(run["id"]) for run in runs):
        raise ValueError("Requested run is missing from release workflow history")
    latest: dict[str, dict[str, Any]] = {}
    for run in sorted(runs, key=lambda row: (row["run_number"], row["run_attempt"])):
        if (
            run.get("event") != "workflow_dispatch"
            or run.get("path") != f".github/workflows/{WORKFLOW}"
            or run.get("head_branch") != "main"
            or (run.get("head_repository") or {}).get("full_name") != REPOSITORY
        ):
            continue
        title = re.fullmatch(r"Publish ([a-z0-9-]+):([0-9.]+) to public GHCR", run["display_title"])
        if title and (title[1] in PROVIDER_MANIFESTS or title[1] == PROXY):
            latest[title[1]] = run
    return latest


def candidate_artifact(client: GitHub, run: dict[str, Any]) -> dict[str, Any] | None:
    """Select the unique retained report for this attempt of the release workflow."""
    run_id, attempt = positive_id(run["id"]), positive_id(run["run_attempt"])
    name = f"failed-preparation-{run_id}-{attempt}"
    assets = [a for a in run_artifacts(client, str(run_id)) if a["name"] == name]
    if not assets:
        return None
    if len(assets) != 1 or assets[0]["expired"] or assets[0]["workflow_run"]["id"] != run_id:
        raise ValueError("Ambiguous, expired or mismatched failed preparation artifact")
    return assets[0]


def restore_candidate(
    client: GitHub, root: Path, source: str, parent: Path, profile: str, run: dict[str, Any]
) -> tuple[Path, dict[str, Any]] | None:
    """Admit only a completed vulnerability assessment for an unchanged image recipe."""
    if run["status"] != "completed" or run["conclusion"] != "failure":
        return None
    if timestamp(run["updated_at"]) < timestamp(now()) - timedelta(hours=48):
        return None
    revision = run["head_sha"]
    if any(
        not path.startswith("images/release-requests/")
        for path in changed_inputs(root, revision, source, profile)
    ):
        return None
    artifact = candidate_artifact(client, run)
    if artifact is None:
        return None
    if not 0 < artifact["size_in_bytes"] <= MAX_BYTES:
        raise ValueError("Invalid failed preparation archive size")
    raw = client.request(f"repos/{REPOSITORY}/actions/artifacts/{positive_id(artifact['id'])}/zip")
    if "sha256:" + hashlib.sha256(raw).hexdigest() != artifact["digest"]:
        raise ValueError("Failed preparation archive digest mismatch")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        names = archive.namelist()
        if "assessment.json" not in names:
            return None
        if any(
            names.count(name) != 1 or archive.getinfo(name).file_size > 256 * 1024**2
            for name in MEMBERS
        ):
            raise ValueError("Invalid failed preparation evidence members")
        candidate = decode(archive.read("candidate.json"))
        validate_identity(candidate)
        manifest = archive.read("manifest.json")
        if (
            candidate["profile"] != profile
            or run["display_title"] != f"Publish {profile}:{candidate['version']} to public GHCR"
            or candidate["attemptId"] != str(run["id"])
            or candidate["sourceCommit"] != revision
            or candidate["registryDigest"] != "sha256:" + hashlib.sha256(manifest).hexdigest()
            or candidate["imageId"] != decode(manifest)["config"]["digest"]
        ):
            raise ValueError("Failed candidate differs from the release run or OCI manifest")
        assessment = decode(archive.read("assessment.json"))
        if not any(row["severity"] == "Critical" for row in assessment["findings"]):
            return None
        age = timestamp(now()) - timestamp(assessment["assessedAt"])
        if not timedelta(0) <= age < timedelta(hours=48):
            return None
        path = parent / f"failed-{run['id']}-{run['run_attempt']}"
        path.mkdir()
        for name in ("sbom.syft.json", "grype.json"):
            (path / name).write_bytes(archive.read(name))
    write(
        path / "observation.json",
        {
            "candidate": candidate,
            "assessment": assessment | {"digest": candidate["registryDigest"]},
        },
    )
    evidence(path)
    return path, {
        "profile": profile,
        "run": run["id"],
        "attempt": run["run_attempt"],
        "source": revision,
        "artifact": artifact["id"],
        "digest": artifact["digest"],
        "assessedAt": assessment["assessedAt"],
    }
