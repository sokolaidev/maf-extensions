"""Exercise issue migration, recovery and alert delivery across reporter boundaries."""

from __future__ import annotations

import copy
import io
import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from contextlib import ExitStack, redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import check_container_monitor_result as monitor_gate  # noqa: E402
import chrome_update_security as chrome_security  # noqa: E402
import image_release_needed as release  # noqa: E402
import image_security_issue as shared  # noqa: E402
import plan_go_remediation as go  # noqa: E402
import plan_platform_remediation as platform  # noqa: E402
import report_remediation_attention as attention  # noqa: E402
import report_workflow_failure as workflow  # noqa: E402

BOT = {"login": "github-actions[bot]"}
RUN = {"run_started_at": "2026-01-01T00:00:00Z", "name": "Image security", "head_sha": "a" * 40}
FINDING = {"id": "CVE-test", "severity": "High", "fix": {"state": "unknown", "versions": []}}


def observe(issue, lane, signals, *, active=True, related=None, content="Evidence"):
    payload = shared.update(
        issue, "antivirus", lane, content, signals, active=active, related=related
    )
    if issue is None:
        assert payload is not None
        return {"number": 1, "state": "open", "user": BOT, **payload}
    return issue | (payload or {})


def scan(run_id, *, clean=False):
    return {
        "antivirus": {
            "build.json": {"profile": "antivirus", "run_id": run_id, "run_attempt": "1"},
            "assessment.json": {
                "assessedAt": (
                    datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=int(run_id))
                ).isoformat(),
                "outcome": "clean" if clean else "vulnerable",
                "findings": [] if clean else [FINDING],
            },
            "grype.json": {
                "matches": []
                if clean
                else [
                    {
                        "vulnerability": FINDING,
                        "artifact": {"id": "pkg", "name": "python", "version": "3.14.10"},
                    }
                ],
            },
        }
    }


class IssueAPI:
    def __init__(self):
        self.items = []
        self.comments = []
        self.writes = []

    def pages(self, endpoint):
        return copy.deepcopy(self.comments if "/comments" in endpoint else self.items)

    def request(self, endpoint, *, method, payload):
        value = json.loads(payload)
        self.writes.append((endpoint, method, value))
        if endpoint.endswith("/comments"):
            self.comments.append({**value, "user": BOT})
        elif method == "POST":
            self.items.append(
                {"number": len(self.items) + 1, "state": "open", "user": BOT, **value}
            )
        else:
            number = int(endpoint.rsplit("/", 1)[1])
            next(item for item in self.items if item["number"] == number).update(value)
        return b"{}"

    def gh(self, endpoint, *args, body=None):
        if body is None:
            return json.dumps([self.pages(endpoint)])
        method = "PATCH" if "PATCH" in args else "POST"
        return self.request(endpoint, method=method, payload=json.dumps(body)).decode()


class TestImageIssueReporting(unittest.TestCase):
    def test_delayed_remediation_cannot_replace_or_clear_newer_findings(self):
        image = {
            "profile": "antivirus",
            "imageId": "id",
            "registryDigest": "published",
            "version": "1.0.0",
            "delivery": "complete",
        }
        snapshot = SimpleNamespace(
            catalogue={"current": {"antivirus": "key"}, "releases": {"key": image}}
        )
        for kind in ("go", "platform", "chrome"):
            api = IssueAPI()
            with (
                self.subTest(kind=kind),
                patch.object(attention, "gh", api.gh),
                patch.object(attention.History, "head", return_value=snapshot),
            ):
                for number, (second, issue) in enumerate(
                    [(3, "CVE-new"), (2, "CVE-old"), (1, None)], 1
                ):
                    at = f"2026-01-01T00:00:0{second}Z"
                    if kind == "chrome":
                        values = {
                            "receipt.json": {
                                "acquiredAt": at,
                                "package": {"version": "157.0.0.1-1"},
                            },
                            "delivery-requirement.json": {"kind": "security", "reason": issue}
                            if issue
                            else {"status": "no-security-fix"},
                        }
                    else:
                        row = FINDING | {
                            "profile": "antivirus",
                            "imageId": "id",
                            "id": issue,
                            "installed": "1",
                        }
                        values = {
                            "plan.json": {
                                "schemaVersion": 1,
                                "evidence": [image | {"assessedAt": at}],
                                "findings": [row] if issue else [],
                            }
                        }
                    attention.notify(kind, RUN, values, "example/repo", str(number), "1")
                self.assertEqual(len(api.writes), 1)
                self.assertIn("CVE-new", api.items[0]["body"])

    def test_clean_plan_blocks_older_findings_without_an_issue(self):
        image = {
            "profile": "antivirus",
            "imageId": "id",
            "registryDigest": "published",
            "version": "1.0.0",
            "delivery": "complete",
        }
        snapshot = SimpleNamespace(
            catalogue={"current": {"antivirus": "key"}, "releases": {"key": image}}
        )
        api = IssueAPI()
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(attention, "gh", api.gh),
            patch.object(attention.History, "head", return_value=snapshot),
        ):
            for kind in ("go", "platform"):
                output = Path(directory) / attention.order_artifact(kind) / "scan-order.json"
                ordering = {"egress-proxy": ("2026-01-01T00:00:09+00:00", 9, 1)}
                for number, second in enumerate((3, 2, 4), 1):
                    at = f"2026-01-01T00:00:0{second}Z"
                    row = FINDING | {"profile": "antivirus", "imageId": "id", "installed": "1"}
                    values = {
                        "plan.json": {
                            "schemaVersion": 1,
                            "evidence": [image | {"assessedAt": at}],
                            "findings": [] if second == 3 else [row],
                        }
                    }
                    with patch.object(
                        attention, "retained_order", return_value=ordering.copy()
                    ) as read:
                        attention.notify(
                            kind, RUN, values, "example/repo", str(number), "1", checkpoint=output
                        )
                    read.assert_called_once_with("example/repo", kind)
                    ordering = {
                        k: tuple(v)
                        for k, v in json.loads(output.read_text("utf-8"))["observations"].items()
                    }
                    self.assertIn("egress-proxy", ordering)
                    self.assertEqual(len(api.items), int(second == 4))
                api.items.clear()

    def test_clean_scan_after_closure_prevents_delayed_successor_across_checkpoints(self):
        api = IssueAPI()
        ordering = {"graphviz": ("2026-01-01T00:00:09+00:00", 9, 1)}
        historical = None
        with tempfile.TemporaryDirectory() as directory, patch.object(attention, "gh", api.gh):
            output = Path(directory) / "scan-order.json"
            sequence = (("1", False), ("3", True), ("2", False), ("4", False), ("4", False))
            for run_id, clean in sequence:
                values = scan(run_id, clean=clean)
                with patch.object(attention, "retained_order", return_value=ordering.copy()):
                    current = attention.retain_scan_order(
                        "example/repo", values, run_id, "1", output
                    )
                attention.notify(
                    "scan", RUN, values, "example/repo", run_id, "1", scan_order=current
                )
                ordering = {
                    key: tuple(value)
                    for key, value in json.loads(output.read_text("utf-8"))["observations"].items()
                }
                if run_id == "1":
                    api.items[0]["state"] = "closed"
                    historical = copy.deepcopy(api.items[0])
                elif run_id in {"2", "3"}:
                    self.assertEqual(len(api.items), 1)
                    self.assertEqual(api.items[0], historical)
            self.assertEqual(ordering["graphviz"], ("2026-01-01T00:00:09+00:00", 9, 1))
        self.assertEqual(len(api.items), 2)
        self.assertEqual(api.items[0], historical)
        self.assertEqual(api.items[1]["state"], "open")
        self.assertEqual(api.comments, [])

    def test_checkpoint_survives_failed_notification_and_allows_equal_retry(self):
        api = IssueAPI()
        values = scan("2")
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "image-security-scan-order" / "scan-order.json"
            with (
                patch.object(attention, "collect", return_value=(RUN, values)),
                patch.object(attention, "retained_order", return_value={}),
                patch.object(attention, "notify", side_effect=OSError("Issue write failed")),
                patch.object(sys, "argv", ["report_remediation_attention.py", "--kind", "scan"]),
                patch(
                    "os.environ",
                    {
                        "GITHUB_REPOSITORY": "example/repo",
                        "GITHUB_RUN_ID": "2",
                        "GITHUB_RUN_ATTEMPT": "1",
                        "RUNNER_TEMP": directory,
                    },
                ),
                self.assertRaises(OSError),
            ):
                attention.main()
            checkpoint = json.loads(output.read_text("utf-8"))
            ordering = {key: tuple(value) for key, value in checkpoint["observations"].items()}
            with patch.object(attention, "gh", api.gh):
                attention.notify("scan", RUN, values, "example/repo", "2", "1", scan_order=ordering)
        self.assertEqual(len(api.items), 1)
        self.assertEqual(api.items[0]["state"], "open")

    def test_scan_checkpoint_requires_trusted_producer_and_roundtrips_observations(self):
        observation = ("2026-01-01T00:00:03+00:00", 3, 1)
        checkpoint = {
            "schemaVersion": 1,
            "repository": "example/repo",
            "runId": 3,
            "runAttempt": 1,
            "observations": {"antivirus": list(observation)},
        }
        artifact = {
            "id": 7,
            "name": attention.order_artifact("scan"),
            "created_at": "2026-01-01T00:00:04Z",
            "expired": False,
            "size_in_bytes": 1000,
            "workflow_run": {"id": 3},
        }
        source = {
            "head_branch": "main",
            "head_repository": {"full_name": "example/repo"},
            "event": "workflow_dispatch",
            "path": ".github/workflows/image-security.yml",
            "run_attempt": 1,
        }

        def download(args, *, stdout, check):
            self.assertTrue(check)
            self.assertTrue(args[-1].endswith("/7/zip"))
            with zipfile.ZipFile(stdout, "w") as archive:
                archive.writestr("scan-order.json", json.dumps(checkpoint))

        for change in (
            {},
            {"head_branch": "topic"},
            {"head_repository": {"full_name": "attacker/repo"}},
            {"event": "pull_request"},
            {"path": ".github/workflows/other.yml"},
        ):
            with self.subTest(change=change):

                def gh(endpoint, *args):
                    return json.dumps(
                        [{"artifacts": [artifact]}]
                        if "/artifacts?" in endpoint
                        else source | change
                    )

                with (
                    patch.object(attention, "gh", gh),
                    patch.object(attention.subprocess, "run", side_effect=download) as fetch,
                ):
                    actual = attention.retained_order("example/repo", "scan")
                self.assertEqual(actual, {} if change else {"antivirus": observation})
                self.assertEqual(fetch.call_count, 0 if change else 1)

        original = copy.deepcopy(checkpoint)
        for damage in (
            {"repository": "other/repo"},
            {"runId": 99},
            {"runAttempt": 2},
            {"observations": {"antivirus": ["2026-01-01T00:00:03Z", True, 1]}},
            {"observations": {"antivirus": ["2026-01-01T00:00:03", 3, 1]}},
        ):
            with self.subTest(damage=damage):
                checkpoint = original | damage
                with (
                    patch.object(
                        attention,
                        "gh",
                        side_effect=lambda endpoint, *args: json.dumps(
                            [{"artifacts": [artifact]}] if "/artifacts?" in endpoint else source
                        ),
                    ),
                    patch.object(attention.subprocess, "run", side_effect=download),
                    self.assertRaises(ValueError),
                ):
                    attention.retained_order("example/repo", "scan")

    def test_invalid_scan_evidence_fails_before_writing_order(self):
        for damage in ("findings", "profile", "timezone"):
            with self.subTest(damage=damage), tempfile.TemporaryDirectory() as directory:
                values = scan("2", clean=True)
                if damage == "findings":
                    values["antivirus"]["grype.json"] = scan("2")["antivirus"]["grype.json"]
                elif damage == "profile":
                    values["antivirus"]["build.json"]["profile"] = "graphviz"
                else:
                    values["antivirus"]["assessment.json"]["assessedAt"] = "2026-01-01T00:00:02"
                output = Path(directory) / "scan-order.json"
                with (
                    patch.object(attention, "retained_order", return_value={}),
                    self.assertRaises(ValueError),
                ):
                    attention.retain_scan_order("example/repo", values, "2", "1", output)
                self.assertFalse(output.exists())

    def test_closed_reports_create_one_successor_across_reporters(self):
        for kind in ("scan", "platform", "go", "chrome"):
            for reason in ("completed", "not_planned"):
                with self.subTest(kind=kind, reason=reason):
                    api = IssueAPI()
                    historical = observe(None, "release", {"finding:historical"}) | {
                        "state": "closed",
                        "state_reason": reason,
                    }
                    api.items.append(copy.deepcopy(historical))
                    values = (
                        scan("2")
                        if kind == "scan"
                        else {
                            "receipt.json": {"before": "157", "package": {"version": "158"}},
                            "delivery-requirement.json": {"kind": "security"},
                        }
                        if kind == "chrome"
                        else {
                            "plan.json": {
                                "findings": [
                                    FINDING
                                    | {
                                        "profile": "antivirus",
                                        "component": "python",
                                        "installed": "1",
                                        "status": "unsupported-component",
                                    }
                                ]
                            }
                        }
                    )
                    if kind == "chrome":
                        historical["body"] = historical["body"].replace(
                            "antivirus", "document-export"
                        )
                        api.items[0] = copy.deepcopy(historical)
                    with patch.object(attention, "gh", api.gh):
                        attention.notify(kind, RUN, values, "example/repo", "2", "1")
                        attention.notify(kind, RUN, values, "example/repo", "2", "1")
                    self.assertEqual(len(api.items), 2)
                    self.assertEqual(api.items[0], historical)
                    self.assertEqual(api.items[1]["state"], "open")
                    self.assertEqual(set(shared.lanes(api.items[1])), {kind})
                    self.assertNotIn("Earlier report: #1", api.items[1]["body"])
                    self.assertEqual(api.comments, [])
                    self.assertEqual(len(api.writes), 1)

    def test_release_refreshes_issue_selection_after_evidence_collection(self):
        api = IssueAPI()
        state = {
            "resolved": False,
            "currentVersion": "0.1.0",
            "currentDigest": "sha256:" + "a" * 64,
            "releaseEvidence": "release",
            "status": "Blocked on remediation",
            "reasons": {"vulnerabilities": {"findings": [FINDING], "evidence": "monitor"}},
        }
        release.reconcile(api, "antivirus", state, None)
        api.writes.clear()
        state["reasons"]["vulnerabilities"]["findings"].append(FINDING | {"id": "CVE-new"})
        snapshot = SimpleNamespace(
            reference="stable",
            catalogue={
                "current": {"antivirus": "current"},
                "releases": {"current": {"sourceCommit": "a" * 40}},
            },
        )

        def baseline(*_):
            api.items[0]["state"] = "closed"
            return {}

        with ExitStack() as stack:
            for name, value in (
                ("package_requirements", {}),
                ("candidates", {}),
                ("changed_inputs", []),
                ("git", "a" * 40),
                ("desired", state),
                ("GitHub", api),
            ):
                stack.enter_context(patch.object(release, name, return_value=value))
            stack.enter_context(patch.object(release, "baseline", side_effect=baseline))
            stack.enter_context(patch.object(release.History, "head", return_value=snapshot))
            stack.enter_context(patch.object(sys, "argv", ["image_release_needed.py"]))
            stack.enter_context(
                patch(
                    "os.environ",
                    {
                        "GITHUB_REPOSITORY": release.REPOSITORY,
                        "GITHUB_REF": "refs/heads/main",
                        "GITHUB_EVENT_NAME": "workflow_run",
                    },
                )
            )
            release.main()
            historical = copy.deepcopy(api.items[0])
            release.main()
        self.assertEqual(len(api.items), 2)
        self.assertEqual(api.items[0], historical)
        self.assertEqual(api.items[1]["state"], "open")
        self.assertEqual(api.comments, [])
        self.assertEqual(len(api.writes), 1)
        self.assertEqual(api.writes[0][0], f"repos/{release.REPOSITORY}/issues")
        self.assertEqual(api.writes[0][1], "POST")

    def test_profile_selection_observes_closure_during_another_profile_write(self):
        api = IssueAPI()
        graphviz = observe(None, "platform", {"finding:old"})
        graphviz["body"] = graphviz["body"].replace("antivirus", "graphviz")
        antivirus = observe(None, "platform", {"finding:CVE-test"}) | {"number": 2}
        api.items = [graphviz, antivirus]

        def gh(endpoint, *args, body=None):
            if endpoint.endswith("/2") and "PATCH" in args:
                api.items[0]["state"] = "closed"
            return api.gh(endpoint, *args, body=body)

        values = {
            "plan.json": {
                "findings": [
                    FINDING
                    | {
                        "profile": profile,
                        "component": "python",
                        "installed": "1",
                        "status": "unsupported-component",
                    }
                    for profile in ("antivirus", "graphviz")
                ]
            }
        }
        with patch.object(attention, "gh", gh):
            attention.notify("platform", RUN, values, "example/repo", "2", "1")
        self.assertEqual(len(api.items), 3)
        self.assertEqual(api.items[0]["state"], "closed")
        self.assertEqual(api.items[2]["state"], "open")
        self.assertTrue(all(not endpoint.endswith("/1") for endpoint, _, _ in api.writes))
        self.assertEqual(api.comments, [])

    def test_closed_scan_watermark_blocks_stale_findings_without_opening_issue(self):
        api = IssueAPI()
        with patch.object(attention, "gh", api.gh):
            attention.notify("scan", RUN, scan("3", clean=False), "example/repo", "3", "1")
            attention.notify("scan", RUN, scan("4", clean=True), "example/repo", "4", "1")
            api.items[0]["state"] = "closed"
            historical = copy.deepcopy(api.items)
            writes = len(api.writes)
            attention.notify("scan", RUN, scan("2"), "example/repo", "2", "1")
            attention.notify("scan", RUN, scan("4", clean=True), "example/repo", "4", "1")
            attention.notify("scan", RUN, scan("5", clean=True), "example/repo", "5", "1")
        self.assertEqual(api.items, historical)
        self.assertEqual(len(api.writes), writes)
        self.assertEqual(api.comments, [])

    def test_large_shared_reports_preserve_evidence_state_and_recovery_updates(self):
        tracker = None
        for lane in ("scan", "platform", "go", "chrome"):
            tracker = observe(
                tracker,
                lane,
                {f"finding:{lane}"},
                content=f"[Retained {lane} evidence](https://example.com/{lane})\n" + "x" * 20_000,
            )
            if lane == "scan":
                tracker["body"] = "Maintainer note: investigate exposure.\n\n" + tracker["body"]
        state = {
            "resolved": False,
            "reasons": {"vulnerabilities": {"findings": [FINDING]}},
        }
        content = "<!-- image-release-state\n" + json.dumps(state) + "\n-->\n"
        content += "[Release evidence](https://example.com/release)\n" + "y" * 30_000
        tracker = observe(tracker, "release", {"finding:CVE-test"}, content=content)
        self.assertLessEqual(len(tracker["body"]), 60_000)
        self.assertIn("Maintainer note: investigate exposure.", tracker["body"])
        match = release.STATE.search(tracker["body"])
        assert match is not None
        self.assertEqual(json.loads(match[1]), state)
        self.assertEqual(len(shared.lanes(tracker)), 5)
        for lane in ("scan", "platform", "go", "chrome", "release"):
            self.assertIn(f"https://example.com/{lane}", tracker["body"])
        self.assertEqual(
            observe(tracker, "release", {"finding:CVE-test"}, content=content), tracker
        )
        recovered = observe(tracker, "release", set(), active=False, content="Verified replacement")
        self.assertFalse(shared.lanes(recovered)["release"]["active"])
        self.assertTrue(shared.lanes(recovered)["platform"]["active"])
        self.assertEqual(recovered["state"], "open")

    def test_other_reporter_updates_do_not_duplicate_a_partially_delivered_scan_notice(self):
        api = IssueAPI()
        with patch.object(attention, "gh", api.gh):
            attention.notify("scan", RUN, scan("1"), "example/repo", "1", "1")
        changed = scan("2")
        new_finding = FINDING | {"id": "CVE-new"}
        changed["antivirus"]["assessment.json"]["findings"][0] = new_finding
        changed["antivirus"]["grype.json"]["matches"][0]["vulnerability"] = new_finding

        def interrupted(endpoint, *args, body=None):
            if "PATCH" in args:
                raise OSError("Canonical write failed after the comment")
            return api.gh(endpoint, *args, body=body)

        with patch.object(attention, "gh", interrupted), self.assertRaises(OSError):
            attention.notify("scan", RUN, changed, "example/repo", "2", "1")
        self.assertEqual(len(api.comments), 1)
        api.items[0] = observe(api.items[0], "platform", {"finding:unrelated"})
        with patch.object(attention, "gh", api.gh):
            attention.notify("scan", RUN, changed, "example/repo", "2", "1")
        self.assertEqual(len(api.comments), 1)
        self.assertIn("finding:CVE-new", shared.lanes(api.items[0])["scan"]["signals"])

    def test_equal_scan_retries_only_retirement_already_linked_to_canonical_issue(self):
        api = IssueAPI()
        canonical = observe(None, "scan", {"finding:CVE-test"})
        legacy = {
            "number": 9,
            "state": "open",
            "user": BOT,
            "body": "<!-- image-remediation-attention:antivirus -->",
        }
        api.items = [canonical, legacy]

        def interrupted(endpoint, *args, body=None):
            if endpoint.endswith("/9"):
                raise OSError("Retirement write failed")
            return api.gh(endpoint, *args, body=body)

        with patch.object(attention, "gh", interrupted), self.assertRaises(OSError):
            attention.notify("scan", RUN, scan("2"), "example/repo", "2", "1")
        before = copy.deepcopy(api.items[0])
        api.items.append(legacy | {"number": 10})
        with patch.object(attention, "gh", api.gh):
            attention.notify("scan", RUN, scan("2"), "example/repo", "2", "1")
        self.assertEqual(api.items[0], before)
        self.assertEqual(api.items[1]["state"], "closed")
        self.assertEqual(api.items[2]["state"], "open")
        self.assertEqual(api.comments, [])

    def test_closed_legacy_reports_are_omitted_without_inheriting_old_lanes(self):
        state = {
            "resolved": False,
            "reasons": {"vulnerabilities": {"findings": [FINDING, FINDING | {"id": "CVE-other"}]}},
        }
        legacy = {
            "number": 9,
            "state": "closed",
            "user": BOT,
            "body": "<!-- image-release-needed:antivirus -->\n<!-- image-release-state\n"
            + json.dumps(state)
            + "\n-->",
        }
        remediation = legacy | {
            "number": 10,
            "body": "<!-- image-remediation-attention:antivirus -->",
        }
        selected = shared.select([legacy, remediation], "antivirus")
        self.assertIsNone(selected)
        adopted = observe(selected, "platform", {"finding:CVE-test"}, related=[legacy, remediation])
        self.assertEqual(adopted["state"], "open")
        self.assertNotIn("<!-- image-release-state", adopted["body"])
        self.assertEqual(set(shared.lanes(adopted)), {"platform"})
        self.assertNotIn("Earlier report: #9", adopted["body"])
        self.assertNotIn("Earlier report: #10", adopted["body"])

    def test_release_reconciliation_creates_successor_without_editing_closed_report(self):
        packages = [
            {"package": "one", "minimumVersion": "1.0.0", "reason": "Original reason"},
            {"package": "two", "minimumVersion": "2.0.0", "reason": "Another reason"},
        ]
        state = {
            "resolved": False,
            "currentVersion": "0.1.0",
            "currentDigest": "sha256:" + "a" * 64,
            "releaseEvidence": "release",
            "status": "Package minimum not satisfied",
            "reasons": {"requirements": {"packages": packages}},
        }
        api = IssueAPI()
        release.reconcile(api, "antivirus", state, None)
        api.items[0]["state"] = "closed"
        historical = copy.deepcopy(api.items[0])
        packages[0]["reason"] = "Clarified reason"
        packages.pop()
        release.reconcile(api, "antivirus", state, api.items[0])
        self.assertEqual(api.items[0], historical)
        self.assertEqual(len(api.items), 2)
        self.assertEqual(api.items[1]["state"], "open")
        self.assertIn("Clarified reason", api.items[1]["body"])
        self.assertNotIn("Earlier report: #1", api.items[1]["body"])
        self.assertEqual(api.comments, [])

    def test_stale_scan_cannot_replace_newer_findings_or_recovery(self):
        for current_clean in (False, True):
            with self.subTest(current_clean=current_clean):
                api = IssueAPI()
                with patch.object(attention, "gh", api.gh):
                    attention.notify("scan", RUN, scan("1"), "example/repo", "1", "1")
                    current = scan("3", clean=current_clean)
                    attention.notify("scan", RUN, current, "example/repo", "3", "1")
                    before = copy.deepcopy(api.items)
                    writes = len(api.writes)
                    stale = scan("2", clean=not current_clean)
                    attention.notify("scan", RUN, stale, "example/repo", "2", "1")
                    attention.notify("scan", RUN, current, "example/repo", "3", "1")
                self.assertEqual(api.items, before)
                self.assertEqual(len(api.writes), writes)

    def test_release_requirements_ignore_prose_and_removal_but_detect_new_constraints(self):
        packages = [
            {"package": "one", "minimumVersion": "1.0.0", "reason": "Original reason"},
            {"package": "two", "minimumVersion": "2.0.0", "reason": "Another reason"},
        ]
        state = {"reasons": {"requirements": {"packages": packages}}}
        known = shared.release_signals(state)
        tracker = observe(None, "release", known) | {"state": "closed"}
        packages[0]["reason"] = "Clarified reason"
        packages.pop()
        signals = shared.release_signals(state)
        self.assertLess(signals, known)
        self.assertEqual(observe(tracker, "release", signals)["state"], "closed")
        self.assertIsNone(shared.notice(tracker | {"state": "open"}, signals))
        packages[0]["minimumVersion"] = "1.1.0"
        self.assertEqual(observe(tracker, "release", shared.release_signals(state)), tracker)

    def test_legacy_release_dismissal_survives_partial_remediation_adoption(self):
        state = {
            "resolved": False,
            "reasons": {"vulnerabilities": {"findings": [FINDING, FINDING | {"id": "CVE-other"}]}},
        }
        legacy = {
            "number": 1,
            "state": "closed",
            "body": "<!-- image-release-needed:antivirus -->\n<!-- image-release-state\n"
            + json.dumps(state)
            + "\n-->",
        }
        adopted = observe(legacy, "platform", {"finding:CVE-test"})
        self.assertEqual(adopted["state"], "closed")
        refreshed = observe(adopted, "release", shared.release_signals(state))
        self.assertEqual(refreshed["state"], "closed")
        self.assertEqual(refreshed, legacy)
        state["reasons"]["vulnerabilities"]["findings"].append(FINDING | {"id": "CVE-new"})
        self.assertEqual(observe(refreshed, "release", shared.release_signals(state)), legacy)

    def test_chrome_advisory_signals_ignore_image_identity_and_installed_version(self):
        expected = {
            "evidence": {"version": "1.0.0", "registryDigest": "sha256:" + "a" * 64},
            "after": "158.0.0.1-1",
            "findings": [{"id": "CVE-2026-12345", "severity": "High", "fixedVersion": "158.0.0.1"}],
        }
        values = {
            "receipt.json": {"before": "157.0.0.1-1", "package": {"version": "158.0.0.1-1"}},
            "delivery-requirement.json": chrome_security.requirement(expected),
        }
        api = IssueAPI()
        with patch.object(attention, "gh", api.gh):
            attention.notify("chrome", RUN, values, "example/repo", "1", "1")
            api.items[0]["state"] = "closed"
            expected["evidence"] = {"version": "1.0.1", "registryDigest": "sha256:" + "b" * 64}
            values["receipt.json"]["before"] = "157.0.0.2-1"
            values["delivery-requirement.json"] = chrome_security.requirement(expected)
            attention.notify("chrome", RUN, values, "example/repo", "2", "1")
            self.assertEqual(api.items[0]["state"], "closed")
            self.assertEqual(api.comments, [])
            expected["findings"][0]["severity"] = "Critical"
            values["delivery-requirement.json"] = chrome_security.requirement(expected)
            attention.notify("chrome", RUN, values, "example/repo", "3", "1")
        self.assertEqual(api.items[0]["state"], "closed")
        self.assertEqual(len(api.items), 2)
        self.assertEqual(api.items[1]["state"], "open")
        self.assertEqual(len(api.comments), 1)

    def test_existing_canonical_state_imports_open_legacy_activity(self):
        legacy = {
            "number": 9,
            "state": "open",
            "body": "<!-- image-remediation-attention:antivirus -->",
        }
        for state in ("open", "closed"):
            with self.subTest(state=state):
                canonical = observe(None, "release", {"finding:CVE-test"}) | {"state": state}
                updated = observe(canonical, "release", set(), active=False, related=[legacy])
                if state == "closed":
                    self.assertEqual(updated, canonical)
                else:
                    self.assertEqual(updated["state"], "open")
                    self.assertTrue(shared.lanes(updated)["legacy-remediation"]["active"])
                    self.assertFalse(shared.lanes(updated)["release"]["active"])

    def test_receipts_distinguish_recurrence_from_retry_and_evidence_refresh(self):
        first = observe(None, "scan", {"finding:A"})
        message = shared.notice(first, {"finding:A", "finding:B"})
        self.assertIsNotNone(message)
        comments = [{"user": BOT, "body": message}]
        refreshed = observe(first, "scan", {"finding:A"}, content="New evidence URL")
        self.assertEqual(shared.notice(refreshed, {"finding:A", "finding:B"}), message)
        again = observe(observe(first, "scan", {"finding:A", "finding:B"}), "scan", {"finding:A"})
        recurrence = shared.notice(again, {"finding:A", "finding:B"})
        assert message is not None and recurrence is not None
        self.assertTrue(shared.already_notified(comments, message))
        self.assertNotEqual(recurrence, message)
        self.assertFalse(shared.already_notified(comments, recurrence))

    def test_release_refreshes_links_without_a_notification(self):
        api = IssueAPI()
        state = {
            "resolved": False,
            "currentVersion": "0.1.0",
            "currentDigest": "sha256:" + "a" * 64,
            "releaseEvidence": "release",
            "candidateEvidence": "candidate-old",
            "candidateFindings": [FINDING],
            "status": "Blocked on candidate remediation",
            "reasons": {"vulnerabilities": {"findings": [FINDING], "evidence": "monitor-old"}},
        }
        release.reconcile(api, "antivirus", state, None)
        refreshed = copy.deepcopy(state)
        refreshed["candidateEvidence"] = "candidate-new"
        refreshed["reasons"]["vulnerabilities"]["evidence"] = "monitor-new"
        release.reconcile(api, "antivirus", refreshed, api.items[0])
        self.assertIn("candidate-new", api.items[0]["body"])
        self.assertIn("monitor-new", api.items[0]["body"])
        self.assertEqual(api.comments, [])
        self.assertEqual(len(api.writes), 2)
        release.reconcile(api, "antivirus", refreshed, api.items[0])
        self.assertEqual(len(api.writes), 2)

    def test_planners_and_pending_rows_preserve_critical_escalation(self):
        identity = {"profile": "antivirus", "imageId": "sha256:" + "a" * 64}
        for planner in (platform, go):
            with self.subTest(planner=planner.__name__):
                high = observe(None, "platform", {"finding:CVE-test"}) | {"state": "closed"}
                match = {
                    "vulnerability": FINDING | {"severity": "Critical"},
                    "artifact": {
                        "type": "python",
                        "name": "python",
                        "version": "3.14.10",
                        "locations": [],
                    },
                }
                inputs = {} if planner is platform else ({}, {})
                with (
                    patch.object(planner, "inputs", return_value=inputs),
                    patch.object(planner, "evidence", return_value=(identity, [match], {})),
                ):
                    plan = planner.plan(ROOT, [Path("retained")])
                self.assertEqual(plan["findings"][0]["severity"], "Critical")
                rows = attention.pending(
                    {"plan.json": plan}, "platform" if planner is platform else "go"
                )
                self.assertEqual(rows[0]["severity"], "Critical")
                updated = observe(high, "platform", shared.findings_signals(rows))
                self.assertEqual(updated, high)
                self.assertIn("critical:CVE-test", shared.findings_signals(rows))

    def test_clean_scan_clears_only_its_section_and_recurrence_creates_successor(self):
        api = IssueAPI()
        with patch.object(attention, "gh", api.gh):
            attention.notify("scan", RUN, scan("1"), "example/repo", "1", "1")
            attention.notify("scan", RUN, scan("2", clean=True), "example/repo", "2", "1")
            self.assertFalse(shared.lanes(api.items[0])["scan"]["active"])
            self.assertEqual(shared.lanes(api.items[0])["scan"]["signals"], [])
            self.assertEqual(api.items[0]["state"], "open")
            api.items[0]["state"] = "closed"
            attention.notify("scan", RUN, scan("3"), "example/repo", "3", "1")
        self.assertEqual(len(api.items), 2)
        self.assertEqual(api.items[0]["state"], "closed")
        self.assertEqual(api.items[1]["state"], "open")
        self.assertEqual(api.comments, [])

    def test_missing_scan_does_not_clear_findings_or_other_reporters(self):
        api = IssueAPI()
        api.items.append(
            observe(observe(None, "platform", {"finding:other"}), "scan", {"finding:CVE-test"})
        )
        before = copy.deepcopy(api.items)
        with patch.object(attention, "gh", api.gh):
            attention.notify("scan", RUN, {}, "example/repo", "2", "1")
            self.assertEqual(api.items, before)
            attention.notify("scan", RUN, scan("2", clean=True), "example/repo", "2", "1")
        self.assertTrue(shared.lanes(api.items[0])["platform"]["active"])
        self.assertFalse(shared.lanes(api.items[0])["scan"]["active"])

    def test_clean_scan_requires_current_consistent_evidence_and_no_new_issue(self):
        for damage in ("attempt", "raw-findings", "missing-inventory"):
            with self.subTest(damage=damage):
                values = scan("2", clean=True)["antivirus"]
                if damage == "attempt":
                    values["build.json"]["run_attempt"] = "0"
                elif damage == "raw-findings":
                    values["grype.json"] = scan("2")["antivirus"]["grype.json"]
                else:
                    del values["grype.json"]
                with self.assertRaises((ValueError, KeyError)):
                    attention.scan_rows(values, "2", "1")
        api = IssueAPI()
        with patch.object(attention, "gh", api.gh):
            attention.notify("scan", RUN, scan("2", clean=True), "example/repo", "2", "1")
        self.assertEqual(api.items, [])

    def test_delivered_source_proposal_clears_only_its_remediation_section(self):
        api = IssueAPI()
        published = {
            "profile": "antivirus",
            "version": "0.3.8",
            "registryDigest": "sha256:" + "a" * 64,
            "imageId": "sha256:" + "b" * 64,
        }
        snapshot = SimpleNamespace(
            catalogue={
                "current": {"antivirus": "antivirus/0.3.8"},
                "releases": {"antivirus/0.3.8": published | {"delivery": "complete"}},
            }
        )
        api.items.append(
            observe(
                observe(None, "release", {"finding:CVE-test"}), "platform", {"finding:CVE-test"}
            )
        )
        values = {
            "plan.json": {
                "schemaVersion": 1,
                "evidence": [published | {"assessedAt": "2026-01-01T00:00:00Z"}],
                "findings": [
                    {
                        "profile": "antivirus",
                        "imageId": published["imageId"],
                        "id": "CVE-test",
                        "component": "python",
                        "installed": "1",
                        "severity": "High",
                        "status": "update",
                    }
                ],
            },
            "qualified.json": {"status": "ready"},
            "publication.json": {
                "status": "created",
                "url": "https://github.com/example/repo/pull/1",
            },
        }
        with (
            patch.object(attention, "gh", api.gh),
            patch.object(attention.History, "head", return_value=snapshot),
        ):
            attention.notify("platform", RUN, values, "example/repo", "2", "1")
        self.assertTrue(shared.lanes(api.items[0])["release"]["active"])
        self.assertFalse(shared.lanes(api.items[0])["platform"]["active"])
        self.assertEqual(api.items[0]["state"], "open")


def jobs():
    return [
        {
            "jobs": [
                {"name": "Select image security profiles", "conclusion": "success"},
                {"name": "Report findings requiring maintainer action", "conclusion": "success"},
                {
                    "name": "Image security (antivirus)",
                    "conclusion": "failure",
                    "steps": [
                        {
                            "name": "Enforce image vulnerability applicability",
                            "conclusion": "failure",
                        },
                    ],
                },
                {
                    "name": "Image security checks",
                    "conclusion": "failure",
                    "steps": [
                        {"name": "Set up job", "conclusion": "success"},
                        {
                            "name": "Require successful selection and selected scans",
                            "conclusion": "failure",
                        },
                    ],
                },
            ]
        }
    ]


class TestWorkflowAlertDelivery(unittest.TestCase):
    def test_monitor_suppression_requires_gate_proof_and_no_other_step_failure(self):
        gate = "Require healthy current releases and complete monitoring delivery"
        health = {
            "attention": True,
            "operationalAttention": False,
            "summary": "Findings",
            "problems": "CVE",
        }
        environment = {
            "MONITOR_NOTIFICATION": json.dumps(health),
            "MONITOR_JOB_RESULTS": json.dumps(
                {
                    "begin": "success",
                    "scan": "success",
                    "finish": "success",
                    "result": "failure",
                }
            ),
            "MONITOR_VULNERABILITY_ONLY": "true",
        }
        for damage in (None, "setup", "download", "missing-proof", "jobs-api"):
            with self.subTest(damage=damage):
                job = {
                    "name": "result",
                    "conclusion": "failure",
                    "steps": [{"name": gate, "conclusion": "failure"}],
                }
                if damage in {"setup", "download"}:
                    job["steps"].append({"name": damage, "conclusion": "failure"})
                with patch("os.environ", workflow.os.environ | environment):
                    if damage == "missing-proof":
                        workflow.os.environ["MONITOR_VULNERABILITY_ONLY"] = "false"
                    with patch.object(
                        workflow,
                        "gh",
                        return_value=json.dumps([{"jobs": [job]}]),
                        side_effect=OSError("Unavailable") if damage == "jobs-api" else None,
                    ):
                        self.assertEqual(workflow.monitor_findings_only(), damage is None)

    def test_monitor_gate_proof_requires_readable_vulnerability_only_diagnostics(self):
        health = {
            "attention": True,
            "operationalAttention": False,
            "summary": "Findings",
            "problems": "CVE",
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for damage in (None, "missing", "malformed", "operational", "job-failed"):
                with self.subTest(damage=damage):
                    diagnostics, output = root / "diagnostics.json", root / "output"
                    diagnostics.write_text(
                        "null"
                        if damage == "malformed"
                        else json.dumps(health | {"operationalAttention": damage == "operational"}),
                        encoding="utf-8",
                    )
                    output.write_text("", encoding="utf-8")
                    with (
                        patch(
                            "os.environ",
                            {
                                "BEGIN": "failure" if damage == "job-failed" else "success",
                                "SCAN": "success",
                                "FINISH": "success",
                                "ATTENTION": "true",
                                "MONITOR_DIAGNOSTICS": str(
                                    root / "missing" if damage == "missing" else diagnostics
                                ),
                                "GITHUB_OUTPUT": str(output),
                                "GITHUB_STEP_SUMMARY": "",
                            },
                        ),
                        redirect_stdout(io.StringIO()),
                    ):
                        self.assertEqual(monitor_gate.main(), 1)
                    self.assertEqual(
                        output.read_text("utf-8"),
                        f"vulnerability_only={str(damage is None).lower()}\n",
                    )

    def setUp(self):
        environment = patch(
            "os.environ",
            {
                "GITHUB_REF": "refs/heads/main",
                "GITHUB_REPOSITORY": "example/repo",
                "GITHUB_SERVER_URL": "https://github.com",
                "GITHUB_RUN_ID": "123",
                "GITHUB_RUN_ATTEMPT": "1",
                "GITHUB_SHA": "a" * 40,
            },
        )
        environment.start()
        self.addCleanup(environment.stop)

    def test_aggregate_job_must_have_failed_only_at_its_expected_gate(self):
        for damage in (None, "missing", "setup", "cancelled", "no-steps"):
            with self.subTest(damage=damage):
                pages = jobs()
                check = pages[0]["jobs"][-1]
                if damage == "missing":
                    pages[0]["jobs"].pop()
                elif damage == "setup":
                    check["steps"][0]["conclusion"] = "failure"
                elif damage == "cancelled":
                    check["steps"][-1]["conclusion"] = "cancelled"
                elif damage == "no-steps":
                    check["steps"] = []
                with patch.object(workflow, "gh", return_value=json.dumps(pages)):
                    self.assertEqual(workflow.scan_findings_only(), damage is None)

    def test_unavailable_or_malformed_jobs_still_deliver_the_workflow_alert(self):
        for response in (
            "{",
            "null",
            "[]",
            '[{"jobs": null}]',
            '[{"jobs": [null]}]',
            subprocess.CalledProcessError(1, ["gh", "api"]),
        ):
            with self.subTest(response=response):
                api = IssueAPI()

                def request(endpoint, *args, body=None):
                    if "/jobs?" in endpoint:
                        if isinstance(response, Exception):
                            raise response
                        return response
                    return api.gh(endpoint, *args, body=body)

                with patch.object(workflow, "gh", request):
                    workflow.main(
                        [
                            "--image-security",
                            "--marker",
                            "<!-- image-security-failure-tracker -->",
                            "--title",
                            "Image workflow failed",
                            "--reproduce",
                            "Inspect retained logs",
                            "--expected",
                            "Build and scan evidence is available",
                            "--packages",
                            "maf-sandbox",
                        ]
                    )
                self.assertEqual(len(api.items), 1)
                self.assertIn("/runs/123/attempts/1", api.items[0]["body"])

    def test_incomplete_monitor_health_cannot_suppress_an_alert(self):
        with patch(
            "os.environ",
            {
                **workflow.os.environ,
                "MONITOR_NOTIFICATION": json.dumps(
                    {"attention": True, "operationalAttention": False}
                ),
                "MONITOR_JOB_RESULTS": json.dumps(
                    {
                        "begin": "success",
                        "scan": "success",
                        "finish": "success",
                        "result": "failure",
                    }
                ),
            },
        ):
            self.assertFalse(workflow.monitor_findings_only())


if __name__ == "__main__":
    unittest.main()
