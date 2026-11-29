"""Keep the required Python join reporting and refusing any unsuccessful shard."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = yaml.safe_load(
    (REPO_ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
)
JOBS = WORKFLOW["jobs"]
pytestmark = pytest.mark.workflow

#: The join job, keyed by the name `main` requires rather than by its job id.
_REQUIRED_CONTEXT = "Python (pytest + ruff + pyright)"


def _job_named(display_name: str) -> dict:
    for job in JOBS.values():
        if job.get("name") == display_name:
            return job
    raise AssertionError(
        f"no job in tests.yml is named {display_name!r}. That name is a required status check "
        "on `main`: a pull request waits for a context that will never report, for ever."
    )


class TestTheRequiredContextsStillReport:
    def test_the_join_job_keeps_the_required_name(self):
        _job_named(_REQUIRED_CONTEXT)


class TestTheJoinRefusesAnythingButSuccess:
    def test_it_waits_for_every_other_job(self):
        """A shard nobody joined is a check whose failure the required context never sees."""
        join_id = next(key for key, job in JOBS.items() if job.get("name") == _REQUIRED_CONTEXT)
        joined = set(JOBS[join_id]["needs"])
        unjoined = set(JOBS) - joined - {join_id}
        assert not unjoined, (
            f"these jobs are in no required context: {sorted(unjoined)}. Add them to the join's "
            "`needs`, or their failures cannot block a merge."
        )

    def test_it_runs_even_when_a_shard_failed(self):
        """Without `always()` the join is skipped, and a skipped required check never reports."""
        join = _job_named(_REQUIRED_CONTEXT)
        assert "always()" in str(join.get("if", "")), (
            "the join must run on `if: always()`. Skipped, it reports nothing, and a required "
            "check that never reports is a pull request that can never merge."
        )

    @pytest.mark.parametrize("verdict", ["failure", "cancelled", "skipped"])
    def test_no_shard_verdict_but_success_passes(self, verdict: str):
        """The step's own rule, read out of the workflow: anything but `success` exits 1."""
        step = next(
            step
            for step in _job_named(_REQUIRED_CONTEXT)["steps"]
            if "RESULTS" in str(step.get("env", {}))
        )
        body = step["run"]
        assert '!= "success"' in body, (
            f"the join accepts a shard whose result is {verdict!r}: it must compare against "
            '"success" rather than listing the failures it knows about today.'
        )
        assert "exit 1" in body


class TestTheShardsNeverSkipWholesale:
    """A skipped job counts as success to a required check, so the shards skip *steps* instead —
    the reason `tests.yml` carries no `paths-ignore` either (#560)."""

    def test_no_job_carries_a_job_level_if(self):
        offenders = [
            key for key, job in JOBS.items() if job.get("name") != _REQUIRED_CONTEXT and "if" in job
        ]
        assert not offenders, (
            f"{sorted(offenders)} skip wholesale on a condition. Put the condition on the "
            "steps: a skipped job reports success without having run anything."
        )

    def test_every_shard_classifies_before_it_runs(self):
        """Each shard reads the one `changes` verdict rather than re-deriving the rule."""
        for key, job in JOBS.items():
            if key == "changes" or job.get("name") == _REQUIRED_CONTEXT:
                continue
            assert "changes" in job.get("needs", []), f"{key} does not wait for `changes`"


def test_published_core_shards_run_alongside_packaging_with_complete_wheel_sets():
    job = JOBS["published-cores"]
    assert job["needs"] == JOBS["packaging"]["needs"] == "changes"
    assert job["strategy"] == {"fail-fast": False, "matrix": {"shard": [1, 2]}}
    steps = job["steps"]
    build = next(
        step for step in steps if step.get("name") == "Build every wheel for compatibility checks"
    )
    assert "for package in packages/*/" in build["run"]
    assert 'uv build --package "$(basename "$package")"' in build["run"]
    check = next(
        step for step in steps if "scripts/run_published_core_shard.py" in step.get("run", "")
    )
    assert check["env"] == {
        "SHARD_INDEX": "${{ strategy.job-index }}",
        "SHARD_COUNT": "${{ strategy.job-total }}",
    }
    assert '--shard "$SHARD_INDEX" --shards "$SHARD_COUNT"' in check["run"]
    assert steps.index(build) < steps.index(check)
    for step in steps[1:]:
        assert step["if"] == "needs.changes.outputs.code == 'true'"
        assert not step.get("continue-on-error", False)
    assert not job.get("continue-on-error", False)
    packaging = "\n".join(step.get("run", "") for step in JOBS["packaging"]["steps"])
    assert "check_samples_against_declared_core.py" in packaging
    assert "check_suite_installs_together.py --whole-set --local-core" in packaging
    assert "run_published_core_shard.py" not in packaging
    assert "check_dependent_works_with_published_cores.py" not in packaging


def test_offline_groups_keep_full_discovery_parallel_workers_and_required_results():
    job = JOBS["suite"]
    assert job["strategy"] == {
        "fail-fast": False,
        "matrix": {"group": ["repository", "packages"]},
    }
    assert not job.get("continue-on-error", False)
    check = next(step for step in job["steps"] if step.get("name") == "Tests")
    assert check["if"] == "needs.changes.outputs.code == 'true'"
    assert not check.get("continue-on-error", False)
    assert check["env"] == {"OFFLINE_GROUP": "${{ matrix.group }}"}
    assert check["run"] == (
        "uv run python -m pytest -q -n auto -p scripts.offline_test_shards "
        '--offline-group "$OFFLINE_GROUP" --durations=40 '
        '--junitxml="$RUNNER_TEMP/offline-suite.xml" -o junit_family=xunit1'
    )
    report = next(
        step for step in job["steps"] if step.get("name") == "Retain offline suite timings"
    )
    assert report["if"] == "always() && needs.changes.outputs.code == 'true'"
    assert report["with"]["name"] == "offline-suite-timings-${{ matrix.group }}"
    assert report["with"]["if-no-files-found"] == "error"


def test_publish_requires_both_offline_groups_while_the_wheel_builds():
    workflow = REPO_ROOT / ".github" / "workflows" / "publish-packages.yml"
    jobs = yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"]
    suite = jobs["suite"]
    assert suite["strategy"] == JOBS["suite"]["strategy"]
    assert "needs" not in suite and "needs" not in jobs["build"]
    assert "if" not in suite and not suite.get("continue-on-error", False)
    checkout = next(step for step in suite["steps"] if "actions/checkout@" in step.get("uses", ""))
    assert checkout["with"]["fetch-depth"] == 0 and "ref" not in checkout["with"]
    check = next(step for step in suite["steps"] if step.get("name") == "Tests")
    assert "if" not in check and not check.get("continue-on-error", False)
    assert check["env"] == {"OFFLINE_GROUP": "${{ matrix.group }}"}
    assert check["run"] == (
        "uv run python -m pytest -q -n auto -p scripts.offline_test_shards "
        '--offline-group "$OFFLINE_GROUP" --durations=40'
    )
    assert all("pytest" not in step.get("run", "") for step in jobs["build"]["steps"])
    upload = jobs["publish"]
    assert "suite" in upload["needs"] and "if" not in upload


def test_public_https_relay_requires_explicit_dispatch_opt_in():
    triggers = WORKFLOW.get("on", WORKFLOW.get(True))
    option = triggers["workflow_dispatch"]["inputs"]["hyperlight_https"]
    assert option["type"] == "boolean" and option["default"] is False
    steps = JOBS["hyperlight-linux-worker"]["steps"]
    relay_steps = [step for step in steps if "cloudflared" in step.get("run", "")]
    assert len(relay_steps) == 2
    for step in relay_steps:
        assert step["if"] == "github.event_name == 'workflow_dispatch' && inputs.hyperlight_https"
    assert "sha256sum --check" in relay_steps[0]["run"]
    assert "MAF_HYPERLIGHT_HTTPS_LIVE=1" in relay_steps[1]["run"]
    assert "check_hyperlight_linux.py --live" in relay_steps[1]["run"]
