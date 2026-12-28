"""Only an imported, qualified and current digest can enter live-verify."""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import test_drawio_qualification as drawio_fixture
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import acas_qualification as acas  # noqa: E402
import publish_acas_image as publish  # noqa: E402
import pull_live_image as images  # noqa: E402

pytestmark = pytest.mark.workflow
PROFILE = "opentofu-random"
DIGEST = "sha256:" + "a" * 64
IMAGE = f"{publish.PREFIX}/{PROFILE}@{DIGEST}"
WORKFLOWS = ROOT / ".github/workflows"
TARGETS = {
    "python-nonroot": ("acas-images", "ACAS_SANDBOX_NONROOT_IMAGE"),
    "azure-diagrams": ("diagram-acas", "MAF_ACAS_DIAGRAM_IMAGE"),
    "bicep": ("sample-01", "BICEP_SANDBOX_IMAGE"),
    "drawio": ("sample-18", "DRAWIO_SANDBOX_IMAGE"),
    "shell": ("shell-acas", "MAF_SHELL_ACAS_IMAGE"),
    "terraform-random": ("sample-20-acas-terraform", "TERRAFORM_SANDBOX_IMAGE"),
    "opentofu-random": ("sample-20-acas-opentofu", "OPENTOFU_SANDBOX_IMAGE"),
}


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
    assert set(publish.PROFILES) == set(TARGETS)
    assert set(json.loads(job["if"].split("fromJSON('")[1].split("')")[0])) == set(TARGETS)
    assert workflow["concurrency"]["cancel-in-progress"] is False
    qualify, promote = (workflow["jobs"][key] for key in ("qualify", "promote"))
    for profile, (_, variable) in TARGETS.items():
        assert images.ACAS_PROFILE_ENV[profile] == variable
        kind = "terraform" if profile.endswith("-random") else profile
        if profile == "azure-diagrams":
            kind = "diagram"
        if profile == "python-nonroot":
            assert profile not in images.PROFILE_PACKAGE
        else:
            assert images.PROFILE_PACKAGE[profile] == f"maf-sandbox-{kind}"
        assert qualify["steps"][-1]["env"][variable] == "${{ vars." + variable + " }}"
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


BASH = "bash"
if sys.platform == "win32":
    # The Windows system Bash launcher runs WSL, which cannot use the test's host paths.
    BASH = str(Path(shutil.which("git") or "git").resolve().parents[1] / "bin/bash.exe")


@pytest.mark.skipif(sys.platform == "win32" and not Path(BASH).exists(), reason="needs Git Bash")
@pytest.mark.parametrize(
    "case", ["changed", "same", "race", "readback", "misrouted", "tag", "initial", "concurrent"]
)
@pytest.mark.parametrize("profile", TARGETS)
def test_promotion_only_writes_verified_image(tmp_path, case, profile):
    _, variable = TARGETS[profile]
    image = f"{publish.PREFIX}/{profile}@{DIGEST}"
    workflow = yaml.safe_load((WORKFLOWS / "publish-acas-image.yml").read_text())
    run = workflow["jobs"]["promote"]["steps"][-1]["run"]
    stub = """
    gh() {
        local endpoint=repos/sokolaidev/maf-extensions/environments/live-verify/variables
        if [[ "$4" == POST ]]; then
            [[ "$1" == api && "$2" == "$endpoint" && "$6" == "name=$EXPECTED" && "$8" == "value=$IMAGE" ]] || exit 4
            [[ ! -e current ]] || return 1
            echo POST >> writes
            echo "$IMAGE" > current
            return
        fi
        [[ "$1" == api && "$2" == "$endpoint/$EXPECTED" ]] || exit 2
        if [[ "$3" == --jq ]]; then
            cat current
        else
            [[ "$4" == PATCH && "$6" == "name=$VARIABLE" && "$8" == "value=$IMAGE" ]] || exit 3
            echo PATCH >> writes
            if [[ "$CASE" != readback ]]; then echo "$IMAGE" > current; fi
        fi
    }
    """
    current = {"same": image, "race": "another"}.get(case, "previous")
    if case != "initial":
        (tmp_path / "current").write_text(current)
    initial = case == "initial" and profile == "azure-diagrams"
    result = subprocess.run(
        [BASH, "--noprofile", "--norc", "-c", stub + run],
        cwd=tmp_path,
        env=os.environ
        | {
            "CASE": case,
            "GITHUB_REPOSITORY": "sokolaidev/maf-extensions",
            "GITHUB_STEP_SUMMARY": "summary",
            "PREVIOUS": "" if case in {"initial", "concurrent"} else "previous",
            "PROFILE": profile,
            "EXPECTED": variable,
            "IMAGE": image if case != "tag" else f"{publish.PREFIX}/{profile}:latest",
            "VARIABLE": next(v for _, v in TARGETS.values() if v != variable)
            if case == "misrouted"
            else variable,
        },
        capture_output=True,
    )
    assert (result.returncode == 0) == (initial or case in {"changed", "same"}), result.stderr
    assert (tmp_path / "writes").exists() == (initial or case in {"changed", "readback"})
    if case == "concurrent":
        assert (tmp_path / "current").read_text() == current
    assert (tmp_path / "summary").exists() == (initial or case in {"changed", "same"})


@pytest.mark.parametrize("profile", publish.PROFILES)
def test_published_sample_compares_authenticated_digest_before_login(profile, monkeypatch):
    workflow = yaml.safe_load((WORKFLOWS / "verify-live.yml").read_text())
    name, variable = TARGETS[profile]
    job = workflow["jobs"][name]
    if profile != "python-nonroot":
        assert job["steps"][0]["with"]["fetch-depth"] == 0
    assert job["permissions"]["attestations"] == "read"
    steps = job["steps"]
    check = next(s for s in steps if "--check-acas" in s.get("run", ""))
    harness = next(s for s in steps if s.get("with", {}).get("path") == ".harness")
    assert steps.index(harness) < steps.index(check)
    # Catalogue validation reads images/release-profiles.json beside the harness scripts.
    if "sparse-checkout" in harness["with"]:
        assert {"scripts", "images"} <= set(harness["with"]["sparse-checkout"].splitlines())
    assert (job.get("env", {}) | check["env"])[variable] == "${{ vars." + variable + " }}"
    if profile == "python-nonroot":
        assert "startsWith(vars.ACAS_SANDBOX_NONROOT_IMAGE" in check["if"]
        assert "inputs.package == 'maf-sandbox-acas'" in check["if"]
    else:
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
    monkeypatch.setenv(variable, image)
    images.main()
    if profile == "shell":
        monkeypatch.setenv("SHELL_SANDBOX_IMAGE", image)
    monkeypatch.setenv(variable, image[:-1] + "b")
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
@pytest.mark.parametrize("target", TARGETS)
def test_no_candidate_output_before_full_qualification(monkeypatch, tmp_path, failure, target):
    _, variable = TARGETS[target]
    expected = f"{publish.PREFIX}/{target}@{DIGEST}"
    key = f"{target}/0.4.2"
    record = {
        "profile": target,
        "registryDigest": DIGEST,
        "state": "completed",
        "delivery": "complete",
    }
    catalogue = {"current": {target: key}, "releases": {key: record}}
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
        return {"image": expected}

    monkeypatch.setattr(publish, "resolve", select)

    async def qualify(profile, image):
        assert (profile, image) == (target, expected)
        if failure == "drift":
            record["registryDigest"] = "sha256:" + "b" * 64
        if failure == "cleanup":
            raise ValueError("not gone")

    check = AsyncMock(side_effect=qualify)
    monkeypatch.setattr(publish, "qualify", check)
    output = tmp_path / "candidate"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    previous = "" if target == "azure-diagrams" else "previous"
    monkeypatch.setenv(variable, previous)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "publish_acas_image.py",
            "--profile",
            target,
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
        assert output.read_text() == f"variable={variable}\nimage={expected}\nprevious={previous}\n"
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


@pytest.mark.parametrize("missing", [None, "no-unused-params", "BCP035"])
def test_bicep_requires_build_and_lint_diagnostics(monkeypatch, missing):
    diagnostics = [
        {"file": "files[0]", "rule": rule, "severity": severity}
        for rule, severity in (("BCP035", "warning"), ("no-unused-params", "error"))
        if rule != missing
    ]
    reply = [
        SimpleNamespace(text=t)
        for t in (
            publish.COMPLETED_TEXT,
            "Result: invalid",
            json.dumps(
                {"type": "bicep_diagnostics", "diagnostics": diagnostics}, separators=(",", ":")
            ),
        )
    ]
    tool = AsyncMock(return_value=reply)
    image = f"{publish.PREFIX}/bicep@{DIGEST}"

    def build(router, store, agent, context, **options):
        assert "storageAccount" in store.files["main.bicep"]
        assert options == {"image": image, "image_id": "id", "egress": publish.Egress.CLOSED}
        return [SimpleNamespace(func=tool)]

    monkeypatch.setattr(publish, "make_bicep_tools", build)
    probe = publish.probe(MagicMock(), MagicMock(), "bicep", image, "id")
    if missing:
        with pytest.raises(ValueError, match="build and lint"):
            asyncio.run(probe)
    else:
        asyncio.run(probe)
    tool.assert_awaited_once_with(files=["main.bicep"])


@pytest.mark.parametrize("valid", [True, False])
def test_drawio_requires_actual_layout(monkeypatch, valid):
    image = f"{publish.PREFIX}/drawio@{DIGEST}"
    monkeypatch.setattr(publish, "make_file_system_sink", lambda directory, **_: directory)

    def draw(router, agent, context, destination, **options):
        assert options == {"image": image}

        async def create(xml):
            assert xml == publish.drawio_input(False)
            if valid:
                xml = ET.tostring(drawio_fixture.document(positioned=False), encoding="unicode")
            (destination / "diagram.drawio").write_text(xml)
            return [
                SimpleNamespace(text=publish.COMPLETED_TEXT),
                SimpleNamespace(text="Result: created"),
            ]

        return [SimpleNamespace(func=create)]

    monkeypatch.setattr(publish, "make_drawio_tools", draw)
    probe = publish.probe(MagicMock(), MagicMock(), "drawio", image, "id")
    if valid:
        asyncio.run(probe)
    else:
        with pytest.raises(ValueError, match="geometry"):
            asyncio.run(probe)


@pytest.mark.parametrize("changed", [True, False])
@pytest.mark.parametrize("profile", ["shell", "azure-diagrams", "python-nonroot"])
def test_profile_qualifies_candidate_and_rechecks_snapshot(monkeypatch, changed, profile):
    for key in ("ENDPOINT", "SUBSCRIPTION_ID", "RESOURCE_GROUP", "GROUP"):
        monkeypatch.setenv("ACAS_SANDBOX_" + key, "test")
    image = f"{publish.PREFIX}/{profile}@{DIGEST}"
    monkeypatch.setenv(TARGETS[profile][1], "previous")
    monkeypatch.setattr(publish, "AzureCliCredential", MagicMock())
    monkeypatch.setattr(publish, "SandboxGroupClient", MagicMock())
    monkeypatch.setattr(publish, "ensure_snapshot", AsyncMock(return_value="id"))
    monkeypatch.setattr(
        publish, "snapshot_id", AsyncMock(return_value="different" if changed else "id")
    )
    check = AsyncMock()
    module = publish.qualify_shell_acas if profile == "shell" else publish.qualify_diagram_acas
    if profile == "python-nonroot":
        monkeypatch.setattr(publish, "qualify_nonroot", check)
    else:
        monkeypatch.setattr(module, "qualify_snapshot", check)
    if changed:
        with pytest.raises(ValueError, match="snapshot changed"):
            asyncio.run(publish.qualify(profile, image))
    else:
        asyncio.run(publish.qualify(profile, image))
    assert check.await_args.args[-2:] == (image, "id")


@pytest.mark.parametrize(
    "failure",
    [
        None,
        "exit",
        "uid",
        "gid",
        "python",
        "rootWritable",
        "workDirWritable",
        "dispose",
        "remaining",
    ],
)
def test_nonroot_probe_requires_guest_permissions_and_confirmed_disposal(monkeypatch, failure):
    image = f"{publish.PREFIX}/python-nonroot@{DIGEST}"
    report = {
        "python": "3.14.11",
        "uid": 10001,
        "gid": 10001,
        "rootWritable": False,
        "workDirWritable": True,
    }
    if failure in report:
        report[failure] = {"python": "3.13.12", "rootWritable": True, "workDirWritable": False}.get(
            failure, 0
        )
    guest = AsyncMock()
    guest.exec.return_value = SimpleNamespace(
        exit_code=int(failure == "exit"), stdout=json.dumps(report)
    )
    backend = AsyncMock(observed=["instance"])
    backend.acquire.return_value = guest
    backend.dispose.return_value = "failed" if failure == "dispose" else None
    monkeypatch.setattr(publish, "ObservedBackend", MagicMock(return_value=backend))
    absent = AsyncMock(side_effect=ValueError("still there") if failure == "remaining" else None)
    monkeypatch.setattr(publish, "require_absent", absent)
    client = MagicMock()
    probe = publish.qualify_nonroot(MagicMock(), client, image, "snapshot")
    if failure:
        with pytest.raises(ValueError):
            asyncio.run(probe)
    else:
        asyncio.run(probe)
    key, spec = backend.acquire.await_args.args
    assert spec.image_id == "snapshot" and spec.image == image
    assert spec.work_dir == f"/tmp/{key.scope}/nested"  # nosec B108: guest path assertion
    assert guest.exec.await_args.kwargs["working_directory"] == spec.work_dir
    assert guest.exec.await_args.args[0] == ["python3", "-I", "-c", publish.python_nonroot.PROBE]
    backend.dispose.assert_awaited_once_with(key)
    backend.aclose.assert_awaited_once()
    if failure != "dispose":
        absent.assert_awaited_once_with(client, ["instance"])


@pytest.mark.parametrize("mismatch", [None, "image", "snapshot"])
def test_acquisition_pins_only_the_selected_snapshot(monkeypatch, mismatch):
    image = f"{publish.PREFIX}/drawio@{DIGEST}"
    config = publish.AcasSandboxConfig(
        endpoint="https://example.test",
        subscription_id="sub",
        resource_group="rg",
        sandbox_group="group",
    )
    backend = publish.ObservedBackend(config, image, "id")
    acquire = AsyncMock(return_value=SimpleNamespace(instance_id="physical"))
    monkeypatch.setattr(acas.AcasSandboxBackend, "acquire", acquire)
    spec = acas.SandboxSpec(
        kind="drawio",
        image=IMAGE if mismatch == "image" else image,
        image_id="different" if mismatch == "snapshot" else None,
    )
    key = MagicMock()
    if mismatch:
        with pytest.raises(ValueError, match="different image"):
            asyncio.run(backend.acquire(key, spec))
        acquire.assert_not_awaited()
    else:
        asyncio.run(backend.acquire(key, spec))
        assert acquire.await_args.args[1].image_id == "id"
        assert backend.observed == ["physical"]


@pytest.mark.parametrize("failure", [None, "missing", "changed", "tag"])
def test_verify_diagram_only_uses_an_existing_immutable_snapshot(monkeypatch, failure):
    module = publish.qualify_diagram_acas
    image = f"{publish.PREFIX}/azure-diagrams@{DIGEST}"
    for key in ("ENDPOINT", "SUBSCRIPTION_ID", "RESOURCE_GROUP", "GROUP"):
        monkeypatch.setenv("ACAS_SANDBOX_" + key, "test")
    monkeypatch.setenv("MAF_ACAS_DIAGRAM_IMAGE", "image:latest" if failure == "tag" else image)
    monkeypatch.setattr(module, "AzureCliCredential", MagicMock())
    monkeypatch.setattr(module, "SandboxGroupClient", MagicMock())
    ids = [None if failure == "missing" else "id", "other" if failure == "changed" else "id"]
    lookup = AsyncMock(side_effect=ids)
    monkeypatch.setattr(module, "snapshot_id", lookup)
    check = AsyncMock()
    monkeypatch.setattr(module, "qualify_snapshot", check)
    if failure:
        with pytest.raises(ValueError):
            asyncio.run(module.qualify())
    else:
        asyncio.run(module.qualify())
    if failure in ("missing", "tag"):
        check.assert_not_awaited()
    else:
        check.assert_awaited_once()
        assert check.await_args and check.await_args.args[-2:] == (image, "id")
    if failure == "tag":
        lookup.assert_not_awaited()
