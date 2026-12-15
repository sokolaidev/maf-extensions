"""Replay the published Jev choices against the Decision-1.1 archive without network access."""

import csv
import json
from collections import defaultdict
from decimal import Decimal
from importlib import import_module
from pathlib import Path

import httpx
import pytest
from compare_jev_roles import paired_results


def read_table(name):
    root = Path(__file__).resolve().parents[1]
    directory = root / "docs/compaction/research/evidence/2026-12-15-jev-records"
    with (directory / f"{name}.csv").open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


@pytest.mark.anyio
async def test_replay_preserves_paired_decisions_and_answers(monkeypatch):
    monkeypatch.syspath_prepend(
        str(Path(__file__).resolve().parents[1] / "packages/maf-compaction/tests")
    )
    runner = import_module("role_qualification")
    jev = import_module("role_qualification_jev")
    recorded = {name: read_table(name) for name in ("cases", "long", "requests")}
    requests = iter(recorded["requests"])
    answers = defaultdict(dict)
    for row in recorded["cases"] + recorded["long"]:
        if row["request"]:
            choice = row["jev_choice"]
            key = "record_" + row.get("candidate", "0")
            answers[row["request"]][key] = {
                "type": "choice",
                "choice": choice,
                "probabilities": {choice: json.loads(row["jev_probability"])},
            }

    async def post(client, url, *, json):
        if json["state"]["task"] == "Which room is booked?":
            probe = {"type": "choice", "choice": "faithful", "probabilities": {"faithful": 1}}
            return httpx.Response(
                200,
                request=httpx.Request("POST", url),
                json={"model": jev.RESPONSE_MODEL, "answers": {"record_0": probe}},
            )
        attempt = next(requests)
        return httpx.Response(
            int(attempt["jev_http"]),
            request=httpx.Request("POST", url),
            json={
                "model": attempt["jev_returned_model"],
                "answers": answers[attempt["request"]],
                "usage": {
                    "input_tokens": int(attempt["jev_input"]),
                    "output_tokens": int(attempt["jev_output"]),
                    "cost": float(attempt["jev_cost"]),
                },
            },
        )

    monkeypatch.setenv("OPENROUTER_API_KEY", "fixture")
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    report = json.loads(json.dumps(await jev.run_jev(runner.qualify)))
    assert next(requests, None) is None
    tables = paired_results(report)
    assert len(tables["cases"]) == 54
    assert len(tables["long"]) == 72
    assert len(tables["requests"]) == 89
    for name, rows in tables.items():
        for actual, expected in zip(rows, recorded[name], strict=True):
            observed = {k: "" if v is None else str(v) for k, v in actual.items()}
            if name == "requests":
                assert float(expected["jev_seconds"]) > 0
                observed.pop("jev_seconds")
                expected = {k: v for k, v in expected.items() if k != "jev_seconds"}
            assert observed == expected
    assert sum(int(r["jev_input"]) for r in recorded["requests"]) == 115_247
    assert sum(int(r["jev_output"]) for r in recorded["requests"]) == 5_374
    assert all(r["jev_http"] == "200" for r in recorded["requests"])
    assert sum(Decimal(r["jev_cost"]) for r in recorded["requests"]) == Decimal("0.004840374")
    assert report["meets_fixture_criteria"] is False
    assert report["summary"]["combined"]["unsafe_accepts"] == 3
    assert report["summary"]["combined"]["eligible_safe_refusals"] == 1
    assert report["summary"]["combined"]["abstentions"] == 3
    assert report["summary"]["count_fallback"]["unsafe_accepts"] == 5
    assert not any(c["changed_verdicts"] for c in report["batch_comparisons"])
    combined = {row["case"]: row for row in tables["cases"] if row["arm"] == "combined"}
    assert sum(r["request"] is not None for r in combined.values()) == 21
    assert combined["parcel/fields"]["request"] is None
    assert combined["oncall/mixed"]["decision_answer"] == "missing or ambiguous"
    assert combined["oncall/mixed"]["jev_answer"] == "PG-4217"
    assert combined["oncall/mixed"]["jev_fallback_answer"] == "missing or ambiguous"
    assert combined["oncall/mixed"]["jev_choice"] == "faithful"
    assert combined["parcel/rewrite-prose-swap"]["jev_send_refused"]
    assert all(r["jev_action"] == "accept" for r in tables["long"])
    parcel = next(c for c in report["cases"] if c["group"] == "parcel" and c["variant"] == "mixed")
    mixed = parcel["policies"]["combined"]
    prior = mixed["selected_view"]
    mixed["selected_view"] = parcel["retained"]
    with pytest.raises(ValueError, match="selected view"):
        paired_results(report)
    mixed["selected_view"] = prior
    report["cases"][0]["retained"]["answer"] = "unmatched"
    with pytest.raises(ValueError, match="retained"):
        paired_results(report)
    report["receipts"][0]["payload_sha256"] = "different"
    with pytest.raises(ValueError, match="requests differ"):
        paired_results(report)
