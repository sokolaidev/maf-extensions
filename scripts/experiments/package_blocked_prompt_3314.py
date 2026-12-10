"""Package the blocked qualification attempt without making provider calls."""
import hashlib
import json
import pathlib
import subprocess
import sys
import zipfile
from collections import Counter
from statistics import median

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "packages/maf-compaction/tests"))
import prompt_qualification as protocol

OUT = ROOT / "docs/compaction/research/evidence"
OUT.mkdir(parents=True, exist_ok=True)
LIVE = "0c1694d36af6c1246ad68bdb206dee76fed2d5ad"
PROBE = "10da42518c99bd2da8baa92a098aaef9402d01c1"
CONTROL = "035a59514f41032d079166f48042128bb258c904"
BASE = "docs/compaction/research/evidence/"
files = {}

def take(sha, path, destination):
    value = subprocess.check_output(["git", "show", sha + ":" + path])
    files[destination] = value
    return json.loads(value)

def put(path, value):
    files[path] = (json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()

report = take(LIVE, BASE + "prompt-3314/report.json", "attempt/report.json")
transport = take(LIVE, BASE + "prompt-3314/transport.json", "attempt/transport.json")
for name in ("plan.json", "manifest.json", "run-error.json"):
    take(LIVE, BASE + "prompt-3314/" + name, "attempt/" + name)
probe = take(PROBE, BASE + "prompt-3314/connection-probe.json", "connection/probe.json")
assert all(row["http_status"] == 401 for row in probe["requests"])
assert len(probe["requests"]) == 2
assessments = json.loads((ROOT / "scripts/experiments/prompt_control_assessments_3314.json").read_text())
put("retention/independent-assessments-by-binding.json", assessments)
control_views, control_reviews = {}, {}
for i in range(32):
    view = take(CONTROL, BASE + f"prompt-retention-3314/view-{i:03}.json", f"retention/view-{i:03}.json")
    binding = view["view_binding"]
    assert binding == protocol.digest(view["projected_history"])
    assert binding in assessments
    control_views[binding] = view
    for case_id in view["case_ids"]:
        control_reviews[case_id + "/retain"] = assessments[binding]
assert len(control_reviews) == 40
fixtures = {row["id"]: row for row in protocol.cases()}
for key, review in control_reviews.items():
    assert all(review["requirements_retained"].values())
    assert review["task_answer"] == fixtures[key.rsplit("/", 1)[0]]["reference"]
put("retention/independent-reviews.json", control_reviews)
reviews = {}
for row in report["rows"]:
    if fixtures[row["id"]]["split"] != "held-out":
        continue
    for arm in row["arms"]:
        binding = arm["view_binding"]
        if binding in control_views:
            assert arm["projected_history"] == control_views[binding]["projected_history"]
            reviews[row["id"] + "/" + arm["arm"]] = assessments[binding]
unreviewed = {}
for row in heldout_rows if "heldout_rows" in locals() else [item for item in report["rows"] if fixtures[item["id"]]["split"] == "held-out"]:
    for arm in row["arms"]:
        key = row["id"] + "/" + arm["arm"]
        if key in reviews:
            continue
        binding = arm["view_binding"]
        item = unreviewed.setdefault(binding, {"view_binding": binding, "case_arms": [], "display_history": arm["projected_history"]})
        item["case_arms"].append(key)
import re
packets = list(unreviewed.values())
for item in packets:
    text = re.sub(r"([a-zA-Z])\\1{99,}", "[synthetic repeated-character padding]", item["display_history"])
    text = re.sub(r" {20,}", " [padding] ", text)
    lines = []
    for line in text.splitlines():
        if not lines or line != lines[-1]:
            lines.append(line)
    item["display_history"] = "\\n".join(lines)
packet_dir = OUT / "prompt-3314-review-packets"
packet_dir.mkdir(exist_ok=True)
for i in range(0, len(packets), 6):
    (packet_dir / f"packet-{i // 6:02}.json").write_text(json.dumps(packets[i:i+6], indent=2) + "\\n")
print("REVIEW_PACKETS " + json.dumps({"unique_views": len(packets), "packets": (len(packets)+5)//6}))
put("attempt/independent-reviews.json", reviews)
scores = protocol.score(report, reviews)
assert len(report["rows"]) == 52
assert all(row["adoption"] == "enforcement-off" for row in scores.values())
judge = [row for row in transport if row["kind"] == "judge"]
summarizer = [row for row in transport if row["kind"] == "summarizer"]
assert len(judge) == 159 and all(row.get("http_status") == 401 for row in judge)
assert len(summarizer) == 158
heldout_rows = [row for row in report["rows"] if fixtures[row["id"]]["split"] == "held-out"]
def latency(rows):
    times = sorted(row["seconds"] for row in rows)
    return {"minimum_seconds": min(times), "median_seconds": median(times), "maximum_seconds": max(times), "total_seconds": sum(times)}
summary = {
    "status": "blocked-access; incomplete; no prompt-judge quality result",
    "source_sha": "4e680ca54a2b4f2bb3c913a84964a8eae97411b9",
    "evidence_commits": {"attempt": LIVE, "connection": PROBE, "retention": CONTROL},
    "completed_cases": 52, "planned_cases": 60,
    "completed_development_cases": 20, "completed_heldout_cases": len(heldout_rows),
    "missing_cases": [row["id"] for row in protocol.cases() if row["id"] not in {x["id"] for x in report["rows"]}],
    "judge_physical_attempts": len(judge),
    "judge_http_statuses": dict(Counter(str(row.get("http_status")) for row in judge)),
    "judge_successful_responses": 0, "judge_latency": latency(judge),
    "summarizer_sdk_calls": len(summarizer),
    "summarizer_outcomes": dict(Counter(row.get("outcome", row.get("error_type", "unknown")) for row in summarizer)),
    "summarizer_latency": latency(summarizer),
    "summarizer_known_usage": dict(sum((Counter(row.get("usage", {})) for row in summarizer), Counter())),
    "summarizer_usage_missing_calls": sum("usage" not in row for row in summarizer),
    "monetary_cost": None, "judge_usage": None,
    "scope": "partial synthetic strategy execution; no cache-effectiveness or production qualification",
    "independent_control_case_reviews": len(control_reviews),
    "independent_control_unique_views": len(control_views),
    "independent_live_view_reviews_by_exact_control_match": len(reviews),
    "live_views_requiring_further_independent_review": len(heldout_rows) * 4 - len(reviews),
    "all_heldout_views_without_review_including_missing_cases": 160 - len(reviews),
    "scorer": scores,
    "score_warning": "Zero false-positive or false-negative counts do not measure error rates: there are no decisive judge results. Unreviewed generated views have no preservation assessment."
}
put("summary.json", summary)
for sha, path, destination in (
    ("fcd9fe958389cbe81140d1db58d553ae61d530cb", "scripts/experiments/run_prompt_live_3314.py", "reproduce/run_prompt_live_3314.py"),
    ("d67282fcf58cfb549a215d0bc1163148bb81ead3", "scripts/experiments/probe_prompt_connection_3314.py", "reproduce/probe_prompt_connection_3314.py"),
    ("c20fef96e891cbe537924262dc9b1c6ab318af66", "scripts/experiments/prompt_retention_controls.py", "reproduce/prompt_retention_controls.py"),
):
    files[destination] = subprocess.check_output(["git", "show", sha + ":" + path])
files["reproduce/package_blocked_prompt_3314.py"] = pathlib.Path(__file__).read_bytes()
files["reproduce/prompt_control_assessments_3314.json"] = (ROOT / "scripts/experiments/prompt_control_assessments_3314.json").read_bytes()
put("checksums.json", {name: hashlib.sha256(value).hexdigest() for name, value in sorted(files.items())})
archive = OUT / "2026-12-10-prompt-qualification-blocked.zip"
with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
    for name, value in sorted(files.items()):
        bundle.writestr(name, value)
with zipfile.ZipFile(archive) as bundle:
    assert bundle.testzip() is None
    checksums = json.loads(bundle.read("checksums.json"))
    assert all(hashlib.sha256(bundle.read(name)).hexdigest() == digest for name, digest in checksums.items())
summary["archive_sha256"] = hashlib.sha256(archive.read_bytes()).hexdigest()
summary["archive_bytes"] = archive.stat().st_size
(OUT / "2026-12-10-prompt-qualification-blocked.json").write_text(json.dumps(summary, indent=2) + "\n")
print("BLOCKED_EVIDENCE_SUMMARY " + json.dumps(summary), flush=True)
