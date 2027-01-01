"""Verify the Azure Pricing executable and its bundled NuGet dependencies without running it."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import struct
import tarfile
import urllib.request
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from container_release import decode, now, read, timestamp, write
from container_release_history import GitHub
from plan_go_remediation import digest, locations, semver
from vendor_fix_evidence import NoRedirect

PROFILE = "azure-pricing"
MANIFEST = "images/azure-pricing-sandbox/image.json"
BINARY = "/usr/local/bin/azmcp"
PACKAGE = "@azure/mcp-linux-x64"
ADVISORY_PACKAGES = ("@azure/mcp", PACKAGE)
INDEX = "https://registry.npmjs.org/@azure%2fmcp-linux-x64"
ARCHIVE = f"https://registry.npmjs.org/{PACKAGE}/-/mcp-linux-x64-"
LIMIT = 4 * 1024**2
SIGNATURE = bytes.fromhex("8b1202b96a612038727b930214d7a03213f5b9e6efae3318ee3b2dce24b36aae")


def version(value: str) -> tuple[int, ...]:
    """Order numbered betas before the corresponding stable release."""
    core, separator, beta = value.partition("-beta.")
    if core.startswith("v") or (separator and not re.fullmatch(r"0|[1-9][0-9]*", beta)):
        raise ValueError("Invalid Azure MCP version")
    return (*semver(core), int(not separator), int(beta or 0))


def compatible(before: str, after: str) -> bool:
    """Keep beta updates on the pinned core version and stable patches on its minor line."""
    old, new = version(before), version(after)
    return new[:2] == old[:2] and new > old and (new[3] == 1 or new[:3] == old[:3])


def pin(raw: bytes) -> dict[str, str]:
    """Accept only the Linux x64 package consumed by the Azure Pricing installer."""
    manifest = decode(raw)
    value = manifest["version"]
    version(value)
    if (
        set(manifest) != {"version", "url", "sha512"}
        or manifest["url"] != f"{ARCHIVE}{value}.tgz"
        or not re.fullmatch("[0-9a-f]{128}", manifest["sha512"])
    ):
        raise ValueError("Invalid Azure MCP archive pin")
    return manifest


def select(index: dict[str, Any], before: dict[str, str]) -> dict[str, str]:
    """Inspect only the newest non-deprecated release on the reviewed compatibility line."""
    if index["name"] != PACKAGE:
        raise ValueError("Unexpected Azure MCP package")
    candidates = [before["version"]]
    for value, item in index["versions"].items():
        try:
            eligible = compatible(before["version"], value)
        except ValueError:
            continue
        if eligible and not item.get("deprecated"):
            candidates.append(value)
    selected = max(candidates, key=version)
    if selected == before["version"]:
        return before
    release = index["versions"][selected]
    dist = release["dist"]
    digest = dist["integrity"]
    if (
        release["name"] != PACKAGE
        or release["version"] != selected
        or release["os"] != ["linux"]
        or release["cpu"] != ["x64"]
        or dist["tarball"] != f"{ARCHIVE}{selected}.tgz"
        or not digest.startswith("sha512-")
    ):
        raise ValueError("Unexpected Azure MCP distribution")
    sha = base64.b64decode(digest[7:], validate=True)
    if len(sha) != 64:
        raise ValueError("Invalid Azure MCP archive digest")
    return {"version": selected, "url": dist["tarball"], "sha512": sha.hex()}


def download(url: str, limit: int) -> bytes:
    """Keep evidence downloads on the reviewed npm registry."""
    if url != INDEX and not re.fullmatch(
        re.escape(ARCHIVE) + r"[0-9]+\.[0-9]+\.[0-9]+(?:-beta\.[0-9]+)?\.tgz", url
    ):
        raise ValueError("Unapproved Azure MCP metadata URL")
    with urllib.request.build_opener(NoRedirect()).open(url, timeout=120) as response:
        raw = response.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("Oversized Azure MCP evidence")
    return raw


def dependencies(binary: bytes) -> bytes:
    """Read deps.json using the .NET v6 bundle header's offset and size."""
    marker = binary.find(SIGNATURE)
    if marker < 8 or binary.rfind(SIGNATURE) != marker:
        raise ValueError("Missing or ambiguous .NET bundle signature")
    header = struct.unpack_from("<Q", binary, marker - 8)[0]
    # HostModel writes a length-prefixed 12-byte bundle ID before the deps.json location.
    if not marker + len(SIGNATURE) <= header <= len(binary) - 41 or binary[header + 12] != 12:
        raise ValueError("Invalid .NET bundle header")
    major, minor, count = struct.unpack_from("<III", binary, header)
    start, size = struct.unpack_from("<QQ", binary, header + 25)
    if (
        (major, minor) != (6, 0)
        or not count
        or not 0 < size <= LIMIT
        or start < marker + len(SIGNATURE)
        or start + size > header
    ):
        raise ValueError("Unsupported .NET bundle layout")
    return binary[start : start + size]


def inspect_archive(manifest: dict[str, str]) -> tuple[bytes, str]:
    """Bind the dependency manifest to the executable inside a verified archive."""
    raw = download(manifest["url"], 128 * 1024**2)
    if hashlib.sha512(raw).hexdigest() != manifest["sha512"]:
        raise ValueError("Azure MCP archive integrity mismatch")
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as archive:
        entries = [item for item in archive if item.name == "package/dist/azmcp"]
        if len(entries) != 1 or not entries[0].isfile() or entries[0].size > 200 * 1024**2:
            raise ValueError("Invalid Azure MCP executable")
        stream = archive.extractfile(entries[0])
        if stream is None:
            raise ValueError("Missing Azure MCP executable")
        binary = stream.read()
    return dependencies(binary), hashlib.sha256(binary).hexdigest()


def advisory_query(package: str, value: str) -> str:
    """Let GitHub evaluate npm ranges, including numbered prereleases."""
    return "advisories?" + urlencode(
        {
            "type": "reviewed",
            "is_withdrawn": "false",
            "ecosystem": "npm",
            "affects": f"{package}@{value}",
            "per_page": 100,
        }
    )


def advisories(responses: dict[str, Any], value: str) -> dict[str, dict[str, Any]]:
    """Bind each reviewed advisory to the queried npm distribution and version."""
    result = {}
    for package in ADVISORY_PACKAGES:
        items = responses[advisory_query(package, value)]
        # A full cursor page cannot prove that the candidate is unaffected.
        if not isinstance(items, list) or len(items) >= 100:
            raise ValueError("Incomplete Azure MCP advisory response")
        for item in items:
            identifier = item["ghsa_id"]
            if (
                item["type"] != "reviewed"
                or item["withdrawn_at"] is not None
                or not re.fullmatch(r"GHSA-[a-z0-9]{4}-[a-z0-9]{4}-[a-z0-9]{4}", identifier)
                or item["severity"] not in {"unknown", "low", "medium", "high", "critical"}
            ):
                raise ValueError("Unexpected Azure MCP advisory")
            if item["severity"] in {"unknown", "low"}:
                continue
            patches = [
                entry["first_patched_version"]
                for entry in item["vulnerabilities"]
                if entry["package"] == {"ecosystem": "npm", "name": package}
            ]
            if not patches or any(v is not None and not isinstance(v, str) for v in patches):
                raise ValueError("Azure MCP advisory describes another package")
            row = result.setdefault(
                identifier, {"severity": item["severity"].capitalize(), "packages": {}}
            )
            if package in row["packages"] or row["severity"] != item["severity"].capitalize():
                raise ValueError("Ambiguous Azure MCP advisory")
            row["packages"][package] = patches
    return result


def direct_target(installed: str, patches: list[str | None]) -> str | None:
    """Require a compatible advertised fix for the executable itself."""
    fixes = []
    for value in patches:
        if value is None:
            continue
        try:
            if compatible(installed, value):
                fixes.append(value)
        except ValueError:
            continue
    return min(fixes, key=version, default=None)


def acquire(root: Path, directory: Path) -> dict[str, Any]:
    """Keep the index and embedded manifests for offline replay without retaining executables."""
    directory.mkdir(parents=True, exist_ok=False)
    before = pin((root / MANIFEST).read_bytes())
    raw = download(INDEX, LIMIT)
    (directory / "index.json").write_bytes(raw)
    after = select(decode(raw), before)
    client = GitHub()
    queries = {
        advisory_query(package, value)
        for package in ADVISORY_PACKAGES
        for value in (before["version"], after["version"])
    }
    feed = directory / "advisories.json"
    write(feed, {query: decode(client.request(query)) for query in sorted(queries)})
    records = {}
    for manifest in (before, after):
        value = manifest["version"]
        if value in records:
            continue
        deps, binary = inspect_archive(manifest)
        (directory / f"{value}.json").write_bytes(deps)
        records[value] = {"binary": binary, "deps": hashlib.sha256(deps).hexdigest()}
    write(
        directory / "receipt.json",
        {
            "fetchedAt": now(),
            "before": before,
            "index": hashlib.sha256(raw).hexdigest(),
            "advisories": digest(feed),
            "records": records,
        },
    )
    return load(root, directory)


def load(root: Path, directory: Path) -> dict[str, Any]:
    """Recompute the selected pin and package versions from the retained evidence."""
    if directory.is_symlink() or (directory / "receipt.json").is_symlink():
        raise ValueError("Azure MCP evidence symlinks are not supported")
    receipt = read(directory / "receipt.json")
    before = pin((root / MANIFEST).read_bytes())
    if receipt["before"] != before or not timedelta(0) <= timestamp(now()) - timestamp(
        receipt["fetchedAt"]
    ) < timedelta(hours=48):
        raise ValueError("Stale Azure MCP evidence or changed pin")

    def checked(name: str, digest: str) -> Any:
        path = directory / f"{name}.json"
        if path.is_symlink() or path.stat().st_size > LIMIT:
            raise ValueError("Invalid retained Azure MCP metadata")
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("Azure MCP metadata hash changed")
        return decode(raw)

    after = select(checked("index", receipt["index"]), before)
    if set(receipt["records"]) != {before["version"], after["version"]}:
        raise ValueError("Unexpected Azure MCP evidence")
    packages = {}
    for value, record in receipt["records"].items():
        deps = checked(value, record["deps"])
        target = deps["targets"][deps["runtimeTarget"]["name"]]
        libraries = deps["libraries"]
        project = f"azmcp/{value}"
        if (
            [key for key in target if key.startswith("azmcp/")] != [project]
            or libraries[project]["type"] != "project"
            or not re.fullmatch("[0-9a-f]{64}", record["binary"])
        ):
            raise ValueError("Azure MCP archive identifies another executable")
        versions = {}
        for key in target:
            if libraries[key]["type"] == "package":
                name, installed = key.split("/")
                if name in versions:
                    raise ValueError("Ambiguous Azure MCP dependency")
                versions[name] = installed
        packages[value] = versions
    feed = checked("advisories", receipt["advisories"])
    return {
        "receipt": receipt,
        "after": after,
        "packages": packages,
        "advisories": {value: advisories(feed, value) for value in packages},
    }


def owner(sbom: dict[str, Any], component: dict[str, Any] | None = None) -> str | None:
    """Require a unique project and, for dependencies, a package at the same executable."""

    def unique(name: str, kind: str) -> dict[str, Any] | None:
        items = [a for a in sbom["artifacts"] if a["type"] == "dotnet" and a["name"] == name]
        if len(items) != 1:
            return None
        item = items[0]
        if (
            locations(item) != [BINARY]
            or item.get("purl") != f"pkg:nuget/{name}@{item['version']}"
            or item.get("metadata", {}).get("type") != kind
        ):
            return None
        return item

    project = unique("azmcp", "project")
    if not project:
        return None
    if component is not None:
        expected = project if component["name"] == "azmcp" else unique(component["name"], "package")
        if component != expected:
            return None
    return project["version"]


def direct_findings(
    evidence: dict[str, Any], published: str, image_id: str
) -> list[dict[str, Any]]:
    """Identify source advisories even when the image scanner has no npm inventory."""
    before = evidence["receipt"]["before"]["version"]
    rows = []
    for identifier, item in evidence["advisories"][before].items():
        packages = item["packages"]
        targets = [direct_target(before, patches) for patches in packages.values()]
        fixes = sorted({target for target in targets if target}, key=version)
        target = fixes[-1] if None not in targets else None
        rows.append(
            {
                "profile": PROFILE,
                "imageId": image_id if before == published else None,
                "id": identifier,
                "severity": item["severity"],
                "component": "azmcp",
                "type": "dotnet",
                "installed": before,
                "guestPaths": [BINARY],
                "owner": "azmcp",
                "publishedOwner": published,
                "advisoryPackages": sorted(packages),
                "fix": {"state": "fixed" if target else "unknown", "versions": fixes},
                "target": target,
                "status": "no-compatible-owner-fix",
            }
        )
    return rows


def plan(rows: list[dict[str, Any]], evidence: dict[str, Any]) -> dict[str, Any] | None:
    """Choose one owner for all findings, without losing fixes already present in source."""
    receipt = evidence["receipt"]
    before, after = receipt["before"]["version"], evidence["after"]["version"]

    direct = evidence["advisories"]

    def exposures(value: str) -> set[tuple[str, str, str]]:
        return {
            (identifier, item["severity"], package)
            for identifier, item in direct[value].items()
            for package in item["packages"]
        }

    def covers(value: str, row: dict[str, Any]) -> bool:
        if row["component"] == "azmcp":
            return bool(
                row["target"]
                and version(value) >= version(row["target"])
                and row["id"] not in direct[value]
            )
        bundled = evidence["packages"][value].get(row["component"])
        if not bundled or bundled.startswith("v"):
            return False
        try:
            actual = semver(bundled)
        except ValueError:
            return False
        fixed = semver(row["target"])
        return actual[:2] == fixed[:2] and actual >= fixed

    def coverage(value: str) -> set[int]:
        return {i for i, row in enumerate(rows) if covers(value, row)}

    current, candidate = coverage(before), coverage(after)
    introduced = exposures(after) - exposures(before)
    selected, covered = (
        (after, candidate) if candidate > current and not introduced else (before, current)
    )
    for i, row in enumerate(rows):
        if version(row["publishedOwner"]) > version(before):
            raise ValueError("Published Azure MCP is newer than the checkout")
        row["ownerVersion"] = selected
        row["checkedOwner"] = after
        project = row["component"] == "azmcp"
        row["checkedDependency"] = (
            after if project else evidence["packages"][after].get(row["component"])
        )
        if i not in covered:
            row["status"] = "no-compatible-owner-fix"
            continue
        row["binarySha256"] = receipt["records"][selected]["binary"]
        row["bundledVersion"] = (
            selected if project else evidence["packages"][selected][row["component"]]
        )
        if i in current:
            row["status"] = "source-pin-sufficient"
        else:
            row.update(status="update", path=MANIFEST)
    if selected == before:
        return None
    return {
        "path": MANIFEST,
        "component": "azmcp",
        "type": "npm",
        "before": before,
        "after": after,
        "sha512": evidence["after"]["sha512"],
    }


def verify_project(sbom: dict[str, Any], value: str, binary: str) -> None:
    """Bind the SBOM project to the exact executable in the inspected archive."""
    hashes = [
        digest["value"]
        for item in sbom.get("files", [])
        if item["location"]["path"] == BINARY
        for digest in item["digests"]
        if digest["algorithm"] == "sha256"
    ]
    if owner(sbom) != value or hashes != [binary]:
        raise ValueError("Rebuilt Azure MCP inventory differs from the verified bundle")


def verify(sbom: dict[str, Any], row: dict[str, Any]) -> None:
    """Check the selected project and any targeted dependency in its bundle."""
    verify_project(sbom, row["ownerVersion"], row["binarySha256"])
    if row["component"] == "azmcp":
        return
    artifacts = [
        item
        for item in sbom["artifacts"]
        if item["type"] == "dotnet" and item["name"] == row["component"]
    ]
    if (
        len(artifacts) != 1
        or owner(sbom, artifacts[0]) != row["ownerVersion"]
        or artifacts[0]["version"] != row["bundledVersion"]
    ):
        raise ValueError("Rebuilt Azure MCP inventory differs from the verified bundle")


def proposal(root: Path, update: dict[str, Any]) -> bytes:
    """Render the complete build pin without accepting a URL from a finding."""
    before = pin((root / MANIFEST).read_bytes())
    after = update["after"]
    if (
        update["path"] != MANIFEST
        or update["component"] != "azmcp"
        or before["version"] != update["before"]
        or not compatible(update["before"], after)
    ):
        raise ValueError("Unsafe Azure MCP proposal")
    candidate = {"version": after, "url": f"{ARCHIVE}{after}.tgz", "sha512": update["sha512"]}
    raw = (json.dumps(candidate, indent=2) + "\n").encode()
    pin(raw)
    return raw
