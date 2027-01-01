"""Build a pinned OpenClaw revision in a fresh Linux checkout."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
from pathlib import Path

FORK = ("https://github.com/antsok/openclaw.git", "2026.12.21")
UPSTREAM = ("https://github.com/openclaw/openclaw.git", "2026.12.23")
REVISIONS = {
    "parent": "9e3104fe861e0a374e7ed9bad16d0b3cc154a814",
    "fix": "e77710fa2b354b4de4800f6a6d7182ab7594cfab",
    "main": "97c8b45fb861365521c84ca8cc59f3d0f9ef1ba6",
    "early": "5ec0be8a5f1913b581296b6226f13a8f2264bc81",
    "both": "3f108e1f0c6cbbf596f4545dd16044f9e32231e4",
    "ping": "a5c3d1e900de45ca6b9caa5e5a70b4f5afa04e0a",
}


def source(selection: str) -> tuple[str, str]:
    return UPSTREAM if selection in {"main", "ping"} else FORK


def git(root: Path, *args: str) -> str:
    """Inspect only the fresh checkout used for this experiment."""
    return subprocess.check_output(["git", "-C", str(root), *args], text=True, timeout=90).strip()


def identity(root: Path, selection: str) -> dict[str, str]:
    """Bind the clean checkout to the generated launcher and loaded JavaScript."""
    revision = REVISIONS[selection]
    repository, version = source(selection)
    if (
        git(root, "remote", "get-url", "origin") != repository
        or git(root, "rev-parse", "HEAD") != revision
        or git(root, "status", "--porcelain", "--untracked-files=no")
    ):
        raise ValueError("Unexpected OpenClaw source")
    package = json.loads((root / "package.json").read_text(encoding="utf-8"))
    dist = root / "dist"
    info = json.loads((dist / "build-info.json").read_text(encoding="utf-8"))
    if (
        package.get("name") != "openclaw"
        or package.get("version") != version
        or info.get("version") != version
        or info.get("commit") != revision
        or not (dist / "entry.js").is_file()
    ):
        raise ValueError("Unexpected OpenClaw build")
    digest = hashlib.sha256()
    files = [root / "openclaw.mjs", root / "pnpm-lock.yaml", dist / "build-info.json"]
    files.extend(sorted(p for p in dist.rglob("*") if p.suffix in {".js", ".mjs", ".cjs"}))
    for path in files:
        digest.update(path.relative_to(root).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return {
        "repository": repository,
        "commit": revision,
        "version": version,
        "build_sha256": digest.hexdigest(),
    }


def verified(root: Path, selection: str) -> dict[str, str]:
    """Refuse a stale build or a different selection before dispatch and during collection."""
    result = identity(root, selection)
    if (root / ".git/openclaw.sha256").read_text(encoding="ascii") != result["build_sha256"]:
        raise ValueError("OpenClaw build changed after preparation")
    return result


def build(root: Path, selection: str) -> None:
    """Never reuse an existing install or its ignored build outputs."""
    root.mkdir(mode=0o700)
    git(root, "init", "--quiet")
    git(root, "remote", "add", "origin", source(selection)[0])
    git(root, "fetch", "--depth=1", "--no-tags", "origin", REVISIONS[selection])
    git(root, "checkout", "--quiet", "--detach", REVISIONS[selection])
    tools = root / ".git/tools"
    env = {"HOME": str(root / ".git/home"), "PATH": os.environ["PATH"], "CI": "true"}
    subprocess.run(
        [
            "npm",
            "install",
            "--prefix",
            str(tools),
            "--ignore-scripts",
            "--no-audit",
            "--no-fund",
            "corepack@0.37.0",
        ],
        cwd=root,
        env=env,
        timeout=120,
        check=True,
    )
    env["PATH"] = str(tools / "node_modules/.bin") + os.pathsep + env["PATH"]
    subprocess.run(
        ["corepack", "enable", "--install-directory", str(tools / "node_modules/.bin"), "pnpm"],
        cwd=root,
        env=env,
        timeout=120,
        check=True,
    )
    for args in (["install", "--frozen-lockfile"], ["build:runtime"]):
        subprocess.run(["pnpm", *args], cwd=root, env=env, timeout=1200, check=True)
    result = identity(root, selection)
    (root / ".git/openclaw.sha256").write_text(result["build_sha256"], encoding="ascii")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("build", "verify"))
    parser.add_argument("selection", choices=REVISIONS)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    directory = args.directory.resolve()
    if args.action == "build":
        build(directory, args.selection)
    print(json.dumps(verified(directory, args.selection)))
