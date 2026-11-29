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
    monitor = coordinator["jobs"]["monitor"]
    assert "vars.CONTAINER_IMAGE_MONITOR_ENABLED == 'true'" in monitor["if"]
    assert monitor["permissions"] == {"actions": "write"}
    assert [step["run"] for step in monitor["steps"]] == [
        'gh workflow run container-image-monitor.yml --repo "$GITHUB_REPOSITORY" --ref main'
    ]
    assert "schedule" not in workflow("container-image-monitor")[True]
    scan = workflow("image-security")[True]
    assert "schedule" not in scan
    assert scan["workflow_run"] == {
        "workflows": [coordinator["name"]],
        "types": ["completed"],
        "branches": ["main"],
    }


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
    acquire = worker["jobs"]["update" if name == "chrome-image-update" else "acquire"]
    assert "workflow_run.conclusion" not in acquire["if"]
