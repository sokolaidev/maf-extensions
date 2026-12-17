"""Exercise history commit points and uncertain writes without publishing GitHub releases."""

from __future__ import annotations

import copy
import json
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from chrome_update import ChromeGitHub  # noqa: E402
from container_release import (  # noqa: E402
    abandon,
    complete,
    empty_catalogue,
    observe,
    reserve,
    validate_catalogue,
    validate_transition,
)
from container_release_history import (  # noqa: E402
    ASSET,
    TAG,
    GitHub,
    History,
    HistoryAdvanced,
    HistoryListingIncomplete,
    decode,
    encode,
    sha256,
)
from platform_remediation import PlatformGitHub  # noqa: E402
from platform_remediation_rehearsal import RehearsalGitHub  # noqa: E402

AT = "2026-01-01T00:00:00Z"
LATER = "2026-01-02T00:00:00Z"
SOURCE = "a" * 40
DIGEST = "sha256:" + "b" * 64
CANDIDATE = {
    "profile": "bicep",
    "version": "0.1.0",
    "sourceCommit": SOURCE,
    "sourceRef": "refs/heads/main",
    "registryDigest": DIGEST,
    "assessedManifestDigest": DIGEST,
    "imageId": "sha256:" + "c" * 64,
    "attemptId": "123",
}


class FakeGitHub(GitHub):
    def __init__(self):
        self.entries = {}
        self.blobs = {}
        self.failure: str | None = None
        self.immutable = True
        self.downloads = 0

    def releases(self):
        return copy.deepcopy(list(self.entries.values()))

    def assets(self, release_id):
        return copy.deepcopy(self.entries[release_id]["assets"])

    def download(self, asset_id):
        self.downloads += 1
        return self.blobs[asset_id]

    def tag_commit(self, tag):
        return next(
            (r["target_commitish"] for r in self.entries.values() if r["tag_name"] == tag), None
        )

    def create(self, tag, source):
        if any(r["tag_name"] == tag for r in self.entries.values()):
            raise RuntimeError("duplicate release")
        rid = len(self.entries) + 1
        self.entries[rid] = {
            "id": rid,
            "tag_name": tag,
            "target_commitish": source,
            "draft": True,
            "immutable": False,
            "assets": [],
        }
        return copy.deepcopy(self.entries[rid])

    def upload(self, release_id, raw):
        if self.failure == "before-upload":
            self.failure = None
            raise TimeoutError("upload failed")
        assert not self.entries[release_id]["assets"]
        self.blobs[release_id] = raw
        self.entries[release_id]["assets"] = [
            {
                "id": release_id,
                "name": ASSET,
                "size": len(raw),
                "state": "uploaded",
                "digest": sha256(raw),
            }
        ]
        if self.failure == "after-upload":
            self.failure = None
            raise TimeoutError("upload acknowledgement lost")

    def publish(self, release_id):
        if self.failure == "before-publish":
            self.failure = None
            raise TimeoutError("publication failed")
        self.entries[release_id].update(draft=False, immutable=self.immutable)
        if self.failure == "after-publish":
            self.failure = None
            raise TimeoutError("publication acknowledgement lost")

    def replace(self, release_id, document):
        raw = encode(document)
        self.blobs[release_id] = raw
        self.entries[release_id]["assets"][0].update(size=len(raw), digest=sha256(raw))


def append_reservation(history, operation="123/reserve", candidate=CANDIDATE, at=AT):
    return history.append(
        lambda catalogue: reserve(catalogue, candidate, at),
        operation=operation,
        source=SOURCE,
        at=at,
    )


def test_interleaved_profiles_preserve_commits_after_uncertain_completion():
    gh = FakeGitHub()
    first = History(gh)
    second = History(gh)
    graphviz = CANDIDATE | {"profile": "graphviz", "attemptId": "456"}
    append_reservation(first)
    append_reservation(second, "456/reserve", graphviz)

    def finish(history, candidate):
        return history.append(
            lambda catalogue: complete(catalogue, candidate, DIGEST, LATER),
            operation=f"{candidate['attemptId']}/complete",
            source=SOURCE,
            at=LATER,
        )

    gh.failure = "after-publish"
    with pytest.raises(TimeoutError, match="acknowledgement lost"):
        finish(second, graphviz)
    committed = finish(first, CANDIDATE)
    retried = finish(second, graphviz)
    assert retried.reference == committed.reference
    assert len(gh.entries) == 4
    assert retried.catalogue["current"] == {"bicep": "bicep/0.1.0", "graphviz": "graphviz/0.1.0"}
    graphviz_record = copy.deepcopy(retried.catalogue["releases"]["graphviz/0.1.0"])
    assert graphviz_record["state"] == "completed"
    assert graphviz_record["completedAt"] == LATER

    replacement = CANDIDATE | {"version": "0.1.1", "attemptId": "789"}
    append_reservation(first, "789/reserve", replacement, at=LATER)
    updated = finish(first, replacement)
    assert updated.catalogue["current"] == {"bicep": "bicep/0.1.1", "graphviz": "graphviz/0.1.0"}
    assert updated.catalogue["releases"]["graphviz/0.1.0"] == graphviz_record
    assert updated.catalogue["releases"]["bicep/0.1.0"]["supersededAt"] == LATER

    unfinished = graphviz | {"version": "0.1.1", "attemptId": "987"}
    append_reservation(second, "987/reserve", unfinished, at=LATER)
    retired = second.append(
        lambda catalogue: abandon(catalogue, "graphviz/0.1.1", "candidate lost", LATER),
        operation="987/abandon",
        source=SOURCE,
        at=LATER,
    )
    assert retired.catalogue["current"] == updated.catalogue["current"]
    for name, record in updated.catalogue["releases"].items():
        assert retired.catalogue["releases"][name] == record
    assert retired.catalogue["releases"]["graphviz/0.1.1"]["state"] == "abandoned"


def test_fresh_namespace_ignores_experimental_history_and_starts_at_one():
    gh = FakeGitHub()
    old = gh.create("security-history-000000000008", SOURCE)
    gh.entries[old["id"]].update(draft=False, immutable=True)
    retained = copy.deepcopy(gh.entries[old["id"]])
    history = History(gh)
    assert history.head() is None
    committed = append_reservation(history, candidate=CANDIDATE | {"profile": "graphviz"})
    assert committed.number == 1
    assert committed.document["ancestors"] == []
    assert gh.entries[committed.release_id]["tag_name"] == "security-history-v2-000000000001"
    assert set(committed.catalogue["releases"]) == {"graphviz/0.1.0"}
    assert gh.entries[old["id"]] == retained


def test_reservation_is_durable_and_retry_does_not_create_another_release():
    gh = FakeGitHub()
    history = History(gh)
    first = append_reservation(history)
    assert first.catalogue["releases"]["bicep/0.1.0"]["state"] == "incomplete"
    assert append_reservation(history).reference == first.reference
    assert len(gh.entries) == 1


@pytest.mark.parametrize("initial", [0, 1], ids=["empty", "existing"])
@pytest.mark.parametrize("advances", [1, 2, 3])
def test_head_retries_concurrent_publication_with_a_bound(monkeypatch, initial, advances):
    gh = FakeGitHub()
    history = History(gh)
    for number in range(1, initial + advances + 1):
        append_reservation(
            history,
            f"{number}/reserve",
            CANDIDATE | {"version": f"0.1.{number - 1}", "attemptId": str(number)},
        )
    for number in range(initial + 1, initial + advances + 1):
        gh.entries[number]["draft"] = True
    original = gh.releases
    reads = 0
    delays = []
    gh.downloads = 0

    def releases():
        nonlocal reads
        result = original()
        reads += 1
        if reads % 2 and reads <= advances * 2:
            gh.publish(initial + (reads + 1) // 2)
        return result

    monkeypatch.setattr(gh, "releases", releases)
    monkeypatch.setattr("container_release_history.time.sleep", delays.append)
    if advances == 3:
        with pytest.raises(HistoryAdvanced, match="advanced during retrieval"):
            history.head()
    else:
        head = history.head()
        assert head.number == initial + advances
        assert len(head.catalogue["releases"]) == initial + advances
    attempts = min(advances + 1, 3)
    assert reads == attempts * 2
    assert gh.downloads == attempts - (initial == 0)
    assert delays == [1, 2][:advances]
    assert len(gh.entries) == initial + advances


@pytest.mark.parametrize("change", ["remove", "replace", "backfill"])
def test_head_does_not_retry_changed_committed_records(monkeypatch, change):
    gh = FakeGitHub()
    history = History(gh)
    draft = gh.create(TAG + "000000000001", SOURCE)
    append_reservation(history)
    original = gh.releases
    reads = 0
    delays = []

    def releases():
        nonlocal reads
        result = original()
        reads += 1
        if reads == 2:
            if change == "remove":
                result = [r for r in result if r["draft"]]
            elif change == "replace":
                result[-1]["id"] = 99
            else:
                result[0]["draft"] = False
        return result

    monkeypatch.setattr(gh, "releases", releases)
    monkeypatch.setattr("container_release_history.time.sleep", delays.append)
    with pytest.raises(ValueError, match="changed during retrieval"):
        history.head()
    assert reads == 2
    assert delays == []
    assert gh.entries[draft["id"]]["draft"] is True


@pytest.mark.parametrize("backoff", [1, 2])
@pytest.mark.parametrize("change", ["remove", "replace-old", "replace-new", "immutable", "asset"])
def test_head_retains_observed_identities_across_backoff(monkeypatch, backoff, change):
    gh = FakeGitHub()
    history = History(gh)
    gh.create(TAG + "000000000001", SOURCE)
    for number in range(2, backoff + 3):
        append_reservation(
            history,
            f"{number}/reserve",
            CANDIDATE | {"version": f"0.1.{number - 2}", "attemptId": str(number)},
        )
    for number in range(3, backoff + 3):
        gh.entries[number]["draft"] = True
    original = gh.releases
    reads = 0
    delays = []

    def releases():
        nonlocal reads
        result = original()
        reads += 1
        if reads % 2 and reads <= backoff * 2:
            gh.publish(2 + (reads + 1) // 2)
        return result

    def sleep(delay):
        delays.append(delay)
        if len(delays) != backoff:
            return
        if change == "remove":
            del gh.entries[backoff + 2]
        elif change == "immutable":
            gh.entries[2]["immutable"] = False
        elif change == "asset":
            gh.entries[2]["assets"][0]["id"] = 99
        else:
            replaced = 2 if change == "replace-old" else backoff + 2
            gh.entries[99] = gh.entries.pop(replaced)
            gh.entries[99]["id"] = 99

    monkeypatch.setattr(gh, "releases", releases)
    monkeypatch.setattr("container_release_history.time.sleep", sleep)
    with pytest.raises(ValueError, match="changed during retrieval"):
        history.head()
    assert delays == [1, 2][:backoff]
    assert reads == backoff * 2 + 1


@pytest.mark.parametrize("defect", ["bytes", "ancestry", "tag", "mutable"])
def test_head_revalidates_new_snapshot_after_concurrent_publication(monkeypatch, defect):
    gh = FakeGitHub()
    history = History(gh)
    append_reservation(history)
    newest = append_reservation(history, "124/reserve", CANDIDATE | {"profile": "graphviz"})
    gh.entries[newest.release_id]["draft"] = True
    if defect == "bytes":
        gh.blobs[newest.release_id] += b"corruption"
    elif defect == "ancestry":
        document = copy.deepcopy(newest.document)
        document.update(ancestors=[], previous=None)
        gh.replace(newest.release_id, document)
    elif defect == "tag":
        original_tag = gh.tag_commit
        monkeypatch.setattr(
            gh, "tag_commit", lambda tag: "d" * 40 if tag.endswith("002") else original_tag(tag)
        )
    else:
        gh.entries[newest.release_id]["immutable"] = False
    original = gh.releases
    reads = 0
    delays = []

    def releases():
        nonlocal reads
        result = original()
        reads += 1
        gh.entries[newest.release_id]["draft"] = False
        return result

    monkeypatch.setattr(gh, "releases", releases)
    monkeypatch.setattr("container_release_history.time.sleep", delays.append)
    messages = {
        "bytes": "bytes differ",
        "ancestry": "fork",
        "tag": "tag identifies another source",
        "mutable": "must be immutable",
    }
    with pytest.raises(ValueError, match=messages[defect]):
        history.head()
    assert reads == 3
    assert delays == [1]


def test_unfinished_upload_in_a_draft_does_not_block_a_new_writer():
    gh = FakeGitHub()
    draft = gh.create(TAG + "000000000001", SOURCE)
    gh.entries[draft["id"]]["assets"] = [{"name": ASSET, "state": "starter", "size": 0}]
    committed = append_reservation(History(gh))
    assert committed.number == 2
    assert gh.entries[1]["draft"] is True
    assert committed.document["ancestors"] == []


@pytest.mark.parametrize("stage", ["after-upload", "before-publish", "after-publish"])
def test_uncertain_write_is_reconciled_without_replacing_assets(stage):
    gh = FakeGitHub()
    gh.failure = stage
    history = History(gh)
    with pytest.raises(TimeoutError):
        append_reservation(history)
    head = history.head()
    assert (head is not None) == (stage == "after-publish")
    recovered = append_reservation(history)
    assert recovered.number == 1
    assert len(gh.entries) == 1
    assert recovered.document["createdAt"] == AT


def test_empty_interrupted_draft_does_not_prevent_future_monitoring_writes():
    gh = FakeGitHub()
    gh.failure = "before-upload"
    history = History(gh)
    with pytest.raises(TimeoutError):
        append_reservation(history)
    assert history.head() is None
    recovered = append_reservation(history)
    assert recovered.number == 2
    assert gh.entries[1]["draft"] is True
    assert recovered.document["previous"] is None


def test_completion_and_supersession_share_one_committed_snapshot():
    gh = FakeGitHub()
    history = History(gh)
    append_reservation(history)
    first = history.append(
        lambda c: complete(c, CANDIDATE, DIGEST, AT),
        operation="123/complete",
        source=SOURCE,
        at=AT,
    )
    second_candidate = CANDIDATE | {"version": "0.2.0", "attemptId": "124"}
    append_reservation(history, "124/reserve", second_candidate, LATER)
    gh.failure = "after-publish"
    with pytest.raises(TimeoutError):
        history.append(
            lambda c: complete(c, second_candidate, DIGEST, LATER),
            operation="124/complete",
            source=SOURCE,
            at=LATER,
        )
    head = history.head()
    assert head.catalogue["current"] == {"bicep": "bicep/0.2.0"}
    assert head.catalogue["releases"]["bicep/0.1.0"]["supersededAt"] == LATER
    assert head.catalogue["releases"]["bicep/0.2.0"]["delivery"] == "pending"
    assert first.reference in head.document["ancestors"]


def test_new_monitor_failure_cannot_fall_back_to_clean_snapshot():
    gh = FakeGitHub()
    history = History(gh)
    append_reservation(history)
    history.append(
        lambda c: observe(
            c, "bicep/0.1.0", {"digest": DIGEST, "outcome": "clean", "assessedAt": AT}
        ),
        operation="monitor/1",
        source=SOURCE,
        at=AT,
    )
    failure = {"digest": DIGEST, "outcome": "unavailable", "assessedAt": LATER}
    failed = history.append(
        lambda c: observe(c, "bicep/0.1.0", failure),
        operation="monitor/2",
        source=SOURCE,
        at=LATER,
    )
    assert history.head().catalogue["releases"]["bicep/0.1.0"]["latestAttempt"] == failure
    gh.blobs[failed.release_id] += b"corruption"
    with pytest.raises(ValueError, match="bytes differ"):
        history.head()


def test_mutable_published_history_is_not_a_commit():
    gh = FakeGitHub()
    gh.immutable = False
    with pytest.raises(ValueError, match="must be immutable"):
        append_reservation(History(gh))


def test_stale_draft_cannot_replace_newer_committed_state():
    gh = FakeGitHub()
    history = History(gh)
    gh.failure = "before-publish"
    with pytest.raises(TimeoutError):
        append_reservation(history)
    other = CANDIDATE | {"profile": "graphviz", "attemptId": "124"}
    current = append_reservation(history, "124/reserve", other)
    with pytest.raises(ValueError, match="Retry differs"):
        append_reservation(history)
    assert history.head().reference == current.reference
    assert gh.entries[1]["draft"]


def test_unrelated_orphan_draft_is_retained_but_not_published():
    gh = FakeGitHub()
    history = History(gh)
    gh.failure = "before-publish"
    with pytest.raises(TimeoutError):
        append_reservation(history)
    other = CANDIDATE | {"profile": "graphviz", "attemptId": "124"}
    current = append_reservation(history, "124/reserve", other)
    assert current.number == 2
    assert set(current.catalogue["releases"]) == {"graphviz/0.1.0"}
    assert gh.entries[1]["draft"] is True


def test_late_publication_of_skipped_draft_is_detected_as_a_fork():
    gh = FakeGitHub()
    history = History(gh)
    gh.failure = "before-publish"
    with pytest.raises(TimeoutError):
        append_reservation(history)
    append_reservation(history, "124/reserve", CANDIDATE | {"profile": "graphviz"})
    gh.publish(1)
    with pytest.raises(ValueError, match="fork"):
        history.head()


def test_missing_old_predecessor_is_detected_without_downloading_old_assets(monkeypatch):
    gh = FakeGitHub()
    history = History(gh)
    append_reservation(history)
    append_reservation(history, "124/reserve", CANDIDATE | {"profile": "graphviz"})
    append_reservation(history, "125/reserve", CANDIDATE | {"profile": "drawio-export"})
    gh.downloads = 0
    history.head()
    assert gh.downloads == 1
    del gh.entries[1]
    delays = []
    monkeypatch.setattr("container_release_history.time.sleep", delays.append)
    with pytest.raises(HistoryListingIncomplete, match="missing predecessor"):
        history.head()
    assert gh.downloads == 4
    assert delays == [1, 2]


@pytest.mark.parametrize("missing_reads", [1, 2, 3])
def test_head_retries_missing_ancestors_with_verified_hashes(monkeypatch, capsys, missing_reads):
    gh = FakeGitHub()
    history = History(gh)
    first = append_reservation(history)
    newest = append_reservation(history, "124/reserve", CANDIDATE | {"profile": "graphviz"})
    original = gh.releases
    retained = copy.deepcopy(gh.entries)
    reads = 0
    delays = []

    def releases():
        nonlocal reads
        reads += 1
        return [r for r in original() if reads > missing_reads or r["id"] != first.release_id]

    monkeypatch.setattr(gh, "releases", releases)
    monkeypatch.setattr("container_release_history.time.sleep", delays.append)
    if missing_reads == 3:
        with pytest.raises(HistoryListingIncomplete):
            history.head()
        assert reads == 3
    else:
        assert history.head() == newest
        assert reads == missing_reads + 2
    assert delays == [1, 2][:missing_reads]
    assert gh.entries == retained
    diagnostics = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert len(diagnostics) == missing_reads
    for diagnostic in diagnostics:
        assert diagnostic == {
            "event": "security-history-mismatch",
            "snapshot": newest.reference,
            "releaseId": newest.release_id,
            "expectedCount": 2,
            "listedCount": 1,
            "retryable": True,
            "differences": [
                {
                    "sequence": first.number,
                    "expectedSha256": first.digest,
                    "listedSha256": None,
                    "release": None,
                }
            ],
        }


@pytest.mark.parametrize("defect", ["hash", "extra", "draft", "tag", "bytes"])
def test_ancestry_conflicts_are_not_retried(monkeypatch, capsys, defect):
    gh = FakeGitHub()
    history = History(gh)
    first = append_reservation(history)
    newest = append_reservation(history, "124/reserve", CANDIDATE | {"profile": "graphviz"})
    original = gh.releases

    def releases():
        entries = original()
        if defect == "hash":
            entries[0]["assets"][0]["digest"] = DIGEST
        elif defect == "draft":
            entries[0]["draft"] = True
        elif defect in {"tag", "bytes"}:
            entries.pop(0)
        return entries

    if defect == "extra":
        gh.replace(newest.release_id, newest.document | {"ancestors": [], "previous": None})
    elif defect == "tag":
        monkeypatch.setattr(gh, "tag_commit", lambda tag: "d" * 40)
    elif defect == "bytes":
        gh.blobs[newest.release_id] += b"corruption"
    monkeypatch.setattr(gh, "releases", releases)
    monkeypatch.setattr("container_release_history.time.sleep", lambda _: pytest.fail("retry"))
    with pytest.raises(ValueError) as caught:
        history.head()
    assert not isinstance(caught.value, HistoryListingIncomplete)
    if defect in {"hash", "extra", "draft"}:
        diagnostic = json.loads(capsys.readouterr().err)
        assert diagnostic["retryable"] is False
        difference = diagnostic["differences"][0]
        assert difference["sequence"] == first.number
        assert difference["release"]["id"] == first.release_id
        assert difference["expectedSha256"] == (None if defect == "extra" else first.digest)
        assert (
            difference["listedSha256"]
            == {"hash": DIGEST, "extra": first.digest, "draft": None}[defect]
        )


@pytest.mark.parametrize(
    "change", ["observed-hash", "observed-id", "missing-hash", "backfill", "remove"]
)
def test_missing_ancestor_retry_preserves_all_observed_evidence(monkeypatch, change):
    gh = FakeGitHub()
    history = History(gh)
    gh.create(TAG + "000000000001", SOURCE)
    first = append_reservation(history)
    newest = append_reservation(history, "124/reserve", CANDIDATE | {"profile": "graphviz"})
    original = gh.releases
    reads = 0
    delays = []

    def releases():
        nonlocal reads
        reads += 1
        entries = original()
        if reads == 1:
            return [r for r in entries if r["id"] != first.release_id]
        if change == "observed-hash":
            entries[-1]["assets"][0]["digest"] = DIGEST
        elif change == "observed-id":
            entries[-1]["id"] = 99
        elif change == "missing-hash":
            entries[1]["assets"][0]["digest"] = DIGEST
        elif change == "backfill":
            entries[0].update(draft=False, immutable=True)
        else:
            entries = [r for r in entries if r["id"] != newest.release_id]
        return entries

    monkeypatch.setattr(gh, "releases", releases)
    monkeypatch.setattr("container_release_history.time.sleep", delays.append)
    with pytest.raises(ValueError, match="changed during retrieval"):
        history.head()
    assert reads == 2
    assert delays == [1]


def test_writer_does_not_mutate_history_when_predecessors_remain_missing(monkeypatch):
    gh = FakeGitHub()
    history = History(gh)
    first = append_reservation(history)
    append_reservation(history, "124/reserve", CANDIDATE | {"profile": "graphviz"})
    original = gh.releases
    retained = copy.deepcopy(gh.entries)
    monkeypatch.setattr(
        gh, "releases", lambda: [r for r in original() if r["id"] != first.release_id]
    )
    monkeypatch.setattr("container_release_history.time.sleep", lambda _: None)
    with pytest.raises(HistoryListingIncomplete):
        append_reservation(history, "125/reserve", CANDIDATE | {"profile": "drawio-export"})
    assert gh.entries == retained


@pytest.mark.parametrize("drops_missing", [False, True])
def test_missing_ancestor_retry_keeps_verified_ancestry_when_head_advances(
    monkeypatch, drops_missing
):
    gh = FakeGitHub()
    history = History(gh)
    first = append_reservation(history)
    second = append_reservation(history, "124/reserve", CANDIDATE | {"profile": "graphviz"})
    newest = append_reservation(history, "125/reserve", CANDIDATE | {"profile": "drawio-export"})
    assert first is not None and second is not None and newest is not None
    if drops_missing:
        gh.replace(newest.release_id, newest.document | {"ancestors": [second.reference]})
    original = gh.releases
    reads = 0
    delays = []

    def releases():
        nonlocal reads
        reads += 1
        entries = original()
        if reads == 1:
            return [r for r in entries if r["id"] == second.release_id]
        return [r for r in entries if not drops_missing or r["id"] != first.release_id]

    monkeypatch.setattr(gh, "releases", releases)
    monkeypatch.setattr("container_release_history.time.sleep", delays.append)
    if drops_missing:
        with pytest.raises(ValueError, match="changed previously verified ancestry"):
            history.head()
        assert reads == 2
    else:
        assert history.head() == newest
        assert reads == 3
    assert delays == [1]


def test_changed_head_between_upload_and_commit_refuses_publication(monkeypatch):
    gh = FakeGitHub()
    history = History(gh)
    original = gh.upload
    called = False

    def race(release_id, raw):
        nonlocal called
        original(release_id, raw)
        if not called:
            called = True
            append_reservation(history, "124/reserve", CANDIDATE | {"profile": "graphviz"})

    monkeypatch.setattr(gh, "upload", race)
    with pytest.raises(ValueError, match="head changed"):
        append_reservation(history)
    assert gh.entries[1]["draft"] is True
    assert history.head().catalogue["current"] == {}


@pytest.mark.parametrize(
    "field,value",
    [
        ("schemaVersion", True),
        ("sequence", True),
        ("sourceCommit", "main"),
        ("createdAt", "2026-01-01T00:00:00"),
        ("previous", {"sequence": 1, "sha256": DIGEST}),
        ("ancestors", [{"sequence": True, "sha256": DIGEST}]),
        ("operationId", ""),
    ],
)
def test_malformed_committed_envelope_is_refused(field, value):
    gh = FakeGitHub()
    history = History(gh)
    head = append_reservation(history)
    changed = copy.deepcopy(head.document)
    changed[field] = value
    gh.replace(1, changed)
    with pytest.raises(ValueError):
        history.head()


@pytest.mark.parametrize(
    "change",
    [
        lambda c: c.update(current={"bicep": "bicep/0.9.0"}),
        lambda c: c["releases"]["bicep/0.1.0"].update(delivery="complete"),
        lambda c: c["releases"]["bicep/0.1.0"].update(state="completed"),
        lambda c: c["releases"]["bicep/0.1.0"].update(createdAt="yesterday"),
        lambda c: c["releases"]["bicep/0.1.0"].update(latestAttempt={"digest": "other"}),
    ],
)
def test_structurally_invalid_catalogue_cannot_be_persisted(change):
    catalogue = reserve(empty_catalogue(), CANDIDATE, AT)
    change(catalogue)
    with pytest.raises(ValueError):
        validate_catalogue(catalogue)


def test_transition_cannot_erase_reservations_or_completion():
    before = reserve(empty_catalogue(), CANDIDATE, AT)
    with pytest.raises(ValueError, match="permanent"):
        validate_transition(before, empty_catalogue())
    completed = complete(before, CANDIDATE, DIGEST, AT)
    with pytest.raises(ValueError, match="rewritten"):
        validate_transition(completed, before)


def test_completion_cannot_be_the_first_persisted_record():
    completed = complete(reserve(empty_catalogue(), CANDIDATE, AT), CANDIDATE, DIGEST, AT)
    with pytest.raises(ValueError, match="prior durable"):
        validate_transition(empty_catalogue(), completed)


def test_history_api_reads_all_pages_and_pins_repository_and_host(monkeypatch):
    seen = []

    def run(command, **kwargs):
        from subprocess import CompletedProcess

        seen.append((command, kwargs))
        body = [{"id": i} for i in range(100)] if command[4].endswith("&page=1") else [{"id": 100}]
        return CompletedProcess(
            command, 0, stdout=b"HTTP/2.0 200 OK\r\n\r\n" + json.dumps(body).encode()
        )

    monkeypatch.setattr("container_release_history.subprocess.run", run)
    assert len(GitHub().releases()) == 101
    assert all(command[:4] == ["gh", "api", "--hostname", "github.com"] for command, _ in seen)
    assert all("repos/sokolaidev/maf-extensions/releases?" in command[4] for command, _ in seen)


def test_paginated_get_retries_only_the_failed_page(monkeypatch):
    pages = []
    delays = []

    def run(command, **_kwargs):
        page = int(command[4].split("page=")[-1])
        pages.append(page)
        if page == 3 and pages.count(3) <= 2:
            raise subprocess.CalledProcessError(
                1,
                command,
                output=b"HTTP/2.0 502 Bad Gateway\r\nRetry-After: 6\r\n\r\n",
                stderr=b"gh: Server Error (HTTP 502)",
            )
        batch = [{"id": (page - 1) * 100 + i} for i in range(100 if page < 3 else 1)]
        return subprocess.CompletedProcess(
            command, 0, stdout=b"HTTP/2.0 200 OK\n\n" + json.dumps(batch).encode()
        )

    monkeypatch.setattr("container_release_history.subprocess.run", run)
    monkeypatch.setattr("container_release_history.time.sleep", delays.append)
    assert [row["id"] for row in GitHub().releases()] == list(range(201))
    assert pages == [1, 2, 3, 3, 3]
    assert delays == [6, 6]


@pytest.mark.parametrize("draft", [False, True])
@pytest.mark.parametrize("change", ["draft", "identity", "metadata"])
def test_repeated_history_sequence_across_pages_is_diagnosed_without_retry(
    monkeypatch, draft, change
):
    first = {"id": 123, "tag_name": TAG + "000000000203", "draft": draft}
    repeated = first.copy()
    if change == "draft":
        repeated["draft"] = not draft
    elif change == "identity":
        repeated["id"] = 456
    else:
        repeated["immutable"] = True
    pages = [
        [{"id": i, "tag_name": f"software-v{i}"} for i in range(1, 100)] + [first],
        [repeated],
    ]
    seen = []
    delays = []
    client = GitHub()

    def request(endpoint):
        seen.append(endpoint)
        assert endpoint == (
            f"repos/sokolaidev/maf-extensions/releases?per_page=100&page={len(seen)}"
        )
        return encode(pages[len(seen) - 1])

    monkeypatch.setattr(client, "request", request)
    monkeypatch.setattr("container_release_history.time.sleep", delays.append)
    with pytest.raises(ValueError, match="Conflicting or unstable") as caught:
        History(client).head()
    assert str(caught.value) == (
        "Conflicting or unstable security-history listing: sequence 203, "
        f"first release ID 123 (draft={draft}), "
        f"repeated release ID {repeated['id']} (draft={repeated['draft']})"
    )
    assert len(seen) == 2
    assert delays == []


@pytest.mark.parametrize("overlaps", [1, 2, 3])
@pytest.mark.parametrize("draft", [False, True])
def test_identical_page_overlap_restarts_listing_with_a_bound(monkeypatch, overlaps, draft):
    gh = FakeGitHub()
    history = History(gh)
    expected = append_reservation(history)
    assert expected is not None
    gh.entries[1]["draft"] = draft
    entry = gh.releases()[0]
    reads = 0
    pages = []
    delays = []

    def request(endpoint):
        nonlocal reads
        page = int(endpoint.rsplit("=", 1)[1])
        pages.append(page)
        if page == 1:
            reads += 1
            if reads <= overlaps:
                return encode([{"tag_name": f"software-v{i}"} for i in range(99)] + [entry])
            return encode([entry])
        assert page == 2
        return encode([entry])

    monkeypatch.setattr(gh, "releases", lambda: GitHub.releases(gh))
    monkeypatch.setattr(gh, "request", request)
    monkeypatch.setattr("container_release_history.time.sleep", delays.append)
    if overlaps == 3:
        with pytest.raises(ValueError, match="listing remained unstable after 3 reads"):
            history.head()
        assert pages == [1, 2] * 3
    else:
        current = history.head()
        if draft:
            assert current is None
        else:
            assert current is not None
            assert current.reference == expected.reference
        assert pages == [1, 2] * overlaps + [1, 1]
    assert delays == [1, 2][:overlaps]


@pytest.mark.parametrize("stage", [1, 2])
@pytest.mark.parametrize("change", ["remove", "replace", "draft", "backfill"])
def test_overlap_retries_keep_observed_history(monkeypatch, stage, change):
    gh = FakeGitHub()
    history = History(gh)
    gh.create(TAG + "000000000001", SOURCE)
    append_reservation(history)
    original = gh.releases
    reads = 0
    delays = []

    def releases():
        nonlocal reads
        reads += 1
        entries = original()
        if reads == stage:
            return entries + [copy.deepcopy(entries[-1])]
        if reads == stage + 1:
            if change == "remove":
                entries.pop()
            elif change == "replace":
                entries[-1]["id"] = 99
            elif change == "draft":
                entries[-1]["draft"] = True
            else:
                entries[0]["draft"] = False
        return entries

    monkeypatch.setattr(gh, "releases", releases)
    monkeypatch.setattr("container_release_history.time.sleep", delays.append)
    with pytest.raises(ValueError, match="Security history changed"):
        history.head()
    assert reads == stage + 1
    assert delays == [1]


@pytest.mark.parametrize("stage", [1, 2])
@pytest.mark.parametrize("draft", [False, True])
@pytest.mark.parametrize("field", ["immutable", "target_commitish", "asset", "body"])
def test_overlap_retry_rejects_changed_release_metadata(monkeypatch, stage, draft, field):
    gh = FakeGitHub()
    history = History(gh)
    append_reservation(history)
    gh.entries[1]["draft"] = draft
    original = gh.releases
    reads = 0
    delays = []

    def releases():
        nonlocal reads
        reads += 1
        entries = original()
        if reads == stage:
            return entries + [copy.deepcopy(entries[-1])]
        if reads == stage + 1:
            if field == "asset":
                entries[-1]["assets"][0]["digest"] = DIGEST
            else:
                entries[-1][field] = {
                    "immutable": False,
                    "target_commitish": "d" * 40,
                    "body": "changed",
                }[field]
        return entries

    monkeypatch.setattr(gh, "releases", releases)
    monkeypatch.setattr("container_release_history.time.sleep", delays.append)
    with pytest.raises(ValueError, match="changed while retrying overlapping pages"):
        history.head()
    assert reads == stage + 1
    assert delays == [1]


@pytest.mark.parametrize(
    "field", ["immutable", "target_commitish", "id", "name", "state", "size", "digest"]
)
def test_final_history_read_rejects_changed_evidence_without_overlap(monkeypatch, field):
    gh = FakeGitHub()
    history = History(gh)
    append_reservation(history)
    original = gh.releases
    reads = 0

    def releases():
        nonlocal reads
        reads += 1
        entries = original()
        if reads == 2:
            if field in {"immutable", "target_commitish"}:
                entries[-1][field] = False if field == "immutable" else "d" * 40
            else:
                entries[-1]["assets"][0][field] = {
                    "id": 99,
                    "name": "other.json",
                    "state": "starter",
                    "size": 1,
                    "digest": DIGEST,
                }[field]
        return entries

    monkeypatch.setattr(gh, "releases", releases)
    monkeypatch.setattr("container_release_history.time.sleep", lambda _: pytest.fail("retry"))
    with pytest.raises(ValueError):
        history.head()
    assert reads == 2


def test_final_history_read_allows_download_count_and_release_prose_changes(monkeypatch):
    gh = FakeGitHub()
    history = History(gh)
    expected = append_reservation(history)
    original = gh.releases
    reads = 0

    def releases():
        nonlocal reads
        reads += 1
        entries = original()
        if reads == 2:
            entries[-1]["assets"][0]["download_count"] = 1
            entries[-1].update(body="notes", name="display name")
        return entries

    monkeypatch.setattr(gh, "releases", releases)
    assert history.head() == expected
    assert reads == 2


@pytest.mark.parametrize("defect", ["bytes", "ancestry", "tag", "mutable"])
def test_overlap_recovery_still_validates_snapshot(monkeypatch, defect):
    gh = FakeGitHub()
    history = History(gh)
    append_reservation(history)
    newest = append_reservation(history, "124/reserve", CANDIDATE | {"profile": "graphviz"})
    assert newest is not None
    if defect == "bytes":
        gh.blobs[newest.release_id] += b"corruption"
    elif defect == "ancestry":
        gh.replace(newest.release_id, newest.document | {"ancestors": [], "previous": None})
    elif defect == "tag":
        monkeypatch.setattr(gh, "tag_commit", lambda tag: "d" * 40)
    else:
        gh.entries[newest.release_id]["immutable"] = False
    original = gh.releases
    reads = 0
    delays = []

    def releases():
        nonlocal reads
        reads += 1
        entries = original()
        return entries + [copy.deepcopy(entries[-1])] if reads == 1 else entries

    monkeypatch.setattr(gh, "releases", releases)
    monkeypatch.setattr("container_release_history.time.sleep", delays.append)
    with pytest.raises(ValueError):
        history.head()
    assert reads == 2
    assert delays == [1]


def test_conflict_after_identical_overlap_is_not_retried(monkeypatch):
    entry = {"id": 1, "tag_name": TAG + "000000000001", "draft": False}
    gh = FakeGitHub()
    monkeypatch.setattr(gh, "releases", lambda: [entry, entry.copy(), entry | {"id": 2}])
    monkeypatch.setattr("container_release_history.time.sleep", lambda _: pytest.fail("retry"))
    with pytest.raises(ValueError, match="repeated release ID 2"):
        History(gh).head()


def test_writer_listing_retries_overlap_without_accepting_backfill(monkeypatch):
    entry = {"id": 2, "tag_name": TAG + "000000000002", "draft": False}
    backfill = entry | {"id": 1, "tag_name": TAG + "000000000001"}
    listings = iter([[entry, entry.copy()], [backfill, entry]])
    gh = FakeGitHub()
    monkeypatch.setattr(gh, "releases", lambda: next(listings))
    monkeypatch.setattr("container_release_history.time.sleep", lambda _: None)
    with pytest.raises(ValueError, match="changed during retrieval"):
        History(gh).records()


def test_release_creation_is_draft_and_never_changes_latest(monkeypatch):
    gh = GitHub()
    seen = []

    def request(endpoint, **kwargs):
        seen.append((endpoint, kwargs))
        return b"{}"

    monkeypatch.setattr(gh, "request", request)
    monkeypatch.setattr(gh, "tag_commit", lambda _tag: None)
    gh.create(TAG + "000000000001", SOURCE)
    body = decode(seen[0][1]["payload"])
    assert body["draft"] is True and body["prerelease"] is True
    assert body["make_latest"] == "false"
    assert body["target_commitish"] == SOURCE


@pytest.mark.parametrize("file_payload", [False, True], ids=["stdin", "file"])
def test_release_upload_sends_exact_body_with_content_length(
    monkeypatch, tmp_path: Path, file_payload: bool
):
    if shutil.which("gh") is None:
        pytest.skip("GitHub CLI is required for the local HTTP transport check")
    monkeypatch.setenv("GH_TOKEN", "local-test-token")
    monkeypatch.delenv("GH_DEBUG", raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    body = '{"name":"caf\u00e9"}\n'.encode()
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            size = self.headers.get("Content-Length")
            if size is None:
                self.send_error(411, "Length Required")
                return
            received.append((self.rfile.read(int(size)), self.headers.get("Content-Type")))
            self.send_response(201)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, format: str, *args: object):
            pass

    payload: bytes | Path = body
    if file_payload:
        payload = tmp_path / "catalogue.json"
        payload.write_bytes(body)
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            result = GitHub().request(
                f"http://127.0.0.1:{server.server_port}/assets?name=catalogue.json",
                method="POST",
                payload=payload,
                upload=True,
            )
        finally:
            server.shutdown()
            worker.join(timeout=5)
    assert result == b"{}"
    assert received == [(body, "application/octet-stream")]


@pytest.mark.parametrize(
    ("method", "status", "attempts"), [("GET", 502, 4), ("GET", 404, 1), ("POST", 502, 1)]
)
def test_temporary_reads_are_bounded_and_writes_are_reconciled(
    monkeypatch, method, status, attempts
):
    calls = []

    def fail(command, **_kwargs):
        calls.append(command)
        raise subprocess.CalledProcessError(
            1, command, stderr=f"gh: request failed (HTTP {status})".encode()
        )

    monkeypatch.setattr("container_release_history.subprocess.run", fail)
    monkeypatch.setattr("container_release_history.time.sleep", lambda _: None)
    with pytest.raises(subprocess.CalledProcessError):
        GitHub().request("repos/test/repo", method=method)
    assert len(calls) == attempts


def test_failed_github_request_retains_cli_diagnostic_without_retry(monkeypatch):
    calls = []
    error = subprocess.CalledProcessError(
        1, ["gh", "api"], stderr=b"gh: Length Required (HTTP 411)"
    )

    def run(command, **_kwargs):
        calls.append(command)
        raise error

    monkeypatch.setattr("container_release_history.subprocess.run", run)
    with pytest.raises(subprocess.CalledProcessError) as caught:
        GitHub().upload(1, b"{}")
    assert caught.value is error
    assert error.__notes__ == ["gh: Length Required (HTTP 411)"]
    assert len(calls) == 1


def test_append_reuses_draft_listing_but_checks_head_around_publish(monkeypatch):
    client = FakeGitHub()
    reads = []
    releases = client.releases

    def listing():
        reads.append([r["draft"] for r in releases()])
        return releases()

    monkeypatch.setattr(client, "releases", listing)
    append_reservation(History(client))
    assert reads == [[], [], [True], [True], [False], [False]]


@pytest.mark.parametrize(
    "status, headers, diagnostic, wait",
    [
        (403, b"X-RateLimit-Remaining: 0\r\nx-ratelimit-reset: 1090", b"Forbidden", 91),
        (403, b"retry-after: 75", b"secondary rate limit", 75),
        (429, b"Retry-After: 80\r\nX-RateLimit-Remaining: 0\r\nX-RateLimit-Reset: 1030", b"", 80),
        (429, b"Retry-After: Thu, 01 Jan 1970 00:17:30 GMT", b"", 50),
        (429, b"X-RateLimit-Remaining: 1\r\nX-RateLimit-Reset: 9999", b"", 60),
        (403, b"", b"API rate limit exceeded for installation", 60),
        (403, b"", b"You have exceeded a secondary rate limit", 60),
        (403, b"X-RateLimit-Reset: 1110", b"API rate limit exceeded", 111),
        (200, b"", b"unexpected EOF", 1),
    ],
)
def test_rate_limited_get_observes_server_delay(monkeypatch, status, headers, diagnostic, wait):
    sleeps = []
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if len(calls) == 1:
            raise subprocess.CalledProcessError(
                1,
                command,
                output=f"HTTP/2.0 {status}\r\n".encode() + headers + b"\r\n\r\n{}",
                stderr=diagnostic,
            )
        return subprocess.CompletedProcess(command, 0, stdout=b"HTTP/2.0 200 OK\r\n\r\n[]")

    monkeypatch.setattr("container_release_history.secrets.randbelow", lambda _: 0)
    monkeypatch.setattr("container_release_history.time.time", lambda: 1000)
    monkeypatch.setattr("container_release_history.time.sleep", sleeps.append)
    monkeypatch.setattr("container_release_history.subprocess.run", run)
    assert GitHub().releases() == []
    assert sleeps == [wait]
    assert len(calls) == 2 and calls[0] == calls[1]


@pytest.mark.parametrize(
    "method, headers, waits",
    [
        ("POST", b"Retry-After: 3", []),
        ("PATCH", b"Retry-After: 1", []),
        ("GET", b"X-RateLimit-Remaining: 7\r\nX-RateLimit-Reset: 1100", []),
        ("GET", b"X-RateLimit-Remaining: 0\r\nX-RateLimit-Reset: 5000", []),
        ("GET", b"Retry-After: 170", [170]),
        ("GET", b"Retry-After: 12", [12, 12, 12]),
    ],
)
def test_rate_limit_wait_is_bounded_and_never_replays_writes(monkeypatch, method, headers, waits):
    calls = []
    sleeps = []

    def run(command, **kwargs):
        calls.append(command)
        raise subprocess.CalledProcessError(
            1,
            command,
            output=b"HTTP/2.0 403 Forbidden\r\n" + headers + b"\r\n\r\n{}",
            stderr=b"gh: Forbidden (HTTP 403)",
        )

    monkeypatch.setattr("container_release_history.time.time", lambda: 1000)
    monkeypatch.setattr("container_release_history.time.sleep", sleeps.append)
    monkeypatch.setattr("container_release_history.subprocess.run", run)
    with pytest.raises(subprocess.CalledProcessError) as caught:
        GitHub().request("repos/sokolaidev/maf-extensions/issues/1", method=method)
    assert len(calls) == len(waits) + 1
    assert sleeps == waits
    if b"5000" in headers or b"170" in headers:
        assert "budget" in caught.value.__notes__[-1]


@pytest.mark.parametrize(
    "make_client",
    [
        GitHub,
        pytest.param(lambda: PlatformGitHub(set()), id="platform"),
        pytest.param(lambda: RehearsalGitHub(123), id="rehearsal"),
        ChromeGitHub,
    ],
)
def test_catalogue_revalidates_each_page_and_separates_credentials(monkeypatch, make_client):
    client = make_client()
    seen = []
    first = [{"id": n} for n in range(100)]
    monkeypatch.setenv("GH_TOKEN", "job")
    monkeypatch.delenv("CONTAINER_RELEASE_TOKEN", raising=False)
    monkeypatch.delenv("CONTAINER_RELEASE_READ_TOKEN", raising=False)

    def run(command, **kwargs):
        page = int(command[4].split("page=")[-1])
        token = kwargs["env"]["GH_TOKEN"]
        conditional = [h for h in command if h.startswith("If-None-Match:")]
        seen.append((page, token, conditional))
        if page == 1 and conditional:
            raise subprocess.CalledProcessError(
                1, command, output=b"HTTP/2.0 304 Not Modified\r\n\r\n", stderr=b"gh: HTTP 304"
            )
        body = first if page == 1 else [{"id": 101 if conditional else 100}]
        output = f'HTTP/2.0 200 OK\r\nETag: W/"abc{page}"\r\n\r\n'.encode() + encode(body)
        return subprocess.CompletedProcess(command, 0, stdout=output)

    monkeypatch.setattr("container_release_history.subprocess.run", run)
    assert client.releases() == first + [{"id": 100}]
    assert client.releases() == first + [{"id": 101}]
    monkeypatch.setenv("CONTAINER_RELEASE_READ_TOKEN", "reader")
    assert client.releases() == first + [{"id": 100}]
    assert seen == [
        (1, "job", []),
        (2, "job", []),
        (1, "job", ['If-None-Match: W/"abc1"']),
        (2, "job", ['If-None-Match: W/"abc2"']),
        (1, "reader", []),
        (2, "reader", []),
    ]
