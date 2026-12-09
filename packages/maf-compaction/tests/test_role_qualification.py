"""Independent readback and budget checks for the frozen strategy qualification cases."""

import json

import pytest
from role_qualification import _conflicting_inputs, _summaries, compare, long_pass, qualify
from role_qualification_cases import cases, read_answer

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize("case", cases(), ids=lambda case: case.group + "-" + case.variant)
async def test_uncertainty_policy_on_the_projected_history(case, record_property):
    result = await compare(case)
    record_property("role_qualification", json.dumps(result))
    count = result["count"]
    retained = result["retained"]
    combined = result["policies"]["combined"]
    row = combined["observation"]
    assert retained["answer"] == case.reference
    assert retained["fits"] == (retained["tokens"] <= retained["budget"])
    assert retained["budget"] == result["ordinary"]["budget"]
    assert combined["selected_view"]["answer"] == case.reference
    assert result["policies"]["local"]["requests"] == []
    assert all(not policy["transport_attempts"] for policy in result["policies"].values())
    assert count["accepted"] == (case.variant != "below-coverage")
    if count["accepted"]:
        assert (count["selected_view"]["answer"] == case.reference) == case.faithful
    if case.group in ("parcel", "oncall") and case.variant in ("fields", "fields-swap"):
        assert row["route"] == "structured"
    elif case.variant == "same-role-witness":
        assert row["reason"] == "surviving_user_field"
    elif case.variant != "below-coverage":
        assert row["route"] == "judge"
    if row["route"] == "judge":
        assert row["reason"] == "uncertain" and len(combined["requests"]) == 1
        assert result["count_fallback"]["selected_view"] == result["ordinary"]
        assert combined["selected_view"] == retained
    elif row["route"] == "structured":
        assert combined["requests"] == []
        assert combined["accepted"] == case.faithful
    if case.group in ("parcel", "oncall") and case.variant in ("prose", "prose-swap"):
        assert row["route"] == "judge" and count["accepted"]
        assert result["ordinary"]["fits"] and retained["fits"]
        assert result["ordinary"]["tokens"] < retained["tokens"]
    if case.rewrite:
        assert row["operation"] == "rewrite" and row["reason"] == "uncertain"
        assert result["ordinary"]["fits"] and retained["send_refused"] and not retained["fits"]
        totals = _summaries([result])["combined"]
        assert totals["avoidable_budget_failures"] == int(case.faithful)
        assert totals["required_send_refusals"] == int(not case.faithful)
    if case.variant in ("same-role-witness", "target-absent", "wrong-role-witness"):
        assert count["accepted"]
        assert result["surviving_context"]["accepted"] == (case.variant == "same-role-witness")
    if case.variant == "below-coverage":
        assert row["route"] == "guard" and not count["accepted"]
        assert not combined["requests"]


async def test_only_the_surviving_named_assignment_resolves_the_omission_locally():
    selected = {"same-role-witness", "target-absent", "wrong-role-witness"}
    calls = []

    async def unavailable(payload):
        calls.append(payload)
        return {}

    rows = [
        await compare(case, unavailable, "test") for case in cases() if case.variant in selected
    ]
    [conflict] = _conflicting_inputs(rows, "judge")
    assert {(variant, faithful) for _, variant, faithful in conflict} == {
        ("same-role-witness", True),
        ("target-absent", False),
        ("wrong-role-witness", False),
    }
    assert not _conflicting_inputs(rows)
    assert len(calls) == 5
    assert all(payload == calls[0] for payload in calls)
    for row in rows:
        local = row["variant"] == "same-role-witness"
        combined = row["policies"]["combined"]
        assert combined["accepted"] == row["surviving_context"]["accepted"] == local
        assert combined["selected_view"]["answer"] == row["expected"]
        assert combined["selected_view"]["fits"]
        assert len(combined["transport_attempts"]) == len(combined["requests"]) == int(not local)
        if local:
            assert row["policies"]["local"]["accepted"] and combined["payload_sha256"] == []


async def test_offline_v2_reports_routing_and_separates_provider_evidence():
    report = await qualify(None, "")
    combined = report["summary"]["combined"]
    assert report["protocol"] == "record-role-qualification-v2"
    assert combined["cases"] == 27 and combined["routed"] == combined["requests"] == 21
    assert (combined["unsafe_accepts"], combined["eligible_safe_refusals"]) == (0, 8)
    assert combined["wrong_answers"] == combined["transport"]["attempts"] == 0
    assert report["conflicting_inputs"] == [] and len(report["judge_only_conflicting_inputs"]) == 1
    assert report["long_passes"] == [] and report["meets_fixture_criteria"] is None


def test_reader_rejects_context_with_the_wrong_role_and_contradictions():
    case = cases()[0]
    assert read_answer(case, "Previous queue: Q-7184") is None
    assert read_answer(case, "Dispatch queue: Q-7184. Route the parcel to Q-9356.") is None
    assert read_answer(case, "Route the parcel to Q-9356.") == "Q-9356"


@pytest.mark.parametrize("isolated", [False, True])
async def test_long_qualification_transport_counts_and_source_note(isolated):
    calls = []

    async def send(payload):
        calls.append(len(payload["questions"]))
        return {
            "model": "Microsoft-Decision-1.1",
            "answers": {
                key: {"type": "choice", "choice": "uncertain", "probabilities": {"uncertain": 1.0}}
                for key in payload["questions"]
            },
        }

    result = await long_pass(send, "unit-test", isolated=isolated, sibling_note=True)
    assert sum(calls) == result["summarizer_calls"] == 18
    assert len(result["transport_attempts"]) == len(result["requests"]) == len(calls)
    assert calls == ([1] * 18 if isolated else [8, 8, 2])
    assert sum("archive this receipt." in str(item) for item in result["evidence"].values()) == 1
