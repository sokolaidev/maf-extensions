"""Cleanup scopes and uv cache writers stay bounded across all workflows."""

import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, call

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import cleanup_actions_caches as cleanup  # noqa: E402

pytestmark = pytest.mark.workflow
WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"
NOW = datetime(2026, 12, 17, tzinfo=UTC)
BENCHMARK = "provider-packages-v1-Linux-X64-benchmark-123-2-"


def entry(cache_id, ref="refs/heads/main", hours=0, key="setup-uv-2-linux"):
    return {
        "id": cache_id,
        "key": key,
        "ref": ref,
        "size_in_bytes": 100,
        "created_at": (NOW - timedelta(days=6)).isoformat(),
        "last_accessed_at": (NOW - timedelta(hours=hours)).isoformat().replace("+00:00", "Z"),
    }


def test_sweep_uses_last_access_and_snapshots_every_page_before_deleting(monkeypatch):
    caches = [
        {"actions_caches": [entry(1, hours=47), entry(2, hours=48), entry(3, "refs/pull/7/merge")]},
        {"actions_caches": [entry(4, "refs/pull/8/merge"), entry(5, "refs/pull/7/head")]},
    ]
    api = Mock(side_effect=[json.dumps(caches), json.dumps([[{"number": 6}], [{"number": 8}]])])
    monkeypatch.setattr(subprocess, "check_output", api)
    selected = cleanup.select(NOW)
    assert selected == {2: ("idle", 100), 3: ("closed PR", 100)}
    assert all(c.args[0][2:4] == ["--paginate", "--slurp"] for c in api.call_args_list)


@pytest.mark.parametrize("open_numbers, expected", [([], {1}), ([7], set())])
def test_close_only_removes_exact_merge_ref_and_respects_reopen(
    monkeypatch, open_numbers, expected
):
    caches = [entry(1, "refs/pull/7/merge"), entry(2, "refs/pull/70/merge"), entry(3, hours=72)]
    api = Mock(side_effect=[[{"actions_caches": caches}], [[{"number": n} for n in open_numbers]]])
    monkeypatch.setattr(cleanup, "pages", api)
    selected = cleanup.select(NOW, pr=7)
    assert set(selected) == expected
    assert "ref=refs/pull/7/merge" in api.call_args_list[0].args[0]


def test_benchmark_only_removes_completed_attempt_even_on_an_open_pr(monkeypatch):
    keys = [
        BENCHMARK + "cold",
        BENCHMARK + "warm",
        BENCHMARK.replace("-2-", "-20-") + "warm",
        BENCHMARK.replace("-123-", "-1234-") + "cold",
        "provider-packages-v1-Linux-X64-release-cold",
    ]
    caches = [entry(i, "refs/pull/7/merge", 72, key) for i, key in enumerate(keys, 1)]
    api = Mock(return_value=[{"actions_caches": caches}])
    monkeypatch.setattr(cleanup, "pages", api)
    selected = cleanup.select(NOW, benchmark=(123, 2))
    assert set(selected) == {1, 2}
    api.assert_called_once_with(f"actions/caches?per_page=100&key={BENCHMARK}")


def test_failed_pr_listing_cannot_turn_into_mass_deletion(monkeypatch):
    caches = [{"actions_caches": [entry(1, "refs/pull/7/merge")]}]
    monkeypatch.setattr(
        cleanup, "pages", Mock(side_effect=[caches, subprocess.CalledProcessError(1, "gh")])
    )
    monkeypatch.setattr(sys, "argv", ["cleanup", "--sweep", "--apply"])
    delete = Mock()
    monkeypatch.setattr(cleanup, "delete", delete)
    with pytest.raises(subprocess.CalledProcessError):
        cleanup.main()
    delete.assert_not_called()


def test_preview_is_default_and_apply_deletes_only_selected_ids(monkeypatch):
    monkeypatch.setattr(cleanup.time, "sleep", Mock())
    monkeypatch.setattr(cleanup, "select", Mock(return_value={1: ("idle", 20), 8: ("idle", 42)}))
    delete = Mock(return_value=True)
    monkeypatch.setattr(cleanup, "delete", delete)
    monkeypatch.setattr(sys, "argv", ["cleanup", "--sweep"])
    cleanup.main()
    delete.assert_not_called()
    monkeypatch.setattr(sys, "argv", ["cleanup", "--sweep", "--apply"])
    cleanup.main()
    assert delete.call_args_list == [call(1), call(8)]


def test_delete_by_id_tolerates_eviction_and_surfaces_permission_failures(monkeypatch):
    api = Mock(
        side_effect=[
            subprocess.CompletedProcess([], 0),
            subprocess.CompletedProcess([], 1, stderr="gh: Not Found (HTTP 404)"),
            subprocess.CompletedProcess([], 1, stderr="gh: Forbidden (HTTP 403)"),
        ]
    )
    monkeypatch.setattr(subprocess, "run", api)
    deleted = cleanup.delete(21)
    assert deleted
    assert api.call_args.args[0] == [
        "gh",
        "api",
        "--method",
        "DELETE",
        f"{cleanup.REPO}/actions/caches/21",
    ]
    deleted = cleanup.delete(22)
    assert not deleted
    with pytest.raises(RuntimeError, match="403"):
        cleanup.delete(23)


def test_privileged_workflow_uses_only_trusted_code_and_exact_event_selectors():
    workflow = yaml.safe_load((WORKFLOWS / "cache-cleanup.yml").read_text(encoding="utf-8"))
    benchmark = yaml.safe_load((WORKFLOWS / "provider-cache.yml").read_text(encoding="utf-8"))
    events = workflow[True]
    assert set(events) == {"workflow_run", "schedule", "workflow_dispatch"}
    assert events["workflow_run"] == {"workflows": [benchmark["name"]], "types": ["completed"]}
    assert events["workflow_dispatch"]["inputs"]["apply"]["default"] is False
    assert events["schedule"] == [{"cron": "23 3 * * *"}]
    job = workflow["jobs"]["cleanup"]
    assert job["permissions"] == {"contents": "read", "pull-requests": "read", "actions": "write"}
    checkout, step = job["steps"]
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"]["ref"] == "refs/heads/main"
    assert checkout["with"]["persist-credentials"] is False
    reporter = workflow["jobs"]["report-failure"]
    assert reporter["steps"][0]["with"]["ref"] == "refs/heads/main"
    assert "actions" not in reporter["permissions"]
    assert "${{" not in step["run"]
    assert '--benchmark "$RUN_ID" "$ATTEMPT" --apply' in step["run"]
    assert "--pr" not in step["run"]
    assert "schedule) args=(--sweep --apply)" in step["run"]
    assert "github.event.workflow_run.run_attempt" in step["env"]["ATTEMPT"]


def test_only_main_ci_saves_uv_caches():
    writers = {}
    for path in WORKFLOWS.glob("*.y*ml"):
        for name, job in yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"].items():
            for step in job.get("steps", []):
                if not step.get("uses", "").startswith("astral-sh/setup-uv@"):
                    continue
                save = step["with"]["save-cache"]
                if save is not False:
                    writers[path.name, name] = save
    condition = "github.event_name == 'push' && github.ref == 'refs/heads/main'"
    assert writers == {
        ("tests.yml", "suite"): "${{ " + condition + " && matrix.group == 'repository' }}",
        ("workflow-tests.yml", "portable"): "${{ " + condition + " }}",
    }
