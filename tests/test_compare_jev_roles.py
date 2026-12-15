"""Pair synthetic Jev abstentions with the original Decision-1.1 observations offline."""

import json
from importlib import import_module
from pathlib import Path

import httpx
import pytest
from compare_jev_roles import paired_results


@pytest.mark.anyio
async def test_comparison_requires_matching_projections_and_unchanged_requests(monkeypatch):
    monkeypatch.syspath_prepend(
        str(Path(__file__).resolve().parents[1] / "packages/maf-compaction/tests")
    )
    runner = import_module("role_qualification")
    jev = import_module("role_qualification_jev")

    async def post(client, url, *, json):
        answer = {"type": "choice", "choice": "uncertain", "probabilities": {"uncertain": 1}}
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={
                "model": jev.RESPONSE_MODEL,
                "answers": dict.fromkeys(json["questions"], answer),
            },
        )

    monkeypatch.setenv("OPENROUTER_API_KEY", "fixture")
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    report = json.loads(json.dumps(await jev.run_jev(runner.qualify)))
    tables = paired_results(report)
    assert len(tables["cases"]) == 54
    assert len(tables["long"]) == 72
    assert len(tables["requests"]) == 89
    combined = {row["case"]: row for row in tables["cases"] if row["arm"] == "combined"}
    assert sum(r["request"] is not None for r in combined.values()) == 21
    assert combined["parcel/fields"]["request"] is None
    assert combined["parcel/mixed"]["decision_answer"] == "missing or ambiguous"
    assert combined["parcel/mixed"]["jev_answer"] == "Q-7184"
    assert combined["parcel/mixed"]["jev_fallback_answer"] == "missing or ambiguous"
    assert combined["parcel/mixed"]["jev_choice"] == "uncertain"
    assert combined["parcel/rewrite-prose"]["jev_send_refused"]
    assert all(r["jev_action"] == "undecided" for r in tables["long"])
    assert all(r["jev_cost"] is None for r in tables["requests"])
    parcel = next(c for c in report["cases"] if c["group"] == "parcel" and c["variant"] == "mixed")
    mixed = parcel["policies"]["combined"]
    prior = mixed["selected_view"]
    mixed["selected_view"] = parcel["ordinary"]
    with pytest.raises(ValueError, match="selected view"):
        paired_results(report)
    mixed["selected_view"] = prior
    report["cases"][0]["retained"]["answer"] = "unmatched"
    with pytest.raises(ValueError, match="retained"):
        paired_results(report)
    report["receipts"][0]["payload_sha256"] = "different"
    with pytest.raises(ValueError, match="requests differ"):
        paired_results(report)
