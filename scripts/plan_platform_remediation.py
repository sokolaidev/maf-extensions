"""Map platform and bundled-runtime findings to bounded build inputs or rebuild checks."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

import azmcp_remediation as azmcp
import image_sqlite
import playwright_remediation as bundled
import vendor_fix_evidence
from bicep_source import policy
from container_image_inputs import ANTIVIRUS_PYTHON_TAG, build_inputs, inventory
from image_profile_inputs import RUNTIME_RECIPES
from image_scan_policy import BICEP_ROUTES
from plan_go_remediation import digest, evidence, locations, semver
from select_image_security import PROFILES

BICEP = "images/bicep-sandbox"
NUGET = f"{BICEP}/dependencies.csproj"
APK_VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:\.(0|[1-9][0-9]*))?-r(0|[1-9][0-9]*)")


def inputs(root: Path) -> dict[str, str]:
    """Bind inherited recipes and compatibility policy as well as editable manifests."""
    paths = [*build_inputs(root), root / "scripts/image_scan_policy.py", root / bundled.MANIFEST]
    result = {}
    for path in paths:
        if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
            raise ValueError("Build input escapes the checkout")
        result[path.relative_to(root).as_posix()] = digest(path)
    return result


def version(value: str, kind: str) -> tuple[int, ...]:
    """Keep automatic updates on the declared major/minor compatibility line."""
    if kind == "dotnet":
        if isinstance(value, str) and value.startswith("v"):
            raise ValueError("Unsupported NuGet version")
        return semver(value)
    match = APK_VERSION.fullmatch(value)
    if match is None:
        raise ValueError("Unsupported APK version")
    return tuple(int(part or "0") for part in match.groups())


def target(installed: str, kind: str, fix: dict[str, Any]) -> str | None:
    """Choose a stable advertised fix within the installed compatibility family."""
    current = version(installed, kind)
    candidates = []
    if fix.get("state") != "fixed":
        return None
    for value in fix.get("versions") or []:
        try:
            parsed = version(value, kind)
        except (ValueError, TypeError):
            continue
        if parsed[:2] == current[:2] and parsed > current:
            candidates.append((parsed, value))
    return max(candidates)[1] if candidates else None


def apk_inventory(component: dict[str, Any]) -> bool:
    """Accept the APK database paths used before and after usr-merge."""
    paths = locations(component)
    return bool(paths) and set(paths) <= {"/lib/apk/db/installed", "/usr/lib/apk/db/installed"}


WOLFI_PYTHON = {"python-3.14", "python-3.14-base", "python-3.14-runtime"}
PROFILE_ONLY = {
    "codeact-tools": {*WOLFI_PYTHON, "sqlite-libs", "sqlite", "jq", "libjq1", "oniguruma"},
    "shell": {"gmp", "numactl", "dash"},
}


def retired_apk(profile: str, name: str) -> bool:
    """Retained scans can name an APK the new image no longer installs."""
    return (
        (profile in image_sqlite.UTILITIES and name == "util-linux-misc")
        or (profile in image_sqlite.PYTHON and name in WOLFI_PYTHON)
        or (profile in image_sqlite.EXCLUDED and name in {"sqlite", "sqlite-libs"})
        or (profile == "shell" and name == "util-linux")
    )


def runtime_base(root: Path, profile: str) -> str | None:
    """Resolve only the reviewed Wolfi or Alpine runtime recipe."""
    name = RUNTIME_RECIPES.get(profile)
    if name is None:
        return None
    references = {
        ref
        for ref in inventory(root / name)
        if ref.startswith(("cgr.dev/chainguard/wolfi-base:latest@", "alpine:3.24@"))
        or (
            profile == "antivirus"
            and re.fullmatch(rf"python:{ANTIVIRUS_PYTHON_TAG}", ref.partition("@")[0])
        )
    }
    # The Alpine packager never supplies runtime libraries.
    for reference in tuple(references):
        if (
            reference.startswith("alpine:")
            and f"FROM {reference} AS packager"
            in (root / name).read_text(encoding="utf-8").splitlines()
        ):
            references.remove(reference)
    return next(iter(references)) if len(references) == 1 else None


def acquire_plan(root: Path, directories: list[Path]) -> dict[str, Any]:
    """Acquire vendor feeds alongside the authenticated monitor inputs."""
    if not directories or len({path.parent for path in directories}) != 1:
        raise ValueError("Expected one retained monitoring directory")
    vendor = vendor_fix_evidence.acquire(directories[0].parent.parent / "vendor-security")
    required = bundled.targets(directories)
    owner = (
        bundled.acquire(root, directories[0].parent.parent / "playwright-security", required)
        if required
        else None
    )
    return plan(
        root,
        directories,
        vendor=vendor,
        owner=owner,
        pricing=partial(azmcp.acquire, root, directories[0].parent.parent / "azmcp-security"),
    )


def plan(
    root: Path,
    directories: list[Path],
    *,
    vendor: dict[str, Any] | None = None,
    owner: dict[str, Any] | None = None,
    pricing: Callable[[], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Retain unsupported findings; absence of an edit never establishes a clean image."""
    hashes = inputs(root)
    source = policy(root / BICEP / "source.json")
    findings, records = [], []
    updates: dict[tuple[str, str], dict[str, Any]] = {}
    affected = set()
    pricing_rows = []
    pricing_project = None
    for directory in directories:
        identity, matches, retained = evidence(directory, medium_dotnet_profile=azmcp.PROFILE)
        profile = identity["profile"]
        if profile not in PROFILES:
            raise ValueError("Unknown platform remediation profile")
        records.append({**identity, "files": retained})
        pricing_inventory = (
            json.loads((directory / "sbom.syft.json").read_bytes())
            if profile == azmcp.PROFILE
            else None
        )
        if pricing_inventory is not None:
            project = azmcp.owner(pricing_inventory)
            if project:
                if pricing_project is not None:
                    raise ValueError("Ambiguous published Azure MCP project")
                pricing_project = project, identity["imageId"]
        for match in matches:
            component, vulnerability = match["artifact"], match["vulnerability"]
            kind, name = component["type"], component["name"]
            row: dict[str, Any] = {
                "profile": profile,
                "imageId": identity["imageId"],
                "id": vulnerability["id"],
                "severity": vulnerability["severity"],
                "component": name,
                "type": kind,
                "installed": component["version"],
                "guestPaths": locations(component),
                "fix": vulnerability.get("fix") or {},
                "status": "unsupported-component",
            }
            findings.append(row)
            if profile == bundled.PROFILE and kind == "binary" and name == "node":
                mapped, update = bundled.plan(
                    root,
                    json.loads((directory / "sbom.syft.json").read_text(encoding="utf-8")),
                    component,
                    row["fix"],
                    owner,
                )
                row.update(mapped)
                if row["status"] in {"update", "source-pin-sufficient"}:
                    affected.add(profile)
                if update is not None:
                    updates[update["path"], update["component"]] = update
                continue
            if kind not in {"dotnet", "apk"}:
                continue
            if kind == "apk" and retired_apk(profile, name):
                row["status"] = "manual-package-transition"
                continue
            try:
                if profile == azmcp.PROFILE and kind == "dotnet" and name == "azmcp":
                    fix = row["fix"]
                    fixed = (
                        azmcp.direct_target(component["version"], fix.get("versions") or [])
                        if fix.get("state") == "fixed"
                        else None
                    )
                else:
                    fixed = target(component["version"], kind, row["fix"])
                if kind == "apk" and vendor is not None:
                    declarations = vendor_fix_evidence.fixes(vendor, component, row["id"])
                    vendor_target = target(
                        component["version"],
                        kind,
                        {"state": "fixed", "versions": [d["fixedVersion"] for d in declarations]},
                    )
                    if vendor_target and (
                        fixed is None or version(vendor_target, kind) >= version(fixed, kind)
                    ):
                        fixed = vendor_target
                        row["vendorFix"] = next(
                            d for d in declarations if d["fixedVersion"] == fixed
                        )
            except (ValueError, TypeError):
                row["status"] = "unsupported-version"
                continue
            if fixed is None:
                row["status"] = "no-compatible-fix"
                continue
            row["target"] = fixed
            if kind == "dotnet" and pricing_inventory is not None:
                published = azmcp.owner(pricing_inventory, component)
                if published is None:
                    row["status"] = "unmapped-azmcp-component"
                else:
                    row.update(
                        owner="azmcp", publishedOwner=published, status="no-compatible-owner-fix"
                    )
                    pricing_rows.append(row)
                continue
            if kind == "dotnet":
                if (
                    profile not in BICEP_ROUTES
                    or name not in source["packages"]
                    or not row["guestPaths"]
                    or any(path != "/usr/local/bin/bicep" for path in row["guestPaths"])
                ):
                    row["status"] = "unmapped-bicep-component"
                    continue
                row["publishedRoute"] = identity.get("bicepRoute", "upstream")
                row["route"] = BICEP_ROUTES[profile]
                if row["route"] != "source":
                    row["status"] = "upstream-binary-upgrade-required"
                    continue
                previous = source["packages"][name]
                if version(previous, kind)[:2] != version(fixed, kind)[:2]:
                    row["status"] = "incompatible-source-policy"
                    continue
                path = NUGET
                affected.update(BICEP_ROUTES)
            else:
                base = runtime_base(root, profile)
                if base is None or not re.fullmatch(r"[a-z0-9][a-z0-9+_.-]*", name):
                    row["status"] = "unsupported-vendor"
                    continue
                vendor_name = "wolfi" if base.startswith("cgr.dev/") else "alpine"
                if not vendor_fix_evidence.matches_apk_purl(
                    component, vendor_name
                ) or not apk_inventory(component):
                    row["status"] = "unmapped-vendor-package"
                    continue
                row["base"] = base
                reduced = image_sqlite.REDUCED_APKS.get(name)
                if reduced:
                    if (
                        vendor_name != "wolfi"
                        or profile not in reduced.profiles
                        or vendor_fix_evidence.source_package(component) != reduced.origin
                    ):
                        row["status"] = "unmapped-vendor-package"
                        continue
                    name = row["vendorPackage"] = reduced.vendor_package
                path = RUNTIME_RECIPES[profile]
                if reduced and profile == "bicep-docker-sbx":
                    path = "images/sbx-template/Dockerfile"
                text = (root / path).read_text(encoding="utf-8")
                pins = set(re.findall(rf"(?<![\w/-]){re.escape(name)}=([^\s\\;]+)", text))
                if len(pins) > 1:
                    row["status"] = "ambiguous-package-pin"
                    continue
                previous = next(iter(pins)) if pins else None
                if reduced and name == "util-linux-misc":
                    # The exact APK, source archive and notices must move together.
                    if (
                        previous is None
                        or not APK_VERSION.fullmatch(previous)
                        or version(previous, kind)[:2] != version(fixed, kind)[:2]
                        or version(previous, kind) < version(fixed, kind)
                    ):
                        row["status"] = "manual-source-update"
                        continue
                    row.update(status="source-pin-sufficient", target=previous, profiles=[profile])
                    affected.add(profile)
                    continue
                # The Sandboxes layer can install APKs absent from its parent recipe.
                row["profiles"] = sorted(
                    item
                    for item, recipe in RUNTIME_RECIPES.items()
                    if recipe == path
                    and (not reduced or item in reduced.profiles)
                    and (item == profile or name not in PROFILE_ONLY.get(profile, set()))
                    and (profile != "bicep-docker-sbx" or previous is not None or item == profile)
                )
                if previous is None:
                    if "apk upgrade --no-cache" not in text:
                        row["status"] = "unsupported-rebuild-recipe"
                        continue
                    row["status"] = "rebuild-required"
                    affected.update(row["profiles"])
                    continue
                try:
                    compatible = version(previous, kind)[:2] == version(fixed, kind)[:2]
                except ValueError:
                    compatible = False
                if not compatible:
                    row["status"] = "incompatible-package-pin"
                    continue
                affected.update(row["profiles"])
            if version(previous, kind) >= version(fixed, kind):
                row["status"] = "source-pin-sufficient"
                row["target"] = previous
                continue
            row["status"] = "update"
            row["path"] = path
            key = path, name
            update = {
                "path": path,
                "component": name,
                "type": kind,
                "before": previous,
                "after": fixed,
            }
            if key not in updates or version(fixed, kind) > version(updates[key]["after"], kind):
                updates[key] = update

    pricing_evidence = None
    if pricing_project and pricing:
        pricing_evidence = pricing()
        direct = azmcp.direct_findings(pricing_evidence, *pricing_project)
        findings.extend(direct)
        pricing_rows.extend(direct)
        update = azmcp.plan(pricing_rows, pricing_evidence)
        if update is not None:
            updates[azmcp.MANIFEST, "azmcp"] = update
        if any(row["status"] in {"update", "source-pin-sufficient"} for row in pricing_rows):
            affected.add(azmcp.PROFILE)

    owner_update = updates.get((bundled.MANIFEST, "playwright"))
    if owner_update is not None:
        for row in findings:
            if row.get("owner") == "playwright":
                row["ownerVersion"] = owner_update["after"]

    def stable(value: dict[str, Any]) -> str:
        return json.dumps(value, sort_keys=True)

    return {
        "schemaVersion": 1,
        "kind": "platform",
        "inputs": hashes,
        "evidence": sorted({stable(row): row for row in records}.values(), key=stable),
        "findings": sorted({stable(row): row for row in findings}.values(), key=stable),
        "updates": [updates[key] for key in sorted(updates)],
        "affectedProfiles": sorted(affected),
        **({"vendorEvidence": vendor["receipt"]} if vendor is not None else {}),
        **({"bundledEvidence": owner["receipt"]} if owner is not None else {}),
        **({"azmcpEvidence": pricing_evidence["receipt"]} if pricing_evidence else {}),
    }


def proposal(root: Path, expected: dict[str, Any]) -> dict[str, bytes]:
    """Render only exact package version replacements, preserving every other byte."""
    if inputs(root) != expected["inputs"]:
        raise ValueError("Platform remediation inputs changed")
    files: dict[str, bytes] = {}
    for update in expected["updates"]:
        path, name, before, after = (
            update[key] for key in ("path", "component", "before", "after")
        )
        kind = update["type"]
        if kind == "npm":
            files[azmcp.MANIFEST] = azmcp.proposal(root, update)
            continue
        if kind == "python":
            files.update(bundled.proposal(root, update))
            continue
        old, new = version(before, kind), version(after, kind)
        if new[:2] != old[:2] or new <= old:
            raise ValueError("Unsafe platform package update")
        raw = files[path] if path in files else (root / path).read_bytes()
        if kind == "dotnet" and path == NUGET:
            old_bytes = f'Include="{name}" Version="{before}"'.encode()
            new_bytes = f'Include="{name}" Version="{after}"'.encode()
            if raw.count(old_bytes) != 1:
                raise ValueError("Expected one build-consumed NuGet pin")
        elif kind == "apk" and path in RUNTIME_RECIPES.values():
            old_bytes, new_bytes = f"{name}={before}".encode(), f"{name}={after}".encode()
            pattern = rb"(?<![\w/-])" + re.escape(old_bytes) + rb"(?=[\s\\]|$)"
            replaced, count = re.subn(pattern, lambda _: new_bytes, raw)
            if not count:
                raise ValueError("Expected a build-consumed APK pin")
            files[path] = replaced
            continue
        else:
            raise ValueError("Unsupported platform proposal path")
        files[path] = raw.replace(old_bytes, new_bytes)
    return files


def package_pins(path: str, raw: bytes) -> dict[str, tuple[int, ...]]:
    """Read the exact pin forms rendered by platform proposals and APK floor checks."""
    text = raw.decode()
    if path == azmcp.MANIFEST:
        return {"azmcp": azmcp.version(azmcp.pin(raw)["version"])}
    if path == NUGET:
        return {
            name: version(value, "dotnet")
            for name, value in re.findall(r'Include="([^"]+)" Version="([^"]+)"', text)
        }
    if path in {bundled.MANIFEST, bundled.LOCK}:
        pins = re.findall(r"(?m)^playwright==(\S+)", text)
        if len(pins) != 1:
            raise ValueError("Expected one Playwright pin")
        return {"playwright": bundled.version(pins[0])}
    result = {}
    if path in RUNTIME_RECIPES.values():
        pattern = r"(?<![\w.+/-])([a-z0-9][a-z0-9+_.-]*)(>=|=)([0-9.]+-r[0-9]+)(?=['\s\\]|$)"
        for name, operator, value in re.findall(pattern, text):
            key = name + operator
            parsed = version(value, "apk")
            if result.setdefault(key, parsed) != parsed:
                raise ValueError("Ambiguous platform package pin")
    return result


def file_hashes(files: dict[str, bytes]) -> dict[str, str]:
    """Bind qualification and bot ownership to the exact proposed bytes."""
    return {name: hashlib.sha256(raw).hexdigest() for name, raw in files.items()}


def apk_floor(raw: bytes, base: str, name: str, target: str) -> bytes | None:
    """Constrain the package at the upgrade in its unique vendor runtime stage."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9+_.-]*", name) or not APK_VERSION.fullmatch(target):
        raise ValueError("Invalid APK floor")
    stages = re.split(rb"(?m)(?=^FROM )", raw)
    candidates = [
        i
        for i, stage in enumerate(stages)
        if stage.splitlines() and stage.splitlines()[0].split()[:2] == [b"FROM", base.encode()]
    ]
    if len(candidates) != 1:
        return None
    index = candidates[0]
    stage = stages[index]
    upgrades = list(re.finditer(rb"(?m)^RUN apk upgrade --no-cache(?=\s|$)", stage))
    if len(upgrades) != 1:
        return None
    offset = upgrades[0].end()
    add = re.match(rb"(?:[ \t]|\\\r?\n)*&&[ \t]+apk add --no-cache(?=\s|$)", stage[offset:])
    insertion = offset + (add.end() if add else 0)
    package = re.escape(name.encode())
    constraints = list(re.finditer(rb"(?<![\w.+/-])" + package + rb"(?=[<>=~])", stage))
    floor = f"'{name}>={target}'".encode()
    if constraints:
        if len(constraints) != 1:
            return None
        args = re.match(rb"(?:\\\r?\n|[^\r\n&|;#\\])*", stage[insertion:])
        if not add or not args:
            return None
        old = re.search(rb"(?<!\S)'" + package + rb">=([0-9.]+-r[0-9]+)'(?=\s|$)", args[0])
        if not old or not APK_VERSION.fullmatch(old[1].decode()):
            return None
        previous = version(old[1].decode(), "apk")
        requested = version(target, "apk")
        if previous[:2] != requested[:2] or previous >= requested:
            return None
        stages[index] = stage[: insertion + old.start()] + floor + stage[insertion + old.end() :]
    else:
        command = b" " if add else b" && apk add --no-cache "
        stages[index] = stage[:insertion] + command + floor + stage[insertion:]
    return b"".join(stages)
