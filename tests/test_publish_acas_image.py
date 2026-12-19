"""Only an imported, qualified and current digest can enter live-verify."""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import publish_acas_image as publish  # noqa: E402
import pull_live_image as images  # noqa: E402

pytestmark = pytest.mark.workflow
PROFILE = "opentofu-random"
DIGEST = "sha256:" + "a" * 64
IMAGE = f"{publish.PREFIX}/{PROFILE}@{DIGEST}"
WORKFLOWS = ROOT / ".github/workflows"


def test_publication_requires_delivery_and_isolates_the_environment_writer():
    release = yaml.safe_load((WORKFLOWS / "container-image-release.yml").read_text())
    job = release["jobs"]["publish-acas"]
    assert job["needs"] == ["reserve", "deliver"]
    for clause in (
        "!cancelled()",
        "inputs.operation == 'release'",
        "needs.reserve.result == 'success'",
        "(needs.deliver.result == 'success' || needs.reserve.outputs.delivered == 'true')",
    ):
        assert clause in job["if"]
    assert job["with"] == {"profile": "${{ inputs.profile }}", "version": "${{ inputs.version }}"}
    workflow = yaml.safe_load((WORKFLOWS / "publish-acas-image.yml").read_text())
    triggers = workflow.get("on", workflow.get(True))
    assert set(triggers) == {"workflow_dispatch", "workflow_call"}
    assert set(triggers["workflow_dispatch"]["inputs"]["profile"]["options"]) == set(
        publish.PROFILES
    )
    assert all(f'"{profile}"' in job["if"] for profile in publish.PROFILES)
    assert workflow["concurrency"]["cancel-in-progress"] is False
    qualify, promote = (workflow["jobs"][key] for key in ("qualify", "promote"))
    assert "github.ref == 'refs/heads/main'" in qualify["if"]
    assert qualify["environment"] == promote["environment"] == "live-verify"
    assert (
        qualify["permissions"]
        == job["permissions"]
        == {"contents": "read", "attestations": "read", "id-token": "write"}
    )
    assert qualify["steps"][0]["with"]["fetch-depth"] == 0
    assert promote["needs"] == "qualify" and "if" not in promote and promote["permissions"] == {}
    mint, write = promote["steps"]
    assert mint["with"]["client-id"] == "${{ secrets.ACAS_PUBLISH_APP_CLIENT_ID }}"
    assert mint["with"]["private-key"] == "${{ secrets.ACAS_PUBLISH_APP_PRIVATE_KEY }}"
    assert mint["with"]["permission-environments"] == "write"
    assert mint["with"]["repositories"] == "maf-extensions"
    assert "CONTAINER_RELEASE" not in str(workflow)
    assert write["env"]["GH_TOKEN"] == "${{ steps.publisher.outputs.token }}"
    run = write["run"]
    assert run.index('== "$PREVIOUS"') < run.index("--method PATCH") < run.rindex("--jq .value")


@pytest.mark.skipif(sys.platform != "linux", reason="production Bash integration runs on Linux")
@pytest.mark.parametrize("case", ["changed", "same", "race", "readback", "misrouted", "tag"])
def test_promotion_only_writes_verified_image(tmp_path, case):
    workflow = yaml.safe_load((WORKFLOWS / "publish-acas-image.yml").read_text())
    run = workflow["jobs"]["promote"]["steps"][-1]["run"]
    stub = """
    gh() {
        [[ "$1" == api && "$2" == repos/sokolaidev/maf-extensions/environments/live-verify/variables/OPENTOFU_SANDBOX_IMAGE ]] || exit 2
        if [[ "$3" == --jq ]]; then
            cat current
        else
            [[ "$4" == PATCH && "$6" == "name=$VARIABLE" && "$8" == "value=$IMAGE" ]] || exit 3
            echo PATCH >> writes
            if [[ "$CASE" != readback ]]; then echo "$IMAGE" > current; fi
        fi
    }
    """
    current = {"same": IMAGE, "race": "another"}.get(case, "previous")
    (tmp_path / "current").write_text(current)
    result = subprocess.run(
        ["bash", "--noprofile", "--norc", "-c", stub + run],
        cwd=tmp_path,
        env=os.environ
        | {
            "CASE": case,
            "GITHUB_REPOSITORY": "sokolaidev/maf-extensions",
            "GITHUB_STEP_SUMMARY": "summary",
            "PREVIOUS": "previous",
            "PROFILE": PROFILE,
            "IMAGE": IMAGE
            if case != "tag"
            else "ghcr.io/sokolaidev/maf-extensions/opentofu-random:latest",
            "VARIABLE": "TERRAFORM_SANDBOX_IMAGE"
            if case == "misrouted"
            else "OPENTOFU_SANDBOX_IMAGE",
        },
        capture_output=True,
    )
    assert (result.returncode == 0) == (case in {"changed", "same"}), result.stderr
    assert (tmp_path / "writes").exists() == (case in {"changed", "readback"})
    assert (tmp_path / "summary").exists() == (case in {"changed", "same"})


@pytest.mark.parametrize("profile", publish.PROFILES)
def test_published_sample_compares_authenticated_digest_before_login(profile, monkeypatch):
    workflow = yaml.safe_load((WORKFLOWS / "verify-live.yml").read_text())
    job = workflow["jobs"]["sample-20-acas-" + profile.split("-")[0]]
    assert job["permissions"]["attestations"] == "read"
    steps = job["steps"]
    check = next(s for s in steps if "--check-acas" in s.get("run", ""))
    assert check["if"] == "env.SOURCE == 'published'"
    assert f"--profile {profile}" in check["run"]
    assert steps.index(check) < next(
        i for i, s in enumerate(steps) if "azure/login@" in s.get("uses", "")
    )
    monkeypatch.setattr(sys, "argv", ["pull_live_image.py", "--profile", profile, "--check-acas"])
    monkeypatch.setattr(images, "revision", lambda *_: "head")
    image = f"{publish.PREFIX}/{profile}@{DIGEST}"
    monkeypatch.setattr(images, "resolve", lambda *_: {"image": image})
    monkeypatch.setattr(images, "pull_image", lambda *_: pytest.fail("Unexpected Docker pull"))
    monkeypatch.setenv(images.PROFILE_ENV[profile], image)
    images.main()
    monkeypatch.setenv(images.PROFILE_ENV[profile], image[:-1] + "b")
    with pytest.raises(SystemExit):
        images.main()


@pytest.mark.parametrize(
    "failure", [None, "incomplete", "ambiguous", "missing", "wrong-id", "reuse"]
)
def test_snapshot_is_unique_and_bound_to_the_import_result(monkeypatch, failure):
    ids = {"ambiguous": ["1", "2"], "reuse": ["1"], "incomplete": [None]}.get(failure, [])
    calls = []

    async def listing():
        yield SimpleNamespace(id="old", image=IMAGE + "0")
        for identity in ids:
            yield SimpleNamespace(id=identity, image=SimpleNamespace(base=IMAGE))

    def run(command, **kwargs):
        calls.append(command)
        assert command[-2:] == ["--image", IMAGE] and kwargs["check"]
        if failure != "missing":
            ids.append("2" if failure == "wrong-id" else "1")
        return SimpleNamespace(stdout="1\n")

    monkeypatch.setattr(publish.subprocess, "run", run)
    client = SimpleNamespace(list_disk_images=listing)
    config = SimpleNamespace(
        endpoint="endpoint",
        subscription_id="subscription",
        resource_group="rg",
        sandbox_group="group",
    )
    operation = publish.ensure_snapshot(client, config, IMAGE)
    if failure in ("ambiguous", "incomplete", "missing", "wrong-id"):
        with pytest.raises(ValueError):
            asyncio.run(operation)
    else:
        assert asyncio.run(operation) == "1"
    assert len(calls) == int(failure not in ("ambiguous", "incomplete", "reuse"))


@pytest.mark.parametrize("failure", [None, "older", "drift", "undelivered", "cleanup", "evidence"])
def test_no_candidate_output_before_full_qualification(monkeypatch, tmp_path, failure):
    key = f"{PROFILE}/0.4.2"
    record = {
        "profile": PROFILE,
        "registryDigest": DIGEST,
        "state": "completed",
        "delivery": "complete",
    }
    catalogue = {"current": {PROFILE: key}, "releases": {key: record}}
    if failure == "undelivered":
        record["delivery"] = "pending"
    monkeypatch.setattr(
        publish,
        "History",
        lambda _: SimpleNamespace(head=lambda: SimpleNamespace(catalogue=catalogue)),
    )
    monkeypatch.setattr(publish, "revision", lambda *_: "head")

    def select(*args):
        if failure == "evidence":
            raise ValueError("unverified")
        return {"image": IMAGE}

    monkeypatch.setattr(publish, "resolve", select)

    async def qualify(profile, image):
        assert (profile, image) == (PROFILE, IMAGE)
        if failure == "drift":
            record["registryDigest"] = "sha256:" + "b" * 64
        if failure == "cleanup":
            raise ValueError("not gone")

    check = AsyncMock(side_effect=qualify)
    monkeypatch.setattr(publish, "qualify", check)
    output = tmp_path / "candidate"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("OPENTOFU_SANDBOX_IMAGE", "previous")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "publish_acas_image.py",
            "--profile",
            PROFILE,
            "--version",
            "0.1.0" if failure == "older" else "0.4.2",
        ],
    )
    if failure:
        with pytest.raises(ValueError):
            publish.main()
        assert not output.exists()
    else:
        publish.main()
        assert (
            output.read_text()
            == f"variable=OPENTOFU_SANDBOX_IMAGE\nimage={IMAGE}\nprevious=previous\n"
        )
    assert check.await_count == int(failure not in ("older", "undelivered", "evidence"))


def test_engine_version_and_provider_error_both_matter():
    result = [
        publish.COMPLETED_TEXT,
        "Result: invalid",
        "opentofu 1.13.11: validation FAIL (1 errors, 0 warnings); formatting PASS.",
        json.dumps(
            {
                "severity": "error",
                "summary": "Missing required argument",
                "detail": 'The argument "length" is required.',
            }
        ),
    ]
    publish.verify_result(result, "opentofu", "1.13.11")
    with pytest.raises(ValueError):
        publish.verify_result(result, "opentofu", "1.13.1")
    with pytest.raises(ValueError):
        publish.verify_result(result[:-1], "opentofu", "1.13.11")
