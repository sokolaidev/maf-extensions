"""Select and authenticate the newest delivered sample image reachable from this checkout."""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from check_kind_release_images import git, revision
from container_release import PREFIX, ROOT, version, write
from container_release_history import GitHub, History
from image_release_needed import release_evidence


def select(catalogue: dict[str, Any], profile: str, commits: set[str]) -> dict[str, Any]:
    """Release order is numeric even when multiple images share a source commit."""
    eligible = (
        record
        for record in catalogue["releases"].values()
        if record["profile"] == profile
        and record["state"] == "completed"
        and record["delivery"] == "complete"
        and record["sourceCommit"] in commits
    )
    selected = max(eligible, key=lambda record: version(record["version"]), default=None)
    if selected is None:
        raise ValueError(f"No delivered {profile} release is reachable from this checkout")
    return selected


def resolve(profile: str, directory: Path) -> str:
    """Bind the policy and retained evidence to one snapshot before reporting a pull reference."""
    if git(ROOT, "rev-parse", "--is-shallow-repository") != "false":
        raise ValueError("Image selection requires full Git history (git fetch --unshallow)")
    head = revision(ROOT, "HEAD")
    commits = set(git(ROOT, "rev-list", head).splitlines())
    client = GitHub()
    snapshot = History(client).head()
    if snapshot is None:
        raise ValueError("No image catalogue is available")
    record = select(snapshot.catalogue, profile, commits)
    evidence = release_evidence(client, record, directory / "evidence")
    if revision(ROOT, "HEAD") != head:
        raise ValueError("Checkout changed during image selection")
    write(directory / "policy.json", record["candidate"])
    print(
        f"{profile} {record['version']} from {record['sourceCommit']} for {head}: {evidence}",
        file=sys.stderr,
    )
    return f"{PREFIX}/{profile}@{record['registryDigest']}"


def main() -> None:
    """Print only the pinned reference on stdout for shell and sample callers."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", choices=("bicep-avm", "graphviz"))
    parser.add_argument("--output", type=Path, help="New directory for policy.json and evidence/")
    args = parser.parse_args()
    try:
        if args.output:
            args.output.mkdir(parents=True, exist_ok=False)
            print(resolve(args.profile, args.output))
        else:
            with tempfile.TemporaryDirectory(prefix="branch-image-") as directory:
                print(resolve(args.profile, Path(directory)))
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Cannot verify branch image: {error}\n")


if __name__ == "__main__":
    main()
