"""SQLite policy for newly built candidates. Published images keep their original inventories."""

from __future__ import annotations

import re
import subprocess
import tarfile
import threading
from pathlib import PurePosixPath
from typing import Any, NamedTuple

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
LIBRARY = re.compile(r"libsqlite3(?P<hash>-[0-9a-fA-F]+)?\.so(?:\.[0-9]+)*")
MODULE = re.compile(r"_sqlite3(?:\.[^.]+)?\.so")


class ReducedApk(NamedTuple):
    """Distinguish the upstream install target from the source named in advisories."""

    vendor_package: str
    origin: str
    profiles: tuple[str, ...]


REDUCED_APKS = {
    "maf-python-3.14": ReducedApk("python-3.14", "python-3.14", PYTHON),
    "maf-namespace-tools": ReducedApk("util-linux-misc", "util-linux", UTILITIES),
}
NOTICES = ("COPYING", "NOTICE")
SOURCES = (
    "util-linux.tar.gz",
    ".melange.yaml",
    ".source.sha256",
    ".PKGINFO",
    "ttydefaults.h",
    "su-l.pamd",
    "Wolfi-LICENSE",
    "source.sh",
    "APKBUILD",
    "package.sh",
)
EXPORT_TIMEOUT = 300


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
        (expected,) = (name for name, apk in REDUCED_APKS.items() if profile in apk.profiles)
        origin = REDUCED_APKS[expected].origin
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
    notices = {f"usr/share/licenses/maf-namespace-tools/{name}" for name in NOTICES}
    sources = {f"usr/src/maf-namespace-tools/{name}" for name in SOURCES}
    for entry in archive:
        if profile in UTILITIES and entry.isfile() and entry.size:
            filename = entry.name.removeprefix("./")
            notices.discard(filename)
            sources.discard(filename)
        for path in (entry.name, entry.linkname):
            name = PurePosixPath(path).name
            library = LIBRARY.fullmatch(name)
            if profile in EXCLUDED and (library or MODULE.fullmatch(name) or name == "sqlite3"):
                raise ValueError(f"{profile} contains SQLite at {path}")
            if (
                library
                and not library["hash"]
                and entry.isfile()
                and path == entry.name
                and entry.size
            ):
                found = True
    if profile in UTILITIES and notices:
        raise ValueError(f"{profile} lacks utility notice files {sorted(notices)}")
    if profile in UTILITIES and sources:
        raise ValueError(f"{profile} lacks utility source files {sorted(sources)}")
    if profile in REQUIRED and not found:
        raise ValueError(f"{profile} lacks a SQLite shared library")


def verify_export(profile: str, container: str) -> None:
    """Bound the entire export, including blocked reads and Docker's final status."""
    command = ["docker", "export", container]
    with subprocess.Popen(command, stdout=subprocess.PIPE, bufsize=0) as process:
        if process.stdout is None:
            raise RuntimeError("Missing export pipe")
        expired = threading.Event()

        def timeout() -> None:
            expired.set()
            process.kill()

        timer = threading.Timer(EXPORT_TIMEOUT, timeout)
        timer.start()
        try:
            with tarfile.open(fileobj=process.stdout, mode="r|", bufsize=1024 * 1024) as archive:
                verify_files(profile, archive)
            # Tar can end before Docker finishes writing padding to the pipe.
            while process.stdout.read(1024 * 1024):
                pass
            if process.wait():
                raise subprocess.CalledProcessError(process.returncode, command)
        finally:
            timer.cancel()
            timer.join()
            if process.poll() is None:
                process.kill()
                process.wait()
            if expired.is_set():
                raise subprocess.TimeoutExpired(command, EXPORT_TIMEOUT)


def verify_candidate(profile: str, image_id: str, sbom: dict[str, Any]) -> None:
    """Inspect the same immutable local image as the validated SBOM, without starting it."""
    verify_packages(profile, sbom)
    container = subprocess.check_output(
        ["docker", "create", "--pull=never", "--network=none", image_id, "true"],
        text=True,
        timeout=30,
    ).strip()
    try:
        verify_export(profile, container)
    finally:
        subprocess.run(["docker", "rm", "-v", container], check=True, timeout=30)
