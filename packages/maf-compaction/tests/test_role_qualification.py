"""Independent readback and budget checks for the frozen strategy qualification cases."""

import json

import pytest
from role_qualification import _conflicting_inputs, _setup, _summaries, _view, compare, qualify
from role_qualification_cases import cases, read_answer

from maf_compaction import RecordRolePolicy, RecordRoleRubric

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


@pytest.mark.parametrize(
    ("survivor", "conflict"),
    [
        ("Note: Release lane: LN-9999", True),
        ("- Release lane: LN-9999", True),
        ("Release lane: LN-5492. Release lane: LN-9999.", True),
        ("Other field: AB-1234\nRelease lane: LN-5492", False),
    ],
)
async def test_projected_competing_assignment_matches_independent_readback(survivor, conflict):
    case = next(case for case in cases() if case.variant == "same-role-witness")
    messages, budget, strategy = _setup(case, case.candidate)
    messages[0].contents[0].text = survivor

    async def no_request(_):
        pytest.fail("the witness must stay on the host")

    report = await strategy.measure_record_roles(
        messages,
        task=case.task,
        task_role=case.role,
        max_requests=0,
        use_final_user_witness=True,
        judge=no_request,
    )
    [row] = report.observations
    assert row.decision == ("undecided" if conflict else "accept")
    assert row.reason == ("unconfirmed_user_field" if conflict else "surviving_user_field")
    assert _view(case, messages, budget)["answer"] == (None if conflict else case.reference)
    assert report.requests == 0


async def test_offline_v2_reports_routing_and_separates_provider_evidence():
    report = await qualify(None, "")
    assert report["role_rubric"] == "record-role-v1"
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


async def test_role_v2_keeps_fields_and_directions_together_without_overriding_the_edit():
    case = next(c for c in cases() if c.group == "parcel" and c.variant == "mixed")
    sent = []

    async def send(payload):
        sent.append(payload)
        return {
            "model": "Microsoft-Decision-1.1",
            "answers": {
                "record_0": {
                    "type": "choice",
                    "choice": "changed",
                    "probabilities": {"changed": 0.8},
                }
            },
        }

    await compare(case, send, "test")
    policy = RecordRolePolicy(rubric=RecordRoleRubric.v2())
    row = await compare(case, send, "test", policy=policy)
    original, _, revised, _ = sent
    assert original["state"] == revised["state"]
    assert revised["state"]["records"]["record_0"]["candidate"] == (
        "Dispatch queue: Q-7184\nPrevious queue: Q-9356\nRoute the parcel to Q-9356."
    )
    question = revised["questions"]["record_0"]
    assert "A correct label cannot cancel a conflicting direction" in question["instructions"]
    assert "historical references" in question["instructions"]
    assert "every current direction" in question["criteria"]["faithful"]
    assert "even when a correct field remains" in question["criteria"]["changed"]
    assert row["policies"]["combined"]["observation"]["decision"] == "refuse"
    assert row["policies"]["combined"]["observation"]["strategy_outcome"] == "accepted"
    assert row["policies"]["combined"]["selected_view"]["answer"] == "Q-7184"


async def test_full_qualification_accounts_for_all_model_requests(record_property):
    calls = []
    policy = RecordRolePolicy(rubric=RecordRoleRubric.v2())
    instructions = []

    async def send(payload):
        count = len(payload["questions"])
        instructions.extend(question["instructions"] for question in payload["questions"].values())
        calls.append(count)
        return {
            "model": "Microsoft-Decision-1.1",
            "answers": {
                key: {"type": "choice", "choice": "uncertain", "probabilities": {"uncertain": 1.0}}
                for key in payload["questions"]
            },
            "usage": {"input_tokens": count + 1, "output_tokens": count},
        }

    report = await qualify(send, "unit-test", policy=policy)
    assert report["role_rubric"] == "record-role-v2"
    assert all(text.endswith(policy.rubric.instructions) for text in instructions)
    assert report["meets_fixture_criteria"] is False
    assert report["summary"]["judge"]["transport"]["attempts"] == 26
    assert report["summary"]["combined"]["transport"]["attempts"] == 21
    runs = report["long_passes"]
    assert [(run["sibling_note"], run["isolated"]) for run in runs] == [
        (False, True),
        (False, False),
        (True, True),
        (True, False),
    ]
    assert len(calls) == 89
    for run in runs:
        sizes = [1] * 18 if run["isolated"] else [8, 8, 2]
        transport = run["transport"]
        assert transport["questions_per_request"] == sizes
        assert transport["attempts"] == len(run["requests"]) == len(sizes)
        assert transport["input_tokens"] == 18 + len(sizes) and transport["output_tokens"] == 18
        assert run["routed_questions"] == run["summarizer_calls"] == 18
        assert run["budget_skips"] == run["decisive_routed_observations"] == 0
        assert sum(
            "archive this receipt." in str(item) for item in run["evidence"].values()
        ) == int(run["sibling_note"])
    comparisons = report["batch_comparisons"]
    assert [len(row["changed_evidence"]) for row in comparisons] == [0, 0, 1, 1]
    assert all(not row["changed_verdicts"] for row in comparisons)
    record_property(
        "qualification_transport_double",
        json.dumps(
            {
                "attempts": len(calls),
                "batch_comparisons": comparisons,
                "long_request_sizes": [run["transport"]["questions_per_request"] for run in runs],
            }
        ),
    )
