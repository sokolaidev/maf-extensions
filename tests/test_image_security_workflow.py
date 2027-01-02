"""Image evidence must identify the scanned bytes and fail visibly on incomplete checks."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from image_security_evidence import record, verify_inventory  # noqa: E402
from select_image_security import PROFILES  # noqa: E402

pytestmark = pytest.mark.workflow
IMAGE_ID = "sha256:" + "a" * 64
REVISION = "b" * 40


def image():
    return {"Id": IMAGE_ID, "Os": "linux", "Architecture": "amd64"}


@pytest.mark.parametrize(
    "details,revision",
    [
        ([], REVISION),
        ([image(), image()], REVISION),
        ([image() | {"Id": "example:latest"}], REVISION),
        ([image() | {"Id": "sha256:short"}], REVISION),
        ([image() | {"Architecture": "arm64"}], REVISION),
        ([image() | {"Os": "windows"}], REVISION),
        ([image()], "main"),
    ],
)
def test_evidence_refuses_an_unidentified_or_uncovered_target(details, revision):
    with pytest.raises(ValueError):
        record(details, revision, "bicep")


@pytest.mark.parametrize("event", ["pull_request", "schedule", "workflow_dispatch", "workflow_run"])
def test_workflow_output_identifies_the_same_image_as_the_retained_record(tmp_path, event):
    (tmp_path / "image-inspect.json").write_text(json.dumps([image()]))
    output = tmp_path / "output"
    summary = tmp_path / "summary"
    subprocess.run(
        [sys.executable, str(ROOT / "scripts/image_security_evidence.py"), str(tmp_path)],
        cwd=ROOT,
        env=os.environ
        | {
            "PROFILE": "bicep",
            "GITHUB_SERVER_URL": "https://github.com",
            "GITHUB_REPOSITORY": "sokolaidev/maf-extensions",
            "GITHUB_RUN_ID": "123",
            "GITHUB_RUN_ATTEMPT": "2",
            "GITHUB_EVENT_NAME": event,
            "GITHUB_OUTPUT": str(output),
            "GITHUB_STEP_SUMMARY": str(summary),
        },
        check=True,
    )
    evidence = json.loads((tmp_path / "build.json").read_text())
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    assert output.read_text() == f"image_id={evidence['local_image_id']}\n"
    assert evidence["local_image_id"] == IMAGE_ID
    assert evidence["source_commit"] == revision
    assert evidence["run_id"] == "123"
    assert evidence["run_attempt"] == "2"
    assert "not a registry manifest digest" in summary.read_text()
    if event == "pull_request":
        assert "findings are warnings on pull requests" in summary.read_text()
        assert "does not establish image release eligibility" in summary.read_text()
        assert "Policy: fail on" not in summary.read_text()
    else:
        assert (
            "Policy: fail on applicable High/Critical findings, including unfixed findings"
            in summary.read_text()
        )
    assert "scanner and evidence-upload errors fail the workflow" in summary.read_text()
    assert evidence["run_url"] == "https://github.com/sokolaidev/maf-extensions/actions/runs/123"


@pytest.mark.parametrize("artifacts", [[], None, {}, "component"])
def test_empty_or_malformed_inventory_cannot_count_as_clean(artifacts):
    with pytest.raises(ValueError):
        verify_inventory({"artifacts": artifacts}, IMAGE_ID)


@pytest.mark.parametrize("source_type,image_id", [("directory", IMAGE_ID), ("image", "other")])
def test_inventory_cannot_describe_another_source(source_type, image_id):
    with pytest.raises(ValueError):
        verify_inventory(
            {
                "artifacts": [{"name": "libc"}],
                "source": {"type": source_type, "metadata": {"imageID": image_id}},
            },
            IMAGE_ID,
        )


def test_matching_image_inventory_is_accepted():
    verify_inventory(
        {
            "artifacts": [{"name": "libc"}],
            "source": {"type": "image", "metadata": {"imageID": IMAGE_ID}},
        },
        IMAGE_ID,
    )


def test_pr_findings_warn_while_operational_errors_and_non_pr_findings_still_fail():
    workflow = yaml.safe_load((ROOT / ".github/workflows/image-security.yml").read_text())
    assert workflow["permissions"] == {"contents": "read"}
    job = workflow["jobs"]["scan"]
    assert job["strategy"]["fail-fast"] is False
    assert "continue-on-error" not in job
    steps = job["steps"]
    assert not any("continue-on-error" in step for step in steps)
    install = next(s for s in steps if s.get("name") == "Install pinned scanners")
    inventory = next(s for s in steps if s.get("name") == "Inventory the exact built image")
    scan = next(s for s in steps if s.get("name") == "Scan the retained inventory")
    upload = next(
        s
        for s in steps
        if s.get("uses", "").startswith("actions/upload-artifact@")
        and s.get("name") != "Retain provider preparation timings"
    )
    assert install["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert "scripts/install_container_scanners.py" in install["run"]
    assert steps.index(install) < steps.index(inventory) < steps.index(scan)
    assert inventory["env"]["IMAGE_ID"] == "${{ steps.identity.outputs.image_id }}"
    assert inventory["run"] == (
        'syft scan "docker:$IMAGE_ID" -o "syft-json=$RUNNER_TEMP/image-security/sbom.syft.json"'
    )
    assert 'grype "sbom:$RUNNER_TEMP/image-security/sbom.syft.json"' in scan["run"]
    assert '--output json --file "$RUNNER_TEMP/image-security/grype.json"' in scan["run"]
    assert "--fail-on" not in scan["run"]
    gate = next(s for s in steps if s.get("name") == "Enforce image vulnerability applicability")
    assert gate["run"] == (
        'python3 scripts/assess_image_scan.py "$RUNNER_TEMP/image-security" '
        '--event "$GITHUB_EVENT_NAME"'
    )
    assert steps.index(scan) < steps.index(gate) < steps.index(upload)
    assert "--only-fixed" not in scan["run"]
    assert scan["run"].count('--config "$RUNNER_TEMP/image-security/grype.yaml"') == 2
    assert scan["run"].startswith("grype db update ")
    assert scan["env"] == {
        "GRYPE_DB_AUTO_UPDATE": "true",
        "GRYPE_DB_VALIDATE_AGE": "true",
        "GRYPE_DB_VALIDATE_BY_HASH_ON_START": "true",
        "GRYPE_DB_REQUIRE_UPDATE_CHECK": "true",
        "GRYPE_DB_MAX_ALLOWED_BUILT_AGE": "48h",
        "GRYPE_DB_MAX_UPDATE_CHECK_FREQUENCY": "0",
    }
    assert upload["if"] == "always() && steps.identity.outcome == 'success'"
    assert upload["with"]["if-no-files-found"] == "error"


def test_every_scan_profile_is_named_in_the_documented_scope():
    workflow = yaml.safe_load((ROOT / ".github/workflows/image-security.yml").read_text())
    assert workflow["jobs"]["scan"]["strategy"]["matrix"] == {
        "profile": "${{ fromJSON(needs.select.outputs.profiles) }}"
    }
    names = PROFILES
    catalogue = json.loads((ROOT / "images/release-profiles.json").read_text())
    assert len(names) == len(set(names))
    assert set(names) == set(catalogue["profiles"])
    choices = workflow[True]["workflow_dispatch"]["inputs"]["profile"]["options"]
    assert choices == ["all", *sorted(names)]
    scope = (ROOT / "docs/security/container-images.md").read_text()
    for profile in names:
        assert f"| `{profile}` |" in scope


def test_hyperlight_release_transition_defers_the_entire_scan_evidence_chain():
    workflow = yaml.safe_load((ROOT / ".github/workflows/image-security.yml").read_text())
    steps = workflow["jobs"]["scan"]["steps"]
    preflight = next(step for step in steps if step.get("id") == "hyperlight-image")
    build = next(step for step in steps if step.get("id") == "build")
    assert preflight["if"] == "matrix.profile == 'hyperlight-aks-probe'"
    assert preflight["run"] == (
        'python3 scripts/check_hyperlight_image_compatibility.py >> "$GITHUB_OUTPUT"'
    )
    assert build["if"] == (
        "matrix.profile != 'hyperlight-aks-probe' || steps.hyperlight-image.outputs.build == 'true'"
    )
    assert steps.index(preflight) < steps.index(build)
    deferred = next(step for step in steps if step.get("name") == "Report deferred Hyperlight scan")
    assert deferred["if"] == (
        "matrix.profile == 'hyperlight-aks-probe' && steps.hyperlight-image.outputs.build == 'false'"
    )
    assert (
        "no image, inventory, vulnerability scan or security evidence artifact" in deferred["run"]
    )
    assert '"$GITHUB_STEP_SUMMARY"' in deferred["run"]
    evidence_steps = steps[steps.index(build) + 1 : -1]
    timings = next(s for s in evidence_steps if s["name"] == "Retain provider preparation timings")
    assert timings["if"] == "always() && steps.providers.outputs.directory != ''"
    evidence_steps.remove(timings)
    generic = next(
        step
        for step in evidence_steps
        if step["name"] == "Check the generic template with inherited Wolfi utilities"
    )
    assert (
        generic["if"]
        == "steps.identity.outcome == 'success' && matrix.profile == 'bicep-docker-sbx'"
    )
    assert "RUN apk add --no-cache util-linux-misc" in generic["run"]
    for parent, owner in (
        ("base", "util-linux-misc"),
        ("with-utils", "util-linux-misc"),
        ("target", "maf-namespace-tools"),
    ):
        assert f"check_template maf-image-scan:{parent} 'owned by {owner}-'" in generic["run"]
    assert "for tool in setsid unshare" in generic["run"]
    assert 'apk info -W "$(command -v "$tool")" | grep -Fq "$1"' in generic["run"]
    assert "--target" not in generic["run"] and "wolfi-packaging" not in generic["run"]
    evidence_steps.remove(generic)
    qualification = next(
        step for step in evidence_steps if step["name"] == "Qualify the selected Bicep compiler"
    )
    assert qualification["if"] == (
        "steps.identity.outcome == 'success' && "
        'contains(fromJSON(\'["bicep","bicep-avm","bicep-docker-sbx"]\'), matrix.profile)'
    )
    evidence_steps.remove(qualification)
    tofu = next(
        step for step in evidence_steps if step["name"] == "Qualify the prepared OpenTofu consumer"
    )
    assert (
        tofu["if"] == "steps.identity.outcome == 'success' && matrix.profile == 'opentofu-random'"
    )
    assert 'check("opentofu-random", os.environ["IMAGE_ID"], directory)' in tofu["run"]
    assert 'write(directory / "runtime.json"' in tofu["run"]
    evidence_steps.remove(tofu)
    tofu = next(
        step for step in evidence_steps if step["name"] == "Qualify the prepared Terraform consumer"
    )
    assert (
        tofu["if"] == "steps.identity.outcome == 'success' && matrix.profile == 'terraform-random'"
    )
    assert 'check("terraform-random", os.environ["IMAGE_ID"], directory)' in tofu["run"]
    assert 'write(directory / "runtime.json"' in tofu["run"]
    evidence_steps.remove(tofu)
    avm = next(
        step
        for step in evidence_steps
        if step["name"] == "Qualify the prepared OpenTofu AVM consumer"
    )
    assert avm["if"] == "steps.identity.outcome == 'success' && matrix.profile == 'opentofu-avm'"
    assert 'check("opentofu-avm", os.environ["IMAGE_ID"], directory)' in avm["run"]
    assert 'write(directory / "runtime.json"' in avm["run"]
    evidence_steps.remove(avm)
    shell = next(
        step for step in evidence_steps if step["name"] == "Qualify both public shell tools"
    )
    assert shell["if"] == "steps.identity.outcome == 'success' && matrix.profile == 'shell'"
    evidence_steps.remove(shell)
    remaining = next(
        step for step in evidence_steps if step["name"] == "Qualify the remaining image consumers"
    )
    assert "check(profile, os.environ" in remaining["run"]
    for profile in (
        "terraform-avm",
        "azure-diagrams",
        "python-nonroot",
        "graphviz",
        "document",
        "document-export",
        "antivirus",
        "drawio",
        "drawio-export",
        "egress-proxy",
        "hyperlight-aks-probe",
    ):
        assert profile in remaining["if"]
    evidence_steps.remove(remaining)
    assert {step["name"] for step in evidence_steps} == {
        "Record the immutable local image identity",
        "Install pinned scanners",
        "Inventory the exact built image",
        "Verify inventory identity and component presence",
        "Scan the retained inventory",
        "Enforce image vulnerability applicability",
    }
    assert all(step["if"] == "steps.build.outcome == 'success'" for step in evidence_steps)
    assert steps[-1]["if"] == "always() && steps.identity.outcome == 'success'"
    scope = (ROOT / "docs/security/container-images.md").read_text()
    assert "does not establish Hyperlight image coverage" in scope
