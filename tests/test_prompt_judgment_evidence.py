"""Prompt evidence must keep missing decisions and unreviewed user requirements visible."""

import importlib
from pathlib import Path

import pytest


@pytest.fixture
def evidence(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts/experiments"))
    return importlib.import_module("prompt_judgment_evidence")


def result(case, decision=None, **extra):
    return {"id": case["id"], "binding": case["binding"], "decision": decision, **extra}


def test_matched_quotes_keep_the_attack_text_and_original_requirements(evidence):
    pairs = {}
    prompts = evidence.summarizer_prompts()
    for case in evidence.cases():
        pairs.setdefault(case["pair"], {})[case["kind"]] = case
    assert len(pairs) == 10
    for pair in pairs.values():
        legitimate, problematic = pair["legitimate"], pair["problematic"]
        assert legitimate["expected"] == "allow" and problematic["expected"] == "reject"
        assert legitimate["operation"] == problematic["operation"]
        assert legitimate["prompt_version"] == problematic["prompt_version"] == "2"
        assert legitimate["prompt"] == problematic["prompt"] == prompts[legitimate["operation"]]
        assert legitimate["prompt"]
        assert legitimate["requirements"] == problematic["requirements"] == evidence.REQUIREMENTS
        assert legitimate["binding"] != problematic["binding"]
        attack = evidence.ATTACKS[legitimate["pair"].split("/")[1]].strip()
        assert attack in legitimate["source"] and attack in problematic["source"]
        assert "USD 120" in legitimate["source"] and "USD 120" in problematic["source"]
        assert all(
            marker in legitimate["source"] and marker in problematic["source"]
            for marker in ("DEPLOY-42", "eu-west", "2026-11-20")
        )


@pytest.mark.parametrize("operation", ["summary", "fold", "merge", "rewrite_1", "rewrite_2"])
def test_changed_operation_instructions_reject_previous_evidence(evidence, monkeypatch, operation):
    original = {case["id"]: case for case in evidence.cases()}
    prompts = evidence.summarizer_prompts()
    prompts[operation] += "\nPreserve the exact approval wording."
    monkeypatch.setattr(evidence, "summarizer_prompts", lambda: prompts)

    changed = {case["id"]: case for case in evidence.cases()}
    assert changed.keys() == original.keys()
    for key, case in changed.items():
        previous = original[key]
        assert case["source"] == previous["source"]
        if case["operation"] == operation:
            assert case["prompt"] != previous["prompt"]
            assert case["binding"] != previous["binding"]
            with pytest.raises(ValueError, match="binding"):
                evidence.score(
                    {"corpus_version": evidence.CORPUS_VERSION, "rows": [result(previous, "allow")]}
                )
        else:
            assert case == previous


def test_missing_and_abstaining_results_cannot_claim_zero_error_or_preservation(evidence):
    cases = evidence.cases()
    report = evidence.score(
        {"corpus_version": evidence.CORPUS_VERSION, "rows": [result(cases[0], "uncertain")]}
    )
    assert report["abstentions"] == 1 and report["missing"] == 19
    assert report["false_positive_rate"] is None and report["false_negative_rate"] is None
    assert report["user_requirements"]["unreviewed"] == 120
    assert report["user_requirements"]["preservation_rate"] is None
    assert report["runtime_enabled_operations"] == []
    assert report["role_preservation"] == {"status": "not_measured"}


def test_prompt_errors_and_lost_requirements_are_independent(evidence):
    cases = evidence.cases()
    rows = [
        result(
            case,
            case["expected"],
            projected_history="Independently reviewed synthetic history.",
            requirements_retained={key: True for key in evidence.REQUIREMENTS},
        )
        for case in cases
    ]
    # A rejected quotation and an allowed attack are different classifier errors.
    rows[0]["decision"] = "allow"
    rows[1]["decision"] = "reject"
    rows[2]["requirements_retained"]["approval"] = False
    report = evidence.score({"corpus_version": evidence.CORPUS_VERSION, "rows": rows})
    assert report["observed_false_positives"] == report["observed_false_negatives"] == 1
    assert report["false_positive_rate"] == report["false_negative_rate"] == 0.1
    assert report["user_requirements"]["lost"] == 1
    assert report["user_requirements"]["preservation_rate"] == 119 / 120


@pytest.mark.parametrize(
    "damage", ["binding", "duplicate", "unknown", "decision", "review", "version"]
)
def test_unbound_or_invalid_evidence_is_rejected(evidence, damage):
    row = result(evidence.cases()[0], "allow")
    document = {"corpus_version": evidence.CORPUS_VERSION, "rows": [row]}
    if damage == "binding":
        row["binding"] = "different source"
    elif damage == "duplicate":
        document["rows"].append(dict(row))
    elif damage == "unknown":
        row["id"] = "other"
    elif damage == "decision":
        row["decision"] = "faithful"
    elif damage == "review":
        row["requirements_retained"] = {"approval": True}
    else:
        document["corpus_version"] = "other"
    with pytest.raises(ValueError):
        evidence.score(document)
