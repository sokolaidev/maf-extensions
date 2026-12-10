"""Update the antivirus APKBUILD from SQLite's stable source download records."""

from __future__ import annotations

import hashlib
import re
import urllib.request
from pathlib import Path
from typing import NamedTuple

from vendor_fix_evidence import NoRedirect

ROOT = Path(__file__).resolve().parents[1]
RECIPE = ROOT / "images/antivirus-sandbox/APKBUILD"
ORIGIN = "https://www.sqlite.org/"
VERSION = r"[1-9]\d*(?:\.(?:0|[1-9]\d?)){2,3}"
LIMIT = 64 * 1024 * 1024


class Archive(NamedTuple):
    """One stable source archive in SQLite's machine-readable download table."""

    version: str
    year: str
    number: str
    name: str
    size: int
    sha3: str


def sources(page: str) -> list[Archive]:
    """Require the matching autoconf and source archives of the newest stable release."""
    records: list[Archive] = []
    for line in page.splitlines():
        fields = line.strip().split(",")
        if len(fields) < 5 or fields[0] != "PRODUCT" or not re.fullmatch(VERSION, fields[1]):
            continue
        _, version, path, size, checksum = fields[:5]
        match = re.fullmatch(r"(20\d\d)/(sqlite-(?:autoconf-(\d+)\.tar\.gz|src-(\d+)\.zip))", path)
        if not match:
            continue
        major, *parts = (int(part) for part in version.split("."))
        number = str(major) + "".join(f"{part:02}" for part in (parts + [0])[:3])
        if (
            number != (match[3] or match[4])
            or not size.isascii()
            or not size.isdigit()
            or not 0 < int(size) <= LIMIT
            or not re.fullmatch(r"[a-f0-9]{64}", checksum)
        ):
            raise ValueError(f"Invalid SQLite source record for {path}")
        records.append(Archive(version, match[1], number, match[2], int(size), checksum))
    if not records:
        raise ValueError("No stable SQLite sources found")
    latest = max((r.version for r in records), key=_version_parts)
    pair = sorted((r for r in records if r.version == latest), key=lambda r: r.name)
    if len(pair) != 2 or pair[0].name == pair[1].name or pair[0].year != pair[1].year:
        raise ValueError("Expected one autoconf and one source archive for the same release")
    return pair


def _version_parts(version: str) -> tuple[int, ...]:
    return tuple(map(int, version.split(".")))


def fetch(path: str, limit: int) -> bytes:
    """Download bounded metadata or source bytes from SQLite's release host."""
    with urllib.request.build_opener(NoRedirect()).open(ORIGIN + path, timeout=90) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"SQLite download exceeds expected size: {path}")
    return data


def proposal(recipe: str, archives: list[Archive]) -> str:
    """Advance the recipe only after verifying every archive against SQLite's record."""
    release = archives[0]
    pin = re.compile(rf"^pkgver=({VERSION})\npkgrel=0\n_year=20\d\d\n_ver=\d+$", re.MULTILINE)
    sums = re.compile(r'^sha512sums="\n(?:[a-f0-9]{128}  sqlite-[\w.-]+\n){2}"$', re.MULTILINE)
    pins = pin.findall(recipe)
    if len(pins) != 1 or len(sums.findall(recipe)) != 1:
        raise ValueError("Expected one SQLite version and checksum block in the APKBUILD")
    if _version_parts(release.version) < _version_parts(pins[0]):
        raise ValueError("SQLite feed would downgrade the pinned version")
    checksums = []
    for archive in archives:
        data = fetch(f"{archive.year}/{archive.name}", archive.size)
        if len(data) != archive.size or hashlib.sha3_256(data).hexdigest() != archive.sha3:
            raise ValueError(f"SQLite source does not match the published digest: {archive.name}")
        checksums.append(f"{hashlib.sha512(data).hexdigest()}  {archive.name}")
    updated = pin.sub(
        f"pkgver={release.version}\npkgrel=0\n_year={release.year}\n_ver={release.number}", recipe
    )
    updated = sums.sub('sha512sums="\n' + "\n".join(checksums) + '\n"', updated)
    if release.version == pins[0] and updated != recipe:
        raise ValueError("SQLite sources changed without a version change")
    return updated


def main() -> None:
    """Write the verified update and print its version for the scheduled workflow."""
    archives = sources(fetch("download.html", 1024 * 1024).decode())
    recipe = RECIPE.read_text(encoding="utf-8")
    updated = proposal(recipe, archives)
    if updated != recipe:
        RECIPE.write_text(updated, encoding="utf-8", newline="\n")
    print(archives[0].version)


if __name__ == "__main__":
    main()
