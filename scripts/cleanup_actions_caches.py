"""Expire idle Actions caches and remove caches whose PR or benchmark ended."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any

REPO = "repos/sokolaidev/maf-extensions"
PR_REF = re.compile(r"refs/pull/([1-9][0-9]*)/merge")
IDLE = timedelta(hours=48)


def pages(endpoint: str) -> list[Any]:
    """Fetch every page or fail before making any deletions."""
    raw = subprocess.check_output(
        ["gh", "api", "--paginate", "--slurp", f"{REPO}/{endpoint}"], text=True
    )
    return json.loads(raw)


def select(
    now: datetime, *, pr: int | None = None, benchmark: tuple[int, int] | None = None
) -> dict[int, tuple[str, int]]:
    """Snapshot all pages before deleting anything so page offsets stay stable."""
    query = "actions/caches?per_page=100"
    if pr is not None:
        query += f"&ref=refs/pull/{pr}/merge"
    prefix = None
    if benchmark:
        prefix = f"provider-packages-v1-Linux-X64-benchmark-{benchmark[0]}-{benchmark[1]}-"
        query += f"&key={prefix}"
    entries = [item for page in pages(query) for item in page["actions_caches"]]
    open_prs = set()
    if not benchmark and any(PR_REF.fullmatch(item["ref"]) for item in entries):
        open_prs = {p["number"] for page in pages("pulls?state=open&per_page=100") for p in page}

    selected = {}
    for entry in entries:
        ref = entry["ref"]
        match = PR_REF.fullmatch(ref)
        if prefix is not None:
            if not entry["key"].startswith(prefix):
                continue
            reason = "completed benchmark"
        elif pr is not None:
            if ref != f"refs/pull/{pr}/merge" or pr in open_prs:
                continue
            reason = "closed PR"
        elif match and int(match[1]) not in open_prs:
            reason = "closed PR"
        elif datetime.fromisoformat(entry["last_accessed_at"]) <= now - IDLE:
            reason = "idle"
        else:
            continue
        cache_id = entry["id"]
        if type(cache_id) is not int or cache_id <= 0:
            raise ValueError("Invalid cache ID")
        selected[cache_id] = (reason, entry["size_in_bytes"])
    return selected


def delete(cache_id: int) -> bool:
    """A concurrent cleanup or GitHub eviction can remove the same entry first."""
    result = subprocess.run(
        ["gh", "api", "--method", "DELETE", f"{REPO}/actions/caches/{cache_id}"],
        capture_output=True,
        text=True,
    )
    if result.returncode and "(HTTP 404)" in result.stderr:
        return False
    if result.returncode:
        raise RuntimeError(f"Cannot delete cache {cache_id}: {result.stderr.strip()}")
    return True


def main() -> None:
    """Preview a single cleanup scope unless deletion is explicitly enabled."""
    parser = argparse.ArgumentParser(description=__doc__)
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--pr", type=int)
    scope.add_argument("--benchmark", nargs=2, type=int, metavar=("RUN_ID", "ATTEMPT"))
    scope.add_argument("--sweep", action="store_true")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    benchmark = (args.benchmark[0], args.benchmark[1]) if args.benchmark else None
    selected = select(datetime.now(UTC), pr=args.pr, benchmark=benchmark)
    counts = Counter(reason for reason, _ in selected.values())
    size = sum(size for _, size in selected.values())
    print(f"Selected {len(selected)} caches ({size / 2**30:.2f} GiB) {dict(counts)}")
    if args.apply:
        removed = 0
        for index, cache_id in enumerate(selected):
            # Space writes to avoid secondary rate limits during a backlog sweep.
            if index:
                time.sleep(1)
            removed += delete(cache_id)
        print(f"Deleted {removed} caches, {len(selected) - removed} already absent")
    else:
        print("Preview only. No caches deleted.")


if __name__ == "__main__":
    main()
