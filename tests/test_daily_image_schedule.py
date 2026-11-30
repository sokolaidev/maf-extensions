"""The daily scan and monitor start independently. Remediation consumes completed monitoring."""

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


@pytest.mark.parametrize(
    "name", ["chrome-image-update", "image-remediation", "platform-image-remediation"]
)
def test_daily_remediation_starts_once_after_monitor_completion(name):
    worker = workflow(name)
    assert worker["concurrency"]["queue"] == "max"
    assert worker["concurrency"]["cancel-in-progress"] is False
    assert set(worker[True]) == {"workflow_dispatch", "workflow_run"}
    assert worker[True]["workflow_run"] == {
        "workflows": [workflow("container-image-monitor")["name"]],
        "types": ["completed"],
        "branches": ["main"],
    }
    first = "update" if name == "chrome-image-update" else "acquire"
    condition = worker["jobs"][first]["if"]
    assert "workflow_run.conclusion" not in condition
    assert "vars.CONTAINER_IMAGE_MONITOR_ENABLED == 'true'" in condition
    assert f"needs.{first}.result != 'skipped'" in worker["jobs"]["report-attention"]["if"]


def test_release_tracking_skips_disabled_monitor_completions():
    condition = workflow("image-release-needed")["jobs"]["reconcile"]["if"]
    assert "github.event_name == 'workflow_dispatch'" in condition
    assert "github.event.workflow_run.path != '.github/workflows/container-image-monitor.yml'" in (
        condition
    )
    assert "vars.CONTAINER_IMAGE_MONITOR_ENABLED == 'true'" in condition
