"""Remediation dispatch requires complete monitoring evidence and reports handoff failures."""

from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"
pytestmark = pytest.mark.workflow


def workflow(name):
    return yaml.safe_load((WORKFLOWS / f"{name}.yml").read_text(encoding="utf-8"))


def test_one_daily_schedule_starts_the_monitor_and_source_scan():
    coordinator = workflow("daily-image-schedule")
    assert coordinator[True] == {"schedule": [{"cron": "0 4 * * *"}]}
    assert coordinator["jobs"]["daily"]["permissions"] == {}
    assert "CONTAINER_IMAGE_MONITOR_ENABLED" not in coordinator["jobs"]["daily"]["if"]

    daily = coordinator["name"]
    for name in ("container-image-monitor", "image-security"):
        triggers = workflow(name)[True]
        assert "schedule" not in triggers
        assert daily in triggers["workflow_run"]["workflows"]
        assert triggers["workflow_run"]["types"] == ["completed"]
        assert triggers["workflow_run"]["branches"] == ["main"]

    monitor = workflow("container-image-monitor")
    assert "workflow_dispatch" in monitor[True]
    upstreams = ("container-image-release", "container-image-recover", "daily-image-schedule")
    assert set(monitor[True]["workflow_run"]["workflows"]) == {
        workflow(upstream)["name"] for upstream in upstreams
    }
    begin = monitor["jobs"]["begin"]["if"]
    assert "vars.CONTAINER_IMAGE_MONITOR_ENABLED == 'true'" in begin
    assert "github.event_name == 'workflow_dispatch'" in begin
    assert "github.event.workflow_run.head_repository.full_name == github.repository" in begin
    for upstream in upstreams:
        assert f"github.event.workflow_run.path == '.github/workflows/{upstream}.yml'" in begin
    assert "github.event.workflow_run.event == 'schedule'" in begin


def test_monitor_dispatches_workers_after_healthy_or_vulnerability_only_results():
    monitor = workflow("container-image-monitor")
    job = monitor["jobs"]["remediate"]
    assert job["needs"] == ["finish", "result"]
    assert "always()" in job["if"]
    assert "needs.finish.result == 'success'" in job["if"]
    assert (
        "(needs.result.result == 'success' || needs.result.outputs.vulnerability_only == 'true')"
        in job["if"]
    )
    assert "github.repository == 'sokolaidev/maf-extensions'" in job["if"]
    assert "refs/heads/main" in job["if"]
    assert job["permissions"] == {"contents": "read", "actions": "write"}
    assert job["strategy"]["fail-fast"] is False
    assert job["strategy"]["matrix"]["workflow"] == [
        "chrome-image-update.yml",
        "image-remediation.yml",
        "platform-image-remediation.yml",
    ]
    assert job["steps"][-1]["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert (
        job["steps"][-1]["run"]
        == 'python3 scripts/dispatch_image_remediation.py dispatch "$WORKFLOW"'
    )
    finish = monitor["jobs"]["finish"]
    assert finish["outputs"]["evidence_attempt"] == "${{ steps.finish.outputs.evidence_attempt }}"
    delivery = next(step for step in finish["steps"] if step.get("id") == "finish")
    commands = delivery["run"].splitlines()
    assert "container_release_monitor.py finish" in commands[0]
    assert commands[1] == 'echo "evidence_attempt=$GITHUB_RUN_ATTEMPT" >> "$GITHUB_OUTPUT"'
    assert job["steps"][-1]["env"]["MONITOR_EVIDENCE_ATTEMPT"] == (
        "${{ needs.finish.outputs.evidence_attempt }}"
    )
    failure = monitor["jobs"]["report-remediation-failure"]
    assert failure["needs"] == "remediate"
    assert "rerun all monitor jobs" in failure["steps"][-1]["run"]
    assert "retry that job" not in failure["steps"][-1]["run"]
    assert failure["if"] == "always() && needs.remediate.result == 'failure'"
    assert (
        "--marker '<!-- image-remediation-dispatch-failure-tracker -->'"
        in (failure["steps"][-1]["run"])
    )


@pytest.mark.parametrize(
    "name", ["chrome-image-update", "image-remediation", "platform-image-remediation"]
)
def test_dispatched_remediation_has_no_duplicate_completion_listener(name):
    worker = workflow(name)
    assert worker["concurrency"]["queue"] == "max"
    assert worker["concurrency"]["cancel-in-progress"] is False
    assert set(worker[True]) == {"workflow_dispatch"}
    first = "update" if name == "chrome-image-update" else "acquire"
    assert f"needs.{first}.result != 'skipped'" in worker["jobs"]["report-attention"]["if"]
    acquire = worker["jobs"]["update" if name == "chrome-image-update" else "acquire"]
    assert "refs/heads/main" in acquire["if"]
    assert "github.repository == 'sokolaidev/maf-extensions'" in acquire["if"]
    steps = acquire["steps"]
    wait = next(i for i, step in enumerate(steps) if step.get("run", "").endswith(".py wait"))
    collect = next(i for i, step in enumerate(steps) if step.get("id") == "acquire")
    assert wait < collect
    assert "concurrency" not in acquire
    assert steps[wait]["env"]["MONITOR_RUN_ID"] == "${{ inputs.monitor_run_id }}"
    assert worker[True]["workflow_dispatch"]["inputs"]["monitor_run_id"]["default"] == ""


def test_release_tracking_skips_disabled_monitor_completions():
    condition = workflow("image-release-needed")["jobs"]["reconcile"]["if"]
    assert "github.event_name == 'workflow_dispatch'" in condition
    assert "github.event.workflow_run.path != '.github/workflows/container-image-monitor.yml'" in (
        condition
    )
    assert "vars.CONTAINER_IMAGE_MONITOR_ENABLED == 'true'" in condition
