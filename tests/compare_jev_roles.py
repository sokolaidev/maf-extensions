"""Pair a Jev qualification report with the frozen Decision-1.1 strategy observations."""

import argparse
import csv
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

ARCHIVE = (
    Path(__file__).resolve().parents[1]
    / "docs/compaction/research/evidence/2026-12-09-decision-11-role-qualification.zip"
)


def _match(left, right, fields):
    for field in fields:
        if left[field] != right[field]:
            raise ValueError(f"unmatched {field} in the two runs")


def paired_results(report):
    """Require the same cases, projections, routes and request packing before pairing outcomes."""
    with ZipFile(ARCHIVE) as archive:
        original = json.loads(archive.read("report.json"))
    _match(original, report, ("protocol",))
    if (
        report["deployment"] != "typesafe/jev-1.14"
        or report["response_model"] != "typesafe/jev-1.14-20261014"
    ):
        raise ValueError("unexpected Jev configuration")
    receipts = report["receipts"]
    # Replay of 49b7a1d0 with only the deployment name set to the Jev alias.
    hashes = [r["payload_sha256"] for r in receipts]
    if hashlib.sha256(json.dumps(hashes).encode()).hexdigest() != (
        "8144730c857dff4e954b01551f90519fd5249104acd6e9b4519922716f50b1aa"
    ):
        raise ValueError("requests differ from the frozen Jev replay")
    requests = []
    cases = []
    long = []

    def pair_requests(case, arm, left, right):
        ids = {}
        for a, b in zip(left["transport_attempts"], right["transport_attempts"], strict=True):
            receipt = receipts[len(requests)]
            _match(a, b, ("questions",))
            _match(b, receipt, ("questions",))
            if "payload_sha256" in right and right["payload_sha256"] != [receipt["payload_sha256"]]:
                raise ValueError(f"request does not belong to {case}/{arm}")
            number = len(requests) + 1
            row = {
                "request": number,
                "case": case,
                "arm": arm,
                "questions": " ".join(b["questions"]),
                "jev_returned_model": b.get("model"),
                "jev_http": receipt["status"],
                "jev_payload_sha256": receipt["payload_sha256"],
            }
            for model, attempt in (("decision", a), ("jev", b)):
                usage = attempt.get("usage") or {}
                row[f"{model}_seconds"] = attempt["seconds"]
                row[f"{model}_input"] = usage.get("input_tokens")
                row[f"{model}_output"] = usage.get("output_tokens")
                row[f"{model}_cost"] = attempt.get("cost")
            requests.append(row)
            ids.update(dict.fromkeys(b["questions"], number))
        return ids

    def decisions(left, right, ids):
        _match(left, right, ("operation", "strategy_outcome", "route", "candidate_id"))
        row = {"route": left["route"], "strategy_outcome": left["strategy_outcome"]}
        name = f"record_{right['candidate_id']}"
        number = ids[name] if right["route"] == "judge" else None
        row["request"] = number
        answers = receipts[number - 1].get("answers") if number else None
        answer = answers.get(name) if isinstance(answers, dict) else None
        row["jev_choice"] = answer.get("choice") if isinstance(answer, dict) else None
        for model, observation in (("decision", left), ("jev", right)):
            row[f"{model}_action"] = observation["decision"]
            for field in ("reason", "probability"):
                row[f"{model}_{field}"] = observation[field]
        return row

    for a, b in zip(original["cases"], report["cases"], strict=True):
        _match(a, b, ("group", "variant", "expected", "faithful", "ordinary", "retained"))
        case = f"{a['group']}/{a['variant']}"
        for mode in ("judge", "combined"):
            left, right = a["policies"][mode], b["policies"][mode]
            ids = pair_requests(case, mode, left, right)
            row = {"case": case, "arm": mode, "faithful": a["faithful"], "expected": a["expected"]}
            row.update(decisions(left["observation"], right["observation"], ids))
            for name, result, source in (("decision", left, a), ("jev", right, b)):
                view = result["selected_view"]
                if view != source["ordinary" if result["accepted"] else "retained"]:
                    raise ValueError(f"wrong selected view for {case}/{mode}")
                row[f"{name}_selected"] = "candidate" if result["accepted"] else "sources"
                row[f"{name}_answer"] = view["answer"] or "missing or ambiguous"
                row[f"{name}_send_refused"] = view.get("send_refused", False)
                fallback = source["count_fallback"]["selected_view"] if mode == "combined" else None
                row[f"{name}_fallback_answer"] = (
                    (fallback["answer"] or "missing or ambiguous") if fallback else None
                )
            cases.append(row)

    for a, b in zip(original["long_passes"], report["long_passes"], strict=True):
        _match(a, b, ("isolated", "sibling_note", "evidence"))
        note = "archival" if a["sibling_note"] else "neutral"
        arm = "individual" if a["isolated"] else "batched"
        ids = pair_requests(note, arm, a, b)
        for x, y in zip(a["observations"], b["observations"], strict=True):
            long.append(
                {"note": note, "arm": arm, "candidate": x["candidate_id"], **decisions(x, y, ids)}
            )
    if len(requests) != len(receipts):
        raise ValueError("unmatched transport receipts")
    return {"cases": cases, "long": long, "requests": requests}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    tables = paired_results(json.loads(args.report.read_bytes()))
    args.output.mkdir(parents=True)
    for name, rows in tables.items():
        with (args.output / f"{name}.csv").open("x", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)


if __name__ == "__main__":
    main()
