"""Prepare a reviewable request to release a qualified rebuild of a published image."""

from __future__ import annotations

from typing import Any

from container_release import REPOSITORY, version
from container_release_history import encode
from report_stuck_releases import as_code
from select_image_security import PROFILES


def destination(profile: str, published: str) -> tuple[str, str]:
    """One PR and one reviewed request per published image version."""
    if profile not in PROFILES:
        raise ValueError("Unknown replacement image profile")
    version(published)
    return (
        f"bot/replacement-image/{profile}/{published}",
        f"images/release-requests/{profile}/{published}.json",
    )


def proposal(request: dict[str, Any], catalogue: dict[str, Any]) -> dict[str, Any]:
    """Propose the first unused patch above the release that was assessed."""
    profile, published = request["profile"], request["publishedVersion"]
    major, minor, patch = version(published)
    while True:
        patch += 1
        target = f"{major}.{minor}.{patch}"
        if f"{profile}/{target}" not in catalogue["releases"]:
            break
    return {
        key: request[key]
        for key in ("profile", "publishedVersion", "publishedDigest", "bicepRoute", "fixes")
    } | {"version": target}


def files(request: dict[str, Any]) -> dict[str, bytes]:
    """Bind the release inputs to their single reviewable file."""
    _, path = destination(request["profile"], request["publishedVersion"])
    return {path: encode(request)}


def summary(report: dict[str, Any], evidence_url: str) -> str:
    """Give reviewers the verified fixes, remaining findings and release inputs."""
    request = report["request"]
    profile, target = request["profile"], request["version"]
    fixes = "\n".join(
        f"- {as_code(row['id'])} ({as_code(row['severity'])}) in {as_code(row['component'])}"
        for row in request["fixes"]
    )
    return (
        f"## Summary\n\nRequest `{profile}:{target}` to replace `{request['publishedVersion']}` "
        f"at `{request['publishedDigest']}`. The qualified rebuild remediates these findings.\n\n"
        f"{fixes}\n\n## Verification\n\nRebuilt `{report['source']}` and checked the runtime, "
        f"inventory and scan of `{report['imageId']}`. The scan retains "
        f"{report['residual']['High']} High and {report['residual']['Critical']} Critical matches. "
        f"[Qualification evidence]({evidence_url}).\n\n"
        f"After review, run [the protected image release workflow]"
        f"(https://github.com/{REPOSITORY}/actions/workflows/container-image-release.yml) "
        f"on `main` with profile `{profile}`, version `{target}` and route "
        f"`{request['bicepRoute']}`. Publication requires fresh qualification and approval.\n\n"
    )
