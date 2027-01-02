"""SQLite policy for newly built candidates. Published images keep their original inventories."""

from __future__ import annotations

import re
import subprocess
import tarfile
import tempfile
from pathlib import PurePosixPath
from typing import Any

PYTHON = (
    "azure-diagrams",
    "document",
    "drawio",
    "hyperlight-aks-probe",
    "opentofu-avm",
    "opentofu-random",
    "python-nonroot",
    "shell",
    "terraform-avm",
    "terraform-random",
)
UTILITIES = ("bicep-docker-sbx", "graphviz")
REDUCED = PYTHON + UTILITIES
EXCLUDED = (*REDUCED, "azure-pricing", "bicep", "bicep-avm", "egress-proxy")
REQUIRED = {
    "antivirus": ("apk", "sqlite-libs"),
    "codeact-tools": ("apk", "sqlite-libs"),
    "document-export": ("deb", "libsqlite3-0"),
    "drawio-export": ("apk", "sqlite-libs"),
}
LIBRARY = re.compile(r"libsqlite3\.so(?:\.[0-9]+)*")
MODULE = re.compile(r"_sqlite3(?:\.[^.]+)?\.so")


def verify_packages(profile: str, sbom: dict[str, Any]) -> None:
    """Catch transitive packages and linked consumers, including missing runtime libraries."""
    packages = {(a["type"], a["name"]) for a in sbom["artifacts"] if a.get("version")}
    if profile in REQUIRED:
        if REQUIRED[profile] not in packages:
            raise ValueError(f"{profile} requires {REQUIRED[profile][1]}")
        return
    if profile not in EXCLUDED:
        raise ValueError(f"Missing SQLite policy for {profile}")
    if any("sqlite" in a["name"].lower() for a in sbom["artifacts"]):
        raise ValueError(f"{profile} contains a SQLite package")
    for item in sbom.get("files", []):
        for library in item.get("executable", {}).get("importedLibraries", []):
            if LIBRARY.fullmatch(PurePosixPath(library).name):
                raise ValueError(f"{profile} still links {library}")
    if profile in REDUCED:
        expected, origin = (
            ("maf-python-3.14", "python-3.14")
            if profile in PYTHON
            else ("maf-namespace-tools", "util-linux")
        )
        if not any(
            item["name"] == expected
            and item.get("type") == "apk"
            and item.get("version")
            and item.get("metadata", {}).get("originPackage") == origin
            for item in sbom["artifacts"]
        ):
            raise ValueError(f"{profile} lacks the reduced APK {expected}")


def verify_files(profile: str, archive: tarfile.TarFile) -> None:
    """Check unowned files and links too. A dangling symlink cannot supply the library."""
    found = False
    for entry in archive:
        for path in (entry.name, entry.linkname):
            name = PurePosixPath(path).name
            library = LIBRARY.fullmatch(name)
            if profile in EXCLUDED and (library or MODULE.fullmatch(name) or name == "sqlite3"):
                raise ValueError(f"{profile} contains SQLite at {path}")
            if library and entry.isfile() and path == entry.name and entry.size:
                found = True
    if profile in REQUIRED and not found:
        raise ValueError(f"{profile} lacks a SQLite shared library")


def verify_candidate(profile: str, image_id: str, sbom: dict[str, Any]) -> None:
    """Inspect the same immutable local image as the validated SBOM, without starting it."""
    verify_packages(profile, sbom)
    container = subprocess.check_output(
        ["docker", "create", "--pull=never", "--network=none", image_id, "true"],
        text=True,
        timeout=30,
    ).strip()
    try:
        with tempfile.TemporaryFile() as rootfs:
            subprocess.run(["docker", "export", container], stdout=rootfs, check=True, timeout=300)
            rootfs.seek(0)
            with tarfile.open(fileobj=rootfs, mode="r|") as archive:
                verify_files(profile, archive)
    finally:
        subprocess.run(["docker", "rm", "-v", container], check=True, timeout=30)
