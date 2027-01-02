"""Keep live engine coverage independent of the PR gate and failures actionable."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.workflow


def workflow(name: str) -> dict:
    return yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))


def test_capability_qualification_cannot_pass_by_skipping_or_losing_pipeline_failures():
    job = workflow("docker-live.yml")["jobs"]["capability-policy"]
    assert job["if"] == "github.event_name != 'workflow_dispatch' || !inputs.openclaw_bicep"
    steps = {step.get("name"): step for step in job["steps"]}
    matrix = steps["Qualify every capability combination"]["run"]
    assert "set -euo pipefail" in matrix
    assert "test_docker_capability_e2e.py" in matrix
    assert "len(cases) == 96" in matrix
    assert 'case.find("skipped") is None' in matrix
    drawio = steps["Qualify editable creation and native export"]["run"]
    assert "set -euo pipefail" in drawio
    assert "check_drawio_docker.py" in drawio and "check_drawio_exports.py" in drawio
    assert steps["Retain capability qualification evidence"]["if"] == "always()"
    identity = steps["Record source and runtime identities"]["run"]
    assert '"GITHUB_SHA"' in identity and '"RepoDigests"' in identity
    assert '"version"' in identity


def test_live_checks_run_after_merge_daily_and_on_demand():
    live = workflow("docker-live.yml")
    triggers = live[True]  # PyYAML's YAML 1.1 loader reads `on` as True.
    assert set(triggers) == {"push", "schedule", "workflow_dispatch"}
    assert triggers["push"] == {"branches": ["main"]}
    assert triggers["schedule"] == [{"cron": "50 4 * * *"}]
    assert triggers["schedule"] != workflow("conformance-live.yml")[True]["schedule"]
    assert live["concurrency"] == {
        "group": "${{ github.event_name == 'workflow_dispatch' && inputs.openclaw_bicep && 'openclaw-bicep-live' || 'docker-live' }}",
        "cancel-in-progress": False,
    }
    assert "docker-e2e" not in workflow("tests.yml")["jobs"]
    job = live["jobs"]["docker-e2e"]
    assert job["timeout-minutes"] == 20
    assert "needs" not in job
    assert job["if"] == "github.event_name != 'workflow_dispatch' || !inputs.openclaw_bicep"
    assert all("if" not in step for step in job["steps"])
    suite = next(step["run"] for step in job["steps"] if step.get("name") == "Run the live suite")
    assert (
        "uv run pytest -q -ra \\\n  packages/maf-sandbox-docker/tests/test_docker_e2e.py \\\n  packages/maf-sandbox-codeact/tests/test_codeact_e2e.py"
        in suite
    )
    for image in ("NONROOT", "GUEST_OWNED", "LOOSE_PARENT", "NAMED_USER", "ABSENT_WORK"):
        variable = f"MAF_SANDBOX_DOCKER_E2E_{image}_IMAGE"
        assert variable in job["env"]
        assert f'docker build -t "${variable}" -' in suite


def test_process_cleanup_runs_on_an_image_of_each_launcher_path():
    """The launcher makes a session only where `setsid` is, and each path has an image here."""
    job = workflow("docker-live.yml")["jobs"]["docker-e2e"]
    step = next(
        s
        for s in job["steps"]
        if s.get("name") == "Measure process cleanup reach on both launcher paths"
    )
    assert "packages/maf-sandbox-docker/tests/test_docker_process_cleanup_e2e.py" in step["run"]
    # The pairing, not the image names, is what keeps both paths covered: a tag that gains or
    # loses `setsid` has to red the step rather than run one path twice.
    assert "command -v setsid" in step["run"]
    assert 'measure_cleanup_on "$MAF_SANDBOX_DOCKER_SESSION_IMAGE" session' in step["run"]
    assert 'measure_cleanup_on "$MAF_SANDBOX_CODEACT_E2E_IMAGE" none' in step["run"]
    # Both guests run the suite's Python program, so neither may be the backend suite's own
    # image. Neither `docker run` here reaches the registry: the session image is the digest an
    # earlier step pulls as its observer, and the CodeAct one is local from the first step.
    observers = [
        index
        for index, s in enumerate(job["steps"])
        if (s.get("env") or {}).get("MAF_SANDBOX_DOCKER_OBSERVER_IMAGE")
        == step["env"]["MAF_SANDBOX_DOCKER_SESSION_IMAGE"]
        and 'docker pull "$MAF_SANDBOX_DOCKER_OBSERVER_IMAGE"' in s.get("run", "")
    ]
    assert observers and min(observers) < job["steps"].index(step)
    assert "docker pull" not in step["run"]
    assert "python" in job["env"]["MAF_SANDBOX_CODEACT_E2E_IMAGE"]
    assert job["env"]["MAF_SANDBOX_DOCKER_E2E_IMAGE"] not in step["run"]


def test_published_openclaw_smoke_runs_routinely_and_only_uploads_bounded_evidence():
    live = workflow("docker-live.yml")
    assert live[True]["workflow_dispatch"]["inputs"]["openclaw_bicep"]["default"] is False
    for name in ("docker-e2e", "capability-policy", "document"):
        assert (
            live["jobs"][name]["if"]
            == "github.event_name != 'workflow_dispatch' || !inputs.openclaw_bicep"
        )
    job = live["jobs"]["openclaw-bicep"]
    assert job["if"] == (
        "github.event_name != 'workflow_dispatch' || !inputs.openclaw_bicep "
        '|| contains(fromJSON(\'["smoke", "fork-parent-smoke", "fork-fix-smoke"]\'), inputs.openclaw_mode)'
    )
    assert "environment" not in job
    assert job["permissions"] == {"contents": "read", "attestations": "read"}
    assert job["runs-on"] == "ubuntu-24.04"
    assert "container" not in job
    steps = {step.get("name"): step for step in job["steps"]}
    assert "continue-on-error" not in steps["Run the installed sample"]
    assert "samples/24_openclaw_bicep/agent.py" in steps["Run the installed sample"]["run"]
    assert "uv build" not in str(job)
    assert (
        "--published" in steps["Record bounded evidence and independently check owner scope"]["run"]
    )
    upload = steps["Retain bounded Markdown evidence"]
    assert upload["if"] == "always() && env.FORK == ''"
    assert upload["with"]["path"] == "${{ runner.temp }}/openclaw-bicep-evidence.md"
    collector = steps["Record bounded evidence and independently check owner scope"]
    assert collector["if"] == upload["if"]


def test_failure_reporter_serializes_the_shared_tracker_without_locking_workloads():
    live = workflow("docker-live.yml")
    assert live["jobs"]["report-failure"]["concurrency"] == {
        "group": "docker-live-failure-tracker",
        "cancel-in-progress": False,
    }
    assert "docker-live-failure-tracker" not in live["concurrency"]["group"]
    for name in (
        "docker-e2e",
        "capability-policy",
        "document",
        "openclaw-bicep",
        "openclaw-bicep-model",
    ):
        assert "concurrency" not in live["jobs"][name]


def test_real_model_requires_explicit_dispatch_and_isolates_credentials():
    live = workflow("docker-live.yml")
    option = live[True]["workflow_dispatch"]["inputs"]["openclaw_mode"]
    assert "fork-combined-restart-policy" in option["description"]
    assert option["default"] == "smoke" and option["options"] == [
        "smoke",
        "fork-combined-restart-policy",
        "model",
        "model-restart",
        "model-restart-policy",
        "model-operator-resume",
        "owner-loss",
        "fork-parent-smoke",
        "fork-fix-smoke",
        "fork-parent-restart-policy",
        "fork-fix-restart-policy",
        "fork-fix-restart",
        "scripted-comparison",
        "fork-combined-restart",
        "fork-combined-direct-restart",
        "fork-ready-restart",
    ]
    job = live["jobs"]["openclaw-bicep-model"]
    assert job["if"] == (
        "github.event_name == 'workflow_dispatch' && inputs.openclaw_bicep "
        '&& contains(fromJSON(\'["model", "model-restart", "model-restart-policy", "model-operator-resume", "fork-parent-restart-policy", "fork-fix-restart-policy", "fork-fix-restart", "fork-combined-restart", "fork-combined-direct-restart", "fork-combined-restart-policy", "fork-ready-restart"]\'), inputs.openclaw_mode)'
    )
    assert job["env"]["WORKER_RESTART"] == (
        "${{ endsWith(inputs.openclaw_mode, '-restart') && 'true' || 'false' }}"
    )
    assert job["env"]["WORKER_READINESS"] == (
        "${{ inputs.openclaw_mode == 'fork-ready-restart' && 'true' || 'false' }}"
    )
    assert job["env"]["RETRY_SURFACE"] == (
        "${{ inputs.openclaw_mode == 'fork-combined-direct-restart' && 'direct' || "
        "inputs.openclaw_mode == 'fork-combined-restart' && 'directory' || '' }}"
    )
    assert job["env"]["INITIAL_RETRY_POLICY"] == (
        "${{ endsWith(inputs.openclaw_mode, '-restart-policy') && 'true' || 'false' }}"
    )
    assert job["env"]["OPERATOR_RESUME"] == (
        "${{ inputs.openclaw_mode == 'model-operator-resume' && 'true' || 'false' }}"
    )
    assert job["environment"] == "live-verify"
    assert job["permissions"] == {"contents": "read", "attestations": "read", "id-token": "write"}
    assert job["runs-on"] == "ubuntu-24.04"
    assert job["timeout-minutes"] == "${{ startsWith(inputs.openclaw_mode, 'fork-') && 80 || 25 }}"
    steps = {step.get("name"): step for step in job["steps"]}
    download = steps["Download verified published worker and prepared compiler"]["run"]
    assert "maf_sandbox_mcp-0.3.1-py3-none-any.whl" in download
    assert "36d1af36ef6ed6fc174eeedc34a2c5f9a5e6a670134e0f6682d9c35955b079b1" in download
    assert "sha256sum --check --status" in download
    run = steps["Run the installed sample with Azure OpenAI"]
    assert run["timeout-minutes"] == 18
    assert "--mode model" in run["run"] and "::add-mask::" in run["run"]
    assert "--reasoning-effort none" in run["run"]
    assert "get-access-token --resource https://cognitiveservices.azure.com/" in run["run"]
    assert "$GITHUB_ENV" not in run["run"] and "set -x" not in run["run"]
    report = steps["Record bounded evidence and independently check owner scope"]
    assert report["if"] == "always()" and "--mode model" in report["run"]
    for step in (run, report):
        assert (
            'if [ "$WORKER_RESTART" = true ]; then restart_args+=(--worker-restart); fi'
            in step["run"]
        )
        assert (
            'if [ "$OPERATOR_RESUME" = true ]; then restart_args+=(--operator-resume); fi'
            in step["run"]
        )
        assert (
            'if [ "$INITIAL_RETRY_POLICY" = true ]; then restart_args+=(--initial-retry-policy); fi'
            in step["run"]
        )
        assert (
            'if [ "$WORKER_READINESS" = true ]; then restart_args+=(--worker-readiness); fi'
            in step["run"]
        )
        assert '"${restart_args[@]}"' in step["run"]
        assert 'restart_args+=(--retry-surface "$RETRY_SURFACE")' in step["run"]
    upload = steps["Retain bounded Markdown evidence"]
    assert upload["if"] == "always()"
    assert upload["with"]["path"] == "${{ runner.temp }}/openclaw-bicep-evidence.md"
    assert all("continue-on-error" not in step for step in job["steps"])


@pytest.mark.skipif(sys.platform == "win32", reason="Hosted evidence step uses Bash")
@pytest.mark.parametrize("collector_status", [0, 7])
def test_smoke_collector_publishes_evidence_before_preserving_exit_status(
    tmp_path, collector_status
):
    scripts = tmp_path / "bin"
    scripts.mkdir()
    python = scripts / "python3"
    python.write_text(
        '#!/bin/sh\nprintf "bounded evidence\\n" > "$RUNNER_TEMP/openclaw-bicep-evidence.md"\n'
        f"exit {collector_status}\n"
    )
    python.chmod(0o755)
    summary = tmp_path / "summary.md"
    steps = workflow("docker-live.yml")["jobs"]["openclaw-bicep"]["steps"]
    step = next(s for s in steps if s.get("name", "").startswith("Record bounded evidence"))
    result = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", step["run"]],
        env={
            **os.environ,
            "PATH": str(scripts) + os.pathsep + os.environ["PATH"],
            "RUNNER_TEMP": str(tmp_path),
            "GITHUB_STEP_SUMMARY": str(summary),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == collector_status
    assert result.stdout == summary.read_text() == "bounded evidence\n"


def test_fork_smoke_precedes_model_access_and_uses_the_same_checkout():
    jobs = workflow("docker-live.yml")["jobs"]
    for job_name in ("openclaw-bicep", "openclaw-bicep-model"):
        job = jobs[job_name]
        selection = job["env"]["FORK"]
        steps = {step.get("name"): step for step in job["steps"]}
        build = steps["Build reviewed OpenClaw revision"]
        smoke = steps["Verify the selected Gateway before model access"]
        report = steps["Check fork smoke evidence"]
        assert build["if"] == smoke["if"] == "env.FORK != ''"
        assert '_fork.py build "$FORK" "$RUNNER_TEMP/gateway"' in build["run"]
        assert report["if"] == "always() && env.FORK != ''"
        for step in (smoke, report):
            assert '--fork "$FORK" --openclaw "$RUNNER_TEMP/gateway"' in step["run"]
            assert 'surface_args+=(--retry-surface "$RETRY_SURFACE")' in step["run"]
            assert '"${surface_args[@]}"' in step["run"]
        assert "fork-smoke" in report["run"] and "--published" not in report["run"]
        assert "fork-smoke/openclaw-bicep-private" in smoke["run"]
        order = job["steps"].index
        assert order(build) < order(smoke) < order(report)
        if job_name == "openclaw-bicep":
            for revision in ("parent", "fix"):
                mode = f"fork-{revision}-smoke"
                assert f"inputs.openclaw_mode == '{mode}' && '{revision}'" in selection
            assert "inputs.openclaw_bicep &&" in selection
            assert job["timeout-minutes"] == (
                "${{ inputs.openclaw_bicep && startsWith(inputs.openclaw_mode, 'fork-') && 60 || 25 }}"
            )
            assert steps["Run the installed sample"]["if"] == "env.FORK == ''"
        else:
            assert selection == (
                "${{ (startsWith(inputs.openclaw_mode, 'fork-combined-') || inputs.openclaw_mode == 'fork-ready-restart') && 'both' || "
                "inputs.openclaw_mode == 'fork-parent-restart-policy' && 'parent' || "
                "startsWith(inputs.openclaw_mode, 'fork-fix-') && 'fix' || '' }}"
            )
            assert order(report) < order(steps["Sign in to Azure with OIDC"])
            for name in (
                "Run the installed sample with Azure OpenAI",
                "Record bounded evidence and independently check owner scope",
            ):
                assert '--fork "$FORK" --openclaw "$RUNNER_TEMP/gateway"' in steps[name]["run"]


def test_scripted_openclaw_comparison_has_no_model_or_repository_authority():
    job = workflow("docker-live.yml")["jobs"]["openclaw-comparison"]
    assert job["if"] == (
        "github.event_name == 'workflow_dispatch' && inputs.openclaw_bicep "
        "&& inputs.openclaw_mode == 'scripted-comparison'"
    )
    assert job["permissions"] == {} and "environment" not in job
    assert "secrets." not in str(job) and "github.token" not in str(job)
    assert job["strategy"]["matrix"]["source"] == ["main", "early", "both", "ping"]
    assert job["env"]["FORK"] == "${{ matrix.source }}"
    steps = job["steps"]
    assert steps[0]["with"]["persist-credentials"] is False
    assert "--scripted-retry" in steps[-1]["run"]
    assert "--mode model" not in str(steps)
    assert "check-trial.mjs" in steps[-1]["run"]


def test_combined_restart_shares_the_scripted_comparison_image():
    jobs = workflow("docker-live.yml")["jobs"]
    image = jobs["openclaw-comparison"]["env"]["BICEP_IMAGE"]
    assert image.startswith("ghcr.io/sokolaidev/maf-extensions/bicep-avm@sha256:")
    model = jobs["openclaw-bicep-model"]
    pin = next(step for step in model["steps"] if "resolve_branch_image.py" in step.get("run", ""))
    assert pin["env"]["COMPARISON_IMAGE"] == image
    assert 'if [ "$FORK" = both ]; then' in pin["run"]
    assert 'image="$COMPARISON_IMAGE"' in pin["run"].split("else")[0]
    assert "resolve_branch_image.py bicep-avm" in pin["run"].split("else")[1]


@pytest.mark.skipif(sys.platform == "win32", reason="Hosted comparison uses Bash")
@pytest.mark.parametrize("fault", ["none", "missing-wire", "bad-check"])
def test_scripted_comparison_checks_every_timing_before_exiting(tmp_path, fault):
    step = workflow("docker-live.yml")["jobs"]["openclaw-comparison"]["steps"][-1]
    stubs = """
    uv() {
      local output="${!#}"
      mkdir -p "$output"
      if [ "$FAULT" != missing-wire ] || [ "$output" != ./immediate ]; then
        touch "$output/wire.log"
      fi
      if [ "$output" = ./earlyrepeat ]; then return 1; fi
    }
    node() {
      echo "checked $3 $5"
      [ "$FAULT" != bad-check ] || [ "$3" != immediate ]
    }
    """
    result = subprocess.run(
        ["bash", "-c", stubs + step["run"]],
        cwd=tmp_path,
        env={
            **os.environ,
            "RUNNER_TEMP": ".",
            "FORK": "both",
            "BICEP_IMAGE": "test",
            "FAULT": fault,
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == (0 if fault == "none" else 1)
    assert "checked earlyrepeat 1" in result.stdout
    assert "checked expiry 0" in result.stdout
    assert "checked ready 0" in result.stdout
    assert "checked directory 0" in result.stdout
    assert "checked direct 0" in result.stdout
    if fault != "missing-wire":
        assert "checked immediate 0" in result.stdout
