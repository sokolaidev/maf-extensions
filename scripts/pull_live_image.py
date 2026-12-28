"""Pull an authenticated published image compatible with the live sample's committed consumer."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import python_nonroot
from check_kind_release_images import KIND_IMAGES, compatibility, qualified, revision
from container_release import PREFIX
from container_release_history import GitHub, History
from image_release_needed import release_evidence
from verify_container_release import pull_image

PROFILE_ENV = {
    "drawio-export": "DRAWIO_EXPORT_IMAGE",
    "shell": "SHELL_SANDBOX_IMAGE",
    "terraform-random": "TERRAFORM_SANDBOX_IMAGE",
    "opentofu-random": "OPENTOFU_SANDBOX_IMAGE",
}
ACAS_PROFILE_ENV = {
    "python-nonroot": "ACAS_SANDBOX_NONROOT_IMAGE",
    "azure-diagrams": "MAF_ACAS_DIAGRAM_IMAGE",
    "bicep": "BICEP_SANDBOX_IMAGE",
    "drawio": "DRAWIO_SANDBOX_IMAGE",
    "shell": "MAF_SHELL_ACAS_IMAGE",
    "terraform-random": PROFILE_ENV["terraform-random"],
    "opentofu-random": PROFILE_ENV["opentofu-random"],
}
PROFILE_PACKAGE = {
    profile: package
    for package, profiles in KIND_IMAGES.items()
    for profile in profiles
    if profile in PROFILE_ENV or profile in ACAS_PROFILE_ENV
}


def resolve(root: Path, head: str, profile: str) -> dict[str, Any]:
    """Authenticate current release evidence without substituting SDK compatibility for a live test."""
    client = GitHub()
    history = History(client)
    snapshot = history.head()
    if snapshot is None:
        raise ValueError("No completed image catalogue is available")
    name = snapshot.catalogue["current"].get(profile)
    if name is None:
        raise ValueError(f"No completed {profile} image; publish and qualify it first")
    record = snapshot.catalogue["releases"][name]
    if record["profile"] != profile:
        raise ValueError("Current catalogue entry identifies another profile")
    # The conformance fixture has no kind package. Its consumer is the live backend probe.
    consumer_evidence = (
        []
        if profile == "python-nonroot"
        else compatibility(root, head, PROFILE_PACKAGE[profile], profile, record)
    )
    with tempfile.TemporaryDirectory(prefix="live-image-") as temporary:
        directory = Path(temporary)
        evidence = release_evidence(client, record, directory)
        runtime = qualified(directory, record["candidate"])
        if profile == "python-nonroot":
            python_nonroot.validate(runtime.get("pythonNonroot", {}))
        manifest_size = (directory / "manifest.json").stat().st_size
    latest = history.head()
    if latest is None or latest.catalogue["current"].get(profile) != name:
        raise ValueError(f"Current {profile} image changed during verification; retry")
    return {
        "profile": profile,
        "image": f"{PREFIX}/{profile}@{record['registryDigest']}",
        "imageId": record["candidate"]["imageId"],
        "registryDigest": record["registryDigest"],
        "manifestSize": manifest_size,
        "sourceCommit": record["sourceCommit"],
        "sampleCommit": head,
        "evidence": evidence,
        "consumerQualification": consumer_evidence,
    }


def main() -> None:
    """Compare an ACAS pin or export an authenticated image after a successful Docker pull."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--profile", choices=PROFILE_ENV.keys() | ACAS_PROFILE_ENV.keys(), required=True
    )
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--check-acas", action="store_true")
    args = parser.parse_args()
    variables = ACAS_PROFILE_ENV if args.check_acas else PROFILE_ENV
    if args.profile not in variables:
        parser.error("Unsupported image profile for this target")
    try:
        selected = resolve(args.root, revision(args.root, args.head), args.profile)
        print(json.dumps(selected, indent=2), flush=True)
        if args.check_acas:
            variable = variables[args.profile]
            if os.environ.get(variable) != selected["image"]:
                raise ValueError(
                    f"{variable} is stale. Run Publish ACAS image for {args.profile} on main."
                )
            return
        pull_image(selected, selected["manifestSize"])
        if environment := os.environ.get("GITHUB_ENV"):
            with Path(environment).open("a", encoding="utf-8") as stream:
                stream.write(f"{PROFILE_ENV[args.profile]}={selected['image']}\n")
        if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
            with Path(summary).open("a", encoding="utf-8") as stream:
                stream.write(f"\n```json\n{json.dumps(selected, indent=2)}\n```\n")
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as error:
        message = (
            str(error) if isinstance(error, ValueError) else "Image evidence or pull unavailable"
        )
        parser.exit(1, f"Published live image unavailable: {message}\n")


if __name__ == "__main__":
    main()
