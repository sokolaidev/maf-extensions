"""Verify the SQLite release source, APK checksums and antivirus update PR boundary."""

import hashlib
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import update_antivirus_sqlite as updater  # noqa: E402
from container_image_inputs import build_inputs  # noqa: E402
from image_profile_inputs import reported_inputs  # noqa: E402
from select_image_security import affected  # noqa: E402


def feed(version="3.99.1.2", number="3990102"):
    return "\n".join(
        f"PRODUCT,{version},2027/sqlite-{name},{len(name)},{hashlib.sha3_256(name.encode()).hexdigest()}"
        for name in (f"src-{number}.zip", f"autoconf-{number}.tar.gz")
    )


def test_minor_and_four_part_updates_verify_both_archives_and_are_idempotent(monkeypatch):
    recipe = updater.RECIPE.read_text(encoding="utf-8")
    archives = updater.sources(feed("3.98.0", "3980000") + "\n" + feed())
    paths = []

    def download(path, size):
        paths.append(path)
        return path.split("sqlite-")[1].encode()

    monkeypatch.setattr(updater, "fetch", download)
    updated = updater.proposal(recipe, archives)
    assert paths == ["2027/sqlite-autoconf-3990102.tar.gz", "2027/sqlite-src-3990102.zip"]
    assert "pkgver=3.99.1.2\npkgrel=0\n_year=2027\n_ver=3990102" in updated
    for path in paths:
        checksum = hashlib.sha512(path.split("sqlite-")[1].encode()).hexdigest()
        assert f"{checksum}  {path.split('/')[1]}" in updated
    assert updater.proposal(updated, archives) == updated
    with pytest.raises(ValueError, match="without a version change"):
        updater.proposal(updated.replace("_year=2027", "_year=2026"), archives)
    with pytest.raises(ValueError, match="downgrade"):
        updater.proposal(updated, updater.sources(feed("3.98.0", "3980000")))


@pytest.mark.parametrize(
    "page",
    [
        feed().splitlines()[0],
        feed() + "\n" + feed(),
        feed().replace("3990102.zip", "3990100.zip"),
        feed().replace("2027/sqlite-src", "https://example.org/sqlite-src"),
        feed().replace("2027/sqlite-src", "2028/sqlite-src"),
        feed().replace("3.99.1.2,", "3.99.1-beta,"),
    ],
)
def test_rejects_incomplete_ambiguous_or_inconsistent_release(page):
    with pytest.raises(ValueError):
        updater.sources(page)


@pytest.mark.parametrize("data", [b"", b"x" * len("autoconf-3990102.tar.gz")])
def test_rejects_mismatched_download(monkeypatch, data):
    monkeypatch.setattr(updater, "fetch", lambda *_: data)
    with pytest.raises(ValueError, match="published digest"):
        updater.proposal(updater.RECIPE.read_text(encoding="utf-8"), updater.sources(feed()))


def test_apkbuild_is_an_attributed_release_input():
    name = "images/antivirus-sandbox/APKBUILD"
    assert affected(name) == ("antivirus",)
    assert name in reported_inputs("antivirus", None)
    assert ROOT / name in build_inputs(ROOT)


@pytest.mark.workflow
def test_scheduled_pr_uses_the_qualified_recipe():
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/antivirus-sqlite-update.yml").read_text(encoding="utf-8")
    )
    assert set(workflow[True]) == {"schedule", "workflow_dispatch"}
    assert workflow[True]["schedule"] == [{"cron": "17 4 * * *"}]
    jobs = workflow["jobs"]
    steps = jobs["qualify"]["steps"]
    setup, build = steps[-2:]
    assert setup["uses"] == "./.github/actions/setup-classic-docker"
    assert setup["if"] == build["if"] == "steps.discover.outputs.digest != ''"
    assert "docker build" in build["run"]
    assert "antivirus_qualification.py" in build["run"]
    propose = jobs["propose"]
    assert propose["needs"] == "qualify"
    verify = next(step for step in propose["steps"] if step.get("id") == "verify")
    assert verify["env"]["DIGEST"] == "${{ needs.qualify.outputs.digest }}"
    assert "sha256sum --check" in verify["run"]
    action = propose["steps"][-1]
    assert action["if"] == "steps.verify.outputs.ready == 'true'"
    assert action["with"]["add-paths"] == "images/antivirus-sandbox/APKBUILD"
    assert action["with"]["token"] == "${{ steps.app.outputs.token }}"
