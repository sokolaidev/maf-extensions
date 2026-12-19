"""Monitor dispatches require current-attempt evidence and security authorization."""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import dispatch_image_remediation as dispatch  # noqa: E402

if "pytest" in sys.modules:
    import pytest

    pytestmark = pytest.mark.workflow

ENV = {
    "GITHUB_REPOSITORY": dispatch.REPOSITORY,
    "GITHUB_REF": "refs/heads/main",
    "GITHUB_RUN_ID": "123",
    "GITHUB_RUN_ATTEMPT": "1",
    "MONITOR_EVIDENCE_ATTEMPT": "1",
    "IMAGE_REMEDIATION_ENABLED": "true",
    "PLATFORM_IMAGE_REMEDIATION_ENABLED": "true",
}


class RemediationDispatchTests(unittest.TestCase):
    def test_each_scope_receives_one_explicit_main_dispatch(self):
        for workflow in dispatch.WORKFLOWS:
            with self.subTest(workflow=workflow):
                with (
                    patch("os.environ", ENV.copy()),
                    patch.object(dispatch.subprocess, "run") as run,
                ):
                    dispatch.dispatch(workflow)
                command = run.call_args_list[0].args[0]
                self.assertEqual(
                    command[:8],
                    [
                        "gh",
                        "workflow",
                        "run",
                        workflow,
                        "--repo",
                        dispatch.REPOSITORY,
                        "--ref",
                        "main",
                    ],
                )
                self.assertEqual(command[8:10], ["--field", "monitor_run_id=123"])
                if workflow == "image-remediation.yml":
                    self.assertEqual(run.call_count, 2)
                    self.assertEqual(
                        run.call_args.args[0], [*command, "--field", "scope=egress-proxy"]
                    )
                else:
                    run.assert_called_once()
                self.assertTrue(run.call_args.kwargs["check"])
                self.assertEqual(run.call_args.kwargs["timeout"], 60)

    def test_only_go_receives_the_failed_release_run(self):
        for workflow in dispatch.WORKFLOWS:
            with (
                patch("os.environ", ENV | {"FAILED_RELEASE_RUN_ID": "321"}),
                patch.object(dispatch.subprocess, "run") as run,
            ):
                dispatch.dispatch(workflow)
            self.assertEqual(
                "failed_release_run_id=321" in run.call_args.args[0],
                workflow == "image-remediation.yml",
            )

    def test_chrome_requests_security_delivery_without_a_package_justification(self):
        with (
            patch("os.environ", ENV.copy()),
            patch.object(dispatch.subprocess, "run") as run,
        ):
            dispatch.dispatch("chrome-image-update.yml")
        self.assertEqual(
            run.call_args.args[0][10:], ["--field", "deliver=true", "--field", "reason=security"]
        )

    def test_disabled_workers_do_not_dispatch(self):
        for workflow, flag in dispatch.WORKFLOWS.items():
            for disabled in ("", "false"):
                with self.subTest(workflow=workflow, disabled=disabled):
                    with (
                        patch("os.environ", ENV | {flag: disabled}),
                        patch.object(dispatch.subprocess, "run") as run,
                    ):
                        dispatch.dispatch(workflow)
                    run.assert_not_called()

    def test_platform_enable_flag_is_independent_of_go_and_chrome(self):
        with (
            patch("os.environ", ENV | {"IMAGE_REMEDIATION_ENABLED": "false"}),
            patch.object(dispatch.subprocess, "run") as run,
        ):
            dispatch.dispatch("platform-image-remediation.yml")
        run.assert_called_once()

    def test_fork_and_non_main_dispatches_are_rejected(self):
        for change in (
            {"GITHUB_REPOSITORY": "someone/maf-extensions"},
            {"GITHUB_REF": "refs/heads/topic"},
        ):
            with self.subTest(change=change):
                with (
                    patch("os.environ", ENV | change),
                    patch.object(dispatch.subprocess, "run") as run,
                ):
                    with self.assertRaisesRegex(ValueError, "trusted main"):
                        dispatch.dispatch("platform-image-remediation.yml")
                run.assert_not_called()

    def test_partial_rerun_refuses_dispatch_before_contacting_github(self):
        for evidence_attempt in ("1", "", "invalid"):
            for workflow in dispatch.WORKFLOWS:
                with (
                    self.subTest(evidence_attempt=evidence_attempt, workflow=workflow),
                    patch(
                        "os.environ",
                        ENV
                        | {
                            "GITHUB_RUN_ATTEMPT": "2",
                            "MONITOR_EVIDENCE_ATTEMPT": evidence_attempt,
                        },
                    ),
                    patch.object(dispatch.subprocess, "run") as run,
                ):
                    with self.assertRaisesRegex(ValueError, "rerun all monitor jobs"):
                        dispatch.dispatch(workflow)
                run.assert_not_called()

    def test_full_rerun_dispatches_after_regenerating_evidence(self):
        for workflow in dispatch.WORKFLOWS:
            with (
                self.subTest(workflow=workflow),
                patch(
                    "os.environ",
                    ENV | {"GITHUB_RUN_ATTEMPT": "2", "MONITOR_EVIDENCE_ATTEMPT": "2"},
                ),
                patch.object(dispatch.subprocess, "run") as run,
            ):
                dispatch.dispatch(workflow)
            self.assertEqual(run.call_count, 2 if workflow == "image-remediation.yml" else 1)

    def test_missing_or_invalid_current_attempt_refuses_dispatch(self):
        for attempt in ("", "0", "invalid"):
            with (
                self.subTest(attempt=attempt),
                patch(
                    "os.environ",
                    ENV | {"GITHUB_RUN_ATTEMPT": attempt, "MONITOR_EVIDENCE_ATTEMPT": attempt},
                ),
                patch.object(dispatch.subprocess, "run") as run,
            ):
                with self.assertRaisesRegex(ValueError, "rerun all monitor jobs"):
                    dispatch.dispatch("platform-image-remediation.yml")
            run.assert_not_called()

    def test_api_failure_is_not_reported_as_success(self):
        with (
            patch("os.environ", ENV.copy()),
            patch.object(
                dispatch.subprocess, "run", side_effect=subprocess.CalledProcessError(1, ["gh"])
            ),
            patch("builtins.print") as printed,
        ):
            with self.assertRaises(subprocess.CalledProcessError):
                dispatch.dispatch("platform-image-remediation.yml")
        printed.assert_not_called()


class MonitorCompletionTests(unittest.TestCase):
    def run_record(self, **change):
        return {
            "id": 123,
            "path": ".github/workflows/container-image-monitor.yml",
            "head_branch": "main",
            "head_repository": {"full_name": dispatch.REPOSITORY},
            "event": "workflow_dispatch",
            "status": "completed",
            "conclusion": "failure",
        } | change

    def test_manual_run_does_not_wait(self):
        with patch.object(dispatch.subprocess, "check_output") as request:
            dispatch.wait_for_monitor("")
        request.assert_not_called()

    def test_waits_for_parent_then_allows_evidence_validation_despite_vulnerabilities(self):
        responses = [
            self.run_record(status="in_progress", conclusion=None),
            self.run_record(),
        ]
        with (
            patch.object(
                dispatch.subprocess, "check_output", side_effect=[json.dumps(r) for r in responses]
            ) as request,
            patch.object(dispatch.time, "sleep") as sleep,
        ):
            dispatch.wait_for_monitor("123")
        self.assertEqual(request.call_count, 2)
        sleep.assert_called_once_with(10)

    def test_wrong_source_or_abnormal_completion_refuses_acquisition(self):
        for change in (
            {"id": 456},
            {"path": ".github/workflows/other.yml"},
            {"head_branch": "topic"},
            {"head_repository": {"full_name": "someone/repo"}},
            {"event": "pull_request"},
            {"conclusion": "cancelled"},
        ):
            with (
                self.subTest(change=change),
                patch.object(
                    dispatch.subprocess,
                    "check_output",
                    return_value=json.dumps(self.run_record(**change)),
                ),
            ):
                with self.assertRaises(ValueError):
                    dispatch.wait_for_monitor("123")

    def test_stalled_parent_times_out(self):
        with (
            patch.object(
                dispatch.subprocess,
                "check_output",
                return_value=json.dumps(self.run_record(status="in_progress", conclusion=None)),
            ),
            patch.object(dispatch.time, "monotonic", side_effect=[0, 601]),
        ):
            with self.assertRaises(TimeoutError):
                dispatch.wait_for_monitor("123")

    def test_api_failure_propagates(self):
        with patch.object(
            dispatch.subprocess,
            "check_output",
            side_effect=subprocess.CalledProcessError(1, ["gh"]),
        ):
            with self.assertRaises(subprocess.CalledProcessError):
                dispatch.wait_for_monitor("123")


if __name__ == "__main__":
    unittest.main()
