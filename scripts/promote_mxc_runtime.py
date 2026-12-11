"""Promote pinned MXC bundles from a qualified Actions run to their immutable runtime release."""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import time
from pathlib import Path

from container_release import REPOSITORY, decode, digest
from container_release_assets import Evidence
from container_release_history import GitHub, encode, positive_id
from maf_sandbox_mxc import _setup

WORKFLOW = ".github/workflows/mxc-runtime-bundle.yml"
FIRST_BUILD = "48676789379"
FIRST_SOURCE = "ee6b85b65bfdece0aa90e04783423256ded70642"
TAG = _setup.RELEASE.rsplit("/", 1)[1]


def select_build(github: GitHub, run_id: str) -> str:
    """Identify a successful main build or the original pinned pre-merge build."""
    if not re.fullmatch(r"[1-9][0-9]*", run_id):
        raise ValueError("Expected a numeric build run ID")
    run = decode(github.request(f"repos/{REPOSITORY}/actions/runs/{run_id}"))
    source = run["head_sha"]
    original = run_id == FIRST_BUILD and source == FIRST_SOURCE and run["event"] == "push"
    main = run["head_branch"] == "main" and run["event"] == "workflow_dispatch"
    if (
        run["id"] != int(run_id)
        or run["path"] != WORKFLOW
        or run["head_repository"]["full_name"] != REPOSITORY
        or run["status"] != "completed"
        or run["conclusion"] != "success"
        or not re.fullmatch(r"[0-9a-f]{40}", source)
        or not (original or main)
    ):
        raise ValueError("Expected a successful MXC bundle build from this repository")
    return source


def archive_pins() -> dict[str, str]:
    """Use the archive SHA-256 values that the backend enforces during setup."""
    return {f"mxc-{platform}.zip": f"sha256:{pins[0]}" for platform, pins in _setup.PINS.items()}


def verify_archives(directory: Path) -> dict[str, str]:
    """Hash both inner ZIPs before making any changes to a release."""
    pins = archive_pins()
    for name, expected in pins.items():
        path = directory / name.removesuffix(".zip") / name
        if not path.is_file() or path.is_symlink() or digest(path) != expected:
            raise ValueError(f"Candidate differs from the backend pin for {name}")
    return pins


def check_inventory(github: GitHub, release_id: int, pins: dict[str, str]) -> None:
    """Require exactly the two uploaded assets after read-back and after freezing a draft."""
    assets = github.assets(release_id)
    if len(assets) != len(pins) or {a["name"]: a["digest"] for a in assets} != pins:
        raise ValueError("Incomplete runtime release inventory")


def promote(github: GitHub, run_id: str, source: str, directory: Path) -> None:
    """Resume a matching partial draft or verify an existing immutable release."""
    if select_build(github, run_id) != source:
        raise ValueError("Build source differs from the qualified candidate")
    pins = verify_archives(directory)
    tag_source = github.tag_commit(TAG)
    if tag_source is not None and tag_source != source:
        raise ValueError("Existing runtime tag identifies a different commit")
    endpoint = f"repos/{REPOSITORY}/releases"
    matches = [release for release in github.releases() if release["tag_name"] == TAG]
    if len(matches) > 1:
        raise ValueError("Ambiguous runtime release")
    if matches:
        release = matches[0]
    else:
        release = decode(
            github.request(
                endpoint,
                method="POST",
                payload=encode(
                    {
                        "tag_name": TAG,
                        "name": "MXC native runtime bundles",
                        "target_commitish": source,
                        "draft": True,
                        "make_latest": "false",
                        "body": (
                            f"Linux/KVM and Windows/WHP bundles from [build {run_id}]"
                            f"(https://github.com/{REPOSITORY}/actions/runs/{run_id})."
                        ),
                    }
                ),
            )
        )
    rid = positive_id(release["id"])
    if (
        release["target_commitish"] != source
        or release["tag_name"] != TAG
        or release["prerelease"]
        or (not release["draft"] and not release.get("immutable"))
    ):
        raise ValueError("Existing runtime release has a different identity or publication state")

    # Refuse unrelated or conflicting draft assets before uploading either ZIP. An identical
    # published release takes the same read-back path without any write.
    for asset in github.assets(rid):
        if asset["name"] not in pins or asset.get("digest") != pins[asset["name"]]:
            raise ValueError("Unexpected runtime release asset")
    evidence = Evidence(github)
    for name, expected in pins.items():
        evidence.retain(release, directory / name.removesuffix(".zip"), {name: expected})
    check_inventory(github, rid, pins)
    if release["draft"]:
        github.request(
            f"{endpoint}/{rid}",
            method="PATCH",
            payload=encode({"draft": False, "make_latest": "false"}),
        )
    published = decode(github.request(f"{endpoint}/{rid}"))
    if (
        published["draft"]
        or published["prerelease"]
        or published["target_commitish"] != source
        or published.get("immutable") is not True
        or published["tag_name"] != TAG
        or github.tag_commit(TAG) != source
    ):
        raise ValueError("Could not confirm immutable runtime publication")
    if release["draft"]:
        check_inventory(github, rid, pins)


async def verify_public(directory: Path) -> None:
    """Read both public URLs through the same anonymous HTTPS policy as a fresh installation."""
    directory.mkdir()
    for name, expected in archive_pins().items():
        target = directory / name
        await _setup._download(f"{_setup.RELEASE}/{name}", target, time.monotonic() + 600)
        if digest(target) != expected:
            raise ValueError(f"Public runtime download differs from the backend pin for {name}")


def main() -> None:
    """Run the read-only selection, protected promotion or anonymous public verification."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    select = commands.add_parser("select")
    select.add_argument("--run-id", default="")
    publish = commands.add_parser("promote")
    publish.add_argument("--run-id", required=True)
    publish.add_argument("--source", required=True)
    publish.add_argument("--directory", type=Path, required=True)
    verify = commands.add_parser("verify-public")
    verify.add_argument("--directory", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "verify-public":
        asyncio.run(verify_public(args.directory))
    elif args.command == "select":
        run_id = args.run_id or FIRST_BUILD
        source = select_build(GitHub(), run_id)
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as out:
            print(f"run_id={run_id}\nsource={source}", file=out)
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as summary:
            print(f"Promote `{TAG}` from build {run_id}, commit `{source}`.\n", file=summary)
            for name, expected in archive_pins().items():
                print(f"- `{name}` → `{expected}`", file=summary)
    else:
        promote(GitHub(), args.run_id, args.source, args.directory)


if __name__ == "__main__":
    main()
