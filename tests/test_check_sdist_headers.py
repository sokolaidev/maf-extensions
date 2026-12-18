"""Exercise the tar header check used by PR and release builds."""

from __future__ import annotations

import gzip
import io
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest
import yaml
from _workflow_commands import ROOT

pytestmark = pytest.mark.workflow
SCRIPT = "scripts/check_sdist_headers.py"


def _check(*paths: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ROOT / SCRIPT), *paths], capture_output=True, text=True
    )


def _member(name: str, *, gnu: bool = False) -> bytes:
    info = tarfile.TarInfo(name)
    info.size = 513
    header = info.tobuf(format=tarfile.GNU_FORMAT if gnu else tarfile.PAX_FORMAT)
    return header + bytes(1024)


def test_pax_accepts_short_names_and_extended_paths(tmp_path: Path):
    path = tmp_path / "example.tar.gz"
    with tarfile.open(path, "w:gz", format=tarfile.PAX_FORMAT) as archive:
        for name in ("PKG-INFO", "a" * 150):
            info = tarfile.TarInfo(name)
            info.size = 513
            archive.addfile(info, io.BytesIO(bytes(info.size)))
    result = _check(path)
    assert result.returncode == 0, result.stderr


def test_rejects_gnu_after_pax_in_a_later_archive(tmp_path: Path):
    good = tmp_path / "good.tar.gz"
    bad = tmp_path / "bad.tar.gz"
    first = _member("PKG-INFO")
    good.write_bytes(gzip.compress(first + bytes(1024)))
    bad.write_bytes(gzip.compress(first + _member("src/example.py", gnu=True) + bytes(1024)))
    result = _check(good, bad)
    assert result.returncode != 0
    assert bad.name in result.stderr
    assert "non-PAX tar header at byte 1536" in result.stderr
    assert "src/example.py" in result.stderr


@pytest.mark.parametrize("data", [b"", bytes(1024), _member("PKG-INFO")[:-1]])
def test_empty_or_truncated_archive_fails(tmp_path: Path, data: bytes):
    path = tmp_path / "broken.tar.gz"
    path.write_bytes(gzip.compress(data))
    result = _check(path)
    assert result.returncode != 0
    assert path.name in result.stderr


@pytest.mark.parametrize(
    ("workflow", "job"), [("tests.yml", "packaging"), ("publish-packages.yml", "build")]
)
def test_build_checks_all_sdists_before_metadata_check(workflow: str, job: str):
    source = ROOT / ".github" / "workflows" / workflow
    steps = yaml.safe_load(source.read_text("utf-8"))["jobs"][job]["steps"]
    commands = [line.strip() for step in steps for line in step.get("run", "").splitlines()]
    build = next(i for i, line in enumerate(commands) if line.startswith("uv build --package"))
    check = commands.index(f"python3 {SCRIPT} dist/*.tar.gz")
    assert build < check < commands.index("uv run twine check dist/*")
