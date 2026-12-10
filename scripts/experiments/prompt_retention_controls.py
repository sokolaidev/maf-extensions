"""Retain source-only control views without making provider requests."""
import asyncio
import json
import os
import pathlib
import re
import sys
ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "packages/maf-compaction/tests"))
import prompt_qualification as protocol

async def main():
    directory = pathlib.Path(os.environ["RUNNER_TEMP"], "prompt-retention-controls")
    directory.mkdir()
    views = {}
    for case in protocol.cases():
        if case["split"] != "held-out":
            continue
        arm = await protocol.run_arm(case, "retain")
        assert not arm["generations"] and not arm["transport_attempts"]
        binding = arm["view_binding"]
        item = views.setdefault(binding, {"view_binding": binding, "case_ids": [], "projected_history": arm["projected_history"]})
        item["case_ids"].append(case["id"])
    index = []
    for i, item in enumerate(views.values()):
        (directory / f"view-{i:03}.json").write_text(json.dumps(item, indent=2) + "\n")
        display = re.sub(r"x{100,}", "[synthetic x padding]", item["projected_history"])
        display = re.sub(r" {20,}", " [padding] ", display)
        index.append({"view_binding": item["view_binding"], "case_ids": item["case_ids"], "display_history": display})
    (directory / "index.json").write_text(json.dumps(index, indent=2) + "\n")
    print(json.dumps({"held_out_cases": 40, "unique_retained_views": len(views), "provider_calls": 0}))

asyncio.run(main())
