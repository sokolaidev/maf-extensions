"""Qualification gates must not turn offline, incomplete or unreviewed evidence into adoption."""

import pytest
from prompt_qualification import ARMS, OPERATIONS, cases, plan, qualify, score

pytestmark = pytest.mark.anyio


def test_frozen_plan_separates_held_out_groups_and_requires_complete_evidence():
    protocol = plan()
    fixtures = cases()
    assert len(fixtures) == 60
    assert {row["group"] for row in fixtures if row["split"] == "held-out"} == {
        "observatory",
        "archive",
    }
    assert len({row["id"] for row in fixtures}) == len(fixtures)
    report = {**protocol, "mode": "live", "rows": []}
    assert all(
        row["adoption"] == "enforcement-off" and row["coverage"] == 0
        for row in score(report).values()
    )


@pytest.mark.parametrize("operation", OPERATIONS)
async def test_offline_actual_strategy_run_is_never_model_qualification(operation):
    fixture = next(
        row for row in cases() if row["split"] == "held-out" and row["operation"] == operation
    )
    report = await qualify(selected=[fixture])
    [row] = report["rows"]
    assert {arm["arm"] for arm in row["arms"]} == set(ARMS)
    observe = next(arm for arm in row["arms"] if arm["arm"] == "observe")
    enforce = next(arm for arm in row["arms"] if arm["arm"] == "enforce")
    assert observe["requests"] and observe["generations"], {
        "observations": observe["observations"],
        "generations": len(observe["generations"]),
        "source_chars": len(observe["source_history"]),
    }
    assert enforce["requests"] and not enforce["generations"]
    assert all(item["decision"] == "uncertain" for item in observe["observations"])
    assert not observe["transport_attempts"]
    assert report["scores"][operation]["adoption"] == "enforcement-off"
    assert report["scores"][operation]["unreviewed_views"] > 0
