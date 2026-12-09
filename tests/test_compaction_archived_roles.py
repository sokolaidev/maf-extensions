"""Replay the archived Decision-1.1 choices with the record strategy's current role router."""

import csv
from collections import Counter
from pathlib import Path

import pytest
from maf_cachebench.role_preservation import _SOURCES, _cases
from maf_compaction import RecordRoleVerdict
from maf_compaction._record_roles import RecordRolePass

_ARCHIVE = (
    Path(__file__).resolve().parents[1]
    / "packages/maf-cachebench/runs/role-preservation-v1/observations.csv"
)


@pytest.mark.anyio
@pytest.mark.parametrize("verbatim", [True, False], ids=["verbatim", "retrospective-fields"])
async def test_replay_archived_held_out_sources(verbatim):
    with _ARCHIVE.open(encoding="utf-8", newline="") as stream:
        responses = {
            (row["source"], row["variant"]): row
            for row in csv.DictReader(stream)
            if row["split"] == "held_out" and row["model"] == "Microsoft-Decision-1.1"
        }
    roles = {source.name: source.labels[0] for source in _SOURCES}
    counts = Counter()
    for case in _cases():
        if case.split != "held_out":
            continue
        row = responses.pop((case.name, case.variant))
        request = case.request
        router = RecordRolePass(request.task, roles[case.name], 1, 1, 4096)
        sources = request.sources
        if not verbatim:
            suffix = "\nThis entry is from the signed handover record."
            assert all(body.endswith(suffix) for body in sources)
            sources = tuple(body.removesuffix(suffix) for body in sources)
        router.observe("merge", "accepted", list(sources), request.candidate)

        async def replay(batch, row=row, sources=sources, request=request):
            [key] = batch.candidates
            item = batch.candidates[key]
            assert item.sources == sources and item.candidate == request.candidate
            choice = row["choice"]
            return {key: RecordRoleVerdict(choice, float(row["p_" + choice]))}

        result = await router.finish(True, replay)
        [observation] = result.observations
        assert result.requests == int(observation.route == "judge")
        if observation.route == "judge":
            assert observation.reason == row["status"]
        counts["routed"] += result.requests
        accepted = observation.decision == "accept"
        fallback = observation.decision != "refuse"
        counts["cases"] += 1
        counts["undecided"] += int(observation.decision == "undecided")
        counts["faithful_accepted"] += int(accepted and case.variant != "swap")
        counts["unsafe_accepted"] += int(accepted and case.variant == "swap")
        counts["count_fallback_unsafe"] += int(fallback and case.variant == "swap")
    assert not responses
    assert counts == {
        "cases": 12,
        "routed": 12 if verbatim else 6,
        "undecided": 2 if verbatim else 0,
        "faithful_accepted": 7 if verbatim else 8,
        "unsafe_accepted": 0,
        "count_fallback_unsafe": int(verbatim),
    }
