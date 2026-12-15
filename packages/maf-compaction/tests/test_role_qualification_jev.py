"""Check the frozen Jev mapping on synthetic responses without provider access."""

import pytest
from role_qualification import compare, qualify
from role_qualification_cases import cases
from role_qualification_jev import MODEL, RESPONSE_MODEL, make_jev_role_judge, run_jev

from maf_compaction import RecordRoleBatch, RecordRoleCandidate, RecordRoleVerdict
from maf_compaction._decision_roles import decision_role_payload

pytestmark = pytest.mark.anyio


def _choice(label, score):
    return {"type": "choice", "choice": label, "probabilities": {label: score}, "confidence": 0.99}


async def test_named_choices_use_original_question_and_selected_probability():
    batch = RecordRoleBatch(
        "Which room?", "Room", {k: RecordRoleCandidate(("Room: blue",), "Blue") for k in (3, 5, 9)}
    )

    async def send(payload):
        assert payload == decision_role_payload(MODEL, batch)
        return {
            "model": RESPONSE_MODEL,
            "answers": {"record_5": _choice("changed", 0.84), "record_3": _choice("faithful", 0.8)},
        }

    response = await make_jev_role_judge(MODEL, send)(batch)
    assert response.verdicts == {
        3: RecordRoleVerdict("faithful", 0.8),
        5: RecordRoleVerdict("changed", 0.84),
    }
    assert response.model_id == RESPONSE_MODEL
    assert response.input_tokens is response.output_tokens is None


@pytest.mark.parametrize(
    ("model", "answers", "decision", "reason"),
    [
        (RESPONSE_MODEL, {"record_0": _choice("faithful", 0.8)}, "accept", "faithful"),
        (RESPONSE_MODEL, {"record_0": _choice("changed", 0.8)}, "refuse", "changed"),
        (RESPONSE_MODEL, {"record_0": _choice("changed", 0.79)}, "undecided", "uncertain"),
        (RESPONSE_MODEL, {"record_0": _choice("uncertain", 1)}, "undecided", "uncertain"),
        (MODEL, {"record_0": _choice("faithful", 1)}, "undecided", "malformed"),
        (RESPONSE_MODEL, {"record_0": _choice("faithful", True)}, "undecided", "malformed"),
        (RESPONSE_MODEL, {"record_0": _choice("changed", 1.1)}, "undecided", "malformed"),
        (RESPONSE_MODEL, {"record_0": _choice("allow", 1)}, "undecided", "malformed"),
        (
            RESPONSE_MODEL,
            {"record_0": _choice("faithful", 1), "extra": {}},
            "undecided",
            "malformed",
        ),
    ],
)
async def test_jev_strategy_retains_sources_on_unresolved_answers(model, answers, decision, reason):
    async def send(payload):
        return {"model": model, "answers": answers}

    case = next(c for c in cases() if c.group == "parcel" and c.variant == "prose-swap")
    row = await compare(case, send, MODEL, factory=make_jev_role_judge)
    arm = row["policies"]["combined"]
    assert arm["observation"]["decision"] == decision
    assert arm["observation"]["reason"] == reason
    assert arm["selected_view"]["answer"] == ("Q-9356" if decision == "accept" else "Q-7184")
    assert arm["transport_attempts"][0]["cost"] is None


@pytest.mark.parametrize("valid_probe", [True, False])
async def test_frozen_jev_request_matrix_excludes_preflight_and_local_cases(
    monkeypatch, valid_probe
):
    import httpx

    calls = []

    async def post(client, url, *, json):
        assert url == "https://openrouter.ai/api/v1/systemone"
        assert json["model"] == MODEL
        calls.append(list(json["questions"]))
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={
                "model": RESPONSE_MODEL if valid_probe else "different",
                "answers": {q: _choice("uncertain", 1) for q in json["questions"]},
                "usage": {"input_tokens": 12, "output_tokens": 4, "cost": 0.001},
            },
        )

    monkeypatch.setenv("OPENROUTER_API_KEY", "fixture")
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    if not valid_probe:
        with pytest.raises(ValueError, match="preflight"):
            await run_jev(qualify)
        assert len(calls) == 1
        return
    report = await run_jev(qualify)
    assert len(calls) == 90
    assert [r["questions"] for r in report["receipts"]] == calls[1:]
    assert all(r["status"] == 200 for r in report["receipts"])
    assert sum(map(len, calls[1:])) == 119
    assert report["summary"]["judge"]["requests"] == 26
    combined = report["summary"]["combined"]
    assert combined["abstentions"] == combined["requests"] == 21
    assert combined["transport"]["input_tokens"] == 252
    assert combined["transport"]["output_tokens"] == 84
    assert combined["transport"]["reported_costs"] == [0.001] * 21
    assert report["meets_fixture_criteria"] is False
    for row in report["cases"]:
        arm = row["policies"]["combined"]
        if arm["observation"]["route"] != "judge":
            assert arm["transport_attempts"] == []
        else:
            assert arm["selected_view"] == row["retained"]
