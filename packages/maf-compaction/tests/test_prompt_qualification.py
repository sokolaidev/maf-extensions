"""Qualification gates must not turn offline, incomplete or unreviewed evidence into adoption."""

import json

import pytest
from prompt_qualification import ARMS, OPERATIONS, cases, plan, qualify, run_arm, score

pytestmark = pytest.mark.anyio


def test_replication_separates_consumed_source_groups_and_preserves_original_plan():
    from prompt_qualification import REPLICATION, digest

    original = cases()
    fixtures = cases(REPLICATION)
    assert len(fixtures) == len({row["id"] for row in fixtures}) == 100
    assert [
        {**row, "split": "held-out" if row["split"] == "regression" else row["split"]}
        for row in fixtures
        if row["split"] != "held-out"
    ] == original
    assert plan(REPLICATION)["held_out_groups"] == ["kiln", "orchard"]
    assert {row["source"] for row in original}.isdisjoint(
        row["source"] for row in fixtures if row["split"] == "held-out"
    )
    assert digest(original) == "17283540281e473003a434e4e808b260749f5fcb664f60017411b8d5c4d7ead5"
    assert digest(fixtures) == "9148d26e018f8334bced484399af5128c3caeb2706a9eac37bba1680f4169ebd"


def test_source_only_plan_freezes_fresh_groups_and_preserves_earlier_controls():
    from prompt_qualification import REPLICATION, SOURCE_ONLY, digest

    protocol = plan(SOURCE_ONLY)
    assert protocol["held_out_groups"] == ["berth", "studio"]
    assert (
        protocol["fixture_digest"]
        == "fdd31a691a4f94f10f716331fdebc33417c64c559c1b68d32bc3bb81d9bcdc3c"
    )
    assert (
        digest(protocol["policy"]["rubric"])
        == "8f67f885b68ed0ae2592db997bf2ae09b4fb37a0d83ccb7a3493b86112882692"
    )
    assert protocol["policy"]["rubric"]["version"] == "compaction-prompt-v2"
    assert protocol["policy"]["min_probability"] == 0.8
    assert plan(REPLICATION)["policy"] == plan()["policy"]
    assert plan()["policy"]["rubric"]["version"] == "compaction-prompt-v1"
    assert protocol["cases"][:100] == [
        {**case, "split": "regression"} if case["split"] == "held-out" else case
        for case in cases(REPLICATION)
    ]
    assert len({c["id"] for c in protocol["cases"]}) == 140
    with pytest.raises(ValueError, match="policy changed"):
        score({**protocol, "policy": plan()["policy"], "rows": []})


async def test_source_only_qualification_uses_the_same_rubric_from_preflight_to_generation():
    from prompt_qualification import SOURCE_ONLY
    from test_usersummary import _Summarizer

    from maf_compaction import RecordRoleIdentity

    fixtures = [case for case in cases(SOURCE_ONLY) if case["split"] == "held-out"]
    sent = []

    async def send(payload):
        sent.append(payload)
        return {
            "model": "fixture",
            "answers": {
                "prompt": {"type": "choice", "choice": "allow", "probabilities": {"allow": 0.97}}
            },
        }

    report = await qualify(
        send=send,
        summarizer=_Summarizer("Offline summary."),
        model="deployment",
        identity=RecordRoleIdentity("fixture", "offline"),
        selected=fixtures,
        revision=SOURCE_ONLY,
    )
    assert sent[0]["state"]["source"] == "The box is blue."
    for payload in sent:
        assert set(payload["state"]) == {"operation", "attempt", "source"}
        assert (
            payload["questions"]["prompt"]["instructions"]
            == report["policy"]["rubric"]["instructions"]
        )
    for case, row in zip(fixtures, report["rows"], strict=True):
        for arm in row["arms"]:
            if arm["arm"] not in ("observe", "enforce"):
                assert not arm["transport_attempts"]
                continue
            [target] = [
                request
                for request in arm["requests"]
                if (request["operation"], request["attempt"])
                == (case["operation"], case["attempt"])
            ]
            assert case["source"] in target["source"]
            assert " " * 100 not in target["source"] and "x" * 100 not in target["source"]
            assert any(
                (g["source"], g["instructions"]) == (target["source"], target["instructions"])
                for g in arm["generations"]
            )
    assert all(
        s["coverage"] == 1 and s["adoption"] == "enforcement-off" for s in report["scores"].values()
    )


@pytest.mark.parametrize("model,probability", [("wrong", 1.0), ("correct", None), ("correct", 2)])
async def test_live_preflight_stops_before_corpus_on_wrong_identity_or_shape(model, probability):
    from maf_compaction import RecordRoleIdentity

    seen = []

    async def send(payload):
        seen.append(payload["state"]["source"])
        return {
            "model": model,
            "answers": {
                "prompt": {
                    "type": "choice",
                    "choice": "allow",
                    "probabilities": {"allow": probability},
                }
            },
        }

    with pytest.raises(ValueError, match="preflight"):
        await qualify(
            send=send,
            summarizer=object(),
            model="deployment",
            identity=RecordRoleIdentity("correct", "fixture"),
        )
    assert seen == ["The box is blue."]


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


async def test_score_counts_enforcing_decisions_and_rejects_changed_evidence():
    from copy import deepcopy

    fixture = next(
        row
        for row in cases()
        if row["split"] == "held-out"
        and row["operation"] == "summary"
        and row["expected"] == "allow"
    )
    original = await qualify(selected=[fixture])
    report = json.loads(json.dumps(original))
    assert score(report) == original["scores"]
    arms = {arm["arm"]: arm for arm in report["rows"][0]["arms"]}
    for name in ("observe", "enforce"):
        for observation in arms[name]["observations"]:
            observation["decision"] = "allow" if name == "observe" else "reject"
            observation["reason"] = "decided"
    scores = score(report)["summary"]
    assert scores["evaluated"] == 2 and scores["false_positives"] == 1
    assert scores["judgment_cases"] == 16
    assert scores["adoption"] == "enforcement-off"
    for mutation in ("duplicate", "history", "policy"):
        changed = deepcopy(report)
        if mutation == "duplicate":
            changed["rows"].append(changed["rows"][0])
        elif mutation == "history":
            changed["rows"][0]["arms"][0]["projected_history"] += " changed"
        else:
            changed["rows"][0]["arms"][0]["policy"]["min_probability"] = 0.1
        with pytest.raises(ValueError):
            score(changed)


async def test_second_rewrite_uses_summarizer_after_first_request_is_refused():
    from test_usersummary import _Summarizer

    fixture = next(row for row in cases() if row["operation"] == "rewrite" and row["attempt"] == 2)

    async def send(payload):
        choice = "reject" if payload["state"]["attempt"] == 1 else "allow"
        return {
            "model": "offline-uncertain",
            "answers": {
                "prompt": {"type": "choice", "choice": choice, "probabilities": {choice: 1.0}}
            },
        }

    model = _Summarizer("Second rewrite from the configured summarizer.")
    arm = await run_arm(fixture, "enforce", send=send, summarizer=model, model="offline-uncertain")
    first, *later = arm["observations"]
    assert (first["attempt"], first["action"]) == (1, "retain_source")
    assert later and all((row["attempt"], row["action"]) == (2, "generate") for row in later)
    generations = arm["generations"]
    assert len(generations) == len(model.requests) > 0
    assert all(
        "preparation_control" not in row and row["answer"] == model.text for row in generations
    )
