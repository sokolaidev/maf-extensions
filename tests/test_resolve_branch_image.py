"""Published sample pins follow the checkout and authenticate the selected release."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import resolve_branch_image as branch  # noqa: E402


def release(version, source, digest, **overrides):
    candidate = {
        "profile": "bicep-avm",
        "version": version,
        "sourceCommit": source,
        "registryDigest": "sha256:" + digest * 64,
    }
    return {
        **candidate,
        "candidate": candidate,
        "state": "completed",
        "delivery": "complete",
        **overrides,
    }


def test_branch_advances_only_to_a_verified_reachable_release(monkeypatch, tmp_path):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-q")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test")
    git("commit", "--allow-empty", "-m", "base")
    base = git("rev-parse", "HEAD")
    git("commit", "--allow-empty", "-m", "later")
    later = git("rev-parse", "HEAD")
    git("checkout", "--detach", base)
    git("commit", "--allow-empty", "-m", "branch")
    records = {
        "shared": release("0.1.9", base, "a"),
        "newer": release("0.1.10", later, "b"),
        "pending": release("0.1.11", base, "c", delivery="pending"),
        "partial": release("0.1.12", base, "d", state="incomplete"),
        "other": release("0.1.13", base, "e", profile="graphviz"),
    }
    snapshot = SimpleNamespace(catalogue={"releases": records})
    monkeypatch.setattr(branch, "ROOT", tmp_path)
    monkeypatch.setattr(branch, "History", lambda _: SimpleNamespace(head=lambda: snapshot))
    verified = []

    def verify(client, record, directory):
        verified.append((record, directory))
        return "verified"

    monkeypatch.setattr(branch, "release_evidence", verify)
    for name in ("shared", "newer"):
        directory = tmp_path / name
        record = records[name]
        assert (
            branch.resolve("bicep-avm", directory)
            == f"{branch.PREFIX}/bicep-avm@{record['registryDigest']}"
        )
        assert verified[-1] == (record, directory / "evidence")
        assert json.loads((directory / "policy.json").read_text()) == record["candidate"]
        if name == "shared":
            git("checkout", "--detach", later)

    def rejected(*args):
        raise ValueError("unverified evidence")

    monkeypatch.setattr(branch, "release_evidence", rejected)
    with pytest.raises(ValueError, match="unverified evidence"):
        branch.resolve("bicep-avm", tmp_path / "failed")
    assert not (tmp_path / "failed/policy.json").exists()


def test_no_fallback_to_another_branch_or_shallow_history(monkeypatch, tmp_path):
    with pytest.raises(ValueError, match="No delivered"):
        branch.select({"releases": {"foreign": release("0.1.0", "a", "a")}}, "bicep-avm", {"b"})
    monkeypatch.setattr(branch, "git", lambda *args: "true")
    with pytest.raises(ValueError, match="full Git history"):
        branch.resolve("graphviz", tmp_path)
