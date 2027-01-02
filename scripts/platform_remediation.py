"""Qualify Bicep and vendor-package fixes without changing published-image recovery state."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import tempfile
from collections import Counter
from collections.abc import Callable
from functools import cache, partial
from itertools import groupby
from pathlib import Path
from typing import Any, NamedTuple

import azmcp_remediation as azmcp
import image_sqlite
import playwright_remediation as bundled
import replacement_image_request as replacement
import vendor_fix_evidence
from bicep_source import policy
from bicep_source import verify_inventory as verify_bicep_inventory
from check_container_release_image import check
from consumer_qualification import validate_runtime
from container_release import REPOSITORY, ROOT, read, scan_result, write
from container_release_history import GitHub, History, HistoryAdvanced, positive_id
from image_dependency_selection import affected_dependencies
from image_release_needed import git
from image_remediation import acquisition_summary, outputs, remaining, verify_engine
from image_remediation_evidence import (
    EvidenceChanging,
    current,
    deferred,
    require_image_scope,
)
from image_remediation_evidence import acquire_with_retry as acquire
from image_remediation_pr import BotGitHub, competing_source_pulls, publish
from image_scan_policy import BICEP_ROUTES, evidence_route, scan_route
from image_security_evidence import PROVIDER_MANIFESTS, record, verify_inventory, verify_providers
from plan_go_remediation import CONTEXT, RECIPE, digest, locations
from plan_platform_remediation import (
    APK_VERSION,
    BICEP,
    RUNTIME_RECIPES,
    acquire_plan,
    apk_floor,
    apk_inventory,
    file_hashes,
    inputs,
    plan,
    proposal,
    runtime_base,
    version,
)
from prepare_container_release import assess
from select_image_security import PROFILES, SELECTION_TOOLING, changed_profiles, metadata_only

ACTIONABLE = {"update", "source-pin-sufficient", "rebuild-required"}


class PlatformGitHub(BotGitHub):
    """Keep platform proposals separate from the existing coordinated Go fix."""

    branch = "bot/platform-image-remediation"
    title = "build: remediate image dependencies with verified security fixes"

    def __init__(self, paths: set[str]) -> None:
        super().__init__()
        self.paths = paths

    def request(self, endpoint: str, **kwargs: Any) -> bytes:
        """Repeat competing-PR discovery immediately before branch and PR writes."""
        if kwargs.get("method", "GET") != "GET" and (endpoint == "graphql" or "/pulls" in endpoint):
            conflicts = competing_pulls(self, self.paths)
            if conflicts:
                raise EvidenceChanging(f"Competing source PR appeared before delivery: {conflicts}")
        return super().request(endpoint, **kwargs)


def competing_pulls(client: GitHub, paths: set[str]) -> list[int]:
    """Defer to existing source proposals, including Dependabot's native manifest updates."""
    return competing_source_pulls(client, getattr(client, "branch", PlatformGitHub.branch), paths)


def refresh_plan(result: dict[str, Any], profile: str) -> dict[str, Any]:
    """A targeted retry can qualify a replacement only for its own published image."""
    if not profile:
        return result
    if profile not in RUNTIME_RECIPES or {item["profile"] for item in result["evidence"]} != {
        profile
    }:
        raise ValueError("Replacement refresh requires evidence for exactly its published image")
    return result | {
        "refreshProfile": profile,
        "affectedProfiles": [profile] if profile in result["affectedProfiles"] else [],
    }


def validate(
    root: Path, work: Path, *, baselines: Path | None = None
) -> tuple[dict[str, Any], dict[str, bytes]]:
    """Recompute every edit from retained evidence before consuming a proposal."""
    receipt = read(work / "receipt.json")
    if "rehearsalFixture" in receipt:
        raise ValueError("Historical evidence requires the isolated rehearsal entry point")
    if git(root, "rev-parse", "HEAD").strip() != receipt["source"]:
        raise ValueError("Platform qualification source changed")
    expected = read(work / "plan.json")
    require_image_scope(receipt, expected["affectedProfiles"])
    directories = [work / "evidence" / name for name in receipt["directories"]]
    vendor = (
        vendor_fix_evidence.load(work / "vendor-security") if "vendorEvidence" in expected else None
    )
    owner = (
        bundled.load(work / "playwright-security", bundled.pin(root), bundled.targets(directories))
        if "bundledEvidence" in expected
        else None
    )
    computed = plan(
        root,
        directories,
        vendor=vendor,
        owner=owner,
        pricing=partial(azmcp.load, root, work / "azmcp-security"),
    )
    if refresh_plan(computed, os.environ.get("PLATFORM_REFRESH_PROFILE", "")) != expected:
        raise ValueError("Platform plan differs from retained monitoring and source")
    files = proposal(root, expected)
    if baselines is not None and not expected.get("refreshProfile"):
        qualify_apk_floors(root, work, baselines, expected, files)
    return expected, files


def read_scan(
    directory: Path,
    source: str,
    plan_hash: str,
    profile: str,
    variant: str,
    inputs_hashes: dict[str, str],
) -> tuple[str, dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Bind the runtime inventory and assessment to the planned build."""
    identity = read(directory / "qualification.json")
    if identity != {
        "schemaVersion": 1,
        "source": source,
        "profile": profile,
        "variant": variant,
        "route": scan_route(profile, "policy"),
        "plan": plan_hash,
        "inputs": inputs_hashes,
    }:
        raise ValueError("Platform result identifies another source, route or proposal")
    built = read(directory / "build.json")
    image = built["local_image_id"]
    if built["source_commit"] != source or built["profile"] != profile:
        raise ValueError("Platform build identity differs")
    sbom, report, assessment = (
        read(directory / name) for name in ("sbom.syft.json", "grype.json", "assessment.json")
    )
    verify_inventory(sbom, image)
    if scan_result(report, image, assessment["assessedAt"], sbom=sbom) != assessment:
        raise ValueError("Platform assessment differs from its scan bytes")
    return image, sbom, report, assessment


def qualify_apk_floors(
    root: Path, work: Path, baselines: Path, expected: dict[str, Any], files: dict[str, bytes]
) -> None:
    """Derive candidate edits from persistent findings in the ordinary runtime build."""

    @cache
    def baseline(profile: str) -> tuple[set[str], dict[tuple[str, str], list[dict[str, Any]]]]:
        directory = baselines / f"baseline-{profile}"
        _, sbom, report, _ = read_scan(
            directory,
            read(work / "receipt.json")["source"],
            digest(work / "plan.json"),
            profile,
            "baseline",
            expected["inputs"],
        )
        base = runtime_base(root, profile)
        vendor = "wolfi" if base and base.startswith("cgr.dev/") else "alpine"
        artifacts = {
            a["id"]: a
            for a in sbom["artifacts"]
            if a["type"] == "apk"
            and apk_inventory(a)
            and vendor_fix_evidence.matches_apk_purl(a, vendor)
        }
        result: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for match in [*report["matches"], *report.get("ignoredMatches", [])]:
            component = match["artifact"]
            actual = artifacts.get(component["id"])
            if (
                actual
                and all(
                    actual.get(k) == component.get(k) for k in ("name", "version", "type", "purl")
                )
                and apk_inventory(component)
            ):
                result.setdefault((match["vulnerability"]["id"], actual["name"]), []).append(actual)
        return {a["name"] for a in artifacts.values()}, result

    floors: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in expected["findings"]:
        # A runtime floor for a build-stage package would put SQLite back in the image.
        if row["status"] != "rebuild-required" or "vendorPackage" in row:
            continue
        profile, name = row["profile"], row["component"]
        path = RUNTIME_RECIPES[profile]
        owners = {p for p, recipe in RUNTIME_RECIPES.items() if recipe == path}
        if owners != set(row["profiles"]) or not owners <= set(expected["affectedProfiles"]):
            continue
        target = version(row["target"], "apk")
        for item in baseline(profile)[1].get((row["id"], name), []):
            if not APK_VERSION.fullmatch(item["version"]) or (
                row.get("vendorFix")
                and vendor_fix_evidence.source_package(item) != row["vendorFix"]["sourcePackage"]
            ):
                continue
            current_version = version(item["version"], "apk")
            if current_version[:2] == target[:2] and current_version < target:
                floors.setdefault((path, name), []).append(row)
                break
    for (path, name), rows in sorted(floors.items()):
        highest = max(rows, key=lambda row: version(row["target"], "apk"))
        if not all(name in baseline(owner)[0] for owner in highest["profiles"]):
            continue
        raw = files[path] if path in files else (root / path).read_bytes()
        edited = apk_floor(raw, highest["base"], name, highest["target"])
        if edited is not None:
            files[path] = edited
            for row in rows:
                row.update(status="update", path=path, apkFloor=highest["target"])


def apply(root: Path, files: dict[str, bytes]) -> None:
    """Write the already-validated proposal."""
    for name, raw in files.items():
        (root / name).write_bytes(raw)


def applies(row: dict[str, Any], profile: str) -> bool:
    """A shared input's targeted finding remains in scope for each inherited image."""
    return (
        row["profile"] == profile
        or (row["type"] == "dotnet" and row["profile"] in BICEP_ROUTES and profile in BICEP_ROUTES)
        or (row["type"] == "apk" and profile in row.get("profiles", []))
    )


class VendorRequest(NamedTuple):
    """A literal APK pin or the minimum compatible fix for an unpinned package."""

    base: str
    component: str
    target: str
    exact: bool

    def constraint(self) -> str:
        if self.exact:
            return f"{self.component}={self.target}"
        major, minor, *_ = version(self.target, "apk")
        return f"{self.component}~{major}.{minor}"

    def installed(self, stdout: str, stderr: str) -> str:
        """Validate one exact install receipt against the pin or advisory minimum."""
        prefix = f"verified:{self.component}="
        matches = [line[len(prefix) :] for line in stdout.splitlines() if line.startswith(prefix)]
        if len(matches) == 1 and APK_VERSION.fullmatch(matches[0]):
            actual, minimum = version(matches[0], "apk"), version(self.target, "apk")
            if matches[0] == self.target or (
                not self.exact and actual[:2] == minimum[:2] and actual >= minimum
            ):
                return matches[0]
        raise ValueError(
            f"Vendor package probe did not install the requested version {self.component}={self.target} "
            f"from {self.base}; stdout={stdout[-4000:]!r}; stderr={stderr[-4000:]!r}"
        )


def vendor_requests(expected: dict[str, Any], profile: str) -> list[VendorRequest]:
    """One highest compatible package version must satisfy every targeted finding."""
    selected: dict[tuple[str, str], VendorRequest] = {}
    for row in expected["findings"]:
        if not applies(row, profile) or row["type"] != "apk" or row["status"] not in ACTIONABLE:
            continue
        key = row["base"], row.get("vendorPackage", row["component"])
        exact = row["status"] != "rebuild-required" and "apkFloor" not in row
        request = VendorRequest(*key, row["target"], exact)
        if key not in selected or version(request.target, "apk") > version(
            selected[key].target, "apk"
        ):
            selected[key] = request
    return sorted(selected.values())


def vendor_checks(expected: dict[str, Any], profile: str) -> list[dict[str, str]]:
    """Require signed repository packages on the recipe's pinned vendor image."""
    reports = []
    # Split packages can require the same revision of their siblings.
    for base, group in groupby(vendor_requests(expected, profile), key=lambda r: r.base):
        requests = list(group)
        result = subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "--platform",
                "linux/amd64",
                "--pull",
                "always",
                base,
                "sh",
                "-ec",
                (
                    'apk add --no-cache --upgrade "$@"; '
                    "for spec do name=${spec%%[~=]*}; "
                    'pkg=$(apk info -v -e "$name"); installed=${pkg#"$name-"}; '
                    'apk info -e "$name=$installed" >/dev/null; '
                    'printf "verified:%s=%s\\n" "$name" "$installed"; done'
                ),
                "vendor-package",
                *(request.constraint() for request in requests),
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=600,
        )
        reports.extend(
            {
                "base": base,
                "component": request.component,
                "target": request.target,
                "version": request.installed(result.stdout, result.stderr),
                "stdout": result.stdout,
                "stderr": result.stderr,
            }
            for request in requests
        )
    return reports


def scan(
    root: Path,
    work: Path,
    profile: str,
    variant: str,
    output: Path,
    *,
    validator: Callable[[Path, Path], tuple[dict[str, Any], dict[str, bytes]]] = validate,
    baselines: Path | None = None,
) -> None:
    """Build ordinary recipes and retain runtime, vendor and exact-image scan evidence."""
    expected, files = validator(root, work)
    if profile not in expected["affectedProfiles"] or variant not in {"baseline", "candidate"}:
        raise ValueError("Unplanned platform qualification target")
    output.mkdir(parents=True, exist_ok=False)
    if variant == "candidate":
        try:
            write(output / "vendor.json", vendor_checks(expected, profile))
        except subprocess.CalledProcessError as error:
            write(
                output / "vendor-error.json",
                {
                    "outcome": "unavailable",
                    "command": error.cmd,
                    "stdout": error.stdout,
                    "stderr": error.stderr,
                },
            )
            raise
        if baselines is not None and not expected.get("refreshProfile"):
            qualify_apk_floors(root, work, baselines, expected, files)
        apply(root, files)
    route = scan_route(profile, "policy")
    environment = {key: value for key, value in os.environ.items() if key != "MAF_PROVIDER_BUILDS"}
    environment["BICEP_ROUTE"] = route
    if profile == "hyperlight-aks-probe":
        with tempfile.TemporaryDirectory(prefix="maf-platform-hyperlight-") as temporary:
            context = Path(temporary)
            subprocess.run(
                [
                    "uv",
                    "run",
                    "--locked",
                    "python",
                    "scripts/build_hyperlight_aks_image.py",
                    "--output",
                    str(context),
                    "--tag",
                    "maf-image-scan:target",
                ],
                cwd=root,
                env=environment,
                check=True,
                timeout=14400,
            )
            (output / "hyperlight-build-inputs.json").write_bytes(
                (context / "build-inputs.json").read_bytes()
            )
    else:
        subprocess.run(
            ["bash", "scripts/build_scan_image.sh", profile],
            cwd=root,
            env=environment,
            check=True,
            timeout=14400,
        )
    details = json.loads(
        subprocess.check_output(
            ["docker", "image", "inspect", "maf-image-scan:target"], text=True, timeout=60
        )
    )
    source = read(work / "receipt.json")["source"]
    built = record(details, source, profile)
    write(output / "build.json", built)
    image = built["local_image_id"]
    write(output / "runtime.json", check(profile, image, output))
    assess(output, image, require_clean=False)
    write(
        output / "qualification.json",
        {
            "schemaVersion": 1,
            "source": source,
            "profile": profile,
            "variant": variant,
            "route": route,
            "plan": digest(work / "plan.json"),
            "inputs": inputs(root),
        },
    )


def verify_packages(expected: dict[str, Any], sbom: dict[str, Any], profile: str) -> None:
    """A scanner's silence is insufficient when a targeted package disappeared from inventory."""
    for row in expected["findings"]:
        if not applies(row, profile) or row["status"] not in ACTIONABLE:
            continue
        verify_package(row, sbom)


def verify_package(row: dict[str, Any], sbom: dict[str, Any]) -> None:
    """Require the fixed version at the reviewed component location."""
    if row.get("owner") == "azmcp":
        azmcp.verify(sbom, row)
        return
    if row.get("owner") == "playwright":
        bundled.verify(sbom, row)
        return
    artifacts = [
        item
        for item in sbom["artifacts"]
        if item.get("type") == row["type"] and item.get("name") == row["component"]
    ]
    target = version(row["target"], row["type"])
    versions = [version(item["version"], row["type"]) for item in artifacts]
    if not versions or any(value[:2] != target[:2] or value < target for value in versions):
        raise ValueError("Targeted package fix is absent from the rebuilt inventory")
    if any(
        locations(item) != ["/usr/local/bin/bicep"]
        if row["type"] == "dotnet"
        else not apk_inventory(item)
        for item in artifacts
    ):
        raise ValueError("Targeted package inventory identifies another component location")
    if row["type"] == "apk":
        vendor = "wolfi" if row["base"].startswith("cgr.dev/") else "alpine"
        reduced = image_sqlite.REDUCED_APKS.get(row["component"])
        for item in artifacts:
            if reduced and vendor_fix_evidence.source_package(item) != reduced.origin:
                raise ValueError("Targeted package inventory differs from reduced APK origin")
            if (
                row.get("vendorFix")
                and vendor_fix_evidence.source_package(item) != row["vendorFix"]["sourcePackage"]
            ):
                raise ValueError("Targeted package inventory differs from vendor advisory identity")
            if not vendor_fix_evidence.matches_apk_purl(item, vendor):
                raise ValueError("Targeted package inventory identifies another vendor")


def vendor_resolutions(
    found: list[dict[str, Any]], rows: list[dict[str, Any]], sbom: dict[str, Any]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Account for stale NVD matches only against exact vendor-fixed APK inventory."""
    unresolved, resolved = [], []
    artifacts = {item["id"]: item for item in sbom["artifacts"]}
    if len(artifacts) != len(sbom["artifacts"]):
        raise ValueError("Ambiguous inventory component IDs")
    for match in found:
        component, vulnerability = match["artifact"], match["vulnerability"]
        fix = vulnerability.get("fix") or {}
        actual = artifacts.get(component.get("id"))
        proofs = [
            row
            for row in rows
            if row.get("vendorFix")
            and row["status"] in ACTIONABLE
            and (row["id"], row["component"]) == (vulnerability["id"], component["name"])
        ]
        accepted = None
        for row in proofs:
            proof = row["vendorFix"]
            vendor = vendor_fix_evidence.SOURCES[proof["feed"]][0]
            if (
                vulnerability.get("namespace") != "nvd:cpe"
                or fix.get("versions")
                or fix.get("state") not in (None, "", "unknown", "not-fixed")
                or actual is None
                or any(actual.get(key) != component.get(key) for key in ("name", "version", "type"))
                or actual.get("type") != "apk"
                or not apk_inventory(actual)
                or locations(component) != locations(actual)
                or vendor_fix_evidence.source_package(actual) != proof["sourcePackage"]
                or not vendor_fix_evidence.matches_apk_purl(actual, vendor)
            ):
                continue
            try:
                installed, fixed = (
                    version(actual["version"], "apk"),
                    version(proof["fixedVersion"], "apk"),
                )
            except (TypeError, ValueError):
                continue
            if installed[:2] == fixed[:2] and installed >= fixed:
                accepted = {
                    **proof,
                    "component": row["component"],
                    "artifactId": actual["id"],
                    "installed": actual["version"],
                }
                break
        if accepted is None:
            unresolved.append(match)
        else:
            resolved.append(accepted)
    return unresolved, resolved


def rebuild_request(
    published: dict[str, Any],
    rows: list[dict[str, Any]],
    found: list[dict[str, Any]],
    sbom: dict[str, Any],
    assessment: dict[str, Any],
    image: str,
    route: str,
) -> dict[str, Any] | None:
    """Count only published findings whose component fix is present in this unedited rebuild."""
    profile = published["profile"]
    outstanding, _ = vendor_resolutions(found, rows, sbom)
    blocked = {(m["vulnerability"]["id"], m["artifact"]["name"]) for m in outstanding}
    fixes = set()
    for row in rows:
        if (
            row["profile"] != profile
            or row["status"] not in ACTIONABLE
            or row["severity"] not in {"High", "Critical"}
            or (row["id"], row["component"]) in blocked
        ):
            continue
        try:
            verify_package(row, sbom)
        except ValueError:
            # The unedited build can still require a separate source update for this row.
            continue
        fixes.add((row["id"], row["component"], row["severity"]))
    if not fixes:
        return None
    counts = Counter(item["severity"] for item in assessment["findings"])
    return {
        "profile": profile,
        "publishedVersion": published["version"],
        "publishedDigest": published["registryDigest"],
        "bicepRoute": route,
        "fixes": [
            {"id": identifier, "component": name, "severity": severity}
            for identifier, name, severity in sorted(fixes)
        ],
        "imageId": image,
        "residual": {severity: counts[severity] for severity in ("High", "Critical")},
    }


def qualify(
    root: Path,
    work: Path,
    results: Path,
    *,
    validator: Callable[[Path, Path], tuple[dict[str, Any], dict[str, bytes]]] | None = None,
) -> dict[str, Any]:
    """Require complete baseline/candidate evidence for every inherited affected profile."""
    expected, files = (
        validator(root, work) if validator else validate(root, work, baselines=results)
    )
    receipt = read(work / "receipt.json")
    baseline_hashes = expected["inputs"]
    candidate_hashes = baseline_hashes | file_hashes(files)
    scans, unresolved = [], []
    requests = []
    published = {item["profile"]: item for item in expected["evidence"]}
    baseline_updates = 0
    bundled_baselines: dict[str, tuple[dict[str, Any], set[tuple[Any, ...]]]] = {}
    for variant in ("baseline", "candidate"):
        for profile in expected["affectedProfiles"]:
            directory = results / f"{variant}-{profile}"
            route = scan_route(profile, "policy")
            image, sbom, report, assessment = read_scan(
                directory,
                receipt["source"],
                digest(work / "plan.json"),
                profile,
                variant,
                baseline_hashes if variant == "baseline" else candidate_hashes,
            )
            runtime = read(directory / "runtime.json")
            cleanup = (
                "sandboxesRemaining" if profile == "bicep-docker-sbx" else "containersRemaining"
            )
            if (
                runtime.get("passed") is not True
                or runtime.get("profile") != profile
                or runtime.get("imageId") != image
                or runtime.get(cleanup) != []
            ):
                raise ValueError("Platform runtime qualification is incomplete")
            if profile == azmcp.PROFILE:
                validate_runtime(runtime, {"profile": profile, "imageId": image})
            if profile == "hyperlight-aks-probe":
                result = runtime.get("result")
                if (
                    runtime.get("kind") != "packaging"
                    or runtime.get("hypervisorExecutionVerified") is not False
                    or runtime.get("liveDeploymentVerified") is not False
                    or not isinstance(result, dict)
                    or result.get("build_inputs_sha256")
                    != digest(directory / "hyperlight-build-inputs.json").removeprefix("sha256:")
                ):
                    raise ValueError("Hyperlight packaging evidence differs from its build inputs")
            if profile in BICEP_ROUTES:
                if evidence_route(profile, image, runtime, sbom) != route:
                    raise ValueError("Bicep evidence qualifies another compiler route")
                build = runtime["bicepAvm" if profile == "bicep-avm" else "bicep"]["build"]
                policy_data = policy(root / BICEP / "source.json")
                if variant == "candidate":
                    for update in expected["updates"]:
                        if update["type"] == "dotnet":
                            policy_data["packages"][update["component"]] = update["after"]
                if any(build.get(key) != value for key, value in policy_data.items()):
                    raise ValueError("Bicep receipt differs from the planned compiler policy")
                verify_bicep_inventory(sbom, runtime)
            if profile in PROVIDER_MANIFESTS:
                verify_engine(sbom, profile, read(root / RECIPE))
                verify_providers(sbom, read(root / CONTEXT / PROVIDER_MANIFESTS[profile]))
            rows = [row for row in expected["findings"] if applies(row, profile)]
            if any(
                row.get("owner") in {"playwright", "azmcp"} and row["status"] in ACTIONABLE
                for row in rows
            ):
                excluded = {
                    (item["id"], item["artifactId"]) for item in assessment.get("notAffected", [])
                }
                applicable = {
                    (
                        match["vulnerability"]["id"],
                        match["vulnerability"]["severity"],
                        match["artifact"]["name"],
                        match["artifact"]["type"],
                        tuple(locations(match["artifact"])),
                    ): match
                    for match in report["matches"]
                    if (
                        match["vulnerability"]["severity"] in {"High", "Critical"}
                        or (
                            profile == azmcp.PROFILE
                            and match["artifact"]["type"] == "dotnet"
                            and match["vulnerability"]["severity"] == "Medium"
                        )
                    )
                    and (match["vulnerability"]["id"], match["artifact"]["id"]) not in excluded
                }
                database = {key: assessment["database"][key] for key in ("built", "schemaVersion")}
                if variant == "baseline":
                    bundled_baselines[profile] = database, set(applicable)
                else:
                    previous_database, previous_findings = bundled_baselines[profile]
                    if database != previous_database:
                        raise ValueError(
                            "Bundled runtime comparisons require the same scanner database"
                        )
                    unresolved.extend(
                        match for key, match in applicable.items() if key not in previous_findings
                    )
            wanted = {(row["id"], row["component"]) for row in rows if row["status"] in ACTIONABLE}
            found = remaining(report, wanted)
            resolved = []
            if variant == "baseline":
                updates = {
                    (row["id"], row["component"]) for row in rows if row["status"] == "update"
                }
                baseline_updates += len(remaining(report, updates))
                # Grype may only see the .NET project, without its npm advisory.
                for row in rows:
                    if row.get("advisoryPackages") and row["status"] == "update":
                        before = row["installed"]
                        record = expected["azmcpEvidence"]["records"][before]
                        azmcp.verify_project(sbom, before, record["binary"])
                        baseline_updates += 1
            else:
                vendor = read(directory / "vendor.json")
                required = vendor_requests(expected, profile)
                observed = {(row["base"], row["component"]): row for row in vendor}
                if len(vendor) != len(required) or len(observed) != len(required):
                    raise ValueError("Vendor availability evidence is incomplete")
                for package in required:
                    proof = observed.get((package.base, package.component))
                    if not proof or proof.get("target") != package.target:
                        raise ValueError("Vendor availability evidence is incomplete")
                    if proof["version"] != package.installed(proof["stdout"], proof["stderr"]):
                        raise ValueError("Vendor package version differs from its receipt")
                outstanding, resolved = vendor_resolutions(found, rows, sbom)
                if outstanding:
                    unresolved.extend(outstanding)
                else:
                    verify_packages(expected, sbom, profile)
            if profile in published and variant == ("baseline" if files else "candidate"):
                request = rebuild_request(
                    published[profile], rows, found, sbom, assessment, image, route
                )
                if request is not None:
                    requests.append(request)
            scans.append(
                {
                    "profile": profile,
                    "variant": variant,
                    "imageId": image,
                    "assessment": assessment,
                    "targetedFindings": len(found),
                    **(
                        {"vendorResolvedFindings": resolved} if "vendorEvidence" in expected else {}
                    ),
                }
            )
    status = (
        "unresolved" if unresolved else "ready" if files and baseline_updates else "release-needed"
    )
    if not expected["affectedProfiles"]:
        status = "no-supported-fix"
    return {
        "schemaVersion": 1,
        "kind": "platform",
        "status": status,
        "source": receipt["source"],
        "plan": digest(work / "plan.json"),
        "files": file_hashes(files),
        "scans": scans,
        "unresolved": unresolved,
        "replacementRequests": requests,
        "apkFloors": [
            {key: row[key] for key in ("profile", "id", "component", "path", "apkFloor")}
            for row in expected["findings"]
            if "apkFloor" in row
        ],
    }


@cache
def replacement_changes(root: Path, source: str, head: str) -> tuple[set[str], set[str]]:
    """Compare immutable trees without switching the qualification checkout."""
    git(root, "fetch", "--no-tags", "--depth=1", "origin", head)
    paths = set(
        git(root, "diff", "--name-only", "--no-renames", "-z", source, head, "--").split("\0")
    )
    paths.discard("")
    affected: set[str] = set()
    dependencies: set[str] = set()
    try:
        ignored = metadata_only(root, source, head, sorted(paths))
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        subprocess.CalledProcessError,
    ):
        return set(PROFILES), paths
    for path in paths - ignored:
        if path.startswith("images/release-requests/"):
            continue
        if path.startswith(".github/actions/setup-sbx/"):
            affected.add("bicep-docker-sbx")
            continue
        parts = path.split("/")
        if len(parts) >= 3 and parts[0] == "packages" and parts[2] in {"src", "pyproject.toml"}:
            dependencies.add("/".join([*parts[:2], "pyproject.toml"]))
            if parts[2] == "pyproject.toml":
                continue
        if (
            path
            in {
                ".github/workflows/platform-image-remediation.yml",
                ".github/workflows/container-image-monitor.yml",
                ".github/workflows/container-image-release.yml",
            }
            or path.startswith(".github/actions/setup-classic-docker/")
            or path in SELECTION_TOOLING
            and path.startswith("scripts/")
        ):
            affected.update(PROFILES)
        else:
            affected.update(changed_profiles(root, source, head, path))
    if dependencies:
        try:
            affected.update(affected_dependencies(root, source, head, dependencies, PROFILES))
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            subprocess.CalledProcessError,
        ):
            return set(PROFILES), paths
    return affected, paths


def replacement_base(
    client: GitHub,
    receipt: dict[str, Any],
    request: dict[str, Any],
    *,
    unreserved: str | None = None,
) -> str:
    """Admit the tested commit on current main only while this image's evidence still holds."""
    source = receipt["source"]
    if "images" not in receipt:
        current(client, receipt, unreserved=unreserved)
        return source
    profile = request["profile"]
    image = receipt["images"][profile]
    if (
        not image
        or image["release"] != f"{profile}/{request['publishedVersion']}"
        or image["record"]["registryDigest"] != request["publishedDigest"]
    ):
        raise ValueError("Replacement request differs from the assessed release")

    def check_new_source(head: str) -> None:
        affected, paths = replacement_changes(ROOT, source, head)
        _, path = replacement.destination(profile, request["publishedVersion"])
        if profile in affected or path in paths:
            raise EvidenceChanging(f"{profile} replacement inputs changed on main")

    scoped = receipt | {"images": {profile: image}, "monitorSelection": "catalogue"}
    return current(client, scoped, unreserved=unreserved, check_new_source=check_new_source)


def publish_replacement(
    request: dict[str, Any], receipt: dict[str, Any], bot: str, evidence_url: str
) -> dict[str, Any]:
    """Deliver one guarded PR for the current digest and an unused patch version."""
    profile = request["profile"]
    branch, path = replacement.destination(profile, request["publishedVersion"])
    client = PlatformGitHub({path})
    client.branch = branch
    conflicts = competing_pulls(client, {path})
    if conflicts:
        return {"status": "competing", "pulls": conflicts}
    snapshot = History(client).head()
    if snapshot is None:
        raise ValueError("No completed image release catalogue")
    released = f"{profile}/{request['publishedVersion']}"
    if (
        snapshot.catalogue["current"].get(profile) != released
        or snapshot.catalogue["releases"][released]["registryDigest"] != request["publishedDigest"]
    ):
        raise EvidenceChanging("Replacement evidence identifies a superseded release")
    intent = replacement.proposal(request, snapshot.catalogue)
    request_path = ROOT / path
    if request_path.is_file() and read(request_path) == intent:
        replacement_base(client, receipt, request, unreserved=f"{profile}/{intent['version']}")
        return {"status": "already-requested", "version": intent["version"]}
    client.title = (
        f"build: replace {profile} {request['publishedVersion']} to remediate image findings"
    )
    files = replacement.files(intent)
    report = {
        "kind": "replacement-release",
        "status": "ready",
        "source": receipt["source"],
        "files": file_hashes(files),
        "request": intent,
        "imageId": request["imageId"],
        "residual": request["residual"],
    }
    return publish(
        client,
        receipt,
        report,
        files,
        bot,
        evidence_url,
        freshness=partial(
            replacement_base, request=request, unreserved=f"{profile}/{intent['version']}"
        ),
    )


def main() -> None:
    """Expose acquisition, bounded edits, qualification and guarded PR delivery."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("acquire", "apply", "scan", "qualify", "publish"))
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--results", type=Path)
    parser.add_argument("--baselines", type=Path)
    parser.add_argument("--profile", choices=PROFILES)
    parser.add_argument("--variant", choices=("baseline", "candidate"))
    parser.add_argument("--bot")
    parser.add_argument("--artifact-id", type=int)
    parser.add_argument("--split-delivery", action="store_true")
    parser.add_argument("--target", choices=("source", *PROFILES))
    args = parser.parse_args()
    run_id = None
    if args.command == "publish":
        try:
            run_id = positive_id(int(os.environ.get("GITHUB_RUN_ID", "")))
        except ValueError:
            parser.error("publish requires a positive GITHUB_RUN_ID from GitHub Actions")
    work = args.work.resolve()
    refresh = os.environ.get("PLATFORM_REFRESH_PROFILE", "")
    if refresh and refresh not in RUNTIME_RECIPES:
        parser.error("unknown replacement refresh profile")
    if args.command == "acquire":
        result = acquire(
            GitHub(),
            ROOT,
            work,
            selected_profiles=[refresh] if refresh else RUNTIME_RECIPES,
            planner=(lambda root, paths: refresh_plan(acquire_plan(root, paths), refresh))
            if refresh
            else acquire_plan,
            require_all_profiles=False,
            use_catalogue_monitor=bool(refresh),
        )
        if result is None:
            acquisition_summary(work, None)
            outputs({"status": "deferred", "profiles": "[]"})
            return
        paths = {item["path"] for item in result["updates"]}
        paths.update(item["lock"] for item in result["updates"] if "lock" in item)
        conflicts = [] if refresh else competing_pulls(GitHub(), paths)
        write(work / "competing-pulls.json", conflicts)
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            counts = Counter(row["status"] for row in result["findings"])
            with Path(summary).open("a", encoding="utf-8") as stream:
                stream.write("### Platform remediation plan\n\n")
                for status, count in sorted(counts.items()):
                    stream.write(f"- `{status}`: {count}\n")
                stream.write(f"\nProposed package edits: {len(result['updates'])}. ")
                stream.write(f"Competing source PRs: {conflicts}. ")
                stream.write(
                    "Build and scan qualification is still required; no published image recovery is claimed.\n"
                )
        outputs(
            {
                "source": read(work / "receipt.json")["source"],
                "profiles": json.dumps(result["affectedProfiles"] if not conflicts else []),
            }
        )
    elif args.command == "apply":
        apply(ROOT, validate(ROOT, work, baselines=args.baselines)[1])
    elif args.command == "scan":
        if args.profile is None or args.variant is None or args.results is None:
            parser.error("scan requires profile, variant and results")
        scan(
            ROOT,
            work,
            args.profile,
            args.variant,
            args.results,
            baselines=args.baselines,
        )
    elif args.command == "publish" and args.target not in (None, "source"):
        if not args.bot or not args.artifact_id:
            parser.error("replacement delivery requires bot and qualification artifact")
        report = read(work / "qualified.json")
        requests = [r for r in report["replacementRequests"] if r["profile"] == args.target]
        if len(requests) != 1:
            raise ValueError("Expected one qualified replacement for the selected profile")
        url = f"https://github.com/{REPOSITORY}/actions/runs/{run_id}/artifacts/{positive_id(args.artifact_id)}"
        receipt = read(work / "receipt.json")
        retry = False
        try:
            replacement_base(GitHub(), receipt, requests[0])
            delivery = publish_replacement(requests[0], receipt, args.bot, url)
        except (EvidenceChanging, HistoryAdvanced) as error:
            delivery = {"status": "deferred", "reason": str(error)}
            retry = True
        write(work / "publication.json", {"replacementRequests": {args.target: delivery}})
        outputs({"refresh": "true" if retry else "false"})
    else:
        if args.results is None:
            parser.error("qualification requires results")
        report = qualify(ROOT, work, args.results)
        receipt = read(work / "receipt.json")
        requests = [] if args.target == "source" else report["replacementRequests"]
        source_ready = report["status"] == "ready" and not refresh
        if args.command == "qualify" and args.split_delivery:
            targets = (["source"] if source_ready else []) + [r["profile"] for r in requests]
            if len(set(targets)) != len(targets) or not set(targets) <= {"source", *PROFILES}:
                raise ValueError("Invalid qualified delivery targets")
            write(work / "qualified.json", report)
            outputs({"targets": json.dumps(targets)})
            return
        if args.command == "qualify":
            write(work / "qualification.json", report)
        elif report != read(work / "qualified.json"):
            raise ValueError("Platform qualification changed before publication")
        client = GitHub()
        retries: dict[str, str] = {}
        eligible = []
        for request in requests:
            profile = request["profile"]
            try:
                replacement_base(client, receipt, request)
            except (EvidenceChanging, HistoryAdvanced) as error:
                retries[profile] = str(error)
            else:
                eligible.append(request)
        source_deferral = None
        try:
            if source_ready or not requests and not refresh:
                current(client, receipt)
            if source_ready and (conflicts := competing_pulls(client, set(report["files"]))):
                raise EvidenceChanging(f"Existing source PRs own the proposed inputs: {conflicts}")
        except (EvidenceChanging, HistoryAdvanced) as error:
            source_ready = False
            source_deferral = deferred(work, error, args.command)
        if args.command == "qualify":
            if not (source_ready or eligible) and (source_deferral or retries):
                decision = source_deferral or {"status": "deferred", "replacementRefresh": retries}
                write(work / "qualified.json", report | decision)
                outputs({"ready": "false", "status": "deferred"})
            else:
                write(work / "qualified.json", report)
                ready = source_ready or bool(eligible)
                outputs({"ready": "true" if ready else "false"})
            summary = os.environ.get("GITHUB_STEP_SUMMARY")
            if summary:
                with Path(summary).open("a", encoding="utf-8") as stream:
                    stream.write(f"\nPlatform qualification: **{report['status']}**. ")
                    stream.write(
                        "Unrelated findings remain in the retained assessments; image publication remains maintainer-controlled.\n"
                    )
        else:
            if args.bot is None or args.artifact_id is None:
                parser.error("publish requires bot and artifact-id")
            evidence_url = (
                f"https://github.com/{REPOSITORY}/actions/runs/{run_id}/artifacts/"
                f"{positive_id(args.artifact_id)}"
            )
            result = source_deferral or {"status": report["status"]}
            if source_ready:
                try:
                    result = publish(
                        PlatformGitHub(set(report["files"])),
                        receipt,
                        report,
                        validate(ROOT, work, baselines=args.results)[1],
                        args.bot,
                        evidence_url,
                    )
                except (EvidenceChanging, HistoryAdvanced) as error:
                    result = deferred(work, error, "publish")
            if requests:
                deliveries = {}
                result["replacementRequests"] = deliveries
                for request in eligible:
                    profile = request["profile"]
                    try:
                        deliveries[profile] = publish_replacement(
                            request, receipt, args.bot, evidence_url
                        )
                    except (EvidenceChanging, HistoryAdvanced) as error:
                        retries[profile] = str(error)
                    write(work / "publication.json", result)
                for profile, reason in retries.items():
                    deliveries[profile] = {"status": "deferred", "reason": reason}
            write(work / "publication.json", result)
            print(json.dumps(result))
        if retries:
            write(work / f"{args.command}-refresh.json", retries)
            for profile, reason in retries.items():
                print(f"Replacement refresh required for {profile}: {reason}")
            outputs({"refresh": json.dumps(sorted(retries))})
        elif args.command == "publish" and (work / "qualify-refresh.json").exists():
            outputs({"refresh": "[]"})


if __name__ == "__main__":
    main()
