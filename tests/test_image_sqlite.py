"""SQLite is an explicit choice for each new image, including shared build inputs."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import image_sqlite as policy  # noqa: E402
import prepare_container_release as preparation  # noqa: E402
from container_image_inputs import build_inputs  # noqa: E402
from image_profile_inputs import RUNTIME_RECIPES, reported_inputs  # noqa: E402
from plan_platform_remediation import apk_floor, runtime_base  # noqa: E402
from select_image_security import affected  # noqa: E402

pytestmark = pytest.mark.workflow


def test_exhaustive_policy_and_shared_input_routing():
    profiles = set(json.loads((ROOT / "images/release-profiles.json").read_text())["profiles"])
    assert set(policy.EXCLUDED).isdisjoint(policy.REQUIRED)
    assert set(policy.EXCLUDED) | policy.REQUIRED.keys() == profiles
    assert len(set(policy.REDUCED)) == 12
    inputs = build_inputs(ROOT)
    for name in ("images/wolfi-runtime/package.sh", "images/wolfi-runtime/APKBUILD"):
        assert ROOT / name in inputs
        assert set(affected(name)) == set(policy.REDUCED)
        assert {p for p in profiles if name in reported_inputs(p, None)} == set(policy.REDUCED)


@pytest.mark.parametrize("profile", policy.REDUCED)
def test_reduced_runtime_keeps_wolfi_floor_updates(profile):
    base = runtime_base(ROOT, profile)
    assert base and base.startswith("cgr.dev/chainguard/wolfi-base:")
    recipe = (ROOT / RUNTIME_RECIPES[profile]).read_bytes()
    assert apk_floor(recipe, base, "test-floor", "1.2.3-r0") is not None
    if profile == "bicep-docker-sbx":
        recipe = (ROOT / "images/sbx-template/Dockerfile").read_bytes()
    component = b"python-3.14-base" if profile in policy.PYTHON else b"util-linux-misc"
    assert b"sh /recipe/package.sh " + component in recipe
    assert b"--keys-dir /packages" in recipe and b"--allow-untrusted" not in recipe
    assert b"--mount=type=tmpfs,target=/root/.abuild" in recipe


@pytest.mark.parametrize("profile", policy.REQUIRED)
def test_required_sqlite_has_versioned_distro_package(profile):
    kind, name = policy.REQUIRED[profile]
    with pytest.raises(ValueError, match="requires"):
        policy.verify_packages(profile, {"artifacts": []})
    policy.verify_packages(profile, {"artifacts": [{"type": kind, "name": name, "version": "1"}]})


@pytest.mark.parametrize("profile", policy.REDUCED)
def test_reduced_apk_requires_vendor_origin(profile):
    name, origin = (
        ("maf-python-3.14", "python-3.14")
        if profile in policy.PYTHON
        else ("maf-namespace-tools", "util-linux")
    )
    package = {"type": "apk", "name": name, "version": "1", "metadata": {"originPackage": origin}}
    policy.verify_packages(profile, {"artifacts": [package]})
    for artifacts in ([], [package | {"metadata": {}}], [package | {"version": ""}]):
        with pytest.raises(ValueError, match="reduced APK"):
            policy.verify_packages(profile, {"artifacts": artifacts})


@pytest.mark.parametrize("library", ["libsqlite3.so.0", "libsqlite3-0123abcd.so.0.8.6"])
def test_denies_transitive_package_and_missing_link_target(library):
    with pytest.raises(ValueError, match="SQLite package"):
        policy.verify_packages("bicep", {"artifacts": [{"name": "sqlite-libs"}]})
    with pytest.raises(ValueError, match="links"):
        policy.verify_packages(
            "bicep",
            {
                "artifacts": [],
                "files": [{"executable": {"importedLibraries": [f"/opt/wheel.libs/{library}"]}}],
            },
        )
    with pytest.raises(ValueError, match="Missing SQLite policy"):
        policy.verify_packages("new", {"artifacts": []})


def check_archive(profile, path, *, link=False):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as archive:
        entry = tarfile.TarInfo("usr/bin/tool" if link else path)
        if link:
            entry.type = tarfile.SYMTYPE
            entry.linkname = path
        else:
            entry.size = 1
        archive.addfile(entry, io.BytesIO(b"x"))
    data.seek(0)
    with tarfile.open(fileobj=data) as archive:
        policy.verify_files(profile, archive)


@pytest.mark.parametrize(
    "name",
    [
        "libsqlite3.so.0.8.6",
        "libsqlite3-0123abcd.so.0.8.6",
        "_sqlite3.cpython-314-linux.so",
        "sqlite3",
    ],
)
def test_exports_include_private_paths_and_link_targets(name):
    for link in (False, True):
        with pytest.raises(ValueError, match="contains SQLite"):
            check_archive("shell", "opt/private/" + name, link=link)
    check_archive("shell", "share/sqlite3.txt")


def test_required_export_needs_real_library():
    check_archive("codeact-tools", "usr/lib/libsqlite3.so.0")
    with pytest.raises(ValueError, match="lacks"):
        check_archive("codeact-tools", "wheel.libs/libsqlite3-0123abcd.so.0.8.6")
    with pytest.raises(ValueError, match="lacks"):
        check_archive("codeact-tools", "usr/lib/libsqlite3.so.0", link=True)


@pytest.mark.parametrize("case", ["ok", "timeout", "failure", "sqlite"])
def test_export_stream_is_bounded_and_always_reaped(monkeypatch, case):
    commands = []
    popen = subprocess.Popen
    processes = []
    script = """
import io, sys, tarfile, time
case = sys.argv[1]
if case == 'timeout':
    time.sleep(20)
with tarfile.open(fileobj=sys.stdout.buffer, mode='w|') as archive:
    entry = tarfile.TarInfo('sqlite3' if case == 'sqlite' else 'app')
    entry.size = 1
    archive.addfile(entry, io.BytesIO(b'x'))
sys.stdout.buffer.flush()
if case == 'sqlite':
    time.sleep(20)
sys.exit(1 if case == 'failure' else 0)
"""

    def start(command, **kwargs):
        assert command == ["docker", "export", "container-id"]
        assert kwargs["stdout"] == subprocess.PIPE
        process = popen([sys.executable, "-c", script, case], **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: "container-id\n")
    monkeypatch.setattr(subprocess, "Popen", start)
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: commands.append(cmd))
    monkeypatch.setattr(policy, "EXPORT_TIMEOUT", 1 if case == "timeout" else 10, raising=False)

    def verify():
        policy.verify_candidate("bicep", "image-id", {"artifacts": []})

    if case == "ok":
        verify()
    else:
        errors = {
            "timeout": subprocess.TimeoutExpired,
            "failure": subprocess.CalledProcessError,
            "sqlite": ValueError,
        }
        with pytest.raises(errors[case]):
            verify()
    assert processes[0].poll() is not None
    assert commands == [["docker", "rm", "-v", "container-id"]]


@pytest.mark.parametrize("require_clean", [True, False])
def test_preparation_rejects_mismatched_build_and_runtime_before_export(
    monkeypatch, tmp_path, require_clean
):
    monkeypatch.setattr(preparation, "run", lambda *args: None)
    monkeypatch.setattr(preparation, "verify_inventory", lambda *args: None)
    preparation.write(tmp_path / "sbom.syft.json", {})
    monkeypatch.setattr(policy, "verify_candidate", lambda *args: pytest.fail("unexpected export"))
    for profile, image_id, runtime_id in (
        ("shell", "other", "candidate"),
        ("codeact-tools", "candidate", "candidate"),
        ("shell", "candidate", "other"),
        ("shell", "candidate", None),
    ):
        preparation.write(tmp_path / "runtime.json", {"profile": "shell", "imageId": runtime_id})
        preparation.write(tmp_path / "build.json", {"profile": profile, "local_image_id": image_id})
        with pytest.raises(ValueError, match="different candidates"):
            preparation.assess(tmp_path, "candidate", require_clean=require_clean)


@pytest.mark.parametrize("profile", policy.UTILITIES)
def test_namespace_notices_are_retained_and_required(profile):
    for name in ("COPYING", "NOTICE"):
        path = f"images/wolfi-runtime/util-linux/{name}"
        assert ROOT / path in build_inputs(ROOT)
        assert set(affected(path)) == set(policy.UTILITIES)
        assert path in reported_inputs(profile, None)
        with pytest.raises(ValueError, match="notice"):
            check_archive(profile, f"usr/share/licenses/maf-namespace-tools/{name}")


def test_reduced_template_is_explicit_for_bicep_only():
    recipe = (ROOT / "images/sbx-template/Dockerfile").read_text()
    assert "FROM ${BASE} AS bicep" in recipe
    generic = recipe.rsplit("\nFROM ", 1)[1]
    assert "apk add --no-cache bash util-linux-misc" in generic
    assert "packager" not in generic
    for path, expected in (
        ("scripts/build_scan_image.sh", 1),
        (".github/workflows/verify-live.yml", 2),
    ):
        builds = [
            line
            for line in (ROOT / path).read_text().splitlines()
            if line.endswith(" images/sbx-template")
        ]
        assert len(builds) == expected
        assert all(
            "--target bicep " in line and "wolfi-packaging=images/wolfi-runtime " in line
            for line in builds
        )


def test_namespace_build_tracks_native_architecture_and_source():
    recipe = (ROOT / "images/wolfi-runtime/APKBUILD").read_text()
    packager = (ROOT / "images/wolfi-runtime/package.sh").read_text()
    assert 'arch="x86_64 aarch64"' in recipe
    assert "apk --print-arch" in packager and "/x86_64/" not in packager
    assert "util-linux.tar.gz" in recipe
    for path in (
        "images/graphviz-sandbox/Dockerfile",
        "images/sbx-template/Dockerfile",
        "tests/fixtures/image_dependencies/platform-positive/Dockerfile",
    ):
        text = (ROOT / path).read_text()
        assert "util-linux-misc=2.42.4-r4" in text
        assert "util-linux/source.sh" in text
        assert "sh /recipe/package.sh util-linux-misc" in text
        if path.startswith("tests/"):
            assert "glibc-2.44=2.44-r14 " in text


@pytest.mark.parametrize("profile", policy.UTILITIES)
def test_namespace_export_requires_build_sources(profile):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as archive:
        for name in ("NOTICE", "COPYING"):
            entry = tarfile.TarInfo("usr/share/licenses/maf-namespace-tools/" + name)
            entry.size = 1
            archive.addfile(entry, io.BytesIO(b"x"))
    data.seek(0)
    with tarfile.open(fileobj=data) as archive, pytest.raises(ValueError, match="source"):
        policy.verify_files(profile, archive)
