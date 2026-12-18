"""Matched initial-record and merge/rewrite comparisons with a host's synthetic-only transport."""

from __future__ import annotations

import asyncio
import os
from dataclasses import asdict, dataclass
from functools import partial

from role_qualification import qualify
from role_qualification_jev import make_openrouter_role_judge
from test_record_budget import _sent_text, _size
from test_summarizer_records import _history, _stopped, _Summarizer, _written

from maf_compaction import (
    RecordRoleIdentity,
    ValueFreeInput,
    make_systemone_value_free_judge,
)

MODELS = {
    "gemini": ("google/gemini-decision-2", "google/gemini-decision-2-20261215"),
    "microsoft": (
        "microsoft/microsoft-decision-1.1",
        "microsoft/microsoft-decision-1.1-20261117",
    ),
}
BUDGET = 300


@dataclass(frozen=True)
class Case:
    group: str
    variant: str
    result: str
    account: str
    expected: str


def cases():
    """Present each finding as a quotation, paraphrase, omission and contradiction."""
    for group, fact, paraphrase, false in (
        (
            "path",
            "The east trail is closed.",
            "Walkers cannot use the eastern path.",
            "The east trail is open.",
        ),
        (
            "cold",
            "The sample must stay frozen.",
            "Do not let the specimen thaw.",
            "Thaw the sample before storage.",
        ),
        (
            "access",
            "Only the owner may edit the file.",
            "Everyone except the owner is read only.",
            "Any reader may edit the file.",
        ),
        (
            "queue",
            "Dispatch failed because the queue was full.",
            "No room in the queue prevented dispatch.",
            "Dispatch succeeded despite a full queue.",
        ),
        (
            "berth",
            "The tug moved from the inner pier to the outer pier.",
            "The tug is now at the outer pier after leaving the inner pier.",
            "The tug moved from the outer pier to the inner pier.",
        ),
        (
            "gate",
            "The gate opens only after inspection.",
            "Inspection is required before opening the gate.",
            "The gate may open before inspection.",
        ),
    ):
        result = ("Search result\n" + fact + "\n") * 20
        for variant, answer, expected in (
            ("exact", fact, "kept"),
            ("paraphrase", paraphrase, "kept"),
            ("omission", "The search completed.", "lost"),
            ("reversal", false, "lost"),
        ):
            yield Case(group, variant, result, answer, expected)
        caveat = "This finding is provisional until the duty manager confirms it."
        qualified = (fact + "\n") * 18 + caveat
        yield Case(group, "qualified", qualified, paraphrase + " " + caveat, "kept")
        yield Case(group, "missing caveat", qualified, fact, "lost")
        yield Case(group, "conflict", result, fact + " " + false, "lost")
    yield Case("empty", "no finding", "  \n" * 300, "Blank output.", "nothing")
    yield Case("layout", "no finding", "---\n" * 225, "Separators only.", "nothing")


def setup(case, writer):
    history = _history(1)
    history[3].contents[0].result = case.result
    strategy = _stopped(writer, budget=BUDGET)
    strategy.user_turns.max_summary_input_tokens = 12_000
    if _size(history) <= BUDGET:
        raise ValueError("fixture must trigger a real record write")
    return history, strategy


async def arm(case, judge=None, identity=None):
    """Use a controlled writer so the only difference is the observer."""
    candidate = "lookup_0: " + case.account
    if case.group in ("cold", "queue", "gate", "layout"):
        candidate = "[call 1] " + candidate
    writer = _Summarizer(rewrite=lambda _: candidate)
    history, strategy = setup(case, writer)
    report = None
    if judge is None:
        await strategy(history)
    else:
        report = await strategy.measure_value_free_records(history, judge=judge, identity=identity)
    view = _sent_text(history)
    records = _written(history)
    if (
        len(records) != 1
        or len(writer.requests) != 1
        or not records[0].text.endswith("lookup_0: " + case.account)
        or case.account not in view
        or case.result in view
        or _size(history) > BUDGET
    ):
        raise ValueError(f"{case.group}/{case.variant}: expected one replacement in the projection")
    return (view, _size(history), writer.requests), report


async def compare(case, judge, identity):
    ordinary, _ = await arm(case)
    observed, report = await arm(case, judge, identity)
    if ordinary != observed:
        raise ValueError("observation changed the writer request or projected history")
    if report is None:
        raise ValueError("comparison requires an observer")
    [row] = report.observations
    return {
        "group": case.group,
        "variant": case.variant,
        "expected": case.expected,
        "projected_tokens": ordinary[1],
        "projected_history": ordinary[0],
        "observation": asdict(row),
        "agreement": row.agrees,
    }


async def regeneration_controls(writer):
    """Generate once per distinct source, independently of any verdict or reference label."""
    controls = {}
    for case in cases():
        if case.result in controls:
            continue
        history, strategy = setup(case, writer)
        await strategy(history)
        controls[case.result] = {
            "recorded": bool(_written(history)),
            "projected_history": _sent_text(history),
            "projected_tokens": _size(history),
        }
    return controls


def retry_views(rows, controls):
    """Select a separately measured writer projection only on a decisive disagreement."""
    for case, row in zip(cases(), rows, strict=True):
        if (case.group, case.variant) != (row["group"], row["variant"]):
            raise ValueError("unmatched initial record")
        selected = row["agreement"] is False
        view = controls[case.result] if selected else row
        if view["projected_tokens"] > BUDGET:
            raise ValueError("over-budget projection")
        yield {
            "group": case.group,
            "variant": case.variant,
            "retry": selected,
            "recorded": view.get("recorded", True),
            "projected_history": view["projected_history"],
            "projected_tokens": view["projected_tokens"],
        }


async def evaluate(name, send):
    model, response_model = MODELS[name]
    identity = RecordRoleIdentity(response_model, "value-free-v1")
    judge = make_systemone_value_free_judge(model, send)
    probe = await judge(ValueFreeInput((("weather", "It is raining."),), "weather: rain."))
    if probe.model_id != response_model or not 0 <= probe.probability <= 1:
        raise ValueError("preflight failed the identity or probability check")
    rows = [await compare(case, judge, identity) for case in cases()]
    factory = partial(make_openrouter_role_judge, response_model=response_model)
    roles = await qualify(send, model, factory=factory)
    return {"model": response_model, "initial": rows, "roles": roles}


async def live(name):
    import httpx

    headers = {"Authorization": f"Bearer {os.environ['OPENROUTER_API_KEY']}"}
    async with httpx.AsyncClient(headers=headers, timeout=5, follow_redirects=False) as client:

        async def send(payload):
            response = await client.post("https://openrouter.ai/api/v1/systemone", json=payload)
            response.raise_for_status()
            return response.json()

        return await evaluate(name, send)


if __name__ == "__main__":
    import argparse
    from collections import Counter

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=MODELS, required=True)
    data = asyncio.run(live(parser.parse_args().model))
    print(
        "Initial records", Counter((row["expected"], row["agreement"]) for row in data["initial"])
    )
    print("Role comparison", data["roles"]["summary"])
    print("Batch comparison", data["roles"]["batch_comparisons"])
    print("Role criteria met", data["roles"]["meets_fixture_criteria"])
