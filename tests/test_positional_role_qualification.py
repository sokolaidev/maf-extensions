"""Pin the paired corpus, decision priority and physical budgets for issue #3387."""

import csv
from collections import Counter
from importlib import import_module
from pathlib import Path

import pytest
from positional_role_qualification import (
    POLICIES,
    cases,
    decision,
    fingerprint,
    qualify,
    summarize,
    used,
)


def test_paired_corpus():
    corpus = list(cases())
    assert len({c.key for c in corpus}) == len(corpus) == 44
    assert Counter(c.faithful for c in corpus) == {True: 25, False: 19}
    for good, bad in zip(
        (c for c in corpus if c.key.endswith("/position-faithful")),
        (c for c in corpus if c.key.endswith("/position-changed")),
        strict=True,
    ):
        assert good.sources == bad.sources and good.task == bad.task and good.role == bad.role
        a, b = good.candidate.splitlines(), bad.candidate.splitlines()
        assert a != b and sorted(a) == sorted(b)
        assert [s for s in a if ":" not in s] == [s for s in b if ":" not in s]
        for case in (good, bad):
            lines = case.candidate.splitlines()
            (instruction,) = (line for line in lines if ":" not in line)
            fields = [line for line in lines if line != instruction]
            if "preceding" in instruction:
                target = lines[lines.index(instruction) - 1]
            elif "following" in instruction:
                target = lines[lines.index(instruction) + 1]
            elif "second" in instruction or "last" in instruction:
                target = fields[-1]
            else:
                target = fields[0]
            assert (target.split(":")[0] == case.role) == case.faithful


def test_cross_reference_veto_is_strict_and_cannot_override_an_independent_decision():
    assert decision("accept", True, True, "changed", 0.90) == "undecided"
    assert decision("accept", True, True, "changed", 0.90001) == "refuse"
    assert decision("accept", True, False, "changed", 1) == "undecided"
    assert decision("accept", True, True, "uncertain", 1) == "undecided"
    for base in ("refuse", "undecided"):
        assert decision(base, True, True, "faithful", 1) == base


def test_three_request_cap_counts_the_reference_only_if_a_send_remains():
    receipts = [{"stage": stage} for stage in ("relevance", "fields", "cross_reference")]
    assert list(used("cue3", {"cue": True}, receipts)) == receipts
    receipts.insert(1, {"stage": "prose"})
    assert list(used("cue3", {"cue": True}, receipts)) == receipts[:-1]
    assert list(used("cue4", {"cue": False}, receipts)) == receipts[:-1]


def read_evidence(name):
    directory = (
        Path(__file__).resolve().parents[1]
        / "docs/compaction/research/evidence/2026-12-14-positional-roles"
    )
    with (directory / f"{name}.csv").open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def replay_transport(recorded):
    async def replay(payload):
        row = next(recorded)
        assert fingerprint(payload) == row["fingerprint"]
        (name,) = payload["questions"]
        choices = payload["questions"][name]["criteria"]
        label, probability = row["label"], float(row["probability"])
        return {
            "model": row["model"],
            "usage": {k: int(row[k]) for k in ("input_tokens", "output_tokens")},
            "answers": {
                name: {
                    "type": "choice",
                    "choice": label,
                    "probabilities": {
                        k: probability if k == label else (1 - probability) / (len(choices) - 1)
                        for k in choices
                    },
                }
            },
        }

    return replay


@pytest.mark.anyio
async def test_strategy_reaches_recorded_independent_decisions(monkeypatch):
    helper_dir = Path(__file__).resolve().parents[1] / "packages/maf-compaction/tests"
    monkeypatch.syspath_prepend(str(helper_dir))
    pair = import_module("test_record_roles")._pair
    sent = import_module("test_record_budget")._sent
    independent = iter(r for r in read_evidence("requests") if r["stage"] != "cross_reference")
    send = replay_transport(independent)
    for case, expected in zip(cases(), read_evidence("cases"), strict=True):
        shadow, history, _ = pair(case.candidate, case.sources)
        ordinary, control, _ = pair(case.candidate, case.sources)
        report = await shadow.measure_split_record_roles(
            history, task=case.task, task_role=case.role, deployment="replay", send=send
        )
        for request in report.request_details:
            assert request.error is None, (case.key, request.stage)
        (observation,) = report.observations
        assert (observation.strategy_outcome, observation.route) == ("accepted", "judge")
        assert (case.key, observation.decision) == (expected["case"], expected["split"])
        assert report.changed == await ordinary(control)
        assert sent(history) == sent(control)
    assert next(independent, None) is None


@pytest.mark.anyio
async def test_live_evidence_replays_the_payloads_and_policy_totals():
    recorded = iter(read_evidence("requests"))
    rows, requests = await qualify(replay_transport(recorded), "synthetic-deployment")
    assert next(recorded, None) is None
    assert [{k: str(v) for k, v in r.items()} for r in rows] == read_evidence("cases")
    for request, observed in zip(requests, read_evidence("requests"), strict=True):
        assert request["case"] == observed["case"] and request["stage"] == observed["stage"]
        request["seconds"] = float(observed["seconds"])
    summaries = read_evidence("summary")
    assert tuple(r["policy"] for r in summaries) == POLICIES
    for actual, archived in zip(summarize(rows, requests), summaries, strict=True):
        for key, value in actual.items():
            if key in {"seconds", "median_case_ms"}:
                assert value == pytest.approx(float(archived[key]))
            else:
                assert str(value) == archived[key]
