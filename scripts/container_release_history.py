"""Store the release catalogue as immutable GitHub Release snapshots, outside Git history."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

from container_release import (
    REPOSITORY,
    decode,
    empty_catalogue,
    require_digest,
    timestamp,
    validate_catalogue,
    validate_transition,
    write,
)

TAG = "security-history-v2-"
ASSET = "catalogue.json"
MAX_BYTES = 32 * 1024 * 1024
MAX_SEQUENCE = 999_999_999_999
MAX_RETRY_WAIT = 300
RELEASES = f"repos/{REPOSITORY}/releases"
RELEASE_READ = re.compile(
    rf"{RELEASES}(?:/[1-9][0-9]*(?:/assets)?|/assets/[1-9][0-9]*)?"
    r"(?:\?per_page=100&page=[1-9][0-9]*)?"
    rf"|repos/{REPOSITORY}/git/(?:ref/tags/[a-z][a-z0-9.-]{{0,127}}|tags/[0-9a-f]{{40}})"
)


def encode(value: Any) -> bytes:
    """Use stable bytes for snapshot identities and uncertain-write reconciliation."""
    return (json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()


def sha256(raw: bytes) -> str:
    """Identify a complete snapshot including its parent and operation identity."""
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def sequence(release: dict[str, Any]) -> int | None:
    """Ignore software releases but reject malformed records in the reserved namespace."""
    tag = release.get("tag_name")
    if not isinstance(tag, str) or not tag.startswith(TAG):
        return None
    match = re.fullmatch(TAG + r"([0-9]{12})", tag)
    if match is None or int(match[1]) == 0:
        raise ValueError("Malformed security-history release tag")
    return int(match[1])


def api_environment(method: str, endpoint: str) -> dict[str, str]:
    """Only fixed repository release endpoints may use the App installation."""
    environment = os.environ.copy()
    writer = environment.pop("CONTAINER_RELEASE_TOKEN", "")
    reader = environment.pop("CONTAINER_RELEASE_READ_TOKEN", "")
    if method == "GET" and RELEASE_READ.fullmatch(endpoint):
        if reader or writer:
            environment["GH_TOKEN"] = reader or writer
    elif (method == "POST" and endpoint == RELEASES) or (
        method == "PATCH" and re.fullmatch(rf"{RELEASES}/[1-9][0-9]*", endpoint)
    ):
        if not writer and environment.get("GITHUB_ACTIONS") == "true":
            raise ValueError("Release metadata writes require the container release App token")
        if writer:
            environment["GH_TOKEN"] = writer
    return environment


class GitHub:
    """Use the fixed GitHub repository and CLI credential handling for release assets."""

    def __init__(self) -> None:
        self._release_pages: dict[tuple[str, str], tuple[str, bytes]] = {}

    def request(
        self,
        endpoint: str,
        *,
        method: str = "GET",
        payload: bytes | Path | None = None,
        binary: bool = False,
        upload: bool = False,
    ) -> bytes:
        """Leave uncertain mutations to reconciliation rather than blindly retrying them."""
        command = [
            "gh",
            "api",
            "--hostname",
            "github.com",
            endpoint,
            "--method",
            method,
            "-H",
            "X-GitHub-Api-Version: 2022-11-28",
            "-H",
            "Cache-Control: no-cache",
            "-H",
            "Accept: application/octet-stream" if binary else "Accept: application/vnd.github+json",
        ]
        if payload is not None:
            command.extend(
                [
                    "--input",
                    str(payload) if isinstance(payload, Path) else "-",
                    "-H",
                    "Content-Type: application/octet-stream"
                    if upload
                    else "Content-Type: application/json",
                ]
            )
        if isinstance(payload, bytes):
            # gh cannot infer the length of a piped release asset.
            command.extend(["-H", f"Content-Length: {len(payload)}"])
        environment = api_environment(method, endpoint)
        page = None
        cached = None
        issue_patch = method == "PATCH" and re.fullmatch(
            rf"repos/{REPOSITORY}/issues/[1-9][0-9]*", endpoint
        )
        if method == "GET" or issue_patch:
            command.append("--include")
        if method == "GET":
            # Only a fresh 304 for the same credential can validate a previous page.
            if (
                not binary
                and endpoint.startswith(RELEASES + "?per_page=100&page=")
                and environment.get("GH_TOKEN")
            ):
                page = (endpoint, sha256(environment["GH_TOKEN"].encode()))
                cached = self._release_pages.get(page)
                if cached:
                    command.extend(["-H", f"If-None-Match: {cached[0]}"])
        attempt = 0
        budget = MAX_RETRY_WAIT
        while True:
            try:
                result = subprocess.run(
                    command,
                    input=payload if isinstance(payload, bytes) else None,
                    capture_output=True,
                    check=True,
                    timeout=600,
                    env=environment,
                )
                break
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
                # gh reports a 304 as a nonzero exit.
                if (
                    cached
                    and isinstance(error, subprocess.CalledProcessError)
                    and error.returncode == 1
                    and re.match(rb"HTTP/[\d.]+ 304\b", error.stdout or b"")
                ):
                    return cached[1]
                if error.stderr:
                    error.add_note(error.stderr.decode("utf-8", errors="replace")[:4096])
                if method != "GET" or attempt == 3:
                    raise
                headers = re.split(rb"\r?\n\r?\n", error.stdout or b"", maxsplit=1)[0]
                wait = retry_wait(error, headers, attempt, budget)
                if wait is None:
                    raise
                budget -= wait
                print(
                    f"Retrying GET {endpoint} in {wait:.1f}s (attempt {attempt + 2}/4)",
                    file=sys.stderr,
                    flush=True,
                )
                time.sleep(wait)
                attempt += 1
        body = result.stdout
        headers = b""
        if method == "GET" or issue_patch:
            parts = re.split(rb"\r?\n\r?\n", body, maxsplit=1)
            if len(parts) != 2 or not parts[0].startswith(b"HTTP/"):
                raise ValueError("Missing GitHub response headers")
            headers, body = parts
        if len(body) > MAX_BYTES:
            raise ValueError("GitHub response exceeds the history size limit")
        if page:
            if cached and re.match(rb"HTTP/[\d.]+ 304\b", headers):
                return cached[1]
            etag = re.search(rb'(?im)^etag:[ \t]*((?:W/)?"[a-f0-9]+")[ \t]*\r?$', headers)
            self._release_pages.pop(page, None)
            if etag:
                self._release_pages[page] = (etag[1].decode("ascii"), body)
        return body

    def pages(self, endpoint: str) -> list[dict[str, Any]]:
        """Read every API page; incomplete pagination cannot establish the latest record."""
        values: list[dict[str, Any]] = []
        separator = "&" if "?" in endpoint else "?"
        for page in range(1, 10_001):
            batch = decode(self.request(f"{endpoint}{separator}per_page=100&page={page}"))
            if not isinstance(batch, list) or any(not isinstance(item, dict) for item in batch):
                raise ValueError("Unexpected GitHub list response")
            values.extend(batch)
            if len(batch) < 100:
                return values
        raise ValueError("History pagination exceeded its bound")

    def releases(self) -> list[dict[str, Any]]:
        """Include drafts when the caller has write access, without relying on latest-release."""
        return self.pages(f"repos/{REPOSITORY}/releases")

    def assets(self, release_id: int) -> list[dict[str, Any]]:
        """Read complete asset metadata separately from the abbreviated release listing."""
        return self.pages(f"repos/{REPOSITORY}/releases/{release_id}/assets")

    def download(self, asset_id: int) -> bytes:
        """Retrieve original bytes through the fixed repository's asset API."""
        return self.request(f"repos/{REPOSITORY}/releases/assets/{asset_id}", binary=True)

    def download_file(self, asset_id: int, destination: Path) -> None:
        """Stream assets with bounded read retries, leaving no partial file on failure."""
        positive_id(asset_id)
        endpoint = f"{RELEASES}/assets/{asset_id}"
        environment = api_environment("GET", endpoint)
        budget = MAX_RETRY_WAIT
        command = [
            "gh",
            "api",
            "--hostname",
            "github.com",
            endpoint,
            "--include",
            "-H",
            "Accept: application/octet-stream",
            "-H",
            "Cache-Control: no-cache",
        ]
        # Stage headers and bytes separately from the destination, including on partial reads.
        with destination.open("xb") as output:
            try:
                with tempfile.TemporaryFile() as response:
                    for attempt in range(3):
                        response.seek(0)
                        response.truncate()
                        try:
                            subprocess.run(
                                command,
                                stdout=response,
                                stderr=subprocess.PIPE,
                                check=True,
                                timeout=600,
                                env=environment,
                            )
                            break
                        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
                            detail = (
                                (error.stderr or b"").decode("utf-8", errors="replace")
                                or str(error)
                            )[:4096]
                            note = f"Release asset {asset_id} download attempt {attempt + 1}/3: {detail}"
                            error.add_note(note)
                            if attempt == 2:
                                raise
                            response.seek(0)
                            headers = re.split(rb"\r?\n\r?\n", response.read(65536), maxsplit=1)[0]
                            wait = retry_wait(error, headers, attempt, budget)
                            if wait is None:
                                raise
                            budget -= wait
                            print(f"{note}. Retrying in {wait:.1f}s", file=sys.stderr)
                            time.sleep(wait)
                    response.seek(0)
                    prefix = response.read(65536)
                    boundary = re.search(rb"\r?\n\r?\n", prefix)
                    if not boundary or not prefix.startswith(b"HTTP/"):
                        raise ValueError("Missing GitHub response headers")
                    output.write(prefix[boundary.end() :])
                    shutil.copyfileobj(response, output)
            except BaseException:
                output.close()
                destination.unlink()
                raise

    def tag_commit(self, tag: str) -> str | None:
        """Resolve an existing tag instead of trusting the nominal target_commitish field."""
        if not re.fullmatch(r"[a-z][a-z0-9.-]{0,127}", tag):
            raise ValueError("Invalid release tag")
        try:
            value = decode(self.request(f"repos/{REPOSITORY}/git/ref/tags/{tag}"))["object"]
        except subprocess.CalledProcessError as error:
            if b"HTTP 404" in (error.stderr or b""):
                return None
            raise
        for _ in range(8):
            revision = value.get("sha")
            if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision):
                raise ValueError("Invalid history tag target")
            if value.get("type") == "commit":
                return revision
            if value.get("type") != "tag":
                raise ValueError("History tag does not identify a commit")
            value = decode(self.request(f"repos/{REPOSITORY}/git/tags/{revision}"))["object"]
        raise ValueError("History tag nesting exceeds its bound")

    def create(self, tag: str, source: str) -> dict[str, Any]:
        """Prepare a history entry without publishing incomplete evidence."""
        existing = self.tag_commit(tag)
        if existing is not None and existing != source:
            raise ValueError("Existing history tag identifies another source")
        return decode(
            self.request(
                f"repos/{REPOSITORY}/releases",
                method="POST",
                payload=encode(
                    {
                        "tag_name": tag,
                        "target_commitish": source,
                        "name": tag,
                        "body": "Automated container security history. Authoritative state is in catalogue.json.",
                        "draft": True,
                        "prerelease": True,
                        "make_latest": "false",
                    }
                ),
            )
        )

    def upload(self, release_id: int, raw: bytes) -> None:
        """Never clobber an asset; a duplicate upload must be reconciled by its exact bytes."""
        self.request(
            f"https://uploads.github.com/repos/{REPOSITORY}/releases/{release_id}/assets?name={ASSET}",
            method="POST",
            payload=raw,
            upload=True,
        )

    def publish(self, release_id: int) -> None:
        """The immutable publication is the catalogue commit point."""
        self.request(
            f"repos/{REPOSITORY}/releases/{release_id}",
            method="PATCH",
            payload=encode({"draft": False, "prerelease": True, "make_latest": "false"}),
        )


@dataclass(frozen=True)
class Snapshot:
    """A validated immutable state and its precise place in the security history."""

    number: int
    digest: str
    document: dict[str, Any]
    release_id: int

    @property
    def catalogue(self) -> dict[str, Any]:
        """Expose state without using mutable release titles or notes."""
        return self.document["catalogue"]

    @property
    def reference(self) -> dict[str, Any]:
        """Name the predecessor for the next complete snapshot."""
        return {"sequence": self.number, "sha256": self.digest}

    @property
    def lineage(self) -> list[dict[str, Any]]:
        """Bind every committed predecessor without downloading historical scan records."""
        return [*self.document["ancestors"], self.reference]


def retry_wait(
    error: subprocess.CalledProcessError | subprocess.TimeoutExpired,
    headers: bytes,
    attempt: int,
    budget: float,
) -> float | None:
    """Bound the total sleep for one operation without retrying before GitHub permits it."""
    detail = (error.stderr or b"").decode("utf-8", errors="replace").lower()
    response = re.match(rb"HTTP/[\d.]+ (\d{3})\b", headers)
    status = re.search(r"\bhttp (\d{3})\b", detail)
    code = int(response[1]) if response else int(status[1]) if status else None
    limited = code == 429 or (
        code in (403, None)
        and ("rate limit exceeded" in detail or "secondary rate limit" in detail)
    )
    exhausted = re.search(rb"(?im)^x-ratelimit-remaining:[ \t]*0[ \t]*\r?$", headers)
    retry = re.search(rb"(?im)^retry-after:[ \t]*([^\r\n]+)", headers)
    if code == 403 and (exhausted or retry):
        limited = True
    if not limited and not transient_error(error, code, detail):
        return None

    delay = float(2**attempt)
    delay += secrets.randbelow(1000) / 1000
    if retry:
        value = retry[1].decode("ascii", errors="replace").strip()
        try:
            after = (
                float(value)
                if value.isdecimal()
                else parsedate_to_datetime(value).timestamp() - time.time()
            )
            delay = max(delay, after)
        except (ValueError, TypeError, OverflowError, OSError):
            return None
    reset = re.search(rb"(?im)^x-ratelimit-reset:[ \t]*(\d+)[ \t]*\r?$", headers)
    if limited and reset and (exhausted or b"x-ratelimit-remaining:" not in headers.lower()):
        delay = max(delay, float(reset[1]) - time.time() + 1)
    elif limited and not retry:
        delay = max(delay, 60 * 2**attempt)
    if delay > budget:
        error.add_note(
            f"GitHub requested a {delay:.1f}s wait, exceeding the remaining {budget:.1f}s retry budget"
        )
        return None
    return delay


def transient_error(
    error: subprocess.CalledProcessError | subprocess.TimeoutExpired, code: int | None, detail: str
) -> bool:
    """Transport diagnostics must not override a permanent HTTP refusal."""
    if code is not None and code >= 300:
        return code == 408 or 500 <= code < 600
    if isinstance(error, subprocess.TimeoutExpired):
        return True
    return error.returncode == 1 and any(
        message in detail
        for message in (
            "unexpected eof",
            "unexpected end of json input",
            ": eof",
            "connection reset",
            "connection refused",
            "received *http2.goawayframe before a settings frame",
            "connection error: protocol_error",
            "timeout",
            "timed out",
            "temporary failure",
            "no such host",
            "error connecting to",
        )
    )


def positive_id(value: Any) -> int:
    """Validate API identifiers before incorporating them into fixed endpoints."""
    if type(value) is not int or value < 1:
        raise ValueError("Expected a positive GitHub identifier")
    return value


def catalogue_asset(assets: Any) -> dict[str, Any]:
    """Require the complete singleton asset inventory of a history release."""
    if (
        not isinstance(assets, list)
        or len(assets) != 1
        or not isinstance(assets[0], dict)
        or assets[0].get("name") != ASSET
        or assets[0].get("state") != "uploaded"
    ):
        raise ValueError("History has no unique complete catalogue asset")
    return assets[0]


def history_metadata(release: dict[str, Any]) -> dict[str, Any]:
    """Keep evidence identity without mutable prose, counters or unrelated API fields."""
    record = {
        key: release.get(key) for key in ("id", "draft", "immutable", "target_commitish", "assets")
    }
    if isinstance(record["assets"], list):
        record["assets"] = [
            {key: asset.get(key) for key in ("id", "name", "state", "size", "digest")}
            if isinstance(asset, dict)
            else asset
            for asset in record["assets"]
        ]
    return record


class HistoryAdvanced(ValueError):
    """New committed records require a fresh, fully validated read."""


class HistoryListingIncomplete(ValueError):
    """A verified snapshot names predecessors absent from the release listing."""


class History:
    """Read and append immutable snapshots; callers serialize all writes in one Actions group."""

    def __init__(self, github: GitHub | None = None) -> None:
        self.github = github or GitHub()

    def records(
        self,
        observed: dict[int, dict[str, Any]] | None = None,
        expected: dict[int, str] | None = None,
    ) -> dict[int, dict[str, Any]]:
        """Retry identical page overlaps without forgetting previously observed records."""
        seen: dict[int, dict[str, Any]] = {}
        if observed is None:
            observed = {}
        for attempt in range(3):
            records, overlap = self._records_once()
            if any(records.get(n) != release for n, release in seen.items()):
                raise ValueError("Security history changed while retrying overlapping pages")
            seen.update(deepcopy(records))
            self._remember({n: r for n, r in records.items() if not r["draft"]}, observed, expected)
            if overlap is None:
                return records
            if attempt == 2:
                raise ValueError(f"{overlap}; listing remained unstable after 3 reads")
            time.sleep(attempt + 1)
        raise AssertionError("Unreachable history retry")

    def _records_once(self) -> tuple[dict[int, dict[str, Any]], str | None]:
        """Inspect the entire listing before treating an exact duplicate as retryable."""
        records: dict[int, dict[str, Any]] = {}
        overlap = None
        for release in self.github.releases():
            number = sequence(release)
            if number is None:
                continue
            positive_id(release.get("id"))
            if type(release.get("draft")) is not bool:
                raise ValueError("History release has no draft state")
            if number in records:
                previous = records[number]
                message = (
                    "Conflicting or unstable security-history listing: "
                    f"sequence {number}, "
                    f"first release ID {previous['id']} (draft={previous['draft']}), "
                    f"repeated release ID {release['id']} (draft={release['draft']})"
                )
                if previous != release:
                    raise ValueError(message)
                overlap = message
            records[number] = release
        return records, overlap

    def snapshot(
        self, number: int, release: dict[str, Any], *, assets: list[dict[str, Any]] | None = None
    ) -> Snapshot:
        """Verify the original snapshot asset and the envelope before considering its state."""
        if assets is None:
            assets = self.github.assets(positive_id(release.get("id")))
        asset = catalogue_asset(assets)
        if (
            asset.get("state") != "uploaded"
            or type(asset.get("size")) is not int
            or not 0 < asset["size"] <= MAX_BYTES
        ):
            raise ValueError("Incomplete or oversized history asset")
        raw = self.github.download(positive_id(asset.get("id")))
        hashed = sha256(raw)
        if len(raw) != asset["size"] or hashed != require_digest(asset.get("digest")):
            raise ValueError("History asset bytes differ from GitHub metadata")
        value = decode(raw)
        if (
            not isinstance(value, dict)
            or type(value.get("schemaVersion")) is not int
            or value["schemaVersion"] != 1
            or type(value.get("sequence")) is not int
            or value["sequence"] != number
            or not isinstance(value.get("sourceCommit"), str)
            or not re.fullmatch(r"[0-9a-f]{40}", value["sourceCommit"])
            or not isinstance(value.get("operationId"), str)
            or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9/_.-]{0,199}", value["operationId"])
            or "previous" not in value
            or not isinstance(value.get("ancestors"), list)
        ):
            raise ValueError("Invalid security-history envelope")
        timestamp(value.get("createdAt"))
        if release.get("target_commitish") != value["sourceCommit"]:
            raise ValueError("History release source differs from the snapshot")
        last = 0
        for ancestor in value["ancestors"]:
            if (
                not isinstance(ancestor, dict)
                or set(ancestor) != {"sequence", "sha256"}
                or type(ancestor["sequence"]) is not int
                or not last < ancestor["sequence"] < number
            ):
                raise ValueError("Invalid history ancestry")
            require_digest(ancestor["sha256"])
            last = ancestor["sequence"]
        if value["previous"] != (value["ancestors"][-1] if value["ancestors"] else None):
            raise ValueError("History predecessor differs from its ancestry")
        validate_catalogue(value.get("catalogue"))
        return Snapshot(number, hashed, value, release["id"])

    def head(self) -> Snapshot | None:
        """Return the head after two consistent listings."""
        return self._head_with_records()[0]

    def _head_with_records(self) -> tuple[Snapshot | None, dict[int, dict[str, Any]]]:
        """Retain the final listing for draft reconciliation within this transaction."""
        observed: dict[int, dict[str, Any]] = {}
        expected: dict[int, str] = {}
        for delay in (1, 2):
            try:
                return self._head_once(observed, expected)
            except (HistoryAdvanced, HistoryListingIncomplete):
                time.sleep(delay)
        try:
            return self._head_once(observed, expected)
        except HistoryListingIncomplete as error:
            error.add_note("Release listing still omits verified predecessors after 3 reads")
            raise

    @staticmethod
    def _remember(
        committed: dict[int, dict[str, Any]],
        observed: dict[int, dict[str, Any]],
        expected: dict[int, str] | None = None,
    ) -> None:
        """Retain security evidence while allowing mutable prose and download counters."""
        evidence = {number: history_metadata(release) for number, release in committed.items()}
        latest = max(observed, default=0)
        if any(evidence.get(n) != record for n, record in observed.items()) or any(
            n <= latest
            and (
                expected is None
                or n not in expected
                or catalogue_asset(evidence[n]["assets"]).get("digest") != expected[n]
            )
            for n in evidence.keys() - observed.keys()
        ):
            raise ValueError("Security history changed during retrieval")
        observed.update(deepcopy(evidence))

    def _head_once(
        self, observed: dict[int, dict[str, Any]], expected: dict[int, str]
    ) -> tuple[Snapshot | None, dict[int, dict[str, Any]]]:
        """Check retained ancestry and current bytes without downloading every old snapshot."""
        records = self.records(observed, expected)
        committed = {n: r for n, r in records.items() if not r["draft"]}
        references = []
        for number, release in sorted(committed.items()):
            if release.get("immutable") is not True:
                raise ValueError("Published security history must be immutable")
            asset = catalogue_asset(release.get("assets"))
            references.append({"sequence": number, "sha256": require_digest(asset.get("digest"))})
        current = self.snapshot(max(committed), committed[max(committed)]) if committed else None
        if (
            current
            and self.github.tag_commit(f"{TAG}{current.number:012d}")
            != current.document["sourceCommit"]
        ):
            raise ValueError("Committed history tag identifies another source")
        if current:
            lineage = {r["sequence"]: r["sha256"] for r in current.lineage}
            if any(lineage.get(n) != digest for n, digest in expected.items()):
                raise ValueError("Security history changed previously verified ancestry")
            if current.lineage != references:
                listed = {r["sequence"]: r["sha256"] for r in references}
                differences = [
                    {
                        "sequence": n,
                        "expectedSha256": lineage.get(n),
                        "listedSha256": listed.get(n),
                        "release": history_metadata(records[n]) if n in records else None,
                    }
                    for n in sorted(lineage.keys() | listed.keys())
                    if lineage.get(n) != listed.get(n)
                ]
                missing_only = all(d["release"] is None for d in differences)
                print(
                    json.dumps(
                        {
                            "event": "security-history-mismatch",
                            "snapshot": current.reference,
                            "releaseId": current.release_id,
                            "expectedCount": len(lineage),
                            "listedCount": len(listed),
                            "retryable": missing_only,
                            "differences": differences,
                        },
                        sort_keys=True,
                    ),
                    file=sys.stderr,
                    flush=True,
                )
                message = "Security history has a fork, changed asset or missing predecessor"
                if missing_only:
                    expected.update(lineage)
                    raise HistoryListingIncomplete(message)
                raise ValueError(message)
        checked = self.records(observed, expected)
        if {n for n, release in checked.items() if not release["draft"]} != committed.keys():
            raise HistoryAdvanced("Security history advanced during retrieval")
        return current, checked

    def append(
        self,
        transform: Callable[[dict[str, Any]], dict[str, Any]],
        *,
        operation: str,
        source: str,
        at: str,
    ) -> Snapshot | None:
        """Commit one transition, reconciling matching drafts and rejecting stale ones."""
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9/_.-]{0,199}", operation):
            raise ValueError("Invalid history operation identity")
        if not re.fullmatch(r"[0-9a-f]{40}", source):
            raise ValueError("Expected the full workflow source commit")
        timestamp(at)
        before, records = self._head_with_records()
        state = before.catalogue if before else empty_catalogue()
        # Transforms must not mutate the committed snapshot used for comparison.
        after = transform(decode(encode(state)))
        validate_transition(state, after)
        if after == state:
            return before
        parent = before.reference if before else None
        if before and timestamp(at) < timestamp(before.document["createdAt"]):
            raise ValueError("History transaction predates its parent")
        matching: list[Snapshot] = []
        for number, release in records.items():
            if not release["draft"]:
                continue
            assets = self.github.assets(release["id"])
            if not any(
                asset.get("name") == ASSET and asset.get("state") == "uploaded" for asset in assets
            ):
                continue
            draft = self.snapshot(number, release, assets=assets)
            if draft.document["operationId"] == operation:
                matching.append(draft)
        if len(matching) > 1:
            raise ValueError("Multiple drafts claim the same history operation")
        if matching:
            planned = matching[0]
            if (
                planned.document["previous"] != parent
                or planned.catalogue != after
                or planned.document["sourceCommit"] != source
            ):
                raise ValueError("Retry differs from the retained draft or its predecessor")
        else:
            number = max(records, default=0) + 1
            if number > MAX_SEQUENCE:
                raise ValueError("History sequence exhausted")
            document = {
                "schemaVersion": 1,
                "sequence": number,
                "previous": parent,
                "ancestors": before.lineage if before else [],
                "operationId": operation,
                "sourceCommit": source,
                "createdAt": at,
                "catalogue": after,
            }
            raw = encode(document)
            if len(raw) > MAX_BYTES:
                raise ValueError("History snapshot exceeds its size limit")
            release = self.github.create(f"{TAG}{number:012d}", source)
            if sequence(release) != number or release.get("draft") is not True:
                raise ValueError("GitHub did not create the expected history draft")
            self.github.upload(positive_id(release.get("id")), raw)
            planned = self.snapshot(number, release)
            if planned.digest != sha256(raw):
                raise ValueError("Uploaded draft differs from the planned transaction")
        current = self.head()
        if (current.reference if current else None) != parent:
            raise ValueError("History head changed before publication")
        self.github.publish(planned.release_id)
        committed = self.head()
        if committed is None or committed.reference != planned.reference:
            raise ValueError("History publication could not be confirmed")
        return committed


def main() -> None:
    """Export validated committed history; mutations are called only by trusted workflow jobs."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    head = History().head()
    write(args.output, head.document if head else {"catalogue": empty_catalogue()})


if __name__ == "__main__":
    main()
