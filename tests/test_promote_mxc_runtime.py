"""Verify the MXC promotion workflow without publishing a tag or release."""

from __future__ import annotations

import asyncio
import hashlib
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml
from maf_sandbox_mxc import _setup

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import promote_mxc_runtime as runtime  # noqa: E402
from container_release import decode  # noqa: E402
from container_release_history import GitHub, encode  # noqa: E402

pytestmark = pytest.mark.workflow
BUILD = {
    "id": int(runtime.FIRST_BUILD),
    "head_sha": runtime.FIRST_SOURCE,
    "head_branch": "antsok-mxc-3339-build",
    "event": "push",
    "path": runtime.WORKFLOW,
    "head_repository": {"full_name": runtime.REPOSITORY},
    "status": "completed",
    "conclusion": "success",
}


@pytest.mark.parametrize(
    "change",
    [
        {"id": 42},
        {"conclusion": "failure"},
        {"head_sha": "f" * 40},
        {"path": ".github/workflows/other.yml"},
        {"head_repository": {"full_name": "other/repo"}},
        {"status": "in_progress"},
    ],
)
def test_candidate_provenance(change):
    github = Mock(spec=GitHub)
    github.request.return_value = encode(BUILD | change)
    with pytest.raises(ValueError, match="successful MXC bundle build"):
        runtime.select_build(github, runtime.FIRST_BUILD)


def test_main_build_is_eligible():
    github = Mock(spec=GitHub)
    github.request.return_value = encode(
        BUILD
        | {"id": 42, "head_branch": "main", "event": "workflow_dispatch", "head_sha": "a" * 40}
    )
    assert runtime.select_build(github, "42") == "a" * 40


@pytest.fixture
def candidate(tmp_path, monkeypatch):
    pins = {}
    for platform in _setup.PINS:
        name = f"mxc-{platform}"
        directory = tmp_path / name
        directory.mkdir()
        data = platform.encode()
        (directory / f"{name}.zip").write_bytes(data)
        pins[platform] = (hashlib.sha256(data).hexdigest(), "unused")
    monkeypatch.setattr(_setup, "PINS", pins)
    return tmp_path


class Release(GitHub):
    def __init__(self):
        self.release = None
        self.entries = {}
        self.source = None
        self.writes = []

    def request(self, endpoint, *, method="GET", payload=None, **kwargs):
        if method == "GET":
            if "/actions/runs/" in endpoint:
                return encode(BUILD)
            return encode(self.release)
        self.writes.append(method)
        if method == "POST" and isinstance(payload, Path):
            content = payload.read_bytes()
            self.entries[payload.name] = (len(self.entries) + 1, content)
        elif method == "POST":
            assert isinstance(payload, bytes)
            self.release = decode(payload) | {"id": 1, "prerelease": False}
        else:
            assert method == "PATCH" and self.release is not None
            assert isinstance(payload, bytes)
            self.release.update(decode(payload), immutable=True)
            self.source = self.release["target_commitish"]
        return encode(self.release)

    def releases(self):
        return [self.release] if self.release else []

    def tag_commit(self, tag):
        assert tag == runtime.TAG
        return self.source

    def assets(self, release_id):
        return [
            {
                "id": aid,
                "name": name,
                "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
                "state": "uploaded",
                "size": len(data),
            }
            for name, (aid, data) in self.entries.items()
        ]

    def download_file(self, asset_id, destination):
        data = next(data for aid, data in self.entries.values() if aid == asset_id)
        destination.write_bytes(data)


def publish(github, candidate):
    runtime.promote(github, runtime.FIRST_BUILD, runtime.FIRST_SOURCE, candidate)


def test_publish_resume_and_recheck(candidate):
    github = Release()
    publish(github, candidate)
    assert github.writes == ["POST", "POST", "POST", "PATCH"]
    assert github.release is not None
    assert github.release["make_latest"] == "false"
    github.writes.clear()
    publish(github, candidate)
    assert github.writes == []
    github.release.update(draft=True, immutable=False)
    github.entries.pop("mxc-windows-x86_64.zip")
    publish(github, candidate)
    assert github.writes == ["POST", "PATCH"]


def test_rejects_bad_bytes_and_wrong_existing_tag_before_writing(candidate):
    github = Release()
    github.source = "b" * 40
    with pytest.raises(ValueError, match="different commit"):
        publish(github, candidate)
    github.source = None
    next(candidate.rglob("*.zip")).write_bytes(b"changed")
    with pytest.raises(ValueError, match="backend pin"):
        publish(github, candidate)
    assert not github.writes


def test_refuses_unexpected_draft_inventory(candidate):
    github = Release()
    publish(github, candidate)
    assert github.release is not None
    github.release["draft"] = True
    github.entries["other"] = (3, b"unrelated")
    github.writes.clear()
    with pytest.raises(ValueError, match="Unexpected runtime release asset"):
        publish(github, candidate)
    assert not github.writes


@pytest.mark.parametrize("corrupt", [False, True])
def test_anonymous_verification_uses_the_consumer_urls_and_pins(candidate, monkeypatch, corrupt):
    requested = []

    async def download(url, target, deadline):
        requested.append(url)
        original = candidate / target.stem / target.name
        target.write_bytes(b"changed" if corrupt else original.read_bytes())

    monkeypatch.setattr(_setup, "_download", download)
    verify = runtime.verify_public(candidate / "public")
    if corrupt:
        with pytest.raises(ValueError, match="Public runtime download differs"):
            asyncio.run(verify)
    else:
        asyncio.run(verify)
        assert requested == [f"{_setup.RELEASE}/{name}" for name in runtime.archive_pins()]


def test_workflow_requires_both_native_platforms_before_promotion():
    workflow = yaml.safe_load((ROOT / runtime.WORKFLOW).read_text("utf-8"))
    triggers = workflow.get("on", workflow.get(True))
    assert set(triggers) == {"workflow_dispatch"}
    assert triggers["workflow_dispatch"]["inputs"]["promote"]["default"] is False
    jobs = workflow["jobs"]
    assert jobs["native"]["needs"] == "select"
    matrix = jobs["native"]["strategy"]["matrix"]
    assert set(matrix["platform"]) == _setup.PINS.keys()
    assert set(matrix["check"]) == {"installed-wheel", "model-sample"}
    assert {row["platform"] for row in matrix["include"]} == set(matrix["platform"])
    conditions = {step["if"] for step in jobs["native"]["steps"] if "if" in step}
    assert {"matrix.check == 'installed-wheel'", "matrix.check == 'model-sample'"} <= conditions
    promote = jobs["promote"]
    assert set(promote["needs"]) == {"select", "native"}
    assert "refs/heads/main" in promote["if"]
    assert "inputs.promote" in promote["if"]
    assert promote["environment"]["name"] == "container-release"
    assert promote["concurrency"] == {
        "group": "mxc-native-runtime-promotion",
        "queue": "max",
        "cancel-in-progress": False,
    }
    for job in ("native", "select"):
        assert jobs[job]["permissions"]["contents"] == "read"
