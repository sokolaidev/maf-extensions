"""Dispatch remediation and wait for its triggering monitor to finish."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import time

REPOSITORY = "sokolaidev/maf-extensions"
WORKFLOWS = {
    "chrome-image-update.yml": "IMAGE_REMEDIATION_ENABLED",
    "image-remediation.yml": "IMAGE_REMEDIATION_ENABLED",
    "platform-image-remediation.yml": "PLATFORM_IMAGE_REMEDIATION_ENABLED",
}


def dispatch(workflow: str) -> None:
    """Dispatch one trusted-main worker only after this attempt delivered evidence."""
    if (
        os.environ.get("GITHUB_REPOSITORY") != REPOSITORY
        or os.environ.get("GITHUB_REF") != "refs/heads/main"
    ):
        raise ValueError("Remediation dispatch requires the trusted main branch")
    if os.environ.get(WORKFLOWS[workflow]) != "true":
        print(f"{workflow} is disabled.")
        return
    run_id = os.environ["GITHUB_RUN_ID"]
    if not re.fullmatch(r"[1-9][0-9]*", run_id):
        raise ValueError("Invalid triggering monitor run ID")
    attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "")
    if (
        not re.fullmatch(r"[1-9][0-9]*", attempt)
        or os.environ.get("MONITOR_EVIDENCE_ATTEMPT") != attempt
    ):
        raise ValueError(
            "Monitor evidence belongs to another attempt; rerun all monitor jobs "
            "or dispatch a new monitor run"
        )
    command = [
        "gh",
        "workflow",
        "run",
        workflow,
        "--repo",
        REPOSITORY,
        "--ref",
        "main",
        "--field",
        f"monitor_run_id={run_id}",
    ]
    if workflow == "chrome-image-update.yml":
        command += ["--field", "deliver=true", "--field", "reason=security"]
    if workflow == "image-remediation.yml" and (release := os.environ.get("FAILED_RELEASE_RUN_ID")):
        if not re.fullmatch(r"[1-9][0-9]*", release):
            raise ValueError("Invalid failed release run ID")
        command += ["--field", f"failed_release_run_id={release}"]
    subprocess.run(command, check=True, timeout=60)
    if workflow == "image-remediation.yml":
        subprocess.run([*command, "--field", "scope=egress-proxy"], check=True, timeout=60)
    print(f"Dispatched {workflow} on main.")


def wait_for_monitor(run_id: str, *, timeout: float = 600) -> None:
    """Wait outside catalogue locks; acquisition still authenticates delivered evidence."""
    if not run_id:
        return
    if not re.fullmatch(r"[1-9][0-9]*", run_id):
        raise ValueError("Invalid triggering monitor run ID")
    deadline = time.monotonic() + timeout
    while True:
        run = json.loads(
            subprocess.check_output(
                ["gh", "api", f"repos/{REPOSITORY}/actions/runs/{run_id}"],
                text=True,
                timeout=60,
            )
        )
        if (
            run.get("id") != int(run_id)
            or run.get("path") != ".github/workflows/container-image-monitor.yml"
            or run.get("head_branch") != "main"
            or run.get("head_repository", {}).get("full_name") != REPOSITORY
            or run.get("event") not in {"schedule", "workflow_dispatch", "workflow_run"}
        ):
            raise ValueError("Trigger does not identify trusted main monitoring")
        if run.get("status") == "completed":
            if run.get("conclusion") not in {"success", "failure"}:
                raise ValueError("Triggering monitor did not complete normally")
            print(f"Monitor {run_id} completed; acquisition will verify its evidence.")
            return
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Monitor {run_id} did not finish before the acquisition deadline")
        time.sleep(10)


def main() -> None:
    """Dispatch one worker or wait before that worker acquires evidence."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("dispatch").add_argument("workflow", choices=WORKFLOWS)
    commands.add_parser("wait")
    args = parser.parse_args()
    if args.command == "dispatch":
        dispatch(args.workflow)
    else:
        wait_for_monitor(os.environ.get("MONITOR_RUN_ID", ""))


if __name__ == "__main__":
    main()
