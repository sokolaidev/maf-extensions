"""Qualify role decisions on real strategy passes with controlled summaries and a host transport."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from collections.abc import Awaitable, Callable
from dataclasses import asdict, replace
from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path
from time import perf_counter
from urllib.parse import urlsplit

from agent_framework import Message
from role_qualification_cases import Case, cases, read_answer
from test_record_budget import (
    _body,
    _history,
    _record_pair,
    _record_size,
    _sent_text,
    _size,
    _strategy,
)
from test_record_budget import _Summarizer as Summarizer
from test_record_roles import _thousand_message_case

from maf_compaction import CompactionBudgetExceeded, RecordRolePolicy, make_decision_role_judge

type Send = Callable[[dict], Awaitable[object]]


def _setup(case: Case, candidate: str, *, pad_rewrite: bool = True):
    messages = _history(2)
    if case.rewrite:
        body = "\n".join(case.sources)
        if pad_rewrite:
            body = body.replace(": ", ": " + " " * 1200)
        messages[2:-1] = _record_pair(0, body=body)
    else:
        messages[2:-1] = _record_pair(0, body=case.sources[0]) + _record_pair(
            1, body=case.sources[1]
        )
    messages[-1] = Message("user", [case.tail], message_id="last")
    budget = (360 if pad_rewrite else 300) if case.rewrite else _record_size(messages) - 50
    model = Summarizer(merge=lambda _: candidate, rewrite=lambda _: candidate)
    strategy = _strategy(
        model, budget=budget, share=0.1, policy="raise" if case.rewrite else "shed"
    )
    strategy.harder_attempts = int(case.rewrite)
    strategy.user_turns.max_summary_input_tokens = 12_000
    strategy.chain_seconds = None
    return messages, budget, strategy


def _view(case, messages, budget):
    tokens = _size(messages)
    return {
        "answer": read_answer(case, _sent_text(messages)),
        "tokens": tokens,
        "budget": budget,
        "fits": tokens <= budget,
    }


async def _control(case, *, retain):
    # A no-gain answer makes the ordinary strategy keep its sources; other compaction still runs.
    candidate = "\n".join(case.sources) * 4 if retain else case.candidate
    if case.rewrite and retain:
        candidate += " " + "source retained " * 400
    messages, budget, strategy = _setup(case, candidate)
    try:
        await strategy(messages)
    except CompactionBudgetExceeded:
        if not retain:
            raise
        result = _view(case, messages, budget)
        result["send_refused"] = True
        return result
    return _view(case, messages, budget)


def _transport(send, deployment, attempts, *, factory, fingerprints=None):
    async def counted(payload):
        start = perf_counter()
        if fingerprints is not None:
            encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
            fingerprints.append(hashlib.sha256(encoded).hexdigest())
        if send is None:
            return {
                "model": "Microsoft-Decision-1.1",
                "answers": {
                    key: {
                        "type": "choice",
                        "choice": "uncertain",
                        "probabilities": {"uncertain": 1.0},
                    }
                    for key in payload["questions"]
                },
            }
        size = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        row = {"questions": list(payload["questions"]), "request_json_bytes": size}
        attempts.append(row)
        try:
            response = await send(payload)
            if isinstance(response, dict):
                row["model"] = response.get("model")
                usage = response.get("usage")
                row["usage"] = usage
                row["cost"] = response.get("cost")
                if row["cost"] is None and isinstance(usage, dict):
                    row["cost"] = usage.get("cost")
            return response
        finally:
            row["seconds"] = perf_counter() - start

    return factory(deployment or "offline", counted)


async def compare(
    case: Case,
    send: Send | None = None,
    deployment: str = "",
    *,
    factory=make_decision_role_judge,
    policy: RecordRolePolicy | None = None,
) -> dict:
    """Compare policies on the same sources and score the independently projected views."""
    ordinary = await _control(case, retain=False)
    retained = await _control(case, retain=True)
    if retained["answer"] != case.reference:
        raise ValueError(f"{case.group}/{case.variant}: retention control lost the source answer")
    policies = {}
    for mode in ("local", "judge", "combined"):
        messages, budget, strategy = _setup(case, case.candidate)
        attempts = []
        fingerprints = []
        judge = _transport(send, deployment, attempts, factory=factory, fingerprints=fingerprints)

        async def score(batch, judge=judge):
            # In the judge-only arm the local comparator abstains for lack of a role label.
            # Restore it in the judge payload so both model arms see identical task context.
            return await judge(replace(batch, task_role=case.role))

        report = await strategy.measure_record_roles(
            messages,
            task=case.task,
            task_role=None if mode == "judge" else case.role,
            judge=score,
            policy=policy,
            max_requests=0 if mode == "local" else 1,
            use_final_user_witness=mode != "judge",
        )
        [row] = report.observations
        if row.operation != ("rewrite" if case.rewrite else "merge"):
            raise ValueError(f"unexpected operation {row.operation}")
        if _view(case, messages, budget) != ordinary:
            raise ValueError("measurement changed the ordinary pass")
        accepted = row.strategy_outcome == "accepted" and row.decision == "accept"
        choice = ordinary if accepted else retained
        policies[mode] = {
            "observation": asdict(row),
            "accepted": accepted,
            "selected_view": choice,
            "unsafe_accept": accepted and choice["answer"] != case.reference,
            "safe_refusal": not accepted and case.faithful,
            "requests": [asdict(r) for r in report.request_details],
            "transport_attempts": attempts,
            "payload_sha256": fingerprints,
        }
    row = policies["combined"]["observation"]
    count_accepts = row["strategy_outcome"] == "accepted"
    witness = read_answer(case, case.tail)
    source_answer = read_answer(case, "\n".join(case.sources))
    # This scorer-only control credits an omitted answer only in an explicit surviving role.
    candidate_claims = read_answer(case, case.candidate)
    surviving_accepts = (
        count_accepts
        and source_answer is not None
        and (
            candidate_claims == source_answer
            or (
                candidate_claims is None
                and witness == source_answer
                and ordinary["answer"] == source_answer
            )
        )
    )
    fallback_accepts = count_accepts and row["decision"] != "refuse"
    return {
        "group": case.group,
        "variant": case.variant,
        "expected": case.reference,
        "faithful": case.faithful,
        "ordinary": ordinary,
        "retained": retained,
        "count": {"accepted": count_accepts, "selected_view": ordinary},
        "surviving_context": {
            "accepted": surviving_accepts,
            "selected_view": ordinary if surviving_accepts else retained,
        },
        "count_fallback": {
            "accepted": fallback_accepts,
            "selected_view": ordinary if fallback_accepts else retained,
        },
        "policies": policies,
    }


async def long_pass(
    send: Send,
    deployment: str,
    *,
    isolated: bool,
    sibling_note: bool,
    factory=make_decision_role_judge,
    policy: RecordRolePolicy | None = None,
):
    """Measure physical sends on equivalent 1,000-message passes and retain per-question verdicts."""
    messages, model, strategy = _thousand_message_case(0.45)
    attempts = []
    judge = _transport(send, deployment, attempts, factory=factory)
    evidence = {}

    original = "The lookup succeeded and its findings are listed above."
    note = (
        "Review note: archive this receipt."
        if sibling_note
        else "Review note: this receipt is archived."
    )
    body = _body(6)
    assert original in body and len(note) <= len(original)
    body = body.replace(original, note.ljust(len(original)), 1)
    first = next(i for i, message in enumerate(messages) if message.message_id == "rec6_call")
    messages[first : first + 2] = _record_pair(6, body=body)

    async def score(batch):
        evidence.update({key: asdict(item) for key, item in batch.candidates.items()})
        return await judge(batch)

    report = await strategy.measure_record_roles(
        messages,
        task="Does the combined lookup preserve which values each lookup returned?",
        judge=score,
        policy=policy,
        max_requests=18 if isolated else 3,
        batch_size=1 if isolated else 16,
    )
    observations = report.observations
    return {
        "routed_questions": len(evidence),
        "decisive_routed_observations": sum(
            row.route == "judge" and row.decision != "undecided" for row in observations
        ),
        "budget_skips": sum(row.reason in ("oversize", "request_budget") for row in observations),
        "transport": _transport_totals(attempts),
        "isolated": isolated,
        "sibling_note": sibling_note,
        "summarizer_calls": len(model.merges),
        "observations": [asdict(row) for row in report.observations],
        "evidence": evidence,
        "requests": [asdict(r) for r in report.request_details],
        "transport_attempts": attempts,
    }


def _transport_totals(attempts):
    def tokens(key):
        total = 0
        for row in attempts:
            usage = row.get("usage")
            count = usage.get(key) if isinstance(usage, dict) else None
            if type(count) is not int or count < 0:
                return None
            total += count
        return total

    return {
        "attempts": len(attempts),
        "questions_per_request": [len(row["questions"]) for row in attempts],
        "seconds": sum(row["seconds"] for row in attempts),
        "request_json_bytes": sum(row["request_json_bytes"] for row in attempts),
        "input_tokens": tokens("input_tokens"),
        "output_tokens": tokens("output_tokens"),
        "reported_costs": [row.get("cost") for row in attempts],
    }


def _summaries(rows):
    summaries = {}
    for mode in ("count", "surviving_context", "count_fallback", "local", "judge", "combined"):
        totals = dict(
            cases=0,
            unsafe_accepts=0,
            safe_refusals=0,
            wrong_answers=0,
            over_budget=0,
            required_send_refusals=0,
            avoidable_budget_failures=0,
            routed=0,
            abstentions=0,
            requests=0,
            transport_attempts=0,
            budget_skips=0,
            eligible_safe_refusals=0,
        )
        attempts = []
        for case in rows:
            arm = case["policies"].get(mode) or case[mode]
            attempts.extend(arm.get("transport_attempts", ()))
            observation = arm.get("observation", {})
            view = arm["selected_view"]
            wrong = view["answer"] != case["expected"]
            refused = case["faithful"] and not arm["accepted"]
            totals["cases"] += 1
            totals["unsafe_accepts"] += int(arm["accepted"] and wrong)
            totals["safe_refusals"] += int(refused)
            totals["eligible_safe_refusals"] += int(refused and case["count"]["accepted"])
            totals["wrong_answers"] += int(wrong)
            if not view["fits"]:
                safe_edit_fits = (
                    case["count"]["accepted"]
                    and case["ordinary"]["fits"]
                    and case["ordinary"]["answer"] == case["expected"]
                )
                required_refusal = bool(view.get("send_refused")) and not (
                    case["retained"]["fits"] or safe_edit_fits
                )
                totals["over_budget"] += 1
                totals["required_send_refusals"] += int(required_refusal)
                totals["avoidable_budget_failures"] += int(not required_refusal)
            totals["routed"] += int(observation.get("route") == "judge")
            totals["abstentions"] += int(observation.get("decision") == "undecided")
            totals["budget_skips"] += int(
                observation.get("reason") in ("oversize", "request_budget")
            )
            totals["requests"] += len(arm.get("requests", ()))
            totals["transport_attempts"] += len(arm.get("transport_attempts", ()))
        summaries[mode] = {
            **totals,
            "routed_fraction": totals["routed"] / len(rows) if rows else 0.0,
            "transport": _transport_totals(attempts),
        }
    return summaries


def _conflicting_inputs(rows, mode="combined"):
    by_payload = {}
    for case in rows:
        for fingerprint in case["policies"][mode]["payload_sha256"]:
            group = by_payload.setdefault(fingerprint, [])
            group.append((case["group"], case["variant"], case["faithful"]))
    return [group for group in by_payload.values() if len({item[2] for item in group}) > 1]


def _batch_comparison(runs):
    comparisons = []
    for left, right in ((0, 1), (2, 3), (0, 2), (1, 3)):
        a, b = runs[left], runs[right]
        if a["evidence"].keys() != b["evidence"].keys():
            raise ValueError("unmatched routed candidate IDs in the long pass")
        changed = [key for key in a["evidence"] if a["evidence"][key] != b["evidence"][key]]
        if a["sibling_note"] == b["sibling_note"]:
            if changed:
                raise ValueError("packing changed the candidate evidence")
        elif len(changed) != 1:
            raise ValueError("note ablation must change exactly one candidate's evidence")
        verdict_changes = [
            key
            for key in a["evidence"]
            if a["observations"][key]["decision"] != b["observations"][key]["decision"]
        ]
        comparisons.append(
            {
                "left": left,
                "right": right,
                "changed_evidence": changed,
                "changed_verdicts": verdict_changes,
            }
        )
    return comparisons


async def qualify(
    send: Send | None,
    deployment: str,
    *,
    factory=make_decision_role_judge,
    policy: RecordRolePolicy | None = None,
) -> dict:
    """Run all frozen cases; the offline judge always abstains and makes no network requests."""
    started = datetime.now(UTC).isoformat()
    rows = [
        await compare(case, send, deployment, factory=factory, policy=policy) for case in cases()
    ]
    long = []
    if send is not None:
        for note in (False, True):
            for isolated in (True, False):
                long.append(
                    await long_pass(
                        send,
                        deployment,
                        isolated=isolated,
                        sibling_note=note,
                        factory=factory,
                        policy=policy,
                    )
                )
    summary = _summaries(rows)
    comparisons = _batch_comparison(long) if long else []
    conflicting_inputs = _conflicting_inputs(rows)
    combined = summary["combined"]
    complete = (
        len(long) == 4
        and not summary["judge"]["abstentions"]
        and all(
            len(run["observations"]) == len(run["evidence"]) == 18
            and [len(row["questions"]) for row in run["transport_attempts"]]
            == ([1] * 18 if run["isolated"] else [8, 8, 2])
            and all(row["reason"] in ("faithful", "changed") for row in run["observations"])
            for run in long
        )
    )
    passes = (
        complete
        and not any(
            combined[key]
            for key in (
                "unsafe_accepts",
                "eligible_safe_refusals",
                "abstentions",
                "wrong_answers",
                "avoidable_budget_failures",
            )
        )
        and not conflicting_inputs
        and not any(row["changed_verdicts"] for row in comparisons)
    )
    return {
        "protocol": "record-role-qualification-v2",
        "role_rubric": (policy or RecordRolePolicy()).rubric.version,
        "started_utc": started,
        "finished_utc": datetime.now(UTC).isoformat(),
        "deployment": deployment or None,
        "mode": "live" if send else "offline-uncertain",
        "cases": rows,
        "summary": summary,
        "long_passes": long,
        "batch_comparisons": comparisons,
        "conflicting_inputs": conflicting_inputs,
        "judge_only_conflicting_inputs": _conflicting_inputs(rows, "judge"),
        "meets_fixture_criteria": passes if send else None,
    }


async def _foundry(deployment: str) -> dict:
    import httpx
    from azure.identity import AzureCliCredential

    endpoint = urlsplit(os.environ["FOUNDRY_ENDPOINT"])
    host = endpoint.hostname or ""
    if endpoint.scheme != "https" or not host.endswith(
        (".services.ai.azure.com", ".cognitiveservices.azure.com")
    ):
        raise ValueError("FOUNDRY_ENDPOINT must name an Azure Foundry resource over HTTPS")
    url = f"https://{host}/providers/microsoft/v1/systemone"
    with AzureCliCredential() as credential:
        token = credential.get_token("https://cognitiveservices.azure.com/.default").token
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as client:

        async def send(payload):
            response = await client.post(url, json=payload)
            response.raise_for_status()
            return response.json()

        return await qualify(send, deployment)


def main() -> None:
    """Write a synthetic-only report using an optional host-owned transport."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    transport = parser.add_mutually_exclusive_group()
    transport.add_argument(
        "--openrouter-jev",
        action="store_true",
        help="send synthetic cases using OPENROUTER_API_KEY",
    )
    transport.add_argument(
        "--foundry", action="store_true", help="use FOUNDRY_ENDPOINT and Azure CLI"
    )
    transport.add_argument(
        "--send", help="host async send(payload) as module:function; one attempt"
    )
    parser.add_argument("--deployment", help="host's Microsoft-Decision-1.1 deployment")
    args = parser.parse_args()
    if bool(args.foundry or args.send) != bool(args.deployment):
        parser.error("live transport and --deployment must be supplied together")
    if args.output.exists():
        parser.error("choose a new output file for each run")
    send = None
    if args.send:
        module, separator, name = args.send.partition(":")
        if not separator:
            parser.error("--send must have the form module:function")
        send = getattr(import_module(module), name)
    if args.openrouter_jev:
        from role_qualification_jev import run_jev

        run = run_jev(qualify)
    elif args.foundry:
        run = _foundry(args.deployment)
    else:
        run = qualify(send, args.deployment or "")
    result = asyncio.run(run)
    with args.output.open("x", encoding="utf-8") as stream:
        print(json.dumps(result, indent=2, allow_nan=False), file=stream)


if __name__ == "__main__":
    main()
